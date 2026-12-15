"""Optional local VBT telemetry (.vbtsess) ingestion for Just Volleyball."""

from __future__ import annotations

import argparse
import datetime as dt
import gzip
import io
import json
import pathlib
import struct
import zipfile
from collections import Counter, defaultdict

try:
    import zstandard as zstd
except ImportError:
    zstd = None

import ingest as _ing
import r2_sync

SIDE_SWITCH_COOLDOWN_TICKS = 60
KEPT_VBT_EVENTS = {"rally_start", "rally_end", "contact", "slot_assign", "slot_release", "side_switch"}
_LOCAL_VBT_MEM_CACHE: dict[tuple[str, str], dict[str, dict]] = {}


def _is_global_side_switch(ev: dict, active_sides: dict[int, int]) -> bool:
    sl = int(ev.get("slot", -1))
    if sl == -1:
        return True
    return (
        sl in active_sides
        and "side" in ev
        and active_sides[sl] != 0
        and int(ev["side"]) == -active_sides[sl]
    )


def _parse_local_vbtsess_file(p: pathlib.Path, pst_size: int, pst_mtime_ns: int, dctx) -> dict:
    with open(p, "rb") as f:
        if f.read(4) != b"VBT1":
            return {"size": pst_size, "mtime_ns": pst_mtime_ns, "skip": "bad_magic"}
        _, _, hlen = struct.unpack("<HHI", f.read(8))
        hdr = json.loads(f.read(hlen).decode("utf-8"))
        meta = hdr.get("meta", {})
        if not meta.get("online"):
            return {"size": pst_size, "mtime_ns": pst_mtime_ns, "skip": "offline"}
        if meta.get("practice"):
            return {"size": pst_size, "mtime_ns": pst_mtime_ns, "skip": "practice"}

        wb = hdr["layout"]["blocks"]["world"]
        w_off = wb["offset"]
        fmap = {fld["n"]: fld["o"] for fld in wb["fields"]}
        sp = int(meta.get("set_points", 15))
        first_world: list[int] | None = None
        kept_evs: list[dict] = []
        keep = KEPT_VBT_EVENTS
        re_cum = 0
        ci = 0

        while True:
            ch = f.read(56)
            if len(ch) < 56:
                break
            magic, _, _, _, _, fraw, fcomp, eraw, ecomp = struct.unpack("<4sIqIIIIII", ch[:40])
            if magic != b"CHNK":
                break
            if ci <= 5 and fcomp > 0:
                fpay = f.read(fcomp)
                if len(fpay) < fcomp:
                    break
                raw = dctx.decompress(fpay, max_output_size=fraw)
                scp, scn, stp, stn, sn = (
                    struct.unpack_from("<i", raw, w_off + fmap[k])[0]
                    for k in ("@score_p", "@score_n", "@sets_p", "@sets_n", "_set_number")
                )
                if first_world is None:
                    first_world = [scp, scn, stp, stn]
                elif first_world == [0, 0, 0, 0]:
                    # Mid-match joins often write chunk 0 before scoreboard state replicates.
                    if (sn > 1 and re_cum < sp * (sn - 1)) or (sn == 1 and (scp + scn) > re_cum + 1) or stp > 0 or stn > 0:
                        first_world = [
                            max(scp, 1 if stp == stn == 0 else 0),
                            scn,
                            stp,
                            max(stn, sn - 1 if stp == stn == 0 and sn > 1 else 0),
                        ]
            else:
                f.seek(fcomp, 1)
            epay = f.read(ecomp)
            if len(epay) < ecomp:
                break
            if ecomp > 0:
                evs = json.loads(dctx.decompress(epay, max_output_size=eraw))
                if ci <= 5:
                    re_cum += sum(1 for ev in evs if ev.get("type") == "rally_end")
                for ev in evs:
                    if ev.get("type") in keep:
                        kept_evs.append(ev)
            ci += 1

    return {
        "v": 2,
        "size": pst_size,
        "mtime_ns": pst_mtime_ns,
        "skip": None,
        "hdr": {"meta": meta, "entities": hdr.get("entities", [])},
        "first_world": first_world,
        "events": kept_evs,
    }


def _load_local_vbtsess_entries(
    local_root: pathlib.Path,
    vbt_cache_path: pathlib.Path | None,
) -> list[dict]:
    vbt_dir = local_root / "vbt"
    if not vbt_dir.exists() or zstd is None:
        return []
    mem_key = (str(vbt_dir.resolve()), str(vbt_cache_path.resolve()) if vbt_cache_path else "")
    cache = _LOCAL_VBT_MEM_CACHE.get(mem_key)
    if cache is None:
        cache = {}
        if vbt_cache_path and vbt_cache_path.exists():
            with gzip.open(vbt_cache_path, "rt", encoding="utf-8") as gf:
                cache = json.load(gf).get("files", {})

    dctx = zstd.ZstdDecompressor()
    dirty = False
    entries: list[dict] = []
    seen_rel: set[str] = set()
    for p in sorted(vbt_dir.rglob("*.vbtsess")):
        rel = p.relative_to(vbt_dir).as_posix()
        seen_rel.add(rel)
        pst = p.stat()
        ent = cache.get(rel)
        if (
            ent is None
            or (not ent.get("skip") and ent.get("v") != 2)
            or ent.get("size") != pst.st_size
            or ent.get("mtime_ns") != pst.st_mtime_ns
        ):
            ent = _parse_local_vbtsess_file(p, pst.st_size, pst.st_mtime_ns, dctx)
            cache[rel] = ent
            dirty = True
        entries.append({"name": p.name, "mtime": pst.st_mtime, "ent": ent})

    if any(k not in seen_rel for k in cache):
        cache = {k: v for k, v in cache.items() if k in seen_rel}
        dirty = True
    _LOCAL_VBT_MEM_CACHE[mem_key] = cache
    if dirty and vbt_cache_path is not None:
        vbt_cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = vbt_cache_path.with_suffix(".tmp")
        with gzip.open(tmp_path, "wt", encoding="utf-8") as gf:
            json.dump({"files": cache}, gf, ensure_ascii=False, separators=(",", ":"))
        tmp_path.replace(vbt_cache_path)
    return entries


def load_vbtsess_matches(
    local_root: pathlib.Path | None,
    include_local: bool,
    sid_latest_name: dict[str, str],
    name_to_sid: dict[str, str],
    vbt_cache_path: pathlib.Path | None = None,
    submissions_dir: pathlib.Path | None = None,
) -> tuple[list[MatchRecord], dict[str, int]]:
    # `.vbtsess` (mod telemetry) ingestion is disabled; site uses vanilla `.vbr` + `profiles.json` only.
    return [], {}



def _read_vbtsess_stream(f) -> tuple[dict, list[dict]] | None:
    dctx = zstd.ZstdDecompressor()
    if f.read(4) != b"VBT1":
        return None
    _, _, hlen = struct.unpack("<HHI", f.read(8))
    hdr = json.loads(f.read(hlen).decode("utf-8"))
    meta = hdr.get("meta", {})
    if not meta.get("online") or meta.get("practice"):
        return None
    evs: list[dict] = []
    while True:
        ch = f.read(56)
        if len(ch) < 56:
            break
        magic, _, _, _, _, _, fcomp, eraw, ecomp = struct.unpack("<4sIqIIIIII", ch[:40])
        if magic != b"CHNK":
            break
        f.seek(fcomp, 1)
        epay = f.read(ecomp)
        if len(epay) < ecomp:
            break
        if ecomp > 0:
            evs.extend(json.loads(dctx.decompress(epay, max_output_size=eraw)))
    return hdr, evs


def _read_vbtsess_all_events(path: pathlib.Path) -> tuple[dict, list[dict]] | None:
    with open(path, "rb") as f:
        return _read_vbtsess_stream(f)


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
        "src": r.get("src", "vbtsess"),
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
    """True `.vbtsess` PBP always outranks `.vbr`-reconstructed PBP for one seed."""
    if not rs:
        return (-1, 0)
    is_vbt = 1 if rs[0].get("src", "vbtsess") == "vbtsess" else 0
    return (is_vbt, len(rs))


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


def _parse_session_rallies(
    name: str,
    session_ts: float,
    hdr: dict,
    evs: list[dict],
    sid_latest: dict[str, str],
    name_to_sid: dict[str, str],
    stats: Counter,
) -> tuple[list[dict], int, int]:
    meta = hdr.get("meta", {})
    seed = meta.get("match_seed")
    ts_z = int(meta.get("team_size", 0))
    mode = f"{ts_z}v{ts_z}" if ts_z else ""
    stem = pathlib.PurePosixPath(name).stem
    sess_name = pathlib.PurePosixPath(name).name
    evs_sorted = sorted(enumerate(evs), key=lambda x: (int(x[1].get("t", 0)), x[0]))

    active_slots: dict[int, dict] = {}
    last_global_switch_t = -10**9
    cur_contacts: list[dict] = []
    out: list[dict] = []
    rally_idx = side_touch_no = last_touch_side = 0
    rally_has_mismatch = False
    contact_ok = contact_mismatch = 0

    for _, ev in evs_sorted:
        et = ev.get("type")
        t = int(ev.get("t", 0))
        if et == "slot_assign":
            sl = int(ev.get("slot", -1))
            ent = ev.get("entity") or {}
            if sl >= 0 and ent:
                rname = str(ent.get("name", "")).strip()
                key, disp = _ing.resolve_player_key(rname, None, bool(ent.get("is_bot", False)), sid_latest, name_to_sid)
                active_slots[sl] = {"key": key, "name": disp, "side": int(ent.get("side", 0))}
        elif et == "slot_release":
            active_slots.pop(int(ev.get("slot", -1)), None)
        elif et == "side_switch":
            active_sides = {s: info["side"] for s, info in active_slots.items()}
            if _is_global_side_switch(ev, active_sides) and t - last_global_switch_t > SIDE_SWITCH_COOLDOWN_TICKS:
                for info in active_slots.values():
                    info["side"] = -info["side"]
                last_global_switch_t = t
        elif et == "rally_start":
            cur_contacts, side_touch_no, last_touch_side, rally_has_mismatch = [], 0, 0, False
        elif et == "contact":
            sl = int(ev.get("slot", -1))
            c_side = int(ev.get("side", 0))
            kind = str(ev.get("kind", "other"))
            if sl >= 0 and sl in active_slots:
                s_info = active_slots[sl]
                if c_side != 0 and s_info["side"] != 0:
                    if c_side == s_info["side"]:
                        contact_ok += 1
                    else:
                        contact_mismatch += 1
                        rally_has_mismatch = True
                p_key, p_name = s_info["key"], s_info["name"]
                p_side = c_side if c_side != 0 else s_info["side"]
            else:
                p_key, p_name, p_side = None, None, c_side

            if kind == "block":
                side_touch_no = last_touch_side = 0
            else:
                side_touch_no = (side_touch_no + 1) if p_side == last_touch_side else 1
                last_touch_side = p_side

            cur_contacts.append(
                {
                    "key": p_key,
                    "name": p_name,
                    "side": p_side,
                    "kind": kind,
                    "touch_no": side_touch_no,
                    "power": round(float(ev.get("power", 0.0)), 4),
                    "is_float": bool(ev.get("float", False)),
                }
            )
        elif et == "rally_end":
            winner = int(ev.get("winner", 0))
            reason = str(ev.get("reason", ""))
            team_pos = [v["key"] for v in active_slots.values() if v["side"] == 1]
            team_neg = [v["key"] for v in active_slots.values() if v["side"] == -1]
            has_pos = any(k != _ing.CPU_KEY for k in team_pos)
            has_neg = any(k != _ing.CPU_KEY for k in team_neg)
            if winner in (1, -1) and not rally_has_mismatch and has_pos and has_neg and cur_contacts:
                rally_idx += 1
                out.append(
                    {
                        "rally_id": f"{stem}#{rally_idx}",
                        "session": sess_name,
                        "seed": seed,
                        "ts": round(session_ts, 1),
                        "mode": mode,
                        "team_pos": team_pos,
                        "team_neg": team_neg,
                        "winner_side": winner,
                        "reason": reason,
                        "contacts": cur_contacts,
                    }
                )
                stats["rallies_kept"] += 1
            else:
                stats["rallies_skipped"] += 1
            cur_contacts, side_touch_no, last_touch_side, rally_has_mismatch = [], 0, 0, False
    return out, contact_ok, contact_mismatch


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
    local data is enabled, local `.vbr` replays whose seed has no true
    `.vbtsess` PBP. Duplicate copies of one `match_seed` keep the longest
    reconstruction.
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
                    stats["vbr_skipped_vbtsess"] += 1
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
            stats["vbr_skipped_vbtsess"] += 1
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
    vbt_cache_path: pathlib.Path | None = None,
) -> dict:
    """Extract contact-only PBP rallies from `.vbr` replays and existing contact archives (no `.vbtsess` parsing)."""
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

    archived_vbt_seeds = {
        r.get("seed") for r in (*archived, *comm_rallies)
        if r.get("seed") is not None and r.get("src", "vbtsess") == "vbtsess"
    }
    vbr_rallies = _collect_vbr_pbp_rallies(
        local_root, include_local, submissions_dir, sid_latest, name_to_sid,
        set(), archived_vbt_seeds, stats,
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
    parser = argparse.ArgumentParser(description="Export compact contact-only PBP telemetry (.json.gz) from local VBT sessions.")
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
