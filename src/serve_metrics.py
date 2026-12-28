"""Independent Rao-Blackwellized serve-pressure metrics (RB-SR-Eq) and Serve-RAPM (M2).

Strictly independent of Libero's `pass_grade_dv` so serve grading never inherits
setter-error or block-neutralization adjustments meant for receivers.
Pure Python + NumPy + `fast_ml.py` (zero scipy/sklearn).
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
RB_PRIOR_M = 15.0

RAPM_ALPHA_SRV = 180.0
RAPM_ALPHA_RCV = 60.0
RAPM_ALPHA_MATE = 250.0
RAPM_ALPHA_COV = 5.0

TERM_RB_VALS: dict[str, float] = {
    "TERM_ACE": 1.0,
    "TERM_ERR": 0.0,
    "RCV_ERR_SHANK": 1.0,
    "RCV_DIRECT_WIN": 0.0,
    "RCV_SET_ERR": 1.0,
    "RCV_SET_WIN": 0.0,
}

G3_RB_GRADES = frozenset({
    "RCV_G3_DISR_SET",
    "RCV_G3_CLEAN_SET",
    "RCV_G3_2T_NONSET",
    "RCV_G3_2T_SETTER",
})


def _classify_serve_rb(
    cs: list[dict[str, Any]],
    side: int,
    won: int,
    sess: str,
    desig_setters: set[tuple[str, str]],
    desig_spikers: set[tuple[str, str]],
) -> tuple[str, bool, bool, bool, bool, bool, bool, bool]:
    """Classify a serve rally into an independent RB-SR-Eq grade and box flags.

    Returns (rb_g, has_rcv, is_ace, is_err, is_g3, is_set_rcv, has_t2_set, is_nonset_t2).
    """
    L = len(cs)
    c1 = cs[1] if L >= 2 and cs[1]["side"] != side and cs[1]["kind"] != "block" else None
    c2 = cs[2] if (c1 is not None and L >= 3 and cs[2]["side"] == -side) else None

    c1_role = "NONE"
    if c1 is not None:
        rk = c1.get("key")
        if not rk or rk.startswith("CPU::"):
            c1_role = "CPU"
        elif (sess, rk) in desig_setters:
            c1_role = "SETTER"
        elif (sess, rk) in desig_spikers:
            c1_role = "SPIKER"
        else:
            c1_role = "LIBERO"
    t2_desig = bool(c2 is not None and (sess, c2.get("key")) in desig_setters)

    if L == 1 or c1 is None:
        # Includes same-side carom serve fouls (0% win) and rare net anomalies.
        rb_g = "TERM_ACE" if won else "TERM_ERR"
    elif L == 2:
        rb_g = "RCV_ERR_SHANK" if won else "RCV_DIRECT_WIN"
    elif c1["kind"] == "carom":
        rb_g = "RCV_CAROM_ALIVE"
    elif cs[2]["side"] == side:
        rb_g = "RCV_BLK_CONTEST" if cs[2]["kind"] == "block" else "RCV_OVERPASS_ALIVE"
    else:
        c2k = c2["kind"]
        if c2k == "set":
            if L == 3:
                rb_g = "RCV_SET_ERR" if won else "RCV_SET_WIN"
            elif cs[3]["side"] != -side:
                rb_g = "RCV_T2_OVERPASS"
            else:
                c3k = cs[3]["kind"]
                if c3k in ("attack", "dump"):
                    rb_g = "RCV_G3_DISR_SET" if (c1_role == "SETTER" or not t2_desig) else "RCV_G3_CLEAN_SET"
                elif c3k == "tip":
                    rb_g = "RCV_G2_TIP_DISR" if (c1_role == "SETTER" or not t2_desig) else "RCV_G2_TIP_CLEAN"
                else:
                    rb_g = "RCV_G1_OOS"
        elif c2k in ("attack", "dump"):
            rb_g = "RCV_G3_2T_NONSET" if (c1_role == "SETTER" or not t2_desig) else "RCV_G3_2T_SETTER"
        elif c2k == "tip":
            rb_g = "RCV_G2_TIP_DISR" if c1_role == "SETTER" else "RCV_G2_TIP_CLEAN"
        else:
            rb_g = "RCV_G1_OOS"

    has_rcv = c1 is not None
    is_nt_ace = L == 1 and won == 1
    is_tch_ace = has_rcv and L == 2 and won == 1 and cs[1]["kind"] in pa.SERVE_FAILED_RETURN_KINDS
    is_err = (L == 1 and won == 0) or (L >= 2 and c1 is None and won == 0)
    is_g3 = rb_g in G3_RB_GRADES
    is_set_rcv = has_rcv and (c1_role == "SETTER")
    has_t2_set = has_rcv and c2 is not None and c2["kind"] == "set"
    is_nonset_t2 = has_t2_set and (not t2_desig)
    return rb_g, has_rcv, (is_nt_ace or is_tch_ace), is_err, is_g3, is_set_rcv, has_t2_set, is_nonset_t2


def _solve_weighted_ridge_pcg(
    x_mat: fast_ml.SparseMat,
    y: np.ndarray,
    pen: np.ndarray,
    tol: float = 1e-7,
    max_iter: int = 250,
) -> tuple[np.ndarray, float]:
    n_rows, n_cols = x_mat.shape
    y_arr = np.asarray(y, dtype=np.float64)
    if n_rows == 0 or n_cols == 0:
        return np.zeros(n_cols, dtype=np.float64), float(np.mean(y_arr)) if n_rows else 0.0
    ym = float(y_arr.mean())
    yc = y_arr - ym
    xm = x_mat.col_means()
    rhs = x_mat.rmatvec(yc)
    rhs_norm = float(np.dot(rhs, rhs))
    if rhs_norm <= 1e-30:
        return np.zeros(n_cols, dtype=np.float64), ym
    diag = x_mat.col_sq_sums() + pen - n_rows * (xm * xm)
    inv_d = 1.0 / np.maximum(diag, 1e-12)

    def _mv(p: np.ndarray) -> np.ndarray:
        xp = x_mat.matvec(p)
        xp -= float(xp.mean())
        return x_mat.rmatvec(xp) + pen * p

    w = fast_ml._pcg_solve(_mv, inv_d, rhs, stop_sq=(tol * tol) * rhs_norm, max_iter=max_iter)
    if not np.all(np.isfinite(w)):
        raise ValueError("Non-finite coefficients produced by serve ridge solve")
    inter = ym - float(np.dot(xm, w))
    return w, inter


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


_RB_NAMES = (
    "TERM_ACE", "TERM_ERR", "RCV_ERR_SHANK", "RCV_DIRECT_WIN", "RCV_CAROM_ALIVE",
    "RCV_BLK_CONTEST", "RCV_OVERPASS_ALIVE", "RCV_SET_ERR", "RCV_SET_WIN", "RCV_T2_OVERPASS",
    "RCV_G3_DISR_SET", "RCV_G3_CLEAN_SET", "RCV_G2_TIP_DISR", "RCV_G2_TIP_CLEAN",
    "RCV_G1_OOS", "RCV_G3_2T_NONSET", "RCV_G3_2T_SETTER",
)
_RB_ID = {g: i for i, g in enumerate(_RB_NAMES)}
_RB_TERM_MASK = np.array([g in TERM_RB_VALS for g in _RB_NAMES], dtype=bool)
_RB_TERM_VALS = np.array([TERM_RB_VALS.get(g, 0.5) for g in _RB_NAMES], dtype=np.float64)
_RB_G3_MASK = np.array([g in G3_RB_GRADES for g in _RB_NAMES], dtype=bool)


def _extract_serves_packed(p, sess_fold, desig_setters, desig_spikers, n_folds: int):
    """Vectorized serve extraction + RB-SR-Eq classification + sparse M2 matrix over PackedRallies."""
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

    set_mat, _ = rf._designation_matrices(p, desig_setters, desig_spikers)
    k2i = p.kind_to_id
    blk_id = k2i.get("block", -1); car_id = k2i.get("carom", -1); set_id = k2i.get("set", -1)
    att_id = k2i.get("attack", -1); dmp_id = k2i.get("dump", -1); tip_id = k2i.get("tip", -1)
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

    c2_ci = np.minimum(c0 + 2, n_c - 1)
    has_c2 = has_c1 & (L >= 3) & (p.c_side[c2_ci] == -side)
    c2_pid = np.where(has_c2, p.c_pid[c2_ci], -1)
    c2_hum = has_c2 & (c2_pid >= 0) & pid_hum[np.clip(c2_pid, 0, max(n_pid - 1, 0))]
    t2_desig = c2_hum & set_mat[r_sess, np.clip(c2_pid, 0, max(n_pid - 1, 0))]
    c2k = p.c_kind[c2_ci]
    c3_ci = np.minimum(c0 + 3, n_c - 1)
    c3_same = (L >= 4) & (p.c_side[c3_ci] == -side)
    c3k = p.c_kind[c3_ci]
    disr = c1_is_set | (~t2_desig)

    rb = np.full(n_ev, _RB_ID["RCV_G1_OOS"], dtype=np.int32)
    m_c2 = has_c2 & (p.c_kind[c1_ci] != car_id)
    # c2k == tip / attack|dump / set
    rb[m_c2 & (c2k == tip_id)] = np.where(c1_is_set[m_c2 & (c2k == tip_id)], _RB_ID["RCV_G2_TIP_DISR"], _RB_ID["RCV_G2_TIP_CLEAN"])
    m_c2_ad = m_c2 & ((c2k == att_id) | (c2k == dmp_id))
    rb[m_c2_ad] = np.where(disr[m_c2_ad], _RB_ID["RCV_G3_2T_NONSET"], _RB_ID["RCV_G3_2T_SETTER"])
    m_c2_set = m_c2 & (c2k == set_id)
    rb[m_c2_set & (L == 3)] = np.where(won[m_c2_set & (L == 3)], _RB_ID["RCV_SET_ERR"], _RB_ID["RCV_SET_WIN"])
    rb[m_c2_set & (L >= 4) & (~c3_same)] = _RB_ID["RCV_T2_OVERPASS"]
    m_c3 = m_c2_set & c3_same
    m_c3_ad = m_c3 & ((c3k == att_id) | (c3k == dmp_id))
    rb[m_c3_ad] = np.where(disr[m_c3_ad], _RB_ID["RCV_G3_DISR_SET"], _RB_ID["RCV_G3_CLEAN_SET"])
    m_c3_tip = m_c3 & (c3k == tip_id)
    rb[m_c3_tip] = np.where(disr[m_c3_tip], _RB_ID["RCV_G2_TIP_DISR"], _RB_ID["RCV_G2_TIP_CLEAN"])
    # overpasses / carom / L==2 / L==1|no_c1
    m_ovp = has_c1 & (L >= 3) & (p.c_kind[c1_ci] != car_id) & (~has_c2)
    rb[m_ovp] = np.where(c2k[m_ovp] == blk_id, _RB_ID["RCV_BLK_CONTEST"], _RB_ID["RCV_OVERPASS_ALIVE"])
    rb[has_c1 & (L >= 3) & (p.c_kind[c1_ci] == car_id)] = _RB_ID["RCV_CAROM_ALIVE"]
    m_l2 = has_c1 & (L == 2)
    rb[m_l2] = np.where(won[m_l2], _RB_ID["RCV_ERR_SHANK"], _RB_ID["RCV_DIRECT_WIN"])
    m_term = (L == 1) | (~has_c1)
    rb[m_term] = np.where(won[m_term], _RB_ID["TERM_ACE"], _RB_ID["TERM_ERR"])

    is_ace_arr = ((L == 1) & won) | (has_c1 & (L == 2) & won & srv_failed_k[p.c_kind[c1_ci]])
    is_err_arr = (~won) & m_term
    is_g3_arr = has_c1 & _RB_G3_MASK[rb]
    is_set_rcv_arr = has_c1 & c1_is_set
    has_t2_set_arr = has_c2 & (c2k == set_id)
    is_nonset_t2_arr = has_t2_set_arr & (~t2_desig)

    # Sparse matrix columns: [servers, opp_team, srv_mates excl. server, is_5v5, has_coord]
    s_is1 = (side == 1)[:, None]
    opp_pad = np.where(s_is1, p.tn_pad[srv_r], p.tp_pad[srv_r])
    opp_len = np.where(side == 1, p.tn_len_pad[srv_r], p.tp_len_pad[srv_r])
    own_pad = np.where(s_is1, p.tp_pad[srv_r], p.tn_pad[srv_r])
    own_len = np.where(side == 1, p.tp_len_pad[srv_r], p.tn_len_pad[srv_r])
    max_m = opp_pad.shape[1]
    sids = np.arange(max_m, dtype=np.int32)[None, :]
    opp_v = sids < opp_len[:, None]
    own_v = sids < own_len[:, None]
    # Remove first occurrence of server pid from own_pad (matches list.remove(sk))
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
    rcv_off = n_srv; mat_off = n_srv + n_rcv; m5_col = mat_off + n_mat; hc_col = m5_col + 1; n_cols = hc_col + 1

    width = 1 + 2 * max_m + 2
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
    cols_mat[is_5v5_arr, -2] = m5_col; vals_mat[is_5v5_arr, -2] = 1.0
    cols_mat[has_coord_arr, -1] = hc_col; vals_mat[has_coord_arr, -1] = 1.0
    valid_m = cols_mat >= 0
    rows_arr = np.repeat(np.arange(n_ev, dtype=np.int32), valid_m.sum(axis=1))
    x_full = fast_ml.SparseMat(n_ev, n_cols, rows_arr, cols_mat[valid_m], vals_mat[valid_m])
    return (
        n_ev, srv_r.astype(np.int32), r_sess.astype(np.int32), folds, has_coord_arr, y_won,
        rb, len(_RB_NAMES), _RB_TERM_MASK, _RB_TERM_VALS,
        all_servers, n_srv, n_rcv, n_mat, rcv_off, mat_off, m5_col, n_cols,
        sk_arr, x_full, opp_cols, opp_vals,
        is_flt_arr, is_rec_arr, has_c1, is_ace_arr, is_err_arr, is_g3_arr,
        is_set_rcv_arr, has_t2_set_arr, is_nonset_t2_arr,
    )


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
) -> tuple[list[list[Any]], dict[str, Any]]:
    """Compute RB-SR-Eq SP-Eff and M2 Serve-RAPM (opp + teammate + coord adjusted)."""
    if not rallies:
        return [], {}

    n_folds = rm.N_FOLDS
    if packed is not None:
        desig_setters, desig_spikers = rf.find_designated_sets(packed)
        ext = _extract_serves_packed(packed, sess_fold, desig_setters, desig_spikers, n_folds)
        if ext is None:
            return [], {}
        (
            n_ev, ri_arr, sess_i_arr, folds, has_coord_arr, y_won,
            rb_id_arr, n_rb, term_mask, term_vals,
            all_servers, n_srv, n_rcv, n_mat, rcv_off, mat_off, m5_col, n_cols,
            sk_arr, x_full, opp_cols, opp_vals,
            is_flt_arr, is_rec_arr, has_rcv_arr, is_ace_arr, is_err_arr, is_g3_arr,
            is_set_rcv_arr, has_t2_set_arr, is_nonset_t2_arr,
        ) = ext
    else:
        human_keys = rm._collect_human_keys(rallies)
        desig_setters, desig_spikers, _ = rm._find_designated_role_sessions(rallies, human_keys)
        rec_cutoff = max(float(r["ts"]) for r in rallies) - RECENT_WINDOW_DAYS * 86400.0
        sessions = sorted({r["session"] for r in rallies})
        sess_idx_map = {s: i for i, s in enumerate(sessions)}
        evs: list[tuple] = []
        for ri, r in enumerate(rallies):
            cs = r.get("contacts") or []
            if not cs or cs[0].get("kind") != "serve":
                continue
            c0 = cs[0]; sk = c0.get("key")
            if not sk or sk.startswith("CPU::"):
                continue
            side = int(c0["side"]); won = 1 if side == int(r["winner_side"]) else 0
            sess = r["session"]; fold = int(sess_fold.get(sess, 0)) % n_folds
            mode = r.get("mode", "4v4"); is_5v5 = mode == "5v5"
            opp_team = pa._pad_team(r["team_neg"] if side == 1 else r["team_pos"], mode)
            srv_mates = list(pa._pad_team(r["team_pos"] if side == 1 else r["team_neg"], mode))
            if sk in srv_mates:
                srv_mates.remove(sk)
            has_coord = isinstance(c0.get("p"), (list, tuple)) and isinstance(c0.get("d"), (list, tuple))
            rb_g, has_rcv, is_ace, is_err, is_g3, is_set_rcv, has_t2_set, is_nonset_t2 = _classify_serve_rb(
                cs, side, won, sess, desig_setters, desig_spikers
            )
            evs.append((
                ri, sess_idx_map[sess], fold, sk, opp_team, srv_mates, is_5v5, has_coord,
                bool(c0.get("is_float")), float(r["ts"]) >= rec_cutoff, won, rb_g,
                has_rcv, is_ace, is_err, is_g3, is_set_rcv, has_t2_set, is_nonset_t2,
            ))
        if not evs:
            return [], {}
        n_ev = len(evs)
        ri_arr = np.array([e[0] for e in evs], dtype=np.int32)
        sess_i_arr = np.array([e[1] for e in evs], dtype=np.int32)
        folds = np.array([e[2] for e in evs], dtype=np.int32)
        has_coord_arr = np.array([e[7] for e in evs], dtype=bool)
        y_won = np.array([e[10] for e in evs], dtype=np.float64)
        rb_names = sorted({e[11] for e in evs})
        rb_to_id = {g: idx for idx, g in enumerate(rb_names)}
        n_rb = len(rb_names)
        rb_id_arr = np.array([rb_to_id[e[11]] for e in evs], dtype=np.int32)
        term_mask = np.array([g in TERM_RB_VALS for g in rb_names], dtype=bool)
        term_vals = np.array([TERM_RB_VALS.get(g, 0.5) for g in rb_names], dtype=np.float64)
        all_servers = sorted({e[3] for e in evs}); s2i = {k: i for i, k in enumerate(all_servers)}; n_srv = len(all_servers)
        all_rcvs = sorted({p for e in evs for p in e[4]}); r2i = {k: i for i, k in enumerate(all_rcvs)}; n_rcv = len(all_rcvs)
        all_mates = sorted({p for e in evs for p in e[5]}); m2i = {k: i for i, k in enumerate(all_mates)}; n_mat = len(all_mates)
        rcv_off = n_srv; mat_off = n_srv + n_rcv; m5_col = mat_off + n_mat; hc_col = m5_col + 1; n_cols = hc_col + 1
        max_r = max((len(e[4]) for e in evs), default=0); max_m = max((len(e[5]) for e in evs), default=0)
        width = 1 + max_r + max_m + 2
        cols_mat = np.full((n_ev, width), -1, dtype=np.int32); vals_mat = np.zeros((n_ev, width), dtype=np.float64)
        sk_arr = np.array([s2i[e[3]] for e in evs], dtype=np.int32)
        cols_mat[:, 0] = sk_arr; vals_mat[:, 0] = 1.0
        m5_pos = 1 + max_r + max_m
        cols_mat[np.array([e[6] for e in evs], dtype=bool), m5_pos] = m5_col
        vals_mat[np.array([e[6] for e in evs], dtype=bool), m5_pos] = 1.0
        cols_mat[has_coord_arr, m5_pos + 1] = hc_col; vals_mat[has_coord_arr, m5_pos + 1] = 1.0
        opp_cols = cols_mat[:, 1:1 + max_r]; opp_vals = vals_mat[:, 1:1 + max_r]
        mat_cols = cols_mat[:, 1 + max_r:1 + max_r + max_m]; mat_vals = vals_mat[:, 1 + max_r:1 + max_r + max_m]
        for i, e in enumerate(evs):
            opp_t = e[4]; nr_i = len(opp_t)
            if nr_i:
                inv_r = -1.0 / nr_i
                for j, rp in enumerate(opp_t):
                    opp_cols[i, j] = rcv_off + r2i[rp]; opp_vals[i, j] = inv_r
            srv_m = e[5]; nm_i = len(srv_m)
            if nm_i:
                inv_m = 1.0 / nm_i
                for j, mp in enumerate(srv_m):
                    mat_cols[i, j] = mat_off + m2i[mp]; mat_vals[i, j] = inv_m
        valid_m = cols_mat >= 0
        rows_arr = np.repeat(np.arange(n_ev, dtype=np.int32), valid_m.sum(axis=1))
        x_full = fast_ml.SparseMat(n_ev, n_cols, rows_arr, cols_mat[valid_m], vals_mat[valid_m])
        is_flt_arr = np.array([e[8] for e in evs], dtype=bool)
        is_rec_arr = np.array([e[9] for e in evs], dtype=bool)
        has_rcv_arr = np.array([e[12] for e in evs], dtype=bool)
        is_ace_arr = np.array([e[13] for e in evs], dtype=bool)
        is_err_arr = np.array([e[14] for e in evs], dtype=bool)
        is_g3_arr = has_rcv_arr & np.array([e[15] for e in evs], dtype=bool)
        is_set_rcv_arr = has_rcv_arr & np.array([e[16] for e in evs], dtype=bool)
        has_t2_set_arr = has_rcv_arr & np.array([e[17] for e in evs], dtype=bool)
        is_nonset_t2_arr = has_t2_set_arr & np.array([e[18] for e in evs], dtype=bool)

    # 5-fold session-grouped OOF RB-SR-Eq values (strictly independent of Libero's pass_grade_dv)
    val_rb = np.zeros(n_ev, dtype=np.float64)
    res_rb = np.zeros(n_ev, dtype=np.float64)
    for f in range(n_folds):
        tr = folds != f; va = folds == f
        if not va.any():
            continue
        tr_rb = rb_id_arr[tr]
        gn = np.bincount(tr_rb, minlength=n_rb).astype(np.float64)
        gw = np.bincount(tr_rb, weights=y_won[tr], minlength=n_rb)
        g_vals = np.where(term_mask, term_vals, (gw + RB_PRIOR_M * 0.5) / (gn + RB_PRIOR_M))
        tr_vals = g_vals[tr_rb]
        mu_all = float(tr_vals.mean()) if tr_vals.size else 0.5
        tr_hc = has_coord_arr[tr]
        mu_c = float(tr_vals[tr_hc].mean()) if tr_hc.any() else mu_all
        mu_nc = float(tr_vals[~tr_hc].mean()) if (~tr_hc).any() else mu_all
        va_rb = rb_id_arr[va]
        va_v = np.where(gn[va_rb] > 0, g_vals[va_rb], mu_all)
        val_rb[va] = va_v
        res_rb[va] = va_v - np.where(has_coord_arr[va], mu_c, mu_nc)

    pen = np.full(n_cols, RAPM_ALPHA_COV, dtype=np.float64)
    pen[:n_srv] = RAPM_ALPHA_SRV
    pen[rcv_off:mat_off] = RAPM_ALPHA_RCV
    pen[mat_off:m5_col] = RAPM_ALPHA_MATE
    cnt_all = np.bincount(sk_arr, minlength=n_srv)

    # SparseGram build (5 folds + re + se in parallel) -> merge into full -> solve all 10 systems via SparseGram PCG!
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
    fold_va_idx: dict[int, np.ndarray] = {}
    gram_jobs: dict[str, np.ndarray] = {}
    for f in range(n_folds):
        va_i = np.flatnonzero(folds == f)
        if va_i.size:
            gram_jobs[f"f{f}"] = va_i
            if va_i.size < n_ev:
                fold_va_idx[f] = va_i
    if ks_r.size >= 5:
        gram_jobs["re"] = np.flatnonzero(even_ral)
    if ks_s.size >= 5:
        gram_jobs["se"] = np.flatnonzero(even_sess)

    def _build_g(idx: np.ndarray):
        return fast_ml.build_sparse_gram(x_full.subset_rows(idx), val_rb[idx])

    n_workers = max(1, min(4, os.cpu_count() or 4))
    with ThreadPoolExecutor(max_workers=n_workers) as ex:
        gfuts = {k: ex.submit(_build_g, idx) for k, idx in gram_jobs.items()}
        gstats = {k: fut.result() for k, fut in gfuts.items()}
        f_keys = [f"f{f}" for f in range(n_folds) if f"f{f}" in gstats]
        g_full = fast_ml.merge_sparse_grams([gstats[k][0] for k in f_keys])
        xty_full = sum((gstats[k][1] for k in f_keys), np.zeros(n_cols, dtype=np.float64))
        ysum_full = float(sum(gstats[k][2] for k in f_keys))

        sfuts: dict[str, Any] = {
            "full": ex.submit(fast_ml.ridge_solve_sparse_gram, g_full, xty_full, ysum_full, pen, True, None, 1e-8, 250),
        }
        if ks_r.size >= 5:
            gre, xre, yre = gstats["re"]
            sfuts["re"] = ex.submit(fast_ml.ridge_solve_sparse_gram, gre, xre, yre, pen, True, None, 1e-8, 250)
            sfuts["ro"] = ex.submit(fast_ml.ridge_solve_sparse_gram, g_full, xty_full, ysum_full, pen, True, None, 1e-8, 250, gre, xre, yre)
        if ks_s.size >= 5:
            gse, xse, yse = gstats["se"]
            sfuts["se"] = ex.submit(fast_ml.ridge_solve_sparse_gram, gse, xse, yse, pen, True, None, 1e-8, 250)
            sfuts["so"] = ex.submit(fast_ml.ridge_solve_sparse_gram, g_full, xty_full, ysum_full, pen, True, None, 1e-8, 250, gse, xse, yse)
        for f in fold_va_idx:
            gvf, xvf, yvf = gstats[f"f{f}"]
            sfuts[f"f{f}"] = ex.submit(fast_ml.ridge_solve_sparse_gram, g_full, xty_full, ysum_full, pen, True, None, 1e-8, 250, gvf, xvf, yvf)
        solved = {tk: fut.result() for tk, fut in sfuts.items()}

    w_full, _ = solved["full"]
    srv_w_mean = float(np.dot(cnt_all, w_full[:n_srv]) / max(1, int(cnt_all.sum())))
    srv_rapm_100 = (w_full[:n_srv] - srv_w_mean) * 100.0
    rcv_def_100 = w_full[rcv_off:mat_off] * 100.0

    rapm_ral_sb = None
    if ks_r.size >= 5:
        res_r = _sb_corr(solved["re"][0][ks_r], solved["ro"][0][ks_r])
        rapm_ral_sb = round(res_r[1], 4) if res_r is not None else None

    rapm_sess_sb = None
    if ks_s.size >= 5:
        res_s = _sb_corr(solved["se"][0][ks_s], solved["so"][0][ks_s])
        rapm_sess_sb = round(res_s[1], 4) if res_s is not None else None

    oof_srv = np.zeros(n_ev, dtype=np.float64)
    oof_full = np.zeros(n_ev, dtype=np.float64)
    c2d, v2d = x_full.col2d, x_full.val2d
    w_pad = np.empty(n_cols + 1, dtype=np.float64); w_pad[n_cols] = 0.0
    for f, va_idx in fold_va_idx.items():
        wf, inter_f = solved[f"f{f}"]
        oof_srv[va_idx] = wf[sk_arr[va_idx]]
        w_pad[:n_cols] = wf
        oof_full[va_idx] = np.einsum("ij,ij->i", w_pad[c2d[va_idx]], v2d[va_idx]) + inter_f
    oof_resid = val_rb - oof_full
    oof_res_c = round(100.0 * float(oof_resid[has_coord_arr].mean()), 3) if has_coord_arr.any() else 0.0
    oof_res_nc = round(100.0 * float(oof_resid[~has_coord_arr].mean()), 3) if (~has_coord_arr).any() else 0.0
    oof_r_won = round(float(np.corrcoef(oof_srv, y_won)[0, 1]), 4) if float(np.std(oof_srv)) > 1e-12 else 0.0

    opp_valid = opp_cols >= 0
    if opp_valid.any():
        opp_sos_ev = np.sum(np.where(opp_valid, (-opp_vals) * rcv_def_100[np.where(opp_valid, opp_cols - rcv_off, 0)], 0.0), axis=1)
    else:
        opp_sos_ev = np.zeros(n_ev, dtype=np.float64)

    sum_d_s = np.bincount(sk_arr, weights=res_rb, minlength=n_srv)
    flt_n_s = np.bincount(sk_arr[is_flt_arr], minlength=n_srv)
    flt_d_s = np.bincount(sk_arr[is_flt_arr], weights=res_rb[is_flt_arr], minlength=n_srv)
    jmp_m = ~is_flt_arr
    jmp_n_s = np.bincount(sk_arr[jmp_m], minlength=n_srv)
    jmp_d_s = np.bincount(sk_arr[jmp_m], weights=res_rb[jmp_m], minlength=n_srv)
    rec_n_s = np.bincount(sk_arr[is_rec_arr], minlength=n_srv)
    rec_d_s = np.bincount(sk_arr[is_rec_arr], weights=res_rb[is_rec_arr], minlength=n_srv)
    rcv_s = np.bincount(sk_arr[has_rcv_arr], minlength=n_srv)
    g3_s = np.bincount(sk_arr[is_g3_arr], minlength=n_srv)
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
        sp_eff = 100.0 * sum_d / (nn + SRV_EFF_SHRINK)
        sp_raw = 100.0 * sum_d / nn
        sp_vpm = 100.0 * sum_d / (nr + SPEC_VPM_SHRINK)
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
            qual, sp_eff,
            [
                nm, rm._short_id(k), mmr_key_to_idx.get(k, -1), int(qual), nr,
                nn, jmp_n, flt_n,
                round(sum_d, 4), rm._clean_num(sp_raw, 2), rm._clean_num(sp_vpm, 2),
                rm._clean_num(100.0 * int(ace_s[si]) / nn, 1), rm._clean_num(100.0 * int(err_s[si]) / nn, 1),
                rm._clean_num(100.0 * int(g3_s[si]) / rcv_n, 1) if rcv_n else None,
                rm._clean_num(100.0 * flt_n / nn, 1), rm._clean_num(vr.get("vpm"), 2),
                rm._clean_num(rec_eff, 2), rec_n,
                rm._clean_num(jmp_eff, 2), rm._clean_num(flt_eff, 2),
                rm._clean_num(float(srv_rapm_100[si]), 2),
                rm._clean_num(set_rcv_pct, 1),
                rm._clean_num(nonset_t2_pct, 1),
                rm._clean_num(opp_sos, 2),
            ],
        ))

    srv_items.sort(key=lambda x: (not x[0], -x[1]))
    if trends_out is not None:
        import role_trends as rt
        t14_cut, _, _ = rt.window_bounds(rallies, packed)
        r_ts_arr = packed.r_ts[ri_arr] if packed is not None else np.fromiter((float(rallies[int(i)]["ts"]) for i in ri_arr), dtype=np.float64, count=n_ev)
        trends_out.update(rt.pack_by_pid(
            all_servers, sk_arr, r_ts_arr >= t14_cut,
            (res_rb,), (is_ace_arr, is_err_arr, has_rcv_arr, is_g3_arr),
        ))
    srv_meta = {
        "srv_events_human": n_ev,
        "srv_sigma": round(float(np.std(res_rb)) * 100.0, 2) if n_ev else 20.0,
        "srv_qual_n": sum(1 for x in srv_items if x[0]),
        "srv_sb": _split_half_raw(sk_arr, even_ral, res_rb, n_srv, 15),
        "srv_sess_sb": _split_half_raw(sk_arr, even_sess, res_rb, n_srv, 15),
        "srv_rapm_sb": rapm_ral_sb,
        "srv_rapm_sess_sb": rapm_sess_sb,
        "srv_oof_r_won": oof_r_won,
        "srv_oof_res_coord": oof_res_c,
        "srv_oof_res_nocoord": oof_res_nc,
    }
    return [x[2] for x in srv_items], srv_meta
