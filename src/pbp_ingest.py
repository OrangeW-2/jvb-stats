"""Contact-only play-by-play (PBP) rally extraction from `.vbr` replays and archives."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import gzip
import json
import os
import pathlib
import sys
import tempfile
import zipfile
from collections import Counter, defaultdict

import ingest as _ing
from pbp_arrays import M1_SET_RELABEL_KINDS, normalize_t2_sets
import r2_sync
import sanitize

_CONTACT_EVENT_TOKENS = (
    b'"combo"', b'"burst"', b'"bigspike"', b'"fx_impact"',
    b'"combo_burst"', b'"shock"', b'"float"', b'"sfx"',
)
VBR_PBP_EMPTY_CACHE_VER = "v9"


def _load_empty_pbp_cache(cache_path: pathlib.Path | None) -> dict[str, dict]:
    if cache_path is None or not cache_path.exists():
        return {}
    try:
        doc = json.loads(cache_path.read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"WARN: Failed reading empty PBP cache {cache_path}: {exc}", file=sys.stderr)
        return {}
    if not isinstance(doc, dict) or doc.get("ver") != VBR_PBP_EMPTY_CACHE_VER:
        return {}
    files = doc.get("files")
    return files if isinstance(files, dict) else {}


def _write_json_atomic(path: pathlib.Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw_bytes = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    tmp_path: pathlib.Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False
        ) as tf:
            tmp_path = pathlib.Path(tf.name)
            tf.write(raw_bytes)
        tmp_path.replace(path)
    except Exception:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise


def _write_json_gz_atomic(path: pathlib.Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw_bytes = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    tmp_path: pathlib.Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False
        ) as tf:
            tmp_path = pathlib.Path(tf.name)
            with gzip.GzipFile(fileobj=tf, mode="wb", compresslevel=6) as gf:
                gf.write(raw_bytes)
        tmp_path.replace(path)
    except Exception:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise


def _clean_contact(c: dict) -> dict:
    out = {
        "key": c.get("key"),
        "name": c.get("name"),
        "side": int(c["side"]),
        "kind": str(c["kind"]),
        "touch_no": int(c["touch_no"]),
        "power": round(float(c.get("power", 0.0)), 4),
        "is_float": bool(c.get("is_float", False)),
    }
    if c.get("t") is not None:
        out["t"] = round(float(c["t"]), 3)
    for vk in ("p", "d", "a"):
        v = c.get(vk)
        if isinstance(v, (list, tuple)) and len(v) == 3:
            out[vk] = [round(float(v[0]), 4), round(float(v[1]), 4), round(float(v[2]), 4)]
    if isinstance(c.get("tier"), int) and not isinstance(c.get("tier"), bool):
        out["tier"] = int(c["tier"])
    if isinstance(c.get("hv"), bool):
        out["hv"] = c["hv"]
    blk_sub = c.get("blk_sub")
    if blk_sub is not None:
        if not isinstance(blk_sub, (str, int, bool)):
            raise ValueError(f"Unexpected blk_sub type: {type(blk_sub).__name__} ({blk_sub!r})")
        out["blk_sub"] = blk_sub
    return out


def _clean_rally(r: dict) -> dict:
    out = {
        "rally_id": r["rally_id"],
        "session": r["session"],
        "seed": r.get("seed"),
        "ts": r.get("ts", 0.0),
        "mode": r.get("mode", ""),
        "team_pos": list(r.get("team_pos", [])),
        "team_neg": list(r.get("team_neg", [])),
        "winner_side": int(r["winner_side"]),
        "reason": r.get("reason", ""),
        "src": r.get("src", "archive"),
        **({"block_ok": True} if r.get("block_ok") else {}),
        "contacts": [_clean_contact(c) for c in r.get("contacts", [])],
    }
    for fk in ("z_flip", "coord_ver"):
        if r.get(fk) is not None:
            out[fk] = int(r[fk])
    for fk in ("half_w", "half_l"):
        if r.get(fk) is not None:
            out[fk] = round(float(r[fk]), 2)
    for vk in ("floor_p", "crack_p"):
        v = r.get(vk)
        if isinstance(v, (list, tuple)) and len(v) == 3:
            out[vk] = [round(float(v[0]), 3), round(float(v[1]), 3), round(float(v[2]), 3)]
    return out


def _relink_key(
    key: str | None,
    sid_latest: dict[str, str],
    name_to_sid: dict[str, str],
) -> tuple[str | None, str | None]:
    if not key or key == _ing.CPU_KEY:
        return key, None
    if key.startswith("NAME::"):
        nm = key.split("::", 1)[1]
        new_key, disp = _ing.resolve_player_key(nm, None, False, sid_latest, name_to_sid)
        return new_key, disp
    if key.startswith("SID::"):
        sid = key.split("::", 1)[1]
        return key, sid_latest.get(sid)
    return key, None


def _relink_rally(
    r: dict,
    sid_latest: dict[str, str],
    name_to_sid: dict[str, str],
    cache: dict[str | None, tuple[str | None, str | None]] | None = None,
    inplace: bool = False,
) -> dict:
    if not inplace:
        r = _clean_rally(r)
    if cache is None:
        r["team_pos"] = [_relink_key(k, sid_latest, name_to_sid)[0] for k in r["team_pos"]]
        r["team_neg"] = [_relink_key(k, sid_latest, name_to_sid)[0] for k in r["team_neg"]]
        for c in r["contacts"]:
            nk, disp = _relink_key(c.get("key"), sid_latest, name_to_sid)
            c["key"] = nk
            if disp:
                c["name"] = disp
        return r

    for team_key in ("team_pos", "team_neg"):
        team = r[team_key]
        for idx, k in enumerate(team):
            if not k or not k.startswith("NAME::"):
                continue
            res = cache.get(k)
            if res is None:
                res = _relink_key(k, sid_latest, name_to_sid)
                cache[k] = res
            if res[0] != k:
                team[idx] = res[0]

    for c in r["contacts"]:
        ck = c.get("key")
        if ck and ck.startswith("SID::"):
            res = cache.get(ck)
            if res is None:
                res = (ck, sid_latest.get(ck[5:]))
                cache[ck] = res
            if res[1]:
                c["name"] = res[1]
            continue
        if not ck or not ck.startswith("NAME::"):
            continue
        res = cache.get(ck)
        if res is None:
            res = _relink_key(ck, sid_latest, name_to_sid)
            cache[ck] = res
        c["key"] = res[0]
        if res[1]:
            c["name"] = res[1]
    normalize_t2_sets(r["contacts"])
    return r


def _relink_rallies_batch(
    rallies: list[dict],
    sid_latest: dict[str, str],
    name_to_sid: dict[str, str],
    *,
    inplace_ids: set[int] | None = None,
    all_inplace: bool = False,
) -> list[dict]:
    """Relink player keys/names and normalize M1 touch-2 sets across rallies in one fast pass."""
    sid_disp = {f"SID::{sid}": nm for sid, nm in sid_latest.items()}
    sid_get = sid_disp.get
    name_cache: dict[str, tuple[str, str]] = {}
    resolve_fn = _ing.resolve_player_key
    m1_kinds = M1_SET_RELABEL_KINDS
    out: list[dict] = []
    append = out.append
    for r in rallies:
        if not all_inplace and (inplace_ids is None or id(r) not in inplace_ids):
            r = _clean_rally(r)
        for team_key in ("team_pos", "team_neg"):
            team = r[team_key]
            for idx, k in enumerate(team):
                if k and k[0] == "N" and k.startswith("NAME::"):
                    res = name_cache.get(k)
                    if res is None:
                        res = resolve_fn(k[6:], None, False, sid_latest, name_to_sid)
                        name_cache[k] = res
                    if res[0] != k:
                        team[idx] = res[0]
        cs = r["contacts"]
        prev_c: dict | None = None
        for c in cs:
            ck = c.get("key")
            if ck:
                disp = sid_get(ck)
                if disp is not None:
                    c["name"] = disp
                elif ck[0] == "N" and ck.startswith("NAME::"):
                    res = name_cache.get(ck)
                    if res is None:
                        res = resolve_fn(ck[6:], None, False, sid_latest, name_to_sid)
                        name_cache[ck] = res
                    c["key"] = res[0]
                    if res[1]:
                        c["name"] = res[1]
            if (
                prev_c is not None
                and prev_c["touch_no"] == 2
                and prev_c["kind"] in m1_kinds
                and c["side"] == prev_c["side"]
            ):
                prev_c["kind"] = "set"
            prev_c = c
        append(r)
    return out
def _session_key(r: dict) -> str:
    seed = r.get("seed")
    return f"seed:{seed}" if seed is not None else f"file:{r['session']}"


def _session_rank(rs: list[dict]) -> tuple[int, int, int]:
    """Archived full-contact sessions outrank `.vbr`-reconstructed PBP for one seed."""
    if not rs:
        return (-1, 0, 0)
    is_full = 1 if rs[0].get("src", "archive") != "vbr" else 0
    return (is_full, len(rs), int(bool(rs[0].get("block_ok"))))


def _merge_rallies_by_session(archived: list[dict], live: list[dict]) -> list[dict]:
    by_file: dict[str, tuple[tuple[int, int, int, int], list[dict]]] = {}
    by_seed: dict[int, list[tuple[float, tuple[int, int, int, int], list[dict]]]] = defaultdict(list)
    for is_live, pool in ((0, archived), (1, live)):
        grouped: dict[str, list[dict]] = defaultdict(list)
        for r in pool:
            grouped[str(r.get("session") or "")].append(r)
        for sname, rs in grouped.items():
            rk = (*_session_rank(rs), is_live)
            sd = rs[0].get("seed")
            if sd is None:
                fkey = f"file:{sname}"
                prev = by_file.get(fkey)
                if prev is None or rk >= prev[0]:
                    by_file[fkey] = (rk, rs)
            else:
                end_ts = max(float(r.get("ts") or 0.0) for r in rs)
                by_seed[sd].append((end_ts, rk, rs))

    merged: list[dict] = []
    for fkey in sorted(by_file):
        merged.extend(by_file[fkey][1])
    for sd in sorted(by_seed):
        for cl in sanitize.cluster_seed_rally_sessions(by_seed[sd]):
            best_rs = max(cl, key=lambda it: it[1])[2]
            merged.extend(best_rs)
    merged.sort(key=lambda r: (r["session"], r["rally_id"]))
    return merged


def _vbr_entry_ts(item: dict) -> float:
    mt = str(item.get("mtime_utc") or "")
    if not mt:
        return 0.0
    try:
        parsed = dt.datetime.fromisoformat(mt.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.timestamp()
    except Exception as exc:
        print(f"WARN: Invalid VBR mtime_utc {mt!r}: {exc}", file=sys.stderr)
        return 0.0


def _read_pbp_vbr_worker(lp: pathlib.Path) -> tuple[float, dict, list, list] | None:
    import vbr_pbp
    try:
        meta, slots, events = _ing.read_vbr_file_meta_slots_events(
            lp, keep_event_kinds=vbr_pbp.PBP_EVENT_KINDS,
            keep_sfx_names=vbr_pbp.SFX_ALLOW, skip_d_kinds=vbr_pbp.PRESENCE_KINDS,
        )
        return lp.stat().st_mtime, meta, slots, events
    except Exception:
        return None


def _collect_vbr_pbp_rallies(
    local_root: pathlib.Path | None,
    include_local: bool,
    submissions_dir: pathlib.Path | None,
    sid_latest: dict[str, str],
    name_to_sid: dict[str, str],
    covered_seeds: set,
    archived_seeds: set,
    stats: Counter,
    local_covered_seeds: set | None = None,
    preparsed_vbr: dict[str, tuple[float, dict, list, list]] | None = None,
    prof_recs: list | None = None,
    empty_cache_path: pathlib.Path | None = None,
    cached_vbr_seeds: set[int] | None = None,
) -> list[dict]:
    """Reconstruct contact-only PBP from `.vbr` replay events (never 3D frames).

    Reads `replays/vbr_replays.json` from collector `v1.1` submissions and, when
    local data is enabled, local `.vbr` replays whose seed is not already covered
    by an archived session. Duplicate copies of one `match_seed` keep the
    longest reconstruction.
    """
    import vbr_pbp

    prof_idx = _ing._mode_ts_index(prof_recs) if prof_recs else None
    best_files: dict[tuple, list[dict]] = {}
    seed_items: dict[Any, list[tuple[float, dict, dict | None, tuple[tuple[int, int, int, int], list[dict]]]]] = defaultdict(list)

    def _last_pt(events: list) -> dict | None:
        for ev in reversed(events):
            if isinstance(ev, dict) and ev.get("k") == "point" and isinstance(ev.get("d"), dict):
                return ev["d"]
        return None

    def keep_vbr(seed: Any, mt_ts: float, meta: dict, events: list, file_key: tuple, rallies: list[dict]) -> None:
        if not rallies:
            return
        if seed is None:
            prev = best_files.get(file_key)
            if prev is None or len(rallies) > len(prev):
                best_files[file_key] = rallies
            return
        rank = (len(rallies), int(bool(rallies[0].get("block_ok"))), sanitize.vbr_event_coord_count(events), len(events))
        seed_items[seed].append((mt_ts, meta, _last_pt(events), (rank, rallies)))

    if submissions_dir and submissions_dir.exists():
        for zp in sorted(submissions_dir.glob("*.zip")):
            try:
                entries = _ing._load_zip_vbr_entries(zp, require_tokens=_CONTACT_EVENT_TOKENS)
                if entries is None:
                    continue
            except Exception as exc:
                print(f"WARN: Failed reading ZIP VBR JSON {zp}: {exc}", file=sys.stderr)
                stats["zip_vbr_read_errors"] += 1
                continue
            for item in entries:
                if not isinstance(item, dict):
                    continue
                meta = item.get("meta") or {}
                seed = meta.get("match_seed")
                if seed is not None and seed in covered_seeds:
                    stats["vbr_skipped_archived"] += 1
                    continue
                name = str(item.get("file") or f"{zp.name}.vbr")
                mt_ts = _vbr_entry_ts(item)
                evs_item = item.get("events") or []
                try:
                    rallies, _ = vbr_pbp.reconstruct_with_stats(
                        name, mt_ts, meta,
                        item.get("slots") or [], evs_item,
                        sid_latest, name_to_sid, prof_recs=prof_recs, prof_idx=prof_idx,
                    )
                except Exception:
                    stats["vbr_reconstruct_errors"] += 1
                    continue
                stats["zip_vbr_replays"] += 1
                keep_vbr(seed, mt_ts, meta, evs_item, ("file", zp.name, name), rallies)

    import corpus_db
    db_path = corpus_db.find_corpus_db(submissions_dir)
    if cached_vbr_seeds is None:
        cached_vbr_seeds = corpus_db.get_cached_vbr_pbp_seeds(db_path) if db_path is not None else set()
    sqlite_skip_seeds = covered_seeds | cached_vbr_seeds
    for src_id, mt_ts, meta, slots, events in r2_sync.iter_json_gz_vbr_entries(
        submissions_dir, skip_seeds=sqlite_skip_seeds or None
    ):
        seed = meta.get("match_seed")
        if seed is not None and seed in sqlite_skip_seeds:
            stats["vbr_skipped_archived"] += 1
            continue
        vbr_name = src_id.split(":", 1)[1] if ":" in src_id else src_id
        try:
            rallies, _ = vbr_pbp.reconstruct_with_stats(
                vbr_name, mt_ts, meta, slots, events, sid_latest, name_to_sid,
                prof_recs=prof_recs, prof_idx=prof_idx,
            )
        except Exception:
            stats["vbr_reconstruct_errors"] += 1
            continue
        stats["json_gz_vbr_replays"] += 1
        keep_vbr(seed, mt_ts, meta, events, ("file", src_id), rallies)

    if include_local and local_root and (local_root / "replays").exists():
        skip_local = covered_seeds | archived_seeds if local_covered_seeds is None else local_covered_seeds
        empty_files = _load_empty_pbp_cache(empty_cache_path)
        empty_dirty = False
        replays_dir = local_root / "replays"
        replays_resolved = replays_dir.resolve()
        replays_prefix = str(replays_resolved)
        seen_empty_keys: set[str] = set()
        path_meta: dict[pathlib.Path, tuple[str, int, int]] = {}
        uncovered_paths: list[tuple[pathlib.Path, Any]] = []
        preparsed_items: list[tuple[pathlib.Path, Any, tuple[float, dict, list, list]]] = []
        for path in sorted(replays_dir.glob("*.vbr")):
            stats["local_vbr_scanned"] += 1
            ekey = str(replays_resolved / path.name)
            seen_empty_keys.add(ekey)
            pst = path.stat()
            path_meta[path] = (ekey, pst.st_size, pst.st_mtime_ns)
            ec = empty_files.get(ekey)
            if (
                isinstance(ec, dict)
                and ec.get("size") == pst.st_size
                and ec.get("mtime_ns") == pst.st_mtime_ns
            ):
                stats["local_vbr_skipped_empty"] += 1
                continue
            cached_ent = preparsed_vbr.get(path.name) if preparsed_vbr else None
            if cached_ent is not None:
                seed = cached_ent[1].get("match_seed")
                if seed is not None and seed in skip_local:
                    stats["local_vbr_skipped_covered"] += 1
                    continue
                preparsed_items.append((path, seed, cached_ent))
                continue
            try:
                meta = _ing.read_vbr_file_meta(path)
            except Exception:
                stats["vbr_read_errors"] += 1
                continue
            seed = meta.get("match_seed")
            if seed is not None and seed in skip_local:
                stats["local_vbr_skipped_covered"] += 1
                continue
            uncovered_paths.append((path, seed))

        keep_kinds = set(vbr_pbp.PBP_EVENT_KINDS)

        def _parse_local(item: tuple[pathlib.Path, Any]) -> tuple[pathlib.Path, Any, float, dict, list, list[dict] | None]:
            lp, lseed = item
            try:
                meta, slots, events = _ing.read_vbr_file_meta_slots_events(
                    lp, keep_event_kinds=keep_kinds,
                    keep_sfx_names=vbr_pbp.SFX_ALLOW, skip_d_kinds=vbr_pbp.PRESENCE_KINDS,
                )
                mt_ts = lp.stat().st_mtime
                rs, _ = vbr_pbp.reconstruct_with_stats(
                    lp.name, mt_ts, meta, slots, events, sid_latest, name_to_sid,
                    prof_recs=prof_recs, prof_idx=prof_idx,
                )
                return lp, lseed, mt_ts, meta, events, rs
            except Exception:
                return lp, lseed, 0.0, {}, [], None

        parsed_local: list[tuple[pathlib.Path, Any, float, dict, list, list[dict] | None]] = []
        for lp, lseed, (mt_ts, meta, slots, events) in preparsed_items:
            try:
                rs, _ = vbr_pbp.reconstruct_with_stats(
                    lp.name, mt_ts, meta, slots, events, sid_latest, name_to_sid,
                    prof_recs=prof_recs, prof_idx=prof_idx,
                )
                parsed_local.append((lp, lseed, mt_ts, meta, events, rs))
            except Exception:
                parsed_local.append((lp, lseed, mt_ts, meta, events, None))
        if len(uncovered_paths) >= 4:
            raw_parsed: list[tuple[float, dict, list, list] | None] | None = None
            try:
                from concurrent.futures import ProcessPoolExecutor
                n_w = min(os.cpu_count() or 2, 8, len(uncovered_paths))
                with ProcessPoolExecutor(max_workers=n_w) as ex:
                    raw_parsed = list(ex.map(_read_pbp_vbr_worker, [lp for lp, _ in uncovered_paths]))
            except Exception:
                raw_parsed = None
            if raw_parsed is not None:
                for (lp, lseed), res in zip(uncovered_paths, raw_parsed):
                    if res is None:
                        parsed_local.append((lp, lseed, 0.0, {}, [], None))
                        continue
                    try:
                        mt_ts, meta, slots, events = res
                        rs, _ = vbr_pbp.reconstruct_with_stats(
                            lp.name, mt_ts, meta, slots, events, sid_latest, name_to_sid,
                            prof_recs=prof_recs, prof_idx=prof_idx,
                        )
                        parsed_local.append((lp, lseed, mt_ts, meta, events, rs))
                    except Exception:
                        parsed_local.append((lp, lseed, 0.0, {}, [], None))
            else:
                parsed_local.extend(_parse_local(item) for item in uncovered_paths)
        elif len(uncovered_paths) > 1:
            with ThreadPoolExecutor(max_workers=min(2, len(uncovered_paths))) as ex:
                parsed_local.extend(ex.map(_parse_local, uncovered_paths))
        else:
            parsed_local.extend(_parse_local(item) for item in uncovered_paths)
        for lp, lseed, mt_ts, meta, events, rs in parsed_local:
            ekey, psize, pmtime = path_meta[lp]
            if rs is None:
                stats["vbr_read_errors"] += 1
            elif not rs:
                empty_files[ekey] = {"size": psize, "mtime_ns": pmtime, "seed": lseed}
                empty_dirty = True
            else:
                if ekey in empty_files:
                    del empty_files[ekey]
                    empty_dirty = True
                keep_vbr(lseed, mt_ts, meta, events, ("file", lp.name), rs)
        stale_keys = [
            k for k in empty_files
            if k not in seen_empty_keys and pathlib.Path(k).parent == pathlib.Path(replays_prefix)
        ]
        if stale_keys:
            for k in stale_keys:
                del empty_files[k]
            empty_dirty = True
        if empty_dirty and empty_cache_path is not None:
            _write_json_atomic(empty_cache_path, {"ver": VBR_PBP_EMPTY_CACHE_VER, "files": empty_files})

    out: list[dict] = []
    n_replays = len(best_files)
    for rallies in best_files.values():
        out.extend(rallies)
    for items in seed_items.values():
        for cl in sanitize.cluster_same_seed_vbr(items):
            out.extend(max(cl, key=lambda it: it[3][0])[3][1])
            n_replays += 1
    stats["vbr_pbp_replays"] += n_replays
    stats["vbr_pbp_rallies"] += len(out)
    return out


def extract_pbp_rallies(
    local_root: pathlib.Path | None,
    include_local: bool,
    sid_latest: dict[str, str],
    name_to_sid: dict[str, str],
    archive_path: pathlib.Path | None = None,
    submissions_dir: pathlib.Path | None = None,
    preloaded_archive_bytes: bytes | None = None,
    preloaded_archive_doc: dict | None = None,
    preparsed_vbr: dict[str, tuple[float, dict, list, list]] | None = None,
    prof_recs: list | None = None,
    empty_cache_path: pathlib.Path | None = None,
) -> dict:
    """Extract contact-only PBP rallies from `.vbr` replays and existing contact archives."""
    stats = Counter()
    comm_rallies: list[dict] = []

    if submissions_dir and submissions_dir.exists():
        for zp in sorted(submissions_dir.glob("*.zip")):
            try:
                with zipfile.ZipFile(zp, "r") as zf:
                    for info in zf.infolist():
                        norm = info.filename.replace("\\", "/")
                        if info.is_dir() or norm.endswith("/"):
                            continue
                        nm_low = norm.lower()
                        if "pbp" in nm_low and (nm_low.endswith(".json") or nm_low.endswith(".json.gz")):
                            try:
                                raw = r2_sync.read_zip_member_limited(zf, info.filename, r2_sync.MAX_ZIP_PBP_BYTES)
                                if nm_low.endswith(".gz"):
                                    raw = r2_sync.read_gzip_bytes_limited(raw, r2_sync.MAX_ZIP_PBP_BYTES)
                                doc = sanitize.loads_strict_json(raw)
                                rs = doc.get("rallies", []) if isinstance(doc, dict) else []
                                comm_rallies.extend(r for r in rs if isinstance(r, dict))
                                stats["zip_pbp_json_files"] += 1
                            except Exception as exc:
                                print(f"WARN: Failed reading ZIP PBP member {zp.name}:{info.filename}: {exc}", file=sys.stderr)
                                continue
            except Exception as exc:
                print(f"WARN: Failed opening ZIP {zp} for PBP: {exc}", file=sys.stderr)
                continue

    import corpus_db
    sqlite_rallies: list[dict] = []
    cached_vbr_seeds: set[int] | None = None
    db_path = corpus_db.find_corpus_db(submissions_dir)
    if db_path is not None:
        cached_vbr_seeds = corpus_db.get_cached_vbr_pbp_seeds(db_path)
        sqlite_rallies = corpus_db.iter_sqlite_pbp_rallies(db_path)
    gz_rallies: list[dict] = []
    for _, doc in r2_sync.iter_json_gz_docs(submissions_dir):
        raw = doc.get("pbp_rallies") if doc.get("pbp_rallies") is not None else doc.get("rallies")
        if isinstance(raw, list):
            gz_rallies.extend(r for r in raw if isinstance(r, dict))
    zip_rallies = comm_rallies
    comm_rallies = (
        sqlite_rallies if (not zip_rallies and not gz_rallies)
        else (zip_rallies + sqlite_rallies + gz_rallies)
    )
    sqlite_only_comm = bool(sqlite_rallies) and not zip_rallies and not gz_rallies

    archived: list[dict] = []
    arch_vbr_ver: Any = None
    if preloaded_archive_doc is not None:
        arch_doc = preloaded_archive_doc
        if not isinstance(arch_doc, dict):
            raise ValueError(f"Expected JSON object in PBP archive {archive_path}")
        raw_rallies = arch_doc.get("rallies", [])
        if not isinstance(raw_rallies, list):
            raise ValueError(f"Expected list for 'rallies' in PBP archive {archive_path}")
        arch_vbr_ver = arch_doc.get("vbr_ver")
        archived = raw_rallies
    elif archive_path is not None and archive_path.exists():
        raw_arch = (
            preloaded_archive_bytes
            if preloaded_archive_bytes is not None
            else r2_sync.read_gzip_bytes_limited(
                archive_path.read_bytes(), r2_sync.MAX_CORPUS_GZIP_DECOMP_BYTES
            )
        )
        arch_doc = sanitize.loads_strict_json(raw_arch)
        if not isinstance(arch_doc, dict):
            raise ValueError(f"Expected JSON object in PBP archive {archive_path}")
        raw_rallies = arch_doc.get("rallies", [])
        if not isinstance(raw_rallies, list):
            raise ValueError(f"Expected list for 'rallies' in PBP archive {archive_path}")
        arch_vbr_ver = arch_doc.get("vbr_ver")
        archived = raw_rallies
    arch_vbr_fresh = arch_vbr_ver == VBR_PBP_EMPTY_CACHE_VER

    archived_full_seeds: set = set()
    all_archived_seeds: set = set()
    arch_sess: set[str] = set()
    for r in archived:
        if archive_path is not None:
            arch_sess.add(str(r.get("session") or _session_key(r)))
        sd = r.get("seed")
        if sd is not None:
            all_archived_seeds.add(sd)
            if r.get("src", "archive") != "vbr":
                archived_full_seeds.add(sd)
    for r in comm_rallies:
        sd = r.get("seed")
        if sd is not None:
            all_archived_seeds.add(sd)
            if r.get("src", "archive") != "vbr":
                archived_full_seeds.add(sd)

    vbr_rallies = _collect_vbr_pbp_rallies(
        local_root, include_local, submissions_dir, sid_latest, name_to_sid,
        set(), archived_full_seeds, stats,
        local_covered_seeds=(all_archived_seeds if arch_vbr_fresh else archived_full_seeds),
        preparsed_vbr=preparsed_vbr,
        prof_recs=prof_recs,
        empty_cache_path=empty_cache_path,
        cached_vbr_seeds=cached_vbr_seeds,
    )

    rallies_out: list[dict] = []
    if comm_rallies:
        if sqlite_only_comm and not vbr_rallies:
            rallies_out = comm_rallies
        else:
            rallies_out = _merge_rallies_by_session(comm_rallies, rallies_out)
    if vbr_rallies:
        rallies_out = _merge_rallies_by_session(rallies_out, vbr_rallies)

    if archive_path is not None:
        stats["archived_sessions_loaded"] = len(arch_sess)
        if rallies_out:
            arch_coord_n = sum(1 for r in archived for c in r.get("contacts", ()) if c.get("p") is not None)
            arch_blk_n = sum(1 for r in archived if r.get("block_ok"))
            inplace_ids = {id(r) for r in archived}
            inplace_ids.update(id(r) for r in sqlite_rallies)
            to_relink = _merge_rallies_by_session(archived, rallies_out)
            merged = _relink_rallies_batch(to_relink, sid_latest, name_to_sid, inplace_ids=inplace_ids)
            merged_sess = {str(r.get("session") or _session_key(r)) for r in merged}
            merged_coord_n = sum(1 for r in merged for c in r.get("contacts", ()) if c.get("p") is not None)
            merged_blk_n = sum(1 for r in merged if r.get("block_ok"))
            enriched = (merged_coord_n != arch_coord_n) or (merged_blk_n != arch_blk_n)
        else:
            merged = _relink_rallies_batch(archived, sid_latest, name_to_sid, all_inplace=True)
            merged_sess = arch_sess
            enriched = False
        stats["merged_rallies"] = len(merged)
        if not archive_path.exists() or not arch_vbr_fresh or len(merged) != len(archived) or merged_sess != arch_sess or enriched:
            _write_json_gz_atomic(archive_path, {"vbr_ver": VBR_PBP_EMPTY_CACHE_VER, "rallies": merged})
        return {"rallies": merged, "stats": dict(stats)}

    if sqlite_only_comm and not vbr_rallies:
        relinked = _relink_rallies_batch(rallies_out, sid_latest, name_to_sid, all_inplace=True)
    else:
        inplace_ids = {id(r) for r in vbr_rallies}
        inplace_ids.update(id(r) for r in sqlite_rallies)
        relinked = _relink_rallies_batch(rallies_out, sid_latest, name_to_sid, inplace_ids=inplace_ids)
    stats["merged_rallies"] = len(relinked)
    return {"rallies": relinked, "stats": dict(stats)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Export compact contact-only PBP telemetry (.json.gz) from local `.vbr` replays.")
    parser.add_argument("--local-root", type=pathlib.Path, default=_ing.DEFAULT_LOCAL_ROOT, help="Local Godot userdata root")
    parser.add_argument("--export-pbp", type=pathlib.Path, required=True, help="Output .json.gz path")
    args = parser.parse_args()
    blobs = _ing.discover_profile_blobs(args.local_root, None, include_local=True)
    sid_lat, _, nm_sid = _ing.build_identity_maps(blobs)
    res = extract_pbp_rallies(args.local_root, True, sid_lat, nm_sid)
    _write_json_gz_atomic(args.export_pbp, {"rallies": res["rallies"]})
    print(f"Exported {len(res['rallies'])} rallies to {args.export_pbp}")
