const MAX_ZIP_BYTES = 15 * 1024 * 1024;
const MAX_ZIP_ENTRIES = 200;
const MAX_UNCOMPRESSED_BYTES = 120 * 1024 * 1024;
const MAX_MANIFEST_BYTES = 64 * 1024;
const MAX_PORTRAIT_BYTES = 256 * 1024;
const AVATAR_PATH_RE = /^\/avatar\/([0-9a-f]{12})\/([huf])\.(webp|png)$/;
const ALLOWED_COLLECTOR_VERSIONS = new Set(["1.0", "1.1", "1.2"]);
const STEAM_ID_RE = /^7656119\d{10}$/;
const DISPATCH_STATE_KEY = "meta/dispatch_state.json";
const DISPATCH_WINDOW_MS = 60 * 60 * 1000;
const DISPATCH_COOLDOWN_MS = 120_000;
const MAX_DISPATCHES_PER_HOUR = 8;
const DISPATCH_TIMEOUT_MS = 2500;
const DISCORD_TIMEOUT_MS = 3000;
const MAX_UPLOADS_PER_SID_PER_HOUR = 4;
const MAX_PENDING_OBJECTS = 250;
const MAX_PENDING_BYTES = 500 * 1024 * 1024;
const MIN_COLLECTED_AT_MS = Date.UTC(2020, 0, 1);
const MAX_FUTURE_SKEW_MS = 86_400_000;

const isPlainObj = v => v !== null && typeof v === "object" && !Array.isArray(v);
const utf8 = new TextDecoder("utf-8", { fatal: true });

function logEvent(event, fields = {}) {
  console.log(JSON.stringify({ event, ...fields }));
}

const DEFAULT_ALLOWED_ORIGINS = ["https://jvbstats.pages.dev", "https://orangew-2.github.io"];

function getAllowedOrigins(env) {
  const raw = env && typeof env.ALLOWED_ORIGIN === "string" ? env.ALLOWED_ORIGIN : "";
  const list = raw.split(",").map(s => s.trim()).filter(Boolean);
  return list.length ? list : DEFAULT_ALLOWED_ORIGINS;
}

function corsHeaders(env, origin = null) {
  const allowed = getAllowedOrigins(env);
  const allowOrigin = origin && allowed.includes(origin) ? origin : allowed[0];
  return {
    "Access-Control-Allow-Origin": allowOrigin,
    "Access-Control-Allow-Methods": "POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type",
    "Vary": "Origin"
  };
}

function jsonRes(body, status, env, origin = null) {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "X-Content-Type-Options": "nosniff",
      "Cache-Control": "no-store",
      ...corsHeaders(env, origin)
    }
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
    if (/^(?:data(?:\/flagged)?|save_backups(?:\/[^/]+)*|replays|portraits)\/$/.test(norm)) {
      return { norm, kind: "dir" };
    }
    return null;
  }
  if (parts.some(p => !p)) return null;
  if (norm === "manifest.json") return { norm, kind: "manifest" };
  if (norm === "replays/vbr_replays.json") return { norm, kind: "replays" };
  if (/^portraits\/(?:head|upper|full)\.(?:webp|png)$/.test(norm)) {
    return (uncompSize > 0 && uncompSize <= MAX_PORTRAIT_BYTES) ? { norm, kind: "portrait" } : null;
  }
  if (/^data\/(?:flagged\/)?profiles[^/]*\.json(?:\.[^/]+)?$/i.test(norm)) return { norm, kind: "profile" };
  if (/^save_backups\/(?:[^/]+\/)*profiles[^/]*\.json(?:\.[^/]+)?$/i.test(norm)) return { norm, kind: "profile" };
  return null;
}

async function inflateLimited(compBytes, maxBytes) {
  const ds = new DecompressionStream("deflate-raw");
  const writer = ds.writable.getWriter();
  const writeDone = writer.write(compBytes).then(() => writer.close());
  writeDone.catch(() => {});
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
          writeDone.catch(() => {});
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

function validateLocalHeader(dv, lo, cdOffset, entryName, flags, method, compSize, uncompSize) {
  if (lo + 30 > cdOffset || dv.getUint32(lo, true) !== 0x04034b50) {
    return { error: `Corrupt local ZIP header for ${entryName}` };
  }
  const lfFlags = dv.getUint16(lo + 6, true);
  if ((lfFlags & 1) !== 0) return { error: `Encrypted ZIP entry not allowed: ${entryName}` };
  if (lfFlags !== flags) return { error: `Mismatched local ZIP header flags for ${entryName}` };
  if (dv.getUint16(lo + 8, true) !== method) {
    return { error: `Mismatched local ZIP compression method for ${entryName}` };
  }
  if ((lfFlags & 8) === 0) {
    if (dv.getUint32(lo + 18, true) !== compSize || dv.getUint32(lo + 22, true) !== uncompSize) {
      return { error: `Mismatched local ZIP header sizes for ${entryName}` };
    }
  }
  const lfNameLen = dv.getUint16(lo + 26, true);
  const lfExtraLen = dv.getUint16(lo + 28, true);
  const dataStart = lo + 30 + lfNameLen + lfExtraLen;
  const dataEnd = dataStart + compSize;
  if (dataEnd > cdOffset) {
    return { error: `Corrupt local ZIP data range for ${entryName}` };
  }
  return { dataStart, dataEnd };
}

export async function inspectZip(bytes, nowMs = Date.now()) {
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
    return { error: `ZIP entry count (${totalEntries}) out of allowed range (1..${MAX_ZIP_ENTRIES})` };
  }
  if (cdOffset + cdSize > eocdOffset) return { error: "Corrupt ZIP central directory bounds" };

  const seenNames = new Set();
  const spans = [];
  let pos = cdOffset;
  const cdEnd = cdOffset + cdSize;
  let totalUncompressed = 0;
  let hasProfile = false;
  let hasReplays = false;
  let portraitCount = 0;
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

    const lh = validateLocalHeader(dv, localOffset, cdOffset, allowed.norm, flags, method, compSize, uncompSize);
    if (lh.error) return { error: lh.error };
    spans.push({ start: localOffset, end: lh.dataEnd });

    if (allowed.kind === "profile") hasProfile = true;
    else if (allowed.kind === "replays") hasReplays = true;
    else if (allowed.kind === "portrait") portraitCount += 1;
    else if (allowed.kind === "manifest") {
      manifestEntry = { method, compSize, uncompSize, dataStart: lh.dataStart };
    }

    pos += 46 + nameLen + extraLen + commentLen;
  }
  if (pos !== cdEnd) return { error: "ZIP central directory size mismatch" };

  spans.sort((a, b) => a.start - b.start || a.end - b.end);
  for (let i = 1; i < spans.length; i++) {
    if (spans[i].start < spans[i - 1].end) {
      return { error: "Overlapping ZIP entry byte ranges" };
    }
  }

  if (!manifestEntry) return { error: "Missing manifest.json in ZIP" };
  if (!hasProfile && !hasReplays) return { error: "ZIP contains no profiles or replays" };
  if (manifestEntry.uncompSize > MAX_MANIFEST_BYTES) {
    return { error: "manifest.json exceeds uncompressed size limit" };
  }

  const compBytes = bytes.subarray(manifestEntry.dataStart, manifestEntry.dataStart + manifestEntry.compSize);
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
  const collectedMs = typeof m.collected_at_utc === "string" ? Date.parse(m.collected_at_utc) : NaN;
  if (!Number.isFinite(collectedMs) || collectedMs < MIN_COLLECTED_AT_MS || collectedMs > nowMs + MAX_FUTURE_SKEW_MS) {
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
  if (profileCount > 0 && !hasProfile) return { error: "manifest.counts reports profiles missing from ZIP" };
  if (replayCount > 0 && !hasReplays) return { error: "manifest.counts reports replays missing from ZIP" };

  return { collectorVersion, playerSid: m.player_sid, playerName: pname, profileCount, replayCount, portraitCount };
}

async function sha256Hex(bytes) {
  const buf = await crypto.subtle.digest("SHA-256", bytes);
  return Array.from(new Uint8Array(buf), b => b.toString(16).padStart(2, "0")).join("");
}

async function notifyDiscord(env, info) {
  if (!env.DISCORD_WEBHOOK_URL) return;
  const safeName = info.playerName.replace(/[\r\n`@]/g, " ").slice(0, 60);
  const pNote = info.portraitCount > 0 ? `, ${info.portraitCount} portrait${info.portraitCount === 1 ? "" : "s"}` : "";
  const msg = `New JVB upload from **${safeName}** (…${info.playerSid.slice(-4)}, v${info.collectorVersion}): `
    + `${info.replayCount} replays, ${info.profileCount} profiles${pNote} (${(info.bytes / 1024).toFixed(1)} KB zip) -> \`${info.key}\``;
  try {
    const res = await fetch(env.DISCORD_WEBHOOK_URL, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ content: msg, allowed_mentions: { parse: [] } }),
      signal: AbortSignal.timeout(DISCORD_TIMEOUT_MS)
    });
    if (!res.ok) {
      console.error("Discord webhook failed:", res.status);
    }
  } catch (err) {
    console.error("Discord webhook error:", err && err.message ? err.message : String(err));
  }
}

function filterRecentTimestamps(raw, nowMs) {
  if (!raw || !Array.isArray(raw.timestamps)) return [];
  return raw.timestamps.filter(
    ts => typeof ts === "number" && Number.isFinite(ts) && ts > nowMs - DISPATCH_WINDOW_MS && ts <= nowMs + 60000
  );
}

async function readDispatchState(uploads, nowMs) {
  let recent = [];
  let etag = null;
  if (uploads && typeof uploads.get === "function") {
    try {
      const obj = await uploads.get(DISPATCH_STATE_KEY);
      if (obj) {
        etag = obj.etag || null;
        recent = filterRecentTimestamps(await obj.json(), nowMs);
      }
    } catch (err) {
      console.error("R2 dispatch state read error:", err && err.message ? err.message : String(err));
    }
  }
  return { recent, etag };
}

export async function triggerRebuild(env, fetchImpl = fetch, nowMs = Date.now()) {
  const token = String((env && env.GITHUB_DISPATCH_TOKEN) || "").trim();
  const repo = String((env && env.GITHUB_REPO) || "").trim();
  const workflow = String((env && env.GITHUB_WORKFLOW) || "").trim();
  if (!token || !repo || !workflow) {
    return { triggered: false, reason: "unconfigured" };
  }

  const { recent, etag } = await readDispatchState(env.UPLOADS, nowMs);
  if (recent.some(ts => ts > nowMs - DISPATCH_COOLDOWN_MS)) {
    return { triggered: false, reason: "cooldown" };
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
        "User-Agent": "jvb-upload-worker/1.2",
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
      const onlyIf = etag ? { etagMatches: etag } : { etagDoesNotMatch: "*" };
      const putRes = await env.UPLOADS.put(
        DISPATCH_STATE_KEY,
        JSON.stringify({ timestamps: [...recent, nowMs] }),
        { httpMetadata: { contentType: "application/json" }, onlyIf }
      );
      if (putRes === null) {
        const fresh = await readDispatchState(env.UPLOADS, nowMs);
        const retryOnlyIf = fresh.etag ? { etagMatches: fresh.etag } : { etagDoesNotMatch: "*" };
        const retryRes = await env.UPLOADS.put(
          DISPATCH_STATE_KEY,
          JSON.stringify({ timestamps: [...fresh.recent, nowMs] }),
          { httpMetadata: { contentType: "application/json" }, onlyIf: retryOnlyIf }
        );
        if (retryRes === null) {
          console.error("R2 dispatch state CAS conflict after retry");
        }
      }
    } catch (err) {
      console.error("R2 dispatch state write error:", err && err.message ? err.message : String(err));
    }
  }
  return { triggered: true };
}

async function checkGlobalInboxCap(uploads, incomingBytes) {
  if (!uploads || typeof uploads.list !== "function") {
    return { exceeded: false, count: 0, bytes: 0 };
  }
  let count = 0;
  let bytes = 0;
  let cursor;
  do {
    const page = await uploads.list(
      cursor
        ? { prefix: "submissions/", limit: MAX_PENDING_OBJECTS, cursor }
        : { prefix: "submissions/", limit: MAX_PENDING_OBJECTS }
    );
    const objs = Array.isArray(page && page.objects) ? page.objects : [];
    for (const obj of objs) {
      count += 1;
      bytes += Number(obj && obj.size ? obj.size : 0);
      if (count >= MAX_PENDING_OBJECTS || bytes + incomingBytes > MAX_PENDING_BYTES) {
        return { exceeded: true, count, bytes };
      }
    }
    cursor = page && page.truncated ? page.cursor : undefined;
  } while (cursor);
  return { exceeded: false, count, bytes };
}

async function readSidRate(uploads, sidHash16, nowMs) {
  const rateKey = `meta/sid_rate/${sidHash16}.json`;
  if (!uploads || typeof uploads.get !== "function" || typeof uploads.put !== "function") {
    return { supported: false, limited: false, rateKey, recent: [], etag: null };
  }
  let recent = [];
  let etag = null;
  try {
    const obj = await uploads.get(rateKey);
    if (obj) {
      etag = obj.etag || null;
      recent = filterRecentTimestamps(await obj.json(), nowMs);
    }
  } catch (err) {
    console.error("R2 sid rate read error:", err && err.message ? err.message : String(err));
  }
  return { supported: true, limited: recent.length >= MAX_UPLOADS_PER_SID_PER_HOUR, rateKey, recent, etag };
}

export async function runScheduledCheck(env, fetchImpl = fetch, nowMs = Date.now()) {
  if (!env || !env.UPLOADS || typeof env.UPLOADS.list !== "function") {
    logEvent("scheduled_check_skipped", { reason: "no_uploads_binding" });
    return { checked: false, pending: false, triggered: false, reason: "no_uploads_binding" };
  }
  const page = await env.UPLOADS.list({ prefix: "submissions/", limit: 1 });
  const hasPending = Array.isArray(page && page.objects) && page.objects.length > 0;
  if (!hasPending) {
    return { checked: true, pending: false, triggered: false, reason: "empty_inbox" };
  }
  const dispatch = await triggerRebuild(env, fetchImpl, nowMs);
  const reason = dispatch.reason || "ok";
  logEvent("scheduled_rebuild_check", { pending: true, triggered: dispatch.triggered, reason });
  return { checked: true, pending: true, triggered: dispatch.triggered, reason };
}

async function serveAvatar(req, env, ctx, match) {
  if (req.method !== "GET" && req.method !== "HEAD") {
    return new Response("Method not allowed", { status: 405, headers: { "Allow": "GET, HEAD" } });
  }
  const [, id, crop, ext] = match;
  const r2Key = `avatars/${id}/${crop}.${ext}`;
  const cache = typeof caches !== "undefined" && caches && caches.default ? caches.default : null;
  const cacheReq = cache ? new Request(req.url, { method: "GET" }) : null;
  if (cache && req.method === "GET") {
    const hit = await cache.match(cacheReq);
    if (hit) return hit;
  }
  if (!env || !env.UPLOADS || typeof env.UPLOADS.get !== "function") {
    return new Response("Not found", { status: 404, headers: { "Cache-Control": "no-store" } });
  }
  const obj = req.method === "HEAD" && typeof env.UPLOADS.head === "function"
    ? await env.UPLOADS.head(r2Key)
    : await env.UPLOADS.get(r2Key);
  if (!obj) {
    return new Response("Not found", { status: 404, headers: { "Cache-Control": "public, max-age=60" } });
  }
  const headers = {
    "Content-Type": ext === "webp" ? "image/webp" : "image/png",
    "Cache-Control": "public, max-age=31536000, immutable",
    "X-Content-Type-Options": "nosniff",
    "Content-Disposition": "inline",
    "Access-Control-Allow-Origin": "*",
    ...(obj.httpEtag ? { "ETag": obj.httpEtag } : (obj.etag ? { "ETag": obj.etag } : {}))
  };
  if (req.method === "HEAD") return new Response(null, { status: 200, headers });
  const body = obj.body !== undefined ? obj.body : await obj.arrayBuffer();
  const res = new Response(body, { status: 200, headers });
  if (cache && cacheReq) {
    const putP = cache.put(cacheReq, res.clone()).catch(() => {});
    if (ctx && typeof ctx.waitUntil === "function") ctx.waitUntil(putP);
  }
  return res;
}

export default {
  async fetch(req, env, ctx) {
    const origin = req.headers.get("Origin");
    try {
      const path = new URL(req.url).pathname;
      const avatarMatch = AVATAR_PATH_RE.exec(path);
      if (avatarMatch) {
        return await serveAvatar(req, env, ctx, avatarMatch);
      }

      const allowedOrigins = getAllowedOrigins(env);
      const originAllowed = Boolean(origin && allowedOrigins.includes(origin));
      if (origin && !originAllowed) {
        logEvent("upload_rejected", { reason: "origin_mismatch" });
        return jsonRes({ ok: false, error: "Origin not allowed" }, 403, env, origin);
      }

      if (req.method === "OPTIONS" && path === "/upload") {
        return new Response(null, { status: 204, headers: corsHeaders(env, origin) });
      }
      if (req.method === "GET" && path === "/health") {
        return jsonRes({ ok: true, service: "jvb-upload" }, 200, env, origin);
      }
      if (path !== "/upload") return jsonRes({ ok: false, error: "Not found" }, 404, env, origin);
      if (req.method !== "POST") return jsonRes({ ok: false, error: "Method not allowed" }, 405, env, origin);

      if (!originAllowed) {
        logEvent("upload_rejected", { reason: "missing_origin" });
        return jsonRes({ ok: false, error: "Origin not allowed" }, 403, env, origin);
      }

      if (env && env.UPLOAD_LIMITER) {
        const ip = req.headers.get("CF-Connecting-IP") || "unknown";
        const { success } = await env.UPLOAD_LIMITER.limit({ key: ip });
        if (!success) {
          logEvent("upload_rate_limited", { reason: "ip_limiter" });
          return jsonRes({ ok: false, error: "Rate limit exceeded; wait a minute and try again" }, 429, env, origin);
        }
      }

      const bodyRes = await readLimitedBody(req, MAX_ZIP_BYTES);
      if (bodyRes.tooLarge) {
        logEvent("upload_rejected", { reason: "payload_too_large" });
        return jsonRes({ ok: false, error: `Bundle exceeds ${MAX_ZIP_BYTES} bytes` }, 413, env, origin);
      }

      const nowMs = Date.now();
      const valid = await inspectZip(bodyRes.bytes, nowMs);
      if (valid.error) {
        logEvent("upload_rejected", { reason: "invalid_zip", detail: valid.error });
        return jsonRes({ ok: false, error: valid.error }, 400, env, origin);
      }

      const [sha256, sidHash16Full] = await Promise.all([
        sha256Hex(bodyRes.bytes),
        sha256Hex(new TextEncoder().encode(valid.playerSid))
      ]);
      const dedupeKey = `dedupe/${sha256}`;
      const sidHash16 = sidHash16Full.slice(0, 16);
      const [existing, sidRate, inbox] = await Promise.all([
        env.UPLOADS.head(dedupeKey),
        readSidRate(env.UPLOADS, sidHash16, nowMs),
        checkGlobalInboxCap(env.UPLOADS, bodyRes.bytes.byteLength)
      ]);
      if (existing) {
        logEvent("upload_duplicate", { hash: sha256.slice(0, 12) });
        return jsonRes({ ok: true, duplicate: true, hash: sha256.slice(0, 12) }, 200, env, origin);
      }
      if (sidRate.limited) {
        logEvent("upload_rate_limited", { reason: "sid_hourly_cap", sid_hash: sidHash16 });
        return jsonRes({ ok: false, error: "Hourly upload limit reached for this account; try again later" }, 429, env, origin);
      }
      if (inbox.exceeded) {
        logEvent("upload_cap_exceeded", { count: inbox.count, bytes: inbox.bytes });
        return jsonRes({ ok: false, error: "Upload inbox is temporarily full; try again later" }, 503, env, origin);
      }

      const nowIso = new Date(nowMs).toISOString();
      const tsCompact = nowIso.replace(/[-:]/g, "").replace(/\.\d+Z$/, "Z");
      const key = `submissions/${sidHash16.slice(0, 8)}_${tsCompact}_${sha256.slice(0, 12)}.zip`;
      const asciiName = valid.playerName.replace(/[^\x20-\x7e]/g, "?").slice(0, 80);

      await env.UPLOADS.put(key, bodyRes.bytes, {
        httpMetadata: { contentType: "application/zip" },
        customMetadata: {
          sid_hash: sidHash16,
          sid4: valid.playerSid.slice(-4),
          player_name: asciiName,
          sha256,
          collector_version: valid.collectorVersion,
          replay_count: String(valid.replayCount),
          profile_count: String(valid.profileCount),
          uploaded_at: nowIso
        }
      });
      const metaWrites = [
        env.UPLOADS.put(dedupeKey, new Uint8Array(0), { customMetadata: { key } }).catch(err => {
          console.error("R2 dedupe write error:", err && err.message ? err.message : String(err));
        })
      ];
      if (sidRate.supported) {
        metaWrites.push(
          env.UPLOADS.put(
            sidRate.rateKey,
            JSON.stringify({ timestamps: [...sidRate.recent, nowMs] }),
            {
              httpMetadata: { contentType: "application/json" },
              ...(sidRate.etag ? { onlyIf: { etagMatches: sidRate.etag } } : {})
            }
          ).catch(err => {
            console.error("R2 sid rate write error:", err && err.message ? err.message : String(err));
          })
        );
      }
      await Promise.all(metaWrites);

      const dispatch = await triggerRebuild(env, fetch, nowMs);
      logEvent("upload_accepted", {
        key,
        sid_hash: sidHash16,
        bytes: bodyRes.bytes.byteLength,
        replays: valid.replayCount,
        profiles: valid.profileCount,
        rebuild_triggered: dispatch.triggered
      });

      if (env.DISCORD_WEBHOOK_URL) {
        const p = notifyDiscord(env, { ...valid, key, bytes: bodyRes.bytes.byteLength });
        if (ctx && typeof ctx.waitUntil === "function") ctx.waitUntil(p);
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
      }, 201, env, origin);
    } catch (err) {
      console.error(JSON.stringify({
        event: "upload_internal_error",
        error: err && err.message ? err.message : String(err)
      }));
      return jsonRes({ ok: false, error: "Internal server error" }, 500, env, origin);
    }
  },

  async scheduled(event, env, ctx) {
    const work = runScheduledCheck(env).catch(err => {
      console.error(JSON.stringify({
        event: "scheduled_check_error",
        error: err && err.message ? err.message : String(err)
      }));
    });
    if (ctx && typeof ctx.waitUntil === "function") ctx.waitUntil(work);
    else await work;
  }
};
