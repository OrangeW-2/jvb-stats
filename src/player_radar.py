"""Per-player windowed team-relative 6-axis hexagon radar stats for player cards."""

from __future__ import annotations

import datetime as dt
import math
from typing import Any

# Ordered clockwise from top: Spiking, Setting, Blocking, Serving, Digging, Receiving.
RADAR_AXES: tuple[str, ...] = ("spk", "set", "blk", "srv", "dig", "rcv")
RADAR_WINDOWS: tuple[tuple[str, int | None], ...] = (
    ("7d", 7),
    ("14d", 14),
    ("30d", 30),
    ("all", None),
)
MIN_TEAMMATE_RALLIES = 5
MIN_TEAM_SIZE = 2
SCALE_MIN_HALF_SPAN = 10.0
SCALE_MAX_HALF_SPAN = 30.0
SCALE_SPREAD_FACTOR = 0.6


def _parse_match_ts(ts_str: str) -> float:
    s = str(ts_str).strip()
    if len(s) >= 19:
        return dt.datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=dt.timezone.utc).timestamp()
    if len(s) >= 16:
        return dt.datetime.strptime(s[:16], "%Y-%m-%d %H:%M").replace(tzinfo=dt.timezone.utc).timestamp()
    if len(s) >= 10:
        return dt.datetime.strptime(s[:10], "%Y-%m-%d").replace(tzinfo=dt.timezone.utc).timestamp()
    raise ValueError(f"Unrecognized match timestamp format: {ts_str!r}")


def _soft_scale(raw_vals: list[float | None]) -> list[int | None]:
    present = [v for v in raw_vals if v is not None]
    if not present:
        return [None] * len(raw_vals)
    mn = min(present)
    mx = max(present)
    sp = mx - mn
    if sp < 1e-6:
        return [50 if v is not None else None for v in raw_vals]
    half_span = min(SCALE_MAX_HALF_SPAN, max(SCALE_MIN_HALF_SPAN, sp * SCALE_SPREAD_FACTOR))
    lo = 50.0 - half_span
    hi = 50.0 + half_span
    out: list[int | None] = []
    for v in raw_vals:
        if v is None:
            out.append(None)
        else:
            out.append(int(round(lo + ((v - mn) / sp) * (hi - lo))))
    return out


def _r1(val: float) -> float:
    if not math.isfinite(val):
        raise ValueError(f"Non-finite radar value: {val!r}")
    return round(val, 1)


def _new_acc() -> dict[str, Any]:
    return {
        "g": 0,
        "ral": 0,
        "sum_r": [0.0] * 6,
        "cnt_r": [0] * 6,
        "kills": 0,
        "att": 0,
        "tm_att": 0,
        "sets": 0,
        "ast": 0,
        "tm_sets": 0,
        "blk_g": 0,
        "blk": 0,
        "stuff": 0,
        "tm_blk": 0,
        "aces": 0,
        "srv": 0,
        "srv_err": 0,
        "dig": 0,
        "tm_dig": 0,
        "rcv": 0,
        "tm_rcv": 0,
    }


def _pack_acc(acc: dict[str, Any]) -> list[Any] | None:
    g = acc["g"]
    if g <= 0:
        return None
    raw: list[float | None] = [
        _r1(acc["sum_r"][i] / acc["cnt_r"][i]) if acc["cnt_r"][i] > 0 else None
        for i in range(6)
    ]
    if all(v is None for v in raw):
        return None
    scaled = _soft_scale(raw)
    ral = max(1, acc["ral"])

    spk_st = [
        _r1(acc["kills"] / g),
        _r1(100.0 * acc["kills"] / acc["att"]) if acc["att"] > 0 else None,
        int(round(100.0 * acc["att"] / acc["tm_att"])) if acc["tm_att"] > 0 else None,
    ]
    set_st = [
        _r1(acc["sets"] / g),
        _r1(acc["ast"] / g),
        int(round(100.0 * acc["sets"] / acc["tm_sets"])) if acc["tm_sets"] > 0 else None,
    ]
    blk_g = acc["blk_g"]
    blk_st = (
        [
            _r1(acc["blk"] / blk_g),
            _r1(acc["stuff"] / blk_g),
            int(round(100.0 * acc["blk"] / acc["tm_blk"])) if acc["tm_blk"] > 0 else None,
        ]
        if blk_g > 0
        else None
    )
    srv_st = [
        _r1(acc["aces"] / g),
        _r1(100.0 * acc["aces"] / acc["srv"]) if acc["srv"] > 0 else None,
        _r1(100.0 * acc["srv_err"] / acc["srv"]) if acc["srv"] > 0 else None,
    ]
    dig_st = [
        _r1(acc["dig"] / g),
        _r1(100.0 * acc["dig"] / ral),
        int(round(100.0 * acc["dig"] / acc["tm_dig"])) if acc["tm_dig"] > 0 else None,
    ]
    rcv_st = [
        _r1(acc["rcv"] / g),
        _r1(100.0 * acc["rcv"] / ral),
        int(round(100.0 * acc["rcv"] / acc["tm_rcv"])) if acc["tm_rcv"] > 0 else None,
    ]
    return [g, scaled, raw, [spk_st, set_st, blk_st, srv_st, dig_st, rcv_st]]


def compute_player_radars(
    n_players: int,
    matches: list[list[Any]],
    match_grades: dict[str, list[list[Any]]],
) -> list[dict[str, list[Any]] | None]:
    """Compute per-player team-relative 6-axis radar windows (7d, 14d, 30d, all)."""
    if n_players <= 0 or not matches or not match_grades:
        return [None] * max(0, n_players)

    match_ts: list[float] = [_parse_match_ts(m[0]) for m in matches]
    max_ts = max(match_ts)
    cutoffs: list[tuple[str, float]] = [
        (w_key, (max_ts - days * 86400.0) if days is not None else -math.inf)
        for w_key, days in RADAR_WINDOWS
    ]

    # Per-player, per-window accumulators (created lazily for active players).
    player_accs: list[dict[str, dict[str, Any]] | None] = [None] * n_players

    for mi, ts in enumerate(match_ts):
        rows = match_grades.get(str(mi))
        if not rows:
            continue
        active_wins = [w_key for w_key, cut in cutoffs if ts >= cut]
        if not active_wins:
            continue

        by_side: dict[int, list[tuple[int, int, list[int], list[Any] | None]]] = {}
        for r in rows:
            if len(r) <= 21 or not isinstance(r[21], dict):
                continue
            bx = r[21].get("bx")
            if not isinstance(bx, list) or len(bx) < 24:
                continue
            ral = int(r[3] or 0)
            if ral < MIN_TEAMMATE_RALLIES:
                continue
            ep = r[21].get("ep")
            ep_ok = ep if (isinstance(ep, list) and len(ep) >= 5) else None
            by_side.setdefault(int(r[2]), []).append((int(r[1]), ral, bx, ep_ok))

        for team in by_side.values():
            if len(team) < MIN_TEAM_SIZE:
                continue
            tm_att = 0
            tm_sets = 0
            tm_blk = 0
            tm_dig = 0
            tm_rcv = 0
            sigs: list[list[float]] = []

            for _pid, ral, bx, ep in team:
                kills, att = int(bx[0]), int(bx[1])
                t2_n, set_n, set_ast = int(bx[5]), int(bx[21]), int(bx[22])
                stuff, blk = int(bx[8]), int(bx[9])
                aces, srv_err = int(bx[10]), int(bx[12])
                rcv, dig = int(bx[13]), int(bx[14])

                tm_att += att
                tm_sets += set_n + t2_n
                tm_blk += blk
                tm_dig += dig
                tm_rcv += rcv

                srv_sig = float(ep[4]) if ep is not None else (aces - 0.8 * srv_err)
                sigs.append([
                    (kills + 0.35 * att) / ral,
                    (set_ast + 0.35 * set_n + 0.5 * t2_n) / ral,
                    (stuff + 0.4 * blk) / ral,
                    srv_sig / ral,
                    dig / ral,
                    rcv / ral,
                ])

            axis_bounds: list[tuple[float, float] | None] = []
            for ai in range(6):
                col = [s[ai] for s in sigs]
                mn = min(col)
                mx = max(col)
                if (mx - mn) > 1e-9 and (ai != 2 or tm_blk > 0):
                    axis_bounds.append((mn, mx - mn))
                else:
                    axis_bounds.append(None)

            for (pid, ral, bx, _ep), sig in zip(team, sigs):
                if pid < 0 or pid >= n_players:
                    continue
                p_win_map = player_accs[pid]
                if p_win_map is None:
                    p_win_map = {}
                    player_accs[pid] = p_win_map

                kills, att = int(bx[0]), int(bx[1])
                sets_tot, set_ast = int(bx[21]) + int(bx[5]), int(bx[22])
                stuff, blk = int(bx[8]), int(bx[9])
                aces, srv, srv_err = int(bx[10]), int(bx[11]), int(bx[12])
                rcv, dig = int(bx[13]), int(bx[14])

                for w_key in active_wins:
                    acc = p_win_map.get(w_key)
                    if acc is None:
                        acc = _new_acc()
                        p_win_map[w_key] = acc
                    acc["g"] += 1
                    acc["ral"] += ral
                    acc["kills"] += kills
                    acc["att"] += att
                    acc["tm_att"] += tm_att
                    acc["sets"] += sets_tot
                    acc["ast"] += set_ast
                    acc["tm_sets"] += tm_sets
                    if tm_blk > 0:
                        acc["blk_g"] += 1
                        acc["blk"] += blk
                        acc["stuff"] += stuff
                        acc["tm_blk"] += tm_blk
                    acc["aces"] += aces
                    acc["srv"] += srv
                    acc["srv_err"] += srv_err
                    acc["dig"] += dig
                    acc["tm_dig"] += tm_dig
                    acc["rcv"] += rcv
                    acc["tm_rcv"] += tm_rcv
                    for ai, bnd in enumerate(axis_bounds):
                        if bnd is not None:
                            mn, span = bnd
                            acc["sum_r"][ai] += 100.0 * (sig[ai] - mn) / span
                            acc["cnt_r"][ai] += 1

    out: list[dict[str, list[Any]] | None] = [None] * n_players
    for pid, p_win_map in enumerate(player_accs):
        if not p_win_map:
            continue
        packed: dict[str, list[Any]] = {}
        for w_key, _ in RADAR_WINDOWS:
            acc = p_win_map.get(w_key)
            if acc is not None:
                row = _pack_acc(acc)
                if row is not None:
                    packed[w_key] = row
        if packed:
            out[pid] = packed
    return out
