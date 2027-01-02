"""Hashed player blacklist loader and Gold export helper.

Stores only SHA-256 hex digests of SteamID64s (plus optional exact unlinked
`NAME::` keys for unlinked `.vbr` splits) in `data/blacklist.json` so raw
SteamID64s are never committed or published.
"""

from __future__ import annotations

import hashlib
import json
import pathlib
import re
from typing import Any

ROOT_DIR = pathlib.Path(__file__).resolve().parent.parent
BLACKLIST_PATH = ROOT_DIR / "data" / "blacklist.json"
DEFAULT_REASON = "Cheating"
_STEAMID_RE = re.compile(r"7656119\d{10}")
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


def _validate_sha256(raw: Any, path: pathlib.Path) -> str:
    val = str(raw).strip().lower()
    if _STEAMID_RE.search(val) or not _SHA256_HEX_RE.fullmatch(val):
        raise ValueError(f"{path}: blacklist entry must be a 64-char SHA-256 hex digest, not a raw SteamID")
    return val


def load_blacklist(path: pathlib.Path = BLACKLIST_PATH) -> tuple[dict[str, str], dict[str, str]]:
    """Return `(sid_sha256 -> reason, exact_unlinked_name -> reason)` from `data/blacklist.json`."""
    if not path.exists():
        return {}, {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: expected JSON object")
    sid_reasons: dict[str, str] = {}
    name_reasons: dict[str, str] = {}

    if "sha256" in raw:
        items = raw["sha256"]
        if not isinstance(items, list):
            raise ValueError(f"{path}: expected 'sha256' list")
        for item in items:
            sid_reasons[_validate_sha256(item, path)] = DEFAULT_REASON

    entries = raw.get("entries", [])
    if not isinstance(entries, list):
        raise ValueError(f"{path}: expected 'entries' list")
    for ent in entries:
        if not isinstance(ent, dict):
            raise ValueError(f"{path}: each entry must be an object")
        reason = str(ent.get("reason") or DEFAULT_REASON).strip() or DEFAULT_REASON
        raw_hashes = ent.get("sha256")
        if raw_hashes is not None:
            h_list = [raw_hashes] if isinstance(raw_hashes, str) else raw_hashes
            if not isinstance(h_list, list):
                raise ValueError(f"{path}: entry 'sha256' must be a string or list")
            for h in h_list:
                sid_reasons[_validate_sha256(h, path)] = reason
        unlinked = ent.get("unlinked_names", [])
        if not isinstance(unlinked, list):
            raise ValueError(f"{path}: entry 'unlinked_names' must be a list")
        for nm in unlinked:
            clean = str(nm).strip()
            if not clean:
                continue
            if _STEAMID_RE.search(clean):
                raise ValueError(f"{path}: 'unlinked_names' must not contain a raw SteamID")
            name_reasons[clean] = reason

    return sid_reasons, name_reasons


def load_blacklist_hashes(path: pathlib.Path = BLACKLIST_PATH) -> set[str]:
    """Return the set of blacklisted SteamID64 SHA-256 hex digests."""
    sid_reasons, _ = load_blacklist(path)
    return set(sid_reasons.keys())


def blacklist_reason_for_key(
    pk: str,
    sid_reasons: dict[str, str],
    name_reasons: dict[str, str],
) -> str | None:
    """Return the blacklist reason for a player key (`SID::...` or `NAME::...`), or None."""
    if not pk:
        return None
    if pk.startswith("SID::"):
        if not sid_reasons:
            return None
        sid = pk.split("::", 1)[1]
        return sid_reasons.get(hashlib.sha256(sid.encode("utf-8")).hexdigest())
    if pk.startswith("NAME::"):
        if not name_reasons:
            return None
        return name_reasons.get(pk.split("::", 1)[1])
    return None


def build_blacklist_export(
    mmr_objs: list[dict[str, Any]],
    pbp_rows: list[dict[str, Any]],
    path: pathlib.Path = BLACKLIST_PATH,
) -> dict[str, Any]:
    """Build compact Gold export blacklist index `{'mmr': [[idx, reason], ...], 'pbp': [[idx, reason], ...]}`."""
    sid_reasons, name_reasons = load_blacklist(path)
    if not sid_reasons and not name_reasons:
        return {"mmr": [], "pbp": []}
    mmr_out: list[list[Any]] = []
    for i, r in enumerate(mmr_objs):
        reason = blacklist_reason_for_key(str(r.get("key") or ""), sid_reasons, name_reasons)
        if reason is not None:
            mmr_out.append([i, reason])
    pbp_out: list[list[Any]] = []
    for i, r in enumerate(pbp_rows):
        reason = blacklist_reason_for_key(str(r.get("key") or ""), sid_reasons, name_reasons)
        if reason is not None:
            pbp_out.append([i, reason])
    return {"mmr": mmr_out, "pbp": pbp_out}
