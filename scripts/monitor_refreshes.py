"""Monitor live jvb-stats site refreshes and report dataset, match, player, and role diffs."""

from __future__ import annotations

import argparse
from collections import Counter
import datetime as dt
import hashlib
import json
import os
import pathlib
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any
from xml.sax.saxutils import escape as xml_escape

SITE_URL = "https://orangew-2.github.io/jvb-stats/"
ACTIONS_RUNS_URL = "https://api.github.com/repos/OrangeW-2/jvb-stats/actions/workflows/rebuild.yml/runs?per_page=5"
ROOT_DIR = pathlib.Path(__file__).resolve().parent.parent
DEFAULT_STATE_PATH = ROOT_DIR / ".cache" / "refresh_state.json"
DEFAULT_LOG_PATH = ROOT_DIR / ".cache" / "refresh_history.log"
DEFAULT_FOCUS_PLAYER = "OrangeW"
DEFAULT_INTERVAL_SEC = 120
MAX_NEW_MATCHES_SHOWN = 15
MAX_MOVERS_SHOWN = 12
TOP_RANK_WATCH = 15
SIGNIFICANT_BT_DRIFT = 5.0
MAX_HTTP_BYTES = 50 * 1024 * 1024
PS_TOAST_APP_ID = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"

META_COUNT_FIELDS = (
    ("mmr_matches", "MMR matches"),
    ("mmr_players", "MMR players"),
    ("box_matches", "Box matches"),
    ("pbp_rallies", "PBP rallies"),
    ("pbp_sessions", "PBP sessions"),
    ("pbp_contacts", "PBP contacts"),
    ("pbp_qualified", "PBP qualified"),
)

# (key, label, eff_label, path_tuple, qual_idx, rallies_idx, n_idx, sum_idx, prior_m)
ROLE_SPECS: tuple[tuple[str, str, str, tuple[str, str], int, int, int, int, int], ...] = (
    ("spikers", "Spiker", "A-Eff", ("roles", "spikers"), 4, 5, 6, 9, 40),
    ("setters", "Setter", "S-Eff", ("roles", "setters"), 4, 5, 6, 8, 40),
    ("liberos", "Libero", "L-Eff", ("roles", "liberos"), 4, 5, 6, 9, 40),
    ("servers", "Server", "SP-Eff", ("specialists", "servers"), 3, 4, 5, 8, 40),
    ("blockers", "Blocker", "Blk-Eff", ("specialists", "blockers"), 3, 4, 5, 9, 25),
)


def _make_unique_keys(rows: list[list[Any]]) -> list[str]:
    counts: Counter[tuple[str, str]] = Counter()
    keys: list[str] = []
    for row in rows:
        base = (str(row[0]), str(row[1]))
        counts[base] += 1
        suffix = f"#{counts[base]}" if counts[base] > 1 else ""
        keys.append(f"{base[0]}::{base[1]}{suffix}")
    return keys


def _read_http_limited(resp: Any, url: str) -> bytes:
    raw = resp.read(MAX_HTTP_BYTES + 1)
    if len(raw) > MAX_HTTP_BYTES:
        raise ValueError(f"HTTP response exceeded {MAX_HTTP_BYTES} bytes from {url}")
    return raw


def _parse_site_data(html: str) -> dict[str, Any] | None:
    match = re.search(r"const (?:INLINE_)?SITE_DATA = (\{.*?\});\s*\n", html, re.S)
    if match:
        data = json.loads(match.group(1))
        if not isinstance(data, dict) or not isinstance(data.get("meta"), dict):
            raise ValueError("Parsed SITE_DATA payload is missing expected meta object")
        return data
    if re.search(r"const (?:INLINE_)?SITE_DATA = null;\s*\n", html) or re.search(
        r'<meta\s+name=["\']jvb-data-ver["\']|<script[^>]+src=["\']assets/app\.[^"\']+\.js', html, re.I
    ):
        return None
    raise ValueError("Could not locate embedded SITE_DATA JSON payload in HTML")


def _fetch_split_site_data(source: str, html: str, timeout_s: int = 20) -> dict[str, Any]:
    """Load data/summary.json and data/matches_index.json for Gold split-mode builds."""
    ver_m = re.search(r'<meta[^>]+name=["\']jvb-data-ver["\'][^>]+content=["\']([^"\']*)["\']', html, re.I)
    if not ver_m:
        ver_m = re.search(r'const DATA_VER = "([^"]*)";', html)
    qs = f"?v={urllib.parse.quote(ver_m.group(1))}" if (ver_m and ver_m.group(1)) else ""
    if re.match(r"^https?://", source, re.I):
        base = source if source.endswith("/") or "." in source.rsplit("/", 1)[-1] else source + "/"
        hdrs = {"User-Agent": "jvb-stats-refresh-monitor/1.0", "Cache-Control": "no-cache", "Pragma": "no-cache"}
        def _get_json(rel: str) -> Any:
            url = urllib.parse.urljoin(base, rel + qs)
            with urllib.request.urlopen(urllib.request.Request(url, headers=hdrs, method="GET"), timeout=timeout_s) as resp:
                return json.loads(_read_http_limited(resp, url).decode("utf-8"))
        summary, m_idx = _get_json("data/summary.json"), _get_json("data/matches_index.json")
    else:
        data_dir = pathlib.Path(source).parent / "data"
        summary = json.loads((data_dir / "summary.json").read_text(encoding="utf-8"))
        m_idx = json.loads((data_dir / "matches_index.json").read_text(encoding="utf-8"))
    if not isinstance(summary, dict) or not isinstance(summary.get("meta"), dict):
        raise ValueError(f"Split summary.json from {source} is missing expected meta object")
    if not isinstance(m_idx, dict) or not isinstance(m_idx.get("matches"), list):
        raise ValueError(f"Split matches_index.json from {source} is missing expected matches list")
    summary["matches"] = m_idx["matches"]
    return summary


def extract_snapshot(html: str, http_meta: dict[str, Any] | None = None, source: str | None = None) -> dict[str, Any]:
    """Extract a normalized snapshot of SITE_DATA from inline or Gold split-mode site HTML."""
    data = _parse_site_data(html)
    if data is None:
        src = source or (http_meta.get("url") or http_meta.get("source") if http_meta else None)
        if not src:
            raise ValueError("Gold split HTML requires source URL or file path to fetch data/summary.json")
        data = _fetch_split_site_data(str(src), html)
    meta = dict(data["meta"])

    raw_mmr = data.get("mmr_players") or []
    mmr_keys = _make_unique_keys(raw_mmr)
    mmr_players = [
        {"key": k, "name": str(r[0]), "sid4": str(r[1]), "rank": i + 1, "bt_mmr": float(r[2]), "elo_mmr": float(r[3]), "gp": int(r[4]), "w": int(r[5]), "l": int(r[6])}
        for i, (k, r) in enumerate(zip(mmr_keys, raw_mmr))
    ]
    resolve_team = lambda idxs: ["[CPU]" if i < 0 else mmr_keys[i] for i in idxs]
    matches = [
        [str(m[0]), str(m[1]), str(m[2]), int(m[3]), int(m[4]), int(m[5]), resolve_team(m[6]), resolve_team(m[7])]
        for m in (data.get("matches") or [])
    ]

    raw_pbp = data.get("pbp_players") or []
    pbp_keys = _make_unique_keys(raw_pbp)
    qual_order = sorted((i for i, r in enumerate(raw_pbp) if int(r[3]) != 4), key=lambda i: (-float(raw_pbp[i][4]), i))
    pbp_rank_by_idx = {i: rank for rank, i in enumerate(qual_order, start=1)}
    pbp_players = [
        {"key": k, "name": str(r[0]), "sid4": str(r[1]), "qualified": int(r[3]) != 4, "rank": pbp_rank_by_idx.get(i),
         "vpm": float(r[4]), "v_eff": float(r[7]), "rapm": float(r[17]), "v_war": float(r[20]), "rallies": int(r[22]), "touches": int(r[23])}
        for i, (k, r) in enumerate(zip(pbp_keys, raw_pbp))
    ]

    roles: dict[str, list[dict[str, Any]]] = {}
    for role_key, _lbl, _eff_lbl, (sec_name, sub_name), q_idx, r_idx, n_idx, sum_idx, prior_m in ROLE_SPECS:
        sec_obj = data.get(sec_name)
        raw_rows = (sec_obj.get(sub_name) if isinstance(sec_obj, dict) else None) or []
        out_rows = [
            {"key": k, "name": str(r[0]), "sid4": str(r[1]), "qualified": int(r[q_idx]) == 1,
             "rallies": int(r[r_idx]), "n": int(r[n_idx]), "eff": round((100.0 * float(r[sum_idx])) / (int(r[n_idx]) + prior_m), 2)}
            for k, r in zip(_make_unique_keys(raw_rows), raw_rows)
        ]
        out_rows.sort(key=lambda r: (-int(r["qualified"]), -r["eff"], -r["n"], r["name"].lower()))
        q_rank = 0
        for item in out_rows:
            q_rank += int(item["qualified"])
            item["rank"] = q_rank if item["qualified"] else None
        roles[role_key] = out_rows

    html_hash = hashlib.sha256(html.encode("utf-8")).hexdigest()
    return {
        "schema_version": 1,
        "captured_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "http": dict(http_meta or {"html_sha256": html_hash}),
        "meta": meta, "mmr_players": mmr_players, "matches": matches, "pbp_players": pbp_players, "roles": roles,
    }


def fetch_html_source(source: str, prev_http: dict[str, Any] | None = None, timeout_s: int = 20) -> tuple[str, str | None, dict[str, Any]]:
    """Fetch HTML from a URL (conditional GET when prev_http is provided) or read a local file."""
    if not re.match(r"^https?://", source, re.I):
        path = pathlib.Path(source)
        html = path.read_text(encoding="utf-8")
        sha = hashlib.sha256(html.encode("utf-8")).hexdigest()
        return "ok", html, {"source": str(path), "html_sha256": sha}

    headers = {
        "User-Agent": "jvb-stats-refresh-monitor/1.0",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
    }
    if prev_http:
        if prev_http.get("etag"):
            headers["If-None-Match"] = str(prev_http["etag"])
        if prev_http.get("last_modified"):
            headers["If-Modified-Since"] = str(prev_http["last_modified"])

    req = urllib.request.Request(source, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            raw = _read_http_limited(resp, source)
            html = raw.decode("utf-8")
            http_meta = {
                "url": source,
                "etag": resp.headers.get("ETag"),
                "last_modified": resp.headers.get("Last-Modified"),
                "content_length": len(raw),
                "html_sha256": hashlib.sha256(raw).hexdigest(),
            }
            return "ok", html, http_meta
    except urllib.error.HTTPError as exc:
        if exc.code == 304:
            return "not_modified", None, dict(prev_http or {"url": source})
        detail = exc.read().decode("utf-8", errors="replace")[:300]
        raise RuntimeError(f"HTTP {exc.code} fetching {source}: {detail}") from exc


def fetch_latest_actions_run(url: str = ACTIONS_RUNS_URL, timeout_s: int = 10) -> dict[str, Any]:
    """Query the latest rebuild.yml GitHub Actions run when a refresh is detected."""
    headers = {"User-Agent": "jvb-stats-refresh-monitor/1.0", "Accept": "application/vnd.github+json"}
    gh_token = os.environ.get("GITHUB_TOKEN", "").strip()
    if gh_token:
        headers["Authorization"] = f"Bearer {gh_token}"
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            payload = json.loads(_read_http_limited(resp, url).decode("utf-8"))
        runs = payload.get("workflow_runs") or []
        completed = next((r for r in runs if r.get("status") == "completed" and r.get("conclusion") == "success"), None)
        active = runs[0] if runs and runs[0].get("status") in ("in_progress", "queued") else None
        pick = completed or (runs[0] if runs else None)
        if not pick:
            return {"ok": False, "error": "No workflow runs returned"}
        res: dict[str, Any] = {
            "ok": True,
            "run": {
                "id": pick.get("id"),
                "event": pick.get("event"),
                "status": pick.get("status"),
                "conclusion": pick.get("conclusion"),
                "created_at": pick.get("created_at"),
                "updated_at": pick.get("updated_at"),
                "html_url": pick.get("html_url"),
            },
        }
        if active and active.get("id") != pick.get("id"):
            res["active_run"] = {
                "id": active.get("id"),
                "event": active.get("event"),
                "status": active.get("status"),
                "created_at": active.get("created_at"),
                "html_url": active.get("html_url"),
            }
        return res
    except urllib.error.HTTPError as exc:
        return {"ok": False, "error": f"GitHub API HTTP {exc.code}"}
    except Exception as exc:
        return {"ok": False, "error": f"GitHub API error: {exc}"}


def _display_from_key(key: str) -> str:
    if key == "[CPU]":
        return "[CPU]"
    return key.split("::", 1)[0]


def _match_signature(match_row: list[Any]) -> tuple[Any, ...]:
    ts, mode, stage, sa, sb, w_a, team_a, team_b = match_row
    return (ts, mode, stage, sa, sb, w_a, tuple(sorted(team_a)), tuple(sorted(team_b)))


def _pair_rows(
    prev_rows: list[dict[str, Any]],
    curr_rows: list[dict[str, Any]],
) -> tuple[list[tuple[dict[str, Any], dict[str, Any], bool]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Match rows across snapshots by exact key, then unique sid4 (catching player renames)."""
    prev_by_key = {r["key"]: r for r in prev_rows}
    curr_by_key = {r["key"]: r for r in curr_rows}

    matched: list[tuple[dict[str, Any], dict[str, Any], bool]] = []
    unmatched_prev: list[dict[str, Any]] = []
    unmatched_curr: list[dict[str, Any]] = []

    for r in curr_rows:
        if r["key"] in prev_by_key:
            matched.append((prev_by_key[r["key"]], r, False))
        else:
            unmatched_curr.append(r)
    for r in prev_rows:
        if r["key"] not in curr_by_key:
            unmatched_prev.append(r)

    prev_sid_counts = Counter(r["sid4"] for r in unmatched_prev if str(r["sid4"]).startswith("…"))
    curr_sid_counts = Counter(r["sid4"] for r in unmatched_curr if str(r["sid4"]).startswith("…"))
    prev_by_sid = {r["sid4"]: r for r in unmatched_prev if prev_sid_counts[r["sid4"]] == 1}
    curr_by_sid = {r["sid4"]: r for r in unmatched_curr if curr_sid_counts[r["sid4"]] == 1}

    paired_prev_keys: set[str] = set()
    paired_curr_keys: set[str] = set()
    for sid4, cr in curr_by_sid.items():
        pr = prev_by_sid.get(sid4)
        if pr is not None:
            matched.append((pr, cr, True))
            paired_prev_keys.add(pr["key"])
            paired_curr_keys.add(cr["key"])

    added = [r for r in unmatched_curr if r["key"] not in paired_curr_keys]
    removed = [r for r in unmatched_prev if r["key"] not in paired_prev_keys]
    return matched, added, removed


def _diff_matches(prev_snap: dict[str, Any], curr_snap: dict[str, Any]) -> tuple[list[dict[str, Any]], int]:
    prev_counts = Counter(_match_signature(m) for m in prev_snap.get("matches") or [])
    curr_counts = Counter(_match_signature(m) for m in curr_snap.get("matches") or [])
    added_sig_counts = curr_counts - prev_counts
    removed_sig_counts = prev_counts - curr_counts

    added_matches: list[dict[str, Any]] = []
    seen_add: Counter[tuple[Any, ...]] = Counter()
    for m in curr_snap.get("matches") or []:
        sig = _match_signature(m)
        if seen_add[sig] < added_sig_counts[sig]:
            seen_add[sig] += 1
            added_matches.append({
                "ts": m[0],
                "mode": m[1],
                "stage": m[2],
                "sa": m[3],
                "sb": m[4],
                "wA": m[5],
                "team_a": [_display_from_key(k) for k in m[6]],
                "team_b": [_display_from_key(k) for k in m[7]],
            })
    added_matches.sort(key=lambda x: (x["ts"], x["mode"], x["stage"]))
    return added_matches, sum(removed_sig_counts.values())


def _diff_mmr(
    matched: list[tuple[dict[str, Any], dict[str, Any], bool]],
    added: list[dict[str, Any]],
) -> dict[str, Any]:
    added_sorted = sorted(added, key=lambda r: (-r["gp"], -r["bt_mmr"], r["name"].lower()))
    renamed = [
        {"old_name": pr["name"], "new_name": cr["name"], "sid4": cr["sid4"]}
        for pr, cr, is_renamed in matched
        if is_renamed
    ]
    active_movers: list[dict[str, Any]] = []
    top_rank_shifts: list[dict[str, Any]] = []
    for pr, cr, _ in matched:
        gp_d = cr["gp"] - pr["gp"]
        w_d = cr["w"] - pr["w"]
        l_d = cr["l"] - pr["l"]
        bt_d = round(cr["bt_mmr"] - pr["bt_mmr"], 1)
        elo_d = round(cr["elo_mmr"] - pr["elo_mmr"], 1)
        rank_d = pr["rank"] - cr["rank"]
        if gp_d != 0 or w_d != 0 or l_d != 0:
            active_movers.append({
                "name": cr["name"],
                "sid4": cr["sid4"],
                "gp": cr["gp"],
                "gp_d": gp_d,
                "w": cr["w"],
                "w_d": w_d,
                "l": cr["l"],
                "l_d": l_d,
                "bt_mmr": cr["bt_mmr"],
                "bt_d": bt_d,
                "elo_mmr": cr["elo_mmr"],
                "elo_d": elo_d,
                "old_rank": pr["rank"],
                "new_rank": cr["rank"],
                "rank_d": rank_d,
            })
        elif (cr["rank"] <= TOP_RANK_WATCH or pr["rank"] <= TOP_RANK_WATCH) and (
            rank_d != 0 or abs(bt_d) >= SIGNIFICANT_BT_DRIFT
        ):
            top_rank_shifts.append({
                "name": cr["name"],
                "old_rank": pr["rank"],
                "new_rank": cr["rank"],
                "bt_mmr": cr["bt_mmr"],
                "bt_d": bt_d,
            })
    active_movers.sort(key=lambda x: (-abs(x["gp_d"]), -abs(x["bt_d"]), x["new_rank"]))
    top_rank_shifts.sort(key=lambda x: x["new_rank"])
    return {
        "renamed": renamed,
        "added": added_sorted,
        "active_movers": active_movers,
        "top_rank_shifts": top_rank_shifts,
    }


def _diff_pbp(
    matched: list[tuple[dict[str, Any], dict[str, Any], bool]],
    added: list[dict[str, Any]],
) -> dict[str, Any]:
    newly_qual = sorted(
        (cr for pr, cr, _ in matched if (not pr["qualified"]) and cr["qualified"]),
        key=lambda r: (-r["vpm"], -r["rallies"]),
    )
    added_qual = sorted((r for r in added if r["qualified"]), key=lambda r: (-r["vpm"], -r["rallies"]))
    active_movers: list[dict[str, Any]] = []
    for pr, cr, _ in matched:
        r_d = cr["rallies"] - pr["rallies"]
        if r_d != 0:
            active_movers.append({
                "name": cr["name"],
                "sid4": cr["sid4"],
                "rallies": cr["rallies"],
                "rallies_d": r_d,
                "vpm": cr["vpm"],
                "vpm_d": round(cr["vpm"] - pr["vpm"], 2),
                "rapm": cr["rapm"],
                "rapm_d": round(cr["rapm"] - pr["rapm"], 2),
                "qualified": cr["qualified"],
                "old_rank": pr["rank"],
                "new_rank": cr["rank"],
            })
    active_movers.sort(key=lambda x: (-abs(x["rallies_d"]), -abs(x["vpm_d"]), x["name"].lower()))
    return {"newly_qualified": newly_qual + added_qual, "active_movers": active_movers}


def _diff_roles(prev_roles: dict[str, list[dict[str, Any]]], curr_roles: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    role_diffs: list[dict[str, Any]] = []
    for role_key, role_lbl, eff_lbl, *_rest in ROLE_SPECS:
        rmatched, radded, _ = _pair_rows(prev_roles.get(role_key) or [], curr_roles.get(role_key) or [])
        newly_qual = [cr for cr in radded if cr["qualified"]] + [
            cr for pr, cr, _ in rmatched if (not pr["qualified"]) and cr["qualified"]
        ]
        newly_qual.sort(key=lambda r: (-r["eff"], -r["n"]))
        movers: list[dict[str, Any]] = []
        for pr, cr, _ in rmatched:
            n_d = cr["n"] - pr["n"]
            r_d = cr["rallies"] - pr["rallies"]
            if n_d != 0 or r_d != 0:
                movers.append({
                    "name": cr["name"],
                    "n": cr["n"],
                    "n_d": n_d,
                    "rallies_d": r_d,
                    "eff": cr["eff"],
                    "eff_d": round(cr["eff"] - pr["eff"], 2),
                    "qualified": cr["qualified"],
                    "rank": cr["rank"],
                })
        movers.sort(key=lambda x: (-abs(x["n_d"]), -abs(x["rallies_d"]), -abs(x["eff_d"])))
        prev_top = next((r for r in (prev_roles.get(role_key) or []) if r["qualified"]), None)
        curr_top = next((r for r in (curr_roles.get(role_key) or []) if r["qualified"]), None)
        leader_changed = bool(curr_top and (not prev_top or prev_top["key"] != curr_top["key"]))
        if newly_qual or movers or leader_changed:
            role_diffs.append({
                "role_key": role_key,
                "label": role_lbl,
                "eff_label": eff_lbl,
                "newly_qualified": newly_qual,
                "movers": movers,
                "leader_change": (prev_top, curr_top) if leader_changed else None,
            })
    return role_diffs


def compute_diff(
    prev_snap: dict[str, Any],
    curr_snap: dict[str, Any],
    focus_player: str = DEFAULT_FOCUS_PLAYER,
    run_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute a structured diff between two snapshots."""
    pm = prev_snap["meta"]
    cm = curr_snap["meta"]
    prev_gen = str(pm.get("generated_utc") or "")
    curr_gen = str(cm.get("generated_utc") or "")
    stale_regression = bool(prev_gen and curr_gen and curr_gen < prev_gen)

    meta_deltas = {
        key: (int(pm.get(key) or 0), int(cm.get(key) or 0), int(cm.get(key) or 0) - int(pm.get(key) or 0))
        for key, _label in META_COUNT_FIELDS
    }
    added_matches, removed_matches_count = _diff_matches(prev_snap, curr_snap)
    mmr_matched, mmr_added, _ = _pair_rows(prev_snap.get("mmr_players") or [], curr_snap.get("mmr_players") or [])
    pbp_matched, pbp_added, _ = _pair_rows(prev_snap.get("pbp_players") or [], curr_snap.get("pbp_players") or [])
    prev_roles = prev_snap.get("roles") or {}
    curr_roles = curr_snap.get("roles") or {}

    mmr_diff = _diff_mmr(mmr_matched, mmr_added)
    pbp_diff = _diff_pbp(pbp_matched, pbp_added)
    role_diffs = _diff_roles(prev_roles, curr_roles)
    spotlight = _compute_focus_spotlight(
        focus_player, mmr_matched, mmr_added, pbp_matched, pbp_added, prev_roles, curr_roles
    )
    prev_ups = {(str(u.get("sid4") or u.get("name") or ""), str(u.get("at") or "")) for u in (pm.get("recent_uploads") or []) if isinstance(u, dict)}
    uploads = [
        {"name": str(u.get("name") or ""), "sid4": str(u.get("sid4") or ""), "at": str(u.get("at") or "")}
        for u in (cm.get("recent_uploads") or [])
        if "recent_uploads" in pm and isinstance(u, dict) and u.get("name") and (str(u.get("sid4") or u.get("name") or ""), str(u.get("at") or "")) not in prev_ups
    ]
    inferred_uploaders: list[dict[str, Any]] = []
    if not uploads and added_matches:
        appear: Counter[str] = Counter()
        for m in added_matches:
            for p in set(m["team_a"] + m["team_b"]):
                if p and p != "[CPU]":
                    appear[p] += 1
        n_m = len(added_matches)
        ranked = appear.most_common()
        if ranked and n_m >= 2:
            top_c = ranked[0][1]
            thresh = max(2, int((n_m * 3 + 3) // 4))
            if top_c >= thresh:
                inferred_uploaders = [{"name": nm, "matches": c, "total": n_m} for nm, c in ranked if c == top_c]

    has_data_change = (
        any(d != 0 for _, _, d in meta_deltas.values())
        or bool(added_matches)
        or removed_matches_count > 0
        or bool(mmr_diff["added"])
        or bool(mmr_diff["active_movers"])
        or bool(pbp_diff["active_movers"])
        or bool(role_diffs)
    )

    return {
        "prev_generated_utc": prev_gen,
        "curr_generated_utc": curr_gen,
        "prev_date_max": str(pm.get("date_max") or ""),
        "curr_date_max": str(cm.get("date_max") or ""),
        "stale_regression": stale_regression,
        "has_data_change": has_data_change,
        "meta_deltas": meta_deltas,
        "uploads": uploads,
        "inferred_uploaders": inferred_uploaders,
        "added_matches": added_matches,
        "removed_matches_count": removed_matches_count,
        "mmr": mmr_diff,
        "pbp": pbp_diff,
        "roles": role_diffs,
        "spotlight": spotlight,
        "focus_player": focus_player,
        "run_info": run_info,
    }


def _compute_focus_spotlight(
    focus_player: str,
    mmr_matched: list[tuple[dict[str, Any], dict[str, Any], bool]],
    mmr_added: list[dict[str, Any]],
    pbp_matched: list[tuple[dict[str, Any], dict[str, Any], bool]],
    pbp_added: list[dict[str, Any]],
    prev_roles: dict[str, list[dict[str, Any]]],
    curr_roles: dict[str, list[dict[str, Any]]],
) -> list[str]:
    target = focus_player.strip().lower()
    if not target:
        return []
    notes: list[str] = []

    for pr, cr, _ in mmr_matched:
        if cr["name"].lower() == target or pr["name"].lower() == target:
            gp_d = cr["gp"] - pr["gp"]
            bt_d = round(cr["bt_mmr"] - pr["bt_mmr"], 1)
            elo_d = round(cr["elo_mmr"] - pr["elo_mmr"], 1)
            if gp_d != 0 or abs(bt_d) >= 0.1 or abs(elo_d) >= 0.1 or pr["rank"] != cr["rank"]:
                notes.append(
                    f"MMR: #{cr['rank']} (was #{pr['rank']}), BT {cr['bt_mmr']:.1f} ({bt_d:+.1f}), "
                    f"Elo {cr['elo_mmr']:.1f} ({elo_d:+.1f}), {cr['w']}-{cr['l']} ({cr['gp']} GP, {gp_d:+d})"
                )
    for cr in mmr_added:
        if cr["name"].lower() == target:
            notes.append(f"MMR (new): #{cr['rank']}, BT {cr['bt_mmr']:.1f}, {cr['w']}-{cr['l']} ({cr['gp']} GP)")

    for pr, cr, _ in pbp_matched:
        if cr["name"].lower() == target or pr["name"].lower() == target:
            r_d = cr["rallies"] - pr["rallies"]
            vpm_d = round(cr["vpm"] - pr["vpm"], 2)
            rapm_d = round(cr["rapm"] - pr["rapm"], 2)
            if r_d != 0 or abs(vpm_d) >= 0.01 or abs(rapm_d) >= 0.01 or pr["rank"] != cr["rank"]:
                rk = f"#{cr['rank']}" if cr["rank"] else "unqual"
                notes.append(
                    f"PBP ({rk}): {cr['rallies']}R ({r_d:+d}), VPM {cr['vpm']:+.2f} ({vpm_d:+.2f}), "
                    f"RAPM {cr['rapm']:+.2f} ({rapm_d:+.2f})"
                )
    for cr in pbp_added:
        if cr["name"].lower() == target:
            notes.append(f"PBP (new): {cr['rallies']}R, VPM {cr['vpm']:+.2f}, RAPM {cr['rapm']:+.2f}")

    for role_key, role_lbl, eff_lbl, *_rest in ROLE_SPECS:
        rmatched, radded, _ = _pair_rows(prev_roles.get(role_key) or [], curr_roles.get(role_key) or [])
        for pr, cr, _ in rmatched:
            if cr["name"].lower() == target:
                n_d = cr["n"] - pr["n"]
                r_d = cr["rallies"] - pr["rallies"]
                eff_d = round(cr["eff"] - pr["eff"], 2)
                if n_d != 0 or r_d != 0 or abs(eff_d) >= 0.01:
                    rk = f"#{cr['rank']}" if cr["rank"] else "unqual"
                    notes.append(
                        f"{role_lbl} ({rk}): {eff_lbl} {cr['eff']:+.2f} ({eff_d:+.2f}), {cr['n']} acts ({n_d:+d}), {cr['rallies']}R ({r_d:+d})"
                    )
        for cr in radded:
            if cr["name"].lower() == target:
                notes.append(f"{role_lbl} (new): {eff_lbl} {cr['eff']:+.2f}, {cr['n']} acts, {cr['rallies']}R")

    return notes


def _signed(val: int) -> str:
    return f"+{val}" if val > 0 else str(val)


def format_report(
    diff: dict[str, Any],
    max_matches: int = MAX_NEW_MATCHES_SHOWN,
    max_movers: int = MAX_MOVERS_SHOWN,
) -> str:
    """Render a readable plain-text/markdown changelog from compute_diff output."""
    lines: list[str] = []
    lines.append(f"=== JVB Stats Refresh: {diff['prev_generated_utc']} -> {diff['curr_generated_utc']} ===")

    run_info = diff.get("run_info")
    if isinstance(run_info, dict):
        if run_info.get("ok") and isinstance(run_info.get("run"), dict):
            run = run_info["run"]
            lines.append(
                f"Build trigger: {run.get('event')} | status={run.get('conclusion') or run.get('status')} | "
                f"updated={run.get('updated_at')} | {run.get('html_url')}"
            )
            active = run_info.get("active_run")
            if isinstance(active, dict):
                lines.append(
                    f"Active workflow run: {active.get('event')} ({active.get('status')}) started {active.get('created_at')} | {active.get('html_url')}"
                )
        elif run_info.get("error"):
            lines.append(f"Build trigger lookup: {run_info['error']}")

    if diff.get("uploads"):
        up_bits = [
            f"{u['name']}" + (f" ({u['sid4']}, {u['at'].replace('T', ' ').replace('Z', ' UTC')})" if u.get("sid4") or u.get("at") else "")
            for u in diff["uploads"]
        ]
        lines.append("Uploaded by: " + ", ".join(up_bits))
    elif diff.get("inferred_uploaders"):
        inf_bits = [f"{u['name']} ({u['matches']}/{u['total']} new matches)" for u in diff["inferred_uploaders"]]
        lines.append("Uploaded by (inferred): " + ", ".join(inf_bits))

    summary_bits: list[str] = []
    for key, label in META_COUNT_FIELDS:
        ov, nv, delta = diff["meta_deltas"][key]
        if delta != 0 or key in ("mmr_matches", "mmr_players", "pbp_rallies"):
            summary_bits.append(f"{label}: {nv:,} ({_signed(delta)})" if delta != 0 else f"{label}: {nv:,} (+0)")
    lines.append("Corpus: " + " | ".join(summary_bits))
    if diff["curr_date_max"] != diff["prev_date_max"]:
        lines.append(f"Latest match date: {diff['prev_date_max']} -> {diff['curr_date_max']}")

    if not diff["has_data_change"]:
        lines.append("No match, player, or rally count changes (UI/code rebuild or duplicate-only refresh).")
        return "\n".join(lines)

    if diff["spotlight"]:
        lines.append("")
        lines.append(f"[{diff['focus_player']} Spotlight]")
        for item in diff["spotlight"]:
            lines.append(f"  - {item}")

    added_matches = diff["added_matches"]
    if added_matches or diff["removed_matches_count"]:
        lines.append("")
        mode_counts = Counter(m["mode"] for m in added_matches)
        mode_str = ", ".join(f"{cnt}x {md}" for md, cnt in sorted(mode_counts.items()))
        hdr = f"[New Matches: +{len(added_matches)}" + (f" ({mode_str})" if mode_str else "")
        if diff["removed_matches_count"]:
            hdr += f", -{diff['removed_matches_count']} removed/corrected"
        hdr += "]"
        lines.append(hdr)
        shown = added_matches[-max_matches:]
        if len(added_matches) > max_matches:
            lines.append(f"  (showing latest {max_matches} of {len(added_matches)})")
        for m in shown:
            win_tag = "A" if m["wA"] else "B"
            ta = ", ".join(m["team_a"])
            tb = ", ".join(m["team_b"])
            lines.append(
                f"  - {m['ts']} | {m['mode']} {m['stage']} | {m['sa']}-{m['sb']} (W:{win_tag}) | [{ta}] vs [{tb}]"
            )

    mmr = diff["mmr"]
    if mmr["renamed"] or mmr["added"] or mmr["active_movers"] or mmr["top_rank_shifts"]:
        lines.append("")
        lines.append("[MMR & Match Activity]")
        for rn in mmr["renamed"][:max_movers]:
            lines.append(f"  - Renamed: {rn['old_name']} -> {rn['new_name']} ({rn['sid4']})")
        if mmr["added"]:
            shown_new = mmr["added"][:max_movers]
            lines.append(f"  - New players (+{len(mmr['added'])}):")
            for r in shown_new:
                lines.append(f"      * {r['name']} ({r['sid4']}) #{r['rank']}: BT {r['bt_mmr']:.1f}, {r['w']}-{r['l']} ({r['gp']} GP)")
            if len(mmr["added"]) > max_movers:
                lines.append(f"      * ... +{len(mmr['added']) - max_movers} more new players")
        if mmr["active_movers"]:
            shown_mov = mmr["active_movers"][:max_movers]
            lines.append(f"  - Returning players with new matches ({len(mmr['active_movers'])}):")
            for mv in shown_mov:
                rk = f"#{mv['new_rank']}" if mv["old_rank"] == mv["new_rank"] else f"#{mv['old_rank']}->#{mv['new_rank']}"
                lines.append(
                    f"      * {mv['name']}: GP {mv['gp_d']:+d} ({mv['w']}-{mv['l']}), "
                    f"BT {mv['bt_mmr']:.1f} ({mv['bt_d']:+.1f}), {rk}"
                )
            if len(mmr["active_movers"]) > max_movers:
                lines.append(f"      * ... +{len(mmr['active_movers']) - max_movers} more active players")
        if mmr["top_rank_shifts"]:
            lines.append("  - Top-15 rank/rating shifts (no new GP):")
            for sh in mmr["top_rank_shifts"][:8]:
                lines.append(
                    f"      * {sh['name']}: #{sh['old_rank']}->#{sh['new_rank']}, BT {sh['bt_mmr']:.1f} ({sh['bt_d']:+.1f})"
                )

    pbp = diff["pbp"]
    if pbp["newly_qualified"] or pbp["active_movers"]:
        lines.append("")
        lines.append("[Play-by-Play Updates]")
        if pbp["newly_qualified"]:
            lines.append(f"  - Newly qualified (>=100R, {len(pbp['newly_qualified'])}):")
            for r in pbp["newly_qualified"][:max_movers]:
                rk = f"#{r['rank']}" if r["rank"] else ""
                lines.append(f"      * {r['name']} ({r['sid4']}) {rk}: VPM {r['vpm']:+.2f}, RAPM {r['rapm']:+.2f}, {r['rallies']}R")
        if pbp["active_movers"]:
            lines.append(f"  - Rally volume & VPM updates ({len(pbp['active_movers'])}):")
            for mv in pbp["active_movers"][:max_movers]:
                rk = f"#{mv['new_rank']}" if mv["new_rank"] else "unqual"
                lines.append(
                    f"      * {mv['name']} ({rk}): {mv['rallies']}R ({mv['rallies_d']:+d}), "
                    f"VPM {mv['vpm']:+.2f} ({mv['vpm_d']:+.2f}), RAPM {mv['rapm']:+.2f} ({mv['rapm_d']:+.2f})"
                )
            if len(pbp["active_movers"]) > max_movers:
                lines.append(f"      * ... +{len(pbp['active_movers']) - max_movers} more PBP players")

    if diff["roles"]:
        lines.append("")
        lines.append("[Role & Specialist Updates]")
        for rd in diff["roles"]:
            parts: list[str] = []
            if rd["leader_change"]:
                _prev_top, curr_top = rd["leader_change"]
                parts.append(f"New #1: {curr_top['name']} ({rd['eff_label']} {curr_top['eff']:+.2f})")
            if rd["newly_qualified"]:
                nq = ", ".join(f"{r['name']} ({r['eff']:+.2f})" for r in rd["newly_qualified"][:4])
                more = f" +{len(rd['newly_qualified']) - 4}" if len(rd["newly_qualified"]) > 4 else ""
                parts.append(f"Newly qual: {nq}{more}")
            if rd["movers"]:
                mv_str = ", ".join(
                    f"{m['name']} ({m['n_d']:+d} acts, {rd['eff_label']} {m['eff']:+.2f} [{m['eff_d']:+.2f}])"
                    for m in rd["movers"][:4]
                )
                more = f" +{len(rd['movers']) - 4}" if len(rd["movers"]) > 4 else ""
                parts.append(f"Movers: {mv_str}{more}")
            lines.append(f"  - {rd['label']}: " + " | ".join(parts))

    return "\n".join(lines)


def format_toast_summary(diff: dict[str, Any]) -> tuple[str, str]:
    """Return a concise (title, body) pair suitable for Windows Toast notifications."""
    ups = diff.get("uploads") or diff.get("inferred_uploaders") or []
    who = ", ".join(dict.fromkeys(u["name"] for u in ups))
    title = f"JVB Stats Refreshed ({who})" if who else "JVB Stats Refreshed"
    m_d = diff["meta_deltas"]["mmr_matches"][2]
    p_d = diff["meta_deltas"]["mmr_players"][2]
    r_d = diff["meta_deltas"]["pbp_rallies"][2]
    if not diff["has_data_change"]:
        return title, f"Rebuilt at {diff['curr_generated_utc']} (no count changes)"
    line1 = f"{m_d:+d} matches, {p_d:+d} players, {r_d:+d} rallies"
    if diff["spotlight"]:
        line2 = diff["spotlight"][0]
    elif diff["added_matches"]:
        last = diff["added_matches"][-1]
        line2 = f"Latest: {last['mode']} {last['stage']} ({last['sa']}-{last['sb']})"
    else:
        line2 = f"Updated {diff['curr_generated_utc']}"
    return title, f"{line1}\n{line2}"


def send_windows_toast(title: str, body: str) -> None:
    """Display a native Windows 10/11 desktop toast notification via PowerShell WinRT."""
    ps_script = (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null; "
        "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null; "
        "$xml = New-Object Windows.Data.Xml.Dom.XmlDocument; "
        "$xml.LoadXml($env:JVB_TOAST_XML); "
        "$toast = [Windows.UI.Notifications.ToastNotification]::new($xml); "
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($env:JVB_TOAST_APP_ID).Show($toast)"
    )
    body_lines = body.split("\n", 1)
    line1 = xml_escape(body_lines[0])
    line2 = xml_escape(body_lines[1]) if len(body_lines) > 1 else ""
    toast_xml = (
        "<toast><visual><binding template=\"ToastText02\">"
        f"<text id=\"1\">{xml_escape(title)}</text>"
        f"<text id=\"2\">{line1}{('&#10;' + line2) if line2 else ''}</text>"
        "</binding></visual></toast>"
    )
    env = dict(os.environ)
    env["JVB_TOAST_XML"] = toast_xml
    env["JVB_TOAST_APP_ID"] = PS_TOAST_APP_ID
    subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", ps_script],
        env=env,
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
    )


def send_discord_webhook(webhook_url: str, report: str) -> None:
    """Post a refresh changelog to a Discord webhook without triggering mentions."""
    safe_report = report.replace("```", "`` `")
    text = safe_report if len(safe_report) <= 1900 else safe_report[:1880] + "\n... (truncated)"
    payload = json.dumps({
        "content": f"```text\n{text}\n```",
        "allowed_mentions": {"parse": []},
    }).encode("utf-8")
    req = urllib.request.Request(
        webhook_url,
        data=payload,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "User-Agent": "jvb-stats-refresh-monitor/1.0",
        },
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        if resp.status >= 300:
            raise RuntimeError(f"Discord webhook returned HTTP {resp.status}")


def load_state(state_path: pathlib.Path) -> dict[str, Any] | None:
    if not state_path.exists():
        return None
    data = json.loads(state_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "meta" not in data:
        raise ValueError(f"Corrupt monitor state file: {state_path}")
    return data


def save_state(state_path: pathlib.Path, snapshot: dict[str, Any]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = state_path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp_path.replace(state_path)


def append_history(log_path: pathlib.Path, report: str) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(f"[REFRESH_LOG {stamp}]\n{report}\n\n")


def run_single_check(args: argparse.Namespace) -> bool:
    """Check the site once; returns True if a new refresh was detected and processed."""
    state_path: pathlib.Path = args.state
    log_path: pathlib.Path = args.log
    prev_snap = load_state(state_path)

    if prev_snap is None and args.seed_from:
        _, seed_html, seed_meta = fetch_html_source(args.seed_from)
        assert seed_html is not None
        prev_snap = extract_snapshot(seed_html, seed_meta)

    prev_http = prev_snap.get("http") if prev_snap else None
    status, html, http_meta = fetch_html_source(args.url, prev_http=None if args.force else prev_http)
    if status == "not_modified" or html is None:
        return False

    curr_snap = extract_snapshot(html, http_meta)
    if prev_snap is None:
        save_state(state_path, curr_snap)
        m = curr_snap["meta"]
        print(
            f"Initialized baseline at {m['generated_utc']}: "
            f"{m['mmr_matches']} matches, {m['mmr_players']} players, {m['pbp_rallies']} rallies."
        )
        return False

    prev_hash = (prev_snap.get("http") or {}).get("html_sha256")
    curr_hash = (curr_snap.get("http") or {}).get("html_sha256")
    if prev_hash == curr_hash and not args.force:
        return False

    run_info = None if args.no_actions else fetch_latest_actions_run()
    diff = compute_diff(prev_snap, curr_snap, focus_player=args.player, run_info=run_info)
    if diff["stale_regression"] and not args.force:
        print(
            f"WARN: Ignored older cached response ({diff['curr_generated_utc']} < {diff['prev_generated_utc']}).",
            file=sys.stderr,
        )
        return False

    report = format_report(diff, max_matches=args.max_matches, max_movers=args.max_movers)
    print(report)
    webhook = args.discord_webhook or os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    if webhook:
        send_discord_webhook(webhook, report)
    append_history(log_path, report)
    save_state(state_path, curr_snap)

    if args.notify:
        title, body = format_toast_summary(diff)
        send_windows_toast(title, body)
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description="Monitor jvb-stats live site refreshes and report detailed diffs.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Check once against saved state (default action).")
    mode.add_argument("--watch", action="store_true", help="Poll continuously for refreshes.")
    mode.add_argument("--compare", nargs=2, metavar=("OLD", "NEW"), help="Compare two HTML files or URLs directly.")
    mode.add_argument("--history", type=int, nargs="?", const=5, metavar="N", help="Show the last N logged refresh blocks.")
    mode.add_argument("--test-notify", action="store_true", help="Send a test Windows Toast (and Discord message if set).")

    parser.add_argument("--url", default=SITE_URL, help=f"Live site URL or HTML path (default: {SITE_URL}).")
    parser.add_argument("--state", type=pathlib.Path, default=DEFAULT_STATE_PATH, help="Snapshot state JSON path.")
    parser.add_argument("--log", type=pathlib.Path, default=DEFAULT_LOG_PATH, help="Refresh changelog history file.")
    parser.add_argument("--seed-from", default=None, help="Optional initial baseline HTML file/URL when no state exists yet.")
    parser.add_argument("--interval", type=int, default=DEFAULT_INTERVAL_SEC, help="Watch poll interval in seconds.")
    parser.add_argument("--player", default=DEFAULT_FOCUS_PLAYER, help="Player name to spotlight in change summaries.")
    parser.add_argument("--notify", action="store_true", help="Show a Windows desktop toast notification on refresh.")
    parser.add_argument("--discord-webhook", default="", help="Optional Discord webhook URL (or set DISCORD_WEBHOOK_URL).")
    parser.add_argument("--max-matches", type=int, default=MAX_NEW_MATCHES_SHOWN, help="Max new matches to list.")
    parser.add_argument("--max-movers", type=int, default=MAX_MOVERS_SHOWN, help="Max player movers to list per section.")
    parser.add_argument("--no-actions", action="store_true", help="Skip querying GitHub Actions API on detected refresh.")
    parser.add_argument("--force", action="store_true", help="Bypass ETag/hash skip checks.")
    args = parser.parse_args()

    if args.test_notify:
        send_windows_toast("JVB Stats Monitor Test", "Desktop refresh alerts are working.")
        print("Sent test Windows desktop toast.")
        webhook = args.discord_webhook or os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
        if webhook:
            send_discord_webhook(webhook, "JVB Stats Monitor test alert.")
            print("Sent test Discord webhook message.")
        return 0

    if args.history is not None:
        if not args.log.exists():
            print(f"No refresh history logged yet at {args.log}.")
            return 0
        raw_log = args.log.read_text(encoding="utf-8").strip()
        blocks = [b.strip() for b in re.split(r"(?=^\[REFRESH_LOG )", raw_log, flags=re.M) if b.strip()]
        print("\n\n".join(blocks[-args.history :]))
        return 0

    if args.compare:
        old_src, new_src = args.compare
        _, old_html, old_meta = fetch_html_source(old_src)
        _, new_html, new_meta = fetch_html_source(new_src)
        assert old_html is not None and new_html is not None
        diff = compute_diff(
            extract_snapshot(old_html, old_meta),
            extract_snapshot(new_html, new_meta),
            focus_player=args.player,
            run_info=None if args.no_actions else fetch_latest_actions_run(),
        )
        print(format_report(diff, max_matches=args.max_matches, max_movers=args.max_movers))
        return 0

    if args.watch:
        if args.interval < 15:
            raise ValueError("--interval must be at least 15 seconds")
        print(
            f"Watching {args.url} every {args.interval}s "
            f"(notify={'on' if args.notify else 'off'}, state={args.state.name})..."
        )
        while True:
            try:
                changed = run_single_check(args)
                if not changed:
                    stamp = dt.datetime.now(dt.timezone.utc).strftime("%H:%M:%S UTC")
                    print(f"[{stamp}] No refresh.", flush=True)
            except Exception as exc:
                stamp = dt.datetime.now(dt.timezone.utc).strftime("%H:%M:%S UTC")
                print(f"[{stamp}] ERROR checking refresh: {exc}", file=sys.stderr, flush=True)
            time.sleep(args.interval)

    changed = run_single_check(args)
    if not changed and args.state.exists():
        snap = load_state(args.state)
        gen = snap["meta"]["generated_utc"] if snap else "unknown"
        print(f"No refresh since {gen}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
