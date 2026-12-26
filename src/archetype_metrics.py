"""Latent-archetype empirical-Bayes role ratings.

The archetype prior uses only pre-event style. It clusters players on
contact-context/style means, then shrinks each player's blended event value
toward the event-weighted prior mean of that player's archetype.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import math
from typing import Any

import numpy as np

import fast_ml

ARCH_K = {"spiker": 5, "setter": 2}
ARCH_MIN_STYLE = 10.0
ARCH_MIN_PARITY = 15

ARCH_NUM = [
    "c_power", "c_is_float", "c_touch_no", "c_net_cross", "c_prior_same",
    "c_prior_opp", "c_i", "c_prev_power", "c_prev_float", "c_prev_same_side",
    "c_prev2_power", "c_prev2_float", "c_prev2_same_side", "c_prev_touch_no",
    "c_set_power", "is_5v5",
]
ARCH_CAT = ["c_prev_kind", "c_phase", "c_kind"]


def _cap_touch(kind: str, touch_no: int) -> int:
    if kind == "block":
        return 0
    if kind == "serve":
        return 1
    return min(max(int(touch_no), 1), 3)


def _style_tuple(
    cs: list[dict[str, Any]],
    i: int,
    is_rec: bool | int,
    is_5v5: bool | int,
    net_cross: int | None = None,
    prior_same: int | None = None,
    prior_opp: int | None = None,
    need_extra: bool = True,
) -> tuple[tuple[float, ...], tuple[str, str, str], str, float]:
    """Extract numeric and categorical pre-event style tuples at contact i."""
    c = cs[i]
    ck = c["kind"]
    side = int(c["side"])
    if net_cross is None or prior_same is None or prior_opp is None:
        nc = ps = po = 0
        prev_side = None
        for j in range(i + 1):
            s = int(cs[j]["side"])
            if prev_side is not None and s != prev_side:
                nc += 1
            prev_side = s
            if j < i:
                if s == side:
                    ps += 1
                else:
                    po += 1
        net_cross, prior_same, prior_opp = nc, ps, po
    phase = "sr" if net_cross <= 1 else ("t1" if net_cross == 2 else ("t2" if net_cross == 3 else "ext"))
    pc = cs[i - 1] if i > 0 else None
    pc2 = cs[i - 2] if i > 1 else None
    pass_kind = "none"
    pass_power = 0.0
    j_start = i - 3 if i > 3 else 0
    for j in range(j_start, i):
        cj = cs[j]
        if cj["side"] == side:
            if need_extra:
                pass_kind = cj["kind"]
            pass_power = float(cj.get("power") or 0.0)
            break
    if pc is not None:
        pk_kind = pc["kind"]
        pk_pow = float(pc.get("power") or 0.0)
        pk_flt = 1.0 if pc.get("is_float") else 0.0
        pk_same = 1.0 if pc["side"] == side else 0.0
        if pk_kind == "block":
            pk_cap = 0.0
        elif pk_kind == "serve":
            pk_cap = 1.0
        else:
            tn = int(pc["touch_no"])
            pk_cap = 1.0 if tn < 1 else (3.0 if tn > 3 else float(tn))
        if pk_kind == "set" and pk_same:
            set_power = pk_pow
            set_power_num = pk_pow if math.isfinite(pk_pow) else 0.0
        else:
            set_power = float("nan")
            set_power_num = 0.0
    else:
        pk_kind, pk_pow, pk_flt, pk_same, pk_cap = "none", 0.0, 0.0, 0.0, 0.0
        set_power, set_power_num = float("nan"), 0.0
    if ck == "block":
        c_cap = 0.0
    elif ck == "serve":
        c_cap = 1.0
    else:
        tn = int(c["touch_no"])
        c_cap = 1.0 if tn < 1 else (3.0 if tn > 3 else float(tn))
    num_vals = (
        float(c.get("power") or 0.0),
        1.0 if c.get("is_float") else 0.0,
        c_cap,
        float(net_cross),
        float(prior_same),
        float(prior_opp),
        float(i),
        pk_pow,
        pk_flt,
        pk_same,
        float(pc2.get("power") or 0.0) if pc2 else 0.0,
        (1.0 if pc2.get("is_float") else 0.0) if pc2 else 0.0,
        (1.0 if pc2["side"] == side else 0.0) if pc2 else 0.0,
        pk_cap,
        set_power_num,
        1.0 if is_5v5 else 0.0,
    )
    return num_vals, (pk_kind, phase, ck), pass_kind, set_power


def style_features(
    cs: list[dict[str, Any]],
    i: int,
    is_rec: bool | int,
    is_5v5: bool | int,
    net_cross: int | None = None,
    prior_same: int | None = None,
    prior_opp: int | None = None,
) -> dict[str, Any]:
    """Return the pre-event style fields available at contact i."""
    num_vals, (prev_kind, phase, kind), pass_kind, set_power = _style_tuple(
        cs, i, is_rec, is_5v5, net_cross=net_cross, prior_same=prior_same, prior_opp=prior_opp
    )
    return {
        "c_power": num_vals[0],
        "c_is_float": num_vals[1],
        "c_touch_no": num_vals[2],
        "c_net_cross": num_vals[3],
        "c_prior_same": num_vals[4],
        "c_prior_opp": num_vals[5],
        "c_i": num_vals[6],
        "c_prev_kind": prev_kind,
        "c_prev_power": num_vals[7],
        "c_prev_float": num_vals[8],
        "c_prev_same_side": num_vals[9],
        "c_prev2_power": num_vals[10],
        "c_prev2_float": num_vals[11],
        "c_prev2_same_side": num_vals[12],
        "c_prev_touch_no": num_vals[13],
        "c_pass_kind": pass_kind,
        "c_set_power": set_power,
        "c_phase": phase,
        "c_kind": kind,
        "is_5v5": num_vals[15],
    }


@dataclass
class _PackedEvents:
    unique_keys: list[str]
    codes: np.ndarray
    r_idx: np.ndarray
    delta: np.ndarray
    label: np.ndarray
    num_mat: np.ndarray
    cat_codes: np.ndarray
    cat_n_levels: list[int]


class StyleEventBuffer:
    """Compact array-backed buffer for archetype events avoiding per-event dict overhead."""

    def __init__(self) -> None:
        self._keys: list[str] = []
        self._r_idx: list[int] = []
        self._delta: list[float] = []
        self._label: list[float] = []
        self._num_rows: list[tuple[float, ...]] = []
        self._cat_rows: list[tuple[str, str, str]] = []
        self._packed: _PackedEvents | None = None

    def add(
        self,
        key: str,
        r_idx: int,
        delta: float,
        label: float,
        cs: list[dict[str, Any]],
        i: int,
        is_rec: bool | int,
        is_5v5: bool | int,
        net_cross: int | None = None,
        prior_same: int | None = None,
        prior_opp: int | None = None,
    ) -> None:
        num_vals, cat_vals, _, _ = _style_tuple(
            cs, i, is_rec, is_5v5, net_cross=net_cross, prior_same=prior_same, prior_opp=prior_opp, need_extra=False
        )
        self._keys.append(key)
        self._r_idx.append(r_idx)
        self._delta.append(delta)
        self._label.append(label)
        self._num_rows.append(num_vals)
        self._cat_rows.append(cat_vals)
        self._packed = None

    def pack(self) -> _PackedEvents:
        if self._packed is not None:
            return self._packed
        if not self._keys:
            self._packed = _PackedEvents(
                [], np.zeros(0, dtype=np.int32), np.zeros(0, dtype=np.int32),
                np.zeros(0, dtype=np.float64), np.zeros(0, dtype=np.float64),
                np.zeros((0, len(ARCH_NUM)), dtype=np.float64),
                np.zeros((0, len(ARCH_CAT)), dtype=np.int32), [],
            )
            return self._packed
        unique_keys = sorted(set(self._keys))
        key_to_i = {pk: i for i, pk in enumerate(unique_keys)}
        codes = np.array([key_to_i[pk] for pk in self._keys], dtype=np.int32)
        num_mat = np.asarray(self._num_rows, dtype=np.float64)
        np.nan_to_num(num_mat, copy=False, nan=0.0, posinf=0.0, neginf=0.0)
        cat_codes = np.empty((len(self._keys), len(ARCH_CAT)), dtype=np.int32)
        cat_n_levels: list[int] = []
        for col_i in range(len(ARCH_CAT)):
            col_vals = [row[col_i] for row in self._cat_rows]
            levels = sorted(set(col_vals))
            lmap = {v: idx for idx, v in enumerate(levels)}
            cat_codes[:, col_i] = [lmap[v] for v in col_vals]
            cat_n_levels.append(len(levels))
        self._packed = _PackedEvents(
            unique_keys, codes,
            np.asarray(self._r_idx, dtype=np.int32),
            np.asarray(self._delta, dtype=np.float64),
            np.asarray(self._label, dtype=np.float64),
            num_mat, cat_codes, cat_n_levels,
        )
        return self._packed


def _pack_dict_events(events: list[dict[str, Any]]) -> _PackedEvents:
    if not events:
        return _PackedEvents(
            [], np.zeros(0, dtype=np.int32), np.zeros(0, dtype=np.int32),
            np.zeros(0, dtype=np.float64), np.zeros(0, dtype=np.float64),
            np.zeros((0, 0), dtype=np.float64), np.zeros((0, 0), dtype=np.int32), [],
        )
    keys = [str(e["key"]) for e in events]
    unique_keys = sorted(set(keys))
    key_to_i = {pk: i for i, pk in enumerate(unique_keys)}
    codes = np.array([key_to_i[pk] for pk in keys], dtype=np.int32)
    first = events[0]
    num_cols = [c for c in ARCH_NUM if c in first]
    cat_cols = [c for c in ARCH_CAT if c in first]
    num_mat = np.zeros((len(events), len(num_cols)), dtype=np.float64)
    for j, c in enumerate(num_cols):
        col_vals = []
        for e in events:
            try:
                v = float(e.get(c, 0.0))
            except (TypeError, ValueError):
                v = 0.0
            col_vals.append(v if math.isfinite(v) else 0.0)
        num_mat[:, j] = col_vals
    cat_codes = np.empty((len(events), len(cat_cols)), dtype=np.int32)
    cat_n_levels: list[int] = []
    for j, c in enumerate(cat_cols):
        col_vals = [str(e.get(c, "none")) for e in events]
        levels = sorted(set(col_vals))
        lmap = {v: idx for idx, v in enumerate(levels)}
        cat_codes[:, j] = [lmap[v] for v in col_vals]
        cat_n_levels.append(len(levels))
    return _PackedEvents(
        unique_keys, codes,
        np.array([int(e["r_idx"]) for e in events], dtype=np.int32),
        np.array([float(e["delta"]) for e in events], dtype=np.float64),
        np.array([float(e["label"]) for e in events], dtype=np.float64),
        num_mat, cat_codes, cat_n_levels,
    )


def _as_packed(events: list[dict[str, Any]] | StyleEventBuffer | _PackedEvents) -> _PackedEvents:
    if isinstance(events, _PackedEvents):
        return events
    return events.pack() if isinstance(events, StyleEventBuffer) else _pack_dict_events(events)


def _variance_components_from_codes(
    codes: np.ndarray,
    n_players: int,
    q: np.ndarray,
    n_p: np.ndarray,
    means: np.ndarray,
) -> tuple[float, float]:
    n_events = len(q)
    if n_players < 2 or n_events <= n_players:
        return 0.0, float(np.var(q))
    grand = float(q.mean())
    ssb = float(((means - grand) ** 2 * n_p).sum())
    ssw = float(((q - means[codes]) ** 2).sum())
    msb = ssb / max(1, n_players - 1)
    msw = ssw / max(1, n_events - n_players)
    n0 = (n_events - (n_p ** 2).sum() / n_events) / max(1, n_players - 1)
    tau2 = max(0.0, (msb - msw) / max(n0, 1e-9))
    return tau2, msw


def _style_profile_packed(
    packed: _PackedEvents,
    mask: np.ndarray | None,
    codes_sub: np.ndarray,
    n_players: int,
) -> np.ndarray:
    num_sub = packed.num_mat if mask is None else packed.num_mat[mask]
    cat_sub = packed.cat_codes if mask is None else packed.cat_codes[mask]
    n_ev = len(codes_sub)
    if n_ev == 0:
        return np.zeros((0, 0), dtype=float)
    counts = np.bincount(codes_sub, minlength=n_players).astype(float)
    counts[counts == 0.0] = 1.0
    parts = []
    if num_sub.shape[1]:
        num_mean = np.empty((n_players, num_sub.shape[1]), dtype=float)
        for j in range(num_sub.shape[1]):
            num_mean[:, j] = np.bincount(codes_sub, weights=num_sub[:, j], minlength=n_players) / counts
        parts.append(num_mean)
    for c_idx, n_lvl in enumerate(packed.cat_n_levels):
        col = cat_sub[:, c_idx]
        present = np.bincount(col, minlength=n_lvl) > 0
        if present.any():
            cnt = np.bincount(codes_sub * n_lvl + col, minlength=n_players * n_lvl).reshape(n_players, n_lvl)[:, present]
            parts.append(cnt / counts[:, None])
    return np.hstack(parts) if parts else np.zeros((n_players, 0), dtype=float)


def _fit_packed(
    packed: _PackedEvents,
    role: str,
    k: int | None = None,
    min_style: float = ARCH_MIN_STYLE,
    mask: np.ndarray | None = None,
) -> dict[str, Any]:
    k_use = int(ARCH_K[role] if k is None else k)
    if mask is None:
        n_ev = len(packed.codes)
        if n_ev == 0:
            return {
                "ratings": {}, "se": {}, "lambdas": {}, "clusters": {}, "raw": {},
                "k": k_use, "tau2": 0.0, "sig2": 0.0, "grand": 0.0,
            }
        codes = packed.codes
        unique_keys = packed.unique_keys
        d = packed.delta
        lab = packed.label
    else:
        if not mask.any():
            return {
                "ratings": {}, "se": {}, "lambdas": {}, "clusters": {}, "raw": {},
                "k": k_use, "tau2": 0.0, "sig2": 0.0, "grand": 0.0,
            }
        codes_raw = packed.codes[mask]
        active = np.flatnonzero(np.bincount(codes_raw, minlength=len(packed.unique_keys)) > 0)
        remap = np.empty(len(packed.unique_keys), dtype=np.int32)
        remap[active] = np.arange(len(active), dtype=np.int32)
        codes = remap[codes_raw]
        unique_keys = [packed.unique_keys[i] for i in active]
        d = packed.delta[mask]
        lab = packed.label[mask]

    n_players = len(unique_keys)
    # Setters use pure contact delta with ANOVA EB shrinkage (no raw Att% leak, no K=2 clustering).
    if role == "setter":
        q = d
    else:
        sd_d = float(np.std(d))
        sd_l = float(np.std(lab))
        q = 0.5 * d / (sd_d if sd_d > 1e-12 else 1.0) + 0.5 * lab / (sd_l if sd_l > 1e-12 else 1.0)
    n_p = np.bincount(codes, minlength=n_players).astype(float)
    sum_q = np.bincount(codes, weights=q, minlength=n_players)
    mean_q = sum_q / np.maximum(n_p, 1.0)
    tau2, sig2 = _variance_components_from_codes(codes, n_players, q, n_p, mean_q)
    grand = float(np.mean(q))
    ratings: dict[str, float] = {}
    lambdas: dict[str, float] = {}
    se: dict[str, float] = {}
    clusters: dict[str, int] = {}
    raw = {pk: float(mean_q[i]) for i, pk in enumerate(unique_keys)}
    has_var = sig2 > 0.0 and tau2 > 0.0
    for i, pk in enumerate(unique_keys):
        n = float(n_p[i])
        lam = (n * tau2) / (n * tau2 + sig2) if has_var else 0.0
        ratings[pk] = grand + (float(mean_q[i]) - grand) * lam
        lambdas[pk] = lam
        var = (tau2 * sig2) / (sig2 + n * tau2) if (has_var and sig2 + n * tau2 > 0.0) else 0.0
        se[pk] = float(np.sqrt(max(0.0, var)))
        clusters[pk] = -1
    if not has_var or role == "setter":
        return {"ratings": ratings, "se": se, "lambdas": lambdas, "clusters": clusters, "raw": raw,
                "k": 1 if role == "setter" else k_use, "tau2": tau2, "sig2": sig2, "grand": grand}
    prof = _style_profile_packed(packed, mask, codes, n_players)
    eligible = [i for i in range(n_players) if n_p[i] >= min_style]
    if len(eligible) >= max(3, k_use + 1):
        p = prof[eligible].astype(float)
        mu = p.mean(axis=0)
        sd = p.std(axis=0)
        sd[sd < 1e-9] = 1.0
        n_clusters = max(2, min(k_use, len(eligible)))
        labels = fast_ml.kmeans_fit((p - mu) / sd, n_clusters, seed=0, n_init=10)
        groups: dict[int, list[int]] = defaultdict(list)
        for local_i, lab_i in enumerate(labels):
            groups[int(lab_i)].append(int(eligible[local_i]))
        for cid, member_idx in groups.items():
            n_grp = float(n_p[member_idx].sum())
            if n_grp <= 0.0:
                continue
            prior = float(sum_q[member_idx].sum() / n_grp)
            for i in member_idx:
                pk = unique_keys[i]
                n = float(n_p[i])
                lam = (n * tau2) / (n * tau2 + sig2)
                ratings[pk] = prior + (float(mean_q[i]) - prior) * lam
                lambdas[pk] = lam
                clusters[pk] = int(cid)
    return {"ratings": ratings, "se": se, "lambdas": lambdas, "clusters": clusters, "raw": raw,
            "k": k_use, "tau2": tau2, "sig2": sig2, "grand": grand}


def fit_archetype(
    events: list[dict[str, Any]] | StyleEventBuffer,
    role: str,
    k: int | None = None,
    min_style: float = ARCH_MIN_STYLE,
) -> dict[str, Any]:
    """Fit blended-event archetype EB on event rows or StyleEventBuffer."""
    return _fit_packed(_as_packed(events), role, k=k, min_style=min_style)


def split_half_reliability(
    events: list[dict[str, Any]] | StyleEventBuffer,
    role: str,
    k: int | None = None,
) -> tuple[float, float, int] | None:
    """Event-parity split-half of the full archetype-EB refit."""
    packed = _as_packed(events)
    if len(packed.codes) == 0:
        return None
    even_m = (packed.r_idx % 2) == 0
    odd_m = ~even_m
    if not even_m.any() or not odd_m.any():
        return None
    n_tot = len(packed.unique_keys)
    ce = np.bincount(packed.codes[even_m], minlength=n_tot)
    co = np.bincount(packed.codes[odd_m], minlength=n_tot)
    keys = [pk for i, pk in enumerate(packed.unique_keys) if ce[i] >= ARCH_MIN_PARITY and co[i] >= ARCH_MIN_PARITY]
    if len(keys) < 3:
        return None
    re = _fit_packed(packed, role, k=k, mask=even_m)
    ro = _fit_packed(packed, role, k=k, mask=odd_m)
    a = np.array([re["ratings"].get(pk, np.nan) for pk in keys], dtype=float)
    b = np.array([ro["ratings"].get(pk, np.nan) for pk in keys], dtype=float)
    m = np.isfinite(a) & np.isfinite(b)
    if m.sum() < 3 or np.std(a[m]) < 1e-12 or np.std(b[m]) < 1e-12:
        return None
    r = float(np.corrcoef(a[m], b[m])[0, 1])
    sb = 2.0 * r / (1.0 + r) if r > -1.0 else 0.0
    return round(r, 3), round(sb, 3), int(m.sum())


def scale_to_reference(
    ratings: dict[str, float],
    se: dict[str, float],
    reference: dict[str, float],
) -> tuple[dict[str, float], dict[str, float]]:
    """Affine display scaling to the legacy role scale; rank and reliability unchanged."""
    keys = [k for k in ratings if k in reference and np.isfinite(ratings[k]) and np.isfinite(reference[k])]
    if len(keys) < 3:
        return ratings, se
    a = np.array([ratings[k] for k in keys], dtype=float)
    b = np.array([reference[k] for k in keys], dtype=float)
    if np.std(a) < 1e-12 or np.std(b) < 1e-12:
        return ratings, se
    scale = float(np.std(b) / np.std(a))
    offset = float(np.mean(b) - scale * np.mean(a))
    return (
        {k: offset + scale * float(v) for k, v in ratings.items()},
        {k: scale * float(v) for k, v in se.items()},
    )


def hitter_adj_ridge_split_half(
    att_pairs: Any, alpha: float = 30.0
) -> tuple[float, float, int] | None:
    """Legacy rejected setter-hitter Ridge reliability row."""
    if isinstance(att_pairs, tuple) and len(att_pairs) == 6:
        r_idx, set_pid, hit_pid, ctx_code, epa_arr, pid_keys = att_pairs
        if r_idx.size < 40:
            return None
        even_m = (r_idx & 1) == 0
        odd_m = ~even_m
        if int(even_m.sum()) < 20 or int(odd_m.sum()) < 20:
            return None
        n_pid = len(pid_keys)
        ce = np.bincount(set_pid[even_m], minlength=n_pid)
        co = np.bincount(set_pid[odd_m], minlength=n_pid)
        ks = np.flatnonzero((ce >= 15) & (co >= 15))
        if ks.size < 3:
            return None

        def _fit_mask(m: np.ndarray) -> np.ndarray:
            sp = set_pid[m]; hp = hit_pid[m]; cc = ctx_code[m]; y = epa_arr[m] * 100.0
            n_sub = int(sp.size)
            us, s_inv = np.unique(sp, return_inverse=True)
            uh, h_inv = np.unique(hp, return_inverse=True)
            uc, c_inv = np.unique(cc, return_inverse=True)
            ns, nh, nc = us.size, uh.size, uc.size
            n_cols = ns + nh + nc
            rows = np.repeat(np.arange(n_sub, dtype=np.int32), 3)
            cols = np.empty(3 * n_sub, dtype=np.int32)
            cols[0::3] = s_inv; cols[1::3] = ns + h_inv; cols[2::3] = ns + nh + c_inv
            x = fast_ml.SparseMat(n_sub, n_cols, rows, cols, np.ones(3 * n_sub, dtype=np.float64))
            g, xty, ysum = fast_ml.build_sparse_gram(x, y)
            coef, _ = fast_ml.ridge_solve_sparse_gram(g, xty, ysum, alpha, fit_intercept=True, tol=1e-10)
            out = np.zeros(n_pid, dtype=np.float64)
            out[us] = coef[:ns]
            return out

        a = _fit_mask(even_m)[ks]
        b = _fit_mask(odd_m)[ks]
        if np.std(a) < 1e-12 or np.std(b) < 1e-12:
            return None
        r = float(np.corrcoef(a, b)[0, 1])
        sb = 2.0 * r / (1.0 + r) if r > -1.0 else 0.0
        return round(r, 3), round(sb, 3), int(ks.size)

    def fit_half(sub: list[tuple[int, str, str, tuple[Any, ...], float]]) -> dict[str, float]:
        setters = sorted({e[1] for e in sub})
        hitters = sorted({e[2] for e in sub})
        ctxs = sorted({e[3] for e in sub})
        si = {k: i for i, k in enumerate(setters)}
        hi = {k: len(setters) + i for i, k in enumerate(hitters)}
        ci = {k: len(setters) + len(hitters) + i for i, k in enumerate(ctxs)}
        n_sub = len(sub)
        n_cols = len(setters) + len(hitters) + len(ctxs)
        rows = np.repeat(np.arange(n_sub, dtype=np.int32), 3)
        cols = np.empty(3 * n_sub, dtype=np.int32)
        y = np.empty(n_sub, dtype=np.float64)
        for row, e in enumerate(sub):
            b = 3 * row
            cols[b] = si[e[1]]
            cols[b + 1] = hi[e[2]]
            cols[b + 2] = ci[e[3]]
            y[row] = e[4] * 100.0
        x = fast_ml.SparseMat(n_sub, n_cols, rows, cols, np.ones(3 * n_sub, dtype=np.float64))
        g, xty, ysum = fast_ml.build_sparse_gram(x, y)
        coef, _ = fast_ml.ridge_solve_sparse_gram(g, xty, ysum, alpha, fit_intercept=True, tol=1e-10)
        return {s: float(coef[si[s]]) for s in setters}

    even_ev = [e for e in att_pairs if e[0] % 2 == 0]
    odd_ev = [e for e in att_pairs if e[0] % 2 == 1]
    if len(even_ev) < 20 or len(odd_ev) < 20:
        return None
    ec: dict[str, int] = defaultdict(int)
    oc: dict[str, int] = defaultdict(int)
    for e in even_ev:
        ec[e[1]] += 1
    for e in odd_ev:
        oc[e[1]] += 1
    keys = [k for k in ec if ec[k] >= 15 and oc[k] >= 15]
    if len(keys) < 3:
        return None
    se = fit_half(even_ev)
    so = fit_half(odd_ev)
    a = np.array([se[k] for k in keys], dtype=np.float64)
    b = np.array([so[k] for k in keys], dtype=np.float64)
    if np.std(a) < 1e-12 or np.std(b) < 1e-12:
        return None
    r = float(np.corrcoef(a, b)[0, 1])
    sb = 2.0 * r / (1.0 + r) if r > -1.0 else 0.0
    return round(r, 3), round(sb, 3), len(keys)
