"""Per-player windowed team-relative 6-axis hexagon radar grounded in advanced role metrics.

All 6 axes use OOF advanced residuals (Spiker Eff, Setter Eff, Block Eff, Serve Eff,
Dig Eff, Receive Eff) compared directly against the player's own teammates across
matched games in each window (7d, 14d, 30d, all).
"""

from __future__ import annotations

import datetime as dt
import math
from typing import Any

import numpy as np

import pbp_arrays as pa

# Ordered clockwise from top: Spiking, Setting, Blocking, Serving, Digging, Receiving.
RADAR_AXES: tuple[str, ...] = ("spk", "set", "blk", "srv", "dig", "rcv")
RADAR_WINDOWS: tuple[tuple[str, int | None], ...] = (
    ("7d", 7),
    ("14d", 14),
    ("30d", 30),
    ("all", None),
)
# Empirical-Bayes prior counts (n) matching role leaderboard shrinkage, empirical
# vs-teammate efficiency stds under those priors, and volume-share smoothing priors.
AXIS_PRIOR_N: tuple[float, ...] = (40.0, 80.0, 60.0, 40.0, 50.0, 50.0)
AXIS_EFF_STD: tuple[float, ...] = (3.8, 1.6, 3.2, 3.3, 1.8, 1.7)
AXIS_VOL_PRIOR: tuple[float, ...] = (3.0, 3.0, 1.5, 3.0, 3.0, 3.0)
SERVE_AXIS_IDX = 3
ROLE_EFF_WEIGHT = 0.45
ROLE_TANH_DIV = 1.65
SERVE_TANH_DIV = 1.50
RADAR_AMP = 44.0
MIN_TEAMMATE_RALLIES = 5
MIN_TEAM_SIZE = 2
FAULT_REASONS: frozenset[str] = frozenset({"line fault", "illegal attack on serve", "serve foul", "foot fault", "four touches"})


def _parse_match_ts(ts_str: str) -> float:
    s = str(ts_str).strip()
    if len(s) >= 19:
        return dt.datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=dt.timezone.utc).timestamp()
    if len(s) >= 16:
        return dt.datetime.strptime(s[:16], "%Y-%m-%d %H:%M").replace(tzinfo=dt.timezone.utc).timestamp()
    if len(s) >= 10:
        return dt.datetime.strptime(s[:10], "%Y-%m-%d").replace(tzinfo=dt.timezone.utc).timestamp()
    raise ValueError(f"Unrecognized match timestamp format: {ts_str!r}")


def _r1(val: float) -> float:
    if not math.isfinite(val):
        raise ValueError(f"Non-finite radar value: {val!r}")
    return round(val, 1)


def _scale_z(z: float, div: float) -> int:
    return int(round(50.0 + RADAR_AMP * math.tanh(z / div)))


def _new_adv_acc() -> dict[str, Any]:
    return {
        "g": 0,
        "own_d": [0.0] * 6,
        "own_n": [0] * 6,
        "tm_d": [0.0] * 6,
        "tm_n": [0] * 6,
        "eq_n": [0.0] * 6,
        "team_n": [0] * 6,
        "snum": [0.0] * 6,
        "sden": [0] * 6,
    }


def _pack_adv_acc(acc: dict[str, Any]) -> list[Any] | None:
    g = int(acc["g"])
    if g <= 0:
        return None
    scaled: list[int | None] = [None] * 6
    raw: list[float | None] = [None] * 6
    stats: list[list[Any] | None] = [None] * 6
    any_ok = False
    for ai in range(6):
        n = int(acc["own_n"][ai])
        if n <= 0:
            continue
        any_ok = True
        k = AXIS_PRIOR_N[ai]
        own_eff = 100.0 * float(acc["own_d"][ai]) / (n + k)
        tn = int(acc["tm_n"][ai])
        tm_eff = (100.0 * float(acc["tm_d"][ai]) / (tn + k)) if tn > 0 else 0.0
        vs_tm = own_eff - tm_eff
        eq_n = float(acc["eq_n"][ai])
        team_n = int(acc["team_n"][ai])
        if ai == SERVE_AXIS_IDX or eq_n <= 0.0:
            scaled[ai] = _scale_z(vs_tm / AXIS_EFF_STD[ai], SERVE_TANH_DIV)
            share_pct: int | None = None
        else:
            pv = AXIS_VOL_PRIOR[ai]
            vol_ratio = (n + pv) / (eq_n + pv)
            z = math.log2(vol_ratio) + ROLE_EFF_WEIGHT * (vs_tm / AXIS_EFF_STD[ai])
            scaled[ai] = _scale_z(z, ROLE_TANH_DIV)
            share_pct = int(round(100.0 * n / team_n)) if team_n > 0 else None
        raw[ai] = _r1(vs_tm)
        sden = int(acc["sden"][ai])
        sec_pct = _r1(100.0 * float(acc["snum"][ai]) / sden) if sden > 0 else None
        stats[ai] = [_r1(own_eff), _r1(vs_tm), sec_pct, n, share_pct]
    if not any_ok:
        return None
    return [g, scaled, raw, stats]


def compute_player_radars_adv(
    n_players: int,
    matches: list[Any],
    match_grades: dict[str, list[list[Any]]],
    packed: pa.PackedRallies | None,
    match_to_sess: dict[int, int] | None,
    mmr_key_to_idx: dict[str, int],
    role_code: np.ndarray | None,
    role_delta: np.ndarray | None,
    radar_ev: dict[str, Any] | None,
) -> list[dict[str, list[Any]] | None]:
    """Compute windowed 6-axis advanced-metric team-relative player radars."""
    if (
        n_players <= 0
        or not matches
        or not match_grades
        or packed is None
        or not packed.n_c
        or not match_to_sess
        or role_code is None
        or role_delta is None
    ):
        return compute_player_radars(n_players, matches, match_grades)

    p = packed
    n_sess = len(p.sess_names)
    n_pid = p.n_pid
    pid_to_mmr = np.array([mmr_key_to_idx.get(k, -1) for k in p.pid_keys], dtype=np.int32)
    sess_to_mi = np.full(n_sess, -1, dtype=np.int32)
    for mi, si in match_to_sess.items():
        if 0 <= si < n_sess:
            sess_to_mi[si] = mi

    # Map each match -> {mmr_idx: team_ab} for qualified match participants (ral >= MIN_TEAMMATE_RALLIES).
    match_ts: list[float] = [
        float(m.ts) if hasattr(m, "ts") else _parse_match_ts(m[0]) for m in matches
    ]
    max_ts = max(match_ts)
    cutoffs: list[tuple[str, float]] = [
        (w_key, (max_ts - days * 86400.0) if days is not None else -math.inf)
        for w_key, days in RADAR_WINDOWS
    ]
    match_team: dict[int, dict[int, int]] = {}
    for mi in match_to_sess:
        rows = match_grades.get(str(mi))
        if not rows:
            continue
        tmap: dict[int, int] = {}
        side_cnt = [0, 0]
        for r in rows:
            midx = int(r[1])
            ral = int(r[3] or 0)
            ab = int(r[2])
            if 0 <= midx < n_players and ral >= MIN_TEAMMATE_RALLIES and ab in (0, 1):
                tmap[midx] = ab
                side_cnt[ab] += 1
        if side_cnt[0] >= MIN_TEAM_SIZE or side_cnt[1] >= MIN_TEAM_SIZE:
            match_team[mi] = tmap

    if not match_team:
        return [None] * n_players

    # Per-(mi, mmr_idx) advanced accumulators: [d0..5, n0..5, snum0..5, sden0..5]
    per_mp: dict[int, dict[int, list[Any]]] = {
        mi: {midx: [[0.0] * 6, [0] * 6, [0.0] * 6, [0] * 6] for midx in tmap}
        for mi, tmap in match_team.items()
    }

    def _add_axis(
        ai: int,
        c_mi: np.ndarray,
        c_mmr: np.ndarray,
        d_vals: np.ndarray,
        snum_vals: np.ndarray,
        sden_vals: np.ndarray,
    ) -> None:
        ok = (c_mi >= 0) & (c_mmr >= 0) & np.isfinite(d_vals)
        if not ok.any():
            return
        mi_v = c_mi[ok]
        mp_v = c_mmr[ok]
        dv = d_vals[ok]
        snv = snum_vals[ok]
        sdv = sden_vals[ok]
        keys = mi_v.astype(np.int64) * n_players + mp_v
        u_k, inv = np.unique(keys, return_inverse=True)
        u_d = np.bincount(inv, weights=dv, minlength=u_k.size)
        u_n = np.bincount(inv, minlength=u_k.size)
        u_sn = np.bincount(inv, weights=snv, minlength=u_k.size)
        u_sd = np.bincount(inv, weights=sdv, minlength=u_k.size)
        for j in range(u_k.size):
            mi_j = int(u_k[j] // n_players)
            mp_j = int(u_k[j] % n_players)
            md = per_mp.get(mi_j)
            if md is None:
                continue
            slot = md.get(mp_j)
            if slot is None:
                continue
            slot[0][ai] += float(u_d[j])
            slot[1][ai] += int(u_n[j])
            slot[2][ai] += float(u_sn[j])
            slot[3][ai] += int(u_sd[j])

    c_mi_all = sess_to_mi[p.r_sess[p.c_rally]]
    c_mmr_all = np.where(p.c_pid >= 0, pid_to_mmr[np.clip(p.c_pid, 0, max(n_pid - 1, 0))], -1)
    blk_id = p.kind_to_id.get("block", -1)
    rsn_fault = np.array([rn in FAULT_REASONS for rn in p.r_reason_names], dtype=bool)

    # 0: Spiking (role_code == 3) -> A-Eff + True Hit %
    m_spk = (role_code == 3) & (c_mi_all >= 0) & (c_mmr_all >= 0)
    if m_spk.any():
        ci = np.flatnonzero(m_spk)
        won = p.c_won[ci] == 1.0
        last = p.c_is_last[ci]
        pen = p.c_is_penult[ci]
        flt = rsn_fault[p.r_reason_id[p.c_rally[ci]]]
        is_kill = last & won & (~flt)
        is_err = (last & (~won)) | (pen & (p.c_next_side[ci] != p.c_side[ci]) & (p.c_next_kind[ci] == blk_id) & (~won))
        _add_axis(
            0, c_mi_all[ci], c_mmr_all[ci], role_delta[ci],
            is_kill.astype(np.float64) - is_err.astype(np.float64),
            np.ones(ci.size, dtype=np.float64),
        )

    # 1: Setting (role_code == 2) -> S-Eff + Attackable %
    m_set = (role_code == 2) & (c_mi_all >= 0) & (c_mmr_all >= 0)
    if m_set.any():
        ci = np.flatnonzero(m_set)
        sg = p.c_sg[ci]
        is_att = (
            (sg == pa.SG_ID["S_att"])
            | (sg == pa.SG_ID["S_win"])
            | (sg == pa.SG_ID["D_win"])
            | (sg == pa.SG_ID["D_alive"])
        )
        _add_axis(
            1, c_mi_all[ci], c_mmr_all[ci], role_delta[ci],
            is_att.astype(np.float64), np.ones(ci.size, dtype=np.float64),
        )

    # 2: Blocking (radar_ev["blk"]) -> Block Eff + Stuff %
    if radar_ev and "blk" in radar_ev:
        idx_b, db, is_stuff = radar_ev["blk"]
        if idx_b.size:
            _add_axis(
                2, c_mi_all[idx_b], c_mmr_all[idx_b], db,
                is_stuff.astype(np.float64), np.ones(idx_b.size, dtype=np.float64),
            )

    # 3: Serving (radar_ev["srv"]) -> Serve Eff + Disrupt % (zero Aces!)
    if radar_ev and "srv" in radar_ev:
        ri_arr, tot_res, has_rcv_arr, is_clean_att_arr, _is_err_arr = radar_ev["srv"]
        if ri_arr.size:
            c0_arr = p.r_starts[ri_arr]
            disr_num = (has_rcv_arr & (~is_clean_att_arr)).astype(np.float64)
            _add_axis(
                3, sess_to_mi[p.r_sess[ri_arr]], c_mmr_all[c0_arr], tot_res,
                disr_num, has_rcv_arr.astype(np.float64),
            )

    # 4 & 5: Digging (non-serve) & Receiving (serve) (role_code == 1) -> Dig Eff / Receive Eff + Pass-to-atk %
    m_lib = (role_code == 1) & (c_mi_all >= 0) & (c_mmr_all >= 0)
    if m_lib.any():
        ci = np.flatnonzero(m_lib)
        is_sr = (p.c_pos[ci] == 1) & p.r_is_serve[p.c_rally[ci]]
        is_g3 = (p.c_pg[ci] == pa.PG_ID["G3_insys_att"]).astype(np.float64)
        ones_l = np.ones(ci.size, dtype=np.float64)
        if (~is_sr).any():
            di = ~is_sr
            _add_axis(4, c_mi_all[ci[di]], c_mmr_all[ci[di]], role_delta[ci[di]], is_g3[di], ones_l[di])
        if is_sr.any():
            si_m = is_sr
            _add_axis(5, c_mi_all[ci[si_m]], c_mmr_all[ci[si_m]], role_delta[ci[si_m]], is_g3[si_m], ones_l[si_m])

    # Aggregate into per-player, per-window accumulators with exact teammate-excluding sums.
    player_accs: list[dict[str, dict[str, Any]] | None] = [None] * n_players
    for mi, tmap in match_team.items():
        ts = match_ts[mi]
        active_wins = [w_key for w_key, cut in cutoffs if ts >= cut]
        if not active_wins:
            continue
        md = per_mp[mi]
        # Team totals per side (0, 1)
        by_ab: list[list[int]] = [[], []]
        for midx, ab in tmap.items():
            by_ab[ab].append(midx)
        for ab in (0, 1):
            members = by_ab[ab]
            if len(members) < MIN_TEAM_SIZE:
                continue
            tot_d = [0.0] * 6
            tot_n = [0] * 6
            for midx in members:
                od, on, _, _ = md[midx]
                for ai in range(6):
                    tot_d[ai] += od[ai]
                    tot_n[ai] += on[ai]
            k_m = float(len(members))
            for midx in members:
                od, on, osn, osd = md[midx]
                p_map = player_accs[midx]
                if p_map is None:
                    p_map = {}
                    player_accs[midx] = p_map
                for w_key in active_wins:
                    acc = p_map.get(w_key)
                    if acc is None:
                        acc = _new_adv_acc()
                        p_map[w_key] = acc
                    acc["g"] += 1
                    for ai in range(6):
                        acc["own_d"][ai] += od[ai]
                        acc["own_n"][ai] += on[ai]
                        acc["tm_d"][ai] += tot_d[ai] - od[ai]
                        acc["tm_n"][ai] += tot_n[ai] - on[ai]
                        acc["eq_n"][ai] += tot_n[ai] / k_m
                        acc["team_n"][ai] += tot_n[ai]
                        acc["snum"][ai] += osn[ai]
                        acc["sden"][ai] += osd[ai]

    out: list[dict[str, list[Any]] | None] = [None] * n_players
    for pid, p_map in enumerate(player_accs):
        if not p_map:
            continue
        packed_w: dict[str, list[Any]] = {}
        for w_key, _ in RADAR_WINDOWS:
            acc = p_map.get(w_key)
            if acc is not None:
                row = _pack_adv_acc(acc)
                if row is not None:
                    packed_w[w_key] = row
        if packed_w:
            out[pid] = packed_w
    return out


def compute_player_radars(
    n_players: int,
    matches: list[list[Any]],
    match_grades: dict[str, list[list[Any]]],
) -> list[dict[str, list[Any]] | None]:
    """Fallback radar from match_grades when packed per-contact arrays are unavailable."""
    if n_players <= 0 or not matches or not match_grades:
        return [None] * max(0, n_players)
    match_ts: list[float] = [_parse_match_ts(m[0]) for m in matches]
    max_ts = max(match_ts)
    cutoffs = [(w, (max_ts - d * 86400.0) if d is not None else -math.inf) for w, d in RADAR_WINDOWS]
    player_accs: list[dict[str, dict[str, Any]] | None] = [None] * n_players

    for mi, ts in enumerate(match_ts):
        rows = match_grades.get(str(mi))
        if not rows:
            continue
        active_wins = [w for w, c in cutoffs if ts >= c]
        if not active_wins:
            continue
        by_side: dict[int, list[tuple[int, list[float], list[int], list[float], list[int]]]] = {}
        for r in rows:
            midx = int(r[1])
            ral = int(r[3] or 0)
            if not (0 <= midx < n_players) or ral < MIN_TEAMMATE_RALLIES:
                continue
            bx = r[21].get("bx") if (len(r) > 21 and isinstance(r[21], dict)) else None
            ep = r[21].get("ep") if (len(r) > 21 and isinstance(r[21], dict)) else None
            od, on, osn, osd = [0.0] * 6, [0] * 6, [0.0] * 6, [0] * 6
            if r[5] is not None and int(r[6] or 0) > 0:
                n0 = int(r[6]); od[0] = float(r[5]) * n0 / 100.0; on[0] = n0
                if bx and len(bx) >= 4:
                    osn[0] = float(int(bx[0]) - int(bx[2]) - int(bx[3])); osd[0] = max(1, int(bx[1]))
            if r[7] is not None and int(r[8] or 0) > 0:
                n1 = int(r[8]); od[1] = float(r[7]) * n1 / 100.0; on[1] = n1
            if r[11] is not None and int(r[12] or 0) > 0:
                n2 = int(r[12]); od[2] = float(r[11]); on[2] = n2
                if bx and len(bx) >= 10:
                    osn[2] = float(int(bx[8])); osd[2] = max(1, int(bx[9]))
            if ep and len(ep) >= 12 and int(ep[11] or 0) > 0:
                n3 = int(ep[11]); od[3] = float(ep[4]); on[3] = n3
            by_side.setdefault(int(r[2]), []).append((midx, od, on, osn, osd))
        for team in by_side.values():
            if len(team) < MIN_TEAM_SIZE:
                continue
            tot_d = [sum(x[1][ai] for x in team) for ai in range(6)]
            tot_n = [sum(x[2][ai] for x in team) for ai in range(6)]
            k_m = float(len(team))
            for midx, od, on, osn, osd in team:
                pm = player_accs[midx]
                if pm is None:
                    pm = {}
                    player_accs[midx] = pm
                for w in active_wins:
                    acc = pm.get(w)
                    if acc is None:
                        acc = _new_adv_acc()
                        pm[w] = acc
                    acc["g"] += 1
                    for ai in range(6):
                        acc["own_d"][ai] += od[ai]; acc["own_n"][ai] += on[ai]
                        acc["tm_d"][ai] += tot_d[ai] - od[ai]; acc["tm_n"][ai] += tot_n[ai] - on[ai]
                        acc["eq_n"][ai] += tot_n[ai] / k_m; acc["team_n"][ai] += tot_n[ai]
                        acc["snum"][ai] += osn[ai]; acc["sden"][ai] += osd[ai]
    out: list[dict[str, list[Any]] | None] = [None] * n_players
    for pid, pm in enumerate(player_accs):
        if not pm:
            continue
        pw = {w: row for w, _ in RADAR_WINDOWS if (acc := pm.get(w)) is not None and (row := _pack_adv_acc(acc)) is not None}
        if pw:
            out[pid] = pw
    return out
