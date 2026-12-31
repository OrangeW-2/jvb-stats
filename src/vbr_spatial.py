"""Compact v10 key-moment snapshot extraction, physics helpers, and sidecar I/O."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
import gc
import gzip
import json
import math
import pathlib
import tempfile
from typing import Any

GRAVITY = -11.0
BALL_FLOOR_Y = 0.26
PHYSICS_DT = 1.0 / 60.0
GUST_Y = 0.06
NET_LOW_Y = 2.48
DEFAULT_COURT_HW = {3: 5.6, 4: 7.0, 5: 7.3}
DEFAULT_COURT_HL = {3: 11.0, 4: 12.8, 5: 13.2}

from vbr_snaps import (
    BALL_HIDE_Y,
    FLOOR_DEDUP_S,
    MAX_SNAP_DT_S,
    OWN_BURST_WIN_S,
    SNAP_FLAG_AIR,
    SNAP_FLAG_BLOCK_HIT,
    SNAP_FLAG_BLOCK_HIT_OT,
    SNAP_FLAG_BURNOUT,
    SNAP_FLAG_DIVE_LOCK,
    SNAP_HIDE_Y,
    SNAP_VER_CURRENT,
    collect_snap_triggers,
    extract_snaps_from_frames,
)


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        v = float(val)
        return v if math.isfinite(v) else default
    except (TypeError, ValueError):
        return default


def _r2(val: float) -> float: return round(float(val), 2)
def _r3(val: float) -> float: return round(float(val), 3)


def _vec3_r2(val: Any) -> list[float] | None:
    if not isinstance(val, (list, tuple)) or len(val) != 3:
        return None
    try:
        x, y, z = float(val[0]), float(val[1]), float(val[2])
    except (TypeError, ValueError):
        return None
    return [round(x, 2), round(y, 2), round(z, 2)] if (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)) else None


# Exact decomp ball physics constants (game/ball/ball_physics.gd & ball.gd).
TIP_DROP_BLEND = 4.0; TIP_DROP_GRAVITY = 2.8
FLOAT_BRAKE_FROM = 10.5; FLOAT_BRAKE_RATE = 1.4
FLOAT_HANG_G = 0.3; FLOAT_DROP_G = 4.0; FLOAT_DROP_H = 2.6; FLOAT_DROP_BLEND = 0.35
CURVE_REF_SPEED = 13.0; CURVE_DECAY_TIME = 0.5
SERVE_TIME_SLOW = 1.30; SERVE_TIME_FAST = 0.55
SERVE_POWER_SLOW = 0.35; SERVE_POWER_FAST = 1.35; SERVE_DIVE_MAX = 2.6
DOUBLE_COMBO_WINDOW_S = 0.10
UNDERHAND_SERVE_MAX_PY = 2.35; UNDERHAND_SERVE_MAX_SPD = 15.5
FLOOR_P_MIN_Y = 0.04


def _smoothstep(e0: float, e1: float, x: float) -> float:
    t = 0.0 if x <= e0 else (1.0 if x >= e1 else (x - e0) / (e1 - e0))
    return t * t * (3.0 - 2.0 * t)


def estimate_serve_dive_g(py: float, vy: float, power: float | None) -> float:
    """Invert `Ball.solve_serve` to recover exact gravity multiplier `dive_g` in `[1.0, 2.6]`."""
    if power is None or power <= 0.0 or not (math.isfinite(py) and math.isfinite(vy) and math.isfinite(power)):
        return 1.0
    k = max(0.0, min(1.0, (power - SERVE_POWER_SLOW) / (SERVE_POWER_FAST - SERVE_POWER_SLOW)))
    t_nom = SERVE_TIME_SLOW + (SERVE_TIME_FAST - SERVE_TIME_SLOW) * k
    return max(1.0, min(SERVE_DIVE_MAX, (vy * t_nom + py) / (0.5 * (-GRAVITY) * t_nom * t_nom)))


def is_valid_floor_p(fp: Any, ref_z: float | None = None, hw: float | None = None, hl: float | None = None, oob_margin: float = 0.5) -> bool:
    """Reject missing, non-finite, jump-dust (`y < 0.04`), wrong-side, or out-of-bounds `floor_p`."""
    if not isinstance(fp, (list, tuple)) or len(fp) != 3:
        return False
    try:
        fx, fy, fz = float(fp[0]), float(fp[1]), float(fp[2])
    except (TypeError, ValueError):
        return False
    if not (math.isfinite(fx) and math.isfinite(fy) and math.isfinite(fz)) or fy < FLOOR_P_MIN_Y:
        return False
    if ref_z is not None and (fz > 0.0) == (float(ref_z) > 0.0):
        return False
    return (hw is None or abs(fx) <= hw + oob_margin) and (hl is None or abs(fz) <= hl + oob_margin)


def predict_landing_xz(
    px: float, py: float, pz: float, vx: float, vy: float, vz: float,
    target_y: float = BALL_FLOOR_Y, g: float = GRAVITY, kind: str | None = None,
    is_float: bool = False, curve: float = 0.0, power: float | None = None, float_charge: float | None = None,
) -> tuple[float, float, float] | None:
    """Exact 60 Hz semi-implicit Euler ballistic landing `(x, z, t_flight)` matching `ball.gd`."""
    if not all(math.isfinite(v) for v in (px, py, pz, vx, vy, vz)):
        return None
    dt = PHYSICS_DT
    is_tip = kind in ("tip", "dump")
    is_flt_srv = kind == "serve" and is_float
    ge = g * (estimate_serve_dive_g(py, vy, power) if (kind == "serve" and not is_float) else 1.0)
    c_val = curve if (kind in ("attack", "serve") and math.isfinite(curve) and abs(curve) > 1e-4) else 0.0
    if not is_tip and not is_flt_srv and c_val == 0.0:
        # Exact closed-form equivalent of 60 Hz semi-implicit Euler: y(t) = py + (vy + 0.5*ge*dt)*t + 0.5*ge*t^2.
        vy_e = vy + 0.5 * ge * dt; a = 0.5 * ge
        disc = vy_e * vy_e - 4.0 * a * (py - target_y)
        if disc < 0.0:
            return None
        t = (-vy_e - math.sqrt(disc)) / (2.0 * a)
        return (px + vx * t, pz + vz * t, t) if (t > 0.0 and math.isfinite(t)) else None
    if is_flt_srv:
        spd = math.sqrt(vx * vx + vy * vy + vz * vz)
        ch = (0.0 if (py < UNDERHAND_SERVE_MAX_PY and spd < UNDERHAND_SERVE_MAX_SPD) else 1.0) if float_charge is None else max(0.0, min(1.0, float_charge))
    else:
        ch = 1.0
    x, y, z, cvx, cvy, cvz = px, py, pz, vx, vy, vz
    decay = math.exp(-dt / CURVE_DECAY_TIME) if c_val != 0.0 else 1.0
    brake_keep = max(1.0 - FLOAT_BRAKE_RATE * dt, 0.0)
    for step in range(1, 601):
        if is_tip:
            gm = 1.0 + (TIP_DROP_GRAVITY - 1.0) * _smoothstep(0.0, TIP_DROP_BLEND, -cvy) if cvy < 0.0 else 1.0
            cvy += g * gm * dt
        elif is_flt_srv:
            if ch < 1.0 and cvy < 0.0:
                hi = _smoothstep(FLOAT_DROP_H - FLOAT_DROP_BLEND, FLOAT_DROP_H + FLOAT_DROP_BLEND, y)
                gm = 1.0 + ((FLOAT_DROP_G + (FLOAT_HANG_G - FLOAT_DROP_G) * hi) - 1.0) * (1.0 - ch)
            else:
                gm = 1.0
            cvy += g * gm * dt
            s = math.hypot(cvx, cvz)
            if s > FLOAT_BRAKE_FROM:
                k = (FLOAT_BRAKE_FROM + (s - FLOAT_BRAKE_FROM) * brake_keep) / s
                cvx *= k; cvz *= k
        else:
            cvy += ge * dt
            if c_val != 0.0:
                if math.hypot(cvx, cvz) > 1.0:
                    fac = c_val * (1.0 / CURVE_REF_SPEED) * dt
                    cvx, cvz = cvx + cvz * fac, cvz - cvx * fac
                c_val *= decay
        x += cvx * dt; y += cvy * dt; z += cvz * dt
        if y <= target_y and cvy < 0.0:
            u = max(0.0, min(dt, (target_y - y) / (-cvy)))
            return (x - cvx * u, z - cvz * u, step * dt - u)
    return None


def compact_replay_rallies(
    meta: dict,
    slots: list[dict],
    events: list[dict],
    snaps: list[list[Any]] | None,
    set0: int,
) -> dict[str, Any]:
    """Pack one `.vbr` replay's coordinate metadata, rally contact coords, and snapshots."""
    team_size = int(_safe_float(meta.get("team_size"), 4))
    hw = _r2(_safe_float(meta.get("half_w"), DEFAULT_COURT_HW.get(team_size, 7.0)))
    hl = _r2(_safe_float(meta.get("half_l"), DEFAULT_COURT_HL.get(team_size, 12.8)))
    # Compact per-event coords for matching against archived vbtsess rallies by (rally_idx, contact_idx)
    # and per-contact t/p/d/tier/hv/floor_p/crack_p.
    combo_ts: list[float] = []
    rallies: list[list[Any]] = []
    cur_c: list[list[Any]] = []
    cur_floor: list[float] | None = None
    cur_crack: list[float] | None = None
    cur_set = set0
    last_burst: dict[str, Any] | None = None
    pending_tier: int | None = None
    pending_hv: bool | None = None
    last_bt = -1e9
    last_sfx_near: list[tuple[float, str]] = []
    saw_combo = False
    last_combo_s = -1
    last_combo_n = -1
    last_combo_f = False
    last_combo_t = -1e9
    set0_flip = (-1) ** (int(set0) - 1)
    init_slots = [
        [str(s.get("name", "")).strip(), 1 if s.get("is_bot") else 0, int(_safe_float(s.get("side", 0))) * set0_flip]
        for s in (slots or [])
        if isinstance(s, dict)
    ]
    seats: list[list[Any]] = []
    for ev in events:
        if not isinstance(ev, dict):
            continue
        k = ev.get("k")
        d = ev.get("d")
        if not isinstance(d, dict):
            continue
        t = _safe_float(ev.get("t"))
        if k == "seat":
            bot = 1 if d.get("bot") else 0
            seats.append([_r3(t), int(_safe_float(d.get("s"), -1)), "" if bot else str(d.get("name", "")).strip(), bot])
        elif k == "sfx" and isinstance(d.get("n"), str):
            last_sfx_near.append((t, d["n"]))
            if len(last_sfx_near) > 24:
                last_sfx_near = last_sfx_near[-16:]
        elif k == "burst":
            # Flush previous standalone block/carom burst if unpaired with any combo in 5 ms.
            if saw_combo and last_burst is not None and (not combo_ts or abs(last_bt - combo_ts[-1]) > OWN_BURST_WIN_S) and abs(t - last_bt) > OWN_BURST_WIN_S:
                _maybe_append_standalone(cur_c, last_bt, last_burst, last_sfx_near)
            last_burst = d
            last_bt = t
        elif k in ("bigspike", "combo_burst") and isinstance(d.get("t"), int) and not isinstance(d.get("t"), bool):
            if abs(t - last_bt) <= 0.025 or not combo_ts or abs(t - combo_ts[-1]) <= 0.025:
                pending_tier = int(d["t"])
        elif k == "fx_impact" and isinstance(d.get("hv"), bool):
            pending_hv = d["hv"]
        elif k == "gust":
            gp = _vec3_r2(d.get("p"))
            if gp is not None and gp[1] >= FLOOR_P_MIN_Y:
                cur_floor = gp
        elif k == "crack":
            cp = _vec3_r2(d.get("p"))
            if cp is not None:
                cur_crack = cp
        elif k == "combo":
            if saw_combo and last_burst is not None and abs(t - last_bt) > OWN_BURST_WIN_S and (not combo_ts or abs(last_bt - combo_ts[-1]) > OWN_BURST_WIN_S):
                _maybe_append_standalone(cur_c, last_bt, last_burst, last_sfx_near)
            saw_combo = True
            s_idx = int(_safe_float(d.get("s"), -1))
            n_val = int(_safe_float(d.get("n"), -1))
            f_val = bool(d.get("f"))
            bp = _vec3_r2(last_burst.get("p")) if (last_burst and abs(t - last_bt) <= 0.025) else None
            bd = _vec3_r2(last_burst.get("d")) if (last_burst and abs(t - last_bt) <= 0.025) else None
            # Match vbr_pbp._combo_segments: collapse adjacent (n=0,f=True)+(n=1,f=False) on same slot within 0.10 s.
            if (
                cur_c
                and (len(cur_c[-1]) < 8 or cur_c[-1][7] == 0)
                and last_combo_n == 0
                and last_combo_f
                and n_val == 1
                and not f_val
                and s_idx == last_combo_s
                and abs(t - last_combo_t) <= DOUBLE_COMBO_WINDOW_S
            ):
                prev_c = cur_c[-1]
                cur_c[-1] = [
                    _r3(t), s_idx, n_val,
                    bp if bp is not None else prev_c[3],
                    bd if bd is not None else prev_c[4],
                    pending_tier if pending_tier is not None else prev_c[5],
                    (1 if pending_hv else (0 if pending_hv is False else prev_c[6])),
                    0,
                ]
                if combo_ts:
                    combo_ts[-1] = t
            else:
                cur_c.append([_r3(t), s_idx, n_val, bp, bd, pending_tier, 1 if pending_hv else (0 if pending_hv is False else None), 0])
                combo_ts.append(t)
            last_combo_s, last_combo_n, last_combo_f, last_combo_t = s_idx, n_val, f_val, t
            last_burst = None
            pending_tier = None
            pending_hv = None
        elif k == "point":
            if saw_combo and last_burst is not None and (not combo_ts or abs(last_bt - combo_ts[-1]) > OWN_BURST_WIN_S):
                _maybe_append_standalone(cur_c, last_bt, last_burst, last_sfx_near)
            pt_set = int(_safe_float(d.get("set"), cur_set)) or cur_set
            w_tid = int(_safe_float(d.get("w"), 0))
            if cur_c:
                rallies.append([pt_set, w_tid, cur_floor, cur_crack, cur_c])
            cur_set = pt_set
            cur_c = []
            cur_floor = None
            cur_crack = None
            last_burst = None
            saw_combo = False
            last_combo_s = -1
            last_combo_n = -1
            last_combo_f = False
            last_combo_t = -1e9
            pending_tier = None
            pending_hv = None
            last_sfx_near = []
    return {
        "hw": hw,
        "hl": hl,
        "st": int(set0),
        "blk": 1 if meta.get("blk_attr") else 0,
        "sv": int(meta.get("snap_ver") or 0),
        "sl": init_slots,
        "se": seats,
        "rs": rallies,
        "snaps": snaps or [],
    }


def _maybe_append_standalone(cur_c: list[list[Any]], bt: float, bd_dict: dict[str, Any], sfx_hist: list[tuple[float, str]]) -> None:
    sfxs = {nm for st, nm in sfx_hist if abs(st - bt) <= 0.01}
    is_blk = ("block_break" in sfxs) or ("block_hard" in sfxs)
    is_car = ("hit_soft" in sfxs) and abs(_safe_float(bd_dict.get("s")) - 0.8) <= 0.01 and ("block_soft" not in sfxs)
    if not (is_blk or is_car):
        return
    s_idx = int(_safe_float(bd_dict.get("slot"), -1))
    bp = _vec3_r2(bd_dict.get("p"))
    bd = _vec3_r2(bd_dict.get("d"))
    cur_c.append([_r3(bt), s_idx, 0, bp, bd, None, None, 1 if is_blk else 2])


def _rid_num(r: dict) -> int:
    rid = r.get("rally_id", "")
    return int(rid.split("#")[-1]) if "#" in rid else 0


def _align_seed_rallies(vr: list[dict], rr: list[list[Any]]) -> list[tuple[int, int]]:
    """Monotonic banded flat-1D DP aligning archive/vbr rallies to sidecar rallies by winner & contact count."""
    n, m = len(vr), len(rr)
    if n == 0 or m == 0:
        return []
    band = max(12, abs(n - m) + 10)
    v_la = [len(r["contacts"]) for r in vr]
    v_nanb = [sum(1 for c in r["contacts"] if c["kind"] != "block") for r in vr]
    v_win = [int(r["winner_side"]) for r in vr]
    r_lb = [len(row[4]) for row in rr]
    r_nbco = [sum(1 for x in row[4] if len(x) < 8 or x[7] == 0) for row in rr]
    r_wb = [int(row[1]) if (int(row[0]) & 1) else -int(row[1]) for row in rr]
    if n == m and v_win == r_wb and v_la == r_lb:
        return [(i, i) for i in range(n)]

    neg_inf, stride = -10**9, m + 1
    size = (n + 1) * stride
    dp = [neg_inf] * size
    bt = bytearray(size)
    dp[0] = 0
    for i in range(n + 1):
        j_lo = i - band if i > band else 0
        j_hi = i + band if i + band < m else m
        row_off = i * stride; nxt_row_off = row_off + stride
        has_i = i < n
        if has_i:
            la, na_nb, wa = v_la[i], v_nanb[i], v_win[i]
        for j in range(j_lo, j_hi + 1):
            cur = dp[row_off + j]
            if cur == neg_inf:
                continue
            if has_i and j < m:
                sc = 2 if wa == r_wb[j] else -5
                if la == r_lb[j]:
                    sc += 4
                else:
                    d_nb = na_nb - r_nbco[j]
                    sc += 3 if d_nb == 0 else (1 if (d_nb == 1 or d_nb == -1) else -2)
                nxt = cur + sc; diag_idx = nxt_row_off + j + 1
                if dp[diag_idx] < nxt:
                    dp[diag_idx] = nxt; bt[diag_idx] = 1
            if has_i:
                down_idx = nxt_row_off + j; c2 = cur - 2
                if dp[down_idx] < c2:
                    dp[down_idx] = c2; bt[down_idx] = 2
            if j < m:
                right_idx = row_off + j + 1; c2 = cur - 2
                if dp[right_idx] < c2:
                    dp[right_idx] = c2; bt[right_idx] = 3
    pairs: list[tuple[int, int]] = []
    ci, cj = n, m
    while ci > 0 or cj > 0:
        d = bt[ci * stride + cj]
        if d == 1:
            ci -= 1; cj -= 1; pairs.append((ci, cj))
        elif d == 2:
            ci -= 1
        elif d == 3:
            cj -= 1
        else:
            break
    pairs.reverse()
    return pairs


def attach_sidecar(
    rallies: list[dict],
    sidecar: dict[str, Any],
    sid_latest: dict[str, str] | None = None,
    name_to_sid: dict[str, str] | None = None,
) -> dict[str, int]:
    """Attach sidecar contact coords, court bounds, floor/crack hits, snapshots, and slot maps in-memory."""
    stats = {"matched_rallies": 0, "matched_contacts": 0, "exact_len": 0, "combo_len": 0, "with_snaps": 0, "seeds": 0}
    seeds_raw = sidecar.get("seeds") if isinstance(sidecar, dict) else None
    if not isinstance(seeds_raw, dict) or not seeds_raw:
        return stats
    was_gc = gc.isenabled()
    gc.disable()
    try:
        return _attach_sidecar_inner(rallies, seeds_raw, stats, sid_latest, name_to_sid)
    finally:
        if was_gc:
            gc.enable()


def _attach_sidecar_inner(
    rallies: list[dict],
    seeds_raw: dict[str, Any],
    stats: dict[str, int],
    sid_latest: dict[str, str] | None,
    name_to_sid: dict[str, str] | None,
) -> dict[str, int]:
    import ingest as _ing
    sid_lat, nm_sid = sid_latest or {}, name_to_sid or {}
    rep_map = {str(k): v for k, v in seeds_raw.items() if isinstance(v, dict)}
    by_seed: dict[str, list[dict]] = {}
    for r in rallies:
        if (sd := r.get("seed")) is not None and (sk := str(sd)) in rep_map:
            by_seed.setdefault(sk, []).append(r)
    for sk, vr_raw in by_seed.items():
        stats["seeds"] += 1
        entry = rep_map[sk]
        rr = entry.get("rs") or []
        by_sess: dict[str, list[dict]] = {}
        for r in vr_raw:
            by_sess.setdefault(str(r.get("session") or ""), []).append(r)
        if len(by_sess) > 1:
            vr = max((sorted(s_rs, key=_rid_num) for s_rs in by_sess.values()), key=lambda s_rs: (len(_align_seed_rallies(s_rs, rr)), -abs(len(s_rs) - len(rr))))
        else:
            vr = sorted(vr_raw, key=_rid_num)
        hw, hl, snaps = entry.get("hw"), entry.get("hl"), entry.get("snaps") or []
        snap_ts = [float(sn[0]) for sn in snaps]
        sl_raw, se_raw = entry.get("sl") or [], entry.get("se") or []
        slot_state: dict[int, tuple[str, int]] = {}
        for si_idx, row_s in enumerate(sl_raw):
            k_res, _ = _ing.resolve_player_key(str(row_s[0]), None, bool(row_s[1]), sid_lat, nm_sid)
            slot_state[si_idx] = (k_res, int(row_s[2]))
        seat_states: list[tuple[float, dict[int, tuple[str, int]]]] = [(-1e9, dict(slot_state))]
        for st_t, s_idx, s_nm, s_bot in se_raw:
            if s_idx in slot_state:
                base_sd = slot_state[s_idx][1]
                k_res, _ = _ing.resolve_player_key(str(s_nm), None, bool(s_bot), sid_lat, nm_sid)
                if k_res != _ing.CPU_KEY:
                    for oi, (ok, osd) in list(slot_state.items()):
                        if oi != s_idx and ok == k_res:
                            slot_state[oi] = (_ing.CPU_KEY, osd)
                slot_state[s_idx] = (k_res, base_sd)
                seat_states.append((float(st_t), dict(slot_state)))
        seat_ts = [x[0] for x in seat_states]
        slot_map_cache: dict[tuple[int, int], dict[int, tuple[str, int]]] = {}
        for i, j in _align_seed_rallies(vr, rr):
            r = vr[i]
            pt_set, w_tid, floor_p, crack_p, cc = rr[j]
            wb = int(w_tid) * ((-1) ** (int(pt_set) - 1))
            if int(r["winner_side"]) != wb or not cc:
                continue
            cs = r["contacts"]
            cc_combo = [x for x in cc if len(x) < 8 or x[7] == 0]
            cs_nb = [c for c in cs if c["kind"] != "block"]
            if len(cs) == len(cc):
                cmap = list(zip(cs, cc))
                stats["exact_len"] += 1
            elif len(cs_nb) == len(cc_combo) and cc_combo:
                cmap = list(zip(cs_nb, cc_combo))
                stats["combo_len"] += 1
            else:
                continue
            if r.get("z_flip") is None:
                r["z_flip"] = (-1) ** (int(pt_set) - 1)
            if r.get("half_w") is None and hw is not None:
                r["half_w"] = float(hw)
            if r.get("half_l") is None and hl is not None:
                r["half_l"] = float(hl)
            if r.get("floor_p") is None and floor_p is not None:
                r["floor_p"] = floor_p
            if r.get("crack_p") is None and crack_p is not None:
                r["crack_p"] = crack_p
            z_votes = 0
            t_min = 1e18
            t_max = -1e18
            for c, rc in cmap:
                t_c = float(rc[0])
                if c.get("t") is None:
                    c["t"] = t_c
                if t_c < t_min:
                    t_min = t_c
                if t_c > t_max:
                    t_max = t_c
                if c.get("p") is None and rc[3] is not None:
                    c["p"] = rc[3]
                if c.get("d") is None and rc[4] is not None:
                    c["d"] = rc[4]
                if c.get("tier") is None and len(rc) > 5 and rc[5] is not None:
                    c["tier"] = int(rc[5])
                if c.get("hv") is None and len(rc) > 6 and rc[6] is not None:
                    c["hv"] = bool(rc[6])
                if c.get("p") is not None and abs(float(c["p"][2])) > 1.0:
                    z_votes += int(c["side"]) * (1 if float(c["p"][2]) >= 0.0 else -1)
            r["_z_pos_sgn"] = 1 if z_votes >= 0 else -1
            if seat_states and t_max >= t_min:
                si_pos = max(0, bisect_right(seat_ts, t_min) - 1)
                r_flip = (-1) ** (int(pt_set) - 1)
                ckey = (si_pos, r_flip)
                smap = slot_map_cache.get(ckey)
                if smap is None:
                    smap = {s_k: (p_k, sd_k * r_flip) for s_k, (p_k, sd_k) in seat_states[si_pos][1].items()}
                    slot_map_cache[ckey] = smap
                if r.get("src") == "vbr":
                    p_sl = [k for k, (_, td) in sorted(smap.items()) if td == 1]
                    n_sl = [k for k, (_, td) in sorted(smap.items()) if td == -1]
                    if len(p_sl) == len(r["team_pos"]) and len(n_sl) == len(r["team_neg"]):
                        smap = {**{k: (pk, 1) for k, pk in zip(p_sl, r["team_pos"])}, **{k: (pk, -1) for k, pk in zip(n_sl, r["team_neg"])}}
                r["_slot_map"] = smap
            if snap_ts and t_max >= t_min:
                lo = bisect_left(snap_ts, t_min - 0.5)
                hi = bisect_right(snap_ts, t_max + 2.3)
                if hi > lo:
                    r["_snaps"] = snaps[lo:hi]
                    if entry.get("sv"):
                        r["_snap_ver"] = int(entry["sv"])
                    stats["with_snaps"] += 1
            stats["matched_rallies"] += 1
            stats["matched_contacts"] += len(cmap)
    return stats


def write_sidecar(path: pathlib.Path, data: dict[str, Any]) -> int:
    """Write compact gzipped JSON sidecar atomically; return compressed file bytes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    tmp_path: pathlib.Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False
        ) as tf:
            tmp_path = pathlib.Path(tf.name)
            with gzip.GzipFile(fileobj=tf, mode="wb", compresslevel=6) as gf:
                gf.write(raw)
        tmp_path.replace(path)
    except Exception:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise
    return path.stat().st_size


def find_snap_at(
    snaps: list[list[Any]] | None,
    snap_ts: list[float],
    t_target: float,
    kind: str | None = "c",
    max_dt: float = 0.08,
) -> list[Any] | None:
    if not snaps or not snap_ts:
        return None
    pos = bisect_left(snap_ts, t_target)
    best: list[Any] | None = None
    best_dt = max_dt
    for idx in (pos - 1, pos, pos + 1):
        if 0 <= idx < len(snaps):
            sn = snaps[idx]
            if kind is not None and sn[1] != kind:
                continue
            dt = abs(float(sn[0]) - t_target)
            if dt < best_dt:
                best_dt = dt
                best = sn
    return best


SP_FEAT_DIM = 8
SP_MIN_TRAIN = 50
SP_REACH_LAM = 2.0
SP_LIB_REACH_M = 1.6
SP_LIB_TAU = 2.5
_SPIN_LANDING_THRESH = 0.05
_THREAT_KINDS = frozenset({"serve", "attack", "tip", "dump"})


def threat_spatial_info(
    r: dict,
    c: dict,
    snaps: list[list[Any]] | None,
    snap_ts: list[float],
    use_floor_p: bool = False,
) -> tuple[list[float], list[tuple[str, float, float]]] | None:
    """Return `(feat8, elig_list)` for one threat contact using strictly pre-outcome contact data."""
    smap = r.get("_slot_map")
    if not snaps or not smap:
        return None
    ct, cp, cd = c.get("t"), c.get("p"), c.get("d")
    if ct is None or not isinstance(cp, (list, tuple)) or not isinstance(cd, (list, tuple)):
        return None
    if len(cp) != 3 or len(cd) != 3:
        return None
    sn = find_snap_at(snaps, snap_ts, float(ct), "c")
    if sn is None:
        return None
    px, py, pz = float(cp[0]), float(cp[1]), float(cp[2])
    vx, vy, vz = float(cd[0]), float(cd[1]), float(cd[2])
    ckind = str(c.get("kind") or "")
    is_flt = bool(c.get("is_float"))
    spin = float(sn[8] or 0.0)
    fchg = (0.0 if c.get("tier") is None else 1.0) if (ckind == "serve" and is_flt) else None
    pred = predict_landing_xz(
        px, py, pz, vx, vy, vz, target_y=BALL_FLOOR_Y, kind=ckind, is_float=is_flt,
        curve=spin, power=c.get("power"), float_charge=fchg,
    )
    fp = r.get("floor_p")
    hw = float(r.get("half_w") or DEFAULT_COURT_HW.get(5 if r.get("mode") == "5v5" else 4, 7.0))
    hl = float(r.get("half_l") or DEFAULT_COURT_HL.get(5 if r.get("mode") == "5v5" else 4, 12.8))
    has_fp = use_floor_p and is_valid_floor_p(fp, ref_z=pz)
    pred_oob = pred is not None and (abs(pred[0]) > hw or abs(pred[1]) > hl)
    fp_in = has_fp and is_valid_floor_p(fp, ref_z=pz, hw=hw, hl=hl)
    if has_fp and (abs(spin) >= _SPIN_LANDING_THRESH or (ckind == "serve" and not is_flt) or (pred_oob and fp_in)):
        lx, lz = float(fp[0]), float(fp[2])
        t_fl = pred[2] if pred is not None else 0.5
    elif pred is not None:
        lx, lz, t_fl = pred
    elif has_fp:
        lx, lz, t_fl = float(fp[0]), float(fp[2]), 0.5
    else:
        return None
    def_side = -int(c["side"])
    elig: list[tuple[str, float, float]] = []
    for pl in sn[9]:
        s_idx, sx, _sy, sz, flags, _stam = pl[:6]
        info = smap.get(s_idx)
        if not info or info[1] != def_side:
            continue
        if flags & SNAP_FLAG_AIR:
            continue
        dist = math.hypot(float(sx) - lx, float(sz) - lz)
        elig.append((info[0], dist, (dist - SP_LIB_REACH_M) / max(t_fl, 0.12)))
    if not elig:
        return None
    elig.sort(key=lambda x: x[2])
    ds = sorted(x[1] for x in elig)
    d1 = ds[0]
    d2 = ds[1] if len(ds) > 1 else d1 + 4.0
    spd = math.sqrt(vx * vx + vy * vy + vz * vz)
    flat = vy / max(math.hypot(vx, vz), 1e-4)
    feat8 = [spd, flat, py, abs(lx) / hw, abs(lz) / hl, min(t_fl, 2.5), d1, d2]
    return (feat8, elig)


def pack_threat_spatial_arrays(rallies: list[dict], r_starts: Any, n_c: int):
    """Return `(c_sp_feats[n_c, 8], c_has_sp[n_c])` with NaN everywhere spatial data is absent."""
    import numpy as np

    feats = np.full((n_c, SP_FEAT_DIM), np.nan, dtype=np.float64)
    mask = np.zeros(n_c, dtype=bool)
    isfinite = math.isfinite
    ci_l: list[int] = []; px_l: list[float] = []; py_l: list[float] = []; pz_l: list[float] = []
    vx_l: list[float] = []; vy_l: list[float] = []; vz_l: list[float] = []
    hw_l: list[float] = []; hl_l: list[float] = []; mode_l: list[int] = []  # 0=quad, 1=tip/dump, 2=float_srv, 3=curved
    ge_l: list[float] = []; crv_l: list[float] = []; fchg_l: list[float] = []
    d_gid: list[int] = []; d_sx: list[float] = []; d_sz: list[float] = []
    r_iter = rallies.items() if isinstance(rallies, dict) else enumerate(rallies)
    for ri, r in r_iter:
        snaps = r.get("_snaps"); smap = r.get("_slot_map")
        if not snaps or not smap:
            continue
        snap_ts = [float(sn[0]) for sn in snaps]
        base = int(r_starts[ri])
        is_5v5 = r.get("mode") == "5v5"
        hw = float(r.get("half_w") or DEFAULT_COURT_HW.get(5 if is_5v5 else 4, 7.0))
        hl = float(r.get("half_l") or DEFAULT_COURT_HL.get(5 if is_5v5 else 4, 12.8))
        for j, c in enumerate(r.get("contacts") or ()):
            ck = c["kind"]
            if ck not in _THREAT_KINDS:
                continue
            ct, cp, cd = c.get("t"), c.get("p"), c.get("d")
            if ct is None or not isinstance(cp, (list, tuple)) or not isinstance(cd, (list, tuple)) or len(cp) != 3 or len(cd) != 3:
                continue
            sn = find_snap_at(snaps, snap_ts, float(ct), "c")
            if sn is None:
                continue
            px, py, pz = float(cp[0]), float(cp[1]), float(cp[2])
            vx, vy, vz = float(cd[0]), float(cd[1]), float(cd[2])
            if not (isfinite(px) and isfinite(py) and isfinite(pz) and isfinite(vx) and isfinite(vy) and isfinite(vz)):
                continue
            def_side = -int(c["side"])
            ti = len(ci_l); d0 = len(d_gid)
            for pl in sn[9]:
                s_idx, sx, _sy, sz, flags, _stam = pl[:6]
                info = smap.get(s_idx)
                if info and info[1] == def_side and not (flags & SNAP_FLAG_AIR):
                    d_gid.append(ti); d_sx.append(float(sx)); d_sz.append(float(sz))
            if len(d_gid) == d0:
                continue
            spin = float(sn[8] or 0.0)
            use_c = spin if (ck in ("attack", "serve") and isfinite(spin) and abs(spin) > 1e-4) else 0.0
            ge = GRAVITY; fchg = 1.0
            if ck in ("tip", "dump"):
                md = 1
            elif ck == "serve" and bool(c.get("is_float")):
                md = 2; fchg = 0.0 if c.get("tier") is None else 1.0
            else:
                if ck == "serve":
                    ge = GRAVITY * estimate_serve_dive_g(py, vy, c.get("power"))
                md = 3 if use_c != 0.0 else 0
            ci_l.append(base + j); px_l.append(px); py_l.append(py); pz_l.append(pz)
            vx_l.append(vx); vy_l.append(vy); vz_l.append(vz); hw_l.append(hw); hl_l.append(hl)
            mode_l.append(md); ge_l.append(ge); crv_l.append(use_c); fchg_l.append(fchg)
    n_th = len(ci_l)
    if n_th == 0:
        return feats, mask
    ci_a = np.asarray(ci_l, dtype=np.int64)
    px_a = np.asarray(px_l, dtype=np.float64); py_a = np.asarray(py_l, dtype=np.float64); pz_a = np.asarray(pz_l, dtype=np.float64)
    vx_a = np.asarray(vx_l, dtype=np.float64); vy_a = np.asarray(vy_l, dtype=np.float64); vz_a = np.asarray(vz_l, dtype=np.float64)
    hw_a = np.asarray(hw_l, dtype=np.float64); hl_a = np.asarray(hl_l, dtype=np.float64); md_a = np.asarray(mode_l, dtype=np.int8)
    ge_a = np.asarray(ge_l, dtype=np.float64); crv_a = np.asarray(crv_l, dtype=np.float64); fchg_a = np.asarray(fchg_l, dtype=np.float64)
    lx_a = np.full(n_th, np.nan, dtype=np.float64); lz_a = np.full(n_th, np.nan, dtype=np.float64); tf_a = np.full(n_th, np.nan, dtype=np.float64)
    dt = PHYSICS_DT
    m0 = md_a == 0
    if np.any(m0):
        idx0 = np.flatnonzero(m0)
        ge0 = ge_a[idx0]
        vye = vy_a[idx0] + 0.5 * ge0 * dt
        a0 = 0.5 * ge0
        disc = vye * vye - 4.0 * a0 * (py_a[idx0] - BALL_FLOOR_Y)
        ok = disc >= 0.0
        idx0 = idx0[ok]
        t0 = (-vye[ok] - np.sqrt(disc[ok])) / (2.0 * a0[ok])
        good = (t0 > 0.0) & np.isfinite(t0)
        idx0 = idx0[good]; t0 = t0[good]
        lx_a[idx0] = px_a[idx0] + vx_a[idx0] * t0; lz_a[idx0] = pz_a[idx0] + vz_a[idx0] * t0; tf_a[idx0] = t0
    decay_c = math.exp(-dt / CURVE_DECAY_TIME)
    brake_keep = max(1.0 - FLOAT_BRAKE_RATE * dt, 0.0)
    fl_lo = FLOAT_DROP_H - FLOAT_DROP_BLEND; fl_span = 2.0 * FLOAT_DROP_BLEND
    for md_v in (1, 2, 3):
        idx_e = np.flatnonzero(md_a == md_v)
        if not idx_e.size:
            continue
        x = px_a[idx_e].copy(); y = py_a[idx_e].copy(); z = pz_a[idx_e].copy()
        cvx = vx_a[idx_e].copy(); cvy = vy_a[idx_e].copy(); cvz = vz_a[idx_e].copy()
        c_e = crv_a[idx_e].copy() if md_v == 3 else None
        ge_e = ge_a[idx_e].copy() if md_v == 3 else None
        ch_e = fchg_a[idx_e].copy() if md_v == 2 else None
        alive = np.ones(idx_e.size, dtype=bool)
        for step in range(1, 601):
            if idx_e.size == 0:
                break
            if md_v == 1:
                u = np.clip(-cvy / TIP_DROP_BLEND, 0.0, 1.0)
                gm = np.where(cvy < 0.0, 1.0 + (TIP_DROP_GRAVITY - 1.0) * (u * u * (3.0 - 2.0 * u)), 1.0)
                cvy += (GRAVITY * gm) * dt
            elif md_v == 2:
                neg_c = (ch_e < 1.0) & (cvy < 0.0)
                if np.any(neg_c):
                    u = np.clip((y[neg_c] - fl_lo) / fl_span, 0.0, 1.0)
                    hi = u * u * (3.0 - 2.0 * u)
                    g_low = FLOAT_DROP_G + (FLOAT_HANG_G - FLOAT_DROP_G) * hi
                    gm = np.ones_like(cvy)
                    gm[neg_c] = 1.0 + (g_low - 1.0) * (1.0 - ch_e[neg_c])
                    cvy += (GRAVITY * gm) * dt
                else:
                    cvy += GRAVITY * dt
                s = np.hypot(cvx, cvz)
                fast = s > FLOAT_BRAKE_FROM
                if np.any(fast):
                    k = (FLOAT_BRAKE_FROM + (s[fast] - FLOAT_BRAKE_FROM) * brake_keep) / s[fast]
                    cvx[fast] *= k; cvz[fast] *= k
            else:
                cvy += ge_e * dt
                sp = np.hypot(cvx, cvz)
                mov = sp > 1.0
                if np.any(mov):
                    fac = c_e[mov] * (1.0 / CURVE_REF_SPEED) * dt
                    ovx = cvx[mov]; ovz = cvz[mov]
                    cvx[mov] = ovx + ovz * fac; cvz[mov] = ovz - ovx * fac
                c_e *= decay_c
            x += cvx * dt; y += cvy * dt; z += cvz * dt
            hit = alive & (y <= BALL_FLOOR_Y) & (cvy < 0.0)
            if np.any(hit):
                ht = idx_e[hit]
                u = np.clip((BALL_FLOOR_Y - y[hit]) / (-cvy[hit]), 0.0, dt)
                lx_a[ht] = x[hit] - cvx[hit] * u; lz_a[ht] = z[hit] - cvz[hit] * u; tf_a[ht] = step * dt - u
                alive[hit] = False
                n_al = int(alive.sum())
                if n_al == 0:
                    break
                if n_al * 4 <= idx_e.size * 3 or (step & 31) == 0:
                    idx_e = idx_e[alive]; x = x[alive]; y = y[alive]; z = z[alive]
                    cvx = cvx[alive]; cvy = cvy[alive]; cvz = cvz[alive]
                    if c_e is not None:
                        c_e = c_e[alive]; ge_e = ge_e[alive]
                    if ch_e is not None:
                        ch_e = ch_e[alive]
                    alive = np.ones(n_al, dtype=bool)
    ok_th = np.isfinite(tf_a)
    if not np.any(ok_th):
        return feats, mask
    gid_a = np.asarray(d_gid, dtype=np.int32)
    dist_d = np.hypot(np.asarray(d_sx, dtype=np.float64) - lx_a[gid_a], np.asarray(d_sz, dtype=np.float64) - lz_a[gid_a])
    nd_a = np.bincount(gid_a, minlength=n_th)
    d_starts = np.cumsum(nd_a, dtype=np.int32) - nd_a
    d_off = np.arange(gid_a.size, dtype=np.int32) - d_starts[gid_a]
    max_nd = int(nd_a.max())
    dmat = np.full((n_th, max_nd), np.inf, dtype=np.float64)
    dmat[gid_a, d_off] = dist_d
    dmat.sort(axis=1)
    d1 = dmat[:, 0]
    d2 = np.where(nd_a > 1, dmat[:, 1], d1 + 4.0) if max_nd > 1 else (d1 + 4.0)
    ok_i = np.flatnonzero(ok_th)
    ci_ok = ci_a[ok_i]
    spd = np.sqrt(vx_a[ok_i] ** 2 + vy_a[ok_i] ** 2 + vz_a[ok_i] ** 2)
    flat = vy_a[ok_i] / np.maximum(np.hypot(vx_a[ok_i], vz_a[ok_i]), 1e-4)
    feats[ci_ok, 0] = spd; feats[ci_ok, 1] = flat; feats[ci_ok, 2] = py_a[ok_i]
    feats[ci_ok, 3] = np.abs(lx_a[ok_i]) / hw_a[ok_i]; feats[ci_ok, 4] = np.abs(lz_a[ok_i]) / hl_a[ok_i]
    feats[ci_ok, 5] = np.minimum(tf_a[ok_i], 2.5); feats[ci_ok, 6] = d1[ok_i]; feats[ci_ok, 7] = d2[ok_i]
    mask[ci_ok] = True
    return feats, mask


def apply_spatial_reach_fold(
    z_tr, z_va, Xsp_all, tr_m, va_m, has_sp, y_all, p_va_base,
):
    """Refine OOF reach probabilities strictly on `has_sp` rows using base logit + 8 spatial features."""
    import numpy as np
    import fast_ml

    p_va = p_va_base.copy()
    tr_sp = tr_m & has_sp
    va_sp = va_m & has_sp
    if int(tr_sp.sum()) <= SP_MIN_TRAIN or not va_sp.any():
        return p_va
    y_sp = y_all[tr_sp].astype(np.float64)
    if y_sp.min() == y_sp.max():
        return p_va
    X_tr_raw = Xsp_all[tr_sp]
    X_va_raw = Xsp_all[va_sp]
    mu = X_tr_raw.mean(axis=0)
    sd = np.maximum(X_tr_raw.std(axis=0), 1e-4)
    Xs_tr = np.column_stack([z_tr[has_sp[tr_m]], (X_tr_raw - mu) / sd])
    Xs_va = np.column_stack([z_va[has_sp[va_m]], (X_va_raw - mu) / sd])
    ws, bs = fast_ml.logistic_l2_dense(Xs_tr, y_sp, lam=SP_REACH_LAM, tol=1e-6)
    zs = Xs_va @ ws + bs
    p_va[has_sp[va_m]] = np.clip(1.0 / (1.0 + np.exp(-np.clip(zs, -35.0, 35.0))), 0.02, 0.98)
    return p_va


def attach_match_spatial_libero(
    sheets: dict[str, list[list[Any]]],
    match_to_sess_name: dict[int, str],
    rallies: list[dict],
    lib_threat_p: dict[tuple[int, int], tuple[float, float]] | None,
    mmr_key_to_idx: dict[str, int],
    display_names: dict[str, str],
    tau: float = SP_LIB_TAU,
    desig_setters: set[tuple[str, str]] | None = None,
) -> None:
    """Replace `row[9]` with combined touch+Tier-A-v2 competing-risks spatial score and append `[scov_100, untch_w, tq_100]` at `[18..20]`."""
    del tau  # Retained for caller compatibility; hazard shares come from the Tier A v2 competing-risks oracle.
    if not rallies or not match_to_sess_name:
        return
    sess_to_rallies: dict[str, list[tuple[int, dict]]] = {}
    r_iter = rallies.items() if isinstance(rallies, dict) else enumerate(rallies)
    for ri, r in r_iter:
        if r.get("_snaps") and r.get("_slot_map"):
            sess_to_rallies.setdefault(r["session"], []).append((ri, r))
    if not sess_to_rallies:
        return
    import libero_spatial
    import vbr_block_spatial

    tp_map = lib_threat_p or {}
    if desig_setters is None:
        desig_setters = libero_spatial.find_designated_setters(rallies)

    pt = libero_spatial.extract_all_threats_batch(sess_to_rallies, tp_map, desig_setters)
    a_claims: dict[tuple[int, int], tuple[str, float]] = {}
    if pt is not None:
        p_oof, w_def_oof = libero_spatial.fit_predict_tier_a_v2_packed(pt)
        th_ri = pt["ri"]; th_j = pt["j"]; th_touched = pt["touched"]
        th_t_key = pt["t_key"]; th_v_tch = pt["v_tch"]
        def_starts = pt["def_starts"]; def_ends = pt["def_ends"]
        def_keys = pt["def_keys"]; sess_th_idx = pt["sess_th_idx"]

        # Check gated Mech A handoff using calibrated Tier A v2 drop value.
        for idx_e in range(pt["n_th"]):
            if th_touched[idx_e] == 0.0:
                ri = int(th_ri[idx_e]); j = int(th_j[idx_e])
                r = rallies[ri]
                snaps = r["_snaps"]
                snap_ts = [float(sn[0]) for sn in snaps]
                blk_kp = vbr_block_spatial.find_near_blocker_drop(r, r["contacts"][j], snaps, snap_ts)
                if blk_kp is not None:
                    a_claims[(ri, j)] = (blk_kp, float(p_oof[idx_e]) * float(th_v_tch[idx_e]))

        for mi, sname in match_to_sess_name.items():
            th_indices = sess_th_idx.get(sname)
            rows = sheets.get(str(mi))
            if not th_indices or not rows:
                continue
            p_sum: dict[tuple[int, str], float] = {}
            p_wt: dict[tuple[int, str], float] = {}
            p_unt: dict[tuple[int, str], float] = {}
            p_save_pts: dict[tuple[int, str], float] = {}
            p_drop_pts: dict[tuple[int, str], float] = {}
            unique_name_ident: dict[str, tuple[int, str]] = {}
            dup_names: set[str] = set()
            for row in rows:
                nm_r = str(row[0]); ident_r = (int(row[1]), nm_r)
                if nm_r in unique_name_ident and unique_name_ident[nm_r] != ident_r:
                    dup_names.add(nm_r)
                else:
                    unique_name_ident[nm_r] = ident_r

            def _ident(kp: str) -> tuple[int, str]:
                nm_k = display_names.get(kp) or (f"Player …{kp[-4:]}" if kp.startswith("SID::") else kp.split("::", 1)[-1])
                midx = mmr_key_to_idx.get(kp, -1)
                if midx >= 0:
                    return (midx, nm_k)
                if nm_k not in dup_names and nm_k in unique_name_ident:
                    return unique_name_ident[nm_k]
                return (-1, nm_k)

            has_any = False
            for idx_e in th_indices:
                if (int(th_ri[idx_e]), int(th_j[idx_e])) in a_claims:
                    continue
                p_est = float(p_oof[idx_e]); v_tch = float(th_v_tch[idx_e])
                has_any = True
                if th_touched[idx_e] == 1.0:
                    t_key = th_t_key[idx_e]
                    # Credit saves strictly to the player who reached the ball (no free-rider credit for teammate rescues).
                    if t_key and not t_key.startswith("CPU::"):
                        ik = _ident(t_key)
                        p_sum[ik] = p_sum.get(ik, 0.0) + (1.0 - p_est)
                        p_wt[ik] = p_wt.get(ik, 0.0) + 1.0
                        p_save_pts[ik] = p_save_pts.get(ik, 0.0) + (1.0 - p_est) * v_tch
                else:
                    ds = int(def_starts[idx_e]); de = int(def_ends[idx_e])
                    for d_i in range(ds, de):
                        kp = def_keys[d_i]
                        if kp.startswith("CPU::"):
                            continue
                        wt = float(w_def_oof[d_i])
                        ik = _ident(kp)
                        p_sum[ik] = p_sum.get(ik, 0.0) - wt * p_est
                        p_wt[ik] = p_wt.get(ik, 0.0) + wt
                        p_unt[ik] = p_unt.get(ik, 0.0) + wt
                        p_drop_pts[ik] = p_drop_pts.get(ik, 0.0) + wt * p_est * v_tch
            if not has_any:
                continue
            by_ident: dict[tuple[int, str], tuple[float, float, float, float]] = {
                ik: (round(100.0 * p_sum[ik] / wt, 1), round(p_unt.get(ik, 0.0), 1), p_save_pts.get(ik, 0.0), p_drop_pts.get(ik, 0.0))
                for ik, wt in p_wt.items() if wt >= 2.0
            }
            for row in rows:
                # Show spatial threat coverage strictly on Libero-eligible rows (`r[9] is not None`).
                if len(row) > 10 and row[9] is not None:
                    val = by_ident.get((row[1], row[0]))
                    if val is not None:
                        scov_100, unt_w, sv_pts, dr_pts = val
                        tq_100 = float(row[9]); n_tch = int(row[10]); tot_wt = n_tch + unt_w
                        if tot_wt > 0:
                            comb_pts = (tq_100 / 100.0) * n_tch + sv_pts - dr_pts
                            row[9] = round(100.0 * comb_pts / tot_wt, 1)
                        row.extend([scov_100, unt_w, round(tq_100, 1)])
    vbr_block_spatial.attach_match_role_spatial_ctx(
        sheets, match_to_sess_name, sess_to_rallies, mmr_key_to_idx, display_names, a_claims=a_claims
    )


def load_sidecar(path: pathlib.Path | None) -> dict[str, Any]:
    """Load `coord_sidecar.json.gz` if present; otherwise return empty dict."""
    if path is None or not path.exists():
        return {}
    was_gc = gc.isenabled()
    gc.disable()
    try:
        with gzip.open(path, "rb") as gf:
            doc = json.loads(gf.read())
    finally:
        if was_gc:
            gc.enable()
    return doc if isinstance(doc, dict) else {}
