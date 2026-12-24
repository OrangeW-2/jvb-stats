"""Spatial block context, near-drop handoff (A), and plane blow-by penalties (B) for Match Recaps."""

from __future__ import annotations

import hashlib
import math
from typing import Any

import numpy as np

BLK_SPD_LAM = 50.0
BLK_NET_Z_MAX = 2.8
BLK_ATT_X_MAX = 2.5
BLK_PLANE_X_MAX = 2.5
BLK_DROP_RADIUS_M = 4.0
BLK_MIN_AIR_Y = 0.05
BLK_PLANE_MIN_VZ = 0.5
BLK_PLANE_MAX_T = 2.5
BLK_MISS_MIN_SAMPLES = 20
BLK_SLOPE_MIN_SAMPLES = 50
_BLK_DROP_KINDS = frozenset({"attack", "tip", "dump"})


def _is_air_blocker(
    pl: list[Any],
    def_side: int,
    smap: dict[int, tuple[str, int]],
    flag_air: int,
    flag_dive_lock: int,
) -> tuple[str, float, float, float] | None:
    s_idx, sx, sy, sz, flags, _stam = pl
    info = smap.get(s_idx)
    if not info or info[1] != def_side:
        return None
    if not (flags & flag_air) or (flags & flag_dive_lock):
        return None
    sy_f, sz_f = float(sy), float(sz)
    if sy_f <= BLK_MIN_AIR_Y or abs(sz_f) >= BLK_NET_Z_MAX:
        return None
    return (info[0], float(sx), sy_f, sz_f)


def count_near_air_blockers(
    sn: list[Any],
    smap: dict[int, tuple[str, int]],
    att_side: int,
    bx: float,
) -> int:
    from vbr_spatial import SNAP_FLAG_AIR, SNAP_FLAG_DIVE_LOCK

    def_side = -att_side
    n = 0
    for pl in sn[9]:
        ab = _is_air_blocker(pl, def_side, smap, SNAP_FLAG_AIR, SNAP_FLAG_DIVE_LOCK)
        if ab is not None and abs(ab[1] - bx) < BLK_ATT_X_MAX:
            n += 1
    return n


def find_near_blocker_drop(
    r: dict[str, Any],
    c: dict[str, Any],
    snaps: list[list[Any]],
    snap_ts: list[float],
) -> str | None:
    """Return closest airborne net defender key for a terminal untouched drop inside 4 m (and closer than grounded defenders)."""
    from vbr_spatial import SNAP_FLAG_AIR, SNAP_FLAG_DIVE_LOCK, find_snap_at

    if c["kind"] not in _BLK_DROP_KINDS:
        return None
    smap = r.get("_slot_map")
    fp = r.get("floor_p")
    cp, ct = c.get("p"), c.get("t")
    if not smap or not isinstance(fp, (list, tuple)) or len(fp) != 3:
        return None
    if not isinstance(cp, (list, tuple)) or len(cp) != 3 or ct is None:
        return None
    fx, fz = float(fp[0]), float(fp[2])
    if (fz > 0.0) == (float(cp[2]) > 0.0):
        return None
    sn = find_snap_at(snaps, snap_ts, float(ct), "c")
    if sn is None:
        return None
    def_side = -int(c["side"])
    best_kp: str | None = None
    best_d = math.inf
    grd_d = math.inf
    for pl in sn[9]:
        info = smap.get(pl[0])
        if not info or info[1] != def_side:
            continue
        ab = _is_air_blocker(pl, def_side, smap, SNAP_FLAG_AIR, SNAP_FLAG_DIVE_LOCK)
        if ab is not None:
            d = math.hypot(ab[1] - fx, ab[3] - fz)
            if d < best_d:
                best_d = d
                best_kp = ab[0]
        elif not (pl[4] & SNAP_FLAG_AIR):
            d = math.hypot(float(pl[1]) - fx, float(pl[3]) - fz)
            if d < grd_d:
                grd_d = d
    if best_kp is not None and best_d < BLK_DROP_RADIUS_M and best_d <= grd_d:
        return best_kp
    return None


def _ball_x_at_z(cp: list[Any], cd: list[Any], target_z: float) -> float | None:
    vz = float(cd[2])
    if abs(vz) < BLK_PLANE_MIN_VZ:
        return None
    t = (target_z - float(cp[2])) / vz
    if t <= 0.0 or t > BLK_PLANE_MAX_T:
        return None
    return float(cp[0]) + float(cd[0]) * t


def _find_plane_blowby(
    sn: list[Any],
    smap: dict[int, tuple[str, int]],
    att_side: int,
    cp: list[Any],
    cd: list[Any],
) -> tuple[bool, str | None]:
    """Return `(has_near_air_blocker, closest_blowby_key_if_within_plane_band)`."""
    from vbr_spatial import SNAP_FLAG_AIR, SNAP_FLAG_DIVE_LOCK

    def_side = -att_side
    bx = float(cp[0])
    has_near = False
    best_dx = BLK_PLANE_X_MAX
    best_kp: str | None = None
    for pl in sn[9]:
        ab = _is_air_blocker(pl, def_side, smap, SNAP_FLAG_AIR, SNAP_FLAG_DIVE_LOCK)
        if ab is None or abs(ab[1] - bx) >= BLK_ATT_X_MAX:
            continue
        has_near = True
        x_at = _ball_x_at_z(cp, cd, ab[3])
        if x_at is not None:
            dx = abs(x_at - ab[1])
            if dx < best_dx:
                best_dx = dx
                best_kp = ab[0]
    return has_near, best_kp


def _med(xs: list[float]) -> float | None:
    if not xs:
        return None
    s = sorted(xs)
    n = len(s)
    return round(s[n // 2] if n % 2 else 0.5 * (s[n // 2 - 1] + s[n // 2]), 2)


def _fold_of_session(sname: str) -> int:
    return int(hashlib.md5(sname.encode()).hexdigest(), 16) % 5


def attach_match_role_spatial_ctx(
    sheets: dict[str, list[list[Any]]],
    match_to_sess_name: dict[int, str],
    sess_to_rallies: dict[str, list[tuple[int, dict[str, Any]]]],
    mmr_key_to_idx: dict[str, int],
    display_names: dict[str, str],
    a_claims: dict[tuple[int, int], tuple[str, float]] | None = None,
) -> None:
    """Speed-adjust touched Block EPA, apply A (near-drop handoff) & B (plane blow-by), and attach `row[21]` context."""
    from vbr_spatial import find_snap_at

    claims = a_claims or {}
    blk_samples: list[tuple[int, float, float]] = []
    open_samples: list[tuple[int, float]] = []
    miss_samples: list[tuple[int, float]] = []

    for sname, sr_list in sess_to_rallies.items():
        fold = _fold_of_session(sname)
        for ri, r in sr_list:
            cs = r["contacts"]
            w = r["winner_side"]
            L = len(cs)
            snaps = r["_snaps"]
            smap = r["_slot_map"]
            sts = [float(sn[0]) for sn in snaps]
            for j, c in enumerate(cs):
                ck = c["kind"]
                if ck == "block" and j > 0 and c.get("key") and not c["key"].startswith("CPU::"):
                    d0 = cs[j - 1].get("d")
                    if isinstance(d0, (list, tuple)) and len(d0) == 3:
                        spd = math.sqrt(float(d0[0]) ** 2 + float(d0[1]) ** 2 + float(d0[2]) ** 2)
                        blk_samples.append((fold, spd, 1.0 if c["side"] == w else 0.0))
                if ck == "attack" and c.get("touch_no") != 2:
                    cp, cd, ct = c.get("p"), c.get("d"), c.get("t")
                    if not isinstance(cp, (list, tuple)) or len(cp) != 3:
                        continue
                    if not isinstance(cd, (list, tuple)) or len(cd) != 3 or ct is None:
                        continue
                    sn = find_snap_at(snaps, sts, float(ct), "c")
                    if sn is None:
                        continue
                    att_side = int(c["side"])
                    def_side = -att_side
                    def_won = 1.0 if w == def_side else 0.0
                    has_near, blow_kp = _find_plane_blowby(sn, smap, att_side, cp, cd)
                    if not has_near:
                        open_samples.append((fold, def_won))
                    elif (ri, j) not in claims:
                        nxt = cs[j + 1] if j + 1 < L else None
                        is_blk = bool(nxt and nxt["side"] == def_side and nxt["kind"] == "block")
                        if not is_blk and blow_kp is not None:
                            miss_samples.append((fold, def_won))

    blk_slope_by_fold: dict[int, tuple[float, float]] = {}
    if len(blk_samples) >= BLK_SLOPE_MIN_SAMPLES:
        f_arr = np.array([x[0] for x in blk_samples], dtype=np.int32)
        s_arr = np.array([x[1] for x in blk_samples], dtype=np.float64)
        y_arr = np.array([x[2] for x in blk_samples], dtype=np.float64)
        for fold in range(5):
            tr = f_arr != fold
            if int(tr.sum()) < BLK_MISS_MIN_SAMPLES:
                blk_slope_by_fold[fold] = (float(s_arr.mean()), 0.0)
                continue
            mu_s = float(s_arr[tr].mean())
            sc = s_arr[tr] - mu_s
            beta = float(np.dot(sc, y_arr[tr] - float(y_arr[tr].mean())) / (float(np.dot(sc, sc)) + BLK_SPD_LAM))
            blk_slope_by_fold[fold] = (mu_s, beta)

    pen_b_by_fold: dict[int, float] = {}
    if len(open_samples) >= BLK_MISS_MIN_SAMPLES and len(miss_samples) >= BLK_MISS_MIN_SAMPLES:
        of_arr = np.array([x[0] for x in open_samples], dtype=np.int32)
        oy_arr = np.array([x[1] for x in open_samples], dtype=np.float64)
        mf_arr = np.array([x[0] for x in miss_samples], dtype=np.int32)
        my_arr = np.array([x[1] for x in miss_samples], dtype=np.float64)
        for fold in range(5):
            otr = of_arr != fold
            mtr = mf_arr != fold
            if int(otr.sum()) < BLK_MISS_MIN_SAMPLES or int(mtr.sum()) < BLK_MISS_MIN_SAMPLES:
                pen_b_by_fold[fold] = 0.0
            else:
                pen_b_by_fold[fold] = min(0.0, float(my_arr[mtr].mean()) - float(oy_arr[otr].mean()))

    for mi, sname in match_to_sess_name.items():
        sr_list = sess_to_rallies.get(sname)
        rows = sheets.get(str(mi))
        if not sr_list or not rows:
            continue
        unique_name_ident: dict[str, tuple[int, str]] = {}
        dup_names: set[str] = set()
        for row in rows:
            nm_r = str(row[0])
            ident_r = (int(row[1]), nm_r)
            if nm_r in unique_name_ident and unique_name_ident[nm_r] != ident_r:
                dup_names.add(nm_r)
            else:
                unique_name_ident[nm_r] = ident_r

        def _ident(kp: str) -> tuple[int, str]:
            nm_k = display_names.get(kp) or (f"Player …{kp[-4:]}" if kp.startswith("SID::") else kp.split("::", 1)[-1])
            midx = mmr_key_to_idx.get(kp, -1)
            if midx >= 0:
                return (midx, nm_k)
            return unique_name_ident[nm_k] if (nm_k not in dup_names and nm_k in unique_name_ident) else (-1, nm_k)

        fold = _fold_of_session(sname)
        mu_s, beta_s = blk_slope_by_fold.get(fold, (0.0, 0.0))
        pen_b = pen_b_by_fold.get(fold, 0.0)
        st_acc: dict[tuple[int, str], list[float]] = {}
        bl_acc: dict[tuple[int, str], list[Any]] = {}
        a_acc: dict[tuple[int, str], list[float]] = {}
        b_acc: dict[tuple[int, str], int] = {}
        tm_open: dict[int, list[int]] = {0: [0, 0], 1: [0, 0]}
        row_team = {(int(r[1]), str(r[0])): int(r[2]) for r in rows}

        for ri, r in sr_list:
            cs = r["contacts"]
            L = len(cs)
            snaps = r["_snaps"]
            smap = r["_slot_map"]
            sts = [float(sn[0]) for sn in snaps]
            for j, c in enumerate(cs):
                claim = claims.get((ri, j))
                if claim is not None:
                    blk_kp, drop_val = claim
                    if blk_kp and not blk_kp.startswith("CPU::"):
                        ak = _ident(blk_kp)
                        slot_a = a_acc.setdefault(ak, [0.0, 0.0])
                        slot_a[0] += 1.0
                        slot_a[1] -= float(drop_val)
                kp = c.get("key")
                ck = c["kind"]
                cp, cd, ct = c.get("p"), c.get("d"), c.get("t")
                if ck == "attack" and c.get("touch_no") != 2 and isinstance(cp, (list, tuple)) and len(cp) == 3 and ct is not None:
                    sn = find_snap_at(snaps, sts, float(ct), "c")
                    if sn is not None:
                        att_side = int(c["side"])
                        def_side = -att_side
                        if isinstance(cd, (list, tuple)) and len(cd) == 3:
                            has_near, blow_kp = _find_plane_blowby(sn, smap, att_side, cp, cd)
                        else:
                            has_near = count_near_air_blockers(sn, smap, att_side, float(cp[0])) > 0
                            blow_kp = None
                        if kp and not kp.startswith("CPU::"):
                            att_tm = row_team.get(_ident(kp))
                            if att_tm in (0, 1):
                                def_tm = 1 - att_tm
                                tm_open[def_tm][1] += 1
                                if not has_near:
                                    tm_open[def_tm][0] += 1
                        if claim is None and blow_kp is not None and not blow_kp.startswith("CPU::"):
                            nxt = cs[j + 1] if j + 1 < L else None
                            is_blk = bool(nxt and nxt["side"] == def_side and nxt["kind"] == "block")
                            if not is_blk:
                                bk = _ident(blow_kp)
                                b_acc[bk] = b_acc.get(bk, 0) + 1
                        if j > 0 and cs[j - 1]["side"] == c["side"] and cs[j - 1]["kind"] == "set" and cs[j - 1].get("t") is not None:
                            sp_k = cs[j - 1].get("key")
                            if sp_k and not sp_k.startswith("CPU::"):
                                st_acc.setdefault(_ident(sp_k), []).append(float(ct) - float(cs[j - 1]["t"]))
                if not kp or kp.startswith("CPU::"):
                    continue
                ik = _ident(kp)
                if ck == "block" and j > 0:
                    d0 = cs[j - 1].get("d")
                    if isinstance(d0, (list, tuple)) and len(d0) == 3:
                        spd = math.sqrt(float(d0[0]) ** 2 + float(d0[1]) ** 2 + float(d0[2]) ** 2)
                        ba = bl_acc.setdefault(ik, [0.0, []])
                        # Higher incoming speed lowers expected block win%, so credit positive adjustment above mean speed.
                        ba[0] += beta_s * (mu_s - spd)
                        ba[1].append(spd)

        for row in rows:
            ik = (int(row[1]), str(row[0]))
            ctx: dict[str, Any] = {}
            if row[7] is not None and (tempos := st_acc.get(ik)):
                ctx["st"] = [_med(tempos)]
            has_touch = row[11] is not None and (row[12] or 0) > 0
            a_entry = a_acc.get(ik)
            a_n = int(a_entry[0]) if a_entry else 0
            a_pen = float(a_entry[1]) if a_entry else 0.0
            b_n = b_acc.get(ik, 0)
            b_pen = b_n * pen_b
            if has_touch or a_n > 0 or b_n > 0:
                ba = bl_acc.get(ik) if has_touch else None
                raw_b = float(row[11]) if has_touch else None
                spd_adj = float(ba[0]) if (ba and ba[1]) else 0.0
                med_spd = _med(ba[1]) if (ba and ba[1]) else None
                row[11] = round((raw_b if raw_b is not None else 0.0) + spd_adj + a_pen + b_pen, 2)
                to = tm_open.get(int(row[2]), [0, 0])
                ctx["bl"] = [
                    round(raw_b, 2) if raw_b is not None else None,
                    med_spd, to[0], to[1], a_n, round(a_pen, 2), b_n, round(b_pen, 2),
                ]
            if ctx:
                while len(row) < 21:
                    row.append(None)
                row.append(ctx)
