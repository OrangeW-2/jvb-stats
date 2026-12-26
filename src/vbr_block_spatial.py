"""Spatial block context, gated near-drop handoff (A), and nonlinear incoming-speed expectation for Match Recaps."""

from __future__ import annotations

import hashlib
import math
from typing import Any

import numpy as np

import fast_ml

BLK_NL_ALPHA = 20.0
BLK_NET_Z_MAX = 2.8
BLK_ATT_X_MAX = 2.5
BLK_DROP_RADIUS_M = 3.5
BLK_DROP_MAX_T = 0.65
BLK_DROP_BEHIND_Z_MAX = 1.8
BLK_DROP_BEHIND_Y_MIN = 2.2
BLK_MIN_AIR_Y = 0.05
BLK_MIN_SAMPLES = 20
BLK_MODEL_MIN_SAMPLES = 50
BLK_DEFAULT_ATT_Y = 3.5
_PASS_PRECEDING_KINDS = frozenset({"receive", "dig", "bump", "shank", "carom"})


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
    """Return closest attacker-aligned airborne net defender for a fast attack drop near the net."""
    from vbr_spatial import BALL_FLOOR_Y, SNAP_FLAG_AIR, SNAP_FLAG_DIVE_LOCK, find_snap_at, is_valid_floor_p, predict_landing_xz

    if c["kind"] != "attack":
        return None
    smap = r.get("_slot_map")
    fp = r.get("floor_p")
    cp, cd, ct = c.get("p"), c.get("d"), c.get("t")
    if not smap or not isinstance(cp, (list, tuple)) or len(cp) != 3 or ct is None:
        return None
    if not is_valid_floor_p(fp, ref_z=float(cp[2])):
        return None
    if isinstance(cd, (list, tuple)) and len(cd) == 3:
        pred = predict_landing_xz(
            float(cp[0]), float(cp[1]), float(cp[2]),
            float(cd[0]), float(cd[1]), float(cd[2]),
            target_y=BALL_FLOOR_Y, kind="attack", is_float=False,
        )
        if pred is not None and pred[2] > BLK_DROP_MAX_T:
            return None
    sn = find_snap_at(snaps, snap_ts, float(ct), "c")
    if sn is None:
        return None
    fx, fz = float(fp[0]), float(fp[2])
    att_x = float(cp[0])
    def_side = -int(c["side"])
    best_ab: tuple[str, float, float, float] | None = None
    best_d = math.inf
    grd_d = math.inf
    for pl in sn[9]:
        info = smap.get(pl[0])
        if not info or info[1] != def_side:
            continue
        ab = _is_air_blocker(pl, def_side, smap, SNAP_FLAG_AIR, SNAP_FLAG_DIVE_LOCK)
        if ab is not None:
            if abs(ab[1] - att_x) >= BLK_ATT_X_MAX:
                continue
            d = math.hypot(ab[1] - fx, ab[3] - fz)
            if d < best_d:
                best_d = d
                best_ab = ab
        elif not (pl[4] & SNAP_FLAG_AIR):
            d = math.hypot(float(pl[1]) - fx, float(pl[3]) - fz)
            if d < grd_d:
                grd_d = d
    if best_ab is not None and best_d < BLK_DROP_RADIUS_M and best_d <= grd_d:
        # Reject drops landing well behind a full-apex blocker (backcourt coverage drop, not blocker fault).
        if abs(fz) > abs(best_ab[3]) + BLK_DROP_BEHIND_Z_MAX and best_ab[2] >= BLK_DROP_BEHIND_Y_MIN:
            return None
        return best_ab[0]
    return None


def _blk_nl_features(prev_c: dict[str, Any], spd: float) -> list[float]:
    pk = prev_c["kind"]
    is_a = 1.0 if pk == "attack" else 0.0
    is_t = 1.0 if pk in ("tip", "dump") else 0.0
    is_p = 1.0 if pk in _PASS_PRECEDING_KINDS else 0.0
    pt2 = 1.0 if prev_c.get("touch_no") == 2 else 0.0
    p0_pos = prev_c.get("p")
    att_y = float(p0_pos[1]) if (isinstance(p0_pos, (list, tuple)) and len(p0_pos) == 3) else BLK_DEFAULT_ATT_Y
    return [
        is_a,
        is_t,
        is_p,
        pt2,
        is_a * spd / 30.0,
        is_a * max(0.0, spd - 28.0) / 15.0,
        is_a * max(0.0, 22.0 - spd) / 15.0,
        att_y / 5.0,
    ]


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
    """Apply OOF nonlinear speed/kind/height touched Block EPA adjustment, Mech A handoff, and `row[21]` context."""
    from vbr_spatial import find_snap_at

    claims = a_claims or {}
    blk_samples: list[tuple[int, int, int, list[float], float]] = []

    for sname, sr_list in sess_to_rallies.items():
        fold = _fold_of_session(sname)
        for ri, r in sr_list:
            cs = r["contacts"]
            w = r["winner_side"]
            for j, c in enumerate(cs):
                if c["kind"] == "block" and j > 0 and c.get("key") and not c["key"].startswith("CPU::"):
                    p0 = cs[j - 1]
                    d0 = p0.get("d")
                    if isinstance(d0, (list, tuple)) and len(d0) == 3:
                        spd = math.sqrt(float(d0[0]) ** 2 + float(d0[1]) ** 2 + float(d0[2]) ** 2)
                        feat = _blk_nl_features(p0, spd)
                        blk_samples.append((fold, ri, j, feat, 1.0 if c["side"] == w else 0.0))

    blk_nl_adj: dict[tuple[int, int], float] = {}
    if len(blk_samples) >= BLK_MODEL_MIN_SAMPLES:
        f_arr = np.array([x[0] for x in blk_samples], dtype=np.int32)
        X_arr = np.array([x[3] for x in blk_samples], dtype=np.float64)
        y_arr = np.array([x[4] for x in blk_samples], dtype=np.float64)
        for fold in range(5):
            tr = f_arr != fold
            va = f_arr == fold
            if not va.any() or int(tr.sum()) < BLK_MIN_SAMPLES:
                continue
            mu_y = float(y_arr[tr].mean())
            w_nl, b_nl = fast_ml.ridge_solve_dense(X_arr[tr], y_arr[tr], alpha=BLK_NL_ALPHA, fit_intercept=True)
            pred_va = np.clip(X_arr[va] @ w_nl + b_nl, 0.05, 0.95)
            for loc_i, g_i in enumerate(np.flatnonzero(va)):
                _, ri, j, _, _ = blk_samples[int(g_i)]
                # Higher expected difficulty (lower predicted win%) credits a positive adjustment to the blocker.
                blk_nl_adj[(ri, j)] = mu_y - float(pred_va[loc_i])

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

        st_acc: dict[tuple[int, str], list[float]] = {}
        bl_acc: dict[tuple[int, str], list[Any]] = {}
        a_acc: dict[tuple[int, str], list[float]] = {}
        tm_open: dict[int, list[int]] = {0: [0, 0], 1: [0, 0]}
        row_team = {(int(r[1]), str(r[0])): int(r[2]) for r in rows}

        for ri, r in sr_list:
            cs = r["contacts"]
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
                cp, ct = c.get("p"), c.get("t")
                if ck == "attack" and c.get("touch_no") != 2 and isinstance(cp, (list, tuple)) and len(cp) == 3 and ct is not None:
                    sn = find_snap_at(snaps, sts, float(ct), "c")
                    if sn is not None:
                        att_side = int(c["side"])
                        has_near = count_near_air_blockers(sn, smap, att_side, float(cp[0])) > 0
                        if kp and not kp.startswith("CPU::"):
                            att_tm = row_team.get(_ident(kp))
                            if att_tm in (0, 1):
                                def_tm = 1 - att_tm
                                tm_open[def_tm][1] += 1
                                if not has_near:
                                    tm_open[def_tm][0] += 1
                        if j > 0 and cs[j - 1]["side"] == c["side"] and cs[j - 1]["kind"] == "set" and cs[j - 1].get("t") is not None:
                            sp_k = cs[j - 1].get("key")
                            if sp_k and not sp_k.startswith("CPU::"):
                                st_acc.setdefault(_ident(sp_k), []).append(float(ct) - float(cs[j - 1]["t"]))
                if not kp or kp.startswith("CPU::"):
                    continue
                if ck == "block" and j > 0:
                    d0 = cs[j - 1].get("d")
                    if isinstance(d0, (list, tuple)) and len(d0) == 3:
                        spd = math.sqrt(float(d0[0]) ** 2 + float(d0[1]) ** 2 + float(d0[2]) ** 2)
                        ik = _ident(kp)
                        ba = bl_acc.setdefault(ik, [0.0, []])
                        ba[0] += blk_nl_adj.get((ri, j), 0.0)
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
            if has_touch or a_n > 0:
                ba = bl_acc.get(ik) if has_touch else None
                raw_b = float(row[11]) if has_touch else None
                spd_adj = float(ba[0]) if (ba and ba[1]) else 0.0
                med_spd = _med(ba[1]) if (ba and ba[1]) else None
                row[11] = round((raw_b if raw_b is not None else 0.0) + spd_adj + a_pen, 2)
                to = tm_open.get(int(row[2]), [0, 0])
                ctx["bl"] = [
                    round(raw_b, 2) if raw_b is not None else None,
                    med_spd, to[0], to[1], a_n, round(a_pen, 2), 0, 0.0,
                ]
            if ctx:
                while len(row) < 21:
                    row.append(None)
                row.append(ctx)
