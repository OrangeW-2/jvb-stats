"""Gate 1 benchmark: `.vbr`-reconstructed PBP against local `.vbtsess` ground truth.

Runs the production analytics twice over the same set of paired matches: once
with true `.vbtsess` PBP and once with `vbr_pbp.reconstruct_vbr_session_rallies`
output. Then it aligns rallies, reports contact-kind agreement, and correlates
per-player metrics between the two sources.

Usage:
    python scripts/vbr_pbp_bench.py [--limit N] [--json out.json] [--verbose]
"""

from __future__ import annotations

import argparse
import collections
import difflib
import json
import math
import os
import pathlib
import sys

ROOT = pathlib.Path(os.environ.get("APPDATA", "")) / "Godot" / "app_userdata" / "volleyball"
ROOT_DIR = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR / "src"))

import build_site as bs
import extra_metrics as em
import ingest
import role_metrics as rm
import vbt_ingest
import vbr_pbp

PASS_KINDS = {"bump", "receive", "dig", "shank"}
HIT_KINDS = {"attack", "tip", "dump"}
COARSE = {
    "serve": "serve", "block": "block", "carom": "carom", "set": "set",
    "bump": "pass", "receive": "pass", "dig": "pass", "shank": "pass",
    "attack": "hit", "tip": "hit", "dump": "hit",
}

# metric -> (row list, index, sample list, sample index, minimum sample)
SPK_METRICS = {"Kill%": (15, 6), "TrueHit%": (14, 6), "EPA/100att": (10, 6)}
SET_METRICS = {"Attackable%": (13, 6), "EPA/100act": (9, 6)}
LIB_METRICS = {"In-Sys%": (16, 6), "Clean%": (17, 6), "EPA/100fc": (10, 6)}
BLK_METRICS = {"Stuff%": (12, 5), "BlkEPA": (10, 5)}
SRV_METRICS = {"Ace%": (11, 5), "Err%": (12, 5), "SvEPA": (10, 5), "Float%": (15, 5)}
PBP_METRICS = {"VPM": "vpm", "O-EPA/100R": "o_epa_100r", "D-EPA/100R": "d_epa_100r", "RAPM": "rapm"}


def _pearson(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 3:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    sy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if sx <= 1e-12 or sy <= 1e-12:
        return None
    cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    return cov / (sx * sy)


def _rank(vs: list[float]) -> list[float]:
    order = sorted(range(len(vs)), key=lambda i: vs[i])
    out = [0.0] * len(vs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and vs[order[j + 1]] == vs[order[i]]:
            j += 1
        avg = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            out[order[k]] = avg
        i = j + 1
    return out


def _spearman(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 3:
        return None
    return _pearson(_rank(xs), _rank(ys))


def _align(win_a: list[int], win_b: list[int]) -> list[tuple[int, int]]:
    """Align two rally winner sequences (insertions/deletions tolerated)."""
    sm = difflib.SequenceMatcher(None, win_a, win_b, autojunk=False)
    pairs: list[tuple[int, int]] = []
    for blk in sm.get_matching_blocks():
        if blk.size < 2:
            continue
        for k in range(blk.size):
            pairs.append((blk.a + k, blk.b + k))
    return pairs


def discover_pairs() -> list[tuple[str, pathlib.Path, dict, list, list, dict, list]]:
    sid_latest, _, name_to_sid = ingest.build_identity_maps(
        ingest.discover_profile_blobs(ROOT, ROOT_DIR / "data" / "submissions", include_local=True)
    )
    entries = vbt_ingest._load_local_vbtsess_entries(ROOT, ROOT_DIR / ".cache" / "vbt_cache.json.gz")
    sess_by_seed: dict[int, dict] = {}
    for item in entries:
        ent = item["ent"]
        if ent.get("skip"):
            continue
        seed = ent["hdr"]["meta"].get("match_seed")
        sess_by_seed.setdefault(seed, item)
    out = []
    for p in sorted((ROOT / "replays").glob("*.vbr")):
        meta, slots, events = ingest.read_vbr_file_meta_slots_events(p, keep_event_kinds=None)
        if not meta.get("online") or int(meta.get("team_size") or 0) not in (4, 5):
            continue
        item = sess_by_seed.get(meta.get("match_seed"))
        if item is None:
            continue
        out.append((p.name, p, meta, slots, events, item, [sid_latest, name_to_sid]))
    return out


def _cpu_ok(team: list[str]) -> bool:
    return sum(1 for k in team if k == ingest.CPU_KEY) <= 1


def collect_rallies(pairs, limit: int | None) -> tuple[list[dict], list[dict], dict]:
    vb: list[dict] = []
    vr: list[dict] = []
    diag = {"pairs": 0, "winner_agree": [], "kind_conf": collections.Counter(), "seq": []}
    used = 0
    for name, path, meta, slots, events, item, ident in pairs:
        if limit is not None and used >= limit:
            break
        sid_latest, name_to_sid = ident
        ts = path.stat().st_mtime
        stats = collections.Counter()
        srs, _, _ = vbt_ingest._parse_session_rallies(
            item["name"], ts, item["ent"]["hdr"], item["ent"]["events"], sid_latest, name_to_sid, stats
        )
        rec = vbr_pbp.reconstruct_vbr_session_rallies(name, ts, meta, slots, events, sid_latest, name_to_sid)
        if not srs or not rec:
            continue
        if not all(_cpu_ok(r["team_pos"]) and _cpu_ok(r["team_neg"]) for r in srs + rec):
            continue
        used += 1
        diag["pairs"] += 1
        pairs_idx = _align([r["winner_side"] for r in srs], [r["winner_side"] for r in rec])
        if pairs_idx:
            agree = sum(1 for a, b in pairs_idx if srs[a]["winner_side"] == rec[b]["winner_side"])
            diag["winner_agree"].append((agree, len(pairs_idx)))
        team_hit = team_tot = 0
        for a, b in pairs_idx:
            sa, rb = srs[a], rec[b]
            if set(sa["team_pos"]) == set(rb["team_pos"]):
                team_hit += 1
            team_tot += 1
            for ca, cb in zip(sa["contacts"], rb["contacts"]):
                diag["kind_conf"][(ca["kind"], cb["kind"])] += 1
        diag["seq"].append((name, len(srs), len(rec), team_hit, team_tot))
        vb.extend(srs)
        vr.extend(rec)
    return vb, vr, diag


def metric_table(rallies: list[dict], box_matches: list[dict], display_names: dict[str, str]) -> dict[str, dict[str, float]]:
    # The per-source subsets are gate samples, not the published dataset, so the
    # global role-grade ordering invariants are checked by the site build instead.
    rm.INVARIANT_MIN_RALLIES = 10 ** 9
    box_res = bs.compute_box_metrics(box_matches)
    pbp = bs.compute_pbp_and_rapm(rallies, box_res, display_names, {})
    rows = {r["key"]: r for r in pbp["pbp_rows"]}
    role, ctx = rm.compute_role_metrics(rallies, box_matches, pbp["pbp_rows"], {}, display_names)
    spec = em.compute_specialist_metrics(
        rallies, ctx["sess_fold"], ctx["oof_std_epas"], ctx["v_pg_by_rally"], {},
        display_names, {r["key"]: r for r in pbp["pbp_rows"]}, ctx["p_rallies"], ctx["p_names"],
    )
    table: dict[str, dict[str, float]] = collections.defaultdict(dict)
    for r in rows.values():
        for label, field in PBP_METRICS.items():
            if r.get(field) is not None:
                table[r["key"]][label] = float(r[field])
        table[r["key"]]["att"] = float(r.get("att") or 0)
        table[r["key"]]["rallies"] = float(r.get("rallies") or 0)
    for rows_l, spec_map in ((role["spikers"], SPK_METRICS), (role["setters"], SET_METRICS), (role["liberos"], LIB_METRICS)):
        for row in rows_l:
            key = row[0]
            for label, (idx, sidx) in spec_map.items():
                if row[idx] is not None:
                    table[key][label] = float(row[idx])
                    table[key][label + "_n"] = float(row[sidx])
    for row in spec["blockers"]:
        for label, (idx, sidx) in BLK_METRICS.items():
            if row[idx] is not None:
                table[row[0]][label] = float(row[idx])
                table[row[0]][label + "_n"] = float(row[sidx])
    for row in spec["servers"]:
        for label, (idx, sidx) in SRV_METRICS.items():
            if row[idx] is not None:
                table[row[0]][label] = float(row[idx])
                table[row[0]][label + "_n"] = float(row[sidx])
    return table


# Per-player rates need a floor or the comparison is dominated by +-1 event noise
# (a 5% rate on a 20-event sample moves by 5 points per event). Pass --min-scale to
# raise every floor and see the high-sample convergence instead.
MIN_SAMPLE = {
    "Kill%": 30, "TrueHit%": 30, "EPA/100att": 30,
    "Attackable%": 30, "EPA/100act": 30,
    "In-Sys%": 30, "Clean%": 30, "EPA/100fc": 30,
    "Stuff%": 10, "BlkEPA": 10,
    "Ace%": 30, "Err%": 30, "SvEPA": 30, "Float%": 30,
    "VPM": 100, "O-EPA/100R": 100, "D-EPA/100R": 100, "RAPM": 100,
}


def compare(a: dict[str, dict[str, float]], b: dict[str, dict[str, float]]) -> list[tuple]:
    labels = sorted({k for d in a.values() for k in d} & set(MIN_SAMPLE))
    out = []
    for label in labels:
        need = MIN_SAMPLE[label]
        xs, ys, keys = [], [], []
        for key, row in a.items():
            other = b.get(key)
            if not other or label not in row or label not in other:
                continue
            if row.get(label + "_n", need) < need or other.get(label + "_n", need) < need:
                continue
            xs.append(row[label])
            ys.append(other[label])
            keys.append(key)
        r = _pearson(xs, ys)
        rho = _spearman(xs, ys)
        if not xs:
            out.append((label, 0, None, None, None, None))
            continue
        mae = sum(abs(x - y) for x, y in zip(xs, ys)) / len(xs)
        bias = sum(y - x for x, y in zip(xs, ys)) / len(xs)
        out.append((label, len(xs), r, rho, mae, bias))
    return out


FORBIDDEN_KEYS = {"cfg", "chat", "p"}


def _walk_keys(obj, out: set[str]) -> None:
    if isinstance(obj, dict):
        out.update(obj.keys())
        for v in obj.values():
            _walk_keys(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _walk_keys(v, out)


def gate2_roundtrip(zip_path: pathlib.Path) -> int:
    """Verify a collector `v1.1` bundle round-trips to identical PBP."""
    import zipfile

    ok = True
    with zipfile.ZipFile(zip_path, "r") as zf:
        by_norm = {n.replace("\\", "/"): n for n in zf.namelist()}
        manifest = json.loads(zf.read(by_norm["manifest.json"]).decode("utf-8"))
        entries = json.loads(zf.read(by_norm["replays/vbr_replays.json"]).decode("utf-8"))
    counts = manifest.get("counts", {})
    version = str(manifest.get("collector_version"))
    errors = list(manifest.get("errors") or [])
    size_mb = zip_path.stat().st_size / (1024 * 1024)
    print(f"collector_version={version}  vbr_errors={counts.get('vbr_errors')}  "
          f"entries={len(entries)}  zip={size_mb:.2f} MB  manifest_errors={len(errors)}")
    for label, good in (
        ("version == 1.1", version == "1.1"),
        ("vbr_errors == 0", int(counts.get("vbr_errors") or 0) == 0),
        ("zip < 3 MB", size_mb < 3.0),
        ("no manifest errors", not errors),
    ):
        print(f"  [{'PASS' if good else 'FAIL'}] {label}")
        ok = ok and good

    sid_latest, _, name_to_sid = ingest.build_identity_maps(
        ingest.discover_profile_blobs(None, ROOT_DIR / "data" / "submissions", include_local=False)
    )
    bad, same, differ = 0, 0, []
    for item in entries:
        keys: set[str] = set()
        _walk_keys(item, keys)
        leaked = sorted(keys & FORBIDDEN_KEYS)
        if leaked:
            bad += 1
            if len(differ) < 5:
                differ.append(f"{item.get('file')}: leaked keys {leaked}")
        raw_path = ROOT / "replays" / str(item.get("file", ""))
        if not raw_path.exists():
            continue
        meta, slots, events = ingest.read_vbr_file_meta_slots_events(raw_path, keep_event_kinds=None)
        raw = vbr_pbp.reconstruct_vbr_session_rallies(
            raw_path.name, _vbr_ts(item), meta, slots, events, sid_latest, name_to_sid
        )
        compact = vbr_pbp.reconstruct_vbr_session_rallies(
            str(item.get("file")), _vbr_ts(item), item.get("meta") or {},
            item.get("slots") or [], item.get("events") or [], sid_latest, name_to_sid,
        )
        if raw == compact:
            same += 1
        else:
            differ.append(str(item.get("file")))
    print(f"  [{'PASS' if bad == 0 else 'FAIL'}] no cfg/chat/3D-position keys in vbr_replays.json")
    print(f"  [{'PASS' if not differ else 'FAIL'}] round-trip identical: {same} match(es), {len(differ)} differ")
    for d in differ[:5]:
        print(f"      {d}")
    ok = ok and bad == 0 and not differ and same > 0
    print("GATE 2:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


def _vbr_ts(item: dict) -> float:
    mt = str(item.get("mtime_utc") or "")
    try:
        import datetime as dt

        return dt.datetime.fromisoformat(mt.replace("Z", "+00:00")).timestamp()
    except Exception:
        return 0.0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--json", type=pathlib.Path, default=None)
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--collector-zip", type=pathlib.Path, default=None, help="Run Gate 2 on a collector bundle")
    ap.add_argument("--min-scale", type=float, default=1.0, help="Multiply every MIN_SAMPLE floor")
    args = ap.parse_args()

    if args.collector_zip is not None:
        return gate2_roundtrip(args.collector_zip)

    pairs = discover_pairs()
    print(f"paired local matches: {len(pairs)}")
    vb, vr, diag = collect_rallies(pairs, args.limit)
    print(f"reconstructed rallies: .vbtsess={len(vb)} .vbr={len(vr)}")
    hit = sum(h for h, _ in diag["winner_agree"])
    tot = sum(n for _, n in diag["winner_agree"])
    print(f"winner agreement: {hit}/{tot} = {100.0 * hit / max(1, tot):.2f}%")
    th = sum(x[3] for x in diag["seq"])
    tt = sum(x[4] for x in diag["seq"])
    print(f"team_pos agreement: {th}/{tt} = {100.0 * th / max(1, tt):.2f}%")
    conf = diag["kind_conf"]
    kinds = sorted({k for pair in conf for k in pair})
    exact = sum(conf.get((k, k), 0) for k in kinds)
    coarse = sum(v for (a, b), v in conf.items() if COARSE.get(a) == COARSE.get(b))
    nconf = sum(conf.values())
    print(f"contact kind: exact {100.0 * exact / max(1, nconf):.2f}%  coarse {100.0 * coarse / max(1, nconf):.2f}%  n={nconf}")
    if args.verbose:
        print(" " * 12 + " ".join(f"{k[:8]:>9}" for k in kinds))
        for a in kinds:
            row = [conf.get((a, b), 0) for b in kinds]
            if sum(row):
                print(f"{a:>12}" + " ".join(f"{v:>9}" for v in row))
        for name, ns, nr, th2, tt2 in diag["seq"]:
            flag = "" if th2 == tt2 else f"  TEAM {th2}/{tt2}"
            print(f"  {name:<42} sess={ns:<4} rec={nr:<4}{flag}")

    blobs = ingest.discover_profile_blobs(ROOT, ROOT_DIR / "data" / "submissions", include_local=True)
    sid_latest, _, name_to_sid = ingest.build_identity_maps(blobs)
    box_matches = ingest.extract_box_matches(blobs, sid_latest, name_to_sid)["matches"]
    names = {k: k for k in {c["key"] for r in vb + vr for c in r["contacts"] if c.get("key")}}
    print("computing .vbtsess metrics...")
    table_vb = metric_table(vb, box_matches, names)
    print("computing .vbr metrics...")
    table_vr = metric_table(vr, box_matches, names)
    if args.min_scale != 1.0:
        for k in list(MIN_SAMPLE):
            MIN_SAMPLE[k] = int(round(MIN_SAMPLE[k] * args.min_scale))
    rows = compare(table_vb, table_vr)
    print()
    print(f"{'metric':<14}{'n':>4}{'r':>8}{'rho':>8}{'MAE':>9}{'bias':>9}")
    for label, n, r, rho, mae, bias in rows:
        if r is None:
            note = " (`.vbtsess`-only by design)" if label in BLK_METRICS else ""
            print(f"{label:<14}{n:>4}{'-':>8}{'-':>8}{'-':>9}{'-':>9}{note}")
        else:
            print(f"{label:<14}{n:>4}{r:>8.3f}{rho:>8.3f}{mae:>9.3f}{bias:>9.3f}")
    if args.json:
        args.json.write_text(json.dumps({
            "pairs": diag["pairs"],
            "rallies": {"vbtsess": len(vb), "vbr": len(vr)},
            "winner_agreement": hit / max(1, tot),
            "team_agreement": th / max(1, tt),
            "kind_exact": exact / max(1, nconf),
            "kind_coarse": coarse / max(1, nconf),
            "metrics": [
                {"label": lb, "n": n, "r": r, "rho": rho, "mae": mae, "bias": b}
                for lb, n, r, rho, mae, b in rows
            ],
        }, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
