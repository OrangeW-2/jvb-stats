"""Batch inbox validation, quarantine, and Silver/Bronze compaction orchestration for r2_sync."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import hashlib
import json
import os
import pathlib
import posixpath
import shutil
import sqlite3
import tempfile
import time
from typing import Any


def _dedup_check_dir(
    ing: Any, db_dir: pathlib.Path
) -> tuple[dict[str, str], dict[str, str], list[Any], int]:
    import corpus_db

    blobs = ing.discover_profile_blobs(None, db_dir, include_local=False)
    sid_latest, _, name_to_sid = ing.build_identity_maps(blobs)
    prof_recs, _ = ing.load_profile_matches(blobs, sid_latest, name_to_sid)
    vbr_recs, _ = ing.load_vbr_matches(None, db_dir, False, sid_latest, name_to_sid, match_only=True)
    dedup_matches, _ = ing.verify_and_deduplicate(prof_recs, vbr_recs, [])
    mmr_count = sum(
        1 for m in dedup_matches
        if corpus_db._is_allowed_mode_team(m.mode, m.team_a, m.team_b, ing.CPU_KEY)
    )
    return sid_latest, name_to_sid, prof_recs, mmr_count


def _uploader_entry(man: dict[str, Any] | None) -> dict[str, str]:
    nm = str((man or {}).get("player_name") or "").strip() or "unknown"
    sid = str((man or {}).get("player_sid") or "").strip()
    return {"name": nm, "sid4": f"…{sid[-4:]}" if len(sid) >= 4 else ""}


def run_validate_inbox(args: argparse.Namespace) -> int:
    """Validate staged inbox bundles in an isolated copy of jvb.sqlite and quarantine bad submissions."""
    import corpus_db
    import ingest as ing
    import r2_sync as rs

    staging_dir: pathlib.Path = args.staging_dir
    gh_out: pathlib.Path | None = getattr(args, "github_output", None)
    pending_path = staging_dir / ".pending_inbox.json"
    pending, inbox_pairs, needs_bootstrap, bootstrap_files = rs._load_pending_inbox(staging_dir)
    if not pending_path.exists() or not inbox_pairs:
        rs._write_github_output(gh_out, data_changed=False)
        print("No pending R2 submissions/ to validate.")
        return 0

    client_cache: list[Any] = []
    get_client = lambda: client_cache[0] if client_cache else (client_cache.append(rs.create_r2_client(args.bucket)) or client_cache[0])  # noqa: E731
    valid_keys: list[str] = []
    quarantined_keys: list[str] = []
    manifest_map: dict[str, dict[str, Any]] = {}
    any_pbp_del = False
    data_changed = bool(needs_bootstrap)
    dedup_ctx: tuple[dict[str, str], dict[str, str], list[Any], int] | None = None

    def _mark_quarantined(k: str, bp: pathlib.Path, exc: Exception) -> None:
        rs._quarantine_submission(get_client, k, bp, exc, dry_run=args.dry_run)
        quarantined_keys.append(k)
        if not args.dry_run:
            bp.unlink(missing_ok=True)
            if k in (pending.get("keys") or []):
                pending["keys"].remove(k)
            if isinstance(pending.get("staged"), dict):
                pending["staged"].pop(k, None)

    t_v0 = time.perf_counter()
    vt = {"db_copy": 0.0, "batch_ingest": 0.0, "dedup_check": 0.0, "fallback": 0.0, "backfill": 0.0, "vbr_pbp_cache": 0.0, "verify_db": 0.0}
    import silver_split
    src_db = staging_dir / corpus_db.CORPUS_DB_FILENAME
    zst_backup = staging_dir / f"{corpus_db.CORPUS_DB_FILENAME}.zst"
    has_src_db = src_db.is_file()
    use_inplace = bool(has_src_db and zst_backup.is_file() and not args.dry_run)
    prev_counts = {tbl: 0 for tbl in corpus_db.COUNT_TABLES}
    if has_src_db:
        prev_conn = corpus_db._open_existing_db(src_db)
        try:
            prev_counts = silver_split.get_hot_aware_counts(prev_conn)
            if use_inplace:
                vc = corpus_db._cc._read_cached_verify_counts(prev_conn)
                if vc is None:
                    vc = (0, corpus_db._cc.count_allowed_pbp_rallies_conn(prev_conn, ing.CPU_KEY))
                (staging_dir / ".prev_verify_counts.json").write_text(
                    json.dumps({"mmr_matches": int(vc[0]), "pbp_rallies": int(vc[1])}),
                    encoding="utf-8",
                )
        finally:
            prev_conn.close()

    with tempfile.TemporaryDirectory(dir=staging_dir) as td:
        td_path = pathlib.Path(td)
        good_db = td_path / "good.sqlite"
        batch_dir = td_path / "batch"
        batch_dir.mkdir()
        batch_db = batch_dir / corpus_db.CORPUS_DB_FILENAME
        t_cp0 = time.perf_counter()
        if has_src_db:
            if use_inplace:
                corpus_db.clear_read_caches(src_db)
                src_db.replace(batch_db)
            else:
                shutil.copy2(src_db, batch_db)
        else:
            bc = corpus_db.init_db(good_db)
            bc.execute("PRAGMA synchronous = OFF")
            bc.execute("PRAGMA temp_store = MEMORY")
            try:
                for bf in (bootstrap_files if needs_bootstrap else ()):
                    if pathlib.Path(bf).is_file():
                        any_pbp_del |= bool(corpus_db.ingest_bundle(bc, pathlib.Path(bf), vacuum=False, count_pbp=False).get("pbp_deleted"))
            finally:
                bc.close()
            shutil.copy2(good_db, batch_db)
        vt["db_copy"] = time.perf_counter() - t_cp0

        batch_ok, batch_valid, batch_del, batch_dedup_changed, batch_data_changed, batch_man = False, [], False, False, False, {}
        batch_aborted = False
        batch_bad_ingest: list[tuple[str, pathlib.Path, Exception]] = []
        t_bi0 = time.perf_counter()
        bc = corpus_db.init_db(batch_db)
        try:
            bc.execute("PRAGMA synchronous = OFF")
            bc.execute("PRAGMA temp_store = MEMORY")
            bc.isolation_level = None
            bc.execute("BEGIN")
            for idx, (k, bp) in enumerate(inbox_pairs):
                sp, m_info = f"sp_{idx}", {}
                bc.execute(f"SAVEPOINT {sp}")
                try:
                    res = corpus_db.ingest_bundle(bc, bp, vacuum=False, count_pbp=False, manage_txn=False, manifest_out=m_info)
                    bc.execute(f"RELEASE {sp}")
                    batch_valid.append(k)
                    batch_man[k] = m_info
                    batch_del |= bool(res.get("pbp_deleted"))
                    if res.get("skipped", 0) == 0:
                        match_changed = bool(
                            res["profile_matches_added"] or res["profile_matches_updated"] or res["vbr_added"] or res["vbr_updated"]
                        )
                        batch_dedup_changed |= match_changed
                        batch_data_changed |= bool(match_changed or res["pbp_sessions_updated"] or res.get("portraits_updated"))
                except rs.QUARANTINE_EXCS as exc:
                    try:
                        bc.execute(f"ROLLBACK TO {sp}")
                        bc.execute(f"RELEASE {sp}")
                    except sqlite3.Error:
                        batch_aborted = True
                        break
                    batch_bad_ingest.append((k, bp, exc))
            if not batch_aborted:
                try:
                    bc.execute("COMMIT")
                except sqlite3.Error:
                    batch_aborted = True
        finally:
            bc.close()
        vt["batch_ingest"] = time.perf_counter() - t_bi0

        if batch_aborted:
            remaining_pairs = list(inbox_pairs)
            corpus_db.clear_read_caches(batch_db)
            shutil.rmtree(batch_dir, ignore_errors=True)
        else:
            for k, bp, exc in batch_bad_ingest:
                _mark_quarantined(k, bp, exc)
            bad_set = {k for k, _, _ in batch_bad_ingest}
            remaining_pairs = [(k, bp) for k, bp in inbox_pairs if k not in bad_set]
            try:
                if batch_valid and batch_dedup_changed:
                    t_dd0 = time.perf_counter()
                    dedup_ctx = _dedup_check_dir(ing, batch_dir)
                    vt["dedup_check"] = time.perf_counter() - t_dd0
                if batch_valid:
                    batch_db.replace(good_db)
                    valid_keys.extend(batch_valid)
                    manifest_map.update(batch_man)
                    any_pbp_del |= batch_del
                    data_changed |= batch_data_changed
                batch_ok = True
            except rs.QUARANTINE_EXCS:
                pass
            finally:
                corpus_db.clear_read_caches(batch_db)
                shutil.rmtree(batch_dir, ignore_errors=True)

        if not batch_ok:
            t_fb0 = time.perf_counter()
            if has_src_db and not good_db.is_file():
                if src_db.is_file():
                    shutil.copy2(src_db, good_db)
                elif use_inplace and zst_backup.is_file():
                    corpus_db.decompress_db_zst(zst_backup.read_bytes(), good_db)
            for idx, (k, bp) in enumerate(remaining_pairs):
                cand_dir = td_path / f"cand_{idx}"
                cand_dir.mkdir(parents=True, exist_ok=True)
                cand_db = cand_dir / corpus_db.CORPUS_DB_FILENAME
                shutil.copy2(good_db, cand_db)
                m_info = {}
                try:
                    cc = corpus_db.init_db(cand_db)
                    cc.execute("PRAGMA synchronous = OFF")
                    cc.execute("PRAGMA temp_store = MEMORY")
                    try:
                        res = corpus_db.ingest_bundle(cc, bp, vacuum=False, count_pbp=False, manifest_out=m_info)
                    finally:
                        cc.close()
                    match_changed = bool(
                        res.get("skipped", 0) == 0
                        and (res["profile_matches_added"] or res["profile_matches_updated"] or res["vbr_added"] or res["vbr_updated"])
                    )
                    if match_changed:
                        dedup_ctx = _dedup_check_dir(ing, cand_dir)
                    cand_db.replace(good_db)
                    valid_keys.append(k)
                    manifest_map[k] = m_info
                    any_pbp_del |= bool(res.get("pbp_deleted"))
                    data_changed |= bool(match_changed or (res.get("skipped", 0) == 0 and (res["pbp_sessions_updated"] or res.get("portraits_updated"))))
                except rs.QUARANTINE_EXCS as exc:
                    _mark_quarantined(k, bp, exc)
                finally:
                    corpus_db.clear_read_caches(cand_db)
                    shutil.rmtree(cand_dir, ignore_errors=True)
            vt["fallback"] = time.perf_counter() - t_fb0

        if not args.dry_run and (valid_keys or needs_bootstrap):
            if has_src_db and not good_db.is_file():
                if src_db.is_file():
                    shutil.copy2(src_db, good_db)
                elif use_inplace and zst_backup.is_file():
                    corpus_db.decompress_db_zst(zst_backup.read_bytes(), good_db)
            gc = corpus_db.init_db(good_db)
            gc.execute("PRAGMA synchronous = OFF")
            gc.execute("PRAGMA temp_store = MEMORY")
            try:
                t_bf0 = time.perf_counter()
                corpus_db.backfill_compat_columns(gc)
                t_cc0 = time.perf_counter()
                vt["backfill"] = t_cc0 - t_bf0
                cache_was_stale = not corpus_db._read_vbr_pbp_cache_meta(gc)[0]
                sl, n2s, pr, mmr_c = dedup_ctx if dedup_ctx is not None else (None, None, None, None)
                cres = corpus_db.cache_vbr_pbp_rallies(gc, sid_latest=sl, name_to_sid=n2s, prof_recs=pr, vacuum=False)
                t_vd0 = time.perf_counter()
                vt["vbr_pbp_cache"] = t_vd0 - t_cc0
                any_pbp_del |= bool(cres.get("pbp_deleted"))
                data_changed |= bool(
                    cache_was_stale
                    or cres.get("sessions_updated")
                    or cres.get("rallies_written")
                    or cres.get("pbp_deleted")
                )
                if mmr_c is not None:
                    corpus_db.write_verify_counts_meta(gc, mmr_count=mmr_c)
                cur_counts = silver_split.get_hot_aware_counts(gc)
                corpus_db.verify_monotonic(prev_counts, cur_counts)
                corpus_db.verify_integrity(gc)
                import portraits
                if portraits.has_pending_r2_sync(gc):
                    ps = portraits.sync_pending_to_r2(get_client(), gc, dry_run=args.dry_run)
                    print(f"Synced {ps['synced']} portrait set(s) ({ps['objects']} object(s)) to R2 avatars/")
                vt["verify_db"] = time.perf_counter() - t_vd0
            finally:
                gc.close()
            val_dir = staging_dir / "_validated"
            val_dir.mkdir(parents=True, exist_ok=True)
            good_db.replace(val_dir / corpus_db.CORPUS_DB_FILENAME)
            pending.update({
                "validated_db": f"_validated/{corpus_db.CORPUS_DB_FILENAME}",
                "validated_keys": valid_keys,
                "validated_backfill_ran": True,
                "validated_cache_ran": True,
                "validated_integrity_ok": True,
                "validated_data_changed": bool(data_changed),
                "validated_pbp_deleted": bool(any_pbp_del),
                "validated_submitted_at": {
                    k: manifest_map[k]["collected_at_utc"]
                    for k in valid_keys
                    if (manifest_map.get(k) or {}).get("collected_at_utc")
                },
            })
        elif use_inplace and not src_db.is_file() and zst_backup.is_file():
            # Restore staging src_db if all inbox bundles were quarantined and nothing validated.
            corpus_db.decompress_db_zst(zst_backup.read_bytes(), src_db)

    if not args.dry_run:
        (staging_dir / ".build_uploaders.json").write_text(
            json.dumps([_uploader_entry(manifest_map.get(k)) for k in valid_keys]),
            encoding="utf-8",
        )
        if quarantined_keys or valid_keys or needs_bootstrap:
            pending_path.write_text(json.dumps(pending, indent=2), encoding="utf-8")
    val_t = {"total": round(time.perf_counter() - t_v0, 3), **{k: round(v, 3) for k, v in vt.items()}}
    if not args.dry_run:
        (staging_dir / ".timings_validate.json").write_text(json.dumps(val_t, indent=2), encoding="utf-8")
    rs._write_github_output(gh_out, data_changed=data_changed)
    print(f"Validated {len(inbox_pairs)} inbox bundle(s): valid={len(valid_keys)}, quarantined={len(quarantined_keys)}, data_changed={data_changed}")
    print(f"Validate timings: total={val_t['total']:.2f}s (copy={val_t['db_copy']:.2f}s, ingest={val_t['batch_ingest']:.2f}s, dedup={val_t['dedup_check']:.2f}s, fb={val_t['fallback']:.2f}s, backfill={val_t['backfill']:.2f}s, vbr_cache={val_t['vbr_pbp_cache']:.2f}s, verify={val_t['verify_db']:.2f}s)")
    return 0


def run_compact(args: argparse.Namespace) -> int:
    """Archive pending submissions to Bronze archive/ and incrementally compact into Silver corpus/jvb.sqlite.zst."""
    import bronze_archive
    import corpus_db
    import player_history
    import r2_sync as rs
    import silver_split

    staging_dir: pathlib.Path = args.staging_dir
    pending_path = staging_dir / ".pending_inbox.json"
    pending, inbox_pairs, needs_bootstrap, bootstrap_files = rs._load_pending_inbox(staging_dir)
    hot_cold = bool(getattr(args, "hot_cold", False)) or (pending.get("corpus_tier") == "hot")
    allow_cache_only = bool(getattr(args, "allow_cache_only", False))
    if not pending_path.exists() or (not inbox_pairs and not needs_bootstrap and not allow_cache_only):
        print("No pending R2 submissions/ to compact.")
        return 0

    t_c0 = time.perf_counter()
    client = rs.create_r2_client(args.bucket)
    target_r2_key = silver_split.CORPUS_HOT_R2_KEY if hot_cold else corpus_db.CORPUS_R2_KEY
    target_prev_key = silver_split.CORPUS_HOT_PREV_R2_KEY if hot_cold else corpus_db.CORPUS_PREV_R2_KEY
    head = client.head_object(target_r2_key)
    db_path = staging_dir / corpus_db.CORPUS_DB_FILENAME
    val_rel = pending.get("validated_db")
    val_path = (staging_dir / str(val_rel)) if val_rel else None
    has_val_file = bool(val_path and val_path.is_file() and staging_dir.resolve() in val_path.resolve().parents)
    prev_bytes: bytes | None = None
    prev_zst_path: pathlib.Path | None = None
    prev_etag: str | None = None
    pulled_key = str(pending.get("corpus_r2_key") or corpus_db.CORPUS_R2_KEY)
    is_hot_migration = bool(hot_cold and head is None and pulled_key == corpus_db.CORPUS_R2_KEY)
    if head is not None:
        staged_etag = rs._normalize_etag(pending.get("corpus_etag")) if pulled_key == target_r2_key else None
        zst_name = str(pending.get("corpus_zst") or f"{corpus_db.CORPUS_DB_FILENAME}.zst")
        zst_path = staging_dir / zst_name
        if zst_path.resolve().parent != staging_dir.resolve():
            raise RuntimeError(f"Refusing path escape in staged corpus_zst {zst_name!r}")
        if staged_etag and (db_path.is_file() or has_val_file) and zst_path.is_file() and head.get("etag") == staged_etag and head.get("size") == zst_path.stat().st_size:
            prev_zst_path, prev_etag = zst_path, staged_etag
        else:
            prev_bytes, prev_etag = client.get_bytes_with_etag(target_r2_key)
            corpus_db.decompress_db_zst(prev_bytes, db_path)
            zst_path.write_bytes(prev_bytes)
        needs_bootstrap = False
    elif is_hot_migration:
        needs_bootstrap = False
    elif db_path.exists():
        db_path.unlink()

    val_ok = bool(
        has_val_file
        and val_path is not None
        and (needs_bootstrap or is_hot_migration or prev_etag == rs._normalize_etag(pending.get("corpus_etag")))
        and pending.get("validated_keys") == [k for k, _ in inbox_pairs]
    )
    if val_ok and val_path is not None:
        if db_path.is_file():
            prev_conn = corpus_db._open_existing_db(db_path)
            try:
                prev_counts = silver_split.get_hot_aware_counts(prev_conn)
            finally:
                prev_conn.close()
        else:
            prev_counts = {tbl: 0 for tbl in corpus_db.COUNT_TABLES}
        val_path.replace(db_path)
        conn = corpus_db.init_db(db_path)
    else:
        conn = corpus_db.init_db(db_path)
        prev_counts = silver_split.get_hot_aware_counts(conn)

    try:
        conn.execute("PRAGMA synchronous = OFF")
        conn.execute("PRAGMA temp_store = MEMORY")
        merged_pairs: list[tuple[str, pathlib.Path]] = []
        quarantined_keys: list[str] = []
        any_deleted = False
        if val_ok and val_path is not None:
            merged_pairs = list(inbox_pairs)
            any_deleted = bool(pending.get("validated_pbp_deleted"))
        else:
            if needs_bootstrap:
                for bf in bootstrap_files:
                    bp = pathlib.Path(bf)
                    if not bp.exists():
                        raise FileNotFoundError(f"Missing bootstrap bundle {bp}")
                    any_deleted |= bool(corpus_db.ingest_bundle(conn, bp, vacuum=False, count_pbp=False).get("pbp_deleted"))
            for k, bp in inbox_pairs:
                try:
                    any_deleted |= bool(corpus_db.ingest_bundle(conn, bp, vacuum=False, count_pbp=False).get("pbp_deleted"))
                    merged_pairs.append((k, bp))
                except rs.QUARANTINE_EXCS as exc:
                    rs._quarantine_submission(lambda: client, k, bp, exc, dry_run=args.dry_run)
                    quarantined_keys.append(k)

        cache_stale = not corpus_db._read_vbr_pbp_cache_meta(conn)[0]
        if not merged_pairs and not needs_bootstrap and not cache_stale and not (allow_cache_only and (is_hot_migration or hot_cold)):
            seeded = not args.dry_run and not pending.get("history_exists") and player_history.push_to_r2(client, staging_dir, pending)
            if quarantined_keys and not args.dry_run:
                pending_path.write_text(json.dumps({"keys": [], "staged": {}, "needs_sqlite_bootstrap": False}, indent=2), encoding="utf-8")
            print(f"No valid R2 submissions/ compacted (quarantined={len(quarantined_keys)}, history_seeded={bool(seeded)}).")
            return 0

        import portraits
        if portraits.has_pending_r2_sync(conn):
            ps = portraits.sync_pending_to_r2(client, conn, dry_run=args.dry_run)
            print(f"Synced {ps['synced']} pending portrait set(s) ({ps['objects']} object(s)) to R2 avatars/")
        if not (val_ok and pending.get("validated_backfill_ran")):
            corpus_db.backfill_compat_columns(conn)
        if not (val_ok and pending.get("validated_cache_ran")):
            any_deleted |= bool(corpus_db.cache_vbr_pbp_rallies(conn, vacuum=False).get("pbp_deleted"))
        hot_res = None
        if hot_cold:
            hot_res = silver_split.archive_and_strip_to_hot(client, conn, dry_run=args.dry_run)
        did_vacuum = bool(hot_res and hot_res.get("did_vacuum"))
        if not did_vacuum and any_deleted and corpus_db._cc.should_vacuum(conn):
            conn.execute("VACUUM")
            did_vacuum = True
        cur_counts = silver_split.get_hot_aware_counts(conn)
        need_verify = not (val_ok and pending.get("validated_integrity_ok"))
        if need_verify:
            corpus_db.verify_monotonic(prev_counts, cur_counts)
        if corpus_db._cc._read_cached_verify_counts(conn) is None:
            corpus_db.write_verify_counts_meta(conn)
        if need_verify or did_vacuum:
            corpus_db.verify_integrity(conn)
    finally:
        conn.close()
    t_c_prep = time.perf_counter()

    c_zst_s = c_arch_s = c_copy_s = 0.0
    copied_prev = False
    can_copy_prev = (not args.dry_run) and prev_etag is not None and hasattr(client, "copy_object")
    if not args.dry_run and (merged_pairs or can_copy_prev):
        def _timed_c(fn, *a, **kw):
            ts0 = time.perf_counter(); out = fn(*a, **kw); return out, time.perf_counter() - ts0
        with ThreadPoolExecutor(max_workers=3) as ex:
            zst_fut = ex.submit(_timed_c, corpus_db.compress_db_zst_checked, db_path)
            arch_fut = (
                ex.submit(
                    _timed_c, bronze_archive.archive_staged_submissions,
                    client, merged_pairs,
                    submitted_at_map=pending.get("validated_submitted_at"),
                    dry_run=False,
                )
                if merged_pairs else None
            )
            copy_fut = (
                ex.submit(_timed_c, client.copy_object, target_r2_key, target_prev_key, if_match=prev_etag)
                if can_copy_prev else None
            )
            if copy_fut is not None:
                copied_prev, c_copy_s = copy_fut.result()
                copied_prev = bool(copied_prev)
            new_zst, c_zst_s = zst_fut.result()
            arch_res, c_arch_s = arch_fut.result() if arch_fut is not None else ({"archived": [], "skipped": []}, 0.0)
    else:
        ts0 = time.perf_counter()
        new_zst = corpus_db.compress_db_zst_checked(db_path)
        c_zst_s = time.perf_counter() - ts0
        ts1 = time.perf_counter()
        arch_res = (
            bronze_archive.archive_staged_submissions(
                client, merged_pairs, submitted_at_map=pending.get("validated_submitted_at"), dry_run=args.dry_run
            )
            if merged_pairs else {"archived": [], "skipped": []}
        )
        c_arch_s = time.perf_counter() - ts1
    t_c_comp = time.perf_counter()
    if args.dry_run:
        print(
            f"[DRY-RUN] Silver {corpus_db.CORPUS_R2_KEY} ({len(new_zst):,}B, bootstrap={needs_bootstrap}, "
            f"merged={len(merged_pairs)}, quarantined={len(quarantined_keys)}, bronze_archived={len(arch_res['archived'])}): {cur_counts}"
        )
        return 0

    t_c_up0 = time.perf_counter()
    t_c_copy = t_c_up0
    put_kwargs: dict[str, Any] = {"if_match": prev_etag} if prev_etag is not None else {}
    uploaded_etag = client.put_bytes(target_r2_key, new_zst, "application/zstd", **put_kwargs)
    bronze_archive.verify_etag_md5(uploaded_etag, new_zst, target_r2_key)
    clean_etag = str(uploaded_etag).strip().strip('"') if uploaded_etag is not None else ""
    if not clean_etag or "-" in clean_etag:
        stored_sz = bronze_archive._remote_object_size(client, target_r2_key)
        if stored_sz != len(new_zst):
            raise RuntimeError(f"R2 upload size check failed for {target_r2_key} (expected {len(new_zst)}, got {stored_sz})")
    t_c_put = time.perf_counter()

    snap_key = f"corpus/snapshots/{dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%d')}.sqlite.zst"
    has_snap_index = isinstance(pending.get("existing_snapshots"), list)
    existing_snaps = set(pending.get("existing_snapshots") or ())

    def _put_snap() -> None:
        if has_snap_index:
            if snap_key in existing_snaps:
                return
        elif client.head_object(snap_key) is not None:
            return
        try:
            client.put_bytes(snap_key, new_zst, "application/zstd", if_none_match="*")
        except rs.R2PreconditionError:
            pass

    tasks = [lambda: player_history.push_to_r2(client, staging_dir, pending)]
    if not (has_snap_index and snap_key in existing_snaps):
        tasks.append(_put_snap)
    if not copied_prev and (prev_bytes is not None or prev_zst_path is not None):
        def _put_prev() -> None:
            raw_prev = prev_bytes if prev_bytes is not None else prev_zst_path.read_bytes()
            client.put_bytes(target_prev_key, raw_prev, "application/zstd")
        tasks.append(_put_prev)
    with ThreadPoolExecutor(max_workers=len(tasks)) as ex:
        for fut in [ex.submit(fn) for fn in tasks]:
            fut.result()
    t_c_side = time.perf_counter()

    del_keys = [k for k, _ in merged_pairs]
    if del_keys:
        if hasattr(client, "delete_keys"):
            client.delete_keys(del_keys)
        else:
            for k in del_keys:
                client.delete_key(k)
    shutil.rmtree(staging_dir / "_validated", ignore_errors=True)
    pending_path.write_text(json.dumps({"keys": [], "staged": {}, "needs_sqlite_bootstrap": False}, indent=2), encoding="utf-8")
    t_c_end = time.perf_counter()
    c_line = (
        f"Compact timings: total={t_c_end - t_c0:.2f}s ("
        f"db_prep={t_c_prep - t_c0:.2f}s, compress+arch+copy={t_c_comp - t_c_prep:.2f}s [zst={c_zst_s:.2f}s, bronze={c_arch_s:.2f}s, copy_prev={c_copy_s:.2f}s], "
        f"put_corpus={t_c_put - t_c_copy:.2f}s, "
        f"side_uploads={t_c_side - t_c_put:.2f}s, del_inbox={t_c_end - t_c_side:.2f}s)"
    )
    hot_note = f", cold_shards={hot_res['shards_uploaded']}" if hot_res else ""
    print(
        f"Compacted {len(merged_pairs)} inbox object(s) (quarantined={len(quarantined_keys)}, bootstrap={needs_bootstrap}, "
        f"bronze_archived={len(arch_res['archived'])}, bronze_skipped={len(arch_res['skipped'])}{hot_note}) into "
        f"{target_r2_key} ({len(new_zst):,}B): {cur_counts}"
    )
    print(c_line)
    if (sum_p := os.environ.get("GITHUB_STEP_SUMMARY")):
        with open(sum_p, "a", encoding="utf-8") as fh:
            fh.write(f"\n### Compact Timings\n- `{c_line}`\n")
    return 0


def run_hold_inbox(args: argparse.Namespace) -> int:
    """Move pending R2 submissions to held/ without deleting dedupe markers and clear local staging state."""
    import bronze_archive
    import r2_sync as rs

    staging_dir: pathlib.Path = args.staging_dir
    pending_path = staging_dir / ".pending_inbox.json"
    _, inbox_pairs, _, _ = rs._load_pending_inbox(staging_dir)
    if not pending_path.exists() or not inbox_pairs:
        print("No pending R2 submissions/ to hold.")
        return 0

    dry_run = bool(getattr(args, "dry_run", False))
    reason = str(getattr(args, "reason", "") or "").strip()
    client = None if dry_run else rs.create_r2_client(args.bucket)
    ts = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    held_keys: list[str] = []
    for key, bp in inbox_pairs:
        raw_bytes = bp.read_bytes()
        sha12 = hashlib.sha256(raw_bytes).hexdigest()[:12]
        safe_name = bronze_archive.sanitize_archive_name(posixpath.basename(key.replace("\\", "/")) or bp.name)
        held_key = f"held/{ts}_{sha12}_{safe_name}"
        if not dry_run:
            assert client is not None
            client.put_bytes(held_key, raw_bytes, "application/octet-stream")
            client.delete_key(key)
            bp.unlink(missing_ok=True)
        held_keys.append(held_key)

    if not dry_run:
        shutil.rmtree(staging_dir / "_validated", ignore_errors=True)
        pending_path.write_text(
            json.dumps({"keys": [], "staged": {}, "needs_sqlite_bootstrap": False}, indent=2),
            encoding="utf-8",
        )
        (staging_dir / ".build_uploaders.json").write_text("[]", encoding="utf-8")

    prefix = "[DRY-RUN] " if dry_run else ""
    suffix = f" (reason: {reason})" if reason else ""
    print(f"{prefix}Held {len(held_keys)} inbox bundle(s): {', '.join(held_keys)}{suffix}")
    return 0
