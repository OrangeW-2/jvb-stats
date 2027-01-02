const __jvbUploadPortraits = (() => {
  const PORTRAIT_SPECS = {
    head: { srcW: 512, srcH: 512, outW: 128, outH: 128, q: 0.82 },
    upper: { srcW: 512, srcH: 512, outW: 192, outH: 192, q: 0.82 },
    full: { srcW: 480, srcH: 620, outW: 200, outH: 258, q: 0.84 }
  };
  const MAX_RAW_PNG_BYTES = 2 * 1024 * 1024;
  const MAX_OUT_WEBP_BYTES = 131072;

  function parsePngDims(bytes) {
    if (!(bytes instanceof Uint8Array) || bytes.byteLength < 24) return null;
    if (
      bytes[0] !== 0x89 || bytes[1] !== 0x50 || bytes[2] !== 0x4e || bytes[3] !== 0x47 ||
      bytes[4] !== 0x0d || bytes[5] !== 0x0a || bytes[6] !== 0x1a || bytes[7] !== 0x0a
    ) return null;
    if (bytes[12] !== 0x49 || bytes[13] !== 0x48 || bytes[14] !== 0x44 || bytes[15] !== 0x52) return null;
    const dv = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    return { w: dv.getUint32(16, false), h: dv.getUint32(20, false), colorType: bytes[25] };
  }

  function isWebpBytes(bytes) {
    return bytes instanceof Uint8Array && bytes.byteLength >= 30 && bytes.byteLength <= MAX_OUT_WEBP_BYTES &&
      bytes[0] === 0x52 && bytes[1] === 0x49 && bytes[2] === 0x46 && bytes[3] === 0x46 &&
      bytes[8] === 0x57 && bytes[9] === 0x45 && bytes[10] === 0x42 && bytes[11] === 0x50;
  }

  async function decodeImageSource(blob) {
    if (typeof createImageBitmap === "function") {
      return { img: await createImageBitmap(blob), close: bmp => { try { bmp.close(); } catch (_) {} } };
    }
    if (typeof Image === "undefined" || typeof URL === "undefined" || typeof URL.createObjectURL !== "function") {
      return null;
    }
    const url = URL.createObjectURL(blob);
    try {
      const img = await new Promise((resolve, reject) => {
        const el = new Image();
        el.onload = () => resolve(el);
        el.onerror = () => reject(new Error("Image decode failed"));
        el.src = url;
      });
      return { img, close: () => {} };
    } finally {
      URL.revokeObjectURL(url);
    }
  }

  async function encodePortraitWebp(file, crop) {
    const spec = PORTRAIT_SPECS[crop];
    if (!spec || !file || typeof document === "undefined") return null;
    if (file.size < 33 || file.size > MAX_RAW_PNG_BYTES) return null;
    const headBuf = new Uint8Array(await file.slice(0, 32).arrayBuffer());
    const dims = parsePngDims(headBuf);
    if (!dims || dims.w !== spec.srcW || dims.h !== spec.srcH) return null;
    if (dims.colorType !== 3 && dims.colorType !== 4 && dims.colorType !== 6) return null;

    let decoded = null;
    try {
      decoded = await decodeImageSource(file);
      if (!decoded || !decoded.img) return null;
      const canvas = document.createElement("canvas");
      canvas.width = spec.outW;
      canvas.height = spec.outH;
      const ctx = canvas.getContext("2d");
      if (!ctx) return null;
      ctx.clearRect(0, 0, spec.outW, spec.outH);
      ctx.imageSmoothingEnabled = true;
      ctx.imageSmoothingQuality = "high";
      ctx.drawImage(decoded.img, 0, 0, spec.outW, spec.outH);

      const rgba = ctx.getImageData(0, 0, spec.outW, spec.outH).data;
      const totalPx = spec.outW * spec.outH;
      let transparentPx = 0, opaquePx = 0;
      for (let i = 3; i < rgba.length; i += 4) {
        if (rgba[i] < 250) transparentPx++;
        if (rgba[i] > 200) opaquePx++;
      }
      if (transparentPx < totalPx * 0.03 || opaquePx < totalPx * 0.01) return null;

      const webpBlob = await new Promise(resolve => {
        try { canvas.toBlob(b => resolve(b), "image/webp", spec.q); }
        catch (_) { resolve(null); }
      });
      if (!webpBlob) return null;
      const outBytes = new Uint8Array(await webpBlob.arrayBuffer());
      if (!isWebpBytes(outBytes)) return null;
      return { name: `portraits/${crop}.webp`, data: outBytes };
    } catch (_) {
      return null;
    } finally {
      if (decoded && decoded.img) decoded.close(decoded.img);
    }
  }

  async function processPortraitItems(portraitItems) {
    const entries = [];
    const seen = new Set();
    for (const item of portraitItems) {
      if (!item || !item.crop || seen.has(item.crop)) continue;
      seen.add(item.crop);
      const ent = await encodePortraitWebp(item.file, item.crop);
      if (ent) entries.push(ent);
    }
    return { entries, saved: entries.length };
  }

  return { PORTRAIT_SPECS, parsePngDims, isWebpBytes, encodePortraitWebp, processPortraitItems };
})();
globalThis.__jvbUploadPortraits = __jvbUploadPortraits;
