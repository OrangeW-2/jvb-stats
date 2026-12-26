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
SG_NAMES = (
    "D_win", "D_err", "D_alive", "S_win", "S_err", "S_overpass",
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
    g[same & np.isin(c_next_kind, [dump, attack])] = PG_ID["G3_insys_att"]
    is_set = same & (c_next_kind == set_k)
    has_n2 = is_set & ~c_is_penult & (c_next2_side == c_side)
    g[is_set & ~has_n2] = PG_ID["G2_set_neutral"]
    g[has_n2 & np.isin(c_next2_kind, [attack, dump])] = PG_ID["G3_insys_att"]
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
) -> np.ndarray:
    n = len(c_side)
    g = np.full(n, SG_ID["S_oos"], dtype=np.int16)
    off = np.isin(c_kind, [kind_to_id.get(k, -1) for k in SETTER_OFFENSE_KINDS])
    won = c_won == 1.0
    g[off & c_is_last & won] = SG_ID["D_win"]
    g[off & c_is_last & ~won] = SG_ID["D_err"]
    off_alive = off & ~c_is_last
    g[off_alive] = SG_ID["D_alive"]
    ok = off_alive & c_is_penult & (c_next_side != c_side)
    failed = np.isin(c_next_kind, [kind_to_id.get(k, -1) for k in FAILED_RETURN_KINDS])
    g[ok & won & failed] = SG_ID["D_win"]
    g[ok & ~won & (c_next_kind == kind_to_id.get("block", -1))] = SG_ID["D_err"]
    set_ = ~off
    g[set_ & c_is_last & won] = SG_ID["S_win"]
    g[set_ & c_is_last & ~won] = SG_ID["S_err"]
    sl = set_ & ~c_is_last
    cross_set = sl & (c_next_side != c_side)
    block_id = kind_to_id.get("block", -1)
    opp_blk = cross_set & (c_next_kind == block_id)
    g[cross_set & (c_next_kind != block_id)] = SG_ID["S_overpass"]
    g[opp_blk & c_is_penult & ~won] = SG_ID["S_blk_stuff"]
    g[opp_blk & ~(c_is_penult & ~won)] = SG_ID["S_blk_alive"]
    same = sl & (c_next_side == c_side)
    g[same & np.isin(c_next_kind, [kind_to_id.get(k, -1) for k in ("attack", "dump")])] = SG_ID["S_att"]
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
    )


def pack_rallies(rallies: list[dict], recent_days: float = RECENT_WINDOW_DAYS) -> PackedRallies:
    p = PackedRallies()
    p.rallies = rallies
    n_r = len(rallies)
    p.n_r = n_r
    ig = operator.itemgetter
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
    modes = [r.get("mode", "") for r in rallies]
    sess_names = sorted({r["session"] for r in rallies})
    sess_id = {s: i for i, s in enumerate(sess_names)}
    p.sess_names = sess_names
    reason_names = sorted({r.get("reason", "") for r in rallies})
    reason_id = {s: i for i, s in enumerate(reason_names)}
    p.r_reason_names = reason_names
    meta = [
        (
            int(r["winner_side"]), float(r.get("ts") or 0.0), m == "5v5",
            r.get("src", "archive") == "vbr",
            bool(r.get("block_ok", r.get("src", "archive") != "vbr")),
            sess_id[r["session"]],
            reason_id[r.get("reason", "")],
        )
        for r, m in zip(rallies, modes)
    ]
    if n_r:
        cols = list(zip(*meta))
        p.r_win = np.asarray(cols[0], dtype=np.int8)
        p.r_ts = np.asarray(cols[1], dtype=np.float64)
        p.r_is_5v5 = np.asarray(cols[2], dtype=bool)
        p.r_is_vbr = np.asarray(cols[3], dtype=bool)
        p.r_block_ok = np.asarray(cols[4], dtype=bool)
        p.r_sess = np.asarray(cols[5], dtype=np.int32)
        p.r_reason_id = np.asarray(cols[6], dtype=np.int32)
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
    if n_c:
        c_kstr = list(map(ig("kind"), all_cs))
        c_side_arr = np.fromiter(map(ig("side"), all_cs), dtype=np.int8, count=n_c)
        c_touch_arr = np.fromiter(map(ig("touch_no"), all_cs), dtype=np.int32, count=n_c)
        # Keep packed arrays consistent with dict path even for unnormalized caller rallies.
        cand_t2 = np.flatnonzero(c_touch_arr == 2)
        if cand_t2.size:
            cand_r = np.searchsorted(r_ends, cand_t2, side="right")
            for ci in cand_t2[cand_t2 < r_ends[cand_r] - 1].tolist():
                if c_kstr[ci] in M1_SET_RELABEL_KINDS and c_side_arr[ci + 1] == c_side_arr[ci]:
                    c_kstr[ci] = "set"
        kinds = sorted(set(c_kstr))
        kind_to_id = {k: i for i, k in enumerate(kinds)}
        p.kinds = kinds
        p.kind_to_id = kind_to_id
        p.c_kind = np.fromiter(map(kind_to_id.__getitem__, c_kstr), dtype=np.int32, count=n_c)
        p.c_side = c_side_arr
        p.c_touch = c_touch_arr
        try:
            p.c_pow = np.asarray(list(map(ig("power"), all_cs)), dtype=np.float64)
            p.c_is_flt = np.asarray(list(map(ig("is_float"), all_cs)), dtype=bool)
        except (KeyError, TypeError, ValueError):
            p.c_pow = np.fromiter((float(c.get("power") or 0.0) for c in all_cs), dtype=np.float64, count=n_c)
            p.c_is_flt = np.fromiter((bool(c.get("is_float")) for c in all_cs), dtype=bool, count=n_c)
        try:
            c_keys = list(map(ig("key"), all_cs))
        except KeyError:
            c_keys = [c.get("key") for c in all_cs]
        p.c_names = []
        p.c_rally = np.repeat(np.arange(n_r, dtype=np.int32), r_lens)
        p.c_win = p.r_win[p.c_rally]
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
        p.c_net_cross = cc - cc[r_starts][p.c_rally]
        ones = (p.c_side == 1).astype(np.int32)
        cum1 = np.cumsum(ones, dtype=np.int32)
        prefix_before = cum1[r_starts] - ones[r_starts]
        before1 = cum1 - ones - prefix_before[p.c_rally]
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
    tp_lists = [r.get("team_pos") or [] for r in rallies]
    tn_lists = [r.get("team_neg") or [] for r in rallies]
    mode_n: dict[str, int | None] = {}
    for mode in modes:
        if mode not in mode_n:
            try:
                mode_n[mode] = int(mode.split("v")[0])
            except Exception:
                mode_n[mode] = None
    m_list = np.empty(n_r, dtype=np.int32)
    for ri, mode in enumerate(modes):
        n_mode = mode_n.get(mode)
        m_list[ri] = len(tp_lists[ri]) if n_mode is None else n_mode
    pid_keys = list(dict.fromkeys(chain(
        chain.from_iterable(tp_lists),
        chain.from_iterable(tn_lists),
        (k for k in c_keys if k),
        (CPU_KEY,),
    )))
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
        for ci, c in enumerate(all_cs):
            tv = c.get("t")
            if tv is not None:
                c_t[ci] = float(tv)
            pv = c.get("p")
            if isinstance(pv, (list, tuple)) and len(pv) == 3:
                c_px[ci], c_py[ci], c_pz[ci] = float(pv[0]), float(pv[1]), float(pv[2])
            dv = c.get("d")
            if isinstance(dv, (list, tuple)) and len(dv) == 3:
                c_vx[ci], c_vy[ci], c_vz[ci] = float(dv[0]), float(dv[1]), float(dv[2])
    p.c_t, p.c_px, p.c_py, p.c_pz = c_t, c_px, c_py, c_pz
    p.c_vx, p.c_vy, p.c_vz = c_vx, c_vy, c_vz
    p.c_has_coord = np.isfinite(c_px) & np.isfinite(c_py) & np.isfinite(c_pz) & np.isfinite(c_vx) & np.isfinite(c_vy) & np.isfinite(c_vz)
    p.c_next_pz = _next(c_pz, np.nan)
    r_z_pos_sgn = np.ones(n_r, dtype=np.int8)
    for ri, r in enumerate(rallies):
        zs = r.get("_z_pos_sgn")
        if zs is not None:
            r_z_pos_sgn[ri] = 1 if int(zs) >= 0 else -1
        elif n_c:
            s_i, e_i = int(r_starts[ri]), int(r_ends[ri])
            pz_r = c_pz[s_i:e_i]
            m_r = np.isfinite(pz_r) & (np.abs(pz_r) > 1.0)
            if m_r.any():
                votes = int(np.sum(p.c_side[s_i:e_i][m_r] * np.where(pz_r[m_r] >= 0.0, 1, -1)))
                r_z_pos_sgn[ri] = 1 if votes >= 0 else -1
    p.r_z_pos_sgn = r_z_pos_sgn

    # Grades
    if n_c:
        p.c_is_lib = (~p.c_is_first) & (p.c_side != p.c_prev_side) & (p.c_kind != kind_to_id.get("block", -1))
        p.c_pg = _pass_grade_vec(
            p.c_is_last, p.c_side, p.c_kind, p.c_won, p.c_next_side, p.c_next_kind,
            p.c_next2_side, p.c_next2_kind, p.c_is_penult, kind_to_id,
            c_next_pz=p.c_next_pz, c_z_pos_sgn=p.r_z_pos_sgn[p.c_rally],
        )
        p.c_sg = _setter_grade_vec(
            p.c_is_last, p.c_is_penult, p.c_side, p.c_kind, p.c_won,
            p.c_next_side, p.c_next_kind, kind_to_id,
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

    r_zf = np.ones(n_r, dtype=np.int8)
    r_hw = np.full(n_r, np.nan, dtype=np.float64)
    r_hl = np.full(n_r, np.nan, dtype=np.float64)
    r_fx = np.full(n_r, np.nan, dtype=np.float64)
    r_fz = np.full(n_r, np.nan, dtype=np.float64)
    for ri, r in enumerate(rallies):
        if r.get("z_flip") is not None:
            r_zf[ri] = int(r["z_flip"])
        if r.get("half_w") is not None:
            r_hw[ri] = float(r["half_w"])
        if r.get("half_l") is not None:
            r_hl[ri] = float(r["half_l"])
        fp = r.get("floor_p")
        if isinstance(fp, (list, tuple)) and len(fp) == 3:
            r_fx[ri], r_fz[ri] = float(fp[0]), float(fp[2])
    p.r_z_flip, p.r_hw, p.r_hl = r_zf, r_hw, r_hl
    p.r_fx, p.r_fz = r_fx, r_fz
    p.r_has_floor = np.isfinite(r_fx) & np.isfinite(r_fz)
    if n_c and any(r.get("_snaps") and r.get("_slot_map") for r in rallies):
        import vbr_spatial
        p.c_sp_feats, p.c_has_sp = vbr_spatial.pack_threat_spatial_arrays(rallies, r_starts, n_c)
    else:
        p.c_sp_feats = np.full((n_c, 8), np.nan, dtype=np.float64)
        p.c_has_sp = np.zeros(n_c, dtype=bool)
    return p
