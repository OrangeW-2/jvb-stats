"""Pure-NumPy Tier A v2 two-stage biomechanical competing-risks oracle for Libero Match Recaps.

Uses strictly base-game `.vbr` snapshot features (`p`, `d`, `stam`, `flags`, `spin`) with zero
`floor_p` leakage and zero `scipy`/`sklearn` dependencies.
"""

from __future__ import annotations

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

STAGE1_LAM_ID = 8.0
STAGE2_LAM_TM = 15.0
MIN_GROUP_TRAIN = 25
TRAJ_DT = 0.015
TRAJ_MAX_STEPS = 240
_THREAT_KINDS = frozenset({"serve", "attack", "tip", "dump"})


def _fold_of_session(sname: str) -> int:
    return int(hashlib.md5(sname.encode()).hexdigest(), 16) % 5


def _dive_displacement(tau: float, weak: bool) -> float:
    if tau <= 0.0:
        return 0.0
    scale = 0.83 if weak else 1.0
    if tau <= 0.50:
        return scale * (15.0 / 3.25) * (1.0 - math.exp(-3.25 * tau))
    v_run = V_SPRINT_LOW_STAM if weak else V_SPRINT_RUN
    return v_run * (tau - 0.35) + scale * (15.0 / 3.25) * (1.0 - math.exp(-3.25 * 0.35))


def max_reach_radius(
    t_avail: float,
    y_ball: float,
    stam: int,
    dive_lock: bool,
    is_bc_air: bool,
    t_react: float,
) -> float:
    """Horizontal biomechanical reach radius at time `t_avail` and ball height `y_ball`."""
    if dive_lock:
        return R_LOCKED_HITBOX if y_ball <= 1.1 else 0.35
    tau = max(0.0, t_avail - t_react)
    if is_bc_air:
        tau = max(0.0, tau - BC_AIR_LAND_PENALTY_S)
    weak = stam < LOW_STAM_THRESH
    v_run = V_SPRINT_LOW_STAM if weak else V_SPRINT_MAX
    tau_run = max(0.0, tau - 0.10 * (1.0 - math.exp(-tau / 0.10)))
    r_stand = (R_STAND_HITBOX + v_run * tau_run) if (0.50 <= y_ball <= 2.25) else 0.0
    if 0.25 <= y_ball <= 1.40:
        r_dive = R_DIVE_HITBOX + _dive_displacement(tau, weak)
        if stam >= CHAIN_ROLL_STAM_MIN and tau > 0.70:
            r_dive += 0.35 * min(tau - 0.70, 0.5)
    else:
        r_dive = 0.0
    return max(r_stand, r_dive, R_LOCKED_HITBOX)


def predict_serve_g_eff(py: float, vy: float, spd: float, power: float) -> float:
    """Pre-outcome non-float jump serve effective gravity in [-28.6, -11.0] (no `floor_p`)."""
    if power < 0.85 or py < 2.6:
        return -11.0
    z = 0.55 * vy - 0.14 * (spd - 27.0) + 1.8 * (power - 1.15) + 0.35 * (py - 4.5)
    frac = 1.0 / (1.0 + math.exp(-max(-12.0, min(12.0, z))))
    return -11.0 * (1.0 + 1.60 * frac)


def simulate_ball_trajectory(
    px: float,
    py: float,
    pz: float,
    vx: float,
    vy: float,
    vz: float,
    kind: str,
    is_float: bool,
    power: float,
    def_side: int,
    z_pos_sgn: float,
) -> tuple[list[tuple[float, float, float, float]], tuple[float, float, float]]:
    """Integrate causal 3D ball trajectory strictly from contact-time `.vbr` features."""
    from vbr_spatial import (
        BALL_FLOOR_Y,
        FLOAT_DRAG_C,
        GRAVITY,
        TIP_GRAVITY_CAP,
        TIP_GRAVITY_RAMP,
        UNDERHAND_SERVE_MAX_PY,
        UNDERHAND_SERVE_MAX_SPD,
    )

    spd = math.sqrt(vx * vx + vy * vy + vz * vz)
    true_float = is_float and not (py < UNDERHAND_SERVE_MAX_PY and spd < UNDERHAND_SERVE_MAX_SPD)
    g_base = predict_serve_g_eff(py, vy, spd, power) if (kind == "serve" and not true_float) else GRAVITY
    x, y, z = px, py, pz
    cvx, cvy, cvz = vx, vy, vz
    t_neg = 0.0
    pts: list[tuple[float, float, float, float]] = []
    for step in range(1, TRAJ_MAX_STEPS + 1):
        t = step * TRAJ_DT
        if kind in ("tip", "dump"):
            if cvy < 0.0:
                t_neg += TRAJ_DT
                ay = max(TIP_GRAVITY_CAP, GRAVITY - TIP_GRAVITY_RAMP * t_neg)
            else:
                ay = GRAVITY
        elif kind == "serve" and true_float:
            vh = math.hypot(cvx, cvz)
            cvx -= FLOAT_DRAG_C * vh * cvx * TRAJ_DT
            cvz -= FLOAT_DRAG_C * vh * cvz * TRAJ_DT
            ay = GRAVITY
        else:
            ay = g_base
        cvy += ay * TRAJ_DT
        x += cvx * TRAJ_DT
        y += cvy * TRAJ_DT
        z += cvz * TRAJ_DT
        if (z * z_pos_sgn * def_side) > 0.0 and 0.25 <= y <= 2.25:
            pts.append((t, x, y, z))
        if y <= BALL_FLOOR_Y:
            return pts, (x, z, t)
    return pts, (x, z, TRAJ_MAX_STEPS * TRAJ_DT)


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


def _threat_group(kind: str) -> str:
    if kind == "serve":
        return "serve"
    if kind == "attack":
        return "attack"
    return "tip_dump"


def extract_threat_entry(
    r: dict[str, Any],
    c: dict[str, Any],
    ri: int,
    j: int,
    touched: int,
    t_key: str | None,
    p_est: float,
    v_tch: float,
    snaps: list[list[Any]],
    snap_ts: list[float],
    desig_setters: set[tuple[str, str]],
) -> dict[str, Any] | None:
    """Build cached Tier A v2 biomechanical feature dict for one threat contact, or None."""
    from vbr_spatial import DEFAULT_COURT_HL, DEFAULT_COURT_HW, SNAP_FLAG_AIR, SNAP_FLAG_DIVE_LOCK, find_snap_at

    smap = r.get("_slot_map")
    ct, cp, cd = c.get("t"), c.get("p"), c.get("d")
    if not smap or ct is None or not isinstance(cp, (list, tuple)) or not isinstance(cd, (list, tuple)):
        return None
    if len(cp) != 3 or len(cd) != 3:
        return None
    sn = find_snap_at(snaps, snap_ts, float(ct), "c")
    if sn is None:
        return None

    px, py, pz = float(cp[0]), float(cp[1]), float(cp[2])
    vx, vy, vz = float(cd[0]), float(cd[1]), float(cd[2])
    if not all(math.isfinite(v) for v in (px, py, pz, vx, vy, vz)):
        return None
    ck = str(c["kind"])
    is_flt = bool(c.get("is_float"))
    power = float(c.get("power") or 0.0)
    tier = int(c.get("tier") or 0)
    hv = bool(c.get("hv"))
    spin = float(sn[8] or 0.0)
    spd = math.sqrt(vx * vx + vy * vy + vz * vz)
    vh = math.hypot(vx, vz)
    flat = vy / max(vh, 1e-4)
    def_side = -int(c["side"])
    z_pos_sgn = float(r.get("_z_pos_sgn") or 1.0)
    sess = r["session"]
    hw = float(r.get("half_w") or DEFAULT_COURT_HW.get(5 if r.get("mode") == "5v5" else 4, 7.0))
    hl = float(r.get("half_l") or DEFAULT_COURT_HL.get(5 if r.get("mode") == "5v5" else 4, 12.8))

    t_hs = HITSTOP_HARD if (ck in ("serve", "attack") and (tier >= 2 or hv)) else (HITSTOP_SOFT if ck in ("serve", "attack") else 0.0)
    t_react = T_REACT_SERVE if ck == "serve" else (T_REACT_TIP if ck == "tip" else T_REACT_ATTACK)
    pts_a, (lxa, lza, t_la) = simulate_ball_trajectory(px, py, pz, vx, vy, vz, ck, is_flt, power, def_side, z_pos_sgn)
    p_c = min(0.98, max(0.02, float(p_est)))
    z_base = math.log(p_c / (1.0 - p_c))
    spin_flag = 1.0 if abs(spin) >= 1.0 else 0.0
    is_flt_f = 1.0 if is_flt else 0.0

    # Pass 1: collect all airborne net blockers first so defender shadows never depend on slot order.
    net_blks: list[tuple[float, float]] = []
    for s_idx, sx, sy, sz, fl, _stam in sn[9]:
        si = smap.get(s_idx)
        if si and si[1] == def_side and (fl & SNAP_FLAG_AIR) and float(sy) > AIR_PROXY_MIN_Y and abs(float(sz)) < NET_BLK_Z_MAX:
            net_blks.append((float(sx), float(sz)))
    n_blk = min(len(net_blks), 2)
    n_blk_norm = n_blk / 2.0

    # Pass 2: build per-defender biomechanical vectors including backcourt jumpers (`|sz| >= 2.8 m`).
    def_keys: list[str] = []
    def_phis: list[list[float]] = []
    t_idx = -1
    cos_sh_thresh = math.cos(math.radians(SHADOW_HALF_ANGLE_DEG))
    lx_hw = min(abs(lxa) / hw, 1.5)
    lz_hl = min(abs(lza) / hl, 1.5)
    t_avail = min(t_la + t_hs, 2.5)

    for s_idx, sx, sy, sz, fl, stam in sn[9]:
        si = smap.get(s_idx)
        if not si or si[1] != def_side:
            continue
        sxf, syf, szf = float(sx), float(sy), float(sz)
        is_air = bool(fl & SNAP_FLAG_AIR) and syf > AIR_PROXY_MIN_Y
        if is_air and abs(szf) < NET_BLK_Z_MAX:
            continue
        is_bc_air = is_air and abs(szf) >= NET_BLK_Z_MAX
        is_dlock = bool(fl & SNAP_FLAG_DIVE_LOCK)
        is_setter = (sess, si[0]) in desig_setters
        stam_i = int(stam)

        d_la = math.hypot(sxf - lxa, szf - lza)
        m_a = d_la - max_reach_radius(t_la + t_hs, 0.30, stam_i, is_dlock, is_bc_air, t_react)
        dr_a, tr_a, yr_a = d_la, t_la, 0.30
        for bt, bx, by, bz in pts_a:
            dxy = math.hypot(sxf - bx, szf - bz)
            mb = dxy - max_reach_radius(bt + t_hs, by, stam_i, is_dlock, is_bc_air, t_react)
            if mb < m_a:
                m_a, dr_a, tr_a, yr_a = mb, dxy, bt, by
        rq_a = max(0.0, dr_a - R_STAND_HITBOX) / max(tr_a + t_hs - t_react, 0.06)

        in_sh = 0.0
        if net_blks and ck == "attack":
            vdx, vdz = sxf - px, szf - pz
            nd = math.hypot(vdx, vdz)
            for bx, bz in net_blks:
                vbx, vbz = bx - px, bz - pz
                nb = math.hypot(vbx, vbz)
                if nb > SHADOW_MIN_BLK_DIST_M and nd > nb + SHADOW_BEHIND_MARGIN_M:
                    if (vbx * vdx + vbz * vdz) / (nb * nd) >= cos_sh_thresh:
                        in_sh = 1.0
                        break

        if touched and t_key and si[0] == t_key and t_idx < 0:
            t_idx = len(def_keys)
        def_keys.append(si[0])
        def_phis.append([
            m_a, max(0.0, m_a), min(0.0, m_a),
            min(dr_a, 14.0), min(d_la, 14.0), min(rq_a, 25.0),
            min(tr_a + t_hs, 2.5), yr_a,
            1.0 if is_dlock else 0.0, stam_i / 63.0, 1.0 if stam_i < LOW_STAM_THRESH else 0.0,
            1.0 if is_setter else 0.0, 1.0 if (is_setter and abs(szf) < SETTER_NET_Z_MAX) else 0.0,
            1.0 if is_bc_air else 0.0, in_sh,
            lx_hw, lz_hl, spd / 30.0, spin_flag,
            n_blk_norm, is_flt_f, z_base,
        ])

    if not def_keys:
        return None
    return {
        "ri": ri,
        "j": j,
        "sess": sess,
        "fold": _fold_of_session(sess),
        "grp": _threat_group(ck),
        "touched": touched,
        "t_idx": t_idx,
        "t_key": t_key,
        "p_base": float(p_est),
        "v_tch": float(v_tch),
        "t_avail": t_avail,
        "spd": spd,
        "flat": flat,
        "py": py,
        "lx_hw": lx_hw,
        "lz_hl": lz_hl,
        "spin_flag": spin_flag,
        "n_blk_norm": n_blk_norm,
        "is_flt_f": is_flt_f,
        "z_base": z_base,
        "def_keys": def_keys,
        "def_phis": def_phis,
    }


def fit_predict_tier_a_v2(threats: list[dict[str, Any]]) -> tuple[np.ndarray, list[list[float]]]:
    """Run kind-stratified 5-fold session-grouped OOF Tier A v2 reach & competing-risks attribution."""
    n = len(threats)
    if n == 0:
        return np.empty(0, dtype=np.float64), []
    grp_map = {"serve": 0, "attack": 1, "tip_dump": 2}
    phis: list[list[float]] = []; gid_l: list[int] = []; nd_l: list[int] = []
    tf_l: list[int] = []; m1_l: list[float] = []; m2_l: list[float] = []; dr1_l: list[float] = []; dr2_l: list[float] = []
    off = 0
    for ti, t in enumerate(threats):
        dphis = t["def_phis"]; nd = len(dphis); nd_l.append(nd)
        tf_l.append(off + t["t_idx"] if t["t_idx"] >= 0 else -1)
        for phi in dphis:
            phis.append(phi); gid_l.append(ti)
        ms = sorted(p[0] for p in dphis) if nd else [0.0]
        drays = sorted(p[3] for p in dphis) if nd else [0.0]
        m1_l.append(ms[0]); m2_l.append(ms[1] if nd > 1 else ms[0] + 4.0)
        dr1_l.append(drays[0]); dr2_l.append(drays[1] if nd > 1 else drays[0] + 4.0)
        off += nd
    nd_arr = np.asarray(nd_l, dtype=np.int32)
    def_ends = np.cumsum(nd_arr, dtype=np.int32); def_starts = def_ends - nd_arr
    m1_a = np.asarray(m1_l, dtype=np.float64)
    th_s2_static = np.column_stack([
        m1_a, np.maximum(0.0, m1_a), np.minimum(0.0, m1_a), np.asarray(m2_l, dtype=np.float64),
        np.asarray(dr1_l, dtype=np.float64), np.asarray(dr2_l, dtype=np.float64),
        np.array([t["t_avail"] for t in threats], dtype=np.float64),
        np.array([t["spd"] / 30.0 for t in threats], dtype=np.float64),
        np.array([t["flat"] for t in threats], dtype=np.float64),
        np.array([t["py"] for t in threats], dtype=np.float64),
        np.array([t["lx_hw"] for t in threats], dtype=np.float64),
        np.array([t["lz_hl"] for t in threats], dtype=np.float64),
        np.array([t["spin_flag"] for t in threats], dtype=np.float64),
        np.array([t["n_blk_norm"] for t in threats], dtype=np.float64),
        np.array([t["is_flt_f"] for t in threats], dtype=np.float64),
        np.array([t["z_base"] for t in threats], dtype=np.float64),
    ])
    pt = {
        "n_th": n, "X_all": np.asarray(phis, dtype=np.float64), "gid": np.asarray(gid_l, dtype=np.int32),
        "def_starts": def_starts, "def_ends": def_ends, "nd_arr": nd_arr,
        "th_s2_static": th_s2_static, "tf_global": np.asarray(tf_l, dtype=np.int32),
        "fold": np.array([t["fold"] for t in threats], dtype=np.int8),
        "grp": np.array([grp_map.get(t["grp"], 2) for t in threats], dtype=np.int8),
        "touched": np.array([t["touched"] for t in threats], dtype=np.float64),
        "p_base": np.array([t["p_base"] for t in threats], dtype=np.float64),
    }
    p_out, w_def_out = fit_predict_tier_a_v2_packed(pt)
    w_out = [w_def_out[int(def_starts[i]) : int(def_ends[i])].tolist() for i in range(n)]
    return p_out, w_out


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
        BALL_FLOOR_Y, DEFAULT_COURT_HL, DEFAULT_COURT_HW, FLOAT_DRAG_C, GRAVITY,
        SNAP_FLAG_AIR, SNAP_FLAG_DIVE_LOCK, TIP_GRAVITY_CAP, TIP_GRAVITY_RAMP,
        UNDERHAND_SERVE_MAX_PY, UNDERHAND_SERVE_MAX_SPD, find_snap_at,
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
    th_hs: list[float] = []; th_treact: list[float] = []; th_spin_flag: list[float] = []
    th_def_side: list[int] = []; th_zsgn: list[float] = []; th_hw: list[float] = []; th_hl: list[float] = []
    th_nblk: list[float] = []; th_def_counts: list[int] = []
    sess_th_idx: dict[str, list[int]] = {}

    def_gid: list[int] = []; def_keys: list[str] = []; def_sx: list[float] = []; def_sz: list[float] = []
    def_stam: list[int] = []; def_dlock: list[bool] = []; def_bc_air: list[bool] = []
    def_is_set: list[bool] = []; def_set_net: list[bool] = []; def_in_sh: list[float] = []

    for sname, sr_list in sess_to_rallies.items():
        fold = _fold_of_session(sname)
        s_set = desig_by_s.get(sname, empty_s)
        s_list: list[int] | None = None
        for ri, r in sr_list:
            cs = r["contacts"]; w = r["winner_side"]; L = len(cs)
            snaps = r["_snaps"]; smap = r["_slot_map"]
            snap_ts = [float(sn[0]) for sn in snaps]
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
                sn = find_snap_at(snaps, snap_ts, float(ct), "c")
                if sn is None:
                    continue
                px, py, pz = float(cp[0]), float(cp[1]), float(cp[2])
                vx, vy, vz = float(cd[0]), float(cd[1]), float(cd[2])
                if not (isfinite(px) and isfinite(py) and isfinite(pz) and isfinite(vx) and isfinite(vy) and isfinite(vz)):
                    continue
                def_side = -int(c["side"])
                players_sn = sn[9]
                net_blks: list[tuple[float, float]] = []
                for s_idx, sx, sy, sz, fl, _stam in players_sn:
                    si = smap.get(s_idx)
                    if si and si[1] == def_side and (fl & SNAP_FLAG_AIR) and float(sy) > AIR_PROXY_MIN_Y and abs(float(sz)) < NET_BLK_Z_MAX:
                        net_blks.append((float(sx), float(sz)))
                th_idx = len(th_ri)
                d_start = len(def_gid)
                t_idx = -1
                is_att = kcode == 1
                for s_idx, sx, sy, sz, fl, stam in players_sn:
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
                    def_gid.append(th_idx); def_keys.append(dk); def_sx.append(sxf); def_sz.append(szf)
                    def_stam.append(int(stam)); def_dlock.append(bool(fl & SNAP_FLAG_DIVE_LOCK))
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
    true_float = is_flt & ~((py < UNDERHAND_SERVE_MAX_PY) & (spd < UNDERHAND_SERVE_MAX_SPD))
    is_srv_float = is_srv & true_float
    z_g = 0.55 * vy - 0.14 * (spd - 27.0) + 1.8 * (power - 1.15) + 0.35 * (py - 4.5)
    frac_g = 1.0 / (1.0 + np.exp(-np.clip(z_g, -12.0, 12.0)))
    g_srv = np.where((power < 0.85) | (py < 2.6), -11.0, -11.0 * (1.0 + 1.60 * frac_g))
    g_base = np.where(is_srv & (~true_float), g_srv, GRAVITY)

    gid = np.asarray(def_gid, dtype=np.int32)
    sx = np.asarray(def_sx, dtype=np.float64); sz = np.asarray(def_sz, dtype=np.float64)
    stam = np.asarray(def_stam, dtype=np.int32); is_dlock = np.asarray(def_dlock, dtype=bool)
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
    t_neg = np.zeros(n_th, dtype=np.float64)
    side_sgn = z_pos_sgn * def_side
    lxa = np.empty(n_th, dtype=np.float64); lza = np.empty(n_th, dtype=np.float64)
    t_la = np.full(n_th, TRAJ_MAX_STEPS * dt, dtype=np.float64)
    best_m = np.full(n_def, np.inf, dtype=np.float64)
    best_dr = np.empty(n_def, dtype=np.float64); best_tr = np.empty(n_def, dtype=np.float64); best_yr = np.empty(n_def, dtype=np.float64)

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
                t_neg[neg_vy] += dt
                ay[neg_vy] = np.maximum(TIP_GRAVITY_CAP, GRAVITY - TIP_GRAVITY_RAMP * t_neg[neg_vy])
            ay[ak & (~neg_vy)] = GRAVITY
        if np.any(af):
            vh_f = np.hypot(cvx[af], cvz[af])
            cvx[af] -= FLOAT_DRAG_C * vh_f * cvx[af] * dt
            cvz[af] -= FLOAT_DRAG_C * vh_f * cvz[af] * dt
            ay[af] = GRAVITY
        cvy += ay * dt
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
                t_neg = t_neg[alive]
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
    t_idx_arr = np.asarray(th_t_idx, dtype=np.int32)
    tf_global = np.where(t_idx_arr >= 0, def_starts + t_idx_arr, -1).astype(np.int32)
    return {
        "n_th": n_th, "X_all": X_all, "gid": gid, "def_starts": def_starts, "def_ends": def_ends,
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


def fit_predict_tier_a_v2_packed(pt: dict[str, Any]) -> tuple[np.ndarray, np.ndarray]:
    """Vectorized 5-fold OOF Tier A v2 fit over packed threat batch; returns `(p_oof[n_th], w_oof[n_def])`."""
    X_all = pt["X_all"]; gid_all = pt["gid"]; def_starts = pt["def_starts"]; nd_arr = pt["nd_arr"]
    s2_stat_all = pt["th_s2_static"]; tf_global = pt["tf_global"]; y_all = pt["touched"]
    grp_all = pt["grp"]; fold_all = pt["fold"]
    p_out = pt["p_base"].copy()
    w_def_out = 1.0 / nd_arr[gid_all]
    nf = X_all.shape[1]

    def _slice_subset(th_idx: np.ndarray):
        nds = nd_arr[th_idx]; n_sub = th_idx.size; n_d = int(nds.sum())
        d_gid = np.repeat(np.arange(n_sub, dtype=np.int32), nds)
        d_starts_loc = np.cumsum(nds, dtype=np.int32) - nds
        d_offs = np.arange(n_d, dtype=np.int32) - np.repeat(d_starts_loc, nds)
        d_orig = np.repeat(def_starts[th_idx], nds) + d_offs
        t_orig = tf_global[th_idx]
        tf_loc = np.where(t_orig >= 0, d_starts_loc + (t_orig - def_starts[th_idx]), -1).astype(np.int32)
        return X_all[d_orig], d_gid, y_all[th_idx], tf_loc, s2_stat_all[th_idx], nds, d_orig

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
    return p_out, w_def_out
