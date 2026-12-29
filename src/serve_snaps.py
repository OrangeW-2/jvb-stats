"""Compact serve-receive snapshot feature extractor (dive count, receiver sprint, deep dive split).

Reads `r["_snaps"]` when already attached (e.g. from `coord_sidecar.json.gz` or unit tests)
and otherwise extracts only the 3-tuple `(c1_dive, c1_2dive, rcv_move)` directly from
`vbr_replays.snaps_json` in the Silver SQLite corpus — avoiding full `_snaps` RAM overhead
or side effects on Spiker, Setter, Libero, Blocker, or Match Recap pipelines.
"""

from __future__ import annotations

import bisect
import json
import pathlib
import sqlite3
from typing import Any

import vbr_spatial

DIVE_STAM_DROP_MIN = 22
SNAP_MATCH_MAX_DT = 0.08
MIN_SERVE_BZ_ABS = 2.0
MIN_RCV_SLOTS = 2
C1_WINDOW_START_DT = 0.10
C1_WINDOW_POST_DT = 0.30
C1_WINDOW_PRE_C2_DT = 0.05
C1_NO_C2_POST_DT = 0.35
MIN_RCV_Z_SIGN = 0.2


def _snap_at(snaps: list[list[Any]], ts_list: list[float], t_target: float) -> list[Any] | None:
    idx = bisect.bisect_left(ts_list, t_target)
    best: list[Any] | None = None
    best_dt = SNAP_MATCH_MAX_DT
    n = len(snaps)
    for j in (idx - 1, idx, idx + 1):
        if 0 <= j < n:
            dt = abs(ts_list[j] - t_target)
            if dt < best_dt:
                best_dt = dt
                best = snaps[j]
    return best


def extract_serve_snap_tuple(
    cs: list[dict[str, Any]],
    snaps: list[list[Any]],
    ts_list: list[float],
) -> tuple[bool, bool, float] | None:
    """Return `(c1_dive, c1_2dive, rcv_move_m)` for a serve rally, or None if unmatched."""
    if len(cs) < 2 or not snaps:
        return None
    c0, c1 = cs[0], cs[1]
    if c0.get("kind") != "serve":
        return None
    side = int(c0["side"])
    if int(c1["side"]) == side or c1.get("kind") == "block":
        return None
    t0_raw, t1_raw, p1_raw = c0.get("t"), c1.get("t"), c1.get("p")
    if t0_raw is None or t1_raw is None or not isinstance(p1_raw, (list, tuple)) or len(p1_raw) != 3:
        return None

    t0, t1 = float(t0_raw), float(t1_raw)
    s0 = _snap_at(snaps, ts_list, t0)
    s1 = _snap_at(snaps, ts_list, t1)
    if s0 is None or s1 is None or len(s0) < 10 or len(s1) < 10 or s0[4] is None:
        return None
    b0z = float(s0[4])
    if abs(b0z) < MIN_SERVE_BZ_ABS:
        return None

    rcv_sign = -1.0 if b0z > 0.0 else 1.0
    p0_map: dict[int, tuple[float, float, int]] = {}
    rcv_slots: set[int] = set()
    for pl in s0[9]:
        sl = int(pl[0])
        px, pz, st = float(pl[1]), float(pl[3]), int(pl[5])
        p0_map[sl] = (px, pz, st)
        if pz * rcv_sign > MIN_RCV_Z_SIGN:
            rcv_slots.add(sl)
    if len(rcv_slots) < MIN_RCV_SLOTS:
        return None

    p1_map = {int(pl[0]): (float(pl[1]), float(pl[3]), int(pl[5])) for pl in s1[9]}
    c1x, c1z = float(p1_raw[0]), float(p1_raw[2])
    best_slot = -1
    best_d2 = 1e18
    for sl in rcv_slots:
        ent = p1_map.get(sl)
        if ent is None:
            continue
        dx = ent[0] - c1x
        dz = ent[1] - c1z
        d2 = dx * dx + dz * dz
        if d2 < best_d2:
            best_d2 = d2
            best_slot = sl
    if best_slot < 0:
        return None

    rcv_move = float("nan")
    p0_ent = p0_map.get(best_slot)
    if p0_ent is not None:
        dx = p1_map[best_slot][0] - p0_ent[0]
        dz = p1_map[best_slot][1] - p0_ent[1]
        rcv_move = (dx * dx + dz * dz) ** 0.5

    has_timed_c2 = len(cs) >= 3 and int(cs[2]["side"]) == -side and cs[2].get("t") is not None
    t_hi = min(t1 + C1_WINDOW_POST_DT, float(cs[2]["t"]) - C1_WINDOW_PRE_C2_DT) if has_timed_c2 else (t1 + C1_NO_C2_POST_DT)
    i0 = bisect.bisect_left(ts_list, t0 + C1_WINDOW_START_DT)
    i1 = bisect.bisect_right(ts_list, t_hi)
    dlock_bit = vbr_spatial.SNAP_FLAG_DIVE_LOCK
    dive_slots: set[int] = set()
    for sw in snaps[i0:i1]:
        for pl in sw[9]:
            sl = int(pl[0])
            if sl not in rcv_slots:
                continue
            fl, st = int(pl[4]), int(pl[5])
            if (fl & dlock_bit) or (sl in p0_map and (p0_map[sl][2] - st) >= DIVE_STAM_DROP_MIN):
                dive_slots.add(sl)
    for sl in rcv_slots:
        if sl in p1_map and sl in p0_map and (p0_map[sl][2] - p1_map[sl][2]) >= DIVE_STAM_DROP_MIN:
            dive_slots.add(sl)

    return (best_slot in dive_slots, len(dive_slots) >= 2, rcv_move)


def attach_serve_snap_features(
    rallies: list[dict[str, Any]],
    db_path: pathlib.Path | None = None,
) -> dict[str, int]:
    """Attach compact `r['_srv_snap'] = (c1_dive, c1_2dive, rcv_move_m)` on matched serve rallies."""
    stats = {"from_inline": 0, "from_db": 0, "seeds": 0}
    need_seeds: set[int] = set()
    pending_idx: list[int] = []

    for ri, r in enumerate(rallies):
        cs = r.get("contacts") or ()
        if not cs or cs[0].get("kind") != "serve":
            continue
        snaps = r.get("_snaps")
        if snaps:
            ts_list = [float(sn[0]) for sn in snaps]
            tup = extract_serve_snap_tuple(cs, snaps, ts_list)
            if tup is not None:
                r["_srv_snap"] = tup
                stats["from_inline"] += 1
                continue
        seed = r.get("seed")
        if db_path is not None and seed is not None:
            ms = int(seed)
            if ms:
                need_seeds.add(ms)
                pending_idx.append(ri)

    if not need_seeds or db_path is None or not db_path.is_file():
        return stats

    seed_snaps: dict[int, tuple[list[list[Any]], list[float]]] = {}
    rem_pending: list[int] = pending_idx
    rem_seeds: set[int] = need_seeds
    conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    try:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "vbr_derived" in tables:
            derived_srv: dict[int, dict[str, list[Any]]] = {}
            for sd_i, sj in conn.execute("SELECT seed, srv_snaps_json FROM vbr_derived"):
                sdi = int(sd_i)
                if sdi in need_seeds:
                    derived_srv[sdi] = json.loads(sj) if sj else {}
            if derived_srv:
                stats["seeds"] += len(derived_srv)
                rem_pending = []
                rem_seeds = set()
                for ri in pending_idx:
                    r = rallies[ri]
                    sdi = int(r["seed"])
                    smap = derived_srv.get(sdi)
                    if smap is None:
                        rem_pending.append(ri)
                        rem_seeds.add(sdi)
                        continue
                    t0_raw = r["contacts"][0].get("t")
                    if t0_raw is None:
                        continue
                    val = smap.get(f"{float(t0_raw):.3f}")
                    if val is not None:
                        r["_srv_snap"] = (bool(val[0]), bool(val[1]), float("nan") if val[2] is None else float(val[2]))
                        stats["from_db"] += 1
        if rem_seeds:
            cols = {row[1] for row in conn.execute("PRAGMA table_info(vbr_replays)")}
            if "snaps_json" in cols and "has_spatial" in cols:
                for meta_j, snaps_j in conn.execute(
                    "SELECT meta_json, snaps_json FROM vbr_replays WHERE has_spatial >= 1 AND snaps_json IS NOT NULL"
                ):
                    meta = json.loads(meta_j)
                    if int(meta.get("team_size") or 0) not in (4, 5):
                        continue
                    ms = int(meta.get("match_seed") or 0)
                    if ms not in rem_seeds:
                        continue
                    snaps = json.loads(snaps_j)
                    if not snaps:
                        continue
                    prev = seed_snaps.get(ms)
                    if prev is None or len(snaps) > len(prev[0]):
                        seed_snaps[ms] = (snaps, [float(sn[0]) for sn in snaps])
    finally:
        conn.close()

    stats["seeds"] += len(seed_snaps)
    for ri in rem_pending:
        r = rallies[ri]
        ent = seed_snaps.get(int(r["seed"]))
        if ent is None:
            continue
        tup = extract_serve_snap_tuple(r["contacts"], ent[0], ent[1])
        if tup is not None:
            r["_srv_snap"] = tup
            stats["from_db"] += 1
    return stats
