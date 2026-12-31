"""Pure-NumPy Tier A v2 two-stage biomechanical competing-risks oracle for Libero Match Recaps.

Uses strictly base-game `.vbr` snapshot features (`p`, `d`, `stam`, `flags`, `spin`) with zero
`floor_p` leakage and zero `scipy`/`sklearn` dependencies.
"""

from __future__ import annotations

from bisect import bisect_left
import hashlib
import math
from typing import Any

import numpy as np

import fast_ml

# Calibrated biomechanical constants from 60 fps .vbtsess & 30 fps .vbr audits.
V_SPRINT_MAX = 7.25
V_SPRINT_RUN = 6.85
V_SPRINT_LOW_STAM = 5.40
T_REACT_ATTACK = 0.14
T_REACT_SERVE = 0.12
T_REACT_TIP = 0.18
HITSTOP_HARD = 0.11
HITSTOP_SOFT = 0.04
R_STAND_HITBOX = 1.45
R_DIVE_HITBOX = 2.15
R_LOCKED_HITBOX = 0.55
BC_AIR_LAND_PENALTY_S = 0.25
NET_BLK_Z_MAX = 2.8
SETTER_NET_Z_MAX = 2.5
SHADOW_HALF_ANGLE_DEG = 12.0
SHADOW_MIN_BLK_DIST_M = 0.3
SHADOW_BEHIND_MARGIN_M = 0.8
LOW_STAM_THRESH = 16
CHAIN_ROLL_STAM_MIN = 32
SETTER_MIN_SESS_SETS = 4
SETTER_MIN_TEAM_SET_SHARE = 0.40
AIR_PROXY_MIN_Y = 0.05

# Dead-on-floor (dive_burnout) detection for counterfactual untouched-drop attribution.
BURNOUT_SNAP_VER = 3
BURNOUT_LEGACY_STAM_MAX = 22
BURNOUT_ADJ_MIN_DT = 0.15
BURNOUT_ADJ_MAX_DT = 3.20
BURNOUT_STAT_DIST_M = 0.35
BURNOUT_SLIDE_DT = 0.60
BURNOUT_SLIDE_DIST_M = 0.60
BURNOUT_CF_STAM = 63

STAGE1_LAM_ID = 8.0
STAGE2_LAM_TM = 15.0
MIN_GROUP_TRAIN = 25
TRAJ_DT = 1.0 / 60.0
TRAJ_MAX_STEPS = 220
_SNAP_MATCH_MAX_DT = 0.08


def _fold_of_session(sname: str) -> int:
    return int(hashlib.md5(sname.encode()).hexdigest(), 16) % 5


def _find_snap_idx(
    snaps: list[list[Any]],
    snap_ts: list[float],
    t_target: float,
    kind: str = "c",
) -> int:
    pos = bisect_left(snap_ts, t_target)
    best = -1
    best_dt = _SNAP_MATCH_MAX_DT
    n = len(snaps)
    for idx in (pos - 1, pos, pos + 1):
        if 0 <= idx < n and snaps[idx][1] == kind:
            dt = abs(snap_ts[idx] - t_target)
            if dt < best_dt:
                best_dt = dt
                best = idx
    return best


def _is_dead_on_floor(
    snaps: list[list[Any]],
    snap_ts: list[float],
    sn_idx: int,
    s_idx: int,
    sxf: float,
    szf: float,
    fl: int,
    stam: int,
    is_air: bool,
    has_burnout_bit: bool,
    flag_air: int,
    flag_dlock: int,
    flag_burnout: int,
) -> bool:
    """Return True when a defender is immobile dead-on-floor (`dive_burnout`)."""
    if fl & flag_burnout:
        return True
    if has_burnout_bit:
        return False
    if is_air or not (fl & flag_dlock) or stam < 1 or stam > BURNOUT_LEGACY_STAM_MAX:
        return False
    t_cur = snap_ts[sn_idx]
    lo = max(0, sn_idx - 4)
    hi = min(len(snaps), sn_idx + 5)
    for sj in range(lo, hi):
        if sj == sn_idx:
            continue
        dt = abs(snap_ts[sj] - t_cur)
        if dt < BURNOUT_ADJ_MIN_DT or dt > BURNOUT_ADJ_MAX_DT:
            continue
        for pl in snaps[sj][9]:
            if pl[0] != s_idx:
                continue
            fl2 = int(pl[4])
            if (fl2 & flag_dlock) and not (fl2 & flag_air) and float(pl[2]) <= AIR_PROXY_MIN_Y:
                dist = math.hypot(float(pl[1]) - sxf, float(pl[3]) - szf)
                if dist <= BURNOUT_STAT_DIST_M or (dt < BURNOUT_SLIDE_DT and dist <= BURNOUT_SLIDE_DIST_M):
                    return True
            break
    return False


def find_designated_setters(rallies: list[dict[str, Any]]) -> set[tuple[str, str]]:
    """Return `(session, player_key)` pairs meeting the Setter threshold (`>=4` 2nd-touch sets & `>=40%` team share)."""
    p_sets: dict[tuple[str, str], int] = {}
    tm_sets: dict[tuple[str, str], int] = {}
    for r in rallies:
        sess = r["session"]
        tp_h = [k for k in (r.get("team_pos") or ()) if k and not k.startswith("CPU::")]
        tn_h = [k for k in (r.get("team_neg") or ()) if k and not k.startswith("CPU::")]
        tp_set = set(tp_h)
        tn_set = set(tn_h)
        for c in r.get("contacts") or ():
            if c.get("touch_no") != 2 or c.get("kind") != "set":
                continue
            k = c.get("key")
            if not k or k.startswith("CPU::"):
                continue
            p_sets[(sess, k)] = p_sets.get((sess, k), 0) + 1
            team = tp_h if k in tp_set else (tn_h if k in tn_set else [k])
            for tm in team:
                tm_sets[(sess, tm)] = tm_sets.get((sess, tm), 0) + 1
    return {
        (s, k)
        for (s, k), n in p_sets.items()
        if n >= SETTER_MIN_SESS_SETS and (n / max(1, tm_sets.get((s, k), 0))) >= SETTER_MIN_TEAM_SET_SHARE
    }


def _lbfgs_minimize(
    fn_fg: Any,
    x0: np.ndarray,
    *,
    mem: int = 10,
    maxiter: int = 150,
    gtol: float = 1e-6,
    ftol: float = 1e-9,
) -> np.ndarray:
    """Pure-NumPy L-BFGS with Armijo backtracking line search."""
    x = np.array(x0, dtype=np.float64, copy=True)
    f, g = fn_fg(x)
    s_hist: list[np.ndarray] = []
    y_hist: list[np.ndarray] = []
    rho_hist: list[float] = []
    c1 = 1e-4

    for _ in range(maxiter):
        gnorm = float(np.linalg.norm(g, ord=np.inf))
        if gnorm <= gtol or not math.isfinite(gnorm):
            break
        q = g.copy()
        k_len = len(s_hist)
        alphas = [0.0] * k_len
        for idx in range(k_len - 1, -1, -1):
            a_i = rho_hist[idx] * float(np.dot(s_hist[idx], q))
            alphas[idx] = a_i
            q = q - a_i * y_hist[idx]
        if k_len > 0:
            yy = float(np.dot(y_hist[-1], y_hist[-1]))
            gamma = float(np.dot(s_hist[-1], y_hist[-1])) / yy if yy > 1e-18 else 1.0
        else:
            gamma = 1.0 / max(1.0, float(np.linalg.norm(g)))
        r = gamma * q
        for idx in range(k_len):
            beta = rho_hist[idx] * float(np.dot(y_hist[idx], r))
            r = r + s_hist[idx] * (alphas[idx] - beta)
        d = -r
        dg = float(np.dot(d, g))
        if dg >= 0.0 or not math.isfinite(dg):
            d = -g
            dg = float(np.dot(d, g))
            s_hist.clear()
            y_hist.clear()
            rho_hist.clear()

        step = 1.0
        accepted = False
        x_new = x
        f_new = f
        g_new = g
        for _ in range(25):
            cand = x + step * d
            fc, gc = fn_fg(cand)
            if math.isfinite(fc) and np.all(np.isfinite(gc)) and fc <= f + c1 * step * dg:
                x_new, f_new, g_new = cand, fc, gc
                accepted = True
                break
            step *= 0.5
        if not accepted:
            break
        s_vec = x_new - x
        y_vec = g_new - g
        sy = float(np.dot(s_vec, y_vec))
        rel_df = abs(f - f_new) / max(1.0, abs(f), abs(f_new))
        x, f, g = x_new, f_new, g_new
        if sy > 1e-12:
            if len(s_hist) >= mem:
                s_hist.pop(0)
                y_hist.pop(0)
                rho_hist.pop(0)
            s_hist.append(s_vec)
            y_hist.append(y_vec)
            rho_hist.append(1.0 / sy)
        if rel_df <= ftol and float(np.linalg.norm(g, ord=np.inf)) <= 1e-4:
            break
    return x


def _vec_reach_radius(
    t_avail: np.ndarray,
    y_ball: np.ndarray,
    is_dlock: np.ndarray,
    is_bc_air: np.ndarray,
    t_react: np.ndarray,
    v_run_stand: np.ndarray,
    v_run_dive: np.ndarray,
    dive_scale: np.ndarray,
    chain_ok: np.ndarray,
) -> np.ndarray:
    """Vectorized horizontal biomechanical reach radius matching `max_reach_radius`."""
    tau = np.maximum(0.0, t_avail - t_react)
    if np.any(is_bc_air):
        tau = np.where(is_bc_air, np.maximum(0.0, tau - BC_AIR_LAND_PENALTY_S), tau)
    tau_run = np.maximum(0.0, tau - 0.10 * (1.0 - np.exp(-tau * 10.0)))
    r_stand = np.where((y_ball >= 0.50) & (y_ball <= 2.25), R_STAND_HITBOX + v_run_stand * tau_run, 0.0)
    in_dive = (y_ball >= 0.25) & (y_ball <= 1.40)
    if np.any(in_dive):
        disp = np.where(
            tau <= 0.0, 0.0,
            np.where(
                tau <= 0.50,
                dive_scale * (15.0 / 3.25) * (1.0 - np.exp(-3.25 * tau)),
                v_run_dive * (tau - 0.35) + dive_scale * (15.0 / 3.25) * (1.0 - math.exp(-3.25 * 0.35)),
            ),
        )
        r_dive = R_DIVE_HITBOX + disp
        if np.any(chain_ok):
            r_dive = np.where(chain_ok & (tau > 0.70), r_dive + 0.35 * np.minimum(tau - 0.70, 0.5), r_dive)
        r_dive = np.where(in_dive, r_dive, 0.0)
    else:
        r_dive = 0.0
    r_free = np.maximum(np.maximum(r_stand, r_dive), R_LOCKED_HITBOX)
    if np.any(is_dlock):
        return np.where(is_dlock, np.where(y_ball <= 1.1, R_LOCKED_HITBOX, 0.35), r_free)
    return r_free


def extract_all_threats_batch(
    sess_to_rallies: dict[str, list[tuple[int, dict[str, Any]]]],
    tp_map: dict[tuple[int, int], tuple[float, float]],
    desig_setters: set[tuple[str, str]],
) -> dict[str, Any] | None:
    """Vectorized batch Tier A v2 biomechanical feature extraction across all snapped threats."""
    from vbr_spatial import (
        BALL_FLOOR_Y, CURVE_DECAY_TIME, CURVE_REF_SPEED, DEFAULT_COURT_HL, DEFAULT_COURT_HW,
        FLOAT_BRAKE_FROM, FLOAT_BRAKE_RATE, FLOAT_DROP_BLEND, FLOAT_DROP_G, FLOAT_DROP_H,
        FLOAT_HANG_G, GRAVITY, SERVE_DIVE_MAX, SERVE_POWER_FAST, SERVE_POWER_SLOW,
        SERVE_TIME_FAST, SERVE_TIME_SLOW, SNAP_FLAG_AIR, SNAP_FLAG_BURNOUT, SNAP_FLAG_DIVE_LOCK,
        TIP_DROP_BLEND, TIP_DROP_GRAVITY,
    )

    cos_sh_thresh = math.cos(math.radians(SHADOW_HALF_ANGLE_DEG))
    isfinite = math.isfinite
    hypot = math.hypot
    desig_by_s: dict[str, set[str]] = {}
    for s, k in desig_setters:
        desig_by_s.setdefault(s, set()).add(k)
    empty_s: set[str] = set()
    kind_code_map = {"serve": 0, "attack": 1, "tip": 2, "dump": 3}

    th_ri: list[int] = []; th_j: list[int] = []; th_fold: list[int] = []; th_grp: list[int] = []
    th_touched: list[int] = []; th_t_idx: list[int] = []; th_t_key: list[str | None] = []
    th_p_base: list[float] = []; th_v_tch: list[float] = []
    th_px: list[float] = []; th_py: list[float] = []; th_pz: list[float] = []
    th_vx: list[float] = []; th_vy: list[float] = []; th_vz: list[float] = []
    th_kind: list[int] = []; th_flt: list[bool] = []; th_pow: list[float] = []
    th_fchg: list[float] = []; th_curve: list[float] = []
    th_hs: list[float] = []; th_treact: list[float] = []; th_spin_flag: list[float] = []
    th_def_side: list[int] = []; th_zsgn: list[float] = []; th_hw: list[float] = []; th_hl: list[float] = []
    th_nblk: list[float] = []; th_def_counts: list[int] = []
    sess_th_idx: dict[str, list[int]] = {}

    def_gid: list[int] = []; def_keys: list[str] = []; def_sx: list[float] = []; def_sz: list[float] = []
    def_stam: list[int] = []; def_dlock: list[bool] = []; def_dead: list[bool] = []; def_bc_air: list[bool] = []
    def_is_set: list[bool] = []; def_set_net: list[bool] = []; def_in_sh: list[float] = []

    for sname, sr_list in sess_to_rallies.items():
        fold = _fold_of_session(sname)
        s_set = desig_by_s.get(sname, empty_s)
        s_list: list[int] | None = None
        for ri, r in sr_list:
            cs = r["contacts"]; w = r["winner_side"]; L = len(cs)
            snaps = r["_snaps"]; smap = r["_slot_map"]
            snap_ts = [float(sn[0]) for sn in snaps]
            has_burnout_bit = int(r.get("_snap_ver") or 0) >= BURNOUT_SNAP_VER
            z_pos_sgn = float(r.get("_z_pos_sgn") or 1.0)
            is_5v5 = r.get("mode") == "5v5"
            hw = float(r.get("half_w") or DEFAULT_COURT_HW.get(5 if is_5v5 else 4, 7.0))
            hl = float(r.get("half_l") or DEFAULT_COURT_HL.get(5 if is_5v5 else 4, 12.8))
            for j, c in enumerate(cs):
                kcode = kind_code_map.get(c["kind"])
                if kcode is None:
                    continue
                t_key: str | None = None
                if j == L - 1:
                    if c["side"] != w:
                        continue
                    touched = 0
                else:
                    nx = cs[j + 1]
                    if nx["side"] != c["side"] and nx["kind"] != "block":
                        touched = 1; t_key = nx.get("key")
                    else:
                        continue
                tp_val = tp_map.get((ri, j))
                if tp_val is None:
                    continue
                ct, cp, cd = c.get("t"), c.get("p"), c.get("d")
                if ct is None or not isinstance(cp, (list, tuple)) or not isinstance(cd, (list, tuple)) or len(cp) != 3 or len(cd) != 3:
                    continue
                sn_idx = _find_snap_idx(snaps, snap_ts, float(ct), "c")
                if sn_idx < 0:
                    continue
                sn = snaps[sn_idx]
                px, py, pz = float(cp[0]), float(cp[1]), float(cp[2])
                vx, vy, vz = float(cd[0]), float(cd[1]), float(cd[2])
                if not (isfinite(px) and isfinite(py) and isfinite(pz) and isfinite(vx) and isfinite(vy) and isfinite(vz)):
                    continue
                def_side = -int(c["side"])
                players_sn = sn[9]
                net_blks: list[tuple[float, float]] = []
                for pl in players_sn:
                    s_idx, sx, sy, sz, fl, _stam = pl[:6]
                    si = smap.get(s_idx)
                    if si and si[1] == def_side and (fl & SNAP_FLAG_AIR) and float(sy) > AIR_PROXY_MIN_Y and abs(float(sz)) < NET_BLK_Z_MAX:
                        net_blks.append((float(sx), float(sz)))
                th_idx = len(th_ri)
                d_start = len(def_gid)
                t_idx = -1
                is_att = kcode == 1
                for pl in players_sn:
                    s_idx, sx, sy, sz, fl, stam = pl[:6]
                    si = smap.get(s_idx)
                    if not si or si[1] != def_side:
                        continue
                    sxf, syf, szf = float(sx), float(sy), float(sz)
                    is_air = bool(fl & SNAP_FLAG_AIR) and syf > AIR_PROXY_MIN_Y
                    if is_air and abs(szf) < NET_BLK_Z_MAX:
                        continue
                    in_sh = 0.0
                    if net_blks and is_att:
                        vdx, vdz = sxf - px, szf - pz
                        nd_v = hypot(vdx, vdz)
                        for bx, bz in net_blks:
                            vbx, vbz = bx - px, bz - pz
                            nb_v = hypot(vbx, vbz)
                            if nb_v > SHADOW_MIN_BLK_DIST_M and nd_v > nb_v + SHADOW_BEHIND_MARGIN_M:
                                if (vbx * vdx + vbz * vdz) / (nb_v * nd_v) >= cos_sh_thresh:
                                    in_sh = 1.0
                                    break
                    dk = si[0]
                    if touched and t_key and dk == t_key and t_idx < 0:
                        t_idx = len(def_gid) - d_start
                    is_set_d = dk in s_set
                    stam_i = int(stam)
                    fl_i = int(fl)
                    is_dead = _is_dead_on_floor(
                        snaps, snap_ts, sn_idx, int(s_idx), sxf, szf, fl_i, stam_i,
                        is_air, has_burnout_bit, SNAP_FLAG_AIR, SNAP_FLAG_DIVE_LOCK, SNAP_FLAG_BURNOUT,
                    )
                    def_gid.append(th_idx); def_keys.append(dk); def_sx.append(sxf); def_sz.append(szf)
                    def_stam.append(stam_i); def_dlock.append(bool(fl_i & SNAP_FLAG_DIVE_LOCK)); def_dead.append(is_dead)
                    def_bc_air.append(is_air and abs(szf) >= NET_BLK_Z_MAX)
                    def_is_set.append(is_set_d); def_set_net.append(is_set_d and abs(szf) < SETTER_NET_Z_MAX)
                    def_in_sh.append(in_sh)
                nd_cur = len(def_gid) - d_start
                if nd_cur == 0:
                    continue
                is_flt = bool(c.get("is_float"))
                power = float(c.get("power") or 0.0)
                tier = int(c.get("tier") or 0); hv = bool(c.get("hv"))
                spin = float(sn[8] or 0.0)
                t_hs = HITSTOP_HARD if (kcode <= 1 and (tier >= 2 or hv)) else (HITSTOP_SOFT if kcode <= 1 else 0.0)
                t_react = T_REACT_SERVE if kcode == 0 else (T_REACT_TIP if kcode == 2 else T_REACT_ATTACK)
                th_ri.append(ri); th_j.append(j); th_fold.append(fold)
                th_grp.append(0 if kcode == 0 else (1 if kcode == 1 else 2))
                th_touched.append(touched); th_t_idx.append(t_idx); th_t_key.append(t_key)
                th_p_base.append(float(tp_val[0])); th_v_tch.append(float(tp_val[1]))
                th_px.append(px); th_py.append(py); th_pz.append(pz)
                th_vx.append(vx); th_vy.append(vy); th_vz.append(vz)
                th_kind.append(kcode); th_flt.append(is_flt); th_pow.append(power)
                th_fchg.append(0.0 if c.get("tier") is None else 1.0)
                th_curve.append(spin if (kcode <= 1 and isfinite(spin) and abs(spin) > 1e-4) else 0.0)
                th_hs.append(t_hs); th_treact.append(t_react)
                th_spin_flag.append(1.0 if abs(spin) >= 1.0 else 0.0)
                th_def_side.append(def_side); th_zsgn.append(z_pos_sgn)
                th_hw.append(hw); th_hl.append(hl); th_nblk.append(min(len(net_blks), 2) * 0.5)
                th_def_counts.append(nd_cur)
                if s_list is None:
                    s_list = sess_th_idx.setdefault(sname, [])
                s_list.append(th_idx)

    n_th = len(th_ri)
    n_def = len(def_gid)
    if n_th == 0:
        return None

    px = np.asarray(th_px, dtype=np.float64); py = np.asarray(th_py, dtype=np.float64); pz = np.asarray(th_pz, dtype=np.float64)
    vx = np.asarray(th_vx, dtype=np.float64); vy = np.asarray(th_vy, dtype=np.float64); vz = np.asarray(th_vz, dtype=np.float64)
    kcode = np.asarray(th_kind, dtype=np.int8); is_flt = np.asarray(th_flt, dtype=bool)
    power = np.asarray(th_pow, dtype=np.float64); t_hs = np.asarray(th_hs, dtype=np.float64)
    t_react = np.asarray(th_treact, dtype=np.float64); spin_flag = np.asarray(th_spin_flag, dtype=np.float64)
    def_side = np.asarray(th_def_side, dtype=np.float64); z_pos_sgn = np.asarray(th_zsgn, dtype=np.float64)
    hw = np.asarray(th_hw, dtype=np.float64); hl = np.asarray(th_hl, dtype=np.float64)
    n_blk_norm = np.asarray(th_nblk, dtype=np.float64); p_base = np.asarray(th_p_base, dtype=np.float64)
    p_c = np.clip(p_base, 0.02, 0.98); z_base = np.log(p_c / (1.0 - p_c))
    spd = np.sqrt(vx * vx + vy * vy + vz * vz); vh = np.hypot(vx, vz); flat = vy / np.maximum(vh, 1e-4)

    is_srv = kcode == 0; is_tip_dump = kcode >= 2
    is_srv_float = is_srv & is_flt
    fchg = np.asarray(th_fchg, dtype=np.float64)
    curve_arr = np.asarray(th_curve, dtype=np.float64)
    k_srv = np.clip((power - SERVE_POWER_SLOW) / (SERVE_POWER_FAST - SERVE_POWER_SLOW), 0.0, 1.0)
    t_srv = SERVE_TIME_SLOW + (SERVE_TIME_FAST - SERVE_TIME_SLOW) * k_srv
    dg_srv = np.clip((vy * t_srv + py) / (0.5 * (-GRAVITY) * t_srv * t_srv), 1.0, SERVE_DIVE_MAX)
    g_srv = np.where(power > 0.0, GRAVITY * dg_srv, GRAVITY)
    g_base = np.where(is_srv & (~is_flt), g_srv, GRAVITY)

    gid = np.asarray(def_gid, dtype=np.int32)
    sx = np.asarray(def_sx, dtype=np.float64); sz = np.asarray(def_sz, dtype=np.float64)
    stam = np.asarray(def_stam, dtype=np.int32); is_dlock = np.asarray(def_dlock, dtype=bool)
    is_dead_arr = np.asarray(def_dead, dtype=bool); has_any_dead = bool(np.any(is_dead_arr))
    is_bc_air = np.asarray(def_bc_air, dtype=bool)
    weak = stam < LOW_STAM_THRESH
    v_run_stand = np.where(weak, V_SPRINT_LOW_STAM, V_SPRINT_MAX)
    v_run_dive = np.where(weak, V_SPRINT_LOW_STAM, V_SPRINT_RUN)
    dive_scale = np.where(weak, 0.83, 1.0)
    chain_ok = stam >= CHAIN_ROLL_STAM_MIN
    d_hs = t_hs[gid]; d_treact = t_react[gid]
    nd_arr = np.asarray(th_def_counts, dtype=np.int32)
    def_ends = np.cumsum(nd_arr, dtype=np.int32); def_starts = def_ends - nd_arr

    dt = TRAJ_DT
    x = px.copy(); y = py.copy(); z = pz.copy()
    cvx = vx.copy(); cvy = vy.copy(); cvz = vz.copy()
    crv = curve_arr.copy()
    decay_c = math.exp(-dt / CURVE_DECAY_TIME)
    brake_keep = max(1.0 - FLOAT_BRAKE_RATE * dt, 0.0)
    fl_lo = FLOAT_DROP_H - FLOAT_DROP_BLEND
    fl_span = 2.0 * FLOAT_DROP_BLEND
    side_sgn = z_pos_sgn * def_side
    lxa = np.empty(n_th, dtype=np.float64); lza = np.empty(n_th, dtype=np.float64)
    t_la = np.full(n_th, TRAJ_MAX_STEPS * dt, dtype=np.float64)
    best_m = np.full(n_def, np.inf, dtype=np.float64)
    best_dr = np.empty(n_def, dtype=np.float64); best_tr = np.empty(n_def, dtype=np.float64); best_yr = np.empty(n_def, dtype=np.float64)
    if has_any_dead:
        best_m_cf = np.full(n_def, np.inf, dtype=np.float64)
        best_dr_cf = np.empty(n_def, dtype=np.float64); best_tr_cf = np.empty(n_def, dtype=np.float64); best_yr_cf = np.empty(n_def, dtype=np.float64)
        cf_false = np.zeros(n_def, dtype=bool); cf_true = np.ones(n_def, dtype=bool)
        cf_vstand = np.full(n_def, V_SPRINT_MAX, dtype=np.float64)
        cf_vdive = np.full(n_def, V_SPRINT_RUN, dtype=np.float64)
        cf_dscale = np.ones(n_def, dtype=np.float64)

    act_th = np.arange(n_th, dtype=np.int32)
    act_def = np.arange(n_def, dtype=np.int32)
    d_to_act = gid.copy()
    alive = np.ones(n_th, dtype=bool)

    for step in range(1, TRAJ_MAX_STEPS + 1):
        if act_th.size == 0:
            break
        t = step * dt
        ak = is_tip_dump[act_th]
        af = is_srv_float[act_th]
        ay = g_base[act_th].copy()
        if np.any(ak):
            neg_vy = ak & (cvy < 0.0)
            if np.any(neg_vy):
                u = np.clip(-cvy[neg_vy] / TIP_DROP_BLEND, 0.0, 1.0)
                ay[neg_vy] = GRAVITY * (1.0 + (TIP_DROP_GRAVITY - 1.0) * (u * u * (3.0 - 2.0 * u)))
            ay[ak & (~neg_vy)] = GRAVITY
        if np.any(af):
            ch_af = fchg[act_th]
            neg_f = af & (ch_af < 1.0) & (cvy < 0.0)
            ay[af] = GRAVITY
            if np.any(neg_f):
                u = np.clip((y[neg_f] - fl_lo) / fl_span, 0.0, 1.0)
                hi = u * u * (3.0 - 2.0 * u)
                g_low = FLOAT_DROP_G + (FLOAT_HANG_G - FLOAT_DROP_G) * hi
                ay[neg_f] = GRAVITY * (1.0 + (g_low - 1.0) * (1.0 - ch_af[neg_f]))
            s_af = np.hypot(cvx[af], cvz[af])
            fast_f = s_af > FLOAT_BRAKE_FROM
            if np.any(fast_f):
                af_idx = np.flatnonzero(af)[fast_f]
                k_f = (FLOAT_BRAKE_FROM + (s_af[fast_f] - FLOAT_BRAKE_FROM) * brake_keep) / s_af[fast_f]
                cvx[af_idx] *= k_f; cvz[af_idx] *= k_f
        cvy += ay * dt
        ac = np.abs(crv) > 1e-4
        if np.any(ac):
            sp_c = np.hypot(cvx[ac], cvz[ac])
            mov_c = sp_c > 1.0
            if np.any(mov_c):
                c_idx = np.flatnonzero(ac)[mov_c]
                fac = crv[c_idx] * (1.0 / CURVE_REF_SPEED) * dt
                ovx = cvx[c_idx]; ovz = cvz[c_idx]
                cvx[c_idx] = ovx + ovz * fac; cvz[c_idx] = ovz - ovx * fac
            crv[ac] *= decay_c
        x += cvx * dt; y += cvy * dt; z += cvz * dt

        in_win = alive & ((z * side_sgn[act_th]) > 0.0) & (y >= 0.25) & (y <= 2.25)
        if np.any(in_win):
            d_win = in_win[d_to_act]
            if np.any(d_win):
                d_sel = act_def[d_win]; t_loc = d_to_act[d_win]
                bx_d = x[t_loc]; by_d = y[t_loc]; bz_d = z[t_loc]
                dxy = np.hypot(sx[d_sel] - bx_d, sz[d_sel] - bz_d)
                rad = _vec_reach_radius(
                    t + d_hs[d_sel], by_d, is_dlock[d_sel], is_bc_air[d_sel],
                    d_treact[d_sel], v_run_stand[d_sel], v_run_dive[d_sel], dive_scale[d_sel], chain_ok[d_sel],
                )
                mb = dxy - rad
                imp = mb < best_m[d_sel]
                if np.any(imp):
                    di = d_sel[imp]
                    best_m[di] = mb[imp]; best_dr[di] = dxy[imp]; best_tr[di] = t; best_yr[di] = by_d[imp]
                if has_any_dead:
                    dm = is_dead_arr[d_sel]
                    if np.any(dm):
                        dd = d_sel[dm]
                        rad_c = _vec_reach_radius(
                            t + d_hs[dd], by_d[dm], cf_false[dd], is_bc_air[dd],
                            d_treact[dd], cf_vstand[dd], cf_vdive[dd], cf_dscale[dd], cf_true[dd],
                        )
                        mb_c = dxy[dm] - rad_c
                        imp_c = mb_c < best_m_cf[dd]
                        if np.any(imp_c):
                            dic = dd[imp_c]
                            best_m_cf[dic] = mb_c[imp_c]; best_dr_cf[dic] = dxy[dm][imp_c]
                            best_tr_cf[dic] = t; best_yr_cf[dic] = by_d[dm][imp_c]

        hit_fl = alive & (y <= BALL_FLOOR_Y)
        if np.any(hit_fl):
            fl_th = act_th[hit_fl]
            lxa[fl_th] = x[hit_fl]; lza[fl_th] = z[hit_fl]; t_la[fl_th] = t
            alive[hit_fl] = False
            n_alive = int(alive.sum())
            if n_alive == 0:
                act_th = np.empty(0, dtype=np.int32)
                break
            if n_alive * 4 <= act_th.size * 3 or (step & 15) == 0:
                new_pos = np.full(act_th.size, -1, dtype=np.int32)
                new_pos[alive] = np.arange(n_alive, dtype=np.int32)
                act_th = act_th[alive]
                x = x[alive]; y = y[alive]; z = z[alive]
                cvx = cvx[alive]; cvy = cvy[alive]; cvz = cvz[alive]
                crv = crv[alive]
                d_new = new_pos[d_to_act]
                d_keep = d_new >= 0
                act_def = act_def[d_keep]; d_to_act = d_new[d_keep]
                alive = np.ones(n_alive, dtype=bool)

    if act_th.size > 0 and np.any(alive):
        u_th = act_th[alive]
        lxa[u_th] = x[alive]; lza[u_th] = z[alive]

    d_la = np.hypot(sx - lxa[gid], sz - lza[gid])
    r_la = _vec_reach_radius(
        t_la[gid] + d_hs, np.full(n_def, 0.30, dtype=np.float64), is_dlock, is_bc_air,
        d_treact, v_run_stand, v_run_dive, dive_scale, chain_ok,
    )
    m_la = d_la - r_la
    land_wins = m_la <= best_m
    m_a = np.where(land_wins, m_la, best_m); dr_a = np.where(land_wins, d_la, best_dr)
    tr_a = np.where(land_wins, t_la[gid], best_tr); yr_a = np.where(land_wins, 0.30, best_yr)
    rq_a = np.maximum(0.0, dr_a - R_STAND_HITBOX) / np.maximum(tr_a + d_hs - d_treact, 0.06)
    lx_hw = np.minimum(np.abs(lxa) / hw, 1.5); lz_hl = np.minimum(np.abs(lza) / hl, 1.5)
    t_avail = np.minimum(t_la + t_hs, 2.5); is_flt_f = is_flt.astype(np.float64)

    X_all = np.empty((n_def, 22), dtype=np.float64)
    X_all[:, 0] = m_a; X_all[:, 1] = np.maximum(0.0, m_a); X_all[:, 2] = np.minimum(0.0, m_a)
    X_all[:, 3] = np.minimum(dr_a, 14.0); X_all[:, 4] = np.minimum(d_la, 14.0); X_all[:, 5] = np.minimum(rq_a, 25.0)
    X_all[:, 6] = np.minimum(tr_a + d_hs, 2.5); X_all[:, 7] = yr_a
    X_all[:, 8] = is_dlock.astype(np.float64); X_all[:, 9] = stam * (1.0 / 63.0); X_all[:, 10] = weak.astype(np.float64)
    X_all[:, 11] = np.asarray(def_is_set, dtype=np.float64); X_all[:, 12] = np.asarray(def_set_net, dtype=np.float64)
    X_all[:, 13] = is_bc_air.astype(np.float64); X_all[:, 14] = np.asarray(def_in_sh, dtype=np.float64)
    X_all[:, 15] = lx_hw[gid]; X_all[:, 16] = lz_hl[gid]; X_all[:, 17] = (spd * (1.0 / 30.0))[gid]
    X_all[:, 18] = spin_flag[gid]; X_all[:, 19] = n_blk_norm[gid]; X_all[:, 20] = is_flt_f[gid]; X_all[:, 21] = z_base[gid]

    max_nd = int(nd_arr.max())
    m_mat = np.full((n_th, max_nd), np.inf, dtype=np.float64)
    dr_mat = np.full((n_th, max_nd), np.inf, dtype=np.float64)
    d_off = np.arange(n_def, dtype=np.int32) - def_starts[gid]
    m_mat[gid, d_off] = m_a; dr_mat[gid, d_off] = X_all[:, 3]
    m_mat.sort(axis=1); dr_mat.sort(axis=1)
    m1 = m_mat[:, 0]; m2 = np.where(nd_arr > 1, m_mat[:, 1], m1 + 4.0) if max_nd > 1 else (m1 + 4.0)
    dr1 = dr_mat[:, 0]; dr2 = np.where(nd_arr > 1, dr_mat[:, 1], dr1 + 4.0) if max_nd > 1 else (dr1 + 4.0)

    th_s2_static = np.column_stack([
        m1, np.maximum(0.0, m1), np.minimum(0.0, m1), m2, dr1, dr2,
        t_avail, spd * (1.0 / 30.0), flat, py, lx_hw, lz_hl, spin_flag, n_blk_norm, is_flt_f, z_base,
    ])
    th_has_dead = None
    X_cf = None
    th_s2_cf = None
    if has_any_dead:
        th_has_dead = np.bincount(gid, weights=is_dead_arr.astype(np.int32), minlength=n_th) > 0
        di_dead = np.flatnonzero(is_dead_arr)
        r_la_c = _vec_reach_radius(
            t_la[gid[di_dead]] + d_hs[di_dead], np.full(di_dead.size, 0.30, dtype=np.float64),
            cf_false[di_dead], is_bc_air[di_dead], d_treact[di_dead],
            cf_vstand[di_dead], cf_vdive[di_dead], cf_dscale[di_dead], cf_true[di_dead],
        )
        m_la_c = d_la[di_dead] - r_la_c
        lw_c = m_la_c <= best_m_cf[di_dead]
        ma_c = np.where(lw_c, m_la_c, best_m_cf[di_dead])
        dra_c = np.where(lw_c, d_la[di_dead], best_dr_cf[di_dead])
        tra_c = np.where(lw_c, t_la[gid[di_dead]], best_tr_cf[di_dead])
        yra_c = np.where(lw_c, 0.30, best_yr_cf[di_dead])
        rqa_c = np.maximum(0.0, dra_c - R_STAND_HITBOX) / np.maximum(tra_c + d_hs[di_dead] - d_treact[di_dead], 0.06)
        X_cf = X_all.copy()
        X_cf[di_dead, 0] = ma_c; X_cf[di_dead, 1] = np.maximum(0.0, ma_c); X_cf[di_dead, 2] = np.minimum(0.0, ma_c)
        X_cf[di_dead, 3] = np.minimum(dra_c, 14.0); X_cf[di_dead, 5] = np.minimum(rqa_c, 25.0)
        X_cf[di_dead, 6] = np.minimum(tra_c + d_hs[di_dead], 2.5); X_cf[di_dead, 7] = yra_c
        X_cf[di_dead, 8] = 0.0; X_cf[di_dead, 9] = BURNOUT_CF_STAM / 63.0; X_cf[di_dead, 10] = 0.0
        m_mat_c = np.full((n_th, max_nd), np.inf, dtype=np.float64)
        dr_mat_c = np.full((n_th, max_nd), np.inf, dtype=np.float64)
        m_mat_c[gid, d_off] = X_cf[:, 0]; dr_mat_c[gid, d_off] = X_cf[:, 3]
        m_mat_c.sort(axis=1); dr_mat_c.sort(axis=1)
        m1_c = m_mat_c[:, 0]; m2_c = np.where(nd_arr > 1, m_mat_c[:, 1], m1_c + 4.0) if max_nd > 1 else (m1_c + 4.0)
        dr1_c = dr_mat_c[:, 0]; dr2_c = np.where(nd_arr > 1, dr_mat_c[:, 1], dr1_c + 4.0) if max_nd > 1 else (dr1_c + 4.0)
        th_s2_cf = th_s2_static.copy()
        th_s2_cf[:, 0] = m1_c; th_s2_cf[:, 1] = np.maximum(0.0, m1_c); th_s2_cf[:, 2] = np.minimum(0.0, m1_c)
        th_s2_cf[:, 3] = m2_c; th_s2_cf[:, 4] = dr1_c; th_s2_cf[:, 5] = dr2_c

    t_idx_arr = np.asarray(th_t_idx, dtype=np.int32)
    tf_global = np.where(t_idx_arr >= 0, def_starts + t_idx_arr, -1).astype(np.int32)
    return {
        "n_th": n_th, "X_all": X_all, "X_cf": X_cf, "th_has_dead": th_has_dead, "th_s2_cf": th_s2_cf,
        "gid": gid, "def_starts": def_starts, "def_ends": def_ends,
        "nd_arr": nd_arr, "th_s2_static": th_s2_static, "tf_global": tf_global,
        "ri": np.asarray(th_ri, dtype=np.int32), "j": np.asarray(th_j, dtype=np.int32),
        "fold": np.asarray(th_fold, dtype=np.int8), "grp": np.asarray(th_grp, dtype=np.int8),
        "touched": np.asarray(th_touched, dtype=np.float64), "t_key": th_t_key,
        "p_base": p_base, "v_tch": np.asarray(th_v_tch, dtype=np.float64),
        "def_keys": def_keys, "sess_th_idx": sess_th_idx,
    }


def _stage2_features_packed(
    Xs: np.ndarray,
    gid: np.ndarray,
    m0_d: np.ndarray,
    dl_d: np.ndarray,
    st_d: np.ndarray,
    s2_stat: np.ndarray,
    nd_arr: np.ndarray,
    w1: np.ndarray,
    b1: float,
) -> tuple[np.ndarray, np.ndarray]:
    n_th = nd_arr.size
    eta = np.clip(Xs @ w1 + b1, -15.0, 6.0)
    lam = np.exp(eta)
    S = np.bincount(gid, weights=lam, minlength=n_th)
    logS = np.log(np.maximum(S, 1e-6))
    p_nor = np.clip(1.0 - np.exp(-np.minimum(S, 35.0)), 1e-4, 1.0 - 1e-4)
    logit_nor = np.log(p_nor / (1.0 - p_nor))
    ws = np.where(S[gid] > 1e-12, lam / np.maximum(S[gid], 1e-12), 1.0 / nd_arr[gid])
    F = np.empty((n_th, 21), dtype=np.float64)
    F[:, 0] = logit_nor; F[:, 1] = logS; F[:, 2:6] = s2_stat[:, 0:4]
    F[:, 6] = np.bincount(gid, weights=ws * m0_d, minlength=n_th)
    F[:, 7:9] = s2_stat[:, 4:6]
    F[:, 9] = np.bincount(gid, weights=ws * dl_d, minlength=n_th)
    F[:, 10] = np.bincount(gid, weights=ws * st_d, minlength=n_th)
    F[:, 11:21] = s2_stat[:, 6:16]
    return F, ws


def fit_predict_tier_a_v2_packed(
    pt: dict[str, Any], *, cf_dead_drops: bool = True,
) -> tuple[np.ndarray, np.ndarray]:
    """Vectorized 5-fold OOF Tier A v2 fit over packed threat batch; returns `(p_oof[n_th], w_oof[n_def])`.

    When `cf_dead_drops=True`, untouched drops involving an immobile dead-on-floor defender
    are attributed using counterfactual healthy reach/stamina so burnout does not excuse drops,
    while saves remain calibrated on actual court state.
    """
    X_all = pt["X_all"]; gid_all = pt["gid"]; def_starts = pt["def_starts"]; nd_arr = pt["nd_arr"]
    s2_stat_all = pt["th_s2_static"]; tf_global = pt["tf_global"]; y_all = pt["touched"]
    grp_all = pt["grp"]; fold_all = pt["fold"]
    X_cf_all = pt.get("X_cf"); s2_cf_all = pt.get("th_s2_cf"); th_has_dead = pt.get("th_has_dead")
    use_cf = cf_dead_drops and (th_has_dead is not None) and (X_cf_all is not None) and (s2_cf_all is not None)
    p_out = pt["p_base"].copy()
    w_def_out = 1.0 / nd_arr[gid_all]
    nf = X_all.shape[1]

    def _slice_subset(th_idx: np.ndarray, X_src: np.ndarray = X_all, s2_src: np.ndarray = s2_stat_all):
        nds = nd_arr[th_idx]; n_sub = th_idx.size; n_d = int(nds.sum())
        d_gid = np.repeat(np.arange(n_sub, dtype=np.int32), nds)
        d_starts_loc = np.cumsum(nds, dtype=np.int32) - nds
        d_offs = np.arange(n_d, dtype=np.int32) - np.repeat(d_starts_loc, nds)
        d_orig = np.repeat(def_starts[th_idx], nds) + d_offs
        t_orig = tf_global[th_idx]
        tf_loc = np.where(t_orig >= 0, d_starts_loc + (t_orig - def_starts[th_idx]), -1).astype(np.int32)
        return X_src[d_orig], d_gid, y_all[th_idx], tf_loc, s2_src[th_idx], nds, d_orig

    for g_id in (0, 1, 2):
        g_idx = np.flatnonzero(grp_all == g_id)
        if g_idx.size == 0:
            continue
        gf = fold_all[g_idx]
        for fold in range(5):
            va_m = gf == fold; tr_m = ~va_m
            if not va_m.any() or int(tr_m.sum()) < MIN_GROUP_TRAIN:
                continue
            tr_i = g_idx[tr_m]; va_i = g_idx[va_m]
            y_tr_v = y_all[tr_i]
            if y_tr_v.min() == y_tr_v.max():
                continue
            X_tr, gid_tr, y_tr, tf_tr, s2_tr, nd_tr, _ = _slice_subset(tr_i)
            X_va, gid_va, _, _, s2_va, nd_va, d_orig_va = _slice_subset(va_i)
            mu = X_tr.mean(axis=0); sd = np.maximum(X_tr.std(axis=0), 1e-4)
            Xs_tr = (X_tr - mu) / sd; Xs_va = (X_va - mu) / sd
            ntr = y_tr.size; inv_ntr = 1.0 / ntr
            Xs_nT = (Xs_tr * inv_ntr).T.copy()
            lam_n = STAGE1_LAM_ID * inv_ntr
            has_tid = tf_tr >= 0; tid_r = np.flatnonzero(has_tid); tid_f = tf_tr[has_tid]
            has_any_tid = tid_r.size > 0
            y1 = y_tr == 1.0; y0 = ~y1

            def fg(params: np.ndarray) -> tuple[float, np.ndarray]:
                w, b = params[:nf], params[nf]
                eta = np.clip(Xs_tr @ w + b, -15.0, 6.0)
                lam = np.exp(eta)
                S = np.bincount(gid_tr, weights=lam, minlength=ntr)
                S1 = S[y1]
                emS1 = np.exp(-np.minimum(S1, 35.0))
                P1 = np.clip(1.0 - emS1, 1e-9, 1.0 - 1e-9)
                loss_tm = float(S[y0].sum() - np.log(P1).sum())
                dL_dS = np.ones(ntr, dtype=np.float64)
                dL_dS[y1] = -emS1 / P1
                if has_any_tid:
                    Sr = np.maximum(S[tid_r], 1e-12)
                    loss_id = float(-np.sum(eta[tid_f] - np.log(Sr)))
                    dL_dS[tid_r] += 1.0 / Sr
                    g_eta = dL_dS[gid_tr] * lam
                    g_eta[tid_f] -= 1.0
                else:
                    loss_id = 0.0
                    g_eta = dL_dS[gid_tr] * lam
                loss = (loss_tm + loss_id) * inv_ntr + 0.5 * lam_n * float(np.dot(w, w))
                grad = np.empty(nf + 1, dtype=np.float64)
                grad[:nf] = Xs_nT @ g_eta + lam_n * w
                grad[nf] = float(g_eta.sum()) * inv_ntr
                return loss, grad

            x0 = np.zeros(nf + 1, dtype=np.float64); x0[0] = -1.0
            sol = _lbfgs_minimize(fg, x0)
            w1, b1 = sol[:nf], float(sol[nf])
            F_tr, _ = _stage2_features_packed(Xs_tr, gid_tr, X_tr[:, 0], X_tr[:, 8], X_tr[:, 9], s2_tr, nd_tr, w1, b1)
            F_va, w_va = _stage2_features_packed(Xs_va, gid_va, X_va[:, 0], X_va[:, 8], X_va[:, 9], s2_va, nd_va, w1, b1)
            fmu = F_tr.mean(axis=0); fsd = np.maximum(F_tr.std(axis=0), 1e-4)
            Fs_tr = (F_tr - fmu) / fsd; Fs_va = (F_va - fmu) / fsd
            w2, b2 = fast_ml.logistic_l2_dense(Fs_tr, y_tr, lam=STAGE2_LAM_TM, tol=1e-6)
            z_va = Fs_va @ w2 + b2
            p_out[va_i] = np.clip(1.0 / (1.0 + np.exp(-np.clip(z_va, -35.0, 35.0))), 0.015, 0.985)
            w_def_out[d_orig_va] = w_va
            if use_cf:
                cf_m = th_has_dead[va_i] & (y_all[va_i] == 0.0)
                if np.any(cf_m):
                    va_cf = va_i[cf_m]
                    X_vc, gid_vc, _, _, s2_vc, nd_vc, d_orig_vc = _slice_subset(va_cf, X_cf_all, s2_cf_all)
                    Xs_vc = (X_vc - mu) / sd
                    F_vc, w_vc = _stage2_features_packed(
                        Xs_vc, gid_vc, X_vc[:, 0], X_vc[:, 8], X_vc[:, 9], s2_vc, nd_vc, w1, b1,
                    )
                    z_vc = ((F_vc - fmu) / fsd) @ w2 + b2
                    p_vc = np.clip(1.0 / (1.0 + np.exp(-np.clip(z_vc, -35.0, 35.0))), 0.015, 0.985)
                    p_out[va_cf] = np.maximum(p_out[va_cf], p_vc)
                    w_def_out[d_orig_vc] = w_vc
    return p_out, w_def_out
