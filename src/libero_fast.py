"""Vectorized Libero engine over packed PBP arrays."""

from __future__ import annotations

from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

import numpy as np

import fast_ml
import pbp_arrays as pa
import role_fast as rf

_GP_ORDER = (
    "G0_err", "G2_set_neutral", "G2_blk_neutral", "G3_insys_att",
    "G2_insys_tip", "G1_oos", "G1_carom_alive", "G_overpass_nt",
)
_PG_TO_GP = np.array([_GP_ORDER.index(g) for g in pa.PG_NAMES], dtype=np.int64)


def _phase_code(nc: np.ndarray) -> np.ndarray:
    out = np.zeros(nc.shape, dtype=np.int8)
    out[nc > 1] = 1
    out[nc > 2] = 2
    out[nc > 3] = 3
    return out


def _logistic_l2_dense_kfold(x: np.ndarray, y: np.ndarray, folds: np.ndarray, n_folds: int, lam: float, tol: float = 1e-7):
    """Exact 5-fold L2 logistic regression via fold-subtracted Modified Newton + BLAS3 batched DGEMM."""
    n_obs, n_dim = x.shape
    n_par = n_dim + 1
    xa = np.empty((n_obs, n_par), dtype=np.float64)
    xa[:, :n_dim] = x
    xa[:, n_dim] = 1.0
    pen = np.full(n_par, lam, dtype=np.float64)
    pen[n_dim] = 0.0

    # Full-data exact fit first (reuses xa without extra allocation)
    fw, fb = fast_ml.logistic_l2_dense(x, y, lam=lam, tol=tol)
    w_full = np.append(fw, fb)
    z_full = xa @ w_full
    p_full = 1.0 / (1.0 + np.exp(-np.clip(z_full, -35.0, 35.0)))
    wt_full = np.maximum(p_full * (1.0 - p_full), 1e-12)

    # Sort rows by fold once -> single-pass per-fold Hessian H_f + exact 1st Newton step from w_full
    r_full = p_full - y
    order = np.argsort(folds, kind="stable")
    f_sorted = folds[order]
    xa_s = xa[order]; y_s = y[order]; wt_s = wt_full[order]; r_s = r_full[order]
    bounds = np.searchsorted(f_sorted, np.arange(n_folds + 1))

    h_f = np.zeros((n_folds, n_par, n_par), dtype=np.float64)
    g_f0 = np.zeros((n_folds, n_par), dtype=np.float64)
    valid_fold = np.zeros(n_folds, dtype=bool)
    for f in range(n_folds):
        st, en = int(bounds[f]), int(bounds[f + 1])
        n_tr = n_obs - (en - st)
        if en > st:
            xf = xa_s[st:en]
            h_f[f] = (xf.T * wt_s[st:en]) @ xf
            g_f0[f] = xf.T @ r_s[st:en]
        if n_tr > 20:
            tr_y_sum = float(y_s.sum()) - (float(y_s[st:en].sum()) if en > st else 0.0)
            if 0.0 < tr_y_sum < n_tr:
                valid_fold[f] = True
    h_tot = h_f.sum(axis=0)
    eye = np.eye(n_par, dtype=np.float64)
    h_inv = np.empty((n_folds, n_par, n_par), dtype=np.float64)
    W = np.broadcast_to(w_full[:, None], (n_par, n_folds)).copy()
    for f in np.flatnonzero(valid_fold).tolist():
        hf = h_tot - h_f[f]
        hf[np.diag_indices(n_par)] += pen
        h_inv[f] = np.linalg.solve(hf, eye)
        d0 = h_inv[f] @ g_f0[f]
        if np.all(np.isfinite(d0)) and float(np.max(np.abs(d0))) < 20.0:
            W[:, f] = w_full + d0
    active = valid_fold.copy()
    for _ in range(16):
        act_ids = np.flatnonzero(active)
        if act_ids.size == 0:
            break
        Z_act = xa_s @ W[:, act_ids]
        P_act = 1.0 / (1.0 + np.exp(-np.clip(Z_act, -35.0, 35.0)))
        R_act = P_act - y_s[:, None]
        G_tot = xa_s.T @ R_act
        for loc_i, f in enumerate(act_ids.tolist()):
            st, en = int(bounds[f]), int(bounds[f + 1])
            gf = G_tot[:, loc_i] + pen * W[:, f]
            if en > st:
                gf -= xa_s[st:en].T @ R_act[st:en, loc_i]
            if float(np.max(np.abs(gf))) < tol:
                active[f] = False
                continue
            d = -(h_inv[f] @ gf)
            if not np.all(np.isfinite(d)) or float(np.max(np.abs(d))) > 20.0:
                W[:, f] = w_full
                break
            W[:, f] += d
            if float(np.max(np.abs(d))) < tol * 0.1:
                active[f] = False
    for f in np.flatnonzero(active).tolist():
        tr = folds != f
        wf, bf = fast_ml.logistic_l2_dense(x[tr], y[tr], lam=lam, w_init=W[:, f], tol=tol)
        W[:n_dim, f] = wf; W[n_dim, f] = bf
    return W[:n_dim, :].T.copy(), W[n_dim, :].copy(), valid_fold


def _sg_matvec(g: fast_ml.SparseGram, v: np.ndarray) -> np.ndarray:
    out = g.diag * v
    if g.gr.size:
        out += np.bincount(g.gr, weights=g.gv * v[g.gc], minlength=g.n_cols)
        out += np.bincount(g.gc, weights=g.gv * v[g.gr], minlength=g.n_cols)
    return out


def _solve_prior_rapm_gram(
    g: fast_ml.SparseGram, xty: np.ndarray, def_list: list[str], h1_map: dict[str, float],
    alpha: float, active_def: np.ndarray | None = None,
    w_init: np.ndarray | None = None, tol: float = 1e-5,
) -> tuple[dict[str, float], np.ndarray]:
    n_def_cols = len(def_list)
    if n_def_cols == 0 or g.n_obs == 0:
        return {}, np.zeros(g.n_cols, dtype=np.float64)
    mu = np.zeros(g.n_cols, dtype=np.float64)
    for ci, k in enumerate(def_list):
        if active_def is None or active_def[ci]:
            mu[ci] = h1_map.get(k, 0.0)
    rhs = xty - _sg_matvec(g, mu)
    coef, _ = fast_ml.ridge_solve_sparse_gram(g, rhs, 0.0, alpha, fit_intercept=False, w_init=w_init, tol=tol, max_iter=250)
    if active_def is None:
        return {k: float(mu[ci] + coef[ci]) for ci, k in enumerate(def_list)}, coef
    return {k: float(mu[ci] + coef[ci]) for ci, k in enumerate(def_list) if active_def[ci]}, coef


def compute_libero_engine_packed(
    p,
    sess_fold: dict[str, int],
    desig_setters,
    desig_spikers,
    v_sg_by_fold: dict[int, dict[str, float]],
    recent_cutoff: float,
    check_invariants: bool,
    rally_role_deltas: dict,
    role_code=None,
    role_delta=None,
    trend_cutoff: float | None = None,
    diagnostics: bool = True,
    warm_weights: dict | None = None,
    weights_out: dict | None = None,
):
    import libero_metrics as lm
    import role_trends as rt

    pid_hum, n_pid, n_c, n_r, n_k, kind_to_id = rf.human_pid_mask(p), p.n_pid, p.n_c, p.n_r, len(p.kinds), p.kind_to_id
    serve_id, block_id, set_id, bump_id = (kind_to_id.get(k, -1) for k in ("serve", "block", "set", "bump"))
    k_enc_arr = np.zeros(n_k, dtype=np.int32)
    for kk, kname in enumerate(("serve", "attack", "tip", "dump", "block")):
        if kname in kind_to_id:
            k_enc_arr[kind_to_id[kname]] = kk
    kind_cat_arr = np.full(n_k, 2, dtype=np.int8)
    threat_mask_k = np.zeros(n_k, dtype=bool)
    for kname in lm.THREAT_KINDS:
        if kname in kind_to_id:
            kind_cat_arr[kind_to_id[kname]] = 1
            threat_mask_k[kind_to_id[kname]] = True
    if serve_id >= 0:
        kind_cat_arr[serve_id] = 0
    su_enc_arr = np.zeros(n_k, dtype=np.int8)
    if set_id >= 0:
        su_enc_arr[set_id] = 1
    if bump_id >= 0:
        su_enc_arr[bump_id] = 2
    active_dig_k = np.zeros(n_k, dtype=bool)
    for kname in lm.DIG_THREAT_KINDS:
        if kname in kind_to_id:
            active_dig_k[kind_to_id[kname]] = True
    r_fold = rf._fold_array(p, sess_fold)
    c_fold = r_fold[p.c_rally] if n_c else np.zeros(0, dtype=np.int32)
    c_sess = p.r_sess[p.c_rally] if n_c else np.zeros(0, dtype=np.int32)
    r_is_rec = p.r_ts >= recent_cutoff if n_r else np.zeros(0, dtype=bool)
    r_is_r14 = p.r_ts >= trend_cutoff if (n_r and trend_cutoff is not None) else np.zeros(n_r, dtype=bool)
    r_5v5 = p.r_is_5v5 if n_r else np.zeros(0, dtype=bool)
    r_mode = np.where(r_5v5, 5, 4) if n_r else np.zeros(0, dtype=np.int32)
    c_hum = (p.c_pid >= 0) & pid_hum[np.clip(p.c_pid, 0, max(n_pid - 1, 0))] if n_c else np.zeros(0, dtype=bool)
    set_mat, spk_mat = rf._designation_matrices(p, desig_setters, desig_spikers)
    c_is_set = np.zeros(n_c, dtype=bool)
    if c_hum.any():
        c_is_set[c_hum] = set_mat[c_sess[c_hum], p.c_pid[c_hum]]
    pos_pair, neg_pair = rf.roster_pairs(p, pid_hum)
    if pos_pair.size or neg_pair.size:
        upair = pa.unique_sorted(np.concatenate([pos_pair, neg_pair]))
        ur, upid = (upair // n_pid).astype(np.int32), (upair % n_pid).astype(np.int32)
        usess = p.r_sess[ur]
        pure_cnt = np.bincount(upid[(~set_mat[usess, upid]) & (~spk_mat[usess, upid])], minlength=n_pid)
    else:
        pure_cnt = np.zeros(n_pid, dtype=np.int64)
    p_pure_lib_rallies = Counter({p.pid_keys[int(pid)]: int(pure_cnt[pid]) for pid in np.flatnonzero(pure_cnt > 0)})
    prior_count = np.zeros(n_c, dtype=np.int32)
    if n_c:
        h_idx = np.flatnonzero(c_hum)
        if h_idx.size:
            key_h = p.c_rally[h_idx].astype(np.int64) * n_pid + p.c_pid[h_idx]
            order = np.argsort(key_h, kind="stable")
            key = key_h[order]
            bounds = np.flatnonzero(np.diff(key)) + 1
            starts, ends = np.concatenate(([0], bounds)), np.concatenate((bounds, [key.size]))
            rank = np.empty(h_idx.size, dtype=np.int32)
            rank[order] = (np.arange(h_idx.size) - np.repeat(starts, ends - starts)).astype(np.int32)
            prior_count[h_idx] = rank
    n_g = len(pa.PG_NAMES)
    pg_w, pg_n = np.zeros((5, n_g)), np.zeros((5, n_g))
    pg_ph_w, pg_ph_n = np.zeros((5, n_g, 4)), np.zeros((5, n_g, 4))
    set_nt_w, set_nt_n = np.zeros((5, 4)), np.zeros((5, 4))
    if n_c:
        lib_idx = np.flatnonzero(p.c_is_lib)
        if lib_idx.size:
            f_l, g_l = c_fold[lib_idx], p.c_pg[lib_idx].astype(np.int64)
            ph_l, won_l = _phase_code(p.c_net_cross[lib_idx]).astype(np.int64), p.c_won[lib_idx].astype(np.float64)
            keep = ~((g_l == pa.PG_ID["G_overpass_nt"]) & p.c_is_last[lib_idx])
            fk, gk, phk, wk = f_l[keep], g_l[keep], ph_l[keep], won_l[keep]
            pg_w = np.bincount(fk * n_g + gk, weights=wk, minlength=5 * n_g).reshape(5, n_g)
            pg_n = np.bincount(fk * n_g + gk, minlength=5 * n_g).reshape(5, n_g)
            pg_ph_w = np.bincount((fk * n_g + gk) * 4 + phk, weights=wk, minlength=5 * n_g * 4).reshape(5, n_g, 4)
            pg_ph_n = np.bincount((fk * n_g + gk) * 4 + phk, minlength=5 * n_g * 4).reshape(5, n_g, 4)
            nt_idx = np.flatnonzero(
                p.c_is_lib & (p.c_next_side == p.c_side) & (p.c_next_kind == set_id) & ~p.c_is_last & ~p.c_is_penult
            )
            if nt_idx.size:
                f_nt, ph_nt = c_fold[nt_idx], _phase_code(p.c_net_cross[nt_idx]).astype(np.int64)
                set_nt_w = np.bincount(f_nt * 4 + ph_nt, weights=p.c_won[nt_idx].astype(np.float64), minlength=20).reshape(5, 4)
                set_nt_n = np.bincount(f_nt * 4 + ph_nt, minlength=20).reshape(5, 4)
    tot_pg_w, tot_pg_n = pg_w.sum(axis=0), pg_n.sum(axis=0)
    tot_ph_w, tot_ph_n = pg_ph_w.sum(axis=0), pg_ph_n.sum(axis=0)
    tot_snt_w, tot_snt_n = set_nt_w.sum(axis=0), set_nt_n.sum(axis=0)
    v_pg_phase_f = []
    for fold in range(5):
        fold_pg = {g: [float(tot_pg_w[gi] - pg_w[fold, gi]), int(tot_pg_n[gi] - pg_n[fold, gi])] for gi, g in enumerate(pa.PG_NAMES) if tot_pg_n[gi] > 0}
        fold_pg_ph = {(g, lm.PHASES[ph]): [float(tot_ph_w[gi, ph] - pg_ph_w[fold, gi, ph]), int(tot_ph_n[gi, ph] - pg_ph_n[fold, gi, ph])] for gi, g in enumerate(pa.PG_NAMES) for ph in range(4) if tot_ph_n[gi, ph] > 0}
        fold_snt_ph = {lm.PHASES[ph]: [float(tot_snt_w[ph] - set_nt_w[fold, ph]), int(tot_snt_n[ph] - set_nt_n[fold, ph])] for ph in range(4) if tot_snt_n[ph] > 0}
        _, v_pg_phase = lm._compute_phase_pass_values_from_counts(
            fold_pg, fold_pg_ph, float(tot_snt_w.sum() - set_nt_w[fold].sum()), int(tot_snt_n.sum() - set_nt_n[fold].sum()), fold_snt_ph,
        )
        v_pg_phase_f.append(v_pg_phase)
    vsg_arr = np.array([[v_sg_by_fold[f][g] for g in pa.SG_NAMES] for f in range(5)], dtype=np.float64)
    # ---- threat events ----
    tr_r = tr_fold = tr_is_rec = tr_kind_cat = tr_phase = np.empty(0)
    tr_touched = tr_toucher_pid = tr_toucher_set = tr_cidx = tr_pgrade = None
    tr_n_def = tr_n_set = tr_opp_pid = tr_t_prior = tr_kind_enc = tr_flt = tr_pow = None
    tr_suk = tr_sup = tr_nc = tr_5v5 = tr_side = None
    idx_t = np.flatnonzero(
        (threat_mask_k[p.c_kind] if n_c else np.zeros(0, dtype=bool))
        & (
            ((~p.c_is_last) & (p.c_next_side != p.c_side) & (p.c_next_kind != block_id))
            | (p.c_is_last & (p.c_won == 1.0))
        )
    ) if n_c else np.empty(0, dtype=np.int64)
    n_threats = int(idx_t.size)
    if n_threats:
        tr_r = p.c_rally[idx_t].astype(np.int32)
        tr_fold = c_fold[idx_t].astype(np.int32)
        tr_is_rec = r_is_rec[tr_r]
        kind_t = p.c_kind[idx_t]
        tr_kind_cat = kind_cat_arr[kind_t].astype(np.int8)
        tr_side = p.c_side[idx_t]
        tr_nc = (p.c_net_cross[idx_t] + 1).astype(np.int32)
        tr_phase = _phase_code(tr_nc)
        touched_b = p.c_is_last[idx_t] == False  # noqa: E712
        tr_touched = touched_b.astype(np.int8)
        next_idx = np.where(touched_b, idx_t + 1, idx_t)
        c_hum_next = c_hum[np.clip(next_idx, 0, max(n_c - 1, 0))]
        tk_hum = touched_b & c_hum_next
        tr_toucher_pid = np.where(tk_hum, p.c_pid[np.clip(next_idx, 0, max(n_c - 1, 0))], -1).astype(np.int32)
        nxt_sess = c_sess[np.clip(next_idx, 0, max(n_c - 1, 0))]
        tr_toucher_set = tk_hum & set_mat[nxt_sess, np.clip(p.c_pid[np.clip(next_idx, 0, max(n_c - 1, 0))], 0, n_pid - 1)]
        tr_cidx = np.where(touched_b, idx_t + 1, -1).astype(np.int32)
        tr_pgrade = np.where(touched_b, p.c_pg[np.clip(next_idx, 0, max(n_c - 1, 0))], -1).astype(np.int8)
        tr_t_prior = np.where(tk_hum, prior_count[np.clip(next_idx, 0, max(n_c - 1, 0))], 0).astype(np.int32)
        # defending roster slots
        max_m = p.tp_pad.shape[1]
        sids = np.arange(max_m, dtype=np.int32)[None, :]
        def_pad = np.where((tr_side == 1)[:, None], p.tn_pad[tr_r], p.tp_pad[tr_r])
        def_len = np.where(tr_side == 1, p.tn_len_pad[tr_r], p.tp_len_pad[tr_r])
        valid = (sids < def_len[:, None]) & pid_hum[def_pad]
        sess_t = p.r_sess[tr_r]
        is_set_slot = valid & set_mat[sess_t[:, None], def_pad]
        n_set = is_set_slot.sum(axis=1)
        tr_n_set = n_set.astype(np.int32)
        tr_n_def = np.maximum(1, r_mode[tr_r] - n_set).astype(np.int32)
        tr_opp_pid = np.where(c_hum[idx_t], p.c_pid[idx_t], -1).astype(np.int32)
        tr_kind_enc = k_enc_arr[kind_t].astype(np.int32)
        tr_flt = p.c_is_flt[idx_t]
        tr_pow = p.c_pow[idx_t].astype(np.float64)
        tr_sup = p.c_prev_pow[idx_t].astype(np.float64)
        same_prev = (p.c_pos[idx_t] > 0) & (p.c_prev_side[idx_t] == p.c_side[idx_t])
        tr_suk = np.where(same_prev, su_enc_arr[p.c_prev_kind[idx_t]], 3).astype(np.int32)
        tr_sup = np.where(same_prev, tr_sup, np.nan)
        tr_5v5 = r_5v5[tr_r]
    # ---- cover digs ----
    idx_cd = np.flatnonzero(
        (p.c_kind == block_id)
        & (~p.c_is_last)
        & (p.c_next_side != p.c_side)
        & (p.c_next_kind != block_id)
    ) if n_c else np.empty(0, dtype=np.int64)
    n_cd = int(idx_cd.size)
    if n_cd:
        cd_r = p.c_rally[idx_cd].astype(np.int32)
        cd_fold = c_fold[idx_cd].astype(np.int32)
        cd_is_rec = r_is_rec[cd_r]
        cd_5v5 = r_5v5[cd_r]
        cd_next = idx_cd + 1
        td_hum = c_hum[cd_next]
        cd_toucher_pid = np.where(td_hum, p.c_pid[cd_next], -1).astype(np.int32)
        cd_toucher_set = td_hum & set_mat[c_sess[cd_next], np.clip(p.c_pid[cd_next], 0, n_pid - 1)]
        cd_cidx = cd_next.astype(np.int32)
        cd_nc = (p.c_net_cross[idx_cd] + 1).astype(np.int32)
        cd_phase = _phase_code(cd_nc)
        cd_pgrade = p.c_pg[cd_next].astype(np.int8)
        cd_pow = p.c_pow[idx_cd].astype(np.float64)
        cd_prior = np.where(td_hum, prior_count[cd_next], 0).astype(np.int32)
    # ---- second-touch events ----
    sec_mask = (
        c_hum
        & ~c_is_set
        & (p.c_touch == 2)
        & (p.c_pos > 0)
        & (p.c_prev_side == p.c_side)
        & (p.c_prev_kind != block_id)
    ) if n_c else np.zeros(0, dtype=bool)
    idx_sec = np.flatnonzero(sec_mask)
    n_sec = int(idx_sec.size)
    if n_sec:
        sec_r = p.c_rally[idx_sec].astype(np.int32)
        sec_fold = c_fold[idx_sec].astype(np.int32)
        sec_is_rec = r_is_rec[sec_r]
        sec_pid = p.c_pid[idx_sec].astype(np.int32)
        sec_sess = c_sess[idx_sec]
        sec_pure = ~spk_mat[sec_sess, sec_pid]
        sec_prev_kind = p.c_prev_kind[idx_sec].astype(np.int32)
        sec_phase = _phase_code(p.c_net_cross[idx_sec])
        sec_sg = p.c_sg[idx_sec].astype(np.int64)
    # ---- build fit arrays ----
    X_reach_all = fast_ml.build_libero_threat_features(
        tr_kind_enc, tr_flt, tr_pow, tr_suk, tr_sup, tr_nc, tr_5v5
    ) if n_threats else np.zeros((0, 31), dtype=np.float64)
    y_reach_all = tr_touched.astype(np.int32) if n_threats else np.zeros(0, dtype=np.int32)
    t_folds = tr_fold if n_threats else np.zeros(0, dtype=np.int32)
    t_touched = y_reach_all == 1
    touched_idx = np.flatnonzero(t_touched)
    n_touched = int(touched_idx.size)
    X_vtch_th = np.zeros((n_threats, 34), dtype=np.float64)
    if n_threats:
        X_vtch_th[:, :31] = X_reach_all
    X_vtch_all = np.zeros((n_touched + n_cd, 34), dtype=np.float64)
    vt_folds = np.empty(n_touched + n_cd, dtype=np.int32)
    vt_gp_idx = np.empty(n_touched + n_cd, dtype=np.int32)
    if n_touched:
        X_vtch_all[:n_touched, :31] = X_reach_all[touched_idx]
        t_priors = tr_t_prior[touched_idx].astype(np.float64)
        X_vtch_all[:n_touched, 31] = np.minimum(t_priors, 8.0) / 4.0
        X_vtch_all[:n_touched, 32] = (t_priors >= 4.0).astype(np.float64)
        vt_folds[:n_touched] = t_folds[touched_idx]
        vt_gp_idx[:n_touched] = tr_phase[touched_idx].astype(np.int64) * 8 + _PG_TO_GP[tr_pgrade[touched_idx]]
    if n_cd:
        cd_x31 = fast_ml.build_libero_threat_features(
            np.full(n_cd, 4, dtype=np.int32),
            np.zeros(n_cd, dtype=bool),
            cd_pow,
            np.full(n_cd, 3, dtype=np.int32),
            np.full(n_cd, np.nan, dtype=np.float64),
            cd_nc,
            cd_5v5,
        )
        X_vtch_all[n_touched:, :31] = cd_x31
        cd_pr = cd_prior.astype(np.float64)
        X_vtch_all[n_touched:, 31] = np.minimum(cd_pr, 8.0) / 4.0
        X_vtch_all[n_touched:, 32] = (cd_pr >= 4.0).astype(np.float64)
        X_vtch_all[n_touched:, 33] = 1.0
        vt_folds[n_touched:] = cd_fold
        vt_gp_idx[n_touched:] = cd_phase.astype(np.int64) * 8 + _PG_TO_GP[cd_pgrade]
    w_folds_lr = b_folds_lr = z_folds_all = valid_lr_fold = None
    if n_threats > 20 and y_reach_all.min() != y_reach_all.max():
        w_folds_lr, b_folds_lr, valid_lr_fold = _logistic_l2_dense_kfold(
            X_reach_all, y_reach_all.astype(np.float64), t_folds, 5, lam=1.0 / lm.REACH_LR_C, tol=1e-7
        )
        z_folds_all = X_reach_all @ w_folds_lr.T + b_folds_lr
    vt_fold_masks = [vt_folds == f for f in range(5)]
    vt_xtx_f = [X_vtch_all[m].T @ X_vtch_all[m] for m in vt_fold_masks]
    vt_xsum_f = [X_vtch_all[m].sum(axis=0) for m in vt_fold_masks]
    vt_n_f = [int(m.sum()) for m in vt_fold_masks]
    vt_xtx_tot = sum(vt_xtx_f, np.zeros((34, 34), dtype=np.float64))
    vt_xsum_tot = sum(vt_xsum_f, np.zeros(34, dtype=np.float64))
    vt_n_tot = sum(vt_n_f)
    save_arr = np.zeros(n_threats, dtype=np.float64)
    qual_arr = np.zeros(n_threats, dtype=np.float64)
    res_arr = np.zeros(n_threats, dtype=np.float64)
    p_reach_arr = np.full(n_threats, np.nan, dtype=np.float64)
    v_tch_arr = np.full(n_threats, np.nan, dtype=np.float64)
    cd_qual_arr = np.zeros(n_cd, dtype=np.float64)
    sec_delta_arr = np.zeros(n_sec, dtype=np.float64)
    Xsp_all = p.c_sp_feats[idx_t] if n_threats else np.zeros((0, 8), dtype=np.float64)
    has_sp_all = p.c_has_sp[idx_t] if n_threats else np.zeros(0, dtype=bool)
    import vbr_spatial

    def _fit_lib_fold(fold: int):
        v_pg_phase = v_pg_phase_f[fold]
        tr_m = t_folds != fold
        va_m = t_folds == fold
        p_va = np.empty(0, dtype=np.float64)
        p_sp_va = p_va
        if va_m.any():
            if valid_lr_fold is not None and valid_lr_fold[fold]:
                z_col = z_folds_all[:, fold]
                z_tr = z_col[tr_m]
                z_va = z_col[va_m]
                p_va = np.clip(1.0 / (1.0 + np.exp(-np.clip(z_va, -35.0, 35.0))), 0.02, 0.98)
                # Keep global L-Eff on base p_va (skewed 16% has_sp lobbies drop L-Eff SB 0.862->0.857);
                # emit spatial p_sp_va separately for the masked match-recap SC column.
                p_sp_va = vbr_spatial.apply_spatial_reach_fold(
                    z_tr, z_va, Xsp_all, tr_m, va_m, has_sp_all, y_reach_all, p_va
                )
            else:
                base_p = float(y_reach_all[tr_m].mean()) if int(tr_m.sum()) else 0.8
                p_va = np.full(int(va_m.sum()), base_p, dtype=np.float64)
                p_sp_va = p_va
        v_pg_vec = np.array(
            [[v_pg_phase[(g, ph)] for g in _GP_ORDER] for ph in lm.PHASES], dtype=np.float64
        ).ravel()
        yv_all = v_pg_vec[vt_gp_idx]
        n_vt_tr = vt_n_tot - vt_n_f[fold]
        vt_tr_m = vt_folds != fold
        ysum_tr = float(yv_all[vt_tr_m].sum()) if vt_tr_m.any() else 0.0
        g_vt = ysum_tr / n_vt_tr if n_vt_tr > 0 else 0.5
        if n_vt_tr > 20:
            xty_tr = X_vtch_all[vt_tr_m].T @ yv_all[vt_tr_m]
            vt_w, vt_b = fast_ml.ridge_from_gram(
                vt_xtx_tot - vt_xtx_f[fold], xty_tr, vt_xsum_tot - vt_xsum_f[fold],
                ysum_tr, n_vt_tr, lm.VTCH_RIDGE_ALPHA, fit_intercept=True,
            )
        else:
            vt_w, vt_b = None, 0.0
        sc_va = qc_va = vt_th_arr = None
        if va_m.any():
            if vt_w is not None:
                t_tr_m = vt_folds[:n_touched] != fold
                X_th_va = X_vtch_th[va_m].copy()
                if t_tr_m.any():
                    X_th_va[:, 31:33] = X_vtch_all[:n_touched][t_tr_m, 31:33].mean(axis=0)
                vt_th_arr = np.clip(X_th_va @ vt_w + vt_b, 0.0, 1.0)
            else:
                vt_th_arr = np.full(int(va_m.sum()), g_vt)
            va_touched = t_touched[va_m]
            sc_va = np.where(va_touched, (1.0 - p_va) * vt_th_arr, -p_va * vt_th_arr)
            qc_va = np.zeros(len(p_va), dtype=np.float64)
            tch_va_m = vt_folds[:n_touched] == fold
            if tch_va_m.any():
                vt_tch_arr = np.clip(X_vtch_all[:n_touched][tch_va_m] @ vt_w + vt_b, 0.0, 1.0) if vt_w is not None else np.full(int(tch_va_m.sum()), g_vt)
                qc_va[va_touched] = yv_all[:n_touched][tch_va_m] - vt_tch_arr
        cd_va_m = vt_folds[n_touched:] == fold
        cd_q_va = None
        if cd_va_m.any():
            vcd_va = np.clip(X_vtch_all[n_touched:][cd_va_m] @ vt_w + vt_b, 0.0, 1.0) if vt_w is not None else np.full(int(cd_va_m.sum()), g_vt)
            cd_q_va = yv_all[n_touched:][cd_va_m] - vcd_va
        # non-setter 2nd-touch baseline
        sec_f = sec_fold if n_sec else np.zeros(0, dtype=np.int32)
        sec_train = sec_f != fold
        sec_sg_i = sec_sg if n_sec else np.zeros(0, dtype=np.int64)
        sec_pk_i = sec_prev_kind if n_sec else np.zeros(0, dtype=np.int32)
        sec_ph_i = sec_phase if n_sec else np.zeros(0, dtype=np.int8)
        if n_sec:
            val_tr = vsg_arr[fold][sec_sg_i[sec_train]]
            g_sec = float(val_tr.sum()) / max(1, int(sec_train.sum()))
            pk_sum = np.bincount(sec_pk_i[sec_train], weights=val_tr, minlength=max(1, n_k))
            pk_n = np.bincount(sec_pk_i[sec_train], minlength=max(1, n_k))
            pk_map_arr = (pk_sum + lm.SEC_NS_PRIOR_M * g_sec) / (pk_n + lm.SEC_NS_PRIOR_M)
            pkp_code = sec_pk_i * 4 + sec_ph_i
            pkp_sum = np.bincount(pkp_code[sec_train], weights=val_tr, minlength=max(1, n_k) * 4)
            pkp_n = np.bincount(pkp_code[sec_train], minlength=max(1, n_k) * 4)
            pkp_prior = np.repeat(pk_map_arr, 4)
            pkp_map_arr = (pkp_sum + lm.SEC_NS_PRIOR_M * pkp_prior) / (pkp_n + lm.SEC_NS_PRIOR_M)
            sec_val_m = sec_f == fold
            sec_va_idx = np.flatnonzero(sec_val_m)
            sec_va_vals = vsg_arr[fold][sec_sg_i[sec_val_m]] - pkp_map_arr[pkp_code[sec_val_m]]
        else:
            sec_va_idx = np.empty(0, dtype=np.int64)
            sec_va_vals = np.empty(0, dtype=np.float64)
        return fold, va_m, sc_va, qc_va, p_sp_va, vt_th_arr, cd_va_m, cd_q_va, sec_va_idx, sec_va_vals

    for fold, va_m, sc_va, qc_va, p_sp_va, vt_th_arr, cd_va_m, cd_q_va, sec_va_idx, sec_va_vals in map(_fit_lib_fold, range(5)):
        if sc_va is not None and qc_va is not None:
            save_arr[va_m] = sc_va
            qual_arr[va_m] = qc_va
            res_arr[va_m] = sc_va + qc_va
            p_reach_arr[va_m] = p_sp_va
            if vt_th_arr is not None:
                v_tch_arr[va_m] = vt_th_arr
        if cd_q_va is not None:
            cd_qual_arr[cd_va_m] = cd_q_va
        if sec_va_idx.size:
            sec_delta_arr[sec_va_idx] = sec_va_vals

    use_arrays = role_code is not None and role_delta is not None
    if n_touched:
        tk_pid_t = tr_toucher_pid[touched_idx]
        tk_set_t = tr_toucher_set[touched_idx]
        sel = (tk_pid_t >= 0) & (~tk_set_t)
        sel_idx = touched_idx[sel]
        sel_vals = qual_arr[sel_idx] + lm.OAA_TOUCH_SHARE * save_arr[sel_idx]
        sel_r = tr_r[sel_idx]
        sel_c = tr_cidx[sel_idx]
        if use_arrays:
            role_code[sel_c] = 1
            role_delta[sel_c] = sel_vals
        else:
            for j in range(sel_idx.size):
                ri_j = int(sel_r[j])
                rally_role_deltas[(ri_j, int(sel_c[j]) - int(p.r_starts[ri_j]))] = ("lib", float(sel_vals[j]))
    if n_cd:
        sel = (cd_toucher_pid >= 0) & (~cd_toucher_set)
        if use_arrays:
            csel = np.flatnonzero(sel)
            role_code[cd_cidx[csel]] = 1
            role_delta[cd_cidx[csel]] = cd_qual_arr[csel]
        else:
            for j in np.flatnonzero(sel).tolist():
                ri_j = int(cd_r[j])
                rally_role_deltas[(ri_j, int(cd_cidx[j]) - int(p.r_starts[ri_j]))] = ("lib", float(cd_qual_arr[j]))
    mean_threat_res_100 = float(np.mean(res_arr)) * 100.0 if n_threats else 0.0
    mean_qual_100 = float(np.mean(qual_arr[t_touched])) * 100.0 if n_touched else 0.0
    mean_sec_ns_100 = float(np.mean(sec_delta_arr)) * 100.0 if n_sec else 0.0
    if check_invariants:
        assert abs(mean_threat_res_100) < 0.35, f"OOF Libero threat residual drift too high: {mean_threat_res_100:.3f}"
        assert abs(mean_qual_100) < 0.35, f"OOF Libero touch quality drift too high: {mean_qual_100:.3f}"
        assert abs(mean_sec_ns_100) < 0.35, f"OOF non-setter 2nd-touch drift too high: {mean_sec_ns_100:.3f}"
        if has_sp_all.any():
            m_sp = float(np.mean(y_reach_all[has_sp_all] - p_reach_arr[has_sp_all])) * 100.0
            assert abs(m_sp) < 0.35, f"OOF spatial reach drift too high: {m_sp:.3f}"

    # ---- OAA accumulation ----
    def _new_acc():
        return {
            "opp_n": 0, "sum_oaa": 0.0, "sum_cov": 0.0, "sum_qual": 0.0,
            "sr_opp_n": 0, "sr_oaa": 0.0, "dig_opp_n": 0, "dig_oaa": 0.0,
            "sec_pure_sum": 0.0, "sec_n": 0, "sec_delta": 0.0, "sec_atk": 0,
            "rec_h1_sum": 0.0, "rec_opp_n": 0,
        }
    acc = defaultdict(_new_acc)
    halves = [defaultdict(_new_acc), defaultdict(_new_acc)]
    t14_bins = (defaultdict(rt.new_lib_opp_slot), defaultdict(rt.new_lib_opp_slot)) if trend_cutoff is not None else None
    # defender/setter/opponent sets from threat slots
    if n_threats:
        max_m = def_pad.shape[1]
        ns_slot = valid & ~is_set_slot
        def_pids = pa.unique_sorted(def_pad[ns_slot]) if ns_slot.any() else np.empty(0, dtype=np.int32)
        set_pids = pa.unique_sorted(def_pad[is_set_slot]) if is_set_slot.any() else np.empty(0, dtype=np.int32)
        opp_pids = pa.unique_sorted(tr_opp_pid[tr_opp_pid >= 0]) if (tr_opp_pid >= 0).any() else np.empty(0, dtype=np.int32)
        def_list = sorted(def_pids.tolist(), key=lambda pid: p.pid_keys[int(pid)])
        def_keys = [p.pid_keys[int(pid)] for pid in def_list]
        set_list = sorted(set_pids.tolist(), key=lambda pid: p.pid_keys[int(pid)])
        opp_list = sorted(opp_pids.tolist(), key=lambda pid: p.pid_keys[int(pid)])
        n_def_cols, n_set_cols = len(def_list), len(set_list)
        def_idx_arr = np.full(n_pid, -1, dtype=np.int32)
        set_idx_arr = np.full(n_pid, -1, dtype=np.int32)
        opp_idx_arr = np.full(n_pid, -1, dtype=np.int32)
        for i, pid in enumerate(def_list):
            def_idx_arr[pid] = i
        for i, pid in enumerate(set_list):
            set_idx_arr[pid] = n_def_cols + i
        for i, pid in enumerate(opp_list):
            opp_idx_arr[pid] = n_def_cols + n_set_cols + i
        n_cols_prior = n_def_cols + n_set_cols + len(opp_list)
        inv_def = 1.0 / tr_n_def.astype(np.float64)
        inv_set = 1.0 / np.maximum(1, tr_n_set).astype(np.float64)
        cols_mat = np.full((n_threats, 2 * max_m + 1), -1, dtype=np.int32)
        vals_mat = np.zeros((n_threats, 2 * max_m + 1), dtype=np.float64)
        if ns_slot.any():
            cols_mat[:, :max_m][ns_slot] = def_idx_arr[def_pad][ns_slot]
            vals_mat[:, :max_m][ns_slot] = np.broadcast_to(inv_def[:, None], ns_slot.shape)[ns_slot]
        if is_set_slot.any():
            cols_mat[:, max_m:2 * max_m][is_set_slot] = set_idx_arr[def_pad][is_set_slot]
            vals_mat[:, max_m:2 * max_m][is_set_slot] = np.broadcast_to(inv_set[:, None], is_set_slot.shape)[is_set_slot]
        opp_valid = tr_opp_pid >= 0
        if opp_valid.any():
            cols_mat[:, -1][opp_valid] = opp_idx_arr[tr_opp_pid[opp_valid]]
            vals_mat[:, -1][opp_valid] = -1.0
        col_valid = cols_mat >= 0
        rows_p = np.repeat(np.arange(n_threats, dtype=np.int32), col_valid.sum(axis=1))
        cols_p = cols_mat[col_valid]
        vals_p = vals_mat[col_valid]
        ns_rows = np.repeat(np.arange(n_threats, dtype=np.int32), ns_slot.sum(axis=1))
        p_ti = ns_rows
        p_di = def_idx_arr[def_pad[ns_slot]]
        active_even = np.zeros(n_def_cols, dtype=bool)
        active_odd = np.zeros(n_def_cols, dtype=bool)
        x_prior_all = fast_ml.SparseMat(n_threats, n_cols_prior, rows_p, cols_p, vals_p) if n_cols_prior else None
    else:
        def_list = []
        def_keys = []
        set_list = []
        opp_list = []
        n_def_cols = n_cols_prior = 0
        def_idx_arr = np.full(n_pid, -1, dtype=np.int32)
        def_list = []
        p_ti = np.empty(0, dtype=np.int32)
        p_di = np.empty(0, dtype=np.int32)
        x_prior_all = None
        active_even = np.zeros(0, dtype=bool)
        active_odd = np.zeros(0, dtype=bool)
    if n_def_cols and p_ti.size:
        is_ns_touch = t_touched & (tr_toucher_pid >= 0) & (~tr_toucher_set)
        inv_n_arr = 1.0 / tr_n_def
        share_s = np.where(is_ns_touch, (1.0 - lm.OAA_TOUCH_SHARE) * inv_n_arr, inv_n_arr) * save_arr
        toucher_col = np.full(n_threats, -1, dtype=np.int32)
        tk_ok = (tr_toucher_pid >= 0) & (~tr_toucher_set)
        if tk_ok.any():
            tcol = def_idx_arr[np.clip(tr_toucher_pid, 0, n_pid - 1)]
            toucher_col[tk_ok] = tcol[tk_ok]
        is_tp = is_ns_touch[p_ti] & (p_di == toucher_col[p_ti])
        cov_d = share_s[p_ti] + np.where(is_tp, lm.OAA_TOUCH_SHARE * save_arr[p_ti], 0.0)
        qual_d = np.where(is_tp, qual_arr[p_ti], 0.0)
        tot_d = cov_d + qual_d
        pair_bin = (p_di << 1) | (tr_r[p_ti] & 1)
        m_sr = tr_kind_cat[p_ti] == 0
        m_dig = tr_kind_cat[p_ti] == 1
        m_rec = tr_is_rec[p_ti]
        b_len = 2 * n_def_cols
        b_opp = np.bincount(pair_bin, minlength=b_len)
        b_oaa = np.bincount(pair_bin, weights=tot_d, minlength=b_len)
        b_cov = np.bincount(pair_bin, weights=cov_d, minlength=b_len)
        b_qual = np.bincount(pair_bin, weights=qual_d, minlength=b_len)
        b_sr_n = np.bincount(pair_bin[m_sr], minlength=b_len) if m_sr.any() else np.zeros(b_len, dtype=np.int64)
        b_sr_oaa = np.bincount(pair_bin[m_sr], weights=tot_d[m_sr], minlength=b_len) if m_sr.any() else np.zeros(b_len)
        b_dig_n = np.bincount(pair_bin[m_dig], minlength=b_len) if m_dig.any() else np.zeros(b_len, dtype=np.int64)
        b_dig_oaa = np.bincount(pair_bin[m_dig], weights=tot_d[m_dig], minlength=b_len) if m_dig.any() else np.zeros(b_len)
        b_rec_n = np.bincount(pair_bin[m_rec], minlength=b_len) if m_rec.any() else np.zeros(b_len, dtype=np.int64)
        b_rec_h1 = np.bincount(pair_bin[m_rec], weights=tot_d[m_rec], minlength=b_len) if m_rec.any() else np.zeros(b_len)
        if t14_bins is not None:
            t_bin = (p_di << 1) | r_is_r14[tr_r[p_ti]].astype(np.int32)
            t_opp = np.bincount(t_bin, minlength=b_len)
            t_oaa = np.bincount(t_bin, weights=tot_d, minlength=b_len)
            t_sr_n = np.bincount(t_bin[m_sr], minlength=b_len) if m_sr.any() else np.zeros(b_len, dtype=np.int64)
            t_sr_d = np.bincount(t_bin[m_sr], weights=tot_d[m_sr], minlength=b_len) if m_sr.any() else np.zeros(b_len)
            t_dg_n = np.bincount(t_bin[m_dig], minlength=b_len) if m_dig.any() else np.zeros(b_len, dtype=np.int64)
            t_dg_d = np.bincount(t_bin[m_dig], weights=tot_d[m_dig], minlength=b_len) if m_dig.any() else np.zeros(b_len)
        for di, pid in enumerate(def_list):
            k, e_i, o_i = p.pid_keys[int(pid)], 2 * di, 2 * di + 1
            if t14_bins is not None:
                for slot_t, ti_b in ((t14_bins[1], e_i), (t14_bins[0], o_i)):
                    if t_opp[ti_b]:
                        st_o = slot_t[k]
                        st_o["opp_n"] += int(t_opp[ti_b]); st_o["h1_sum"] += float(t_oaa[ti_b])
                        st_o["sr_n"] += int(t_sr_n[ti_b]); st_o["sr_oaa"] += float(t_sr_d[ti_b])
                        st_o["dig_n"] += int(t_dg_n[ti_b]); st_o["dig_oaa"] += float(t_dg_d[ti_b])
            for h_slot, idxs in ((acc[k], (e_i, o_i)), (halves[0][k] if b_opp[e_i] else None, (e_i,)), (halves[1][k] if b_opp[o_i] else None, (o_i,))):
                if h_slot is None:
                    continue
                for hi in idxs:
                    h_slot["opp_n"] += int(b_opp[hi]); h_slot["sum_oaa"] += float(b_oaa[hi])
                    h_slot["sum_cov"] += float(b_cov[hi]); h_slot["sum_qual"] += float(b_qual[hi])
                    h_slot["sr_opp_n"] += int(b_sr_n[hi]); h_slot["sr_oaa"] += float(b_sr_oaa[hi])
                    h_slot["dig_opp_n"] += int(b_dig_n[hi]); h_slot["dig_oaa"] += float(b_dig_oaa[hi])
                    h_slot["rec_opp_n"] += int(b_rec_n[hi]); h_slot["rec_h1_sum"] += float(b_rec_h1[hi])
        active_even = b_opp[0::2] > 0
        active_odd = b_opp[1::2] > 0
    # cover digs contributions
    if n_cd:
        cv_mask = (cd_toucher_pid >= 0) & (~cd_toucher_set)
        if cv_mask.any():
            cpid = cd_toucher_pid[cv_mask]
            cqc = cd_qual_arr[cv_mask]
            crec = cd_is_rec[cv_mask]
            chalf = (cd_r[cv_mask] & 1) == 0
            for target, sel_m in ((acc, None), (halves[0], chalf), (halves[1], ~chalf)):
                sp = cpid if sel_m is None else cpid[sel_m]
                sq = cqc if sel_m is None else cqc[sel_m]
                srec = crec if sel_m is None else crec[sel_m]
                if sp.size == 0:
                    continue
                on_n = np.bincount(sp, minlength=n_pid)
                ooaa = np.bincount(sp, weights=sq, minlength=n_pid)
                orec_n = np.bincount(sp[srec], minlength=n_pid)
                orec_h = np.bincount(sp[srec], weights=sq[srec], minlength=n_pid)
                if sel_m is None and t14_bins is not None:
                    cr14 = r_is_r14[cd_r[cv_mask]]
                    for t_idx, cm_t in ((0, cr14), (1, ~cr14)):
                        if cm_t.any():
                            cn_t = np.bincount(sp[cm_t], minlength=n_pid)
                            cq_t = np.bincount(sp[cm_t], weights=sq[cm_t], minlength=n_pid)
                            for pid in np.flatnonzero(cn_t):
                                st_o = t14_bins[t_idx][p.pid_keys[int(pid)]]
                                st_o["opp_n"] += int(cn_t[pid]); st_o["h1_sum"] += float(cq_t[pid])
                                st_o["dig_n"] += int(cn_t[pid]); st_o["dig_oaa"] += float(cq_t[pid])
                for pid in np.flatnonzero(on_n):
                    k = p.pid_keys[int(pid)]
                    a = target[k]
                    a["opp_n"] += int(on_n[pid])
                    a["sum_oaa"] += float(ooaa[pid])
                    a["sum_qual"] += float(ooaa[pid])
                    a["dig_opp_n"] += int(on_n[pid])
                    a["dig_oaa"] += float(ooaa[pid])
                    a["rec_h1_sum"] += float(orec_h[pid])
                    a["rec_opp_n"] += int(orec_n[pid])
    # second-touch contributions
    if n_sec:
        is_atk = active_dig_k[p.c_kind[idx_sec]].astype(np.float64)
        shalf = (sec_r & 1) == 0
        for target, sel_m in ((acc, None), (halves[0], shalf), (halves[1], ~shalf)):
            pid_v = sec_pid if sel_m is None else sec_pid[sel_m]
            dv = sec_delta_arr if sel_m is None else sec_delta_arr[sel_m]
            pure_v = sec_pure if sel_m is None else sec_pure[sel_m]
            rec_v = sec_is_rec if sel_m is None else sec_is_rec[sel_m]
            atk_v = is_atk if sel_m is None else is_atk[sel_m]
            if pid_v.size == 0:
                continue
            n_n = np.bincount(pid_v, minlength=n_pid)
            d_sum = np.bincount(pid_v, weights=dv, minlength=n_pid)
            atk_sum = np.bincount(pid_v, weights=atk_v, minlength=n_pid)
            pure_sum = np.bincount(pid_v[pure_v], weights=dv[pure_v], minlength=n_pid)
            rec_sum = np.bincount(pid_v[pure_v & rec_v], weights=dv[pure_v & rec_v], minlength=n_pid)
            if sel_m is None and t14_bins is not None:
                sr14 = r_is_r14[sec_r]
                for t_idx, sm_t in ((0, pure_v & sr14), (1, pure_v & ~sr14)):
                    if sm_t.any():
                        ps_t = np.bincount(pid_v[sm_t], weights=dv[sm_t], minlength=n_pid)
                        for pid in np.flatnonzero(ps_t):
                            t14_bins[t_idx][p.pid_keys[int(pid)]]["h1_sum"] += float(ps_t[pid])
            for pid in np.flatnonzero(n_n):
                k = p.pid_keys[int(pid)]
                a = target[k]
                a["sec_n"] += int(n_n[pid])
                a["sec_delta"] += float(d_sum[pid])
                a["sec_atk"] += int(atk_sum[pid])
                a["sec_pure_sum"] += float(pure_sum[pid])
                a["rec_h1_sum"] += float(rec_sum[pid])
    # ---- H1 / H2 / H4 ----
    def _build_h1_map(src, shrink):
        out = {}
        for k, a in src.items():
            if a["opp_n"] > 0:
                h1_raw = 100.0 * (a["sum_oaa"] + a["sec_pure_sum"]) / (a["opp_n"] + shrink)
                out[k] = lm.OAA_SCALE_DEFAULT * h1_raw
        return out
    h1_scaled = _build_h1_map(acc, lm.OAA_OPP_SHRINK)
    h1_e = _build_h1_map(halves[0], lm.OAA_OPP_SHRINK * 0.5)
    h1_o = _build_h1_map(halves[1], lm.OAA_OPP_SHRINK * 0.5)
    if n_threats and n_def_cols and x_prior_all is not None:
        y_prior_all = 100.0 * res_arr
        w_h2_init = None
        wm_lib = (warm_weights or {}).get("lib_h2")
        if isinstance(wm_lib, dict) and wm_lib:
            w_tmp = np.zeros(n_cols_prior, dtype=np.float64)
            hits = 0
            for ci_d, dk_k in enumerate(def_keys):
                if (v := wm_lib.get(dk_k)) is not None:
                    w_tmp[ci_d] = float(v)
                    hits += 1
            if hits >= max(1, n_def_cols // 4):
                w_h2_init = w_tmp
        if diagnostics:
            even_idx = np.flatnonzero((tr_r & 1) == 0)
            odd_idx = np.flatnonzero((tr_r & 1) == 1)
            with ThreadPoolExecutor(max_workers=3) as ex:
                f_ge = ex.submit(fast_ml.build_sparse_gram, x_prior_all.subset_rows(even_idx), y_prior_all[even_idx])
                f_go = ex.submit(fast_ml.build_sparse_gram, x_prior_all.subset_rows(odd_idx), y_prior_all[odd_idx])
                ge, xty_e, _ = f_ge.result()
                go, xty_o, _ = f_go.result()
                g_full = fast_ml.merge_sparse_grams([ge, go])
                xty_full = xty_e + xty_o
                h2_rapm, coef_h2 = _solve_prior_rapm_gram(g_full, xty_full, def_keys, h1_scaled, lm.DEF_RAPM_ALPHA, w_init=w_h2_init, tol=1e-5)
                f_h2e = ex.submit(_solve_prior_rapm_gram, ge, xty_e, def_keys, h1_e, lm.DEF_RAPM_ALPHA * 0.5, active_even, coef_h2, 1e-4)
                f_h2o = ex.submit(_solve_prior_rapm_gram, go, xty_o, def_keys, h1_o, lm.DEF_RAPM_ALPHA * 0.5, active_odd, coef_h2, 1e-4)
                h2_e = f_h2e.result()[0]
                h2_o = f_h2o.result()[0]
        else:
            g_full, xty_full, _ = fast_ml.build_sparse_gram(x_prior_all, y_prior_all)
            h2_rapm, coef_h2 = _solve_prior_rapm_gram(g_full, xty_full, def_keys, h1_scaled, lm.DEF_RAPM_ALPHA, w_init=w_h2_init, tol=1e-5)
            h2_e, h2_o = {}, {}
        if weights_out is not None:
            weights_out["lib_h2"] = {dk_k: float(coef_h2[ci_d]) for ci_d, dk_k in enumerate(def_keys)}
    else:
        h2_rapm, h2_e, h2_o = {}, {}, {}
    h4_by_k = {}
    for k in set(h1_scaled.keys()) | set(h2_rapm.keys()):
        h1v = h1_scaled.get(k, 0.0)
        h2v = h2_rapm.get(k, h1v)
        h4_by_k[k] = lm.H4_PRIOR_WEIGHT * h1v + (1.0 - lm.H4_PRIOR_WEIGHT) * h2v
    rel_h4 = lm._sb_from_halves(
        {k: (lm.H4_PRIOR_WEIGHT * h1_e.get(k, 0.0) + (1.0 - lm.H4_PRIOR_WEIGHT) * h2_e.get(k, h1_e.get(k, 0.0)), halves[0][k]["opp_n"]) for k in halves[0]},
        {k: (lm.H4_PRIOR_WEIGHT * h1_o.get(k, 0.0) + (1.0 - lm.H4_PRIOR_WEIGHT) * h2_o.get(k, h1_o.get(k, 0.0)), halves[1][k]["opp_n"]) for k in halves[1]},
        lm.MIN_SPLIT_HALF_OPPS,
    ) if diagnostics else None
    rel_h1 = lm._sb_from_halves(
        {k: (lm.OAA_SCALE_DEFAULT * 100.0 * (a["sum_oaa"] + a["sec_pure_sum"]) / max(1, a["opp_n"]), a["opp_n"]) for k, a in halves[0].items()},
        {k: (lm.OAA_SCALE_DEFAULT * 100.0 * (a["sum_oaa"] + a["sec_pure_sum"]) / max(1, a["opp_n"]), a["opp_n"]) for k, a in halves[1].items()},
        lm.MIN_SPLIT_HALF_OPPS,
    )
    rel_sr_oaa = lm._sb_from_halves(
        {k: (lm.OAA_SCALE_DEFAULT * 100.0 * a["sr_oaa"] / max(1, a["sr_opp_n"]), a["sr_opp_n"]) for k, a in halves[0].items()},
        {k: (lm.OAA_SCALE_DEFAULT * 100.0 * a["sr_oaa"] / max(1, a["sr_opp_n"]), a["sr_opp_n"]) for k, a in halves[1].items()},
        lm.MIN_SPLIT_HALF_SUB_OPPS,
    )
    rel_dig_oaa = lm._sb_from_halves(
        {k: (lm.OAA_SCALE_DEFAULT * 100.0 * a["dig_oaa"] / max(1, a["dig_opp_n"]), a["dig_opp_n"]) for k, a in halves[0].items()},
        {k: (lm.OAA_SCALE_DEFAULT * 100.0 * a["dig_oaa"] / max(1, a["dig_opp_n"]), a["dig_opp_n"]) for k, a in halves[1].items()},
        lm.MIN_SPLIT_HALF_SUB_OPPS,
    )
    rel_cov_oaa = lm._sb_from_halves(
        {k: (lm.OAA_SCALE_DEFAULT * 100.0 * a["sum_cov"] / max(1, a["opp_n"]), a["opp_n"]) for k, a in halves[0].items()},
        {k: (lm.OAA_SCALE_DEFAULT * 100.0 * a["sum_cov"] / max(1, a["opp_n"]), a["opp_n"]) for k, a in halves[1].items()},
        lm.MIN_SPLIT_HALF_OPPS,
    )
    rel_sec_ns = lm._sb_from_halves(
        {k: (100.0 * a["sec_delta"] / max(1, a["sec_n"]), a["sec_n"]) for k, a in halves[0].items()},
        {k: (100.0 * a["sec_delta"] / max(1, a["sec_n"]), a["sec_n"]) for k, a in halves[1].items()},
        lm.MIN_SPLIT_HALF_SEC,
    )
    opp_sigma = round(float(np.std(res_arr)) * 100.0, 2) if n_threats else 35.0
    sr_res = res_arr[tr_kind_cat == 0] if n_threats else np.empty(0)
    dig_res = res_arr[tr_kind_cat == 1] if n_threats else np.empty(0)
    sr_opp_sigma = round(float(np.std(sr_res)) * 100.0, 2) if sr_res.size else 30.0
    dig_opp_sigma = round(float(np.std(dig_res)) * 100.0, 2) if dig_res.size else 38.0
    sec_sigma = round(float(np.std(sec_delta_arr)) * 100.0, 2) if n_sec else 16.0
    players = {}
    # V4 strictly within-sample Multivariate EB over [SR, Dig, Cov, 2nd] for displayed sr_oaa/dig_oaa only.
    # Global L-Eff (h1/h2/h4), cov_oaa, sec_eff, and unshrunk rel_* remain on V0.
    v4_sr: dict[str, float] = {}
    v4_dg: dict[str, float] = {}
    v4_rel_sr = None
    v4_rel_dg = None
    sc_scale = lm.OAA_SCALE_DEFAULT * 100.0

    def _fit_v4_eb(src_acc: dict, s_sr: float, s_dg: float, s_cv: float, s_sc: float) -> tuple[dict[str, float], dict[str, float]]:
        ekeys = [k for k, a in src_acc.items() if a["sr_opp_n"] >= 30 and a["dig_opp_n"] >= 30 and a["opp_n"] > 0]
        if len(ekeys) < 15:
            return {}, {}
        raw_m = np.array([
            [
                sc_scale * src_acc[k]["sr_oaa"] / src_acc[k]["sr_opp_n"],
                sc_scale * src_acc[k]["dig_oaa"] / src_acc[k]["dig_opp_n"],
                sc_scale * src_acc[k]["sum_cov"] / src_acc[k]["opp_n"],
                (100.0 * src_acc[k]["sec_delta"] / src_acc[k]["sec_n"]) if src_acc[k]["sec_n"] >= 5 else 0.0,
            ]
            for k in ekeys
        ], dtype=np.float64)
        wts = np.array([src_acc[k]["opp_n"] for k in ekeys], dtype=np.float64)
        wts /= wts.sum()
        mu_m = (raw_m * wts[:, None]).sum(axis=0)
        diff = raw_m - mu_m
        cov_obs = (diff * wts[:, None]).T @ diff
        nv_bar = np.array([
            np.sum(wts * np.array([s_sr ** 2 / src_acc[k]["sr_opp_n"] for k in ekeys])),
            np.sum(wts * np.array([s_dg ** 2 / src_acc[k]["dig_opp_n"] for k in ekeys])),
            np.sum(wts * np.array([s_cv ** 2 / src_acc[k]["opp_n"] for k in ekeys])),
            np.sum(wts * np.array([s_sc ** 2 / max(5, src_acc[k]["sec_n"]) for k in ekeys])),
        ])
        sig_cov = cov_obs - np.diag(nv_bar)
        floor_ev = max(0.10 * float(np.mean(np.diag(cov_obs))), 1.0)
        ev, evec = np.linalg.eigh(sig_cov)
        sig_cov = (evec * np.maximum(ev, floor_ev)) @ evec.T
        sig_inv = np.linalg.inv(sig_cov)
        out_sr: dict[str, float] = {}
        out_dg: dict[str, float] = {}
        pkeys = [k for k, a in src_acc.items() if a["opp_n"] > 0]
        if not pkeys:
            return out_sr, out_dg
        n_pk = len(pkeys)
        sr_n = np.array([src_acc[k]["sr_opp_n"] for k in pkeys], dtype=np.float64)
        dg_n = np.array([src_acc[k]["dig_opp_n"] for k in pkeys], dtype=np.float64)
        op_n = np.array([src_acc[k]["opp_n"] for k in pkeys], dtype=np.float64)
        sc_n = np.array([src_acc[k]["sec_n"] for k in pkeys], dtype=np.float64)
        xk_m = np.empty((n_pk, 4), dtype=np.float64)
        xk_m[:, 0] = np.where(sr_n > 0, sc_scale * np.array([src_acc[k]["sr_oaa"] for k in pkeys]) / np.maximum(sr_n, 1.0), mu_m[0])
        xk_m[:, 1] = np.where(dg_n > 0, sc_scale * np.array([src_acc[k]["dig_oaa"] for k in pkeys]) / np.maximum(dg_n, 1.0), mu_m[1])
        xk_m[:, 2] = sc_scale * np.array([src_acc[k]["sum_cov"] for k in pkeys]) / op_n
        xk_m[:, 3] = np.where(sc_n >= 5, 100.0 * np.array([src_acc[k]["sec_delta"] for k in pkeys]) / np.maximum(sc_n, 1.0), mu_m[3])
        nvk_m = np.empty((n_pk, 4), dtype=np.float64)
        nvk_m[:, 0] = np.where(sr_n > 0, (s_sr * s_sr) / np.maximum(sr_n, 1.0), 1e7)
        nvk_m[:, 1] = np.where(dg_n > 0, (s_dg * s_dg) / np.maximum(dg_n, 1.0), 1e7)
        nvk_m[:, 2] = (s_cv * s_cv) / op_n
        nvk_m[:, 3] = np.where(sc_n >= 5, (s_sc * s_sc) / np.maximum(sc_n, 1.0), 1e7)
        prec_d = 1.0 / np.maximum(nvk_m, 1e-3)
        a_batch = np.broadcast_to(sig_inv, (n_pk, 4, 4)).copy()
        a_batch[:, np.arange(4), np.arange(4)] += prec_d
        b_batch = (sig_inv @ mu_m)[None, :] + prec_d * xk_m
        posts = np.linalg.solve(a_batch, b_batch[:, :, None])[:, :, 0]
        fin = np.all(np.isfinite(posts), axis=1)
        for i, k in enumerate(pkeys):
            if fin[i]:
                if sr_n[i] > 0:
                    out_sr[k] = float(posts[i, 0])
                if dg_n[i] > 0:
                    out_dg[k] = float(posts[i, 1])
        return out_sr, out_dg

    if n_def_cols and p_ti.size:
        m_sr_p = tr_kind_cat[p_ti] == 0
        m_dg_p = tr_kind_cat[p_ti] == 1
        cd_q_hum = cd_qual_arr[(cd_toucher_pid >= 0) & (~cd_toucher_set)] if n_cd else np.empty(0)
        s_sr_full = sc_scale * float(np.std(tot_d[m_sr_p])) if m_sr_p.any() else sr_opp_sigma
        dg_all_v = np.concatenate([tot_d[m_dg_p], cd_q_hum]) if cd_q_hum.size else tot_d[m_dg_p]
        s_dg_full = sc_scale * float(np.std(dg_all_v)) if dg_all_v.size else dig_opp_sigma
        s_cv_full = sc_scale * float(np.std(cov_d)) if cov_d.size else opp_sigma
        s_sc_full = sec_sigma if n_sec else 16.0
        v4_sr, v4_dg = _fit_v4_eb(acc, s_sr_full, s_dg_full, s_cv_full, s_sc_full)
        # Strictly within-half reliability check for V4 posterior SR / Dig
        p_even_t = (tr_r[p_ti] & 1) == 0
        cd_even_h = (cd_r[(cd_toucher_pid >= 0) & (~cd_toucher_set)] & 1) == 0 if n_cd else np.zeros(0, dtype=bool)
        sec_even_h = (sec_r & 1) == 0 if n_sec else np.zeros(0, dtype=bool)
        h_sr_maps, h_dg_maps = [], []
        for hi, (hm_t, hm_cd, hm_sc) in enumerate(((p_even_t, cd_even_h, sec_even_h), (~p_even_t, ~cd_even_h, ~sec_even_h))):
            ms = hm_t & m_sr_p
            md = hm_t & m_dg_p
            ss_h = sc_scale * float(np.std(tot_d[ms])) if ms.any() else s_sr_full
            dv_h = np.concatenate([tot_d[md], cd_q_hum[hm_cd]]) if (cd_q_hum.size and hm_cd.any()) else tot_d[md]
            sd_h = sc_scale * float(np.std(dv_h)) if dv_h.size else s_dg_full
            sc_h = sc_scale * float(np.std(cov_d[hm_t])) if hm_t.any() else s_cv_full
            s2_h = 100.0 * float(np.std(sec_delta_arr[hm_sc])) if (n_sec and hm_sc.any()) else s_sc_full
            msr_h, mdg_h = _fit_v4_eb(halves[hi], ss_h, sd_h, sc_h, s2_h)
            h_sr_maps.append({k: (v, halves[hi][k]["sr_opp_n"]) for k, v in msr_h.items()})
            h_dg_maps.append({k: (v, halves[hi][k]["dig_opp_n"]) for k, v in mdg_h.items()})
        v4_rel_sr = lm._sb_from_halves(h_sr_maps[0], h_sr_maps[1], lm.MIN_SPLIT_HALF_SUB_OPPS)
        v4_rel_dg = lm._sb_from_halves(h_dg_maps[0], h_dg_maps[1], lm.MIN_SPLIT_HALF_SUB_OPPS)

    for k, a in acc.items():
        opp_n = a["opp_n"]
        h1_sum = a["sum_oaa"] + a["sec_pure_sum"]
        h1_sc = h1_scaled.get(k, 0.0)
        h2_v = h2_rapm.get(k, h1_sc)
        h4_v = h4_by_k.get(k, h1_sc)
        sr_oaa = v4_sr.get(k, (lm.OAA_SCALE_DEFAULT * 100.0 * a["sr_oaa"] / (a["sr_opp_n"] + lm.OAA_SR_SHRINK))) if a["sr_opp_n"] > 0 else None
        dig_oaa = v4_dg.get(k, (lm.OAA_SCALE_DEFAULT * 100.0 * a["dig_oaa"] / (a["dig_opp_n"] + lm.OAA_DIG_SHRINK))) if a["dig_opp_n"] > 0 else None
        cov_oaa = (lm.OAA_SCALE_DEFAULT * 100.0 * a["sum_cov"] / (opp_n + lm.OAA_COV_SHRINK)) if opp_n > 0 else None
        sec_n = a["sec_n"]
        sec_eff = (100.0 * a["sec_delta"] / (sec_n + lm.SEC_SHRINK)) if sec_n >= lm.SEC_MIN_N else None
        rec_eff = (lm.OAA_SCALE_DEFAULT * 100.0 * a["rec_h1_sum"] / (a["rec_opp_n"] + lm.OAA_OPP_SHRINK)) if a["rec_opp_n"] >= lm.RECENT_MIN_OPPS else None
        players[k] = {
            "opp_n": opp_n, "sr_opp_n": a["sr_opp_n"], "dig_opp_n": a["dig_opp_n"],
            "h1_sum": h1_sum, "h1_scaled": h1_sc, "rapm_adj": h2_v, "l_eff": h4_v,
            "sr_oaa": sr_oaa, "dig_oaa": dig_oaa, "cov_oaa": cov_oaa,
            "sec_n": sec_n, "sec_eff": sec_eff,
            "sec_atk_pct": (100.0 * a["sec_atk"] / sec_n) if sec_n > 0 else None,
            "rec_eff": rec_eff, "rec_n": a["rec_opp_n"],
            "pure_lib_rallies": int(p_pure_lib_rallies[k]),
        }
    threat_p_map = {
        (int(tr_r[i]), int(idx_t[i] - p.r_starts[tr_r[i]])): (float(p_reach_arr[i]), float(v_tch_arr[i]))
        for i in np.flatnonzero(has_sp_all).tolist()
        if np.isfinite(p_reach_arr[i]) and np.isfinite(v_tch_arr[i])
    }
    return {
        "players": players,
        "threat_p": threat_p_map,
        "t14": rt.pack_libero_opp_from_bins(list(players.keys()), t14_bins[0], t14_bins[1]) if t14_bins is not None else {},
        "meta": {
            "libero_threats_n": n_threats,
            "libero_oaa_scale": lm.OAA_SCALE_DEFAULT,
            "libero_opp_shrink": int(lm.OAA_OPP_SHRINK),
            "mean_threat_res_100": round(mean_threat_res_100, 3),
            "mean_sec_ns_100": round(mean_sec_ns_100, 3),
            "lib_opp_sigma": opp_sigma,
            "sr_opp_sigma": sr_opp_sigma,
            "dig_opp_sigma": dig_opp_sigma,
            "lib2_sigma": sec_sigma,
            "lib2_events_human": n_sec,
        },
        "rel": {
            "h4": rel_h4, "h1": rel_h1, "sr_oaa": rel_sr_oaa,
            "dig_oaa": rel_dig_oaa, "cov_oaa": rel_cov_oaa, "sec_ns": rel_sec_ns,
            "sr_oaa_v4": v4_rel_sr, "dig_oaa_v4": v4_rel_dg,
        },
    }
