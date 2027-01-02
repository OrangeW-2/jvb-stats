"""Portable data ingestion and cross-source deduplication for Just Volleyball.

Reads local Godot userdata (when enabled) and submitted player .zip bundles
created by scripts/collect_just_volleyball_data.bat, keeping zero owner-specific
assumptions.
"""

from __future__ import annotations

import datetime as dt, gzip, json, math, os, pathlib, sys, zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any

import r2_sync
import sanitize
from vbr_reader import GodotVarReader, read_vbr_file_meta, read_vbr_file_meta_slots_events, read_vbr_meta_slots_events  # noqa: F401

_ZIP_VBR_CACHE: dict[tuple[str, int, int], tuple[list[dict], bytes] | None] = {}


def _load_zip_vbr_entries(zp: pathlib.Path, *, require_tokens: tuple[bytes, ...] | None = None) -> list[dict] | None:
    st = zp.stat()
    key = (os.path.abspath(zp), st.st_size, st.st_mtime_ns)
    if key in _ZIP_VBR_CACHE:
        hit = _ZIP_VBR_CACHE[key]
        return None if (hit is None or (require_tokens is not None and not any(tok in hit[1] for tok in require_tokens))) else hit[0]
    with zipfile.ZipFile(zp, "r") as zf:
        if (vbr_nm := r2_sync.find_zip_member(zf, "replays/vbr_replays.json")) is None:
            _ZIP_VBR_CACHE[key] = None
            return None
        raw_vbr = r2_sync.read_zip_member_limited(zf, vbr_nm, r2_sync.MAX_ZIP_VBR_JSON_BYTES)
    if require_tokens is not None and not any(tok in raw_vbr for tok in require_tokens): return None
    entries = sanitize.loads_strict_json(raw_vbr)
    if not isinstance(entries, list): raise ValueError("replays/vbr_replays.json must be a list")
    _ZIP_VBR_CACHE[key] = (entries, raw_vbr)
    return entries


def _parse_local_vbr_worker(args: tuple[pathlib.Path, bool]):
    p, want_pbp = args
    if want_pbp:
        import vbr_pbp, vbr_reader
        return vbr_reader.read_vbr_match_and_pbp(p, VBR_KEEP_EVENTS, vbr_pbp.PBP_EVENT_KINDS, vbr_pbp.SFX_ALLOW, vbr_pbp.PRESENCE_KINDS)
    return (*read_vbr_file_meta_slots_events(p, keep_event_kinds=VBR_KEEP_EVENTS), None)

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
    name_keys_a: dict[str, set[str]] = field(default_factory=dict)
    name_keys_b: dict[str, set[str]] = field(default_factory=dict)
    vbr_rank: tuple[int, int] = (0, 0)
    kind: str = ""
    end_score: tuple[int, int] | None = None
    vbr_meta_sig: dict[str, Any] | None = None
    rally_count: int | None = None


def strip_cpu_suffix(name: str) -> tuple[str, bool]:
    return (name[:-6], True) if name.endswith(" (CPU)") else (name, False)


def _iter_profile_dicts(blob: dict) -> list[dict]:
    return [pr for key in ("profiles", "recently_deleted") if isinstance(blob.get(key), list) for pr in blob[key] if isinstance(pr, dict)]


def discover_profile_blobs(local_root: pathlib.Path | None, submissions_dir: pathlib.Path | None, include_local: bool = True) -> list[tuple[str, dict]]:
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
                    doc = sanitize.loads_strict_json(p.read_bytes())
                    if not isinstance(doc, dict):
                        raise ValueError("Expected JSON object at profile root")
                    blobs.append((f"local:{p.name}", doc))
                except Exception as exc:
                    print(f"WARN: Failed reading local profile {p}: {exc}", file=sys.stderr)
    if submissions_dir and submissions_dir.exists():
        for zp in sorted(submissions_dir.glob("*.zip")):
            try:
                with zipfile.ZipFile(zp, "r") as zf:
                    for nm in r2_sync.iter_zip_profile_members(zf):
                        try:
                            doc = sanitize.loads_strict_json(r2_sync.read_zip_member_limited(zf, nm, r2_sync.MAX_ZIP_PROFILE_BYTES))
                            if not isinstance(doc, dict):
                                raise ValueError("Expected JSON object at profile root")
                            blobs.append((f"{zp.name}:{nm}", doc))
                        except Exception as exc:
                            print(f"WARN: Failed reading ZIP profile {zp.name}:{nm}: {exc}", file=sys.stderr)
            except Exception as exc:
                print(f"WARN: Failed opening ZIP {zp}: {exc}", file=sys.stderr)
    blobs.extend(r2_sync.iter_json_gz_profile_blobs(submissions_dir))
    return blobs


def build_identity_maps(
    profile_blobs: list[tuple[str, dict]],
) -> tuple[dict[str, str], dict[str, set[str]], dict[str, str]]:
    sid_events: dict[str, list[tuple[int, str]]] = defaultdict(list)
    name_to_sids: dict[str, set[str]] = defaultdict(set)

    for src_name, data in profile_blobs:
        for pr in _iter_profile_dicts(data):
            for hist_key in ("match_history", "favorite_matches"):
                for m in pr.get(hist_key) or []:
                    if not isinstance(m, dict):
                        continue
                    try:
                        ts = sanitize.strict_int(round(sanitize.strict_float(m.get("ts", 0), field="match.ts")), field="match.ts")
                        players = m.get("players") or []
                        if not isinstance(players, list):
                            raise ValueError("match.players must be a list")
                        for pl in players:
                            if not isinstance(pl, dict):
                                continue
                            sid = str(pl.get("sid") or "").strip()
                            if not sid or sid == "0":
                                continue
                            base_name, _ = strip_cpu_suffix(str(pl.get("name", "")).strip())
                            ready_base, _ = strip_cpu_suffix(str(pl.get("ready_name", "")).strip())
                            chosen = ready_base or base_name
                            if chosen:
                                sid_events[sid].append((ts, chosen))
                                name_to_sids[chosen].add(sid)
                            if base_name:
                                name_to_sids[base_name].add(sid)
                    except (TypeError, ValueError) as exc:
                        print(f"WARN: Skipping malformed match in identity map ({src_name}): {exc}", file=sys.stderr)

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


def resolve_player_key(raw_name: str, sid: str | None, is_bot: bool, sid_latest_name: dict[str, str], name_to_sid: dict[str, str]) -> tuple[str, str]:
    base_name, has_cpu_sfx = strip_cpu_suffix(raw_name.strip())
    if sid and sid != "0": return f"SID::{sid}", sid_latest_name.get(sid, base_name or f"Player …{sid[-4:]}")
    if is_bot or (has_cpu_sfx and not sid): return CPU_KEY, "[CPU]"
    if base_name in name_to_sid: return f"SID::{name_to_sid[base_name]}", sid_latest_name[name_to_sid[base_name]]
    return f"NAME::{base_name}", base_name


def _resolve_profile_player(pl: dict, sid_latest_name: dict[str, str], name_to_sid: dict[str, str]) -> tuple[str, str, str]:
    sid, rname = str(pl.get("sid") or "").strip(), str(pl.get("name", "")).strip()
    is_bot = (not sid or sid == "0") and rname.endswith(" (CPU)")
    key, disp = resolve_player_key(rname, sid, is_bot, sid_latest_name, name_to_sid)
    return key, disp, strip_cpu_suffix(rname)[0]


def _raw_human_sides(m: dict, sid_latest_name: dict[str, str], name_to_sid: dict[str, str]) -> tuple[frozenset[str], frozenset[str]]:
    a: set[str] = set()
    b: set[str] = set()
    players = m.get("players") or []
    if not isinstance(players, list):
        raise ValueError(f"Expected list for players, got {type(players).__name__}")
    for pl in players:
        if not isinstance(pl, dict):
            raise ValueError(f"Expected dict for player entry, got {type(pl).__name__}")
        side = sanitize.strict_int(pl.get("side", 0), field="player.side")
        key, _, _ = _resolve_profile_player(pl, sid_latest_name, name_to_sid)
        if key != CPU_KEY:
            (a if side == 1 else b).add(key)
    return frozenset(a), frozenset(b)


def _collect_raw_matches_by_token(
    profile_blobs: list[tuple[str, dict]],
    sid_latest_name: dict[str, str],
    name_to_sid: dict[str, str],
) -> dict[str, dict]:
    raw_by_key: dict[tuple[str, int], tuple[dict, float, tuple[int, int, int, int], tuple[frozenset[str], frozenset[str]] | None, int, int]] = {}
    for src_name, data in profile_blobs:
        for pr in _iter_profile_dicts(data):
            for hist_key in ("match_history", "favorite_matches"):
                for m in pr.get(hist_key) or []:
                    if not isinstance(m, dict):
                        continue
                    try:
                        ts_val = sanitize.strict_float(m.get("ts", 0), field="match.ts")
                        rich = sanitize.raw_match_richness(m)
                        if m.get("online"):
                            sides = _raw_human_sides(m, sid_latest_name, name_to_sid)
                            hs = sanitize.strict_int(m.get("home_sets", 0), field="home_sets")
                            aws = sanitize.strict_int(m.get("away_sets", 0), field="away_sets")
                        else:
                            sides, hs, aws = None, 0, 0
                    except (TypeError, ValueError) as exc:
                        print(f"WARN: Skipping malformed match in {src_name}: {exc}", file=sys.stderr)
                        continue
                    tok = str(m.get("match_token") or f"ts_{m.get('ts')}")
                    k = (tok, int(round(ts_val)))
                    prev = raw_by_key.get(k)
                    if prev is None or rich >= prev[2]:
                        raw_by_key[k] = (m, ts_val, rich, sides, hs, aws)

    deduped: dict[str, dict] = {}
    seen_online: list[tuple[str, tuple[frozenset[str], frozenset[str]], tuple[frozenset[str], frozenset[str]], frozenset[str], float, tuple[int, int, int, int], int]] = []
    online_buckets: dict[tuple[Any, Any, int, int, int], list[int]] = defaultdict(list)
    box_cache: dict[int, dict[str, tuple[int, ...]]] = {}

    def _box_map(rm_obj: dict) -> dict[str, tuple[int, ...]]:
        out: dict[str, tuple[int, ...]] = {}
        for pl in rm_obj.get("players") or []:
            k, _, _ = _resolve_profile_player(pl, sid_latest_name, name_to_sid)
            if k != CPU_KEY: out[k] = tuple(int(pl.get(f) or 0) for f in sanitize.PROFILE_BOX_STAT_KEYS)
        return out

    for (base_tok, ts_i), (m, ts_val, rich, sides, hs, aws) in raw_by_key.items():
        tok = base_tok if base_tok not in deduped else f"{base_tok}@{ts_i}"
        if sides is None: deduped[tok] = m; continue
        a2, b2 = sides
        sw2 = a2 & b2
        pa2, pb2 = a2 - sw2, b2 - sw2
        u2, n_u2 = a2 | b2, len(a2 | b2)
        mode, stage, b = m.get("mode"), m.get("stage"), int(ts_val // 60.0)
        dup_idx: int | None = None
        b2_sig: dict[str, tuple[int, ...]] | None = None
        for bk in range(b - 4, b + 5):
            for i in online_buckets.get((mode, stage, hs, aws, bk), ()):
                if dup_idx is not None and i >= dup_idx: continue
                ptok, (a1, b1), (pa1, pb1), pu1, pts_f, _, _ = seen_online[i]
                dt = abs(pts_f - ts_val)
                if dt > sanitize.PROFILE_BOX_DEDUP_MAX_DT or (pa1 & pb2) or (pb1 & pa2): continue
                if dt <= sanitize.PROFILE_DEDUP_MAX_DT:
                    if len((a1 & a2) | (b1 & b2)) >= (1 if min(len(pu1), n_u2) <= 2 else 2): dup_idx = i
                else:
                    if b2_sig is None: b2_sig = _box_map(m)
                    b1_sig = box_cache.get(i)
                    if b1_sig is None: b1_sig = box_cache[i] = _box_map(deduped[ptok])
                    if sanitize.profile_box_sig_match(b1_sig, b2_sig): dup_idx = i
        if dup_idx is None:
            deduped[tok] = m
            online_buckets[(mode, stage, hs, aws, b)].append(len(seen_online))
            seen_online.append((tok, sides, (pa2, pb2), u2, ts_val, rich, b))
        else:
            ptok, _, _, _, _, prich, pb = seen_online[dup_idx]
            if rich >= prich:
                del deduped[ptok]
                ntok = base_tok if base_tok not in deduped else f"{base_tok}@{ts_i}"
                deduped[ntok] = m; seen_online[dup_idx] = (ntok, sides, (pa2, pb2), u2, ts_val, rich, b); box_cache.pop(dup_idx, None)
                if b != pb: online_buckets[(mode, stage, hs, aws, pb)].remove(dup_idx); online_buckets[(mode, stage, hs, aws, b)].append(dup_idx)
    return deduped


def _parse_profile_match_header(m: dict, check_parity: bool = False) -> tuple[tuple[int, int, int, int, str] | None, str]:
    if not m.get("online"):
        return None, "offline"
    try:
        hs = sanitize.strict_int(m.get("home_sets", 0), field="home_sets")
        aws = sanitize.strict_int(m.get("away_sets", 0), field="away_sets")
        if hs == aws:
            return None, "tie_sets"
        my_name = str(m.get("my_name", "")).strip()
        players = m.get("players", [])
        if not isinstance(players, list):
            raise ValueError("players must be a list")
        me_list = [pl for pl in players if isinstance(pl, dict) and (pl.get("name") == my_name or pl.get("ready_name") == my_name)]
        if not me_list:
            return None, "no_me"
        my_init_side = sanitize.strict_int(me_list[0]["side"], field="player.side")
        tot = hs + aws
        flip = (-1) ** (tot - 1)
        if check_parity:
            my_final = my_init_side * flip
            pred_ms = hs if my_final == 1 else aws
            pred_ts = aws if my_final == 1 else hs
            ms = sanitize.strict_int(m.get("my_sets", 0), field="my_sets")
            ts_s = sanitize.strict_int(m.get("their_sets", 0), field="their_sets")
            if pred_ms != ms or pred_ts != ts_s:
                return None, "parity_mismatch"
        sets_a = hs if flip == 1 else aws
        sets_b = aws if flip == 1 else hs
        return (my_init_side, tot, sets_a, sets_b, "A" if sets_a > sets_b else "B"), ""
    except (TypeError, ValueError, KeyError) as exc:
        print(f"WARN: Skipping malformed match header ({m.get('match_token')}): {exc}", file=sys.stderr)
        return None, "malformed"


def _parse_profile_set_scores(m: dict, tot_sets: int) -> tuple[list[list[int]], int, int]:
    raw_set_scores = m.get("set_scores", []) or []
    if not isinstance(raw_set_scores, list):
        raise ValueError("set_scores must be a list")
    all_sets_you_opp = [
        [sanitize.strict_int(s[0], field="set_score[0]"), sanitize.strict_int(s[1], field="set_score[1]")]
        for s in raw_set_scores
        if isinstance(s, (list, tuple)) and len(s) >= 2
    ]
    if len(all_sets_you_opp) != len(raw_set_scores):
        raise ValueError("Malformed entry in set_scores")
    if len(all_sets_you_opp) < tot_sets:
        all_sets_you_opp.append([
            sanitize.strict_int(m.get("my_score", 0), field="my_score"),
            sanitize.strict_int(m.get("their_score", 0), field="their_score"),
        ])
    you_r = sum(s[0] for s in all_sets_you_opp)
    opp_r = sum(s[1] for s in all_sets_you_opp)
    return all_sets_you_opp, you_r, opp_r


def load_profile_matches(
    profile_blobs: list[tuple[str, dict]], sid_latest_name: dict[str, str], name_to_sid: dict[str, str],
    raw_by_token: dict[str, dict] | None = None,
) -> tuple[list[MatchRecord], dict[str, int]]:
    if raw_by_token is None:
        raw_by_token = _collect_raw_matches_by_token(profile_blobs, sid_latest_name, name_to_sid)
    records: list[MatchRecord] = []
    stats = Counter()

    for tok, m in raw_by_token.items():
        stats["total_unique"] += 1
        hdr, err = _parse_profile_match_header(m, check_parity=True)
        if hdr is None:
            stats[f"skipped_{err}"] += 1
            continue
        _, tot_sets, sets_a, sets_b, winner = hdr
        try:
            ts_val = sanitize.strict_float(m.get("ts", 0), field="match.ts")
            _, you_r, opp_r = _parse_profile_set_scores(m, tot_sets)
            tot_r = you_r + opp_r
            team_a, team_b = [], []
            names_a, names_b = set(), set()
            nk_a, nk_b = defaultdict(set), defaultdict(set)
            for pl in m.get("players", []):
                if not isinstance(pl, dict):
                    raise ValueError("player entry must be dict")
                key, _, base_nm = _resolve_profile_player(pl, sid_latest_name, name_to_sid)
                is_a = sanitize.strict_int(pl["side"], field="player.side") == 1
                tgt_team, tgt_names, tgt_nk = (team_a, names_a, nk_a) if is_a else (team_b, names_b, nk_b)
                tgt_team.append(key)
                if key != CPU_KEY:
                    tgt_names.add(base_nm)
                    if base_nm: tgt_nk[base_nm].add(key)
                    if ready_nm := strip_cpu_suffix(str(pl.get("ready_name", "")).strip())[0]: tgt_nk[ready_nm].add(key)
        except (TypeError, ValueError, KeyError) as exc:
            print(f"WARN: Skipping malformed profile match {tok}: {exc}", file=sys.stderr)
            stats["skipped_malformed"] += 1
            continue

        records.append(MatchRecord(
            source="profiles", source_id=tok, ts=ts_val,
            mode=str(m.get("mode", "")), stage=str(m.get("stage", "")),
            team_a=team_a, team_b=team_b, winner=winner, sets_a=sets_a, sets_b=sets_b,
            raw_names_a=names_a, raw_names_b=names_b, name_keys_a=dict(nk_a), name_keys_b=dict(nk_b),
            kind=str(m.get("kind") or ""), end_score=sanitize.profile_last_set_score(m),
            rally_count=tot_r if tot_r > 0 else None,
        ))
        stats["kept"] += 1
    return records, dict(stats)


_BOX_STAT_KEYS = ("pts", "spk", "blk", "rcv", "set", "ast", "ace", "dig")


def extract_box_matches(
    profile_blobs: list[tuple[str, dict]], sid_latest_name: dict[str, str], name_to_sid: dict[str, str],
    raw_by_token: dict[str, dict] | None = None,
) -> dict:
    if raw_by_token is None:
        raw_by_token = _collect_raw_matches_by_token(profile_blobs, sid_latest_name, name_to_sid)
    matches = []
    skipped = Counter()
    for tok, m in raw_by_token.items():
        hdr, err = _parse_profile_match_header(m, check_parity=False)
        if hdr is None:
            skipped[err] += 1
            continue
        my_init_side, tot_sets, sets_a, sets_b, winner = hdr
        try:
            all_sets_you_opp, you_rallies, opp_rallies = _parse_profile_set_scores(m, tot_sets)
            total_rallies = you_rallies + opp_rallies
            if total_rallies <= 0:
                skipped["zero_rallies"] += 1
                continue
            point_diff_a = (you_rallies - opp_rallies) if my_init_side == 1 else (opp_rallies - you_rallies)
            players_out = []
            ha = hb = 0
            for pl in m.get("players", []):
                if not isinstance(pl, dict):
                    raise ValueError("player entry must be dict")
                key, disp, _ = _resolve_profile_player(pl, sid_latest_name, name_to_sid)
                team = "A" if sanitize.strict_int(pl["side"], field="player.side") == 1 else "B"
                if key != CPU_KEY:
                    ha += 1 if team == "A" else 0
                    hb += 1 if team == "B" else 0
                st = {k: sanitize.strict_int(pl.get(k, 0), field=f"player.{k}") for k in _BOX_STAT_KEYS}
                mvp_score = 3 * st["pts"] + 2 * (st["ace"] + st["blk"] + st["ast"] + st["dig"]) + st["set"] + st["rcv"]
                players_out.append({
                    "key": key, "name": disp, "team": team, "left": bool(pl.get("left", False)),
                    **st, "mvp_score": mvp_score,
                })
            if ha == 0 or hb == 0:
                skipped["all_cpu_side"] += 1
                continue
            ts_int = sanitize.strict_int(round(sanitize.strict_float(m.get("ts", 0), field="match.ts")), field="match.ts")
        except (TypeError, ValueError, KeyError, IndexError) as exc:
            print(f"WARN: Skipping malformed box match {tok}: {exc}", file=sys.stderr)
            skipped["malformed"] += 1
            continue

        matches.append({
            "match_token": tok, "ts": ts_int, "mode": str(m.get("mode", "")),
            "stage": str(m.get("stage", "")), "sets_a": sets_a, "sets_b": sets_b,
            "winner": winner, "total_rallies": total_rallies, "point_diff_a": point_diff_a,
            "set_scores_you_opp": all_sets_you_opp, "players": players_out,
        })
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


def _parse_iso_utc_or_zero(raw: Any, ctx: str) -> float:
    mt = str(raw or "").strip()
    if not mt:
        return 0.0
    try:
        parsed = dt.datetime.fromisoformat(mt.replace("Z", "+00:00"))
        return (parsed.replace(tzinfo=dt.timezone.utc) if parsed.tzinfo is None else parsed).timestamp()
    except Exception as exc:
        print(f"WARN: Invalid ISO timestamp {mt!r} ({ctx}): {exc}", file=sys.stderr)
        return 0.0


def match_from_vbr_parsed(
    source_id: str,
    mtime_ts: float,
    meta: dict,
    slots: list[dict],
    events: list[dict],
    sid_latest_name: dict[str, str],
    name_to_sid: dict[str, str],
) -> tuple[MatchRecord | None, str]:
    if not isinstance(meta, dict) or not isinstance(slots, list) or not isinstance(events, list):
        raise ValueError("VBR meta/slots/events have invalid types")
    if not meta.get("online"):
        return None, "skipped_offline"
    hs = sanitize.strict_int(meta.get("home_sets", 0), field="meta.home_sets")
    aws = sanitize.strict_int(meta.get("away_sets", 0), field="meta.away_sets")
    stw = sanitize.strict_int(meta.get("sets_to_win") or 0, field="meta.sets_to_win")
    if hs == aws or max(hs, aws) == 0 or (stw > 0 and max(hs, aws) < stw):
        return None, "skipped_incomplete_or_tie"

    pt_events: list[tuple[float, dict]] = []
    seat_events_raw: list[tuple[float, int, int, dict]] = []
    for idx_ev, e in enumerate(events):
        if type(e) is not dict and not isinstance(e, dict):
            continue
        ek = e.get("k")
        if ek == "point":
            ed = e.get("d")
            if isinstance(ed, dict):
                pt_events.append((sanitize.strict_float(e.get("t", 0.0), field="event.t"), ed))
        elif ek == "seat":
            ed = e.get("d")
            if isinstance(ed, dict):
                seat_events_raw.append((sanitize.strict_float(e.get("t", 0.0), field="seat.t"), 0 if bool(ed.get("bot", False)) else 1, idx_ev, ed))
    pts = [d for _, d in pt_events]
    tot = hs + aws
    set_points = sanitize.strict_int(meta.get("set_points") or 0, field="meta.set_points")
    if pts:
        last_pt = pts[-1]
        last_s = sanitize.strict_int(last_pt.get("set") or 0, field="point.set")
        last_max = max(
            sanitize.strict_int(last_pt.get("h") or 0, field="point.h"),
            sanitize.strict_int(last_pt.get("a") or 0, field="point.a"),
        )
        if 0 < last_s < tot and not (len(pts) == 1 and set_points > 0 and last_max >= set_points):
            return None, "skipped_forfeit"
    dur = sanitize.strict_float(meta.get("duration") or 0.0, field="meta.duration")
    set0 = infer_vbr_start_set(pt_events, dur, total_sets=tot, set_points=set_points)
    first_t = pt_events[0][0] if pt_events else 0.0
    pruned = bool(pt_events) and first_t >= VBR_PRUNE_CHUNK_S and (dur <= 0.0 or dur >= 900.0)
    p0 = pt_events[0][1] if pt_events else {}
    p0_tot = sanitize.strict_int(p0.get("h") or 0, field="point.h") + sanitize.strict_int(p0.get("a") or 0, field="point.a")
    p0_set = sanitize.strict_int(p0.get("set") or 1, field="point.set")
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
    if pts and "w" in pts[-1] and sanitize.strict_int(pts[-1]["w"], field="point.w") != win_tid:
        return None, "skipped_point_mismatch"

    set0_flip = (-1) ** (set0 - 1)
    a_final_side = 1 * ((-1) ** (tot - 1))
    sets_a = hs if a_final_side == 1 else aws
    sets_b = aws if a_final_side == 1 else hs
    winner = "A" if win_tid == 1 else "B"

    # Prefer mtime_ts (UTC epoch when replay was saved at match end); recorded_at +
    # duration drifts by minutes on ring-buffer-pruned replays and lacks timezone info.
    ts = sanitize.strict_float(mtime_ts, field="mtime_ts")
    if ts <= 0:
        rec_ts = _parse_iso_utc_or_zero(meta.get("recorded_at", ""), source_id)
        ts = (rec_ts + dur) if rec_ts > 0 else 0.0
    if not math.isfinite(ts):
        raise ValueError(f"Non-finite VBR timestamp: {ts!r}")

    # Apply chronological seat events so mid-match joins/rejoins match final
    # profiles.json and archived rosters. Keep unreplaced leavers (bot=True)
    # credited in their original slot, but vacate that slot if the same player
    # later rejoins a different slot.
    final_slots = [
        {
            "side": sanitize.strict_int(s["side"], field="slot.side"),
            "name": str(s.get("name", "")).strip(),
            "is_bot": bool(s.get("is_bot", False)),
            "vacated": False,
            "from_initial": True,
        }
        for s in slots
        if isinstance(s, dict) and "side" in s
    ]
    seat_events = sorted(seat_events_raw, key=lambda x: (x[0], x[1], x[2]))
    def slot_key(slot_d: dict[str, Any]) -> str:
        return resolve_player_key(slot_d["name"], None, False, sid_latest_name, name_to_sid)[0]

    def clear_slot(slot_d: dict[str, Any]) -> None:
        slot_d.update({"name": "", "is_bot": True, "vacated": False, "from_initial": False})

    for _, _, _, sd in seat_events:
        s_idx = sanitize.strict_int(sd.get("s", -1), field="seat.s")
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
                    if any(oi != s_idx and not o["is_bot"] and not o["from_initial"] and slot_key(o) == dep_key for oi, o in enumerate(final_slots)):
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
                if cur_key != CPU_KEY and any(oi != s_idx and not o["is_bot"] and slot_key(o) == cur_key for oi, o in enumerate(final_slots)):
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
        rname, is_bot = s["name"], s["is_bot"]
        key, _ = resolve_player_key(rname, None, is_bot, sid_latest_name, name_to_sid)
        base_nm, _ = strip_cpu_suffix(rname)
        tgt_team, tgt_names = (team_a, names_a) if s["side"] * set0_flip == 1 else (team_b, names_b)
        tgt_team.append(key)
        if key != CPU_KEY:
            tgt_names.add(base_nm)

    ts_z = sanitize.strict_int(meta.get("team_size") or 0, field="meta.team_size")
    return (
        MatchRecord(
            source="vbr", source_id=source_id, ts=ts, mode=f"{ts_z}v{ts_z}" if ts_z else "",
            stage=str(meta.get("stage", "")), team_a=team_a, team_b=team_b, winner=winner,
            sets_a=sets_a, sets_b=sets_b, seed=meta.get("match_seed"),
            raw_names_a=names_a, raw_names_b=names_b, vbr_rank=(vbr_trust, len(events)),
            end_score=sanitize.vbr_end_score(meta),
            vbr_meta_sig={"home_sets": hs, "away_sets": aws, "sets_to_win": stw, "home_score": meta.get("home_score"), "away_score": meta.get("away_score"), "duration": dur},
            rally_count=len(pts),
        ),
        "kept",
    )


def load_vbr_matches(
    local_root: pathlib.Path | None, submissions_dir: pathlib.Path | None, include_local: bool,
    sid_latest_name: dict[str, str], name_to_sid: dict[str, str], vbr_cache_path: pathlib.Path | None = None,
    *, match_only: bool = False, parsed_pbp_out: dict[str, tuple[float, dict, list, list]] | None = None,
) -> tuple[list[MatchRecord], dict[str, int]]:
    records: list[MatchRecord] = []
    stats = Counter()

    def _add_vbr(src_id: str, mt_ts: float, meta: Any, slots: Any, events: Any) -> None:
        try:
            rec, st = match_from_vbr_parsed(src_id, mt_ts, meta, slots, events, sid_latest_name, name_to_sid)
        except (TypeError, ValueError, KeyError) as exc:
            print(f"WARN: Skipping malformed VBR entry {src_id}: {exc}", file=sys.stderr)
            stats["skipped_malformed"] += 1
            return
        stats[st] += 1
        if rec:
            records.append(rec)

    if include_local and local_root and (local_root / "replays").exists():
        cache: dict[str, dict] = {}
        dirty = False
        if vbr_cache_path and vbr_cache_path.exists():
            try:
                with gzip.open(vbr_cache_path, "rb") as gf:
                    cache = sanitize.loads_strict_json(gf.read()).get("files", {})
            except Exception as exc:
                print(f"WARN: Failed reading VBR cache {vbr_cache_path}: {exc}", file=sys.stderr)
                cache = {}
        seen_names: set[str] = set()
        want_pbp = parsed_pbp_out is not None
        local_paths = sorted((local_root / "replays").glob("*.vbr"))
        cached_rows: dict[str, tuple[float, dict, list, list]] = {}
        cold_items: list[tuple[pathlib.Path, os.stat_result]] = []
        for p in local_paths:
            stats["total_entries"] += 1
            seen_names.add(p.name)
            pst = p.stat()
            ent = cache.get(p.name)
            if ent and ent.get("size") == pst.st_size and ent.get("mtime_ns") == pst.st_mtime_ns:
                cached_rows[p.name] = (pst.st_mtime, ent["meta"], ent["slots"], ent["events"])
            else:
                cold_items.append((p, pst))
        if cold_items:
            dirty = True
            work = [(p, want_pbp) for p, _ in cold_items]
            if len(work) >= 4:
                try:
                    from concurrent.futures import ProcessPoolExecutor
                    n_w = min(os.cpu_count() or 2, 8, len(work))
                    with ProcessPoolExecutor(max_workers=n_w) as ex:
                        cold_res = list(ex.map(_parse_local_vbr_worker, work))
                except Exception:
                    cold_res = [_parse_local_vbr_worker(w) for w in work]
            else:
                cold_res = [_parse_local_vbr_worker(w) for w in work]
            for (p, pst), (meta, slots, events, pbp_evs) in zip(cold_items, cold_res):
                if want_pbp and pbp_evs is not None:
                    parsed_pbp_out[p.name] = (pst.st_mtime, meta, slots, pbp_evs)
                cache[p.name] = {"size": pst.st_size, "mtime_ns": pst.st_mtime_ns, "meta": meta, "slots": slots, "events": events}
                cached_rows[p.name] = (pst.st_mtime, meta, slots, events)
        for p in local_paths:
            mt_ts, meta, slots, events = cached_rows[p.name]
            _add_vbr(p.name, mt_ts, meta, slots, events)
        if any(k not in seen_names for k in cache):
            cache = {k: v for k, v in cache.items() if k in seen_names}
            dirty = True
        if dirty and vbr_cache_path is not None:
            vbr_cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = vbr_cache_path.with_suffix(".tmp")
            tmp_path.write_bytes(gzip.compress(json.dumps({"files": cache}, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), compresslevel=1))
            tmp_path.replace(vbr_cache_path)

    if submissions_dir and submissions_dir.exists():
        for zp in sorted(submissions_dir.glob("*.zip")):
            try:
                entries = _load_zip_vbr_entries(zp)
                if entries is not None:
                    for item in entries:
                        if not isinstance(item, dict):
                            continue
                        stats["total_entries"] += 1
                        mt_ts = _parse_iso_utc_or_zero(item.get("mtime_utc", ""), zp.name)
                        _add_vbr(f"{zp.name}:{item.get('file', 'unknown.vbr')}", mt_ts, item.get("meta") or {}, item.get("slots") or [], item.get("events") or [])
                else:
                    with zipfile.ZipFile(zp, "r") as zf:
                        for nm in sorted(n for n in zf.namelist() if n.lower().endswith(".vbr") and not n.replace("\\", "/").endswith("/")):
                            stats["total_entries"] += 1
                            try:
                                info = zf.getinfo(nm)
                                mt_ts = dt.datetime(*info.date_time, tzinfo=dt.timezone.utc).timestamp()
                                raw_v = r2_sync.read_zip_member_limited(zf, nm, r2_sync.MAX_ZIP_VBR_RAW_BYTES)
                                meta, slots, events = read_vbr_meta_slots_events(raw_v, keep_event_kinds=VBR_KEEP_EVENTS)
                                _add_vbr(f"{zp.name}:{nm}", mt_ts, meta, slots, events)
                            except Exception as exc:
                                print(f"WARN: Failed reading VBR member {zp.name}:{nm}: {exc}", file=sys.stderr)
                                stats["skipped_malformed"] += 1
            except Exception as exc:
                print(f"WARN: Failed reading VBR from ZIP {zp}: {exc}", file=sys.stderr)

    for src_id, mt_ts, meta, slots, events in r2_sync.iter_json_gz_vbr_entries(submissions_dir, match_only=match_only):
        stats["total_entries"] += 1
        _add_vbr(src_id, mt_ts, meta, slots, events)

    return records, dict(stats)


def _hset(m: MatchRecord) -> frozenset[str]: return frozenset(p for p in (m.team_a + m.team_b) if p != CPU_KEY)
def _team_wl(m: MatchRecord) -> tuple[frozenset[str], frozenset[str]]:
    a, b = frozenset(p for p in m.team_a if p != CPU_KEY), frozenset(p for p in m.team_b if p != CPU_KEY)
    return (a, b) if m.winner == "A" else (b, a)
def _pair_counts(m1: MatchRecord, m2: MatchRecord) -> tuple[int, int]:
    w1, l1 = _team_wl(m1); w2, l2 = _team_wl(m2)
    return len(w1 & w2) + len(l1 & l2), len(w1 & l2) + len(l1 & w2)


def _pair_diag(m1: MatchRecord, m2: MatchRecord, agree: int, conflict: int) -> str:
    w1, l1 = _team_wl(m1)
    w2, l2 = _team_wl(m2)
    bad = sorted((w1 & l2) | (l1 & w2))
    return f"agree={agree} conflict={conflict} dt={m1.ts - m2.ts:+.1f}s m1=({m1.sets_a}-{m1.sets_b} {m1.winner} rank={m1.vbr_rank}) m2=({m2.sets_a}-{m2.sets_b} {m2.winner} rank={m2.vbr_rank}) bad={bad}"


def _same_match_meta(m1: MatchRecord, m2: MatchRecord) -> bool:
    return sorted((m1.sets_a, m1.sets_b)) == sorted((m2.sets_a, m2.sets_b)) and not (m1.stage and m2.stage and m1.stage != m2.stage)


def _same_seed_near(m1: MatchRecord, m2: MatchRecord, max_dt: float) -> bool:
    if m1.seed is None or m1.seed != m2.seed: return False
    if m1.vbr_meta_sig is not None and m2.vbr_meta_sig is not None:
        return sanitize.vbr_same_match_meta(m1.ts, m1.vbr_meta_sig, m2.ts, m2.vbr_meta_sig)
    return abs(m1.ts - m2.ts) <= max_dt


def check_pair_agreement(m1: MatchRecord, m2: MatchRecord, label: str) -> None:
    agree, conflict = _pair_counts(m1, m2)
    assert conflict == 0, f"Winner mismatch [{label}] {m1.source_id} vs {m2.source_id} ({_pair_diag(m1, m2, agree, conflict)})"
    assert agree > 0, f"No shared humans [{label}] {m1.source_id} vs {m2.source_id} ({_pair_diag(m1, m2, agree, conflict)})"


def _mode_ts_index(recs: list[MatchRecord]) -> dict[tuple[str, int], list[tuple[int, MatchRecord]]]:
    idx: dict[tuple[str, int], list[tuple[int, MatchRecord]]] = defaultdict(list)
    for i, m in enumerate(recs):
        idx[(m.mode, int(m.ts // 120.0))].append((i, m))
    return idx


def _matches_any_profile(
    r: MatchRecord, prof_recs: list[MatchRecord],
    prof_idx: dict[tuple[str, int], list[tuple[int, MatchRecord]]] | None = None,
    hcache: dict[int, frozenset[str]] | None = None,
) -> bool:
    hr = hcache[id(r)] if hcache is not None and id(r) in hcache else _hset(r)
    b = int(r.ts // 120.0)
    cands = (pm for pm in prof_recs if pm.mode == r.mode) if prof_idx is None else (
        pm for bk in range(b - 2, b + 3) for _, pm in prof_idx.get((r.mode, bk), ())
    )
    for pm in cands:
        dt = abs(pm.ts - r.ts)
        if dt > sanitize.VBR_SAME_END_DUP_MAX_DT or not _same_match_meta(pm, r): continue
        if dt > 120.0 and (pm.end_score is None or r.end_score is None or pm.end_score != r.end_score): continue
        hp = hcache[id(pm)] if hcache is not None and id(pm) in hcache else _hset(pm)
        if (hr & hp) and (lambda ag, cf: ag > 0 and cf == 0)(*_pair_counts(pm, r)): return True
    return False


def _resolve_vbr_pair(
    prev: MatchRecord,
    vm: MatchRecord,
    prof_recs: list[MatchRecord],
    overlaps: Counter,
    prof_idx: dict[tuple[str, int], list[tuple[int, MatchRecord]]] | None = None,
    hcache: dict[int, frozenset[str]] | None = None,
) -> MatchRecord:
    agree, conflict = _pair_counts(prev, vm)
    p_ok = _matches_any_profile(prev, prof_recs, prof_idx, hcache)
    v_ok = _matches_any_profile(vm, prof_recs, prof_idx, hcache)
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


def _match_pool_source(
    pm: MatchRecord, hp: frozenset[str],
    pool_idx: dict[tuple[str, int], list[tuple[int, MatchRecord]]], matched: set[str],
    label: str, ov_key: str, max_dt: float, min_shared: int, allow_set0: bool,
    hcache: dict[int, frozenset[str]], overlaps: Counter, ext_max_dt: float = 0.0,
) -> None:
    eff_dt = max(max_dt, ext_max_dt)
    b, span = int(pm.ts // 120.0), max(1, int(math.ceil(eff_dt / 120.0)))
    ext_req = max(2, len(hp) // 2)
    cands = []
    for bk in range(b - span, b + span + 1):
        for orig_i, c in pool_idx.get((pm.mode, bk), ()):
            if c.source_id in matched or (dt := abs(pm.ts - c.ts)) > eff_dt or not _same_match_meta(pm, c): continue
            shared = len(hp & hcache[id(c)])
            if (dt <= max_dt and shared >= min_shared) or (
                ext_max_dt > max_dt and shared >= ext_req and pm.end_score is not None and pm.end_score == c.end_score
            ):
                cands.append((orig_i, c, shared))
    if not cands: return
    cands.sort(key=lambda it: (0 if (lambda ag, cf: cf == 0 and ag > 0)(*_pair_counts(pm, it[1])) else 1, -it[2], abs(pm.ts - it[1].ts), it[0]))
    chosen = cands[0][1]
    _check_authoritative_pair(pm, chosen, label, overlaps, allow_low_trust_set0=allow_set0)
    matched.add(chosen.source_id)
    overlaps[ov_key] += 1


def verify_and_deduplicate(
    prof_recs: list[MatchRecord],
    vbr_recs: list[MatchRecord],
    sess_recs: list[MatchRecord],
) -> tuple[list[MatchRecord], dict[str, int]]:
    overlaps = Counter()
    hcache = {id(m): _hset(m) for pool in (prof_recs, vbr_recs, sess_recs) for m in pool}
    prof_idx = _mode_ts_index(prof_recs)

    # Collapse duplicate VBR copies across submissions/local by seed and match
    # end time. A seed can repeat across matches (for example a rematch), so
    # records far apart in time are separate matches even when the seed matches.
    dedup_vbr: list[MatchRecord] = []
    vbr_indices_by_seed: dict[int, list[int]] = defaultdict(list)
    for vm in sorted(vbr_recs, key=lambda m: (m.ts, m.source_id)):
        if vm.seed is None:
            dedup_vbr.append(vm)
            continue
        idx = next((i for i in vbr_indices_by_seed[vm.seed] if _same_seed_near(dedup_vbr[i], vm, VBR_DUP_MAX_DT)), None)
        if idx is None:
            if vbr_indices_by_seed[vm.seed]:
                overlaps["vbr_seed_reuse"] += 1
            vbr_indices_by_seed[vm.seed].append(len(dedup_vbr))
            dedup_vbr.append(vm)
        else:
            prev = dedup_vbr[idx]
            chosen = _resolve_vbr_pair(prev, vm, prof_recs, overlaps, prof_idx, hcache)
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
        sess_cands = [sm for sm in sess_by_seed.get(vm.seed, []) if abs(sm.ts - vm.ts) <= VBR_SESS_MAX_DT]
        if not sess_cands:
            continue
        sm = min(sess_cands, key=lambda s: abs(s.ts - vm.ts))
        had_conflict = _check_authoritative_pair(sm, vm, "vbr<->sess", overlaps, allow_low_trust_set0=True)
        if had_conflict and (vm.vbr_rank[0] < 3 or not _matches_any_profile(vm, prof_recs, prof_idx, hcache)):
            prefer_sess_ids.add(sm.source_id)
        overlaps["vbr_sess"] += 1

    vbr_idx, sess_idx = _mode_ts_index(dedup_vbr), _mode_ts_index(sess_recs)
    matched_vbr_ids, matched_sess_ids = set(), set()
    for pm in prof_recs:
        hp = hcache[id(pm)]
        _match_pool_source(pm, hp, vbr_idx, matched_vbr_ids, "profiles<->vbr", "profiles_vbr", 120, 1, True, hcache, overlaps, ext_max_dt=sanitize.VBR_SAME_END_DUP_MAX_DT)
        _match_pool_source(pm, hp, sess_idx, matched_sess_ids, "profiles<->sess", "profiles_sess", 180, 2, False, hcache, overlaps)

    seed_records = [vm for vm in dedup_vbr if vm.source_id in matched_vbr_ids] + [sm for sm in sess_recs if sm.source_id in matched_sess_ids]
    seed_by_seed: dict[int, list[MatchRecord]] = defaultdict(list)
    for sr in seed_records:
        if sr.seed is not None:
            seed_by_seed[sr.seed].append(sr)
    emitted_ids = {r.source_id for r in seed_records}
    merged: list[MatchRecord] = list(prof_recs)
    for vm in dedup_vbr:
        if vm.source_id in matched_vbr_ids or vm.source_id in emitted_ids: continue
        if vm.seed is not None and any(_same_seed_near(vm, o, VBR_DUP_MAX_DT if o.source == "vbr" else VBR_SESS_MAX_DT) for o in seed_by_seed.get(vm.seed, ())): continue
        chosen = vm
        if vm.seed is not None:
            sess_cands = [sm for sm in sess_by_seed.get(vm.seed, []) if sm.source_id not in emitted_ids and abs(sm.ts - vm.ts) <= VBR_SESS_MAX_DT]
            if sess_cands:
                sm = min(sess_cands, key=lambda s: abs(s.ts - vm.ts))
                if sm.source_id in prefer_sess_ids or len(hcache[id(sm)]) > len(hcache[id(vm)]): chosen = sm
        if chosen.source_id not in emitted_ids:
            merged.append(chosen); emitted_ids.add(chosen.source_id)
            if chosen.seed is not None: seed_by_seed[chosen.seed].append(chosen)
    for sm in sess_recs:
        if sm.source_id in matched_sess_ids or sm.source_id in emitted_ids: continue
        if sm.seed is not None and any(_same_seed_near(sm, o, VBR_DUP_MAX_DT if o.source == "vbr" else VBR_SESS_MAX_DT) for o in seed_by_seed.get(sm.seed, ())): continue
        merged.append(sm); emitted_ids.add(sm.source_id)
        if sm.seed is not None: seed_by_seed[sm.seed].append(sm)

    final_matches: list[MatchRecord] = []
    for m in merged:
        if any(k != CPU_KEY for k in m.team_a) and any(k != CPU_KEY for k in m.team_b):
            final_matches.append(m)
        else:
            overlaps["excluded_all_cpu_side"] += 1

    final_matches.sort(key=lambda x: x.ts)
    return final_matches, dict(overlaps)


def __getattr__(name: str):
    if name == "extract_pbp_rallies": return __import__("pbp_ingest").extract_pbp_rallies
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
