"""Markov state-value kernels and vectorized Libero threat feature builders."""

from __future__ import annotations

import numpy as np

MARKOV_BIN_NAMES = ("float", "all", "base", "low", "mid", "high")


def make_bin_arrays(
    cuts: list[tuple[float, float] | None], n_k: int
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Pack per-kind power cutoffs into flat vectorized threshold arrays."""
    has_q = np.zeros(n_k, dtype=bool)
    eq_q = np.zeros(n_k, dtype=bool)
    q33 = np.zeros(n_k, dtype=np.float64)
    q67 = np.zeros(n_k, dtype=np.float64)
    for ki, q in enumerate(cuts):
        if q is not None:
            has_q[ki] = True
            q33[ki], q67[ki] = q
            eq_q[ki] = q[0] == q[1]
    return has_q, eq_q, q33, q67


def vec_power_bins(
    c_kind: np.ndarray,
    c_is_flt: np.ndarray,
    c_pow: np.ndarray,
    has_q: np.ndarray,
    eq_q: np.ndarray,
    q33: np.ndarray,
    q67: np.ndarray,
) -> np.ndarray:
    """Vectorized power-bin ID assignment matching _bin_power_val (0..5)."""
    hq = has_q[c_kind]
    eq = eq_q[c_kind]
    le33 = c_pow <= q33[c_kind]
    le67 = c_pow <= q67[c_kind]
    pb = np.ones(c_kind.shape[0], dtype=np.int32)
    if hq.any():
        pb[hq] = np.where(
            eq[hq],
            np.where(le33[hq], 2, 5),
            np.where(le33[hq], 3, np.where(le67[hq], 4, 5)),
        )
    pb[c_is_flt] = 0
    return pb


def prep_markov_kinds(
    c_fold: np.ndarray,
    c_kind: np.ndarray,
    c_is_flt: np.ndarray,
    c_pow: np.ndarray,
    c_is_last: np.ndarray,
    n_k: int,
) -> list[tuple[np.ndarray, np.ndarray]]:
    """Pre-sort non-terminal non-float powers per kind once so fold cutoffs skip np.partition."""
    nt_nf = (~c_is_last) & (~c_is_flt)
    if not nt_nf.any():
        return [(np.empty(0, dtype=np.float64), np.empty(0, dtype=np.int32)) for _ in range(n_k)]
    ks = c_kind[nt_nf]; ps = c_pow[nt_nf]; fs = c_fold[nt_nf]
    order = np.lexsort((ps, ks))
    ks_s = ks[order]; ps_s = ps[order]; fs_s = fs[order]
    starts = np.searchsorted(ks_s, np.arange(n_k, dtype=ks_s.dtype))
    ends = np.searchsorted(ks_s, np.arange(1, n_k + 1, dtype=ks_s.dtype))
    return [(ps_s[int(s):int(e)], fs_s[int(s):int(e)]) for s, e in zip(starts, ends)]


def eval_markov_fold(
    c_fold: np.ndarray, c_kind: np.ndarray, c_t: np.ndarray, c_is_flt: np.ndarray, c_pow: np.ndarray,
    c_is_last: np.ndarray, c_won: np.ndarray, c_is_first: np.ndarray, c_same_prev: np.ndarray,
    r_fold: np.ndarray, r_first_won: np.ndarray, n_k: int, fold: int, eval_mask: np.ndarray,
    m_hier: tuple[float, float, float] = (5.0, 20.0, 40.0), kind_cache: list[tuple[np.ndarray, np.ndarray]] | None = None,
) -> np.ndarray:
    """Fit leave-one-fold-out Markov state values and evaluate EPA on eval_mask."""
    tr_r = r_fold != fold
    sub_f = fold if bool(tr_r.any()) else -1
    nt_tr = ~c_is_last if sub_f < 0 else ((~c_is_last) & (c_fold != sub_f))

    k_tr = c_kind[nt_tr]
    won_tr = c_won[nt_tr]
    cuts: list[tuple[float, float] | None] = []
    if kind_cache is not None:
        for ki in range(n_k):
            kp, kf = kind_cache[ki]
            vals = kp if sub_f < 0 else kp[kf != sub_f]
            cuts.append(None if vals.size < 30 else (float(vals[vals.size // 3]), float(vals[(2 * vals.size) // 3])))
    else:
        pow_tr = c_pow[nt_tr]; nonflt_tr = ~c_is_flt[nt_tr]
        for ki in range(n_k):
            vals = pow_tr[(k_tr == ki) & nonflt_tr]
            if vals.size < 30:
                cuts.append(None)
            else:
                part = np.partition(vals, (vals.size // 3, (2 * vals.size) // 3))
                cuts.append((float(part[vals.size // 3]), float(part[(2 * vals.size) // 3])))

    has_q, eq_q, q33, q67 = make_bin_arrays(cuts, n_k)
    pb_tr = vec_power_bins(k_tr, c_is_flt[nt_tr], c_pow[nt_tr], has_q, eq_q, q33, q67)

    m1, m2, m3 = m_hier
    ck_n = np.bincount(k_tr, minlength=n_k).astype(np.float64)
    ck_w = np.bincount(k_tr, weights=won_tr, minlength=n_k)
    vk = (ck_w + m1 * 0.5) / (ck_n + m1)

    kt_tr = k_tr * 4 + c_t[nt_tr]
    ckt_n = np.bincount(kt_tr, minlength=n_k * 4).astype(np.float64)
    ckt_w = np.bincount(kt_tr, weights=won_tr, minlength=n_k * 4)
    vkt = (ckt_w + m2 * np.repeat(vk, 4)) / (ckt_n + m2)

    st_tr = kt_tr * 6 + pb_tr
    cst_n = np.bincount(st_tr, minlength=n_k * 24).astype(np.float64)
    cst_w = np.bincount(st_tr, weights=won_tr, minlength=n_k * 24)
    val_lut = ((cst_w + m3 * np.repeat(vkt, 6)) / (cst_n + m3)).reshape(n_k, 4, 6)

    sn = int(r_first_won.size) if sub_f < 0 else int(tr_r.sum())
    sw = float(r_first_won.sum()) if sub_f < 0 else float(r_first_won[tr_r].sum())
    v_start = sw / sn if sn else 0.5

    ek = c_kind[eval_mask]
    elast = c_is_last[eval_mask]
    if sub_f >= 0 and np.array_equal(eval_mask, c_fold != sub_f):
        pb_ev = np.empty(ek.size, dtype=np.int32)
        pb_ev[~elast] = pb_tr
        pb_ev[elast] = 0
    else:
        pb_ev = vec_power_bins(ek, c_is_flt[eval_mask], c_pow[eval_mask], has_q, eq_q, q33, q67)
    va = val_lut[ek, c_t[eval_mask], pb_ev]
    va[elast] = c_won[eval_mask][elast]
    v_prev = np.empty_like(va)
    if va.size > 1:
        v_prev[1:] = va[:-1]
    v_prev[c_is_first[eval_mask]] = v_start
    vb = np.where(c_same_prev[eval_mask], v_prev, 1.0 - v_prev)
    return va - vb


def build_libero_threat_features(
    kind_arr: np.ndarray,
    is_flt: np.ndarray,
    powers: np.ndarray,
    su_kind_arr: np.ndarray,
    su_pows: np.ndarray,
    net_cross: np.ndarray,
    is_5v5: np.ndarray,
) -> np.ndarray:
    """Vectorized Libero threat feature builder for columns 0..30."""
    n = int(kind_arr.shape[0])
    x = np.zeros((n, 31), dtype=np.float64)
    if n == 0:
        return x
    has_p = np.isfinite(powers)
    p = np.where(has_p, powers, 0.0)
    p2 = p * p
    sp1 = np.maximum(0.0, p - 1.0)
    sp2 = np.maximum(0.0, p - 1.2)
    is_srv = (kind_arr == 0).astype(np.float64)
    is_att = (kind_arr == 1).astype(np.float64)
    x[:, 0] = is_srv
    x[:, 1] = is_att
    x[:, 2] = (kind_arr == 2).astype(np.float64)
    x[:, 3] = (kind_arr == 3).astype(np.float64)
    x[:, 4] = is_flt.astype(np.float64)
    x[:, 5] = has_p.astype(np.float64)
    x[:, 6] = p
    x[:, 7] = p2
    x[:, 8] = sp1
    x[:, 9] = sp2
    x[:, 10] = is_srv * p
    x[:, 11] = is_srv * p2
    x[:, 12] = is_srv * sp1
    x[:, 13] = is_srv * sp2
    x[:, 14] = is_att * p
    x[:, 15] = is_att * p2
    x[:, 16] = is_att * sp1
    x[:, 17] = is_att * sp2
    is_set_su = su_kind_arr == 1
    x[:, 18] = is_set_su.astype(np.float64)
    x[:, 19] = (su_kind_arr == 2).astype(np.float64)
    x[:, 20] = (su_kind_arr == 3).astype(np.float64)
    has_sp = is_set_su & np.isfinite(su_pows)
    sp = np.where(has_sp, su_pows, 0.0)
    x[:, 21] = has_sp.astype(np.float64)
    x[:, 22] = sp
    x[:, 23] = (has_sp & (sp >= 0.50)).astype(np.float64)
    x[:, 24] = (has_sp & (sp >= 0.95)).astype(np.float64)
    x[:, 25] = (net_cross <= 1).astype(np.float64)
    x[:, 26] = (net_cross == 2).astype(np.float64)
    x[:, 27] = (net_cross == 3).astype(np.float64)
    x[:, 28] = (net_cross >= 4).astype(np.float64)
    x[:, 29] = np.log1p(np.minimum(net_cross, 15))
    x[:, 30] = is_5v5.astype(np.float64)
    return x
