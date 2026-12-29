"""R2 baseline seeding, CI artifact pull, .json.gz submission readers, and post-build verification."""

from __future__ import annotations

import argparse
import datetime as dt
import decimal
import gzip
import hashlib
import io
import json
import os
import pathlib
import posixpath
import re
import sqlite3
import struct
import sys
import time
import urllib.request
import zipfile
import zlib
from concurrent.futures import ThreadPoolExecutor
from typing import Any

SRC_DIR = pathlib.Path(__file__).resolve().parent
ROOT_DIR = SRC_DIR.parent
sys.path.insert(0, str(SRC_DIR))
import sanitize  # noqa: E402
from sanitize import FORBIDDEN_KEYS, assert_no_forbidden_keys, scrub_profile_blob  # noqa: E402

DEFAULT_BUCKET = "jvb-stats-uploads"
MAX_ZIP_PROFILE_BYTES = 16 * 1024 * 1024
MAX_ZIP_VBR_JSON_BYTES = 80 * 1024 * 1024
MAX_ZIP_VBR_RAW_BYTES = 32 * 1024 * 1024
MAX_ZIP_PBP_BYTES = 32 * 1024 * 1024
MAX_GZIP_DECOMP_BYTES = 80 * 1024 * 1024
MAX_CORPUS_GZIP_DECOMP_BYTES = 1024 * 1024 * 1024
QUARANTINE_EXCS = (
    zipfile.BadZipFile, json.JSONDecodeError, UnicodeDecodeError, ValueError, KeyError,
    TypeError, IndexError, AttributeError, OverflowError, RecursionError, AssertionError,
    struct.error, zlib.error, decimal.InvalidOperation, EOFError, OSError, sqlite3.Error,
)
REQUIRED_STATIC_ASSETS = (
    "favicon.svg", "og-image.png", "apple-touch-icon.png",
    "robots.txt", "sitemap.xml", "manifest.webmanifest", "collect_just_volleyball_data.bat",
)
_JSON_GZ_CACHE: dict[tuple[str, tuple[tuple[str, int, int], ...]], list[tuple[pathlib.Path, dict]]] = {}


class R2PreconditionError(RuntimeError):
    """Raised on HTTP 412 / PreconditionFailed from conditional R2 writes."""


class _R2NotFoundError(RuntimeError):
    """Internal marker for HTTP 404 from R2."""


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
    return next((n for n in zf.namelist() if n.replace("\\", "/") == target_posix), None)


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
    _skip_gz = frozenset({"pbp_archive.json.gz", "player_history.json.gz", "player_history.new.json.gz"})
    files = sorted(p for p in submissions_dir.glob("*.json.gz") if p.name not in _skip_gz)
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
            doc = sanitize.loads_strict_json(read_gzip_bytes_limited(p.read_bytes(), limit))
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
    """Extract profile dicts from Silver jvb.sqlite (if present) and *.json.gz bundles."""
    import corpus_db

    blobs: list[tuple[str, dict]] = []
    db_path = corpus_db.find_corpus_db(submissions_dir)
    if db_path is not None:
        blobs.extend(corpus_db.iter_sqlite_profile_blobs(db_path))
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


def iter_json_gz_vbr_entries(
    submissions_dir: pathlib.Path | None,
    *,
    match_only: bool = False,
    skip_seeds: set[int] | None = None,
) -> list[tuple[str, float, dict, list, list]]:
    """Extract pre-parsed .vbr replay entries from Silver jvb.sqlite (if present) and *.json.gz bundles."""
    import corpus_db

    out: list[tuple[str, float, dict, list, list]] = []
    db_path = corpus_db.find_corpus_db(submissions_dir)
    if db_path is not None:
        if match_only:
            out.extend(corpus_db.iter_sqlite_vbr_match_entries(db_path))
        elif skip_seeds:
            out.extend(corpus_db.iter_sqlite_vbr_entries_uncached(db_path, skip_seeds))
        else:
            out.extend(corpus_db.iter_sqlite_vbr_entries(db_path))
    for p, doc in iter_json_gz_docs(submissions_dir):
        collected_ts = _parse_iso_utc_ts((doc.get("manifest") or {}).get("collected_at_utc"))
        for item in doc.get("vbr_replays") or []:
            if not isinstance(item, dict):
                continue
            meta = item.get("meta") if isinstance(item.get("meta"), dict) else {}
            if skip_seeds and (s := corpus_db._as_seed_int(meta.get("match_seed"))) is not None and s in skip_seeds:
                continue
            fname = str(item.get("file") or "unknown.vbr")
            mt_ts = _parse_iso_utc_ts(item.get("mtime_utc")) or collected_ts
            out.append((
                f"{p.name}:{fname}", mt_ts, meta,
                item.get("slots") if isinstance(item.get("slots"), list) else [],
                item.get("events") if isinstance(item.get("events"), list) else [],
            ))
    return out


def iter_json_gz_pbp_rallies(submissions_dir: pathlib.Path | None) -> list[dict]:
    """Extract contact-only PBP rally dicts from Silver jvb.sqlite (if present) and *.json.gz bundles."""
    import corpus_db

    out: list[dict] = []
    db_path = corpus_db.find_corpus_db(submissions_dir)
    if db_path is not None:
        out.extend(corpus_db.iter_sqlite_pbp_rallies(db_path))
    for _, doc in iter_json_gz_docs(submissions_dir):
        raw = doc.get("pbp_rallies") if doc.get("pbp_rallies") is not None else doc.get("rallies")
        if isinstance(raw, list):
            out.extend(r for r in raw if isinstance(r, dict))
    return out


def _normalize_etag(raw: Any) -> str | None:
    val = raw.strip() if isinstance(raw, str) else ""
    return val or None


def _is_s3_code(exc: Exception, codes: set[str], statuses: set[int]) -> bool:
    resp = getattr(exc, "response", None)
    if not isinstance(resp, dict):
        return False
    code = str((resp.get("Error") or {}).get("Code") or "")
    status = int((resp.get("ResponseMetadata") or {}).get("HTTPStatusCode") or 0)
    return code in codes or status in statuses


def _normalize_s3_endpoint(endpoint: str, bucket: str) -> str:
    ep = endpoint.strip().rstrip("/")
    suffix = f"/{bucket}"
    return ep[: -len(suffix)] if ep.endswith(suffix) else ep


class _R2Client:
    """Thin dual-backend R2 client supporting S3 (GitHub Actions) and Cloudflare API (local)."""

    def __init__(self, mode: str, bucket: str, s3_client: Any = None, cf_account_id: str = "", cf_token: str = "") -> None:
        self.mode = mode
        self.bucket = bucket
        self._s3 = s3_client
        self._cf_account_id = cf_account_id
        self._cf_token = cf_token

    def _cf_request_full(
        self, method: str, path: str, body: bytes | None = None,
        content_type: str | None = None, extra_headers: dict[str, str] | None = None,
    ) -> tuple[bytes, dict[str, str]]:
        import urllib.error, urllib.parse, urllib.request
        url = (
            f"https://api.cloudflare.com/client/v4/accounts/{self._cf_account_id}"
            f"/r2/buckets/{urllib.parse.quote(self.bucket)}/{path}"
        )
        headers = {"Authorization": f"Bearer {self._cf_token}", "User-Agent": "jvb-stats-sync/1.0"}
        if content_type:
            headers["Content-Type"] = content_type
        if extra_headers:
            headers.update(extra_headers)
        for attempt in range(4):
            req = urllib.request.Request(url, data=body, method=method, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:
                    return resp.read(), {str(k).lower(): str(v) for k, v in resp.headers.items()}
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="replace")[:400]
                if exc.code == 412:
                    raise R2PreconditionError(f"Cloudflare R2 precondition failed ({method} {path}): {detail}") from exc
                if exc.code == 404:
                    raise _R2NotFoundError(f"Cloudflare R2 not found ({method} {path}): {detail}") from exc
                if exc.code in (429, 500, 502, 503, 504) and attempt < 3:
                    time.sleep(0.5 * (2 ** attempt))
                    continue
                raise RuntimeError(f"Cloudflare R2 {method} {path} failed ({exc.code}): {detail}") from exc
            except urllib.error.URLError as exc:
                if attempt < 3:
                    time.sleep(0.5 * (2 ** attempt))
                    continue
                raise RuntimeError(f"Cloudflare R2 {method} {path} network error: {exc}") from exc
        raise RuntimeError(f"Cloudflare R2 {method} {path} failed after retries")

    def _cf_request(self, method: str, path: str, body: bytes | None = None, content_type: str | None = None) -> bytes:
        return self._cf_request_full(method, path, body=body, content_type=content_type)[0]

    def list_prefix(self, prefix: str) -> dict[str, int]:
        """Return {object_key: size_bytes} for all keys under prefix."""
        out: dict[str, int] = {}
        if self.mode == "s3":
            for page in self._s3.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=prefix):
                for obj in page.get("Contents", []):
                    out[obj["Key"]] = int(obj.get("Size") or 0)
            return out
        import urllib.parse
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
            cursor = str(ri.get("cursor") or "")
            if not (ri.get("is_truncated") or ri.get("truncated")) or not cursor:
                break
        return out

    def get_bytes_with_etag(self, key: str) -> tuple[bytes, str | None]:
        """Download object bytes alongside its ETag header (if present)."""
        if self.mode == "s3":
            resp = self._s3.get_object(Bucket=self.bucket, Key=key)
            return resp["Body"].read(), _normalize_etag(resp.get("ETag"))
        import urllib.parse
        data, hdrs = self._cf_request_full("GET", f"objects/{urllib.parse.quote(key, safe='/')}")
        return data, _normalize_etag(hdrs.get("etag"))

    def get_bytes(self, key: str) -> bytes:
        return self.get_bytes_with_etag(key)[0]

    def head_object(self, key: str) -> dict[str, Any] | None:
        """Return {'size': int, 'etag': str | None} or None if missing."""
        if self.mode == "s3":
            try:
                resp = self._s3.head_object(Bucket=self.bucket, Key=key)
                return {"size": int(resp.get("ContentLength") or 0), "etag": _normalize_etag(resp.get("ETag"))}
            except Exception as exc:
                if _is_s3_code(exc, {"404", "NoSuchKey", "NotFound"}, {404}):
                    return None
                raise
        import urllib.parse
        try:
            _, hdrs = self._cf_request_full("HEAD", f"objects/{urllib.parse.quote(key, safe='/')}")
        except _R2NotFoundError:
            return None
        return {"size": int(hdrs.get("content-length") or 0), "etag": _normalize_etag(hdrs.get("etag"))}

    def put_bytes(
        self, key: str, data: bytes, content_type: str = "application/octet-stream",
        *, if_match: str | None = None, if_none_match: str | None = None,
    ) -> str | None:
        if self.mode == "s3":
            kwargs: dict[str, Any] = {"Bucket": self.bucket, "Key": key, "Body": data, "ContentType": content_type}
            if if_match is not None:
                kwargs["IfMatch"] = if_match
            if if_none_match is not None:
                kwargs["IfNoneMatch"] = if_none_match
            try:
                resp = self._s3.put_object(**kwargs)
            except Exception as exc:
                if _is_s3_code(exc, {"PreconditionFailed", "412"}, {412}):
                    raise R2PreconditionError(f"S3 R2 precondition failed for {key!r}: {exc}") from exc
                raise
            return _normalize_etag(resp.get("ETag"))

        import urllib.parse
        extra_headers: dict[str, str] = {}
        if if_match is not None:
            extra_headers["If-Match"] = if_match
        if if_none_match is not None:
            extra_headers["If-None-Match"] = if_none_match
        raw_resp, hdrs = self._cf_request_full(
            "PUT", f"objects/{urllib.parse.quote(key, safe='/')}",
            body=data, content_type=content_type, extra_headers=extra_headers,
        )
        etag = _normalize_etag(hdrs.get("etag"))
        if etag is None and raw_resp:
            try:
                doc = json.loads(raw_resp.decode("utf-8"))
                if isinstance(doc, dict) and isinstance(doc.get("result"), dict):
                    etag = _normalize_etag(doc["result"].get("etag"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                pass
        return etag

    def copy_object(self, src_key: str, dst_key: str, *, if_match: str | None = None) -> bool:
        """Server-side copy within the R2 bucket in S3 mode; returns False if caller should fall back."""
        if self.mode != "s3":
            return False
        kwargs: dict[str, Any] = {
            "Bucket": self.bucket,
            "CopySource": {"Bucket": self.bucket, "Key": src_key},
            "Key": dst_key,
        }
        if if_match is not None:
            kwargs["CopySourceIfMatch"] = if_match
        try:
            self._s3.copy_object(**kwargs)
        except Exception as exc:
            if _is_s3_code(exc, {"PreconditionFailed", "412"}, {412}):
                raise R2PreconditionError(f"S3 R2 copy precondition failed for {src_key!r} -> {dst_key!r}: {exc}") from exc
            raise
        return True

    def delete_key(self, key: str) -> None:
        """Delete a single object key from the R2 bucket."""
        if self.mode == "s3":
            self._s3.delete_object(Bucket=self.bucket, Key=key)
            return
        import urllib.parse
        self._cf_request("DELETE", f"objects/{urllib.parse.quote(key, safe='/')}")

    def delete_keys(self, keys: list[str]) -> None:
        """Delete multiple object keys via S3 DeleteObjects (or concurrent CF API calls)."""
        if not keys:
            return
        if self.mode == "s3":
            for i in range(0, len(keys), 1000):
                chunk = keys[i : i + 1000]
                resp = self._s3.delete_objects(Bucket=self.bucket, Delete={"Objects": [{"Key": k} for k in chunk], "Quiet": True})
                if errs := (resp or {}).get("Errors"):
                    raise RuntimeError(f"S3 delete_objects failed for {len(errs)} key(s): {errs[:3]!r}")
            return
        with ThreadPoolExecutor(max_workers=min(8, len(keys))) as ex:
            list(ex.map(self.delete_key, keys))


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
            "s3", endpoint_url=_normalize_s3_endpoint(ep, bucket),
            aws_access_key_id=ak, aws_secret_access_key=sk, region_name="auto",
            config=Config(signature_version="s3v4", connect_timeout=15, read_timeout=60, max_pool_connections=16, retries={"max_attempts": 5, "mode": "standard"}),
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


def cmd_seed(args: argparse.Namespace) -> int:
    """Scrub local baseline data and upload baseline/*.zip, local_*.json.gz, and pbp_archive.json.gz to R2."""
    import corpus_db
    import ingest as ing  # noqa: PLC0415
    import vbr_pbp  # noqa: PLC0415

    local_root, subs_dir, pbp_archive = args.local_root, args.submissions, args.pbp_archive
    if not (local_root / "data").exists():
        raise FileNotFoundError(f"Missing local Godot data folder: {local_root / 'data'}")
    if not pbp_archive.exists():
        raise FileNotFoundError(f"Missing PBP archive: {pbp_archive}")

    data_dir = local_root / "data"
    prof_cands = [data_dir / fn for fn in ("profiles.json.old", "profiles.json.bak", "profiles.json")]
    if (data_dir / "flagged").exists():
        prof_cands.extend(sorted((data_dir / "flagged").glob("profiles*.json*")))
    profiles_list = [scrub_profile_blob(json.loads(p.read_text(encoding="utf-8"))) for p in prof_cands if p.exists()]

    vbr_entries: list[dict[str, Any]] = []
    replays_dir = local_root / "replays"
    if replays_dir.exists():
        keep_kinds = set(vbr_pbp.PBP_EVENT_KINDS)
        for p in sorted(replays_dir.glob("*.vbr")):
            meta, slots, events = ing.read_vbr_file_meta_slots_events(p, keep_event_kinds=keep_kinds)
            vbr_entries.append(corpus_db._scrub_vbr_entry(p.name, p.stat().st_mtime, meta, slots, events))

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
            rkey, raw = f"baseline/submissions/{zp.name}", zp.read_bytes()
            if not args.force and existing_zips.get(rkey) == len(raw):
                skipped_zips += 1
                continue
            client.put_bytes(rkey, raw, "application/zip")
            uploaded_zips += 1

    print(
        f"Seeded R2 bucket {client.bucket}: local_orangew={len(local_gz):,}B "
        f"({len(profiles_list)} profiles, {len(vbr_entries)} vbr), "
        f"pbp_archive={pbp_archive.stat().st_size:,}B, zips uploaded={uploaded_zips} skipped={skipped_zips}"
    )
    return 0


def _safe_pulled_dest(out_dir: pathlib.Path, resolved_out: pathlib.Path, key: str, prefix: str = "") -> pathlib.Path:
    name = posixpath.basename(key.replace("\\", "/"))
    if not name or name in (".", "..") or "/" in name or "\\" in name:
        raise RuntimeError(f"Refusing unsafe R2 object key {key!r}")
    dest = out_dir / f"{prefix}{name}"
    if dest.resolve().parent != resolved_out:
        raise RuntimeError(f"Refusing path traversal for R2 key {key!r} -> {dest}")
    return dest


def _load_pending_inbox(staging_dir: pathlib.Path) -> tuple[dict[str, Any], list[tuple[str, pathlib.Path]], bool, list[str]]:
    pending_path = staging_dir / ".pending_inbox.json"
    if not pending_path.exists():
        return {}, [], False, []
    pending = json.loads(pending_path.read_text(encoding="utf-8"))
    staged = dict(pending.get("staged") or {})
    resolved_staging = staging_dir.resolve()
    inbox_pairs: list[tuple[str, pathlib.Path]] = []
    for k in pending.get("keys") or []:
        fname = staged.get(k)
        if not fname:
            raise FileNotFoundError(f"Missing staged filename mapping for {k}")
        bp = staging_dir / fname
        if bp.resolve().parent != resolved_staging:
            raise RuntimeError(f"Refusing path escape in staged mapping {k!r} -> {bp}")
        if not bp.exists():
            raise FileNotFoundError(f"Missing staged submission bundle {bp} for {k}")
        inbox_pairs.append((k, bp))
    return pending, inbox_pairs, bool(pending.get("needs_sqlite_bootstrap")), list(pending.get("bootstrap_files") or [])


def _quarantine_submission(client_fn: Any, key: str, bp: pathlib.Path, exc: Exception, *, dry_run: bool) -> str | None:
    import bronze_archive

    print(f"WARN: Quarantining invalid submission {key}: {exc}", file=sys.stderr)
    if dry_run:
        return None
    raw_bytes = bp.read_bytes()
    ts = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    sha_full = hashlib.sha256(raw_bytes).hexdigest()
    sha12 = sha_full[:12]
    safe_name = bronze_archive.sanitize_archive_name(posixpath.basename(key.replace("\\", "/")) or bp.name)
    rejected_key = f"rejected/{ts}_{sha12}_{safe_name}"
    client = client_fn()
    client.put_bytes(rejected_key, raw_bytes, "application/octet-stream")
    client.delete_key(key)
    try:
        client.delete_key(f"dedupe/{sha_full}")
    except _R2NotFoundError:
        pass
    return rejected_key


def _write_github_output(out_path: pathlib.Path | None, **fields: bool) -> None:
    if out_path is None:
        return
    with out_path.open("a", encoding="utf-8") as fh:
        for key, val in fields.items():
            fh.write(f"{key}={'true' if val else 'false'}\n")


def cmd_pull(args: argparse.Namespace) -> int:
    """Download Silver SQLite corpus (or legacy baseline on first migration) and pending submissions from R2."""
    import corpus_db
    import player_history

    out_dir, pbp_out = args.out_dir, args.pbp_archive
    out_dir.mkdir(parents=True, exist_ok=True)
    pbp_out.parent.mkdir(parents=True, exist_ok=True)
    resolved_out = out_dir.resolve()
    gh_out: pathlib.Path | None = getattr(args, "github_output", None)
    skip_if_no_work = bool(getattr(args, "skip_if_no_work", False))

    t_pull0 = time.perf_counter()
    client = create_r2_client(args.bucket)
    with ThreadPoolExecutor(max_workers=2) as ex:
        fut_corpus = ex.submit(client.list_prefix, "corpus/")
        fut_subs = ex.submit(client.list_prefix, "submissions/")
        corpus_keys = fut_corpus.result()
        raw_sub_keys = fut_subs.result()
    t_list = time.perf_counter()

    counts = {"sqlite": 0, "pbp_archive": 0, "baseline_zips": 0, "baseline_json_gz": 0, "legacy_corpus": 0, "community_inbox": 0}
    bootstrap_files: list[str] = []
    import silver_split
    has_hot = silver_split.CORPUS_HOT_R2_KEY in corpus_keys
    pull_r2_key = silver_split.CORPUS_HOT_R2_KEY if has_hot else corpus_db.CORPUS_R2_KEY
    needs_bootstrap = (not has_hot) and (corpus_db.CORPUS_R2_KEY not in corpus_keys)
    existing_snapshots = sorted(k for k in corpus_keys if k.startswith("corpus/snapshots/"))
    sub_keys = [
        key for key in sorted(raw_sub_keys.keys())
        if (name := posixpath.basename(key.replace("\\", "/")))
        and name != "pbp_archive.json.gz"
        and (name.endswith(".zip") or name.endswith(".json.gz"))
    ]
    has_work = bool(sub_keys) or needs_bootstrap
    if skip_if_no_work and not has_work:
        pending_doc: dict[str, Any] = {
            "keys": [], "staged": {}, "needs_sqlite_bootstrap": False,
            "bootstrap_files": [], "existing_snapshots": existing_snapshots,
        }
        (out_dir / ".pending_inbox.json").write_text(json.dumps(pending_doc, indent=2), encoding="utf-8")
        _write_github_output(gh_out, has_work=False)
        print(f"Pulled R2 {client.bucket}: skipped download (has_work=False, keys=0, bootstrap=False)")
        return 0

    pending_keys: list[str] = []
    staged_map: dict[str, str] = {}
    sub_plan: list[tuple[str, pathlib.Path]] = []
    used_dest_names: set[str] = set()
    for idx, key in enumerate(sub_keys):
        dest = _safe_pulled_dest(out_dir, resolved_out, key, prefix="inbox_")
        if dest.name in used_dest_names or dest.exists():
            dest = _safe_pulled_dest(out_dir, resolved_out, key, prefix=f"inbox_{idx}_")
        used_dest_names.add(dest.name)
        pending_keys.append(key)
        staged_map[key] = dest.name
        sub_plan.append((key, dest))
    counts["community_inbox"] = len(sub_plan)

    zst_path = out_dir / f"{corpus_db.CORPUS_DB_FILENAME}.zst"
    corpus_etag: str | None = None
    hist_meta: dict[str, Any] = {}
    baseline_plan: list[tuple[str, pathlib.Path, str]] = []
    if needs_bootstrap:
        zst_path.unlink(missing_ok=True)
        baseline_keys = sorted(client.list_prefix("baseline/").keys())
        if not baseline_keys:
            raise RuntimeError(f"Refusing pull: neither {corpus_db.CORPUS_R2_KEY} nor baseline/ found in R2 bucket {client.bucket}")
        for key in baseline_keys:
            norm_key = key.replace("\\", "/")
            name = posixpath.basename(norm_key)
            if not name:
                continue
            if norm_key == "baseline/pbp_archive.json.gz":
                baseline_plan.append((key, pbp_out, "pbp_archive"))
            elif (norm_key.startswith("baseline/submissions/") and name.endswith(".zip")) or (norm_key.startswith("baseline/local_") and name.endswith(".json.gz")):
                dest = _safe_pulled_dest(out_dir, resolved_out, key)
                baseline_plan.append((key, dest, "baseline_zips" if name.endswith(".zip") else "baseline_json_gz"))
        if "corpus/community_corpus.json.gz" in corpus_keys:
            dest = _safe_pulled_dest(out_dir, resolved_out, "corpus/community_corpus.json.gz")
            baseline_plan.append(("corpus/community_corpus.json.gz", dest, "legacy_corpus"))
        bootstrap_files = [str(dst) for _, dst, _ in baseline_plan]
        for _, _, ckey in baseline_plan:
            counts[ckey] += 1

    sq_t = {"dl": 0.0, "decomp": 0.0, "zst_write": 0.0}
    def _pull_sqlite() -> str | None:
        etag, st = silver_split.stream_download_zst_db(
            client, pull_r2_key, zst_path, out_dir / corpus_db.CORPUS_DB_FILENAME,
        )
        sq_t.update(st)
        return etag

    def _download_to(key: str, dest: pathlib.Path) -> None:
        dest.write_bytes(client.get_bytes(key))

    t_dl0 = time.perf_counter()
    total_jobs = (1 if not needs_bootstrap else len(baseline_plan)) + len(sub_plan) + 1
    with ThreadPoolExecutor(max_workers=min(8, max(1, total_jobs))) as ex:
        fut_sqlite = ex.submit(_pull_sqlite) if not needs_bootstrap else None
        fut_hist = ex.submit(player_history.pull_from_r2, client, corpus_keys, out_dir, hist_meta)
        dl_futs = [ex.submit(_download_to, key, dest) for key, dest, _ in baseline_plan]
        dl_futs.extend(ex.submit(_download_to, key, dest) for key, dest in sub_plan)
        if fut_sqlite is not None:
            corpus_etag = fut_sqlite.result()
            counts["sqlite"] = 1
        counts["player_history"] = int(fut_hist.result())
        for fut in dl_futs:
            fut.result()
    t_pull_end = time.perf_counter()
    pull_t = {
        "total": round(t_pull_end - t_pull0, 3), "list": round(t_list - t_pull0, 3),
        "dl_wall": round(t_pull_end - t_dl0, 3), "sqlite_dl": round(sq_t["dl"], 3),
        "sqlite_decomp": round(sq_t["decomp"], 3), "sqlite_zst_write": round(sq_t["zst_write"], 3),
    }
    (out_dir / ".timings_pull.json").write_text(json.dumps(pull_t, indent=2), encoding="utf-8")

    pending_doc = {
        "keys": pending_keys, "staged": staged_map,
        "needs_sqlite_bootstrap": needs_bootstrap, "bootstrap_files": bootstrap_files,
        "existing_snapshots": existing_snapshots,
        **hist_meta,
    }
    if not needs_bootstrap:
        pending_doc["corpus_etag"] = corpus_etag
        pending_doc["corpus_zst"] = zst_path.name
        pending_doc["corpus_r2_key"] = pull_r2_key
        pending_doc["corpus_tier"] = "hot" if has_hot else "full"
    (out_dir / ".pending_inbox.json").write_text(json.dumps(pending_doc, indent=2), encoding="utf-8")
    _write_github_output(gh_out, has_work=has_work)
    print(f"Pulled R2 {client.bucket}: " + ", ".join(f"{k}={v}" for k, v in counts.items()))
    print(f"Pull timings: total={pull_t['total']:.2f}s (list={pull_t['list']:.2f}s, dl_wall={pull_t['dl_wall']:.2f}s [sqlite_dl={pull_t['sqlite_dl']:.2f}s, decomp={pull_t['sqlite_decomp']:.2f}s, zst_write={pull_t['sqlite_zst_write']:.2f}s])")
    return 0


def cmd_validate_inbox(args: argparse.Namespace) -> int:
    """Validate staged inbox bundles in an isolated copy of jvb.sqlite and quarantine bad submissions."""
    import r2_pipeline
    return r2_pipeline.run_validate_inbox(args)


def cmd_compact(args: argparse.Namespace) -> int:
    """Archive pending submissions to Bronze archive/ and incrementally compact into Silver corpus/jvb.sqlite.zst."""
    import r2_pipeline
    return r2_pipeline.run_compact(args)


def cmd_hold_inbox(args: argparse.Namespace) -> int:
    """Move pending inbox bundles to held/ without deleting dedupe markers."""
    import r2_pipeline
    return r2_pipeline.run_hold_inbox(args)


def cmd_archive_list(args: argparse.Namespace) -> int:
    """List immutable Bronze archive objects in R2."""
    import bronze_archive

    client = create_r2_client(args.bucket)
    objs = bronze_archive.list_archive(client, month=args.month)
    for k, sz in sorted(objs.items()):
        print(f"{sz:>10,}  {k}")
    print(f"Total: {len(objs)} object(s), {sum(objs.values()):,} bytes")
    return 0


def cmd_archive_replay(args: argparse.Namespace) -> int:
    """Download and SHA-256-verify Bronze archived raw bundles into a local directory."""
    import bronze_archive

    client = create_r2_client(args.bucket)
    paths = bronze_archive.replay_archive(client, args.out_dir, month=args.month, limit=args.limit)
    print(f"Replayed {len(paths)} verified Bronze bundle(s) into {args.out_dir}")
    return 0


def _node_check_inline(code: str) -> None:
    import subprocess, tempfile
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as tf:
        tf.write(code)
        tmp_js = pathlib.Path(tf.name)
    try:
        subprocess.run(["node", "--check", str(tmp_js)], check=True)
    finally:
        tmp_js.unlink(missing_ok=True)


def _extract_meta_content(html: str, meta_name: str) -> str | None:
    for m in re.finditer(r"<meta\b([^>]*)/?>", html, re.I):
        attrs = m.group(1)
        nm = re.search(r'\bname=["\']([^"\']+)["\']', attrs, re.I)
        if nm and nm.group(1).strip().lower() == meta_name.lower():
            ct = re.search(r'\bcontent=["\']([^"\']*)["\']', attrs, re.I)
            return ct.group(1).strip() if ct else ""
    return None


def _load_strict_no_sid64(path: pathlib.Path, sid64_re: re.Pattern[bytes]) -> Any:
    if not path.exists():
        raise RuntimeError(f"Missing Gold split artifact {path}")
    raw = path.read_bytes()
    if sid64_re.search(raw):
        raise AssertionError(f"Full 17-digit SteamID64 found in {path}")
    return sanitize.loads_strict_json(raw)


def cmd_verify(args: argparse.Namespace) -> int:
    """Validate JS syntax via node --check and verify SITE_DATA (inline or Gold split) invariants."""
    import subprocess
    html_path: pathlib.Path = args.html
    html = html_path.read_text(encoding="utf-8")
    if m_ph := re.search(r"__[A-Z0-9_]+__", html):
        raise AssertionError(f"Unreplaced template placeholder {m_ph.group(0)!r} in {html_path}")
    sid64_re = re.compile(r"7656119\d{10}")
    sid64_bre = re.compile(rb"7656119[0-9]{10}")
    if sid64_re.search(html):
        raise AssertionError(f"Full 17-digit SteamID64 found in {html_path}")

    ext_srcs: list[str] = []
    local_js: list[pathlib.Path] = []
    inline_bodies: list[str] = []
    for attrs, body in re.findall(r"<script\b([^>]*)>(.*?)</script>", html, re.S | re.I):
        m_src = re.search(r'\bsrc=["\']([^"\']+)["\']', attrs, re.I)
        if m_src:
            src = m_src.group(1).strip()
            ext_srcs.append(src)
            if not src.startswith(("http://", "https://", "//", "data:")):
                js_path = html_path.parent / src.split("?", 1)[0].split("#", 1)[0]
                if not js_path.is_file():
                    raise RuntimeError(f"Missing external script {js_path} referenced by {html_path}")
                local_js.append(js_path)
        elif body.strip():
            inline_bodies.append(body)
    checked_scripts = len(local_js) + len(inline_bodies)
    if checked_scripts == 0:
        raise RuntimeError(f"No verifiable <script> blocks or external scripts found in {html_path}")

    m_data = re.search(r"const (?:INLINE_SITE_DATA|SITE_DATA) = (\{.*?\});\s*(?:\n|</script>)", html, re.S)
    is_split = bool(re.search(r"const INLINE_SITE_DATA = null;\s*", html)) or (
        m_data is None and any(re.search(r"(?:^|/)assets/app\.[^/\"']+\.js(?:\?|$)", s) for s in ext_srcs)
    )

    with ThreadPoolExecutor(max_workers=min(8, max(2, checked_scripts + 4))) as ex:
        node_futs = [ex.submit(subprocess.run, ["node", "--check", str(jp)], check=True) for jp in local_js]
        node_futs.extend(ex.submit(_node_check_inline, body) for body in inline_bodies)

        if is_split:
            data_dir = html_path.parent / "data"
            site_data = _load_strict_no_sid64(data_dir / "summary.json", sid64_bre)
            meta = site_data["meta"]
            html_ver = _extract_meta_content(html, "jvb-data-ver")
            if not html_ver or html_ver != str(meta.get("data_ver") or ""):
                raise AssertionError(f"HTML jvb-data-ver={html_ver!r} != summary meta.data_ver={meta.get('data_ver')!r}")

            expected_ver = meta.get("data_ver")
            bucket_paths: list[pathlib.Path] = []
            for subdir, count_key in (("players", "player_buckets"), ("matches", "match_buckets")):
                n_b = int(meta.get(count_key, 0))
                if n_b <= 0:
                    raise AssertionError(f"Invalid {count_key}={n_b} in summary.json")
                bucket_paths.extend(data_dir / subdir / f"b_{bi:02d}.json" for bi in range(n_b))

            def _check_bucket(bp: pathlib.Path) -> None:
                b_obj = _load_strict_no_sid64(bp, sid64_bre)
                if not isinstance(b_obj, dict) or "ver" not in b_obj or not isinstance(b_obj.get("items"), dict):
                    raise AssertionError(f"Invalid versioned bucket schema in {bp}")
                if b_obj.get("ver") != expected_ver:
                    raise AssertionError(f"Bucket {bp} ver={b_obj.get('ver')!r} != {expected_ver!r}")

            mi_fut = ex.submit(_load_strict_no_sid64, data_dir / "matches_index.json", sid64_bre)
            mids_fut = ex.submit(_load_strict_no_sid64, data_dir / "match_ids.json", sid64_bre)
            bucket_futs = [ex.submit(_check_bucket, bp) for bp in bucket_paths]

            for asset_name in REQUIRED_STATIC_ASSETS:
                if not (html_path.parent / asset_name).is_file():
                    raise RuntimeError(f"Missing required static asset {html_path.parent / asset_name}")

            mi_doc = mi_fut.result()
            if len(mi_doc.get("matches") or []) != int(meta.get("mmr_matches", -1)):
                raise AssertionError(f"matches_index.json length {len(mi_doc.get('matches') or [])} != meta.mmr_matches {meta.get('mmr_matches')}")
            mids_doc = mids_fut.result()
            if not isinstance(mids_doc, dict) or mids_doc.get("ver") != expected_ver or not isinstance(mids_doc.get("ids"), list):
                raise AssertionError(f"Invalid match_ids.json schema or ver={mids_doc.get('ver') if isinstance(mids_doc, dict) else None!r} != {expected_ver!r}")
            mids_list = mids_doc["ids"]
            if len(mids_list) != int(meta.get("mmr_matches", -1)):
                raise AssertionError(f"match_ids.json length {len(mids_list)} != meta.mmr_matches {meta.get('mmr_matches')}")
            non_empty_mids = [str(x) for x in mids_list if isinstance(x, str) and x]
            if len(non_empty_mids) != len(set(non_empty_mids)):
                raise AssertionError("Duplicate match IDs found in match_ids.json")
            for bf in bucket_futs:
                bf.result()
            mode_tag = f"split({meta['player_buckets']}p/{meta['match_buckets']}m)"
        else:
            if not m_data:
                raise RuntimeError(f"Missing SITE_DATA JSON payload in {html_path}")
            raw_json = m_data.group(1)
            if "</script" in raw_json.lower():
                raise AssertionError(f"Unescaped </script tag found in SITE_DATA of {html_path}")
            site_data = sanitize.loads_strict_json(raw_json)
            meta = site_data["meta"]
            mode_tag = "inline"

        for req_key, floor in {"mmr_matches": 300, "mmr_players": 800, "box_matches": 200, "pbp_rallies": 10000}.items():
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

        prev_db: pathlib.Path | None = getattr(args, "prev_db", None)
        if prev_db is not None:
            if prev_db.exists():
                import corpus_db
                corpus_db.verify_against_prev_db(prev_db, meta)
            elif (prev_db.parent / ".prev_verify_counts.json").is_file():
                import silver_split
                silver_split.verify_against_prev_counts_file(prev_db.parent / ".prev_verify_counts.json", meta)

        for nf in node_futs:
            nf.result()

    print(
        f"Verified {html_path} [{mode_tag}]: node --check OK, matches={meta['mmr_matches']}, "
        f"players={meta['mmr_players']}, rallies={meta['pbp_rallies']}, deltas={deltas}"
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="R2 sync, Bronze archive, Silver SQLite compaction, and Gold verifier for jvb_stats.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_seed = sub.add_parser("seed", help="Scrub local baseline and upload to R2.")
    p_seed.add_argument("--local-root", type=pathlib.Path, default=pathlib.Path(os.environ.get("APPDATA", "")) / "Godot" / "app_userdata" / "volleyball")
    p_seed.add_argument("--submissions", type=pathlib.Path, default=ROOT_DIR / "data" / "submissions")
    p_seed.add_argument("--pbp-archive", type=pathlib.Path, default=ROOT_DIR / "data" / "pbp_archive.json.gz")
    p_seed.add_argument("--bucket", default=None)
    p_seed.add_argument("--force", action="store_true")
    p_pull = sub.add_parser("pull", help="Pull Silver SQLite corpus and pending submissions from R2.")
    p_pull.add_argument("--out-dir", type=pathlib.Path, required=True)
    p_pull.add_argument("--pbp-archive", type=pathlib.Path, required=True)
    p_pull.add_argument("--bucket", default=None)
    p_pull.add_argument("--github-output", type=pathlib.Path, default=None)
    p_pull.add_argument("--skip-if-no-work", action="store_true")
    for cname, chelp in (("validate-inbox", "Validate staged inbox bundles and quarantine invalid submissions."), ("compact", "Archive pending submissions to Bronze and compact into Silver SQLite.")):
        p = sub.add_parser(cname, help=chelp)
        p.add_argument("--staging-dir", type=pathlib.Path, required=True)
        p.add_argument("--bucket", default=None)
        p.add_argument("--dry-run", action="store_true")
        if cname == "validate-inbox":
            p.add_argument("--github-output", type=pathlib.Path, default=None)
        if cname == "compact":
            p.add_argument("--hot-cold", action="store_true", help="Archive raw payloads to monthly Cold shards and upload Hot DB")
            p.add_argument("--allow-cache-only", action="store_true", help="Allow compacting cache/Hot migration updates even with 0 inbox bundles")
    p_hold = sub.add_parser("hold-inbox", help="Move pending inbox bundles to held/ without deleting dedupe markers.")
    p_hold.add_argument("--staging-dir", type=pathlib.Path, required=True)
    p_hold.add_argument("--bucket", default=None)
    p_hold.add_argument("--dry-run", action="store_true")
    p_hold.add_argument("--reason", default="")
    p_alist = sub.add_parser("archive-list", help="List immutable Bronze archive objects in R2.")
    p_alist.add_argument("--month", default=None, help="Optional YYYY-MM filter")
    p_alist.add_argument("--bucket", default=None)
    p_arep = sub.add_parser("archive-replay", help="Download verified Bronze archive bundles for historical replay.")
    p_arep.add_argument("--out-dir", type=pathlib.Path, required=True)
    p_arep.add_argument("--month", default=None, help="Optional YYYY-MM filter")
    p_arep.add_argument("--limit", type=int, default=None)
    p_arep.add_argument("--bucket", default=None)
    p_ver = sub.add_parser("verify", help="Verify built HTML JS and SITE_DATA invariants.")
    p_ver.add_argument("--html", type=pathlib.Path, required=True)
    p_ver.add_argument("--prev-db", type=pathlib.Path, default=None)
    args = parser.parse_args()
    handlers = {
        "seed": cmd_seed, "pull": cmd_pull, "validate-inbox": cmd_validate_inbox,
        "compact": cmd_compact, "hold-inbox": cmd_hold_inbox, "archive-list": cmd_archive_list,
        "archive-replay": cmd_archive_replay, "verify": cmd_verify,
    }
    return handlers[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())
