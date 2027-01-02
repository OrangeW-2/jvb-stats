"""Outcome-aware telescoping Match EPA with symmetric OOF lobby-level centering.

Fixes two structural defects of legacy 1-step Markov Match EPA:
  1. Legacy 1-step Markov collapses every non-terminal attack outcome (deflected kills,
     block-tool wins, forced OOS digs, clean digs, stuff blocks) to ~-0.106 EPA, and
     similarly collapses deflected aces and soft-block deflections.
  2. Centering all touches against global pub-lobby averages systematically penalizes
     spikers and inflates setters / non-setter emergency sets in high-MMR lobbies.

Here, each non-last contact refines its post-contact state value V*(i) out-of-fold using
immediate outcome grades across all five actions (attack, serve, pass/dig, set, block),
so raw EPA_i* = V*(i) - V_before*(i) telescopes identically to rally outcome. Each of
eight fine-grained action buckets (separating designated setter pure sets, 2nd-touch
offense, non-setter sets, and regular 3rd-touch attacks) is then centered out-of-fold on
symmetric lobby strength + source/coord/mode indicators so both teams in a match share
an identical baseline while high-MMR role bias vanishes.

Pure Python + NumPy + ``fast_ml`` only (zero scipy/sklearn).
"""

from __future__ import annotations

import numpy as np

import attack_grade as ag
import fast_ml
import match_box
import pbp_arrays as pa
import role_fast as rf

N_FOLDS = 5
LOBBY_RAPM_ALPHA = 100.0
LOBBY_CENTER_ALPHA = 50.0
LOBBY_Z_CLIP = 3.5
GRADE_PRIOR_M = 15.0
MIN_BUCKET_FIT_N = 30
UNTOUCHED_DROP_EPA_CREDIT = 0.25

# Pairwise outcome-split weights along each rally transition.
W_ATT_SPLIT = 0.55
W_SRV_SPLIT = 0.50
W_PASS_SPLIT = 0.70
W_SET_SPLIT = 0.90
W_BLK_SPLIT = 0.55

# Direct terminal-next boundary values for crisp two-contact credit splits.
V_DEFL_KILL = 0.82
V_STUFF_BLK = 0.32
V_DEFL_ACE = 0.80
V_BLK_COV_ERR = 0.35
V_BLK_OPP_ERR = 0.72

N_MATCH_BUCKETS = 8


def _kind_lut(kind_to_id: dict[str, int], n_k: int, names: tuple[str, ...]) -> np.ndarray:
    lut = np.zeros(max(n_k, 1), dtype=bool)
    for kn in names:
        kid = kind_to_id.get(kn)
        if kid is not None and 0 <= kid < n_k:
            lut[kid] = True
    return lut


def _fold_eval_setup(p: pa.PackedRallies) -> tuple[int, np.ndarray, np.ndarray]:
    n_sess = len(p.sess_names)
    n_folds = min(N_FOLDS, n_sess) if n_sess >= 2 else 1
    if n_folds >= 2:
        sess_folds = np.arange(n_sess, dtype=np.int32) % n_folds
        r_folds = sess_folds[p.r_sess]
    else:
        r_folds = np.zeros(p.n_r, dtype=np.int32)
    c_folds = r_folds[p.c_rally] if p.n_c else np.empty(0, dtype=np.int32)
    return n_folds, r_folds, c_folds


def _compute_1step_markov_states(
    p: pa.PackedRallies,
    n_folds: int,
    r_folds: np.ndarray,
    c_folds: np.ndarray,
    raw_epas_flat: np.ndarray | None,
) -> tuple[np.ndarray, np.ndarray]:
    """Return (v_after_1step, v_start_by_fold) aligned to p.c_* and r_folds."""
    n_r, n_c = p.n_r, p.n_c
    r_first_won = np.zeros(n_r, dtype=np.float64)
    nz_r = p.r_lens > 0
    if n_c:
        r_first_won[nz_r] = p.c_won[p.r_starts[nz_r]]

    v_start_f = np.full(n_folds, 0.5, dtype=np.float64)
    for f in range(n_folds):
        tr_r = (r_folds != f) if n_folds >= 2 else np.ones(n_r, dtype=bool)
        tr_r = tr_r & nz_r
        if tr_r.any():
            v_start_f[f] = float(r_first_won[tr_r].mean())

    if raw_epas_flat is None or len(raw_epas_flat) != n_c:
        n_k = len(p.kinds)
        c_is_flt = p.c_is_flt & (p.c_kind == p.kind_to_id.get("serve", -1))
        kind_cache = fast_ml.prep_markov_kinds(c_folds, p.c_kind, c_is_flt, p.c_pow, p.c_is_last, n_k)
        epas_raw = np.empty(n_c, dtype=np.float64)
        for f in range(n_folds):
            va_m = c_folds == f
            if not va_m.any():
                continue
            epas_raw[va_m] = fast_ml.eval_markov_fold(
                c_folds, p.c_kind, p.c_cap, c_is_flt, p.c_pow, p.c_is_last, p.c_won,
                p.c_is_first, p.c_same_prev, r_folds, r_first_won, n_k, f, va_m,
                kind_cache=kind_cache,
            )
    else:
        epas_raw = np.asarray(raw_epas_flat, dtype=np.float64)

    v_a = np.zeros(n_c, dtype=np.float64)
    if n_c:
        m0 = p.c_pos == 0
        v_a[m0] = v_start_f[c_folds[m0]] + epas_raw[m0]
        max_pos = int(p.c_pos.max())
        for k in range(1, max_pos + 1):
            idx_k = np.flatnonzero(p.c_pos == k)
            if not idx_k.size:
                break
            vp = v_a[idx_k - 1]
            vb = np.where(p.c_same_prev[idx_k], vp, 1.0 - vp)
            v_a[idx_k] = vb + epas_raw[idx_k]
        # Guard against minor fold mismatch if caller passed raw_epas from different fold count.
        v_a[p.c_is_last] = p.c_won[p.c_is_last]
    return v_a, v_start_f


def _compute_lobby_str_from_w(
    p: pa.PackedRallies,
    pid_hum: np.ndarray,
    w_pid: np.ndarray,
) -> np.ndarray:
    """Compute symmetric rally lobby strength (mean human RAPM across both teams) from w_pid."""
    n_r = p.n_r
    if n_r == 0 or p.n_pid == 0:
        return np.zeros(n_r, dtype=np.float64)
    max_m = p.tp_pad.shape[1]
    sids = np.arange(max_m, dtype=np.int32)[None, :]
    tp_v = (sids < p.tp_len_pad[:, None]) & pid_hum[p.tp_pad]
    tn_v = (sids < p.tn_len_pad[:, None]) & pid_hum[p.tn_pad]
    tp_cnt = np.maximum(1, tp_v.sum(axis=1)).astype(np.float64)
    tn_cnt = np.maximum(1, tn_v.sum(axis=1)).astype(np.float64)
    p_s = np.sum(np.where(tp_v, w_pid[p.tp_pad], 0.0), axis=1) / tp_cnt
    n_s = np.sum(np.where(tn_v, w_pid[p.tn_pad], 0.0), axis=1) / tn_cnt
    return 0.5 * (p_s + n_s)


def _compute_oof_rally_lobby_str(
    p: pa.PackedRallies,
    n_folds: int,
    r_folds: np.ndarray,
    pid_hum: np.ndarray,
) -> np.ndarray:
    """Session-grouped OOF symmetric rally lobby strength (mean human RAPM across both teams).

    Strictly symmetric between Team +1 and Team -1 so centering on lobby strength never
    leaks rally winner or distorts within-match team EPA differentials.
    """
    n_r, n_pid = p.n_r, p.n_pid
    if n_r < 20 or n_pid == 0:
        return np.zeros(n_r, dtype=np.float64)
    max_m = p.tp_pad.shape[1]
    sids = np.arange(max_m, dtype=np.int32)[None, :]
    tp_v = (sids < p.tp_len_pad[:, None]) & pid_hum[p.tp_pad]
    tn_v = (sids < p.tn_len_pad[:, None]) & pid_hum[p.tn_pad]
    tp_cnt = np.maximum(1, tp_v.sum(axis=1)).astype(np.float64)
    tn_cnt = np.maximum(1, tn_v.sum(axis=1)).astype(np.float64)

    cols = np.full((n_r, 2 * max_m), -1, dtype=np.int32)
    vals = np.zeros((n_r, 2 * max_m), dtype=np.float64)
    cols[:, :max_m][tp_v] = p.tp_pad[tp_v]
    vals[:, :max_m][tp_v] = np.broadcast_to((1.0 / tp_cnt)[:, None], tp_v.shape)[tp_v]
    cols[:, max_m:][tn_v] = p.tn_pad[tn_v]
    vals[:, max_m:][tn_v] = np.broadcast_to((-1.0 / tn_cnt)[:, None], tn_v.shape)[tn_v]
    vm = cols >= 0
    if not vm.any():
        return np.zeros(n_r, dtype=np.float64)
    rows = np.repeat(np.arange(n_r, dtype=np.int32), vm.sum(axis=1))
    x_sp = fast_ml.SparseMat(n_r, n_pid, rows, cols[vm], vals[vm])
    y_pos = (p.r_win == 1).astype(np.float64)

    g_all, xty_all, ys_all = fast_ml.build_sparse_gram(x_sp, y_pos)
    w_full = fast_ml.ridge_solve_sparse_gram(
        g_all, xty_all, ys_all, LOBBY_RAPM_ALPHA, True, None, 1e-5, 100,
    )[0]
    if n_folds < 2:
        return _compute_lobby_str_from_w(p, pid_hum, w_full)
    lobby_str = np.zeros(n_r, dtype=np.float64)
    for f in range(n_folds):
        va = np.flatnonzero(r_folds == f)
        if not va.size:
            continue
        gv, xv, yv = fast_ml.build_sparse_gram(x_sp.subset_rows(va), y_pos[va])
        wf = fast_ml.ridge_solve_sparse_gram(
            g_all, xty_all, ys_all, LOBBY_RAPM_ALPHA, True, w_full, 1e-5, 100, gv, xv, yv,
        )[0]
        p_s = np.sum(np.where(tp_v[va], wf[p.tp_pad[va]], 0.0), axis=1) / tp_cnt[va]
        n_s = np.sum(np.where(tn_v[va], wf[p.tn_pad[va]], 0.0), axis=1) / tn_cnt[va]
        lobby_str[va] = 0.5 * (p_s + n_s)
    return lobby_str


def _oof_train_counts(
    nf: np.ndarray,
    wf: np.ndarray,
    f: int,
    n_folds: int,
) -> tuple[np.ndarray, np.ndarray]:
    if n_folds < 2:
        return nf.sum(axis=0), wf.sum(axis=0)
    return nf.sum(axis=0) - nf[f], wf.sum(axis=0) - wf[f]


def _refine_state_values(
    p: pa.PackedRallies,
    v_a_1s: np.ndarray,
    n_folds: int,
    c_folds: np.ndarray,
    open_coord_m: np.ndarray,
    train_only_mask: np.ndarray | None = None,
) -> np.ndarray:
    """Refine non-last post-contact state values V*(i) across all five volleyball actions."""
    n_c = p.n_c
    k2i = p.kind_to_id
    n_k = len(p.kinds)
    att_id = k2i.get("attack", -1)
    tip_id = k2i.get("tip", -1)
    dmp_id = k2i.get("dump", -1)
    set_id = k2i.get("set", -1)
    blk_id = k2i.get("block", -1)
    srv_id = k2i.get("serve", -1)

    v_star = v_a_1s.copy()

    # 1. Attacks / Tips / Dumps (non-last): OOF V_att_neut + crisp terminal-next splits.
    is_att_nl = (
        ((p.c_kind == att_id) | (p.c_kind == tip_id) | (p.c_kind == dmp_id))
        & (~p.c_is_last)
        & (p.c_side != 0)
        & (p.c_next_side != 0)
    )
    if train_only_mask is not None:
        is_att_nl = is_att_nl & train_only_mask
    aci = np.flatnonzero(is_att_nl)
    if aci.size:
        gr_a = ag.classify_attack_grades_packed_ids(p, aci)
        ph_a = np.where(
            p.c_net_cross[aci] <= 1, 0,
            np.where(p.c_net_cross[aci] == 2, 1, np.where(p.c_net_cross[aci] == 3, 2, 3)),
        ).astype(np.int32)
        fa = c_folds[aci]
        yw = p.c_won[aci].astype(np.float64)
        n_ag = len(ag._AG_NAMES)
        g_nf = np.bincount(fa * n_ag + gr_a, minlength=n_folds * n_ag).reshape(n_folds, n_ag).astype(np.float64)
        g_wf = np.bincount(fa * n_ag + gr_a, weights=yw, minlength=n_folds * n_ag).reshape(n_folds, n_ag)
        gp_code = gr_a * 4 + ph_a
        gp_nf = np.bincount(fa * (n_ag * 4) + gp_code, minlength=n_folds * n_ag * 4).reshape(n_folds, n_ag, 4).astype(np.float64)
        gp_wf = np.bincount(fa * (n_ag * 4) + gp_code, weights=yw, minlength=n_folds * n_ag * 4).reshape(n_folds, n_ag, 4)
        dug_m = ag._AG_DUG_BASE_MASK[gr_a]
        dn_f = np.bincount(fa[dug_m], minlength=n_folds).astype(np.float64)
        dw_f = np.bincount(fa[dug_m], weights=yw[dug_m], minlength=n_folds)

        id_dug_g3 = ag._AG_ID["A_dug_g3"]
        id_opp_ovp_loss = ag._AG_ID["A_opp_ovp_loss"]
        v_att_nl = np.zeros(aci.size, dtype=np.float64)
        for f in range(n_folds):
            vm = fa == f
            if not vm.any():
                continue
            gn, gw = _oof_train_counts(g_nf, g_wf, f, n_folds)
            gpn, gpw = _oof_train_counts(gp_nf, gp_wf, f, n_folds)
            dn, dw = _oof_train_counts(dn_f, dw_f, f, n_folds)
            vsn = float(dw / dn) if float(dn) > 0.0 else 0.5
            vg = np.where(
                ag._AG_FIXED_MASK, ag._AG_FIXED_VALS,
                (gw + ag.AG_GRADE_PRIOR_M * 0.5) / (gn + ag.AG_GRADE_PRIOR_M),
            )
            vg = np.where(gn > 0, vg, 0.5)
            vgp = np.where(
                ag._AG_FIXED_MASK[:, None], ag._AG_FIXED_VALS[:, None],
                (gpw + ag.AG_PHASE_PRIOR_M * vg[:, None]) / (gpn + ag.AG_PHASE_PRIOR_M),
            )
            vgp = np.where(gpn > 0, vgp, vg[:, None])
            # An opponent dig-winner (A_opp_ovp_loss) is not a spiker error; value like a clean dig.
            vgp[id_opp_ovp_loss, :] = vgp[id_dug_g3, :]
            v_att_nl[vm] = np.where(ag._AG_NEUT_MASK[gr_a[vm]], vsn, vgp[gr_a[vm], ph_a[vm]])

        v_bl = (1.0 - W_ATT_SPLIT) * v_a_1s[aci] + W_ATT_SPLIT * v_att_nl
        nxt_open = open_coord_m[np.minimum(aci + 1, n_c - 1)]
        m_kd = (gr_a == ag._AG_ID["A_kill_defl"]) & (~nxt_open)
        v_bl[m_kd | (gr_a == ag._AG_ID["A_blk_tool_win"])] = V_DEFL_KILL
        # Playable 4.0m+ in-bounds pops dropped untouched by teammates are not deflected kills.
        v_bl[(gr_a == ag._AG_ID["A_kill_defl"]) & nxt_open] = v_a_1s[aci[(gr_a == ag._AG_ID["A_kill_defl"]) & nxt_open]]
        v_bl[gr_a == ag._AG_ID["A_stuff_blk"]] = V_STUFF_BLK
        n2_ok = p.c_next2_side[aci] != 0
        v_bl[(gr_a == ag._AG_ID["A_blk_cov_err"]) & n2_ok & (yw == 0.0)] = V_BLK_COV_ERR
        v_bl[(gr_a == ag._AG_ID["A_blk_opp_err"]) & n2_ok & (yw == 1.0)] = V_BLK_OPP_ERR
        v_star[aci] = v_bl

    # 2. Serves (non-last): deflected aces + OOF received-serve pass disruption.
    is_srv_nl = (p.c_kind == srv_id) & (~p.c_is_last) & (p.c_side != 0) & (p.c_next_side != 0)
    if train_only_mask is not None:
        is_srv_nl = is_srv_nl & train_only_mask
    sci = np.flatnonzero(is_srv_nl)
    if sci.size:
        s_pen = p.c_is_penult[sci]
        s_won = p.c_won[sci] == 1.0
        s_opp = p.c_next_side[sci] != p.c_side[sci]
        srv_fail = _kind_lut(k2i, n_k, pa.SERVE_FAILED_RETURN_KINDS)
        nk_s = np.maximum(p.c_next_kind[sci], 0)
        s_nxt_open = open_coord_m[np.minimum(sci + 1, n_c - 1)]
        is_defl_ace = s_pen & s_opp & s_won & srv_fail[nk_s] & (~s_nxt_open)

        c1_pg = p.c_pg[np.minimum(sci + 1, n_c - 1)]
        sf = c_folds[sci]
        syw = p.c_won[sci].astype(np.float64)
        m_rec = (~s_pen) & s_opp
        n_pg = len(pa.PG_NAMES)
        sp_nf = np.bincount(sf[m_rec] * n_pg + c1_pg[m_rec], minlength=n_folds * n_pg).reshape(n_folds, n_pg).astype(np.float64)
        sp_wf = np.bincount(sf[m_rec] * n_pg + c1_pg[m_rec], weights=syw[m_rec], minlength=n_folds * n_pg).reshape(n_folds, n_pg)
        v_s = v_a_1s[sci].copy()
        for f in range(n_folds):
            vm = (sf == f) & m_rec
            if not vm.any():
                continue
            sn, sw = _oof_train_counts(sp_nf, sp_wf, f, n_folds)
            vpg_s = (sw + GRADE_PRIOR_M * 0.5) / (sn + GRADE_PRIOR_M)
            v_s[vm] = (1.0 - W_SRV_SPLIT) * v_a_1s[sci[vm]] + W_SRV_SPLIT * vpg_s[c1_pg[vm]]
        v_s[is_defl_ace] = V_DEFL_ACE
        v_star[sci] = v_s

    # 3. 1st-Contact Pass & Dig (non-last, non-block): OOF pass grade V_pg.
    is_pass_nl = (~p.c_is_first) & (~p.c_same_prev) & (p.c_kind != blk_id) & (~p.c_is_last) & (p.c_side != 0)
    if train_only_mask is not None:
        is_pass_nl = is_pass_nl & train_only_mask
    pci = np.flatnonzero(is_pass_nl)
    if pci.size:
        ppg = p.c_pg[pci]
        pf = c_folds[pci]
        pyw = p.c_won[pci].astype(np.float64)
        n_pg = len(pa.PG_NAMES)
        pg_nf = np.bincount(pf * n_pg + ppg, minlength=n_folds * n_pg).reshape(n_folds, n_pg).astype(np.float64)
        pg_wf = np.bincount(pf * n_pg + ppg, weights=pyw, minlength=n_folds * n_pg).reshape(n_folds, n_pg)
        g2sn = pa.PG_ID["G2_set_neutral"]
        g2bn = pa.PG_ID["G2_blk_neutral"]
        g3id = pa.PG_ID["G3_insys_att"]
        g2tid = pa.PG_ID["G2_insys_tip"]
        govp = pa.PG_ID["G_overpass_nt"]
        v_p = v_a_1s[pci].copy()
        for f in range(n_folds):
            vm = pf == f
            if not vm.any():
                continue
            pn, pw = _oof_train_counts(pg_nf, pg_wf, f, n_folds)
            vpg = (pw + GRADE_PRIOR_M * 0.5) / (pn + GRADE_PRIOR_M)
            insys_n = pn[g3id] + pn[g2tid]
            v_insys = float((pw[g3id] + pw[g2tid]) / insys_n) if insys_n > 0.0 else 0.55
            vpg[g2sn] = v_insys
            vpg[g2bn] = v_insys
            v_p[vm] = (1.0 - W_PASS_SPLIT) * v_a_1s[pci[vm]] + W_PASS_SPLIT * vpg[ppg[vm]]
        # Drifted overpasses that get immediately stuff-blocked split blame cleanly with the blocker.
        ovp_stuffed = (
            (ppg == govp)
            & p.c_is_penult[pci]
            & (p.c_next_side[pci] != 0)
            & (p.c_next_side[pci] != p.c_side[pci])
            & (p.c_next_kind[pci] == blk_id)
            & (p.c_won[pci] == 0.0)
        )
        v_p[ovp_stuffed] = V_STUFF_BLK
        v_star[pci] = v_p

    # 4. Sets (non-last, touch 2): OOF setter delivery grade V_sg.
    is_set_nl = (p.c_kind == set_id) & (p.c_touch == 2) & (~p.c_is_last) & (p.c_side != 0)
    if train_only_mask is not None:
        is_set_nl = is_set_nl & train_only_mask
    stci = np.flatnonzero(is_set_nl)
    if stci.size:
        st_sg = p.c_sg[stci]
        stf = c_folds[stci]
        styw = p.c_won[stci].astype(np.float64)
        n_sg = len(pa.SG_NAMES)
        sg_nf = np.bincount(stf * n_sg + st_sg, minlength=n_folds * n_sg).reshape(n_folds, n_sg).astype(np.float64)
        sg_wf = np.bincount(stf * n_sg + st_sg, weights=styw, minlength=n_folds * n_sg).reshape(n_folds, n_sg)
        s_bstf = pa.SG_ID["S_blk_stuff"]
        v_st = v_a_1s[stci].copy()
        for f in range(n_folds):
            vm = stf == f
            if not vm.any():
                continue
            gn, gw = _oof_train_counts(sg_nf, sg_wf, f, n_folds)
            vsg = (gw + GRADE_PRIOR_M * 0.5) / (gn + GRADE_PRIOR_M)
            vsg[s_bstf] = V_STUFF_BLK
            v_st[vm] = (1.0 - W_SET_SPLIT) * v_a_1s[stci[vm]] + W_SET_SPLIT * vsg[st_sg[vm]]
        v_st[(st_sg == s_bstf) & (styw == 0.0)] = V_STUFF_BLK
        v_star[stci] = v_st

    # 5. Non-last Blocks: 6-class OOF post-block outcome (own/cover x err/OOS/G3).
    is_blk_nl = (p.c_kind == blk_id) & (~p.c_is_last) & (p.c_side != 0) & (p.c_next_side != 0)
    if train_only_mask is not None:
        is_blk_nl = is_blk_nl & train_only_mask
    bci = np.flatnonzero(is_blk_nl)
    if bci.size:
        b_same = p.c_next_side[bci] == p.c_side[bci]
        nxt_pg = p.c_pg[np.minimum(bci + 1, n_c - 1)]
        g0_id = pa.PG_ID["G0_err"]
        g3_id = pa.PG_ID["G3_insys_att"]
        b_cls = np.where(
            b_same,
            np.where(nxt_pg == g0_id, 0, np.where(nxt_pg == g3_id, 2, 1)),
            np.where(nxt_pg == g0_id, 3, np.where(nxt_pg == g3_id, 5, 4)),
        ).astype(np.int32)
        bf = c_folds[bci]
        byw = p.c_won[bci].astype(np.float64)
        b_nf = np.bincount(bf * 6 + b_cls, minlength=n_folds * 6).reshape(n_folds, 6).astype(np.float64)
        b_wf = np.bincount(bf * 6 + b_cls, weights=byw, minlength=n_folds * 6).reshape(n_folds, 6)
        v_bk = v_a_1s[bci].copy()
        for f in range(n_folds):
            vm = bf == f
            if not vm.any():
                continue
            bn, bw = _oof_train_counts(b_nf, b_wf, f, n_folds)
            vb = (bw + GRADE_PRIOR_M * 0.5) / (bn + GRADE_PRIOR_M)
            v_bk[vm] = (1.0 - W_BLK_SPLIT) * v_a_1s[bci[vm]] + W_BLK_SPLIT * vb[b_cls[vm]]
        v_bk[(b_cls == 3) & (byw == 1.0)] = V_DEFL_KILL
        v_bk[(b_cls == 0) & (byw == 0.0)] = 1.0 - V_DEFL_KILL
        v_star[bci] = v_bk

    return v_star


def _untouched_drop_masks(p: pa.PackedRallies) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return (open_coord_m, whiff_set_m, soft_m) matching pbp_model.py invariants."""
    n_c, n_r = p.n_c, p.n_r
    if not n_c:
        e = np.zeros(0, dtype=bool)
        return e, e, e
    k2i = p.kind_to_id
    n_k = len(p.kinds)
    set_id = k2i.get("set", -1)
    bump_id = k2i.get("bump", -1)
    blk_id = k2i.get("block", -1)
    def_k = _kind_lut(k2i, n_k, tuple(match_box.BOX_DEF_KINDS))
    n_rsn = len(p.r_reason_names)
    rsn_inb = np.array([rn == "" for rn in p.r_reason_names], dtype=bool) if n_rsn else np.zeros(1, dtype=bool)
    rsn_sflt = np.array([rn in pa.SET_FAULT_REASONS for rn in p.r_reason_names], dtype=bool) if n_rsn else np.zeros(1, dtype=bool)
    c_rally = p.c_rally
    c_inb = rsn_inb[p.r_reason_id[c_rally]]
    c_sflt = rsn_sflt[p.r_reason_id[c_rally]]
    term_loss = p.c_is_last & (p.c_won == 0.0)
    fc_m = (~p.c_is_first) & (~p.c_same_prev) & (p.c_kind != blk_id)
    has_coord = p.c_has_coord if (p.c_has_coord is not None and p.c_has_coord.size == n_c) else np.zeros(n_c, dtype=bool)

    fc_cand = term_loss & fc_m & (def_k[p.c_kind] | ((p.c_kind == set_id) & (~c_sflt)))
    open_coord_m = np.zeros(n_c, dtype=bool)
    open_noc_m = np.zeros(n_c, dtype=bool)
    if fc_cand.any():
        fc_idx = np.flatnonzero(fc_cand)
        od_sub = match_box._open_def_drop_mask_packed(
            p, fc_idx, c_rally[fc_idx], p.c_kind[fc_idx], bump_id, ~c_inb[fc_idx],
        )
        fc_hc = has_coord[fc_idx]
        open_coord_m[fc_idx[od_sub & fc_hc]] = True
        open_noc_m[fc_idx[od_sub & (~fc_hc)]] = True
        open_noc_m[fc_idx[(p.c_kind[fc_idx] == set_id) & (~(od_sub & fc_hc))]] = True

    set2_drop = term_loss & (p.c_touch == 2) & (p.c_kind == set_id) & (~c_sflt)
    r_stag = getattr(p, "r_serr_tag", None)
    c_stag = r_stag[c_rally] if (r_stag is not None and r_stag.size == n_r) else np.zeros(n_c, dtype=np.int8)
    whiff_set_m = set2_drop & (c_stag == 1)
    unsnap_set_m = set2_drop & (c_stag == 0)
    full_neut = open_coord_m | whiff_set_m
    soft_m = (open_noc_m | unsnap_set_m) & (~full_neut)
    return open_coord_m, whiff_set_m, soft_m


def _lobby_center_oof(
    vals: np.ndarray,
    bucket: np.ndarray,
    lobby_str: np.ndarray,
    is_vbr: np.ndarray,
    has_coord: np.ndarray,
    is_5v5: np.ndarray,
    c_folds: np.ndarray,
    n_folds: int,
    fit_mask: np.ndarray,
) -> np.ndarray:
    """Center each action bucket out-of-fold on fold-standardized symmetric lobby strength + cohort flags."""
    out = vals.copy()
    vbr_f = is_vbr.astype(np.float64)
    hc_f = has_coord.astype(np.float64)
    m5_f = is_5v5.astype(np.float64)
    pen = np.diag([
        0.0, LOBBY_CENTER_ALPHA, LOBBY_CENTER_ALPHA * 4.0,
        LOBBY_CENTER_ALPHA, LOBBY_CENTER_ALPHA, LOBBY_CENTER_ALPHA,
    ])
    for f in range(n_folds):
        f_va = (c_folds == f) if n_folds >= 2 else np.ones(vals.size, dtype=bool)
        f_tr = fit_mask & (~f_va) if n_folds >= 2 else fit_mask
        if f_tr.sum() >= MIN_BUCKET_FIT_N:
            mu_l = float(lobby_str[f_tr].mean())
            sd_l = float(lobby_str[f_tr].std())
            if sd_l < 1e-9:
                sd_l = 1.0
        else:
            mu_l, sd_l = 0.0, 1.0
        z_l = np.clip((lobby_str - mu_l) / sd_l, -LOBBY_Z_CLIP, LOBBY_Z_CLIP)
        x_all = np.column_stack([np.ones(vals.size), z_l, z_l * z_l, vbr_f, hc_f, m5_f])
        for b in range(N_MATCH_BUCKETS):
            bm = bucket == b
            va = bm & f_va
            if not va.any():
                continue
            tr = bm & f_tr
            if tr.sum() < MIN_BUCKET_FIT_N:
                mu = float(vals[tr].mean()) if tr.any() else 0.0
                out[va] = vals[va] - mu
                continue
            xt = x_all[tr]
            yt = vals[tr]
            beta = np.linalg.solve(xt.T @ xt + pen, xt.T @ yt)
            out[va] = vals[va] - (x_all[va] @ beta)
    return out


def _check_match_epa_invariants(
    p: pa.PackedRallies,
    epa_cal: np.ndarray,
    epa_raw_star: np.ndarray,
    v_start_f: np.ndarray,
    r_folds: np.ndarray,
    r_epa_xfer: np.ndarray,
    c_hum: np.ndarray,
    full_neut_m: np.ndarray,
) -> None:
    if not np.all(np.isfinite(epa_cal)) or not np.all(np.isfinite(r_epa_xfer)):
        raise ValueError("Non-finite Match EPA or r_epa_xfer values")
    if full_neut_m.any() and float(np.max(np.abs(epa_cal[full_neut_m]))) > 1e-12:
        raise ValueError("Neutralized open-drop or spiker-whiff contact has non-zero Match EPA")
    # Verify exact telescoping of raw EPA_star along every rally whose contacts all have known side (+1/-1).
    has_zero_side = np.bincount(p.c_rally[p.c_side == 0], minlength=p.n_r) > 0 if p.n_c else np.zeros(p.n_r, dtype=bool)
    nz_r = (p.r_lens > 0) & (~has_zero_side) & (p.r_win != 0)
    if nz_r.any():
        r_diff = np.bincount(p.c_rally, weights=epa_raw_star * p.c_side, minlength=p.n_r)
        first_side = p.c_side[p.r_starts[nz_r]].astype(np.float64)
        expected = 0.5 * p.r_win[nz_r].astype(np.float64) - (v_start_f[r_folds[nz_r]] - 0.5) * first_side
        max_err = float(np.max(np.abs(r_diff[nz_r] - expected)))
        if max_err > 1e-7:
            raise ValueError(f"Match EPA raw telescoping conservation violated (max err {max_err:.3e})")
    if c_hum.any():
        mean_all = abs(100.0 * float(epa_cal[c_hum].mean()))
        if mean_all > 0.15:
            raise ValueError(f"Match EPA global human OOF mean drifted: {mean_all:.4f} pts/100")
        has_coord = p.c_has_coord if (p.c_has_coord is not None and p.c_has_coord.size == p.n_c) else np.zeros(p.n_c, dtype=bool)
        for lbl, m in (("coord", c_hum & has_coord), ("no_coord", c_hum & (~has_coord))):
            if int(m.sum()) >= 500:
                mc = abs(100.0 * float(epa_cal[m].mean()))
                if mc > 0.25:
                    raise ValueError(f"Match EPA {lbl} cohort mean drifted: {mc:.4f} pts/100")


def _build_action_buckets(p: pa.PackedRallies, c_hum: np.ndarray) -> np.ndarray:
    """Assign each contact to one of 8 fine-grained action buckets (per-session designated setters)."""
    n_c = p.n_c
    c_rally = p.c_rally
    desig_setters, desig_spikers = rf.find_designated_sets(p)
    set_mat, _ = rf._designation_matrices(p, desig_setters, desig_spikers)
    c_is_dset = np.zeros(n_c, dtype=bool)
    if c_hum.any():
        c_is_dset[c_hum] = set_mat[p.r_sess[c_rally[c_hum]], p.c_pid[c_hum]]

    k2i = p.kind_to_id
    att_id = k2i.get("attack", -1)
    tip_id = k2i.get("tip", -1)
    dmp_id = k2i.get("dump", -1)
    set_id = k2i.get("set", -1)
    blk_id = k2i.get("block", -1)
    srv_id = k2i.get("serve", -1)

    # 0=Serve, 1=Block, 2=Pass&Dig 1T, 3=Desig Setter PureSet,
    # 4=Desig Setter 2T Off, 5=Non-Setter Set, 6=Regular Atk/Tip, 7=Other.
    bkt = np.full(n_c, 7, dtype=np.int32)
    is_att_k = (p.c_kind == att_id) | (p.c_kind == tip_id) | (p.c_kind == dmp_id)
    is_2t = c_hum & c_is_dset & (p.c_touch == 2) & is_att_k
    is_dset_pure = c_hum & c_is_dset & (p.c_touch == 2) & (p.c_kind == set_id)
    bkt[is_att_k & (~is_2t)] = 6
    bkt[(p.c_kind == set_id) & (~is_dset_pure)] = 5
    bkt[is_2t] = 4
    bkt[is_dset_pure] = 3
    bkt[(~p.c_is_first) & (~p.c_same_prev)] = 2
    bkt[p.c_kind == blk_id] = 1
    bkt[p.c_kind == srv_id] = 0
    return bkt


def prep_cv_context(p: pa.PackedRallies) -> dict[str, np.ndarray]:
    """Precompute deterministic rally/session-local masks and action buckets once before CV folds."""
    pid_hum = rf.human_pid_mask(p)
    c_hum = (p.c_pid >= 0) & pid_hum[np.clip(p.c_pid, 0, max(p.n_pid - 1, 0))] if p.n_c else np.zeros(0, dtype=bool)
    open_coord_m, whiff_set_m, soft_m = _untouched_drop_masks(p)
    bkt = _build_action_buckets(p, c_hum) if p.n_c else np.empty(0, dtype=np.int32)
    has_coord = p.c_has_coord if (p.c_has_coord is not None and p.c_has_coord.size == p.n_c) else np.zeros(p.n_c, dtype=bool)
    return {
        "pid_hum": pid_hum, "c_hum": c_hum, "bkt": bkt, "has_coord": has_coord,
        "open_coord_m": open_coord_m, "whiff_set_m": whiff_set_m, "soft_m": soft_m,
    }


def score_match_epa_train_fold(
    p: pa.PackedRallies,
    ctx: dict[str, np.ndarray],
    tr_r_mask: np.ndarray,
    tr_c_mask: np.ndarray,
    raw_epas_tr: np.ndarray,
    w_pid_tr: np.ndarray,
) -> np.ndarray:
    """Leak-free in-fold Match EPA fitted and evaluated strictly on training rallies (tr_r_mask / tr_c_mask)."""
    n_c, n_r = p.n_c, p.n_r
    if n_c == 0 or not tr_c_mask.any():
        return np.empty(0, dtype=np.float64)
    nz_r = p.r_lens > 0
    tr_nz = tr_r_mask & nz_r
    v_start_tr = float(p.c_won[p.r_starts[tr_nz]].mean()) if tr_nz.any() else 0.5

    raw_full = np.zeros(n_c, dtype=np.float64)
    raw_full[tr_c_mask] = raw_epas_tr
    v_a_1s = np.zeros(n_c, dtype=np.float64)
    m0 = tr_c_mask & (p.c_pos == 0)
    v_a_1s[m0] = v_start_tr + raw_full[m0]
    max_pos = int(p.c_pos[tr_c_mask].max())
    for k in range(1, max_pos + 1):
        idx_k = np.flatnonzero(tr_c_mask & (p.c_pos == k))
        if not idx_k.size:
            break
        vp = v_a_1s[idx_k - 1]
        vb = np.where(p.c_same_prev[idx_k], vp, 1.0 - vp)
        v_a_1s[idx_k] = vb + raw_full[idx_k]
    v_a_1s[tr_c_mask & p.c_is_last] = p.c_won[tr_c_mask & p.c_is_last]

    z_folds = np.zeros(n_c, dtype=np.int32)
    open_coord_m = ctx["open_coord_m"]
    v_star = _refine_state_values(p, v_a_1s, 1, z_folds, open_coord_m, train_only_mask=tr_c_mask)

    v_prev = np.full(n_c, v_start_tr, dtype=np.float64)
    if n_c > 1:
        v_prev[1:] = v_star[:-1]
    v_prev[p.c_is_first] = v_start_tr
    v_before = np.where(p.c_is_first | p.c_same_prev, v_prev, 1.0 - v_prev)
    epa_base = v_star - v_before

    full_neut_m = open_coord_m | ctx["whiff_set_m"]
    if full_neut_m.any():
        epa_base[full_neut_m] = 0.0
    if ctx["soft_m"].any():
        epa_base[ctx["soft_m"]] += UNTOUCHED_DROP_EPA_CREDIT

    lobby_str = _compute_lobby_str_from_w(p, ctx["pid_hum"], w_pid_tr)
    c_rally = p.c_rally
    epa_cal = _lobby_center_oof(
        epa_base, ctx["bkt"], lobby_str[c_rally],
        p.r_is_vbr[c_rally], ctx["has_coord"], p.r_is_5v5[c_rally],
        z_folds, 1, ctx["c_hum"] & (~full_neut_m) & tr_c_mask,
    )
    if full_neut_m.any():
        epa_cal[full_neut_m] = 0.0
    return epa_cal[tr_c_mask]


def compute_match_epa_packed(
    p: pa.PackedRallies,
    raw_epas_flat: np.ndarray | None = None,
    *,
    check_invariants: bool = False,
) -> tuple[np.ndarray, np.ndarray]:
    """Compute calibrated per-contact Match EPA and rally blame-transfer EPA on PackedRallies.

    Returns ``(match_epas_flat, match_r_epa_xfer)`` aligned to ``p.c_*`` and ``p.r_*``.
    """
    n_c, n_r = p.n_c, p.n_r
    if n_c == 0 or n_r == 0:
        return np.empty(n_c, dtype=np.float64), np.zeros(n_r, dtype=np.float64)

    n_folds, r_folds, c_folds = _fold_eval_setup(p)
    pid_hum = rf.human_pid_mask(p)
    c_rally = p.c_rally
    c_hum = (p.c_pid >= 0) & pid_hum[np.clip(p.c_pid, 0, max(p.n_pid - 1, 0))]

    v_a_1s, v_start_f = _compute_1step_markov_states(p, n_folds, r_folds, c_folds, raw_epas_flat)
    open_coord_m, whiff_set_m, soft_m = _untouched_drop_masks(p)
    v_star = _refine_state_values(p, v_a_1s, n_folds, c_folds, open_coord_m)

    v_prev = np.empty(n_c, dtype=np.float64)
    v_prev[0] = v_start_f[c_folds[0]]
    if n_c > 1:
        v_prev[1:] = v_star[:-1]
    v_prev[p.c_is_first] = v_start_f[c_folds[p.c_is_first]]
    v_before = np.where(p.c_is_first | p.c_same_prev, v_prev, 1.0 - v_prev)
    epa_raw_star = v_star - v_before

    full_neut_m = open_coord_m | whiff_set_m

    epa_base = epa_raw_star.copy()
    if full_neut_m.any():
        epa_base[full_neut_m] = 0.0
    if soft_m.any():
        epa_base[soft_m] += UNTOUCHED_DROP_EPA_CREDIT

    # Blame transfer uses exact raw telescoping lost-point EPA on the same scale as Match EPA.
    r_epa_xfer = np.zeros(n_r, dtype=np.float64)
    r_wpid = getattr(p, "r_whiff_pid", None)
    if whiff_set_m.any() and r_wpid is not None and r_wpid.size == n_r:
        w_ci = np.flatnonzero(whiff_set_m)
        w_ri = c_rally[w_ci]
        ok_w = (r_wpid[w_ri] >= 0) & (r_wpid[w_ri] != p.cpu_pid) & (r_wpid[w_ri] != p.c_pid[w_ci])
        if ok_w.any():
            r_epa_xfer[w_ri[ok_w]] = epa_raw_star[w_ci[ok_w]]
    r_dp1 = getattr(p, "r_drop_pid1", None)
    if open_coord_m.any() and r_dp1 is not None and r_dp1.size == n_r:
        d_ci = np.flatnonzero(open_coord_m)
        d_ri = c_rally[d_ci]
        ok_d = (r_dp1[d_ri] >= 0) & (r_dp1[d_ri] != p.cpu_pid) & (r_dp1[d_ri] != p.c_pid[d_ci])
        if ok_d.any():
            r_epa_xfer[d_ri[ok_d]] = epa_raw_star[d_ci[ok_d]]

    bkt = _build_action_buckets(p, c_hum)

    lobby_str = _compute_oof_rally_lobby_str(p, n_folds, r_folds, pid_hum)
    has_coord = p.c_has_coord if (p.c_has_coord is not None and p.c_has_coord.size == n_c) else np.zeros(n_c, dtype=bool)
    epa_cal = _lobby_center_oof(
        epa_base, bkt, lobby_str[c_rally],
        p.r_is_vbr[c_rally], has_coord, p.r_is_5v5[c_rally],
        c_folds, n_folds, c_hum & (~full_neut_m),
    )
    if full_neut_m.any():
        epa_cal[full_neut_m] = 0.0

    if check_invariants:
        _check_match_epa_invariants(p, epa_cal, epa_raw_star, v_start_f, r_folds, r_epa_xfer, c_hum, full_neut_m)

    return epa_cal, r_epa_xfer
