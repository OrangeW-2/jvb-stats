"""Vectorized role-metrics kernels over packed PBP arrays."""

from __future__ import annotations

from collections import Counter, defaultdict

import numpy as np

import archetype_metrics as am
import fast_ml
import pbp_arrays as pa

N_FOLDS = 5


def human_pid_mask(p) -> np.ndarray:
    mask = p.pid_hum
    if mask is None:
        mask = np.array([bool(k) and not k.startswith("CPU::") for k in p.pid_keys], dtype=bool)
        p.pid_hum = mask
    return mask


def _in_sorted(sorted_arr: np.ndarray, values: np.ndarray) -> np.ndarray:
    n = int(sorted_arr.size)
    if n == 0:
        return np.zeros(values.shape[0], dtype=bool)
    idx = np.searchsorted(sorted_arr, values)
    clipped = np.minimum(idx, n - 1)
    return (idx < n) & (sorted_arr[clipped] == values)


def roster_pairs(p, pid_hum: np.ndarray):
    """Return (side, rally, pid) unique human roster pairs per team side."""
    if p.pos_pair is not None and p.neg_pair is not None:
        return p.pos_pair, p.neg_pair
    n_r = p.n_r
    max_m = p.tp_pad.shape[1] if n_r else 0
    if max_m == 0 or n_r == 0:
        e = np.empty(0, dtype=np.int64)
        p.pos_pair, p.neg_pair = e, e
        return e, e
    sids = np.arange(max_m, dtype=np.int32)[None, :]
    rr = np.arange(n_r, dtype=np.int32)[:, None]
    out = []
    for arr, lenarr in ((p.tp_pad, p.tp_len_pad), (p.tn_pad, p.tn_len_pad)):
        mask = sids < lenarr[:, None]
        rows = np.broadcast_to(rr, mask.shape)[mask]
        pids = arr[mask]
        keep = pid_hum[pids]
        key = rows[keep].astype(np.int64) * p.n_pid + pids[keep]
        out.append(pa.unique_sorted(key))
    pos_pair, neg_pair = out
    p.pos_pair, p.neg_pair = pos_pair, neg_pair
    return pos_pair, neg_pair


def _roster_contrib_to_matrix(p, pairs, weights_per_side, n_sess, n_pid, pid_hum):
    """Sum per-rally counts over each roster member keyed by (session, pid)."""
    out = np.zeros(n_sess * n_pid, dtype=np.float64)
    r = (pairs // n_pid).astype(np.int32)
    pid = (pairs % n_pid).astype(np.int32)
    sess = p.r_sess[r]
    w = weights_per_side[r]
    out += np.bincount(sess.astype(np.int64) * n_pid + pid, weights=w, minlength=n_sess * n_pid)
    return out


def find_designated_sets(p, pid_hum: np.ndarray | None = None):
    """Packed equivalent of role_metrics._find_designated_role_sessions (sets only)."""
    if p.desig_sets is not None:
        return p.desig_sets
    if pid_hum is None:
        pid_hum = human_pid_mask(p)
    import role_metrics as rm

    n_sess = len(p.sess_names)
    n_pid = p.n_pid
    c_sess = p.r_sess[p.c_rally]
    c_hum = (p.c_pid >= 0) & pid_hum[np.clip(p.c_pid, 0, n_pid - 1)]
    c_pid_h = p.c_pid[c_hum]
    c_sess_h = c_sess[c_hum]
    c_kind_h = p.c_kind[c_hum]
    c_touch_h = p.c_touch[c_hum]
    c_hum = c_hum
    kind_to_id = p.kind_to_id
    set_id = kind_to_id.get("set", -1)
    spk_ids = [kind_to_id[k] for k in ("attack", "tip") if k in kind_to_id]
    spk_kind_mask = np.zeros(len(p.kinds), dtype=bool)
    for kid in spk_ids:
        spk_kind_mask[kid] = True

    h_r = p.c_rally[c_hum]
    h_pid = c_pid_h
    h_pair = h_r.astype(np.int64) * n_pid + h_pid
    pos_pair, neg_pair = roster_pairs(p, pid_hum)
    in_pos = _in_sorted(pos_pair, h_pair)
    in_neg = _in_sorted(neg_pair, h_pair) & ~in_pos
    h_sess = c_sess_h

    def _sparse_pair_counts(keys_arr: np.ndarray, weights: np.ndarray | None = None):
        if keys_arr.size == 0:
            return np.empty(0, dtype=np.int64), np.empty(0, dtype=np.float64)
        uniq_k, inv = np.unique(keys_arr, return_inverse=True)
        cnt = np.bincount(inv, weights=weights, minlength=uniq_k.size).astype(np.float64)
        return uniq_k, cnt

    def _pair_tm_counts(ev_mask: np.ndarray):
        pos_hit = in_pos[ev_mask]
        neg_hit = in_neg[ev_mask]
        other = ~pos_hit & ~neg_hit
        rc_pos = np.bincount(h_r[ev_mask][pos_hit], minlength=p.n_r).astype(np.float64)
        rc_neg = np.bincount(h_r[ev_mask][neg_hit], minlength=p.n_r).astype(np.float64)
        k_parts: list[np.ndarray] = []
        w_parts: list[np.ndarray] = []
        for pairs, rc in ((pos_pair, rc_pos), (neg_pair, rc_neg)):
            if pairs.size:
                pr = (pairs // n_pid).astype(np.int32)
                pp = (pairs % n_pid).astype(np.int32)
                pw = rc[pr]
                nz = pw > 0
                if nz.any():
                    k_parts.append(p.r_sess[pr[nz]].astype(np.int64) * n_pid + pp[nz])
                    w_parts.append(pw[nz])
        if other.any():
            k_parts.append(h_sess[ev_mask][other].astype(np.int64) * n_pid + h_pid[ev_mask][other])
            w_parts.append(np.ones(int(other.sum()), dtype=np.float64))
        if not k_parts:
            return np.empty(0, dtype=np.int64), np.empty(0, dtype=np.float64)
        return _sparse_pair_counts(np.concatenate(k_parts), np.concatenate(w_parts))

    def _lookup_counts(keys_q: np.ndarray, tm_keys: np.ndarray, tm_vals: np.ndarray) -> np.ndarray:
        if keys_q.size == 0 or tm_keys.size == 0:
            return np.zeros(keys_q.size, dtype=np.float64)
        idx = np.searchsorted(tm_keys, keys_q)
        clipped = np.minimum(idx, tm_keys.size - 1)
        hit = (idx < tm_keys.size) & (tm_keys[clipped] == keys_q)
        return np.where(hit, tm_vals[clipped], 0.0)

    def _to_pairs_keys(keys_sel: np.ndarray):
        return {(p.sess_names[int(k // n_pid)], p.pid_keys[int(k % n_pid)]) for k in keys_sel.tolist()}

    set_ev = (c_kind_h == set_id) & (c_touch_h == 2)
    set_k, p_sets = _sparse_pair_counts(h_sess[set_ev].astype(np.int64) * n_pid + h_pid[set_ev])
    tm_set_k, tm_set_v = _pair_tm_counts(set_ev)
    tm_sets = _lookup_counts(set_k, tm_set_k, tm_set_v)
    set_ratio = np.divide(p_sets, np.maximum(1.0, tm_sets), out=np.zeros_like(p_sets), where=p_sets > 0)
    desig_set_keys = set_k[(p_sets >= rm.SETTER_MIN_SESS_SETS) & (set_ratio >= rm.SETTER_MIN_TEAM_SET_SHARE)]

    att_cand = spk_kind_mask[c_kind_h]
    h_sp_keys = h_sess.astype(np.int64) * n_pid + h_pid
    att_set_hit = _in_sorted(desig_set_keys, h_sp_keys)
    att_ev = att_cand & ~att_set_hit
    att_k, p_att = _sparse_pair_counts(h_sp_keys[att_ev])
    tm_att_k, tm_att_v = _pair_tm_counts(att_ev)
    tm_att = _lookup_counts(att_k, tm_att_k, tm_att_v)
    att_ratio = np.divide(p_att, np.maximum(1.0, tm_att), out=np.zeros_like(p_att), where=p_att > 0)
    desig_spk_keys = att_k[(p_att >= rm.SPIKER_MIN_SESS_ATT) & (att_ratio >= rm.SPIKER_MIN_TEAM_ATT_SHARE)]

    result = (_to_pairs_keys(desig_set_keys), _to_pairs_keys(desig_spk_keys))
    p.desig_sets = result
    return result


def _designation_matrices(p, desig_setters, desig_spikers):
    n_sess = len(p.sess_names)
    n_pid = p.n_pid
    sess_id = {s: i for i, s in enumerate(p.sess_names)}
    k2p = p.key_to_pid
    out = []
    for pairs in (desig_setters, desig_spikers):
        mat = np.zeros((n_sess, n_pid), dtype=bool)
        for sess, key in pairs:
            si = sess_id.get(sess)
            pid = k2p.get(key)
            if si is not None and pid is not None:
                mat[si, pid] = True
        out.append(mat)
    return out


def _fold_array(p, sess_fold):
    fold_of_sess = np.array([int(sess_fold.get(s, 0)) for s in p.sess_names], dtype=np.int32)
    return fold_of_sess[p.r_sess] if p.n_r else np.zeros(0, dtype=np.int32)


def _group_values(fold: np.ndarray, code: np.ndarray, vals: np.ndarray, n_folds: int, max_code: int):
    out: list[dict[int, np.ndarray]] = [dict() for _ in range(n_folds)]
    if fold.size == 0:
        return out
    order = np.lexsort((vals, code, fold))
    f_s = fold[order]
    c_s = code[order]
    v_s = vals[order]
    key = f_s.astype(np.int64) * (max_code + 1) + c_s
    bounds = np.flatnonzero(np.diff(key)) + 1
    starts = np.concatenate(([0], bounds))
    ends = np.concatenate((bounds, [key.size]))
    for s, e in zip(starts, ends):
        out[int(f_s[s])][int(c_s[s])] = v_s[s:e]
    return out


def build_fold_stats(
    p,
    desig_setters,
    desig_spikers,
    std_epas_flat: np.ndarray,
    sess_fold: dict[str, int],
    pid_hum: np.ndarray | None = None,
):
    """Packed equivalent of role_metrics._build_fold_stats (all folds at once)."""
    if pid_hum is None:
        pid_hum = human_pid_mask(p)
    n_folds = N_FOLDS
    n_k = len(p.kinds)
    nk = n_k + 1
    kind_to_id = p.kind_to_id
    serve_id = kind_to_id.get("serve", -1)
    set_id = kind_to_id.get("set", -1)
    r_fold = _fold_array(p, sess_fold)
    c_fold = r_fold[p.c_rally]
    c_hum = (p.c_pid >= 0) & pid_hum[np.clip(p.c_pid, 0, p.n_pid - 1)]
    set_mat, spk_mat = _designation_matrices(p, desig_setters, desig_spikers)
    n_sess = len(p.sess_names)
    c_sess = p.r_sess[p.c_rally]
    c_set = np.zeros(p.n_c, dtype=bool)
    c_spk = np.zeros(p.n_c, dtype=bool)
    c_set[c_hum] = set_mat[c_sess[c_hum], p.c_pid[c_hum]]
    c_spk[c_hum] = spk_mat[c_sess[c_hum], p.c_pid[c_hum]]

    # pow_f: all non-float serves
    pf_mask = ~((p.c_kind == serve_id) & p.c_is_flt)
    pow_groups = _group_values(
        c_fold[pf_mask],
        p.c_kind[pf_mask],
        p.c_pow[pf_mask],
        n_folds,
        n_k,
    )
    pow_f = []
    for fold in range(n_folds):
        d = {}
        for ki, vals in pow_groups[fold].items():
            d[p.kinds[ki]] = vals
        pow_f.append(d)

    # pass-grade / set_nt / lib_pows on libero contacts
    lib_ev = p.c_is_lib
    lib_idx = np.flatnonzero(lib_ev)
    g_lib = p.c_pg[lib_idx].astype(np.int32)
    f_lib = c_fold[lib_idx]
    won_lib = p.c_won[lib_idx].astype(np.float64)
    keep_pg = ~((g_lib == pa.PG_ID["G_overpass_nt"]) & p.c_is_last[lib_idx])
    n_g = len(pa.PG_NAMES)
    pg_w = np.bincount(
        f_lib[keep_pg] * n_g + g_lib[keep_pg], weights=won_lib[keep_pg], minlength=n_folds * n_g
    ).reshape(n_folds, n_g)
    pg_n = np.bincount(
        f_lib[keep_pg] * n_g + g_lib[keep_pg], minlength=n_folds * n_g
    ).reshape(n_folds, n_g)
    pg_f = []
    for fold in range(n_folds):
        d = {}
        for gi, gname in enumerate(pa.PG_NAMES):
            if pg_n[fold, gi] > 0:
                d[gname] = [int(pg_w[fold, gi]), int(pg_n[fold, gi])]
        pg_f.append(d)

    nt_mask = (
        lib_ev
        & ~p.c_is_last
        & ~p.c_is_penult
        & (p.c_next_side == p.c_side)
        & (p.c_next_kind == set_id)
    )
    nt_idx = np.flatnonzero(nt_mask)
    nt_f_fold = c_fold[nt_idx]
    nt_won = p.c_won[nt_idx].astype(np.float64)
    nt_w = np.bincount(nt_f_fold, weights=nt_won, minlength=n_folds).astype(np.float64)
    nt_n = np.bincount(nt_f_fold, minlength=n_folds).astype(np.float64)
    set_nt_f = [[float(nt_w[f]), int(nt_n[f])] for f in range(n_folds)]

    libp_mask = lib_ev & c_hum & ~c_set
    lp_idx = np.flatnonzero(libp_mask)
    lp_g = p.c_pg[lp_idx].astype(np.int64)
    lp_pk = p.c_prev_kind[lp_idx].astype(np.int64)
    lp_flt = p.c_prev_flt[lp_idx].astype(np.int64)
    lp_code = ((lp_g * n_k + lp_pk) * 2 + lp_flt).astype(np.int64)
    lp_groups = _group_values(
        c_fold[lp_idx], lp_code, p.c_prev_pow[lp_idx], n_folds, (n_g * n_k * 2) - 1
    )
    lib_pows = []
    for fold in range(n_folds):
        d = {}
        for code, vals in lp_groups[fold].items():
            flt = code % 2
            t = code // 2
            pk = t % n_k
            g = t // n_k
            d[(pa.PG_NAMES[int(g)], p.kinds[int(pk)], bool(flt))] = vals
        lib_pows.append(d)

    # setter events / set_pows
    set_ev = c_hum & (p.c_touch == 2) & np.isin(p.c_kind, [kind_to_id.get(k, -1) for k in ("set", "dump", "attack", "tip")]) & c_set
    se_idx = np.flatnonzero(set_ev)
    sg_id = p.c_sg[se_idx].astype(np.int64)
    f_se = c_fold[se_idx]
    won_se = p.c_won[se_idx].astype(np.float64)
    n_sg = len(pa.SG_NAMES)
    sg_w = np.bincount(f_se * n_sg + sg_id, weights=won_se, minlength=n_folds * n_sg).reshape(n_folds, n_sg)
    sg_n = np.bincount(f_se * n_sg + sg_id, minlength=n_folds * n_sg).reshape(n_folds, n_sg)
    sg_f = []
    for fold in range(n_folds):
        d = {}
        for gi, gname in enumerate(pa.SG_NAMES):
            if sg_n[fold, gi] > 0:
                d[gname] = [int(sg_w[fold, gi]), int(sg_n[fold, gi])]
        sg_f.append(d)

    se_pos = p.c_pos[se_idx]
    se_same = (se_pos > 0) & (p.c_prev_side[se_idx] == p.c_side[se_idx])
    se_pk = np.where(se_pos > 0, p.c_prev_kind[se_idx], n_k).astype(np.int64)
    se_flt = np.where(se_pos > 0, p.c_prev_flt[se_idx], False).astype(np.int64)
    se_pow = np.where(se_pos > 0, p.c_prev_pow[se_idx], 0.0)
    se_code = (((sg_id * 2 + se_same.astype(np.int64)) * nk + se_pk) * 2 + se_flt).astype(np.int64)
    sp_groups = _group_values(
        f_se, se_code, se_pow, n_folds, (n_sg * 2 * nk * 2) - 1
    )
    set_pows = []
    kind_names_ext = p.kinds + ["none"]
    for fold in range(n_folds):
        d = {}
        for code, vals in sp_groups[fold].items():
            flt = code % 2
            t = code // 2
            pk = t % nk
            t //= nk
            same = t % 2
            sg = t // 2
            d[(pa.SG_NAMES[int(sg)], bool(same), kind_names_ext[int(pk)], bool(flt))] = vals
        set_pows.append(d)

    # spiker EPA stats
    spk_kind_mask = np.zeros(n_k, dtype=bool)
    for kname in ("attack", "tip"):
        kid = kind_to_id.get(kname)
        if kid is not None:
            spk_kind_mask[kid] = True
    spk_ev = c_hum & spk_kind_mask[p.c_kind] & c_spk
    sp_idx = np.flatnonzero(spk_ev)
    f_sp = c_fold[sp_idx]
    e_sp = std_epas_flat[sp_idx].astype(np.float64)
    spk_all_f = [[float(e_sp[f_sp == f].sum()), int((f_sp == f).sum())] for f in range(n_folds)]
    t_sp = p.c_cap[sp_idx].astype(np.int64)
    max_t = 3
    wt = np.bincount(f_sp * 4 + t_sp, weights=e_sp, minlength=n_folds * 4).reshape(n_folds, 4)
    nt = np.bincount(f_sp * 4 + t_sp, minlength=n_folds * 4).reshape(n_folds, 4)
    spk_t_f = []
    for fold in range(n_folds):
        d = {}
        for t in range(4):
            if nt[fold, t] > 0:
                d[t] = [float(wt[fold, t]), int(nt[fold, t])]
        spk_t_f.append(d)

    sp_pos = p.c_pos[sp_idx]
    sp_same = (sp_pos > 0) & (p.c_prev_side[sp_idx] == p.c_side[sp_idx])
    sp_pk = np.where(sp_pos > 0, p.c_prev_kind[sp_idx], n_k).astype(np.int64)
    sp_code = ((t_sp * 2 + sp_same.astype(np.int64)) * nk + sp_pk).astype(np.int64)
    ctx_w = np.bincount(f_sp * (4 * 2 * nk) + sp_code, weights=e_sp, minlength=n_folds * 4 * 2 * nk).reshape(n_folds, 4, 2, nk)
    ctx_n = np.bincount(f_sp * (4 * 2 * nk) + sp_code, minlength=n_folds * 4 * 2 * nk).reshape(n_folds, 4, 2, nk)
    spk_ctx_f = []
    for fold in range(n_folds):
        d = {}
        for t in range(4):
            for same in range(2):
                for pk in range(nk):
                    if ctx_n[fold, t, same, pk] > 0:
                        d[(t, bool(same), kind_names_ext[pk])] = [
                            float(ctx_w[fold, t, same, pk]), int(ctx_n[fold, t, same, pk])
                        ]
        spk_ctx_f.append(d)

    def _sum_pairs(dicts, is_float=False):
        tot: dict = {}
        for d in dicts:
            for k, (v0, v1) in d.items():
                t = tot.get(k)
                if t is None:
                    t = tot[k] = [0.0 if is_float else 0, 0]
                t[0] += v0
                t[1] += v1
        return tot

    tot_pg = {g: [0, 0] for g in pa.PG_NAMES}
    for fold in range(n_folds):
        for gi, g in enumerate(pa.PG_NAMES):
            tot_pg[g][0] += int(pg_w[fold, gi])
            tot_pg[g][1] += int(pg_n[fold, gi])
    tot_sg = {g: [0, 0] for g in pa.SG_NAMES}
    for fold in range(n_folds):
        for gi, g in enumerate(pa.SG_NAMES):
            tot_sg[g][0] += int(sg_w[fold, gi])
            tot_sg[g][1] += int(sg_n[fold, gi])
    tot_spk_all = [float(sum(x[0] for x in spk_all_f)), int(sum(x[1] for x in spk_all_f))]
    tot_spk_t = {}
    for d in spk_t_f:
        for k, (v0, v1) in d.items():
            t = tot_spk_t.get(k)
            if t is None:
                t = tot_spk_t[k] = [0.0, 0]
            t[0] += v0
            t[1] += v1
    tot_spk_ctx = {}
    for d in spk_ctx_f:
        for k, (v0, v1) in d.items():
            t = tot_spk_ctx.get(k)
            if t is None:
                t = tot_spk_ctx[k] = [0.0, 0]
            t[0] += v0
            t[1] += v1

    return {
        "pow_f": pow_f, "pg_f": pg_f, "set_nt_f": set_nt_f, "sg_f": sg_f,
        "lib_pows": lib_pows, "set_pows": set_pows, "spk_all_f": spk_all_f,
        "spk_t_f": spk_t_f, "spk_ctx_f": spk_ctx_f,
        "tot_pg": tot_pg, "tot_set_nt": [int(nt_w.sum()), int(nt_n.sum())],
        "tot_sg": tot_sg, "tot_spk_all": tot_spk_all,
        "tot_spk_t": tot_spk_t, "tot_spk_ctx": tot_spk_ctx,
    }


def _build_tables(p, tables_by_fold):
    n_folds = len(tables_by_fold)
    n_k = len(p.kinds)
    nk = n_k + 1
    kind_to_id = p.kind_to_id
    pb_names = fast_ml.MARKOV_BIN_NAMES
    pb_id = {name: i for i, name in enumerate(pb_names)}
    n_g = len(pa.PG_NAMES)
    n_sg = len(pa.SG_NAMES)
    out = {
        "vpg": np.full((n_folds, n_g), np.nan),
        "vsg": np.full((n_folds, n_sg), np.nan),
        "lib_kp": np.full((n_folds, nk, 6), np.nan),
        "lib_pk": np.full((n_folds, nk), np.nan),
        "lib_h": np.zeros(n_folds),
        "set_kp": np.full((n_folds, 2, nk, 6), np.nan),
        "set_pk": np.full((n_folds, 2, nk), np.nan),
        "set_h": np.zeros(n_folds),
        "spk_ctx": np.full((n_folds, 4, 2, nk), np.nan),
        "spk_t": np.full((n_folds, 4), np.nan),
        "spk_h": np.zeros(n_folds),
        "has_q": np.zeros((n_folds, nk), dtype=bool),
        "eq_q": np.zeros((n_folds, nk), dtype=bool),
        "q33": np.zeros((n_folds, nk)),
        "q67": np.zeros((n_folds, nk)),
    }
    for fold, t in enumerate(tables_by_fold):
        out["vpg"][fold] = [t["v_pg_map"][g] for g in pa.PG_NAMES]
        out["vsg"][fold] = [t["v_sg_map"][g] for g in pa.SG_NAMES]
        out["lib_h"][fold] = float(t["lib_h"])
        out["set_h"][fold] = float(t["set_h"])
        out["spk_h"][fold] = float(t["spk_h"])
        for (kstr, pbstr), v in t["lib_kp"].items():
            ki = kind_to_id.get(kstr)
            if ki is not None and pbstr in pb_id:
                out["lib_kp"][fold, ki, pb_id[pbstr]] = float(v)
        for kstr, v in t["lib_pk"].items():
            ki = kind_to_id.get(kstr)
            if ki is not None:
                out["lib_pk"][fold, ki] = float(v)
        for (same, kstr, pbstr), v in t["set_kp"].items():
            ki = n_k if kstr == "none" else kind_to_id.get(kstr)
            if ki is not None and pbstr in pb_id:
                out["set_kp"][fold, int(bool(same)), ki, pb_id[pbstr]] = float(v)
        for (same, kstr), v in t["set_pk"].items():
            ki = n_k if kstr == "none" else kind_to_id.get(kstr)
            if ki is not None:
                out["set_pk"][fold, int(bool(same)), ki] = float(v)
        for (tv, same, kstr), v in t["spk_ctx"].items():
            ti = int(tv)
            ki = n_k if kstr == "none" else kind_to_id.get(kstr)
            if 0 <= ti < 4 and ki is not None:
                out["spk_ctx"][fold, ti, int(bool(same)), ki] = float(v)
        for tv, v in t["spk_t"].items():
            ti = int(tv)
            if 0 <= ti < 4:
                out["spk_t"][fold, ti] = float(v)
        for kstr, q in t["cuts"].items():
            ki = kind_to_id.get(kstr)
            if ki is None or q is None:
                continue
            out["has_q"][fold, ki] = True
            out["q33"][fold, ki], out["q67"][fold, ki] = float(q[0]), float(q[1])
            out["eq_q"][fold, ki] = q[0] == q[1]
    return out


def _bins(fold, kind_id, flt, pow_arr, tabs, serve_id):
    hq = tabs["has_q"][fold, kind_id]
    eq = tabs["eq_q"][fold, kind_id]
    le33 = pow_arr <= tabs["q33"][fold, kind_id]
    le67 = pow_arr <= tabs["q67"][fold, kind_id]
    pb = np.ones(kind_id.shape[0], dtype=np.int8)
    if hq.any():
        pb[hq] = np.where(eq[hq], np.where(le33[hq], 2, 5), np.where(le33[hq], 3, np.where(le67[hq], 4, 5)))
    pb[(kind_id == serve_id) & flt] = 0
    return pb


_SUB_SESS_CACHE: tuple[list[dict], int, dict | None, dict | None, dict | None, dict[Any, list[dict]]] | None = None


def _rallies_by_session(rallies: list[dict]) -> dict[Any, list[dict]]:
    global _SUB_SESS_CACHE
    n = len(rallies)
    first = rallies[0] if n else None
    mid = rallies[n // 2] if n else None
    last = rallies[-1] if n else None
    cached = _SUB_SESS_CACHE
    if (
        cached is not None
        and cached[0] is rallies
        and cached[1] == n
        and cached[2] is first
        and cached[3] is mid
        and cached[4] is last
    ):
        return cached[5]
    by_sess: dict[Any, list[dict]] = {}
    for r in rallies:
        by_sess.setdefault(r.get("session"), []).append(r)
    _SUB_SESS_CACHE = (rallies, n, first, mid, last, by_sess)
    return by_sess


def infer_sub_team_ab(rallies: list[dict], sess: str, ta: set[str], tb: set[str]) -> dict[str, int]:
    """Infer team_a (0) or team_b (1) for non-roster fill-ins via teammate majority."""
    votes: dict[str, list[int]] = {}
    for r in _rallies_by_session(rallies).get(sess, ()):
        for tp, tn in ((r["team_pos"], r["team_neg"]), (r["team_neg"], r["team_pos"])):
            a_hit = sum(1 for k in tp if k in ta) + sum(1 for k in tn if k in tb)
            b_hit = sum(1 for k in tp if k in tb) + sum(1 for k in tn if k in ta)
            if a_hit == b_hit:
                continue
            side_i = 0 if a_hit > b_hit else 1
            for k in tp:
                if k and not k.startswith("CPU::") and k not in ta and k not in tb:
                    v = votes.setdefault(k, [0, 0])
                    v[side_i] += 1
    return {k: (1 if v[1] > v[0] else 0) for k, v in votes.items()}


def attach_match_box_counts(
    sheets: dict[str, list[list]],
    match_to_sess_name: dict[int, str],
    matches: list,
    rallies: list[dict],
    mmr_key_to_idx: dict[str, int],
    display_names: dict[str, str],
) -> None:
    """Attach compact per-player box counts (`bx`) and team direct/won totals (`td`, `tw`) into `row[21]`."""
    from collections import defaultdict
    import pbp_arrays as pa

    sess_to_matches: dict[str, list[int]] = defaultdict(list)
    for mi, sname in match_to_sess_name.items():
        if sheets.get(str(mi)):
            sess_to_matches[sname].append(mi)
    if not sess_to_matches:
        return
    rallies_by_sess: dict[str, list[dict]] = defaultdict(list)
    for r in rallies:
        sn = r.get("session", "")
        if sn in sess_to_matches:
            rallies_by_sess[sn].append(r)

    def_kinds = {"receive", "dig", "bump", "shank", "carom"}
    direct_kinds = pa.ATTACK_KINDS | {"block", "serve"}
    # bx indices: 0=kill,1=att,2=att_err,3=stuffed,4=t2_kill,5=t2_n,6=t2_err,
    # 7=other_kill,8=stuff,9=blk,10=ace,11=srv,12=srv_err,13=rcv,14=dig,15=def,16=def_err
    for sname, mis in sess_to_matches.items():
        rs = rallies_by_sess.get(sname)
        if not rs:
            continue
        for mi in mis:
            rows = sheets.get(str(mi))
            if not rows:
                continue
            m = matches[mi]
            ta_set, tb_set = set(m.team_a), set(m.team_b)
            # Identify designated setters per team (>= 4 2nd-touch sets and >= 40% team share).
            set2_cnt: dict[str, int] = defaultdict(int)
            pk_ab_votes: dict[str, list[int]] = defaultdict(lambda: [0, 0])
            side_set2: dict[int, int] = {0: 0, 1: 0}
            r_side_ab: list[tuple[int, int]] = []
            for r in rs:
                tp, tn = r["team_pos"], r["team_neg"]
                a_hit = sum(1 for k in tp if k in ta_set) + sum(1 for k in tn if k in tb_set)
                b_hit = sum(1 for k in tp if k in tb_set) + sum(1 for k in tn if k in ta_set)
                pos_ab = 0 if a_hit >= b_hit else 1
                neg_ab = 1 - pos_ab
                r_side_ab.append((pos_ab, neg_ab))
                for c in r["contacts"]:
                    if c.get("touch_no") == 2 and (c.get("kind") == "set" or c.get("kind") in pa.SETTER_OFFENSE_KINDS):
                        pk = c.get("key")
                        ab = pos_ab if c.get("side") == 1 else neg_ab
                        side_set2[ab] += 1
                        if pk and not pk.startswith("CPU::"):
                            set2_cnt[pk] += 1
                            pk_ab_votes[pk][ab] += 1
            desig_set = {
                pk for pk, n in set2_cnt.items()
                if n >= 4 and n >= 0.4 * max(1, side_set2[1 if pk_ab_votes[pk][1] > pk_ab_votes[pk][0] else 0])
            }
            row_by_id: dict[tuple[int, str], list] = {(int(r[1]), str(r[0])): r for r in rows}
            bx_map: dict[tuple[int, str], list[int]] = {}
            tw = [0, 0]
            td = [0, 0]
            for r, (pos_ab, neg_ab) in zip(rs, r_side_ab):
                cs = r["contacts"]
                if not cs:
                    continue
                Lc = len(cs)
                w_side = r["winner_side"]
                w_ab = pos_ab if w_side == 1 else neg_ab
                tw[w_ab] += 1
                last_c = cs[-1]
                if last_c.get("side") == w_side and last_c.get("kind") in direct_kinds:
                    td[w_ab] += 1
                block_ok = bool(r.get("block_ok", r.get("src", "archive") != "vbr"))
                for i, c in enumerate(cs):
                    pk = c.get("key")
                    if not pk or pk.startswith("CPU::"):
                        continue
                    nm = display_names.get(pk) or (f"Player …{pk[-4:]}" if pk.startswith("SID::") else pk.split("::", 1)[-1])
                    ik = (mmr_key_to_idx.get(pk, -1), nm)
                    if ik not in row_by_id:
                        continue
                    bx = bx_map.get(ik)
                    if bx is None:
                        bx = [0] * 17
                        bx_map[ik] = bx
                    k = c.get("kind")
                    sd = c.get("side")
                    is_last = i == Lc - 1
                    won = sd == w_side
                    is_2t = c.get("touch_no") == 2 and k in pa.SETTER_OFFENSE_KINDS and pk in desig_set
                    if is_2t:
                        bx[5] += 1
                        if is_last and won:
                            bx[4] += 1
                        elif (is_last and not won) or (i + 1 == Lc - 1 and cs[i + 1].get("side") != sd and cs[i + 1].get("kind") == "block" and not won):
                            bx[6] += 1
                    elif k in pa.SPIKER_KINDS:
                        if pk in desig_set:
                            if is_last and won:
                                bx[7] += 1
                        else:
                            bx[1] += 1
                            if is_last and won:
                                bx[0] += 1
                            elif is_last and not won:
                                bx[2] += 1
                            elif i + 1 == Lc - 1 and cs[i + 1].get("side") != sd and cs[i + 1].get("kind") == "block" and not won:
                                bx[3] += 1
                    elif k == "dump":
                        if is_last and won:
                            bx[7] += 1
                    elif k == "block" and block_ok:
                        bx[9] += 1
                        if is_last and won:
                            bx[8] += 1
                    elif k == "serve":
                        bx[11] += 1
                        if is_last and won:
                            bx[10] += 1
                        elif is_last and not won:
                            bx[12] += 1
                    elif k in def_kinds:
                        bx[15] += 1
                        if k == "receive":
                            bx[13] += 1
                        elif k == "dig":
                            bx[14] += 1
                        if is_last and not won:
                            bx[16] += 1
            for row_i, row in enumerate(rows):
                ik = (int(row[1]), str(row[0]))
                bx = bx_map.get(ik)
                if bx is None and row_i != 0:
                    continue
                while len(row) < 22:
                    row.append(None)
                ctx = row[21] if isinstance(row[21], dict) else {}
                if bx is not None:
                    ctx["bx"] = bx
                if row_i == 0:
                    ctx["tw"] = tw
                    ctx["td"] = td
                row[21] = ctx



