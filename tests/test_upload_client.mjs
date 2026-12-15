import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const uploadSrc = fs.readFileSync(path.resolve(__dirname, "../web/app_upload.js"), "utf8");

function loadUploadApi() {
  delete globalThis.__jvbUploadApi;
  const loader = new Function("document", `"use strict";\n${uploadSrc}`);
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
