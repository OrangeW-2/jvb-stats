  // SHARED STATE HELPERS, SANITIZATION, STORAGE, CLIPBOARD, FETCH & MODALS
  const hasOwn = (obj, key) => Object.prototype.hasOwnProperty.call(obj, key);

  function esc(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  const INVIS_NAME_RE = /[\u0000-\u001F\u007F-\u009F\u034F\u061C\u115F\u1160\u17B4\u17B5\u180E\u200B-\u200F\u202A-\u202E\u2060-\u206F\u3164\uFEFF\uFFA0]|\uDB40[\uDC00-\uDC7F]/g;
  const BIDI_CTRL_RE = /[\u202A-\u202E\u2066-\u2069\u061C\u200E\u200F\x00-\x1f\x7f]/g;

  function safeName(name, sid4) {
    const raw = String(name ?? "");
    const vis = raw.replace(INVIS_NAME_RE, "").trim();
    if (!vis) return sid4 ? `Unnamed (${sid4})` : "Unnamed";
    return raw.replace(BIDI_CTRL_RE, "").trim();
  }

  function storageGet(key, fallback = null) {
    try {
      const v = localStorage.getItem(key);
      return v === null ? fallback : v;
    } catch (_) {
      return fallback;
    }
  }

  function storageSet(key, val) {
    try {
      localStorage.setItem(key, String(val));
      return true;
    } catch (_) {
      return false;
    }
  }

  const _copyTimers = new WeakMap();
  const _copyOrigLabel = new WeakMap();

  function _legacyCopyText(str, anchorEl) {
    if (typeof document === "undefined" || !document.body) return false;
    const prevFocus = document.activeElement;
    const sel = typeof window !== "undefined" && typeof window.getSelection === "function"
      ? window.getSelection() : null;
    const savedRanges = [];
    if (sel) {
      for (let i = 0; i < sel.rangeCount; i++) savedRanges.push(sel.getRangeAt(i));
    }
    const container = (anchorEl && typeof anchorEl.closest === "function"
      && anchorEl.closest('.modal-box, [role="dialog"], dialog')) || document.body;
    const ta = document.createElement("textarea");
    ta.value = str;
    ta.setAttribute("readonly", "");
    ta.setAttribute("aria-hidden", "true");
    ta.tabIndex = -1;
    // Rendered offscreen at >=16px so Firefox/Safari allow selection and iOS Safari does not auto-zoom.
    ta.style.cssText = "position:fixed;top:0;left:-9999px;width:2em;height:2em;padding:0;border:0;outline:0;box-shadow:none;background:transparent;font-size:16px;opacity:0;pointer-events:none;";
    container.appendChild(ta);
    let ok = false;
    try {
      if (typeof ta.focus === "function") ta.focus({ preventScroll: true });
      if (typeof ta.select === "function") ta.select();
      if (typeof ta.setSelectionRange === "function") ta.setSelectionRange(0, str.length);
      ok = !!document.execCommand("copy");
      // Older iOS Safari can reject execCommand on readonly textareas without a Range selection.
      if (!ok && sel && typeof document.createRange === "function") {
        ta.contentEditable = "true";
        ta.readOnly = false;
        const range = document.createRange();
        range.selectNodeContents(ta);
        sel.removeAllRanges();
        sel.addRange(range);
        if (typeof ta.setSelectionRange === "function") ta.setSelectionRange(0, str.length);
        ok = !!document.execCommand("copy");
      }
    } catch (_) {
      ok = false;
    } finally {
      ta.remove();
      if (sel) {
        try {
          sel.removeAllRanges();
          for (const r of savedRanges) sel.addRange(r);
        } catch (_) {}
      }
      if (prevFocus && prevFocus.isConnected && typeof prevFocus.focus === "function") {
        try { prevFocus.focus({ preventScroll: true }); } catch (_) {}
      }
    }
    return ok;
  }

  async function copyText(text, btnEl, labelEl, copiedMsg = "Copied") {
    const str = String(text ?? "");
    let ok = false;
    const canAsyncClip = typeof window !== "undefined" && window.isSecureContext !== false
      && typeof navigator !== "undefined" && navigator.clipboard && typeof navigator.clipboard.writeText === "function";
    if (canAsyncClip) {
      try {
        await navigator.clipboard.writeText(str);
        ok = true;
      } catch (_) {}
    }
    if (!ok) ok = _legacyCopyText(str, btnEl);
    const target = labelEl || btnEl;
    if (target) {
      if (!_copyOrigLabel.has(target)) _copyOrigLabel.set(target, target.textContent);
      const prevTimer = _copyTimers.get(target);
      if (prevTimer) clearTimeout(prevTimer);
      target.textContent = ok ? copiedMsg : "Copy failed";
      if (btnEl) btnEl.classList.toggle("is-copied", ok);
      const tid = setTimeout(() => {
        target.textContent = _copyOrigLabel.get(target) ?? "";
        if (btnEl) btnEl.classList.remove("is-copied");
        _copyTimers.delete(target);
      }, 1600);
      _copyTimers.set(target, tid);
    }
    return ok;
  }

  function debounce(fn, waitMs = 150) {
    let tid = 0;
    return function (...args) {
      if (tid) clearTimeout(tid);
      const ctx = this;
      tid = setTimeout(() => {
        tid = 0;
        fn.apply(ctx, args);
      }, waitMs);
    };
  }

  function rafThrottle(fn) {
    let rafId = 0;
    let lastArgs = null;
    let lastThis = null;
    return function (...args) {
      lastArgs = args;
      lastThis = this;
      if (rafId) return;
      rafId = requestAnimationFrame(() => {
        rafId = 0;
        const a = lastArgs;
        const ctx = lastThis;
        lastArgs = null;
        lastThis = null;
        fn.apply(ctx, a);
      });
    };
  }

  async function fetchJsonWithTimeout(url, timeoutMs = 15000) {
    const ctrl = typeof AbortController !== "undefined" ? new AbortController() : null;
    let timedOut = false;
    const tid = ctrl ? setTimeout(() => { timedOut = true; ctrl.abort(); }, timeoutMs) : 0;
    try {
      const res = await fetch(url, ctrl ? { signal: ctrl.signal } : undefined);
      if (!res.ok) throw new Error(`HTTP ${res.status} fetching ${url}`);
      try {
        return await res.json();
      } catch (parseErr) {
        const msg = parseErr && parseErr.message ? parseErr.message : String(parseErr);
        throw new Error(`Invalid JSON from ${url}: ${msg}`);
      }
    } catch (err) {
      if (timedOut || (err && err.name === "AbortError")) {
        throw new Error(`Request timed out after ${Math.round(timeoutMs / 1000)}s fetching ${url}`);
      }
      throw err instanceof Error ? err : new Error(String(err));
    } finally {
      if (tid) clearTimeout(tid);
    }
  }

  function showDataSkewBanner() {
    const banner = document.getElementById("data-skew-banner");
    if (banner) banner.classList.remove("hidden");
    const reloadBtn = document.getElementById("data-skew-reload");
    if (reloadBtn && !reloadBtn.dataset.boundReload) {
      reloadBtn.dataset.boundReload = "1";
      reloadBtn.addEventListener("click", () => window.location.reload());
    }
  }

  const _modalReturnFocus = new WeakMap();
  const _modalTrapBound = new WeakSet();
  const MODAL_FOCUSABLE_SEL = 'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

  function isAnyModalOpen() {
    return !!document.querySelector(".modal-bg:not(.hidden)");
  }

  function _getModalFocusables(modalEl) {
    return Array.from(modalEl.querySelectorAll(MODAL_FOCUSABLE_SEL))
      .filter(el => el.offsetParent !== null || el === document.activeElement);
  }

  function openModal(modalEl, focusTarget = null) {
    if (!modalEl) return;
    const wasHidden = modalEl.classList.contains("hidden");
    if (wasHidden && document.activeElement && typeof document.activeElement.focus === "function") {
      _modalReturnFocus.set(modalEl, document.activeElement);
    }
    if (!_modalTrapBound.has(modalEl)) {
      _modalTrapBound.add(modalEl);
      modalEl.addEventListener("keydown", e => {
        if (e.key !== "Tab" || modalEl.classList.contains("hidden")) return;
        const focusables = _getModalFocusables(modalEl);
        if (!focusables.length) {
          e.preventDefault();
          return;
        }
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        if (e.shiftKey) {
          if (document.activeElement === first || !modalEl.contains(document.activeElement)) {
            e.preventDefault();
            last.focus();
          }
        } else if (document.activeElement === last || !modalEl.contains(document.activeElement)) {
          e.preventDefault();
          first.focus();
        }
      });
    }
    modalEl.classList.remove("hidden");
    document.body.style.overflow = "hidden";
    const target = focusTarget || _getModalFocusables(modalEl)[0] || modalEl;
    if (target) {
      if (target === modalEl && !modalEl.hasAttribute("tabindex")) modalEl.setAttribute("tabindex", "-1");
      if (typeof target.focus === "function") target.focus({ preventScroll: true });
    }
  }

  function closeModal(modalEl) {
    if (!modalEl) return;
    modalEl.classList.add("hidden");
    if (!isAnyModalOpen()) document.body.style.overflow = "";
    const prev = _modalReturnFocus.get(modalEl);
    _modalReturnFocus.delete(modalEl);
    if (prev && prev.isConnected && typeof prev.focus === "function") {
      prev.focus({ preventScroll: true });
    }
  }

  function bindKeyActivate(el, fn) {
    if (!el || el.dataset.boundKeyAct) return;
    el.dataset.boundKeyAct = "1";
    el.addEventListener("keydown", e => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        fn(e);
      }
    });
  }

  function getLiberoEff(lb) {
    if (!lb) return null;
    return lb.l_eff_base !== undefined && lb.l_eff_base !== null ? lb.l_eff_base : (lb.l_eff ?? null);
  }

  function svgEl(tag, attrs = {}, text = null) {
    const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
    if (text !== null) el.textContent = text;
    return el;
  }

  function fmt(v, d = 2, plus = false) {
    if (v === null || v === undefined || Number.isNaN(v)) return "-";
    const s = Number(v).toFixed(d);
    return (plus && Number(v) > 0) ? "+" + s : s;
  }

  function fmtPct(v, d = 1, plus = false) {
    return (v === null || v === undefined || Number.isNaN(v)) ? "-" : fmt(100 * Number(v), d, plus) + "%";
  }

  function fmtStreak(st) {
    if (!st) return "-";
    return st > 0 ? `${st}W` : `${Math.abs(st)}L`;
  }

  // Simple-mode role normalization: 100 = qualified role average, 15 pts = 1 SD.
  const SIMPLE_NORM_AVG = 100;
  const SIMPLE_NORM_STEP = 15;
  const NORM_GOLD_MIN = 130;
  const NORM_POS_MIN = 115;
  const NORM_MID_MIN = 95;
  const NORM_WARN_MIN = 85;

  function fitNormStats(vals) {
    const clean = vals.filter(v => v !== null && v !== undefined && Number.isFinite(v));
    const n = clean.length;
    if (!n) return { mean: 0, sd: 1 };
    const mean = clean.reduce((s, v) => s + v, 0) / n;
    if (n < 2) return { mean, sd: 1 };
    const variance = clean.reduce((s, v) => s + (v - mean) * (v - mean), 0) / (n - 1);
    const sd = Math.sqrt(variance);
    return { mean, sd: sd > 1e-9 ? sd : 1 };
  }

  function normScore(val, stats) {
    if (val === null || val === undefined || !Number.isFinite(val) || !stats) return null;
    return SIMPLE_NORM_AVG + SIMPLE_NORM_STEP * ((val - stats.mean) / stats.sd);
  }

  function normDelta(delta, stats) {
    if (delta === null || delta === undefined || !Number.isFinite(delta) || !stats) return null;
    return SIMPLE_NORM_STEP * (delta / stats.sd);
  }

  function fmtNorm(val, stats) {
    const s = normScore(val, stats);
    return s === null ? "-" : String(Math.round(s));
  }

  function fmtNormDelta(delta, stats) {
    const d = normDelta(delta, stats);
    if (d === null) return "-";
    const r = Math.round(d);
    return (r > 0 ? "+" : "") + String(r);
  }

  function normBandClass(score, qualified = true) {
    if (!qualified) return "norm-small";
    const r = Math.round(score);
    if (r >= NORM_GOLD_MIN) return "norm-gold";
    if (r >= NORM_POS_MIN) return "norm-pos";
    if (r >= NORM_MID_MIN) return "norm-mid";
    if (r >= NORM_WARN_MIN) return "norm-warn";
    return "norm-neg";
  }

  function normValuePillHtml(val, stats, text, qualified = true, tip = "") {
    const s = normScore(val, stats);
    if (s === null) return "-";
    const cls = normBandClass(Math.round(s), qualified);
    return `<span class="norm-pill ${cls}"${tip ? ` title="${esc(tip)}"` : ""}>${esc(text)}</span>`;
  }

  function normPillHtml(val, stats, qualified = true, tip = "") {
    const s = normScore(val, stats);
    if (s === null) return "-";
    const r = Math.round(s);
    return normValuePillHtml(val, stats, qualified ? String(r) : `~${r}*`, qualified, tip);
  }

  function sPct(val, vals) {
    if (!vals.length || val === null || val === undefined || Number.isNaN(val)) return 50;
    let c = 0;
    for (const v of vals) if (v <= val) c++;
    return Math.max(1, Math.min(99, Math.round((100 * c) / vals.length)));
  }

  function sTier(pct) {
    if (pct >= 88) return "Elite";
    if (pct >= 70) return "Strong";
    if (pct >= 45) return "Solid";
    if (pct >= 25) return "Average";
    return "Developing";
  }

  function sBarColor(pct) {
    return pct >= 80 ? "var(--pos)" : (pct >= 50 ? "var(--accent)" : (pct >= 25 ? "var(--warn)" : "var(--ink-muted)"));
  }

  function sOrd(n) {
    const m = n % 100;
    if (m >= 11 && m <= 13) return `${n}th`;
    const r = n % 10;
    return `${n}${r === 1 ? "st" : (r === 2 ? "nd" : (r === 3 ? "rd" : "th"))}`;
  }

  const VB_WATERMARK_SVG = `<svg class="vb-watermark" viewBox="0 0 32 32" fill="none" aria-hidden="true"><circle cx="16" cy="16" r="14" stroke="#ffffff" stroke-width="1.6" /><path stroke="#ffffff" stroke-width="1.4" d="M16 16Q19.6 9.8 16 2M16 16Q19.57 22.22 28.12 23M16 16Q8.83 15.98 3.88 23M17.75 10.51Q23.8 13.6 29.31 11.67M19.88 20.26Q14.18 23.95 13.09 29.69M10.37 17.23Q10.02 10.45 5.6 6.63" /></svg>`;

  function roundedPolyPath(pts, cornerR) {
    const n = pts.length;
    let d = "";
    for (let i = 0; i < n; i++) {
      const p0 = pts[(i - 1 + n) % n], p1 = pts[i], p2 = pts[(i + 1) % n];
      const v1x = p0[0] - p1[0], v1y = p0[1] - p1[1];
      const v2x = p2[0] - p1[0], v2y = p2[1] - p1[1];
      const l1 = Math.hypot(v1x, v1y) || 1, l2 = Math.hypot(v2x, v2y) || 1;
      const cr = Math.min(cornerR, l1 * 0.32, l2 * 0.32);
      const ax = p1[0] + (v1x / l1) * cr, ay = p1[1] + (v1y / l1) * cr;
      const bx = p1[0] + (v2x / l2) * cr, by = p1[1] + (v2y / l2) * cr;
      d += (i === 0 ? `M ${ax.toFixed(1)} ${ay.toFixed(1)}` : ` L ${ax.toFixed(1)} ${ay.toFixed(1)}`) +
           ` Q ${p1[0].toFixed(1)} ${p1[1].toFixed(1)} ${bx.toFixed(1)} ${by.toFixed(1)}`;
    }
    return d + " Z";
  }

  function rankBadgeHtml(rk) {
    return `<span class="s-rank-badge ${rk === 1 ? "is-r1" : (rk <= 3 ? "is-top" : "")}">${rk}</span>`;
  }

  function placeTooltip(el, e, maxW = 270, maxH = 150) {
    const left = Math.max(8, Math.min(window.innerWidth - maxW - 8, e.clientX + 14));
    const top = Math.max(8, Math.min(window.innerHeight - maxH - 8, e.clientY - 18));
    el.style.left = left + "px";
    el.style.top = top + "px";
  }

  // Keep checkboxes synced with JS state on initial load and bfcache/soft-reload restoration.
  const _boundChecks = [];
  function bindStateCheck(id, stateKey, onChange) {
    const el = document.getElementById(id);
    if (!el) return null;
    el.checked = Boolean(state[stateKey]);
    _boundChecks.push([el, stateKey]);
    el.addEventListener("change", e => {
      state[stateKey] = e.target.checked;
      onChange(e.target.checked);
    });
    return el;
  }
  window.addEventListener("pageshow", e => {
    if (!e.persisted) return;
    for (const [el, stateKey] of _boundChecks) el.checked = Boolean(state[stateKey]);
  });
