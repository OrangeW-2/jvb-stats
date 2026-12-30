"""Hot/Cold Silver SQLite split: keep hot working corpus (~100 MB) separate from monthly cold shards.

Hot DB (`corpus/jvb_hot.sqlite.zst`):
  - Full `profile_matches`, `pbp_sessions`, `vbr_derived`, `corpus_cache` (`pbp_packed_v1`,
    `diag_cache_v1`, `warm_weights_v1`), `recent_uploads`, `ingested_bundles`, `meta`.
  - Full `vbr_replays` metadata + `match_events_json` + richness columns (`event_count`,
    `coord_count`, `has_spatial`, `meta_json`, `slots_json`), with archived `events_json`
    set to `'[]'` and `snaps_json` set to `NULL` so table scans never traverse overflow pages.
  - Empty `pbp_rallies` for archived sessions (all allowed rallies live in `pbp_packed_v1`).

Cold Monthly Shards (`corpus/vbr_cold/YYYY-MM.sqlite.zst`):
  - Immutable/append-only SQLite shards holding full raw `vbr_cold_payloads(replay_key,
    mtime_utc, events_json, snaps_json)` and `pbp_cold_rallies(session_key, rally_idx,
    rally_json)` so full historical raw replays and PBP JSON remain 100% recoverable.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import pathlib
import sqlite3
import tempfile
import time
from typing import Any

import corpus_db
import pbp_packed_io

CORPUS_HOT_R2_KEY = "corpus/jvb_hot.sqlite.zst"
CORPUS_HOT_PREV_R2_KEY = "corpus/jvb_hot.sqlite.prev.zst"
COLD_PREFIX = "corpus/vbr_cold/"

_COLD_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS vbr_cold_payloads (
    replay_key TEXT PRIMARY KEY,
    mtime_utc TEXT NOT NULL,
    events_json TEXT NOT NULL,
    snaps_json TEXT
);
CREATE TABLE IF NOT EXISTS pbp_cold_rallies (
    session_key TEXT NOT NULL,
    rally_idx INTEGER NOT NULL,
    rally_json TEXT NOT NULL,
    PRIMARY KEY (session_key, rally_idx)
);
"""


def is_hot_db(conn: sqlite3.Connection) -> bool:
    row = conn.execute("SELECT value FROM meta WHERE key = 'corpus_tier'").fetchone()
    return row is not None and str(row[0]) == "hot"


def _month_from_iso(s: str | None) -> str:
    txt = str(s or "").strip()
    if len(txt) >= 7 and txt[4] == "-" and txt[:4].isdigit() and txt[5:7].isdigit():
        return txt[:7]
    return "unknown"


def _month_from_ts(ts: Any) -> str:
    try:
        v = float(ts)
        if v > 1_000_000_000.0:
            return dt.datetime.fromtimestamp(v, tz=dt.timezone.utc).strftime("%Y-%m")
    except (TypeError, ValueError, OSError):
        pass
    return "unknown"


def _init_cold_shard(path: pathlib.Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA journal_mode = DELETE")
    conn.execute("PRAGMA synchronous = OFF")
    conn.execute("PRAGMA temp_store = MEMORY")
    conn.executescript(_COLD_SCHEMA_SQL)
    conn.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('schema_version', '1')")
    return conn


def _read_packed_sess_sigs(blob: bytes) -> dict[str, list[int]]:
    import struct
    import zstandard as zstd

    dctx = zstd.ZstdDecompressor()
    with dctx.stream_reader(blob) as reader:
        prefix = reader.read(12)
        if len(prefix) < 12 or not prefix.startswith(pbp_packed_io._PACK_MAGIC):
            raise ValueError("Invalid pbp_packed_v1 magic header")
        hdr_len = struct.unpack("<I", prefix[8:12])[0]
        buf = bytearray()
        while len(buf) < hdr_len:
            chunk = reader.read(hdr_len - len(buf))
            if not chunk:
                raise ValueError("Truncated pbp_packed_v1 header")
            buf.extend(chunk)
    hdr = json.loads(buf.decode("utf-8"))
    if hdr.get("ver") != pbp_packed_io._PACK_VER:
        raise ValueError(f"Unsupported pbp_packed version: {hdr.get('ver')!r}")
    return dict(hdr.get("sess_sigs") or {})


def _sync_packed_before_strip(conn: sqlite3.Connection, strip_sks: set[str]) -> None:
    """Ensure every session in `strip_sks` is packed in `pbp_packed_v1` before deleting `pbp_rallies`."""
    if not strip_sks:
        return
    row = conn.execute(
        "SELECT blob FROM corpus_cache WHERE key = ?", (pbp_packed_io._PACK_VER,)
    ).fetchone()
    if row is None:
        raise RuntimeError("Missing corpus_cache['pbp_packed_v1'] before stripping pbp_rallies")
    blob = bytes(row[0])
    old_sigs = _read_packed_sess_sigs(blob)
    cur_sigs = {
        str(sk): [int(rc or 0), int(ac) if ac is not None else -1, int(bk) if bk is not None else -1]
        for sk, rc, ac, bk in conn.execute(
            "SELECT session_key, rally_count, allowed_count, block_ok FROM pbp_sessions"
        ).fetchall()
    }
    stale = sorted(sk for sk in strip_sks if sk in cur_sigs and old_sigs.get(sk) != cur_sigs[sk])
    if not stale:
        return
    p_cand, hdr = pbp_packed_io.deserialize_packed_pbp(blob)
    old_sigs = dict(hdr.get("sess_sigs") or {})
    old_sk_by_nm = dict(hdr.get("sess_key_by_name") or {})
    drop_sks = set(stale)
    drop_nms = {nm for nm, sk in old_sk_by_nm.items() if sk in drop_sks}
    sess_key_by_name = {nm: sk for nm, sk in old_sk_by_nm.items() if sk not in drop_sks}
    derived_by_seed, _ = pbp_packed_io._load_vbr_derived_map(conn)
    hdr_derived_sig = str(hdr.get("derived_sig") or "")
    add_rs: list[dict[str, Any]] = []
    seen_rc: dict[str, int] = {}
    for off in range(0, len(stale), pbp_packed_io._SQL_CHUNK):
        ch = stale[off : off + pbp_packed_io._SQL_CHUNK]
        ph = ",".join("?" * len(ch))
        for sk, rj in conn.execute(
            f"SELECT session_key, rally_json FROM pbp_rallies WHERE session_key IN ({ph}) ORDER BY session_key, rally_idx",
            ch,
        ).fetchall():
            sk_s = str(sk)
            seen_rc[sk_s] = seen_rc.get(sk_s, 0) + 1
            r = json.loads(rj)
            if pbp_packed_io._is_allowed_rally(r):
                add_rs.append(r)
                sess_key_by_name[str(r["session"])] = sk_s
    miss = [sk for sk in stale if cur_sigs[sk][0] > 0 and seen_rc.get(sk, 0) != cur_sigs[sk][0]]
    if miss:
        raise RuntimeError(
            f"Refusing to strip pbp_rallies: {len(miss)} session(s) missing/incomplete for pbp_packed_v1 (e.g. {miss[:5]})"
        )
    add_rs.sort(key=lambda r: (float(r["ts"]), str(r["session"]), pbp_packed_io._rid_num(str(r["rally_id"]))))
    add_p = pbp_packed_io._pack_rallies_for_cache(add_rs, derived_by_seed) if add_rs else None
    p_upd = pbp_packed_io._merge_packed_delta(p_cand, drop_nms, add_p)
    for sk in stale:
        old_sigs[sk] = cur_sigs[sk]
    new_blob = pbp_packed_io.serialize_packed_pbp(p_upd, old_sigs, sess_key_by_name, hdr_derived_sig)
    meta_j = pbp_packed_io._dumps({"n_r": p_upd.n_r, "n_c": p_upd.n_c, "n_sess": len(old_sigs), "updated_utc": corpus_db._utc_now_iso()})
    conn.execute(
        "INSERT OR REPLACE INTO corpus_cache (key, ver, meta_json, blob) VALUES (?, ?, ?, ?)",
        (pbp_packed_io._PACK_VER, pbp_packed_io._PACK_VER, meta_j, sqlite3.Binary(new_blob)),
    )
    conn.commit()
    still_bad = [sk for sk in strip_sks if sk in cur_sigs and old_sigs.get(sk) != cur_sigs[sk]]
    if still_bad:
        raise RuntimeError(f"Refusing to strip pbp_rallies: pbp_packed_v1 still stale for {still_bad[:5]}")


def archive_and_strip_to_hot(
    client: Any,
    conn: sqlite3.Connection,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Archive non-empty `vbr_replays` payloads and `pbp_rallies` to monthly Cold shards, then strip Hot DB."""
    t0 = time.perf_counter()
    pbp_packed_io.ensure_cache_tables(conn)
    pbp_packed_io.backfill_vbr_derived(conn)

    # Ensure pbp_packed_v1 exists and covers all current pbp_sessions before stripping pbp_rallies.
    has_packed = conn.execute(
        "SELECT 1 FROM corpus_cache WHERE key = ?", (pbp_packed_io._PACK_VER,)
    ).fetchone()
    if has_packed is None:
        pbp_packed_io.build_packed_cache_on_conn(conn)
        has_packed = conn.execute(
            "SELECT 1 FROM corpus_cache WHERE key = ?", (pbp_packed_io._PACK_VER,)
        ).fetchone()
        if has_packed is None:
            raise RuntimeError("Refusing to strip pbp_rallies into Hot DB without corpus_cache['pbp_packed_v1']")

    # 1. Identify VBR replays with unstripped events_json or snaps_json.
    vbr_todo = conn.execute(
        "SELECT replay_key, mtime_utc FROM vbr_replays "
        "WHERE (events_json IS NOT NULL AND events_json != '[]') OR snaps_json IS NOT NULL"
    ).fetchall()
    vbr_by_month: dict[str, list[str]] = {}
    for rk, mt_u in vbr_todo:
        vbr_by_month.setdefault(_month_from_iso(mt_u), []).append(str(rk))

    # 2. Identify pbp_rallies sessions still present in Hot staging table.
    pbp_sess_todo = conn.execute(
        "SELECT session_key, json_extract(rally_json, '$.ts') FROM pbp_rallies WHERE rally_idx = 0"
    ).fetchall()
    pbp_by_month: dict[str, list[str]] = {}
    seen_pbp_sk: set[str] = set()
    for sk, ts0 in pbp_sess_todo:
        s_str = str(sk)
        seen_pbp_sk.add(s_str)
        pbp_by_month.setdefault(_month_from_ts(ts0), []).append(s_str)
    # Catch any pbp_rallies whose minimum rally_idx > 0.
    extra_sks = [
        str(r[0]) for r in conn.execute("SELECT DISTINCT session_key FROM pbp_rallies").fetchall()
        if str(r[0]) not in seen_pbp_sk
    ]
    if extra_sks:
        pbp_by_month.setdefault("unknown", []).extend(extra_sks)
    strip_sks = {sk for sks in pbp_by_month.values() for sk in sks}
    if strip_sks:
        _sync_packed_before_strip(conn, strip_sks)

    months = sorted(set(vbr_by_month) | set(pbp_by_month))
    shards_uploaded = 0
    vbr_archived = 0
    pbp_sess_archived = 0

    if months and not dry_run:
        ts_tag = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        with tempfile.TemporaryDirectory() as td:
            td_path = pathlib.Path(td)
            for ym in months:
                shard_path = td_path / f"{ym}.sqlite"
                sconn = _init_cold_shard(shard_path)
                try:
                    rks = vbr_by_month.get(ym) or []
                    for off in range(0, len(rks), 200):
                        ch = rks[off : off + 200]
                        ph = ",".join("?" * len(ch))
                        rows = conn.execute(
                            f"SELECT replay_key, mtime_utc, events_json, snaps_json "
                            f"FROM vbr_replays WHERE replay_key IN ({ph})",
                            ch,
                        ).fetchall()
                        if rows:
                            sconn.executemany(
                                "INSERT OR REPLACE INTO vbr_cold_payloads "
                                "(replay_key, mtime_utc, events_json, snaps_json) VALUES (?, ?, ?, ?)",
                                rows,
                            )
                            vbr_archived += len(rows)
                    sks = pbp_by_month.get(ym) or []
                    for off in range(0, len(sks), 200):
                        ch = sks[off : off + 200]
                        ph = ",".join("?" * len(ch))
                        rows = conn.execute(
                            f"SELECT session_key, rally_idx, rally_json "
                            f"FROM pbp_rallies WHERE session_key IN ({ph})",
                            ch,
                        ).fetchall()
                        if rows:
                            sconn.executemany(
                                "INSERT OR REPLACE INTO pbp_cold_rallies "
                                "(session_key, rally_idx, rally_json) VALUES (?, ?, ?)",
                                rows,
                            )
                        pbp_sess_archived += len(ch)
                    sconn.execute(
                        "INSERT OR REPLACE INTO meta (key, value) VALUES ('updated_at_utc', ?)",
                        (corpus_db._utc_now_iso(),),
                    )
                    sconn.commit()
                finally:
                    sconn.close()
                shard_zst = corpus_db.compress_db_zst_checked(shard_path)
                sha12 = hashlib.sha256(shard_zst).hexdigest()[:12]
                shard_key = f"{COLD_PREFIX}{ym}/delta_{ts_tag}_{sha12}.sqlite.zst"
                import r2_sync
                try:
                    client.put_bytes(shard_key, shard_zst, "application/zstd", if_none_match="*")
                except r2_sync.R2PreconditionError:
                    pass
                shard_path.unlink(missing_ok=True)
                shards_uploaded += 1
    else:
        vbr_archived = len(vbr_todo)
        pbp_sess_archived = sum(len(v) for v in pbp_by_month.values())

    # 3. Strip archived payloads from Hot DB and mark corpus_tier = 'hot'.
    did_strip = bool(vbr_todo or pbp_by_month)
    with conn:
        if vbr_todo:
            conn.execute(
                "UPDATE vbr_replays SET events_json = '[]', snaps_json = NULL "
                "WHERE (events_json IS NOT NULL AND events_json != '[]') OR snaps_json IS NOT NULL"
            )
        if pbp_by_month:
            conn.execute("DELETE FROM pbp_rallies")
        conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('corpus_tier', 'hot')")
        conn.execute(
            "INSERT OR REPLACE INTO meta (key, value) VALUES ('updated_at_utc', ?)",
            (corpus_db._utc_now_iso(),),
        )
    did_vac = False
    if did_strip and corpus_db._cc.should_vacuum(conn):
        conn.execute("VACUUM")
        did_vac = True
    return {
        "months": months,
        "shards_uploaded": shards_uploaded,
        "vbr_archived": vbr_archived,
        "pbp_sess_archived": pbp_sess_archived,
        "did_vacuum": did_vac,
        "elapsed_s": round(time.perf_counter() - t0, 3),
    }


def get_hot_aware_counts(conn: sqlite3.Connection) -> dict[str, int]:
    """Return monotonic table counts, using `SUM(rally_count)` for `pbp_rallies` on Hot DBs."""
    counts = corpus_db.get_counts(conn)
    if is_hot_db(conn):
        row = conn.execute("SELECT COALESCE(SUM(rally_count), 0) FROM pbp_sessions").fetchone()
        counts["pbp_rallies"] = int(row[0] or 0) if row is not None else 0
    return counts


class _TeeFileReader:
    """Wrap a byte stream so every read chunk is also written to a backup `.zst` file."""

    def __init__(self, body: Any, zst_fh: Any) -> None:
        self._body = body
        self._zst_fh = zst_fh

    def read(self, size: int = -1) -> bytes:
        chunk = self._body.read(size)
        if chunk:
            self._zst_fh.write(chunk)
        return chunk


def stream_download_zst_db(
    client: Any,
    key: str,
    zst_path: pathlib.Path,
    db_path: pathlib.Path,
) -> tuple[str | None, dict[str, float]]:
    """Stream `.sqlite.zst` from R2 while simultaneously saving `.zst` and decompressing SQLite."""
    import zstandard as zstd

    t0 = time.perf_counter()
    if getattr(client, "mode", None) == "s3" and hasattr(client, "_s3"):
        resp = client._s3.get_object(Bucket=client.bucket, Key=key)
        import r2_sync

        etag = r2_sync._normalize_etag(resp.get("ETag"))
        body = resp["Body"]
        db_path.parent.mkdir(parents=True, exist_ok=True)
        zst_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_db = db_path.with_suffix(db_path.suffix + ".tmp")
        tmp_zst = zst_path.with_suffix(zst_path.suffix + ".tmp")
        total = 0
        head_buf = bytearray()
        dctx = zstd.ZstdDecompressor()
        try:
            with tmp_zst.open("wb") as zfh, tmp_db.open("wb") as dfh:
                tee = _TeeFileReader(body, zfh)
                with dctx.stream_reader(tee, closefd=False) as reader:
                    while chunk := reader.read(corpus_db.STREAM_CHUNK_BYTES):
                        total += len(chunk)
                        if total > corpus_db.DEFAULT_MAX_DECOMP_BYTES:
                            raise ValueError(f"Decompressed SQLite exceeds {corpus_db.DEFAULT_MAX_DECOMP_BYTES} bytes")
                        if len(head_buf) < len(corpus_db.SQLITE_MAGIC):
                            head_buf.extend(chunk[: len(corpus_db.SQLITE_MAGIC) - len(head_buf)])
                        dfh.write(chunk)
                # Drain any trailing bytes (e.g. zstd skippable/footer frames) so zst_path is bit-exact.
                while tail := body.read(corpus_db.STREAM_CHUNK_BYTES):
                    zfh.write(tail)
            if bytes(head_buf) != corpus_db.SQLITE_MAGIC:
                raise ValueError(f"Streamed R2 payload {key} is not a valid SQLite file")
            tmp_db.replace(db_path)
            tmp_zst.replace(zst_path)
        except Exception:
            tmp_db.unlink(missing_ok=True)
            tmp_zst.unlink(missing_ok=True)
            raise
        finally:
            if hasattr(body, "close"):
                body.close()
        dt_s = time.perf_counter() - t0
        return etag, {"dl": dt_s, "decomp": 0.0, "zst_write": 0.0}

    raw_zst, etag = client.get_bytes_with_etag(key)
    t1 = time.perf_counter()
    corpus_db.decompress_db_zst(raw_zst, db_path)
    t2 = time.perf_counter()
    zst_path.write_bytes(raw_zst)
    t3 = time.perf_counter()
    return etag, {"dl": t1 - t0, "decomp": t2 - t1, "zst_write": t3 - t2}


def verify_against_prev_counts_file(counts_path: pathlib.Path, meta: dict[str, Any]) -> None:
    """Verify new site meta counts against saved `.prev_verify_counts.json` (in-place validate)."""
    doc = json.loads(counts_path.read_text(encoding="utf-8"))
    prev_mmr = int(doc.get("mmr_matches", 0))
    prev_pbp = int(doc.get("pbp_rallies", 0))
    if prev_mmr > 0 and int(meta.get("mmr_matches", 0)) < int(prev_mmr * 0.95):
        raise AssertionError(f"Catastrophic >5% drop in mmr_matches vs prev: {prev_mmr} -> {meta.get('mmr_matches')}")
    if prev_pbp > 0 and int(meta.get("pbp_rallies", 0)) < int(prev_pbp * 0.95):
        raise AssertionError(f"Catastrophic >5% drop in pbp_rallies vs prev: {prev_pbp} -> {meta.get('pbp_rallies')}")
