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

_U32 = struct.Struct("<I")
_I32 = struct.Struct("<i")
_I64 = struct.Struct("<q")
_F32 = struct.Struct("<f")
_F64 = struct.Struct("<d")
_V2 = struct.Struct("<2f")
_V3 = struct.Struct("<3f")
_V4 = struct.Struct("<4f")
_U32_U = _U32.unpack_from
_I32_U = _I32.unpack_from
_I64_U = _I64.unpack_from
_F32_U = _F32.unpack_from
_F64_U = _F64.unpack_from
_V2_U = _V2.unpack_from
_V3_U = _V3.unpack_from
_V4_U = _V4.unpack_from
# Total uint32 words (header + payload) for fixed-size Variant headers (flags << 16 | type).
_WORD_STEPS: dict[int, int] = {
    0: 1, 1: 2, 2: 2, 65538: 3, 3: 2, 65539: 3, 5: 3, 9: 4, 20: 5,
}


def _skip_words_generic(words: tuple[int, ...], j: int, rem: int, n_w: int, depth: int) -> int:
    """Skip `rem` consecutive Godot Variants inside a 4-byte-aligned uint32 tuple."""
    step_get = _WORD_STEPS.get
    stack: list[int] | None = None
    d = depth
    while True:
        while rem > 0:
            rem -= 1
            if d > MAX_DEPTH:
                raise ValueError(f"Godot Variant nesting depth exceeds {MAX_DEPTH}")
            vh = words[j]
            sw = step_get(vh)
            if sw is not None:
                j += sw
            elif vh == 4:
                j += 2 + ((words[j + 1] + 3) >> 2)
            else:
                vt = vh & 0xFFFF
                if vt == 27 or vt == 28:
                    cn = words[j + 1] & 0x7FFFFFFF
                    j += 2
                    need = (cn << 1) if vt == 27 else cn
                    if need > n_w - j:
                        raise ValueError(f"Godot Variant container count {cn} exceeds remaining buffer")
                    if need:
                        if stack is None:
                            stack = []
                        stack.append(rem)
                        rem = need
                        d += 1
                elif vt == 4:
                    j += 2 + ((words[j + 1] + 3) >> 2)
                elif vt == 2 or vt == 3:
                    j += 3 if (vh & 0x10000) else 2
                else:
                    sw2 = step_get(vt)
                    if sw2 is None:
                        raise ValueError(f"Unhandled Godot Variant type {vt} flags={vh >> 16}")
                    j += sw2
            if j > n_w:
                raise ValueError("Truncated VBR events block")
        if not stack:
            return j
        rem = stack.pop()
        d -= 1


def _skip_val_fast(buf: bytes | bytearray, pos: int, n_buf: int, depth: int) -> int:
    stack: list[tuple[int, int]] = [(1, depth)]
    u32_u = _U32_U
    fixed_sz = {0: 0, 1: 4, 5: 8, 9: 12, 20: 16}
    while stack:
        rem, d = stack.pop()
        if rem <= 0:
            continue
        if rem > 1:
            stack.append((rem - 1, d))
        if d > MAX_DEPTH:
            raise ValueError(f"Godot Variant nesting depth exceeds {MAX_DEPTH}")
        if pos + 4 > n_buf:
            raise ValueError(f"Truncated VBR buffer at {pos}: need 4 bytes, have {max(0, n_buf - pos)}")
        (hdr,) = u32_u(buf, pos)
        pos += 4
        t, flags = hdr & 0xFFFF, hdr >> 16
        if t in fixed_sz:
            sz = fixed_sz[t]
        elif t == 2 or t == 3:
            sz = 8 if (flags & 1) else 4
        elif t == 4:
            if pos + 4 > n_buf:
                raise ValueError(f"Truncated VBR buffer at {pos}: need 4 bytes, have {max(0, n_buf - pos)}")
            sz = (u32_u(buf, pos)[0] + 3) & ~3
            pos += 4
        elif t == 27 or t == 28:
            if pos + 4 > n_buf:
                raise ValueError(f"Truncated VBR buffer at {pos}: need 4 bytes, have {max(0, n_buf - pos)}")
            n = u32_u(buf, pos)[0] & 0x7FFFFFFF
            pos += 4
            mult = 2 if t == 27 else 1
            if n > (n_buf - pos) // (4 * mult):
                raise ValueError(f"Godot Variant container count {n} exceeds remaining buffer at {pos}")
            if n:
                stack.append((n * mult, d + 1))
            continue
        else:
            raise ValueError(f"Unhandled Godot Variant type {t} flags={flags} at {pos}")
        if sz < 0 or pos + sz > n_buf:
            raise ValueError(f"Truncated VBR buffer at {pos}: need {sz} bytes, have {max(0, n_buf - pos)}")
        pos += sz
    return pos


class GodotVarReader:
    def __init__(self, buf: bytes | bytearray, pos: int = 0) -> None:
        self.buf = buf
        self.pos = pos

    def _ensure(self, n: int) -> None:
        if n < 0 or self.pos < 0 or self.pos + n > len(self.buf):
            avail = max(0, len(self.buf) - self.pos)
            raise ValueError(f"Truncated VBR buffer at {self.pos}: need {n} bytes, have {avail}")

    def _unpack_s(self, st: struct.Struct) -> Any:
        sz = st.size
        pos = self.pos
        if pos < 0 or pos + sz > len(self.buf):
            raise ValueError(f"Truncated VBR buffer at {pos}: need {sz} bytes, have {max(0, len(self.buf) - pos)}")
        (v,) = st.unpack_from(self.buf, pos)
        self.pos = pos + sz
        return v

    def u32(self) -> int: return self._unpack_s(_U32)
    def i32(self) -> int: return self._unpack_s(_I32)
    def i64(self) -> int: return self._unpack_s(_I64)
    def f32(self) -> float: return self._unpack_s(_F32)
    def f64(self) -> float: return self._unpack_s(_F64)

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
        buf, n_buf, pos = self.buf, len(self.buf), self.pos
        if pos < 0 or pos + 4 > n_buf:
            raise ValueError(f"Truncated VBR buffer at {pos}: need 4 bytes, have {max(0, n_buf - pos)}")
        (hdr,) = _U32_U(buf, pos)
        pos += 4
        t, flags = hdr & 0xFFFF, hdr >> 16
        if t == 0:
            self.pos = pos
            return None
        if t == 1:
            if pos + 4 > n_buf:
                raise ValueError(f"Truncated VBR buffer at {pos}: need 4 bytes")
            self.pos = pos + 4
            return bool(_U32_U(buf, pos)[0])
        if t == 2 or t == 3:
            sz = 8 if (flags & 1) else 4
            if pos + sz > n_buf:
                raise ValueError(f"Truncated VBR buffer at {pos}: need {sz} bytes")
            self.pos = pos + sz
            if t == 2:
                return _I64_U(buf, pos)[0] if sz == 8 else _I32_U(buf, pos)[0]
            return _F64_U(buf, pos)[0] if sz == 8 else _F32_U(buf, pos)[0]
        if t == 4:
            if pos + 4 > n_buf:
                raise ValueError(f"Truncated VBR buffer at {pos}: need 4 bytes")
            (n,) = _U32_U(buf, pos)
            pos += 4
            padded = (n + 3) & ~3
            if pos + padded > n_buf:
                raise ValueError(f"Truncated VBR buffer at {pos}: need {padded} bytes")
            self.pos = pos + padded
            return buf[pos : pos + n].decode("utf-8", errors="replace")
        if t == 5 or t == 9 or t == 20:
            sz = 8 if t == 5 else (12 if t == 9 else 16)
            if pos + sz > n_buf:
                raise ValueError(f"Truncated VBR buffer at {pos}: need {sz} bytes")
            self.pos = pos + sz
            return (_V2_U if t == 5 else (_V3_U if t == 9 else _V4_U))(buf, pos)
        if t == 27 or t == 28:
            if pos + 4 > n_buf:
                raise ValueError(f"Truncated VBR buffer at {pos}: need 4 bytes")
            n = _U32_U(buf, pos)[0] & 0x7FFFFFFF
            pos += 4
            if n > (n_buf - pos) // (8 if t == 27 else 4):
                raise ValueError(f"Godot Variant container count {n} exceeds remaining buffer at {pos}")
            self.pos = pos
            read_val, d1 = self._read_val, depth + 1
            if t == 28:
                return [read_val(d1) for _ in range(n)]
            out: dict[Any, Any] = {}
            for _ in range(n):
                k = read_val(d1)
                v = read_val(d1)
                try:
                    out[k] = v
                except TypeError as exc:
                    raise ValueError(f"Unhashable Godot Variant dict key {k!r}: {exc}") from exc
            return out
        self.pos = pos
        raise ValueError(f"Unhandled Godot Variant type {t} flags={flags} at {pos}")

    def skip_val(self, depth: int = 0) -> None:
        self.pos = _skip_val_fast(self.buf, self.pos, len(self.buf), depth)

    def _read_events_words(
        self, buf: bytes, start: int, end: int,
        keep_kinds: set[str] | frozenset[str],
        keep_sfx_names: frozenset[str] | None,
        skip_d_kinds: frozenset[str] | None,
    ) -> list[dict]:
        n_w = (end - start) >> 2
        if n_w < 2:
            raise ValueError("Truncated VBR events block")
        words = struct.unpack_from(f"<{n_w}I", buf, start)
        n = words[1] & 0x7FFFFFFF
        if n > n_w - 2:
            raise ValueError(f"Godot Variant event array count {n} exceeds remaining buffer")
        keep_b = {k.encode("utf-8"): k for k in keep_kinds}
        keep_sfx_b = {s.encode("utf-8") for s in keep_sfx_names} if keep_sfx_names is not None else None
        skip_d_b = {k.encode("utf-8") for k in skip_d_kinds} if skip_d_kinds is not None else None
        keep_w0 = {_U32_U(kb.ljust(4, b"\x00"), 0)[0] for kb in keep_b if kb}
        keep_empty = b"" in keep_b
        skip_gen, read_val = _skip_words_generic, self._read_val
        f32_u, f64_u = _F32_U, _F64_U
        kept: list[dict] = []
        i = 2
        try:
            for _ in range(n):
                if words[i] == 27 and words[i + 1] == 3 and words[i + 2] == 4 and words[i + 3] == 1 and words[i + 4] == 116:
                    thdr = words[i + 5]
                    if thdr == 65539:
                        t_is64, p1 = True, i + 8
                    elif thdr == 3:
                        t_is64, p1 = False, i + 7
                    else:
                        p1 = -1
                    if p1 > 0 and words[p1] == 4 and words[p1 + 1] == 1 and words[p1 + 2] == 107 and words[p1 + 3] == 4:
                        kn = words[p1 + 4]
                        p2 = p1 + 5 + ((kn + 3) >> 2)
                        if words[p2] == 4 and words[p2 + 1] == 1 and words[p2 + 2] == 100:
                            d_idx = p2 + 3
                            k_str: str | None = None
                            kb = b""
                            if kn > 0:
                                if words[p1 + 5] in keep_w0:
                                    kp = start + ((p1 + 5) << 2)
                                    kb = buf[kp : kp + kn]
                                    k_str = keep_b.get(kb)
                            elif keep_empty:
                                k_str = keep_b[b""]
                            skip_j = -1
                            skip_dm = 0
                            if k_str is None:
                                if words[d_idx] != 27:
                                    i = skip_gen(words, d_idx, 1, n_w, 2)
                                    continue
                                dm = words[d_idx + 1] & 0x7FFFFFFF
                                j = d_idx + 2
                                if dm == 0:
                                    i = j
                                    continue
                                if dm == 1 and j + 7 <= n_w and words[j] == 4 and words[j + 1] <= 4 and words[j + 3] == 9:
                                    i = j + 7
                                    continue
                                if (
                                    dm == 3 and j + 20 <= n_w
                                    and words[j] == 4 and words[j + 1] <= 4 and words[j + 3] == 9
                                    and words[j + 7] == 4 and words[j + 8] <= 4 and words[j + 10] == 9
                                    and words[j + 14] == 4 and words[j + 15] <= 4
                                ):
                                    vh2 = words[j + 17]
                                    if vh2 == 65539:
                                        i = j + 20
                                        continue
                                    if vh2 == 3:
                                        i = j + 19
                                        continue
                                if dm == 4 and words[j] == 4 and words[j + 1] <= 4 and words[j + 3] == 4:
                                    k1 = j + 5 + ((words[j + 4] + 3) >> 2)
                                    if (
                                        k1 + 17 <= n_w
                                        and words[k1] == 4 and words[k1 + 1] <= 4 and words[k1 + 3] == 9
                                        and words[k1 + 7] == 4 and words[k1 + 8] <= 4 and words[k1 + 10] == 3
                                        and words[k1 + 12] == 4 and words[k1 + 13] <= 4 and words[k1 + 15] == 3
                                    ):
                                        i = k1 + 17
                                        continue
                                skip_j, skip_dm = j, dm
                            elif skip_d_b is not None and kb in skip_d_b:
                                t_pos = start + ((i + 6) << 2)
                                t_val = f64_u(buf, t_pos)[0] if t_is64 else f32_u(buf, t_pos)[0]
                                i = skip_gen(words, d_idx, 1, n_w, 2)
                                kept.append({"t": t_val, "k": k_str, "d": {}})
                                continue
                            elif k_str == "sfx" and keep_sfx_b is not None and words[d_idx] == 27:
                                dm = words[d_idx + 1] & 0x7FFFFFFF
                                j = d_idx + 2
                                if dm > 0 and words[j] == 4 and words[j + 1] == 1 and words[j + 2] == 110 and words[j + 3] == 4:
                                    vn = words[j + 4]
                                    vp = start + ((j + 5) << 2)
                                    if vp + ((vn + 3) & ~3) > end:
                                        raise ValueError("Truncated VBR events block")
                                    if buf[vp : vp + vn] not in keep_sfx_b:
                                        k1 = j + 5 + ((vn + 3) >> 2)
                                        if (
                                            dm == 4 and k1 + 17 <= n_w
                                            and words[k1] == 4 and words[k1 + 1] <= 4 and words[k1 + 3] == 9
                                            and words[k1 + 7] == 4 and words[k1 + 8] <= 4 and words[k1 + 10] == 3
                                            and words[k1 + 12] == 4 and words[k1 + 13] <= 4 and words[k1 + 15] == 3
                                        ):
                                            i = k1 + 17
                                            continue
                                        skip_j, skip_dm = k1, dm - 1
                            if skip_j >= 0:
                                j, dm = skip_j, skip_dm
                                while dm:
                                    if words[j] != 4:
                                        j = skip_gen(words, j, dm << 1, n_w, 3)
                                        break
                                    kl = words[j + 1]
                                    j += 3 if kl <= 4 else (2 + ((kl + 3) >> 2))
                                    vh = words[j]
                                    if vh == 3 or vh == 2 or vh == 1:
                                        j += 2
                                    elif vh == 9:
                                        j += 4
                                    elif vh == 4:
                                        j += 2 + ((words[j + 1] + 3) >> 2)
                                    elif vh == 20:
                                        j += 5
                                    elif vh == 65539 or vh == 65538 or vh == 5:
                                        j += 3
                                    elif vh == 0:
                                        j += 1
                                    else:
                                        j = skip_gen(words, j, (dm << 1) - 1, n_w, 3)
                                        break
                                    dm -= 1
                                if j > n_w:
                                    raise ValueError("Truncated VBR events block")
                                i = j
                                continue
                            t_pos = start + ((i + 6) << 2)
                            t_val = f64_u(buf, t_pos)[0] if t_is64 else f32_u(buf, t_pos)[0]
                            self.pos = start + (d_idx << 2)
                            d_val = read_val(2)
                            i = (self.pos - start) >> 2
                            if k_str == "sfx" and keep_sfx_names is not None:
                                if not isinstance(d_val, dict) or d_val.get("n") not in keep_sfx_names:
                                    continue
                            kept.append({"t": t_val, "k": k_str, "d": d_val})
                            continue
                if (words[i] & 0xFFFF) != 27:
                    i = skip_gen(words, i, 1, n_w, 1)
                    continue
                self.pos = start + (i << 2)
                ev = read_val(1)
                i = (self.pos - start) >> 2
                if isinstance(ev, dict):
                    ek = ev.get("k")
                    if ek in keep_kinds:
                        if skip_d_kinds is not None and ek in skip_d_kinds:
                            ev["d"] = {}
                        elif ek == "sfx" and keep_sfx_names is not None:
                            dv = ev.get("d")
                            if not isinstance(dv, dict) or dv.get("n") not in keep_sfx_names:
                                continue
                        kept.append(ev)
        except IndexError as exc:
            raise ValueError("Truncated VBR events block") from exc
        self.pos = start + (i << 2)
        if self.pos > end:
            raise ValueError(f"Variant events payload overran block end {end} at {self.pos}")
        self.pos = end
        return kept

    def read_events_filtered(
        self,
        keep_kinds: set[str] | frozenset[str],
        keep_sfx_names: frozenset[str] | None = None,
        skip_d_kinds: frozenset[str] | None = None,
    ) -> list[dict]:
        blen = self.u32()
        n_buf = len(self.buf)
        avail = n_buf - self.pos
        if blen > avail:
            raise ValueError(f"Truncated Variant events block at {self.pos}: length {blen} exceeds {avail}")
        start = self.pos
        end = start + blen
        hdr = self.u32()
        if (hdr & 0xFFFF) != 28:
            self.pos -= 4
            val = self._read_val(0)
            if self.pos > end:
                raise ValueError(f"Variant events payload overran block end {end} at {self.pos}")
            self.pos = end
            return val
        buf = self.buf if isinstance(self.buf, bytes) else bytes(self.buf)
        self.buf = buf
        if (start & 3) == 0 and (blen & 3) == 0:
            return self._read_events_words(buf, start, end, keep_kinds, keep_sfx_names, skip_d_kinds)
        n = self.u32() & 0x7FFFFFFF
        if n > (n_buf - self.pos) // 4:
            raise ValueError(f"Godot Variant event array count {n} exceeds remaining buffer at {self.pos}")
        skip_fast = _skip_val_fast
        read_val = self._read_val
        kept: list[dict] = []
        for _ in range(n):
            if self.pos + 4 > n_buf:
                raise ValueError(f"Truncated VBR buffer at {self.pos}: need 4 bytes, have {max(0, n_buf - self.pos)}")
            if (_U32_U(buf, self.pos)[0] & 0xFFFF) != 27:
                self.pos = skip_fast(buf, self.pos, n_buf, 1)
                continue
            ev = read_val(1)
            if isinstance(ev, dict):
                ek = ev.get("k")
                if ek in keep_kinds:
                    if skip_d_kinds is not None and ek in skip_d_kinds:
                        ev["d"] = {}
                    elif ek == "sfx" and keep_sfx_names is not None:
                        dv = ev.get("d")
                        if not isinstance(dv, dict) or dv.get("n") not in keep_sfx_names:
                            continue
                    kept.append(ev)
        if self.pos > end:
            raise ValueError(f"Variant events payload overran block end {end} at {self.pos}")
        self.pos = end
        return kept


STANDALONE_WINDOW_S = 0.01
OWN_BURST_WINDOW_S = 0.005
FRAME_VER_SUPPORTED = 10
FRAME_HEADER_FLOATS = 10
FRAME_PLAYER_FLOATS = 26
# Calibrated v10 frame layout (uploads remain restricted to contact coords only;
# these constants document the local-replay binary schema without altering payloads).
# Header H[0:10]: 0=t_s, 1=0 (unused), 2..4=ball_pos(x,y,z), 5..7=ball_vel(vx,vy,vz),
#   8=ball_state(+1 held/dead, 0 live, -1 bigspike trail), 9=fx_spin([-12,12], H[8]==0).
# Player P[0:26]: 0..2=pos(x,y,z; y=-100 hidden), 3..5=vel(vx,vy,vz),
#   6=yaw_rad(atan2(dx,dz), Godot Y-up), 7..8=aim_or_target_xz (unverified),
#   9..10=move_input_xz(|v|<=1), 11=state_flags_bitmask, 12=jump_charge(0..0.80),
#   13=low_set_squash_t(-0.02..1.0), 14=slide_or_dist_acc (unverified),
#   15=dive_t(-0.02..0.50), 16=speed_scale(0..1), 17=charge_hold_t(0..0.75, up),
#   18=swing_act_t(-0.033..1.0), 19=hit_recov_t(0..1.0, -5/s), 20=getup_burnout_t(0..0.75),
#   21=contact_stun_t(0..1.20; ~0.92 block_hit), 22=post_touch_t(0..3.60; 2.4 normal/3.6 burnout),
#   23=land_recov_t(0..0.35), 24=packed_flags_and_stamina, 25=2*(clip_idx+1)+phase([0,1]).
# meta["clips"] order varies per replay (36..49 clips); decode P[25] against that file's list.
V10_HDR_BALL_STATE = 8
V10_HDR_FX_SPIN = 9
V10_PLY_YAW = 6
V10_PLY_FLAGS = 11
V10_PLY_STAMINA_FLAGS = 24
V10_PLY_CLIP_PHASE = 25
# Verified P[11] bits (100% / high-phi clip matches across local v10 replays):
V10_F11_SWING_LATCH = 1 << 0       # spike/spike_light 99%
V10_F11_HANDS_ACTIVE = 1 << 1      # block 100%, spike/spike_light 99%
V10_F11_ON_GROUND = 1 << 2         # py>0.05 r=-0.99
V10_F11_BLOCK_HIT = 1 << 5         # block_hit & block_hit_ot 100%
V10_F11_STRAFE_BACK = 1 << 12      # strafe_left/right/fwd 100%
V10_F11_GETUP_BACK = 1 << 13       # getup_back 95%
V10_F11_AIR_RISE = 1 << 16         # set_air/backset_air 100%, block_hit_ot 96%
V10_F11_AIR_FALL = 1 << 17         # block_hit 93%, jump_fall 72%
V10_F11_DIVE_R = 1 << 20           # dive_r 100%, dive_l 0%
V10_F11_DIVE_L = 1 << 21           # dive_l 100%, dive_r 0%
V10_F11_SPIKE_PEAK = 1 << 22       # peak swing frame (~0.12s)
V10_F11_KICK_R = 1 << 23           # kick_r 100%
V10_F11_KICK_L = 1 << 24           # kick_l 100%
# Verified P[24] bits (bits 6..11 = 6-bit quantized stamina 0..63):
V10_F24_BACK_R = 1 << 0            # recieve_r/back 100%, backset_air 95%
V10_F24_BACK_L = 1 << 1            # recieve_l/back 100%, backset_air 95%
V10_F24_SET_LOW = 1 << 2           # set_low 100%
V10_F24_SPRINT = 1 << 4            # sprint/sprint_start 100%
V10_F24_DIVE_BURNOUT = 1 << 5      # dive_burnout 100% (r=+1.00)
V10_F24_STAMINA_SHIFT = 6          # (P[24] >> 6) & 0x3F; dive_l/r max 32, burnout med 9
V10_F24_STAMINA_MASK = 0x3F
V10_F24_EXHAUSTED_LOCK = 1 << 12   # dive_burnout 100% (persists into recovery)
V10_F24_JUMP_RISE2 = 1 << 13       # jump_rise2/jump_rise2_L 100%, jump_rise 0%
V10_F24_BLOCK_HIT_OT = 1 << 15     # block_hit_ot 100%, block_hit 0% (sticky latch)
V10_F24_OFF_COURT = 1 << 17        # py < -1.0 (r=+1.00)
V10_F24_SPIKE_LIGHT = 1 << 18      # spike_light/spike_light_l 100%, spike 0%
# Note: P[22] is a general 2.4s/3.6s post-touch timer; block attribution prefers
# a 0->1 rising edge of V10_F11_BLOCK_HIT (P[11] bit 5) near the ball over [-2..+4]
# frames (the flag stays sticky on ~95% of subsequent events) and 3D carom distance.
BLK_POSE_OFFSET = 22
V10_PLY_CONTACT_STUN = 21
BLK_POSE_BONUS = 1.0
BLK_HIT_FLAG_BONUS = 10.0
BLK_STUN_MIN = 0.85
BLK_BASE_STUN_MAX = 0.5
BLK_STUN_BONUS = 2.0
BLK_HIT_MAX_D3 = 3.0
BLK_HIT_ANY_SIDE_D3 = 2.5
BLK_HIT_SIG_ANY_SIDE_D3 = 2.8
BLK_SILENT_MAX_SCORE = 1.2
BLK_AIR_MIN_Y = 0.25
BLK_HAND_Y_OFFSET = 1.8
CAROM_BODY_Y_OFFSET = 1.0
CAROM_POWER = 0.8


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _standalone_burst_targets(events: list[dict], n_slots: int, slots: list[dict]) -> list[tuple[dict, str, int]]:
    """Return `(burst_event, kind, opp_side)` for standalone block/carom bursts needing a slot."""
    targets: list[tuple[dict, str, int]] = []
    slot_sides = [int(s.get("side", 0)) if isinstance(s, dict) else 0 for s in slots]
    last_side = 0
    cur_rally: list[dict] = []

    def flush(raw: list[dict]) -> None:
        nonlocal last_side
        segs_ev = [e for e in raw if e.get("k") == "combo"]
        buf: list[dict] = []
        seg_idx = 0

        def scan_buf(b: list[dict], own_t: float | None) -> None:
            own_bi = -1
            if own_t is not None:
                # Reverse-scan so the burst immediately preceding the combo is paired as own_bi,
                # rather than an earlier block_hard burst on the same tick.
                for bi in range(len(b) - 1, -1, -1):
                    if b[bi].get("k") == "burst" and abs(_safe_float(b[bi].get("t")) - own_t) <= OWN_BURST_WINDOW_S:
                        own_bi = bi
                        break
            seen_bb_sfx: set[int] = set()
            for bi, ev in enumerate(b):
                if ev.get("k") != "burst" or bi == own_bi:
                    continue
                d = ev.get("d")
                if not isinstance(d, dict):
                    continue
                if isinstance(d.get("slot"), int) and not isinstance(d.get("slot"), bool) and d["slot"] >= 0:
                    continue
                bt = _safe_float(ev.get("t"))
                sfxs: set[str] = set()
                bb_idxs: list[int] = []
                has_bb_float = False
                has_fxi = False
                for xi, x in enumerate(b):
                    if abs(_safe_float(x.get("t")) - bt) > STANDALONE_WINDOW_S:
                        continue
                    xd = x.get("d")
                    if not isinstance(xd, dict):
                        continue
                    if x.get("k") == "sfx" and isinstance(xd.get("n"), str):
                        sfxs.add(xd["n"])
                        if xd["n"] == "block_break":
                            bb_idxs.append(xi)
                    elif x.get("k") == "float" and xd.get("t") == "block broken!" and int(_safe_float(xd.get("s"), -1)) >= 0:
                        has_bb_float = True
                    elif x.get("k") == "fx_impact":
                        has_fxi = True
                opp_side = -last_side if last_side in (1, -1) else 0
                if "block_break" in sfxs:
                    if bb_idxs and all(xi in seen_bb_sfx for xi in bb_idxs):
                        continue
                    seen_bb_sfx.update(bb_idxs)
                    if not has_bb_float:
                        targets.append((ev, "block_break", opp_side))
                elif "block_hard" in sfxs:
                    targets.append((ev, "block", opp_side))
                elif "hit_soft" in sfxs and abs(_safe_float(d.get("s")) - CAROM_POWER) <= 0.01 and "block_soft" not in sfxs:
                    targets.append((ev, "carom", opp_side))
                elif has_fxi and not sfxs and abs(_safe_float(d.get("s")) - CAROM_POWER) <= 0.01:
                    targets.append((ev, "silent_block", opp_side))

        for ev in raw:
            if ev.get("k") == "combo":
                if seg_idx > 0:
                    scan_buf(buf, _safe_float(ev.get("t")))
                buf = []
                seg_idx += 1
                cd = ev.get("d")
                s_idx = int(_safe_float(cd.get("s"), -1)) if isinstance(cd, dict) else -1
                if 0 <= s_idx < n_slots:
                    last_side = slot_sides[s_idx]
            else:
                buf.append(ev)
        if segs_ev:
            scan_buf(buf, None)

    for ev in events:
        if not isinstance(ev, dict):
            continue
        k = ev.get("k")
        if k == "seat":
            continue
        if k == "point":
            if cur_rally:
                flush(cur_rally)
            cur_rally = []
            last_side = 0
        else:
            cur_rally.append(ev)
    if cur_rally:
        flush(cur_rally)
    return targets


def _resolve_standalone_burst_slots(
    read_frame: Any,
    n_frames: int,
    n_slots: int,
    slots: list[dict],
    events: list[dict],
    duration: float,
) -> bool:
    """Attach integer `d['slot']` to unattributed standalone block/carom bursts via random-access frames."""
    if n_frames <= 0 or n_slots <= 0:
        return False
    targets = _standalone_burst_targets(events, n_slots, slots)
    if not targets:
        return True
    slot_sides = [int(s.get("side", 0)) if isinstance(s, dict) else 0 for s in slots]
    t0 = read_frame(0)[0]
    t_end = read_frame(n_frames - 1)[0] if n_frames > 1 else t0
    span = t_end - t0
    fps = ((n_frames - 1) / span) if span > 1.0 else ((n_frames / duration) if duration > 1.0 else 30.0)
    for ev, kind, opp_side in targets:
        t_ev = _safe_float(ev.get("t"))
        if duration > 100.0 and abs(t_ev - duration) < 0.05:
            continue
        est = max(0, min(n_frames - 1, int(round((t_ev - t0) * fps))))
        ft = read_frame(est)[0]
        if abs(ft - t_ev) > 0.05:
            est = max(0, min(n_frames - 1, est + int(round((t_ev - ft) * fps))))
        if est < n_frames - 1 and read_frame(est)[0] < t_ev:
            est += 1
        base_fr = read_frame(max(0, est - 3))
        base_bh = [bool(int(base_fr[FRAME_HEADER_FLOATS + FRAME_PLAYER_FLOATS * s + V10_PLY_FLAGS]) & V10_F11_BLOCK_HIT) for s in range(n_slots)]
        base_stun = [float(base_fr[FRAME_HEADER_FLOATS + FRAME_PLAYER_FLOATS * s + V10_PLY_CONTACT_STUN]) for s in range(n_slots)]
        ev_p = ev["d"].get("p")
        use_ev_p = isinstance(ev_p, (list, tuple)) and len(ev_p) == 3
        lo, hi = max(0, est - 2), min(n_frames - 1, est + 4)
        best_slot, best_score = -1, float("inf")
        best_sig_any_slot, best_sig_any_d3, has_strong = -1, float("inf"), False
        y_off = CAROM_BODY_Y_OFFSET if kind == "carom" else BLK_HAND_Y_OFFSET
        for fi in range(lo, hi + 1):
            fr = read_frame(fi)
            if use_ev_p and kind == "block_break":
                bx, by, bz = float(ev_p[0]), float(ev_p[1]), float(ev_p[2])
            else:
                bx, by, bz = fr[2], fr[3], fr[4]
                if by < -50.0:
                    continue
            for s in range(n_slots):
                off = FRAME_HEADER_FLOATS + FRAME_PLAYER_FLOATS * s
                px, py, pz = fr[off], fr[off + 1], fr[off + 2]
                if py <= -10.0:
                    continue
                bh_now = bool(int(fr[off + V10_PLY_FLAGS]) & V10_F11_BLOCK_HIT)
                is_rise = bh_now and not base_bh[s]
                if bh_now:
                    base_bh[s] = True
                stun_now = float(fr[off + V10_PLY_CONTACT_STUN])
                is_stun_blk = stun_now >= BLK_STUN_MIN and base_stun[s] < BLK_BASE_STUN_MAX
                if stun_now >= BLK_STUN_MIN:
                    base_stun[s] = stun_now
                d3 = ((px - bx) ** 2 + (py + y_off - by) ** 2 + (pz - bz) ** 2) ** 0.5
                if use_ev_p and kind != "block_break":
                    d3_ev = ((px - float(ev_p[0])) ** 2 + (py + y_off - float(ev_p[1])) ** 2 + (pz - float(ev_p[2])) ** 2) ** 0.5
                    if d3_ev < d3:
                        d3 = d3_ev
                sig = is_rise or is_stun_blk
                if sig and d3 < best_sig_any_d3 and d3 <= BLK_HIT_SIG_ANY_SIDE_D3:
                    best_sig_any_d3, best_sig_any_slot = d3, s
                if opp_side and slot_sides[s] != opp_side:
                    continue
                if sig and d3 <= BLK_HIT_MAX_D3:
                    score = d3 - BLK_HIT_FLAG_BONUS - (BLK_STUN_BONUS if is_stun_blk else 0.0)
                    has_strong = True
                elif kind == "carom":
                    score = d3
                else:
                    score = d3 - (BLK_POSE_BONUS if py > BLK_AIR_MIN_Y else 0.0)
                if score < best_score:
                    best_score, best_slot = score, s
        if best_score > -5.0 and best_sig_any_slot >= 0:
            best_slot, has_strong = best_sig_any_slot, True
        if kind == "silent_block":
            if best_slot >= 0 and (has_strong or best_score < BLK_SILENT_MAX_SCORE):
                ev["d"]["slot"] = best_slot
                ev["d"]["_silent_blk"] = True
        elif best_slot >= 0:
            ev["d"]["slot"] = best_slot
    return True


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


def _parse_vbr_out(
    out: bytearray,
    keep_event_kinds: set[str] | frozenset[str] | None,
    meta_only: bool = False,
    keep_sfx_names: frozenset[str] | None = None,
    skip_d_kinds: frozenset[str] | None = None,
) -> tuple[dict, list[dict], list[dict]]:
    if len(out) < 8 or out[:4] != b"VBRP":
        raise ValueError("Bad VBRP magic")
    r = GodotVarReader(out, 8)
    meta = r.read_var()
    if meta_only:
        return meta, [], []
    slots = r.read_var()
    events = (
        r.read_events_filtered(keep_event_kinds, keep_sfx_names=keep_sfx_names, skip_d_kinds=skip_d_kinds)
        if keep_event_kinds is not None
        else r.read_var()
    )
    return meta, slots, events


def _decompress_vbr_block(comp: bytes | memoryview, budget: int) -> bytes:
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
    return chunk if not tail else chunk + tail


def _read_vbr_stream(
    f: Any,
    keep_event_kinds: set[str] | frozenset[str] | None = None,
    *,
    meta_only: bool = False,
    keep_sfx_names: frozenset[str] | None = None,
    skip_d_kinds: frozenset[str] | None = None,
    extract_snaps: bool = False,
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

    chunks: list[bytes] = []
    tot_len = 0
    target: int | None = None
    bi = 0
    while bi < bc:
        end_bi = min(bc, bi + max(1, (target - tot_len + bsize - 1) // bsize)) if target is not None else (bi + 1)
        bulk_len = 0
        for b_idx in range(bi, end_bi):
            cs = csizes[b_idx]
            if cs > MAX_VBR_COMP_BLOCK_BYTES:
                raise ValueError(f"GCPF block size {cs} exceeds limit {MAX_VBR_COMP_BLOCK_BYTES}")
            if remaining is not None and bulk_len + cs > remaining:
                raise ValueError(f"GCPF block size {cs} exceeds remaining stream ({remaining - bulk_len} bytes)")
            bulk_len += cs
        bulk = f.read(bulk_len)
        if len(bulk) != bulk_len:
            raise ValueError(f"Truncated GCPF block: got {len(bulk)} of {bulk_len} bytes")
        if remaining is not None:
            remaining -= bulk_len
        if end_bi == bi + 1:
            dec = _decompress_vbr_block(bulk, MAX_VBR_DECOMP_BYTES - tot_len)
            chunks.append(dec)
            tot_len += len(dec)
        else:
            mv = memoryview(bulk)
            off = 0
            for b_idx in range(bi, end_bi):
                cs = csizes[b_idx]
                dec = _decompress_vbr_block(mv[off : off + cs], MAX_VBR_DECOMP_BYTES - tot_len)
                chunks.append(dec)
                tot_len += len(dec)
                off += cs
        bi = end_bi
        if target is None and tot_len >= 12:
            joined = chunks[0] if len(chunks) == 1 else b"".join(chunks)
            target = _update_vbr_target(joined, None, meta_only=meta_only)
            chunks = [joined]
        if target is not None and tot_len >= target:
            break
    out = chunks[0] if len(chunks) == 1 else b"".join(chunks)
    events_end = target
    meta, slots, events = _parse_vbr_out(
        out, keep_event_kinds, meta_only=meta_only,
        keep_sfx_names=keep_sfx_names, skip_d_kinds=skip_d_kinds,
    )
    if (
        not meta_only
        and events_end is not None
        and (keep_event_kinds is None or "burst" in keep_event_kinds)
        and len(out) >= 8
        and struct.unpack_from("<I", out, 4)[0] == FRAME_VER_SUPPORTED
        and isinstance(slots, list)
        and slots
        and hasattr(f, "seekable")
        and f.seekable()
        and events_end + 4 <= total
    ):
        block_file_offs = [0] * bc
        acc_off = 16 + table_bytes
        for bi, cs in enumerate(csizes):
            block_file_offs[bi] = acc_off
            acc_off += cs
        blk_cache: dict[int, bytes] = {}

        def _get_blk(bi: int) -> bytes:
            cached = blk_cache.get(bi)
            if cached is not None:
                return cached
            f.seek(block_file_offs[bi], io.SEEK_SET)
            comp = f.read(csizes[bi])
            dec = _decompress_vbr_block(comp, MAX_VBR_DECOMP_BYTES)
            if len(blk_cache) >= 32:
                blk_cache.pop(next(iter(blk_cache)))
            blk_cache[bi] = dec
            return dec

        def _read_bytes(pos: int, length: int) -> bytes:
            if pos < len(out) and pos + length <= len(out):
                return out[pos : pos + length]
            buf = bytearray()
            cur = pos
            rem = length
            while rem > 0:
                bi = cur // bsize
                if bi >= bc:
                    raise ValueError("VBR frame read past end of blocks")
                blk = _get_blk(bi)
                inner = cur - bi * bsize
                take = min(rem, len(blk) - inner)
                if take <= 0:
                    raise ValueError("Truncated VBR frame block")
                buf.extend(blk[inner : inner + take])
                cur += take
                rem -= take
            return bytes(buf)

        cnt = _U32_U(_read_bytes(events_end, 4), 0)[0]
        stride = FRAME_HEADER_FLOATS + FRAME_PLAYER_FLOATS * len(slots)
        if cnt > 0 and cnt % stride == 0 and events_end + 4 + cnt * 4 == total:
            stride_bytes = stride * 4
            n_frames = cnt // stride
            f_start = events_end + 4
            frame_unpack = struct.Struct(f"<{stride}f").unpack
            frame_cache: dict[int, tuple[float, ...]] = {}

            def _read_frame(fi: int) -> tuple[float, ...]:
                fr = frame_cache.get(fi)
                if fr is not None:
                    return fr
                fr = frame_unpack(_read_bytes(f_start + fi * stride_bytes, stride_bytes))
                if len(frame_cache) >= 64:
                    frame_cache.pop(next(iter(frame_cache)))
                frame_cache[fi] = fr
                return fr

            if _resolve_standalone_burst_slots(
                _read_frame, n_frames, len(slots), slots, events, _safe_float(meta.get("duration"))
            ):
                meta["blk_attr"] = 2
                if extract_snaps:
                    import vbr_snaps
                    snaps_out = vbr_snaps.extract_snaps_from_frames(
                        _read_frame, n_frames, len(slots), events, _safe_float(meta.get("duration"))
                    )
                    meta["_snaps"] = snaps_out
                    if snaps_out:
                        meta["snap_ver"] = vbr_snaps.SNAP_VER_CURRENT
    return meta, slots, events


def read_vbr_meta_slots_events(
    raw: bytes, keep_event_kinds: set[str] | frozenset[str] | None = None, *,
    keep_sfx_names: frozenset[str] | None = None, skip_d_kinds: frozenset[str] | None = None, extract_snaps: bool = False,
) -> tuple[dict, list[dict], list[dict]]:
    return _read_vbr_stream(io.BytesIO(raw), keep_event_kinds, keep_sfx_names=keep_sfx_names, skip_d_kinds=skip_d_kinds, extract_snaps=extract_snaps)


def read_vbr_file_meta_slots_events(
    path: pathlib.Path, keep_event_kinds: set[str] | frozenset[str] | None = None, *,
    keep_sfx_names: frozenset[str] | None = None, skip_d_kinds: frozenset[str] | None = None, extract_snaps: bool = False,
) -> tuple[dict, list[dict], list[dict]]:
    with open(path, "rb") as f:
        return _read_vbr_stream(f, keep_event_kinds, keep_sfx_names=keep_sfx_names, skip_d_kinds=skip_d_kinds, extract_snaps=extract_snaps)


def read_vbr_match_and_pbp(
    source: pathlib.Path | bytes, match_kinds: set[str] | frozenset[str],
    pbp_kinds: set[str] | frozenset[str], keep_sfx_names: frozenset[str], skip_d_kinds: frozenset[str],
) -> tuple[dict, list[dict], list[dict], list[dict]]:
    """Parse a `.vbr` once for both match-only (`point`/`seat`) and PBP reconstruction."""
    fn = read_vbr_file_meta_slots_events if isinstance(source, pathlib.Path) else read_vbr_meta_slots_events
    meta, slots, events = fn(source, keep_event_kinds=pbp_kinds, keep_sfx_names=keep_sfx_names, skip_d_kinds=skip_d_kinds)
    return meta, slots, [e for e in events if e.get("k") in match_kinds], events


def read_vbr_file_meta(path: pathlib.Path) -> dict:
    """Read only the metadata dict from a `.vbr` file without decoding slots/events."""
    with open(path, "rb") as f:
        return _read_vbr_stream(f, meta_only=True)[0]
