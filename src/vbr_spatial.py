"""Compact v10 key-moment snapshot extraction, physics helpers, and sidecar I/O."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
import gzip
import json
import math
import pathlib
import tempfile
from typing import Any

GRAVITY = -11.0
BALL_FLOOR_Y = 0.30
GUST_Y = 0.06
NET_LOW_Y = 2.48
DEFAULT_COURT_HW = {3: 5.6, 4: 7.0, 5: 7.3}
DEFAULT_COURT_HL = {3: 11.0, 4: 12.8, 5: 13.2}

SNAP_FLAG_AIR = 1
SNAP_FLAG_BLOCK_HIT = 2
SNAP_FLAG_DIVE_LOCK = 4
SNAP_FLAG_BLOCK_HIT_OT = 8
SNAP_HIDE_Y = -10.0
BALL_HIDE_Y = -50.0
MAX_SNAP_DT_S = 0.15
FLOOR_DEDUP_S = 0.04
OWN_BURST_WIN_S = 0.005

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


def _vec3_r2(val: Any) -> list[float] | None:
    if not isinstance(val, (list, tuple)) or len(val) != 3:
        return None
    try:
        x, y, z = float(val[0]), float(val[1]), float(val[2])
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
        return None
    return [round(x, 2), round(y, 2), round(z, 2)]


TIP_GRAVITY_RAMP = 80.0
TIP_GRAVITY_CAP = -28.0
FLOAT_DRAG_C = 0.032
BLK_SPD_LAM = 50.0


def predict_landing_xz(
    px: float, py: float, pz: float,
    vx: float, vy: float, vz: float,
    target_y: float = BALL_FLOOR_Y,
    g: float = GRAVITY,
    kind: str | None = None,
    is_float: bool = False,
) -> tuple[float, float, float] | None:
    """Ballistic landing `(x, z, t_flight)` calibrated by contact physics mode."""
    if not all(math.isfinite(v) for v in (px, py, pz, vx, vy, vz)):
        return None
    if kind in ("tip", "dump"):
        x, y, z = px, py, pz
        cvx, cvy, cvz = vx, vy, vz
        dt = 0.005
        t_neg = 0.0
        for step in range(1, 801):
            if cvy < 0.0:
                t_neg += dt
                ay = max(TIP_GRAVITY_CAP, g - TIP_GRAVITY_RAMP * t_neg)
            else:
                ay = g
            cvy += ay * dt
            x += cvx * dt
            y += cvy * dt
            z += cvz * dt
            if y <= target_y:
                return (x, z, step * dt)
        return None
    if kind == "serve" and is_float:
        x, y, z = px, py, pz
        cvx, cvy, cvz = vx, vy, vz
        dt = 0.005
        for step in range(1, 801):
            vh = math.hypot(cvx, cvz)
            cvx -= FLOAT_DRAG_C * vh * cvx * dt
            cvz -= FLOAT_DRAG_C * vh * cvz * dt
            cvy += g * dt
            x += cvx * dt
            y += cvy * dt
            z += cvz * dt
            if y <= target_y:
                return (x, z, step * dt)
        return None
    a = 0.5 * g
    c = py - target_y
    disc = vy * vy - 4.0 * a * c
    if disc < 0.0:
        return None
    sd = math.sqrt(disc)
    # a < 0, so the positive forward root is (-vy - sd) / (2*a).
    t = (-vy - sd) / (2.0 * a)
    if t <= 0.0 or not math.isfinite(t):
        return None
    return (px + vx * t, pz + vz * t, t)


def collect_snap_triggers(events: list[dict]) -> list[tuple[float, str]]:
    """Return sorted `(t, kind)` snapshot triggers: 'c' combo, 'b' standalone burst, 'f' floor hit."""
    raw: list[tuple[float, str]] = []
    combo_ts: list[float] = []
    for ev in events:
        if not isinstance(ev, dict):
            continue
        k = ev.get("k")
        if k == "combo":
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


def _encode_frame_snap(fr: tuple[float, ...], t_ev: float, kind: str, n_slots: int) -> list[Any]:
    bx, by, bz = fr[2], fr[3], fr[4]
    if by < BALL_HIDE_Y or not all(math.isfinite(fr[j]) for j in range(2, 8)):
        b_vals: list[float | None] = [None, None, None, None, None, None, None]
    else:
        spin = fr[_HDR_SPIN] if len(fr) > _HDR_SPIN and math.isfinite(fr[_HDR_SPIN]) else 0.0
        b_vals = [_r2(bx), _r2(by), _r2(bz), _r2(fr[5]), _r2(fr[6]), _r2(fr[7]), _r2(spin)]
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
        if (f24 & (_F24_DIVE_BURNOUT | _F24_EXHAUSTED_LOCK)) or fr[off + _PLY_GETUP_T] > 0.05:
            flags |= SNAP_FLAG_DIVE_LOCK
        if f24 & _F24_BLOCK_HIT_OT:
            flags |= SNAP_FLAG_BLOCK_HIT_OT
        stam = (f24 >> _F24_STAMINA_SHIFT) & _F24_STAMINA_MASK
        players.append([s, _r2(px), _r2(py), _r2(pz), flags, stam])
    return [_r3(t_ev), kind, *b_vals, players]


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
    if not triggers:
        return []
    t0 = read_frame(0)[0]
    t_end = read_frame(n_frames - 1)[0] if n_frames > 1 else t0
    span = t_end - t0
    fps = ((n_frames - 1) / span) if span > 1.0 else ((n_frames / duration) if duration > 1.0 else 30.0)
    snaps: list[list[Any]] = []
    for t_ev, kind in triggers:
        est = max(0, min(n_frames - 1, int(round((t_ev - t0) * fps))))
        ft = read_frame(est)[0]
        if abs(ft - t_ev) > 0.05:
            est = max(0, min(n_frames - 1, est + int(round((t_ev - ft) * fps))))
        best_fi = est
        best_dt = abs(read_frame(est)[0] - t_ev)
        for fi in (est - 2, est - 1, est + 1, est + 2):
            if 0 <= fi < n_frames:
                d = abs(read_frame(fi)[0] - t_ev)
                if d < best_dt:
                    best_dt = d
                    best_fi = fi
        if best_dt > MAX_SNAP_DT_S:
            continue
        snaps.append(_encode_frame_snap(read_frame(best_fi), t_ev, kind, n_slots))
    return snaps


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
            if gp is not None:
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
            bp = _vec3_r2(last_burst.get("p")) if (last_burst and abs(t - last_bt) <= 0.025) else None
            bd = _vec3_r2(last_burst.get("d")) if (last_burst and abs(t - last_bt) <= 0.025) else None
            cur_c.append([_r3(t), s_idx, n_val, bp, bd, pending_tier, 1 if pending_hv else (0 if pending_hv is False else None), 0])
            combo_ts.append(t)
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
            pending_tier = None
            pending_hv = None
            last_sfx_near = []
    return {
        "hw": hw,
        "hl": hl,
        "st": int(set0),
        "blk": 1 if meta.get("blk_attr") else 0,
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
    """Monotonic banded DP aligning archive/vbr rallies to sidecar rallies by winner & contact count."""
    n, m = len(vr), len(rr)
    if n == 0 or m == 0:
        return []
    band = max(12, abs(n - m) + 10)
    neg_inf = -10**9
    dp: dict[tuple[int, int], int] = {(0, 0): 0}
    bt: dict[tuple[int, int], tuple[int, int, bool]] = {}
    for i in range(n + 1):
        j_lo = max(0, i - band)
        j_hi = min(m, i + band)
        for j in range(j_lo, j_hi + 1):
            cur = dp.get((i, j), neg_inf)
            if cur == neg_inf:
                continue
            if i < n and j < m:
                cs = vr[i]["contacts"]
                cc = rr[j][4]
                la, lb = len(cs), len(cc)
                na_nb = sum(1 for c in cs if c["kind"] != "block")
                nb_co = sum(1 for x in cc if len(x) < 8 or x[7] == 0)
                wb = int(rr[j][1]) * ((-1) ** (int(rr[j][0]) - 1))
                sc = 2 if int(vr[i]["winner_side"]) == wb else -5
                if la == lb:
                    sc += 4
                elif na_nb == nb_co:
                    sc += 3
                elif abs(na_nb - nb_co) == 1:
                    sc += 1
                else:
                    sc -= 2
                nxt = cur + sc
                if dp.get((i + 1, j + 1), neg_inf) < nxt:
                    dp[(i + 1, j + 1)] = nxt
                    bt[(i + 1, j + 1)] = (i, j, True)
            if i < n and dp.get((i + 1, j), neg_inf) < cur - 2:
                dp[(i + 1, j)] = cur - 2
                bt[(i + 1, j)] = (i, j, False)
            if j < m and dp.get((i, j + 1), neg_inf) < cur - 2:
                dp[(i, j + 1)] = cur - 2
                bt[(i, j + 1)] = (i, j, False)
    pairs: list[tuple[int, int]] = []
    ci, cj = n, m
    while (ci, cj) != (0, 0) and (ci, cj) in bt:
        pi, pj, is_match = bt[(ci, cj)]
        if is_match:
            pairs.append((pi, pj))
        ci, cj = pi, pj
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
    import ingest as _ing
    sid_lat = sid_latest or {}
    nm_sid = name_to_sid or {}
    rep_map = {str(k): v for k, v in seeds_raw.items() if isinstance(v, dict)}
    by_seed: dict[str, list[dict]] = {}
    for r in rallies:
        sd = r.get("seed")
        if sd is None:
            continue
        sk = str(sd)
        if sk in rep_map:
            by_seed.setdefault(sk, []).append(r)
    for sk, vr_raw in by_seed.items():
        stats["seeds"] += 1
        vr = sorted(vr_raw, key=_rid_num)
        entry = rep_map[sk]
        rr = entry.get("rs") or []
        hw = entry.get("hw")
        hl = entry.get("hl")
        snaps = entry.get("snaps") or []
        snap_ts = [float(sn[0]) for sn in snaps]
        sl_raw = entry.get("sl") or []
        se_raw = entry.get("se") or []
        slot_state: dict[int, tuple[str, int]] = {}
        for si_idx, row_s in enumerate(sl_raw):
            raw_nm, is_bot, base_sd = str(row_s[0]), bool(row_s[1]), int(row_s[2])
            k_res, _ = _ing.resolve_player_key(raw_nm, None, is_bot, sid_lat, nm_sid)
            slot_state[si_idx] = (k_res, base_sd)
        se_ptr = 0
        # Build snapshot-time slot lookup once per rally via monotonic seat pointer.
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
                cur_sl = seat_states[si_pos][1]
                r_flip = (-1) ** (int(pt_set) - 1)
                r["_slot_map"] = {s_k: (p_k, sd_k * r_flip) for s_k, (p_k, sd_k) in cur_sl.items()}
            if snap_ts and t_max >= t_min:
                lo = bisect_left(snap_ts, t_min - 0.5)
                hi = bisect_right(snap_ts, t_max + 1.5)
                if hi > lo:
                    r["_snaps"] = snaps[lo:hi]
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
    use_floor_p: bool = True,
) -> tuple[list[float], list[tuple[str, float, float]]] | None:
    """Return `(feat8, elig_list)` for one threat contact using threat-contact snapshot, or None."""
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
    pred = predict_landing_xz(px, py, pz, vx, vy, vz, target_y=BALL_FLOOR_Y, kind=ckind, is_float=is_flt)
    fp = r.get("floor_p")
    spin = float(sn[8] or 0.0)
    hw = float(r.get("half_w") or DEFAULT_COURT_HW.get(5 if r.get("mode") == "5v5" else 4, 7.0))
    hl = float(r.get("half_l") or DEFAULT_COURT_HL.get(5 if r.get("mode") == "5v5" else 4, 12.8))
    has_fp = use_floor_p and isinstance(fp, (list, tuple)) and len(fp) == 3
    # Non-float serves mix g=-11 flat and g=-29 topspin, so always trust observed floor_p on terminal non-float serves.
    pred_oob = pred is not None and (abs(pred[0]) > hw or abs(pred[1]) > hl)
    fp_in = has_fp and abs(float(fp[0])) <= hw + 0.5 and abs(float(fp[2])) <= hl + 0.5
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
    for s_idx, sx, _sy, sz, flags, _stam in sn[9]:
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
    for ri, r in enumerate(rallies):
        snaps = r.get("_snaps")
        if not snaps or not r.get("_slot_map"):
            continue
        snap_ts = [float(sn[0]) for sn in snaps]
        base = int(r_starts[ri])
        for j, c in enumerate(r.get("contacts") or ()):
            if c["kind"] not in _THREAT_KINDS:
                continue
            res = threat_spatial_info(r, c, snaps, snap_ts, use_floor_p=(j == len(r["contacts"]) - 1))
            if res is not None:
                feats[base + j] = res[0]
                mask[base + j] = True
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
) -> None:
    """Replace `row[9]` with combined touch+spatial score and append `[scov_100, untch_w, tq_100]` at `[18..20]` on snapped matches."""
    if not rallies or not match_to_sess_name:
        return
    sess_to_rallies: dict[str, list[tuple[int, dict]]] = {}
    for ri, r in enumerate(rallies):
        if r.get("_snaps") and r.get("_slot_map"):
            sess_to_rallies.setdefault(r["session"], []).append((ri, r))
    if not sess_to_rallies:
        return
    tp_map = lib_threat_p or {}
    for mi, sname in match_to_sess_name.items():
        sr_list = sess_to_rallies.get(sname)
        rows = sheets.get(str(mi))
        if not sr_list or not rows:
            continue
        p_sum: dict[tuple[int, str], float] = {}
        p_wt: dict[tuple[int, str], float] = {}
        p_unt: dict[tuple[int, str], float] = {}
        p_save_pts: dict[tuple[int, str], float] = {}
        p_drop_pts: dict[tuple[int, str], float] = {}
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
            if nm_k not in dup_names and nm_k in unique_name_ident:
                return unique_name_ident[nm_k]
            return (-1, nm_k)

        has_any = False
        for ri, r in sr_list:
            cs = r["contacts"]
            w = r["winner_side"]
            L = len(cs)
            snaps = r["_snaps"]
            snap_ts = [float(sn[0]) for sn in snaps]
            for j, c in enumerate(cs):
                if c["kind"] not in _THREAT_KINDS:
                    continue
                t_key: str | None = None
                if j == L - 1:
                    if c["side"] != w:
                        continue
                    touched = 0
                else:
                    nx = cs[j + 1]
                    if nx["side"] != c["side"] and nx["kind"] != "block":
                        touched = 1
                        t_key = nx.get("key")
                    else:
                        continue
                tp_val = tp_map.get((ri, j))
                if tp_val is None:
                    continue
                p_est, v_tch = float(tp_val[0]), float(tp_val[1])
                info = threat_spatial_info(r, c, snaps, snap_ts, use_floor_p=(touched == 0))
                if info is None:
                    continue
                _, elig = info
                has_any = True
                if touched == 1:
                    # Credit saves strictly to the player who reached the ball (no free-rider credit for teammate rescues).
                    if t_key and not t_key.startswith("CPU::"):
                        ik = _ident(t_key)
                        p_sum[ik] = p_sum.get(ik, 0.0) + (1.0 - p_est)
                        p_wt[ik] = p_wt.get(ik, 0.0) + 1.0
                        p_save_pts[ik] = p_save_pts.get(ik, 0.0) + (1.0 - p_est) * v_tch
                else:
                    m0 = elig[0][2]
                    exps = [math.exp(-max(-20.0, min(20.0, (e[2] - m0) / tau))) for e in elig]
                    s_ex = sum(exps)
                    for (kp, _, _), ev in zip(elig, exps):
                        if kp.startswith("CPU::"):
                            continue
                        wt = ev / s_ex
                        ik = _ident(kp)
                        p_sum[ik] = p_sum.get(ik, 0.0) - wt * p_est
                        p_wt[ik] = p_wt.get(ik, 0.0) + wt
                        p_unt[ik] = p_unt.get(ik, 0.0) + wt
                        p_drop_pts[ik] = p_drop_pts.get(ik, 0.0) + wt * p_est * v_tch
        if not has_any:
            continue
        by_ident: dict[tuple[int, str], tuple[float, float, float, float]] = {
            ik: (
                round(100.0 * p_sum[ik] / wt, 1),
                round(p_unt.get(ik, 0.0), 1),
                p_save_pts.get(ik, 0.0),
                p_drop_pts.get(ik, 0.0),
            )
            for ik, wt in p_wt.items() if wt >= 2.0
        }
        for row in rows:
            # Show spatial threat coverage strictly on Libero-eligible rows (`r[9] is not None`).
            if len(row) > 10 and row[9] is not None:
                val = by_ident.get((row[1], row[0]))
                if val is not None:
                    scov_100, unt_w, sv_pts, dr_pts = val
                    tq_100 = float(row[9])
                    n_tch = int(row[10])
                    tot_wt = n_tch + unt_w
                    if tot_wt > 0:
                        comb_pts = (tq_100 / 100.0) * n_tch + sv_pts - dr_pts
                        row[9] = round(100.0 * comb_pts / tot_wt, 1)
                    row.extend([scov_100, unt_w, round(tq_100, 1)])
    _attach_match_role_spatial_ctx(sheets, match_to_sess_name, sess_to_rallies, mmr_key_to_idx, display_names)


def _count_near_air_blockers(sn: list[Any], smap: dict[int, tuple[str, int]], att_side: int, bx: float) -> int:
    def_side = -att_side
    return sum(
        1 for s_idx, sx, _sy, sz, flags, _stam in sn[9]
        if (info := smap.get(s_idx)) and info[1] == def_side and (flags & SNAP_FLAG_AIR)
        and abs(float(sz)) < 2.8 and abs(float(sx) - bx) < 2.5
    )


def _attach_match_role_spatial_ctx(
    sheets: dict[str, list[list[Any]]],
    match_to_sess_name: dict[int, str],
    sess_to_rallies: dict[str, list[tuple[int, dict]]],
    mmr_key_to_idx: dict[str, int],
    display_names: dict[str, str],
) -> None:
    """Speed-adjust `row[11]` Block EPA on snapped matches and append optional role spatial context at `row[21]`."""
    import hashlib
    import numpy as np

    blk_samples: list[tuple[int, float, float]] = []
    for sname, sr_list in sess_to_rallies.items():
        fold = int(hashlib.md5(sname.encode()).hexdigest(), 16) % 5
        for _ri, r in sr_list:
            cs = r["contacts"]
            w = r["winner_side"]
            for j, c in enumerate(cs):
                if c["kind"] == "block" and j > 0 and c.get("key") and not c["key"].startswith("CPU::"):
                    d0 = cs[j - 1].get("d")
                    if isinstance(d0, (list, tuple)) and len(d0) == 3:
                        spd = math.sqrt(float(d0[0]) ** 2 + float(d0[1]) ** 2 + float(d0[2]) ** 2)
                        blk_samples.append((fold, spd, 1.0 if c["side"] == w else 0.0))
    blk_slope_by_fold: dict[int, tuple[float, float]] = {}
    if len(blk_samples) >= 50:
        f_arr = np.array([x[0] for x in blk_samples], dtype=np.int32)
        s_arr = np.array([x[1] for x in blk_samples], dtype=np.float64)
        y_arr = np.array([x[2] for x in blk_samples], dtype=np.float64)
        for fold in range(5):
            tr = f_arr != fold
            if int(tr.sum()) < 20:
                blk_slope_by_fold[fold] = (float(s_arr.mean()), 0.0)
                continue
            mu_s = float(s_arr[tr].mean())
            sc = s_arr[tr] - mu_s
            beta = float(np.dot(sc, y_arr[tr] - float(y_arr[tr].mean())) / (float(np.dot(sc, sc)) + BLK_SPD_LAM))
            blk_slope_by_fold[fold] = (mu_s, beta)

    def _med(xs: list[float]) -> float | None:
        if not xs:
            return None
        s = sorted(xs)
        n = len(s)
        return round(s[n // 2] if n % 2 else 0.5 * (s[n // 2 - 1] + s[n // 2]), 2)

    for mi, sname in match_to_sess_name.items():
        sr_list = sess_to_rallies.get(sname)
        rows = sheets.get(str(mi))
        if not sr_list or not rows:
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

        mu_s, beta_s = blk_slope_by_fold.get(int(hashlib.md5(sname.encode()).hexdigest(), 16) % 5, (0.0, 0.0))
        sp_acc: dict[tuple[int, str], list[Any]] = {}
        st_acc: dict[tuple[int, str], list[list[float]]] = {}
        bl_acc: dict[tuple[int, str], list[Any]] = {}
        tm_open: dict[int, list[int]] = {0: [0, 0], 1: [0, 0]}
        row_team = {(int(r[1]), str(r[0])): int(r[2]) for r in rows}

        for _ri, r in sr_list:
            cs = r["contacts"]
            snaps = r["_snaps"]
            smap = r["_slot_map"]
            sts = [float(sn[0]) for sn in snaps]
            for j, c in enumerate(cs):
                kp = c.get("key")
                if not kp or kp.startswith("CPU::"):
                    continue
                ik = _ident(kp)
                ck = c["kind"]
                cp, cd, ct = c.get("p"), c.get("d"), c.get("t")
                if ck == "attack" and c.get("touch_no") != 2 and isinstance(cp, (list, tuple)) and len(cp) == 3 and ct is not None:
                    sn = find_snap_at(snaps, sts, float(ct), "c")
                    if sn is not None:
                        nb = _count_near_air_blockers(sn, smap, int(c["side"]), float(cp[0]))
                        sa = sp_acc.setdefault(ik, [0, 0, 0, 0, [], []])
                        sa[0] += 1
                        sa[1 + min(2, nb)] += 1
                        sa[5].append(float(cp[1]))
                        if isinstance(cd, (list, tuple)) and len(cd) == 3:
                            sa[4].append(math.sqrt(float(cd[0]) ** 2 + float(cd[1]) ** 2 + float(cd[2]) ** 2))
                        att_tm = row_team.get(ik)
                        if att_tm in (0, 1):
                            def_tm = 1 - att_tm
                            tm_open[def_tm][1] += 1
                            if nb == 0:
                                tm_open[def_tm][0] += 1
                        if j > 0 and cs[j - 1]["side"] == c["side"] and cs[j - 1]["kind"] == "set" and cs[j - 1].get("t") is not None:
                            sp_k = cs[j - 1].get("key")
                            if sp_k and not sp_k.startswith("CPU::"):
                                sd = st_acc.setdefault(_ident(sp_k), [[], [], [], [], []])
                                sd[0].append(float(ct) - float(cs[j - 1]["t"]))
                                sd[1].append(float(nb))
                                sd[2].append(float(cp[1]))
                if c.get("touch_no") == 2 and isinstance(cp, (list, tuple)) and len(cp) == 3:
                    if ck == "set":
                        st_acc.setdefault(ik, [[], [], [], [], []])[3].append(float(cp[1]))
                    elif ck in ("dump", "attack", "tip"):
                        st_acc.setdefault(ik, [[], [], [], [], []])[4].append(float(cp[1]))
                if ck == "block" and j > 0:
                    d0 = cs[j - 1].get("d")
                    if isinstance(d0, (list, tuple)) and len(d0) == 3:
                        spd = math.sqrt(float(d0[0]) ** 2 + float(d0[1]) ** 2 + float(d0[2]) ** 2)
                        ba = bl_acc.setdefault(ik, [0.0, []])
                        # Higher incoming speed lowers expected block win%, so credit positive adjustment above mean speed.
                        ba[0] += beta_s * (mu_s - spd)
                        ba[1].append(spd)

        for row in rows:
            ik = (int(row[1]), str(row[0]))
            ctx: dict[str, Any] = {}
            if row[5] is not None and (sa := sp_acc.get(ik)) and sa[0] > 0:
                ctx["sp"] = [sa[0], sa[1], sa[2], sa[3], _med(sa[4]), _med(sa[5])]
            if row[7] is not None and (sd := st_acc.get(ik)) and (sd[0] or sd[3] or sd[4]):
                avg_blk = round(sum(sd[1]) / len(sd[1]), 2) if sd[1] else None
                ctx["st"] = [_med(sd[0]), avg_blk, _med(sd[2]), _med(sd[3]), _med(sd[4])]
            if row[11] is not None and (row[12] or 0) > 0 and (ba := bl_acc.get(ik)) and ba[1]:
                raw_b = float(row[11])
                row[11] = round(raw_b + ba[0], 2)
                to = tm_open.get(int(row[2]), [0, 0])
                ctx["bl"] = [round(raw_b, 2), _med(ba[1]), to[0], to[1]]
            if ctx:
                while len(row) < 21:
                    row.append(None)
                row.append(ctx)


def load_sidecar(path: pathlib.Path | None) -> dict[str, Any]:
    """Load `coord_sidecar.json.gz` if present; otherwise return empty dict."""
    if path is None or not path.exists():
        return {}
    with gzip.open(path, "rb") as gf:
        doc = json.loads(gf.read())
    return doc if isinstance(doc, dict) else {}
