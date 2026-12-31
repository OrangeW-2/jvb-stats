"""Events-only `.vbr` play-by-play (PBP) reconstruction for Just Volleyball.

Rebuilds contact-only rally telemetry from the
`events` variant array of a `.vbr` replay, without touching the 30 fps 3D pose
frames. The output feeds `build_site.py`, `role_metrics.py`, and
`extra_metrics.py` unchanged and is tagged `"src": "vbr"`.

The contact classifier is a calibration of the game's own audio/impact events:

* `combo` marks a counted touch and carries the global slot index, the touch
  number, and the fail flag.
* `burst` carries contact strength (`s`), the shank arc (`vy`), and cross-net velocity (`vz`).
* `bigspike` / `fx_impact` / `combo_burst` / `shock` are presence-only booleans.
* `sfx` names separate contact subtypes; `spike` decibel values are quantized to
  1/3 dB for float serves.
* `float` with `t == "block broken!"` recovers the blocker slot on a break.
"""

from __future__ import annotations

import pathlib
from decimal import ROUND_HALF_UP, Decimal

import ingest as _ing
from pbp_arrays import normalize_t2_sets

VBR_PBP_SRC = "vbr"
CLAMP_DUR_MIN_S = 100.0
CLAMP_DUR_TOL_S = 0.05

# Event kinds the collector keeps in `v1.1` `vbr_replays.json` (and the ones this
# module can consume from a raw `.vbr` replay).
PBP_EVENT_KINDS = frozenset(
    {"point", "seat", "combo", "burst", "bigspike", "fx_impact", "combo_burst", "shock", "float", "sfx", "gust", "fsquash", "crack"}
)

SFX_ALLOW = frozenset(
    {"spike", "swing", "hit_soft", "hit_medium", "hit_hard", "block_hard", "block_soft", "block_break"}
)

PRESENCE_KINDS = frozenset({"shock"})

NEAR_WINDOW_S = 0.02
OWN_BURST_WINDOW_S = 0.005
STANDALONE_WINDOW_S = 0.01
DOUBLE_COMBO_WINDOW_S = 0.10
DEFAULT_VY = 9.0
# M1-sets (low-power spike used to set) share fx_impact/no-burst flags and vy=5.35
# with offensive dinks, differing in near-zero cross-net launch velocity |vz|.
M1_SET_VY = 5.35
M1_SET_VY_TOL = 0.5
M1_SET_MAX_VZ = 2.0


_QUANT4 = Decimal("0.0001")


def _round_half_up(value: float, digits: int) -> float:
    """Round like the collector (`MidpointRounding.AwayFromZero`) so a raw `.vbr`
    replay and a compacted `v1.1` payload yield identical contact telemetry."""
    v = float(value)
    if digits == 4 and 0.0 < v < 1e9:
        scaled = v * 10000.0
        n = int(scaled + 0.5)
        if -0.499999 < scaled - n < 0.499999:
            return n / 10000.0
    elif digits == 4 and v == 0.0:
        return v
    quant = _QUANT4 if digits == 4 else Decimal(1).scaleb(-digits)
    return float(Decimal(repr(v)).quantize(quant, rounding=ROUND_HALF_UP))


def _clamp(v: float, lo: float, hi: float) -> float:
    return lo if v < lo else (hi if v > hi else v)


def _num(val, default: float = 0.0) -> float:
    t = type(val)
    if t is float:
        return val
    if t is int:
        return float(val)
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _burst_d(burst: dict) -> dict:
    d = burst.get("d")
    return d if isinstance(d, dict) else {}


def _burst_power(burst: dict) -> float:
    return _num(_burst_d(burst).get("s"), 0.0)


def _burst_vy(burst: dict) -> float:
    """Compacted `vbr_replays.json` stores `vy`; a raw `.vbr` stores the 3D vector."""
    bd = _burst_d(burst)
    if "vy" in bd:
        return _num(bd.get("vy"), DEFAULT_VY)
    vec = bd.get("d")
    if isinstance(vec, (list, tuple)) and len(vec) > 1:
        return _num(vec[1], DEFAULT_VY)
    return DEFAULT_VY


def _burst_vz(burst: dict) -> float | None:
    """Compacted `vbr_replays.json` may store `vz`; a raw `.vbr` stores the 3D vector."""
    bd = _burst_d(burst)
    if "vz" in bd:
        return _num(bd.get("vz"), 0.0)
    vec = bd.get("d")
    if isinstance(vec, (list, tuple)) and len(vec) > 2:
        return _num(vec[2], 0.0)
    return None


def normalize_events(events: list[dict]) -> list[dict]:
    """Keep only PBP-relevant events, in original array order, with `d` as a dict."""
    out: list[dict] = []
    append = out.append
    pbp_kinds = PBP_EVENT_KINDS
    round_hu = _round_half_up
    num = _num
    for ev in events:
        if type(ev) is not dict and not isinstance(ev, dict):
            continue
        kind = ev.get("k")
        if kind not in pbp_kinds:
            continue
        raw_t = ev.get("t")
        rt = type(raw_t)
        if rt is float or rt is int:
            if 0.0 < raw_t < 1e9:
                scaled = raw_t * 10000.0
                n = int(scaled + 0.5)
                t = n / 10000.0 if -0.499999 < scaled - n < 0.499999 else round_hu(raw_t, 4)
            elif raw_t == 0.0:
                t = 0.0
            else:
                t = round_hu(raw_t, 4)
        else:
            t = round_hu(num(raw_t, 0.0), 4)
        d = ev.get("d")
        append({"t": t, "k": kind, "d": d if (type(d) is dict or isinstance(d, dict)) else {}})
    return out


_CONTACT_HIT_SFX = frozenset({"hit_soft", "hit_medium", "hit_hard", "spike"})
_BLOCK_SFX = frozenset({"block_soft", "block_hard", "block_break"})


def _near_context(ctx: list[dict], t: float) -> list[dict]:
    """Events within the contact window, trimmed to the combo's trailing cluster.

    The window is time-based (not a fixed count of stored events) so that a raw
    `.vbr` event stream and the compacted `v1.1` payload select the same contact
    cluster even though the compacted one drops non-contact events. When the
    game clamps end-of-replay timestamps (or rapid ricochets share the 20 ms
    window), trimming past an earlier `burst` or `block_*` + `fx_impact` keeps
    prior bounces from polluting this contact's `fx_impact` / `bigspike` flags.
    """
    lo = t - NEAR_WINDOW_S
    hi = t + NEAR_WINDOW_S
    near: list[dict] = []
    b_prev = b_last = -1
    for x in ctx:
        xt = x["t"]
        if lo <= xt <= hi:
            if x["k"] == "burst":
                b_prev = b_last
                b_last = len(near)
            near.append(x)
    if b_prev >= 0:
        near = near[b_prev + 1 :]
    last_blk = -1
    last_hit = -1
    blk_sfx = _BLOCK_SFX
    hit_sfx = _CONTACT_HIT_SFX
    for i, x in enumerate(near):
        if x["k"] == "sfx":
            sn = x["d"].get("n")
            if sn in blk_sfx:
                last_blk = i
            elif sn in hit_sfx:
                last_hit = i
    if last_blk >= 0 and last_hit > last_blk:
        for i in range(last_blk, last_hit):
            if near[i]["k"] == "fx_impact":
                return near[last_hit:]
    return near


def _ctx_flags(near: list[dict]) -> dict:
    sfxs: set[str] = set()
    has_big = has_fxi = has_cb = has_shk = False
    bs_val = 0.0
    vy = DEFAULT_VY
    vz = None
    pos_p = None
    dir_d = None
    tier = None
    hv = None
    spike_db = None
    has_block_break = False
    block_break_slot = -1
    sfx_allow = SFX_ALLOW
    num = _num
    for x in near:
        k = x["k"]
        xd = x["d"]
        if k == "sfx":
            sn = xd.get("n")
            if sn in sfx_allow:
                sfxs.add(sn)
                if sn == "spike" and "db" in xd:
                    spike_db = num(xd["db"], 0.0)
        elif k == "burst":
            bs_val = num(xd.get("s"), 0.0)
            if "vy" in xd:
                vy = num(xd["vy"], DEFAULT_VY)
            else:
                bvec = xd.get("d")
                vy = num(bvec[1], DEFAULT_VY) if isinstance(bvec, (list, tuple)) and len(bvec) > 1 else DEFAULT_VY
            if "vz" in xd:
                vz = num(xd["vz"], 0.0)
            else:
                bvec = xd.get("d")
                vz = num(bvec[2], 0.0) if isinstance(bvec, (list, tuple)) and len(bvec) > 2 else None
            bp = xd.get("p")
            if isinstance(bp, (list, tuple)) and len(bp) == 3:
                pos_p = [round(num(bp[0]), 4), round(num(bp[1]), 4), round(num(bp[2]), 4)]
            bvec = xd.get("d")
            if isinstance(bvec, (list, tuple)) and len(bvec) == 3:
                dir_d = [round(num(bvec[0]), 4), round(num(bvec[1]), 4), round(num(bvec[2]), 4)]
        elif k == "fx_impact":
            has_fxi = True
            hv_raw = xd.get("hv")
            if type(hv_raw) is bool:
                hv = hv_raw
            if pos_p is None:
                xp = xd.get("p")
                if isinstance(xp, (list, tuple)) and len(xp) == 3:
                    pos_p = [round(num(xp[0]), 4), round(num(xp[1]), 4), round(num(xp[2]), 4)]
            if dir_d is None:
                xa = xd.get("a")
                if isinstance(xa, (list, tuple)) and len(xa) == 3:
                    dir_d = [round(num(xa[0]), 4), round(num(xa[1]), 4), round(num(xa[2]), 4)]
        elif k == "bigspike":
            has_big = True
            tv = xd.get("t")
            if type(tv) is int:
                tier = tv
        elif k == "combo_burst":
            has_cb = True
            tv = xd.get("t")
            if type(tv) is int:
                tier = tv
        elif k == "shock":
            has_shk = True
        elif k == "float":
            if xd.get("t") == "block broken!":
                has_block_break = True
                block_break_slot = int(num(xd.get("s", -1), -1))
    return {
        "sfxs": sfxs,
        "has_big": has_big,
        "has_fxi": has_fxi,
        "has_cb": has_cb,
        "has_shk": has_shk,
        "bs_val": bs_val,
        "vy": vy,
        "vz": vz,
        "p": pos_p,
        "d": dir_d,
        "tier": tier,
        "hv": hv,
        "spike_db": spike_db,
        "has_spike_sfx": "spike" in sfxs,
        "has_block_break": has_block_break,
        "block_break_slot": block_break_slot,
    }


def _is_float_serve(flags: dict) -> bool:
    """Float serve = flat 0.60 burst power, or a `spike` dB value on the 1/3 dB grid."""
    if not flags["has_big"] and abs(flags["bs_val"] - 0.60) <= 0.01:
        return True
    db = flags["spike_db"]
    if db is not None and db <= 0.001 and abs(db * 3.0 - round(db * 3.0)) < 0.015:
        return True
    return False


def _classify(
    item_idx: int,
    p_side: int,
    prev_side: int | None,
    prev_kind: str | None,
    n_val: int,
    f_val: bool,
    flags: dict,
) -> tuple[str, bool, float]:
    """Return `(kind, is_float, power)` for one `combo` contact."""
    sfxs = flags["sfxs"]
    bs_val = flags["bs_val"]
    has_big = flags["has_big"]
    has_fxi = flags["has_fxi"]
    has_cb = flags["has_cb"]
    has_shk = flags["has_shk"]

    if item_idx == 0:
        db = flags["spike_db"]
        if db is not None:
            power = _clamp((db + 6.0) / 6.0, 0.0, 1.5)
        elif has_big and bs_val >= 1.7:
            power = _clamp((bs_val / 1.755 - 0.6) / 0.4, 0.0, 1.5)
        else:
            power = _clamp(bs_val, 0.0, 1.5)
        return "serve", _is_float_serve(flags), power
    if n_val == 0 and f_val:
        return "block", False, bs_val if bs_val > 0 else 0.8
    if has_fxi and "hit_medium" in sfxs:
        return "dump", False, max(0.0, (bs_val - 0.50) / 0.60)
    if has_fxi and not has_cb and not has_big:
        vz = flags["vz"]
        if (
            n_val == 2
            and vz is not None
            and abs(vz) < M1_SET_MAX_VZ
            and abs(flags["vy"] - M1_SET_VY) < M1_SET_VY_TOL
        ):
            return "set", False, _clamp((bs_val - 0.25) / 0.45, 0.0, 1.0)
        return "tip", False, _clamp((bs_val - 0.55) / 0.50, 0.0, 1.0)
    if has_fxi:
        if has_big and bs_val >= 1.5:
            return "attack", False, _clamp((bs_val - 1.05) / 0.70, 0.85, 1.5)
        return "attack", False, _clamp((bs_val - 0.50) / 0.50, 0.0, 0.95)
    if "hit_soft" in sfxs and not has_big and abs(bs_val - 0.35) <= 0.01:
        return "shank", False, 0.2
    if prev_side is not None and p_side != prev_side:
        if has_shk and bs_val >= 1.3 and flags["vy"] < 7.2:
            return "shank", False, 0.2
        if (
            "hit_soft" in sfxs
            and not has_big
            and bs_val < 0.40
            and prev_kind not in ("attack", "tip", "dump")
        ):
            return "set", False, _clamp((bs_val - 0.25) / 0.45, 0.0, 1.0)
        if prev_kind == "serve":
            return "receive", False, 0.2
        if prev_kind in ("attack", "tip", "dump"):
            return "dig", False, 0.2
        return "bump", False, 0.2
    if f_val and n_val == 3:
        return "shank", False, 0.2
    if "hit_soft" in sfxs and not has_big and not has_shk and (n_val == 2 or bs_val < 0.40):
        return "set", False, _clamp((bs_val - 0.25) / 0.45, 0.0, 1.0)
    return "bump", False, 0.2


def _standalone_contacts(
    buf: list[dict],
    own_t: float | None,
    is_preceding: bool,
    clamped_dur: float | None = None,
) -> list[dict]:
    """Extract non-combo contacts (block / carom) from `burst` events in a buffer."""
    out: list[dict] = []
    own_burst = -1
    if is_preceding and own_t is not None:
        for bi in range(len(buf) - 1, -1, -1):
            if buf[bi]["k"] == "burst" and abs(buf[bi]["t"] - own_t) <= OWN_BURST_WINDOW_S:
                own_burst = bi  # the burst paired with the following combo
                break
    seen_bb_sfx: set[int] = set()
    for bi, ev in enumerate(buf):
        if ev["k"] != "burst" or bi == own_burst:
            continue
        bt = ev["t"]
        window = [x for x in buf if abs(x["t"] - bt) <= STANDALONE_WINDOW_S]
        flags = _ctx_flags(window)
        sfxs = flags["sfxs"]
        slot = -2
        power = 1.0
        blk_sub: str | None = None
        ed = ev.get("d")
        raw_hint = ed.get("slot") if isinstance(ed, dict) else None
        hint_slot = int(raw_hint) if isinstance(raw_hint, (int, float)) and not isinstance(raw_hint, bool) and int(raw_hint) >= 0 else -1
        if clamped_dur is not None and abs(bt - clamped_dur) < CLAMP_DUR_TOL_S:
            hint_slot = -1
        if "block_break" in sfxs:
            # A broken block emits 2+ bursts (break marker + continuation spike) sharing one sfx.
            bb_idxs = [
                xi for xi, x in enumerate(buf)
                if x["k"] == "sfx" and x["d"].get("n") == "block_break" and abs(x["t"] - bt) <= STANDALONE_WINDOW_S
            ]
            if bb_idxs and all(xi in seen_bb_sfx for xi in bb_idxs):
                continue
            seen_bb_sfx.update(bb_idxs)
            slot = flags["block_break_slot"] if (flags["has_block_break"] and flags["block_break_slot"] >= 0) else hint_slot
            kind, blk_sub, power = "block", "break", 1.0
        elif "block_hard" in sfxs:
            slot, kind, blk_sub, power = hint_slot, "block", "standalone", _burst_power(ev)
        elif isinstance(ed, dict) and ed.get("_silent_blk"):
            slot, kind, blk_sub, power = hint_slot, "block", "standalone", _burst_power(ev)
        elif "hit_soft" in sfxs and abs(_burst_power(ev) - 0.8) <= 0.01 and "block_soft" not in sfxs:
            slot, kind, power = hint_slot, "carom", 1.0
        else:
            continue
        item_out = {"slot": slot, "kind": kind, "power": power, "standalone": True, "t": bt, "p": flags["p"], "d": flags["d"]}
        if blk_sub is not None:
            item_out["blk_sub"] = blk_sub
        out.append(item_out)
    return out


def _combo_segments(raw: list[dict]) -> tuple[list[dict], list[dict]]:
    """Split a rally into `combo` segments (with context buffers) plus a tail buffer.

    Adjacent `(n=0, f=True)` + `(n=1, f=False)` combos on the same slot within
    0.10 s collapse into one contact, which removes false extra contacts on hard
    receives.
    """
    segs: list[dict] = []
    buf: list[dict] = []
    for ev in raw:
        if ev["k"] == "combo":
            segs.append({"ev": ev, "buf": buf})
            buf = []
        else:
            buf.append(ev)
    tail = buf

    merged: list[dict] = []
    for seg in segs:
        if merged:
            prev = merged[-1]
            pd, cd = prev["ev"]["d"], seg["ev"]["d"]
            pn, pf = int(_num(pd.get("n", -1), -1)), bool(pd.get("f"))
            cn, cf = int(_num(cd.get("n", -1), -1)), bool(cd.get("f"))
            same_slot = int(_num(pd.get("s", -1), -1)) == int(_num(cd.get("s", -2), -2))
            if pn == 0 and pf and cn == 1 and not cf and same_slot and abs(seg["ev"]["t"] - prev["ev"]["t"]) <= DOUBLE_COMBO_WINDOW_S:
                prev["buf"] = prev["buf"] + [prev["ev"]] + seg["buf"]
                prev["ev"] = seg["ev"]
                continue
        merged.append({"ev": seg["ev"], "buf": seg["buf"]})
    return merged, tail


def _slot_contact(slot: int, active_slots: dict[int, dict], last_side: int | None) -> dict:
    if slot >= 0 and slot in active_slots:
        info = active_slots[slot]
        return {"key": info["key"], "name": info["name"], "side": info["tid"], "slot": slot}
    if slot == -1:
        side = -last_side if last_side in (1, -1) else 0
        return {"key": None, "name": None, "side": side, "slot": -1}
    return {"key": None, "name": None, "side": 0, "slot": slot}


def build_rally_contacts(
    raw: list[dict],
    active_slots: dict[int, dict],
    clamped_dur: float | None = None,
) -> list[dict]:
    """Turn one rally's events (excluding the `point` event) into classified contacts."""
    segs, tail = _combo_segments(raw)
    ordered: list[dict] = []
    for seg_idx, seg in enumerate(segs):
        # The events in front of the first combo are debris from the previous
        # rally (the ball landing after the point event), never a real contact.
        if seg_idx > 0:
            for st in _standalone_contacts(seg["buf"], seg["ev"]["t"], True, clamped_dur=clamped_dur):
                ordered.append(st)
        ordered.append({"slot": int(_num(seg["ev"]["d"].get("s", -1), -1)), "combo": seg["ev"], "buf": seg["buf"]})
    for st in _standalone_contacts(tail, None, False, clamped_dur=clamped_dur):
        ordered.append(st)

    contacts: list[dict] = []
    side_touch_no = 0
    last_touch_side = 0
    for item in ordered:
        if item.get("combo") is None:
            pos = _slot_contact(item["slot"], active_slots, last_touch_side)
            kind = item["kind"]
            power = item["power"]
            is_float = False
            c_t = item.get("t")
            c_p, c_d, c_tier, c_hv = item.get("p"), item.get("d"), None, None
            c_blk_sub = item.get("blk_sub") if kind == "block" else None
        else:
            combo = item["combo"]
            cd = combo["d"]
            pos = _slot_contact(int(_num(cd.get("s", -1), -1)), active_slots, last_touch_side)
            near = _near_context(item["buf"] + [combo], combo["t"])
            flags = _ctx_flags(near)
            prev = contacts[-1] if contacts else None
            kind, is_float, power = _classify(
                len(contacts),
                pos["side"],
                prev["side"] if prev else None,
                prev["kind"] if prev else None,
                int(_num(cd.get("n", -1), -1)),
                bool(cd.get("f")),
                flags,
            )
            item["flags"] = flags
            c_t = combo["t"]
            c_p, c_d, c_tier, c_hv = flags["p"], flags["d"], flags["tier"], flags["hv"]
            c_blk_sub = "combo" if kind == "block" else None

        if kind == "block":
            side_touch_no = last_touch_side = 0
        else:
            side_touch_no = (side_touch_no + 1) if pos["side"] == last_touch_side else 1
            last_touch_side = pos["side"]
        entry = {
            "key": pos["key"],
            "name": pos["name"],
            "side": pos["side"],
            "kind": kind,
            "touch_no": side_touch_no,
            "power": round(float(power), 4),
            "is_float": bool(is_float),
            "_flags": item.get("flags"),
        }
        if c_t is not None:
            entry["t"] = round(float(c_t), 3)
        if c_p is not None:
            entry["p"] = c_p
        if c_d is not None:
            entry["d"] = c_d
        if c_tier is not None:
            entry["tier"] = c_tier
        if c_hv is not None:
            entry["hv"] = c_hv
        if c_blk_sub is not None:
            entry["blk_sub"] = c_blk_sub
        contacts.append(entry)
    normalize_t2_sets(contacts)
    return contacts


def _key_disp(k: str, sid_latest: dict[str, str]) -> str:
    if k.startswith("SID::"):
        sid = k[5:]
        return sid_latest.get(sid) or sid
    return k[6:] if k.startswith("NAME::") else k


def _resolve_seat_key(
    raw_name: str,
    side: int,
    sid_latest: dict[str, str],
    name_to_sid: dict[str, str],
    name_override: dict[tuple[int, str], tuple[str, str]] | None = None,
) -> tuple[str, str]:
    key, disp = _ing.resolve_player_key(raw_name, None, False, sid_latest, name_to_sid)
    if key.startswith("NAME::") and name_override:
        base_nm, _ = _ing.strip_cpu_suffix(raw_name)
        ov = name_override.get((side, base_nm))
        if ov is not None:
            return ov
    return key, disp


def _apply_seat(
    sd: dict,
    active_slots: dict[int, dict],
    sid_latest: dict[str, str],
    name_to_sid: dict[str, str],
    name_override: dict[tuple[int, str], tuple[str, str]] | None = None,
) -> None:
    idx = int(_num(sd.get("s", -1), -1))
    cur = active_slots.get(idx)
    if cur is None:
        return
    if sd.get("bot"):
        cur["key"], cur["name"] = _ing.CPU_KEY, "[CPU]"
        return
    raw_name = str(sd.get("name", "")).strip()
    key, disp = _resolve_seat_key(raw_name, cur["side"], sid_latest, name_to_sid, name_override)
    if key:
        # Clear any prior slot held by this player on a direct team/seat switch without bot=True.
        if key != _ing.CPU_KEY:
            for other_idx, other in active_slots.items():
                if other_idx != idx and other["key"] == key:
                    other["key"], other["name"] = _ing.CPU_KEY, "[CPU]"
        cur["key"], cur["name"] = key, disp


def _backfill_pruned_departures(
    evs: list[dict],
    active_slots: dict[int, dict],
    slot_raw: dict[int, tuple[str, bool]],
    sid_latest: dict[str, str],
    name_to_sid: dict[str, str],
) -> set[int]:
    """Recover pruned joiners from a slot's first observed '<name> (CPU)' departure event."""
    touched, observed_joined, vacated_dups = set(), set(), set()
    for ev in evs:
        if ev["k"] != "seat":
            continue
        sd = ev["d"]
        idx = int(_num(sd.get("s", -1), -1))
        if idx not in active_slots:
            continue
        if idx not in touched and sd.get("bot"):
            dep_base, has_sfx = _ing.strip_cpu_suffix(str(sd.get("name", "")).strip())
            dep_key, dep_disp = _ing.resolve_player_key(dep_base, None, False, sid_latest, name_to_sid) if (has_sfx and dep_base) else ("", "")
            if dep_key and dep_key != _ing.CPU_KEY and dep_key != active_slots[idx]["key"] and dep_key not in observed_joined:
                for other_idx, other in active_slots.items():
                    if other_idx != idx and other_idx not in touched and other["key"] == dep_key:
                        other["key"], other["name"] = _ing.CPU_KEY, "[CPU]"
                        slot_raw[other_idx] = ("", True)
                        vacated_dups.add(other_idx)
                active_slots[idx]["key"], active_slots[idx]["name"] = dep_key, dep_disp
                slot_raw[idx] = (dep_base, False)
        elif not sd.get("bot"):
            jk, _ = _ing.resolve_player_key(str(sd.get("name", "")).strip(), None, False, sid_latest, name_to_sid)
            if jk and jk != _ing.CPU_KEY:
                observed_joined.add(jk)
        touched.add(idx)
    return vacated_dups


def _reconcile_vbr_slots_with_profile(
    session_ts: float,
    meta: dict,
    mode: str,
    pruned: bool,
    pts: list[dict],
    evs: list[dict],
    active_slots: dict[int, dict],
    slot_raw: dict[int, tuple[str, bool]],
    vacated_dups: set[int],
    sid_latest: dict[str, str],
    name_to_sid: dict[str, str],
    prof_recs: list,
    prof_idx: dict | None = None,
) -> dict[tuple[int, str], tuple[str, str]]:
    """Disambiguate unlinked names and backfill pruned `.vbr` slots from the matching profile record."""
    hs, aws = int(_num(meta.get("home_sets", 0), 0)), int(_num(meta.get("away_sets", 0), 0))
    if not mode or hs + aws <= 0:
        return {}

    obs_keys: dict[int, set[str]] = {1: set(), -1: set()}
    obs_names: dict[int, set[str]] = {1: set(), -1: set()}

    def _rec_obs(side: int, key: str, raw_nm: str) -> None:
        if side in obs_keys and key and key != _ing.CPU_KEY:
            obs_keys[side].add(key)
            if key.startswith("NAME::") and (bn := _ing.strip_cpu_suffix(raw_nm)[0]):
                obs_names[side].add(bn)

    for idx, info in active_slots.items():
        _rec_obs(info["side"], info["key"], slot_raw[idx][0])
    for ev in evs:
        if ev["k"] != "seat":
            continue
        sd, idx = ev["d"], int(_num(ev["d"].get("s", -1), -1))
        if idx not in active_slots:
            continue
        raw_nm, has_sfx = _ing.strip_cpu_suffix(str(sd.get("name", "")).strip()) if sd.get("bot") else (str(sd.get("name", "")).strip(), True)
        if has_sfx and raw_nm:
            _rec_obs(active_slots[idx]["side"], _ing.resolve_player_key(raw_nm, None, False, sid_latest, name_to_sid)[0], raw_nm)

    def _side_ov(okeys: set[str], onames: set[str], pm_set: set[str], pm_nk: dict[str, set[str]]) -> int:
        hit = set(okeys & pm_set)
        for nm in onames:
            if (ks := pm_nk.get(nm)) and len(ks) == 1:
                hit.update(ks)
        return len(hit)

    stage, sets_sorted = str(meta.get("stage", "")), sorted((hs, aws))
    last_w = int(_num(pts[-1]["d"].get("w", 0), 0))
    # `point.d["w"]` is already in Set-1 (`base_side`) polarity, regardless of set count.
    vbr_win_side = last_w if last_w in (1, -1) else 0
    b = int(session_ts // 120.0)
    cands = (pm for pm in prof_recs if pm.mode == mode) if prof_idx is None else (pm for bk in (b - 1, b, b + 1) for _, pm in prof_idx.get((mode, bk), ()))

    best_match = None
    for pm in cands:
        if abs(session_ts - pm.ts) > 120.0 or sorted((pm.sets_a, pm.sets_b)) != sets_sorted or (stage and pm.stage and stage != pm.stage):
            continue
        pm_a = {k for k in pm.team_a if k != _ing.CPU_KEY}
        pm_b = {k for k in pm.team_b if k != _ing.CPU_KEY}
        direct = _side_ov(obs_keys[1], obs_names[1], pm_a, pm.name_keys_a) + _side_ov(obs_keys[-1], obs_names[-1], pm_b, pm.name_keys_b)
        swapped = _side_ov(obs_keys[1], obs_names[1], pm_b, pm.name_keys_b) + _side_ov(obs_keys[-1], obs_names[-1], pm_a, pm.name_keys_a)
        overlap = max(direct, swapped)
        if overlap < 2 or direct == swapped:
            continue
        if direct > swapped:
            auth_by_side, auth_nk, auth_order = {1: pm_a, -1: pm_b}, {1: pm.name_keys_a, -1: pm.name_keys_b}, {1: list(pm.team_a), -1: list(pm.team_b)}
        else:
            auth_by_side, auth_nk, auth_order = {1: pm_b, -1: pm_a}, {1: pm.name_keys_b, -1: pm.name_keys_a}, {1: list(pm.team_b), -1: list(pm.team_a)}
        if vbr_win_side in auth_by_side and auth_by_side[vbr_win_side] is not (pm_a if pm.winner == "A" else pm_b):
            continue
        score = (-overlap, abs(session_ts - pm.ts))
        if best_match is None or score < best_match[0]:
            best_match = (score, auth_by_side, auth_nk, auth_order)

    if best_match is None:
        return {}
    _, auth_by_side, auth_nk, auth_order = best_match

    # Step C1: match-scoped name disambiguation (applies to both pruned and unpruned).
    name_override: dict[tuple[int, str], tuple[str, str]] = {}
    for side in (1, -1):
        for nm, ks in auth_nk[side].items():
            sid_ks = [k for k in ks if k.startswith("SID::")]
            if len(sid_ks) == 1:
                name_override[(side, nm)] = (sid_ks[0], _key_disp(sid_ks[0], sid_latest))
        by_disp: dict[str, list[str]] = {}
        for k in auth_by_side[side]:
            if k.startswith("SID::") and (dn := sid_latest.get(k[5:])):
                by_disp.setdefault(dn, []).append(k)
        for dn, ks in by_disp.items():
            if len(ks) == 1 and (side, dn) not in name_override:
                name_override[(side, dn)] = (ks[0], _key_disp(ks[0], sid_latest))

    for idx, info in active_slots.items():
        if info["key"].startswith("NAME::") and (ov := name_override.get((info["side"], _ing.strip_cpu_suffix(slot_raw[idx][0])[0]))) is not None:
            info["key"], info["name"] = ov

    # Step C2: simulate seat events with name_override.
    sim = {idx: {"key": info["key"], "from_initial": True} for idx, info in active_slots.items()}
    departed_slots: set[tuple[int, str]] = set()
    seat_seen: dict[int, set[str]] = {1: set(), -1: set()}
    last_dep_by_slot: dict[int, str] = {}
    seen_dup: set[int] = set(vacated_dups)
    for ev in evs:
        if ev["k"] != "seat":
            continue
        sd, idx = ev["d"], int(_num(ev["d"].get("s", -1), -1))
        if idx not in sim:
            continue
        side = active_slots[idx]["side"]
        if sd.get("bot"):
            dep_base, has_sfx = _ing.strip_cpu_suffix(str(sd.get("name", "")).strip())
            if has_sfx and dep_base:
                dep_key, _ = _resolve_seat_key(dep_base, side, sid_latest, name_to_sid, name_override)
                if dep_key and dep_key != _ing.CPU_KEY:
                    departed_slots.add((idx, dep_key))
                    if side in seat_seen:
                        seat_seen[side].add(dep_key)
                    last_dep_by_slot[idx] = dep_key
            else:
                last_dep_by_slot.pop(idx, None)
            sim[idx]["key"], sim[idx]["from_initial"] = _ing.CPU_KEY, False
            continue
        key, _ = _resolve_seat_key(str(sd.get("name", "")).strip(), side, sid_latest, name_to_sid, name_override)
        if not key:
            continue
        if key != _ing.CPU_KEY:
            if side in seat_seen:
                seat_seen[side].add(key)
            for other_idx, other in sim.items():
                if other_idx != idx and other["key"] == key:
                    if other["from_initial"] and other_idx not in seen_dup and (other_idx, key) not in departed_slots:
                        seen_dup.add(other_idx)
                    other["key"], other["from_initial"] = _ing.CPU_KEY, False
        sim[idx]["key"], sim[idx]["from_initial"] = key, False
        last_dep_by_slot.pop(idx, None)

    # Step C3: reconcile stale pruned slots or link renamed unlinked final occupants.
    for side in (1, -1):
        side_slots = sorted(idx for idx, info in active_slots.items() if info["side"] == side)
        if pruned:
            stale = [idx for idx in side_slots if idx in seen_dup or (sim[idx]["from_initial"] and sim[idx]["key"] not in auth_by_side[side])]
            stale_set = set(stale)
            obs_kept = {sim[idx]["key"] for idx in side_slots if idx not in stale_set and sim[idx]["key"] != _ing.CPU_KEY} | seat_seen[side]
            other_confirmed = {
                sim[idx]["key"] for idx, info in active_slots.items()
                if info["side"] == -side and (not sim[idx]["from_initial"] or sim[idx]["key"] in auth_by_side[-side]) and sim[idx]["key"] != _ing.CPU_KEY
            } | seat_seen[-side]
            missing = (auth_by_side[side] - obs_kept) - other_confirmed
            if len(stale) == 1 and len(missing) == 1:
                mk = next(iter(missing))
                active_slots[stale[0]]["key"], active_slots[stale[0]]["name"] = mk, _key_disp(mk, sid_latest)
            elif len(stale) >= 2 and len(missing) >= 2 and len(side_slots) == len(auth_order[side]):
                order_ok, assign = True, []
                for pos, idx in enumerate(side_slots):
                    ak = auth_order[side][pos]
                    if idx not in stale_set:
                        if not (sim[idx]["key"] == ak or (sim[idx]["key"] == _ing.CPU_KEY and last_dep_by_slot.get(idx) == ak)):
                            order_ok = False
                            break
                    elif ak not in missing:
                        order_ok = False
                        break
                    else:
                        assign.append((idx, ak))
                if order_ok and len({ak for _, ak in assign}) == len(stale):
                    for idx, ak in assign:
                        active_slots[idx]["key"], active_slots[idx]["name"] = ak, _key_disp(ak, sid_latest)
        else:
            unlinked_final = [idx for idx in side_slots if sim[idx]["key"].startswith("NAME::") and sim[idx]["key"] not in auth_by_side[side]]
            obs_all = {sim[idx]["key"] for idx in side_slots if sim[idx]["key"] != _ing.CPU_KEY} | seat_seen[side]
            other_all = {sim[idx]["key"] for idx, info in active_slots.items() if info["side"] == -side and sim[idx]["key"] != _ing.CPU_KEY} | seat_seen[-side]
            missing = (auth_by_side[side] - obs_all) - other_all
            if len(unlinked_final) == 1 and len(missing) == 1:
                uidx, mk = unlinked_final[0], next(iter(missing))
                old_k, disp = sim[uidx]["key"], _key_disp(mk, sid_latest)
                name_override[(side, old_k[6:])] = (mk, disp)
                if active_slots[uidx]["key"] == old_k:
                    active_slots[uidx]["key"], active_slots[uidx]["name"] = mk, disp
    return name_override


def reconstruct_vbr_session_rallies(
    source_name: str,
    session_ts: float,
    meta: dict,
    slots: list[dict],
    events: list[dict],
    sid_latest: dict[str, str],
    name_to_sid: dict[str, str],
    prof_recs: list | None = None,
    prof_idx: dict | None = None,
) -> list[dict]:
    """Reconstruct contact-only PBP rallies from one `.vbr` replay (events only)."""
    return reconstruct_with_stats(
        source_name, session_ts, meta, slots, events, sid_latest, name_to_sid,
        prof_recs=prof_recs, prof_idx=prof_idx,
    )[0]


def reconstruct_with_stats(
    source_name: str,
    session_ts: float,
    meta: dict,
    slots: list[dict],
    events: list[dict],
    sid_latest: dict[str, str],
    name_to_sid: dict[str, str],
    prof_recs: list | None = None,
    prof_idx: dict | None = None,
) -> tuple[list[dict], dict]:
    """Same as :func:`reconstruct_vbr_session_rallies`, also returning counters."""
    stats = {"rallies": 0, "skipped_no_humans": 0, "skipped_pruned_first": 0, "skipped_bad_winner": 0}
    if not meta.get("online") or meta.get("practice"):
        return [], stats

    evs = normalize_events(events)
    if not any(e["k"] == "combo" for e in evs):
        return [], stats
    pts = [e for e in evs if e["k"] == "point"]
    if not pts:
        return [], stats

    first_pt_t = pts[0]["t"]
    dur = float(_num(meta.get("duration", 0.0), 0.0))
    pruned = first_pt_t >= _ing.VBR_PRUNE_CHUNK_S and (dur <= 0.0 or dur >= 900.0)
    # Ring-buffer-pruned replays clamp late event timestamps to `duration`, which
    # causes pre-fix browser uploads to attribute late blocks/caroms to a stale frame.
    clamped_dur = (
        dur
        if dur > CLAMP_DUR_MIN_S and sum(1 for p in pts if abs(p["t"] - dur) < CLAMP_DUR_TOL_S) >= 2
        else None
    )
    tot_sets = int(_num(meta.get("home_sets", 0), 0)) + int(_num(meta.get("away_sets", 0), 0))
    set_pts = int(_num(meta.get("set_points", 0), 0))
    set0 = _ing.infer_vbr_start_set([(p["t"], p["d"]) for p in pts], dur, total_sets=tot_sets, set_points=set_pts)
    set0_flip = (-1) ** (set0 - 1)
    # `d["w"]` is a stable home/away polarity, whereas unpruned `slots[*]["side"]`
    # starts in `set0` and must be normalized back to Set-1 polarity via `set0_flip`.
    cur_set = int(_num(pts[0]["d"].get("set", 1), 1) or 1) if pruned else set0
    flip = (-1) ** (cur_set - 1)

    stem = pathlib.PurePosixPath(source_name).stem
    base_sess = pathlib.PurePosixPath(source_name).name
    ts_z = int(_num(meta.get("team_size", 0), 0))
    mode = f"{ts_z}v{ts_z}" if ts_z else ""
    seed = meta.get("match_seed")
    sess_name = f"{base_sess}#{seed}" if seed is not None else base_sess

    active_slots: dict[int, dict] = {}
    slot_raw: dict[int, tuple[str, bool]] = {}
    for idx, s in enumerate(slots):
        if not isinstance(s, dict):
            continue
        raw_name = str(s.get("name", "")).strip()
        is_bot = bool(s.get("is_bot", False))
        key, disp = _ing.resolve_player_key(raw_name, None, is_bot, sid_latest, name_to_sid)
        base_side = int(_num(s.get("side", 0), 0)) * set0_flip
        active_slots[idx] = {"key": key, "name": disp, "side": base_side, "tid": base_side * flip}
        slot_raw[idx] = (raw_name, is_bot)

    vacated_dups = _backfill_pruned_departures(evs, active_slots, slot_raw, sid_latest, name_to_sid) if pruned else set()
    has_unlinked = any(v["key"].startswith("NAME::") for v in active_slots.values()) or any(
        ev["k"] == "seat"
        and not ev["d"].get("bot")
        and _ing.resolve_player_key(str(ev["d"].get("name", "")).strip(), None, False, sid_latest, name_to_sid)[0].startswith("NAME::")
        for ev in evs
    )
    name_override: dict[tuple[int, str], tuple[str, str]] = {}
    if prof_recs and (pruned or has_unlinked):
        name_override = _reconcile_vbr_slots_with_profile(
            session_ts, meta, mode, pruned, pts, evs, active_slots, slot_raw,
            vacated_dups, sid_latest, name_to_sid, prof_recs, prof_idx,
        )

    def set_flip(new_flip: int) -> None:
        nonlocal flip
        if new_flip == flip:
            return
        flip = new_flip
        for info in active_slots.values():
            info["tid"] = info["side"] * flip

    blk_attr_ok = bool(meta.get("blk_attr"))
    out: list[dict] = []
    buf: list[dict] = []
    rally_idx = 0
    for ev in evs:
        if ev["k"] == "seat":
            _apply_seat(ev["d"], active_slots, sid_latest, name_to_sid, name_override)
            continue
        buf.append(ev)
        if ev["k"] != "point":
            continue

        pd = ev["d"]
        pt_set = int(_num(pd.get("set", cur_set), cur_set) or cur_set)
        if ev is pts[0] and not pruned and pt_set < set0:
            buf = []
            continue
        if pt_set > cur_set:
            cur_set = pt_set
            set_flip((-1) ** (cur_set - 1))
        w_tid = int(_num(pd.get("w", 0), 0))
        winner_side = w_tid * flip
        raw = buf[:-1]
        buf = []
        if w_tid not in (1, -1):
            stats["skipped_bad_winner"] += 1
            continue
        team_pos = [v["key"] for v in active_slots.values() if v["tid"] == 1]
        team_neg = [v["key"] for v in active_slots.values() if v["tid"] == -1]
        if not any(k and k != _ing.CPU_KEY for k in team_pos) or not any(k and k != _ing.CPU_KEY for k in team_neg):
            stats["skipped_no_humans"] += 1
            continue
        contacts = build_rally_contacts(raw, active_slots, clamped_dur=clamped_dur)
        if not contacts:
            continue
        if pruned and rally_idx == 0:
            f0 = contacts[0].get("_flags") or {}
            if not f0.get("has_fxi") and not f0.get("has_spike_sfx"):
                stats["skipped_pruned_first"] += 1
                rally_idx += 1
                continue
        for c in contacts:
            c.pop("_flags", None)
        floor_p = None
        crack_p = None
        for ev_r in raw:
            if ev_r["k"] == "gust" and isinstance(ev_r["d"].get("p"), (list, tuple)) and len(ev_r["d"]["p"]) == 3:
                gp = ev_r["d"]["p"]
                if _num(gp[1]) >= 0.04:
                    floor_p = [round(_num(gp[0]), 3), round(_num(gp[1]), 3), round(_num(gp[2]), 3)]
            elif ev_r["k"] == "crack" and isinstance(ev_r["d"].get("p"), (list, tuple)) and len(ev_r["d"]["p"]) == 3:
                cp = ev_r["d"]["p"]
                crack_p = [round(_num(cp[0]), 3), round(_num(cp[1]), 3), round(_num(cp[2]), 3)]
        row = {
            "rally_id": f"{stem}#{rally_idx + 1}",
            "session": sess_name,
            "seed": seed,
            "ts": round(session_ts, 1),
            "mode": mode,
            "team_pos": team_pos,
            "team_neg": team_neg,
            "winner_side": winner_side,
            "reason": str(pd.get("r", "")),
            "src": VBR_PBP_SRC,
            "z_flip": flip,
            "contacts": contacts,
        }
        if meta.get("half_w") is not None:
            row["half_w"] = round(_num(meta["half_w"]), 2)
        if meta.get("half_l") is not None:
            row["half_l"] = round(_num(meta["half_l"]), 2)
        if floor_p is not None:
            row["floor_p"] = floor_p
        if crack_p is not None:
            row["crack_p"] = crack_p
        if blk_attr_ok:
            row["block_ok"] = True
        out.append(row)
        stats["rallies"] += 1
        rally_idx += 1
    return out, stats
