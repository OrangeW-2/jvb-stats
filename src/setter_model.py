"""Threat-aware contact setter baseline and timing hygiene helpers.

Pure Python + NumPy + ``fast_ml`` only (no scipy/sklearn). Strictly uses
base-game PBP / `.vbr` fields with explicit ``has_snap`` cohort flags and
never fills missing coordinates or timestamps with 0.0.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import math
import os
from typing import Any

import numpy as np

import fast_ml
import pbp_arrays as pa
import role_fast as rf

N_FOLDS = 5
MIN_TEMPO_S = 0.08
MAX_TEMPO_S = 2.50
MIN_TPASS_S = 0.05

SETTER_CTX_RIDGE_ALPHA = 50.0
SETTER_GRADE_PRIOR_M = 15.0
SETTER_PHASE_PRIOR_M = 40.0

# Cross-attack shared-defense OOF opponent adjustment on 2nd-touch setter offense (D_*).
# Opposing-team columns carry -1/|O| weights (col norm^2 ~ n/|O|^2), so a_opp=30 avoids
# low-sample attenuation while gamma=1.25 matches empirical 2T-vs-spiker defense sensitivity.
SETTER_2T_OA_GAMMA = 1.25
SETTER_2T_OA_ALPHA_SPK = 80.0
SETTER_2T_OA_ALPHA_SET = 60.0
SETTER_2T_OA_ALPHA_OPP = 30.0
SETTER_2T_OA_ALPHA_SPEC = 60.0
SETTER_2T_OA_ALPHA_DENSE = 1.0
SETTER_2T_GRADES = frozenset(("D_win", "D_alive", "D_err"))

# Shared setter/spiker fault on untouched in-bounds or wide sets (~64% spiker whiffs).
S_ERR_DROP_VALUE = 0.25
FIXED_SG: dict[str, float] = {
    "S_err": S_ERR_DROP_VALUE,
    "S_err_fault": 0.0,
    "D_err": 0.0,
    "S_blk_stuff": 0.0,
    "D_win": 1.0,
    "S_win": 1.0,
}
PHASES = ("sr", "t1", "t2", "ext")
THREAT_KINDS = ("serve", "attack", "tip", "dump", "block", "set", "bump", "dig", "receive", "shank", "carom", "none")
_THREAT_MAP = {k: i for i, k in enumerate(THREAT_KINDS)}
_PHASE_MAP = {k: i for i, k in enumerate(PHASES)}
_CLEAN_PASS_KINDS = frozenset(("receive", "dig", "bump"))


def rally_phase(net_cross: int) -> str:
    if net_cross <= 1:
        return "sr"
    if net_cross == 2:
        return "t1"
    if net_cross == 3:
        return "t2"
    return "ext"


def is_clean_setter_timing(t_pass: float | None, tempo: float | None) -> bool:
    """Return False when either present setter timing is Godot-clamped or implausible."""
    if t_pass is not None and math.isfinite(t_pass) and t_pass <= MIN_TPASS_S:
        return False
    if tempo is not None and math.isfinite(tempo) and not (MIN_TEMPO_S <= tempo <= MAX_TEMPO_S):
        return False
    return True


def setter_timing_arrays(
    c_t: np.ndarray,
    c_pos: np.ndarray,
    c_rlen: np.ndarray,
    idx_s: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Compute NaN-masked ``(t_pass, tempo, clean_mask)`` guarding clamped `.vbr` timestamps."""
    idx_s = np.asarray(idx_s, dtype=np.int64)
    n = idx_s.size
    t_pass = np.full(n, np.nan, dtype=np.float64)
    tempo = np.full(n, np.nan, dtype=np.float64)
    if n == 0 or c_t.size == 0:
        return t_pass, tempo, np.ones(n, dtype=bool)
    t_cur = c_t[idx_s]
    has_prev = c_pos[idx_s] > 0
    if has_prev.any():
        tp = t_cur[has_prev] - c_t[idx_s[has_prev] - 1]
        t_pass[has_prev] = np.where(np.isfinite(tp) & (tp > MIN_TPASS_S), tp, np.nan)
    has_next = c_pos[idx_s] < (c_rlen[idx_s] - 1)
    if has_next.any():
        tm = c_t[idx_s[has_next] + 1] - t_cur[has_next]
        tempo[has_next] = np.where(np.isfinite(tm) & (tm >= MIN_TEMPO_S) & (tm <= MAX_TEMPO_S), tm, np.nan)
    bad_tp = has_prev & np.isfinite(t_cur) & np.isfinite(c_t[np.maximum(idx_s - 1, 0)]) & ~np.isfinite(t_pass)
    bad_tm = has_next & np.isfinite(t_cur) & np.isfinite(c_t[np.minimum(idx_s + 1, c_t.size - 1)]) & ~np.isfinite(tempo)
    clean_mask = ~(bad_tp | bad_tm)
    return t_pass, tempo, clean_mask


def _ctx_row(
    prev_same: bool,
    is_5v5: bool,
    t_kind: str,
    t_pow: float,
    t_flt: bool,
    pk_raw: str,
    prev_pow: float,
    is_vbr: bool,
    has_snap: bool,
    phase: str,
) -> list[float]:
    row = [
        float(prev_same),
        float(is_5v5),
        t_pow,
        t_pow * t_pow,
        float(t_flt),
        float(pk_raw == "shank"),
        float(pk_raw == "carom"),
        float(pk_raw in _CLEAN_PASS_KINDS),
        float(prev_pow) if not is_vbr else 0.2,
        float(is_vbr),
        float(has_snap),
        float(is_vbr and pk_raw == "shank"),
    ]
    ph_i = _PHASE_MAP.get(phase, 3)
    row.extend(1.0 if ph_i == j else 0.0 for j in range(len(PHASES)))
    tk_i = _THREAT_MAP.get(t_kind, len(THREAT_KINDS) - 1)
    row.extend(1.0 if tk_i == j else 0.0 for j in range(len(THREAT_KINDS)))
    return row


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


def _load_2t_oa_warm(
    wm: dict[str, Any] | None,
    blocks: list[tuple[str, list[str], int]],
    dense_off: int,
    n_dense: int,
    n_cols: int,
) -> np.ndarray | None:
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
    dv = wm.get("dense")
    if isinstance(dv, list) and len(dv) == n_dense:
        w[dense_off:dense_off + n_dense] = [float(x) for x in dv]
        hit = True
    return w if hit else None


def _remap_packed_pids(pids_arr: np.ndarray, n_pid: int, pid_keys: list[str]) -> tuple[list[str], np.ndarray]:
    if pids_arr.size == 0:
        return [], np.full(n_pid, -1, dtype=np.int32)
    u = pa.unique_sorted(pids_arr)
    u_s = sorted(u.tolist(), key=lambda pid: pid_keys[int(pid)])
    lut = np.full(n_pid, -1, dtype=np.int32)
    for i, pid in enumerate(u_s):
        lut[pid] = i
    return [pid_keys[int(pid)] for pid in u_s], lut


def _fit_oof_2t_opp_adj(
    delta_raw: np.ndarray,
    is_2t: np.ndarray,
    set_list: list[str],
    set_idx_2t: np.ndarray,
    folds_2t: np.ndarray,
    is_5v5_2t: np.ndarray,
    opp_list: list[str],
    opp_pad_2t: np.ndarray,
    cpu_frac_2t: np.ndarray,
    spk_list: list[str] | None = None,
    spk_idx: np.ndarray | None = None,
    spk_res: np.ndarray | None = None,
    spk_folds: np.ndarray | None = None,
    spk_opp_pad: np.ndarray | None = None,
    spk_cpu_frac: np.ndarray | None = None,
    warm_weights: dict[str, Any] | None = None,
    weights_out: dict[str, Any] | None = None,
) -> np.ndarray:
    """Adjust 2nd-touch setter offense (D_*) deltas OOF for opposing defense, CPUs, and 5v5.

    Pure sets (S_*) are left untouched; opposing defense is estimated jointly from Spiker
    pre-swing attack residuals (`r_vatt_coh`) plus Setter 2T residuals (`delta_raw[is_2t]`),
    with a hierarchical 2T-specific defense offset (`opp_2t_spec`) on top of shared defense.
    """
    idx_2t = np.flatnonzero(is_2t)
    n_2t = int(idx_2t.size)
    n_set_u, n_opp_u = len(set_list), len(opp_list)
    if n_2t == 0 or n_set_u == 0 or n_opp_u == 0:
        return delta_raw.copy()

    use_spk = bool(
        spk_list and spk_idx is not None and spk_res is not None and spk_res.size > 0
        and spk_folds is not None and spk_opp_pad is not None and spk_cpu_frac is not None
    )
    n_sp = int(spk_res.size) if use_spk else 0
    n_spk_u = len(spk_list) if use_spk else 0

    gamma = SETTER_2T_OA_GAMMA if use_spk else 1.0
    a_base = SETTER_2T_OA_ALPHA_SPK
    s_set = math.sqrt(a_base / SETTER_2T_OA_ALPHA_SET)
    s_opp = math.sqrt(a_base / SETTER_2T_OA_ALPHA_OPP)
    use_spec = use_spk
    s_spec = math.sqrt(a_base / SETTER_2T_OA_ALPHA_SPEC) if use_spec else 0.0

    off_set = n_spk_u
    off_opp = off_set + n_set_u
    off_spec = off_opp + n_opp_u
    n_sc = off_spec + (n_opp_u if use_spec else 0)

    # Vectorized SparseMat construction (strictly sorted by row index for fast_ml.SparseMat)
    parts_r: list[np.ndarray] = []
    parts_c: list[np.ndarray] = []
    parts_v: list[np.ndarray] = []
    if use_spk:
        max_os = int(spk_opp_pad.shape[1])
        sp_ok = spk_opp_pad >= 0
        cols_sp = np.full((n_sp, 1 + max_os), -1, dtype=np.int32)
        vals_sp = np.zeros((n_sp, 1 + max_os), dtype=np.float64)
        cols_sp[:, 0] = spk_idx
        vals_sp[:, 0] = 1.0
        if sp_ok.any():
            oc_sp = np.maximum(1, sp_ok.sum(axis=1))
            cols_sp[:, 1:][sp_ok] = off_opp + spk_opp_pad[sp_ok]
            vals_sp[:, 1:][sp_ok] = np.broadcast_to((-s_opp / oc_sp)[:, None], sp_ok.shape)[sp_ok]
        vm_sp = cols_sp >= 0
        parts_r.append(np.repeat(np.arange(n_sp, dtype=np.int32), vm_sp.sum(axis=1)))
        parts_c.append(cols_sp[vm_sp])
        parts_v.append(vals_sp[vm_sp])

    max_o2 = int(opp_pad_2t.shape[1])
    op_ok = opp_pad_2t >= 0
    op_cnt = np.maximum(1, op_ok.sum(axis=1)).astype(np.float64)
    wid_2 = 1 + max_o2 * (2 if use_spec else 1)
    cols_2 = np.full((n_2t, wid_2), -1, dtype=np.int32)
    vals_2 = np.zeros((n_2t, wid_2), dtype=np.float64)
    cols_2[:, 0] = off_set + set_idx_2t
    vals_2[:, 0] = s_set
    if op_ok.any():
        cols_2[:, 1:1 + max_o2][op_ok] = off_opp + opp_pad_2t[op_ok]
        vals_2[:, 1:1 + max_o2][op_ok] = np.broadcast_to((-(gamma * s_opp) / op_cnt)[:, None], op_ok.shape)[op_ok]
        if use_spec:
            cols_2[:, 1 + max_o2:][op_ok] = off_spec + opp_pad_2t[op_ok]
            vals_2[:, 1 + max_o2:][op_ok] = np.broadcast_to((-s_spec / op_cnt)[:, None], op_ok.shape)[op_ok]
    vm_2 = cols_2 >= 0
    parts_r.append(n_sp + np.repeat(np.arange(n_2t, dtype=np.int32), vm_2.sum(axis=1)))
    parts_c.append(cols_2[vm_2])
    parts_v.append(vals_2[vm_2])

    x_sp = fast_ml.SparseMat(
        n_sp + n_2t, n_sc, np.concatenate(parts_r), np.concatenate(parts_c), np.concatenate(parts_v),
    )

    is_5v5_f = is_5v5_2t.astype(np.float64)
    cpu_2t_f = cpu_frac_2t.astype(np.float64)
    if use_spk:
        c_dense = np.column_stack([
            np.concatenate([np.zeros(n_sp, dtype=np.float64), np.ones(n_2t, dtype=np.float64)]),
            np.concatenate([spk_cpu_frac.astype(np.float64), gamma * cpu_2t_f]),
            np.concatenate([np.zeros(n_sp, dtype=np.float64), is_5v5_f]),
        ])
        cpu_col_i, v5_col_i = 1, 2
        y_all = np.concatenate([spk_res * 100.0, delta_raw[idx_2t] * 100.0])
        f_all = np.concatenate([spk_folds.astype(np.int32), folds_2t.astype(np.int32)])
    else:
        c_dense = np.column_stack([cpu_2t_f, is_5v5_f])
        cpu_col_i, v5_col_i = 0, 1
        y_all = delta_raw[idx_2t] * 100.0
        f_all = folds_2t.astype(np.int32)

    n_dense = int(c_dense.shape[1])
    n_tot_cols = n_sc + n_dense
    pen = np.full(n_tot_cols, a_base, dtype=np.float64)
    pen[n_sc:] = SETTER_2T_OA_ALPHA_DENSE

    blocks = [("set", set_list, off_set), ("opp", opp_list, off_opp)]
    if use_spk:
        blocks.insert(0, ("spk", spk_list, 0))
    if use_spec:
        blocks.append(("opp_spec", opp_list, off_spec))
    wm = _load_2t_oa_warm((warm_weights or {}).get("set_2t_oa"), blocks, n_sc, n_dense, n_tot_cols)

    active_folds = [f for f in range(N_FOLDS) if (f_all == f).any()]
    n_workers = max(1, min(4, os.cpu_count() or 4))
    with ThreadPoolExecutor(max_workers=n_workers) as ex:
        gfuts = {
            f: ex.submit(
                fast_ml.build_sparse_gram,
                x_sp.subset_rows(np.flatnonzero(f_all == f)),
                y_all[f_all == f],
                c_dense[f_all == f],
            )
            for f in active_folds
        }
        f_grams = {f: fut.result() for f, fut in gfuts.items()}
        g_full = fast_ml.merge_sparse_grams([v[0] for v in f_grams.values()])
        xty_full = sum((v[1] for v in f_grams.values()), np.zeros(n_tot_cols, dtype=np.float64))
        ys_full = float(sum(v[2] for v in f_grams.values()))
        w_full = fast_ml.ridge_solve_sparse_gram(g_full, xty_full, ys_full, pen, True, wm, 1e-6, 150)[0]

        sfuts = {}
        for f, (gvf, xvf, yvf) in f_grams.items():
            if int((folds_2t == f).sum()) < n_2t and int((f_all == f).sum()) < (n_sp + n_2t):
                sfuts[f] = ex.submit(
                    fast_ml.ridge_solve_sparse_gram,
                    g_full, xty_full, ys_full, pen, True, w_full, 1e-5, 100, gvf, xvf, yvf,
                )
        sols = {f: fut.result()[0] for f, fut in sfuts.items()}

    if weights_out is not None:
        w_save: dict[str, Any] = {
            "set": {k: float(w_full[off_set + i]) for i, k in enumerate(set_list)},
            "opp": {k: float(w_full[off_opp + i]) for i, k in enumerate(opp_list)},
            "dense": [float(x) for x in w_full[n_sc:].tolist()],
        }
        if use_spk:
            w_save["spk"] = {k: float(w_full[i]) for i, k in enumerate(spk_list)}
        if use_spec:
            w_save["opp_spec"] = {k: float(w_full[off_spec + i]) for i, k in enumerate(opp_list)}
        weights_out["set_2t_oa"] = w_save

    op_has = op_ok.any(axis=1)
    op_clip = np.maximum(opp_pad_2t, 0)
    delta_out = delta_raw.copy()
    for f, coef in sols.items():
        va_d = folds_2t == f
        tr_d = ~va_d
        if not va_d.any() or not tr_d.any():
            continue
        opp_v = coef[off_opp:off_spec] * (gamma * s_opp)
        if use_spec:
            opp_v = opp_v + coef[off_spec:n_sc] * s_spec
        oa_d = np.where(op_has, np.sum(np.where(op_ok, opp_v[op_clip], 0.0), axis=1) / op_cnt, 0.0)
        w_cpu = float(coef[n_sc + cpu_col_i])
        w_5v5 = float(coef[n_sc + v5_col_i])
        adj = (-oa_d + (gamma * w_cpu) * cpu_2t_f + w_5v5 * is_5v5_f) * 0.01
        mu_tr = float(adj[tr_d].mean())
        delta_out[idx_2t[va_d]] = delta_raw[idx_2t[va_d]] - (adj[va_d] - mu_tr)
    return delta_out


def _fit_oof_setter_deltas(
    grades: list[str] | np.ndarray,
    phases: list[str] | np.ndarray,
    y_won: np.ndarray,
    x_ctx: np.ndarray,
    folds: np.ndarray,
    has_snap: np.ndarray,
    keys: list[str] | np.ndarray,
    r_idxs: np.ndarray,
    sess_ids: np.ndarray,
    check_invariants: bool = False,
    n_players: int | None = None,
    oa_2t_args: dict[str, Any] | None = None,
) -> dict[str, Any]:
    n = int(y_won.size)
    if n == 0:
        return {
            "v_new": np.empty(0, dtype=np.float64), "e_ctx": np.empty(0, dtype=np.float64),
            "delta": np.empty(0, dtype=np.float64), "has_snap": np.empty(0, dtype=bool),
            "centering": {"all": 0.0, "coord": 0.0, "no_coord": 0.0}, "sh_ev": None, "sh_ses": None,
        }

    # Normalize grade/phase codes to dense int arrays (supports both dict str lists and packed int arrays)
    if isinstance(grades, np.ndarray) and np.issubdtype(grades.dtype, np.integer):
        sg_id_arr = grades.astype(np.int32, copy=False)
        sg_names = pa.SG_NAMES
    else:
        sg_names = pa.SG_NAMES
        sg_to_i = dict(pa.SG_ID)
        extra_sg: list[str] = []
        ids_l: list[int] = []
        for g in grades:
            gi = sg_to_i.get(g)
            if gi is None:
                gi = len(sg_names) + len(extra_sg)
                sg_to_i[g] = gi
                extra_sg.append(g)
            ids_l.append(gi)
        sg_names = tuple(sg_names) + tuple(extra_sg)
        sg_id_arr = np.asarray(ids_l, dtype=np.int32)
    n_sg = len(sg_names)
    fixed_mask = np.array([g in FIXED_SG for g in sg_names], dtype=bool)
    fixed_vals = np.array([FIXED_SG.get(g, 0.5) for g in sg_names], dtype=np.float64)

    if isinstance(phases, np.ndarray) and np.issubdtype(phases.dtype, np.integer):
        ph_id_arr = phases.astype(np.int32, copy=False)
    else:
        ph_id_arr = np.fromiter((_PHASE_MAP.get(ph, 3) for ph in phases), dtype=np.int32, count=n)

    # 1. 5-fold session-OOF phase-stratified refined setter grade values via fold-subtracted bincount
    gp_code = sg_id_arr * 4 + ph_id_arr
    g_n_f = np.bincount(folds * n_sg + sg_id_arr, minlength=N_FOLDS * n_sg).reshape(N_FOLDS, n_sg).astype(np.float64)
    g_w_f = np.bincount(folds * n_sg + sg_id_arr, weights=y_won, minlength=N_FOLDS * n_sg).reshape(N_FOLDS, n_sg)
    gp_n_f = np.bincount(folds * (n_sg * 4) + gp_code, minlength=N_FOLDS * n_sg * 4).reshape(N_FOLDS, n_sg, 4).astype(np.float64)
    gp_w_f = np.bincount(folds * (n_sg * 4) + gp_code, weights=y_won, minlength=N_FOLDS * n_sg * 4).reshape(N_FOLDS, n_sg, 4)
    tot_gn = g_n_f.sum(axis=0); tot_gw = g_w_f.sum(axis=0)
    tot_gpn = gp_n_f.sum(axis=0); tot_gpw = gp_w_f.sum(axis=0)
    fold_n = np.bincount(folds, minlength=N_FOLDS)

    v_new = np.zeros(n, dtype=np.float64)
    for f in range(N_FOLDS):
        if fold_n[f] == 0:
            continue
        va = folds == f
        has_tr = int(fold_n[f]) < n
        gn = (tot_gn - g_n_f[f]) if has_tr else tot_gn
        gw = (tot_gw - g_w_f[f]) if has_tr else tot_gw
        gpn = (tot_gpn - gp_n_f[f]) if has_tr else tot_gpn
        gpw = (tot_gpw - gp_w_f[f]) if has_tr else tot_gpw
        vg = np.where(fixed_mask, fixed_vals, (gw + SETTER_GRADE_PRIOR_M * 0.5) / (gn + SETTER_GRADE_PRIOR_M))
        vgp = np.where(fixed_mask[:, None], fixed_vals[:, None], (gpw + SETTER_PHASE_PRIOR_M * vg[:, None]) / (gpn + SETTER_PHASE_PRIOR_M))
        v_new[va] = vgp[sg_id_arr[va], ph_id_arr[va]]

    # 2. Threat-aware contact expectation via 5-fold session-OOF Ridge (fold-subtracted 28x28 Gram)
    n_feat = x_ctx.shape[1]
    f_xtx = np.zeros((N_FOLDS, n_feat, n_feat), dtype=np.float64)
    f_xsum = np.zeros((N_FOLDS, n_feat), dtype=np.float64)
    f_xsq = np.zeros((N_FOLDS, n_feat), dtype=np.float64)
    for f in range(N_FOLDS):
        if fold_n[f] == 0:
            continue
        xf = x_ctx[folds == f]
        f_xtx[f] = xf.T @ xf
        f_xsum[f] = xf.sum(axis=0)
        f_xsq[f] = np.einsum("ij,ij->j", xf, xf)
    tot_xtx = f_xtx.sum(axis=0); tot_xsum = f_xsum.sum(axis=0); tot_xsq = f_xsq.sum(axis=0)

    e_ctx = np.zeros(n, dtype=np.float64)
    eye_pen = SETTER_CTX_RIDGE_ALPHA * np.eye(n_feat, dtype=np.float64)
    for f in range(N_FOLDS):
        if fold_n[f] == 0:
            continue
        va = folds == f
        has_tr = int(fold_n[f]) < n
        tr = (~va) if has_tr else np.ones(n, dtype=bool)
        n_tr = float(n - fold_n[f]) if has_tr else float(n)
        xs_tr = (tot_xsum - f_xsum[f]) if has_tr else tot_xsum
        xsq_tr = (tot_xsq - f_xsq[f]) if has_tr else tot_xsq
        xtx_tr = (tot_xtx - f_xtx[f]) if has_tr else tot_xtx
        mu = xs_tr / n_tr
        sd = np.maximum(np.sqrt(np.maximum(0.0, xsq_tr / n_tr - mu * mu)), 1e-4)
        inv_sd = 1.0 / sd
        yv_tr = v_new[tr]
        ym_tr = float(yv_tr.mean())
        xty_tr = x_ctx[tr].T @ yv_tr
        cov_x = xtx_tr - n_tr * np.outer(mu, mu)
        a_mat = cov_x * np.outer(inv_sd, inv_sd) + eye_pen
        b_vec = (xty_tr - xs_tr * ym_tr) * inv_sd
        w_r = np.linalg.solve(a_mat, b_vec)
        e_ctx[va] = ((x_ctx[va] - mu) * inv_sd) @ w_r + ym_tr

    delta_raw = v_new - e_ctx
    if oa_2t_args is not None:
        is_2t = np.array([g in SETTER_2T_GRADES for g in sg_names], dtype=bool)[sg_id_arr]
        delta = _fit_oof_2t_opp_adj(delta_raw, is_2t, **oa_2t_args)
    else:
        delta = delta_raw
    centering = {
        "all": float(np.mean(delta) * 100.0),
        "coord": float(np.mean(delta[has_snap]) * 100.0) if has_snap.any() else 0.0,
        "no_coord": float(np.mean(delta[~has_snap]) * 100.0) if (~has_snap).any() else 0.0,
    }
    if check_invariants:
        if not np.all(np.isfinite(delta)):
            raise ValueError("Non-finite values in setter threat-aware delta")
        assert abs(centering["all"]) < 0.35, f"Setter OOF drift too high: {centering}"
        if has_snap.any():
            assert abs(centering["coord"]) < 0.50, f"Setter coord OOF drift too high: {centering}"
        if (~has_snap).any():
            assert abs(centering["no_coord"]) < 0.35, f"Setter no-coord OOF drift too high: {centering}"

    # Vectorized split-half correlations (event-parity and session-parity)
    if isinstance(keys, np.ndarray) and np.issubdtype(keys.dtype, np.integer):
        pid_arr = keys.astype(np.int32, copy=False)
        n_p = int(n_players) if n_players is not None else (int(pid_arr.max()) + 1)
    else:
        u_keys = sorted(set(keys))
        k2i = {k: i for i, k in enumerate(u_keys)}
        pid_arr = np.fromiter((k2i[k] for k in keys), dtype=np.int32, count=n)
        n_p = len(u_keys)

    def _sh_vec(even_m: np.ndarray, min_each: int = 15) -> tuple[float, float, int] | None:
        ce = np.bincount(pid_arr[even_m], minlength=n_p)
        co = np.bincount(pid_arr[~even_m], minlength=n_p)
        ks = np.flatnonzero((ce >= min_each) & (co >= min_each))
        if ks.size < 3:
            return None
        se = np.bincount(pid_arr[even_m], weights=delta[even_m], minlength=n_p)
        so = np.bincount(pid_arr[~even_m], weights=delta[~even_m], minlength=n_p)
        a = se[ks] / ce[ks]; b = so[ks] / co[ks]
        if a.std() < 1e-12 or b.std() < 1e-12:
            return None
        r = float(np.corrcoef(a, b)[0, 1])
        sb = 2.0 * r / (1.0 + r) if r > -1.0 else 0.0
        return round(r, 3), round(sb, 3), int(ks.size)

    sh_ev = _sh_vec((r_idxs & 1) == 0, 15)
    n_sess = int(sess_ids.max()) + 1 if n else 1
    ps_key = pid_arr.astype(np.int64) * n_sess + sess_ids
    uniq_ps = pa.unique_sorted(ps_key)
    u_pid = (uniq_ps // n_sess).astype(np.int32)
    first_of_p = np.searchsorted(u_pid, u_pid, side="left")
    u_ses_even = ((np.arange(uniq_ps.size) - first_of_p) & 1) == 0
    ses_even = u_ses_even[np.searchsorted(uniq_ps, ps_key)]
    sh_ses = _sh_vec(ses_even, 15)

    return {
        "v_new": v_new, "e_ctx": e_ctx, "delta_raw": delta_raw, "delta": delta, "has_snap": has_snap,
        "centering": centering, "sh_ev": sh_ev, "sh_ses": sh_ses,
    }


def _packed_opp_arrays(
    p,
    r_idx: np.ndarray,
    side: np.ndarray,
    pid_hum: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return `(opp_raw_pids, opp_valid_mask, cpu_frac)` matching `_pad_team`."""
    s_is1 = (side == 1)[:, None]
    opp_raw = np.where(s_is1, p.tn_pad[r_idx], p.tp_pad[r_idx])
    opp_len = np.where(side == 1, p.tn_len_pad[r_idx], p.tp_len_pad[r_idx])
    sids = np.arange(opp_raw.shape[1], dtype=np.int32)[None, :]
    opp_val = (sids < opp_len[:, None]) & pid_hum[opp_raw]
    cpu_frac = ((opp_len - opp_val.sum(axis=1)) / np.maximum(1, opp_len)).astype(np.float64)
    return opp_raw, opp_val, cpu_frac


def compute_setter_deltas_packed(
    p,
    idx_s: np.ndarray,
    c_fold: np.ndarray,
    check_invariants: bool = False,
    spk_up: dict[str, Any] | None = None,
    warm_weights: dict[str, Any] | None = None,
    weights_out: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute threat-aware, 2T-opponent-adjusted OOF contact setter deltas for packed indices."""
    idx_s = np.asarray(idx_s, dtype=np.int64)
    n = int(idx_s.size)
    if n == 0:
        return _fit_oof_setter_deltas(
            np.empty(0, dtype=np.int32), np.empty(0, dtype=np.int32), np.empty(0), np.empty((0, 0)),
            np.empty(0, dtype=np.int32), np.empty(0, dtype=bool), np.empty(0, dtype=np.int32),
            np.empty(0, dtype=np.int32), np.empty(0, dtype=np.int32),
        )
    r_has_snap = (
        p.r_has_snap
        if getattr(p, "r_has_snap", None) is not None
        else np.fromiter((bool(r.get("_snaps") and r.get("_slot_map")) for r in p.rallies), dtype=bool, count=p.n_r)
    )
    ri = p.c_rally[idx_s].astype(np.int32)
    pos = p.c_pos[idx_s]
    side = p.c_side[idx_s]
    sg_ids = p.c_sg[idx_s].astype(np.int32)
    nc = p.c_net_cross[idx_s]
    ph_ids = np.where(nc <= 1, 0, np.where(nc == 2, 1, np.where(nc == 3, 2, 3))).astype(np.int32)
    is_vbr = p.r_is_vbr[ri]
    is_5v5 = p.r_is_5v5[ri]
    has_snap = r_has_snap[ri]

    has_p1 = pos > 0
    prev_same = has_p1 & (p.c_prev_side[idx_s] == side)
    pk_id = np.where(has_p1, p.c_prev_kind[idx_s], -1)
    prev_pow = np.where(has_p1, p.c_prev_pow[idx_s], 0.0)
    prev_pow = np.where(np.isfinite(prev_pow), prev_pow, 0.0)

    k2i = p.kind_to_id
    shank_id = k2i.get("shank", -1)
    carom_id = k2i.get("carom", -1)
    clean_ids = [k2i[k] for k in _CLEAN_PASS_KINDS if k in k2i]
    clean_k_mask = np.zeros(len(p.kinds) + 1, dtype=bool)
    for cid in clean_ids:
        clean_k_mask[cid] = True
    pk_is_shank = pk_id == shank_id
    pk_is_carom = pk_id == carom_id
    pk_is_clean = (pk_id >= 0) & clean_k_mask[np.maximum(pk_id, 0)]

    has_p2 = (pos > 1) & (p.c_side[np.maximum(idx_s - 2, 0)] != side)
    ci2 = np.maximum(idx_s - 2, 0)
    tk_raw = np.where(has_p2, p.c_kind[ci2], -1)
    t_pow = np.where(has_p2, p.c_pow[ci2], 0.0)
    t_pow = np.where(np.isfinite(t_pow), t_pow, 0.0)
    t_flt = has_p2 & p.c_is_flt[ci2]

    none_ti = len(THREAT_KINDS) - 1
    kind_to_ti = np.full(len(p.kinds), none_ti, dtype=np.int32)
    for ki, kn in enumerate(p.kinds):
        kind_to_ti[ki] = _THREAT_MAP.get(kn, none_ti)
    ti_arr = np.where(tk_raw >= 0, kind_to_ti[np.maximum(tk_raw, 0)], none_ti)

    n_ph = len(PHASES)
    n_tk = len(THREAT_KINDS)
    x_ctx = np.zeros((n, 12 + n_ph + n_tk), dtype=np.float64)
    x_ctx[:, 0] = prev_same
    x_ctx[:, 1] = is_5v5
    x_ctx[:, 2] = t_pow
    x_ctx[:, 3] = t_pow * t_pow
    x_ctx[:, 4] = t_flt
    x_ctx[:, 5] = pk_is_shank
    x_ctx[:, 6] = pk_is_carom
    x_ctx[:, 7] = pk_is_clean
    x_ctx[:, 8] = np.where(is_vbr, 0.2, prev_pow)
    x_ctx[:, 9] = is_vbr
    x_ctx[:, 10] = has_snap
    x_ctx[:, 11] = is_vbr & pk_is_shank
    rows_n = np.arange(n, dtype=np.int32)
    x_ctx[rows_n, 12 + ph_ids] = 1.0
    x_ctx[rows_n, 12 + n_ph + ti_arr] = 1.0

    folds_s = c_fold[idx_s].astype(np.int32)
    is_2t = np.isin(sg_ids, [pa.SG_ID[g] for g in SETTER_2T_GRADES])
    oa_2t_args: dict[str, Any] | None = None
    if is_2t.any():
        pid_hum = rf.human_pid_mask(p)
        idx_2t = np.flatnonzero(is_2t)
        sp_2t = p.c_pid[idx_s[idx_2t]].astype(np.int32)
        op_raw_2t, op_val_2t, cpu_2t = _packed_opp_arrays(p, ri[idx_2t], side[idx_2t], pid_hum)
        set_list, set_lut = _remap_packed_pids(sp_2t, p.n_pid, p.pid_keys)
        has_spk = spk_up is not None and spk_up.get("ev_ci") is not None and spk_up["ev_ci"].size > 0
        if has_spk:
            spk_ci = spk_up["ev_ci"]
            spk_ri = spk_up["ev_ri"]
            spk_pid = spk_up["ev_pid"].astype(np.int32)
            sp_oraw, sp_oval, sp_cpu = _packed_opp_arrays(p, spk_ri, p.c_side[spk_ci], pid_hum)
            spk_list, spk_lut = _remap_packed_pids(spk_pid, p.n_pid, p.pid_keys)
            opp_all_pids = np.concatenate([sp_oraw[sp_oval], op_raw_2t[op_val_2t]])
            opp_list, opp_lut = _remap_packed_pids(opp_all_pids, p.n_pid, p.pid_keys)
            sp_opad = np.where(sp_oval, opp_lut[sp_oraw], -1).astype(np.int32)
        else:
            spk_list, spk_lut, sp_opad, sp_cpu = None, None, None, None
            opp_list, opp_lut = _remap_packed_pids(op_raw_2t[op_val_2t], p.n_pid, p.pid_keys)
        op_pad_2t = np.where(op_val_2t, opp_lut[op_raw_2t], -1).astype(np.int32)
        oa_2t_args = {
            "set_list": set_list,
            "set_idx_2t": set_lut[sp_2t],
            "folds_2t": folds_s[idx_2t],
            "is_5v5_2t": is_5v5[idx_2t],
            "opp_list": opp_list,
            "opp_pad_2t": op_pad_2t,
            "cpu_frac_2t": cpu_2t,
            "warm_weights": warm_weights,
            "weights_out": weights_out,
        }
        if has_spk:
            oa_2t_args.update({
                "spk_list": spk_list,
                "spk_idx": spk_lut[spk_pid],
                "spk_res": spk_up["r_vatt_coh"],
                "spk_folds": c_fold[spk_ci].astype(np.int32),
                "spk_opp_pad": sp_opad,
                "spk_cpu_frac": sp_cpu,
            })

    return _fit_oof_setter_deltas(
        sg_ids, ph_ids, p.c_won[idx_s].astype(np.float64), x_ctx, folds_s,
        has_snap, p.c_pid[idx_s].astype(np.int32), ri, p.r_sess[ri].astype(np.int32),
        check_invariants=check_invariants, n_players=p.n_pid, oa_2t_args=oa_2t_args,
    )


def _dict_opp_info(rally: dict[str, Any], side: int) -> tuple[list[str], float]:
    team = pa._pad_team(rally["team_neg"] if side == 1 else rally["team_pos"], rally.get("mode", ""))
    hum = [k for k in team if k and not k.startswith("CPU::")]
    return hum, (len(team) - len(hum)) / max(1, len(team))


def compute_setter_deltas_dict(
    events: list[dict[str, Any]],
    check_invariants: bool = False,
    rallies: list[dict[str, Any]] | None = None,
    sess_fold: dict[str, int] | None = None,
    spk_up: dict[str, Any] | None = None,
    warm_weights: dict[str, Any] | None = None,
    weights_out: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute threat-aware, 2T-opponent-adjusted OOF contact setter deltas for dict-path events."""
    n = len(events)
    if n == 0:
        return _fit_oof_setter_deltas(
            [], [], np.empty(0), np.empty((0, 0)), np.empty(0, dtype=np.int32),
            np.empty(0, dtype=bool), [], np.empty(0, dtype=np.int32), np.empty(0, dtype=np.int32),
        )
    sess_names = sorted({e["sess"] for e in events})
    sess_to_id = {s: i for i, s in enumerate(sess_names)}
    grades = [e["sg"] for e in events]
    phases = [e["phase"] for e in events]
    keys = [e["key"] for e in events]
    rows = [
        _ctx_row(
            bool(e["prev_same"]), bool(e["is_5v5"]), e["t_kind"], float(e["t_pow"]),
            bool(e["t_flt"]), e["pk_raw"], float(e["prev_pow"]), bool(e["is_vbr"]),
            bool(e["has_snap"]), e["phase"],
        )
        for e in events
    ]
    has_snap = np.array([bool(e["has_snap"]) for e in events], dtype=bool)
    y_won = np.array([float(e["won"]) for e in events], dtype=np.float64)
    folds = np.array([int(e["fold"]) for e in events], dtype=np.int32)
    r_idxs = np.array([int(e["ri"]) for e in events], dtype=np.int32)
    sess_ids = np.array([sess_to_id[e["sess"]] for e in events], dtype=np.int32)

    oa_2t_args: dict[str, Any] | None = None
    idx_2t = [j for j, g in enumerate(grades) if g in SETTER_2T_GRADES]
    if idx_2t and (rallies is not None or "opp_keys" in events[idx_2t[0]]):
        opp_2t_rows: list[list[str]] = []
        cpu_2t = np.empty(len(idx_2t), dtype=np.float64)
        for pos_j, j in enumerate(idx_2t):
            ev = events[j]
            if "opp_keys" in ev:
                opp_2t_rows.append(list(ev["opp_keys"]))
                cpu_2t[pos_j] = float(ev.get("opp_cpu_frac", 0.0))
            else:
                hum, cf = _dict_opp_info(rallies[int(ev["ri"])], int(ev["side"]))
                opp_2t_rows.append(hum)
                cpu_2t[pos_j] = cf
        set_keys_2t = [keys[j] for j in idx_2t]
        set_list = sorted(set(set_keys_2t))
        set_k2i = {k: i for i, k in enumerate(set_list)}
        opp_set = {k for row in opp_2t_rows for k in row}

        has_spk = bool(spk_up is not None and rallies is not None and sess_fold is not None and len(spk_up.get("ev_keys") or []) > 0)
        spk_opp_rows: list[list[str]] = []
        spk_cpu = np.empty(0, dtype=np.float64)
        spk_folds = np.empty(0, dtype=np.int32)
        spk_list: list[str] | None = None
        spk_k2i: dict[str, int] = {}
        if has_spk:
            spk_ri = spk_up["ev_ri"]
            spk_ci_rel = spk_up["ev_ci_rel"]
            n_sp = len(spk_up["ev_keys"])
            spk_cpu = np.empty(n_sp, dtype=np.float64)
            spk_folds = np.empty(n_sp, dtype=np.int32)
            for s_i in range(n_sp):
                r = rallies[int(spk_ri[s_i])]
                side_s = int(r["contacts"][int(spk_ci_rel[s_i])]["side"])
                hum, cf = _dict_opp_info(r, side_s)
                spk_opp_rows.append(hum)
                spk_cpu[s_i] = cf
                spk_folds[s_i] = int(sess_fold[r["session"]])
            spk_list = sorted(set(spk_up["ev_keys"]))
            spk_k2i = {k: i for i, k in enumerate(spk_list)}
            opp_set.update(k for row in spk_opp_rows for k in row)

        opp_list = sorted(opp_set)
        opp_k2i = {k: i for i, k in enumerate(opp_list)}

        def _pack_opp_rows(rows_k: list[list[str]]) -> np.ndarray:
            w = max((len(r) for r in rows_k), default=0)
            mat = np.full((len(rows_k), max(1, w)), -1, dtype=np.int32)
            for r_i, rk in enumerate(rows_k):
                for c_i, ok in enumerate(rk):
                    mat[r_i, c_i] = opp_k2i[ok]
            return mat

        oa_2t_args = {
            "set_list": set_list,
            "set_idx_2t": np.fromiter((set_k2i[k] for k in set_keys_2t), dtype=np.int32, count=len(idx_2t)),
            "folds_2t": folds[idx_2t],
            "is_5v5_2t": np.array([bool(events[j]["is_5v5"]) for j in idx_2t], dtype=bool),
            "opp_list": opp_list,
            "opp_pad_2t": _pack_opp_rows(opp_2t_rows),
            "cpu_frac_2t": cpu_2t,
            "warm_weights": warm_weights,
            "weights_out": weights_out,
        }
        if has_spk and spk_list is not None:
            oa_2t_args.update({
                "spk_list": spk_list,
                "spk_idx": np.fromiter((spk_k2i[k] for k in spk_up["ev_keys"]), dtype=np.int32, count=len(spk_up["ev_keys"])),
                "spk_res": spk_up["r_vatt_coh"],
                "spk_folds": spk_folds,
                "spk_opp_pad": _pack_opp_rows(spk_opp_rows),
                "spk_cpu_frac": spk_cpu,
            })

    return _fit_oof_setter_deltas(
        grades, phases, y_won, np.asarray(rows, dtype=np.float64), folds, has_snap,
        keys, r_idxs, sess_ids, check_invariants=check_invariants, oa_2t_args=oa_2t_args,
    )


def apply_setter_dict_deltas(
    set_mod_res: dict[str, Any],
    set_dict_meta: list[tuple[str, int, int, float, bool, bool, bool]],
    set_acc: dict[str, dict[str, Any]],
    set_sh: dict[str, list[Any]],
    set_arch_buf,
    rally_role_deltas: dict[tuple[int, int], tuple[str, float]],
) -> tuple[float, float, int]:
    """Populate dict-path setter accumulators and split-half map from threat-aware deltas."""
    s_deltas = set_mod_res["delta"]
    set_arch_buf._delta = [float(x) for x in s_deltas]
    set_sum_d = set_sum_d2 = 0.0
    for j, (k, r_idx, i, legacy_d, is_rec, is_dump, is_odd_r) in enumerate(set_dict_meta):
        d = float(s_deltas[j])
        rally_role_deltas[(r_idx, i)] = ("set", d)
        sa = set_acc[k]
        sa["sum_delta"] += d
        if is_rec:
            sa["rec_d"] += d
            sa["rec_n"] += 1
        if is_dump:
            sa["dump_delta"] += d
        set_sum_d += d
        set_sum_d2 += d * d
        ssh = set_sh.get(k)
        if ssh is None:
            ssh = [0, 0.0, 0.0, 0.0, 0, 0.0, 0.0, 0.0]
            set_sh[k] = ssh
        b4 = 4 if is_odd_r else 0
        ssh[b4] += 1
        ssh[b4 + 1] += d
        ssh[b4 + 2] += legacy_d
        ssh[b4 + 3] += float(set_arch_buf._label[j])
    return set_sum_d, set_sum_d2, len(set_dict_meta)

