const MAX_ZIP_BYTES = 15 * 1024 * 1024;
const MAX_ZIP_ENTRIES = 200;
const MAX_UNCOMPRESSED_BYTES = 120 * 1024 * 1024;
const MAX_MANIFEST_BYTES = 64 * 1024;
const ALLOWED_COLLECTOR_VERSIONS = new Set(["1.0", "1.1"]);
const STEAM_ID_RE = /^7656119\d{10}$/;
const DISPATCH_STATE_KEY = "meta/dispatch_state.json";
const DISPATCH_WINDOW_MS = 60 * 60 * 1000;
const MAX_DISPATCHES_PER_HOUR = 8;
const DISPATCH_TIMEOUT_MS = 4000;

const isPlainObj = v => v !== null && typeof v === "object" && !Array.isArray(v);

function corsHeaders(env) {
  return {
    "Access-Control-Allow-Origin": env.ALLOWED_ORIGIN || "https://orangew-2.github.io",
    "Access-Control-Allow-Methods": "POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type",
    "Vary": "Origin"
  };
}

function jsonRes(body, status, env) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json; charset=utf-8", ...corsHeaders(env) }
  });
}

async function readLimitedBody(req, maxBytes) {
  const cl = req.headers.get("Content-Length");
  if (cl !== null && /^\d+$/.test(cl) && Number(cl) > maxBytes) return { tooLarge: true };
  if (!req.body) return { tooLarge: false, bytes: new Uint8Array(0) };

  const reader = req.body.getReader();
  const chunks = [];
  let total = 0;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      if (value && value.byteLength) {
        total += value.byteLength;
        if (total > maxBytes) {
          await reader.cancel();
          return { tooLarge: true };
        }
        chunks.push(value);
      }
    }
  } finally {
    reader.releaseLock();
  }
  const out = new Uint8Array(total);
  let offset = 0;
  for (const c of chunks) { out.set(c, offset); offset += c.byteLength; }
  return { tooLarge: false, bytes: out };
}

function isAllowedZipPath(rawName, uncompSize) {
  if (!rawName || rawName.length > 200 || /[\x00-\x1f]/.test(rawName)) return null;
  const norm = rawName.replace(/\\/g, "/");
  if (norm.startsWith("/")) return null;
  const parts = norm.split("/");
  if (parts.some(p => p === "..")) return null;
  if (norm.endsWith("/")) {
    if (uncompSize !== 0) return null;
    if (/^(?:data(?:\/flagged)?|save_backups(?:\/[^/]+)*|replays)\/$/.test(norm)) {
      return { norm, kind: "dir" };
    }
    return null;
  }
  if (parts.some(p => !p)) return null;
  if (norm === "manifest.json") return { norm, kind: "manifest" };
  if (norm === "replays/vbr_replays.json") return { norm, kind: "replays" };
  if (/^data\/(?:flagged\/)?profiles[^/]*\.json(?:\.[^/]+)?$/i.test(norm)) return { norm, kind: "profile" };
  if (/^save_backups\/(?:[^/]+\/)*profiles[^/]*\.json(?:\.[^/]+)?$/i.test(norm)) return { norm, kind: "profile" };
  return null;
}

async function inflateLimited(compBytes, maxBytes) {
  const ds = new DecompressionStream("deflate-raw");
  const writer = ds.writable.getWriter();
  const writeDone = writer.write(compBytes).then(() => writer.close());
  const reader = ds.readable.getReader();
  const chunks = [];
  let total = 0;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      if (value && value.byteLength) {
        total += value.byteLength;
        if (total > maxBytes) {
          await reader.cancel();
          return { tooLarge: true };
        }
        chunks.push(value);
      }
    }
  } finally {
    reader.releaseLock();
  }
  await writeDone;
  const out = new Uint8Array(total);
  let offset = 0;
  for (const c of chunks) { out.set(c, offset); offset += c.byteLength; }
  return { tooLarge: false, bytes: out };
}

export async function inspectZip(bytes) {
  if (!(bytes instanceof Uint8Array) || bytes.byteLength < 22) {
    return { error: "Invalid ZIP archive" };
  }
  if (bytes[0] !== 0x50 || bytes[1] !== 0x4b || bytes[2] !== 0x03 || bytes[3] !== 0x04) {
    return { error: "Payload is not a valid ZIP file" };
  }

  const dv = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const minEocd = Math.max(0, bytes.byteLength - 65557);
  let eocdOffset = -1;
  for (let i = bytes.byteLength - 22; i >= minEocd; i--) {
    if (dv.getUint32(i, true) === 0x06054b50) {
      const commentLen = dv.getUint16(i + 20, true);
      if (i + 22 + commentLen === bytes.byteLength) {
        eocdOffset = i;
        break;
      }
    }
  }
  if (eocdOffset < 0) return { error: "Missing ZIP end-of-central-directory record" };

  const diskNo = dv.getUint16(eocdOffset + 4, true);
  const cdDisk = dv.getUint16(eocdOffset + 6, true);
  const diskEntries = dv.getUint16(eocdOffset + 8, true);
  const totalEntries = dv.getUint16(eocdOffset + 10, true);
  const cdSize = dv.getUint32(eocdOffset + 12, true);
  const cdOffset = dv.getUint32(eocdOffset + 16, true);
  if (diskNo !== 0 || cdDisk !== 0 || diskEntries !== totalEntries
    || totalEntries === 0xffff || cdSize === 0xffffffff || cdOffset === 0xffffffff) {
    return { error: "Unsupported multi-disk or ZIP64 archive" };
  }
  if (totalEntries === 0 || totalEntries > MAX_ZIP_ENTRIES) {
    return { error: `ZIP entry count must be between 1 and ${MAX_ZIP_ENTRIES}` };
  }
  if (cdOffset + cdSize > eocdOffset) return { error: "Corrupt ZIP central directory bounds" };

  const utf8 = new TextDecoder("utf-8", { fatal: true });
  const seenNames = new Set();
  let pos = cdOffset;
  const cdEnd = cdOffset + cdSize;
  let totalUncompressed = 0;
  let hasProfile = false;
  let hasReplays = false;
  let manifestEntry = null;

  for (let idx = 0; idx < totalEntries; idx++) {
    if (pos + 46 > cdEnd || dv.getUint32(pos, true) !== 0x02014b50) {
      return { error: "Corrupt ZIP central directory entry" };
    }
    const flags = dv.getUint16(pos + 8, true);
    if ((flags & 1) !== 0) return { error: "Encrypted ZIP entries are not allowed" };
    const method = dv.getUint16(pos + 10, true);
    const compSize = dv.getUint32(pos + 20, true);
    const uncompSize = dv.getUint32(pos + 24, true);
    const nameLen = dv.getUint16(pos + 28, true);
    const extraLen = dv.getUint16(pos + 30, true);
    const commentLen = dv.getUint16(pos + 32, true);
    const localOffset = dv.getUint32(pos + 42, true);

    if (compSize === 0xffffffff || uncompSize === 0xffffffff || localOffset === 0xffffffff) {
      return { error: "ZIP64 entries are not supported" };
    }
    if (pos + 46 + nameLen + extraLen + commentLen > cdEnd) {
      return { error: "Corrupt ZIP entry header length" };
    }
    let rawName;
    try { rawName = utf8.decode(bytes.subarray(pos + 46, pos + 46 + nameLen)); }
    catch { return { error: "Invalid UTF-8 ZIP entry filename" }; }

    const allowed = isAllowedZipPath(rawName, uncompSize);
    if (!allowed) return { error: `Disallowed ZIP entry path: ${rawName.slice(0, 80)}` };
    if (seenNames.has(allowed.norm)) return { error: `Duplicate ZIP entry: ${allowed.norm}` };
    seenNames.add(allowed.norm);

    if (allowed.kind !== "dir") {
      if (method !== 0 && method !== 8) {
        return { error: `Unsupported ZIP compression method (${method}) for ${allowed.norm}` };
      }
      if (method === 0 && compSize !== uncompSize) {
        return { error: `Stored ZIP entry size mismatch for ${allowed.norm}` };
      }
      if (method === 8 && compSize > uncompSize + 1024) {
        return { error: `Suspicious ZIP size ratio for ${allowed.norm}` };
      }
    }

    totalUncompressed += uncompSize;
    if (totalUncompressed > MAX_UNCOMPRESSED_BYTES) {
      return { error: "ZIP uncompressed size exceeds safety limit" };
    }
    if (localOffset + 30 > cdOffset) return { error: "Invalid ZIP local header offset" };

    if (allowed.kind === "profile") hasProfile = true;
    else if (allowed.kind === "replays") hasReplays = true;
    else if (allowed.kind === "manifest") {
      manifestEntry = { method, compSize, uncompSize, localOffset };
    }

    pos += 46 + nameLen + extraLen + commentLen;
  }
  if (pos !== cdEnd) return { error: "ZIP central directory size mismatch" };
  if (!manifestEntry) return { error: "Missing manifest.json in ZIP" };
  if (!hasProfile && !hasReplays) return { error: "ZIP contains no profiles or replays" };
  if (manifestEntry.uncompSize === 0 || manifestEntry.uncompSize > MAX_MANIFEST_BYTES) {
    return { error: "Invalid manifest.json size in ZIP" };
  }

  const lo = manifestEntry.localOffset;
  if (lo + 30 > cdOffset || dv.getUint32(lo, true) !== 0x04034b50) {
    return { error: "Corrupt manifest.json local ZIP header" };
  }
  const lfFlags = dv.getUint16(lo + 6, true);
  if ((lfFlags & 1) !== 0) return { error: "Encrypted manifest.json not allowed" };
  if (dv.getUint16(lo + 8, true) !== manifestEntry.method) {
    return { error: "Mismatched manifest.json compression method" };
  }
  if ((lfFlags & 8) === 0) {
    if (dv.getUint32(lo + 18, true) !== manifestEntry.compSize
      || dv.getUint32(lo + 22, true) !== manifestEntry.uncompSize) {
      return { error: "Mismatched manifest.json local ZIP header sizes" };
    }
  }
  const lfNameLen = dv.getUint16(lo + 26, true);
  const lfExtraLen = dv.getUint16(lo + 28, true);
  const dataStart = lo + 30 + lfNameLen + lfExtraLen;
  if (dataStart + manifestEntry.compSize > cdOffset) {
    return { error: "Corrupt manifest.json data bounds" };
  }
  let lfName;
  try { lfName = utf8.decode(bytes.subarray(lo + 30, lo + 30 + lfNameLen)).replace(/\\/g, "/"); }
  catch { return { error: "Invalid UTF-8 manifest.json local header name" }; }
  if (lfName !== "manifest.json") {
    return { error: "Mismatched manifest.json local ZIP header filename" };
  }
  const compBytes = bytes.subarray(dataStart, dataStart + manifestEntry.compSize);

  let manifestBytes;
  if (manifestEntry.method === 0) {
    if (compBytes.byteLength !== manifestEntry.uncompSize) {
      return { error: "manifest.json stored size mismatch" };
    }
    manifestBytes = compBytes;
  } else {
    let inf;
    try { inf = await inflateLimited(compBytes, MAX_MANIFEST_BYTES); }
    catch { return { error: "Failed to decompress manifest.json" }; }
    if (inf.tooLarge) return { error: "manifest.json exceeds decompressed limit" };
    manifestBytes = inf.bytes;
  }

  let m;
  try { m = JSON.parse(utf8.decode(manifestBytes)); }
  catch { return { error: "Invalid UTF-8 JSON in manifest.json" }; }
  if (!isPlainObj(m)) return { error: "manifest.json must be a JSON object" };

  const collectorVersion = String(m.collector_version || "");
  if (!ALLOWED_COLLECTOR_VERSIONS.has(collectorVersion)) {
    return { error: `Unsupported collector_version: ${collectorVersion || "missing"}` };
  }
  if (typeof m.collected_at_utc !== "string" || Number.isNaN(Date.parse(m.collected_at_utc))) {
    return { error: "Invalid manifest.collected_at_utc" };
  }
  const pname = typeof m.player_name === "string" ? m.player_name.trim() : "";
  if (!pname || pname.length > 80 || /[\x00-\x1f\x7f]/.test(pname)) {
    return { error: "Invalid manifest.player_name" };
  }
  if (typeof m.player_sid !== "string" || !STEAM_ID_RE.test(m.player_sid)) {
    return { error: "Invalid manifest.player_sid (expected 17-digit SteamID64)" };
  }
  if (!isPlainObj(m.counts)) return { error: "Missing manifest.counts object" };

  const pSaved = Number(m.counts.profiles_saved ?? 0);
  const bSaved = Number(m.counts.save_backups_saved ?? 0);
  const rSaved = Number(m.counts.vbr_online_saved ?? 0);
  if (!Number.isInteger(pSaved) || pSaved < 0 || !Number.isInteger(bSaved) || bSaved < 0
    || !Number.isInteger(rSaved) || rSaved < 0) {
    return { error: "Invalid manifest.counts values" };
  }
  const profileCount = pSaved + bSaved;
  const replayCount = rSaved;
  if (profileCount + replayCount === 0) return { error: "Bundle contains no profiles or replays" };

  return { collectorVersion, playerSid: m.player_sid, playerName: pname, profileCount, replayCount };
}

async function sha256Hex(bytes) {
  const buf = await crypto.subtle.digest("SHA-256", bytes);
  return Array.from(new Uint8Array(buf), b => b.toString(16).padStart(2, "0")).join("");
}

async function notifyDiscord(env, info) {
  if (!env.DISCORD_WEBHOOK_URL) return;
  const safeName = info.playerName.replace(/[\r\n`@]/g, " ").slice(0, 60);
  const msg = `New JVB upload from **${safeName}** (…${info.playerSid.slice(-4)}, v${info.collectorVersion}): `
    + `${info.replayCount} replays, ${info.profileCount} profiles (${(info.bytes / 1024).toFixed(1)} KB zip) -> \`${info.key}\``;
  try {
    await fetch(env.DISCORD_WEBHOOK_URL, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ content: msg, allowed_mentions: { parse: [] } })
    });
  } catch (_) {}
}

export async function triggerRebuild(env, fetchImpl = fetch, nowMs = Date.now()) {
  const token = String(env.GITHUB_DISPATCH_TOKEN || "").trim();
  const repo = String(env.GITHUB_REPO || "").trim();
  const workflow = String(env.GITHUB_WORKFLOW || "").trim();
  if (!token || !repo || !workflow) {
    return { triggered: false, reason: "unconfigured" };
  }

  let recent = [];
  if (env.UPLOADS && typeof env.UPLOADS.get === "function") {
    try {
      const obj = await env.UPLOADS.get(DISPATCH_STATE_KEY);
      if (obj) {
        const parsed = await obj.json();
        if (parsed && Array.isArray(parsed.timestamps)) {
          recent = parsed.timestamps.filter(
            ts => typeof ts === "number" && Number.isFinite(ts) && ts > nowMs - DISPATCH_WINDOW_MS && ts <= nowMs + 60000
          );
        }
      }
    } catch (_) {}
  }

  if (recent.length >= MAX_DISPATCHES_PER_HOUR) {
    return { triggered: false, reason: "hourly_cap" };
  }

  const url = `https://api.github.com/repos/${repo}/actions/workflows/${encodeURIComponent(workflow)}/dispatches`;
  let res;
  try {
    res = await fetchImpl(url, {
      method: "POST",
      headers: {
        "Authorization": `Bearer ${token}`,
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "jvb-upload-worker/1.1",
        "Content-Type": "application/json"
      },
      body: JSON.stringify({ ref: env.GITHUB_REF || "main" }),
      signal: AbortSignal.timeout(DISPATCH_TIMEOUT_MS)
    });
  } catch (err) {
    console.error("GitHub workflow_dispatch error:", err && err.message ? err.message : String(err));
    return { triggered: false, reason: "network_error" };
  }

  if (!res || !res.ok) {
    console.error("GitHub workflow_dispatch failed:", res ? res.status : "no_response");
    return { triggered: false, reason: `http_${res ? res.status : 0}` };
  }

  if (env.UPLOADS && typeof env.UPLOADS.put === "function") {
    try {
      await env.UPLOADS.put(
        DISPATCH_STATE_KEY,
        JSON.stringify({ timestamps: [...recent, nowMs] }),
        { httpMetadata: { contentType: "application/json" } }
      );
    } catch (_) {}
  }
  return { triggered: true };
}

export default {
  async fetch(req, env, ctx) {
    const origin = req.headers.get("Origin");
    const allowed = env.ALLOWED_ORIGIN || "https://orangew-2.github.io";
    if (origin && origin !== allowed) return jsonRes({ ok: false, error: "Origin not allowed" }, 403, env);

    const path = new URL(req.url).pathname;
    if (req.method === "OPTIONS" && path === "/upload") {
      return new Response(null, { status: 204, headers: corsHeaders(env) });
    }
    if (req.method === "GET" && path === "/health") {
      return jsonRes({ ok: true, service: "jvb-upload" }, 200, env);
    }
    if (path !== "/upload") return jsonRes({ ok: false, error: "Not found" }, 404, env);
    if (req.method !== "POST") return jsonRes({ ok: false, error: "Method not allowed" }, 405, env);

    if (env.UPLOAD_LIMITER) {
      const ip = req.headers.get("CF-Connecting-IP") || "unknown";
      const { success } = await env.UPLOAD_LIMITER.limit({ key: ip });
      if (!success) return jsonRes({ ok: false, error: "Rate limit exceeded; wait a minute and try again" }, 429, env);
    }

    const bodyRes = await readLimitedBody(req, MAX_ZIP_BYTES);
    if (bodyRes.tooLarge) return jsonRes({ ok: false, error: `Bundle exceeds ${MAX_ZIP_BYTES} bytes` }, 413, env);

    const valid = await inspectZip(bodyRes.bytes);
    if (valid.error) return jsonRes({ ok: false, error: valid.error }, 400, env);

    const sha256 = await sha256Hex(bodyRes.bytes);
    const dedupeKey = `dedupe/${sha256}`;
    if (await env.UPLOADS.head(dedupeKey)) {
      return jsonRes({ ok: true, duplicate: true, hash: sha256.slice(0, 12) }, 200, env);
    }

    const nowIso = new Date().toISOString();
    const tsCompact = nowIso.replace(/[-:]/g, "").replace(/\.\d+Z$/, "Z");
    const key = `submissions/${valid.playerSid}_${tsCompact}_${sha256.slice(0, 12)}.zip`;

    await env.UPLOADS.put(key, bodyRes.bytes, {
      httpMetadata: { contentType: "application/zip" },
      customMetadata: {
        player_sid: valid.playerSid,
        player_name: valid.playerName,
        sha256,
        collector_version: valid.collectorVersion,
        replay_count: String(valid.replayCount),
        profile_count: String(valid.profileCount),
        uploaded_at: nowIso
      }
    });
    await env.UPLOADS.put(dedupeKey, new Uint8Array(0), { customMetadata: { key } });
    const dispatch = await triggerRebuild(env);

    if (env.DISCORD_WEBHOOK_URL) {
      ctx.waitUntil(notifyDiscord(env, { ...valid, key, bytes: bodyRes.bytes.byteLength }));
    }
    return jsonRes({
      ok: true,
      duplicate: false,
      key,
      player_name: valid.playerName,
      replays: valid.replayCount,
      profiles: valid.profileCount,
      bytes: bodyRes.bytes.byteLength,
      rebuild_triggered: dispatch.triggered
    }, 201, env);
  }
};
