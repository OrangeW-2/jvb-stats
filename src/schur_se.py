"""Block Schur-complement + Hybrid Hub/Ego standard-error solvers for Bradley-Terry and Rally RAPM.

Replaces O(N^3) dense inversions over all players/matches with a sparse Hybrid
Hub-Schur + Batched Local Ego-Graph solver over the sparse Gram graph, with
strict SPD/bound invariants and automatic exact fallback.
"""

from __future__ import annotations

from typing import Any

import numpy as np

BT_SCHUR_MIN_PLAYERS = 1200
BT_SCHUR_HUB_N = 350
BT_SCHUR_EGO_K = 10
RAPM_SCHUR_MIN_TAIL = 500
RAPM_SCHUR_HUB_N = 1200
RAPM_SCHUR_EGO_K = 12
_TT_CHUNK_COLS = 128


def _sparse_tt_off_matmul(
    n_t: int,
    tt_r: np.ndarray,
    tt_c: np.ndarray,
    tt_v: np.ndarray,
    z0: np.ndarray,
    mu_t: np.ndarray | None = None,
    n_obs: int = 0,
) -> np.ndarray:
    """Compute Off_tt @ z0 sparsely in float32 chunks without materializing dense (n_t x n_t)."""
    n_hc = z0.shape[1]
    oz = np.zeros((n_t, n_hc), dtype=np.float64)
    if tt_r.size:
        # Build symmetric CSR row slices only once via sorted (r, c) or direct bincount over float64/32.
        # Only ~20k-50k tail-tail edges: fast row-padded scatter-gather when max degree is small,
        # otherwise compact CSR loop over columns.
        adj_r = np.concatenate([tt_r, tt_c])
        adj_c = np.concatenate([tt_c, tt_r])
        adj_v = np.concatenate([tt_v, tt_v])
        deg = np.bincount(adj_r, minlength=n_t)
        active_t = np.flatnonzero(deg > 0)
        if active_t.size:
            max_deg = int(deg[active_t].max())
            if max_deg <= 32:
                # Vectorized padded gather-multiply-sum in L2-friendly column chunks (zero Python col loop!).
                order = np.argsort(adj_r, kind="stable")
                ar_s, ac_s, av_s = adj_r[order], adj_c[order], adj_v[order]
                t_loc = np.full(n_t, -1, dtype=np.int32)
                t_loc[active_t] = np.arange(active_t.size, dtype=np.int32)
                aloc = t_loc[ar_s]
                deg_a = deg[active_t]
                starts = np.cumsum(deg_a, dtype=np.int64) - deg_a
                offs = np.arange(ar_s.size, dtype=np.int64) - np.repeat(starts, deg_a)
                nbr_c = np.zeros((active_t.size, max_deg), dtype=np.int32)
                nbr_v = np.zeros((active_t.size, max_deg), dtype=np.float32)
                nbr_c[aloc, offs] = ac_s
                nbr_v[aloc, offs] = av_s.astype(np.float32)
                z32 = z0.astype(np.float32, copy=False)
                for c0 in range(0, n_hc, _TT_CHUNK_COLS):
                    c1 = min(n_hc, c0 + _TT_CHUNK_COLS)
                    zb = z32[:, c0:c1]
                    acc = nbr_v[:, 0:1] * zb[nbr_c[:, 0]]
                    for k in range(1, max_deg):
                        acc += nbr_v[:, k : k + 1] * zb[nbr_c[:, k]]
                    oz[active_t, c0:c1] = acc
            else:
                for col in range(n_hc):
                    zc = z0[:, col]
                    oz[:, col] = (
                        np.bincount(tt_r, weights=tt_v * zc[tt_c], minlength=n_t)
                        + np.bincount(tt_c, weights=tt_v * zc[tt_r], minlength=n_t)
                    )
    if mu_t is not None and n_obs > 0:
        oz -= n_obs * np.outer(mu_t, mu_t @ z0)
        oz += (n_obs * (mu_t * mu_t))[:, None] * z0
    return oz


def hybrid_hub_ego_cov_diag(
    n_p: int,
    diag_a: np.ndarray,
    gr: np.ndarray,
    gc: np.ndarray,
    gv: np.ndarray,
    target_idx: np.ndarray,
    upper_bound: float,
    *,
    n_hub: int = RAPM_SCHUR_HUB_N,
    ego_k: int = RAPM_SCHUR_EGO_K,
    mu: np.ndarray | None = None,
    n_obs: int = 0,
    x_ex: np.ndarray | None = None,
    ex_diag: float = 0.0,
) -> np.ndarray | None:
    """Compute diag((A^-1)_target) via exact Hub Schur + Batched Local Ego-Graph on tail targets."""
    if n_p <= 0 or target_idx.size == 0 or n_hub >= n_p - 1:
        return None
    d_eff = diag_a.astype(np.float64, copy=True)
    if mu is not None and n_obs > 0:
        d_eff -= n_obs * (mu[:n_p] ** 2)
    if not np.all(d_eff > 0.0):
        return None
    inv_d = 1.0 / d_eff

    # Select hubs by exact 2nd-order Neumann coupling ratio (captures both high-volume hubs & tight stacks).
    t2 = np.bincount(gr, weights=(gv * gv) * inv_d[gc], minlength=n_p) if gr.size else np.zeros(n_p, dtype=np.float64)
    if gr.size:
        t2 += np.bincount(gc, weights=(gv * gv) * inv_d[gr], minlength=n_p)
    if x_ex is not None and ex_diag > 0.0:
        ex_eff = ex_diag - (n_obs * (mu[n_p] ** 2) if mu is not None and n_obs > 0 else 0.0)
        if ex_eff <= 0.0:
            return None
        t2 += (x_ex * x_ex) / ex_eff
    ratio = t2 * inv_d

    n_h = min(int(n_hub), n_p - 1)
    hub_idx = np.argpartition(ratio, -n_h)[-n_h:].astype(np.int32)
    is_hub = np.zeros(n_p, dtype=bool)
    is_hub[hub_idx] = True
    tail_idx = np.flatnonzero(~is_hub).astype(np.int32)
    n_t = int(tail_idx.size)
    if n_t == 0:
        return None

    h_map = np.full(n_p, -1, dtype=np.int32)
    h_map[hub_idx] = np.arange(n_h, dtype=np.int32)
    t_map = np.full(n_p, -1, dtype=np.int32)
    t_map[tail_idx] = np.arange(n_t, dtype=np.int32)

    hr, hc = is_hub[gr], is_hub[gc]
    m_hh = hr & hc
    m_ht1 = hr & (~hc)
    m_ht2 = (~hr) & hc
    m_tt = (~hr) & (~hc)

    a_hh = np.zeros((n_h, n_h), dtype=np.float64)
    a_hh[np.arange(n_h), np.arange(n_h)] = diag_a[hub_idx]
    if m_hh.any():
        r_hh, c_hh, v_hh = h_map[gr[m_hh]], h_map[gc[m_hh]], gv[m_hh]
        a_hh[r_hh, c_hh] += v_hh
        a_hh[c_hh, r_hh] += v_hh

    a_th = np.zeros((n_t, n_h), dtype=np.float64)
    if m_ht1.any():
        a_th[t_map[gc[m_ht1]], h_map[gr[m_ht1]]] += gv[m_ht1]
    if m_ht2.any():
        a_th[t_map[gr[m_ht2]], h_map[gc[m_ht2]]] += gv[m_ht2]

    if x_ex is not None:
        a_hh_e = np.zeros((n_h + 1, n_h + 1), dtype=np.float64)
        a_hh_e[:n_h, :n_h] = a_hh
        a_hh_e[:n_h, n_h] = x_ex[hub_idx]
        a_hh_e[n_h, :n_h] = x_ex[hub_idx]
        a_hh_e[n_h, n_h] = ex_diag
        a_th_e = np.empty((n_t, n_h + 1), dtype=np.float64)
        a_th_e[:, :n_h] = a_th
        a_th_e[:, n_h] = x_ex[tail_idx]
        a_hh, a_th = a_hh_e, a_th_e

    mu_t = None
    if mu is not None and n_obs > 0:
        mu_h = np.append(mu[hub_idx], mu[n_p]) if x_ex is not None else mu[hub_idx]
        mu_t = mu[tail_idx]
        a_hh -= n_obs * np.outer(mu_h, mu_h)
        a_th -= n_obs * np.outer(mu_t, mu_h)

    inv_dt = inv_d[tail_idx]
    tt_r = t_map[gr[m_tt]]
    tt_c = t_map[gc[m_tt]]
    tt_v = gv[m_tt]

    z0 = inv_dt[:, None] * a_th
    if tt_r.size or (mu_t is not None and n_obs > 0):
        oz = _sparse_tt_off_matmul(n_t, tt_r, tt_c, tt_v, z0, mu_t=mu_t, n_obs=n_obs)
        z_mat = z0 - inv_dt[:, None] * oz
    else:
        z_mat = z0

    # float32 BLAS3 for (n_hc x n_t) @ (n_t x n_hc) saves ~3x with <1e-5 relative difference.
    s_mat = a_hh - (a_th.astype(np.float32).T @ z_mat.astype(np.float32)).astype(np.float64)
    s_mat = 0.5 * (s_mat + s_mat.T)
    if not np.all(np.diag(s_mat) > 0.0):
        return None
    try:
        s_inv = np.linalg.inv(s_mat)
    except np.linalg.LinAlgError:
        return None

    cov_hub = np.diag(s_inv)[:n_h]
    if not (np.all(np.isfinite(cov_hub)) and np.all((cov_hub > 0.0) & (cov_hub <= upper_bound))):
        return None

    cov = np.zeros(n_p, dtype=np.float64)
    cov[hub_idx] = cov_hub

    tgt_tail_global = target_idx[~is_hub[target_idx]]
    if tgt_tail_global.size:
        tgt_tail_loc = t_map[tgt_tail_global]
        z_sub = z_mat[tgt_tail_loc].astype(np.float32)
        hub_schur_term = np.sum((z_sub @ s_inv.astype(np.float32)) * z_sub, axis=1).astype(np.float64)

        if tt_r.size and ego_k > 0:
            adj_r = np.concatenate([tt_r, tt_c])
            adj_c = np.concatenate([tt_c, tt_r])
            adj_v = np.concatenate([tt_v, tt_v])
            ek = adj_r.astype(np.int64) * n_t + adj_c
            ord_rc = np.argsort(ek)
            ek_s = ek[ord_rc]
            ar_s, ac_s, av_s = adj_r[ord_rc], adj_c[ord_rc], adj_v[ord_rc]
            row_ptr = np.searchsorted(ar_s, np.arange(n_t + 1, dtype=np.int32))

            n_tt_tgt = int(tgt_tail_loc.size)
            k_nbr = int(ego_k)
            m_dim = k_nbr + 1
            nodes = np.full((n_tt_tgt, m_dim), -1, dtype=np.int32)
            nodes[:, 0] = tgt_tail_loc
            t2_tt_all = np.bincount(adj_r, weights=(adj_v * adj_v) * inv_dt[adj_c], minlength=n_t)
            t2_in = np.zeros(n_tt_tgt, dtype=np.float64)

            for bi in range(n_tt_tgt):
                u = int(tgt_tail_loc[bi])
                st, en = int(row_ptr[u]), int(row_ptr[u + 1])
                deg = en - st
                if deg == 0:
                    continue
                nc_u, nv_u = ac_s[st:en], av_s[st:en]
                if deg <= k_nbr:
                    nodes[bi, 1 : 1 + deg] = nc_u
                    t2_in[bi] = float(np.dot(nv_u * nv_u, inv_dt[nc_u]))
                else:
                    sc = (nv_u * nv_u) * inv_dt[nc_u]
                    top = np.argpartition(sc, -k_nbr)[-k_nbr:]
                    nodes[bi, 1 : 1 + k_nbr] = nc_u[top]
                    t2_in[bi] = float(sc[top].sum())

            valid_n = nodes >= 0
            nodes_cl = np.where(valid_n, nodes, 0)
            q_r = np.broadcast_to(nodes_cl[:, :, None], (n_tt_tgt, m_dim, m_dim))
            q_c = np.broadcast_to(nodes_cl[:, None, :], (n_tt_tgt, m_dim, m_dim))
            q_valid = valid_n[:, :, None] & valid_n[:, None, :] & (q_r != q_c)
            q_keys = q_r[q_valid].astype(np.int64) * n_t + q_c[q_valid]
            pos = np.searchsorted(ek_s, q_keys)
            pos_cl = np.minimum(pos, ek_s.size - 1)
            hit = (pos < ek_s.size) & (ek_s[pos_cl] == q_keys)

            g_sub = np.zeros((n_tt_tgt, m_dim, m_dim), dtype=np.float64)
            g_sub[q_valid] = np.where(hit, av_s[pos_cl], 0.0)
            if mu_t is not None and n_obs > 0:
                mu_sub = np.where(valid_n, mu_t[nodes_cl], 0.0)
                g_sub -= n_obs * (mu_sub[:, :, None] * mu_sub[:, None, :])
            g_sub[:, np.arange(m_dim), np.arange(m_dim)] = np.where(valid_n, d_eff[tail_idx[nodes_cl]], 1.0)
            rhs = np.zeros((n_tt_tgt, m_dim, 1), dtype=np.float64)
            rhs[:, 0, 0] = 1.0
            try:
                att_inv_ii = np.linalg.solve(g_sub, rhs)[:, 0, 0]
            except np.linalg.LinAlgError:
                return None
            t2_rem = np.maximum(0.0, t2_tt_all[tgt_tail_loc] - t2_in)
            att_inv_ii = att_inv_ii + (inv_dt[tgt_tail_loc] ** 2) * t2_rem
        else:
            t2_tt = (
                np.bincount(tt_r, weights=(tt_v * tt_v) * inv_dt[tt_c], minlength=n_t)
                + np.bincount(tt_c, weights=(tt_v * tt_v) * inv_dt[tt_r], minlength=n_t)
                if tt_r.size
                else np.zeros(n_t, dtype=np.float64)
            )
            att_inv_ii = inv_dt[tgt_tail_loc] + (inv_dt[tgt_tail_loc] ** 2) * t2_tt[tgt_tail_loc]

        cov_tail = att_inv_ii + hub_schur_term
        if not (np.all(np.isfinite(cov_tail)) and np.all((cov_tail > 0.0) & (cov_tail <= upper_bound))):
            return None
        cov[tgt_tail_global] = cov_tail

    return np.maximum(0.0, cov)


def bt_schur_cov_diag(
    x_mat: Any,
    sw: np.ndarray,
    lam: float,
    *,
    core_min_gp: int = 4,
    min_players: int = BT_SCHUR_MIN_PLAYERS,
) -> np.ndarray | None:
    """Compute diag((S^T S + lam I)^-1) via Hybrid Hub-Schur + Ego-Graph, or None for exact fallback."""
    import fast_ml

    del core_min_gp
    n_m, n_p = int(x_mat.n_rows), int(x_mat.n_cols)
    if lam <= 0.0 or n_p <= min_players or x_mat.rows.size == 0:
        return None
    xw = fast_ml.SparseMat(
        n_m,
        x_mat.n_sparse,
        x_mat.rows,
        x_mat.cols,
        x_mat.vals * sw[x_mat.rows],
        col2d=x_mat.col2d,
        val2d=x_mat.val2d * sw[:, None],
    )
    sg = fast_ml.build_sparse_gram(xw)
    return hybrid_hub_ego_cov_diag(
        n_p,
        sg.diag + lam,
        sg.gr,
        sg.gc,
        sg.gv,
        np.arange(n_p, dtype=np.int32),
        upper_bound=(1.0 / lam) * (1.0 + 1e-6),
        n_hub=min(BT_SCHUR_HUB_N, max(20, n_p // 3)),
        ego_k=BT_SCHUR_EGO_K,
    )


def rapm_sparse_schur_cov_diag(
    sg_p: Any,
    x_ex: np.ndarray | None,
    ex_sq: float,
    mu: np.ndarray,
    n_obs: int,
    n_p: int,
    alpha: float,
    cand_idx: np.ndarray,
) -> np.ndarray | None:
    """Compute diag((A^-1)_cand) directly from SparseGram + extra column via Hybrid Hub-Schur + Ego."""
    c_arr = np.asarray(cand_idx, dtype=np.int32)
    if alpha <= 0.0 or c_arr.size == 0 or n_p <= RAPM_SCHUR_HUB_N + RAPM_SCHUR_MIN_TAIL:
        return None
    return hybrid_hub_ego_cov_diag(
        n_p,
        sg_p.diag[:n_p] + alpha,
        sg_p.gr,
        sg_p.gc,
        sg_p.gv,
        c_arr,
        upper_bound=(1.0 / alpha) * (1.0 + 1e-6),
        n_hub=RAPM_SCHUR_HUB_N,
        ego_k=RAPM_SCHUR_EGO_K,
        mu=mu,
        n_obs=n_obs,
        x_ex=x_ex,
        ex_diag=(ex_sq + alpha) if x_ex is not None else 0.0,
    )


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
    """Compute diag((A^-1)_cand) from dense Gram via Hybrid Hub-Schur + Ego (or 2nd-order Schur fallback)."""
    n_cols = int(gram.shape[0])
    c_arr = np.asarray(cand_idx, dtype=np.int32)
    if alpha <= 0.0 or c_arr.size == 0 or c_arr.size >= n_cols:
        return None
    # Large sparse graphs (>1800 players): extract upper-tri nonzeros once and run Hybrid Hub-Schur + Ego.
    if n_p > RAPM_SCHUR_HUB_N + min_tail and c_arr.size > RAPM_SCHUR_HUB_N:
        g_p = gram[:n_p, :n_p]
        gr, gc = np.nonzero(np.triu(g_p, k=1))
        gv = g_p[gr, gc]
        x_ex = gram[:n_p, n_p] if n_cols == n_p + 1 else None
        ex_diag = float(gram[n_p, n_p] + alpha) if n_cols == n_p + 1 else 0.0
        cov = hybrid_hub_ego_cov_diag(
            n_p,
            np.diag(g_p) + alpha,
            gr.astype(np.int32),
            gc.astype(np.int32),
            gv,
            c_arr,
            upper_bound=(1.0 / alpha) * (1.0 + 1e-6),
            n_hub=RAPM_SCHUR_HUB_N,
            ego_k=RAPM_SCHUR_EGO_K,
            mu=mu,
            n_obs=n_obs,
            x_ex=x_ex,
            ex_diag=ex_diag,
        )
        if cov is not None:
            return cov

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
