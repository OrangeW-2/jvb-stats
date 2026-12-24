const __jvbVbrParser = (() => {
  const { createVbrInflateCore } =
    typeof __jvbVbrInflate !== "undefined" ? __jvbVbrInflate : globalThis.__jvbVbrInflate;

  function createVbrParserCore(inf) {
    const MAX_VBR_UNCOMP_BYTES = 32 * 1024 * 1024;
    const INITIAL_SLICE_BYTES = 131072;
    const FALLBACK_WIN_BYTES = 262144;

    const UNSAFE_OBJ_KEYS = new Set(["__proto__", "constructor", "prototype"]);
    const FORBIDDEN_KEYS = new Set([
      "chat", "cfg", "bindings", "seals", "achievements", "cosmetics",
      "settings", "ui_prefs", "steam_token", "token", "auth_token",
      "password", "frames", "pose_frames", "poses"
    ]);
    const PBP_SFX = new Set([
      "spike", "swing", "hit_soft", "hit_medium", "hit_hard",
      "block_hard", "block_soft", "block_break"
    ]);
    const COORD_KEYS = { burst: "d", bigspike: "d", combo_burst: "d", fx_impact: "a" };
    const F_COUNTS = new Uint8Array([0, 0, 0, 0, 0, 2, 0, 4, 0, 3, 0, 6, 4, 0, 4, 4, 6, 9, 12, 16]);
    const I_COUNTS = new Uint8Array([0, 0, 0, 0, 0, 0, 2, 0, 4, 0, 3, 0, 0, 4, 0, 0, 0, 0, 0, 0]);
    const utf8Lossy = new TextDecoder("utf-8");

    function round4(v) {
      const n = Number(v);
      return Number.isFinite(n) ? Math.round(n * 10000) / 10000 : 0;
    }

    function numVal(v) {
      const n = Number(v);
      return Number.isFinite(n) ? n : 0;
    }

    function vec3(raw) {
      if (!Array.isArray(raw) || raw.length !== 3) return null;
      const [x, y, z] = raw;
      return (typeof x === "number" && Number.isFinite(x) &&
              typeof y === "number" && Number.isFinite(y) &&
              typeof z === "number" && Number.isFinite(z))
        ? [round4(x), round4(y), round4(z)] : null;
    }

    const r2 = v => { const n = Number(v); return Number.isFinite(n) ? Math.round(n * 100) / 100 : 0; };
    function coordEvent(et, kind, dd) {
      const cd = {};
      if (dd && typeof dd === "object" && !Array.isArray(dd)) {
        const p = kind !== "fsquash" ? vec3(dd.p) : null;
        if (p) cd.p = p;
        const vk = COORD_KEYS[kind], v = vk ? vec3(dd[vk]) : null;
        if (v) cd[vk] = v;
        if ((kind === "bigspike" || kind === "combo_burst") && typeof dd.t === "number" && Number.isInteger(dd.t)) cd.t = dd.t;
        else if (kind === "fx_impact" && typeof dd.hv === "boolean") cd.hv = dd.hv;
        else if (kind === "gust" && typeof dd.h === "number" && Number.isFinite(dd.h)) cd.h = round4(dd.h);
        else if (kind === "fsquash" && typeof dd.s === "number" && Number.isFinite(dd.s)) cd.s = round4(dd.s);
      }
      return Object.keys(cd).length ? { t: et, k: kind, d: cd } : { t: et, k: kind };
    }

    function burstEvent(et, dd) {
      const cd = {};
      if (dd && typeof dd === "object" && !Array.isArray(dd)) {
        if ("s" in dd) cd.s = numVal(dd.s);
        const p = vec3(dd.p);
        if (p) cd.p = p;
        const v = vec3(dd.d);
        if (v) { cd.d = v; cd.vy = v[1]; cd.vz = v[2]; }
        else {
          if (Array.isArray(dd.d) && dd.d.length > 1) cd.vy = round4(numVal(dd.d[1]));
          else if ("vy" in dd) cd.vy = round4(numVal(dd.vy));
          if (Array.isArray(dd.d) && dd.d.length > 2) cd.vz = round4(numVal(dd.d[2]));
          else if ("vz" in dd) cd.vz = round4(numVal(dd.vz));
        }
        if (typeof dd.slot === "number" && Number.isInteger(dd.slot) && dd.slot >= 0) cd.slot = dd.slot;
      }
      return { t: et, k: "burst", d: cd };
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

    function scrubEventObj(ev) {
      if (!ev || typeof ev !== "object" || ev.k == null) return null;
      const kind = String(ev.k), et = round4(ev.t);
      const dd = ev.d && typeof ev.d === "object" && !Array.isArray(ev.d) ? ev.d : null;
      if (kind === "point") return sanitizeJsonVal(ev);
      if (kind === "seat") {
        const ce = { t: et, k: "seat" };
        if (dd) {
          const cd = Object.create(null);
          for (const dk of Object.keys(dd)) {
            if (!UNSAFE_OBJ_KEYS.has(dk) && dk !== "cfg" && !FORBIDDEN_KEYS.has(dk.toLowerCase())) cd[dk] = sanitizeJsonVal(dd[dk]);
          }
          ce.d = cd;
        }
        return ce;
      }
      if (kind === "combo") {
        const cd = {};
        if (dd) {
          if ("s" in dd) cd.s = sanitizeJsonVal(dd.s);
          if ("n" in dd) cd.n = sanitizeJsonVal(dd.n);
          if ("f" in dd) cd.f = sanitizeJsonVal(dd.f);
        }
        return { t: et, k: "combo", d: cd };
      }
      if (kind === "burst") return burstEvent(et, dd);
      if (kind === "bigspike" || kind === "fx_impact" || kind === "combo_burst" || kind === "gust" || kind === "fsquash" || kind === "crack") return coordEvent(et, kind, dd);
      if (kind === "shock") return { t: et, k: "shock" };
      if (kind === "float" && dd && String(dd.t || "") === "block broken!") {
        const cd = { t: "block broken!" };
        if ("s" in dd) cd.s = sanitizeJsonVal(dd.s);
        return { t: et, k: "float", d: cd };
      }
      if (kind === "sfx" && dd && PBP_SFX.has(String(dd.n || ""))) {
        const sn = String(dd.n), cd = { n: sn };
        if (sn === "spike" && "db" in dd) cd.db = numVal(dd.db);
        return { t: et, k: "sfx", d: cd };
      }
      return null;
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
        let s;
        if (n === 0) s = "";
        else if (n <= 24) {
          const b = this.buf, p = this.pos;
          let ascii = true;
          for (let i = 0; i < n; i++) if (b[p + i] >= 128) { ascii = false; break; }
          s = ascii ? String.fromCharCode.apply(null, b.subarray(p, p + n)) : utf8Lossy.decode(b.subarray(p, p + n));
        } else {
          s = utf8Lossy.decode(this.buf.subarray(this.pos, this.pos + n));
        }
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
      skipRareVal(t, dbl) {
        if (t < 20 && F_COUNTS[t]) { const sz = F_COUNTS[t] * (dbl ? 8 : 4); this.ensure(sz); this.pos += sz; return; }
        if (t < 20 && I_COUNTS[t]) { const sz = I_COUNTS[t] * 4; this.ensure(sz); this.pos += sz; return; }
        if (t === 22) {
          const npLen = this.i32();
          if ((npLen & 0xc0000000) !== 0) {
            const nc = this.validateCount(npLen & 0x3fffffff, 4), sc = this.validateCount(this.i32(), 4);
            this.i32();
            for (let i = 0; i < nc + sc; i++) {
              const pad = (this.validateCount(this.i32(), 1) + 3) & ~3;
              this.ensure(pad); this.pos += pad;
            }
            return;
          }
          const pad = (this.validateCount(npLen, 1) + 3) & ~3;
          this.ensure(pad); this.pos += pad; return;
        }
        if (t === 23) { this.ensure(8); this.pos += 8; return; }
        if (t === 29) { const pad = (this.validateCount(this.i32(), 1) + 3) & ~3; this.ensure(pad); this.pos += pad; return; }
        if (t === 30) { const c = this.validateCount(this.i32(), 4); this.ensure(c * 4); this.pos += c * 4; return; }
        if (t === 31) { const c = this.validateCount(this.i32(), 8); this.ensure(c * 8); this.pos += c * 8; return; }
        if (t === 32 || t === 33) { const sz = t === 33 ? 8 : 4, c = this.validateCount(this.i32(), sz); this.ensure(c * sz); this.pos += c * sz; return; }
        if (t === 34) {
          const c = this.validateCount(this.i32(), 4);
          for (let i = 0; i < c; i++) { const pad = (this.validateCount(this.i32(), 1) + 3) & ~3; this.ensure(pad); this.pos += pad; }
          return;
        }
        if (t === 35 || t === 36 || t === 37 || t === 38) {
          const stride = t === 35 ? 2 : (t === 36 ? 3 : 4), sz = (t === 37 ? false : dbl) ? 8 : 4;
          const total = this.validateCount(this.i32(), stride * sz) * stride;
          this.ensure(total * sz); this.pos += total * sz; return;
        }
        throw new Error(`Unsupported Godot Variant type ${t}`);
      }
      skipVal(depth) {
        if (depth > 64) throw new Error("Godot Variant depth exceeded");
        const dv = this.dv, limit = this.limit;
        let p = this.pos;
        if (p + 4 > limit) throw new Error("Unexpected end of Godot Variant data");
        const hdr = dv.getUint32(p, true); p += 4;
        const t = hdr & 0xffff, dbl = (hdr >>> 16) & 1;
        if (t === 0) { this.pos = p; return; }
        if (t === 1) { if (p + 4 > limit) throw new Error("Unexpected end of Godot Variant data"); this.pos = p + 4; return; }
        if (t === 2 || t === 3) { const sz = dbl ? 8 : 4; if (p + sz > limit) throw new Error("Unexpected end of Godot Variant data"); this.pos = p + sz; return; }
        if (t === 4 || t === 21) {
          if (p + 4 > limit) throw new Error("Unexpected end of Godot Variant data");
          const n = dv.getInt32(p, true); p += 4;
          if (n < 0 || n > limit - p) throw new Error(`Invalid Godot collection length: ${n}`);
          const pad = (n + 3) & ~3;
          if (p + pad > limit) throw new Error("Unexpected end of Godot Variant data");
          this.pos = p + pad; return;
        }
        if (t === 9) { const sz = dbl ? 24 : 12; if (p + sz > limit) throw new Error("Unexpected end of Godot Variant data"); this.pos = p + sz; return; }
        if (t === 5) { const sz = dbl ? 16 : 8; if (p + sz > limit) throw new Error("Unexpected end of Godot Variant data"); this.pos = p + sz; return; }
        if (t === 20) { if (p + 16 > limit) throw new Error("Unexpected end of Godot Variant data"); this.pos = p + 16; return; }
        if (t === 27) {
          if (p + 4 > limit) throw new Error("Unexpected end of Godot Variant data");
          const count = dv.getUint32(p, true) & 0x7fffffff; p += 4;
          if (count > ((limit - p) >>> 3)) throw new Error(`Invalid Godot collection length: ${count}`);
          let rem = count * 2;
          while (rem > 0) {
            rem--;
            if (p + 4 > limit) throw new Error("Unexpected end of Godot Variant data");
            const h = dv.getUint32(p, true); p += 4;
            const vt = h & 0xffff, vd = (h >>> 16) & 1;
            if (vt === 4 || vt === 21) {
              if (p + 4 > limit) throw new Error("Unexpected end of Godot Variant data");
              const n = dv.getInt32(p, true); p += 4;
              if (n < 0 || n > limit - p) throw new Error(`Invalid Godot collection length: ${n}`);
              p += (n + 3) & ~3;
            } else if (vt === 9) { p += vd ? 24 : 12; }
            else if (vt === 2 || vt === 3) { p += vd ? 8 : 4; }
            else if (vt === 20) { p += 16; }
            else if (vt === 5) { p += vd ? 16 : 8; }
            else if (vt === 1) { p += 4; }
            else if (vt === 0) { /* null */ }
            else {
              this.pos = p - 4;
              this.skipVal(depth + 1);
              p = this.pos;
              continue;
            }
            if (p > limit) throw new Error("Unexpected end of Godot Variant data");
          }
          this.pos = p; return;
        }
        if (t === 28) {
          if (p + 4 > limit) throw new Error("Unexpected end of Godot Variant data");
          const count = dv.getUint32(p, true) & 0x7fffffff; this.pos = p + 4;
          this.validateCount(count, 4);
          for (let i = 0; i < count; i++) this.skipVal(depth + 1);
          return;
        }
        this.pos = p;
        this.skipRareVal(t, dbl);
      }
      readVal(depth) {
        if (depth > 64) throw new Error("Godot Variant depth exceeded");
        const hdr = this.u32(), t = hdr & 0xffff, dbl = ((hdr >>> 16) & 1) !== 0;
        if (t === 0) return null;
        if (t === 1) return this.u32() !== 0;
        if (t === 2) return dbl ? this.i64() : this.i32();
        if (t === 3) return this.fnum(dbl);
        if (t === 4 || t === 21) return this.readStr();
        if (t < 20 && F_COUNTS[t]) return this.readFloats(F_COUNTS[t], dbl);
        if (t < 20 && I_COUNTS[t]) return this.readInts(I_COUNTS[t]);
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
          const pad = (this.validateCount(npLen, 1) + 3) & ~3;
          this.ensure(pad); this.pos += pad; return "";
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
          const count = this.validateCount(this.i32(), 1), pad = (count + 3) & ~3;
          this.ensure(pad);
          const arr = Array.from(this.buf.subarray(this.pos, this.pos + count));
          this.pos += pad; return arr;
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
      readSfxEvent(tVal) {
        const dv = this.dv, buf = this.buf, limit = this.limit;
        let p = this.pos;
        if (p + 4 > limit) throw new Error("Unexpected end of Godot Variant data");
        if ((dv.getUint32(p, true) & 0xffff) !== 27) { this.skipVal(2); return null; }
        p += 4;
        if (p + 4 > limit) throw new Error("Unexpected end of Godot Variant data");
        const dm = dv.getUint32(p, true) & 0x7fffffff; p += 4;
        if (dm > ((limit - p) >>> 3)) throw new Error(`Invalid Godot collection length: ${dm}`);
        let sfxName = null, dbVal = 0, hasDb = false;
        for (let j = 0; j < dm; j++) {
          if (p + 4 > limit) throw new Error("Unexpected end of Godot Variant data");
          if ((dv.getUint32(p, true) & 0xffff) === 4) {
            p += 4;
            if (p + 4 > limit) throw new Error("Unexpected end of Godot Variant data");
            const kl = dv.getInt32(p, true); p += 4;
            if (kl < 0 || kl > limit - p) throw new Error(`Invalid Godot collection length: ${kl}`);
            const ko = p, kPad = (kl + 3) & ~3;
            if (p + kPad > limit) throw new Error("Unexpected end of Godot Variant data");
            p += kPad;
            if (kl === 1 && buf[ko] === 0x6e) {
              if (p + 4 > limit) throw new Error("Unexpected end of Godot Variant data");
              if ((dv.getUint32(p, true) & 0xffff) === 4) {
                p += 4;
                if (p + 4 > limit) throw new Error("Unexpected end of Godot Variant data");
                const vl = dv.getInt32(p, true); p += 4;
                if (vl < 0 || vl > limit - p) throw new Error(`Invalid Godot collection length: ${vl}`);
                const vo = p, vPad = (vl + 3) & ~3;
                if (p + vPad > limit) throw new Error("Unexpected end of Godot Variant data");
                p += vPad;
                const vb0 = vl > 0 ? buf[vo] : 0;
                if ((vl === 5 && vb0 === 0x73) || (vl === 8 && vb0 === 0x68) ||
                    (vl === 10 && (vb0 === 0x68 || vb0 === 0x62)) || (vl === 11 && vb0 === 0x62)) {
                  const s = String.fromCharCode.apply(null, buf.subarray(vo, vo + vl));
                  sfxName = PBP_SFX.has(s) ? s : null;
                } else sfxName = null;
              } else {
                this.pos = p;
                const s = String(this.readVal(3) || "");
                p = this.pos;
                sfxName = PBP_SFX.has(s) ? s : null;
              }
            } else if (kl === 2 && buf[ko] === 0x64 && buf[ko + 1] === 0x62) {
              this.pos = p; dbVal = numVal(this.readVal(3)); hasDb = true; p = this.pos;
            } else {
              this.pos = p; this.skipVal(3); p = this.pos;
            }
          } else {
            this.pos = p; this.skipVal(3); this.skipVal(3); p = this.pos;
          }
        }
        this.pos = p;
        if (sfxName === null) return null;
        const cd = { n: sfxName };
        if (sfxName === "spike" && hasDb) cd.db = dbVal;
        return { t: round4(tVal), k: "sfx", d: cd };
      }
      readKeptEvent(kLen, kOff, tVal) {
        const b = this.buf, b0 = b[kOff];
        if (kLen === 4 && b0 === 0x67 && b[kOff + 1] === 0x75 && b[kOff + 2] === 0x73 && b[kOff + 3] === 0x74) return coordEvent(round4(tVal), "gust", this.readVal(2));
        if (kLen === 4 && b0 === 0x73 && b[kOff + 1] === 0x65 && b[kOff + 2] === 0x61 && b[kOff + 3] === 0x74) {
          const dd = this.readVal(2), ce = { t: round4(tVal), k: "seat" };
          if (dd && typeof dd === "object" && !Array.isArray(dd)) {
            const cd = Object.create(null);
            for (const dk of Object.keys(dd)) if (!UNSAFE_OBJ_KEYS.has(dk) && dk !== "cfg" && !FORBIDDEN_KEYS.has(dk.toLowerCase())) cd[dk] = sanitizeJsonVal(dd[dk]);
            ce.d = cd;
          }
          return ce;
        }
        if (kLen === 5) {
          if (b0 === 0x70 && b[kOff + 1] === 0x6f && b[kOff + 2] === 0x69 && b[kOff + 3] === 0x6e && b[kOff + 4] === 0x74) {
            const dd = this.readVal(2), obj = Object.create(null);
            obj.t = sanitizeJsonVal(tVal); obj.k = "point"; obj.d = sanitizeJsonVal(dd);
            return obj;
          }
          if (b0 === 0x63 && b[kOff + 1] === 0x6f && b[kOff + 2] === 0x6d && b[kOff + 3] === 0x62 && b[kOff + 4] === 0x6f) {
            const dd = this.readVal(2), cd = {};
            if (dd && typeof dd === "object" && !Array.isArray(dd)) {
              if ("s" in dd) cd.s = sanitizeJsonVal(dd.s);
              if ("n" in dd) cd.n = sanitizeJsonVal(dd.n);
              if ("f" in dd) cd.f = sanitizeJsonVal(dd.f);
            }
            return { t: round4(tVal), k: "combo", d: cd };
          }
          if (b0 === 0x62 && b[kOff + 1] === 0x75 && b[kOff + 2] === 0x72 && b[kOff + 3] === 0x73 && b[kOff + 4] === 0x74) {
            return burstEvent(round4(tVal), this.readVal(2));
          }
          if (b0 === 0x73 && b[kOff + 1] === 0x68 && b[kOff + 2] === 0x6f && b[kOff + 3] === 0x63 && b[kOff + 4] === 0x6b) {
            this.skipVal(2); return { t: round4(tVal), k: "shock" };
          }
          if (b0 === 0x63 && b[kOff + 1] === 0x72 && b[kOff + 2] === 0x61 && b[kOff + 3] === 0x63 && b[kOff + 4] === 0x6b) return coordEvent(round4(tVal), "crack", this.readVal(2));
          if (b0 === 0x66 && b[kOff + 1] === 0x6c && b[kOff + 2] === 0x6f && b[kOff + 3] === 0x61 && b[kOff + 4] === 0x74) {
            const dd = this.readVal(2);
            if (dd && typeof dd === "object" && !Array.isArray(dd) && String(dd.t || "") === "block broken!") {
              const cd = { t: "block broken!" };
              if ("s" in dd) cd.s = sanitizeJsonVal(dd.s);
              return { t: round4(tVal), k: "float", d: cd };
            }
            return null;
          }
        } else if (kLen === 7 && b0 === 0x66 && b[kOff + 1] === 0x73 && b[kOff + 2] === 0x71 && b[kOff + 3] === 0x75 && b[kOff + 4] === 0x61 && b[kOff + 5] === 0x73 && b[kOff + 6] === 0x68) {
          return coordEvent(round4(tVal), "fsquash", this.readVal(2));
        } else if (kLen === 8 && b0 === 0x62 && b[kOff + 1] === 0x69 && b[kOff + 2] === 0x67 && b[kOff + 3] === 0x73 &&
                   b[kOff + 4] === 0x70 && b[kOff + 5] === 0x69 && b[kOff + 6] === 0x6b && b[kOff + 7] === 0x65) {
          return coordEvent(round4(tVal), "bigspike", this.readVal(2));
        } else if (kLen === 9 && b0 === 0x66 && b[kOff + 1] === 0x78 && b[kOff + 2] === 0x5f && b[kOff + 3] === 0x69 &&
                   b[kOff + 4] === 0x6d && b[kOff + 5] === 0x70 && b[kOff + 6] === 0x61 && b[kOff + 7] === 0x63 && b[kOff + 8] === 0x74) {
          return coordEvent(round4(tVal), "fx_impact", this.readVal(2));
        } else if (kLen === 11 && b0 === 0x63 && b[kOff + 1] === 0x6f && b[kOff + 2] === 0x6d && b[kOff + 3] === 0x62 &&
                   b[kOff + 4] === 0x6f && b[kOff + 5] === 0x5f && b[kOff + 6] === 0x62 && b[kOff + 7] === 0x75 &&
                   b[kOff + 8] === 0x72 && b[kOff + 9] === 0x73 && b[kOff + 10] === 0x74) {
          return coordEvent(round4(tVal), "combo_burst", this.readVal(2));
        }
        this.skipVal(2);
        return null;
      }
      readScrubbedEvents() {
        const blen = this.u32(), end = Math.min(this.pos + blen, this.limit);
        const dv = this.dv, buf = this.buf;
        if ((this.u32() & 0xffff) !== 28) { this.pos = end; return []; }
        const count = this.validateCount(this.u32() & 0x7fffffff, 4);
        const events = [];
        for (let i = 0; i < count; i++) {
          const itemStart = this.pos;
          if ((this.u32() & 0xffff) !== 27) { this.pos = itemStart; this.skipVal(1); continue; }
          const m = this.validateCount(this.u32() & 0x7fffffff, 8);
          let p = this.pos;
          if (m === 3 && p + 24 <= end && dv.getUint32(p, true) === 4 && dv.getInt32(p + 4, true) === 1 && buf[p + 8] === 0x74) {
            p += 12;
            const thdr = dv.getUint32(p, true), tt = thdr & 0xffff, tSz = (thdr >>> 16) & 1 ? 12 : 8;
            let tVal, tOk = (tt === 3 || tt === 2) && p + tSz <= end;
            if (tOk) {
              tVal = tt === 3
                ? (tSz === 12 ? dv.getFloat64(p + 4, true) : dv.getFloat32(p + 4, true))
                : (tSz === 12 ? Number(dv.getBigInt64(p + 4, true)) : dv.getInt32(p + 4, true));
              p += tSz;
            }
            if (tOk && p + 20 <= end && dv.getUint32(p, true) === 4 && dv.getInt32(p + 4, true) === 1 &&
                buf[p + 8] === 0x6b && (dv.getUint32(p + 12, true) & 0xffff) === 4) {
              const kLen = dv.getInt32(p + 16, true), kOff = p + 20, kPad = (kLen + 3) & ~3;
              if (kLen >= 0 && kOff + kPad + 12 <= end) {
                p = kOff + kPad;
                if (dv.getUint32(p, true) === 4 && dv.getInt32(p + 4, true) === 1 && buf[p + 8] === 0x64) {
                  this.pos = p + 12;
                  let evOut = null;
                  if (kLen === 3 && buf[kOff] === 0x73 && buf[kOff + 1] === 0x66 && buf[kOff + 2] === 0x78) {
                    evOut = this.readSfxEvent(tVal);
                  } else if (kLen === 4 || kLen === 5 || kLen === 7 || kLen === 8 || kLen === 9 || kLen === 11) {
                    evOut = this.readKeptEvent(kLen, kOff, tVal);
                  } else {
                    this.skipVal(2);
                  }
                  if (evOut) events.push(evOut);
                  continue;
                }
              }
            }
          }
          this.pos = itemStart;
          const cleaned = scrubEventObj(this.readVal(1));
          if (cleaned) events.push(cleaned);
        }
        this.pos = end;
        return events;
      }
    }

    const outBufPool = [];
    function acquireOutSlot() {
      if (outBufPool.length) return outBufPool.pop();
      const buf = new Uint8Array(2 * 1024 * 1024);
      return { buf, u32: new Uint32Array(buf.buffer), dv: new DataView(buf.buffer) };
    }
    function growOutSlot(slot, have, minCap, exact) {
      let cap = exact ? ((minCap + 65535) & ~65535) : slot.buf.length * 2;
      while (cap < minCap) cap *= 2;
      cap = Math.min(MAX_VBR_UNCOMP_BYTES, cap);
      if (cap < minCap) throw new Error("Oversized VBR header section");
      const grown = new Uint8Array(cap);
      if (have > 0) grown.set(slot.buf.subarray(0, have));
      slot.buf = grown;
      slot.u32 = new Uint32Array(grown.buffer);
      slot.dv = new DataView(grown.buffer);
    }

    async function parseVbrFile(file, opts) {
      if (file.size < 20) throw new Error("Truncated .vbr file");
      const initLen = Math.min(file.size, INITIAL_SLICE_BYTES);
      const initBuf = new Uint8Array(await file.slice(0, initLen).arrayBuffer());
      if (initBuf[0] !== 0x47 || initBuf[1] !== 0x43 || initBuf[2] !== 0x50 || initBuf[3] !== 0x46) throw new Error("Bad GCPF magic");
      const hdv = new DataView(initBuf.buffer, initBuf.byteOffset, 16);
      const cmode = hdv.getUint32(4, true), bsize = hdv.getUint32(8, true), total = hdv.getUint32(12, true);
      if (cmode !== 3 || bsize === 0) throw new Error(`Unsupported GCPF mode=${cmode}`);
      const bc = Math.floor(total / bsize) + 1, dataStart = 16 + 4 * bc;
      if (bc <= 0 || dataStart > file.size) throw new Error("Invalid GCPF block table");

      const tableBuf = initLen < dataStart ? new Uint8Array(await file.slice(0, dataStart).arrayBuffer()) : initBuf;
      const csDv = new DataView(tableBuf.buffer, tableBuf.byteOffset + 16, 4 * bc), csizes = new Uint32Array(bc);
      for (let i = 0; i < bc; i++) csizes[i] = csDv.getUint32(i * 4, true);

      const slot = acquireOutSlot();
      try {
        let have = 0, filePos = dataStart, winStart = 0, winBuf = initBuf;
        let pMetaEnd = -1, pSlotsEnd = -1, targetLen = -1, formatVer = 0, meta = null, metaChecked = false, bi = 0;

        while (bi < bc && targetLen < 0) {
          const cs = csizes[bi];
          if (cs > MAX_VBR_UNCOMP_BYTES) throw new Error("Oversized GCPF block");
          if (filePos < winStart || (filePos - winStart) + cs > winBuf.length) {
            const readLen = Math.min(file.size - filePos, Math.max(FALLBACK_WIN_BYTES, cs));
            if (readLen < cs) throw new Error("Truncated GCPF block");
            winStart = filePos;
            winBuf = new Uint8Array(await file.slice(filePos, filePos + readLen).arrayBuffer());
          }
          const sOff = filePos - winStart;
          if (cs >= 18) {
            const blkIsize = (winBuf[sOff + cs - 4] | (winBuf[sOff + cs - 3] << 8)
              | (winBuf[sOff + cs - 2] << 16) | (winBuf[sOff + cs - 1] << 24)) >>> 0;
            if (have + blkIsize > MAX_VBR_UNCOMP_BYTES) throw new Error("Oversized VBR header section");
            if (have + blkIsize > slot.buf.length) growOutSlot(slot, have, have + blkIsize, false);
          }
          have = inf.inflateGzipBlock(winBuf, sOff, sOff + cs, slot.buf, slot.u32, slot.dv, have, MAX_VBR_UNCOMP_BYTES);
          filePos += cs; bi++;

          if (pMetaEnd < 0 && have >= 12) {
            if (slot.buf[0] !== 0x56 || slot.buf[1] !== 0x42 || slot.buf[2] !== 0x52 || slot.buf[3] !== 0x50) throw new Error("Bad VBRP magic");
            formatVer = slot.dv.getUint32(4, true);
            pMetaEnd = 12 + slot.dv.getUint32(8, true);
            if (pMetaEnd > MAX_VBR_UNCOMP_BYTES) throw new Error("Oversized VBR header section");
          }
          if (!metaChecked && pMetaEnd >= 0 && have >= pMetaEnd) {
            metaChecked = true;
            meta = new GodotVarReader(slot.buf, 8, have).readVar();
            if (!meta || typeof meta !== "object" || !meta.online) return null;
          }
          if (pSlotsEnd < 0 && pMetaEnd >= 0 && have >= pMetaEnd + 4) {
            pSlotsEnd = pMetaEnd + 4 + slot.dv.getUint32(pMetaEnd, true);
            if (pSlotsEnd > MAX_VBR_UNCOMP_BYTES) throw new Error("Oversized VBR header section");
          }
          if (targetLen < 0 && pSlotsEnd >= 0 && have >= pSlotsEnd + 4) {
            targetLen = pSlotsEnd + 4 + slot.dv.getUint32(pSlotsEnd, true);
            if (targetLen > MAX_VBR_UNCOMP_BYTES) throw new Error("Oversized VBR header section");
          }
        }

        while (targetLen >= 0 && have < targetLen && bi < bc) {
          const estMore = Math.max(1, Math.ceil((targetLen - have) / bsize));
          const batchEnd = Math.min(bc, bi + estMore);
          let remComp = 0;
          for (let k = bi; k < batchEnd; k++) {
            const cs = csizes[k];
            if (cs > MAX_VBR_UNCOMP_BYTES) throw new Error("Oversized GCPF block");
            remComp += cs;
          }
          if (filePos + remComp > file.size) throw new Error("Truncated GCPF block");

          let remBuf, rOff;
          if (filePos >= winStart && (filePos - winStart) + remComp <= winBuf.length) {
            remBuf = winBuf; rOff = filePos - winStart;
          } else {
            remBuf = new Uint8Array(await file.slice(filePos, filePos + remComp).arrayBuffer());
            rOff = 0;
          }
          if (targetLen + bsize > slot.buf.length) {
            growOutSlot(slot, have, Math.min(MAX_VBR_UNCOMP_BYTES, targetLen + bsize * 2), true);
          }
          for (; bi < batchEnd && have < targetLen; bi++) {
            const cs = csizes[bi];
            if (cs >= 18) {
              const blkIsize = (remBuf[rOff + cs - 4] | (remBuf[rOff + cs - 3] << 8)
                | (remBuf[rOff + cs - 2] << 16) | (remBuf[rOff + cs - 1] << 24)) >>> 0;
              if (have + blkIsize > MAX_VBR_UNCOMP_BYTES) throw new Error("Oversized VBR header section");
              if (have + blkIsize > slot.buf.length) growOutSlot(slot, have, have + blkIsize, false);
            }
            have = inf.inflateGzipBlock(remBuf, rOff, rOff + cs, slot.buf, slot.u32, slot.dv, have, MAX_VBR_UNCOMP_BYTES);
            rOff += cs; filePos += cs;
          }
        }

        if (targetLen < 0 || have < targetLen) throw new Error("Incomplete VBRP section");
        const cleanMeta = sanitizeJsonVal(meta) || {};
        const vr = new GodotVarReader(slot.buf, pMetaEnd, have);
        const rawSlots = vr.readVar();
        const events = vr.readScrubbedEvents();

        const slots = (Array.isArray(rawSlots) ? rawSlots : []).filter(s => s && typeof s === "object").map(s => {
          const cs = Object.create(null);
          for (const k of Object.keys(s)) {
            if (!UNSAFE_OBJ_KEYS.has(k) && k !== "cfg" && !FORBIDDEN_KEYS.has(k.toLowerCase())) cs[k] = sanitizeJsonVal(s[k]);
          }
          return cs;
        });

        const mtimeUtc = new Date(Number(file.lastModified || Date.now())).toISOString().replace(/\.\d{3}Z$/, "Z");
        const snaps = [];
        if (
          formatVer === 10 && slots.length > 0 && targetLen + 4 <= total &&
          await resolveStandaloneBurstSlots(file, inf, csizes, bsize, dataStart, total, targetLen, slot.buf, have, slots, events, Number(cleanMeta.duration || 0), snaps)
        ) {
          cleanMeta.blk_attr = 1;
        }
        const summary = { file: file.name, mtime_utc: mtimeUtc, format_version: formatVer, meta: cleanMeta, slots, events };
        if (snaps.length) summary.snaps = snaps;
        return opts && opts.asJson ? JSON.stringify(summary) : summary;
      } finally {
        outBufPool.push(slot);
      }
    }

    function findStandaloneBurstTargets(events, nSlots, slotSides) {
      const targets = [];
      let lastSide = 0, cur = [];
      const flush = raw => {
        let segIdx = 0, buf = [];
        const scanBuf = (b, ownT) => {
          let ownBi = -1;
          if (ownT !== null) {
            for (let bi = 0; bi < b.length; bi++) {
              if (b[bi].k === "burst" && Math.abs(numVal(b[bi].t) - ownT) <= 0.005) { ownBi = bi; break; }
            }
          }
          const seenBbSfx = new Set();
          for (let bi = 0; bi < b.length; bi++) {
            const ev = b[bi];
            if (ev.k !== "burst" || bi === ownBi || !ev.d || typeof ev.d !== "object") continue;
            if (typeof ev.d.slot === "number" && ev.d.slot >= 0) continue;
            const bt = numVal(ev.t), sfxs = new Set(), bbIdxs = [];
            let hasBbFloat = false;
            for (let j = 0; j < b.length; j++) {
              const x = b[j];
              if (Math.abs(numVal(x.t) - bt) > 0.01 || !x.d || typeof x.d !== "object") continue;
              if (x.k === "sfx" && typeof x.d.n === "string") {
                sfxs.add(x.d.n);
                if (x.d.n === "block_break") bbIdxs.push(j);
              } else if (x.k === "float" && x.d.t === "block broken!" && numVal(x.d.s, -1) >= 0) hasBbFloat = true;
            }
            const oppSide = lastSide === 1 || lastSide === -1 ? -lastSide : 0;
            if (sfxs.has("block_break")) {
              if (bbIdxs.length && bbIdxs.every(idx => seenBbSfx.has(idx))) continue;
              bbIdxs.forEach(idx => seenBbSfx.add(idx));
              if (!hasBbFloat) targets.push([ev, "block", oppSide]);
            } else if (sfxs.has("block_hard")) {
              targets.push([ev, "block", oppSide]);
            } else if (sfxs.has("hit_soft") && Math.abs(numVal(ev.d.s) - 0.8) <= 0.01 && !sfxs.has("block_soft")) {
              targets.push([ev, "carom", oppSide]);
            }
          }
        };
        let hasCombo = false;
        for (let i = 0; i < raw.length; i++) {
          const ev = raw[i];
          if (ev.k === "combo") {
            hasCombo = true;
            if (segIdx > 0) scanBuf(buf, numVal(ev.t));
            buf = []; segIdx++;
            const sIdx = ev.d && typeof ev.d === "object" ? Math.trunc(numVal(ev.d.s, -1)) : -1;
            if (sIdx >= 0 && sIdx < nSlots) lastSide = slotSides[sIdx];
          } else {
            buf.push(ev);
          }
        }
        if (hasCombo) scanBuf(buf, null);
      };
      for (let i = 0; i < events.length; i++) {
        const ev = events[i];
        if (!ev || ev.k === "seat") continue;
        if (ev.k === "point") { if (cur.length) flush(cur); cur = []; lastSide = 0; }
        else cur.push(ev);
      }
      if (cur.length) flush(cur);
      return targets;
    }

    async function resolveStandaloneBurstSlots(file, inf, csizes, bsize, dataStart, total, eventsEnd, headBuf, headLen, slots, events, duration, snapsOut) {
      const nSlots = slots.length, stride = 10 + 26 * nSlots, strideBytes = stride * 4;
      const bc = csizes.length, blockFileOffs = new Float64Array(bc);
      let accOff = dataStart;
      for (let i = 0; i < bc; i++) { blockFileOffs[i] = accOff; accOff += csizes[i]; }
      const blkCache = new Map();
      const scratch = new Uint8Array(Math.max(bsize * 2, 16384));
      const scratchU32 = new Uint32Array(scratch.buffer), scratchDv = new DataView(scratch.buffer);
      async function getBlk(bi) {
        if (blkCache.has(bi)) return blkCache.get(bi);
        const cs = csizes[bi], fOff = blockFileOffs[bi];
        if (bi < 0 || bi >= bc || fOff + cs > file.size || cs > MAX_VBR_UNCOMP_BYTES) return null;
        const comp = new Uint8Array(await file.slice(fOff, fOff + cs).arrayBuffer());
        let outLen;
        try { outLen = inf.inflateGzipBlock(comp, 0, cs, scratch, scratchU32, scratchDv, 0, scratch.length); }
        catch (_) { return null; }
        const copy = scratch.slice(0, outLen);
        if (blkCache.size >= 32) blkCache.delete(blkCache.keys().next().value);
        blkCache.set(bi, copy);
        return copy;
      }
      const tmp = new Uint8Array(strideBytes);
      const tmpDv = new DataView(tmp.buffer);
      async function readBytes(pos, len) {
        if (pos + len <= headLen) return headBuf.subarray(pos, pos + len);
        const dst = len === strideBytes ? tmp : new Uint8Array(len);
        let cur = pos, written = 0;
        while (written < len) {
          const bi = Math.floor(cur / bsize);
          const blk = await getBlk(bi);
          if (!blk) return null;
          const inner = cur - bi * bsize, take = Math.min(len - written, blk.length - inner);
          if (take <= 0) return null;
          dst.set(blk.subarray(inner, inner + take), written);
          cur += take; written += take;
        }
        return dst;
      }
      const cntBytes = await readBytes(eventsEnd, 4);
      if (!cntBytes) return false;
      const cnt = new DataView(cntBytes.buffer, cntBytes.byteOffset, 4).getUint32(0, true);
      if (cnt === 0 || cnt % stride !== 0 || eventsEnd + 4 + cnt * 4 !== total) return false;
      const slotSides = slots.map(s => Math.trunc(numVal(s.side, 0)));
      const targets = findStandaloneBurstTargets(events, nSlots, slotSides);
      const nFrames = cnt / stride, fStart = eventsEnd + 4;
      const readFrame = async fi => {
        const b = await readBytes(fStart + fi * strideBytes, strideBytes);
        return b ? (b === tmp ? tmpDv : new DataView(b.buffer, b.byteOffset, strideBytes)) : null;
      };
      const f0 = await readFrame(0);
      if (!f0) return false;
      const fEnd = nFrames > 1 ? await readFrame(nFrames - 1) : f0;
      if (!fEnd) return false;
      const t0 = f0.getFloat32(0, true), tEnd = fEnd.getFloat32(0, true), span = tEnd - t0;
      const fps = span > 1 ? (nFrames - 1) / span : (duration > 1 ? nFrames / duration : 30);
      const estIdx = async tEv => {
        let est = Math.max(0, Math.min(nFrames - 1, Math.round((tEv - t0) * fps)));
        let dv = await readFrame(est); if (!dv) return -1;
        const ft = dv.getFloat32(0, true);
        if (Math.abs(ft - tEv) > 0.05) { est = Math.max(0, Math.min(nFrames - 1, est + Math.round((tEv - ft) * fps))); dv = await readFrame(est); if (!dv) return -1; }
        return est;
      };
      for (let ti = 0; ti < targets.length; ti++) {
        const [ev, kind, oppSide] = targets[ti], tEv = numVal(ev.t);
        let est = await estIdx(tEv); if (est < 0) return false;
        const dv0 = await readFrame(est); if (!dv0) return false;
        if (est < nFrames - 1 && dv0.getFloat32(0, true) < tEv) est++;
        let bestSlot = -1, bestScore = Infinity;
        for (let fi = Math.max(0, est - 1), hi = Math.min(nFrames - 1, est); fi <= hi; fi++) {
          const fdv = await readFrame(fi); if (!fdv) return false;
          const bx = fdv.getFloat32(8, true), by = fdv.getFloat32(12, true), bz = fdv.getFloat32(16, true);
          for (let s = 0; s < nSlots; s++) {
            if (oppSide && slotSides[s] !== oppSide) continue;
            const bOff = (10 + 26 * s) * 4, px = fdv.getFloat32(bOff, true), py = fdv.getFloat32(bOff + 4, true), pz = fdv.getFloat32(bOff + 8, true);
            const dx = px - bx, dz = pz - bz;
            const score = kind === "carom" ? dx * dx + dz * dz : Math.sqrt(dx * dx + (py + 1.8 - by) ** 2 + dz * dz) - (fdv.getFloat32(bOff + 88, true) > 0 && py > 0.25 ? 1.0 : 0.0);
            if (score < bestScore) { bestScore = score; bestSlot = s; }
          }
        }
        if (bestSlot >= 0) ev.d.slot = bestSlot;
      }
      if (snapsOut) {
        const seen = new Set(), sReqs = [];
        const addReq = (t, k) => { const tk = Math.round(numVal(t) * 1000), key = `${tk}:${k}`; if (!seen.has(key)) { seen.add(key); sReqs.push([tk / 1000, k]); } };
        for (let i = 0; i < events.length; i++) { const e = events[i]; if (e.k === "combo") addReq(e.t, "c"); else if (e.k === "gust" || e.k === "fsquash") addReq(e.t, "f"); }
        for (let i = 0; i < targets.length; i++) addReq(targets[i][0].t, "b");
        sReqs.sort((a, b) => a[0] - b[0]);
        for (let i = 0; i < sReqs.length && snapsOut.length < 5000; i++) {
          const [tEv, sk] = sReqs[i], est = await estIdx(tEv); if (est < 0) break;
          let bestFi = est, bestDt = Infinity;
          for (let fi = Math.max(0, est - 1), hi = Math.min(nFrames - 1, est + 1); fi <= hi; fi++) {
            const ndv = await readFrame(fi); if (!ndv) continue;
            const dt = Math.abs(ndv.getFloat32(0, true) - tEv); if (dt < bestDt) { bestDt = dt; bestFi = fi; }
          }
          const fdv = await readFrame(bestFi); if (!fdv) break;
          const pls = [];
          for (let s = 0; s < nSlots && pls.length < 16; s++) {
            const bOff = (10 + 26 * s) * 4, py = fdv.getFloat32(bOff + 4, true); if (py <= -10.0) continue;
            const f11 = Math.trunc(fdv.getFloat32(bOff + 44, true)), p20 = fdv.getFloat32(bOff + 80, true), f24 = Math.trunc(fdv.getFloat32(bOff + 96, true));
            const flags = ((py > 0.05 || !(f11 & 4)) ? 1 : 0) | ((f11 & 32) ? 2 : 0) | (((f24 & 32) || (f24 & 4096) || p20 > 0.05) ? 4 : 0) | ((f24 & 32768) ? 8 : 0);
            pls.push([s, r2(fdv.getFloat32(bOff, true)), r2(py), r2(fdv.getFloat32(bOff + 8, true)), flags, (f24 >> 6) & 63]);
          }
          snapsOut.push([tEv, sk, r2(fdv.getFloat32(8, true)), r2(fdv.getFloat32(12, true)), r2(fdv.getFloat32(16, true)), r2(fdv.getFloat32(20, true)), r2(fdv.getFloat32(24, true)), r2(fdv.getFloat32(28, true)), r2(fdv.getFloat32(36, true)), pls]);
        }
      }
      return true;
    }

    return { GodotVarReader, parseVbrFile };
  }

  const infCore = createVbrInflateCore();
  const core = createVbrParserCore(infCore);

  async function runSequential(vbrItems, completed, results, fileErrors, onProgress, total, initialDone) {
    let done = initialDone;
    const isBrowser = typeof document !== "undefined";
    for (let i = 0; i < vbrItems.length; i++) {
      if (completed[i]) continue;
      if (onProgress && (done === 0 || done % 5 === 0)) {
        onProgress(`Reading replays (${Math.min(total, done + 1)}/${total})...`);
      }
      try {
        results[i] = await core.parseVbrFile(vbrItems[i].file, { asJson: true });
      } catch (e) {
        fileErrors[i] = `vbr (${vbrItems[i].file.name}): ${e && e.message ? e.message : e}`;
      }
      completed[i] = 1;
      done++;
      if (isBrowser && (done & 7) === 0) await new Promise(r => setTimeout(r, 0));
    }
    if (onProgress && total > 0) onProgress(`Reading replays (${total}/${total})...`);
  }

  async function runWorkerPool(vbrItems, completed, results, fileErrors, onProgress) {
    const total = vbrItems.length;
    const hw = typeof navigator !== "undefined" ? Number(navigator.hardwareConcurrency) : 0;
    const workerCount = Math.max(1, Math.min(total, Number.isFinite(hw) && hw > 0 ? hw : 4, 8));
    const workerSrc = [
      '"use strict";',
      `const __inf = (${createVbrInflateCore.toString()})();`,
      `const __core = (${createVbrParserCore.toString()})(__inf);`,
      'self.onmessage = async (ev) => {',
      '  const msg = ev.data;',
      '  try {',
      '    const json = await __core.parseVbrFile(msg.file, { asJson: true });',
      '    self.postMessage({ id: msg.id, ok: true, json });',
      '  } catch (err) {',
      '    self.postMessage({ id: msg.id, ok: false, error: err && err.message ? err.message : String(err) });',
      '  }',
      '};'
    ].join("\n");

    const blobUrl = URL.createObjectURL(new Blob([workerSrc], { type: "application/javascript" }));
    const workers = [];
    const queue = vbrItems.map((it, idx) => idx).sort((a, b) => (vbrItems[b].file.size || 0) - (vbrItems[a].file.size || 0));
    let qPos = 0, done = 0;

    if (onProgress) onProgress(`Reading replays (1/${total})...`);
    try {
      await new Promise((resolve, reject) => {
        let settled = false;
        const failPool = err => { if (!settled) { settled = true; reject(err); } };
        const dispatch = w => {
          while (qPos < queue.length && completed[queue[qPos]]) qPos++;
          if (qPos >= queue.length) return;
          const idx = queue[qPos++];
          w.postMessage({ id: idx, file: vbrItems[idx].file });
        };

        for (let wi = 0; wi < workerCount; wi++) {
          let w;
          try { w = new Worker(blobUrl); } catch (err) { failPool(err); return; }
          workers.push(w);
          w.onerror = ev => failPool(new Error((ev && ev.message) || "Worker error"));
          w.onmessage = ev => {
            if (settled) return;
            const d = ev.data;
            if (!completed[d.id]) {
              completed[d.id] = 1;
              if (d.ok) results[d.id] = d.json;
              else fileErrors[d.id] = `vbr (${vbrItems[d.id].file.name}): ${d.error}`;
              done++;
              if (onProgress && (done === total || done % 5 === 0)) onProgress(`Reading replays (${done}/${total})...`);
            }
            if (done === total) { settled = true; resolve(); }
            else dispatch(w);
          };
          dispatch(w);
        }
      });
    } finally {
      for (const w of workers) { try { w.terminate(); } catch (_) {} }
      URL.revokeObjectURL(blobUrl);
    }
    return done;
  }

  async function parseVbrBatch(vbrItems, onProgress) {
    const total = vbrItems.length;
    const completed = new Uint8Array(total);
    const results = new Array(total);
    const fileErrors = new Array(total);
    let done = 0;

    const canWorkers = total >= 2 &&
      typeof Worker === "function" &&
      typeof Blob === "function" &&
      typeof URL === "function" &&
      typeof URL.createObjectURL === "function" &&
      vbrItems.every(it => it && typeof Blob !== "undefined" && it.file instanceof Blob);

    if (canWorkers) {
      try {
        done = await runWorkerPool(vbrItems, completed, results, fileErrors, onProgress);
      } catch (_) {
        done = 0;
        for (let i = 0; i < total; i++) if (completed[i]) done++;
      }
    }
    if (done < total) {
      await runSequential(vbrItems, completed, results, fileErrors, onProgress, total, done);
    }

    const onlineJsons = [], errors = [];
    let skippedOffline = 0, errorCount = 0;
    for (let i = 0; i < total; i++) {
      if (fileErrors[i]) { errorCount++; errors.push(fileErrors[i]); }
      else if (results[i] === null || results[i] === undefined) skippedOffline++;
      else onlineJsons.push(results[i]);
    }
    return { scanned: total, onlineSaved: onlineJsons.length, skippedOffline, errorCount, onlineJsons, errors };
  }

  return {
    crc32: infCore.crc32,
    inflateGzipBlock: infCore.inflateGzipBlock,
    GodotVarReader: core.GodotVarReader,
    parseVbrFile: core.parseVbrFile,
    parseVbrBatch,
    createVbrInflateCore,
    createVbrParserCore
  };
})();

if (typeof document === "undefined") {
  globalThis.__jvbVbrParser = __jvbVbrParser;
}
