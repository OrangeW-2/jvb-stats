"""Vectorized role event accumulation and archetype style features."""

from __future__ import annotations

from collections import Counter, defaultdict

import numpy as np

import archetype_metrics as am
import fast_ml
import pbp_arrays as pa
import role_fast as rf
import setter_model as sm

N_FOLDS = 5


def style_features(p, idx, net_cross, prior_same, prior_opp, is_rec_flags, is_5v5_flags):
    """Vectorized pre-event style features matching archetype_metrics._style_tuple."""
    idx = np.asarray(idx, dtype=np.int64)
    n = idx.size
    n_c = p.n_c
    pos = p.c_pos[idx].astype(np.int64)
    side = p.c_side[idx]
    kind_id = p.c_kind[idx]
    prev_kind = p.c_prev_kind[idx]
    prev_pow = p.c_prev_pow[idx]
    prev_flt = p.c_prev_flt[idx]
    prev_side = p.c_prev_side[idx]
    first = pos == 0
    prev_pow = np.where(first, 0.0, prev_pow)
    prev_flt = np.where(first, False, prev_flt)
    prev_same = (~first) & (prev_side == side)
    prev_cap = np.where(first, 0, p.c_prev_cap[idx])
    valid2 = pos >= 2
    j2 = np.clip(idx - 2, 0, max(n_c - 1, 0))
    prev2_pow = np.where(valid2, p.c_pow[j2], 0.0)
    prev2_flt = np.where(valid2, p.c_is_flt[j2], False)
    prev2_same = valid2 & (p.c_side[j2] == side)
    set_id = p.kind_to_id.get("set", -1)
    set_same = (prev_kind == set_id) & prev_same
    set_power_num = np.where(set_same & np.isfinite(prev_pow), prev_pow, 0.0)
    num = np.empty((n, len(am.ARCH_NUM)), dtype=np.float64)
    num[:, 0] = p.c_pow[idx]
    num[:, 1] = p.c_is_flt[idx]
    num[:, 2] = p.c_cap[idx]
    num[:, 3] = net_cross
    num[:, 4] = prior_same
    num[:, 5] = prior_opp
    num[:, 6] = pos
    num[:, 7] = prev_pow
    num[:, 8] = prev_flt
    num[:, 9] = prev_same
    num[:, 10] = prev2_pow
    num[:, 11] = prev2_flt
    num[:, 12] = prev2_same
    num[:, 13] = prev_cap
    num[:, 14] = set_power_num
    num[:, 15] = is_5v5_flags
    np.nan_to_num(num, copy=False, nan=0.0, posinf=0.0, neginf=0.0)
    kind_names_ext = tuple(p.kinds) + ("none",)
    pk_idx = np.where(first, len(p.kinds), prev_kind).astype(np.int32)
    phase_code = np.where(net_cross <= 1, 0, np.where(net_cross == 2, 1, np.where(net_cross == 3, 2, 3))).astype(np.int32)
    phase_names = ("sr", "t1", "t2", "ext")
    kind_cat = kind_id.astype(np.int32, copy=False)
    return num, (
        (pk_idx, kind_names_ext),
        (phase_code, phase_names),
        (kind_cat, tuple(p.kinds)),
    )


def _build_packed_events(p, event_pids, r_idx, delta, label, num_mat, cat_cols):
    n = len(event_pids)
    if n == 0:
        return am._PackedEvents(
            [], np.zeros(0, dtype=np.int32), np.zeros(0, dtype=np.int32),
            np.zeros(0, dtype=np.float64), np.zeros(0, dtype=np.float64),
            np.zeros((0, len(am.ARCH_NUM)), dtype=np.float64),
            np.zeros((0, len(am.ARCH_CAT)), dtype=np.int32), [],
        )
    active = pa.unique_sorted(event_pids)
    active_sorted = sorted(active.tolist(), key=lambda pid: p.pid_keys[int(pid)])
    pid_to_code = {int(pid): i for i, pid in enumerate(active_sorted)}
    unique_keys = [p.pid_keys[int(pid)] for pid in active_sorted]
    codes = np.fromiter((pid_to_code[int(pid)] for pid in event_pids), dtype=np.int32, count=n)
    cat_codes = np.empty((n, len(cat_cols)), dtype=np.int32)
    cat_n_levels: list[int] = []
    for j, col in enumerate(cat_cols):
        if isinstance(col, tuple) and len(col) == 2 and isinstance(col[0], np.ndarray):
            arr, vocab = col
            present = np.unique(arr)
            if present.size and (int(present[0]) < 0 or int(present[-1]) >= len(vocab)):
                raise ValueError(
                    f"Category code out of bounds for col {j}: min={int(present[0])}, max={int(present[-1])}, vocab={len(vocab)}"
                )
            ordered = sorted(present.tolist(), key=lambda c: vocab[c])
            lut = np.empty(len(vocab), dtype=np.int32)
            for lvl_i, code in enumerate(ordered):
                lut[code] = lvl_i
            cat_codes[:, j] = lut[arr]
            cat_n_levels.append(len(ordered))
        else:
            vals = list(col)
            levels = sorted(set(vals))
            lmap = {v: i for i, v in enumerate(levels)}
            cat_codes[:, j] = [lmap[v] for v in vals]
            cat_n_levels.append(len(levels))
    return am._PackedEvents(
        unique_keys, codes,
        np.asarray(r_idx, dtype=np.int32),
        np.asarray(delta, dtype=np.float64),
        np.asarray(label, dtype=np.float64),
        np.asarray(num_mat, dtype=np.float64), cat_codes, cat_n_levels,
    )


def accumulate_main(
    p,
    fold_stats,
    sess_fold,
    desig_setters,
    desig_spikers,
    std_epas_flat: np.ndarray,
    rec_cutoff: float,
    check_invariants: bool,
    pid_hum: np.ndarray | None = None,
    trend_cutoff: float | None = None,
    spk_up=None,
    warm_weights=None,
    weights_out=None,
    blk_epas_flat: np.ndarray | None = None,
):
    """Vectorized role accumulator loop equivalent to role_metrics main loop."""
    import role_metrics as rm
    import role_trends as rt

    if pid_hum is None:
        pid_hum = rf.human_pid_mask(p)
    n_pid = p.n_pid
    n_folds = N_FOLDS
    n_c = p.n_c
    kind_to_id = p.kind_to_id
    types_kinds = p.kinds
    serve_id = kind_to_id.get("serve", -1)
    set_id = kind_to_id.get("set", -1)
    block_id = kind_to_id.get("block", -1)
    carom_id = kind_to_id.get("carom", -1)
    shank_id = kind_to_id.get("shank", -1)
    r_fold = rf._fold_array(p, sess_fold)
    fold_counts = np.bincount(r_fold, minlength=n_folds) if p.n_r else np.zeros(n_folds, dtype=np.int64)
    tables_by_fold = []
    v_sg_by_fold = {}
    for fold in range(n_folds):
        res = rm._fit_fold_from_stats(
            fold_stats, fold, check_invariants, int(fold_counts[fold]) < p.n_r, return_tables=True
        )
        tables_by_fold.append(res[6])
        v_sg_by_fold[fold] = res[2]
    v_pg_by_rally = [tables_by_fold[int(f)]["v_pg_map"] for f in r_fold]
    tabs = rf._build_tables(p, tables_by_fold)
    r_is_rec = p.r_ts >= rec_cutoff if p.n_r else np.zeros(0, dtype=bool)
    r_is_r14 = p.r_ts >= trend_cutoff if (p.n_r and trend_cutoff is not None) else np.zeros(p.n_r, dtype=bool)
    r_block_ok = p.r_block_ok if p.n_r else np.zeros(0, dtype=bool)

    c_fold = r_fold[p.c_rally] if n_c else np.empty(0, dtype=np.int32)
    c_sess = p.r_sess[p.c_rally] if n_c else np.empty(0, dtype=np.int32)
    c_hum = (p.c_pid >= 0) & pid_hum[np.clip(p.c_pid, 0, max(n_pid - 1, 0))]
    set_mat, spk_mat = rf._designation_matrices(p, desig_setters, desig_spikers)
    c_is_set = np.zeros(n_c, dtype=bool)
    c_is_spk = np.zeros(n_c, dtype=bool)
    if c_hum.any():
        c_is_set[c_hum] = set_mat[c_sess[c_hum], p.c_pid[c_hum]]
        c_is_spk[c_hum] = spk_mat[c_sess[c_hum], p.c_pid[c_hum]]
    n_k = len(types_kinds)
    set_kind_mask = np.zeros(n_k, dtype=bool)
    set_kind_mask[np.isin(np.arange(n_k), [kind_to_id.get(k, -1) for k in ("set", "dump", "attack", "tip")])] = True
    spk_kind_mask = np.zeros(n_k, dtype=bool)
    spk_kind_mask[np.isin(np.arange(n_k), [kind_to_id.get(k, -1) for k in ("attack", "tip")])] = True
    att_kind_mask = np.zeros(n_k, dtype=bool)
    att_kind_mask[np.isin(np.arange(n_k), [kind_to_id.get(k, -1) for k in ("attack", "tip", "dump")])] = True
    dig_prev_mask = np.zeros(n_k, dtype=bool)
    dig_prev_mask[np.isin(np.arange(n_k), [kind_to_id.get(k, -1) for k in rm.HARD_DIG_INCOMING if k in kind_to_id])] = True
    dump_mask = np.zeros(n_k, dtype=bool)
    dump_mask[np.isin(np.arange(n_k), [kind_to_id.get(k, -1) for k in rm.SETTER_OFFENSE_KINDS if k in kind_to_id])] = True

    lib_ev = c_hum & ~c_is_set & p.c_is_lib if n_c else np.zeros(0, dtype=bool)
    set_ev = c_hum & c_is_set & (p.c_touch == 2) & set_kind_mask[p.c_kind] if n_c else np.zeros(0, dtype=bool)
    spk_ev = c_hum & c_is_spk & spk_kind_mask[p.c_kind] if n_c else np.zeros(0, dtype=bool)

    def _by_fold(idx):
        if idx.size <= 1:
            return idx
        return idx[np.argsort(c_fold[idx], kind="stable")]

    def _bc(pid, w=None):
        if w is None:
            return np.bincount(pid, minlength=n_pid).astype(np.float64)
        return np.bincount(pid, weights=w, minlength=n_pid).astype(np.float64)

    # ---- Libero events ----
    idx_l = _by_fold(np.flatnonzero(lib_ev))
    if idx_l.size:
        lp = p.c_pid[idx_l]
        fold_l = c_fold[idx_l]
        g_l = p.c_pg[idx_l].astype(np.int64)
        base_l = tabs["vpg"][fold_l, g_l]
        pk_l = p.c_prev_kind[idx_l]
        pb_l = rf._bins(fold_l, pk_l, p.c_prev_flt[idx_l], p.c_prev_pow[idx_l], tabs, serve_id)
        v_kp = tabs["lib_kp"][fold_l, pk_l, pb_l]
        v_pk = tabs["lib_pk"][fold_l, pk_l]
        e_l = np.where(np.isnan(v_kp), np.where(np.isnan(v_pk), tabs["lib_h"][fold_l], v_pk), v_kp)
        delta_l = base_l - e_l
        kind_l = p.c_kind[idx_l]
        pc_kind_l = p.c_prev_kind[idx_l]
        g_arr = g_l
        lib_fc_n = _bc(lp)
        lib_sum_delta = _bc(lp, delta_l)
        lib_g3 = _bc(lp, (g_arr == pa.PG_ID["G3_insys_att"]).astype(np.float64))
        is_err = g_arr == pa.PG_ID["G0_err"]
        is_sc = kind_l == carom_id
        lib_clean = _bc(lp, ((~is_err) & (~is_sc)).astype(np.float64))
        lib_err = _bc(lp, is_err.astype(np.float64))
        lib_sc = _bc(lp, is_sc.astype(np.float64))
        lib_blk_neut = _bc(lp, (g_arr == pa.PG_ID["G2_blk_neutral"]).astype(np.float64))
        lib_sr_n = _bc(lp, (pc_kind_l == serve_id).astype(np.float64))
        dig_prev = dig_prev_mask[np.where(pc_kind_l >= 0, pc_kind_l, 0)] & (pc_kind_l >= 0)
        lib_dig_n = _bc(lp, dig_prev.astype(np.float64))
        lib_sum_d = float(delta_l.sum())
        lib_n_d = int(idx_l.size)
        is_odd_l = (p.c_rally[idx_l] & 1).astype(bool)
        lib_sh_arr = np.zeros((n_pid, 8), dtype=np.float64)
        std_l = std_epas_flat[idx_l].astype(np.float64)
        for off, mask in ((0, ~is_odd_l), (4, is_odd_l)):
            if mask.any():
                pm = lp[mask]
                lib_sh_arr[:, off] += _bc(pm, np.ones(int(mask.sum())))
                lib_sh_arr[:, off + 1] += _bc(pm, delta_l[mask])
                lib_sh_arr[:, off + 2] += _bc(pm, std_l[mask])
                lib_sh_arr[:, off + 3] += _bc(pm, is_sc[mask].astype(np.float64))
        lib_fc_t14 = rt.pack_by_pid(
            p.pid_keys, lp, r_is_r14[p.c_rally[idx_l]], (), (g_arr == pa.PG_ID["G3_insys_att"], is_err),
        ) if trend_cutoff is not None else {}
    else:
        lib_fc_t14 = {}
        lib_fc_n = np.zeros(n_pid)
        lib_sum_delta = np.zeros(n_pid)
        lib_g3 = np.zeros(n_pid)
        lib_clean = np.zeros(n_pid)
        lib_err = np.zeros(n_pid)
        lib_sc = np.zeros(n_pid)
        lib_blk_neut = np.zeros(n_pid)
        lib_sr_n = np.zeros(n_pid)
        lib_dig_n = np.zeros(n_pid)
        lib_sum_d = 0.0
        lib_n_d = 0
        lib_sh_arr = np.zeros((n_pid, 8), dtype=np.float64)

    # ---- Setter events ----
    idx_s = _by_fold(np.flatnonzero(set_ev))
    if idx_s.size:
        spid = p.c_pid[idx_s]
        fold_s = c_fold[idx_s]
        sg_s = p.c_sg[idx_s].astype(np.int64)
        base_s = tabs["vsg"][fold_s, sg_s]
        pos_s = p.c_pos[idx_s]
        same_s = (pos_s > 0) & (p.c_prev_side[idx_s] == p.c_side[idx_s])
        pk_s = np.where(pos_s > 0, p.c_prev_kind[idx_s], n_k).astype(np.int64)
        flt_s = np.where(pos_s > 0, p.c_prev_flt[idx_s], False)
        pow_s = np.where(pos_s > 0, p.c_prev_pow[idx_s], 0.0)
        pb_s = rf._bins(fold_s, pk_s, flt_s, pow_s, tabs, serve_id)
        same_i = same_s.astype(np.int64)
        v_kp = tabs["set_kp"][fold_s, same_i, pk_s, pb_s]
        v_pk = tabs["set_pk"][fold_s, same_i, pk_s]
        e_s = np.where(np.isnan(v_kp), np.where(np.isnan(v_pk), tabs["set_h"][fold_s], v_pk), v_kp)
        delta_s_legacy = base_s - e_s
        set_mod_res = sm.compute_setter_deltas_packed(
            p, idx_s, c_fold, check_invariants=check_invariants,
            spk_up=spk_up, warm_weights=warm_weights, weights_out=weights_out,
        )
        delta_s = set_mod_res["delta"]
        kind_s = p.c_kind[idx_s]
        is_dump_s = dump_mask[kind_s]
        is_attable_s = np.isin(sg_s, [pa.SG_ID["S_att"], pa.SG_ID["S_win"], pa.SG_ID["D_win"], pa.SG_ID["D_alive"]])
        is_sg_err_s = np.isin(sg_s, [pa.SG_ID["S_err"], pa.SG_ID["S_err_fault"], pa.SG_ID["D_err"]])
        rec_s = r_is_rec[p.c_rally[idx_s]]
        set_act = _bc(spid)
        set_sum_delta = _bc(spid, delta_s)
        set_attable = _bc(spid, is_attable_s.astype(np.float64))
        set_err = _bc(spid, is_sg_err_s.astype(np.float64))
        set_rec_d = _bc(spid, delta_s * rec_s)
        set_rec_n = _bc(spid, rec_s.astype(np.float64))
        set_dumps = _bc(spid, is_dump_s.astype(np.float64))
        set_dump_delta = _bc(spid, delta_s * is_dump_s)
        set_dump_win = _bc(spid, (is_dump_s & (sg_s == pa.SG_ID["D_win"])).astype(np.float64))
        set_sets = _bc(spid, (~is_dump_s).astype(np.float64))
        set_only = ~is_dump_s
        has_next_s = set_only & (p.c_pos[idx_s] < p.c_rlen[idx_s] - 1)
        next_att = has_next_s & (p.c_next_side[idx_s] == p.c_side[idx_s]) & att_kind_mask[
            np.where(p.c_next_kind[idx_s] >= 0, p.c_next_kind[idx_s], 0)
        ] & (p.c_next_kind[idx_s] >= 0)
        rem_len = p.c_rlen[idx_s] - 1 - p.c_pos[idx_s] - 1
        opp_after = p.c_opp_after[idx_s]
        same_after = rem_len - opp_after
        side_won = p.c_won[idx_s] == 1.0
        is_tm_blk = (
            (rem_len == 1)
            & (p.c_next2_side[idx_s] != p.c_side[idx_s])
            & (p.c_next2_kind[idx_s] == block_id)
            & (~side_won)
        )
        tm_kill = next_att & (same_after == 0) & (opp_after <= 1) & side_won
        tm_err = next_att & (((rem_len == 0) & (~side_won)) | is_tm_blk)
        set_tm_att = _bc(spid, next_att.astype(np.float64))
        set_tm_kill = _bc(spid, tm_kill.astype(np.float64))
        set_tm_err = _bc(spid, tm_err.astype(np.float64))
        set_t14 = rt.pack_by_pid(
            p.pid_keys, spid, r_is_r14[p.c_rally[idx_s]],
            (delta_s,), (is_attable_s, is_sg_err_s, next_att, tm_kill, tm_err),
        ) if trend_cutoff is not None else {}
        set_sum_d = float(delta_s.sum())
        set_sum_d2 = float(np.dot(delta_s, delta_s))
        set_n_d = int(idx_s.size)
        is_odd_s = (p.c_rally[idx_s] & 1).astype(bool)
        set_sh_arr = np.zeros((n_pid, 8), dtype=np.float64)
        for off, mask in ((0, ~is_odd_s), (4, is_odd_s)):
            if mask.any():
                pm = spid[mask]
                set_sh_arr[:, off] += _bc(pm, np.ones(int(mask.sum())))
                set_sh_arr[:, off + 1] += _bc(pm, delta_s[mask])
                set_sh_arr[:, off + 2] += _bc(pm, delta_s_legacy[mask])
                set_sh_arr[:, off + 3] += _bc(pm, is_attable_s[mask].astype(np.float64))
        # att_pairs (packed integer arrays for fast SparseGram hitter_adj_ridge_split_half)
        next_is_spk = next_att & spk_kind_mask[np.where(p.c_next_kind[idx_s] >= 0, p.c_next_kind[idx_s], 0)] & (p.c_next_kind[idx_s] >= 0)
        next_hum = np.zeros(idx_s.size, dtype=bool)
        valid_next = (p.c_pos[idx_s] < p.c_rlen[idx_s] - 1) & (idx_s + 1 < n_c)
        if valid_next.any():
            next_idx = idx_s[valid_next] + 1
            next_hum[valid_next] = c_hum[next_idx]
        att_pairs_mask = next_is_spk & next_hum & (pos_s > 0)
        aaidx = idx_s[att_pairs_mask]
        if aaidx.size:
            afold = c_fold[aaidx]
            apb = rf._bins(afold, p.c_prev_kind[aaidx], p.c_prev_flt[aaidx], p.c_prev_pow[aaidx], tabs, serve_id).astype(np.int32)
            asame = (p.c_prev_side[aaidx] == p.c_side[aaidx]).astype(np.int32)
            actx = (asame * n_k + p.c_prev_kind[aaidx].astype(np.int32)) * 6 + apb
            att_pairs = (
                p.c_rally[aaidx].astype(np.int32),
                p.c_pid[aaidx].astype(np.int32),
                p.c_pid[aaidx + 1].astype(np.int32),
                actx,
                std_epas_flat[aaidx + 1].astype(np.float64),
                p.pid_keys,
            )
        else:
            att_pairs = []
    else:
        set_act = np.zeros(n_pid)
        set_sum_delta = np.zeros(n_pid)
        set_attable = np.zeros(n_pid)
        set_err = np.zeros(n_pid)
        set_rec_d = np.zeros(n_pid)
        set_rec_n = np.zeros(n_pid)
        set_dumps = np.zeros(n_pid)
        set_dump_delta = np.zeros(n_pid)
        set_dump_win = np.zeros(n_pid)
        set_sets = np.zeros(n_pid)
        set_tm_att = np.zeros(n_pid)
        set_tm_kill = np.zeros(n_pid)
        set_tm_err = np.zeros(n_pid)
        set_t14 = {}
        set_sum_d = 0.0
        set_sum_d2 = 0.0
        set_n_d = 0
        set_sh_arr = np.zeros((n_pid, 8), dtype=np.float64)
        att_pairs = []
        set_mod_res = sm.compute_setter_deltas_packed(p, np.empty(0, dtype=np.int64), np.empty(0, dtype=np.int32))

    # ---- Spiker events (sum_epa/rec_d/spk_sh/role_delta[idx_k] are overwritten by attack_grade) ----
    idx_k = _by_fold(np.flatnonzero(spk_ev))
    if idx_k.size:
        kpid = p.c_pid[idx_k]
        rem_k = p.c_rlen[idx_k] - 1 - p.c_pos[idx_k]
        opp_k = p.c_opp_after[idx_k]
        same_after_k = rem_k - opp_k
        side_won_k = p.c_won[idx_k] == 1.0
        is_tk = (same_after_k == 0) & (opp_k <= 1) & side_won_k
        is_tm_blk_k = (
            (rem_k == 1)
            & (p.c_next_side[idx_k] != p.c_side[idx_k])
            & (p.c_next_kind[idx_k] == block_id)
            & (~side_won_k)
        )
        is_ae = ((rem_k == 0) & (~side_won_k)) | is_tm_blk_k
        kind_k = p.c_kind[idx_k]
        spk_n = kind_k == kind_to_id.get("attack", -1)
        tip_n = kind_k == kind_to_id.get("tip", -1)
        rec_k = r_is_rec[p.c_rally[idx_k]]
        spk_att_n = _bc(kpid)
        spk_sum_epa = np.zeros(n_pid)
        spk_true_kills = _bc(kpid, is_tk.astype(np.float64))
        spk_att_err = _bc(kpid, is_ae.astype(np.float64))
        spk_att_n_kind = _bc(kpid, spk_n.astype(np.float64))
        spk_tip_n = _bc(kpid, tip_n.astype(np.float64))
        spk_rec_d = np.zeros(n_pid)
        spk_rec_n = _bc(kpid, rec_k.astype(np.float64))
        spk_sum_d = spk_sum_d2 = 0.0
        spk_n_d = int(idx_k.size)
        spk_sh_arr = np.zeros((n_pid, 6), dtype=np.float64)
    else:
        spk_att_n = np.zeros(n_pid)
        spk_sum_epa = np.zeros(n_pid)
        spk_true_kills = np.zeros(n_pid)
        spk_att_err = np.zeros(n_pid)
        spk_att_n_kind = np.zeros(n_pid)
        spk_tip_n = np.zeros(n_pid)
        spk_rec_d = np.zeros(n_pid)
        spk_rec_n = np.zeros(n_pid)
        spk_sum_d = 0.0
        spk_sum_d2 = 0.0
        spk_n_d = 0
        spk_sh_arr = np.zeros((n_pid, 6), dtype=np.float64)

    # ---- Per-player dictionaries ----
    def _lib_zero():
        return {"fc_n": 0, "sr_n": 0, "dig_n": 0, "sum_delta": 0.0, "g3": 0, "clean": 0, "err": 0, "sc": 0, "blk_neut": 0}

    def _set_zero():
        return {
            "act": 0, "sets": 0, "dumps": 0, "dump_win": 0, "sum_delta": 0.0, "dump_delta": 0.0,
            "attable": 0, "err": 0, "tm_att": 0, "tm_kill": 0, "tm_err": 0, "rec_d": 0.0, "rec_n": 0,
        }

    def _spk_zero():
        return {"att_n": 0, "spk_n": 0, "tip_n": 0, "sum_epa": 0.0, "true_kills": 0, "att_err": 0, "rec_d": 0.0, "rec_n": 0}

    lib_acc = defaultdict(_lib_zero)
    set_acc = defaultdict(_set_zero)
    spk_acc = defaultdict(_spk_zero)
    for pid in np.flatnonzero(lib_fc_n > 0):
        lib_acc[p.pid_keys[int(pid)]] = {
            "fc_n": int(lib_fc_n[pid]), "sr_n": int(lib_sr_n[pid]), "dig_n": int(lib_dig_n[pid]),
            "sum_delta": float(lib_sum_delta[pid]), "g3": int(lib_g3[pid]), "clean": int(lib_clean[pid]),
            "err": int(lib_err[pid]), "sc": int(lib_sc[pid]), "blk_neut": int(lib_blk_neut[pid]),
        }
    for pid in np.flatnonzero(set_act > 0):
        set_acc[p.pid_keys[int(pid)]] = {
            "act": int(set_act[pid]), "sets": int(set_sets[pid]), "dumps": int(set_dumps[pid]),
            "dump_win": int(set_dump_win[pid]), "sum_delta": float(set_sum_delta[pid]),
            "dump_delta": float(set_dump_delta[pid]), "attable": int(set_attable[pid]),
            "err": int(set_err[pid]), "tm_att": int(set_tm_att[pid]), "tm_kill": int(set_tm_kill[pid]),
            "tm_err": int(set_tm_err[pid]), "rec_d": float(set_rec_d[pid]), "rec_n": int(set_rec_n[pid]),
        }
    for pid in np.flatnonzero(spk_att_n > 0):
        spk_acc[p.pid_keys[int(pid)]] = {
            "att_n": int(spk_att_n[pid]), "spk_n": int(spk_att_n_kind[pid]), "tip_n": int(spk_tip_n[pid]),
            "sum_epa": float(spk_sum_epa[pid]), "true_kills": int(spk_true_kills[pid]),
            "att_err": int(spk_att_err[pid]), "rec_d": float(spk_rec_d[pid]), "rec_n": int(spk_rec_n[pid]),
        }
    lib_sh = {}
    for pid in np.flatnonzero(lib_fc_n > 0):
        row = lib_sh_arr[pid]
        lib_sh[p.pid_keys[int(pid)]] = [
            int(row[0]), float(row[1]), float(row[2]), float(row[3]),
            int(row[4]), float(row[5]), float(row[6]), float(row[7]),
        ]
    set_sh = {}
    for pid in np.flatnonzero(set_act > 0):
        row = set_sh_arr[pid]
        set_sh[p.pid_keys[int(pid)]] = [
            int(row[0]), float(row[1]), float(row[2]), float(row[3]),
            int(row[4]), float(row[5]), float(row[6]), float(row[7]),
        ]
    spk_sh = {}
    for pid in np.flatnonzero(spk_att_n > 0):
        row = spk_sh_arr[pid]
        spk_sh[p.pid_keys[int(pid)]] = [int(row[0]), float(row[1]), float(row[2]), int(row[3]), float(row[4]), float(row[5])]

    # ---- Rally / roster / per-contact counters ----
    p_rallies_arr = np.zeros(n_pid)
    p_set_rallies_arr = np.zeros(n_pid)
    p_lib_rallies_arr = np.zeros(n_pid)
    p_spk_rallies_arr = np.zeros(n_pid)
    p_spk_blk_rallies_arr = np.zeros(n_pid)
    if p.n_r:
        pos_pair, neg_pair = rf.roster_pairs(p, pid_hum)
        upair = pa.unique_sorted(np.concatenate([pos_pair, neg_pair])) if (pos_pair.size or neg_pair.size) else np.empty(0, dtype=np.int64)
        if upair.size:
            ur = (upair // n_pid).astype(np.int32)
            up = (upair % n_pid).astype(np.int32)
            usess = p.r_sess[ur]
            p_rallies_arr = np.bincount(up, minlength=n_pid).astype(np.float64)
            is_set_pair = set_mat[usess, up]
            is_spk_pair = spk_mat[usess, up]
            p_set_rallies_arr = np.bincount(up[is_set_pair], minlength=n_pid).astype(np.float64)
            p_lib_rallies_arr = np.bincount(up[~is_set_pair], minlength=n_pid).astype(np.float64)
            p_spk_rallies_arr = np.bincount(up[is_spk_pair], minlength=n_pid).astype(np.float64)
            p_spk_blk_rallies_arr = np.bincount(up[is_spk_pair & r_block_ok[ur]], minlength=n_pid).astype(np.float64)
    idx_h = np.flatnonzero(c_hum)
    hpid = p.c_pid[idx_h]
    hsess = c_sess[idx_h]
    p_touches_arr = _bc(hpid) if idx_h.size else np.zeros(n_pid)
    if idx_h.size:
        is_set_c = set_mat[hsess, hpid]
        is_spk_c = spk_mat[hsess, hpid]
        p_set_touches_arr = _bc(hpid, is_set_c.astype(np.float64))
        p_lib_touches_arr = _bc(hpid, (~is_set_c).astype(np.float64))
        p_spk_touches_arr = _bc(hpid, is_spk_c.astype(np.float64))
    else:
        p_set_touches_arr = np.zeros(n_pid)
        p_lib_touches_arr = np.zeros(n_pid)
        p_spk_touches_arr = np.zeros(n_pid)
    blk_mask = c_hum & (p.c_kind == block_id) & r_block_ok[p.c_rally] if n_c else np.zeros(0, dtype=bool)
    bidx = np.flatnonzero(blk_mask)
    if bidx.size:
        bpid = p.c_pid[bidx]
        bsess = c_sess[bidx]
        bset = set_mat[bsess, bpid]
        bspk = spk_mat[bsess, bpid]
        blk_src = std_epas_flat if blk_epas_flat is None else blk_epas_flat
        bepa = blk_src[bidx].astype(np.float64)
        p_set_blk_epa = _bc(bpid[bset], bepa[bset])
        p_set_blk_n = _bc(bpid[bset])
        p_spk_blk_epa = _bc(bpid[bspk], bepa[bspk])
        p_spk_blk_n = _bc(bpid[bspk])
    else:
        p_set_blk_epa = np.zeros(n_pid)
        p_set_blk_n = np.zeros(n_pid)
        p_spk_blk_epa = np.zeros(n_pid)
        p_spk_blk_n = np.zeros(n_pid)

    def _counter(arr):
        c = Counter()
        for pid in np.flatnonzero(arr):
            c[p.pid_keys[int(pid)]] = arr[pid] if not np.issubdtype(arr.dtype, np.floating) else int(arr[pid])
        return c

    def _float_counter(arr):
        c = defaultdict(float)
        for pid in np.flatnonzero(arr):
            c[p.pid_keys[int(pid)]] = float(arr[pid])
        return c

    p_rallies = _counter(p_rallies_arr)
    p_set_rallies = _counter(p_set_rallies_arr)
    p_lib_rallies = _counter(p_lib_rallies_arr)
    p_spk_rallies = _counter(p_spk_rallies_arr)
    p_spk_blk_rallies = _counter(p_spk_blk_rallies_arr)
    p_touches = _counter(p_touches_arr)
    p_set_touches = _counter(p_set_touches_arr)
    p_lib_touches = _counter(p_lib_touches_arr)
    p_spk_touches = _counter(p_spk_touches_arr)
    p_set_blk_epa = _float_counter(p_set_blk_epa)
    p_set_blk_n = _counter(p_set_blk_n)
    p_spk_blk_epa = _float_counter(p_spk_blk_epa)
    p_spk_blk_n = _counter(p_spk_blk_n)
    p_names: dict[str, str] = {}

    # ---- Archetype packed events (setter ANOVA EB uses only codes/r_idx/delta; spiker uses C3 RAPM) ----
    if idx_s.size:
        s_pids = p.c_pid[idx_s]
        active_s = pa.unique_sorted(s_pids)
        active_s_sorted = sorted(active_s.tolist(), key=lambda pid: p.pid_keys[int(pid)])
        s_lut = np.empty(n_pid, dtype=np.int32)
        for ci_s, pid_s in enumerate(active_s_sorted):
            s_lut[pid_s] = ci_s
        set_arch_buf = am._PackedEvents(
            [p.pid_keys[int(pid_s)] for pid_s in active_s_sorted],
            s_lut[s_pids],
            p.c_rally[idx_s].astype(np.int32),
            np.asarray(delta_s, dtype=np.float64),
            is_attable_s.astype(np.float64),
            np.zeros((idx_s.size, 0), dtype=np.float64),
            np.zeros((idx_s.size, 0), dtype=np.int32),
            [],
        )
    else:
        set_arch_buf = _build_packed_events(
            p, np.empty(0, dtype=np.int32), np.empty(0, dtype=np.int32),
            np.empty(0), np.empty(0), np.empty((0, 0)), (),
        )
    spk_arch_buf = _build_packed_events(
        p, np.empty(0, dtype=np.int32), np.empty(0, dtype=np.int32),
        np.empty(0), np.empty(0), np.empty((0, 0)), (),
    )

    # ---- Match-grade role deltas (flat per-contact arrays; Libero owned by libero_fast) ----
    role_code = np.zeros(n_c, dtype=np.int8)
    role_delta = np.zeros(n_c, dtype=np.float64)
    if idx_s.size:
        role_code[idx_s] = 2
        role_delta[idx_s] = delta_s
    if idx_k.size:
        role_code[idx_k] = 3

    return {
        "v_pg_by_rally": v_pg_by_rally, "v_sg_by_fold": v_sg_by_fold,
        "lib_acc": lib_acc, "set_acc": set_acc, "spk_acc": spk_acc,
        "lib_sh": lib_sh, "set_sh": set_sh, "spk_sh": spk_sh,
        "att_pairs": att_pairs,
        "spk_arch_buf": spk_arch_buf, "set_arch_buf": set_arch_buf,
        "lib_sum_d": lib_sum_d, "lib_n_d": lib_n_d,
        "set_sum_d": set_sum_d, "set_sum_d2": set_sum_d2, "set_n_d": set_n_d,
        "spk_sum_d": spk_sum_d, "spk_sum_d2": spk_sum_d2, "spk_n_d": spk_n_d,
        "role_code": role_code, "role_delta": role_delta,
        "p_rallies": p_rallies, "p_touches": p_touches,
        "p_set_rallies": p_set_rallies, "p_set_touches": p_set_touches,
        "p_lib_rallies": p_lib_rallies, "p_lib_touches": p_lib_touches,
        "p_spk_rallies": p_spk_rallies, "p_spk_touches": p_spk_touches,
        "p_names": p_names,
        "p_set_blk_epa": p_set_blk_epa, "p_set_blk_n": p_set_blk_n,
        "p_spk_blk_epa": p_spk_blk_epa, "p_spk_blk_n": p_spk_blk_n,
        "p_spk_blk_rallies": p_spk_blk_rallies,
        "idx_s": idx_s, "idx_k": idx_k, "set_mod_res": set_mod_res,
        "lib_fc_t14": lib_fc_t14, "set_t14": set_t14,
    }
