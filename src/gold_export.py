"""Gold layer static site exporter (split hashed assets + bucketed JSON, or standalone inline HTML)."""

from __future__ import annotations

import base64
import hashlib
import json
import math
import pathlib
import re
import shutil
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import match_box as mb
import player_radar as pr

ELO_START = 1500.0
ELO_K = 32.0
ELO_SCALE = 400.0

CSS_FILES: tuple[str, ...] = (
    "app_base.css",
    "app_simple.css",
    "app_badges.css",
    "app_portraits.css",
    "app_tour.css",
    "app_match_modal.css",
)

UPLOAD_JS_FILES: tuple[str, ...] = (
    "app_vbr_inflate.js",
    "app_vbr_frames.js",
    "app_vbr_parser.js",
    "app_upload_portraits.js",
    "app_upload.js",
)

CORE_JS_FILES: tuple[str, ...] = (
    "app_state.js",
    "app_core.js",
    "app_portraits.js",
    "app_roles.js",
    "app_extra.js",
    "app_views.js",
    "app_simple.js",
    "app_about.js",
    "app_pin.js",
    "app_trends.js",
    "app_player_radar.js",
    "app_player_card.js",
    "app_match_modal.js",
    "app_router.js",
    "app_tour.js",
    "app_changelog.js",
)

JS_FILES: tuple[str, ...] = CORE_JS_FILES[:5] + UPLOAD_JS_FILES + CORE_JS_FILES[5:]

RANK_BADGE_ASSETS: tuple[str, ...] = (
    "ranks/novice.svg",
    "ranks/rookie.svg",
    "ranks/amateur.svg",
    "ranks/semi-pro.svg",
    "ranks/pro.svg",
    "ranks/all-star.svg",
    "ranks/national.svg",
)

CHANGELOG_ASSETS: tuple[str, ...] = (
    "CHANGELOG.md",
    "changelog/demo.webp",
    "changelog/2026-12-24-recap-layout.svg",
    "changelog/2026-12-26-err-col.svg",
    "changelog/2026-12-27-blocker-min.svg",
    "changelog/2026-12-28-serve.svg",
    "changelog/2026-12-28-minimums.svg",
    "changelog/2026-12-28-trends.svg",
    "changelog/2026-12-28-epa-breakdown.svg",
    "changelog/2026-12-29-roles.svg",
    "changelog/2026-12-29-serve-aces.svg",
    "changelog/2026-12-29-setter-drops.svg",
    "changelog/2026-12-29-open-drops.svg",
    "changelog/2026-12-30-hexagon.svg",
    "changelog/2026-12-30-blame-transfer.svg",
    "changelog/2026-12-31-ball-physics.svg",
    "changelog/2027-01-01-norm-scale.svg",
    "changelog/2027-01-02-play-ladder.svg",
)

STATIC_ROOT_ASSETS: tuple[str, ...] = (
    "favicon.svg",
    "og-image.png",
    "apple-touch-icon.png",
    "robots.txt",
    "sitemap.xml",
    "manifest.webmanifest",
    *CHANGELOG_ASSETS,
    *RANK_BADGE_ASSETS,
)

SUMMARY_PASSTHROUGH_KEYS: tuple[str, ...] = (
    "ranked_mmr_players",
    "ranked_pbp_players",
    "pbp_players",
    "markov_kinds",
    "markov_states",
    "cv_bench",
    "bpm_weights",
    "reliability",
    "roles",
    "specialists",
    "supporters",
    "contributors",
    "portraits",
    "blacklist",
)

_THEME_INIT_JS = (
    '(function(){try{var t=localStorage.getItem("jv_theme");'
    'document.documentElement.setAttribute("data-theme",t==="dark"?"dark":"light");}'
    'catch(e){document.documentElement.setAttribute("data-theme","light");}})();'
)
_THEME_INIT_CSP_HASH = f"'sha256-{base64.b64encode(hashlib.sha256(_THEME_INIT_JS.encode('utf-8')).digest()).decode('ascii')}'"

_CSP_SPLIT = (
    '<meta http-equiv="Content-Security-Policy" '
    f'content="default-src \'none\'; script-src \'self\' {_THEME_INIT_CSP_HASH}; '
    'worker-src \'self\' blob:; '
    'style-src \'self\' \'unsafe-inline\' https://fonts.googleapis.com; '
    'font-src https://fonts.gstatic.com; '
    'connect-src \'self\' https://jvb-upload.jvb-stats.workers.dev; '
    'img-src \'self\' data: https://jvb-upload.jvb-stats.workers.dev; manifest-src \'self\'; base-uri \'none\'; form-action \'none\';" />'
)

_CSP_INLINE = (
    '<meta http-equiv="Content-Security-Policy" '
    'content="default-src \'none\'; script-src \'unsafe-inline\'; '
    'worker-src \'self\' blob:; '
    'style-src \'unsafe-inline\' https://fonts.googleapis.com; '
    'font-src https://fonts.gstatic.com; '
    'connect-src \'self\' https://jvb-upload.jvb-stats.workers.dev; '
    'img-src \'self\' data: https://jvb-upload.jvb-stats.workers.dev; manifest-src \'self\'; base-uri \'none\'; form-action \'none\';" />'
)

_SPLIT_PREAMBLE_JS = """(async function () {
  "use strict";
  const metaVer = document.querySelector('meta[name="jvb-data-ver"]');
  const DATA_VER = metaVer ? (metaVer.getAttribute("content") || "") : "";
  const INLINE_SITE_DATA = null;
  let SITE_DATA = INLINE_SITE_DATA;
  while (!SITE_DATA) {
    const hdr = document.getElementById("hdr-sub");
    if (hdr) hdr.textContent = "loading stats...";
    try {
      const qs = DATA_VER ? `?v=${encodeURIComponent(DATA_VER)}` : "";
      const opts = typeof AbortSignal !== "undefined" && typeof AbortSignal.timeout === "function"
        ? { signal: AbortSignal.timeout(15000) }
        : undefined;
      const res = await fetch(`data/summary.json${qs}`, opts);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      SITE_DATA = await res.json();
    } catch (err) {
      const msg = `Failed to load stats data (${err && err.message ? err.message : err}). If opening locally, serve via HTTP (e.g. python -m http.server).`;
      if (hdr) hdr.textContent = msg;
      const root = document.getElementById("simple-root");
      if (!root) return;
      const errPanel = document.createElement("div");
      errPanel.className = "panel";
      const h2 = document.createElement("h2");
      h2.textContent = "Unable to load stats";
      const p = document.createElement("p");
      p.className = "muted prose";
      p.textContent = msg;
      const row = document.createElement("div");
      row.className = "row";
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn btn-sm btn-primary";
      btn.textContent = "Retry";
      row.appendChild(btn);
      errPanel.append(h2, p, row);
      root.prepend(errPanel);
      await new Promise(resolve => btn.addEventListener("click", resolve, { once: true }));
      errPanel.remove();
    }
  }
  if (DATA_VER && SITE_DATA && SITE_DATA.meta && SITE_DATA.meta.data_ver && SITE_DATA.meta.data_ver !== DATA_VER) {
    const skewBanner = document.getElementById("data-skew-banner");
    if (skewBanner) skewBanner.classList.remove("hidden");
    const skewReload = document.getElementById("data-skew-reload");
    if (skewReload) skewReload.addEventListener("click", () => location.reload());
  }
"""

_UNREPLACED_TOKEN_RE = re.compile(r"__[A-Z0-9_]+__")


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


def _short_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]


def _concat_web_files(web_dir: pathlib.Path, filenames: tuple[str, ...]) -> str:
    parts: list[str] = []
    for name in filenames:
        path = web_dir / name
        if not path.is_file():
            raise FileNotFoundError(f"Missing required web asset: {path}")
        parts.append(path.read_text(encoding="utf-8"))
    return "\n".join(parts)


def _render_html(
    web_dir: pathlib.Path,
    *,
    csp_meta: str,
    head_assets: str,
    body_scripts: str,
    data_ver: str,
) -> str:
    tpl_path = web_dir / "template.html"
    out_html = tpl_path.read_text(encoding="utf-8")
    for ph, text in (
        ("__CSP_META__", csp_meta),
        ("__HEAD_ASSETS__", head_assets),
        ("__BODY_SCRIPTS__", body_scripts),
        ("__DATA_VER__", data_ver),
    ):
        if ph not in out_html:
            raise RuntimeError(f"Missing {ph} placeholder in {tpl_path}")
        out_html = out_html.replace(ph, text)
    leftover = _UNREPLACED_TOKEN_RE.findall(out_html)
    if leftover:
        raise RuntimeError(f"Unreplaced template placeholder(s) in {tpl_path}: {sorted(set(leftover))}")
    return out_html


def _compute_data_ver(
    meta: dict[str, Any],
    matches: list[list[Any]],
    mmr_players: list[list[Any]],
    supporters: dict[str, Any] | None = None,
    contributors: dict[str, Any] | None = None,
    portraits: dict[str, Any] | None = None,
    blacklist: dict[str, Any] | None = None,
) -> str:
    last_ts = str(matches[-1][0]) if matches else ""
    sup_sig = json.dumps(supporters, sort_keys=True, separators=(",", ":")) if supporters else ""
    con_sig = json.dumps(contributors, sort_keys=True, separators=(",", ":")) if contributors else ""
    por_sig = json.dumps(portraits, sort_keys=True, separators=(",", ":")) if portraits else ""
    bl_sig = json.dumps(blacklist, sort_keys=True, separators=(",", ":")) if blacklist else ""
    sig = "|".join([
        str(meta.get("generated_utc", "")),
        str(len(matches)),
        str(len(mmr_players)),
        str(meta.get("pbp_rallies", 0)),
        str(meta.get("pbp_contacts", 0)),
        str(meta.get("box_matches", 0)),
        last_ts,
        sup_sig,
        con_sig,
        por_sig,
        bl_sig,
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
            roles_m = mb.assign_match_roles(grade_rows, mode, bool(w_a), t_a, t_b)
            for row, role_c in zip(grade_rows, roles_m):
                pid = int(row[1])
                if pid >= 0 and pid not in grade_by_pid:
                    grade_by_pid[pid] = [row[4], row[3], row[6], row[8], row[10], role_c]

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


def _replace_dir_retry(src: pathlib.Path, dst: pathlib.Path) -> None:
    for attempt in range(6):
        try:
            src.replace(dst)
            return
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(0.05 * (attempt + 1))


def _swap_dir(staged_dir: pathlib.Path, target_dir: pathlib.Path, backup_dir: pathlib.Path) -> None:
    """Replace target_dir with staged_dir safely, restoring backup_dir on failure."""
    had_target = target_dir.exists()
    if had_target:
        _replace_dir_retry(target_dir, backup_dir)
    try:
        _replace_dir_retry(staged_dir, target_dir)
    except Exception:
        if had_target and backup_dir.exists() and not target_dir.exists():
            _replace_dir_retry(backup_dir, target_dir)
        raise
    if had_target and backup_dir.exists():
        shutil.rmtree(backup_dir)


def _copy_if_distinct(src: pathlib.Path, dst: pathlib.Path) -> None:
    if not src.is_file():
        return
    if dst.is_file():
        if src.resolve() == dst.resolve():
            return
        s_st, d_st = src.stat(), dst.stat()
        if s_st.st_size == d_st.st_size and s_st.st_mtime_ns == d_st.st_mtime_ns:
            return
    elif src.resolve() == dst.resolve():
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def _write_bucket(path: pathlib.Path, payload: dict[str, Any]) -> int:
    raw = _dump_compact_json(payload).encode("utf-8")
    path.write_bytes(raw)
    return len(raw)


def _write_text_bytes(path: pathlib.Path, text: str) -> int:
    raw = text.encode("utf-8")
    path.write_bytes(raw)
    return len(raw)


def _parse_changelog_md(text: str) -> list[dict[str, Any]]:
    """Parse CHANGELOG.md entries ('## YYYY-MM-DD — Title', inline images & bullet items)."""
    entries: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    heading_re = re.compile(r"^##\s+(\d{4}-\d{2}-\d{2})(?:\s+[—–-]\s+(.+))?\s*$")
    image_re = re.compile(r"^!\[([^\]]*)\]\(([^)\s]+)\)\s*$")
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        mh = heading_re.match(line)
        if mh:
            date = mh.group(1)
            title = (mh.group(2) or "Update").strip()
            slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:32]
            cur = {
                "id": f"{date}-{slug}" if slug else date,
                "date": date,
                "title": title,
                "image": "",
                "image_alt": "",
                "items": [],
                "blocks": [],
            }
            entries.append(cur)
            continue
        if cur is None:
            continue
        mi = image_re.match(line)
        if mi:
            alt = mi.group(1).strip()
            src = mi.group(2).strip()
            if not cur["image"]:
                cur["image_alt"] = alt
                cur["image"] = src
            cur["blocks"].append({"type": "image", "src": src, "alt": alt})
            continue
        if line.startswith("- ") or line.startswith("* "):
            item = line[2:].strip()
            cur["items"].append(item)
            if cur["blocks"] and cur["blocks"][-1]["type"] == "list":
                cur["blocks"][-1]["items"].append(item)
            else:
                cur["blocks"].append({"type": "list", "items": [item]})
    return entries


def _load_changelog(root_dir: pathlib.Path) -> list[dict[str, Any]]:
    path = root_dir / "CHANGELOG.md"
    if not path.is_file():
        return []
    return _parse_changelog_md(path.read_text(encoding="utf-8"))


def _static_asset_pairs(
    root_dir: pathlib.Path,
    out_dir: pathlib.Path,
    favicon_path: pathlib.Path | None,
) -> list[tuple[pathlib.Path, pathlib.Path]]:
    pairs: list[tuple[pathlib.Path, pathlib.Path]] = []
    if favicon_path is not None:
        pairs.append((favicon_path, out_dir / "favicon.svg"))
    for name in STATIC_ROOT_ASSETS:
        if favicon_path is not None and name == "favicon.svg":
            continue
        pairs.append((root_dir / name, out_dir / name))
    pairs.append((
        root_dir / "scripts" / "collect_just_volleyball_data.bat",
        out_dir / "collect_just_volleyball_data.bat",
    ))
    return pairs


def _copy_static_assets(
    root_dir: pathlib.Path,
    out_dir: pathlib.Path,
    favicon_path: pathlib.Path | None,
) -> None:
    for src, dst in _static_asset_pairs(root_dir, out_dir, favicon_path):
        _copy_if_distinct(src, dst)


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
    """Export built site bundle as Gold split static JSON + external assets, or standalone inline HTML."""
    if player_buckets < 1 or match_buckets < 1:
        raise ValueError(f"Bucket counts must be >= 1 (got player_buckets={player_buckets}, match_buckets={match_buckets})")
    if recent_matches_n < 0:
        raise ValueError(f"recent_matches_n must be >= 0 (got {recent_matches_n})")
    if not isinstance(bundle.get("meta"), dict):
        raise ValueError("Bundle is missing required 'meta' dict")

    out_dir = out_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    css_text = _concat_web_files(web_dir, CSS_FILES)

    root_dir = favicon_path.parent if favicon_path is not None else web_dir.parent
    changelog = _load_changelog(root_dir)

    if not split:
        js_modules_text = _concat_web_files(web_dir, JS_FILES)
        if favicon_path is not None:
            _copy_if_distinct(favicon_path, out_dir / "favicon.svg")
        for asset in (*CHANGELOG_ASSETS, *RANK_BADGE_ASSETS):
            _copy_if_distinct(root_dir / asset, out_dir / asset)
        inline_bundle = {k: v for k, v in bundle.items() if not k.startswith("_")}
        inline_meta = dict(bundle["meta"])
        inline_meta["split"] = False
        inline_bundle["meta"] = inline_meta
        if changelog:
            inline_bundle["changelog"] = changelog
        mmr_t14_i = bundle.get("_mmr_t14") or {}
        pbp_t14_i = bundle.get("_pbp_t14") or {}
        if mmr_t14_i or pbp_t14_i:
            inline_bundle["role_trends"] = {
                "m": {str(k): v for k, v in mmr_t14_i.items()},
                "p": {str(k): v for k, v in pbp_t14_i.items()},
            }
        inline_radars = bundle.get("_player_radars") or pr.compute_player_radars(
            len(bundle["mmr_players"]), bundle["matches"], bundle.get("match_grades") or {}
        )
        packed_radars = {str(pi): r for pi, r in enumerate(inline_radars) if r}
        if packed_radars:
            inline_bundle["player_radars"] = packed_radars
        site_literal = _escape_inline_json(inline_bundle)
        head_assets = f"<script>\n{_THEME_INIT_JS}\n</script>\n  <style>\n{css_text}\n  </style>"
        body_scripts = (
            "<script>\n(async function () {\n"
            '  "use strict";\n'
            f"  const INLINE_SITE_DATA = {site_literal};\n"
            '  const DATA_VER = "";\n'
            "  let SITE_DATA = INLINE_SITE_DATA;\n"
            f"{js_modules_text}\n"
            "})();\n</script>"
        )
        out_html = _render_html(
            web_dir,
            csp_meta=_CSP_INLINE,
            head_assets=head_assets,
            body_scripts=body_scripts,
            data_ver="",
        )
        tmp_html = out_dir / f".{out_path.name}.tmp"
        html_bytes = _write_text_bytes(tmp_html, out_html)
        tmp_html.replace(out_path)
        return {
            "split": False,
            "html_bytes": html_bytes,
            "summary_bytes": 0,
            "matches_index_bytes": 0,
            "match_ids_bytes": 0,
            "player_buckets_bytes": 0,
            "match_buckets_bytes": 0,
            "player_bucket_count": 0,
            "match_bucket_count": 0,
            "assets_bytes": 0,
            "data_ver": "",
        }

    t_ge0 = time.perf_counter()
    mmr_players = bundle["mmr_players"]
    matches = bundle["matches"]
    match_grades: dict[str, list[list[Any]]] = bundle.get("match_grades") or {}
    peak_elo, low_elo, cur_streak, longest_win, timelines, perfs = _precompute_player_history(
        mmr_players, matches, match_grades
    )
    player_radars = bundle.get("_player_radars") or pr.compute_player_radars(len(mmr_players), matches, match_grades)
    t_ge_hist = time.perf_counter()

    data_ver = _compute_data_ver(
        bundle["meta"], matches, mmr_players, bundle.get("supporters"),
        bundle.get("contributors"), bundle.get("portraits"), bundle.get("blacklist"),
    )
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
    if changelog:
        summary["changelog"] = changelog
    for key in SUMMARY_PASSTHROUGH_KEYS:
        if key in bundle:
            summary[key] = bundle[key]

    core_js_text = _concat_web_files(web_dir, CORE_JS_FILES)
    upload_js_text = '"use strict";\n' + _concat_web_files(web_dir, UPLOAD_JS_FILES) + "\n"
    app_js_text = f"{_SPLIT_PREAMBLE_JS}{core_js_text}\n}})();\n"
    css_filename = f"app.{_short_hash(css_text)}.css"
    app_filename = f"app.{_short_hash(app_js_text)}.js"
    upload_filename = f"upload.{_short_hash(upload_js_text)}.js"

    head_assets = (
        '<link rel="preload" href="data/summary.json?v=__DATA_VER__" as="fetch" crossorigin />\n'
        f'  <meta name="jvb-upload-js" content="assets/{upload_filename}" />\n'
        f'  <script>{_THEME_INIT_JS}</script>\n'
        f'  <link rel="stylesheet" href="assets/{css_filename}" />'
    )
    body_scripts = f'<script src="assets/{app_filename}" defer></script>'
    out_html = _render_html(
        web_dir,
        csp_meta=_CSP_SPLIT,
        head_assets=head_assets,
        body_scripts=body_scripts,
        data_ver=data_ver,
    )

    mmr_hist: dict[int, dict[str, Any]] = bundle.get("_mmr_hist") or {}
    pbp_hist: dict[int, dict[str, Any]] = bundle.get("_pbp_hist") or {}
    mmr_t14: dict[int, dict[str, Any]] = bundle.get("_mmr_t14") or {}
    pbp_t14: dict[int, dict[str, Any]] = bundle.get("_pbp_t14") or {}
    p_buckets: list[dict[str, dict[str, Any]]] = [{} for _ in range(player_buckets)]
    for pi in range(len(mmr_players)):
        entry: dict[str, Any] = {"tl": timelines[pi], "perf": perfs[pi]}
        if pi in mmr_hist:
            entry["hist"] = mmr_hist[pi]
        if pi in mmr_t14:
            entry["t14"] = mmr_t14[pi]
        if player_radars[pi]:
            entry["rad"] = player_radars[pi]
        p_buckets[pi % player_buckets][str(pi)] = entry

    m_buckets: list[dict[str, dict[str, Any]]] = [{} for _ in range(match_buckets)]
    for mi, m in enumerate(matches):
        m_buckets[mi % match_buckets][str(mi)] = {"m": m, "grades": match_grades.get(str(mi))}

    tmp_root = pathlib.Path(tempfile.mkdtemp(prefix=".gold_stage_", dir=out_dir))
    try:
        stage_data = tmp_root / "data"
        stage_players = stage_data / "players"
        stage_matches = stage_data / "matches"
        stage_assets = tmp_root / "assets"
        stage_players.mkdir(parents=True)
        stage_matches.mkdir(parents=True)
        stage_assets.mkdir(parents=True)

        match_ids = [
            str(m[9]) if (len(m) > 9 and isinstance(m[9], str) and m[9]) else ""
            for m in matches
        ]
        bucket_tasks: list[tuple[pathlib.Path, dict[str, Any]]] = [
            (stage_data / "summary.json", summary),
            (stage_data / "matches_index.json", {"matches": matches}),
            (stage_data / "match_ids.json", {"ver": data_ver, "ids": match_ids}),
        ]
        for k, b_obj in enumerate(p_buckets):
            bucket_tasks.append((stage_players / f"b_{k:02d}.json", {"ver": data_ver, "items": b_obj}))
        for k, b_obj in enumerate(m_buckets):
            bucket_tasks.append((stage_matches / f"b_{k:02d}.json", {"ver": data_ver, "items": b_obj}))
        if pbp_hist or pbp_t14:
            pbp_payload: dict[str, Any] = {
                "ver": data_ver,
                "items": {str(pi): h for pi, h in pbp_hist.items()},
            }
            if pbp_t14:
                pbp_payload["t14"] = {str(pi): h for pi, h in pbp_t14.items()}
            bucket_tasks.append((stage_players / "pbp.json", pbp_payload))

        stage_html = tmp_root / out_path.name
        text_tasks: list[tuple[pathlib.Path, str]] = [
            (stage_assets / css_filename, css_text),
            (stage_assets / app_filename, app_js_text),
            (stage_assets / upload_filename, upload_js_text),
            (stage_html, out_html),
        ]
        static_pairs = _static_asset_pairs(root_dir, out_dir, favicon_path)
        # Ensure parent dirs for static assets exist before parallel copy.
        for _, dst in static_pairs:
            dst.parent.mkdir(parents=True, exist_ok=True)

        t_ge_prep = time.perf_counter()
        with ThreadPoolExecutor(max_workers=8) as b_ex:
            copy_futs = [b_ex.submit(_copy_if_distinct, s, d) for s, d in static_pairs]
            text_futs = [b_ex.submit(_write_text_bytes, p, t) for p, t in text_tasks]
            bucket_sizes = list(b_ex.map(lambda it: _write_bucket(it[0], it[1]), bucket_tasks))
            text_sizes = [f.result() for f in text_futs]
            for cf in copy_futs:
                cf.result()
        t_ge_write = time.perf_counter()

        summary_bytes = bucket_sizes[0]
        matches_index_bytes = bucket_sizes[1]
        match_ids_bytes = bucket_sizes[2]
        player_buckets_bytes = sum(bucket_sizes[3 : 3 + len(p_buckets)])
        match_buckets_bytes = sum(bucket_sizes[3 + len(p_buckets) :])
        assets_bytes = sum(text_sizes[:3])
        html_bytes = text_sizes[3]

        _swap_dir(stage_data, out_dir / "data", tmp_root / "_old_data")
        _swap_dir(stage_assets, out_dir / "assets", tmp_root / "_old_assets")
        stage_html.replace(out_path)
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)

    return {
        "split": True,
        "html_bytes": html_bytes,
        "summary_bytes": summary_bytes,
        "matches_index_bytes": matches_index_bytes,
        "match_ids_bytes": match_ids_bytes,
        "player_buckets_bytes": player_buckets_bytes,
        "match_buckets_bytes": match_buckets_bytes,
        "player_bucket_count": player_buckets,
        "match_bucket_count": match_buckets,
        "assets_bytes": assets_bytes,
        "data_ver": data_ver,
        "timings": {
            "precompute_hist": round(t_ge_hist - t_ge0, 3),
            "prep_buckets": round(t_ge_prep - t_ge_hist, 3),
            "write_files": round(t_ge_write - t_ge_prep, 3),
            "swap_cleanup": round(time.perf_counter() - t_ge_write, 3),
            "total": round(time.perf_counter() - t_ge0, 3),
        },
    }
