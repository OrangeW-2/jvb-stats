"""Portable data ingestion and cross-source deduplication for Just Volleyball.

Reads local Godot userdata (when enabled) and submitted player .zip bundles
created by scripts/collect_just_volleyball_data.bat, keeping zero owner-specific
assumptions.
"""

from __future__ import annotations

import datetime as dt
import gzip
import json
import os
import pathlib
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any

import r2_sync
from vbr_reader import (  # noqa: F401
    GodotVarReader,
    read_vbr_file_meta_slots_events,
    read_vbr_meta_slots_events,
)

try:
    import zstandard as zstd
except ImportError:
    zstd = None

CPU_KEY = "CPU::[CPU]"
VBR_PRUNE_CHUNK_S = 120.0
VBR_DUP_MAX_DT = 120.0
VBR_SESS_MAX_DT = 180.0
VBR_KEEP_EVENTS = {"point", "seat"}
DEFAULT_LOCAL_ROOT = (
    pathlib.Path(os.environ.get("APPDATA", "")) / "Godot" / "app_userdata" / "volleyball"
)


@dataclass
class MatchRecord:
    source: str
    source_id: str
    ts: float
    mode: str
    stage: str
    team_a: list[str]
    team_b: list[str]
    winner: str  # "A" or "B"
    sets_a: int
    sets_b: int
    seed: int | None = None
    raw_names_a: set[str] = field(default_factory=set)
    raw_names_b: set[str] = field(default_factory=set)
    vbr_rank: tuple[int, int] = (0, 0)
    kind: str = ""


def strip_cpu_suffix(name: str) -> tuple[str, bool]:
    if name.endswith(" (CPU)"):
        return name[: -len(" (CPU)")], True
    return name, False


def _iter_profile_dicts(blob: dict) -> list[dict]:
    out = []
    for key in ("profiles", "recently_deleted"):
        lst = blob.get(key)
        if isinstance(lst, list):
            out.extend(pr for pr in lst if isinstance(pr, dict))
    return out


def discover_profile_blobs(
    local_root: pathlib.Path | None,
    submissions_dir: pathlib.Path | None,
    include_local: bool = True,
) -> list[tuple[str, dict]]:
    blobs: list[tuple[str, dict]] = []
    if include_local and local_root and (local_root / "data").exists():
        data_dir = local_root / "data"
        cands = [data_dir / fn for fn in ("profiles.json.old", "profiles.json.bak", "profiles.json")]
        flagged = data_dir / "flagged"
        if flagged.exists():
            cands.extend(sorted(flagged.glob("profiles*.json*")))
        for p in cands:
            if p.exists():
                try:
                    blobs.append((f"local:{p.name}", json.loads(p.read_text(encoding="utf-8"))))
                except Exception:
                    continue

    if submissions_dir and submissions_dir.exists():
        for zp in sorted(submissions_dir.glob("*.zip")):
            try:
                with zipfile.ZipFile(zp, "r") as zf:
                    for nm in r2_sync.iter_zip_profile_members(zf):
                        try:
                            raw_prof = r2_sync.read_zip_member_limited(zf, nm, r2_sync.MAX_ZIP_PROFILE_BYTES)
                            blobs.append((f"{zp.name}:{nm}", json.loads(raw_prof.decode("utf-8"))))
                        except Exception:
                            continue
            except Exception:
                continue
    blobs.extend(r2_sync.iter_json_gz_profile_blobs(submissions_dir))
    return blobs


def build_identity_maps(
    profile_blobs: list[tuple[str, dict]],
) -> tuple[dict[str, str], dict[str, set[str]], dict[str, str]]:
    sid_events: dict[str, list[tuple[int, str]]] = defaultdict(list)
    name_to_sids: dict[str, set[str]] = defaultdict(set)

    for _, data in profile_blobs:
        for pr in _iter_profile_dicts(data):
            for hist_key in ("match_history", "favorite_matches"):
                for m in pr.get(hist_key) or []:
                    if not isinstance(m, dict):
                        continue
                    ts = int(m.get("ts", 0))
                    for pl in m.get("players") or []:
                        if not isinstance(pl, dict):
                            continue
                        sid = str(pl.get("sid") or "").strip()
                        if not sid or sid == "0":
                            continue
                        raw_name = str(pl.get("name", "")).strip()
                        base_name, _ = strip_cpu_suffix(raw_name)
                        ready_name = str(pl.get("ready_name", "")).strip()
                        ready_base, _ = strip_cpu_suffix(ready_name)
                        chosen = ready_base or base_name
                        if chosen:
                            sid_events[sid].append((ts, chosen))
                            name_to_sids[chosen].add(sid)
                        if base_name:
                            name_to_sids[base_name].add(sid)

    sid_latest_name: dict[str, str] = {}
    sid_aliases: dict[str, set[str]] = defaultdict(set)
    for sid, evs in sid_events.items():
        evs.sort(key=lambda x: x[0])
        sid_latest_name[sid] = evs[-1][1]
        for _, nm in evs:
            sid_aliases[sid].add(nm)

    unambiguous_name_to_sid = {
        nm: next(iter(sids)) for nm, sids in name_to_sids.items() if len(sids) == 1
    }
    return sid_latest_name, sid_aliases, unambiguous_name_to_sid


def resolve_player_key(
    raw_name: str,
    sid: str | None,
    is_bot: bool,
    sid_latest_name: dict[str, str],
    name_to_sid: dict[str, str],
) -> tuple[str, str]:
    base_name, has_cpu_sfx = strip_cpu_suffix(raw_name.strip())
    if sid and sid != "0":
        disp = sid_latest_name.get(sid, base_name or f"Player …{sid[-4:]}")
        return f"SID::{sid}", disp
    if is_bot or (has_cpu_sfx and not sid):
        return CPU_KEY, "[CPU]"
    if base_name in name_to_sid:
        s = name_to_sid[base_name]
        return f"SID::{s}", sid_latest_name[s]
    return f"NAME::{base_name}", base_name


def _resolve_profile_player(
    pl: dict, sid_latest_name: dict[str, str], name_to_sid: dict[str, str]
) -> tuple[str, str, str]:
    sid = str(pl.get("sid") or "").strip()
    rname = str(pl.get("name", "")).strip()
    is_bot = (not sid or sid == "0") and rname.endswith(" (CPU)")
    key, disp = resolve_player_key(rname, sid, is_bot, sid_latest_name, name_to_sid)
    base_nm, _ = strip_cpu_suffix(rname)
    return key, disp, base_nm


def _raw_match_richness(m: dict) -> tuple[int, int, int, int]:
    pls = m.get("players") or []
    sids = sum(1 for pl in pls if str(pl.get("sid") or "").strip() not in ("", "0"))
    pts = sum(int(pl.get("pts", 0)) for pl in pls)
    return (len(m.get("set_scores") or []), len(pls), sids, pts)


def _raw_human_sides(
    m: dict, sid_latest_name: dict[str, str], name_to_sid: dict[str, str]
) -> tuple[frozenset[str], frozenset[str]]:
    a: set[str] = set()
    b: set[str] = set()
    for pl in m.get("players") or []:
        key, _, _ = _resolve_profile_player(pl, sid_latest_name, name_to_sid)
        if key != CPU_KEY:
            (a if int(pl.get("side", 0)) == 1 else b).add(key)
    return frozenset(a), frozenset(b)


def _same_online_profile_match(
    m1: dict, s1: tuple[frozenset[str], frozenset[str]],
    m2: dict, s2: tuple[frozenset[str], frozenset[str]],
) -> bool:
    if (
        m1.get("mode") != m2.get("mode")
        or m1.get("stage") != m2.get("stage")
        or int(m1.get("home_sets", 0)) != int(m2.get("home_sets", 0))
        or int(m1.get("away_sets", 0)) != int(m2.get("away_sets", 0))
        or abs(float(m1.get("ts", 0)) - float(m2.get("ts", 0))) > 60.0
    ):
        return False
    a1, b1 = s1
    a2, b2 = s2
    if (a1 & b2) or (b1 & a2):
        return False
    min_shared = 1 if min(len(a1 | b1), len(a2 | b2)) <= 2 else 2
    return len((a1 & a2) | (b1 & b2)) >= min_shared


def _collect_raw_matches_by_token(
    profile_blobs: list[tuple[str, dict]],
    sid_latest_name: dict[str, str],
    name_to_sid: dict[str, str],
) -> dict[str, dict]:
    raw_by_key: dict[tuple[str, int], dict] = {}
    for _, data in profile_blobs:
        for pr in _iter_profile_dicts(data):
            for hist_key in ("match_history", "favorite_matches"):
                for m in pr.get(hist_key) or []:
                    if not isinstance(m, dict):
                        continue
                    tok = str(m.get("match_token") or f"ts_{m.get('ts')}")
                    k = (tok, int(round(float(m.get("ts", 0)))))
                    prev = raw_by_key.get(k)
                    if prev is None or _raw_match_richness(m) >= _raw_match_richness(prev):
                        raw_by_key[k] = m

    deduped: dict[str, dict] = {}
    seen_online: list[tuple[str, dict, tuple[frozenset[str], frozenset[str]]]] = []
    for (base_tok, ts_i), m in raw_by_key.items():
        tok = base_tok if base_tok not in deduped else f"{base_tok}@{ts_i}"
        if not m.get("online"):
            deduped[tok] = m
            continue
        sides = _raw_human_sides(m, sid_latest_name, name_to_sid)
        dup_idx = next(
            (i for i, (_, pm, ps) in enumerate(seen_online) if _same_online_profile_match(pm, ps, m, sides)),
            None,
        )
        if dup_idx is None:
            deduped[tok] = m
            seen_online.append((tok, m, sides))
        else:
            ptok, pm, _ = seen_online[dup_idx]
            if _raw_match_richness(m) >= _raw_match_richness(pm):
                del deduped[ptok]
                ntok = base_tok if base_tok not in deduped else f"{base_tok}@{ts_i}"
                deduped[ntok] = m
                seen_online[dup_idx] = (ntok, m, sides)
    return deduped


def _parse_profile_match_header(m: dict, check_parity: bool = False) -> tuple[tuple[int, int, int, int, str] | None, str]:
    if not m.get("online"):
        return None, "offline"
    hs, aws = int(m.get("home_sets", 0)), int(m.get("away_sets", 0))
    if hs == aws:
        return None, "tie_sets"
    my_name = str(m.get("my_name", "")).strip()
    me_list = [pl for pl in m.get("players", []) if pl.get("name") == my_name or pl.get("ready_name") == my_name]
    if not me_list:
        return None, "no_me"
    my_init_side = int(me_list[0]["side"])
    tot = hs + aws
    flip = (-1) ** (tot - 1)
    if check_parity:
        my_final = my_init_side * flip
        pred_ms = hs if my_final == 1 else aws
        pred_ts = aws if my_final == 1 else hs
        if pred_ms != int(m.get("my_sets", 0)) or pred_ts != int(m.get("their_sets", 0)):
            return None, "parity_mismatch"
    sets_a = hs if flip == 1 else aws
    sets_b = aws if flip == 1 else hs
    return (my_init_side, tot, sets_a, sets_b, "A" if sets_a > sets_b else "B"), ""


def load_profile_matches(
    profile_blobs: list[tuple[str, dict]],
    sid_latest_name: dict[str, str],
    name_to_sid: dict[str, str],
) -> tuple[list[MatchRecord], dict[str, int]]:
    raw_by_token = _collect_raw_matches_by_token(profile_blobs, sid_latest_name, name_to_sid)
    records: list[MatchRecord] = []
    stats = Counter()

    for tok, m in raw_by_token.items():
        stats["total_unique"] += 1
        hdr, err = _parse_profile_match_header(m, check_parity=True)
        if hdr is None:
            stats[f"skipped_{err}"] += 1
            continue
        _, _, sets_a, sets_b, winner = hdr

        team_a, team_b = [], []
        names_a, names_b = set(), set()
        for pl in m.get("players", []):
            key, _, base_nm = _resolve_profile_player(pl, sid_latest_name, name_to_sid)
            if int(pl["side"]) == 1:
                team_a.append(key)
                if key != CPU_KEY:
                    names_a.add(base_nm)
            else:
                team_b.append(key)
                if key != CPU_KEY:
                    names_b.add(base_nm)

        records.append(
            MatchRecord(
                source="profiles",
                source_id=tok,
                ts=float(m.get("ts", 0)),
                mode=str(m.get("mode", "")),
                stage=str(m.get("stage", "")),
                team_a=team_a,
                team_b=team_b,
                winner=winner,
                sets_a=sets_a,
                sets_b=sets_b,
                raw_names_a=names_a,
                raw_names_b=names_b,
                kind=str(m.get("kind") or ""),
            )
        )
        stats["kept"] += 1
    return records, dict(stats)


def extract_box_matches(
    profile_blobs: list[tuple[str, dict]],
    sid_latest_name: dict[str, str],
    name_to_sid: dict[str, str],
) -> dict:
    raw_by_token = _collect_raw_matches_by_token(profile_blobs, sid_latest_name, name_to_sid)
    matches = []
    skipped = Counter()
    for tok, m in raw_by_token.items():
        hdr, err = _parse_profile_match_header(m, check_parity=False)
        if hdr is None:
            skipped[err] += 1
            continue
        my_init_side, tot_sets, sets_a, sets_b, winner = hdr

        raw_set_scores = m.get("set_scores", []) or []
        all_sets_you_opp = [[int(s[0]), int(s[1])] for s in raw_set_scores]
        if len(all_sets_you_opp) < tot_sets:
            all_sets_you_opp.append([int(m.get("my_score", 0)), int(m.get("their_score", 0))])
        you_rallies = sum(s[0] for s in all_sets_you_opp)
        opp_rallies = sum(s[1] for s in all_sets_you_opp)
        total_rallies = you_rallies + opp_rallies
        if total_rallies <= 0:
            skipped["zero_rallies"] += 1
            continue
        you_on_a = my_init_side == 1
        point_diff_a = (you_rallies - opp_rallies) if you_on_a else (opp_rallies - you_rallies)

        players_out = []
        ha = hb = 0
        for pl in m.get("players", []):
            key, disp, _ = _resolve_profile_player(pl, sid_latest_name, name_to_sid)
            team = "A" if int(pl["side"]) == 1 else "B"
            if key != CPU_KEY:
                if team == "A":
                    ha += 1
                else:
                    hb += 1
            mvp_score = (
                3 * int(pl.get("pts", 0))
                + 2 * int(pl.get("ace", 0))
                + 2 * int(pl.get("blk", 0))
                + 2 * int(pl.get("ast", 0))
                + 2 * int(pl.get("dig", 0))
                + 1 * int(pl.get("set", 0))
                + 1 * int(pl.get("rcv", 0))
            )
            players_out.append(
                {
                    "key": key,
                    "name": disp,
                    "team": team,
                    "left": bool(pl.get("left", False)),
                    "pts": int(pl.get("pts", 0)),
                    "spk": int(pl.get("spk", 0)),
                    "blk": int(pl.get("blk", 0)),
                    "rcv": int(pl.get("rcv", 0)),
                    "set": int(pl.get("set", 0)),
                    "ast": int(pl.get("ast", 0)),
                    "ace": int(pl.get("ace", 0)),
                    "dig": int(pl.get("dig", 0)),
                    "mvp_score": mvp_score,
                }
            )
        if ha == 0 or hb == 0:
            skipped["all_cpu_side"] += 1
            continue

        matches.append(
            {
                "match_token": tok,
                "ts": int(m.get("ts", 0)),
                "mode": str(m.get("mode", "")),
                "stage": str(m.get("stage", "")),
                "sets_a": sets_a,
                "sets_b": sets_b,
                "winner": winner,
                "total_rallies": total_rallies,
                "point_diff_a": point_diff_a,
                "set_scores_you_opp": all_sets_you_opp,
                "players": players_out,
            }
        )
    matches.sort(key=lambda x: x["ts"])
    return {"matches": matches, "skipped": dict(skipped)}


def infer_vbr_start_set(
    pt_events: list[tuple[float, dict]],
    duration: float = 0.0,
    total_sets: int = 0,
    set_points: int = 0,
) -> int:
    """Infer the active set when a .vbr replay's t=0 slots were captured."""
    if not pt_events:
        return 1
    first_t, p0 = pt_events[0]
    s0 = int(p0.get("set", 1) or 1)
    if first_t >= VBR_PRUNE_CHUNK_S:
        # Ring-buffer pruning only hits long replays (~18m / >=900s); unpruned slow starts stay at p0["set"].
        return 1 if (duration <= 0.0 or duration >= 900.0) else s0
    if len(pt_events) == 1 and total_sets > s0 and set_points > 0:
        if max(int(p0.get("h", 0) or 0), int(p0.get("a", 0) or 0)) >= set_points:
            return total_sets
    if len(pt_events) >= 2:
        p1 = pt_events[1][1]
        s1 = int(p1.get("set", s0) or s0)
        if s1 > s0:
            if (int(p1.get("h", 0) or 0) + int(p1.get("a", 0) or 0)) > 1:
                return s1
            if (s1 - s0) >= 2:
                return s1 - 1
    return s0


def match_from_vbr_parsed(
    source_id: str,
    mtime_ts: float,
    meta: dict,
    slots: list[dict],
    events: list[dict],
    sid_latest_name: dict[str, str],
    name_to_sid: dict[str, str],
) -> tuple[MatchRecord | None, str]:
    if not meta.get("online"):
        return None, "skipped_offline"
    hs = int(meta.get("home_sets", 0))
    aws = int(meta.get("away_sets", 0))
    if hs == aws or max(hs, aws) == 0:
        return None, "skipped_incomplete_or_tie"

    pt_events = [
        (float(e.get("t", 0.0)), e["d"])
        for e in events
        if isinstance(e, dict) and e.get("k") == "point" and isinstance(e.get("d"), dict)
    ]
    pts = [d for _, d in pt_events]
    tot = hs + aws
    set_points = int(meta.get("set_points") or 0)
    if pts:
        last_pt = pts[-1]
        last_s = int(last_pt.get("set", 0) or 0)
        last_max = max(int(last_pt.get("h", 0) or 0), int(last_pt.get("a", 0) or 0))
        if 0 < last_s < tot and not (len(pts) == 1 and set_points > 0 and last_max >= set_points):
            return None, "skipped_forfeit"
    dur = float(meta.get("duration") or 0.0)
    set0 = infer_vbr_start_set(pt_events, dur, total_sets=tot, set_points=set_points)
    first_t = pt_events[0][0] if pt_events else 0.0
    pruned = bool(pt_events) and first_t >= VBR_PRUNE_CHUNK_S and (dur <= 0.0 or dur >= 900.0)
    p0 = pt_events[0][1] if pt_events else {}
    p0_tot = int(p0.get("h", 0) or 0) + int(p0.get("a", 0) or 0)
    p0_set = int(p0.get("set", 1) or 1)
    if pt_events and not pruned and set0 == 1 and p0_set == 1 and p0_tot <= 2:
        vbr_trust = 3
    elif pt_events and not pruned:
        vbr_trust = 2
    elif pt_events and p0_set == 1:
        vbr_trust = 1
    else:
        vbr_trust = 0
    win_final = 1 if hs > aws else -1
    win_tid = win_final * ((-1) ** (tot - 1))
    if pts and "w" in pts[-1] and int(pts[-1]["w"]) != win_tid:
        return None, "skipped_point_mismatch"

    set0_flip = (-1) ** (set0 - 1)
    a_final_side = 1 * ((-1) ** (tot - 1))
    sets_a = hs if a_final_side == 1 else aws
    sets_b = aws if a_final_side == 1 else hs
    winner = "A" if win_tid == 1 else "B"

    # Prefer mtime_ts (UTC epoch when replay was saved at match end); recorded_at +
    # duration drifts by minutes on ring-buffer-pruned replays and lacks timezone info.
    if mtime_ts > 0:
        ts = mtime_ts
    else:
        rec_at = str(meta.get("recorded_at", ""))
        try:
            ts = dt.datetime.fromisoformat(rec_at.replace("Z", "+00:00")).timestamp() + float(meta.get("duration", 0.0))
        except Exception:
            ts = mtime_ts

    # Apply chronological seat events so mid-match joins/rejoins match final
    # profiles.json and .vbtsess rosters. Keep unreplaced leavers (bot=True)
    # credited in their original slot, but vacate that slot if the same player
    # later rejoins a different slot.
    final_slots = [
        {
            "side": int(s["side"]),
            "name": str(s.get("name", "")).strip(),
            "is_bot": bool(s.get("is_bot", False)),
            "vacated": False,
            "from_initial": True,
        }
        for s in slots
    ]
    seat_events = sorted(
        (
            (float(e.get("t", 0.0)), 0 if bool(e["d"].get("bot", False)) else 1, idx_ev, e["d"])
            for idx_ev, e in enumerate(events)
            if isinstance(e, dict) and e.get("k") == "seat" and isinstance(e.get("d"), dict)
        ),
        key=lambda x: (x[0], x[1], x[2]),
    )
    def slot_key(slot_d: dict[str, Any]) -> str:
        return resolve_player_key(slot_d["name"], None, False, sid_latest_name, name_to_sid)[0]

    def clear_slot(slot_d: dict[str, Any]) -> None:
        slot_d.update({"name": "", "is_bot": True, "vacated": False, "from_initial": False})

    for _, _, _, sd in seat_events:
        s_idx = int(sd.get("s", -1))
        if not (0 <= s_idx < len(final_slots)):
            continue
        if bool(sd.get("bot", False)):
            dep_base, has_cpu_sfx = strip_cpu_suffix(str(sd.get("name", "")).strip())
            if has_cpu_sfx and dep_base:
                dep_key, _ = resolve_player_key(dep_base, None, False, sid_latest_name, name_to_sid)
                cur_slot = final_slots[s_idx]
                cur_matches = (not cur_slot["is_bot"]) and slot_key(cur_slot) == dep_key
                if not cur_matches and dep_key != CPU_KEY:
                    # Recover humans who joined or switched into s_idx during a pruned window,
                    # without clobbering an active slot populated by an observed join event.
                    in_observed_other = any(
                        oi != s_idx and not o["is_bot"] and not o["from_initial"] and slot_key(o) == dep_key
                        for oi, o in enumerate(final_slots)
                    )
                    if in_observed_other:
                        clear_slot(cur_slot)
                        continue
                    for oi, o in enumerate(final_slots):
                        if oi != s_idx and not o["is_bot"] and o["from_initial"] and slot_key(o) == dep_key:
                            clear_slot(o)
                    cur_slot.update({"name": dep_base, "is_bot": False, "vacated": True, "from_initial": False})
                    continue
            if final_slots[s_idx]["is_bot"]:
                continue
            final_slots[s_idx]["vacated"] = True
            if final_slots[s_idx]["name"]:
                cur_key = slot_key(final_slots[s_idx])
                if cur_key != CPU_KEY and any(
                    oi != s_idx and not o["is_bot"] and slot_key(o) == cur_key
                    for oi, o in enumerate(final_slots)
                ):
                    clear_slot(final_slots[s_idx])
        else:
            new_name = str(sd.get("name", "")).strip()
            new_key, _ = resolve_player_key(new_name, None, False, sid_latest_name, name_to_sid)
            if new_key != CPU_KEY:
                for other_idx, other in enumerate(final_slots):
                    if other_idx != s_idx and not other["is_bot"] and slot_key(other) == new_key:
                        clear_slot(other)
            final_slots[s_idx].update({"name": new_name, "is_bot": False, "vacated": False, "from_initial": False})

    team_a, team_b = [], []
    names_a, names_b = set(), set()
    for s in final_slots:
        rname = s["name"]
        is_bot = s["is_bot"]
        key, _ = resolve_player_key(rname, None, is_bot, sid_latest_name, name_to_sid)
        base_nm, _ = strip_cpu_suffix(rname)
        tid = int(s["side"]) * set0_flip
        if tid == 1:
            team_a.append(key)
            if key != CPU_KEY:
                names_a.add(base_nm)
        else:
            team_b.append(key)
            if key != CPU_KEY:
                names_b.add(base_nm)

    ts_z = int(meta.get("team_size", 0))
    return (
        MatchRecord(
            source="vbr",
            source_id=source_id,
            ts=ts,
            mode=f"{ts_z}v{ts_z}" if ts_z else "",
            stage=str(meta.get("stage", "")),
            team_a=team_a,
            team_b=team_b,
            winner=winner,
            sets_a=sets_a,
            sets_b=sets_b,
            seed=meta.get("match_seed"),
            raw_names_a=names_a,
            raw_names_b=names_b,
            vbr_rank=(vbr_trust, len(events)),
        ),
        "kept",
    )


def load_vbr_matches(
    local_root: pathlib.Path | None,
    submissions_dir: pathlib.Path | None,
    include_local: bool,
    sid_latest_name: dict[str, str],
    name_to_sid: dict[str, str],
    vbr_cache_path: pathlib.Path | None = None,
) -> tuple[list[MatchRecord], dict[str, int]]:
    records: list[MatchRecord] = []
    stats = Counter()

    if include_local and local_root and (local_root / "replays").exists():
        cache: dict[str, dict] = {}
        dirty = False
        if vbr_cache_path and vbr_cache_path.exists():
            with gzip.open(vbr_cache_path, "rt", encoding="utf-8") as gf:
                cache = json.load(gf).get("files", {})
        seen_names: set[str] = set()
        for p in sorted((local_root / "replays").glob("*.vbr")):
            stats["total_entries"] += 1
            seen_names.add(p.name)
            pst = p.stat()
            ent = cache.get(p.name)
            if ent and ent.get("size") == pst.st_size and ent.get("mtime_ns") == pst.st_mtime_ns:
                meta, slots, events = ent["meta"], ent["slots"], ent["events"]
            else:
                meta, slots, events = read_vbr_file_meta_slots_events(p, keep_event_kinds=VBR_KEEP_EVENTS)
                cache[p.name] = {
                    "size": pst.st_size,
                    "mtime_ns": pst.st_mtime_ns,
                    "meta": meta,
                    "slots": slots,
                    "events": events,
                }
                dirty = True
            rec, st = match_from_vbr_parsed(
                p.name, pst.st_mtime, meta, slots, events, sid_latest_name, name_to_sid
            )
            stats[st] += 1
            if rec:
                records.append(rec)
        if any(k not in seen_names for k in cache):
            cache = {k: v for k, v in cache.items() if k in seen_names}
            dirty = True
        if dirty and vbr_cache_path is not None:
            vbr_cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = vbr_cache_path.with_suffix(".tmp")
            with gzip.open(tmp_path, "wt", encoding="utf-8") as gf:
                json.dump({"files": cache}, gf, ensure_ascii=False, separators=(",", ":"))
            tmp_path.replace(vbr_cache_path)

    if submissions_dir and submissions_dir.exists():
        for zp in sorted(submissions_dir.glob("*.zip")):
            try:
                with zipfile.ZipFile(zp, "r") as zf:
                    vbr_nm = r2_sync.find_zip_member(zf, "replays/vbr_replays.json")
                    if vbr_nm is not None:
                        entries = json.loads(r2_sync.read_zip_member_limited(zf, vbr_nm, r2_sync.MAX_ZIP_VBR_JSON_BYTES).decode("utf-8"))
                        for item in entries:
                            stats["total_entries"] += 1
                            mt = item.get("mtime_utc", "")
                            try:
                                mt_ts = dt.datetime.fromisoformat(mt.replace("Z", "+00:00")).timestamp()
                            except Exception:
                                mt_ts = 0.0
                            src_id = f"{zp.name}:{item.get('file', 'unknown.vbr')}"
                            rec, st = match_from_vbr_parsed(
                                src_id,
                                mt_ts,
                                item.get("meta") or {},
                                item.get("slots") or [],
                                item.get("events") or [],
                                sid_latest_name,
                                name_to_sid,
                            )
                            stats[st] += 1
                            if rec:
                                records.append(rec)
                    else:
                        for nm in sorted(n for n in zf.namelist() if n.lower().endswith(".vbr") and not n.replace("\\", "/").endswith("/")):
                            stats["total_entries"] += 1
                            info = zf.getinfo(nm)
                            mt_ts = dt.datetime(*info.date_time).timestamp()
                            meta, slots, events = read_vbr_meta_slots_events(r2_sync.read_zip_member_limited(zf, nm, r2_sync.MAX_ZIP_VBR_RAW_BYTES), keep_event_kinds=VBR_KEEP_EVENTS)
                            rec, st = match_from_vbr_parsed(
                                f"{zp.name}:{nm}", mt_ts, meta, slots, events, sid_latest_name, name_to_sid
                            )
                            stats[st] += 1
                            if rec:
                                records.append(rec)
            except Exception:
                continue

    for src_id, mt_ts, meta, slots, events in r2_sync.iter_json_gz_vbr_entries(submissions_dir):
        stats["total_entries"] += 1
        rec, st = match_from_vbr_parsed(src_id, mt_ts, meta, slots, events, sid_latest_name, name_to_sid)
        stats[st] += 1
        if rec:
            records.append(rec)

    return records, dict(stats)


def _hset(m: MatchRecord) -> frozenset[str]:
    return frozenset(p for p in (m.team_a + m.team_b) if p != CPU_KEY)


def _pair_counts(m1: MatchRecord, m2: MatchRecord) -> tuple[int, int]:
    a1 = frozenset(p for p in m1.team_a if p != CPU_KEY)
    b1 = frozenset(p for p in m1.team_b if p != CPU_KEY)
    a2 = frozenset(p for p in m2.team_a if p != CPU_KEY)
    b2 = frozenset(p for p in m2.team_b if p != CPU_KEY)
    w1, l1 = (a1, b1) if m1.winner == "A" else (b1, a1)
    w2, l2 = (a2, b2) if m2.winner == "A" else (b2, a2)
    return len(w1 & w2) + len(l1 & l2), len(w1 & l2) + len(l1 & w2)


def _pair_diag(m1: MatchRecord, m2: MatchRecord, agree: int, conflict: int) -> str:
    a1 = frozenset(p for p in m1.team_a if p != CPU_KEY)
    b1 = frozenset(p for p in m1.team_b if p != CPU_KEY)
    a2 = frozenset(p for p in m2.team_a if p != CPU_KEY)
    b2 = frozenset(p for p in m2.team_b if p != CPU_KEY)
    w1, l1 = (a1, b1) if m1.winner == "A" else (b1, a1)
    w2, l2 = (a2, b2) if m2.winner == "A" else (b2, a2)
    bad = sorted((w1 & l2) | (l1 & w2))
    return (
        f"agree={agree} conflict={conflict} dt={m1.ts - m2.ts:+.1f}s "
        f"m1=({m1.sets_a}-{m1.sets_b} {m1.winner} rank={m1.vbr_rank}) "
        f"m2=({m2.sets_a}-{m2.sets_b} {m2.winner} rank={m2.vbr_rank}) bad={bad}"
    )


def _same_match_meta(m1: MatchRecord, m2: MatchRecord) -> bool:
    if sorted((m1.sets_a, m1.sets_b)) != sorted((m2.sets_a, m2.sets_b)):
        return False
    return not (m1.stage and m2.stage and m1.stage != m2.stage)


def _same_seed_near(m1: MatchRecord, m2: MatchRecord, max_dt: float) -> bool:
    return m1.seed is not None and m1.seed == m2.seed and abs(m1.ts - m2.ts) <= max_dt


def check_pair_agreement(m1: MatchRecord, m2: MatchRecord, label: str) -> None:
    agree, conflict = _pair_counts(m1, m2)
    assert conflict == 0, f"Winner mismatch [{label}] {m1.source_id} vs {m2.source_id} ({_pair_diag(m1, m2, agree, conflict)})"
    assert agree > 0, f"No shared humans [{label}] {m1.source_id} vs {m2.source_id} ({_pair_diag(m1, m2, agree, conflict)})"


def _matches_any_profile(r: MatchRecord, prof_recs: list[MatchRecord]) -> bool:
    hr = _hset(r)
    for pm in prof_recs:
        if pm.mode == r.mode and abs(pm.ts - r.ts) <= 120 and _same_match_meta(pm, r) and (hr & _hset(pm)):
            agree, conflict = _pair_counts(pm, r)
            if agree > 0 and conflict == 0:
                return True
    return False


def _resolve_vbr_pair(
    prev: MatchRecord,
    vm: MatchRecord,
    prof_recs: list[MatchRecord],
    overlaps: Counter,
) -> MatchRecord:
    agree, conflict = _pair_counts(prev, vm)
    p_ok = _matches_any_profile(prev, prof_recs)
    v_ok = _matches_any_profile(vm, prof_recs)
    pick_vm = (int(v_ok), vm.vbr_rank[0], len(_hset(vm)), vm.vbr_rank[1]) > (
        int(p_ok), prev.vbr_rank[0], len(_hset(prev)), prev.vbr_rank[1]
    )
    chosen = vm if pick_vm else prev
    if conflict == 0 and agree > 0:
        overlaps["vbr_dup_seed"] += 1
        return chosen
    if agree > conflict > 0:
        overlaps["vbr_seat_conflict"] += 1
        return chosen
    if agree == 0 and conflict > 0:
        if p_ok != v_ok:
            overlaps["vbr_set0_conflict"] += 1
            return vm if v_ok else prev
        if prev.vbr_rank[0] != vm.vbr_rank[0] and min(prev.vbr_rank[0], vm.vbr_rank[0]) < 3:
            overlaps["vbr_set0_conflict"] += 1
            return vm if vm.vbr_rank[0] > prev.vbr_rank[0] else prev
    elif agree > 0 and p_ok != v_ok:
        overlaps["vbr_seat_conflict"] += 1
        return vm if v_ok else prev
    raise AssertionError(
        f"Winner mismatch [vbr<->vbr] {prev.source_id} vs {vm.source_id} ({_pair_diag(prev, vm, agree, conflict)})"
    )


def _check_authoritative_pair(
    auth: MatchRecord,
    other: MatchRecord,
    label: str,
    overlaps: Counter,
    allow_low_trust_set0: bool = False,
) -> bool:
    """Validate `other` against authoritative `auth`. Returns True if `other` had a resolved conflict."""
    agree, conflict = _pair_counts(auth, other)
    if conflict == 0 and agree > 0:
        return False
    if agree > conflict > 0:
        overlaps[f"{label}_seat_conflict"] += 1
        return True
    if allow_low_trust_set0 and agree == 0 and conflict > 0 and other.vbr_rank[0] < 3:
        overlaps[f"{label}_set0_conflict"] += 1
        return True
    raise AssertionError(
        f"Winner mismatch [{label}] {auth.source_id} vs {other.source_id} ({_pair_diag(auth, other, agree, conflict)})"
    )


def verify_and_deduplicate(
    prof_recs: list[MatchRecord],
    vbr_recs: list[MatchRecord],
    sess_recs: list[MatchRecord],
) -> tuple[list[MatchRecord], dict[str, int]]:
    overlaps = Counter()

    # Collapse duplicate VBR copies across submissions/local by seed and match
    # end time. A seed can repeat across matches (for example a rematch), so
    # records far apart in time are separate matches even when the seed matches.
    dedup_vbr: list[MatchRecord] = []
    vbr_indices_by_seed: dict[int, list[int]] = defaultdict(list)
    for vm in vbr_recs:
        if vm.seed is None:
            dedup_vbr.append(vm)
            continue
        idx = next((i for i in vbr_indices_by_seed[vm.seed]
                    if abs(dedup_vbr[i].ts - vm.ts) <= VBR_DUP_MAX_DT), None)
        if idx is None:
            if vbr_indices_by_seed[vm.seed]:
                overlaps["vbr_seed_reuse"] += 1
            vbr_indices_by_seed[vm.seed].append(len(dedup_vbr))
            dedup_vbr.append(vm)
        else:
            prev = dedup_vbr[idx]
            chosen = _resolve_vbr_pair(prev, vm, prof_recs, overlaps)
            if chosen is not prev:
                dedup_vbr[idx] = chosen

    sess_by_seed: dict[int, list[MatchRecord]] = defaultdict(list)
    for sm in sess_recs:
        if sm.seed is not None:
            sess_by_seed[sm.seed].append(sm)

    prefer_sess_ids: set[str] = set()
    for vm in dedup_vbr:
        if vm.seed is None:
            continue
        sess_cands = [sm for sm in sess_by_seed.get(vm.seed, [])
                      if abs(sm.ts - vm.ts) <= VBR_SESS_MAX_DT]
        if not sess_cands:
            continue
        sm = min(sess_cands, key=lambda s: abs(s.ts - vm.ts))
        had_conflict = _check_authoritative_pair(sm, vm, "vbr<->vbtsess", overlaps, allow_low_trust_set0=True)
        if had_conflict and (vm.vbr_rank[0] < 3 or not _matches_any_profile(vm, prof_recs)):
            prefer_sess_ids.add(sm.source_id)
        overlaps["vbr_vbtsess"] += 1

    matched_vbr_ids: set[str] = set()
    matched_sess_ids: set[str] = set()
    for pm in prof_recs:
        hp = _hset(pm)
        v_cands = [
            vm
            for vm in dedup_vbr
            if vm.source_id not in matched_vbr_ids
            and vm.mode == pm.mode
            and abs(pm.ts - vm.ts) <= 120
            and _same_match_meta(pm, vm)
            and len(hp & _hset(vm)) >= 1
        ]
        if v_cands:
            def _v_key(vm: MatchRecord) -> tuple[int, int, float]:
                ag, cf = _pair_counts(pm, vm)
                return (0 if (cf == 0 and ag > 0) else 1, -len(hp & _hset(vm)), abs(pm.ts - vm.ts))

            v_cands.sort(key=_v_key)
            vm = v_cands[0]
            _check_authoritative_pair(pm, vm, "profiles<->vbr", overlaps, allow_low_trust_set0=True)
            matched_vbr_ids.add(vm.source_id)
            overlaps["profiles_vbr"] += 1

        s_cands = [
            sm
            for sm in sess_recs
            if sm.source_id not in matched_sess_ids
            and sm.mode == pm.mode
            and abs(pm.ts - sm.ts) <= 180
            and _same_match_meta(pm, sm)
            and len(hp & _hset(sm)) >= 2
        ]
        if s_cands:
            def _s_key(sm: MatchRecord) -> tuple[int, int, float]:
                ag, cf = _pair_counts(pm, sm)
                return (0 if (cf == 0 and ag > 0) else 1, -len(hp & _hset(sm)), abs(pm.ts - sm.ts))

            s_cands.sort(key=_s_key)
            sm = s_cands[0]
            _check_authoritative_pair(pm, sm, "profiles<->vbtsess", overlaps)
            matched_sess_ids.add(sm.source_id)
            overlaps["profiles_vbtsess"] += 1

    merged: list[MatchRecord] = []
    emitted_ids: set[str] = set()
    seed_records: list[MatchRecord] = []
    for vm in dedup_vbr:
        if vm.source_id in matched_vbr_ids:
            emitted_ids.add(vm.source_id)
            seed_records.append(vm)
    for sm in sess_recs:
        if sm.source_id in matched_sess_ids:
            emitted_ids.add(sm.source_id)
            seed_records.append(sm)

    merged.extend(prof_recs)
    for vm in dedup_vbr:
        if vm.source_id in matched_vbr_ids or vm.source_id in emitted_ids:
            continue
        if any(_same_seed_near(vm, o, VBR_DUP_MAX_DT if o.source == "vbr" else VBR_SESS_MAX_DT) for o in seed_records):
            continue
        chosen = vm
        if vm.seed is not None:
            sess_cands = [
                sm
                for sm in sess_by_seed.get(vm.seed, [])
                if sm.source_id not in emitted_ids
                and abs(sm.ts - vm.ts) <= VBR_SESS_MAX_DT
            ]
            if sess_cands:
                sm = min(sess_cands, key=lambda s: abs(s.ts - vm.ts))
                if sm.source_id in prefer_sess_ids or len(_hset(sm)) > len(_hset(vm)):
                    chosen = sm
        if chosen.source_id in emitted_ids:
            continue
        merged.append(chosen)
        emitted_ids.add(chosen.source_id)
        seed_records.append(chosen)

    for sm in sess_recs:
        if sm.source_id in matched_sess_ids or sm.source_id in emitted_ids:
            continue
        if any(_same_seed_near(sm, o, VBR_DUP_MAX_DT if o.source == "vbr" else VBR_SESS_MAX_DT) for o in seed_records):
            continue
        merged.append(sm)
        emitted_ids.add(sm.source_id)
        seed_records.append(sm)

    final_matches: list[MatchRecord] = []
    for m in merged:
        if not [k for k in m.team_a if k != CPU_KEY] or not [k for k in m.team_b if k != CPU_KEY]:
            overlaps["excluded_all_cpu_side"] += 1
            continue
        final_matches.append(m)

    final_matches.sort(key=lambda x: x.ts)
    return final_matches, dict(overlaps)



from vbt_ingest import extract_pbp_rallies, load_vbtsess_matches  # noqa: E402,F401
