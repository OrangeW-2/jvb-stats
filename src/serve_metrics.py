"""Independent serve-pressure metrics (c1+c2+spatial disruption oracle + high-Elo logistic Serve-RAPM).

Strictly independent of Libero's `pass_grade_dv` so serve grading never inherits
setter-error or block-neutralization adjustments meant for receivers.
Models aces on a Fisher-equalized L2 logistic log-odds scale projected to a fixed
high-level baseline ace rate (~9%), pairs them with linear fault RAPM and a 5-fold
session-grouped OOF c1+c2+spatial disruption oracle controlling for receiving-team
strength and receiver corpus experience. Pure Python + NumPy + `fast_ml.py`.
"""

from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import os
from typing import Any

import numpy as np

import fast_ml
import pbp_arrays as pa
import role_fast as rf
import role_metrics as rm

RECENT_WINDOW_DAYS = 7
SRV_EFF_SHRINK = 40.0
SPEC_VPM_SHRINK = 150.0
SRV_QUAL_MIN_RALLIES = 300
SRV_QUAL_MIN_N = 35

# 4.0x disruption weight puts ~57.5% of SP-RAPM variance on non-ace disruption and ~42.5%
# on high-level contextualized aces/faults, peaking high-Elo split-half and y_won correlation.
DISR_WEIGHT = 4.0
DISR_RIDGE_LAM = 10.0

# Fixed high-Elo (>=1800) reference ace rate for projecting log-odds ace ratings to win-prob pts.
ACE_REF_RATE = 0.09
ACE_LOGIT_REF = float(np.log(ACE_REF_RATE / (1.0 - ACE_REF_RATE)))
ACE_ALPHA_RCV = 25.0
ACE_ALPHA_MATE = 100.0
ACE_FISHER_MIN = 0.03
ACE_FISHER_MAX = 0.25

DT12_MIN_S = 0.05
DT12_MAX_S = 4.0
DT12_FAST_S = 0.85
DT12_HIGH_S = 1.80
C2_POW_MID = 0.40
C2_POW_HIGH = 0.70
C1_DEEP_Z = 11.0
C1_HIGH_PY = 1.4
C2_FAR_Z = 3.5
RCV_MOVE_LONG_M = 4.5

RAPM_ALPHA_SRV = 180.0
RAPM_ALPHA_RCV = 60.0
RAPM_ALPHA_MATE = 250.0
RAPM_ALPHA_COV = 5.0


def _sigmoid(z: np.ndarray) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-np.clip(z, -35.0, 35.0)))


def _x_mv(x_sp: fast_ml.SparseMat, c_d: np.ndarray, w: np.ndarray, n_sp: int) -> np.ndarray:
    return x_sp.matvec(w[:n_sp]) + (c_d @ w[n_sp:] if c_d.shape[1] else 0.0)


def _x_rmv(x_sp: fast_ml.SparseMat, c_d: np.ndarray, v: np.ndarray) -> np.ndarray:
    if c_d.shape[1]:
        return np.concatenate([x_sp.rmatvec(v), c_d.T @ v])
    return x_sp.rmatvec(v)


def _fit_ace_irls_gram(
    x_sp: fast_ml.SparseMat,
    c_d: np.ndarray,
    gram: fast_ml.SparseGram,
    y_arr: np.ndarray,
    pen: np.ndarray,
    w_init: np.ndarray | None = None,
    b_init: float | None = None,
    max_steps: int = 8,
    step_tol: float = 2e-3,
    cg_tol: float = 1e-4,
    g_sub: fast_ml.SparseGram | None = None,
) -> tuple[np.ndarray, float]:
    """Solve L2 sparse logistic regression via Fisher-Bohning IRLS reusing a SparseGram."""
    n_rows, n_sp = x_sp.shape
    n_cols = n_sp + c_d.shape[1]
    if n_rows == 0 or n_cols == 0:
        return np.zeros(n_cols, dtype=np.float64), ACE_LOGIT_REF
    y_mean = float(y_arr.mean())
    if y_mean <= 1e-9 or y_mean >= 1.0 - 1e-9:
        p_c = float(np.clip(y_mean, 1e-5, 1.0 - 1e-5))
        return np.zeros(n_cols, dtype=np.float64), float(np.log(p_c / (1.0 - p_c)))
    p_bar = float(np.clip(y_mean, 1e-5, 1.0 - 1e-5))
    c_bar = max(0.18, 1.5 * p_bar * (1.0 - p_bar))
    pen_scaled = pen / c_bar
    w = np.zeros(n_cols, dtype=np.float64) if w_init is None else np.asarray(w_init, dtype=np.float64).copy()
    b = float(np.log(p_bar / (1.0 - p_bar))) if b_init is None else float(b_init)
    z = _x_mv(x_sp, c_d, w, n_sp) + b
    loss = float(np.sum(np.logaddexp(0.0, z) - y_arr * z)) + 0.5 * float(np.dot(pen * w, w))
    z_zero = np.zeros(n_cols, dtype=np.float64) if g_sub is not None else None
    for _ in range(max_steps):
        p = _sigmoid(z)
        y_w = z + (y_arr - p) / c_bar
        xty_w = _x_rmv(x_sp, c_d, y_w)
        ys_w = float(y_w.sum())
        if g_sub is not None:
            w_new, b_new = fast_ml.ridge_solve_sparse_gram(
                gram, xty_w, ys_w, pen_scaled, True, w, cg_tol, 80, g_sub, z_zero, 0.0,
            )
        else:
            w_new, b_new = fast_ml.ridge_solve_sparse_gram(
                gram, xty_w, ys_w, pen_scaled, True, w, cg_tol, 80,
            )
        z_new = _x_mv(x_sp, c_d, w_new, n_sp) + b_new
        loss_new = float(np.sum(np.logaddexp(0.0, z_new) - y_arr * z_new)) + 0.5 * float(np.dot(pen * w_new, w_new))
        if loss_new > loss + 1e-9 and c_bar < 0.25:
            c_bar = 0.25
            pen_scaled = pen / c_bar
            continue
        dw = max(float(np.max(np.abs(w_new - w))), abs(b_new - b))
        w, b, z, loss = w_new, b_new, z_new, loss_new
        if dw < step_tol:
            break
    if not (np.all(np.isfinite(w)) and np.isfinite(b)):
        raise ValueError("Non-finite weights in _fit_ace_irls_gram")
    return w, float(b)


def _load_srv_warm(
    wm: dict[str, Any] | None, all_servers: list[str], all_rcvs: list[str], all_mates: list[str],
    n_cols: int, rcv_off: int, mat_off: int, m5_col: int,
) -> tuple[np.ndarray | None, float | None]:
    if not isinstance(wm, dict):
        return None, None
    w = np.zeros(n_cols, dtype=np.float64)
    hit = False
    for sub_k, keys, off in (("srv", all_servers, 0), ("rcv", all_rcvs, rcv_off), ("mat", all_mates, mat_off)):
        d = wm.get(sub_k)
        if isinstance(d, dict):
            for i, k in enumerate(keys):
                if k in d:
                    w[off + i] = float(d[k]); hit = True
    cov = wm.get("cov")
    if isinstance(cov, (list, tuple)) and len(cov) == n_cols - m5_col:
        w[m5_col:] = [float(x) for x in cov]
    return (w, (float(wm["b"]) if wm.get("b") is not None else None)) if hit else (None, None)


def _save_srv_warm(
    w: np.ndarray, b: float | None, all_servers: list[str], all_rcvs: list[str], all_mates: list[str],
    rcv_off: int, mat_off: int, m5_col: int,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "srv": {k: float(w[i]) for i, k in enumerate(all_servers)},
        "rcv": {k: float(w[rcv_off + i]) for i, k in enumerate(all_rcvs)},
        "mat": {k: float(w[mat_off + i]) for i, k in enumerate(all_mates)},
        "cov": [float(x) for x in w[m5_col:].tolist()],
    }
    if b is not None:
        out["b"] = float(b)
    return out


def _compute_opp_exp_z(opp_cols: np.ndarray, opp_vals: np.ndarray, rcv_off: int, mat_off: int, n_rcv: int) -> np.ndarray:
    """Standardized mean log1p(serves_faced) of opposing receivers (pre-outcome experience prior)."""
    n_ev = int(opp_cols.shape[0])
    if n_ev == 0 or n_rcv == 0:
        return np.zeros(n_ev, dtype=np.float64)
    opp_valid = (opp_cols >= rcv_off) & (opp_cols < mat_off)
    if not opp_valid.any():
        return np.zeros(n_ev, dtype=np.float64)
    opp_ri = np.where(opp_valid, opp_cols - rcv_off, 0)
    rcv_cnt = np.bincount(opp_ri[opp_valid], minlength=n_rcv)
    rcv_logn = np.log1p(rcv_cnt.astype(np.float64))
    opp_exp = np.sum(np.where(opp_valid, (-opp_vals) * rcv_logn[opp_ri], 0.0), axis=1)
    sd = float(opp_exp.std())
    return ((opp_exp - float(opp_exp.mean())) / sd) if sd > 1e-9 else np.zeros(n_ev, dtype=np.float64)


def _sb_corr(x: np.ndarray, y: np.ndarray) -> tuple[float, float, int] | None:
    m = np.isfinite(x) & np.isfinite(y)
    n = int(m.sum())
    if n < 5 or float(np.std(x[m])) < 1e-12 or float(np.std(y[m])) < 1e-12:
        return None
    r = float(np.corrcoef(x[m], y[m])[0, 1])
    sb = (2.0 * r / (1.0 + r)) if (1.0 + r) > 1e-9 else 0.0
    return (r, sb, n)


def _split_half_raw(
    sk_arr: np.ndarray,
    parity_even: np.ndarray,
    vals: np.ndarray,
    n_srv: int,
    min_each: int,
) -> float | None:
    ce = np.bincount(sk_arr[parity_even], minlength=n_srv)
    co = np.bincount(sk_arr[~parity_even], minlength=n_srv)
    ks = np.flatnonzero((ce >= min_each) & (co >= min_each))
    if ks.size < 5:
        return None
    se = np.bincount(sk_arr[parity_even], weights=vals[parity_even], minlength=n_srv)
    so = np.bincount(sk_arr[~parity_even], weights=vals[~parity_even], minlength=n_srv)
    res = _sb_corr(se[ks] / ce[ks], so[ks] / co[ks])
    return round(res[1], 4) if res is not None else None


def _extract_srv_snaps(
    rallies: list[dict[str, Any]],
    ri_arr: np.ndarray,
    packed=None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Read compact `_srv_snap = (c1_dive, c1_2dive, rcv_move_m)` with NaN for missing distance."""
    if packed is not None and getattr(packed, "r_srv_snap_ok", None) is not None:
        return (
            packed.r_srv_snap_ok[ri_arr].astype(bool, copy=False),
            packed.r_srv_dive[ri_arr].astype(bool, copy=False),
            packed.r_srv_2dive[ri_arr].astype(bool, copy=False),
            packed.r_srv_move[ri_arr].astype(np.float64, copy=False),
        )
    n = int(ri_arr.size)
    has_snap = np.zeros(n, dtype=bool)
    c1_dive = np.zeros(n, dtype=bool)
    c1_2dive = np.zeros(n, dtype=bool)
    rcv_move = np.full(n, np.nan, dtype=np.float64)
    if not rallies:
        return has_snap, c1_dive, c1_2dive, rcv_move
    for i in range(n):
        tup = rallies[int(ri_arr[i])].get("_srv_snap")
        if tup is None:
            continue
        has_snap[i] = True
        c1_dive[i] = bool(tup[0])
        c1_2dive[i] = bool(tup[1])
        rcv_move[i] = float(tup[2])
    return has_snap, c1_dive, c1_2dive, rcv_move


def _build_disruption_features(
    is_vbr: np.ndarray,
    has_coord: np.ndarray,
    has_snap: np.ndarray,
    c1_dive: np.ndarray,
    c1_2dive: np.ndarray,
    rcv_move: np.ndarray,
    m_carom: np.ndarray,
    m_ovp_blk: np.ndarray,
    m_ovp_alv: np.ndarray,
    m_c2_bmp: np.ndarray,
    m_c2_2t_tip_s: np.ndarray,
    m_c2_2t_att_s: np.ndarray,
    m_c2_2t_dmp_s: np.ndarray,
    m_c2_2t_off_ns: np.ndarray,
    m_c1_set_rcv: np.ndarray,
    m_c2_nonset: np.ndarray,
    m_c2s: np.ndarray,
    c2_pow: np.ndarray,
    m_c1_shk_vbr: np.ndarray,
    dt12: np.ndarray,
    c1_py: np.ndarray,
    c1_az: np.ndarray,
    c2_az: np.ndarray,
    has_c1: np.ndarray,
    has_c2: np.ndarray,
) -> np.ndarray:
    """Build pure c1+c2+spatial+snapshot disruption design matrix (no c3 noise, no is_float tag)."""
    has_t12 = has_c2 & np.isfinite(dt12) & (dt12 > DT12_MIN_S) & (dt12 < DT12_MAX_S)
    has_p1 = has_c1 & np.isfinite(c1_az) & np.isfinite(c1_py)
    has_p2 = m_c2s & np.isfinite(c2_az)
    c2_pow_ok = m_c2s & np.isfinite(c2_pow)
    is_deep = has_p1 & (c1_az >= C1_DEEP_Z)
    return np.column_stack([
        is_vbr.astype(np.float64),
        has_coord.astype(np.float64),
        has_snap.astype(np.float64),
        m_carom.astype(np.float64),
        m_ovp_blk.astype(np.float64),
        m_ovp_alv.astype(np.float64),
        m_c2_bmp.astype(np.float64),
        m_c2_2t_tip_s.astype(np.float64),
        m_c2_2t_att_s.astype(np.float64),
        m_c2_2t_dmp_s.astype(np.float64),
        m_c2_2t_off_ns.astype(np.float64),
        m_c1_set_rcv.astype(np.float64),
        m_c2_nonset.astype(np.float64),
        (c2_pow_ok & (c2_pow >= C2_POW_HIGH)).astype(np.float64),
        (c2_pow_ok & (c2_pow >= C2_POW_MID) & (c2_pow < C2_POW_HIGH)).astype(np.float64),
        m_c1_shk_vbr.astype(np.float64),
        (has_t12 & (dt12 < DT12_FAST_S)).astype(np.float64),
        (has_t12 & (dt12 >= DT12_HIGH_S)).astype(np.float64),
        (is_deep & (~has_snap)).astype(np.float64),
        (is_deep & has_snap & (~c1_dive)).astype(np.float64),
        (is_deep & has_snap & c1_dive).astype(np.float64),
        (has_snap & c1_2dive).astype(np.float64),
        (has_snap & np.isfinite(rcv_move) & (rcv_move >= RCV_MOVE_LONG_M)).astype(np.float64),
        (has_p1 & (c1_py >= C1_HIGH_PY)).astype(np.float64),
        (has_p2 & (c2_az >= C2_FAR_Z)).astype(np.float64),
    ])


def _cohort_center_inplace(
    out: np.ndarray,
    vals: np.ndarray,
    mask: np.ndarray,
    is_vbr: np.ndarray,
    has_coord: np.ndarray,
    has_snap: np.ndarray | None = None,
) -> None:
    """Center `vals` within pre-outcome cohort cells; pass `has_snap=None` outside `m_alive`."""
    snap_vals = (False, True) if has_snap is not None else (None,)
    for bv in (False, True):
        for bh in (False, True):
            for bs in snap_vals:
                mc = mask & (is_vbr == bv) & (has_coord == bh)
                if bs is not None:
                    mc = mc & (has_snap == bs)
                if mc.any():
                    out[mc] = vals[mc] - float(vals[mc].mean())


def _extract_serves_packed(p, sess_fold, desig_setters, desig_spikers, n_folds: int, rallies: list[dict[str, Any]]):
    """Vectorized serve extraction, c1+c2 disruption features, and sparse M2 matrix."""
    if p.n_r == 0 or p.n_c == 0:
        return None
    pid_hum = rf.human_pid_mask(p)
    n_pid = p.n_pid
    srv_r = np.flatnonzero(p.r_is_serve)
    if srv_r.size == 0:
        return None
    c0 = p.r_starts[srv_r]
    c0_pid = p.c_pid[c0]
    hum_srv = (c0_pid >= 0) & pid_hum[np.clip(c0_pid, 0, max(n_pid - 1, 0))]
    srv_r = srv_r[hum_srv]
    if srv_r.size == 0:
        return None
    c0 = c0[hum_srv]
    c0_pid = c0_pid[hum_srv]
    n_ev = int(srv_r.size)
    L = p.r_lens[srv_r]
    side = p.c_side[c0]
    won = (side == p.r_win[srv_r])
    y_won = won.astype(np.float64)
    r_sess = p.r_sess[srv_r]
    fold_of_sess = np.array([int(sess_fold.get(s, 0)) % n_folds for s in p.sess_names], dtype=np.int32)
    folds = fold_of_sess[r_sess]
    rec_cutoff = float(p.r_ts.max()) - RECENT_WINDOW_DAYS * 86400.0
    is_rec_arr = p.r_ts[srv_r] >= rec_cutoff
    is_5v5_arr = p.r_is_5v5[srv_r]
    has_coord_arr = p.c_has_coord[c0]
    is_flt_arr = p.c_is_flt[c0]
    is_vbr_arr = np.isfinite(p.c_t[c0])

    set_mat, _ = rf._designation_matrices(p, desig_setters, desig_spikers)
    k2i = p.kind_to_id
    blk_id = k2i.get("block", -1); car_id = k2i.get("carom", -1); set_id = k2i.get("set", -1)
    att_id = k2i.get("attack", -1); dmp_id = k2i.get("dump", -1); tip_id = k2i.get("tip", -1)
    shk_id = k2i.get("shank", -1); bmp_id = k2i.get("bump", -1); dig_id = k2i.get("dig", -1)
    n_c = p.n_c
    srv_failed_k = np.zeros(len(p.kinds), dtype=bool)
    for kn in pa.SERVE_FAILED_RETURN_KINDS:
        if kn in k2i:
            srv_failed_k[k2i[kn]] = True

    c1_ci = np.minimum(c0 + 1, n_c - 1)
    has_c1 = (L >= 2) & (p.c_side[c1_ci] != side) & (p.c_kind[c1_ci] != blk_id)
    c1_pid = np.where(has_c1, p.c_pid[c1_ci], -1)
    c1_hum = has_c1 & (c1_pid >= 0) & pid_hum[np.clip(c1_pid, 0, max(n_pid - 1, 0))]
    c1_is_set = c1_hum & set_mat[r_sess, np.clip(c1_pid, 0, max(n_pid - 1, 0))]
    c1_k = np.where(has_c1, p.c_kind[c1_ci], -1)

    c2_ci = np.minimum(c0 + 2, n_c - 1)
    has_c2 = has_c1 & (L >= 3) & (p.c_side[c2_ci] == -side)
    c2_pid = np.where(has_c2, p.c_pid[c2_ci], -1)
    c2_hum = has_c2 & (c2_pid >= 0) & pid_hum[np.clip(c2_pid, 0, max(n_pid - 1, 0))]
    t2_desig = c2_hum & set_mat[r_sess, np.clip(c2_pid, 0, max(n_pid - 1, 0))]
    c2_k = p.c_kind[c2_ci]
    c2_pow = np.where(has_c2, p.c_pow[c2_ci], np.nan)

    is_ace_arr = ((L == 1) & won) | (has_c1 & (L == 2) & won & srv_failed_k[p.c_kind[c1_ci]])
    m_term = (L == 1) | (~has_c1)
    is_err_arr = (~won) & m_term
    m_alive = has_c1 & (L >= 3)
    m_non_carom_c2 = m_alive & has_c2 & (c1_k != car_id)
    m_carom = m_alive & (c1_k == car_id)
    m_ovp_blk = m_alive & (c1_k != car_id) & (~has_c2) & (c2_k == blk_id)
    m_ovp_alv = m_alive & (c1_k != car_id) & (~has_c2) & (c2_k != blk_id)
    m_c2s = m_non_carom_c2 & (c2_k == set_id)
    m_c2_bmp = m_non_carom_c2 & ((c2_k == bmp_id) | (c2_k == shk_id) | (c2_k == dig_id) | (c2_k == car_id))
    m_c2_2t_tip_s = m_non_carom_c2 & (c2_k == tip_id) & t2_desig
    m_c2_2t_att_s = m_non_carom_c2 & (c2_k == att_id) & t2_desig
    m_c2_2t_dmp_s = m_non_carom_c2 & (c2_k == dmp_id) & t2_desig
    m_c2_2t_off_ns = m_non_carom_c2 & ((c2_k == att_id) | (c2_k == tip_id) | (c2_k == dmp_id)) & (~t2_desig)
    is_set_rcv_arr = has_c1 & c1_is_set
    has_t2_set_arr = has_c2 & (c2_k == set_id)
    is_nonset_t2_arr = has_t2_set_arr & (~t2_desig)
    m_c1_shk_vbr = m_alive & (c1_k != car_id) & is_vbr_arr & (c1_k == shk_id)

    has_snap_arr, c1_dive_arr, c1_2dive_arr, rcv_move_arr = _extract_srv_snaps(rallies, srv_r, packed=p)
    t1 = np.where(has_c1, p.c_t[c1_ci], np.nan)
    c1_py = np.where(has_c1, p.c_py[c1_ci], np.nan)
    c1_az = np.where(has_c1, np.abs(p.c_pz[c1_ci]), np.nan)
    t2 = np.where(has_c2, p.c_t[c2_ci], np.nan)
    c2_az = np.where(has_c2, np.abs(p.c_pz[c2_ci]), np.nan)
    dt12 = t2 - t1
    x_disr = _build_disruption_features(
        is_vbr_arr, has_coord_arr, has_snap_arr, c1_dive_arr, c1_2dive_arr, rcv_move_arr,
        m_carom, m_ovp_blk, m_ovp_alv, m_c2_bmp,
        m_c2_2t_tip_s, m_c2_2t_att_s, m_c2_2t_dmp_s, m_c2_2t_off_ns,
        is_set_rcv_arr, m_c2s & (~t2_desig), m_c2s, c2_pow, m_c1_shk_vbr,
        dt12, c1_py, c1_az, c2_az, has_c1, has_c2,
    )
    is_clean_att_arr = (
        has_c1 & (~c1_is_set) & (~(is_vbr_arr & (c1_k == shk_id)))
        & (
            (m_c2s & t2_desig & (np.isfinite(c2_pow) & (c2_pow < C2_POW_HIGH)))
            | m_c2_2t_att_s | m_c2_2t_tip_s | m_c2_2t_dmp_s
        )
    )

    # Sparse matrix columns: [servers, opp_team, srv_mates excl. server, is_5v5, has_coord, is_vbr, opp_exp_z]
    s_is1 = (side == 1)[:, None]
    opp_pad = np.where(s_is1, p.tn_pad[srv_r], p.tp_pad[srv_r])
    opp_len = np.where(side == 1, p.tn_len_pad[srv_r], p.tp_len_pad[srv_r])
    own_pad = np.where(s_is1, p.tp_pad[srv_r], p.tn_pad[srv_r])
    own_len = np.where(side == 1, p.tp_len_pad[srv_r], p.tn_len_pad[srv_r])
    max_m = opp_pad.shape[1]
    sids = np.arange(max_m, dtype=np.int32)[None, :]
    opp_v = sids < opp_len[:, None]
    own_v = sids < own_len[:, None]
    is_sk = own_v & (own_pad == c0_pid[:, None])
    first_sk = is_sk & (np.cumsum(is_sk, axis=1) == 1)
    mat_v = own_v & (~first_sk)

    def _remap_pids(pids_used: np.ndarray) -> tuple[list[str], np.ndarray]:
        u = pa.unique_sorted(pids_used)
        u_sorted = sorted(u.tolist(), key=lambda pid: p.pid_keys[int(pid)])
        lut = np.full(n_pid, -1, dtype=np.int32)
        for i, pid in enumerate(u_sorted):
            lut[pid] = i
        return [p.pid_keys[int(pid)] for pid in u_sorted], lut

    all_servers, s_lut = _remap_pids(c0_pid)
    all_rcvs, r_lut = _remap_pids(opp_pad[opp_v]) if opp_v.any() else ([], np.full(n_pid, -1, dtype=np.int32))
    all_mates, m_lut = _remap_pids(own_pad[mat_v]) if mat_v.any() else ([], np.full(n_pid, -1, dtype=np.int32))
    n_srv, n_rcv, n_mat = len(all_servers), len(all_rcvs), len(all_mates)
    rcv_off = n_srv; mat_off = n_srv + n_rcv; m5_col = mat_off + n_mat
    hc_col = m5_col + 1; vbr_col = hc_col + 1; exp_col = vbr_col + 1; n_cols = exp_col + 1

    width = 1 + 2 * max_m
    cols_mat = np.full((n_ev, width), -1, dtype=np.int32)
    vals_mat = np.zeros((n_ev, width), dtype=np.float64)
    sk_arr = s_lut[c0_pid]
    cols_mat[:, 0] = sk_arr; vals_mat[:, 0] = 1.0
    opp_cols = cols_mat[:, 1:1 + max_m]; opp_vals = vals_mat[:, 1:1 + max_m]
    if opp_v.any():
        opp_cols[opp_v] = rcv_off + r_lut[opp_pad[opp_v]]
        opp_vals[opp_v] = np.broadcast_to((-1.0 / np.maximum(1, opp_len))[:, None], opp_v.shape)[opp_v]
    mat_cols = cols_mat[:, 1 + max_m:1 + 2 * max_m]; mat_vals = vals_mat[:, 1 + max_m:1 + 2 * max_m]
    if mat_v.any():
        mat_cnt = np.maximum(1, mat_v.sum(axis=1))
        mat_cols[mat_v] = mat_off + m_lut[own_pad[mat_v]]
        mat_vals[mat_v] = np.broadcast_to((1.0 / mat_cnt)[:, None], mat_v.shape)[mat_v]
    opp_exp_z = _compute_opp_exp_z(opp_cols, opp_vals, rcv_off, mat_off, n_rcv)
    c_dense = np.column_stack([
        is_5v5_arr.astype(np.float64),
        has_coord_arr.astype(np.float64),
        is_vbr_arr.astype(np.float64),
        opp_exp_z,
    ])
    valid_m = cols_mat >= 0
    rows_arr = np.repeat(np.arange(n_ev, dtype=np.int32), valid_m.sum(axis=1))
    x_sp = fast_ml.SparseMat(n_ev, m5_col, rows_arr, cols_mat[valid_m], vals_mat[valid_m])
    return (
        n_ev, srv_r.astype(np.int32), r_sess.astype(np.int32), folds, is_vbr_arr, has_coord_arr, has_snap_arr, y_won,
        m_alive, x_disr, is_clean_att_arr,
        all_servers, all_rcvs, all_mates, n_srv, n_rcv, n_mat, rcv_off, mat_off, m5_col, exp_col, n_cols,
        sk_arr, x_sp, c_dense, opp_cols, opp_vals, opp_exp_z,
        is_flt_arr, is_rec_arr, has_c1, is_ace_arr, is_err_arr,
        is_set_rcv_arr, has_t2_set_arr, is_nonset_t2_arr,
    )


def _fit_disruption_oof(
    x_sp: fast_ml.SparseMat,
    c_dense: np.ndarray,
    x_disr: np.ndarray,
    y_won: np.ndarray,
    m_alive: np.ndarray,
    folds: np.ndarray,
    n_folds: int,
    opp_cols: np.ndarray,
    opp_vals: np.ndarray,
    rcv_off: int,
    mat_off: int,
    exp_col: int,
    opp_exp_z: np.ndarray,
    pen: np.ndarray,
    n_workers: int,
) -> tuple[np.ndarray, fast_ml.SparseGram | None, dict[int, fast_ml.SparseGram]]:
    """Fit 5-fold session-grouped OOF c1+c2+spatial disruption oracle and return shared SparseGrams."""
    n_ev = int(y_won.size)
    n_cols = x_sp.shape[1] + c_dense.shape[1]
    v_dis = np.full(n_ev, float(y_won[m_alive].mean()) if m_alive.any() else 0.5, dtype=np.float64)
    opp_valid = (opp_cols >= rcv_off) & (opp_cols < mat_off)
    opp_idx_cl = np.where(opp_valid, opp_cols - rcv_off, 0)
    fold_va = {f: np.flatnonzero(folds == f) for f in range(n_folds) if (folds == f).any()}
    if not fold_va:
        return v_dis, None, {}

    with ThreadPoolExecutor(max_workers=n_workers) as ex:
        gfuts = {
            f: ex.submit(fast_ml.build_sparse_gram, x_sp.subset_rows(va), y_won[va], dense_cols=c_dense[va])
            for f, va in fold_va.items()
        }
        gstats = {f: fut.result() for f, fut in gfuts.items()}
        f_keys = sorted(gstats)
        g_full_y = fast_ml.merge_sparse_grams([gstats[f][0] for f in f_keys])
        xty_full_y = sum((gstats[f][1] for f in f_keys), np.zeros(n_cols, dtype=np.float64))
        ysum_full_y = float(sum(gstats[f][2] for f in f_keys))
        w_full_y, _ = fast_ml.ridge_solve_sparse_gram(g_full_y, xty_full_y, ysum_full_y, pen, True, None, 1e-5, 120)
        wfuts = {}
        for f, va in fold_va.items():
            if va.size >= n_ev:
                continue
            gvf, xvf, yvf = gstats[f]
            wfuts[f] = ex.submit(
                fast_ml.ridge_solve_sparse_gram, g_full_y, xty_full_y, ysum_full_y,
                pen, True, w_full_y, 1e-5, 100, gvf, xvf, yvf,
            )
        w_by_fold = {f: fut.result()[0] for f, fut in wfuts.items()}

    p_d = x_disr.shape[1]
    pen_m = np.eye(p_d + 2, dtype=np.float64) * DISR_RIDGE_LAM
    pen_m[0, 0] = 0.0
    for f, va in fold_va.items():
        tr_m = (folds != f) & m_alive
        va_m = (folds == f) & m_alive
        if not va_m.any() or not tr_m.any():
            continue
        if f in w_by_fold and opp_valid.any():
            rcv_w = w_by_fold[f][rcv_off:mat_off]
            opp_sos = (
                np.sum(np.where(opp_valid, (-opp_vals) * rcv_w[opp_idx_cl], 0.0), axis=1)
                - float(w_by_fold[f][exp_col]) * opp_exp_z
            )
        else:
            opp_sos = np.zeros(n_ev, dtype=np.float64)
        x_tr = np.column_stack([np.ones(int(tr_m.sum()), dtype=np.float64), x_disr[tr_m], opp_sos[tr_m]])
        y_tr = y_won[tr_m]
        b = np.linalg.solve(x_tr.T @ x_tr + pen_m, x_tr.T @ y_tr)
        if not np.all(np.isfinite(b)):
            raise ValueError(f"Non-finite disruption coefficients on fold {f}")
        b[-1] = 0.0
        b[0] += float(y_tr.mean()) - float((x_tr @ b).mean())
        v_dis[va_m] = np.clip(b[0] + x_disr[va_m] @ b[1:-1], 0.0, 1.0)
    return v_dis, g_full_y, {f: gstats[f][0] for f in f_keys}


def compute_serve_metrics(
    rallies: list[dict[str, Any]],
    sess_fold: dict[str, int],
    mmr_key_to_idx: dict[str, int],
    display_names: dict[str, str],
    vpm_map: dict[str, dict[str, Any]],
    p_rallies: Counter[str],
    p_names: dict[str, str],
    packed=None,
    trends_out: dict[str, list[int | float]] | None = None,
    diagnostics: bool = True,
    cached_diag: dict[str, Any] | None = None,
    warm_weights: dict[str, Any] | None = None,
    weights_out: dict[str, Any] | None = None,
    full_oof_diag: bool = False,
    radar_out: dict[str, Any] | None = None,
) -> tuple[list[list[Any]], dict[str, Any]]:
    """Compute equalized serve pressure (SP-Eff, SP-RAPM, Disr-RAPM, AceErr-RAPM)."""
    if not rallies and (packed is None or packed.n_r == 0):
        return [], {}

    n_folds = rm.N_FOLDS
    if packed is None:
        packed = pa.pack_rallies(rallies, include_spatial=False)
    desig_setters, desig_spikers = rf.find_designated_sets(packed)
    ext = _extract_serves_packed(packed, sess_fold, desig_setters, desig_spikers, n_folds, rallies)
    if ext is None:
        return [], {}
    (
        n_ev, ri_arr, sess_i_arr, folds, is_vbr_arr, has_coord_arr, has_snap_arr, y_won,
        m_alive, x_disr, is_clean_att_arr,
        all_servers, all_rcvs, all_mates, n_srv, n_rcv, n_mat, rcv_off, mat_off, m5_col, exp_col, n_cols,
        sk_arr, x_sp, c_dense, opp_cols, opp_vals, opp_exp_z,
        is_flt_arr, is_rec_arr, has_rcv_arr, is_ace_arr, is_err_arr,
        is_set_rcv_arr, has_t2_set_arr, is_nonset_t2_arr,
    ) = ext

    pen = np.full(n_cols, RAPM_ALPHA_COV, dtype=np.float64)
    pen[:n_srv] = RAPM_ALPHA_SRV
    pen[rcv_off:mat_off] = RAPM_ALPHA_RCV
    pen[mat_off:m5_col] = RAPM_ALPHA_MATE
    pen_ace_base = np.full(n_cols, RAPM_ALPHA_COV, dtype=np.float64)
    pen_ace_base[:n_srv] = RAPM_ALPHA_SRV
    pen_ace_base[rcv_off:mat_off] = ACE_ALPHA_RCV
    pen_ace_base[mat_off:m5_col] = ACE_ALPHA_MATE
    n_workers = max(1, min(4, os.cpu_count() or 4))

    # 1. Independent c1+c2+spatial+snapshot disruption oracle (FWL opp_sos controlled, OOF).
    v_dis, g_all_full, fold_grams = _fit_disruption_oof(
        x_sp, c_dense, x_disr, y_won, m_alive, folds, n_folds,
        opp_cols, opp_vals, rcv_off, mat_off, exp_col, opp_exp_z, pen, n_workers,
    )
    if g_all_full is None:
        g_all_full, _, _ = fast_ml.build_sparse_gram(x_sp, y_won, dense_cols=c_dense)
    d_res = np.zeros(n_ev, dtype=np.float64)
    _cohort_center_inplace(d_res, v_dis, m_alive, is_vbr_arr, has_coord_arr, has_snap_arr)

    # Pre-outcome cohort centering ONLY (never has_snap, which only fires on received serves).
    mu_y = float(y_won.mean()) if n_ev else 0.5
    err_wp = np.where(is_err_arr, -mu_y, 0.0)
    err_res = np.zeros(n_ev, dtype=np.float64)
    _cohort_center_inplace(err_res, err_wp, np.ones(n_ev, dtype=bool), is_vbr_arr, has_coord_arr)
    ae_wp = np.where(is_ace_arr, 1.0 - mu_y, np.where(is_err_arr, -mu_y, 0.0))
    ae_res = np.zeros(n_ev, dtype=np.float64)
    _cohort_center_inplace(ae_res, ae_wp, np.ones(n_ev, dtype=bool), is_vbr_arr, has_coord_arr)
    tot_res = ae_res + DISR_WEIGHT * d_res

    cnt_all = np.bincount(sk_arr, minlength=n_srv)
    cnt_alive = np.bincount(sk_arr[m_alive], minlength=n_srv)
    even_ral = (ri_arr & 1) == 0
    even_sess = (sess_i_arr & 1) == 0
    ks_r = np.flatnonzero(
        (np.bincount(sk_arr[even_ral], minlength=n_srv) >= 15)
        & (np.bincount(sk_arr[~even_ral], minlength=n_srv) >= 15)
    )
    ks_s = np.flatnonzero(
        (np.bincount(sk_arr[even_sess], minlength=n_srv) >= 15)
        & (np.bincount(sk_arr[~even_sess], minlength=n_srv) >= 15)
    )
    ks_ds = np.flatnonzero(
        (np.bincount(sk_arr[even_sess & m_alive], minlength=n_srv) >= 15)
        & (np.bincount(sk_arr[(~even_sess) & m_alive], minlength=n_srv) >= 15)
    )
    srv_diag_cache = cached_diag.get("srv_diag") if isinstance(cached_diag, dict) else None
    run_sess_sh = diagnostics or not isinstance(srv_diag_cache, dict)
    run_full_oof = bool(diagnostics and full_oof_diag)

    # 2. Pre-server lobby ace rate for Fisher-equalized server penalties (1-step ridge reusing g_all_full).
    y_ace_f = is_ace_arr.astype(np.float64)
    p_ace_bar = float(np.clip(y_ace_f.mean(), 1e-5, 1.0 - 1e-5)) if n_ev else ACE_REF_RATE
    fisher_bar = p_ace_bar * (1.0 - p_ace_bar)
    if n_cols > n_srv:
        pen_ns = pen_ace_base.copy()
        pen_ns[:n_srv] = 1e9
        xty_ace_all = _x_rmv(x_sp, c_dense, y_ace_f)
        w_ns_lin, b_ns_lin = fast_ml.ridge_solve_sparse_gram(
            g_all_full, xty_ace_all, float(y_ace_f.sum()), pen_ns, True, None, 1e-5, 80,
        )
        p_lobby = np.clip(_x_mv(x_sp, c_dense, w_ns_lin, m5_col) + b_ns_lin, 0.02, 0.50)
        ev_fisher = np.clip(p_lobby * (1.0 - p_lobby), ACE_FISHER_MIN, ACE_FISHER_MAX)
    else:
        ev_fisher = np.full(n_ev, fisher_bar, dtype=np.float64)

    def _ace_pen_for(mask: np.ndarray | None = None) -> np.ndarray:
        if mask is None:
            p_b = p_ace_bar; cm = cnt_all
            sf = np.bincount(sk_arr, weights=ev_fisher, minlength=n_srv) / np.maximum(1, cm)
        else:
            p_b = float(np.clip(y_ace_f[mask].mean(), 1e-5, 1.0 - 1e-5)) if mask.any() else p_ace_bar
            cm = np.bincount(sk_arr[mask], minlength=n_srv)
            sf = np.bincount(sk_arr[mask], weights=ev_fisher[mask], minlength=n_srv) / np.maximum(1, cm)
        fs = p_b * (1.0 - p_b)
        pl = pen_ace_base * fs
        pl[:n_srv] = RAPM_ALPHA_SRV * np.where(cm > 0, sf, fs)
        return pl

    # Warm-start vectors from previous build when available.
    wm_ace, bm_ace = _load_srv_warm((warm_weights or {}).get("srv_ace"), all_servers, all_rcvs, all_mates, n_cols, rcv_off, mat_off, m5_col)
    wm_err, _ = _load_srv_warm((warm_weights or {}).get("srv_err"), all_servers, all_rcvs, all_mates, n_cols, rcv_off, mat_off, m5_col)
    wm_dis, _ = _load_srv_warm((warm_weights or {}).get("srv_dis"), all_servers, all_rcvs, all_mates, n_cols, rcv_off, mat_off, m5_col)

    xty_err_full = _x_rmv(x_sp, c_dense, err_res)
    ys_err_full = float(err_res.sum())
    alive_idx = np.flatnonzero(m_alive)
    has_dis = bool(alive_idx.size > 0)

    def _build_g_idx(idx: np.ndarray, target: np.ndarray):
        return fast_ml.build_sparse_gram(x_sp.subset_rows(idx), target[idx], dense_cols=c_dense[idx])

    with ThreadPoolExecutor(max_workers=n_workers) as ex:
        # Full Ace IRLS + Full Err Ridge + Alive Disr Gram (in parallel chunks if no OOF)
        f_ace_full = ex.submit(
            _fit_ace_irls_gram, x_sp, c_dense, g_all_full, y_ace_f, _ace_pen_for(None),
            wm_ace, bm_ace, 6 if wm_ace is not None else 12, 5e-4, 1e-4,
        )
        f_err_full = ex.submit(
            fast_ml.ridge_solve_sparse_gram, g_all_full, xty_err_full, ys_err_full, pen, True, wm_err, 1e-6, 150,
        )
        dg_futs: dict[str, Any] = {}
        eg_futs: dict[str, Any] = {}
        if has_dis:
            if run_full_oof:
                for f in range(n_folds):
                    va_a = np.flatnonzero((folds == f) & m_alive)
                    if va_a.size:
                        dg_futs[f"f{f}"] = ex.submit(_build_g_idx, va_a, d_res)
            else:
                chunks = np.array_split(alive_idx, min(n_workers, max(1, alive_idx.size // 4000)))
                for ci, ch in enumerate(chunks):
                    if ch.size:
                        dg_futs[f"c{ci}"] = ex.submit(_build_g_idx, ch, d_res)
        if run_sess_sh and ks_s.size >= 5:
            eg_futs["se"] = ex.submit(_build_g_idx, np.flatnonzero(even_sess), err_res)
        if run_sess_sh and (ks_s.size >= 5 or ks_ds.size >= 5) and has_dis:
            dg_futs["se"] = ex.submit(_build_g_idx, np.flatnonzero(even_sess & m_alive), d_res)
        if run_full_oof and ks_r.size >= 5:
            eg_futs["re"] = ex.submit(_build_g_idx, np.flatnonzero(even_ral), err_res)
            if has_dis:
                dg_futs["re"] = ex.submit(_build_g_idx, np.flatnonzero(even_ral & m_alive), d_res)

        w_ace_full, b_ace_full = f_ace_full.result()
        w_err_full = f_err_full.result()[0]
        eg_stats = {k: fut.result() for k, fut in eg_futs.items()}
        dg_stats = {k: fut.result() for k, fut in dg_futs.items()}

        if has_dis:
            d_base_keys = [k for k in sorted(dg_stats) if k.startswith(("f", "c"))]
            g_dis_full = fast_ml.merge_sparse_grams([dg_stats[k][0] for k in d_base_keys])
            xty_dis_full = sum((dg_stats[k][1] for k in d_base_keys), np.zeros(n_cols, dtype=np.float64))
            ys_dis_full = float(sum(dg_stats[k][2] for k in d_base_keys))
            w_dis_full = fast_ml.ridge_solve_sparse_gram(
                g_dis_full, xty_dis_full, ys_dis_full, pen, True, wm_dis, 1e-6, 150,
            )[0]
        else:
            g_dis_full = xty_dis_full = None
            ys_dis_full = 0.0
            w_dis_full = np.zeros(n_cols, dtype=np.float64)

        ace_futs: dict[str, Any] = {}
        sfuts: dict[str, Any] = {}
        if run_sess_sh and ks_s.size >= 5 and "se" in eg_stats:
            gse, xse, yse = eg_stats["se"]
            se_idx = np.flatnonzero(even_sess); so_idx = np.flatnonzero(~even_sess)
            ace_futs["se"] = ex.submit(
                _fit_ace_irls_gram, x_sp.subset_rows(se_idx), c_dense[se_idx], gse, y_ace_f[se_idx],
                _ace_pen_for(even_sess), w_ace_full, b_ace_full, 4, 3e-3, 3e-4,
            )
            ace_futs["so"] = ex.submit(
                _fit_ace_irls_gram, x_sp.subset_rows(so_idx), c_dense[so_idx], g_all_full, y_ace_f[so_idx],
                _ace_pen_for(~even_sess), w_ace_full, b_ace_full, 4, 3e-3, 3e-4, gse,
            )
            sfuts["e_se"] = ex.submit(fast_ml.ridge_solve_sparse_gram, gse, xse, yse, pen, True, w_err_full, 1e-4, 80)
            sfuts["e_so"] = ex.submit(fast_ml.ridge_solve_sparse_gram, g_all_full, xty_err_full, ys_err_full, pen, True, w_err_full, 1e-4, 80, gse, xse, yse)
        if run_sess_sh and (ks_s.size >= 5 or ks_ds.size >= 5) and has_dis and "se" in dg_stats:
            gdse, xdse, ydse = dg_stats["se"]
            sfuts["d_se"] = ex.submit(fast_ml.ridge_solve_sparse_gram, gdse, xdse, ydse, pen, True, w_dis_full, 1e-4, 80)
            sfuts["d_so"] = ex.submit(fast_ml.ridge_solve_sparse_gram, g_dis_full, xty_dis_full, ys_dis_full, pen, True, w_dis_full, 1e-4, 80, gdse, xdse, ydse)
        fold_va_idx: dict[int, np.ndarray] = {}
        if run_full_oof:
            if ks_r.size >= 5 and "re" in eg_stats:
                gre, xre, yre = eg_stats["re"]
                re_idx = np.flatnonzero(even_ral); ro_idx = np.flatnonzero(~even_ral)
                ace_futs["re"] = ex.submit(
                    _fit_ace_irls_gram, x_sp.subset_rows(re_idx), c_dense[re_idx], gre, y_ace_f[re_idx],
                    _ace_pen_for(even_ral), w_ace_full, b_ace_full, 4, 3e-3, 3e-4,
                )
                ace_futs["ro"] = ex.submit(
                    _fit_ace_irls_gram, x_sp.subset_rows(ro_idx), c_dense[ro_idx], g_all_full, y_ace_f[ro_idx],
                    _ace_pen_for(~even_ral), w_ace_full, b_ace_full, 4, 3e-3, 3e-4, gre,
                )
                sfuts["e_re"] = ex.submit(fast_ml.ridge_solve_sparse_gram, gre, xre, yre, pen, True, w_err_full, 1e-4, 80)
                sfuts["e_ro"] = ex.submit(fast_ml.ridge_solve_sparse_gram, g_all_full, xty_err_full, ys_err_full, pen, True, w_err_full, 1e-4, 80, gre, xre, yre)
                if has_dis and "re" in dg_stats:
                    gdre, xdre, ydre = dg_stats["re"]
                    sfuts["d_re"] = ex.submit(fast_ml.ridge_solve_sparse_gram, gdre, xdre, ydre, pen, True, w_dis_full, 1e-4, 80)
                    sfuts["d_ro"] = ex.submit(fast_ml.ridge_solve_sparse_gram, g_dis_full, xty_dis_full, ys_dis_full, pen, True, w_dis_full, 1e-4, 80, gdre, xdre, ydre)
            for f in range(n_folds):
                va_i = np.flatnonzero(folds == f)
                if va_i.size and va_i.size < n_ev and f in fold_grams:
                    fold_va_idx[f] = va_i
                    tr_i = np.flatnonzero(folds != f)
                    gvf = fold_grams[f]
                    xve = _x_rmv(x_sp.subset_rows(va_i), c_dense[va_i], err_res[va_i])
                    yve = float(err_res[va_i].sum())
                    ace_futs[f"f{f}"] = ex.submit(
                        _fit_ace_irls_gram, x_sp.subset_rows(tr_i), c_dense[tr_i], g_all_full, y_ace_f[tr_i],
                        _ace_pen_for(folds != f), w_ace_full, b_ace_full, 4, 3e-3, 3e-4, gvf,
                    )
                    sfuts[f"e_f{f}"] = ex.submit(fast_ml.ridge_solve_sparse_gram, g_all_full, xty_err_full, ys_err_full, pen, True, w_err_full, 1e-4, 80, gvf, xve, yve)
                    if has_dis and f"f{f}" in dg_stats:
                        gvd, xvd, yvd = dg_stats[f"f{f}"]
                        sfuts[f"d_f{f}"] = ex.submit(fast_ml.ridge_solve_sparse_gram, g_dis_full, xty_dis_full, ys_dis_full, pen, True, w_dis_full, 1e-4, 80, gvd, xvd, yvd)
        ace_sol = {k: fut.result() for k, fut in ace_futs.items()}
        solved = {tk: fut.result() for tk, fut in sfuts.items()}

    if weights_out is not None:
        weights_out["srv_ace"] = _save_srv_warm(w_ace_full, b_ace_full, all_servers, all_rcvs, all_mates, rcv_off, mat_off, m5_col)
        weights_out["srv_err"] = _save_srv_warm(w_err_full, None, all_servers, all_rcvs, all_mates, rcv_off, mat_off, m5_col)
        weights_out["srv_dis"] = _save_srv_warm(w_dis_full, None, all_servers, all_rcvs, all_mates, rcv_off, mat_off, m5_col)

    def _center_srv(w_vec: np.ndarray, weights: np.ndarray) -> np.ndarray:
        s = w_vec[:n_srv]
        return s - float(np.dot(weights, s) / max(1, int(weights.sum())))

    def _ace_err_100(w_ace: np.ndarray, w_err: np.ndarray) -> np.ndarray:
        beta_c = _center_srv(w_ace, cnt_all)
        dp_ace = _sigmoid(ACE_LOGIT_REF + beta_c) - ACE_REF_RATE
        dp_ace -= float(np.dot(cnt_all, dp_ace) / max(1, int(cnt_all.sum())))
        return ((1.0 - mu_y) * dp_ace + _center_srv(w_err, cnt_all)) * 100.0

    ae_rapm_100 = _ace_err_100(w_ace_full, w_err_full)
    disr_rapm_100 = _center_srv(w_dis_full, cnt_alive) * 100.0 if has_dis else np.zeros(n_srv, dtype=np.float64)
    srv_rapm_100 = ae_rapm_100 + DISR_WEIGHT * disr_rapm_100

    cd = srv_diag_cache if isinstance(srv_diag_cache, dict) else {}
    rapm_ral_sb = cd.get("srv_rapm_sb")
    if run_full_oof and ks_r.size >= 5 and "re" in ace_sol:
        re_s = _ace_err_100(ace_sol["re"][0], solved["e_re"][0]) + (
            DISR_WEIGHT * _center_srv(solved["d_re"][0], cnt_alive) * 100.0 if "d_re" in solved else 0.0
        )
        ro_s = _ace_err_100(ace_sol["ro"][0], solved["e_ro"][0]) + (
            DISR_WEIGHT * _center_srv(solved["d_ro"][0], cnt_alive) * 100.0 if "d_ro" in solved else 0.0
        )
        res_r = _sb_corr(re_s[ks_r], ro_s[ks_r])
        rapm_ral_sb = round(res_r[1], 4) if res_r is not None else None
    rapm_sess_sb = cd.get("srv_rapm_sess_sb") if not run_sess_sh else None
    if run_sess_sh and ks_s.size >= 5 and "se" in ace_sol:
        se_s = _ace_err_100(ace_sol["se"][0], solved["e_se"][0]) + (
            DISR_WEIGHT * _center_srv(solved["d_se"][0], cnt_alive) * 100.0 if "d_se" in solved else 0.0
        )
        so_s = _ace_err_100(ace_sol["so"][0], solved["e_so"][0]) + (
            DISR_WEIGHT * _center_srv(solved["d_so"][0], cnt_alive) * 100.0 if "d_so" in solved else 0.0
        )
        res_s = _sb_corr(se_s[ks_s], so_s[ks_s])
        rapm_sess_sb = round(res_s[1], 4) if res_s is not None else None
    disr_sess_sb = cd.get("disr_rapm_sess_sb") if not run_sess_sh else None
    if run_sess_sh and ks_ds.size >= 5 and "d_se" in solved:
        res_ds = _sb_corr(solved["d_se"][0][ks_ds], solved["d_so"][0][ks_ds])
        disr_sess_sb = round(res_ds[1], 4) if res_ds is not None else None

    oof_r_won = cd.get("srv_oof_r_won", 0.0)
    oof_res_c = cd.get("srv_oof_res_coord", 0.0)
    oof_res_nc = cd.get("srv_oof_res_nocoord", 0.0)
    oof_res_snap = cd.get("srv_oof_res_snap", 0.0)
    oof_res_nosnap = cd.get("srv_oof_res_nosnap", 0.0)
    if run_full_oof and fold_va_idx:
        oof_srv = np.zeros(n_ev, dtype=np.float64)
        oof_ace_res = np.zeros(n_ev, dtype=np.float64)
        oof_err_res = np.zeros(n_ev, dtype=np.float64)
        oof_dis_res = np.zeros(n_ev, dtype=np.float64)
        c2d, v2d = x_sp.col2d, x_sp.val2d
        w_pad = np.empty(m5_col + 1, dtype=np.float64); w_pad[m5_col] = 0.0
        for f, va_idx in fold_va_idx.items():
            w_af, b_af = ace_sol[f"f{f}"]
            w_ef, b_ef = solved[f"e_f{f}"]
            if f"d_f{f}" in solved:
                w_df, b_df = solved[f"d_f{f}"]
                dis_f_100 = _center_srv(w_df, cnt_alive) * 100.0
            else:
                w_df, b_df = np.zeros(n_cols, dtype=np.float64), 0.0
                dis_f_100 = np.zeros(n_srv, dtype=np.float64)
            srv_f = _ace_err_100(w_af, w_ef) + DISR_WEIGHT * dis_f_100
            oof_srv[va_idx] = srv_f[sk_arr[va_idx]]
            w_pad[:m5_col] = w_af[:m5_col]
            z_af = np.einsum("ij,ij->i", w_pad[c2d[va_idx]], v2d[va_idx]) + c_dense[va_idx] @ w_af[m5_col:] + b_af
            oof_ace_res[va_idx] = (1.0 - mu_y) * (y_ace_f[va_idx] - _sigmoid(z_af))
            w_pad[:m5_col] = w_ef[:m5_col]
            z_ef = np.einsum("ij,ij->i", w_pad[c2d[va_idx]], v2d[va_idx]) + c_dense[va_idx] @ w_ef[m5_col:] + b_ef
            oof_err_res[va_idx] = err_res[va_idx] - z_ef
            va_a = va_idx[m_alive[va_idx]]
            if va_a.size and f"d_f{f}" in solved:
                w_pad[:m5_col] = w_df[:m5_col]
                z_df = np.einsum("ij,ij->i", w_pad[c2d[va_a]], v2d[va_a]) + c_dense[va_a] @ w_df[m5_col:] + b_df
                oof_dis_res[va_a] = d_res[va_a] - z_df
        oof_resid = oof_ace_res + oof_err_res + DISR_WEIGHT * oof_dis_res
        oof_res_c = round(100.0 * float(oof_resid[has_coord_arr].mean()), 3) if has_coord_arr.any() else 0.0
        oof_res_nc = round(100.0 * float(oof_resid[~has_coord_arr].mean()), 3) if (~has_coord_arr).any() else 0.0
        m_snap_a = m_alive & has_snap_arr
        m_nosnap_a = m_alive & (~has_snap_arr)
        oof_res_snap = round(100.0 * float(oof_dis_res[m_snap_a].mean()), 3) if m_snap_a.any() else 0.0
        oof_res_nosnap = round(100.0 * float(oof_dis_res[m_nosnap_a].mean()), 3) if m_nosnap_a.any() else 0.0
        oof_r_won = round(float(np.corrcoef(oof_srv, y_won)[0, 1]), 4) if float(np.std(oof_srv)) > 1e-12 else 0.0

    # Receiving-team strength faced (SP-RAPM scale, positive = tougher receivers).
    ace_slope = (1.0 - mu_y) * ACE_REF_RATE * (1.0 - ACE_REF_RATE)
    rcv_def_100 = (
        ace_slope * w_ace_full[rcv_off:mat_off]
        + w_err_full[rcv_off:mat_off]
        + DISR_WEIGHT * w_dis_full[rcv_off:mat_off]
    ) * 100.0
    exp_def_100 = -(
        ace_slope * float(w_ace_full[exp_col])
        + float(w_err_full[exp_col])
        + DISR_WEIGHT * float(w_dis_full[exp_col])
    ) * 100.0
    opp_valid = (opp_cols >= rcv_off) & (opp_cols < mat_off)
    if opp_valid.any():
        opp_sos_ev = (
            np.sum(np.where(opp_valid, (-opp_vals) * rcv_def_100[np.where(opp_valid, opp_cols - rcv_off, 0)], 0.0), axis=1)
            + exp_def_100 * opp_exp_z
        )
        opp_sos_ev -= float(opp_sos_ev.mean())
    else:
        opp_sos_ev = np.zeros(n_ev, dtype=np.float64)

    sum_d_s = np.bincount(sk_arr, weights=tot_res, minlength=n_srv)
    flt_n_s = np.bincount(sk_arr[is_flt_arr], minlength=n_srv)
    flt_d_s = np.bincount(sk_arr[is_flt_arr], weights=tot_res[is_flt_arr], minlength=n_srv)
    jmp_m = ~is_flt_arr
    jmp_n_s = np.bincount(sk_arr[jmp_m], minlength=n_srv)
    jmp_d_s = np.bincount(sk_arr[jmp_m], weights=tot_res[jmp_m], minlength=n_srv)
    rec_n_s = np.bincount(sk_arr[is_rec_arr], minlength=n_srv)
    rec_d_s = np.bincount(sk_arr[is_rec_arr], weights=tot_res[is_rec_arr], minlength=n_srv)
    rcv_s = np.bincount(sk_arr[has_rcv_arr], minlength=n_srv)
    clean_s = np.bincount(sk_arr[is_clean_att_arr], minlength=n_srv)
    set_rcv_s = np.bincount(sk_arr[is_set_rcv_arr], minlength=n_srv)
    t2_set_s = np.bincount(sk_arr[has_t2_set_arr], minlength=n_srv)
    nonset_t2_s = np.bincount(sk_arr[is_nonset_t2_arr], minlength=n_srv)
    ace_s = np.bincount(sk_arr[is_ace_arr], minlength=n_srv)
    err_s = np.bincount(sk_arr[is_err_arr], minlength=n_srv)
    opp_sos_s = np.bincount(sk_arr, weights=opp_sos_ev, minlength=n_srv)

    srv_items = []
    for si, k in enumerate(all_servers):
        nn = int(cnt_all[si])
        if nn < 20 or p_rallies[k] == 0:
            continue
        vr = vpm_map.get(k, {})
        nr = int(p_rallies[k])
        sum_d = float(sum_d_s[si])
        jmp_n, flt_n = int(jmp_n_s[si]), int(flt_n_s[si])
        rec_n, rcv_n = int(rec_n_s[si]), int(rcv_s[si])
        t2_n = int(t2_set_s[si])
        sp_raw = 100.0 * sum_d / nn
        sp_vpm = 100.0 * sum_d / (nr + SPEC_VPM_SHRINK)
        sp_rapm = float(srv_rapm_100[si])
        disr_rapm = float(disr_rapm_100[si]) if int(cnt_alive[si]) >= 10 else None
        ae_rapm = float(ae_rapm_100[si])
        qual = bool(nr >= SRV_QUAL_MIN_RALLIES and nn >= SRV_QUAL_MIN_N)
        rec_eff = (100.0 * float(rec_d_s[si]) / (rec_n + SRV_EFF_SHRINK)) if rec_n >= 5 else None
        jmp_eff = (100.0 * float(jmp_d_s[si]) / (jmp_n + 25.0)) if jmp_n >= 5 else None
        flt_eff = (100.0 * float(flt_d_s[si]) / (flt_n + 25.0)) if flt_n >= 5 else None
        set_rcv_pct = (100.0 * int(set_rcv_s[si]) / rcv_n) if rcv_n else None
        nonset_t2_pct = (100.0 * int(nonset_t2_s[si]) / t2_n) if t2_n else None
        opp_sos = float(opp_sos_s[si]) / nn
        nm = vr.get("name") or display_names.get(k) or p_names.get(k) or (
            f"Player …{k[-4:]}" if k.startswith("SID::") else k.split("::", 1)[-1]
        )
        srv_items.append((
            qual, sp_rapm,
            [
                nm, rm._short_id(k), mmr_key_to_idx.get(k, -1), int(qual), nr,
                nn, jmp_n, flt_n,
                round(sum_d, 4), rm._clean_num(sp_raw, 2), rm._clean_num(sp_vpm, 2),
                rm._clean_num(100.0 * int(ace_s[si]) / nn, 1), rm._clean_num(100.0 * int(err_s[si]) / nn, 1),
                rm._clean_num(100.0 * int(clean_s[si]) / rcv_n, 1) if rcv_n else None,
                rm._clean_num(100.0 * flt_n / nn, 1), rm._clean_num(vr.get("vpm"), 2),
                rm._clean_num(rec_eff, 2), rec_n,
                rm._clean_num(jmp_eff, 2), rm._clean_num(flt_eff, 2),
                rm._clean_num(sp_rapm, 2),
                rm._clean_num(set_rcv_pct, 1),
                rm._clean_num(nonset_t2_pct, 1),
                rm._clean_num(opp_sos, 2),
                rm._clean_num(disr_rapm, 2),
                rm._clean_num(ae_rapm, 2),
            ],
        ))

    srv_items.sort(key=lambda x: (not x[0], -x[1]))
    if trends_out is not None:
        import role_trends as rt
        t14_cut, _, _ = rt.window_bounds(rallies, packed)
        r_ts_arr = packed.r_ts[ri_arr] if packed is not None else np.fromiter((float(rallies[int(i)]["ts"]) for i in ri_arr), dtype=np.float64, count=n_ev)
        trends_out.update(rt.pack_by_pid(
            all_servers, sk_arr, r_ts_arr >= t14_cut,
            (tot_res,), (is_ace_arr, is_err_arr, has_rcv_arr, is_clean_att_arr),
        ))
    if radar_out is not None:
        radar_out["srv"] = (ri_arr, tot_res, has_rcv_arr, is_clean_att_arr, is_err_arr)
    srv_meta = {
        "srv_events_human": n_ev, "srv_snap_events": int(has_snap_arr.sum()),
        "srv_sigma": round(float(np.std(tot_res)) * 100.0, 2) if n_ev else 25.0,
        "srv_qual_n": sum(1 for x in srv_items if x[0]),
        "srv_sb": _split_half_raw(sk_arr, even_ral, tot_res, n_srv, 15),
        "srv_sess_sb": _split_half_raw(sk_arr, even_sess, tot_res, n_srv, 15),
        "srv_rapm_sb": rapm_ral_sb, "srv_rapm_sess_sb": rapm_sess_sb, "disr_rapm_sess_sb": disr_sess_sb,
        "srv_disr_weight": DISR_WEIGHT, "srv_ace_ref_rate": ACE_REF_RATE,
        "srv_oof_r_won": oof_r_won, "srv_oof_res_coord": oof_res_c, "srv_oof_res_nocoord": oof_res_nc,
        "srv_oof_res_snap": oof_res_snap, "srv_oof_res_nosnap": oof_res_nosnap,
    }
    return [x[2] for x in srv_items], srv_meta
