const MAX_BODY_BYTES = 2 * 1024 * 1024;
const MAX_REPLAYS = 500;
const MAX_PROFILES = 10;
const MAX_JSON_DEPTH = 24;
const MAX_JSON_NODES = 150000;
const STEAM_ID_RE = /^7656119\d{10}$/;
const FORBIDDEN_KEYS = new Set([
  "chat", "cfg", "bindings", "seals", "achievements", "cosmetics",
  "settings", "ui_prefs", "steam_token", "token", "auth_token",
  "password", "frames", "pose_frames", "poses"
]);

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

function scanJsonSafety(root) {
  const stack = [[root, 0]];
  let nodes = 0;
  while (stack.length) {
    const [val, depth] = stack.pop();
    if (depth > MAX_JSON_DEPTH) return `JSON depth exceeds limit (${MAX_JSON_DEPTH})`;
    if (++nodes > MAX_JSON_NODES) return `JSON size exceeds node limit (${MAX_JSON_NODES})`;
    if (Array.isArray(val)) {
      for (let i = 0; i < val.length; i++) stack.push([val[i], depth + 1]);
    } else if (isPlainObj(val)) {
      for (const k of Object.keys(val)) {
        if (FORBIDDEN_KEYS.has(k.toLowerCase())) return `Forbidden unscrubbed field present: ${k}`;
        stack.push([val[k], depth + 1]);
      }
    }
  }
  return null;
}

function validatePayload(data) {
  if (!isPlainObj(data)) return { error: "Payload root must be a JSON object" };
  const safetyErr = scanJsonSafety(data);
  if (safetyErr) return { error: safetyErr };

  const m = data.manifest;
  if (!isPlainObj(m)) return { error: "Missing manifest object" };
  if (typeof m.collector_version !== "string" || !m.collector_version.trim() || m.collector_version.length > 32) {
    return { error: "Invalid manifest.collector_version" };
  }
  if (typeof m.collected_at_utc !== "string" || Number.isNaN(Date.parse(m.collected_at_utc))) {
    return { error: "Invalid manifest.collected_at_utc" };
  }
  const pname = typeof m.player_name === "string" ? m.player_name.trim() : "";
  if (!pname || pname.length > 80) return { error: "Invalid manifest.player_name" };
  if (typeof m.player_sid !== "string" || !STEAM_ID_RE.test(m.player_sid)) {
    return { error: "Invalid manifest.player_sid (expected 17-digit SteamID64)" };
  }

  let profileCount = 0;
  if (data.profiles !== undefined) {
    if (Array.isArray(data.profiles)) {
      if (data.profiles.length > MAX_PROFILES) return { error: `Too many profile files (max ${MAX_PROFILES})` };
      if (!data.profiles.every(isPlainObj)) return { error: "Invalid profiles entry" };
      profileCount = data.profiles.length;
    } else if (isPlainObj(data.profiles) && Array.isArray(data.profiles.profiles)) {
      if (data.profiles.profiles.length > MAX_PROFILES) return { error: `Too many profiles (max ${MAX_PROFILES})` };
      profileCount = data.profiles.profiles.length;
    } else {
      return { error: "Invalid profiles field" };
    }
  }

  let replayCount = 0;
  if (data.vbr_replays !== undefined) {
    if (!Array.isArray(data.vbr_replays) || data.vbr_replays.length > MAX_REPLAYS) {
      return { error: `vbr_replays must be an array of at most ${MAX_REPLAYS} entries` };
    }
    for (let i = 0; i < data.vbr_replays.length; i++) {
      const r = data.vbr_replays[i];
      if (!isPlainObj(r) || typeof r.file !== "string" || !r.file || r.file.length > 160
        || !isPlainObj(r.meta) || !Array.isArray(r.slots) || !Array.isArray(r.events)) {
        return { error: `Invalid replay entry at vbr_replays[${i}]` };
      }
    }
    replayCount = data.vbr_replays.length;
  }

  if (profileCount + replayCount === 0) return { error: "Payload contains no profiles or replays" };
  return { playerSid: m.player_sid, playerName: pname, profileCount, replayCount };
}

async function sha256Hex(bytes) {
  const buf = await crypto.subtle.digest("SHA-256", bytes);
  return Array.from(new Uint8Array(buf), b => b.toString(16).padStart(2, "0")).join("");
}

async function gzipBytes(bytes) {
  const cs = new CompressionStream("gzip");
  const writer = cs.writable.getWriter();
  const writeDone = writer.write(bytes).then(() => writer.close());
  const compressed = await new Response(cs.readable).arrayBuffer();
  await writeDone;
  return new Uint8Array(compressed);
}

async function notifyDiscord(env, info) {
  if (!env.DISCORD_WEBHOOK_URL) return;
  const safeName = info.playerName.replace(/[\r\n`@]/g, " ").slice(0, 60);
  const msg = `New JVB upload from **${safeName}** (…${info.playerSid.slice(-4)}): `
    + `${info.replayCount} replays, ${info.profileCount} profiles (${(info.gzBytes / 1024).toFixed(1)} KB gz) -> \`${info.key}\``;
  try {
    await fetch(env.DISCORD_WEBHOOK_URL, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ content: msg, allowed_mentions: { parse: [] } })
    });
  } catch (_) {}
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

    const bodyRes = await readLimitedBody(req, MAX_BODY_BYTES);
    if (bodyRes.tooLarge) return jsonRes({ ok: false, error: `Payload exceeds ${MAX_BODY_BYTES} bytes` }, 413, env);

    let data;
    try { data = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bodyRes.bytes)); }
    catch { return jsonRes({ ok: false, error: "Invalid UTF-8 JSON body" }, 400, env); }

    const valid = validatePayload(data);
    if (valid.error) return jsonRes({ ok: false, error: valid.error }, 400, env);

    const sha256 = await sha256Hex(bodyRes.bytes);
    const dedupeKey = `dedupe/${sha256}`;
    if (await env.UPLOADS.head(dedupeKey)) {
      return jsonRes({ ok: true, duplicate: true, hash: sha256.slice(0, 12) }, 200, env);
    }

    const nowIso = new Date().toISOString();
    const tsCompact = nowIso.replace(/[-:]/g, "").replace(/\.\d+Z$/, "Z");
    const key = `submissions/${valid.playerSid}_${tsCompact}_${sha256.slice(0, 12)}.json.gz`;
    const gz = await gzipBytes(bodyRes.bytes);

    await env.UPLOADS.put(key, gz, {
      httpMetadata: { contentType: "application/gzip" },
      customMetadata: {
        player_sid: valid.playerSid,
        player_name: valid.playerName,
        sha256,
        replay_count: String(valid.replayCount),
        profile_count: String(valid.profileCount),
        uploaded_at: nowIso
      }
    });
    await env.UPLOADS.put(dedupeKey, new Uint8Array(0), { customMetadata: { key } });

    if (env.DISCORD_WEBHOOK_URL) {
      ctx.waitUntil(notifyDiscord(env, { ...valid, key, gzBytes: gz.byteLength }));
    }
    return jsonRes({
      ok: true, duplicate: false, key,
      replays: valid.replayCount, profiles: valid.profileCount, bytes_gz: gz.byteLength
    }, 201, env);
  }
};
