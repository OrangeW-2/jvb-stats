"""Player character portrait validation, SQLite storage, R2 sync, and Gold export."""

from __future__ import annotations

import hashlib
import json
import pathlib
import re
import sqlite3
import struct
import zipfile
import zlib
from typing import Any

ROOT_DIR = pathlib.Path(__file__).resolve().parent.parent
PORTRAIT_BLOCKLIST_PATH = ROOT_DIR / "data" / "portrait_blocklist.json"
AVATAR_BASE_URL = "https://jvb-upload.jvb-stats.workers.dev/avatar/"
MIN_PORTRAIT_MATCHES = 5

PORTRAIT_CROPS: tuple[str, ...] = ("head", "upper", "full")
CROP_CODES: dict[str, str] = {"head": "h", "upper": "u", "full": "f"}
PNG_EXPECTED_DIMS: dict[str, tuple[int, int]] = {
    "head": (512, 512),
    "upper": (512, 512),
    "full": (480, 620),
}
WEBP_MAX_DIMS: dict[str, tuple[int, int]] = {
    "head": (256, 256),
    "upper": (256, 256),
    "full": (256, 340),
}
MIN_PORTRAIT_DIM = 32
MAX_WEBP_BYTES = 131_072
MAX_PNG_BYTES = 262_144

_STEAMID_RE = re.compile(r"^7656119\d{10}$")
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_PNG_SIG = b"\x89PNG\r\n\x1a\n"
_SAFE_PNG_CHUNKS = frozenset({b"IHDR", b"PLTE", b"tRNS", b"sRGB", b"gAMA", b"cHRM", b"IDAT", b"IEND"})
_FORBIDDEN_WEBP_CHUNKS = frozenset({b"EXIF", b"XMP "})

_PORTRAITS_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS player_portraits (
    sid TEXT PRIMARY KEY,
    portrait_id TEXT NOT NULL,
    ext TEXT NOT NULL,
    crops TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    head_bytes BLOB,
    upper_bytes BLOB,
    full_bytes BLOB,
    r2_synced INTEGER NOT NULL DEFAULT 0
);
"""


def ensure_portraits_table(conn: sqlite3.Connection) -> None:
    """Idempotently create the `player_portraits` table without bumping SCHEMA_VERSION."""
    conn.executescript(_PORTRAITS_SCHEMA_SQL)


def _has_portraits_table(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'player_portraits'"
    ).fetchone()
    return row is not None


def strip_and_validate_png(raw: bytes, crop: str) -> bytes:
    """Validate a portrait PNG's magic, CRC32s, exact dimensions, and strip all metadata chunks."""
    if crop not in PNG_EXPECTED_DIMS:
        raise ValueError(f"Unknown portrait crop: {crop!r}")
    if len(raw) < 33 or len(raw) > MAX_PNG_BYTES or not raw.startswith(_PNG_SIG):
        raise ValueError(f"Invalid PNG portrait for {crop} (size={len(raw)})")
    pos = 8
    n = len(raw)
    out = bytearray(_PNG_SIG)
    saw_ihdr = saw_idat = saw_iend = False
    exp_w, exp_h = PNG_EXPECTED_DIMS[crop]
    while pos < n:
        if pos + 12 > n:
            raise ValueError(f"Truncated PNG chunk in {crop} portrait at {pos}")
        clen, ctype = struct.unpack_from(">I4s", raw, pos)
        data_start = pos + 8
        data_end = data_start + clen
        if data_end + 4 > n:
            raise ValueError(f"Truncated PNG chunk payload in {crop} portrait ({ctype!r})")
        chunk_data = raw[data_start:data_end]
        (crc_got,) = struct.unpack_from(">I", raw, data_end)
        crc_exp = zlib.crc32(ctype + chunk_data) & 0xFFFFFFFF
        if crc_got != crc_exp:
            raise ValueError(f"Corrupt PNG CRC32 in {crop} portrait chunk {ctype!r}")
        if not saw_ihdr:
            if ctype != b"IHDR" or clen != 13:
                raise ValueError(f"PNG {crop} portrait missing valid leading IHDR")
            w, h, _bd, color_type = struct.unpack_from(">IIBB", chunk_data, 0)
            if (w, h) != (exp_w, exp_h):
                raise ValueError(f"PNG {crop} portrait dimensions {w}x{h} != expected {exp_w}x{exp_h}")
            if color_type not in (3, 4, 6):
                raise ValueError(f"PNG {crop} portrait must be alpha-capable (got color_type={color_type})")
            saw_ihdr = True
        if ctype == b"IDAT":
            saw_idat = True
        if ctype in _SAFE_PNG_CHUNKS:
            out.extend(raw[pos : data_end + 4])
        pos = data_end + 4
        if ctype == b"IEND":
            saw_iend = True
            break
    if not (saw_ihdr and saw_idat and saw_iend):
        raise ValueError(f"Incomplete PNG portrait for {crop}")
    return bytes(out)


def validate_webp(raw: bytes, crop: str) -> bytes:
    """Validate a portrait WebP's RIFF framing, dimensions, and absence of EXIF/XMP metadata."""
    if crop not in WEBP_MAX_DIMS:
        raise ValueError(f"Unknown portrait crop: {crop!r}")
    if len(raw) < 30 or len(raw) > MAX_WEBP_BYTES or raw[:4] != b"RIFF" or raw[8:12] != b"WEBP":
        raise ValueError(f"Invalid WebP portrait for {crop} (size={len(raw)})")
    (riff_sz,) = struct.unpack_from("<I", raw, 4)
    if 8 + riff_sz > len(raw) + 1 or riff_sz < 20:
        raise ValueError(f"Invalid WebP RIFF size in {crop} portrait")
    end = min(len(raw), 8 + riff_sz)
    pos = 12
    w = h = 0
    saw_image = False
    while pos + 8 <= end:
        cid = raw[pos : pos + 4]
        (clen,) = struct.unpack_from("<I", raw, pos + 4)
        cstart = pos + 8
        cend = cstart + clen
        if cend > end:
            raise ValueError(f"Truncated WebP chunk {cid!r} in {crop} portrait")
        if cid in _FORBIDDEN_WEBP_CHUNKS:
            raise ValueError(f"Disallowed metadata chunk {cid!r} in {crop} WebP portrait")
        if not saw_image:
            if cid == b"VP8X" and clen >= 10:
                flags = raw[cstart]
                if flags & 0x0C:
                    raise ValueError(f"WebP {crop} portrait carries disallowed EXIF/XMP flags")
                w = 1 + int.from_bytes(raw[cstart + 4 : cstart + 7], "little")
                h = 1 + int.from_bytes(raw[cstart + 7 : cstart + 10], "little")
                saw_image = True
            elif cid == b"VP8L" and clen >= 5 and raw[cstart] == 0x2F:
                (bits,) = struct.unpack_from("<I", raw, cstart + 1)
                w = (bits & 0x3FFF) + 1
                h = ((bits >> 14) & 0x3FFF) + 1
                saw_image = True
            elif cid == b"VP8 " and clen >= 10 and raw[cstart + 3 : cstart + 6] == b"\x9d\x01\x2a":
                w = struct.unpack_from("<H", raw, cstart + 6)[0] & 0x3FFF
                h = struct.unpack_from("<H", raw, cstart + 8)[0] & 0x3FFF
                saw_image = True
        pos = cend + (clen & 1)
    if not saw_image:
        raise ValueError(f"WebP {crop} portrait missing image header chunk")
    max_w, max_h = WEBP_MAX_DIMS[crop]
    if not (MIN_PORTRAIT_DIM <= w <= max_w and MIN_PORTRAIT_DIM <= h <= max_h):
        raise ValueError(f"WebP {crop} portrait dimensions {w}x{h} outside allowed {MIN_PORTRAIT_DIM}..{max_w}x{max_h}")
    if crop in ("head", "upper") and w != h:
        raise ValueError(f"WebP {crop} portrait must be square (got {w}x{h})")
    if crop == "full" and h <= w:
        raise ValueError(f"WebP full portrait must be vertical (got {w}x{h})")
    return raw


def stage_zip_portraits(
    zf: zipfile.ZipFile,
    read_member: Any,
    player_sid: str,
    updated_at: str,
) -> dict[str, Any] | None:
    """Extract, validate, and stage optional uploader portraits from a submission ZIP."""
    if not _STEAMID_RE.fullmatch(player_sid):
        return None
    found: dict[str, tuple[str, bytes]] = {}
    for raw_name in sorted(zf.namelist()):
        norm = raw_name.replace("\\", "/")
        if norm.endswith("/"):
            continue
        m = re.fullmatch(r"portraits/(head|upper|full)\.(webp|png)", norm)
        if not m:
            continue
        crop, ext_full = m.group(1), m.group(2)
        if crop in found:
            raise ValueError(f"Duplicate portrait crop {crop!r} in ZIP bundle")
        limit = MAX_WEBP_BYTES if ext_full == "webp" else MAX_PNG_BYTES
        raw_bytes = read_member(zf, raw_name, limit)
        clean_bytes = validate_webp(raw_bytes, crop) if ext_full == "webp" else strip_and_validate_png(raw_bytes, crop)
        found[crop] = ("w" if ext_full == "webp" else "p", clean_bytes)
    if not found:
        return None
    exts = {ext for ext, _ in found.values()}
    if len(exts) != 1:
        raise ValueError(f"Mixed portrait image formats in ZIP bundle: {sorted(exts)}")
    ext = next(iter(exts))
    hasher = hashlib.sha256()
    crops_str = ""
    blobs: dict[str, bytes | None] = {"head": None, "upper": None, "full": None}
    for crop in PORTRAIT_CROPS:
        if crop in found:
            _, data = found[crop]
            blobs[crop] = data
            crops_str += CROP_CODES[crop]
            hasher.update(f"{crop}:{ext}:".encode("ascii"))
            hasher.update(data)
    return {
        "sid": player_sid,
        "portrait_id": hasher.hexdigest()[:12],
        "ext": ext,
        "crops": crops_str,
        "updated_at": updated_at or "",
        "head_bytes": blobs["head"],
        "upper_bytes": blobs["upper"],
        "full_bytes": blobs["full"],
    }


def upsert_staged_portrait(conn: sqlite3.Connection, staged: dict[str, Any] | None) -> int:
    """Upsert a staged uploader portrait if new or newer with a changed content hash. Returns 1 if changed."""
    if not staged:
        return 0
    ensure_portraits_table(conn)
    sid = str(staged["sid"])
    pid = str(staged["portrait_id"])
    updated_at = str(staged["updated_at"] or "")
    row = conn.execute(
        "SELECT portrait_id, updated_at, r2_synced FROM player_portraits WHERE sid = ?",
        (sid,),
    ).fetchone()
    if row is not None:
        old_pid, old_at, old_synced = str(row[0]), str(row[1] or ""), int(row[2] or 0)
        if old_at and updated_at and updated_at < old_at:
            return 0
        if old_pid == pid and old_synced == 1:
            return 0
        if old_pid == pid and old_synced == 0:
            return 0
    conn.execute(
        "INSERT OR REPLACE INTO player_portraits "
        "(sid, portrait_id, ext, crops, updated_at, head_bytes, upper_bytes, full_bytes, r2_synced) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)",
        (
            sid,
            pid,
            str(staged["ext"]),
            str(staged["crops"]),
            updated_at,
            sqlite3.Binary(staged["head_bytes"]) if staged["head_bytes"] is not None else None,
            sqlite3.Binary(staged["upper_bytes"]) if staged["upper_bytes"] is not None else None,
            sqlite3.Binary(staged["full_bytes"]) if staged["full_bytes"] is not None else None,
        ),
    )
    return 1


def has_pending_r2_sync(conn: sqlite3.Connection) -> bool:
    """Return True if any portrait row still awaits upload to R2."""
    if not _has_portraits_table(conn):
        return False
    return conn.execute("SELECT 1 FROM player_portraits WHERE r2_synced = 0 LIMIT 1").fetchone() is not None


def sync_pending_to_r2(client: Any, conn: sqlite3.Connection, *, dry_run: bool = False) -> dict[str, int]:
    """Upload unsynced portrait blobs to R2 `avatars/<id>/<crop>.<ext>` and clear SQLite blobs."""
    if not _has_portraits_table(conn):
        return {"synced": 0, "objects": 0}
    rows = conn.execute(
        "SELECT sid, portrait_id, ext, head_bytes, upper_bytes, full_bytes "
        "FROM player_portraits WHERE r2_synced = 0"
    ).fetchall()
    if not rows:
        return {"synced": 0, "objects": 0}
    synced = objects = 0
    for sid, pid, ext, hb, ub, fb in rows:
        full_ext = "webp" if ext == "w" else "png"
        ctype = "image/webp" if ext == "w" else "image/png"
        for code, blob in (("h", hb), ("u", ub), ("f", fb)):
            if blob is None:
                continue
            if not dry_run:
                client.put_bytes(f"avatars/{pid}/{code}.{full_ext}", bytes(blob), ctype)
            objects += 1
        if not dry_run:
            with conn:
                conn.execute(
                    "UPDATE player_portraits "
                    "SET r2_synced = 1, head_bytes = NULL, upper_bytes = NULL, full_bytes = NULL "
                    "WHERE sid = ? AND portrait_id = ?",
                    (sid, pid),
                )
        synced += 1
    return {"synced": synced, "objects": objects}


def load_blocklist_hashes(path: pathlib.Path = PORTRAIT_BLOCKLIST_PATH) -> set[str]:
    """Load optional SHA-256 SteamID64 blocklist from `data/portrait_blocklist.json`."""
    if not path.exists():
        return set()
    raw = json.loads(path.read_text(encoding="utf-8"))
    entries = raw.get("sha256", []) if isinstance(raw, dict) else raw
    if not isinstance(entries, list):
        raise ValueError(f"{path}: expected 'sha256' list")
    out: set[str] = set()
    for item in entries:
        val = str(item).strip().lower()
        if not _SHA256_HEX_RE.fullmatch(val):
            raise ValueError(f"{path}: blocklist entry must be a 64-char SHA-256 hex digest")
        out.add(val)
    return out


def encode_portrait_spec(portrait_id: str, ext: str, crops: str) -> str:
    """Encode portrait descriptor compactly ('<12hex>' for default WebP huf, else '<12hex>.<ext>:<crops>')."""
    if ext == "w" and crops == "huf":
        return portrait_id
    return f"{portrait_id}.{ext}:{crops}"


def load_sqlite_portraits(
    db_path: pathlib.Path | None, *, include_unsynced: bool = False
) -> dict[str, tuple[str, str, str]]:
    """Load `{sid: (portrait_id, ext, crops)}` from Silver SQLite (safe on older DBs without the table)."""
    if db_path is None or not pathlib.Path(db_path).is_file():
        return {}
    import corpus_db

    conn = corpus_db._open_existing_db(pathlib.Path(db_path))
    try:
        if not _has_portraits_table(conn):
            return {}
        sql = (
            "SELECT sid, portrait_id, ext, crops FROM player_portraits"
            if include_unsynced
            else "SELECT sid, portrait_id, ext, crops FROM player_portraits WHERE r2_synced = 1"
        )
        return {str(sid): (str(pid), str(ext), str(crops)) for sid, pid, ext, crops in conn.execute(sql).fetchall()}
    finally:
        conn.close()


def build_portraits_export(
    db_path: pathlib.Path | None,
    mmr_objs: list[dict[str, Any]],
    pbp_rows: list[dict[str, Any]],
    *,
    min_matches: int = MIN_PORTRAIT_MATCHES,
    blocklist_path: pathlib.Path = PORTRAIT_BLOCKLIST_PATH,
    include_unsynced: bool = False,
) -> dict[str, Any]:
    """Build compact Gold export portrait index gated by min_matches and optional blocklist."""
    stored = load_sqlite_portraits(db_path, include_unsynced=include_unsynced)
    if not stored:
        return {"base": AVATAR_BASE_URL, "mmr": [], "pbp": []}
    import blacklist as bl
    blocked = load_blocklist_hashes(blocklist_path) | bl.load_blacklist_hashes()
    qual_by_sid: dict[str, str] = {}
    mmr_out: list[list[Any]] = []
    for idx, row in enumerate(mmr_objs):
        pk = str(row.get("key") or "")
        if not pk.startswith("SID::") or int(row.get("gp") or 0) < min_matches:
            continue
        sid = pk.split("::", 1)[1]
        ent = stored.get(sid)
        if ent is None:
            continue
        if blocked and hashlib.sha256(sid.encode("utf-8")).hexdigest() in blocked:
            continue
        spec = encode_portrait_spec(*ent)
        qual_by_sid[sid] = spec
        mmr_out.append([idx, spec])
    pbp_out: list[list[Any]] = []
    for idx, row in enumerate(pbp_rows):
        pk = str(row.get("key") or "")
        if not pk.startswith("SID::"):
            continue
        spec = qual_by_sid.get(pk.split("::", 1)[1])
        if spec is not None:
            pbp_out.append([idx, spec])
    return {"base": AVATAR_BASE_URL, "mmr": mmr_out, "pbp": pbp_out}
