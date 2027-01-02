import test from "node:test";
import assert from "node:assert/strict";
import { deflateRawSync } from "node:zlib";
import worker, { inspectZip, triggerRebuild, runScheduledCheck } from "../worker/index.js";

const ALLOWED_ORIGIN = "https://jvbstats.pages.dev";
const LEGACY_ORIGIN = "https://orangew-2.github.io";
const VALID_SID = "76561198012345678";
const utf8 = new TextEncoder();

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

function buildZip(entries) {
  const localParts = [];
  const cdParts = [];
  let offset = 0;

  for (const entry of entries) {
    const nameBytes = utf8.encode(entry.name);
    const rawBytes = typeof entry.data === "string" ? utf8.encode(entry.data) : entry.data;
    const method = entry.method ?? 8;
    const compBytes = method === 0 ? rawBytes : new Uint8Array(deflateRawSync(rawBytes));
    const crc = crc32(rawBytes);
    const flags = entry.flags ?? 0x0800;
    const cdUncomp = entry.cdUncompSize ?? rawBytes.length;
    const lfFlags = entry.lfFlags ?? flags;
    const lfMethod = entry.lfMethod ?? method;
    const lfComp = entry.lfCompSize ?? compBytes.length;
    const lfUncomp = entry.lfUncompSize ?? rawBytes.length;
    const localOffset = entry.overrideLocalOffset ?? offset;

    const lf = new Uint8Array(30 + nameBytes.length);
    const ldv = new DataView(lf.buffer);
    ldv.setUint32(0, entry.lfMagic ?? 0x04034b50, true);
    ldv.setUint16(4, 20, true);
    ldv.setUint16(6, lfFlags, true);
    ldv.setUint16(8, lfMethod, true);
    ldv.setUint32(14, crc, true);
    ldv.setUint32(18, lfComp, true);
    ldv.setUint32(22, lfUncomp, true);
    ldv.setUint16(26, nameBytes.length, true);
    lf.set(nameBytes, 30);

    const cd = new Uint8Array(46 + nameBytes.length);
    const cdv = new DataView(cd.buffer);
    cdv.setUint32(0, 0x02014b50, true);
    cdv.setUint16(4, 20, true);
    cdv.setUint16(6, 20, true);
    cdv.setUint16(8, flags, true);
    cdv.setUint16(10, method, true);
    cdv.setUint32(16, crc, true);
    cdv.setUint32(20, compBytes.length, true);
    cdv.setUint32(24, cdUncomp, true);
    cdv.setUint16(28, nameBytes.length, true);
    cdv.setUint32(42, localOffset, true);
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

function makeManifest(overrides = {}) {
  return JSON.stringify({
    collector_version: "1.1",
    collected_at_utc: new Date().toISOString(),
    player_name: "OrangeW",
    player_sid: VALID_SID,
    counts: {
      profiles_saved: 1,
      save_backups_saved: 0,
      vbr_online_saved: 0,
      ...(overrides.counts || {})
    },
    ...overrides,
    ...(overrides.counts ? { counts: overrides.counts } : {})
  });
}

function makeValidZip(manifestOverrides = {}, extraEntries = null) {
  const entries = [
    { name: "manifest.json", data: makeManifest(manifestOverrides) },
    ...(extraEntries || [{ name: "data/profiles.json", data: JSON.stringify({ profiles: [] }) }])
  ];
  return buildZip(entries);
}

function createMockR2(initialObjects = []) {
  const store = new Map();
  let seq = 1;
  for (const item of initialObjects) {
    const raw = typeof item.body === "string" ? utf8.encode(item.body) : (item.body || new Uint8Array(0));
    store.set(item.key, {
      key: item.key,
      bytes: raw,
      size: item.size ?? raw.byteLength,
      etag: item.etag || `etag-${seq++}`,
      customMetadata: item.customMetadata || {}
    });
  }
  return {
    store,
    async head(key) {
      const obj = store.get(key);
      return obj ? { key: obj.key, size: obj.size, etag: obj.etag, customMetadata: obj.customMetadata } : null;
    },
    async get(key) {
      const obj = store.get(key);
      if (!obj) return null;
      return {
        key: obj.key,
        size: obj.size,
        etag: obj.etag,
        body: obj.bytes,
        customMetadata: obj.customMetadata,
        async arrayBuffer() { return obj.bytes.slice().buffer; },
        async json() { return JSON.parse(new TextDecoder().decode(obj.bytes)); }
      };
    },
    async put(key, val, opts = {}) {
      const existing = store.get(key);
      if (opts.onlyIf) {
        if (opts.onlyIf.etagMatches && (!existing || existing.etag !== opts.onlyIf.etagMatches)) {
          return null;
        }
        if (opts.onlyIf.etagDoesNotMatch === "*" && existing) {
          return null;
        }
      }
      const bytes = typeof val === "string" ? utf8.encode(val) : new Uint8Array(val);
      const rec = {
        key,
        bytes,
        size: bytes.byteLength,
        etag: `etag-${seq++}`,
        customMetadata: opts.customMetadata || {}
      };
      store.set(key, rec);
      return { key, size: rec.size, etag: rec.etag };
    },
    async list({ prefix = "" } = {}) {
      const objects = [];
      for (const obj of store.values()) {
        if (obj.key.startsWith(prefix)) objects.push({ key: obj.key, size: obj.size, etag: obj.etag });
      }
      return { objects, truncated: false };
    }
  };
}

function makeEnv(overrides = {}) {
  return {
    ALLOWED_ORIGIN: ALLOWED_ORIGIN,
    UPLOADS: createMockR2(),
    UPLOAD_LIMITER: { async limit() { return { success: true }; } },
    ...overrides
  };
}

function makeUploadReq(bytes, origin = ALLOWED_ORIGIN) {
  const headers = { "Content-Type": "application/zip" };
  if (origin !== null) headers.Origin = origin;
  return new Request("https://worker.example/upload", { method: "POST", headers, body: bytes });
}

test("GET /health and OPTIONS /upload return CORS and security headers", async () => {
  const env = makeEnv();
  const health = await worker.fetch(new Request("https://worker.example/health"), env, {});
  assert.equal(health.status, 200);
  assert.equal(health.headers.get("X-Content-Type-Options"), "nosniff");
  assert.equal(health.headers.get("Cache-Control"), "no-store");
  assert.equal(health.headers.get("Access-Control-Allow-Origin"), ALLOWED_ORIGIN);

  const preflight = await worker.fetch(
    new Request("https://worker.example/upload", { method: "OPTIONS", headers: { Origin: ALLOWED_ORIGIN } }),
    env,
    {}
  );
  assert.equal(preflight.status, 204);
  assert.equal(preflight.headers.get("Access-Control-Allow-Origin"), ALLOWED_ORIGIN);
});

test("POST /upload rejects missing or mismatched Origin with 403", async () => {
  const env = makeEnv();
  const zip = makeValidZip();
  const rMissing = await worker.fetch(makeUploadReq(zip, null), env, {});
  assert.equal(rMissing.status, 403);
  const rBad = await worker.fetch(makeUploadReq(zip, "https://evil.example"), env, {});
  assert.equal(rBad.status, 403);
  assert.equal(rBad.headers.get("Access-Control-Allow-Origin"), ALLOWED_ORIGIN);
});

test("Comma-separated ALLOWED_ORIGIN echoes matched origin without reflecting unlisted origins", async () => {
  const env = makeEnv({ ALLOWED_ORIGIN: `${ALLOWED_ORIGIN}, ${LEGACY_ORIGIN}` });
  const prePrimary = await worker.fetch(
    new Request("https://worker.example/upload", { method: "OPTIONS", headers: { Origin: ALLOWED_ORIGIN } }),
    env,
    {}
  );
  assert.equal(prePrimary.status, 204);
  assert.equal(prePrimary.headers.get("Access-Control-Allow-Origin"), ALLOWED_ORIGIN);

  const preLegacy = await worker.fetch(
    new Request("https://worker.example/upload", { method: "OPTIONS", headers: { Origin: LEGACY_ORIGIN } }),
    env,
    {}
  );
  assert.equal(preLegacy.status, 204);
  assert.equal(preLegacy.headers.get("Access-Control-Allow-Origin"), LEGACY_ORIGIN);

  const uploadLegacy = await worker.fetch(makeUploadReq(makeValidZip(), LEGACY_ORIGIN), env, { waitUntil() {} });
  assert.equal(uploadLegacy.status, 201);
  assert.equal(uploadLegacy.headers.get("Access-Control-Allow-Origin"), LEGACY_ORIGIN);

  const rejected = await worker.fetch(makeUploadReq(makeValidZip(), "https://evil.example"), env, {});
  assert.equal(rejected.status, 403);
  assert.equal(rejected.headers.get("Access-Control-Allow-Origin"), ALLOWED_ORIGIN);
});

test("Valid minimal ZIP upload stores hashed SID key/metadata and deduplicates repeats", async () => {
  const env = makeEnv();
  const zip = makeValidZip({ player_name: "OrangeW\u2605" });
  const res = await worker.fetch(makeUploadReq(zip), env, { waitUntil() {} });
  assert.equal(res.status, 201);
  const body = await res.json();
  assert.equal(body.ok, true);
  assert.equal(body.duplicate, false);
  assert.ok(!body.key.includes(VALID_SID), "R2 key must not embed raw SteamID64");
  assert.match(body.key, /^submissions\/[0-9a-f]{8}_\d{8}T\d{6}Z_[0-9a-f]{12}\.zip$/);

  const stored = env.UPLOADS.store.get(body.key);
  assert.ok(stored);
  assert.equal(stored.customMetadata.player_sid, undefined);
  assert.match(stored.customMetadata.sid_hash, /^[0-9a-f]{16}$/);
  assert.equal(stored.customMetadata.sid4, "5678");
  assert.equal(stored.customMetadata.player_name, "OrangeW?");

  const dup = await worker.fetch(makeUploadReq(zip), env, { waitUntil() {} });
  assert.equal(dup.status, 200);
  const dupBody = await dup.json();
  assert.equal(dupBody.duplicate, true);
});

test("inspectZip rejects local header mismatch and overlapping ZIP byte ranges", async () => {
  const badFlagsZip = buildZip([
    { name: "manifest.json", data: makeManifest(), lfFlags: 0x0000 },
    { name: "data/profiles.json", data: "{}" }
  ]);
  const r1 = await inspectZip(badFlagsZip);
  assert.match(r1.error, /Mismatched local ZIP header flags/);

  // Build a genuine overlapping-span ZIP where entry 1 (stored) embeds entry 2's valid local header inside its data.
  const mBytes = utf8.encode(makeManifest());
  const e2Name = utf8.encode("manifest.json");
  const e2Comp = new Uint8Array(deflateRawSync(mBytes));
  const e2Local = new Uint8Array(30 + e2Name.length + e2Comp.length);
  const e2v = new DataView(e2Local.buffer);
  e2v.setUint32(0, 0x04034b50, true);
  e2v.setUint16(4, 20, true);
  e2v.setUint16(6, 0x0800, true);
  e2v.setUint16(8, 8, true);
  e2v.setUint32(14, crc32(mBytes), true);
  e2v.setUint32(18, e2Comp.length, true);
  e2v.setUint32(22, mBytes.length, true);
  e2v.setUint16(26, e2Name.length, true);
  e2Local.set(e2Name, 30);
  e2Local.set(e2Comp, 30 + e2Name.length);

  const e1Data = new Uint8Array(16 + e2Local.length);
  e1Data.fill(0x20, 0, 16);
  e1Data.set(e2Local, 16);
  const e1Name = utf8.encode("data/profiles.json");
  const e1LfLen = 30 + e1Name.length;
  const overlapOffset = e1LfLen + 16;

  const overlapZip = (() => {
    const lf1 = new Uint8Array(e1LfLen);
    const l1v = new DataView(lf1.buffer);
    l1v.setUint32(0, 0x04034b50, true);
    l1v.setUint16(4, 20, true);
    l1v.setUint16(6, 0x0800, true);
    l1v.setUint16(8, 0, true);
    l1v.setUint32(14, crc32(e1Data), true);
    l1v.setUint32(18, e1Data.length, true);
    l1v.setUint32(22, e1Data.length, true);
    l1v.setUint16(26, e1Name.length, true);
    lf1.set(e1Name, 30);

    const makeCd = (nameBytes, method, crc, cLen, uLen, lo) => {
      const cd = new Uint8Array(46 + nameBytes.length);
      const cv = new DataView(cd.buffer);
      cv.setUint32(0, 0x02014b50, true);
      cv.setUint16(4, 20, true);
      cv.setUint16(6, 20, true);
      cv.setUint16(8, 0x0800, true);
      cv.setUint16(10, method, true);
      cv.setUint32(16, crc, true);
      cv.setUint32(20, cLen, true);
      cv.setUint32(24, uLen, true);
      cv.setUint16(28, nameBytes.length, true);
      cv.setUint32(42, lo, true);
      cd.set(nameBytes, 46);
      return cd;
    };
    const cd1 = makeCd(e1Name, 0, crc32(e1Data), e1Data.length, e1Data.length, 0);
    const cd2 = makeCd(e2Name, 8, crc32(mBytes), e2Comp.length, mBytes.length, overlapOffset);
    const dataEnd = e1LfLen + e1Data.length;
    const cdSize = cd1.length + cd2.length;
    const eocd = new Uint8Array(22);
    const ev = new DataView(eocd.buffer);
    ev.setUint32(0, 0x06054b50, true);
    ev.setUint16(8, 2, true);
    ev.setUint16(10, 2, true);
    ev.setUint32(12, cdSize, true);
    ev.setUint32(16, dataEnd, true);

    const out = new Uint8Array(dataEnd + cdSize + 22);
    let p = 0;
    for (const part of [lf1, e1Data, cd1, cd2, eocd]) { out.set(part, p); p += part.length; }
    return out;
  })();
  const r2 = await inspectZip(overlapZip);
  assert.equal(r2.error, "Overlapping ZIP entry byte ranges");
});

test("inspectZip rejects oversized deflated manifest.json (>64 KB) cleanly without unhandled rejection", async () => {
  const bigManifest = JSON.stringify({
    collector_version: "1.1",
    collected_at_utc: new Date().toISOString(),
    player_name: "OrangeW",
    player_sid: VALID_SID,
    counts: { profiles_saved: 1, save_backups_saved: 0, vbr_online_saved: 0 },
    pad: "x".repeat(70 * 1024)
  });
  const zip = buildZip([
    { name: "manifest.json", data: bigManifest, cdUncompSize: 128, lfUncompSize: 128 },
    { name: "data/profiles.json", data: "{}" }
  ]);
  const res = await inspectZip(zip);
  assert.match(res.error, /exceeds decompressed limit|exceeds uncompressed/);
});

test("inspectZip accepts collector_version 1.0, 1.1, and 1.2 (incl. snaps/spatial events) and rejects unsupported versions", async () => {
  for (const ver of ["1.0", "1.1", "1.2"]) {
    const res = await inspectZip(makeValidZip({ collector_version: ver }));
    assert.equal(res.error, undefined);
    assert.equal(res.collectorVersion, ver);
  }
  const spatialZip = makeValidZip(
    { collector_version: "1.2", counts: { profiles_saved: 1, save_backups_saved: 0, vbr_online_saved: 1 } },
    [
      { name: "data/profiles.json", data: JSON.stringify({ profiles: [] }) },
      { name: "replays/vbr_replays.json", data: JSON.stringify([{ file: "m.vbr", meta: { online: true, half_w: 7, half_l: 12.8 }, events: [{ t: 1, k: "gust", d: { p: [1, 0.06, -2], h: 1 } }], snaps: [[1, "c", 0, 2, 0, 1, 5, -3, 0, [[0, 1, 0, 4, 1, 63]]]] }]) }
    ]
  );
  const spRes = await inspectZip(spatialZip);
  assert.equal(spRes.error, undefined);
  assert.equal(spRes.collectorVersion, "1.2");
  const bad = await inspectZip(makeValidZip({ collector_version: "1.3" }));
  assert.match(bad.error, /Unsupported collector_version: 1\.3/);
});

test("inspectZip rejects manifest.counts mismatch and out-of-range collected_at_utc", async () => {
  const missingProfZip = makeValidZip(
    { counts: { profiles_saved: 1, save_backups_saved: 0, vbr_online_saved: 1 } },
    [{ name: "replays/vbr_replays.json", data: "[]" }]
  );
  const r1 = await inspectZip(missingProfZip);
  assert.match(r1.error, /profiles missing from ZIP/);

  const missingRepZip = makeValidZip(
    { counts: { profiles_saved: 1, save_backups_saved: 0, vbr_online_saved: 1 } },
    [{ name: "data/profiles.json", data: "{}" }]
  );
  const r2 = await inspectZip(missingRepZip);
  assert.match(r2.error, /replays missing from ZIP/);

  const oldDateZip = makeValidZip({ collected_at_utc: "2019-12-31T23:59:59Z" });
  const r3 = await inspectZip(oldDateZip, Date.UTC(2026, 0, 1));
  assert.equal(r3.error, "Invalid manifest.collected_at_utc");

  const futureDateZip = makeValidZip({ collected_at_utc: "2026-01-03T00:00:01Z" });
  const r4 = await inspectZip(futureDateZip, Date.UTC(2026, 0, 1));
  assert.equal(r4.error, "Invalid manifest.collected_at_utc");
});

test("POST /upload enforces global pending-inbox cap (503) and per-SID hourly cap (429)", async () => {
  const fullObjects = Array.from({ length: 250 }, (_, i) => ({
    key: `submissions/item_${i}.zip`,
    body: new Uint8Array(10)
  }));
  const fullEnv = makeEnv({ UPLOADS: createMockR2(fullObjects) });
  const r503 = await worker.fetch(makeUploadReq(makeValidZip()), fullEnv, {});
  assert.equal(r503.status, 503);

  const env = makeEnv();
  for (let i = 0; i < 4; i++) {
    const z = makeValidZip({}, [{ name: "data/profiles.json", data: JSON.stringify({ n: i }) }]);
    const ok = await worker.fetch(makeUploadReq(z), env, {});
    assert.equal(ok.status, 201);
  }
  const z5 = makeValidZip({}, [{ name: "data/profiles.json", data: JSON.stringify({ n: 5 }) }]);
  const r429 = await worker.fetch(makeUploadReq(z5), env, {});
  assert.equal(r429.status, 429);
});

test("triggerRebuild enforces 2-minute cooldown and uses ETag onlyIf CAS", async () => {
  const now = 1_700_000_000_000;
  let dispatchCalls = 0;
  const mockFetch = async () => {
    dispatchCalls++;
    return new Response(null, { status: 204 });
  };
  const putOptsSeen = [];
  const baseR2 = createMockR2();
  const uploads = {
    get: baseR2.get.bind(baseR2),
    async put(key, val, opts) {
      putOptsSeen.push({ key, onlyIf: opts.onlyIf });
      return baseR2.put(key, val, opts);
    }
  };
  const env = {
    UPLOADS: uploads,
    GITHUB_DISPATCH_TOKEN: "tok",
    GITHUB_REPO: "OrangeW-2/jvb-stats",
    GITHUB_WORKFLOW: "rebuild.yml"
  };

  const first = await triggerRebuild(env, mockFetch, now);
  assert.deepEqual(first, { triggered: true });
  assert.equal(dispatchCalls, 1);
  assert.deepEqual(putOptsSeen[0].onlyIf, { etagDoesNotMatch: "*" });

  const cooled = await triggerRebuild(env, mockFetch, now + 60_000);
  assert.deepEqual(cooled, { triggered: false, reason: "cooldown" });
  assert.equal(dispatchCalls, 1);

  const afterCooldown = await triggerRebuild(env, mockFetch, now + 125_000);
  assert.deepEqual(afterCooldown, { triggered: true });
  assert.equal(dispatchCalls, 2);
  assert.ok(putOptsSeen[1].onlyIf.etagMatches);
});

test("Unexpected R2 exception returns JSON 500 with CORS headers", async () => {
  const brokenEnv = makeEnv({
    UPLOADS: {
      async head() { throw new Error("Simulated R2 outage"); }
    }
  });
  const res = await worker.fetch(makeUploadReq(makeValidZip()), brokenEnv, {});
  assert.equal(res.status, 500);
  assert.equal(res.headers.get("Access-Control-Allow-Origin"), ALLOWED_ORIGIN);
  assert.equal(res.headers.get("X-Content-Type-Options"), "nosniff");
  assert.equal(res.headers.get("Cache-Control"), "no-store");
  const body = await res.json();
  assert.equal(body.ok, false);
  assert.equal(body.error, "Internal server error");
});

test("runScheduledCheck skips empty inbox and triggers rebuild for pending uploads", async () => {
  const now = 1_700_000_000_000;
  let dispatchCalls = 0;
  const mockFetch = async () => {
    dispatchCalls++;
    return new Response(null, { status: 204 });
  };

  const emptyEnv = {
    UPLOADS: createMockR2([{ key: "meta/dispatch_state.json", body: JSON.stringify({ timestamps: [] }) }]),
    GITHUB_DISPATCH_TOKEN: "tok",
    GITHUB_REPO: "OrangeW-2/jvb-stats",
    GITHUB_WORKFLOW: "rebuild.yml"
  };
  const emptyRes = await runScheduledCheck(emptyEnv, mockFetch, now);
  assert.deepEqual(emptyRes, { checked: true, pending: false, triggered: false, reason: "empty_inbox" });
  assert.equal(dispatchCalls, 0);

  const pendingR2 = createMockR2([{ key: "submissions/stranded.zip", body: new Uint8Array([1, 2, 3]) }]);
  const pendingEnv = {
    UPLOADS: pendingR2,
    GITHUB_DISPATCH_TOKEN: "tok",
    GITHUB_REPO: "OrangeW-2/jvb-stats",
    GITHUB_WORKFLOW: "rebuild.yml"
  };
  const triggeredRes = await runScheduledCheck(pendingEnv, mockFetch, now);
  assert.deepEqual(triggeredRes, { checked: true, pending: true, triggered: true, reason: "ok" });
  assert.equal(dispatchCalls, 1);
  assert.ok(pendingR2.store.has("meta/dispatch_state.json"));

  const cooledRes = await runScheduledCheck(pendingEnv, mockFetch, now + 60_000);
  assert.deepEqual(cooledRes, { checked: true, pending: true, triggered: false, reason: "cooldown" });
  assert.equal(dispatchCalls, 1);
});

test("worker.scheduled passes promise to ctx.waitUntil and catches list errors", async () => {
  let waited = null;
  const ctx = {
    waitUntil(p) { waited = p; }
  };
  const brokenEnv = {
    UPLOADS: {
      async list() { throw new Error("Simulated R2 list outage"); }
    }
  };
  await worker.scheduled({}, brokenEnv, ctx);
  assert.ok(waited && typeof waited.then === "function");
  await assert.doesNotReject(waited);
});

test("inspectZip allows valid portraits/*.webp|png entries and rejects oversized or invalid portrait paths", async () => {
  const webpStub = new Uint8Array(64);
  const okZip = makeValidZip({}, [
    { name: "data/profiles.json", data: JSON.stringify({ profiles: [] }) },
    { name: "portraits/head.webp", data: webpStub },
    { name: "portraits/upper.webp", data: webpStub },
    { name: "portraits/full.png", data: webpStub }
  ]);
  const res = await inspectZip(okZip);
  assert.equal(res.error, undefined);
  assert.equal(res.portraitCount, 3);

  const badExtZip = makeValidZip({}, [
    { name: "data/profiles.json", data: JSON.stringify({ profiles: [] }) },
    { name: "portraits/head.jpg", data: webpStub }
  ]);
  const badExtRes = await inspectZip(badExtZip);
  assert.match(badExtRes.error || "", /Disallowed ZIP entry path/);

  const bigZip = makeValidZip({}, [
    { name: "data/profiles.json", data: JSON.stringify({ profiles: [] }) },
    { name: "portraits/head.png", data: new Uint8Array(262145) }
  ]);
  const bigRes = await inspectZip(bigZip);
  assert.match(bigRes.error || "", /Disallowed ZIP entry path/);
});

test("GET and HEAD /avatar/:id/:crop.:ext serve immutable portraits from R2 and reject bad routes", async () => {
  const bytes = new Uint8Array([0x52, 0x49, 0x46, 0x46, 0x20, 0, 0, 0, 0x57, 0x45, 0x42, 0x50]);
  const r2 = createMockR2([{ key: "avatars/a1b2c3d4e5f6/h.webp", body: bytes, etag: '"e1"' }]);
  const env = makeEnv({ UPLOADS: r2 });

  const getRes = await worker.fetch(new Request("https://jvb-upload.jvb-stats.workers.dev/avatar/a1b2c3d4e5f6/h.webp"), env, {});
  assert.equal(getRes.status, 200);
  assert.equal(getRes.headers.get("Content-Type"), "image/webp");
  assert.match(getRes.headers.get("Cache-Control") || "", /immutable/);
  assert.equal(getRes.headers.get("X-Content-Type-Options"), "nosniff");
  assert.deepEqual(new Uint8Array(await getRes.arrayBuffer()), bytes);

  const headRes = await worker.fetch(new Request("https://jvb-upload.jvb-stats.workers.dev/avatar/a1b2c3d4e5f6/h.webp", { method: "HEAD" }), env, {});
  assert.equal(headRes.status, 200);
  assert.equal(headRes.headers.get("Content-Type"), "image/webp");

  const missRes = await worker.fetch(new Request("https://jvb-upload.jvb-stats.workers.dev/avatar/ffffffffffff/u.webp"), env, {});
  assert.equal(missRes.status, 404);

  const badMethod = await worker.fetch(new Request("https://jvb-upload.jvb-stats.workers.dev/avatar/a1b2c3d4e5f6/h.webp", { method: "POST" }), env, {});
  assert.equal(badMethod.status, 405);
});
