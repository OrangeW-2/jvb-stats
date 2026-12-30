"""Vectorized PBP Markov EPA and Rally RAPM engine over packed rally arrays."""

from __future__ import annotations

import math
import os
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np

import extra_metrics as em
import fast_ml
import pbp_arrays as pa

CPU_KEY = "CPU::[CPU]"
QUAL_MIN_RALLIES = 100
QUAL_MIN_TOUCHES = 40
BO3_21_SLOPE = 7.8984
BO3_21_RALLIES = 93.0898
RAPM_ALPHA = 40.0
SPLIT_RAPM_ALPHA = 40.0

ATTACK_KINDS = pa.ATTACK_KINDS
OFFENSE_KINDS = pa.OFFENSE_KINDS
DEFENSE_KINDS = pa.DEFENSE_KINDS
FAILED_RETURN_KINDS = pa.FAILED_RETURN_KINDS
SERVE_FAILED_RETURN_KINDS = pa.SERVE_FAILED_RETURN_KINDS
DIRECT_ERROR_REASONS = pa.DIRECT_ERROR_REASONS


def short_id(key: str) -> str:
    return "…" + key.split("::", 1)[1][-4:] if key.startswith("SID::") else "unlinked"


def _safe_display_name(key: str) -> str:
    return f"Player …{key[-4:]}" if key.startswith("SID::") else key.split("::", 1)[-1]


def r2(v) -> float:
    return round(float(v), 2)


def r3(v) -> float:
    return round(float(v), 3)


def r4(v) -> float:
    return round(float(v), 4)


def _per_rally_lists(flat: np.ndarray, r_ends: np.ndarray) -> list[list[float]]:
    if r_ends.size == 0:
        return []
    return [part.tolist() for part in np.split(flat, r_ends[:-1])]


def _kind_mask(kind_to_id: dict[str, int], n_k: int, names) -> np.ndarray:
    mask = np.zeros(n_k, dtype=bool)
    for name in names:
        kid = kind_to_id.get(name)
        if kid is not None:
            mask[kid] = True
    return mask


def _load_warm_vec(warm_map: dict[str, float] | None, keys: list[str], extra_len: int = 0) -> np.ndarray | None:
    if not warm_map:
        return None
    out = np.zeros(len(keys) + extra_len, dtype=np.float64)
    hits = 0
    for i, k in enumerate(keys):
        if (v := warm_map.get(k)) is not None:
            out[i] = float(v)
            hits += 1
    if extra_len == 1 and (ev := warm_map.get("__extra__")) is not None:
        out[len(keys)] = float(ev)
    return out if hits >= max(1, len(keys) // 4) else None


def compute_pbp_and_rapm(
    rallies: list[dict],
    box_res: dict,
    display_names: dict[str, str],
    mmr_rows: dict[str, dict],
    packed: pa.PackedRallies,
    keep_lists: bool = True,
    diagnostics: bool = True,
    cached_diag: dict | None = None,
    warm_weights: dict | None = None,
    weights_out: dict | None = None,
) -> dict:
    t_pm0 = time.perf_counter()
    p = packed
    r_lens, r_starts, r_ends = p.r_lens, p.r_starts, p.r_ends
    n_r = p.n_r
    n_c = p.n_c
    sessions = p.sess_names
    n_folds = min(5, len(sessions))
    c_rally = p.c_rally
    c_kind = p.c_kind
    kinds, kind_to_id = p.kinds, p.kind_to_id
    n_k = len(kinds)
    c_side = p.c_side
    c_t = p.c_cap
    c_pow = p.c_pow
    c_is_hum = p.c_is_hum
    c_won = p.c_won
    c_is_first, c_is_last, c_same_prev = p.c_is_first, p.c_is_last, p.c_same_prev
    c_is_flt = p.c_is_flt & (c_kind == kind_to_id.get("serve", -1))
    r_win = p.r_win

    # Roster key ordering for RAPM columns + padded-team lookup
    max_m = p.tp_pad.shape[1] if n_r else 0
    sids = np.arange(max_m, dtype=np.int32)[None, :]
    pos_mask = sids < p.tp_len_pad[:, None]
    neg_mask = sids < p.tn_len_pad[:, None]
    rr = np.arange(n_r, dtype=np.int32)[:, None]
    pos_r = np.broadcast_to(rr, pos_mask.shape)[pos_mask]
    neg_r = np.broadcast_to(rr, neg_mask.shape)[neg_mask]
    pos_pids = p.tp_pad[pos_mask]
    neg_pids = p.tn_pad[neg_mask]
    roster_pids = pa.unique_sorted(np.concatenate([pos_pids, neg_pids])) if n_r else np.empty(0, dtype=np.int32)
    all_keys = sorted(p.pid_keys[int(pid)] for pid in roster_pids)
    k_idx = {k: i for i, k in enumerate(all_keys)}
    n_p = len(all_keys)
    pid_to_k = np.array([k_idx.get(k, -1) for k in p.pid_keys], dtype=np.int32)
    cpu_k = k_idx.get(CPU_KEY, -1)
    c_pk = np.full(n_c, cpu_k, dtype=np.int32)
    hum_mask = p.c_pid >= 0
    c_pk[hum_mask] = pid_to_k[p.c_pid[hum_mask]]

    c_bidx = np.full(n_c, 5, dtype=np.int32)
    bidx_att_mask = _kind_mask(kind_to_id, n_k, ("attack", "tip"))
    c_bidx[bidx_att_mask[c_kind]] = 4
    set_dump_mask = _kind_mask(kind_to_id, n_k, ("set", "dump"))
    c_bidx[(p.c_touch == 2) & set_dump_mask[c_kind]] = 3
    c_bidx[(~c_is_first) & (~c_same_prev)] = 2
    c_bidx[c_kind == kind_to_id.get("block", -1)] = 1
    c_bidx[c_kind == kind_to_id.get("serve", -1)] = 0

    r_first_won = np.zeros(n_r, dtype=np.float64)
    nz_r = r_lens > 0
    if n_c:
        r_first_won[nz_r] = c_won[r_starts[nz_r]]

    # 1. OOF Markov EPA scoring (V_nonterm) + overall state table
    t_pm_prep = time.perf_counter()
    if n_folds:
        sess_fold_ids = np.arange(len(sessions), dtype=np.int32) % n_folds
        s_fold_ids = sess_fold_ids[p.r_sess]
    else:
        s_fold_ids = np.zeros(n_r, dtype=np.int32)
    c_s_fold = s_fold_ids[c_rally]
    s_kind_cache = fast_ml.prep_markov_kinds(c_s_fold, c_kind, c_is_flt, c_pow, c_is_last, n_k)
    UNTOUCHED_DROP_EPA_CREDIT = 0.25
    epas_raw_all = np.empty(n_c, dtype=np.float64)
    for fold in range(n_folds):
        va_m = c_s_fold == fold
        ep_va = fast_ml.eval_markov_fold(
            c_s_fold, c_kind, c_t, c_is_flt, c_pow, c_is_last, c_won, c_is_first,
            c_same_prev, s_fold_ids, r_first_won, n_k, fold, va_m, kind_cache=s_kind_cache,
        )
        epas_raw_all[va_m] = ep_va

    epas_adj_base = epas_raw_all.copy()
    r_epa_xfer = np.zeros(n_r, dtype=np.float64)
    if n_c:
        import match_box
        set_id_m = kind_to_id.get("set", -1)
        bump_id_m = kind_to_id.get("bump", -1)
        blk_id_m = kind_to_id.get("block", -1)
        def_k_m = np.zeros(n_k, dtype=bool)
        for kn in match_box.BOX_DEF_KINDS:
            if kn in kind_to_id:
                def_k_m[kind_to_id[kn]] = True
        n_rsn = len(p.r_reason_names)
        rsn_inb = np.array([rn == "" for rn in p.r_reason_names], dtype=bool) if n_rsn else np.zeros(1, dtype=bool)
        rsn_sflt = np.array([rn in pa.SET_FAULT_REASONS for rn in p.r_reason_names], dtype=bool) if n_rsn else np.zeros(1, dtype=bool)
        c_rsn_id = p.r_reason_id[c_rally]
        c_inb_m = rsn_inb[c_rsn_id]
        c_sflt_m = rsn_sflt[c_rsn_id]
        term_loss = c_is_last & (c_won == 0.0)
        fc_m = (~c_is_first) & (~c_same_prev) & (c_kind != blk_id_m)
        has_coord_all = p.c_has_coord if (p.c_has_coord is not None and p.c_has_coord.size == n_c) else np.zeros(n_c, dtype=bool)

        # 1. Terminal 1st-touch defensive/set drops: full neutralization (0.0 EPA) on coord-verified 4.0m+ in-bounds pops.
        fc_cand_m = term_loss & fc_m & (def_k_m[c_kind] | ((c_kind == set_id_m) & (~c_sflt_m)))
        open_coord_m = np.zeros(n_c, dtype=bool)
        open_noc_m = np.zeros(n_c, dtype=bool)
        if fc_cand_m.any():
            fc_idx = np.flatnonzero(fc_cand_m)
            od_sub = match_box._open_def_drop_mask_packed(
                p, fc_idx, c_rally[fc_idx], c_kind[fc_idx], bump_id_m, ~c_inb_m[fc_idx]
            )
            fc_hc = has_coord_all[fc_idx]
            open_coord_m[fc_idx[od_sub & fc_hc]] = True
            open_noc_m[fc_idx[od_sub & (~fc_hc)]] = True
            # Non-coord 1T set drops without clear open-drop coords keep +0.25 softening.
            open_noc_m[fc_idx[(c_kind[fc_idx] == set_id_m) & (~(od_sub & fc_hc))]] = True

        # 2. Terminal 2nd-touch set drops: full neutralization on confirmed spiker whiffs, full penalty on confirmed bad sets.
        set2_drop_m = term_loss & (p.c_touch == 2) & (c_kind == set_id_m) & (~c_sflt_m)
        r_stag = getattr(p, "r_serr_tag", None)
        c_stag = r_stag[c_rally] if (r_stag is not None and r_stag.size == n_r) else np.zeros(n_c, dtype=np.int8)
        whiff_set_m = set2_drop_m & (c_stag == 1)
        unsnap_set_m = set2_drop_m & (c_stag == 0)

        full_neut_m = open_coord_m | whiff_set_m
        soft_m = (open_noc_m | unsnap_set_m) & (~full_neut_m)
        if full_neut_m.any():
            epas_adj_base[full_neut_m] = 0.0
        if soft_m.any():
            epas_adj_base[soft_m] += UNTOUCHED_DROP_EPA_CREDIT

        # Record lost-point EPA to transfer onto identified whiffing spikers and open-drop bail-out teammates.
        r_wpid = getattr(p, "r_whiff_pid", None)
        if whiff_set_m.any() and r_wpid is not None and r_wpid.size == n_r:
            w_ci = np.flatnonzero(whiff_set_m)
            w_ri = c_rally[w_ci]
            ok_w = (r_wpid[w_ri] >= 0) & (r_wpid[w_ri] != p.cpu_pid) & (r_wpid[w_ri] != p.c_pid[w_ci])
            if ok_w.any():
                r_epa_xfer[w_ri[ok_w]] = epas_raw_all[w_ci[ok_w]]
        r_dp1 = getattr(p, "r_drop_pid1", None)
        if open_coord_m.any() and r_dp1 is not None and r_dp1.size == n_r:
            d_ci = np.flatnonzero(open_coord_m)
            d_ri = c_rally[d_ci]
            ok_d = (r_dp1[d_ri] >= 0) & (r_dp1[d_ri] != p.cpu_pid) & (r_dp1[d_ri] != p.c_pid[d_ci])
            if ok_d.any():
                r_epa_xfer[d_ri[ok_d]] = epas_raw_all[d_ci[ok_d]]

    c_vbr_b = p.r_is_vbr[c_rally].astype(np.int32) if n_c else np.empty(0, dtype=np.int32)
    c_bsrc = (c_bidx * 2 + c_vbr_b) if n_c else np.empty(0, dtype=np.int32)
    role_sum_f = np.zeros((n_folds, 12), dtype=np.float64)
    role_cnt_f = np.zeros((n_folds, 12), dtype=np.int64)
    for fold in range(n_folds):
        va_m = c_s_fold == fold
        hum_va = c_is_hum[va_m]
        if hum_va.any():
            b_h = c_bsrc[va_m][hum_va]
            role_sum_f[fold] = np.bincount(b_h, weights=epas_adj_base[va_m][hum_va], minlength=12)
            role_cnt_f[fold] = np.bincount(b_h, minlength=12)

    tot_rsum, tot_rcnt = role_sum_f.sum(axis=0), role_cnt_f.sum(axis=0)
    fold_rm_mat = np.zeros((n_folds, 12), dtype=np.float64)
    for fold in range(n_folds):
        has_tr = int(tot_rcnt.sum() - role_cnt_f[fold].sum()) > 0
        rs = (tot_rsum - role_sum_f[fold]) if has_tr else tot_rsum
        rc = (tot_rcnt - role_cnt_f[fold]) if has_tr else tot_rcnt
        fold_rm_mat[fold] = np.divide(rs, rc, out=np.zeros(12), where=rc > 0)

    epas_adj_all = epas_adj_base - fold_rm_mat[c_s_fold, c_bsrc] if n_c else np.empty(0, dtype=np.float64)
    raw_epas = _per_rally_lists(epas_raw_all, r_ends) if keep_lists else []
    adj_epas = _per_rally_lists(epas_adj_all, r_ends) if keep_lists else []

    if diagnostics or cached_diag is None or not cached_diag.get("markov_skip"):
        cuts_all: list[tuple[float, float] | None] = []
        nt_all_m = ~c_is_flt
        for ki in range(n_k):
            vals = c_pow[(c_kind == ki) & nt_all_m]
            if vals.size < 30:
                cuts_all.append(None)
            else:
                part = np.partition(vals, (vals.size // 3, (2 * vals.size) // 3))
                cuts_all.append((float(part[vals.size // 3]), float(part[(2 * vals.size) // 3])))
        hq_a, eq_a, q33_a, q67_a = fast_ml.make_bin_arrays(cuts_all, n_k)
        pb_all = fast_ml.vec_power_bins(c_kind, c_is_flt, c_pow, hq_a, eq_a, q33_a, q67_a)
        st_flat = (c_kind * 4 + c_t) * 6 + pb_all
        n_st = n_k * 24
        st_n_all = np.bincount(st_flat, minlength=n_st)
        st_w_all = np.bincount(st_flat, weights=c_won, minlength=n_st)
        nt_sub = ~c_is_last
        st_n_nt = np.bincount(st_flat[nt_sub], minlength=n_st)
        st_w_nt = np.bincount(st_flat[nt_sub], weights=c_won[nt_sub], minlength=n_st)
        st_term = st_n_all - st_n_nt
        markov_states = []
        for idx_s in np.flatnonzero(st_n_all >= 15).tolist():
            ki, rem = divmod(idx_s, 24)
            t_i, bi = divmod(rem, 6)
            na, wa = int(st_n_all[idx_s]), float(st_w_all[idx_s])
            nn, wn, tn = int(st_n_nt[idx_s]), float(st_w_nt[idx_s]), int(st_term[idx_s])
            markov_states.append([kinds[ki], t_i, fast_ml.MARKOV_BIN_NAMES[bi], na, r3(wa / na), nn, r3(wn / nn) if nn else None, r3(tn / na)])
        markov_states.sort(key=lambda row: (row[0], row[1], row[2]))

        k_n_all = np.bincount(c_kind, minlength=n_k)
        k_epa_sum = np.bincount(c_kind, weights=epas_raw_all, minlength=n_k)
        k_w_all = np.bincount(c_kind, weights=c_won, minlength=n_k)
        k_n_nt = np.bincount(c_kind[nt_sub], minlength=n_k)
        k_w_nt = np.bincount(c_kind[nt_sub], weights=c_won[nt_sub], minlength=n_k)
        markov_kinds = [
            [
                kinds[ki], int(k_n_all[ki]), r2(100.0 * k_epa_sum[ki] / k_n_all[ki]),
                r3(k_w_all[ki] / k_n_all[ki]) if k_n_all[ki] else 0.5,
                r3(k_w_nt[ki] / k_n_nt[ki]) if k_n_nt[ki] else 0.5,
            ]
            for ki in sorted(range(n_k), key=lambda i: -(k_epa_sum[i] / max(int(k_n_all[i]), 1)))
        ]
    else:
        markov_states, markov_kinds = [], []

    # 2. Accumulate player EPA & true splits (+ even/odd split-half) vectorized
    t_pm_markov = time.perf_counter()
    n_pid = p.n_pid
    n_pid2 = 2 * n_pid
    r_is_rec = p.r_is_rec
    is_hum_slots_p = pos_pids != p.cpu_pid
    is_hum_slots_n = neg_pids != p.cpu_pid
    pair_r = np.concatenate([pos_r[is_hum_slots_p], neg_r[is_hum_slots_n], c_rally[c_is_hum]])
    pair_pid = np.concatenate([pos_pids[is_hum_slots_p], neg_pids[is_hum_slots_n], p.c_pid[c_is_hum]])
    uniq_pair = pa.unique_sorted(pair_r.astype(np.int64) * n_pid + pair_pid)
    u_r = (uniq_pair // n_pid).astype(np.int32)
    u_pid = (uniq_pair % n_pid).astype(np.int32)
    order = np.lexsort((u_r, u_pid))
    pid_sorted = u_pid[order]
    first_of_pid = np.searchsorted(pid_sorted, pid_sorted, side="left")
    par_sorted = ((np.arange(len(order)) - first_of_pid) & 1).astype(np.int8)
    u_parity = np.empty(len(u_r), dtype=np.int8)
    u_parity[order] = par_sorted
    u_idx2 = u_pid * 2 + u_parity

    c_hum_r = c_rally[c_is_hum]
    c_hum_pid = p.c_pid[c_is_hum]
    c_hum_pair = c_hum_r.astype(np.int64) * n_pid + c_hum_pid
    c_uidx = np.searchsorted(uniq_pair, c_hum_pair)
    c_parity = u_parity[c_uidx]
    c_idx2 = c_hum_pid * 2 + c_parity
    epa_h = epas_adj_all[c_is_hum]
    kind_h = c_kind[c_is_hum]
    won_full = c_won == 1.0
    reason_direct = np.isin(p.r_reason_id, np.array([
        i for i, rname in enumerate(p.r_reason_names) if rname in DIRECT_ERROR_REASONS
    ], dtype=np.int32))
    reason_srv_foul = np.array([i for i, rname in enumerate(p.r_reason_names) if rname == "serve foul"], dtype=np.int32)
    r_dir = reason_direct[c_rally] if reason_direct.size else np.zeros(n_c, dtype=bool)
    r_srvf = np.isin(p.r_reason_id, reason_srv_foul)[c_rally] if reason_srv_foul.size else np.zeros(n_c, dtype=bool)
    off_mask_k = _kind_mask(kind_to_id, n_k, OFFENSE_KINDS)
    att_mask_k = _kind_mask(kind_to_id, n_k, ATTACK_KINDS)
    def_mask_k = _kind_mask(kind_to_id, n_k, DEFENSE_KINDS)
    srv_mask_k = _kind_mask(kind_to_id, n_k, ("serve",))
    failed_k = _kind_mask(kind_to_id, n_k, FAILED_RETURN_KINDS)
    srv_failed_k = _kind_mask(kind_to_id, n_k, SERVE_FAILED_RETURN_KINDS)
    is_off = off_mask_k[c_kind]
    is_att = att_mask_k[c_kind]
    is_def = def_mask_k[c_kind]
    is_srv = srv_mask_k[c_kind]
    nxt_diff = p.c_next_side != c_side
    nxt_kind = p.c_next_kind
    nxt_failed = failed_k[np.where(nxt_kind >= 0, nxt_kind, 0)] & (nxt_kind >= 0)
    nxt_srv_failed = srv_failed_k[np.where(nxt_kind >= 0, nxt_kind, 0)] & (nxt_kind >= 0)
    nxt_block = nxt_kind == kind_to_id.get("block", -1)
    last_m, pen_m = c_is_last, p.c_is_penult
    tk_c = np.where(is_att & last_m & won_full, 1, 0)
    dae_c = np.where(is_att & last_m & ~won_full, 1, 0)
    pen_att = is_att & pen_m
    tk_c[pen_att & nxt_diff & won_full & nxt_failed] = 1
    dae_c[pen_att & ((nxt_diff & ~won_full & nxt_block) | (~nxt_diff & ~won_full & r_dir))] = 1
    ace_c = np.where(is_srv & last_m & won_full, 1, 0)
    se_c = np.where(is_srv & last_m & ~won_full, 1, 0)
    pen_srv = is_srv & pen_m
    ace_c[pen_srv & nxt_diff & won_full & nxt_srv_failed] = 1
    se_c[pen_srv & ~nxt_diff & ~won_full & r_srvf] = 1
    shk_c = is_def & (c_kind == kind_to_id.get("shank", -1)) & (p.c_pg != pa.PG_ID["G3_insys_att"])

    acc2: dict[str, np.ndarray] = {}
    acc2["r"] = np.bincount(u_idx2, minlength=n_pid2).astype(np.float64)
    ones_h = np.ones(len(epa_h), dtype=np.float64)
    weighted = {
        "t": ones_h, "tot": epa_h, "o": epa_h * is_off[c_is_hum], "d": epa_h * (~is_off[c_is_hum]),
        "att": is_att[c_is_hum].astype(np.float64), "tk": tk_c[c_is_hum].astype(np.float64),
        "dae": dae_c[c_is_hum].astype(np.float64), "srv": is_srv[c_is_hum].astype(np.float64),
        "ace": ace_c[c_is_hum].astype(np.float64), "se": se_c[c_is_hum].astype(np.float64),
        "dt": is_def[c_is_hum].astype(np.float64), "shk": shk_c[c_is_hum].astype(np.float64),
    }
    for field, weights in weighted.items():
        acc2[field] = np.bincount(c_idx2, weights=weights, minlength=n_pid2)

    rec_u = r_is_rec[u_r]
    p_rec_r = np.bincount(u_pid, weights=rec_u.astype(np.float64), minlength=n_pid)
    rec_c = r_is_rec[c_hum_r]
    p_rec_t = np.bincount(c_hum_pid, weights=rec_c.astype(np.float64), minlength=n_pid)
    p_rec_tot = np.bincount(c_hum_pid, weights=epa_h * rec_c, minlength=n_pid)

    inv_tp_all = 1.0 / p.tp_len_pad
    p_slot_exp = np.bincount(pos_pids, weights=inv_tp_all[pos_r], minlength=n_pid)
    p_slot_exp += np.bincount(neg_pids, weights=inv_tp_all[neg_r], minlength=n_pid)
    # roster CPU slots carry zero weight (skipped by scalar path)
    p_slot_exp[p.cpu_pid] = 0.0

    n_sess = max(1, len(p.sess_names))
    pair_sess = pa.unique_sorted(u_pid.astype(np.int64) * n_sess + p.r_sess[u_r])
    p_sess_cnt = np.bincount((pair_sess // n_sess).astype(np.int32), minlength=n_pid)

    pair_epa = np.bincount(c_uidx, weights=epa_h, minlength=len(uniq_pair))
    # Apply transferred EPA from confirmed spiker whiffs and open-drop bail-outs.
    if np.any(r_epa_xfer != 0.0) and len(uniq_pair):
        r_wpid = getattr(p, "r_whiff_pid", None)
        r_dp1 = getattr(p, "r_drop_pid1", None)
        r_dp2 = getattr(p, "r_drop_pid2", None)
        r_stag = getattr(p, "r_serr_tag", None)

        def _apply_xfer(ri_arr: np.ndarray, pid_arr: np.ndarray, vals: np.ndarray, is_whiff: bool) -> None:
            if not ri_arr.size:
                return
            pk_arr = ri_arr.astype(np.int64) * n_pid + pid_arr
            pos_u = np.searchsorted(uniq_pair, pk_arr)
            pos_cl = np.minimum(pos_u, len(uniq_pair) - 1)
            ok = (pos_u < len(uniq_pair)) & (uniq_pair[pos_cl] == pk_arr)
            if not ok.any():
                return
            ui = pos_cl[ok]
            pi = pid_arr[ok]
            vi = vals[ok]
            ri_ok = ri_arr[ok]
            idx2 = pi * 2 + u_parity[ui]
            acc2["tot"] += np.bincount(idx2, weights=vi, minlength=n_pid2)
            acc2["o" if is_whiff else "d"] += np.bincount(idx2, weights=vi, minlength=n_pid2)
            if is_whiff:
                ones_x = np.ones(vi.size, dtype=np.float64)
                acc2["t"] += np.bincount(idx2, weights=ones_x, minlength=n_pid2)
                acc2["att"] += np.bincount(idx2, weights=ones_x, minlength=n_pid2)
                acc2["dae"] += np.bincount(idx2, weights=ones_x, minlength=n_pid2)
                p_rec_t[:] += np.bincount(pi, weights=r_is_rec[ri_ok].astype(np.float64), minlength=n_pid)
            p_rec_tot[:] += np.bincount(pi, weights=vi * r_is_rec[ri_ok], minlength=n_pid)
            pair_epa[:] += np.bincount(ui, weights=vi, minlength=len(uniq_pair))

        if r_wpid is not None and r_stag is not None:
            wm = (r_epa_xfer != 0.0) & (r_stag == 1) & (r_wpid >= 0) & (r_wpid != p.cpu_pid)
            if wm.any():
                w_ri = np.flatnonzero(wm)
                _apply_xfer(w_ri, r_wpid[w_ri], r_epa_xfer[w_ri], True)
        if r_dp1 is not None:
            dm = (r_epa_xfer != 0.0) & (r_dp1 >= 0) & (r_dp1 != p.cpu_pid)
            if r_stag is not None:
                dm &= r_stag != 1
            if dm.any():
                d_ri = np.flatnonzero(dm)
                has_p2 = (
                    (r_dp2[d_ri] >= 0) & (r_dp2[d_ri] != p.cpu_pid)
                    if r_dp2 is not None
                    else np.zeros(d_ri.size, dtype=bool)
                )
                share = r_epa_xfer[d_ri] / np.where(has_p2, 2.0, 1.0)
                _apply_xfer(d_ri, r_dp1[d_ri], share, False)
                if has_p2.any():
                    _apply_xfer(d_ri[has_p2], r_dp2[d_ri[has_p2]], share[has_p2], False)
    sig_r = float(np.std(pair_epa * 100.0)) if len(pair_epa) else 35.0

    acc_full: dict[str, np.ndarray] = {}
    acc_even: dict[str, np.ndarray] = {}
    acc_odd: dict[str, np.ndarray] = {}
    for field, arr2 in acc2.items():
        ev = arr2[0::2]
        od = arr2[1::2]
        acc_even[field] = ev
        acc_odd[field] = od
        acc_full[field] = ev + od

    # Markov-fold-weighted player vectors used for qualification
    qual_pids = np.flatnonzero((acc_full["r"] >= QUAL_MIN_RALLIES) & (acc_full["t"] >= QUAL_MIN_TOUCHES))
    qual_pids = qual_pids[qual_pids != p.cpu_pid]
    qual_keys = [p.pid_keys[int(pid)] for pid in qual_pids]
    qual_set = set(qual_keys)

    # 3. Full Rally RAPM & Serve/Sideout RAPM
    t_pm_accum = time.perf_counter()
    col_k = pid_to_k[np.concatenate([pos_pids, neg_pids])]
    rows_all = np.concatenate([pos_r, neg_r])
    vals_all = np.concatenate([inv_tp_all[pos_r], -inv_tp_all[neg_r]])
    pair_key = rows_all.astype(np.int64) * n_p + col_k
    order_pk = np.argsort(pair_key)
    sk = pair_key[order_pk]
    sv = vals_all[order_pk]
    bounds_pk = np.flatnonzero(np.diff(sk)) + 1
    starts_pk = np.concatenate(([0], bounds_pk)) if bounds_pk.size else np.zeros(1, dtype=np.int64)
    if sk.size:
        uk = sk[starts_pk]
        vsum = np.add.reduceat(sv, starts_pk)
    else:
        uk = np.empty(0, dtype=np.int64)
        vsum = np.empty(0, dtype=np.float64)
    keep = np.abs(vsum) > 1e-12
    rp = (uk[keep] // n_p).astype(np.int32)
    cp = (uk[keep] % n_p).astype(np.int32)
    vp = vsum[keep]

    y_pm = np.where(r_win == 1, 1.0, -1.0)
    y_bin = (r_win == 1).astype(np.float64)
    srv_rallies = np.flatnonzero(p.r_is_serve)
    srv_idx = len(srv_rallies)
    srv_cov = np.zeros(n_r, dtype=np.float64)
    if srv_idx:
        ss = c_side[r_starts[srv_rallies]]
        srv_cov[srv_rallies] = ss.astype(np.float64)
    else:
        ss = np.empty(0, dtype=np.int8)
    if srv_idx:
        ss_is1 = ss == 1
        tp_sel = p.tp_pad[srv_rallies]
        tn_sel = p.tn_pad[srv_rallies]
        st_pad = np.where(ss_is1[:, None], tp_sel, tn_sel)
        rt_pad = np.where(ss_is1[:, None], tn_sel, tp_sel)
        st_len = np.where(ss_is1, p.tp_len_pad[srv_rallies], p.tn_len_pad[srv_rallies])
        rt_len = np.where(ss_is1, p.tn_len_pad[srv_rallies], p.tp_len_pad[srv_rallies])
        comb = np.full((srv_idx, 2 * max_m), -1, dtype=np.int32)
        m_st = sids < st_len[:, None]
        comb[:, :max_m][m_st] = st_pad[m_st]
        m_rt = sids < rt_len[:, None]
        comb[:, max_m:][m_rt] = rt_pad[m_rt]
        valid = comb >= 0
        s_rows = np.repeat(np.arange(srv_idx, dtype=np.int32), valid.sum(axis=1))
        colpos = np.broadcast_to(np.arange(2 * max_m, dtype=np.int32), comb.shape)[valid]
        pc_pid = comb[valid]
        ck = pid_to_k[pc_pid]
        is_st = colpos < max_m
        s_cols = np.where(is_st, ck, n_p + ck).astype(np.int32)
        s_vals = np.where(is_st, inv_tp_all[srv_rallies][s_rows], -inv_tp_all[srv_rallies][s_rows])
        s_y = np.where(r_win[srv_rallies] == ss, 1.0, -1.0).astype(np.float64)
    else:
        s_rows = s_cols = np.empty(0, dtype=np.int32)
        s_vals = s_y = np.empty(0, dtype=np.float64)

    X_p = fast_ml.SparseMat(n_r, n_p, rp, cp, vp)
    X_r = X_p.with_extra(srv_cov * 1000.0)
    X_sp = fast_ml.SparseMat(srv_idx, 2 * n_p, s_rows, s_cols, s_vals)

    folds = fast_ml.group_kfold_splits(p.r_sess, n_splits=n_folds)
    n_sess_arr = np.bincount(p.r_sess, minlength=len(p.sess_names)) if n_r else np.zeros(0, dtype=np.int64)
    starts_arr = np.cumsum(n_sess_arr) - n_sess_arr
    sess_order = np.argsort(p.r_sess, kind="stable")
    within = np.arange(n_r) - starts_arr[p.r_sess[sess_order]]
    even_mask = np.zeros(n_r, dtype=bool)
    even_mask[sess_order] = (within & 1) == 0
    r_even_idx = np.flatnonzero(even_mask)
    r_odd_idx = np.flatnonzero(~even_mask)
    srv_even_m = even_mask[srv_rallies]

    use_cached_cv = (
        not diagnostics
        and isinstance(cached_diag, dict)
        and isinstance(cached_diag.get("w_epa"), (int, float))
    )
    need_cv = diagnostics or not use_cached_cv
    w_rapm_init = _load_warm_vec((warm_weights or {}).get("rapm"), all_keys, extra_len=1)
    w_split_init = None
    if warm_weights and isinstance(warm_weights.get("split_srv"), dict) and isinstance(warm_weights.get("split_side"), dict):
        ws1 = _load_warm_vec(warm_weights.get("split_srv"), all_keys)
        ws2 = _load_warm_vec(warm_weights.get("split_side"), all_keys)
        if ws1 is not None and ws2 is not None:
            w_split_init = np.concatenate([ws1, ws2])

    n_workers = min(8, os.cpu_count() or 4)
    pool = ThreadPoolExecutor(max_workers=n_workers)
    try:
        if need_cv:
            fold_g_futs = [pool.submit(fast_ml.build_sparse_gram, X_r.subset_rows(va_i), y_pm[va_i]) for _, va_i in folds]
            even_g_fut = pool.submit(fast_ml.build_sparse_gram, X_r.subset_rows(r_even_idx), y_pm[r_even_idx]) if diagnostics else None
        else:
            fold_g_futs = None
            even_g_fut = None
            full_g_fut = pool.submit(fast_ml.build_sparse_gram, X_r, y_pm)
        if srv_idx:
            if diagnostics:
                srv_ev_i = np.flatnonzero(srv_even_m)
                srv_od_i = np.flatnonzero(~srv_even_m)
                fut_gspe = pool.submit(fast_ml.build_sparse_gram, X_sp.subset_rows(srv_ev_i), s_y[srv_ev_i])
                fut_gspo = pool.submit(fast_ml.build_sparse_gram, X_sp.subset_rows(srv_od_i), s_y[srv_od_i])
                fut_gspf = None
            else:
                fut_gspf = pool.submit(fast_ml.build_sparse_gram, X_sp, s_y)
                fut_gspe = fut_gspo = None
        else:
            fut_gspe = fut_gspo = fut_gspf = None

        if need_cv and fold_g_futs is not None:
            fold_sg_stats = [f.result() for f in fold_g_futs]
            sg_full = fast_ml.merge_sparse_grams([fs[0] for fs in fold_sg_stats])
            xty_full = sum((fs[1] for fs in fold_sg_stats), np.zeros(X_r.n_cols, dtype=np.float64))
            ysum_full = float(sum(fs[2] for fs in fold_sg_stats))
        else:
            fold_sg_stats = []
            sg_full, xty_full, ysum_full = full_g_fut.result()

        if even_g_fut is not None:
            sg_even, xty_even, ysum_even = even_g_fut.result()
        else:
            sg_even = xty_even = ysum_even = None

        rapm_coef, rapm_inter = fast_ml.ridge_solve_sparse_gram(
            sg_full, xty_full, ysum_full, RAPM_ALPHA, fit_intercept=True, w_init=w_rapm_init, tol=1e-8, max_iter=250,
        )
        w_rapm = rapm_coef[:n_p]
        if weights_out is not None:
            weights_out["rapm"] = {
                **{k: float(rapm_coef[i]) for i, k in enumerate(all_keys)},
                "__extra__": float(rapm_coef[n_p]),
            }
        if srv_idx:
            if diagnostics and fut_gspe is not None and fut_gspo is not None:
                g_spe, xty_spe, ys_spe = fut_gspe.result()
                g_spo, xty_spo, ys_spo = fut_gspo.result()
                g_spf = fast_ml.merge_sparse_grams([g_spe, g_spo])
                xty_spf, ys_spf = xty_spe + xty_spo, ys_spe + ys_spo
            else:
                g_spf, xty_spf, ys_spf = fut_gspf.result()
                g_spe = g_spo = xty_spe = xty_spo = ys_spe = ys_spo = None
            fut_split = pool.submit(fast_ml.ridge_solve_sparse_gram, g_spf, xty_spf, ys_spf, SPLIT_RAPM_ALPHA, True, w_split_init, 1e-7, 250)
        else:
            fut_split = g_spe = g_spo = xty_spe = xty_spo = ys_spe = ys_spo = None

        box_players = box_res["player_box"]
        cand_keys = set(qual_keys) | {k for k, d in box_players.items() if k != CPU_KEY and d["matches"] >= 3}
        cand_idx = np.array([k_idx[k] for k in cand_keys if k in k_idx], dtype=np.int32)

        # 4 & 5. 5-fold CV Benchmark + Split-half Reliability + RAPM SE in parallel
        t_pm_rapm = time.perf_counter()
        if need_cv:
            gkf_fold = np.empty(n_r, dtype=np.int32)
            for f_idx, (_, va_i) in enumerate(folds):
                gkf_fold[va_i] = f_idx
            c_gkf_fold = gkf_fold[c_rally]
            gkf_kind_cache = fast_ml.prep_markov_kinds(c_gkf_fold, c_kind, c_is_flt, c_pow, c_is_last, n_k)
            roster_pair = pa.unique_sorted(
                np.concatenate([
                    pos_r.astype(np.int64) * n_pid + pos_pids,
                    neg_r.astype(np.int64) * n_pid + neg_pids,
                ])
            )
            rp_r = (roster_pair // n_pid).astype(np.int32)
            rp_k = pid_to_k[(roster_pair % n_pid).astype(np.int32)]
            fe_ral_f = np.bincount(
                gkf_fold[rp_r] * n_p + rp_k, minlength=n_folds * n_p
            ).reshape(n_folds, n_p).astype(np.int64)
            pk_pos_m = c_pk >= 0
            if pk_pos_m.any():
                flat_b = ((c_gkf_fold[pk_pos_m] * n_p + c_pk[pk_pos_m]) * 6) + c_bidx[pk_pos_m]
                pk_b_f = np.bincount(flat_b, minlength=n_folds * n_p * 6).reshape(n_folds, n_p, 6).astype(np.int64)
            else:
                pk_b_f = np.zeros((n_folds, n_p, 6), dtype=np.int64)
            tot_fe_ral = fe_ral_f.sum(axis=0)
            tot_pk_b = pk_b_f.sum(axis=0)

            def _run_cv_fold(f_idx: int):
                tr_i, va_i = folds[f_idx]
                X_p_tr, X_p_va = X_p.subset_rows(tr_i), X_p.subset_rows(va_i)
                y_tr, sc_tr, sc_va = y_bin[tr_i], srv_cov[tr_i], srv_cov[va_i]
                sg_va, xty_va, ys_va = fold_sg_stats[f_idx]
                rc_full, _ = fast_ml.ridge_solve_sparse_gram(
                    sg_full, xty_full, ysum_full, RAPM_ALPHA, True, rapm_coef, 1e-5, 150, sg_va, xty_va, ys_va,
                )
                if diagnostics:
                    ws, bs = fast_ml.logistic_l2_dense(sc_tr[:, None], y_tr, lam=1e-6)
                    pred_srv = sc_va * ws[0] + bs
                    w_bt = fast_ml.logistic_l2_sparse(
                        X_p_tr, y_tr, lam=0.5, w_init=2.0 * rc_full[:n_p], tol=5e-3, max_iter=10,
                    )
                    tr_bt_s, va_bt_s = X_p_tr.matvec(w_bt), X_p_va.matvec(w_bt)
                    wbc, bbc = fast_ml.logistic_l2_dense(np.column_stack([tr_bt_s, sc_tr]), y_tr, lam=1e-6)
                    pred_bt = va_bt_s * wbc[0] + sc_va * wbc[1] + bbc
                else:
                    pred_srv = pred_bt = None

                tr_c_m = c_gkf_fold != f_idx
                tr_c = np.flatnonzero(tr_c_m)
                epa_sub = fast_ml.eval_markov_fold(
                    c_gkf_fold, c_kind, c_t, c_is_flt, c_pow, c_is_last, c_won, c_is_first,
                    c_same_prev, gkf_fold, r_first_won, n_k, f_idx, tr_c_m, kind_cache=gkf_kind_cache,
                )
                pk_sub = c_pk[tr_c]
                pk_v = pk_sub >= 0
                raw_tot = np.bincount(pk_sub[pk_v], weights=epa_sub[pk_v], minlength=n_p) if pk_v.any() else np.zeros(n_p)
                hum_sub = c_is_hum[tr_c]
                if hum_sub.any():
                    b_h = c_bidx[tr_c][hum_sub]
                    rm_sum = np.bincount(b_h, weights=epa_sub[hum_sub], minlength=6)
                    rm_cnt = np.bincount(b_h, minlength=6)
                else:
                    rm_sum, rm_cnt = np.zeros(6), np.zeros(6, dtype=np.int64)
                fold_rm = np.divide(rm_sum, rm_cnt, out=np.zeros(6), where=rm_cnt > 0)
                fe_tot = raw_tot - (tot_pk_b - pk_b_f[f_idx]) @ fold_rm
                nr = tot_fe_ral - fe_ral_f[f_idx]
                e_vec = np.divide(fe_tot, nr, out=np.zeros(n_p), where=nr > 0) * np.divide(nr, nr + 200.0, out=np.zeros(n_p), where=nr > 0)
                tr_e_s, va_e_s = X_p_tr.matvec(e_vec), X_p_va.matvec(e_vec)
                wec, bec = fast_ml.logistic_l2_dense(np.column_stack([tr_e_s, sc_tr]), y_tr, lam=1e-6)
                pred_epa = va_e_s * wec[0] + sc_va * wec[1] + bec

                rc = rc_full[:n_p]
                tr_r_s, va_r_s = X_p_tr.matvec(rc), X_p_va.matvec(rc)
                wrc, brc = fast_ml.logistic_l2_dense(np.column_stack([tr_r_s, sc_tr]), y_tr, lam=1e-6)
                pred_rapm = va_r_s * wrc[0] + sc_va * wrc[1] + brc
                return va_i, pred_srv, pred_bt, pred_epa, pred_rapm

        m_shr = 200.0
        epa_shr_vec = np.zeros(n_p, dtype=np.float64)
        if n_p:
            ep_mask = (np.arange(n_pid) != p.cpu_pid) & (pid_to_k >= 0) & (acc_full["r"] > 0)
            nr_sh = acc_full["r"][ep_mask]
            epa_shr_vec[pid_to_k[ep_mask]] = (
                (100.0 * acc_full["tot"][ep_mask] / nr_sh) * (nr_sh / (nr_sh + m_shr))
            )

        oof_srv, oof_bt, oof_epa, oof_rapm = np.zeros(n_r), np.zeros(n_r), np.zeros(n_r), np.zeros(n_r)
        se_cpu = [0.0]
        def _timed_se():
            ts0 = time.perf_counter()
            out = em.compute_rapm_se(
                X_r, y_pm, rapm_coef, n_p, RAPM_ALPHA, rapm_inter, cand_idx,
                x_mean=sg_full.x_sum / max(1, sg_full.n_obs), sparse_gram=sg_full,
            )
            se_cpu[0] = time.perf_counter() - ts0
            return out
        fut_se = pool.submit(_timed_se)
        if diagnostics and sg_even is not None:
            fut_wa = pool.submit(fast_ml.ridge_solve_sparse_gram, sg_even, xty_even, ysum_even, RAPM_ALPHA * 0.5, True, rapm_coef, 1e-5, 180)
            fut_wb = pool.submit(fast_ml.ridge_solve_sparse_gram, sg_full, xty_full, ysum_full, RAPM_ALPHA * 0.5, True, rapm_coef, 1e-5, 180, sg_even, xty_even, ysum_even)
            if srv_idx and g_spe is not None and g_spo is not None:
                fut_wsa = pool.submit(fast_ml.ridge_solve_sparse_gram, g_spe, xty_spe, ys_spe, SPLIT_RAPM_ALPHA * 0.5, True, w_split_init, 1e-5, 180)
                fut_wsb = pool.submit(fast_ml.ridge_solve_sparse_gram, g_spo, xty_spo, ys_spo, SPLIT_RAPM_ALPHA * 0.5, True, w_split_init, 1e-5, 180)
            else:
                fut_wsa = fut_wsb = None
        else:
            fut_wa = fut_wb = fut_wsa = fut_wsb = None
        fut_cal_e = pool.submit(fast_ml.logistic_l2_dense, np.column_stack([X_p.matvec(epa_shr_vec), srv_cov]), y_bin, 1e-6)
        fut_cal_r = pool.submit(fast_ml.logistic_l2_dense, np.column_stack([X_p.matvec(100.0 * w_rapm), srv_cov]), y_bin, 1e-6)
        fold_futs = [pool.submit(_run_cv_fold, f_idx) for f_idx in range(n_folds)] if need_cv else []

        rapm_se = fut_se.result()
        w_split = fut_split.result()[0] if fut_split is not None else np.zeros(2 * n_p, dtype=np.float64)
        w_srv_r, w_side_r = w_split[:n_p], w_split[n_p:]
        if weights_out is not None and srv_idx:
            weights_out["split_srv"] = {k: float(w_srv_r[i]) for i, k in enumerate(all_keys)}
            weights_out["split_side"] = {k: float(w_side_r[i]) for i, k in enumerate(all_keys)}
        if diagnostics and fut_wa is not None and fut_wb is not None:
            wa_r = fut_wa.result()[0][:n_p]
            wb_r = fut_wb.result()[0][:n_p]
            wsa_r = fut_wsa.result()[0] if fut_wsa is not None else np.zeros(2 * n_p, dtype=np.float64)
            wsb_r = fut_wsb.result()[0] if fut_wsb is not None else np.zeros(2 * n_p, dtype=np.float64)
        cal_e_w, _ = fut_cal_e.result()
        cal_r_w, _ = fut_cal_r.result()
        for ff in fold_futs:
            va_i, ps, pb, pe, pr_v = ff.result()
            if diagnostics and ps is not None and pb is not None:
                oof_srv[va_i], oof_bt[va_i] = ps, pb
            oof_epa[va_i], oof_rapm[va_i] = pe, pr_v
    finally:
        pool.shutdown(wait=True)

    def eval_lg(lg):
        pr = 1.0 / (1.0 + np.exp(-np.clip(lg, -20.0, 20.0)))
        return [round(fast_ml.brier_score(y_bin, pr), 5), round(fast_ml.log_loss_binary(y_bin, pr), 5), r4(np.mean((pr >= 0.5) == (y_bin >= 0.5))), r4(fast_ml.roc_auc_binary(y_bin, pr))]

    if use_cached_cv:
        w_epa = round(float(cached_diag["w_epa"]), 2)
    elif n_r >= 200 and np.std(oof_rapm) > 1e-9 and np.std(oof_epa) > 1e-9:
        w_blend, _ = fast_ml.logistic_l2_dense(np.column_stack([oof_rapm, oof_epa]), y_bin, lam=1e-4)
        wr = max(0.0, float(w_blend[0]))
        we = max(0.0, float(w_blend[1]))
        w_epa = round(we / (wr + we), 2) if (wr + we) > 1e-9 else 0.0
    else:
        w_epa = 0.25

    k_epa = float(cal_e_w[0] / cal_r_w[0]) if abs(cal_r_w[0]) > 1e-9 else 10.0
    if diagnostics:
        cv_bench = [
            ["Serve Baseline"] + eval_lg(oof_srv), ["In-fold BT MMR"] + eval_lg(oof_bt),
            ["Rally RAPM (α=40)"] + eval_lg(oof_rapm), ["PBP Markov EPA"] + eval_lg(oof_epa),
            [f"Blended VPM ({1.0 - w_epa:.2f}/{w_epa:.2f})"] + eval_lg((1.0 - w_epa) * oof_rapm + w_epa * oof_epa),
        ]

        def sb_pair(xs, ys):
            if len(xs) < 3 or np.std(xs) < 1e-12 or np.std(ys) < 1e-12:
                return [0.0, 0.0]
            r_val = fast_ml.pearson_r(xs, ys)
            return [r3(r_val), r3((2.0 * r_val / (1.0 + r_val)) if (1.0 + r_val) > 1e-9 else 0.0)]

        q_idx = pid_to_k[qual_pids]
        q_ev_t = acc_even["t"][qual_pids]
        q_od_t = acc_odd["t"][qual_pids]
        q_ev_r = acc_even["r"][qual_pids]
        q_od_r = acc_odd["r"][qual_pids]
        q_ev_tot = acc_even["tot"][qual_pids]
        q_od_tot = acc_odd["tot"][qual_pids]
        q_ev_o = acc_even["o"][qual_pids]
        q_od_o = acc_odd["o"][qual_pids]
        q_ev_d = acc_even["d"][qual_pids]
        q_od_d = acc_odd["d"][qual_pids]
        reliability = [
            ["Usage (Touches/Rally)"] + sb_pair(q_ev_t / q_ev_r, q_od_t / q_od_r),
            ["Rally RAPM"] + sb_pair(wa_r[q_idx], wb_r[q_idx]),
            ["PBP EPA / 100 Rallies"] + sb_pair(100 * q_ev_tot / q_ev_r, 100 * q_od_tot / q_od_r),
            ["Serve RAPM"] + sb_pair(wsa_r[:n_p][q_idx], wsb_r[:n_p][q_idx]),
            ["V-Eff (EPA / 100 Touches)"] + sb_pair(100 * q_ev_tot / np.maximum(q_ev_t, 1), 100 * q_od_tot / np.maximum(q_od_t, 1)),
            ["O-EPA / 100 Rallies"] + sb_pair(100 * q_ev_o / q_ev_r, 100 * q_od_o / q_od_r),
            ["Sideout RAPM"] + sb_pair(wsa_r[n_p:][q_idx], wsb_r[n_p:][q_idx]),
            ["D-EPA / 100 Rallies"] + sb_pair(100 * q_ev_d / q_ev_r, 100 * q_od_d / q_od_r),
        ]
    elif isinstance(cached_diag, dict):
        cv_bench = list(cached_diag.get("cv_bench") or [])
        reliability = list(cached_diag.get("reliability") or [])
    else:
        cv_bench, reliability = [], []

    # 6. Synthesize VPM, O-VPM, D-VPM, V-WAR & classify archetypes
    t_pm_cv = time.perf_counter()
    key_to_pid = p.key_to_pid

    def _pid_stats(pid: int) -> dict[str, float]:
        if pid < 0 or pid == p.cpu_pid:
            return {f: 0.0 for f in ("r", "t", "tot", "o", "d", "att", "tk", "dae", "srv", "ace", "se", "dt", "shk")}
        return {f: float(acc_full[f][pid]) for f in ("r", "t", "tot", "o", "d", "att", "tk", "dae", "srv", "ace", "se", "dt", "shk")}

    def calc_vpm(pid: int):
        acc = _pid_stats(pid)
        nr = acc["r"]
        shr = nr / (nr + m_shr) if nr else 0.0
        ip = int(pid_to_k[pid]) if pid >= 0 else -1
        rp_v = 100.0 * float(w_rapm[ip]) if ip >= 0 else 0.0
        srp = 100.0 * float(w_srv_r[ip]) if ip >= 0 else 0.0
        sdp = 100.0 * float(w_side_r[ip]) if ip >= 0 else 0.0
        ep_r = (100.0 * acc["tot"] / nr) if nr else 0.0
        o_r = (100.0 * acc["o"] / nr) if nr else 0.0
        d_r = (100.0 * acc["d"] / nr) if nr else 0.0
        vpm = (1.0 - w_epa) * rp_v + w_epa * (ep_r * shr * k_epa)
        o_raw = (1.0 - w_epa) * sdp + w_epa * (o_r * shr * k_epa)
        d_raw = (1.0 - w_epa) * srp + w_epa * (d_r * shr * k_epa)
        diff = vpm - (o_raw + d_raw)
        return vpm, o_raw + 0.5 * diff, d_raw + 0.5 * diff, rp_v, srp, sdp, ep_r, o_r, d_r

    qual_vpms = [calc_vpm(int(pid))[0] for pid in qual_pids]
    repl_vpm = float(np.percentile(qual_vpms, 20)) if qual_vpms else -7.5

    rows_out = []
    for pk in sorted(cand_keys):
        pid = int(key_to_pid.get(pk, -1))
        if pid == p.cpu_pid:
            pid = -1
        acc = _pid_stats(pid)
        nr, nt = acc["r"], acc["t"]
        is_qual = pk in qual_set
        vpm, ovpm, dvpm, rp_v, srp, sdp, ep_r, o_r, d_r = calc_vpm(pid)
        shr = nr / (nr + m_shr) if nr else 0.0
        ip = k_idx.get(pk, -1)
        epa_se = (sig_r / math.sqrt(nr)) * w_epa * shr * k_epa if nr else 0.0
        r_se = float(rapm_se[ip]) if ip >= 0 else 0.0
        vpm_se = math.hypot(epa_se, (1.0 - w_epa) * r_se)
        if pid >= 0:
            rec_r, rec_t = p_rec_r[pid], p_rec_t[pid]
            rec_tot = p_rec_tot[pid]
            slot_exp = p_slot_exp[pid]
            pbp_s = int(p_sess_cnt[pid])
        else:
            rec_r = rec_t = rec_tot = slot_exp = 0.0
            pbp_s = 0
        rec_vpm = ((1.0 - w_epa) * rp_v + w_epa * ((100.0 * rec_tot / rec_r) * (rec_r / (rec_r + m_shr)) * k_epa)) if rec_r >= 20 else None
        rec_veff = (100.0 * rec_tot / rec_t) if rec_t >= 10 else None
        veff = (100.0 * acc["tot"] / nt) if nt else 0.0
        usage = (nt / nr) if nr else 0.0
        v_war = (0.5 * ((vpm - repl_vpm) / 100.0) * slot_exp) * (BO3_21_SLOPE / BO3_21_RALLIES)

        mm = mmr_rows.get(pk, {})
        bt_v = float(mm["bt_mmr"]) if "bt_mmr" in mm else None
        elo_v = float(mm["elo_mmr"]) if "elo_mmr" in mm else None
        arch = 4
        if is_qual:
            mmr_use = bt_v if bt_v is not None else 1500.0
            if veff >= 2.0 and (vpm >= 10.0 or usage >= 0.68):
                arch = 0
            elif veff >= 2.0:
                arch = 1
            elif rp_v >= 5.0 or vpm >= 5.0 or mmr_use >= 1560.0:
                arch = 2
            else:
                arch = 3

        bx = box_players.get(pk)
        rows_out.append({
            "key": pk, "is_qual": is_qual, "name": mm.get("name") or display_names.get(pk) or _safe_display_name(pk),
            "sid4": short_id(pk), "arch": arch, "vpm": r2(vpm), "o_vpm": r2(ovpm), "d_vpm": r2(dvpm), "v_eff": r2(veff),
            "epa_100r": r2(ep_r), "o_epa_100r": r2(o_r), "d_epa_100r": r2(d_r), "usage": r3(usage),
            "true_hit": r3((acc["tk"] - acc["dae"]) / acc["att"]) if acc["att"] else None, "att": acc["att"],
            "true_ace": round(100.0 * acc["ace"] / acc["srv"], 1) if acc["srv"] else None,
            "srv_err": round(100.0 * acc["se"] / acc["srv"], 1) if acc["srv"] else None,
            "shank": round(100.0 * acc["shk"] / acc["dt"], 1) if acc["dt"] else None,
            "rapm": r2(rp_v), "srv_rapm": r2(srp), "side_rapm": r2(sdp), "v_war": r3(v_war), "slot_exp": r2(slot_exp),
            "rallies": nr, "touches": nt, "bt_mmr": bt_v, "elo_mmr": elo_v,
            "gp": mm.get("gp", 0), "w": mm.get("w", 0), "l": mm.get("l", 0),
            "box_m": bx["matches"] if bx else 0, "box_mvp_r": r3(bx["mvp_per_r"]) if bx else None,
            "box_margin": r2(bx["margin_100"]) if bx else None, "box_bpm8": r2(bx["bpm8"]) if bx else None, "vpm_se": r2(vpm_se),
            "rec_vpm": r2(rec_vpm) if rec_vpm is not None else None, "rec_veff": r2(rec_veff) if rec_veff is not None else None,
            "rec_r": int(rec_r), "pbp_s": pbp_s, "box_rates": bx["rates"] if bx else None,
        })

    rows_out.sort(key=lambda r: (-int(r["is_qual"]), -r["vpm"], -r["v_eff"]))
    t_pm_end = time.perf_counter()
    return {
        "k_epa": round(k_epa, 4), "w_epa": w_epa, "repl_vpm": round(repl_vpm, 3), "n_qual": len(qual_keys),
        "pbp_rows": rows_out, "raw_epas": raw_epas, "adj_epas": adj_epas,
        "raw_epas_flat": epas_raw_all, "adj_epas_flat": epas_adj_all, "r_epa_xfer": r_epa_xfer,
        "markov_kinds": markov_kinds, "markov_states": markov_states, "cv_bench": cv_bench, "reliability": reliability,
        "_timings": {
            "prep": round(t_pm_prep - t_pm0, 3),
            "markov": round(t_pm_markov - t_pm_prep, 3),
            "accum": round(t_pm_accum - t_pm_markov, 3),
            "rapm": round(t_pm_rapm - t_pm_accum, 3),
            "cv_rel_se": round(t_pm_cv - t_pm_rapm, 3),
            "rapm_se_cpu": round(se_cpu[0], 3),
            "synth": round(t_pm_end - t_pm_cv, 3),
            "total": round(t_pm_end - t_pm0, 3),
        },
    }
