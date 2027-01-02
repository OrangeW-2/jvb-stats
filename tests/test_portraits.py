"""Round-trip and invariant tests for player portrait validation, SQLite/R2 sync, and 5-match gating."""

from __future__ import annotations

import hashlib
import json
import pathlib
import struct
import sys
import zipfile
import zlib

import pytest

SRC_DIR = pathlib.Path(__file__).resolve().parent.parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import corpus_db  # noqa: E402
import portraits  # noqa: E402


def _png_chunk(ctype: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)


def _make_png(w: int, h: int, *, color_type: int = 6, extra_chunks: list[tuple[bytes, bytes]] = ()) -> bytes:
    ihdr = struct.pack(">IIBBBBB", w, h, 8, color_type, 0, 0, 0)
    idat = zlib.compress(b"\x00" + b"\x00" * 4)
    parts = [b"\x89PNG\r\n\x1a\n", _png_chunk(b"IHDR", ihdr)]
    for ct, cd in extra_chunks:
        parts.append(_png_chunk(ct, cd))
    parts.append(_png_chunk(b"IDAT", idat))
    parts.append(_png_chunk(b"IEND", b""))
    return b"".join(parts)


def _make_webp_vp8x(w: int, h: int, *, flags: int = 0x10, extra: bytes = b"") -> bytes:
    vp8x_data = bytes([flags, 0, 0, 0]) + (w - 1).to_bytes(3, "little") + (h - 1).to_bytes(3, "little")
    vp8x = b"VP8X" + struct.pack("<I", len(vp8x_data)) + vp8x_data
    payload = b"WEBP" + vp8x + extra
    return b"RIFF" + struct.pack("<I", len(payload)) + payload


def _make_zip(path: pathlib.Path, sid: str, collected_at: str, extra: dict[str, bytes]) -> pathlib.Path:
    man = {
        "collector_version": "1.2",
        "collected_at_utc": collected_at,
        "player_name": "OrangeW",
        "player_sid": sid,
        "counts": {"profiles_saved": 1, "save_backups_saved": 0, "vbr_online_saved": 0},
    }
    prof = {
        "profiles": [{
            "name": "OrangeW",
            "match_history": [{
                "online": True, "ts": 1750000000, "mode": "4v4", "stage": "gym",
                "my_name": "OrangeW", "home_sets": 2, "away_sets": 0, "won": True,
                "set_scores": [[21, 15], [21, 17]],
                "players": [{"name": "OrangeW", "sid": sid, "side": 1, "pts": 8}],
            }],
        }]
    }
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(man))
        zf.writestr("data/profiles.json", json.dumps(prof))
        for k, v in extra.items():
            zf.writestr(k, v)
    return path


def test_png_strips_jvlook_and_validates_dims() -> None:
    raw = _make_png(512, 512, extra_chunks=[(b"tEXt", b"jvlook\x00JV2:SECRET_SKIN_CODE")])
    clean = portraits.strip_and_validate_png(raw, "head")
    assert b"jvlook" not in clean
    assert b"SECRET_SKIN_CODE" not in clean
    assert clean.startswith(b"\x89PNG\r\n\x1a\n")

    with pytest.raises(ValueError, match="dimensions"):
        portraits.strip_and_validate_png(_make_png(100, 100), "head")
    with pytest.raises(ValueError, match="alpha"):
        portraits.strip_and_validate_png(_make_png(512, 512, color_type=2), "head")


def test_webp_validates_dims_and_rejects_exif() -> None:
    ok_h = _make_webp_vp8x(128, 128)
    assert portraits.validate_webp(ok_h, "head") == ok_h
    ok_f = _make_webp_vp8x(200, 258)
    assert portraits.validate_webp(ok_f, "full") == ok_f

    with pytest.raises(ValueError, match="square"):
        portraits.validate_webp(_make_webp_vp8x(128, 140), "head")
    with pytest.raises(ValueError, match="vertical"):
        portraits.validate_webp(_make_webp_vp8x(200, 180), "full")
    with pytest.raises(ValueError, match="EXIF"):
        portraits.validate_webp(_make_webp_vp8x(128, 128, flags=0x18), "head")


def test_portrait_ingest_r2_sync_update_match_floor_and_blocklist(tmp_path: pathlib.Path) -> None:
    sid = "76561198012345678"
    db_path = tmp_path / "jvb.sqlite"
    conn = corpus_db.init_db(db_path)

    z1 = _make_zip(tmp_path / "u1.zip", sid, "2026-12-30T10:00:00Z", {
        "portraits/head.webp": _make_webp_vp8x(128, 128),
        "portraits/upper.webp": _make_webp_vp8x(192, 192),
        "portraits/full.webp": _make_webp_vp8x(200, 258),
    })
    res1 = corpus_db.ingest_bundle(conn, z1)
    assert res1["portraits_updated"] == 1
    assert portraits.has_pending_r2_sync(conn) is True

    uploaded: dict[str, tuple[bytes, str]] = {}

    class FakeR2:
        def put_bytes(self, key: str, data: bytes, content_type: str = "") -> None:
            uploaded[key] = (data, content_type)

    sync1 = portraits.sync_pending_to_r2(FakeR2(), conn)
    assert sync1 == {"synced": 1, "objects": 3}
    assert portraits.has_pending_r2_sync(conn) is False
    # Blobs cleared from SQLite after sync.
    row = conn.execute("SELECT portrait_id, head_bytes, upper_bytes, full_bytes, r2_synced FROM player_portraits WHERE sid = ?", (sid,)).fetchone()
    assert row is not None and row[1:] == (None, None, None, 1)
    pid1 = str(row[0])
    assert f"avatars/{pid1}/h.webp" in uploaded
    assert f"avatars/{pid1}/u.webp" in uploaded
    assert f"avatars/{pid1}/f.webp" in uploaded

    # Newer upload with a different skin replaces portrait_id.
    z2 = _make_zip(tmp_path / "u2.zip", sid, "2026-12-31T10:00:00Z", {
        "portraits/head.webp": _make_webp_vp8x(120, 120),
        "portraits/upper.webp": _make_webp_vp8x(180, 180),
        "portraits/full.webp": _make_webp_vp8x(190, 245),
    })
    res2 = corpus_db.ingest_bundle(conn, z2)
    assert res2["portraits_updated"] == 1
    sync2 = portraits.sync_pending_to_r2(FakeR2(), conn)
    assert sync2 == {"synced": 1, "objects": 3}
    pid2 = str(conn.execute("SELECT portrait_id FROM player_portraits WHERE sid = ?", (sid,)).fetchone()[0])
    assert pid2 != pid1
    conn.close()

    # Match floor of 5 gates export cleanly.
    mmr_under = [{"key": f"SID::{sid}", "gp": 4}]
    pbp_rows = [{"key": f"SID::{sid}"}]
    exp_under = portraits.build_portraits_export(db_path, mmr_under, pbp_rows, blocklist_path=tmp_path / "none.json")
    assert exp_under["mmr"] == [] and exp_under["pbp"] == []

    mmr_ok = [{"key": f"SID::{sid}", "gp": 5}]
    exp_ok = portraits.build_portraits_export(db_path, mmr_ok, pbp_rows, blocklist_path=tmp_path / "none.json")
    assert exp_ok["mmr"] == [[0, pid2]]
    assert exp_ok["pbp"] == [[0, pid2]]

    # Blocklist hides blocked SID immediately.
    bl = tmp_path / "block.json"
    bl.write_text(json.dumps({"sha256": [hashlib.sha256(sid.encode("utf-8")).hexdigest()]}), encoding="utf-8")
    exp_bl = portraits.build_portraits_export(db_path, mmr_ok, pbp_rows, blocklist_path=bl)
    assert exp_bl["mmr"] == [] and exp_bl["pbp"] == []
