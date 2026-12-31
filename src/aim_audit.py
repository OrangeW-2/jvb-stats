"""Cursor-aim repeat and physics invariant auditor for Just Volleyball `.vbr` replays & corpus DB.

Supports both:
- Site-wide Silver SQLite corpus (`--db jvb.sqlite`, using `snap_ver >= 5` aim tuples + `events_json`/`snaps_json`)
- Local raw `.vbr` replay directories (`--vbr-dir`, extracting `snap_ver = 5` snaps directly)

Legitimate in-game aim-assist boundaries verified from `game/core/input_collector.gd`:
- `_clamp_aim`: `|x| = hw + 1.5` (assist) or `hw + 9.5` (free), `|z| = hl + 2.5` or `hl + 10.5`
- `_open_court` 4x5 gamepad grid: `x in lerpf(-(hw-1.2), hw-1.2, j/4)`, `z in lerpf(2.2, hl-1.5, i/3)`
- `_safe_serve` box: `|x| = hw - 0.8`, `z in {2.5, hl - 1.2}`
"""

from __future__ import annotations

import argparse
from bisect import bisect_left
from collections import Counter, defaultdict
import json
import math
import pathlib
import sqlite3
from typing import Any

import vbr_pbp
import vbr_reader
import vbr_snaps
import vbr_spatial

# Exact decomp invariant ceilings (game/ball/ball_physics.gd, game/net/audit.gd, game/core/rules.gd).
MAX_CURVE_ACCEL = 12.1
MAX_PLAYER_Y = 5.8
MAX_BURST_STRENGTH = 2.11
MAX_IN_RALLY_SPEED = 20.5
MIN_TELEPORT_DT_S = 0.20
MAX_TELEPORT_DT_S = 1.00
MIN_TELEPORT_DIST_M = 4.5
CHEST_HEIGHT_M = 1.1
MAX_CONTACT_REACH_M = 4.2
AIM_MATCH_MAX_DT_S = 0.05
GRID_TOL_M = 0.025


def is_legit_aim_assist_spot(ax: float, az: float, hw: float, hl: float, kind: str) -> bool:
    """Return True if `(ax, az)` lies on a built-in `input_collector.gd` clamp or 4x5 assist grid."""
    aax = abs(ax)
    # _clamp_aim outer bounds (assisted: +1.5/+2.5, unassisted: +9.5/+10.5).
    if any(abs(aax - b) <= GRID_TOL_M for b in (hw + 1.5, hw + 9.5)):
        return True
    if any(abs(abs(az) - b) <= GRID_TOL_M for b in (hl + 2.5, hl + 10.5)):
        return True
    # _open_court 4x5 gamepad aim-assist grid.
    xw = max(hw - 1.2, 0.5)
    xs = [-xw + 2.0 * xw * (j / 4.0) for j in range(5)]
    if any(abs(ax - gx) <= GRID_TOL_M for gx in xs):
        lo_z, hi_z = (3.0, min(hl - 2.5, 9.5)) if kind == "serve" else (2.2, hl - 1.5)
        zs = [lo_z + (hi_z - lo_z) * (i / 3.0) for i in range(4)]
        if any(abs(az - gz) <= GRID_TOL_M for gz in zs):
            return True
    # _safe_serve bounds.
    if kind == "serve":
        if abs(aax - (hw - 0.8)) <= GRID_TOL_M or abs(az - (hl - 1.2)) <= GRID_TOL_M or abs(az - 2.5) <= GRID_TOL_M:
            return True
    return False


def is_non_game_edge_snap(ax: float, az: float, hw: float, hl: float, kind: str) -> bool:
    """Detect non-vanilla boundary clamps such as `±(hw+0.40)`/`hl+0.40` or exact `(±hw, hl)` serves."""
    aax = abs(ax)
    if kind == "attack":
        return abs(aax - (hw + 0.4)) <= 0.015 or abs(az - (hl + 0.4)) <= 0.015
    if kind == "serve":
        return (abs(aax - hw) <= 0.015 and abs(az - hl) <= 0.015) or abs(aax - (hw + 0.4)) <= 0.015 or abs(az - (hl + 0.4)) <= 0.015
    return False


def _match_snap_aim(
    snaps: list[list[Any]],
    snap_ts: list[float],
    ct: float,
    bp: list[float],
    slot_hint: int | None = None,
) -> tuple[float, float] | None:
    """Return `(ax, az)` for the contact hitter from a `snap_ver >= 5` `'c'`/`'b'` snap."""
    idx = bisect_left(snap_ts, ct)
    best_sn: list[Any] | None = None
    best_dt = AIM_MATCH_MAX_DT_S
    for j in (idx - 1, idx, idx + 1):
        if 0 <= j < len(snaps) and snaps[j][1] in ("c", "b"):
            dt = abs(snap_ts[j] - ct)
            if dt < best_dt:
                best_dt = dt
                best_sn = snaps[j]
    if best_sn is None:
        return None
    plys = best_sn[9]
    if slot_hint is not None:
        for pl in plys:
            if int(pl[0]) == slot_hint and len(pl) >= 8:
                return (float(pl[6]), float(pl[7]))
    best_pl: list[Any] | None = None
    best_d = 3.5
    for pl in plys:
        if len(pl) < 8 or pl[2] is None or float(pl[2]) <= vbr_snaps.SNAP_HIDE_Y:
            continue
        dd = math.hypot(float(pl[1]) - bp[0], float(pl[3]) - bp[2])
        if dd < best_d:
            best_d = dd
            best_pl = pl
    return (float(best_pl[6]), float(best_pl[7])) if best_pl is not None else None


def _audit_replay_into(
    rk: str,
    fname: str,
    meta: dict[str, Any],
    slots: list[dict[str, Any]],
    events: list[dict[str, Any]],
    snaps: list[list[Any]],
    aim_records: dict[str, dict[str, list[tuple[float, float, bool, bool, str]]]],
    invariants: dict[str, list[Any]],
    player_filter: str | None = None,
) -> None:
    if not meta.get("online", True) or meta.get("practice", False):
        return
    hw = float(meta.get("half_w") or vbr_spatial.DEFAULT_COURT_HW.get(int(meta.get("team_size") or 4), 7.0))
    hl = float(meta.get("half_l") or vbr_spatial.DEFAULT_COURT_HL.get(int(meta.get("team_size") or 4), 12.8))
    dur = float(meta.get("duration") or 0.0)
    slot_names = {i: str(s.get("name") or f"s{i}") for i, s in enumerate(slots) if isinstance(s, dict)}
    point_ts = sorted(float(e["t"]) for e in events if e.get("k") == "point" and e.get("t") is not None)

    # 1. Raw burst strength ceiling check.
    for ev in events:
        if ev.get("k") == "burst":
            d = ev.get("d") or {}
            pw = d.get("s")
            if isinstance(pw, (int, float)) and pw > MAX_BURST_STRENGTH:
                invariants["power_cap"].append((round(float(pw), 4), rk, ev.get("t")))

    if not snaps:
        return

    rallies = vbr_pbp.reconstruct_vbr_session_rallies(fname, 0.0, meta, slots, events, {}, {})
    # Build live-rally windows [start_t, end_t] so between-point serve resets never trigger speed_cap.
    rally_wins: list[tuple[float, float]] = []
    for r in rallies:
        cs = [float(c["t"]) for c in (r.get("contacts") or ()) if c.get("t") is not None]
        if not cs:
            continue
        t0, t_last = cs[0], cs[-1]
        pi = bisect_left(point_ts, t_last - 0.01)
        t1 = point_ts[pi] if pi < len(point_ts) else (t_last + 3.0)
        if t1 > t0:
            rally_wins.append((t0, t1))
    rally_starts = [w[0] for w in rally_wins]

    def _rally_idx(ts: float) -> int:
        ri = bisect_left(rally_starts, ts + 0.001) - 1
        if 0 <= ri < len(rally_wins) and rally_wins[ri][0] - 0.01 <= ts <= rally_wins[ri][1] - 0.05:
            return ri
        return -1

    # 2. Snap-level physics ceilings (spin, jump y, stamina, live in-rally speed).
    prev_pos: dict[int, tuple[float, float, float, int]] = {}
    has_aim_snaps = False
    for sn in snaps:
        st, sk = float(sn[0]), str(sn[1])
        # Skip VBR ring-buffer-clamped timestamps (pre-fix uploads attach late events to stale frames at duration).
        if dur > 100.0 and abs(st - dur) < 0.05:
            continue
        by, spin, plys = sn[3], sn[8], sn[9]
        if spin is not None and abs(float(spin)) > MAX_CURVE_ACCEL:
            invariants["spin_cap"].append((round(float(spin), 2), rk, st))
        live_ri = _rally_idx(st) if (by is not None and float(by) > 0.25) else -1
        for pl in plys:
            if len(pl) >= 8:
                has_aim_snaps = True
            sl = int(pl[0])
            px, py, pz, fl, stam = float(pl[1]), float(pl[2]), float(pl[3]), int(pl[4]), int(pl[5])
            if py > MAX_PLAYER_Y:
                invariants["jump_y"].append((round(py, 2), slot_names.get(sl, str(sl)), rk, st))
            if stam < 0 or stam > 63:
                invariants["stamina_range"].append((stam, slot_names.get(sl, str(sl)), rk, st))
            if live_ri >= 0 and sk in ("c", "b") and sl in prev_pos and st >= 1.5:
                pt, ox, oz, pri = prev_pos[sl]
                dt = st - pt
                if pri == live_ri and MIN_TELEPORT_DT_S <= dt <= MAX_TELEPORT_DT_S:
                    dd = math.hypot(px - ox, pz - oz)
                    if dd >= MIN_TELEPORT_DIST_M and (dd / dt) > MAX_IN_RALLY_SPEED:
                        invariants["speed_cap"].append((round(dd / dt, 1), round(dd, 2), round(dt, 3), slot_names.get(sl, str(sl)), rk, st))
            if live_ri >= 0:
                prev_pos[sl] = (st, px, pz, live_ri)
            else:
                prev_pos.pop(sl, None)

    # 3. Contact-level reach, burnout-bypass, and cursor-aim audit.
    snap_ts = [float(s[0]) for s in snaps]
    for r in rallies:
        for c in r.get("contacts") or ():
            nm = str(c.get("name") or "")
            if player_filter and player_filter not in nm.lower():
                continue
            kind = str(c.get("kind") or "")
            ct, bp = c.get("t"), c.get("p")
            if ct is None or not isinstance(bp, (list, tuple)) or len(bp) != 3:
                continue
            ctf = float(ct)
            if dur > 100.0 and abs(ctf - dur) < 0.05:
                continue
            # Match contact snap for burnout bypass and reach checks.
            idx = bisect_left(snap_ts, ctf)
            csn = None
            bdt = 0.035
            for j in (idx - 1, idx, idx + 1):
                if 0 <= j < len(snaps) and snaps[j][1] in ("c", "b") and abs(snap_ts[j] - ctf) < bdt:
                    bdt = abs(snap_ts[j] - ctf)
                    csn = snaps[j]
            if (
                csn is not None
                and csn[2] is not None
                and csn[3] is not None
                and csn[4] is not None
                and float(csn[3]) > 0.25
            ):
                # Guard against network lag spikes / stale frames where snap ball diverges from burst ball.
                sync_d = math.sqrt((float(csn[2]) - bp[0]) ** 2 + (float(csn[3]) - bp[1]) ** 2 + (float(csn[4]) - bp[2]) ** 2)
                if sync_d <= 1.2:
                    best_d = 999.0
                    best_pl = None
                    for pl in csn[9]:
                        dd = math.sqrt((float(pl[1]) - bp[0]) ** 2 + (float(pl[2]) + CHEST_HEIGHT_M - bp[1]) ** 2 + (float(pl[3]) - bp[2]) ** 2)
                        if dd < best_d:
                            best_d = dd
                            best_pl = pl
                    if best_pl is not None:
                        # Post-contact snaps capture dive-triggered burnout on shanks/digs/sets; flag only jump-attacks/serves.
                        if kind in ("attack", "serve") and (int(best_pl[4]) & vbr_snaps.SNAP_FLAG_BURNOUT):
                            invariants["burnout_touch"].append((kind, nm, rk, ctf))
                        if kind in ("attack", "dig", "receive", "set") and best_d > MAX_CONTACT_REACH_M:
                            invariants["reach_cap"].append((round(best_d, 2), kind, nm, rk, ctf))
            if has_aim_snaps and kind in ("attack", "serve"):
                aim = _match_snap_aim(snaps, snap_ts, ctf, bp)
                if aim is None:
                    continue
                sgn = 1.0 if bp[2] < 0.0 else -1.0
                nax, naz = round(aim[0] * sgn, 2), round(aim[1] * sgn, 2)
                is_assist = is_legit_aim_assist_spot(nax, naz, hw, hl, kind)
                is_edge = is_non_game_edge_snap(nax, naz, hw, hl, kind)
                aim_records[nm][kind].append((nax, naz, is_assist, is_edge, rk))


def summarize_audit(
    aim_records: dict[str, dict[str, list[tuple[float, float, bool, bool, str]]]],
    invariants: dict[str, list[Any]],
    *,
    min_spikes: int = 15,
) -> dict[str, Any]:
    """Build ranked suspicious-aim and physics-invariant summary."""
    flagged_aim: list[dict[str, Any]] = []
    for nm, by_kind in aim_records.items():
        atks = by_kind.get("attack") or []
        srvs = by_kind.get("serve") or []
        if len(atks) < min_spikes and len(srvs) < min_spikes:
            continue
        non_assist_atks = [(x[0], x[1]) for x in atks if not x[2]]
        cnt_atk = Counter(non_assist_atks)
        rep_atk = sum(v for v in cnt_atk.values() if v >= 2)
        edge_atk = sum(1 for x in atks if x[3])
        assist_atk = sum(1 for x in atks if x[2])
        non_assist_srvs = [(x[0], x[1]) for x in srvs if not x[2]]
        cnt_srv = Counter(non_assist_srvs)
        rep_srv = sum(v for v in cnt_srv.values() if v >= 2)
        edge_srv = sum(1 for x in srvs if x[3])
        max_mult = max((cnt_atk.most_common(1)[0][1] if cnt_atk else 0), (cnt_srv.most_common(1)[0][1] if cnt_srv else 0))
        rep_rate = rep_atk / max(1, len(atks))
        srv_rep_rate = rep_srv / max(1, len(srvs))
        edge_rate = (edge_atk + edge_srv) / max(1, len(atks) + len(srvs))
        if (
            (rep_atk >= 3 and rep_rate >= 0.03)
            or (rep_srv >= 3 and srv_rep_rate >= 0.03)
            or max_mult >= 3
            or ((edge_atk + edge_srv) >= 4 and edge_rate >= 0.12)
        ):
            flagged_aim.append({
                "player": nm,
                "attacks": len(atks),
                "atk_repeat_cnt": rep_atk,
                "atk_repeat_pct": round(100.0 * rep_rate, 1),
                "atk_edge_snap": edge_atk,
                "atk_assist_grid": assist_atk,
                "serves": len(srvs),
                "srv_repeat_cnt": rep_srv,
                "srv_edge_snap": edge_srv,
                "top_atk_spots": [(list(pt), c) for pt, c in cnt_atk.most_common(4) if c >= 2],
                "top_srv_spots": [(list(pt), c) for pt, c in cnt_srv.most_common(3) if c >= 2],
            })
    flagged_aim.sort(key=lambda r: (-(r["atk_repeat_cnt"] + r["srv_repeat_cnt"]), -r["atk_edge_snap"]))
    return {
        "players_with_aim": len(aim_records),
        "flagged_aim": flagged_aim,
        "invariants": {k: {"count": len(v), "top": sorted(v, reverse=True)[:8]} for k, v in invariants.items()},
    }


def audit_sqlite(db_path: pathlib.Path, *, player_filter: str | None = None, min_spikes: int = 15, limit: int = 0) -> dict[str, Any]:
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    sql = "SELECT replay_key, file_name, meta_json, slots_json, events_json, snaps_json FROM vbr_replays WHERE coord_count > 0 ORDER BY mtime_ts DESC"
    if limit > 0:
        sql += f" LIMIT {int(limit)}"
    aim_records: dict[str, dict[str, list[Any]]] = defaultdict(lambda: defaultdict(list))
    invariants: dict[str, list[Any]] = defaultdict(list)
    replays_scanned = 0
    aim_replays = 0
    for rk, fn, mj, sj, ej, snj in con.execute(sql):
        meta = json.loads(mj)
        snaps = json.loads(snj) if snj else []
        if player_filter and player_filter not in sj.lower():
            continue
        replays_scanned += 1
        if int(meta.get("snap_ver") or 0) >= vbr_snaps.SNAP_VER_AIM:
            aim_replays += 1
        _audit_replay_into(rk, fn, meta, json.loads(sj), json.loads(ej), snaps, aim_records, invariants, player_filter)
    con.close()
    res = summarize_audit(aim_records, invariants, min_spikes=min_spikes)
    res["replays_scanned"] = replays_scanned
    res["aim_enabled_replays"] = aim_replays
    return res


def audit_vbr_dir(vbr_dir: pathlib.Path, *, player_filter: str | None = None, min_spikes: int = 15) -> dict[str, Any]:
    aim_records: dict[str, dict[str, list[Any]]] = defaultdict(lambda: defaultdict(list))
    invariants: dict[str, list[Any]] = defaultdict(list)
    files = sorted(vbr_dir.glob("*.vbr"))
    replays_scanned = 0
    for fp in files:
        try:
            meta, slots, events = vbr_reader.read_vbr_file_meta_slots_events(fp, extract_snaps=True)
        except Exception:
            continue
        snaps = meta.pop("_snaps", None) or []
        if player_filter and not any(player_filter in str(s.get("name") or "").lower() for s in slots if isinstance(s, dict)):
            continue
        replays_scanned += 1
        _audit_replay_into(fp.name, fp.name, meta, slots, events, snaps, aim_records, invariants, player_filter)
    res = summarize_audit(aim_records, invariants, min_spikes=min_spikes)
    res["replays_scanned"] = replays_scanned
    res["aim_enabled_replays"] = replays_scanned
    return res


def main() -> None:
    ap = argparse.ArgumentParser(description="Audit `.vbr` replays or SQLite corpus for cursor-aim macros and physics violations.")
    src_g = ap.add_mutually_exclusive_group(required=True)
    src_g.add_argument("--db", type=pathlib.Path, help="Path to Silver SQLite database (jvb.sqlite)")
    src_g.add_argument("--vbr-dir", type=pathlib.Path, help="Directory of raw local .vbr replays")
    ap.add_argument("--player", type=str, default=None, help="Case-insensitive player name substring filter")
    ap.add_argument("--min-spikes", type=int, default=15, help="Minimum attacks/serves to evaluate aim repeats")
    ap.add_argument("--limit", type=int, default=0, help="Optional max recent DB replays to scan (0=all)")
    ap.add_argument("--json", action="store_true", help="Emit JSON output")
    args = ap.parse_args()
    pf = args.player.lower() if args.player else None
    report = audit_sqlite(args.db, player_filter=pf, min_spikes=args.min_spikes, limit=args.limit) if args.db else audit_vbr_dir(args.vbr_dir, player_filter=pf, min_spikes=args.min_spikes)
    if args.json:
        print(json.dumps(report, indent=2))
        return
    print(f"Scanned {report['replays_scanned']} replays ({report['aim_enabled_replays']} with snap_ver>=5 aim), {report['players_with_aim']} players:")
    print(f"Flagged cursor-aim anomalies: {len(report['flagged_aim'])}")
    for row in report["flagged_aim"][:20]:
        print(
            f"  {row['player']:20s} atk={row['attacks']:3d} rep={row['atk_repeat_cnt']:2d} ({row['atk_repeat_pct']:4.1f}%) "
            f"edge={row['atk_edge_snap']:2d} srv={row['serves']:3d} srep={row['srv_repeat_cnt']:2d} sedge={row['srv_edge_snap']:2d} "
            f"top_atk={row['top_atk_spots']} top_srv={row['top_srv_spots']}"
        )
    print("Physics invariant violations:")
    for k, info in sorted(report["invariants"].items()):
        print(f"  {k:16s}: {info['count']:5d}  top={info['top'][:3]}")


if __name__ == "__main__":
    main()
