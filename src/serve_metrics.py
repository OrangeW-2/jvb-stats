"""Independent serve-pressure metrics (c1+c2+spatial disruption oracle + equalized Serve-RAPM).

Strictly independent of Libero's `pass_grade_dv` so serve grading never inherits
setter-error or block-neutralization adjustments meant for receivers.
Quantifies non-ace disruption via a 5-fold session-grouped OOF ridge controlling
for opposing receiving-team strength (c1/c2 contact quality, 2T offense vs
overpasses, setter/non-setter disruption, c2 set power, pass-to-set time dt12,
and receive/set coordinates when present) while keeping `RCV_SET_ERR` uncensored.
Pure Python + NumPy + `fast_ml.py` (zero scipy/sklearn).
"""

from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import os
from typing import Any

import numpy as np

import fast_ml
import pbp_arrays as pa
import role_fast as rf
import role_metrics as rm

RECENT_WINDOW_DAYS = 7
SRV_EFF_SHRINK = 40.0
SPEC_VPM_SHRINK = 150.0
SRV_QUAL_MIN_RALLIES = 300
SRV_QUAL_MIN_N = 35
RB_PRIOR_M = 15.0

# 3.0x disruption weight balances aces/faults (~46%) and non-ace disruption (~54%)
# in top-quartile lobbies and peaks Q4-5 split-half reliability and y_won correlation.
DISR_WEIGHT = 3.0
DISR_RIDGE_LAM = 10.0

DT12_MIN_S = 0.05
DT12_MAX_S = 4.0
DT12_FAST_S = 0.85
DT12_HIGH_S = 1.80
C2_POW_MID = 0.40
C2_POW_HIGH = 0.70
C1_DEEP_Z = 11.0
C1_HIGH_PY = 1.4
C2_FAR_Z = 3.5
RCV_MOVE_LONG_M = 4.5

RAPM_ALPHA_SRV = 180.0
RAPM_ALPHA_RCV = 60.0
RAPM_ALPHA_MATE = 250.0
RAPM_ALPHA_COV = 5.0

TERM_RB_VALS: dict[str, float] = {
    "TERM_ACE": 1.0,
    "TERM_ERR": 0.0,
    "RCV_ERR_SHANK": 1.0,
    "RCV_DIRECT_WIN": 0.0,
    "RCV_SET_ERR": 1.0,
    "RCV_SET_WIN": 0.0,
}

G3_RB_GRADES = frozenset({
    "RCV_G3_DISR_SET",
    "RCV_G3_CLEAN_SET",
    "RCV_G3_2T_NONSET",
    "RCV_G3_2T_SETTER",
})

_RB_NAMES = (
    "TERM_ACE", "TERM_ERR", "RCV_ERR_SHANK", "RCV_DIRECT_WIN", "RCV_CAROM_ALIVE",
    "RCV_BLK_CONTEST", "RCV_OVERPASS_ALIVE", "RCV_SET_ERR", "RCV_SET_WIN", "RCV_T2_OVERPASS",
    "RCV_G3_DISR_SET", "RCV_G3_CLEAN_SET", "RCV_G2_TIP_DISR", "RCV_G2_TIP_CLEAN",
    "RCV_G1_OOS", "RCV_G3_2T_NONSET", "RCV_G3_2T_SETTER",
)
_RB_ID = {g: i for i, g in enumerate(_RB_NAMES)}
_RB_TERM_MASK = np.array([g in TERM_RB_VALS for g in _RB_NAMES], dtype=bool)
_RB_TERM_VALS = np.array([TERM_RB_VALS.get(g, 0.5) for g in _RB_NAMES], dtype=np.float64)


def _classify_serve_rb(
    cs: list[dict[str, Any]],
    side: int,
    won: int,
    sess: str,
    desig_setters: set[tuple[str, str]],
    desig_spikers: set[tuple[str, str]],
) -> tuple[str, bool, bool, bool, bool, bool, bool]:
    """Classify a serve rally into an independent serve grade and box flags.

    Returns (rb_g, has_rcv, is_ace, is_err, is_set_rcv, has_t2_set, is_nonset_t2).
    """
    L = len(cs)
    c1 = cs[1] if L >= 2 and cs[1]["side"] != side and cs[1]["kind"] != "block" else None
    c2 = cs[2] if (c1 is not None and L >= 3 and cs[2]["side"] == -side) else None

    c1_role = "NONE"
    if c1 is not None:
        rk = c1.get("key")
        if not rk or rk.startswith("CPU::"):
            c1_role = "CPU"
        elif (sess, rk) in desig_setters:
            c1_role = "SETTER"
        elif (sess, rk) in desig_spikers:
            c1_role = "SPIKER"
        else:
            c1_role = "LIBERO"
    t2_desig = bool(c2 is not None and (sess, c2.get("key")) in desig_setters)

    if L == 1 or c1 is None:
        # Includes same-side carom serve fouls (0% win) and rare net anomalies.
        rb_g = "TERM_ACE" if won else "TERM_ERR"
    elif L == 2:
        rb_g = "RCV_ERR_SHANK" if won else "RCV_DIRECT_WIN"
    elif c1["kind"] == "carom":
        rb_g = "RCV_CAROM_ALIVE"
    elif cs[2]["side"] == side:
        rb_g = "RCV_BLK_CONTEST" if cs[2]["kind"] == "block" else "RCV_OVERPASS_ALIVE"
    else:
        c2k = c2["kind"]
        if c2k == "set":
            if L == 3:
                rb_g = "RCV_SET_ERR" if won else "RCV_SET_WIN"
            elif cs[3]["side"] != -side:
                rb_g = "RCV_T2_OVERPASS"
            else:
                c3k = cs[3]["kind"]
                if c3k in ("attack", "dump"):
                    rb_g = "RCV_G3_DISR_SET" if (c1_role == "SETTER" or not t2_desig) else "RCV_G3_CLEAN_SET"
                elif c3k == "tip":
                    rb_g = "RCV_G2_TIP_DISR" if (c1_role == "SETTER" or not t2_desig) else "RCV_G2_TIP_CLEAN"
                else:
                    rb_g = "RCV_G1_OOS"
        elif c2k in ("attack", "dump"):
            rb_g = "RCV_G3_2T_NONSET" if (c1_role == "SETTER" or not t2_desig) else "RCV_G3_2T_SETTER"
        elif c2k == "tip":
            rb_g = "RCV_G2_TIP_DISR" if c1_role == "SETTER" else "RCV_G2_TIP_CLEAN"
        else:
            rb_g = "RCV_G1_OOS"

    has_rcv = c1 is not None
    is_nt_ace = L == 1 and won == 1
    is_tch_ace = has_rcv and L == 2 and won == 1 and cs[1]["kind"] in pa.SERVE_FAILED_RETURN_KINDS
    is_err = (L == 1 and won == 0) or (L >= 2 and c1 is None and won == 0)
    is_set_rcv = has_rcv and (c1_role == "SETTER")
    has_t2_set = has_rcv and c2 is not None and c2["kind"] == "set"
    is_nonset_t2 = has_t2_set and (not t2_desig)
    return rb_g, has_rcv, (is_nt_ace or is_tch_ace), is_err, is_set_rcv, has_t2_set, is_nonset_t2


def _sb_corr(x: np.ndarray, y: np.ndarray) -> tuple[float, float, int] | None:
    m = np.isfinite(x) & np.isfinite(y)
    n = int(m.sum())
    if n < 5 or float(np.std(x[m])) < 1e-12 or float(np.std(y[m])) < 1e-12:
        return None
    r = float(np.corrcoef(x[m], y[m])[0, 1])
    sb = (2.0 * r / (1.0 + r)) if (1.0 + r) > 1e-9 else 0.0
    return (r, sb, n)


def _split_half_raw(
    sk_arr: np.ndarray,
    parity_even: np.ndarray,
    vals: np.ndarray,
    n_srv: int,
    min_each: int,
) -> float | None:
    ce = np.bincount(sk_arr[parity_even], minlength=n_srv)
    co = np.bincount(sk_arr[~parity_even], minlength=n_srv)
    ks = np.flatnonzero((ce >= min_each) & (co >= min_each))
    if ks.size < 5:
        return None
    se = np.bincount(sk_arr[parity_even], weights=vals[parity_even], minlength=n_srv)
    so = np.bincount(sk_arr[~parity_even], weights=vals[~parity_even], minlength=n_srv)
    res = _sb_corr(se[ks] / ce[ks], so[ks] / co[ks])
    return round(res[1], 4) if res is not None else None


def _extract_contact_tyz(flat_cs: list[dict[str, Any]], c_idx: np.ndarray, mask: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Extract (t, py, |pz|) with NaN for missing values (never zero-fill)."""
    n = int(c_idx.size)
    t_arr = np.full(n, np.nan, dtype=np.float64)
    py_arr = np.full(n, np.nan, dtype=np.float64)
    az_arr = np.full(n, np.nan, dtype=np.float64)
    for i in np.flatnonzero(mask).tolist():
        c = flat_cs[int(c_idx[i])]
        tv = c.get("t")
        if tv is not None:
            t_arr[i] = float(tv)
        pv = c.get("p")
        if isinstance(pv, (list, tuple)) and len(pv) == 3:
            py_arr[i] = float(pv[1])
            az_arr[i] = abs(float(pv[2]))
    return t_arr, py_arr, az_arr


def _extract_srv_snaps(
    rallies: list[dict[str, Any]],
    ri_arr: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Read compact `_srv_snap = (c1_dive, c1_2dive, rcv_move_m)` with NaN for missing distance."""
    n = int(ri_arr.size)
    has_snap = np.zeros(n, dtype=bool)
    c1_dive = np.zeros(n, dtype=bool)
    c1_2dive = np.zeros(n, dtype=bool)
    rcv_move = np.full(n, np.nan, dtype=np.float64)
    for i in range(n):
        tup = rallies[int(ri_arr[i])].get("_srv_snap")
        if tup is None:
            continue
        has_snap[i] = True
        c1_dive[i] = bool(tup[0])
        c1_2dive[i] = bool(tup[1])
        rcv_move[i] = float(tup[2])
    return has_snap, c1_dive, c1_2dive, rcv_move


def _build_disruption_features(
    is_vbr: np.ndarray,
    has_coord: np.ndarray,
    has_snap: np.ndarray,
    c1_dive: np.ndarray,
    c1_2dive: np.ndarray,
    rcv_move: np.ndarray,
    m_carom: np.ndarray,
    m_ovp_blk: np.ndarray,
    m_ovp_alv: np.ndarray,
    m_c2_bmp: np.ndarray,
    m_c2_2t_tip_s: np.ndarray,
    m_c2_2t_att_s: np.ndarray,
    m_c2_2t_dmp_s: np.ndarray,
    m_c2_2t_off_ns: np.ndarray,
    m_c1_set_rcv: np.ndarray,
    m_c2_nonset: np.ndarray,
    m_c2s: np.ndarray,
    c2_pow: np.ndarray,
    m_c1_shk_vbr: np.ndarray,
    dt12: np.ndarray,
    c1_py: np.ndarray,
    c1_az: np.ndarray,
    c2_az: np.ndarray,
    has_c1: np.ndarray,
    has_c2: np.ndarray,
) -> np.ndarray:
    """Build pure c1+c2+spatial+snapshot disruption design matrix (no c3 noise, no is_float tag)."""
    has_t12 = has_c2 & np.isfinite(dt12) & (dt12 > DT12_MIN_S) & (dt12 < DT12_MAX_S)
    has_p1 = has_c1 & np.isfinite(c1_az) & np.isfinite(c1_py)
    has_p2 = m_c2s & np.isfinite(c2_az)
    c2_pow_ok = m_c2s & np.isfinite(c2_pow)
    is_deep = has_p1 & (c1_az >= C1_DEEP_Z)
    return np.column_stack([
        is_vbr.astype(np.float64),
        has_coord.astype(np.float64),
        has_snap.astype(np.float64),
        m_carom.astype(np.float64),
        m_ovp_blk.astype(np.float64),
        m_ovp_alv.astype(np.float64),
        m_c2_bmp.astype(np.float64),
        m_c2_2t_tip_s.astype(np.float64),
        m_c2_2t_att_s.astype(np.float64),
        m_c2_2t_dmp_s.astype(np.float64),
        m_c2_2t_off_ns.astype(np.float64),
        m_c1_set_rcv.astype(np.float64),
        m_c2_nonset.astype(np.float64),
        (c2_pow_ok & (c2_pow >= C2_POW_HIGH)).astype(np.float64),
        (c2_pow_ok & (c2_pow >= C2_POW_MID) & (c2_pow < C2_POW_HIGH)).astype(np.float64),
        m_c1_shk_vbr.astype(np.float64),
        (has_t12 & (dt12 < DT12_FAST_S)).astype(np.float64),
        (has_t12 & (dt12 >= DT12_HIGH_S)).astype(np.float64),
        (is_deep & (~has_snap)).astype(np.float64),
        (is_deep & has_snap & (~c1_dive)).astype(np.float64),
        (is_deep & has_snap & c1_dive).astype(np.float64),
        (has_snap & c1_2dive).astype(np.float64),
        (has_snap & np.isfinite(rcv_move) & (rcv_move >= RCV_MOVE_LONG_M)).astype(np.float64),
        (has_p1 & (c1_py >= C1_HIGH_PY)).astype(np.float64),
        (has_p2 & (c2_az >= C2_FAR_Z)).astype(np.float64),
    ])


def _cohort_center_inplace(
    out: np.ndarray,
    vals: np.ndarray,
    mask: np.ndarray,
    is_vbr: np.ndarray,
    has_coord: np.ndarray,
    has_snap: np.ndarray,
) -> None:
    for bv in (False, True):
        for bh in (False, True):
            for bs in (False, True):
                mc = mask & (is_vbr == bv) & (has_coord == bh) & (has_snap == bs)
                if mc.any():
                    out[mc] = vals[mc] - float(vals[mc].mean())


def _extract_serves_packed(p, sess_fold, desig_setters, desig_spikers, n_folds: int, rallies: list[dict[str, Any]]):
    """Vectorized serve extraction, c1+c2 disruption features, and sparse M2 matrix."""
    if p.n_r == 0 or p.n_c == 0:
        return None
    pid_hum = rf.human_pid_mask(p)
    n_pid = p.n_pid
    srv_r = np.flatnonzero(p.r_is_serve)
    if srv_r.size == 0:
        return None
    c0 = p.r_starts[srv_r]
    c0_pid = p.c_pid[c0]
    hum_srv = (c0_pid >= 0) & pid_hum[np.clip(c0_pid, 0, max(n_pid - 1, 0))]
    srv_r = srv_r[hum_srv]
    if srv_r.size == 0:
        return None
    c0 = c0[hum_srv]
    c0_pid = c0_pid[hum_srv]
    n_ev = int(srv_r.size)
    L = p.r_lens[srv_r]
    side = p.c_side[c0]
    won = (side == p.r_win[srv_r])
    y_won = won.astype(np.float64)
    r_sess = p.r_sess[srv_r]
    fold_of_sess = np.array([int(sess_fold.get(s, 0)) % n_folds for s in p.sess_names], dtype=np.int32)
    folds = fold_of_sess[r_sess]
    rec_cutoff = float(p.r_ts.max()) - RECENT_WINDOW_DAYS * 86400.0
    is_rec_arr = p.r_ts[srv_r] >= rec_cutoff
    is_5v5_arr = p.r_is_5v5[srv_r]
    has_coord_arr = p.c_has_coord[c0]
    is_flt_arr = p.c_is_flt[c0]
    flat_cs = p.flat_contacts
    is_vbr_arr = np.fromiter((bool(flat_cs[int(ci)].get("t") is not None) for ci in c0), dtype=bool, count=n_ev)

    set_mat, _ = rf._designation_matrices(p, desig_setters, desig_spikers)
    k2i = p.kind_to_id
    blk_id = k2i.get("block", -1); car_id = k2i.get("carom", -1); set_id = k2i.get("set", -1)
    att_id = k2i.get("attack", -1); dmp_id = k2i.get("dump", -1); tip_id = k2i.get("tip", -1)
    shk_id = k2i.get("shank", -1); bmp_id = k2i.get("bump", -1); dig_id = k2i.get("dig", -1)
    n_c = p.n_c
    srv_failed_k = np.zeros(len(p.kinds), dtype=bool)
    for kn in pa.SERVE_FAILED_RETURN_KINDS:
        if kn in k2i:
            srv_failed_k[k2i[kn]] = True

    c1_ci = np.minimum(c0 + 1, n_c - 1)
    has_c1 = (L >= 2) & (p.c_side[c1_ci] != side) & (p.c_kind[c1_ci] != blk_id)
    c1_pid = np.where(has_c1, p.c_pid[c1_ci], -1)
    c1_hum = has_c1 & (c1_pid >= 0) & pid_hum[np.clip(c1_pid, 0, max(n_pid - 1, 0))]
    c1_is_set = c1_hum & set_mat[r_sess, np.clip(c1_pid, 0, max(n_pid - 1, 0))]
    c1_k = np.where(has_c1, p.c_kind[c1_ci], -1)

    c2_ci = np.minimum(c0 + 2, n_c - 1)
    has_c2 = has_c1 & (L >= 3) & (p.c_side[c2_ci] == -side)
    c2_pid = np.where(has_c2, p.c_pid[c2_ci], -1)
    c2_hum = has_c2 & (c2_pid >= 0) & pid_hum[np.clip(c2_pid, 0, max(n_pid - 1, 0))]
    t2_desig = c2_hum & set_mat[r_sess, np.clip(c2_pid, 0, max(n_pid - 1, 0))]
    c2_k = p.c_kind[c2_ci]
    c2_pow = np.where(has_c2, p.c_pow[c2_ci], np.nan)

    is_ace_arr = ((L == 1) & won) | (has_c1 & (L == 2) & won & srv_failed_k[p.c_kind[c1_ci]])
    m_term = (L == 1) | (~has_c1)
    is_err_arr = (~won) & m_term
    m_alive = has_c1 & (L >= 3)
    m_non_carom_c2 = m_alive & has_c2 & (c1_k != car_id)
    m_carom = m_alive & (c1_k == car_id)
    m_ovp_blk = m_alive & (c1_k != car_id) & (~has_c2) & (c2_k == blk_id)
    m_ovp_alv = m_alive & (c1_k != car_id) & (~has_c2) & (c2_k != blk_id)
    m_c2s = m_non_carom_c2 & (c2_k == set_id)
    m_c2_bmp = m_non_carom_c2 & ((c2_k == bmp_id) | (c2_k == shk_id) | (c2_k == dig_id) | (c2_k == car_id))
    m_c2_2t_tip_s = m_non_carom_c2 & (c2_k == tip_id) & t2_desig
    m_c2_2t_att_s = m_non_carom_c2 & (c2_k == att_id) & t2_desig
    m_c2_2t_dmp_s = m_non_carom_c2 & (c2_k == dmp_id) & t2_desig
    m_c2_2t_off_ns = m_non_carom_c2 & ((c2_k == att_id) | (c2_k == tip_id) | (c2_k == dmp_id)) & (~t2_desig)
    is_set_rcv_arr = has_c1 & c1_is_set
    has_t2_set_arr = has_c2 & (c2_k == set_id)
    is_nonset_t2_arr = has_t2_set_arr & (~t2_desig)
    m_c1_shk_vbr = m_alive & (c1_k != car_id) & is_vbr_arr & (c1_k == shk_id)

    has_snap_arr, c1_dive_arr, c1_2dive_arr, rcv_move_arr = _extract_srv_snaps(rallies, srv_r)
    t1, c1_py, c1_az = _extract_contact_tyz(flat_cs, c1_ci, has_c1)
    t2, _, c2_az = _extract_contact_tyz(flat_cs, c2_ci, has_c2)
    dt12 = t2 - t1
    x_disr = _build_disruption_features(
        is_vbr_arr, has_coord_arr, has_snap_arr, c1_dive_arr, c1_2dive_arr, rcv_move_arr,
        m_carom, m_ovp_blk, m_ovp_alv, m_c2_bmp,
        m_c2_2t_tip_s, m_c2_2t_att_s, m_c2_2t_dmp_s, m_c2_2t_off_ns,
        is_set_rcv_arr, m_c2s & (~t2_desig), m_c2s, c2_pow, m_c1_shk_vbr,
        dt12, c1_py, c1_az, c2_az, has_c1, has_c2,
    )
    is_clean_att_arr = (
        has_c1 & (~c1_is_set) & (~(is_vbr_arr & (c1_k == shk_id)))
        & (
            (m_c2s & t2_desig & (np.isfinite(c2_pow) & (c2_pow < C2_POW_HIGH)))
            | m_c2_2t_att_s | m_c2_2t_tip_s | m_c2_2t_dmp_s
        )
    )

    # Sparse matrix columns: [servers, opp_team, srv_mates excl. server, is_5v5, has_coord]
    s_is1 = (side == 1)[:, None]
    opp_pad = np.where(s_is1, p.tn_pad[srv_r], p.tp_pad[srv_r])
    opp_len = np.where(side == 1, p.tn_len_pad[srv_r], p.tp_len_pad[srv_r])
    own_pad = np.where(s_is1, p.tp_pad[srv_r], p.tn_pad[srv_r])
    own_len = np.where(side == 1, p.tp_len_pad[srv_r], p.tn_len_pad[srv_r])
    max_m = opp_pad.shape[1]
    sids = np.arange(max_m, dtype=np.int32)[None, :]
    opp_v = sids < opp_len[:, None]
    own_v = sids < own_len[:, None]
    is_sk = own_v & (own_pad == c0_pid[:, None])
    first_sk = is_sk & (np.cumsum(is_sk, axis=1) == 1)
    mat_v = own_v & (~first_sk)

    def _remap_pids(pids_used: np.ndarray) -> tuple[list[str], np.ndarray]:
        u = pa.unique_sorted(pids_used)
        u_sorted = sorted(u.tolist(), key=lambda pid: p.pid_keys[int(pid)])
        lut = np.full(n_pid, -1, dtype=np.int32)
        for i, pid in enumerate(u_sorted):
            lut[pid] = i
        return [p.pid_keys[int(pid)] for pid in u_sorted], lut

    all_servers, s_lut = _remap_pids(c0_pid)
    all_rcvs, r_lut = _remap_pids(opp_pad[opp_v]) if opp_v.any() else ([], np.full(n_pid, -1, dtype=np.int32))
    all_mates, m_lut = _remap_pids(own_pad[mat_v]) if mat_v.any() else ([], np.full(n_pid, -1, dtype=np.int32))
    n_srv, n_rcv, n_mat = len(all_servers), len(all_rcvs), len(all_mates)
    rcv_off = n_srv; mat_off = n_srv + n_rcv; m5_col = mat_off + n_mat; hc_col = m5_col + 1; n_cols = hc_col + 1

    width = 1 + 2 * max_m + 2
    cols_mat = np.full((n_ev, width), -1, dtype=np.int32)
    vals_mat = np.zeros((n_ev, width), dtype=np.float64)
    sk_arr = s_lut[c0_pid]
    cols_mat[:, 0] = sk_arr; vals_mat[:, 0] = 1.0
    opp_cols = cols_mat[:, 1:1 + max_m]; opp_vals = vals_mat[:, 1:1 + max_m]
    if opp_v.any():
        opp_cols[opp_v] = rcv_off + r_lut[opp_pad[opp_v]]
        opp_vals[opp_v] = np.broadcast_to((-1.0 / np.maximum(1, opp_len))[:, None], opp_v.shape)[opp_v]
    mat_cols = cols_mat[:, 1 + max_m:1 + 2 * max_m]; mat_vals = vals_mat[:, 1 + max_m:1 + 2 * max_m]
    if mat_v.any():
        mat_cnt = np.maximum(1, mat_v.sum(axis=1))
        mat_cols[mat_v] = mat_off + m_lut[own_pad[mat_v]]
        mat_vals[mat_v] = np.broadcast_to((1.0 / mat_cnt)[:, None], mat_v.shape)[mat_v]
    cols_mat[is_5v5_arr, -2] = m5_col; vals_mat[is_5v5_arr, -2] = 1.0
    cols_mat[has_coord_arr, -1] = hc_col; vals_mat[has_coord_arr, -1] = 1.0
    valid_m = cols_mat >= 0
    rows_arr = np.repeat(np.arange(n_ev, dtype=np.int32), valid_m.sum(axis=1))
    x_full = fast_ml.SparseMat(n_ev, n_cols, rows_arr, cols_mat[valid_m], vals_mat[valid_m])
    return (
        n_ev, srv_r.astype(np.int32), r_sess.astype(np.int32), folds, is_vbr_arr, has_coord_arr, has_snap_arr, y_won,
        m_alive, x_disr, is_clean_att_arr,
        all_servers, n_srv, n_rcv, n_mat, rcv_off, mat_off, m5_col, n_cols,
        sk_arr, x_full, opp_cols, opp_vals,
        is_flt_arr, is_rec_arr, has_c1, is_ace_arr, is_err_arr,
        is_set_rcv_arr, has_t2_set_arr, is_nonset_t2_arr,
    )


def _extract_serves_unpacked(rallies, sess_fold, desig_setters, desig_spikers, n_folds: int):
    """Scalar fallback mirroring `_extract_serves_packed` for direct unit-test calls."""
    rec_cutoff = max(float(r["ts"]) for r in rallies) - RECENT_WINDOW_DAYS * 86400.0
    sessions = sorted({r["session"] for r in rallies})
    sess_idx_map = {s: i for i, s in enumerate(sessions)}
    evs: list[tuple] = []
    for ri, r in enumerate(rallies):
        cs = r.get("contacts") or []
        if not cs or cs[0].get("kind") != "serve":
            continue
        c0 = cs[0]; sk = c0.get("key")
        if not sk or sk.startswith("CPU::"):
            continue
        side = int(c0["side"]); won = 1 if side == int(r["winner_side"]) else 0
        sess = r["session"]; fold = int(sess_fold.get(sess, 0)) % n_folds
        mode = r.get("mode", "4v4"); is_5v5 = mode == "5v5"
        opp_team = pa._pad_team(r["team_neg"] if side == 1 else r["team_pos"], mode)
        srv_mates = list(pa._pad_team(r["team_pos"] if side == 1 else r["team_neg"], mode))
        if sk in srv_mates:
            srv_mates.remove(sk)
        has_coord = isinstance(c0.get("p"), (list, tuple)) and isinstance(c0.get("d"), (list, tuple))
        is_vbr = c0.get("t") is not None
        _, has_rcv, is_ace, is_err, is_set_rcv, has_t2_set, is_nonset_t2 = _classify_serve_rb(
            cs, side, won, sess, desig_setters, desig_spikers
        )
        L = len(cs)
        c1 = cs[1] if has_rcv else None
        c2 = cs[2] if (has_rcv and L >= 3 and cs[2]["side"] == -side) else None
        c1k = c1["kind"] if c1 is not None else ""
        c2k = c2["kind"] if c2 is not None else ""
        c2_raw_k = cs[2]["kind"] if (has_rcv and L >= 3) else ""
        t2_desig = bool(c2 is not None and (sess, c2.get("key")) in desig_setters)
        c2_pow = float(c2["power"]) if (c2 is not None and c2.get("power") is not None) else np.nan
        t1 = float(c1["t"]) if (c1 is not None and c1.get("t") is not None) else np.nan
        t2 = float(c2["t"]) if (c2 is not None and c2.get("t") is not None) else np.nan
        p1 = c1.get("p") if c1 is not None else None
        p2 = c2.get("p") if c2 is not None else None
        c1_py = float(p1[1]) if (isinstance(p1, (list, tuple)) and len(p1) == 3) else np.nan
        c1_az = abs(float(p1[2])) if (isinstance(p1, (list, tuple)) and len(p1) == 3) else np.nan
        c2_az = abs(float(p2[2])) if (isinstance(p2, (list, tuple)) and len(p2) == 3) else np.nan
        evs.append((
            ri, sess_idx_map[sess], fold, sk, opp_team, srv_mates, is_5v5, is_vbr, has_coord,
            bool(c0.get("is_float")), float(r["ts"]) >= rec_cutoff, won,
            has_rcv, L >= 3 and has_rcv, c2 is not None, c1k, c2k, c2_raw_k, t2_desig,
            c2_pow, t2 - t1, c1_py, c1_az, c2_az,
            is_ace, is_err, is_set_rcv, has_t2_set, is_nonset_t2,
        ))
    if not evs:
        return None
    n_ev = len(evs)
    ri_arr = np.array([e[0] for e in evs], dtype=np.int32)
    sess_i_arr = np.array([e[1] for e in evs], dtype=np.int32)
    folds = np.array([e[2] for e in evs], dtype=np.int32)
    is_vbr_arr = np.array([e[7] for e in evs], dtype=bool)
    has_coord_arr = np.array([e[8] for e in evs], dtype=bool)
    y_won = np.array([e[11] for e in evs], dtype=np.float64)
    has_c1 = np.array([e[12] for e in evs], dtype=bool)
    m_alive = np.array([e[13] for e in evs], dtype=bool)
    has_c2 = np.array([e[14] for e in evs], dtype=bool)
    c1k_a = [e[15] for e in evs]; c2k_a = [e[16] for e in evs]; c2rk_a = [e[17] for e in evs]
    t2_desig = np.array([e[18] for e in evs], dtype=bool)
    c2_pow = np.array([e[19] for e in evs], dtype=np.float64)
    dt12 = np.array([e[20] for e in evs], dtype=np.float64)
    c1_py = np.array([e[21] for e in evs], dtype=np.float64)
    c1_az = np.array([e[22] for e in evs], dtype=np.float64)
    c2_az = np.array([e[23] for e in evs], dtype=np.float64)
    is_ace_arr = np.array([e[24] for e in evs], dtype=bool)
    is_err_arr = np.array([e[25] for e in evs], dtype=bool)
    is_set_rcv_arr = has_c1 & np.array([e[26] for e in evs], dtype=bool)
    has_t2_set_arr = has_c1 & np.array([e[27] for e in evs], dtype=bool)
    is_nonset_t2_arr = has_t2_set_arr & np.array([e[28] for e in evs], dtype=bool)

    c1_is_car = np.array([k == "carom" for k in c1k_a], dtype=bool)
    c1_is_shk = np.array([k == "shank" for k in c1k_a], dtype=bool)
    c2_is_blk = np.array([k == "block" for k in c2rk_a], dtype=bool)
    c2_is_bmp = np.array([k in ("bump", "shank", "dig", "carom") for k in c2k_a], dtype=bool)
    c2_is_tip = np.array([k == "tip" for k in c2k_a], dtype=bool)
    c2_is_att = np.array([k == "attack" for k in c2k_a], dtype=bool)
    c2_is_dmp = np.array([k == "dump" for k in c2k_a], dtype=bool)
    m_nc2 = m_alive & has_c2 & (~c1_is_car)
    m_carom = m_alive & c1_is_car
    m_ovp_blk = m_alive & (~c1_is_car) & (~has_c2) & c2_is_blk
    m_ovp_alv = m_alive & (~c1_is_car) & (~has_c2) & (~c2_is_blk)
    m_c2s = has_t2_set_arr & m_nc2
    m_c2_bmp = m_nc2 & c2_is_bmp
    m_c2_2t_tip_s = m_nc2 & c2_is_tip & t2_desig
    m_c2_2t_att_s = m_nc2 & c2_is_att & t2_desig
    m_c2_2t_dmp_s = m_nc2 & c2_is_dmp & t2_desig
    m_c2_2t_off_ns = m_nc2 & (c2_is_att | c2_is_tip | c2_is_dmp) & (~t2_desig)
    has_snap_arr, c1_dive_arr, c1_2dive_arr, rcv_move_arr = _extract_srv_snaps(rallies, ri_arr)
    m_c1_shk_vbr = m_alive & (~c1_is_car) & is_vbr_arr & c1_is_shk
    x_disr = _build_disruption_features(
        is_vbr_arr, has_coord_arr, has_snap_arr, c1_dive_arr, c1_2dive_arr, rcv_move_arr,
        m_carom, m_ovp_blk, m_ovp_alv, m_c2_bmp,
        m_c2_2t_tip_s, m_c2_2t_att_s, m_c2_2t_dmp_s, m_c2_2t_off_ns,
        is_set_rcv_arr, m_c2s & (~t2_desig), m_c2s, c2_pow, m_c1_shk_vbr,
        dt12, c1_py, c1_az, c2_az, has_c1, has_c2,
    )
    is_clean_att_arr = (
        has_c1 & (~is_set_rcv_arr) & (~(is_vbr_arr & c1_is_shk))
        & (
            (m_c2s & t2_desig & (np.isfinite(c2_pow) & (c2_pow < C2_POW_HIGH)))
            | m_c2_2t_att_s | m_c2_2t_tip_s | m_c2_2t_dmp_s
        )
    )

    all_servers = sorted({e[3] for e in evs}); s2i = {k: i for i, k in enumerate(all_servers)}; n_srv = len(all_servers)
    all_rcvs = sorted({p for e in evs for p in e[4]}); r2i = {k: i for i, k in enumerate(all_rcvs)}; n_rcv = len(all_rcvs)
    all_mates = sorted({p for e in evs for p in e[5]}); m2i = {k: i for i, k in enumerate(all_mates)}; n_mat = len(all_mates)
    rcv_off = n_srv; mat_off = n_srv + n_rcv; m5_col = mat_off + n_mat; hc_col = m5_col + 1; n_cols = hc_col + 1
    max_r = max((len(e[4]) for e in evs), default=0); max_m = max((len(e[5]) for e in evs), default=0)
    width = 1 + max_r + max_m + 2
    cols_mat = np.full((n_ev, width), -1, dtype=np.int32); vals_mat = np.zeros((n_ev, width), dtype=np.float64)
    sk_arr = np.array([s2i[e[3]] for e in evs], dtype=np.int32)
    cols_mat[:, 0] = sk_arr; vals_mat[:, 0] = 1.0
    m5_pos = 1 + max_r + max_m
    m5_mask = np.array([e[6] for e in evs], dtype=bool)
    cols_mat[m5_mask, m5_pos] = m5_col; vals_mat[m5_mask, m5_pos] = 1.0
    cols_mat[has_coord_arr, m5_pos + 1] = hc_col; vals_mat[has_coord_arr, m5_pos + 1] = 1.0
    opp_cols = cols_mat[:, 1:1 + max_r]; opp_vals = vals_mat[:, 1:1 + max_r]
    mat_cols = cols_mat[:, 1 + max_r:1 + max_r + max_m]; mat_vals = vals_mat[:, 1 + max_r:1 + max_r + max_m]
    for i, e in enumerate(evs):
        opp_t = e[4]; nr_i = len(opp_t)
        if nr_i:
            inv_r = -1.0 / nr_i
            for j, rp in enumerate(opp_t):
                opp_cols[i, j] = rcv_off + r2i[rp]; opp_vals[i, j] = inv_r
        srv_m = e[5]; nm_i = len(srv_m)
        if nm_i:
            inv_m = 1.0 / nm_i
            for j, mp in enumerate(srv_m):
                mat_cols[i, j] = mat_off + m2i[mp]; mat_vals[i, j] = inv_m
    valid_m = cols_mat >= 0
    rows_arr = np.repeat(np.arange(n_ev, dtype=np.int32), valid_m.sum(axis=1))
    x_full = fast_ml.SparseMat(n_ev, n_cols, rows_arr, cols_mat[valid_m], vals_mat[valid_m])
    is_flt_arr = np.array([e[9] for e in evs], dtype=bool)
    is_rec_arr = np.array([e[10] for e in evs], dtype=bool)
    return (
        n_ev, ri_arr, sess_i_arr, folds, is_vbr_arr, has_coord_arr, has_snap_arr, y_won,
        m_alive, x_disr, is_clean_att_arr,
        all_servers, n_srv, n_rcv, n_mat, rcv_off, mat_off, m5_col, n_cols,
        sk_arr, x_full, opp_cols, opp_vals,
        is_flt_arr, is_rec_arr, has_c1, is_ace_arr, is_err_arr,
        is_set_rcv_arr, has_t2_set_arr, is_nonset_t2_arr,
    )


def _fit_disruption_oof(
    x_full: fast_ml.SparseMat,
    x_disr: np.ndarray,
    y_won: np.ndarray,
    m_alive: np.ndarray,
    folds: np.ndarray,
    n_folds: int,
    opp_cols: np.ndarray,
    opp_vals: np.ndarray,
    rcv_off: int,
    mat_off: int,
    pen: np.ndarray,
    n_workers: int,
) -> np.ndarray:
    """Fit 5-fold session-grouped OOF c1+c2+spatial disruption oracle controlling for opp_sos."""
    n_ev = int(y_won.size)
    v_dis = np.full(n_ev, float(y_won[m_alive].mean()) if m_alive.any() else 0.5, dtype=np.float64)
    opp_valid = (opp_cols >= rcv_off) & (opp_cols < mat_off)
    opp_idx_cl = np.where(opp_valid, opp_cols - rcv_off, 0)
    fold_va = {f: np.flatnonzero(folds == f) for f in range(n_folds) if (folds == f).any()}
    if not fold_va:
        return v_dis

    with ThreadPoolExecutor(max_workers=n_workers) as ex:
        gfuts = {f: ex.submit(fast_ml.build_sparse_gram, x_full.subset_rows(va), y_won[va]) for f, va in fold_va.items()}
        gstats = {f: fut.result() for f, fut in gfuts.items()}
        f_keys = sorted(gstats)
        g_full_y = fast_ml.merge_sparse_grams([gstats[f][0] for f in f_keys])
        xty_full_y = sum((gstats[f][1] for f in f_keys), np.zeros(x_full.shape[1], dtype=np.float64))
        ysum_full_y = float(sum(gstats[f][2] for f in f_keys))
        wfuts = {}
        for f, va in fold_va.items():
            if va.size >= n_ev:
                continue
            gvf, xvf, yvf = gstats[f]
            wfuts[f] = ex.submit(
                fast_ml.ridge_solve_sparse_gram, g_full_y, xty_full_y, ysum_full_y,
                pen, True, None, 1e-7, 150, gvf, xvf, yvf,
            )
        w_by_fold = {f: fut.result()[0] for f, fut in wfuts.items()}

    p_d = x_disr.shape[1]
    pen_m = np.eye(p_d + 2, dtype=np.float64) * DISR_RIDGE_LAM
    pen_m[0, 0] = 0.0
    for f, va in fold_va.items():
        tr_m = (folds != f) & m_alive
        va_m = (folds == f) & m_alive
        if not va_m.any() or not tr_m.any():
            continue
        if f in w_by_fold and opp_valid.any():
            rcv_w = w_by_fold[f][rcv_off:mat_off]
            opp_sos = np.sum(np.where(opp_valid, (-opp_vals) * rcv_w[opp_idx_cl], 0.0), axis=1)
        else:
            opp_sos = np.zeros(n_ev, dtype=np.float64)
        x_tr = np.column_stack([np.ones(int(tr_m.sum()), dtype=np.float64), x_disr[tr_m], opp_sos[tr_m]])
        y_tr = y_won[tr_m]
        b = np.linalg.solve(x_tr.T @ x_tr + pen_m, x_tr.T @ y_tr)
        if not np.all(np.isfinite(b)):
            raise ValueError(f"Non-finite disruption coefficients on fold {f}")
        b[-1] = 0.0
        b[0] += float(y_tr.mean()) - float((x_tr @ b).mean())
        v_dis[va_m] = np.clip(b[0] + x_disr[va_m] @ b[1:-1], 0.0, 1.0)
    return v_dis


def compute_serve_metrics(
    rallies: list[dict[str, Any]],
    sess_fold: dict[str, int],
    mmr_key_to_idx: dict[str, int],
    display_names: dict[str, str],
    vpm_map: dict[str, dict[str, Any]],
    p_rallies: Counter[str],
    p_names: dict[str, str],
    packed=None,
    trends_out: dict[str, list[int | float]] | None = None,
) -> tuple[list[list[Any]], dict[str, Any]]:
    """Compute equalized serve pressure (SP-Eff, SP-RAPM, Disr-RAPM, AceErr-RAPM)."""
    if not rallies:
        return [], {}

    n_folds = rm.N_FOLDS
    if packed is not None:
        desig_setters, desig_spikers = rf.find_designated_sets(packed)
        ext = _extract_serves_packed(packed, sess_fold, desig_setters, desig_spikers, n_folds, rallies)
    else:
        human_keys = rm._collect_human_keys(rallies)
        desig_setters, desig_spikers, _ = rm._find_designated_role_sessions(rallies, human_keys)
        ext = _extract_serves_unpacked(rallies, sess_fold, desig_setters, desig_spikers, n_folds)
    if ext is None:
        return [], {}
    (
        n_ev, ri_arr, sess_i_arr, folds, is_vbr_arr, has_coord_arr, has_snap_arr, y_won,
        m_alive, x_disr, is_clean_att_arr,
        all_servers, n_srv, n_rcv, n_mat, rcv_off, mat_off, m5_col, n_cols,
        sk_arr, x_full, opp_cols, opp_vals,
        is_flt_arr, is_rec_arr, has_rcv_arr, is_ace_arr, is_err_arr,
        is_set_rcv_arr, has_t2_set_arr, is_nonset_t2_arr,
    ) = ext

    pen = np.full(n_cols, RAPM_ALPHA_COV, dtype=np.float64)
    pen[:n_srv] = RAPM_ALPHA_SRV
    pen[rcv_off:mat_off] = RAPM_ALPHA_RCV
    pen[mat_off:m5_col] = RAPM_ALPHA_MATE
    n_workers = max(1, min(4, os.cpu_count() or 4))

    # 1. Independent c1+c2+spatial+snapshot disruption oracle (FWL opp_sos controlled, OOF).
    v_dis = _fit_disruption_oof(
        x_full, x_disr, y_won, m_alive, folds, n_folds,
        opp_cols, opp_vals, rcv_off, mat_off, pen, n_workers,
    )
    d_res = np.zeros(n_ev, dtype=np.float64)
    _cohort_center_inplace(d_res, v_dis, m_alive, is_vbr_arr, has_coord_arr, has_snap_arr)

    mu_y = float(y_won.mean()) if n_ev else 0.5
    ae_wp = np.where(is_ace_arr, 1.0 - mu_y, np.where(is_err_arr, -mu_y, 0.0))
    ae_res = np.zeros(n_ev, dtype=np.float64)
    _cohort_center_inplace(ae_res, ae_wp, np.ones(n_ev, dtype=bool), is_vbr_arr, has_coord_arr, has_snap_arr)
    tot_res = ae_res + DISR_WEIGHT * d_res

    cnt_all = np.bincount(sk_arr, minlength=n_srv)
    cnt_alive = np.bincount(sk_arr[m_alive], minlength=n_srv)
    even_ral = (ri_arr & 1) == 0
    even_sess = (sess_i_arr & 1) == 0
    ks_r = np.flatnonzero(
        (np.bincount(sk_arr[even_ral], minlength=n_srv) >= 15)
        & (np.bincount(sk_arr[~even_ral], minlength=n_srv) >= 15)
    )
    ks_s = np.flatnonzero(
        (np.bincount(sk_arr[even_sess], minlength=n_srv) >= 15)
        & (np.bincount(sk_arr[~even_sess], minlength=n_srv) >= 15)
    )
    ks_ds = np.flatnonzero(
        (np.bincount(sk_arr[even_sess & m_alive], minlength=n_srv) >= 15)
        & (np.bincount(sk_arr[(~even_sess) & m_alive], minlength=n_srv) >= 15)
    )
    fold_va_idx: dict[int, np.ndarray] = {}
    gram_jobs: dict[str, np.ndarray] = {}
    for f in range(n_folds):
        va_i = np.flatnonzero(folds == f)
        if va_i.size:
            gram_jobs[f"f{f}"] = va_i
            if va_i.size < n_ev:
                fold_va_idx[f] = va_i
    if ks_r.size >= 5:
        gram_jobs["re"] = np.flatnonzero(even_ral)
    if ks_s.size >= 5:
        gram_jobs["se"] = np.flatnonzero(even_sess)
    alive_idx = np.flatnonzero(m_alive)
    alive_ev_idx = np.flatnonzero(m_alive & even_sess)

    def _build_g(idx: np.ndarray, target: np.ndarray):
        return fast_ml.build_sparse_gram(x_full.subset_rows(idx), target[idx])

    with ThreadPoolExecutor(max_workers=n_workers) as ex:
        gfuts = {k: ex.submit(_build_g, idx, tot_res) for k, idx in gram_jobs.items()}
        f_dis_all = ex.submit(_build_g, alive_idx, d_res) if alive_idx.size else None
        f_dis_ev = ex.submit(_build_g, alive_ev_idx, d_res) if ks_ds.size >= 5 else None
        f_ae_xty = ex.submit(x_full.rmatvec, ae_res)
        gstats = {k: fut.result() for k, fut in gfuts.items()}
        f_keys = [f"f{f}" for f in range(n_folds) if f"f{f}" in gstats]
        g_full = fast_ml.merge_sparse_grams([gstats[k][0] for k in f_keys])
        xty_full = sum((gstats[k][1] for k in f_keys), np.zeros(n_cols, dtype=np.float64))
        ysum_full = float(sum(gstats[k][2] for k in f_keys))

        sfuts: dict[str, Any] = {
            "full": ex.submit(fast_ml.ridge_solve_sparse_gram, g_full, xty_full, ysum_full, pen, True, None, 1e-8, 250),
            "ae": ex.submit(fast_ml.ridge_solve_sparse_gram, g_full, f_ae_xty.result(), float(ae_res.sum()), pen, True, None, 1e-8, 250),
        }
        g_dis_all = f_dis_all.result() if f_dis_all is not None else None
        if g_dis_all is not None:
            sfuts["dis"] = ex.submit(fast_ml.ridge_solve_sparse_gram, g_dis_all[0], g_dis_all[1], g_dis_all[2], pen, True, None, 1e-8, 250)
        if ks_ds.size >= 5 and g_dis_all is not None and f_dis_ev is not None:
            gd_ev = f_dis_ev.result()
            sfuts["d_se"] = ex.submit(fast_ml.ridge_solve_sparse_gram, gd_ev[0], gd_ev[1], gd_ev[2], pen, True, None, 1e-8, 250)
            sfuts["d_so"] = ex.submit(fast_ml.ridge_solve_sparse_gram, g_dis_all[0], g_dis_all[1], g_dis_all[2], pen, True, None, 1e-8, 250, gd_ev[0], gd_ev[1], gd_ev[2])
        if ks_r.size >= 5:
            gre, xre, yre = gstats["re"]
            sfuts["re"] = ex.submit(fast_ml.ridge_solve_sparse_gram, gre, xre, yre, pen, True, None, 1e-8, 250)
            sfuts["ro"] = ex.submit(fast_ml.ridge_solve_sparse_gram, g_full, xty_full, ysum_full, pen, True, None, 1e-8, 250, gre, xre, yre)
        if ks_s.size >= 5:
            gse, xse, yse = gstats["se"]
            sfuts["se"] = ex.submit(fast_ml.ridge_solve_sparse_gram, gse, xse, yse, pen, True, None, 1e-8, 250)
            sfuts["so"] = ex.submit(fast_ml.ridge_solve_sparse_gram, g_full, xty_full, ysum_full, pen, True, None, 1e-8, 250, gse, xse, yse)
        for f in fold_va_idx:
            gvf, xvf, yvf = gstats[f"f{f}"]
            sfuts[f"f{f}"] = ex.submit(fast_ml.ridge_solve_sparse_gram, g_full, xty_full, ysum_full, pen, True, None, 1e-8, 250, gvf, xvf, yvf)
        solved = {tk: fut.result() for tk, fut in sfuts.items()}

    w_full, _ = solved["full"]
    w_ae, _ = solved["ae"]
    w_dis = solved["dis"][0] if "dis" in solved else np.zeros(n_cols, dtype=np.float64)
    srv_w_mean = float(np.dot(cnt_all, w_full[:n_srv]) / max(1, int(cnt_all.sum())))
    srv_rapm_100 = (w_full[:n_srv] - srv_w_mean) * 100.0
    ae_w_mean = float(np.dot(cnt_all, w_ae[:n_srv]) / max(1, int(cnt_all.sum())))
    ae_rapm_100 = (w_ae[:n_srv] - ae_w_mean) * 100.0
    dis_w_mean = float(np.dot(cnt_alive, w_dis[:n_srv]) / max(1, int(cnt_alive.sum())))
    disr_rapm_100 = (w_dis[:n_srv] - dis_w_mean) * 100.0
    rcv_def_100 = w_full[rcv_off:mat_off] * 100.0

    rapm_ral_sb = None
    if ks_r.size >= 5:
        res_r = _sb_corr(solved["re"][0][ks_r], solved["ro"][0][ks_r])
        rapm_ral_sb = round(res_r[1], 4) if res_r is not None else None
    rapm_sess_sb = None
    if ks_s.size >= 5:
        res_s = _sb_corr(solved["se"][0][ks_s], solved["so"][0][ks_s])
        rapm_sess_sb = round(res_s[1], 4) if res_s is not None else None
    disr_sess_sb = None
    if ks_ds.size >= 5:
        res_ds = _sb_corr(solved["d_se"][0][ks_ds], solved["d_so"][0][ks_ds])
        disr_sess_sb = round(res_ds[1], 4) if res_ds is not None else None

    oof_srv = np.zeros(n_ev, dtype=np.float64)
    oof_full = np.zeros(n_ev, dtype=np.float64)
    c2d, v2d = x_full.col2d, x_full.val2d
    w_pad = np.empty(n_cols + 1, dtype=np.float64); w_pad[n_cols] = 0.0
    for f, va_idx in fold_va_idx.items():
        wf, inter_f = solved[f"f{f}"]
        oof_srv[va_idx] = wf[sk_arr[va_idx]]
        w_pad[:n_cols] = wf
        oof_full[va_idx] = np.einsum("ij,ij->i", w_pad[c2d[va_idx]], v2d[va_idx]) + inter_f
    oof_resid = tot_res - oof_full
    oof_res_c = round(100.0 * float(oof_resid[has_coord_arr].mean()), 3) if has_coord_arr.any() else 0.0
    oof_res_nc = round(100.0 * float(oof_resid[~has_coord_arr].mean()), 3) if (~has_coord_arr).any() else 0.0
    oof_r_won = round(float(np.corrcoef(oof_srv, y_won)[0, 1]), 4) if float(np.std(oof_srv)) > 1e-12 else 0.0

    opp_valid = (opp_cols >= rcv_off) & (opp_cols < mat_off)
    if opp_valid.any():
        opp_sos_ev = np.sum(np.where(opp_valid, (-opp_vals) * rcv_def_100[np.where(opp_valid, opp_cols - rcv_off, 0)], 0.0), axis=1)
    else:
        opp_sos_ev = np.zeros(n_ev, dtype=np.float64)

    sum_d_s = np.bincount(sk_arr, weights=tot_res, minlength=n_srv)
    flt_n_s = np.bincount(sk_arr[is_flt_arr], minlength=n_srv)
    flt_d_s = np.bincount(sk_arr[is_flt_arr], weights=tot_res[is_flt_arr], minlength=n_srv)
    jmp_m = ~is_flt_arr
    jmp_n_s = np.bincount(sk_arr[jmp_m], minlength=n_srv)
    jmp_d_s = np.bincount(sk_arr[jmp_m], weights=tot_res[jmp_m], minlength=n_srv)
    rec_n_s = np.bincount(sk_arr[is_rec_arr], minlength=n_srv)
    rec_d_s = np.bincount(sk_arr[is_rec_arr], weights=tot_res[is_rec_arr], minlength=n_srv)
    rcv_s = np.bincount(sk_arr[has_rcv_arr], minlength=n_srv)
    clean_s = np.bincount(sk_arr[is_clean_att_arr], minlength=n_srv)
    set_rcv_s = np.bincount(sk_arr[is_set_rcv_arr], minlength=n_srv)
    t2_set_s = np.bincount(sk_arr[has_t2_set_arr], minlength=n_srv)
    nonset_t2_s = np.bincount(sk_arr[is_nonset_t2_arr], minlength=n_srv)
    ace_s = np.bincount(sk_arr[is_ace_arr], minlength=n_srv)
    err_s = np.bincount(sk_arr[is_err_arr], minlength=n_srv)
    opp_sos_s = np.bincount(sk_arr, weights=opp_sos_ev, minlength=n_srv)

    srv_items = []
    for si, k in enumerate(all_servers):
        nn = int(cnt_all[si])
        if nn < 20 or p_rallies[k] == 0:
            continue
        vr = vpm_map.get(k, {})
        nr = int(p_rallies[k])
        sum_d = float(sum_d_s[si])
        jmp_n, flt_n = int(jmp_n_s[si]), int(flt_n_s[si])
        rec_n, rcv_n = int(rec_n_s[si]), int(rcv_s[si])
        t2_n = int(t2_set_s[si])
        sp_raw = 100.0 * sum_d / nn
        sp_vpm = 100.0 * sum_d / (nr + SPEC_VPM_SHRINK)
        sp_rapm = float(srv_rapm_100[si])
        disr_rapm = float(disr_rapm_100[si]) if int(cnt_alive[si]) >= 10 else None
        ae_rapm = float(ae_rapm_100[si])
        qual = bool(nr >= SRV_QUAL_MIN_RALLIES and nn >= SRV_QUAL_MIN_N)
        rec_eff = (100.0 * float(rec_d_s[si]) / (rec_n + SRV_EFF_SHRINK)) if rec_n >= 5 else None
        jmp_eff = (100.0 * float(jmp_d_s[si]) / (jmp_n + 25.0)) if jmp_n >= 5 else None
        flt_eff = (100.0 * float(flt_d_s[si]) / (flt_n + 25.0)) if flt_n >= 5 else None
        set_rcv_pct = (100.0 * int(set_rcv_s[si]) / rcv_n) if rcv_n else None
        nonset_t2_pct = (100.0 * int(nonset_t2_s[si]) / t2_n) if t2_n else None
        opp_sos = float(opp_sos_s[si]) / nn
        nm = vr.get("name") or display_names.get(k) or p_names.get(k) or (
            f"Player …{k[-4:]}" if k.startswith("SID::") else k.split("::", 1)[-1]
        )
        srv_items.append((
            qual, sp_rapm,
            [
                nm, rm._short_id(k), mmr_key_to_idx.get(k, -1), int(qual), nr,
                nn, jmp_n, flt_n,
                round(sum_d, 4), rm._clean_num(sp_raw, 2), rm._clean_num(sp_vpm, 2),
                rm._clean_num(100.0 * int(ace_s[si]) / nn, 1), rm._clean_num(100.0 * int(err_s[si]) / nn, 1),
                rm._clean_num(100.0 * int(clean_s[si]) / rcv_n, 1) if rcv_n else None,
                rm._clean_num(100.0 * flt_n / nn, 1), rm._clean_num(vr.get("vpm"), 2),
                rm._clean_num(rec_eff, 2), rec_n,
                rm._clean_num(jmp_eff, 2), rm._clean_num(flt_eff, 2),
                rm._clean_num(sp_rapm, 2),
                rm._clean_num(set_rcv_pct, 1),
                rm._clean_num(nonset_t2_pct, 1),
                rm._clean_num(opp_sos, 2),
                rm._clean_num(disr_rapm, 2),
                rm._clean_num(ae_rapm, 2),
            ],
        ))

    srv_items.sort(key=lambda x: (not x[0], -x[1]))
    if trends_out is not None:
        import role_trends as rt
        t14_cut, _, _ = rt.window_bounds(rallies, packed)
        r_ts_arr = packed.r_ts[ri_arr] if packed is not None else np.fromiter((float(rallies[int(i)]["ts"]) for i in ri_arr), dtype=np.float64, count=n_ev)
        trends_out.update(rt.pack_by_pid(
            all_servers, sk_arr, r_ts_arr >= t14_cut,
            (tot_res,), (is_ace_arr, is_err_arr, has_rcv_arr, is_clean_att_arr),
        ))
    srv_meta = {
        "srv_events_human": n_ev,
        "srv_snap_events": int(has_snap_arr.sum()),
        "srv_sigma": round(float(np.std(tot_res)) * 100.0, 2) if n_ev else 25.0,
        "srv_qual_n": sum(1 for x in srv_items if x[0]),
        "srv_sb": _split_half_raw(sk_arr, even_ral, tot_res, n_srv, 15),
        "srv_sess_sb": _split_half_raw(sk_arr, even_sess, tot_res, n_srv, 15),
        "srv_rapm_sb": rapm_ral_sb,
        "srv_rapm_sess_sb": rapm_sess_sb,
        "disr_rapm_sess_sb": disr_sess_sb,
        "srv_disr_weight": DISR_WEIGHT,
        "srv_oof_r_won": oof_r_won,
        "srv_oof_res_coord": oof_res_c,
        "srv_oof_res_nocoord": oof_res_nc,
        "srv_oof_res_snap": round(100.0 * float(oof_resid[has_snap_arr].mean()), 3) if has_snap_arr.any() else 0.0,
        "srv_oof_res_nosnap": round(100.0 * float(oof_resid[~has_snap_arr].mean()), 3) if (~has_snap_arr).any() else 0.0,
    }
    return [x[2] for x in srv_items], srv_meta
