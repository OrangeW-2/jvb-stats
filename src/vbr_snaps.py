"""Compact v10 key-moment snapshot extraction and setter set-error ('s') snap classification."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
import json
import math
import pathlib
import sqlite3
from typing import Any

SNAP_FLAG_AIR = 1
SNAP_FLAG_BLOCK_HIT = 2
SNAP_FLAG_DIVE_LOCK = 4
SNAP_FLAG_BLOCK_HIT_OT = 8
SNAP_FLAG_BURNOUT = 16
SNAP_HIDE_Y = -10.0
BALL_HIDE_Y = -50.0
MAX_SNAP_DT_S = 0.15
CLAMP_DUR_MIN_S = 100.0
CLAMP_DUR_TOL_S = 0.05
FLOOR_DEDUP_S = 0.04
OWN_BURST_WIN_S = 0.005
SNAP_VER_SETTER = 2
SNAP_VER_AIM = 5
SNAP_VER_CURRENT = 5
POST_SNAP_TOL_S = 0.002

_HDR_FLOATS = 10
_PLY_FLOATS = 26
_F11_ON_GROUND = 1 << 2
_F11_BLOCK_HIT = 1 << 5
_F24_DIVE_BURNOUT = 1 << 5
_F24_EXHAUSTED_LOCK = 1 << 12
_F24_BLOCK_HIT_OT = 1 << 15
_F24_STAMINA_SHIFT = 6
_F24_STAMINA_MASK = 0x3F
_PLY_GETUP_T = 20
_HDR_SPIN = 9

# Shared JS/Python 's'/'j'/'o' snap scan constants (must stay identical to web/app_vbr_frames.js).
SET_SNAP_MIN_DT = 0.25
SET_SNAP_T1_MIN_DT = 1.00
SET_SNAP_MAX_DT = 2.40
SET_SNAP_BIG_WIN_S = 0.05
SET_SNAP_MAX_BVY = 1.5
SET_SNAP_MIN_BY = 3.2
SET_SNAP_MAX_BY = 6.5
SET_SNAP_FALLBACK_Y = 5.2
JUMP_MIN_PEAK_Y = 1.20
JUMP_MAX_XZ_ERR = 3.0
JUMP_MAX_DT_ERR = 0.65
DROP_BAIL_MAX_D = 2.20
DROP_BAIL_MIN_REM_S = 0.20

# Confirmed airborne spiker whiff box (calibrated against 60 fps .vbtsess + 30 fps .vbr).
WHIFF_MAX_HD = 2.15
WHIFF_MIN_DY = 1.20
WHIFF_MAX_DY = 3.15
WHIFF_LATE_MAX_HD = 1.80
WHIFF_LATE_MAX_DY = 4.00
WHIFF_LATE_MIN_PY = 0.30
WHIFF_MIN_BY = 3.70
WHIFF_MAX_BY = 6.30
WHIFF_MIN_Z_OWN = 0.30
WHIFF_MAX_Z_OWN = 1.80
WHIFF_SIDELINE_MARGIN = 0.25
WHIFF_SNAP_LO_DT = 0.20
WHIFF_SNAP_HI_DT = 2.30
_C_SNAP_MAX_DT = 0.08


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        v = float(val)
        return v if math.isfinite(v) else default
    except (TypeError, ValueError):
        return default


def _r2(val: float) -> float:
    return round(float(val), 2)


def _r3(val: float) -> float:
    return round(float(val), 3)


def collect_snap_triggers(events: list[dict]) -> list[tuple[float, str]]:
    """Return sorted `(t, kind)` snapshot triggers: 'c' combo, 'b' standalone burst, 'f' floor hit."""
    raw: list[tuple[float, str]] = []
    combo_ts: list[float] = []
    for ev in events:
        if not isinstance(ev, dict):
            continue
        if ev.get("k") == "combo":
            t = _safe_float(ev.get("t"))
            combo_ts.append(t)
            raw.append((t, "c"))
    combo_ts.sort()
    ci = 0
    nc = len(combo_ts)
    last_floor_t = -1e9
    for ev in events:
        if not isinstance(ev, dict):
            continue
        k = ev.get("k")
        if k == "burst":
            t = _safe_float(ev.get("t"))
            while ci < nc and combo_ts[ci] < t - OWN_BURST_WIN_S:
                ci += 1
            paired = (ci < nc and abs(combo_ts[ci] - t) <= OWN_BURST_WIN_S) or (
                ci > 0 and abs(combo_ts[ci - 1] - t) <= OWN_BURST_WIN_S
            )
            if not paired:
                raw.append((t, "b"))
        elif k in ("gust", "fsquash"):
            t = _safe_float(ev.get("t"))
            if t - last_floor_t > FLOOR_DEDUP_S:
                raw.append((t, "f"))
                last_floor_t = t
    raw.sort(key=lambda x: x[0])
    return raw


def collect_setter_snap_targets(events: list[dict]) -> list[tuple[float, int, float, int]]:
    """Return `(t_contact, slot, t_point, touch_no)` for terminal 2T sets and high 1T open-net drops."""
    targets: list[tuple[float, int, float, int]] = []
    cur: list[dict] = []
    for ev in events:
        if not isinstance(ev, dict):
            continue
        k = ev.get("k")
        if k == "seat":
            continue
        if k == "point":
            t_pt = _safe_float(ev.get("t"))
            last_c: dict | None = None
            for x in cur:
                if x.get("k") == "combo":
                    last_c = x
            if last_c is not None:
                dd = last_c.get("d")
                n_val = dd.get("n") if isinstance(dd, dict) else None
                if n_val in (1, 2) and not dd.get("f"):
                    s_raw = dd.get("s")
                    if isinstance(s_raw, int) and not isinstance(s_raw, bool) and s_raw >= 0:
                        t_set = _safe_float(last_c.get("t"))
                        min_dt = SET_SNAP_MIN_DT if n_val == 2 else SET_SNAP_T1_MIN_DT
                        has_big = any(
                            x.get("k") == "bigspike"
                            and abs(_safe_float(x.get("t")) - t_set) <= SET_SNAP_BIG_WIN_S
                            for x in cur
                        )
                        if not has_big and t_pt > t_set + min_dt:
                            targets.append((t_set, s_raw, t_pt, int(n_val)))
            cur = []
        else:
            cur.append(ev)
    return targets


def _encode_frame_snap(fr: tuple[float, ...], t_ev: float, kind: str, n_slots: int) -> list[Any]:
    bx, by, bz = fr[2], fr[3], fr[4]
    if by < BALL_HIDE_Y or not all(math.isfinite(fr[j]) for j in range(2, 8)):
        b_vals: list[float | None] = [None, None, None, None, None, None, None]
    else:
        spin = fr[_HDR_SPIN] if len(fr) > _HDR_SPIN and math.isfinite(fr[_HDR_SPIN]) else 0.0
        b_vals = [_r2(bx), _r2(by), _r2(bz), _r2(fr[5]), _r2(fr[6]), _r2(fr[7]), _r2(spin)]
    keep_aim = kind in ("c", "b")
    players: list[list[Any]] = []
    for s in range(n_slots):
        off = _HDR_FLOATS + _PLY_FLOATS * s
        px, py, pz = fr[off], fr[off + 1], fr[off + 2]
        if py <= SNAP_HIDE_Y or not (math.isfinite(px) and math.isfinite(py) and math.isfinite(pz)):
            continue
        f11 = int(fr[off + 11])
        f24 = int(fr[off + 24])
        flags = 0
        if py > 0.05 or not (f11 & _F11_ON_GROUND):
            flags |= SNAP_FLAG_AIR
        if f11 & _F11_BLOCK_HIT:
            flags |= SNAP_FLAG_BLOCK_HIT
        if (f24 & _F24_DIVE_BURNOUT) or fr[off + _PLY_GETUP_T] > 0.05:
            flags |= SNAP_FLAG_DIVE_LOCK
        if f24 & _F24_BLOCK_HIT_OT:
            flags |= SNAP_FLAG_BLOCK_HIT_OT
        if f24 & _F24_DIVE_BURNOUT:
            flags |= SNAP_FLAG_BURNOUT
        stam = (f24 >> _F24_STAMINA_SHIFT) & _F24_STAMINA_MASK
        row: list[Any] = [s, _r2(px), _r2(py), _r2(pz), flags, stam]
        if keep_aim:
            ax, az = fr[off + 7], fr[off + 8]
            if math.isfinite(ax) and math.isfinite(az):
                row.extend((_r2(ax), _r2(az)))
        players.append(row)
    return [_r3(t_ev), kind, *b_vals, players]


def _est_frame_idx(read_frame: Any, n_frames: int, t0: float, fps: float, t_ev: float) -> int:
    est = max(0, min(n_frames - 1, int(round((t_ev - t0) * fps))))
    ft = read_frame(est)[0]
    if abs(ft - t_ev) > 0.05:
        est = max(0, min(n_frames - 1, est + int(round((t_ev - ft) * fps))))
    return est


def _scan_setter_snap(
    read_frame: Any,
    n_frames: int,
    n_slots: int,
    t0: float,
    fps: float,
    t_set: float,
    setter_slot: int,
    t_pt: float,
    touch_no: int = 2,
) -> list[list[Any]]:
    out_snaps: list[list[Any]] = []
    if setter_slot < 0 or setter_slot >= n_slots:
        return out_snaps
    fi_set = _est_frame_idx(read_frame, n_frames, t0, fps, t_set)
    fr_set = read_frame(fi_set)
    set_pz = fr_set[_HDR_FLOATS + _PLY_FLOATS * setter_slot + 2]
    if not math.isfinite(set_pz):
        return out_snaps
    own_sgn = 1.0 if set_pz >= 0.0 else -1.0
    hw_court = 7.3 if n_slots >= 10 else 7.0

    t_lo = t_set + SET_SNAP_MIN_DT
    t_hi = min(t_pt, t_set + SET_SNAP_MAX_DT)
    if t_hi <= t_lo:
        return out_snaps
    fi_lo = _est_frame_idx(read_frame, n_frames, t0, fps, t_lo)
    fi_hi = _est_frame_idx(read_frame, n_frames, t0, fps, t_hi)
    if fi_hi < fi_lo:
        return out_snaps

    best_air_fi = -1
    best_air_sc = 1e18
    desc_fi = -1
    apex_fi = -1
    apex_y = -1e18
    fi_floor = fi_hi
    t_floor = t_pt
    floor_lx = math.nan
    floor_lz = math.nan
    hit_win: list[tuple[float, float, float]] = []

    for fi in range(fi_lo, fi_hi + 1):
        fr = read_frame(fi)
        tf = fr[0]
        bx, by, bz = fr[2], fr[3], fr[4]
        bvy = fr[6]
        if by < BALL_HIDE_Y or not (math.isfinite(bx) and math.isfinite(by) and math.isfinite(bz) and math.isfinite(bvy)):
            fi_floor = fi
            t_floor = tf
            break
        if tf > t_set + 0.35 and by <= 0.38 and bvy < 0.0:
            fi_floor = fi
            t_floor = tf
            floor_lx, floor_lz = bx, bz
            break
        floor_lx, floor_lz = bx, bz
        t_floor = tf
        if by > apex_y:
            apex_y = by
            apex_fi = fi
        if desc_fi < 0 and bvy < 0.0 and by <= SET_SNAP_FALLBACK_Y:
            desc_fi = fi
        z_own = bz * own_sgn
        if touch_no == 2 and 3.5 <= by <= 6.3 and 0.15 <= z_own <= 2.2 and abs(bx) <= hw_court - 0.15:
            hit_win.append((tf, bx, bz))
        if bvy > SET_SNAP_MAX_BVY or by < SET_SNAP_MIN_BY or by > SET_SNAP_MAX_BY or z_own < -0.2:
            continue
        for s in range(n_slots):
            if s == setter_slot:
                continue
            off = _HDR_FLOATS + _PLY_FLOATS * s
            px, py, pz = fr[off], fr[off + 1], fr[off + 2]
            if py <= SNAP_HIDE_Y or not (math.isfinite(px) and math.isfinite(py) and math.isfinite(pz)):
                continue
            if pz * own_sgn < 0.0:
                continue
            f11 = int(fr[off + 11])
            if not (py > 0.05 or not (f11 & _F11_ON_GROUND)):
                continue
            hd = math.hypot(bx - px, bz - pz)
            dy = by - py
            sc = (
                max(0.0, hd - 1.0)
                + 1.5 * max(0.0, max(1.3 - dy, dy - 3.0))
                + max(0.0, max(3.9 - by, by - 6.1))
            )
            if sc < best_air_sc:
                best_air_sc = sc
                best_air_fi = fi

    pick_fi = best_air_fi if best_air_fi >= 0 else (desc_fi if desc_fi >= 0 else apex_fi)
    if pick_fi >= 0:
        fr_pick = read_frame(pick_fi)
        out_snaps.append(_encode_frame_snap(fr_pick, fr_pick[0], "s", n_slots))

    # For terminal 2T sets, emit a 'j' jump-peak snap when a teammate jumps near the hitting window at a different frame.
    if touch_no == 2 and hit_win:
        fi_start = max(0, fi_set - 5)
        pre_fr = read_frame(max(0, fi_start - 1))
        was_air = [pre_fr[_HDR_FLOATS + _PLY_FLOATS * s + 1] > 0.20 for s in range(n_slots)]
        t_to = [-1.0] * n_slots
        pk_y = [-1.0] * n_slots
        pk_fi = [-1] * n_slots
        pk_t = [0.0] * n_slots
        pk_x = [0.0] * n_slots
        pk_z = [0.0] * n_slots
        best_j_fi = -1
        best_j_xz = JUMP_MAX_XZ_ERR + 1e-6

        def _eval_ep(sl: int) -> None:
            nonlocal best_j_fi, best_j_xz
            if t_to[sl] < 0.0 or pk_fi[sl] < 0 or pk_y[sl] < JUMP_MIN_PEAK_Y:
                return
            if not (t_set - 0.15 <= t_to[sl] <= t_floor - 0.10):
                return
            min_xz = 1e18
            dt_hit = 1e18
            for h_t, h_x, h_z in hit_win:
                xz = math.hypot(h_x - pk_x[sl], h_z - pk_z[sl])
                if xz < min_xz:
                    min_xz = xz
                    dt_hit = abs(pk_t[sl] - h_t)
            if min_xz <= best_j_xz and dt_hit <= JUMP_MAX_DT_ERR:
                best_j_xz = min_xz
                best_j_fi = pk_fi[sl]

        for fi in range(fi_start, fi_floor + 1):
            fr = read_frame(fi)
            tf = fr[0]
            for s in range(n_slots):
                if s == setter_slot:
                    continue
                off = _HDR_FLOATS + _PLY_FLOATS * s
                px, py, pz = fr[off], fr[off + 1], fr[off + 2]
                if py <= SNAP_HIDE_Y or pz * own_sgn < -0.2:
                    continue
                if py > 0.20:
                    if t_to[s] < 0.0 and not was_air[s]:
                        t_to[s] = tf
                    if t_to[s] >= 0.0 and py > pk_y[s]:
                        pk_y[s], pk_fi[s], pk_t[s], pk_x[s], pk_z[s] = py, fi, tf, px, pz
                else:
                    was_air[s] = False
                    if t_to[s] >= 0.0:
                        _eval_ep(s)
                        t_to[s], pk_y[s], pk_fi[s] = -1.0, -1.0, -1
        for s in range(n_slots):
            if t_to[s] >= 0.0:
                _eval_ep(s)
        if best_j_fi >= 0 and (pick_fi < 0 or abs(best_j_fi - pick_fi) >= 2):
            fr_j = read_frame(best_j_fi)
            out_snaps.append(_encode_frame_snap(fr_j, fr_j[0], "j", n_slots))

    # For terminal 1T drops, emit an 'o' snap at the closest healthy teammate approach (>= 0.20 s before floor).
    if touch_no == 1 and math.isfinite(floor_lx) and math.isfinite(floor_lz):
        best_o_fi = -1
        best_o_d = DROP_BAIL_MAX_D + 1e-6
        for fi in range(fi_set + 4, fi_floor + 1):
            fr = read_frame(fi)
            tf = fr[0]
            if t_floor - tf < DROP_BAIL_MIN_REM_S:
                break
            if tf < t_set + 0.15:
                continue
            for s in range(n_slots):
                if s == setter_slot:
                    continue
                off = _HDR_FLOATS + _PLY_FLOATS * s
                px, py, pz = fr[off], fr[off + 1], fr[off + 2]
                if py <= SNAP_HIDE_Y or pz * own_sgn < -0.2:
                    continue
                f24 = int(fr[off + 24])
                if (f24 & _F24_DIVE_BURNOUT) or fr[off + _PLY_GETUP_T] > 0.05:
                    continue
                d = math.hypot(px - floor_lx, pz - floor_lz)
                if d < best_o_d:
                    best_o_d = d
                    best_o_fi = fi
        if best_o_fi >= 0:
            fr_o = read_frame(best_o_fi)
            out_snaps.append(_encode_frame_snap(fr_o, fr_o[0], "o", n_slots))

    return out_snaps


def extract_snaps_from_frames(
    read_frame: Any,
    n_frames: int,
    n_slots: int,
    events: list[dict],
    duration: float,
) -> list[list[Any]]:
    """Extract compact key-moment snapshots `[t, kind, bx..spin, players]` via random access."""
    if n_frames <= 0 or n_slots <= 0:
        return []
    triggers = collect_snap_triggers(events)
    set_targets = collect_setter_snap_targets(events)
    if not triggers and not set_targets:
        return []
    t0 = read_frame(0)[0]
    t_end = read_frame(n_frames - 1)[0] if n_frames > 1 else t0
    span = t_end - t0
    fps = ((n_frames - 1) / span) if span > 1.0 else ((n_frames / duration) if duration > 1.0 else 30.0)
    snaps: list[list[Any]] = []
    for t_ev, kind in triggers:
        if duration > CLAMP_DUR_MIN_S and abs(t_ev - duration) < CLAMP_DUR_TOL_S:
            continue
        est = _est_frame_idx(read_frame, n_frames, t0, fps, t_ev)
        want_post = kind in ("c", "b")
        best_fi = est
        best_dt = float("inf")
        post_fi = -1
        post_dt = float("inf")
        for fi in (est - 2, est - 1, est, est + 1, est + 2):
            if 0 <= fi < n_frames:
                d = read_frame(fi)[0] - t_ev
                ad = abs(d)
                if ad < best_dt:
                    best_dt = ad
                    best_fi = fi
                if want_post and d >= -POST_SNAP_TOL_S and ad < post_dt:
                    post_dt = ad
                    post_fi = fi
        pick_fi = post_fi if (post_fi >= 0 and post_dt <= MAX_SNAP_DT_S) else best_fi
        pick_dt = post_dt if (post_fi >= 0 and post_dt <= MAX_SNAP_DT_S) else best_dt
        if pick_dt > MAX_SNAP_DT_S:
            continue
        snaps.append(_encode_frame_snap(read_frame(pick_fi), t_ev, kind, n_slots))
    for t_set, s_slot, t_pt, touch_no in set_targets:
        if len(snaps) >= 5000:
            break
        if duration > CLAMP_DUR_MIN_S and abs(t_set - duration) < CLAMP_DUR_TOL_S:
            continue
        for s_sn in _scan_setter_snap(read_frame, n_frames, n_slots, t0, fps, t_set, s_slot, t_pt, touch_no):
            if len(snaps) < 5000:
                snaps.append(s_sn)
    if set_targets:
        snaps.sort(key=lambda x: x[0])
    return snaps


def _find_snap_near(snaps: list[list[Any]], ts_list: list[float], t_target: float, kind: str, max_dt: float) -> list[Any] | None:
    idx = bisect_left(ts_list, t_target)
    best: list[Any] | None = None
    best_dt = max_dt
    n = len(snaps)
    for j in (idx - 1, idx, idx + 1):
        if 0 <= j < n and snaps[j][1] == kind:
            dt = abs(ts_list[j] - t_target)
            if dt < best_dt:
                best_dt = dt
                best = snaps[j]
    return best


def _find_s_snap_after(snaps: list[list[Any]], ts_list: list[float], t_set: float) -> list[Any] | None:
    lo = bisect_left(ts_list, t_set + WHIFF_SNAP_LO_DT)
    hi = bisect_right(ts_list, t_set + WHIFF_SNAP_HI_DT)
    for j in range(lo, hi):
        if snaps[j][1] == "s":
            return snaps[j]
    return None


def classify_setter_err_snap(
    r: dict,
    last: dict,
    snaps: list[list[Any]],
    ts_list: list[float],
) -> str | None:
    """Classify a terminal 2nd-touch set error using its 's'/'j' snaps: `'whiff'`, `'bad'`, or `None`."""
    import vbr_drop_blame
    return vbr_drop_blame.classify_setter_err_detail(r, last, snaps, ts_list)[0]


def attach_setter_err_tags(rallies: list[dict], db_path: pathlib.Path | None) -> dict[str, int]:
    """Attach compact `r['_serr_tag']` (`'whiff'|'bad'|'fault'`) on terminal 2T set errors from inline snaps or Silver DB."""
    import pbp_arrays as pa

    stats = {"from_inline": 0, "from_db": 0, "seeds": 0}
    need_db: dict[str, list[tuple[dict, dict]]] = {}
    for r in rallies:
        cs = r.get("contacts") or []
        if len(cs) < 2:
            continue
        last = cs[-1]
        if last.get("kind") != "set" or last.get("touch_no") != 2:
            continue
        if int(last["side"]) == int(r["winner_side"]) or int(cs[-2]["side"]) != int(last["side"]):
            continue
        rsn = str(r.get("reason") or "")
        snaps = r.get("_snaps")
        if snaps:
            if rsn in pa.SET_FAULT_REASONS:
                if r.get("_snap_ver", 0) >= SNAP_VER_SETTER or any(sn[1] == "s" for sn in snaps):
                    r["_serr_tag"] = "fault"
                    stats["from_inline"] += 1
            else:
                ts_list = [float(sn[0]) for sn in snaps]
                tag = classify_setter_err_snap(r, last, snaps, ts_list)
                if tag is not None:
                    r["_serr_tag"] = tag
                    stats["from_inline"] += 1
            continue
        seed = r.get("seed")
        if seed is not None and str(seed) != "":
            need_db.setdefault(str(seed), []).append((r, last))

    if not need_db or db_path is None or not db_path.exists():
        return stats

    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    seed_snaps: dict[str, tuple[list[list[Any]], list[float]]] = {}
    rem_db: dict[str, list[tuple[dict[str, Any], dict[str, Any]]]] = need_db
    try:
        tables = {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "vbr_derived" in tables:
            derived_seeds: dict[str, tuple[int, dict[str, str]]] = {}
            for sd_i, sver, tj in con.execute("SELECT seed, snap_ver, serr_tags_json FROM vbr_derived"):
                sk = str(sd_i)
                if sk in need_db:
                    derived_seeds[sk] = (int(sver), json.loads(tj) if tj else {})
            if derived_seeds:
                stats["seeds"] += len(derived_seeds)
                rem_db = {}
                for ms, items in need_db.items():
                    dent = derived_seeds.get(ms)
                    if dent is None:
                        rem_db[ms] = items
                        continue
                    sver, tmap = dent
                    if sver < 2:
                        continue
                    for r, last in items:
                        if str(r.get("reason") or "") in pa.SET_FAULT_REASONS:
                            r["_serr_tag"] = "fault"
                            stats["from_db"] += 1
                        else:
                            t_key = f"{float(last['t']):.3f}"
                            raw_tg = tmap.get(t_key)
                            tag = raw_tg[0] if isinstance(raw_tg, list) and raw_tg else raw_tg
                            if isinstance(tag, str):
                                r["_serr_tag"] = tag
                                stats["from_db"] += 1
                                if tag == "whiff" and isinstance(raw_tg, list) and len(raw_tg) > 1 and raw_tg[1]:
                                    r["_whiff_key"] = raw_tg[1]
        if rem_db:
            cols = {row[1] for row in con.execute("PRAGMA table_info(vbr_replays)")}
            if "snaps_json" in cols and "has_spatial" in cols:
                for mj, sj in con.execute(
                    "SELECT meta_json, snaps_json FROM vbr_replays WHERE has_spatial >= 2 AND snaps_json IS NOT NULL"
                ):
                    meta = json.loads(mj)
                    ms = str(meta.get("match_seed") or "")
                    if not ms or ms not in rem_db:
                        continue
                    snaps = json.loads(sj)
                    if snaps:
                        prev = seed_snaps.get(ms)
                        if prev is None or len(snaps) > len(prev[0]):
                            seed_snaps[ms] = (snaps, [float(sn[0]) for sn in snaps])
    finally:
        con.close()

    stats["seeds"] += len(seed_snaps)
    for ms, items in rem_db.items():
        ent = seed_snaps.get(ms)
        if ent is None:
            continue
        snaps, ts_list = ent
        for r, last in items:
            if str(r.get("reason") or "") in pa.SET_FAULT_REASONS:
                r["_serr_tag"] = "fault"
                stats["from_db"] += 1
            else:
                tag = classify_setter_err_snap(r, last, snaps, ts_list)
                if tag is not None:
                    r["_serr_tag"] = tag
                    stats["from_db"] += 1
    return stats


def attach_match_setter_err_ctx(
    sheets: dict[str, list[list]],
    match_to_sess_name: dict[int, str],
    rallies: list[dict],
    mmr_key_to_idx: dict[str, int],
    display_names: dict[str, str],
    packed=None,
) -> None:
    """Attach `[whiff_n, bad_n, fault_n]` from `r['_serr_tag']` or `packed.r_serr_tag` into Match Recap `row[21]['st']`."""
    if not match_to_sess_name:
        return
    sess_tags: dict[str, list[tuple[str, str]]] = {}
    tag_names = ("", "whiff", "bad", "fault")
    if packed is not None and getattr(packed, "r_serr_tag", None) is not None:
        import numpy as np
        tagged = np.flatnonzero(packed.r_serr_tag > 0)
        for ri in tagged.tolist():
            tag_id = int(packed.r_serr_tag[ri])
            if tag_id not in (1, 2, 3) or int(packed.r_lens[ri]) <= 0:
                continue
            ci_last = int(packed.r_ends[ri]) - 1
            pid = int(packed.c_pid[ci_last])
            if pid < 0 or pid == packed.cpu_pid:
                continue
            kp = packed.pid_keys[pid]
            if kp and not kp.startswith("CPU::"):
                sess_tags.setdefault(packed.sess_names[int(packed.r_sess[ri])], []).append((kp, tag_names[tag_id]))
    elif rallies:
        for r in rallies:
            tag = r.get("_serr_tag")
            if tag not in ("whiff", "bad", "fault"):
                continue
            cs = r.get("contacts") or []
            if not cs:
                continue
            kp = cs[-1].get("key")
            if kp and not kp.startswith("CPU::"):
                sess_tags.setdefault(r["session"], []).append((kp, tag))
    if not sess_tags:
        return

    tag_idx = {"whiff": 0, "bad": 1, "fault": 2}
    for mi, sname in match_to_sess_name.items():
        items = sess_tags.get(sname)
        rows = sheets.get(str(mi))
        if not items or not rows:
            continue
        unique_name_ident: dict[str, tuple[int, str]] = {}
        dup_names: set[str] = set()
        for row in rows:
            nm_r = str(row[0])
            ident_r = (int(row[1]), nm_r)
            if nm_r in unique_name_ident and unique_name_ident[nm_r] != ident_r:
                dup_names.add(nm_r)
            else:
                unique_name_ident[nm_r] = ident_r

        def _ident(kp: str) -> tuple[int, str]:
            nm_k = display_names.get(kp) or (f"Player …{kp[-4:]}" if kp.startswith("SID::") else kp.split("::", 1)[-1])
            midx = mmr_key_to_idx.get(kp, -1)
            if midx >= 0:
                return (midx, nm_k)
            return unique_name_ident[nm_k] if (nm_k not in dup_names and nm_k in unique_name_ident) else (-1, nm_k)

        counts: dict[tuple[int, str], list[int]] = {}
        for kp, tag in items:
            acc = counts.setdefault(_ident(kp), [0, 0, 0])
            acc[tag_idx[tag]] += 1

        for row in rows:
            cnt = counts.get((int(row[1]), str(row[0])))
            if cnt is None:
                continue
            while len(row) < 22:
                row.append(None)
            ctx = row[21] if isinstance(row[21], dict) else {}
            prev_st = ctx.get("st")
            tempo = prev_st[0] if isinstance(prev_st, list) and prev_st else None
            ctx["st"] = [tempo, cnt[0], cnt[1], cnt[2]]
            row[21] = ctx

