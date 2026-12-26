"""Privacy-preserving build-over-build player history snapshots and window deltas."""

from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import json
import math
import pathlib
from typing import Any

HISTORY_R2_KEY = "corpus/player_history.json.gz"
HISTORY_FILENAME = "player_history.json.gz"
HISTORY_NEW_FILENAME = "player_history.new.json.gz"
SCHEMA_VERSION = 1
MAX_DAILY_SNAPSHOTS = 45
MAX_EXPORT_DAILY_POINTS = 30
MAX_HISTORY_DECOMP_BYTES = 64 * 1024 * 1024

# (label, target_age_s, min_age_s, max_age_s)
WINDOWS: tuple[tuple[str, int, int, int], ...] = (
    ("24h", 86400, 43200, 172800),
    ("7d", 7 * 86400, 5 * 86400, 10 * 86400),
    ("14d", 14 * 86400, 11 * 86400, 18 * 86400),
    ("30d", 30 * 86400, 25 * 86400, 36 * 86400),
)


def hash_player_key(player_key: str) -> str:
    """Return a stable, opaque 16-hex identifier without exposing raw SteamIDs or names."""
    if not player_key:
        raise ValueError("Cannot hash empty player_key")
    return hashlib.sha256(f"jvb-hist-v1:{player_key}".encode("utf-8")).hexdigest()[:16]


def _num_or_none(val: Any, ndigits: int | None = None) -> int | float | None:
    if val is None:
        return None
    f = float(val)
    if not math.isfinite(f):
        raise ValueError(f"Non-finite value in player history snapshot: {val!r}")
    if ndigits is None:
        return int(round(f))
    return round(f, ndigits)


def empty_history() -> dict[str, Any]:
    return {"v": SCHEMA_VERSION, "latest": None, "prev": None, "daily": []}


def _validate_snapshot(snap: Any, label: str) -> dict[str, Any]:
    if not isinstance(snap, dict):
        raise ValueError(f"Invalid snapshot ({label}): expected dict")
    ts = snap.get("ts")
    day = snap.get("day")
    sig = snap.get("sig")
    players = snap.get("p")
    if not isinstance(ts, int) or isinstance(ts, bool) or ts <= 0:
        raise ValueError(f"Invalid snapshot ts ({label}): {ts!r}")
    if not isinstance(day, str) or len(day) != 10:
        raise ValueError(f"Invalid snapshot day ({label}): {day!r}")
    if not isinstance(sig, str) or not sig:
        raise ValueError(f"Invalid snapshot sig ({label}): {sig!r}")
    if not isinstance(players, dict):
        raise ValueError(f"Invalid snapshot players map ({label})")
    isfinite = math.isfinite
    for hk, row in players.items():
        if type(hk) is not str or type(row) is not list:
            raise ValueError(f"Invalid snapshot row ({label}, {hk!r}): {row!r}")
        rlen = len(row)
        if rlen != 6 and rlen != 11:
            raise ValueError(f"Invalid snapshot row ({label}, {hk!r}): {row!r}")
        for x in row:
            if x is None:
                continue
            tx = type(x)
            if tx is int:
                continue
            if tx is float:
                if isfinite(x):
                    continue
            raise ValueError(f"Invalid numeric entry ({label}, {hk!r}): {x!r}")
    return snap


def load_history(path: pathlib.Path | None) -> dict[str, Any]:
    """Load and validate an existing player_history.json.gz, or return an empty history if missing."""
    if path is None or not path.exists():
        return empty_history()
    with gzip.open(path, "rb") as fh:
        raw = fh.read(MAX_HISTORY_DECOMP_BYTES + 1)
    if len(raw) > MAX_HISTORY_DECOMP_BYTES:
        raise ValueError(f"History file exceeds decompression limit ({MAX_HISTORY_DECOMP_BYTES} bytes): {path}")
    doc = json.loads(raw)
    if not isinstance(doc, dict) or doc.get("v") != SCHEMA_VERSION:
        raise ValueError(f"Unsupported player history schema in {path}: {doc.get('v') if isinstance(doc, dict) else type(doc)}")
    latest = _validate_snapshot(doc["latest"], "latest") if doc.get("latest") is not None else None
    prev = _validate_snapshot(doc["prev"], "prev") if doc.get("prev") is not None else None
    raw_daily = doc.get("daily")
    if not isinstance(raw_daily, list):
        raise ValueError(f"Invalid daily list in {path}")
    daily = [_validate_snapshot(s, f"daily[{i}]") for i, s in enumerate(raw_daily)]
    daily.sort(key=lambda s: (s["day"], s["ts"]))
    return {"v": SCHEMA_VERSION, "latest": latest, "prev": prev, "daily": daily[-MAX_DAILY_SNAPSHOTS:]}


def save_history(path: pathlib.Path, doc: dict[str, Any]) -> bytes:
    """Atomically write compact gzipped player history JSON and return the compressed bytes."""
    payload = json.dumps(doc, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    compressed = gzip.compress(payload, compresslevel=6, mtime=0)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.tmp"
    tmp.write_bytes(compressed)
    tmp.replace(path)
    return compressed


def build_snapshot(
    mmr_objs: list[dict[str, Any]],
    pbp_rows: list[dict[str, Any]],
    *,
    mmr_matches_n: int,
    pbp_rallies_n: int,
    now_utc: dt.datetime | None = None,
) -> tuple[dict[str, Any], dict[int, str], dict[int, str]]:
    """Build an opaque-keyed player snapshot plus index->hash lookup maps."""
    now = now_utc if now_utc is not None else dt.datetime.now(dt.timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=dt.timezone.utc)
    ts = int(now.timestamp())
    day = now.strftime("%Y-%m-%d")

    mmr_hashes: dict[int, str] = {}
    pbp_by_hk: dict[str, tuple[float, float, int, float, int | None]] = {}
    pbp_hashes: dict[int, str] = {}
    qual_rank = 0
    for pi, r in enumerate(pbp_rows):
        hk = hash_player_key(r["key"])
        pbp_hashes[pi] = hk
        pr: int | None = None
        if r.get("is_qual"):
            qual_rank += 1
            pr = qual_rank
        pbp_by_hk[hk] = (
            float(_num_or_none(r.get("vpm"), 2) or 0.0),
            float(_num_or_none(r.get("v_eff"), 2) or 0.0),
            int(_num_or_none(r.get("rallies")) or 0),
            float(_num_or_none(r.get("rapm"), 2) or 0.0),
            pr,
        )

    players_map: dict[str, list[Any]] = {}
    for mi, r in enumerate(mmr_objs):
        hk = hash_player_key(r["key"])
        mmr_hashes[mi] = hk
        base = [
            mi + 1,
            _num_or_none(r.get("bt_mmr"), 1),
            _num_or_none(r.get("elo_mmr"), 1),
            _num_or_none(r.get("gp")),
            _num_or_none(r.get("w")),
            _num_or_none(r.get("l")),
        ]
        if hk in pbp_by_hk:
            players_map[hk] = [*base, *pbp_by_hk[hk]]
        else:
            players_map[hk] = base

    for hk, pvals in pbp_by_hk.items():
        if hk not in players_map:
            players_map[hk] = [None, None, None, None, None, None, *pvals]

    sig_parts = [f"{mmr_matches_n}|{pbp_rallies_n}|"]
    dumps = json.dumps
    for hk in sorted(players_map):
        sig_parts.append(f"{hk}:{dumps(players_map[hk], separators=(',', ':'), allow_nan=False)};")
    sig = hashlib.sha256("".join(sig_parts).encode("ascii")).hexdigest()[:16]

    snap = {"ts": ts, "day": day, "sig": sig, "p": players_map}
    return snap, mmr_hashes, pbp_hashes


def update_history(history: dict[str, Any], cur_snap: dict[str, Any]) -> dict[str, Any]:
    """Rotate latest/prev and daily UTC snapshots only when dataset content actually changes."""
    latest = history.get("latest")
    prev = history.get("prev")
    daily_by_day: dict[str, dict[str, Any]] = {s["day"]: s for s in (history.get("daily") or [])}

    if latest is None:
        latest = cur_snap
        prev = None
    elif latest["sig"] != cur_snap["sig"]:
        prev = latest
        latest = cur_snap

    existing_day = daily_by_day.get(cur_snap["day"])
    if existing_day is None or existing_day["sig"] != cur_snap["sig"]:
        daily_by_day[cur_snap["day"]] = cur_snap

    daily_sorted = sorted(daily_by_day.values(), key=lambda s: (s["day"], s["ts"]))
    if len(daily_sorted) > MAX_DAILY_SNAPSHOTS:
        daily_sorted = daily_sorted[-MAX_DAILY_SNAPSHOTS:]

    return {"v": SCHEMA_VERSION, "latest": latest, "prev": prev, "daily": daily_sorted}


def _pick_window_snapshots(history: dict[str, Any], now_ts: int) -> dict[str, dict[str, Any]]:
    candidates: list[dict[str, Any]] = list(history.get("daily") or [])
    prev = history.get("prev")
    if prev is not None:
        candidates.append(prev)
    out: dict[str, dict[str, Any]] = {}
    if prev is not None:
        out["prev"] = prev
    for label, target_age, min_age, max_age in WINDOWS:
        best: dict[str, Any] | None = None
        best_dist = 10**18
        for snap in candidates:
            age = now_ts - snap["ts"]
            if age < min_age or age > max_age:
                continue
            dist = abs(age - target_age)
            if dist < best_dist:
                best_dist = dist
                best = snap
        if best is not None:
            out[label] = best
    return out


def _export_player_entry(
    hk: str,
    now_ts: int,
    window_snaps: dict[str, dict[str, Any]],
    daily_snaps: list[dict[str, Any]],
) -> dict[str, Any]:
    deltas: dict[str, list[Any]] = {}
    for label, snap in window_snaps.items():
        row = snap["p"].get(hk)
        if row is not None:
            deltas[label] = [snap["ts"], *row]
    series: list[list[Any]] = []
    for snap in daily_snaps:
        row = snap["p"].get(hk)
        if row is None:
            continue
        vpm = row[6] if len(row) == 11 else None
        series.append([snap["ts"], row[0], row[1], vpm, row[3]])
    return {"t": now_ts, "d": deltas, "s": series}


def update_and_export(
    mmr_objs: list[dict[str, Any]],
    pbp_rows: list[dict[str, Any]],
    *,
    mmr_matches_n: int,
    pbp_rallies_n: int,
    history_in: pathlib.Path | None = None,
    history_out: pathlib.Path | None = None,
    now_utc: dt.datetime | None = None,
) -> tuple[dict[int, dict[str, Any]], dict[int, dict[str, Any]], dict[str, Any]]:
    """Update history from current build outputs and produce per-player export payloads."""
    existing = load_history(history_in)
    cur_snap, mmr_hashes, pbp_hashes = build_snapshot(
        mmr_objs,
        pbp_rows,
        mmr_matches_n=mmr_matches_n,
        pbp_rallies_n=pbp_rallies_n,
        now_utc=now_utc,
    )
    updated = update_history(existing, cur_snap)
    if history_out is not None:
        unchanged = (
            history_in is not None
            and history_in.is_file()
            and (existing.get("latest") or {}).get("sig") == (updated.get("latest") or {}).get("sig")
            and (existing.get("prev") or {}).get("sig") == (updated.get("prev") or {}).get("sig")
            and [(s["day"], s["sig"]) for s in existing.get("daily") or []]
            == [(s["day"], s["sig"]) for s in updated.get("daily") or []]
        )
        if unchanged:
            if history_in.resolve() != history_out.resolve():
                import shutil
                history_out.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(history_in, history_out)
        else:
            save_history(history_out, updated)

    now_ts = int(cur_snap["ts"])
    window_snaps = _pick_window_snapshots(updated, now_ts)
    daily_tail = updated["daily"][-MAX_EXPORT_DAILY_POINTS:]

    mmr_hist: dict[int, dict[str, Any]] = {}
    for mi, hk in mmr_hashes.items():
        mmr_hist[mi] = _export_player_entry(hk, now_ts, window_snaps, daily_tail)

    pbp_only_hist: dict[int, dict[str, Any]] = {}
    mmr_hk_set = set(mmr_hashes.values())
    for pi, hk in pbp_hashes.items():
        if hk not in mmr_hk_set:
            pbp_only_hist[pi] = _export_player_entry(hk, now_ts, window_snaps, daily_tail)

    meta = {
        "history_days": len(updated["daily"]),
        "history_has_prev": updated["prev"] is not None,
        "history_windows": [lbl for lbl in ("prev", "24h", "7d", "14d", "30d") if lbl in window_snaps],
    }
    return mmr_hist, pbp_only_hist, meta


def pull_from_r2(
    client: Any,
    corpus_keys: dict[str, int],
    out_dir: pathlib.Path,
    pending_doc: dict[str, Any],
) -> bool:
    """Download corpus/player_history.json.gz into out_dir if present in R2."""
    hist_path = out_dir / HISTORY_FILENAME
    if HISTORY_R2_KEY not in corpus_keys:
        hist_path.unlink(missing_ok=True)
        pending_doc["history_exists"] = False
        pending_doc.pop("history_etag", None)
        return False
    raw, etag = client.get_bytes_with_etag(HISTORY_R2_KEY)
    hist_path.write_bytes(raw)
    pending_doc["history_exists"] = True
    if etag is not None:
        pending_doc["history_etag"] = etag
    return True


def push_to_r2(
    client: Any,
    staging_dir: pathlib.Path,
    pending_doc: dict[str, Any],
) -> bool:
    """Upload staging_dir/player_history.new.json.gz to R2 with CAS protection when present."""
    new_path = staging_dir / HISTORY_NEW_FILENAME
    if not new_path.is_file():
        return False
    payload = new_path.read_bytes()
    prev_path = staging_dir / HISTORY_FILENAME
    if pending_doc.get("history_exists") and prev_path.is_file() and prev_path.read_bytes() == payload:
        return False
    put_kwargs: dict[str, Any] = {}
    if pending_doc.get("history_exists") and pending_doc.get("history_etag"):
        put_kwargs["if_match"] = pending_doc["history_etag"]
    elif not pending_doc.get("history_exists"):
        put_kwargs["if_none_match"] = "*"
    client.put_bytes(HISTORY_R2_KEY, payload, "application/gzip", **put_kwargs)
    return True
