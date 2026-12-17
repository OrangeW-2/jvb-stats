"""Binary GCPF and Godot Variant reader for Just Volleyball `.vbr` replays."""

from __future__ import annotations

import io
import pathlib
import struct
import zlib
from typing import Any

MAX_VBR_DECOMP_BYTES = 32 * 1024 * 1024
MAX_VBR_BLOCKS = 4 * 1024 * 1024
MAX_VBR_COMP_BLOCK_BYTES = MAX_VBR_DECOMP_BYTES + 1024 * 1024
MAX_DEPTH = 64


class GodotVarReader:
    def __init__(self, buf: bytes | bytearray, pos: int = 0) -> None:
        self.buf = buf
        self.pos = pos

    def _ensure(self, n: int) -> None:
        if n < 0 or self.pos < 0 or self.pos + n > len(self.buf):
            avail = max(0, len(self.buf) - self.pos)
            raise ValueError(f"Truncated VBR buffer at {self.pos}: need {n} bytes, have {avail}")

    def _unpack(self, fmt: str, size: int) -> Any:
        self._ensure(size)
        try:
            (v,) = struct.unpack_from(fmt, self.buf, self.pos)
        except struct.error as exc:
            raise ValueError(f"Corrupt VBR binary field at {self.pos}: {exc}") from exc
        self.pos += size
        return v

    def u32(self) -> int:
        return self._unpack("<I", 4)

    def i32(self) -> int:
        return self._unpack("<i", 4)

    def i64(self) -> int:
        return self._unpack("<q", 8)

    def f32(self) -> float:
        return self._unpack("<f", 4)

    def f64(self) -> float:
        return self._unpack("<d", 8)

    def read_var(self) -> Any:
        blen = self.u32()
        avail = len(self.buf) - self.pos
        if blen > avail:
            raise ValueError(f"Truncated Variant block at {self.pos}: length {blen} exceeds {avail}")
        end = self.pos + blen
        val = self._read_val(0)
        if self.pos > end:
            raise ValueError(f"Variant payload overran block end {end} at {self.pos}")
        self.pos = end
        return val

    def _read_val(self, depth: int = 0) -> Any:
        if depth > MAX_DEPTH:
            raise ValueError(f"Godot Variant nesting depth exceeds {MAX_DEPTH}")
        hdr = self.u32()
        t = hdr & 0xFFFF
        flags = hdr >> 16
        if t == 0:
            return None
        if t == 1:
            return bool(self.u32())
        if t == 2:
            return self.i64() if (flags & 1) else self.i32()
        if t == 3:
            return self.f64() if (flags & 1) else self.f32()
        if t == 4:
            n = self.u32()
            padded = (n + 3) & ~3
            self._ensure(padded)
            s = self.buf[self.pos : self.pos + n].decode("utf-8", errors="replace")
            self.pos += padded
            return s
        if t == 5:
            return (self.f32(), self.f32())
        if t == 9:
            return (self.f32(), self.f32(), self.f32())
        if t == 20:
            return (self.f32(), self.f32(), self.f32(), self.f32())
        if t == 27:
            n = self.u32() & 0x7FFFFFFF
            max_pairs = (len(self.buf) - self.pos) // 8
            if n > max_pairs:
                raise ValueError(f"Godot Variant dict count {n} exceeds remaining buffer at {self.pos}")
            out: dict[Any, Any] = {}
            for _ in range(n):
                k = self._read_val(depth + 1)
                v = self._read_val(depth + 1)
                try:
                    out[k] = v
                except TypeError as exc:
                    raise ValueError(f"Unhashable Godot Variant dict key {k!r}: {exc}") from exc
            return out
        if t == 28:
            n = self.u32() & 0x7FFFFFFF
            max_items = (len(self.buf) - self.pos) // 4
            if n > max_items:
                raise ValueError(f"Godot Variant array count {n} exceeds remaining buffer at {self.pos}")
            return [self._read_val(depth + 1) for _ in range(n)]
        raise ValueError(f"Unhandled Godot Variant type {t} flags={flags} at {self.pos}")

    def skip_val(self, depth: int = 0) -> None:
        if depth > MAX_DEPTH:
            raise ValueError(f"Godot Variant nesting depth exceeds {MAX_DEPTH}")
        hdr = self.u32()
        t = hdr & 0xFFFF
        flags = hdr >> 16
        if t == 0:
            return
        if t == 1:
            self._ensure(4)
            self.pos += 4
        elif t == 2 or t == 3:
            sz = 8 if (flags & 1) else 4
            self._ensure(sz)
            self.pos += sz
        elif t == 4:
            n = self.u32()
            padded = (n + 3) & ~3
            self._ensure(padded)
            self.pos += padded
        elif t == 5:
            self._ensure(8)
            self.pos += 8
        elif t == 9:
            self._ensure(12)
            self.pos += 12
        elif t == 20:
            self._ensure(16)
            self.pos += 16
        elif t == 27:
            n = self.u32() & 0x7FFFFFFF
            if n > (len(self.buf) - self.pos) // 8:
                raise ValueError(f"Godot Variant dict count {n} exceeds remaining buffer at {self.pos}")
            for _ in range(n):
                self.skip_val(depth + 1)
                self.skip_val(depth + 1)
        elif t == 28:
            n = self.u32() & 0x7FFFFFFF
            if n > (len(self.buf) - self.pos) // 4:
                raise ValueError(f"Godot Variant array count {n} exceeds remaining buffer at {self.pos}")
            for _ in range(n):
                self.skip_val(depth + 1)
        else:
            raise ValueError(f"Unhandled Godot Variant type {t} flags={flags} at {self.pos}")

    def read_events_filtered(self, keep_kinds: set[str]) -> list[dict]:
        blen = self.u32()
        avail = len(self.buf) - self.pos
        if blen > avail:
            raise ValueError(f"Truncated Variant events block at {self.pos}: length {blen} exceeds {avail}")
        end = self.pos + blen
        hdr = self.u32()
        if (hdr & 0xFFFF) != 28:
            self.pos -= 4
            val = self._read_val(0)
            if self.pos > end:
                raise ValueError(f"Variant events payload overran block end {end} at {self.pos}")
            self.pos = end
            return val
        n = self.u32() & 0x7FFFFFFF
        if n > (len(self.buf) - self.pos) // 4:
            raise ValueError(f"Godot Variant event array count {n} exceeds remaining buffer at {self.pos}")
        kept: list[dict] = []
        skip_val = self.skip_val
        read_val = self._read_val
        for _ in range(n):
            ehdr = self.u32()
            if (ehdr & 0xFFFF) != 27:
                self.pos -= 4
                skip_val(1)
                continue
            m = self.u32() & 0x7FFFFFFF
            if m > (len(self.buf) - self.pos) // 8:
                raise ValueError(f"Godot Variant event dict count {m} exceeds remaining buffer at {self.pos}")
            ev: dict[Any, Any] = {}
            discard = False
            for _ in range(m):
                if discard:
                    skip_val(2)
                    skip_val(2)
                    continue
                k = read_val(2)
                if k == "k":
                    v = read_val(2)
                    if v not in keep_kinds:
                        discard = True
                    else:
                        ev[k] = v
                else:
                    v = read_val(2)
                    try:
                        ev[k] = v
                    except TypeError as exc:
                        raise ValueError(f"Unhashable Godot Variant event key {k!r}: {exc}") from exc
            if not discard and ev.get("k") in keep_kinds:
                kept.append(ev)
        if self.pos > end:
            raise ValueError(f"Variant events payload overran block end {end} at {self.pos}")
        self.pos = end
        return kept


def _update_vbr_target(out: bytearray, target: int | None, meta_only: bool = False) -> int | None:
    if target is None and len(out) >= 12:
        (m_len,) = struct.unpack_from("<I", out, 8)
        p1 = 12 + m_len
        if meta_only:
            return p1
        if len(out) >= p1 + 4:
            (s_len,) = struct.unpack_from("<I", out, p1)
            p2 = p1 + 4 + s_len
            if len(out) >= p2 + 4:
                (e_len,) = struct.unpack_from("<I", out, p2)
                return p2 + 4 + e_len
    return target


def _parse_vbr_out(out: bytearray, keep_event_kinds: set[str] | None, meta_only: bool = False) -> tuple[dict, list[dict], list[dict]]:
    if len(out) < 8 or out[:4] != b"VBRP":
        raise ValueError("Bad VBRP magic")
    r = GodotVarReader(out, 8)
    meta = r.read_var()
    if meta_only:
        return meta, [], []
    slots = r.read_var()
    events = r.read_events_filtered(keep_event_kinds) if keep_event_kinds is not None else r.read_var()
    return meta, slots, events


def _decompress_vbr_block(comp: bytes, budget: int) -> bytes:
    dobj = zlib.decompressobj(16 + zlib.MAX_WBITS)
    try:
        chunk = dobj.decompress(comp, max_length=budget + 1)
        if len(chunk) > budget or dobj.unconsumed_tail:
            raise ValueError(f"VBR decompressed payload exceeds {MAX_VBR_DECOMP_BYTES} bytes")
        tail = dobj.flush()
    except zlib.error as exc:
        raise ValueError(f"Corrupt VBR gzip block: {exc}") from exc
    if len(chunk) + len(tail) > budget:
        raise ValueError(f"VBR decompressed payload exceeds {MAX_VBR_DECOMP_BYTES} bytes")
    if not dobj.eof:
        raise ValueError("Truncated gzip stream in VBR block")
    return chunk + tail


def _read_vbr_stream(
    f: Any,
    keep_event_kinds: set[str] | None = None,
    *,
    meta_only: bool = False,
) -> tuple[dict, list[dict], list[dict]]:
    hdr = f.read(16)
    if len(hdr) < 16 or hdr[:4] != b"GCPF":
        raise ValueError("Bad GCPF magic")
    cmode, bsize, total = struct.unpack_from("<III", hdr, 4)
    if cmode != 3:
        raise ValueError(f"Unexpected compression mode {cmode}")
    if bsize <= 0:
        raise ValueError(f"Invalid GCPF block size {bsize}")
    # Godot FileAccessCompressed allocates (total / bsize) + 1 blocks (including an empty tail block when total % bsize == 0).
    bc = (total // bsize) + 1
    if bc > MAX_VBR_BLOCKS:
        raise ValueError(f"GCPF block count {bc} exceeds limit {MAX_VBR_BLOCKS}")

    remaining: int | None = None
    if hasattr(f, "seekable") and f.seekable():
        cur = f.tell()
        f.seek(0, io.SEEK_END)
        end = f.tell()
        f.seek(cur, io.SEEK_SET)
        remaining = max(0, end - cur)

    table_bytes = 4 * bc
    if remaining is not None and table_bytes > remaining:
        raise ValueError(f"GCPF block table ({table_bytes} bytes) exceeds remaining stream ({remaining} bytes)")
    raw_table = f.read(table_bytes)
    if len(raw_table) != table_bytes:
        raise ValueError(f"Truncated GCPF block table: got {len(raw_table)} of {table_bytes} bytes")
    csizes = struct.unpack(f"<{bc}I", raw_table)
    if remaining is not None:
        remaining -= table_bytes

    out = bytearray()
    target: int | None = None
    for cs in csizes:
        if cs > MAX_VBR_COMP_BLOCK_BYTES:
            raise ValueError(f"GCPF block size {cs} exceeds limit {MAX_VBR_COMP_BLOCK_BYTES}")
        if remaining is not None and cs > remaining:
            raise ValueError(f"GCPF block size {cs} exceeds remaining stream ({remaining} bytes)")
        comp = f.read(cs)
        if len(comp) != cs:
            raise ValueError(f"Truncated GCPF block: got {len(comp)} of {cs} bytes")
        if remaining is not None:
            remaining -= cs
        out.extend(_decompress_vbr_block(comp, MAX_VBR_DECOMP_BYTES - len(out)))
        target = _update_vbr_target(out, target, meta_only=meta_only)
        if target is not None and len(out) >= target:
            break
    return _parse_vbr_out(out, keep_event_kinds, meta_only=meta_only)


def read_vbr_meta_slots_events(
    raw: bytes,
    keep_event_kinds: set[str] | None = None,
) -> tuple[dict, list[dict], list[dict]]:
    return _read_vbr_stream(io.BytesIO(raw), keep_event_kinds)


def read_vbr_file_meta_slots_events(
    path: pathlib.Path,
    keep_event_kinds: set[str] | None = None,
) -> tuple[dict, list[dict], list[dict]]:
    with open(path, "rb") as f:
        return _read_vbr_stream(f, keep_event_kinds)


def read_vbr_file_meta(path: pathlib.Path) -> dict:
    """Read only the metadata dict from a `.vbr` file without decoding slots/events."""
    with open(path, "rb") as f:
        meta, _, _ = _read_vbr_stream(f, meta_only=True)
        return meta
