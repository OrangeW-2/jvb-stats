const __jvbVbrFrames = (() => {
  function createVbrFramesCore() {
    const MAX_VBR_UNCOMP_BYTES = 32 * 1024 * 1024;
    const CLAMP_DUR_MIN_S = 100.0;
    const CLAMP_DUR_TOL_S = 0.05;
    const MAX_SNAP_DT_S = 0.15;
    const BALL_HIDE_Y = -50.0;
    const PLY_HIDE_Y = -10.0;
    const SET_SNAP_MIN_DT = 0.25;
    const SET_SNAP_T1_MIN_DT = 1.00;
    const SET_SNAP_MAX_DT = 2.40;
    const SET_SNAP_BIG_WIN_S = 0.05;
    const SET_SNAP_MAX_BVY = 1.5;
    const SET_SNAP_MIN_BY = 3.2;
    const SET_SNAP_MAX_BY = 6.5;
    const SET_SNAP_FALLBACK_Y = 5.2;
    const JUMP_MIN_PEAK_Y = 1.20;
    const JUMP_MAX_XZ_ERR = 3.0;
    const JUMP_MAX_DT_ERR = 0.65;
    const DROP_BAIL_MAX_D = 2.20;
    const DROP_BAIL_MIN_REM_S = 0.20;

    const numVal = (v, d = 0) => { const n = Number(v); return Number.isFinite(n) ? n : d; };
    const r2 = v => { const n = Number(v); return Number.isFinite(n) ? Math.round(n * 100) / 100 : 0; };
    const r3 = v => { const n = Number(v); return Number.isFinite(n) ? Math.round(n * 1000) / 1000 : 0; };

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

    function encodeFrameSnap(fdv, tEv, sk, nSlots) {
      const by0 = fdv.getFloat32(12, true);
      const bOk = by0 >= -50.0 && Number.isFinite(by0);
      const keepAim = sk === "c" || sk === "b";
      const pls = [];
      for (let s = 0; s < nSlots && pls.length < 16; s++) {
        const bOff = (10 + 26 * s) * 4, py = fdv.getFloat32(bOff + 4, true);
        if (py <= -10.0) continue;
        const f11 = Math.trunc(fdv.getFloat32(bOff + 44, true));
        const p20 = fdv.getFloat32(bOff + 80, true);
        const f24 = Math.trunc(fdv.getFloat32(bOff + 96, true));
        const flags = ((py > 0.05 || !(f11 & 4)) ? 1 : 0) | ((f11 & 32) ? 2 : 0) | (((f24 & 32) || p20 > 0.05) ? 4 : 0) | ((f24 & 32768) ? 8 : 0) | ((f24 & 32) ? 16 : 0);
        const row = [s, r2(fdv.getFloat32(bOff, true)), r2(py), r2(fdv.getFloat32(bOff + 8, true)), flags, (f24 >> 6) & 63];
        if (keepAim) {
          const ax = fdv.getFloat32(bOff + 28, true), az = fdv.getFloat32(bOff + 32, true);
          if (Number.isFinite(ax) && Number.isFinite(az)) { row.push(r2(ax), r2(az)); }
        }
        pls.push(row);
      }
      const ball = bOk
        ? [r2(fdv.getFloat32(8, true)), r2(by0), r2(fdv.getFloat32(16, true)), r2(fdv.getFloat32(20, true)), r2(fdv.getFloat32(24, true)), r2(fdv.getFloat32(28, true)), r2(fdv.getFloat32(36, true))]
        : [null, null, null, null, null, null, null];
      return [r3(tEv), sk, ...ball, pls];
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
      const isClampedT = tEv => duration > CLAMP_DUR_MIN_S && Math.abs(tEv - duration) < CLAMP_DUR_TOL_S;
      const estIdx = async tEv => {
        let est = Math.max(0, Math.min(nFrames - 1, Math.round((tEv - t0) * fps)));
        let dv = await readFrame(est); if (!dv) return -1;
        const ft = dv.getFloat32(0, true);
        if (Math.abs(ft - tEv) > 0.05) { est = Math.max(0, Math.min(nFrames - 1, est + Math.round((tEv - ft) * fps))); dv = await readFrame(est); if (!dv) return -1; }
        return est;
      };
      for (let ti = 0; ti < targets.length; ti++) {
        const [ev, kind, oppSide] = targets[ti], tEv = numVal(ev.t);
        if (isClampedT(tEv)) continue;
        let est = await estIdx(tEv); if (est < 0) return false;
        const dv0 = await readFrame(est); if (!dv0) return false;
        if (est < nFrames - 1 && dv0.getFloat32(0, true) < tEv) est++;
        let bestSlot = -1, bestScore = Infinity;
        for (let fi = Math.max(0, est - 1), hi = Math.min(nFrames - 1, est); fi <= hi; fi++) {
          const fdv = await readFrame(fi); if (!fdv) return false;
          if (Math.abs(fdv.getFloat32(0, true) - tEv) > MAX_SNAP_DT_S) continue;
          const bx = fdv.getFloat32(8, true), by = fdv.getFloat32(12, true), bz = fdv.getFloat32(16, true);
          if (by < BALL_HIDE_Y || !Number.isFinite(by)) continue;
          for (let s = 0; s < nSlots; s++) {
            if (oppSide && slotSides[s] !== oppSide) continue;
            const bOff = (10 + 26 * s) * 4, px = fdv.getFloat32(bOff, true), py = fdv.getFloat32(bOff + 4, true), pz = fdv.getFloat32(bOff + 8, true);
            if (py <= PLY_HIDE_Y || !Number.isFinite(py)) continue;
            const dx = px - bx, dz = pz - bz;
            const score = kind === "carom" ? dx * dx + dz * dz : Math.sqrt(dx * dx + (py + 1.8 - by) ** 2 + dz * dz) - (fdv.getFloat32(bOff + 88, true) > 0 && py > 0.25 ? 1.0 : 0.0);
            if (score < bestScore) { bestScore = score; bestSlot = s; }
          }
        }
        if (bestSlot >= 0) ev.d.slot = bestSlot;
      }
      if (snapsOut) {
        const seen = new Set(), sReqs = [], setTargets = [];
        const addReq = (t, k) => { const tk = Math.round(numVal(t) * 1000), key = `${tk}:${k}`; if (!seen.has(key)) { seen.add(key); sReqs.push([tk / 1000, k]); } };
        let rEvs = [];
        for (let i = 0; i < events.length; i++) {
          const e = events[i];
          if (e.k === "combo") addReq(e.t, "c");
          else if (e.k === "gust" || e.k === "fsquash") addReq(e.t, "f");
          if (e.k === "point") {
            let lc = null;
            for (let j = rEvs.length - 1; j >= 0; j--) { if (rEvs[j].k === "combo") { lc = rEvs[j]; break; } }
            const dd = lc && lc.d;
            if (dd && (dd.n === 2 || dd.n === 1) && !dd.f && Number.isInteger(dd.s) && dd.s >= 0 && dd.s < nSlots) {
              const tSet = numVal(lc.t), tPt = numVal(e.t);
              const minDt = dd.n === 2 ? SET_SNAP_MIN_DT : SET_SNAP_T1_MIN_DT;
              const hasBig = rEvs.some(x => x.k === "bigspike" && Math.abs(numVal(x.t) - tSet) <= SET_SNAP_BIG_WIN_S);
              if (!hasBig && tPt > tSet + minDt) setTargets.push([tSet, dd.s, tPt, dd.n]);
            }
            rEvs = [];
          } else if (e.k !== "seat") {
            rEvs.push(e);
          }
        }
        for (let i = 0; i < targets.length; i++) addReq(targets[i][0].t, "b");
        sReqs.sort((a, b) => a[0] - b[0]);
        for (let i = 0; i < sReqs.length && snapsOut.length < 5000; i++) {
          const [tEv, sk] = sReqs[i];
          if (isClampedT(tEv)) continue;
          const est = await estIdx(tEv); if (est < 0) break;
          const wantPost = sk === "c" || sk === "b";
          let bestFi = est, bestDt = Infinity, postFi = -1, postDt = Infinity;
          for (let fi = Math.max(0, est - 2), hi = Math.min(nFrames - 1, est + 2); fi <= hi; fi++) {
            const ndv = await readFrame(fi); if (!ndv) continue;
            const d = ndv.getFloat32(0, true) - tEv, ad = Math.abs(d);
            if (ad < bestDt) { bestDt = ad; bestFi = fi; }
            if (wantPost && d >= -0.002 && ad < postDt) { postDt = ad; postFi = fi; }
          }
          const pickFi = (postFi >= 0 && postDt <= MAX_SNAP_DT_S) ? postFi : bestFi;
          const pickDt = (postFi >= 0 && postDt <= MAX_SNAP_DT_S) ? postDt : bestDt;
          if (pickDt > MAX_SNAP_DT_S) continue;
          const fdv = await readFrame(pickFi); if (!fdv) break;
          snapsOut.push(encodeFrameSnap(fdv, tEv, sk, nSlots));
        }
        for (let ti = 0; ti < setTargets.length && snapsOut.length < 5000; ti++) {
          const [tSet, sSlot, tPt, touchNo] = setTargets[ti];
          if (isClampedT(tSet)) continue;
          const fiSet = await estIdx(tSet); if (fiSet < 0) continue;
          const setDv = await readFrame(fiSet); if (!setDv) continue;
          const setPz = setDv.getFloat32((10 + 26 * sSlot) * 4 + 8, true);
          if (!Number.isFinite(setPz)) continue;
          const ownSgn = setPz >= 0 ? 1 : -1;
          const hwCourt = nSlots >= 10 ? 7.3 : 7.0;
          const fiLo = await estIdx(tSet + SET_SNAP_MIN_DT);
          const fiHi = await estIdx(Math.min(tPt, tSet + SET_SNAP_MAX_DT));
          if (fiLo < 0 || fiHi < fiLo) continue;
          let bestAirFi = -1, bestAirSc = Infinity, descFi = -1, apexFi = -1, apexY = -Infinity;
          let fiFloor = fiHi, floorLx = NaN, floorLz = NaN, tFloor = tPt;
          const hitWin = [];
          for (let fi = fiLo; fi <= fiHi; fi++) {
            const fdv = await readFrame(fi); if (!fdv) break;
            const tf = fdv.getFloat32(0, true);
            const bx = fdv.getFloat32(8, true), by = fdv.getFloat32(12, true), bz = fdv.getFloat32(16, true), bvy = fdv.getFloat32(24, true);
            if (by < BALL_HIDE_Y || !Number.isFinite(by)) { fiFloor = fi; tFloor = tf; break; }
            if (tf > tSet + 0.35 && by <= 0.38 && bvy < 0) { fiFloor = fi; tFloor = tf; floorLx = bx; floorLz = bz; break; }
            floorLx = bx; floorLz = bz; tFloor = tf;
            if (by > apexY) { apexY = by; apexFi = fi; }
            if (descFi < 0 && bvy < 0 && by <= SET_SNAP_FALLBACK_Y) descFi = fi;
            const zOwn = bz * ownSgn;
            if (touchNo === 2 && by >= 3.5 && by <= 6.3 && zOwn >= 0.15 && zOwn <= 2.2 && Math.abs(bx) <= hwCourt - 0.15) {
              hitWin.push([tf, bx, bz]);
            }
            if (bvy > SET_SNAP_MAX_BVY || by < SET_SNAP_MIN_BY || by > SET_SNAP_MAX_BY || zOwn < -0.2) continue;
            for (let s = 0; s < nSlots; s++) {
              if (s === sSlot) continue;
              const bOff = (10 + 26 * s) * 4;
              const px = fdv.getFloat32(bOff, true), py = fdv.getFloat32(bOff + 4, true), pz = fdv.getFloat32(bOff + 8, true);
              if (py <= PLY_HIDE_Y || pz * ownSgn < 0) continue;
              const f11 = Math.trunc(fdv.getFloat32(bOff + 44, true));
              if (!(py > 0.05 || !(f11 & 4))) continue;
              const hd = Math.hypot(bx - px, bz - pz), dy = by - py;
              const sc = Math.max(0, hd - 1.0) + 1.5 * Math.max(0, Math.max(1.3 - dy, dy - 3.0)) + Math.max(0, Math.max(3.9 - by, by - 6.1));
              if (sc < bestAirSc) { bestAirSc = sc; bestAirFi = fi; }
            }
          }
          const pickFi = bestAirFi >= 0 ? bestAirFi : (descFi >= 0 ? descFi : apexFi);
          if (pickFi >= 0) {
            const pDv = await readFrame(pickFi);
            if (pDv) snapsOut.push(encodeFrameSnap(pDv, pDv.getFloat32(0, true), "s", nSlots));
          }
          // For terminal 2T sets, emit a 'j' jump-peak snap if a teammate jumped near the hitting window at a different frame.
          if (touchNo === 2 && hitWin.length > 0 && snapsOut.length < 5000) {
            const fiStart = Math.max(0, fiSet - 5);
            const preDv = await readFrame(Math.max(0, fiStart - 1));
            const wasAir = new Uint8Array(nSlots);
            if (preDv) {
              for (let s = 0; s < nSlots; s++) wasAir[s] = preDv.getFloat32((10 + 26 * s) * 4 + 4, true) > 0.20 ? 1 : 0;
            }
            const tTakeoff = new Float64Array(nSlots).fill(-1);
            const pkY = new Float64Array(nSlots).fill(-1);
            const pkFi = new Int32Array(nSlots).fill(-1);
            const pkT = new Float64Array(nSlots);
            const pkX = new Float64Array(nSlots);
            const pkZ = new Float64Array(nSlots);
            let bestJFi = -1, bestJXz = JUMP_MAX_XZ_ERR + 1e-6;
            const evalEp = s => {
              if (tTakeoff[s] < 0 || pkFi[s] < 0 || pkY[s] < JUMP_MIN_PEAK_Y) return;
              if (tTakeoff[s] < tSet - 0.15 || tTakeoff[s] > tFloor - 0.10) return;
              let minXz = Infinity, dtHit = Infinity;
              for (let h = 0; h < hitWin.length; h++) {
                const xz = Math.hypot(hitWin[h][1] - pkX[s], hitWin[h][2] - pkZ[s]);
                if (xz < minXz) { minXz = xz; dtHit = Math.abs(pkT[s] - hitWin[h][0]); }
              }
              if (minXz <= bestJXz && dtHit <= JUMP_MAX_DT_ERR) { bestJXz = minXz; bestJFi = pkFi[s]; }
            };
            for (let fi = fiStart; fi <= fiFloor; fi++) {
              const fdv = await readFrame(fi); if (!fdv) break;
              const tf = fdv.getFloat32(0, true);
              for (let s = 0; s < nSlots; s++) {
                if (s === sSlot) continue;
                const bOff = (10 + 26 * s) * 4;
                const px = fdv.getFloat32(bOff, true), py = fdv.getFloat32(bOff + 4, true), pz = fdv.getFloat32(bOff + 8, true);
                if (py <= PLY_HIDE_Y || pz * ownSgn < -0.2) continue;
                if (py > 0.20) {
                  if (tTakeoff[s] < 0 && !wasAir[s]) tTakeoff[s] = tf;
                  if (tTakeoff[s] >= 0 && py > pkY[s]) { pkY[s] = py; pkFi[s] = fi; pkT[s] = tf; pkX[s] = px; pkZ[s] = pz; }
                } else {
                  wasAir[s] = 0;
                  if (tTakeoff[s] >= 0) { evalEp(s); tTakeoff[s] = -1; pkY[s] = -1; pkFi[s] = -1; }
                }
              }
            }
            for (let s = 0; s < nSlots; s++) { if (tTakeoff[s] >= 0) evalEp(s); }
            if (bestJFi >= 0 && (pickFi < 0 || Math.abs(bestJFi - pickFi) >= 2)) {
              const jDv = await readFrame(bestJFi);
              if (jDv) snapsOut.push(encodeFrameSnap(jDv, jDv.getFloat32(0, true), "j", nSlots));
            }
          }
          // For terminal 1T drops, emit an 'o' snap at the closest healthy teammate approach to landing (>= 0.20 s before floor).
          if (touchNo === 1 && Number.isFinite(floorLx) && Number.isFinite(floorLz) && snapsOut.length < 5000) {
            let bestOFi = -1, bestOD = DROP_BAIL_MAX_D + 1e-6;
            for (let fi = fiSet + 4; fi <= fiFloor; fi++) {
              const fdv = await readFrame(fi); if (!fdv) break;
              const tf = fdv.getFloat32(0, true);
              if (tFloor - tf < DROP_BAIL_MIN_REM_S) break;
              if (tf < tSet + 0.15) continue;
              for (let s = 0; s < nSlots; s++) {
                if (s === sSlot) continue;
                const bOff = (10 + 26 * s) * 4;
                const px = fdv.getFloat32(bOff, true), py = fdv.getFloat32(bOff + 4, true), pz = fdv.getFloat32(bOff + 8, true);
                if (py <= PLY_HIDE_Y || pz * ownSgn < -0.2) continue;
                const p20 = fdv.getFloat32(bOff + 80, true), f24 = Math.trunc(fdv.getFloat32(bOff + 96, true));
                if ((f24 & 32) || p20 > 0.05) continue;
                const d = Math.hypot(px - floorLx, pz - floorLz);
                if (d < bestOD) { bestOD = d; bestOFi = fi; }
              }
            }
            if (bestOFi >= 0) {
              const oDv = await readFrame(bestOFi);
              if (oDv) snapsOut.push(encodeFrameSnap(oDv, oDv.getFloat32(0, true), "o", nSlots));
            }
          }
        }
        if (setTargets.length) snapsOut.sort((a, b) => a[0] - b[0]);
      }
      return true;
    }

    return { resolveStandaloneBurstSlots };
  }

  return { createVbrFramesCore };
})();

if (typeof document === "undefined") {
  globalThis.__jvbVbrFrames = __jvbVbrFrames;
}
