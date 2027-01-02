"""Compute Just Volleyball ratings and metrics (Elo, BT MMR, Box BPM, PBP Markov
EPA, Rally RAPM, VPM, V-WAR) and build a standalone, player-agnostic HTML site.
"""

from __future__ import annotations

import argparse, datetime as dt, gc, hashlib, json, math, operator, os, pathlib, re, sys, time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

for _env_var in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_env_var, "1")

import numpy as np

ROOT_DIR = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import fast_ml  # noqa: E402
import ingest as ing  # noqa: E402
import role_metrics as rm  # noqa: E402
import extra_metrics as em  # noqa: E402
import gold_export as ge  # noqa: E402
import pbp_arrays  # noqa: E402
import pbp_model  # noqa: E402
import role_fast  # noqa: E402
import player_history  # noqa: E402
import portraits  # noqa: E402
import blacklist as bl  # noqa: E402
import r2_sync  # noqa: E402
import sanitize  # noqa: E402

_STEAMID_RE = re.compile(r"7656119\d{10}")
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
SUPPORTERS_PATH = ROOT_DIR / "data" / "supporters.json"


def _parse_sha256_entries(entries: Any, path: pathlib.Path, field: str) -> set[str]:
    if isinstance(entries, str):
        entries = [entries] if entries.strip() else []
    if not isinstance(entries, list):
        raise ValueError(f"{path}: expected '{field}' list or SHA-256 string")
    out: set[str] = set()
    for item in entries:
        val = str(item).strip().lower()
        if _STEAMID_RE.search(val) or not _SHA256_HEX_RE.fullmatch(val):
            raise ValueError(f"{path}: {field} entry must be a 64-char SHA-256 hex digest, not a raw SteamID")
        out.add(val)
    return out


def _load_supporter_hashes(path: pathlib.Path = SUPPORTERS_PATH) -> set[str]:
    if not path.exists():
        return set()
    raw = json.loads(path.read_text(encoding="utf-8"))
    entries = raw.get("sha256", []) if isinstance(raw, dict) else raw
    if not isinstance(entries, list):
        raise ValueError(f"{path}: expected 'sha256' list")
    return _parse_sha256_entries(entries, path, "sha256")


def _load_owner_hashes(path: pathlib.Path = SUPPORTERS_PATH) -> set[str]:
    if not path.exists():
        return set()
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or raw.get("owner_sha256") is None:
        return set()
    return _parse_sha256_entries(raw["owner_sha256"], path, "owner_sha256")


def _is_supporter_key(pk: str, hashes: set[str]) -> bool:
    if not hashes or not pk.startswith("SID::"):
        return False
    sid = pk.split("::", 1)[1]
    return hashlib.sha256(sid.encode("utf-8")).hexdigest() in hashes

CPU_KEY = ing.CPU_KEY
ALLOWED_MODES = {"4v4", "5v5"}
MAX_CPUS_PER_TEAM = 1
MIN_MATCH_RALLIES = 15

BOX_STATS_8 = ["pts", "spk", "blk", "rcv", "set", "ast", "ace", "dig"]
MVP_WEIGHTS = {"pts": 3.0, "ace": 2.0, "blk": 2.0, "ast": 2.0, "dig": 2.0, "set": 1.0, "rcv": 1.0}
QUAL_MIN_RALLIES = 100
QUAL_MIN_TOUCHES = 40
BO3_21_SLOPE = 7.8984
BO3_21_RALLIES = 93.0898
RAPM_ALPHA = 40.0
SPLIT_RAPM_ALPHA = 40.0


def short_id(key: str) -> str:
    return "…" + key.split("::", 1)[1][-4:] if key.startswith("SID::") else "unlinked"


def _safe_display_name(key: str) -> str:
    return f"Player …{key[-4:]}" if key.startswith("SID::") else key.split("::", 1)[-1]


def r2(v) -> float:
    return round(float(v), 2)


def r3(v) -> float:
    return round(float(v), 3)


def r4(v) -> float:
    return round(float(v), 4)


def _check_finite_slow(obj, path: str = "root") -> None:
    if isinstance(obj, (float, np.floating)):
        if not math.isfinite(float(obj)):
            raise ValueError(f"Non-finite float at {path}: {obj!r}")
    elif isinstance(obj, (list, tuple)):
        for i, v in enumerate(obj):
            _check_finite_slow(v, f"{path}[{i}]")
    elif isinstance(obj, dict):
        for k, v in obj.items():
            _check_finite_slow(v, f"{path}.{k}")


def check_finite(obj, path: str = "root") -> None:
    isfinite = math.isfinite
    np_floating = np.floating
    stack = [obj]
    while stack:
        cur = stack.pop()
        t = type(cur)
        if t is list or t is tuple:
            for item in cur:
                ti = type(item)
                if ti is float:
                    if not isfinite(item):
                        _check_finite_slow(obj, path)
                        raise ValueError(f"Non-finite float at {path}: {item!r}")
                elif ti is int or ti is str or item is None or ti is bool:
                    continue
                elif ti is list or ti is dict or ti is tuple:
                    stack.append(item)
                elif isinstance(item, (float, np_floating)):
                    if not isfinite(float(item)):
                        _check_finite_slow(obj, path)
                        raise ValueError(f"Non-finite float at {path}: {item!r}")
        elif t is dict:
            for item in cur.values():
                ti = type(item)
                if ti is float:
                    if not isfinite(item):
                        _check_finite_slow(obj, path)
                        raise ValueError(f"Non-finite float at {path}: {item!r}")
                elif ti is int or ti is str or item is None or ti is bool:
                    continue
                elif ti is list or ti is dict or ti is tuple:
                    stack.append(item)
                elif isinstance(item, (float, np_floating)):
                    if not isfinite(float(item)):
                        _check_finite_slow(obj, path)
                        raise ValueError(f"Non-finite float at {path}: {item!r}")
        elif t is float:
            if not isfinite(cur):
                _check_finite_slow(obj, path)
                raise ValueError(f"Non-finite float at {path}: {cur!r}")
        elif t is int or t is str or cur is None or t is bool:
            continue
        elif isinstance(cur, (float, np_floating)):
            if not isfinite(float(cur)):
                _check_finite_slow(obj, path)
                raise ValueError(f"Non-finite float at {path}: {cur!r}")


def compute_elo(matches: list[ing.MatchRecord], k_factor: float = 32.0) -> dict[str, float]:
    elo: dict[str, float] = defaultdict(lambda: 1500.0)
    for m in matches:
        r_a = sum(elo[p] for p in m.team_a) / len(m.team_a)
        r_b = sum(elo[p] for p in m.team_b) / len(m.team_b)
        e_a = 1.0 / (1.0 + 10.0 ** ((r_b - r_a) / 400.0))
        s_a = 1.0 if m.winner == "A" else 0.0
        da = k_factor * (s_a - e_a)
        for p in m.team_a:
            elo[p] += da
        for p in m.team_b:
            elo[p] -= da
    return dict(elo)


def compute_bradley_terry(
    matches: list[ing.MatchRecord],
    players: list[str],
    lam: float = 0.5,
    warm_weights: dict | None = None,
    weights_out: dict | None = None,
    warm_key: str = "bt_mmr",
) -> tuple[dict[str, float], dict[str, float]]:
    idx = {p: i for i, p in enumerate(players)}
    n = len(players)
    m_rows, m_cols, m_vals = [], [], []
    y = np.zeros(len(matches), dtype=np.float64)
    for mi, m in enumerate(matches):
        inv_a, inv_b = 1.0 / len(m.team_a), -1.0 / len(m.team_b)
        row_w: dict[int, float] = {}
        for p in m.team_a:
            c = idx[p]
            row_w[c] = row_w.get(c, 0.0) + inv_a
        for p in m.team_b:
            c = idx[p]
            row_w[c] = row_w.get(c, 0.0) + inv_b
        for c, val in row_w.items():
            if abs(val) > 1e-12:
                m_rows.append(mi); m_cols.append(c); m_vals.append(val)
        y[mi] = 1.0 if m.winner == "A" else 0.0

    X = fast_ml.SparseMat(len(matches), n, m_rows, m_cols, m_vals)
    w_init = None
    wm_bt = (warm_weights or {}).get(warm_key)
    if isinstance(wm_bt, dict):
        w_cand = np.zeros(n, dtype=np.float64)
        hit = False
        for i, p in enumerate(players):
            if p in wm_bt:
                w_cand[i] = float(wm_bt[p])
                hit = True
        if hit:
            w_init = w_cand
    theta, cov_diag = fast_ml.bradley_terry_fit(X, y, lam=lam, w_init=w_init)
    if weights_out is not None:
        weights_out[warm_key] = {p: float(theta[i]) for i, p in enumerate(players)}
    scale = 400.0 / math.log(10.0)
    raw = {p: 1500.0 + scale * float(theta[idx[p]]) for p in players}
    se_map = {p: scale * math.sqrt(max(0.0, float(cov_diag[idx[p]]))) for p in players}
    hvals = [v for p, v in raw.items() if p != CPU_KEY]
    shift = 1500.0 - (sum(hvals) / len(hvals)) if hvals else 0.0
    return {p: v + shift for p, v in raw.items()}, se_map


def compute_box_metrics(box_matches: list[dict]) -> dict:
    if len(box_matches) < 10:
        return {"weights": [], "bpm_r2": None, "player_box": {}}
    agg = defaultdict(lambda: {
        "matches": 0, "rallies": 0, "team_diff_sum": 0, "mvp": 0,
        "pts": 0, "spk": 0, "blk": 0, "rcv": 0, "set": 0, "ast": 0, "ace": 0, "dig": 0,
    })
    rows = []
    for m in box_matches:
        tr = m["total_rallies"]
        da = m["point_diff_a"]
        ta = [p for p in m["players"] if p["team"] == "A"]
        tb = [p for p in m["players"] if p["team"] == "B"]
        sa = {k: sum(p[k] for p in ta) for k in BOX_STATS_8}
        sb = {k: sum(p[k] for p in tb) for k in BOX_STATS_8}
        rows.append((da / tr, np.array([(sa[k] - sb[k]) / tr for k in BOX_STATS_8])))
        for p in m["players"]:
            d = agg[p["key"]]
            d["matches"] += 1
            d["rallies"] += tr
            d["team_diff_sum"] += da if p["team"] == "A" else -da
            d["mvp"] += p["mvp_score"]
            for s in BOX_STATS_8:
                d[s] += p[s]

    y = np.array([r[0] for r in rows], dtype=np.float64)
    X = np.vstack([r[1] for r in rows]).astype(np.float64, copy=False)
    Xa = np.column_stack([X, np.ones(len(y), dtype=np.float64)])
    XtX = Xa.T @ Xa
    pen = np.diag([1.0] * X.shape[1] + [0.0])
    ss_tot = float(np.sum((y - np.mean(y)) ** 2))
    best_rmse, best_alpha, best_r2 = 1e9, 0.1, 0.0
    for alpha in [0.001, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0, 2.0, 5.0]:
        B = np.linalg.solve(XtX + alpha * pen, Xa.T)
        y_hat = Xa @ (B @ y)
        h_diag = np.einsum("ij,ji->i", Xa, B)
        preds = y - (y - y_hat) / (1.0 - h_diag)
        rmse = float(np.sqrt(np.mean((preds - y) ** 2)))
        r2_v = float(1.0 - np.sum((preds - y) ** 2) / ss_tot) if ss_tot > 0 else 0.0
        if rmse < best_rmse:
            best_rmse, best_alpha, best_r2 = rmse, alpha, r2_v

    w_full = np.linalg.solve(XtX + best_alpha * pen, Xa.T @ y)[:X.shape[1]]
    w8 = {s: float(w) for s, w in zip(BOX_STATS_8, w_full)}
    scale = 3.0 / w8["pts"] if abs(w8["pts"]) > 1e-9 else 1.0
    bpm_weights = [
        [stat, float(MVP_WEIGHTS.get(stat, 0.0)), r2(w8[stat] * scale)]
        for stat in ["pts", "spk", "ast", "ace", "blk", "dig", "set", "rcv"]
    ]

    pbox = {}
    for k, d in agg.items():
        ral = d["rallies"]
        raw_bpm = 100.0 * sum(w8[s] * (d[s] / ral) for s in BOX_STATS_8)
        pbox[k] = {
            "matches": d["matches"], "rallies": ral,
            "mvp_per_r": d["mvp"] / ral,
            "margin_100": 100.0 * d["team_diff_sum"] / ral,
            "raw_bpm": raw_bpm,
            "rates": [round(100.0 * d[s] / ral, 1) for s in BOX_STATS_8],
        }
    tot_h = sum(v["rallies"] for k, v in pbox.items() if k != CPU_KEY)
    mean_bpm = (
        sum(v["raw_bpm"] * v["rallies"] for k, v in pbox.items() if k != CPU_KEY) / tot_h
        if tot_h else 0.0
    )
    for v in pbox.values():
        v["bpm8"] = v["raw_bpm"] - mean_bpm

    return {"weights": bpm_weights, "bpm_r2": r3(best_r2), "player_box": pbox}


def _pad_team(team: list[str], mode: str) -> list[str]:
    try:
        n = int(mode.split("v")[0])
    except Exception:
        n = len(team)
    out = list(team)
    while len(out) < n:
        out.append(CPU_KEY)
    return out


def _is_allowed_game(mode: str, team_a: list[str], team_b: list[str]) -> bool:
    n = 4 if mode == "4v4" else (5 if mode == "5v5" else 0)
    if not n:
        return False
    return (
        team_a.count(CPU_KEY) + max(0, n - len(team_a)) <= MAX_CPUS_PER_TEAM
        and team_b.count(CPU_KEY) + max(0, n - len(team_b)) <= MAX_CPUS_PER_TEAM
    )


def _meets_min_match_rallies(m: ing.MatchRecord) -> bool:
    return m.rally_count is None or m.rally_count >= MIN_MATCH_RALLIES


def _filter_min_session_rallies_packed(p: pbp_arrays.PackedRallies | None) -> pbp_arrays.PackedRallies | None:
    if p is None or not p.n_r:
        return p
    sess_rc = np.bincount(p.r_sess, minlength=len(p.sess_names))
    if not np.any(sess_rc < MIN_MATCH_RALLIES):
        return p
    return pbp_arrays.slice_packed_rallies(p, sess_rc[p.r_sess] >= MIN_MATCH_RALLIES)


def _rally_sort_key(r: dict) -> tuple[float, str, int]:
    rid = r["rally_id"]
    idx = rid.rfind("#")
    return (r["ts"], r["session"], int(rid[idx + 1 :]) if idx >= 0 else 0)


def compute_pbp_and_rapm(
    rallies: list[dict], box_res: dict, display_names: dict[str, str], mmr_rows: dict[str, dict],
    presorted: bool = False, packed=None, keep_lists: bool = True, diagnostics: bool = True,
    cached_diag: dict | None = None, warm_weights: dict | None = None, weights_out: dict | None = None,
) -> dict:
    if packed is None:
        if not presorted:
            rallies = sorted(rallies, key=_rally_sort_key)
        packed = pbp_arrays.pack_rallies(rallies)
    return pbp_model.compute_pbp_and_rapm(
        rallies, box_res, display_names, mmr_rows, packed,
        keep_lists=keep_lists, diagnostics=diagnostics,
        cached_diag=cached_diag, warm_weights=warm_weights, weights_out=weights_out,
    )


def _stable_match_id_seed(m: ing.MatchRecord) -> str:
    if m.source == "profiles":
        base_tok = m.source_id.split("@", 1)[0]
        return f"p|{base_tok}|{int(round(m.ts))}"
    if m.source == "vbr" and m.seed is not None:
        return f"v|{m.seed}|{int(round(m.ts))}|{m.mode}|{m.stage}"
    return f"{m.source}|{m.source_id}|{int(round(m.ts))}"


def _assign_match_ids(match_list: list[ing.MatchRecord]) -> list[str]:
    used: set[str] = set()
    out_ids: list[str] = []
    for m in match_list:
        seed_s = _stable_match_id_seed(m)
        attempt = 0
        while True:
            raw = seed_s if attempt == 0 else f"{seed_s}#{attempt}"
            cand = "m" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:10]
            if cand not in used:
                used.add(cand)
                out_ids.append(cand)
                break
            attempt += 1
    return out_ids


def build_site(
    local_root: pathlib.Path | None,
    submissions_dir: pathlib.Path | None,
    include_local: bool,
    out_path: pathlib.Path,
    pbp_archive_path: pathlib.Path | None = ROOT_DIR / "data" / "pbp_archive.json.gz",
    split: bool = False,
    history_in: pathlib.Path | None = None,
    history_out: pathlib.Path | None = None,
    timings_out: pathlib.Path | None = None,
    diagnostics_mode: str = "auto",
    write_caches: bool = False,
) -> None:
    import corpus_db
    import pbp_packed_io

    t0 = time.perf_counter()
    gc_was_enabled = gc.isenabled()
    gc.disable()
    sidecar_path = ROOT_DIR / "data" / "coord_sidecar.json.gz"
    has_arch = pbp_archive_path is not None and pbp_archive_path.exists()
    has_sidecar = sidecar_path.exists()
    db_path = corpus_db.find_corpus_db(submissions_dir)
    diag_cache = pbp_packed_io.load_diag_cache(db_path) if db_path is not None else None
    warm_weights = pbp_packed_io.load_warm_weights(db_path) if db_path is not None else None
    weights_out: dict | None = {} if (write_caches and db_path is not None) else None
    arch_fut = None
    sc_fut = None
    bg_ex = ThreadPoolExecutor(max_workers=2)
    try:
        if has_arch:
            arch_fut = bg_ex.submit(
                lambda p=pbp_archive_path: r2_sync.read_gzip_bytes_limited(p.read_bytes(), r2_sync.MAX_CORPUS_GZIP_DECOMP_BYTES)
            )
        if has_sidecar:
            sc_fut = bg_ex.submit(
                lambda p=sidecar_path: r2_sync.read_gzip_bytes_limited(p.read_bytes(), r2_sync.MAX_CORPUS_GZIP_DECOMP_BYTES)
            )
        blobs = ing.discover_profile_blobs(local_root, submissions_dir, include_local=include_local)
        sid_latest, _, name_to_sid = ing.build_identity_maps(blobs)
        raw_by_token = ing._collect_raw_matches_by_token(blobs, sid_latest, name_to_sid)
        t_disc = time.perf_counter()
        prof_recs, _ = ing.load_profile_matches(blobs, sid_latest, name_to_sid, raw_by_token=raw_by_token)
        t_prof = time.perf_counter()
        preparsed_vbr: dict[str, tuple[float, dict, list, list]] = {}
        vbr_recs, _ = ing.load_vbr_matches(local_root, submissions_dir, include_local, sid_latest, name_to_sid, vbr_cache_path=ROOT_DIR / ".cache" / "vbr_cache.json.gz", match_only=True, parsed_pbp_out=preparsed_vbr)
        t_vbr = time.perf_counter()
        matches, _ = ing.verify_and_deduplicate(prof_recs, vbr_recs, [])
        matches = [m for m in matches if _is_allowed_game(m.mode, m.team_a, m.team_b) and _meets_min_match_rallies(m)]
        t_dedup = time.perf_counter()

        display_names = {CPU_KEY: "[CPU]", **{f"SID::{sid}": nm for sid, nm in sid_latest.items()}}
        for m in matches:
            for k in m.team_a + m.team_b:
                if k not in display_names:
                    display_names[k] = _safe_display_name(k)

        all_keys = sorted({p for m in matches for p in (m.team_a + m.team_b)})
        human_keys = [p for p in all_keys if p != CPU_KEY]

        elo_map = compute_elo(matches, k_factor=32.0) if matches else {}
        bt_map, bt_se_map = compute_bradley_terry(
            matches, all_keys, lam=0.5, warm_weights=warm_weights, weights_out=weights_out, warm_key="bt_mmr",
        ) if matches else ({}, {})

        gp, wins, losses = Counter(), Counter(), Counter()
        for m in matches:
            wt = set(m.team_a if m.winner == "A" else m.team_b)
            for p in set(m.team_a + m.team_b):
                gp[p] += 1
                (wins if p in wt else losses)[p] += 1

        mmr_objs = []
        mmr_lookup: dict[str, dict] = {}
        for p in human_keys:
            obj = {
                "key": p, "name": display_names[p], "sid4": short_id(p),
                "bt_mmr": round(bt_map[p], 1), "bt_se": round(bt_se_map.get(p, 0.0), 1),
                "elo_mmr": round(elo_map[p], 1), "gp": gp[p], "w": wins[p], "l": losses[p],
            }
            mmr_objs.append(obj)
            mmr_lookup[p] = obj
        mmr_objs.sort(key=lambda r: (-r["bt_mmr"], -r["gp"], r["name"].lower()))

        mmr_key_to_idx = {r["key"]: i for i, r in enumerate(mmr_objs)}
        mmr_key_to_idx[CPU_KEY] = -1

        official_ranks = em.extract_official_ranks(blobs, sid_latest, name_to_sid)
        mmr_players = [
            [r["name"], r["sid4"], r["bt_mmr"], r["elo_mmr"], r["gp"], r["w"], r["l"], r["bt_se"], official_ranks.get(r["key"])]
            for r in mmr_objs
        ]
        ranked_matches = [m for m in matches if m.kind == "ranked"]
        ranked_mmr_players: list[list] = []
        ranked_mmr_lookup: dict[str, dict] = {}
        ranked_date_min = ""
        if ranked_matches:
            rk_keys = sorted({p for m in ranked_matches for p in (m.team_a + m.team_b)})
            rk_elo = compute_elo(ranked_matches, k_factor=32.0)
            rk_bt, rk_se = compute_bradley_terry(
                ranked_matches, rk_keys, lam=0.5, warm_weights=warm_weights, weights_out=weights_out, warm_key="bt_rk",
            )
            rk_gp, rk_w, rk_l = Counter(), Counter(), Counter()
            for m in ranked_matches:
                wt = set(m.team_a if m.winner == "A" else m.team_b)
                for p in set(m.team_a + m.team_b):
                    rk_gp[p] += 1
                    (rk_w if p in wt else rk_l)[p] += 1
            for p in rk_keys:
                if p != CPU_KEY and p in mmr_key_to_idx:
                    ranked_mmr_lookup[p] = {
                        "name": display_names[p], "bt_mmr": round(rk_bt[p], 1),
                        "elo_mmr": round(rk_elo[p], 1), "gp": rk_gp[p], "w": rk_w[p], "l": rk_l[p],
                    }
                    ranked_mmr_players.append([
                        mmr_key_to_idx[p], round(rk_bt[p], 1), round(rk_elo[p], 1),
                        rk_gp[p], rk_w[p], rk_l[p], round(rk_se.get(p, 0.0), 1),
                    ])
            ranked_mmr_players.sort(key=lambda r: (-r[1], -r[3], mmr_objs[r[0]]["name"].lower()))
            ranked_date_min = dt.datetime.fromtimestamp(sanitize.validate_timestamp(ranked_matches[0].ts, allow_zero=True), tz=dt.timezone.utc).strftime("%Y-%m-%d")
        match_ids = _assign_match_ids(matches)
        compact_matches = [
            [
                dt.datetime.fromtimestamp(sanitize.validate_timestamp(m.ts, allow_zero=True), tz=dt.timezone.utc).strftime("%Y-%m-%d %H:%M"),
                m.mode, m.stage, m.sets_a, m.sets_b, 1 if m.winner == "A" else 0,
                [mmr_key_to_idx[k] for k in m.team_a], [mmr_key_to_idx[k] for k in m.team_b],
                1 if m.kind == "ranked" else 0,
                mid,
            ]
            for m, mid in zip(matches, match_ids)
        ]
        t_mmr = time.perf_counter()

        box_data = ing.extract_box_matches(blobs, sid_latest, name_to_sid, raw_by_token=raw_by_token)
        box_matches = [
            bm for bm in box_data["matches"]
            if bm["total_rallies"] >= MIN_MATCH_RALLIES and _is_allowed_game(
                bm.get("mode", ""),
                [p["key"] for p in bm["players"] if p["team"] == "A"],
                [p["key"] for p in bm["players"] if p["team"] == "B"],
            )
        ]
        box_res = compute_box_metrics(box_matches)
        t_box = time.perf_counter()
        pre_arch = arch_fut.result() if arch_fut is not None else None
        _non_sub_gz = frozenset({"pbp_archive.json.gz", "player_history.json.gz", "player_history.new.json.gz"})
        has_extra_sub = bool(
            submissions_dir is not None and submissions_dir.exists()
            and (
                any(submissions_dir.glob("*.zip"))
                or any(p.name not in _non_sub_gz for p in submissions_dir.glob("*.json.gz"))
            )
        )
        can_fast_pbp = (
            db_path is not None and not include_local and not has_arch and not has_extra_sub
            and corpus_db.get_cached_vbr_pbp_seeds(db_path) is not None
        )
        rallies: list[dict] = []
        packed = None
        if can_fast_pbp:
            sc_doc = None
            if has_sidecar:
                import vbr_spatial
                sc_raw = sc_fut.result() if sc_fut is not None else None
                sc_doc = json.loads(sc_raw) if sc_raw is not None else vbr_spatial.load_sidecar(sidecar_path)
                if not isinstance(sc_doc, dict):
                    sc_doc = {}
            packed, pinfo = pbp_packed_io.load_or_update_packed_pbp(
                db_path, sid_latest, name_to_sid, sidecar_doc=sc_doc, write_cache=write_caches,
            )
            t_pbp_ext = t_pbp_sort = t_sidecar = time.perf_counter()
            if packed is not None:
                sc_st = pinfo.get("sidecar_stats") or {}
                if sc_st.get("matched_rallies"):
                    print(f"Attached spatial sidecar: {sc_st['matched_rallies']} rallies ({sc_st['with_snaps']} w/ snapshots, {sc_st['matched_contacts']} contacts)")
                if pinfo.get("cache_hit"):
                    print(f"Loaded columnar PBP cache ({packed.n_r} rallies, {pinfo.get('incr_sess', 0)} incremental sessions) in {pinfo.get('load_s', 0):.2f}s")
        if packed is None:
            pbp_data = ing.extract_pbp_rallies(
                local_root, include_local, sid_latest, name_to_sid,
                archive_path=pbp_archive_path, submissions_dir=submissions_dir,
                preloaded_archive_bytes=pre_arch,
                preparsed_vbr=preparsed_vbr,
                prof_recs=prof_recs,
                empty_cache_path=ROOT_DIR / ".cache" / "vbr_pbp_empty.json",
            )
            t_pbp_ext = time.perf_counter()
            rallies = [
                r for r in pbp_data["rallies"]
                if _is_allowed_game(r.get("mode", ""), r.get("team_pos", []), r.get("team_neg", []))
            ]
            sess_rc = Counter(r["session"] for r in rallies)
            rallies = [r for r in rallies if sess_rc[r["session"]] >= MIN_MATCH_RALLIES]
            rallies.sort(key=_rally_sort_key)
            t_pbp_sort = time.perf_counter()
            if has_sidecar:
                import vbr_spatial
                sc_raw = sc_fut.result() if sc_fut is not None else None
                sc_doc = json.loads(sc_raw) if sc_raw is not None else vbr_spatial.load_sidecar(sidecar_path)
                if not isinstance(sc_doc, dict):
                    sc_doc = {}
                sc_stats = vbr_spatial.attach_sidecar(rallies, sc_doc, sid_latest, name_to_sid)
                if sc_stats["matched_rallies"]:
                    print(f"Attached spatial sidecar: {sc_stats['matched_rallies']} rallies ({sc_stats['with_snaps']} w/ snapshots, {sc_stats['matched_contacts']} contacts)")
            if rallies:
                import serve_snaps
                import vbr_snaps
                ss_stats = serve_snaps.attach_serve_snap_features(rallies, db_path)
                if ss_stats["from_inline"] or ss_stats["from_db"]:
                    print(f"Attached serve snapshots: {ss_stats['from_inline'] + ss_stats['from_db']} serves ({ss_stats['from_db']} from DB across {ss_stats['seeds']} seeds)")
                st_stats = vbr_snaps.attach_setter_err_tags(rallies, db_path)
                if st_stats["from_inline"] or st_stats["from_db"]:
                    print(f"Attached setter error tags: {st_stats['from_inline'] + st_stats['from_db']} set errors ({st_stats['from_db']} from DB across {st_stats['seeds']} seeds)")
            t_sidecar = time.perf_counter()
            has_pbp = len(rallies) >= 200 and len({r["session"] for r in rallies}) >= 5
            packed = pbp_arrays.pack_rallies(rallies) if has_pbp else None
        else:
            packed = _filter_min_session_rallies_packed(packed)
            has_pbp = packed is not None and packed.n_r >= 200 and len(packed.sess_names) >= 5
            if not has_pbp:
                packed = None
        n_rallies_total = packed.n_r if packed is not None else len(rallies)
        run_diag = pbp_packed_io.should_run_diagnostics(diagnostics_mode, diag_cache, n_rallies_total)
        t_load = time.perf_counter()
        resolved_names = {k for k, v in display_names.items() if v != _safe_display_name(k)}
        if packed is not None and getattr(packed, "pid_names", None):
            for pid, ck in enumerate(packed.pid_keys):
                if ck in resolved_names:
                    continue
                cn = str(packed.pid_names[pid] or "").strip()
                if cn and not _STEAMID_RE.fullmatch(cn):
                    display_names[ck] = cn
                    if cn != _safe_display_name(ck):
                        resolved_names.add(ck)
        elif packed is not None and packed.n_c and packed.flat_contacts:
            unres = np.ones(packed.n_pid, dtype=bool)
            for k, pid in packed.key_to_pid.items():
                if k in resolved_names:
                    unres[pid] = False
            c_pid = packed.c_pid
            cand_c = np.flatnonzero((c_pid >= 0) & unres[np.maximum(c_pid, 0)])
            flat_cs = packed.flat_contacts
            for ci in cand_c.tolist():
                c = flat_cs[ci]
                ck = c.get("key")
                if not ck or ck in resolved_names:
                    continue
                cn = str(c.get("name") or "").strip()
                if cn and not _STEAMID_RE.fullmatch(cn):
                    display_names[ck] = cn
                    if cn != _safe_display_name(ck):
                        resolved_names.add(ck)
        else:
            for r in rallies:
                for c in r.get("contacts") or []:
                    ck = c.get("key")
                    if not ck or ck in resolved_names:
                        continue
                    cn = str(c.get("name") or "").strip()
                    if cn and not _STEAMID_RE.fullmatch(cn):
                        display_names[ck] = cn
                        if cn != _safe_display_name(ck):
                            resolved_names.add(ck)

        t_names = time.perf_counter()
        _desig_fut = bg_ex.submit(role_fast.find_designated_sets, packed) if packed is not None else None
        pbp_res = compute_pbp_and_rapm(
            rallies, box_res, display_names, mmr_lookup, presorted=True, packed=packed,
            keep_lists=False, diagnostics=run_diag, cached_diag=diag_cache,
            warm_weights=warm_weights, weights_out=weights_out,
        ) if has_pbp else {
            "k_epa": 10.0, "w_epa": 0.25, "repl_vpm": 0.0, "n_qual": 0, "pbp_rows": [], "raw_epas": [], "adj_epas": [], "markov_kinds": [], "markov_states": [], "cv_bench": [], "reliability": [],
        }
        t_pbp_core = time.perf_counter()
        if _desig_fut is not None:
            _desig_fut.result()
        t_pbp = time.perf_counter()

        def _pack_pbp_rows(rows: list[dict]) -> list[list]:
            return [[
                r["name"], r["sid4"], mmr_key_to_idx.get(r["key"], -1), r["arch"],
                r["vpm"], r["o_vpm"], r["d_vpm"], r["v_eff"], r["epa_100r"], r["o_epa_100r"], r["d_epa_100r"],
                r["usage"], r["true_hit"], r["att"], r["true_ace"], r["srv_err"], r["shank"],
                r["rapm"], r["srv_rapm"], r["side_rapm"], r["v_war"], r["slot_exp"], r["rallies"], r["touches"],
                r["bt_mmr"], r["elo_mmr"], r["gp"], r["w"], r["l"], r["box_m"], r["box_mvp_r"], r["box_margin"],
                r["box_bpm8"], r["vpm_se"], r["rec_vpm"], r["rec_veff"], r["rec_r"], r["pbp_s"], r["box_rates"],
            ] for r in rows]

        ranked_pbp_players: list[list] = []
        ranked_pbp_meta = {
            "ranked_pbp_rallies": 0, "ranked_pbp_sessions": 0, "ranked_pbp_qualified": 0,
            "ranked_k_epa": None, "ranked_w_epa": None,
        }

        match_to_sess = (
            em.match_sessions_to_matches(matches, packed, min_rallies=MIN_MATCH_RALLIES)
            if (has_pbp and packed is not None)
            else {}
        )

        def _compute_ranked_pbp() -> tuple[list[list], dict]:
            rk_sess_ids = {si for mi, si in match_to_sess.items() if matches[mi].kind == "ranked"}
            if len(rk_sess_ids) < 5:
                return [], ranked_pbp_meta
            rk_mask = np.isin(packed.r_sess, list(rk_sess_ids))
            if int(rk_mask.sum()) >= 200:
                rk_packed = pbp_arrays.slice_packed_rallies(packed, rk_mask)
                rk_empty_box = {"player_box": {}, "weights": [], "bpm_r2": 0.0}
                rk_res = compute_pbp_and_rapm(
                    [], rk_empty_box, display_names, ranked_mmr_lookup,
                    presorted=True, packed=rk_packed, keep_lists=False, diagnostics=False,
                    warm_weights=(warm_weights.get("rk_pbp") if isinstance(warm_weights, dict) else None),
                )
                return (
                    _pack_pbp_rows([r for r in rk_res["pbp_rows"] if r["is_qual"]]),
                    {
                        "ranked_pbp_rallies": int(rk_packed.n_r),
                        "ranked_pbp_sessions": len(rk_sess_ids),
                        "ranked_pbp_qualified": rk_res["n_qual"],
                        "ranked_k_epa": rk_res["k_epa"],
                        "ranked_w_epa": rk_res["w_epa"],
                    },
                )
            return [], ranked_pbp_meta

        bg_cpu = {"ranked_pbp": 0.0, "spec": 0.0}
        def _timed_rk():
            ts0 = time.perf_counter(); out = _compute_ranked_pbp(); bg_cpu["ranked_pbp"] = time.perf_counter() - ts0; return out
        # Overlap independent history update, recent uploads, and ranked PBP with role & match models.
        _rk_fut = bg_ex.submit(_timed_rk) if (has_pbp and packed is not None and ranked_matches) else None
        _hist_fut = (
            bg_ex.submit(
                player_history.update_and_export,
                mmr_objs, pbp_res["pbp_rows"],
                mmr_matches_n=len(matches), pbp_rallies_n=n_rallies_total,
                history_in=history_in, history_out=history_out,
            )
            if (history_in is not None or history_out is not None)
            else None
        )
        _uploads_fut = bg_ex.submit(em.extract_recent_uploads, submissions_dir, None)

        t_roles0 = time.perf_counter()
        roles_res, role_ctx = rm.compute_role_metrics(
            rallies, box_matches, pbp_res["pbp_rows"], mmr_key_to_idx, display_names,
            oof_std_epas=pbp_res["raw_epas"], packed=packed, std_epas_flat=pbp_res.get("raw_epas_flat"),
            blk_epas_flat=pbp_res.get("adj_epas_flat"),
            diagnostics=run_diag, cached_diag=diag_cache, warm_weights=warm_weights, weights_out=weights_out,
        ) if has_pbp else (None, None)
        t_roles_main = time.perf_counter()
        if _rk_fut is not None:
            ranked_pbp_players, ranked_pbp_meta = _rk_fut.result()
        t_rk_done = time.perf_counter()

        spec_res, match_grades = None, {}
        spec_trends: dict = {}
        radar_ev: dict = {}
        t_grades_done = t_rk_done
        if has_pbp and role_ctx:
            def _timed_spec():
                ts0 = time.perf_counter()
                out = em.compute_specialist_metrics(
                    rallies, role_ctx["sess_fold"], role_ctx["oof_std_epas"],
                    role_ctx["v_pg_by_rally"], mmr_key_to_idx, display_names,
                    {r["key"]: r for r in pbp_res["pbp_rows"]}, role_ctx["p_rallies"], role_ctx["p_names"],
                    packed=packed, std_epas_flat=pbp_res.get("adj_epas_flat"), trends_out=spec_trends,
                    diagnostics=run_diag, cached_diag=diag_cache, warm_weights=warm_weights,
                    weights_out=weights_out, radar_out=radar_ev,
                )
                bg_cpu["spec"] = time.perf_counter() - ts0
                return out
            _f_spec = bg_ex.submit(_timed_spec)
            match_grades = em.compute_match_grade_sheets(
                matches, rallies, pbp_res["adj_epas"],
                role_ctx["rally_role_deltas"], mmr_key_to_idx, display_names,
                packed=packed, epas_flat=pbp_res.get("adj_epas_flat"),
                role_code=role_ctx.get("role_code"), role_delta=role_ctx.get("role_delta"),
                lib_threat_p=role_ctx.get("lib_threat_p"), match_to_sess=match_to_sess,
                r_epa_xfer=pbp_res.get("r_epa_xfer"),
            )
            t_grades_done = time.perf_counter()
            spec_res = _f_spec.result()
        t_spec_done = time.perf_counter()

        if write_caches and db_path is not None and has_pbp:
            import sqlite3 as _sq
            cconn = _sq.connect(str(db_path))
            try:
                with cconn:
                    if run_diag and roles_res and spec_res:
                        sm_d = spec_res.get("meta") or {}
                        pbp_packed_io.save_diag_cache(cconn, {
                            "updated_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                            "n_rallies": n_rallies_total,
                            "w_epa": pbp_res["w_epa"],
                            "cv_bench": pbp_res["cv_bench"],
                            "reliability": pbp_res["reliability"],
                            "role_rel": roles_res["rel"],
                            "srv_diag": {
                                k: sm_d.get(k) for k in (
                                    "srv_rapm_sb", "srv_rapm_sess_sb", "disr_rapm_sess_sb",
                                    "srv_oof_r_won", "srv_oof_res_coord", "srv_oof_res_nocoord",
                                    "srv_oof_res_snap", "srv_oof_res_nosnap",
                                )
                            },
                        })
                    if weights_out:
                        pbp_packed_io.save_warm_weights(cconn, weights_out)
            finally:
                cconn.close()

        pbp_players = _pack_pbp_rows(pbp_res["pbp_rows"])
        supporter_hashes = _load_supporter_hashes()
        owner_hashes = _load_owner_hashes()
        all_sup_hashes = supporter_hashes | owner_hashes
        supporters = {
            "mmr": [i for i, r in enumerate(mmr_objs) if _is_supporter_key(r["key"], all_sup_hashes)],
            "pbp": [i for i, r in enumerate(pbp_res["pbp_rows"]) if _is_supporter_key(r["key"], all_sup_hashes)],
            "owner_mmr": [i for i, r in enumerate(mmr_objs) if _is_supporter_key(r["key"], owner_hashes)],
            "owner_pbp": [i for i, r in enumerate(pbp_res["pbp_rows"]) if _is_supporter_key(r["key"], owner_hashes)],
        }

        date_min = dt.datetime.fromtimestamp(matches[0].ts, tz=dt.timezone.utc).strftime("%Y-%m-%d") if matches else ""
        date_max = dt.datetime.fromtimestamp(matches[-1].ts, tz=dt.timezone.utc).strftime("%Y-%m-%d") if matches else ""

        mmr_hist: dict[int, dict] = {}
        pbp_only_hist: dict[int, dict] = {}
        hist_meta: dict = {"history_days": 0, "history_has_prev": False, "history_windows": []}
        if _hist_fut is not None:
            mmr_hist, pbp_only_hist, hist_meta = _hist_fut.result()
        mmr_t14: dict[int, dict] = {}
        pbp_only_t14: dict[int, dict] = {}
        trend14_meta: dict = {"trend14_start": "", "trend14_end": ""}
        if has_pbp and role_ctx and roles_res:
            import role_trends as rt
            pk_by_mmr = {i: r["key"] for i, r in enumerate(mmr_objs)}
            pk_by_name_id = {(r["name"], r["sid4"]): r["key"] for r in pbp_res["pbp_rows"]}
            def _allowed(rows: list[list]) -> set[str]:
                out_s: set[str] = set()
                for row in rows:
                    mi = row[2]
                    if isinstance(mi, int) and mi in pk_by_mmr:
                        out_s.add(pk_by_mmr[mi])
                    elif (row[0], row[1]) in pk_by_name_id:
                        out_s.add(pk_by_name_id[(row[0], row[1])])
                return out_s
            allowed_roles = {
                "spk": _allowed(roles_res["spikers"]),
                "set": _allowed(roles_res["setters"]),
                "lib": _allowed(roles_res["liberos"]),
                "srv": _allowed((spec_res or {}).get("servers") or []),
                "blk": _allowed((spec_res or {}).get("blockers") or []),
            }
            all_t14 = {**(role_ctx.get("role_trends") or {}), **spec_trends}
            mmr_t14, pbp_only_t14 = rt.split_for_export(all_t14, allowed_roles, mmr_key_to_idx, pbp_res["pbp_rows"])
            trend14_meta = {"trend14_start": role_ctx.get("trend14_start", ""), "trend14_end": role_ctx.get("trend14_end", "")}
        player_radars = None
        if has_pbp and role_ctx and packed is not None and match_grades:
            import player_radar as pr
            player_radars = pr.compute_player_radars_adv(
                len(mmr_players), matches, match_grades, packed, match_to_sess,
                mmr_key_to_idx, role_ctx.get("role_code"), role_ctx.get("role_delta"), radar_ev,
            )
        all_uploads = _uploads_fut.result()
        recent_uploads = all_uploads[-30:]
        contributors = em.compute_contributors(all_uploads, mmr_objs, pbp_res["pbp_rows"], min_uploads=15)
        blacklist_data = bl.build_blacklist_export(mmr_objs, pbp_res["pbp_rows"])
        bl_mmr = {int(x[0]) for x in blacklist_data["mmr"]}
        bl_pbp = {int(x[0]) for x in blacklist_data["pbp"]}
        if bl_mmr or bl_pbp:
            supporters = {
                "mmr": [i for i in supporters["mmr"] if i not in bl_mmr],
                "pbp": [i for i in supporters["pbp"] if i not in bl_pbp],
                "owner_mmr": [i for i in supporters["owner_mmr"] if i not in bl_mmr],
                "owner_pbp": [i for i in supporters["owner_pbp"] if i not in bl_pbp],
            }
            contributors = {
                "mmr": [x for x in contributors["mmr"] if int(x[0]) not in bl_mmr],
                "pbp": [x for x in contributors["pbp"] if int(x[0]) not in bl_pbp],
            }
        portraits_data = portraits.build_portraits_export(db_path, mmr_objs, pbp_res["pbp_rows"])
        t_roles = time.perf_counter()

        bundle = {
            "meta": {
                "generated_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
                "date_min": date_min, "date_max": date_max, "has_pbp": has_pbp,
                "mmr_matches": len(matches), "mmr_players": len(mmr_players),
                "ranked_matches": len(ranked_matches), "ranked_date_min": ranked_date_min,
                **ranked_pbp_meta,
                "pbp_rallies": n_rallies_total,
                "pbp_sessions": len(packed.sess_names) if packed is not None else len({r["session"] for r in rallies}),
                "pbp_contacts": packed.n_c if packed is not None else sum(len(r["contacts"]) for r in rallies),
                "pbp_qualified": pbp_res["n_qual"],
                "box_matches": len(box_matches), "k_epa": pbp_res["k_epa"], "default_w_epa": pbp_res["w_epa"], "default_m": 200.0,
                "repl_vpm": pbp_res["repl_vpm"], "bo3_slope": BO3_21_SLOPE, "bo3_rallies": BO3_21_RALLIES,
                "bpm_r2": box_res["bpm_r2"], "recent_uploads": recent_uploads,
                **hist_meta, **trend14_meta,
            },
            "mmr_players": mmr_players, "ranked_mmr_players": ranked_mmr_players,
            "matches": compact_matches, "pbp_players": pbp_players, "ranked_pbp_players": ranked_pbp_players,
            "markov_kinds": pbp_res["markov_kinds"], "markov_states": pbp_res["markov_states"],
            "cv_bench": pbp_res["cv_bench"], "bpm_weights": box_res["weights"], "reliability": pbp_res["reliability"],
            "roles": roles_res, "specialists": spec_res, "match_grades": match_grades,
            "supporters": supporters, "contributors": contributors, "portraits": portraits_data,
            "blacklist": blacklist_data,
            "_mmr_hist": mmr_hist, "_pbp_hist": pbp_only_hist,
            "_mmr_t14": mmr_t14, "_pbp_t14": pbp_only_t14,
            "_player_radars": player_radars,
        }

        check_finite(bundle)
        t_finite = time.perf_counter()
        exp = ge.export_site(
            bundle, ROOT_DIR / "web", out_path,
            split=split, favicon_path=ROOT_DIR / "favicon.svg",
        )
        t_export = time.perf_counter()
        rmeta = roles_res["meta"] if roles_res else None
        role_summary = (f"; roles qualified: {rmeta['spiker_qualified_n']} spikers, {rmeta['setter_qualified_n']} setters, {rmeta['libero_qualified_n']} liberos") if rmeta else ""
        split_note = f", summary={exp['summary_bytes']:,}B ({exp['player_bucket_count']}p/{exp['match_bucket_count']}m buckets)" if split else ""
        print(f"Built {out_path} ({exp['html_bytes']:,} bytes{split_note}): {len(matches)} matches, {len(mmr_players)} MMR players, {n_rallies_total} PBP rallies ({pbp_res['n_qual']} qualified){role_summary}")
        pbp_t = pbp_res.get("_timings") or {}
        role_t = (role_ctx or {}).get("_timings") or {}
        ge_t = exp.get("timings") or {}
        timings_doc = {
            "total": round(t_export - t0, 3),
            "mmr": {
                "total": round(t_mmr - t0, 3), "discover_blobs": round(t_disc - t0, 3),
                "load_profiles": round(t_prof - t_disc, 3), "load_vbr": round(t_vbr - t_prof, 3),
                "dedup": round(t_dedup - t_vbr, 3), "elo_bt_pack": round(t_mmr - t_dedup, 3),
            },
            "load": {
                "total": round(t_load - t_mmr, 3), "box": round(t_box - t_mmr, 3),
                "pbp_extract": round(t_pbp_ext - t_box, 3), "pbp_filter_sort": round(t_pbp_sort - t_pbp_ext, 3),
                "sidecar": round(t_sidecar - t_pbp_sort, 3), "pack_rallies": round(t_load - t_sidecar, 3),
            },
            "pbp": {
                "total": round(t_pbp - t_load, 3), "resolve_names": round(t_names - t_load, 3),
                "desig_wait": round(t_pbp - t_pbp_core, 3), **pbp_t,
            },
            "roles": {
                "total": round(t_roles - t_pbp, 3), "roles_wall": round(t_roles_main - t_roles0, 3),
                "ranked_pbp_wait": round(t_rk_done - t_roles_main, 3), "ranked_pbp_cpu": round(bg_cpu["ranked_pbp"], 3),
                "match_grades": round(t_grades_done - t_rk_done, 3), "spec_wait": round(t_spec_done - t_grades_done, 3),
                "spec_cpu": round(bg_cpu["spec"], 3), "hist_uploads_wait": round(t_roles - t_spec_done, 3),
                "role_detail": role_t,
            },
            "export": {
                "total": round(t_export - t_roles, 3), "check_finite": round(t_finite - t_roles, 3),
                "gold_export": round(t_export - t_finite, 3), **ge_t,
            },
        }
        if timings_out is not None:
            timings_out.parent.mkdir(parents=True, exist_ok=True)
            timings_out.write_text(json.dumps(timings_doc, indent=2), encoding="utf-8")
        print(
            f"Timings: total={timings_doc['total']:.2f}s | "
            f"mmr={timings_doc['mmr']['total']:.2f}s (disc={timings_doc['mmr']['discover_blobs']:.2f}, prof={timings_doc['mmr']['load_profiles']:.2f}, vbr={timings_doc['mmr']['load_vbr']:.2f}, dedup={timings_doc['mmr']['dedup']:.2f}, elo_bt={timings_doc['mmr']['elo_bt_pack']:.2f}) | "
            f"load={timings_doc['load']['total']:.2f}s (box={timings_doc['load']['box']:.2f}, pbp_ext={timings_doc['load']['pbp_extract']:.2f}, sort={timings_doc['load']['pbp_filter_sort']:.2f}, sidecar={timings_doc['load']['sidecar']:.2f}, pack={timings_doc['load']['pack_rallies']:.2f})"
        )
        print(
            f"Timings (models/export): "
            f"pbp={timings_doc['pbp']['total']:.2f}s (markov={pbp_t.get('markov', 0):.2f}, accum={pbp_t.get('accum', 0):.2f}, rapm={pbp_t.get('rapm', 0):.2f}, cv_rel={pbp_t.get('cv_rel_se', 0):.2f}[se={pbp_t.get('rapm_se_cpu', 0):.2f}], synth={pbp_t.get('synth', 0):.2f}) | "
            f"roles={timings_doc['roles']['total']:.2f}s (fold={role_t.get('fold_stats', 0):.2f}, accum={role_t.get('accum_main', 0):.2f}, models={role_t.get('models_wall', 0):.2f}[spk={role_t.get('spk_cpu', 0):.2f},lib={role_t.get('lib_cpu', 0):.2f},setA={role_t.get('set_arch_cpu', 0):.2f}], rk_wait={timings_doc['roles']['ranked_pbp_wait']:.2f}[cpu={bg_cpu['ranked_pbp']:.2f}], grades={timings_doc['roles']['match_grades']:.2f}, spec_wait={timings_doc['roles']['spec_wait']:.2f}[cpu={bg_cpu['spec']:.2f}]) | "
            f"export={timings_doc['export']['total']:.2f}s (finite={timings_doc['export']['check_finite']:.2f}, hist={ge_t.get('precompute_hist', 0):.2f}, prep={ge_t.get('prep_buckets', 0):.2f}, write={ge_t.get('write_files', 0):.2f})"
        )
    finally:
        bg_ex.shutdown(wait=True)
        if gc_was_enabled:
            gc.enable()


def main() -> None:
    parser = argparse.ArgumentParser(description="Build Just Volleyball analytics site (standalone or Gold split).")
    parser.add_argument("--submissions", type=pathlib.Path, default=ROOT_DIR / "data" / "submissions", help="Folder of submitted .zip files")
    parser.add_argument("--local-root", type=pathlib.Path, default=ing.DEFAULT_LOCAL_ROOT, help="Local Godot userdata root")
    parser.add_argument("--no-local", action="store_true", help="Build strictly from submitted files without local userdata")
    parser.add_argument("--pbp-archive", type=pathlib.Path, default=ROOT_DIR / "data" / "pbp_archive.json.gz", help="Path to archived PBP rallies file")
    parser.add_argument("--no-pbp-archive", action="store_true", help="Skip reading/writing data/pbp_archive.json.gz")
    parser.add_argument("--out", type=pathlib.Path, default=ROOT_DIR / "index.html", help="Output HTML path")
    parser.add_argument("--split", action="store_true", help="Emit Gold split static JSON payloads alongside index.html")
    parser.add_argument("--history-file", type=pathlib.Path, default=None, help="Existing player_history.json.gz to read")
    parser.add_argument("--history-out", type=pathlib.Path, default=None, help="Updated player_history.json.gz to write")
    parser.add_argument("--timings-out", type=pathlib.Path, default=None, help="Optional JSON path for detailed phase timings")
    parser.add_argument("--diagnostics-mode", choices=("auto", "always", "cached"), default="auto", help="Diagnostic cadence (auto=24h/2%% growth, always, cached)")
    parser.add_argument("--write-caches", action="store_true", help="Persist columnar PBP, diagnostics, and warm-start weights into Silver DB")
    args = parser.parse_args()
    pbp_arch = None if args.no_pbp_archive else args.pbp_archive
    # Skip redundant cyclic GC sweeps right before short-lived CLI process exit.
    gc.disable()
    build_site(
        args.local_root, args.submissions, not args.no_local, args.out,
        pbp_archive_path=pbp_arch, split=args.split,
        history_in=args.history_file, history_out=args.history_out,
        timings_out=args.timings_out,
        diagnostics_mode=args.diagnostics_mode,
        write_caches=args.write_caches,
    )


if __name__ == "__main__":
    main()
