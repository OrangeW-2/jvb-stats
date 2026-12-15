(() => {
  const UPLOAD_ENDPOINT = "https://jvb-upload.jvb-stats.workers.dev/upload";
  const MAX_UPLOAD_BYTES = 15 * 1024 * 1024;
  const MAX_VBR_UNCOMP_BYTES = 32 * 1024 * 1024;
  const MAX_ZIP_ENTRIES = 200;
  const MAX_UNCOMP_ZIP_BYTES = 120 * 1024 * 1024;
  const WIN_FOLDER_PATH = "%APPDATA%\\Godot\\app_userdata\\volleyball";
  const DECK_FOLDER_PATH = "~/.local/share/Steam/steamapps/compatdata/5037200/pfx/drive_c/users/steamuser/AppData/Roaming/Godot/app_userdata/volleyball";
  const COLLECTOR_URL = "collect_just_volleyball_data.bat";
  const STATS_DISCORD_URL = "https://discord.gg/3jnJx8TZR7";
  const STEAM_ID_RE = /^7656119\d{10}$/;
  const UNSAFE_OBJ_KEYS = new Set(["__proto__", "constructor", "prototype"]);
  const FORBIDDEN_KEYS = new Set([
    "chat", "cfg", "bindings", "seals", "achievements", "cosmetics",
    "settings", "ui_prefs", "steam_token", "token", "auth_token",
    "password", "frames", "pose_frames", "poses"
  ]);
  const PROFILE_KEEP_KEYS = ["name", "uid", "level", "xp", "stats"];
  const MATCH_KEEP_KEYS = new Set([
    "away_score", "away_sets", "home_score", "home_sets", "kind", "left",
    "match_token", "mode", "my_name", "my_score", "my_sets", "net_role",
    "online", "players", "replay", "rk", "rseed", "set_scores", "stage",
    "their_score", "their_sets", "tod", "ts", "won"
  ]);
  const PLAYER_KEEP_KEYS = new Set([
    "ace", "ast", "blk", "dev", "dig", "left", "name", "pts",
    "rcv", "ready_name", "rk", "set", "sid", "side", "spk"
  ]);
  const RK_KEEP_KEYS = new Set(["d", "from", "to"]);
  const PBP_SFX = new Set(["spike", "swing", "hit_soft", "hit_medium", "hit_hard", "block_hard", "block_soft", "block_break"]);
  const PRESENCE_KINDS = new Set(["bigspike", "fx_impact", "combo_burst", "shock"]);
  const SKIP_DIRS = new Set(["cache", "shader_cache", "logs", "match_logs", "vulkan", "prof"]);

  const utf8Enc = new TextEncoder();
  const utf8Dec = new TextDecoder("utf-8", { fatal: true });
  const utf8Lossy = new TextDecoder("utf-8");

  const CRC_TABLE = (() => {
    const t = new Uint32Array(256);
    for (let i = 0; i < 256; i++) {
      let c = i;
      for (let k = 0; k < 8; k++) c = (c & 1) ? (0xedb88320 ^ (c >>> 1)) : (c >>> 1);
      t[i] = c >>> 0;
    }
    return t;
  })();

  function crc32(bytes) {
    let c = 0xffffffff;
    for (let i = 0; i < bytes.length; i++) c = CRC_TABLE[(c ^ bytes[i]) & 0xff] ^ (c >>> 8);
    return (c ^ 0xffffffff) >>> 0;
  }

  function round4(v) {
    const n = Number(v);
    return Number.isFinite(n) ? Math.round(n * 10000) / 10000 : 0;
  }

  function numVal(v) {
    const n = Number(v);
    return Number.isFinite(n) ? n : 0;
  }

  function sanitizeJsonVal(v) {
    if (v === null || v === undefined) return null;
    if (typeof v === "number") return Number.isFinite(v) ? v : null;
    if (typeof v === "bigint") return Number(v);
    if (Array.isArray(v)) return v.map(sanitizeJsonVal);
    if (typeof v === "object") {
      const out = Object.create(null);
      for (const k of Object.keys(v)) {
        if (UNSAFE_OBJ_KEYS.has(k) || FORBIDDEN_KEYS.has(k.toLowerCase())) continue;
        out[k] = sanitizeJsonVal(v[k]);
      }
      return out;
    }
    return v;
  }

  function checkBrowserUploadCaps() {
    if (
      typeof crypto === "undefined" || !crypto.subtle ||
      typeof DecompressionStream === "undefined" ||
      typeof CompressionStream === "undefined"
    ) {
      throw new Error("Your browser does not support Web Crypto or CompressionStream. Please update your browser or use the offline .bat collector script below.");
    }
  }

  async function sha256Hex(bytes) {
    const buf = await crypto.subtle.digest("SHA-256", bytes);
    return Array.from(new Uint8Array(buf), b => b.toString(16).padStart(2, "0")).join("");
  }

  async function runStream(bytes, stream) {
    const writer = stream.writable.getWriter();
    const writeDone = writer.write(bytes).then(() => writer.close());
    const buf = await new Response(stream.readable).arrayBuffer();
    await writeDone;
    return new Uint8Array(buf);
  }

  function normalizeRelPath(raw) {
    const p = String(raw || "").replace(/\\/g, "/").replace(/^\/+/, "");
    const m = p.match(/(?:^|\/)volleyball\/(.+)$/i);
    if (m) return m[1];
    if (/^(?:data|replays|save[_ ]backups)\//i.test(p)) return p;
    const idx = p.indexOf("/");
    return idx >= 0 ? p.slice(idx + 1) : p;
  }

  function classifyBundleRelPath(rel) {
    const low = rel.toLowerCase();
    if (low === "data/profiles.json" || low === "data/profiles.json.bak" || low === "data/profiles.json.old") {
      return { kind: "profile", zipPath: rel };
    }
    if (/^data\/flagged\/profiles[^/]*\.json(?:\.[^/]+)?$/i.test(rel)) {
      return { kind: "profile", zipPath: rel };
    }
    const bm = rel.match(/^save[_ ]backups\/(.+)$/i);
    if (bm && /^profiles[^/]*\.json(?:\.[^/]+)?$/i.test(bm[1].split("/").pop())) {
      return { kind: "backup", zipPath: `save_backups/${bm[1]}` };
    }
    if (/^replays\/[^/]+\.vbr$/i.test(rel)) {
      return { kind: "vbr", zipPath: rel };
    }
    return null;
  }

  function scrubObjByAllowlist(raw, allowSet) {
    const out = Object.create(null);
    for (const k of Object.keys(raw)) {
      if (UNSAFE_OBJ_KEYS.has(k) || !allowSet.has(k)) continue;
      out[k] = sanitizeJsonVal(raw[k]);
    }
    return out;
  }

  function scrubProfileRoot(raw) {
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) throw new Error("Profile root is not a JSON object");
    const cleanMatches = arr => Array.isArray(arr)
      ? arr.filter(m => m && typeof m === "object" && !Array.isArray(m)).map(m => {
        const out = Object.create(null);
        for (const k of Object.keys(m)) {
          if (UNSAFE_OBJ_KEYS.has(k) || !MATCH_KEEP_KEYS.has(k)) continue;
          if (k === "players" && Array.isArray(m[k])) {
            out[k] = m[k].filter(p => p && typeof p === "object" && !Array.isArray(p)).map(p => scrubObjByAllowlist(p, PLAYER_KEEP_KEYS));
          } else if (k === "rk" && m[k] && typeof m[k] === "object" && !Array.isArray(m[k])) {
            out[k] = scrubObjByAllowlist(m[k], RK_KEEP_KEYS);
          } else {
            out[k] = sanitizeJsonVal(m[k]);
          }
        }
        return out;
      })
      : [];
    const cleanProfiles = arr => Array.isArray(arr)
      ? arr.filter(pr => pr && typeof pr === "object" && !Array.isArray(pr)).map(pr => {
        const cp = Object.create(null);
        for (const k of PROFILE_KEEP_KEYS) {
          if (!UNSAFE_OBJ_KEYS.has(k) && Object.prototype.hasOwnProperty.call(pr, k)) cp[k] = sanitizeJsonVal(pr[k]);
        }
        cp.match_history = cleanMatches(pr.match_history);
        cp.favorite_matches = cleanMatches(pr.favorite_matches);
        return cp;
      })
      : [];
    const out = Object.create(null);
    if (Object.prototype.hasOwnProperty.call(raw, "version")) out.version = sanitizeJsonVal(raw.version);
    if (Object.prototype.hasOwnProperty.call(raw, "active")) out.active = sanitizeJsonVal(raw.active);
    out.profiles = cleanProfiles(raw.profiles);
    out.recently_deleted = cleanProfiles(raw.recently_deleted);
    let matchCount = 0;
    for (const pr of out.profiles) matchCount += pr.match_history.length + pr.favorite_matches.length;
    return { cleaned: out, matchCount };
  }

  function detectPlayerIdentity(profileRoots) {
    let bestName = "";
    let bestSid = "";
    let bestTs = -1;
    for (const root of profileRoots) {
      if (!root || !Array.isArray(root.profiles) || !root.profiles.length) continue;
      let activeIdx = Number(root.active || 0);
      if (!Number.isInteger(activeIdx) || activeIdx < 0 || activeIdx >= root.profiles.length) activeIdx = 0;
      const ordered = [root.profiles[activeIdx], ...root.profiles.filter((_, i) => i !== activeIdx)];
      for (const pr of ordered) {
        if (!pr || typeof pr !== "object") continue;
        if (!bestName && pr.name) bestName = String(pr.name).trim();
        if (!bestSid && pr.uid && STEAM_ID_RE.test(String(pr.uid).trim())) bestSid = String(pr.uid).trim();
        for (const histKey of ["match_history", "favorite_matches"]) {
          const hist = Array.isArray(pr[histKey]) ? pr[histKey] : [];
          for (let mi = hist.length - 1; mi >= 0; mi--) {
            const m = hist[mi];
            if (!m || m.online !== true) continue;
            const ts = Number(m.ts || 0);
            if (ts < bestTs) continue;
            const myName = m.my_name != null ? String(m.my_name).trim() : "";
            if (!myName) continue;
            let foundSid = "";
            for (const pl of Array.isArray(m.players) ? m.players : []) {
              if (!pl || typeof pl !== "object") continue;
              const pn = pl.name != null ? String(pl.name).trim() : "";
              const prn = pl.ready_name != null ? String(pl.ready_name).trim() : "";
              if (pn === myName || prn === myName) {
                const sid = pl.sid != null ? String(pl.sid).trim() : "";
                if (STEAM_ID_RE.test(sid)) { foundSid = sid; break; }
              }
            }
            bestTs = ts;
            bestName = myName;
            if (foundSid) bestSid = foundSid;
          }
        }
      }
      if (bestName && STEAM_ID_RE.test(bestSid)) break;
    }
    return { playerName: bestName || "Player", playerSid: bestSid };
  }

  class GodotVarReader {
    constructor(buf, pos, limit) {
      this.buf = buf;
      this.dv = new DataView(buf.buffer, buf.byteOffset, buf.byteLength);
      this.pos = pos;
      this.limit = Math.min(limit, buf.byteLength);
    }
    ensure(n) {
      if (n < 0 || this.pos > this.limit - n) throw new Error("Unexpected end of Godot Variant data");
    }
    validateCount(count, minBytes) {
      if (count < 0 || (minBytes > 0 && count > Math.floor((this.limit - this.pos) / minBytes))) {
        throw new Error(`Invalid Godot collection length: ${count}`);
      }
      return count;
    }
    u32() { this.ensure(4); const v = this.dv.getUint32(this.pos, true); this.pos += 4; return v; }
    i32() { this.ensure(4); const v = this.dv.getInt32(this.pos, true); this.pos += 4; return v; }
    i64() { this.ensure(8); const v = Number(this.dv.getBigInt64(this.pos, true)); this.pos += 8; return v; }
    u64() { this.ensure(8); const v = Number(this.dv.getBigUint64(this.pos, true)); this.pos += 8; return v; }
    fnum(dbl) {
      this.ensure(dbl ? 8 : 4);
      const v = dbl ? this.dv.getFloat64(this.pos, true) : this.dv.getFloat32(this.pos, true);
      this.pos += dbl ? 8 : 4;
      return v;
    }
    readStr() {
      const n = this.validateCount(this.i32(), 1);
      const padded = (n + 3) & ~3;
      this.ensure(padded);
      const s = n === 0 ? "" : utf8Lossy.decode(this.buf.subarray(this.pos, this.pos + n));
      this.pos += padded;
      return s;
    }
    readFloats(n, dbl) {
      this.validateCount(n, dbl ? 8 : 4);
      const arr = new Array(n);
      for (let i = 0; i < n; i++) arr[i] = this.fnum(dbl);
      return arr;
    }
    readInts(n) {
      this.validateCount(n, 4);
      const arr = new Array(n);
      for (let i = 0; i < n; i++) arr[i] = this.i32();
      return arr;
    }
    readVar() {
      const blen = this.u32();
      const end = Math.min(this.pos + blen, this.limit);
      const val = this.readVal(0);
      this.pos = end;
      return val;
    }
    readVal(depth) {
      if (depth > 64) throw new Error("Godot Variant depth exceeded");
      const hdr = this.u32(), t = hdr & 0xffff, dbl = ((hdr >>> 16) & 1) !== 0;
      const fMap = { 5: 2, 7: 4, 9: 3, 11: 6, 12: 4, 14: 4, 15: 4, 16: 6, 17: 9, 18: 12, 19: 16 };
      const iMap = { 6: 2, 8: 4, 10: 3, 13: 4 };
      if (t === 0) return null;
      if (t === 1) return this.u32() !== 0;
      if (t === 2) return dbl ? this.i64() : this.i32();
      if (t === 3) return this.fnum(dbl);
      if (t === 4 || t === 21) return this.readStr();
      if (fMap[t]) return this.readFloats(fMap[t], dbl);
      if (iMap[t]) return this.readInts(iMap[t]);
      if (t === 20) return this.readFloats(4, false);
      if (t === 22) {
        const npLen = this.i32();
        if ((npLen & 0xc0000000) !== 0) {
          const nc = this.validateCount(npLen & 0x3fffffff, 4), sc = this.validateCount(this.i32(), 4), abs = (this.i32() & 1) !== 0;
          const names = [], subs = [];
          for (let i = 0; i < nc; i++) names.push(this.readStr());
          for (let i = 0; i < sc; i++) subs.push(this.readStr());
          return (abs ? "/" : "") + names.join("/") + (subs.length ? ":" + subs.join(":") : "");
        }
        const padded = (this.validateCount(npLen, 1) + 3) & ~3;
        this.ensure(padded); this.pos += padded; return "";
      }
      if (t === 23) return this.u64();
      if (t === 27) {
        const count = this.validateCount(this.u32() & 0x7fffffff, 8), obj = Object.create(null);
        for (let i = 0; i < count; i++) {
          const ks = String(this.readVal(depth + 1) ?? "");
          const v = this.readVal(depth + 1);
          if (!UNSAFE_OBJ_KEYS.has(ks) && !FORBIDDEN_KEYS.has(ks.toLowerCase())) obj[ks] = v;
        }
        return obj;
      }
      if (t === 28) {
        const count = this.validateCount(this.u32() & 0x7fffffff, 4), arr = new Array(count);
        for (let i = 0; i < count; i++) arr[i] = this.readVal(depth + 1);
        return arr;
      }
      if (t === 29) {
        const count = this.validateCount(this.i32(), 1), padded = (count + 3) & ~3;
        this.ensure(padded); const arr = Array.from(this.buf.subarray(this.pos, this.pos + count)); this.pos += padded; return arr;
      }
      if (t === 30) return this.readInts(this.i32());
      if (t === 31) {
        const count = this.validateCount(this.i32(), 8), arr = new Array(count);
        for (let i = 0; i < count; i++) arr[i] = this.i64();
        return arr;
      }
      if (t === 32 || t === 33) return this.readFloats(this.i32(), t === 33);
      if (t === 34) {
        const count = this.validateCount(this.i32(), 4), arr = new Array(count);
        for (let i = 0; i < count; i++) arr[i] = this.readStr();
        return arr;
      }
      if (t === 35 || t === 36 || t === 37 || t === 38) {
        const stride = t === 35 ? 2 : (t === 36 ? 3 : 4), isDbl = t === 37 ? false : dbl;
        return this.readFloats(this.validateCount(this.i32(), stride * (isDbl ? 8 : 4)) * stride, isDbl);
      }
      throw new Error(`Unsupported Godot Variant type ${t}`);
    }
  }

  async function parseVbrFile(file) {
    if (file.size < 20) throw new Error("Truncated .vbr file");
    const hdr = new Uint8Array(await file.slice(0, 16).arrayBuffer());
    if (hdr[0] !== 0x47 || hdr[1] !== 0x43 || hdr[2] !== 0x50 || hdr[3] !== 0x46) throw new Error("Bad GCPF magic");
    const hdv = new DataView(hdr.buffer, hdr.byteOffset, 16);
    const cmode = hdv.getUint32(4, true), bsize = hdv.getUint32(8, true), total = hdv.getUint32(12, true);
    if (cmode !== 3 || bsize === 0) throw new Error(`Unsupported GCPF mode=${cmode}`);
    const bc = Math.floor(total / bsize) + 1;
    if (bc <= 0 || 16 + 4 * bc > file.size) throw new Error("Invalid GCPF block table");

    const csBuf = new Uint8Array(await file.slice(16, 16 + 4 * bc).arrayBuffer());
    const csDv = new DataView(csBuf.buffer, csBuf.byteOffset, csBuf.byteLength), csizes = new Uint32Array(bc);
    for (let i = 0; i < bc; i++) csizes[i] = csDv.getUint32(i * 4, true);

    let out = new Uint8Array(65536), have = 0, filePos = 16 + 4 * bc, winStart = filePos, winBuf = new Uint8Array(0);
    let pMetaEnd = -1, pSlotsEnd = -1, targetLen = -1, formatVer = 0, metaChecked = false;
    for (let bi = 0; bi < bc; bi++) {
      const cs = csizes[bi];
      if (cs > MAX_VBR_UNCOMP_BYTES) throw new Error("Oversized GCPF block");
      if (filePos < winStart || (filePos - winStart) + cs > winBuf.length) {
        const readLen = Math.min(file.size - filePos, Math.max(262144, cs));
        if (readLen < cs) throw new Error("Truncated GCPF block");
        winStart = filePos; winBuf = new Uint8Array(await file.slice(filePos, filePos + readLen).arrayBuffer());
      }
      const blk = await runStream(winBuf.subarray(filePos - winStart, filePos - winStart + cs), new DecompressionStream("gzip"));
      filePos += cs;
      if (have + blk.length > MAX_VBR_UNCOMP_BYTES) throw new Error("Oversized VBR header section");
      if (have + blk.length > out.length) {
        let cap = out.length * 2;
        while (cap < have + blk.length) cap *= 2;
        const grown = new Uint8Array(cap); grown.set(out.subarray(0, have)); out = grown;
      }
      out.set(blk, have); have += blk.length;

      const odv = new DataView(out.buffer, 0, have);
      if (pMetaEnd < 0 && have >= 12) {
        if (out[0] !== 0x56 || out[1] !== 0x42 || out[2] !== 0x52 || out[3] !== 0x50) throw new Error("Bad VBRP magic");
        formatVer = odv.getUint32(4, true); pMetaEnd = 12 + odv.getUint32(8, true);
      }
      if (!metaChecked && pMetaEnd >= 0 && have >= pMetaEnd) {
        metaChecked = true;
        const meta = new GodotVarReader(out, 8, have).readVar();
        if (!meta || typeof meta !== "object" || !meta.online) return null;
      }
      if (pSlotsEnd < 0 && pMetaEnd >= 0 && have >= pMetaEnd + 4) pSlotsEnd = pMetaEnd + 4 + odv.getUint32(pMetaEnd, true);
      if (targetLen < 0 && pSlotsEnd >= 0 && have >= pSlotsEnd + 4) targetLen = pSlotsEnd + 4 + odv.getUint32(pSlotsEnd, true);
      if (targetLen >= 0 && have >= targetLen) break;
    }

    if (targetLen < 0 || have < targetLen) throw new Error("Incomplete VBRP section");
    const meta = sanitizeJsonVal(new GodotVarReader(out, 8, have).readVar()) || {};
    const vr = new GodotVarReader(out, pMetaEnd, have), rawSlots = vr.readVar(), rawEvents = vr.readVar();

    const slots = (Array.isArray(rawSlots) ? rawSlots : []).filter(s => s && typeof s === "object").map(s => {
      const cs = Object.create(null);
      for (const k of Object.keys(s)) {
        if (!UNSAFE_OBJ_KEYS.has(k) && k !== "cfg" && !FORBIDDEN_KEYS.has(k.toLowerCase())) cs[k] = sanitizeJsonVal(s[k]);
      }
      return cs;
    });

    const events = [];
    for (const ev of Array.isArray(rawEvents) ? rawEvents : []) {
      if (!ev || typeof ev !== "object" || ev.k == null) continue;
      const kind = String(ev.k), et = round4(ev.t), dd = ev.d && typeof ev.d === "object" && !Array.isArray(ev.d) ? ev.d : null;
      if (kind === "point") events.push(sanitizeJsonVal(ev));
      else if (kind === "seat") {
        const ce = { t: et, k: "seat" };
        if (dd) {
          const cd = Object.create(null);
          for (const dk of Object.keys(dd)) {
            if (!UNSAFE_OBJ_KEYS.has(dk) && dk !== "cfg" && !FORBIDDEN_KEYS.has(dk.toLowerCase())) cd[dk] = sanitizeJsonVal(dd[dk]);
          }
          ce.d = cd;
        }
        events.push(ce);
      } else if (kind === "combo") {
        const cd = {};
        if (dd) { ["s", "n", "f"].forEach(k => { if (k in dd) cd[k] = sanitizeJsonVal(dd[k]); }); }
        events.push({ t: et, k: "combo", d: cd });
      } else if (kind === "burst") {
        const cd = {};
        if (dd) {
          if ("s" in dd) cd.s = numVal(dd.s);
          if (Array.isArray(dd.d) && dd.d.length > 1) cd.vy = numVal(dd.d[1]); else if ("vy" in dd) cd.vy = numVal(dd.vy);
        }
        events.push({ t: et, k: "burst", d: cd });
      } else if (PRESENCE_KINDS.has(kind)) events.push({ t: et, k: kind });
      else if (kind === "float" && dd && String(dd.t || "") === "block broken!") {
        const cd = { t: "block broken!" };
        if ("s" in dd) cd.s = sanitizeJsonVal(dd.s);
        events.push({ t: et, k: "float", d: cd });
      } else if (kind === "sfx" && dd && PBP_SFX.has(String(dd.n || ""))) {
        const sn = String(dd.n), cd = { n: sn };
        if (sn === "spike" && "db" in dd) cd.db = numVal(dd.db);
        events.push({ t: et, k: "sfx", d: cd });
      }
    }

    const mtimeUtc = new Date(Number(file.lastModified || Date.now())).toISOString().replace(/\.\d{3}Z$/, "Z");
    return { file: file.name, mtime_utc: mtimeUtc, format_version: formatVer, meta, slots, events };
  }

  async function buildZipBytes(entries) {
    const localParts = [], cdParts = [];
    let offset = 0;
    for (const ent of entries) {
      const nameBytes = utf8Enc.encode(ent.name);
      const rawBytes = typeof ent.data === "string" ? utf8Enc.encode(ent.data) : ent.data;
      const compBytes = await runStream(rawBytes, new CompressionStream("deflate-raw"));
      const crc = crc32(rawBytes);

      const lf = new Uint8Array(30 + nameBytes.length), ldv = new DataView(lf.buffer);
      ldv.setUint32(0, 0x04034b50, true); ldv.setUint16(4, 20, true); ldv.setUint16(6, 0x0800, true); ldv.setUint16(8, 8, true);
      ldv.setUint32(14, crc, true); ldv.setUint32(18, compBytes.length, true); ldv.setUint32(22, rawBytes.length, true);
      ldv.setUint16(26, nameBytes.length, true); lf.set(nameBytes, 30);

      const cd = new Uint8Array(46 + nameBytes.length), cdv = new DataView(cd.buffer);
      cdv.setUint32(0, 0x02014b50, true); cdv.setUint16(4, 20, true); cdv.setUint16(6, 20, true); cdv.setUint16(8, 0x0800, true);
      cdv.setUint16(10, 8, true); cdv.setUint32(16, crc, true); cdv.setUint32(20, compBytes.length, true);
      cdv.setUint32(24, rawBytes.length, true); cdv.setUint16(28, nameBytes.length, true); cdv.setUint32(42, offset, true);
      cd.set(nameBytes, 46);

      localParts.push(lf, compBytes); cdParts.push(cd); offset += lf.length + compBytes.length;
    }
    const cdSize = cdParts.reduce((a, b) => a + b.length, 0), eocd = new Uint8Array(22), edv = new DataView(eocd.buffer);
    edv.setUint32(0, 0x06054b50, true); edv.setUint16(8, entries.length, true); edv.setUint16(10, entries.length, true);
    edv.setUint32(12, cdSize, true); edv.setUint32(16, offset, true);
    const out = new Uint8Array(offset + cdSize + 22);
    let pos = 0;
    for (const p of localParts) { out.set(p, pos); pos += p.length; }
    for (const p of cdParts) { out.set(p, pos); pos += p.length; }
    out.set(eocd, pos);
    return out;
  }

  function isAllowedZipEntry(rawName, uncompSize) {
    if (!rawName || rawName.length > 200 || /[\x00-\x1f]/.test(rawName)) return null;
    const norm = rawName.replace(/\\/g, "/");
    if (norm.startsWith("/")) return null;
    const parts = norm.split("/");
    if (parts.some(p => p === "..")) return null;
    if (norm.endsWith("/")) {
      if (uncompSize !== 0) return null;
      return /^(?:data(?:\/flagged)?|save_backups(?:\/[^/]+)*|replays)\/$/.test(norm) ? { norm, kind: "dir" } : null;
    }
    if (parts.some(p => !p)) return null;
    if (norm === "manifest.json") return { norm, kind: "manifest" };
    if (norm === "replays/vbr_replays.json") return { norm, kind: "replays" };
    if (/^data\/(?:flagged\/)?profiles[^/]*\.json(?:\.[^/]+)?$/i.test(norm)) return { norm, kind: "profile" };
    if (/^save_backups\/(?:[^/]+\/)*profiles[^/]*\.json(?:\.[^/]+)?$/i.test(norm)) return { norm, kind: "profile" };
    return null;
  }

  function validateRawZipBytes(bytes) {
    const fail = msg => ({ ok: false, error: msg });
    if (!(bytes instanceof Uint8Array) || bytes.byteLength < 22) return fail("Invalid ZIP archive.");
    if (bytes.byteLength > MAX_UPLOAD_BYTES) return fail("ZIP exceeds the 15 MB upload limit.");
    if (bytes[0] !== 0x50 || bytes[1] !== 0x4b || bytes[2] !== 0x03 || bytes[3] !== 0x04) return fail("Selected file is not a valid ZIP archive.");
    const dv = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    let eocdOffset = -1;
    for (let i = bytes.byteLength - 22, minOff = Math.max(0, bytes.byteLength - 65557); i >= minOff; i--) {
      if (dv.getUint32(i, true) === 0x06054b50 && i + 22 + dv.getUint16(i + 20, true) === bytes.byteLength) { eocdOffset = i; break; }
    }
    if (eocdOffset < 0) return fail("Corrupt ZIP (missing end-of-central-directory).");
    const diskNo = dv.getUint16(eocdOffset + 4, true), cdDisk = dv.getUint16(eocdOffset + 6, true);
    const diskEntries = dv.getUint16(eocdOffset + 8, true), totalEntries = dv.getUint16(eocdOffset + 10, true);
    const cdSize = dv.getUint32(eocdOffset + 12, true), cdOffset = dv.getUint32(eocdOffset + 16, true);
    if (diskNo !== 0 || cdDisk !== 0 || diskEntries !== totalEntries || totalEntries === 0xffff || cdSize === 0xffffffff || cdOffset === 0xffffffff) return fail("Unsupported multi-disk or ZIP64 archive.");
    if (totalEntries === 0 || totalEntries > MAX_ZIP_ENTRIES) return fail(`ZIP entry count must be 1-${MAX_ZIP_ENTRIES}.`);
    if (cdOffset + cdSize > eocdOffset) return fail("Corrupt ZIP central directory bounds.");

    const seen = new Set();
    let pos = cdOffset, cdEnd = cdOffset + cdSize, totalUncomp = 0, hasManifest = false, hasData = false;
    for (let i = 0; i < totalEntries; i++) {
      if (pos + 46 > cdEnd || dv.getUint32(pos, true) !== 0x02014b50) return fail("Corrupt ZIP central directory entry.");
      const flags = dv.getUint16(pos + 8, true), method = dv.getUint16(pos + 10, true);
      if ((flags & 1) !== 0) return fail("Encrypted ZIP entries are not allowed.");
      const compSize = dv.getUint32(pos + 20, true), uncompSize = dv.getUint32(pos + 24, true);
      const nameLen = dv.getUint16(pos + 28, true), extraLen = dv.getUint16(pos + 30, true), commentLen = dv.getUint16(pos + 32, true), localOff = dv.getUint32(pos + 42, true);
      if (pos + 46 + nameLen + extraLen + commentLen > cdEnd) return fail("Truncated ZIP entry header.");
      let rawName;
      try { rawName = utf8Dec.decode(bytes.subarray(pos + 46, pos + 46 + nameLen)); } catch (_) { return fail("Invalid UTF-8 ZIP entry name."); }
      const allowed = isAllowedZipEntry(rawName, uncompSize);
      if (!allowed) return fail(`ZIP contains disallowed file "${rawName.slice(0, 60)}". Use the collector script or folder upload.`);
      if (seen.has(allowed.norm)) return fail(`Duplicate ZIP entry: ${allowed.norm}`);
      seen.add(allowed.norm);
      if (allowed.kind !== "dir" && ((method !== 0 && method !== 8) || (method === 0 && compSize !== uncompSize))) {
        return fail(`Invalid ZIP entry compression/size for ${allowed.norm}`);
      }
      totalUncomp += uncompSize;
      if (totalUncomp > MAX_UNCOMP_ZIP_BYTES) return fail("ZIP uncompressed size exceeds safety limit.");
      if (localOff + 30 > cdOffset) return fail("Invalid ZIP local header offset.");
      if (allowed.kind === "manifest") hasManifest = true; else if (allowed.kind === "profile" || allowed.kind === "replays") hasData = true;
      pos += 46 + nameLen + extraLen + commentLen;
    }
    if (pos !== cdEnd) return fail("ZIP central directory size mismatch.");
    if (!hasManifest) return fail("Missing manifest.json in ZIP. Use the collector script or folder upload.");
    if (!hasData) return fail("ZIP contains no profiles or replays.");
    return { ok: true, entries: seen.size };
  }

  async function buildBundleFromFiles(items, onProgress) {
    checkBrowserUploadCaps();
    const picked = [];
    for (const it of items) {
      const file = it.file || it;
      const rel = normalizeRelPath(it.relPath || file.webkitRelativePath || file.name);
      const cls = classifyBundleRelPath(rel);
      if (cls) picked.push({ file, rel, ...cls });
    }
    const profItems = picked.filter(x => x.kind === "profile").sort((a, b) => a.zipPath.localeCompare(b.zipPath));
    const bakItems = picked.filter(x => x.kind === "backup").sort((a, b) => a.zipPath.localeCompare(b.zipPath));
    const vbrItems = picked.filter(x => x.kind === "vbr").sort((a, b) => a.zipPath.localeCompare(b.zipPath));

    const counts = {
      profiles_scanned: 0, profiles_saved: 0, profiles_deduped: 0,
      save_backups_scanned: 0, save_backups_saved: 0, save_backups_deduped: 0,
      vbr_scanned: 0, vbr_online_saved: 0, vbr_skipped_offline: 0, vbr_errors: 0
    };
    const seenHashes = new Set();
    const seenZipPaths = new Set();
    const zipEntries = [];
    const errors = [];
    let primaryRoot = null;
    const fallbackRoots = [];

    const addProfileItem = async (item, isBackup) => {
      if (isBackup) counts.save_backups_scanned++; else counts.profiles_scanned++;
      try {
        const rawText = utf8Dec.decode(new Uint8Array(await item.file.arrayBuffer()));
        const root = JSON.parse(rawText);
        if (!isBackup) {
          if (item.zipPath === "data/profiles.json") primaryRoot = root;
          else fallbackRoots.push(root);
        }
        const { cleaned, matchCount } = scrubProfileRoot(root);
        if (isBackup && matchCount === 0) { counts.save_backups_deduped++; return; }
        const bytes = utf8Enc.encode(JSON.stringify(cleaned));
        const h = await sha256Hex(bytes);
        if (seenHashes.has(h) || seenZipPaths.has(item.zipPath)) {
          if (isBackup) counts.save_backups_deduped++; else counts.profiles_deduped++;
          return;
        }
        seenHashes.add(h);
        seenZipPaths.add(item.zipPath);
        zipEntries.push({ name: item.zipPath, data: bytes });
        if (isBackup) counts.save_backups_saved++; else counts.profiles_saved++;
      } catch (e) {
        errors.push(`${isBackup ? "save_backup" : "profiles"} (${item.zipPath}): ${e.message || e}`);
      }
    };
    for (const item of profItems) await addProfileItem(item, false);
    for (const item of bakItems) await addProfileItem(item, true);

    const vbrSummaries = [];
    for (let i = 0; i < vbrItems.length; i++) {
      counts.vbr_scanned++;
      if (onProgress && (i === 0 || (i + 1) % 5 === 0 || i + 1 === vbrItems.length)) {
        onProgress(`Reading replays (${i + 1}/${vbrItems.length})...`);
      }
      try {
        const sum = await parseVbrFile(vbrItems[i].file);
        if (!sum) counts.vbr_skipped_offline++;
        else { vbrSummaries.push(sum); counts.vbr_online_saved++; }
      } catch (e) {
        counts.vbr_errors++;
        errors.push(`vbr (${vbrItems[i].file.name}): ${e.message || e}`);
      }
    }
    zipEntries.push({ name: "replays/vbr_replays.json", data: utf8Enc.encode(JSON.stringify(vbrSummaries)) });

    const { playerName, playerSid } = detectPlayerIdentity(primaryRoot ? [primaryRoot, ...fallbackRoots] : fallbackRoots);
    if (!STEAM_ID_RE.test(playerSid)) {
      throw new Error("Could not detect a 17-digit SteamID64 from online matches in this folder. Make sure you chose the Just Volleyball folder (or use the offline .bat script).");
    }
    if (counts.profiles_saved + counts.save_backups_saved + counts.vbr_online_saved === 0) {
      throw new Error("No Just Volleyball profiles or online replays were found in the chosen folder.");
    }

    const manifest = {
      collector_version: "1.1",
      collected_at_utc: new Date().toISOString().replace(/\.\d{3}Z$/, "Z"),
      player_name: playerName,
      player_sid: playerSid,
      counts,
      privacy_scrubbed: [
        "chat logs removed from match_history and favorite_matches",
        "cosmetic avatar cfg removed from match players, replay slots, and seat events",
        "account bindings, seals, achievements, cosmetics, settings, and UI prefs excluded",
        "Steam tokens, config files, crash/debug logs, and 3D replay pose frames excluded",
        "replay events restricted to contacts (no 3D ball positions or pose frames)"
      ],
      errors
    };
    const finalEntries = [{ name: "manifest.json", data: utf8Enc.encode(JSON.stringify(manifest, null, 2)) }, ...zipEntries];
    if (onProgress) onProgress("Packing scrubbed bundle...");
    const zipBytes = await buildZipBytes(finalEntries);
    if (zipBytes.byteLength > MAX_UPLOAD_BYTES) {
      throw new Error(`Bundled .zip (${(zipBytes.byteLength / (1024 * 1024)).toFixed(1)} MB) exceeds the 15 MB upload limit.`);
    }
    return { zipBytes, manifest };
  }

  if (typeof document === "undefined") {
    globalThis.__jvbUploadApi = {
      buildBundleFromFiles, parseVbrFile, scrubProfileRoot, buildZipBytes, normalizeRelPath,
      validateRawZipBytes, GodotVarReader, MATCH_KEEP_KEYS, PLAYER_KEEP_KEYS, RK_KEEP_KEYS
    };
    return;
  }

  const uploadModal = document.getElementById("upload-modal");
  const modalBody = document.getElementById("upload-modal-body");
  if (!uploadModal || !modalBody) return;

  const escHtml = s => typeof esc === "function"
    ? esc(s)
    : String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  const cleanContribName = (n, id) => typeof safeName === "function"
    ? safeName(n, id)
    : (String(n || "").trim() || (id ? `Unnamed (${id})` : "Unnamed"));
  const fmtContribDate = iso => {
    const m = String(iso || "").match(/^(\d{4})-(\d{2})-(\d{2})/);
    if (!m) return "";
    const mo = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"][Number(m[2]) - 1];
    return mo ? `${mo} ${Number(m[3])}` : m[0];
  };
  function renderRecentUploadsHtml() {
    const raw = (typeof SITE_DATA !== "undefined" && SITE_DATA && SITE_DATA.meta && Array.isArray(SITE_DATA.meta.recent_uploads))
      ? SITE_DATA.meta.recent_uploads : [];
    if (!raw.length) return "";
    const byPlayer = new Map();
    for (const u of raw) {
      if (!u || typeof u !== "object") continue;
      const sid4 = u.sid4 ? String(u.sid4) : "";
      const name = cleanContribName(u.name, sid4);
      const at = String(u.at || "");
      const key = `${name}::${sid4}`;
      const cur = byPlayer.get(key);
      if (!cur) byPlayer.set(key, { name, sid4, at, count: 1 });
      else {
        cur.count++;
        if (at > cur.at) cur.at = at;
      }
    }
    const items = [...byPlayer.values()].sort((a, b) => b.at.localeCompare(a.at) || b.count - a.count).slice(0, 8);
    if (!items.length) return "";
    const pills = items.map(it => {
      const dt = fmtContribDate(it.at);
      const tag = it.count > 1 ? `(${it.count})` : (dt ? `· ${dt}` : "");
      const tip = `${it.name}${it.sid4 ? " " + it.sid4 : ""} · ${it.count} upload${it.count === 1 ? "" : "s"}${dt ? `, latest ${dt}` : ""}`;
      return `<span class="upload-contrib-pill" title="${escHtml(tip)}"><b>${escHtml(it.name)}</b>${tag ? ` <span class="muted">${escHtml(tag)}</span>` : ""}</span>`;
    }).join("");
    return `<div class="upload-contribs"><div class="muted" style="font-size:var(--text-sm);margin-bottom:6px;">Recent contributors (${byPlayer.size})</div><div class="row" style="gap:6px;flex-wrap:wrap;">${pills}</div></div>`;
  }

  modalBody.innerHTML = `
    <div class="upload-step">
      <strong>Upload from your Just Volleyball folder</strong>
      <div class="upload-path-row">
        <code class="upload-path-code">${WIN_FOLDER_PATH}</code>
        <button id="upload-copy-path" type="button" class="btn btn-sm">Copy path</button>
      </div>
      <p class="muted prose">Copy the path above, paste it into the folder dialog, and confirm. Your browser may warn about reading the whole folder, but only scrubbed match histories and replay contacts are read locally and uploaded.</p>
      <p class="muted prose">Each upload only contains your last ~75 matches of replay data because Just Volleyball automatically clears older <code>.vbr</code> replays. Uploading periodically helps keep your history complete.</p>
      <details class="upload-alt" style="border-top:none;padding-top:2px;">
        <summary>Steam Deck / Proton folder path</summary>
        <div class="upload-path-row" style="margin-top:6px;">
          <code class="upload-path-code">${DECK_FOLDER_PATH}</code>
          <button id="upload-copy-deck-path" type="button" class="btn btn-sm">Copy path</button>
        </div>
      </details>
    </div>
    <label id="upload-folder-drop" class="upload-drop" for="upload-folder">
      <input id="upload-folder" type="file" webkitdirectory multiple />
      <span><strong>Open <code>volleyball</code> folder</strong> or drop it here</span>
      <span class="muted">No chat logs, Steam tokens, settings, or 3D pose frames leave your PC.</span>
    </label>
    <div id="upload-progress-row" class="upload-actions hidden">
      <div class="upload-progress-wrap" style="flex:1;"><div id="upload-progress-bar" class="upload-progress-bar" style="width:0%;"></div></div>
      <button id="upload-cancel-btn" type="button" class="btn btn-sm">Cancel</button>
    </div>
    <div id="upload-status" class="upload-status hidden" aria-live="polite"></div>
    ${renderRecentUploadsHtml()}
    <details class="upload-alt">
      <summary>Or use the offline collector script (.bat / .zip)</summary>
      <div class="upload-alt-body">
        <div class="between" style="gap:10px;flex-wrap:wrap;">
          <span class="muted">Runs locally on Windows and builds <code>JustVolleyball_Data_*.zip</code> (includes Documents save backups).</span>
          <a class="btn btn-sm" href="${COLLECTOR_URL}" download="collect_just_volleyball_data.bat">Download .bat</a>
        </div>
        <div class="between" style="gap:8px;flex-wrap:wrap;">
          <input id="upload-zip-file" type="file" accept=".zip,application/zip" style="max-width:260px;font-size:var(--text-sm);" />
          <button id="upload-zip-submit" type="button" class="btn btn-sm btn-primary" disabled>Upload .zip</button>
        </div>
      </div>
    </details>
    <div class="upload-discord">
      <div class="upload-discord-copy">
        <svg class="upload-discord-icon" width="16" height="16" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M20.317 4.37a19.79 19.79 0 0 0-4.885-1.515.074.074 0 0 0-.079.037c-.21.375-.444.864-.608 1.25a18.27 18.27 0 0 0-5.487 0 12.64 12.64 0 0 0-.617-1.25.077.077 0 0 0-.079-.037A19.74 19.74 0 0 0 3.677 4.37a.07.07 0 0 0-.032.027C.533 9.046-.32 13.58.099 18.057a.082.082 0 0 0 .031.057 19.9 19.9 0 0 0 5.993 3.03.078.078 0 0 0 .084-.028c.462-.63.874-1.295 1.226-1.994a.076.076 0 0 0-.041-.106 13.1 13.1 0 0 1-1.872-.892.077.077 0 0 1-.008-.128c.126-.094.252-.192.372-.292a.074.074 0 0 1 .077-.01c3.928 1.793 8.18 1.793 12.062 0a.074.074 0 0 1 .078.01c.12.1.246.198.373.292a.077.077 0 0 1-.006.127 12.3 12.3 0 0 1-1.873.892.077.077 0 0 0-.041.107c.36.698.772 1.362 1.225 1.993a.076.076 0 0 0 .084.028 19.84 19.84 0 0 0 6.002-3.03.077.077 0 0 0 .032-.054c.5-5.177-.838-9.674-3.549-13.66a.06.06 0 0 0-.031-.03zM8.02 15.33c-1.183 0-2.157-1.085-2.157-2.419 0-1.333.956-2.419 2.157-2.419 1.21 0 2.176 1.096 2.157 2.42 0 1.333-.956 2.418-2.157 2.418zm7.975 0c-1.183 0-2.157-1.085-2.157-2.419 0-1.333.955-2.419 2.157-2.419 1.21 0 2.176 1.096 2.157 2.42 0 1.333-.946 2.418-2.157 2.418z"/></svg>
        <div><strong>Need upload help or have feedback?</strong><div class="muted">Join the Just Volleyball Stats Discord for support and updates.</div></div>
      </div>
      <a class="btn btn-sm btn-discord" style="text-transform:none;" href="${STATS_DISCORD_URL}" target="_blank" rel="noopener noreferrer">Join Discord</a>
    </div>`;

  const copyBtn = document.getElementById("upload-copy-path"), copyDeckBtn = document.getElementById("upload-copy-deck-path");
  const folderDrop = document.getElementById("upload-folder-drop"), folderInput = document.getElementById("upload-folder");
  const zipInput = document.getElementById("upload-zip-file"), zipSubmit = document.getElementById("upload-zip-submit");
  const statusEl = document.getElementById("upload-status"), progressWrap = document.getElementById("upload-progress-row");
  const progressBar = document.getElementById("upload-progress-bar"), cancelBtn = document.getElementById("upload-cancel-btn");
  let busy = false, activeXhr = null, cachedBundle = null, dragDepth = 0;

  const setProgress = (pct, active) => {
    if (!progressWrap || !progressBar) return;
    progressWrap.classList.toggle("hidden", !active);
    progressBar.style.width = `${Math.max(0, Math.min(100, pct))}%`;
    if (cancelBtn) cancelBtn.disabled = !activeXhr;
  };
  const setStatus = (msg, kind = "", retryFn = null) => {
    statusEl.className = `upload-status${kind ? ` is-${kind}` : ""}${msg ? "" : " hidden"}`;
    if (!msg) { statusEl.textContent = ""; return; }
    if (retryFn) {
      statusEl.innerHTML = `<span>${escHtml(msg)}</span> <button type="button" class="btn btn-sm" id="upload-retry-btn" style="margin-left:8px;">Retry upload</button>`;
      const rb = document.getElementById("upload-retry-btn");
      if (rb) rb.addEventListener("click", retryFn);
    } else statusEl.textContent = msg;
  };

  function postBundle(payload, label, clearZipOnOk = false) {
    cachedBundle = { payload, label, clearZipOnOk };
    setStatus(`Uploading ${label}...`);
    setProgress(0, true);
    return new Promise(resolve => {
      const xhr = new XMLHttpRequest();
      activeXhr = xhr;
      if (cancelBtn) cancelBtn.disabled = false;
      xhr.open("POST", UPLOAD_ENDPOINT, true);
      xhr.timeout = 60000;
      xhr.setRequestHeader("Content-Type", "application/zip");
      xhr.upload.onprogress = e => {
        if (e.lengthComputable && e.total > 0) {
          const pct = Math.round((100 * e.loaded) / e.total);
          setProgress(pct, true); setStatus(`Uploading ${label}... ${pct}%`);
        }
      };
      const retry = () => {
        if (busy || !cachedBundle) return;
        busy = true; zipSubmit.disabled = true;
        postBundle(cachedBundle.payload, cachedBundle.label, cachedBundle.clearZipOnOk).finally(() => {
          busy = false; zipSubmit.disabled = !(zipInput.files && zipInput.files[0]);
        });
      };
      const failXhr = msg => () => { activeXhr = null; setProgress(0, false); setStatus(msg, "err", retry); resolve(); };
      xhr.onload = () => {
        activeXhr = null; setProgress(100, false);
        let body = {};
        try { body = JSON.parse(xhr.responseText || "{}"); } catch (_) {}
        if (xhr.status >= 200 && xhr.status < 300) {
          cachedBundle = null;
          if (clearZipOnOk) zipInput.value = "";
          if (body.duplicate) setStatus("This exact bundle was already uploaded. No new data to add.", "ok");
          else {
            const rebuildNote = body.rebuild_triggered ? "A site rebuild has been triggered (usually live in ~2 minutes)." : "The site rebuilds automatically every 4 hours.";
            setStatus(`Uploaded for ${body.player_name || "player"} (${body.replays ?? 0} replays, ${body.profiles ?? 0} profile files). ${rebuildNote}`, "ok");
          }
        } else setStatus(body.error || `Upload failed (${xhr.status}).`, "err", retry);
        resolve();
      };
      xhr.onerror = failXhr("Network error while uploading.");
      xhr.ontimeout = failXhr("Upload timed out after 60s.");
      xhr.onabort = failXhr("Upload cancelled.");
      xhr.send(payload);
    });
  }
  if (cancelBtn) cancelBtn.addEventListener("click", () => { if (activeXhr) activeXhr.abort(); });

  async function runUploadFolder(items) {
    if (busy || !items.length) return;
    busy = true; cachedBundle = null; zipSubmit.disabled = true;
    try {
      checkBrowserUploadCaps(); setStatus("Scanning folder...");
      const { zipBytes, manifest } = await buildBundleFromFiles(items, msg => setStatus(msg));
      await postBundle(zipBytes, `${manifest.player_name}'s bundle (${(zipBytes.byteLength / 1024).toFixed(0)} KB)`, false);
    } catch (e) { setStatus(e && e.message ? e.message : "Failed to process folder.", "err"); }
    finally { busy = false; folderInput.value = ""; zipSubmit.disabled = !(zipInput.files && zipInput.files[0]); }
  }

  async function runUploadZip(file) {
    if (busy || !file) return;
    if (!/\.zip$/i.test(file.name)) { setStatus("Please select a .zip bundle.", "err"); return; }
    if (file.size <= 0 || file.size > MAX_UPLOAD_BYTES) { setStatus(file.size <= 0 ? "Selected .zip file is empty." : "Selected .zip exceeds the 15 MB limit.", "err"); return; }
    busy = true; cachedBundle = null; zipSubmit.disabled = true;
    try {
      const bytes = new Uint8Array(await file.arrayBuffer()), check = validateRawZipBytes(bytes);
      if (!check.ok) { setStatus(check.error, "err"); return; }
      await postBundle(bytes, file.name, true);
    } catch (e) { setStatus(e && e.message ? e.message : "Failed to inspect .zip archive.", "err"); }
    finally { busy = false; zipSubmit.disabled = !(zipInput.files && zipInput.files[0]); }
  }

  async function walkEntry(entry, prefix, mode, out) {
    try {
      const rel = prefix ? `${prefix}/${entry.name}` : entry.name;
      if (entry.isFile) {
        if (classifyBundleRelPath(normalizeRelPath(rel))) {
          const file = await new Promise((res, rej) => entry.file(res, rej));
          out.push({ file, relPath: rel });
        }
        return;
      }
      if (!entry.isDirectory) return;
      const low = entry.name.toLowerCase();
      if (SKIP_DIRS.has(low)) return;
      let nextMode = null;
      if (mode === "top" || mode === "volleyball") {
        if (low === "data") nextMode = "data";
        else if (low === "replays") nextMode = "replays";
        else if (low === "save backups" || low === "save_backups") nextMode = "save_backups";
        else if (mode === "top" || low === "volleyball") nextMode = "volleyball";
      } else if (mode === "data" && low === "flagged") nextMode = "flagged";
      else if (mode === "save_backups") nextMode = "save_backups";
      if (!nextMode) return;
      const reader = entry.createReader(), children = [];
      while (true) {
        const batch = await new Promise((res, rej) => reader.readEntries(res, rej));
        if (!batch.length) break;
        children.push(...batch);
      }
      for (const ch of children) await walkEntry(ch, rel, nextMode, out);
    } catch (err) {
      throw new Error(`Failed reading "${entry && entry.name ? entry.name : "folder"}": ${err && err.message ? err.message : err}`);
    }
  }

  copyBtn.addEventListener("click", () => copyText(WIN_FOLDER_PATH, copyBtn, null, "Copied"));
  if (copyDeckBtn) copyDeckBtn.addEventListener("click", () => copyText(DECK_FOLDER_PATH, copyDeckBtn, null, "Copied"));

  folderInput.addEventListener("change", () => {
    const files = folderInput.files ? Array.from(folderInput.files) : [];
    if (files.length) runUploadFolder(files);
  });

  folderDrop.addEventListener("dragenter", e => {
    e.preventDefault();
    dragDepth++;
    folderDrop.classList.add("is-dragover");
  });
  folderDrop.addEventListener("dragover", e => { e.preventDefault(); });
  folderDrop.addEventListener("dragleave", e => {
    e.preventDefault();
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0) folderDrop.classList.remove("is-dragover");
  });
  folderDrop.addEventListener("drop", async e => {
    e.preventDefault();
    dragDepth = 0;
    folderDrop.classList.remove("is-dragover");
    if (busy) return;
    try {
      const rawItems = e.dataTransfer && e.dataTransfer.items
        ? Array.from(e.dataTransfer.items).map(it => it.webkitGetAsEntry ? it.webkitGetAsEntry() : null).filter(Boolean)
        : [];
      if (rawItems.length) {
        if (rawItems.length === 1 && rawItems[0].isFile && /\.zip$/i.test(rawItems[0].name)) {
          const file = await new Promise((res, rej) => rawItems[0].file(res, rej));
          return runUploadZip(file);
        }
        const collected = [];
        for (const ent of rawItems) await walkEntry(ent, "", "top", collected);
        if (collected.length) return runUploadFolder(collected);
        setStatus("No Just Volleyball profiles or online replays were found in the dropped items.", "err");
        return;
      }
      const files = e.dataTransfer && e.dataTransfer.files ? Array.from(e.dataTransfer.files) : [];
      if (files.length === 1 && /\.zip$/i.test(files[0].name)) return runUploadZip(files[0]);
      if (files.length) return runUploadFolder(files);
    } catch (err) {
      setStatus(err && err.message ? err.message : "Failed to read dropped folder.", "err");
    }
  });

  zipInput.addEventListener("change", () => {
    zipSubmit.disabled = busy || !(zipInput.files && zipInput.files[0]);
    setStatus("");
  });
  zipSubmit.addEventListener("click", () => runUploadZip(zipInput.files && zipInput.files[0]));

  const closeUploadBtn = document.getElementById("close-upload");
  function requestCloseUploadModal() {
    if (busy && !window.confirm("An upload or folder scan is still in progress. Cancel and close?")) return;
    if (activeXhr) { try { activeXhr.abort(); } catch (_) {} activeXhr = null; }
    closeModal(uploadModal);
  }
  document.querySelectorAll("#open-upload, [data-open-upload]").forEach(btn => {
    btn.addEventListener("click", () => openModal(uploadModal, copyBtn || folderDrop));
  });
  if (closeUploadBtn) closeUploadBtn.addEventListener("click", requestCloseUploadModal);
  uploadModal.addEventListener("click", e => { if (e.target === uploadModal) requestCloseUploadModal(); });
  document.addEventListener("keydown", e => {
    if (e.key === "Escape" && !uploadModal.classList.contains("hidden")) requestCloseUploadModal();
  });
})();
