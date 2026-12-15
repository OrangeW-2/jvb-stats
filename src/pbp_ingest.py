"""Contact-only play-by-play (PBP) rally extraction from `.vbr` replays and archives."""

from __future__ import annotations

import argparse
import datetime as dt
import gzip
import json
import pathlib
import zipfile
from collections import Counter, defaultdict

import ingest as _ing
import r2_sync


def _clean_rally(r: dict) -> dict:
    return {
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
        "contacts": [
            {
                "key": c.get("key"),
                "name": c.get("name"),
                "side": int(c["side"]),
                "kind": str(c["kind"]),
                "touch_no": int(c["touch_no"]),
                "power": round(float(c.get("power", 0.0)), 4),
                "is_float": bool(c.get("is_float", False)),
            }
            for c in r.get("contacts", [])
        ],
    }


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
) -> dict:
    r = _clean_rally(r)
    r["team_pos"] = [_relink_key(k, sid_latest, name_to_sid)[0] for k in r["team_pos"]]
    r["team_neg"] = [_relink_key(k, sid_latest, name_to_sid)[0] for k in r["team_neg"]]
    for c in r["contacts"]:
        nk, disp = _relink_key(c.get("key"), sid_latest, name_to_sid)
        c["key"] = nk
        if disp:
            c["name"] = disp
    return r


def _session_key(r: dict) -> str:
    seed = r.get("seed")
    return f"seed:{seed}" if seed is not None else f"file:{r['session']}"


def _session_rank(rs: list[dict]) -> tuple[int, int]:
    """Archived full-contact sessions outrank `.vbr`-reconstructed PBP for one seed."""
    if not rs:
        return (-1, 0)
    is_full = 1 if rs[0].get("src", "archive") != "vbr" else 0
    return (is_full, len(rs))


def _merge_rallies_by_session(archived: list[dict], live: list[dict]) -> list[dict]:
    arch_by_sess: dict[str, list[dict]] = defaultdict(list)
    live_by_sess: dict[str, list[dict]] = defaultdict(list)
    for r in archived:
        arch_by_sess[_session_key(r)].append(r)
    for r in live:
        live_by_sess[_session_key(r)].append(r)

    merged: list[dict] = []
    for sk in sorted(set(arch_by_sess) | set(live_by_sess)):
        a_rs = arch_by_sess.get(sk, [])
        l_rs = live_by_sess.get(sk, [])
        chosen = l_rs if _session_rank(l_rs) >= _session_rank(a_rs) else a_rs
        merged.extend(chosen)
    merged.sort(key=lambda r: (r["session"], r["rally_id"]))
    return merged


def _vbr_entry_ts(item: dict) -> float:
    mt = str(item.get("mtime_utc") or "")
    try:
        return dt.datetime.fromisoformat(mt.replace("Z", "+00:00")).timestamp()
    except Exception:
        return 0.0


def _collect_vbr_pbp_rallies(
    local_root: pathlib.Path | None,
    include_local: bool,
    submissions_dir: pathlib.Path | None,
    sid_latest: dict[str, str],
    name_to_sid: dict[str, str],
    covered_seeds: set,
    archived_seeds: set,
    stats: Counter,
) -> list[dict]:
    """Reconstruct contact-only PBP from `.vbr` replay events (never 3D frames).

    Reads `replays/vbr_replays.json` from collector `v1.1` submissions and, when
    local data is enabled, local `.vbr` replays whose seed is not already covered
    by an archived full-contact session. Duplicate copies of one `match_seed`
    keep the longest reconstruction.
    """
    import vbr_pbp

    best: dict[tuple, list[dict]] = {}

    def keep(key: tuple, rallies: list[dict]) -> None:
        prev = best.get(key)
        if prev is None or len(rallies) > len(prev):
            best[key] = rallies

    if submissions_dir and submissions_dir.exists():
        for zp in sorted(submissions_dir.glob("*.zip")):
            try:
                with zipfile.ZipFile(zp, "r") as zf:
                    vbr_nm = r2_sync.find_zip_member(zf, "replays/vbr_replays.json")
                    if vbr_nm is None:
                        continue
                    raw_vbr = r2_sync.read_zip_member_limited(
                        zf, vbr_nm, r2_sync.MAX_ZIP_VBR_JSON_BYTES
                    )
                    entries = json.loads(raw_vbr.decode("utf-8"))
            except Exception:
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
                try:
                    rallies, _ = vbr_pbp.reconstruct_with_stats(
                        name, _vbr_entry_ts(item), meta,
                        item.get("slots") or [], item.get("events") or [],
                        sid_latest, name_to_sid,
                    )
                except Exception:
                    stats["vbr_reconstruct_errors"] += 1
                    continue
                stats["zip_vbr_replays"] += 1
                keep(("seed", seed) if seed is not None else ("file", zp.name, name), rallies)

    for src_id, mt_ts, meta, slots, events in r2_sync.iter_json_gz_vbr_entries(submissions_dir):
        seed = meta.get("match_seed")
        if seed is not None and (seed in covered_seeds or seed in archived_seeds):
            stats["vbr_skipped_archived"] += 1
            continue
        vbr_name = src_id.split(":", 1)[1] if ":" in src_id else src_id
        try:
            rallies, _ = vbr_pbp.reconstruct_with_stats(
                vbr_name, mt_ts, meta, slots, events, sid_latest, name_to_sid,
            )
        except Exception:
            stats["vbr_reconstruct_errors"] += 1
            continue
        stats["json_gz_vbr_replays"] += 1
        keep(("seed", seed) if seed is not None else ("file", src_id), rallies)

    if include_local and local_root and (local_root / "replays").exists():
        for path in sorted((local_root / "replays").glob("*.vbr")):
            stats["local_vbr_scanned"] += 1
            try:
                meta, _, _ = _ing.read_vbr_file_meta_slots_events(path, keep_event_kinds={"point"})
            except Exception:
                stats["vbr_read_errors"] += 1
                continue
            seed = meta.get("match_seed")
            if seed is not None and (seed in covered_seeds or seed in archived_seeds):
                stats["local_vbr_skipped_covered"] += 1
                continue
            try:
                meta, slots, events = _ing.read_vbr_file_meta_slots_events(
                    path, keep_event_kinds=set(vbr_pbp.PBP_EVENT_KINDS)
                )
                rallies, _ = vbr_pbp.reconstruct_with_stats(
                    path.name, path.stat().st_mtime, meta, slots, events, sid_latest, name_to_sid
                )
            except Exception:
                stats["vbr_read_errors"] += 1
                continue
            keep(("seed", seed) if seed is not None else ("file", path.name), rallies)

    out: list[dict] = []
    for rallies in best.values():
        out.extend(rallies)
    stats["vbr_pbp_replays"] += len(best)
    stats["vbr_pbp_rallies"] += len(out)
    return out


def extract_pbp_rallies(
    local_root: pathlib.Path | None,
    include_local: bool,
    sid_latest: dict[str, str],
    name_to_sid: dict[str, str],
    archive_path: pathlib.Path | None = None,
    submissions_dir: pathlib.Path | None = None,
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
                                doc = json.loads(raw.decode("utf-8"))
                                rs = doc.get("rallies", []) if isinstance(doc, dict) else []
                                comm_rallies.extend(r for r in rs if isinstance(r, dict))
                                stats["zip_pbp_json_files"] += 1
                            except Exception:
                                continue
            except Exception:
                continue

    comm_rallies.extend(r2_sync.iter_json_gz_pbp_rallies(submissions_dir))

    archived: list[dict] = []
    if archive_path is not None and archive_path.exists():
        with gzip.open(archive_path, "rt", encoding="utf-8") as gf:
            archived = json.load(gf).get("rallies", [])

    archived_full_seeds = {
        r.get("seed") for r in (*archived, *comm_rallies)
        if r.get("seed") is not None and r.get("src", "archive") != "vbr"
    }
    vbr_rallies = _collect_vbr_pbp_rallies(
        local_root, include_local, submissions_dir, sid_latest, name_to_sid,
        set(), archived_full_seeds, stats,
    )

    rallies_out: list[dict] = []
    if comm_rallies:
        rallies_out = _merge_rallies_by_session(comm_rallies, rallies_out)
    if vbr_rallies:
        rallies_out = _merge_rallies_by_session(vbr_rallies, rallies_out)

    if archive_path is not None:
        arch_sess = {_session_key(r) for r in archived}
        stats["archived_sessions_loaded"] = len(arch_sess)
        merged = [_relink_rally(r, sid_latest, name_to_sid) for r in _merge_rallies_by_session(archived, rallies_out)]
        merged_sess = {_session_key(r) for r in merged}
        stats["merged_rallies"] = len(merged)
        if not archive_path.exists() or len(merged) != len(archived) or merged_sess != arch_sess:
            archive_path.parent.mkdir(parents=True, exist_ok=True)
            with gzip.open(archive_path, "wt", encoding="utf-8") as gf:
                json.dump({"rallies": merged}, gf, ensure_ascii=False, separators=(",", ":"))
        return {"rallies": merged, "stats": dict(stats)}

    return {"rallies": rallies_out, "stats": dict(stats)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Export compact contact-only PBP telemetry (.json.gz) from local `.vbr` replays.")
    parser.add_argument("--local-root", type=pathlib.Path, default=_ing.DEFAULT_LOCAL_ROOT, help="Local Godot userdata root")
    parser.add_argument("--export-pbp", type=pathlib.Path, required=True, help="Output .json.gz path")
    args = parser.parse_args()
    blobs = _ing.discover_profile_blobs(args.local_root, None, include_local=True)
    sid_lat, _, nm_sid = _ing.build_identity_maps(blobs)
    res = extract_pbp_rallies(args.local_root, True, sid_lat, nm_sid)
    args.export_pbp.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(args.export_pbp, "wt", encoding="utf-8") as gf:
        json.dump({"rallies": res["rallies"]}, gf, ensure_ascii=False, separators=(",", ":"))
    print(f"Exported {len(res['rallies'])} rallies to {args.export_pbp}")
