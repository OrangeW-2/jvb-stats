"""Serve Pressure, Front-Row Blocking, Match PBP Grade Sheets, and Ridge SE helpers."""

from __future__ import annotations

import json
import math
import pathlib
import zipfile
from collections import Counter, defaultdict
from typing import Any

import numpy as np
from scipy import sparse
from scipy.linalg import cho_factor, solve_triangular

import role_metrics as rm

RECENT_WINDOW_DAYS = 7
SRV_EFF_SHRINK = 40.0
BLK_EFF_SHRINK = 25.0
SPEC_VPM_SHRINK = 150.0
FAILED_RETURN_KINDS = {"bump", "carom", "dig", "shank", "receive", "block"}


def compute_rapm_se(X_r, y_pm: np.ndarray, reg, n_p: int, alpha: float) -> np.ndarray:
    """Compute approximate Ridge standard errors (in pts/100 rallies) for the first n_p players."""
    n_obs, n_cols = X_r.shape
    resid = y_pm - reg.predict(X_r)
    df = max(1, n_obs - min(n_p, n_obs // 2))
    sigma2 = float(np.dot(resid, resid) / df)
    if sparse.issparse(X_r):
        mu = np.asarray(X_r.mean(axis=0)).ravel()
        XtX = (X_r.T @ X_r).toarray()
    else:
        X_arr = np.asarray(X_r, dtype=np.float64)
        mu = np.mean(X_arr, axis=0)
        XtX = X_arr.T @ X_arr
    A = XtX - n_obs * np.outer(mu, mu)
    A[np.diag_indices(n_cols)] += alpha
    c, low = cho_factor(A, lower=True, check_finite=False)
    L_inv = solve_triangular(c, np.eye(n_cols, dtype=np.float64), lower=low, check_finite=False)
    cov_diag = np.sum(L_inv * L_inv, axis=0)[:n_p]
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
) -> dict[str, Any]:
    """Compute OOF Serve Pressure (SP-Eff) and Front-Row Blocking (Blk-Eff) ratings."""
    if not rallies:
        return {"meta": {}, "servers": [], "blockers": []}

    rec_cutoff = max(r["ts"] for r in rallies) - RECENT_WINDOW_DAYS * 86400.0

    # Pass 1: collect raw serve-pressure outcome (serving-team win value) & raw block EPA
    raw_srv: dict[tuple[int, int], tuple[float, int, int, int]] = {}
    raw_blk: dict[tuple[int, int], tuple[float, int, int, int]] = {}
    for ri, r in enumerate(rallies):
        cs = r["contacts"]
        w = r["winner_side"]
        L = len(cs)
        v_pg = v_pg_by_rally[ri]
        std_epas = oof_std_epas[ri]
        # `.vbr` reconstruction cannot attribute ~25-30% of non-combo blocks to a
        # slot, which biases Stuff% / Blk-Eff, so Blocker metrics stay `.vbtsess`-only.
        block_ok = r.get("src", "vbtsess") != "vbr"
        for i, c in enumerate(cs):
            k = c.get("key")
            if not rm._is_human(k):
                continue
            kind = c["kind"]
            side = c["side"]
            if kind == "serve":
                if i == L - 1:
                    won = 1 if side == w else 0
                    val = float(won)
                    is_ace = int(won == 1)
                    is_err = int(won == 0)
                    is_g3 = 0
                    raw_srv[(ri, i)] = (val, is_ace, is_err, is_g3)
                elif i + 1 < L and cs[i + 1]["side"] != side and cs[i + 1]["kind"] != "block":
                    g = rm.pass_grade_dv(cs, i + 1, w)
                    val = 1.0 - float(v_pg[g])
                    nxt_k = cs[i + 1]["kind"]
                    is_ace = int(i + 1 == L - 1 and side == w and nxt_k in FAILED_RETURN_KINDS)
                    is_err = 0
                    is_g3 = int(g == "G3_insys_att")
                    raw_srv[(ri, i)] = (val, is_ace, is_err, is_g3)
            elif kind == "block" and block_ok:
                val = float(std_epas[i])
                is_stuff = int(i == L - 1 and side == w)
                is_err = int(i == L - 1 and side != w)
                is_inplay = int(i < L - 1)
                raw_blk[(ri, i)] = (val, is_stuff, is_inplay, is_err)

    # Pass 2: 5-fold session-grouped OOF centering against human serve / block baselines
    srv_acc: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "n": 0, "jmp_n": 0, "flt_n": 0, "sum_d": 0.0, "jmp_d": 0.0, "flt_d": 0.0,
            "ace": 0, "err": 0, "rcv": 0, "g3": 0, "rec_d": 0.0, "rec_n": 0,
        }
    )
    blk_acc: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "n": 0, "stuff": 0, "inplay": 0, "err": 0, "sum_d": 0.0, "sum_std": 0.0,
            "rec_d": 0.0, "rec_n": 0,
        }
    )
    ev_srv: list[tuple[int, str, float]] = []
    ev_blk: list[tuple[int, str, float]] = []

    for fold in range(rm.N_FOLDS):
        tr_srv = [v[0] for (ri, _), v in raw_srv.items() if sess_fold[rallies[ri]["session"]] != fold]
        tr_blk = [v[0] for (ri, _), v in raw_blk.items() if sess_fold[rallies[ri]["session"]] != fold]
        mu_srv = float(np.mean(tr_srv)) if tr_srv else 0.45
        mu_blk = float(np.mean(tr_blk)) if tr_blk else 0.0

        for ri, r in enumerate(rallies):
            if sess_fold[r["session"]] != fold:
                continue
            cs = r["contacts"]
            is_rec = r["ts"] >= rec_cutoff
            for i, c in enumerate(cs):
                k = c.get("key")
                if (ri, i) in raw_srv:
                    val, is_ace, is_err, is_g3 = raw_srv[(ri, i)]
                    d = val - mu_srv
                    sa = srv_acc[k]
                    sa["n"] += 1
                    sa["sum_d"] += d
                    sa["ace"] += is_ace
                    sa["err"] += is_err
                    if i < len(cs) - 1:
                        sa["rcv"] += 1
                        sa["g3"] += is_g3
                    if c.get("is_float"):
                        sa["flt_n"] += 1
                        sa["flt_d"] += d
                    else:
                        sa["jmp_n"] += 1
                        sa["jmp_d"] += d
                    if is_rec:
                        sa["rec_d"] += d
                        sa["rec_n"] += 1
                    ev_srv.append((ri, k, d))
                if (ri, i) in raw_blk:
                    val, is_stuff, is_inplay, is_err = raw_blk[(ri, i)]
                    d = val - mu_blk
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

    srv_items = []
    for k, sa in srv_acc.items():
        if sa["n"] < 20 or p_rallies[k] == 0:
            continue
        vr = vpm_map.get(k, {})
        nr = int(p_rallies[k])
        n = sa["n"]
        sp_eff = 100.0 * sa["sum_d"] / (n + SRV_EFF_SHRINK)
        sp_raw = 100.0 * sa["sum_d"] / n
        sp_vpm = 100.0 * sa["sum_d"] / (nr + SPEC_VPM_SHRINK)
        qual = bool(nr >= 100 and n >= 25)
        rec_eff = (100.0 * sa["rec_d"] / (sa["rec_n"] + SRV_EFF_SHRINK)) if sa["rec_n"] >= 5 else None
        jmp_eff = (100.0 * sa["jmp_d"] / (sa["jmp_n"] + 25.0)) if sa["jmp_n"] >= 5 else None
        flt_eff = (100.0 * sa["flt_d"] / (sa["flt_n"] + 25.0)) if sa["flt_n"] >= 5 else None
        nm = vr.get("name") or display_names.get(k) or p_names.get(k) or (f"Player …{k[-4:]}" if k.startswith("SID::") else k.split("::", 1)[-1])
        srv_items.append((
            qual, sp_eff,
            [
                nm, rm._short_id(k), mmr_key_to_idx.get(k, -1), int(qual), nr,
                n, sa["jmp_n"], sa["flt_n"],
                round(sa["sum_d"], 4), rm._clean_num(sp_raw, 2), rm._clean_num(sp_vpm, 2),
                rm._clean_num(100.0 * sa["ace"] / n, 1), rm._clean_num(100.0 * sa["err"] / n, 1),
                rm._clean_num(100.0 * sa["g3"] / sa["rcv"], 1) if sa["rcv"] else None,
                rm._clean_num(100.0 * sa["flt_n"] / n, 1), rm._clean_num(vr.get("vpm"), 2),
                rm._clean_num(rec_eff, 2), sa["rec_n"],
                rm._clean_num(jmp_eff, 2), rm._clean_num(flt_eff, 2),
            ],
        ))

    blk_items = []
    for k, ba in blk_acc.items():
        if ba["n"] < 10 or p_rallies[k] == 0:
            continue
        vr = vpm_map.get(k, {})
        nr = int(p_rallies[k])
        n = ba["n"]
        b_eff = 100.0 * ba["sum_d"] / (n + BLK_EFF_SHRINK)
        b_raw = 100.0 * ba["sum_d"] / n
        b_vpm = 100.0 * ba["sum_d"] / (nr + SPEC_VPM_SHRINK)
        qual = bool(nr >= 100 and n >= 15)
        rec_eff = (100.0 * ba["rec_d"] / (ba["rec_n"] + BLK_EFF_SHRINK)) if ba["rec_n"] >= 5 else None
        nm = vr.get("name") or display_names.get(k) or p_names.get(k) or (f"Player …{k[-4:]}" if k.startswith("SID::") else k.split("::", 1)[-1])
        blk_items.append((
            qual, b_eff,
            [
                nm, rm._short_id(k), mmr_key_to_idx.get(k, -1), int(qual), nr,
                n, ba["stuff"], ba["inplay"], ba["err"],
                round(ba["sum_d"], 4), rm._clean_num(b_raw, 2), rm._clean_num(b_vpm, 2),
                rm._clean_num(100.0 * ba["stuff"] / n, 1), rm._clean_num(100.0 * ba["inplay"] / n, 1),
                rm._clean_num(100.0 * ba["err"] / n, 1), rm._clean_num(100.0 * ba["sum_std"] / nr, 2),
                rm._clean_num(vr.get("vpm"), 2), rm._clean_num(rec_eff, 2), ba["rec_n"],
                rm._clean_num(vr.get("srv_rapm"), 2),
            ],
        ))

    srv_items.sort(key=lambda x: (not x[0], -x[1]))
    blk_items.sort(key=lambda x: (not x[0], -x[1]))

    srv_sb = rm.split_half_corr(ev_srv, 15)
    blk_sb = rm.split_half_corr(ev_blk, 10)
    return {
        "meta": {
            "srv_events_human": len(ev_srv),
            "blk_events_human": len(ev_blk),
            "srv_sigma": round(float(np.std([e[2] for e in ev_srv])) * 100.0, 2) if ev_srv else 20.0,
            "blk_sigma": round(float(np.std([e[2] for e in ev_blk])) * 100.0, 2) if ev_blk else 30.0,
            "srv_qual_n": sum(1 for x in srv_items if x[0]),
            "blk_qual_n": sum(1 for x in blk_items if x[0]),
            "srv_sb": srv_sb[1] if srv_sb else None,
            "blk_sb": blk_sb[1] if blk_sb else None,
        },
        "servers": [x[2] for x in srv_items],
        "blockers": [x[2] for x in blk_items],
    }


def compute_match_grade_sheets(
    matches: list[Any],
    rallies: list[dict[str, Any]],
    oof_std_epas: list[list[float]],
    rally_role_deltas: dict[tuple[int, int], tuple[str, float]],
    mmr_key_to_idx: dict[str, int],
    display_names: dict[str, str],
) -> dict[str, list[list[Any]]]:
    """Link PBP sessions to chronological MMR matches and build per-match player grade sheets."""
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
            if rm._is_human(k):
                sess_info[s]["humans"].add(k)

    # Greedy 1-to-1 matching prioritizing timestamp match and human overlap
    cand_pairs = []
    for mi, m in enumerate(matches):
        mh = {k for k in m.team_a + m.team_b if rm._is_human(k)}
        req = max(2, len(mh) // 2)
        for s, sm in sess_info.items():
            dt_s = abs(float(m.ts) - float(sm["ts_max"]))
            ov = len(mh & sm["humans"])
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
            lambda: {"r": 0, "epa": 0.0, "spk_d": 0.0, "spk_n": 0, "set_d": 0.0, "set_n": 0, "lib_d": 0.0, "lib_n": 0}
        )
        for ri, r in sess_rallies[sess]:
            cs = r["contacts"]
            std_epas = oof_std_epas[ri]
            for pk in set(r["team_pos"] + r["team_neg"]):
                if rm._is_human(pk):
                    p_agg[pk]["r"] += 1
            for i, c in enumerate(cs):
                pk = c.get("key")
                if not rm._is_human(pk):
                    continue
                p_agg[pk]["epa"] += float(std_epas[i])
                rd = rally_role_deltas.get((ri, i))
                if rd:
                    rk, dval = rd
                    p_agg[pk][f"{rk}_d"] += dval
                    p_agg[pk][f"{rk}_n"] += 1

        rows = []
        for pk, d in p_agg.items():
            team_ab = 0 if pk in ta_set else (1 if pk in tb_set else 0)
            nm = display_names.get(pk) or (f"Player …{pk[-4:]}" if pk.startswith("SID::") else pk.split("::", 1)[-1])
            a_v = rm._clean_num(100.0 * d["spk_d"] / d["spk_n"], 1) if d["spk_n"] >= 2 else None
            s_v = rm._clean_num(100.0 * d["set_d"] / d["set_n"], 1) if d["set_n"] >= 2 else None
            l_v = rm._clean_num(100.0 * d["lib_d"] / d["lib_n"], 1) if d["lib_n"] >= 2 else None
            rows.append([
                nm, mmr_key_to_idx.get(pk, -1), team_ab, d["r"],
                round(d["epa"], 2), a_v, d["spk_n"], s_v, d["set_n"], l_v, d["lib_n"],
            ])
        rows.sort(key=lambda r: (r[2], -r[4], r[0]))
        sheets[str(mi)] = rows
    return sheets


OFFICIAL_RANK_TIERS = ("novice", "rookie", "amateur", "semi-pro", "pro", "all-star")
NATIONAL_RANK_STEP = 18


def _parse_rank_int(val: Any) -> int | None:
    if val is None:
        return None
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"Unexpected rank step type: {val!r}")
    iv = int(round(val))
    if abs(val - iv) > 1e-6 or iv < -1 or iv > NATIONAL_RANK_STEP:
        raise ValueError(f"Out-of-range rank step: {val!r}")
    return iv


def _parse_rank_label(label: Any) -> int:
    s = str(label or "").strip().lower()
    if not s or s == "unranked":
        return -1
    if s == "national":
        return NATIONAL_RANK_STEP
    parts = s.rsplit(" ", 1)
    if len(parts) == 2 and parts[0] in OFFICIAL_RANK_TIERS and parts[1] in ("1", "2", "3"):
        return OFFICIAL_RANK_TIERS.index(parts[0]) * 3 + (3 - int(parts[1]))
    raise ValueError(f"Unknown official rank label: {label!r}")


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
        with zipfile.ZipFile(zp, "r") as zf:
            man_nm = r2_sync.find_zip_member(zf, "manifest.json")
            if man_nm is not None:
                record(json.loads(r2_sync.read_zip_member_limited(zf, man_nm, 262144).decode("utf-8")))

    return sorted(uploads.values(), key=lambda x: (x["at"], x["name"], x["sid4"]))[-limit:]
