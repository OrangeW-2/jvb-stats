"""Immutable, content-addressed Bronze cold archive on Cloudflare R2."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import gzip
import hashlib
import io
import json
import pathlib
import posixpath
import re
import zipfile
from typing import Any

ARCHIVE_PREFIX = "archive/"
SHA256_PREFIX_LEN = 12
MAX_ARCHIVE_NAME_LEN = 120
MAX_MANIFEST_BYTES = 262_144
MAX_GZIP_MANIFEST_BYTES = 80 * 1024 * 1024
MIN_VALID_YEAR = 2000
MAX_VALID_YEAR = 2100
PRESERVED_EXTENSIONS = (".json.gz", ".zip", ".gz")

_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_KEY_BASE_RE = re.compile(rf"^([0-9a-f]{{{SHA256_PREFIX_LEN}}})_(.+)$")
_FILENAME_YYYYMMDD_RE = re.compile(r"(?<!\d)(20\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?!\d)")
_FILENAME_ISO_DATE_RE = re.compile(r"(?<!\d)(20\d{2})-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])(?!\d)")
_UNSAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def sanitize_archive_name(raw_name: str) -> str:
    """Strip path separators, preserve .json.gz/.zip extensions, replace unsafe chars, and bound length."""
    if not isinstance(raw_name, str):
        raise TypeError(f"Expected str for raw_name, got {type(raw_name).__name__}")
    base = raw_name.strip().replace("\\", "/").rsplit("/", 1)[-1]
    low = base.lower()
    ext = ""
    stem = base
    for cand in PRESERVED_EXTENSIONS:
        if low.endswith(cand):
            ext = cand
            stem = base[: -len(cand)]
            break
    stem = _UNSAFE_NAME_RE.sub("_", stem)
    stem = re.sub(r"\.{2,}", "_", stem)
    stem = re.sub(r"_+", "_", stem).strip("._-")
    max_stem = MAX_ARCHIVE_NAME_LEN - len(ext)
    if len(stem) > max_stem:
        stem = stem[:max_stem].rstrip("._-")
    if not stem:
        stem = "bundle"
    return f"{stem}{ext}"


def derive_archive_month(submitted_at_utc: str | None = None, filename: str | None = None) -> str:
    """Extract YYYY-MM from ISO timestamp, else YYYYMMDD/YYYY-MM-DD in filename, else current UTC YYYY-MM."""
    if isinstance(submitted_at_utc, str) and submitted_at_utc.strip():
        try:
            parsed = dt.datetime.fromisoformat(submitted_at_utc.strip().replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=dt.timezone.utc)
            else:
                parsed = parsed.astimezone(dt.timezone.utc)
            if MIN_VALID_YEAR <= parsed.year <= MAX_VALID_YEAR:
                return parsed.strftime("%Y-%m")
        except ValueError:
            pass

    if isinstance(filename, str) and filename.strip():
        base = filename.replace("\\", "/").rsplit("/", 1)[-1]
        for pattern in (_FILENAME_YYYYMMDD_RE, _FILENAME_ISO_DATE_RE):
            for match in pattern.finditer(base):
                y, m, d = int(match.group(1)), int(match.group(2)), int(match.group(3))
                try:
                    dt.date(y, m, d)
                except ValueError:
                    continue
                if MIN_VALID_YEAR <= y <= MAX_VALID_YEAR:
                    return f"{y:04d}-{m:02d}"

    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m")


def build_archive_key(
    raw_bytes: bytes,
    raw_name: str,
    submitted_at_utc: str | None = None,
) -> str:
    """Return content-addressed Bronze R2 key: archive/YYYY-MM/<sha256_12>_<safe_name>."""
    if not isinstance(raw_bytes, bytes):
        raise TypeError(f"Expected bytes for raw_bytes, got {type(raw_bytes).__name__}")
    safe_name = sanitize_archive_name(raw_name)
    month = derive_archive_month(submitted_at_utc=submitted_at_utc, filename=safe_name)
    digest_prefix = hashlib.sha256(raw_bytes).hexdigest()[:SHA256_PREFIX_LEN]
    return f"{ARCHIVE_PREFIX}{month}/{digest_prefix}_{safe_name}"


def _content_type_for_name(name: str) -> str:
    low = name.lower()
    if low.endswith(".zip"):
        return "application/zip"
    if low.endswith(".gz"):
        return "application/gzip"
    return "application/octet-stream"


def _extract_submitted_at_utc(raw_bytes: bytes, raw_name: str) -> str | None:
    """Best-effort extraction of manifest collected_at_utc from .zip or .json.gz bundles."""
    low = raw_name.lower()
    if low.endswith(".zip"):
        try:
            with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
                man_member = next(
                    (n for n in zf.namelist() if n.replace("\\", "/") == "manifest.json"),
                    None,
                )
                if man_member is None:
                    return None
                with zf.open(man_member, "r") as fp:
                    data = fp.read(MAX_MANIFEST_BYTES + 1)
                if len(data) > MAX_MANIFEST_BYTES:
                    return None
                doc = json.loads(data.decode("utf-8"))
        except (zipfile.BadZipFile, KeyError, UnicodeDecodeError, json.JSONDecodeError, OSError):
            return None
        if isinstance(doc, dict):
            ts = doc.get("collected_at_utc") or doc.get("submitted_at_utc")
            return ts.strip() if isinstance(ts, str) and ts.strip() else None
        return None

    if low.endswith(".json.gz"):
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(raw_bytes), mode="rb") as gf:
                data = gf.read(MAX_GZIP_MANIFEST_BYTES + 1)
            if len(data) > MAX_GZIP_MANIFEST_BYTES:
                return None
            doc = json.loads(data.decode("utf-8"))
        except (OSError, EOFError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
            return None
        manifest = doc.get("manifest") if isinstance(doc, dict) else None
        if isinstance(manifest, dict):
            ts = manifest.get("collected_at_utc") or manifest.get("submitted_at_utc")
            return ts.strip() if isinstance(ts, str) and ts.strip() else None
    return None


def verify_etag_md5(etag: Any, raw_bytes: bytes, key: str) -> None:
    """Verify single-part ETag matches MD5 of raw_bytes when an ETag is returned."""
    if etag is None:
        return
    clean_etag = str(etag).strip().strip('"')
    if clean_etag and "-" not in clean_etag:
        expected_md5 = hashlib.md5(raw_bytes).hexdigest()
        if clean_etag.lower() != expected_md5.lower():
            raise RuntimeError(
                f"ETag/MD5 mismatch for {key!r}: expected {expected_md5}, got {clean_etag!r}"
            )


def _remote_object_size(client: Any, key: str) -> int | None:
    if hasattr(client, "head_object"):
        head = client.head_object(key)
        return None if head is None else int(head.get("size") or 0)
    return client.list_prefix(key).get(key)


def archive_bytes(
    client: Any,
    raw_bytes: bytes,
    raw_name: str,
    *,
    submitted_at_utc: str | None = None,
    existing_index: dict[str, int] | None = None,
    skip_prelist: bool = False,
    dry_run: bool = False,
) -> tuple[str, bool]:
    """Idempotently archive raw bundle bytes under archive/YYYY-MM/ with immutability and size verification."""
    from r2_sync import R2PreconditionError

    archive_key = build_archive_key(raw_bytes, raw_name, submitted_at_utc=submitted_at_utc)
    if existing_index is None and not skip_prelist:
        month_prefix = f"{archive_key.rsplit('/', 1)[0]}/"
        index: dict[str, int] = client.list_prefix(month_prefix)
    else:
        index = existing_index or {}

    if archive_key in index:
        existing_size = int(index[archive_key])
        if existing_size != len(raw_bytes):
            raise RuntimeError(
                f"Bronze archive immutability violation for {archive_key!r}: "
                f"existing size {existing_size} != incoming size {len(raw_bytes)}"
            )
        return archive_key, False

    if not dry_run:
        try:
            etag = client.put_bytes(
                archive_key,
                raw_bytes,
                _content_type_for_name(archive_key),
                if_none_match="*",
            )
        except R2PreconditionError:
            stored_size = _remote_object_size(client, archive_key)
            if stored_size != len(raw_bytes):
                raise RuntimeError(
                    f"Bronze archive immutability violation after precondition race for {archive_key!r}: "
                    f"stored size {stored_size!r} != incoming size {len(raw_bytes)}"
                )
            existing_raw = client.get_bytes(archive_key)
            if hashlib.sha256(existing_raw).digest() != hashlib.sha256(raw_bytes).digest():
                raise RuntimeError(
                    f"Bronze archive SHA-256 mismatch after precondition race for {archive_key!r}"
                )
            if existing_index is not None:
                existing_index[archive_key] = len(raw_bytes)
            return archive_key, False

        verify_etag_md5(etag, raw_bytes, archive_key)
        clean_etag = str(etag).strip().strip('"') if etag is not None else ""
        if not clean_etag or "-" in clean_etag:
            stored_size = _remote_object_size(client, archive_key)
            if stored_size != len(raw_bytes):
                raise RuntimeError(
                    f"Bronze archive upload verification failed for {archive_key!r}: "
                    f"expected {len(raw_bytes)} bytes, stored {stored_size!r}"
                )
        if existing_index is not None:
            existing_index[archive_key] = len(raw_bytes)

    return archive_key, True


def archive_staged_submissions(
    client: Any,
    keys_and_paths: list[tuple[str, pathlib.Path]],
    *,
    submitted_at_map: dict[str, str] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Archive all staged submissions concurrently before inbox pruning using if_none_match='*'."""
    archived: list[str] = []
    skipped: list[str] = []
    key_map: dict[str, str] = {}
    if not keys_and_paths:
        return {"archived": archived, "skipped": skipped, "key_map": key_map}

    ts_map = submitted_at_map or {}

    def _upload_one(item: tuple[str, pathlib.Path]) -> tuple[str, str, bool]:
        orig_key, local_path = item
        raw_bytes = local_path.read_bytes()
        raw_name = posixpath.basename(orig_key.replace("\\", "/")) or local_path.name
        cached_ts = str(ts_map.get(orig_key) or "").strip() or None
        submitted_at = cached_ts if cached_ts is not None else _extract_submitted_at_utc(raw_bytes, raw_name)
        archive_key, uploaded = archive_bytes(
            client,
            raw_bytes,
            raw_name,
            submitted_at_utc=submitted_at,
            skip_prelist=True,
            dry_run=dry_run,
        )
        return orig_key, archive_key, uploaded

    if len(keys_and_paths) == 1:
        results = [_upload_one(keys_and_paths[0])]
    else:
        with ThreadPoolExecutor(max_workers=min(8, len(keys_and_paths))) as ex:
            results = list(ex.map(_upload_one, keys_and_paths))

    for orig_key, archive_key, uploaded in results:
        key_map[orig_key] = archive_key
        (archived if uploaded else skipped).append(archive_key)

    return {"archived": archived, "skipped": skipped, "key_map": key_map}


def list_archive(client: Any, month: str | None = None) -> dict[str, int]:
    """List Bronze archive objects under archive/ or a validated archive/YYYY-MM/ partition."""
    prefix = ARCHIVE_PREFIX
    if month is not None:
        if not isinstance(month, str) or not _MONTH_RE.match(month):
            raise ValueError(f"Invalid archive month {month!r}; expected 'YYYY-MM'")
        prefix = f"{ARCHIVE_PREFIX}{month}/"
    return dict(sorted(client.list_prefix(prefix).items()))


def replay_archive(
    client: Any,
    out_dir: pathlib.Path,
    *,
    month: str | None = None,
    limit: int | None = None,
) -> list[pathlib.Path]:
    """Download Bronze archive bundles into out_dir, verifying byte length and sha256[:12] prefix."""
    if limit is not None and (not isinstance(limit, int) or isinstance(limit, bool) or limit < 0):
        raise ValueError(f"Invalid replay limit {limit!r}; expected non-negative int")

    objects = list_archive(client, month=month)
    keys = [k for k in sorted(objects) if not k.endswith("/") and posixpath.basename(k)]
    if limit is not None:
        keys = keys[:limit]

    out_dir.mkdir(parents=True, exist_ok=True)
    resolved_out = out_dir.resolve()
    downloaded: list[pathlib.Path] = []
    used_names: set[str] = set()

    for key in keys:
        base = posixpath.basename(key)
        match = _KEY_BASE_RE.match(base)
        if not match:
            raise RuntimeError(
                f"Malformed Bronze archive key {key!r}: expected '<sha256_{SHA256_PREFIX_LEN}>_<name>'"
            )
        expected_hash = match.group(1)
        expected_size = int(objects[key])
        raw_bytes = client.get_bytes(key)
        if len(raw_bytes) != expected_size:
            raise RuntimeError(
                f"Bronze replay size mismatch for {key!r}: "
                f"expected {expected_size} bytes, downloaded {len(raw_bytes)}"
            )
        actual_hash = hashlib.sha256(raw_bytes).hexdigest()[:SHA256_PREFIX_LEN]
        if actual_hash != expected_hash:
            raise RuntimeError(
                f"Bronze replay sha256 mismatch for {key!r}: "
                f"expected prefix {expected_hash}, got {actual_hash}"
            )

        out_name = base
        if out_name in used_names:
            rel_parts = key[len(ARCHIVE_PREFIX) :].split("/")
            month_tag = rel_parts[0] if len(rel_parts) >= 2 else "dup"
            out_name = f"{month_tag}_{base}"
            idx = 2
            while out_name in used_names:
                out_name = f"{month_tag}_{idx}_{base}"
                idx += 1
        used_names.add(out_name)

        dest = out_dir / out_name
        if dest.resolve().parent != resolved_out:
            raise RuntimeError(f"Refusing path escape for archive key {key!r} -> {dest}")
        dest.write_bytes(raw_bytes)
        downloaded.append(dest)

    return sorted(downloaded)
