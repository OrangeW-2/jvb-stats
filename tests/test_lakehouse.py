"""Lakehouse tests for corpus_db, bronze_archive, and r2_sync."""

from __future__ import annotations

import argparse
import datetime as dt
import gzip
import hashlib
import io
import json
import pathlib
import re
import sqlite3
import sys
import urllib.error
import zipfile
from typing import Any

import pytest

SRC_DIR = pathlib.Path(__file__).resolve().parent.parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import bronze_archive  # noqa: E402
import corpus_db  # noqa: E402
import ingest  # noqa: E402
import r2_sync  # noqa: E402
import sanitize  # noqa: E402


class MockR2Client:
    """In-memory mock of _R2Client supporting ETag CAS and if-none-match preconditions."""

    def __init__(self, bucket: str = "test-bucket") -> None:
        self.bucket = bucket
        self.objects: dict[str, bytes] = {}
        self.etags: dict[str, str] = {}
        self.put_calls: list[tuple[str, str | None, str | None]] = []
        self.delete_calls: list[str] = []
        self.force_etag_override: dict[str, str] = {}
        self.on_put: Any = None

    def _etag_for(self, key: str, data: bytes) -> str:
        return self.force_etag_override.get(key, f'"{hashlib.md5(data).hexdigest()}"')

    def list_prefix(self, prefix: str) -> dict[str, int]:
        return {k: len(v) for k, v in sorted(self.objects.items()) if k.startswith(prefix)}

    def get_bytes_with_etag(self, key: str) -> tuple[bytes, str | None]:
        if key not in self.objects:
            raise KeyError(key)
        return self.objects[key], self.etags.get(key)

    def get_bytes(self, key: str) -> bytes:
        return self.get_bytes_with_etag(key)[0]

    def head_object(self, key: str) -> dict[str, Any] | None:
        if key not in self.objects:
            return None
        return {"size": len(self.objects[key]), "etag": self.etags.get(key)}

    def put_bytes(
        self,
        key: str,
        data: bytes,
        content_type: str = "application/octet-stream",
        *,
        if_match: str | None = None,
        if_none_match: str | None = None,
    ) -> str | None:
        self.put_calls.append((key, if_match, if_none_match))
        if self.on_put is not None:
            self.on_put(self, key, data, if_match, if_none_match)
        if if_none_match == "*" and key in self.objects:
            raise r2_sync.R2PreconditionError(f"Object already exists: {key}")
        if if_match is not None and self.etags.get(key) != if_match:
            raise r2_sync.R2PreconditionError(f"ETag mismatch for {key}: {self.etags.get(key)!r} != {if_match!r}")
        self.objects[key] = data
        etag = self._etag_for(key, data)
        self.etags[key] = etag
        return etag

    def delete_key(self, key: str) -> None:
        self.delete_calls.append(key)
        self.objects.pop(key, None)
        self.etags.pop(key, None)


def _make_player(name: str, sid: str, side: int, pts: int = 10) -> dict[str, Any]:
    return {
        "name": name, "ready_name": name, "sid": sid, "side": side,
        "pts": pts, "spk": 5, "blk": 1, "rcv": 3, "set": 2, "ast": 2, "ace": 1, "dig": 3,
    }


def _make_match(
    tok: str, ts: int, *, winner_home: bool = True, extra_players: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    pls = extra_players or [
        _make_player("A1", "76561198000000001", 1, 15),
        _make_player("A2", "76561198000000002", 1, 10),
        _make_player("A3", "76561198000000003", 1, 0),
        _make_player("A4", "76561198000000004", 1, 0),
        _make_player("B1", "76561198000000005", -1, 12),
        _make_player("B2", "76561198000000006", -1, 8),
        _make_player("B3", "76561198000000007", -1, 0),
        _make_player("B4", "76561198000000008", -1, 0),
    ]
    hs, aws = (2, 0) if winner_home else (0, 2)
    return {
        "match_token": tok, "ts": ts, "online": True, "mode": "4v4", "stage": "gym",
        "kind": "ranked", "my_name": "A1", "home_sets": hs, "away_sets": aws,
        "my_sets": aws, "their_sets": hs,
        "set_scores": [[21, 15], [21, 15]] if winner_home else [[15, 21], [15, 21]],
        "rk": {"from": "pro 1", "to": "all-star 3", "d": 20},
        "players": pls,
    }


def _make_profile_zip(
    matches: list[dict[str, Any]],
    *,
    collected_at: str = "2026-01-15T12:00:00Z",
    pbp_rallies: list[dict[str, Any]] | None = None,
    extra_files: dict[str, bytes] | None = None,
) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({
            "collector_version": "1.2", "collected_at_utc": collected_at,
            "player_name": "A1", "player_sid": "76561198000000001",
        }))
        zf.writestr("data/profiles.json", json.dumps({
            "version": 1,
            "profiles": [{"name": "A1", "uid": "76561198000000001", "match_history": matches}],
        }))
        if pbp_rallies is not None:
            zf.writestr("pbp_rallies.json", json.dumps({"rallies": pbp_rallies}))
        for nm, data in (extra_files or {}).items():
            zf.writestr(nm, data)
    return buf.getvalue()


def _make_gz_bundle(doc: dict[str, Any]) -> bytes:
    return gzip.compress(json.dumps(doc).encode("utf-8"), mtime=0)


def _make_rally(rid: int, session: str, seed: int | None, src: str, ts: float = 0.0) -> dict[str, Any]:
    return {
        "rally_id": rid, "session": session, "seed": seed, "ts": ts, "mode": "4v4",
        "team_pos": ["SID::76561198000000001", "SID::76561198000000002", "SID::76561198000000003", "SID::76561198000000004"],
        "team_neg": ["SID::76561198000000005", "SID::76561198000000006", "SID::76561198000000007", "SID::76561198000000008"],
        "winner_side": 1, "reason": "ball down", "src": src,
        "contacts": [
            {"key": "SID::76561198000000001", "name": "A1", "side": 1, "kind": "serve", "touch_no": 0, "power": 0.8, "is_float": False},
        ],
    }


def _seed_sqlite_bytes(tmp_path: pathlib.Path, matches: list[dict[str, Any]] | None = None, rallies: list[dict[str, Any]] | None = None) -> bytes:
    db_p = tmp_path / "seed.sqlite"
    conn = corpus_db.init_db(db_p)
    try:
        if matches or rallies:
            b_path = tmp_path / "seed_bundle.zip"
            b_path.write_bytes(_make_profile_zip(matches or [_make_match("m_seed", 1736942400)], pbp_rallies=rallies))
            corpus_db.ingest_bundle(conn, b_path)
    finally:
        conn.close()
    return corpus_db.compress_db_zst(db_p)


# ---------------------------------------------------------------------------
# corpus_db tests
# ---------------------------------------------------------------------------


def test_db_pragmas_readonly_and_integrity(tmp_path: pathlib.Path) -> None:
    db_path = tmp_path / "jvb.sqlite"
    conn = corpus_db.init_db(db_path)
    try:
        assert str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower() == "delete"
        assert int(conn.execute("PRAGMA synchronous").fetchone()[0]) == 2  # FULL
        assert int(conn.execute("PRAGMA busy_timeout").fetchone()[0]) == 5000
        corpus_db.verify_integrity(conn)
    finally:
        conn.close()

    ro = corpus_db._open_existing_db(db_path)
    try:
        assert int(ro.execute("PRAGMA busy_timeout").fetchone()[0]) == 5000
        with pytest.raises(sqlite3.OperationalError):
            ro.execute("INSERT INTO meta (key, value) VALUES ('x', 'y')")
    finally:
        ro.close()

    # Wrong schema_version rejected
    rw = sqlite3.connect(str(db_path))
    with rw:
        rw.execute("UPDATE meta SET value = '99' WHERE key = 'schema_version'")
    rw.close()
    with pytest.raises(ValueError, match="schema_version"):
        corpus_db._open_existing_db(db_path)

    # Corrupt DB fails verify_integrity
    corrupt_path = tmp_path / "corrupt.sqlite"
    corrupt_path.write_bytes(b"SQLite format 3\x00" + b"\xff" * 4096)
    c_conn = sqlite3.connect(str(corrupt_path))
    try:
        with pytest.raises((RuntimeError, sqlite3.DatabaseError)):
            corpus_db.verify_integrity(c_conn)
    finally:
        c_conn.close()


def test_dumps_compact_rejects_nan() -> None:
    with pytest.raises(ValueError):
        corpus_db._dumps_compact({"x": float("nan")})


def test_ingest_bundle_rejects_nan_bad_rk_future_ts_and_zip_cap(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "jvb.sqlite"
    conn = corpus_db.init_db(db_path)
    try:
        # 1. NaN JSON rejected
        nan_gz = tmp_path / "nan.json.gz"
        nan_gz.write_bytes(gzip.compress(b'{"manifest":{"collected_at_utc":"2026-01-15T00:00:00Z"},"profiles":[{"profiles":[{"match_history":[{"ts":NaN}]}]}]}'))
        with pytest.raises(ValueError):
            corpus_db.ingest_bundle(conn, nan_gz)

        # 2. Bad rk rejected
        bad_rk_m = _make_match("m_bad_rk", 1736942400)
        bad_rk_m["rk"] = {"from": "pro 1", "to": "challenger 9"}
        bad_rk_zip = tmp_path / "bad_rk.zip"
        bad_rk_zip.write_bytes(_make_profile_zip([bad_rk_m]))
        with pytest.raises(ValueError, match="rank"):
            corpus_db.ingest_bundle(conn, bad_rk_zip)

        # 3. Future timestamp rejected
        fut_m = _make_match("m_fut", 2500000000)
        fut_zip = tmp_path / "fut.zip"
        fut_zip.write_bytes(_make_profile_zip([fut_m]))
        with pytest.raises(ValueError, match="future"):
            corpus_db.ingest_bundle(conn, fut_zip)

        # 4. Pre-2020 PBP timestamp rejected, legacy 0.0 allowed
        bad_pbp = tmp_path / "bad_pbp.zip"
        bad_pbp.write_bytes(_make_profile_zip(
            [_make_match("m_ok", 1736942400)],
            pbp_rallies=[_make_rally(1, "s1", 10, "archive", ts=100.0)],
        ))
        with pytest.raises(ValueError, match="minimum"):
            corpus_db.ingest_bundle(conn, bad_pbp)

        # 5. Cumulative ZIP decompressed byte cap
        monkeypatch.setattr(corpus_db, "MAX_ZIP_TOTAL_DECOMP_BYTES", 2048)
        big_pad = "A" * 1500
        m1 = _make_match("m_c1", 1736942400)
        m1["stage"] = big_pad
        cap_zip = tmp_path / "cap.zip"
        cap_zip.write_bytes(_make_profile_zip(
            [m1],
            extra_files={"data/profiles_extra.json": json.dumps({"profiles": [{"match_history": [m1]}]}).encode("utf-8")},
        ))
        with pytest.raises(ValueError, match="exceeds"):
            corpus_db.ingest_bundle(conn, cap_zip)
    finally:
        conn.close()


def test_ingest_pbp_update_runs_vacuum_and_reexports(tmp_path: pathlib.Path) -> None:
    assert r2_sync.FORBIDDEN_KEYS is sanitize.FORBIDDEN_KEYS
    assert r2_sync.scrub_profile_blob is sanitize.scrub_profile_blob
    assert r2_sync.assert_no_forbidden_keys is sanitize.assert_no_forbidden_keys

    db_path = tmp_path / "jvb.sqlite"
    conn = corpus_db.init_db(db_path)
    try:
        z1 = tmp_path / "r1.zip"
        z1.write_bytes(_make_profile_zip(
            [_make_match("m1", 1736942400)],
            pbp_rallies=[_make_rally(1, "s1", 77, "vbr", ts=0.0)],
        ))
        corpus_db.ingest_bundle(conn, z1)

        # Upgrade same seed from src="vbr" -> src="archive" (triggers DELETE + VACUUM)
        z2 = tmp_path / "r2.zip"
        z2.write_bytes(_make_profile_zip(
            [_make_match("m1", 1736942400)],
            pbp_rallies=[_make_rally(1, "s1", 77, "archive", ts=0.0), _make_rally(2, "s1", 77, "archive", ts=0.0)],
        ))
        res = corpus_db.ingest_bundle(conn, z2)
        assert res["pbp_sessions_updated"] == 1
        assert res["pbp_rallies_total"] == 2
        corpus_db.verify_integrity(conn)
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# bronze_archive tests
# ---------------------------------------------------------------------------


def test_bronze_archive_if_none_match_and_race_verification() -> None:
    client = MockR2Client()
    payload = _make_profile_zip([_make_match("m_br", 1736942400)])
    key, uploaded = bronze_archive.archive_bytes(client, payload, "sub.zip", submitted_at_utc="2026-01-15T12:00:00Z")
    assert uploaded is True
    assert client.put_calls[-1] == (key, None, "*")

    # Simulate concurrent race: index doesn't list key yet, put raises 412, existing bytes match
    key2, uploaded2 = bronze_archive.archive_bytes(
        client, payload, "sub.zip", submitted_at_utc="2026-01-15T12:00:00Z", existing_index={}
    )
    assert key2 == key
    assert uploaded2 is False

    # Simulate tampered object on race -> RuntimeError
    client.objects[key] = b"tampered" + payload[8:]
    with pytest.raises(RuntimeError, match="SHA-256 mismatch"):
        bronze_archive.archive_bytes(
            client, payload, "sub.zip", submitted_at_utc="2026-01-15T12:00:00Z", existing_index={}
        )

    # Simulate ETag MD5 mismatch on upload
    client2 = MockR2Client()
    bad_key = bronze_archive.build_archive_key(payload, "sub.zip", submitted_at_utc="2026-01-15T12:00:00Z")
    client2.force_etag_override[bad_key] = '"00000000000000000000000000000000"'
    with pytest.raises(RuntimeError, match="ETag/MD5 mismatch"):
        bronze_archive.archive_bytes(client2, payload, "sub.zip", submitted_at_utc="2026-01-15T12:00:00Z")


# ---------------------------------------------------------------------------
# r2_sync pull, validate-inbox, compact, CF retry tests
# ---------------------------------------------------------------------------


def test_pull_records_etag_and_rejects_path_traversal(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = MockR2Client()
    zst = _seed_sqlite_bytes(tmp_path)
    client.put_bytes(corpus_db.CORPUS_R2_KEY, zst, "application/zstd")
    good_zip = _make_profile_zip([_make_match("m_in", 1736942500)])
    client.put_bytes("submissions/win\\sub_ok.zip", good_zip, "application/zip")

    monkeypatch.setattr(r2_sync, "create_r2_client", lambda b=None: client)
    out_dir = tmp_path / "staging"
    r2_sync.cmd_pull(argparse.Namespace(out_dir=out_dir, pbp_archive=out_dir / "pbp_archive.json.gz", bucket=None))
    pending = json.loads((out_dir / ".pending_inbox.json").read_text(encoding="utf-8"))
    assert pending["corpus_etag"] == client.etags[corpus_db.CORPUS_R2_KEY]
    assert pending["staged"]["submissions/win\\sub_ok.zip"] == "inbox_sub_ok.zip"
    assert (out_dir / "inbox_sub_ok.zip").is_file()

    # Reject traversal key
    with pytest.raises(RuntimeError, match="Refusing"):
        r2_sync._safe_pulled_dest(out_dir, out_dir.resolve(), "submissions/..")


def test_validate_inbox_quarantines_forged_winner_and_preserves_valid(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = MockR2Client()
    base_ts = 1736942400  # 2025-01-15T12:00:00Z
    base_m = _make_match("m_base", base_ts, winner_home=True)
    zst = _seed_sqlite_bytes(tmp_path, matches=[base_m])
    client.put_bytes(corpus_db.CORPUS_R2_KEY, zst, "application/zstd")

    # Forged VBR replay (vbr_trust=3) with flipped winner (0-2 instead of 2-0) for the exact same match
    forged_vbr = [{
        "file": "forged.vbr",
        "mtime_utc": "2025-01-15T12:00:00Z",
        "meta": {
            "online": True, "home_sets": 0, "away_sets": 2, "team_size": 4,
            "stage": "gym", "match_seed": 4242, "duration": 300.0, "set_points": 21,
        },
        "slots": [
            {"side": 1, "name": "A1", "is_bot": False, "slot": 0},
            {"side": 1, "name": "A2", "is_bot": False, "slot": 1},
            {"side": 1, "name": "A3", "is_bot": False, "slot": 2},
            {"side": 1, "name": "A4", "is_bot": False, "slot": 3},
            {"side": -1, "name": "B1", "is_bot": False, "slot": 4},
            {"side": -1, "name": "B2", "is_bot": False, "slot": 5},
            {"side": -1, "name": "B3", "is_bot": False, "slot": 6},
            {"side": -1, "name": "B4", "is_bot": False, "slot": 7},
        ],
        "events": [
            {"t": 5.0, "k": "point", "d": {"set": 1, "h": 1, "a": 0, "w": 1}},
            {"t": 140.0, "k": "point", "d": {"set": 1, "h": 15, "a": 21, "w": -1}},
            {"t": 150.0, "k": "point", "d": {"set": 2, "h": 0, "a": 1, "w": 1}},
            {"t": 290.0, "k": "point", "d": {"set": 2, "h": 15, "a": 21, "w": 1}},
        ],
    }]
    forged_buf = io.BytesIO()
    with zipfile.ZipFile(forged_buf, "w") as zf:
        zf.writestr("replays/vbr_replays.json", json.dumps(forged_vbr))
    forged_zip = forged_buf.getvalue()

    bad_bytes_1 = b"not-a-zip-one"
    bad_bytes_2 = b"not-a-zip-two"
    valid_zip = _make_profile_zip([_make_match("m_new_ok", base_ts + 600, winner_home=True)])
    dedupe_bad1 = f"dedupe/{hashlib.sha256(bad_bytes_1).hexdigest()}"
    dedupe_forged = f"dedupe/{hashlib.sha256(forged_zip).hexdigest()}"
    dedupe_valid = f"dedupe/{hashlib.sha256(valid_zip).hexdigest()}"

    client.put_bytes("submissions/u1/dup.zip", bad_bytes_1, "application/zip")
    client.put_bytes("submissions/u2/dup.zip", bad_bytes_2, "application/zip")
    client.put_bytes("submissions/b_forged.zip", forged_zip, "application/zip")
    client.put_bytes("submissions/c_valid.zip", valid_zip, "application/zip")
    client.put_bytes(dedupe_bad1, b"", "application/octet-stream")
    client.put_bytes(dedupe_forged, b"", "application/octet-stream")
    client.put_bytes(dedupe_valid, b"", "application/octet-stream")

    monkeypatch.setattr(r2_sync, "create_r2_client", lambda b=None: client)
    staging = tmp_path / "staging"
    r2_sync.cmd_pull(argparse.Namespace(out_dir=staging, pbp_archive=staging / "pbp_archive.json.gz", bucket=None))

    # Dry-run should not mutate R2 or staging
    r2_sync.cmd_validate_inbox(argparse.Namespace(staging_dir=staging, bucket=None, dry_run=True))
    assert "submissions/u1/dup.zip" in client.objects
    assert "submissions/b_forged.zip" in client.objects

    # Real run quarantines bad + forged to distinct non-colliding rejected/ keys, leaves c_valid.zip intact
    r2_sync.cmd_validate_inbox(argparse.Namespace(staging_dir=staging, bucket=None, dry_run=False))
    rejected = [k for k in client.objects if k.startswith("rejected/")]
    assert len(rejected) == 3
    assert len(set(rejected)) == 3
    assert "submissions/u1/dup.zip" not in client.objects
    assert "submissions/u2/dup.zip" not in client.objects
    assert "submissions/b_forged.zip" not in client.objects
    assert "submissions/c_valid.zip" in client.objects
    assert dedupe_bad1 not in client.objects
    assert dedupe_forged not in client.objects
    assert dedupe_valid in client.objects

    pending = json.loads((staging / ".pending_inbox.json").read_text(encoding="utf-8"))
    assert pending["keys"] == ["submissions/c_valid.zip"]
    assert not (staging / "inbox_b_forged.zip").exists()
    assert (staging / "inbox_c_valid.zip").exists()


def test_compact_cas_prev_safety_and_daily_snapshot(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = MockR2Client()
    zst = _seed_sqlite_bytes(tmp_path)
    client.put_bytes(corpus_db.CORPUS_R2_KEY, zst, "application/zstd")
    orig_etag = client.etags[corpus_db.CORPUS_R2_KEY]
    client.put_bytes("submissions/new.zip", _make_profile_zip([_make_match("m2", 1736943600)]), "application/zip")

    monkeypatch.setattr(r2_sync, "create_r2_client", lambda b=None: client)
    staging = tmp_path / "staging"
    r2_sync.cmd_pull(argparse.Namespace(out_dir=staging, pbp_archive=staging / "pbp_archive.json.gz", bucket=None))

    # Simulate concurrent ETag change right before compact writes CORPUS_R2_KEY
    def _race_flip(cl: MockR2Client, key: str, data: bytes, if_match: str | None, if_none_match: str | None) -> None:
        if key == corpus_db.CORPUS_R2_KEY and if_match == orig_etag:
            cl.etags[key] = '"concurrent_other_writer"'

    client.on_put = _race_flip
    with pytest.raises(r2_sync.R2PreconditionError):
        r2_sync.cmd_compact(argparse.Namespace(staging_dir=staging, bucket=None, dry_run=False))
    # Crucial: prev.zst must NOT be created/overwritten when corpus CAS fails
    assert corpus_db.CORPUS_PREV_R2_KEY not in client.objects
    assert "submissions/new.zip" in client.objects

    # Clear race hook, pre-populate today's snapshot to test 412 tolerance on snapshot
    client.on_put = None
    client.etags[corpus_db.CORPUS_R2_KEY] = orig_etag
    today_snap = f"corpus/snapshots/{dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%d')}.sqlite.zst"
    client.objects[today_snap] = b"existing-snap"
    client.etags[today_snap] = '"snap"'

    r2_sync.cmd_compact(argparse.Namespace(staging_dir=staging, bucket=None, dry_run=False))
    assert corpus_db.CORPUS_PREV_R2_KEY in client.objects
    assert client.objects[corpus_db.CORPUS_PREV_R2_KEY] == zst
    assert "submissions/new.zip" not in client.objects
    assert any(k.startswith("archive/") for k in client.objects)


def test_cf_api_retry_and_412(monkeypatch: pytest.MonkeyPatch) -> None:
    cl = r2_sync._R2Client("cf_api", "bkt", cf_account_id="acct", cf_token="tok")
    monkeypatch.setattr(r2_sync.time, "sleep", lambda _s: None)
    calls = {"n": 0}

    class _Resp:
        headers = {"ETag": '"ok"'}
        def read(self) -> bytes: return b"hello"
        def __enter__(self) -> _Resp: return self
        def __exit__(self, *a: Any) -> None: pass

    def _fake_urlopen(req: Any, timeout: int = 60) -> Any:
        calls["n"] += 1
        if calls["n"] == 1:
            raise urllib.error.HTTPError(req.full_url, 503, "unavailable", {}, io.BytesIO(b"busy"))
        return _Resp()

    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)
    data, etag = cl.get_bytes_with_etag("k")
    assert data == b"hello" and etag == '"ok"' and calls["n"] == 2

    def _fake_412(req: Any, timeout: int = 60) -> Any:
        raise urllib.error.HTTPError(req.full_url, 412, "precondition", {}, io.BytesIO(b"412"))

    monkeypatch.setattr(urllib.request, "urlopen", _fake_412)
    with pytest.raises(r2_sync.R2PreconditionError):
        cl.put_bytes("k", b"x", if_none_match="*")


# ---------------------------------------------------------------------------
# cmd_verify tests (split & inline & --prev-db)
# ---------------------------------------------------------------------------


def _build_split_fixture(root: pathlib.Path, *, ver: str = "abc123def0", mmr_matches: int = 320, pbp_rallies: int = 10500) -> pathlib.Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "assets").mkdir(exist_ok=True)
    (root / "assets" / "theme.1111.js").write_text("const T = 1;\n", encoding="utf-8")
    (root / "assets" / "app.2222.js").write_text("function ok(){return 1;}\n", encoding="utf-8")
    for asset in r2_sync.REQUIRED_STATIC_ASSETS:
        (root / asset).write_text("ok", encoding="utf-8")

    data_dir = root / "data"
    (data_dir / "players").mkdir(parents=True, exist_ok=True)
    (data_dir / "matches").mkdir(parents=True, exist_ok=True)
    meta = {
        "data_ver": ver, "mmr_matches": mmr_matches, "mmr_players": 850,
        "box_matches": 250, "pbp_rallies": pbp_rallies,
        "player_buckets": 2, "match_buckets": 2,
    }
    (data_dir / "summary.json").write_text(json.dumps({
        "meta": meta,
        "roles": {"meta": {"mean_human_lib_delta_100": 0.01, "mean_human_set_delta_100": -0.02, "mean_human_spk_delta_100": 0.0}},
    }), encoding="utf-8")
    (data_dir / "matches_index.json").write_text(json.dumps({"matches": [[i] for i in range(mmr_matches)]}), encoding="utf-8")
    (data_dir / "match_ids.json").write_text(json.dumps({"ver": ver, "ids": [f"m{i:010x}" for i in range(mmr_matches)]}), encoding="utf-8")
    for bi in range(2):
        (data_dir / "players" / f"b_{bi:02d}.json").write_text(json.dumps({"ver": ver, "items": {}}), encoding="utf-8")
        (data_dir / "matches" / f"b_{bi:02d}.json").write_text(json.dumps({"ver": ver, "items": {}}), encoding="utf-8")

    html_path = root / "index.html"
    html_path.write_text(
        f'<!DOCTYPE html><html><head><meta name="jvb-data-ver" content="{ver}">'
        '<script src="assets/theme.1111.js"></script></head>'
        '<body><script src="assets/app.2222.js"></script></body></html>',
        encoding="utf-8",
    )
    return html_path


def test_verify_split_and_prev_db_and_inline(tmp_path: pathlib.Path) -> None:
    html_path = _build_split_fixture(tmp_path / "site")
    r2_sync.cmd_verify(argparse.Namespace(html=html_path, prev_db=None))

    # Placeholder check
    bad_ph = tmp_path / "site_ph"
    hp = _build_split_fixture(bad_ph)
    hp.write_text(hp.read_text(encoding="utf-8").replace("</body>", "<!-- __LEFT_OVER__ --></body>"), encoding="utf-8")
    with pytest.raises(AssertionError, match="placeholder"):
        r2_sync.cmd_verify(argparse.Namespace(html=hp, prev_db=None))

    # Bucket version mismatch check
    bad_b = tmp_path / "site_bver"
    hp2 = _build_split_fixture(bad_b)
    (bad_b / "data" / "players" / "b_00.json").write_text(json.dumps({"ver": "stale", "items": {}}), encoding="utf-8")
    with pytest.raises(AssertionError, match="ver="):
        r2_sync.cmd_verify(argparse.Namespace(html=hp2, prev_db=None))

    # match_ids.json version mismatch and duplicate ID checks
    bad_mids = tmp_path / "site_mids_ver"
    hp3 = _build_split_fixture(bad_mids)
    ver3 = json.loads((bad_mids / "data" / "summary.json").read_text(encoding="utf-8"))["meta"]["data_ver"]
    bad_b_mids = bad_mids / "data" / "match_ids.json"
    bad_b_mids.write_text(json.dumps({"ver": "stale", "ids": []}), encoding="utf-8")
    with pytest.raises(AssertionError, match="match_ids.json"):
        r2_sync.cmd_verify(argparse.Namespace(html=hp3, prev_db=None))
    dup_ids = [f"m{i:010x}" for i in range(320)]
    dup_ids[1] = dup_ids[0]
    bad_b_mids.write_text(json.dumps({"ver": ver3, "ids": dup_ids}), encoding="utf-8")
    with pytest.raises(AssertionError, match="Duplicate"):
        r2_sync.cmd_verify(argparse.Namespace(html=hp3, prev_db=None))

    # --prev-db >5% drop check
    prev_db = tmp_path / "prev.sqlite"
    conn = corpus_db.init_db(prev_db)
    try:
        matches = [_make_match(f"m_{i}", 1736942400 + i * 300) for i in range(400)]
        bp = tmp_path / "prev_b.zip"
        bp.write_bytes(_make_profile_zip(matches))
        corpus_db.ingest_bundle(conn, bp)
    finally:
        conn.close()
    # 320 vs 400 is a 20% drop -> must raise AssertionError
    with pytest.raises(AssertionError, match="drop"):
        r2_sync.cmd_verify(argparse.Namespace(html=html_path, prev_db=prev_db))

    # Inline build check
    inline_html = tmp_path / "inline.html"
    inline_payload = json.dumps({
        "meta": {"mmr_matches": 320, "mmr_players": 850, "box_matches": 250, "pbp_rallies": 10500},
        "roles": {"meta": {"mean_human_lib_delta_100": 0.01}},
    })
    inline_html.write_text(
        f"<!DOCTYPE html><html><body><script>\nconst INLINE_SITE_DATA = {inline_payload};\n</script></body></html>",
        encoding="utf-8",
    )
    r2_sync.cmd_verify(argparse.Namespace(html=inline_html, prev_db=None))


def test_vbr_spatial_richness_meta_snaps_and_migration(tmp_path: pathlib.Path) -> None:
    db_path = tmp_path / "legacy.sqlite"
    # Create legacy vbr_replays table without snaps_json / coord_count / has_spatial
    legacy_conn = sqlite3.connect(str(db_path))
    with legacy_conn:
        legacy_conn.executescript(
            "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);"
            "INSERT INTO meta (key, value) VALUES ('schema_version', '1');"
            "CREATE TABLE vbr_replays (replay_key TEXT PRIMARY KEY, file_name TEXT NOT NULL, mtime_utc TEXT NOT NULL,"
            " mtime_ts REAL NOT NULL, event_count INTEGER NOT NULL, meta_json TEXT NOT NULL, slots_json TEXT NOT NULL,"
            " events_json TEXT NOT NULL, match_events_json TEXT);"
        )
    legacy_conn.close()

    conn = corpus_db.init_db(db_path)
    try:
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(vbr_replays)")}
        assert {"snaps_json", "coord_count", "has_spatial"}.issubset(cols)
        assert {"half_w", "half_l", "court_tape", "has_tape"}.issubset(corpus_db.VBR_KEEP_META)

        base_meta = {"online": True, "match_seed": 9001, "half_w": 7.0, "half_l": 12.8, "court_tape": 0.05, "has_tape": True}
        slots = [{"side": 1, "name": "A1", "is_bot": False, "slot": 0}]
        v11_item = {"file": "m.vbr", "mtime_utc": "2026-01-15T12:00:00Z", "meta": base_meta, "slots": slots, "events": [{"t": 1.0, "k": "burst", "d": {"s": 1.5, "vy": 9.0}}]}
        v12_item = {"file": "m.vbr", "mtime_utc": "2026-01-15T12:00:00Z", "meta": base_meta, "slots": slots, "events": [{"t": 1.0, "k": "burst", "d": {"s": 1.5, "p": [1, 2, 3], "d": [0, 9, -5]}}]}
        sp_item = {**v12_item, "snaps": [[1.0, "c", 1.0, 2.0, 3.0, 0.0, 9.0, -5.0, 0.0, [[0, 1.0, 0.0, 4.0, 1, 60]]]]}

        # Batch staging picks v12_item over v11_item even when ev_count ties and v11 appears second
        staged: dict[str, Any] = {}
        corpus_db._stage_vbr_item(v12_item, "m.vbr", 0.0, staged)
        corpus_db._stage_vbr_item(v11_item, "m.vbr", 0.0, staged)
        only = next(iter(staged.values()))[1]
        assert only["meta"]["half_w"] == 7.0 and only["meta"]["has_tape"] is True
        assert only["events"][0]["d"]["p"] == [1.0, 2.0, 3.0]

        def _write_vbr_zip(name: str, items: list[dict[str, Any]]) -> pathlib.Path:
            zp = tmp_path / name
            with zipfile.ZipFile(zp, "w") as zf:
                zf.writestr("replays/vbr_replays.json", json.dumps(items))
            return zp

        r1 = corpus_db.ingest_bundle(conn, _write_vbr_zip("z1.zip", [v11_item]))
        assert r1["vbr_added"] == 1
        # Same event_count with coords replaces v1.1 row
        r2 = corpus_db.ingest_bundle(conn, _write_vbr_zip("z2.zip", [v12_item]))
        assert r2["vbr_updated"] == 1
        # Same event_count + coord_count with snaps replaces v1.2 row
        r3 = corpus_db.ingest_bundle(conn, _write_vbr_zip("z3.zip", [sp_item]))
        assert r3["vbr_updated"] == 1
        row = conn.execute("SELECT coord_count, has_spatial, snaps_json FROM vbr_replays").fetchone()
        assert row[0] == 1 and row[1] == 1 and json.loads(row[2])[0][1] == "c"
        # Cache invalidation sees richness tuple
        assert corpus_db._cc.vbr_max_rich_by_seed(conn)[9001] == (1, 1, 1, 0)
        # snap_ver=5 (contact aim) cleanly upgrades snap_ver<=4 without re-upgrading on repeat
        sp_v5_item = {
            **v12_item,
            "meta": {**v12_item["meta"], "snap_ver": 5},
            "snaps": [[1.0, "c", 1.0, 2.0, 3.0, 0.0, 9.0, -5.0, 0.0, [[0, 1.0, 0.0, 4.0, 1, 60, -7.4, 13.2]]]],
        }
        r3b = corpus_db.ingest_bundle(conn, _write_vbr_zip("z3b.zip", [sp_v5_item]))
        assert r3b["vbr_updated"] == 1
        assert conn.execute("SELECT has_spatial FROM vbr_replays").fetchone()[0] == 5
        r3c = corpus_db.ingest_bundle(conn, _write_vbr_zip("z3c.zip", [sp_v5_item]))
        assert r3c["vbr_updated"] == 0
        # Re-ingesting poorer v1.1 does NOT downgrade
        r4 = corpus_db.ingest_bundle(conn, _write_vbr_zip("z4.zip", [v11_item]))
        assert r4["vbr_updated"] == 0
        # Full replay (2 events, 0 coords) still beats partial (1 event, 1 coord, snaps)
        full_item = {**v11_item, "events": [v11_item["events"][0], {"t": 2.0, "k": "gust", "d": {"h": 1.0}}]}
        r5 = corpus_db.ingest_bundle(conn, _write_vbr_zip("z5.zip", [full_item]))
        assert r5["vbr_updated"] == 1
    finally:
        conn.close()


def test_pull_skip_if_no_work_github_output_and_snapshot_index(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = MockR2Client()
    zst = _seed_sqlite_bytes(tmp_path)
    today_snap = f"corpus/snapshots/{dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%d')}.sqlite.zst"
    client.put_bytes(corpus_db.CORPUS_R2_KEY, zst, "application/zstd")
    client.put_bytes(today_snap, zst, "application/zstd")

    get_calls: list[str] = []
    orig_get = client.get_bytes_with_etag

    def _tracked_get(key: str) -> tuple[bytes, str | None]:
        get_calls.append(key)
        return orig_get(key)

    client.get_bytes_with_etag = _tracked_get  # type: ignore[method-assign]
    monkeypatch.setattr(r2_sync, "create_r2_client", lambda b=None: client)

    # Idle scheduled pull skips downloading jvb.sqlite.zst and writes has_work=false
    idle_dir = tmp_path / "idle"
    gh_idle = tmp_path / "gh_idle.txt"
    r2_sync.cmd_pull(argparse.Namespace(
        out_dir=idle_dir, pbp_archive=idle_dir / "pbp_archive.json.gz",
        bucket=None, github_output=gh_idle, skip_if_no_work=True,
    ))
    assert get_calls == []
    assert not (idle_dir / corpus_db.CORPUS_DB_FILENAME).exists()
    assert gh_idle.read_text(encoding="utf-8").strip() == "has_work=false"

    # With pending submission, pull downloads in parallel, records existing_snapshots, and compact skips snap upload
    client.put_bytes("submissions/s1.zip", _make_profile_zip([_make_match("m_snap", 1736943900)]), "application/zip")
    work_dir = tmp_path / "work"
    gh_work = tmp_path / "gh_work.txt"
    r2_sync.cmd_pull(argparse.Namespace(
        out_dir=work_dir, pbp_archive=work_dir / "pbp_archive.json.gz",
        bucket=None, github_output=gh_work, skip_if_no_work=True,
    ))
    assert gh_work.read_text(encoding="utf-8").strip() == "has_work=true"
    pending = json.loads((work_dir / ".pending_inbox.json").read_text(encoding="utf-8"))
    assert today_snap in pending["existing_snapshots"]

    r2_sync.cmd_validate_inbox(argparse.Namespace(staging_dir=work_dir, bucket=None, dry_run=False))
    val_conn = corpus_db._open_existing_db(work_dir / "_validated" / corpus_db.CORPUS_DB_FILENAME)
    try:
        assert corpus_db._cc._read_cached_verify_counts(val_conn) is not None
    finally:
        val_conn.close()

    client.put_calls.clear()
    r2_sync.cmd_compact(argparse.Namespace(staging_dir=work_dir, bucket=None, dry_run=False))
    assert all(k != today_snap for k, _, _ in client.put_calls)
    assert any(k == corpus_db.CORPUS_R2_KEY for k, _, _ in client.put_calls)


def test_zip_profile_dedup_priority_and_allowed_count_parity(tmp_path: pathlib.Path) -> None:
    # Equal-richness conflict between profiles.json and profiles.json.bak: profiles.json must win
    m_bak = _make_match("m_prio", 1736942400, winner_home=False)
    m_cur = _make_match("m_prio", 1736942400, winner_home=True)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("data/profiles.json.bak", json.dumps({"profiles": [{"match_history": [m_bak]}]}))
        zf.writestr("data/profiles.json", json.dumps({"profiles": [{"match_history": [m_cur]}]}))
        zf.writestr("data/profiles.json.old", json.dumps({"profiles": [{"match_history": [m_cur]}]}))
    zp = tmp_path / "prio.zip"
    zp.write_bytes(buf.getvalue())

    db_path = tmp_path / "prio.sqlite"
    conn = corpus_db.init_db(db_path)
    try:
        corpus_db.ingest_bundle(conn, zp)
        saved = json.loads(conn.execute("SELECT match_json FROM profile_matches").fetchone()[0])
        assert saved["home_sets"] == 2 and saved["away_sets"] == 0

        # Verify pbp_sessions.allowed_count fast-path matches exact SQL across edge-case rallies
        rallies = [
            _make_rally(1, "s_mix", 101, "archive"),  # 4v4, 0 CPU -> allowed
            {**_make_rally(2, "s_mix", 101, "archive"), "team_pos": ["SID::1", "SID::2", "SID::3", ingest.CPU_KEY]},  # 1 CPU -> allowed
            {**_make_rally(3, "s_mix", 101, "archive"), "team_pos": ["SID::1", "SID::2", ingest.CPU_KEY, ingest.CPU_KEY]},  # 2 CPU -> excluded
            {**_make_rally(4, "s_mix", 101, "archive"), "team_neg": ["SID::5", "SID::6"]},  # 2 missing = 2 CPU -> excluded
            {**_make_rally(5, "s_mix", 101, "archive"), "mode": "3v3"},  # non-4v4/5v5 -> excluded
            {**_make_rally(6, "s_mix", 101, "archive"), "mode": "5v5", "team_pos": ["SID::1", "SID::2", "SID::3", "SID::4"], "team_neg": ["SID::5", "SID::6", "SID::7", "SID::8", "SID::9"]},  # 1 pad CPU -> allowed
        ]
        pbp_zip = tmp_path / "pbp_mix.zip"
        pbp_zip.write_bytes(_make_profile_zip([m_cur], pbp_rallies=rallies))
        corpus_db.ingest_bundle(conn, pbp_zip)

        fast_n = corpus_db._cc.count_allowed_pbp_rallies_conn(conn, ingest.CPU_KEY)
        assert fast_n == 3
        # Force SQL fallback by nulling allowed_count, verify identical count and backfill recovery
        with conn:
            conn.execute("UPDATE pbp_sessions SET allowed_count = NULL")
        sql_n = corpus_db._cc.count_allowed_pbp_rallies_conn(conn, ingest.CPU_KEY)
        assert sql_n == fast_n
        corpus_db.backfill_compat_columns(conn)
        assert int(conn.execute("SELECT allowed_count FROM pbp_sessions WHERE session_key = 'seed:101'").fetchone()[0]) == 3
    finally:
        conn.close()


def test_sanitize_fast_paths_preserve_forbidden_key_and_nested_scrubbing() -> None:
    # Uppercase forbidden key and nested forbidden key inside allowlisted containers must still fail/scrub
    for bad in (
        {"CHAT": ["hi"]},
        {"nested": [{"Steam_Token": "xyz"}]},
        {"ok": {1: {"PoSeS": []}}},
    ):
        with pytest.raises(ValueError, match="Forbidden unscrubbed key"):
            sanitize.assert_no_forbidden_keys(bad)

    dirty_profile = {
        "version": {"chat": "drop"},
        "profiles": [{
            "name": "A1",
            "stats": {"games": 1, "settings": {"vol": 1}},
            "match_history": [{
                "match_token": "t1", "ts": 1736942400,
                "set_scores": [[21, 15], {"token": "leak"}],
                "players": [{"name": "A1", "sid": "1", "side": 1, "pts": 5, "cfg": "drop"}],
            }],
        }],
    }
    cleaned = sanitize.scrub_profile_blob(dirty_profile)
    sanitize.assert_no_forbidden_keys(cleaned)
    assert cleaned["version"] == {}
    assert cleaned["profiles"][0]["stats"] == {"games": 1}
    assert cleaned["profiles"][0]["match_history"][0]["set_scores"] == [[21, 15], {}]


def test_r3_r4_quarantine_sqlite_fallback_and_hold_inbox(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert sqlite3.Error in r2_sync.QUARANTINE_EXCS

    # Missing dedupe marker (_R2NotFoundError) must not break quarantine.
    class NotFoundDedupeClient(MockR2Client):
        def delete_key(self, key: str) -> None:
            if key.startswith("dedupe/"):
                raise r2_sync._R2NotFoundError(key)
            super().delete_key(key)

    nf_client = NotFoundDedupeClient()
    bad_bp = tmp_path / "bad_nf.zip"
    bad_bp.write_bytes(b"corrupt")
    nf_client.put_bytes("submissions/bad_nf.zip", b"corrupt", "application/zip")
    rej_key = r2_sync._quarantine_submission(lambda: nf_client, "submissions/bad_nf.zip", bad_bp, ValueError("bad"), dry_run=False)
    assert rej_key and rej_key.startswith("rejected/")
    assert "submissions/bad_nf.zip" not in nf_client.objects

    # sqlite3.DatabaseError during batch ingest isolates the bad file and preserves the valid sibling.
    client = MockR2Client()
    base_ts = 1736942400
    client.put_bytes(corpus_db.CORPUS_R2_KEY, _seed_sqlite_bytes(tmp_path, matches=[_make_match("m0", base_ts)]), "application/zstd")
    z_bad = _make_profile_zip([_make_match("m_bad", base_ts + 300)])
    z_ok = _make_profile_zip([_make_match("m_ok", base_ts + 600)])
    d_bad = f"dedupe/{hashlib.sha256(z_bad).hexdigest()}"
    d_ok = f"dedupe/{hashlib.sha256(z_ok).hexdigest()}"
    client.put_bytes("submissions/a_bad.zip", z_bad, "application/zip")
    client.put_bytes("submissions/b_ok.zip", z_ok, "application/zip")
    client.put_bytes(d_bad, b"", "application/octet-stream")
    client.put_bytes(d_ok, b"", "application/octet-stream")

    real_ingest = corpus_db.ingest_bundle

    def _flaky_ingest(conn: sqlite3.Connection, bp: pathlib.Path, **kwargs: Any) -> dict[str, Any]:
        if bp.read_bytes() == z_bad:
            raise sqlite3.DatabaseError("simulated sqlite failure")
        return real_ingest(conn, bp, **kwargs)

    monkeypatch.setattr(corpus_db, "ingest_bundle", _flaky_ingest)
    monkeypatch.setattr(r2_sync, "create_r2_client", lambda b=None: client)
    staging = tmp_path / "staging_r4"
    r2_sync.cmd_pull(argparse.Namespace(out_dir=staging, pbp_archive=staging / "pbp_archive.json.gz", bucket=None))
    r2_sync.cmd_validate_inbox(argparse.Namespace(staging_dir=staging, bucket=None, dry_run=False))

    assert "submissions/a_bad.zip" not in client.objects
    assert "submissions/b_ok.zip" in client.objects
    assert d_bad not in client.objects
    assert d_ok in client.objects
    assert any(k.startswith("rejected/") for k in client.objects)

    # cmd_hold_inbox moves remaining pending bundles to held/, keeps dedupe markers, clears _validated and state files.
    r2_sync.cmd_hold_inbox(argparse.Namespace(staging_dir=staging, bucket=None, dry_run=False, reason="test hold"))
    assert "submissions/b_ok.zip" not in client.objects
    assert any(k.startswith("held/") for k in client.objects)
    assert d_ok in client.objects
    assert not (staging / "_validated").exists()
    assert json.loads((staging / ".pending_inbox.json").read_text(encoding="utf-8"))["keys"] == []
    assert json.loads((staging / ".build_uploaders.json").read_text(encoding="utf-8")) == []


def test_r5_stable_match_ids_and_p2_head_order(tmp_path: pathlib.Path) -> None:
    import build_site
    import gold_export

    m1 = ingest.MatchRecord(
        source="profiles", source_id="tok_a@100", ts=100.0, mode="4v4", stage="gym",
        team_a=["SID::1"], team_b=["SID::2"], winner="A", sets_a=2, sets_b=0,
    )
    m2 = ingest.MatchRecord(
        source="vbr", source_id="r.vbr", ts=200.0, mode="4v4", stage="gym",
        team_a=["SID::1"], team_b=["SID::2"], winner="B", sets_a=0, sets_b=2, seed=777,
    )
    m2_dup = ingest.MatchRecord(
        source="vbr", source_id="r2.vbr", ts=200.0, mode="4v4", stage="gym",
        team_a=["SID::1"], team_b=["SID::2"], winner="B", sets_a=0, sets_b=2, seed=777,
    )
    m_old = ingest.MatchRecord(
        source="profiles", source_id="tok_old", ts=50.0, mode="4v4", stage="gym",
        team_a=["SID::1"], team_b=["SID::2"], winner="A", sets_a=2, sets_b=1,
    )

    ids_before = build_site._assign_match_ids([m1, m2, m2_dup])
    assert len(set(ids_before)) == 3
    assert all(re.fullmatch(r"m[0-9a-f]{10}", mid) for mid in ids_before)
    # Prepending an older match shifts indices but preserves existing match IDs identically.
    ids_after = build_site._assign_match_ids([m_old, m1, m2, m2_dup])
    assert ids_after[1:] == ids_before

    compact_matches = [
        ["2026-01-01 00:00", "4v4", "gym", 2, 0, 1, [0], [1], 1, ids_before[0]],
        ["2026-01-01 00:05", "4v4", "gym", 0, 2, 0, [0], [1], 0, ids_before[1]],
        ["2026-01-01 00:10", "4v4", "gym", 0, 2, 0, [0], [1], 0, ids_before[2]],
    ]
    bundle = {
        "meta": {"generated_utc": "2026-01-01 00:15 UTC", "mmr_matches": 3, "mmr_players": 2, "pbp_rallies": 0, "pbp_contacts": 0, "box_matches": 0},
        "mmr_players": [
            ["Alice", "…0001", 1510.0, 1510.0, 3, 1, 2, 50.0, None],
            ["Bob", "…0002", 1490.0, 1490.0, 3, 2, 1, 50.0, None],
        ],
        "matches": compact_matches,
        "match_grades": {},
    }
    root_dir = pathlib.Path(__file__).resolve().parent.parent
    out_html = tmp_path / "site" / "index.html"
    exp = gold_export.export_site(
        bundle, root_dir / "web", out_html,
        split=True, favicon_path=root_dir / "favicon.svg",
        player_buckets=2, match_buckets=2, recent_matches_n=1,
    )
    assert exp["match_ids_bytes"] > 0

    data_dir = out_html.parent / "data"
    summary = json.loads((data_dir / "summary.json").read_text(encoding="utf-8"))
    mids_doc = json.loads((data_dir / "match_ids.json").read_text(encoding="utf-8"))
    assert mids_doc["ver"] == summary["meta"]["data_ver"]
    assert mids_doc["ids"] == ids_before
    assert summary["recent_matches"][0][1][9] == ids_before[2]
    loaded_by_idx: dict[int, str] = {}
    for bi in range(2):
        b_doc = json.loads((data_dir / "matches" / f"b_{bi:02d}.json").read_text(encoding="utf-8"))
        for k, entry in b_doc["items"].items():
            loaded_by_idx[int(k)] = entry["m"][9]
    assert [loaded_by_idx[i] for i in range(3)] == ids_before

    html = out_html.read_text(encoding="utf-8")
    theme_pos = html.index('localStorage.getItem("jv_theme")')
    preload_pos = html.index('data/summary.json?v=')
    fonts_pos = html.index("fonts.googleapis.com/css2")
    assert theme_pos < fonts_pos
    assert preload_pos < fonts_pos


class CopyMockR2Client(MockR2Client):
    """MockR2Client subclass supporting server-side copy_object with CopySourceIfMatch."""

    def __init__(self, *, support_copy: bool = True) -> None:
        super().__init__()
        self.support_copy = support_copy
        self.ops: list[tuple[str, str, str | None]] = []
        self.on_copy: Any = None

    def copy_object(self, src_key: str, dst_key: str, *, if_match: str | None = None) -> bool:
        self.ops.append(("copy", f"{src_key}->{dst_key}", if_match))
        if self.on_copy is not None:
            self.on_copy(self, src_key, dst_key, if_match)
        if not self.support_copy:
            return False
        if src_key not in self.objects:
            raise KeyError(src_key)
        if if_match is not None and self.etags.get(src_key) != if_match:
            raise r2_sync.R2PreconditionError(
                f"Copy ETag mismatch for {src_key}: {self.etags.get(src_key)!r} != {if_match!r}"
            )
        self.objects[dst_key] = self.objects[src_key]
        self.etags[dst_key] = self.etags[src_key]
        return True

    def put_bytes(
        self,
        key: str,
        data: bytes,
        content_type: str = "application/octet-stream",
        *,
        if_match: str | None = None,
        if_none_match: str | None = None,
    ) -> str | None:
        self.ops.append(("put", key, if_match))
        return super().put_bytes(key, data, content_type, if_match=if_match, if_none_match=if_none_match)


def test_compact_copy_object_order_cas_and_fallback(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    zst = _seed_sqlite_bytes(tmp_path)
    monkeypatch.setattr(r2_sync, "create_r2_client", lambda b=None: client)

    # 1) copy_object enabled: prev copied BEFORE corpus overwritten, no fallback put to prev
    client = CopyMockR2Client(support_copy=True)
    client.put_bytes(corpus_db.CORPUS_R2_KEY, zst, "application/zstd")
    orig_etag = client.etags[corpus_db.CORPUS_R2_KEY]
    client.put_bytes("submissions/m2.zip", _make_profile_zip([_make_match("m2", 1736943600)]), "application/zip")
    staging = tmp_path / "st_copy"
    r2_sync.cmd_pull(argparse.Namespace(out_dir=staging, pbp_archive=staging / "pbp_archive.json.gz", bucket=None))
    client.ops.clear()

    # 412 mismatch on copy_object must abort before overwriting CORPUS_R2_KEY or CORPUS_PREV_R2_KEY
    def _copy_race(cl: CopyMockR2Client, src: str, _dst: str, if_match: str | None) -> None:
        if src == corpus_db.CORPUS_R2_KEY and if_match == orig_etag:
            cl.etags[src] = '"other_writer"'

    client.on_copy = _copy_race
    with pytest.raises(r2_sync.R2PreconditionError):
        r2_sync.cmd_compact(argparse.Namespace(staging_dir=staging, bucket=None, dry_run=False))
    assert corpus_db.CORPUS_PREV_R2_KEY not in client.objects
    assert not any(op == "put" and k == corpus_db.CORPUS_R2_KEY for op, k, _ in client.ops)

    client.on_copy = None
    client.etags[corpus_db.CORPUS_R2_KEY] = orig_etag
    client.ops.clear()
    r2_sync.cmd_compact(argparse.Namespace(staging_dir=staging, bucket=None, dry_run=False))
    copy_idx = next(
        i for i, (op, k, em) in enumerate(client.ops)
        if op == "copy" and k == f"{corpus_db.CORPUS_R2_KEY}->{corpus_db.CORPUS_PREV_R2_KEY}" and em == orig_etag
    )
    put_idx = next(
        i for i, (op, k, em) in enumerate(client.ops)
        if op == "put" and k == corpus_db.CORPUS_R2_KEY and em == orig_etag
    )
    assert copy_idx < put_idx
    assert not any(op == "put" and k == corpus_db.CORPUS_PREV_R2_KEY for op, k, _ in client.ops)
    assert client.objects[corpus_db.CORPUS_PREV_R2_KEY] == zst

    # 2) copy_object returns False: falls back to put_bytes(CORPUS_PREV_R2_KEY)
    client = CopyMockR2Client(support_copy=False)
    client.put_bytes(corpus_db.CORPUS_R2_KEY, zst, "application/zstd")
    client.put_bytes("submissions/m3.zip", _make_profile_zip([_make_match("m3", 1736944600)]), "application/zip")
    staging_fb = tmp_path / "st_fb"
    r2_sync.cmd_pull(argparse.Namespace(out_dir=staging_fb, pbp_archive=staging_fb / "pbp_archive.json.gz", bucket=None))
    client.ops.clear()
    r2_sync.cmd_compact(argparse.Namespace(staging_dir=staging_fb, bucket=None, dry_run=False))
    assert any(op == "copy" for op, _, _ in client.ops)
    assert any(op == "put" and k == corpus_db.CORPUS_PREV_R2_KEY for op, k, _ in client.ops)
    assert client.objects[corpus_db.CORPUS_PREV_R2_KEY] == zst


def test_validate_inbox_github_output_data_changed(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base_ts = 1736942400
    base_m = _make_match("m_base", base_ts, winner_home=True)
    seed_zst = _seed_sqlite_bytes(tmp_path, matches=[base_m])

    # Pre-warm VBR PBP cache meta so duplicate-only run isn't flagged stale.
    warm_db = tmp_path / "warm.sqlite"
    corpus_db.decompress_db_zst(seed_zst, warm_db)
    wc = corpus_db.init_db(warm_db)
    try:
        corpus_db.cache_vbr_pbp_rallies(wc, vacuum=False)
    finally:
        wc.close()
    warm_zst = corpus_db.compress_db_zst_checked(warm_db)

    def _run_case(name: str, bundle_bytes: bytes | None) -> tuple[str, dict[str, Any]]:
        cl = MockR2Client()
        cl.put_bytes(corpus_db.CORPUS_R2_KEY, warm_zst, "application/zstd")
        if bundle_bytes is not None:
            cl.put_bytes(f"submissions/{name}.zip", bundle_bytes, "application/zip")
        monkeypatch.setattr(r2_sync, "create_r2_client", lambda b=None: cl)
        st = tmp_path / f"st_{name}"
        r2_sync.cmd_pull(argparse.Namespace(out_dir=st, pbp_archive=st / "pbp_archive.json.gz", bucket=None))
        gh_out = st / "gh_out.txt"
        r2_sync.cmd_validate_inbox(
            argparse.Namespace(staging_dir=st, bucket=None, dry_run=False, github_output=gh_out)
        )
        pending_path = st / ".pending_inbox.json"
        pend = json.loads(pending_path.read_text(encoding="utf-8")) if pending_path.is_file() else {}
        return gh_out.read_text(encoding="utf-8").strip(), pend

    # Empty inbox -> data_changed=false
    out_empty, _ = _run_case("empty", None)
    assert out_empty == "data_changed=false"

    # Duplicate already-ingested match -> data_changed=false, validated_integrity_ok recorded
    out_dup, pend_dup = _run_case("dup", _make_profile_zip([base_m]))
    assert out_dup == "data_changed=false"
    assert pend_dup.get("validated_integrity_ok") is True
    assert pend_dup.get("validated_data_changed") is False

    # New match -> data_changed=true, validated_integrity_ok recorded
    out_match, pend_match = _run_case("new_match", _make_profile_zip([_make_match("m_fresh", base_ts + 600)]))
    assert out_match == "data_changed=true"
    assert pend_match.get("validated_integrity_ok") is True
    assert pend_match.get("validated_data_changed") is True

    # Existing match + new PBP session -> data_changed=true
    pbp_zip = _make_profile_zip([base_m], pbp_rallies=[_make_rally(1, "s_new_pbp", 99, "archive", ts=float(base_ts))])
    out_pbp, pend_pbp = _run_case("new_pbp", pbp_zip)
    assert out_pbp == "data_changed=true"
    assert pend_pbp.get("validated_integrity_ok") is True
    assert pend_pbp.get("validated_data_changed") is True


def test_compress_db_zst_checked_default_level_3(tmp_path: pathlib.Path) -> None:
    import inspect

    sig = inspect.signature(corpus_db._cc.compress_db_zst_checked)
    assert sig.parameters["level"].default == 3
    assert corpus_db.DEFAULT_ZSTD_LEVEL == 3
    assert corpus_db.DEFAULT_MAX_DECOMP_BYTES == 8 * 1024 * 1024 * 1024
    db_path = tmp_path / "rt.sqlite"
    zst_in = _seed_sqlite_bytes(tmp_path)
    corpus_db.decompress_db_zst(zst_in, db_path)
    zst_out = corpus_db.compress_db_zst_checked(db_path)
    zst_plain = corpus_db.compress_db_zst(db_path)
    raw_out = tmp_path / "rt_out.sqlite"
    raw_plain = tmp_path / "rt_plain.sqlite"
    corpus_db.decompress_db_zst(zst_out, raw_out)
    corpus_db.decompress_db_zst(zst_plain, raw_plain)
    expected_sha = hashlib.sha256(db_path.read_bytes()).digest()
    assert hashlib.sha256(raw_out.read_bytes()).digest() == expected_sha
    assert hashlib.sha256(raw_plain.read_bytes()).digest() == expected_sha
    not_db = tmp_path / "not_sqlite.bin"
    not_db.write_bytes(b"not a sqlite database")
    with pytest.raises(ValueError, match="non-SQLite"):
        corpus_db.compress_db_zst(not_db)
    with pytest.raises(ValueError, match="non-SQLite"):
        corpus_db.compress_db_zst_checked(not_db)


def test_schur_se_matches_exact_ground_truth_and_fallbacks() -> None:
    import numpy as np
    import fast_ml
    import schur_se

    rng = np.random.default_rng(42)
    # 1. Bradley-Terry Schur SE vs exact dense (S^T S + lam I)^-1 diagonal (including n_matches >= n_players)
    n_p, n_m, lam = 160, 180, 0.5
    rows, cols, vals = [], [], []
    # 30 active core players (6 slots/match) + 130 low-GP tail players (2 slots/match, avg ~2.8 gp)
    for mi in range(n_m):
        team_a = rng.choice(30, size=3, replace=False).tolist() + rng.choice(np.arange(30, n_p), size=1, replace=False).tolist()
        team_b = rng.choice(30, size=3, replace=False).tolist() + rng.choice(np.arange(30, n_p), size=1, replace=False).tolist()
        rw: dict[int, float] = {}
        for p in team_a:
            rw[p] = rw.get(p, 0.0) + 0.25
        for p in team_b:
            rw[p] = rw.get(p, 0.0) - 0.25
        for c, v in sorted(rw.items()):
            if abs(v) > 1e-12:
                rows.append(mi); cols.append(c); vals.append(v)
    x_mat = fast_ml.SparseMat(n_m, n_p, rows, cols, vals)
    sw = np.full(n_m, 0.48, dtype=np.float64)
    xw = fast_ml.SparseMat(n_m, n_p, x_mat.rows, x_mat.cols, x_mat.vals * sw[x_mat.rows])
    h_full = xw.gram_matrix()
    h_full[np.diag_indices(n_p)] += lam
    exact_bt = np.diag(np.linalg.inv(h_full))
    schur_bt = schur_se.bt_schur_cov_diag(x_mat, sw, lam, core_min_gp=4, min_players=50)
    assert schur_bt is not None
    scale = 400.0 / float(np.log(10.0))
    bt_se_err = np.abs(scale * np.sqrt(schur_bt) - scale * np.sqrt(exact_bt))
    assert float(bt_se_err.max()) < 0.8
    assert float(np.percentile(bt_se_err, 95)) < 0.3
    # Below min_players threshold returns None so exact fallback is used
    assert schur_se.bt_schur_cov_diag(x_mat, sw, lam, min_players=500) is None

    # 2. RAPM Schur SE vs exact dense np.linalg.solve diagonal
    n_obs, n_pr, alpha = 600, 120, 40.0
    n_cols = n_pr + 1
    xr = np.zeros((n_obs, n_cols), dtype=np.float64)
    for ri in range(n_obs):
        pa_i = rng.choice(25, size=2, replace=False).tolist() + rng.choice(np.arange(25, n_pr), size=2, replace=False).tolist()
        pb_i = rng.choice(25, size=2, replace=False).tolist() + rng.choice(np.arange(25, n_pr), size=2, replace=False).tolist()
        for p in pa_i:
            xr[ri, p] += 0.25
        for p in pb_i:
            xr[ri, p] -= 0.25
        xr[ri, n_pr] = 1.0 if (ri % 2 == 0) else -1.0
    gram = xr.T @ xr
    mu = xr.mean(axis=0)
    cand_idx = np.arange(25, dtype=np.int32)
    a_full = gram - n_obs * np.outer(mu, mu)
    a_full[np.diag_indices(n_cols)] += alpha
    exact_rapm = np.diag(np.linalg.inv(a_full))[:n_pr]
    schur_rapm = schur_se.rapm_schur_cov_diag(gram, mu, n_obs, n_pr, alpha, cand_idx, min_tail=20)
    assert schur_rapm is not None
    rel_err = np.abs(np.sqrt(schur_rapm[cand_idx]) - np.sqrt(exact_rapm[cand_idx])) / np.sqrt(exact_rapm[cand_idx])
    assert float(rel_err.max()) < 0.005
    assert schur_se.rapm_schur_cov_diag(gram, mu, n_obs, n_pr, alpha, cand_idx, min_tail=500) is None


def test_supporters_hash_validation_and_export(tmp_path: pathlib.Path) -> None:
    import hashlib
    import build_site as bs
    import gold_export as ge

    # Raw SteamID64 must fail loudly
    bad_file = tmp_path / "bad_supporters.json"
    bad_file.write_text(json.dumps({"sha256": ["76561198000000001"]}), encoding="utf-8")
    with pytest.raises(ValueError, match="SHA-256"):
        bs._load_supporter_hashes(bad_file)

    # Valid SHA-256 digest loads and matches SID:: key cleanly
    sid = "76561198000000001"
    digest = hashlib.sha256(sid.encode("utf-8")).hexdigest()
    good_file = tmp_path / "supporters.json"
    good_file.write_text(json.dumps({"sha256": [digest.upper()]}), encoding="utf-8")
    hashes = bs._load_supporter_hashes(good_file)
    assert hashes == {digest}
    assert bs._is_supporter_key(f"SID::{sid}", hashes) is True
    assert bs._is_supporter_key("SID::76561198000000002", hashes) is False
    assert bs._is_supporter_key("NAME::Alice", hashes) is False

    # Export passes supporters through and bumps data_ver when supporters change
    base_bundle = {
        "meta": {"generated_utc": "2026-01-01 00:15 UTC", "mmr_matches": 1, "mmr_players": 2, "pbp_rallies": 0, "pbp_contacts": 0, "box_matches": 0},
        "mmr_players": [["Alice", "…0001", 1520.0, 1510.0, 1, 1, 0, 12.0, None], ["Bob", "…0002", 1480.0, 1490.0, 1, 0, 1, 12.0, None]],
        "matches": [["2026-01-01 00:00", "4v4", "gym", 2, 0, 1, [0], [1], 1, "m0000000001"]],
        "pbp_players": [],
        "supporters": {"mmr": [], "pbp": []},
    }
    out_a = tmp_path / "site_a" / "index.html"
    out_b = tmp_path / "site_b" / "index.html"
    web_dir = pathlib.Path(__file__).resolve().parent.parent / "web"
    ge.export_site(base_bundle, web_dir, out_a, split=True, player_buckets=2, match_buckets=2)
    bundle_b = {**base_bundle, "supporters": {"mmr": [0], "pbp": []}}
    ge.export_site(bundle_b, web_dir, out_b, split=True, player_buckets=2, match_buckets=2)
    sum_a = json.loads((out_a.parent / "data" / "summary.json").read_text(encoding="utf-8"))
    sum_b = json.loads((out_b.parent / "data" / "summary.json").read_text(encoding="utf-8"))
    assert sum_a["supporters"] == {"mmr": [], "pbp": []}
    assert sum_b["supporters"] == {"mmr": [0], "pbp": []}
    assert sum_a["meta"]["data_ver"] != sum_b["meta"]["data_ver"]
    assert sid not in (out_b.parent / "data" / "summary.json").read_text(encoding="utf-8")


def test_blacklist_hash_validation_and_export(tmp_path: pathlib.Path) -> None:
    import hashlib
    import blacklist as bl
    import gold_export as ge

    # Raw SteamID64 must fail loudly in both sha256 and unlinked_names
    bad_sid = tmp_path / "bad_bl_sid.json"
    bad_sid.write_text(json.dumps({"entries": [{"sha256": "76561198000000001", "reason": "Cheating"}]}), encoding="utf-8")
    with pytest.raises(ValueError, match="SHA-256"):
        bl.load_blacklist(bad_sid)

    bad_nm = tmp_path / "bad_bl_nm.json"
    bad_nm.write_text(json.dumps({"entries": [{"unlinked_names": ["76561198000000001"], "reason": "Cheating"}]}), encoding="utf-8")
    with pytest.raises(ValueError, match="raw SteamID"):
        bl.load_blacklist(bad_nm)

    # Valid entry matches hashed SID:: and exact NAME:: only (never another SID::)
    sid = "76561198000004414"
    digest = hashlib.sha256(sid.encode("utf-8")).hexdigest()
    good_file = tmp_path / "blacklist.json"
    good_file.write_text(
        json.dumps({"entries": [{"sha256": digest.upper(), "unlinked_names": ["L"], "reason": "Cheating"}]}),
        encoding="utf-8",
    )
    mmr_objs = [
        {"key": f"SID::{sid}"},
        {"key": "NAME::L"},
        {"key": "SID::76561198000003062"},
        {"key": "NAME::Other"},
    ]
    pbp_rows = [{"key": "NAME::L"}, {"key": "SID::76561198000003062"}, {"key": f"SID::{sid}"}]
    exported = bl.build_blacklist_export(mmr_objs, pbp_rows, path=good_file)
    assert exported == {"mmr": [[0, "Cheating"], [1, "Cheating"]], "pbp": [[0, "Cheating"], [2, "Cheating"]]}

    # Repo data/blacklist.json loads cleanly and covers unlinked L
    repo_sids, repo_names = bl.load_blacklist()
    assert len(repo_sids) >= 1
    assert repo_names.get("L") == "Cheating"

    # Gold export passes blacklist through, bumps data_ver, and never leaks raw SteamID64
    base_bundle = {
        "meta": {"generated_utc": "2026-01-01 00:15 UTC", "mmr_matches": 1, "mmr_players": 2, "pbp_rallies": 0, "pbp_contacts": 0, "box_matches": 0},
        "mmr_players": [["L", "…4414", 1708.6, 1630.1, 38, 22, 16, 176.0, None], ["Bob", "…0002", 1480.0, 1490.0, 1, 0, 1, 12.0, None]],
        "matches": [["2026-01-01 00:00", "4v4", "gym", 2, 0, 1, [0], [1], 1, "m0000000001"]],
        "pbp_players": [],
        "blacklist": {"mmr": [], "pbp": []},
    }
    out_a = tmp_path / "bl_a" / "index.html"
    out_b = tmp_path / "bl_b" / "index.html"
    web_dir = pathlib.Path(__file__).resolve().parent.parent / "web"
    ge.export_site(base_bundle, web_dir, out_a, split=True, player_buckets=2, match_buckets=2)
    ge.export_site({**base_bundle, "blacklist": {"mmr": [[0, "Cheating"]], "pbp": []}}, web_dir, out_b, split=True, player_buckets=2, match_buckets=2)
    sum_a = json.loads((out_a.parent / "data" / "summary.json").read_text(encoding="utf-8"))
    sum_b = json.loads((out_b.parent / "data" / "summary.json").read_text(encoding="utf-8"))
    assert sum_a["blacklist"] == {"mmr": [], "pbp": []}
    assert sum_b["blacklist"] == {"mmr": [[0, "Cheating"]], "pbp": []}
    assert sum_a["meta"]["data_ver"] != sum_b["meta"]["data_ver"]
    assert sid not in (out_b.parent / "data" / "summary.json").read_text(encoding="utf-8")


def test_contributors_threshold_and_sid4_collision_guard(tmp_path: pathlib.Path) -> None:
    import extra_metrics as em
    import gold_export as ge

    uploads = [
        {"name": "Cinshay", "sid4": "…9447", "at": f"2026-12-{(i % 28) + 1:02d}T12:00:00Z"}
        for i in range(15)
    ] + [
        {"name": "Almost", "sid4": "…1111", "at": f"2026-12-{(i % 28) + 1:02d}T12:00:00Z"}
        for i in range(14)
    ]
    mmr_objs = [
        {"name": "Cinshay", "sid4": "…9447"},
        {"name": "rockyroad", "sid4": "…9447"},  # same sid4, different name
        {"name": "Almost", "sid4": "…1111"},
    ]
    pbp_rows = [
        {"name": "cinshay", "sid4": "…9447"},  # case-insensitive match
        {"name": "Toxic Ronaldo", "sid4": "…9447"},
    ]
    res = em.compute_contributors(uploads, mmr_objs, pbp_rows, min_uploads=15)
    assert res == {"mmr": [[0, 15]], "pbp": [[0, 15]]}

    base_bundle = {
        "meta": {"generated_utc": "2026-01-01 00:15 UTC", "mmr_matches": 1, "mmr_players": 2, "pbp_rallies": 0, "pbp_contacts": 0, "box_matches": 0},
        "mmr_players": [["Alice", "…0001", 1520.0, 1510.0, 1, 1, 0, 12.0, None], ["Bob", "…0002", 1480.0, 1490.0, 1, 0, 1, 12.0, None]],
        "matches": [["2026-01-01 00:00", "4v4", "gym", 2, 0, 1, [0], [1], 1, "m0000000001"]],
        "pbp_players": [],
        "contributors": {"mmr": [], "pbp": []},
    }
    web_dir = pathlib.Path(__file__).resolve().parent.parent / "web"
    out_a = tmp_path / "con_a" / "index.html"
    out_b = tmp_path / "con_b" / "index.html"
    ge.export_site(base_bundle, web_dir, out_a, split=True, player_buckets=2, match_buckets=2)
    ge.export_site({**base_bundle, "contributors": {"mmr": [[0, 15]], "pbp": []}}, web_dir, out_b, split=True, player_buckets=2, match_buckets=2)
    sum_a = json.loads((out_a.parent / "data" / "summary.json").read_text(encoding="utf-8"))
    sum_b = json.loads((out_b.parent / "data" / "summary.json").read_text(encoding="utf-8"))
    assert sum_a["contributors"] == {"mmr": [], "pbp": []}
    assert sum_b["contributors"] == {"mmr": [[0, 15]], "pbp": []}
    assert sum_a["meta"]["data_ver"] != sum_b["meta"]["data_ver"]


def test_supporter_cli_resolution_and_roundtrip(tmp_path: pathlib.Path) -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "supporter_cli", pathlib.Path(__file__).resolve().parent.parent / "scripts" / "supporter.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    sid = "76561198060265728"
    assert mod.resolve_steamid64(sid)[0] == sid
    assert mod.resolve_steamid64(f"https://steamcommunity.com/profiles/{sid}/")[0] == sid
    assert mod.resolve_steamid64("100000000")[0] == sid
    xml_stub = f"<profile><steamID64>{sid}</steamID64></profile>".encode("utf-8")
    assert mod.resolve_steamid64("https://steamcommunity.com/id/testplayer/", fetch_vanity=lambda _: xml_stub)[0] == sid

    with pytest.raises(ValueError):
        mod.resolve_steamid64("not-a-valid-steam-id")

    sup_path = tmp_path / "supporters.json"
    changed, _ = mod.update_supporter("add", "100000000", path=sup_path)
    assert changed is True
    assert sid not in sup_path.read_text(encoding="utf-8")
    changed_again, _ = mod.update_supporter("add", f"https://steamcommunity.com/profiles/{sid}", path=sup_path)
    assert changed_again is False
    removed, _ = mod.update_supporter("remove", sid, path=sup_path)
    assert removed is True
    assert json.loads(sup_path.read_text(encoding="utf-8"))["sha256"] == []


def _mk_vbr_pbp_replay(
    fn: str,
    mt_ts: float,
    seed: int,
    hs: int,
    aws: int,
    hsc: int,
    asc: int,
    dur: float,
    n_pts: int,
    *,
    stw: int = 2,
) -> dict[str, Any]:
    names = ["Alice", "Bob", "Cara", "Dan", "Eve", "Finn", "Gina", "Hank"]
    slots = [{"name": nm, "side": 1 if i < 4 else -1, "is_bot": False} for i, nm in enumerate(names)]
    evs: list[dict[str, Any]] = []
    for pi in range(n_pts):
        t0 = 10.0 + pi * 8.0
        w = 1 if pi % 2 == 0 else -1
        evs.append({"t": t0, "k": "combo", "d": {"slot": 0 if w == 1 else 4, "n": 1, "p": [0.0, 2.0, 0.0]}})
        evs.append({"t": t0 + 0.5, "k": "burst", "d": {"slot": 0 if w == 1 else 4, "d": [0.0, 3.0, -5.0]}})
        evs.append({"t": t0 + 1.5, "k": "point", "d": {"w": w, "h": pi + 1 if w == 1 else pi, "a": pi if w == 1 else pi + 1, "set": hs + aws, "r": ""}})
    mt_iso = dt.datetime.fromtimestamp(mt_ts, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "file": fn,
        "mtime_utc": mt_iso,
        "meta": {
            "online": True, "home_sets": hs, "away_sets": aws, "sets_to_win": stw,
            "home_score": hsc, "away_score": asc, "team_size": 4, "stage": "grass",
            "match_seed": seed, "duration": dur, "set_points": 14,
        },
        "slots": slots,
        "events": evs,
    }


def test_rematch_seed_clustering_and_v8_to_v9_migration(tmp_path: pathlib.Path) -> None:
    import extra_metrics as em
    import ingest as ing
    import pbp_arrays as pa
    import pbp_ingest

    base_ts = 1798000000.0
    rematch_seed = 777001
    single_seed = 777002
    g1_a = _mk_vbr_pbp_replay("g1a.vbr", base_ts, rematch_seed, 2, 0, 14, 7, 420.0, 4)
    g1_b = _mk_vbr_pbp_replay("g1b.vbr", base_ts + 150.0, rematch_seed, 2, 0, 14, 7, 420.5, 4)  # skewed dup
    g1_tz = _mk_vbr_pbp_replay("g1a.vbr", base_ts + 32400.0, rematch_seed, 2, 0, 14, 7, 420.0, 4)  # timezone-shifted copy
    g1_lj = _mk_vbr_pbp_replay("g1lj.vbr", base_ts + 2.0, rematch_seed, 2, 0, 14, 7, 5.7, 1)  # match-point late-joiner
    g1_el = _mk_vbr_pbp_replay("g1el.vbr", base_ts - 180.0, rematch_seed, 1, 0, 8, 5, 240.0, 2)  # early leave
    g2 = _mk_vbr_pbp_replay("g2.vbr", base_ts + 600.0, rematch_seed, 0, 2, 9, 14, 510.0, 5)  # genuine rematch
    s1 = _mk_vbr_pbp_replay("s1.vbr", base_ts + 1200.0, single_seed, 2, 0, 14, 10, 400.0, 3)

    zp = tmp_path / "batch.zip"
    with zipfile.ZipFile(zp, "w") as zf:
        zf.writestr("replays/vbr_replays.json", json.dumps([g1_a, g1_b, g1_tz, g1_lj, g1_el, g2, s1]))

    db_path = tmp_path / corpus_db.CORPUS_DB_FILENAME
    conn = corpus_db.init_db(db_path)
    try:
        corpus_db.ingest_bundle(conn, zp, vacuum=False)
        # Seed a legacy v8 cache meta so single_seed migrates without reconstruction while rematch_seed splits.
        single_ev = len(s1["events"])
        rem_ev = len(g2["events"])
        v8_map = corpus_db._cc.vbr_max_rich_by_seed(conn)
        with conn:
            conn.execute("DELETE FROM pbp_rallies")
            conn.execute("DELETE FROM pbp_sessions")
            corpus_db._upsert_pbp_session(conn, f"seed:{single_seed}", "vbr", [{"session": "s1.vbr#777002", "rally_id": "s1#1", "seed": single_seed, "ts": base_ts + 1200.0, "src": "vbr"}])
            conn.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                (
                    corpus_db.VBR_PBP_CACHE_META_KEY,
                    json.dumps({
                        "ver": corpus_db.VBR_PBP_CACHE_V8,
                        "seeds": {str(single_seed): single_ev, str(rematch_seed): rem_ev},
                        "rich": {str(single_seed): list(v8_map[single_seed]), str(rematch_seed): list(v8_map[rematch_seed])},
                    }),
                ),
            )
        prev_counts = corpus_db.get_counts(conn)
        cached_v8 = corpus_db._cc.get_cached_vbr_pbp_seeds_conn(conn)
        assert single_seed in cached_v8 and rematch_seed not in cached_v8

        res1 = corpus_db.cache_vbr_pbp_rallies(conn, vacuum=False)
        assert res1["seeds_checked"] == 1  # only rematch_seed reconstructed
        rem_keys = [
            r[0] for r in conn.execute("SELECT session_key FROM pbp_sessions WHERE session_key LIKE ?", (f"seed:{rematch_seed}%",))
        ]
        assert len(rem_keys) == 2
        corpus_db.verify_monotonic(prev_counts, corpus_db.get_counts(conn))

        res2 = corpus_db.cache_vbr_pbp_rallies(conn, vacuum=False)
        assert res2["seeds_checked"] == 0

        # Verify _merge_rallies_by_session and match_sessions_to_matches keep both rematch games distinct.
        all_rs = corpus_db.iter_sqlite_pbp_rallies(db_path)
        rem_rs = [r for r in all_rs if r.get("seed") == rematch_seed]
        merged_rs = pbp_ingest._merge_rallies_by_session(rem_rs[:2], rem_rs)
        assert len({r["session"] for r in merged_rs}) == 2
        names = ["Alice", "Bob", "Cara", "Dan", "Eve", "Finn", "Gina", "Hank"]
        ta = [f"NAME::{n}" for n in names[:4]]
        tb = [f"NAME::{n}" for n in names[4:]]
        matches = [
            ing.MatchRecord("vbr", "m1", base_ts, "4v4", "grass", ta, tb, "A", 2, 0, seed=rematch_seed),
            ing.MatchRecord("vbr", "m2", base_ts + 600.0, "4v4", "grass", ta, tb, "B", 0, 2, seed=rematch_seed),
        ]
        m2s = em.match_sessions_to_matches(matches, pa.pack_rallies(merged_rs))
        assert set(m2s.keys()) == {0, 1} and len(set(m2s.values())) == 2
    finally:
        conn.close()


def test_profile_dedup_team_switch_clock_skew_and_vbr_incomplete() -> None:
    import ingest as ing

    base_ts = 1798000000
    def _pl(name: str, sid: str, side: int, pts: int) -> dict[str, Any]:
        return {"name": name, "sid": sid, "side": side, "pts": pts, "spk": pts, "blk": 0, "rcv": 1, "set": 0, "ast": 0, "ace": 0, "dig": 1}

    def _pm(tok: str, ts: int, players: list[dict[str, Any]], scores: list[list[int]]) -> dict[str, Any]:
        return {
            "match_token": tok, "ts": ts, "online": True, "mode": "4v4", "stage": "grass",
            "home_sets": 2, "away_sets": 0, "set_scores": scores, "players": players,
        }

    p_switch_a = _pm(
        "sw1", base_ts,
        [_pl("Alice", "76561198000000011", 1, 5), _pl("Bob (CPU)", "76561198000000012", 1, 1), _pl("Bob", "76561198000000012", -1, 4), _pl("Cara", "76561198000000013", -1, 3)],
        [[14, 10], [14, 8]],
    )
    p_switch_b = _pm(
        "sw2", base_ts + 1,
        [_pl("Alice", "76561198000000011", 1, 5), _pl("Bob (CPU)", "76561198000000012", 1, 1), _pl("Bob", "76561198000000012", -1, 4), _pl("Cara", "76561198000000013", -1, 3)],
        [[14, 10], [14, 8]],
    )
    p_skew_dup = _pm(
        "sk1", base_ts + 135,
        [_pl("Alice", "76561198000000011", 1, 5), _pl("Bob (CPU)", "76561198000000012", 1, 1), _pl("Bob", "76561198000000012", -1, 4), _pl("Cara", "76561198000000013", -1, 3)],
        [[14, 10], [14, 8]],
    )
    p_rematch = _pm(
        "rm1", base_ts + 197,
        [_pl("Alice", "76561198000000011", 1, 2), _pl("Bob", "76561198000000012", -1, 7), _pl("Cara", "76561198000000013", -1, 6)],
        [[14, 12], [14, 11]],
    )
    blobs = [("p.json", {"profiles": [{"match_history": [p_switch_a, p_switch_b, p_skew_dup, p_rematch]}]})]
    sl, _, n2s = ing.build_identity_maps(blobs)
    deduped = ing._collect_raw_matches_by_token(blobs, sl, n2s)
    assert len(deduped) == 2

    # Incomplete early-leave replay (0-1 when sets_to_win=2) must be skipped.
    early = _mk_vbr_pbp_replay("early.vbr", float(base_ts), 555001, 0, 1, 5, 9, 250.0, 2, stw=2)
    rec, status = ing.match_from_vbr_parsed("early.vbr", float(base_ts), early["meta"], early["slots"], early["events"], sl, n2s)
    assert rec is None and status == "skipped_incomplete_or_tie"


def test_min_match_rallies_gate_and_sliced_snapped_rallies() -> None:
    import numpy as np
    import build_site as bs
    import extra_metrics as em
    import ingest as ing
    import pbp_arrays as pa

    base_ts = 1798000000.0
    names = ["Alice", "Bob", "Cara", "Dan", "Eve", "Finn", "Gina", "Hank"]
    ta = [f"NAME::{n}" for n in names[:4]]
    tb = [f"NAME::{n}" for n in names[4:]]

    # 1. Profile MatchRecord tracks set_scores rally totals; missing scores stay None (allowed).
    def _pl(i: int, side: int) -> dict[str, Any]:
        return {"name": names[i], "sid": f"765611980000000{i + 10}", "side": side, "pts": 2, "spk": 2, "blk": 0, "rcv": 1, "set": 1, "ast": 1, "ace": 0, "dig": 1}

    pls = [_pl(i, 1 if i < 4 else -1) for i in range(8)]
    p_short = {"match_token": "ps", "ts": base_ts, "online": True, "mode": "4v4", "stage": "grass", "my_name": "Alice", "home_sets": 0, "away_sets": 2, "my_sets": 2, "their_sets": 0, "set_scores": [[5, 1], [5, 1]], "players": pls}
    p_full = {"match_token": "pf", "ts": base_ts + 600, "online": True, "mode": "4v4", "stage": "grass", "my_name": "Alice", "home_sets": 0, "away_sets": 2, "my_sets": 2, "their_sets": 0, "set_scores": [[15, 10], [15, 12]], "players": pls}
    p_blank = {"match_token": "pb", "ts": base_ts + 1200, "online": True, "mode": "4v4", "stage": "grass", "my_name": "Alice", "home_sets": 2, "away_sets": 1, "my_sets": 2, "their_sets": 1, "set_scores": [], "my_score": 0, "their_score": 0, "players": pls}
    blobs = [("p.json", {"profiles": [{"match_history": [p_short, p_full, p_blank]}]})]
    sl, _, n2s = ing.build_identity_maps(blobs)
    precs, _ = ing.load_profile_matches(blobs, sl, n2s)
    by_tok = {r.source_id: r for r in precs}
    assert by_tok["ps"].rally_count == 12 and not bs._meets_min_match_rallies(by_tok["ps"])
    assert by_tok["pf"].rally_count == 52 and bs._meets_min_match_rallies(by_tok["pf"])
    assert by_tok["pb"].rally_count is None and bs._meets_min_match_rallies(by_tok["pb"])

    # 2. VBR MatchRecord records observed point count; <15-pt late joins are gated for VBR-only MMR.
    v_short = _mk_vbr_pbp_replay("vs.vbr", base_ts, 888001, 2, 0, 14, 10, 60.0, 14)
    v_full = _mk_vbr_pbp_replay("vf.vbr", base_ts + 600, 888002, 2, 1, 14, 10, 420.0, 15)
    r_vs, st_vs = ing.match_from_vbr_parsed("vs.vbr", base_ts, v_short["meta"], v_short["slots"], v_short["events"], sl, n2s)
    r_vf, st_vf = ing.match_from_vbr_parsed("vf.vbr", base_ts + 600, v_full["meta"], v_full["slots"], v_full["events"], sl, n2s)
    assert st_vs == "kept" and r_vs is not None and r_vs.rally_count == 14 and not bs._meets_min_match_rallies(r_vs)
    assert st_vf == "kept" and r_vf is not None and r_vf.rally_count == 15 and bs._meets_min_match_rallies(r_vf)

    # 3. Packed session filter drops <15R sessions, remaps snapped_rallies indices, and gates match recaps.
    def _mk_rallies(sess: str, seed: int, ts: float, n: int) -> list[dict[str, Any]]:
        return [
            {
                "rally_id": f"{sess}#{i + 1}", "session": sess, "seed": seed, "ts": ts + i, "mode": "4v4",
                "team_pos": ta, "team_neg": tb, "winner_side": 1 if i % 2 == 0 else -1, "reason": "", "src": "vbr",
                "contacts": [{"side": 1, "kind": "serve", "touch_no": 1, "power": 0.6, "is_float": False, "key": ta[0], "name": "Alice"}],
            }
            for i in range(n)
        ]

    rs_all = _mk_rallies("short.vbr#1", 1, base_ts, 6) + _mk_rallies("full.vbr#2", 2, base_ts + 600, 16)
    packed = pa.pack_rallies(rs_all)
    packed.r_seed = np.array([r["seed"] for r in rs_all], dtype=np.int64)
    packed.r_orig_idx = np.array([int(r["rally_id"].split("#")[-1]) for r in rs_all], dtype=np.int32)
    packed.snapped_rallies = {2: rs_all[2], 10: rs_all[10], 21: rs_all[21]}
    m_pair = [
        ing.MatchRecord("vbr", "m_short", base_ts, "4v4", "grass", ta, tb, "A", 2, 0, seed=1, rally_count=6),
        ing.MatchRecord("vbr", "m_full", base_ts + 600, "4v4", "grass", ta, tb, "A", 2, 0, seed=2, rally_count=16),
    ]
    assert set(em.match_sessions_to_matches(m_pair, packed, min_rallies=bs.MIN_MATCH_RALLIES).keys()) == {1}

    filt = bs._filter_min_session_rallies_packed(packed)
    assert filt is not None and filt.n_r == 16 and filt.sess_names == ["full.vbr#2"]
    assert list(filt.r_seed) == [2] * 16 and list(filt.r_orig_idx) == list(range(1, 17))
    assert set(filt.snapped_rallies.keys()) == {4, 15}
    assert filt.snapped_rallies[4]["rally_id"] == "full.vbr#2#5"
    assert filt.snapped_rallies[15]["rally_id"] == "full.vbr#2#16"
