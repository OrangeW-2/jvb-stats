"""Columnar binary PBP store, precomputed VBR snap derivations, and persistent build caches.

Stores three self-validating artifacts inside Silver SQLite (`vbr_derived` and `corpus_cache`
tables, backward-compatible with `schema_version = 1`):
  1. `vbr_derived`: per-seed precomputed serve-receive snap tuples and setter-error snap tags,
     eliminating full 300 MB `vbr_replays.snaps_json` scans on routine builds.
  2. `corpus_cache['pbp_packed_v1']`: zstd-compressed columnar NumPy arrays for all allowed
     PBP rallies, incrementally patched per changed `pbp_sessions` key and identity-relinked
     at load time (~0.08s load vs ~17.7s SQLite JSON parse + filter + sort + pack).
  3. `corpus_cache['diag_cache_v1']` & `corpus_cache['warm_weights_v1']`: diagnostic cadence
     cache (CV / split-half reliability) and warm-start weight vectors for fast CG/IRLS/L-BFGS.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import pathlib
import re
import sqlite3
import struct
import time
from typing import Any

import numpy as np
import zstandard as zstd

import pbp_arrays as pa

_PACK_MAGIC = b"JVBPACK1"
_PACK_VER = "pbp_packed_v1"
_DIAG_CACHE_KEY = "diag_cache_v1"
_WARM_WEIGHTS_KEY = "warm_weights_v1"
_ZSTD_LEVEL = 3
_MAX_INCR_SESS = 250
_SQL_CHUNK = 800
_STEAMID_RE = re.compile(r"7656119\d{10}")
_SERR_TO_ID = {"whiff": 1, "bad": 2, "fault": 3}

_CACHE_TABLES_SQL = """
CREATE TABLE IF NOT EXISTS vbr_derived (
    seed INTEGER PRIMARY KEY,
    snap_len INTEGER NOT NULL,
    snap_ver INTEGER NOT NULL,
    srv_snaps_json TEXT NOT NULL,
    serr_tags_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS corpus_cache (
    key TEXT PRIMARY KEY,
    ver TEXT NOT NULL,
    meta_json TEXT NOT NULL,
    blob BLOB NOT NULL
);
"""

# (attr, storage_dtype, runtime_dtype, scope: 'r' | 'c')
_ARRAY_SPEC: tuple[tuple[str, str, str, str], ...] = (
    ("r_lens", "int32", "int32", "r"),
    ("r_win", "int8", "int8", "r"),
    ("r_ts", "float64", "float64", "r"),
    ("r_is_5v5", "uint8", "bool", "r"),
    ("r_is_vbr", "uint8", "bool", "r"),
    ("r_block_ok", "uint8", "bool", "r"),
    ("r_sess", "int32", "int32", "r"),
    ("r_reason_id", "int32", "int32", "r"),
    ("r_z_pos_sgn", "int8", "int8", "r"),
    ("r_z_flip", "int8", "int8", "r"),
    ("r_hw", "float32", "float64", "r"),
    ("r_hl", "float32", "float64", "r"),
    ("r_fx", "float32", "float64", "r"),
    ("r_fz", "float32", "float64", "r"),
    ("n_m", "int32", "int32", "r"),
    ("r_seed", "int64", "int64", "r"),
    ("r_orig_idx", "int32", "int32", "r"),
    ("tp_pad", "int32", "int32", "r"),
    ("tn_pad", "int32", "int32", "r"),
    ("tp_len_pad", "int32", "int32", "r"),
    ("tn_len_pad", "int32", "int32", "r"),
    ("r_srv_snap_ok", "uint8", "bool", "r"),
    ("r_srv_dive", "uint8", "bool", "r"),
    ("r_srv_2dive", "uint8", "bool", "r"),
    ("r_srv_move", "float32", "float64", "r"),
    ("r_serr_tag", "int8", "int8", "r"),
    ("c_kind", "int8", "int32", "c"),
    ("c_side", "int8", "int8", "c"),
    ("c_touch", "int8", "int32", "c"),
    ("c_pow", "float32", "float64", "c"),
    ("c_is_flt", "uint8", "bool", "c"),
    ("c_pid", "int32", "int32", "c"),
    ("c_t", "float32", "float64", "c"),
    ("c_px", "float32", "float64", "c"),
    ("c_py", "float32", "float64", "c"),
    ("c_pz", "float32", "float64", "c"),
    ("c_vx", "float32", "float64", "c"),
    ("c_vy", "float32", "float64", "c"),
    ("c_vz", "float32", "float64", "c"),
)


def ensure_cache_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(_CACHE_TABLES_SQL)


def _dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _rid_num(rid: str) -> int:
    idx = rid.rfind("#")
    if idx < 0:
        return 0
    try:
        return int(rid[idx + 1 :])
    except ValueError:
        return 0


def _is_allowed_rally(r: dict[str, Any]) -> bool:
    mode = r.get("mode", "")
    n = 4 if mode == "4v4" else (5 if mode == "5v5" else 0)
    if not n:
        return False
    tp = r.get("team_pos") or ()
    tn = r.get("team_neg") or ()
    return (
        tp.count(pa.CPU_KEY) + max(0, n - len(tp)) <= 1
        and tn.count(pa.CPU_KEY) + max(0, n - len(tn)) <= 1
    )


def compute_vbr_derived_for_rallies(
    rallies: list[dict[str, Any]],
    snaps: list[list[Any]],
    has_spatial: int,
) -> tuple[dict[str, list[Any]], dict[str, str]]:
    """Extract compact per-contact-time serve-snap and setter-error-tag maps from one VBR replay."""
    import serve_snaps
    import vbr_snaps

    srv_map: dict[str, list[Any]] = {}
    serr_map: dict[str, str] = {}
    if not snaps or not rallies:
        return srv_map, serr_map
    ts_list = [float(sn[0]) for sn in snaps]
    for r in rallies:
        cs = r.get("contacts") or ()
        if not cs:
            continue
        c0 = cs[0]
        if c0.get("kind") == "serve" and c0.get("t") is not None:
            tup = serve_snaps.extract_serve_snap_tuple(cs, snaps, ts_list)
            if tup is not None:
                mv = None if not math.isfinite(tup[2]) else round(float(tup[2]), 3)
                srv_map[f"{float(c0['t']):.3f}"] = [int(tup[0]), int(tup[1]), mv]
        if has_spatial >= 2 and len(cs) >= 2:
            last = cs[-1]
            if (
                last.get("kind") == "set"
                and last.get("touch_no") == 2
                and int(last["side"]) != int(r.get("winner_side", 0))
                and last.get("t") is not None
                and str(r.get("reason") or "") not in pa.SET_FAULT_REASONS
            ):
                tag = vbr_snaps.classify_setter_err_snap(r, last, snaps, ts_list)
                if tag is not None:
                    serr_map[f"{float(last['t']):.3f}"] = tag
    return srv_map, serr_map


def upsert_vbr_derived_for_seed(
    conn: sqlite3.Connection,
    seed: int,
    rallies: list[dict[str, Any]],
    snaps_json: str | None,
    has_spatial: int,
) -> bool:
    """Compute and upsert `vbr_derived` for one spatial VBR seed if newer/richer."""
    if not seed or has_spatial < 1 or not snaps_json:
        return False
    ensure_cache_tables(conn)
    snaps = json.loads(snaps_json)
    if not snaps:
        return False
    snap_len = len(snaps)
    prev = conn.execute(
        "SELECT snap_len, snap_ver FROM vbr_derived WHERE seed = ?", (int(seed),)
    ).fetchone()
    if prev is not None and int(prev[0]) >= snap_len and int(prev[1]) >= int(has_spatial):
        return False
    srv_map, serr_map = compute_vbr_derived_for_rallies(rallies, snaps, int(has_spatial))
    conn.execute(
        "INSERT OR REPLACE INTO vbr_derived (seed, snap_len, snap_ver, srv_snaps_json, serr_tags_json) "
        "VALUES (?, ?, ?, ?, ?)",
        (int(seed), snap_len, int(has_spatial), _dumps(srv_map), _dumps(serr_map)),
    )
    return True


def backfill_vbr_derived(conn: sqlite3.Connection) -> dict[str, int]:
    """Backfill `vbr_derived` for any spatial VBR replay not yet indexed."""
    ensure_cache_tables(conn)
    cols = {row[1] for row in conn.execute("PRAGMA table_info(vbr_replays)")}
    if "snaps_json" not in cols or "has_spatial" not in cols:
        return {"updated": 0, "skipped": 0}
    existing = {
        int(sd): (int(sl), int(sv))
        for sd, sl, sv in conn.execute("SELECT seed, snap_len, snap_ver FROM vbr_derived").fetchall()
    }
    # Fast metadata scan first (does NOT read snaps_json overflow pages for already-indexed seeds).
    cand_rows = conn.execute(
        "SELECT replay_key, meta_json, has_spatial, LENGTH(snaps_json) "
        "FROM vbr_replays WHERE has_spatial >= 1 AND snaps_json IS NOT NULL"
    ).fetchall()
    best_by_seed: dict[int, tuple[int, int, str]] = {}
    for rk, mj, hs, slen_bytes in cand_rows:
        meta = json.loads(mj)
        if int(meta.get("team_size") or 0) not in (4, 5):
            continue
        sd = int(meta.get("match_seed") or 0)
        if not sd:
            continue
        hs_i = int(hs or 0)
        sb_i = int(slen_bytes or 0)
        prev = best_by_seed.get(sd)
        if prev is None or (hs_i, sb_i) > (prev[0], prev[1]):
            best_by_seed[sd] = (hs_i, sb_i, str(rk))

    todo: list[tuple[int, str, int]] = []
    skipped = 0
    for sd, (hs_i, _sb_i, rk) in best_by_seed.items():
        ex = existing.get(sd)
        if ex is not None and ex[1] >= hs_i and ex[0] > 0:
            skipped += 1
            continue
        todo.append((sd, rk, hs_i))

    if not todo:
        return {"updated": 0, "skipped": skipped}

    updated = 0
    for off in range(0, len(todo), 200):
        chunk = todo[off : off + 200]
        rks = [x[1] for x in chunk]
        skeys = [f"seed:{x[0]}" for x in chunk]
        ph_r = ",".join("?" * len(rks))
        snaps_by_rk = {
            str(rk): sj
            for rk, sj in conn.execute(
                f"SELECT replay_key, snaps_json FROM vbr_replays WHERE replay_key IN ({ph_r})", rks
            ).fetchall()
            if sj
        }
        ph_s = ",".join("?" * len(skeys))
        rallies_by_sk: dict[str, list[dict[str, Any]]] = {}
        for sk, rj in conn.execute(
            f"SELECT session_key, rally_json FROM pbp_rallies WHERE session_key IN ({ph_s}) ORDER BY session_key, rally_idx",
            skeys,
        ).fetchall():
            rallies_by_sk.setdefault(str(sk), []).append(json.loads(rj))
        rows_out = []
        for sd, rk, hs_i in chunk:
            sj = snaps_by_rk.get(rk)
            rs = rallies_by_sk.get(f"seed:{sd}")
            if not sj or not rs:
                continue
            snaps = json.loads(sj)
            if not snaps:
                continue
            srv_map, serr_map = compute_vbr_derived_for_rallies(rs, snaps, hs_i)
            rows_out.append((sd, len(snaps), hs_i, _dumps(srv_map), _dumps(serr_map)))
        if rows_out:
            conn.executemany(
                "INSERT OR REPLACE INTO vbr_derived (seed, snap_len, snap_ver, srv_snaps_json, serr_tags_json) "
                "VALUES (?, ?, ?, ?, ?)",
                rows_out,
            )
            updated += len(rows_out)
    return {"updated": updated, "skipped": skipped}


def _extract_pid_names(p: pa.PackedRallies) -> list[str]:
    names = [""] * p.n_pid
    if not p.n_c or not p.flat_contacts:
        return names
    c_pid = p.c_pid
    flat_cs = p.flat_contacts
    for ci in range(p.n_c):
        pid = int(c_pid[ci])
        if pid < 0 or names[pid]:
            continue
        cn = str(flat_cs[ci].get("name") or "").strip()
        if cn and not _STEAMID_RE.fullmatch(cn):
            names[pid] = cn
    return names


def _attach_vbr_derived_arrays(p: pa.PackedRallies, derived_by_seed: dict[int, tuple[int, dict, dict]]) -> None:
    """Populate `r_srv_snap_*` and `r_serr_tag` arrays on `PackedRallies` from `vbr_derived` map."""
    n_r = p.n_r
    ok = np.zeros(n_r, dtype=bool)
    d1 = np.zeros(n_r, dtype=bool)
    d2 = np.zeros(n_r, dtype=bool)
    mv = np.full(n_r, np.nan, dtype=np.float64)
    st = np.zeros(n_r, dtype=np.int8)
    if n_r and derived_by_seed:
        r_seed = p.r_seed
        r_starts = p.r_starts
        r_ends = p.r_ends
        r_lens = p.r_lens
        r_win = p.r_win
        r_rid = p.r_reason_id
        c_kind = p.c_kind
        c_touch = p.c_touch
        c_side = p.c_side
        c_t = p.c_t
        srv_id = p.kind_to_id.get("serve", -1)
        set_id = p.kind_to_id.get("set", -1)
        fault_rids = {i for i, rn in enumerate(p.r_reason_names) if rn in pa.SET_FAULT_REASONS}
        for ri in np.flatnonzero(r_seed > 0).tolist():
            dent = derived_by_seed.get(int(r_seed[ri]))
            if dent is None:
                continue
            sver, srv_map, serr_map = dent
            rl = int(r_lens[ri])
            if rl <= 0:
                continue
            c0 = int(r_starts[ri])
            if srv_map and int(c_kind[c0]) == srv_id and math.isfinite(float(c_t[c0])):
                val = srv_map.get(f"{float(c_t[c0]):.3f}")
                if val is not None:
                    ok[ri] = True
                    d1[ri] = bool(val[0])
                    d2[ri] = bool(val[1])
                    mv[ri] = float("nan") if val[2] is None else float(val[2])
            if sver >= 2 and rl >= 2:
                cl = int(r_ends[ri]) - 1
                if int(c_kind[cl]) == set_id and int(c_touch[cl]) == 2 and int(c_side[cl]) != int(r_win[ri]):
                    if int(r_rid[ri]) in fault_rids:
                        st[ri] = 3
                    elif serr_map and math.isfinite(float(c_t[cl])):
                        tg = serr_map.get(f"{float(c_t[cl]):.3f}")
                        if tg in _SERR_TO_ID:
                            st[ri] = _SERR_TO_ID[tg]
    p.r_srv_snap_ok = ok
    p.r_srv_dive = d1
    p.r_srv_2dive = d2
    p.r_srv_move = mv
    p.r_serr_tag = st


def _pack_rallies_for_cache(rallies: list[dict[str, Any]], derived_by_seed: dict[int, tuple[int, dict, dict]]) -> pa.PackedRallies:
    p = pa.pack_rallies(rallies, include_spatial=False)
    n_r = p.n_r
    p.r_seed = np.fromiter((int(r["seed"]) if r.get("seed") is not None else -1 for r in rallies), dtype=np.int64, count=n_r)
    p.r_orig_idx = np.fromiter((_rid_num(str(r.get("rally_id") or "")) for r in rallies), dtype=np.int32, count=n_r)
    p.pid_names = _extract_pid_names(p)
    _attach_vbr_derived_arrays(p, derived_by_seed)
    p.rallies = []
    p.flat_contacts = []
    return p


def serialize_packed_pbp(
    p: pa.PackedRallies,
    sess_sigs: dict[str, list[int]],
    sess_key_by_name: dict[str, str],
    derived_sig: str,
) -> bytes:
    """Serialize core columnar `PackedRallies` arrays to a versioned zstd binary blob."""
    bufs: list[bytes] = []
    arr_meta: list[list[Any]] = []
    for attr, st_dt, _rt_dt, _sc in _ARRAY_SPEC:
        arr = np.ascontiguousarray(getattr(p, attr), dtype=np.dtype(st_dt))
        raw = arr.tobytes()
        arr_meta.append([attr, st_dt, list(arr.shape), len(raw)])
        bufs.append(raw)
    hdr = {
        "ver": _PACK_VER,
        "n_r": int(p.n_r),
        "n_c": int(p.n_c),
        "cpu_pid": int(p.cpu_pid),
        "sess_names": list(p.sess_names),
        "sess_sigs": sess_sigs,
        "sess_key_by_name": sess_key_by_name,
        "derived_sig": derived_sig,
        "r_reason_names": list(p.r_reason_names),
        "kinds": list(p.kinds),
        "pid_keys": list(p.pid_keys),
        "pid_names": list(p.pid_names or ([""] * p.n_pid)),
        "arrays": arr_meta,
    }
    hdr_b = _dumps(hdr).encode("utf-8")
    payload = _PACK_MAGIC + struct.pack("<I", len(hdr_b)) + hdr_b + b"".join(bufs)
    return zstd.ZstdCompressor(level=_ZSTD_LEVEL).compress(payload)


def deserialize_packed_pbp(blob: bytes) -> tuple[pa.PackedRallies, dict[str, Any]]:
    """Deserialize `pbp_packed_v1` zstd blob into a `PackedRallies` object (pre-finalize)."""
    raw = zstd.ZstdDecompressor().decompress(blob)
    if not raw.startswith(_PACK_MAGIC):
        raise ValueError("Invalid pbp_packed_v1 magic header")
    hdr_len = struct.unpack("<I", raw[8:12])[0]
    hdr = json.loads(raw[12 : 12 + hdr_len].decode("utf-8"))
    if hdr.get("ver") != _PACK_VER:
        raise ValueError(f"Unsupported pbp_packed version: {hdr.get('ver')!r}")
    rt_map = {attr: rt_dt for attr, _st_dt, rt_dt, _sc in _ARRAY_SPEC}
    p = pa.PackedRallies()
    p.rallies = []
    p.flat_contacts = []
    p.n_r = int(hdr["n_r"])
    p.n_c = int(hdr["n_c"])
    p.cpu_pid = int(hdr["cpu_pid"])
    p.sess_names = list(hdr["sess_names"])
    p.r_reason_names = list(hdr["r_reason_names"])
    p.kinds = list(hdr["kinds"])
    p.kind_to_id = {k: i for i, k in enumerate(p.kinds)}
    p.pid_keys = list(hdr["pid_keys"])
    p.key_to_pid = {k: i for i, k in enumerate(p.pid_keys)}
    p.n_pid = len(p.pid_keys)
    p.pid_names = list(hdr.get("pid_names") or ([""] * p.n_pid))
    pos = 12 + hdr_len
    mv = memoryview(raw)
    for attr, st_dt, shape, nbytes in hdr["arrays"]:
        arr = np.frombuffer(mv[pos : pos + nbytes], dtype=np.dtype(st_dt)).reshape(shape)
        pos += nbytes
        rt_dt = np.dtype(rt_map[attr])
        setattr(p, attr, arr.astype(rt_dt, copy=True) if arr.dtype != rt_dt else arr.copy())
    p.r_has_snap = np.zeros(p.n_r, dtype=bool)
    p.c_sp_feats = np.full((p.n_c, 8), np.nan, dtype=np.float64)
    p.c_has_sp = np.zeros(p.n_c, dtype=bool)
    p.snapped_rallies = None
    return p, hdr


def _merge_packed_delta(
    base: pa.PackedRallies,
    drop_sess_names: set[str],
    add_p: pa.PackedRallies | None,
) -> pa.PackedRallies:
    """Drop removed/modified sessions from `base`, append `add_p`, and keep global sort order."""
    if drop_sess_names and base.n_r:
        drop_ids = {i for i, sn in enumerate(base.sess_names) if sn in drop_sess_names}
        if drop_ids:
            keep_r = ~np.isin(base.r_sess, list(drop_ids))
            r_sel = np.flatnonzero(keep_r)
            c_sel = np.flatnonzero(keep_r[np.repeat(np.arange(base.n_r, dtype=np.int32), base.r_lens)]) if base.n_c else np.empty(0, dtype=np.int64)
            for attr, _st, _rt, sc in _ARRAY_SPEC:
                setattr(base, attr, getattr(base, attr)[r_sel if sc == "r" else c_sel])
            base.n_r = int(r_sel.size)
            base.n_c = int(c_sel.size)
            if base.n_r:
                u_s = pa.unique_sorted(base.r_sess)
                base.sess_names = [base.sess_names[int(i)] for i in u_s.tolist()]
                s_lut = np.full(int(u_s.max()) + 1, -1, dtype=np.int32)
                s_lut[u_s] = np.arange(u_s.size, dtype=np.int32)
                base.r_sess = s_lut[base.r_sess]
            else:
                base.sess_names = []
    if add_p is None or add_p.n_r == 0:
        return base
    if base.n_r == 0:
        return add_p

    # Unify string tables (sess_names, r_reason_names, kinds, pid_keys).
    def _merge_vocab(base_list: list[str], add_list: list[str]) -> tuple[list[str], np.ndarray]:
        out = list(base_list)
        idx = {s: i for i, s in enumerate(out)}
        lut = np.empty(len(add_list), dtype=np.int32)
        for i, s in enumerate(add_list):
            j = idx.get(s)
            if j is None:
                j = len(out); out.append(s); idx[s] = j
            lut[i] = j
        return out, lut

    base.sess_names, s_lut = _merge_vocab(base.sess_names, add_p.sess_names)
    base.r_reason_names, rn_lut = _merge_vocab(base.r_reason_names, add_p.r_reason_names)
    base.kinds, k_lut = _merge_vocab(base.kinds, add_p.kinds)
    base.kind_to_id = {k: i for i, k in enumerate(base.kinds)}
    old_n_pid = base.n_pid
    base.pid_keys, p_lut = _merge_vocab(base.pid_keys, add_p.pid_keys)
    base.key_to_pid = {k: i for i, k in enumerate(base.pid_keys)}
    base.n_pid = len(base.pid_keys)
    base.cpu_pid = base.key_to_pid[pa.CPU_KEY]
    p_names = list(base.pid_names or ([""] * old_n_pid)) + [""] * (base.n_pid - old_n_pid)
    add_pnames = add_p.pid_names or ([""] * add_p.n_pid)
    for i, nm in enumerate(add_pnames):
        if nm and not p_names[int(p_lut[i])]:
            p_names[int(p_lut[i])] = nm
    base.pid_names = p_names

    add_r_sess = s_lut[add_p.r_sess]
    add_r_rid = rn_lut[add_p.r_reason_id]
    add_c_kind = k_lut[add_p.c_kind] if add_p.n_c else add_p.c_kind
    add_c_pid = np.where(add_p.c_pid >= 0, p_lut[np.maximum(add_p.c_pid, 0)], -1).astype(np.int32)
    max_m = max(base.tp_pad.shape[1], add_p.tp_pad.shape[1])

    def _pad_w(arr: np.ndarray, fill: int) -> np.ndarray:
        if arr.shape[1] == max_m:
            return arr
        out = np.full((arr.shape[0], max_m), fill, dtype=np.int32)
        out[:, : arr.shape[1]] = arr
        return out

    base.tp_pad = np.vstack([_pad_w(base.tp_pad, base.cpu_pid), _pad_w(p_lut[add_p.tp_pad], base.cpu_pid)])
    base.tn_pad = np.vstack([_pad_w(base.tn_pad, base.cpu_pid), _pad_w(p_lut[add_p.tn_pad], base.cpu_pid)])
    overrides = {"r_sess": add_r_sess, "r_reason_id": add_r_rid, "c_kind": add_c_kind, "c_pid": add_c_pid}
    for attr, _st, _rt, _sc in _ARRAY_SPEC:
        if attr in ("tp_pad", "tn_pad"):
            continue
        setattr(base, attr, np.concatenate([getattr(base, attr), overrides.get(attr, getattr(add_p, attr))]))
    base.n_r = int(base.r_lens.size)
    base.n_c = int(base.c_kind.size)

    # Restore global sort order `(r_ts, session_name, r_orig_idx)` if appended rallies precede tail.
    if base.n_r > 1 and float(add_p.r_ts.min()) <= float(base.r_ts[base.n_r - add_p.n_r - 1]):
        s_rank = {sn: i for i, sn in enumerate(sorted(base.sess_names))}
        sr_arr = np.array([s_rank[sn] for sn in base.sess_names], dtype=np.int32)[base.r_sess]
        order = np.lexsort((base.r_orig_idx, sr_arr, base.r_ts))
        if not np.all(order[:-1] <= order[1:]):
            old_ends = np.cumsum(base.r_lens, dtype=np.int32)
            old_starts = old_ends - base.r_lens
            new_lens = base.r_lens[order]
            new_c_total = int(new_lens.sum())
            if new_c_total:
                rep_st = np.repeat(old_starts[order], new_lens)
                new_ends = np.cumsum(new_lens, dtype=np.int32)
                new_starts = new_ends - new_lens
                c_pos = np.arange(new_c_total, dtype=np.int32) - np.repeat(new_starts, new_lens)
                c_ord = rep_st + c_pos
            else:
                c_ord = np.empty(0, dtype=np.int32)
            for attr, _st, _rt, sc in _ARRAY_SPEC:
                setattr(base, attr, getattr(base, attr)[order if sc == "r" else c_ord])
    return base


def _relink_packed_identities(p: pa.PackedRallies, sid_latest: dict[str, str], name_to_sid: dict[str, str]) -> None:
    """Relink `NAME:: -> SID::` on `p.pid_keys` (~8k entries, ~3 ms) and merge duplicate PIDs."""
    import ingest as ing

    if not p.n_pid:
        return
    new_keys: list[str] = []
    new_names: list[str] = []
    k2i: dict[str, int] = {}
    lut = np.empty(p.n_pid, dtype=np.int32)
    old_names = p.pid_names or ([""] * p.n_pid)
    changed = False
    for i, k in enumerate(p.pid_keys):
        if k and k[0] == "N" and k.startswith("NAME::"):
            nk, nm_res = ing.resolve_player_key(k[6:], None, False, sid_latest, name_to_sid)
            cand_nm = nm_res or old_names[i]
        else:
            nk = k
            cand_nm = old_names[i]
        j = k2i.get(nk)
        if j is None:
            j = len(new_keys); new_keys.append(nk); new_names.append(cand_nm); k2i[nk] = j
        elif not new_names[j] and cand_nm:
            new_names[j] = cand_nm
        lut[i] = j
        if j != i or nk != k:
            changed = True
    if not changed:
        return
    p.pid_keys = new_keys
    p.key_to_pid = k2i
    p.n_pid = len(new_keys)
    p.cpu_pid = k2i[pa.CPU_KEY]
    p.pid_names = new_names
    if p.n_r:
        p.tp_pad = lut[p.tp_pad]
        p.tn_pad = lut[p.tn_pad]
    if p.n_c:
        m = p.c_pid >= 0
        p.c_pid = np.where(m, lut[np.maximum(p.c_pid, 0)], -1).astype(np.int32)


def _reconstruct_rally_dict(p: pa.PackedRallies, ri: int) -> dict[str, Any]:
    """Reconstruct a single rally dict from `PackedRallies` (used only for ~3.9k sidecar rallies)."""
    st = int(p.r_starts[ri]); en = int(p.r_ends[ri])
    pid_keys = p.pid_keys; kinds = p.kinds; cpu_pid = p.cpu_pid
    tp = [pid_keys[int(x)] for x in p.tp_pad[ri, : int(p.tp_len_pad[ri])].tolist() if int(x) != cpu_pid]
    tn = [pid_keys[int(x)] for x in p.tn_pad[ri, : int(p.tn_len_pad[ri])].tolist() if int(x) != cpu_pid]
    cs: list[dict[str, Any]] = []
    for ci in range(st, en):
        pid = int(p.c_pid[ci])
        c: dict[str, Any] = {
            "kind": kinds[int(p.c_kind[ci])],
            "side": int(p.c_side[ci]),
            "touch_no": int(p.c_touch[ci]),
            "power": float(p.c_pow[ci]),
            "is_float": bool(p.c_is_flt[ci]),
            "key": pid_keys[pid] if pid >= 0 else pa.CPU_KEY,
        }
        if math.isfinite(float(p.c_t[ci])):
            c["t"] = round(float(p.c_t[ci]), 3)
        if math.isfinite(float(p.c_px[ci])) and math.isfinite(float(p.c_py[ci])) and math.isfinite(float(p.c_pz[ci])):
            c["p"] = [round(float(p.c_px[ci]), 2), round(float(p.c_py[ci]), 2), round(float(p.c_pz[ci]), 2)]
        if math.isfinite(float(p.c_vx[ci])) and math.isfinite(float(p.c_vy[ci])) and math.isfinite(float(p.c_vz[ci])):
            c["d"] = [round(float(p.c_vx[ci]), 2), round(float(p.c_vy[ci]), 2), round(float(p.c_vz[ci]), 2)]
        cs.append(c)
    sess = p.sess_names[int(p.r_sess[ri])]
    out: dict[str, Any] = {
        "rally_id": f"{sess}#{int(p.r_orig_idx[ri])}",
        "session": sess,
        "ts": float(p.r_ts[ri]),
        "mode": "5v5" if bool(p.r_is_5v5[ri]) else "4v4",
        "winner_side": int(p.r_win[ri]),
        "reason": p.r_reason_names[int(p.r_reason_id[ri])],
        "src": "vbr" if bool(p.r_is_vbr[ri]) else "archive",
        "block_ok": bool(p.r_block_ok[ri]),
        "team_pos": tp,
        "team_neg": tn,
        "contacts": cs,
        "z_flip": int(p.r_z_flip[ri]),
        "_z_pos_sgn": int(p.r_z_pos_sgn[ri]),
    }
    if int(p.r_seed[ri]) > 0:
        out["seed"] = int(p.r_seed[ri])
    if math.isfinite(float(p.r_hw[ri])):
        out["half_w"] = float(p.r_hw[ri])
    if math.isfinite(float(p.r_hl[ri])):
        out["half_l"] = float(p.r_hl[ri])
    if bool(p.r_has_floor[ri]):
        out["floor_p"] = [float(p.r_fx[ri]), 0.06, float(p.r_fz[ri])]
    return out


def _attach_sidecar_to_packed(
    p: pa.PackedRallies,
    sc_doc: dict[str, Any],
    sid_latest: dict[str, str],
    name_to_sid: dict[str, str],
) -> dict[str, int]:
    """Attach `coord_sidecar.json.gz` ONLY to matching seeded rallies on `PackedRallies`."""
    import serve_snaps
    import vbr_snaps
    import vbr_spatial

    seeds_raw = sc_doc.get("seeds") if isinstance(sc_doc, dict) else None
    if not isinstance(seeds_raw, dict) or not seeds_raw or not p.n_r:
        return {"matched_rallies": 0, "with_snaps": 0, "matched_contacts": 0}
    sc_seed_ints = {int(k) for k in seeds_raw if str(k).isdigit()}
    match_ris = np.flatnonzero(np.isin(p.r_seed, list(sc_seed_ints)))
    if match_ris.size == 0:
        return {"matched_rallies": 0, "with_snaps": 0, "matched_contacts": 0}
    sub_rallies = [_reconstruct_rally_dict(p, int(ri)) for ri in match_ris.tolist()]
    stats = vbr_spatial.attach_sidecar(sub_rallies, sc_doc, sid_latest, name_to_sid)
    snapped_map: dict[int, dict[str, Any]] = {}
    r_has_snap = np.zeros(p.n_r, dtype=bool)
    for local_i, ri in enumerate(match_ris.tolist()):
        r = sub_rallies[local_i]
        base = int(p.r_starts[ri])
        for j, c in enumerate(r["contacts"]):
            ci = base + j
            if c.get("t") is not None and not math.isfinite(float(p.c_t[ci])):
                p.c_t[ci] = float(c["t"])
            pv = c.get("p")
            if isinstance(pv, (list, tuple)) and len(pv) == 3 and not math.isfinite(float(p.c_px[ci])):
                p.c_px[ci], p.c_py[ci], p.c_pz[ci] = float(pv[0]), float(pv[1]), float(pv[2])
            dv = c.get("d")
            if isinstance(dv, (list, tuple)) and len(dv) == 3 and not math.isfinite(float(p.c_vx[ci])):
                p.c_vx[ci], p.c_vy[ci], p.c_vz[ci] = float(dv[0]), float(dv[1]), float(dv[2])
        if "z_flip" in r and r["z_flip"] is not None:
            p.r_z_flip[ri] = int(r["z_flip"])
        if "_z_pos_sgn" in r and r["_z_pos_sgn"] is not None:
            p.r_z_pos_sgn[ri] = 1 if int(r["_z_pos_sgn"]) >= 0 else -1
        if r.get("half_w") is not None:
            p.r_hw[ri] = float(r["half_w"])
        if r.get("half_l") is not None:
            p.r_hl[ri] = float(r["half_l"])
        fp = r.get("floor_p")
        if isinstance(fp, (list, tuple)) and len(fp) == 3:
            p.r_fx[ri], p.r_fz[ri] = float(fp[0]), float(fp[2])
            p.r_has_floor[ri] = True
        if r.get("_snaps") and r.get("_slot_map"):
            r_has_snap[ri] = True
            snapped_map[ri] = r
            snaps = r["_snaps"]
            ts_list = [float(sn[0]) for sn in snaps]
            cs = r["contacts"]
            if cs and cs[0]["kind"] == "serve" and not bool(p.r_srv_snap_ok[ri]):
                tup = serve_snaps.extract_serve_snap_tuple(cs, snaps, ts_list)
                if tup is not None:
                    p.r_srv_snap_ok[ri] = True
                    p.r_srv_dive[ri] = bool(tup[0])
                    p.r_srv_2dive[ri] = bool(tup[1])
                    p.r_srv_move[ri] = float(tup[2])
            if len(cs) >= 2 and int(p.r_serr_tag[ri]) == 0:
                last = cs[-1]
                if last["kind"] == "set" and last["touch_no"] == 2 and int(last["side"]) != int(r["winner_side"]) and last.get("t") is not None:
                    if str(r.get("reason") or "") in pa.SET_FAULT_REASONS:
                        p.r_serr_tag[ri] = 3
                    else:
                        tg = vbr_snaps.classify_setter_err_snap(r, last, snaps, ts_list)
                        if tg in _SERR_TO_ID:
                            p.r_serr_tag[ri] = _SERR_TO_ID[tg]
    p.r_has_snap = r_has_snap
    p.snapped_rallies = snapped_map
    if stats["matched_contacts"]:
        # Re-run fast coordinate-dependent derived fields (c_has_coord, c_next_pz, c_pg).
        pbp_re = pa.finalize_packed_arrays(p)
        del pbp_re
    if snapped_map and p.n_c:
        p.c_sp_feats, p.c_has_sp = vbr_spatial.pack_threat_spatial_arrays(snapped_map, p.r_starts, p.n_c)
    else:
        p.c_sp_feats = np.full((p.n_c, 8), np.nan, dtype=np.float64)
        p.c_has_sp = np.zeros(p.n_c, dtype=bool)
    return stats


def _load_vbr_derived_map(conn: sqlite3.Connection) -> tuple[dict[int, tuple[int, dict, dict]], str]:
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "vbr_derived" not in tables:
        return {}, "none"
    rows = conn.execute("SELECT seed, snap_len, snap_ver, srv_snaps_json, serr_tags_json FROM vbr_derived").fetchall()
    out: dict[int, tuple[int, dict, dict]] = {}
    h = hashlib.sha256()
    for sd, sl, sv, srv_j, serr_j in sorted(rows, key=lambda x: int(x[0])):
        sdi = int(sd)
        out[sdi] = (int(sv), json.loads(srv_j) if srv_j else {}, json.loads(serr_j) if serr_j else {})
        h.update(f"{sdi}:{sl}:{sv}|".encode("ascii"))
    return out, h.hexdigest()[:16]


def load_or_update_packed_pbp(
    db_path: pathlib.Path,
    sid_latest: dict[str, str],
    name_to_sid: dict[str, str],
    sidecar_doc: dict[str, Any] | None = None,
    write_cache: bool = False,
) -> tuple[pa.PackedRallies | None, dict[str, Any]]:
    """Load allowed PBP rallies as `PackedRallies` via incremental `pbp_packed_v1` cache."""
    t0 = time.perf_counter()
    info: dict[str, Any] = {"cache_hit": False, "incr_sess": 0, "sidecar_stats": {}}
    conn = (
        sqlite3.connect(str(db_path))
        if write_cache
        else sqlite3.connect(f"file:{db_path.resolve().as_posix()}?mode=ro", uri=True)
    )
    try:
        if write_cache:
            ensure_cache_tables(conn)
            backfill_vbr_derived(conn)
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "pbp_sessions" not in tables:
            return None, info
        sess_rows = conn.execute(
            "SELECT session_key, rally_count, allowed_count, block_ok FROM pbp_sessions"
        ).fetchall()
        cur_sigs = {
            str(sk): [int(rc or 0), int(ac) if ac is not None else -1, int(bk) if bk is not None else -1]
            for sk, rc, ac, bk in sess_rows
        }
        has_pbp_rallies_tbl = "pbp_rallies" in tables
        derived_by_seed, derived_sig = _load_vbr_derived_map(conn)

        cached_row = None
        if "corpus_cache" in tables:
            cached_row = conn.execute(
                "SELECT ver, blob FROM corpus_cache WHERE key = ?", (_PACK_VER,)
            ).fetchone()

        p_raw: pa.PackedRallies | None = None
        sess_key_by_name: dict[str, str] = {}
        dirty_cache = False

        if cached_row is not None and cached_row[0] == _PACK_VER:
            try:
                p_cand, hdr = deserialize_packed_pbp(bytes(cached_row[1]))
                old_sigs = hdr.get("sess_sigs") or {}
                old_sk_by_nm = hdr.get("sess_key_by_name") or {}
                added_or_mod = [sk for sk, sg in cur_sigs.items() if old_sigs.get(sk) != sg]
                deleted = [sk for sk in old_sigs if sk not in cur_sigs]
                n_chg = len(added_or_mod) + len(deleted)
                if n_chg == 0:
                    p_raw = p_cand
                    sess_key_by_name = dict(old_sk_by_nm)
                    info["cache_hit"] = True
                    if hdr.get("derived_sig") != derived_sig and derived_by_seed:
                        pa.finalize_packed_arrays(p_raw)
                        _attach_vbr_derived_arrays(p_raw, derived_by_seed)
                        dirty_cache = True
                elif has_pbp_rallies_tbl and n_chg <= _MAX_INCR_SESS and n_chg < max(20, int(0.15 * len(cur_sigs))):
                    drop_sks = set(deleted) | set(added_or_mod)
                    drop_nms = {nm for nm, sk in old_sk_by_nm.items() if sk in drop_sks}
                    sess_key_by_name = {nm: sk for nm, sk in old_sk_by_nm.items() if sk not in drop_sks}
                    add_rs: list[dict[str, Any]] = []
                    seen_rc: dict[str, int] = {}
                    for off in range(0, len(added_or_mod), _SQL_CHUNK):
                        ch = added_or_mod[off : off + _SQL_CHUNK]
                        ph = ",".join("?" * len(ch))
                        for sk, rj in conn.execute(
                            f"SELECT session_key, rally_json FROM pbp_rallies WHERE session_key IN ({ph}) ORDER BY session_key, rally_idx",
                            ch,
                        ).fetchall():
                            sk_s = str(sk)
                            seen_rc[sk_s] = seen_rc.get(sk_s, 0) + 1
                            r = json.loads(rj)
                            if _is_allowed_rally(r):
                                add_rs.append(r)
                                sess_key_by_name[str(r["session"])] = sk_s
                    miss_sks = [sk for sk in added_or_mod if cur_sigs[sk][0] > 0 and seen_rc.get(sk, 0) != cur_sigs[sk][0]]
                    if miss_sks:
                        raise RuntimeError(
                            f"pbp_packed_v1 out of sync with pbp_sessions; {len(miss_sks)} session(s) missing/incomplete in pbp_rallies (e.g. {miss_sks[:5]})"
                        )
                    add_rs.sort(key=lambda r: (float(r["ts"]), str(r["session"]), _rid_num(str(r["rally_id"]))))
                    add_p = _pack_rallies_for_cache(add_rs, derived_by_seed) if add_rs else None
                    p_raw = _merge_packed_delta(p_cand, drop_nms, add_p)
                    if hdr.get("derived_sig") != derived_sig and derived_by_seed:
                        pa.finalize_packed_arrays(p_raw)
                        _attach_vbr_derived_arrays(p_raw, derived_by_seed)
                    info["cache_hit"] = True
                    info["incr_sess"] = n_chg
                    dirty_cache = True
            except (ValueError, KeyError, TypeError, struct.error, zstd.ZstdError, json.JSONDecodeError):
                p_raw = None

        if p_raw is None:
            if not has_pbp_rallies_tbl:
                return None, info
            all_rs: list[dict[str, Any]] = []
            for sk, rj in conn.execute("SELECT session_key, rally_json FROM pbp_rallies ORDER BY session_key, rally_idx"):
                r = json.loads(rj)
                if _is_allowed_rally(r):
                    all_rs.append(r)
                    sess_key_by_name[str(r["session"])] = str(sk)
            all_rs.sort(key=lambda r: (float(r["ts"]), str(r["session"]), _rid_num(str(r["rally_id"]))))
            p_raw = _pack_rallies_for_cache(all_rs, derived_by_seed)
            dirty_cache = True

        if write_cache and dirty_cache:
            blob = serialize_packed_pbp(p_raw, cur_sigs, sess_key_by_name, derived_sig)
            meta_j = _dumps({"n_r": p_raw.n_r, "n_c": p_raw.n_c, "n_sess": len(cur_sigs), "updated_utc": _utc_now()})
            conn.execute(
                "INSERT OR REPLACE INTO corpus_cache (key, ver, meta_json, blob) VALUES (?, ?, ?, ?)",
                (_PACK_VER, _PACK_VER, meta_j, sqlite3.Binary(blob)),
            )
            conn.commit()
    finally:
        conn.close()

    _relink_packed_identities(p_raw, sid_latest, name_to_sid)
    pa.finalize_packed_arrays(p_raw)
    if sidecar_doc:
        info["sidecar_stats"] = _attach_sidecar_to_packed(p_raw, sidecar_doc, sid_latest, name_to_sid)
    else:
        p_raw.r_has_snap = np.zeros(p_raw.n_r, dtype=bool)
        p_raw.c_sp_feats = np.full((p_raw.n_c, 8), np.nan, dtype=np.float64)
        p_raw.c_has_sp = np.zeros(p_raw.n_c, dtype=bool)
        p_raw.snapped_rallies = {}
    info["load_s"] = round(time.perf_counter() - t0, 3)
    return p_raw, info


def build_packed_cache_on_conn(conn: sqlite3.Connection) -> bool:
    """Build and store `corpus_cache['pbp_packed_v1']` directly on an open writable connection."""
    ensure_cache_tables(conn)
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "pbp_sessions" not in tables or "pbp_rallies" not in tables:
        return False
    sess_rows = conn.execute(
        "SELECT session_key, rally_count, allowed_count, block_ok FROM pbp_sessions"
    ).fetchall()
    cur_sigs = {
        str(sk): [int(rc or 0), int(ac) if ac is not None else -1, int(bk) if bk is not None else -1]
        for sk, rc, ac, bk in sess_rows
    }
    derived_by_seed, derived_sig = _load_vbr_derived_map(conn)
    all_rs: list[dict[str, Any]] = []
    sess_key_by_name: dict[str, str] = {}
    for sk, rj in conn.execute("SELECT session_key, rally_json FROM pbp_rallies ORDER BY session_key, rally_idx"):
        r = json.loads(rj)
        if _is_allowed_rally(r):
            all_rs.append(r)
            sess_key_by_name[str(r["session"])] = str(sk)
    all_rs.sort(key=lambda r: (float(r["ts"]), str(r["session"]), _rid_num(str(r["rally_id"]))))
    p_raw = _pack_rallies_for_cache(all_rs, derived_by_seed)
    blob = serialize_packed_pbp(p_raw, cur_sigs, sess_key_by_name, derived_sig)
    meta_j = _dumps({"n_r": p_raw.n_r, "n_c": p_raw.n_c, "n_sess": len(cur_sigs), "updated_utc": _utc_now()})
    conn.execute(
        "INSERT OR REPLACE INTO corpus_cache (key, ver, meta_json, blob) VALUES (?, ?, ?, ?)",
        (_PACK_VER, _PACK_VER, meta_j, sqlite3.Binary(blob)),
    )
    conn.commit()
    return True


def _utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_diag_cache(db_path: pathlib.Path | None) -> dict[str, Any] | None:
    if db_path is None or not db_path.is_file():
        return None
    conn = sqlite3.connect(f"file:{db_path.resolve().as_posix()}?mode=ro", uri=True)
    try:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "corpus_cache" not in tables:
            return None
        row = conn.execute("SELECT blob FROM corpus_cache WHERE key = ?", (_DIAG_CACHE_KEY,)).fetchone()
        if row is None:
            return None
        return json.loads(bytes(row[0]).decode("utf-8"))
    except Exception:
        return None
    finally:
        conn.close()


def save_diag_cache(conn: sqlite3.Connection, doc: dict[str, Any]) -> None:
    ensure_cache_tables(conn)
    raw = _dumps(doc).encode("utf-8")
    meta = _dumps({"updated_utc": doc.get("updated_utc", _utc_now()), "n_rallies": int(doc.get("n_rallies", 0))})
    conn.execute(
        "INSERT OR REPLACE INTO corpus_cache (key, ver, meta_json, blob) VALUES (?, ?, ?, ?)",
        (_DIAG_CACHE_KEY, "1", meta, sqlite3.Binary(raw)),
    )


def should_run_diagnostics(
    mode: str,
    diag_cache: dict[str, Any] | None,
    n_rallies: int,
    max_age_hours: float = 24.0,
    max_growth_frac: float = 0.02,
) -> bool:
    """Decide whether to recompute heavy CV / split-half diagnostics or reuse cached results."""
    if mode == "always":
        return True
    if not isinstance(diag_cache, dict):
        return True
    required = ("w_epa", "cv_bench", "reliability", "role_rel", "srv_diag")
    if any(k not in diag_cache for k in required):
        return True
    if mode == "cached":
        return False
    # mode == "auto": refresh if older than 24h or corpus grew > 2%.
    prev_n = int(diag_cache.get("n_rallies") or 0)
    if prev_n <= 0 or abs(n_rallies - prev_n) / max(1, prev_n) > max_growth_frac:
        return True
    ts_s = str(diag_cache.get("updated_utc") or "")
    try:
        prev_dt = dt.datetime.strptime(ts_s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
        age_h = (dt.datetime.now(dt.timezone.utc) - prev_dt).total_seconds() / 3600.0
        return age_h >= max_age_hours
    except Exception:
        return True


def load_warm_weights(db_path: pathlib.Path | None) -> dict[str, Any] | None:
    if db_path is None or not db_path.is_file():
        return None
    conn = sqlite3.connect(f"file:{db_path.resolve().as_posix()}?mode=ro", uri=True)
    try:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "corpus_cache" not in tables:
            return None
        row = conn.execute("SELECT blob FROM corpus_cache WHERE key = ?", (_WARM_WEIGHTS_KEY,)).fetchone()
        if row is None:
            return None
        return json.loads(zstd.ZstdDecompressor().decompress(bytes(row[0])).decode("utf-8"))
    except Exception:
        return None
    finally:
        conn.close()


def _round_nested(obj: Any, nd: int = 5) -> Any:
    if isinstance(obj, float):
        return round(obj, nd) if math.isfinite(obj) else 0.0
    if isinstance(obj, dict):
        return {k: _round_nested(v, nd) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_round_nested(x, nd) for x in obj]
    return obj


def save_warm_weights(conn: sqlite3.Connection, weights: dict[str, Any]) -> None:
    ensure_cache_tables(conn)
    compact = _round_nested(weights, 5)
    blob = zstd.ZstdCompressor(level=_ZSTD_LEVEL).compress(_dumps(compact).encode("utf-8"))
    meta = _dumps({"keys": sorted(weights.keys()), "bytes": len(blob), "updated_utc": _utc_now()})
    conn.execute(
        "INSERT OR REPLACE INTO corpus_cache (key, ver, meta_json, blob) VALUES (?, ?, ?, ?)",
        (_WARM_WEIGHTS_KEY, "1", meta, sqlite3.Binary(blob)),
    )
