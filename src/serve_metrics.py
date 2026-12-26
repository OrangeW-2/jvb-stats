"""Independent Rao-Blackwellized serve-pressure metrics (RB-SR-Eq) and Serve-RAPM (M2).

Strictly independent of Libero's `pass_grade_dv` so serve grading never inherits
setter-error or block-neutralization adjustments meant for receivers.
Pure Python + NumPy + `fast_ml.py` (zero scipy/sklearn).
"""

from __future__ import annotations

from collections import Counter, defaultdict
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


def _classify_serve_rb(
    cs: list[dict[str, Any]],
    side: int,
    won: int,
    sess: str,
    desig_setters: set[tuple[str, str]],
    desig_spikers: set[tuple[str, str]],
) -> tuple[str, bool, bool, bool, bool, bool, bool, bool]:
    """Classify a serve rally into an independent RB-SR-Eq grade and box flags.

    Returns (rb_g, has_rcv, is_ace, is_err, is_g3, is_set_rcv, has_t2_set, is_nonset_t2).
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
    is_g3 = rb_g in G3_RB_GRADES
    is_set_rcv = has_rcv and (c1_role == "SETTER")
    has_t2_set = has_rcv and c2 is not None and c2["kind"] == "set"
    is_nonset_t2 = has_t2_set and (not t2_desig)
    return rb_g, has_rcv, (is_nt_ace or is_tch_ace), is_err, is_g3, is_set_rcv, has_t2_set, is_nonset_t2


def _solve_weighted_ridge_pcg(
    x_mat: fast_ml.SparseMat,
    y: np.ndarray,
    pen: np.ndarray,
    tol: float = 1e-9,
    max_iter: int = 250,
) -> tuple[np.ndarray, float]:
    n_rows, n_cols = x_mat.shape
    y_arr = np.asarray(y, dtype=np.float64)
    if n_rows == 0 or n_cols == 0:
        return np.zeros(n_cols, dtype=np.float64), float(np.mean(y_arr)) if n_rows else 0.0
    ym = float(y_arr.mean())
    yc = y_arr - ym
    xm = x_mat.col_means()
    rhs = x_mat.rmatvec(yc)
    rhs_norm = float(np.dot(rhs, rhs))
    if rhs_norm <= 1e-30:
        return np.zeros(n_cols, dtype=np.float64), ym
    diag = x_mat.col_sq_sums() + pen - n_rows * (xm * xm)
    inv_d = 1.0 / np.maximum(diag, 1e-12)

    def _mv(p: np.ndarray) -> np.ndarray:
        xp = x_mat.matvec(p)
        xp -= float(xp.mean())
        return x_mat.rmatvec(xp) + pen * p

    w = fast_ml._pcg_solve(_mv, inv_d, rhs, stop_sq=(tol * tol) * rhs_norm, max_iter=max_iter)
    if not np.all(np.isfinite(w)):
        raise ValueError("Non-finite coefficients produced by serve ridge solve")
    inter = ym - float(np.dot(xm, w))
    return w, inter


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


def compute_serve_metrics(
    rallies: list[dict[str, Any]],
    sess_fold: dict[str, int],
    mmr_key_to_idx: dict[str, int],
    display_names: dict[str, str],
    vpm_map: dict[str, dict[str, Any]],
    p_rallies: Counter[str],
    p_names: dict[str, str],
    packed=None,
) -> tuple[list[list[Any]], dict[str, Any]]:
    """Compute RB-SR-Eq SP-Eff and M2 Serve-RAPM (opp + teammate + coord adjusted)."""
    if not rallies:
        return [], {}

    if packed is not None:
        desig_setters, desig_spikers = rf.find_designated_sets(packed)
    else:
        human_keys = rm._collect_human_keys(rallies)
        desig_setters, desig_spikers, _ = rm._find_designated_role_sessions(rallies, human_keys)

    rec_cutoff = max(float(r["ts"]) for r in rallies) - RECENT_WINDOW_DAYS * 86400.0
    n_folds = rm.N_FOLDS
    sessions = sorted({r["session"] for r in rallies})
    sess_idx_map = {s: i for i, s in enumerate(sessions)}

    evs: list[tuple] = []
    for ri, r in enumerate(rallies):
        cs = r.get("contacts") or []
        if not cs or cs[0].get("kind") != "serve":
            continue
        c0 = cs[0]
        sk = c0.get("key")
        if not sk or sk.startswith("CPU::"):
            continue
        side = int(c0["side"])
        won = 1 if side == int(r["winner_side"]) else 0
        sess = r["session"]
        fold = int(sess_fold.get(sess, 0)) % n_folds
        mode = r.get("mode", "4v4")
        is_5v5 = mode == "5v5"
        opp_team = pa._pad_team(r["team_neg"] if side == 1 else r["team_pos"], mode)
        srv_mates = list(pa._pad_team(r["team_pos"] if side == 1 else r["team_neg"], mode))
        if sk in srv_mates:
            srv_mates.remove(sk)
        has_coord = isinstance(c0.get("p"), (list, tuple)) and isinstance(c0.get("d"), (list, tuple))
        is_flt = bool(c0.get("is_float"))
        is_rec = float(r["ts"]) >= rec_cutoff

        rb_g, has_rcv, is_ace, is_err, is_g3, is_set_rcv, has_t2_set, is_nonset_t2 = _classify_serve_rb(
            cs, side, won, sess, desig_setters, desig_spikers
        )
        evs.append((
            ri, sess_idx_map[sess], fold, sk, opp_team, srv_mates, is_5v5, has_coord,
            is_flt, is_rec, won, rb_g, has_rcv, is_ace, is_err, is_g3,
            is_set_rcv, has_t2_set, is_nonset_t2,
        ))

    if not evs:
        return [], {}

    n_ev = len(evs)
    ri_arr = np.array([e[0] for e in evs], dtype=np.int32)
    sess_i_arr = np.array([e[1] for e in evs], dtype=np.int32)
    folds = np.array([e[2] for e in evs], dtype=np.int32)
    has_coord_arr = np.array([e[7] for e in evs], dtype=bool)
    y_won = np.array([e[10] for e in evs], dtype=np.float64)

    # 5-fold session-grouped OOF RB-SR-Eq values (strictly independent of Libero's pass_grade_dv)
    val_rb = np.zeros(n_ev, dtype=np.float64)
    res_rb = np.zeros(n_ev, dtype=np.float64)
    for f in range(n_folds):
        tr = folds != f
        va = folds == f
        if not va.any():
            continue
        gw: dict[str, float] = defaultdict(float)
        gn: dict[str, int] = defaultdict(int)
        for i in np.flatnonzero(tr).tolist():
            g = evs[i][11]
            gw[g] += evs[i][10]
            gn[g] += 1
        gmap = {
            g: (TERM_RB_VALS[g] if g in TERM_RB_VALS else (gw[g] + RB_PRIOR_M * 0.5) / (cnt + RB_PRIOR_M))
            for g, cnt in gn.items()
        }
        tr_vals = np.array([gmap.get(evs[i][11], 0.5) for i in np.flatnonzero(tr).tolist()], dtype=np.float64)
        mu_all = float(tr_vals.mean()) if tr_vals.size else 0.5
        tr_hc = has_coord_arr[tr]
        mu_c = float(tr_vals[tr_hc].mean()) if tr_hc.any() else mu_all
        mu_nc = float(tr_vals[~tr_hc].mean()) if (~tr_hc).any() else mu_all
        for i in np.flatnonzero(va).tolist():
            v = gmap.get(evs[i][11], mu_all)
            val_rb[i] = v
            res_rb[i] = v - (mu_c if has_coord_arr[i] else mu_nc)

    # Build strictly row-sorted sparse design matrix for M2 Serve-RAPM:
    # [servers (+1), opp_team (-1/|R|), srv_mates excl. server (+1/|S-1|), mode_5v5 (+1), has_coord (+1)]
    all_servers = sorted({e[3] for e in evs})
    s2i = {k: i for i, k in enumerate(all_servers)}
    n_srv = len(all_servers)
    all_rcvs = sorted({p for e in evs for p in e[4]})
    r2i = {k: i for i, k in enumerate(all_rcvs)}
    n_rcv = len(all_rcvs)
    all_mates = sorted({p for e in evs for p in e[5]})
    m2i = {k: i for i, k in enumerate(all_mates)}
    n_mat = len(all_mates)

    rcv_off = n_srv
    mat_off = n_srv + n_rcv
    m5_col = mat_off + n_mat
    hc_col = m5_col + 1
    n_cols = hc_col + 1

    rows_l: list[int] = []
    cols_l: list[int] = []
    vals_l: list[float] = []
    for i, e in enumerate(evs):
        rows_l.append(i); cols_l.append(s2i[e[3]]); vals_l.append(1.0)
        opp_t = e[4]
        if opp_t:
            inv_r = -1.0 / len(opp_t)
            for rp in opp_t:
                rows_l.append(i); cols_l.append(rcv_off + r2i[rp]); vals_l.append(inv_r)
        srv_m = e[5]
        if srv_m:
            inv_m = 1.0 / len(srv_m)
            for mp in srv_m:
                rows_l.append(i); cols_l.append(mat_off + m2i[mp]); vals_l.append(inv_m)
        if e[6]:
            rows_l.append(i); cols_l.append(m5_col); vals_l.append(1.0)
        if e[7]:
            rows_l.append(i); cols_l.append(hc_col); vals_l.append(1.0)

    rows_arr = np.array(rows_l, dtype=np.int32)
    # fast_ml.SparseMat assumes rows are grouped in non-decreasing order
    assert rows_arr.size == 0 or bool(np.all(rows_arr[:-1] <= rows_arr[1:]))
    x_full = fast_ml.SparseMat(
        n_ev, n_cols, rows_arr,
        np.array(cols_l, dtype=np.int32),
        np.array(vals_l, dtype=np.float64),
    )

    pen = np.full(n_cols, RAPM_ALPHA_COV, dtype=np.float64)
    pen[:n_srv] = RAPM_ALPHA_SRV
    pen[rcv_off:mat_off] = RAPM_ALPHA_RCV
    pen[mat_off:m5_col] = RAPM_ALPHA_MATE

    sk_arr = np.array([s2i[e[3]] for e in evs], dtype=np.int32)
    cnt_all = np.bincount(sk_arr, minlength=n_srv)

    # Full-data M2 Serve-RAPM
    w_full, _ = _solve_weighted_ridge_pcg(x_full, val_rb, pen)
    srv_w_mean = float(np.dot(cnt_all, w_full[:n_srv]) / max(1, int(cnt_all.sum())))
    srv_rapm_100 = (w_full[:n_srv] - srv_w_mean) * 100.0
    rcv_def_100 = w_full[rcv_off:mat_off] * 100.0

    # OOF validation & split-half reliability diagnostics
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

    def _fit_mask(mask: np.ndarray) -> tuple[np.ndarray, float]:
        idx = np.flatnonzero(mask)
        return _solve_weighted_ridge_pcg(x_full.subset_rows(idx), val_rb[idx], pen)

    rapm_ral_sb = None
    if ks_r.size >= 5:
        wre, _ = _fit_mask(even_ral)
        wro, _ = _fit_mask(~even_ral)
        res_r = _sb_corr(wre[ks_r], wro[ks_r])
        rapm_ral_sb = round(res_r[1], 4) if res_r is not None else None

    rapm_sess_sb = None
    if ks_s.size >= 5:
        wse, _ = _fit_mask(even_sess)
        wso, _ = _fit_mask(~even_sess)
        res_s = _sb_corr(wse[ks_s], wso[ks_s])
        rapm_sess_sb = round(res_s[1], 4) if res_s is not None else None

    oof_srv = np.zeros(n_ev, dtype=np.float64)
    oof_full = np.zeros(n_ev, dtype=np.float64)
    for f in range(n_folds):
        tr = folds != f
        va = folds == f
        if not va.any() or not tr.any():
            continue
        wf, inter_f = _fit_mask(tr)
        oof_srv[va] = wf[sk_arr[va]]
        oof_full[va] = x_full.subset_rows(np.flatnonzero(va)).matvec(wf) + inter_f
    oof_resid = val_rb - oof_full
    oof_res_c = round(100.0 * float(oof_resid[has_coord_arr].mean()), 3) if has_coord_arr.any() else 0.0
    oof_res_nc = round(100.0 * float(oof_resid[~has_coord_arr].mean()), 3) if (~has_coord_arr).any() else 0.0
    oof_r_won = round(float(np.corrcoef(oof_srv, y_won)[0, 1]), 4) if float(np.std(oof_srv)) > 1e-12 else 0.0

    # Accumulate per-server stats
    srv_acc = defaultdict(lambda: {
        "n": 0, "jmp_n": 0, "flt_n": 0, "sum_d": 0.0, "jmp_d": 0.0, "flt_d": 0.0,
        "ace": 0, "err": 0, "rcv": 0, "g3": 0, "rec_d": 0.0, "rec_n": 0,
        "set_rcv": 0, "t2_set": 0, "nonset_t2": 0, "opp_sos_sum": 0.0,
    })
    for i, e in enumerate(evs):
        sk = e[3]
        d = float(res_rb[i])
        sa = srv_acc[sk]
        sa["n"] += 1
        sa["sum_d"] += d
        if e[8]:
            sa["flt_n"] += 1
            sa["flt_d"] += d
        else:
            sa["jmp_n"] += 1
            sa["jmp_d"] += d
        if e[9]:
            sa["rec_n"] += 1
            sa["rec_d"] += d
        if e[12]:
            sa["rcv"] += 1
            if e[15]:
                sa["g3"] += 1
            if e[16]:
                sa["set_rcv"] += 1
            if e[17]:
                sa["t2_set"] += 1
                if e[18]:
                    sa["nonset_t2"] += 1
        if e[13]:
            sa["ace"] += 1
        if e[14]:
            sa["err"] += 1
        opp_t = e[4]
        if opp_t:
            sa["opp_sos_sum"] += sum(float(rcv_def_100[r2i[rp]]) for rp in opp_t) / len(opp_t)

    srv_items = []
    for k, sa in srv_acc.items():
        if sa["n"] < 20 or p_rallies[k] == 0:
            continue
        vr = vpm_map.get(k, {})
        nr = int(p_rallies[k])
        nn = sa["n"]
        sp_eff = 100.0 * sa["sum_d"] / (nn + SRV_EFF_SHRINK)
        sp_raw = 100.0 * sa["sum_d"] / nn
        sp_vpm = 100.0 * sa["sum_d"] / (nr + SPEC_VPM_SHRINK)
        qual = bool(nr >= SRV_QUAL_MIN_RALLIES and nn >= SRV_QUAL_MIN_N)
        rec_eff = (100.0 * sa["rec_d"] / (sa["rec_n"] + SRV_EFF_SHRINK)) if sa["rec_n"] >= 5 else None
        jmp_eff = (100.0 * sa["jmp_d"] / (sa["jmp_n"] + 25.0)) if sa["jmp_n"] >= 5 else None
        flt_eff = (100.0 * sa["flt_d"] / (sa["flt_n"] + 25.0)) if sa["flt_n"] >= 5 else None
        set_rcv_pct = (100.0 * sa["set_rcv"] / sa["rcv"]) if sa["rcv"] else None
        nonset_t2_pct = (100.0 * sa["nonset_t2"] / sa["t2_set"]) if sa["t2_set"] else None
        opp_sos = sa["opp_sos_sum"] / nn
        si = s2i[k]
        nm = vr.get("name") or display_names.get(k) or p_names.get(k) or (
            f"Player …{k[-4:]}" if k.startswith("SID::") else k.split("::", 1)[-1]
        )
        srv_items.append((
            qual, sp_eff,
            [
                nm, rm._short_id(k), mmr_key_to_idx.get(k, -1), int(qual), nr,
                nn, sa["jmp_n"], sa["flt_n"],
                round(sa["sum_d"], 4), rm._clean_num(sp_raw, 2), rm._clean_num(sp_vpm, 2),
                rm._clean_num(100.0 * sa["ace"] / nn, 1), rm._clean_num(100.0 * sa["err"] / nn, 1),
                rm._clean_num(100.0 * sa["g3"] / sa["rcv"], 1) if sa["rcv"] else None,
                rm._clean_num(100.0 * sa["flt_n"] / nn, 1), rm._clean_num(vr.get("vpm"), 2),
                rm._clean_num(rec_eff, 2), sa["rec_n"],
                rm._clean_num(jmp_eff, 2), rm._clean_num(flt_eff, 2),
                rm._clean_num(float(srv_rapm_100[si]), 2),
                rm._clean_num(set_rcv_pct, 1),
                rm._clean_num(nonset_t2_pct, 1),
                rm._clean_num(opp_sos, 2),
            ],
        ))

    srv_items.sort(key=lambda x: (not x[0], -x[1]))
    srv_meta = {
        "srv_events_human": n_ev,
        "srv_sigma": round(float(np.std(res_rb)) * 100.0, 2) if n_ev else 20.0,
        "srv_qual_n": sum(1 for x in srv_items if x[0]),
        "srv_sb": _split_half_raw(sk_arr, even_ral, res_rb, n_srv, 15),
        "srv_sess_sb": _split_half_raw(sk_arr, even_sess, res_rb, n_srv, 15),
        "srv_rapm_sb": rapm_ral_sb,
        "srv_rapm_sess_sb": rapm_sess_sb,
        "srv_oof_r_won": oof_r_won,
        "srv_oof_res_coord": oof_res_c,
        "srv_oof_res_nocoord": oof_res_nc,
    }
    return [x[2] for x in srv_items], srv_meta
