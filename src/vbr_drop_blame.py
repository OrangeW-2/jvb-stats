"""Snap-based spiker whiff and open-drop bail-out attribution for VBR replays.

Pure Python + NumPy only. Resolves replay slot indices to player keys via `'c'`
snap contact voting, classifies terminal 2nd-touch set errors (`'s'` direct
whiff + `'j'` jump-peak timing/approach whiff), and identifies non-hustle
bail-out teammates on 4.0 m+ in-bounds 1st-touch open drops.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
import math
from typing import Any

import vbr_snaps as vs

DROP_BAIL_RETREAT_M = 0.50
DROP_STAND_MAX_MID_D = 1.40
DROP_STAND_MAX_FLOOR_D = 1.80
OPEN_DROP_GRAV = -11.13
OPEN_DROP_FLOOR_Y = 0.30
OPEN_DROP_MIN_APEX = 4.0
OPEN_DROP_MIN_TFL = 1.10
JUMP_WHIFF_MAX_XZ = 2.50
JUMP_WHIFF_MAX_DT = 0.60
_SERR_TO_ID = {"whiff": 1, "bad": 2, "fault": 3}


def _find_snaps_in_window(
    snaps: list[list[Any]], ts_list: list[float], t_lo: float, t_hi: float, kinds: tuple[str, ...]
) -> list[list[Any]]:
    lo = bisect_left(ts_list, t_lo)
    hi = bisect_right(ts_list, t_hi)
    return [snaps[j] for j in range(lo, hi) if snaps[j][1] in kinds]


def infer_slot_to_key(rallies: list[dict[str, Any]], snaps: list[list[Any]], ts_list: list[float]) -> dict[int, str]:
    """Infer `slot -> player_key` across a match by matching contact `(t, p, key)` to `'c'` snaps."""
    votes: dict[int, dict[str, int]] = {}
    for r in rallies:
        for c in r.get("contacts") or ():
            kp = c.get("key")
            ct = c.get("t")
            p3 = c.get("p")
            if not kp or kp.startswith("CPU::") or ct is None:
                continue
            if not (isinstance(p3, (list, tuple)) and len(p3) == 3):
                continue
            c_sn = vs._find_snap_near(snaps, ts_list, float(ct), "c", vs._C_SNAP_MAX_DT)
            if c_sn is None or len(c_sn) < 10 or not c_sn[9]:
                continue
            rx, rz = float(p3[0]), float(p3[2])
            best_sl = -1
            best_d2 = 1e18
            for pl in c_sn[9]:
                px, pz = float(pl[1]), float(pl[3])
                if abs(rz) > 0.5 and (pz >= 0.0) != (rz >= 0.0):
                    continue
                d2 = (px - rx) ** 2 + (pz - rz) ** 2
                if d2 < best_d2:
                    best_d2 = d2
                    best_sl = int(pl[0])
            if best_sl >= 0 and best_d2 <= 9.0:
                d_v = votes.setdefault(best_sl, {})
                d_v[kp] = d_v.get(kp, 0) + 1
    return {sl: max(d_v, key=lambda k: d_v[k]) for sl, d_v in votes.items()}


def _ball_hit_window(last: dict, own_sgn: float, hw: float) -> list[tuple[float, float, float]]:
    """Reconstruct hitting-window `(t, bx, bz)` samples for a set using `g = -11.13`."""
    p3, d3, t_raw = last.get("p"), last.get("d"), last.get("t")
    if t_raw is None or not (
        isinstance(p3, (list, tuple)) and len(p3) == 3 and isinstance(d3, (list, tuple)) and len(d3) == 3
    ):
        return []
    t0 = float(t_raw)
    px, py, pz = float(p3[0]), float(p3[1]), float(p3[2])
    vx, vy, vz = float(d3[0]), float(d3[1]), float(d3[2])
    if not all(math.isfinite(v) for v in (t0, px, py, pz, vx, vy, vz)):
        return []
    out: list[tuple[float, float, float]] = []
    for k in range(6, 75):
        dt = k * (1.0 / 30.0)
        by = py + vy * dt + 0.5 * OPEN_DROP_GRAV * dt * dt
        if by <= OPEN_DROP_FLOOR_Y and dt > 0.35:
            break
        bx = px + vx * dt
        bz = pz + vz * dt
        z_own = bz * own_sgn
        if 3.5 <= by <= 6.3 and 0.15 <= z_own <= 2.2 and abs(bx) <= hw - 0.15:
            out.append((t0 + dt, bx, bz))
    return out


def classify_setter_err_detail(
    r: dict,
    last: dict,
    snaps: list[list[Any]],
    ts_list: list[float],
    slot_to_key: dict[int, str] | None = None,
) -> tuple[str | None, str | None]:
    """Classify terminal 2T set error -> `(tag, spiker_key)` using `'s'` and `'j'` snaps."""
    t_raw = last.get("t")
    if t_raw is None or not snaps:
        return None, None
    t_set = float(t_raw)
    s_sn = vs._find_s_snap_after(snaps, ts_list, t_set)
    j_snaps = _find_snaps_in_window(snaps, ts_list, t_set - 0.05, t_set + 2.45, ("j",))
    if s_sn is None and not j_snaps:
        return None, None
    c_sn = vs._find_snap_near(snaps, ts_list, t_set, "c", vs._C_SNAP_MAX_DT)
    ref_p = last.get("p")
    if not (isinstance(ref_p, (list, tuple)) and len(ref_p) == 3):
        ref_sn = s_sn if (s_sn is not None and s_sn[2] is not None) else (c_sn if c_sn is not None else None)
        ref_p = ref_sn[2:5] if (ref_sn is not None and ref_sn[2] is not None) else None
    if ref_p is None:
        return None, None
    rx, rz = float(ref_p[0]), float(ref_p[2])
    setter_slot = -1
    own_sgn = 1.0 if rz >= 0.0 else -1.0
    if c_sn is not None and len(c_sn) >= 10:
        best_d2 = 1e18
        for pl in c_sn[9]:
            px, pz = float(pl[1]), float(pl[3])
            if abs(rz) > 0.5 and (pz >= 0.0) != (rz >= 0.0):
                continue
            d2 = (px - rx) ** 2 + (pz - rz) ** 2
            if d2 < best_d2:
                best_d2 = d2
                setter_slot = int(pl[0])
                own_sgn = 1.0 if pz >= 0.0 else -1.0

    hw = float(r.get("half_w") or (7.3 if len(r.get("team_pos") or ()) == 5 else 7.0))
    # 1. Direct 's' snap airborne spiker whiff (works on snap_ver >= 2).
    if s_sn is not None and len(s_sn) >= 10 and s_sn[2] is not None and s_sn[3] is not None and s_sn[4] is not None:
        bx, by, bz = float(s_sn[2]), float(s_sn[3]), float(s_sn[4])
        z_own = bz * own_sgn
        if (
            vs.WHIFF_MIN_BY <= by <= vs.WHIFF_MAX_BY
            and vs.WHIFF_MIN_Z_OWN <= z_own <= vs.WHIFF_MAX_Z_OWN
            and abs(bx) <= hw - vs.WHIFF_SIDELINE_MARGIN
        ):
            best_sl = -1
            best_hd = 1e18
            for pl in s_sn[9]:
                sl = int(pl[0])
                if sl == setter_slot or not (int(pl[4]) & vs.SNAP_FLAG_AIR):
                    continue
                px, py, pz = float(pl[1]), float(pl[2]), float(pl[3])
                if pz * own_sgn < -0.2:
                    continue
                hd = math.hypot(bx - px, bz - pz)
                dy = by - py
                if (hd <= vs.WHIFF_MAX_HD and vs.WHIFF_MIN_DY <= dy <= vs.WHIFF_MAX_DY) or (
                    hd <= vs.WHIFF_LATE_MAX_HD and py >= vs.WHIFF_LATE_MIN_PY and vs.WHIFF_MIN_DY <= dy <= vs.WHIFF_LATE_MAX_DY
                ):
                    if hd < best_hd:
                        best_hd = hd
                        best_sl = sl
            if best_sl >= 0:
                culp = slot_to_key.get(best_sl) if slot_to_key else None
                if culp and culp == last.get("key"):
                    culp = None
                return "whiff", culp

    # 2. Timing / approach jump whiff via 'j' snap (works on snap_ver >= 4).
    if j_snaps:
        hit_win = _ball_hit_window(last, own_sgn, hw)
        if hit_win:
            best_sl = -1
            best_xz = JUMP_WHIFF_MAX_XZ + 1e-6
            for j_sn in j_snaps:
                tj = float(j_sn[0])
                for pl in j_sn[9]:
                    sl = int(pl[0])
                    if sl == setter_slot:
                        continue
                    px, py, pz = float(pl[1]), float(pl[2]), float(pl[3])
                    if py < vs.JUMP_MIN_PEAK_Y or pz * own_sgn < -0.2:
                        continue
                    min_xz = 1e18
                    dt_hit = 1e18
                    for h_t, h_x, h_z in hit_win:
                        xz = math.hypot(h_x - px, h_z - pz)
                        if xz < min_xz:
                            min_xz = xz
                            dt_hit = abs(tj - h_t)
                    if min_xz <= best_xz and dt_hit <= JUMP_WHIFF_MAX_DT:
                        best_xz = min_xz
                        best_sl = sl
            if best_sl >= 0:
                culp = slot_to_key.get(best_sl) if slot_to_key else None
                if culp and culp == last.get("key"):
                    culp = None
                return "whiff", culp

    return "bad", None


def classify_open_drop_bailout(
    r: dict,
    last: dict,
    snaps: list[list[Any]],
    ts_list: list[float],
    slot_to_key: dict[int, str],
) -> list[str]:
    """Return bail-out teammate key(s) on a 4.0m+ in-bounds 1T open drop (zero hustle penalty)."""
    t_raw = last.get("t")
    p3, d3 = last.get("p"), last.get("d")
    if t_raw is None or not snaps or not slot_to_key or str(r.get("reason") or "") != "":
        return []
    if not (isinstance(p3, (list, tuple)) and len(p3) == 3 and isinstance(d3, (list, tuple)) and len(d3) == 3):
        return []
    px, py, pz = float(p3[0]), float(p3[1]), float(p3[2])
    vx, vy, vz = float(d3[0]), float(d3[1]), float(d3[2])
    if vy <= 0.0 or not all(math.isfinite(v) for v in (px, py, pz, vx, vy, vz)):
        return []
    apex = py + (vy * vy) / (-2.0 * OPEN_DROP_GRAV)
    disc = vy * vy - 2.0 * OPEN_DROP_GRAV * (py - OPEN_DROP_FLOOR_Y)
    if apex < OPEN_DROP_MIN_APEX or disc < 0.0:
        return []
    tfl = (-vy - math.sqrt(disc)) / OPEN_DROP_GRAV
    if tfl < OPEN_DROP_MIN_TFL:
        return []
    lx, lz = px + vx * tfl, pz + vz * tfl
    own_sgn = 1.0 if pz >= 0.0 else -1.0
    hw = float(r.get("half_w") or (7.3 if len(r.get("team_pos") or ()) == 5 else 7.0))
    hl = float(r.get("half_l") or (13.2 if len(r.get("team_pos") or ()) == 5 else 12.8))
    if not (abs(lx) <= hw and 0.0 <= lz * own_sgn <= hl):
        return []

    t_c = float(t_raw)
    c_sn = vs._find_snap_near(snaps, ts_list, t_c, "c", vs._C_SNAP_MAX_DT)
    f_cands = _find_snaps_in_window(snaps, ts_list, t_c + 0.5, t_c + tfl + 0.6, ("f",))
    f_sn = min(f_cands, key=lambda sn: abs(float(sn[0]) - (t_c + tfl))) if f_cands else None
    if f_sn is None or len(f_sn) < 10:
        return []
    t_f = float(f_sn[0])
    if f_sn[2] is not None and f_sn[4] is not None:
        flx, flz = float(f_sn[2]), float(f_sn[4])
        if math.hypot(flx - lx, flz - lz) <= 1.5:
            lx, lz = flx, flz

    mid_snaps = _find_snaps_in_window(snaps, ts_list, t_c + 0.15, t_f - vs.DROP_BAIL_MIN_REM_S + 0.02, ("o", "s"))
    if not mid_snaps:
        return []

    passer_slot = -1
    if c_sn is not None and len(c_sn) >= 10:
        best_d2 = 1e18
        for pl in c_sn[9]:
            plx, plz = float(pl[1]), float(pl[3])
            if abs(pz) > 0.5 and (plz >= 0.0) != (pz >= 0.0):
                continue
            d2 = (plx - px) ** 2 + (plz - pz) ** 2
            if d2 < best_d2:
                best_d2 = d2
                passer_slot = int(pl[0])

    mid_d: dict[int, float] = {}
    for m_sn in mid_snaps:
        for pl in m_sn[9]:
            sl = int(pl[0])
            if sl == passer_slot or (int(pl[4]) & (vs.SNAP_FLAG_DIVE_LOCK | vs.SNAP_FLAG_BURNOUT)):
                continue
            plx, plz = float(pl[1]), float(pl[3])
            if plz * own_sgn < -0.2:
                continue
            d = math.hypot(plx - lx, plz - lz)
            if sl not in mid_d or d < mid_d[sl]:
                mid_d[sl] = d

    floor_d: dict[int, float] = {
        int(pl[0]): math.hypot(float(pl[1]) - lx, float(pl[3]) - lz)
        for pl in f_sn[9]
        if int(pl[0]) != passer_slot
    }

    passer_key = last.get("key")
    culprits: list[tuple[float, str]] = []
    for sl, dm in mid_d.items():
        df = floor_d.get(sl)
        if df is None:
            continue
        if (dm <= vs.DROP_BAIL_MAX_D and df >= dm + DROP_BAIL_RETREAT_M) or (
            dm <= DROP_STAND_MAX_MID_D and df <= DROP_STAND_MAX_FLOOR_D
        ):
            kp = slot_to_key.get(sl)
            if kp and not kp.startswith("CPU::") and kp != passer_key:
                culprits.append((dm, kp))
    culprits.sort(key=lambda x: (x[0], x[1]))
    seen_k: set[str] = set()
    out_keys: list[str] = []
    for _, kp in culprits:
        if kp not in seen_k:
            seen_k.add(kp)
            out_keys.append(kp)
            if len(out_keys) >= 2:
                break
    return out_keys


def compute_vbr_derived_for_rallies(
    rallies: list[dict[str, Any]],
    snaps: list[list[Any]],
    has_spatial: int,
) -> tuple[dict[str, list[Any]], dict[str, Any]]:
    """Extract compact per-contact-time serve-snap, setter-whiff, and open-drop bail-out maps."""
    import pbp_arrays as pa
    import serve_snaps

    srv_map: dict[str, list[Any]] = {}
    serr_map: dict[str, Any] = {}
    if not snaps or not rallies:
        return srv_map, serr_map
    ts_list = [float(sn[0]) for sn in snaps]
    slot_to_key = infer_slot_to_key(rallies, snaps, ts_list) if has_spatial >= 2 else {}
    def_kinds = ("receive", "dig", "bump", "shank", "carom")
    for r in rallies:
        cs = r.get("contacts") or ()
        if not cs:
            continue
        c0 = cs[0]
        if c0.get("kind") == "serve" and c0.get("t") is not None:
            tup = serve_snaps.extract_serve_snap_tuple(cs, snaps, ts_list)
            if tup is not None:
                mv = None if not math.isfinite(tup[2]) else round(float(tup[2]), 3)
                srv_map[f"{float(c0['t']):.3f}"] = [int(tup[0]), int(tup[1]), mv]
        if has_spatial >= 2:
            last = cs[-1]
            if last.get("t") is None or int(last["side"]) == int(r.get("winner_side", 0)):
                continue
            k_last = last.get("kind")
            t_key = f"{float(last['t']):.3f}"
            if (
                len(cs) >= 2
                and k_last == "set"
                and last.get("touch_no") == 2
                and str(r.get("reason") or "") not in pa.SET_FAULT_REASONS
            ):
                tag, culp = classify_setter_err_detail(r, last, snaps, ts_list, slot_to_key)
                if tag is not None:
                    serr_map[t_key] = [tag, culp] if (tag == "whiff" and culp) else tag
            elif k_last in def_kinds and last.get("touch_no") == 1 and str(r.get("reason") or "") == "":
                od_culps = classify_open_drop_bailout(r, last, snaps, ts_list, slot_to_key)
                if od_culps:
                    serr_map[f"od:{t_key}"] = od_culps
    return srv_map, serr_map


def attach_vbr_derived_arrays(p: Any, derived_by_seed: dict[int, tuple[int, dict, dict]]) -> None:
    """Populate `r_srv_snap_*`, `r_serr_tag`, `r_whiff_pid`, `r_drop_pid1/2` on `PackedRallies`."""
    import numpy as np
    import pbp_arrays as pa

    n_r = p.n_r
    ok = np.zeros(n_r, dtype=bool)
    d1 = np.zeros(n_r, dtype=bool)
    d2 = np.zeros(n_r, dtype=bool)
    mv = np.full(n_r, np.nan, dtype=np.float64)
    st = np.zeros(n_r, dtype=np.int8)
    wpid = np.full(n_r, -1, dtype=np.int32)
    dp1 = np.full(n_r, -1, dtype=np.int32)
    dp2 = np.full(n_r, -1, dtype=np.int32)
    if n_r and derived_by_seed:
        r_seed = p.r_seed
        r_starts = p.r_starts
        r_ends = p.r_ends
        r_lens = p.r_lens
        r_win = p.r_win
        r_rid = p.r_reason_id
        c_kind = p.c_kind
        c_touch = p.c_touch
        c_side = p.c_side
        c_t = p.c_t
        k2p = p.key_to_pid
        srv_id = p.kind_to_id.get("serve", -1)
        set_id = p.kind_to_id.get("set", -1)
        def_ids = {p.kind_to_id[k] for k in ("receive", "dig", "bump", "shank", "carom") if k in p.kind_to_id}
        fault_rids = {i for i, rn in enumerate(p.r_reason_names) if rn in pa.SET_FAULT_REASONS}
        for ri in np.flatnonzero(r_seed > 0).tolist():
            dent = derived_by_seed.get(int(r_seed[ri]))
            if dent is None:
                continue
            sver, srv_map, serr_map = dent
            rl = int(r_lens[ri])
            if rl <= 0:
                continue
            c0 = int(r_starts[ri])
            if srv_map and int(c_kind[c0]) == srv_id and math.isfinite(float(c_t[c0])):
                val = srv_map.get(f"{float(c_t[c0]):.3f}")
                if val is not None:
                    ok[ri] = True
                    d1[ri] = bool(val[0])
                    d2[ri] = bool(val[1])
                    mv[ri] = float("nan") if val[2] is None else float(val[2])
            if sver >= 2:
                cl = int(r_ends[ri]) - 1
                ck_l = int(c_kind[cl])
                if int(c_side[cl]) == int(r_win[ri]):
                    continue
                if rl >= 2 and ck_l == set_id and int(c_touch[cl]) == 2:
                    if int(r_rid[ri]) in fault_rids:
                        st[ri] = 3
                    elif serr_map and math.isfinite(float(c_t[cl])):
                        raw_v = serr_map.get(f"{float(c_t[cl]):.3f}")
                        if isinstance(raw_v, list) and raw_v:
                            tg, ck_key = raw_v[0], (raw_v[1] if len(raw_v) > 1 else None)
                            if tg in _SERR_TO_ID:
                                st[ri] = _SERR_TO_ID[tg]
                            if tg == "whiff" and ck_key and ck_key in k2p:
                                wpid[ri] = int(k2p[ck_key])
                        elif raw_v in _SERR_TO_ID:
                            st[ri] = _SERR_TO_ID[raw_v]
                elif ck_l in def_ids and int(c_touch[cl]) == 1 and serr_map and math.isfinite(float(c_t[cl])):
                    od_v = serr_map.get(f"od:{float(c_t[cl]):.3f}")
                    if isinstance(od_v, list) and od_v:
                        pids = [int(k2p[k]) for k in od_v if k in k2p]
                        if pids:
                            dp1[ri] = pids[0]
                            if len(pids) > 1:
                                dp2[ri] = pids[1]
    p.r_srv_snap_ok = ok
    p.r_srv_dive = d1
    p.r_srv_2dive = d2
    p.r_srv_move = mv
    p.r_serr_tag = st
    p.r_whiff_pid = wpid
    p.r_drop_pid1 = dp1
    p.r_drop_pid2 = dp2
