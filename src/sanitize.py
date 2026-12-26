"""Strict JSON parsing, timestamp/rank validation, and privacy allowlist scrubbing."""

from __future__ import annotations

import datetime as dt
import json
import math
import time
from typing import Any

FORBIDDEN_KEYS: frozenset[str] = frozenset({
    "chat", "cfg", "bindings", "seals", "achievements", "cosmetics",
    "settings", "ui_prefs", "steam_token", "token", "auth_token",
    "password", "frames", "pose_frames", "poses",
})

PROFILE_KEEP_KEYS: tuple[str, ...] = ("name", "uid", "level", "xp", "stats")

MATCH_KEEP_KEYS: frozenset[str] = frozenset({
    "away_score", "away_sets", "home_score", "home_sets", "kind", "left",
    "match_token", "mode", "my_name", "my_score", "my_sets", "net_role",
    "online", "players", "replay", "rk", "rseed", "set_scores", "stage",
    "their_score", "their_sets", "tod", "ts", "won",
})

PLAYER_KEEP_KEYS: frozenset[str] = frozenset({
    "ace", "ast", "blk", "dev", "dig", "left", "name", "pts",
    "rcv", "ready_name", "rk", "set", "sid", "side", "spk",
})

RK_KEEP_KEYS: frozenset[str] = frozenset({"d", "from", "to"})

VBR_COORD_VEC_KEYS: dict[str, str] = {
    "burst": "d",
    "bigspike": "d",
    "combo_burst": "d",
    "fx_impact": "a",
}
VBR_COORD_EVENT_KEYS: dict[str, frozenset[str]] = {
    "burst": frozenset({"s", "p", "d", "vy", "vz", "slot"}),
    "bigspike": frozenset({"p", "d", "t"}),
    "combo_burst": frozenset({"p", "d", "t"}),
    "fx_impact": frozenset({"p", "a", "hv"}),
    "gust": frozenset({"p", "h"}),
    "fsquash": frozenset({"s"}),
    "crack": frozenset({"p"}),
}
VBR_SNAP_KINDS: frozenset[str] = frozenset({"c", "b", "f"})
VBR_SNAP_MAX_COUNT: int = 5000
VBR_SNAP_MAX_PLAYERS: int = 16
VBR_SNAP_MAX_SLOT: int = 15
VBR_SNAP_MAX_FLAGS: int = 15  # 1=airborne, 2=block_hit, 4=dive_locked, 8=block_hit_ot
VBR_SNAP_MAX_STAMINA: int = 63
VBR_DERIVED_FLAG_KEYS: frozenset[str] = frozenset({
    "airborne", "block_hit", "block_hit_ot", "dive_locked", "stamina", "spin",
})


_PRIMITIVE_TYPES: frozenset[type] = frozenset((int, float, str, bool, type(None)))
_KNOWN_SAFE_KEYS: frozenset[str] = (
    frozenset(PROFILE_KEEP_KEYS)
    | MATCH_KEEP_KEYS
    | PLAYER_KEEP_KEYS
    | RK_KEEP_KEYS
    | frozenset({
        "version", "active", "profiles", "recently_deleted", "match_history", "favorite_matches",
        "profile_matches", "vbr_replays", "pbp_rallies", "rallies", "manifest", "recent_uploads",
        "file", "mtime_utc", "meta", "slots", "events", "snaps",
        "t", "k", "d", "p", "s", "a", "n", "f", "h", "w", "vy", "vz", "hv", "db", "slot", "bot", "is_bot",
        "practice", "team_size", "match_seed", "recorded_at", "duration", "set_points", "sets_to_win",
        "blk_attr", "half_w", "half_l", "court_tape", "has_tape",
        "rally_id", "session", "seed", "team_pos", "team_neg", "winner_side", "reason", "src",
        "contacts", "block_ok", "key", "touch_no", "power", "is_float", "pos", "vel", "dir",
        "collector_version", "collected_at_utc", "submitted_at_utc", "player_name", "player_sid", "sid4", "at",
    })
) - FORBIDDEN_KEYS


def sanitize_vec3(raw: Any, *, field: str = "vec3") -> list[float] | None:
    """Validate a 3-element numeric vector and return floats rounded to 4 decimals, else None."""
    rt = type(raw)
    if rt is not list and rt is not tuple and not isinstance(raw, (list, tuple)):
        return None
    if len(raw) != 3:
        return None
    x0, x1, x2 = raw
    t0, t1, t2 = type(x0), type(x1), type(x2)
    if (t0 is float or t0 is int) and (t1 is float or t1 is int) and (t2 is float or t2 is int):
        f0 = float(x0) if t0 is int else x0
        f1 = float(x1) if t1 is int else x1
        f2 = float(x2) if t2 is int else x2
        if math.isfinite(f0) and math.isfinite(f1) and math.isfinite(f2):
            return [round(f0, 4), round(f1, 4), round(f2, 4)]
        return [
            round(strict_float(x0, field=field), 4),
            round(strict_float(x1, field=field), 4),
            round(strict_float(x2, field=field), 4),
        ]
    if any(isinstance(x, bool) or not isinstance(x, (int, float)) for x in raw):
        return None
    return [round(strict_float(x, field=field), 4) for x in raw]


def _snap_opt_float(val: Any, *, field: str) -> float | None:
    if val is None:
        return None
    return round(strict_float(val, field=field), 2)


def sanitize_snaps(raw: Any) -> list[list[Any]]:
    """Validate compact key-moment snapshots [t, kind, bx..bvz, spin, [[slot,x,y,z,flags,stam],...]]."""
    if not isinstance(raw, list):
        raise ValueError(f"Expected list for vbr.snaps, got {type(raw).__name__}")
    if len(raw) > VBR_SNAP_MAX_COUNT:
        raise ValueError(f"vbr.snaps exceeds max {VBR_SNAP_MAX_COUNT} entries (got {len(raw)})")
    isfinite = math.isfinite
    _round = round
    valid_kinds = VBR_SNAP_KINDS
    max_pls = VBR_SNAP_MAX_PLAYERS
    max_slot = VBR_SNAP_MAX_SLOT
    max_flags = VBR_SNAP_MAX_FLAGS
    max_stam = VBR_SNAP_MAX_STAMINA
    out: list[list[Any]] = []
    append_out = out.append
    for idx, ent in enumerate(raw):
        et = type(ent)
        if (et is not list and et is not tuple and not isinstance(ent, (list, tuple))) or len(ent) != 10:
            raise ValueError(f"Invalid snap entry at index {idx}: expected 10-element tuple")
        t0 = ent[0]
        tt = type(t0)
        if tt is float and isfinite(t0):
            t_val = _round(t0, 3)
        elif tt is int:
            t_val = float(t0)
        else:
            t_val = _round(strict_float(t0, field=f"snaps[{idx}].t"), 3)
        kind = ent[1]
        if (type(kind) is not str and not isinstance(kind, str)) or kind not in valid_kinds:
            raise ValueError(f"Invalid snap kind at index {idx}: {kind!r}")
        ball: list[float | None] = []
        for j in range(2, 9):
            v = ent[j]
            if v is None:
                ball.append(None)
            else:
                vt = type(v)
                if vt is float and isfinite(v):
                    ball.append(_round(v, 2))
                elif vt is int:
                    ball.append(float(v))
                else:
                    ball.append(_round(strict_float(v, field=f"snaps[{idx}][{j}]"), 2))
        raw_pls = ent[9]
        if (type(raw_pls) is not list and not isinstance(raw_pls, list)) or len(raw_pls) > max_pls:
            raise ValueError(f"Invalid snap players list at index {idx}")
        pls: list[list[Any]] = []
        append_pl = pls.append
        for pj, pl in enumerate(raw_pls):
            pt = type(pl)
            if (pt is not list and pt is not tuple and not isinstance(pl, (list, tuple))) or len(pl) != 6:
                raise ValueError(f"Invalid snap player at [{idx}][{pj}]: expected 6-element tuple")
            slot, rpx, rpy, rpz, flags, stam = pl
            if type(slot) is not int:
                slot = strict_int(slot, field=f"snaps[{idx}].p[{pj}].slot")
            if type(flags) is not int:
                flags = strict_int(flags, field=f"snaps[{idx}].p[{pj}].flags")
            if type(stam) is not int:
                stam = strict_int(stam, field=f"snaps[{idx}].p[{pj}].stamina")
            if not (0 <= slot <= max_slot and 0 <= flags <= max_flags and 0 <= stam <= max_stam):
                raise ValueError(f"Out-of-range snap player tuple at [{idx}][{pj}]: {pl!r}")
            tx = type(rpx)
            px = _round(rpx, 2) if (tx is float and isfinite(rpx)) else (float(rpx) if tx is int else _round(strict_float(rpx, field=f"snaps[{idx}].p[{pj}].x"), 2))
            ty = type(rpy)
            py = _round(rpy, 2) if (ty is float and isfinite(rpy)) else (float(rpy) if ty is int else _round(strict_float(rpy, field=f"snaps[{idx}].p[{pj}].y"), 2))
            tz = type(rpz)
            pz = _round(rpz, 2) if (tz is float and isfinite(rpz)) else (float(rpz) if tz is int else _round(strict_float(rpz, field=f"snaps[{idx}].p[{pj}].z"), 2))
            append_pl([slot, px, py, pz, flags, stam])
        append_out([t_val, kind, *ball, pls])
    return out


def vbr_event_coord_count(events: list[Any]) -> int:
    """Count events carrying at least one valid coordinate vector (p, d, or a)."""
    n = 0
    for ev in events:
        if type(ev) is not dict and not isinstance(ev, dict):
            continue
        d = ev.get("d")
        if type(d) is dict or isinstance(d, dict):
            p = d.get("p")
            dv = d.get("d")
            a = d.get("a")
            if (
                type(p) is list or type(dv) is list or type(a) is list
                or isinstance(p, list) or isinstance(dv, list) or isinstance(a, list)
            ):
                n += 1
    return n


def vbr_richness_tuple(
    events: list[Any], meta: dict[str, Any] | None, snaps: list[Any] | None = None
) -> tuple[int, int, int, int]:
    """Return replay richness tuple (ev_count, coord_count, has_spatial, has_blk_attr)."""
    has_blk = int(meta.get("blk_attr") or 0) if isinstance(meta, dict) else 0
    return (len(events), vbr_event_coord_count(events), int(bool(snaps)), has_blk)

OFFICIAL_RANK_TIERS: tuple[str, ...] = (
    "novice", "rookie", "amateur", "semi-pro", "pro", "all-star",
)
NATIONAL_RANK_STEP: int = 18

MIN_VALID_TS: int = 1577836800  # 2020-01-01T00:00:00Z
MAX_FUTURE_SKEW_SEC: int = 86400


def _reject_non_finite_constant(tok: str) -> Any:
    raise ValueError(f"Non-finite JSON constant: {tok}")


def loads_strict_json(raw: str | bytes) -> Any:
    """Parse JSON (str/bytes) while rejecting NaN/Infinity."""
    if not isinstance(raw, (str, bytes, bytearray)):
        raise ValueError(f"Expected str or bytes for JSON input, got {type(raw).__name__}")
    return json.loads(raw, parse_constant=_reject_non_finite_constant)


def strict_int(val: Any, *, field: str = "value") -> int:
    """Parse an exact integer value, rejecting booleans, non-finite floats, and strings."""
    if type(val) is int:
        return val
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"Expected integer for {field}, got {val!r}")
    if isinstance(val, float):
        if not math.isfinite(val):
            raise ValueError(f"Non-finite number for {field}: {val!r}")
        iv = int(round(val))
        if abs(val - iv) > 1e-6:
            raise ValueError(f"Non-integer float for {field}: {val!r}")
        return iv
    return int(val)


def strict_float(val: Any, *, field: str = "value") -> float:
    """Parse a finite numeric value, rejecting booleans, NaN, and Infinity."""
    t = type(val)
    if t is float:
        if not math.isfinite(val):
            raise ValueError(f"Non-finite value for {field}: {val!r}")
        return val
    if t is int:
        return float(val)
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"Expected numeric value for {field}, got {val!r}")
    fval = float(val)
    if not math.isfinite(fval):
        raise ValueError(f"Non-finite value for {field}: {val!r}")
    return fval


def validate_timestamp(
    ts: Any,
    *,
    field: str = "ts",
    now_ts: float | None = None,
    allow_zero: bool = False,
) -> float:
    """Validate a Unix epoch timestamp in seconds against finite, pre-2020, and future bounds."""
    val = strict_float(ts, field=field)
    if allow_zero and val == 0.0:
        return 0.0
    if val < MIN_VALID_TS:
        raise ValueError(f"Timestamp {field}={val} is before minimum {MIN_VALID_TS}")
    ref_now = time.time() if now_ts is None else strict_float(now_ts, field="now_ts")
    upper = ref_now + MAX_FUTURE_SKEW_SEC
    if val > upper:
        raise ValueError(f"Timestamp {field}={val} exceeds future bound {upper}")
    return val


def validate_iso_utc(raw: Any, *, field: str = "ts", now_ts: float | None = None) -> str:
    """Parse an ISO-8601 UTC timestamp, validate bounds, and return '%Y-%m-%dT%H:%M:%SZ'."""
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"Invalid ISO-8601 timestamp for {field}: {raw!r}")
    s = raw.strip()
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(s)
    except ValueError as exc:
        raise ValueError(f"Invalid ISO-8601 timestamp for {field}: {raw!r}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    else:
        parsed = parsed.astimezone(dt.timezone.utc)
    validate_timestamp(parsed.timestamp(), field=field, now_ts=now_ts, allow_zero=False)
    return parsed.strftime("%Y-%m-%dT%H:%M:%SZ")


def validate_rank_int(val: Any) -> int | None:
    """Validate an integer official rank step (-1..18) or None."""
    if val is None:
        return None
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
        raise ValueError(f"Unexpected rank step type: {val!r}")
    iv = int(round(val))
    if abs(val - iv) > 1e-6 or iv < -1 or iv > NATIONAL_RANK_STEP:
        raise ValueError(f"Out-of-range rank step: {val!r}")
    return iv


def validate_rank_label(label: Any) -> int:
    """Parse and validate an official rank label ('unranked', '<tier> <1|2|3>', 'national')."""
    if label is None:
        return -1
    if not isinstance(label, str):
        raise ValueError(f"Unexpected official rank label type: {label!r}")
    s = label.strip().lower()
    if not s or s == "unranked":
        return -1
    if s == "national":
        return NATIONAL_RANK_STEP
    parts = s.rsplit(" ", 1)
    if len(parts) == 2 and parts[0] in OFFICIAL_RANK_TIERS and parts[1] in ("1", "2", "3"):
        return OFFICIAL_RANK_TIERS.index(parts[0]) * 3 + (3 - int(parts[1]))
    raise ValueError(f"Unknown official rank label: {label!r}")


def validate_match_ranks(m: dict[str, Any]) -> None:
    """Validate match-level `rk` labels and player-level `rk` step integers."""
    if not isinstance(m, dict):
        raise ValueError(f"Expected match dict, got {type(m).__name__}")
    rk = m.get("rk")
    if rk is not None:
        if not isinstance(rk, dict):
            raise ValueError(f"Expected dict for match rk, got {type(rk).__name__}")
        if rk.get("to"):
            validate_rank_label(rk.get("to"))
        if rk.get("from"):
            validate_rank_label(rk.get("from"))
    players = m.get("players")
    if players is not None:
        if not isinstance(players, list):
            raise ValueError(f"Expected list for match players, got {type(players).__name__}")
        for pl in players:
            if isinstance(pl, dict) and "rk" in pl:
                validate_rank_int(pl.get("rk"))


def strip_forbidden_keys(root: Any) -> Any:
    """Iteratively remove any dict key whose lowercase form is in FORBIDDEN_KEYS."""
    rt = type(root)
    if rt in _PRIMITIVE_TYPES or (rt is not dict and rt is not list and not isinstance(root, (dict, list))):
        return root
    out_root: dict[Any, Any] | list[Any] = {} if isinstance(root, dict) else []
    forbidden = FORBIDDEN_KEYS
    prims = _PRIMITIVE_TYPES
    stack: list[tuple[Any, Any]] = [(root, out_root)]
    pop = stack.pop
    append = stack.append
    while stack:
        src, dst = pop()
        st = type(src)
        if st is dict or (st is not list and isinstance(src, dict)):
            for k, v in src.items():
                ks = k if type(k) is str else str(k)
                if ks in forbidden or (not ks.islower() and ks.lower() in forbidden):
                    continue
                vt = type(v)
                if vt in prims:
                    dst[k] = v
                elif vt is dict:
                    child_d: dict[Any, Any] = {}
                    dst[k] = child_d
                    append((v, child_d))
                elif vt is list:
                    child_l: list[Any] = []
                    dst[k] = child_l
                    append((v, child_l))
                elif isinstance(v, dict):
                    child_d = {}
                    dst[k] = child_d
                    append((v, child_d))
                elif isinstance(v, list):
                    child_l = []
                    dst[k] = child_l
                    append((v, child_l))
                else:
                    dst[k] = v
        else:
            dst_append = dst.append
            for item in src:
                it = type(item)
                if it in prims:
                    dst_append(item)
                elif it is dict:
                    child_d = {}
                    dst_append(child_d)
                    append((item, child_d))
                elif it is list:
                    child_l = []
                    dst_append(child_l)
                    append((item, child_l))
                elif isinstance(item, dict):
                    child_d = {}
                    dst_append(child_d)
                    append((item, child_d))
                elif isinstance(item, list):
                    child_l = []
                    dst_append(child_l)
                    append((item, child_l))
                else:
                    dst_append(item)
    return out_root


def _format_path_chain(node: tuple[Any, str] | None) -> str:
    parts: list[str] = []
    cur = node
    while cur is not None:
        prev, seg = cur
        parts.append(seg)
        cur = prev
    parts.reverse()
    return "".join(parts)


def _raise_forbidden_key_with_path(root: Any) -> None:
    stack: list[tuple[Any, tuple[Any, str] | None]] = [(root, (None, "root"))]
    while stack:
        val, path_node = stack.pop()
        if isinstance(val, list):
            for idx, item in enumerate(val):
                stack.append((item, (path_node, f"[{idx}]")))
        elif isinstance(val, dict):
            for k, v in val.items():
                seg = f".{k}"
                if str(k).lower() in FORBIDDEN_KEYS:
                    full_path = _format_path_chain((path_node, seg))
                    raise ValueError(f"Forbidden unscrubbed key {k!r} found at {full_path}")
                stack.append((v, (path_node, seg)))


def assert_no_forbidden_keys(root: Any) -> None:
    """Iteratively fail loudly if any forbidden key appears anywhere in root."""
    rt = type(root)
    if rt in _PRIMITIVE_TYPES or (rt is not dict and rt is not list and not isinstance(root, (dict, list))):
        return
    forbidden = FORBIDDEN_KEYS
    safe_keys = _KNOWN_SAFE_KEYS
    prims = _PRIMITIVE_TYPES
    stack: list[Any] = [root]
    pop = stack.pop
    append = stack.append
    while stack:
        val = pop()
        vt = type(val)
        if vt is list:
            for item in val:
                it = type(item)
                if it in prims:
                    continue
                if it is dict or it is list or isinstance(item, (dict, list)):
                    append(item)
        elif vt is dict:
            if not (val.keys() <= safe_keys):
                for k in val:
                    ks = k if type(k) is str else str(k)
                    if ks in forbidden or (not ks.islower() and ks.lower() in forbidden):
                        _raise_forbidden_key_with_path(root)
            for v in val.values():
                vtype = type(v)
                if vtype in prims:
                    continue
                if vtype is dict or vtype is list or isinstance(v, (dict, list)):
                    append(v)
        elif isinstance(val, list):
            for item in val:
                if type(item) not in prims and isinstance(item, (dict, list)):
                    append(item)
        elif isinstance(val, dict):
            for k, v in val.items():
                if str(k).lower() in forbidden:
                    _raise_forbidden_key_with_path(root)
                if type(v) not in prims and isinstance(v, (dict, list)):
                    append(v)


def _strip_if_container(val: Any) -> Any:
    vt = type(val)
    if vt in _PRIMITIVE_TYPES:
        return val
    if vt is dict or vt is list or isinstance(val, (dict, list)):
        return strip_forbidden_keys(val)
    return val


def clean_match_dict(raw: dict[str, Any]) -> dict[str, Any]:
    """Allowlist-filter a match dict to MATCH_KEEP_KEYS, PLAYER_KEEP_KEYS, and RK_KEEP_KEYS."""
    if not isinstance(raw, dict):
        raise ValueError(f"Expected match dict, got {type(raw).__name__}")
    out: dict[str, Any] = {}
    for k, v in raw.items():
        if k not in MATCH_KEEP_KEYS:
            continue
        if k == "players" and isinstance(v, list):
            out[k] = [
                {pk: _strip_if_container(pv) for pk, pv in pl.items() if pk in PLAYER_KEEP_KEYS}
                for pl in v
                if isinstance(pl, dict)
            ]
        elif k == "rk" and isinstance(v, dict):
            out[k] = {rk_k: _strip_if_container(rk_v) for rk_k, rk_v in v.items() if rk_k in RK_KEEP_KEYS}
        else:
            out[k] = _strip_if_container(v)
    return out


def _clean_profile_entry(pr: dict[str, Any]) -> dict[str, Any]:
    cp = {k: _strip_if_container(pr[k]) for k in PROFILE_KEEP_KEYS if k in pr}
    for hist_key in ("match_history", "favorite_matches"):
        lst = pr.get(hist_key)
        cp[hist_key] = [
            clean_match_dict(m) for m in lst if isinstance(m, dict)
        ] if isinstance(lst, list) else []
    return cp


def scrub_profile_blob(raw: dict[str, Any]) -> dict[str, Any]:
    """Strip non-allowlisted fields and forbidden keys from a raw profiles JSON root."""
    if not isinstance(raw, dict):
        raise ValueError(f"Expected profile blob dict, got {type(raw).__name__}")
    out: dict[str, Any] = {}
    for top_key in ("version", "active"):
        if top_key in raw:
            out[top_key] = _strip_if_container(raw[top_key])
    for arr_key in ("profiles", "recently_deleted"):
        lst = raw.get(arr_key)
        out[arr_key] = [
            _clean_profile_entry(pr) for pr in lst if isinstance(pr, dict)
        ] if isinstance(lst, list) else []
    return out


def raw_match_richness(m: dict[str, Any]) -> tuple[int, int, int, int]:
    """Return shared richness tuple (set_scores_len, players_len, sid_count, pts_sum)."""
    pls = m.get("players") or []
    if not isinstance(pls, list):
        raise ValueError(f"Expected list for players, got {type(pls).__name__}")
    set_scores = m.get("set_scores") or []
    if not isinstance(set_scores, list):
        raise ValueError(f"Expected list for set_scores, got {type(set_scores).__name__}")
    sids = 0
    pts = 0
    for pl in pls:
        if type(pl) is not dict and not isinstance(pl, dict):
            continue
        sid = pl.get("sid")
        if sid is not None:
            sid_s = sid.strip() if type(sid) is str else str(sid).strip()
            if sid_s and sid_s != "0":
                sids += 1
        pv = pl.get("pts", 0)
        if pv is not None:
            pts += pv if type(pv) is int else strict_int(pv, field="player.pts")
    return (len(set_scores), len(pls), sids, pts)


def rally_session_rank(src: str, count: int) -> tuple[int, int]:
    """Rank PBP session sources so full-contact archives outrank VBR reconstructions."""
    if count <= 0:
        return (-1, 0)
    return (1 if src != "vbr" else 0, count)
