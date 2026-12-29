"""Spiker attack outcome grading, pre-swing baseline, and causal Attack RAPM (C3).

Pure Python + NumPy + ``fast_ml`` only (no scipy/sklearn). Uses strictly
base-game PBP / `.vbr` fields with explicit ``has_coord`` cohort flags and
never fills missing coordinates with 0.0.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import math
import os
from typing import Any, Callable

import numpy as np

import fast_ml
import pbp_arrays as pa
import role_fast as rf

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


_AG_NAMES = (
    "A_kill_unt", "A_err_dir", "A_same_cont", "A_blk_tool_win", "A_stuff_blk",
    "A_blk_cov_err", "A_blk_cov_g3", "A_blk_cov_oos",
    "A_blk_opp_err", "A_blk_opp_g3", "A_blk_opp_set_neut", "A_blk_opp_oos",
    "A_kill_defl", "A_opp_ovp_loss",
    "A_dug_g3", "A_dug_g2_tip", "A_dug_g1_oos", "A_dug_carom", "A_dug_ovp", "A_dug_set_neut", "A_dug_blk_neut",
)
_AG_ID = {g: i for i, g in enumerate(_AG_NAMES)}
_AG_FIXED_MASK = np.array([g in FIXED_V_ATT for g in _AG_NAMES], dtype=bool)
_AG_FIXED_VALS = np.array([FIXED_V_ATT.get(g, 0.5) for g in _AG_NAMES], dtype=np.float64)
_AG_NEUT_MASK = np.array([g in AG_NEUTRALIZED for g in _AG_NAMES], dtype=bool)
_AG_DUG_BASE_MASK = np.array([g in AG_DUG_BASE for g in _AG_NAMES], dtype=bool)
_PG_TO_DUG_ID = np.array([_AG_ID[_PG_TO_DUG.get(g, "A_dug_g1_oos")] for g in pa.PG_NAMES], dtype=np.int32)


def classify_attack_grades_packed_ids(p, idx_k: np.ndarray) -> np.ndarray:
    """Vectorized integer attack-grade classification over PackedRallies matching `_AG_NAMES`."""
    idx_k = np.asarray(idx_k, dtype=np.int64)
    n = int(idx_k.size)
    if n == 0:
        return np.empty(0, dtype=np.int32)
    block_id = p.kind_to_id.get("block", -1)
    n_c = p.n_c
    side = p.c_side[idx_k]; won = p.c_won[idx_k] == 1.0
    is_last = p.c_is_last[idx_k]; is_pen = p.c_is_penult[idx_k]
    ns = p.c_next_side[idx_k]; nk = p.c_next_kind[idx_k]; n2s = p.c_next2_side[idx_k]
    g1_pg = p.c_pg[np.minimum(idx_k + 1, n_c - 1)]
    g2_pg = p.c_pg[np.minimum(idx_k + 2, n_c - 1)]
    g0_id = pa.PG_ID["G0_err"]; g3_id = pa.PG_ID["G3_insys_att"]; g2sn_id = pa.PG_ID["G2_set_neutral"]

    out = _PG_TO_DUG_ID[g1_pg].copy()
    opp_nonblk = (~is_last) & (ns != side) & (nk != block_id)
    out[opp_nonblk & is_pen] = np.where(won[opp_nonblk & is_pen], _AG_ID["A_kill_defl"], _AG_ID["A_opp_ovp_loss"])

    opp_blk = (~is_last) & (ns != side) & (nk == block_id)
    m_b2 = opp_blk & (~is_pen)
    m_bcov = m_b2 & (n2s == side)
    out[m_bcov] = np.where(g2_pg[m_bcov] == g0_id, _AG_ID["A_blk_cov_err"], np.where(g2_pg[m_bcov] == g3_id, _AG_ID["A_blk_cov_g3"], _AG_ID["A_blk_cov_oos"]))
    m_bopp = m_b2 & (n2s != side)
    out[m_bopp] = np.where(
        g2_pg[m_bopp] == g0_id, _AG_ID["A_blk_opp_err"],
        np.where(g2_pg[m_bopp] == g3_id, _AG_ID["A_blk_opp_g3"], np.where(g2_pg[m_bopp] == g2sn_id, _AG_ID["A_blk_opp_set_neut"], _AG_ID["A_blk_opp_oos"])),
    )
    out[opp_blk & is_pen] = np.where(won[opp_blk & is_pen], _AG_ID["A_blk_tool_win"], _AG_ID["A_stuff_blk"])
    out[(~is_last) & (ns == side)] = _AG_ID["A_same_cont"]
    out[is_last] = np.where(won[is_last], _AG_ID["A_kill_unt"], _AG_ID["A_err_dir"])
    return out


def classify_attack_grades_packed(p, idx_k: np.ndarray) -> list[str]:
    """Classify spiker swings in a PackedRallies table using guarded ``p.c_pg``."""
    ids = classify_attack_grades_packed_ids(p, idx_k)
    return [_AG_NAMES[int(g)] for g in ids.tolist()]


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


def _sh_vec_ids(pid_arr: np.ndarray, even_m: np.ndarray, vals: np.ndarray, n_p: int, min_each: int = 15) -> tuple[float, float, int] | None:
    ce = np.bincount(pid_arr[even_m], minlength=n_p)
    co = np.bincount(pid_arr[~even_m], minlength=n_p)
    ks = np.flatnonzero((ce >= min_each) & (co >= min_each))
    if ks.size < 3:
        return None
    se = np.bincount(pid_arr[even_m], weights=vals[even_m], minlength=n_p)
    so = np.bincount(pid_arr[~even_m], weights=vals[~even_m], minlength=n_p)
    a = se[ks] / ce[ks]; b = so[ks] / co[ks]
    if a.std() < 1e-12 or b.std() < 1e-12:
        return None
    r = float(np.corrcoef(a, b)[0, 1])
    sb = 2.0 * r / (1.0 + r) if r > -1.0 else 0.0
    return round(r, 3), round(sb, 3), int(ks.size)


def _sh_coef_vec(wa: np.ndarray, wb: np.ndarray, pid_arr: np.ndarray, even_m: np.ndarray, n_p: int, min_each: int = 15) -> tuple[float, float, int] | None:
    ce = np.bincount(pid_arr[even_m], minlength=n_p)
    co = np.bincount(pid_arr[~even_m], minlength=n_p)
    ks = np.flatnonzero((ce >= min_each) & (co >= min_each))
    if ks.size < 3:
        return None
    a = wa[ks]; b = wb[ks]
    if a.std() < 1e-12 or b.std() < 1e-12:
        return None
    r = float(np.corrcoef(a, b)[0, 1])
    sb = 2.0 * r / (1.0 + r) if r > -1.0 else 0.0
    return round(r, 3), round(sb, 3), int(ks.size)


def _build_rapm_mat_vec(
    spk_idx: np.ndarray, set_idx: np.ndarray, opp_pad: np.ndarray, opp_valid: np.ndarray,
    n_spk: int, n_set: int, n_opp: int, a_spk: float, a_set: float, a_opp: float, use_set: bool,
) -> tuple[fast_ml.SparseMat, float, float, int, int]:
    n_ev = int(spk_idx.size)
    s_set = math.sqrt(a_spk / a_set) if (use_set and n_set > 0) else 0.0
    s_opp = math.sqrt(a_spk / a_opp) if n_opp > 0 else 0.0
    off_set = n_spk
    off_opp = n_spk + (n_set if use_set else 0)
    n_cols = off_opp + n_opp
    max_o = opp_pad.shape[1]
    width = 1 + (1 if use_set else 0) + max_o
    cols_m = np.full((n_ev, width), -1, dtype=np.int32)
    vals_m = np.zeros((n_ev, width), dtype=np.float64)
    cols_m[:, 0] = spk_idx; vals_m[:, 0] = 1.0
    col_o0 = 1
    if use_set:
        has_s = set_idx >= 0
        cols_m[has_s, 1] = off_set + set_idx[has_s]
        vals_m[has_s, 1] = s_set
        col_o0 = 2
    if n_opp > 0 and opp_valid.any():
        opp_cnt = np.maximum(1, opp_valid.sum(axis=1))
        wo = -s_opp / opp_cnt
        oc = cols_m[:, col_o0:col_o0 + max_o]; ov = vals_m[:, col_o0:col_o0 + max_o]
        oc[opp_valid] = off_opp + opp_pad[opp_valid]
        ov[opp_valid] = np.broadcast_to(wo[:, None], opp_valid.shape)[opp_valid]
    vm = cols_m >= 0
    rows_a = np.repeat(np.arange(n_ev, dtype=np.int32), vm.sum(axis=1))
    return fast_ml.SparseMat(n_ev, n_cols, rows_a, cols_m[vm], vals_m[vm]), s_set, s_opp, off_set, off_opp


def _derive_c3_gram_from_oa(
    oa_g: fast_ml.SparseGram,
    oa_xty: np.ndarray,
    n_spk: int,
    n_set: int,
    n_opp: int,
    s_opp_oa: float,
    s_opp_c3: float,
) -> tuple[fast_ml.SparseGram, np.ndarray]:
    """Derive exact C3 SparseGram + xty from OA SparseGram by dropping setter block & rescaling opp."""
    off_set = n_spk
    off_opp = n_spk + n_set
    keep = np.concatenate([np.arange(n_spk, dtype=np.int32), np.arange(off_opp, off_opp + n_opp, dtype=np.int32)])
    ratio = (s_opp_c3 / s_opp_oa) if s_opp_oa > 0.0 else 0.0
    sc = np.ones(n_spk + n_opp, dtype=np.float64)
    if n_opp:
        sc[n_spk:] = ratio
    diag = oa_g.diag[keep] * (sc * sc)
    x_sum = oa_g.x_sum[keep] * sc
    xty = oa_xty[keep] * sc
    gr, gc, gv = oa_g.gr, oa_g.gc, oa_g.gv
    if gr.size:
        m = ~(((gr >= off_set) & (gr < off_opp)) | ((gc >= off_set) & (gc < off_opp)))
        gr2 = np.where(gr[m] >= off_opp, gr[m] - n_set, gr[m]).astype(np.int32)
        gc2 = np.where(gc[m] >= off_opp, gc[m] - n_set, gc[m]).astype(np.int32)
        gv2 = gv[m] * sc[gr2] * sc[gc2]
    else:
        gr2 = np.empty(0, dtype=np.int32); gc2 = np.empty(0, dtype=np.int32); gv2 = np.empty(0, dtype=np.float64)
    return fast_ml.SparseGram(n_spk + n_opp, gr2, gc2, gv2, diag, x_sum, oa_g.n_obs), xty


def _load_spk_warm(wm: dict[str, Any] | None, blocks: list[tuple[str, list[str], int]], n_cols: int) -> np.ndarray | None:
    if not isinstance(wm, dict):
        return None
    w = np.zeros(n_cols, dtype=np.float64)
    hit = False
    for name, keys, off in blocks:
        d = wm.get(name)
        if isinstance(d, dict):
            for i, k in enumerate(keys):
                v = d.get(k)
                if v is not None:
                    w[off + i] = float(v)
                    hit = True
    return w if hit else None


def _compute_spiker_upgrade_packed(
    p, sess_fold: dict[str, int], desig_setters: set[tuple[str, str]], desig_spikers: set[tuple[str, str]],
    check_invariants: bool, build_delta_map: bool = False,
    diagnostics: bool = True, warm_weights: dict[str, Any] | None = None, weights_out: dict[str, Any] | None = None,
) -> dict[str, Any]:
    pid_hum = rf.human_pid_mask(p)
    n_pid = p.n_pid; n_c = p.n_c; n_r = p.n_r
    set_mat, spk_mat = rf._designation_matrices(p, desig_setters, desig_spikers)
    c_hum = (p.c_pid >= 0) & pid_hum[np.clip(p.c_pid, 0, max(n_pid - 1, 0))] if n_c else np.zeros(0, dtype=bool)
    c_sess = p.r_sess[p.c_rally] if n_c else np.empty(0, dtype=np.int32)
    c_is_spk = np.zeros(n_c, dtype=bool)
    if c_hum.any():
        c_is_spk[c_hum] = spk_mat[c_sess[c_hum], p.c_pid[c_hum]]
    k2i = p.kind_to_id
    spk_kind_mask = np.zeros(len(p.kinds), dtype=bool)
    for kn in pa.SPIKER_KINDS:
        if kn in k2i:
            spk_kind_mask[k2i[kn]] = True

    # 3rd-touch free-ball%
    fb3_ci = np.flatnonzero(c_is_spk & (p.c_touch == 3))
    if fb3_ci.size:
        fb_pid = p.c_pid[fb3_ci]; fb_ri = p.c_rally[fb3_ci]
        fb_val = (~spk_kind_mask[p.c_kind[fb3_ci]]).astype(np.float64)
        fb_tot_a = np.bincount(fb_pid, minlength=n_pid)
        fb_free_a = np.bincount(fb_pid, weights=fb_val, minlength=n_pid)
        fb3_by_key = {
            p.pid_keys[int(pid)]: (int(fb_free_a[pid]), int(fb_tot_a[pid]), 100.0 * float(fb_free_a[pid]) / int(fb_tot_a[pid]))
            for pid in np.flatnonzero(fb_tot_a > 0).tolist()
        }
        fb3_sh = _sh_vec_ids(fb_pid, (fb_ri & 1) == 0, fb_val, n_pid, 15)
    else:
        fb3_by_key, fb3_sh = {}, None

    ev_ci = np.flatnonzero(c_is_spk & spk_kind_mask[p.c_kind])
    n_ev = int(ev_ci.size)
    if n_ev == 0:
        return {
            "ev_keys": [], "ev_ri": np.empty(0, dtype=np.int32), "ev_ci_rel": np.empty(0, dtype=np.int32),
            "ev_ci": np.empty(0, dtype=np.int64), "ev_pid": np.empty(0, dtype=np.int32),
            "v_att": np.empty(0), "e_pre_coh": np.empty(0), "r_vatt_coh": np.empty(0),
            "r_vatt_coh_oa": np.empty(0), "has_coord": np.empty(0, dtype=bool),
            "delta_by_rc": {}, "grades": [], "c3_ratings": {}, "c3_se": {}, "c3_lam": {},
            "c3_sh_ev": None, "c3_sh_ses": None, "vatt_sh_ev": None,
            "fb3_by_key": fb3_by_key, "fb3_sh": fb3_sh,
            "centering": {"coh": {"all": 0.0, "coord": 0.0, "no_coord": 0.0}, "coh_oa": {"all": 0.0, "coord": 0.0, "no_coord": 0.0}},
        }

    # Prior touches of same player in same rally before contact ci
    prior_t_all = np.zeros(n_c, dtype=np.int32)
    h_idx = np.flatnonzero(c_hum)
    if h_idx.size:
        order = np.lexsort((p.c_pos[h_idx], p.c_pid[h_idx], p.c_rally[h_idx]))
        key_h = p.c_rally[h_idx[order]].astype(np.int64) * n_pid + p.c_pid[h_idx[order]]
        bounds = np.flatnonzero(np.diff(key_h)) + 1
        starts = np.concatenate(([0], bounds))
        ends = np.concatenate((bounds, [key_h.size]))
        rank = np.empty(h_idx.size, dtype=np.int32)
        rank[order] = (np.arange(h_idx.size) - np.repeat(starts, ends - starts)).astype(np.int32)
        prior_t_all[h_idx] = rank

    r_idxs = p.c_rally[ev_ci].astype(np.int32)
    ci_rels = p.c_pos[ev_ci].astype(np.int32)
    sess_ids = p.r_sess[r_idxs].astype(np.int32)
    fold_of_sess = np.array([int(sess_fold.get(s, 0)) for s in p.sess_names], dtype=np.int32)
    folds = fold_of_sess[sess_ids]
    ev_pid = p.c_pid[ev_ci].astype(np.int32)
    has_coord = p.c_has_coord[ev_ci]
    y_win = p.c_won[ev_ci].astype(np.float64)
    side = p.c_side[ev_ci]
    nc = p.c_net_cross[ev_ci]
    ph_ids = np.where(nc <= 1, 0, np.where(nc == 2, 1, np.where(nc == 3, 2, 3))).astype(np.int32)
    gr_ids = classify_attack_grades_packed_ids(p, ev_ci)

    # Pre-swing dense feature matrix x_pre (n_ev x 41)
    tn = np.clip(p.c_touch[ev_ci], 1, 3)
    has_p1 = ci_rels > 0
    ci1 = np.maximum(ev_ci - 1, 0)
    p1_same = has_p1 & (p.c_prev_side[ev_ci] == side)
    p1_k = np.where(has_p1, p.c_prev_kind[ev_ci], -1)
    p1_pow = np.where(has_p1, p.c_prev_pow[ev_ci], 0.0)
    p1_pow = np.where(np.isfinite(p1_pow), p1_pow, 0.0)
    p1_pid_raw = np.where(p1_same, p.c_pid[ci1], -1)
    p1_hum = p1_same & (p1_pid_raw >= 0) & pid_hum[np.clip(p1_pid_raw, 0, max(n_pid - 1, 0))]
    setter_pid = np.where(p1_hum, p1_pid_raw, -1).astype(np.int32)
    p1_is_desig_set = p1_hum & set_mat[sess_ids, np.clip(p1_pid_raw, 0, max(n_pid - 1, 0))]

    has_p2 = ci_rels > 1
    ci2 = np.maximum(ev_ci - 2, 0)
    p2_same = has_p2 & (p.c_side[ci2] == side)
    p2_k = np.where(has_p2, p.c_kind[ci2], -1)
    self_dig = p2_same & (p.c_pid[ci2] == ev_pid)

    is_5v5 = p.r_is_5v5[r_idxs].astype(np.float64)
    is_vbr = p.r_is_vbr[r_idxs].astype(np.float64)
    pk_lut = np.full(len(p.kinds), -1, dtype=np.int32)
    for ki, kn in enumerate(p.kinds):
        if kn in _PK_MAP:
            pk_lut[ki] = _PK_MAP[kn]
    p1_oh_i = np.where(p1_k >= 0, pk_lut[np.maximum(p1_k, 0)], -1)
    p2_oh_i = np.where(p2_k >= 0, pk_lut[np.maximum(p2_k, 0)], -1)

    n_pk = len(_PK_LIST)
    x_pre = np.zeros((n_ev, 17 + 4 + 2 * n_pk), dtype=np.float64)
    rows_e = np.arange(n_ev, dtype=np.int32)
    x_pre[rows_e, tn - 1] = 1.0
    x_pre[:, 3] = p1_same; x_pre[:, 4] = p1_is_desig_set; x_pre[:, 5] = p1_pow; x_pre[:, 6] = p1_pow * p1_pow
    x_pre[:, 7] = (p1_pow >= 0.30) & (p1_pow < 0.70); x_pre[:, 8] = p1_pow >= 0.70
    x_pre[:, 9] = p1_pow * is_vbr; x_pre[:, 10] = p2_same; x_pre[:, 11] = self_dig
    x_pre[:, 12] = is_5v5; x_pre[:, 13] = is_vbr; x_pre[:, 14] = has_coord
    x_pre[:, 15] = np.log1p(np.minimum(nc, 15)); x_pre[:, 16] = np.minimum(prior_t_all[ev_ci], 6) * (1.0 / 6.0)
    x_pre[rows_e, 17 + ph_ids] = 1.0
    m_p1 = p1_oh_i >= 0
    if m_p1.any():
        x_pre[rows_e[m_p1], 21 + p1_oh_i[m_p1]] = 1.0
    m_p2 = p2_oh_i >= 0
    if m_p2.any():
        x_pre[rows_e[m_p2], 21 + n_pk + p2_oh_i[m_p2]] = 1.0

    # 1. Phase-stratified setter-neutralized V_att_neut (5-fold session OOF via fold-subtracted bincount)
    n_ag = len(_AG_NAMES)
    gp_code = gr_ids * 4 + ph_ids
    g_n_f = np.bincount(folds * n_ag + gr_ids, minlength=N_FOLDS * n_ag).reshape(N_FOLDS, n_ag).astype(np.float64)
    g_w_f = np.bincount(folds * n_ag + gr_ids, weights=y_win, minlength=N_FOLDS * n_ag).reshape(N_FOLDS, n_ag)
    gp_n_f = np.bincount(folds * (n_ag * 4) + gp_code, minlength=N_FOLDS * n_ag * 4).reshape(N_FOLDS, n_ag, 4).astype(np.float64)
    gp_w_f = np.bincount(folds * (n_ag * 4) + gp_code, weights=y_win, minlength=N_FOLDS * n_ag * 4).reshape(N_FOLDS, n_ag, 4)
    dug_m = _AG_DUG_BASE_MASK[gr_ids]
    dn_f = np.bincount(folds[dug_m], minlength=N_FOLDS).astype(np.float64)
    dw_f = np.bincount(folds[dug_m], weights=y_win[dug_m], minlength=N_FOLDS)
    tot_gn, tot_gw = g_n_f.sum(axis=0), g_w_f.sum(axis=0)
    tot_gpn, tot_gpw = gp_n_f.sum(axis=0), gp_w_f.sum(axis=0)
    tot_dn, tot_dw = float(dn_f.sum()), float(dw_f.sum())
    fold_n = np.bincount(folds, minlength=N_FOLDS)

    v_att = np.zeros(n_ev, dtype=np.float64)
    for f in range(N_FOLDS):
        if fold_n[f] == 0:
            continue
        va = folds == f; has_tr = int(fold_n[f]) < n_ev
        gn = (tot_gn - g_n_f[f]) if has_tr else tot_gn; gw = (tot_gw - g_w_f[f]) if has_tr else tot_gw
        gpn = (tot_gpn - gp_n_f[f]) if has_tr else tot_gpn; gpw = (tot_gpw - gp_w_f[f]) if has_tr else tot_gpw
        dn = (tot_dn - dn_f[f]) if has_tr else tot_dn; dw = (tot_dw - dw_f[f]) if has_tr else tot_dw
        vsneut = (dw / dn) if dn > 0.0 else 0.5
        vg = np.where(_AG_FIXED_MASK, _AG_FIXED_VALS, (gw + AG_GRADE_PRIOR_M * 0.5) / (gn + AG_GRADE_PRIOR_M))
        vg = np.where(gn > 0.0, vg, 0.5)
        vgp = np.where(_AG_FIXED_MASK[:, None], _AG_FIXED_VALS[:, None], (gpw + AG_PHASE_PRIOR_M * vg[:, None]) / (gpn + AG_PHASE_PRIOR_M))
        vgp = np.where(gpn > 0.0, vgp, vg[:, None])
        g_va = gr_ids[va]
        v_att[va] = np.where(_AG_NEUT_MASK[g_va], vsneut, vgp[g_va, ph_ids[va]])

    # 2. Cohort-aware pre-swing expectation E_pre(X_pre) via 5-fold fold-subtracted 41x41 Gram Ridge
    n_feat = x_pre.shape[1]
    f_xtx = np.zeros((N_FOLDS, n_feat, n_feat), dtype=np.float64)
    f_xsum = np.zeros((N_FOLDS, n_feat), dtype=np.float64)
    f_xsq = np.zeros((N_FOLDS, n_feat), dtype=np.float64)
    for f in range(N_FOLDS):
        if fold_n[f] == 0:
            continue
        xf = x_pre[folds == f]
        f_xtx[f] = xf.T @ xf; f_xsum[f] = xf.sum(axis=0); f_xsq[f] = np.einsum("ij,ij->j", xf, xf)
    tot_xtx = f_xtx.sum(axis=0); tot_xsum = f_xsum.sum(axis=0); tot_xsq = f_xsq.sum(axis=0)
    e_pre = np.zeros(n_ev, dtype=np.float64)
    eye_pen = PRE_SWING_RIDGE_ALPHA * np.eye(n_feat, dtype=np.float64)
    for f in range(N_FOLDS):
        if fold_n[f] == 0:
            continue
        va = folds == f; has_tr = int(fold_n[f]) < n_ev
        tr = (~va) if has_tr else np.ones(n_ev, dtype=bool)
        n_tr = float(n_ev - fold_n[f]) if has_tr else float(n_ev)
        xs_tr = (tot_xsum - f_xsum[f]) if has_tr else tot_xsum
        xsq_tr = (tot_xsq - f_xsq[f]) if has_tr else tot_xsq
        xtx_tr = (tot_xtx - f_xtx[f]) if has_tr else tot_xtx
        mu = xs_tr / n_tr
        sd = np.maximum(np.sqrt(np.maximum(0.0, xsq_tr / n_tr - mu * mu)), 1e-4)
        inv_sd = 1.0 / sd
        yv_tr = v_att[tr]; ym_tr = float(yv_tr.mean())
        xty_tr = x_pre[tr].T @ yv_tr
        a_mat = (xtx_tr - n_tr * np.outer(mu, mu)) * np.outer(inv_sd, inv_sd) + eye_pen
        w_r = np.linalg.solve(a_mat, (xty_tr - xs_tr * ym_tr) * inv_sd)
        e_pre[va] = ((x_pre[va] - mu) * inv_sd) @ w_r + ym_tr
    r_vatt_coh = v_att - e_pre

    # 3. Index spikers, setters, and opponent defenders for vectorized SparseGram RAPM
    def _remap(pids_arr: np.ndarray) -> tuple[list[str], np.ndarray]:
        if pids_arr.size == 0:
            return [], np.full(n_pid, -1, dtype=np.int32)
        u = pa.unique_sorted(pids_arr)
        u_s = sorted(u.tolist(), key=lambda pid: p.pid_keys[int(pid)])
        lut = np.full(n_pid, -1, dtype=np.int32)
        for i, pid in enumerate(u_s):
            lut[pid] = i
        return [p.pid_keys[int(pid)] for pid in u_s], lut

    spk_list, spk_lut = _remap(ev_pid)
    set_list, set_lut = _remap(setter_pid[setter_pid >= 0])
    s_is1 = (side == 1)[:, None]
    opp_raw = np.where(s_is1, p.tn_pad[r_idxs], p.tp_pad[r_idxs])
    opp_len = np.where(side == 1, p.tn_len_pad[r_idxs], p.tp_len_pad[r_idxs])
    sids = np.arange(opp_raw.shape[1], dtype=np.int32)[None, :]
    opp_valid = (sids < opp_len[:, None]) & pid_hum[opp_raw]
    opp_list, opp_lut = _remap(opp_raw[opp_valid])
    n_spk, n_set, n_opp = len(spk_list), len(set_list), len(opp_list)

    spk_idx_arr = spk_lut[ev_pid]
    set_idx_arr = np.where(setter_pid >= 0, set_lut[np.maximum(setter_pid, 0)], -1).astype(np.int32)
    opp_pad_idx = np.where(opp_valid, opp_lut[opp_raw], -1).astype(np.int32)
    opp_cnt_f = np.maximum(1, opp_valid.sum(axis=1)).astype(np.float64)

    y_coh_100 = r_vatt_coh * 100.0
    x_oa, s_set_oa, s_opp_oa, off_set_oa, off_opp_oa = _build_rapm_mat_vec(
        spk_idx_arr, set_idx_arr, opp_pad_idx, opp_valid, n_spk, n_set, n_opp,
        OA_ALPHA_SPK, OA_ALPHA_SET, OA_ALPHA_OPP, use_set=True,
    )
    s_opp_c3 = math.sqrt(C3_ALPHA_SPK / C3_ALPHA_OPP) if n_opp > 0 else 0.0

    ev_even = (r_idxs & 1) == 0
    do_sh = bool(diagnostics and n_ev >= 40 and ev_even.any() and (~ev_even).any())
    ses_even = None
    if do_sh:
        n_s = len(p.sess_names)
        ps_key = spk_idx_arr.astype(np.int64) * n_s + sess_ids
        uniq_ps = pa.unique_sorted(ps_key)
        u_sp = (uniq_ps // n_s).astype(np.int32)
        first_p = np.searchsorted(u_sp, u_sp, side="left")
        u_even = ((np.arange(uniq_ps.size) - first_p) & 1) == 0
        ses_even = u_even[np.searchsorted(uniq_ps, ps_key)]
        if not (ses_even.any() and (~ses_even).any()):
            ses_even = None

    x_c3 = None
    if do_sh:
        x_c3, _, _, _, _ = _build_rapm_mat_vec(
            spk_idx_arr, set_idx_arr, opp_pad_idx, opp_valid, n_spk, n_set, n_opp,
            C3_ALPHA_SPK, OA_ALPHA_SET, C3_ALPHA_OPP, use_set=False,
        )

    wm_oa = _load_spk_warm(
        (warm_weights or {}).get("spk_oa"),
        [("spk", spk_list, 0), ("set", set_list, off_set_oa), ("opp", opp_list, off_opp_oa)],
        x_oa.n_cols,
    )
    wm_c3 = _load_spk_warm(
        (warm_weights or {}).get("spk_c3"),
        [("spk", spk_list, 0), ("opp", opp_list, n_spk)],
        n_spk + n_opp,
    )

    n_workers = max(1, min(4, os.cpu_count() or 4))
    with ThreadPoolExecutor(max_workers=n_workers) as ex:
        oa_gfuts = {
            f: ex.submit(fast_ml.build_sparse_gram, x_oa.subset_rows(np.flatnonzero(folds == f)), y_coh_100[folds == f])
            for f in range(N_FOLDS) if fold_n[f] > 0
        }
        c3_gfuts: dict[str, Any] = {}
        if do_sh and x_c3 is not None:
            c3_gfuts["ev_e"] = ex.submit(fast_ml.build_sparse_gram, x_c3.subset_rows(np.flatnonzero(ev_even)), y_coh_100[ev_even])
            if ses_even is not None:
                c3_gfuts["se_e"] = ex.submit(fast_ml.build_sparse_gram, x_c3.subset_rows(np.flatnonzero(ses_even)), y_coh_100[ses_even])

        oa_gs = {f: fut.result() for f, fut in oa_gfuts.items()}
        oa_g_full = fast_ml.merge_sparse_grams([v[0] for v in oa_gs.values()])
        oa_xty_full = sum((v[1] for v in oa_gs.values()), np.zeros(x_oa.n_cols, dtype=np.float64))
        oa_ys_full = float(sum(v[2] for v in oa_gs.values()))
        c3_g_full, c3_xty_full = _derive_c3_gram_from_oa(oa_g_full, oa_xty_full, n_spk, n_set, n_opp, s_opp_oa, s_opp_c3)
        c3_ys_full = oa_ys_full
        c3_gs = {k: fut.result() for k, fut in c3_gfuts.items()}

        f_oa_full = ex.submit(fast_ml.ridge_solve_sparse_gram, oa_g_full, oa_xty_full, oa_ys_full, OA_ALPHA_SPK, True, wm_oa, 1e-6, 150)
        f_c3_full = ex.submit(fast_ml.ridge_solve_sparse_gram, c3_g_full, c3_xty_full, c3_ys_full, C3_ALPHA_SPK, True, wm_c3, 1e-6, 150)
        w_oa_full = f_oa_full.result()[0]
        w_c3 = f_c3_full.result()[0]

        oa_sfuts = {}
        for f, (gvf, xvf, yvf) in oa_gs.items():
            if int(fold_n[f]) < n_ev:
                oa_sfuts[f] = ex.submit(fast_ml.ridge_solve_sparse_gram, oa_g_full, oa_xty_full, oa_ys_full, OA_ALPHA_SPK, True, w_oa_full, 1e-5, 100, gvf, xvf, yvf)
            else:
                oa_sfuts[f] = None

        c3_sfuts: dict[str, Any] = {}
        if do_sh:
            ge, xe, ye = c3_gs["ev_e"]
            c3_sfuts["ev_e"] = ex.submit(fast_ml.ridge_solve_sparse_gram, ge, xe, ye, C3_ALPHA_SPK * 0.5, True, w_c3, 1e-4, 80)
            c3_sfuts["ev_o"] = ex.submit(fast_ml.ridge_solve_sparse_gram, c3_g_full, c3_xty_full, c3_ys_full, C3_ALPHA_SPK * 0.5, True, w_c3, 1e-4, 80, ge, xe, ye)
            if ses_even is not None:
                gse, xse, yse = c3_gs["se_e"]
                c3_sfuts["se_e"] = ex.submit(fast_ml.ridge_solve_sparse_gram, gse, xse, yse, C3_ALPHA_SPK * 0.5, True, w_c3, 1e-4, 80)
                c3_sfuts["se_o"] = ex.submit(fast_ml.ridge_solve_sparse_gram, c3_g_full, c3_xty_full, c3_ys_full, C3_ALPHA_SPK * 0.5, True, w_c3, 1e-4, 80, gse, xse, yse)

        oa_sols = {f: (fut.result()[0] if fut is not None else w_oa_full) for f, fut in oa_sfuts.items()}
        c3_sols = {k: fut.result()[0] for k, fut in c3_sfuts.items()}

    if weights_out is not None:
        weights_out["spk_oa"] = {
            "spk": {k: float(w_oa_full[i]) for i, k in enumerate(spk_list)},
            "set": {k: float(w_oa_full[off_set_oa + i]) for i, k in enumerate(set_list)},
            "opp": {k: float(w_oa_full[off_opp_oa + i]) for i, k in enumerate(opp_list)},
        }
        weights_out["spk_c3"] = {
            "spk": {k: float(w_c3[i]) for i, k in enumerate(spk_list)},
            "opp": {k: float(w_c3[n_spk + i]) for i, k in enumerate(opp_list)},
        }

    # Vectorized OOF opponent + setter adjustment
    r_vatt_coh_oa = np.zeros(n_ev, dtype=np.float64)
    has_setter = set_idx_arr >= 0
    has_opp_row = opp_valid.any(axis=1)
    opp_idx_clip = np.maximum(opp_pad_idx, 0)
    for f, coef in oa_sols.items():
        va = folds == f; tr = (~va) if int(fold_n[f]) < n_ev else np.ones(n_ev, dtype=bool)
        set_v = coef[off_set_oa:off_set_oa + n_set] * s_set_oa
        opp_v = coef[off_opp_oa:off_opp_oa + n_opp] * s_opp_oa
        sa_all = np.where(has_setter, set_v[np.maximum(set_idx_arr, 0)], 0.0) if n_set else np.zeros(n_ev, dtype=np.float64)
        if n_opp:
            oa_all = np.where(has_opp_row, np.sum(np.where(opp_valid, opp_v[opp_idx_clip], 0.0), axis=1) / opp_cnt_f, 0.0)
        else:
            oa_all = np.zeros(n_ev, dtype=np.float64)
        adj_all = (sa_all - oa_all) * 0.01
        mu_adj = float(adj_all[tr].mean()) if tr.any() else 0.0
        r_vatt_coh_oa[va] = r_vatt_coh[va] - (adj_all[va] - mu_adj)

    c3_ratings = {k: float(w_c3[i]) for i, k in enumerate(spk_list)}
    spk_cnts = np.bincount(spk_idx_arr, minlength=n_spk)
    res_var_100 = float(np.var(y_coh_100)) if n_ev > 1 else 0.0
    c3_se = {k: math.sqrt(max(0.0, res_var_100 / (int(spk_cnts[i]) + C3_ALPHA_SPK))) for i, k in enumerate(spk_list)}
    c3_lam = {k: float(spk_cnts[i]) / (int(spk_cnts[i]) + C3_ALPHA_SPK) for i, k in enumerate(spk_list)}

    c3_sh_ev = c3_sh_ses = vatt_sh_ev = None
    if do_sh:
        c3_sh_ev = _sh_coef_vec(c3_sols["ev_e"][:n_spk], c3_sols["ev_o"][:n_spk], spk_idx_arr, ev_even, n_spk, 15)
        if ses_even is not None:
            c3_sh_ses = _sh_coef_vec(c3_sols["se_e"][:n_spk], c3_sols["se_o"][:n_spk], spk_idx_arr, ses_even, n_spk, 15)
        vatt_sh_ev = _sh_vec_ids(spk_idx_arr, ev_even, r_vatt_coh_oa, n_spk, 15)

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

    delta_by_rc = (
        {(int(r_idxs[i]), int(ci_rels[i])): float(r_vatt_coh_oa[i]) for i in range(n_ev)}
        if build_delta_map else {}
    )
    return {
        "ev_keys": [p.pid_keys[int(pid)] for pid in ev_pid.tolist()],
        "ev_ri": r_idxs, "ev_ci_rel": ci_rels, "ev_ci": ev_ci, "ev_pid": ev_pid,
        "v_att": v_att, "e_pre_coh": e_pre, "r_vatt_coh": r_vatt_coh,
        "r_vatt_coh_oa": r_vatt_coh_oa, "has_coord": has_coord,
        "delta_by_rc": delta_by_rc, "grades": [_AG_NAMES[int(g)] for g in gr_ids.tolist()],
        "c3_ratings": c3_ratings, "c3_se": c3_se, "c3_lam": c3_lam,
        "c3_sh_ev": c3_sh_ev, "c3_sh_ses": c3_sh_ses, "vatt_sh_ev": vatt_sh_ev,
        "fb3_by_key": fb3_by_key, "fb3_sh": fb3_sh,
        "centering": {"coh": coh_means, "coh_oa": coh_oa_means},
    }


def compute_spiker_upgrade(
    rallies: list[dict[str, Any]],
    sess_fold: dict[str, int],
    desig_setters: set[tuple[str, str]],
    desig_spikers: set[tuple[str, str]],
    packed=None,
    idx_k: np.ndarray | None = None,
    check_invariants: bool = False,
    diagnostics: bool = True,
    warm_weights: dict[str, Any] | None = None,
    weights_out: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute V_att_neut, cohort-aware pre-swing residuals, C3 Attack RAPM, and 3rd-touch free-ball%."""
    del idx_k
    if packed is None:
        packed = pa.pack_rallies(rallies)
        return _compute_spiker_upgrade_packed(
            packed, sess_fold, desig_setters, desig_spikers, check_invariants, build_delta_map=True,
            diagnostics=diagnostics, warm_weights=warm_weights, weights_out=weights_out,
        )
    return _compute_spiker_upgrade_packed(
        packed, sess_fold, desig_setters, desig_spikers, check_invariants, build_delta_map=False,
        diagnostics=diagnostics, warm_weights=warm_weights, weights_out=weights_out,
    )


def apply_spiker_upgrade(
    spk_up: dict[str, Any],
    rallies: list[dict[str, Any]],
    spk_acc: dict[str, dict[str, Any]],
    rally_role_deltas: dict[tuple[int, int], tuple[str, float]],
    rec_cutoff: float,
    packed=None,
    idx_k_packed: np.ndarray | None = None,
    role_delta: np.ndarray | None = None,
    trend_cutoff: float | None = None,
    trends_out: dict[str, list[int | float]] | None = None,
) -> tuple[dict[str, list[Any]], float, float, int]:
    """Overwrite spiker accumulators, split-half buffers, and match deltas with V_att_neut residuals."""
    for ska in spk_acc.values():
        ska["sum_epa"] = 0.0
        ska["rec_d"] = 0.0
    r_oa = spk_up["r_vatt_coh_oa"]
    spk_n_d = int(r_oa.size)
    if packed is not None and "ev_ci" in spk_up:
        if spk_n_d == 0:
            return {}, 0.0, 0.0, 0
        ev_ci = spk_up["ev_ci"]
        ev_pid = spk_up["ev_pid"]
        ev_ri = spk_up["ev_ri"]
        n_pid = packed.n_pid
        sum_epa = np.bincount(ev_pid, weights=r_oa, minlength=n_pid)
        rec_m = packed.r_ts[ev_ri] >= rec_cutoff
        rec_d = np.bincount(ev_pid[rec_m], weights=r_oa[rec_m], minlength=n_pid) if rec_m.any() else np.zeros(n_pid)
        block_id = packed.kind_to_id.get("block", -1)
        rem_k = packed.c_rlen[ev_ci] - 1 - packed.c_pos[ev_ci]
        opp_k = packed.c_opp_after[ev_ci]
        won_k = packed.c_won[ev_ci] == 1.0
        tk_k = ((rem_k - opp_k) == 0) & (opp_k <= 1) & won_k
        ae_k = ((rem_k == 0) & (~won_k)) | ((rem_k == 1) & (packed.c_next_side[ev_ci] != packed.c_side[ev_ci]) & (packed.c_next_kind[ev_ci] == block_id) & (~won_k))
        hit_k = tk_k.astype(np.float64) - ae_k.astype(np.float64)
        is_odd = (ev_ri & 1).astype(bool)
        sh_arr = np.zeros((n_pid, 6), dtype=np.float64)
        for off, m in ((0, ~is_odd), (3, is_odd)):
            if m.any():
                pm = ev_pid[m]
                sh_arr[:, off] = np.bincount(pm, minlength=n_pid)
                sh_arr[:, off + 1] = np.bincount(pm, weights=r_oa[m], minlength=n_pid)
                sh_arr[:, off + 2] = np.bincount(pm, weights=hit_k[m], minlength=n_pid)
        spk_sh: dict[str, list[Any]] = {}
        for pid in np.flatnonzero((sh_arr[:, 0] + sh_arr[:, 3]) > 0).tolist():
            k = packed.pid_keys[pid]
            ska = spk_acc[k]
            ska["sum_epa"] = float(sum_epa[pid])
            ska["rec_d"] = float(rec_d[pid])
            row = sh_arr[pid]
            spk_sh[k] = [int(row[0]), float(row[1]), float(row[2]), int(row[3]), float(row[4]), float(row[5])]
        if role_delta is not None:
            role_delta[ev_ci] = r_oa
        if trends_out is not None and trend_cutoff is not None:
            import role_trends as rt
            trends_out.update(rt.pack_by_pid(
                packed.pid_keys, ev_pid, packed.r_ts[ev_ri] >= trend_cutoff,
                (r_oa,), (tk_k, ae_k),
            ))
        return spk_sh, float(r_oa.sum()), float(np.dot(r_oa, r_oa)), spk_n_d

    spk_delta_map = spk_up["delta_by_rc"]
    spk_sh = {}
    t14_r: dict[str, list[float]] = {}
    t14_p: dict[str, list[float]] = {}
    spk_sum_d = spk_sum_d2 = 0.0
    ev_keys = spk_up["ev_keys"]
    ev_ri_l = spk_up["ev_ri"].tolist()
    ev_ci_rel = spk_up["ev_ci_rel"].tolist()
    for j in range(spk_n_d):
        k = ev_keys[j]
        ri_j = int(ev_ri_l[j])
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
        if trends_out is not None and trend_cutoff is not None:
            slot = (t14_r if rallies[ri_j]["ts"] >= trend_cutoff else t14_p).setdefault(k, [0, 0.0, 0, 0])
            slot[0] += 1; slot[1] += d_j; slot[2] += tk_j; slot[3] += ae_j
        if packed is None:
            rally_role_deltas[(ri_j, ci_rel)] = ("spk", d_j)
    if trends_out is not None and trend_cutoff is not None:
        import role_trends as rt
        trends_out.update(rt.pack_from_dict_pair(t14_r, t14_p, {1}))
    if packed is not None and role_delta is not None and idx_k_packed is not None and idx_k_packed.size:
        c_ra, c_po = packed.c_rally, packed.c_pos
        role_delta[idx_k_packed] = np.array(
            [spk_delta_map[(int(c_ra[ci]), int(c_po[ci]))] for ci in idx_k_packed.tolist()],
            dtype=np.float64,
        )
    return spk_sh, spk_sum_d, spk_sum_d2, spk_n_d

