"""Last 14-day vs prior role trend accumulators and compact export helpers."""

from __future__ import annotations

import datetime as dt
import math
from typing import Any

import numpy as np

TREND_WINDOW_DAYS = 14
ROLE_KEYS = ("spk", "set", "lib", "srv", "blk")


def window_bounds(rallies: list[dict[str, Any]], packed=None) -> tuple[float, str, str]:
    """Return (cutoff_ts, start_day_utc, end_day_utc) for the trailing 14-day window."""
    if packed is not None and packed.n_r:
        max_ts = float(packed.r_ts.max())
    elif rallies:
        max_ts = max(float(r["ts"]) for r in rallies)
    else:
        return 0.0, "", ""
    cut_ts = max_ts - TREND_WINDOW_DAYS * 86400.0
    start_day = dt.datetime.fromtimestamp(cut_ts, tz=dt.timezone.utc).strftime("%Y-%m-%d")
    end_day = dt.datetime.fromtimestamp(max_ts, tz=dt.timezone.utc).strftime("%Y-%m-%d")
    return cut_ts, start_day, end_day


def _r4(val: float) -> float:
    f = float(val)
    if not math.isfinite(f):
        raise ValueError(f"Non-finite trend sum: {val!r}")
    return round(f, 4)


def _pair_stats(
    pids: np.ndarray,
    is_r14: np.ndarray,
    n_pid: int,
    float_cols: tuple[np.ndarray, ...],
    int_cols: tuple[np.ndarray, ...],
) -> tuple[list[np.ndarray], list[np.ndarray]]:
    """Aggregate (r14, prior) counts and column sums via bincount."""
    res_14: list[np.ndarray] = []
    res_pr: list[np.ndarray] = []
    for mask, target in ((is_r14, res_14), (~is_r14, res_pr)):
        if mask.any():
            pm = pids[mask]
            target.append(np.bincount(pm, minlength=n_pid).astype(np.int64))
            for col in float_cols:
                target.append(np.bincount(pm, weights=col[mask], minlength=n_pid))
            for col in int_cols:
                target.append(np.bincount(pm, weights=col[mask].astype(np.float64), minlength=n_pid).astype(np.int64))
        else:
            target.append(np.zeros(n_pid, dtype=np.int64))
            for _ in float_cols:
                target.append(np.zeros(n_pid, dtype=np.float64))
            for _ in int_cols:
                target.append(np.zeros(n_pid, dtype=np.int64))
    return res_14, res_pr


def pack_by_pid(
    pid_keys: list[str],
    pids: np.ndarray,
    is_r14: np.ndarray,
    float_cols: tuple[np.ndarray, ...],
    int_cols: tuple[np.ndarray, ...],
) -> dict[str, list[int | float]]:
    """Pack per-player [r14_n, r14_floats..., r14_ints..., pr_n, pr_floats..., pr_ints...]."""
    n_pid = len(pid_keys)
    if n_pid == 0 or pids.size == 0:
        return {}
    r14, pr = _pair_stats(pids, is_r14, n_pid, float_cols, int_cols)
    active = np.flatnonzero((r14[0] + pr[0]) > 0)
    n_f = len(float_cols)
    out: dict[str, list[int | float]] = {}
    for pid in active.tolist():
        row: list[int | float] = [int(r14[0][pid])]
        for fi in range(n_f):
            row.append(_r4(r14[1 + fi][pid]))
        for ii in range(len(int_cols)):
            row.append(int(r14[1 + n_f + ii][pid]))
        row.append(int(pr[0][pid]))
        for fi in range(n_f):
            row.append(_r4(pr[1 + fi][pid]))
        for ii in range(len(int_cols)):
            row.append(int(pr[1 + n_f + ii][pid]))
        out[pid_keys[pid]] = row
    return out


def pack_from_dict_pair(
    raw_14: dict[str, list[float]],
    raw_pr: dict[str, list[float]],
    float_idxs: set[int],
) -> dict[str, list[int | float]]:
    """Pack dict-accumulated (r14, prior) rows into compact rounded JSON lists."""
    width = max(
        (len(v) for v in raw_14.values()),
        default=max((len(v) for v in raw_pr.values()), default=0),
    )
    if width == 0:
        return {}
    out: dict[str, list[int | float]] = {}
    for k in set(raw_14) | set(raw_pr):
        a = raw_14.get(k) or [0] * width
        b = raw_pr.get(k) or [0] * width
        if (a[0] + b[0]) <= 0:
            continue
        row: list[int | float] = []
        for src in (a, b):
            for i in range(width):
                row.append(_r4(src[i]) if i in float_idxs else int(src[i]))
        out[k] = row
    return out


def merge_libero_fc(
    lib_opp: dict[str, list[int | float]],
    lib_fc: dict[str, list[int | float]],
) -> dict[str, list[int | float]]:
    """Merge libero OAA (opp, h1, sr_n, sr_d, dg_n, dg_d) and FC (fc, g3, err) pairs."""
    zero_opp = (0, 0.0, 0, 0.0, 0, 0.0)
    zero_fc = (0, 0, 0)
    out: dict[str, list[int | float]] = {}
    for k in set(lib_opp) | set(lib_fc):
        o = lib_opp.get(k)
        f = lib_fc.get(k)
        o14 = o[:6] if o else zero_opp
        opr = o[6:12] if o else zero_opp
        f14 = f[:3] if f else zero_fc
        fpr = f[3:6] if f else zero_fc
        if (o14[0] + opr[0] + f14[0] + fpr[0]) <= 0:
            continue
        out[k] = [*o14, *f14, *opr, *fpr]
    return out


def pack_libero_opp_from_bins(
    keys: list[str],
    r14: dict[str, dict[str, float]],
    pr: dict[str, dict[str, float]],
) -> dict[str, list[int | float]]:
    """Pack Libero OAA (opp_n, h1_sum, sr_n, sr_oaa, dig_n, dig_oaa) for r14 and prior."""
    out: dict[str, list[int | float]] = {}
    for k in keys:
        a = r14.get(k)
        b = pr.get(k)
        o14 = int(a["opp_n"]) if a else 0
        opr = int(b["opp_n"]) if b else 0
        if (o14 + opr) <= 0:
            continue
        out[k] = [
            o14,
            _r4(a["h1_sum"]) if a else 0.0,
            int(a["sr_n"]) if a else 0,
            _r4(a["sr_oaa"]) if a else 0.0,
            int(a["dig_n"]) if a else 0,
            _r4(a["dig_oaa"]) if a else 0.0,
            opr,
            _r4(b["h1_sum"]) if b else 0.0,
            int(b["sr_n"]) if b else 0,
            _r4(b["sr_oaa"]) if b else 0.0,
            int(b["dig_n"]) if b else 0,
            _r4(b["dig_oaa"]) if b else 0.0,
        ]
    return out


def new_lib_opp_slot() -> dict[str, float]:
    return {"opp_n": 0, "h1_sum": 0.0, "sr_n": 0, "sr_oaa": 0.0, "dig_n": 0, "dig_oaa": 0.0}


def record_unpacked_set(
    dst: dict[str, list[float]],
    key: str,
    is_attable: int,
    is_err: int,
    tm_att: int,
    tm_kill: int,
    tm_err: int,
) -> list[float]:
    slot = dst.setdefault(key, [0, 0.0, 0, 0, 0, 0, 0])
    slot[0] += 1; slot[2] += is_attable; slot[3] += is_err
    slot[4] += tm_att; slot[5] += tm_kill; slot[6] += tm_err
    return slot


def split_for_export(
    trends_by_role: dict[str, dict[str, list[int | float]]],
    allowed_by_role: dict[str, set[str]],
    mmr_key_to_idx: dict[str, int],
    pbp_rows: list[dict[str, Any]],
) -> tuple[dict[int, dict[str, list[int | float]]], dict[int, dict[str, list[int | float]]]]:
    """Filter trends to players on role rosters and split into mmr_idx and pbp_only_idx maps."""
    pbp_idx_by_key = {r["key"]: i for i, r in enumerate(pbp_rows)}
    by_key: dict[str, dict[str, list[int | float]]] = {}
    for rk in ROLE_KEYS:
        src = trends_by_role.get(rk) or {}
        allow = allowed_by_role.get(rk)
        if not src:
            continue
        for pk, vals in src.items():
            if allow is not None and pk not in allow:
                continue
            by_key.setdefault(pk, {})[rk] = vals
    mmr_out: dict[int, dict[str, list[int | float]]] = {}
    pbp_only_out: dict[int, dict[str, list[int | float]]] = {}
    for pk, entry in by_key.items():
        mi = mmr_key_to_idx.get(pk, -1)
        if mi >= 0:
            mmr_out[mi] = entry
        elif pk in pbp_idx_by_key:
            pbp_only_out[pbp_idx_by_key[pk]] = entry
    return mmr_out, pbp_only_out
