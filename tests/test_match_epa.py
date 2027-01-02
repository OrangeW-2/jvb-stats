"""Invariant, payout-ordering, and Match Recap integration tests for match_epa."""

from __future__ import annotations

import pathlib
import sys
from types import SimpleNamespace

import numpy as np

SRC_DIR = pathlib.Path(__file__).resolve().parent.parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import attack_grade as ag  # noqa: E402
import extra_metrics as em  # noqa: E402
import match_epa  # noqa: E402
import pbp_arrays as pa  # noqa: E402


def _c(
    key: str,
    side: int,
    kind: str,
    touch_no: int,
    *,
    power: float = 0.5,
    is_float: bool = False,
    p: list[float] | None = None,
    d: list[float] | None = None,
    t: float | None = None,
) -> dict:
    out: dict = {
        "key": key,
        "name": key.split("::", 1)[-1],
        "side": side,
        "kind": kind,
        "touch_no": touch_no,
        "power": power,
        "is_float": is_float,
    }
    if p is not None:
        out["p"] = p
    if d is not None:
        out["d"] = d
    if t is not None:
        out["t"] = t
    return out


def _rally(
    sess: str,
    ts: float,
    winner_side: int,
    team_pos: list[str],
    team_neg: list[str],
    contacts: list[dict],
    *,
    reason: str = "",
    src: str = "vbr",
    serr_tag: int = 0,
    whiff_key: str | None = None,
    drop_keys: tuple[str, ...] = (),
) -> dict:
    r: dict = {
        "session": sess,
        "ts": ts,
        "mode": "4v4",
        "src": src,
        "winner_side": winner_side,
        "team_pos": list(team_pos),
        "team_neg": list(team_neg),
        "contacts": contacts,
        "reason": reason,
    }
    if serr_tag:
        r["_serr_tag"] = serr_tag
    if whiff_key:
        r["_whiff_key"] = whiff_key
    if drop_keys:
        r["_drop_keys"] = list(drop_keys)
    return r


def _build_synthetic_corpus() -> tuple[list[dict], list[str], list[str]]:
    """Build 10 sessions (5 folds) exercising every attack/serve/block/set/pass outcome."""
    ta = ["SID::1001", "SID::1002", "SID::1003", "SID::1004"]  # set, spk1, spk2, lib
    tb = ["SID::2001", "SID::2002", "SID::2003", "SID::2004"]
    rallies: list[dict] = []
    ts_base = 1_700_000_000.0

    for si in range(10):
        sess = f"s{si:02d}"
        t0 = ts_base + si * 3600.0
        for rep in range(18):
            # Alternate serving sides and include all major outcome grades.
            # 1. Untouched kill
            rallies.append(_rally(sess, t0 + rep * 10 + 0, -1, ta, tb, [
                _c(ta[1], 1, "serve", 1),
                _c(tb[3], -1, "receive", 1),
                _c(tb[0], -1, "set", 2),
                _c(tb[1], -1, "attack", 3),
            ]))
            # 2. Deflected kill (attack -> opponent shank/dig terminal loss)
            rallies.append(_rally(sess, t0 + rep * 10 + 1, -1, ta, tb, [
                _c(ta[1], 1, "serve", 1),
                _c(tb[3], -1, "receive", 1),
                _c(tb[0], -1, "set", 2),
                _c(tb[1], -1, "attack", 3),
                _c(ta[3], 1, "dig", 1),
            ]))
            # 3. Block-tool win (attack -> opponent block terminal loss)
            rallies.append(_rally(sess, t0 + rep * 10 + 2, -1, ta, tb, [
                _c(ta[1], 1, "serve", 1),
                _c(tb[3], -1, "receive", 1),
                _c(tb[0], -1, "set", 2),
                _c(tb[2], -1, "attack", 3),
                _c(ta[0], 1, "block", 0),
            ]))
            # 4. Forced OOS dig (attack -> opponent bump -> opponent free ball -> kill)
            rallies.append(_rally(sess, t0 + rep * 10 + 3, -1 if rep % 3 != 0 else 1, ta, tb, [
                _c(ta[1], 1, "serve", 1),
                _c(tb[3], -1, "receive", 1),
                _c(tb[0], -1, "set", 2),
                _c(tb[1], -1, "attack", 3),
                _c(ta[3], 1, "dig", 1),
                _c(ta[2], 1, "bump", 2),
                _c(tb[3], -1, "receive", 1),
                _c(tb[0], -1, "set", 2),
                _c(tb[2], -1, "attack", 3),
            ]))
            # 5. Cleanly dug spike (attack -> opponent clean dig -> set -> counter-kill)
            rallies.append(_rally(sess, t0 + rep * 10 + 4, 1 if rep % 3 != 0 else -1, ta, tb, [
                _c(ta[1], 1, "serve", 1),
                _c(tb[3], -1, "receive", 1),
                _c(tb[0], -1, "set", 2),
                _c(tb[1], -1, "attack", 3),
                _c(ta[3], 1, "dig", 1),
                _c(ta[0], 1, "set", 2),
                _c(ta[1], 1, "attack", 3),
            ]))
            # 6. Stuff block (attack -> opponent block wins immediately)
            rallies.append(_rally(sess, t0 + rep * 10 + 5, 1, ta, tb, [
                _c(ta[1], 1, "serve", 1),
                _c(tb[3], -1, "receive", 1),
                _c(tb[0], -1, "set", 2),
                _c(tb[1], -1, "attack", 3),
                _c(ta[0], 1, "block", 0),
            ]))
            # 7. Direct attack error
            rallies.append(_rally(sess, t0 + rep * 10 + 6, 1, ta, tb, [
                _c(ta[1], 1, "serve", 1),
                _c(tb[3], -1, "receive", 1),
                _c(tb[0], -1, "set", 2),
                _c(tb[2], -1, "attack", 3),
            ]))
            # 8. Opponent dig-winner (A_opp_ovp_loss): attack -> opponent dig wins rally
            rallies.append(_rally(sess, t0 + rep * 10 + 7, 1, ta, tb, [
                _c(ta[1], 1, "serve", 1),
                _c(tb[3], -1, "receive", 1),
                _c(tb[0], -1, "set", 2),
                _c(tb[2], -1, "attack", 3),
                _c(ta[3], 1, "dig", 1),
            ]))
            # 9. Deflected ace + non-setter emergency set + setter 2T dump
            rallies.append(_rally(sess, t0 + rep * 10 + 8, 1, ta, tb, [
                _c(ta[2], 1, "serve", 1),
                _c(tb[3], -1, "shank", 1),
            ]))
            rallies.append(_rally(sess, t0 + rep * 10 + 9, -1 if rep % 2 == 0 else 1, ta, tb, [
                _c(ta[3], 1, "serve", 1),
                _c(tb[0], -1, "receive", 1),
                _c(tb[1], -1, "set", 2),   # non-setter set
                _c(tb[2], -1, "attack", 3),
                _c(ta[3], 1, "dig", 1),
                _c(ta[0], 1, "dump", 2),   # setter 2T dump
            ]))
        # Include one legacy unattributed side=0 block contact per session to verify resilience.
        rallies.append(_rally(sess, t0 + 900.0, 1, ta, tb, [
            _c(ta[1], 1, "serve", 1),
            _c(tb[3], -1, "receive", 1),
            _c(tb[0], -1, "set", 2),
            _c(tb[1], -1, "attack", 3),
            _c(ta[0], 1, "block", 0),
            _c("CPU::[CPU]", 0, "block", 0),
        ], src="archive"))

    return rallies, ta, tb


def test_telescoping_parity_and_attack_payout_ordering() -> None:
    rallies, _, _ = _build_synthetic_corpus()
    p = pa.pack_rallies(rallies)

    epa_standalone, xfer_standalone = match_epa.compute_match_epa_packed(p, None, check_invariants=True)
    n_folds, r_folds, c_folds = match_epa._fold_eval_setup(p)
    v_a_1s, v_start = match_epa._compute_1step_markov_states(p, n_folds, r_folds, c_folds, None)
    # Reconstruct raw 1-step EPAs and verify bit-exact parity with standalone path.
    v_prev_1s = np.empty(p.n_c, dtype=np.float64)
    v_prev_1s[0] = v_start[c_folds[0]]
    v_prev_1s[1:] = v_a_1s[:-1]
    v_prev_1s[p.c_is_first] = v_start[c_folds[p.c_is_first]]
    raw_1s = v_a_1s - np.where(p.c_is_first | p.c_same_prev, v_prev_1s, 1.0 - v_prev_1s)
    epa_from_raw, xfer_from_raw = match_epa.compute_match_epa_packed(p, raw_1s, check_invariants=True)

    assert np.allclose(epa_standalone, epa_from_raw, atol=1e-12)
    assert np.allclose(xfer_standalone, xfer_from_raw, atol=1e-12)

    # Check attack outcome ladder ordering (non-terminal attacks must NOT collapse to one number).
    att_ci = np.flatnonzero(p.c_kind == p.kind_to_id["attack"])
    gr_ids = ag.classify_attack_grades_packed_ids(p, att_ci)
    mean_by_g = {
        g: float(epa_standalone[att_ci[gr_ids == ag._AG_ID[g]]].mean())
        for g in (
            "A_kill_unt", "A_kill_defl", "A_blk_tool_win",
            "A_dug_g1_oos", "A_dug_g3", "A_opp_ovp_loss",
            "A_stuff_blk", "A_err_dir",
        )
    }
    assert mean_by_g["A_kill_unt"] > mean_by_g["A_kill_defl"] > mean_by_g["A_dug_g1_oos"]
    assert mean_by_g["A_blk_tool_win"] > mean_by_g["A_dug_g1_oos"]
    assert mean_by_g["A_dug_g1_oos"] > mean_by_g["A_dug_g3"] > mean_by_g["A_stuff_blk"] > mean_by_g["A_err_dir"]
    # Opponent dig-winner (A_opp_ovp_loss) should not be penalized like a stuff block or error.
    assert mean_by_g["A_opp_ovp_loss"] > mean_by_g["A_stuff_blk"]
    assert abs(mean_by_g["A_opp_ovp_loss"] - mean_by_g["A_dug_g3"]) < 0.05

    # Deflected ace must positively credit the server (unlike legacy 1-step Markov ~0.00).
    srv_id = p.kind_to_id["serve"]
    shk_id = p.kind_to_id["shank"]
    dace_m = (p.c_kind == srv_id) & p.c_is_penult & (p.c_next_kind == shk_id) & (p.c_won == 1.0)
    assert dace_m.any()
    assert float(epa_standalone[dace_m].mean()) > 0.20


def test_whiff_open_drop_neutralization_and_match_recap_sum_parity() -> None:
    rallies, ta, tb = _build_synthetic_corpus()
    # Append one confirmed spiker whiff and one coord-verified 4.0m+ in-bounds open drop into s00.
    t_s00 = 1_700_000_950.0
    whiff_r = _rally(
        "s00", t_s00, -1, ta, tb,
        [
            _c(tb[1], -1, "serve", 1, p=[0.0, 2.5, -9.0], d=[0.0, 4.0, 15.0], t=0.0),
            _c(ta[3], 1, "receive", 1, p=[0.0, 1.2, 6.0], d=[0.0, 9.0, -4.0], t=1.0),
            _c(ta[0], 1, "set", 2, p=[0.0, 3.0, 1.5], d=[2.0, 5.0, 0.0], t=2.0),
        ],
        serr_tag=1,
        whiff_key=ta[1],
    )
    open_drop_r = _rally(
        "s00", t_s00 + 5.0, -1, ta, tb,
        [
            _c(tb[1], -1, "serve", 1, p=[0.0, 2.5, -9.0], d=[0.0, 4.0, 15.0], t=0.0),
            # High 4.0m+ pop (vy=9.0 from y=1.5 -> apex y_max = 1.5 + 81/22 = 5.18m >= 4.0m)
            _c(ta[3], 1, "receive", 1, p=[0.0, 1.5, 6.0], d=[0.0, 9.0, -2.0], t=1.0),
        ],
        drop_keys=(ta[2],),
    )
    rallies.extend([whiff_r, open_drop_r])
    p = pa.pack_rallies(rallies)
    # Set packed whiff/drop blame PID arrays directly (normally attached from vbr_snaps DB/inline).
    n_r = p.n_r
    p.r_serr_tag = np.zeros(n_r, dtype=np.int8)
    p.r_whiff_pid = np.full(n_r, -1, dtype=np.int32)
    p.r_drop_pid1 = np.full(n_r, -1, dtype=np.int32)
    p.r_drop_pid2 = np.full(n_r, -1, dtype=np.int32)
    p.r_serr_tag[n_r - 2] = 1
    p.r_whiff_pid[n_r - 2] = p.key_to_pid[ta[1]]
    p.r_drop_pid1[n_r - 1] = p.key_to_pid[ta[2]]

    epas_flat, r_xfer = match_epa.compute_match_epa_packed(p, None, check_invariants=True)

    whiff_set_ci = int(p.r_ends[n_r - 2] - 1)
    open_rcv_ci = int(p.r_ends[n_r - 1] - 1)
    # Neutralized setter and passer must receive strictly 0.00 Match EPA.
    assert epas_flat[whiff_set_ci] == 0.0
    assert epas_flat[open_rcv_ci] == 0.0
    # Transferred lost-point EPA onto culprit spiker / bail-out teammate must be strongly negative.
    assert r_xfer[n_r - 2] < -0.35
    assert r_xfer[n_r - 1] < -0.35

    # End-to-end Match Recap grade sheet + box breakdown must add up identically for every player.
    match_obj = SimpleNamespace(
        ts=t_s00 + 10.0,
        team_a=ta,
        team_b=tb,
        mode="4v4",
        kind="pub",
        winner="A",
        sets_a=2,
        sets_b=0,
    )
    mmr_idx = {k: i for i, k in enumerate(ta + tb)}
    names = {k: k.split("::", 1)[-1] for k in ta + tb}
    sheets = em.compute_match_grade_sheets(
        [match_obj], rallies, [], {}, mmr_idx, names,
        packed=p, epas_flat=epas_flat, r_epa_xfer=r_xfer,
    )
    assert "0" in sheets and len(sheets["0"]) == 8
    for row in sheets["0"]:
        ctx = row[21]
        assert isinstance(ctx, dict) and "ep" in ctx
        ep_vals = ctx["ep"][:7]
        assert round(sum(ep_vals), 2) == round(float(row[4]), 2)
    # Verify whiff error count landed on ta[1] ("1002") and open-drop blame landed on ta[2] ("1003").
    by_name = {row[0]: row[21] for row in sheets["0"]}
    assert by_name["1002"]["bx"][24] == 1
    assert by_name["1003"]["bx"][25] == 1


def test_empty_and_single_session_edge_cases() -> None:
    p_empty = pa.pack_rallies([])
    e0, x0 = match_epa.compute_match_epa_packed(p_empty, None, check_invariants=True)
    assert e0.size == 0 and x0.size == 0

    ta = ["SID::1", "SID::2", "SID::3", "SID::4"]
    tb = ["SID::5", "SID::6", "SID::7", "SID::8"]
    one_sess = [
        _rally("only", 100.0 + i, 1 if i % 2 == 0 else -1, ta, tb, [
            _c(ta[0], 1, "serve", 1),
            _c(tb[0], -1, "receive", 1),
            _c(tb[1], -1, "set", 2),
            _c(tb[2], -1, "attack", 3),
        ])
        for i in range(6)
    ]
    p_one = pa.pack_rallies(one_sess)
    e1, x1 = match_epa.compute_match_epa_packed(p_one, None, check_invariants=False)
    assert e1.size == p_one.n_c and x1.size == p_one.n_r
    assert np.all(np.isfinite(e1)) and np.all(np.isfinite(x1))


def test_cv_train_fold_leak_free_and_pbp_model_wiring() -> None:
    import fast_ml
    import pbp_model

    rallies, ta, tb = _build_synthetic_corpus()
    p = pa.pack_rallies(rallies)
    folds = fast_ml.group_kfold_splits(p.r_sess, n_splits=5)
    gkf_fold = np.empty(p.n_r, dtype=np.int32)
    for fi, (_, va_i) in enumerate(folds):
        gkf_fold[va_i] = fi
    c_gkf = gkf_fold[p.c_rally]
    tr_r_m = gkf_fold != 0
    tr_c_m = c_gkf != 0

    ctx = match_epa.prep_cv_context(p)
    n_k = len(p.kinds)
    c_flt = p.c_is_flt & (p.c_kind == p.kind_to_id.get("serve", -1))
    r_fw = np.zeros(p.n_r, dtype=np.float64)
    r_fw[p.r_lens > 0] = p.c_won[p.r_starts[p.r_lens > 0]]
    kc = fast_ml.prep_markov_kinds(c_gkf, p.c_kind, c_flt, p.c_pow, p.c_is_last, n_k)
    raw_tr = fast_ml.eval_markov_fold(
        c_gkf, p.c_kind, p.c_cap, c_flt, p.c_pow, p.c_is_last, p.c_won,
        p.c_is_first, p.c_same_prev, gkf_fold, r_fw, n_k, 0, tr_c_m, kind_cache=kc,
    )
    w_pid = np.linspace(-0.05, 0.05, p.n_pid)
    epa_tr_a = match_epa.score_match_epa_train_fold(p, ctx, tr_r_m, tr_c_m, raw_tr, w_pid)

    # Flip EVERY held-out validation rally's winner and verify training fold EPA changes by 0.000000.
    rallies_mut = [dict(r) for r in rallies]
    for ri in np.flatnonzero(~tr_r_m):
        rallies_mut[int(ri)]["winner_side"] = -rallies_mut[int(ri)]["winner_side"]
    p2 = pa.pack_rallies(rallies_mut)
    ctx2 = match_epa.prep_cv_context(p2)
    r_fw2 = np.zeros(p2.n_r, dtype=np.float64)
    r_fw2[p2.r_lens > 0] = p2.c_won[p2.r_starts[p2.r_lens > 0]]
    kc2 = fast_ml.prep_markov_kinds(c_gkf, p2.c_kind, c_flt, p2.c_pow, p2.c_is_last, n_k)
    raw_tr2 = fast_ml.eval_markov_fold(
        c_gkf, p2.c_kind, p2.c_cap, c_flt, p2.c_pow, p2.c_is_last, p2.c_won,
        p2.c_is_first, p2.c_same_prev, gkf_fold, r_fw2, n_k, 0, tr_c_m, kind_cache=kc2,
    )
    epa_tr_b = match_epa.score_match_epa_train_fold(p2, ctx2, tr_r_m, tr_c_m, raw_tr2, w_pid)
    assert np.allclose(epa_tr_a, epa_tr_b, atol=1e-12)

    # End-to-end pbp_model integration produces finite outcome-aware EPA & PBP Outcome EPA benchmark.
    names = {k: k.split("::", 1)[-1] for k in ta + tb}
    res = pbp_model.compute_pbp_and_rapm(
        rallies, {"player_box": {}, "weights": [], "bpm_r2": 0.0}, names, {}, packed=p, diagnostics=True,
    )
    assert np.all(np.isfinite(res["adj_epas_flat"]))
    assert any(row[0] == "PBP Outcome EPA" for row in res["cv_bench"])


def test_blocking_unpacked_and_packed_and_radar_true_hit() -> None:
    import player_radar as pr

    rallies, ta, tb = _build_synthetic_corpus()
    # Add block-cover-error wins (CovErr), own-side G3 soft blocks (OwnG3), and terminal tool errors (ToolErr).
    for si in range(10):
        sess = f"s{si:02d}"
        t0 = 1_700_000_000.0 + si * 3600.0 + 700.0
        for rep in range(3):
            # CovErr: blocker touches, opponent shanks cover, blocker's team wins
            rallies.append(_rally(sess, t0 + rep * 3.0, 1, ta, tb, [
                _c(ta[0], 1, "serve", 1), _c(tb[3], -1, "receive", 1), _c(tb[0], -1, "set", 2),
                _c(tb[1], -1, "attack", 3), _c(ta[1], 1, "block", 0), _c(tb[2], -1, "shank", 1),
            ], src="archive"))
            # OwnG3: blocker soft-blocks onto own side -> clean receive -> set -> attack win
            rallies.append(_rally(sess, t0 + rep * 3.0 + 1.0, 1, ta, tb, [
                _c(ta[0], 1, "serve", 1), _c(tb[3], -1, "receive", 1), _c(tb[0], -1, "set", 2),
                _c(tb[1], -1, "attack", 3), _c(ta[2], 1, "block", 0),
                _c(ta[3], 1, "dig", 1), _c(ta[0], 1, "set", 2), _c(ta[1], 1, "attack", 3),
            ], src="archive"))
            # ToolErr: blocker gets tooled out immediately (terminal loss)
            rallies.append(_rally(sess, t0 + rep * 3.0 + 2.0, -1, ta, tb, [
                _c(ta[0], 1, "serve", 1), _c(tb[3], -1, "receive", 1), _c(tb[0], -1, "set", 2),
                _c(tb[1], -1, "attack", 3), _c(ta[3], 1, "block", 0),
            ], src="archive"))

    p = pa.pack_rallies(rallies)
    epa_cal, _ = match_epa.compute_match_epa_packed(p, None, check_invariants=True)
    sess_fold = {s: idx % 5 for idx, s in enumerate(p.sess_names)}
    mmr_idx = {k: i for i, k in enumerate(ta + tb)}
    names = {k: k.split("::", 1)[-1] for k in ta + tb}
    r_cnt = {k: len(rallies) for k in ta + tb}
    from collections import Counter
    blk_packed = em._compute_blockers_packed(
        rallies, p, sess_fold, mmr_idx, names, {}, Counter(r_cnt), names, epa_cal,
    )
    by_nm = {row[0]: row for row in blk_packed["blockers"]}
    # ta[1] ("1002", CovErr) > ta[2] ("1003", OwnG3) > ta[3] ("1004", ToolErr) on Blk-Eff raw (row[10])
    assert by_nm["1002"][10] > by_nm["1003"][10] > by_nm["1004"][10]

    # Unpacked path must run cleanly without NameError on `p`.
    oof_lists = [part.tolist() for part in np.split(epa_cal, p.r_ends[:-1])]
    blk_unpacked = em._compute_blockers_unpacked(
        rallies, sess_fold, oof_lists, mmr_idx, names, {}, Counter(r_cnt), names,
    )
    assert blk_unpacked["meta"]["blk_events_human"] == blk_packed["meta"]["blk_events_human"]

    # Radar Spiking True Hit % must count deflected kills & block-tool wins (not just untouched kills).
    # Build 1 match in s00 with 1 untouched kill, 1 deflected kill, 1 block-tool win, 1 stuff-blocked error for ta[1].
    rad_rallies = [
        # Untouched kill
        _rally("r0", 100.0, 1, ta, tb, [_c(tb[0], -1, "serve", 1), _c(ta[3], 1, "receive", 1), _c(ta[0], 1, "set", 2), _c(ta[1], 1, "attack", 3)]),
        # Deflected kill (opponent shanks and loses)
        _rally("r0", 105.0, 1, ta, tb, [_c(tb[0], -1, "serve", 1), _c(ta[3], 1, "receive", 1), _c(ta[0], 1, "set", 2), _c(ta[1], 1, "attack", 3), _c(tb[3], -1, "shank", 1)]),
        # Block-tool win (opponent blocks out and loses)
        _rally("r0", 110.0, 1, ta, tb, [_c(tb[0], -1, "serve", 1), _c(ta[3], 1, "receive", 1), _c(ta[0], 1, "set", 2), _c(ta[1], 1, "attack", 3), _c(tb[1], -1, "block", 0)]),
        # Stuff-blocked error (opponent blocks and wins)
        _rally("r0", 115.0, -1, ta, tb, [_c(tb[0], -1, "serve", 1), _c(ta[3], 1, "receive", 1), _c(ta[0], 1, "set", 2), _c(ta[1], 1, "attack", 3), _c(tb[1], -1, "block", 0)]),
        # Clean dug rally (neither kill nor error)
        _rally("r0", 120.0, -1, ta, tb, [_c(tb[0], -1, "serve", 1), _c(ta[3], 1, "receive", 1), _c(ta[0], 1, "set", 2), _c(ta[1], 1, "attack", 3), _c(tb[3], -1, "dig", 1), _c(tb[0], -1, "set", 2), _c(tb[1], -1, "attack", 3)]),
    ]
    pr_p = pa.pack_rallies(rad_rallies)
    rc = np.zeros(pr_p.n_c, dtype=np.int8)
    rd = np.zeros(pr_p.n_c, dtype=np.float64)
    att_m = (pr_p.c_kind == pr_p.kind_to_id["attack"]) & (pr_p.c_pid == pr_p.key_to_pid[ta[1]])
    rc[att_m] = 3
    m_obj = SimpleNamespace(ts=125.0)
    mg = {"0": [[names[k], mmr_idx[k], 0 if k in ta else 1, 5] for k in ta + tb]}
    rads = pr.compute_player_radars_adv(len(ta + tb), [m_obj], mg, pr_p, {0: 0}, mmr_idx, rc, rd, {})
    # 3 kills (1 unt + 1 defl + 1 tool) - 1 stuff err over 5 swings = +40.0% (old buggy code gave 0.0%!)
    spk_stats = rads[mmr_idx[ta[1]]]["all"][3][0]
    assert spk_stats[2] == 40.0
