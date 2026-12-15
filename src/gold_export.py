"""Gold layer static site exporter (split bucketed JSON + standalone inline fallback)."""

from __future__ import annotations

import hashlib
import json
import math
import pathlib
import shutil
from typing import Any

ELO_START = 1500.0
ELO_K = 32.0
ELO_SCALE = 400.0

ASSET_FILES: tuple[tuple[str, str], ...] = (
    ("__APP_SIMPLE_CSS__", "app_simple.css"),
    ("__APP_CORE_JS__", "app_core.js"),
    ("__APP_ROLES_JS__", "app_roles.js"),
    ("__APP_EXTRA_JS__", "app_extra.js"),
    ("__APP_VIEWS_JS__", "app_views.js"),
    ("__APP_UPLOAD_JS__", "app_upload.js"),
    ("__APP_SIMPLE_JS__", "app_simple.js"),
    ("__APP_ABOUT_JS__", "app_about.js"),
    ("__APP_PLAYER_CARD_JS__", "app_player_card.js"),
)

SUMMARY_PASSTHROUGH_KEYS: tuple[str, ...] = (
    "pbp_players",
    "markov_kinds",
    "markov_states",
    "cv_bench",
    "bpm_weights",
    "reliability",
    "roles",
    "specialists",
)


def _dump_compact_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _escape_inline_json(obj: Any) -> str:
    return (
        _dump_compact_json(obj)
        .replace("<", r"\u003c")
        .replace(">", r"\u003e")
        .replace("&", r"\u0026")
        .replace("\u2028", r"\u2028")
        .replace("\u2029", r"\u2029")
    )


def _render_html(web_dir: pathlib.Path, site_data_literal: str, data_ver: str) -> str:
    tpl_path = web_dir / "template.html"
    out_html = tpl_path.read_text(encoding="utf-8")
    replacements: list[tuple[str, str]] = [
        ("__SITE_DATA_JSON__", site_data_literal),
        ("__DATA_VER__", data_ver),
    ]
    for ph, filename in ASSET_FILES:
        replacements.append((ph, (web_dir / filename).read_text(encoding="utf-8")))
    for ph, text in replacements:
        if ph not in out_html:
            raise RuntimeError(f"Missing {ph} placeholder in {tpl_path}")
        out_html = out_html.replace(ph, text, 1)
    return out_html


def _compute_data_ver(meta: dict[str, Any], matches: list[list[Any]], mmr_players: list[list[Any]]) -> str:
    last_ts = str(matches[-1][0]) if matches else ""
    sig = "|".join([
        str(meta.get("generated_utc", "")),
        str(len(matches)),
        str(len(mmr_players)),
        str(meta.get("pbp_rallies", 0)),
        str(meta.get("pbp_contacts", 0)),
        str(meta.get("box_matches", 0)),
        last_ts,
    ])
    return hashlib.sha256(sig.encode("utf-8")).hexdigest()[:10]


def _precompute_player_history(
    mmr_players: list[list[Any]],
    matches: list[list[Any]],
    match_grades: dict[str, list[list[Any]]],
) -> tuple[list[float], list[float], list[int], list[int], list[list[list[Any]]], list[dict[str, list[Any]]]]:
    """Replay chronological matches identically to web/app_core.js computeAllPlayerMatchStats()."""
    n_players = len(mmr_players)
    elo = [ELO_START] * n_players
    cpu_elo = ELO_START
    peak_elo = [float(r[3]) for r in mmr_players]
    low_elo = [float(r[3]) for r in mmr_players]
    cur_streak = [0] * n_players
    longest_win = [0] * n_players
    timelines: list[list[list[Any]]] = [[] for _ in range(n_players)]
    perfs: list[dict[str, list[Any]]] = [{} for _ in range(n_players)]

    for mi, m in enumerate(matches):
        ts, mode, stage, sa, sb, w_a, t_a, t_b = m[0], m[1], m[2], m[3], m[4], m[5], m[6], m[7]
        ranked_int = 1 if (len(m) > 8 and m[8]) else 0
        if not t_a or not t_b:
            raise ValueError(f"Match {mi} has empty team roster: t_a={t_a!r}, t_b={t_b!r}")

        r_a = sum(cpu_elo if x < 0 else elo[x] for x in t_a) / len(t_a)
        r_b = sum(cpu_elo if x < 0 else elo[x] for x in t_b) / len(t_b)
        e_a = 1.0 / (1.0 + 10.0 ** ((r_b - r_a) / ELO_SCALE))
        d_a = ELO_K * ((1.0 if w_a else 0.0) - e_a)
        if not math.isfinite(d_a):
            raise ValueError(f"Non-finite Elo delta at match {mi}: r_a={r_a}, r_b={r_b}, d_a={d_a}")

        for x in t_a:
            if x < 0:
                cpu_elo += d_a
            else:
                elo[x] += d_a
        for x in t_b:
            if x < 0:
                cpu_elo -= d_a
            else:
                elo[x] -= d_a

        grade_rows = match_grades.get(str(mi))
        grade_by_pid: dict[int, list[Any]] = {}
        if grade_rows:
            for row in grade_rows:
                pid = int(row[1])
                if pid >= 0 and pid not in grade_by_pid:
                    grade_by_pid[pid] = [row[4], row[3], row[6], row[8], row[10]]

        def push_side(team: list[int], opp_team: list[int], won: bool, sets_str: str, delta: float) -> None:
            seen: set[int] = set()
            for pi in team:
                if pi < 0 or pi in seen:
                    continue
                if pi >= n_players:
                    raise IndexError(f"Match {mi} references out-of-range player idx {pi} (n_players={n_players})")
                seen.add(pi)
                elo_now = elo[pi]
                gno = len(timelines[pi]) + 1
                mates = [x for x in team if x != pi]
                opps = list(opp_team)
                timelines[pi].append([
                    gno, mi, ts, mode, stage, 1 if won else 0, sets_str,
                    round(elo_now, 2), round(delta, 2), ranked_int, mates, opps,
                ])
                if pi in grade_by_pid:
                    perfs[pi][str(mi)] = grade_by_pid[pi]
                if gno == 1:
                    peak_elo[pi] = elo_now
                    low_elo[pi] = elo_now
                else:
                    if elo_now > peak_elo[pi]:
                        peak_elo[pi] = elo_now
                    if elo_now < low_elo[pi]:
                        low_elo[pi] = elo_now
                if won:
                    cur_streak[pi] = cur_streak[pi] + 1 if cur_streak[pi] > 0 else 1
                    if cur_streak[pi] > longest_win[pi]:
                        longest_win[pi] = cur_streak[pi]
                else:
                    cur_streak[pi] = cur_streak[pi] - 1 if cur_streak[pi] < 0 else -1

        push_side(t_a, t_b, bool(w_a), f"{sa}-{sb}", d_a)
        push_side(t_b, t_a, not bool(w_a), f"{sb}-{sa}", -d_a)

    return peak_elo, low_elo, cur_streak, longest_win, timelines, perfs


def _clear_stale_buckets(bucket_dir: pathlib.Path) -> None:
    if not bucket_dir.exists():
        return
    for stale in bucket_dir.glob("b_*.json"):
        stale.unlink()


def export_site(
    bundle: dict[str, Any],
    web_dir: pathlib.Path,
    out_path: pathlib.Path,
    *,
    split: bool = True,
    favicon_path: pathlib.Path | None = None,
    player_buckets: int = 64,
    match_buckets: int = 32,
    recent_matches_n: int = 24,
) -> dict[str, Any]:
    """Export built site bundle as Gold split static JSON + shell HTML, or standalone inline HTML."""
    if player_buckets < 1 or match_buckets < 1:
        raise ValueError(f"Bucket counts must be >= 1 (got player_buckets={player_buckets}, match_buckets={match_buckets})")
    if recent_matches_n < 0:
        raise ValueError(f"recent_matches_n must be >= 0 (got {recent_matches_n})")
    if not isinstance(bundle.get("meta"), dict):
        raise ValueError("Bundle is missing required 'meta' dict")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    if favicon_path is not None and favicon_path.exists() and out_path.parent.resolve() != favicon_path.parent.resolve():
        shutil.copy2(favicon_path, out_path.parent / "favicon.svg")

    if not split:
        inline_bundle = dict(bundle)
        inline_meta = dict(bundle["meta"])
        inline_meta["split"] = False
        inline_bundle["meta"] = inline_meta
        out_html = _render_html(web_dir, _escape_inline_json(inline_bundle), "")
        out_path.write_text(out_html, encoding="utf-8")
        return {
            "split": False,
            "html_bytes": len(out_html.encode("utf-8")),
            "summary_bytes": 0,
            "matches_index_bytes": 0,
            "player_buckets_bytes": 0,
            "match_buckets_bytes": 0,
            "player_bucket_count": 0,
            "match_bucket_count": 0,
            "data_ver": "",
        }

    mmr_players = bundle["mmr_players"]
    matches = bundle["matches"]
    match_grades: dict[str, list[list[Any]]] = bundle.get("match_grades") or {}
    peak_elo, low_elo, cur_streak, longest_win, timelines, perfs = _precompute_player_history(
        mmr_players, matches, match_grades
    )

    data_ver = _compute_data_ver(bundle["meta"], matches, mmr_players)
    summary_meta = dict(bundle["meta"])
    summary_meta.update({
        "split": True,
        "player_buckets": player_buckets,
        "match_buckets": match_buckets,
        "total_matches": len(matches),
        "data_ver": data_ver,
    })

    extended_mmr: list[list[Any]] = []
    for pi, row in enumerate(mmr_players):
        base = list(row[:9])
        while len(base) < 9:
            base.append(None)
        extended_mmr.append([
            *base,
            round(peak_elo[pi], 2),
            round(low_elo[pi], 2),
            cur_streak[pi],
            longest_win[pi],
        ])

    recent_start = max(0, len(matches) - recent_matches_n) if recent_matches_n > 0 else len(matches)
    recent_matches = [
        [mi, matches[mi], match_grades.get(str(mi))]
        for mi in range(recent_start, len(matches))
    ]

    summary: dict[str, Any] = {
        "meta": summary_meta,
        "mmr_players": extended_mmr,
        "recent_matches": recent_matches,
    }
    for key in SUMMARY_PASSTHROUGH_KEYS:
        if key in bundle:
            summary[key] = bundle[key]

    data_dir = out_path.parent / "data"
    players_dir = data_dir / "players"
    matches_dir = data_dir / "matches"
    players_dir.mkdir(parents=True, exist_ok=True)
    matches_dir.mkdir(parents=True, exist_ok=True)
    _clear_stale_buckets(players_dir)
    _clear_stale_buckets(matches_dir)

    summary_text = _dump_compact_json(summary)
    (data_dir / "summary.json").write_text(summary_text, encoding="utf-8")
    summary_bytes = len(summary_text.encode("utf-8"))

    matches_index_text = _dump_compact_json({"matches": matches})
    (data_dir / "matches_index.json").write_text(matches_index_text, encoding="utf-8")
    matches_index_bytes = len(matches_index_text.encode("utf-8"))

    p_buckets: list[dict[str, dict[str, Any]]] = [{} for _ in range(player_buckets)]
    for pi in range(len(mmr_players)):
        p_buckets[pi % player_buckets][str(pi)] = {"tl": timelines[pi], "perf": perfs[pi]}

    player_buckets_bytes = 0
    for k, b_obj in enumerate(p_buckets):
        txt = _dump_compact_json(b_obj)
        (players_dir / f"b_{k:02d}.json").write_text(txt, encoding="utf-8")
        player_buckets_bytes += len(txt.encode("utf-8"))

    m_buckets: list[dict[str, dict[str, Any]]] = [{} for _ in range(match_buckets)]
    for mi, m in enumerate(matches):
        m_buckets[mi % match_buckets][str(mi)] = {"m": m, "grades": match_grades.get(str(mi))}

    match_buckets_bytes = 0
    for k, b_obj in enumerate(m_buckets):
        txt = _dump_compact_json(b_obj)
        (matches_dir / f"b_{k:02d}.json").write_text(txt, encoding="utf-8")
        match_buckets_bytes += len(txt.encode("utf-8"))

    out_html = _render_html(web_dir, "null", data_ver)
    out_path.write_text(out_html, encoding="utf-8")
    return {
        "split": True,
        "html_bytes": len(out_html.encode("utf-8")),
        "summary_bytes": summary_bytes,
        "matches_index_bytes": matches_index_bytes,
        "player_buckets_bytes": player_buckets_bytes,
        "match_buckets_bytes": match_buckets_bytes,
        "player_bucket_count": player_buckets,
        "match_bucket_count": match_buckets,
        "data_ver": data_ver,
    }
