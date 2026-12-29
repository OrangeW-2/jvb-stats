"""Pure-NumPy linear algebra, generalized linear models, clustering, and metrics.

Replaces scipy and scikit-learn imports across the build pipeline with
single-threaded OpenBLAS + vectorized NumPy kernels to eliminate heavy module
import latency and sparse/dense overhead.
"""

from __future__ import annotations

import math
from typing import Iterable

import numpy as np


class SparseMat:
    """Compact row-padded sparse matrix supporting fast matvec, slicing, and Gram."""

    __slots__ = (
        "n_rows", "n_sparse", "n_cols", "rows", "cols", "vals",
        "col2d", "val2d", "extra_col", "has_extra", "shape",
    )

    def __init__(
        self, n_rows: int, n_sparse: int, rows: np.ndarray, cols: np.ndarray, vals: np.ndarray,
        extra_col: np.ndarray | None = None, col2d: np.ndarray | None = None, val2d: np.ndarray | None = None,
    ) -> None:
        self.n_rows = int(n_rows); self.n_sparse = int(n_sparse)
        self.rows = np.asarray(rows, dtype=np.int32)
        self.cols = np.asarray(cols, dtype=np.int32)
        self.vals = np.asarray(vals, dtype=np.float64)
        if extra_col is not None:
            self.extra_col = np.asarray(extra_col, dtype=np.float64); self.has_extra = True; self.n_cols = self.n_sparse + 1
        else:
            self.extra_col = None; self.has_extra = False; self.n_cols = self.n_sparse
        self.shape = (self.n_rows, self.n_cols)

        if col2d is not None and val2d is not None:
            self.col2d = col2d; self.val2d = val2d
        elif self.n_rows > 0 and self.rows.size > 0:
            counts = np.bincount(self.rows, minlength=self.n_rows)
            kmax = int(counts.max()) if counts.size else 0
            c2 = np.full((self.n_rows, kmax), self.n_sparse, dtype=np.int32)
            v2 = np.zeros((self.n_rows, kmax), dtype=np.float64)
            if kmax > 0:
                starts = np.empty(self.n_rows, dtype=np.int64); starts[0] = 0
                if self.n_rows > 1:
                    np.cumsum(counts[:-1], out=starts[1:])
                offsets = np.arange(self.rows.size, dtype=np.int64) - np.repeat(starts, counts)
                c2[self.rows, offsets] = self.cols; v2[self.rows, offsets] = self.vals
            self.col2d = c2; self.val2d = v2
        else:
            self.col2d = np.zeros((self.n_rows, 0), dtype=np.int32)
            self.val2d = np.zeros((self.n_rows, 0), dtype=np.float64)

    def with_extra(self, extra_col: np.ndarray) -> "SparseMat":
        """Return a view of this matrix with an appended dense final column."""
        return SparseMat(self.n_rows, self.n_sparse, self.rows, self.cols, self.vals, extra_col=extra_col, col2d=self.col2d, val2d=self.val2d)

    def without_extra(self) -> "SparseMat":
        """Return a view of the sparse columns without any dense tail column."""
        return SparseMat(self.n_rows, self.n_sparse, self.rows, self.cols, self.vals, extra_col=None, col2d=self.col2d, val2d=self.val2d)

    def subset_rows(self, indices: np.ndarray) -> "SparseMat":
        """Slice rows by integer index array, preserving 2D padded layout."""
        idx = np.asarray(indices, dtype=np.int32)
        m = int(idx.size)
        if m == 0:
            ex = np.empty(0, dtype=np.float64) if self.has_extra else None
            return SparseMat(0, self.n_sparse, np.empty(0, dtype=np.int32), np.empty(0, dtype=np.int32), np.empty(0, dtype=np.float64), ex)
        rmap = np.full(self.n_rows, -1, dtype=np.int32)
        rmap[idx] = np.arange(m, dtype=np.int32)
        mapped = rmap[self.rows]
        keep = mapped >= 0
        ex = self.extra_col[idx] if self.has_extra and self.extra_col is not None else None
        return SparseMat(m, self.n_sparse, mapped[keep], self.cols[keep], self.vals[keep], extra_col=ex, col2d=self.col2d[idx], val2d=self.val2d[idx])

    def matvec(self, v: np.ndarray) -> np.ndarray:
        """Compute X @ v as float64 vector of length n_rows."""
        v_arr = np.asarray(v, dtype=np.float64)
        if self.n_rows == 0:
            return np.zeros(0, dtype=np.float64)
        if self.col2d.shape[1] == 0:
            out = np.zeros(self.n_rows, dtype=np.float64)
        else:
            pad = np.empty(self.n_sparse + 1, dtype=np.float64)
            pad[: self.n_sparse] = v_arr[: self.n_sparse]
            pad[self.n_sparse] = 0.0
            out = np.einsum("ij,ij->i", pad[self.col2d], self.val2d)
        if self.has_extra and self.extra_col is not None:
            out = out + self.extra_col * v_arr[self.n_sparse]
        return out

    def rmatvec(self, u: np.ndarray) -> np.ndarray:
        """Compute X.T @ u as float64 vector of length n_cols."""
        u_arr = np.asarray(u, dtype=np.float64)
        out = np.empty(self.n_cols, dtype=np.float64)
        if self.cols.size:
            out[: self.n_sparse] = np.bincount(
                self.cols, weights=self.vals * u_arr[self.rows], minlength=self.n_sparse
            )
        else:
            out[: self.n_sparse] = 0.0
        if self.has_extra and self.extra_col is not None:
            out[self.n_sparse] = float(np.dot(self.extra_col, u_arr))
        return out

    def col_means(self) -> np.ndarray:
        """Return per-column means across all rows."""
        out = np.empty(self.n_cols, dtype=np.float64)
        if self.n_rows == 0:
            out.fill(0.0)
            return out
        inv_n = 1.0 / self.n_rows
        if self.cols.size:
            out[: self.n_sparse] = np.bincount(self.cols, weights=self.vals, minlength=self.n_sparse) * inv_n
        else:
            out[: self.n_sparse] = 0.0
        if self.has_extra and self.extra_col is not None:
            out[self.n_sparse] = float(self.extra_col.mean())
        return out

    def col_sq_sums(self) -> np.ndarray:
        """Return per-column sum of squared entries."""
        out = np.empty(self.n_cols, dtype=np.float64)
        if self.cols.size:
            out[: self.n_sparse] = np.bincount(
                self.cols, weights=self.vals * self.vals, minlength=self.n_sparse
            )
        else:
            out[: self.n_sparse] = 0.0
        if self.has_extra and self.extra_col is not None:
            out[self.n_sparse] = float(np.dot(self.extra_col, self.extra_col))
        return out

    def gram_matrix(self) -> np.ndarray:
        """Return exact dense X.T @ X using upper-triangle pair bincount.

        Assumes at most one entry per (row, col) within sparse columns.
        """
        n_s = self.n_sparse
        gram = np.zeros((self.n_cols, self.n_cols), dtype=np.float64)
        kmax = self.col2d.shape[1]
        if kmax >= 2 and self.n_rows > 0:
            ia, ib = np.triu_indices(kmax, k=1)
            c1 = self.col2d[:, ia]
            c2 = self.col2d[:, ib]
            v12 = self.val2d[:, ia] * self.val2d[:, ib]
            valid = v12 != 0.0
            if valid.any():
                idx_ab = c1[valid].astype(np.int64) * n_s + c2[valid]
                mat = np.bincount(idx_ab, weights=v12[valid], minlength=n_s * n_s).reshape(n_s, n_s)
                gram[:n_s, :n_s] = mat
                gram[:n_s, :n_s] += mat.T
        if self.cols.size:
            d_s = np.bincount(self.cols, weights=self.vals * self.vals, minlength=n_s)
            gram[np.arange(n_s), np.arange(n_s)] += d_s
        if self.has_extra and self.extra_col is not None:
            x_ex = (
                np.bincount(self.cols, weights=self.vals * self.extra_col[self.rows], minlength=n_s)
                if self.cols.size
                else np.zeros(n_s, dtype=np.float64)
            )
            gram[:n_s, n_s] = x_ex
            gram[n_s, :n_s] = x_ex
            gram[n_s, n_s] = float(np.dot(self.extra_col, self.extra_col))
        return gram


class SparseGram:
    """Symmetric upper-triangle COO Gram matrix X.T @ X (with optional dense tail block) for fast PCG."""

    __slots__ = ("n_cols", "n_sparse", "gr", "gc", "gv", "diag", "x_sum", "n_obs", "x_dense", "dense_gram")

    def __init__(
        self,
        n_cols: int,
        gr: np.ndarray,
        gc: np.ndarray,
        gv: np.ndarray,
        diag: np.ndarray,
        x_sum: np.ndarray,
        n_obs: int,
        *,
        n_sparse: int | None = None,
        x_dense: np.ndarray | None = None,
        dense_gram: np.ndarray | None = None,
    ) -> None:
        self.n_cols = int(n_cols)
        self.n_sparse = int(n_cols if n_sparse is None else n_sparse)
        self.gr = gr; self.gc = gc; self.gv = gv
        self.diag = diag; self.x_sum = x_sum; self.n_obs = int(n_obs)
        self.x_dense = x_dense  # shape (n_sparse, k_d) = X_s^T @ C
        self.dense_gram = dense_gram  # shape (k_d, k_d) = C^T @ C


def build_sparse_gram(x_mat: SparseMat, y: np.ndarray | None = None, dense_cols: np.ndarray | None = None):
    """Build exact SparseGram G = X.T @ X (optional extra dense tail block C, and optional X.T @ y, sum(y))."""
    if x_mat.has_extra:
        if dense_cols is not None:
            raise ValueError("build_sparse_gram cannot combine SparseMat.extra_col and dense_cols")
        dense_cols = x_mat.extra_col[:, None]
    n_s = x_mat.n_sparse
    if x_mat.cols.size:
        diag_s = np.bincount(x_mat.cols, weights=x_mat.vals * x_mat.vals, minlength=n_s)
        x_sum_s = np.bincount(x_mat.cols, weights=x_mat.vals, minlength=n_s)
    else:
        diag_s = np.zeros(n_s, dtype=np.float64); x_sum_s = np.zeros(n_s, dtype=np.float64)
    kmax = x_mat.col2d.shape[1]
    if kmax >= 2 and x_mat.n_rows > 0:
        ia, ib = np.triu_indices(kmax, k=1)
        v12 = x_mat.val2d[:, ia] * x_mat.val2d[:, ib]
        valid = v12 != 0.0
        if valid.any():
            a = x_mat.col2d[:, ia][valid]; b = x_mat.col2d[:, ib][valid]; v = v12[valid]
            lo = np.minimum(a, b); hi = np.maximum(a, b)
            eq = lo == hi
            if eq.any():
                diag_s += np.bincount(lo[eq], weights=2.0 * v[eq], minlength=n_s)
                neq = ~eq; lo, hi, v = lo[neq], hi[neq], v[neq]
            if lo.size:
                key = lo.astype(np.int64) * n_s + hi
                order = np.argsort(key)
                sk = key[order]; sv = v[order]
                bounds = np.flatnonzero(np.diff(sk)) + 1
                starts = np.concatenate(([0], bounds)) if bounds.size else np.zeros(1, dtype=np.int64)
                uk = sk[starts]; uv = np.add.reduceat(sv, starts)
                nz = uv != 0.0
                gr = (uk[nz] // n_s).astype(np.int32); gc = (uk[nz] % n_s).astype(np.int32); gv = uv[nz]
            else:
                gr = gc = np.empty(0, dtype=np.int32); gv = np.empty(0, dtype=np.float64)
        else:
            gr = gc = np.empty(0, dtype=np.int32); gv = np.empty(0, dtype=np.float64)
    else:
        gr = gc = np.empty(0, dtype=np.int32); gv = np.empty(0, dtype=np.float64)

    if dense_cols is not None:
        c_arr = np.asarray(dense_cols, dtype=np.float64)
        if c_arr.ndim == 1:
            c_arr = c_arr[:, None]
        k_d = c_arr.shape[1]
        n_tot = n_s + k_d
        x_dense = np.empty((n_s, k_d), dtype=np.float64)
        if x_mat.cols.size:
            for j in range(k_d):
                x_dense[:, j] = np.bincount(x_mat.cols, weights=x_mat.vals * c_arr[x_mat.rows, j], minlength=n_s)
        else:
            x_dense.fill(0.0)
        d_gram = c_arr.T @ c_arr
        diag = np.concatenate([diag_s, np.diag(d_gram)])
        x_sum = np.concatenate([x_sum_s, c_arr.sum(axis=0)])
        sg = SparseGram(n_tot, gr, gc, gv, diag, x_sum, x_mat.n_rows, n_sparse=n_s, x_dense=x_dense, dense_gram=d_gram)
        if y is None:
            return sg
        y_arr = np.asarray(y, dtype=np.float64)
        xty_s = np.bincount(x_mat.cols, weights=x_mat.vals * y_arr[x_mat.rows], minlength=n_s) if x_mat.cols.size else np.zeros(n_s, dtype=np.float64)
        xty = np.concatenate([xty_s, c_arr.T @ y_arr])
        return sg, xty, float(y_arr.sum())

    sg = SparseGram(n_s, gr, gc, gv, diag_s, x_sum_s, x_mat.n_rows)
    if y is None:
        return sg
    y_arr = np.asarray(y, dtype=np.float64)
    return sg, x_mat.rmatvec(y_arr), float(y_arr.sum())


def merge_sparse_grams(grams: list[SparseGram]) -> SparseGram:
    """Sum a non-empty list of compatible SparseGram objects into one exact SparseGram."""
    n_c = grams[0].n_cols
    n_s = grams[0].n_sparse
    has_d = grams[0].x_dense is not None
    diag = np.zeros(n_c, dtype=np.float64); x_sum = np.zeros(n_c, dtype=np.float64); n_obs = 0
    x_dense = np.zeros_like(grams[0].x_dense) if has_d else None
    d_gram = np.zeros_like(grams[0].dense_gram) if has_d else None
    gr_p, gc_p, gv_p = [], [], []
    for g in grams:
        diag += g.diag; x_sum += g.x_sum; n_obs += g.n_obs
        if has_d and g.x_dense is not None and g.dense_gram is not None:
            x_dense += g.x_dense
            d_gram += g.dense_gram
        if g.gr.size:
            gr_p.append(g.gr); gc_p.append(g.gc); gv_p.append(g.gv)
    if not gr_p:
        return SparseGram(n_c, np.empty(0, dtype=np.int32), np.empty(0, dtype=np.int32), np.empty(0, dtype=np.float64), diag, x_sum, n_obs, n_sparse=n_s, x_dense=x_dense, dense_gram=d_gram)
    gr_a = np.concatenate(gr_p); gc_a = np.concatenate(gc_p); gv_a = np.concatenate(gv_p)
    key = gr_a.astype(np.int64) * n_s + gc_a
    order = np.argsort(key)
    sk = key[order]; sv = gv_a[order]
    bounds = np.flatnonzero(np.diff(sk)) + 1
    starts = np.concatenate(([0], bounds)) if bounds.size else np.zeros(1, dtype=np.int64)
    uk = sk[starts]; uv = np.add.reduceat(sv, starts)
    nz = uv != 0.0
    return SparseGram(n_c, (uk[nz] // n_s).astype(np.int32), (uk[nz] % n_s).astype(np.int32), uv[nz], diag, x_sum, n_obs, n_sparse=n_s, x_dense=x_dense, dense_gram=d_gram)


def ridge_solve_sparse_gram(
    gram: SparseGram, xty: np.ndarray, y_sum: float, pen: float | np.ndarray,
    fit_intercept: bool = True, w_init: np.ndarray | None = None, tol: float = 1e-7, max_iter: int = 250,
    sub: SparseGram | None = None, sub_xty: np.ndarray | None = None, sub_ysum: float = 0.0,
) -> tuple[np.ndarray, float]:
    """Solve L2 Ridge on SparseGram (or difference `gram - sub`) via Jacobi-PCG."""
    n_cols = gram.n_cols
    n_s = gram.n_sparse
    if sub is None:
        n_obs = gram.n_obs; x_sum = gram.x_sum; diag = gram.diag; xty_e = xty; ys_e = y_sum
        sgr = sgc = sgv = None
        xd_e = gram.x_dense
        dg_e = gram.dense_gram
    else:
        n_obs = gram.n_obs - sub.n_obs; x_sum = gram.x_sum - sub.x_sum; diag = gram.diag - sub.diag
        xty_e = xty - sub_xty; ys_e = y_sum - sub_ysum
        sgr, sgc, sgv = sub.gr, sub.gc, sub.gv
        xd_e = (gram.x_dense - sub.x_dense) if (gram.x_dense is not None and sub.x_dense is not None) else gram.x_dense
        dg_e = (gram.dense_gram - sub.dense_gram) if (gram.dense_gram is not None and sub.dense_gram is not None) else gram.dense_gram
    if n_obs <= 0 or n_cols == 0:
        return np.zeros(n_cols, dtype=np.float64), 0.0
    y_mean = (ys_e / n_obs) if fit_intercept else 0.0
    mu = (x_sum / n_obs) if fit_intercept else None
    rhs = (xty_e - x_sum * y_mean) if fit_intercept else xty_e
    rhs_norm = float(np.dot(rhs, rhs))
    if rhs_norm <= 1e-30:
        return np.zeros(n_cols, dtype=np.float64), y_mean
    dp = diag + pen
    inv_d = 1.0 / np.maximum(dp - (n_obs * (mu * mu) if mu is not None else 0.0), 1e-12)
    gr, gc, gv = gram.gr, gram.gc, gram.gv
    has_g = gr.size > 0
    has_s = sgr is not None and sgr.size > 0
    has_d = xd_e is not None and dg_e is not None and n_s < n_cols
    if has_d:
        dg_off = dg_e.copy()
        dg_off[np.diag_indices(n_cols - n_s)] = 0.0
    else:
        dg_off = None

    def _mv(p: np.ndarray) -> np.ndarray:
        out = dp * p
        ps = p[:n_s] if has_d else p
        if has_g:
            out[:n_s] += np.bincount(gr, weights=gv * ps[gc], minlength=n_s)
            out[:n_s] += np.bincount(gc, weights=gv * ps[gr], minlength=n_s)
        if has_s:
            out[:n_s] -= np.bincount(sgr, weights=sgv * ps[sgc], minlength=n_s)
            out[:n_s] -= np.bincount(sgc, weights=sgv * ps[sgr], minlength=n_s)
        if has_d:
            pd = p[n_s:]
            out[:n_s] += xd_e @ pd
            out[n_s:] += xd_e.T @ ps + dg_off @ pd
        if mu is not None:
            out -= (n_obs * float(np.dot(mu, p))) * mu
        return out

    w = _pcg_solve(_mv, inv_d, rhs, w_init=w_init, stop_sq=(tol * tol) * rhs_norm, max_iter=max_iter)
    if not np.all(np.isfinite(w)):
        raise ValueError("Non-finite coefficients produced by ridge_solve_sparse_gram")
    inter = y_mean - float(np.dot(mu, w)) if mu is not None else 0.0
    return w, inter


def _pcg_solve(matvec_a, inv_d: np.ndarray, rhs: np.ndarray, w_init: np.ndarray | None = None, stop_sq: float = 1e-20, max_iter: int = 200) -> np.ndarray:
    """Minimize 0.5 w^T A w - rhs^T w for SPD linear operator matvec_a via Jacobi-PCG."""
    n_cols = int(rhs.shape[0])
    w = np.zeros(n_cols, dtype=np.float64) if w_init is None else np.asarray(w_init, dtype=np.float64).copy()
    r = rhs - matvec_a(w) if w_init is not None else rhs.copy()
    z = inv_d * r
    p = z.copy()
    rz = float(np.dot(r, z))
    for _ in range(max_iter):
        if float(np.dot(r, r)) <= stop_sq or rz <= 1e-35:
            break
        ap = matvec_a(p)
        denom = float(np.dot(p, ap))
        if denom <= 1e-35:
            break
        step = rz / denom
        w += step * p
        r -= step * ap
        if float(np.dot(r, r)) <= stop_sq:
            break
        z = inv_d * r
        rz_new = float(np.dot(r, z))
        p = z + (rz_new / rz) * p
        rz = rz_new
    return w


def ridge_solve_sparse(x_mat: SparseMat, y: np.ndarray, alpha: float, fit_intercept: bool = True, w_init: np.ndarray | None = None, tol: float = 1e-10, max_iter: int = 200) -> tuple[np.ndarray, float]:
    """Solve L2-regularized least squares on SparseMat via Jacobi-PCG."""
    n_rows, n_cols = x_mat.shape
    y_arr = np.asarray(y, dtype=np.float64)
    if n_rows == 0 or n_cols == 0:
        return np.zeros(n_cols, dtype=np.float64), float(np.mean(y_arr)) if n_rows else 0.0

    x_mu = x_mat.col_means() if fit_intercept else np.zeros(n_cols, dtype=np.float64)
    y_mean = float(y_arr.mean()) if fit_intercept else 0.0
    rhs = x_mat.rmatvec(y_arr - y_mean if fit_intercept else y_arr)
    rhs_norm = float(np.dot(rhs, rhs))
    if rhs_norm <= 1e-30:
        return np.zeros(n_cols, dtype=np.float64), y_mean

    diag = x_mat.col_sq_sums() + alpha - (n_rows * (x_mu * x_mu) if fit_intercept else 0.0)
    inv_d = 1.0 / np.maximum(diag, 1e-12)

    def _mv(p: np.ndarray) -> np.ndarray:
        xp = x_mat.matvec(p)
        if fit_intercept:
            xp -= float(xp.mean())
        return x_mat.rmatvec(xp) + alpha * p

    w = _pcg_solve(_mv, inv_d, rhs, w_init=w_init, stop_sq=(tol * tol) * rhs_norm, max_iter=max_iter)
    if not np.all(np.isfinite(w)):
        raise ValueError("Non-finite coefficients produced by ridge_solve_sparse")
    inter = y_mean - float(np.dot(x_mu, w)) if fit_intercept else 0.0
    return w, inter


def ridge_solve_gram(gram: np.ndarray, x_sum: np.ndarray, n_obs: int, rhs: np.ndarray, alpha: float, fit_intercept: bool = True, y_mean: float = 0.0, tol: float = 1e-10, max_iter: int = 200, w_init: np.ndarray | None = None) -> tuple[np.ndarray, float]:
    """Solve L2 Ridge on precomputed Gram matrix X.T @ X via BLAS Jacobi-PCG."""
    n_cols = int(gram.shape[0])
    if n_obs <= 0 or n_cols == 0:
        return np.zeros(n_cols, dtype=np.float64), float(y_mean) if fit_intercept else 0.0
    rhs_arr = np.asarray(rhs, dtype=np.float64)
    rhs_norm = float(np.dot(rhs_arr, rhs_arr))
    if rhs_norm <= 1e-30:
        return np.zeros(n_cols, dtype=np.float64), float(y_mean) if fit_intercept else 0.0

    mu = np.asarray(x_sum, dtype=np.float64) / n_obs if fit_intercept else None
    diag = np.diag(gram) + alpha - (n_obs * (mu * mu) if mu is not None else 0.0)
    inv_d = 1.0 / np.maximum(diag, 1e-12)

    def _mv(p: np.ndarray) -> np.ndarray:
        ap = gram @ p + alpha * p
        return ap - (n_obs * float(np.dot(mu, p))) * mu if mu is not None else ap

    w = _pcg_solve(_mv, inv_d, rhs_arr, w_init=w_init, stop_sq=(tol * tol) * rhs_norm, max_iter=max_iter)
    if not np.all(np.isfinite(w)):
        raise ValueError("Non-finite coefficients produced by ridge_solve_gram")
    inter = float(y_mean) - float(np.dot(mu, w)) if mu is not None else 0.0
    return w, inter


def ridge_from_gram(xtx: np.ndarray, xty: np.ndarray, x_sum: np.ndarray, y_sum: float, n_obs: int, alpha: float, fit_intercept: bool = True) -> tuple[np.ndarray, float]:
    """Solve dense Ridge directly from sufficient Gram statistics."""
    n_cols = int(xty.shape[0])
    if n_obs <= 0 or n_cols == 0:
        return np.zeros(n_cols, dtype=np.float64), 0.0
    if fit_intercept:
        mu = x_sum / n_obs
        y_mean = y_sum / n_obs
        a_mat = xtx - n_obs * np.outer(mu, mu)
        b_vec = xty - x_sum * y_mean
        a_mat[np.diag_indices(n_cols)] += alpha
        w = np.linalg.solve(a_mat, b_vec)
        inter = y_mean - float(np.dot(mu, w))
        return w, inter
    a_mat = xtx.copy()
    a_mat[np.diag_indices(n_cols)] += alpha
    w = np.linalg.solve(a_mat, xty)
    return w, 0.0


def ridge_solve_dense(x: np.ndarray, y: np.ndarray, alpha: float, fit_intercept: bool = True) -> tuple[np.ndarray, float]:
    """Solve dense L2-regularized least squares via Cholesky/LU normal equations."""
    x_arr = np.asarray(x, dtype=np.float64)
    y_arr = np.asarray(y, dtype=np.float64)
    n_obs = x_arr.shape[0]
    xtx = x_arr.T @ x_arr
    xty = x_arr.T @ y_arr
    return ridge_from_gram(xtx, xty, x_arr.sum(axis=0), float(y_arr.sum()), n_obs, alpha, fit_intercept=fit_intercept)


def logistic_l2_dense(x: np.ndarray, y: np.ndarray, lam: float, fit_intercept: bool = True, w_init: np.ndarray | None = None, tol: float = 1e-7, max_iter: int = 25, chunk_size: int = 4096) -> tuple[np.ndarray, float]:
    """Solve dense L2 logistic regression via chunked damped Newton-IRLS."""
    x_arr = np.asarray(x, dtype=np.float64)
    y_arr = np.asarray(y, dtype=np.float64)
    n_obs, n_dim = x_arr.shape
    if n_obs == 0:
        return np.zeros(n_dim, dtype=np.float64), 0.0

    if fit_intercept:
        xa = np.empty((n_obs, n_dim + 1), dtype=np.float64)
        xa[:, :n_dim] = x_arr
        xa[:, n_dim] = 1.0
        pen = np.full(n_dim + 1, lam, dtype=np.float64)
        pen[n_dim] = 0.0
    else:
        xa = x_arr
        pen = np.full(n_dim, lam, dtype=np.float64)

    n_par = xa.shape[1]
    w = np.zeros(n_par, dtype=np.float64) if w_init is None else np.asarray(w_init, dtype=np.float64).copy()

    def _loss(z_vec: np.ndarray, w_vec: np.ndarray) -> float:
        return float(np.sum(np.logaddexp(0.0, z_vec) - y_arr * z_vec)) + 0.5 * float(np.sum(pen * w_vec * w_vec))

    z = xa @ w
    f_cur = _loss(z, w)
    for _ in range(max_iter):
        p = 1.0 / (1.0 + np.exp(-np.clip(z, -35.0, 35.0)))
        g = xa.T @ (p - y_arr) + pen * w
        if float(np.max(np.abs(g))) < tol:
            break
        wt = np.maximum(p * (1.0 - p), 1e-12)
        if n_obs * n_par <= 2_000_000:
            h_mat = (xa.T * wt) @ xa
        else:
            h_mat = np.zeros((n_par, n_par), dtype=np.float64)
            for s in range(0, n_obs, chunk_size):
                xs = xa[s : s + chunk_size]
                h_mat += (xs.T * wt[s : s + chunk_size]) @ xs
        h_mat[np.diag_indices(n_par)] += pen
        direction = -np.linalg.solve(h_mat, g)
        if float(np.max(np.abs(direction))) < tol * 0.1:
            break
        dg = float(np.dot(direction, g))
        step = 1.0
        w_next = w + direction
        z_next = xa @ w_next
        f_next = _loss(z_next, w_next)
        while f_next > f_cur + 1e-4 * step * dg and step > 1e-6:
            step *= 0.5
            w_next = w + step * direction
            z_next = xa @ w_next
            f_next = _loss(z_next, w_next)
        w, z, f_cur = w_next, z_next, f_next

    if not np.all(np.isfinite(w)):
        raise ValueError("Non-finite weights in logistic_l2_dense")
    if fit_intercept:
        return w[:n_dim], float(w[n_dim])
    return w, 0.0


def logistic_l2_sparse(x_mat: SparseMat, y: np.ndarray, lam: float, w_init: np.ndarray | None = None, tol: float = 1e-3, max_iter: int = 50, m_hist: int = 8) -> np.ndarray:
    """Solve un-intercepted L2 sparse logistic regression via Jacobi-preconditioned L-BFGS."""
    n_rows, n_cols = x_mat.shape
    y_arr = np.asarray(y, dtype=np.float64)
    if n_rows == 0 or n_cols == 0:
        return np.zeros(n_cols, dtype=np.float64)

    hdiag = 0.25 * x_mat.col_sq_sums() + lam
    sc = 1.0 / np.sqrt(np.maximum(hdiag, 1e-12))
    u = np.zeros(n_cols, dtype=np.float64) if w_init is None else (np.asarray(w_init, dtype=np.float64) / sc)

    def _fg(uv: np.ndarray) -> tuple[float, np.ndarray]:
        wv = uv * sc
        z = x_mat.matvec(wv)
        loss = float(np.sum(np.logaddexp(0.0, z) - y_arr * z)) + 0.5 * lam * float(np.dot(wv, wv))
        p = 1.0 / (1.0 + np.exp(-np.clip(z, -35.0, 35.0)))
        gw = x_mat.rmatvec(p - y_arr) + lam * wv
        return loss, gw * sc

    f, g = _fg(u)
    s_list: list[np.ndarray] = []
    y_list: list[np.ndarray] = []
    rho_list: list[float] = []

    for _ in range(max_iter):
        if float(np.max(np.abs(g))) < tol:
            break
        q = g.copy()
        alphas: list[float] = []
        for s_v, y_v, rho in zip(reversed(s_list), reversed(y_list), reversed(rho_list)):
            a = rho * float(np.dot(s_v, q))
            alphas.append(a)
            q -= a * y_v
        if s_list:
            sy = float(np.dot(s_list[-1], y_list[-1]))
            yy = float(np.dot(y_list[-1], y_list[-1]))
            r = q * (sy / yy) if yy > 0.0 else q
        else:
            r = q
        for s_v, y_v, rho, a in zip(s_list, y_list, rho_list, reversed(alphas)):
            b = rho * float(np.dot(y_v, r))
            r += s_v * (a - b)
        d = -r
        dg = float(np.dot(d, g))
        if dg >= 0.0:
            d = -g
            dg = float(np.dot(d, g))
        step = 1.0
        u_new = u + d
        f_new, g_new = _fg(u_new)
        for _ls in range(12):
            if f_new <= f + 1e-4 * step * dg:
                break
            step *= 0.5
            u_new = u + step * d
            f_new, g_new = _fg(u_new)
        sk = u_new - u
        yk = g_new - g
        sy = float(np.dot(sk, yk))
        if sy > 1e-14:
            if len(s_list) == m_hist:
                s_list.pop(0)
                y_list.pop(0)
                rho_list.pop(0)
            s_list.append(sk)
            y_list.append(yk)
            rho_list.append(1.0 / sy)
        u, f, g = u_new, f_new, g_new

    w = u * sc
    if not np.all(np.isfinite(w)):
        raise ValueError("Non-finite weights in logistic_l2_sparse")
    return w


def logistic_l2_gram(x_mat: SparseMat, gram: np.ndarray, y: np.ndarray, lam: float = 0.5, w_init: np.ndarray | None = None, tol: float = 5e-3, max_iter: int = 10) -> np.ndarray:
    """Solve un-intercepted L2 sparse logistic regression via Bohning MM + Gram PCG."""
    n_rows, n_cols = x_mat.shape
    y_arr = np.asarray(y, dtype=np.float64)
    if n_rows == 0 or n_cols == 0:
        return np.zeros(n_cols, dtype=np.float64)

    inv_d = 1.0 / np.maximum(0.25 * np.diag(gram) + lam, 1e-12)
    w = np.zeros(n_cols, dtype=np.float64) if w_init is None else np.asarray(w_init, dtype=np.float64).copy()
    z = np.zeros(n_rows, dtype=np.float64) if w_init is None else x_mat.matvec(w)

    def _mv_h(pv: np.ndarray) -> np.ndarray:
        return 0.25 * (gram @ pv) + lam * pv

    for _ in range(max_iter):
        p = 1.0 / (1.0 + np.exp(-np.clip(z, -35.0, 35.0)))
        g = x_mat.rmatvec(p - y_arr) + lam * w
        if float(np.max(np.abs(g))) < tol:
            break
        w += _pcg_solve(_mv_h, inv_d, -g, stop_sq=1e-4 * float(np.dot(g, g)), max_iter=15)
        z = x_mat.matvec(w)

    if not np.all(np.isfinite(w)):
        raise ValueError("Non-finite weights in logistic_l2_gram")
    return w


def _bt_underdetermined_cov_diag(x_mat: SparseMat, sw: np.ndarray, lam: float) -> np.ndarray:
    """Compute diag((S^T S + lam I)^-1) via Woodbury without materializing dense S."""
    n_matches, n_players = x_mat.n_rows, x_mat.n_cols
    if x_mat.rows.size == 0:
        return np.full(n_players, 1.0 / lam, dtype=np.float64)
    sw_vals = x_mat.vals * sw[x_mat.rows]
    order = np.lexsort((x_mat.rows, x_mat.cols))
    cs, rs, vs = x_mat.cols[order], x_mat.rows[order], sw_vals[order]
    if cs.size > 1 and np.any((cs[1:] == cs[:-1]) & (rs[1:] == rs[:-1])):
        raise ValueError("bradley_terry_fit requires unique (row, col) entries in SparseMat")
    bounds = np.flatnonzero(cs[1:] != cs[:-1]) + 1
    starts = np.concatenate(([0], bounds))
    ends = np.concatenate((bounds, [cs.size]))

    b_mat = np.zeros((n_matches, n_matches), dtype=np.float64)
    single_items: list[tuple[int, int, float]] = []
    small_spans: list[tuple[int, int, int]] = []
    dense_pids: list[int] = []
    dense_spans: list[tuple[int, int]] = []
    dense_col_threshold = 256
    for p_id, st, en in zip(cs[starts], starts, ends):
        span = int(en - st)
        if span == 1:
            r0 = int(rs[st])
            v0 = float(vs[st])
            b_mat[r0, r0] += v0 * v0
            single_items.append((int(p_id), r0, v0))
        elif span <= dense_col_threshold:
            rr = rs[st:en]
            vv = vs[st:en]
            b_mat[np.ix_(rr, rr)] += np.outer(vv, vv)
            small_spans.append((int(p_id), int(st), int(en)))
        else:
            dense_pids.append(int(p_id))
            dense_spans.append((int(st), int(en)))
    if dense_spans:
        d_mat = np.zeros((n_matches, len(dense_spans)), dtype=np.float64)
        for j, (st, en) in enumerate(dense_spans):
            d_mat[rs[st:en], j] = vs[st:en]
        b_mat += d_mat @ d_mat.T
    b_mat[np.diag_indices(n_matches)] += lam
    b_inv = np.linalg.inv(b_mat)

    q = np.zeros(n_players, dtype=np.float64)
    for p_id, r0, v0 in single_items:
        q[p_id] = v0 * v0 * b_inv[r0, r0]
    for p_id, st, en in small_spans:
        rr = rs[st:en]
        vv = vs[st:en]
        q[p_id] = vv @ (b_inv[np.ix_(rr, rr)] @ vv)
    if dense_spans:
        q[dense_pids] = np.sum(d_mat * (b_inv @ d_mat), axis=0)
    return np.maximum(0.0, (1.0 - q) / lam)


def bradley_terry_fit(x_mat: SparseMat, y: np.ndarray, lam: float = 0.5, w_init: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray]:
    """Fit L2 Bradley-Terry model and return (theta, hessian_inv_diag)."""
    n_matches, n_players = x_mat.n_rows, x_mat.n_cols
    y_arr = np.asarray(y, dtype=np.float64)
    theta = logistic_l2_sparse(x_mat, y_arr, lam=lam, w_init=w_init, tol=1e-5, max_iter=120, m_hist=12)

    lg = x_mat.matvec(theta)
    probs = 1.0 / (1.0 + np.exp(-np.clip(lg, -30.0, 30.0)))
    w = probs * (1.0 - probs)
    sw = np.sqrt(w)

    import schur_se
    cov_diag = schur_se.bt_schur_cov_diag(x_mat, sw, lam) if n_matches > 0 else None
    if cov_diag is not None:
        return theta, cov_diag
    if 0 < n_matches < n_players:
        cov_diag = _bt_underdetermined_cov_diag(x_mat, sw, lam)
    else:
        # Weighted Gram X^T diag(w) X via SparseMat scaled by sqrt(w)
        xw = SparseMat(
            n_matches,
            x_mat.n_sparse,
            x_mat.rows,
            x_mat.cols,
            x_mat.vals * sw[x_mat.rows],
            col2d=x_mat.col2d,
            val2d=x_mat.val2d * sw[:, None],
        )
        h_mat = xw.gram_matrix()
        h_mat[np.diag_indices(n_players)] += lam
        cov_diag = np.maximum(0.0, np.diag(np.linalg.inv(h_mat)))
    return theta, cov_diag


def pearson_r(x: Iterable[float] | np.ndarray, y: Iterable[float] | np.ndarray) -> float:
    """Compute Pearson correlation coefficient without scipy."""
    ax = np.asarray(x, dtype=np.float64)
    ay = np.asarray(y, dtype=np.float64)
    if ax.size < 2:
        return 0.0
    dx = ax - ax.mean()
    dy = ay - ay.mean()
    den = math.sqrt(float(np.dot(dx, dx) * np.dot(dy, dy)))
    if den <= 1e-18:
        return 0.0
    return float(max(-1.0, min(1.0, np.dot(dx, dy) / den)))


def _rankdata_average(a: np.ndarray) -> np.ndarray:
    """Compute average-tie ranks matching scipy.stats.rankdata(method='average')."""
    n = int(a.size)
    if n == 0:
        return np.empty(0, dtype=np.float64)
    order = np.argsort(a, kind="mergesort")
    s_ord = a[order]
    bounds = np.flatnonzero(s_ord[1:] != s_ord[:-1]) + 1
    starts = np.concatenate(([0], bounds))
    ends = np.concatenate((bounds, [n]))
    ranks = np.repeat(0.5 * (starts + 1 + ends), ends - starts)
    out = np.empty(n, dtype=np.float64)
    out[order] = ranks
    return out


def spearman_r(x: Iterable[float] | np.ndarray, y: Iterable[float] | np.ndarray) -> float:
    """Compute tie-adjusted Spearman rank correlation without scipy."""
    ax = np.asarray(x, dtype=np.float64)
    ay = np.asarray(y, dtype=np.float64)
    if ax.size < 2:
        return 0.0
    return pearson_r(_rankdata_average(ax), _rankdata_average(ay))


def brier_score(y_true: np.ndarray, y_prob: np.ndarray) -> float:
    """Return mean squared error between binary labels and predicted probabilities."""
    yt = np.asarray(y_true, dtype=np.float64)
    yp = np.asarray(y_prob, dtype=np.float64)
    d = yp - yt
    return float(np.mean(d * d))


def log_loss_binary(y_true: np.ndarray, y_prob: np.ndarray, eps: float = 1e-15) -> float:
    """Return binary cross-entropy loss matching sklearn.metrics.log_loss."""
    yt = np.asarray(y_true, dtype=np.float64)
    yp = np.clip(np.asarray(y_prob, dtype=np.float64), eps, 1.0 - eps)
    return float(-np.mean(yt * np.log(yp) + (1.0 - yt) * np.log(1.0 - yp)))


def roc_auc_binary(y_true: np.ndarray, y_score: np.ndarray) -> float:
    """Return binary ROC AUC using exact tie-adjusted Mann-Whitney U statistic."""
    yt = np.asarray(y_true, dtype=np.float64)
    ys = np.asarray(y_score, dtype=np.float64)
    pos = yt > 0.5
    n_pos = int(pos.sum())
    n_neg = int(yt.size) - n_pos
    if n_pos == 0 or n_neg == 0:
        raise ValueError("roc_auc_binary requires both positive and negative classes")
    ranks = _rankdata_average(ys)
    pos_rank_sum = float(ranks[pos].sum())
    return (pos_rank_sum - n_pos * (n_pos + 1) * 0.5) / (n_pos * n_neg)


def group_kfold_splits(groups: np.ndarray | list, n_splits: int = 5) -> list[tuple[np.ndarray, np.ndarray]]:
    """Return exact sklearn-equivalent GroupKFold (train_idx, val_idx) splits."""
    g_arr = np.asarray(groups)
    _, group_inv, n_samples_per_group = np.unique(g_arr, return_inverse=True, return_counts=True)
    n_groups = len(n_samples_per_group)
    n_samples_per_fold = np.zeros(n_splits, dtype=np.int64)
    group_to_fold = np.zeros(n_groups, dtype=np.int32)
    indices = np.argsort(n_samples_per_group)[::-1]
    for g_idx in indices:
        f = int(np.argmin(n_samples_per_fold))
        n_samples_per_fold[f] += n_samples_per_group[g_idx]
        group_to_fold[g_idx] = f
    sample_folds = group_to_fold[group_inv]
    return [(np.flatnonzero(sample_folds != f), np.flatnonzero(sample_folds == f)) for f in range(n_splits)]


def kmeans_fit(
    x: np.ndarray,
    n_clusters: int,
    seed: int = 0,
    n_init: int = 10,
    max_iter: int = 300,
) -> np.ndarray:
    """Cluster rows of x with greedy multi-trial k-means++ initialization and Lloyd iterations."""
    x_arr = np.asarray(x, dtype=np.float64)
    n_obs, n_dim = x_arr.shape
    if n_obs == 0 or n_clusters <= 1:
        return np.zeros(n_obs, dtype=np.int32)
    xc = x_arr - x_arr.mean(axis=0)
    rng = np.random.default_rng(seed)
    x_sq = np.einsum("ij,ij->i", xc, xc)
    tol_abs = 1e-4 * float(np.mean(np.var(xc, axis=0)))
    n_trials = 2 + int(math.log(n_clusters))
    best_inertia = math.inf
    best_labels = np.zeros(n_obs, dtype=np.int32)

    for _ in range(max(1, n_init)):
        centers = np.empty((n_clusters, n_dim), dtype=np.float64)
        centers[0] = xc[int(rng.integers(0, n_obs))]
        c0_sq = float(np.dot(centers[0], centers[0]))
        d2 = np.maximum(0.0, x_sq + c0_sq - 2.0 * (xc @ centers[0]))
        pot = float(d2.sum())
        for c_i in range(1, n_clusters):
            if pot <= 0.0:
                centers[c_i] = xc[int(rng.integers(0, n_obs))]
                continue
            rands = rng.random(n_trials) * pot
            cand_ids = np.minimum(np.searchsorted(np.cumsum(d2), rands), n_obs - 1)
            cands = xc[cand_ids]
            c_sq = np.einsum("ij,ij->i", cands, cands)
            dist_to_cands = np.maximum(0.0, c_sq[:, None] + x_sq[None, :] - 2.0 * (cands @ xc.T))
            cand_d2 = np.minimum(dist_to_cands, d2[None, :])
            cand_pots = cand_d2.sum(axis=1)
            best_j = int(np.argmin(cand_pots))
            centers[c_i] = cands[best_j]
            d2 = cand_d2[best_j]
            pot = float(cand_pots[best_j])

        labels = np.full(n_obs, -1, dtype=np.int32)
        eye_k = np.eye(n_clusters, dtype=np.float64)
        for _it in range(max_iter):
            c_sq = np.einsum("ij,ij->i", centers, centers)
            dists = np.maximum(0.0, x_sq[:, None] + c_sq[None, :] - 2.0 * (xc @ centers.T))
            new_labels = np.argmin(dists, axis=1).astype(np.int32)
            old_centers = centers.copy()
            counts = np.bincount(new_labels, minlength=n_clusters)
            sums = eye_k[new_labels].T @ xc
            nz = counts > 0
            centers[nz] = sums[nz] / counts[nz, None]
            if not np.all(nz):
                d2_cur = dists[np.arange(n_obs), new_labels]
                for c_i in np.flatnonzero(~nz):
                    far = int(np.argmax(d2_cur))
                    centers[c_i] = xc[far]
                    d2_cur[far] = -1.0
            shift = float(np.sum((centers - old_centers) ** 2))
            if np.array_equal(new_labels, labels) or shift <= tol_abs:
                labels = new_labels
                break
            labels = new_labels
        inertia = float(np.sum((xc - centers[labels]) ** 2))
        if inertia < best_inertia:
            best_inertia = inertia
            best_labels = labels
    return best_labels


from ml_features import (  # noqa: E402,F401
    MARKOV_BIN_NAMES,
    build_libero_threat_features,
    eval_markov_fold,
    make_bin_arrays,
    prep_markov_kinds,
    vec_power_bins,
)
