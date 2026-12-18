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
import sanitize
import vbr_reader

SCHEMA_VERSION = 1
VBR_PBP_CACHE_VER = "v1"
VBR_PBP_CACHE_META_KEY = "vbr_pbp_cache_meta"
_SQL_IN_CHUNK = 900
CORPUS_DB_FILENAME = "jvb.sqlite"
CORPUS_R2_KEY = "corpus/jvb.sqlite.zst"
CORPUS_PREV_R2_KEY = "corpus/jvb.sqlite.prev.zst"

SQLITE_MAGIC = b"SQLite format 3\x00"
DEFAULT_ZSTD_LEVEL = 6
DEFAULT_MAX_DECOMP_BYTES = 2 * 1024 * 1024 * 1024
MAX_ZIP_TOTAL_DECOMP_BYTES = 128 * 1024 * 1024
MANIFEST_MAX_BYTES = 262144
STREAM_CHUNK_BYTES = 1024 * 1024

VBR_RAW_KEEP_EVENTS = frozenset(
    {"point", "seat", "combo", "burst", "bigspike", "fx_impact", "combo_burst", "shock", "float", "sfx"}
)
VBR_KEEP_META = frozenset({
    "online", "practice", "home_sets", "away_sets", "team_size", "stage", "match_seed",
    "recorded_at", "duration", "set_points", "sets_to_win", "home_score", "away_score",
})
VBR_PBP_SFX_ALLOW = frozenset({
    "spike", "swing", "hit_soft", "hit_medium", "hit_hard", "block_hard", "block_soft", "block_break",
})
VBR_PBP_PRESENCE_KINDS = frozenset({"bigspike", "fx_impact", "combo_burst", "shock"})
TRUSTED_GZIP_NAMES = frozenset({"community_corpus.json.gz", "pbp_archive.json.gz"})
COUNT_TABLES = (
    "profile_matches", "vbr_replays", "pbp_sessions", "pbp_rallies", "recent_uploads", "ingested_bundles",
)

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS profile_matches (
    match_key TEXT PRIMARY KEY, ts_int INTEGER NOT NULL, richness_json TEXT NOT NULL, match_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS vbr_replays (
    replay_key TEXT PRIMARY KEY, file_name TEXT NOT NULL, mtime_utc TEXT NOT NULL, mtime_ts REAL NOT NULL,
    event_count INTEGER NOT NULL, meta_json TEXT NOT NULL, slots_json TEXT NOT NULL, events_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pbp_sessions (session_key TEXT PRIMARY KEY, src TEXT NOT NULL, rally_count INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS pbp_rallies (
    session_key TEXT NOT NULL, rally_idx INTEGER NOT NULL, rally_json TEXT NOT NULL, PRIMARY KEY (session_key, rally_idx)
);
CREATE TABLE IF NOT EXISTS recent_uploads (
    identity_key TEXT NOT NULL, uploaded_at TEXT NOT NULL, name TEXT NOT NULL, sid4 TEXT NOT NULL,
    PRIMARY KEY (identity_key, uploaded_at)
);
CREATE TABLE IF NOT EXISTS ingested_bundles (sha256 TEXT PRIMARY KEY, source_name TEXT NOT NULL, ingested_at_utc TEXT NOT NULL);
"""


def _utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _dumps_compact(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(STREAM_CHUNK_BYTES):
            h.update(chunk)
    return h.hexdigest()


def verify_integrity(conn: sqlite3.Connection) -> None:
    """Run SQLite PRAGMA quick_check and fail loudly if the database is corrupt."""
    rows = conn.execute("PRAGMA quick_check").fetchall()
    results = [str(r[0]) for r in rows]
    if results != ["ok"]:
        raise RuntimeError(f"SQLite quick_check failed: {results!r}")


def _open_existing_db(db_path: pathlib.Path) -> sqlite3.Connection:
    path = pathlib.Path(db_path)
    if not path.is_file():
        raise FileNotFoundError(f"Corpus SQLite database not found: {path}")
    uri = f"file:{path.resolve().as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        conn.execute("PRAGMA busy_timeout = 5000")
        row = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
        if row is None:
            raise ValueError(f"Missing schema_version in corpus DB {path}")
        found_ver = int(row[0])
        if found_ver != SCHEMA_VERSION:
            raise ValueError(
                f"Unsupported corpus DB schema_version={found_ver} in {path}; expected {SCHEMA_VERSION}"
            )
        return conn
    except Exception:
        conn.close()
        raise


_SQLITE_READ_CACHE: dict[str, tuple[tuple[str, int, int], Any]] = {}


def clear_read_caches(db_path: pathlib.Path | None = None) -> None:
    """Drop cached SQLite query payloads (for all DBs or one resolved path)."""
    if db_path is None:
        _SQLITE_READ_CACHE.clear()
        return
    resolved = str(pathlib.Path(db_path).resolve())
    for k in [k for k, v in _SQLITE_READ_CACHE.items() if v[0][0] == resolved]:
        del _SQLITE_READ_CACHE[k]


def _cached_sqlite_read(kind: str, db_path: pathlib.Path, loader: Any) -> Any:
    path = pathlib.Path(db_path)
    if not path.is_file():
        raise FileNotFoundError(f"Corpus SQLite database not found: {path}")
    st = path.stat()
    stat_key = (str(path.resolve()), st.st_size, st.st_mtime_ns)
    hit = _SQLITE_READ_CACHE.get(kind)
    if hit is not None and hit[0] == stat_key:
        return hit[1]
    conn = _open_existing_db(path)
    try:
        data = loader(conn)
    finally:
        conn.close()
    _SQLITE_READ_CACHE[kind] = (stat_key, data)
    return data


def init_db(db_path: pathlib.Path) -> sqlite3.Connection:
    """Open or create the portable SQLite corpus DB (journal_mode=DELETE, schema_version=1)."""
    path = pathlib.Path(db_path)
    clear_read_caches(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("PRAGMA busy_timeout = 5000")
        mode = str(conn.execute("PRAGMA journal_mode = DELETE").fetchone()[0]).lower()
        if mode != "delete":
            raise RuntimeError(f"Expected SQLite journal_mode='delete' for portable DB, got {mode!r}")
        conn.execute("PRAGMA synchronous = FULL")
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
    return zstd.ZstdCompressor(level=level, threads=-1).compress(raw)


def decompress_db_zst(raw: bytes, out_path: pathlib.Path, max_bytes: int = DEFAULT_MAX_DECOMP_BYTES) -> pathlib.Path:
    """Decompress zstd bytes into out_path with bomb cap and SQLite magic validation."""
    dest = pathlib.Path(out_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: pathlib.Path | None = None
    total, head = 0, bytearray()
    try:
        with tempfile.NamedTemporaryFile(dir=dest.parent, prefix=f".{dest.name}.", suffix=".tmp", delete=False) as tf:
            tmp_path = pathlib.Path(tf.name)
            with zstd.ZstdDecompressor().stream_reader(io.BytesIO(raw)) as reader:
                while chunk := reader.read(STREAM_CHUNK_BYTES):
                    total += len(chunk)
                    if total > max_bytes:
                        raise ValueError(f"Decompressed SQLite DB exceeds limit of {max_bytes} bytes")
                    if len(head) < len(SQLITE_MAGIC):
                        head.extend(chunk[: len(SQLITE_MAGIC) - len(head)])
                    tf.write(chunk)
        if bytes(head) != SQLITE_MAGIC:
            raise ValueError(f"Decompressed payload is not a valid SQLite database (header={bytes(head)!r}, size={total})")
        tmp_path.replace(dest)
        clear_read_caches(dest)
        return dest
    except Exception:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def _stage_profile_blob(
    blob: dict[str, Any],
    staged: dict[str, tuple[int, tuple[int, int, int, int], dict[str, Any]]],
) -> int:
    scrubbed = sanitize.scrub_profile_blob(blob)
    count = 0
    for arr_key in ("profiles", "recently_deleted"):
        profiles = scrubbed.get(arr_key)
        if not isinstance(profiles, list):
            continue
        for pr in profiles:
            if not isinstance(pr, dict):
                continue
            for hist_key in ("match_history", "favorite_matches"):
                matches = pr.get(hist_key)
                if not isinstance(matches, list):
                    continue
                for cleaned in matches:
                    if not isinstance(cleaned, dict):
                        continue
                    ts_val = sanitize.validate_timestamp(cleaned.get("ts"), field="match.ts")
                    sanitize.validate_match_ranks(cleaned)
                    tok = str(cleaned.get("match_token") or f"ts_{cleaned.get('ts')}")
                    ts_int = int(round(ts_val))
                    my_name = str(cleaned.get("my_name") or "").strip()
                    mkey = f"{tok}|{ts_int}|{my_name}"
                    rich = sanitize.raw_match_richness(cleaned)
                    prev = staged.get(mkey)
                    if prev is None or rich >= prev[1]:
                        staged[mkey] = (ts_int, rich, cleaned)
                    count += 1
    return count


def _scrub_vbr_event(ev: dict[str, Any]) -> dict[str, Any] | None:
    kind = ev.get("k")
    try:
        t = round(float(ev.get("t", 0.0)), 4)
    except (TypeError, ValueError):
        t = 0.0
    if kind in VBR_PBP_PRESENCE_KINDS:
        return {"t": t, "k": kind}
    d = ev.get("d")
    if not isinstance(d, dict):
        return None
    if kind == "point":
        return {"t": t, "k": kind, "d": {k: v for k, v in d.items() if str(k).lower() not in sanitize.FORBIDDEN_KEYS}}
    if kind == "seat":
        return {"t": t, "k": kind, "d": {k: v for k, v in d.items() if k in {"s", "bot", "name"}}}
    if kind == "combo":
        return {"t": t, "k": kind, "d": {k: d[k] for k in ("s", "n", "f") if k in d}}
    if kind == "burst":
        clean_d: dict[str, Any] = {}
        if "s" in d:
            clean_d["s"] = float(d["s"])
        if "vy" in d:
            clean_d["vy"] = float(d["vy"])
        elif isinstance(d.get("d"), (list, tuple)) and len(d["d"]) > 1:
            clean_d["vy"] = float(d["d"][1])
        return {"t": t, "k": kind, "d": clean_d}
    if kind == "float":
        if d.get("t") != "block broken!":
            return None
        clean_d: dict[str, Any] = {"t": "block broken!"}
        if "s" in d:
            clean_d["s"] = d["s"]
        return {"t": t, "k": kind, "d": clean_d}
    if kind == "sfx":
        sn = d.get("n")
        if sn not in VBR_PBP_SFX_ALLOW:
            return None
        clean_d = {"n": sn}
        if sn == "spike" and "db" in d:
            clean_d["db"] = float(d["db"])
        return {"t": t, "k": kind, "d": clean_d}
    return None


def _scrub_vbr_entry(
    fname: str, mtime_val: float | str, meta: dict, slots: list, events: list
) -> dict[str, Any]:
    clean_events = [ce for e in events if isinstance(e, dict) and (ce := _scrub_vbr_event(e))]
    mtime_utc = (
        mtime_val
        if isinstance(mtime_val, str)
        else dt.datetime.fromtimestamp(mtime_val, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    )
    return {
        "file": fname,
        "mtime_utc": mtime_utc,
        "meta": {k: v for k, v in meta.items() if k in VBR_KEEP_META},
        "slots": [
            {"side": int(s["side"]), "name": str(s.get("name", "")), "is_bot": bool(s.get("is_bot", False)), "slot": s.get("slot")}
            for s in slots if isinstance(s, dict) and "side" in s
        ],
        "events": clean_events,
    }


def _extract_profile_blobs_from_doc(doc: dict[str, Any]) -> list[dict[str, Any]]:
    prof = doc.get("profiles")
    out: list[dict[str, Any]] = []
    if isinstance(prof, dict):
        if isinstance(prof.get("profiles"), list) or isinstance(prof.get("recently_deleted"), list):
            out.append(sanitize.scrub_profile_blob(prof))
    elif isinstance(prof, list):
        loose: list[dict] = []
        for item in prof:
            if not isinstance(item, dict):
                continue
            if isinstance(item.get("profiles"), list) or isinstance(item.get("recently_deleted"), list):
                out.append(sanitize.scrub_profile_blob(item))
            else:
                loose.append(item)
        if loose:
            out.append(sanitize.scrub_profile_blob({"profiles": loose}))
    return out


def _rally_session_key(r: dict[str, Any]) -> str:
    seed = r.get("seed")
    return f"seed:{seed}" if seed is not None else f"file:{r.get('session', '')}"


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
    raw_rec_at = meta.get("recorded_at")
    if raw_rec_at not in (None, ""):
        if isinstance(raw_rec_at, str):
            sanitize.validate_iso_utc(raw_rec_at, field="vbr.recorded_at")
        else:
            sanitize.validate_timestamp(raw_rec_at, field="vbr.recorded_at")
    raw_mtime = item.get("mtime_utc")
    if raw_mtime is not None and str(raw_mtime).strip():
        mtime_val: float | str = sanitize.validate_iso_utc(raw_mtime, field="vbr.mtime_utc")
    elif fallback_ts > 0.0:
        mtime_val = sanitize.validate_timestamp(fallback_ts, field="vbr.mtime_ts")
    elif raw_rec_at not in (None, ""):
        mtime_val = (
            sanitize.validate_iso_utc(raw_rec_at, field="vbr.recorded_at")
            if isinstance(raw_rec_at, str)
            else sanitize.validate_timestamp(raw_rec_at, field="vbr.recorded_at")
        )
    else:
        raise ValueError(f"VBR entry {fname!r} missing valid mtime_utc/recorded_at timestamp")

    cleaned = sanitize.strip_forbidden_keys(_scrub_vbr_entry(fname, mtime_val, meta, slots, events))
    vbr_ts = r2_sync._parse_iso_utc_ts(cleaned["mtime_utc"]) or (
        float(mtime_val) if isinstance(mtime_val, (int, float)) else fallback_ts
    )
    vbr_ts = sanitize.validate_timestamp(vbr_ts, field="vbr.mtime_ts")
    seed = cleaned["meta"].get("match_seed")
    rkey = (
        f"seed:{seed}:{int(vbr_ts // 60)}"
        if seed is not None
        else f"file:{cleaned['file']}:{cleaned['mtime_utc']}"
    )
    prev = staged.get(rkey)
    if prev is None or len(cleaned["events"]) > len(prev[1]["events"]):
        staged[rkey] = (vbr_ts, cleaned)


def _upsert_pbp_session(conn: sqlite3.Connection, sk: str, src: str, rs: list[dict[str, Any]]) -> tuple[bool, bool]:
    """Upsert a PBP session if new_rank >= old_rank; returns (updated, deleted_old)."""
    row = conn.execute("SELECT src, rally_count FROM pbp_sessions WHERE session_key = ?", (sk,)).fetchone()
    old_rank = sanitize.rally_session_rank(str(row[0]), int(row[1])) if row is not None else (-1, 0)
    if sanitize.rally_session_rank(src, len(rs)) < old_rank:
        return False, False
    cur = conn.execute("DELETE FROM pbp_rallies WHERE session_key = ?", (sk,))
    conn.executemany(
        "INSERT INTO pbp_rallies (session_key, rally_idx, rally_json) VALUES (?, ?, ?)",
        [(sk, idx, _dumps_compact(r)) for idx, r in enumerate(rs)],
    )
    conn.execute("INSERT OR REPLACE INTO pbp_sessions (session_key, src, rally_count) VALUES (?, ?, ?)", (sk, src, len(rs)))
    return True, bool(cur.rowcount and cur.rowcount > 0)


def _stage_pbp_list(
    rallies: list[Any],
    staged: dict[str, list[dict[str, Any]]],
) -> int:
    by_sess: dict[str, list[dict[str, Any]]] = {}
    accepted = 0
    for r in rallies:
        if not isinstance(r, dict):
            continue
        clean_r = sanitize.strip_forbidden_keys(r)
        raw_ts = clean_r.get("ts")
        clean_r["ts"] = sanitize.validate_timestamp(
            0.0 if raw_ts is None else raw_ts,
            field="pbp.ts",
            allow_zero=True,
        )
        by_sess.setdefault(_rally_session_key(clean_r), []).append(clean_r)
        accepted += 1
    for sk, rs in by_sess.items():
        prev_rs = staged.get(sk, [])
        cur_src = str(rs[0].get("src") or "archive") if rs else "archive"
        prev_src = str(prev_rs[0].get("src") or "archive") if prev_rs else "archive"
        if sanitize.rally_session_rank(cur_src, len(rs)) >= sanitize.rally_session_rank(prev_src, len(prev_rs)):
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
                "skipped": 1, "profile_matches_added": 0, "profile_matches_updated": 0,
                "vbr_added": 0, "vbr_updated": 0, "pbp_sessions_updated": 0,
                "pbp_rallies_total": 0, "recent_uploads_added": 0,
            }

    staged_profiles: dict[str, tuple[int, tuple[int, int, int, int], dict[str, Any]]] = {}
    staged_vbr: dict[str, tuple[float, dict[str, Any]]] = {}
    staged_pbp: dict[str, list[dict[str, Any]]] = {}
    staged_uploads: dict[tuple[str, str], tuple[str, str]] = {}

    low = path.name.lower()
    if low.endswith(".zip"):
        zip_decomp_total = 0

        def _read_zip_capped(zf: zipfile.ZipFile, name: str, member_limit: int) -> bytes:
            nonlocal zip_decomp_total
            remaining = MAX_ZIP_TOTAL_DECOMP_BYTES - zip_decomp_total
            if remaining <= 0:
                raise ValueError(
                    f"Cumulative ZIP decompressed size exceeds {MAX_ZIP_TOTAL_DECOMP_BYTES} bytes in {path.name}"
                )
            data = r2_sync.read_zip_member_limited(zf, name, min(member_limit, remaining))
            zip_decomp_total += len(data)
            return data

        with zipfile.ZipFile(path, "r") as zf:
            man_nm = r2_sync.find_zip_member(zf, "manifest.json")
            if man_nm is not None:
                man_doc = sanitize.loads_strict_json(_read_zip_capped(zf, man_nm, MANIFEST_MAX_BYTES))
                if isinstance(man_doc, dict) and man_doc.get("collected_at_utc") not in (None, ""):
                    sanitize.validate_iso_utc(man_doc["collected_at_utc"], field="manifest.collected_at_utc")
                _stage_upload(man_doc, staged_uploads)

            zip_records = 0
            for nm in r2_sync.iter_zip_profile_members(zf):
                raw_prof = _read_zip_capped(zf, nm, r2_sync.MAX_ZIP_PROFILE_BYTES)
                blob = sanitize.loads_strict_json(raw_prof)
                if not isinstance(blob, dict):
                    raise ValueError(f"Expected JSON object in {path.name}:{nm}")
                _stage_profile_blob(blob, staged_profiles)
                zip_records += 1

            vbr_nm = r2_sync.find_zip_member(zf, "replays/vbr_replays.json")
            if vbr_nm is not None:
                raw_vbr = _read_zip_capped(zf, vbr_nm, r2_sync.MAX_ZIP_VBR_JSON_BYTES)
                entries = sanitize.loads_strict_json(raw_vbr)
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
                    raw_bytes = _read_zip_capped(zf, nm, r2_sync.MAX_ZIP_VBR_RAW_BYTES)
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
                    raw_pbp = _read_zip_capped(zf, nm, r2_sync.MAX_ZIP_PBP_BYTES)
                    if nm_low.endswith(".gz"):
                        remaining = MAX_ZIP_TOTAL_DECOMP_BYTES - zip_decomp_total
                        if remaining <= 0:
                            raise ValueError(
                                f"Cumulative ZIP decompressed size exceeds {MAX_ZIP_TOTAL_DECOMP_BYTES} bytes in {path.name}"
                            )
                        raw_pbp = r2_sync.read_gzip_bytes_limited(raw_pbp, min(r2_sync.MAX_ZIP_PBP_BYTES, remaining))
                        zip_decomp_total += len(raw_pbp)
                    doc = sanitize.loads_strict_json(raw_pbp)
                    if isinstance(doc, dict) and isinstance(doc.get("rallies"), list):
                        zip_records += _stage_pbp_list(doc["rallies"], staged_pbp)

            if zip_records == 0:
                raise ValueError(f"ZIP bundle {path.name} yielded zero readable profiles, replays, or PBP rallies")

    elif low.endswith(".json.gz"):
        trusted = path.name in TRUSTED_GZIP_NAMES or path.name.startswith("local_")
        limit = r2_sync.MAX_CORPUS_GZIP_DECOMP_BYTES if trusted else r2_sync.MAX_GZIP_DECOMP_BYTES
        doc = sanitize.loads_strict_json(r2_sync.read_gzip_bytes_limited(path.read_bytes(), limit))
        if not isinstance(doc, dict):
            raise ValueError(f"Expected JSON object in {path}")

        manifest_obj = doc.get("manifest")
        collected_ts = 0.0
        if isinstance(manifest_obj, dict) and manifest_obj.get("collected_at_utc") not in (None, ""):
            iso_col = sanitize.validate_iso_utc(manifest_obj["collected_at_utc"], field="manifest.collected_at_utc")
            collected_ts = r2_sync._parse_iso_utc_ts(iso_col)
        for pb in _extract_profile_blobs_from_doc(doc):
            _stage_profile_blob(pb, staged_profiles)
        for item in doc.get("vbr_replays") or []:
            if isinstance(item, dict):
                _stage_vbr_item(item, f"{path.name}.vbr", collected_ts, staged_vbr)
        raw_pbp = doc.get("pbp_rallies") if doc.get("pbp_rallies") is not None else doc.get("rallies")
        if isinstance(raw_pbp, list):
            _stage_pbp_list(raw_pbp, staged_pbp)
        _stage_upload(manifest_obj, staged_uploads)
        for u in doc.get("recent_uploads") or []:
            _stage_upload(u, staged_uploads)
    else:
        raise ValueError(f"Unsupported bundle format: {path.name!r} (expected .zip or .json.gz)")

    sanitize.assert_no_forbidden_keys({
        "profile_matches": [m for _, _, m in staged_profiles.values()],
        "vbr_replays": [v for _, v in staged_vbr.values()],
        "pbp_rallies": list(staged_pbp.values()),
    })

    profile_added = profile_updated = 0
    vbr_added = vbr_updated = 0
    pbp_sessions_updated = 0
    pbp_deleted = False
    uploads_added = 0
    now_iso = _utc_now_iso()

    with conn:
        for mkey, (ts_int, rich, m) in staged_profiles.items():
            rich_json, m_json = _dumps_compact(list(rich)), _dumps_compact(m)
            row = conn.execute("SELECT richness_json, match_json FROM profile_matches WHERE match_key = ?", (mkey,)).fetchone()
            if row is None:
                conn.execute("INSERT INTO profile_matches (match_key, ts_int, richness_json, match_json) VALUES (?, ?, ?, ?)", (mkey, ts_int, rich_json, m_json))
                profile_added += 1
            elif rich >= (old_rich := tuple(json.loads(row[0]))) and (rich > old_rich or m_json != row[1]):
                conn.execute("UPDATE profile_matches SET ts_int = ?, richness_json = ?, match_json = ? WHERE match_key = ?", (ts_int, rich_json, m_json, mkey))
                profile_updated += 1

        for rkey, (vbr_ts, item) in staged_vbr.items():
            ev_count = len(item["events"])
            row = conn.execute("SELECT event_count FROM vbr_replays WHERE replay_key = ?", (rkey,)).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO vbr_replays (replay_key, file_name, mtime_utc, mtime_ts, event_count, meta_json, slots_json, events_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (rkey, item["file"], item["mtime_utc"], float(vbr_ts), ev_count, _dumps_compact(item["meta"]), _dumps_compact(item["slots"]), _dumps_compact(item["events"])),
                )
                vbr_added += 1
            elif ev_count > int(row[0]):
                conn.execute(
                    "UPDATE vbr_replays SET file_name = ?, mtime_utc = ?, mtime_ts = ?, event_count = ?, meta_json = ?, slots_json = ?, events_json = ? WHERE replay_key = ?",
                    (item["file"], item["mtime_utc"], float(vbr_ts), ev_count, _dumps_compact(item["meta"]), _dumps_compact(item["slots"]), _dumps_compact(item["events"]), rkey),
                )
                vbr_updated += 1

        for sk, rs in staged_pbp.items():
            if not rs:
                continue
            updated, deleted = _upsert_pbp_session(conn, sk, str(rs[0].get("src") or "archive"), rs)
            pbp_sessions_updated += int(updated)
            pbp_deleted = pbp_deleted or deleted

        for (id_key, at), (nm, sid4) in staged_uploads.items():
            exists = conn.execute("SELECT 1 FROM recent_uploads WHERE identity_key = ? AND uploaded_at = ?", (id_key, at)).fetchone()
            conn.execute(
                "INSERT INTO recent_uploads (identity_key, uploaded_at, name, sid4) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(identity_key, uploaded_at) DO UPDATE SET name = excluded.name, sid4 = excluded.sid4",
                (id_key, at, nm, sid4),
            )
            uploads_added += int(exists is None)

        conn.execute("INSERT OR REPLACE INTO ingested_bundles (sha256, source_name, ingested_at_utc) VALUES (?, ?, ?)", (digest, path.name, now_iso))
        conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('updated_at_utc', ?)", (now_iso,))

    if pbp_deleted:
        conn.execute("VACUUM")
    _clear_conn_read_caches(conn)
    pbp_rallies_total = int(conn.execute("SELECT COUNT(*) FROM pbp_rallies").fetchone()[0])
    return {
        "skipped": 0, "profile_matches_added": profile_added, "profile_matches_updated": profile_updated,
        "vbr_added": vbr_added, "vbr_updated": vbr_updated, "pbp_sessions_updated": pbp_sessions_updated,
        "pbp_rallies_total": pbp_rallies_total, "recent_uploads_added": uploads_added,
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
    def _load(conn: sqlite3.Connection) -> list[tuple[str, dict[str, Any]]]:
        rows = conn.execute(
            "SELECT match_json FROM profile_matches ORDER BY ts_int, match_key"
        ).fetchall()
        if not rows:
            return []
        return [
            (
                f"{CORPUS_DB_FILENAME}:profile_matches",
                {"profiles": [{"match_history": [json.loads(r[0]) for r in rows]}]},
            )
        ]

    return list(_cached_sqlite_read("profile_blobs", db_path, _load))


def _as_seed_int(raw: Any) -> int | None:
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str):
        s = raw.strip()
        if s and s.lstrip("-").isdigit() and s != "-":
            return int(s)
    return None


def _read_vbr_pbp_cache_meta(conn: sqlite3.Connection) -> tuple[bool, dict[str, int], dict[str, int]]:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (VBR_PBP_CACHE_META_KEY,)).fetchone()
    if row is None:
        return False, {}, {}
    try:
        doc = json.loads(row[0])
    except (TypeError, ValueError):
        return False, {}, {}
    if not isinstance(doc, dict) or doc.get("ver") != VBR_PBP_CACHE_VER:
        return False, {}, {}
    raw_seeds = doc.get("seeds") if isinstance(doc.get("seeds"), dict) else {}
    raw_empty = doc.get("empty") if isinstance(doc.get("empty"), dict) else {}
    return (
        True,
        {str(k): int(v) for k, v in raw_seeds.items() if not isinstance(v, bool) and isinstance(v, int)},
        {str(k): int(v) for k, v in raw_empty.items() if not isinstance(v, bool) and isinstance(v, int)},
    )


def _clear_conn_read_caches(conn: sqlite3.Connection) -> None:
    db_row = conn.execute("PRAGMA database_list").fetchone()
    if db_row and db_row[2]:
        clear_read_caches(pathlib.Path(str(db_row[2])))


def _iter_vbr_rows_for_keys(conn: sqlite3.Connection, keys: list[str]):
    for i in range(0, len(keys), _SQL_IN_CHUNK):
        chunk = keys[i : i + _SQL_IN_CHUNK]
        ph = ",".join("?" * len(chunk))
        yield from conn.execute(
            f"SELECT replay_key, file_name, mtime_ts, event_count, meta_json, slots_json, events_json "
            f"FROM vbr_replays WHERE replay_key IN ({ph})",
            chunk,
        )


def _vbr_max_ev_by_seed(conn: sqlite3.Connection) -> dict[int, int]:
    out: dict[int, int] = {}
    for raw_seed, ev_n in conn.execute("SELECT json_extract(meta_json, '$.match_seed'), event_count FROM vbr_replays"):
        if (s := _as_seed_int(raw_seed)) is not None and (s not in out or int(ev_n) > out[s]):
            out[s] = int(ev_n)
    return out


def iter_sqlite_vbr_entries(db_path: pathlib.Path) -> list[tuple[str, float, dict[str, Any], list[Any], list[Any]]]:
    """Return VBR replay entries sorted deterministically by replay_key."""
    def _load(conn: sqlite3.Connection) -> list[tuple[str, float, dict[str, Any], list[Any], list[Any]]]:
        rows = conn.execute("SELECT file_name, mtime_ts, meta_json, slots_json, events_json FROM vbr_replays ORDER BY replay_key").fetchall()
        return [(f"{CORPUS_DB_FILENAME}:{fn}", float(mt), json.loads(mj), json.loads(sj), json.loads(ej)) for fn, mt, mj, sj, ej in rows]

    return list(_cached_sqlite_read("vbr_entries", db_path, _load))


def iter_sqlite_vbr_match_entries(db_path: pathlib.Path) -> list[tuple[str, float, dict[str, Any], list[Any], list[Any]]]:
    """Return VBR entries with only 'point' and 'seat' events extracted via SQLite json_each."""
    def _load(conn: sqlite3.Connection) -> list[tuple[str, float, dict[str, Any], list[Any], list[Any]]]:
        rows = conn.execute(
            "SELECT file_name, mtime_ts, meta_json, slots_json, "
            "COALESCE((SELECT json_group_array(json(value)) FROM ("
            "SELECT key, value FROM json_each(vbr_replays.events_json) "
            "WHERE type = 'object' AND json_extract(value, '$.k') IN ('point', 'seat') ORDER BY key)), '[]') "
            "FROM vbr_replays ORDER BY replay_key"
        ).fetchall()
        return [(f"{CORPUS_DB_FILENAME}:{fn}", float(mt), json.loads(mj), json.loads(sj), json.loads(ej)) for fn, mt, mj, sj, ej in rows]

    return list(_cached_sqlite_read("vbr_match_entries", db_path, _load))


def get_cached_vbr_pbp_seeds(db_path: pathlib.Path) -> set[int]:
    """Return match_seeds whose VBR PBP reconstruction is cached at VBR_PBP_CACHE_VER and matches event_count."""
    conn = _open_existing_db(db_path)
    try:
        valid, cached_seeds, cached_empty = _read_vbr_pbp_cache_meta(conn)
        if not valid or (not cached_seeds and not cached_empty):
            return set()
        max_ev = _vbr_max_ev_by_seed(conn)
        vbr_sess = {
            sk for (sk,) in conn.execute("SELECT session_key FROM pbp_sessions WHERE src = 'vbr' AND rally_count > 0")
        }
    finally:
        conn.close()
    out: set[int] = set()
    for sk_str, cached_ev in cached_seeds.items():
        if (s := _as_seed_int(sk_str)) is not None and max_ev.get(s) == cached_ev and f"seed:{s}" in vbr_sess:
            out.add(s)
    for sk_str, cached_ev in cached_empty.items():
        if (s := _as_seed_int(sk_str)) is not None and max_ev.get(s) == cached_ev:
            out.add(s)
    return out


def iter_sqlite_vbr_entries_uncached(db_path: pathlib.Path, skip_seeds: set[int]) -> list[tuple[str, float, dict[str, Any], list[Any], list[Any]]]:
    """Return full VBR entries excluding rows whose integer match_seed is in skip_seeds."""
    if not skip_seeds:
        return iter_sqlite_vbr_entries(db_path)
    conn = _open_existing_db(db_path)
    try:
        keep_keys = [
            rk for rk, raw_seed in conn.execute("SELECT replay_key, json_extract(meta_json, '$.match_seed') FROM vbr_replays ORDER BY replay_key")
            if (s := _as_seed_int(raw_seed)) is None or s not in skip_seeds
        ]
        if not keep_keys:
            return []
        by_key = {
            rk: (f"{CORPUS_DB_FILENAME}:{fn}", float(mt), json.loads(mj), json.loads(sj), json.loads(ej))
            for rk, fn, mt, _ev_n, mj, sj, ej in _iter_vbr_rows_for_keys(conn, keep_keys)
        }
        return [by_key[rk] for rk in keep_keys]
    finally:
        conn.close()


def cache_vbr_pbp_rallies(
    conn: sqlite3.Connection,
    sid_latest: dict[str, str] | None = None,
    name_to_sid: dict[str, str] | None = None,
) -> dict[str, int]:
    """Persist missing/updated src='vbr' PBP rallies in SQLite without overwriting full-contact sessions."""
    valid, cached_seeds, cached_empty = _read_vbr_pbp_cache_meta(conn)
    existing_sess = {
        sk: (str(src), int(rc)) for sk, src, rc in conn.execute("SELECT session_key, src, rally_count FROM pbp_sessions")
    }
    rows_by_seed: dict[int, list[tuple[str, int]]] = {}
    max_ev: dict[int, int] = {}
    blk_seeds: set[int] = set()
    for rk, ev_n, raw_seed, b_attr in conn.execute("SELECT replay_key, event_count, json_extract(meta_json, '$.match_seed'), json_extract(meta_json, '$.blk_attr') FROM vbr_replays ORDER BY replay_key"):
        if (s := _as_seed_int(raw_seed)) is None:
            continue
        ev_i = int(ev_n)
        rows_by_seed.setdefault(s, []).append((rk, ev_i))
        if s not in max_ev or ev_i > max_ev[s]:
            max_ev[s] = ev_i
        if b_attr:
            blk_seeds.add(s)

    pending_seeds: dict[int, list[str]] = {}
    meta_dirty = not valid
    for s, m_ev in max_ev.items():
        s_str, sess = str(s), existing_sess.get(f"seed:{s}")
        if sess is not None and sess[0] != "vbr":
            if cached_seeds.pop(s_str, None) is not None or cached_empty.pop(s_str, None) is not None:
                meta_dirty = True
            continue
        if sess is not None and sess[1] > 0:
            if cached_seeds.get(s_str) == m_ev and (s not in blk_seeds or ((bo := conn.execute("SELECT json_extract(rally_json, '$.block_ok') FROM pbp_rallies WHERE session_key = ? LIMIT 1", (f"seed:{s}",)).fetchone()) and bo[0])):
                continue
        elif cached_empty.get(s_str) == m_ev:
            continue
        pending_seeds[s] = [rk for rk, _ in rows_by_seed[s]]

    if not pending_seeds and not meta_dirty:
        return {"seeds_checked": 0, "sessions_updated": 0, "rallies_written": 0, "empty_seeds": 0}

    sessions_updated = rallies_written = empty_count = 0
    pbp_deleted = False
    reconstructed: dict[int, list[dict[str, Any]]] = {}
    if pending_seeds:
        import ingest as ing
        import vbr_pbp

        if sid_latest is None or name_to_sid is None:
            p_rows = conn.execute("SELECT match_json FROM profile_matches ORDER BY ts_int, match_key").fetchall()
            blobs = [(f"{CORPUS_DB_FILENAME}:profile_matches", {"profiles": [{"match_history": [json.loads(r[0]) for r in p_rows]}]})] if p_rows else []
            sid_latest, _, name_to_sid = ing.build_identity_maps(blobs) if blobs else ({}, {}, {})
        all_keys = [rk for rks in pending_seeds.values() for rk in rks]
        key_to_seed = {rk: s for s, rks in pending_seeds.items() for rk in rks}
        best: dict[int, tuple[tuple[int, int], list[dict[str, Any]]]] = {}
        for rk, fn, mt, ev_n, mj, sj, ej in _iter_vbr_rows_for_keys(conn, all_keys):
            s = key_to_seed[rk]
            rs, _ = vbr_pbp.reconstruct_with_stats(fn, float(mt), json.loads(mj), json.loads(sj), json.loads(ej), sid_latest, name_to_sid)
            rank = (int(bool(rs and rs[0].get("block_ok"))), len(rs), int(ev_n))
            if s not in best or rank > best[s][0]:
                best[s] = (rank, [sanitize.strip_forbidden_keys(r) for r in rs])
        sanitize.assert_no_forbidden_keys([pair[1] for pair in best.values()])
        reconstructed = {s: pair[1] for s, pair in best.items()}

    now_iso = _utc_now_iso()
    with conn:
        for s, rs in reconstructed.items():
            sk, s_str, m_ev = f"seed:{s}", str(s), max_ev[s]
            row = conn.execute("SELECT src, rally_count FROM pbp_sessions WHERE session_key = ?", (sk,)).fetchone()
            if row is not None and str(row[0]) != "vbr":
                cached_seeds.pop(s_str, None)
                cached_empty.pop(s_str, None)
                continue
            if rs:
                prev_bo = row is not None and conn.execute("SELECT json_extract(rally_json, '$.block_ok') FROM pbp_rallies WHERE session_key = ? LIMIT 1", (sk,)).fetchone()
                if row is None or len(rs) > int(row[1]) or (bool(rs[0].get("block_ok")) and not (prev_bo and prev_bo[0])):
                    updated, deleted = _upsert_pbp_session(conn, sk, "vbr", rs)
                    if updated:
                        pbp_deleted = pbp_deleted or deleted
                        sessions_updated += 1
                        rallies_written += len(rs)
                cached_seeds[s_str] = m_ev
                cached_empty.pop(s_str, None)
            elif row is not None and int(row[1]) > 0:
                cached_seeds[s_str] = m_ev
                cached_empty.pop(s_str, None)
            else:
                cached_empty[s_str] = m_ev
                cached_seeds.pop(s_str, None)
                empty_count += 1
        meta_payload: dict[str, Any] = {"ver": VBR_PBP_CACHE_VER, "seeds": cached_seeds}
        if cached_empty:
            meta_payload["empty"] = cached_empty
        conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (VBR_PBP_CACHE_META_KEY, _dumps_compact(meta_payload)))
        if sessions_updated:
            conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('updated_at_utc', ?)", (now_iso,))

    if pbp_deleted:
        conn.execute("VACUUM")
    _clear_conn_read_caches(conn)
    return {"seeds_checked": len(pending_seeds), "sessions_updated": sessions_updated, "rallies_written": rallies_written, "empty_seeds": empty_count}


def iter_sqlite_pbp_rallies(db_path: pathlib.Path) -> list[dict[str, Any]]:
    """Return all archived contact-only PBP rally dicts ordered deterministically by (session_key, rally_idx)."""
    def _load(conn: sqlite3.Connection) -> list[dict[str, Any]]:
        rows = conn.execute(
            "SELECT rally_json FROM pbp_rallies ORDER BY session_key, rally_idx"
        ).fetchall()
        return [json.loads(r[0]) for r in rows]

    return list(_cached_sqlite_read("pbp_rallies", db_path, _load))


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


def _is_allowed_mode_team(mode: str, team_a: list[str], team_b: list[str], cpu_key: str) -> bool:
    if mode not in ("4v4", "5v5"):
        return False
    n = int(mode.split("v")[0])
    pad_a = list(team_a) + [cpu_key] * max(0, n - len(team_a))
    pad_b = list(team_b) + [cpu_key] * max(0, n - len(team_b))
    return pad_a.count(cpu_key) <= 1 and pad_b.count(cpu_key) <= 1


def count_allowed_pbp_rallies(db_path: pathlib.Path) -> int:
    """Count 4v4/5v5 rallies with at most 1 CPU per side using SQLite JSON functions (skips contacts)."""
    import ingest as ing

    cpu = ing.CPU_KEY
    pos_arr = "CASE WHEN json_type(rally_json, '$.team_pos') = 'array' THEN json_extract(rally_json, '$.team_pos') ELSE '[]' END"
    neg_arr = "CASE WHEN json_type(rally_json, '$.team_neg') = 'array' THEN json_extract(rally_json, '$.team_neg') ELSE '[]' END"
    n_expr = "CAST(substr(json_extract(rally_json, '$.mode'), 1, 1) AS INTEGER)"
    sql = (
        f"SELECT COUNT(*) FROM pbp_rallies WHERE json_extract(rally_json, '$.mode') IN ('4v4', '5v5') "
        f"AND ((SELECT COUNT(*) FROM json_each({pos_arr}) WHERE value = ?) + MAX(0, {n_expr} - json_array_length({pos_arr}))) <= 1 "
        f"AND ((SELECT COUNT(*) FROM json_each({neg_arr}) WHERE value = ?) + MAX(0, {n_expr} - json_array_length({neg_arr}))) <= 1"
    )
    conn = _open_existing_db(db_path)
    try:
        return int(conn.execute(sql, (cpu, cpu)).fetchone()[0])
    finally:
        conn.close()


def verify_against_prev_db(prev_db: pathlib.Path, meta: dict[str, Any]) -> None:
    """Verify Gold match and rally counts did not drop >5% relative to prev_db."""
    import ingest as ing

    _open_existing_db(prev_db).close()
    blobs = iter_sqlite_profile_blobs(prev_db)
    sid_latest, _, name_to_sid = ing.build_identity_maps(blobs) if blobs else ({}, {}, {})
    prof_recs = ing.load_profile_matches(blobs, sid_latest, name_to_sid)[0] if blobs else []
    vbr_recs = [
        rec for src_id, mt_ts, vm, sl, ev in iter_sqlite_vbr_match_entries(prev_db)
        if (rec := ing.match_from_vbr_parsed(src_id, mt_ts, vm, sl, ev, sid_latest, name_to_sid)[0]) is not None
    ]
    prev_matches, _ = ing.verify_and_deduplicate(prof_recs, vbr_recs, [])
    prev_mmr = sum(1 for m in prev_matches if _is_allowed_mode_team(m.mode, m.team_a, m.team_b, ing.CPU_KEY))
    prev_pbp = count_allowed_pbp_rallies(prev_db)
    if prev_mmr > 0 and int(meta.get("mmr_matches", 0)) < int(prev_mmr * 0.95):
        raise AssertionError(f"Catastrophic >5% drop in mmr_matches vs {prev_db}: {prev_mmr} -> {meta.get('mmr_matches')}")
    if prev_pbp > 0 and int(meta.get("pbp_rallies", 0)) < int(prev_pbp * 0.95):
        raise AssertionError(f"Catastrophic >5% drop in pbp_rallies vs {prev_db}: {prev_pbp} -> {meta.get('pbp_rallies')}")
