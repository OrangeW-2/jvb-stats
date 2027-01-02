"""Normalized, incrementally updatable SQLite Silver corpus (jvb.sqlite / corpus/jvb.sqlite.zst)."""

from __future__ import annotations

import contextlib
import datetime as dt
import gc
import hashlib
import io
import json
import pathlib
import sqlite3
import tempfile
import time
import zipfile
from typing import Any

import zstandard as zstd

import corpus_checks as _cc
import r2_sync
import sanitize
import vbr_reader

SCHEMA_VERSION = 1
VERIFY_COUNTS_VER = _cc.VERIFY_COUNTS_VER
VBR_PBP_CACHE_V8 = "v8"
VBR_PBP_CACHE_VER = "v9"
VBR_PBP_CACHE_META_KEY = "vbr_pbp_cache_meta"
_SQL_IN_CHUNK = 900
CORPUS_DB_FILENAME = "jvb.sqlite"
CORPUS_R2_KEY = "corpus/jvb.sqlite.zst"
CORPUS_PREV_R2_KEY = "corpus/jvb.sqlite.prev.zst"

SQLITE_MAGIC = b"SQLite format 3\x00"
DEFAULT_ZSTD_LEVEL = 3
DEFAULT_MAX_DECOMP_BYTES = 8 * 1024 * 1024 * 1024
MAX_ZIP_TOTAL_DECOMP_BYTES = 128 * 1024 * 1024
MANIFEST_MAX_BYTES = 262144
STREAM_CHUNK_BYTES = 1024 * 1024

VBR_RAW_KEEP_EVENTS = frozenset(
    {"point", "seat", "combo", "burst", "bigspike", "fx_impact", "combo_burst", "shock", "float", "sfx", "gust", "fsquash", "crack"}
)
VBR_KEEP_META = frozenset({
    "online", "practice", "home_sets", "away_sets", "team_size", "stage", "match_seed",
    "recorded_at", "duration", "set_points", "sets_to_win", "home_score", "away_score",
    "blk_attr", "snap_ver", "half_w", "half_l", "court_tape", "has_tape",
})
VBR_PBP_SFX_ALLOW = frozenset({
    "spike", "swing", "hit_soft", "hit_medium", "hit_hard", "block_hard", "block_soft", "block_break",
})
VBR_PBP_PRESENCE_KINDS = frozenset({"shock"})
_VBR_FX_KINDS = frozenset({"bigspike", "fx_impact", "combo_burst", "gust", "fsquash", "crack"})
_VBR_P_FIELDS = {k: f"{k}.p" for k in _VBR_FX_KINDS}
_VBR_VEC_FIELDS = {k: f"{k}.{vk}" for k, vk in sanitize.VBR_COORD_VEC_KEYS.items()}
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
    event_count INTEGER NOT NULL, meta_json TEXT NOT NULL, slots_json TEXT NOT NULL, events_json TEXT NOT NULL,
    match_events_json TEXT, snaps_json TEXT, coord_count INTEGER, has_spatial INTEGER
);
CREATE TABLE IF NOT EXISTS pbp_sessions (
    session_key TEXT PRIMARY KEY, src TEXT NOT NULL, rally_count INTEGER NOT NULL, block_ok INTEGER, allowed_count INTEGER
);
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
        conn.execute("PRAGMA mmap_size = 268435456")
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
        _cc.ensure_compat_columns(conn)
        import pbp_packed_io, portraits
        pbp_packed_io.ensure_cache_tables(conn)
        portraits.ensure_portraits_table(conn)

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
    """Stream a valid SQLite file and return zstd-compressed bytes."""
    path = pathlib.Path(db_path)
    if not path.is_file():
        raise FileNotFoundError(f"SQLite DB not found for compression: {path}")
    size = path.stat().st_size
    buf = io.BytesIO()
    cctx = zstd.ZstdCompressor(level=level, threads=-1)
    with path.open("rb") as fh:
        head = fh.read(len(SQLITE_MAGIC))
        if len(head) < len(SQLITE_MAGIC) or head != SQLITE_MAGIC:
            raise ValueError(f"Refusing to compress non-SQLite file {path} (header={head!r}, size={size})")
        with cctx.stream_writer(buf, closefd=False) as writer:
            writer.write(head)
            while chunk := fh.read(STREAM_CHUNK_BYTES):
                writer.write(chunk)
    return buf.getvalue()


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
    *,
    already_scrubbed: bool = False,
    now_ts: float | None = None,
) -> int:
    scrubbed = blob if already_scrubbed else sanitize.scrub_profile_blob(blob)
    ref_now = time.time() if now_ts is None else now_ts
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
                    ts_val = sanitize.validate_timestamp(cleaned.get("ts"), field="match.ts", now_ts=ref_now)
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


def _strip_nested(val: Any) -> Any:
    vt = type(val)
    if vt in sanitize._PRIMITIVE_TYPES:
        return val
    return sanitize.strip_forbidden_keys(val) if isinstance(val, (dict, list)) else val


def _scrub_vbr_event(ev: dict[str, Any]) -> dict[str, Any] | None:
    kind = ev.get("k")
    raw_t = ev.get("t", 0.0)
    tt = type(raw_t)
    if tt is float:
        t = round(raw_t, 4)
    elif tt is int:
        t = float(raw_t)
    else:
        try:
            t = round(float(raw_t), 4)
        except (TypeError, ValueError):
            t = 0.0
    if kind in VBR_PBP_PRESENCE_KINDS:
        return {"t": t, "k": kind}
    d = ev.get("d")
    if kind in _VBR_FX_KINDS:
        clean_d: dict[str, Any] = {}
        if type(d) is dict or isinstance(d, dict):
            if kind != "fsquash" and (raw_p := d.get("p")) is not None:
                if (p := sanitize.sanitize_vec3(raw_p, field=_VBR_P_FIELDS[kind])) is not None:
                    clean_d["p"] = p
            if kind in sanitize.VBR_COORD_VEC_KEYS:
                vk = sanitize.VBR_COORD_VEC_KEYS[kind]
                if (raw_v := d.get(vk)) is not None:
                    if (v := sanitize.sanitize_vec3(raw_v, field=_VBR_VEC_FIELDS[kind])) is not None:
                        clean_d[vk] = v
            if kind in ("bigspike", "combo_burst"):
                dt_v = d.get("t")
                if type(dt_v) is int:
                    clean_d["t"] = dt_v
            elif kind == "fx_impact":
                if type(hv := d.get("hv")) is bool:
                    clean_d["hv"] = hv
            elif kind == "gust" and "h" in d:
                gh = d["h"]
                if not isinstance(gh, bool) and isinstance(gh, (int, float)):
                    clean_d["h"] = round(sanitize.strict_float(gh, field="gust.h"), 4)
            elif kind == "fsquash" and "s" in d:
                fs = d["s"]
                if not isinstance(fs, bool) and isinstance(fs, (int, float)):
                    clean_d["s"] = round(sanitize.strict_float(fs, field="fsquash.s"), 4)
        return {"t": t, "k": kind, "d": clean_d} if clean_d else {"t": t, "k": kind}
    if type(d) is not dict and not isinstance(d, dict):
        return None
    if kind == "point":
        return {"t": t, "k": kind, "d": {k: _strip_nested(v) for k, v in d.items() if str(k).lower() not in sanitize.FORBIDDEN_KEYS}}
    if kind == "seat":
        return {"t": t, "k": kind, "d": {k: _strip_nested(v) for k, v in d.items() if k in {"s", "bot", "name"}}}
    if kind == "combo":
        return {"t": t, "k": kind, "d": {k: _strip_nested(d[k]) for k in ("s", "n", "f") if k in d}}
    if kind == "burst":
        clean_d = {}
        if "s" in d:
            clean_d["s"] = sanitize.strict_float(d["s"], field="burst.s")
        if (raw_p := d.get("p")) is not None and (p := sanitize.sanitize_vec3(raw_p, field="burst.p")) is not None:
            clean_d["p"] = p
        raw_d = d.get("d")
        if raw_d is not None and (vec := sanitize.sanitize_vec3(raw_d, field="burst.d")) is not None:
            clean_d["d"] = vec
            clean_d["vy"] = vec[1]
            clean_d["vz"] = vec[2]
        else:
            if "vy" in d:
                clean_d["vy"] = round(sanitize.strict_float(d["vy"], field="burst.vy"), 4)
            elif isinstance(raw_d, (list, tuple)) and len(raw_d) > 1:
                clean_d["vy"] = round(sanitize.strict_float(raw_d[1], field="burst.vy"), 4)
            if "vz" in d:
                clean_d["vz"] = round(sanitize.strict_float(d["vz"], field="burst.vz"), 4)
            elif isinstance(raw_d, (list, tuple)) and len(raw_d) > 2:
                clean_d["vz"] = round(sanitize.strict_float(raw_d[2], field="burst.vz"), 4)
        sl_v = d.get("slot")
        if type(sl_v) is int and sl_v >= 0:
            clean_d["slot"] = sl_v
        return {"t": t, "k": kind, "d": clean_d}
    if kind == "float":
        if d.get("t") != "block broken!":
            return None
        clean_d = {"t": "block broken!"}
        if "s" in d:
            clean_d["s"] = _strip_nested(d["s"])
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


def _scrub_vbr_entry_with_coords(
    fname: str, mtime_val: float | str, meta: dict, slots: list, events: list, snaps: Any = None,
) -> tuple[dict[str, Any], int]:
    clean_events: list[dict[str, Any]] = []
    append_ev = clean_events.append
    coord_count = 0
    for e in events:
        if type(e) is not dict and not isinstance(e, dict):
            continue
        ce = _scrub_vbr_event(e)
        if ce is not None:
            append_ev(ce)
            cd = ce.get("d")
            if cd is not None and ("p" in cd or "d" in cd or "a" in cd):
                if type(cd.get("p")) is list or type(cd.get("d")) is list or type(cd.get("a")) is list:
                    coord_count += 1
    mtime_utc = (
        mtime_val if isinstance(mtime_val, str)
        else dt.datetime.fromtimestamp(mtime_val, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    )
    out: dict[str, Any] = {
        "file": fname,
        "mtime_utc": mtime_utc,
        "meta": {k: _strip_nested(v) for k, v in meta.items() if k in VBR_KEEP_META},
        "slots": [
            {"side": int(s["side"]), "name": str(s.get("name", "")), "is_bot": bool(s.get("is_bot", False)), "slot": _strip_nested(s.get("slot"))}
            for s in slots if isinstance(s, dict) and "side" in s
        ],
        "events": clean_events,
    }
    if snaps is not None:
        clean_snaps = sanitize.sanitize_snaps(snaps)
        if clean_snaps:
            out["snaps"] = clean_snaps
    return out, coord_count


def _scrub_vbr_entry(
    fname: str, mtime_val: float | str, meta: dict, slots: list, events: list, snaps: Any = None,
) -> dict[str, Any]:
    return _scrub_vbr_entry_with_coords(fname, mtime_val, meta, slots, events, snaps=snaps)[0]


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
    *,
    rich_map: dict[str, tuple[int, int, int, int]] | None = None,
    now_ts: float | None = None,
) -> None:
    ref_now = time.time() if now_ts is None else now_ts
    meta = item.get("meta") if isinstance(item.get("meta"), dict) else {}
    slots = item.get("slots") if isinstance(item.get("slots"), list) else []
    events = item.get("events") if isinstance(item.get("events"), list) else []
    fname = str(item.get("file") or fallback_name)
    raw_rec_at = meta.get("recorded_at")
    if raw_rec_at not in (None, ""):
        if isinstance(raw_rec_at, str):
            sanitize.validate_iso_utc(raw_rec_at, field="vbr.recorded_at", now_ts=ref_now)
        else:
            sanitize.validate_timestamp(raw_rec_at, field="vbr.recorded_at", now_ts=ref_now)
    raw_mtime = item.get("mtime_utc")
    if raw_mtime is not None and str(raw_mtime).strip():
        mtime_val: float | str = sanitize.validate_iso_utc(raw_mtime, field="vbr.mtime_utc", now_ts=ref_now)
    elif fallback_ts > 0.0:
        mtime_val = sanitize.validate_timestamp(fallback_ts, field="vbr.mtime_ts", now_ts=ref_now)
    elif raw_rec_at not in (None, ""):
        mtime_val = (
            sanitize.validate_iso_utc(raw_rec_at, field="vbr.recorded_at", now_ts=ref_now)
            if isinstance(raw_rec_at, str)
            else sanitize.validate_timestamp(raw_rec_at, field="vbr.recorded_at", now_ts=ref_now)
        )
    else:
        raise ValueError(f"VBR entry {fname!r} missing valid mtime_utc/recorded_at timestamp")

    cleaned, coord_count = _scrub_vbr_entry_with_coords(fname, mtime_val, meta, slots, events, snaps=item.get("snaps"))
    vbr_ts = r2_sync._parse_iso_utc_ts(cleaned["mtime_utc"]) or (
        float(mtime_val) if isinstance(mtime_val, (int, float)) else fallback_ts
    )
    vbr_ts = sanitize.validate_timestamp(vbr_ts, field="vbr.mtime_ts", now_ts=ref_now)
    seed = cleaned["meta"].get("match_seed")
    rkey = (
        f"seed:{seed}:{int(vbr_ts // 60)}"
        if seed is not None
        else f"file:{cleaned['file']}:{cleaned['mtime_utc']}"
    )
    new_rich = (
        len(cleaned["events"]),
        coord_count,
        sanitize.vbr_spatial_tier(cleaned["meta"], cleaned.get("snaps")),
        int(cleaned["meta"].get("blk_attr") or 0),
    )
    prev = staged.get(rkey)
    prev_rich = (
        rich_map.get(rkey)
        if rich_map is not None
        else (sanitize.vbr_richness_tuple(prev[1]["events"], prev[1]["meta"], prev[1].get("snaps")) if prev is not None else None)
    )
    if prev is None or prev_rich is None or new_rich > prev_rich:
        staged[rkey] = (vbr_ts, cleaned)
        if rich_map is not None:
            rich_map[rkey] = new_rich


_UNSET = object()


def _upsert_pbp_session(
    conn: sqlite3.Connection,
    sk: str,
    src: str,
    rs: list[dict[str, Any]],
    *,
    existing_row: Any = _UNSET,
) -> tuple[bool, bool]:
    """Upsert a PBP session if new_rank >= old_rank; returns (updated, deleted_old)."""
    import ingest as ing

    row = (
        conn.execute("SELECT src, rally_count FROM pbp_sessions WHERE session_key = ?", (sk,)).fetchone()
        if existing_row is _UNSET else existing_row
    )
    old_rank = sanitize.rally_session_rank(str(row[0]), int(row[1])) if row is not None else (-1, 0)
    if sanitize.rally_session_rank(src, len(rs)) < old_rank:
        return False, False
    cur = conn.execute("DELETE FROM pbp_rallies WHERE session_key = ?", (sk,))
    conn.executemany(
        "INSERT INTO pbp_rallies (session_key, rally_idx, rally_json) VALUES (?, ?, ?)",
        [(sk, idx, _dumps_compact(r)) for idx, r in enumerate(rs)],
    )
    allowed_n = _cc.count_allowed_in_rallies(rs, ing.CPU_KEY)
    conn.execute(
        "INSERT OR REPLACE INTO pbp_sessions (session_key, src, rally_count, block_ok, allowed_count) VALUES (?, ?, ?, ?, ?)",
        (sk, src, len(rs), int(bool(rs and rs[0].get("block_ok"))), allowed_n),
    )
    return True, bool(cur.rowcount and cur.rowcount > 0)


def _stage_pbp_list(
    rallies: list[Any],
    staged: dict[str, list[dict[str, Any]]],
) -> int:
    by_raw_sess: dict[str, list[dict[str, Any]]] = {}
    accepted = 0
    for r in rallies:
        if not isinstance(r, dict):
            continue
        clean_r = sanitize.strip_forbidden_keys(r)
        raw_ts = clean_r.get("ts")
        clean_r["ts"] = sanitize.validate_timestamp(0.0 if raw_ts is None else raw_ts, field="pbp.ts", allow_zero=True)
        by_raw_sess.setdefault(str(clean_r.get("session") or ""), []).append(clean_r)
        accepted += 1
    by_sess: dict[str, list[dict[str, Any]]] = {}
    seed_groups: dict[int, list[tuple[float, list[dict[str, Any]]]]] = {}
    for rs in by_raw_sess.values():
        sd = _as_seed_int(rs[0].get("seed"))
        if sd is None:
            by_sess.setdefault(f"file:{rs[0].get('session', '')}", []).extend(rs)
        else:
            seed_groups.setdefault(sd, []).append((max(float(r["ts"]) for r in rs), rs))
    for sd, items in seed_groups.items():
        clusters = sanitize.cluster_seed_rally_sessions(items)
        use_multi = len(clusters) > 1
        used_sks: set[str] = set()
        for cl in clusters:
            best_rs = max((rs for _, rs in cl), key=lambda rs: sanitize.rally_session_rank(str(rs[0].get("src") or "archive"), len(rs)))
            sk_ts = min(ts for ts, _ in cl)
            sk = sanitize.vbr_cluster_session_key(sd, use_multi, sk_ts)
            while sk in used_sks:
                sk_ts += 1.0
                sk = sanitize.vbr_cluster_session_key(sd, True, sk_ts)
            used_sks.add(sk)
            by_sess[sk] = best_rs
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
    vacuum: bool = True,
    count_pbp: bool = True,
    manage_txn: bool = True,
    manifest_out: dict[str, Any] | None = None,
) -> dict[str, int]:
    """Ingest a .zip or .json.gz bundle atomically into the SQLite Silver corpus."""
    path = pathlib.Path(bundle_path)
    if not path.is_file():
        raise FileNotFoundError(f"Bundle not found: {path}")

    digest = _sha256_file(path)
    if skip_if_seen and conn.execute("SELECT 1 FROM ingested_bundles WHERE sha256 = ?", (digest,)).fetchone() is not None:
        return {k: 0 for k in ("profile_matches_added", "profile_matches_updated", "vbr_added", "vbr_updated", "pbp_sessions_updated", "pbp_rallies_total", "recent_uploads_added", "pbp_deleted", "portraits_updated")} | {"skipped": 1}

    staged_profiles: dict[str, tuple[int, tuple[int, int, int, int], dict[str, Any]]] = {}
    staged_vbr: dict[str, tuple[float, dict[str, Any]]] = {}
    staged_vbr_rich: dict[str, tuple[int, int, int, int]] = {}
    staged_pbp: dict[str, list[dict[str, Any]]] = {}
    staged_uploads: dict[tuple[str, str], tuple[str, str]] = {}
    staged_portrait: dict[str, Any] | None = None
    ref_now = time.time()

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
            import portraits
            man_sid = man_at = ""
            if (man_nm := r2_sync.find_zip_member(zf, "manifest.json")) is not None:
                man_doc = sanitize.loads_strict_json(_read_zip_capped(zf, man_nm, MANIFEST_MAX_BYTES))
                if isinstance(man_doc, dict):
                    if man_doc.get("collected_at_utc") not in (None, ""):
                        man_at = sanitize.validate_iso_utc(man_doc["collected_at_utc"], field="manifest.collected_at_utc", now_ts=ref_now)
                    man_sid = str(man_doc.get("player_sid") or "").strip()
                    man_at = man_at or str(man_doc.get("submitted_at_utc") or "").strip()
                    if manifest_out is not None:
                        manifest_out.update({"player_name": str(man_doc.get("player_name") or "").strip(), "player_sid": man_sid, "collected_at_utc": man_at})
                _stage_upload(man_doc, staged_uploads)
            staged_portrait = portraits.stage_zip_portraits(zf, _read_zip_capped, man_sid, man_at)

            zip_records = 0
            seen_prof_digests: set[bytes] = set()
            for nm in reversed(r2_sync.iter_zip_profile_members(zf)):
                raw_prof = _read_zip_capped(zf, nm, r2_sync.MAX_ZIP_PROFILE_BYTES)
                p_digest = hashlib.sha256(raw_prof).digest()
                if p_digest in seen_prof_digests:
                    zip_records += 1
                    continue
                seen_prof_digests.add(p_digest)
                blob = sanitize.loads_strict_json(raw_prof)
                if not isinstance(blob, dict):
                    raise ValueError(f"Expected JSON object in {path.name}:{nm}")
                file_staged: dict[str, tuple[int, tuple[int, int, int, int], dict[str, Any]]] = {}
                _stage_profile_blob(blob, file_staged, now_ts=ref_now)
                for mk, val in file_staged.items():
                    prev = staged_profiles.get(mk)
                    if prev is None or val[1] > prev[1]:
                        staged_profiles[mk] = val
                zip_records += 1

            vbr_nm = r2_sync.find_zip_member(zf, "replays/vbr_replays.json")
            if vbr_nm is not None:
                raw_vbr = _read_zip_capped(zf, vbr_nm, r2_sync.MAX_ZIP_VBR_JSON_BYTES)
                entries = sanitize.loads_strict_json(raw_vbr)
                if not isinstance(entries, list):
                    raise ValueError(f"Expected JSON array in {path.name}:replays/vbr_replays.json")
                for item in entries:
                    if isinstance(item, dict):
                        _stage_vbr_item(item, f"{path.name}.vbr", 0.0, staged_vbr, rich_map=staged_vbr_rich, now_ts=ref_now)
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
                        raw_bytes, keep_event_kinds=VBR_RAW_KEEP_EVENTS,
                        keep_sfx_names=VBR_PBP_SFX_ALLOW, skip_d_kinds=VBR_PBP_PRESENCE_KINDS,
                    )
                    _stage_vbr_item(
                        {"file": nm, "meta": meta, "slots": slots, "events": events},
                        nm,
                        mt_ts,
                        staged_vbr,
                        rich_map=staged_vbr_rich,
                        now_ts=ref_now,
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
            iso_col = sanitize.validate_iso_utc(manifest_obj["collected_at_utc"], field="manifest.collected_at_utc", now_ts=ref_now)
            collected_ts = r2_sync._parse_iso_utc_ts(iso_col)
        if manifest_out is not None and isinstance(manifest_obj, dict):
            manifest_out.update({
                "player_name": str(manifest_obj.get("player_name") or "").strip(),
                "player_sid": str(manifest_obj.get("player_sid") or "").strip(),
                "collected_at_utc": str(manifest_obj.get("collected_at_utc") or manifest_obj.get("submitted_at_utc") or "").strip(),
            })
        for pb in _extract_profile_blobs_from_doc(doc):
            _stage_profile_blob(pb, staged_profiles, already_scrubbed=True, now_ts=ref_now)
        for item in doc.get("vbr_replays") or []:
            if isinstance(item, dict):
                _stage_vbr_item(item, f"{path.name}.vbr", collected_ts, staged_vbr, rich_map=staged_vbr_rich, now_ts=ref_now)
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

    now_iso = _utc_now_iso()
    import portraits as _portraits
    with (conn if manage_txn else contextlib.nullcontext()):
        (
            profile_added, profile_updated, vbr_added, vbr_updated,
            pbp_sessions_updated, pbp_deleted, uploads_added,
        ) = _cc.upsert_staged_tables(
            conn, staged_profiles, staged_vbr, staged_vbr_rich, staged_pbp, staged_uploads,
            digest=digest, source_name=path.name, now_iso=now_iso, chunk_size=_SQL_IN_CHUNK,
        )
        portraits_updated = _portraits.upsert_staged_portrait(conn, staged_portrait)

    if pbp_deleted and vacuum and manage_txn:
        conn.execute("VACUUM")
    _clear_conn_read_caches(conn)
    pbp_rallies_total = int(conn.execute("SELECT COUNT(*) FROM pbp_rallies").fetchone()[0]) if count_pbp else 0
    return {
        "skipped": 0, "profile_matches_added": profile_added, "profile_matches_updated": profile_updated,
        "vbr_added": vbr_added, "vbr_updated": vbr_updated, "pbp_sessions_updated": pbp_sessions_updated,
        "pbp_rallies_total": pbp_rallies_total, "recent_uploads_added": uploads_added, "pbp_deleted": int(pbp_deleted),
        "portraits_updated": portraits_updated,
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
    """Return VBR entries with only 'point' and 'seat' events, reading match_events_json when available."""
    return list(_cached_sqlite_read("vbr_match_entries", db_path, _cc.load_vbr_match_rows))


def get_cached_vbr_pbp_seeds(db_path: pathlib.Path) -> set[int]:
    """Return match_seeds whose VBR PBP reconstruction is cached at VBR_PBP_CACHE_VER and matches richness."""
    conn = _open_existing_db(db_path)
    try:
        return _cc.get_cached_vbr_pbp_seeds_conn(conn)
    finally:
        conn.close()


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


def iter_sqlite_pbp_rallies(db_path: pathlib.Path) -> list[dict[str, Any]]:
    """Return all archived contact-only PBP rally dicts ordered deterministically by (session_key, rally_idx)."""
    conn = _open_existing_db(db_path)
    try:
        rows = conn.execute("SELECT rally_json FROM pbp_rallies ORDER BY session_key, rally_idx").fetchall()
    finally:
        conn.close()
    loads = json.loads
    was_gc = gc.isenabled()
    gc.disable()
    try:
        return [loads(r[0]) for r in rows]
    finally:
        if was_gc:
            gc.enable()


def iter_sqlite_recent_uploads(db_path: pathlib.Path, limit: int | None = 30) -> list[dict[str, str]]:
    """Return the latest `limit` upload records (or all when limit is None) ordered by (at, name, sid4)."""
    if limit is not None and limit <= 0:
        return []
    conn = _open_existing_db(db_path)
    try:
        rows = conn.execute(
            "SELECT name, sid4, uploaded_at FROM recent_uploads ORDER BY uploaded_at, name, sid4"
        ).fetchall()
    finally:
        conn.close()
    out = [{"name": nm, "sid4": sid4, "at": at} for nm, sid4, at in rows]
    return out if limit is None else out[-limit:]


def _is_allowed_mode_team(mode: str, team_a: list[str], team_b: list[str], cpu_key: str) -> bool:
    if mode not in ("4v4", "5v5"):
        return False
    n = int(mode.split("v")[0])
    pad_a = list(team_a) + [cpu_key] * max(0, n - len(team_a))
    pad_b = list(team_b) + [cpu_key] * max(0, n - len(team_b))
    return pad_a.count(cpu_key) <= 1 and pad_b.count(cpu_key) <= 1


backfill_compat_columns = _cc.backfill_compat_columns
cache_vbr_pbp_rallies = _cc.cache_vbr_pbp_rallies
count_allowed_pbp_rallies = _cc.count_allowed_pbp_rallies
verify_against_prev_db = _cc.verify_against_prev_db
write_verify_counts_meta = _cc.write_verify_counts_meta
compress_db_zst_checked = _cc.compress_db_zst_checked
