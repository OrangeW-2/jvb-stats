"""Threat-aware contact setter baseline and timing hygiene helpers.

Pure Python + NumPy + ``fast_ml`` only (no scipy/sklearn). Strictly uses
base-game PBP / `.vbr` fields with explicit ``has_snap`` cohort flags and
never fills missing coordinates or timestamps with 0.0.
"""

from __future__ import annotations

from collections import Counter, defaultdict
import math
from typing import Any

import numpy as np

import fast_ml
import pbp_arrays as pa

N_FOLDS = 5
MIN_TEMPO_S = 0.08
MAX_TEMPO_S = 2.50
MIN_TPASS_S = 0.05

SETTER_CTX_RIDGE_ALPHA = 50.0
SETTER_GRADE_PRIOR_M = 15.0
SETTER_PHASE_PRIOR_M = 40.0

FIXED_SG: dict[str, float] = {
    "S_err": 0.0,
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


def _fit_oof_setter_deltas(
    grades: list[str],
    phases: list[str],
    y_won: np.ndarray,
    x_ctx: np.ndarray,
    folds: np.ndarray,
    has_snap: np.ndarray,
    keys: list[str],
    r_idxs: np.ndarray,
    sess_ids: np.ndarray,
    check_invariants: bool = False,
) -> dict[str, Any]:
    n = len(grades)
    if n == 0:
        return {
            "v_new": np.empty(0, dtype=np.float64),
            "e_ctx": np.empty(0, dtype=np.float64),
            "delta": np.empty(0, dtype=np.float64),
            "has_snap": np.empty(0, dtype=bool),
            "centering": {"all": 0.0, "coord": 0.0, "no_coord": 0.0},
            "sh_ev": None,
            "sh_ses": None,
        }

    # 1. 5-fold session-OOF phase-stratified refined setter grade values
    v_new = np.zeros(n, dtype=np.float64)
    for f in range(N_FOLDS):
        va = folds == f
        if not va.any():
            continue
        tr = ~va
        if not tr.any():
            tr = np.ones(n, dtype=bool)
        g_cnt: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0])
        gp_cnt: dict[tuple[str, str], list[float]] = defaultdict(lambda: [0.0, 0.0])
        for idx in np.flatnonzero(tr).tolist():
            g, ph, wv = grades[idx], phases[idx], float(y_won[idx])
            gc = g_cnt[g]
            gc[0] += wv; gc[1] += 1.0
            gpc = gp_cnt[(g, ph)]
            gpc[0] += wv; gpc[1] += 1.0
        vg = dict(FIXED_SG)
        for g, (ws, ns) in g_cnt.items():
            if g not in vg:
                vg[g] = (ws + SETTER_GRADE_PRIOR_M * 0.5) / (ns + SETTER_GRADE_PRIOR_M)
        vgp: dict[tuple[str, str], float] = {}
        for g in set(g_cnt) | set(FIXED_SG):
            for ph in PHASES:
                if g in FIXED_SG:
                    vgp[(g, ph)] = FIXED_SG[g]
                else:
                    ws, ns = gp_cnt.get((g, ph), (0.0, 0.0))
                    vgp[(g, ph)] = (ws + SETTER_PHASE_PRIOR_M * vg[g]) / (ns + SETTER_PHASE_PRIOR_M)
        for idx in np.flatnonzero(va).tolist():
            v_new[idx] = vgp.get((grades[idx], phases[idx]), vg.get(grades[idx], 0.5))

    # 2. Threat-aware contact expectation via 5-fold session-OOF Ridge (pure NumPy)
    e_ctx = np.zeros(n, dtype=np.float64)
    for f in range(N_FOLDS):
        va = folds == f
        if not va.any():
            continue
        tr = ~va
        if not tr.any():
            tr = np.ones(n, dtype=bool)
        mu = x_ctx[tr].mean(axis=0)
        sd = np.maximum(x_ctx[tr].std(axis=0), 1e-4)
        x_tr = (x_ctx[tr] - mu) / sd
        x_va = (x_ctx[va] - mu) / sd
        w_r, b_r = fast_ml.ridge_solve_dense(x_tr, v_new[tr], SETTER_CTX_RIDGE_ALPHA, fit_intercept=True)
        e_ctx[va] = x_va @ w_r + b_r

    delta = v_new - e_ctx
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
            assert abs(centering["coord"]) < 0.35, f"Setter coord OOF drift too high: {centering}"
        if (~has_snap).any():
            assert abs(centering["no_coord"]) < 0.35, f"Setter no-coord OOF drift too high: {centering}"

    ev_even = (r_idxs & 1) == 0
    se_d: dict[str, float] = defaultdict(float)
    so_d: dict[str, float] = defaultdict(float)
    ne_d: Counter[str] = Counter()
    no_d: Counter[str] = Counter()
    for i in range(n):
        if ev_even[i]:
            se_d[keys[i]] += float(delta[i]); ne_d[keys[i]] += 1
        else:
            so_d[keys[i]] += float(delta[i]); no_d[keys[i]] += 1
    sh_ev = _sh_from_maps(
        {k: se_d[k] / ne_d[k] for k in ne_d}, ne_d,
        {k: so_d[k] / no_d[k] for k in no_d}, no_d, 15,
    )

    p_s: dict[str, set[int]] = defaultdict(set)
    for k, si in zip(keys, sess_ids.tolist()):
        p_s[k].add(si)
    p_sp = {k: {si: idx & 1 for idx, si in enumerate(sorted(ss))} for k, ss in p_s.items()}
    sse_d: dict[str, float] = defaultdict(float)
    sso_d: dict[str, float] = defaultdict(float)
    nse_d: Counter[str] = Counter()
    nso_d: Counter[str] = Counter()
    for i, si in enumerate(sess_ids.tolist()):
        k = keys[i]
        if p_sp[k][si] == 0:
            sse_d[k] += float(delta[i]); nse_d[k] += 1
        else:
            sso_d[k] += float(delta[i]); nso_d[k] += 1
    sh_ses = _sh_from_maps(
        {k: sse_d[k] / nse_d[k] for k in nse_d}, nse_d,
        {k: sso_d[k] / nso_d[k] for k in nso_d}, nso_d, 15,
    )

    return {
        "v_new": v_new,
        "e_ctx": e_ctx,
        "delta": delta,
        "has_snap": has_snap,
        "centering": centering,
        "sh_ev": sh_ev,
        "sh_ses": sh_ses,
    }


def compute_setter_deltas_packed(
    p,
    idx_s: np.ndarray,
    c_fold: np.ndarray,
    check_invariants: bool = False,
) -> dict[str, Any]:
    """Compute threat-aware OOF contact setter deltas for packed setter indices ``idx_s``."""
    idx_s = np.asarray(idx_s, dtype=np.int64)
    n = idx_s.size
    if n == 0:
        return _fit_oof_setter_deltas(
            [], [], np.empty(0), np.empty((0, 0)), np.empty(0, dtype=np.int32),
            np.empty(0, dtype=bool), [], np.empty(0, dtype=np.int32), np.empty(0, dtype=np.int32),
        )
    r_has_snap = np.array([bool(r.get("_snaps") and r.get("_slot_map")) for r in p.rallies], dtype=bool)
    sg_names = pa.SG_NAMES
    kinds = p.kinds
    grades: list[str] = []
    phases: list[str] = []
    keys: list[str] = []
    rows: list[list[float]] = []
    has_snap = np.zeros(n, dtype=bool)
    y_won = np.empty(n, dtype=np.float64)
    folds = np.empty(n, dtype=np.int32)
    r_idxs = np.empty(n, dtype=np.int32)
    sess_ids = np.empty(n, dtype=np.int32)

    for j, ci in enumerate(idx_s.tolist()):
        ri = int(p.c_rally[ci])
        pos = int(p.c_pos[ci])
        side = int(p.c_side[ci])
        sg = sg_names[int(p.c_sg[ci])]
        ph = rally_phase(int(p.c_net_cross[ci]))
        is_vbr = bool(p.r_is_vbr[ri])
        is_5v5 = bool(p.r_is_5v5[ri])
        hs = bool(r_has_snap[ri])
        prev_same = (pos > 0) and (int(p.c_prev_side[ci]) == side)
        pk_id = int(p.c_prev_kind[ci]) if pos > 0 else -1
        pk_raw = kinds[pk_id] if pk_id >= 0 else "none"
        prev_pow = float(p.c_prev_pow[ci]) if pos > 0 else 0.0
        if not math.isfinite(prev_pow):
            prev_pow = 0.0
        if pos > 1 and int(p.c_side[ci - 2]) != side:
            tk_id = int(p.c_kind[ci - 2])
            t_kind = kinds[tk_id] if tk_id >= 0 else "none"
            t_pow = float(p.c_pow[ci - 2])
            if not math.isfinite(t_pow):
                t_pow = 0.0
            t_flt = bool(p.c_is_flt[ci - 2])
        else:
            t_kind, t_pow, t_flt = "none", 0.0, False
        grades.append(sg)
        phases.append(ph)
        keys.append(p.pid_keys[int(p.c_pid[ci])])
        rows.append(_ctx_row(prev_same, is_5v5, t_kind, t_pow, t_flt, pk_raw, prev_pow, is_vbr, hs, ph))
        has_snap[j] = hs
        y_won[j] = float(p.c_won[ci])
        folds[j] = int(c_fold[ci])
        r_idxs[j] = ri
        sess_ids[j] = int(p.r_sess[ri])

    return _fit_oof_setter_deltas(
        grades, phases, y_won, np.asarray(rows, dtype=np.float64), folds, has_snap,
        keys, r_idxs, sess_ids, check_invariants=check_invariants,
    )


def compute_setter_deltas_dict(
    events: list[dict[str, Any]],
    check_invariants: bool = False,
) -> dict[str, Any]:
    """Compute threat-aware OOF contact setter deltas for dict-path setter events."""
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
    return _fit_oof_setter_deltas(
        grades, phases, y_won, np.asarray(rows, dtype=np.float64), folds, has_snap,
        keys, r_idxs, sess_ids, check_invariants=check_invariants,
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

