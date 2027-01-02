import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import zlib from "node:zlib";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const vbrInflateSrc = fs.readFileSync(path.resolve(__dirname, "../web/app_vbr_inflate.js"), "utf8");
const vbrFramesSrc = fs.readFileSync(path.resolve(__dirname, "../web/app_vbr_frames.js"), "utf8");
const vbrParserSrc = fs.readFileSync(path.resolve(__dirname, "../web/app_vbr_parser.js"), "utf8");
const uploadPortraitsSrc = fs.readFileSync(path.resolve(__dirname, "../web/app_upload_portraits.js"), "utf8");
const uploadSrc = fs.readFileSync(path.resolve(__dirname, "../web/app_upload.js"), "utf8");

function loadUploadApi() {
  delete globalThis.__jvbVbrInflate;
  delete globalThis.__jvbVbrFrames;
  delete globalThis.__jvbVbrParser;
  delete globalThis.__jvbUploadPortraits;
  delete globalThis.__jvbUploadApi;
  const loader = new Function("document", `"use strict";\n${vbrInflateSrc}\n${vbrFramesSrc}\n${vbrParserSrc}\n${uploadPortraitsSrc}\n${uploadSrc}`);
  loader(undefined);
  assert.ok(globalThis.__jvbUploadApi, "Expected __jvbUploadApi to be populated when document is undefined");
  return globalThis.__jvbUploadApi;
}

const api = loadUploadApi();

function encodeGodotStr(s) {
  const b = Buffer.from(s, "utf8");
  const padded = (b.length + 3) & ~3;
  const out = Buffer.alloc(4 + padded);
  out.writeInt32LE(b.length, 0);
  b.copy(out, 4);
  return out;
}

function encodeVariantStr(s) {
  const hdr = Buffer.alloc(4);
  hdr.writeUInt32LE(4, 0);
  return Buffer.concat([hdr, encodeGodotStr(s)]);
}

function encodeVariantDict(entries) {
  const hdr = Buffer.alloc(8);
  hdr.writeUInt32LE(27, 0);
  hdr.writeUInt32LE(entries.length, 4);
  const parts = [hdr];
  for (const [k, v] of entries) {
    parts.push(encodeVariantStr(k));
    parts.push(v);
  }
  return Buffer.concat(parts);
}

test("scrubProfileRoot allowlist strips chat/cfg/lobby_id/server_ip and preserves match_token", () => {
  const raw = {
    version: 3,
    active: 0,
    extra_top: "drop_me",
    profiles: [
      {
        name: "OrangeW",
        uid: "76561198000000001",
        level: 42,
        xp: 1200,
        stats: { wins: 10 },
        settings: { vol: 0.5 },
        match_history: [
          {
            online: true,
            ts: 1700000000,
            mode: "4v4",
            stage: "gym",
            kind: "ranked",
            match_token: "tok_abc_123",
            rseed: 987654,
            my_name: "OrangeW",
            home_sets: 2,
            away_sets: 1,
            my_sets: 2,
            their_sets: 1,
            set_scores: [[21, 18], [19, 21], [15, 11]],
            chat: [{ msg: "secret chat" }],
            lobby_id: "109775241234567890",
            server_ip: "203.0.113.42:7777",
            unknown_future_field: "should_not_pass",
            rk: { to: "Pro 1", d: 22, secret_rk: "drop" },
            players: [
              {
                sid: "76561198000000001",
                name: "OrangeW",
                ready_name: "OrangeW",
                side: 1,
                left: false,
                rk: 12,
                pts: 14,
                spk: 10,
                blk: 2,
                rcv: 8,
                set: 3,
                ast: 1,
                ace: 2,
                dig: 5,
                cfg: { hat: "crown" },
                dev: { os: "win" },
                ip_addr: "198.51.100.1"
              }
            ]
          }
        ],
        favorite_matches: []
      }
    ],
    recently_deleted: []
  };

  const { cleaned, matchCount } = api.scrubProfileRoot(raw);
  assert.equal(matchCount, 1);
  assert.equal(cleaned.extra_top, undefined);
  const pr = cleaned.profiles[0];
  assert.equal(pr.settings, undefined);
  const m = pr.match_history[0];
  assert.equal(m.match_token, "tok_abc_123");
  assert.equal(m.rseed, 987654);
  assert.equal(m.chat, undefined);
  assert.equal(m.lobby_id, undefined);
  assert.equal(m.server_ip, undefined);
  assert.equal(m.unknown_future_field, undefined);
  assert.equal(m.rk.to, "Pro 1");
  assert.equal(m.rk.d, 22);
  assert.equal(m.rk.secret_rk, undefined);
  const pl = m.players[0];
  assert.equal(pl.pts, 14);
  assert.equal(pl.dig, 5);
  assert.equal(pl.cfg, undefined);
  assert.equal(pl.ip_addr, undefined);
});

test("JSON and binary GodotVarReader dicts containing __proto__ do not pollute Object.prototype", () => {
  const maliciousJson = JSON.parse(
    '{"__proto__":{"polluted":true},"constructor":{"polluted":true},"profiles":[{"name":"Test","match_history":[{"online":true,"match_token":"t1","__proto__":{"polluted":true},"players":[{"name":"P","side":1,"__proto__":{"polluted":true}}]}]}]}'
  );
  const { cleaned } = api.scrubProfileRoot(maliciousJson);
  assert.equal(({}).polluted, undefined);
  assert.equal(Object.getPrototypeOf(cleaned), null);
  assert.equal(Object.prototype.hasOwnProperty.call(cleaned, "__proto__"), false);
  assert.equal(Object.prototype.hasOwnProperty.call(cleaned.profiles[0].match_history[0], "__proto__"), false);

  const innerDict = encodeVariantDict([["polluted", encodeVariantStr("yes")]]);
  const outerDict = encodeVariantDict([
    ["__proto__", innerDict],
    ["constructor", encodeVariantStr("bad")],
    ["prototype", encodeVariantStr("bad")],
    ["safe_key", encodeVariantStr("ok")]
  ]);
  const lenPrefix = Buffer.alloc(4);
  lenPrefix.writeUInt32LE(outerDict.length, 0);
  const varBuf = Buffer.concat([lenPrefix, outerDict]);
  const reader = new api.GodotVarReader(new Uint8Array(varBuf), 0, varBuf.length);
  const parsed = reader.readVar();

  assert.equal(({}).polluted, undefined);
  assert.equal(Object.getPrototypeOf(parsed), null);
  assert.equal(parsed.safe_key, "ok");
  assert.equal(Object.prototype.hasOwnProperty.call(parsed, "__proto__"), false);
  assert.equal(Object.prototype.hasOwnProperty.call(parsed, "constructor"), false);
  assert.equal(Object.prototype.hasOwnProperty.call(parsed, "prototype"), false);
});

test("buildZipBytes + validateRawZipBytes round-trips valid bundle and rejects bad entries or missing manifest", async () => {
  const validZip = await api.buildZipBytes([
    { name: "manifest.json", data: JSON.stringify({ collector_version: "1.1", player_sid: "76561198000000001" }) },
    { name: "data/profiles.json", data: JSON.stringify({ profiles: [] }) },
    { name: "replays/vbr_replays.json", data: "[]" }
  ]);
  const validRes = api.validateRawZipBytes(validZip);
  assert.equal(validRes.ok, true);
  assert.equal(validRes.entries, 3);

  const noManifestZip = await api.buildZipBytes([
    { name: "data/profiles.json", data: JSON.stringify({ profiles: [] }) }
  ]);
  const noManRes = api.validateRawZipBytes(noManifestZip);
  assert.equal(noManRes.ok, false);
  assert.match(noManRes.error, /manifest\.json/i);

  const badEntryZip = await api.buildZipBytes([
    { name: "manifest.json", data: "{}" },
    { name: "data/profiles.json", data: "{}" },
    { name: "data/settings.cfg", data: "secret=1" }
  ]);
  const badEntryRes = api.validateRawZipBytes(badEntryZip);
  assert.equal(badEntryRes.ok, false);
  assert.match(badEntryRes.error, /disallowed/i);

  const traversalZip = await api.buildZipBytes([
    { name: "manifest.json", data: "{}" },
    { name: "../evil.txt", data: "nope" }
  ]);
  const travRes = api.validateRawZipBytes(traversalZip);
  assert.equal(travRes.ok, false);

  const badMagicRes = api.validateRawZipBytes(new Uint8Array(64));
  assert.equal(badMagicRes.ok, false);
});

function encodeVariantF32(v) {
  const b = Buffer.alloc(8);
  b.writeUInt32LE(3, 0);
  b.writeFloatLE(v, 4);
  return b;
}

function encodeVariantI32(v) {
  const b = Buffer.alloc(8);
  b.writeUInt32LE(2, 0);
  b.writeInt32LE(v, 4);
  return b;
}

function encodeVariantBool(v) {
  const b = Buffer.alloc(8);
  b.writeUInt32LE(1, 0);
  b.writeUInt32LE(v ? 1 : 0, 4);
  return b;
}

function encodeVariantVec3(x, y, z) {
  const b = Buffer.alloc(16);
  b.writeUInt32LE(9, 0);
  b.writeFloatLE(x, 4);
  b.writeFloatLE(y, 8);
  b.writeFloatLE(z, 12);
  return b;
}

function encodeVariantArray(items) {
  const hdr = Buffer.alloc(8);
  hdr.writeUInt32LE(28, 0);
  hdr.writeUInt32LE(items.length, 4);
  return Buffer.concat([hdr, ...items]);
}

function wrapVarBlock(payload) {
  const len = Buffer.alloc(4);
  len.writeUInt32LE(payload.length, 0);
  return Buffer.concat([len, payload]);
}

function makeGcpfVbr(rawPayload, bsize = 4096, level = zlib.constants.Z_DEFAULT_COMPRESSION, trailingRaw = null) {
  const blocks = [];
  for (let off = 0; off < rawPayload.length; off += bsize) {
    blocks.push(zlib.gzipSync(rawPayload.subarray(off, Math.min(rawPayload.length, off + bsize)), { level }));
  }
  if (trailingRaw) blocks.push(trailingRaw);
  const hdr = Buffer.alloc(16);
  hdr.write("GCPF", 0, "ascii");
  hdr.writeUInt32LE(3, 4);
  hdr.writeUInt32LE(bsize, 8);
  hdr.writeUInt32LE((blocks.length - 1) * bsize + 1, 12);
  const tbl = Buffer.alloc(4 * blocks.length);
  for (let i = 0; i < blocks.length; i++) tbl.writeUInt32LE(blocks[i].length, i * 4);
  return Buffer.concat([hdr, tbl, ...blocks]);
}

function makeMockFile(name, buf, lastModified = 1700000000000) {
  return {
    name,
    size: buf.length,
    lastModified,
    slice(a = 0, b = buf.length) {
      const sub = buf.subarray(a, b);
      return {
        async arrayBuffer() {
          return sub.buffer.slice(sub.byteOffset, sub.byteOffset + sub.byteLength);
        }
      };
    }
  };
}

test("inflateGzipBlock handles stored/dynamic/header-flags and rejects corruption or bombs", () => {
  const payload = Buffer.from("Just Volleyball replay payload repeated! ".repeat(120), "utf8");
  for (const level of [0, 1, 6, 9]) {
    const gz = zlib.gzipSync(payload, { level });
    const dst = new Uint8Array(payload.length + 64);
    const dst32 = new Uint32Array(dst.buffer);
    const dstDv = new DataView(dst.buffer);
    const endPos = api.inflateGzipBlock(gz, 0, gz.length, dst, dst32, dstDv, 0, dst.length);
    assert.equal(endPos, payload.length);
    assert.equal(Buffer.from(dst.subarray(0, endPos)).equals(payload), true);
  }

  // Gzip header with FEXTRA (4) + FNAME (8) + FCOMMENT (16) + FHCRC (2)
  const baseGz = zlib.gzipSync(payload, { level: 6 });
  const extra = Buffer.from([0x04, 0x00, 0xaa, 0xbb, 0xcc, 0xdd]);
  const fname = Buffer.from("test_replay.vbr\0", "ascii");
  const fcomment = Buffer.from("header comment\0", "ascii");
  const hdrPrefix = Buffer.concat([Buffer.from([0x1f, 0x8b, 0x08, 0x1e, 0, 0, 0, 0, 0, 255]), extra, fname, fcomment]);
  const fhcrc = Buffer.alloc(2);
  fhcrc.writeUInt16LE(api.crc32(hdrPrefix) & 0xffff, 0);
  const flaggedGz = Buffer.concat([hdrPrefix, fhcrc, baseGz.subarray(10)]);
  const dst = new Uint8Array(payload.length + 64);
  const n = api.inflateGzipBlock(flaggedGz, 0, flaggedGz.length, dst, new Uint32Array(dst.buffer), null, 0, dst.length);
  assert.equal(Buffer.from(dst.subarray(0, n)).equals(payload), true);

  assert.throws(() => api.inflateGzipBlock(Buffer.alloc(20), 0, 20, dst, null, null, 0, dst.length), /Bad gzip header/);

  const badCrc = Buffer.from(baseGz);
  badCrc[badCrc.length - 8] ^= 0xff;
  assert.throws(() => api.inflateGzipBlock(badCrc, 0, badCrc.length, dst, null, null, 0, dst.length), /CRC32 mismatch/);

  const badIsize = Buffer.from(baseGz);
  badIsize[badIsize.length - 4] ^= 0x01;
  assert.throws(() => api.inflateGzipBlock(badIsize, 0, badIsize.length, dst, null, null, 0, dst.length), /ISIZE mismatch|Oversized/);

  const trailingJunk = Buffer.concat([baseGz.subarray(0, baseGz.length - 8), Buffer.from([0x00]), baseGz.subarray(baseGz.length - 8)]);
  assert.throws(() => api.inflateGzipBlock(trailingJunk, 0, trailingJunk.length, dst, null, null, 0, dst.length), /Trailing garbage|Oversized|Invalid/);

  // > 32 MB bomb check via forged ISIZE
  const bombHdr = Buffer.from(baseGz);
  bombHdr.writeUInt32LE(33 * 1024 * 1024, bombHdr.length - 4);
  assert.throws(() => api.inflateGzipBlock(bombHdr, 0, bombHdr.length, dst, null, null, 0, 32 * 1024 * 1024), /Oversized/);
});

test("parseVbrFile scrubs slots/events identically across fast path, fallback key orders, offline skip, and trailing garbage", async () => {
  const meta = encodeVariantDict([
    ["online", encodeVariantBool(true)],
    ["mode", encodeVariantStr("4v4")],
    ["rseed", encodeVariantI32(123456)]
  ]);
  const slots = encodeVariantArray([
    encodeVariantDict([
      ["name", encodeVariantStr("OrangeW")],
      ["cfg", encodeVariantDict([["hat", encodeVariantStr("crown")]])],
      ["__proto__", encodeVariantDict([["polluted", encodeVariantBool(true)]])]
    ])
  ]);
  const evList = encodeVariantArray([
    // Standard t, k, d order
    encodeVariantDict([["t", encodeVariantF32(1.25)], ["k", encodeVariantStr("puff")], ["d", encodeVariantDict([["p", encodeVariantVec3(1, 2, 3)]])]]),
    encodeVariantDict([["t", encodeVariantF32(2.5)], ["k", encodeVariantStr("sfx")], ["d", encodeVariantDict([["n", encodeVariantStr("footstep")]])]]),
    encodeVariantDict([["t", encodeVariantF32(3.125)], ["k", encodeVariantStr("sfx")], ["d", encodeVariantDict([["n", encodeVariantStr("spike")], ["db", encodeVariantF32(-2.5)], ["p", encodeVariantVec3(0, 1, 0)]])]]),
    encodeVariantDict([["t", encodeVariantF32(3.5)], ["k", encodeVariantStr("sfx")], ["d", encodeVariantDict([["n", encodeVariantStr("block_break")]])]]),
    encodeVariantDict([["t", encodeVariantF32(4.0)], ["k", encodeVariantStr("seat")], ["d", encodeVariantDict([["slot", encodeVariantI32(0)], ["cfg", encodeVariantStr("drop")], ["__proto__", encodeVariantStr("drop")]])]]),
    encodeVariantDict([["t", encodeVariantF32(4.5)], ["k", encodeVariantStr("combo")], ["d", encodeVariantDict([["s", encodeVariantI32(1)], ["n", encodeVariantI32(2)], ["f", encodeVariantBool(true)], ["extra", encodeVariantI32(9)]])]]),
    encodeVariantDict([["t", encodeVariantF32(5.0)], ["k", encodeVariantStr("burst")], ["d", encodeVariantDict([["s", encodeVariantI32(2)], ["p", encodeVariantVec3(1.5, 2.25, 3.75)], ["d", encodeVariantVec3(1, 14.5, -2.5)], ["w", encodeVariantF32(0.5)]])]]),
    encodeVariantDict([["t", encodeVariantF32(5.5)], ["k", encodeVariantStr("bigspike")], ["d", encodeVariantDict([["p", encodeVariantVec3(1, 2, 3)], ["d", encodeVariantVec3(4, 5, 6)], ["t", encodeVariantI32(3)], ["c", encodeVariantArray([encodeVariantF32(1), encodeVariantF32(1), encodeVariantF32(1), encodeVariantF32(1)])]])]]),
    encodeVariantDict([["t", encodeVariantF32(5.625)], ["k", encodeVariantStr("fx_impact")], ["d", encodeVariantDict([["p", encodeVariantVec3(0.5, 4, -1)], ["a", encodeVariantVec3(2, -3, 12)], ["s", encodeVariantF32(1.9)], ["hv", encodeVariantBool(true)]])]]),
    encodeVariantDict([["t", encodeVariantF32(5.75)], ["k", encodeVariantStr("combo_burst")], ["d", encodeVariantDict([["p", encodeVariantArray([encodeVariantF32(1), encodeVariantF32(2), encodeVariantF32(3), encodeVariantF32(4)])], ["d", encodeVariantVec3(7, 8, 9)], ["t", encodeVariantI32(2)]])]]),
    encodeVariantDict([["t", encodeVariantF32(5.8125)], ["k", encodeVariantStr("gust")], ["d", encodeVariantDict([["p", encodeVariantVec3(5.125, 0.0625, -2.25)], ["h", encodeVariantF32(1.5)], ["x", encodeVariantI32(9)]])]]),
    encodeVariantDict([["t", encodeVariantF32(5.84375)], ["k", encodeVariantStr("fsquash")], ["d", encodeVariantDict([["s", encodeVariantF32(22.25)], ["p", encodeVariantVec3(1, 2, 3)]])]]),
    encodeVariantDict([["t", encodeVariantF32(5.859375)], ["k", encodeVariantStr("crack")], ["d", encodeVariantDict([["p", encodeVariantVec3(-5.5, 4.25, 0.125)], ["c", encodeVariantI32(1)]])]]),
    encodeVariantDict([["t", encodeVariantF32(5.875)], ["k", encodeVariantStr("shock")], ["d", encodeVariantDict([["a", encodeVariantF32(0.85)]])]]),
    encodeVariantDict([["t", encodeVariantF32(6.0)], ["k", encodeVariantStr("float")], ["d", encodeVariantDict([["t", encodeVariantStr("block broken!")], ["s", encodeVariantI32(1)]])]]),
    encodeVariantDict([["t", encodeVariantF32(6.25)], ["k", encodeVariantStr("float")], ["d", encodeVariantDict([["t", encodeVariantStr("other float")]])]]),
    // Non-standard key order (d, k, t) + extra key on point
    encodeVariantDict([["d", encodeVariantDict([["side", encodeVariantI32(1)], ["extra", encodeVariantStr("keep")]])], ["k", encodeVariantStr("point")], ["t", encodeVariantF32(7.0)], ["xtra", encodeVariantI32(77)]])
  ]);
  const vbrHdr = Buffer.alloc(8);
  vbrHdr.write("VBRP", 0, "ascii");
  vbrHdr.writeUInt32LE(2, 4);
  const rawPayload = Buffer.concat([vbrHdr, wrapVarBlock(meta), wrapVarBlock(slots), wrapVarBlock(evList)]);
  // Append corrupt trailing block after targetLen so early break is also tested
  const fileBuf = makeGcpfVbr(rawPayload, 512, 6, Buffer.from([0xde, 0xad, 0xbe, 0xef]));

  const parsed = await api.parseVbrFile(makeMockFile("sample.vbr", fileBuf, 1700000000000));
  assert.equal(({}).polluted, undefined);
  assert.equal(parsed.file, "sample.vbr");
  assert.equal(parsed.format_version, 2);
  assert.equal(parsed.meta.mode, "4v4");
  assert.equal(parsed.slots.length, 1);
  assert.equal(parsed.slots[0].name, "OrangeW");
  assert.equal(parsed.slots[0].cfg, undefined);
  assert.equal(Object.prototype.hasOwnProperty.call(parsed.slots[0], "__proto__"), false);

  assert.equal(parsed.events.length, 14);
  assert.deepEqual(parsed.events.map(e => e.k), ["sfx", "sfx", "seat", "combo", "burst", "bigspike", "fx_impact", "combo_burst", "gust", "fsquash", "crack", "shock", "float", "point"]);
  assert.deepEqual(parsed.events[0], { t: 3.125, k: "sfx", d: { n: "spike", db: -2.5 } });
  assert.deepEqual(parsed.events[1], { t: 3.5, k: "sfx", d: { n: "block_break" } });
  assert.equal(parsed.events[2].d.slot, 0);
  assert.equal(parsed.events[2].d.cfg, undefined);
  assert.deepEqual(parsed.events[3], { t: 4.5, k: "combo", d: { s: 1, n: 2, f: true } });
  assert.deepEqual(parsed.events[4], { t: 5, k: "burst", d: { s: 2, p: [1.5, 2.25, 3.75], d: [1, 14.5, -2.5], vy: 14.5, vz: -2.5 } });
  assert.deepEqual(parsed.events[5], { t: 5.5, k: "bigspike", d: { p: [1, 2, 3], d: [4, 5, 6], t: 3 } });
  assert.deepEqual(parsed.events[6], { t: 5.625, k: "fx_impact", d: { p: [0.5, 4, -1], a: [2, -3, 12], hv: true } });
  assert.deepEqual(parsed.events[7], { t: 5.75, k: "combo_burst", d: { d: [7, 8, 9], t: 2 } });
  assert.deepEqual(parsed.events[8], { t: 5.8125, k: "gust", d: { p: [5.125, 0.0625, -2.25], h: 1.5 } });
  assert.deepEqual(parsed.events[9], { t: 5.8438, k: "fsquash", d: { s: 22.25 } });
  assert.deepEqual(parsed.events[10], { t: 5.8594, k: "crack", d: { p: [-5.5, 4.25, 0.125] } });
  assert.deepEqual(parsed.events[11], { t: 5.875, k: "shock" });
  assert.deepEqual(parsed.events[12], { t: 6, k: "float", d: { t: "block broken!", s: 1 } });
  assert.equal(parsed.events[13].xtra, 77);
  assert.equal(parsed.events[13].d.extra, "keep");

  // Fallback key-order path (d, k, t) matches fast path for coord/spatial events
  const fbEvs = encodeVariantArray([
    encodeVariantDict([["d", encodeVariantDict([["s", encodeVariantI32(2)], ["p", encodeVariantVec3(1.5, 2.25, 3.75)], ["d", encodeVariantVec3(1, 14.5, -2.5)], ["w", encodeVariantF32(0.5)]])], ["k", encodeVariantStr("burst")], ["t", encodeVariantF32(5.0)]]),
    encodeVariantDict([["d", encodeVariantDict([["p", encodeVariantVec3(0.5, 4, -1)], ["a", encodeVariantVec3(2, -3, 12)], ["hv", encodeVariantBool(true)]])], ["k", encodeVariantStr("fx_impact")], ["t", encodeVariantF32(5.625)]]),
    encodeVariantDict([["d", encodeVariantDict([["p", encodeVariantVec3(5.125, 0.0625, -2.25)], ["h", encodeVariantF32(1.5)]])], ["k", encodeVariantStr("gust")], ["t", encodeVariantF32(5.8125)]]),
    encodeVariantDict([["d", encodeVariantDict([["s", encodeVariantF32(22.25)]])], ["k", encodeVariantStr("fsquash")], ["t", encodeVariantF32(5.84375)]]),
    encodeVariantDict([["d", encodeVariantDict([["p", encodeVariantVec3(-5.5, 4.25, 0.125)]])], ["k", encodeVariantStr("crack")], ["t", encodeVariantF32(5.859375)]])
  ]);
  const fbBuf = makeGcpfVbr(Buffer.concat([vbrHdr, wrapVarBlock(meta), wrapVarBlock(slots), wrapVarBlock(fbEvs)]), 512);
  const fbParsed = await api.parseVbrFile(makeMockFile("fb.vbr", fbBuf));
  assert.deepEqual(fbParsed.events, [parsed.events[4], parsed.events[6], parsed.events[8], parsed.events[9], parsed.events[10]]);

  const asJson = await api.parseVbrFile(makeMockFile("sample.vbr", fileBuf, 1700000000000), { asJson: true });
  assert.equal(asJson, JSON.stringify(parsed));

  // Offline replay returns null
  const offMeta = encodeVariantDict([["online", encodeVariantBool(false)]]);
  const offBuf = makeGcpfVbr(Buffer.concat([vbrHdr, wrapVarBlock(offMeta), wrapVarBlock(slots), wrapVarBlock(encodeVariantArray([]))]), 512);
  assert.equal(await api.parseVbrFile(makeMockFile("offline.vbr", offBuf)), null);
});

test("createVbrInflateCore + createVbrParserCore run in an isolated Function scope for Web Workers", async () => {
  const infFactory = new Function(`"use strict"; return (${api.createVbrInflateCore.toString()})();`);
  const coreFactory = new Function(`"use strict"; return (${api.createVbrParserCore.toString()});`);
  const isolatedInf = infFactory();
  const isolatedCore = coreFactory()(isolatedInf);
  assert.equal(typeof isolatedCore.parseVbrFile, "function");
  assert.equal(typeof isolatedInf.inflateGzipBlock, "function");

  const vbrHdr = Buffer.alloc(8);
  vbrHdr.write("VBRP", 0, "ascii");
  vbrHdr.writeUInt32LE(1, 4);
  const meta = encodeVariantDict([["online", encodeVariantBool(true)]]);
  const slots = encodeVariantArray([]);
  const evs = encodeVariantArray([encodeVariantDict([["t", encodeVariantF32(1)], ["k", encodeVariantStr("shock")], ["d", encodeVariantDict([])]])]);
  const buf = makeGcpfVbr(Buffer.concat([vbrHdr, wrapVarBlock(meta), wrapVarBlock(slots), wrapVarBlock(evs)]));
  const res = JSON.parse(await isolatedCore.parseVbrFile(makeMockFile("iso.vbr", buf), { asJson: true }));
  assert.deepEqual(res.events, [{ t: 1, k: "shock" }]);
});

test("parseVbrBatch preserves deterministic order, skips offline, and isolates errors", async () => {
  const vbrHdr = Buffer.alloc(8);
  vbrHdr.write("VBRP", 0, "ascii");
  vbrHdr.writeUInt32LE(1, 4);
  const mkFile = (name, online) => {
    const meta = encodeVariantDict([["online", encodeVariantBool(online)], ["id", encodeVariantStr(name)]]);
    const buf = makeGcpfVbr(Buffer.concat([vbrHdr, wrapVarBlock(meta), wrapVarBlock(encodeVariantArray([])), wrapVarBlock(encodeVariantArray([]))]));
    return { file: makeMockFile(name, buf, 1700000000000) };
  };
  const items = [
    mkFile("a_online.vbr", true),
    mkFile("b_offline.vbr", false),
    { file: makeMockFile("c_bad.vbr", Buffer.from("BAD_GCPF_PAYLOAD_12345")) },
    mkFile("d_online.vbr", true)
  ];
  const progressMsgs = [];
  const batch = await api.parseVbrBatch(items, msg => progressMsgs.push(msg));
  assert.equal(batch.scanned, 4);
  assert.equal(batch.onlineSaved, 2);
  assert.equal(batch.skippedOffline, 1);
  assert.equal(batch.errorCount, 1);
  assert.equal(batch.onlineJsons.length, 2);
  assert.equal(JSON.parse(batch.onlineJsons[0]).file, "a_online.vbr");
  assert.equal(JSON.parse(batch.onlineJsons[1]).file, "d_online.vbr");
  assert.match(batch.errors[0], /^vbr \(c_bad\.vbr\):/);
  assert.ok(progressMsgs.some(m => m.includes("4/4")));
});

test("parseVbrFile extracts compact v10 snaps with derived flags/stamina and hides off-court players", async () => {
  const vbrHdr = Buffer.alloc(8);
  vbrHdr.write("VBRP", 0, "ascii");
  vbrHdr.writeUInt32LE(10, 4);
  const meta = encodeVariantDict([["online", encodeVariantBool(true)], ["duration", encodeVariantF32(2.0)], ["half_w", encodeVariantF32(7.0)], ["half_l", encodeVariantF32(12.8)]]);
  const slots = encodeVariantArray([
    encodeVariantDict([["name", encodeVariantStr("A1")], ["side", encodeVariantI32(1)]]),
    encodeVariantDict([["name", encodeVariantStr("B1")], ["side", encodeVariantI32(-1)]])
  ]);
  const evs = encodeVariantArray([
    encodeVariantDict([["t", encodeVariantF32(1.0)], ["k", encodeVariantStr("combo")], ["d", encodeVariantDict([["s", encodeVariantI32(0)], ["n", encodeVariantI32(1)], ["f", encodeVariantBool(false)]])]]),
    encodeVariantDict([["t", encodeVariantF32(1.5)], ["k", encodeVariantStr("gust")], ["d", encodeVariantDict([["p", encodeVariantVec3(2, 0.06, -3)], ["h", encodeVariantF32(1)]])]]),
    encodeVariantDict([["t", encodeVariantF32(1.5)], ["k", encodeVariantStr("fsquash")], ["d", encodeVariantDict([["s", encodeVariantF32(12)]])]])
  ]);
  const stride = 10 + 26 * 2;
  const fCount = 3 * stride;
  const frameBuf = Buffer.alloc(4 + fCount * 4);
  frameBuf.writeUInt32LE(fCount, 0);
  const writeF = (fi, off, val) => frameBuf.writeFloatLE(val, 4 + (fi * stride + off) * 4);
  for (let fi = 0; fi < 3; fi++) {
    writeF(fi, 0, fi * 0.5 + 0.5);
    writeF(fi, 2, 1.234); writeF(fi, 3, 3.456); writeF(fi, 4, -5.678);
    writeF(fi, 5, 2.0); writeF(fi, 6, -4.5); writeF(fi, 7, 11.2); writeF(fi, 9, fi === 1 ? 8.254 : 0.0);
    // slot 0: airborne (py=1.2, f11=32 block_hit), aim=(-7.40, 13.20) on fi=1, stamina=42, dive_lock=b5(32), block_hit_ot=b15(32768)
    writeF(fi, 10, 0.5); writeF(fi, 11, 1.2); writeF(fi, 12, 2.5);
    writeF(fi, 10 + 7, fi === 1 ? -7.404 : 1.25); writeF(fi, 10 + 8, fi === 1 ? 13.196 : -2.5);
    writeF(fi, 10 + 11, 32); writeF(fi, 10 + 24, (42 << 6) | 32 | 32768); writeF(fi, 10 + 25, 99.5);
    // slot 1: hidden off-court (py=-100)
    writeF(fi, 36 + 1, -100.0);
  }
  const rawPayload = Buffer.concat([vbrHdr, wrapVarBlock(meta), wrapVarBlock(slots), wrapVarBlock(evs), frameBuf]);
  const blocks = [];
  for (let off = 0; off < rawPayload.length; off += 4096) blocks.push(zlib.gzipSync(rawPayload.subarray(off, Math.min(rawPayload.length, off + 4096))));
  const hdr = Buffer.alloc(16);
  hdr.write("GCPF", 0, "ascii"); hdr.writeUInt32LE(3, 4); hdr.writeUInt32LE(4096, 8); hdr.writeUInt32LE(rawPayload.length, 12);
  const tbl = Buffer.alloc(4 * blocks.length);
  for (let i = 0; i < blocks.length; i++) tbl.writeUInt32LE(blocks[i].length, i * 4);
  const parsed = await api.parseVbrFile(makeMockFile("v10.vbr", Buffer.concat([hdr, tbl, ...blocks])));
  assert.equal(parsed.meta.blk_attr, 1);
  assert.equal(parsed.meta.snap_ver, 5);
  assert.equal(parsed.snaps.length, 2); // gust + fsquash deduped at t=1.5
  assert.deepEqual(parsed.snaps[0], [1, "c", 1.23, 3.46, -5.68, 2, -4.5, 11.2, 8.25, [[0, 0.5, 1.2, 2.5, 31, 42, -7.4, 13.2]]]);
  assert.deepEqual(parsed.snaps[1], [1.5, "f", 1.23, 3.46, -5.68, 2, -4.5, 11.2, 0, [[0, 0.5, 1.2, 2.5, 31, 42]]]);
});

test("split upload bundle copy-path buttons and copyText fallbacks work across browser modes", async () => {
  const stateSrc = fs.readFileSync(path.resolve(__dirname, "../web/app_state.js"), "utf8");
  const routerSrc = fs.readFileSync(path.resolve(__dirname, "../web/app_router.js"), "utf8");
  assert.match(routerSrc, /__jvbUploadHost\s*=\s*\{[\s\S]*?\bcopyText\b/, "app_router.js must expose copyText on __jvbUploadHost");

  const loadCopyText = (win, nav, doc) => {
    const fn = new Function("window", "navigator", "document", "setTimeout", "clearTimeout",
      `"use strict";\n${stateSrc}\nreturn copyText;`);
    return fn(win, nav, doc, () => 1, () => {});
  };

  const makeMockBtn = (label = "Copy path", modalBox = null) => {
    const classes = new Set();
    const listeners = {};
    const btn = {
      textContent: label,
      isConnected: true,
      focused: false,
      focus() { this.focused = true; },
      closest: sel => (modalBox && sel.includes(".modal-box") ? modalBox : null),
      classList: {
        add: c => classes.add(c),
        remove: c => classes.delete(c),
        toggle: (c, v) => (v ? classes.add(c) : classes.delete(c)),
        contains: c => classes.has(c)
      },
      addEventListener: (ev, cb) => { (listeners[ev] ||= []).push(cb); },
      click: () => { for (const cb of listeners.click || []) cb({ target: btn, preventDefault() {} }); }
    };
    return btn;
  };

  const makeEnv = ({ secure = true, clipFn = null, execFn = () => true } = {}) => {
    const appended = [];
    const modalBox = { appendChild: el => { appended.push({ parent: "modal", el }); } };
    const doc = {
      activeElement: null,
      body: { appendChild: el => { appended.push({ parent: "body", el }); } },
      createElement: () => ({
        value: "", style: {}, readOnly: true, contentEditable: "inherit",
        setAttribute(k, v) { if (k === "readonly") this.readOnly = true; this[k] = v; },
        focus() { doc.activeElement = this; },
        select() { this._selected = true; },
        setSelectionRange(a, b) { this._range = [a, b]; },
        remove() { this._removed = true; }
      }),
      createRange: () => ({ selectNodeContents(n) { this.node = n; } }),
      execCommand: cmd => execFn(cmd, appended[appended.length - 1]?.el)
    };
    const sel = { ranges: [], get rangeCount() { return this.ranges.length; }, getRangeAt(i) { return this.ranges[i]; }, removeAllRanges() { this.ranges = []; }, addRange(r) { this.ranges.push(r); } };
    const win = { isSecureContext: secure, getSelection: () => sel, addEventListener: () => {} };
    const nav = clipFn ? { clipboard: { writeText: clipFn } } : {};
    return { win, nav, doc, modalBox, appended };
  };

  // 1) HTTPS async clipboard success
  {
    let wrote = null;
    const { win, nav, doc, modalBox } = makeEnv({ secure: true, clipFn: async t => { wrote = t; } });
    const copyText = loadCopyText(win, nav, doc);
    const btn = makeMockBtn("Copy path", modalBox);
    assert.equal(await copyText("hello", btn), true);
    assert.equal(wrote, "hello");
    assert.equal(btn.textContent, "Copied");
    assert.equal(btn.classList.contains("is-copied"), true);
  }

  // 2) Async clipboard rejection -> execCommand fallback mounted inside modal + restores focus
  {
    let copied = null;
    const { win, nav, doc, modalBox, appended } = makeEnv({
      secure: true,
      clipFn: async () => { throw new Error("NotAllowedError"); },
      execFn: (cmd, el) => { copied = `${cmd}:${el.value}`; return true; }
    });
    const copyText = loadCopyText(win, nav, doc);
    const btn = makeMockBtn("Copy path", modalBox);
    doc.activeElement = btn;
    assert.equal(await copyText("fallback-text", btn), true);
    assert.equal(copied, "copy:fallback-text");
    assert.equal(appended[0].parent, "modal");
    assert.equal(appended[0].el._removed, true);
    assert.equal(btn.focused, true);
  }

  // 3) Non-secure context skips navigator.clipboard and uses execCommand synchronously
  {
    let clipCalled = false;
    let copied = null;
    const { win, nav, doc } = makeEnv({
      secure: false,
      clipFn: async () => { clipCalled = true; },
      execFn: (_cmd, el) => { copied = el.value; return true; }
    });
    const copyText = loadCopyText(win, nav, doc);
    assert.equal(await copyText("http-path", makeMockBtn()), true);
    assert.equal(clipCalled, false);
    assert.equal(copied, "http-path");
  }

  // 4) Older iOS Safari readonly failure -> contentEditable + Range retry succeeds
  {
    let calls = 0;
    const { win, nav, doc } = makeEnv({
      secure: false,
      execFn: (_cmd, el) => { calls++; return calls === 2 && el.readOnly === false && el.contentEditable === "true"; }
    });
    const copyText = loadCopyText(win, nav, doc);
    assert.equal(await copyText("ios-path", makeMockBtn()), true);
    assert.equal(calls, 2);
  }

  // 5) Split upload.js bundle executes without lexical copyText and wires both Copy path buttons via __jvbUploadHost
  {
    const copiedTexts = [];
    const byId = new Map();
    for (const id of [
      "upload-modal", "upload-modal-body", "upload-copy-path", "upload-copy-deck-path",
      "upload-guide", "upload-guide-hide", "upload-guide-show", "upload-folder-drop",
      "upload-folder", "upload-saved-row", "upload-saved-name", "upload-sync-saved",
      "upload-forget-saved", "upload-zip-file", "upload-zip-submit", "upload-status",
      "upload-progress-row", "upload-progress-bar", "upload-cancel-btn", "close-upload"
    ]) byId.set(id, makeMockBtn(id));
    byId.get("upload-progress-bar").style = {};
    const mockDoc = {
      getElementById: id => byId.get(id) || null,
      querySelectorAll: () => [],
      addEventListener: () => {}
    };
    const prevHost = globalThis.__jvbUploadHost;
    const prevLazy = globalThis.__jvbUploadLazy;
    globalThis.__jvbUploadLazy = true;
    globalThis.__jvbUploadHost = {
      openModal: () => {},
      closeModal: () => {},
      esc: s => String(s),
      copyText: async text => { copiedTexts.push(text); return true; },
      safeName: s => String(s),
      getSiteData: () => ({ meta: {} })
    };
    try {
      const splitLoader = new Function("document", "window",
        `"use strict";\n${vbrInflateSrc}\n${vbrFramesSrc}\n${vbrParserSrc}\n${uploadPortraitsSrc}\n${uploadSrc}`);
      splitLoader(mockDoc, {});
      byId.get("upload-copy-path").click();
      byId.get("upload-copy-deck-path").click();
    } finally {
      globalThis.__jvbUploadHost = prevHost;
      globalThis.__jvbUploadLazy = prevLazy;
    }
    assert.equal(copiedTexts[0], "%APPDATA%\\Godot\\app_userdata\\volleyball");
    assert.match(copiedTexts[1], /compatdata\/5037200\/.*\/volleyball$/);
  }
});

test("validateRawZipBytes accepts valid portraits/*.webp|png and parsePngDims validates headers", async () => {
  const pm = globalThis.__jvbUploadPortraits;
  assert.ok(pm);
  const pngHdr = new Uint8Array(26);
  pngHdr.set([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0, 0, 0, 13, 0x49, 0x48, 0x44, 0x52], 0);
  const dv = new DataView(pngHdr.buffer);
  dv.setUint32(16, 480, false);
  dv.setUint32(20, 620, false);
  pngHdr[25] = 6;
  assert.deepEqual(pm.parsePngDims(pngHdr), { w: 480, h: 620, colorType: 6 });

  const zipOk = await api.buildZipBytes([
    { name: "manifest.json", data: JSON.stringify({ collector_version: "1.2" }) },
    { name: "data/profiles.json", data: "{}" },
    { name: "portraits/head.webp", data: new Uint8Array(40) },
    { name: "portraits/full.png", data: new Uint8Array(40) }
  ]);
  assert.equal(api.validateRawZipBytes(zipOk).ok, true);

  const zipBad = await api.buildZipBytes([
    { name: "manifest.json", data: JSON.stringify({ collector_version: "1.2" }) },
    { name: "data/profiles.json", data: "{}" },
    { name: "portraits/head.gif", data: new Uint8Array(40) }
  ]);
  assert.equal(api.validateRawZipBytes(zipBad).ok, false);
});
