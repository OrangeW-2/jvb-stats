"""Events-only `.vbr` play-by-play (PBP) reconstruction for Just Volleyball.

Rebuilds contact-only rally telemetry from the
`events` variant array of a `.vbr` replay, without touching the 30 fps 3D pose
frames. The output feeds `build_site.py`, `role_metrics.py`, and
`extra_metrics.py` unchanged and is tagged `"src": "vbr"`.

The contact classifier is a calibration of the game's own audio/impact events:

* `combo` marks a counted touch and carries the global slot index, the touch
  number, and the fail flag.
* `burst` carries contact strength (`s`) and the shank arc (`vy`).
* `bigspike` / `fx_impact` / `combo_burst` / `shock` are presence-only booleans.
* `sfx` names separate contact subtypes; `spike` decibel values are quantized to
  1/3 dB for float serves.
* `float` with `t == "block broken!"` recovers the blocker slot on a break.
"""

from __future__ import annotations

import pathlib
from decimal import ROUND_HALF_UP, Decimal

import ingest as _ing

VBR_PBP_SRC = "vbr"

# Event kinds the collector keeps in `v1.1` `vbr_replays.json` (and the ones this
# module can consume from a raw `.vbr` replay).
PBP_EVENT_KINDS = frozenset(
    {"point", "seat", "combo", "burst", "bigspike", "fx_impact", "combo_burst", "shock", "float", "sfx"}
)

SFX_ALLOW = frozenset(
    {"spike", "swing", "hit_soft", "hit_medium", "hit_hard", "block_hard", "block_soft", "block_break"}
)

PRESENCE_KINDS = frozenset({"bigspike", "fx_impact", "combo_burst", "shock"})

NEAR_WINDOW_S = 0.02
OWN_BURST_WINDOW_S = 0.005
STANDALONE_WINDOW_S = 0.01
DOUBLE_COMBO_WINDOW_S = 0.10
DEFAULT_VY = 9.0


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


def normalize_events(events: list[dict]) -> list[dict]:
    """Keep only PBP-relevant events, in original array order, with `d` as a dict."""
    out: list[dict] = []
    for ev in events:
        if not isinstance(ev, dict):
            continue
        kind = ev.get("k")
        if kind not in PBP_EVENT_KINDS:
            continue
        raw_t = ev.get("t")
        if isinstance(raw_t, (int, float)) and not isinstance(raw_t, bool):
            if 0.0 < raw_t < 1e9:
                scaled = raw_t * 10000.0
                n = int(scaled + 0.5)
                t = n / 10000.0 if -0.499999 < scaled - n < 0.499999 else _round_half_up(raw_t, 4)
            elif raw_t == 0.0:
                t = float(raw_t)
            else:
                t = _round_half_up(raw_t, 4)
        else:
            t = _round_half_up(_num(raw_t, 0.0), 4)
        d = ev.get("d")
        out.append({"t": t, "k": kind, "d": d if isinstance(d, dict) else {}})
    return out


def _near_context(ctx: list[dict], t: float) -> list[dict]:
    """Events within the contact window, newest last.

    The window is time-based (not a fixed count of stored events) so that a raw
    `.vbr` event stream and the compacted `v1.1` payload select the same contact
    cluster even though the compacted one drops non-contact events.
    """
    return [x for x in ctx if abs(x["t"] - t) <= NEAR_WINDOW_S]


def _ctx_flags(near: list[dict]) -> dict:
    sfxs = {x["d"].get("n") for x in near if x["k"] == "sfx" and x["d"].get("n") in SFX_ALLOW}
    flags = {
        "sfxs": sfxs,
        "has_big": any(x["k"] == "bigspike" for x in near),
        "has_fxi": any(x["k"] == "fx_impact" for x in near),
        "has_cb": any(x["k"] == "combo_burst" for x in near),
        "has_shk": any(x["k"] == "shock" for x in near),
        "bs_val": 0.0,
        "vy": DEFAULT_VY,
        "spike_db": None,
        "has_spike_sfx": "spike" in sfxs,
        "has_block_break": False,
        "block_break_slot": -1,
    }
    for x in near:
        if x["k"] == "burst":
            flags["bs_val"] = _burst_power(x)
            flags["vy"] = _burst_vy(x)
        elif x["k"] == "sfx" and x["d"].get("n") == "spike" and "db" in x["d"]:
            flags["spike_db"] = _num(x["d"].get("db"), 0.0)
        elif x["k"] == "float":
            if x["d"].get("t") == "block broken!":
                flags["has_block_break"] = True
                flags["block_break_slot"] = int(_num(x["d"].get("s", -1), -1))
    return flags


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
        power = _clamp((bs_val - 1.05) / 0.70, 0.0, 1.5) if (has_big and bs_val >= 1.7) else _clamp(bs_val, 0.0, 1.5)
        return "serve", _is_float_serve(flags), power
    if n_val == 0 and f_val:
        return "block", False, bs_val if bs_val > 0 else 0.8
    if has_fxi and "hit_medium" in sfxs:
        return "dump", False, max(0.0, (bs_val - 0.50) / 0.60)
    if has_fxi and not has_cb and not has_big:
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


def _standalone_contacts(buf: list[dict], own_t: float | None, is_preceding: bool) -> list[dict]:
    """Extract non-combo contacts (block / carom) from `burst` events in a buffer."""
    out: list[dict] = []
    own_burst = -1
    if is_preceding and own_t is not None:
        for bi, ev in enumerate(buf):
            if ev["k"] == "burst" and abs(ev["t"] - own_t) <= OWN_BURST_WINDOW_S:
                own_burst = bi  # the burst paired with the following combo
    for bi, ev in enumerate(buf):
        if ev["k"] != "burst" or bi == own_burst:
            continue
        bt = ev["t"]
        window = [x for x in buf if abs(x["t"] - bt) <= STANDALONE_WINDOW_S]
        flags = _ctx_flags(window)
        sfxs = flags["sfxs"]
        slot = -2
        power = 1.0
        ed = ev.get("d")
        raw_hint = ed.get("slot") if isinstance(ed, dict) else None
        hint_slot = int(raw_hint) if isinstance(raw_hint, (int, float)) and not isinstance(raw_hint, bool) and int(raw_hint) >= 0 else -1
        if "block_break" in sfxs:
            slot = flags["block_break_slot"] if (flags["has_block_break"] and flags["block_break_slot"] >= 0) else hint_slot
            kind = "block"
            power = 1.0
        elif "block_hard" in sfxs:
            slot, kind, power = hint_slot, "block", _burst_power(ev)
        elif "hit_soft" in sfxs and abs(_burst_power(ev) - 0.8) <= 0.01 and "block_soft" not in sfxs:
            slot, kind, power = hint_slot, "carom", 1.0
        else:
            continue
        out.append({"slot": slot, "kind": kind, "power": power, "standalone": True})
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


def build_rally_contacts(raw: list[dict], active_slots: dict[int, dict]) -> list[dict]:
    """Turn one rally's events (excluding the `point` event) into classified contacts."""
    segs, tail = _combo_segments(raw)
    ordered: list[dict] = []
    for seg_idx, seg in enumerate(segs):
        # The events in front of the first combo are debris from the previous
        # rally (the ball landing after the point event), never a real contact.
        if seg_idx > 0:
            for st in _standalone_contacts(seg["buf"], seg["ev"]["t"], True):
                ordered.append(st)
        ordered.append({"slot": int(_num(seg["ev"]["d"].get("s", -1), -1)), "combo": seg["ev"], "buf": seg["buf"]})
    for st in _standalone_contacts(tail, None, False):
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

        if kind == "block":
            side_touch_no = last_touch_side = 0
        else:
            side_touch_no = (side_touch_no + 1) if pos["side"] == last_touch_side else 1
            last_touch_side = pos["side"]
        contacts.append(
            {
                "key": pos["key"],
                "name": pos["name"],
                "side": pos["side"],
                "kind": kind,
                "touch_no": side_touch_no,
                "power": round(float(power), 4),
                "is_float": bool(is_float),
                "_flags": item.get("flags"),
            }
        )
    return contacts


def _apply_seat(sd: dict, active_slots: dict[int, dict], sid_latest: dict[str, str], name_to_sid: dict[str, str]) -> None:
    idx = int(_num(sd.get("s", -1), -1))
    cur = active_slots.get(idx)
    if cur is None:
        return
    if sd.get("bot"):
        cur["key"], cur["name"] = _ing.CPU_KEY, "[CPU]"
        return
    raw_name = str(sd.get("name", "")).strip()
    key, disp = _ing.resolve_player_key(raw_name, None, False, sid_latest, name_to_sid)
    if key:
        # Clear any prior slot held by this player on a direct team/seat switch without bot=True.
        if key != _ing.CPU_KEY:
            for other_idx, other in active_slots.items():
                if other_idx != idx and other["key"] == key:
                    other["key"], other["name"] = _ing.CPU_KEY, "[CPU]"
        cur["key"], cur["name"] = key, disp


def reconstruct_vbr_session_rallies(
    source_name: str,
    session_ts: float,
    meta: dict,
    slots: list[dict],
    events: list[dict],
    sid_latest: dict[str, str],
    name_to_sid: dict[str, str],
) -> list[dict]:
    """Reconstruct contact-only PBP rallies from one `.vbr` replay (events only)."""
    return reconstruct_with_stats(
        source_name, session_ts, meta, slots, events, sid_latest, name_to_sid
    )[0]


def reconstruct_with_stats(
    source_name: str,
    session_ts: float,
    meta: dict,
    slots: list[dict],
    events: list[dict],
    sid_latest: dict[str, str],
    name_to_sid: dict[str, str],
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
    tot_sets = int(_num(meta.get("home_sets", 0), 0)) + int(_num(meta.get("away_sets", 0), 0))
    set_pts = int(_num(meta.get("set_points", 0), 0))
    set0 = _ing.infer_vbr_start_set([(p["t"], p["d"]) for p in pts], dur, total_sets=tot_sets, set_points=set_pts)
    set0_flip = (-1) ** (set0 - 1)
    # `d["w"]` is a stable home/away polarity, whereas unpruned `slots[*]["side"]`
    # starts in `set0` and must be normalized back to Set-1 polarity via `set0_flip`.
    cur_set = int(_num(pts[0]["d"].get("set", 1), 1) or 1) if pruned else set0
    flip = (-1) ** (cur_set - 1)

    stem = pathlib.PurePosixPath(source_name).stem
    sess_name = pathlib.PurePosixPath(source_name).name
    ts_z = int(_num(meta.get("team_size", 0), 0))
    mode = f"{ts_z}v{ts_z}" if ts_z else ""
    seed = meta.get("match_seed")

    active_slots: dict[int, dict] = {}
    for idx, s in enumerate(slots):
        if not isinstance(s, dict):
            continue
        raw_name = str(s.get("name", "")).strip()
        is_bot = bool(s.get("is_bot", False))
        key, disp = _ing.resolve_player_key(raw_name, None, is_bot, sid_latest, name_to_sid)
        base_side = int(_num(s.get("side", 0), 0)) * set0_flip
        active_slots[idx] = {"key": key, "name": disp, "side": base_side, "tid": base_side * flip}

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
            _apply_seat(ev["d"], active_slots, sid_latest, name_to_sid)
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
        contacts = build_rally_contacts(raw, active_slots)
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
            "contacts": contacts,
        }
        if blk_attr_ok:
            row["block_ok"] = True
        out.append(row)
        stats["rallies"] += 1
        rally_idx += 1
    return out, stats
