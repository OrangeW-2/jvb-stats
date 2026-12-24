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


def sanitize_vec3(raw: Any, *, field: str = "vec3") -> list[float] | None:
    """Validate a 3-element numeric vector and return floats rounded to 4 decimals, else None."""
    if not isinstance(raw, (list, tuple)) or len(raw) != 3:
        return None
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
    out: list[list[Any]] = []
    for idx, ent in enumerate(raw):
        if not isinstance(ent, (list, tuple)) or len(ent) != 10:
            raise ValueError(f"Invalid snap entry at index {idx}: expected 10-element tuple")
        t_val = round(strict_float(ent[0], field=f"snaps[{idx}].t"), 3)
        kind = ent[1]
        if not isinstance(kind, str) or kind not in VBR_SNAP_KINDS:
            raise ValueError(f"Invalid snap kind at index {idx}: {kind!r}")
        ball = [_snap_opt_float(ent[j], field=f"snaps[{idx}][{j}]") for j in range(2, 9)]
        raw_pls = ent[9]
        if not isinstance(raw_pls, list) or len(raw_pls) > VBR_SNAP_MAX_PLAYERS:
            raise ValueError(f"Invalid snap players list at index {idx}")
        pls: list[list[Any]] = []
        for pj, pl in enumerate(raw_pls):
            if not isinstance(pl, (list, tuple)) or len(pl) != 6:
                raise ValueError(f"Invalid snap player at [{idx}][{pj}]: expected 6-element tuple")
            slot = strict_int(pl[0], field=f"snaps[{idx}].p[{pj}].slot")
            flags = strict_int(pl[4], field=f"snaps[{idx}].p[{pj}].flags")
            stam = strict_int(pl[5], field=f"snaps[{idx}].p[{pj}].stamina")
            if not (0 <= slot <= VBR_SNAP_MAX_SLOT and 0 <= flags <= VBR_SNAP_MAX_FLAGS and 0 <= stam <= VBR_SNAP_MAX_STAMINA):
                raise ValueError(f"Out-of-range snap player tuple at [{idx}][{pj}]: {pl!r}")
            px = round(strict_float(pl[1], field=f"snaps[{idx}].p[{pj}].x"), 2)
            py = round(strict_float(pl[2], field=f"snaps[{idx}].p[{pj}].y"), 2)
            pz = round(strict_float(pl[3], field=f"snaps[{idx}].p[{pj}].z"), 2)
            pls.append([slot, px, py, pz, flags, stam])
        out.append([t_val, kind, *ball, pls])
    return out


def vbr_event_coord_count(events: list[Any]) -> int:
    """Count events carrying at least one valid coordinate vector (p, d, or a)."""
    n = 0
    for ev in events:
        if not isinstance(ev, dict):
            continue
        d = ev.get("d")
        if isinstance(d, dict) and (
            isinstance(d.get("p"), list) or isinstance(d.get("d"), list) or isinstance(d.get("a"), list)
        ):
            n += 1
    return n


def vbr_richness_tuple(
    events: list[Any], meta: dict[str, Any] | None, snaps: list[Any] | None = None
) -> tuple[int, int, int, int]:
    """Return replay richness tuple (ev_count, coord_count, has_spatial, has_blk_attr)."""
    has_blk = int(bool(meta.get("blk_attr"))) if isinstance(meta, dict) else 0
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
    if not isinstance(root, (dict, list)):
        return root
    out_root: dict[Any, Any] | list[Any] = {} if isinstance(root, dict) else []
    stack: list[tuple[Any, Any]] = [(root, out_root)]
    while stack:
        src, dst = stack.pop()
        if isinstance(src, dict):
            for k, v in src.items():
                if str(k).lower() in FORBIDDEN_KEYS:
                    continue
                if isinstance(v, dict):
                    child_d: dict[Any, Any] = {}
                    dst[k] = child_d
                    stack.append((v, child_d))
                elif isinstance(v, list):
                    child_l: list[Any] = []
                    dst[k] = child_l
                    stack.append((v, child_l))
                else:
                    dst[k] = v
        else:
            for item in src:
                if isinstance(item, dict):
                    child_d = {}
                    dst.append(child_d)
                    stack.append((item, child_d))
                elif isinstance(item, list):
                    child_l = []
                    dst.append(child_l)
                    stack.append((item, child_l))
                else:
                    dst.append(item)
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


def assert_no_forbidden_keys(root: Any) -> None:
    """Iteratively fail loudly if any forbidden key appears anywhere in root."""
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


def clean_match_dict(raw: dict[str, Any]) -> dict[str, Any]:
    """Allowlist-filter a match dict to MATCH_KEEP_KEYS, PLAYER_KEEP_KEYS, and RK_KEEP_KEYS."""
    if not isinstance(raw, dict):
        raise ValueError(f"Expected match dict, got {type(raw).__name__}")
    out = {k: v for k, v in raw.items() if k in MATCH_KEEP_KEYS}
    if isinstance(out.get("players"), list):
        out["players"] = [
            {pk: pv for pk, pv in pl.items() if pk in PLAYER_KEEP_KEYS}
            for pl in out["players"]
            if isinstance(pl, dict)
        ]
    if isinstance(out.get("rk"), dict):
        out["rk"] = {rk_k: rk_v for rk_k, rk_v in out["rk"].items() if rk_k in RK_KEEP_KEYS}
    return strip_forbidden_keys(out)


def _clean_profile_entry(pr: dict[str, Any]) -> dict[str, Any]:
    cp = {k: pr[k] for k in PROFILE_KEEP_KEYS if k in pr}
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
            out[top_key] = raw[top_key]
    for arr_key in ("profiles", "recently_deleted"):
        lst = raw.get(arr_key)
        out[arr_key] = [
            _clean_profile_entry(pr) for pr in lst if isinstance(pr, dict)
        ] if isinstance(lst, list) else []
    return strip_forbidden_keys(out)


def raw_match_richness(m: dict[str, Any]) -> tuple[int, int, int, int]:
    """Return shared richness tuple (set_scores_len, players_len, sid_count, pts_sum)."""
    pls = m.get("players") or []
    if not isinstance(pls, list):
        raise ValueError(f"Expected list for players, got {type(pls).__name__}")
    set_scores = m.get("set_scores") or []
    if not isinstance(set_scores, list):
        raise ValueError(f"Expected list for set_scores, got {type(set_scores).__name__}")
    sids = sum(1 for pl in pls if isinstance(pl, dict) and str(pl.get("sid") or "").strip() not in ("", "0"))
    pts = sum(
        strict_int(pl.get("pts", 0) if pl.get("pts") is not None else 0, field="player.pts")
        for pl in pls
        if isinstance(pl, dict)
    )
    return (len(set_scores), len(pls), sids, pts)


def rally_session_rank(src: str, count: int) -> tuple[int, int]:
    """Rank PBP session sources so full-contact archives outrank VBR reconstructions."""
    if count <= 0:
        return (-1, 0)
    return (1 if src != "vbr" else 0, count)
