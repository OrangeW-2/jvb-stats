"""Latent-archetype empirical-Bayes role ratings.

The archetype prior uses only pre-event style. It clusters players on
contact-context/style means, then shrinks each player's blended event value
toward the event-weighted prior mean of that player's archetype.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

import numpy as np
from sklearn.cluster import KMeans
from sklearn.linear_model import Ridge

ARCH_K = {"spiker": 5, "setter": 2}
ARCH_MIN_STYLE = 10.0
ARCH_MIN_PARITY = 15

ARCH_NUM = [
    "c_power", "c_is_float", "c_touch_no", "c_net_cross", "c_prior_same",
    "c_prior_opp", "c_i", "c_prev_power", "c_prev_float", "c_prev_same_side",
    "c_prev2_power", "c_prev2_float", "c_prev2_same_side", "c_prev_touch_no",
    "c_pass_power", "c_set_power", "is_5v5", "is_rec",
]
ARCH_CAT = ["c_prev_kind", "c_phase", "c_kind"]


def _cap_touch(kind: str, touch_no: int) -> int:
    if kind == "block":
        return 0
    if kind == "serve":
        return 1
    return min(max(int(touch_no), 1), 3)


def style_features(
    cs: list[dict[str, Any]],
    i: int,
    is_rec: bool | int,
    is_5v5: bool | int,
) -> dict[str, Any]:
    """Return the pre-event style fields available at contact i."""
    c = cs[i]
    side = int(c["side"])
    net_cross = 0
    prev_side = None
    prior_same = 0
    prior_opp = 0
    for j in range(i + 1):
        s = int(cs[j]["side"])
        if prev_side is not None and s != prev_side:
            net_cross += 1
        prev_side = s
        if j < i:
            if s == side:
                prior_same += 1
            else:
                prior_opp += 1
    phase = "sr" if net_cross <= 1 else ("t1" if net_cross == 2 else ("t2" if net_cross == 3 else "ext"))
    pc = cs[i - 1] if i > 0 else None
    pc2 = cs[i - 2] if i > 1 else None
    same_prior = [cs[j] for j in range(max(0, i - 3), i) if cs[j]["side"] == side]
    pass_kind = same_prior[0]["kind"] if same_prior else "none"
    pass_power = float(same_prior[0].get("power") or 0.0) if same_prior else 0.0
    set_power = float(pc.get("power") or 0.0) if (pc and pc["kind"] == "set" and pc["side"] == side) else np.nan
    return {
        "c_power": float(c.get("power") or 0.0),
        "c_is_float": float(bool(c.get("is_float"))),
        "c_touch_no": float(_cap_touch(c["kind"], c["touch_no"])),
        "c_net_cross": float(net_cross),
        "c_prior_same": float(prior_same),
        "c_prior_opp": float(prior_opp),
        "c_i": float(i),
        "c_prev_kind": pc["kind"] if pc else "none",
        "c_prev_power": float(pc.get("power") or 0.0) if pc else 0.0,
        "c_prev_float": float(bool(pc.get("is_float"))) if pc else 0.0,
        "c_prev_same_side": float(pc["side"] == side) if pc else 0.0,
        "c_prev2_power": float(pc2.get("power") or 0.0) if pc2 else 0.0,
        "c_prev2_float": float(bool(pc2.get("is_float"))) if pc2 else 0.0,
        "c_prev2_same_side": float(pc2["side"] == side) if pc2 else 0.0,
        "c_prev_touch_no": float(_cap_touch(pc["kind"], pc["touch_no"])) if pc else 0.0,
        "c_pass_kind": pass_kind,
        "c_pass_power": pass_power,
        "c_set_power": set_power,
        "c_phase": phase,
        "c_kind": c["kind"],
        "is_5v5": float(is_5v5),
        "is_rec": float(is_rec),
    }


def _variance_components(keys: np.ndarray, values: np.ndarray) -> tuple[float, float]:
    """One-way random-effects components for player and event variance."""
    y = np.asarray(values, dtype=float)
    cats, codes = np.unique(keys, return_inverse=True)
    k_players = len(cats)
    n_events = len(y)
    if k_players < 2 or n_events <= k_players:
        return 0.0, float(np.var(y))
    n_p = np.bincount(codes).astype(float)
    grand = float(y.mean())
    means = np.bincount(codes, weights=y) / n_p
    ssb = float(((means - grand) ** 2 * n_p).sum())
    ssw = float(((y - means[codes]) ** 2).sum())
    msb = ssb / max(1, k_players - 1)
    msw = ssw / max(1, n_events - k_players)
    n0 = (n_events - (n_p ** 2).sum() / n_events) / max(1, k_players - 1)
    tau2 = max(0.0, (msb - msw) / max(n0, 1e-9))
    return tau2, msw


def _style_profile(
    events: list[dict[str, Any]],
    codes: np.ndarray,
    n_players: int,
) -> np.ndarray:
    """Player x style matrix: means of numeric fields and categorical shares."""
    if not events:
        return np.zeros((0, 0), dtype=float)
    first = events[0]
    num_cols = [c for c in ARCH_NUM if c in first]
    cat_cols = [c for c in ARCH_CAT if c in first]
    counts = np.bincount(codes, minlength=n_players).astype(float)
    counts[counts == 0.0] = 1.0
    num_sum = np.zeros((n_players, len(num_cols)), dtype=float)
    cat_maps: list[tuple[str, dict[str, int], int]] = []
    n_cat = 0
    for c in cat_cols:
        levels = sorted({str(e.get(c, "none")) for e in events})
        level_map = {v: i for i, v in enumerate(levels)}
        cat_maps.append((c, level_map, n_cat))
        n_cat += len(levels)
    cat_sum = np.zeros((n_players, n_cat), dtype=float)
    for i, e in enumerate(events):
        u = int(codes[i])
        for j, c in enumerate(num_cols):
            try:
                v = float(e.get(c, 0.0))
            except (TypeError, ValueError):
                v = 0.0
            num_sum[u, j] += v if np.isfinite(v) else 0.0
        for c, level_map, off in cat_maps:
            cat_sum[u, off + level_map[str(e.get(c, "none"))]] += 1.0
    return np.hstack([num_sum / counts[:, None], cat_sum / counts[:, None]])


def fit_archetype(
    events: list[dict[str, Any]],
    role: str,
    k: int | None = None,
    min_style: float = ARCH_MIN_STYLE,
) -> dict[str, Any]:
    """Fit blended-event archetype EB on event rows.

    Event rows carry key, r_idx, delta, label and pre-event style fields.
    """
    k_use = int(ARCH_K[role] if k is None else k)
    if not events:
        return {
            "ratings": {}, "se": {}, "lambdas": {}, "clusters": {}, "raw": {},
            "k": k_use, "tau2": 0.0, "sig2": 0.0, "grand": 0.0,
        }
    keys = [str(e["key"]) for e in events]
    unique_keys = sorted(set(keys))
    key_to_i = {pk: i for i, pk in enumerate(unique_keys)}
    codes = np.array([key_to_i[pk] for pk in keys], dtype=int)
    n_players = len(unique_keys)
    d = np.array([float(e["delta"]) for e in events], dtype=float)
    lab = np.array([float(e["label"]) for e in events], dtype=float)
    sd_d = float(np.std(d))
    sd_l = float(np.std(lab))
    q = 0.5 * d / (sd_d if sd_d > 1e-12 else 1.0) + 0.5 * lab / (sd_l if sd_l > 1e-12 else 1.0)
    tau2, sig2 = _variance_components(np.asarray(keys, dtype=object), q)
    grand = float(np.mean(q))
    n_p = np.bincount(codes, minlength=n_players).astype(float)
    mean_q = np.bincount(codes, weights=q, minlength=n_players) / np.maximum(n_p, 1.0)
    ratings: dict[str, float] = {}
    lambdas: dict[str, float] = {}
    se: dict[str, float] = {}
    clusters: dict[str, int] = {}
    raw = {pk: float(mean_q[i]) for i, pk in enumerate(unique_keys)}
    for i, pk in enumerate(unique_keys):
        n = float(n_p[i])
        if sig2 > 0.0 and tau2 > 0.0:
            lam = (n * tau2) / (n * tau2 + sig2)
        else:
            lam = 0.0
        ratings[pk] = grand + (float(mean_q[i]) - grand) * lam
        lambdas[pk] = lam
        var = (tau2 * sig2) / (sig2 + n * tau2) if (sig2 > 0.0 and tau2 > 0.0 and sig2 + n * tau2 > 0.0) else 0.0
        se[pk] = float(np.sqrt(max(0.0, var)))
        clusters[pk] = -1
    if sig2 <= 0.0 or tau2 <= 0.0:
        return {"ratings": ratings, "se": se, "lambdas": lambdas, "clusters": clusters, "raw": raw,
                "k": k_use, "tau2": tau2, "sig2": sig2, "grand": grand}
    prof = _style_profile(events, codes, n_players)
    eligible = [i for i in range(n_players) if n_p[i] >= min_style]
    if len(eligible) >= max(3, k_use + 1):
        p = prof[eligible].astype(float)
        mu = p.mean(axis=0)
        sd = p.std(axis=0)
        sd[sd < 1e-9] = 1.0
        n_clusters = max(2, min(k_use, len(eligible)))
        labels = KMeans(n_clusters=n_clusters, random_state=0, n_init=10).fit((p - mu) / sd).labels_
        groups: dict[int, list[int]] = defaultdict(list)
        for local_i, lab_i in enumerate(labels):
            groups[int(lab_i)].append(int(eligible[local_i]))
        for cid, member_idx in groups.items():
            mask = np.isin(codes, member_idx)
            if not mask.any():
                continue
            prior = float(np.mean(q[mask]))
            for i in member_idx:
                pk = unique_keys[i]
                n = float(n_p[i])
                lam = (n * tau2) / (n * tau2 + sig2)
                ratings[pk] = prior + (float(mean_q[i]) - prior) * lam
                lambdas[pk] = lam
                clusters[pk] = int(cid)
    return {"ratings": ratings, "se": se, "lambdas": lambdas, "clusters": clusters, "raw": raw,
            "k": k_use, "tau2": tau2, "sig2": sig2, "grand": grand}


def split_half_reliability(
    events: list[dict[str, Any]],
    role: str,
    k: int | None = None,
) -> tuple[float, float, int] | None:
    """Event-parity split-half of the full archetype-EB refit."""
    even = [e for e in events if int(e["r_idx"]) % 2 == 0]
    odd = [e for e in events if int(e["r_idx"]) % 2 == 1]
    if not even or not odd:
        return None
    ce: dict[str, int] = defaultdict(int)
    co: dict[str, int] = defaultdict(int)
    for e in even:
        ce[str(e["key"])] += 1
    for e in odd:
        co[str(e["key"])] += 1
    keys = sorted(set(ce) & set(co))
    keys = [pk for pk in keys if ce[pk] >= ARCH_MIN_PARITY and co[pk] >= ARCH_MIN_PARITY]
    if len(keys) < 3:
        return None
    re = fit_archetype(even, role, k)
    ro = fit_archetype(odd, role, k)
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
    att_pairs: list[tuple[int, str, str, tuple[Any, ...], float]], alpha: float = 30.0
) -> tuple[float, float, int] | None:
    """Legacy rejected setter-hitter Ridge reliability row."""
    def fit_half(sub):
        setters = sorted({e[1] for e in sub})
        hitters = sorted({e[2] for e in sub})
        ctxs = sorted({e[3] for e in sub})
        si = {k: i for i, k in enumerate(setters)}
        hi = {k: len(setters) + i for i, k in enumerate(hitters)}
        ci = {k: len(setters) + len(hitters) + i for i, k in enumerate(ctxs)}
        x = np.zeros((len(sub), len(setters) + len(hitters) + len(ctxs)), dtype=np.float64)
        y = np.zeros(len(sub), dtype=np.float64)
        for row, e in enumerate(sub):
            x[row, si[e[1]]] = 1.0
            x[row, hi[e[2]]] = 1.0
            x[row, ci[e[3]]] = 1.0
            y[row] = e[4] * 100.0
        reg = Ridge(alpha=alpha, fit_intercept=True).fit(x, y)
        return {s: float(reg.coef_[si[s]]) for s in setters}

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
