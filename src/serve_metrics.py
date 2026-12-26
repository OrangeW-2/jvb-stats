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


def compute_serve_metrics(
    rallies: list[dict[str, Any]],
    sess_fold: dict[str, int],
    mmr_key_to_idx: dict[str, int],
    display_names: dict[str, str],
    vpm_map: dict[str, dict[str, Any]],
    p_rallies: Counter[str],
    p_names: dict[str, str],
    packed=None,
) -> tuple[list[list[Any]], dict[str, Any]]:
    """Compute RB-SR-Eq SP-Eff and M2 Serve-RAPM (opp + teammate + coord adjusted)."""
    if not rallies:
        return [], {}

    if packed is not None:
        desig_setters, desig_spikers = rf.find_designated_sets(packed)
    else:
        human_keys = rm._collect_human_keys(rallies)
        desig_setters, desig_spikers, _ = rm._find_designated_role_sessions(rallies, human_keys)

    rec_cutoff = max(float(r["ts"]) for r in rallies) - RECENT_WINDOW_DAYS * 86400.0
    n_folds = rm.N_FOLDS
    sessions = sorted({r["session"] for r in rallies})
    sess_idx_map = {s: i for i, s in enumerate(sessions)}

    evs: list[tuple] = []
    for ri, r in enumerate(rallies):
        cs = r.get("contacts") or []
        if not cs or cs[0].get("kind") != "serve":
            continue
        c0 = cs[0]
        sk = c0.get("key")
        if not sk or sk.startswith("CPU::"):
            continue
        side = int(c0["side"])
        won = 1 if side == int(r["winner_side"]) else 0
        sess = r["session"]
        fold = int(sess_fold.get(sess, 0)) % n_folds
        mode = r.get("mode", "4v4")
        is_5v5 = mode == "5v5"
        opp_team = pa._pad_team(r["team_neg"] if side == 1 else r["team_pos"], mode)
        srv_mates = list(pa._pad_team(r["team_pos"] if side == 1 else r["team_neg"], mode))
        if sk in srv_mates:
            srv_mates.remove(sk)
        has_coord = isinstance(c0.get("p"), (list, tuple)) and isinstance(c0.get("d"), (list, tuple))
        is_flt = bool(c0.get("is_float"))
        is_rec = float(r["ts"]) >= rec_cutoff

        rb_g, has_rcv, is_ace, is_err, is_g3, is_set_rcv, has_t2_set, is_nonset_t2 = _classify_serve_rb(
            cs, side, won, sess, desig_setters, desig_spikers
        )
        evs.append((
            ri, sess_idx_map[sess], fold, sk, opp_team, srv_mates, is_5v5, has_coord,
            is_flt, is_rec, won, rb_g, has_rcv, is_ace, is_err, is_g3,
            is_set_rcv, has_t2_set, is_nonset_t2,
        ))

    if not evs:
        return [], {}

    n_ev = len(evs)
    ri_arr = np.array([e[0] for e in evs], dtype=np.int32)
    sess_i_arr = np.array([e[1] for e in evs], dtype=np.int32)
    folds = np.array([e[2] for e in evs], dtype=np.int32)
    has_coord_arr = np.array([e[7] for e in evs], dtype=bool)
    y_won = np.array([e[10] for e in evs], dtype=np.float64)

    # 5-fold session-grouped OOF RB-SR-Eq values (strictly independent of Libero's pass_grade_dv)
    rb_names = sorted({e[11] for e in evs})
    rb_to_id = {g: idx for idx, g in enumerate(rb_names)}
    n_rb = len(rb_names)
    rb_id_arr = np.array([rb_to_id[e[11]] for e in evs], dtype=np.int32)
    term_mask = np.array([g in TERM_RB_VALS for g in rb_names], dtype=bool)
    term_vals = np.array([TERM_RB_VALS.get(g, 0.5) for g in rb_names], dtype=np.float64)

    val_rb = np.zeros(n_ev, dtype=np.float64)
    res_rb = np.zeros(n_ev, dtype=np.float64)
    for f in range(n_folds):
        tr = folds != f
        va = folds == f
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

    # Build strictly row-sorted sparse design matrix for M2 Serve-RAPM:
    # [servers (+1), opp_team (-1/|R|), srv_mates excl. server (+1/|S-1|), mode_5v5 (+1), has_coord (+1)]
    all_servers = sorted({e[3] for e in evs})
    s2i = {k: i for i, k in enumerate(all_servers)}
    n_srv = len(all_servers)
    all_rcvs = sorted({p for e in evs for p in e[4]})
    r2i = {k: i for i, k in enumerate(all_rcvs)}
    n_rcv = len(all_rcvs)
    all_mates = sorted({p for e in evs for p in e[5]})
    m2i = {k: i for i, k in enumerate(all_mates)}
    n_mat = len(all_mates)

    rcv_off = n_srv
    mat_off = n_srv + n_rcv
    m5_col = mat_off + n_mat
    hc_col = m5_col + 1
    n_cols = hc_col + 1

    # Vectorized fixed-width slot construction (guaranteed non-decreasing row order for SparseMat)
    max_r = max((len(e[4]) for e in evs), default=0)
    max_m = max((len(e[5]) for e in evs), default=0)
    width = 1 + max_r + max_m + 2
    cols_mat = np.full((n_ev, width), -1, dtype=np.int32)
    vals_mat = np.zeros((n_ev, width), dtype=np.float64)
    sk_arr = np.array([s2i[e[3]] for e in evs], dtype=np.int32)
    cols_mat[:, 0] = sk_arr
    vals_mat[:, 0] = 1.0
    m5_pos = 1 + max_r + max_m
    is_5v5_arr = np.array([e[6] for e in evs], dtype=bool)
    cols_mat[is_5v5_arr, m5_pos] = m5_col
    vals_mat[is_5v5_arr, m5_pos] = 1.0
    cols_mat[has_coord_arr, m5_pos + 1] = hc_col
    vals_mat[has_coord_arr, m5_pos + 1] = 1.0

    # Fill opp_team and srv_mates slots (also reuse opp_team cols/vals for OppSoS!)
    opp_cols = cols_mat[:, 1:1 + max_r]
    opp_vals = vals_mat[:, 1:1 + max_r]
    mat_cols = cols_mat[:, 1 + max_r:1 + max_r + max_m]
    mat_vals = vals_mat[:, 1 + max_r:1 + max_r + max_m]
    for i, e in enumerate(evs):
        opp_t = e[4]
        nr_i = len(opp_t)
        if nr_i:
            inv_r = -1.0 / nr_i
            for j, rp in enumerate(opp_t):
                opp_cols[i, j] = rcv_off + r2i[rp]
                opp_vals[i, j] = inv_r
        srv_m = e[5]
        nm_i = len(srv_m)
        if nm_i:
            inv_m = 1.0 / nm_i
            for j, mp in enumerate(srv_m):
                mat_cols[i, j] = mat_off + m2i[mp]
                mat_vals[i, j] = inv_m

    valid_m = cols_mat >= 0
    rows_arr = np.repeat(np.arange(n_ev, dtype=np.int32), valid_m.sum(axis=1))
    cols_arr = cols_mat[valid_m]
    vals_arr = vals_mat[valid_m]
    x_full = fast_ml.SparseMat(n_ev, n_cols, rows_arr, cols_arr, vals_arr)

    pen = np.full(n_cols, RAPM_ALPHA_COV, dtype=np.float64)
    pen[:n_srv] = RAPM_ALPHA_SRV
    pen[rcv_off:mat_off] = RAPM_ALPHA_RCV
    pen[mat_off:m5_col] = RAPM_ALPHA_MATE

    cnt_all = np.bincount(sk_arr, minlength=n_srv)

    # Run full-data, split-half, and 5-fold OOF PCG solves concurrently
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

    def _fit_idx(idx: np.ndarray | None) -> tuple[np.ndarray, float]:
        if idx is None:
            return _solve_weighted_ridge_pcg(x_full, val_rb, pen)
        return _solve_weighted_ridge_pcg(x_full.subset_rows(idx), val_rb[idx], pen)

    tasks: dict[str, np.ndarray | None] = {"full": None}
    if ks_r.size >= 5:
        tasks["re"] = np.flatnonzero(even_ral)
        tasks["ro"] = np.flatnonzero(~even_ral)
    if ks_s.size >= 5:
        tasks["se"] = np.flatnonzero(even_sess)
        tasks["so"] = np.flatnonzero(~even_sess)
    fold_va_idx: dict[int, np.ndarray] = {}
    for f in range(n_folds):
        tr = folds != f
        va = folds == f
        if va.any() and tr.any():
            tasks[f"f{f}"] = np.flatnonzero(tr)
            fold_va_idx[f] = np.flatnonzero(va)

    n_workers = min(len(tasks), max(1, min(4, os.cpu_count() or 4)))
    if n_workers > 1:
        with ThreadPoolExecutor(max_workers=n_workers) as ex:
            futs = {tk: ex.submit(_fit_idx, idx) for tk, idx in tasks.items()}
            solved = {tk: fut.result() for tk, fut in futs.items()}
    else:
        solved = {tk: _fit_idx(idx) for tk, idx in tasks.items()}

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
    for f, va_idx in fold_va_idx.items():
        wf, inter_f = solved[f"f{f}"]
        oof_srv[va_idx] = wf[sk_arr[va_idx]]
        oof_full[va_idx] = x_full.subset_rows(va_idx).matvec(wf) + inter_f
    oof_resid = val_rb - oof_full
    oof_res_c = round(100.0 * float(oof_resid[has_coord_arr].mean()), 3) if has_coord_arr.any() else 0.0
    oof_res_nc = round(100.0 * float(oof_resid[~has_coord_arr].mean()), 3) if (~has_coord_arr).any() else 0.0
    oof_r_won = round(float(np.corrcoef(oof_srv, y_won)[0, 1]), 4) if float(np.std(oof_srv)) > 1e-12 else 0.0

    # Vectorized per-server aggregation via np.bincount
    is_flt_arr = np.array([e[8] for e in evs], dtype=bool)
    is_rec_arr = np.array([e[9] for e in evs], dtype=bool)
    has_rcv_arr = np.array([e[12] for e in evs], dtype=bool)
    is_ace_arr = np.array([e[13] for e in evs], dtype=bool)
    is_err_arr = np.array([e[14] for e in evs], dtype=bool)
    is_g3_arr = has_rcv_arr & np.array([e[15] for e in evs], dtype=bool)
    is_set_rcv_arr = has_rcv_arr & np.array([e[16] for e in evs], dtype=bool)
    has_t2_set_arr = has_rcv_arr & np.array([e[17] for e in evs], dtype=bool)
    is_nonset_t2_arr = has_t2_set_arr & np.array([e[18] for e in evs], dtype=bool)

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
