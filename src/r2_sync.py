"""R2 baseline seeding, CI artifact pull, .json.gz submission readers, and post-build verification."""

from __future__ import annotations

import argparse
import datetime as dt
import gzip
import hashlib
import io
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
import zipfile
from typing import Any

SRC_DIR = pathlib.Path(__file__).resolve().parent
ROOT_DIR = SRC_DIR.parent
sys.path.insert(0, str(SRC_DIR))
DEFAULT_BUCKET = "jvb-stats-uploads"
FORBIDDEN_KEYS = frozenset({
    "chat", "cfg", "bindings", "seals", "achievements", "cosmetics",
    "settings", "ui_prefs", "steam_token", "token", "auth_token",
    "password", "frames", "pose_frames", "poses",
})
PROFILE_KEEP_KEYS = ("name", "uid", "level", "xp", "stats")
VBR_KEEP_META = frozenset({
    "online", "practice", "home_sets", "away_sets", "team_size", "stage", "match_seed",
    "recorded_at", "duration", "set_points", "sets_to_win", "home_score", "away_score",
})
VBR_PBP_SFX_ALLOW = frozenset({
    "spike", "swing", "hit_soft", "hit_medium", "hit_hard", "block_hard", "block_soft", "block_break",
})
VBR_PBP_PRESENCE_KINDS = frozenset({"bigspike", "fx_impact", "combo_burst", "shock"})
VBT_KEEP_META = frozenset({
    "online", "practice", "set_points", "sets_to_win", "team_size", "stage", "match_seed",
})
VBTSESS_MATCH_EVENTS = frozenset({"rally_end", "slot_assign", "slot_release", "side_switch"})
MAX_ZIP_PROFILE_BYTES = 16 * 1024 * 1024
MAX_ZIP_VBR_JSON_BYTES = 80 * 1024 * 1024
MAX_ZIP_VBR_RAW_BYTES = 32 * 1024 * 1024
MAX_ZIP_PBP_BYTES = 32 * 1024 * 1024
MAX_GZIP_DECOMP_BYTES = 80 * 1024 * 1024
MAX_CORPUS_GZIP_DECOMP_BYTES = 1024 * 1024 * 1024

_JSON_GZ_CACHE: dict[tuple[str, tuple[tuple[str, int, int], ...]], list[tuple[pathlib.Path, dict]]] = {}


def read_zip_member_limited(zf: zipfile.ZipFile, name: str, max_bytes: int) -> bytes:
    """Read a ZIP member up to max_bytes, raising ValueError on zip-bomb expansion."""
    with zf.open(name, "r") as member:
        data = member.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError(f"ZIP entry {name!r} exceeds {max_bytes} decompressed bytes")
    return data


def iter_zip_profile_members(zf: zipfile.ZipFile) -> list[str]:
    """Return raw ZIP member names for profile files, normalizing Windows backslashes for POSIX."""
    items: list[tuple[bool, bool, str, str]] = []
    for n in zf.namelist():
        norm = n.replace("\\", "/")
        if norm.endswith("/"):
            continue
        pp = pathlib.PurePosixPath(norm)
        if ("data" in pp.parts[:-1] or "save_backups" in pp.parts[:-1]) and "profiles" in pp.name.lower():
            items.append(("data" in pp.parts[:-1], pp.name == "profiles.json", norm, n))
    items.sort()
    return [raw for _, _, _, raw in items]


def find_zip_member(zf: zipfile.ZipFile, target_posix: str) -> str | None:
    """Find the raw ZIP member name matching a forward-slash path across Windows and POSIX zips."""
    for n in zf.namelist():
        if n.replace("\\", "/") == target_posix:
            return n
    return None


def read_gzip_bytes_limited(raw: bytes, max_bytes: int = MAX_GZIP_DECOMP_BYTES) -> bytes:
    """Decompress gzip bytes up to max_bytes, raising ValueError on bomb expansion."""
    with gzip.GzipFile(fileobj=io.BytesIO(raw), mode="rb") as gf:
        data = gf.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError(f"Gzip payload exceeds {max_bytes} decompressed bytes")
    return data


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
        trusted = p.name == "community_corpus.json.gz" or p.name.startswith("local_")
        limit = MAX_CORPUS_GZIP_DECOMP_BYTES if trusted else MAX_GZIP_DECOMP_BYTES
        try:
            doc = json.loads(read_gzip_bytes_limited(p.read_bytes(), limit).decode("utf-8"))
            if not isinstance(doc, dict):
                if trusted:
                    raise ValueError(f"Expected JSON object in trusted corpus {p}")
                print(f"WARN: Skipping non-object JSON payload {p}", file=sys.stderr)
                continue
            docs.append((p, doc))
        except Exception as exc:
            if trusted:
                raise RuntimeError(f"Failed reading trusted corpus {p}: {exc}") from exc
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


def _strip_forbidden_keys(val: Any) -> Any:
    if isinstance(val, list):
        return [_strip_forbidden_keys(x) for x in val]
    if isinstance(val, dict):
        return {k: _strip_forbidden_keys(v) for k, v in val.items() if str(k).lower() not in FORBIDDEN_KEYS}
    return val


def scrub_profile_blob(raw: dict[str, Any]) -> dict[str, Any]:
    """Strip chat logs, cosmetic configs, and any forbidden keys from a raw profiles JSON root."""
    out: dict[str, Any] = {}
    for top_key in ("version", "active"):
        if top_key in raw:
            out[top_key] = raw[top_key]
    for arr_key in ("profiles", "recently_deleted"):
        lst = raw.get(arr_key)
        out[arr_key] = [
            _clean_profile_entry(pr) for pr in lst if isinstance(pr, dict)
        ] if isinstance(lst, list) else []
    return _strip_forbidden_keys(out)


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

    def delete_key(self, key: str) -> None:
        """Delete a single object key from the R2 bucket."""
        if self.mode == "s3":
            self._s3.delete_object(Bucket=self.bucket, Key=key)
            return
        self._cf_request("DELETE", f"objects/{urllib.parse.quote(key, safe='/')}")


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
    try:
        t = round(float(ev.get("t", 0.0)), 4)
    except (TypeError, ValueError):
        t = 0.0
    if kind in VBR_PBP_PRESENCE_KINDS:
        return {"t": t, "k": kind}
    d = ev.get("d")
    if not isinstance(d, dict):
        return None
    if kind == "point":
        return {"t": t, "k": kind, "d": {k: v for k, v in d.items() if str(k).lower() not in FORBIDDEN_KEYS}}
    if kind == "seat":
        return {"t": t, "k": kind, "d": {k: v for k, v in d.items() if k in {"s", "bot", "name"}}}
    if kind == "combo":
        return {"t": t, "k": kind, "d": {k: d[k] for k in ("s", "n", "f") if k in d}}
    if kind == "burst":
        clean_d: dict[str, Any] = {}
        if "s" in d:
            clean_d["s"] = float(d["s"])
        if "vy" in d:
            clean_d["vy"] = float(d["vy"])
        elif isinstance(d.get("d"), (list, tuple)) and len(d["d"]) > 1:
            clean_d["vy"] = float(d["d"][1])
        return {"t": t, "k": kind, "d": clean_d}
    if kind == "float":
        if d.get("t") != "block broken!":
            return None
        clean_d = {"t": "block broken!"}
        if "s" in d:
            clean_d["s"] = d["s"]
        return {"t": t, "k": kind, "d": clean_d}
    if kind == "sfx":
        sn = d.get("n")
        if sn not in VBR_PBP_SFX_ALLOW:
            return None
        clean_d = {"n": sn}
        if sn == "spike" and "db" in d:
            clean_d["db"] = float(d["db"])
        return {"t": t, "k": kind, "d": clean_d}
    return None


def _scrub_vbr_entry(
    fname: str, mtime_val: float | str, meta: dict, slots: list, events: list
) -> dict[str, Any]:
    clean_events = [ce for e in events if isinstance(e, dict) and (ce := _scrub_vbr_event(e))]
    mtime_utc = (
        mtime_val
        if isinstance(mtime_val, str)
        else dt.datetime.fromtimestamp(mtime_val, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    )
    return {
        "file": fname,
        "mtime_utc": mtime_utc,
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
    # Always import ingest before vbt_ingest/vbr_pbp to avoid circular import errors.
    import ingest as ing  # noqa: PLC0415
    import vbr_pbp  # noqa: PLC0415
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

    vbr_entries: list[dict[str, Any]] = []
    replays_dir = local_root / "replays"
    if replays_dir.exists():
        keep_kinds = set(vbr_pbp.PBP_EVENT_KINDS)
        for p in sorted(replays_dir.glob("*.vbr")):
            pst = p.stat()
            meta, slots, events = ing.read_vbr_file_meta_slots_events(p, keep_event_kinds=keep_kinds)
            vbr_entries.append(_scrub_vbr_entry(p.name, pst.st_mtime, meta, slots, events))

    vbt_entries: list[dict[str, Any]] = []
    for item in vbt_ingest._load_local_vbtsess_entries(local_root, ROOT_DIR / ".cache" / "vbt_cache.json.gz"):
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


def _extract_profile_blobs_from_doc(doc: dict[str, Any]) -> list[dict[str, Any]]:
    prof = doc.get("profiles")
    out: list[dict[str, Any]] = []
    if isinstance(prof, dict):
        if isinstance(prof.get("profiles"), list) or isinstance(prof.get("recently_deleted"), list):
            out.append(scrub_profile_blob(prof))
    elif isinstance(prof, list):
        loose: list[dict] = []
        for item in prof:
            if not isinstance(item, dict):
                continue
            if isinstance(item.get("profiles"), list) or isinstance(item.get("recently_deleted"), list):
                out.append(scrub_profile_blob(item))
            else:
                loose.append(item)
        if loose:
            out.append(scrub_profile_blob({"profiles": loose}))
    return out


def _rally_session_key(r: dict[str, Any]) -> str:
    seed = r.get("seed")
    return f"seed:{seed}" if seed is not None else f"file:{r.get('session', '')}"


def _rally_session_rank(rs: list[dict[str, Any]]) -> tuple[int, int]:
    if not rs:
        return (-1, 0)
    return (1 if rs[0].get("src", "vbtsess") == "vbtsess" else 0, len(rs))


def merge_submissions_into_corpus(
    existing_corpus: dict[str, Any] | None,
    bundle_paths: list[pathlib.Path],
) -> tuple[dict[str, Any], dict[str, int]]:
    """Merge .zip and .json.gz submission bundles into a deduplicated .json.gz corpus."""
    profiles_out: list[dict[str, Any]] = []
    seen_prof_hashes: set[str] = set()
    vbr_by_key: dict[tuple[Any, ...], dict[str, Any]] = {}
    pbp_by_sess: dict[str, list[dict[str, Any]]] = {}
    uploads_by_key: dict[tuple[str, str], dict[str, str]] = {}

    def add_upload(m: Any) -> None:
        if not isinstance(m, dict):
            return
        nm, at = str(m.get("name") or m.get("player_name") or "").strip(), str(m.get("at") or m.get("collected_at_utc") or "").strip()
        sid = str(m.get("player_sid") or "").strip()
        sid4 = str(m.get("sid4") or (f"…{sid[-4:]}" if len(sid) >= 4 else "")).strip()
        if nm and nm.lower() != "community" and at:
            uploads_by_key[(sid4 or nm.lower(), at)] = {"name": nm, "sid4": sid4, "at": at}

    def add_profile_blob(blob: dict[str, Any]) -> None:
        cleaned = scrub_profile_blob(blob)
        canon = json.dumps(cleaned, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        digest = hashlib.sha256(canon).hexdigest()
        if digest not in seen_prof_hashes:
            seen_prof_hashes.add(digest)
            profiles_out.append(cleaned)

    def add_vbr_item(item: dict[str, Any], fallback_name: str = "unknown.vbr") -> None:
        meta = item.get("meta") if isinstance(item.get("meta"), dict) else {}
        slots = item.get("slots") if isinstance(item.get("slots"), list) else []
        events = item.get("events") if isinstance(item.get("events"), list) else []
        fname = str(item.get("file") or fallback_name)
        mtime_val: float | str = str(item.get("mtime_utc") or "")
        cleaned = _scrub_vbr_entry(fname, mtime_val, meta, slots, events)
        seed = cleaned["meta"].get("match_seed")
        try:
            vbr_ts = dt.datetime.fromisoformat(cleaned["mtime_utc"].replace("Z", "+00:00")).timestamp()
        except Exception:
            vbr_ts = 0.0
        # Seeds can repeat across matches. Group same-seed copies in 60 s end-time buckets.
        key: tuple[Any, ...] = ("seed", seed, int(vbr_ts // 60)) if seed is not None else ("file", cleaned["file"], cleaned["mtime_utc"])
        prev = vbr_by_key.get(key)
        if prev is None or len(cleaned["events"]) > len(prev["events"]):
            vbr_by_key[key] = cleaned

    def merge_pbp_list(rallies: list[dict[str, Any]]) -> None:
        inc_by_sess: dict[str, list[dict[str, Any]]] = {}
        for r in rallies:
            if isinstance(r, dict):
                inc_by_sess.setdefault(_rally_session_key(r), []).append(r)
        for sk, rs in inc_by_sess.items():
            prev_rs = pbp_by_sess.get(sk, [])
            if _rally_session_rank(rs) >= _rally_session_rank(prev_rs):
                pbp_by_sess[sk] = rs

    if existing_corpus:
        for pb in _extract_profile_blobs_from_doc(existing_corpus):
            add_profile_blob(pb)
        for item in existing_corpus.get("vbr_replays") or []:
            if isinstance(item, dict):
                add_vbr_item(item)
        raw_pbp = existing_corpus.get("pbp_rallies") if existing_corpus.get("pbp_rallies") is not None else existing_corpus.get("rallies")
        if isinstance(raw_pbp, list):
            merge_pbp_list(raw_pbp)
        for u in existing_corpus.get("recent_uploads") or []:
            add_upload(u)

    prev_counts = {
        "profiles": len(profiles_out),
        "vbr_replays": len(vbr_by_key),
        "pbp_rallies": sum(len(rs) for rs in pbp_by_sess.values()),
        "pbp_sessions": len(pbp_by_sess),
    }

    for bp in sorted(bundle_paths, key=lambda p: p.name):
        low = bp.name.lower()
        if low.endswith(".zip"):
            with zipfile.ZipFile(bp, "r") as zf:
                man_nm = find_zip_member(zf, "manifest.json")
                if man_nm is not None:
                    add_upload(json.loads(read_zip_member_limited(zf, man_nm, 262144).decode("utf-8")))
                zip_records = 0
                for nm in iter_zip_profile_members(zf):
                    raw_prof = read_zip_member_limited(zf, nm, MAX_ZIP_PROFILE_BYTES)
                    blob = json.loads(raw_prof.decode("utf-8"))
                    if not isinstance(blob, dict):
                        raise ValueError(f"Expected JSON object in {nm}")
                    add_profile_blob(blob)
                    zip_records += 1
                vbr_nm = find_zip_member(zf, "replays/vbr_replays.json")
                if vbr_nm is not None:
                    raw_vbr = read_zip_member_limited(zf, vbr_nm, MAX_ZIP_VBR_JSON_BYTES)
                    entries = json.loads(raw_vbr.decode("utf-8"))
                    if not isinstance(entries, list):
                        raise ValueError("Expected JSON array in replays/vbr_replays.json")
                    for item in entries:
                        if isinstance(item, dict):
                            add_vbr_item(item, f"{bp.name}.vbr")
                            zip_records += 1
                for nm in sorted(zf.namelist()):
                    norm = nm.replace("\\", "/")
                    nm_low = norm.lower()
                    if not norm.endswith("/") and "pbp" in nm_low and (nm_low.endswith(".json") or nm_low.endswith(".json.gz")):
                        raw = read_zip_member_limited(zf, nm, MAX_ZIP_PBP_BYTES)
                        if nm_low.endswith(".gz"):
                            raw = read_gzip_bytes_limited(raw, MAX_ZIP_PBP_BYTES)
                        doc = json.loads(raw.decode("utf-8"))
                        if isinstance(doc, dict) and isinstance(doc.get("rallies"), list):
                            merge_pbp_list(doc["rallies"])
                            zip_records += len(doc["rallies"])
                if zip_records == 0:
                    raise ValueError(f"ZIP bundle {bp.name} yielded zero readable profiles, replays, or PBP rallies")
        elif low.endswith(".json.gz"):
            doc = json.loads(read_gzip_bytes_limited(bp.read_bytes(), MAX_GZIP_DECOMP_BYTES).decode("utf-8"))
            if not isinstance(doc, dict):
                raise ValueError(f"Expected JSON object in {bp}")
            for pb in _extract_profile_blobs_from_doc(doc):
                add_profile_blob(pb)
            for item in doc.get("vbr_replays") or []:
                if isinstance(item, dict):
                    add_vbr_item(item, f"{bp.name}.vbr")
            raw_pbp = doc.get("pbp_rallies") if doc.get("pbp_rallies") is not None else doc.get("rallies")
            if isinstance(raw_pbp, list):
                merge_pbp_list(raw_pbp)
            add_upload(doc.get("manifest"))
            for u in doc.get("recent_uploads") or []:
                add_upload(u)

    vbr_out = [vbr_by_key[k] for k in sorted(vbr_by_key, key=lambda k: (k[0], *(str(x) for x in k[1:])))]
    pbp_out = [r for sk in sorted(pbp_by_sess) for r in pbp_by_sess[sk]]
    recent_uploads = sorted(uploads_by_key.values(), key=lambda x: (x["at"], x["name"], x["sid4"]))[-30:]
    new_corpus = {
        "manifest": {
            "collector_version": "r2-corpus-1",
            "collected_at_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "player_name": "community",
            "player_sid": "76561198000000000",
        },
        "recent_uploads": recent_uploads,
        "profiles": profiles_out,
        "vbr_replays": vbr_out,
        "pbp_rallies": pbp_out,
    }
    assert_no_forbidden_keys(new_corpus)
    for lbl, cur_n, prev_n in (("profile blob", len(profiles_out), prev_counts["profiles"]), ("vbr_replays", len(vbr_out), prev_counts["vbr_replays"]), ("pbp_rallies session", len(pbp_by_sess), prev_counts["pbp_sessions"])):
        if cur_n < prev_n:
            raise AssertionError(f"Corpus compaction shrunk {lbl} count")
    return new_corpus, {
        "bundles": len(bundle_paths), "profiles": len(profiles_out), "vbr_replays": len(vbr_out), "pbp_rallies": len(pbp_out),
        "added_profiles": len(profiles_out) - prev_counts["profiles"], "added_vbr": len(vbr_out) - prev_counts["vbr_replays"], "added_pbp": len(pbp_out) - prev_counts["pbp_rallies"],
    }


def cmd_pull(args: argparse.Namespace) -> int:
    """Download baseline, compacted corpus, and pending community submissions from R2."""
    out_dir: pathlib.Path = args.out_dir
    pbp_out: pathlib.Path = args.pbp_archive
    out_dir.mkdir(parents=True, exist_ok=True)
    pbp_out.parent.mkdir(parents=True, exist_ok=True)

    client = create_r2_client(args.bucket)
    baseline_keys = sorted(client.list_prefix("baseline/").keys())
    if not baseline_keys:
        raise RuntimeError(f"Refusing pull: zero objects found under baseline/ in R2 bucket {client.bucket}")

    counts = {"pbp_archive": 0, "baseline_zips": 0, "baseline_json_gz": 0, "corpus": 0, "community_inbox": 0}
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

    corpus_keys = client.list_prefix("corpus/")
    if "corpus/community_corpus.json.gz" in corpus_keys:
        (out_dir / "community_corpus.json.gz").write_bytes(client.get_bytes("corpus/community_corpus.json.gz"))
        counts["corpus"] += 1

    pending_keys: list[str] = []
    staged_map: dict[str, str] = {}
    for idx, key in enumerate(sorted(client.list_prefix("submissions/").keys())):
        name = posixpath.basename(key)
        if not name or name == "pbp_archive.json.gz":
            continue
        if not (name.endswith(".zip") or name.endswith(".json.gz")):
            continue
        dest = out_dir / f"inbox_{name}"
        if dest.exists():
            dest = out_dir / f"inbox_{idx}_{name}"
        dest.write_bytes(client.get_bytes(key))
        pending_keys.append(key)
        staged_map[key] = dest.name
        counts["community_inbox"] += 1

    (out_dir / ".pending_inbox.json").write_text(
        json.dumps({"keys": pending_keys, "staged": staged_map}, indent=2),
        encoding="utf-8",
    )

    print(
        f"Pulled R2 {client.bucket}: pbp_archive={counts['pbp_archive']}, "
        f"baseline_zips={counts['baseline_zips']}, baseline_json_gz={counts['baseline_json_gz']}, "
        f"corpus={counts['corpus']}, community_inbox={counts['community_inbox']}"
    )
    return 0


def cmd_compact(args: argparse.Namespace) -> int:
    """Compact pending submissions/ bundles into corpus/community_corpus.json.gz and prune inbox."""
    staging_dir: pathlib.Path = args.staging_dir
    pending_path = staging_dir / ".pending_inbox.json"
    if not pending_path.exists():
        print("No pending R2 submissions/ to compact.")
        return 0
    pending = json.loads(pending_path.read_text(encoding="utf-8"))
    keys: list[str] = pending.get("keys") or []
    staged: dict[str, str] = pending.get("staged") or {}
    if not keys:
        print("No pending R2 submissions/ to compact.")
        return 0

    bundle_paths: list[pathlib.Path] = []
    for k in keys:
        fname = staged.get(k)
        if not fname:
            raise FileNotFoundError(f"Missing staged filename mapping for {k}")
        bp = staging_dir / fname
        if not bp.exists():
            raise FileNotFoundError(f"Missing staged submission bundle {bp} for {k}")
        bundle_paths.append(bp)

    client = create_r2_client(args.bucket)
    prev_bytes: bytes | None = None
    existing_corpus: dict[str, Any] | None = None
    if "corpus/community_corpus.json.gz" in client.list_prefix("corpus/"):
        prev_bytes = client.get_bytes("corpus/community_corpus.json.gz")
        existing_corpus = json.loads(read_gzip_bytes_limited(prev_bytes, MAX_CORPUS_GZIP_DECOMP_BYTES).decode("utf-8"))

    base_profiles = len(existing_corpus.get("profiles") or []) if existing_corpus else 0
    base_vbr = len(existing_corpus.get("vbr_replays") or []) if existing_corpus else 0
    base_pbp = len(existing_corpus.get("pbp_rallies") or []) if existing_corpus else 0

    running_corpus = existing_corpus
    merged_keys: list[str] = []
    quarantined_keys: list[str] = []
    summary: dict[str, int] | None = None
    for k, bp in zip(keys, bundle_paths):
        try:
            cand_corpus, summary = merge_submissions_into_corpus(running_corpus, [bp])
            running_corpus = cand_corpus
            merged_keys.append(k)
        except (zipfile.BadZipFile, json.JSONDecodeError, UnicodeDecodeError, ValueError, KeyError, OSError) as exc:
            print(f"WARN: Quarantining invalid submission {k}: {exc}", file=sys.stderr)
            if not args.dry_run:
                client.put_bytes(f"rejected/{posixpath.basename(k)}", bp.read_bytes(), "application/octet-stream")
                client.delete_key(k)
            quarantined_keys.append(k)

    if not merged_keys or running_corpus is None or summary is None:
        if quarantined_keys and not args.dry_run:
            pending_path.write_text(json.dumps({"keys": [], "staged": {}}, indent=2), encoding="utf-8")
        print(f"No valid R2 submissions/ compacted (quarantined={len(quarantined_keys)}).")
        return 0

    new_corpus = running_corpus
    new_gz = gzip.compress(json.dumps(new_corpus, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), mtime=0)
    rt = json.loads(read_gzip_bytes_limited(new_gz, MAX_CORPUS_GZIP_DECOMP_BYTES).decode("utf-8"))
    if (len(rt.get("profiles") or []) != summary["profiles"] or len(rt.get("vbr_replays") or []) != summary["vbr_replays"] or len(rt.get("pbp_rallies") or []) != summary["pbp_rallies"]):
        raise AssertionError("Compacted corpus gzip round-trip mismatch")

    total_added_prof, total_added_vbr, total_added_pbp = summary["profiles"] - base_profiles, summary["vbr_replays"] - base_vbr, summary["pbp_rallies"] - base_pbp

    if args.dry_run:
        print(
            f"[DRY-RUN] Would compact {len(merged_keys)} valid inbox object(s) (quarantined={len(quarantined_keys)}) "
            f"-> community_corpus.json.gz ({len(new_gz):,}B): "
            f"profiles={summary['profiles']} (+{total_added_prof}), "
            f"vbr_replays={summary['vbr_replays']} (+{total_added_vbr}), "
            f"pbp_rallies={summary['pbp_rallies']} (+{total_added_pbp})"
        )
        return 0

    if prev_bytes is not None:
        client.put_bytes("corpus/community_corpus.prev.json.gz", prev_bytes, "application/gzip")
    client.put_bytes("corpus/community_corpus.json.gz", new_gz, "application/gzip")
    remote_corpus = client.list_prefix("corpus/")
    if remote_corpus.get("corpus/community_corpus.json.gz") != len(new_gz):
        raise RuntimeError(
            f"R2 upload size check failed for corpus/community_corpus.json.gz "
            f"(expected {len(new_gz)}, got {remote_corpus.get('corpus/community_corpus.json.gz')})"
        )

    for k in merged_keys:
        client.delete_key(k)
    pending_path.write_text(json.dumps({"keys": [], "staged": {}}, indent=2), encoding="utf-8")
    print(
        f"Compacted {len(merged_keys)} inbox object(s) (quarantined={len(quarantined_keys)}) "
        f"into corpus/community_corpus.json.gz ({len(new_gz):,}B): "
        f"profiles={summary['profiles']} (+{total_added_prof}), "
        f"vbr_replays={summary['vbr_replays']} (+{total_added_vbr}), "
        f"pbp_rallies={summary['pbp_rallies']} (+{total_added_pbp})"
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
    raw_json = m_data.group(1)
    if "</script" in raw_json.lower():
        raise AssertionError(f"Unescaped </script tag found in SITE_DATA of {html_path}")
    if re.search(r"7656119\d{10}", raw_json):
        raise AssertionError(f"Full 17-digit SteamID64 found in SITE_DATA of {html_path}")
    site_data = json.loads(raw_json)
    meta = site_data["meta"]
    min_floors = {"mmr_matches": 300, "mmr_players": 800, "box_matches": 200, "pbp_rallies": 10000}
    for req_key, floor in min_floors.items():
        if int(meta.get(req_key, 0)) < floor:
            raise AssertionError(f"Expected meta.{req_key} >= {floor}, got {meta.get(req_key)}")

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
    p_seed.add_argument("--submissions", type=pathlib.Path, default=ROOT_DIR / "data" / "submissions")
    p_seed.add_argument("--pbp-archive", type=pathlib.Path, default=ROOT_DIR / "data" / "pbp_archive.json.gz")
    p_seed.add_argument("--bucket", default=None)
    p_seed.add_argument("--force", action="store_true")

    p_pull = sub.add_parser("pull", help="Pull baseline and community submissions from R2.")
    p_pull.add_argument("--out-dir", type=pathlib.Path, required=True)
    p_pull.add_argument("--pbp-archive", type=pathlib.Path, required=True)
    p_pull.add_argument("--bucket", default=None)

    p_compact = sub.add_parser("compact", help="Merge pending R2 submissions/ into corpus/ and prune inbox.")
    p_compact.add_argument("--staging-dir", type=pathlib.Path, required=True)
    p_compact.add_argument("--bucket", default=None)
    p_compact.add_argument("--dry-run", action="store_true")

    p_ver = sub.add_parser("verify", help="Verify built HTML inline JS and SITE_DATA invariants.")
    p_ver.add_argument("--html", type=pathlib.Path, required=True)

    args = parser.parse_args()
    return {"seed": cmd_seed, "pull": cmd_pull, "compact": cmd_compact, "verify": cmd_verify}[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())
