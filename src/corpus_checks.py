"""Schema compatibility, VBR PBP caching, zstd round-trip checks, and prev-DB verification for corpus_db."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
import pathlib
import sqlite3
from typing import Any

import zstandard as zstd

import sanitize

VERIFY_COUNTS_VER = 1
VERIFY_COUNTS_META_KEY = "verify_counts"
_MATCH_EVENT_KINDS = frozenset({"point", "seat"})
_VACUUM_MIN_FREELIST_PAGES = 256  # >= ~1 MB at 4 KiB page size
_VACUUM_MIN_FREELIST_RATIO_DENOM = 20  # >= 5% of total pages
_ALLOWED_RALLY_WHERE_SQL = (
    "json_extract(rally_json, '$.mode') IN ('4v4', '5v5') "
    "AND ("
    "  CASE WHEN instr(rally_json, ?) = 0 THEN 0 "
    "       WHEN json_type(rally_json, '$.team_pos') = 'array' "
    "       THEN (SELECT COUNT(*) FROM json_each(rally_json, '$.team_pos') WHERE type = 'text' AND value = ?) "
    "       ELSE 0 END"
    "  + MAX(0, CAST(substr(json_extract(rally_json, '$.mode'), 1, 1) AS INTEGER) "
    "    - CASE WHEN json_type(rally_json, '$.team_pos') = 'array' THEN json_array_length(rally_json, '$.team_pos') ELSE 0 END)"
    ") <= 1 "
    "AND ("
    "  CASE WHEN instr(rally_json, ?) = 0 THEN 0 "
    "       WHEN json_type(rally_json, '$.team_neg') = 'array' "
    "       THEN (SELECT COUNT(*) FROM json_each(rally_json, '$.team_neg') WHERE type = 'text' AND value = ?) "
    "       ELSE 0 END"
    "  + MAX(0, CAST(substr(json_extract(rally_json, '$.mode'), 1, 1) AS INTEGER) "
    "    - CASE WHEN json_type(rally_json, '$.team_neg') = 'array' THEN json_array_length(rally_json, '$.team_neg') ELSE 0 END)"
    ") <= 1"
)


def has_column(conn: sqlite3.Connection, table: str, column: str) -> bool:
    """Return True if table contains column."""
    return any(str(row[1]) == column for row in conn.execute(f"PRAGMA table_info({table})"))


def ensure_compat_columns(conn: sqlite3.Connection) -> None:
    """Idempotently add optional fast-path and spatial columns without bumping SCHEMA_VERSION."""
    existing_by_tbl: dict[str, set[str]] = {}
    for table, col, ctype in (
        ("vbr_replays", "match_events_json", "TEXT"),
        ("vbr_replays", "snaps_json", "TEXT"),
        ("vbr_replays", "coord_count", "INTEGER"),
        ("vbr_replays", "has_spatial", "INTEGER"),
        ("pbp_sessions", "block_ok", "INTEGER"),
        ("pbp_sessions", "allowed_count", "INTEGER"),
    ):
        cols = existing_by_tbl.get(table)
        if cols is None:
            cols = {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}
            existing_by_tbl[table] = cols
        if col not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ctype}")
            cols.add(col)


def should_vacuum(conn: sqlite3.Connection) -> bool:
    """Return True if dead freelist pages are >= 5% of DB or >= 256 pages (~1 MB)."""
    freelist = int(conn.execute("PRAGMA freelist_count").fetchone()[0])
    if freelist <= 0:
        return False
    page_count = int(conn.execute("PRAGMA page_count").fetchone()[0])
    return freelist >= _VACUUM_MIN_FREELIST_PAGES or freelist * _VACUUM_MIN_FREELIST_RATIO_DENOM >= page_count


def count_allowed_in_rallies(rallies: list[dict[str, Any]], cpu_key: str) -> int:
    """Count 4v4/5v5 rallies with at most 1 CPU per side in a list of rally dicts."""
    n_ok = 0
    for r in rallies:
        mode = r.get("mode")
        if mode == "4v4":
            n = 4
        elif mode == "5v5":
            n = 5
        else:
            continue
        tp = r.get("team_pos")
        tn = r.get("team_neg")
        if isinstance(tp, list):
            ca = sum(1 for x in tp if type(x) is str and x == cpu_key) + max(0, n - len(tp))
        else:
            ca = n
        if ca > 1:
            continue
        if isinstance(tn, list):
            cb = sum(1 for x in tn if type(x) is str and x == cpu_key) + max(0, n - len(tn))
        else:
            cb = n
        if cb <= 1:
            n_ok += 1
    return n_ok


def filter_match_events(events: list[Any]) -> list[dict[str, Any]]:
    """Return only match-level ('point' and 'seat') events from a VBR event list."""
    return [e for e in events if isinstance(e, dict) and e.get("k") in _MATCH_EVENT_KINDS]


def backfill_compat_columns(conn: sqlite3.Connection) -> dict[str, int]:
    """Populate NULL match_events_json, coord_count/has_spatial, and pbp_sessions.block_ok/allowed_count rows."""
    import corpus_db as cdb
    import ingest as ing

    ensure_compat_columns(conn)
    vbr_rows = conn.execute(
        "SELECT replay_key, events_json, snaps_json, match_events_json, coord_count, has_spatial "
        "FROM vbr_replays WHERE match_events_json IS NULL OR coord_count IS NULL OR has_spatial IS NULL"
    ).fetchall()
    sess_bo_rows = conn.execute(
        "SELECT session_key FROM pbp_sessions WHERE block_ok IS NULL"
    ).fetchall()
    sess_ac_rows = conn.execute(
        "SELECT session_key FROM pbp_sessions WHERE allowed_count IS NULL"
    ).fetchall()
    if not vbr_rows and not sess_bo_rows and not sess_ac_rows:
        return {"vbr_backfilled": 0, "sess_backfilled": 0}

    vbr_updates = []
    for rk, ej, sj, mej, cc, hs in vbr_rows:
        evs = json.loads(ej) if (mej is None or cc is None) else None
        new_mej = mej if mej is not None else cdb._dumps_compact(filter_match_events(evs))
        new_cc = cc if cc is not None else sanitize.vbr_event_coord_count(evs)
        new_hs = hs if hs is not None else int(bool(sj and sj != "[]"))
        vbr_updates.append((new_mej, int(new_cc), int(new_hs), rk))
    sess_updates: list[tuple[int, str]] = []
    if sess_bo_rows:
        bo_by_sk = {
            str(sk): int(bool(bo))
            for sk, bo in conn.execute(
                "SELECT session_key, json_extract(rally_json, '$.block_ok') "
                "FROM pbp_rallies WHERE rally_idx = 0"
            )
        }
        sess_updates = [(bo_by_sk.get(str(sk), 0), str(sk)) for (sk,) in sess_bo_rows]
    ac_updates: list[tuple[int, str]] = []
    if sess_ac_rows:
        ck = ing.CPU_KEY
        ac_by_sk = {
            str(sk): int(cnt)
            for sk, cnt in conn.execute(
                f"SELECT session_key, COUNT(*) FROM pbp_rallies "
                f"WHERE {_ALLOWED_RALLY_WHERE_SQL} GROUP BY session_key",
                (ck, ck, ck, ck),
            )
        }
        ac_updates = [(ac_by_sk.get(str(sk), 0), str(sk)) for (sk,) in sess_ac_rows]

    with conn:
        if vbr_updates:
            conn.executemany(
                "UPDATE vbr_replays SET match_events_json = ?, coord_count = ?, has_spatial = ? WHERE replay_key = ?",
                vbr_updates,
            )
        if sess_updates:
            conn.executemany(
                "UPDATE pbp_sessions SET block_ok = ? WHERE session_key = ?",
                sess_updates,
            )
        if ac_updates:
            conn.executemany(
                "UPDATE pbp_sessions SET allowed_count = ? WHERE session_key = ?",
                ac_updates,
            )
    return {"vbr_backfilled": len(vbr_updates), "sess_backfilled": max(len(sess_updates), len(ac_updates))}


def invalidate_verify_counts(conn: sqlite3.Connection) -> None:
    """Drop cached prev-DB verification counts inside the caller's transaction."""
    conn.execute("DELETE FROM meta WHERE key = ?", (VERIFY_COUNTS_META_KEY,))


def _read_vbr_pbp_cache_meta_ext(
    conn: sqlite3.Connection,
) -> tuple[bool, dict[str, int], dict[str, int], dict[str, int], dict[str, list[int]]]:
    import corpus_db as cdb

    row = conn.execute(
        "SELECT value FROM meta WHERE key = ?", (cdb.VBR_PBP_CACHE_META_KEY,)
    ).fetchone()
    if row is None:
        return False, {}, {}, {}, {}
    try:
        doc = json.loads(row[0])
    except (TypeError, ValueError):
        return False, {}, {}, {}, {}
    if not isinstance(doc, dict) or doc.get("ver") != cdb.VBR_PBP_CACHE_VER:
        return False, {}, {}, {}, {}

    def _int_map(raw: Any) -> dict[str, int]:
        if not isinstance(raw, dict):
            return {}
        return {
            str(k): int(v)
            for k, v in raw.items()
            if not isinstance(v, bool) and isinstance(v, int)
        }

    raw_rich = doc.get("rich") if isinstance(doc.get("rich"), dict) else {}
    rich_map = {
        str(k): [int(x) for x in v[:4]]
        for k, v in raw_rich.items()
        if isinstance(v, list) and len(v) == 4 and all(not isinstance(x, bool) and isinstance(x, int) for x in v)
    }
    return True, _int_map(doc.get("seeds")), _int_map(doc.get("empty")), _int_map(doc.get("blk_done")), rich_map


def vbr_max_rich_by_seed(conn: sqlite3.Connection) -> dict[int, tuple[int, int, int, int]]:
    """Return max richness tuple (ev_count, coord_count, has_spatial, has_blk_attr) per match_seed."""
    import corpus_db as cdb

    has_cc = has_column(conn, "vbr_replays", "coord_count")
    has_sp = has_column(conn, "vbr_replays", "has_spatial")
    sql = (
        "SELECT json_extract(meta_json, '$.match_seed'), event_count, "
        + ("COALESCE(coord_count, 0), " if has_cc else "0, ")
        + ("COALESCE(has_spatial, 0), " if has_sp else "0, ")
        + "json_extract(meta_json, '$.blk_attr') FROM vbr_replays"
    )
    out: dict[int, tuple[int, int, int, int]] = {}
    for raw_seed, ev_n, cc, hs, b_attr in conn.execute(sql):
        if (s := cdb._as_seed_int(raw_seed)) is None:
            continue
        r = (int(ev_n), int(cc or 0), int(hs or 0), int(b_attr or 0))
        if s not in out or r > out[s]:
            out[s] = r
    return out


def cache_vbr_pbp_rallies(
    conn: sqlite3.Connection,
    sid_latest: dict[str, str] | None = None,
    name_to_sid: dict[str, str] | None = None,
    *,
    vacuum: bool = True,
    prof_recs: list[Any] | None = None,
) -> dict[str, int]:
    """Persist missing/updated src='vbr' PBP rallies in SQLite without overwriting full-contact sessions."""
    import corpus_db as cdb

    ensure_compat_columns(conn)
    valid, cached_seeds, cached_empty, cached_blk_done, cached_rich = _read_vbr_pbp_cache_meta_ext(conn)
    existing_sess: dict[str, tuple[str, int]] = {}
    block_ok_by_sess: dict[str, bool] = {}
    null_bo_sess: list[str] = []
    for sk, src, rc, bo in conn.execute("SELECT session_key, src, rally_count, block_ok FROM pbp_sessions"):
        sk_s = str(sk)
        existing_sess[sk_s] = (str(src), int(rc))
        if bo is None:
            null_bo_sess.append(sk_s)
        else:
            block_ok_by_sess[sk_s] = bool(bo)

    if null_bo_sess:
        for i in range(0, len(null_bo_sess), cdb._SQL_IN_CHUNK):
            chunk = null_bo_sess[i : i + cdb._SQL_IN_CHUNK]
            ph = ",".join("?" * len(chunk))
            for sk, bo in conn.execute(
                f"SELECT session_key, json_extract(rally_json, '$.block_ok') "
                f"FROM pbp_rallies WHERE rally_idx = 0 AND session_key IN ({ph})",
                chunk,
            ):
                block_ok_by_sess[str(sk)] = bool(bo)

    rows_by_seed: dict[int, list[str]] = {}
    max_ev: dict[int, int] = {}
    max_rich: dict[int, tuple[int, int, int, int]] = {}
    blk_seeds: set[int] = set()
    for rk, ev_n, cc, hs, raw_seed, b_attr in conn.execute(
        "SELECT replay_key, event_count, COALESCE(coord_count, 0), COALESCE(has_spatial, 0), "
        "json_extract(meta_json, '$.match_seed'), json_extract(meta_json, '$.blk_attr') "
        "FROM vbr_replays ORDER BY replay_key"
    ):
        if (s := cdb._as_seed_int(raw_seed)) is None:
            continue
        ev_i = int(ev_n)
        r = (ev_i, int(cc or 0), int(hs or 0), int(b_attr or 0))
        rows_by_seed.setdefault(s, []).append(rk)
        if s not in max_ev or ev_i > max_ev[s]:
            max_ev[s] = ev_i
        if s not in max_rich or r > max_rich[s]:
            max_rich[s] = r
        if b_attr:
            blk_seeds.add(s)

    pending_seeds: dict[int, list[str]] = {}
    meta_dirty = not valid
    for s, m_ev in max_ev.items():
        s_str, sess = str(s), existing_sess.get(f"seed:{s}")
        m_rich = list(max_rich[s])
        if sess is not None and sess[0] != "vbr":
            if (
                cached_seeds.pop(s_str, None) is not None
                or cached_empty.pop(s_str, None) is not None
                or cached_blk_done.pop(s_str, None) is not None
                or cached_rich.pop(s_str, None) is not None
            ):
                meta_dirty = True
            continue
        blk_ok = s not in blk_seeds or block_ok_by_sess.get(f"seed:{s}", False) or cached_blk_done.get(s_str) == m_ev
        rich_ok = cached_rich.get(s_str) == m_rich
        if sess is not None and sess[1] > 0:
            if cached_seeds.get(s_str) == m_ev and blk_ok and rich_ok:
                continue
        elif cached_empty.get(s_str) == m_ev and blk_ok and rich_ok:
            continue
        pending_seeds[s] = rows_by_seed[s]

    if not pending_seeds and not meta_dirty:
        return {"seeds_checked": 0, "sessions_updated": 0, "rallies_written": 0, "empty_seeds": 0, "pbp_deleted": 0}

    sessions_updated = rallies_written = empty_count = 0
    pbp_deleted = False
    reconstructed: dict[int, list[dict[str, Any]]] = {}
    if pending_seeds:
        import ingest as ing
        import vbr_pbp

        if sid_latest is None or name_to_sid is None or prof_recs is None:
            p_rows = conn.execute("SELECT match_json FROM profile_matches ORDER BY ts_int, match_key").fetchall()
            blobs = (
                [(f"{cdb.CORPUS_DB_FILENAME}:profile_matches", {"profiles": [{"match_history": [json.loads(r[0]) for r in p_rows]}]})]
                if p_rows else []
            )
            if sid_latest is None or name_to_sid is None:
                sid_latest, _, name_to_sid = ing.build_identity_maps(blobs) if blobs else ({}, {}, {})
            if prof_recs is None:
                prof_recs, _ = ing.load_profile_matches(blobs, sid_latest, name_to_sid) if blobs else ([], {})
        prof_idx = ing._mode_ts_index(prof_recs) if prof_recs else None
        all_keys = [rk for rks in pending_seeds.values() for rk in rks]
        key_to_seed = {rk: s for s, rks in pending_seeds.items() for rk in rks}
        best: dict[int, tuple[tuple[int, int, int, int], list[dict[str, Any]]]] = {}
        for i in range(0, len(all_keys), cdb._SQL_IN_CHUNK):
            chunk = all_keys[i : i + cdb._SQL_IN_CHUNK]
            ph = ",".join("?" * len(chunk))
            for rk, fn, mt, ev_n, cc_col, mj, sj, ej in conn.execute(
                f"SELECT replay_key, file_name, mtime_ts, event_count, coord_count, meta_json, slots_json, events_json "
                f"FROM vbr_replays WHERE replay_key IN ({ph})",
                chunk,
            ):
                s = key_to_seed[rk]
                meta_obj = json.loads(mj)
                evs_obj = json.loads(ej)
                rs, _ = vbr_pbp.reconstruct_with_stats(
                    fn, float(mt), meta_obj, json.loads(sj), evs_obj,
                    sid_latest, name_to_sid, prof_recs=prof_recs, prof_idx=prof_idx,
                )
                cc = int(cc_col) if cc_col is not None else sanitize.vbr_event_coord_count(evs_obj)
                rank = (int(bool(rs and rs[0].get("block_ok"))), len(rs), cc, int(ev_n))
                if s not in best or rank > best[s][0]:
                    best[s] = (rank, rs)
        reconstructed = {s: [sanitize.strip_forbidden_keys(r) for r in pair[1]] for s, pair in best.items()}
        sanitize.assert_no_forbidden_keys(list(reconstructed.values()))

    now_iso = cdb._utc_now_iso()
    with conn:
        for s, rs in reconstructed.items():
            sk, s_str, m_ev = f"seed:{s}", str(s), max_ev[s]
            row = conn.execute("SELECT src, rally_count FROM pbp_sessions WHERE session_key = ?", (sk,)).fetchone()
            if row is not None and str(row[0]) != "vbr":
                cached_seeds.pop(s_str, None)
                cached_empty.pop(s_str, None)
                cached_blk_done.pop(s_str, None)
                cached_rich.pop(s_str, None)
                continue
            rich_changed = cached_rich.get(s_str) != list(max_rich[s])
            if rs:
                if (
                    not valid or row is None or len(rs) > int(row[1]) or rich_changed
                    or (bool(rs[0].get("block_ok")) and not block_ok_by_sess.get(sk, False))
                ):
                    updated, deleted = cdb._upsert_pbp_session(conn, sk, "vbr", rs)
                    if updated:
                        pbp_deleted = pbp_deleted or deleted
                        sessions_updated += 1
                        rallies_written += len(rs)
                        block_ok_by_sess[sk] = bool(rs[0].get("block_ok"))
                cached_seeds[s_str] = m_ev
                cached_empty.pop(s_str, None)
            elif row is not None and int(row[1]) > 0:
                cached_seeds[s_str] = m_ev
                cached_empty.pop(s_str, None)
            else:
                cached_empty[s_str] = m_ev
                cached_seeds.pop(s_str, None)
                empty_count += 1
            if s in blk_seeds:
                cached_blk_done[s_str] = m_ev
            else:
                cached_blk_done.pop(s_str, None)
            cached_rich[s_str] = list(max_rich[s])
        meta_payload: dict[str, Any] = {"ver": cdb.VBR_PBP_CACHE_VER, "seeds": cached_seeds}
        if cached_empty:
            meta_payload["empty"] = cached_empty
        if cached_blk_done:
            meta_payload["blk_done"] = cached_blk_done
        if cached_rich:
            meta_payload["rich"] = cached_rich
        conn.execute(
            "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
            (cdb.VBR_PBP_CACHE_META_KEY, cdb._dumps_compact(meta_payload)),
        )
        if sessions_updated:
            conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('updated_at_utc', ?)", (now_iso,))
            invalidate_verify_counts(conn)

    if pbp_deleted and vacuum:
        conn.execute("VACUUM")
    cdb._clear_conn_read_caches(conn)
    return {
        "seeds_checked": len(pending_seeds),
        "sessions_updated": sessions_updated,
        "rallies_written": rallies_written,
        "empty_seeds": empty_count,
        "pbp_deleted": int(pbp_deleted),
    }


def load_vbr_match_rows(conn: sqlite3.Connection) -> list[tuple[str, float, dict[str, Any], list[Any], list[Any]]]:
    """Read match-only VBR entries from conn without populating module read caches."""
    import corpus_db as cdb

    if has_column(conn, "vbr_replays", "match_events_json"):
        rows = conn.execute(
            "SELECT file_name, mtime_ts, meta_json, slots_json, match_events_json, "
            "CASE WHEN match_events_json IS NULL THEN events_json ELSE NULL END "
            "FROM vbr_replays ORDER BY replay_key"
        ).fetchall()
        out: list[tuple[str, float, dict[str, Any], list[Any], list[Any]]] = []
        for fn, mt, mj, sj, mej, ej in rows:
            evs = json.loads(mej) if mej is not None else filter_match_events(json.loads(ej))
            out.append((f"{cdb.CORPUS_DB_FILENAME}:{fn}", float(mt), json.loads(mj), json.loads(sj), evs))
        return out
    rows = conn.execute(
        "SELECT file_name, mtime_ts, meta_json, slots_json, events_json FROM vbr_replays ORDER BY replay_key"
    ).fetchall()
    return [
        (f"{cdb.CORPUS_DB_FILENAME}:{fn}", float(mt), json.loads(mj), json.loads(sj), filter_match_events(json.loads(ej)))
        for fn, mt, mj, sj, ej in rows
    ]


def count_allowed_pbp_rallies_conn(conn: sqlite3.Connection, cpu_key: str) -> int:
    """Count 4v4/5v5 rallies with at most 1 CPU per side using cached session counts or fast SQL."""
    import ingest as ing

    if cpu_key == ing.CPU_KEY and has_column(conn, "pbp_sessions", "allowed_count"):
        row = conn.execute(
            "SELECT COALESCE(SUM(CASE WHEN allowed_count IS NULL THEN 1 ELSE 0 END), 0), "
            "COALESCE(SUM(rally_count), 0), COALESCE(SUM(allowed_count), 0) FROM pbp_sessions"
        ).fetchone()
        if row is not None and int(row[0]) == 0:
            total_rallies = int(conn.execute("SELECT COUNT(*) FROM pbp_rallies").fetchone()[0])
            if int(row[1]) == total_rallies:
                return int(row[2])
    return int(
        conn.execute(
            f"SELECT COUNT(*) FROM pbp_rallies WHERE {_ALLOWED_RALLY_WHERE_SQL}",
            (cpu_key, cpu_key, cpu_key, cpu_key),
        ).fetchone()[0]
    )


def count_allowed_pbp_rallies(db_path: pathlib.Path) -> int:
    """Count 4v4/5v5 rallies with at most 1 CPU per side without retaining parsed rallies."""
    import corpus_db as cdb
    import ingest as ing

    conn = cdb._open_existing_db(db_path)
    try:
        return count_allowed_pbp_rallies_conn(conn, ing.CPU_KEY)
    finally:
        conn.close()


def compute_prev_verify_counts(conn: sqlite3.Connection) -> tuple[int, int]:
    """Compute (mmr_matches, pbp_rallies) on one open connection without pinning _SQLITE_READ_CACHE."""
    import corpus_db as cdb
    import ingest as ing

    p_rows = conn.execute("SELECT match_json FROM profile_matches ORDER BY ts_int, match_key").fetchall()
    blobs = (
        [(f"{cdb.CORPUS_DB_FILENAME}:profile_matches", {"profiles": [{"match_history": [json.loads(r[0]) for r in p_rows]}]})]
        if p_rows else []
    )
    sid_latest, _, name_to_sid = ing.build_identity_maps(blobs) if blobs else ({}, {}, {})
    prof_recs = ing.load_profile_matches(blobs, sid_latest, name_to_sid)[0] if blobs else []
    vbr_recs = [
        rec
        for src_id, mt_ts, vm, sl, ev in load_vbr_match_rows(conn)
        if (rec := ing.match_from_vbr_parsed(src_id, mt_ts, vm, sl, ev, sid_latest, name_to_sid)[0]) is not None
    ]
    prev_matches, _ = ing.verify_and_deduplicate(prof_recs, vbr_recs, [])
    prev_mmr = sum(1 for m in prev_matches if cdb._is_allowed_mode_team(m.mode, m.team_a, m.team_b, ing.CPU_KEY))
    prev_pbp = count_allowed_pbp_rallies_conn(conn, ing.CPU_KEY)
    return prev_mmr, prev_pbp


def write_verify_counts_meta(
    conn: sqlite3.Connection,
    *,
    mmr_count: int | None = None,
    pbp_count: int | None = None,
) -> tuple[int, int]:
    """Compute (or reuse) and cache (mmr_matches, pbp_rallies) in meta for O(1) prev-DB verification."""
    import corpus_db as cdb
    import ingest as ing

    if mmr_count is not None:
        prev_mmr = int(mmr_count)
        prev_pbp = int(pbp_count) if pbp_count is not None else count_allowed_pbp_rallies_conn(conn, ing.CPU_KEY)
    else:
        prev_mmr, prev_pbp = compute_prev_verify_counts(conn)
    payload = cdb._dumps_compact({"ver": VERIFY_COUNTS_VER, "mmr": prev_mmr, "pbp": prev_pbp})
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
            (VERIFY_COUNTS_META_KEY, payload),
        )
    return prev_mmr, prev_pbp


def _read_cached_verify_counts(conn: sqlite3.Connection) -> tuple[int, int] | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (VERIFY_COUNTS_META_KEY,)).fetchone()
    if row is None:
        return None
    try:
        doc = json.loads(row[0])
    except (TypeError, ValueError):
        return None
    if not isinstance(doc, dict) or doc.get("ver") != VERIFY_COUNTS_VER:
        return None
    mmr, pbp = doc.get("mmr"), doc.get("pbp")
    if isinstance(mmr, bool) or not isinstance(mmr, int) or mmr < 0:
        return None
    if isinstance(pbp, bool) or not isinstance(pbp, int) or pbp < 0:
        return None
    return mmr, pbp


def verify_against_prev_db(prev_db: pathlib.Path, meta: dict[str, Any]) -> None:
    """Verify Gold match and rally counts did not drop >5% relative to prev_db."""
    import corpus_db as cdb

    conn = cdb._open_existing_db(prev_db)
    try:
        cached = _read_cached_verify_counts(conn)
        prev_mmr, prev_pbp = cached if cached is not None else compute_prev_verify_counts(conn)
    finally:
        conn.close()
    if prev_mmr > 0 and int(meta.get("mmr_matches", 0)) < int(prev_mmr * 0.95):
        raise AssertionError(f"Catastrophic >5% drop in mmr_matches vs {prev_db}: {prev_mmr} -> {meta.get('mmr_matches')}")
    if prev_pbp > 0 and int(meta.get("pbp_rallies", 0)) < int(prev_pbp * 0.95):
        raise AssertionError(f"Catastrophic >5% drop in pbp_rallies vs {prev_db}: {prev_pbp} -> {meta.get('pbp_rallies')}")


def fetch_existing_profiles(
    conn: sqlite3.Connection, keys: list[str], chunk_size: int = 900
) -> dict[str, tuple[str, str]]:
    """Batch-fetch existing (richness_json, match_json) rows for profile_matches."""
    out: dict[str, tuple[str, str]] = {}
    for i in range(0, len(keys), chunk_size):
        chunk = keys[i : i + chunk_size]
        ph = ",".join("?" * len(chunk))
        for mk, rj, mj in conn.execute(
            f"SELECT match_key, richness_json, match_json FROM profile_matches WHERE match_key IN ({ph})",
            chunk,
        ):
            out[str(mk)] = (str(rj), str(mj))
    return out


def fetch_existing_vbr_richness(
    conn: sqlite3.Connection, keys: list[str], chunk_size: int = 900
) -> dict[str, tuple[int, int, int, int]]:
    """Batch-fetch existing richness tuples for vbr_replays."""
    out: dict[str, tuple[int, int, int, int]] = {}
    for i in range(0, len(keys), chunk_size):
        chunk = keys[i : i + chunk_size]
        ph = ",".join("?" * len(chunk))
        for rk, ev_n, cc, hs, b_attr in conn.execute(
            f"SELECT replay_key, event_count, COALESCE(coord_count, 0), COALESCE(has_spatial, 0), "
            f"json_extract(meta_json, '$.blk_attr') FROM vbr_replays WHERE replay_key IN ({ph})",
            chunk,
        ):
            out[str(rk)] = (int(ev_n), int(cc or 0), int(hs or 0), int(b_attr or 0))
    return out


def fetch_existing_pbp_sessions(
    conn: sqlite3.Connection, keys: list[str], chunk_size: int = 900
) -> dict[str, tuple[str, int]]:
    """Batch-fetch existing (src, rally_count) rows for pbp_sessions."""
    out: dict[str, tuple[str, int]] = {}
    for i in range(0, len(keys), chunk_size):
        chunk = keys[i : i + chunk_size]
        ph = ",".join("?" * len(chunk))
        for sk, src, rc in conn.execute(
            f"SELECT session_key, src, rally_count FROM pbp_sessions WHERE session_key IN ({ph})",
            chunk,
        ):
            out[str(sk)] = (str(src), int(rc))
    return out


def upsert_staged_tables(
    conn: sqlite3.Connection,
    staged_profiles: dict[str, tuple[int, tuple[int, int, int, int], dict[str, Any]]],
    staged_vbr: dict[str, tuple[float, dict[str, Any]]],
    staged_vbr_rich: dict[str, tuple[int, int, int, int]],
    staged_pbp: dict[str, list[dict[str, Any]]],
    staged_uploads: dict[tuple[str, str], tuple[str, str]],
    *,
    digest: str,
    source_name: str,
    now_iso: str,
    chunk_size: int = 900,
) -> tuple[int, int, int, int, int, bool, int]:
    """Batch-upsert staged bundle records inside the caller's transaction."""
    import corpus_db as cdb

    dumps = cdb._dumps_compact
    profile_added = profile_updated = vbr_added = vbr_updated = pbp_sessions_updated = uploads_added = 0
    pbp_deleted = False

    if staged_profiles:
        existing_prof = fetch_existing_profiles(conn, list(staged_profiles), chunk_size)
        prof_ins: list[tuple[str, int, str, str]] = []
        prof_upd: list[tuple[int, str, str, str]] = []
        for mkey, (ts_int, rich, m) in staged_profiles.items():
            row = existing_prof.get(mkey)
            if row is None:
                prof_ins.append((mkey, ts_int, dumps(list(rich)), dumps(m)))
            else:
                old_rich = tuple(json.loads(row[0]))
                if rich >= old_rich:
                    m_json = dumps(m)
                    if rich > old_rich or m_json != row[1]:
                        prof_upd.append((ts_int, dumps(list(rich)), m_json, mkey))
        if prof_ins:
            conn.executemany(
                "INSERT INTO profile_matches (match_key, ts_int, richness_json, match_json) VALUES (?, ?, ?, ?)",
                prof_ins,
            )
            profile_added = len(prof_ins)
        if prof_upd:
            conn.executemany(
                "UPDATE profile_matches SET ts_int = ?, richness_json = ?, match_json = ? WHERE match_key = ?",
                prof_upd,
            )
            profile_updated = len(prof_upd)

    if staged_vbr:
        existing_vbr = fetch_existing_vbr_richness(conn, list(staged_vbr), chunk_size)
        vbr_ins: list[tuple[Any, ...]] = []
        vbr_upd: list[tuple[Any, ...]] = []
        for rkey, (vbr_ts, item) in staged_vbr.items():
            snaps = item.get("snaps")
            new_rich = staged_vbr_rich[rkey]
            ev_count, coord_count, has_spatial, _ = new_rich
            old_rich = existing_vbr.get(rkey)
            if old_rich is None or new_rich > old_rich:
                vals = (
                    item["file"], item["mtime_utc"], float(vbr_ts), ev_count,
                    dumps(item["meta"]), dumps(item["slots"]), dumps(item["events"]),
                    dumps(filter_match_events(item["events"])),
                    dumps(snaps) if snaps else None, coord_count, has_spatial,
                )
                if old_rich is None:
                    vbr_ins.append((rkey, *vals))
                else:
                    vbr_upd.append((*vals, rkey))
        if vbr_ins:
            conn.executemany(
                "INSERT INTO vbr_replays (replay_key, file_name, mtime_utc, mtime_ts, event_count, meta_json, slots_json, events_json, match_events_json, snaps_json, coord_count, has_spatial) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                vbr_ins,
            )
            vbr_added = len(vbr_ins)
        if vbr_upd:
            conn.executemany(
                "UPDATE vbr_replays SET file_name=?, mtime_utc=?, mtime_ts=?, event_count=?, meta_json=?, slots_json=?, events_json=?, match_events_json=?, snaps_json=?, coord_count=?, has_spatial=? WHERE replay_key=?",
                vbr_upd,
            )
            vbr_updated = len(vbr_upd)

    if staged_pbp:
        existing_pbp = fetch_existing_pbp_sessions(conn, list(staged_pbp), chunk_size)
        for sk, rs in staged_pbp.items():
            if not rs:
                continue
            updated, deleted = cdb._upsert_pbp_session(
                conn, sk, str(rs[0].get("src") or "archive"), rs, existing_row=existing_pbp.get(sk),
            )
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

    conn.execute("INSERT OR REPLACE INTO ingested_bundles (sha256, source_name, ingested_at_utc) VALUES (?, ?, ?)", (digest, source_name, now_iso))
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('updated_at_utc', ?)", (now_iso,))
    if profile_added or profile_updated or vbr_added or vbr_updated or pbp_sessions_updated:
        invalidate_verify_counts(conn)
    return profile_added, profile_updated, vbr_added, vbr_updated, pbp_sessions_updated, pbp_deleted, uploads_added


def compress_db_zst_checked(db_path: pathlib.Path, level: int = 3) -> bytes:
    """Stream-compress SQLite DB to zstd and verify byte-for-byte streaming SHA-256 round-trip."""
    import corpus_db as cdb

    path = pathlib.Path(db_path)
    if not path.is_file():
        raise FileNotFoundError(f"SQLite DB not found for compression: {path}")
    size = path.stat().st_size
    expected_h = hashlib.sha256()
    buf = io.BytesIO()
    cctx = zstd.ZstdCompressor(level=level, threads=-1)
    with path.open("rb") as fh:
        head = fh.read(len(cdb.SQLITE_MAGIC))
        if len(head) < len(cdb.SQLITE_MAGIC) or head != cdb.SQLITE_MAGIC:
            raise ValueError(f"Refusing to compress non-SQLite file {path} (header={head!r}, size={size})")
        with cctx.stream_writer(buf, closefd=False) as writer:
            expected_h.update(head)
            writer.write(head)
            while chunk := fh.read(cdb.STREAM_CHUNK_BYTES):
                expected_h.update(chunk)
                writer.write(chunk)
    new_zst = buf.getvalue()
    expected_sha = expected_h.digest()

    got_h = hashlib.sha256()
    total = 0
    with zstd.ZstdDecompressor().stream_reader(io.BytesIO(new_zst)) as reader:
        while chunk := reader.read(cdb.STREAM_CHUNK_BYTES):
            total += len(chunk)
            if total > cdb.DEFAULT_MAX_DECOMP_BYTES:
                raise ValueError(f"Decompressed SQLite DB exceeds limit of {cdb.DEFAULT_MAX_DECOMP_BYTES} bytes")
            got_h.update(chunk)
    if got_h.digest() != expected_sha:
        raise AssertionError(f"Compacted Silver SQLite zstd round-trip SHA-256 mismatch for {path}")
    return new_zst
