(() => {
  const UPLOAD_ENDPOINT = "https://jvb-upload.jvb-stats.workers.dev/upload";
  const MAX_UPLOAD_BYTES = 15 * 1024 * 1024;
  const MAX_VBR_UNCOMP_BYTES = 32 * 1024 * 1024;
  const WIN_FOLDER_PATH = "%APPDATA%\\Godot\\app_userdata\\volleyball";
  const COLLECTOR_URL = "https://raw.githubusercontent.com/OrangeW-2/jvb-stats/main/scripts/collect_just_volleyball_data.bat";
  const STEAM_ID_RE = /^7656119\d{10}$/;
  const FORBIDDEN_KEYS = new Set([
    "chat", "cfg", "bindings", "seals", "achievements", "cosmetics",
    "settings", "ui_prefs", "steam_token", "token", "auth_token",
    "password", "frames", "pose_frames", "poses"
  ]);
  const PROFILE_KEEP_KEYS = ["name", "uid", "level", "xp", "stats"];
  const PBP_SFX = new Set(["spike", "swing", "hit_soft", "hit_medium", "hit_hard", "block_hard", "block_soft", "block_break"]);
  const PRESENCE_KINDS = new Set(["bigspike", "fx_impact", "combo_burst", "shock"]);
  const SKIP_DIRS = new Set(["cache", "shader_cache", "vbt", "logs", "match_logs", "vulkan", "prof"]);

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
      const out = {};
      for (const k of Object.keys(v)) {
        if (FORBIDDEN_KEYS.has(k.toLowerCase())) continue;
        out[k] = sanitizeJsonVal(v[k]);
      }
      return out;
    }
    return v;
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

  function scrubProfileRoot(raw) {
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) throw new Error("Profile root is not a JSON object");
    const cleanMatches = arr => Array.isArray(arr)
      ? arr.filter(m => m && typeof m === "object").map(m => {
        const out = {};
        for (const k of Object.keys(m)) {
          if (k === "chat" || FORBIDDEN_KEYS.has(k.toLowerCase())) continue;
          if (k === "players" && Array.isArray(m[k])) {
            out[k] = m[k].filter(p => p && typeof p === "object").map(p => {
              const cp = {};
              for (const pk of Object.keys(p)) {
                if (pk === "cfg" || FORBIDDEN_KEYS.has(pk.toLowerCase())) continue;
                cp[pk] = sanitizeJsonVal(p[pk]);
              }
              return cp;
            });
          } else {
            out[k] = sanitizeJsonVal(m[k]);
          }
        }
        return out;
      })
      : [];
    const cleanProfiles = arr => Array.isArray(arr)
      ? arr.filter(pr => pr && typeof pr === "object").map(pr => {
        const cp = {};
        for (const k of PROFILE_KEEP_KEYS) {
          if (Object.prototype.hasOwnProperty.call(pr, k)) cp[k] = sanitizeJsonVal(pr[k]);
        }
        cp.match_history = cleanMatches(pr.match_history);
        cp.favorite_matches = cleanMatches(pr.favorite_matches);
        return cp;
      })
      : [];
    const out = {};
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
      const hdr = this.u32();
      const t = hdr & 0xffff;
      const dbl = ((hdr >>> 16) & 1) !== 0;
      if (t === 0) return null;
      if (t === 1) return this.u32() !== 0;
      if (t === 2) return dbl ? this.i64() : this.i32();
      if (t === 3) return this.fnum(dbl);
      if (t === 4 || t === 21) return this.readStr();
      if (t === 5) return this.readFloats(2, dbl);
      if (t === 6) return this.readInts(2);
      if (t === 7) return this.readFloats(4, dbl);
      if (t === 8) return this.readInts(4);
      if (t === 9) return this.readFloats(3, dbl);
      if (t === 10) return this.readInts(3);
      if (t === 11) return this.readFloats(6, dbl);
      if (t === 12 || t === 14 || t === 15) return this.readFloats(4, dbl);
      if (t === 13) return this.readInts(4);
      if (t === 16) return this.readFloats(6, dbl);
      if (t === 17) return this.readFloats(9, dbl);
      if (t === 18) return this.readFloats(12, dbl);
      if (t === 19) return this.readFloats(16, dbl);
      if (t === 20) return this.readFloats(4, false);
      if (t === 22) {
        const npLen = this.i32();
        if ((npLen & 0x80000000) !== 0 || (npLen & 0x40000000) !== 0) {
          const nc = this.validateCount(npLen & 0x3fffffff, 4);
          const sc = this.validateCount(this.i32(), 4);
          const abs = (this.i32() & 1) !== 0;
          const names = [], subs = [];
          for (let i = 0; i < nc; i++) names.push(this.readStr());
          for (let i = 0; i < sc; i++) subs.push(this.readStr());
          return (abs ? "/" : "") + names.join("/") + (subs.length ? ":" + subs.join(":") : "");
        }
        const padded = (this.validateCount(npLen, 1) + 3) & ~3;
        this.ensure(padded);
        this.pos += padded;
        return "";
      }
      if (t === 23) return this.u64();
      if (t === 27) {
        const count = this.validateCount(this.u32() & 0x7fffffff, 8);
        const obj = {};
        for (let i = 0; i < count; i++) {
          const k = this.readVal(depth + 1);
          const v = this.readVal(depth + 1);
          obj[k == null ? "" : String(k)] = v;
        }
        return obj;
      }
      if (t === 28) {
        const count = this.validateCount(this.u32() & 0x7fffffff, 4);
        const arr = new Array(count);
        for (let i = 0; i < count; i++) arr[i] = this.readVal(depth + 1);
        return arr;
      }
      if (t === 29) {
        const count = this.validateCount(this.i32(), 1);
        const padded = (count + 3) & ~3;
        this.ensure(padded);
        const arr = Array.from(this.buf.subarray(this.pos, this.pos + count));
        this.pos += padded;
        return arr;
      }
      if (t === 30) return this.readInts(this.i32());
      if (t === 31) {
        const count = this.validateCount(this.i32(), 8);
        const arr = new Array(count);
        for (let i = 0; i < count; i++) arr[i] = this.i64();
        return arr;
      }
      if (t === 32) return this.readFloats(this.i32(), false);
      if (t === 33) return this.readFloats(this.i32(), true);
      if (t === 34) {
        const count = this.validateCount(this.i32(), 4);
        const arr = new Array(count);
        for (let i = 0; i < count; i++) arr[i] = this.readStr();
        return arr;
      }
      if (t === 35) return this.readFloats(this.validateCount(this.i32(), dbl ? 16 : 8) * 2, dbl);
      if (t === 36) return this.readFloats(this.validateCount(this.i32(), dbl ? 24 : 12) * 3, dbl);
      if (t === 37) return this.readFloats(this.validateCount(this.i32(), 16) * 4, false);
      if (t === 38) return this.readFloats(this.validateCount(this.i32(), dbl ? 32 : 16) * 4, dbl);
      throw new Error(`Unsupported Godot Variant type ${t}`);
    }
  }

  async function parseVbrFile(file) {
    if (file.size < 20) throw new Error("Truncated .vbr file");
    const hdr = new Uint8Array(await file.slice(0, 16).arrayBuffer());
    if (hdr[0] !== 0x47 || hdr[1] !== 0x43 || hdr[2] !== 0x50 || hdr[3] !== 0x46) throw new Error("Bad GCPF magic");
    const hdv = new DataView(hdr.buffer, hdr.byteOffset, 16);
    const cmode = hdv.getUint32(4, true);
    const bsize = hdv.getUint32(8, true);
    const total = hdv.getUint32(12, true);
    if (cmode !== 3 || bsize === 0) throw new Error(`Unsupported GCPF mode=${cmode}`);
    const bc = Math.floor(total / bsize) + 1;
    if (bc <= 0 || 16 + 4 * bc > file.size) throw new Error("Invalid GCPF block table");

    const csBuf = new Uint8Array(await file.slice(16, 16 + 4 * bc).arrayBuffer());
    const csDv = new DataView(csBuf.buffer, csBuf.byteOffset, csBuf.byteLength);
    const csizes = new Uint32Array(bc);
    for (let i = 0; i < bc; i++) csizes[i] = csDv.getUint32(i * 4, true);

    let out = new Uint8Array(65536);
    let have = 0;
    let filePos = 16 + 4 * bc;
    let winStart = filePos;
    let winBuf = new Uint8Array(0);
    const CHUNK = 256 * 1024;
    let pMetaEnd = -1, pSlotsEnd = -1, targetLen = -1, formatVer = 0, metaChecked = false;

    for (let bi = 0; bi < bc; bi++) {
      const cs = csizes[bi];
      if (cs > MAX_VBR_UNCOMP_BYTES) throw new Error("Oversized GCPF block");
      if (filePos < winStart || (filePos - winStart) + cs > winBuf.length) {
        const readLen = Math.min(file.size - filePos, Math.max(CHUNK, cs));
        if (readLen < cs) throw new Error("Truncated GCPF block");
        winStart = filePos;
        winBuf = new Uint8Array(await file.slice(filePos, filePos + readLen).arrayBuffer());
      }
      const blk = await runStream(winBuf.subarray(filePos - winStart, filePos - winStart + cs), new DecompressionStream("gzip"));
      filePos += cs;
      if (have + blk.length > MAX_VBR_UNCOMP_BYTES) throw new Error("Oversized VBR header section");
      if (have + blk.length > out.length) {
        let cap = out.length * 2;
        while (cap < have + blk.length) cap *= 2;
        const grown = new Uint8Array(cap);
        grown.set(out.subarray(0, have));
        out = grown;
      }
      out.set(blk, have);
      have += blk.length;

      const odv = new DataView(out.buffer, 0, have);
      if (pMetaEnd < 0 && have >= 12) {
        if (out[0] !== 0x56 || out[1] !== 0x42 || out[2] !== 0x52 || out[3] !== 0x50) throw new Error("Bad VBRP magic");
        formatVer = odv.getUint32(4, true);
        pMetaEnd = 12 + odv.getUint32(8, true);
      }
      if (!metaChecked && pMetaEnd >= 0 && have >= pMetaEnd) {
        metaChecked = true;
        const meta = new GodotVarReader(out, 8, have).readVar();
        if (!meta || typeof meta !== "object" || !meta.online) return null;
      }
      if (pSlotsEnd < 0 && pMetaEnd >= 0 && have >= pMetaEnd + 4) {
        pSlotsEnd = pMetaEnd + 4 + odv.getUint32(pMetaEnd, true);
      }
      if (targetLen < 0 && pSlotsEnd >= 0 && have >= pSlotsEnd + 4) {
        targetLen = pSlotsEnd + 4 + odv.getUint32(pSlotsEnd, true);
      }
      if (targetLen >= 0 && have >= targetLen) break;
    }

    if (targetLen < 0 || have < targetLen) throw new Error("Incomplete VBRP section");
    const meta = sanitizeJsonVal(new GodotVarReader(out, 8, have).readVar()) || {};
    const vr = new GodotVarReader(out, pMetaEnd, have);
    const rawSlots = vr.readVar();
    const rawEvents = vr.readVar();

    const slots = (Array.isArray(rawSlots) ? rawSlots : []).filter(s => s && typeof s === "object").map(s => {
      const cs = {};
      for (const k of Object.keys(s)) {
        if (k === "cfg" || FORBIDDEN_KEYS.has(k.toLowerCase())) continue;
        cs[k] = sanitizeJsonVal(s[k]);
      }
      return cs;
    });

    const events = [];
    for (const ev of Array.isArray(rawEvents) ? rawEvents : []) {
      if (!ev || typeof ev !== "object" || ev.k == null) continue;
      const kind = String(ev.k);
      const et = round4(ev.t);
      const dd = ev.d && typeof ev.d === "object" && !Array.isArray(ev.d) ? ev.d : null;
      if (kind === "point") {
        events.push(sanitizeJsonVal(ev));
      } else if (kind === "seat") {
        const ce = { t: et, k: "seat" };
        if (dd) {
          const cd = {};
          for (const dk of Object.keys(dd)) {
            if (dk === "cfg" || FORBIDDEN_KEYS.has(dk.toLowerCase())) continue;
            cd[dk] = sanitizeJsonVal(dd[dk]);
          }
          ce.d = cd;
        }
        events.push(ce);
      } else if (kind === "combo") {
        const cd = {};
        if (dd) {
          if ("s" in dd) cd.s = sanitizeJsonVal(dd.s);
          if ("n" in dd) cd.n = sanitizeJsonVal(dd.n);
          if ("f" in dd) cd.f = sanitizeJsonVal(dd.f);
        }
        events.push({ t: et, k: "combo", d: cd });
      } else if (kind === "burst") {
        const cd = {};
        if (dd) {
          if ("s" in dd) cd.s = numVal(dd.s);
          if (Array.isArray(dd.d) && dd.d.length > 1) cd.vy = numVal(dd.d[1]);
          else if ("vy" in dd) cd.vy = numVal(dd.vy);
        }
        events.push({ t: et, k: "burst", d: cd });
      } else if (PRESENCE_KINDS.has(kind)) {
        events.push({ t: et, k: kind });
      } else if (kind === "float") {
        if (!dd || String(dd.t || "") !== "block broken!") continue;
        const cd = { t: "block broken!" };
        if ("s" in dd) cd.s = sanitizeJsonVal(dd.s);
        events.push({ t: et, k: "float", d: cd });
      } else if (kind === "sfx") {
        const sn = dd ? String(dd.n || "") : "";
        if (!PBP_SFX.has(sn)) continue;
        const cd = { n: sn };
        if (sn === "spike" && "db" in dd) cd.db = numVal(dd.db);
        events.push({ t: et, k: "sfx", d: cd });
      }
    }

    const mtimeUtc = new Date(Number(file.lastModified || Date.now())).toISOString().replace(/\.\d{3}Z$/, "Z");
    return { file: file.name, mtime_utc: mtimeUtc, format_version: formatVer, meta, slots, events };
  }

  async function buildZipBytes(entries) {
    const localParts = [];
    const cdParts = [];
    let offset = 0;
    for (const ent of entries) {
      const nameBytes = utf8Enc.encode(ent.name);
      const rawBytes = typeof ent.data === "string" ? utf8Enc.encode(ent.data) : ent.data;
      const compBytes = await runStream(rawBytes, new CompressionStream("deflate-raw"));
      const crc = crc32(rawBytes);

      const lf = new Uint8Array(30 + nameBytes.length);
      const ldv = new DataView(lf.buffer);
      ldv.setUint32(0, 0x04034b50, true);
      ldv.setUint16(4, 20, true);
      ldv.setUint16(6, 0x0800, true);
      ldv.setUint16(8, 8, true);
      ldv.setUint32(14, crc, true);
      ldv.setUint32(18, compBytes.length, true);
      ldv.setUint32(22, rawBytes.length, true);
      ldv.setUint16(26, nameBytes.length, true);
      lf.set(nameBytes, 30);

      const cd = new Uint8Array(46 + nameBytes.length);
      const cdv = new DataView(cd.buffer);
      cdv.setUint32(0, 0x02014b50, true);
      cdv.setUint16(4, 20, true);
      cdv.setUint16(6, 20, true);
      cdv.setUint16(8, 0x0800, true);
      cdv.setUint16(10, 8, true);
      cdv.setUint32(16, crc, true);
      cdv.setUint32(20, compBytes.length, true);
      cdv.setUint32(24, rawBytes.length, true);
      cdv.setUint16(28, nameBytes.length, true);
      cdv.setUint32(42, offset, true);
      cd.set(nameBytes, 46);

      localParts.push(lf, compBytes);
      cdParts.push(cd);
      offset += lf.length + compBytes.length;
    }

    const cdSize = cdParts.reduce((a, b) => a + b.length, 0);
    const eocd = new Uint8Array(22);
    const edv = new DataView(eocd.buffer);
    edv.setUint32(0, 0x06054b50, true);
    edv.setUint16(8, entries.length, true);
    edv.setUint16(10, entries.length, true);
    edv.setUint32(12, cdSize, true);
    edv.setUint32(16, offset, true);

    const out = new Uint8Array(offset + cdSize + 22);
    let pos = 0;
    for (const p of localParts) { out.set(p, pos); pos += p.length; }
    for (const p of cdParts) { out.set(p, pos); pos += p.length; }
    out.set(eocd, pos);
    return out;
  }

  async function buildBundleFromFiles(items, onProgress) {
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

    for (const item of profItems) {
      counts.profiles_scanned++;
      try {
        const rawText = utf8Dec.decode(new Uint8Array(await item.file.arrayBuffer()));
        const root = JSON.parse(rawText);
        if (item.zipPath === "data/profiles.json") primaryRoot = root;
        else fallbackRoots.push(root);
        const { cleaned } = scrubProfileRoot(root);
        const bytes = utf8Enc.encode(JSON.stringify(cleaned));
        const h = await sha256Hex(bytes);
        if (seenHashes.has(h) || seenZipPaths.has(item.zipPath)) { counts.profiles_deduped++; continue; }
        seenHashes.add(h);
        seenZipPaths.add(item.zipPath);
        zipEntries.push({ name: item.zipPath, data: bytes });
        counts.profiles_saved++;
      } catch (e) {
        errors.push(`profiles (${item.zipPath}): ${e.message || e}`);
      }
    }

    for (const item of bakItems) {
      counts.save_backups_scanned++;
      try {
        const rawText = utf8Dec.decode(new Uint8Array(await item.file.arrayBuffer()));
        const { cleaned, matchCount } = scrubProfileRoot(JSON.parse(rawText));
        if (matchCount === 0) { counts.save_backups_deduped++; continue; }
        const bytes = utf8Enc.encode(JSON.stringify(cleaned));
        const h = await sha256Hex(bytes);
        if (seenHashes.has(h) || seenZipPaths.has(item.zipPath)) { counts.save_backups_deduped++; continue; }
        seenHashes.add(h);
        seenZipPaths.add(item.zipPath);
        zipEntries.push({ name: item.zipPath, data: bytes });
        counts.save_backups_saved++;
      } catch (e) {
        errors.push(`save_backup (${item.zipPath}): ${e.message || e}`);
      }
    }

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
    globalThis.__jvbUploadApi = { buildBundleFromFiles, parseVbrFile, scrubProfileRoot, buildZipBytes, normalizeRelPath };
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
    </div>
    <label id="upload-folder-drop" class="upload-drop" for="upload-folder">
      <input id="upload-folder" type="file" webkitdirectory multiple />
      <span><strong>Open <code>volleyball</code> folder</strong> or drop it here</span>
      <span class="muted">No chat logs, Steam tokens, settings, or 3D pose frames leave your PC.</span>
    </label>
    <div id="upload-status" class="upload-status hidden" aria-live="polite"></div>
    ${renderRecentUploadsHtml()}
    <details class="upload-alt">
      <summary>Or use the offline collector script (.bat / .zip)</summary>
      <div class="upload-alt-body">
        <div class="between" style="gap:10px;flex-wrap:wrap;">
          <span class="muted">Runs locally on Windows and builds <code>JustVolleyball_Data_*.zip</code> (includes Documents save backups).</span>
          <a class="btn btn-sm" href="${COLLECTOR_URL}" download="collect_just_volleyball_data.bat" target="_blank" rel="noopener noreferrer">Download .bat</a>
        </div>
        <div class="between" style="gap:8px;flex-wrap:wrap;">
          <input id="upload-zip-file" type="file" accept=".zip,application/zip" style="max-width:260px;font-size:var(--text-sm);" />
          <button id="upload-zip-submit" type="button" class="btn btn-sm btn-primary" disabled>Upload .zip</button>
        </div>
      </div>
    </details>`;

  const copyBtn = document.getElementById("upload-copy-path");
  const folderDrop = document.getElementById("upload-folder-drop");
  const folderInput = document.getElementById("upload-folder");
  const zipInput = document.getElementById("upload-zip-file");
  const zipSubmit = document.getElementById("upload-zip-submit");
  const statusEl = document.getElementById("upload-status");
  let busy = false;
  let copyTimer = null;

  const setStatus = (msg, kind = "") => {
    statusEl.textContent = msg;
    statusEl.className = `upload-status${kind ? ` is-${kind}` : ""}${msg ? "" : " hidden"}`;
  };

  async function postBundle(payload, label) {
    setStatus(`Uploading ${label}...`);
    const res = await fetch(UPLOAD_ENDPOINT, {
      method: "POST",
      headers: { "Content-Type": "application/zip" },
      body: payload
    });
    let body = {};
    try { body = await res.json(); } catch (_) {}
    if (res.ok && body.duplicate) {
      setStatus("This exact bundle was already uploaded. No new data to add.", "ok");
    } else if (res.ok) {
      const rebuildNote = body.rebuild_triggered
        ? "A site rebuild has been triggered (usually live in ~2 minutes)."
        : "The site rebuilds automatically every 4 hours.";
      setStatus(
        `Uploaded for ${body.player_name || "player"} (${body.replays ?? 0} replays, ${body.profiles ?? 0} profile files). ${rebuildNote}`,
        "ok"
      );
    } else {
      setStatus(body.error || `Upload failed (${res.status}).`, "err");
    }
  }

  async function runUploadFolder(items) {
    if (busy || !items.length) return;
    busy = true;
    zipSubmit.disabled = true;
    try {
      setStatus("Scanning folder...");
      const { zipBytes, manifest } = await buildBundleFromFiles(items, msg => setStatus(msg));
      await postBundle(zipBytes, `${manifest.player_name}'s bundle (${(zipBytes.byteLength / 1024).toFixed(0)} KB)`);
    } catch (e) {
      setStatus(e && e.message ? e.message : "Failed to process folder.", "err");
    } finally {
      busy = false;
      folderInput.value = "";
      zipSubmit.disabled = !(zipInput.files && zipInput.files[0]);
    }
  }

  async function runUploadZip(file) {
    if (busy || !file) return;
    if (!/\.zip$/i.test(file.name)) { setStatus("Please select a .zip bundle.", "err"); return; }
    if (file.size <= 0 || file.size > MAX_UPLOAD_BYTES) {
      setStatus(file.size <= 0 ? "Selected .zip file is empty." : "Selected .zip exceeds the 15 MB limit.", "err");
      return;
    }
    busy = true;
    zipSubmit.disabled = true;
    try {
      await postBundle(file, file.name);
      zipInput.value = "";
    } catch (_) {
      setStatus("Network error while uploading. Please try again.", "err");
    } finally {
      busy = false;
      zipSubmit.disabled = !(zipInput.files && zipInput.files[0]);
    }
  }

  async function walkEntry(entry, prefix, mode, out) {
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
    if (mode === "top") {
      if (low === "data") nextMode = "data";
      else if (low === "replays") nextMode = "replays";
      else if (low === "save backups" || low === "save_backups") nextMode = "save_backups";
      else nextMode = "volleyball";
    } else if (mode === "volleyball") {
      if (low === "volleyball") nextMode = "volleyball";
      else if (low === "data") nextMode = "data";
      else if (low === "replays") nextMode = "replays";
      else if (low === "save backups" || low === "save_backups") nextMode = "save_backups";
    } else if (mode === "data" && low === "flagged") {
      nextMode = "flagged";
    } else if (mode === "save_backups") {
      nextMode = "save_backups";
    }
    if (!nextMode) return;

    const reader = entry.createReader();
    const children = [];
    while (true) {
      const batch = await new Promise((res, rej) => reader.readEntries(res, rej));
      if (!batch.length) break;
      children.push(...batch);
    }
    for (const ch of children) await walkEntry(ch, rel, nextMode, out);
  }

  copyBtn.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(WIN_FOLDER_PATH);
    } catch (_) {
      const ta = document.createElement("textarea");
      ta.value = WIN_FOLDER_PATH;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      ta.remove();
    }
    copyBtn.textContent = "Copied";
    clearTimeout(copyTimer);
    copyTimer = setTimeout(() => { copyBtn.textContent = "Copy path"; }, 2000);
  });

  folderInput.addEventListener("change", () => {
    const files = folderInput.files ? Array.from(folderInput.files) : [];
    if (files.length) runUploadFolder(files);
  });

  ["dragenter", "dragover"].forEach(ev => folderDrop.addEventListener(ev, e => {
    e.preventDefault();
    folderDrop.classList.add("is-dragover");
  }));
  ["dragleave", "drop"].forEach(ev => folderDrop.addEventListener(ev, e => {
    e.preventDefault();
    folderDrop.classList.remove("is-dragover");
  }));
  folderDrop.addEventListener("drop", async e => {
    if (busy) return;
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
  });

  zipInput.addEventListener("change", () => {
    zipSubmit.disabled = busy || !(zipInput.files && zipInput.files[0]);
    setStatus("");
  });
  zipSubmit.addEventListener("click", () => runUploadZip(zipInput.files && zipInput.files[0]));

  document.querySelectorAll("#open-upload, [data-open-upload]").forEach(btn => {
    btn.addEventListener("click", () => uploadModal.classList.remove("hidden"));
  });
  document.getElementById("close-upload").addEventListener("click", () => uploadModal.classList.add("hidden"));
  uploadModal.addEventListener("click", e => { if (e.target === uploadModal) uploadModal.classList.add("hidden"); });
  document.addEventListener("keydown", e => {
    if (e.key === "Escape" && !uploadModal.classList.contains("hidden")) uploadModal.classList.add("hidden");
  });
})();
