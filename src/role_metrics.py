"""Compute Spiker, Setter (S-Eff, S-VPM), and Libero (L-Eff, L-VPM, SR-Eff, Dig-Eff)
role metrics using 5-fold session-grouped out-of-fold DataVolley pass-grade,
set-delivery, and standard non-terminal Markov models.
"""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import math
import time
from typing import Any

import numpy as np

import attack_grade as ag
import libero_metrics as lm
import archetype_metrics as am
import role_fast
import role_accum
import role_trends as rt
import pbp_arrays as pa
import setter_model as sm

CPU_KEY = "CPU::[CPU]"
N_FOLDS = 5

PRIOR_M_KIND = 5.0
PRIOR_M_TOUCH = 20.0
PRIOR_M_STATE = 40.0

GRADE_PRIOR_M = 15.0
CTX_PRIOR_M = 15.0
ROLE_EFF_SHRINK = 40.0
SUBSKILL_SHRINK = 25.0
ROLE_VPM_SHRINK = 150.0
SETTER_MIN_SESS_SETS = 4
SETTER_MIN_TEAM_SET_SHARE = 0.40
SPIKER_MIN_SESS_ATT = 4
SPIKER_MIN_TEAM_ATT_SHARE = 0.20
SPK_QUAL_MIN_RALLIES = 750
SPK_QUAL_MIN_ATT = 200
SET_QUAL_MIN_RALLIES = 600
SET_QUAL_MIN_ACT = 300
SECOND_TOUCH_SHRINK = 25.0
SECOND_TOUCH_MIN_N = 10
RECENT_WINDOW_DAYS = 7
INVARIANT_MIN_RALLIES = 1000

HARD_DIG_INCOMING = {"attack", "tip", "dump", "block"}
ATTACK_KINDS = {"attack", "tip", "dump"}
SPIKER_KINDS = {"attack", "tip"}
SETTER_OFFENSE_KINDS = {"dump", "attack", "tip"}
FAILED_RETURN_KINDS = {"bump", "carom", "dig", "shank", "receive", "block"}


def _is_human(key: str | None) -> bool:
    return bool(key) and not key.startswith("CPU::")


def _short_id(key: str) -> str:
    return "…" + key.split("::", 1)[1][-4:] if key.startswith("SID::") else "unlinked"


def _clean_num(val: float | None, ndigits: int = 3) -> float | None:
    if val is None:
        return None
    f = float(val)
    if not math.isfinite(f):
        raise ValueError(f"Non-finite numeric value detected: {val}")
    return round(f, ndigits)


def _cap_touch(kind: str, touch_no: int) -> int:
    if kind == "block":
        return 0
    if kind == "serve":
        return 1
    return min(max(int(touch_no), 1), 3)


def fit_power_cuts(rallies: list[dict[str, Any]], nonterm_only: bool = True) -> dict[str, tuple[float, float] | None]:
    kind_powers: dict[str, list[float]] = defaultdict(list)
    for r in rallies:
        cs = r["contacts"]
        last_idx = len(cs) - 1
        for i, c in enumerate(cs):
            if nonterm_only and i == last_idx:
                continue
            if c["kind"] == "serve" and c.get("is_float"):
                continue
            kind_powers[c["kind"]].append(float(c.get("power", 0.0)))
    cuts: dict[str, tuple[float, float] | None] = {}
    for k, vals in kind_powers.items():
        if len(vals) < 30:
            cuts[k] = None
            continue
        vals.sort()
        n = len(vals)
        cuts[k] = (vals[n // 3], vals[(2 * n) // 3])
    return cuts


def power_bin(contact: dict[str, Any], cuts: dict[str, tuple[float, float] | None]) -> str:
    kind = contact["kind"]
    if kind == "serve" and contact.get("is_float"):
        return "float"
    q = cuts.get(kind)
    if q is None:
        return "all"
    q33, q67 = q
    p = float(contact.get("power", 0.0))
    if q33 == q67:
        return "base" if p <= q33 else "high"
    if p <= q33:
        return "low"
    if p <= q67:
        return "mid"
    return "high"


def fit_std_markov_oof(rallies: list[dict[str, Any]], sess_fold: dict[str, int]) -> list[list[float]]:
    """5-fold session-grouped OOF standard non-terminal Markov contact EPA."""
    out_epas: list[list[float]] = [[] for _ in rallies]
    for fold in range(N_FOLDS):
        tr = [r for r in rallies if sess_fold[r["session"]] != fold]
        if not tr:
            tr = rallies
        cuts = fit_power_cuts(tr, nonterm_only=True)
        c_kind: dict[str, list[int]] = defaultdict(lambda: [0, 0])
        c_kt: dict[tuple[str, int], list[int]] = defaultdict(lambda: [0, 0])
        c_state: dict[tuple[str, int, str], list[int]] = defaultdict(lambda: [0, 0])
        start_w = sum(1 for r in tr if r["contacts"] and r["contacts"][0]["side"] == r["winner_side"])
        v_start = start_w / max(1, len(tr))
        for r in tr:
            cs = r["contacts"]
            w = r["winner_side"]
            for i in range(len(cs) - 1):
                c = cs[i]
                won = 1 if c["side"] == w else 0
                k = c["kind"]
                t = _cap_touch(k, c["touch_no"])
                pb = power_bin(c, cuts)
                c_kind[k][0] += won; c_kind[k][1] += 1
                c_kt[(k, t)][0] += won; c_kt[(k, t)][1] += 1
                c_state[(k, t, pb)][0] += won; c_state[(k, t, pb)][1] += 1

        vk_map = {k: (kw + PRIOR_M_KIND * 0.5) / (kn + PRIOR_M_KIND) for k, (kw, kn) in c_kind.items()}
        vkt_map = {(k, t): (ktw + PRIOR_M_TOUCH * vk_map[k]) / (ktn + PRIOR_M_TOUCH) for (k, t), (ktw, ktn) in c_kt.items()}
        state_v = {(k, t, pb): (sw + PRIOR_M_STATE * vkt_map[(k, t)]) / (sn + PRIOR_M_STATE) for (k, t, pb), (sw, sn) in c_state.items()}

        def lookup_v(c: dict[str, Any]) -> float:
            k = c["kind"]
            t = _cap_touch(k, c["touch_no"])
            pb = power_bin(c, cuts)
            v = state_v.get((k, t, pb))
            if v is not None:
                return v
            vkt = vkt_map.get((k, t))
            if vkt is None:
                vk = vk_map.get(k, (PRIOR_M_KIND * 0.5) / PRIOR_M_KIND)
                vkt = (PRIOR_M_TOUCH * vk) / PRIOR_M_TOUCH
            return (PRIOR_M_STATE * vkt) / PRIOR_M_STATE

        for r_idx, r in enumerate(rallies):
            if sess_fold[r["session"]] != fold:
                continue
            cs = r["contacts"]
            w = r["winner_side"]
            last_idx = len(cs) - 1
            v_prev = v_start
            prev_side = cs[0]["side"]
            epas: list[float] = []
            for i, c in enumerate(cs):
                s = c["side"]
                vb = v_prev if s == prev_side else (1.0 - v_prev)
                va = (1.0 if s == w else 0.0) if i == last_idx else lookup_v(c)
                epas.append(va - vb)
                v_prev = va
                prev_side = s
            out_epas[r_idx] = epas
    return out_epas


def pass_grade_dv(cs: list[dict[str, Any]], i: int, winner_side: int, z_pos_sgn: int | None = None) -> str:
    """DataVolley-style 1st-contact pass grade with spatial guard on opponent blocks."""
    return ag._pass_grade_from_contacts(cs, i, winner_side, z_pos_sgn=z_pos_sgn)


def setter_grade(cs: list[dict[str, Any]], i: int, winner_side: int, reason: str = "") -> str:
    """Setter action outcome grade splitting tight opponent-blocked sets and clear set faults."""
    L = len(cs)
    c = cs[i]
    side = c["side"]
    if c["kind"] in SETTER_OFFENSE_KINDS:
        if i == L - 1:
            return "D_win" if side == winner_side else "D_err"
        if i + 1 == L - 1 and cs[i + 1]["side"] != side:
            nxt = cs[i + 1]
            if side == winner_side and nxt["kind"] in FAILED_RETURN_KINDS:
                return "D_win"
            if side != winner_side and nxt["kind"] == "block":
                return "D_err"
        return "D_alive"
    if i == L - 1:
        if side == winner_side:
            return "S_win"
        return "S_err_fault" if reason in pa.SET_FAULT_REASONS else "S_err"
    n1 = cs[i + 1]
    if n1["side"] != side:
        if n1["kind"] == "block":
            return "S_blk_stuff" if (i + 1 == L - 1 and side != winner_side) else "S_blk_alive"
        return "S_overpass"
    nk = n1["kind"]
    if nk in ("attack", "dump"):
        return "S_att"
    if nk == "tip":
        return "S_tip"
    if nk == "set":
        return "S_reset"
    return "S_oos"


def is_libero_contact(cs: list[dict[str, Any]], i: int) -> bool:
    return i > 0 and cs[i - 1]["side"] != cs[i]["side"] and cs[i]["kind"] != "block"


def _collect_human_keys(rallies: list[dict[str, Any]], box_matches: list[dict[str, Any]] | None = None) -> set[str]:
    h = {k for r in rallies for k in r["team_pos"] + r["team_neg"] if k and not k.startswith("CPU::")}
    h.update(c["key"] for r in rallies for c in r["contacts"] if c.get("key") and not c["key"].startswith("CPU::"))
    if box_matches:
        h.update(pl["key"] for m in box_matches for pl in m["players"] if pl["key"] and not pl["key"].startswith("CPU::"))
    return h


def _find_designated_role_sessions(
    rallies: list[dict[str, Any]],
    human_keys: set[str],
) -> tuple[set[tuple[str, str]], set[tuple[str, str]], list[tuple[str, ...]]]:
    """Identify designated setters, spikers, and cached per-rally human rosters in one pass."""
    p_sets: dict[tuple[str, str], int] = {}
    tm_sets: dict[tuple[str, str], int] = {}
    att_events: list[tuple[str, str, list[str]]] = []
    rally_humans: list[tuple[str, ...]] = []

    for r in rallies:
        sess = r["session"]
        tp_h, tn_h, seen_p, seen_n = [], [], set(), set()
        for k in r["team_pos"]:
            if k in human_keys and k not in seen_p:
                seen_p.add(k); tp_h.append(k)
        both_h = list(tp_h)
        for k in r["team_neg"]:
            if k in human_keys and k not in seen_n:
                seen_n.add(k); tn_h.append(k)
                if k not in seen_p:
                    both_h.append(k)
        rally_humans.append(tuple(both_h))
        for c in r["contacts"]:
            k = c.get("key")
            if k not in human_keys:
                continue
            kind = c["kind"]
            if c["touch_no"] == 2 and kind == "set":
                p_sets[(sess, k)] = p_sets.get((sess, k), 0) + 1
                team = tp_h if k in seen_p else (tn_h if k in seen_n else [k])
                for tm in team:
                    tm_sets[(sess, tm)] = tm_sets.get((sess, tm), 0) + 1
            elif kind in SPIKER_KINDS:
                att_events.append((sess, k, tp_h if k in seen_p else (tn_h if k in seen_n else [k])))

    desig_setters = {(s, k) for (s, k), n in p_sets.items() if n >= SETTER_MIN_SESS_SETS and (n / max(1, tm_sets.get((s, k), 0))) >= SETTER_MIN_TEAM_SET_SHARE}
    p_att, tm_att = {}, {}
    for sess, k, team in att_events:
        if (sess, k) not in desig_setters:
            p_att[(sess, k)] = p_att.get((sess, k), 0) + 1
            for tm in team:
                tm_att[(sess, tm)] = tm_att.get((sess, tm), 0) + 1
    desig_spikers = {(s, k) for (s, k), a in p_att.items() if a >= SPIKER_MIN_SESS_ATT and (a / max(1, tm_att.get((s, k), 0))) >= SPIKER_MIN_TEAM_ATT_SHARE}
    return desig_setters, desig_spikers, rally_humans


def is_setter_contact(c: dict[str, Any], session: str, desig_setters: set[tuple[str, str]]) -> bool:
    return c["touch_no"] == 2 and (c["kind"] == "set" or c["kind"] in SETTER_OFFENSE_KINDS) and (session, c.get("key")) in desig_setters


def _find_designated_setter_sessions(rallies: list[dict[str, Any]]) -> set[tuple[str, str]]:
    """Identify (session, player) pairs who led setting for their team in that session."""
    return _find_designated_role_sessions(rallies, _collect_human_keys(rallies))[0]


def _find_designated_spiker_sessions(rallies: list[dict[str, Any]], desig_setters: set[tuple[str, str]]) -> set[tuple[str, str]]:
    """Identify (session, player) non-setter sessions where player took >=4 and >=20% team attacks."""
    return _find_designated_role_sessions(rallies, _collect_human_keys(rallies))[1]


def fit_spiker_baseline(
    tr: list[dict[str, Any]],
    tr_epas: list[list[float]],
    desig_spikers: set[tuple[str, str]],
) -> Any:
    """Human-only contextual attack EPA baseline by (touch_no, same_side, prev_kind)."""
    r_by_fold = [list(enumerate(tr))] + [[] for _ in range(N_FOLDS - 1)]
    stats = _build_fold_stats(tr_epas, r_by_fold, set(), desig_spikers)
    return _fit_fold_from_stats(stats, 0, False, False)[5]


def fit_role_fold(
    tr: list[dict[str, Any]],
    fold: int,
    check_invariants: bool,
    desig_setters: set[tuple[str, str]],
) -> tuple[dict[str, tuple[float, float] | None], dict[str, float], dict[str, float], Any, Any]:
    r_by_fold = [list(enumerate(tr))] + [[] for _ in range(N_FOLDS - 1)]
    stats = _build_fold_stats([], r_by_fold, desig_setters, set())
    return _fit_fold_from_stats(stats, fold, check_invariants, False)[:5]


def _bin_sorted_powers(p_list: list[float], kind: str, is_flt: bool, cuts: dict[str, tuple[float, float] | None]) -> list[tuple[str, int]]:
    n = len(p_list)
    if not n:
        return []
    if kind == "serve" and is_flt:
        return [("float", n)]
    q = cuts.get(kind)
    if q is None:
        return [("all", n)]
    q33, q67 = q
    i1 = bisect_right(p_list, q33)
    if q33 == q67:
        return [x for x in (("base", i1), ("high", n - i1)) if x[1]]
    i2 = bisect_right(p_list, q67)
    return [x for x in (("low", i1), ("mid", i2 - i1), ("high", n - i2)) if x[1]]


def _sum_fold_pairs(dicts: list[dict[Any, list[Any]]], is_float: bool = False) -> dict[Any, list[Any]]:
    tot: dict[Any, list[Any]] = defaultdict(lambda: [0.0, 0] if is_float else [0, 0])
    for d in dicts:
        for k, (v0, v1) in d.items():
            t = tot[k]
            t[0] += v0; t[1] += v1
    return tot


def _group_role_by_sess(pairs: set[tuple[str, str]]) -> dict[str, set[str]]:
    by_s: dict[str, set[str]] = defaultdict(set)
    for sess, pk in pairs:
        by_s[sess].add(pk)
    return dict(by_s)


def _build_fold_stats(
    oof_std_epas: list[list[float]], r_by_fold: list[list[tuple[int, dict[str, Any]]]],
    desig_setters: set[tuple[str, str]], desig_spikers: set[tuple[str, str]],
    human_keys: set[str] | None = None,
    desig_set_by_sess: dict[str, set[str]] | None = None,
    desig_spk_by_sess: dict[str, set[str]] | None = None,
) -> dict[str, Any]:
    """Accumulate per-fold sufficient statistics in a single pass over rallies."""
    if human_keys is None:
        human_keys = _collect_human_keys([r for grp in r_by_fold for _, r in grp])
    if desig_set_by_sess is None:
        desig_set_by_sess = _group_role_by_sess(desig_setters)
    if desig_spk_by_sess is None:
        desig_spk_by_sess = _group_role_by_sess(desig_spikers)
    empty_s: set[str] = set()
    pow_f = [defaultdict(list) for _ in range(N_FOLDS)]
    pg_f = [defaultdict(lambda: [0, 0]) for _ in range(N_FOLDS)]
    set_nt_f = [[0, 0] for _ in range(N_FOLDS)]
    sg_f = [defaultdict(lambda: [0, 0]) for _ in range(N_FOLDS)]
    lib_pows = [defaultdict(list) for _ in range(N_FOLDS)]
    set_pows = [defaultdict(list) for _ in range(N_FOLDS)]
    spk_all_f = [[0.0, 0] for _ in range(N_FOLDS)]
    spk_t_f = [defaultdict(lambda: [0.0, 0]) for _ in range(N_FOLDS)]
    spk_ctx_f = [defaultdict(lambda: [0.0, 0]) for _ in range(N_FOLDS)]

    for fold in range(N_FOLDS):
        pf, pgf, sntf, sgf = pow_f[fold], pg_f[fold], set_nt_f[fold], sg_f[fold]
        lpf, spf, saf, stf, scf = lib_pows[fold], set_pows[fold], spk_all_f[fold], spk_t_f[fold], spk_ctx_f[fold]
        for r_idx, r in r_by_fold[fold]:
            sess, cs, w = r["session"], r["contacts"], r["winner_side"]
            L = len(cs)
            epas = oof_std_epas[r_idx] if oof_std_epas else None
            sess_set = desig_set_by_sess.get(sess, empty_s)
            sess_spk = desig_spk_by_sess.get(sess, empty_s)
            for i, c in enumerate(cs):
                kind, is_flt = c["kind"], bool(c.get("is_float"))
                if not (kind == "serve" and is_flt):
                    pf[kind].append(float(c.get("power", 0.0)))
                side, k = c["side"], c.get("key")
                won, hum = (1 if side == w else 0), (k in human_keys)
                if i > 0 and side != cs[i - 1]["side"] and kind != "block":
                    g = pass_grade_dv(cs, i, w, z_pos_sgn=r.get("_z_pos_sgn"))
                    if not (g == "G_overpass_nt" and i == L - 1):
                        pgf[g][0] += won; pgf[g][1] += 1
                    if i + 1 < L and cs[i + 1]["side"] == side and cs[i + 1]["kind"] == "set" and i + 2 < L:
                        sntf[0] += won; sntf[1] += 1
                    if hum and k not in sess_set:
                        pc = cs[i - 1]
                        lpf[(g, pc["kind"], bool(pc.get("is_float")))].append(float(pc.get("power", 0.0)))
                if c["touch_no"] == 2 and (kind == "set" or kind in SETTER_OFFENSE_KINDS) and k in sess_set:
                    sg = setter_grade(cs, i, w, r.get("reason", ""))
                    sgf[sg][0] += won; sgf[sg][1] += 1
                    pc = cs[i - 1] if i > 0 else None
                    same, pk_k, p_flt, p_pw = (pc["side"] == side, pc["kind"], bool(pc.get("is_float")), float(pc.get("power", 0.0))) if pc else (False, "none", False, 0.0)
                    spf[(sg, same, pk_k, p_flt)].append(p_pw)
                if epas is not None and hum and kind in SPIKER_KINDS and k in sess_spk:
                    t = _cap_touch(kind, c["touch_no"])
                    same, pk = (cs[i - 1]["side"] == side, cs[i - 1]["kind"]) if i > 0 else (False, "none")
                    e = float(epas[i])
                    saf[0] += e; saf[1] += 1; stf[t][0] += e; stf[t][1] += 1
                    scf[(t, same, pk)][0] += e; scf[(t, same, pk)][1] += 1
        for lst in lpf.values():
            lst.sort()
        for lst in spf.values():
            lst.sort()

    return {
        "pow_f": pow_f, "pg_f": pg_f, "set_nt_f": set_nt_f, "sg_f": sg_f,
        "lib_pows": lib_pows, "set_pows": set_pows, "spk_all_f": spk_all_f, "spk_t_f": spk_t_f, "spk_ctx_f": spk_ctx_f,
        "tot_pg": _sum_fold_pairs(pg_f), "tot_set_nt": [sum(x[0] for x in set_nt_f), sum(x[1] for x in set_nt_f)],
        "tot_sg": _sum_fold_pairs(sg_f), "tot_spk_all": [sum(x[0] for x in spk_all_f), sum(x[1] for x in spk_all_f)],
        "tot_spk_t": _sum_fold_pairs(spk_t_f, True), "tot_spk_ctx": _sum_fold_pairs(spk_ctx_f, True),
    }


def _fit_fold_from_stats(stats: dict[str, Any], fold: int, check_invariants: bool, has_tr: bool, return_tables: bool = False) -> tuple[Any, ...]:
    sub_f = fold if has_tr else -1
    pow_arrays: dict[str, list[np.ndarray]] = defaultdict(list)
    for f in range(N_FOLDS):
        if f != sub_f:
            for k, vals in stats["pow_f"][f].items():
                if len(vals):
                    pow_arrays[k].append(np.asarray(vals, dtype=np.float64))
    cuts: dict[str, tuple[float, float] | None] = {}
    for k, parts in pow_arrays.items():
        arr = np.concatenate(parts) if len(parts) > 1 else parts[0]
        n = len(arr)
        if n < 30:
            cuts[k] = None
        else:
            part = np.partition(arr, (n // 3, (2 * n) // 3))
            cuts[k] = (float(part[n // 3]), float(part[(2 * n) // 3]))

    pg_f = stats["pg_f"][sub_f] if sub_f >= 0 else {}
    sg_f = stats["sg_f"][sub_f] if sub_f >= 0 else {}
    snt_w = stats["tot_set_nt"][0] - (stats["set_nt_f"][sub_f][0] if sub_f >= 0 else 0)
    snt_n = stats["tot_set_nt"][1] - (stats["set_nt_f"][sub_f][1] if sub_f >= 0 else 0)
    v_set_nt = snt_w / max(1, snt_n)
    v_pg_map = {"G0_err": 0.0, "G2_set_neutral": v_set_nt, "G2_blk_neutral": v_set_nt}
    for g in ("G3_insys_att", "G2_insys_tip", "G1_oos", "G1_carom_alive", "G_overpass_nt"):
        tw, tn = stats["tot_pg"].get(g, (0, 0))
        fw, fn = pg_f.get(g, (0, 0))
        v_pg_map[g] = ((tw - fw) + GRADE_PRIOR_M * 0.5) / ((tn - fn) + GRADE_PRIOR_M)

    v_sg_map = dict(sm.FIXED_SG)
    for sg in ("S_att", "S_tip", "S_reset", "S_oos", "S_overpass", "S_blk_alive", "D_alive"):
        tw, tn = stats["tot_sg"].get(sg, (0, 0))
        fw, fn = sg_f.get(sg, (0, 0))
        v_sg_map[sg] = ((tw - fw) + GRADE_PRIOR_M * 0.5) / ((tn - fn) + GRADE_PRIOR_M)

    if check_invariants:
        assert v_pg_map["G3_insys_att"] > v_pg_map["G2_insys_tip"] > v_pg_map["G1_oos"] > v_pg_map["G0_err"] == 0.0, f"Fold {fold} Libero grade failed: {v_pg_map}"
        assert v_pg_map["G3_insys_att"] > v_pg_map["G_overpass_nt"] > v_pg_map["G1_oos"], f"Fold {fold} Libero overpass grade failed: {v_pg_map}"
        assert v_sg_map["D_win"] == 1.0 > v_sg_map["S_att"] > v_sg_map["S_tip"] > v_sg_map["S_oos"] > v_sg_map["S_err"] > v_sg_map["S_err_fault"] == 0.0, f"Fold {fold} Setter grade failed: {v_sg_map}"

    lib_h_all, lib_h_k, lib_h_kp = [0.0, 0], defaultdict(lambda: [0.0, 0]), defaultdict(lambda: [0.0, 0])
    set_h_all, set_h_k, set_h_kp = [0.0, 0], defaultdict(lambda: [0.0, 0]), defaultdict(lambda: [0.0, 0])
    for f in range(N_FOLDS):
        if f == sub_f:
            continue
        for (g, pk_k, is_flt), p_list in stats["lib_pows"][f].items():
            vg = v_pg_map[g]
            for pb, cnt in _bin_sorted_powers(p_list, pk_k, is_flt, cuts):
                sv = vg * cnt
                lib_h_all[0] += sv; lib_h_all[1] += cnt
                lib_h_k[pk_k][0] += sv; lib_h_k[pk_k][1] += cnt
                lib_h_kp[(pk_k, pb)][0] += sv; lib_h_kp[(pk_k, pb)][1] += cnt
        for (sg, same, pk_k, is_flt), p_list in stats["set_pows"][f].items():
            vsg = v_sg_map[sg]
            for pb, cnt in _bin_sorted_powers(p_list, pk_k, is_flt, cuts):
                sv = vsg * cnt
                set_h_all[0] += sv; set_h_all[1] += cnt
                set_h_k[(same, pk_k)][0] += sv; set_h_k[(same, pk_k)][1] += cnt
                set_h_kp[(same, pk_k, pb)][0] += sv; set_h_kp[(same, pk_k, pb)][1] += cnt

    g_lib_h = lib_h_all[0] / max(1, lib_h_all[1])
    g_set_h = set_h_all[0] / max(1, set_h_all[1])
    if check_invariants:
        resid = sum(s - n * (s / n) for s, n in lib_h_kp.values()) / max(1, lib_h_all[1])
        assert abs(resid) < 1e-10, f"In-sample Libero mean residual != 0: {resid}"

    lib_pk_map = {k: (sk + CTX_PRIOR_M * g_lib_h) / (nk + CTX_PRIOR_M) for k, (sk, nk) in lib_h_k.items()}
    lib_kp_map = {(k, pb): (sc + CTX_PRIOR_M * lib_pk_map[k]) / (nc + CTX_PRIOR_M) for (k, pb), (sc, nc) in lib_h_kp.items()}
    set_pk_map = {(same, k): (sk + CTX_PRIOR_M * g_set_h) / (nk + CTX_PRIOR_M) for (same, k), (sk, nk) in set_h_k.items()}
    set_kp_map = {(same, k, pb): (sc + CTX_PRIOR_M * set_pk_map[(same, k)]) / (nc + CTX_PRIOR_M) for (same, k, pb), (sc, nc) in set_h_kp.items()}

    def e_lib(pc: dict[str, Any]) -> float:
        k = pc["kind"]
        v = lib_kp_map.get((k, power_bin(pc, cuts)))
        return v if v is not None else lib_pk_map.get(k, g_lib_h)

    def e_set(cs: list[dict[str, Any]], i: int) -> float:
        same, k, pb = (cs[i - 1]["side"] == cs[i]["side"], cs[i - 1]["kind"], power_bin(cs[i - 1], cuts)) if i > 0 else (False, "none", "all")
        v = set_kp_map.get((same, k, pb))
        return v if v is not None else set_pk_map.get((same, k), g_set_h)

    sa_f = stats["spk_all_f"][sub_f] if sub_f >= 0 else (0.0, 0)
    g_spk = (stats["tot_spk_all"][0] - sa_f[0]) / max(1, stats["tot_spk_all"][1] - sa_f[1])
    st_f = stats["spk_t_f"][sub_f] if sub_f >= 0 else {}
    sc_f = stats["spk_ctx_f"][sub_f] if sub_f >= 0 else {}
    t_map = {t: ((stats["tot_spk_t"][t][0] - st_f.get(t, (0.0, 0))[0]) + CTX_PRIOR_M * g_spk) / ((stats["tot_spk_t"][t][1] - st_f.get(t, (0.0, 0))[1]) + CTX_PRIOR_M) for t in stats["tot_spk_t"]}
    ctx_map = {ctx: ((stats["tot_spk_ctx"][ctx][0] - sc_f.get(ctx, (0.0, 0))[0]) + CTX_PRIOR_M * t_map[ctx[0]]) / ((stats["tot_spk_ctx"][ctx][1] - sc_f.get(ctx, (0.0, 0))[1]) + CTX_PRIOR_M) for ctx in stats["tot_spk_ctx"]}

    def e_spk(cs: list[dict[str, Any]], i: int) -> float:
        c = cs[i]
        t = _cap_touch(c["kind"], c["touch_no"])
        same, pk = (cs[i - 1]["side"] == c["side"], cs[i - 1]["kind"]) if i > 0 else (False, "none")
        v = ctx_map.get((t, same, pk))
        return v if v is not None else t_map.get(t, g_spk)

    if return_tables:
        tables = {
            "cuts": cuts, "v_pg_map": v_pg_map, "v_sg_map": v_sg_map,
            "lib_h": g_lib_h, "lib_pk": lib_pk_map, "lib_kp": lib_kp_map,
            "set_h": g_set_h, "set_pk": set_pk_map, "set_kp": set_kp_map,
            "spk_h": g_spk, "spk_t": t_map, "spk_ctx": ctx_map,
        }
        return cuts, v_pg_map, v_sg_map, e_lib, e_set, e_spk, tables
    return cuts, v_pg_map, v_sg_map, e_lib, e_set, e_spk


def _sh_corr_arrays(a: np.ndarray, b: np.ndarray) -> tuple[float, float, int] | None:
    if len(a) < 3 or np.std(a) < 1e-12 or np.std(b) < 1e-12:
        return None
    r = float(np.corrcoef(a, b)[0, 1])
    sb = 2.0 * r / (1.0 + r) if r > -1.0 else 0.0
    return round(r, 3), round(sb, 3), int(len(a))


def _sh_corr_slot(sh_map: dict[str, list[Any]], es_i: int, ec_i: int, os_i: int, oc_i: int, min_each: int = 15) -> tuple[float, float, int] | None:
    ks = [k for k, st in sh_map.items() if st[ec_i] >= min_each and st[oc_i] >= min_each]
    if len(ks) < 3:
        return None
    return _sh_corr_arrays(np.array([sh_map[k][es_i] / sh_map[k][ec_i] for k in ks], dtype=np.float64), np.array([sh_map[k][os_i] / sh_map[k][oc_i] for k in ks], dtype=np.float64))


def split_half_corr(evs: list[tuple[int, str, float]], min_each: int = 15) -> tuple[float, float, int] | None:
    es, en, os_d, on = defaultdict(float), Counter(), defaultdict(float), Counter()
    for r_idx, key, val in evs:
        if r_idx % 2 == 0:
            es[key] += val; en[key] += 1
        else:
            os_d[key] += val; on[key] += 1
    ks = [k for k in en if en[k] >= min_each and on[k] >= min_each]
    if len(ks) < 3:
        return None
    return _sh_corr_arrays(np.array([es[k] / en[k] for k in ks], dtype=np.float64), np.array([os_d[k] / on[k] for k in ks], dtype=np.float64))


def _corr_pair(xs: list[float], ys: list[float]) -> float | None:
    res = _sh_corr_arrays(np.array(xs, dtype=np.float64), np.array(ys, dtype=np.float64))
    return res[0] if res is not None else None


def compute_role_metrics(
    rallies: list[dict[str, Any]],
    box_matches: list[dict[str, Any]],
    pbp_rows: list[dict[str, Any]],
    mmr_key_to_idx: dict[str, int],
    display_names: dict[str, str],
    oof_std_epas: list[list[float]] | None = None,
    packed=None,
    std_epas_flat: np.ndarray | None = None, blk_epas_flat: np.ndarray | None = None,
    diagnostics: bool = True,
    cached_diag: dict[str, Any] | None = None,
    warm_weights: dict[str, Any] | None = None,
    weights_out: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Compute Spiker, Setter, and Libero out-of-fold ratings and telemetry."""
    t_rm0 = time.perf_counter()
    n_r_total = packed.n_r if packed is not None else len(rallies)
    check_invariants = n_r_total >= INVARIANT_MIN_RALLIES
    vpm_map = {r["key"]: r for r in pbp_rows}
    rec_cutoff = ((float(packed.r_ts.max()) if (packed is not None and packed.n_r) else max(r["ts"] for r in rallies)) - RECENT_WINDOW_DAYS * 86400.0) if (rallies or (packed is not None and packed.n_r)) else 0.0
    t14_cut, t14_start, t14_end = rt.window_bounds(rallies, packed)
    spk_t14: dict[str, list[int | float]] = {}; lib_fc_t14: dict[str, list[int | float]] = {}; set_t14: dict[str, list[int | float]] = {}
    u_l14, u_lp = {}, {}; u_s14, u_sp = {}, {}

    if packed is not None:
        human_keys = {k for k in packed.pid_keys if k and not k.startswith("CPU::")}
        human_keys.update(pl["key"] for m in box_matches for pl in m["players"] if pl["key"] and not pl["key"].startswith("CPU::"))
    else:
        human_keys = _collect_human_keys(rallies, box_matches)
    box_setter: dict[str, dict[str, int]] = defaultdict(lambda: {"set": 0, "ast": 0})
    for m in box_matches:
        for pl in m["players"]:
            k = pl["key"]
            if k not in human_keys:
                continue
            box_setter[k]["set"] += int(pl["set"])
            box_setter[k]["ast"] += int(pl["ast"])

    sessions = packed.sess_names if packed is not None else sorted({r["session"] for r in rallies})
    sess_fold = {s: idx % N_FOLDS for idx, s in enumerate(sessions)}
    if packed is None:
        rallies = pa.normalize_rallies_t2_sets(rallies)
    if oof_std_epas is None:
        oof_std_epas = fit_std_markov_oof(rallies, sess_fold)
    if packed is not None and std_epas_flat is None:
        std_epas_flat = np.fromiter((v for row in oof_std_epas for v in row), dtype=np.float64)
    if packed is not None:
        desig_setters, desig_spikers = role_fast.find_designated_sets(packed)
        rally_humans = []
    else:
        desig_setters, desig_spikers, rally_humans = _find_designated_role_sessions(rallies, human_keys)
    desig_set_by_sess = _group_role_by_sess(desig_setters)
    desig_spk_by_sess = _group_role_by_sess(desig_spikers)
    _empty_set: set[str] = set()

    p_rallies, p_touches, p_set_rallies, p_set_touches = Counter(), Counter(), Counter(), Counter()
    p_lib_rallies, p_lib_touches, p_spk_rallies, p_spk_touches = Counter(), Counter(), Counter(), Counter()
    p_names: dict[str, str] = {}
    p_set_blk_epa, p_set_blk_n = defaultdict(float), Counter()
    p_spk_blk_epa, p_spk_blk_n, p_spk_blk_rallies = defaultdict(float), Counter(), Counter()

    lib_acc: dict[str, dict[str, Any]] = defaultdict(lambda: {"fc_n": 0, "sr_n": 0, "dig_n": 0, "sum_delta": 0.0, "g3": 0, "clean": 0, "err": 0, "sc": 0, "blk_neut": 0})
    set_acc: dict[str, dict[str, Any]] = defaultdict(lambda: {"act": 0, "sets": 0, "dumps": 0, "dump_win": 0, "sum_delta": 0.0, "dump_delta": 0.0, "attable": 0, "err": 0, "tm_att": 0, "tm_kill": 0, "tm_err": 0, "rec_d": 0.0, "rec_n": 0})
    spk_acc: dict[str, dict[str, Any]] = defaultdict(lambda: {"att_n": 0, "spk_n": 0, "tip_n": 0, "sum_epa": 0.0, "true_kills": 0, "att_err": 0, "rec_d": 0.0, "rec_n": 0})

    lib_sh: dict[str, list[Any]] = {}; set_sh: dict[str, list[Any]] = {}; spk_sh: dict[str, list[Any]] = {}
    att_pairs: list[Any] = []
    lib_sum_d = 0.0; lib_n_d = 0; set_sum_d = 0.0; set_sum_d2 = 0.0; set_n_d = 0; spk_sum_d = 0.0; spk_sum_d2 = 0.0; spk_n_d = 0
    spk_arch_buf, set_arch_buf = am.StyleEventBuffer(), am.StyleEventBuffer()

    t_rm_prep = time.perf_counter()
    run_rel = diagnostics or not (isinstance(cached_diag, dict) and cached_diag.get("role_rel"))
    spk_cpu_s = lib_cpu_s = set_arch_s = 0.0
    def _timed(fn, *a, **kw):
        ts0 = time.perf_counter(); out = fn(*a, **kw); return out, time.perf_counter() - ts0
    if packed is not None:
        with ThreadPoolExecutor(max_workers=1) as _sp_ex:
            _spk_fut = _sp_ex.submit(_timed, ag.compute_spiker_upgrade, rallies, sess_fold, desig_setters, desig_spikers, packed=packed, check_invariants=check_invariants, diagnostics=run_rel, warm_weights=warm_weights, weights_out=weights_out)
            fold_stats = role_fast.build_fold_stats(packed, desig_setters, desig_spikers, std_epas_flat, sess_fold)
            spk_up, spk_cpu_s = _spk_fut.result()
        r_by_fold = None
    else:
        r_by_fold: list[list[tuple[int, dict[str, Any]]]] = [[] for _ in range(N_FOLDS)]
        for r_idx, r in enumerate(rallies):
            r_by_fold[sess_fold[r["session"]]].append((r_idx, r))
        fold_stats = _build_fold_stats(oof_std_epas, r_by_fold, desig_setters, desig_spikers, human_keys, desig_set_by_sess, desig_spk_by_sess)
    t_rm_fold = time.perf_counter()
    overall_pg_cnt, overall_sg_cnt = fold_stats["tot_pg"], fold_stats["tot_sg"]

    v_pg_by_rally: list[dict[str, float]] = [{} for _ in rallies]
    v_sg_by_fold: dict[int, dict[str, float]] = {}
    rally_role_deltas: dict[tuple[int, int], tuple[str, float]] = {}
    role_code = role_delta = None
    idx_k_packed = None
    set_mod_res: dict[str, Any] | None = None
    set_dict_events: list[dict[str, Any]] = []
    set_dict_meta: list[tuple[str, int, int, float, bool, bool, bool]] = []

    if packed is not None:
        _st = role_accum.accumulate_main(
            packed, fold_stats, sess_fold, desig_setters, desig_spikers,
            std_epas_flat, rec_cutoff, check_invariants, trend_cutoff=t14_cut,
            spk_up=spk_up, warm_weights=warm_weights, weights_out=weights_out, blk_epas_flat=blk_epas_flat,
        )
        lib_fc_t14, set_t14 = _st["lib_fc_t14"], _st["set_t14"]
        p_rallies, p_touches, p_set_rallies, p_set_touches = _st["p_rallies"], _st["p_touches"], _st["p_set_rallies"], _st["p_set_touches"]
        p_lib_rallies, p_lib_touches, p_spk_rallies, p_spk_touches = _st["p_lib_rallies"], _st["p_lib_touches"], _st["p_spk_rallies"], _st["p_spk_touches"]
        p_names = _st["p_names"]; p_set_blk_epa, p_set_blk_n = _st["p_set_blk_epa"], _st["p_set_blk_n"]
        p_spk_blk_epa, p_spk_blk_n, p_spk_blk_rallies = _st["p_spk_blk_epa"], _st["p_spk_blk_n"], _st["p_spk_blk_rallies"]
        lib_acc, set_acc, spk_acc = _st["lib_acc"], _st["set_acc"], _st["spk_acc"]
        lib_sh, set_sh, spk_sh = _st["lib_sh"], _st["set_sh"], _st["spk_sh"]
        att_pairs = _st["att_pairs"]
        lib_sum_d, lib_n_d = _st["lib_sum_d"], _st["lib_n_d"]
        set_sum_d, set_sum_d2, set_n_d = _st["set_sum_d"], _st["set_sum_d2"], _st["set_n_d"]
        spk_sum_d, spk_sum_d2, spk_n_d = _st["spk_sum_d"], _st["spk_sum_d2"], _st["spk_n_d"]
        spk_arch_buf, set_arch_buf = _st["spk_arch_buf"], _st["set_arch_buf"]
        v_pg_by_rally, v_sg_by_fold = _st["v_pg_by_rally"], _st["v_sg_by_fold"]
        role_code, role_delta = _st["role_code"], _st["role_delta"]
        idx_k_packed, set_mod_res = _st["idx_k"], _st["set_mod_res"]

    for fold in (range(N_FOLDS) if packed is None else ()):
        cuts, v_pg_map, v_sg_map, e_lib, e_set, e_spk = _fit_fold_from_stats(fold_stats, fold, check_invariants, len(r_by_fold[fold]) < len(rallies))
        v_sg_by_fold[fold] = v_sg_map

        for r_idx, r in r_by_fold[fold]:
            v_pg_by_rally[r_idx] = v_pg_map
            sess, cs, w = r["session"], r["contacts"], r["winner_side"]
            sess_set, sess_spk = desig_set_by_sess.get(sess, _empty_set), desig_spk_by_sess.get(sess, _empty_set)
            L, std_epas = len(cs), oof_std_epas[r_idx]
            is_rec, is_5v5, block_ok, is_odd_r = r["ts"] >= rec_cutoff, r.get("mode") == "5v5", bool(r.get("block_ok", r.get("src", "archive") != "vbr")), r_idx & 1
            is_r14 = r["ts"] >= t14_cut

            for k in rally_humans[r_idx]:
                p_rallies[k] += 1
                (p_set_rallies if k in sess_set else p_lib_rallies)[k] += 1
                if k in sess_spk:
                    p_spk_rallies[k] += 1
                    if block_ok:
                        p_spk_blk_rallies[k] += 1

            tot_pos = sum(1 for c in cs if c["side"] == 1)
            net_cross, prev_side, side_pos_cnt = 0, None, 0
            for i, c in enumerate(cs):
                kind, side = c["kind"], c["side"]
                s_int = int(side)
                if prev_side is not None and s_int != prev_side:
                    net_cross += 1
                prev_side = s_int
                prior_same = side_pos_cnt if s_int == 1 else (i - side_pos_cnt)
                prior_opp = i - prior_same
                if s_int == 1:
                    side_pos_cnt += 1
                pos_after = tot_pos - side_pos_cnt
                opp_after = (L - 1 - i - pos_after) if s_int == 1 else pos_after

                k = c.get("key")
                if k not in human_keys:
                    continue
                is_desig_set, is_desig_spk = k in sess_set, k in sess_spk
                p_touches[k] += 1
                (p_set_touches if is_desig_set else p_lib_touches)[k] += 1
                if is_desig_spk:
                    p_spk_touches[k] += 1
                if c.get("name"):
                    p_names[k] = c["name"]
                if kind == "block" and block_ok and is_desig_spk:
                    p_spk_blk_epa[k] += std_epas[i]; p_spk_blk_n[k] += 1

                if not is_desig_set and i > 0 and side != cs[i - 1]["side"] and kind != "block":
                    pc = cs[i - 1]
                    g = pass_grade_dv(cs, i, w, z_pos_sgn=r.get("_z_pos_sgn"))
                    delta = v_pg_map[g] - e_lib(pc)
                    is_sc = int(kind == "carom")
                    is_err = int(g == "G0_err")

                    a = lib_acc[k]
                    a["fc_n"] += 1; a["sum_delta"] += delta; a["g3"] += int(g == "G3_insys_att")
                    a["clean"] += int(not is_err and not is_sc); a["err"] += is_err; a["sc"] += is_sc
                    a["blk_neut"] += int(g == "G2_blk_neutral")
                    if pc["kind"] == "serve":
                        a["sr_n"] += 1
                    if pc["kind"] in HARD_DIG_INCOMING:
                        a["dig_n"] += 1
                    lib_sum_d += delta; lib_n_d += 1
                    lsh = lib_sh.get(k)
                    if lsh is None:
                        lsh = [0, 0.0, 0.0, 0.0, 0, 0.0, 0.0, 0.0]; lib_sh[k] = lsh
                    b4 = 4 if is_odd_r else 0
                    lsh[b4] += 1; lsh[b4 + 1] += delta; lsh[b4 + 2] += std_epas[i]; lsh[b4 + 3] += is_sc
                    ls14 = (u_l14 if is_r14 else u_lp).setdefault(k, [0, 0, 0]); ls14[0] += 1; ls14[1] += int(g == "G3_insys_att"); ls14[2] += is_err

                if is_desig_set and c["touch_no"] == 2 and (kind == "set" or kind in SETTER_OFFENSE_KINDS):
                    sg = setter_grade(cs, i, w, r.get("reason", ""))
                    legacy_d = v_sg_map[sg] - e_set(cs, i)
                    is_dump = kind in SETTER_OFFENSE_KINDS
                    is_attable = int(sg in ("S_att", "S_win", "D_win", "D_alive"))
                    pc = cs[i - 1] if i > 0 else None
                    pc2 = cs[i - 2] if i > 1 else None
                    sa = set_acc[k]; is_s_err = int(sg in ("S_err", "S_err_fault", "D_err")); tm_a = tm_k = tm_e = 0
                    sa["act"] += 1; sa["attable"] += is_attable; sa["err"] += is_s_err
                    if is_dump:
                        sa["dumps"] += 1; sa["dump_win"] += int(sg == "D_win")
                    else:
                        sa["sets"] += 1
                        if i + 1 < L and cs[i + 1]["side"] == side and cs[i + 1]["kind"] in ATTACK_KINDS:
                            nc = cs[i + 1]; tm_a = 1; rem_len = L - i - 2; same_after = rem_len - opp_after
                            is_tm_blk = rem_len == 1 and cs[i + 2]["side"] != side and cs[i + 2]["kind"] == "block" and side != w
                            if same_after == 0 and opp_after <= 1 and side == w: tm_k = 1
                            elif (rem_len == 0 and side != w) or is_tm_blk: tm_e = 1
                            sa["tm_att"] += 1; sa["tm_kill"] += tm_k; sa["tm_err"] += tm_e
                            if nc["kind"] in SPIKER_KINDS and nc.get("key") in human_keys and i > 0:
                                att_pairs.append((r_idx, k, nc["key"], (pc["side"] == side, pc["kind"], power_bin(pc, cuts)), std_epas[i + 1]))
                    set_dict_events.append({
                        "ri": r_idx, "sess": sess, "fold": fold, "key": k, "side": int(side), "sg": sg, "phase": sm.rally_phase(net_cross),
                        "won": int(side == w), "is_5v5": is_5v5, "is_vbr": r.get("src", "archive") == "vbr",
                        "has_snap": bool(r.get("_snaps") and r.get("_slot_map")),
                        "prev_same": bool(pc and pc["side"] == side), "pk_raw": pc["kind"] if pc else "none",
                        "prev_pow": float(pc.get("power") or 0.0) if pc else 0.0,
                        "t_kind": pc2["kind"] if (pc2 and pc2["side"] != side) else "none",
                        "t_pow": float(pc2.get("power") or 0.0) if (pc2 and pc2["side"] != side) else 0.0,
                        "t_flt": bool(pc2 and pc2["side"] != side and pc2.get("is_float")),
                    })
                    ss14 = rt.record_unpacked_set(u_s14 if is_r14 else u_sp, k, is_attable, is_s_err, tm_a, tm_k, tm_e)
                    set_dict_meta.append((k, r_idx, i, legacy_d, bool(is_rec), bool(is_dump), bool(is_odd_r), ss14))
                    set_arch_buf.add(k, r_idx, 0.0, float(is_attable), cs, i, is_rec, is_5v5, net_cross=net_cross, prior_same=prior_same, prior_opp=prior_opp)

                if kind in SPIKER_KINDS and is_desig_spk:
                    rem_len = L - i - 1
                    same_after = rem_len - opp_after
                    is_tk = int(same_after == 0 and opp_after <= 1 and side == w)
                    is_ae = int((rem_len == 0 and side != w) or (rem_len == 1 and cs[i + 1]["side"] != side and cs[i + 1]["kind"] == "block" and side != w))
                    ska = spk_acc[k]
                    ska["att_n"] += 1; ska["true_kills"] += is_tk; ska["att_err"] += is_ae
                    ska["spk_n" if kind == "attack" else "tip_n"] += 1
                    if is_rec:
                        ska["rec_n"] += 1

    if packed is None:
        spk_up = ag.compute_spiker_upgrade(rallies, sess_fold, desig_setters, desig_spikers, packed=None, idx_k=idx_k_packed, check_invariants=check_invariants, diagnostics=run_rel, warm_weights=warm_weights, weights_out=weights_out)
        set_mod_res = sm.compute_setter_deltas_dict(set_dict_events, check_invariants=check_invariants, rallies=rallies, sess_fold=sess_fold, spk_up=spk_up, warm_weights=warm_weights, weights_out=weights_out)
        set_sum_d, set_sum_d2, set_n_d = sm.apply_setter_dict_deltas(set_mod_res, [m[:7] for m in set_dict_meta], set_acc, set_sh, set_arch_buf, rally_role_deltas)
        for j, m_row in enumerate(set_dict_meta): m_row[7][1] += float(set_mod_res["delta"][j])
        lib_fc_t14, set_t14 = rt.pack_from_dict_pair(u_l14, u_lp, set()), rt.pack_from_dict_pair(u_s14, u_sp, {1})
        spk_arch_buf.pack(); set_arch_buf.pack()

    t_rm_accum = time.perf_counter()
    if packed is not None:
        lib_role_code, lib_role_delta = np.zeros_like(role_code), np.zeros_like(role_delta)
        with ThreadPoolExecutor(max_workers=1) as _rm_ex:
            _lib_fut = _rm_ex.submit(_timed, lm.compute_libero_engine, rallies, sess_fold, desig_setters, desig_spikers, v_sg_by_fold, rec_cutoff, check_invariants, is_libero_contact, pass_grade_dv, setter_grade, rally_role_deltas, packed=packed, role_code=lib_role_code, role_delta=lib_role_delta, trend_cutoff=t14_cut, diagnostics=run_rel, warm_weights=warm_weights, weights_out=weights_out)
            t_sa0 = time.perf_counter()
            set_arch = am.fit_archetype(set_arch_buf, "setter")
            set_arch_rel = am.split_half_reliability(set_arch_buf, "setter") if run_rel else None
            hitter_adj_rel = am.hitter_adj_ridge_split_half(att_pairs, 30.0) if run_rel else None
            set_arch_s = time.perf_counter() - t_sa0
            lib_eng, lib_cpu_s = _lib_fut.result()
        spk_sh, spk_sum_d, spk_sum_d2, spk_n_d = ag.apply_spiker_upgrade(spk_up, rallies, spk_acc, rally_role_deltas, rec_cutoff, packed=packed, idx_k_packed=idx_k_packed, role_delta=role_delta, trend_cutoff=t14_cut, trends_out=spk_t14)
        lib_m = lib_role_code != 0  # Preserve exact overwrite precedence: setter -> spiker -> libero.
        if lib_m.any():
            role_code[lib_m], role_delta[lib_m] = lib_role_code[lib_m], lib_role_delta[lib_m]
    else:
        spk_sh, spk_sum_d, spk_sum_d2, spk_n_d = ag.apply_spiker_upgrade(spk_up, rallies, spk_acc, rally_role_deltas, rec_cutoff, packed=None, idx_k_packed=idx_k_packed, role_delta=role_delta, trend_cutoff=t14_cut, trends_out=spk_t14)
        set_arch = am.fit_archetype(set_arch_buf, "setter")
        set_arch_rel = am.split_half_reliability(set_arch_buf, "setter") if run_rel else None
        hitter_adj_rel = am.hitter_adj_ridge_split_half(att_pairs, 30.0) if run_rel else None
        lib_eng = lm.compute_libero_engine(rallies, sess_fold, desig_setters, desig_spikers, v_sg_by_fold, rec_cutoff, check_invariants, is_libero_contact, pass_grade_dv, setter_grade, rally_role_deltas, packed=None, role_code=role_code, role_delta=role_delta, trend_cutoff=t14_cut, diagnostics=run_rel, warm_weights=warm_weights, weights_out=weights_out)
    t_rm_models = time.perf_counter()
    # Express Setter ANOVA EB directly in win-prob pts/100 without affine rescaling to m=40.
    set_arch["ratings"] = {k: 100.0 * v for k, v in set_arch["ratings"].items()}
    set_arch["se"] = {k: 100.0 * v for k, v in set_arch["se"].items()}
    spk_arch = {
        "ratings": spk_up["c3_ratings"], "se": spk_up["c3_se"], "lambdas": spk_up["c3_lam"],
        "clusters": {k: -1 for k in spk_up["c3_ratings"]}, "k": 1,
    }
    lib_eng_players = lib_eng["players"]
    lib_eng_meta = lib_eng["meta"]
    lib_eng_rel = lib_eng["rel"]

    mean_lib_oof = 100.0 * lib_sum_d / lib_n_d if lib_n_d else 0.0
    mean_set_oof = 100.0 * set_sum_d / set_n_d if set_n_d else 0.0
    mean_spk_oof = 100.0 * spk_sum_d / spk_n_d if spk_n_d else 0.0
    if check_invariants:
        assert abs(mean_lib_oof) < 0.35, f"OOF human Libero delta drift too high: {mean_lib_oof}"
        assert abs(mean_set_oof) < 0.35, f"OOF human Setter delta drift too high: {mean_set_oof}"
        assert abs(mean_spk_oof) < 0.35, f"OOF human Spiker delta drift too high: {mean_spk_oof}"

    setter_items: list[tuple[bool, float, list[Any]]] = []
    libero_items: list[tuple[bool, float, list[Any]]] = []
    spiker_items: list[tuple[bool, float, list[Any]]] = []
    lib_by_k: dict[str, dict[str, Any]] = {}

    all_keys = sorted(set(vpm_map.keys()) | set(p_rallies.keys()))
    for k in all_keys:
        if not _is_human(k) or p_rallies[k] == 0:
            continue
        vr = vpm_map.get(k, {})
        name = vr.get("name") or display_names.get(k) or p_names.get(k) or (f"Player …{k[-4:]}" if k.startswith("SID::") else k.split("::", 1)[-1])
        sid4 = _short_id(k)
        mmr_idx = mmr_key_to_idx.get(k, -1)
        nr = int(p_rallies[k])
        vpm = vr.get("vpm")
        o_vpm = vr.get("o_vpm")

        sa = set_acc[k]
        if sa["act"] >= 35 and sa["sets"] >= 20 and p_set_rallies[k] > 0:
            act, s_nr, s_nt = sa["act"], int(p_set_rallies[k]), int(p_set_touches[k])
            s_eff = 100.0 * sa["sum_delta"] / (act + ROLE_EFF_SHRINK)
            bs = box_setter.get(k, {"set": 0, "ast": 0})
            box_ast_pct = (100.0 * bs["ast"] / bs["set"]) if bs["set"] >= 10 else None
            tm_hit = ((sa["tm_kill"] - sa["tm_err"]) / sa["tm_att"]) if sa["tm_att"] > 0 else None
            dump_100 = (100.0 * sa["dump_delta"] / sa["dumps"]) if sa["dumps"] > 0 else None
            pure_set_100 = (100.0 * (sa["sum_delta"] - sa["dump_delta"]) / sa["sets"]) if sa["sets"] > 0 else None
            dump_win_pct = (100.0 * sa["dump_win"] / sa["dumps"]) if sa["dumps"] >= 5 else None
            qual_s = bool(s_nr >= SET_QUAL_MIN_RALLIES and act >= SET_QUAL_MIN_ACT)
            rec_s_eff = (100.0 * sa["rec_d"] / (sa["rec_n"] + ROLE_EFF_SHRINK)) if sa["rec_n"] >= 5 else None
            s_arch = set_arch["ratings"].get(k)
            setter_items.append((qual_s, s_arch if s_arch is not None else s_eff, [
                name, sid4, mmr_idx, int((s_nr / max(1, nr)) >= 0.50), int(qual_s), s_nr, act, sa["dumps"],
                _clean_num(sa["sum_delta"], 4), _clean_num(100.0 * sa["sum_delta"] / act, 2), _clean_num(100.0 * sa["sum_delta"] / (s_nr + ROLE_VPM_SHRINK), 2),
                _clean_num(100.0 * act / max(1, s_nt), 1), _clean_num(act / s_nr, 3), _clean_num(100.0 * sa["attable"] / act, 1), _clean_num(100.0 * sa["err"] / act, 1),
                _clean_num(tm_hit, 3), sa["tm_att"], _clean_num(box_ast_pct, 1), bs["ast"], bs["set"],
                _clean_num(vpm, 2), _clean_num(dump_100, 2), None, 0, _clean_num(rec_s_eff, 2), sa["rec_n"],
                _clean_num(s_arch, 4), _clean_num(set_arch["se"].get(k), 4), _clean_num(set_arch["lambdas"].get(k), 4), set_arch["clusters"].get(k, -1),
                _clean_num(dump_win_pct, 1), sa["dump_win"], _clean_num(pure_set_100, 2), sa["sets"],
            ]))

        la, lp = lib_acc[k], lib_eng_players.get(k)
        if la["fc_n"] > 0 and p_lib_rallies[k] > 0 and lp is not None:
            fcn, l_nr, l_nt = la["fc_n"], int(p_lib_rallies[k]), int(p_lib_touches[k])
            l_eff, sr_eff, dig_eff, sec_n = lp["l_eff"], lp["sr_oaa"], lp["dig_oaa"], lp["sec_n"]
            qual_l = bool(l_nr >= lm.LIB_QUAL_MIN_RALLIES and fcn >= lm.LIB_QUAL_MIN_FC)
            lib_by_k[k] = {"qualified": qual_l, "fc_n": fcn, "l_eff": _clean_num(l_eff, 2), "sr_eff": _clean_num(sr_eff, 2), "dig_eff": _clean_num(dig_eff, 2)}
            if fcn >= lm.LIB_MIN_FC:
                is_prim_l = bool((lp["pure_lib_rallies"] / max(1, l_nr)) >= lm.PRIMARY_PURE_RAL_SHARE or fcn >= lm.PRIMARY_FC_TO_SPK_RATIO * spk_acc[k]["att_n"])
                libero_items.append((qual_l, l_eff, [
                    name, sid4, mmr_idx, int(is_prim_l), int(qual_l), l_nr, fcn, la["sr_n"], la["dig_n"],
                    _clean_num(lp["h1_sum"], 4), _clean_num(l_eff, 2), _clean_num(lm.OAA_SCALE_DEFAULT * 100.0 * lp["h1_sum"] / (l_nr + ROLE_VPM_SHRINK), 2),
                    _clean_num(sr_eff, 2), _clean_num(dig_eff, 2), _clean_num(100.0 * fcn / max(1, l_nt), 1), _clean_num(fcn / l_nr, 3),
                    _clean_num(100.0 * la["g3"] / fcn, 1), _clean_num(100.0 * la["clean"] / fcn, 1), _clean_num(100.0 * la["err"] / fcn, 1), _clean_num(100.0 * la["sc"] / fcn, 1),
                    _clean_num(vpm, 2), _clean_num(lp["rec_eff"], 2), lp["rec_n"], _clean_num(100.0 * la["blk_neut"] / fcn, 1),
                    sec_n, _clean_num(100.0 * sec_n / max(1, l_nt), 1), _clean_num(sec_n / l_nr, 3), _clean_num(lp["sec_eff"], 2), _clean_num(lp["sec_atk_pct"], 1),
                    lp["opp_n"], _clean_num(lp["cov_oaa"], 2), _clean_num(lp["rapm_adj"], 2), _clean_num(lp["h1_scaled"], 2), lp["sr_opp_n"], lp["dig_opp_n"],
                ]))

        ska = spk_acc[k]
        if ska["att_n"] >= 20 and p_spk_rallies[k] > 0:
            attn, k_nr, k_nt = ska["att_n"], int(p_spk_rallies[k]), int(p_spk_touches[k])
            a_eff = 100.0 * ska["sum_epa"] / (attn + ROLE_EFF_SHRINK)
            qual_k = bool(k_nr >= SPK_QUAL_MIN_RALLIES and attn >= SPK_QUAL_MIN_ATT)
            rec_a_eff = (100.0 * ska["rec_d"] / (ska["rec_n"] + ROLE_EFF_SHRINK)) if ska["rec_n"] >= 5 else None
            a_arch = spk_arch["ratings"].get(k)
            fb3_info = spk_up["fb3_by_key"].get(k)
            fb3_pct = _clean_num(fb3_info[2], 1) if fb3_info else None
            k_blk_nr = int(p_spk_blk_rallies[k])
            spiker_items.append((qual_k, a_arch if a_arch is not None else a_eff, [
                name, sid4, mmr_idx, int((k_nr / max(1, nr)) >= 0.50), int(qual_k), k_nr, attn, ska["spk_n"], ska["tip_n"],
                _clean_num(ska["sum_epa"], 4), _clean_num(100.0 * ska["sum_epa"] / attn, 2), _clean_num(100.0 * ska["sum_epa"] / (k_nr + ROLE_VPM_SHRINK), 2),
                _clean_num(100.0 * attn / max(1, k_nt), 1), _clean_num(attn / k_nr, 3), _clean_num((ska["true_kills"] - ska["att_err"]) / attn, 3),
                _clean_num(100.0 * ska["true_kills"] / attn, 1), _clean_num(100.0 * ska["att_err"] / attn, 1), _clean_num(100.0 * ska["tip_n"] / attn, 1),
                (_clean_num(100.0 * p_spk_blk_epa[k] / k_blk_nr, 2) if k_blk_nr > 0 else None), p_spk_blk_n[k], _clean_num(o_vpm, 2), _clean_num(vpm, 2), _clean_num(rec_a_eff, 2), ska["rec_n"],
                _clean_num(a_arch, 4), _clean_num(spk_arch["se"].get(k), 4), _clean_num(spk_arch["lambdas"].get(k), 4), spk_arch["clusters"].get(k, -1),
                fb3_pct,
            ]))

    for lst in (setter_items, libero_items, spiker_items):
        lst.sort(key=lambda x: (not x[0], -x[1]))
    setters, liberos, spikers = [x[2] for x in setter_items], [x[2] for x in libero_items], [x[2] for x in spiker_items]

    qual_pbp = [r for r in pbp_rows if r.get("is_qual")]
    qual_lib = [r for r in qual_pbp if r["key"] in lib_by_k and lib_by_k[r["key"]]["qualified"]]

    if run_rel:
        rel_specs = (
            ("Spiker Causal RAPM (C3)", spk_up["c3_sh_ev"], "spk"), ("Spiker Attack Val (V_att)", spk_up["vatt_sh_ev"], "spk"),
            ("Spiker TrueHit%", _sh_corr_slot(spk_sh, 2, 0, 5, 3, 15), "spk"), ("Spiker 3rd-Touch Free-Ball%", spk_up["fb3_sh"], "spk"),
            ("OAA + Def-RAPM L-Eff (New)", lib_eng_rel["h4"], "lib"), ("Two-Way OAA Prior", lib_eng_rel["h1"], "lib"),
            ("Floor Dig-OAA", lib_eng_rel["dig_oaa"], "lib"), ("Serve-Receive SR-OAA", lib_eng_rel["sr_oaa"], "lib"),
            ("Coverage Saves (Cov-OAA)", lib_eng_rel["cov_oaa"], "lib"), ("Libero 2nd-Touch (Non-Setter)", lib_eng_rel["sec_ns"], "lib"),
            ("Carom %", _sh_corr_slot(lib_sh, 3, 0, 7, 4, 15), "lib"), ("Old Pass-Grade L-Eff (Old)", _sh_corr_slot(lib_sh, 1, 0, 5, 4, 15), "old"),
            ("1-Step Markov FC (Old)", _sh_corr_slot(lib_sh, 2, 0, 6, 4, 15), "old"), ("Setter Contact EB (S-Val)", set_arch_rel, "set"),
            ("Set Delivery S-Val (Raw)", _sh_corr_slot(set_sh, 1, 0, 5, 4, 15), "set"), ("Set Delivery S-Eff (Old)", _sh_corr_slot(set_sh, 2, 0, 6, 4, 15), "old"),
            ("Attackable Set %", _sh_corr_slot(set_sh, 3, 0, 7, 4, 15), "set"), ("Hitter-Adj Ridge (Rej.)", hitter_adj_rel, "rej"),
        )
        rel = [[lbl, res[0], res[1], res[2], grp] for lbl, res, grp in rel_specs if res is not None]
    else:
        rel = list(cached_diag["role_rel"])

    pass_ladder = [
        [g, overall_pg_cnt[g][1], round(100.0 * overall_pg_cnt[g][0] / overall_pg_cnt[g][1], 1)]
        for g in ("G3_insys_att", "G2_insys_tip", "G_overpass_nt", "G1_carom_alive", "G1_oos", "G2_blk_neutral", "G2_set_neutral", "G0_err")
        if overall_pg_cnt[g][1] > 0
    ]
    set_ladder = [
        [g, overall_sg_cnt[g][1], round(100.0 * overall_sg_cnt[g][0] / overall_sg_cnt[g][1], 1)]
        for g in ("D_win", "S_win", "S_att", "S_overpass", "D_alive", "S_blk_alive", "S_reset", "S_tip", "S_oos", "S_err", "S_err_fault", "D_err", "S_blk_stuff")
        if overall_sg_cnt[g][1] > 0
    ]

    set_cent = set_mod_res["centering"] if set_mod_res else {"all": 0.0, "coord": 0.0, "no_coord": 0.0}
    spk_cent = spk_up["centering"]["coh_oa"]
    return {
        "meta": {
            "total_rallies": n_r_total, "setter_events_human": set_n_d, "libero_events_human": lib_n_d, "spiker_events_human": spk_n_d,
            "spiker_qualified_n": sum(1 for r in spikers if r[4] == 1), "spiker_primary_qualified_n": sum(1 for r in spikers if r[4] == 1 and r[3] == 1),
            "setter_qualified_n": sum(1 for r in setters if r[4] == 1), "setter_primary_qualified_n": sum(1 for r in setters if r[4] == 1 and r[3] == 1),
            "libero_qualified_n": sum(1 for r in liberos if r[4] == 1), "libero_primary_qualified_n": sum(1 for r in liberos if r[4] == 1 and r[3] == 1),
            "libero_2nd_qualified_n": sum(1 for r in liberos if r[4] == 1 and r[24] >= SECOND_TOUCH_MIN_N),
            "mean_human_lib_delta_100": lib_eng_meta["mean_threat_res_100"], "mean_human_set_delta_100": round(mean_set_oof, 3), "mean_human_spk_delta_100": round(mean_spk_oof, 3),
            "spk_coord_mean_100": round(spk_cent["coord"], 3), "spk_nocoord_mean_100": round(spk_cent["no_coord"], 3),
            "set_coord_mean_100": round(set_cent["coord"], 3), "set_nocoord_mean_100": round(set_cent["no_coord"], 3),
            "spk_sigma": round(math.sqrt(max(0.0, spk_sum_d2 / spk_n_d - (spk_sum_d / spk_n_d) ** 2)) * 100.0, 2) if spk_n_d else 25.0,
            "set_sigma": round(math.sqrt(max(0.0, set_sum_d2 / set_n_d - (set_sum_d / set_n_d) ** 2)) * 100.0, 2) if set_n_d else 18.0,
            "lib_sigma": lib_eng_meta["lib_opp_sigma"], "lib2_sigma": lib_eng_meta["lib2_sigma"], "lib2_events_human": lib_eng_meta["lib2_events_human"],
            "sr_sigma": lib_eng_meta["sr_opp_sigma"], "dig_sigma": lib_eng_meta["dig_opp_sigma"], "libero_threats_n": lib_eng_meta["libero_threats_n"],
            "libero_oaa_scale": lib_eng_meta["libero_oaa_scale"], "libero_opp_shrink": lib_eng_meta["libero_opp_shrink"], "mean_sec_ns_100": lib_eng_meta["mean_sec_ns_100"],
            "spk_arch_k": spk_arch["k"], "set_arch_k": set_arch["k"],
            "l_eff_vs_sideout_rapm": _corr_pair([lib_by_k[r["key"]]["l_eff"] for r in qual_lib], [float(r["side_rapm"]) for r in qual_lib]),
        },
        "pass_ladder": pass_ladder, "set_ladder": set_ladder, "rel": rel,
        "spikers": spikers, "setters": setters, "liberos": liberos,
    }, {
        "sess_fold": sess_fold, "oof_std_epas": oof_std_epas, "v_pg_by_rally": v_pg_by_rally,
        "rally_role_deltas": rally_role_deltas, "role_code": role_code, "role_delta": role_delta,
        "p_rallies": p_rallies, "p_names": p_names, "lib_threat_p": lib_eng.get("threat_p"),
        "role_trends": {"spk": spk_t14, "set": set_t14, "lib": rt.merge_libero_fc(lib_eng.get("t14") or {}, lib_fc_t14)},
        "trend14_start": t14_start, "trend14_end": t14_end,
        "_timings": {
            "prep": round(t_rm_prep - t_rm0, 3), "fold_stats": round(t_rm_fold - t_rm_prep, 3),
            "accum_main": round(t_rm_accum - t_rm_fold, 3), "models_wall": round(t_rm_models - t_rm_accum, 3),
            "spk_cpu": round(spk_cpu_s, 3), "lib_cpu": round(lib_cpu_s, 3), "set_arch_cpu": round(set_arch_s, 3),
            "pack_rows": round(time.perf_counter() - t_rm_models, 3), "total": round(time.perf_counter() - t_rm0, 3),
        },
    }
