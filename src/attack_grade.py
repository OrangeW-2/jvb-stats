"""Spiker attack outcome grading, pre-swing baseline, and causal Attack RAPM (C3).

Pure Python + NumPy + ``fast_ml`` only (no scipy/sklearn). Uses strictly
base-game PBP / `.vbr` fields with explicit ``has_coord`` cohort flags and
never fills missing coordinates with 0.0.
"""

from __future__ import annotations

from collections import Counter, defaultdict
import math
from typing import Any, Callable

import numpy as np

import fast_ml
import pbp_arrays as pa

N_FOLDS = 5
FIXED_V_ATT: dict[str, float] = {
    "A_kill_unt": 1.0,
    "A_kill_defl": 1.0,
    "A_blk_tool_win": 1.0,
    "A_err_dir": 0.0,
    "A_stuff_blk": 0.0,
    "A_opp_ovp_loss": 0.0,
    "A_blk_cov_err": 0.0,
}
AG_NEUTRALIZED = frozenset(("A_dug_set_neut", "A_blk_opp_set_neut"))
AG_DUG_BASE = frozenset(("A_dug_g3", "A_dug_g2_tip", "A_dug_g1_oos"))
AG_GRADE_PRIOR_M = 15.0
AG_PHASE_PRIOR_M = 30.0
PRE_SWING_RIDGE_ALPHA = 150.0
C3_ALPHA_SPK = 80.0
C3_ALPHA_OPP = 200.0
OA_ALPHA_SPK = 80.0
OA_ALPHA_SET = 500.0
OA_ALPHA_OPP = 150.0

_PK_LIST = ("set", "bump", "dig", "receive", "shank", "carom", "block", "attack", "tip", "serve")
_PK_MAP = {k: i for i, k in enumerate(_PK_LIST)}
_PH_MAP = {"sr": 0, "t1": 1, "t2": 2, "ext": 3}

_PG_TO_DUG = {
    "G3_insys_att": "A_dug_g3",
    "G2_insys_tip": "A_dug_g2_tip",
    "G1_oos": "A_dug_g1_oos",
    "G1_carom_alive": "A_dug_carom",
    "G_overpass_nt": "A_dug_ovp",
    "G2_set_neutral": "A_dug_set_neut",
    "G2_blk_neutral": "A_dug_blk_neut",
}


def rally_phase(net_cross: int) -> str:
    if net_cross <= 1:
        return "sr"
    if net_cross == 2:
        return "t1"
    if net_cross == 3:
        return "t2"
    return "ext"


def _infer_z_pos_sgn(cs: list[dict[str, Any]]) -> int:
    z_votes = 0
    for c in cs:
        pv = c.get("p")
        if isinstance(pv, (list, tuple)) and len(pv) == 3:
            pz = float(pv[2])
            if math.isfinite(pz) and abs(pz) > 1.0:
                z_votes += int(c["side"]) * (1 if pz >= 0.0 else -1)
    return 1 if z_votes >= 0 else -1


def _pass_grade_from_contacts(
    cs: list[dict[str, Any]],
    i: int,
    winner_side: int,
    z_pos_sgn: int | None = None,
) -> str:
    L = len(cs)
    c = cs[i]
    side = c["side"]
    kind = c["kind"]
    if i == L - 1:
        return "G_overpass_nt" if side == winner_side else "G0_err"
    if kind == "carom":
        return "G1_carom_alive"
    n1 = cs[i + 1]
    if n1["side"] != side:
        if n1["kind"] != "block":
            return "G_overpass_nt"
        pv = n1.get("p")
        if isinstance(pv, (list, tuple)) and len(pv) == 3:
            pz = float(pv[2])
            if math.isfinite(pz):
                zs = _infer_z_pos_sgn(cs) if z_pos_sgn is None else int(z_pos_sgn)
                if pz * int(side) * zs < -0.10:
                    return "G_overpass_nt"
        return "G2_blk_neutral"
    nk = n1["kind"]
    if nk in ("dump", "attack"):
        return "G3_insys_att"
    if nk == "set":
        if i + 2 < L and cs[i + 2]["side"] == side:
            n2k = cs[i + 2]["kind"]
            if n2k in ("attack", "dump"):
                return "G3_insys_att"
            if n2k == "tip":
                return "G2_insys_tip"
            return "G1_oos"
        return "G2_set_neutral"
    if nk == "tip":
        return "G2_insys_tip"
    return "G1_oos"


def classify_attack_grade(
    cs: list[dict[str, Any]],
    i: int,
    winner_side: int,
    pass_grade_fn: Callable[..., str] | None = None,
    z_pos_sgn: int | None = None,
) -> str:
    """Classify a spiker swing into an exact immediate-resolution attack grade."""
    L = len(cs)
    side = cs[i]["side"]
    won = side == winner_side
    if i == L - 1:
        return "A_kill_unt" if won else "A_err_dir"
    n1 = cs[i + 1]
    if n1["side"] == side:
        return "A_same_cont"
    pg_fn = _pass_grade_from_contacts if pass_grade_fn is None else pass_grade_fn
    if n1["kind"] == "block":
        if i + 1 == L - 1:
            return "A_blk_tool_win" if won else "A_stuff_blk"
        n2 = cs[i + 2]
        g2 = pg_fn(cs, i + 2, winner_side) if z_pos_sgn is None else _pass_grade_from_contacts(cs, i + 2, winner_side, z_pos_sgn)
        if n2["side"] == side:
            if g2 == "G0_err":
                return "A_blk_cov_err"
            return "A_blk_cov_g3" if g2 == "G3_insys_att" else "A_blk_cov_oos"
        if g2 == "G0_err":
            return "A_blk_opp_err"
        if g2 == "G3_insys_att":
            return "A_blk_opp_g3"
        return "A_blk_opp_set_neut" if g2 == "G2_set_neutral" else "A_blk_opp_oos"
    if i + 1 == L - 1:
        return "A_kill_defl" if won else "A_opp_ovp_loss"
    g1 = pg_fn(cs, i + 1, winner_side) if z_pos_sgn is None else _pass_grade_from_contacts(cs, i + 1, winner_side, z_pos_sgn)
    return _PG_TO_DUG.get(g1, "A_dug_g1_oos")


def classify_attack_grades_packed(p, idx_k: np.ndarray) -> list[str]:
    """Classify spiker swings in a PackedRallies table using guarded ``p.c_pg``."""
    idx_k = np.asarray(idx_k, dtype=np.int64)
    if idx_k.size == 0:
        return []
    block_id = p.kind_to_id.get("block", -1)
    pg_names = pa.PG_NAMES
    c_is_last = p.c_is_last
    c_is_penult = p.c_is_penult
    c_side = p.c_side
    c_won = p.c_won
    c_next_side = p.c_next_side
    c_next_kind = p.c_next_kind
    c_next2_side = p.c_next2_side
    c_pg = p.c_pg
    out: list[str] = []
    for ci in idx_k.tolist():
        side = int(c_side[ci])
        won = c_won[ci] == 1.0
        if c_is_last[ci]:
            out.append("A_kill_unt" if won else "A_err_dir")
            continue
        if int(c_next_side[ci]) == side:
            out.append("A_same_cont")
            continue
        if int(c_next_kind[ci]) == block_id:
            if c_is_penult[ci]:
                out.append("A_blk_tool_win" if won else "A_stuff_blk")
                continue
            g2 = pg_names[int(c_pg[ci + 2])]
            if int(c_next2_side[ci]) == side:
                if g2 == "G0_err":
                    out.append("A_blk_cov_err")
                elif g2 == "G3_insys_att":
                    out.append("A_blk_cov_g3")
                else:
                    out.append("A_blk_cov_oos")
            else:
                if g2 == "G0_err":
                    out.append("A_blk_opp_err")
                elif g2 == "G3_insys_att":
                    out.append("A_blk_opp_g3")
                elif g2 == "G2_set_neutral":
                    out.append("A_blk_opp_set_neut")
                else:
                    out.append("A_blk_opp_oos")
            continue
        if c_is_penult[ci]:
            out.append("A_kill_defl" if won else "A_opp_ovp_loss")
            continue
        g1 = pg_names[int(c_pg[ci + 1])]
        out.append(_PG_TO_DUG.get(g1, "A_dug_g1_oos"))
    return out


def _sh_from_maps(
    re: dict[str, float],
    ne: Counter[str],
    ro: dict[str, float],
    no: Counter[str],
    min_each: int = 15,
) -> tuple[float, float, int] | None:
    ks = sorted(k for k in ne if ne[k] >= min_each and no.get(k, 0) >= min_each and k in re and k in ro)
    if len(ks) < 3:
        return None
    a = np.array([re[k] for k in ks], dtype=np.float64)
    b = np.array([ro[k] for k in ks], dtype=np.float64)
    if a.std() < 1e-12 or b.std() < 1e-12:
        return None
    r = float(np.corrcoef(a, b)[0, 1])
    sb = 2.0 * r / (1.0 + r) if r > -1.0 else 0.0
    return round(r, 3), round(sb, 3), len(ks)


def _solve_weighted_rapm(
    y_vec: np.ndarray,
    mask: np.ndarray,
    spk_idx_arr: np.ndarray,
    set_idx_arr: np.ndarray,
    opp_rows: list[list[int]],
    n_spk: int,
    n_set: int,
    n_opp: int,
    spk_list: list[str],
    set_list: list[str],
    opp_list: list[str],
    a_spk: float = C3_ALPHA_SPK,
    a_set: float = OA_ALPHA_SET,
    a_opp: float = C3_ALPHA_OPP,
    use_set: bool = False,
    use_opp: bool = True,
    fit_intercept: bool = True,
) -> tuple[dict[str, float], dict[str, float], dict[str, float], float]:
    idx_m = np.flatnonzero(mask)
    n_m = idx_m.size
    if n_m == 0:
        return {}, {}, {}, 0.0
    s_set = math.sqrt(a_spk / a_set) if (use_set and n_set > 0) else 0.0
    s_opp = math.sqrt(a_spk / a_opp) if (use_opp and n_opp > 0) else 0.0
    off_set = n_spk
    off_opp = n_spk + (n_set if use_set else 0)
    n_cols = off_opp + (n_opp if use_opp else 0)
    rows_l: list[int] = []
    cols_l: list[int] = []
    vals_l: list[float] = []
    for r_pos, idx in enumerate(idx_m.tolist()):
        rows_l.append(r_pos)
        cols_l.append(int(spk_idx_arr[idx]))
        vals_l.append(1.0)
        if use_set and set_idx_arr[idx] >= 0:
            rows_l.append(r_pos)
            cols_l.append(off_set + int(set_idx_arr[idx]))
            vals_l.append(s_set)
        if use_opp:
            opps = opp_rows[idx]
            if opps:
                wo = -s_opp / len(opps)
                for oi in opps:
                    rows_l.append(r_pos)
                    cols_l.append(off_opp + oi)
                    vals_l.append(wo)
    x_mat = fast_ml.SparseMat(
        n_m,
        n_cols,
        np.asarray(rows_l, dtype=np.int32),
        np.asarray(cols_l, dtype=np.int32),
        np.asarray(vals_l, dtype=np.float64),
    )
    coef, inter = fast_ml.ridge_solve_sparse(
        x_mat, y_vec[idx_m], alpha=a_spk, fit_intercept=fit_intercept, tol=1e-7
    )
    spk_map = {k: float(coef[i]) for i, k in enumerate(spk_list)}
    set_map = {k: float(coef[off_set + i] * s_set) for i, k in enumerate(set_list)} if use_set else {}
    opp_map = {k: float(coef[off_opp + i] * s_opp) for i, k in enumerate(opp_list)} if use_opp else {}
    return spk_map, set_map, opp_map, float(inter)


def _cohort_means(arr: np.ndarray, has_coord: np.ndarray) -> dict[str, float]:
    out = {"all": float(np.mean(arr) * 100.0) if arr.size else 0.0, "coord": 0.0, "no_coord": 0.0}
    if has_coord.any():
        out["coord"] = float(np.mean(arr[has_coord]) * 100.0)
    if (~has_coord).any():
        out["no_coord"] = float(np.mean(arr[~has_coord]) * 100.0)
    return out


def compute_spiker_upgrade(
    rallies: list[dict[str, Any]],
    sess_fold: dict[str, int],
    desig_setters: set[tuple[str, str]],
    desig_spikers: set[tuple[str, str]],
    packed=None,
    idx_k: np.ndarray | None = None,
    check_invariants: bool = False,
) -> dict[str, Any]:
    """Compute V_att_neut, cohort-aware pre-swing residuals, C3 Attack RAPM, and 3rd-touch free-ball%."""
    desig_spk_by_s: dict[str, set[str]] = defaultdict(set)
    for s, k in desig_spikers:
        desig_spk_by_s[s].add(k)
    desig_set_by_s: dict[str, set[str]] = defaultdict(set)
    for s, k in desig_setters:
        desig_set_by_s[s].add(k)
    empty_s: set[str] = set()
    sess_to_id = {s: i for i, s in enumerate(sorted({r["session"] for r in rallies}))}

    ev_keys: list[str] = []
    ev_ri: list[int] = []
    ev_ci_rel: list[int] = []
    ev_si: list[int] = []
    ev_fold: list[int] = []
    ev_has_coord: list[bool] = []
    ev_won: list[float] = []
    ev_phase: list[str] = []
    ev_grade: list[str] = []
    ev_setter: list[str | None] = []
    ev_opps: list[list[str]] = []
    ev_pre: list[list[float]] = []

    fb3_free: Counter[str] = Counter()
    fb3_tot: Counter[str] = Counter()
    fb3_ev: list[tuple[int, str, float]] = []

    use_packed = packed is not None
    packed_grades_map: dict[tuple[int, int], str] = {}
    if use_packed and idx_k is not None and idx_k.size:
        p_grades = classify_attack_grades_packed(packed, idx_k)
        for ci, g_s in zip(idx_k.tolist(), p_grades):
            ri_c = int(packed.c_rally[ci])
            pos_c = int(packed.c_pos[ci])
            packed_grades_map[(ri_c, pos_c)] = g_s

    for ri, r in enumerate(rallies):
        sess = r["session"]
        si = sess_to_id[sess]
        fold = int(sess_fold.get(sess, 0))
        s_spk = desig_spk_by_s.get(sess, empty_s)
        s_set = desig_set_by_s.get(sess, empty_s)
        cs = r["contacts"]
        w = r["winner_side"]
        is_5v5 = 1.0 if r.get("mode") == "5v5" else 0.0
        is_vbr = 1.0 if r.get("src", "archive") == "vbr" else 0.0
        z_sgn = r.get("_z_pos_sgn")
        tp_h = [k for k in r["team_pos"] if k and not k.startswith("CPU::")]
        tn_h = [k for k in r["team_neg"] if k and not k.startswith("CPU::")]
        base = int(packed.r_starts[ri]) if use_packed else -1

        nc = 0
        prev_s = None
        prior_t: Counter[str] = Counter()
        for i, c in enumerate(cs):
            s = c["side"]
            if prev_s is not None and s != prev_s:
                nc += 1
            prev_s = s
            k = c.get("key")
            ck = c["kind"]
            if k in s_spk and c["touch_no"] == 3:
                is_fb = 0.0 if ck in pa.SPIKER_KINDS else 1.0
                fb3_tot[k] += 1
                if is_fb:
                    fb3_free[k] += 1
                fb3_ev.append((ri, k, is_fb))

            if ck in pa.SPIKER_KINDS and k in s_spk:
                ph = rally_phase(nc)
                gr = packed_grades_map.get((ri, i)) if use_packed else None
                if gr is None:
                    gr = classify_attack_grade(cs, i, w, z_pos_sgn=z_sgn)
                won = 1.0 if s == w else 0.0
                setter_k: str | None = None
                p1_same = p1_is_desig_set = p1_pow = p2_same = self_dig = 0.0
                p1_oh = [0.0] * len(_PK_LIST)
                p2_oh = [0.0] * len(_PK_LIST)
                if i > 0:
                    p1 = cs[i - 1]
                    p1_same = 1.0 if p1["side"] == s else 0.0
                    pk1 = _PK_MAP.get(p1["kind"])
                    if pk1 is not None:
                        p1_oh[pk1] = 1.0
                    p1_pow = float(p1.get("power") or 0.0)
                    if p1_same:
                        p1k = p1.get("key")
                        if p1k and not p1k.startswith("CPU::"):
                            setter_k = p1k
                            if p1k in s_set:
                                p1_is_desig_set = 1.0
                    if i > 1:
                        p2 = cs[i - 2]
                        p2_same = 1.0 if p2["side"] == s else 0.0
                        pk2 = _PK_MAP.get(p2["kind"])
                        if pk2 is not None:
                            p2_oh[pk2] = 1.0
                        if p2_same and p2.get("key") == k:
                            self_dig = 1.0

                if use_packed:
                    has_c = bool(packed.c_has_coord[base + i])
                else:
                    pv = c.get("p")
                    dv = c.get("d")
                    has_c = (
                        isinstance(pv, (list, tuple)) and len(pv) == 3
                        and isinstance(dv, (list, tuple)) and len(dv) == 3
                        and all(math.isfinite(float(x)) for x in pv)
                        and all(math.isfinite(float(x)) for x in dv)
                    )
                tn = min(max(int(c["touch_no"]), 1), 3)
                ph_i = _PH_MAP[ph]
                ph_oh = [1.0 if ph_i == j else 0.0 for j in range(4)]
                pre_f = [
                    1.0 if tn == 1 else 0.0, 1.0 if tn == 2 else 0.0, 1.0 if tn == 3 else 0.0,
                    p1_same, p1_is_desig_set, p1_pow, p1_pow * p1_pow,
                    1.0 if (0.30 <= p1_pow < 0.70) else 0.0, 1.0 if p1_pow >= 0.70 else 0.0,
                    p1_pow * is_vbr, p2_same, self_dig, is_5v5, is_vbr,
                    1.0 if has_c else 0.0,
                    math.log1p(min(nc, 15)), min(prior_t[k], 6) / 6.0,
                    *ph_oh, *p1_oh, *p2_oh,
                ]
                ev_keys.append(k)
                ev_ri.append(ri)
                ev_ci_rel.append(i)
                ev_si.append(si)
                ev_fold.append(fold)
                ev_has_coord.append(has_c)
                ev_won.append(won)
                ev_phase.append(ph)
                ev_grade.append(gr)
                ev_setter.append(setter_k)
                ev_opps.append(tn_h if s == 1 else tp_h)
                ev_pre.append(pre_f)
            if k and not k.startswith("CPU::"):
                prior_t[k] += 1

    n_ev = len(ev_keys)
    fb3_by_key = {k: (fb3_free[k], fb3_tot[k], 100.0 * fb3_free[k] / fb3_tot[k]) for k in fb3_tot if fb3_tot[k] > 0}
    fb3_es, fb3_en, fb3_os, fb3_on = defaultdict(float), Counter(), defaultdict(float), Counter()
    for ri_f, kf, vf in fb3_ev:
        if (ri_f & 1) == 0:
            fb3_es[kf] += vf; fb3_en[kf] += 1
        else:
            fb3_os[kf] += vf; fb3_on[kf] += 1
    fb3_sh = _sh_from_maps(
        {k: fb3_es[k] / fb3_en[k] for k in fb3_en}, fb3_en,
        {k: fb3_os[k] / fb3_on[k] for k in fb3_on}, fb3_on, 15,
    )

    if n_ev == 0:
        return {
            "ev_keys": [], "ev_ri": np.empty(0, dtype=np.int32), "ev_ci_rel": np.empty(0, dtype=np.int32),
            "v_att": np.empty(0), "e_pre_coh": np.empty(0), "r_vatt_coh": np.empty(0),
            "r_vatt_coh_oa": np.empty(0), "has_coord": np.empty(0, dtype=bool),
            "delta_by_rc": {}, "grades": [], "c3_ratings": {}, "c3_se": {}, "c3_lam": {},
            "c3_sh_ev": None, "c3_sh_ses": None, "vatt_sh_ev": None,
            "fb3_by_key": fb3_by_key, "fb3_sh": fb3_sh,
            "centering": {"coh": {"all": 0.0, "coord": 0.0, "no_coord": 0.0}, "coh_oa": {"all": 0.0, "coord": 0.0, "no_coord": 0.0}},
        }

    folds = np.asarray(ev_fold, dtype=np.int32)
    r_idxs = np.asarray(ev_ri, dtype=np.int32)
    ci_rels = np.asarray(ev_ci_rel, dtype=np.int32)
    sess_ids = np.asarray(ev_si, dtype=np.int32)
    has_coord = np.asarray(ev_has_coord, dtype=bool)
    y_win = np.asarray(ev_won, dtype=np.float64)
    x_pre = np.asarray(ev_pre, dtype=np.float64)

    # 1. Phase-stratified setter-neutralized V_att_neut (5-fold session OOF)
    v_att = np.zeros(n_ev, dtype=np.float64)
    for f in range(N_FOLDS):
        va = folds == f
        if not va.any():
            continue
        tr = ~va
        if not tr.any():
            tr = np.ones(n_ev, dtype=bool)
        gw: dict[str, float] = defaultdict(float)
        gn: Counter[str] = Counter()
        gpw: dict[tuple[str, str], float] = defaultdict(float)
        gpn: Counter[tuple[str, str]] = Counter()
        dw = 0.0
        dn = 0
        for idx in np.flatnonzero(tr).tolist():
            g, ph, yw = ev_grade[idx], ev_phase[idx], float(y_win[idx])
            gw[g] += yw; gn[g] += 1
            gpw[(g, ph)] += yw; gpn[(g, ph)] += 1
            if g in AG_DUG_BASE:
                dw += yw; dn += 1
        vsneut = (dw / dn) if dn else 0.5
        vg = {g: FIXED_V_ATT[g] if g in FIXED_V_ATT else (gw[g] + AG_GRADE_PRIOR_M * 0.5) / (gn[g] + AG_GRADE_PRIOR_M) for g in gn}
        vgp = {
            (g, ph): FIXED_V_ATT[g] if g in FIXED_V_ATT else (gpw[(g, ph)] + AG_PHASE_PRIOR_M * vg[g]) / (nn + AG_PHASE_PRIOR_M)
            for (g, ph), nn in gpn.items()
        }
        for idx in np.flatnonzero(va).tolist():
            g, ph = ev_grade[idx], ev_phase[idx]
            v_att[idx] = vsneut if g in AG_NEUTRALIZED else vgp.get((g, ph), vg.get(g, 0.5))

    # 2. Cohort-aware pre-swing expectation E_pre(X_pre) via 5-fold session-OOF Ridge
    e_pre = np.zeros(n_ev, dtype=np.float64)
    for f in range(N_FOLDS):
        va = folds == f
        if not va.any():
            continue
        tr = ~va
        if not tr.any():
            tr = np.ones(n_ev, dtype=bool)
        mu = x_pre[tr].mean(axis=0)
        sd = np.maximum(x_pre[tr].std(axis=0), 1e-4)
        x_tr = (x_pre[tr] - mu) / sd
        x_va = (x_pre[va] - mu) / sd
        w_r, b_r = fast_ml.ridge_solve_dense(x_tr, v_att[tr], PRE_SWING_RIDGE_ALPHA, fit_intercept=True)
        e_pre[va] = x_va @ w_r + b_r
    r_vatt_coh = v_att - e_pre

    # 3. Index players for sparse multi-penalty Attack RAPM
    spk_list = sorted(set(ev_keys))
    set_list = sorted({x for x in ev_setter if x is not None})
    opp_list = sorted({o for lst in ev_opps for o in lst})
    spk_m = {k: i for i, k in enumerate(spk_list)}
    set_m = {k: i for i, k in enumerate(set_list)}
    opp_m = {k: i for i, k in enumerate(opp_list)}
    spk_idx_arr = np.fromiter((spk_m[k] for k in ev_keys), dtype=np.int32, count=n_ev)
    set_idx_arr = np.fromiter((-1 if s is None else set_m[s] for s in ev_setter), dtype=np.int32, count=n_ev)
    opp_rows = [[opp_m[o] for o in lst] for lst in ev_opps]
    n_spk, n_set, n_opp = len(spk_list), len(set_list), len(opp_list)

    # OOF opponent + setter adjusted cohort-aware residual r_vatt_coh_oa
    r_vatt_coh_oa = np.zeros(n_ev, dtype=np.float64)
    y_coh_100 = r_vatt_coh * 100.0
    for f in range(N_FOLDS):
        va = folds == f
        if not va.any():
            continue
        tr = ~va
        if not tr.any():
            tr = np.ones(n_ev, dtype=bool)
        _, sm, om, _ = _solve_weighted_rapm(
            y_coh_100, tr, spk_idx_arr, set_idx_arr, opp_rows,
            n_spk, n_set, n_opp, spk_list, set_list, opp_list,
            a_spk=OA_ALPHA_SPK, a_set=OA_ALPHA_SET, a_opp=OA_ALPHA_OPP,
            use_set=True, use_opp=True, fit_intercept=True,
        )
        tr_idx = np.flatnonzero(tr)
        adj_tr = np.empty(tr_idx.size, dtype=np.float64)
        for j, idx in enumerate(tr_idx.tolist()):
            sk = ev_setter[idx]
            sa = sm.get(sk, 0.0) if sk is not None else 0.0
            opps = ev_opps[idx]
            oa = float(sum(om.get(ok, 0.0) for ok in opps) / len(opps)) if opps else 0.0
            adj_tr[j] = (sa - oa) / 100.0
        mu_adj = float(adj_tr.mean()) if adj_tr.size else 0.0
        for idx in np.flatnonzero(va).tolist():
            sk = ev_setter[idx]
            sa = sm.get(sk, 0.0) if sk is not None else 0.0
            opps = ev_opps[idx]
            oa = float(sum(om.get(ok, 0.0) for ok in opps) / len(opps)) if opps else 0.0
            r_vatt_coh_oa[idx] = r_vatt_coh[idx] - ((sa - oa) / 100.0 - mu_adj)

    # 4. Global Spiker Core: C3 (Pure Multi-Penalty Causal Attack RAPM, ZERO process features)
    all_mask = np.ones(n_ev, dtype=bool)
    c3_ratings, _, _, _ = _solve_weighted_rapm(
        y_coh_100, all_mask, spk_idx_arr, set_idx_arr, opp_rows,
        n_spk, n_set, n_opp, spk_list, set_list, opp_list,
        a_spk=C3_ALPHA_SPK, a_opp=C3_ALPHA_OPP, use_set=False, use_opp=True, fit_intercept=True,
    )
    att_cnt = Counter(ev_keys)
    res_var_100 = float(np.var(y_coh_100)) if n_ev > 1 else 0.0
    c3_se = {k: math.sqrt(max(0.0, res_var_100 / (att_cnt[k] + C3_ALPHA_SPK))) for k in spk_list}
    c3_lam = {k: float(att_cnt[k]) / (att_cnt[k] + C3_ALPHA_SPK) for k in spk_list}

    # Split-half reliability checks (C3 event + session parity, and r_vatt_coh_oa event parity)
    ev_even = (r_idxs & 1) == 0
    c3_sh_ev = None
    c3_sh_ses = None
    vatt_sh_ev = None
    if n_ev >= 40 and ev_even.any() and (~ev_even).any():
        re_c3, _, _, _ = _solve_weighted_rapm(
            y_coh_100, ev_even, spk_idx_arr, set_idx_arr, opp_rows,
            n_spk, n_set, n_opp, spk_list, set_list, opp_list,
            a_spk=C3_ALPHA_SPK * 0.5, a_opp=C3_ALPHA_OPP * 0.5, use_set=False, use_opp=True, fit_intercept=True,
        )
        ro_c3, _, _, _ = _solve_weighted_rapm(
            y_coh_100, ~ev_even, spk_idx_arr, set_idx_arr, opp_rows,
            n_spk, n_set, n_opp, spk_list, set_list, opp_list,
            a_spk=C3_ALPHA_SPK * 0.5, a_opp=C3_ALPHA_OPP * 0.5, use_set=False, use_opp=True, fit_intercept=True,
        )
        ne_ev = Counter(ev_keys[i] for i in np.flatnonzero(ev_even).tolist())
        no_ev = Counter(ev_keys[i] for i in np.flatnonzero(~ev_even).tolist())
        c3_sh_ev = _sh_from_maps(re_c3, ne_ev, ro_c3, no_ev, 15)

        p_s: dict[str, set[int]] = defaultdict(set)
        for k, si in zip(ev_keys, sess_ids.tolist()):
            p_s[k].add(si)
        p_sp = {k: {si: idx & 1 for idx, si in enumerate(sorted(ss))} for k, ss in p_s.items()}
        ses_even = np.array([p_sp[k][si] == 0 for k, si in zip(ev_keys, sess_ids.tolist())], dtype=bool)
        if ses_even.any() and (~ses_even).any():
            rse, _, _, _ = _solve_weighted_rapm(
                y_coh_100, ses_even, spk_idx_arr, set_idx_arr, opp_rows,
                n_spk, n_set, n_opp, spk_list, set_list, opp_list,
                a_spk=C3_ALPHA_SPK * 0.5, a_opp=C3_ALPHA_OPP * 0.5, use_set=False, use_opp=True, fit_intercept=True,
            )
            rso, _, _, _ = _solve_weighted_rapm(
                y_coh_100, ~ses_even, spk_idx_arr, set_idx_arr, opp_rows,
                n_spk, n_set, n_opp, spk_list, set_list, opp_list,
                a_spk=C3_ALPHA_SPK * 0.5, a_opp=C3_ALPHA_OPP * 0.5, use_set=False, use_opp=True, fit_intercept=True,
            )
            nse = Counter(ev_keys[i] for i in np.flatnonzero(ses_even).tolist())
            nso = Counter(ev_keys[i] for i in np.flatnonzero(~ses_even).tolist())
            c3_sh_ses = _sh_from_maps(rse, nse, rso, nso, 15)

        se_d: dict[str, float] = defaultdict(float)
        so_d: dict[str, float] = defaultdict(float)
        for i in range(n_ev):
            if ev_even[i]:
                se_d[ev_keys[i]] += float(r_vatt_coh_oa[i])
            else:
                so_d[ev_keys[i]] += float(r_vatt_coh_oa[i])
        vatt_sh_ev = _sh_from_maps(
            {k: se_d[k] / ne_ev[k] for k in ne_ev}, ne_ev,
            {k: so_d[k] / no_ev[k] for k in no_ev}, no_ev, 15,
        )

    coh_means = _cohort_means(r_vatt_coh, has_coord)
    coh_oa_means = _cohort_means(r_vatt_coh_oa, has_coord)
    if check_invariants:
        if not np.all(np.isfinite(r_vatt_coh_oa)):
            raise ValueError("Non-finite values in spiker r_vatt_coh_oa")
        assert abs(coh_oa_means["all"]) < 0.35, f"Spiker OOF drift too high: {coh_oa_means}"
        if has_coord.any():
            assert abs(coh_oa_means["coord"]) < 0.50, f"Spiker coord OOF drift too high: {coh_oa_means}"
        if (~has_coord).any():
            assert abs(coh_oa_means["no_coord"]) < 0.35, f"Spiker no-coord OOF drift too high: {coh_oa_means}"

    delta_by_rc = {(int(r_idxs[i]), int(ci_rels[i])): float(r_vatt_coh_oa[i]) for i in range(n_ev)}
    return {
        "ev_keys": ev_keys,
        "ev_ri": r_idxs,
        "ev_ci_rel": ci_rels,
        "v_att": v_att,
        "e_pre_coh": e_pre,
        "r_vatt_coh": r_vatt_coh,
        "r_vatt_coh_oa": r_vatt_coh_oa,
        "has_coord": has_coord,
        "delta_by_rc": delta_by_rc,
        "grades": ev_grade,
        "c3_ratings": c3_ratings,
        "c3_se": c3_se,
        "c3_lam": c3_lam,
        "c3_sh_ev": c3_sh_ev,
        "c3_sh_ses": c3_sh_ses,
        "vatt_sh_ev": vatt_sh_ev,
        "fb3_by_key": fb3_by_key,
        "fb3_sh": fb3_sh,
        "centering": {"coh": coh_means, "coh_oa": coh_oa_means},
    }


def apply_spiker_upgrade(
    spk_up: dict[str, Any],
    rallies: list[dict[str, Any]],
    spk_acc: dict[str, dict[str, Any]],
    rally_role_deltas: dict[tuple[int, int], tuple[str, float]],
    rec_cutoff: float,
    packed=None,
    idx_k_packed: np.ndarray | None = None,
    role_delta: np.ndarray | None = None,
) -> tuple[dict[str, list[Any]], float, float, int]:
    """Overwrite spiker accumulators, split-half buffers, and match deltas with V_att_neut residuals."""
    spk_delta_map = spk_up["delta_by_rc"]
    for ska in spk_acc.values():
        ska["sum_epa"] = 0.0
        ska["rec_d"] = 0.0
    spk_sh: dict[str, list[Any]] = {}
    spk_sum_d = spk_sum_d2 = 0.0
    ev_keys = spk_up["ev_keys"]
    ev_ri = spk_up["ev_ri"].tolist()
    ev_ci_rel = spk_up["ev_ci_rel"].tolist()
    r_oa = spk_up["r_vatt_coh_oa"]
    spk_n_d = len(ev_keys)
    for j in range(spk_n_d):
        k = ev_keys[j]
        ri_j = int(ev_ri[j])
        ci_rel = int(ev_ci_rel[j])
        d_j = float(r_oa[j])
        ska = spk_acc[k]
        ska["sum_epa"] += d_j
        if rallies[ri_j]["ts"] >= rec_cutoff:
            ska["rec_d"] += d_j
        spk_sum_d += d_j
        spk_sum_d2 += d_j * d_j
        sph = spk_sh.get(k)
        if sph is None:
            sph = [0, 0.0, 0.0, 0, 0.0, 0.0]
            spk_sh[k] = sph
        b3 = 3 if (ri_j & 1) else 0
        sph[b3] += 1
        sph[b3 + 1] += d_j
        cs_j = rallies[ri_j]["contacts"]
        sd_j = cs_j[ci_rel]["side"]
        w_j = rallies[ri_j]["winner_side"]
        rem_j = len(cs_j) - ci_rel - 1
        opp_j = sum(1 for x in cs_j[ci_rel + 1:] if x["side"] != sd_j)
        tk_j = int(rem_j - opp_j == 0 and opp_j <= 1 and sd_j == w_j)
        ae_j = int(
            (rem_j == 0 and sd_j != w_j)
            or (rem_j == 1 and cs_j[ci_rel + 1]["side"] != sd_j and cs_j[ci_rel + 1]["kind"] == "block" and sd_j != w_j)
        )
        sph[b3 + 2] += float(tk_j - ae_j)
        if packed is None:
            rally_role_deltas[(ri_j, ci_rel)] = ("spk", d_j)
    if packed is not None and role_delta is not None and idx_k_packed is not None and idx_k_packed.size:
        c_ra, c_po = packed.c_rally, packed.c_pos
        role_delta[idx_k_packed] = np.array(
            [spk_delta_map[(int(c_ra[ci]), int(c_po[ci]))] for ci in idx_k_packed.tolist()],
            dtype=np.float64,
        )
    return spk_sh, spk_sum_d, spk_sum_d2, spk_n_d

