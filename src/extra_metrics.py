"""Serve Pressure, Front-Row Blocking, Match PBP Grade Sheets, and Ridge SE helpers."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
import math
import pathlib
import sys
import zipfile
from collections import Counter, defaultdict
from typing import Any

import numpy as np

import fast_ml
import pbp_arrays as pa
import role_metrics as rm
import role_fast as rf
import sanitize
import serve_metrics as sm

RECENT_WINDOW_DAYS = 7
SRV_EFF_SHRINK = sm.SRV_EFF_SHRINK
BLK_EFF_SHRINK = 25.0
SPEC_VPM_SHRINK = 150.0
SRV_QUAL_MIN_RALLIES = sm.SRV_QUAL_MIN_RALLIES
SRV_QUAL_MIN_N = sm.SRV_QUAL_MIN_N
BLK_QUAL_MIN_RALLIES = 100
BLK_QUAL_MIN_N = 15
SERVE_FAILED_RETURN_KINDS = pa.SERVE_FAILED_RETURN_KINDS


def compute_rapm_se(
    X_r,
    y_pm: np.ndarray,
    coef: np.ndarray,
    n_p: int,
    alpha: float,
    intercept: float = 0.0,
    cand_idx: np.ndarray | None = None,
    gram: np.ndarray | None = None,
    x_mean: np.ndarray | None = None,
) -> np.ndarray:
    """Compute approximate Ridge standard errors (in pts/100 rallies) for the first n_p players."""
    n_obs, n_cols = X_r.shape
    if isinstance(X_r, fast_ml.SparseMat):
        pred = X_r.matvec(coef) + intercept
        mu = X_r.col_means() if x_mean is None else x_mean
        XtX = X_r.gram_matrix() if gram is None else gram
    else:
        X_arr = np.asarray(X_r, dtype=np.float64)
        pred = X_arr @ coef + intercept
        mu = np.mean(X_arr, axis=0) if x_mean is None else x_mean
        XtX = X_arr.T @ X_arr if gram is None else gram
    resid = y_pm - pred
    df = max(1, n_obs - min(n_p, n_obs // 2))
    sigma2 = float(np.dot(resid, resid) / df)
    A = XtX - n_obs * np.outer(mu, mu)
    A[np.diag_indices(n_cols)] += alpha
    if cand_idx is not None and 0 < len(cand_idx) < n_cols:
        c_arr = np.asarray(cand_idx, dtype=np.int32)
        e_mat = np.zeros((n_cols, len(c_arr)), dtype=np.float64)
        e_mat[c_arr, np.arange(len(c_arr))] = 1.0
        s_mat = np.linalg.solve(A, e_mat)
        cov_diag = np.zeros(n_p, dtype=np.float64)
        cov_diag[c_arr] = s_mat[c_arr, np.arange(len(c_arr))]
    else:
        cov_diag = np.diag(np.linalg.inv(A))[:n_p]
    return 100.0 * np.sqrt(np.maximum(0.0, sigma2 * cov_diag))


def compute_specialist_metrics(
    rallies: list[dict[str, Any]],
    sess_fold: dict[str, int],
    oof_std_epas: list[list[float]],
    v_pg_by_rally: list[dict[str, float]],
    mmr_key_to_idx: dict[str, int],
    display_names: dict[str, str],
    vpm_map: dict[str, dict[str, Any]],
    p_rallies: Counter[str],
    p_names: dict[str, str],
    packed=None,
    std_epas_flat: np.ndarray | None = None,
) -> dict[str, Any]:
    """Compute OOF Serve Pressure (RB-SR-Eq + M2 Serve-RAPM) and Front-Row Blocking ratings."""
    if not rallies:
        return {"meta": {}, "servers": [], "blockers": []}
    servers, srv_meta = sm.compute_serve_metrics(
        rallies, sess_fold, mmr_key_to_idx, display_names,
        vpm_map, p_rallies, p_names, packed=packed,
    )
    if packed is not None:
        blk_res = _compute_blockers_packed(
            rallies, packed, sess_fold, mmr_key_to_idx, display_names,
            vpm_map, p_rallies, p_names, std_epas_flat,
        )
    else:
        blk_res = _compute_blockers_unpacked(
            rallies, sess_fold, oof_std_epas, mmr_key_to_idx, display_names,
            vpm_map, p_rallies, p_names,
        )
    meta = {**srv_meta, **blk_res["meta"]}
    return {"meta": meta, "servers": servers, "blockers": blk_res["blockers"]}


def _compute_blockers_unpacked(
    rallies: list[dict[str, Any]],
    sess_fold: dict[str, int],
    oof_std_epas: list[list[float]],
    mmr_key_to_idx: dict[str, int],
    display_names: dict[str, str],
    vpm_map: dict[str, dict[str, Any]],
    p_rallies: Counter[str],
    p_names: dict[str, str],
) -> dict[str, Any]:
    rec_cutoff = max(r["ts"] for r in rallies) - RECENT_WINDOW_DAYS * 86400.0
    n_folds = rm.N_FOLDS
    blk_events: list[tuple[int, int, str, bool, float, int, int, int]] = []
    blk_sum_f = [0.0] * n_folds
    blk_cnt_f = [0] * n_folds

    for ri, r in enumerate(rallies):
        cs = r["contacts"]
        w = r["winner_side"]
        L = len(cs)
        fold = sess_fold[r["session"]]
        is_rec = r["ts"] >= rec_cutoff
        std_epas = oof_std_epas[ri]
        # `.vbr` reconstruction cannot attribute ~25-30% of non-combo blocks to a
        # slot, which biases Stuff% / Blk-Eff, so Blocker metrics skip `src == "vbr"`.
        block_ok = bool(r.get("block_ok", r.get("src", "archive") != "vbr"))
        if not block_ok:
            continue
        for i, c in enumerate(cs):
            k = c.get("key")
            if not k or k.startswith("CPU::") or c["kind"] != "block":
                continue
            side = c["side"]
            val = float(std_epas[i])
            is_stuff = int(i == L - 1 and side == w)
            is_err = int(i == L - 1 and side != w)
            is_inplay = int(i < L - 1)
            blk_sum_f[fold] += val
            blk_cnt_f[fold] += 1
            blk_events.append((ri, fold, k, is_rec, val, is_stuff, is_inplay, is_err))

    tot_blk_s, tot_blk_n = sum(blk_sum_f), sum(blk_cnt_f)
    mu_blk_f = [
        ((tot_blk_s - blk_sum_f[f]) / (tot_blk_n - blk_cnt_f[f])) if (tot_blk_n - blk_cnt_f[f]) else 0.0
        for f in range(n_folds)
    ]
    blk_acc: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "n": 0, "stuff": 0, "inplay": 0, "err": 0, "sum_d": 0.0, "sum_std": 0.0,
            "rec_d": 0.0, "rec_n": 0,
        }
    )
    ev_blk: list[tuple[int, str, float]] = []
    for ri, fold, k, is_rec, val, is_stuff, is_inplay, is_err in blk_events:
        d = val - mu_blk_f[fold]
        ba = blk_acc[k]
        ba["n"] += 1
        ba["stuff"] += is_stuff
        ba["inplay"] += is_inplay
        ba["err"] += is_err
        ba["sum_d"] += d
        ba["sum_std"] += val
        if is_rec:
            ba["rec_d"] += d
            ba["rec_n"] += 1
        ev_blk.append((ri, k, d))

    blk_items = _format_blocker_items(blk_acc, mmr_key_to_idx, display_names, vpm_map, p_rallies, p_names)
    blk_sb = rm.split_half_corr(ev_blk, 10)
    return {
        "meta": {
            "blk_events_human": len(ev_blk),
            "blk_sigma": round(float(np.std([e[2] for e in ev_blk])) * 100.0, 2) if ev_blk else 30.0,
            "blk_qual_n": sum(1 for x in blk_items if x[0]),
            "blk_sb": blk_sb[1] if blk_sb else None,
        },
        "blockers": [x[2] for x in blk_items],
    }


def _format_blocker_items(
    blk_acc: dict[str, dict[str, Any]],
    mmr_key_to_idx: dict[str, int],
    display_names: dict[str, str],
    vpm_map: dict[str, dict[str, Any]],
    p_rallies: Counter[str],
    p_names: dict[str, str],
) -> list[tuple[bool, float, list[Any]]]:
    blk_items = []
    for k, ba in blk_acc.items():
        if ba["n"] < 10 or p_rallies[k] == 0:
            continue
        vr = vpm_map.get(k, {})
        nr = int(p_rallies[k])
        nn = ba["n"]
        b_eff = 100.0 * ba["sum_d"] / (nn + BLK_EFF_SHRINK)
        b_raw = 100.0 * ba["sum_d"] / nn
        b_vpm = 100.0 * ba["sum_d"] / (nr + SPEC_VPM_SHRINK)
        qual = bool(nr >= BLK_QUAL_MIN_RALLIES and nn >= BLK_QUAL_MIN_N)
        rec_eff = (100.0 * ba["rec_d"] / (ba["rec_n"] + BLK_EFF_SHRINK)) if ba["rec_n"] >= 5 else None
        nm = vr.get("name") or display_names.get(k) or p_names.get(k) or (
            f"Player …{k[-4:]}" if k.startswith("SID::") else k.split("::", 1)[-1]
        )
        blk_items.append((
            qual, b_eff,
            [
                nm, rm._short_id(k), mmr_key_to_idx.get(k, -1), int(qual), nr,
                nn, ba["stuff"], ba["inplay"], ba["err"],
                round(ba["sum_d"], 4), rm._clean_num(b_raw, 2), rm._clean_num(b_vpm, 2),
                rm._clean_num(100.0 * ba["stuff"] / nn, 1), rm._clean_num(100.0 * ba["inplay"] / nn, 1),
                rm._clean_num(100.0 * ba["err"] / nn, 1), rm._clean_num(100.0 * ba["sum_std"] / nr, 2),
                rm._clean_num(vr.get("vpm"), 2), rm._clean_num(rec_eff, 2), ba["rec_n"],
                rm._clean_num(vr.get("srv_rapm"), 2),
            ],
        ))
    blk_items.sort(key=lambda x: (not x[0], -x[1]))
    return blk_items


def _split_half_arrays(pid: np.ndarray, r_idx: np.ndarray, vals: np.ndarray, n_pid: int, min_each: int):
    even = (r_idx & 1) == 0
    ce = np.bincount(pid[even], minlength=n_pid)
    co = np.bincount(pid[~even], minlength=n_pid)
    ks = np.flatnonzero((ce >= min_each) & (co >= min_each))
    if ks.size < 3:
        return None
    se = np.bincount(pid[even], weights=vals[even], minlength=n_pid)
    so = np.bincount(pid[~even], weights=vals[~even], minlength=n_pid)
    return rm._sh_corr_arrays(se[ks] / ce[ks], so[ks] / co[ks])


def _compute_blockers_packed(
    rallies: list[dict[str, Any]],
    p,
    sess_fold: dict[str, int],
    mmr_key_to_idx: dict[str, int],
    display_names: dict[str, str],
    vpm_map: dict[str, dict[str, Any]],
    p_rallies: Counter[str],
    p_names: dict[str, str],
    std_epas_flat: np.ndarray | None,
) -> dict[str, Any]:
    pid_hum = rf.human_pid_mask(p)
    n_pid = p.n_pid
    n_folds = rm.N_FOLDS
    block_id = p.kind_to_id.get("block", -1)
    rec_cutoff = max(r["ts"] for r in rallies) - RECENT_WINDOW_DAYS * 86400.0
    r_is_rec = p.r_ts >= rec_cutoff
    fold_of_sess = np.array([int(sess_fold.get(s, 0)) for s in p.sess_names], dtype=np.int32) if p.n_r else np.zeros(0, dtype=np.int32)
    r_fold = fold_of_sess[p.r_sess] if p.n_r else np.zeros(0, dtype=np.int32)
    c_fold = r_fold[p.c_rally] if p.n_c else np.zeros(0, dtype=np.int32)
    c_hum = (p.c_pid >= 0) & pid_hum[np.clip(p.c_pid, 0, max(n_pid - 1, 0))] if p.n_c else np.zeros(0, dtype=bool)
    if std_epas_flat is None:
        std_epas_flat = np.zeros(p.n_c, dtype=np.float64)
    blk_mask = c_hum & (p.c_kind == block_id) & p.r_block_ok[p.c_rally] if p.n_c else np.zeros(0, dtype=bool)
    idx_b = np.flatnonzero(blk_mask)
    if idx_b.size:
        fold_b = c_fold[idx_b]
        val_b = std_epas_flat[idx_b].astype(np.float64)
        side_won_b = p.c_won[idx_b] == 1.0
        is_last_b = p.c_is_last[idx_b]
        is_stuff = is_last_b & side_won_b
        is_err_b = is_last_b & ~side_won_b
        is_inplay = ~is_last_b
        is_rec_b = r_is_rec[p.c_rally[idx_b]]
        blk_sum_f = np.bincount(fold_b, weights=val_b, minlength=n_folds)
        blk_cnt_f = np.bincount(fold_b, minlength=n_folds)
        tot_blk_s, tot_blk_n = float(blk_sum_f.sum()), int(blk_cnt_f.sum())
        mu_blk_f = np.array([
            ((tot_blk_s - blk_sum_f[f]) / (tot_blk_n - blk_cnt_f[f])) if (tot_blk_n - blk_cnt_f[f]) else 0.0
            for f in range(n_folds)
        ])
        db = val_b - mu_blk_f[fold_b]
        bpid = p.c_pid[idx_b]
        bn = np.bincount(bpid, minlength=n_pid).astype(np.float64)
        bstuff = np.bincount(bpid, weights=is_stuff.astype(np.float64), minlength=n_pid)
        binplay = np.bincount(bpid, weights=is_inplay.astype(np.float64), minlength=n_pid)
        berr = np.bincount(bpid, weights=is_err_b.astype(np.float64), minlength=n_pid)
        bsum_d = np.bincount(bpid, weights=db, minlength=n_pid)
        bsum_std = np.bincount(bpid, weights=val_b, minlength=n_pid)
        brec_d = np.bincount(bpid[is_rec_b], weights=db[is_rec_b], minlength=n_pid)
        brec_n = np.bincount(bpid[is_rec_b], minlength=n_pid).astype(np.float64)
        blk_sigma = round(float(np.std(db)) * 100.0, 2)
        blk_sb = _split_half_arrays(bpid, p.c_rally[idx_b], db, n_pid, 10)
    else:
        bn = bstuff = binplay = berr = bsum_d = bsum_std = brec_d = brec_n = np.zeros(n_pid)
        blk_sigma = 30.0
        blk_sb = None
    blk_acc: dict[str, dict[str, Any]] = {}
    for pid in np.flatnonzero(bn > 0):
        blk_acc[p.pid_keys[int(pid)]] = {
            "n": int(bn[pid]), "stuff": int(bstuff[pid]), "inplay": int(binplay[pid]),
            "err": int(berr[pid]), "sum_d": float(bsum_d[pid]), "sum_std": float(bsum_std[pid]),
            "rec_d": float(brec_d[pid]), "rec_n": int(brec_n[pid]),
        }
    blk_items = _format_blocker_items(blk_acc, mmr_key_to_idx, display_names, vpm_map, p_rallies, p_names)
    return {
        "meta": {
            "blk_events_human": int(idx_b.size),
            "blk_sigma": blk_sigma,
            "blk_qual_n": sum(1 for x in blk_items if x[0]),
            "blk_sb": blk_sb[1] if blk_sb else None,
        },
        "blockers": [x[2] for x in blk_items],
    }


def compute_match_grade_sheets(
    matches: list[Any],
    rallies: list[dict[str, Any]],
    oof_std_epas: list[list[float]],
    rally_role_deltas: dict[tuple[int, int], tuple[str, float]],
    mmr_key_to_idx: dict[str, int],
    display_names: dict[str, str],
    packed=None,
    epas_flat: np.ndarray | None = None,
    role_code: np.ndarray | None = None,
    role_delta: np.ndarray | None = None,
    lib_threat_p: dict[tuple[int, int], float] | None = None,
) -> dict[str, list[list[Any]]]:
    """Link PBP sessions to chronological MMR matches and build per-match player grade sheets."""
    if packed is not None:
        return _compute_match_grade_sheets_packed(
            matches, packed, epas_flat, rally_role_deltas, mmr_key_to_idx, display_names,
            role_code, role_delta, lib_threat_p=lib_threat_p,
        )
    sess_rallies: dict[str, list[tuple[int, dict[str, Any]]]] = defaultdict(list)
    sess_info: dict[str, dict[str, Any]] = {}
    for ri, r in enumerate(rallies):
        s = r["session"]
        sess_rallies[s].append((ri, r))
        if s not in sess_info:
            sess_info[s] = {"ts_max": r["ts"], "humans": set()}
        else:
            sess_info[s]["ts_max"] = max(sess_info[s]["ts_max"], r["ts"])
        for k in r["team_pos"] + r["team_neg"]:
            if k and not k.startswith("CPU::"):
                sess_info[s]["humans"].add(k)

    # Greedy 1-to-1 matching prioritizing timestamp match and human overlap
    sess_sorted = sorted(
        ((float(sm["ts_max"]), s, sm["humans"]) for s, sm in sess_info.items()),
        key=lambda x: x[0],
    )
    sess_ts = [x[0] for x in sess_sorted]
    cand_pairs = []
    for mi, m in enumerate(matches):
        mh = {k for k in m.team_a + m.team_b if rm._is_human(k)}
        req = max(2, len(mh) // 2)
        mts = float(m.ts)
        lo = bisect_left(sess_ts, mts - 600.0 - 1e-9)
        hi = bisect_right(sess_ts, mts + 600.0 + 1e-9)
        for idx in range(lo, hi):
            ts_max, s, sh = sess_sorted[idx]
            dt_s = abs(mts - ts_max)
            ov = len(mh & sh)
            if dt_s <= 600.0 and ov >= req:
                cand_pairs.append((-ov, dt_s, mi, s))
    cand_pairs.sort()

    used_m: set[int] = set()
    used_s: set[str] = set()
    match_to_sess: dict[int, str] = {}
    for _, _, mi, s in cand_pairs:
        if mi in used_m or s in used_s:
            continue
        used_m.add(mi)
        used_s.add(s)
        match_to_sess[mi] = s

    sheets: dict[str, list[list[Any]]] = {}
    for mi, sess in match_to_sess.items():
        m = matches[mi]
        ta_set = set(m.team_a)
        tb_set = set(m.team_b)
        p_agg: dict[str, dict[str, Any]] = defaultdict(
            lambda: {
                "r": 0, "epa": 0.0, "spk_d": 0.0, "spk_n": 0, "set_d": 0.0, "set_n": 0,
                "lib_d": 0.0, "lib_n": 0, "blk_d": 0.0, "blk_n": 0,
                "set_pd": 0.0, "set_pn": 0, "set_dd": 0.0, "set_dn": 0, "set_ast": 0, "set_tma": 0,
            }
        )
        for ri, r in sess_rallies[sess]:
            cs = r["contacts"]
            Lc = len(cs)
            w_side = r["winner_side"]
            std_epas = oof_std_epas[ri]
            block_ok = bool(r.get("block_ok", r.get("src", "archive") != "vbr"))
            for pk in set(r["team_pos"] + r["team_neg"]):
                if pk and not pk.startswith("CPU::"):
                    p_agg[pk]["r"] += 1
            for i, c in enumerate(cs):
                pk = c.get("key")
                if not pk or pk.startswith("CPU::"):
                    continue
                epa_i = float(std_epas[i])
                p_agg[pk]["epa"] += epa_i
                if c.get("kind") == "block" and block_ok:
                    p_agg[pk]["blk_d"] += epa_i
                    p_agg[pk]["blk_n"] += 1
                rd = rally_role_deltas.get((ri, i))
                if rd:
                    rk, dval = rd
                    p_agg[pk][f"{rk}_d"] += dval
                    p_agg[pk][f"{rk}_n"] += 1
                    if rk == "set":
                        if c.get("kind") in pa.SETTER_OFFENSE_KINDS:
                            p_agg[pk]["set_dd"] += dval
                            p_agg[pk]["set_dn"] += 1
                        else:
                            p_agg[pk]["set_pd"] += dval
                            p_agg[pk]["set_pn"] += 1
                            if i + 1 < Lc and cs[i + 1]["side"] == c["side"] and cs[i + 1]["kind"] in pa.ATTACK_KINDS:
                                p_agg[pk]["set_tma"] += 1
                                rem_l = Lc - i - 2
                                opp_a = sum(1 for x in cs[i + 2 :] if x["side"] != c["side"])
                                if rem_l - opp_a == 0 and opp_a <= 1 and c["side"] == w_side:
                                    p_agg[pk]["set_ast"] += 1

        sub_ab = rf.infer_sub_team_ab(rallies, sess, ta_set, tb_set) if any(k not in ta_set and k not in tb_set for k in p_agg) else {}
        rows = []
        for pk, d in p_agg.items():
            team_ab = 0 if pk in ta_set else (1 if pk in tb_set else sub_ab.get(pk, 0))
            nm = display_names.get(pk) or (f"Player …{pk[-4:]}" if pk.startswith("SID::") else pk.split("::", 1)[-1])
            a_v = rm._clean_num(100.0 * d["spk_d"] / d["spk_n"], 1) if d["spk_n"] >= 2 else None
            s_v = rm._clean_num(100.0 * d["set_d"] / d["set_n"], 1) if d["set_n"] >= 2 else None
            l_v = rm._clean_num(100.0 * d["lib_d"] / d["lib_n"], 1) if d["lib_n"] >= 2 else None
            b_v = rm._clean_num(d["blk_d"], 2) if d["blk_n"] >= 1 else None
            sp_v = rm._clean_num(100.0 * d["set_pd"] / d["set_pn"], 1) if d["set_pn"] >= 1 else None
            sd_v = rm._clean_num(100.0 * d["set_dd"] / d["set_dn"], 1) if d["set_dn"] >= 1 else None
            rows.append([
                nm, mmr_key_to_idx.get(pk, -1), team_ab, d["r"],
                round(d["epa"], 2), a_v, d["spk_n"], s_v, d["set_n"], l_v, d["lib_n"], b_v, d["blk_n"],
                sp_v, sd_v, d["set_dn"], d["set_ast"], d["set_tma"],
            ])
        rows.sort(key=lambda r: (r[2], -r[4], r[0]))
        sheets[str(mi)] = rows
    if lib_threat_p:
        import vbr_spatial
        vbr_spatial.attach_match_spatial_libero(sheets, match_to_sess, rallies, lib_threat_p, mmr_key_to_idx, display_names)
    rf.attach_match_box_counts(sheets, match_to_sess, matches, rallies, mmr_key_to_idx, display_names)
    return sheets


OFFICIAL_RANK_TIERS = sanitize.OFFICIAL_RANK_TIERS
NATIONAL_RANK_STEP = sanitize.NATIONAL_RANK_STEP
_parse_rank_int = sanitize.validate_rank_int
_parse_rank_label = sanitize.validate_rank_label


def extract_official_ranks(
    profile_blobs: list[tuple[str, dict]],
    sid_latest_name: dict[str, str],
    name_to_sid: dict[str, str],
) -> dict[str, int]:
    """Extract each player's latest official in-game rank step (0..18) from profiles.json ranked matches."""
    import ingest as ing

    latest: dict[str, tuple[float, int, int]] = {}
    for _, data in profile_blobs:
        for pr in ing._iter_profile_dicts(data):
            for hist_key in ("match_history", "favorite_matches"):
                for m in pr.get(hist_key) or []:
                    if not isinstance(m, dict) or m.get("kind") != "ranked":
                        continue
                    if m.get("mode") not in ("4v4", "5v5"):
                        continue
                    ts = float(m.get("ts") or 0.0)
                    my_name = str(m.get("my_name") or "").strip()
                    top_rk = m.get("rk")
                    top_to = _parse_rank_label(top_rk.get("to")) if isinstance(top_rk, dict) and top_rk.get("to") else -1
                    for pl in m.get("players") or []:
                        if not isinstance(pl, dict):
                            continue
                        key, _, _ = ing._resolve_profile_player(pl, sid_latest_name, name_to_sid)
                        if key == ing.CPU_KEY:
                            continue
                        rk = _parse_rank_int(pl.get("rk"))
                        if rk is not None and rk >= 0:
                            cand = (ts, 0, rk)
                            if key not in latest or cand[:2] > latest[key][:2]:
                                latest[key] = cand
                        if my_name and (pl.get("name") == my_name or pl.get("ready_name") == my_name) and top_to >= 0:
                            cand = (ts, 1, top_to)
                            if key not in latest or cand[:2] > latest[key][:2]:
                                latest[key] = cand
    return {k: v[2] for k, v in latest.items()}


def extract_recent_uploads(submissions_dir: pathlib.Path | None, limit: int = 30) -> list[dict[str, str]]:
    """Collect recent player upload records (name, sid4, at) from corpus and submission bundles."""
    if not submissions_dir or not submissions_dir.exists():
        return []
    import corpus_db
    import r2_sync

    uploads: dict[tuple[str, str], dict[str, str]] = {}

    def record(raw: Any) -> None:
        if not isinstance(raw, dict):
            return
        nm = str(raw.get("name") or raw.get("player_name") or "").strip()
        at = str(raw.get("at") or raw.get("collected_at_utc") or "").strip()
        sid = str(raw.get("player_sid") or "").strip()
        sid4 = str(raw.get("sid4") or (f"…{sid[-4:]}" if len(sid) >= 4 else "")).strip()
        if nm and nm.lower() != "community" and at:
            uploads[(sid4 or nm.lower(), at)] = {"name": nm, "sid4": sid4, "at": at}

    db_path = corpus_db.find_corpus_db(submissions_dir)
    if db_path is not None:
        for u in corpus_db.iter_sqlite_recent_uploads(db_path, limit=limit * 4):
            record(u)

    for _, doc in r2_sync.iter_json_gz_docs(submissions_dir):
        record(doc.get("manifest"))
        for u in doc.get("recent_uploads") or []:
            record(u)

    for zp in sorted(submissions_dir.glob("*.zip")):
        try:
            with zipfile.ZipFile(zp, "r") as zf:
                man_nm = r2_sync.find_zip_member(zf, "manifest.json")
                if man_nm is not None:
                    raw_man = r2_sync.read_zip_member_limited(zf, man_nm, 262144)
                    record(sanitize.loads_strict_json(raw_man))
        except Exception as exc:
            print(f"WARN: Failed reading upload manifest from {zp}: {exc}", file=sys.stderr)

    return sorted(uploads.values(), key=lambda x: (x["at"], x["name"], x["sid4"]))[-limit:]


def match_sessions_to_matches(matches: list[Any], p) -> dict[int, int]:
    """Greedily match MMR matches to packed PBP sessions by timestamp and human overlap."""
    pid_hum = rf.human_pid_mask(p)
    n_pid = p.n_pid
    n_sess = len(p.sess_names)
    if p.n_r:
        sess_ts = np.full(n_sess, -np.inf, dtype=np.float64)
        np.maximum.at(sess_ts, p.r_sess, p.r_ts)
    else:
        sess_ts = np.zeros(n_sess, dtype=np.float64)
    pos_pair, neg_pair = rf.roster_pairs(p, pid_hum)
    if pos_pair.size or neg_pair.size:
        upair = pa.unique_sorted(np.concatenate([pos_pair, neg_pair]))
        ur = (upair // n_pid).astype(np.int32)
        upid = (upair % n_pid).astype(np.int32)
    else:
        ur = upid = np.empty(0, dtype=np.int32)
    if ur.size:
        sp = pa.unique_sorted(p.r_sess[ur].astype(np.int64) * n_pid + upid)
        sp_sess = (sp // n_pid).astype(np.int32)
        sp_pid = (sp % n_pid).astype(np.int32)
    else:
        sp_sess = sp_pid = np.empty(0, dtype=np.int32)
    sess_humans: list[set[int]] = [set() for _ in range(n_sess)]
    if sp_sess.size:
        order = np.argsort(sp_sess, kind="stable")
        s_sorted = sp_sess[order]
        p_sorted = sp_pid[order]
        bounds = np.flatnonzero(np.diff(s_sorted)) + 1
        starts_s = np.concatenate(([0], bounds))
        ends_s = np.concatenate((bounds, [s_sorted.size]))
        for st, en in zip(starts_s, ends_s):
            sess_humans[int(s_sorted[st])] = set(p_sorted[st:en].tolist())
    sess_sorted = sorted(((float(sess_ts[i]), i, sess_humans[i]) for i in range(n_sess)), key=lambda x: x[0])
    sess_ts_sorted = [x[0] for x in sess_sorted]
    cand_pairs = []
    k2p = p.key_to_pid
    for mi, m in enumerate(matches):
        mh = {k for k in m.team_a + m.team_b if rm._is_human(k)}
        req = max(2, len(mh) // 2)
        mh_pids = {pid for k in mh if (pid := k2p.get(k)) is not None}
        mts = float(m.ts)
        lo = bisect_left(sess_ts_sorted, mts - 600.0 - 1e-9)
        hi = bisect_right(sess_ts_sorted, mts + 600.0 + 1e-9)
        for idx in range(lo, hi):
            ts_max, si, sh = sess_sorted[idx]
            dt_s = abs(mts - ts_max)
            ov = len(mh_pids & sh)
            if dt_s <= 600.0 and ov >= req:
                cand_pairs.append((-ov, dt_s, mi, si))
    cand_pairs.sort()
    used_m: set[int] = set()
    used_s: set[int] = set()
    match_to_sess: dict[int, int] = {}
    for _, _, mi, si in cand_pairs:
        if mi in used_m or si in used_s:
            continue
        used_m.add(mi)
        used_s.add(si)
        match_to_sess[mi] = si
    return match_to_sess


def attach_match_box_counts_packed(
    sheets: dict[str, list[list]],
    match_to_sess_name: dict[int, str],
    matches: list,
    p: pa.PackedRallies,
    mmr_key_to_idx: dict[str, int],
    display_names: dict[str, str],
) -> None:
    """Vectorized per-match box-count attachment over PackedRallies."""
    sess_to_id = {s: i for i, s in enumerate(p.sess_names)}
    sess_to_matches: dict[int, list[int]] = defaultdict(list)
    for mi, sname in match_to_sess_name.items():
        if sheets.get(str(mi)) and sname in sess_to_id:
            sess_to_matches[sess_to_id[sname]].append(mi)
    if not sess_to_matches:
        return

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
    n_k = len(p.kinds)
    set_off_k = np.zeros(n_k, dtype=bool)
    for kn in pa.SETTER_OFFENSE_KINDS:
        if kn in k2id:
            set_off_k[k2id[kn]] = True
    spk_k = np.zeros(n_k, dtype=bool)
    for kn in pa.SPIKER_KINDS:
        if kn in k2id:
            spk_k[k2id[kn]] = True
    def_k = np.zeros(n_k, dtype=bool)
    for kn in ("receive", "dig", "bump", "shank", "carom"):
        if kn in k2id:
            def_k[k2id[kn]] = True
    dir_k = np.zeros(n_k, dtype=bool)
    for kn in (pa.ATTACK_KINDS | {"block", "serve"}):
        if kn in k2id:
            dir_k[k2id[kn]] = True

    n_pid = p.n_pid
    pid_hum = rf.human_pid_mask(p)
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
        c_blk_ok = p.r_block_ok[p.c_rally[cidx]]

        tp_s = p.tp_pad[r_idx]
        tn_s = p.tn_pad[r_idx]
        tp_len = p.tp_len_pad[r_idx]
        tn_len = p.tn_len_pad[r_idx]
        sids = np.arange(tp_s.shape[1], dtype=np.int32)[None, :]
        tp_v = sids < tp_len[:, None]
        tn_v = sids < tn_len[:, None]
        r_has_c = rlens > 0
        r_last_c = p.r_ends[r_idx[r_has_c]] - 1
        r_w = p.r_win[r_idx[r_has_c]]
        r_last_is_dir = (p.c_side[r_last_c] == r_w) & dir_k[p.c_kind[r_last_c]]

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

            is_set2 = (ct == 2) & ((ck == set_id) | set_off_k[ck])
            side_set2_0 = int((is_set2 & (c_ab == 0)).sum())
            side_set2_1 = int((is_set2 & (c_ab == 1)).sum())
            is_set2_h = is_set2 & c_hum
            is_desig_pid = np.zeros(n_pid, dtype=bool)
            if is_set2_h.any():
                hp = cpid[is_set2_h]
                hab = c_ab[is_set2_h]
                v0 = np.bincount(hp[hab == 0], minlength=n_pid)
                v1 = np.bincount(hp[hab == 1], minlength=n_pid)
                tot_s = v0 + v1
                dom_side_tot = np.where(v1 > v0, max(1, side_set2_1), max(1, side_set2_0))
                is_desig_pid = (tot_s >= 4) & (tot_s >= 0.4 * dom_side_tot)

            w_ab = np.where(r_w == 1, pos_ab[r_has_c], neg_ab[r_has_c])
            tw = [int((w_ab == 0).sum()), int((w_ab == 1).sum())]
            td = [int(((w_ab == 0) & r_last_is_dir).sum()), int(((w_ab == 1) & r_last_is_dir).sum())]

            row_by_id = {(int(r[1]), str(r[0])): r for r in rows}
            active_pids = np.unique(cpid[c_hum])
            valid_pid_mask = np.zeros(n_pid, dtype=bool)
            for ap in active_pids.tolist():
                if pid_ident[ap] in row_by_id:
                    valid_pid_mask[ap] = True
            hm = c_hum & valid_pid_mask[np.clip(cpid, 0, n_pid - 1)]
            if not hm.any():
                bx_map = {}
            else:
                p_h = cpid[hm]
                k_h = ck[hm]
                t_h = ct[hm]
                last_h = clast[hm]
                pen_h = cpen[hm]
                won_h = cwon[hm]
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
                    is_spk_ns & last_h & won_h,
                    is_spk_ns,
                    is_spk_ns & last_h & (~won_h),
                    is_spk_ns & (~last_h) & blk_nxt_loss,
                    is_2t & last_h & won_h,
                    is_2t,
                    is_2t & ((last_h & (~won_h)) | ((~last_h) & blk_nxt_loss)),
                    ((is_spk & desig_h) | (not_2t & (k_h == dmp_id))) & last_h & won_h,
                    is_blk & last_h & won_h,
                    is_blk,
                    is_srv & last_h & won_h,
                    is_srv,
                    is_srv & last_h & (~won_h),
                    is_def & (k_h == rcv_id),
                    is_def & (k_h == dig_id),
                    is_def,
                    is_def & last_h & (~won_h),
                ]
                u_pids = np.unique(p_h)
                loc = np.searchsorted(u_pids, p_h)
                n_u = u_pids.size
                mat = np.zeros((n_u, 17), dtype=np.int64)
                for col_i, m_c in enumerate(conds):
                    if m_c.any():
                        mat[:, col_i] = np.bincount(loc[m_c], minlength=n_u)
                bx_map = {pid_ident[int(u_pids[j])]: mat[j].tolist() for j in range(n_u)}

            for row_i, row in enumerate(rows):
                ik = (int(row[1]), str(row[0]))
                bx = bx_map.get(ik)
                if bx is None and row_i != 0:
                    continue
                while len(row) < 22:
                    row.append(None)
                ctx = row[21] if isinstance(row[21], dict) else {}
                if bx is not None:
                    ctx["bx"] = bx
                if row_i == 0:
                    ctx["tw"] = tw
                    ctx["td"] = td
                row[21] = ctx


def _compute_match_grade_sheets_packed(
    matches: list[Any],
    p,
    epas_flat: np.ndarray | None,
    rally_role_deltas: dict[tuple[int, int], tuple[str, float]],
    mmr_key_to_idx: dict[str, int],
    display_names: dict[str, str],
    role_code: np.ndarray | None = None,
    role_delta: np.ndarray | None = None,
    lib_threat_p: dict[tuple[int, int], float] | None = None,
) -> dict[str, list[list[Any]]]:
    pid_hum = rf.human_pid_mask(p)
    n_pid = p.n_pid
    n_sess = len(p.sess_names)
    if epas_flat is None:
        epas_flat = np.zeros(p.n_c, dtype=np.float64)
    pos_pair, neg_pair = rf.roster_pairs(p, pid_hum)
    if pos_pair.size or neg_pair.size:
        upair = pa.unique_sorted(np.concatenate([pos_pair, neg_pair]))
        ur = (upair // n_pid).astype(np.int32)
        upid = (upair % n_pid).astype(np.int32)
    else:
        ur = upid = np.empty(0, dtype=np.int32)
    match_to_sess = match_sessions_to_matches(matches, p)
    if not match_to_sess:
        return {}
    m_idx_for_sess = np.full(n_sess, -1, dtype=np.int32)
    for mi, si in match_to_sess.items():
        m_idx_for_sess[si] = mi
    if ur.size:
        pair_match = m_idx_for_sess[p.r_sess[ur]]
        valid = pair_match >= 0
        roster_keys = pair_match[valid].astype(np.int64) * n_pid + upid[valid]
    else:
        roster_keys = np.empty(0, dtype=np.int64)
    if p.n_c:
        c_hum = (p.c_pid >= 0) & pid_hum[np.clip(p.c_pid, 0, max(n_pid - 1, 0))]
        c_match = m_idx_for_sess[p.r_sess[p.c_rally]]
        cmask = c_hum & (c_match >= 0)
        cidx = np.flatnonzero(cmask)
        cm = c_match[cidx]
        cp = p.c_pid[cidx]
        contact_keys = cm.astype(np.int64) * n_pid + cp
    else:
        cidx = np.empty(0, dtype=np.int64)
        contact_keys = np.empty(0, dtype=np.int64)
    if roster_keys.size or contact_keys.size:
        uk = pa.unique_sorted(np.concatenate([roster_keys, contact_keys]))
    else:
        uk = np.empty(0, dtype=np.int64)
    if not uk.size:
        return {str(mi): [] for mi in match_to_sess}
    if roster_keys.size:
        r_count = np.bincount(np.searchsorted(uk, roster_keys), minlength=uk.size).astype(np.float64)
    else:
        r_count = np.zeros(uk.size, dtype=np.float64)
    if contact_keys.size:
        pair_idx = np.searchsorted(uk, contact_keys)
        epa_c = epas_flat[cidx].astype(np.float64)
        epa_sum = np.bincount(pair_idx, weights=epa_c, minlength=uk.size)
        contact_count = np.bincount(pair_idx, minlength=uk.size)
        blk_id = p.kind_to_id.get("block", -1)
        blk_sel = (p.c_kind[cidx] == blk_id) & p.r_block_ok[p.c_rally[cidx]]
        blk_sums = np.bincount(pair_idx[blk_sel], weights=epa_c[blk_sel], minlength=uk.size) if blk_sel.any() else np.zeros(uk.size, dtype=np.float64)
        blk_cnts = np.bincount(pair_idx[blk_sel], minlength=uk.size) if blk_sel.any() else np.zeros(uk.size, dtype=np.int64)
    else:
        pair_idx = np.empty(0, dtype=np.int64)
        epa_sum = np.zeros(uk.size, dtype=np.float64)
        contact_count = np.zeros(uk.size, dtype=np.int64)
        blk_sums = np.zeros(uk.size, dtype=np.float64)
        blk_cnts = np.zeros(uk.size, dtype=np.int64)
    code_map = {"lib": 1, "set": 2, "spk": 3}
    if role_code is None or role_delta is None:
        role_code = np.zeros(p.n_c, dtype=np.int8)
        role_val = np.zeros(p.n_c, dtype=np.float64)
        starts_r = p.r_starts
        for (ri, pos), (rk, dv) in rally_role_deltas.items():
            ci = int(starts_r[int(ri)]) + int(pos)
            if 0 <= ci < p.n_c:
                role_code[ci] = code_map.get(rk, 0)
                role_val[ci] = dv
    else:
        role_val = role_delta
    role_sums: dict[str, np.ndarray] = {}
    role_cnts: dict[str, np.ndarray] = {}
    set_pd = np.zeros(uk.size, dtype=np.float64)
    set_pn = np.zeros(uk.size, dtype=np.int64)
    set_dd = np.zeros(uk.size, dtype=np.float64)
    set_dn = np.zeros(uk.size, dtype=np.int64)
    set_ast = np.zeros(uk.size, dtype=np.int64)
    set_tma = np.zeros(uk.size, dtype=np.int64)
    if cidx.size:
        rcs = role_code[cidx]
        rvs = role_val[cidx]
        for prefix, code_v in (("spk", 3), ("set", 2), ("lib", 1)):
            sel = rcs == code_v
            if sel.any():
                role_sums[prefix] = np.bincount(pair_idx[sel], weights=rvs[sel], minlength=uk.size)
                role_cnts[prefix] = np.bincount(pair_idx[sel], minlength=uk.size)
            else:
                role_sums[prefix] = np.zeros(uk.size, dtype=np.float64)
                role_cnts[prefix] = np.zeros(uk.size, dtype=np.int64)
        set_sel = rcs == 2
        if set_sel.any():
            sc = cidx[set_sel]
            sp = pair_idx[set_sel]
            sv = rvs[set_sel]
            off_k = np.zeros(len(p.kinds), dtype=bool)
            for kn in pa.SETTER_OFFENSE_KINDS:
                if kn in p.kind_to_id:
                    off_k[p.kind_to_id[kn]] = True
            att_k = np.zeros(len(p.kinds), dtype=bool)
            for kn in pa.ATTACK_KINDS:
                if kn in p.kind_to_id:
                    att_k[p.kind_to_id[kn]] = True
            is_d = off_k[p.c_kind[sc]]
            is_p = ~is_d
            if is_p.any():
                set_pd = np.bincount(sp[is_p], weights=sv[is_p], minlength=uk.size)
                set_pn = np.bincount(sp[is_p], minlength=uk.size)
                nk_s = p.c_next_kind[sc[is_p]]
                tma_m = (
                    (p.c_pos[sc[is_p]] < p.c_rlen[sc[is_p]] - 1)
                    & (p.c_next_side[sc[is_p]] == p.c_side[sc[is_p]])
                    & (nk_s >= 0) & att_k[np.where(nk_s >= 0, nk_s, 0)]
                )
                rem_l = p.c_rlen[sc[is_p]] - 2 - p.c_pos[sc[is_p]]
                opp_a = p.c_opp_after[sc[is_p]]
                ast_m = tma_m & ((rem_l - opp_a) == 0) & (opp_a <= 1) & (p.c_won[sc[is_p]] == 1.0)
                set_tma = np.bincount(sp[is_p][tma_m], minlength=uk.size)
                set_ast = np.bincount(sp[is_p][ast_m], minlength=uk.size)
            if is_d.any():
                set_dd = np.bincount(sp[is_d], weights=sv[is_d], minlength=uk.size)
                set_dn = np.bincount(sp[is_d], minlength=uk.size)
    else:
        for prefix in ("spk", "set", "lib"):
            role_sums[prefix] = np.zeros(uk.size, dtype=np.float64)
            role_cnts[prefix] = np.zeros(uk.size, dtype=np.int64)
    match_of = (uk // n_pid).astype(np.int32)
    pid_of = (uk % n_pid).astype(np.int32)
    ranges: dict[int, tuple[int, int]] = {}
    if match_of.size:
        bounds = np.flatnonzero(np.diff(match_of)) + 1
        starts_b = np.concatenate(([0], bounds))
        ends_b = np.concatenate((bounds, [match_of.size]))
        for st, en in zip(starts_b, ends_b):
            ranges[int(match_of[st])] = (int(st), int(en))
    sheets: dict[str, list[list[Any]]] = {}
    for mi in match_to_sess:
        m = matches[mi]
        ta_set = set(m.team_a)
        tb_set = set(m.team_b)
        rng = ranges.get(mi)
        rows: list[list[Any]] = []
        if rng:
            pks = [p.pid_keys[int(pid_of[j])] for j in range(rng[0], rng[1])]
            sub_ab = rf.infer_sub_team_ab(p.rallies, p.sess_names[match_to_sess[mi]], ta_set, tb_set) if any(k not in ta_set and k not in tb_set for k in pks) else {}
            for j in range(rng[0], rng[1]):
                pid = int(pid_of[j])
                pk = p.pid_keys[pid]
                team_ab = 0 if pk in ta_set else (1 if pk in tb_set else sub_ab.get(pk, 0))
                nm = display_names.get(pk) or (f"Player …{pk[-4:]}" if pk.startswith("SID::") else pk.split("::", 1)[-1])
                sn = int(role_cnts["spk"][j])
                stn = int(role_cnts["set"][j])
                ln = int(role_cnts["lib"][j])
                bn = int(blk_cnts[j])
                a_v = rm._clean_num(100.0 * role_sums["spk"][j] / sn, 1) if sn >= 2 else None
                s_v = rm._clean_num(100.0 * role_sums["set"][j] / stn, 1) if stn >= 2 else None
                l_v = rm._clean_num(100.0 * role_sums["lib"][j] / ln, 1) if ln >= 2 else None
                b_v = rm._clean_num(float(blk_sums[j]), 2) if bn >= 1 else None
                sp_v = rm._clean_num(100.0 * set_pd[j] / int(set_pn[j]), 1) if int(set_pn[j]) >= 1 else None
                sd_v = rm._clean_num(100.0 * set_dd[j] / int(set_dn[j]), 1) if int(set_dn[j]) >= 1 else None
                rows.append([
                    nm, mmr_key_to_idx.get(pk, -1), team_ab, int(r_count[j]),
                    round(float(epa_sum[j]), 2), a_v, sn, s_v, stn, l_v, ln, b_v, bn,
                    sp_v, sd_v, int(set_dn[j]), int(set_ast[j]), int(set_tma[j]),
                ])
            rows.sort(key=lambda r: (r[2], -r[4], r[0]))
        sheets[str(mi)] = rows
    m2s_names = {mi: p.sess_names[si] for mi, si in match_to_sess.items()}
    if lib_threat_p:
        import vbr_spatial
        desig_set, _ = rf.find_designated_sets(p)
        vbr_spatial.attach_match_spatial_libero(
            sheets, m2s_names, p.rallies, lib_threat_p, mmr_key_to_idx, display_names, desig_setters=desig_set
        )
    attach_match_box_counts_packed(sheets, m2s_names, matches, p, mmr_key_to_idx, display_names)
    return sheets
