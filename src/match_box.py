"""Per-match box-score counts (`bx`) and team won/direct/error totals (`tw`, `td`, `te`)."""

from __future__ import annotations

from collections import defaultdict
import math
from typing import Any

import numpy as np

import pbp_arrays as pa

BX_LEN = 26
EP_CATS = 7
BOX_DEF_KINDS = ("receive", "dig", "bump", "shank", "carom")
SELF_FAULT_REASONS = {"line fault", "illegal attack on serve", "serve foul", "foot fault"}
FAULT_REASONS = SELF_FAULT_REASONS | {"four touches"}
OPEN_DROP_GRAVITY = -11.13
OPEN_DROP_FLOOR_Y = 0.30
OPEN_DROP_MIN_APEX_M = 4.0
OPEN_DROP_MIN_FLIGHT_S = 1.10

ROLE_KEYS: tuple[str, ...] = ("set", "spk", "lib")
# Empirical per-rally touch rates for (sets, swings, blocks, receives, digs, other_def).
ROLE_POISSON_RATES: tuple[tuple[float, ...], ...] = (
    (0.75, 0.065, 0.030, 0.010, 0.028, 0.140),
    (0.080, 0.300, 0.026, 0.100, 0.065, 0.135),
    (0.060, 0.085, 0.004, 0.100, 0.125, 0.145),
)
_ROLE_LOG_RATES: tuple[tuple[float, ...], ...] = tuple(
    tuple(math.log(v) for v in row) for row in ROLE_POISSON_RATES
)
_ROLE_SUM_RATES: tuple[float, ...] = tuple(sum(row) for row in ROLE_POISSON_RATES)
_ROLE_TIE_EPS = 1e-12


def _is_open_def_drop_scalar(c: dict, rsn: str, hw: float, hl: float) -> bool:
    """Return True if a terminal defensive loss was a high, playable in-bounds pop left untouched."""
    if rsn != "":
        return False
    p = c.get("p")
    d = c.get("d")
    if isinstance(p, (list, tuple)) and len(p) == 3 and isinstance(d, (list, tuple)) and len(d) == 3:
        px, py, pz = float(p[0]), float(p[1]), float(p[2])
        vx, vy, vz = float(d[0]), float(d[1]), float(d[2])
        if all(math.isfinite(v) for v in (px, py, pz, vx, vy, vz)):
            if vy <= 0.0:
                return False
            apex_y = py + (vy * vy) / (-2.0 * OPEN_DROP_GRAVITY)
            if apex_y < OPEN_DROP_MIN_APEX_M:
                return False
            disc = vy * vy - 2.0 * OPEN_DROP_GRAVITY * (py - OPEN_DROP_FLOOR_Y)
            if disc < 0.0:
                return False
            t_fl = (-vy - math.sqrt(disc)) / OPEN_DROP_GRAVITY
            if t_fl < OPEN_DROP_MIN_FLIGHT_S:
                return False
            lx = px + vx * t_fl
            lz = pz + vz * t_fl
            own_sgn = 1.0 if pz >= 0.0 else -1.0
            z_land = lz * own_sgn
            return abs(lx) <= hw and 0.0 <= z_land <= hl
    return c.get("kind") == "bump"


def _open_def_drop_mask_packed(
    p: pa.PackedRallies,
    cidx: np.ndarray,
    c_rally: np.ndarray,
    ck: np.ndarray,
    bump_id: int,
    c_has_rsn: np.ndarray,
) -> np.ndarray:
    """Vectorized parity check matching `_is_open_def_drop_scalar`."""
    n = cidx.size
    out = np.zeros(n, dtype=bool)
    inb = ~c_has_rsn
    if not inb.any():
        return out
    has_c = p.c_has_coord[cidx] if p.c_has_coord is not None and p.c_has_coord.size else np.zeros(n, dtype=bool)
    no_c_inb = inb & (~has_c)
    if no_c_inb.any():
        out[no_c_inb] = ck[no_c_inb] == bump_id
    sp_inb = inb & has_c
    if sp_inb.any():
        si = cidx[sp_inb]
        sr = c_rally[sp_inb]
        px, py, pz = p.c_px[si], p.c_py[si], p.c_pz[si]
        vx, vy, vz = p.c_vx[si], p.c_vy[si], p.c_vz[si]
        hw = np.where(np.isfinite(p.r_hw[sr]), p.r_hw[sr], np.where(p.r_is_5v5[sr], 7.3, 7.0))
        hl = np.where(np.isfinite(p.r_hl[sr]), p.r_hl[sr], np.where(p.r_is_5v5[sr], 13.2, 12.8))
        apex_y = py + np.where(vy > 0.0, (vy * vy) / (-2.0 * OPEN_DROP_GRAVITY), 0.0)
        disc = vy * vy - 2.0 * OPEN_DROP_GRAVITY * (py - OPEN_DROP_FLOOR_Y)
        ok_d = (vy > 0.0) & (apex_y >= OPEN_DROP_MIN_APEX_M) & (disc >= 0.0)
        t_fl = np.where(ok_d, (-vy - np.sqrt(np.maximum(disc, 0.0))) / OPEN_DROP_GRAVITY, 0.0)
        lx = px + vx * t_fl
        lz = pz + vz * t_fl
        z_land = lz * np.where(pz >= 0.0, 1.0, -1.0)
        out[sp_inb] = ok_d & (t_fl >= OPEN_DROP_MIN_FLIGHT_S) & (np.abs(lx) <= hw) & (z_land >= 0.0) & (z_land <= hl)
    return out


def _round_ep_to_total(sums, counts: list[int], target: float) -> list[float]:
    raw_tot = float(sum(float(v) for v in sums))
    tgt = float(target)
    if not (math.isfinite(raw_tot) and math.isfinite(tgt)) or abs(raw_tot - tgt) > 0.02:
        raise ValueError(f"EPA breakdown sum {raw_tot!r} does not match Match EPA {tgt!r}")
    vals = [0.0 if int(counts[k]) == 0 else round(float(sums[k]), 2) for k in range(EP_CATS)]
    diff = round(tgt - sum(vals), 2)
    if diff != 0.0:
        nz = [k for k in range(EP_CATS) if counts[k] > 0]
        if nz:
            pick = max(nz, key=lambda k: (abs(float(sums[k])), counts[k]))
            vals[pick] = round(vals[pick] + diff, 2)
    return [0.0 if v == 0.0 else v for v in vals]


def _human_pid_mask(p: pa.PackedRallies) -> np.ndarray:
    mask = p.pid_hum
    if mask is None:
        mask = np.array([bool(k) and not k.startswith("CPU::") for k in p.pid_keys], dtype=bool)
        p.pid_hum = mask
    return mask


def attach_match_box_counts(
    sheets: dict[str, list[list]],
    match_to_sess_name: dict[int, str],
    matches: list,
    rallies: list[dict],
    mmr_key_to_idx: dict[str, int],
    display_names: dict[str, str],
    oof_std_epas: list[list[float]] | None = None,
) -> None:
    """Attach compact per-player box counts (`bx`), EPA breakdown (`ep`), and team totals (`tw`, `td`, `te`) into `row[21]`."""
    sess_to_matches: dict[str, list[int]] = defaultdict(list)
    for mi, sname in match_to_sess_name.items():
        if sheets.get(str(mi)):
            sess_to_matches[sname].append(mi)
    if not sess_to_matches:
        return
    rallies_by_sess: dict[str, list[tuple[int, dict]]] = defaultdict(list)
    for ri, r in enumerate(rallies):
        sn = r.get("session", "")
        if sn in sess_to_matches:
            rallies_by_sess[sn].append((ri, r))

    def_kinds = set(BOX_DEF_KINDS)
    direct_kinds = pa.ATTACK_KINDS | {"block", "serve"}
    # bx indices: 0=kill,1=att,2=att_err,3=stuffed,4=t2_kill,5=t2_n,6=t2_err,
    # 7=other_kill,8=stuff,9=blk,10=ace,11=srv,12=srv_err,13=rcv,14=dig,15=def,16=def_err,
    # 17=hit_err,18=set_err,19=other_err,20=open_def_drop,21=set_n,22=set_ast,23=set_tma
    # ep indices: 0..6 = [atk, t2, set, blk, srv, def, oth] EPA sums; 7..13 = matching touch counts
    for sname, mis in sess_to_matches.items():
        rs = rallies_by_sess.get(sname)
        if not rs or not any(r.get("contacts") for _, r in rs):
            continue
        for mi in mis:
            rows = sheets.get(str(mi))
            if not rows:
                continue
            m = matches[mi]
            ta_set, tb_set = set(m.team_a), set(m.team_b)
            # Identify designated setters per team (>= 4 human 2nd-touch sets and >= 40% team share),
            # matching find_designated_sets in role_fast.py.
            pk_ab_set2: dict[str, list[int]] = defaultdict(lambda: [0, 0])
            side_set2: list[int] = [0, 0]
            r_side_ab: list[tuple[int, int]] = []
            for _, r in rs:
                tp, tn = r["team_pos"], r["team_neg"]
                a_hit = sum(1 for k in tp if k in ta_set) + sum(1 for k in tn if k in tb_set)
                b_hit = sum(1 for k in tp if k in tb_set) + sum(1 for k in tn if k in ta_set)
                pos_ab = 0 if a_hit >= b_hit else 1
                neg_ab = 1 - pos_ab
                r_side_ab.append((pos_ab, neg_ab))
                for c in r["contacts"]:
                    if c.get("touch_no") == 2 and c.get("kind") == "set":
                        pk = c.get("key")
                        sd = c.get("side")
                        if pk and not pk.startswith("CPU::") and sd in (1, -1):
                            ab = pos_ab if sd == 1 else neg_ab
                            side_set2[ab] += 1
                            pk_ab_set2[pk][ab] += 1
            desig_set = {
                pk for pk, (v0, v1) in pk_ab_set2.items()
                if (v0 >= 4 and v0 >= 0.4 * max(1, side_set2[0]))
                or (v1 >= 4 and v1 >= 0.4 * max(1, side_set2[1]))
            }
            row_by_id: dict[tuple[int, str], list] = {(int(r[1]), str(r[0])): r for r in rows}
            bx_map: dict[tuple[int, str], list[int]] = {}
            ep_map: dict[tuple[int, str], tuple[list[float], list[int]]] = {}
            tw = [0, 0]
            td = [0, 0]
            te = [0, 0]
            for (ri, r), (pos_ab, neg_ab) in zip(rs, r_side_ab):
                cs = r["contacts"]
                if not cs:
                    continue
                ep_ri = oof_std_epas[ri] if oof_std_epas is not None else None
                if ep_ri is not None and len(ep_ri) != len(cs):
                    raise ValueError(f"EPA length mismatch for rally {ri}: {len(ep_ri)} != {len(cs)}")
                Lc = len(cs)
                w_side = r["winner_side"]
                w_ab = pos_ab if w_side == 1 else neg_ab
                tw[w_ab] += 1
                rsn = r.get("reason", "") or ""
                is_fault_r = rsn in FAULT_REASONS
                is_srv_foul = rsn == "serve foul"
                has_rsn = bool(rsn)
                block_ok = bool(r.get("block_ok", r.get("src", "archive") != "vbr"))
                last_c = cs[-1]
                last_k = last_c.get("kind")
                if (
                    (not is_fault_r)
                    and last_c.get("side") == w_side
                    and last_k in direct_kinds
                    and (last_k != "block" or block_ok)
                ):
                    td[w_ab] += 1
                rally_had_err = False
                for i, c in enumerate(cs):
                    k = c.get("kind")
                    sd = c.get("side")
                    valid_sd = sd in (1, -1)
                    is_last = i == Lc - 1
                    is_pen = i == Lc - 2
                    won = sd == w_side
                    prev_same = i > 0 and valid_sd and cs[i - 1].get("side") == sd
                    prev_is_srv = i > 0 and cs[i - 1].get("kind") == "serve"
                    next_same = (i + 1 < Lc) and valid_sd and cs[i + 1].get("side") == sd
                    srv_foul_followup = prev_same and prev_is_srv and is_srv_foul

                    # Mutually exclusive self-inflicted errors (at most 1 per rally across all contacts).
                    err_srv = (k == "serve") and valid_sd and (not won) and (
                        (is_last and not srv_foul_followup) or (is_pen and next_same and is_srv_foul)
                    )
                    err_other = (
                        is_last and valid_sd and (not won) and (k != "serve") and (not srv_foul_followup)
                        and (is_fault_r or (k in def_kinds and prev_same))
                    )
                    err_hit = (
                        is_last and valid_sd and (not won) and (not is_fault_r) and (not srv_foul_followup)
                        and (k in pa.ATTACK_KINDS)
                        and (prev_same or c.get("touch_no", 0) >= 2 or has_rsn)
                    )
                    err_set = (
                        is_last and valid_sd and (not won) and (not is_fault_r) and (not srv_foul_followup)
                        and (k == "set") and (prev_same or c.get("touch_no", 0) >= 2)
                    )
                    if err_srv or err_hit or err_set or err_other:
                        te[pos_ab if sd == 1 else neg_ab] += 1
                        rally_had_err = True

                    pk = c.get("key")
                    if not pk or pk.startswith("CPU::"):
                        continue
                    nm = display_names.get(pk) or (f"Player …{pk[-4:]}" if pk.startswith("SID::") else pk.split("::", 1)[-1])
                    ik = (mmr_key_to_idx.get(pk, -1), nm)
                    if ik not in row_by_id:
                        continue
                    bx = bx_map.get(ik)
                    if bx is None:
                        bx = [0] * BX_LEN
                        bx_map[ik] = bx
                    is_2t = c.get("touch_no") == 2 and k in pa.SETTER_OFFENSE_KINDS and pk in desig_set
                    if ep_ri is not None:
                        if is_2t:
                            ep_k = 1
                        elif k in pa.ATTACK_KINDS:
                            ep_k = 0
                        elif k == "set":
                            ep_k = 2
                        elif k == "block":
                            ep_k = 3
                        elif k == "serve":
                            ep_k = 4
                        elif k in def_kinds:
                            ep_k = 5
                        else:
                            ep_k = 6
                        ep_entry = ep_map.get(ik)
                        if ep_entry is None:
                            ep_entry = ([0.0] * EP_CATS, [0] * EP_CATS)
                            ep_map[ik] = ep_entry
                        ep_entry[0][ep_k] += float(ep_ri[i])
                        ep_entry[1][ep_k] += 1
                    if is_2t:
                        bx[5] += 1
                        if is_last and won and not is_fault_r:
                            bx[4] += 1
                        elif (is_last and not won) or (i + 1 == Lc - 1 and cs[i + 1].get("side") != sd and cs[i + 1].get("kind") == "block" and not won):
                            bx[6] += 1
                    elif k in pa.ATTACK_KINDS:
                        bx[1] += 1
                        if is_last and won and not is_fault_r:
                            bx[0] += 1
                        elif err_hit:
                            bx[2] += 1
                        elif i + 1 == Lc - 1 and cs[i + 1].get("side") != sd and cs[i + 1].get("kind") == "block" and not won:
                            bx[3] += 1
                    elif k == "set":
                        bx[21] += 1
                        if valid_sd and i + 1 < Lc and cs[i + 1].get("side") == sd and cs[i + 1].get("kind") in pa.ATTACK_KINDS:
                            bx[23] += 1
                            rem_l = Lc - i - 2
                            opp_a = sum(1 for x in cs[i + 2 :] if x.get("side") != sd)
                            if rem_l - opp_a == 0 and opp_a <= 1 and won:
                                bx[22] += 1
                    elif k == "block" and block_ok:
                        bx[9] += 1
                        if is_last and won and not is_fault_r:
                            bx[8] += 1
                    elif k == "serve":
                        bx[11] += 1
                        if is_last and won and not is_fault_r:
                            bx[10] += 1
                    elif k in def_kinds:
                        bx[15] += 1
                        if k == "receive":
                            bx[13] += 1
                        elif k == "dig":
                            bx[14] += 1
                        if is_last and not won:
                            hw_r = float(r.get("half_w") or (7.3 if m.mode == "5v5" else 7.0))
                            hl_r = float(r.get("half_l") or (13.2 if m.mode == "5v5" else 12.8))
                            if _is_open_def_drop_scalar(c, rsn, hw_r, hl_r):
                                bx[20] += 1
                            else:
                                bx[16] += 1
                    if err_srv:
                        bx[12] += 1
                    elif err_hit:
                        bx[17] += 1
                    elif err_set:
                        bx[18] += 1
                    elif err_other:
                        bx[19] += 1
                if (not rally_had_err) and is_fault_r:
                    te[1 - w_ab] += 1
            for row_i, row in enumerate(rows):
                ik = (int(row[1]), str(row[0]))
                bx = bx_map.get(ik)
                ep_raw = ep_map.get(ik)
                has_ep = ep_raw is not None and sum(ep_raw[1]) > 0
                if bx is None and not has_ep and row_i != 0:
                    continue
                while len(row) < 22:
                    row.append(None)
                ctx = row[21] if isinstance(row[21], dict) else {}
                if bx is not None:
                    ctx["bx"] = bx
                if has_ep:
                    ctx["ep"] = _round_ep_to_total(ep_raw[0], ep_raw[1], float(row[4] or 0.0)) + ep_raw[1]
                if row_i == 0:
                    ctx["tw"] = tw
                    ctx["td"] = td
                    ctx["te"] = te
                row[21] = ctx


def _in_sorted_i64(sorted_arr: np.ndarray, values: np.ndarray) -> np.ndarray:
    n = int(sorted_arr.size)
    if n == 0:
        return np.zeros(values.shape, dtype=bool)
    flat = values.ravel()
    idx = np.searchsorted(sorted_arr, flat)
    clipped = np.minimum(idx, n - 1)
    return ((idx < n) & (sorted_arr[clipped] == flat)).reshape(values.shape)


def attach_match_box_counts_packed(
    sheets: dict[str, list[list]],
    match_to_sess_name: dict[int, str],
    matches: list,
    p: pa.PackedRallies,
    mmr_key_to_idx: dict[str, int],
    display_names: dict[str, str],
    epas_flat: np.ndarray | None = None,
    r_epa_xfer: np.ndarray | None = None,
) -> None:
    """Single-pass globalized per-match box-count and EPA-breakdown attachment over PackedRallies."""
    sess_to_id = {s: i for i, s in enumerate(p.sess_names)}
    sess_to_matches: dict[int, list[int]] = defaultdict(list)
    for mi, sname in match_to_sess_name.items():
        if sheets.get(str(mi)) and sname in sess_to_id:
            sess_to_matches[sess_to_id[sname]].append(mi)
    if not sess_to_matches or p.n_r == 0 or p.n_c == 0:
        return
    if epas_flat is not None and len(epas_flat) != p.n_c:
        raise ValueError(f"epas_flat length {len(epas_flat)} != packed contacts {p.n_c}")

    # Partition into disjoint 1-to-1 batches (production is always a single batch of all matches).
    max_mult = max(len(v) for v in sess_to_matches.values())
    batches: list[list[tuple[int, int]]] = [[] for _ in range(max_mult)]
    for si, mis in sess_to_matches.items():
        for bi, mi in enumerate(mis):
            batches[bi].append((si, mi))

    k2id = p.kind_to_id
    set_id = k2id.get("set", -1)
    blk_id = k2id.get("block", -1)
    srv_id = k2id.get("serve", -1)
    rcv_id = k2id.get("receive", -1)
    dig_id = k2id.get("dig", -1)
    bump_id = k2id.get("bump", -1)
    n_k = len(p.kinds)
    set_off_k = np.zeros(n_k, dtype=bool)
    for kn in pa.SETTER_OFFENSE_KINDS:
        if kn in k2id:
            set_off_k[k2id[kn]] = True
    att_k = np.zeros(n_k, dtype=bool)
    for kn in pa.ATTACK_KINDS:
        if kn in k2id:
            att_k[k2id[kn]] = True
    def_k = np.zeros(n_k, dtype=bool)
    for kn in BOX_DEF_KINDS:
        if kn in k2id:
            def_k[k2id[kn]] = True
    dir_k = np.zeros(n_k, dtype=bool)
    for kn in (pa.ATTACK_KINDS | {"block", "serve"}):
        if kn in k2id:
            dir_k[k2id[kn]] = True

    n_rsn = max(1, len(p.r_reason_names))
    rsn_fault = np.array([rn in FAULT_REASONS for rn in p.r_reason_names], dtype=bool) if p.r_reason_names else np.zeros(n_rsn, dtype=bool)
    rsn_srv_foul = np.array([rn == "serve foul" for rn in p.r_reason_names], dtype=bool) if p.r_reason_names else np.zeros(n_rsn, dtype=bool)
    rsn_nonempty = np.array([bool(rn) for rn in p.r_reason_names], dtype=bool) if p.r_reason_names else np.zeros(n_rsn, dtype=bool)

    n_pid = p.n_pid
    pid_hum = _human_pid_mask(p)
    pid_ident = [
        (mmr_key_to_idx.get(pk, -1), display_names.get(pk) or (f"Player …{pk[-4:]}" if pk.startswith("SID::") else pk.split("::", 1)[-1]))
        for pk in p.pid_keys
    ]
    n_sess = len(p.sess_names)
    k2p = p.key_to_pid
    epas_arr = np.asarray(epas_flat, dtype=np.float64) if epas_flat is not None else None

    for batch in batches:
        n_m = len(batch)
        if n_m == 0:
            continue
        sess_to_lm = np.full(n_sess, -1, dtype=np.int32)
        lm_to_mi = np.empty(n_m, dtype=np.int32)
        ta_k_list: list[int] = []
        tb_k_list: list[int] = []
        for lm, (si, mi) in enumerate(batch):
            sess_to_lm[si] = lm
            lm_to_mi[lm] = mi
            m = matches[mi]
            base_k = lm * n_pid
            for k in m.team_a:
                if (pid := k2p.get(k)) is not None:
                    ta_k_list.append(base_k + pid)
            for k in m.team_b:
                if (pid := k2p.get(k)) is not None:
                    tb_k_list.append(base_k + pid)

        r_lm_all = sess_to_lm[p.r_sess]
        r_sel = np.flatnonzero((r_lm_all >= 0) & (p.r_lens > 0))
        if r_sel.size == 0:
            continue
        r_lm = r_lm_all[r_sel]

        ta_keys = pa.unique_sorted(np.asarray(ta_k_list, dtype=np.int64)) if ta_k_list else np.empty(0, dtype=np.int64)
        tb_keys = pa.unique_sorted(np.asarray(tb_k_list, dtype=np.int64)) if tb_k_list else np.empty(0, dtype=np.int64)
        tp_s = p.tp_pad[r_sel]
        tn_s = p.tn_pad[r_sel]
        sids = np.arange(tp_s.shape[1], dtype=np.int32)[None, :]
        tp_v = sids < p.tp_len_pad[r_sel][:, None]
        tn_v = sids < p.tn_len_pad[r_sel][:, None]
        base_r = r_lm.astype(np.int64)[:, None] * n_pid
        tp_k = base_r + tp_s
        tn_k = base_r + tn_s
        a_hit = (tp_v & _in_sorted_i64(ta_keys, tp_k)).sum(axis=1) + (tn_v & _in_sorted_i64(tb_keys, tn_k)).sum(axis=1)
        b_hit = (tp_v & _in_sorted_i64(tb_keys, tp_k)).sum(axis=1) + (tn_v & _in_sorted_i64(ta_keys, tn_k)).sum(axis=1)
        pos_ab_sel = np.where(a_hit >= b_hit, 0, 1).astype(np.int8)
        r_pos_ab = np.zeros(p.n_r, dtype=np.int8)
        r_pos_ab[r_sel] = pos_ab_sel

        c_lm_all = r_lm_all[p.c_rally]
        cidx = np.flatnonzero(c_lm_all >= 0)
        if cidx.size == 0:
            continue
        c_lm = c_lm_all[cidx]
        c_rally = p.c_rally[cidx]
        ck = p.c_kind[cidx]
        cs = p.c_side[cidx]
        ct = p.c_touch[cidx]
        cpid = p.c_pid[cidx]
        clast = p.c_is_last[cidx]
        cpen = p.c_is_penult[cidx]
        cwon = p.c_won[cidx] == 1.0
        cnxt_s = p.c_next_side[cidx]
        cnxt_k = p.c_next_kind[cidx]
        c_hum = (cpid >= 0) & pid_hum[np.clip(cpid, 0, n_pid - 1)]
        c_blk_ok = p.r_block_ok[c_rally]
        c_valid_sd = (cs == 1) | (cs == -1)
        c_pos = p.c_pos[cidx]
        has_prev = c_pos > 0
        c_prev_same = has_prev & c_valid_sd & (p.c_prev_side[cidx] == cs)
        c_prev_srv = has_prev & (p.c_prev_kind[cidx] == srv_id)
        c_next_same = (~clast) & c_valid_sd & (cnxt_s == cs)
        c_rsn = p.r_reason_id[c_rally]
        c_fault = rsn_fault[c_rsn]
        c_srv_foul = rsn_srv_foul[c_rsn]
        c_has_rsn = rsn_nonempty[c_rsn]
        c_srv_foul_followup = c_prev_same & c_prev_srv & c_srv_foul

        c_err_srv = (ck == srv_id) & c_valid_sd & (~cwon) & (
            (clast & (~c_srv_foul_followup)) | (cpen & c_next_same & c_srv_foul)
        )
        c_err_other = (
            clast & c_valid_sd & (~cwon) & (ck != srv_id) & (~c_srv_foul_followup)
            & (c_fault | (def_k[ck] & c_prev_same))
        )
        c_err_hit = (
            clast & c_valid_sd & (~cwon) & (~c_fault) & (~c_srv_foul_followup)
            & att_k[ck] & (c_prev_same | (ct >= 2) | c_has_rsn)
        )
        r_stag = getattr(p, "r_serr_tag", None)
        c_is_whiff_set = (
            (r_stag[c_rally] == 1) & clast & (ck == set_id) & (ct == 2) & (~cwon)
            if (r_stag is not None and r_stag.size == p.n_r)
            else np.zeros(cidx.size, dtype=bool)
        )
        c_err_set = (
            clast & c_valid_sd & (~cwon) & (~c_fault) & (~c_srv_foul_followup)
            & (ck == set_id) & (c_prev_same | (ct >= 2)) & (~c_is_whiff_set)
        )
        c_self_err = c_err_srv | c_err_hit | c_err_set | c_err_other

        c_ab = np.where(cs == 1, r_pos_ab[c_rally], 1 - r_pos_ab[c_rally]).astype(np.int32)

        # Team totals (tw, td, te) across all matched matches in one pass.
        r_last_c = p.r_ends[r_sel] - 1
        r_w = p.r_win[r_sel]
        r_fault_hc = rsn_fault[p.r_reason_id[r_sel]]
        r_last_k = p.c_kind[r_last_c]
        r_last_is_dir = (
            (~r_fault_hc)
            & (p.c_side[r_last_c] == r_w)
            & dir_k[r_last_k]
            & ((r_last_k != blk_id) | p.r_block_ok[r_sel])
        )
        r_has_self_err = np.zeros(p.n_r, dtype=bool)
        if c_self_err.any():
            r_has_self_err[c_rally[c_self_err]] = True
        r_unattr_fault_hc = (~r_has_self_err[r_sel]) & r_fault_hc

        w_ab = np.where(r_w == 1, pos_ab_sel, 1 - pos_ab_sel).astype(np.int32)
        l_ab = 1 - w_ab
        r_w_bin = r_lm * 2 + w_ab
        r_l_bin = r_lm * 2 + l_ab
        tw_all = np.bincount(r_w_bin, minlength=2 * n_m).reshape(n_m, 2)
        td_all = np.bincount(r_w_bin[r_last_is_dir], minlength=2 * n_m).reshape(n_m, 2) if r_last_is_dir.any() else np.zeros((n_m, 2), dtype=np.int64)
        te_all = (
            np.bincount((c_lm[c_self_err] * 2 + c_ab[c_self_err]), minlength=2 * n_m).reshape(n_m, 2)
            if c_self_err.any() else np.zeros((n_m, 2), dtype=np.int64)
        )
        if r_unattr_fault_hc.any():
            te_all += np.bincount(r_l_bin[r_unattr_fault_hc], minlength=2 * n_m).reshape(n_m, 2)
        # Keep team self-error totals accurate for confirmed spiker whiffs and single-culprit open-drop bail-outs.
        r_wpid = getattr(p, "r_whiff_pid", None)
        r_dp1 = getattr(p, "r_drop_pid1", None)
        r_dp2 = getattr(p, "r_drop_pid2", None)
        if r_stag is not None and r_stag.size == p.n_r:
            w_sel_m = r_stag[r_sel] == 1
            if w_sel_m.any():
                te_all += np.bincount(r_l_bin[w_sel_m], minlength=2 * n_m).reshape(n_m, 2)
        if r_dp1 is not None and r_dp1.size == p.n_r:
            d1_sel_m = (r_dp1[r_sel] >= 0) & (r_dp1[r_sel] != p.cpu_pid)
            if r_dp2 is not None and r_dp2.size == p.n_r:
                d1_sel_m &= (r_dp2[r_sel] < 0) | (r_dp2[r_sel] == p.cpu_pid)
            if d1_sel_m.any():
                te_all += np.bincount(r_l_bin[d1_sel_m], minlength=2 * n_m).reshape(n_m, 2)

        # Designated setter per (lm, pid) matching >=4 2T human sets and >=40% team share.
        is_set2_h = (ct == 2) & (ck == set_id) & c_hum & c_valid_sd
        if is_set2_h.any():
            s2_side = c_lm[is_set2_h] * 2 + c_ab[is_set2_h]
            side_tot = np.bincount(s2_side, minlength=2 * n_m)
            s2_keys = s2_side.astype(np.int64) * n_pid + cpid[is_set2_h]
            u_s2, s2_cnt = np.unique(s2_keys, return_counts=True)
            u_side = (u_s2 // n_pid).astype(np.int32)
            ok_ds = (s2_cnt >= 4) & (s2_cnt >= 0.4 * np.maximum(1, side_tot[u_side]))
            desig_mp_keys = (
                pa.unique_sorted(((u_side[ok_ds] // 2).astype(np.int64) * n_pid) + (u_s2[ok_ds] % n_pid))
                if ok_ds.any() else np.empty(0, dtype=np.int64)
            )
        else:
            desig_mp_keys = np.empty(0, dtype=np.int64)

        # Filter to human contacts (plus whiff / open-drop culprits) whose (lm, pid) maps to a row in sheets[str(mi)].
        hum_idx = np.flatnonzero(c_hum)
        mp_parts: list[np.ndarray] = []
        if hum_idx.size:
            mp_keys_h = c_lm[hum_idx].astype(np.int64) * n_pid + cpid[hum_idx]
            mp_parts.append(mp_keys_h)
        else:
            mp_keys_h = np.empty(0, dtype=np.int64)
        for c_arr in (r_wpid, r_dp1, r_dp2):
            if c_arr is not None and c_arr.size == p.n_r:
                cp_r = c_arr[r_sel]
                ok_cp = (cp_r >= 0) & (cp_r < n_pid) & pid_hum[np.clip(cp_r, 0, max(n_pid - 1, 0))]
                if ok_cp.any():
                    mp_parts.append(r_lm[ok_cp].astype(np.int64) * n_pid + cp_r[ok_cp])
        if mp_parts:
            u_mp_cand = pa.unique_sorted(np.concatenate(mp_parts))
            u_lm_c = (u_mp_cand // n_pid).astype(np.int32)
            u_pid_c = (u_mp_cand % n_pid).astype(np.int32)
            row_maps = [{(int(r[1]), str(r[0])): r for r in sheets[str(int(lm_to_mi[lm]))]} for lm in range(n_m)]
            keep_u = np.fromiter(
                (pid_ident[int(pid_v)] in row_maps[int(lm_v)] for lm_v, pid_v in zip(u_lm_c.tolist(), u_pid_c.tolist())),
                dtype=bool, count=u_mp_cand.size,
            )
            u_mp = u_mp_cand[keep_u]
        else:
            row_maps = [{(int(r[1]), str(r[0])): r for r in sheets[str(int(lm_to_mi[lm]))]} for lm in range(n_m)]
            u_mp = np.empty(0, dtype=np.int64)

        n_u = int(u_mp.size)
        bx_mat = np.zeros((n_u, BX_LEN), dtype=np.int64)
        ep_sums = np.zeros((n_u, EP_CATS), dtype=np.float64) if epas_arr is not None else None
        ep_cnts = np.zeros((n_u, EP_CATS), dtype=np.int64) if epas_arr is not None else None

        if n_u > 0:
            pos_h = np.searchsorted(u_mp, mp_keys_h)
            pos_cl = np.minimum(pos_h, n_u - 1)
            ok_h = (pos_h < n_u) & (u_mp[pos_cl] == mp_keys_h)
            hm = hum_idx[ok_h]
            loc = pos_cl[ok_h]
            mp_sel = mp_keys_h[ok_h]

            k_h = ck[hm]
            t_h = ct[hm]
            last_h = clast[hm]
            pen_h = cpen[hm]
            won_h = cwon[hm]
            not_fault_h = ~c_fault[hm]
            blk_nxt_loss = pen_h & (cnxt_s[hm] != cs[hm]) & (cnxt_k[hm] == blk_id) & (~won_h)
            desig_h = _in_sorted_i64(desig_mp_keys, mp_sel)
            is_2t = (t_h == 2) & set_off_k[k_h] & desig_h
            not_2t = ~is_2t
            is_atk = not_2t & att_k[k_h]
            is_set = not_2t & (k_h == set_id)
            nxt_k_h = cnxt_k[hm]
            set_tma = (
                is_set
                & c_valid_sd[hm]
                & (~last_h)
                & (cnxt_s[hm] == cs[hm])
                & (nxt_k_h >= 0)
                & att_k[np.where(nxt_k_h >= 0, nxt_k_h, 0)]
            )
            cidx_h = cidx[hm]
            rem_l_h = p.c_rlen[cidx_h] - 2 - p.c_pos[cidx_h]
            opp_a_h = p.c_opp_after[cidx_h]
            set_ast = set_tma & ((rem_l_h - opp_a_h) == 0) & (opp_a_h <= 1) & won_h
            is_blk = not_2t & (k_h == blk_id) & c_blk_ok[hm]
            is_srv = not_2t & (k_h == srv_id)
            is_def = not_2t & def_k[k_h]
            def_term_loss = is_def & last_h & (~won_h)
            open_drop_h = np.zeros(k_h.size, dtype=bool)
            if def_term_loss.any():
                dt_idx = np.flatnonzero(def_term_loss)
                dt_c = cidx_h[dt_idx]
                open_drop_h[dt_idx] = _open_def_drop_mask_packed(
                    p, dt_c, p.c_rally[dt_c], k_h[dt_idx], bump_id, c_has_rsn[hm[dt_idx]]
                )

            conds = (
                is_atk & last_h & won_h & not_fault_h,
                is_atk,
                is_atk & c_err_hit[hm],
                is_atk & (~last_h) & blk_nxt_loss,
                is_2t & last_h & won_h & not_fault_h,
                is_2t,
                is_2t & ((last_h & (~won_h)) | ((~last_h) & blk_nxt_loss)),
                None,
                is_blk & last_h & won_h & not_fault_h,
                is_blk,
                is_srv & last_h & won_h & not_fault_h,
                is_srv,
                c_err_srv[hm],
                is_def & (k_h == rcv_id),
                is_def & (k_h == dig_id),
                is_def,
                def_term_loss & (~open_drop_h),
                c_err_hit[hm],
                c_err_set[hm],
                c_err_other[hm],
                def_term_loss & open_drop_h,
                is_set,
                set_ast,
                set_tma,
            )
            for col_i, m_c in enumerate(conds):
                if m_c is not None and m_c.any():
                    bx_mat[:, col_i] = np.bincount(loc[m_c], minlength=n_u)

            if epas_arr is not None and ep_sums is not None and ep_cnts is not None:
                e_h = epas_arr[cidx_h]
                m_atk = not_2t & att_k[k_h]
                m_set = not_2t & (k_h == set_id)
                m_blk_all = not_2t & (k_h == blk_id)
                m_srv_all = not_2t & (k_h == srv_id)
                m_def_all = not_2t & def_k[k_h]
                m_oth = ~(m_atk | is_2t | m_set | m_blk_all | m_srv_all | m_def_all)
                for col_i, m_c in enumerate((m_atk, is_2t, m_set, m_blk_all, m_srv_all, m_def_all, m_oth)):
                    if m_c.any():
                        ep_sums[:, col_i] = np.bincount(loc[m_c], weights=e_h[m_c], minlength=n_u)
                        ep_cnts[:, col_i] = np.bincount(loc[m_c], minlength=n_u)

            # Apply transferred spiker-whiff and open-drop bail-out counts & EPA into culprit rows.
            xfer_r = r_epa_xfer[r_sel] if (r_epa_xfer is not None and r_epa_xfer.size == p.n_r) else np.zeros(r_sel.size, dtype=np.float64)
            if r_stag is not None and r_wpid is not None and r_wpid.size == p.n_r:
                wp_s = r_wpid[r_sel]
                wm = (r_stag[r_sel] == 1) & (wp_s >= 0) & (wp_s < n_pid) & pid_hum[np.clip(wp_s, 0, max(n_pid - 1, 0))]
                if wm.any():
                    w_mp = r_lm[wm].astype(np.int64) * n_pid + wp_s[wm]
                    pw = np.searchsorted(u_mp, w_mp)
                    pw_cl = np.minimum(pw, n_u - 1)
                    ok_w = (pw < n_u) & (u_mp[pw_cl] == w_mp)
                    if ok_w.any():
                        lw = pw_cl[ok_w]
                        w_cnt = np.bincount(lw, minlength=n_u)
                        bx_mat[:, 1] += w_cnt
                        bx_mat[:, 2] += w_cnt
                        bx_mat[:, 17] += w_cnt
                        bx_mat[:, 24] += w_cnt
                        if ep_sums is not None and ep_cnts is not None:
                            xw = xfer_r[wm][ok_w]
                            ep_sums[:, 0] += np.bincount(lw, weights=xw, minlength=n_u)
                            ep_cnts[:, 0] += w_cnt
            if r_dp1 is not None and r_dp1.size == p.n_r:
                d1_s = r_dp1[r_sel]
                d2_s = r_dp2[r_sel] if (r_dp2 is not None and r_dp2.size == p.n_r) else np.full(r_sel.size, -1, dtype=np.int32)
                dm = (d1_s >= 0) & (d1_s < n_pid) & pid_hum[np.clip(d1_s, 0, max(n_pid - 1, 0))]
                if r_stag is not None:
                    dm &= r_stag[r_sel] != 1
                if dm.any():
                    d_lm = r_lm[dm]
                    d_p1 = d1_s[dm]
                    d_p2 = d2_s[dm]
                    has_2 = (d_p2 >= 0) & (d_p2 < n_pid) & pid_hum[np.clip(d_p2, 0, max(n_pid - 1, 0))]
                    d_sh = xfer_r[dm] / np.where(has_2, 2.0, 1.0)
                    for pid_v, mask_v, single_only in ((d_p1, np.ones(d_p1.size, dtype=bool), ~has_2), (d_p2, has_2, np.zeros(d_p1.size, dtype=bool))):
                        if not mask_v.any():
                            continue
                        d_mp = d_lm[mask_v].astype(np.int64) * n_pid + pid_v[mask_v]
                        pd = np.searchsorted(u_mp, d_mp)
                        pd_cl = np.minimum(pd, n_u - 1)
                        ok_d = (pd < n_u) & (u_mp[pd_cl] == d_mp)
                        if not ok_d.any():
                            continue
                        ld = pd_cl[ok_d]
                        so = single_only[mask_v][ok_d]
                        if so.any():
                            bx_mat[:, 25] += np.bincount(ld[so], minlength=n_u)
                        if ep_sums is not None and ep_cnts is not None:
                            ep_sums[:, 5] += np.bincount(ld, weights=d_sh[mask_v][ok_d], minlength=n_u)
                            ep_cnts[:, 5] += np.bincount(ld, minlength=n_u)

        # Scatter computed bx/ep/team totals back into sheet rows.
        has_r_lm = np.zeros(n_m, dtype=bool)
        has_r_lm[r_lm] = True
        u_lm = (u_mp // n_pid).astype(np.int32)
        u_pid = (u_mp % n_pid).astype(np.int32)
        u_bounds = np.searchsorted(u_lm, np.arange(n_m + 1, dtype=np.int32))
        for lm in range(n_m):
            if not has_r_lm[lm]:
                continue
            rows = sheets[str(int(lm_to_mi[lm]))]
            st, en = int(u_bounds[lm]), int(u_bounds[lm + 1])
            rmap = row_maps[lm]
            for j in range(st, en):
                row = rmap[pid_ident[int(u_pid[j])]]
                while len(row) < 22:
                    row.append(None)
                ctx = row[21] if isinstance(row[21], dict) else {}
                ctx["bx"] = bx_mat[j].tolist()
                if ep_sums is not None and ep_cnts is not None:
                    cnt_l = ep_cnts[j].tolist()
                    if sum(cnt_l) > 0:
                        ctx["ep"] = _round_ep_to_total(ep_sums[j], cnt_l, float(row[4] or 0.0)) + cnt_l
                row[21] = ctx
            row0 = rows[0]
            while len(row0) < 22:
                row0.append(None)
            ctx0 = row0[21] if isinstance(row0[21], dict) else {}
            ctx0["tw"] = [int(tw_all[lm, 0]), int(tw_all[lm, 1])]
            ctx0["td"] = [int(td_all[lm, 0]), int(td_all[lm, 1])]
            ctx0["te"] = [int(te_all[lm, 0]), int(te_all[lm, 1])]
            row0[21] = ctx0


def _num_or_zero(val: Any) -> float:
    if val is None or val == 0:
        return 0.0
    v = float(val)
    if not math.isfinite(v):
        raise ValueError(f"Non-finite match grade value: {val!r}")
    return v


def _role_feats(row: list[Any]) -> tuple[float, float, float, float, float, float, float, float]:
    ctx = row[21] if len(row) > 21 and isinstance(row[21], dict) else None
    bx = ctx.get("bx") if (ctx is not None and isinstance(ctx.get("bx"), list)) else None
    ep = ctx.get("ep") if (ctx is not None and isinstance(ctx.get("ep"), list) and len(ctx.get("ep")) >= 14) else None
    sets_ep = (_num_or_zero(ep[9]) + _num_or_zero(ep[8])) if ep is not None else 0.0
    sets_bx = (_num_or_zero(bx[21]) + _num_or_zero(bx[5])) if (bx is not None and len(bx) >= 24) else 0.0
    sets = max(_num_or_zero(row[8]), sets_ep, sets_bx)
    sw_bx = _num_or_zero(bx[1]) if (bx is not None and len(bx) > 1) else 0.0
    sw_ep = _num_or_zero(ep[7]) if ep is not None else 0.0
    sw = max(_num_or_zero(row[6]), sw_bx, sw_ep)
    blk = max(_num_or_zero(row[12]), _num_or_zero(bx[9]) if (bx is not None and len(bx) > 9) else 0.0)
    df = _num_or_zero(bx[15]) if (bx is not None and len(bx) > 15) else _num_or_zero(row[10])
    rcv = _num_or_zero(bx[13]) if (bx is not None and len(bx) > 13) else 0.0
    dig = _num_or_zero(bx[14]) if (bx is not None and len(bx) > 14) else 0.0
    oth_def = max(0.0, df - rcv - dig)
    ral = max(1.0, _num_or_zero(row[3]))
    tot = sets + sw + blk + df
    return (sets, sw, blk, rcv, dig, oth_def, ral, tot)


def _player_role_ll(feats: tuple[float, float, float, float, float, float, float, float]) -> tuple[float, float, float]:
    sets, sw, blk, rcv, dig, oth_def, ral, _ = feats
    return tuple(
        sets * lr[0] + sw * lr[1] + blk * lr[2] + rcv * lr[3] + dig * lr[4] + oth_def * lr[5] - ral * sr
        for lr, sr in zip(_ROLE_LOG_RATES, _ROLE_SUM_RATES)
    )  # type: ignore[return-value]


def _core_flags(
    grade_rows: list[list[Any]],
    win_side: int,
    win_team: list[int],
    lose_team: list[int],
    mode: str,
) -> list[bool]:
    win_set = {int(i) for i in win_team if int(i) >= 0}
    lose_set = {int(i) for i in lose_team if int(i) >= 0}
    team_size = 5 if mode == "5v5" else 4
    max_rallies = max((_num_or_zero(r[3]) for r in grade_rows), default=0.0)
    has_roster_match = any(
        int(r[1]) >= 0 and int(r[1]) in (win_set if int(r[2]) == win_side else lose_set)
        for r in grade_rows
    )
    total_per_side_cap = len(grade_rows) <= team_size * 2
    rally_thresh = max(10.0, max_rallies * 0.6)
    return [
        total_per_side_cap
        or (int(r[1]) >= 0 and int(r[1]) in (win_set if int(r[2]) == win_side else lose_set))
        or ((not has_roster_match) and _num_or_zero(r[3]) >= rally_thresh)
        for r in grade_rows
    ]


def _assign_side_roles(side_rows: list[list[Any]], core_flags: list[bool], team_size: int) -> list[str]:
    n = len(side_rows)
    if n == 0:
        return []
    feats = [_role_feats(r) for r in side_rows]
    lls = [_player_role_ll(f) for f in feats]
    out: list[str | None] = [None] * n
    core_idx = [i for i, flag in enumerate(core_flags) if flag]
    if len(core_idx) > team_size:
        core_idx.sort(key=lambda i: (-feats[i][6], -feats[i][7], i))
        core_idx = core_idx[:team_size]
    m_c = len(core_idx)
    if m_c > 0:
        caps = (1, 2, max(1, team_size - 3))
        best_score = -math.inf
        best_assign: list[int] = []
        cur = [0] * m_c

        def _dfs(pos: int, c0: int, c1: int, c2: int, sc: float) -> None:
            nonlocal best_score, best_assign
            if pos == m_c:
                if sc > best_score + _ROLE_TIE_EPS:
                    best_score = sc
                    best_assign = cur[:]
                return
            ll = lls[core_idx[pos]]
            if c0 < caps[0]:
                cur[pos] = 0
                _dfs(pos + 1, c0 + 1, c1, c2, sc + ll[0])
            if c1 < caps[1]:
                cur[pos] = 1
                _dfs(pos + 1, c0, c1 + 1, c2, sc + ll[1])
            if c2 < caps[2]:
                cur[pos] = 2
                _dfs(pos + 1, c0, c1, c2 + 1, sc + ll[2])

        _dfs(0, 0, 0, 0, 0.0)
        for pos, r_i in enumerate(best_assign):
            out[core_idx[pos]] = ROLE_KEYS[r_i]
    for i in range(n):
        if out[i] is None:
            ll = lls[i]
            best_k = 0
            best_v = ll[0]
            for k in (1, 2):
                if ll[k] > best_v + _ROLE_TIE_EPS:
                    best_v = ll[k]
                    best_k = k
            out[i] = ROLE_KEYS[best_k]
    return [r for r in out if r is not None]


def assign_match_roles(
    grade_rows: list[list[Any]],
    mode: str,
    winner_a: bool,
    team_a: list[int],
    team_b: list[int],
) -> list[str]:
    """Assign match roles aiming for (2 spk, 1 lib, 1 set) in 4v4 and (2 spk, 2 lib, 1 set) in 5v5."""
    if not grade_rows:
        return []
    win_side = 0 if winner_a else 1
    win_team = team_a if winner_a else team_b
    lose_team = team_b if winner_a else team_a
    team_size = 5 if mode == "5v5" else 4
    core_flags = _core_flags(grade_rows, win_side, win_team, lose_team, mode)
    result: list[str | None] = [None] * len(grade_rows)
    for side in (0, 1):
        idxs = [i for i, r in enumerate(grade_rows) if int(r[2]) == side]
        if not idxs:
            continue
        side_roles = _assign_side_roles([grade_rows[i] for i in idxs], [core_flags[i] for i in idxs], team_size)
        for i, rk in zip(idxs, side_roles):
            result[i] = rk
    for i, rk in enumerate(result):
        if rk is None:
            raise ValueError(f"Invalid match grade side value {grade_rows[i][2]!r} at row {i}")
    return result  # type: ignore[return-value]
