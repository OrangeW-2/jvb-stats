  // SHAREABLE URLS, HISTORY HYDRATION & ROUTER INIT
  let _matchResolveSeq = 0;
  function encodePlayerParam(pl) {
    if (!pl) return "";
    const d = String(pl.id || "").replace(/\D/g, "");
    return d ? `${pl.name}~${d}` : pl.name;
  }

  function findPlayerByParam(raw) {
    const q = String(raw || "").trim();
    if (!q) return { mmrIdx: -1, pbpIdx: -1 };
    const tilde = q.lastIndexOf("~");
    const namePart = tilde >= 0 ? q.slice(0, tilde) : q;
    const digitPart = tilde >= 0 ? q.slice(tilde + 1).replace(/\D/g, "") : "";
    const digitsOf = x => String(x.id || "").replace(/\D/g, "");
    const matchIn = arr => {
      if (digitPart) {
        if (namePart) {
          const hit = arr.find(x => x.name.toLowerCase() === namePart.toLowerCase() && digitsOf(x).endsWith(digitPart));
          if (hit) return hit;
        }
        const digitHits = arr.filter(x => digitsOf(x) === digitPart || (digitPart.length >= 4 && digitsOf(x).endsWith(digitPart)));
        if (digitHits.length === 1) return digitHits[0];
      }
      const low = q.toLowerCase();
      return arr.find(x => x.name === q) || arr.find(x => x.name.toLowerCase() === low) || arr.find(x => String(x.id || "").toLowerCase().endsWith(low)) || null;
    };
    const m = matchIn(mmrPlayers);
    if (m) return { mmrIdx: m.idx, pbpIdx: pbpByMmrIdx.has(m.idx) ? pbpByMmrIdx.get(m.idx).idx : -1 };
    const p = matchIn(players);
    if (p) return { mmrIdx: p.mmr_idx, pbpIdx: p.idx };
    return { mmrIdx: -1, pbpIdx: -1 };
  }

  function updateDocumentTitle() {
    const base = "Just Volleyball Stats";
    const isSimple = state.viewMode === "simple";
    const tab = isSimple ? state.simpleTab : state.tab;
    if ((isSimple && tab === "player") || (!isSimple && tab === "profile")) {
      const pl = (isSimple && state.simplePbpOnlyIdx >= 0) ? players[state.simplePbpOnlyIdx] : mmrPlayers[state.profileIdx];
      document.title = pl ? `${pl.name}${pl.is_blacklisted ? " [BLACKLISTED]" : ""} - ${base}` : base;
    } else if (tab === "compare") {
      const aPl = isSimple ? mmrPlayers[state.simpleCmpA] : players[state.cmpA];
      const bPl = isSimple ? mmrPlayers[state.simpleCmpB] : players[state.cmpB];
      document.title = (aPl && bPl) ? `${aPl.name} vs ${bPl.name} - ${base}` : base;
    } else {
      document.title = base;
    }
  }

  function syncUrlState({ push = true } = {}) {
    updateDocumentTitle();
    try {
      const url = new URL(window.location.href);
      const sp = new URLSearchParams();
      const isSimple = state.viewMode === "simple";
      const tab = isSimple ? state.simpleTab : state.tab;
      sp.set("mode", state.viewMode);
      sp.set("tab", tab);
      if (isSimple && tab === "roles") sp.set("role", state.simpleRole);
      else if (!isSimple && tab === "specialists") sp.set("role", state.specMode);
      if (isSimple && tab === "player") {
        const pl = state.simplePbpOnlyIdx >= 0 ? players[state.simplePbpOnlyIdx] : mmrPlayers[state.profileIdx];
        if (pl) sp.set("p", encodePlayerParam(pl));
        if (state.pcTab === "matches" || state.pcTab === "roles" || state.pcTab === "duos") sp.set("sub", state.pcTab);
      } else if (!isSimple && tab === "profile") {
        if (mmrPlayers[state.profileIdx]) sp.set("p", encodePlayerParam(mmrPlayers[state.profileIdx]));
      }
      if (tab === "compare") {
        const aPl = isSimple ? mmrPlayers[state.simpleCmpA] : players[state.cmpA];
        const bPl = isSimple ? mmrPlayers[state.simpleCmpB] : players[state.cmpB];
        if (aPl) sp.set("a", encodePlayerParam(aPl));
        if (bPl) sp.set("b", encodePlayerParam(bPl));
      }
      if (state.openMatchIdx >= 0) sp.set("match", getMatchParam(state.openMatchIdx));
      const nextSearch = "?" + sp.toString();
      if (window.location.search === nextSearch) return;
      url.search = nextSearch;
      window.history[push ? "pushState" : "replaceState"](null, "", url.toString());
    } catch (_) {}
  }

  function applyUrlState(searchStr, opts = {}) {
    const sp = new URLSearchParams(searchStr || "");
    const qMode = (sp.get("mode") || "").trim().toLowerCase();
    const savedMode = storageGet(VIEW_MODE_KEY, null);
    const mode = (qMode === "simple" || qMode === "advanced")
      ? qMode
      : (opts.fromInit && (savedMode === "simple" || savedMode === "advanced") ? savedMode : "simple");

    const qRole = (sp.get("role") || "").trim().toLowerCase();
    if (hasOwn(ROLE_CFG, qRole) && (qRole !== "blk" || hasBlockers)) state.simpleRole = qRole;
    if (qRole === "srv" || (qRole === "blk" && hasBlockers)) {
      state.specMode = qRole;
      const sB = document.getElementById("r-spec-mode-srv"), bB = document.getElementById("r-spec-mode-blk");
      if (sB && bB) {
        sB.classList.toggle("is-active", qRole === "srv"); sB.setAttribute("aria-pressed", String(qRole === "srv"));
        bB.classList.toggle("is-active", qRole === "blk"); bB.setAttribute("aria-pressed", String(qRole === "blk"));
      }
    }

    const qSub = (sp.get("sub") || "").trim().toLowerCase();
    if (qSub === "matches" || qSub === "roles" || qSub === "duos") state.pcTab = qSub;

    const rawP = (sp.get("p") || "").trim();
    const pHit = findPlayerByParam(rawP);
    const nfEl = document.getElementById("pc-not-found");
    if (nfEl) {
      if (rawP && pHit.mmrIdx < 0 && pHit.pbpIdx < 0) {
        nfEl.textContent = `Player "${rawP}" was not found in the current leaderboard dataset.`;
        nfEl.classList.remove("hidden");
      } else {
        nfEl.textContent = "";
        nfEl.classList.add("hidden");
      }
    }

    if (pHit.mmrIdx >= 0) {
      if (state.profileIdx !== pHit.mmrIdx) state.profLogLimit = 25;
      state.simplePbpOnlyIdx = -1;
      state.profileIdx = pHit.mmrIdx;
      const pl = mmrPlayers[pHit.mmrIdx];
      state.profSelectedGame = pl.timeline ? Math.max(0, pl.timeline.length - 1) : -1;
      const profSel = document.getElementById("prof-select");
      if (profSel && profSel.options.length) profSel.value = String(pHit.mmrIdx);
      const pbp = pbpByMmrIdx.get(pHit.mmrIdx);
      state.pinned = pbp || null; state.pinnedMmr = pbp ? null : pl;
    } else if (pHit.pbpIdx >= 0) {
      state.simplePbpOnlyIdx = pHit.pbpIdx;
      state.pinned = players[pHit.pbpIdx]; state.pinnedMmr = null;
    }

    const aHit = findPlayerByParam(sp.get("a")), bHit = findPlayerByParam(sp.get("b"));
    if (aHit.mmrIdx >= 0) state.simpleCmpA = aHit.mmrIdx;
    if (bHit.mmrIdx >= 0) state.simpleCmpB = bHit.mmrIdx;
    if (aHit.pbpIdx >= 0) { state.cmpA = aHit.pbpIdx; const el = document.getElementById("cmp-a"); if (el && el.options.length) el.value = String(aHit.pbpIdx); }
    if (bHit.pbpIdx >= 0) { state.cmpB = bHit.pbpIdx; const el = document.getElementById("cmp-b"); if (el && el.options.length) el.value = String(bHit.pbpIdx); }

    const qTab = (sp.get("tab") || "").trim().toLowerCase();
    const validSimple = ["home", "player", "roles", "compare", "about"];
    const validAdv = ["scatter", "spiker", "setter", "libero", "specialists", "compare", "profile", "engine", "about"];
    let advTab = null;
    const hasPlayerParam = pHit.mmrIdx >= 0 || pHit.pbpIdx >= 0;
    if (mode === "simple") {
      state.simpleTab = validSimple.includes(qTab) ? qTab : (hasPlayerParam ? "player" : (hasPbp ? "home" : "player"));
    } else {
      advTab = validAdv.includes(qTab) ? qTab : (hasPlayerParam ? "profile" : (hasPbp ? "scatter" : "profile"));
    }
    setViewMode(mode, { persist: false, syncUrl: false, targetTab: advTab, fromInit: true, keepScroll: opts.fromInit || opts.fromPop });
    updateDocumentTitle();

    const rawMatch = (sp.get("match") ?? sp.get("m") ?? "").trim();
    const seq = ++_matchResolveSeq;
    if (rawMatch) {
      const syncHit = resolveMatchParamSync(rawMatch);
      if (syncHit.found && typeof openMatchModal === "function") {
        openMatchModal(syncHit.idx, { skipUrl: true });
      } else if (syncHit.pending) {
        resolveMatchParam(rawMatch).then(idx => {
          if (seq !== _matchResolveSeq) return;
          if (idx >= 0 && typeof openMatchModal === "function") openMatchModal(idx, { skipUrl: true });
          else if (typeof openMatchNotFound === "function") openMatchNotFound(rawMatch);
        }).catch(() => {
          if (seq !== _matchResolveSeq) return;
          if (typeof openMatchNotFound === "function") openMatchNotFound(rawMatch);
        });
      } else if (typeof openMatchNotFound === "function") {
        openMatchNotFound(rawMatch);
      }
    } else if (state.openMatchIdx >= 0 && typeof closeMatchModal === "function") {
      closeMatchModal({ skipUrl: true });
    }
  }

  document.querySelectorAll("#pc-subtabs [data-pc-tab]").forEach(btn => {
    btn.addEventListener("click", () => {
      state.pcTab = btn.dataset.pcTab;
      renderSimplePlayer();
      syncUrlState({ push: false });
    });
  });

  globalThis.__jvbUploadHost = {
    openModal,
    closeModal,
    esc,
    copyText,
    safeName: typeof safeName === "function" ? safeName : null,
    getSiteData: () => SITE_DATA,
  };
  const _uploadMeta = document.querySelector('meta[name="jvb-upload-js"]');
  const _uploadBundleUrl = _uploadMeta ? (_uploadMeta.getAttribute("content") || "").trim() : "";
  if (_uploadBundleUrl) {
    globalThis.__jvbUploadLazy = true;
    let _uploadBundlePromise = null;
    const ensureUploadBundle = () => {
      if (typeof globalThis.__jvbOpenUploadModal === "function") return Promise.resolve();
      if (_uploadBundlePromise) return _uploadBundlePromise;
      _uploadBundlePromise = new Promise((resolve, reject) => {
        const s = document.createElement("script");
        s.src = _uploadBundleUrl;
        s.async = true;
        s.onload = () => resolve();
        s.onerror = () => {
          s.remove();
          _uploadBundlePromise = null;
          reject(new Error("Failed to load uploader"));
        };
        document.head.appendChild(s);
      });
      return _uploadBundlePromise;
    };
    document.addEventListener("click", async e => {
      const btn = e.target && e.target.closest ? e.target.closest("#open-upload, [data-open-upload]") : null;
      if (!btn) return;
      const dd = document.getElementById("main-search-results");
      if (dd && dd.contains(btn)) dd.classList.add("hidden");
      const body = document.getElementById("upload-modal-body");
      if (typeof globalThis.__jvbOpenUploadModal !== "function") {
        const prevLabel = btn.textContent;
        btn.disabled = true;
        btn.textContent = "loading...";
        if (body && !body.childElementCount) body.textContent = "Loading uploader...";
        try {
          await ensureUploadBundle();
        } catch (_) {
          if (body) body.textContent = "Failed to load uploader. Please try again.";
          return;
        } finally {
          btn.disabled = false;
          btn.textContent = prevLabel;
        }
      }
      if (typeof globalThis.__jvbOpenUploadModal === "function") globalThis.__jvbOpenUploadModal();
    });
  }

  window.addEventListener("popstate", () => applyUrlState(window.location.search, { fromPop: true }));

  (function initViewMode() {
    applyUrlState(window.location.search, { fromInit: true });
  })();
