"""Compute Just Volleyball ratings and metrics (Elo, BT MMR, Box BPM, PBP Markov
EPA, Rally RAPM, VPM, V-WAR) and build a standalone, player-agnostic HTML site.
"""

from __future__ import annotations

import argparse, datetime as dt, inspect, json, math, os, pathlib, re, shutil, sys
from bisect import bisect_right
from collections import Counter, defaultdict

for _env_var in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_env_var, "1")

import numpy as np
from scipy import sparse
from scipy.linalg import cho_factor, solve_triangular
from scipy.linalg.lapack import dpotri
from scipy.optimize import minimize
from scipy.stats import pearsonr, spearmanr
from sklearn.linear_model import LogisticRegression, Ridge
from sklearn.metrics import brier_score_loss, log_loss, roc_auc_score
from sklearn.model_selection import GroupKFold

_LR_USES_ALPHA = "alpha" in inspect.signature(LogisticRegression.__init__).parameters
def _make_lr(c: float, **kw) -> LogisticRegression:
    return LogisticRegression(alpha=1.0 / c, **kw) if _LR_USES_ALPHA else LogisticRegression(C=c, **kw)

ROOT_DIR = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import ingest as ing  # noqa: E402
import role_metrics as rm  # noqa: E402
import extra_metrics as em  # noqa: E402
import gold_export as ge  # noqa: E402
import sanitize  # noqa: E402

CPU_KEY = ing.CPU_KEY
ALLOWED_MODES = {"4v4", "5v5"}
MAX_CPUS_PER_TEAM = 1
OFFENSE_KINDS = {"attack", "tip", "dump", "set", "serve"}
DEFENSE_KINDS = {"receive", "bump", "dig", "block", "carom", "shank"}
ATTACK_KINDS = {"attack", "tip", "dump"}
FAILED_RETURN_KINDS = {"bump", "carom", "dig", "shank", "receive", "block"}
SERVE_FAILED_RETURN_KINDS = {"bump", "carom", "dig", "shank", "receive", "set"}
DIRECT_ERROR_REASONS = {"ball out", "outside the antenna", "four touches", "line fault"}

BOX_STATS_8 = ["pts", "spk", "blk", "rcv", "set", "ast", "ace", "dig"]
MVP_WEIGHTS = {"pts": 3.0, "ace": 2.0, "blk": 2.0, "ast": 2.0, "dig": 2.0, "set": 1.0, "rcv": 1.0}
QUAL_MIN_RALLIES = 100
QUAL_MIN_TOUCHES = 40
BO3_21_SLOPE = 7.8984
BO3_21_RALLIES = 93.0898
RAPM_ALPHA = 40.0
SPLIT_RAPM_ALPHA = 40.0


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


def check_finite(obj, path: str = "root") -> None:
    if isinstance(obj, float):
        if not math.isfinite(obj):
            raise ValueError(f"Non-finite float at {path}: {obj}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            check_finite(v, f"{path}[{i}]")
    elif isinstance(obj, dict):
        for k, v in obj.items():
            check_finite(v, f"{path}.{k}")


def compute_elo(matches: list[ing.MatchRecord], k_factor: float = 32.0) -> dict[str, float]:
    elo: dict[str, float] = defaultdict(lambda: 1500.0)
    for m in matches:
        r_a = sum(elo[p] for p in m.team_a) / len(m.team_a)
        r_b = sum(elo[p] for p in m.team_b) / len(m.team_b)
        e_a = 1.0 / (1.0 + 10.0 ** ((r_b - r_a) / 400.0))
        s_a = 1.0 if m.winner == "A" else 0.0
        da = k_factor * (s_a - e_a)
        for p in m.team_a:
            elo[p] += da
        for p in m.team_b:
            elo[p] -= da
    return dict(elo)


def compute_bradley_terry(matches: list[ing.MatchRecord], players: list[str], lam: float = 0.5) -> tuple[dict[str, float], dict[str, float]]:
    idx = {p: i for i, p in enumerate(players)}
    n = len(players)
    m_rows, m_cols, m_vals = [], [], []
    y = np.zeros(len(matches), dtype=np.float64)
    for mi, m in enumerate(matches):
        inv_a, inv_b = 1.0 / len(m.team_a), -1.0 / len(m.team_b)
        for p in m.team_a:
            m_rows.append(mi); m_cols.append(idx[p]); m_vals.append(inv_a)
        for p in m.team_b:
            m_rows.append(mi); m_cols.append(idx[p]); m_vals.append(inv_b)
        y[mi] = 1.0 if m.winner == "A" else 0.0

    X = sparse.csr_matrix((m_vals, (m_rows, m_cols)), shape=(len(matches), n), dtype=np.float64)

    def _bt_obj(th: np.ndarray) -> tuple[float, np.ndarray]:
        lg = X @ th
        pr = 1.0 / (1.0 + np.exp(-np.clip(lg, -30.0, 30.0)))
        loss = float(np.sum(np.logaddexp(0.0, lg) - y * lg) + 0.5 * lam * np.dot(th, th))
        grad = X.T @ (pr - y) + lam * th
        return loss, grad

    res = minimize(
        _bt_obj, np.zeros(n, dtype=np.float64), method="L-BFGS-B", jac=True,
        options={"gtol": 1e-11, "ftol": 0.0, "maxiter": 200},
    )
    theta = res.x
    lg = X @ theta
    probs = 1.0 / (1.0 + np.exp(-np.clip(lg, -30.0, 30.0)))
    w = probs * (1.0 - probs)
    if 0 < len(matches) < n:
        S = (sparse.diags(np.sqrt(w)) @ X).toarray()
        B = S @ S.T
        B[np.diag_indices(len(matches))] += lam
        c_b, low_b = cho_factor(B, lower=True, check_finite=False)
        Z = solve_triangular(c_b, S, lower=low_b, check_finite=False)
        cov_diag = np.maximum(0.0, (1.0 - np.sum(Z * Z, axis=0)) / lam)
    else:
        H = (X.T @ sparse.diags(w) @ X).toarray()
        H[np.diag_indices(n)] += lam
        c, _ = cho_factor(H, lower=True, check_finite=False)
        inv_H, info = dpotri(c, lower=1, overwrite_c=1)
        assert info == 0, f"dpotri failed with info={info}"
        cov_diag = np.diag(inv_H)
    scale = 400.0 / math.log(10.0)
    raw = {p: 1500.0 + scale * float(theta[idx[p]]) for p in players}
    se_map = {p: scale * math.sqrt(max(0.0, float(cov_diag[idx[p]]))) for p in players}
    hvals = [v for p, v in raw.items() if p != CPU_KEY]
    shift = 1500.0 - (sum(hvals) / len(hvals)) if hvals else 0.0
    return {p: v + shift for p, v in raw.items()}, se_map


def compute_box_metrics(box_matches: list[dict]) -> dict:
    if len(box_matches) < 10:
        return {"weights": [], "bpm_r2": None, "player_box": {}}
    agg = defaultdict(lambda: {
        "matches": 0, "rallies": 0, "team_diff_sum": 0, "mvp": 0,
        "pts": 0, "spk": 0, "blk": 0, "rcv": 0, "set": 0, "ast": 0, "ace": 0, "dig": 0,
    })
    rows = []
    for m in box_matches:
        tr = m["total_rallies"]
        da = m["point_diff_a"]
        ta = [p for p in m["players"] if p["team"] == "A"]
        tb = [p for p in m["players"] if p["team"] == "B"]
        sa = {k: sum(p[k] for p in ta) for k in BOX_STATS_8}
        sb = {k: sum(p[k] for p in tb) for k in BOX_STATS_8}
        rows.append((da / tr, np.array([(sa[k] - sb[k]) / tr for k in BOX_STATS_8])))
        for p in m["players"]:
            d = agg[p["key"]]
            d["matches"] += 1
            d["rallies"] += tr
            d["team_diff_sum"] += da if p["team"] == "A" else -da
            d["mvp"] += p["mvp_score"]
            for s in BOX_STATS_8:
                d[s] += p[s]

    y = np.array([r[0] for r in rows], dtype=np.float64)
    X = np.vstack([r[1] for r in rows]).astype(np.float64, copy=False)
    Xa = np.column_stack([X, np.ones(len(y), dtype=np.float64)])
    XtX = Xa.T @ Xa
    pen = np.diag([1.0] * X.shape[1] + [0.0])
    ss_tot = float(np.sum((y - np.mean(y)) ** 2))
    best_rmse, best_alpha, best_r2 = 1e9, 0.1, 0.0
    for alpha in [0.001, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0, 2.0, 5.0]:
        B = np.linalg.solve(XtX + alpha * pen, Xa.T)
        y_hat = Xa @ (B @ y)
        h_diag = np.einsum("ij,ji->i", Xa, B)
        preds = y - (y - y_hat) / (1.0 - h_diag)
        rmse = float(np.sqrt(np.mean((preds - y) ** 2)))
        r2_v = float(1.0 - np.sum((preds - y) ** 2) / ss_tot) if ss_tot > 0 else 0.0
        if rmse < best_rmse:
            best_rmse, best_alpha, best_r2 = rmse, alpha, r2_v

    full = Ridge(alpha=best_alpha, fit_intercept=True).fit(X, y)
    w8 = {s: float(w) for s, w in zip(BOX_STATS_8, full.coef_)}
    scale = 3.0 / w8["pts"] if abs(w8["pts"]) > 1e-9 else 1.0
    bpm_weights = [
        [stat, float(MVP_WEIGHTS.get(stat, 0.0)), r2(w8[stat] * scale)]
        for stat in ["pts", "spk", "ast", "ace", "blk", "dig", "set", "rcv"]
    ]

    pbox = {}
    for k, d in agg.items():
        ral = d["rallies"]
        raw_bpm = 100.0 * sum(w8[s] * (d[s] / ral) for s in BOX_STATS_8)
        pbox[k] = {
            "matches": d["matches"], "rallies": ral,
            "mvp_per_r": d["mvp"] / ral,
            "margin_100": 100.0 * d["team_diff_sum"] / ral,
            "raw_bpm": raw_bpm,
            "rates": [round(100.0 * d[s] / ral, 1) for s in BOX_STATS_8],
        }
    tot_h = sum(v["rallies"] for k, v in pbox.items() if k != CPU_KEY)
    mean_bpm = (
        sum(v["raw_bpm"] * v["rallies"] for k, v in pbox.items() if k != CPU_KEY) / tot_h
        if tot_h else 0.0
    )
    for v in pbox.values():
        v["bpm8"] = v["raw_bpm"] - mean_bpm

    return {"weights": bpm_weights, "bpm_r2": r3(best_r2), "player_box": pbox}


def _fit_power_cuts(rallies: list[dict], nonterm_only: bool) -> dict[str, tuple[float, float] | None]:
    by_k: dict[str, list[float]] = defaultdict(list)
    for r in rallies:
        cs = r["contacts"]
        last = len(cs) - 1
        for i, c in enumerate(cs):
            if (nonterm_only and i == last) or (c["kind"] == "serve" and c.get("is_float")):
                continue
            by_k[c["kind"]].append(float(c.get("power", 0.0)))
    cuts: dict[str, tuple[float, float] | None] = {}
    for k, vals in by_k.items():
        if len(vals) < 30:
            cuts[k] = None
        else:
            vals.sort()
            n = len(vals)
            cuts[k] = (vals[n // 3], vals[(2 * n) // 3])
    return cuts


def _markov_key(c: dict, cuts: dict[str, tuple[float, float] | None]) -> tuple[str, int, str]:
    k = c["kind"]
    t = 0 if k == "block" else (1 if k == "serve" else min(max(int(c["touch_no"]), 1), 3))
    return k, t, _bin_power_val(k, k == "serve" and bool(c.get("is_float")), float(c.get("power", 0.0)), cuts)


def _pad_team(team: list[str], mode: str) -> list[str]:
    try:
        n = int(mode.split("v")[0])
    except Exception:
        n = len(team)
    out = list(team)
    while len(out) < n:
        out.append(CPU_KEY)
    return out


def _is_allowed_game(mode: str, team_a: list[str], team_b: list[str]) -> bool:
    if mode not in ALLOWED_MODES:
        return False
    pa = _pad_team(team_a, mode)
    pb = _pad_team(team_b, mode)
    return pa.count(CPU_KEY) <= MAX_CPUS_PER_TEAM and pb.count(CPU_KEY) <= MAX_CPUS_PER_TEAM


def _contact_role_bucket(cs: list[dict], i: int) -> str:
    c = cs[i]
    kind = c["kind"]
    if kind == "serve":
        return "serve"
    if kind == "block":
        return "block"
    if i > 0 and cs[i - 1]["side"] != c["side"]:
        return "first_contact"
    if c["touch_no"] == 2 and kind in ("set", "dump"):
        return "set"
    if kind in ("attack", "tip"):
        return "attack"
    return "other"


_ROLE_BUCKETS = ("serve", "block", "first_contact", "set", "attack", "other")
_ROLE_B_IDX = {b: i for i, b in enumerate(_ROLE_BUCKETS)}


def _bin_power_val(k: str, is_flt: bool, p: float, cuts: dict[str, tuple[float, float] | None]) -> str:
    if is_flt:
        return "float"
    q = cuts.get(k)
    if q is None:
        return "all"
    q33, q67 = q
    if q33 == q67:
        return "base" if p <= q33 else "high"
    return "low" if p <= q33 else ("mid" if p <= q67 else "high")


def _build_markov_fold_stats(r_c_info: list[list[tuple[Any, ...]]], fold_of_r: list[int] | np.ndarray, n_folds: int) -> dict[str, Any]:
    pow_f: list[dict[str, list[float]]] = [defaultdict(list) for _ in range(n_folds)]
    nt_pows: list[dict[tuple[str, int, bool, int], list[float]]] = [defaultdict(list) for _ in range(n_folds)]
    sw_f = [0] * n_folds
    sn_f = [0] * n_folds
    for ri, c_list in enumerate(r_c_info):
        f = int(fold_of_r[ri])
        sn_f[f] += 1
        sw_f[f] += c_list[0][5]
        pf, npf = pow_f[f], nt_pows[f]
        for k, t, is_flt, p, _, won, _, _, _ in c_list[:-1]:
            if not is_flt:
                pf[k].append(p)
            npf[(k, t, is_flt, won)].append(p)
    for npf in nt_pows:
        for lst in npf.values():
            lst.sort()
    return {"pow_f": pow_f, "nt_pows": nt_pows, "sw_f": sw_f, "sn_f": sn_f, "tot_sw": sum(sw_f), "tot_sn": sum(sn_f), "n_folds": n_folds}


def _fit_markov_from_stats(stats: dict[str, Any], fold: int, m_hier: tuple[float, float, float] = (5.0, 20.0, 40.0)):
    n_folds = stats["n_folds"]
    sub_f = fold if stats["tot_sn"] > stats["sn_f"][fold] else -1
    pow_parts: dict[str, list[np.ndarray]] = defaultdict(list)
    for f in range(n_folds):
        if f != sub_f:
            for k, vals in stats["pow_f"][f].items():
                if vals:
                    pow_parts[k].append(np.asarray(vals, dtype=np.float64))
    cuts: dict[str, tuple[float, float] | None] = {}
    for k, parts in pow_parts.items():
        arr = np.concatenate(parts) if len(parts) > 1 else parts[0]
        n = len(arr)
        if n < 30:
            cuts[k] = None
        else:
            part = np.partition(arr, (n // 3, (2 * n) // 3))
            cuts[k] = (float(part[n // 3]), float(part[(2 * n) // 3]))

    c_k, c_kt, c_st = defaultdict(lambda: [0, 0]), defaultdict(lambda: [0, 0]), defaultdict(lambda: [0, 0])
    for f in range(n_folds):
        if f == sub_f:
            continue
        for (k, t, is_flt, won), p_list in stats["nt_pows"][f].items():
            n = len(p_list)
            q = None if is_flt else cuts.get(k)
            if is_flt:
                bins = (("float", n),)
            elif q is None:
                bins = (("all", n),)
            else:
                q33, q67 = q
                i1 = bisect_right(p_list, q33)
                if q33 == q67:
                    bins = tuple(x for x in (("base", i1), ("high", n - i1)) if x[1])
                else:
                    i2 = bisect_right(p_list, q67)
                    bins = tuple(x for x in (("low", i1), ("mid", i2 - i1), ("high", n - i2)) if x[1])
            ck, ckt = c_k[k], c_kt[(k, t)]
            ck[0] += won * n; ck[1] += n
            ckt[0] += won * n; ckt[1] += n
            for pb, cnt in bins:
                c_st[(k, t, pb)][0] += won * cnt; c_st[(k, t, pb)][1] += cnt

    m1, m2, m3 = m_hier
    sw = stats["tot_sw"] - (stats["sw_f"][sub_f] if sub_f >= 0 else 0)
    sn = stats["tot_sn"] - (stats["sn_f"][sub_f] if sub_f >= 0 else 0)
    vk_map = {k: (kw + m1 * 0.5) / (kn + m1) for k, (kw, kn) in c_k.items()}
    vkt_map = {(k, t): (ktw + m2 * vk_map[k]) / (ktn + m2) for (k, t), (ktw, ktn) in c_kt.items()}
    state_v = {(k, t, pb): (stw + m3 * vkt_map[(k, t)]) / (stn + m3) for (k, t, pb), (stw, stn) in c_st.items()}
    return (sw / sn if sn else 0.5), cuts, state_v, vkt_map, vk_map


def compute_pbp_and_rapm(rallies: list[dict], box_res: dict, display_names: dict[str, str], mmr_rows: dict[str, dict]) -> dict:
    def parse_ridx(rid: str) -> int:
        try:
            return int(rid.split("#")[-1])
        except Exception:
            return 0

    rallies = sorted(rallies, key=lambda r: (r["ts"], r["session"], parse_ridx(r["rally_id"])))
    sessions = sorted({r["session"] for r in rallies})
    n_folds = min(5, len(sessions))
    sess_fold = {s: i % n_folds for i, s in enumerate(sessions)}

    r_team_pads = [(_pad_team(r["team_pos"], r["mode"]), _pad_team(r["team_neg"], r["mode"])) for r in rallies]
    all_keys = sorted({pk for tp, tn in r_team_pads for pk in (tp + tn)})
    k_idx = {k: i for i, k in enumerate(all_keys)}
    n_p = len(all_keys)
    r_team_uniq = [tuple({k_idx[pk] for pk in (tp + tn)}) for tp, tn in r_team_pads]

    r_c_info: list[list[tuple[Any, ...]]] = []
    for r in rallies:
        cs, w = r["contacts"], r["winner_side"]
        row = []
        for i, c in enumerate(cs):
            k = c["kind"]
            t = 0 if k == "block" else (1 if k == "serve" else min(max(int(c["touch_no"]), 1), 3))
            is_flt = (k == "serve" and bool(c.get("is_float")))
            p = float(c.get("power", 0.0))
            side = c["side"]
            won = 1 if side == w else 0
            b_idx = _ROLE_B_IDX[_contact_role_bucket(cs, i)]
            ck = c.get("key")
            is_hum = bool(ck and ck != CPU_KEY)
            pk_i = k_idx.get(ck or CPU_KEY, -1)
            row.append((k, t, is_flt, p, side, won, b_idx, is_hum, pk_i))
        r_c_info.append(row)

    # 1. OOF Markov EPA scoring (V_nonterm) + overall state table
    s_fold_ids = [sess_fold[r["session"]] for r in rallies]
    s_stats = _build_markov_fold_stats(r_c_info, s_fold_ids, n_folds)
    rally_epas: list[list[float]] = [[] for _ in rallies]
    role_sum_f = np.zeros((n_folds, 6), dtype=np.float64)
    role_cnt_f = np.zeros((n_folds, 6), dtype=np.int64)
    for fold in range(n_folds):
        v_start, cuts, state_v, vkt_map, vk_map = _fit_markov_from_stats(s_stats, fold)
        for ri, f_r in enumerate(s_fold_ids):
            if f_r != fold:
                continue
            c_list = r_c_info[ri]
            v_prev, prev_s, last = v_start, c_list[0][4], len(c_list) - 1
            epas = []
            for i, (k, t, is_flt, p, s, won, b_idx, is_hum, _) in enumerate(c_list):
                vb = v_prev if s == prev_s else (1.0 - v_prev)
                if i == last:
                    va = float(won)
                else:
                    va = state_v.get((k, t, _bin_power_val(k, is_flt, p, cuts)))
                    if va is None:
                        va = vkt_map.get((k, t), vk_map.get(k, 0.5))
                epa = va - vb
                epas.append(epa)
                if is_hum:
                    role_sum_f[fold, b_idx] += epa
                    role_cnt_f[fold, b_idx] += 1
                v_prev, prev_s = va, s
            rally_epas[ri] = epas

    tot_rsum, tot_rcnt = role_sum_f.sum(axis=0), role_cnt_f.sum(axis=0)
    adj_epas: list[list[float]] = [[] for _ in rallies]
    fold_rm_rows = []
    for fold in range(n_folds):
        has_tr = int(tot_rcnt.sum() - role_cnt_f[fold].sum()) > 0
        rs = (tot_rsum - role_sum_f[fold]) if has_tr else tot_rsum
        rc = (tot_rcnt - role_cnt_f[fold]) if has_tr else tot_rcnt
        fold_rm_rows.append(np.divide(rs, rc, out=np.zeros(6), where=rc > 0))
    for ri, f_r in enumerate(s_fold_ids):
        rm_row = fold_rm_rows[f_r]
        epas = rally_epas[ri]
        adj_epas[ri] = [epas[i] - float(rm_row[c_list[6]]) for i, c_list in enumerate(r_c_info[ri])]

    # Markov kind summary + state table
    cuts_all = _fit_power_cuts(rallies, nonterm_only=False)
    st_agg = defaultdict(lambda: [0, 0, 0, 0, 0])  # n_all, w_all, n_nt, w_nt, term_n
    kind_agg = defaultdict(lambda: [0, 0.0, 0, 0, 0, 0])  # count, sum_epa, n_all, w_all, n_nt, w_nt
    for ri, r in enumerate(rallies):
        cs, w, epas = r["contacts"], r["winner_side"], rally_epas[ri]
        last = len(cs) - 1
        for i, c in enumerate(cs):
            k, t, pb = _markov_key(c, cuts_all)
            won = 1 if c["side"] == w else 0
            st = st_agg[(k, t, pb)]
            st[0] += 1; st[1] += won
            ka = kind_agg[k]
            ka[0] += 1; ka[1] += epas[i]; ka[2] += 1; ka[3] += won
            if i < last:
                st[2] += 1; st[3] += won
                ka[4] += 1; ka[5] += won
            else:
                st[4] += 1

    markov_states = [
        [k, t, pb, d[0], r3(d[1] / d[0]), d[2], r3(d[3] / d[2]) if d[2] else None, r3(d[4] / d[0])]
        for (k, t, pb), d in sorted(st_agg.items())
        if d[0] >= 15
    ]
    markov_kinds = [
        [
            k, d[0], r2(100.0 * d[1] / d[0]),
            r3(d[3] / d[2]) if d[2] else 0.5,
            r3(d[5] / d[4]) if d[4] else 0.5,
        ]
        for k, d in sorted(kind_agg.items(), key=lambda x: -(x[1][1] / max(x[1][0], 1)))
    ]

    # 2. Accumulate player EPA & true splits (+ even/odd split-half)
    def empty_acc():
        return {
            "r": 0, "t": 0, "tot": 0.0, "o": 0.0, "d": 0.0,
            "att": 0, "tk": 0, "dae": 0, "srv": 0, "ace": 0, "se": 0, "dt": 0, "shk": 0,
        }

    p_full, p_even, p_odd = defaultdict(empty_acc), defaultdict(empty_acc), defaultdict(empty_acc)
    p_seq: dict[str, int] = defaultdict(int)
    p_slot_exp: dict[str, float] = defaultdict(float)
    rec_cutoff = (max(r["ts"] for r in rallies) - em.RECENT_WINDOW_DAYS * 86400.0) if rallies else 0.0
    p_rec_r, p_rec_t, p_rec_tot = Counter(), Counter(), defaultdict(float)
    p_sess: dict[str, set[str]] = defaultdict(set)
    rally_player_epas: list[float] = []

    for ri, r in enumerate(rallies):
        cs, w, reason, epas = r["contacts"], r["winner_side"], r.get("reason", ""), adj_epas[ri]
        is_rec, last = r["ts"] >= rec_cutoff, len(cs) - 1
        tpos, tneg = r_team_pads[ri]
        n_m = len(tpos)
        for pk in set(tpos + tneg):
            if pk != CPU_KEY:
                p_slot_exp[pk] += (tpos.count(pk) + tneg.count(pk)) / n_m

        in_rally = {k for k in set(r["team_pos"]) | set(r["team_neg"]) if k != CPU_KEY}
        for c in cs:
            if c.get("key") and c["key"] != CPU_KEY:
                in_rally.add(c["key"])

        parity = {}
        for k in sorted(in_rally):
            par = p_seq[k] % 2
            p_seq[k] += 1
            parity[k] = par
            p_full[k]["r"] += 1
            p_sess[k].add(r["session"])
            (p_even if par == 0 else p_odd)[k]["r"] += 1
            if is_rec:
                p_rec_r[k] += 1

        r_p_tot: dict[str, float] = defaultdict(float)
        for i, c in enumerate(cs):
            k = c.get("key")
            if not k or k == CPU_KEY:
                continue
            epa = epas[i]
            r_p_tot[k] += epa
            if is_rec:
                p_rec_t[k] += 1; p_rec_tot[k] += epa
            kind, won = c["kind"], (c["side"] == w)
            is_off = kind in OFFENSE_KINDS
            is_att = kind in ATTACK_KINDS
            is_srv = kind == "serve"
            is_def = kind in DEFENSE_KINDS
            tk = dae = ace = se = shk = 0
            if is_att:
                if i == last:
                    tk, dae = int(won), int(not won)
                elif i + 1 == last:
                    nxt = cs[i + 1]
                    if nxt["side"] != c["side"] and won and nxt["kind"] in FAILED_RETURN_KINDS:
                        tk = 1
                    elif (nxt["side"] != c["side"] and not won and nxt["kind"] == "block") or (nxt["side"] == c["side"] and not won and reason in DIRECT_ERROR_REASONS):
                        dae = 1
            elif is_srv:
                if i == last:
                    ace, se = int(won), int(not won)
                elif i + 1 == last:
                    nxt = cs[i + 1]
                    if nxt["side"] != c["side"] and won and nxt["kind"] in SERVE_FAILED_RETURN_KINDS:
                        ace = 1
                    elif nxt["side"] == c["side"] and not won and reason == "serve foul":
                        se = 1
            if is_def and kind == "shank" and rm.pass_grade_dv(cs, i, w) != "G3_insys_att":
                shk = 1
            for acc in (p_full[k], (p_even if parity[k] == 0 else p_odd)[k]):
                acc["t"] += 1; acc["tot"] += epa
                acc["o" if is_off else "d"] += epa
                if is_att:
                    acc["att"] += 1; acc["tk"] += tk; acc["dae"] += dae
                elif is_srv:
                    acc["srv"] += 1; acc["ace"] += ace; acc["se"] += se
                if is_def:
                    acc["dt"] += 1; acc["shk"] += shk
        for k in in_rally:
            rally_player_epas.append(100.0 * r_p_tot.get(k, 0.0))

    # 3. Full Rally RAPM & Serve/Sideout RAPM
    def build_rapm_mats(indices):
        rp, cp, vp = [], [], []
        y_pm = np.empty(len(indices), dtype=np.float64)
        y_bin = np.empty(len(indices), dtype=np.int64)
        srv_cov = np.zeros(len(indices), dtype=np.float64)
        s_rows, s_cols, s_vals, s_y = [], [], [], []
        srv_idx = 0
        for row_i, ri in enumerate(indices):
            r = rallies[ri]
            tp, tn = r_team_pads[ri]
            inv_n = 1.0 / len(tp)
            for pk in tp:
                rp.append(row_i); cp.append(k_idx[pk]); vp.append(inv_n)
            for pk in tn:
                rp.append(row_i); cp.append(k_idx[pk]); vp.append(-inv_n)
            y_pm[row_i] = 1.0 if r["winner_side"] == 1 else -1.0
            y_bin[row_i] = 1 if r["winner_side"] == 1 else 0
            cs = r["contacts"]
            if cs and cs[0]["kind"] == "serve":
                ss = cs[0]["side"]
                srv_cov[row_i] = float(ss)
                st_team = tp if ss == 1 else tn
                rt_team = tn if ss == 1 else tp
                for pk in st_team:
                    s_rows.append(srv_idx); s_cols.append(k_idx[pk]); s_vals.append(inv_n)
                for pk in rt_team:
                    s_rows.append(srv_idx); s_cols.append(n_p + k_idx[pk]); s_vals.append(-inv_n)
                s_y.append(1.0 if r["winner_side"] == ss else -1.0)
                srv_idx += 1
        X_r = sparse.hstack(
            [sparse.csr_matrix((vp, (rp, cp)), shape=(len(indices), n_p)), sparse.csr_matrix((srv_cov * 1000.0)[:, None])],
            format="csr",
        )
        X_sp = sparse.csr_matrix((s_vals, (s_rows, s_cols)), shape=(srv_idx, 2 * n_p))
        return X_r, y_pm, y_bin, srv_cov, X_sp, np.array(s_y, dtype=np.float64)

    X_r, y_pm, y_bin, srv_cov, X_sp, s_y = build_rapm_mats(range(len(rallies)))
    rapm_reg = Ridge(alpha=RAPM_ALPHA, fit_intercept=True, solver="lsqr", tol=1e-10).fit(X_r, y_pm)
    w_rapm = rapm_reg.coef_[:n_p]
    rapm_se = em.compute_rapm_se(X_r, y_pm, rapm_reg, n_p, RAPM_ALPHA)
    w_split = Ridge(alpha=SPLIT_RAPM_ALPHA, fit_intercept=True, solver="lsqr", tol=1e-10).fit(X_sp, s_y).coef_
    w_srv_r, w_side_r = w_split[:n_p], w_split[n_p:]

    # 4. 5-fold CV Benchmark & k_epa calibration (kept sparse for large rally/player counts)
    X_p = X_r[:, :n_p].tocsr()
    gkf = GroupKFold(n_splits=n_folds)
    groups = np.array([r["session"] for r in rallies])
    folds = list(gkf.split(X_p, y_bin, groups))
    gkf_fold = np.empty(len(rallies), dtype=np.int32)
    for f_idx, (_, va_i) in enumerate(folds):
        gkf_fold[va_i] = f_idx
    gkf_stats = _build_markov_fold_stats(r_c_info, gkf_fold, n_folds)
    fe_ral_f = np.zeros((n_folds, n_p), dtype=np.int64)
    pk_b_f = np.zeros((n_folds, n_p, 6), dtype=np.int64)
    for ri, f_idx in enumerate(gkf_fold):
        for ip in r_team_uniq[ri]:
            fe_ral_f[f_idx, ip] += 1
        for _, _, _, _, _, _, b_idx, _, pk_i in r_c_info[ri]:
            if pk_i >= 0:
                pk_b_f[f_idx, pk_i, b_idx] += 1
    tot_fe_ral = fe_ral_f.sum(axis=0)
    tot_pk_b = pk_b_f.sum(axis=0)

    oof_srv, oof_bt, oof_epa, oof_rapm = np.zeros(len(rallies)), np.zeros(len(rallies)), np.zeros(len(rallies)), np.zeros(len(rallies))

    for f_idx, (tr_i, va_i) in enumerate(folds):
        oof_srv[va_i] = _make_lr(1e6).fit(srv_cov[tr_i, None], y_bin[tr_i]).decision_function(srv_cov[va_i, None])

        lr_bt = _make_lr(2.0, fit_intercept=False).fit(X_p[tr_i], y_bin[tr_i])
        bt_cal = _make_lr(1e6).fit(np.column_stack([X_p[tr_i] @ lr_bt.coef_[0], srv_cov[tr_i]]), y_bin[tr_i])
        oof_bt[va_i] = bt_cal.decision_function(np.column_stack([X_p[va_i] @ lr_bt.coef_[0], srv_cov[va_i]]))

        # Fold EPA (role-centered OOF)
        v_s, cuts_f, st_v, vkt_f, vk_f = _fit_markov_from_stats(gkf_stats, f_idx)
        raw_tot = np.zeros(n_p, dtype=np.float64)
        rm_sum, rm_cnt = np.zeros(6, dtype=np.float64), np.zeros(6, dtype=np.int64)
        for ri in tr_i:
            c_list = r_c_info[ri]
            vp, ps, last = v_s, c_list[0][4], len(c_list) - 1
            for i, (k, t, is_flt, p, s, won, b_idx, is_hum, pk_i) in enumerate(c_list):
                vb = vp if s == ps else (1.0 - vp)
                va = float(won) if i == last else (st_v.get((k, t, _bin_power_val(k, is_flt, p, cuts_f))) or vkt_f.get((k, t), vk_f.get(k, 0.5)))
                epa = va - vb
                if pk_i >= 0:
                    raw_tot[pk_i] += epa
                if is_hum:
                    rm_sum[b_idx] += epa; rm_cnt[b_idx] += 1
                vp, ps = va, s
        fold_rm = np.divide(rm_sum, rm_cnt, out=np.zeros(6), where=rm_cnt > 0)
        fe_tot = raw_tot - (tot_pk_b - pk_b_f[f_idx]) @ fold_rm
        nr = tot_fe_ral - fe_ral_f[f_idx]
        e_vec = np.divide(fe_tot, nr, out=np.zeros(n_p), where=nr > 0) * np.divide(nr, nr + 200.0, out=np.zeros(n_p), where=nr > 0)
        ec = _make_lr(1e6).fit(np.column_stack([X_p[tr_i] @ e_vec, srv_cov[tr_i]]), y_bin[tr_i])
        oof_epa[va_i] = ec.decision_function(np.column_stack([X_p[va_i] @ e_vec, srv_cov[va_i]]))

        rc = Ridge(alpha=RAPM_ALPHA, fit_intercept=True, solver="lsqr", tol=1e-8).fit(X_r[tr_i], y_pm[tr_i]).coef_[:n_p]
        rcal = _make_lr(1e6).fit(np.column_stack([X_p[tr_i] @ rc, srv_cov[tr_i]]), y_bin[tr_i])
        oof_rapm[va_i] = rcal.decision_function(np.column_stack([X_p[va_i] @ rc, srv_cov[va_i]]))

    def eval_lg(lg):
        pr = 1.0 / (1.0 + np.exp(-np.clip(lg, -20.0, 20.0)))
        return [round(float(brier_score_loss(y_bin, pr)), 5), round(float(log_loss(y_bin, pr)), 5), r4(np.mean((pr >= 0.5) == (y_bin >= 0.5))), r4(roc_auc_score(y_bin, pr))]

    cv_bench = [
        ["Serve Baseline"] + eval_lg(oof_srv), ["In-fold BT MMR"] + eval_lg(oof_bt),
        ["Rally RAPM (α=40)"] + eval_lg(oof_rapm), ["PBP Markov EPA"] + eval_lg(oof_epa),
        ["Blended VPM (0.25/0.75)"] + eval_lg(0.25 * oof_rapm + 0.75 * oof_epa),
    ]

    # Calibrate k_epa
    m_shr, w_epa = 200.0, 0.75
    epa_shr_vec = np.zeros(n_p)
    for pk, ip in k_idx.items():
        if pk != CPU_KEY and p_full[pk]["r"]:
            nr_k = p_full[pk]["r"]
            epa_shr_vec[ip] = (100.0 * p_full[pk]["tot"] / nr_k) * (nr_k / (nr_k + m_shr))
    cal_e = _make_lr(1e6).fit(np.column_stack([X_p @ epa_shr_vec, srv_cov]), y_bin)
    cal_r = _make_lr(1e6).fit(np.column_stack([X_p @ (100.0 * w_rapm), srv_cov]), y_bin)
    k_epa = float(cal_e.coef_[0][0] / cal_r.coef_[0][0]) if abs(cal_r.coef_[0][0]) > 1e-9 else 10.0

    # 5. Split-half reliability across qualified players
    qual_keys = [k for k, acc in p_full.items() if acc["r"] >= QUAL_MIN_RALLIES and acc["t"] >= QUAL_MIN_TOUCHES]

    def sb_pair(xs, ys):
        if len(xs) < 3 or np.std(xs) < 1e-12 or np.std(ys) < 1e-12:
            return [0.0, 0.0]
        r_val = float(pearsonr(xs, ys)[0])
        return [r3(r_val), r3((2.0 * r_val / (1.0 + r_val)) if (1.0 + r_val) > 1e-9 else 0.0)]

    sess_cnt, r_even, r_odd = Counter(), [], []
    for ri, r in enumerate(rallies):
        c = sess_cnt[r["session"]]; sess_cnt[r["session"]] += 1
        (r_even if c % 2 == 0 else r_odd).append(ri)
    q_idx = [k_idx[k] for k in qual_keys]
    Xa, ypa, _, _, Xsa, ysa = build_rapm_mats(r_even)
    Xb, ypb, _, _, Xsb, ysb = build_rapm_mats(r_odd)
    wa_r = Ridge(alpha=RAPM_ALPHA * 0.5, fit_intercept=True, solver="lsqr", tol=1e-10).fit(Xa, ypa).coef_[:n_p]
    wb_r = Ridge(alpha=RAPM_ALPHA * 0.5, fit_intercept=True, solver="lsqr", tol=1e-10).fit(Xb, ypb).coef_[:n_p]
    wsa_r = Ridge(alpha=SPLIT_RAPM_ALPHA * 0.5, fit_intercept=True, solver="lsqr", tol=1e-10).fit(Xsa, ysa).coef_
    wsb_r = Ridge(alpha=SPLIT_RAPM_ALPHA * 0.5, fit_intercept=True, solver="lsqr", tol=1e-10).fit(Xsb, ysb).coef_

    reliability = [
        ["Usage (Touches/Rally)"] + sb_pair([p_even[k]["t"] / p_even[k]["r"] for k in qual_keys], [p_odd[k]["t"] / p_odd[k]["r"] for k in qual_keys]),
        ["Rally RAPM"] + sb_pair(wa_r[q_idx], wb_r[q_idx]),
        ["PBP EPA / 100 Rallies"] + sb_pair([100 * p_even[k]["tot"] / p_even[k]["r"] for k in qual_keys], [100 * p_odd[k]["tot"] / p_odd[k]["r"] for k in qual_keys]),
        ["Serve RAPM"] + sb_pair(wsa_r[:n_p][q_idx], wsb_r[:n_p][q_idx]),
        ["V-Eff (EPA / 100 Touches)"] + sb_pair([100 * p_even[k]["tot"] / max(p_even[k]["t"], 1) for k in qual_keys], [100 * p_odd[k]["tot"] / max(p_odd[k]["t"], 1) for k in qual_keys]),
        ["O-EPA / 100 Rallies"] + sb_pair([100 * p_even[k]["o"] / p_even[k]["r"] for k in qual_keys], [100 * p_odd[k]["o"] / p_odd[k]["r"] for k in qual_keys]),
        ["Sideout RAPM"] + sb_pair(wsa_r[n_p:][q_idx], wsb_r[n_p:][q_idx]),
        ["D-EPA / 100 Rallies"] + sb_pair([100 * p_even[k]["d"] / p_even[k]["r"] for k in qual_keys], [100 * p_odd[k]["d"] / p_odd[k]["r"] for k in qual_keys]),
    ]

    # 6. Synthesize VPM, O-VPM, D-VPM, V-WAR & classify archetypes
    box_players = box_res["player_box"]
    cand_keys = set(qual_keys) | {k for k, d in box_players.items() if k != CPU_KEY and d["matches"] >= 3}

    def calc_vpm(pk: str):
        acc = p_full[pk]
        nr = acc["r"]
        shr = nr / (nr + m_shr) if nr else 0.0
        ip = k_idx.get(pk)
        rp = 100.0 * float(w_rapm[ip]) if ip is not None else 0.0
        srp = 100.0 * float(w_srv_r[ip]) if ip is not None else 0.0
        sdp = 100.0 * float(w_side_r[ip]) if ip is not None else 0.0
        ep_r = (100.0 * acc["tot"] / nr) if nr else 0.0
        o_r = (100.0 * acc["o"] / nr) if nr else 0.0
        d_r = (100.0 * acc["d"] / nr) if nr else 0.0
        vpm = (1.0 - w_epa) * rp + w_epa * (ep_r * shr * k_epa)
        o_raw = (1.0 - w_epa) * sdp + w_epa * (o_r * shr * k_epa)
        d_raw = (1.0 - w_epa) * srp + w_epa * (d_r * shr * k_epa)
        diff = vpm - (o_raw + d_raw)
        return vpm, o_raw + 0.5 * diff, d_raw + 0.5 * diff, rp, srp, sdp, ep_r, o_r, d_r

    qual_vpms = [calc_vpm(k)[0] for k in qual_keys]
    repl_vpm = float(np.percentile(qual_vpms, 20)) if qual_vpms else -7.5
    sig_r = float(np.std(rally_player_epas)) if rally_player_epas else 35.0

    rows_out = []
    for pk in cand_keys:
        acc = p_full[pk]
        nr, nt = acc["r"], acc["t"]
        is_qual = pk in qual_keys
        vpm, ovpm, dvpm, rp, srp, sdp, ep_r, o_r, d_r = calc_vpm(pk)
        shr = nr / (nr + m_shr) if nr else 0.0
        ip = k_idx.get(pk)
        epa_se = (sig_r / math.sqrt(nr)) * w_epa * shr * k_epa if nr else 0.0
        r_se = float(rapm_se[ip]) if ip is not None else 0.0
        vpm_se = math.hypot(epa_se, (1.0 - w_epa) * r_se)
        rec_r, rec_t = p_rec_r[pk], p_rec_t[pk]
        rec_vpm = ((1.0 - w_epa) * rp + w_epa * ((100.0 * p_rec_tot[pk] / rec_r) * (rec_r / (rec_r + m_shr)) * k_epa)) if rec_r >= 20 else None
        rec_veff = (100.0 * p_rec_tot[pk] / rec_t) if rec_t >= 10 else None
        veff = (100.0 * acc["tot"] / nt) if nt else 0.0
        usage = (nt / nr) if nr else 0.0
        slot_exp = p_slot_exp.get(pk, 0.0)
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
            elif rp >= 5.0 or vpm >= 5.0 or mmr_use >= 1560.0:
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
            "rapm": r2(rp), "srv_rapm": r2(srp), "side_rapm": r2(sdp), "v_war": r3(v_war), "slot_exp": r2(slot_exp),
            "rallies": nr, "touches": nt, "bt_mmr": bt_v, "elo_mmr": elo_v,
            "gp": mm.get("gp", 0), "w": mm.get("w", 0), "l": mm.get("l", 0),
            "box_m": bx["matches"] if bx else 0, "box_mvp_r": r3(bx["mvp_per_r"]) if bx else None,
            "box_margin": r2(bx["margin_100"]) if bx else None, "box_bpm8": r2(bx["bpm8"]) if bx else None, "vpm_se": r2(vpm_se),
            "rec_vpm": r2(rec_vpm) if rec_vpm is not None else None, "rec_veff": r2(rec_veff) if rec_veff is not None else None,
            "rec_r": rec_r, "pbp_s": len(p_sess[pk]), "box_rates": bx["rates"] if bx else None,
        })

    rows_out.sort(key=lambda r: (-int(r["is_qual"]), -r["vpm"], -r["v_eff"]))
    return {
        "k_epa": round(k_epa, 4), "repl_vpm": round(repl_vpm, 3), "n_qual": len(qual_keys),
        "pbp_rows": rows_out, "raw_epas": rally_epas, "adj_epas": adj_epas,
        "markov_kinds": markov_kinds, "markov_states": markov_states, "cv_bench": cv_bench, "reliability": reliability,
    }


def build_site(
    local_root: pathlib.Path | None,
    submissions_dir: pathlib.Path | None,
    include_local: bool,
    out_path: pathlib.Path,
    pbp_archive_path: pathlib.Path | None = ROOT_DIR / "data" / "pbp_archive.json.gz",
    split: bool = False,
) -> None:
    blobs = ing.discover_profile_blobs(local_root, submissions_dir, include_local=include_local)
    sid_latest, _, name_to_sid = ing.build_identity_maps(blobs)
    prof_recs, _ = ing.load_profile_matches(blobs, sid_latest, name_to_sid)
    vbr_recs, _ = ing.load_vbr_matches(local_root, submissions_dir, include_local, sid_latest, name_to_sid, vbr_cache_path=ROOT_DIR / ".cache" / "vbr_cache.json.gz")
    matches, _ = ing.verify_and_deduplicate(prof_recs, vbr_recs, [])
    matches = [m for m in matches if _is_allowed_game(m.mode, m.team_a, m.team_b)]

    display_names = {CPU_KEY: "[CPU]", **{f"SID::{sid}": nm for sid, nm in sid_latest.items()}}
    for m in matches:
        for k in m.team_a + m.team_b:
            if k not in display_names:
                display_names[k] = _safe_display_name(k)

    all_keys = sorted({p for m in matches for p in (m.team_a + m.team_b)})
    human_keys = [p for p in all_keys if p != CPU_KEY]

    elo_map = compute_elo(matches, k_factor=32.0) if matches else {}
    bt_map, bt_se_map = compute_bradley_terry(matches, all_keys, lam=0.5) if matches else ({}, {})

    gp, wins, losses = Counter(), Counter(), Counter()
    for m in matches:
        wt = set(m.team_a if m.winner == "A" else m.team_b)
        for p in set(m.team_a + m.team_b):
            gp[p] += 1
            (wins if p in wt else losses)[p] += 1

    mmr_objs = []
    mmr_lookup: dict[str, dict] = {}
    for p in human_keys:
        obj = {
            "key": p, "name": display_names[p], "sid4": short_id(p),
            "bt_mmr": round(bt_map[p], 1), "bt_se": round(bt_se_map.get(p, 0.0), 1),
            "elo_mmr": round(elo_map[p], 1), "gp": gp[p], "w": wins[p], "l": losses[p],
        }
        mmr_objs.append(obj)
        mmr_lookup[p] = obj
    mmr_objs.sort(key=lambda r: (-r["bt_mmr"], -r["gp"], r["name"].lower()))

    mmr_key_to_idx = {r["key"]: i for i, r in enumerate(mmr_objs)}
    mmr_key_to_idx[CPU_KEY] = -1

    official_ranks = em.extract_official_ranks(blobs, sid_latest, name_to_sid)
    mmr_players = [
        [r["name"], r["sid4"], r["bt_mmr"], r["elo_mmr"], r["gp"], r["w"], r["l"], r["bt_se"], official_ranks.get(r["key"])]
        for r in mmr_objs
    ]
    compact_matches = [
        [
            dt.datetime.fromtimestamp(sanitize.validate_timestamp(m.ts, allow_zero=True), tz=dt.timezone.utc).strftime("%Y-%m-%d %H:%M"),
            m.mode, m.stage, m.sets_a, m.sets_b, 1 if m.winner == "A" else 0,
            [mmr_key_to_idx[k] for k in m.team_a], [mmr_key_to_idx[k] for k in m.team_b],
            1 if m.kind == "ranked" else 0,
        ]
        for m in matches
    ]

    box_data = ing.extract_box_matches(blobs, sid_latest, name_to_sid)
    box_matches = [
        bm for bm in box_data["matches"]
        if _is_allowed_game(
            bm.get("mode", ""),
            [p["key"] for p in bm["players"] if p["team"] == "A"],
            [p["key"] for p in bm["players"] if p["team"] == "B"],
        )
    ]
    box_res = compute_box_metrics(box_matches)
    pbp_data = ing.extract_pbp_rallies(
        local_root, include_local, sid_latest, name_to_sid,
        archive_path=pbp_archive_path, submissions_dir=submissions_dir,
    )
    rallies = [
        r for r in pbp_data["rallies"]
        if _is_allowed_game(r.get("mode", ""), r.get("team_pos", []), r.get("team_neg", []))
    ]
    rallies.sort(key=lambda r: (r["ts"], r["session"], int(r["rally_id"].split("#")[-1]) if "#" in r["rally_id"] else 0))
    for r in rallies:
        for c in r.get("contacts") or []:
            ck, cn = c.get("key"), str(c.get("name") or "").strip()
            if ck and cn and not re.fullmatch(r"7656119\d{10}", cn) and (ck not in display_names or display_names[ck] == _safe_display_name(ck)):
                display_names[ck] = cn
    has_pbp = len(rallies) >= 200 and len({r["session"] for r in rallies}) >= 5

    pbp_res = compute_pbp_and_rapm(rallies, box_res, display_names, mmr_lookup) if has_pbp else {
        "k_epa": 10.0, "repl_vpm": 0.0, "n_qual": 0, "pbp_rows": [], "raw_epas": [], "adj_epas": [], "markov_kinds": [], "markov_states": [], "cv_bench": [], "reliability": [],
    }
    roles_res, role_ctx = rm.compute_role_metrics(
        rallies, box_matches, pbp_res["pbp_rows"], mmr_key_to_idx, display_names, oof_std_epas=pbp_res["raw_epas"]
    ) if has_pbp else (None, None)
    spec_res = em.compute_specialist_metrics(
        rallies, role_ctx["sess_fold"], role_ctx["oof_std_epas"], role_ctx["v_pg_by_rally"],
        mmr_key_to_idx, display_names, {r["key"]: r for r in pbp_res["pbp_rows"]}, role_ctx["p_rallies"], role_ctx["p_names"],
    ) if has_pbp and role_ctx else None
    match_grades = em.compute_match_grade_sheets(
        matches, rallies, pbp_res["adj_epas"], role_ctx["rally_role_deltas"], mmr_key_to_idx, display_names
    ) if has_pbp and role_ctx else {}

    pbp_players = [[
        r["name"], r["sid4"], mmr_key_to_idx.get(r["key"], -1), r["arch"],
        r["vpm"], r["o_vpm"], r["d_vpm"], r["v_eff"], r["epa_100r"], r["o_epa_100r"], r["d_epa_100r"],
        r["usage"], r["true_hit"], r["att"], r["true_ace"], r["srv_err"], r["shank"],
        r["rapm"], r["srv_rapm"], r["side_rapm"], r["v_war"], r["slot_exp"], r["rallies"], r["touches"],
        r["bt_mmr"], r["elo_mmr"], r["gp"], r["w"], r["l"], r["box_m"], r["box_mvp_r"], r["box_margin"],
        r["box_bpm8"], r["vpm_se"], r["rec_vpm"], r["rec_veff"], r["rec_r"], r["pbp_s"], r["box_rates"],
    ] for r in pbp_res["pbp_rows"]]

    date_min = dt.datetime.fromtimestamp(matches[0].ts, tz=dt.timezone.utc).strftime("%Y-%m-%d") if matches else ""
    date_max = dt.datetime.fromtimestamp(matches[-1].ts, tz=dt.timezone.utc).strftime("%Y-%m-%d") if matches else ""

    bundle = {
        "meta": {
            "generated_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
            "date_min": date_min, "date_max": date_max, "has_pbp": has_pbp,
            "mmr_matches": len(matches), "mmr_players": len(mmr_players),
            "pbp_rallies": len(rallies), "pbp_sessions": len({r["session"] for r in rallies}),
            "pbp_contacts": sum(len(r["contacts"]) for r in rallies), "pbp_qualified": pbp_res["n_qual"],
            "box_matches": len(box_matches), "k_epa": pbp_res["k_epa"], "default_w_epa": 0.75, "default_m": 200.0,
            "repl_vpm": pbp_res["repl_vpm"], "bo3_slope": BO3_21_SLOPE, "bo3_rallies": BO3_21_RALLIES,
            "bpm_r2": box_res["bpm_r2"], "recent_uploads": em.extract_recent_uploads(submissions_dir),
        },
        "mmr_players": mmr_players, "matches": compact_matches, "pbp_players": pbp_players,
        "markov_kinds": pbp_res["markov_kinds"], "markov_states": pbp_res["markov_states"],
        "cv_bench": pbp_res["cv_bench"], "bpm_weights": box_res["weights"], "reliability": pbp_res["reliability"],
        "roles": roles_res, "specialists": spec_res, "match_grades": match_grades,
    }

    check_finite(bundle)
    exp = ge.export_site(
        bundle, ROOT_DIR / "web", out_path,
        split=split, favicon_path=ROOT_DIR / "favicon.svg",
    )
    rmeta = roles_res["meta"] if roles_res else None
    role_summary = (f"; roles qualified: {rmeta['spiker_qualified_n']} spikers, {rmeta['setter_qualified_n']} setters, {rmeta['libero_qualified_n']} liberos") if rmeta else ""
    split_note = f", summary={exp['summary_bytes']:,}B ({exp['player_bucket_count']}p/{exp['match_bucket_count']}m buckets)" if split else ""
    print(f"Built {out_path} ({exp['html_bytes']:,} bytes{split_note}): {len(matches)} matches, {len(mmr_players)} MMR players, {len(rallies)} PBP rallies ({pbp_res['n_qual']} qualified){role_summary}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Build Just Volleyball analytics site (standalone or Gold split).")
    parser.add_argument("--submissions", type=pathlib.Path, default=ROOT_DIR / "data" / "submissions", help="Folder of submitted .zip files")
    parser.add_argument("--local-root", type=pathlib.Path, default=ing.DEFAULT_LOCAL_ROOT, help="Local Godot userdata root")
    parser.add_argument("--no-local", action="store_true", help="Build strictly from submitted files without local userdata")
    parser.add_argument("--pbp-archive", type=pathlib.Path, default=ROOT_DIR / "data" / "pbp_archive.json.gz", help="Path to archived PBP rallies file")
    parser.add_argument("--no-pbp-archive", action="store_true", help="Skip reading/writing data/pbp_archive.json.gz")
    parser.add_argument("--out", type=pathlib.Path, default=ROOT_DIR / "index.html", help="Output HTML path")
    parser.add_argument("--split", action="store_true", help="Emit Gold split static JSON payloads alongside index.html")
    args = parser.parse_args()
    pbp_arch = None if args.no_pbp_archive else args.pbp_archive
    build_site(args.local_root, args.submissions, not args.no_local, args.out, pbp_archive_path=pbp_arch, split=args.split)


if __name__ == "__main__":
    main()
