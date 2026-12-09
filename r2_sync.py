"""R2 baseline seeding, CI artifact pull, .json.gz submission readers, and post-build verification."""

from __future__ import annotations

import argparse
import datetime as dt
import gzip
import json
import os
import pathlib
import posixpath
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

SITE_DIR = pathlib.Path(__file__).resolve().parent
DEFAULT_BUCKET = "jvb-stats-uploads"
FORBIDDEN_KEYS = frozenset({
    "chat", "cfg", "bindings", "seals", "achievements", "cosmetics",
    "settings", "ui_prefs", "steam_token", "token", "auth_token",
    "password", "frames", "pose_frames", "poses",
})
PROFILE_KEEP_KEYS = ("name", "uid", "level", "xp", "stats")
VBR_KEEP_META = frozenset({
    "online", "home_sets", "away_sets", "team_size", "stage", "match_seed",
    "recorded_at", "duration", "set_points", "sets_to_win", "home_score", "away_score",
})
VBT_KEEP_META = frozenset({
    "online", "practice", "set_points", "sets_to_win", "team_size", "stage", "match_seed",
})
VBTSESS_MATCH_EVENTS = frozenset({"rally_end", "slot_assign", "slot_release", "side_switch"})

_JSON_GZ_CACHE: dict[tuple[str, tuple[tuple[str, int, int], ...]], list[tuple[pathlib.Path, dict]]] = {}


def _parse_iso_utc_ts(raw: Any) -> float:
    if not isinstance(raw, str) or not raw.strip():
        return 0.0
    try:
        parsed = dt.datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.timestamp()
    except ValueError:
        return 0.0


def iter_json_gz_docs(submissions_dir: pathlib.Path | None) -> list[tuple[pathlib.Path, dict]]:
    """Load and cache all community/baseline *.json.gz bundles in submissions_dir."""
    if not submissions_dir or not submissions_dir.exists():
        return []
    files = sorted(p for p in submissions_dir.glob("*.json.gz") if p.name != "pbp_archive.json.gz")
    if not files:
        return []
    sig = tuple((p.name, p.stat().st_size, p.stat().st_mtime_ns) for p in files)
    cache_key = (str(submissions_dir.resolve()), sig)
    if cache_key in _JSON_GZ_CACHE:
        return _JSON_GZ_CACHE[cache_key]

    docs: list[tuple[pathlib.Path, dict]] = []
    for p in files:
        try:
            with gzip.open(p, "rt", encoding="utf-8") as gf:
                doc = json.load(gf)
            if not isinstance(doc, dict):
                print(f"WARN: Skipping non-object JSON payload {p}", file=sys.stderr)
                continue
            docs.append((p, doc))
        except Exception as exc:
            print(f"WARN: Failed reading {p}: {exc}", file=sys.stderr)
    docs.sort(key=lambda pair: (str((pair[1].get("manifest") or {}).get("collected_at_utc") or ""), pair[0].name))
    _JSON_GZ_CACHE[cache_key] = docs
    return docs


def iter_json_gz_profile_blobs(submissions_dir: pathlib.Path | None) -> list[tuple[str, dict]]:
    """Extract profile dicts from *.json.gz bundles across all supported shapes."""
    blobs: list[tuple[str, dict]] = []
    for p, doc in iter_json_gz_docs(submissions_dir):
        prof = doc.get("profiles")
        if isinstance(prof, dict):
            if isinstance(prof.get("profiles"), list) or isinstance(prof.get("recently_deleted"), list):
                blobs.append((f"{p.name}:profiles", prof))
        elif isinstance(prof, list):
            loose: list[dict] = []
            for idx, item in enumerate(prof):
                if not isinstance(item, dict):
                    continue
                if isinstance(item.get("profiles"), list) or isinstance(item.get("recently_deleted"), list):
                    blobs.append((f"{p.name}:profiles[{idx}]", item))
                else:
                    loose.append(item)
            if loose:
                blobs.append((f"{p.name}:profiles", {"profiles": loose}))
    return blobs


def iter_json_gz_vbr_entries(submissions_dir: pathlib.Path | None) -> list[tuple[str, float, dict, list, list]]:
    """Extract pre-parsed .vbr replay entries from *.json.gz bundles."""
    out: list[tuple[str, float, dict, list, list]] = []
    for p, doc in iter_json_gz_docs(submissions_dir):
        collected_ts = _parse_iso_utc_ts((doc.get("manifest") or {}).get("collected_at_utc"))
        for item in doc.get("vbr_replays") or []:
            if not isinstance(item, dict):
                continue
            fname = str(item.get("file") or "unknown.vbr")
            mt_ts = _parse_iso_utc_ts(item.get("mtime_utc")) or collected_ts
            out.append((
                f"{p.name}:{fname}",
                mt_ts,
                item.get("meta") if isinstance(item.get("meta"), dict) else {},
                item.get("slots") if isinstance(item.get("slots"), list) else [],
                item.get("events") if isinstance(item.get("events"), list) else [],
            ))
    return out


def iter_json_gz_vbtsess_entries(submissions_dir: pathlib.Path | None) -> list[dict]:
    """Extract scrubbed .vbtsess match entries from *.json.gz bundles."""
    out: list[dict] = []
    for _, doc in iter_json_gz_docs(submissions_dir):
        for item in doc.get("vbtsess_entries") or []:
            if isinstance(item, dict) and isinstance(item.get("ent"), dict) and item.get("name"):
                out.append(item)
    return out


def iter_json_gz_pbp_rallies(submissions_dir: pathlib.Path | None) -> list[dict]:
    """Extract contact-only PBP rally dicts from *.json.gz bundles."""
    out: list[dict] = []
    for _, doc in iter_json_gz_docs(submissions_dir):
        raw = doc.get("pbp_rallies") if doc.get("pbp_rallies") is not None else doc.get("rallies")
        if isinstance(raw, list):
            out.extend(r for r in raw if isinstance(r, dict))
    return out


def _clean_match_dict(raw: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in raw.items() if k != "chat"}
    if isinstance(raw.get("players"), list):
        out["players"] = [
            {pk: pv for pk, pv in pl.items() if pk != "cfg"}
            for pl in raw["players"]
            if isinstance(pl, dict)
        ]
    return out


def _clean_profile_entry(pr: dict[str, Any]) -> dict[str, Any]:
    cp = {k: pr[k] for k in PROFILE_KEEP_KEYS if k in pr}
    for hist_key in ("match_history", "favorite_matches"):
        lst = pr.get(hist_key)
        cp[hist_key] = [
            _clean_match_dict(m) for m in lst if isinstance(m, dict)
        ] if isinstance(lst, list) else []
    return cp


def scrub_profile_blob(raw: dict[str, Any]) -> dict[str, Any]:
    """Strip chat logs and cosmetic player configs from a raw profiles JSON root."""
    out: dict[str, Any] = {}
    for top_key in ("version", "active"):
        if top_key in raw:
            out[top_key] = raw[top_key]
    for arr_key in ("profiles", "recently_deleted"):
        lst = raw.get(arr_key)
        out[arr_key] = [
            _clean_profile_entry(pr) for pr in lst if isinstance(pr, dict)
        ] if isinstance(lst, list) else []
    return out


def assert_no_forbidden_keys(root: Any) -> None:
    """Fail loudly if any unscrubbed key appears anywhere in an export payload."""
    stack: list[tuple[Any, str]] = [(root, "root")]
    while stack:
        val, path = stack.pop()
        if isinstance(val, list):
            for idx, item in enumerate(val):
                stack.append((item, f"{path}[{idx}]"))
        elif isinstance(val, dict):
            for k, v in val.items():
                if str(k).lower() in FORBIDDEN_KEYS:
                    raise ValueError(f"Forbidden unscrubbed key {k!r} found at {path}.{k}")
                stack.append((v, f"{path}.{k}"))


def _normalize_s3_endpoint(endpoint: str, bucket: str) -> str:
    ep = endpoint.strip().rstrip("/")
    suffix = f"/{bucket}"
    if ep.endswith(suffix):
        ep = ep[: -len(suffix)]
    return ep


class _R2Client:
    """Thin dual-backend R2 client supporting S3 (GitHub Actions) and Cloudflare API (local)."""

    def __init__(
        self,
        mode: str,
        bucket: str,
        s3_client: Any = None,
        cf_account_id: str = "",
        cf_token: str = "",
    ) -> None:
        self.mode = mode
        self.bucket = bucket
        self._s3 = s3_client
        self._cf_account_id = cf_account_id
        self._cf_token = cf_token

    def _cf_request(self, method: str, path: str, body: bytes | None = None, content_type: str | None = None) -> bytes:
        url = f"https://api.cloudflare.com/client/v4/accounts/{self._cf_account_id}/r2/buckets/{urllib.parse.quote(self.bucket)}/{path}"
        headers = {
            "Authorization": f"Bearer {self._cf_token}",
            "User-Agent": "jvb-stats-sync/1.0",
        }
        if content_type:
            headers["Content-Type"] = content_type
        req = urllib.request.Request(url, data=body, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:400]
            raise RuntimeError(f"Cloudflare R2 {method} {path} failed ({exc.code}): {detail}") from exc

    def list_prefix(self, prefix: str) -> dict[str, int]:
        """Return {object_key: size_bytes} for all keys under prefix."""
        out: dict[str, int] = {}
        if self.mode == "s3":
            paginator = self._s3.get_paginator("list_objects_v2")
            for page in paginator.paginate(Bucket=self.bucket, Prefix=prefix):
                for obj in page.get("Contents", []):
                    out[obj["Key"]] = int(obj.get("Size") or 0)
            return out

        cursor = ""
        while True:
            qs = urllib.parse.urlencode({"prefix": prefix, "per_page": 1000, **({"cursor": cursor} if cursor else {})})
            doc = json.loads(self._cf_request("GET", f"objects?{qs}").decode("utf-8"))
            if not doc.get("success"):
                raise RuntimeError(f"Cloudflare R2 list_prefix failed: {doc.get('errors')}")
            for item in doc.get("result") or []:
                if isinstance(item, dict) and item.get("key"):
                    out[str(item["key"])] = int(item.get("size") or 0)
            ri = doc.get("result_info") or {}
            truncated = bool(ri.get("is_truncated") or ri.get("truncated"))
            cursor = str(ri.get("cursor") or "")
            if not truncated or not cursor:
                break
        return out

    def get_bytes(self, key: str) -> bytes:
        if self.mode == "s3":
            return self._s3.get_object(Bucket=self.bucket, Key=key)["Body"].read()
        return self._cf_request("GET", f"objects/{urllib.parse.quote(key, safe='/')}")

    def put_bytes(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> None:
        if self.mode == "s3":
            self._s3.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType=content_type)
            return
        self._cf_request("PUT", f"objects/{urllib.parse.quote(key, safe='/')}", body=data, content_type=content_type)


def create_r2_client(bucket_override: str | None = None) -> _R2Client:
    """Create an R2 client from S3 env vars or local Cloudflare API env vars."""
    ak = os.environ.get("R2_ACCESS_KEY_ID", "").strip()
    sk = os.environ.get("R2_SECRET_ACCESS_KEY", "").strip()
    ep = os.environ.get("R2_ENDPOINT", "").strip()
    bucket = (bucket_override or os.environ.get("R2_BUCKET", "")).strip() or DEFAULT_BUCKET
    if ak and sk and ep:
        import boto3  # noqa: PLC0415
        from botocore.config import Config  # noqa: PLC0415

        s3 = boto3.client(
            "s3",
            endpoint_url=_normalize_s3_endpoint(ep, bucket),
            aws_access_key_id=ak,
            aws_secret_access_key=sk,
            region_name="auto",
            config=Config(signature_version="s3v4"),
        )
        return _R2Client(mode="s3", bucket=bucket, s3_client=s3)

    cf_tok = os.environ.get("CLOUDFLARE_API_TOKEN", "").strip()
    cf_acct = os.environ.get("CLOUDFLARE_ACCOUNT_ID", "").strip()
    if cf_tok and cf_acct:
        return _R2Client(mode="cf_api", bucket=bucket, cf_account_id=cf_acct, cf_token=cf_tok)

    raise RuntimeError(
        "Missing R2 credentials: set R2_ACCESS_KEY_ID/R2_SECRET_ACCESS_KEY/R2_ENDPOINT/R2_BUCKET "
        "or CLOUDFLARE_API_TOKEN/CLOUDFLARE_ACCOUNT_ID."
    )


def _scrub_vbr_event(ev: dict[str, Any]) -> dict[str, Any] | None:
    kind = ev.get("k")
    if kind not in {"point", "seat"} or not isinstance(ev.get("d"), dict):
        return None
    d = ev["d"]
    if kind == "seat":
        clean_d = {k: v for k, v in d.items() if k in {"s", "bot", "name"}}
    else:
        clean_d = {k: v for k, v in d.items() if str(k).lower() not in FORBIDDEN_KEYS}
    return {"t": ev.get("t", 0.0), "k": kind, "d": clean_d}


def _scrub_vbr_entry(fname: str, mtime_s: float, meta: dict, slots: list, events: list) -> dict[str, Any]:
    clean_events = [ce for e in events if isinstance(e, dict) and (ce := _scrub_vbr_event(e))]
    return {
        "file": fname,
        "mtime_utc": dt.datetime.fromtimestamp(mtime_s, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "meta": {k: v for k, v in meta.items() if k in VBR_KEEP_META},
        "slots": [
            {
                "side": int(s["side"]),
                "name": str(s.get("name", "")),
                "is_bot": bool(s.get("is_bot", False)),
                "slot": s.get("slot"),
            }
            for s in slots
            if isinstance(s, dict) and "side" in s
        ],
        "events": clean_events,
    }


def _scrub_vbtsess_event(ev: dict[str, Any]) -> dict[str, Any] | None:
    et = ev.get("type")
    if et not in VBTSESS_MATCH_EVENTS:
        return None
    if et == "rally_end":
        return {"t": ev.get("t", 0), "type": et, "winner": ev.get("winner", 0)}
    if et == "slot_assign":
        ent = ev.get("entity") if isinstance(ev.get("entity"), dict) else {}
        return {"t": ev.get("t", 0), "type": et, "slot": ev.get("slot", -1), "entity": {"side": int(ent.get("side", 0))}}
    if et == "slot_release":
        return {"t": ev.get("t", 0), "type": et, "slot": ev.get("slot", -1)}
    out: dict[str, Any] = {"t": ev.get("t", 0), "type": et, "slot": ev.get("slot", -1)}
    if "side" in ev:
        out["side"] = ev["side"]
    return out


def _scrub_vbtsess_entry(fname: str, mtime_s: float, ts_val: float, ent: dict[str, Any]) -> dict[str, Any]:
    hdr = ent.get("hdr") or {}
    clean_events = [ce for ev in (ent.get("events") or []) if isinstance(ev, dict) and (ce := _scrub_vbtsess_event(ev))]
    return {
        "name": fname,
        "mtime": mtime_s,
        "ts": ts_val,
        "ent": {
            "first_world": ent.get("first_world"),
            "hdr": {
                "meta": {k: v for k, v in (hdr.get("meta") or {}).items() if k in VBT_KEEP_META},
                "entities": [
                    {
                        "slot": e.get("slot", -1),
                        "side": int(e["side"]),
                        "name": str(e.get("name", "")),
                        "is_bot": bool(e.get("is_bot", False)),
                    }
                    for e in (hdr.get("entities") or [])
                    if isinstance(e, dict) and "side" in e
                ],
            },
            "events": clean_events,
        },
    }


def cmd_seed(args: argparse.Namespace) -> int:
    """Scrub local baseline data and upload baseline/*.zip, local_*.json.gz, and pbp_archive.json.gz to R2."""
    # Always import ingest before vbt_ingest to avoid circular import errors.
    import ingest as ing  # noqa: PLC0415
    import vbt_ingest  # noqa: PLC0415

    local_root = args.local_root
    subs_dir = args.submissions
    pbp_archive = args.pbp_archive
    if not (local_root / "data").exists():
        raise FileNotFoundError(f"Missing local Godot data folder: {local_root / 'data'}")
    if not pbp_archive.exists():
        raise FileNotFoundError(f"Missing PBP archive: {pbp_archive}")

    data_dir = local_root / "data"
    prof_cands = [data_dir / fn for fn in ("profiles.json.old", "profiles.json.bak", "profiles.json")]
    flagged = data_dir / "flagged"
    if flagged.exists():
        prof_cands.extend(sorted(flagged.glob("profiles*.json*")))
    profiles_list: list[dict[str, Any]] = []
    for p in prof_cands:
        if p.exists():
            profiles_list.append(scrub_profile_blob(json.loads(p.read_text(encoding="utf-8"))))

    vbr_cache_path = SITE_DIR / ".vbr_cache.json.gz"
    vbr_cache: dict[str, dict] = {}
    if vbr_cache_path.exists():
        with gzip.open(vbr_cache_path, "rt", encoding="utf-8") as gf:
            vbr_cache = json.load(gf).get("files", {})
    vbr_entries: list[dict[str, Any]] = []
    replays_dir = local_root / "replays"
    if replays_dir.exists():
        for p in sorted(replays_dir.glob("*.vbr")):
            pst = p.stat()
            ce = vbr_cache.get(p.name)
            if ce and ce.get("size") == pst.st_size and ce.get("mtime_ns") == pst.st_mtime_ns:
                meta, slots, events = ce["meta"], ce["slots"], ce["events"]
            else:
                meta, slots, events = ing.read_vbr_file_meta_slots_events(p, keep_event_kinds=ing.VBR_KEEP_EVENTS)
            vbr_entries.append(_scrub_vbr_entry(p.name, pst.st_mtime, meta, slots, events))

    vbt_entries: list[dict[str, Any]] = []
    for item in vbt_ingest._load_local_vbtsess_entries(local_root, SITE_DIR / ".vbt_cache.json.gz"):
        ent = item["ent"]
        if ent.get("skip") or tuple(ent.get("first_world") or ()) != (0, 0, 0, 0):
            continue
        stem_parts = pathlib.PurePosixPath(item["name"]).stem.split("_")
        stem_ts = dt.datetime.strptime(f"{stem_parts[0]}_{stem_parts[1]}", "%Y-%m-%d_%H-%M-%S").timestamp()
        vbt_entries.append(_scrub_vbtsess_entry(item["name"], item["mtime"], max(stem_ts, item["mtime"]), ent))

    active_prof = (profiles_list[2] if len(profiles_list) >= 3 else profiles_list[0]) if profiles_list else {}
    first_pr = (active_prof.get("profiles") or [{}])[0] if isinstance(active_prof.get("profiles"), list) else {}
    local_doc = {
        "manifest": {
            "collector_version": "r2-baseline-1",
            "collected_at_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "player_name": str(first_pr.get("name") or "OrangeW"),
            "player_sid": str(first_pr.get("uid") or "76561198000000000"),
        },
        "profiles": profiles_list,
        "vbr_replays": vbr_entries,
        "vbtsess_entries": vbt_entries,
    }
    assert_no_forbidden_keys(local_doc)
    local_gz = gzip.compress(json.dumps(local_doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), mtime=0)

    client = create_r2_client(args.bucket)
    existing_zips = client.list_prefix("baseline/submissions/")
    client.put_bytes("baseline/local_orangew.json.gz", local_gz, "application/gzip")
    client.put_bytes("baseline/pbp_archive.json.gz", pbp_archive.read_bytes(), "application/gzip")

    uploaded_zips = skipped_zips = 0
    if subs_dir.exists():
        for zp in sorted(subs_dir.glob("*.zip")):
            rkey = f"baseline/submissions/{zp.name}"
            raw = zp.read_bytes()
            if not args.force and existing_zips.get(rkey) == len(raw):
                skipped_zips += 1
                continue
            client.put_bytes(rkey, raw, "application/zip")
            uploaded_zips += 1

    print(
        f"Seeded R2 bucket {client.bucket}: local_orangew={len(local_gz):,}B "
        f"({len(profiles_list)} profiles, {len(vbr_entries)} vbr, {len(vbt_entries)} vbtsess), "
        f"pbp_archive={pbp_archive.stat().st_size:,}B, zips uploaded={uploaded_zips} skipped={skipped_zips}"
    )
    return 0


def cmd_pull(args: argparse.Namespace) -> int:
    """Download baseline and community submissions from R2 into staging paths."""
    out_dir: pathlib.Path = args.out_dir
    pbp_out: pathlib.Path = args.pbp_archive
    out_dir.mkdir(parents=True, exist_ok=True)
    pbp_out.parent.mkdir(parents=True, exist_ok=True)

    client = create_r2_client(args.bucket)
    baseline_keys = sorted(client.list_prefix("baseline/").keys())
    if not baseline_keys:
        raise RuntimeError(f"Refusing pull: zero objects found under baseline/ in R2 bucket {client.bucket}")

    counts = {"pbp_archive": 0, "baseline_zips": 0, "baseline_json_gz": 0, "community_json_gz": 0}
    for key in baseline_keys:
        name = posixpath.basename(key)
        if not name:
            continue
        if key == "baseline/pbp_archive.json.gz":
            pbp_out.write_bytes(client.get_bytes(key))
            counts["pbp_archive"] += 1
        elif key.startswith("baseline/submissions/") and name.endswith(".zip"):
            (out_dir / name).write_bytes(client.get_bytes(key))
            counts["baseline_zips"] += 1
        elif key.startswith("baseline/local_") and name.endswith(".json.gz"):
            (out_dir / name).write_bytes(client.get_bytes(key))
            counts["baseline_json_gz"] += 1

    for key in sorted(client.list_prefix("submissions/").keys()):
        name = posixpath.basename(key)
        if name.endswith(".json.gz") and name != "pbp_archive.json.gz":
            dest = out_dir / name
            if dest.exists():
                dest = out_dir / f"sub_{name}"
            dest.write_bytes(client.get_bytes(key))
            counts["community_json_gz"] += 1

    print(
        f"Pulled R2 {client.bucket}: pbp_archive={counts['pbp_archive']}, "
        f"baseline_zips={counts['baseline_zips']}, baseline_json_gz={counts['baseline_json_gz']}, "
        f"community_json_gz={counts['community_json_gz']}"
    )
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    """Validate syntax of inline JS via node --check and sanity-check SITE_DATA invariants."""
    html_path: pathlib.Path = args.html
    html = html_path.read_text(encoding="utf-8")
    m_script = re.search(r"<script>\s*\n(.*?)\n\s*</script>", html, re.S)
    if not m_script:
        raise RuntimeError(f"Missing inline <script> block in {html_path}")

    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as tf:
        tf.write(m_script.group(1))
        tmp_js = pathlib.Path(tf.name)
    try:
        subprocess.run(["node", "--check", str(tmp_js)], check=True)
    finally:
        tmp_js.unlink(missing_ok=True)

    m_data = re.search(r"const SITE_DATA = (\{.*?\});\s*\n", html, re.S)
    if not m_data:
        raise RuntimeError(f"Missing SITE_DATA JSON payload in {html_path}")
    site_data = json.loads(m_data.group(1))
    meta = site_data["meta"]
    for req_key in ("mmr_matches", "mmr_players", "pbp_rallies"):
        if int(meta.get(req_key, 0)) <= 0:
            raise AssertionError(f"Expected meta.{req_key} > 0, got {meta.get(req_key)}")

    rmeta = (site_data.get("roles") or {}).get("meta") or {}
    deltas: dict[str, float] = {}
    for dk in ("mean_human_lib_delta_100", "mean_human_set_delta_100", "mean_human_spk_delta_100"):
        if dk in rmeta and rmeta[dk] is not None:
            val = float(rmeta[dk])
            deltas[dk] = val
            if abs(val) >= 0.1:
                raise AssertionError(f"OOF role delta {dk}={val} exceeds zero-centering tolerance (< 0.1)")

    print(
        f"Verified {html_path}: node --check OK, matches={meta['mmr_matches']}, "
        f"players={meta['mmr_players']}, rallies={meta['pbp_rallies']}, deltas={deltas}"
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="R2 sync, baseline seeder, and post-build verifier for jvb_stats.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_seed = sub.add_parser("seed", help="Scrub local baseline and upload to R2.")
    p_seed.add_argument("--local-root", type=pathlib.Path, default=pathlib.Path(os.environ.get("APPDATA", "")) / "Godot" / "app_userdata" / "volleyball")
    p_seed.add_argument("--submissions", type=pathlib.Path, default=SITE_DIR / "submissions")
    p_seed.add_argument("--pbp-archive", type=pathlib.Path, default=SITE_DIR / "pbp_archive.json.gz")
    p_seed.add_argument("--bucket", default=None)
    p_seed.add_argument("--force", action="store_true")

    p_pull = sub.add_parser("pull", help="Pull baseline and community submissions from R2.")
    p_pull.add_argument("--out-dir", type=pathlib.Path, required=True)
    p_pull.add_argument("--pbp-archive", type=pathlib.Path, required=True)
    p_pull.add_argument("--bucket", default=None)

    p_ver = sub.add_parser("verify", help="Verify built HTML inline JS and SITE_DATA invariants.")
    p_ver.add_argument("--html", type=pathlib.Path, required=True)

    args = parser.parse_args()
    if args.cmd == "seed":
        return cmd_seed(args)
    if args.cmd == "pull":
        return cmd_pull(args)
    return cmd_verify(args)


if __name__ == "__main__":
    raise SystemExit(main())
