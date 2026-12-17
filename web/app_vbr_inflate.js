const __jvbVbrInflate = (() => {
  function createVbrInflateCore() {
    const CL_ORDER = new Uint8Array([16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15]);
    const LEN_BASE = new Uint16Array([
      3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 15, 17, 19, 23, 27, 31,
      35, 43, 51, 59, 67, 83, 99, 115, 131, 163, 195, 227, 258, 0, 0
    ]);
    const LEN_EXT = new Uint8Array([
      0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2,
      3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5, 0, 0, 0
    ]);
    const DIST_BASE = new Uint16Array([
      1, 2, 3, 4, 5, 7, 9, 13, 17, 25, 33, 49, 65, 97, 129, 193,
      257, 385, 513, 769, 1025, 1537, 2049, 3073, 4097, 6145, 8193, 12289, 16385, 24577, 0, 0
    ]);
    const DIST_EXT = new Uint8Array([
      0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6,
      7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12, 13, 13, 0, 0
    ]);
    const IS_LE = new Uint8Array(new Uint16Array([1]).buffer)[0] === 1;

    // Slicing-by-8 CRC32 tables (8 KB total)
    const C0 = new Uint32Array(256), C1 = new Uint32Array(256);
    const C2 = new Uint32Array(256), C3 = new Uint32Array(256);
    const C4 = new Uint32Array(256), C5 = new Uint32Array(256);
    const C6 = new Uint32Array(256), C7 = new Uint32Array(256);
    for (let i = 0; i < 256; i++) {
      let c = i;
      for (let k = 0; k < 8; k++) c = (c & 1) ? (0xedb88320 ^ (c >>> 1)) : (c >>> 1);
      C0[i] = c >>> 0;
    }
    for (let i = 0; i < 256; i++) {
      let c = C0[i];
      C1[i] = (c >>> 8) ^ C0[c & 255]; c = C1[i];
      C2[i] = (c >>> 8) ^ C0[c & 255]; c = C2[i];
      C3[i] = (c >>> 8) ^ C0[c & 255]; c = C3[i];
      C4[i] = (c >>> 8) ^ C0[c & 255]; c = C4[i];
      C5[i] = (c >>> 8) ^ C0[c & 255]; c = C5[i];
      C6[i] = (c >>> 8) ^ C0[c & 255]; c = C6[i];
      C7[i] = (c >>> 8) ^ C0[c & 255];
    }

    function crc32Slice(buf, buf32, start, end) {
      let c = 0xffffffff, i = start;
      if (IS_LE && buf32 && (buf.byteOffset & 3) === 0) {
        while (i < end && (i & 3)) c = C0[(c ^ buf[i++]) & 255] ^ (c >>> 8);
        let w = i >>> 2;
        const wEnd = (end >>> 2) - 1;
        while (w < wEnd) {
          const a = c ^ buf32[w], b = buf32[w + 1];
          c = C7[a & 255] ^ C6[(a >>> 8) & 255] ^ C5[(a >>> 16) & 255] ^ C4[a >>> 24]
            ^ C3[b & 255] ^ C2[(b >>> 8) & 255] ^ C1[(b >>> 16) & 255] ^ C0[b >>> 24];
          w += 2;
        }
        i = w << 2;
      } else {
        const end4 = end - 3;
        while (i < end4) {
          c ^= buf[i] | (buf[i + 1] << 8) | (buf[i + 2] << 16) | (buf[i + 3] << 24);
          c = C3[c & 255] ^ C2[(c >>> 8) & 255] ^ C1[(c >>> 16) & 255] ^ C0[c >>> 24];
          i += 4;
        }
      }
      while (i < end) c = C0[(c ^ buf[i++]) & 255] ^ (c >>> 8);
      return (c ^ 0xffffffff) >>> 0;
    }

    function crc32(bytes) {
      const b32 = (bytes.byteOffset & 3) === 0 && (bytes.byteLength & 3) === 0
        ? new Uint32Array(bytes.buffer, bytes.byteOffset, bytes.byteLength >>> 2)
        : null;
      return crc32Slice(bytes, b32, 0, bytes.length);
    }

    const REV8 = new Uint8Array(256);
    for (let i = 0; i < 256; i++) {
      let x = ((i & 0xaa) >>> 1) | ((i & 0x55) << 1);
      x = ((x & 0xcc) >>> 2) | ((x & 0x33) << 2);
      REV8[i] = ((x & 0xf0) >>> 4) | ((x & 0x0f) << 4);
    }
    const blCount = new Uint16Array(16), nextCode = new Uint16Array(16);
    const codeLens = new Uint8Array(320), clLens = new Uint8Array(19);
    const clTbl = new Int32Array(128);
    let litTbl = new Int32Array(2048), distTbl = new Int32Array(1024);

    function buildTable(lens, off, count, kind) {
      blCount.fill(0);
      let maxBits = 0;
      for (let i = 0; i < count; i++) {
        const l = lens[off + i];
        if (l) { blCount[l]++; if (l > maxBits) maxBits = l; }
      }
      let tbl = kind === 0 ? clTbl : (kind === 1 ? litTbl : distTbl);
      if (maxBits === 0) { tbl[0] = 0; return 0; }
      let code = 0, left = 1;
      for (let b = 1; b <= maxBits; b++) {
        code = (code + blCount[b - 1]) << 1;
        nextCode[b] = code;
        left = (left << 1) - blCount[b];
        if (left < 0) throw new Error("Oversubscribed Huffman tree");
      }
      const size = 1 << maxBits;
      if (size > tbl.length) {
        tbl = new Int32Array(size);
        if (kind === 1) litTbl = tbl;
        else if (kind === 2) distTbl = tbl;
      }
      if (left > 0) tbl.fill(0, 0, size);
      for (let sym = 0; sym < count; sym++) {
        const l = lens[off + sym];
        if (!l) continue;
        const c = (nextCode[l]++) << (16 - l);
        const rev = (REV8[c & 255] << 8) | REV8[c >>> 8];
        const step = 1 << l;
        let entry;
        if (kind === 0) entry = (sym << 4) | l;
        else if (kind === 1) {
          if (sym < 256) entry = (sym << 16) | l;
          else if (sym === 256) entry = 0x4000 | l;
          else {
            const li = sym - 257;
            entry = li <= 28 ? (0x8000 | (LEN_BASE[li] << 16) | (LEN_EXT[li] << 8) | l) : 0;
          }
        } else {
          entry = sym <= 29 ? ((DIST_BASE[sym] << 16) | (DIST_EXT[sym] << 8) | l) : 0;
        }
        for (let j = rev; j < size; j += step) tbl[j] = entry;
      }
      return maxBits;
    }

    const fixedLitLens = new Uint8Array(288);
    fixedLitLens.fill(8, 0, 144); fixedLitLens.fill(9, 144, 256);
    fixedLitLens.fill(7, 256, 280); fixedLitLens.fill(8, 280, 288);
    const FIXED_LIT_TBL = new Int32Array(512), FIXED_DIST_TBL = new Int32Array(32);
    buildTable(fixedLitLens, 0, 288, 1); FIXED_LIT_TBL.set(litTbl.subarray(0, 512));
    buildTable(new Uint8Array(32).fill(5), 0, 32, 2); FIXED_DIST_TBL.set(distTbl.subarray(0, 32));

    let gP = 0, gBB = 0, gBK = 0;

    function readDynamicTables(src, dataEnd) {
      let p = gP, bb = gBB, bk = gBK;
      while (bk < 14) { if (p >= dataEnd) throw new Error("Truncated deflate header"); bb |= src[p++] << bk; bk += 8; }
      const hlit = (bb & 31) + 257; bb >>>= 5;
      const hdist = (bb & 31) + 1; bb >>>= 5;
      const hclen = (bb & 15) + 4; bb >>>= 4; bk -= 14;
      if (hlit > 286 || hdist > 30) throw new Error("Invalid deflate tree sizes");
      clLens.fill(0);
      for (let i = 0; i < hclen; i++) {
        if (bk < 3) { if (p >= dataEnd) throw new Error("Truncated deflate code lengths"); bb |= src[p++] << bk; bk += 8; }
        clLens[CL_ORDER[i]] = bb & 7; bb >>>= 3; bk -= 3;
      }
      const clBits = buildTable(clLens, 0, 19, 0);
      if (clBits === 0) throw new Error("Empty code length table");
      const clMask = (1 << clBits) - 1, totalLens = hlit + hdist;
      let idx = 0;
      while (idx < totalLens) {
        if (bk < clBits) { if (p >= dataEnd) throw new Error("Truncated deflate code lengths"); bb |= src[p++] << bk; bk += 8; }
        const e = clTbl[bb & clMask], sym = e >>> 4, len = e & 15;
        if (len === 0 || len > bk) throw new Error("Invalid deflate code length symbol");
        bb >>>= len; bk -= len;
        if (sym < 16) codeLens[idx++] = sym;
        else {
          let rep, val = 0;
          if (sym === 16) {
            if (idx === 0) throw new Error("Invalid deflate repeat code");
            if (bk < 2) { if (p >= dataEnd) throw new Error("Truncated deflate"); bb |= src[p++] << bk; bk += 8; }
            rep = 3 + (bb & 3); bb >>>= 2; bk -= 2; val = codeLens[idx - 1];
          } else if (sym === 17) {
            if (bk < 3) { if (p >= dataEnd) throw new Error("Truncated deflate"); bb |= src[p++] << bk; bk += 8; }
            rep = 3 + (bb & 7); bb >>>= 3; bk -= 3;
          } else {
            if (bk < 7) { if (p >= dataEnd) throw new Error("Truncated deflate"); bb |= src[p++] << bk; bk += 8; }
            rep = 11 + (bb & 127); bb >>>= 7; bk -= 7;
          }
          if (idx + rep > totalLens) throw new Error("Deflate code length overflow");
          while (rep--) codeLens[idx++] = val;
        }
      }
      gP = p; gBB = bb; gBK = bk;
      const lb = buildTable(codeLens, 0, hlit, 1);
      if (lb === 0) throw new Error("Empty literal/length table");
      const db = buildTable(codeLens, hlit, hdist, 2);
      return (lb << 8) | db;
    }

    function decodeDeflateLoop(src, dataEnd, dst, dstDv, dPos, outStart, blockLimit, lt, lMask, dt, dMask) {
      let p = gP, bb = gBB, bk = gBK;
      const fastEnd = dataEnd - 4;
      for (;;) {
        if (bk < 15) {
          if (p < fastEnd) { bb |= (src[p] | (src[p + 1] << 8)) << bk; p += 2; bk += 16; }
          else { while (bk < 15 && p < dataEnd) { bb |= src[p++] << bk; bk += 8; } }
        }
        const e = lt[bb & lMask], bl = e & 15;
        if (bl === 0 || bl > bk) throw new Error("Invalid literal/length Huffman code");
        bb >>>= bl; bk -= bl;
        if ((e & 0xc000) === 0) {
          if (dPos >= blockLimit) throw new Error("Oversized VBR header section");
          dst[dPos++] = e >>> 16;
        } else if (e & 0x8000) {
          let len = e >>> 16;
          const le = (e >>> 8) & 15;
          if (le) {
            if (bk < le) { if (p >= dataEnd) throw new Error("Truncated deflate"); bb |= src[p++] << bk; bk += 8; }
            len += bb & ((1 << le) - 1); bb >>>= le; bk -= le;
          }
          if (bk < 15) {
            if (p < fastEnd) { bb |= (src[p] | (src[p + 1] << 8)) << bk; p += 2; bk += 16; }
            else { while (bk < 15 && p < dataEnd) { bb |= src[p++] << bk; bk += 8; } }
          }
          const de = dt[bb & dMask], dbl = de & 15;
          if (dbl === 0 || dbl > bk) throw new Error("Invalid distance Huffman code");
          bb >>>= dbl; bk -= dbl;
          let dist = de >>> 16;
          const dex = (de >>> 8) & 15;
          if (dex) {
            if (bk < dex) {
              if (p < fastEnd) { bb |= (src[p] | (src[p + 1] << 8)) << bk; p += 2; bk += 16; }
              else { while (bk < dex) { if (p >= dataEnd) throw new Error("Truncated deflate"); bb |= src[p++] << bk; bk += 8; } }
            }
            dist += bb & ((1 << dex) - 1); bb >>>= dex; bk -= dex;
          }
          let sp = dPos - dist;
          if (sp < outStart) throw new Error("Invalid LZ77 distance");
          const ep = dPos + len;
          if (ep > blockLimit) throw new Error("Oversized VBR header section");
          if (dist >= 4 && len >= 4) {
            const ep4 = ep - 3;
            while (dPos < ep4) { dstDv.setUint32(dPos, dstDv.getUint32(sp, true), true); dPos += 4; sp += 4; }
          }
          while (dPos < ep) dst[dPos++] = dst[sp++];
        } else {
          break;
        }
      }
      gP = p; gBB = bb; gBK = bk;
      return dPos;
    }

    function inflateGzipBlock(src, sPos, sEnd, dst, dst32, dstDv, dPos, dLimit) {
      if (sEnd - sPos < 18 || src[sPos] !== 0x1f || src[sPos + 1] !== 0x8b || src[sPos + 2] !== 8) {
        throw new Error("Bad gzip header");
      }
      const flg = src[sPos + 3];
      if (flg & 0xe0) throw new Error("Unsupported gzip flags");
      const dataEnd = sEnd - 8;
      let p = sPos + 10;
      if (flg & 4) { if (p + 2 > dataEnd) throw new Error("Truncated gzip header"); p += 2 + (src[p] | (src[p + 1] << 8)); if (p > dataEnd) throw new Error("Truncated gzip extra"); }
      if (flg & 8) { while (p < dataEnd && src[p] !== 0) p++; if (p >= dataEnd) throw new Error("Truncated gzip filename"); p++; }
      if (flg & 16) { while (p < dataEnd && src[p] !== 0) p++; if (p >= dataEnd) throw new Error("Truncated gzip comment"); p++; }
      if (flg & 2) { p += 2; if (p > dataEnd) throw new Error("Truncated gzip header CRC"); }

      const expectedCrc = (src[dataEnd] | (src[dataEnd + 1] << 8) | (src[dataEnd + 2] << 16) | (src[dataEnd + 3] << 24)) >>> 0;
      const expectedIsize = (src[dataEnd + 4] | (src[dataEnd + 5] << 8) | (src[dataEnd + 6] << 16) | (src[dataEnd + 7] << 24)) >>> 0;
      if (expectedIsize > dLimit - dPos) throw new Error("Oversized VBR header section");
      if (!dstDv) dstDv = new DataView(dst.buffer, dst.byteOffset, dst.byteLength);
      const blockLimit = dPos + expectedIsize, outStart = dPos;
      gP = p; gBB = 0; gBK = 0;
      let bfinal = 0;

      while (!bfinal) {
        while (gBK < 3) { if (gP >= dataEnd) throw new Error("Truncated deflate stream"); gBB |= src[gP++] << gBK; gBK += 8; }
        bfinal = gBB & 1;
        const btype = (gBB >>> 1) & 3;
        gBB >>>= 3; gBK -= 3;
        if (btype === 0) {
          const drop = gBK & 7; gBB >>>= drop; gBK -= drop; gP -= (gBK >>> 3); gBB = 0; gBK = 0;
          if (gP + 4 > dataEnd) throw new Error("Truncated stored deflate block");
          const len = src[gP] | (src[gP + 1] << 8), nlen = src[gP + 2] | (src[gP + 3] << 8);
          if ((len ^ 0xffff) !== nlen) throw new Error("Corrupt stored deflate block");
          gP += 4;
          if (gP + len > dataEnd) throw new Error("Truncated stored deflate block");
          if (dPos + len > blockLimit) throw new Error("Oversized VBR header section");
          dst.set(src.subarray(gP, gP + len), dPos);
          gP += len; dPos += len;
        } else if (btype === 1) {
          dPos = decodeDeflateLoop(src, dataEnd, dst, dstDv, dPos, outStart, blockLimit, FIXED_LIT_TBL, 511, FIXED_DIST_TBL, 31);
        } else if (btype === 2) {
          const bits = readDynamicTables(src, dataEnd);
          const lb = bits >>> 8, db = bits & 255;
          dPos = decodeDeflateLoop(src, dataEnd, dst, dstDv, dPos, outStart, blockLimit, litTbl, (1 << lb) - 1, distTbl, db ? ((1 << db) - 1) : 0);
        } else {
          throw new Error("Invalid deflate block type");
        }
      }
      if (gP - (gBK >>> 3) !== dataEnd) throw new Error("Trailing garbage in gzip block");
      if (((dPos - outStart) >>> 0) !== expectedIsize) throw new Error("Gzip ISIZE mismatch");
      if (crc32Slice(dst, dst32, outStart, dPos) !== expectedCrc) throw new Error("Gzip CRC32 mismatch");
      return dPos;
    }

    return { crc32, crc32Slice, inflateGzipBlock };
  }

  const inf = createVbrInflateCore();
  return {
    crc32: inf.crc32,
    crc32Slice: inf.crc32Slice,
    inflateGzipBlock: inf.inflateGzipBlock,
    createVbrInflateCore
  };
})();

if (typeof document === "undefined") {
  globalThis.__jvbVbrInflate = __jvbVbrInflate;
}
