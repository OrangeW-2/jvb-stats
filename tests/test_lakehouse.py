"""Lakehouse tests for corpus_db, bronze_archive, and r2_sync."""

from __future__ import annotations

import argparse
import datetime as dt
import gzip
import hashlib
import io
import json
import pathlib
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

    client.put_bytes("submissions/u1/dup.zip", bad_bytes_1, "application/zip")
    client.put_bytes("submissions/u2/dup.zip", bad_bytes_2, "application/zip")
    client.put_bytes("submissions/b_forged.zip", forged_zip, "application/zip")
    client.put_bytes("submissions/c_valid.zip", valid_zip, "application/zip")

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
