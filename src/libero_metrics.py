"""Next-generation contact-only Libero rating engine.

Combines:
1. Phase-stratified DataVolley pass-grade values V(g, phase) across Serve-Receive,
   Transition 1, Transition 2, and Extended rallies (neutralizing G2_blk_neutral
   and G2_set_neutral, capping G_overpass_nt).
2. 5-fold session-grouped OOF Reach Probability p_reach(T) and Conditional Touch
   Value V_tch(T) over all incoming non-error defensive threats (serves, attacks,
   tips, dumps, including untouched kills/aces) plus cover digs off blocks.
3. Individual Two-Way Outs Above Average (H1): orthogonal Touch Quality plus
   Coverage / Saves Above Expected, combined with non-spiker second-touch value
   benchmarked against a dedicated non-setter 2nd-touch baseline.
4. Prior-Informed Defensive RAPM (H2): threat-level sparse Ridge centered on H1,
   controlling for opponent attacker/server strength and defending setter, blended
   50/50 with H1 into the final composite Libero rating (H4).
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import math
import os
from collections import Counter, defaultdict
from typing import Any, Callable

import numpy as np

import fast_ml
import libero_fast

THREAT_KINDS = frozenset({"serve", "attack", "tip", "dump"})
DIG_THREAT_KINDS = frozenset({"attack", "tip", "dump"})
SETTER_OFFENSE_KINDS = frozenset({"dump", "attack", "tip"})
PHASES = ("sr", "t1", "t2", "ext")

PHASE_PRIOR_M = 30.0
GRADE_PRIOR_M = 15.0
REACH_LR_C = 1.0
VTCH_RIDGE_ALPHA = 50.0
# 0.0 keeps Cov-OAA orthogonal to touch quality, improves/ties global h4/cov/sr/dig
# split-half reliability, and avoids a +1.82 pts/100 save bias in touched-only match recaps.
OAA_TOUCH_SHARE = 0.0
OAA_OPP_SHRINK = 550.0
OAA_SR_SHRINK = 200.0
OAA_DIG_SHRINK = 250.0
OAA_COV_SHRINK = 300.0
OAA_SCALE_DEFAULT = 2.5
DEF_RAPM_ALPHA = 400.0
H4_PRIOR_WEIGHT = 0.50

SEC_NS_PRIOR_M = 15.0
SEC_SHRINK = 25.0
SEC_MIN_N = 10

LIB_QUAL_MIN_RALLIES = 750
LIB_QUAL_MIN_FC = 200
LIB_MIN_FC = 40
LIB_VPM_SHRINK = 150.0
PRIMARY_PURE_RAL_SHARE = 0.35
PRIMARY_FC_TO_SPK_RATIO = 1.30
RECENT_MIN_OPPS = 20

MIN_SPLIT_HALF_OPPS = 80
MIN_SPLIT_HALF_SUB_OPPS = 30
MIN_SPLIT_HALF_SEC = 10


def _is_human(key: str | None) -> bool:
    return bool(key) and not key.startswith("CPU::")


def _clean_num(val: float | None, ndigits: int = 3) -> float | None:
    if val is None:
        return None
    f = float(val)
    if not math.isfinite(f):
        return None
    return round(f, ndigits)


def _rally_phase(net_cross: int) -> str:
    if net_cross <= 1:
        return "sr"
    if net_cross == 2:
        return "t1"
    if net_cross == 3:
        return "t2"
    return "ext"


def _compute_phase_pass_values_from_counts(
    pg_cnt: dict[str, list[int]],
    pg_ph: dict[tuple[str, str], list[int]],
    set_nt_w: int,
    set_nt_n: int,
    set_nt_ph: dict[str, list[int]],
) -> tuple[dict[str, float], dict[tuple[str, str], float]]:
    v_set_nt = set_nt_w / max(1, set_nt_n)
    v_pg: dict[str, float] = {"G0_err": 0.0, "G2_set_neutral": v_set_nt, "G2_blk_neutral": v_set_nt}
    for g in ("G3_insys_att", "G2_insys_tip", "G1_oos", "G1_carom_alive", "G_overpass_nt"):
        gw, gn = pg_cnt.get(g, (0, 0))
        v_pg[g] = (gw + GRADE_PRIOR_M * 0.5) / (gn + GRADE_PRIOR_M)

    v_pg_phase: dict[tuple[str, str], float] = {}
    for ph in PHASES:
        sw, sn = set_nt_ph.get(ph, (0, 0))
        v_set_ph = (sw + PHASE_PRIOR_M * v_set_nt) / (sn + PHASE_PRIOR_M)
        v_pg_phase[("G0_err", ph)] = 0.0
        v_pg_phase[("G2_set_neutral", ph)] = v_set_ph
        v_pg_phase[("G2_blk_neutral", ph)] = v_set_ph
        for g in ("G3_insys_att", "G2_insys_tip", "G1_oos", "G1_carom_alive", "G_overpass_nt"):
            gw, gn = pg_ph.get((g, ph), (0, 0))
            v_pg_phase[(g, ph)] = (gw + PHASE_PRIOR_M * v_pg[g]) / (gn + PHASE_PRIOR_M)

    return v_pg, v_pg_phase


def _fit_phase_pass_values(
    tr_rallies: list[dict[str, Any]],
    is_libero_contact: Callable[[list[dict[str, Any]], int], bool],
    pass_grade_dv: Callable[[list[dict[str, Any]], int, int], str],
) -> tuple[dict[str, float], dict[tuple[str, str], float]]:
    pg_cnt: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    pg_ph: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0])
    set_nt_w, set_nt_n = 0, 0
    set_nt_ph: dict[str, list[int]] = defaultdict(lambda: [0, 0])

    for r in tr_rallies:
        cs = r["contacts"]
        w = r["winner_side"]
        L = len(cs)
        net_cross = 0
        prev_side = None
        for i, c in enumerate(cs):
            s = c["side"]
            if prev_side is not None and s != prev_side:
                net_cross += 1
            prev_side = s
            if is_libero_contact(cs, i):
                won = 1 if s == w else 0
                ph = _rally_phase(net_cross)
                g = pass_grade_dv(cs, i, w)
                if not (g == "G_overpass_nt" and i == L - 1):
                    pg_cnt[g][0] += won
                    pg_cnt[g][1] += 1
                    pg_ph[(g, ph)][0] += won
                    pg_ph[(g, ph)][1] += 1
                if i + 1 < L and cs[i + 1]["side"] == s and cs[i + 1]["kind"] == "set" and i + 2 < L:
                    set_nt_w += won
                    set_nt_n += 1
                    set_nt_ph[ph][0] += won
                    set_nt_ph[ph][1] += 1

    return _compute_phase_pass_values_from_counts(pg_cnt, pg_ph, set_nt_w, set_nt_n, set_nt_ph)


_KIND_ENC = {"serve": 0, "attack": 1, "tip": 2, "dump": 3, "block": 4}
_SU_ENC = {"set": 1, "bump": 2, "none": 3}


def _solve_prior_rapm_mat(
    x_mat: fast_ml.SparseMat,
    y: np.ndarray,
    def_list: list[str],
    h1_scaled_by_k: dict[str, float],
    alpha: float,
    active_def: np.ndarray | None = None,
) -> dict[str, float]:
    """Solve threat-level Defensive RAPM centered on H1 prior using prebuilt SparseMat."""
    n_def_cols = len(def_list)
    if n_def_cols == 0 or x_mat.n_rows == 0:
        return {}
    mu = np.zeros(x_mat.n_cols, dtype=np.float64)
    for ci, k in enumerate(def_list):
        if active_def is None or active_def[ci]:
            mu[ci] = h1_scaled_by_k.get(k, 0.0)
    y_adj = y - x_mat.matvec(mu)
    coef, _ = fast_ml.ridge_solve_sparse(x_mat, y_adj, alpha=alpha, fit_intercept=False, tol=1e-7)
    if active_def is None:
        return {k: float(mu[ci] + coef[ci]) for ci, k in enumerate(def_list)}
    return {k: float(mu[ci] + coef[ci]) for ci, k in enumerate(def_list) if active_def[ci]}


def _sb_from_halves(
    even_vals: dict[str, tuple[float, int]],
    odd_vals: dict[str, tuple[float, int]],
    min_each: int,
) -> tuple[float, float, int] | None:
    xs: list[float] = []
    ys: list[float] = []
    for k, (ve, ne) in even_vals.items():
        if ne < min_each:
            continue
        od = odd_vals.get(k)
        if od is None or od[1] < min_each:
            continue
        vo, _ = od
        if math.isfinite(ve) and math.isfinite(vo):
            xs.append(ve)
            ys.append(vo)
    if len(xs) < 10:
        return None
    ax = np.asarray(xs, dtype=np.float64)
    ay = np.asarray(ys, dtype=np.float64)
    if ax.std() < 1e-12 or ay.std() < 1e-12:
        return None
    r = float(np.corrcoef(ax, ay)[0, 1])
    if not math.isfinite(r):
        return None
    sb = (2.0 * r / (1.0 + r)) if (1.0 + r) > 1e-9 else 0.0
    return (round(r, 3), round(sb, 3), len(xs))


def compute_libero_engine(
    rallies: list[dict[str, Any]],
    sess_fold: dict[str, int],
    desig_setters: set[tuple[str, str]],
    desig_spikers: set[tuple[str, str]],
    v_sg_by_fold: dict[int, dict[str, float]],
    recent_cutoff: int,
    check_invariants: bool,
    is_libero_contact: Callable[[list[dict[str, Any]], int], bool],
    pass_grade_dv: Callable[[list[dict[str, Any]], int, int], str],
    setter_grade: Callable[..., str],
    rally_role_deltas: dict[tuple[int, int], tuple[str, float]],
    packed=None,
    role_code=None,
    role_delta=None,
    trend_cutoff: float | None = None,
    diagnostics: bool = True,
    warm_weights: dict | None = None,
    weights_out: dict | None = None,
) -> dict[str, Any]:
    """Run full 5-fold OOF OAA + Two-Way + Prior-Informed Def-RAPM Libero engine."""
    import role_trends as rt
    if packed is not None:
        return libero_fast.compute_libero_engine_packed(
            packed, sess_fold, desig_setters, desig_spikers, v_sg_by_fold,
            recent_cutoff, check_invariants, rally_role_deltas, role_code, role_delta, trend_cutoff,
            diagnostics=diagnostics, warm_weights=warm_weights, weights_out=weights_out,
        )
    cover_digs: list[dict[str, Any]] = []
    sec_events: list[dict[str, Any]] = []
    p_pure_lib_rallies: Counter[str] = Counter()

    set_by_sess: dict[str, set[str]] = defaultdict(set)
    for sk, pk in desig_setters:
        set_by_sess[sk].add(pk)
    spk_by_sess: dict[str, set[str]] = defaultdict(set)
    for sk, pk in desig_spikers:
        spk_by_sess[sk].add(pk)
    empty_s: set[str] = set()

    tr_r_idx_l: list[int] = []; tr_fold_l: list[int] = []; tr_is_rec_l: list[bool] = []
    tr_kind_cat_l: list[int] = []; tr_phase_l: list[str] = []
    tr_touched_l: list[int] = []; tr_toucher: list[str | None] = []; tr_toucher_set: list[bool] = []
    tr_cidx_l: list[int] = []; tr_pgrade_l: list[str | None] = []
    tr_def_ns: list[list[str]] = []; tr_def_set: list[list[str]] = []
    tr_n_def_l: list[int] = []; tr_n_set_l: list[int] = []
    tr_opp_key: list[str | None] = []; tr_t_prior_l: list[int] = []

    tr_kind_l: list[int] = []; tr_flt_l: list[bool] = []; tr_pow_l: list[float] = []
    tr_suk_l: list[int] = []; tr_sup_l: list[float] = []; tr_nc_l: list[int] = []; tr_5v5_l: list[bool] = []
    tr_tcidx_l: list[int] = []; tr_sp_l: list[list[float]] = []; tr_has_sp_l: list[bool] = []
    cd_pow_l: list[float] = []; cd_nc_l: list[int] = []; cd_5v5_l: list[bool] = []; cd_prior_l: list[int] = []
    nan_f = float("nan")
    nan_sp8 = [nan_f] * 8
    import vbr_spatial

    pg_cnt_f: list[dict[str, list[int]]] = [defaultdict(lambda: [0, 0]) for _ in range(5)]
    pg_ph_f: list[dict[tuple[str, str], list[int]]] = [defaultdict(lambda: [0, 0]) for _ in range(5)]
    set_nt_f = [[0, 0] for _ in range(5)]
    set_nt_ph_f: list[dict[str, list[int]]] = [defaultdict(lambda: [0, 0]) for _ in range(5)]
    human_keys = {
        k
        for r in rallies
        for k in (r.get("team_pos") or []) + (r.get("team_neg") or [])
        if k and not k.startswith("CPU::")
    }
    for r in rallies:
        for c in r["contacts"]:
            ck = c.get("key")
            if ck and ck not in human_keys and not ck.startswith("CPU::"):
                human_keys.add(ck)

    for r_idx, r in enumerate(rallies):
        sess = r["session"]
        sess_set = set_by_sess.get(sess, empty_s)
        sess_spk = spk_by_sess.get(sess, empty_s)
        fold = sess_fold[sess]
        is_rec = int(r.get("ts") or 0) >= recent_cutoff
        is_5v5 = r.get("mode") == "5v5"
        mode_size = 5 if is_5v5 else 4
        cs = r["contacts"]
        w = r["winner_side"]
        L = len(cs)
        team_pos = r.get("team_pos") or []
        team_neg = r.get("team_neg") or []

        pos_ns, pos_set, neg_ns, neg_set, seen_r = [], [], [], [], set()
        for pk in team_pos:
            if pk in human_keys:
                (pos_set if pk in sess_set else pos_ns).append(pk)
                if pk not in seen_r:
                    seen_r.add(pk)
                    if pk not in sess_set and pk not in sess_spk:
                        p_pure_lib_rallies[pk] += 1
        for pk in team_neg:
            if pk in human_keys:
                (neg_set if pk in sess_set else neg_ns).append(pk)
                if pk not in seen_r:
                    seen_r.add(pk)
                    if pk not in sess_set and pk not in sess_spk:
                        p_pure_lib_rallies[pk] += 1
        pos_n_set, neg_n_set = len(pos_set), len(neg_set)
        pos_n_def, neg_n_def = max(1, mode_size - pos_n_set), max(1, mode_size - neg_n_set)

        net_cross = 0
        prev_side = None
        prior_touches: dict[str, int] = {}
        r_snaps = r.get("_snaps")
        r_snap_ts = [float(sn[0]) for sn in r_snaps] if (r_snaps and r.get("_slot_map")) else []
        pgf = pg_cnt_f[fold]
        pgphf = pg_ph_f[fold]
        sntf = set_nt_f[fold]
        sntphf = set_nt_ph_f[fold]

        for j, c in enumerate(cs):
            s = c["side"]
            if prev_side is not None and s != prev_side:
                net_cross += 1
            prev_side = s
            kind = c["kind"]
            ck = c.get("key")
            ck_hum = ck in human_keys

            if is_libero_contact(cs, j):
                won = 1 if s == w else 0
                ph_j = _rally_phase(net_cross)
                g_j = pass_grade_dv(cs, j, w)
                if not (g_j == "G_overpass_nt" and j == L - 1):
                    pgf[g_j][0] += won
                    pgf[g_j][1] += 1
                    pgphf[(g_j, ph_j)][0] += won
                    pgphf[(g_j, ph_j)][1] += 1
                if j + 1 < L and cs[j + 1]["side"] == s and cs[j + 1]["kind"] == "set" and j + 2 < L:
                    sntf[0] += won
                    sntf[1] += 1
                    sntphf[ph_j][0] += won
                    sntphf[ph_j][1] += 1

            # Non-setter 2nd-touch events (evaluated on dedicated non-setter baseline)
            if (
                ck_hum
                and ck not in sess_set
                and c["touch_no"] == 2
                and j > 0
                and cs[j - 1]["side"] == s
                and cs[j - 1]["kind"] != "block"
            ):
                sec_events.append({
                    "r_idx": r_idx,
                    "fold": fold,
                    "sess": sess,
                    "is_rec": is_rec,
                    "key": ck,
                    "is_pure_non_spk": ck not in sess_spk,
                    "kind": kind,
                    "prev_kind": cs[j - 1]["kind"],
                    "phase": _rally_phase(net_cross),
                    "sg": setter_grade(cs, j, w, r.get("reason", "")),
                })

            if kind in THREAT_KINDS:
                if s == 1:
                    def_ns, def_set, n_def_slots, n_set_slots = neg_ns, neg_set, neg_n_def, neg_n_set
                else:
                    def_ns, def_set, n_def_slots, n_set_slots = pos_ns, pos_set, pos_n_def, pos_n_set
                if j > 0 and cs[j - 1]["side"] == s:
                    su_kind = cs[j - 1]["kind"]
                    su_pow = cs[j - 1].get("power")
                else:
                    su_kind, su_pow = "none", None
                k_enc = _KIND_ENC[kind]
                su_enc = _SU_ENC.get(su_kind, 0)
                pw_val = c.get("power")
                pw_f = float(pw_val) if pw_val is not None else nan_f
                sup_f = float(su_pow) if su_pow is not None else nan_f
                is_flt = bool(c.get("is_float"))

                if j == L - 1:
                    if s != w:
                        if ck_hum:
                            prior_touches[ck] = prior_touches.get(ck, 0) + 1
                        continue
                    emit, t_touched, t_tk, t_tset, t_cidx, t_pg, t_pri = True, 0, None, False, -1, None, 0
                else:
                    nc = cs[j + 1]
                    if nc["side"] != s and nc["kind"] != "block":
                        tk = nc.get("key")
                        tk_hum = tk in human_keys
                        emit, t_touched, t_tk = True, 1, tk if tk_hum else None
                        t_tset = bool(tk_hum and tk in sess_set)
                        t_cidx, t_pg = j + 1, pass_grade_dv(cs, j + 1, w)
                        t_pri = prior_touches.get(tk, 0) if tk_hum else 0
                    else:
                        emit = False
                if emit:
                    nc_threat = net_cross + 1
                    tr_r_idx_l.append(r_idx); tr_fold_l.append(fold); tr_is_rec_l.append(bool(is_rec))
                    tr_kind_cat_l.append(0 if kind == "serve" else (1 if kind in DIG_THREAT_KINDS else 2))
                    tr_phase_l.append(_rally_phase(nc_threat))
                    tr_touched_l.append(t_touched); tr_toucher.append(t_tk); tr_toucher_set.append(t_tset)
                    tr_cidx_l.append(t_cidx); tr_tcidx_l.append(j); tr_pgrade_l.append(t_pg)
                    tr_def_ns.append(def_ns); tr_def_set.append(def_set)
                    tr_n_def_l.append(n_def_slots); tr_n_set_l.append(n_set_slots)
                    tr_opp_key.append(ck if ck_hum else None); tr_t_prior_l.append(t_pri)
                    tr_kind_l.append(k_enc); tr_flt_l.append(is_flt); tr_pow_l.append(pw_f)
                    tr_suk_l.append(su_enc); tr_sup_l.append(sup_f); tr_nc_l.append(nc_threat); tr_5v5_l.append(is_5v5)
                    sp_info = vbr_spatial.threat_spatial_info(r, c, r_snaps, r_snap_ts) if r_snap_ts else None
                    tr_sp_l.append(sp_info[0] if sp_info is not None else nan_sp8)
                    tr_has_sp_l.append(sp_info is not None)
            elif kind == "block" and j + 1 < L:
                nc = cs[j + 1]
                if nc["side"] != s and nc["kind"] != "block":
                    nc_threat = net_cross + 1
                    tk = nc.get("key")
                    tk_hum = tk in human_keys
                    t_prior = prior_touches.get(tk, 0) if tk_hum else 0
                    pw_val = c.get("power")
                    cover_digs.append({
                        "r_idx": r_idx,
                        "fold": fold,
                        "sess": sess,
                        "is_rec": is_rec,
                        "phase": _rally_phase(nc_threat),
                        "toucher": tk if tk_hum else None,
                        "toucher_is_setter": bool(tk_hum and tk in sess_set),
                        "contact_idx": j + 1,
                        "pass_grade": pass_grade_dv(cs, j + 1, w),
                    })
                    cd_pow_l.append(float(pw_val) if pw_val is not None else nan_f)
                    cd_nc_l.append(nc_threat)
                    cd_5v5_l.append(is_5v5)
                    cd_prior_l.append(t_prior)

            if ck_hum:
                prior_touches[ck] = prior_touches.get(ck, 0) + 1

    # 5-fold session-grouped OOF fitting
    n_threats = len(tr_r_idx_l)
    tr_r_idx = np.asarray(tr_r_idx_l, dtype=np.int32)
    tr_is_rec = np.asarray(tr_is_rec_l, dtype=bool)
    tr_kind_cat = np.asarray(tr_kind_cat_l, dtype=np.int8)
    tr_n_def = np.asarray(tr_n_def_l, dtype=np.float64)
    res_arr = np.zeros(n_threats, dtype=np.float64)
    save_arr = np.zeros(n_threats, dtype=np.float64)
    qual_arr = np.zeros(n_threats, dtype=np.float64)
    p_reach_arr = np.full(n_threats, np.nan, dtype=np.float64)
    v_tch_arr = np.full(n_threats, np.nan, dtype=np.float64)
    cd_qual_arr = np.zeros(len(cover_digs), dtype=np.float64)
    sec_delta_arr = np.zeros(len(sec_events), dtype=np.float64)
    Xsp_all = np.asarray(tr_sp_l, dtype=np.float64) if n_threats else np.zeros((0, 8), dtype=np.float64)
    has_sp_all = np.asarray(tr_has_sp_l, dtype=bool) if n_threats else np.zeros(0, dtype=bool)

    X_reach_all = fast_ml.build_libero_threat_features(
        np.asarray(tr_kind_l, dtype=np.int32),
        np.asarray(tr_flt_l, dtype=bool),
        np.asarray(tr_pow_l, dtype=np.float64),
        np.asarray(tr_suk_l, dtype=np.int32),
        np.asarray(tr_sup_l, dtype=np.float64),
        np.asarray(tr_nc_l, dtype=np.int32),
        np.asarray(tr_5v5_l, dtype=bool),
    )
    y_reach_all = np.asarray(tr_touched_l, dtype=np.int32) if n_threats else np.zeros(0, dtype=np.int32)
    t_folds = np.asarray(tr_fold_l, dtype=np.int32) if n_threats else np.zeros(0, dtype=np.int32)
    t_touched = y_reach_all == 1
    touched_idx = np.flatnonzero(t_touched)
    n_touched = len(touched_idx)
    n_cd = len(cover_digs)

    X_vtch_th = np.zeros((n_threats, 34), dtype=np.float64)
    if n_threats:
        X_vtch_th[:, :31] = X_reach_all

    gp_keys = [
        (g, ph)
        for ph in PHASES
        for g in ("G0_err", "G2_set_neutral", "G2_blk_neutral", "G3_insys_att", "G2_insys_tip", "G1_oos", "G1_carom_alive", "G_overpass_nt")
    ]
    gp_idx_map = {gp: i for i, gp in enumerate(gp_keys)}

    X_vtch_all = np.zeros((n_touched + n_cd, 34), dtype=np.float64)
    vt_folds = np.empty(n_touched + n_cd, dtype=np.int32)
    vt_gp_idx = np.empty(n_touched + n_cd, dtype=np.int32)
    if n_touched:
        X_vtch_all[:n_touched, :31] = X_reach_all[touched_idx]
        t_priors = np.asarray(tr_t_prior_l, dtype=np.float64)[touched_idx]
        X_vtch_all[:n_touched, 31] = np.minimum(t_priors, 8.0) / 4.0
        X_vtch_all[:n_touched, 32] = (t_priors >= 4.0).astype(np.float64)
        vt_folds[:n_touched] = t_folds[touched_idx]
        vt_gp_idx[:n_touched] = [gp_idx_map[(tr_pgrade_l[i], tr_phase_l[i])] for i in touched_idx]
    if n_cd:
        cd_x31 = fast_ml.build_libero_threat_features(
            np.full(n_cd, 4, dtype=np.int32),
            np.zeros(n_cd, dtype=bool),
            np.asarray(cd_pow_l, dtype=np.float64),
            np.full(n_cd, 3, dtype=np.int32),
            np.full(n_cd, nan_f, dtype=np.float64),
            np.asarray(cd_nc_l, dtype=np.int32),
            np.asarray(cd_5v5_l, dtype=bool),
        )
        X_vtch_all[n_touched:, :31] = cd_x31
        cd_pr = np.asarray(cd_prior_l, dtype=np.float64)
        X_vtch_all[n_touched:, 31] = np.minimum(cd_pr, 8.0) / 4.0
        X_vtch_all[n_touched:, 32] = (cd_pr >= 4.0).astype(np.float64)
        X_vtch_all[n_touched:, 33] = 1.0
        vt_folds[n_touched:] = [cd["fold"] for cd in cover_digs]
        vt_gp_idx[n_touched:] = [gp_idx_map[(cd["pass_grade"], cd["phase"])] for cd in cover_digs]

    tot_pg_cnt: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    tot_pg_ph: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0])
    tot_snt_w = sum(x[0] for x in set_nt_f)
    tot_snt_n = sum(x[1] for x in set_nt_f)
    tot_snt_ph: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for f in range(5):
        for g, (ww, nn) in pg_cnt_f[f].items():
            tot_pg_cnt[g][0] += ww; tot_pg_cnt[g][1] += nn
        for gp, (ww, nn) in pg_ph_f[f].items():
            tot_pg_ph[gp][0] += ww; tot_pg_ph[gp][1] += nn
        for ph, (ww, nn) in set_nt_ph_f[f].items():
            tot_snt_ph[ph][0] += ww; tot_snt_ph[ph][1] += nn

    lr_w_init: np.ndarray | None = None
    if n_threats > 20 and y_reach_all.min() != y_reach_all.max():
        fw, fb = fast_ml.logistic_l2_dense(X_reach_all, y_reach_all.astype(np.float64), lam=1.0 / REACH_LR_C, tol=1e-6)
        lr_w_init = np.append(fw, fb)

    vt_fold_masks = [vt_folds == f for f in range(5)]
    vt_xtx_f = [X_vtch_all[m].T @ X_vtch_all[m] for m in vt_fold_masks]
    vt_xsum_f = [X_vtch_all[m].sum(axis=0) for m in vt_fold_masks]
    vt_n_f = [int(m.sum()) for m in vt_fold_masks]
    vt_xtx_tot = sum(vt_xtx_f, np.zeros((34, 34), dtype=np.float64))
    vt_xsum_tot = sum(vt_xsum_f, np.zeros(34, dtype=np.float64))
    vt_n_tot = sum(vt_n_f)

    sec_by_fold: list[list[tuple[int, dict[str, Any]]]] = [[] for _ in range(5)]
    for si, se in enumerate(sec_events):
        sec_by_fold[se["fold"]].append((si, se))

    v_pg_phase_f: list[dict[tuple[str, str], float]] = []
    for fold in range(5):
        fold_pg = {g: [tot_pg_cnt[g][0] - pg_cnt_f[fold].get(g, (0, 0))[0], tot_pg_cnt[g][1] - pg_cnt_f[fold].get(g, (0, 0))[1]] for g in tot_pg_cnt}
        fold_pg_ph = {gp: [tot_pg_ph[gp][0] - pg_ph_f[fold].get(gp, (0, 0))[0], tot_pg_ph[gp][1] - pg_ph_f[fold].get(gp, (0, 0))[1]] for gp in tot_pg_ph}
        fold_snt_ph = {ph: [tot_snt_ph[ph][0] - set_nt_ph_f[fold].get(ph, (0, 0))[0], tot_snt_ph[ph][1] - set_nt_ph_f[fold].get(ph, (0, 0))[1]] for ph in tot_snt_ph}
        _, v_pg_phase = _compute_phase_pass_values_from_counts(
            fold_pg, fold_pg_ph, tot_snt_w - set_nt_f[fold][0], tot_snt_n - set_nt_f[fold][1], fold_snt_ph
        )
        v_pg_phase_f.append(v_pg_phase)

    def _fit_lib_fold(fold: int):
        v_pg_phase = v_pg_phase_f[fold]
        v_sg_map = v_sg_by_fold[fold]

        # 1. Reach probability model
        tr_m = t_folds != fold
        va_m = t_folds == fold
        p_va = np.empty(0, dtype=np.float64)
        if va_m.any():
            if int(tr_m.sum()) > 20 and int(y_reach_all[tr_m].min()) != int(y_reach_all[tr_m].max()):
                w_lr, b_lr = fast_ml.logistic_l2_dense(
                    X_reach_all[tr_m], y_reach_all[tr_m].astype(np.float64),
                    lam=1.0 / REACH_LR_C, w_init=lr_w_init, tol=1e-6,
                )
                z_tr = X_reach_all[tr_m] @ w_lr + b_lr
                z_va = X_reach_all[va_m] @ w_lr + b_lr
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

        # 2. Conditional touch value model V_tch(T)
        v_pg_vec = np.array([v_pg_phase[gp] for gp in gp_keys], dtype=np.float64)
        yv_all = v_pg_vec[vt_gp_idx]
        n_vt_tr = vt_n_tot - vt_n_f[fold]
        vt_tr_m = vt_folds != fold
        ysum_tr = float(yv_all[vt_tr_m].sum()) if vt_tr_m.any() else 0.0
        g_vt = ysum_tr / n_vt_tr if n_vt_tr > 0 else 0.5
        if n_vt_tr > 20:
            xty_tr = X_vtch_all[vt_tr_m].T @ yv_all[vt_tr_m]
            vt_w, vt_b = fast_ml.ridge_from_gram(
                vt_xtx_tot - vt_xtx_f[fold], xty_tr, vt_xsum_tot - vt_xsum_f[fold],
                ysum_tr, n_vt_tr, VTCH_RIDGE_ALPHA, fit_intercept=True,
            )
        else:
            vt_w, vt_b = None, 0.0

        sc_va = qc_va = vt_th_arr = None
        if va_m.any():
            # Marginalize prior-touch cols (31:33) on untouched threats via training-fold touched mean.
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

        # 3. Non-setter 2nd-touch baseline e_sec_ns(prev_kind, phase)
        sec_all = [0.0, 0]
        sec_pk: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0])
        sec_pkp: dict[tuple[str, str], list[float]] = defaultdict(lambda: [0.0, 0.0])
        for f2 in range(5):
            if f2 != fold:
                for _, se in sec_by_fold[f2]:
                    val = v_sg_map[se["sg"]]
                    sec_all[0] += val
                    sec_all[1] += 1
                    sec_pk[se["prev_kind"]][0] += val
                    sec_pk[se["prev_kind"]][1] += 1.0
                    sec_pkp[(se["prev_kind"], se["phase"])][0] += val
                    sec_pkp[(se["prev_kind"], se["phase"])][1] += 1.0
        g_sec = sec_all[0] / max(1, sec_all[1])
        pk_map = {k: (s + SEC_NS_PRIOR_M * g_sec) / (n + SEC_NS_PRIOR_M) for k, (s, n) in sec_pk.items()}
        pkp_map = {
            (k, ph): (s + SEC_NS_PRIOR_M * pk_map[k]) / (n + SEC_NS_PRIOR_M)
            for (k, ph), (s, n) in sec_pkp.items()
        }
        sec_va = [
            (si, v_sg_map[se["sg"]] - pkp_map.get((se["prev_kind"], se["phase"]), pk_map.get(se["prev_kind"], g_sec)))
            for si, se in sec_by_fold[fold]
        ]
        return fold, va_m, sc_va, qc_va, p_sp_va, vt_th_arr, cd_va_m, cd_q_va, sec_va

    with ThreadPoolExecutor(max_workers=min(8, os.cpu_count() or 4)) as ex:
        for _, va_m, sc_va, qc_va, p_sp_va, vt_th_arr, cd_va_m, cd_q_va, sec_va in ex.map(_fit_lib_fold, range(5)):
            if sc_va is not None and qc_va is not None:
                save_arr[va_m] = sc_va
                qual_arr[va_m] = qc_va
                res_arr[va_m] = sc_va + qc_va
                p_reach_arr[va_m] = p_sp_va
                if vt_th_arr is not None:
                    v_tch_arr[va_m] = vt_th_arr
            if cd_q_va is not None:
                cd_qual_arr[cd_va_m] = cd_q_va
            for si, dv in sec_va:
                sec_delta_arr[si] = dv

    for idx in touched_idx.tolist():
        tk = tr_toucher[idx]
        if tk is not None and not tr_toucher_set[idx]:
            rally_role_deltas[(tr_r_idx_l[idx], tr_cidx_l[idx])] = ("lib", float(qual_arr[idx] + OAA_TOUCH_SHARE * save_arr[idx]))
    for ci, cd in enumerate(cover_digs):
        if cd["toucher"] is not None and not cd["toucher_is_setter"]:
            rally_role_deltas[(cd["r_idx"], cd["contact_idx"])] = ("lib", float(cd_qual_arr[ci]))

    mean_threat_res_100 = float(np.mean(res_arr)) * 100.0 if n_threats else 0.0
    mean_qual_100 = float(np.mean(qual_arr[t_touched])) * 100.0 if n_touched else 0.0
    mean_sec_ns_100 = float(np.mean(sec_delta_arr)) * 100.0 if len(sec_events) else 0.0
    if check_invariants:
        assert abs(mean_threat_res_100) < 0.35, f"OOF Libero threat residual drift too high: {mean_threat_res_100:.3f}"
        assert abs(mean_qual_100) < 0.35, f"OOF Libero touch quality drift too high: {mean_qual_100:.3f}"
        assert abs(mean_sec_ns_100) < 0.35, f"OOF non-setter 2nd-touch drift too high: {mean_sec_ns_100:.3f}"
        if has_sp_all.any():
            m_sp = float(np.mean(y_reach_all[has_sp_all] - p_reach_arr[has_sp_all])) * 100.0
            assert abs(m_sp) < 0.35, f"OOF spatial reach drift too high: {m_sp:.3f}"

    # Accumulate individual OAA, sub-skills, and even/odd split halves via bincount + build X_prior_all once
    def _new_acc() -> dict[str, Any]:
        return {
            "opp_n": 0, "sum_oaa": 0.0, "sum_cov": 0.0, "sum_qual": 0.0,
            "sr_opp_n": 0, "sr_oaa": 0.0, "dig_opp_n": 0, "dig_oaa": 0.0,
            "sec_pure_sum": 0.0, "sec_n": 0, "sec_delta": 0.0, "sec_atk": 0,
            "rec_h1_sum": 0.0, "rec_opp_n": 0,
        }

    acc: dict[str, dict[str, Any]] = defaultdict(_new_acc)
    halves = [defaultdict(_new_acc), defaultdict(_new_acc)]
    t14_bins = (defaultdict(rt.new_lib_opp_slot), defaultdict(rt.new_lib_opp_slot)) if trend_cutoff is not None else None
    r_is_r14 = np.fromiter((float(r.get("ts") or 0) >= trend_cutoff for r in rallies), dtype=bool, count=len(rallies)) if trend_cutoff is not None else None

    def_list = sorted({k for dns in tr_def_ns for k in dns})
    set_list = sorted({k for dset in tr_def_set for k in dset})
    opp_list = sorted({ok for ok in tr_opp_key if ok is not None})
    n_def_cols, n_set_cols = len(def_list), len(set_list)
    n_cols_prior = n_def_cols + n_set_cols + len(opp_list)
    def_idx = {k: i for i, k in enumerate(def_list)}
    set_idx = {k: n_def_cols + i for i, k in enumerate(set_list)}
    opp_idx = {k: n_def_cols + n_set_cols + i for i, k in enumerate(opp_list)}

    rows_p: list[int] = []
    cols_p: list[int] = []
    vals_p: list[float] = []
    p_ti_l: list[int] = []
    p_di_l: list[int] = []
    for idx in range(n_threats):
        inv_def = 1.0 / tr_n_def_l[idx]
        for k in tr_def_ns[idx]:
            di = def_idx[k]
            rows_p.append(idx); cols_p.append(di); vals_p.append(inv_def)
            p_ti_l.append(idx); p_di_l.append(di)
        dset = tr_def_set[idx]
        if dset:
            inv_set = 1.0 / max(1, tr_n_set_l[idx])
            for k in dset:
                rows_p.append(idx); cols_p.append(set_idx[k]); vals_p.append(inv_set)
        ok = tr_opp_key[idx]
        if ok is not None:
            rows_p.append(idx); cols_p.append(opp_idx[ok]); vals_p.append(-1.0)

    if n_def_cols and p_ti_l:
        p_ti = np.asarray(p_ti_l, dtype=np.int32)
        p_di = np.asarray(p_di_l, dtype=np.int32)
        is_ns_touch = t_touched & np.fromiter(
            (tk is not None and not ts for tk, ts in zip(tr_toucher, tr_toucher_set)), dtype=bool, count=n_threats
        )
        inv_n_arr = 1.0 / tr_n_def
        share_s = np.where(is_ns_touch, (1.0 - OAA_TOUCH_SHARE) * inv_n_arr, inv_n_arr) * save_arr
        toucher_col = np.fromiter(
            (def_idx[tk] if (tk is not None and not ts and tk in def_idx) else -1 for tk, ts in zip(tr_toucher, tr_toucher_set)),
            dtype=np.int32, count=n_threats,
        )
        is_tp = is_ns_touch[p_ti] & (p_di == toucher_col[p_ti])
        cov_d = share_s[p_ti] + np.where(is_tp, OAA_TOUCH_SHARE * save_arr[p_ti], 0.0)
        qual_d = np.where(is_tp, qual_arr[p_ti], 0.0)
        tot_d = cov_d + qual_d
        pair_bin = (p_di << 1) | (tr_r_idx[p_ti] & 1)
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
        if t14_bins is not None and r_is_r14 is not None:
            t_bin = (p_di << 1) | r_is_r14[tr_r_idx[p_ti]].astype(np.int32)
            t_opp = np.bincount(t_bin, minlength=b_len); t_oaa = np.bincount(t_bin, weights=tot_d, minlength=b_len)
            t_sr_n = np.bincount(t_bin[m_sr], minlength=b_len) if m_sr.any() else np.zeros(b_len, dtype=np.int64)
            t_sr_d = np.bincount(t_bin[m_sr], weights=tot_d[m_sr], minlength=b_len) if m_sr.any() else np.zeros(b_len)
            t_dg_n = np.bincount(t_bin[m_dig], minlength=b_len) if m_dig.any() else np.zeros(b_len, dtype=np.int64)
            t_dg_d = np.bincount(t_bin[m_dig], weights=tot_d[m_dig], minlength=b_len) if m_dig.any() else np.zeros(b_len)
        for di, k in enumerate(def_list):
            e_i, o_i = 2 * di, 2 * di + 1
            if t14_bins is not None:
                for slot_t, ti_b in ((t14_bins[1], e_i), (t14_bins[0], o_i)):
                    if t_opp[ti_b]:
                        st_o = slot_t[k]
                        st_o["opp_n"] += int(t_opp[ti_b]); st_o["h1_sum"] += float(t_oaa[ti_b])
                        st_o["sr_n"] += int(t_sr_n[ti_b]); st_o["sr_oaa"] += float(t_sr_d[ti_b])
                        st_o["dig_n"] += int(t_dg_n[ti_b]); st_o["dig_oaa"] += float(t_dg_d[ti_b])
            for h_slot, hi in ((acc[k], None), (halves[0][k] if b_opp[e_i] else None, e_i), (halves[1][k] if b_opp[o_i] else None, o_i)):
                if h_slot is None:
                    continue
                if hi is None:
                    h_slot["opp_n"] += int(b_opp[e_i] + b_opp[o_i])
                    h_slot["sum_oaa"] += float(b_oaa[e_i] + b_oaa[o_i])
                    h_slot["sum_cov"] += float(b_cov[e_i] + b_cov[o_i])
                    h_slot["sum_qual"] += float(b_qual[e_i] + b_qual[o_i])
                    h_slot["sr_opp_n"] += int(b_sr_n[e_i] + b_sr_n[o_i])
                    h_slot["sr_oaa"] += float(b_sr_oaa[e_i] + b_sr_oaa[o_i])
                    h_slot["dig_opp_n"] += int(b_dig_n[e_i] + b_dig_n[o_i])
                    h_slot["dig_oaa"] += float(b_dig_oaa[e_i] + b_dig_oaa[o_i])
                    h_slot["rec_opp_n"] += int(b_rec_n[e_i] + b_rec_n[o_i])
                    h_slot["rec_h1_sum"] += float(b_rec_h1[e_i] + b_rec_h1[o_i])
                else:
                    h_slot["opp_n"] += int(b_opp[hi]); h_slot["sum_oaa"] += float(b_oaa[hi])
                    h_slot["sum_cov"] += float(b_cov[hi]); h_slot["sum_qual"] += float(b_qual[hi])
                    h_slot["sr_opp_n"] += int(b_sr_n[hi]); h_slot["sr_oaa"] += float(b_sr_oaa[hi])
                    h_slot["dig_opp_n"] += int(b_dig_n[hi]); h_slot["dig_oaa"] += float(b_dig_oaa[hi])
                    h_slot["rec_opp_n"] += int(b_rec_n[hi]); h_slot["rec_h1_sum"] += float(b_rec_h1[hi])
        active_even = b_opp[0::2] > 0
        active_odd = b_opp[1::2] > 0
    else:
        active_even = np.zeros(n_def_cols, dtype=bool)
        active_odd = np.zeros(n_def_cols, dtype=bool)

    for ci, cd in enumerate(cover_digs):
        tk = cd["toucher"]
        if tk is None or cd["toucher_is_setter"]:
            continue
        qc = float(cd_qual_arr[ci])
        for target in (acc, halves[cd["r_idx"] % 2]):
            a = target[tk]
            a["opp_n"] += 1
            a["sum_oaa"] += qc
            a["sum_qual"] += qc
            a["dig_opp_n"] += 1
            a["dig_oaa"] += qc
            if cd["is_rec"]:
                a["rec_h1_sum"] += qc
                a["rec_opp_n"] += 1
        if t14_bins is not None and r_is_r14 is not None:
            st_o = t14_bins[0 if r_is_r14[cd["r_idx"]] else 1][tk]
            st_o["opp_n"] += 1; st_o["h1_sum"] += qc; st_o["dig_n"] += 1; st_o["dig_oaa"] += qc

    for si, se in enumerate(sec_events):
        k = se["key"]
        sd = float(sec_delta_arr[si])
        is_atk = int(se["kind"] in SETTER_OFFENSE_KINDS)
        for target in (acc, halves[se["r_idx"] % 2]):
            a = target[k]
            a["sec_n"] += 1
            a["sec_delta"] += sd
            a["sec_atk"] += is_atk
            if se["is_pure_non_spk"]:
                a["sec_pure_sum"] += sd
                if se["is_rec"]:
                    a["rec_h1_sum"] += sd
        if se["is_pure_non_spk"] and t14_bins is not None and r_is_r14 is not None:
            t14_bins[0 if r_is_r14[se["r_idx"]] else 1][k]["h1_sum"] += sd

    # Compute H1 (individual two-way OAA prior), H2 (Prior-Informed Def-RAPM), and H4 blend
    def _build_h1_map(src: dict[str, dict[str, Any]], shrink: float) -> dict[str, float]:
        out: dict[str, float] = {}
        for k, a in src.items():
            if a["opp_n"] > 0:
                h1_raw = 100.0 * (a["sum_oaa"] + a["sec_pure_sum"]) / (a["opp_n"] + shrink)
                out[k] = OAA_SCALE_DEFAULT * h1_raw
        return out

    h1_scaled = _build_h1_map(acc, OAA_OPP_SHRINK)
    h1_e = _build_h1_map(halves[0], OAA_OPP_SHRINK * 0.5)
    h1_o = _build_h1_map(halves[1], OAA_OPP_SHRINK * 0.5)
    if n_threats and n_def_cols:
        x_prior_all = fast_ml.SparseMat(n_threats, n_cols_prior, rows_p, cols_p, vals_p)
        y_prior_all = 100.0 * res_arr
        even_idx = np.flatnonzero((tr_r_idx & 1) == 0)
        odd_idx = np.flatnonzero((tr_r_idx & 1) == 1)
        with ThreadPoolExecutor(max_workers=3) as ex:
            f_h2 = ex.submit(_solve_prior_rapm_mat, x_prior_all, y_prior_all, def_list, h1_scaled, DEF_RAPM_ALPHA)
            f_h2e = ex.submit(_solve_prior_rapm_mat, x_prior_all.subset_rows(even_idx), y_prior_all[even_idx], def_list, h1_e, DEF_RAPM_ALPHA * 0.5, active_even)
            f_h2o = ex.submit(_solve_prior_rapm_mat, x_prior_all.subset_rows(odd_idx), y_prior_all[odd_idx], def_list, h1_o, DEF_RAPM_ALPHA * 0.5, active_odd)
            h2_rapm = f_h2.result()
            h2_e = f_h2e.result()
            h2_o = f_h2o.result()
    else:
        h2_rapm, h2_e, h2_o = {}, {}, {}

    h4_by_k: dict[str, float] = {}
    for k in set(h1_scaled.keys()) | set(h2_rapm.keys()):
        h1v = h1_scaled.get(k, 0.0)
        h2v = h2_rapm.get(k, h1v)
        h4_by_k[k] = H4_PRIOR_WEIGHT * h1v + (1.0 - H4_PRIOR_WEIGHT) * h2v

    rel_h4 = _sb_from_halves(
        {k: (H4_PRIOR_WEIGHT * h1_e.get(k, 0.0) + (1.0 - H4_PRIOR_WEIGHT) * h2_e.get(k, h1_e.get(k, 0.0)), halves[0][k]["opp_n"]) for k in halves[0]},
        {k: (H4_PRIOR_WEIGHT * h1_o.get(k, 0.0) + (1.0 - H4_PRIOR_WEIGHT) * h2_o.get(k, h1_o.get(k, 0.0)), halves[1][k]["opp_n"]) for k in halves[1]},
        MIN_SPLIT_HALF_OPPS,
    )
    rel_h1 = _sb_from_halves(
        {k: (OAA_SCALE_DEFAULT * 100.0 * (a["sum_oaa"] + a["sec_pure_sum"]) / max(1, a["opp_n"]), a["opp_n"]) for k, a in halves[0].items()},
        {k: (OAA_SCALE_DEFAULT * 100.0 * (a["sum_oaa"] + a["sec_pure_sum"]) / max(1, a["opp_n"]), a["opp_n"]) for k, a in halves[1].items()},
        MIN_SPLIT_HALF_OPPS,
    )
    rel_sr_oaa = _sb_from_halves(
        {k: (OAA_SCALE_DEFAULT * 100.0 * a["sr_oaa"] / max(1, a["sr_opp_n"]), a["sr_opp_n"]) for k, a in halves[0].items()},
        {k: (OAA_SCALE_DEFAULT * 100.0 * a["sr_oaa"] / max(1, a["sr_opp_n"]), a["sr_opp_n"]) for k, a in halves[1].items()},
        MIN_SPLIT_HALF_SUB_OPPS,
    )
    rel_dig_oaa = _sb_from_halves(
        {k: (OAA_SCALE_DEFAULT * 100.0 * a["dig_oaa"] / max(1, a["dig_opp_n"]), a["dig_opp_n"]) for k, a in halves[0].items()},
        {k: (OAA_SCALE_DEFAULT * 100.0 * a["dig_oaa"] / max(1, a["dig_opp_n"]), a["dig_opp_n"]) for k, a in halves[1].items()},
        MIN_SPLIT_HALF_SUB_OPPS,
    )
    rel_cov_oaa = _sb_from_halves(
        {k: (OAA_SCALE_DEFAULT * 100.0 * a["sum_cov"] / max(1, a["opp_n"]), a["opp_n"]) for k, a in halves[0].items()},
        {k: (OAA_SCALE_DEFAULT * 100.0 * a["sum_cov"] / max(1, a["opp_n"]), a["opp_n"]) for k, a in halves[1].items()},
        MIN_SPLIT_HALF_OPPS,
    )
    rel_sec_ns = _sb_from_halves(
        {k: (100.0 * a["sec_delta"] / max(1, a["sec_n"]), a["sec_n"]) for k, a in halves[0].items()},
        {k: (100.0 * a["sec_delta"] / max(1, a["sec_n"]), a["sec_n"]) for k, a in halves[1].items()},
        MIN_SPLIT_HALF_SEC,
    )

    # Per-opportunity sigma for Bayesian error bars on the Libero tab
    opp_sigma = round(float(np.std(res_arr)) * 100.0, 2) if n_threats else 35.0
    sr_res = res_arr[tr_kind_cat == 0]
    dig_res = res_arr[tr_kind_cat == 1]
    sr_opp_sigma = round(float(np.std(sr_res)) * 100.0, 2) if sr_res.size else 30.0
    dig_opp_sigma = round(float(np.std(dig_res)) * 100.0, 2) if dig_res.size else 38.0
    sec_sigma = round(float(np.std(sec_delta_arr)) * 100.0, 2) if len(sec_delta_arr) else 16.0

    # Assemble per-player summary dict
    players: dict[str, dict[str, Any]] = {}
    for k, a in acc.items():
        opp_n = a["opp_n"]
        h1_sum = a["sum_oaa"] + a["sec_pure_sum"]
        h1_sc = h1_scaled.get(k, 0.0)
        h2_v = h2_rapm.get(k, h1_sc)
        h4_v = h4_by_k.get(k, h1_sc)
        sr_oaa = (OAA_SCALE_DEFAULT * 100.0 * a["sr_oaa"] / (a["sr_opp_n"] + OAA_SR_SHRINK)) if a["sr_opp_n"] > 0 else None
        dig_oaa = (OAA_SCALE_DEFAULT * 100.0 * a["dig_oaa"] / (a["dig_opp_n"] + OAA_DIG_SHRINK)) if a["dig_opp_n"] > 0 else None
        cov_oaa = (OAA_SCALE_DEFAULT * 100.0 * a["sum_cov"] / (opp_n + OAA_COV_SHRINK)) if opp_n > 0 else None
        sec_n = a["sec_n"]
        sec_eff = (100.0 * a["sec_delta"] / (sec_n + SEC_SHRINK)) if sec_n >= SEC_MIN_N else None
        rec_eff = (OAA_SCALE_DEFAULT * 100.0 * a["rec_h1_sum"] / (a["rec_opp_n"] + OAA_OPP_SHRINK)) if a["rec_opp_n"] >= RECENT_MIN_OPPS else None
        players[k] = {
            "opp_n": opp_n,
            "sr_opp_n": a["sr_opp_n"],
            "dig_opp_n": a["dig_opp_n"],
            "h1_sum": h1_sum,
            "h1_scaled": h1_sc,
            "rapm_adj": h2_v,
            "l_eff": h4_v,
            "sr_oaa": sr_oaa,
            "dig_oaa": dig_oaa,
            "cov_oaa": cov_oaa,
            "sec_n": sec_n,
            "sec_eff": sec_eff,
            "sec_atk_pct": (100.0 * a["sec_atk"] / sec_n) if sec_n > 0 else None,
            "rec_eff": rec_eff,
            "rec_n": a["rec_opp_n"],
            "pure_lib_rallies": int(p_pure_lib_rallies[k]),
        }

    threat_p_map = {
        (int(tr_r_idx_l[i]), int(tr_tcidx_l[i])): (float(p_reach_arr[i]), float(v_tch_arr[i]))
        for i in np.flatnonzero(has_sp_all).tolist()
        if np.isfinite(p_reach_arr[i]) and np.isfinite(v_tch_arr[i])
    }
    return {
        "players": players,
        "threat_p": threat_p_map,
        "t14": rt.pack_libero_opp_from_bins(list(players.keys()), t14_bins[0], t14_bins[1]) if t14_bins is not None else {},
        "meta": {
            "libero_threats_n": n_threats,
            "libero_oaa_scale": OAA_SCALE_DEFAULT,
            "libero_opp_shrink": int(OAA_OPP_SHRINK),
            "mean_threat_res_100": round(mean_threat_res_100, 3),
            "mean_sec_ns_100": round(mean_sec_ns_100, 3),
            "lib_opp_sigma": opp_sigma,
            "sr_opp_sigma": sr_opp_sigma,
            "dig_opp_sigma": dig_opp_sigma,
            "lib2_sigma": sec_sigma,
            "lib2_events_human": len(sec_events),
        },
        "rel": {
            "h4": rel_h4,
            "h1": rel_h1,
            "sr_oaa": rel_sr_oaa,
            "dig_oaa": rel_dig_oaa,
            "cov_oaa": rel_cov_oaa,
            "sec_ns": rel_sec_ns,
        },
    }
