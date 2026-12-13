"""Binary GCPF and Godot Variant reader for Just Volleyball `.vbr` replays."""

from __future__ import annotations

import io
import pathlib
import struct
import zlib
from typing import Any


class GodotVarReader:
    def __init__(self, buf: bytes | bytearray, pos: int = 0) -> None:
        self.buf = buf
        self.pos = pos

    def u32(self) -> int:
        (v,) = struct.unpack_from("<I", self.buf, self.pos)
        self.pos += 4
        return v

    def i32(self) -> int:
        (v,) = struct.unpack_from("<i", self.buf, self.pos)
        self.pos += 4
        return v

    def i64(self) -> int:
        (v,) = struct.unpack_from("<q", self.buf, self.pos)
        self.pos += 8
        return v

    def f32(self) -> float:
        (v,) = struct.unpack_from("<f", self.buf, self.pos)
        self.pos += 4
        return v

    def f64(self) -> float:
        (v,) = struct.unpack_from("<d", self.buf, self.pos)
        self.pos += 8
        return v

    def read_var(self) -> Any:
        blen = self.u32()
        end = self.pos + blen
        val = self._read_val()
        self.pos = end
        return val

    def _read_val(self) -> Any:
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
            s = self.buf[self.pos : self.pos + n].decode("utf-8", errors="replace")
            self.pos += (n + 3) & ~3
            return s
        if t == 5:
            return (self.f32(), self.f32())
        if t == 9:
            return (self.f32(), self.f32(), self.f32())
        if t == 20:
            return (self.f32(), self.f32(), self.f32(), self.f32())
        if t == 27:
            n = self.u32() & 0x7FFFFFFF
            return {self._read_val(): self._read_val() for _ in range(n)}
        if t == 28:
            n = self.u32() & 0x7FFFFFFF
            return [self._read_val() for _ in range(n)]
        raise ValueError(f"Unhandled Godot Variant type {t} flags={flags} at {self.pos}")

    def skip_val(self) -> None:
        hdr = self.u32()
        t = hdr & 0xFFFF
        flags = hdr >> 16
        if t == 0:
            return
        if t == 1:
            self.pos += 4
        elif t == 2 or t == 3:
            self.pos += 8 if (flags & 1) else 4
        elif t == 4:
            n = self.u32()
            self.pos += (n + 3) & ~3
        elif t == 5:
            self.pos += 8
        elif t == 9:
            self.pos += 12
        elif t == 20:
            self.pos += 16
        elif t == 27:
            n = self.u32() & 0x7FFFFFFF
            for _ in range(n):
                self.skip_val()
                self.skip_val()
        elif t == 28:
            n = self.u32() & 0x7FFFFFFF
            for _ in range(n):
                self.skip_val()
        else:
            raise ValueError(f"Unhandled Godot Variant type {t} flags={flags} at {self.pos}")

    def read_events_filtered(self, keep_kinds: set[str]) -> list[dict]:
        blen = self.u32()
        end = self.pos + blen
        hdr = self.u32()
        if (hdr & 0xFFFF) != 28:
            self.pos -= 4
            val = self._read_val()
            self.pos = end
            return val
        n = self.u32() & 0x7FFFFFFF
        kept: list[dict] = []
        skip_val = self.skip_val
        read_val = self._read_val
        for _ in range(n):
            ehdr = self.u32()
            if (ehdr & 0xFFFF) != 27:
                self.pos -= 4
                skip_val()
                continue
            m = self.u32() & 0x7FFFFFFF
            ev: dict[Any, Any] = {}
            discard = False
            for _ in range(m):
                if discard:
                    skip_val()
                    skip_val()
                    continue
                k = read_val()
                if k == "k":
                    v = read_val()
                    if v not in keep_kinds:
                        discard = True
                    else:
                        ev[k] = v
                else:
                    ev[k] = read_val()
            if not discard and ev.get("k") in keep_kinds:
                kept.append(ev)
        self.pos = end
        return kept


def _update_vbr_target(out: bytearray, target: int | None) -> int | None:
    if target is None and len(out) >= 12:
        (m_len,) = struct.unpack_from("<I", out, 8)
        p1 = 12 + m_len
        if len(out) >= p1 + 4:
            (s_len,) = struct.unpack_from("<I", out, p1)
            p2 = p1 + 4 + s_len
            if len(out) >= p2 + 4:
                (e_len,) = struct.unpack_from("<I", out, p2)
                return p2 + 4 + e_len
    return target


def _parse_vbr_out(out: bytearray, keep_event_kinds: set[str] | None) -> tuple[dict, list[dict], list[dict]]:
    if out[:4] != b"VBRP":
        raise ValueError("Bad VBRP magic")
    r = GodotVarReader(out, 8)
    meta = r.read_var()
    slots = r.read_var()
    events = r.read_events_filtered(keep_event_kinds) if keep_event_kinds is not None else r.read_var()
    return meta, slots, events


def _read_vbr_stream(
    f: Any,
    keep_event_kinds: set[str] | None = None,
) -> tuple[dict, list[dict], list[dict]]:
    hdr = f.read(16)
    if len(hdr) < 16 or hdr[:4] != b"GCPF":
        raise ValueError("Bad GCPF magic")
    cmode, bsize, total = struct.unpack_from("<III", hdr, 4)
    if cmode != 3:
        raise ValueError(f"Unexpected compression mode {cmode}")
    # Godot FileAccessCompressed allocates (total / bsize) + 1 blocks (including an empty tail block when total % bsize == 0).
    bc = (total // bsize) + 1
    csizes = struct.unpack(f"<{bc}I", f.read(4 * bc))
    out = bytearray()
    target: int | None = None
    for cs in csizes:
        out.extend(zlib.decompress(f.read(cs), 16 + zlib.MAX_WBITS))
        target = _update_vbr_target(out, target)
        if target is not None and len(out) >= target:
            break
    return _parse_vbr_out(out, keep_event_kinds)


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
