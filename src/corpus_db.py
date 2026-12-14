"""Normalized, incrementally updatable SQLite Silver corpus (jvb.sqlite / corpus/jvb.sqlite.zst)."""

from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import pathlib
import sqlite3
import tempfile
import zipfile
from typing import Any

import zstandard as zstd

import r2_sync
import vbr_reader

SCHEMA_VERSION = 1
CORPUS_DB_FILENAME = "jvb.sqlite"
CORPUS_R2_KEY = "corpus/jvb.sqlite.zst"
CORPUS_PREV_R2_KEY = "corpus/jvb.sqlite.prev.zst"

SQLITE_MAGIC = b"SQLite format 3\x00"
DEFAULT_ZSTD_LEVEL = 9
DEFAULT_MAX_DECOMP_BYTES = 2 * 1024 * 1024 * 1024
MANIFEST_MAX_BYTES = 262144
STREAM_CHUNK_BYTES = 1024 * 1024

VBR_RAW_KEEP_EVENTS = frozenset(
    {"point", "seat", "combo", "burst", "bigspike", "fx_impact", "combo_burst", "shock", "float", "sfx"}
)
TRUSTED_GZIP_NAMES = frozenset({"community_corpus.json.gz", "pbp_archive.json.gz"})
COUNT_TABLES = (
    "profile_matches",
    "vbr_replays",
    "vbtsess_entries",
    "pbp_sessions",
    "pbp_rallies",
    "recent_uploads",
    "ingested_bundles",
)

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS profile_matches (
    match_key TEXT PRIMARY KEY,
    ts_int INTEGER NOT NULL,
    richness_json TEXT NOT NULL,
    match_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS vbr_replays (
    replay_key TEXT PRIMARY KEY,
    file_name TEXT NOT NULL,
    mtime_utc TEXT NOT NULL,
    mtime_ts REAL NOT NULL,
    event_count INTEGER NOT NULL,
    meta_json TEXT NOT NULL,
    slots_json TEXT NOT NULL,
    events_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS vbtsess_entries (
    name TEXT PRIMARY KEY,
    mtime REAL NOT NULL,
    ent_json TEXT NOT NULL,
    ts REAL
);

CREATE TABLE IF NOT EXISTS pbp_sessions (
    session_key TEXT PRIMARY KEY,
    src TEXT NOT NULL,
    rally_count INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS pbp_rallies (
    session_key TEXT NOT NULL,
    rally_idx INTEGER NOT NULL,
    rally_json TEXT NOT NULL,
    PRIMARY KEY (session_key, rally_idx)
);

CREATE TABLE IF NOT EXISTS recent_uploads (
    identity_key TEXT NOT NULL,
    uploaded_at TEXT NOT NULL,
    name TEXT NOT NULL,
    sid4 TEXT NOT NULL,
    PRIMARY KEY (identity_key, uploaded_at)
);

CREATE TABLE IF NOT EXISTS ingested_bundles (
    sha256 TEXT PRIMARY KEY,
    source_name TEXT NOT NULL,
    ingested_at_utc TEXT NOT NULL
);
"""


def _utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _dumps_compact(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def _sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(STREAM_CHUNK_BYTES):
            h.update(chunk)
    return h.hexdigest()


def _raw_match_richness(m: dict[str, Any]) -> tuple[int, int, int, int]:
    """Mirror ingest._raw_match_richness(m) so UPSERT always retains the richest copy."""
    pls = m.get("players") or []
    sids = sum(1 for pl in pls if isinstance(pl, dict) and str(pl.get("sid") or "").strip() not in ("", "0"))
    pts = sum(int(pl.get("pts", 0)) for pl in pls if isinstance(pl, dict))
    return (len(m.get("set_scores") or []), len(pls), sids, pts)


def _pbp_rank(src: str, count: int) -> tuple[int, int]:
    if count <= 0:
        return (-1, 0)
    return (1 if src == "vbtsess" else 0, count)


def _open_existing_db(db_path: pathlib.Path) -> sqlite3.Connection:
    path = pathlib.Path(db_path)
    if not path.is_file():
        raise FileNotFoundError(f"Corpus SQLite database not found: {path}")
    return sqlite3.connect(str(path))


def init_db(db_path: pathlib.Path) -> sqlite3.Connection:
    """Open or create the portable SQLite corpus DB (journal_mode=DELETE, schema_version=1)."""
    path = pathlib.Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    try:
        mode = str(conn.execute("PRAGMA journal_mode = DELETE").fetchone()[0]).lower()
        if mode != "delete":
            raise RuntimeError(f"Expected SQLite journal_mode='delete' for portable DB, got {mode!r}")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript(_SCHEMA_SQL)

        row = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
        if row is not None:
            found_ver = int(row[0])
            if found_ver != SCHEMA_VERSION:
                raise ValueError(
                    f"Unsupported corpus DB schema_version={found_ver} in {path}; expected {SCHEMA_VERSION}"
                )
        else:
            now = _utc_now_iso()
            with conn:
                conn.execute("INSERT INTO meta (key, value) VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
                conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('updated_at_utc', ?)", (now,))
        return conn
    except Exception:
        conn.close()
        raise


def compress_db_zst(db_path: pathlib.Path, level: int = DEFAULT_ZSTD_LEVEL) -> bytes:
    """Read a valid SQLite file and return zstd-compressed bytes."""
    path = pathlib.Path(db_path)
    if not path.is_file():
        raise FileNotFoundError(f"SQLite DB not found for compression: {path}")
    raw = path.read_bytes()
    if len(raw) < len(SQLITE_MAGIC) or not raw.startswith(SQLITE_MAGIC):
        raise ValueError(f"Refusing to compress non-SQLite file {path} (header={raw[:16]!r}, size={len(raw)})")
    return zstd.ZstdCompressor(level=level).compress(raw)


def decompress_db_zst(
    raw: bytes,
    out_path: pathlib.Path,
    max_bytes: int = DEFAULT_MAX_DECOMP_BYTES,
) -> pathlib.Path:
    """Decompress zstd bytes into out_path with bomb cap and SQLite magic validation."""
    dest = pathlib.Path(out_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: pathlib.Path | None = None
    total = 0
    head = bytearray()
    try:
        with tempfile.NamedTemporaryFile(
            dir=dest.parent,
            prefix=f".{dest.name}.",
            suffix=".tmp",
            delete=False,
        ) as tf:
            tmp_path = pathlib.Path(tf.name)
            with zstd.ZstdDecompressor().stream_reader(io.BytesIO(raw)) as reader:
                while chunk := reader.read(STREAM_CHUNK_BYTES):
                    total += len(chunk)
                    if total > max_bytes:
                        raise ValueError(f"Decompressed SQLite DB exceeds limit of {max_bytes} bytes")
                    if len(head) < len(SQLITE_MAGIC):
                        need = len(SQLITE_MAGIC) - len(head)
                        head.extend(chunk[:need])
                    tf.write(chunk)
        if bytes(head) != SQLITE_MAGIC:
            raise ValueError(
                f"Decompressed payload is not a valid SQLite database (header={bytes(head)!r}, size={total})"
            )
        tmp_path.replace(dest)
        return dest
    except Exception:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def _stage_profile_blob(
    blob: dict[str, Any],
    staged: dict[str, tuple[int, tuple[int, int, int, int], dict[str, Any]]],
) -> int:
    count = 0
    for arr_key in ("profiles", "recently_deleted"):
        profiles = blob.get(arr_key)
        if not isinstance(profiles, list):
            continue
        for pr in profiles:
            if not isinstance(pr, dict):
                continue
            for hist_key in ("match_history", "favorite_matches"):
                matches = pr.get(hist_key)
                if not isinstance(matches, list):
                    continue
                for raw_m in matches:
                    if not isinstance(raw_m, dict):
                        continue
                    cleaned = r2_sync._strip_forbidden_keys(r2_sync._clean_match_dict(raw_m))
                    tok = str(cleaned.get("match_token") or f"ts_{cleaned.get('ts')}")
                    ts_int = int(round(float(cleaned.get("ts") or 0)))
                    my_name = str(cleaned.get("my_name") or "").strip()
                    mkey = f"{tok}|{ts_int}|{my_name}"
                    rich = _raw_match_richness(cleaned)
                    prev = staged.get(mkey)
                    if prev is None or rich >= prev[1]:
                        staged[mkey] = (ts_int, rich, cleaned)
                    count += 1
    return count


def _stage_vbr_item(
    item: dict[str, Any],
    fallback_name: str,
    fallback_ts: float,
    staged: dict[str, tuple[float, dict[str, Any]]],
) -> None:
    meta = item.get("meta") if isinstance(item.get("meta"), dict) else {}
    slots = item.get("slots") if isinstance(item.get("slots"), list) else []
    events = item.get("events") if isinstance(item.get("events"), list) else []
    fname = str(item.get("file") or fallback_name)
    raw_mtime = item.get("mtime_utc")
    if isinstance(raw_mtime, str) and raw_mtime.strip():
        mtime_val: float | str = raw_mtime.strip()
    elif fallback_ts > 0.0:
        mtime_val = fallback_ts
    else:
        mtime_val = ""
    cleaned = r2_sync._strip_forbidden_keys(r2_sync._scrub_vbr_entry(fname, mtime_val, meta, slots, events))
    vbr_ts = r2_sync._parse_iso_utc_ts(cleaned["mtime_utc"]) or fallback_ts
    seed = cleaned["meta"].get("match_seed")
    rkey = (
        f"seed:{seed}:{int(vbr_ts // 60)}"
        if seed is not None
        else f"file:{cleaned['file']}:{cleaned['mtime_utc']}"
    )
    prev = staged.get(rkey)
    if prev is None or len(cleaned["events"]) > len(prev[1]["events"]):
        staged[rkey] = (vbr_ts, cleaned)


def _stage_vbtsess_item(
    item: dict[str, Any],
    staged: dict[str, tuple[float, float | None, dict[str, Any]]],
) -> None:
    name = str(item.get("name") or "").strip()
    ent = item.get("ent")
    if not name or not isinstance(ent, dict):
        return
    mtime = float(item.get("mtime") or 0.0)
    ts_val = float(item["ts"]) if item.get("ts") is not None else None
    scrubbed = r2_sync._scrub_vbtsess_entry(name, mtime, ts_val or 0.0, ent)
    clean_ent = scrubbed["ent"]
    if ent.get("skip"):
        clean_ent["skip"] = ent["skip"]
    clean_ent = r2_sync._strip_forbidden_keys(clean_ent)
    prev = staged.get(name)
    if prev is None or len(clean_ent.get("events") or []) > len(prev[2].get("events") or []):
        staged[name] = (mtime, ts_val, clean_ent)


def _stage_pbp_list(
    rallies: list[Any],
    staged: dict[str, list[dict[str, Any]]],
) -> int:
    by_sess: dict[str, list[dict[str, Any]]] = {}
    accepted = 0
    for r in rallies:
        if not isinstance(r, dict):
            continue
        clean_r = r2_sync._strip_forbidden_keys(r)
        by_sess.setdefault(r2_sync._rally_session_key(clean_r), []).append(clean_r)
        accepted += 1
    for sk, rs in by_sess.items():
        prev_rs = staged.get(sk, [])
        if r2_sync._rally_session_rank(rs) >= r2_sync._rally_session_rank(prev_rs):
            staged[sk] = rs
    return accepted


def _stage_upload(raw: Any, staged: dict[tuple[str, str], tuple[str, str]]) -> None:
    if not isinstance(raw, dict):
        return
    nm = str(raw.get("name") or raw.get("player_name") or "").strip()
    at = str(raw.get("at") or raw.get("collected_at_utc") or "").strip()
    sid = str(raw.get("player_sid") or "").strip()
    sid4 = str(raw.get("sid4") or (f"…{sid[-4:]}" if len(sid) >= 4 else "")).strip()
    if nm and nm.lower() != "community" and at:
        staged[(sid4 or nm.lower(), at)] = (nm, sid4)


def ingest_bundle(
    conn: sqlite3.Connection,
    bundle_path: pathlib.Path,
    *,
    skip_if_seen: bool = True,
) -> dict[str, int]:
    """Ingest a .zip or .json.gz bundle atomically into the SQLite Silver corpus."""
    path = pathlib.Path(bundle_path)
    if not path.is_file():
        raise FileNotFoundError(f"Bundle not found: {path}")

    digest = _sha256_file(path)
    if skip_if_seen:
        seen = conn.execute("SELECT 1 FROM ingested_bundles WHERE sha256 = ?", (digest,)).fetchone()
        if seen is not None:
            return {
                "skipped": 1,
                "profile_matches_added": 0,
                "profile_matches_updated": 0,
                "vbr_added": 0,
                "vbr_updated": 0,
                "vbtsess_added": 0,
                "vbtsess_updated": 0,
                "pbp_sessions_updated": 0,
                "pbp_rallies_total": 0,
                "recent_uploads_added": 0,
            }

    staged_profiles: dict[str, tuple[int, tuple[int, int, int, int], dict[str, Any]]] = {}
    staged_vbr: dict[str, tuple[float, dict[str, Any]]] = {}
    staged_vbtsess: dict[str, tuple[float, float | None, dict[str, Any]]] = {}
    staged_pbp: dict[str, list[dict[str, Any]]] = {}
    staged_uploads: dict[tuple[str, str], tuple[str, str]] = {}

    low = path.name.lower()
    if low.endswith(".zip"):
        with zipfile.ZipFile(path, "r") as zf:
            man_nm = r2_sync.find_zip_member(zf, "manifest.json")
            if man_nm is not None:
                man_doc = json.loads(r2_sync.read_zip_member_limited(zf, man_nm, MANIFEST_MAX_BYTES).decode("utf-8"))
                _stage_upload(man_doc, staged_uploads)

            zip_records = 0
            for nm in r2_sync.iter_zip_profile_members(zf):
                raw_prof = r2_sync.read_zip_member_limited(zf, nm, r2_sync.MAX_ZIP_PROFILE_BYTES)
                blob = json.loads(raw_prof.decode("utf-8"))
                if not isinstance(blob, dict):
                    raise ValueError(f"Expected JSON object in {path.name}:{nm}")
                _stage_profile_blob(blob, staged_profiles)
                zip_records += 1

            vbr_nm = r2_sync.find_zip_member(zf, "replays/vbr_replays.json")
            if vbr_nm is not None:
                raw_vbr = r2_sync.read_zip_member_limited(zf, vbr_nm, r2_sync.MAX_ZIP_VBR_JSON_BYTES)
                entries = json.loads(raw_vbr.decode("utf-8"))
                if not isinstance(entries, list):
                    raise ValueError(f"Expected JSON array in {path.name}:replays/vbr_replays.json")
                for item in entries:
                    if isinstance(item, dict):
                        _stage_vbr_item(item, f"{path.name}.vbr", 0.0, staged_vbr)
                        zip_records += 1
            else:
                raw_vbr_names = sorted(
                    n for n in zf.namelist()
                    if n.lower().endswith(".vbr") and not n.replace("\\", "/").endswith("/")
                )
                for nm in raw_vbr_names:
                    info = zf.getinfo(nm)
                    mt_ts = dt.datetime(*info.date_time, tzinfo=dt.timezone.utc).timestamp()
                    raw_bytes = r2_sync.read_zip_member_limited(zf, nm, r2_sync.MAX_ZIP_VBR_RAW_BYTES)
                    meta, slots, events = vbr_reader.read_vbr_meta_slots_events(
                        raw_bytes, keep_event_kinds=VBR_RAW_KEEP_EVENTS
                    )
                    _stage_vbr_item(
                        {"file": nm, "meta": meta, "slots": slots, "events": events},
                        nm,
                        mt_ts,
                        staged_vbr,
                    )
                    zip_records += 1

            for nm in sorted(zf.namelist()):
                norm = nm.replace("\\", "/")
                nm_low = norm.lower()
                if not norm.endswith("/") and "pbp" in nm_low and (nm_low.endswith(".json") or nm_low.endswith(".json.gz")):
                    raw_pbp = r2_sync.read_zip_member_limited(zf, nm, r2_sync.MAX_ZIP_PBP_BYTES)
                    if nm_low.endswith(".gz"):
                        raw_pbp = r2_sync.read_gzip_bytes_limited(raw_pbp, r2_sync.MAX_ZIP_PBP_BYTES)
                    doc = json.loads(raw_pbp.decode("utf-8"))
                    if isinstance(doc, dict) and isinstance(doc.get("rallies"), list):
                        zip_records += _stage_pbp_list(doc["rallies"], staged_pbp)

            if zip_records == 0:
                raise ValueError(f"ZIP bundle {path.name} yielded zero readable profiles, replays, or PBP rallies")

    elif low.endswith(".json.gz"):
        trusted = path.name in TRUSTED_GZIP_NAMES or path.name.startswith("local_")
        limit = r2_sync.MAX_CORPUS_GZIP_DECOMP_BYTES if trusted else r2_sync.MAX_GZIP_DECOMP_BYTES
        doc = json.loads(r2_sync.read_gzip_bytes_limited(path.read_bytes(), limit).decode("utf-8"))
        if not isinstance(doc, dict):
            raise ValueError(f"Expected JSON object in {path}")

        collected_ts = r2_sync._parse_iso_utc_ts((doc.get("manifest") or {}).get("collected_at_utc"))
        for pb in r2_sync._extract_profile_blobs_from_doc(doc):
            _stage_profile_blob(pb, staged_profiles)
        for item in doc.get("vbr_replays") or []:
            if isinstance(item, dict):
                _stage_vbr_item(item, f"{path.name}.vbr", collected_ts, staged_vbr)
        for item in doc.get("vbtsess_entries") or []:
            if isinstance(item, dict):
                _stage_vbtsess_item(item, staged_vbtsess)
        raw_pbp = doc.get("pbp_rallies") if doc.get("pbp_rallies") is not None else doc.get("rallies")
        if isinstance(raw_pbp, list):
            _stage_pbp_list(raw_pbp, staged_pbp)
        _stage_upload(doc.get("manifest"), staged_uploads)
        for u in doc.get("recent_uploads") or []:
            _stage_upload(u, staged_uploads)
    else:
        raise ValueError(f"Unsupported bundle format: {path.name!r} (expected .zip or .json.gz)")

    r2_sync.assert_no_forbidden_keys({
        "profile_matches": [m for _, _, m in staged_profiles.values()],
        "vbr_replays": [v for _, v in staged_vbr.values()],
        "vbtsess_entries": [ent for _, _, ent in staged_vbtsess.values()],
        "pbp_rallies": list(staged_pbp.values()),
    })

    profile_added = profile_updated = 0
    vbr_added = vbr_updated = 0
    vbtsess_added = vbtsess_updated = 0
    pbp_sessions_updated = 0
    uploads_added = 0
    now_iso = _utc_now_iso()

    with conn:
        for mkey, (ts_int, rich, m) in staged_profiles.items():
            rich_json = _dumps_compact(list(rich))
            m_json = _dumps_compact(m)
            row = conn.execute(
                "SELECT richness_json, match_json FROM profile_matches WHERE match_key = ?",
                (mkey,),
            ).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO profile_matches (match_key, ts_int, richness_json, match_json) VALUES (?, ?, ?, ?)",
                    (mkey, ts_int, rich_json, m_json),
                )
                profile_added += 1
            else:
                old_rich = tuple(json.loads(row[0]))
                if rich >= old_rich and (rich > old_rich or m_json != row[1]):
                    conn.execute(
                        "UPDATE profile_matches SET ts_int = ?, richness_json = ?, match_json = ? WHERE match_key = ?",
                        (ts_int, rich_json, m_json, mkey),
                    )
                    profile_updated += 1

        for rkey, (vbr_ts, item) in staged_vbr.items():
            ev_count = len(item["events"])
            row = conn.execute(
                "SELECT event_count FROM vbr_replays WHERE replay_key = ?",
                (rkey,),
            ).fetchone()
            if row is None:
                conn.execute(
                    """
                    INSERT INTO vbr_replays
                        (replay_key, file_name, mtime_utc, mtime_ts, event_count, meta_json, slots_json, events_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        rkey,
                        item["file"],
                        item["mtime_utc"],
                        float(vbr_ts),
                        ev_count,
                        _dumps_compact(item["meta"]),
                        _dumps_compact(item["slots"]),
                        _dumps_compact(item["events"]),
                    ),
                )
                vbr_added += 1
            elif ev_count > int(row[0]):
                conn.execute(
                    """
                    UPDATE vbr_replays
                    SET file_name = ?, mtime_utc = ?, mtime_ts = ?, event_count = ?,
                        meta_json = ?, slots_json = ?, events_json = ?
                    WHERE replay_key = ?
                    """,
                    (
                        item["file"],
                        item["mtime_utc"],
                        float(vbr_ts),
                        ev_count,
                        _dumps_compact(item["meta"]),
                        _dumps_compact(item["slots"]),
                        _dumps_compact(item["events"]),
                        rkey,
                    ),
                )
                vbr_updated += 1

        for name, (mtime, ts_val, ent) in staged_vbtsess.items():
            ev_count = len(ent.get("events") or [])
            ent_json = _dumps_compact(ent)
            row = conn.execute("SELECT ent_json FROM vbtsess_entries WHERE name = ?", (name,)).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO vbtsess_entries (name, mtime, ent_json, ts) VALUES (?, ?, ?, ?)",
                    (name, float(mtime), ent_json, ts_val),
                )
                vbtsess_added += 1
            else:
                old_ent = json.loads(row[0])
                if ev_count > len(old_ent.get("events") or []):
                    conn.execute(
                        "UPDATE vbtsess_entries SET mtime = ?, ent_json = ?, ts = ? WHERE name = ?",
                        (float(mtime), ent_json, ts_val, name),
                    )
                    vbtsess_updated += 1

        for sk, rs in staged_pbp.items():
            if not rs:
                continue
            src = str(rs[0].get("src") or "vbtsess")
            new_rank = _pbp_rank(src, len(rs))
            row = conn.execute(
                "SELECT src, rally_count FROM pbp_sessions WHERE session_key = ?",
                (sk,),
            ).fetchone()
            old_rank = _pbp_rank(str(row[0]), int(row[1])) if row is not None else (-1, 0)
            if new_rank >= old_rank:
                conn.execute("DELETE FROM pbp_rallies WHERE session_key = ?", (sk,))
                conn.executemany(
                    "INSERT INTO pbp_rallies (session_key, rally_idx, rally_json) VALUES (?, ?, ?)",
                    [(sk, idx, _dumps_compact(r)) for idx, r in enumerate(rs)],
                )
                conn.execute(
                    "INSERT OR REPLACE INTO pbp_sessions (session_key, src, rally_count) VALUES (?, ?, ?)",
                    (sk, src, len(rs)),
                )
                pbp_sessions_updated += 1

        for (id_key, at), (nm, sid4) in staged_uploads.items():
            exists = conn.execute(
                "SELECT 1 FROM recent_uploads WHERE identity_key = ? AND uploaded_at = ?",
                (id_key, at),
            ).fetchone()
            conn.execute(
                """
                INSERT INTO recent_uploads (identity_key, uploaded_at, name, sid4)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(identity_key, uploaded_at) DO UPDATE SET
                    name = excluded.name,
                    sid4 = excluded.sid4
                """,
                (id_key, at, nm, sid4),
            )
            if exists is None:
                uploads_added += 1

        conn.execute(
            "INSERT OR REPLACE INTO ingested_bundles (sha256, source_name, ingested_at_utc) VALUES (?, ?, ?)",
            (digest, path.name, now_iso),
        )
        conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('updated_at_utc', ?)", (now_iso,))

    pbp_rallies_total = int(conn.execute("SELECT COUNT(*) FROM pbp_rallies").fetchone()[0])
    return {
        "skipped": 0,
        "profile_matches_added": profile_added,
        "profile_matches_updated": profile_updated,
        "vbr_added": vbr_added,
        "vbr_updated": vbr_updated,
        "vbtsess_added": vbtsess_added,
        "vbtsess_updated": vbtsess_updated,
        "pbp_sessions_updated": pbp_sessions_updated,
        "pbp_rallies_total": pbp_rallies_total,
        "recent_uploads_added": uploads_added,
    }


def get_counts(conn: sqlite3.Connection) -> dict[str, int]:
    """Return exact row counts for all corpus tables."""
    return {
        tbl: int(conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])
        for tbl in COUNT_TABLES
    }


def verify_monotonic(prev_counts: dict[str, int], cur_counts: dict[str, int]) -> None:
    """Fail loudly if any corpus table shrank compared to prev_counts."""
    for tbl, prev_n in prev_counts.items():
        if tbl not in cur_counts:
            raise AssertionError(f"Missing table {tbl!r} in cur_counts (prev={prev_counts}, cur={cur_counts})")
        cur_n = cur_counts[tbl]
        if cur_n < prev_n:
            raise AssertionError(
                f"Corpus table {tbl!r} shrank: {prev_n} -> {cur_n} (prev={prev_counts}, cur={cur_counts})"
            )


def find_corpus_db(submissions_dir: pathlib.Path | None) -> pathlib.Path | None:
    """Return submissions_dir / 'jvb.sqlite' if it exists, else None."""
    if submissions_dir is None:
        return None
    cand = pathlib.Path(submissions_dir) / CORPUS_DB_FILENAME
    return cand if cand.is_file() else None


def iter_sqlite_profile_blobs(db_path: pathlib.Path) -> list[tuple[str, dict[str, Any]]]:
    """Return profile match rows wrapped in the profile-blob shape expected by ingest/extra_metrics."""
    conn = _open_existing_db(db_path)
    try:
        rows = conn.execute(
            "SELECT match_json FROM profile_matches ORDER BY ts_int, match_key"
        ).fetchall()
    finally:
        conn.close()
    if not rows:
        return []
    return [
        (
            f"{CORPUS_DB_FILENAME}:profile_matches",
            {"profiles": [{"match_history": [json.loads(r[0]) for r in rows]}]},
        )
    ]


def iter_sqlite_vbr_entries(db_path: pathlib.Path) -> list[tuple[str, float, dict[str, Any], list[Any], list[Any]]]:
    """Return VBR replay entries sorted deterministically by replay_key."""
    conn = _open_existing_db(db_path)
    try:
        rows = conn.execute(
            """
            SELECT file_name, mtime_ts, meta_json, slots_json, events_json
            FROM vbr_replays
            ORDER BY replay_key
            """
        ).fetchall()
    finally:
        conn.close()
    return [
        (
            f"{CORPUS_DB_FILENAME}:{fname}",
            float(mtime_ts),
            json.loads(meta_json),
            json.loads(slots_json),
            json.loads(events_json),
        )
        for fname, mtime_ts, meta_json, slots_json, events_json in rows
    ]


def iter_sqlite_vbtsess_entries(db_path: pathlib.Path) -> list[dict[str, Any]]:
    """Return scrubbed vbtsess entries sorted deterministically by name."""
    conn = _open_existing_db(db_path)
    try:
        rows = conn.execute(
            "SELECT name, mtime, ts, ent_json FROM vbtsess_entries ORDER BY name"
        ).fetchall()
    finally:
        conn.close()
    out: list[dict[str, Any]] = []
    for name, mtime, ts_val, ent_json in rows:
        item: dict[str, Any] = {"name": name, "mtime": float(mtime), "ent": json.loads(ent_json)}
        if ts_val is not None:
            item["ts"] = float(ts_val)
        out.append(item)
    return out


def iter_sqlite_pbp_rallies(db_path: pathlib.Path) -> list[dict[str, Any]]:
    """Return all PBP rally dicts ordered deterministically by (session_key, rally_idx)."""
    conn = _open_existing_db(db_path)
    try:
        rows = conn.execute(
            "SELECT rally_json FROM pbp_rallies ORDER BY session_key, rally_idx"
        ).fetchall()
    finally:
        conn.close()
    return [json.loads(r[0]) for r in rows]


def iter_sqlite_recent_uploads(db_path: pathlib.Path, limit: int = 30) -> list[dict[str, str]]:
    """Return the latest `limit` recent upload records ordered by (at, name, sid4)."""
    if limit <= 0:
        return []
    conn = _open_existing_db(db_path)
    try:
        rows = conn.execute(
            "SELECT name, sid4, uploaded_at FROM recent_uploads ORDER BY uploaded_at, name, sid4"
        ).fetchall()
    finally:
        conn.close()
    return [{"name": nm, "sid4": sid4, "at": at} for nm, sid4, at in rows][-limit:]
