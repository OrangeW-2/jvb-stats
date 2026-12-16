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

import math
from collections import Counter, defaultdict
from typing import Any, Callable

import numpy as np
from scipy.sparse import csr_matrix
from sklearn.linear_model import LogisticRegression, Ridge

THREAT_KINDS = frozenset({"serve", "attack", "tip", "dump"})
DIG_THREAT_KINDS = frozenset({"attack", "tip", "dump"})
SETTER_OFFENSE_KINDS = frozenset({"dump", "attack", "tip"})
PHASES = ("sr", "t1", "t2", "ext")

PHASE_PRIOR_M = 30.0
GRADE_PRIOR_M = 15.0
REACH_LR_C = 1.0
VTCH_RIDGE_ALPHA = 50.0
OAA_TOUCH_SHARE = 0.20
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

LIB_QUAL_MIN_RALLIES = 300
LIB_QUAL_MIN_FC = 75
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


def _threat_features(
    kind: str,
    is_float: bool,
    power: float | None,
    setup_kind: str,
    setup_pow: float | None,
    net_cross: int,
    is_5v5: bool,
    prior_touches: int = 0,
    include_fatigue: bool = False,
) -> list[float]:
    has_p = 1.0 if (power is not None and math.isfinite(float(power))) else 0.0
    p = float(power) if has_p > 0.0 else 0.0
    p2 = p * p
    sp1 = max(0.0, p - 1.0)
    sp2 = max(0.0, p - 1.2)

    is_srv = 1.0 if kind == "serve" else 0.0
    is_att = 1.0 if kind == "attack" else 0.0
    is_tip = 1.0 if kind == "tip" else 0.0
    is_dmp = 1.0 if kind == "dump" else 0.0
    flt = 1.0 if is_float else 0.0

    is_set_su = 1.0 if setup_kind == "set" else 0.0
    is_bmp_su = 1.0 if setup_kind == "bump" else 0.0
    is_non_su = 1.0 if setup_kind == "none" else 0.0
    has_sp = 1.0 if (is_set_su > 0.0 and setup_pow is not None and math.isfinite(float(setup_pow))) else 0.0
    sp = float(setup_pow) if has_sp > 0.0 else 0.0
    quick_mid = 1.0 if (has_sp > 0.0 and sp >= 0.50) else 0.0
    quick_hi = 1.0 if (has_sp > 0.0 and sp >= 0.95) else 0.0

    ph = _rally_phase(net_cross)
    feats = [
        is_srv, is_att, is_tip, is_dmp, flt,
        has_p, p, p2, sp1, sp2,
        is_srv * p, is_srv * p2, is_srv * sp1, is_srv * sp2,
        is_att * p, is_att * p2, is_att * sp1, is_att * sp2,
        is_set_su, is_bmp_su, is_non_su, has_sp, sp, quick_mid, quick_hi,
        1.0 if ph == "sr" else 0.0,
        1.0 if ph == "t1" else 0.0,
        1.0 if ph == "t2" else 0.0,
        1.0 if ph == "ext" else 0.0,
        math.log1p(min(net_cross, 15)),
        1.0 if is_5v5 else 0.0,
    ]
    if include_fatigue:
        feats.extend([
            min(prior_touches, 8) / 4.0,
            1.0 if prior_touches >= 4 else 0.0,
            1.0 if kind == "block" else 0.0,
        ])
    return feats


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


def _solve_prior_rapm(
    threats: list[dict[str, Any]],
    res_arr: np.ndarray,
    h1_scaled_by_k: dict[str, float],
    alpha: float,
    row_mask: np.ndarray | None = None,
) -> dict[str, float]:
    """Solve threat-level Defensive RAPM centered on H1 prior, controlling for opp + setter."""
    def_keys_set: set[str] = set()
    set_keys_set: set[str] = set()
    opp_keys_set: set[str] = set()
    for idx, t in enumerate(threats):
        if row_mask is not None and not row_mask[idx]:
            continue
        def_keys_set.update(t["def_ns"])
        set_keys_set.update(t["def_set"])
        if t["opp_key"] is not None:
            opp_keys_set.add(t["opp_key"])

    def_list = sorted(def_keys_set)
    set_list = sorted(set_keys_set)
    opp_list = sorted(opp_keys_set)
    n_def_cols = len(def_list)
    n_set_cols = len(set_list)
    n_cols = n_def_cols + n_set_cols + len(opp_list)
    if n_def_cols == 0:
        return {}

    def_idx = {k: i for i, k in enumerate(def_list)}
    set_idx = {k: n_def_cols + i for i, k in enumerate(set_list)}
    opp_idx = {k: n_def_cols + n_set_cols + i for i, k in enumerate(opp_list)}

    rows_i: list[int] = []
    cols_i: list[int] = []
    vals: list[float] = []
    y_vals: list[float] = []
    r_out = 0
    for idx, t in enumerate(threats):
        if row_mask is not None and not row_mask[idx]:
            continue
        inv_def = 1.0 / t["n_def_slots"]
        for k in t["def_ns"]:
            rows_i.append(r_out)
            cols_i.append(def_idx[k])
            vals.append(inv_def)
        if t["def_set"]:
            inv_set = 1.0 / max(1, t["n_set_slots"])
            for k in t["def_set"]:
                rows_i.append(r_out)
                cols_i.append(set_idx[k])
                vals.append(inv_set)
        ok = t["opp_key"]
        if ok is not None:
            rows_i.append(r_out)
            cols_i.append(opp_idx[ok])
            vals.append(-1.0)
        y_vals.append(100.0 * float(res_arr[idx]))
        r_out += 1

    if r_out == 0:
        return {}

    X = csr_matrix((vals, (rows_i, cols_i)), shape=(r_out, n_cols), dtype=np.float64)
    y = np.asarray(y_vals, dtype=np.float64)
    mu = np.zeros(n_cols, dtype=np.float64)
    for k, ci in def_idx.items():
        mu[ci] = h1_scaled_by_k.get(k, 0.0)

    y_adj = y - X.dot(mu)
    reg = Ridge(alpha=alpha, fit_intercept=False, solver="lsqr")
    reg.fit(X, y_adj)
    coef = reg.coef_
    return {k: float(mu[ci] + coef[ci]) for k, ci in def_idx.items()}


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
    setter_grade: Callable[[list[dict[str, Any]], int, int], str],
    rally_role_deltas: dict[tuple[int, int], tuple[str, float]],
) -> dict[str, Any]:
    """Run full 5-fold OOF OAA + Two-Way + Prior-Informed Def-RAPM Libero engine."""
    threats: list[dict[str, Any]] = []
    cover_digs: list[dict[str, Any]] = []
    sec_events: list[dict[str, Any]] = []
    p_pure_lib_rallies: Counter[str] = Counter()

    pg_cnt_f: list[dict[str, list[int]]] = [defaultdict(lambda: [0, 0]) for _ in range(5)]
    pg_ph_f: list[dict[tuple[str, str], list[int]]] = [defaultdict(lambda: [0, 0]) for _ in range(5)]
    set_nt_f = [[0, 0] for _ in range(5)]
    set_nt_ph_f: list[dict[str, list[int]]] = [defaultdict(lambda: [0, 0]) for _ in range(5)]

    for r_idx, r in enumerate(rallies):
        sess = r["session"]
        fold = sess_fold[sess]
        is_rec = int(r.get("ts") or 0) >= recent_cutoff
        is_5v5 = r.get("mode") == "5v5"
        mode_size = 5 if is_5v5 else 4
        cs = r["contacts"]
        w = r["winner_side"]
        L = len(cs)
        team_pos = r.get("team_pos") or []
        team_neg = r.get("team_neg") or []

        for pk in set(team_pos) | set(team_neg):
            if _is_human(pk) and (sess, pk) not in desig_setters and (sess, pk) not in desig_spikers:
                p_pure_lib_rallies[pk] += 1

        net_cross = 0
        prev_side = None
        prior_touches: Counter[str] = Counter()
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
                _is_human(ck)
                and (sess, ck) not in desig_setters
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
                    "is_pure_non_spk": (sess, ck) not in desig_spikers,
                    "kind": kind,
                    "prev_kind": cs[j - 1]["kind"],
                    "phase": _rally_phase(net_cross),
                    "sg": setter_grade(cs, j, w),
                })

            # Incoming defensive threats generated by contact j (side +1 = team_pos, -1 = team_neg)
            def_team = team_neg if s == 1 else team_pos
            def_ns = [pk for pk in def_team if _is_human(pk) and (sess, pk) not in desig_setters]
            def_set = [pk for pk in def_team if _is_human(pk) and (sess, pk) in desig_setters]
            n_set_slots = len(def_set)
            n_def_slots = max(1, mode_size - n_set_slots)

            if kind in THREAT_KINDS:
                if j > 0 and cs[j - 1]["side"] == s:
                    su_kind = cs[j - 1]["kind"]
                    su_pow = cs[j - 1].get("power")
                else:
                    su_kind, su_pow = "none", None

                if j == L - 1:
                    if s != w:
                        if _is_human(ck):
                            prior_touches[ck] += 1
                        continue
                    # Untouched ace / kill on the floor
                    nc_threat = net_cross + 1
                    threats.append({
                        "r_idx": r_idx,
                        "fold": fold,
                        "sess": sess,
                        "is_rec": is_rec,
                        "kind": kind,
                        "phase": _rally_phase(nc_threat),
                        "is_touched": 0,
                        "toucher": None,
                        "toucher_is_setter": False,
                        "contact_idx": -1,
                        "pass_grade": None,
                        "def_ns": def_ns,
                        "def_set": def_set,
                        "n_def_slots": n_def_slots,
                        "n_set_slots": n_set_slots,
                        "opp_key": ck if _is_human(ck) else None,
                        "x_reach": _threat_features(kind, bool(c.get("is_float")), c.get("power"), su_kind, su_pow, nc_threat, is_5v5),
                        "t_prior": 0,
                    })
                else:
                    nc = cs[j + 1]
                    if nc["side"] != s and nc["kind"] != "block":
                        nc_threat = net_cross + 1
                        tk = nc.get("key")
                        t_prior = prior_touches[tk] if _is_human(tk) else 0
                        threats.append({
                            "r_idx": r_idx,
                            "fold": fold,
                            "sess": sess,
                            "is_rec": is_rec,
                            "kind": kind,
                            "phase": _rally_phase(nc_threat),
                            "is_touched": 1,
                            "toucher": tk if _is_human(tk) else None,
                            "toucher_is_setter": bool(_is_human(tk) and (sess, tk) in desig_setters),
                            "contact_idx": j + 1,
                            "pass_grade": pass_grade_dv(cs, j + 1, w),
                            "def_ns": def_ns,
                            "def_set": def_set,
                            "n_def_slots": n_def_slots,
                            "n_set_slots": n_set_slots,
                            "opp_key": ck if _is_human(ck) else None,
                            "x_reach": _threat_features(kind, bool(c.get("is_float")), c.get("power"), su_kind, su_pow, nc_threat, is_5v5),
                            "t_prior": t_prior,
                        })
            elif kind == "block" and j + 1 < L:
                nc = cs[j + 1]
                if nc["side"] != s and nc["kind"] != "block":
                    nc_threat = net_cross + 1
                    tk = nc.get("key")
                    t_prior = prior_touches[tk] if _is_human(tk) else 0
                    cover_digs.append({
                        "r_idx": r_idx,
                        "fold": fold,
                        "sess": sess,
                        "is_rec": is_rec,
                        "phase": _rally_phase(nc_threat),
                        "toucher": tk if _is_human(tk) else None,
                        "toucher_is_setter": bool(_is_human(tk) and (sess, tk) in desig_setters),
                        "contact_idx": j + 1,
                        "pass_grade": pass_grade_dv(cs, j + 1, w),
                        "x_vtch": _threat_features("block", False, c.get("power"), "none", None, nc_threat, is_5v5, t_prior, True),
                    })

            if _is_human(ck):
                prior_touches[ck] += 1

    # 5-fold session-grouped OOF fitting
    n_threats = len(threats)
    res_arr = np.zeros(n_threats, dtype=np.float64)
    save_arr = np.zeros(n_threats, dtype=np.float64)
    qual_arr = np.zeros(n_threats, dtype=np.float64)
    cd_qual_arr = np.zeros(len(cover_digs), dtype=np.float64)
    sec_delta_arr = np.zeros(len(sec_events), dtype=np.float64)

    X_reach_all = np.asarray([t["x_reach"] for t in threats], dtype=np.float64) if n_threats else np.zeros((0, 31))
    y_reach_all = np.asarray([t["is_touched"] for t in threats], dtype=np.int32) if n_threats else np.zeros(0, dtype=np.int32)
    t_folds = np.asarray([t["fold"] for t in threats], dtype=np.int32) if n_threats else np.zeros(0, dtype=np.int32)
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
        t_priors = np.asarray([threats[i]["t_prior"] for i in touched_idx], dtype=np.float64)
        X_vtch_all[:n_touched, 31] = np.minimum(t_priors, 8.0) / 4.0
        X_vtch_all[:n_touched, 32] = (t_priors >= 4.0).astype(np.float64)
        vt_folds[:n_touched] = t_folds[touched_idx]
        vt_gp_idx[:n_touched] = [gp_idx_map[(threats[i]["pass_grade"], threats[i]["phase"])] for i in touched_idx]
    if n_cd:
        X_vtch_all[n_touched:] = np.asarray([cd["x_vtch"] for cd in cover_digs], dtype=np.float64)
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

    for fold in range(5):
        fold_pg = {g: [tot_pg_cnt[g][0] - pg_cnt_f[fold].get(g, (0, 0))[0], tot_pg_cnt[g][1] - pg_cnt_f[fold].get(g, (0, 0))[1]] for g in tot_pg_cnt}
        fold_pg_ph = {gp: [tot_pg_ph[gp][0] - pg_ph_f[fold].get(gp, (0, 0))[0], tot_pg_ph[gp][1] - pg_ph_f[fold].get(gp, (0, 0))[1]] for gp in tot_pg_ph}
        fold_snt_ph = {ph: [tot_snt_ph[ph][0] - set_nt_ph_f[fold].get(ph, (0, 0))[0], tot_snt_ph[ph][1] - set_nt_ph_f[fold].get(ph, (0, 0))[1]] for ph in tot_snt_ph}
        _, v_pg_phase = _compute_phase_pass_values_from_counts(
            fold_pg, fold_pg_ph, tot_snt_w - set_nt_f[fold][0], tot_snt_n - set_nt_f[fold][1], fold_snt_ph
        )
        v_sg_map = v_sg_by_fold[fold]

        # 1. Reach probability model
        tr_m = t_folds != fold
        va_m = t_folds == fold
        if int(tr_m.sum()) > 20 and int(va_m.sum()) > 0 and len(set(y_reach_all[tr_m])) >= 2:
            lr = LogisticRegression(C=REACH_LR_C, max_iter=500)
            lr.fit(X_reach_all[tr_m], y_reach_all[tr_m])
            p_va = np.clip(lr.predict_proba(X_reach_all[va_m])[:, 1], 0.02, 0.98)
        else:
            base_p = float(y_reach_all[tr_m].mean()) if int(tr_m.sum()) else 0.8
            p_va = np.full(int(va_m.sum()), base_p, dtype=np.float64)

        # 2. Conditional touch value model V_tch(T)
        v_pg_vec = np.array([v_pg_phase[gp] for gp in gp_keys], dtype=np.float64)
        yv_all = v_pg_vec[vt_gp_idx]
        vt_tr_m = vt_folds != fold
        if int(vt_tr_m.sum()) > 20:
            vt_reg = Ridge(alpha=VTCH_RIDGE_ALPHA)
            vt_reg.fit(X_vtch_all[vt_tr_m], yv_all[vt_tr_m])
            g_vt = float(np.mean(yv_all[vt_tr_m]))
        else:
            vt_reg = None
            g_vt = float(np.mean(yv_all[vt_tr_m])) if vt_tr_m.any() else 0.5

        if va_m.any():
            # Evaluate threat-only V_tch(T) without toucher-conditional prior_touches
            # so reach credit (is_touched - p_reach) * V_tch(T) stays zero-centered.
            vt_th_arr = np.clip(vt_reg.predict(X_vtch_th[va_m]), 0.0, 1.0) if vt_reg is not None else np.full(int(va_m.sum()), g_vt)
            va_touched = t_touched[va_m]
            sc_va = np.where(va_touched, (1.0 - p_va) * vt_th_arr, -p_va * vt_th_arr)
            qc_va = np.zeros(len(p_va), dtype=np.float64)
            tch_va_m = vt_folds[:n_touched] == fold
            if tch_va_m.any():
                vt_tch_arr = np.clip(vt_reg.predict(X_vtch_all[:n_touched][tch_va_m]), 0.0, 1.0) if vt_reg is not None else np.full(int(tch_va_m.sum()), g_vt)
                qc_va[va_touched] = yv_all[:n_touched][tch_va_m] - vt_tch_arr
            save_arr[va_m] = sc_va
            qual_arr[va_m] = qc_va
            res_arr[va_m] = sc_va + qc_va

        cd_va_m = vt_folds[n_touched:] == fold
        if cd_va_m.any():
            vcd_va = np.clip(vt_reg.predict(X_vtch_all[n_touched:][cd_va_m]), 0.0, 1.0) if vt_reg is not None else np.full(int(cd_va_m.sum()), g_vt)
            cd_qual_arr[cd_va_m] = yv_all[n_touched:][cd_va_m] - vcd_va

        # 3. Non-setter 2nd-touch baseline e_sec_ns(prev_kind, phase)
        sec_all = [0.0, 0]
        sec_pk: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0])
        sec_pkp: dict[tuple[str, str], list[float]] = defaultdict(lambda: [0.0, 0.0])
        for se in sec_events:
            if se["fold"] != fold:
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
        for si, se in enumerate(sec_events):
            if se["fold"] == fold:
                e_ns = pkp_map.get((se["prev_kind"], se["phase"]), pk_map.get(se["prev_kind"], g_sec))
                sec_delta_arr[si] = v_sg_map[se["sg"]] - e_ns

    for idx in touched_idx:
        t = threats[idx]
        if t["toucher"] is not None and not t["toucher_is_setter"]:
            rally_role_deltas[(t["r_idx"], t["contact_idx"])] = ("lib", float(qual_arr[idx] + OAA_TOUCH_SHARE * save_arr[idx]))
    for ci, cd in enumerate(cover_digs):
        if cd["toucher"] is not None and not cd["toucher_is_setter"]:
            rally_role_deltas[(cd["r_idx"], cd["contact_idx"])] = ("lib", float(cd_qual_arr[ci]))

    mean_threat_res_100 = float(np.mean(res_arr)) * 100.0 if n_threats else 0.0
    touched_q = [qual_arr[i] for i, t in enumerate(threats) if t["is_touched"] == 1]
    mean_qual_100 = float(np.mean(touched_q)) * 100.0 if touched_q else 0.0
    mean_sec_ns_100 = float(np.mean(sec_delta_arr)) * 100.0 if len(sec_events) else 0.0
    if check_invariants:
        assert abs(mean_threat_res_100) < 0.35, f"OOF Libero threat residual drift too high: {mean_threat_res_100:.3f}"
        assert abs(mean_qual_100) < 0.35, f"OOF Libero touch quality drift too high: {mean_qual_100:.3f}"
        assert abs(mean_sec_ns_100) < 0.35, f"OOF non-setter 2nd-touch drift too high: {mean_sec_ns_100:.3f}"

    # Accumulate individual OAA, sub-skills, and even/odd split halves
    def _new_acc() -> dict[str, Any]:
        return {
            "opp_n": 0, "sum_oaa": 0.0, "sum_cov": 0.0, "sum_qual": 0.0,
            "sr_opp_n": 0, "sr_oaa": 0.0, "dig_opp_n": 0, "dig_oaa": 0.0,
            "sec_pure_sum": 0.0, "sec_n": 0, "sec_delta": 0.0, "sec_atk": 0,
            "rec_h1_sum": 0.0, "rec_opp_n": 0,
        }

    acc: dict[str, dict[str, Any]] = defaultdict(_new_acc)
    halves = [defaultdict(_new_acc), defaultdict(_new_acc)]

    def _add_threat(target: dict[str, dict[str, Any]], t: dict[str, Any], sc: float, qc: float) -> None:
        is_sr = t["kind"] == "serve"
        is_dig = t["kind"] in DIG_THREAT_KINDS
        inv_n = 1.0 / t["n_def_slots"]
        tk = t["toucher"]
        if t["is_touched"] == 1 and tk is not None and not t["toucher_is_setter"]:
            share_s = (1.0 - OAA_TOUCH_SHARE) * inv_n * sc
        else:
            share_s = inv_n * sc

        for pk in t["def_ns"]:
            a = target[pk]
            cov_d = share_s
            qual_d = 0.0
            if t["is_touched"] == 1 and pk == tk and not t["toucher_is_setter"]:
                cov_d += OAA_TOUCH_SHARE * sc
                qual_d = qc
            tot_d = cov_d + qual_d
            a["opp_n"] += 1
            a["sum_oaa"] += tot_d
            a["sum_cov"] += cov_d
            a["sum_qual"] += qual_d
            if is_sr:
                a["sr_opp_n"] += 1
                a["sr_oaa"] += tot_d
            elif is_dig:
                a["dig_opp_n"] += 1
                a["dig_oaa"] += tot_d
            if t["is_rec"]:
                a["rec_h1_sum"] += tot_d
                a["rec_opp_n"] += 1

    for idx, t in enumerate(threats):
        sc = float(save_arr[idx])
        qc = float(qual_arr[idx])
        _add_threat(acc, t, sc, qc)
        _add_threat(halves[t["r_idx"] % 2], t, sc, qc)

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

    # Compute H1 (individual two-way OAA prior), H2 (Prior-Informed Def-RAPM), and H4 blend
    def _build_h1_map(src: dict[str, dict[str, Any]], shrink: float) -> dict[str, float]:
        out: dict[str, float] = {}
        for k, a in src.items():
            if a["opp_n"] > 0:
                h1_raw = 100.0 * (a["sum_oaa"] + a["sec_pure_sum"]) / (a["opp_n"] + shrink)
                out[k] = OAA_SCALE_DEFAULT * h1_raw
        return out

    h1_scaled = _build_h1_map(acc, OAA_OPP_SHRINK)
    h2_rapm = _solve_prior_rapm(threats, res_arr, h1_scaled, DEF_RAPM_ALPHA)

    h4_by_k: dict[str, float] = {}
    for k in set(h1_scaled.keys()) | set(h2_rapm.keys()):
        h1v = h1_scaled.get(k, 0.0)
        h2v = h2_rapm.get(k, h1v)
        h4_by_k[k] = H4_PRIOR_WEIGHT * h1v + (1.0 - H4_PRIOR_WEIGHT) * h2v

    # Even/odd rally split-half reliability for new OAA + RAPM metrics
    even_mask = np.asarray([(t["r_idx"] % 2) == 0 for t in threats], dtype=bool)
    odd_mask = ~even_mask
    h1_e = _build_h1_map(halves[0], OAA_OPP_SHRINK * 0.5)
    h1_o = _build_h1_map(halves[1], OAA_OPP_SHRINK * 0.5)
    h2_e = _solve_prior_rapm(threats, res_arr, h1_e, DEF_RAPM_ALPHA * 0.5, row_mask=even_mask)
    h2_o = _solve_prior_rapm(threats, res_arr, h1_o, DEF_RAPM_ALPHA * 0.5, row_mask=odd_mask)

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
    sr_res = [res_arr[i] for i, t in enumerate(threats) if t["kind"] == "serve"]
    dig_res = [res_arr[i] for i, t in enumerate(threats) if t["kind"] in DIG_THREAT_KINDS]
    sr_opp_sigma = round(float(np.std(sr_res)) * 100.0, 2) if sr_res else 30.0
    dig_opp_sigma = round(float(np.std(dig_res)) * 100.0, 2) if dig_res else 38.0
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

    return {
        "players": players,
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
