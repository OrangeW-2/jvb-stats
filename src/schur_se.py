"""Block Schur-complement standard-error solvers for Bradley-Terry and Rally RAPM.

Replaces O(N^3) dense inversions over all players/matches with an O(N_core^3)
Schur complement over active/candidate players plus a 2nd-order sparse/diagonal
tail elimination, with strict SPD/bound invariants and automatic exact fallback.
"""

from __future__ import annotations

from typing import Any

import numpy as np

BT_SCHUR_MIN_PLAYERS = 1200
BT_SCHUR_CORE_MIN_GP = 4
BT_SCHUR_CHUNK_COLS = 128
RAPM_SCHUR_MIN_TAIL = 500


def bt_schur_cov_diag(
    x_mat: Any,
    sw: np.ndarray,
    lam: float,
    *,
    core_min_gp: int = BT_SCHUR_CORE_MIN_GP,
    min_players: int = BT_SCHUR_MIN_PLAYERS,
) -> np.ndarray | None:
    """Compute diag((S^T S + lam I)^-1) via 2nd-order block Schur complement, or None to use exact fallback."""
    import fast_ml

    n_m, n_p = int(x_mat.n_rows), int(x_mat.n_cols)
    if lam <= 0.0 or n_p <= min_players or x_mat.rows.size == 0:
        return None
    rows, cols = x_mat.rows, x_mat.cols
    vals = x_mat.vals * sw[rows]
    gp = np.bincount(cols, minlength=n_p)
    core_mask = gp > core_min_gp
    core_idx = np.flatnonzero(core_mask)
    tail_idx = np.flatnonzero(~core_mask)
    n_c, n_r = int(core_idx.size), int(tail_idx.size)
    if n_c == 0 or n_r == 0 or n_c * 2 > n_p:
        return None

    c_map = np.full(n_p, -1, dtype=np.int32)
    c_map[core_idx] = np.arange(n_c, dtype=np.int32)
    r_map = np.full(n_p, -1, dtype=np.int32)
    r_map[tail_idx] = np.arange(n_r, dtype=np.int32)

    is_c = core_mask[cols]
    c_rows, c_cols, c_vals = rows[is_c], c_map[cols[is_c]], vals[is_c]
    r_rows, r_cols, r_vals = rows[~is_c], r_map[cols[~is_c]], vals[~is_c]

    x_c = fast_ml.SparseMat(n_m, n_c, c_rows, c_cols, c_vals)
    h_cc = x_c.gram_matrix()
    h_cc[np.diag_indices(n_c)] += lam

    c_rb = np.searchsorted(c_rows, np.arange(n_m + 1))
    r_rb = np.searchsorted(r_rows, np.arange(n_m + 1))
    c_cnt = c_rb[1:] - c_rb[:-1]
    r_cnt = r_rb[1:] - r_rb[:-1]

    # Build cross-block H_rc = X_R^T X_C (n_r x n_c).
    h_rc = np.zeros((n_r, n_c), dtype=np.float64)
    both_m = np.flatnonzero((c_cnt > 0) & (r_cnt > 0))
    if both_m.size:
        max_r = int(r_cnt[both_m].max())
        max_c = int(c_cnt[both_m].max())
        nb = int(both_m.size)
        rc_idx = np.full((nb, max_r), -1, dtype=np.int32)
        rc_val = np.zeros((nb, max_r), dtype=np.float64)
        cc_idx = np.full((nb, max_c), -1, dtype=np.int32)
        cc_val = np.zeros((nb, max_c), dtype=np.float64)
        for k in range(max_r):
            m_ok = r_cnt[both_m] > k
            pos = r_rb[both_m[m_ok]] + k
            rc_idx[m_ok, k] = r_cols[pos]
            rc_val[m_ok, k] = r_vals[pos]
        for k in range(max_c):
            m_ok = c_cnt[both_m] > k
            pos = c_rb[both_m[m_ok]] + k
            cc_idx[m_ok, k] = c_cols[pos]
            cc_val[m_ok, k] = c_vals[pos]
        for kr in range(max_r):
            ri, rv = rc_idx[:, kr], rc_val[:, kr]
            mr = ri >= 0
            for kc in range(max_c):
                ci = cc_idx[:, kc]
                m2 = mr & (ci >= 0)
                if m2.any():
                    np.add.at(h_rc, (ri[m2], ci[m2]), rv[m2] * cc_val[m2, kc])

    # Build tail diagonal D_r and merged sparse off-diagonal Off_rr.
    diag_xx = np.bincount(r_cols, weights=r_vals * r_vals, minlength=n_r)
    diag_r = diag_xx + lam
    inv_dr = 1.0 / diag_r
    off_i = np.empty(0, dtype=np.int32)
    off_j = np.empty(0, dtype=np.int32)
    off_v = np.empty(0, dtype=np.float64)
    has_r2 = np.flatnonzero(r_cnt >= 2)
    if has_r2.size:
        n2 = int(has_r2.size)
        max_r2 = int(r_cnt[has_r2].max())
        r2_idx = np.full((n2, max_r2), -1, dtype=np.int32)
        r2_val = np.zeros((n2, max_r2), dtype=np.float64)
        for k in range(max_r2):
            m_ok = r_cnt[has_r2] > k
            pos = r_rb[has_r2[m_ok]] + k
            r2_idx[m_ok, k] = r_cols[pos]
            r2_val[m_ok, k] = r_vals[pos]
        oil, ojl, ovl = [], [], []
        for a in range(max_r2):
            ia, va = r2_idx[:, a], r2_val[:, a]
            ma = ia >= 0
            for b in range(a + 1, max_r2):
                ib, vb = r2_idx[:, b], r2_val[:, b]
                mab = ma & (ib >= 0)
                if mab.any():
                    ia_m, ib_m, pv = ia[mab], ib[mab], va[mab] * vb[mab]
                    oil.append(ia_m); ojl.append(ib_m); ovl.append(pv)
                    oil.append(ib_m); ojl.append(ia_m); ovl.append(pv)
        if oil:
            oi, oj, ov = np.concatenate(oil), np.concatenate(ojl), np.concatenate(ovl)
            okey = oi.astype(np.int64) * n_r + oj
            o_ord = np.argsort(okey)
            okey_s, ov_s = okey[o_ord], ov[o_ord]
            ob = np.flatnonzero(okey_s[1:] != okey_s[:-1]) + 1
            os_st = np.concatenate(([0], ob))
            u_key = okey_s[os_st]
            off_i = (u_key // n_r).astype(np.int32)
            off_j = (u_key % n_r).astype(np.int32)
            off_v = np.add.reduceat(ov_s, os_st)

    # 2nd-order tail solve Z = D_r^-1 (H_rc - Off_rr D_r^-1 H_rc) via L2-chunked sparse X_R^T (X_R Z0).
    z_mat = inv_dr[:, None] * h_rc
    has_r1 = np.flatnonzero(r_cnt >= 1)
    if has_r1.size:
        n1 = int(has_r1.size)
        max_r1 = int(r_cnt[has_r1].max())
        r1_idx = np.zeros((n1, max_r1), dtype=np.int32)
        r1_val = np.zeros((n1, max_r1), dtype=np.float64)
        for k in range(max_r1):
            m_ok = r_cnt[has_r1] > k
            pos = r_rb[has_r1[m_ok]] + k
            r1_idx[m_ok, k] = r_cols[pos]
            r1_val[m_ok, k] = r_vals[pos]
        r_ord_c = np.lexsort((r_rows, r_cols))
        rc_s, rr_s, rv_s = r_cols[r_ord_c], r_rows[r_ord_c], r_vals[r_ord_c]
        m_to_n1 = np.full(n_m, -1, dtype=np.int32)
        m_to_n1[has_r1] = np.arange(n1, dtype=np.int32)
        rr_comp = m_to_n1[rr_s]
        rc_b = np.searchsorted(rc_s, np.arange(n_r + 1))
        rc_cnt = rc_b[1:] - rc_b[:-1]
        rt_mid = np.zeros((n_r, core_min_gp), dtype=np.int32)
        rt_val = np.zeros((n_r, core_min_gp), dtype=np.float64)
        for k in range(core_min_gp):
            ok = rc_cnt > k
            pos = rc_b[:-1][ok] + k
            rt_mid[ok, k] = rr_comp[pos]
            rt_val[ok, k] = rv_s[pos]
        z_next = np.empty_like(z_mat)
        for c0 in range(0, n_c, BT_SCHUR_CHUNK_COLS):
            c1 = min(n_c, c0 + BT_SCHUR_CHUNK_COLS)
            zb = z_mat[:, c0:c1]
            u_buf = r1_val[:, 0:1] * zb[r1_idx[:, 0]]
            for k in range(1, max_r1):
                u_buf += r1_val[:, k : k + 1] * zb[r1_idx[:, k]]
            oz = -diag_xx[:, None] * zb
            for k in range(core_min_gp):
                oz += rt_val[:, k : k + 1] * u_buf[rt_mid[:, k]]
            z_next[:, c0:c1] = inv_dr[:, None] * (h_rc[:, c0:c1] - oz)
        z_mat = z_next

    s_mat = h_cc - h_rc.T @ z_mat
    s_mat = 0.5 * (s_mat + s_mat.T)
    if not np.all(np.diag(s_mat) > 0.0):
        return None
    try:
        s_inv = np.linalg.inv(s_mat)
    except np.linalg.LinAlgError:
        return None
    cov_core = np.diag(s_inv)
    upper_bound = (1.0 / lam) * (1.0 + 1e-6)
    if not (np.all(np.isfinite(cov_core)) and np.all((cov_core > 0.0) & (cov_core <= upper_bound))):
        return None

    t2_d = np.bincount(off_i, weights=(off_v * off_v) * inv_dr[off_j], minlength=n_r) if off_i.size else np.zeros(n_r)
    hrr_inv_diag = inv_dr + (inv_dr * inv_dr) * t2_d
    cov_tail = hrr_inv_diag + np.sum((z_mat @ s_inv) * z_mat, axis=1)
    if not (np.all(np.isfinite(cov_tail)) and np.all((cov_tail > 0.0) & (cov_tail <= upper_bound))):
        return None

    cov = np.empty(n_p, dtype=np.float64)
    cov[core_idx] = cov_core
    cov[tail_idx] = cov_tail
    return np.maximum(0.0, cov)


def rapm_schur_cov_diag(
    gram: np.ndarray,
    mu: np.ndarray,
    n_obs: int,
    n_p: int,
    alpha: float,
    cand_idx: np.ndarray,
    *,
    min_tail: int = RAPM_SCHUR_MIN_TAIL,
) -> np.ndarray | None:
    """Compute diag((A^-1)_cand) via 2nd-order block Schur complement on A = XtX - n mu mu^T + alpha I."""
    n_cols = int(gram.shape[0])
    c_arr = np.asarray(cand_idx, dtype=np.int32)
    if alpha <= 0.0 or c_arr.size == 0 or c_arr.size >= n_cols:
        return None
    extra = np.arange(n_p, n_cols, dtype=np.int32)
    core = np.concatenate([c_arr, extra]) if extra.size else c_arr
    core_mask = np.zeros(n_cols, dtype=bool)
    core_mask[core] = True
    tail = np.flatnonzero(~core_mask)
    if tail.size < min_tail or core.size * 2 > n_cols:
        return None

    mu_c, mu_r = mu[core], mu[tail]
    a_cc = gram[np.ix_(core, core)] - n_obs * np.outer(mu_c, mu_c)
    a_cc[np.diag_indices(len(core))] += alpha
    a_rc = gram[np.ix_(tail, core)] - n_obs * np.outer(mu_r, mu_c)
    diag_r = np.diag(gram)[tail] - n_obs * (mu_r * mu_r) + alpha
    if not np.all(diag_r > 0.0):
        return None
    inv_dr = 1.0 / diag_r

    z0 = inv_dr[:, None] * a_rc
    g_rr = gram[np.ix_(tail, tail)]
    az0 = g_rr @ z0 - n_obs * np.outer(mu_r, mu_r @ z0)
    oz0 = az0 - (diag_r - alpha)[:, None] * z0
    z_mat = z0 - inv_dr[:, None] * oz0

    s_mat = a_cc - a_rc.T @ z_mat
    s_mat = 0.5 * (s_mat + s_mat.T)
    if not np.all(np.diag(s_mat) > 0.0):
        return None
    try:
        s_inv = np.linalg.inv(s_mat)
    except np.linalg.LinAlgError:
        return None
    cov_cand = np.diag(s_inv)[: len(c_arr)]
    upper_bound = (1.0 / alpha) * (1.0 + 1e-6)
    if not (np.all(np.isfinite(cov_cand)) and np.all((cov_cand > 0.0) & (cov_cand <= upper_bound))):
        return None

    cov_diag = np.zeros(n_p, dtype=np.float64)
    cov_diag[c_arr] = cov_cand
    return cov_diag
