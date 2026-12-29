"""Per-match box-score counts (`bx`) and team won/direct/error totals (`tw`, `td`, `te`)."""

from __future__ import annotations

from collections import defaultdict
import math

import numpy as np

import pbp_arrays as pa

BX_LEN = 21
EP_CATS = 7
BOX_DEF_KINDS = ("receive", "dig", "bump", "shank", "carom")
SELF_FAULT_REASONS = {"line fault", "illegal attack on serve", "serve foul", "foot fault"}
FAULT_REASONS = SELF_FAULT_REASONS | {"four touches"}
OPEN_DROP_GRAVITY = -11.13
OPEN_DROP_FLOOR_Y = 0.30
OPEN_DROP_MIN_APEX_M = 4.0
OPEN_DROP_MIN_FLIGHT_S = 1.10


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
    # 17=hit_err,18=set_err,19=other_err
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
                    elif k in pa.SPIKER_KINDS:
                        if pk in desig_set:
                            if is_last and won and not is_fault_r:
                                bx[7] += 1
                        else:
                            bx[1] += 1
                            if is_last and won and not is_fault_r:
                                bx[0] += 1
                            elif err_hit:
                                bx[2] += 1
                            elif i + 1 == Lc - 1 and cs[i + 1].get("side") != sd and cs[i + 1].get("kind") == "block" and not won:
                                bx[3] += 1
                    elif k == "dump":
                        if is_last and won and not is_fault_r:
                            bx[7] += 1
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


def attach_match_box_counts_packed(
    sheets: dict[str, list[list]],
    match_to_sess_name: dict[int, str],
    matches: list,
    p: pa.PackedRallies,
    mmr_key_to_idx: dict[str, int],
    display_names: dict[str, str],
    epas_flat: np.ndarray | None = None,
) -> None:
    """Vectorized per-match box-count and EPA-breakdown attachment over PackedRallies."""
    sess_to_id = {s: i for i, s in enumerate(p.sess_names)}
    sess_to_matches: dict[int, list[int]] = defaultdict(list)
    for mi, sname in match_to_sess_name.items():
        if sheets.get(str(mi)) and sname in sess_to_id:
            sess_to_matches[sess_to_id[sname]].append(mi)
    if not sess_to_matches:
        return
    if epas_flat is not None and len(epas_flat) != p.n_c:
        raise ValueError(f"epas_flat length {len(epas_flat)} != packed contacts {p.n_c}")

    r_order = np.argsort(p.r_sess, kind="stable")
    s_sorted = p.r_sess[r_order]
    bounds = np.flatnonzero(np.diff(s_sorted)) + 1
    starts = np.concatenate(([0], bounds))
    ends = np.concatenate((bounds, [s_sorted.size]))
    sess_r_slice: dict[int, np.ndarray] = {int(s_sorted[st]): r_order[st:en] for st, en in zip(starts, ends)}

    k2id = p.kind_to_id
    set_id = k2id.get("set", -1)
    blk_id = k2id.get("block", -1)
    srv_id = k2id.get("serve", -1)
    rcv_id = k2id.get("receive", -1)
    dig_id = k2id.get("dig", -1)
    dmp_id = k2id.get("dump", -1)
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
    spk_k = np.zeros(n_k, dtype=bool)
    for kn in pa.SPIKER_KINDS:
        if kn in k2id:
            spk_k[k2id[kn]] = True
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

    for si, mis in sess_to_matches.items():
        r_idx = sess_r_slice.get(si)
        if r_idx is None or r_idx.size == 0:
            continue
        rlens = p.r_lens[r_idx]
        rstarts = p.r_starts[r_idx]
        tot_c = int(rlens.sum())
        if tot_c == 0:
            continue
        c_local_r = np.repeat(np.arange(r_idx.size, dtype=np.int32), rlens)
        c_starts_rep = np.repeat(rstarts, rlens)
        c_offs = np.arange(tot_c, dtype=np.int32) - np.repeat(np.cumsum(rlens) - rlens, rlens)
        cidx = c_starts_rep + c_offs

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
        c_rally = p.c_rally[cidx]
        c_blk_ok = p.r_block_ok[c_rally]

        c_valid_sd = (cs == 1) | (cs == -1)
        has_prev = c_offs > 0
        prev_pos = np.maximum(0, np.arange(tot_c, dtype=np.int32) - 1)
        c_prev_same = has_prev & c_valid_sd & (cs[prev_pos] == cs)
        c_prev_srv = has_prev & (ck[prev_pos] == srv_id)
        c_next_same = (~clast) & c_valid_sd & (cnxt_s == cs)
        c_rsn = p.r_reason_id[c_rally]
        c_fault = rsn_fault[c_rsn]
        c_srv_foul = rsn_srv_foul[c_rsn]
        c_has_rsn = rsn_nonempty[c_rsn]
        c_open_def_drop = _open_def_drop_mask_packed(p, cidx, c_rally, ck, bump_id, c_has_rsn)
        c_srv_foul_followup = c_prev_same & c_prev_srv & c_srv_foul

        # Mutually exclusive self-inflicted errors across all contacts (incl. CPU/subs for team totals).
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
        c_err_set = (
            clast & c_valid_sd & (~cwon) & (~c_fault) & (~c_srv_foul_followup)
            & (ck == set_id) & (c_prev_same | (ct >= 2))
        )
        c_self_err = c_err_srv | c_err_hit | c_err_set | c_err_other

        tp_s = p.tp_pad[r_idx]
        tn_s = p.tn_pad[r_idx]
        tp_len = p.tp_len_pad[r_idx]
        tn_len = p.tn_len_pad[r_idx]
        sids = np.arange(tp_s.shape[1], dtype=np.int32)[None, :]
        tp_v = sids < tp_len[:, None]
        tn_v = sids < tn_len[:, None]
        r_has_c = rlens > 0
        r_idx_hc = r_idx[r_has_c]
        r_last_c = p.r_ends[r_idx_hc] - 1
        r_w = p.r_win[r_idx_hc]
        r_fault_hc = rsn_fault[p.r_reason_id[r_idx_hc]]
        r_last_k = p.c_kind[r_last_c]
        r_last_is_dir = (
            (~r_fault_hc)
            & (p.c_side[r_last_c] == r_w)
            & dir_k[r_last_k]
            & ((r_last_k != blk_id) | p.r_block_ok[r_idx_hc])
        )
        r_has_self_err = np.zeros(r_idx.size, dtype=bool)
        if c_self_err.any():
            r_has_self_err[c_local_r[c_self_err]] = True
        r_unattr_fault_hc = (~r_has_self_err[r_has_c]) & r_fault_hc

        for mi in mis:
            rows = sheets.get(str(mi))
            if not rows:
                continue
            m = matches[mi]
            in_ta = np.zeros(n_pid, dtype=bool)
            in_tb = np.zeros(n_pid, dtype=bool)
            for k in m.team_a:
                if (pid := p.key_to_pid.get(k)) is not None:
                    in_ta[pid] = True
            for k in m.team_b:
                if (pid := p.key_to_pid.get(k)) is not None:
                    in_tb[pid] = True
            a_hit = (tp_v & in_ta[tp_s]).sum(axis=1) + (tn_v & in_tb[tn_s]).sum(axis=1)
            b_hit = (tp_v & in_tb[tp_s]).sum(axis=1) + (tn_v & in_ta[tn_s]).sum(axis=1)
            pos_ab = np.where(a_hit >= b_hit, 0, 1)
            neg_ab = 1 - pos_ab
            c_ab = np.where(cs == 1, pos_ab[c_local_r], neg_ab[c_local_r])

            is_set2_h = (ct == 2) & (ck == set_id) & c_hum & c_valid_sd
            is_desig_pid = np.zeros(n_pid, dtype=bool)
            if is_set2_h.any():
                hp = cpid[is_set2_h]
                hab = c_ab[is_set2_h]
                side_set2_0 = int((hab == 0).sum())
                side_set2_1 = int((hab == 1).sum())
                v0 = np.bincount(hp[hab == 0], minlength=n_pid)
                v1 = np.bincount(hp[hab == 1], minlength=n_pid)
                is_desig_pid = (
                    ((v0 >= 4) & (v0 >= 0.4 * max(1, side_set2_0)))
                    | ((v1 >= 4) & (v1 >= 0.4 * max(1, side_set2_1)))
                )

            w_ab = np.where(r_w == 1, pos_ab[r_has_c], neg_ab[r_has_c])
            l_ab = 1 - w_ab
            tw = [int((w_ab == 0).sum()), int((w_ab == 1).sum())]
            td = [int(((w_ab == 0) & r_last_is_dir).sum()), int(((w_ab == 1) & r_last_is_dir).sum())]
            te = [
                int((c_self_err & (c_ab == 0)).sum() + (r_unattr_fault_hc & (l_ab == 0)).sum()),
                int((c_self_err & (c_ab == 1)).sum() + (r_unattr_fault_hc & (l_ab == 1)).sum()),
            ]

            row_by_id = {(int(r[1]), str(r[0])): r for r in rows}
            active_pids = np.unique(cpid[c_hum])
            valid_pid_mask = np.zeros(n_pid, dtype=bool)
            for ap in active_pids.tolist():
                if pid_ident[ap] in row_by_id:
                    valid_pid_mask[ap] = True
            hm = c_hum & valid_pid_mask[np.clip(cpid, 0, n_pid - 1)]
            if not hm.any():
                bx_map = {}
                ep_map = {}
            else:
                p_h = cpid[hm]
                k_h = ck[hm]
                t_h = ct[hm]
                last_h = clast[hm]
                pen_h = cpen[hm]
                won_h = cwon[hm]
                not_fault_h = ~c_fault[hm]
                blk_nxt_loss = pen_h & (cnxt_s[hm] != cs[hm]) & (cnxt_k[hm] == blk_id) & (~won_h)
                desig_h = is_desig_pid[p_h]
                is_2t = (t_h == 2) & set_off_k[k_h] & desig_h
                not_2t = ~is_2t
                is_spk = not_2t & spk_k[k_h]
                is_spk_ns = is_spk & (~desig_h)
                is_blk = not_2t & (k_h == blk_id) & c_blk_ok[hm]
                is_srv = not_2t & (k_h == srv_id)
                is_def = not_2t & def_k[k_h]

                conds = [
                    is_spk_ns & last_h & won_h & not_fault_h,
                    is_spk_ns,
                    is_spk_ns & c_err_hit[hm],
                    is_spk_ns & (~last_h) & blk_nxt_loss,
                    is_2t & last_h & won_h & not_fault_h,
                    is_2t,
                    is_2t & ((last_h & (~won_h)) | ((~last_h) & blk_nxt_loss)),
                    ((is_spk & desig_h) | (not_2t & (k_h == dmp_id))) & last_h & won_h & not_fault_h,
                    is_blk & last_h & won_h & not_fault_h,
                    is_blk,
                    is_srv & last_h & won_h & not_fault_h,
                    is_srv,
                    c_err_srv[hm],
                    is_def & (k_h == rcv_id),
                    is_def & (k_h == dig_id),
                    is_def,
                    is_def & last_h & (~won_h) & (~c_open_def_drop[hm]),
                    c_err_hit[hm],
                    c_err_set[hm],
                    c_err_other[hm],
                    is_def & last_h & (~won_h) & c_open_def_drop[hm],
                ]
                u_pids = np.unique(p_h)
                loc = np.searchsorted(u_pids, p_h)
                n_u = u_pids.size
                mat = np.zeros((n_u, BX_LEN), dtype=np.int64)
                for col_i, m_c in enumerate(conds):
                    if m_c.any():
                        mat[:, col_i] = np.bincount(loc[m_c], minlength=n_u)
                bx_map = {pid_ident[int(u_pids[j])]: mat[j].tolist() for j in range(n_u)}
                ep_map = {}
                if epas_flat is not None:
                    e_h = np.asarray(epas_flat[cidx[hm]], dtype=np.float64)
                    # Exhaustive, disjoint partition matching every human contact summed into row[4].
                    m_atk = not_2t & att_k[k_h]
                    m_set = not_2t & (k_h == set_id)
                    m_blk_all = not_2t & (k_h == blk_id)
                    m_srv_all = not_2t & (k_h == srv_id)
                    m_def_all = not_2t & def_k[k_h]
                    m_oth = ~(m_atk | is_2t | m_set | m_blk_all | m_srv_all | m_def_all)
                    ep_sums = np.zeros((n_u, EP_CATS), dtype=np.float64)
                    ep_cnts = np.zeros((n_u, EP_CATS), dtype=np.int64)
                    for col_i, m_c in enumerate((m_atk, is_2t, m_set, m_blk_all, m_srv_all, m_def_all, m_oth)):
                        if m_c.any():
                            ep_sums[:, col_i] = np.bincount(loc[m_c], weights=e_h[m_c], minlength=n_u)
                            ep_cnts[:, col_i] = np.bincount(loc[m_c], minlength=n_u)
                    ep_map = {
                        pid_ident[int(u_pids[j])]: (ep_sums[j], ep_cnts[j].tolist())
                        for j in range(n_u)
                    }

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
