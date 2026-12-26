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


def _pack_defs(th_list: list[dict[str, Any]]) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    phis: list[list[float]] = []
    gid: list[int] = []
    y_tm = np.array([t["touched"] for t in th_list], dtype=np.float64)
    tf = np.full(len(th_list), -1, dtype=np.int32)
    off = 0
    for ti, t in enumerate(th_list):
        dphis = t["def_phis"]
        for di, phi in enumerate(dphis):
            phis.append(phi)
            gid.append(ti)
            if di == t["t_idx"]:
                tf[ti] = off + di
        off += len(dphis)
    return np.asarray(phis, dtype=np.float64), np.asarray(gid, dtype=np.int32), y_tm, tf


def _stage2_features(
    Xs: np.ndarray,
    gid: np.ndarray,
    th_list: list[dict[str, Any]],
    w1: np.ndarray,
    b1: float,
) -> tuple[np.ndarray, list[list[float]]]:
    eta = np.clip(Xs @ w1 + b1, -15.0, 6.0)
    lam = np.exp(eta)
    S = np.bincount(gid, weights=lam, minlength=len(th_list))
    logS = np.log(np.maximum(S, 1e-6))
    p_nor = np.clip(1.0 - np.exp(-np.minimum(S, 35.0)), 1e-4, 1.0 - 1e-4)
    logit_nor = np.log(p_nor / (1.0 - p_nor))
    feats: list[list[float]] = []
    w_list: list[list[float]] = []
    ptr = 0
    for ti, t in enumerate(th_list):
        dphis = t["def_phis"]
        nd = len(dphis)
        ls = lam[ptr : ptr + nd]
        sl = float(np.sum(ls))
        ws = (ls / sl) if sl > 1e-12 else np.full(nd, 1.0 / nd)
        w_list.append(ws.tolist())
        ms = sorted(p[0] for p in dphis)
        m1 = ms[0]
        m2 = ms[1] if nd > 1 else m1 + 4.0
        drays = sorted(p[3] for p in dphis)
        dr1 = drays[0]
        dr2 = drays[1] if nd > 1 else dr1 + 4.0
        m_exp = sum(float(ws[k]) * dphis[k][0] for k in range(nd))
        dlock_exp = sum(float(ws[k]) * dphis[k][8] for k in range(nd))
        stam_exp = sum(float(ws[k]) * dphis[k][9] for k in range(nd))
        feats.append([
            logit_nor[ti], logS[ti],
            m1, max(0.0, m1), min(0.0, m1),
            m2, m_exp, dr1, dr2, dlock_exp, stam_exp,
            t["t_avail"], t["spd"] / 30.0, t["flat"], t["py"],
            t["lx_hw"], t["lz_hl"], t["spin_flag"], t["n_blk_norm"], t["is_flt_f"], t["z_base"],
        ])
        ptr += nd
    return np.asarray(feats, dtype=np.float64), w_list


def _fit_two_stage_fold(
    train_th: list[dict[str, Any]],
    val_th: list[dict[str, Any]],
    lam_id: float = STAGE1_LAM_ID,
    lam_tm: float = STAGE2_LAM_TM,
) -> tuple[np.ndarray, list[list[float]]]:
    X_tr, gid_tr, y_tr, tf_tr = _pack_defs(train_th)
    X_va, gid_va, _y_va, _tf_va = _pack_defs(val_th)
    mu = X_tr.mean(axis=0)
    sd = np.maximum(X_tr.std(axis=0), 1e-4)
    Xs_tr = (X_tr - mu) / sd
    Xs_va = (X_va - mu) / sd
    nf = Xs_tr.shape[1]
    ntr = len(y_tr)
    has_tid = tf_tr >= 0
    tid_r = np.flatnonzero(has_tid)
    tid_f = tf_tr[has_tid]
    y1 = y_tr == 1.0
    y0 = ~y1

    def fg(params: np.ndarray) -> tuple[float, np.ndarray]:
        w, b = params[:nf], params[nf]
        eta = np.clip(Xs_tr @ w + b, -15.0, 6.0)
        lam = np.exp(eta)
        S = np.bincount(gid_tr, weights=lam, minlength=ntr)
        Ss = np.maximum(S, 1e-12)
        emS = np.exp(-np.minimum(S, 35.0))
        P = np.clip(1.0 - emS, 1e-9, 1.0 - 1e-9)
        loss_tm = float(np.sum(S[y0]) - np.sum(np.log(P[y1])))
        dL_dS = np.where(y1, -emS / P, 1.0)
        g_eta = dL_dS[gid_tr] * lam
        loss_id = 0.0
        if len(tid_r):
            loss_id = float(-np.sum(eta[tid_f] - np.log(Ss[tid_r])))
            winv = np.zeros(ntr, dtype=np.float64)
            winv[tid_r] = 1.0 / Ss[tid_r]
            g_eta += winv[gid_tr] * lam
            g_eta[tid_f] -= 1.0
        loss = (loss_tm + loss_id) / ntr + 0.5 * (lam_id / ntr) * float(np.dot(w, w))
        grad = np.empty(nf + 1, dtype=np.float64)
        grad[:nf] = (Xs_tr.T @ g_eta) / ntr + (lam_id / ntr) * w
        grad[nf] = float(np.sum(g_eta)) / ntr
        return loss, grad

    x0 = np.zeros(nf + 1, dtype=np.float64)
    x0[0] = -1.0
    sol = _lbfgs_minimize(fg, x0)
    w1, b1 = sol[:nf], float(sol[nf])

    F_tr, _ = _stage2_features(Xs_tr, gid_tr, train_th, w1, b1)
    F_va, w_va = _stage2_features(Xs_va, gid_va, val_th, w1, b1)
    fmu = F_tr.mean(axis=0)
    fsd = np.maximum(F_tr.std(axis=0), 1e-4)
    Fs_tr = (F_tr - fmu) / fsd
    Fs_va = (F_va - fmu) / fsd
    w2, b2 = fast_ml.logistic_l2_dense(Fs_tr, y_tr, lam=lam_tm, tol=1e-6)
    z_va = Fs_va @ w2 + b2
    p_va = np.clip(1.0 / (1.0 + np.exp(-np.clip(z_va, -35.0, 35.0))), 0.015, 0.985)
    return p_va, w_va


def fit_predict_tier_a_v2(threats: list[dict[str, Any]]) -> tuple[np.ndarray, list[list[float]]]:
    """Run kind-stratified 5-fold session-grouped OOF Tier A v2 reach & competing-risks attribution."""
    n = len(threats)
    p_out = np.array([t["p_base"] for t in threats], dtype=np.float64)
    w_out: list[list[float]] = []
    for t in threats:
        nd = len(t["def_keys"])
        w_out.append([1.0 / nd] * nd if nd else [])
    if n == 0:
        return p_out, w_out
    for grp in ("serve", "attack", "tip_dump"):
        g_idx = [i for i, t in enumerate(threats) if t["grp"] == grp]
        if not g_idx:
            continue
        for fold in range(5):
            tr_i = [i for i in g_idx if threats[i]["fold"] != fold]
            va_i = [i for i in g_idx if threats[i]["fold"] == fold]
            if not va_i or len(tr_i) < MIN_GROUP_TRAIN:
                continue
            y_tr_chk = {threats[i]["touched"] for i in tr_i}
            if len(y_tr_chk) < 2:
                continue
            pv, wv = _fit_two_stage_fold([threats[i] for i in tr_i], [threats[i] for i in va_i])
            for loc_k, orig_i in enumerate(va_i):
                p_out[orig_i] = float(pv[loc_k])
                w_out[orig_i] = wv[loc_k]
    return p_out, w_out
