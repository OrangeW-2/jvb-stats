"""Portable data ingestion and cross-source deduplication for Just Volleyball.

Reads local Godot userdata (when enabled) and submitted player .zip bundles
created by collect_just_volleyball_data.bat, keeping zero owner-specific
assumptions.
"""

from __future__ import annotations

import datetime as dt
import gzip
import io
import json
import os
import pathlib
import struct
import zipfile
import zlib
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any

import r2_sync

try:
    import zstandard as zstd
except ImportError:
    zstd = None

CPU_KEY = "CPU::[CPU]"
VBR_PRUNE_CHUNK_S = 120.0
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


class GodotVarReader:
    def __init__(self, buf: bytes | bytearray, pos: int = 0) -> None:
        self.buf = buf
        self.pos = pos

    def u32(self) -> int:
        (v,) = struct.unpack_from("<I", self.buf, self.pos)
        self.pos += 4
        return v

    def i32(self) -> int:
        (v,) = struct.unpack_from("<i", self.buf, self.pos)
        self.pos += 4
        return v

    def i64(self) -> int:
        (v,) = struct.unpack_from("<q", self.buf, self.pos)
        self.pos += 8
        return v

    def f32(self) -> float:
        (v,) = struct.unpack_from("<f", self.buf, self.pos)
        self.pos += 4
        return v

    def f64(self) -> float:
        (v,) = struct.unpack_from("<d", self.buf, self.pos)
        self.pos += 8
        return v

    def read_var(self) -> Any:
        blen = self.u32()
        end = self.pos + blen
        val = self._read_val()
        self.pos = end
        return val

    def _read_val(self) -> Any:
        hdr = self.u32()
        t = hdr & 0xFFFF
        flags = hdr >> 16
        if t == 0:
            return None
        if t == 1:
            return bool(self.u32())
        if t == 2:
            return self.i64() if (flags & 1) else self.i32()
        if t == 3:
            return self.f64() if (flags & 1) else self.f32()
        if t == 4:
            n = self.u32()
            s = self.buf[self.pos : self.pos + n].decode("utf-8", errors="replace")
            self.pos += (n + 3) & ~3
            return s
        if t == 5:
            return (self.f32(), self.f32())
        if t == 9:
            return (self.f32(), self.f32(), self.f32())
        if t == 20:
            return (self.f32(), self.f32(), self.f32(), self.f32())
        if t == 27:
            n = self.u32() & 0x7FFFFFFF
            return {self._read_val(): self._read_val() for _ in range(n)}
        if t == 28:
            n = self.u32() & 0x7FFFFFFF
            return [self._read_val() for _ in range(n)]
        raise ValueError(f"Unhandled Godot Variant type {t} flags={flags} at {self.pos}")

    def skip_val(self) -> None:
        hdr = self.u32()
        t = hdr & 0xFFFF
        flags = hdr >> 16
        if t == 0:
            return
        if t == 1:
            self.pos += 4
        elif t == 2 or t == 3:
            self.pos += 8 if (flags & 1) else 4
        elif t == 4:
            n = self.u32()
            self.pos += (n + 3) & ~3
        elif t == 5:
            self.pos += 8
        elif t == 9:
            self.pos += 12
        elif t == 20:
            self.pos += 16
        elif t == 27:
            n = self.u32() & 0x7FFFFFFF
            for _ in range(n):
                self.skip_val()
                self.skip_val()
        elif t == 28:
            n = self.u32() & 0x7FFFFFFF
            for _ in range(n):
                self.skip_val()
        else:
            raise ValueError(f"Unhandled Godot Variant type {t} flags={flags} at {self.pos}")

    def read_events_filtered(self, keep_kinds: set[str]) -> list[dict]:
        blen = self.u32()
        end = self.pos + blen
        hdr = self.u32()
        if (hdr & 0xFFFF) != 28:
            self.pos -= 4
            val = self._read_val()
            self.pos = end
            return val
        n = self.u32() & 0x7FFFFFFF
        kept: list[dict] = []
        skip_val = self.skip_val
        read_val = self._read_val
        for _ in range(n):
            ehdr = self.u32()
            if (ehdr & 0xFFFF) != 27:
                self.pos -= 4
                skip_val()
                continue
            m = self.u32() & 0x7FFFFFFF
            ev: dict[Any, Any] = {}
            discard = False
            for _ in range(m):
                if discard:
                    skip_val()
                    skip_val()
                    continue
                k = read_val()
                if k == "k":
                    v = read_val()
                    if v not in keep_kinds:
                        discard = True
                    else:
                        ev[k] = v
                else:
                    ev[k] = read_val()
            if not discard and ev.get("k") in keep_kinds:
                kept.append(ev)
        self.pos = end
        return kept


def _update_vbr_target(out: bytearray, target: int | None) -> int | None:
    if target is None and len(out) >= 12:
        (m_len,) = struct.unpack_from("<I", out, 8)
        p1 = 12 + m_len
        if len(out) >= p1 + 4:
            (s_len,) = struct.unpack_from("<I", out, p1)
            p2 = p1 + 4 + s_len
            if len(out) >= p2 + 4:
                (e_len,) = struct.unpack_from("<I", out, p2)
                return p2 + 4 + e_len
    return target


def _parse_vbr_out(out: bytearray, keep_event_kinds: set[str] | None) -> tuple[dict, list[dict], list[dict]]:
    if out[:4] != b"VBRP":
        raise ValueError("Bad VBRP magic")
    r = GodotVarReader(out, 8)
    meta = r.read_var()
    slots = r.read_var()
    events = r.read_events_filtered(keep_event_kinds) if keep_event_kinds is not None else r.read_var()
    return meta, slots, events


def _read_vbr_stream(
    f: Any,
    keep_event_kinds: set[str] | None = None,
) -> tuple[dict, list[dict], list[dict]]:
    hdr = f.read(16)
    if len(hdr) < 16 or hdr[:4] != b"GCPF":
        raise ValueError("Bad GCPF magic")
    cmode, bsize, total = struct.unpack_from("<III", hdr, 4)
    if cmode != 3:
        raise ValueError(f"Unexpected compression mode {cmode}")
    # Godot FileAccessCompressed allocates (total / bsize) + 1 blocks (including an empty tail block when total % bsize == 0).
    bc = (total // bsize) + 1
    csizes = struct.unpack(f"<{bc}I", f.read(4 * bc))
    out = bytearray()
    target: int | None = None
    for cs in csizes:
        out.extend(zlib.decompress(f.read(cs), 16 + zlib.MAX_WBITS))
        target = _update_vbr_target(out, target)
        if target is not None and len(out) >= target:
            break
    return _parse_vbr_out(out, keep_event_kinds)


def read_vbr_meta_slots_events(
    raw: bytes,
    keep_event_kinds: set[str] | None = None,
) -> tuple[dict, list[dict], list[dict]]:
    return _read_vbr_stream(io.BytesIO(raw), keep_event_kinds)


def read_vbr_file_meta_slots_events(
    path: pathlib.Path,
    keep_event_kinds: set[str] | None = None,
) -> tuple[dict, list[dict], list[dict]]:
    with open(path, "rb") as f:
        return _read_vbr_stream(f, keep_event_kinds)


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
                    names = sorted(
                        n
                        for n in zf.namelist()
                        if not n.endswith("/")
                        and (
                            "data" in pathlib.PurePosixPath(n).parts[:-1]
                            or "save_backups" in pathlib.PurePosixPath(n).parts[:-1]
                        )
                        and "profiles" in pathlib.PurePosixPath(n).name
                    )
                    # Process older/backups first so newer profiles.json wins tiebreaks
                    names.sort(
                        key=lambda n: (
                            "data" in pathlib.PurePosixPath(n).parts[:-1],
                            pathlib.PurePosixPath(n).name == "profiles.json",
                            n,
                        )
                    )
                    for nm in names:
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
    # Long replays prune early events in 120s ring-buffer chunks while keeping
    # slots captured at t=0; only trust pts[0]["set"] when unpruned.
    first_pt_t = pt_events[0][0] if pt_events else 0.0
    set0 = 1 if first_pt_t >= VBR_PRUNE_CHUNK_S else (int(pts[0].get("set", 1)) if pts else 1)
    tot = hs + aws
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
    for _, _, _, sd in seat_events:
        s_idx = int(sd.get("s", -1))
        if not (0 <= s_idx < len(final_slots)):
            continue
        if bool(sd.get("bot", False)):
            final_slots[s_idx]["vacated"] = True
            cur_name = final_slots[s_idx]["name"]
            if cur_name and not final_slots[s_idx]["is_bot"]:
                cur_key, _ = resolve_player_key(cur_name, None, False, sid_latest_name, name_to_sid)
                if any(
                    oi != s_idx and not o["is_bot"]
                    and resolve_player_key(o["name"], None, False, sid_latest_name, name_to_sid)[0] == cur_key
                    for oi, o in enumerate(final_slots)
                ):
                    final_slots[s_idx]["name"] = ""
                    final_slots[s_idx]["is_bot"] = True
                    final_slots[s_idx]["vacated"] = False
        else:
            new_name = str(sd.get("name", "")).strip()
            new_key, _ = resolve_player_key(new_name, None, False, sid_latest_name, name_to_sid)
            for other_idx, other in enumerate(final_slots):
                if other_idx != s_idx and other["vacated"] and not other["is_bot"]:
                    other_key, _ = resolve_player_key(other["name"], None, False, sid_latest_name, name_to_sid)
                    if other_key == new_key:
                        other["name"] = ""
                        other["is_bot"] = True
                        other["vacated"] = False
            final_slots[s_idx]["name"] = new_name
            final_slots[s_idx]["is_bot"] = False
            final_slots[s_idx]["vacated"] = False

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
                    if "replays/vbr_replays.json" in zf.namelist():
                        entries = json.loads(r2_sync.read_zip_member_limited(zf, "replays/vbr_replays.json", r2_sync.MAX_ZIP_VBR_JSON_BYTES).decode("utf-8"))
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
                        for nm in sorted(n for n in zf.namelist() if n.lower().endswith(".vbr") and not n.endswith("/")):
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


def check_pair_agreement(m1: MatchRecord, m2: MatchRecord, label: str) -> None:
    a1 = frozenset(p for p in m1.team_a if p != CPU_KEY)
    b1 = frozenset(p for p in m1.team_b if p != CPU_KEY)
    a2 = frozenset(p for p in m2.team_a if p != CPU_KEY)
    b2 = frozenset(p for p in m2.team_b if p != CPU_KEY)
    w1, l1 = (a1, b1) if m1.winner == "A" else (b1, a1)
    w2, l2 = (a2, b2) if m2.winner == "A" else (b2, a2)
    assert not (w1 & l2) and not (l1 & w2), f"Winner mismatch [{label}] {m1.source_id} vs {m2.source_id}"
    assert (w1 & w2) or (l1 & l2), f"No shared humans [{label}] {m1.source_id} vs {m2.source_id}"


def verify_and_deduplicate(
    prof_recs: list[MatchRecord],
    vbr_recs: list[MatchRecord],
    sess_recs: list[MatchRecord],
) -> tuple[list[MatchRecord], dict[str, int]]:
    overlaps = Counter()

    # Collapse duplicate VBR copies across submissions/local by seed (keeping richest human roster)
    vbr_by_seed: dict[int, MatchRecord] = {}
    dedup_vbr: list[MatchRecord] = []
    for vm in vbr_recs:
        if vm.seed is None:
            dedup_vbr.append(vm)
            continue
        prev = vbr_by_seed.get(vm.seed)
        if prev is None:
            vbr_by_seed[vm.seed] = vm
            dedup_vbr.append(vm)
        else:
            check_pair_agreement(prev, vm, "vbr<->vbr")
            overlaps["vbr_dup_seed"] += 1
            if len(_hset(vm)) > len(_hset(prev)):
                vbr_by_seed[vm.seed] = vm
                dedup_vbr[dedup_vbr.index(prev)] = vm

    sess_by_seed = {m.seed: m for m in sess_recs if m.seed is not None}
    for seed, vm in vbr_by_seed.items():
        if seed in sess_by_seed:
            check_pair_agreement(vm, sess_by_seed[seed], "vbr<->vbtsess")
            overlaps["vbr_vbtsess"] += 1

    matched_vbr_ids: set[str] = set()
    matched_sess_ids: set[str] = set()
    for pm in prof_recs:
        hp = _hset(pm)
        v_cands = [
            (abs(pm.ts - vm.ts), vm)
            for vm in dedup_vbr
            if vm.mode == pm.mode and abs(pm.ts - vm.ts) <= 120 and len(hp & _hset(vm)) >= 1
        ]
        if v_cands:
            v_cands.sort(key=lambda x: x[0])
            _, vm = v_cands[0]
            check_pair_agreement(pm, vm, "profiles<->vbr")
            matched_vbr_ids.add(vm.source_id)
            overlaps["profiles_vbr"] += 1

        s_cands = [
            (abs(pm.ts - sm.ts), sm)
            for sm in sess_recs
            if sm.mode == pm.mode and abs(pm.ts - sm.ts) <= 180 and len(hp & _hset(sm)) >= 2
        ]
        if s_cands:
            s_cands.sort(key=lambda x: x[0])
            _, sm = s_cands[0]
            check_pair_agreement(pm, sm, "profiles<->vbtsess")
            matched_sess_ids.add(sm.source_id)
            overlaps["profiles_vbtsess"] += 1

    merged: list[MatchRecord] = []
    seen_seeds: set[int] = set()
    for vm in dedup_vbr:
        if vm.source_id in matched_vbr_ids and vm.seed is not None:
            seen_seeds.add(vm.seed)
    for sm in sess_recs:
        if sm.source_id in matched_sess_ids and sm.seed is not None:
            seen_seeds.add(sm.seed)

    merged.extend(prof_recs)
    for vm in dedup_vbr:
        if vm.source_id in matched_vbr_ids or (vm.seed is not None and vm.seed in seen_seeds):
            continue
        chosen = vm
        if vm.seed is not None:
            seen_seeds.add(vm.seed)
            if vm.seed in sess_by_seed and sess_by_seed[vm.seed].source_id not in matched_sess_ids:
                sm = sess_by_seed[vm.seed]
                if len(_hset(sm)) > len(_hset(vm)):
                    chosen = sm
        merged.append(chosen)

    for sm in sess_recs:
        if sm.source_id in matched_sess_ids or (sm.seed is not None and sm.seed in seen_seeds):
            continue
        if sm.seed is not None:
            seen_seeds.add(sm.seed)
        merged.append(sm)

    final_matches: list[MatchRecord] = []
    for m in merged:
        if not [k for k in m.team_a if k != CPU_KEY] or not [k for k in m.team_b if k != CPU_KEY]:
            overlaps["excluded_all_cpu_side"] += 1
            continue
        final_matches.append(m)

    final_matches.sort(key=lambda x: x.ts)
    return final_matches, dict(overlaps)



from vbt_ingest import extract_pbp_rallies, load_vbtsess_matches  # noqa: E402,F401
