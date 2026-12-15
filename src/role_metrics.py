"""Compute Spiker, Setter (S-Eff, S-VPM), and Libero (L-Eff, L-VPM, SR-Eff, Dig-Eff)
role metrics using 5-fold session-grouped out-of-fold DataVolley pass-grade,
set-delivery, and standard non-terminal Markov models.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from typing import Any

import numpy as np

import libero_metrics as lm
import archetype_metrics as am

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
SPK_QUAL_MIN_RALLIES = 250
SPK_QUAL_MIN_ATT = 50
SET_QUAL_MIN_RALLIES = 250
SET_QUAL_MIN_ACT = 100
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


def pass_grade_dv(cs: list[dict[str, Any]], i: int, winner_side: int) -> str:
    """DataVolley-style 1st-contact pass grade (non-block cross-net)."""
    L = len(cs)
    c = cs[i]
    side = c["side"]
    kind = c["kind"]
    if i == L - 1:
        return "G_overpass_nt" if side == winner_side else "G0_err"
    # The engine tags hard-driven digs as "shank" even when the pass is clean,
    # so grade shank contacts by their next-touch outcome. A carom stays on-side
    # but out of system, so it keeps a separate grade.
    if kind == "carom":
        return "G1_carom_alive"
    n1 = cs[i + 1]
    if n1["side"] != side:
        return "G2_blk_neutral" if n1["kind"] == "block" else "G_overpass_nt"
    nk = n1["kind"]
    if nk in ("dump", "attack"):
        return "G3_insys_att"
    if nk == "set":
        if i + 2 < L and cs[i + 2]["side"] == side:
            n2k = cs[i + 2]["kind"]
            if n2k in ("attack", "dump"):
                return "G3_insys_att"
            if n2k == "tip":
                return "G2_insys_tip"
            return "G1_oos"
        return "G2_set_neutral"
    if nk == "tip":
        return "G2_insys_tip"
    return "G1_oos"


def setter_grade(cs: list[dict[str, Any]], i: int, winner_side: int) -> str:
    """Setter action outcome grade covering 2nd-touch set and 2nd-touch attack/tip/dump."""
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
        return "S_win" if side == winner_side else "S_err"
    n1 = cs[i + 1]
    if n1["side"] != side:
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


def _find_designated_setter_sessions(rallies: list[dict[str, Any]]) -> set[tuple[str, str]]:
    """Identify (session, player) pairs who led setting for their team in that session."""
    p_sets: Counter[tuple[str, str]] = Counter()
    tm_sets: Counter[tuple[str, str]] = Counter()
    for r in rallies:
        sess = r["session"]
        t_pos = {k for k in r["team_pos"] if _is_human(k)}
        t_neg = {k for k in r["team_neg"] if _is_human(k)}
        for c in r["contacts"]:
            k = c.get("key")
            if not _is_human(k):
                continue
            if c["touch_no"] == 2 and c["kind"] == "set":
                p_sets[(sess, k)] += 1
                team = t_pos if k in t_pos else (t_neg if k in t_neg else {k})
                for tm in team:
                    tm_sets[(sess, tm)] += 1
    return {
        (sess, k)
        for (sess, k), s in p_sets.items()
        if s >= SETTER_MIN_SESS_SETS and (s / max(1, tm_sets[(sess, k)])) >= SETTER_MIN_TEAM_SET_SHARE
    }


def is_setter_contact(
    c: dict[str, Any], session: str, desig_setters: set[tuple[str, str]]
) -> bool:
    return (
        c["touch_no"] == 2
        and (c["kind"] == "set" or c["kind"] in SETTER_OFFENSE_KINDS)
        and (session, c.get("key")) in desig_setters
    )


def _find_designated_spiker_sessions(
    rallies: list[dict[str, Any]], desig_setters: set[tuple[str, str]]
) -> set[tuple[str, str]]:
    """Identify (session, player) non-setter sessions where player took >=4 and >=20% team attacks."""
    p_att: Counter[tuple[str, str]] = Counter()
    tm_att: Counter[tuple[str, str]] = Counter()
    for r in rallies:
        sess = r["session"]
        tp = {k for k in r["team_pos"] if _is_human(k)}
        tn = {k for k in r["team_neg"] if _is_human(k)}
        for c in r["contacts"]:
            k = c.get("key")
            if not _is_human(k) or c["kind"] not in SPIKER_KINDS or (sess, k) in desig_setters:
                continue
            p_att[(sess, k)] += 1
            for tm in (tp if k in tp else (tn if k in tn else {k})):
                tm_att[(sess, tm)] += 1
    return {
        (sess, k)
        for (sess, k), a in p_att.items()
        if a >= SPIKER_MIN_SESS_ATT and (a / max(1, tm_att[(sess, k)])) >= SPIKER_MIN_TEAM_ATT_SHARE
    }


def fit_spiker_baseline(
    tr: list[dict[str, Any]],
    tr_epas: list[list[float]],
    desig_spikers: set[tuple[str, str]],
) -> Any:
    """Human-only contextual attack EPA baseline by (touch_no, same_side, prev_kind)."""
    all_acc = [0.0, 0]
    t_acc: dict[int, list[Any]] = defaultdict(lambda: [0.0, 0])
    ctx_acc: dict[tuple[int, bool, str], list[Any]] = defaultdict(lambda: [0.0, 0])

    for r, epas in zip(tr, tr_epas):
        sess = r["session"]
        cs = r["contacts"]
        for i, c in enumerate(cs):
            k = c.get("key")
            if not _is_human(k) or c["kind"] not in SPIKER_KINDS or (sess, k) not in desig_spikers:
                continue
            t = _cap_touch(c["kind"], c["touch_no"])
            if i > 0:
                pc = cs[i - 1]
                same = pc["side"] == c["side"]
                pk = pc["kind"]
            else:
                same, pk = False, "none"
            e = float(epas[i])
            all_acc[0] += e; all_acc[1] += 1
            t_acc[t][0] += e; t_acc[t][1] += 1
            ctx_acc[(t, same, pk)][0] += e; ctx_acc[(t, same, pk)][1] += 1

    g_spk = all_acc[0] / max(1, all_acc[1])

    def e_spk(cs: list[dict[str, Any]], i: int) -> float:
        c = cs[i]
        t = _cap_touch(c["kind"], c["touch_no"])
        if i > 0:
            pc = cs[i - 1]
            same = pc["side"] == c["side"]
            pk = pc["kind"]
        else:
            same, pk = False, "none"
        st, nt = t_acc.get(t, (0.0, 0))
        pt = (st + CTX_PRIOR_M * g_spk) / (nt + CTX_PRIOR_M)
        sc, nc = ctx_acc.get((t, same, pk), (0.0, 0))
        return (sc + CTX_PRIOR_M * pt) / (nc + CTX_PRIOR_M)

    return e_spk


def fit_role_fold(
    tr: list[dict[str, Any]],
    fold: int,
    check_invariants: bool,
    desig_setters: set[tuple[str, str]],
) -> tuple[dict[str, tuple[float, float] | None], dict[str, float], dict[str, float], Any, Any]:
    cuts = fit_power_cuts(tr, nonterm_only=False)

    pg_cnt: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    set_nt_w = 0
    set_nt_n = 0
    sg_cnt: dict[str, list[int]] = defaultdict(lambda: [0, 0])

    for r in tr:
        sess = r["session"]
        cs = r["contacts"]
        w = r["winner_side"]
        L = len(cs)
        for i, c in enumerate(cs):
            won = 1 if c["side"] == w else 0
            if is_libero_contact(cs, i):
                g = pass_grade_dv(cs, i, w)
                if not (g == "G_overpass_nt" and i == L - 1):
                    pg_cnt[g][0] += won
                    pg_cnt[g][1] += 1
                if i + 1 < L and cs[i + 1]["side"] == c["side"] and cs[i + 1]["kind"] == "set" and i + 2 < L:
                    set_nt_w += won
                    set_nt_n += 1
            if is_setter_contact(c, sess, desig_setters):
                sg = setter_grade(cs, i, w)
                sg_cnt[sg][0] += won
                sg_cnt[sg][1] += 1

    v_set_nt = set_nt_w / max(1, set_nt_n)
    v_pg_map: dict[str, float] = {"G0_err": 0.0, "G2_set_neutral": v_set_nt, "G2_blk_neutral": v_set_nt}
    for g in ("G3_insys_att", "G2_insys_tip", "G1_oos", "G1_carom_alive", "G_overpass_nt"):
        ww, nn = pg_cnt.get(g, (0, 0))
        v_pg_map[g] = (ww + GRADE_PRIOR_M * 0.5) / (nn + GRADE_PRIOR_M)

    v_sg_map: dict[str, float] = {"S_err": 0.0, "D_err": 0.0, "S_win": 1.0, "D_win": 1.0}
    for sg in ("S_att", "S_tip", "S_reset", "S_oos", "S_overpass", "D_alive"):
        ww, nn = sg_cnt.get(sg, (0, 0))
        v_sg_map[sg] = (ww + GRADE_PRIOR_M * 0.5) / (nn + GRADE_PRIOR_M)

    if check_invariants:
        assert v_pg_map["G3_insys_att"] > v_pg_map["G2_insys_tip"] > v_pg_map["G1_oos"] > v_pg_map["G0_err"] == 0.0, f"Fold {fold} Libero grade failed: {v_pg_map}"
        assert v_pg_map["G3_insys_att"] > v_pg_map["G_overpass_nt"] > v_pg_map["G1_oos"], f"Fold {fold} Libero overpass grade failed: {v_pg_map}"
        assert v_sg_map["D_win"] == 1.0 > v_sg_map["S_att"] > v_sg_map["S_tip"] > v_sg_map["S_oos"] > v_sg_map["S_err"] == 0.0, f"Fold {fold} Setter grade failed: {v_sg_map}"

    lib_h_all = [0.0, 0]
    lib_h_k: dict[str, list[Any]] = defaultdict(lambda: [0.0, 0])
    lib_h_kp: dict[tuple[str, str], list[Any]] = defaultdict(lambda: [0.0, 0])

    set_h_all = [0.0, 0]
    set_h_k: dict[tuple[bool, str], list[Any]] = defaultdict(lambda: [0.0, 0])
    set_h_kp: dict[tuple[bool, str, str], list[Any]] = defaultdict(lambda: [0.0, 0])

    lib_items: list[tuple[float, str, str]] = []
    for r in tr:
        sess = r["session"]
        cs = r["contacts"]
        w = r["winner_side"]
        for i, c in enumerate(cs):
            k = c.get("key")
            if not _is_human(k):
                continue
            if is_libero_contact(cs, i) and (sess, k) not in desig_setters:
                vg = v_pg_map[pass_grade_dv(cs, i, w)]
                pc = cs[i - 1]
                pk_kind = pc["kind"]
                pb = power_bin(pc, cuts)
                lib_h_all[0] += vg; lib_h_all[1] += 1
                lib_h_k[pk_kind][0] += vg; lib_h_k[pk_kind][1] += 1
                lib_h_kp[(pk_kind, pb)][0] += vg; lib_h_kp[(pk_kind, pb)][1] += 1
                if check_invariants:
                    lib_items.append((vg, pk_kind, pb))
            if is_setter_contact(c, sess, desig_setters):
                vsg = v_sg_map[setter_grade(cs, i, w)]
                if i > 0:
                    pc = cs[i - 1]
                    same = (pc["side"] == c["side"])
                    pk_kind = pc["kind"]
                    pb = power_bin(pc, cuts)
                else:
                    same, pk_kind, pb = False, "none", "all"
                set_h_all[0] += vsg; set_h_all[1] += 1
                set_h_k[(same, pk_kind)][0] += vsg; set_h_k[(same, pk_kind)][1] += 1
                set_h_kp[(same, pk_kind, pb)][0] += vsg; set_h_kp[(same, pk_kind, pb)][1] += 1

    g_lib_h = lib_h_all[0] / max(1, lib_h_all[1])
    g_set_h = set_h_all[0] / max(1, set_h_all[1])

    if check_invariants:
        kp_means = {kp: s / n for kp, (s, n) in lib_h_kp.items()}
        lib_insample_resid = sum(vg - kp_means[(pk_kind, pb)] for vg, pk_kind, pb in lib_items) / max(1, len(lib_items))
        assert abs(lib_insample_resid) < 1e-10, f"In-sample Libero mean residual != 0: {lib_insample_resid}"

    lib_pk_map = {k: (sk + CTX_PRIOR_M * g_lib_h) / (nk + CTX_PRIOR_M) for k, (sk, nk) in lib_h_k.items()}
    lib_kp_map = {(k, pb): (sc + CTX_PRIOR_M * lib_pk_map[k]) / (nc + CTX_PRIOR_M) for (k, pb), (sc, nc) in lib_h_kp.items()}
    set_pk_map = {(same, k): (sk + CTX_PRIOR_M * g_set_h) / (nk + CTX_PRIOR_M) for (same, k), (sk, nk) in set_h_k.items()}
    set_kp_map = {(same, k, pb): (sc + CTX_PRIOR_M * set_pk_map[(same, k)]) / (nc + CTX_PRIOR_M) for (same, k, pb), (sc, nc) in set_h_kp.items()}

    def e_lib(pc: dict[str, Any]) -> float:
        k = pc["kind"]
        pb = power_bin(pc, cuts)
        v = lib_kp_map.get((k, pb))
        if v is not None:
            return v
        pk = lib_pk_map.get(k, (CTX_PRIOR_M * g_lib_h) / CTX_PRIOR_M)
        return (CTX_PRIOR_M * pk) / CTX_PRIOR_M

    def e_set(cs: list[dict[str, Any]], i: int) -> float:
        if i == 0:
            same, k, pb = False, "none", "all"
        else:
            pc = cs[i - 1]
            same = (pc["side"] == cs[i]["side"])
            k = pc["kind"]
            pb = power_bin(pc, cuts)
        v = set_kp_map.get((same, k, pb))
        if v is not None:
            return v
        pk = set_pk_map.get((same, k), (CTX_PRIOR_M * g_set_h) / CTX_PRIOR_M)
        return (CTX_PRIOR_M * pk) / CTX_PRIOR_M

    return cuts, v_pg_map, v_sg_map, e_lib, e_set


def split_half_corr(evs: list[tuple[int, str, float]], min_each: int = 15) -> tuple[float, float, int] | None:
    es: dict[str, float] = defaultdict(float)
    en: Counter[str] = Counter()
    os: dict[str, float] = defaultdict(float)
    on: Counter[str] = Counter()
    for r_idx, key, val in evs:
        if r_idx % 2 == 0:
            es[key] += val; en[key] += 1
        else:
            os[key] += val; on[key] += 1
    ks = [k for k in en if en[k] >= min_each and on[k] >= min_each]
    if len(ks) < 3:
        return None
    a = np.array([es[k] / en[k] for k in ks], dtype=np.float64)
    b = np.array([os[k] / on[k] for k in ks], dtype=np.float64)
    if np.std(a) < 1e-12 or np.std(b) < 1e-12:
        return None
    r = float(np.corrcoef(a, b)[0, 1])
    sb = 2.0 * r / (1.0 + r) if r > -1.0 else 0.0
    return round(r, 3), round(sb, 3), len(ks)


def _corr_pair(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 3:
        return None
    ax = np.array(xs, dtype=np.float64)
    ay = np.array(ys, dtype=np.float64)
    if np.std(ax) < 1e-12 or np.std(ay) < 1e-12:
        return None
    return round(float(np.corrcoef(ax, ay)[0, 1]), 3)


def compute_role_metrics(
    rallies: list[dict[str, Any]],
    box_matches: list[dict[str, Any]],
    pbp_rows: list[dict[str, Any]],
    mmr_key_to_idx: dict[str, int],
    display_names: dict[str, str],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Compute Spiker, Setter, and Libero out-of-fold ratings and telemetry."""
    check_invariants = len(rallies) >= INVARIANT_MIN_RALLIES
    vpm_map = {r["key"]: r for r in pbp_rows}
    rec_cutoff = (max(r["ts"] for r in rallies) - RECENT_WINDOW_DAYS * 86400.0) if rallies else 0.0

    box_setter: dict[str, dict[str, int]] = defaultdict(lambda: {"set": 0, "ast": 0})
    for m in box_matches:
        for pl in m["players"]:
            k = pl["key"]
            if not _is_human(k):
                continue
            box_setter[k]["set"] += int(pl["set"])
            box_setter[k]["ast"] += int(pl["ast"])

    sessions = sorted({r["session"] for r in rallies})
    sess_fold = {s: idx % N_FOLDS for idx, s in enumerate(sessions)}
    oof_std_epas = fit_std_markov_oof(rallies, sess_fold)
    desig_setters = _find_designated_setter_sessions(rallies)
    desig_spikers = _find_designated_spiker_sessions(rallies, desig_setters)

    p_rallies: Counter[str] = Counter()
    p_touches: Counter[str] = Counter()
    p_set_rallies: Counter[str] = Counter()
    p_set_touches: Counter[str] = Counter()
    p_lib_rallies: Counter[str] = Counter()
    p_lib_touches: Counter[str] = Counter()
    p_spk_rallies: Counter[str] = Counter()
    p_spk_touches: Counter[str] = Counter()
    p_names: dict[str, str] = {}
    p_set_blk_epa: dict[str, float] = defaultdict(float)
    p_set_blk_n: Counter[str] = Counter()
    p_spk_blk_epa: dict[str, float] = defaultdict(float)
    p_spk_blk_n: Counter[str] = Counter()

    lib_acc: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"fc_n": 0, "sr_n": 0, "dig_n": 0, "sum_delta": 0.0, "g3": 0, "clean": 0, "err": 0, "sc": 0, "blk_neut": 0}
    )
    set_acc: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"act": 0, "sets": 0, "dumps": 0, "dump_win": 0, "sum_delta": 0.0, "dump_delta": 0.0, "attable": 0, "err": 0, "tm_att": 0, "tm_kill": 0, "tm_err": 0, "rec_d": 0.0, "rec_n": 0}
    )
    spk_acc: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"att_n": 0, "spk_n": 0, "tip_n": 0, "sum_epa": 0.0, "true_kills": 0, "att_err": 0, "rec_d": 0.0, "rec_n": 0}
    )

    ev_lib_eff: list[tuple[int, str, float]] = []
    ev_lib_std: list[tuple[int, str, float]] = []
    ev_lib_sc: list[tuple[int, str, float]] = []

    ev_set_eff: list[tuple[int, str, float]] = []
    ev_set_std: list[tuple[int, str, float]] = []
    ev_set_attable: list[tuple[int, str, float]] = []
    att_pairs: list[tuple[int, str, str, tuple[Any, ...], float]] = []

    ev_spk_epa: list[tuple[int, str, float]] = []
    ev_spk_hit: list[tuple[int, str, float]] = []
    spk_arch_events: list[dict[str, Any]] = []
    set_arch_events: list[dict[str, Any]] = []

    overall_pg_cnt: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    overall_sg_cnt: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    v_pg_by_rally: list[dict[str, float]] = [{} for _ in rallies]
    v_sg_by_fold: dict[int, dict[str, float]] = {}
    rally_role_deltas: dict[tuple[int, int], tuple[str, float]] = {}

    for fold in range(N_FOLDS):
        tr_idx = [idx for idx, r in enumerate(rallies) if sess_fold[r["session"]] != fold]
        tr = [rallies[idx] for idx in tr_idx] if tr_idx else rallies
        tr_epas = [oof_std_epas[idx] for idx in tr_idx] if tr_idx else oof_std_epas
        cuts, v_pg_map, v_sg_map, e_lib, e_set = fit_role_fold(tr, fold, check_invariants, desig_setters)
        v_sg_by_fold[fold] = v_sg_map
        e_spk = fit_spiker_baseline(tr, tr_epas, desig_spikers)

        for r_idx, r in enumerate(rallies):
            if sess_fold[r["session"]] != fold:
                continue
            v_pg_by_rally[r_idx] = v_pg_map
            sess = r["session"]
            cs = r["contacts"]
            w = r["winner_side"]
            L = len(cs)
            std_epas = oof_std_epas[r_idx]
            is_rec = r["ts"] >= rec_cutoff
            block_ok = r.get("src", "archive") != "vbr"

            for k in set(r["team_pos"] + r["team_neg"]):
                if _is_human(k):
                    p_rallies[k] += 1
                    if (sess, k) in desig_setters:
                        p_set_rallies[k] += 1
                    else:
                        p_lib_rallies[k] += 1
                    if (sess, k) in desig_spikers:
                        p_spk_rallies[k] += 1

            for i, c in enumerate(cs):
                k = c.get("key")
                kind = c["kind"]
                side = c["side"]
                won = 1 if side == w else 0

                if is_libero_contact(cs, i):
                    g = pass_grade_dv(cs, i, w)
                    if not (g == "G_overpass_nt" and i == L - 1):
                        overall_pg_cnt[g][0] += won
                        overall_pg_cnt[g][1] += 1
                if is_setter_contact(c, sess, desig_setters):
                    sg = setter_grade(cs, i, w)
                    overall_sg_cnt[sg][0] += won
                    overall_sg_cnt[sg][1] += 1

                if not _is_human(k):
                    continue
                p_touches[k] += 1
                if (sess, k) in desig_setters:
                    p_set_touches[k] += 1
                else:
                    p_lib_touches[k] += 1
                if (sess, k) in desig_spikers:
                    p_spk_touches[k] += 1
                if c.get("name"):
                    p_names[k] = c["name"]

                if kind == "block" and block_ok:
                    if (sess, k) in desig_setters:
                        p_set_blk_epa[k] += std_epas[i]
                        p_set_blk_n[k] += 1
                    if (sess, k) in desig_spikers:
                        p_spk_blk_epa[k] += std_epas[i]
                        p_spk_blk_n[k] += 1

                if is_libero_contact(cs, i) and (sess, k) not in desig_setters:
                    pc = cs[i - 1]
                    g = pass_grade_dv(cs, i, w)
                    delta = v_pg_map[g] - e_lib(pc)
                    rally_role_deltas[(r_idx, i)] = ("lib", delta)
                    is_sr = pc["kind"] == "serve"
                    is_dig = pc["kind"] in HARD_DIG_INCOMING
                    is_sc = int(kind == "carom")
                    is_err = int(g == "G0_err")
                    is_clean = int(not is_err and not is_sc)
                    is_g3 = int(g == "G3_insys_att")

                    a = lib_acc[k]
                    a["fc_n"] += 1
                    a["sum_delta"] += delta
                    a["g3"] += is_g3
                    a["clean"] += is_clean
                    a["err"] += is_err
                    a["sc"] += is_sc
                    a["blk_neut"] += int(g == "G2_blk_neutral")
                    if is_sr:
                        a["sr_n"] += 1
                    if is_dig:
                        a["dig_n"] += 1

                    ev_lib_eff.append((r_idx, k, delta))
                    ev_lib_std.append((r_idx, k, std_epas[i]))
                    ev_lib_sc.append((r_idx, k, float(is_sc)))

                if is_setter_contact(c, sess, desig_setters):
                    sg = setter_grade(cs, i, w)
                    delta = v_sg_map[sg] - e_set(cs, i)
                    rally_role_deltas[(r_idx, i)] = ("set", delta)
                    is_dump = kind in SETTER_OFFENSE_KINDS
                    is_attable = int(sg in ("S_att", "D_win", "D_alive"))
                    is_err = int(sg in ("S_err", "D_err"))

                    sa = set_acc[k]
                    sa["act"] += 1
                    sa["sum_delta"] += delta
                    sa["attable"] += is_attable
                    sa["err"] += is_err
                    if is_rec:
                        sa["rec_d"] += delta; sa["rec_n"] += 1
                    if is_dump:
                        sa["dumps"] += 1
                        sa["dump_delta"] += delta
                        if sg == "D_win":
                            sa["dump_win"] += 1
                    else:
                        sa["sets"] += 1
                        if i + 1 < L:
                            nc = cs[i + 1]
                            if nc["side"] == side and nc["kind"] in ATTACK_KINDS:
                                sa["tm_att"] += 1
                                rem = cs[i + 2 :]
                                opp_after = [x for x in rem if x["side"] != side]
                                same_after = [x for x in rem if x["side"] == side]
                                is_tm_blk = len(rem) == 1 and rem[0]["side"] != side and rem[0]["kind"] == "block" and side != w
                                if len(same_after) == 0 and len(opp_after) <= 1 and side == w:
                                    sa["tm_kill"] += 1
                                elif (len(rem) == 0 and side != w) or is_tm_blk:
                                    sa["tm_err"] += 1
                                hk = nc.get("key")
                                if nc["kind"] in SPIKER_KINDS and _is_human(hk) and i > 0:
                                    pc = cs[i - 1]
                                    ctx = (pc["side"] == side, pc["kind"], power_bin(pc, cuts))
                                    att_pairs.append((r_idx, k, hk, ctx, std_epas[i + 1]))

                    ev_set_eff.append((r_idx, k, delta))
                    ev_set_std.append((r_idx, k, std_epas[i]))
                    ev_set_attable.append((r_idx, k, float(is_attable)))
                    set_arch_events.append({
                        "key": k, "r_idx": r_idx, "delta": float(delta), "label": float(is_attable),
                        **am.style_features(cs, i, is_rec, r.get("mode") == "5v5"),
                    })

                if kind in SPIKER_KINDS and (sess, k) in desig_spikers:
                    rem = cs[i + 1 :]
                    opp_after = [x for x in rem if x["side"] != side]
                    same_after = [x for x in rem if x["side"] == side]
                    is_tk = int(len(same_after) == 0 and len(opp_after) <= 1 and side == w)
                    is_stuff_blk = len(rem) == 1 and rem[0]["side"] != side and rem[0]["kind"] == "block" and side != w
                    is_ae = int((len(rem) == 0 and side != w) or is_stuff_blk)
                    delta_spk = std_epas[i] - e_spk(cs, i)
                    rally_role_deltas[(r_idx, i)] = ("spk", delta_spk)
                    ska = spk_acc[k]
                    ska["att_n"] += 1
                    if kind == "attack":
                        ska["spk_n"] += 1
                    elif kind == "tip":
                        ska["tip_n"] += 1
                    ska["sum_epa"] += delta_spk
                    ska["true_kills"] += is_tk
                    ska["att_err"] += is_ae
                    if is_rec:
                        ska["rec_d"] += delta_spk; ska["rec_n"] += 1
                    ev_spk_epa.append((r_idx, k, delta_spk))
                    ev_spk_hit.append((r_idx, k, float(is_tk - is_ae)))
                    spk_arch_events.append({
                        "key": k, "r_idx": r_idx, "delta": float(delta_spk), "label": float(is_tk - is_ae),
                        **am.style_features(cs, i, is_rec, r.get("mode") == "5v5"),
                    })

    spk_arch = am.fit_archetype(spk_arch_events, "spiker")
    set_arch = am.fit_archetype(set_arch_events, "setter")
    spk_arch_rel = am.split_half_reliability(spk_arch_events, "spiker")
    set_arch_rel = am.split_half_reliability(set_arch_events, "setter")
    spk_ref = {k: 100.0 * spk_acc[k]["sum_epa"] / (spk_acc[k]["att_n"] + ROLE_EFF_SHRINK)
               for k in spk_arch["ratings"] if spk_acc[k]["att_n"] >= 20}
    set_ref = {k: 100.0 * set_acc[k]["sum_delta"] / (set_acc[k]["act"] + ROLE_EFF_SHRINK)
               for k in set_arch["ratings"] if set_acc[k]["act"] >= 35}
    spk_arch["ratings"], spk_arch["se"] = am.scale_to_reference(spk_arch["ratings"], spk_arch["se"], spk_ref)
    set_arch["ratings"], set_arch["se"] = am.scale_to_reference(set_arch["ratings"], set_arch["se"], set_ref)

    lib_eng = lm.compute_libero_engine(
        rallies, sess_fold, desig_setters, desig_spikers, v_sg_by_fold,
        rec_cutoff, check_invariants, is_libero_contact, pass_grade_dv,
        setter_grade, rally_role_deltas,
    )
    lib_eng_players = lib_eng["players"]
    lib_eng_meta = lib_eng["meta"]
    lib_eng_rel = lib_eng["rel"]

    mean_lib_oof = float(np.mean([e[2] for e in ev_lib_eff])) * 100.0 if ev_lib_eff else 0.0
    mean_set_oof = float(np.mean([e[2] for e in ev_set_eff])) * 100.0 if ev_set_eff else 0.0
    mean_spk_oof = float(np.mean([e[2] for e in ev_spk_epa])) * 100.0 if ev_spk_epa else 0.0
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
            act = sa["act"]
            s_nr = int(p_set_rallies[k])
            s_nt = int(p_set_touches[k])
            s_eff = 100.0 * sa["sum_delta"] / (act + ROLE_EFF_SHRINK)
            s_eff_raw = 100.0 * sa["sum_delta"] / act
            s_vpm = 100.0 * sa["sum_delta"] / (s_nr + ROLE_VPM_SHRINK)
            set_share = 100.0 * act / max(1, s_nt)
            bs = box_setter.get(k, {"set": 0, "ast": 0})
            box_ast_pct = (100.0 * bs["ast"] / bs["set"]) if bs["set"] >= 10 else None
            tm_hit = ((sa["tm_kill"] - sa["tm_err"]) / sa["tm_att"]) if sa["tm_att"] > 0 else None
            dump_100 = (100.0 * sa["dump_delta"] / sa["dumps"]) if sa["dumps"] > 0 else None
            dump_win_pct = (100.0 * sa["dump_win"] / sa["dumps"]) if sa["dumps"] >= 5 else None
            qual_s = bool(s_nr >= SET_QUAL_MIN_RALLIES and act >= SET_QUAL_MIN_ACT)
            is_prim_s = bool((s_nr / max(1, nr)) >= 0.50)
            set_blk_epa_100r = _clean_num(100.0 * p_set_blk_epa[k] / s_nr, 2)
            rec_s_eff = (100.0 * sa["rec_d"] / (sa["rec_n"] + ROLE_EFF_SHRINK)) if sa["rec_n"] >= 5 else None
            s_arch = set_arch["ratings"].get(k)
            setter_items.append((
                qual_s, s_arch if s_arch is not None else s_eff,
                [
                    name, sid4, mmr_idx, int(is_prim_s), int(qual_s), s_nr, act, sa["dumps"],
                    _clean_num(sa["sum_delta"], 4), _clean_num(s_eff_raw, 2), _clean_num(s_vpm, 2),
                    _clean_num(set_share, 1), _clean_num(act / s_nr, 3),
                    _clean_num(100.0 * sa["attable"] / act, 1), _clean_num(100.0 * sa["err"] / act, 1),
                    _clean_num(tm_hit, 3), sa["tm_att"],
                    _clean_num(box_ast_pct, 1), bs["ast"], bs["set"],
                    _clean_num(vpm, 2), _clean_num(dump_100, 2),
                    set_blk_epa_100r, p_set_blk_n[k], _clean_num(rec_s_eff, 2), sa["rec_n"],
                    _clean_num(s_arch, 4), _clean_num(set_arch["se"].get(k), 4),
                    _clean_num(set_arch["lambdas"].get(k), 4), set_arch["clusters"].get(k, -1),
                    _clean_num(dump_win_pct, 1), sa["dump_win"],
                ],
            ))

        la = lib_acc[k]
        lp = lib_eng_players.get(k)
        if la["fc_n"] > 0 and p_lib_rallies[k] > 0 and lp is not None:
            fcn = la["fc_n"]
            l_nr = int(p_lib_rallies[k])
            l_nt = int(p_lib_touches[k])
            l_eff = lp["l_eff"]
            l_vpm = lm.OAA_SCALE_DEFAULT * 100.0 * lp["h1_sum"] / (l_nr + ROLE_VPM_SHRINK)
            sr_eff = lp["sr_oaa"]
            dig_eff = lp["dig_oaa"]
            cov_oaa = lp["cov_oaa"]
            sec_n = lp["sec_n"]
            sec_eff = lp["sec_eff"]
            qual_l = bool(l_nr >= lm.LIB_QUAL_MIN_RALLIES and fcn >= lm.LIB_QUAL_MIN_FC)
            lib_by_k[k] = {
                "qualified": qual_l, "fc_n": fcn,
                "l_eff": _clean_num(l_eff, 2), "sr_eff": _clean_num(sr_eff, 2), "dig_eff": _clean_num(dig_eff, 2),
            }
            if fcn >= lm.LIB_MIN_FC:
                fc_share = 100.0 * fcn / max(1, l_nt)
                spk_att_k = spk_acc[k]["att_n"]
                is_prim_l = bool(
                    (lp["pure_lib_rallies"] / max(1, l_nr)) >= lm.PRIMARY_PURE_RAL_SHARE
                    or fcn >= lm.PRIMARY_FC_TO_SPK_RATIO * spk_att_k
                )
                libero_items.append((
                    qual_l, l_eff,
                    [
                        name, sid4, mmr_idx, int(is_prim_l), int(qual_l), l_nr, fcn, la["sr_n"], la["dig_n"],
                        _clean_num(lp["h1_sum"], 4), _clean_num(l_eff, 2),
                        _clean_num(l_vpm, 2),
                        _clean_num(sr_eff, 2), _clean_num(dig_eff, 2),
                        _clean_num(fc_share, 1), _clean_num(fcn / l_nr, 3),
                        _clean_num(100.0 * la["g3"] / fcn, 1), _clean_num(100.0 * la["clean"] / fcn, 1),
                        _clean_num(100.0 * la["err"] / fcn, 1), _clean_num(100.0 * la["sc"] / fcn, 1),
                        _clean_num(vpm, 2), _clean_num(lp["rec_eff"], 2), lp["rec_n"],
                        _clean_num(100.0 * la["blk_neut"] / fcn, 1),
                        sec_n, _clean_num(100.0 * sec_n / max(1, l_nt), 1),
                        _clean_num(sec_n / l_nr, 3), _clean_num(sec_eff, 2),
                        _clean_num(lp["sec_atk_pct"], 1),
                        lp["opp_n"], _clean_num(cov_oaa, 2), _clean_num(lp["rapm_adj"], 2),
                        _clean_num(lp["h1_scaled"], 2), lp["sr_opp_n"], lp["dig_opp_n"],
                    ],
                ))

        ska = spk_acc[k]
        if ska["att_n"] >= 20 and p_spk_rallies[k] > 0:
            attn = ska["att_n"]
            k_nr = int(p_spk_rallies[k])
            k_nt = int(p_spk_touches[k])
            a_eff = 100.0 * ska["sum_epa"] / (attn + ROLE_EFF_SHRINK)
            a_eff_raw = 100.0 * ska["sum_epa"] / attn
            a_vpm = 100.0 * ska["sum_epa"] / (k_nr + ROLE_VPM_SHRINK)
            att_share = 100.0 * attn / max(1, k_nt)
            true_hit = (ska["true_kills"] - ska["att_err"]) / attn
            qual_k = bool(k_nr >= SPK_QUAL_MIN_RALLIES and attn >= SPK_QUAL_MIN_ATT)
            is_prim_k = bool((k_nr / max(1, nr)) >= 0.50)
            spk_blk_epa = _clean_num(100.0 * p_spk_blk_epa[k] / k_nr, 2)
            rec_a_eff = (100.0 * ska["rec_d"] / (ska["rec_n"] + ROLE_EFF_SHRINK)) if ska["rec_n"] >= 5 else None
            a_arch = spk_arch["ratings"].get(k)
            spiker_items.append((
                qual_k, a_eff,
                [
                    name, sid4, mmr_idx, int(is_prim_k), int(qual_k), k_nr, attn, ska["spk_n"], ska["tip_n"],
                    _clean_num(ska["sum_epa"], 4), _clean_num(a_eff_raw, 2), _clean_num(a_vpm, 2),
                    _clean_num(att_share, 1), _clean_num(attn / k_nr, 3), _clean_num(true_hit, 3),
                    _clean_num(100.0 * ska["true_kills"] / attn, 1), _clean_num(100.0 * ska["att_err"] / attn, 1),
                    _clean_num(100.0 * ska["tip_n"] / attn, 1), spk_blk_epa, p_spk_blk_n[k],
                    _clean_num(o_vpm, 2), _clean_num(vpm, 2), _clean_num(rec_a_eff, 2), ska["rec_n"],
                    _clean_num(a_arch, 4), _clean_num(spk_arch["se"].get(k), 4),
                    _clean_num(spk_arch["lambdas"].get(k), 4), spk_arch["clusters"].get(k, -1),
                ],
            ))

    setter_items.sort(key=lambda x: (not x[0], -x[1]))
    libero_items.sort(key=lambda x: (not x[0], -x[1]))
    spiker_items.sort(key=lambda x: (not x[0], -x[1]))

    setters = [x[2] for x in setter_items]
    liberos = [x[2] for x in libero_items]
    spikers = [x[2] for x in spiker_items]

    qual_pbp = [r for r in pbp_rows if r.get("is_qual")]
    qual_lib = [r for r in qual_pbp if r["key"] in lib_by_k and lib_by_k[r["key"]]["qualified"]]

    rel_specs = [
        ("Spiker Attack EPA (A-Eff)", split_half_corr(ev_spk_epa, 15), "spk"),
        ("Spiker TrueHit%", split_half_corr(ev_spk_hit, 15), "spk"),
        ("Spiker Archetype EB (New)", spk_arch_rel, "spk"),
        ("OAA + Def-RAPM L-Eff (New)", lib_eng_rel["h4"], "lib"),
        ("Two-Way OAA Prior", lib_eng_rel["h1"], "lib"),
        ("Floor Dig-OAA", lib_eng_rel["dig_oaa"], "lib"),
        ("Serve-Receive SR-OAA", lib_eng_rel["sr_oaa"], "lib"),
        ("Coverage Saves (Cov-OAA)", lib_eng_rel["cov_oaa"], "lib"),
        ("Libero 2nd-Touch (Non-Setter)", lib_eng_rel["sec_ns"], "lib"),
        ("Carom %", split_half_corr(ev_lib_sc, 15), "lib"),
        ("Old Pass-Grade L-Eff (Old)", split_half_corr(ev_lib_eff, 15), "old"),
        ("1-Step Markov FC (Old)", split_half_corr(ev_lib_std, 15), "old"),
        ("Setter Archetype EB (New)", set_arch_rel, "set"),
        ("Set Delivery S-Eff (Legacy)", split_half_corr(ev_set_eff, 15), "set"),
        ("1-Step Markov Set (Old)", split_half_corr(ev_set_std, 15), "old"),
        ("Attackable Set %", split_half_corr(ev_set_attable, 15), "set"),
        ("Hitter-Adj Ridge (Rej.)", am.hitter_adj_ridge_split_half(att_pairs, alpha=30.0), "rej"),
    ]
    rel = [[lbl, res[0], res[1], res[2], grp] for lbl, res, grp in rel_specs if res is not None]

    pass_ladder = [
        [g, overall_pg_cnt[g][1], round(100.0 * overall_pg_cnt[g][0] / overall_pg_cnt[g][1], 1)]
        for g in ("G3_insys_att", "G2_insys_tip", "G_overpass_nt", "G1_carom_alive", "G1_oos", "G2_blk_neutral", "G2_set_neutral", "G0_err")
        if overall_pg_cnt[g][1] > 0
    ]
    set_ladder = [
        [g, overall_sg_cnt[g][1], round(100.0 * overall_sg_cnt[g][0] / overall_sg_cnt[g][1], 1)]
        for g in ("D_win", "S_overpass", "S_att", "D_alive", "S_reset", "S_tip", "S_oos", "S_err", "D_err")
        if overall_sg_cnt[g][1] > 0
    ]

    return {
        "meta": {
            "total_rallies": len(rallies), "setter_events_human": len(ev_set_eff),
            "libero_events_human": len(ev_lib_eff), "spiker_events_human": len(ev_spk_epa),
            "spiker_qualified_n": sum(1 for r in spikers if r[4] == 1),
            "spiker_primary_qualified_n": sum(1 for r in spikers if r[4] == 1 and r[3] == 1),
            "setter_qualified_n": sum(1 for r in setters if r[4] == 1),
            "setter_primary_qualified_n": sum(1 for r in setters if r[4] == 1 and r[3] == 1),
            "libero_qualified_n": sum(1 for r in liberos if r[4] == 1),
            "libero_primary_qualified_n": sum(1 for r in liberos if r[4] == 1 and r[3] == 1),
            "libero_2nd_qualified_n": sum(1 for r in liberos if r[4] == 1 and r[24] >= SECOND_TOUCH_MIN_N),
            "mean_human_lib_delta_100": lib_eng_meta["mean_threat_res_100"],
            "mean_human_set_delta_100": round(mean_set_oof, 3),
            "mean_human_spk_delta_100": round(mean_spk_oof, 3),
            "spk_sigma": round(float(np.std([e[2] for e in ev_spk_epa])) * 100.0, 2) if ev_spk_epa else 25.0,
            "set_sigma": round(float(np.std([e[2] for e in ev_set_eff])) * 100.0, 2) if ev_set_eff else 18.0,
            "lib_sigma": lib_eng_meta["lib_opp_sigma"],
            "lib2_sigma": lib_eng_meta["lib2_sigma"],
            "lib2_events_human": lib_eng_meta["lib2_events_human"],
            "sr_sigma": lib_eng_meta["sr_opp_sigma"],
            "dig_sigma": lib_eng_meta["dig_opp_sigma"],
            "libero_threats_n": lib_eng_meta["libero_threats_n"],
            "libero_oaa_scale": lib_eng_meta["libero_oaa_scale"],
            "libero_opp_shrink": lib_eng_meta["libero_opp_shrink"],
            "mean_sec_ns_100": lib_eng_meta["mean_sec_ns_100"],
            "spk_arch_k": spk_arch["k"], "set_arch_k": set_arch["k"],
            "l_eff_vs_sideout_rapm": _corr_pair([lib_by_k[r["key"]]["l_eff"] for r in qual_lib], [float(r["side_rapm"]) for r in qual_lib]),
        },
        "pass_ladder": pass_ladder, "set_ladder": set_ladder, "rel": rel,
        "spikers": spikers, "setters": setters, "liberos": liberos,
    }, {
        "sess_fold": sess_fold, "oof_std_epas": oof_std_epas, "v_pg_by_rally": v_pg_by_rally,
        "rally_role_deltas": rally_role_deltas, "p_rallies": p_rallies, "p_names": p_names,
    }
