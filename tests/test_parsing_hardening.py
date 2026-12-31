"""Hardening tests for sanitize, vbr_reader, ingest, pbp_ingest, and extra_metrics."""

from __future__ import annotations

import datetime as dt
import gzip
import io
import json
import pathlib
import struct
import sys
import unittest.mock
import zipfile
import zlib

import pytest

SRC_DIR = pathlib.Path(__file__).resolve().parent.parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import extra_metrics  # noqa: E402
import ingest  # noqa: E402
import pbp_ingest  # noqa: E402
import sanitize  # noqa: E402
import vbr_reader  # noqa: E402


# ---------------------------------------------------------------------------
# Helpers to build synthetic Godot Variant / VBRP / GCPF payloads
# ---------------------------------------------------------------------------

def _pack_str(s: str) -> bytes:
    raw = s.encode("utf-8")
    pad = (-len(raw)) & 3
    return struct.pack("<I", len(raw)) + raw + (b"\x00" * pad)


def _encode_variant_body(val: object) -> bytes:
    if val is None:
        return struct.pack("<I", 0)
    if isinstance(val, bool):
        return struct.pack("<II", 1, int(val))
    if isinstance(val, int):
        if -(1 << 31) <= val < (1 << 31):
            return struct.pack("<Ii", 2, val)
        return struct.pack("<Iq", 2 | (1 << 16), val)
    if isinstance(val, float):
        return struct.pack("<Id", 3 | (1 << 16), val)
    if isinstance(val, str):
        return struct.pack("<I", 4) + _pack_str(val)
    if isinstance(val, list):
        parts = [struct.pack("<II", 28, len(val))]
        for item in val:
            parts.append(_encode_variant_body(item))
        return b"".join(parts)
    if isinstance(val, dict):
        parts = [struct.pack("<II", 27, len(val))]
        for k, v in val.items():
            parts.append(_encode_variant_body(k))
            parts.append(_encode_variant_body(v))
        return b"".join(parts)
    raise TypeError(f"Unsupported test Variant type: {type(val)}")


def _encode_var_block(val: object) -> bytes:
    body = _encode_variant_body(val)
    return struct.pack("<I", len(body)) + body


def _gzip_bytes(raw: bytes) -> bytes:
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as gf:
        gf.write(raw)
    return buf.getvalue()


def _build_gcpf(payload: bytes, bsize: int = 4096, poison_last_block: bool = False) -> bytes:
    total = len(payload)
    blocks = [payload[i : i + bsize] for i in range(0, total, bsize)] or [b""]
    if total % bsize == 0:
        blocks.append(b"")
    comp_blocks = [_gzip_bytes(b) if b else b"" for b in blocks]
    if poison_last_block:
        # Make final block invalid gzip to verify target early-break stops before reading it
        comp_blocks[-1] = b"NOT_GZIP"
    hdr = b"GCPF" + struct.pack("<III", 3, bsize, total)
    table = struct.pack(f"<{len(comp_blocks)}I", *(len(c) for c in comp_blocks))
    return hdr + table + b"".join(comp_blocks)


def _build_vbr_bytes(meta: dict, slots: list, events: list, bsize: int = 4096) -> bytes:
    # Include trailing frame-data padding so target hits before the final GCPF block.
    payload = (
        b"VBRP"
        + struct.pack("<I", 1)
        + _encode_var_block(meta)
        + _encode_var_block(slots)
        + _encode_var_block(events)
        + (b"\x00" * (bsize * 2))
    )
    return _build_gcpf(payload, bsize=bsize, poison_last_block=True)


# ---------------------------------------------------------------------------
# vbr_reader hardening tests
# ---------------------------------------------------------------------------

def test_vbr_roundtrip_and_early_target_break() -> None:
    meta = {"online": True, "home_sets": 2, "away_sets": 0, "team_size": 4, "match_seed": 12345}
    slots = [
        {"side": 1, "name": "Alice", "is_bot": False},
        {"side": -1, "name": "Bob", "is_bot": False},
    ]
    events = [
        {"t": 1.5, "k": "sfx", "d": {"n": "spike"}},
        {"t": 5.0, "k": "point", "d": {"set": 1, "h": 1, "a": 0, "w": 1}},
        {"t": 6.0, "k": "seat", "d": {"s": 0, "bot": False, "name": "Alice"}},
    ]
    raw = _build_vbr_bytes(meta, slots, events, bsize=64)
    got_meta, got_slots, got_events = vbr_reader.read_vbr_meta_slots_events(raw)
    assert got_meta == meta
    assert got_slots == slots
    assert got_events == events

    _, _, filtered = vbr_reader.read_vbr_meta_slots_events(raw, keep_event_kinds={"point", "seat"})
    assert len(filtered) == 2
    assert {e["k"] for e in filtered} == {"point", "seat"}


def test_vbr_rejects_zero_bsize() -> None:
    bad = b"GCPF" + struct.pack("<III", 3, 0, 100)
    with pytest.raises(ValueError, match="block size"):
        vbr_reader.read_vbr_meta_slots_events(bad)


def test_vbr_rejects_huge_bc_and_truncated_stream() -> None:
    # Claim total=400MB, bsize=1 => bc > MAX_VBR_BLOCKS
    huge_bc = b"GCPF" + struct.pack("<III", 3, 1, 400_000_000)
    with pytest.raises(ValueError):
        vbr_reader.read_vbr_meta_slots_events(huge_bc)

    # Small bc that still exceeds remaining stream bytes
    trunc_tbl = b"GCPF" + struct.pack("<III", 3, 1, 50) + b"\x00" * 16
    with pytest.raises(ValueError):
        vbr_reader.read_vbr_meta_slots_events(trunc_tbl)


def test_vbr_rejects_gzip_bomb_over_32mb() -> None:
    bomb_uncomp = b"A" * (vbr_reader.MAX_VBR_DECOMP_BYTES + 4096)
    comp = zlib.compress(bomb_uncomp, level=9, wbits=16 + zlib.MAX_WBITS)
    hdr = b"GCPF" + struct.pack("<III", 3, len(bomb_uncomp), len(bomb_uncomp))
    table = struct.pack("<II", len(comp), 0)
    with pytest.raises(ValueError, match="exceeds"):
        vbr_reader.read_vbr_meta_slots_events(hdr + table + comp)


def test_vbr_rejects_deep_nesting_over_64() -> None:
    # 70 nested arrays exceeds MAX_DEPTH = 64
    depth = 70
    nested = b"".join(struct.pack("<II", 28, 1) for _ in range(depth)) + struct.pack("<I", 0)
    r = vbr_reader.GodotVarReader(struct.pack("<I", len(nested)) + nested)
    with pytest.raises(ValueError, match="depth"):
        r.read_var()

    r_skip = vbr_reader.GodotVarReader(nested)
    with pytest.raises(ValueError, match="depth"):
        r_skip.skip_val()


def test_vbr_rejects_truncated_lengths_and_unhashable_dict_key() -> None:
    # Truncated string length
    bad_str = struct.pack("<III", 4, 1000, 0)
    with pytest.raises(ValueError):
        vbr_reader.GodotVarReader(bad_str)._read_val()

    # Truncated array count
    bad_arr = struct.pack("<II", 28, 1000)
    with pytest.raises(ValueError):
        vbr_reader.GodotVarReader(bad_arr)._read_val()

    # Truncated dict count
    bad_dict = struct.pack("<II", 27, 1000)
    with pytest.raises(ValueError):
        vbr_reader.GodotVarReader(bad_dict)._read_val()

    # Unhashable dict key: { [1]: 2 }
    list_key = _encode_variant_body([1])
    int_val = _encode_variant_body(2)
    bad_map = struct.pack("<II", 27, 1) + list_key + int_val
    with pytest.raises(ValueError, match="Unhashable"):
        vbr_reader.GodotVarReader(bad_map)._read_val()


# ---------------------------------------------------------------------------
# sanitize.py tests
# ---------------------------------------------------------------------------

def test_sanitize_allowlist_and_forbidden_keys() -> None:
    raw = {
        "version": 1,
        "active": 0,
        "ui_prefs": {"scale": 1.0},
        "profiles": [
            {
                "name": "OrangeW",
                "uid": "76561198000000000",
                "settings": {"vol": 0.5},
                "match_history": [
                    {
                        "match_token": "tok_1",
                        "rseed": 999,
                        "lobby_id": "109775240000000000",
                        "ip": "192.0.2.1",
                        "chat": ["gg"],
                        "ts": 1700000000,
                        "rk": {"from": "Pro 1", "to": "All-Star 3", "d": 1, "secret": 1},
                        "players": [
                            {"name": "OrangeW", "sid": "76561198000000000", "side": 1, "pts": 10, "cfg": {"x": 1}},
                        ],
                    }
                ],
            }
        ],
    }
    cleaned = sanitize.scrub_profile_blob(raw)
    sanitize.assert_no_forbidden_keys(cleaned)
    m = cleaned["profiles"][0]["match_history"][0]
    assert m["match_token"] == "tok_1"
    assert m["rseed"] == 999
    assert "lobby_id" not in m
    assert "ip" not in m
    assert "chat" not in m
    assert m["rk"] == {"from": "Pro 1", "to": "All-Star 3", "d": 1}
    assert m["players"][0] == {"name": "OrangeW", "sid": "76561198000000000", "side": 1, "pts": 10}
    assert "ui_prefs" not in cleaned
    assert "settings" not in cleaned["profiles"][0]


def test_sanitize_strict_json_rejects_non_finite() -> None:
    for bad in (b'{"x": NaN}', '{"x": Infinity}', '{"x": -Infinity}'):
        with pytest.raises(ValueError, match="Non-finite"):
            sanitize.loads_strict_json(bad)


def test_sanitize_timestamp_bounds() -> None:
    now = 1750000000.0
    assert sanitize.validate_timestamp(1700000000, now_ts=now) == 1700000000.0
    assert sanitize.validate_timestamp(0, now_ts=now, allow_zero=True) == 0.0
    with pytest.raises(ValueError):
        sanitize.validate_timestamp(0, now_ts=now, allow_zero=False)
    with pytest.raises(ValueError):
        sanitize.validate_timestamp(sanitize.MIN_VALID_TS - 1, now_ts=now)
    with pytest.raises(ValueError):
        sanitize.validate_timestamp(now + sanitize.MAX_FUTURE_SKEW_SEC + 10, now_ts=now)
    with pytest.raises(ValueError):
        sanitize.validate_timestamp(True, now_ts=now)
    with pytest.raises(ValueError):
        sanitize.validate_timestamp(float("nan"), now_ts=now)

    assert sanitize.validate_iso_utc("2025-05-01T12:00:00Z", now_ts=now) == "2025-05-01T12:00:00Z"
    with pytest.raises(ValueError):
        sanitize.validate_iso_utc("2019-12-31T23:59:59Z", now_ts=now)
    with pytest.raises(ValueError):
        sanitize.validate_iso_utc("2030-01-01T00:00:00Z", now_ts=now)


def test_sanitize_rank_validation() -> None:
    assert sanitize.validate_rank_int(None) is None
    assert sanitize.validate_rank_int(0) == 0
    assert sanitize.validate_rank_int(18) == 18
    assert sanitize.validate_rank_label("unranked") == -1
    assert sanitize.validate_rank_label("Novice 3") == 0
    assert sanitize.validate_rank_label("All-Star 1") == 17
    assert sanitize.validate_rank_label("National") == 18

    for bad_int in (True, False, "5", 1.5, -2, 19, float("nan")):
        with pytest.raises(ValueError):
            sanitize.validate_rank_int(bad_int)
    for bad_lbl in ("Grandmaster 1", "Pro 4", 123):
        with pytest.raises(ValueError):
            sanitize.validate_rank_label(bad_lbl)

    sanitize.validate_match_ranks({"rk": {"from": "Pro 2", "to": "Pro 1"}, "players": [{"rk": 13}]})
    with pytest.raises(ValueError):
        sanitize.validate_match_ranks({"rk": {"to": "BadTier 1"}})
    with pytest.raises(ValueError):
        sanitize.validate_match_ranks({"players": [{"rk": 99}]})


def test_sanitize_iterative_deep_nesting_no_recursion_error() -> None:
    depth = 2500
    root: dict = {"chat": "secret", "ok": 1}
    cur = root
    for _ in range(depth):
        nxt: dict = {"cfg": True}
        cur["child"] = nxt
        cur = nxt
    cur["leaf"] = "keep"

    with pytest.raises(ValueError, match="Forbidden unscrubbed key"):
        sanitize.assert_no_forbidden_keys(root)

    cleaned = sanitize.strip_forbidden_keys(root)
    sanitize.assert_no_forbidden_keys(cleaned)
    node = cleaned
    for _ in range(depth):
        assert "cfg" not in node
        node = node["child"]
    assert node["leaf"] == "keep"


def test_sanitize_richness_and_rally_rank() -> None:
    m = {"set_scores": [[21, 15]], "players": [{"sid": "765", "pts": 12}, {"sid": "0", "pts": 3}]}
    assert sanitize.raw_match_richness(m) == (1, 2, 1, 15)
    assert sanitize.rally_session_rank("archive", 10) > sanitize.rally_session_rank("vbr", 100)
    assert sanitize.rally_session_rank("vbr", 0) == (-1, 0)


def test_vbr_coord_allowlist_preserves_vec3_and_drops_non_coords() -> None:
    import corpus_db  # noqa: PLC0415

    assert {"frames", "pose_frames", "poses"}.issubset(sanitize.FORBIDDEN_KEYS)
    assert sanitize.sanitize_vec3([1.123456, 2, -3.5]) == [1.1235, 2.0, -3.5]
    assert sanitize.sanitize_vec3([1, 2, 3, 4]) is None
    assert sanitize.sanitize_vec3([True, 2, 3]) is None
    with pytest.raises(ValueError, match="Non-finite"):
        sanitize.sanitize_vec3([float("nan"), 0.0, 0.0])

    assert corpus_db._scrub_vbr_event(
        {"t": 5.0, "k": "burst", "d": {"s": 2.0, "p": [1, 2, 3], "d": [0.5, 14.5, -2.5], "w": 0.1, "slot": 4}}
    ) == {"t": 5.0, "k": "burst", "d": {"s": 2.0, "p": [1.0, 2.0, 3.0], "d": [0.5, 14.5, -2.5], "vy": 14.5, "vz": -2.5, "slot": 4}}
    assert corpus_db._scrub_vbr_event(
        {"t": 5.0, "k": "burst", "d": {"s": 1.2, "vy": 9.1, "vz": -1.2}}
    ) == {"t": 5.0, "k": "burst", "d": {"s": 1.2, "vy": 9.1, "vz": -1.2}}
    assert corpus_db._scrub_vbr_event(
        {"t": 5.5, "k": "bigspike", "d": {"p": [1, 2, 3], "d": [4, 5, 6], "c": [1, 1, 1, 1], "t": 3}}
    ) == {"t": 5.5, "k": "bigspike", "d": {"p": [1.0, 2.0, 3.0], "d": [4.0, 5.0, 6.0], "t": 3}}
    assert corpus_db._scrub_vbr_event(
        {"t": 5.6, "k": "fx_impact", "d": {"p": [0, 4, -1], "a": [2, -3, 12], "s": 2.0, "hv": True, "c": [1, 0, 0, 1]}}
    ) == {"t": 5.6, "k": "fx_impact", "d": {"p": [0.0, 4.0, -1.0], "a": [2.0, -3.0, 12.0], "hv": True}}
    assert corpus_db._scrub_vbr_event(
        {"t": 5.7, "k": "combo_burst", "d": {"p": list(range(26)), "d": [7, 8, 9], "t": 2}}
    ) == {"t": 5.7, "k": "combo_burst", "d": {"d": [7.0, 8.0, 9.0], "t": 2}}
    assert corpus_db._scrub_vbr_event(
        {"t": 5.75, "k": "gust", "d": {"p": [1, 0.06, -2], "h": 1.25, "x": 9}}
    ) == {"t": 5.75, "k": "gust", "d": {"p": [1.0, 0.06, -2.0], "h": 1.25}}
    assert corpus_db._scrub_vbr_event(
        {"t": 5.76, "k": "fsquash", "d": {"s": 18.5, "p": [1, 2, 3]}}
    ) == {"t": 5.76, "k": "fsquash", "d": {"s": 18.5}}
    assert corpus_db._scrub_vbr_event(
        {"t": 5.77, "k": "crack", "d": {"p": [-5.5, 4.25, 0.125], "c": [1, 1, 1, 1]}}
    ) == {"t": 5.77, "k": "crack", "d": {"p": [-5.5, 4.25, 0.125]}}
    assert corpus_db._scrub_vbr_event({"t": 5.8, "k": "shock", "d": {"a": 0.85}}) == {"t": 5.8, "k": "shock"}
    assert corpus_db._scrub_vbr_event({"t": 5.9, "k": "bigspike"}) == {"t": 5.9, "k": "bigspike"}

    snaps = sanitize.sanitize_snaps([[1.2345, "c", 1.111, 2.222, 3.333, 0, None, -5.5, 8.254, [[0, 0.512, 1.2, 2.5, 31, 63]]]])
    assert snaps == [[1.234, "c", 1.11, 2.22, 3.33, 0.0, None, -5.5, 8.25, [[0, 0.51, 1.2, 2.5, 31, 63]]]]
    snaps_v5 = sanitize.sanitize_snaps([[1.2345, "c", 1.111, 2.222, 3.333, 0, None, -5.5, 8.254, [[0, 0.512, 1.2, 2.5, 31, 63, -7.404, 13.196]]]])
    assert snaps_v5 == [[1.234, "c", 1.11, 2.22, 3.33, 0.0, None, -5.5, 8.25, [[0, 0.51, 1.2, 2.5, 31, 63, -7.4, 13.2]]]]
    for bad in (
        [[1.0, "x", 0, 0, 0, 0, 0, 0, 0, []]],
        [[1.0, "c", 0, 0, 0, 0, 0, 0, 0, [[0, 0, 0, 0, 32, 0]]]],
        [[1.0, "c", 0, 0, 0, 0, 0, 0, 0, [[0, 0, 0, 0, 0, 64]]]],
        [[1.0, "c", 0, 0, 0, 0, 0, 0, 0, [[0, 0, 0, 0, 0, 60, 1.0]]]],
        [[1.0, "c", 0, 0, 0, 0, 0, 0, 0, [[0, 0, 0, 0, 0, 60, float("nan"), 1.0]]]],
        [[1.0, "c", float("nan"), 0, 0, 0, 0, 0, 0, []]],
    ):
        with pytest.raises(ValueError):
            sanitize.sanitize_snaps(bad)
    assert sanitize.vbr_richness_tuple([{"k": "burst", "d": {"p": [1, 2, 3]}}], {"blk_attr": 1}, snaps) == (1, 1, 1, 1)
    assert sanitize.vbr_richness_tuple([{"k": "burst", "d": {"p": [1, 2, 3]}}], {"blk_attr": 1, "snap_ver": 3}, snaps) == (1, 1, 3, 1)
    assert sanitize.vbr_richness_tuple([{"k": "burst", "d": {"p": [1, 2, 3]}}], {"blk_attr": 1}, snaps_v5) == (1, 1, 5, 1)

    # Verify decomp 60 Hz semi-implicit Euler parity + jump-dust floor_p guard
    import vbr_spatial
    lx, lz, tf = vbr_spatial.predict_landing_xz(0.0, 4.0, -1.0, 6.0, -4.0, 20.0, kind="attack")
    y_sim, vy_sim, x_sim, z_sim = 4.0, -4.0, 0.0, -1.0
    dt = 1.0 / 60.0
    for step in range(1, 200):
        vy_sim -= 11.0 * dt; x_sim += 6.0 * dt; y_sim += vy_sim * dt; z_sim += 20.0 * dt
        if y_sim <= 0.26:
            u = max(0.0, min(dt, (0.26 - y_sim) / (-vy_sim)))
            assert abs(lx - (x_sim - 6.0 * u)) < 0.005 and abs(lz - (z_sim - 20.0 * u)) < 0.015
            break
    # Jump dust (y=0.0) after ball gust (y=0.06) must NOT overwrite cur_floor
    rr = vbr_spatial.compact_replay_rallies(
        {"online": True, "team_size": 4, "half_w": 7.0, "half_l": 12.8},
        [{"name": "A", "side": 1}],
        [
            {"t": 1.0, "k": "combo", "d": {"s": 0, "n": 1, "f": False}},
            {"t": 1.4, "k": "gust", "d": {"p": [3.5, 0.06, 8.2]}},
            {"t": 1.45, "k": "gust", "d": {"p": [1.0, 0.0, -2.0]}},
            {"t": 1.6, "k": "point", "d": {"set": 1, "w": 1}},
        ],
        None,
        1,
    )
    assert rr["rs"][0][2] == [3.5, 0.06, 8.2]


# ---------------------------------------------------------------------------
# pbp_ingest, extra_metrics, and ingest resilience tests
# ---------------------------------------------------------------------------

def test_pbp_ingest_atomic_write_and_failure_preserves_existing(tmp_path: pathlib.Path) -> None:
    archive = tmp_path / "pbp_archive.json.gz"
    rallies = [
        {
            "rally_id": "s1#1",
            "session": "s1",
            "seed": 42,
            "ts": 1700000000.0,
            "mode": "4v4",
            "team_pos": ["SID::1"],
            "team_neg": ["SID::2"],
            "winner_side": 1,
            "reason": "spike",
            "src": "archive",
            "contacts": [],
        }
    ]
    pbp_ingest._write_json_gz_atomic(archive, {"rallies": rallies})
    assert list(tmp_path.iterdir()) == [archive]
    with gzip.open(archive, "rt", encoding="utf-8") as gf:
        assert json.load(gf) == {"rallies": rallies}

    orig_bytes = archive.read_bytes()
    with unittest.mock.patch.object(pathlib.Path, "replace", side_effect=OSError("disk full")):
        with pytest.raises(OSError, match="disk full"):
            pbp_ingest._write_json_gz_atomic(archive, {"rallies": []})
    assert archive.read_bytes() == orig_bytes
    assert list(tmp_path.iterdir()) == [archive]


def test_extra_metrics_corrupt_zip_resilience(tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]) -> None:
    corrupt_zip = tmp_path / "aaa_corrupt.zip"
    corrupt_zip.write_bytes(b"not a zip file")

    good_zip = tmp_path / "bbb_valid.zip"
    with zipfile.ZipFile(good_zip, "w") as zf:
        zf.writestr(
            "manifest.json",
            json.dumps({
                "player_name": "OrangeW",
                "player_sid": "76561198000000000",
                "collected_at_utc": "2025-05-01T12:00:00Z",
            }),
        )

    uploads = extra_metrics.extract_recent_uploads(tmp_path)
    assert len(uploads) == 1
    assert uploads[0]["name"] == "OrangeW"
    assert "WARN:" in capsys.readouterr().err


def test_ingest_utc_zip_vbr_and_malformed_json_skip(tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Build a ZIP containing one valid .vbr and verify UTC timestamp conversion
    meta = {"online": True, "home_sets": 2, "away_sets": 0, "team_size": 4, "match_seed": 777}
    slots = [
        {"side": 1, "name": "Alice", "is_bot": False},
        {"side": -1, "name": "Bob", "is_bot": False},
    ]
    events = [
        {"t": 2.0, "k": "point", "d": {"set": 1, "h": 1, "a": 0, "w": 1}},
        {"t": 40.0, "k": "point", "d": {"set": 2, "h": 21, "a": 10, "w": -1}},
    ]
    vbr_raw = _build_vbr_bytes(meta, slots, events)

    zp = tmp_path / "sub.zip"
    zdt = (2025, 5, 1, 12, 30, 0)
    with zipfile.ZipFile(zp, "w") as zf:
        zi = zipfile.ZipInfo("replays/match.vbr", date_time=zdt)
        zf.writestr(zi, vbr_raw)
        zf.writestr("data/profiles.json", json.dumps({
            "profiles": [{
                "match_history": [
                    {"online": True, "ts": "bad_ts", "players": []},
                    {
                        "online": True,
                        "ts": 1700000000,
                        "mode": "4v4",
                        "home_sets": 2,
                        "away_sets": 0,
                        "my_name": "Alice",
                        "my_sets": 2,
                        "their_sets": 0,
                        "set_scores": [["bad", 0]],
                        "players": [{"name": "Alice", "sid": "76561198000000001", "side": 1, "pts": 5}],
                    },
                ]
            }]
        }))

    blobs = ingest.discover_profile_blobs(None, tmp_path, include_local=False)
    sid_lat, _, nm_sid = ingest.build_identity_maps(blobs)
    box = ingest.extract_box_matches(blobs, sid_lat, nm_sid)
    assert box["matches"] == []
    assert box["skipped"].get("malformed", 0) >= 1

    recs, _ = ingest.load_vbr_matches(None, tmp_path, include_local=False, sid_latest_name=sid_lat, name_to_sid=nm_sid)
    assert len(recs) == 1
    expected_utc_ts = dt.datetime(*zdt, tzinfo=dt.timezone.utc).timestamp()
    assert recs[0].ts == expected_utc_ts
    assert "WARN:" in capsys.readouterr().err


def test_ingest_preserves_high_trust_conflict_assertion() -> None:
    m1 = ingest.MatchRecord(
        source="profiles", source_id="p1", ts=1700000000.0, mode="4v4", stage="beach",
        team_a=["SID::1"], team_b=["SID::2"], winner="A", sets_a=2, sets_b=0,
    )
    m2 = ingest.MatchRecord(
        source="vbr", source_id="v1", ts=1700000000.0, mode="4v4", stage="beach",
        team_a=["SID::1"], team_b=["SID::2"], winner="B", sets_a=0, sets_b=2,
        vbr_rank=(3, 100),
    )
    with pytest.raises(AssertionError, match="Winner mismatch"):
        ingest.verify_and_deduplicate([m1], [m2], [])


def _mk_slot(name: str, side: int, is_bot: bool = False) -> dict:
    return {"name": name, "side": side, "is_bot": is_bot}


def test_vbr_pbp_pruned_reconciliation_and_disambiguation() -> None:
    import vbr_pbp
    import vbr_spatial

    sid_lat = {
        "1": "pNg", "2": "OrangeW", "3": "ItsEskaint", "4": "Buck",
        "5": "Dost", "6": "nacht", "7": "Mahiro", "8": "Laeisz",
        "9": "KnownOther", "10": "RealGlorp", "17": "Sky", "18": "Sky",
    }
    nm_sid = {"pNg": "1", "OrangeW": "2", "ItsEskaint": "3", "Buck": "4", "Dost": "5", "nacht": "6", "Mahiro": "7", "Laeisz": "8", "KnownOther": "9"}
    ts = 1798326074.0

    # 1. Pruned odd-set (2-1) human->human replacement: ItsEskaint -> Buck
    meta_1 = {"online": True, "home_sets": 2, "away_sets": 1, "team_size": 4, "match_seed": 1001, "duration": 1158.6, "stage": "tutorial"}
    slots_1 = [_mk_slot("pNg", 1), _mk_slot("OrangeW", 1), _mk_slot("ItsEskaint", 1), _mk_slot("Dost", -1), _mk_slot("nacht", -1)]
    evs_1 = [
        {"t": 725.0, "k": "fx_impact", "d": {"hv": True}},
        {"t": 725.0, "k": "combo", "d": {"s": 2, "n": 1, "f": False}},
        {"t": 730.0, "k": "point", "d": {"w": 1, "h": 5, "a": 3, "set": 2, "r": ""}},
        {"t": 750.0, "k": "combo", "d": {"s": 2, "n": 1, "f": False}},
        {"t": 755.0, "k": "point", "d": {"w": 1, "h": 25, "a": 14, "set": 3, "r": ""}},
    ]
    pm_1 = ingest.MatchRecord(
        source="profiles", source_id="pm1", ts=ts + 4.0, mode="4v4", stage="tutorial",
        team_a=["SID::1", "SID::2", "SID::4"], team_b=["SID::5", "SID::6"], winner="A", sets_a=2, sets_b=1,
    )
    rs1, _ = vbr_pbp.reconstruct_with_stats("dup.vbr", ts, meta_1, slots_1, evs_1, sid_lat, nm_sid, prof_recs=[pm_1])
    assert len(rs1) == 2
    assert all("SID::4" in r["team_pos"] + r["team_neg"] and "SID::3" not in r["team_pos"] + r["team_neg"] for r in rs1)
    assert all(c["key"] == "SID::4" for r in rs1 for c in r["contacts"])

    # 2. Pruned even-set (0-2, last_w=1, last_set=2): recovers initial CPU slots (vbr_win_side parity regression)
    meta_2 = {"online": True, "home_sets": 0, "away_sets": 2, "team_size": 4, "match_seed": 1002, "duration": 1124.0, "stage": "tutorial"}
    slots_2 = [_mk_slot("pNg", 1), _mk_slot("OrangeW", 1), _mk_slot("London (CPU)", 1, True), _mk_slot("Dost", -1), _mk_slot("Jeremy (CPU)", -1, True)]
    evs_2 = [
        {"t": 140.0, "k": "fx_impact", "d": {"hv": True}},
        {"t": 140.0, "k": "combo", "d": {"s": 2, "n": 1, "f": False}},
        {"t": 145.0, "k": "point", "d": {"w": 1, "h": 21, "a": 19, "set": 2, "r": ""}},
    ]
    pm_2 = ingest.MatchRecord(
        source="profiles", source_id="pm2", ts=ts + 2.0, mode="4v4", stage="tutorial",
        team_a=["SID::1", "SID::2", "SID::7"], team_b=["SID::5", "SID::8"], winner="A", sets_a=2, sets_b=0,
    )
    rs2, _ = vbr_pbp.reconstruct_with_stats("even.vbr", ts, meta_2, slots_2, evs_2, sid_lat, nm_sid, prof_recs=[pm_2])
    assert len(rs2) == 1
    assert "SID::7" in rs2[0]["team_neg"] and "SID::8" in rs2[0]["team_pos"]
    assert ingest.CPU_KEY not in rs2[0]["team_pos"] + rs2[0]["team_neg"]

    # 3. Pruned departing '<name> (CPU)' recovers joiner before departure with prof_recs=None
    evs_3 = [
        {"t": 140.0, "k": "fx_impact", "d": {"hv": True}},
        {"t": 140.0, "k": "combo", "d": {"s": 2, "n": 1, "f": False}},
        {"t": 145.0, "k": "point", "d": {"w": 1, "h": 10, "a": 8, "set": 2, "r": ""}},
        {"t": 150.0, "k": "seat", "d": {"s": 2, "bot": True, "name": "Buck (CPU)"}},
        {"t": 155.0, "k": "combo", "d": {"s": 0, "n": 1, "f": False}},
        {"t": 160.0, "k": "point", "d": {"w": 1, "h": 25, "a": 18, "set": 2, "r": ""}},
    ]
    rs3, _ = vbr_pbp.reconstruct_with_stats("dep.vbr", ts, meta_2, slots_2, evs_3, sid_lat, nm_sid, prof_recs=None)
    assert len(rs3) == 2
    assert rs3[0]["contacts"][0]["key"] == "SID::4"
    assert ingest.CPU_KEY in rs3[1]["team_neg"]

    # 4. Pruned 2 stale slots on same side: recover when ordered, leave untouched when shuffled
    slots_4 = [_mk_slot("pNg", 1), _mk_slot("ItsEskaint", 1), _mk_slot("London (CPU)", 1, True), _mk_slot("Dost", -1)]
    evs_4 = [
        {"t": 140.0, "k": "fx_impact", "d": {"hv": True}},
        {"t": 140.0, "k": "combo", "d": {"s": 1, "n": 1, "f": False}},
        {"t": 145.0, "k": "point", "d": {"w": 1, "h": 25, "a": 10, "set": 3, "r": ""}},
    ]
    pm_4_ok = ingest.MatchRecord(
        source="profiles", source_id="pm4a", ts=ts, mode="4v4", stage="tutorial",
        team_a=["SID::1", "SID::4", "SID::7"], team_b=["SID::5"], winner="A", sets_a=2, sets_b=1,
    )
    rs4_ok, _ = vbr_pbp.reconstruct_with_stats("ord.vbr", ts, meta_1, slots_4, evs_4, sid_lat, nm_sid, prof_recs=[pm_4_ok])
    assert rs4_ok[0]["team_pos"] == ["SID::1", "SID::4", "SID::7"]

    slots_4_shuf = [_mk_slot("ItsEskaint", 1), _mk_slot("pNg", 1), _mk_slot("London (CPU)", 1, True), _mk_slot("Dost", -1)]
    rs4_shuf, _ = vbr_pbp.reconstruct_with_stats("shuf.vbr", ts, meta_1, slots_4_shuf, evs_4, sid_lat, nm_sid, prof_recs=[pm_4_ok])
    assert "SID::4" not in rs4_shuf[0]["team_pos"] and "SID::7" not in rs4_shuf[0]["team_pos"]

    # 5. Unpruned: disambiguate NAME::Sky + link renamed NAME::glorp, never overwrite known SID::9
    meta_5 = {"online": True, "home_sets": 2, "away_sets": 0, "team_size": 4, "match_seed": 1005, "duration": 600.0, "stage": "tutorial"}
    slots_5 = [_mk_slot("pNg", 1), _mk_slot("Sky", 1), _mk_slot("glorp", 1), _mk_slot("KnownOther", -1), _mk_slot("Dost", -1)]
    evs_5 = [
        {"t": 5.0, "k": "combo", "d": {"s": 1, "n": 1, "f": False}},
        {"t": 6.0, "k": "combo", "d": {"s": 2, "n": 1, "f": False}},
        {"t": 7.0, "k": "point", "d": {"w": 1, "h": 1, "a": 0, "set": 1, "r": ""}},
        {"t": 20.0, "k": "combo", "d": {"s": 3, "n": 1, "f": False}},
        {"t": 21.0, "k": "point", "d": {"w": 1, "h": 1, "a": 0, "set": 2, "r": ""}},
        {"t": 40.0, "k": "combo", "d": {"s": 3, "n": 1, "f": False}},
        {"t": 41.0, "k": "point", "d": {"w": 1, "h": 25, "a": 12, "set": 2, "r": ""}},
    ]
    pm_5 = ingest.MatchRecord(
        source="profiles", source_id="pm5", ts=ts, mode="4v4", stage="tutorial",
        team_a=["SID::1", "SID::17", "SID::10"], team_b=["SID::6", "SID::5"], winner="A", sets_a=2, sets_b=0,
        name_keys_a={"Sky": {"SID::17"}},
    )
    rs5, _ = vbr_pbp.reconstruct_with_stats("unp.vbr", ts, meta_5, slots_5, evs_5, sid_lat, nm_sid, prof_recs=[pm_5])
    assert rs5[0]["contacts"][0]["key"] == "SID::17"
    assert rs5[0]["contacts"][1]["key"] == "SID::10"
    assert rs5[1]["contacts"][0]["key"] == "SID::9"

    # 6. Same filename + different match_seed -> distinct session names
    meta_1b = dict(meta_1, match_seed=9999)
    rs1b, _ = vbr_pbp.reconstruct_with_stats("dup.vbr", ts, meta_1b, slots_1, evs_1, sid_lat, nm_sid, prof_recs=[pm_1])
    assert rs1[0]["session"] != rs1b[0]["session"]

    # 7. vbr_spatial.attach_sidecar syncs r["_slot_map"] to reconciled team_pos/team_neg
    sc = {
        "seeds": {
            "1001": {
                "hw": 7.0, "hl": 12.8, "st": 1, "blk": 0,
                "sl": [[s["name"], 0, s["side"]] for s in slots_1],
                "se": [],
                "rs": [
                    [2, 1, None, None, [[725.0, 2, 1, [0.0, 2.0, 3.0], [0.0, 1.0, -5.0], None, 1, 0]]],
                    [3, 1, None, None, [[750.0, 2, 1, [0.0, 2.0, 3.0], [0.0, 1.0, -5.0], None, 1, 0]]],
                ],
                "snaps": [[725.0, "c", 0.0, 2.0, 3.0, 0, None, 0.0, 0.0, [[2, 0.0, 0.0, 3.0, 0, 63]]]],
            }
        }
    }
    vbr_spatial.attach_sidecar(rs1, sc, sid_lat, nm_sid)
    assert rs1[0]["_slot_map"][2][0] == "SID::4"
    assert rs1[1]["_slot_map"][2][0] == "SID::4"


def test_pbp_archive_refreshes_stale_vbr_ver(tmp_path: pathlib.Path) -> None:
    archive = tmp_path / "pbp_archive.json.gz"
    local_root = tmp_path / "local"
    replays_dir = local_root / "replays"
    replays_dir.mkdir(parents=True)
    stale_vbr = {
        "rally_id": "m#1", "session": "m.vbr", "seed": 5001, "ts": 1798326000.0,
        "mode": "4v4", "team_pos": ["SID::3"], "team_neg": ["SID::5"],
        "winner_side": 1, "reason": "", "src": "vbr", "contacts": [],
    }
    keep_arch = {
        "rally_id": "old#1", "session": "old_vbtsess", "seed": 9001, "ts": 1798300000.0,
        "mode": "4v4", "team_pos": ["SID::1"], "team_neg": ["SID::2"],
        "winner_side": 1, "reason": "", "src": "vbtsess", "contacts": [],
    }
    pbp_ingest._write_json_gz_atomic(archive, {"vbr_ver": "v7", "rallies": [stale_vbr, keep_arch]})
    meta = {"online": True, "home_sets": 2, "away_sets": 0, "team_size": 4, "match_seed": 5001, "duration": 600.0, "stage": "tutorial"}
    slots = [_mk_slot("Buck", 1), _mk_slot("Dost", -1)]
    evs = [
        {"t": 5.0, "k": "combo", "d": {"s": 0, "n": 1, "f": False}},
        {"t": 6.0, "k": "point", "d": {"w": 1, "h": 1, "a": 0, "set": 1, "r": ""}},
    ]
    (replays_dir / "m.vbr").write_bytes(_build_vbr_bytes(meta, slots, evs))

    res = pbp_ingest.extract_pbp_rallies(
        local_root, True, {"4": "Buck", "5": "Dost"}, {"Buck": "4", "Dost": "5"}, archive_path=archive,
    )
    saved = json.loads(gzip.decompress(archive.read_bytes()).decode("utf-8"))
    assert saved["vbr_ver"] == pbp_ingest.VBR_PBP_EMPTY_CACHE_VER
    by_seed = {r["seed"]: r for r in res["rallies"]}
    assert by_seed[5001]["team_pos"] == ["SID::4"]
    assert by_seed[5001]["session"] == "m.vbr#5001"
    assert by_seed[9001]["session"] == "old_vbtsess"
