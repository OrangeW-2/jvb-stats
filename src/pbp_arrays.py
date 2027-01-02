"""Single-pass flat contact table shared by PBP metric engines.

Packs every rally and contact into NumPy arrays once, plus vectorized
DataVolley pass/setter grades and pre-event style features. Callers that
accept an optional ``packed`` argument use these arrays; scalar fallbacks keep
direct unit-test calls working.
"""

from __future__ import annotations

import operator
from itertools import chain
import numpy as np

CPU_KEY = "CPU::[CPU]"
RECENT_WINDOW_DAYS = 7

OFFENSE_KINDS = {"attack", "tip", "dump", "set", "serve"}
DEFENSE_KINDS = {"receive", "bump", "dig", "block", "carom", "shank"}
ATTACK_KINDS = {"attack", "tip", "dump"}
SPIKER_KINDS = {"attack", "tip"}
SETTER_OFFENSE_KINDS = {"dump", "attack", "tip"}
FAILED_RETURN_KINDS = {"bump", "carom", "dig", "shank", "receive", "block"}
SERVE_FAILED_RETURN_KINDS = {"bump", "carom", "dig", "shank", "receive", "set"}
DIRECT_ERROR_REASONS = {"ball out", "outside the antenna", "four touches", "line fault"}
HARD_DIG_INCOMING = {"attack", "tip", "dump", "block"}
THREAT_KINDS = {"serve", "attack", "tip", "dump"}
# Touch-2 tips/dumps followed by a same-side 3rd touch are sets (e.g., M1-sets).
M1_SET_RELABEL_KINDS = ("tip", "dump")


def normalize_t2_sets(contacts: list[dict]) -> bool:
    """Relabel touch-2 tip/dump followed by a same-side contact as set; return whether any changed."""
    changed = False
    for i in range(len(contacts) - 1):
        c = contacts[i]
        if c["touch_no"] == 2 and c["kind"] in M1_SET_RELABEL_KINDS and contacts[i + 1]["side"] == c["side"]:
            c["kind"] = "set"
            changed = True
    return changed


def normalize_rallies_t2_sets(rallies: list[dict]) -> list[dict]:
    """Return rallies with same-side touch-2 tips/dumps relabeled as sets, copying only modified entries."""
    out: list[dict] | None = None
    for ri, r in enumerate(rallies):
        cs = r.get("contacts") or ()
        hit = any(
            cs[i]["touch_no"] == 2 and cs[i]["kind"] in M1_SET_RELABEL_KINDS and cs[i + 1]["side"] == cs[i]["side"]
            for i in range(len(cs) - 1)
        )
        if not hit:
            continue
        if out is None:
            out = list(rallies)
        new_cs = [dict(c) for c in cs]
        normalize_t2_sets(new_cs)
        out[ri] = {**r, "contacts": new_cs}
    return rallies if out is None else out

PG_NAMES = (
    "G0_err", "G1_carom_alive", "G2_blk_neutral", "G2_set_neutral",
    "G2_insys_tip", "G3_insys_att", "G1_oos", "G_overpass_nt",
)
PG_ID = {g: i for i, g in enumerate(PG_NAMES)}
SET_FAULT_REASONS = frozenset((
    "outside the antenna", "line fault", "four touches",
    "double hit", "double", "carried", "lift", "foot fault",
))
SG_NAMES = (
    "D_win", "D_err", "D_alive", "S_win", "S_err", "S_err_fault", "S_overpass",
    "S_blk_alive", "S_blk_stuff", "S_att", "S_tip", "S_reset", "S_oos",
)
SG_ID = {g: i for i, g in enumerate(SG_NAMES)}


def unique_sorted(a) -> np.ndarray:
    """Sorted unique values via sort + neighbour compare (faster than np.unique)."""
    arr = np.asarray(a)
    if arr.size == 0:
        return arr
    s = np.sort(arr)
    return s[np.concatenate(([True], s[1:] != s[:-1]))]


def _pad_team(team: list[str], mode: str) -> list[str]:
    try:
        n = int(mode.split("v")[0])
    except Exception:
        n = len(team)
    out = list(team)
    while len(out) < n:
        out.append(CPU_KEY)
    return out


def _cap_touch_vec(kind_id: np.ndarray, touch: np.ndarray, block_id: int, serve_id: int) -> np.ndarray:
    cap = np.clip(touch, 1, 3).astype(np.int32)
    cap[kind_id == block_id] = 0
    cap[kind_id == serve_id] = 1
    return cap


def _pass_grade_vec(
    c_is_last: np.ndarray,
    c_side: np.ndarray,
    c_kind: np.ndarray,
    c_won: np.ndarray,
    c_next_side: np.ndarray,
    c_next_kind: np.ndarray,
    c_next2_side: np.ndarray,
    c_next2_kind: np.ndarray,
    c_is_penult: np.ndarray,
    kind_to_id: dict[str, int],
    c_next_pz: np.ndarray | None = None,
    c_z_pos_sgn: np.ndarray | None = None,
) -> np.ndarray:
    n = len(c_side)
    g = np.full(n, PG_ID["G1_oos"], dtype=np.int16)
    block = kind_to_id.get("block", -1)
    carom = kind_to_id.get("carom", -1)
    dump = kind_to_id.get("dump", -1)
    attack = kind_to_id.get("attack", -1)
    tip = kind_to_id.get("tip", -1)
    set_k = kind_to_id.get("set", -1)
    won = c_won == 1.0
    g[c_is_last & ~won] = PG_ID["G0_err"]
    g[c_is_last & won] = PG_ID["G_overpass_nt"]
    nonlast = ~c_is_last
    g[nonlast & (c_kind == carom)] = PG_ID["G1_carom_alive"]
    cross = nonlast & (c_kind != carom) & (c_next_side != c_side)
    is_cross_blk = c_next_kind[cross] == block
    if c_next_pz is not None and c_z_pos_sgn is not None:
        npz_c = c_next_pz[cross]
        drifted = np.isfinite(npz_c) & ((npz_c * c_side[cross] * c_z_pos_sgn[cross]) < -0.10)
        g[cross] = np.where(is_cross_blk & ~drifted, PG_ID["G2_blk_neutral"], PG_ID["G_overpass_nt"])
    else:
        g[cross] = np.where(is_cross_blk, PG_ID["G2_blk_neutral"], PG_ID["G_overpass_nt"])
    same = nonlast & (c_kind != carom) & (c_next_side == c_side)
    is_att_dump = (c_next_kind == attack) | (c_next_kind == dump)
    g[same & is_att_dump] = PG_ID["G3_insys_att"]
    is_set = same & (c_next_kind == set_k)
    has_n2 = is_set & ~c_is_penult & (c_next2_side == c_side)
    g[is_set & ~has_n2] = PG_ID["G2_set_neutral"]
    g[has_n2 & ((c_next2_kind == attack) | (c_next2_kind == dump))] = PG_ID["G3_insys_att"]
    g[has_n2 & (c_next2_kind == tip)] = PG_ID["G2_insys_tip"]
    g[same & (c_next_kind == tip)] = PG_ID["G2_insys_tip"]
    return g


def _setter_grade_vec(
    c_is_last: np.ndarray,
    c_is_penult: np.ndarray,
    c_side: np.ndarray,
    c_kind: np.ndarray,
    c_won: np.ndarray,
    c_next_side: np.ndarray,
    c_next_kind: np.ndarray,
    kind_to_id: dict[str, int],
    c_is_set_fault: np.ndarray | None = None,
) -> np.ndarray:
    n = len(c_side)
    g = np.full(n, SG_ID["S_oos"], dtype=np.int16)
    n_k = len(kind_to_id)
    off_lut = np.zeros(n_k + 1, dtype=bool)
    for kn in SETTER_OFFENSE_KINDS:
        kid = kind_to_id.get(kn)
        if kid is not None:
            off_lut[kid] = True
    fail_lut = np.zeros(n_k + 1, dtype=bool)
    for kn in FAILED_RETURN_KINDS:
        kid = kind_to_id.get(kn)
        if kid is not None:
            fail_lut[kid] = True
    off = off_lut[c_kind] if n_k else np.zeros(n, dtype=bool)
    won = c_won == 1.0
    g[off & c_is_last & won] = SG_ID["D_win"]
    g[off & c_is_last & ~won] = SG_ID["D_err"]
    off_alive = off & ~c_is_last
    g[off_alive] = SG_ID["D_alive"]
    ok = off_alive & c_is_penult & (c_next_side != c_side)
    failed = fail_lut[c_next_kind] if n_k else np.zeros(n, dtype=bool)
    block_id = kind_to_id.get("block", -1)
    g[ok & won & failed] = SG_ID["D_win"]
    g[ok & ~won & (c_next_kind == block_id)] = SG_ID["D_err"]
    set_ = ~off
    g[set_ & c_is_last & won] = SG_ID["S_win"]
    set_err_m = set_ & c_is_last & ~won
    if c_is_set_fault is not None:
        g[set_err_m & c_is_set_fault] = SG_ID["S_err_fault"]
        g[set_err_m & ~c_is_set_fault] = SG_ID["S_err"]
    else:
        g[set_err_m] = SG_ID["S_err"]
    sl = set_ & ~c_is_last
    cross_set = sl & (c_next_side != c_side)
    opp_blk = cross_set & (c_next_kind == block_id)
    g[cross_set & (c_next_kind != block_id)] = SG_ID["S_overpass"]
    g[opp_blk & c_is_penult & ~won] = SG_ID["S_blk_stuff"]
    g[opp_blk & ~(c_is_penult & ~won)] = SG_ID["S_blk_alive"]
    same = sl & (c_next_side == c_side)
    att_id = kind_to_id.get("attack", -1)
    dump_id = kind_to_id.get("dump", -1)
    g[same & ((c_next_kind == att_id) | (c_next_kind == dump_id))] = SG_ID["S_att"]
    g[same & (c_next_kind == kind_to_id.get("tip", -1))] = SG_ID["S_tip"]
    g[same & (c_next_kind == kind_to_id.get("set", -1))] = SG_ID["S_reset"]
    return g


class PackedRallies:
    """Flat arrays for one sorted rally list."""

    __slots__ = (
        "rallies", "n_r", "n_c", "r_lens", "r_starts", "r_ends", "r_win", "r_ts",
        "r_is_5v5", "r_is_rec", "r_is_vbr", "r_block_ok", "r_reason_id", "r_reason_names",
        "r_sess", "sess_names", "n_m", "tp_pad", "tn_pad", "tp_len_pad", "tn_len_pad", "pid_keys",
        "key_to_pid", "cpu_pid", "n_pid",
        "pid_hum", "pos_pair", "neg_pair",
        "desig_sets",
        "c_rally", "c_pos", "c_rlen", "c_side", "c_win", "c_won", "c_kind",
        "kinds", "kind_to_id", "c_touch", "c_cap", "c_pow", "c_is_flt",
        "c_pid", "c_is_hum", "c_names", "flat_contacts",
        "c_is_first", "c_is_last", "c_is_penult", "c_same_prev",
        "c_prev_side", "c_prev_kind", "c_prev_pow", "c_prev_flt", "c_prev_cap",
        "c_next_side", "c_next_kind", "c_next2_side", "c_next2_kind",
        "c_net_cross", "c_prior_same", "c_prior_opp", "c_pos_after", "c_opp_after",
        "c_is_lib", "c_pg", "c_sg", "r_tot_pos", "r_is_serve",
        "r_first_pg",
        "c_t", "c_px", "c_py", "c_pz", "c_vx", "c_vy", "c_vz", "c_has_coord",
        "c_next_pz", "r_z_pos_sgn",
        "r_z_flip", "r_hw", "r_hl", "r_has_floor", "r_fx", "r_fz",
        "c_sp_feats", "c_has_sp",
        "r_has_snap", "r_srv_snap_ok", "r_srv_dive", "r_srv_2dive", "r_srv_move",
        "r_serr_tag", "r_whiff_pid", "r_drop_pid1", "r_drop_pid2",
        "r_seed", "r_orig_idx", "snapped_rallies", "pid_names",
    )


def pack_rallies(
    rallies: list[dict],
    recent_days: float = RECENT_WINDOW_DAYS,
    *,
    include_spatial: bool = True,
) -> PackedRallies:
    p = PackedRallies()
    p.rallies = rallies
    n_r = len(rallies)
    p.n_r = n_r
    ig = operator.itemgetter
    try:
        contacts_lists = list(map(ig("contacts"), rallies)) if n_r else []
    except KeyError:
        contacts_lists = [r.get("contacts") or () for r in rallies]
    r_lens = np.fromiter(map(len, contacts_lists), dtype=np.int32, count=n_r)
    p.r_lens = r_lens
    r_ends = np.cumsum(r_lens, dtype=np.int32)
    r_starts = r_ends - r_lens
    p.r_ends = r_ends
    p.r_starts = r_starts
    n_c = int(r_lens.sum()) if n_r else 0
    p.n_c = n_c

    all_cs = [c for lst in contacts_lists for c in lst]
    p.flat_contacts = all_cs
    try:
        modes = list(map(ig("mode"), rallies)) if n_r else []
    except KeyError:
        modes = [r.get("mode", "") for r in rallies]
    sess_list = list(map(ig("session"), rallies)) if n_r else []
    sess_names = sorted(set(sess_list))
    sess_id = {s: i for i, s in enumerate(sess_names)}
    p.sess_names = sess_names
    try:
        reason_list = list(map(ig("reason"), rallies)) if n_r else []
    except KeyError:
        reason_list = [r.get("reason", "") for r in rallies]
    reason_names = sorted(set(reason_list))
    reason_id = {s: i for i, s in enumerate(reason_names)}
    p.r_reason_names = reason_names
    if n_r:
        p.r_win = np.fromiter(map(ig("winner_side"), rallies), dtype=np.int8, count=n_r)
        try:
            p.r_ts = np.fromiter(map(ig("ts"), rallies), dtype=np.float64, count=n_r)
        except (KeyError, TypeError, ValueError):
            p.r_ts = np.fromiter((float(r.get("ts") or 0.0) for r in rallies), dtype=np.float64, count=n_r)
        p.r_is_5v5 = np.fromiter((m == "5v5" for m in modes), dtype=bool, count=n_r)
        try:
            src_list = list(map(ig("src"), rallies))
            p.r_is_vbr = np.fromiter((s == "vbr" for s in src_list), dtype=bool, count=n_r)
        except KeyError:
            p.r_is_vbr = np.fromiter((r.get("src", "archive") == "vbr" for r in rallies), dtype=bool, count=n_r)
        p.r_block_ok = ~p.r_is_vbr
        p.r_sess = np.fromiter(map(sess_id.__getitem__, sess_list), dtype=np.int32, count=n_r)
        p.r_reason_id = np.fromiter(map(reason_id.__getitem__, reason_list), dtype=np.int32, count=n_r)
    else:
        p.r_win = np.empty(0, dtype=np.int8)
        p.r_ts = np.empty(0, dtype=np.float64)
        p.r_is_5v5 = np.empty(0, dtype=bool)
        p.r_is_vbr = np.empty(0, dtype=bool)
        p.r_block_ok = np.empty(0, dtype=bool)
        p.r_sess = np.empty(0, dtype=np.int32)
        p.r_reason_id = np.empty(0, dtype=np.int32)
    cutoff = (float(p.r_ts.max()) - recent_days * 86400.0) if n_r else 0.0
    p.r_is_rec = p.r_ts >= cutoff
    has_all_6 = False
    if n_c:
        c_kstr = list(map(ig("kind"), all_cs))
        c_side_arr = np.fromiter(map(ig("side"), all_cs), dtype=np.int8, count=n_c)
        c_touch_arr = np.fromiter(map(ig("touch_no"), all_cs), dtype=np.int32, count=n_c)
        c_rally = np.repeat(np.arange(n_r, dtype=np.int32), r_lens)
        kinds = sorted(set(c_kstr))
        kind_to_id = {k: i for i, k in enumerate(kinds)}
        c_kind = np.fromiter(map(kind_to_id.__getitem__, c_kstr), dtype=np.int32, count=n_c)
        # Keep packed arrays consistent with dict path even for unnormalized caller rallies.
        tip_id = kind_to_id.get("tip", -1)
        dump_id = kind_to_id.get("dump", -1)
        if tip_id >= 0 or dump_id >= 0:
            cand_t2 = np.flatnonzero((c_touch_arr == 2) & ((c_kind == tip_id) | (c_kind == dump_id)))
            if cand_t2.size:
                cand_t2 = cand_t2[cand_t2 < r_ends[c_rally[cand_t2]] - 1]
                if cand_t2.size:
                    fix = cand_t2[c_side_arr[cand_t2 + 1] == c_side_arr[cand_t2]]
                    if fix.size:
                        for ci in fix.tolist():
                            c_kstr[ci] = "set"
                        kinds = sorted(set(c_kstr))
                        kind_to_id = {k: i for i, k in enumerate(kinds)}
                        c_kind = np.fromiter(map(kind_to_id.__getitem__, c_kstr), dtype=np.int32, count=n_c)
        p.kinds = kinds
        p.kind_to_id = kind_to_id
        p.c_kind = c_kind
        p.c_side = c_side_arr
        p.c_touch = c_touch_arr
        ok_pf = True
        try:
            p.c_pow = np.fromiter(map(ig("power"), all_cs), dtype=np.float64, count=n_c)
            p.c_is_flt = np.fromiter(map(ig("is_float"), all_cs), dtype=bool, count=n_c)
        except (KeyError, TypeError, ValueError):
            ok_pf = False
            p.c_pow = np.fromiter((float(c.get("power") or 0.0) for c in all_cs), dtype=np.float64, count=n_c)
            p.c_is_flt = np.fromiter((bool(c.get("is_float")) for c in all_cs), dtype=bool, count=n_c)
        try:
            c_keys = list(map(ig("key"), all_cs))
            has_all_6 = ok_pf
        except KeyError:
            c_keys = [c.get("key") for c in all_cs]
        p.c_names = []
        p.c_rally = c_rally
        p.c_win = p.r_win[c_rally]
        p.c_won = (p.c_side == p.c_win).astype(np.float64)
        block_id = kind_to_id.get("block", -1)
        serve_id = kind_to_id.get("serve", -1)
        p.c_cap = _cap_touch_vec(p.c_kind, p.c_touch, block_id, serve_id)
    else:
        kinds, kind_to_id = [], {}
        p.kinds = kinds
        p.kind_to_id = kind_to_id
        p.c_kind = np.empty(0, dtype=np.int32)
        p.c_side = np.empty(0, dtype=np.int8)
        p.c_touch = np.empty(0, dtype=np.int32)
        p.c_pow = np.empty(0, dtype=np.float64)
        p.c_is_flt = np.empty(0, dtype=bool)
        p.c_names = []
        p.c_rally = np.empty(0, dtype=np.int32)
        p.c_win = np.empty(0, dtype=np.int8)
        p.c_won = np.empty(0, dtype=np.float64)
        p.c_cap = np.empty(0, dtype=np.int32)
        c_keys = []

    p.c_pos = (np.arange(n_c, dtype=np.int32) - r_starts[p.c_rally]) if n_c else np.empty(0, dtype=np.int32)
    p.c_rlen = r_lens[p.c_rally] if n_c else np.empty(0, dtype=np.int32)
    p.c_is_first = p.c_pos == 0
    p.c_is_last = p.c_pos == p.c_rlen - 1
    p.c_is_penult = p.c_pos == p.c_rlen - 2

    def _prev(arr, fill):
        out = np.full(n_c, fill, dtype=arr.dtype)
        if n_c > 1:
            out[1:] = arr[:-1]
        out[p.c_is_first] = fill
        return out

    def _next(arr, fill):
        out = np.full(n_c, fill, dtype=arr.dtype)
        if n_c > 1:
            out[:-1] = arr[1:]
        out[p.c_is_last] = fill
        return out

    p.c_prev_side = _prev(p.c_side, 0)
    p.c_prev_kind = _prev(p.c_kind, -1)
    p.c_prev_pow = _prev(p.c_pow, 0.0)
    p.c_prev_flt = _prev(p.c_is_flt, False)
    p.c_prev_cap = _prev(p.c_cap, 0)
    p.c_next_side = _next(p.c_side, 0)
    p.c_next_kind = _next(p.c_kind, -1)
    nk1 = _next(p.c_kind, -1)
    p.c_next2_kind = _next(nk1, -1)
    p.c_next2_side = _next(_next(p.c_side, 0), 0)

    p.c_same_prev = p.c_is_first | (p.c_side == p.c_prev_side)

    # net_cross / prior_same / prior_opp / side-after counts
    if n_c:
        change = (~p.c_is_first) & (p.c_side != p.c_prev_side)
        cc = np.cumsum(change.astype(np.int32))
        c_rstarts = r_starts[p.c_rally]
        p.c_net_cross = cc - cc[c_rstarts]
        ones = (p.c_side == 1).astype(np.int32)
        cum1 = np.cumsum(ones, dtype=np.int32)
        before1 = cum1 - ones - (cum1[c_rstarts] - ones[c_rstarts])
        p.c_prior_same = np.where(p.c_side == 1, before1, p.c_pos - before1).astype(np.int32)
        p.c_prior_opp = (p.c_pos - p.c_prior_same).astype(np.int32)
        r_tot_pos = np.bincount(p.c_rally, weights=ones, minlength=n_r).astype(np.int32)
        p.r_tot_pos = r_tot_pos
        tot_pos_c = r_tot_pos[p.c_rally]
        side1 = p.c_side == 1
        p.c_pos_after = np.where(side1, tot_pos_c - before1 - 1, tot_pos_c - before1).astype(np.int32)
        rem_after = p.c_rlen - 1 - p.c_pos
        p.c_opp_after = np.where(side1, rem_after - p.c_pos_after, p.c_pos_after).astype(np.int32)
    else:
        p.c_net_cross = np.empty(0, dtype=np.int32)
        p.c_prior_same = np.empty(0, dtype=np.int32)
        p.c_prior_opp = np.empty(0, dtype=np.int32)
        p.r_tot_pos = np.zeros(n_r, dtype=np.int32)
        p.c_pos_after = np.empty(0, dtype=np.int32)
        p.c_opp_after = np.empty(0, dtype=np.int32)

    # Player id map across padded teams and contacts
    try:
        tp_lists = list(map(ig("team_pos"), rallies)) if n_r else []
        tn_lists = list(map(ig("team_neg"), rallies)) if n_r else []
    except KeyError:
        tp_lists = [r.get("team_pos") or [] for r in rallies]
        tn_lists = [r.get("team_neg") or [] for r in rallies]
    uniq_modes = set(modes)
    if uniq_modes <= {"4v4", "5v5"}:
        m_list = np.where(p.r_is_5v5, 5, 4).astype(np.int32)
    else:
        mode_n: dict[str, int | None] = {}
        for mode in uniq_modes:
            try:
                mode_n[mode] = int(mode.split("v")[0])
            except Exception:
                mode_n[mode] = None
        m_list = np.fromiter(
            (mode_n[mode] if mode_n[mode] is not None else len(tp) for mode, tp in zip(modes, tp_lists)),
            dtype=np.int32,
            count=n_r,
        )
    _dk = dict.fromkeys(chain(
        chain.from_iterable(tp_lists),
        chain.from_iterable(tn_lists),
        c_keys,
        (CPU_KEY,),
    ))
    _dk.pop(None, None)
    _dk.pop("", None)
    pid_keys = list(_dk)
    key_to_pid = {k: i for i, k in enumerate(pid_keys)}
    p.pid_keys = pid_keys
    p.key_to_pid = key_to_pid
    p.n_pid = len(pid_keys)
    p.pid_hum = None
    p.pos_pair = None
    p.neg_pair = None
    p.desig_sets = None
    p.cpu_pid = key_to_pid[CPU_KEY]
    p.n_m = m_list
    tp_lens = np.fromiter(map(len, tp_lists), dtype=np.int32, count=n_r)
    tn_lens = np.fromiter(map(len, tn_lists), dtype=np.int32, count=n_r)
    lpad_pos = np.maximum(tp_lens, m_list)
    lpad_neg = np.maximum(tn_lens, m_list)
    max_m = int(max(lpad_pos.max(initial=0), lpad_neg.max(initial=0)))
    tp_pad = np.full((n_r, max_m), p.cpu_pid, dtype=np.int32)
    tn_pad = np.full((n_r, max_m), p.cpu_pid, dtype=np.int32)

    def _scatter_team(lists, lens, lpad, dest):
        if not lists:
            return
        total = int(lens.sum())
        if total == 0:
            return
        pids = np.fromiter(
            map(key_to_pid.__getitem__, chain.from_iterable(lists)), dtype=np.int32, count=total
        )
        starts_pad = np.cumsum(lens, dtype=np.int64) - lens
        rows = np.repeat(np.arange(n_r, dtype=np.int32), lens)
        pos = np.arange(total, dtype=np.int64) - np.repeat(starts_pad, lens)
        dest[rows, pos] = pids

    _scatter_team(tp_lists, tp_lens, lpad_pos, tp_pad)
    _scatter_team(tn_lists, tn_lens, lpad_neg, tn_pad)
    p.tp_pad = tp_pad
    p.tn_pad = tn_pad
    p.tp_len_pad = lpad_pos
    p.tn_len_pad = lpad_neg
    pid_lookup = dict(key_to_pid)
    pid_lookup[None] = -1
    pid_lookup[""] = -1
    p.c_pid = np.fromiter(
        map(pid_lookup.__getitem__, c_keys), dtype=np.int32, count=n_c
    ) if n_c else np.empty(0, dtype=np.int32)
    p.c_is_hum = (p.c_pid >= 0) & (p.c_pid != p.cpu_pid)

    # Optional spatial coordinates (strictly NaN + explicit mask when absent; never 0.0 fill).
    c_t = np.full(n_c, np.nan, dtype=np.float64)
    c_px = np.full(n_c, np.nan, dtype=np.float64)
    c_py = np.full(n_c, np.nan, dtype=np.float64)
    c_pz = np.full(n_c, np.nan, dtype=np.float64)
    c_vx = np.full(n_c, np.nan, dtype=np.float64)
    c_vy = np.full(n_c, np.nan, dtype=np.float64)
    c_vz = np.full(n_c, np.nan, dtype=np.float64)
    if n_c:
        if has_all_6:
            # Every contact contains 6 core keys (kind, side, touch_no, power, is_float, key),
            # so len==6 or (len==7 and "name" in c) guarantees no optional t/p/d keys exist.
            for ci, c in enumerate(all_cs):
                clen = len(c)
                if clen == 7 and "name" in c:
                    continue
                if clen == 6:
                    continue
                if "t" in c:
                    tv = c["t"]
                    if tv is not None:
                        c_t[ci] = tv
                if "p" in c:
                    pv = c["p"]
                    if isinstance(pv, (list, tuple)) and len(pv) == 3:
                        c_px[ci], c_py[ci], c_pz[ci] = pv
                if "d" in c:
                    dv = c["d"]
                    if isinstance(dv, (list, tuple)) and len(dv) == 3:
                        c_vx[ci], c_vy[ci], c_vz[ci] = dv
        else:
            for ci, c in enumerate(all_cs):
                if "t" in c:
                    tv = c["t"]
                    if tv is not None:
                        c_t[ci] = tv
                if "p" in c:
                    pv = c["p"]
                    if isinstance(pv, (list, tuple)) and len(pv) == 3:
                        c_px[ci], c_py[ci], c_pz[ci] = pv
                if "d" in c:
                    dv = c["d"]
                    if isinstance(dv, (list, tuple)) and len(dv) == 3:
                        c_vx[ci], c_vy[ci], c_vz[ci] = dv
    p.c_t, p.c_px, p.c_py, p.c_pz = c_t, c_px, c_py, c_pz
    p.c_vx, p.c_vy, p.c_vz = c_vx, c_vy, c_vz
    p.c_has_coord = np.isfinite(c_px) & np.isfinite(c_py) & np.isfinite(c_pz) & np.isfinite(c_vx) & np.isfinite(c_vy) & np.isfinite(c_vz)
    p.c_next_pz = _next(c_pz, np.nan)
    r_z_pos_sgn = np.ones(n_r, dtype=np.int8)
    if n_c:
        m_all = np.isfinite(c_pz) & (np.abs(c_pz) > 1.0)
        if m_all.any():
            votes_r = np.bincount(
                p.c_rally[m_all],
                weights=p.c_side[m_all] * np.where(c_pz[m_all] >= 0.0, 1, -1),
                minlength=n_r,
            )
            r_z_pos_sgn[votes_r < 0] = -1
    r_zf = np.ones(n_r, dtype=np.int8)
    r_hw = np.full(n_r, np.nan, dtype=np.float64)
    r_hl = np.full(n_r, np.nan, dtype=np.float64)
    r_fx = np.full(n_r, np.nan, dtype=np.float64)
    r_fz = np.full(n_r, np.nan, dtype=np.float64)
    r_block_ok = p.r_block_ok
    for ri, r in enumerate(rallies):
        if "block_ok" in r:
            r_block_ok[ri] = bool(r["block_ok"])
        if "_z_pos_sgn" in r:
            zs = r["_z_pos_sgn"]
            if zs is not None:
                r_z_pos_sgn[ri] = 1 if int(zs) >= 0 else -1
        if "z_flip" in r and r["z_flip"] is not None:
            r_zf[ri] = int(r["z_flip"])
        if "half_w" in r and r["half_w"] is not None:
            r_hw[ri] = float(r["half_w"])
        if "half_l" in r and r["half_l"] is not None:
            r_hl[ri] = float(r["half_l"])
        if "floor_p" in r:
            fp = r["floor_p"]
            if isinstance(fp, (list, tuple)) and len(fp) == 3:
                r_fx[ri], r_fz[ri] = fp[0], fp[2]
    p.r_z_pos_sgn = r_z_pos_sgn

    # Grades
    if n_c:
        p.c_is_lib = (~p.c_is_first) & (p.c_side != p.c_prev_side) & (p.c_kind != kind_to_id.get("block", -1))
        p.c_pg = _pass_grade_vec(
            p.c_is_last, p.c_side, p.c_kind, p.c_won, p.c_next_side, p.c_next_kind,
            p.c_next2_side, p.c_next2_kind, p.c_is_penult, kind_to_id,
            c_next_pz=p.c_next_pz, c_z_pos_sgn=p.r_z_pos_sgn[p.c_rally],
        )
        r_set_fault = np.array([rn in SET_FAULT_REASONS for rn in p.r_reason_names], dtype=bool)
        c_is_set_fault = r_set_fault[p.r_reason_id[p.c_rally]] if r_set_fault.size else np.zeros(n_c, dtype=bool)
        p.c_sg = _setter_grade_vec(
            p.c_is_last, p.c_is_penult, p.c_side, p.c_kind, p.c_won,
            p.c_next_side, p.c_next_kind, kind_to_id,
            c_is_set_fault=c_is_set_fault,
        )
        p.r_is_serve = np.zeros(n_r, dtype=bool)
        serve_c = p.c_kind == kind_to_id.get("serve", -1)
        has = r_lens > 0
        p.r_is_serve[has] = serve_c[r_starts[has]]
    else:
        p.c_is_lib = np.empty(0, dtype=bool)
        p.c_pg = np.empty(0, dtype=np.int16)
        p.c_sg = np.empty(0, dtype=np.int16)
        p.r_is_serve = np.zeros(n_r, dtype=bool)

    p.r_z_flip, p.r_hw, p.r_hl = r_zf, r_hw, r_hl
    p.r_fx, p.r_fz = r_fx, r_fz
    p.r_has_floor = np.isfinite(r_fx) & np.isfinite(r_fz)
    r_has_snap = np.fromiter((bool(r.get("_snaps") and r.get("_slot_map")) for r in rallies), dtype=bool, count=n_r) if n_r else np.zeros(0, dtype=bool)
    p.r_has_snap = r_has_snap
    p.r_srv_snap_ok = None
    p.r_srv_dive = None
    p.r_srv_2dive = None
    p.r_srv_move = None
    p.r_serr_tag = None
    p.r_whiff_pid = None
    p.r_drop_pid1 = None
    p.r_drop_pid2 = None
    p.snapped_rallies = None
    p.pid_names = None
    if include_spatial and n_c and bool(r_has_snap.any()):
        import vbr_spatial
        p.c_sp_feats, p.c_has_sp = vbr_spatial.pack_threat_spatial_arrays(rallies, r_starts, n_c)
    else:
        p.c_sp_feats = np.full((n_c, 8), np.nan, dtype=np.float64)
        p.c_has_sp = np.zeros(n_c, dtype=bool)
    return p


def finalize_packed_arrays(p: PackedRallies, *, recent_days: float = RECENT_WINDOW_DAYS) -> PackedRallies:
    """Recompute all derived rally/contact arrays in pure NumPy from core columnar fields."""
    n_r = int(p.r_lens.size)
    p.n_r = n_r
    p.r_ends = np.cumsum(p.r_lens, dtype=np.int32)
    p.r_starts = p.r_ends - p.r_lens
    n_c = int(p.r_lens.sum()) if n_r else 0
    p.n_c = n_c
    cutoff = (float(p.r_ts.max()) - recent_days * 86400.0) if n_r else 0.0
    p.r_is_rec = p.r_ts >= cutoff
    kind_to_id = p.kind_to_id
    block_id = kind_to_id.get("block", -1)
    serve_id = kind_to_id.get("serve", -1)

    if n_c:
        p.c_rally = np.repeat(np.arange(n_r, dtype=np.int32), p.r_lens)
        p.c_win = p.r_win[p.c_rally]
        p.c_won = (p.c_side == p.c_win).astype(np.float64)
        p.c_cap = _cap_touch_vec(p.c_kind, p.c_touch, block_id, serve_id)
        p.c_pos = np.arange(n_c, dtype=np.int32) - p.r_starts[p.c_rally]
        p.c_rlen = p.r_lens[p.c_rally]
    else:
        p.c_rally = np.empty(0, dtype=np.int32)
        p.c_win = np.empty(0, dtype=np.int8)
        p.c_won = np.empty(0, dtype=np.float64)
        p.c_cap = np.empty(0, dtype=np.int32)
        p.c_pos = np.empty(0, dtype=np.int32)
        p.c_rlen = np.empty(0, dtype=np.int32)

    p.c_is_first = p.c_pos == 0
    p.c_is_last = p.c_pos == p.c_rlen - 1
    p.c_is_penult = p.c_pos == p.c_rlen - 2

    def _prev(arr, fill):
        out = np.full(n_c, fill, dtype=arr.dtype)
        if n_c > 1:
            out[1:] = arr[:-1]
        out[p.c_is_first] = fill
        return out

    def _next(arr, fill):
        out = np.full(n_c, fill, dtype=arr.dtype)
        if n_c > 1:
            out[:-1] = arr[1:]
        out[p.c_is_last] = fill
        return out

    p.c_prev_side = _prev(p.c_side, 0)
    p.c_prev_kind = _prev(p.c_kind, -1)
    p.c_prev_pow = _prev(p.c_pow, 0.0)
    p.c_prev_flt = _prev(p.c_is_flt, False)
    p.c_prev_cap = _prev(p.c_cap, 0)
    p.c_next_side = _next(p.c_side, 0)
    p.c_next_kind = _next(p.c_kind, -1)
    p.c_next2_kind = _next(p.c_next_kind, -1)
    p.c_next2_side = _next(p.c_next_side, 0)
    p.c_same_prev = p.c_is_first | (p.c_side == p.c_prev_side)

    if n_c:
        change = (~p.c_is_first) & (p.c_side != p.c_prev_side)
        cc = np.cumsum(change.astype(np.int32))
        c_rstarts = p.r_starts[p.c_rally]
        p.c_net_cross = cc - cc[c_rstarts]
        ones = (p.c_side == 1).astype(np.int32)
        cum1 = np.cumsum(ones, dtype=np.int32)
        before1 = cum1 - ones - (cum1[c_rstarts] - ones[c_rstarts])
        p.c_prior_same = np.where(p.c_side == 1, before1, p.c_pos - before1).astype(np.int32)
        p.c_prior_opp = (p.c_pos - p.c_prior_same).astype(np.int32)
        r_tot_pos = np.bincount(p.c_rally, weights=ones, minlength=n_r).astype(np.int32)
        p.r_tot_pos = r_tot_pos
        tot_pos_c = r_tot_pos[p.c_rally]
        side1 = p.c_side == 1
        p.c_pos_after = np.where(side1, tot_pos_c - before1 - 1, tot_pos_c - before1).astype(np.int32)
        rem_after = p.c_rlen - 1 - p.c_pos
        p.c_opp_after = np.where(side1, rem_after - p.c_pos_after, p.c_pos_after).astype(np.int32)
    else:
        p.c_net_cross = np.empty(0, dtype=np.int32)
        p.c_prior_same = np.empty(0, dtype=np.int32)
        p.c_prior_opp = np.empty(0, dtype=np.int32)
        p.r_tot_pos = np.zeros(n_r, dtype=np.int32)
        p.c_pos_after = np.empty(0, dtype=np.int32)
        p.c_opp_after = np.empty(0, dtype=np.int32)

    p.c_is_hum = (p.c_pid >= 0) & (p.c_pid != p.cpu_pid)
    p.c_has_coord = (
        np.isfinite(p.c_px) & np.isfinite(p.c_py) & np.isfinite(p.c_pz)
        & np.isfinite(p.c_vx) & np.isfinite(p.c_vy) & np.isfinite(p.c_vz)
    )
    p.c_next_pz = _next(p.c_pz, np.nan)
    p.r_has_floor = np.isfinite(p.r_fx) & np.isfinite(p.r_fz)
    if n_c:
        p.c_is_lib = (~p.c_is_first) & (p.c_side != p.c_prev_side) & (p.c_kind != block_id)
        p.c_pg = _pass_grade_vec(
            p.c_is_last, p.c_side, p.c_kind, p.c_won, p.c_next_side, p.c_next_kind,
            p.c_next2_side, p.c_next2_kind, p.c_is_penult, kind_to_id,
            c_next_pz=p.c_next_pz, c_z_pos_sgn=p.r_z_pos_sgn[p.c_rally],
        )
        r_set_fault = np.array([rn in SET_FAULT_REASONS for rn in p.r_reason_names], dtype=bool)
        c_is_set_fault = r_set_fault[p.r_reason_id[p.c_rally]] if r_set_fault.size else np.zeros(n_c, dtype=bool)
        p.c_sg = _setter_grade_vec(
            p.c_is_last, p.c_is_penult, p.c_side, p.c_kind, p.c_won,
            p.c_next_side, p.c_next_kind, kind_to_id,
            c_is_set_fault=c_is_set_fault,
        )
        p.r_is_serve = np.zeros(n_r, dtype=bool)
        serve_c = p.c_kind == serve_id
        has = p.r_lens > 0
        p.r_is_serve[has] = serve_c[p.r_starts[has]]
    else:
        p.c_is_lib = np.empty(0, dtype=bool)
        p.c_pg = np.empty(0, dtype=np.int16)
        p.c_sg = np.empty(0, dtype=np.int16)
        p.r_is_serve = np.zeros(n_r, dtype=bool)
    p.pid_hum = None
    p.pos_pair = None
    p.neg_pair = None
    p.desig_sets = None
    p.c_names = []
    return p


def slice_packed_rallies(
    src: PackedRallies,
    r_mask: np.ndarray,
    *,
    recent_days: float = RECENT_WINDOW_DAYS,
) -> PackedRallies:
    """Slice a PackedRallies object by boolean rally mask in O(n_c) without touching Python dicts."""
    mask = np.asarray(r_mask, dtype=bool)
    r_sel = np.flatnonzero(mask)
    n_r = int(r_sel.size)
    p = PackedRallies()
    p.rallies = [src.rallies[int(i)] for i in r_sel.tolist()] if src.rallies else []
    p.n_r = n_r
    p.r_lens = src.r_lens[r_sel].copy()
    p.r_ends = np.cumsum(p.r_lens, dtype=np.int32)
    p.r_starts = p.r_ends - p.r_lens
    n_c = int(p.r_lens.sum()) if n_r else 0
    p.n_c = n_c

    p.r_win = src.r_win[r_sel]
    p.r_ts = src.r_ts[r_sel]
    p.r_is_5v5 = src.r_is_5v5[r_sel]
    p.r_is_vbr = src.r_is_vbr[r_sel]
    p.r_block_ok = src.r_block_ok[r_sel]
    p.r_reason_id = src.r_reason_id[r_sel]
    p.r_reason_names = src.r_reason_names
    cutoff = (float(p.r_ts.max()) - recent_days * 86400.0) if n_r else 0.0
    p.r_is_rec = p.r_ts >= cutoff

    if n_r:
        old_sess = src.r_sess[r_sel]
        u_sess = unique_sorted(old_sess)
        p.sess_names = [src.sess_names[int(si)] for si in u_sess.tolist()]
        s_lut = np.full(len(src.sess_names), -1, dtype=np.int32)
        s_lut[u_sess] = np.arange(u_sess.size, dtype=np.int32)
        p.r_sess = s_lut[old_sess]
    else:
        p.sess_names = []
        p.r_sess = np.empty(0, dtype=np.int32)

    p.n_m = src.n_m[r_sel]
    p.tp_pad = src.tp_pad[r_sel]
    p.tn_pad = src.tn_pad[r_sel]
    p.tp_len_pad = src.tp_len_pad[r_sel]
    p.tn_len_pad = src.tn_len_pad[r_sel]
    p.pid_keys = src.pid_keys
    p.key_to_pid = src.key_to_pid
    p.cpu_pid = src.cpu_pid
    p.n_pid = src.n_pid
    p.pid_hum = src.pid_hum
    p.pos_pair = None
    p.neg_pair = None
    p.desig_sets = None

    p.kinds = src.kinds
    p.kind_to_id = src.kind_to_id
    p.c_names = []
    p.r_tot_pos = src.r_tot_pos[r_sel]
    p.r_is_serve = src.r_is_serve[r_sel]
    p.r_z_pos_sgn = src.r_z_pos_sgn[r_sel]
    p.r_z_flip = src.r_z_flip[r_sel]
    p.r_hw = src.r_hw[r_sel]
    p.r_hl = src.r_hl[r_sel]
    p.r_fx = src.r_fx[r_sel]
    p.r_fz = src.r_fz[r_sel]
    p.r_has_floor = src.r_has_floor[r_sel]
    p.r_has_snap = src.r_has_snap[r_sel] if getattr(src, "r_has_snap", None) is not None else np.zeros(n_r, dtype=bool)
    for opt_a in (
        "r_srv_snap_ok", "r_srv_dive", "r_srv_2dive", "r_srv_move",
        "r_serr_tag", "r_whiff_pid", "r_drop_pid1", "r_drop_pid2",
        "r_seed", "r_orig_idx",
    ):
        ov = getattr(src, opt_a, None)
        setattr(p, opt_a, ov[r_sel] if ov is not None else None)
    src_snapped = getattr(src, "snapped_rallies", None)
    if src_snapped is not None:
        if src_snapped and n_r:
            old_to_new = np.full(src.n_r, -1, dtype=np.int32)
            old_to_new[r_sel] = np.arange(n_r, dtype=np.int32)
            p.snapped_rallies = {
                ni: r for oi, r in src_snapped.items()
                if 0 <= oi < src.n_r and (ni := int(old_to_new[oi])) >= 0
            }
        else:
            p.snapped_rallies = {}
    else:
        p.snapped_rallies = None
    p.pid_names = getattr(src, "pid_names", None)

    if n_c:
        c_mask = mask[src.c_rally]
        c_idx = np.flatnonzero(c_mask)
        p.flat_contacts = [src.flat_contacts[int(i)] for i in c_idx.tolist()] if src.flat_contacts else []
        p.c_rally = np.repeat(np.arange(n_r, dtype=np.int32), p.r_lens)
        for attr in (
            "c_pos", "c_rlen", "c_side", "c_win", "c_won", "c_kind", "c_touch", "c_cap",
            "c_pow", "c_is_flt", "c_pid", "c_is_hum", "c_is_first", "c_is_last", "c_is_penult",
            "c_same_prev", "c_prev_side", "c_prev_kind", "c_prev_pow", "c_prev_flt", "c_prev_cap",
            "c_next_side", "c_next_kind", "c_next2_side", "c_next2_kind",
            "c_net_cross", "c_prior_same", "c_prior_opp", "c_pos_after", "c_opp_after",
            "c_is_lib", "c_pg", "c_sg",
            "c_t", "c_px", "c_py", "c_pz", "c_vx", "c_vy", "c_vz", "c_has_coord", "c_next_pz",
        ):
            setattr(p, attr, getattr(src, attr)[c_idx])
        p.c_sp_feats = src.c_sp_feats[c_idx]
        p.c_has_sp = src.c_has_sp[c_idx]
    else:
        p.flat_contacts = []
        p.c_rally = np.empty(0, dtype=np.int32)
        for attr in (
            "c_pos", "c_rlen", "c_side", "c_win", "c_won", "c_kind", "c_touch", "c_cap",
            "c_pow", "c_is_flt", "c_pid", "c_is_hum", "c_is_first", "c_is_last", "c_is_penult",
            "c_same_prev", "c_prev_side", "c_prev_kind", "c_prev_pow", "c_prev_flt", "c_prev_cap",
            "c_next_side", "c_next_kind", "c_next2_side", "c_next2_kind",
            "c_net_cross", "c_prior_same", "c_prior_opp", "c_pos_after", "c_opp_after",
            "c_is_lib", "c_pg", "c_sg",
            "c_t", "c_px", "c_py", "c_pz", "c_vx", "c_vy", "c_vz", "c_has_coord", "c_next_pz",
        ):
            setattr(p, attr, getattr(src, attr)[:0])
        p.c_sp_feats = np.full((0, 8), np.nan, dtype=np.float64)
        p.c_has_sp = np.zeros(0, dtype=bool)
    return p
