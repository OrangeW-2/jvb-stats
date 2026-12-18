  // CLIENT-SIDE PROFILE PIN ("MY PROFILE") & BUILD-OVER-BUILD MOVEMENT STRIP
  const PIN_STORAGE_KEY = "jv_my_profile_v1";
  const LOCAL_SNAPS_KEY = "jv_my_snaps_v1";
  const MOVE_WINDOWS = [
    { id: "prev", lbl: "last update", targetS: 0, minS: 0, maxS: Infinity },
    { id: "24h", lbl: "24h", targetS: 86400, minS: 43200, maxS: 172800 },
    { id: "7d", lbl: "7d", targetS: 7 * 86400, minS: 5 * 86400, maxS: 10 * 86400 },
    { id: "14d", lbl: "14d", targetS: 14 * 86400, minS: 11 * 86400, maxS: 18 * 86400 },
    { id: "30d", lbl: "30d", targetS: 30 * 86400, minS: 25 * 86400, maxS: 36 * 86400 },
  ];
  let _selectedMoveWin = "24h";
  let _pbpHistPromise = null;
  let _pbpHistLoaded = false;

  function getPinnedParam() {
    return String(storageGet(PIN_STORAGE_KEY, "") || "").trim();
  }

  function _clearLocalSnaps() {
    try { localStorage.removeItem(LOCAL_SNAPS_KEY); } catch (_) {}
  }

  function setPinnedParam(param) {
    const clean = String(param || "").trim();
    const prev = getPinnedParam();
    if (!clean) {
      try { localStorage.removeItem(PIN_STORAGE_KEY); } catch (_) {}
      _clearLocalSnaps();
    } else {
      storageSet(PIN_STORAGE_KEY, clean);
      if (prev && prev !== clean) _clearLocalSnaps();
    }
  }

  function _paramFor(pl) {
    return typeof encodePlayerParam === "function" ? encodePlayerParam(pl) : (pl ? pl.name : "");
  }

  function resolvePinnedPlayer() {
    const raw = getPinnedParam();
    if (!raw || typeof findPlayerByParam !== "function") return null;
    const hit = findPlayerByParam(raw);
    if (hit.mmrIdx >= 0 && mmrPlayers[hit.mmrIdx]) {
      const pl = mmrPlayers[hit.mmrIdx];
      const pbp = pbpByMmrIdx.get(pl.idx) || (hit.pbpIdx >= 0 ? players[hit.pbpIdx] : null);
      return { raw, mmrIdx: pl.idx, pbpIdx: pbp ? pbp.idx : -1, pl, pbp, isPbpOnly: false };
    }
    if (hit.pbpIdx >= 0 && players[hit.pbpIdx]) {
      const pbp = players[hit.pbpIdx];
      return { raw, mmrIdx: -1, pbpIdx: pbp.idx, pl: null, pbp, isPbpOnly: true };
    }
    return { raw, mmrIdx: -1, pbpIdx: -1, pl: null, pbp: null, isPbpOnly: false, missing: true };
  }

  function isPlayerPinned(pl) {
    if (!pl) return false;
    const raw = getPinnedParam();
    if (!raw) return false;
    const curParam = _paramFor(pl);
    if (raw === curParam) return true;
    const res = resolvePinnedPlayer();
    if (!res || res.missing) return false;
    if (res.isPbpOnly) return pl === res.pbp;
    return res.pl === pl || (res.pbp && pl === res.pbp);
  }

  function _curSnapshotTs() {
    const gen = SITE_DATA && SITE_DATA.meta && SITE_DATA.meta.generated_utc;
    if (typeof gen === "string" && gen) {
      const parsed = Date.parse(gen.replace(" UTC", "Z").replace(" ", "T"));
      if (Number.isFinite(parsed) && parsed > 0) return Math.floor(parsed / 1000);
    }
    return Math.floor(Date.now() / 1000);
  }

  function _buildCurRow(pl, pbp) {
    const vpmRank = pbp && pbp.qualified ? (defRankMap.get(pbp.name + pbp.id) || null) : null;
    const base = pl
      ? [pl.rank, Number(pl.bt_mmr.toFixed(1)), Number(pl.elo_mmr.toFixed(1)), pl.gp, pl.w, pl.l]
      : [null, null, null, null, null, null];
    if (pbp) {
      return [
        ...base,
        Number(pbp.vpm.toFixed(2)),
        Number(pbp.v_eff.toFixed(2)),
        pbp.rallies,
        Number(pbp.rapm.toFixed(2)),
        vpmRank,
      ];
    }
    return base;
  }

  function _loadLocalSnaps() {
    try {
      const raw = storageGet(LOCAL_SNAPS_KEY, "");
      if (!raw) return [];
      const arr = JSON.parse(raw);
      return Array.isArray(arr) ? arr : [];
    } catch (_) {
      return [];
    }
  }

  function recordLocalPinSnapshot(res) {
    if (!res || res.missing) return;
    const ver = String((SITE_DATA && SITE_DATA.meta && (SITE_DATA.meta.data_ver || SITE_DATA.meta.generated_utc)) || "");
    const ts = _curSnapshotTs();
    const row = _buildCurRow(res.pl, res.pbp);
    const sig = JSON.stringify(row);
    const snaps = _loadLocalSnaps();
    const last = snaps.length ? snaps[snaps.length - 1] : null;
    if (last && last.p === res.raw && (last.ver === ver || last.sig === sig)) return;
    const filtered = snaps.filter(s => s && s.p === res.raw);
    filtered.push({ p: res.raw, ver, ts, sig, row });
    storageSet(LOCAL_SNAPS_KEY, JSON.stringify(filtered.slice(-30)));
  }

  function _pickLocalBaseline(winDef, rawParam, nowTs, curRowSig) {
    const snaps = _loadLocalSnaps().filter(s => s && s.p === rawParam && Array.isArray(s.row));
    if (!snaps.length) return null;
    if (winDef.id === "prev") {
      for (let i = snaps.length - 1; i >= 0; i--) {
        if (snaps[i].sig !== curRowSig) return [snaps[i].ts, ...snaps[i].row];
      }
      return null;
    }
    let best = null;
    let bestDist = Infinity;
    for (const s of snaps) {
      const age = nowTs - Number(s.ts || 0);
      if (age < winDef.minS || age > winDef.maxS) continue;
      const dist = Math.abs(age - winDef.targetS);
      if (dist < bestDist) {
        bestDist = dist;
        best = [s.ts, ...s.row];
      }
    }
    return best;
  }

  function ensurePbpHistory() {
    if (!IS_SPLIT_DATA) return Promise.resolve();
    if (_pbpHistLoaded) return Promise.resolve();
    const hasMetaHist = SITE_DATA && SITE_DATA.meta && Number(SITE_DATA.meta.history_days || 0) > 0;
    if (!hasMetaHist) { _pbpHistLoaded = true; return Promise.resolve(); }
    if (!_pbpHistPromise) {
      const qs = (typeof _dataQs === "function") ? _dataQs() : "";
      _pbpHistPromise = fetchJsonWithTimeout(`data/players/pbp.json${qs}`, 12000).then(bucket => {
        const raw = typeof _unwrapBucket === "function" ? _unwrapBucket(bucket) : bucket;
        for (const [k, hist] of Object.entries(raw || {})) {
          const pi = Number(k);
          if (players[pi]) players[pi]._hist = hist;
        }
        _pbpHistLoaded = true;
      }).catch(() => {
        _pbpHistPromise = null;
      });
    }
    return _pbpHistPromise;
  }

  function _resolveBaselines(pl, pbp, isPbpOnly) {
    const serverHist = isPbpOnly ? (pbp ? pbp._hist : null) : (pl ? pl._hist : null);
    const serverD = (serverHist && serverHist.d && typeof serverHist.d === "object") ? serverHist.d : {};
    const nowTs = (serverHist && Number(serverHist.t)) ? Number(serverHist.t) : _curSnapshotTs();
    const curRow = _buildCurRow(pl, pbp);
    const curSig = JSON.stringify(curRow);
    const pinnedTarget = isPbpOnly ? pbp : pl;
    const isPinned = isPlayerPinned(pinnedTarget);
    const rawParam = isPinned ? getPinnedParam() : "";
    const baselines = {};
    for (const w of MOVE_WINDOWS) {
      if (Array.isArray(serverD[w.id])) {
        baselines[w.id] = serverD[w.id];
      } else if (isPinned && rawParam) {
        const localBase = _pickLocalBaseline(w, rawParam, nowTs, curSig);
        if (localBase) baselines[w.id] = localBase;
      }
    }
    return { nowTs, curRow, baselines, hasServerHist: !!(serverHist && (serverHist.d || serverHist.s)) };
  }

  function _fmtRelAge(nowTs, baseTs) {
    const diff = Math.max(0, nowTs - baseTs);
    if (diff < 3600) return `${Math.max(1, Math.round(diff / 60))}m ago`;
    if (diff < 86400 * 2) return `${Math.round(diff / 3600)}h ago`;
    return `${Math.round(diff / 86400)}d ago`;
  }

  function _deltaChipHtml(lbl, valTxt, cls, subTxt) {
    return `<div class="mv-chip ${cls}"><span class="mv-chip-lbl">${esc(lbl)}</span><span class="mv-chip-val tabnum">${esc(valTxt)}</span>${subTxt ? `<span class="mv-chip-sub tabnum">${esc(subTxt)}</span>` : ""}</div>`;
  }

  function _buildMoveChips(curRow, baseArr) {
    // baseArr: [ts, rank, bt, elo, gp, w, l, vpm?, veff?, ral?, rapm?, pr?]
    const chips = [];
    const hasMmr = curRow[0] !== null && baseArr[1] !== null && baseArr[1] !== undefined;
    const hasPbp = curRow.length >= 11 && baseArr.length >= 12 && curRow[6] !== null && baseArr[7] !== null && baseArr[7] !== undefined;

    if (hasMmr) {
      const dRank = baseArr[1] - curRow[0]; // positive = moved up leaderboard
      chips.push(_deltaChipHtml(
        "rank",
        dRank === 0 ? "0" : (dRank > 0 ? `↑${dRank}` : `↓${Math.abs(dRank)}`),
        dRank > 0 ? "is-pos" : (dRank < 0 ? "is-neg" : "is-flat"),
        `#${baseArr[1]} → #${curRow[0]}`
      ));
      const dBt = curRow[1] - baseArr[2];
      chips.push(_deltaChipHtml(
        "mmr",
        fmt(dBt, 1, true),
        dBt > 0.05 ? "is-pos" : (dBt < -0.05 ? "is-neg" : "is-flat"),
        `${Math.round(baseArr[2])} → ${Math.round(curRow[1])}`
      ));
      const dElo = curRow[2] - baseArr[3];
      chips.push(_deltaChipHtml(
        "elo",
        fmt(dElo, 1, true),
        dElo > 0.05 ? "is-pos" : (dElo < -0.05 ? "is-neg" : "is-flat"),
        `${Math.round(baseArr[3])} → ${Math.round(curRow[2])}`
      ));
    }

    if (hasPbp) {
      const dVpm = curRow[6] - baseArr[7];
      chips.push(_deltaChipHtml(
        "vpm",
        fmt(dVpm, 2, true),
        dVpm > 0.005 ? "is-pos" : (dVpm < -0.005 ? "is-neg" : "is-flat"),
        `${fmt(baseArr[7], 1, true)} → ${fmt(curRow[6], 1, true)}`
      ));
      if (!hasMmr && curRow[10] !== null && baseArr[11] !== null && baseArr[11] !== undefined) {
        const dPr = baseArr[11] - curRow[10];
        chips.push(_deltaChipHtml(
          "vpm rank",
          dPr === 0 ? "0" : (dPr > 0 ? `↑${dPr}` : `↓${Math.abs(dPr)}`),
          dPr > 0 ? "is-pos" : (dPr < 0 ? "is-neg" : "is-flat"),
          `#${baseArr[11]} → #${curRow[10]}`
        ));
      }
    }

    const dGp = hasMmr ? (curRow[3] - baseArr[4]) : null;
    const dRal = hasPbp ? (curRow[8] - baseArr[9]) : null;
    const volParts = [];
    if (dGp !== null) volParts.push(`${dGp >= 0 ? "+" : ""}${dGp}g`);
    if (dRal !== null) volParts.push(`${dRal >= 0 ? "+" : ""}${dRal}r`);
    const volVal = volParts.length ? volParts.join(" · ") : "—";
    const volSub = (dGp === 0 && (dRal === null || dRal === 0)) ? "model shift" : "new play";
    chips.push(_deltaChipHtml("activity", volVal, "is-neutral", volSub));
    return chips.join("");
  }

  function _pickInitialMoveWin(baselines) {
    if (baselines[_selectedMoveWin]) return _selectedMoveWin;
    if (baselines["24h"]) return "24h";
    for (const w of MOVE_WINDOWS) {
      if (baselines[w.id]) return w.id;
    }
    return "prev";
  }

  function _renderMoveStripHtml(res, onWinIdPrefix, compact) {
    const { nowTs, curRow, baselines } = res;
    const activeWin = _pickInitialMoveWin(baselines);
    _selectedMoveWin = activeWin;
    const winTabs = MOVE_WINDOWS.map(w => {
      const avail = !!baselines[w.id];
      const active = w.id === activeWin;
      return `<button type="button" class="seg-btn mv-win-btn${active ? " is-active" : ""}" data-mv-win="${w.id}" data-mv-scope="${onWinIdPrefix}" aria-pressed="${active}" ${avail ? "" : "disabled"}>${esc(w.lbl)}</button>`;
    }).join("");
    const base = baselines[activeWin] || null;
    const metaNote = base
      ? `vs ${_fmtRelAge(nowTs, base[0])}`
      : "Tracking started — deltas appear after the next data update.";
    const chipsHtml = base
      ? _buildMoveChips(curRow, base)
      : "";
    return `
      <div class="mv-head">
        <span class="mv-title">${compact ? "movement" : "movement tracker"}</span>
        <div class="seg-control mv-wins" role="group" aria-label="Movement window">${winTabs}</div>
      </div>
      <div class="mv-body">
        ${chipsHtml ? `<div class="mv-chips">${chipsHtml}</div>` : ""}
        <span class="mv-note muted tabnum">${esc(metaNote)}</span>
      </div>`;
  }

  function _bindMoveWinButtons(container, rerender) {
    container.querySelectorAll(".mv-win-btn").forEach(btn => {
      btn.addEventListener("click", () => {
        if (btn.disabled) return;
        _selectedMoveWin = btn.dataset.mvWin || "prev";
        rerender();
      });
    });
  }

  function renderPinNavButton() {
    const btn = document.getElementById("my-profile-btn");
    if (!btn) return;
    const res = resolvePinnedPlayer();
    if (!res || res.missing) {
      btn.classList.add("hidden");
      return;
    }
    const target = res.isPbpOnly ? res.pbp : res.pl;
    btn.classList.remove("hidden");
    btn.innerHTML = `<span class="pin-star" aria-hidden="true">★</span><span class="nav-pin-name">${esc(target.name)}</span>`;
    btn.title = `Open pinned profile: ${target.name}`;
    if (!btn.dataset.boundPinNav) {
      btn.dataset.boundPinNav = "1";
      btn.addEventListener("click", () => {
        const cur = resolvePinnedPlayer();
        if (!cur || cur.missing) return;
        if (cur.isPbpOnly && typeof openSimplePbpPlayer === "function") {
          if (state.viewMode !== "simple" && typeof setViewMode === "function") setViewMode("simple", { persist: false, syncUrl: false });
          openSimplePbpPlayer(cur.pbpIdx);
        } else if (cur.mmrIdx >= 0 && typeof openPlayerProfile === "function") openPlayerProfile(cur.mmrIdx);
      });
    }
  }

  const LAST_UPLOAD_KEY = "jv_last_upload";
  const STALE_DAYS = 14;
  const STALE_GAMES = 50;

  function _staleUploadNoteHtml(target) {
    let rec = null;
    try { rec = JSON.parse(localStorage.getItem(LAST_UPLOAD_KEY) || "null"); } catch (_) { return ""; }
    if (!rec || !rec.sid4 || !rec.at || !target || !target.id) return "";
    const tSid4 = String(target.id).replace(/[^\d]/g, "").slice(-4);
    if (!tSid4 || tSid4 !== String(rec.sid4).replace(/[^\d]/g, "").slice(-4)) return "";
    const upMs = Date.parse(rec.at);
    if (!Number.isFinite(upMs)) return "";
    const ageDays = Math.floor((Date.now() - upMs) / 86400000);
    const gamesSince = (typeof target.gp === "number" && typeof rec.gp === "number") ? (target.gp - rec.gp) : 0;
    if (ageDays < STALE_DAYS && gamesSince < STALE_GAMES) return "";
    const reason = gamesSince >= STALE_GAMES ? `${gamesSince} games recorded since your last upload` : `Last synced ${ageDays}d ago`;
    return `<div class="s-pin-stale"><span>${esc(reason)}. Sync before older replays roll off (~75-match limit).</span><button type="button" class="quick-link" data-open-upload>sync folder</button></div>`;
  }

  function renderHomePinCard() {
    const el = document.getElementById("s-pinned-card");
    if (!el) return;
    const res = resolvePinnedPlayer();
    if (!res) {
      el.classList.add("hidden");
      el.innerHTML = "";
      return;
    }
    el.classList.remove("hidden");
    if (res.missing) {
      el.innerHTML = `
        <div class="between" style="flex-wrap:wrap;gap:10px;">
          <span class="muted">Pinned profile <strong>${esc(res.raw)}</strong> was not found in the current dataset (display name may have changed).</span>
          <button type="button" class="btn btn-sm" id="s-pin-clear-missing">unpin</button>
        </div>`;
      const clr = document.getElementById("s-pin-clear-missing");
      if (clr) clr.addEventListener("click", () => { setPinnedParam(""); renderPinNavButton(); renderHomePinCard(); });
      return;
    }
    recordLocalPinSnapshot(res);
    const target = res.isPbpOnly ? res.pbp : res.pl;
    const ready = !IS_SPLIT_DATA || (res.isPbpOnly ? _pbpHistLoaded : (res.pl && res.pl.timeline !== null));
    const headlineSub = res.isPbpOnly
      ? `${fmt(res.pbp.vpm, 1, true)} VPM · ${res.pbp.rallies.toLocaleString()} rallies`
      : `#${res.pl.rank} of ${mmrPlayers.length} · ${Math.round(res.pl.bt_mmr).toLocaleString()} mmr · ${res.pl.gp}g`;
    const histRes = ready ? _resolveBaselines(res.pl, res.pbp, res.isPbpOnly) : null;

    el.innerHTML = `
      <div class="s-pin-top">
        <div class="s-pin-ident">
          <div>
            <div class="s-pin-name-row"><span class="pin-star" aria-hidden="true">★</span><strong>${esc(target.name)}</strong><span class="muted tabnum">${esc(target.id)}</span></div>
            <div class="muted tabnum s-pin-sub">${esc(headlineSub)}</div>
          </div>
        </div>
        <div class="s-pin-actions">
          <button type="button" class="btn btn-sm btn-primary" id="s-pin-open">open card</button>
          <button type="button" class="btn btn-sm" id="s-pin-unpin">unpin</button>
        </div>
      </div>
      <div class="mv-strip is-compact">
        ${histRes ? _renderMoveStripHtml(histRes, "home", true) : `<span class="muted">Loading movement history...</span>`}
      </div>
      ${_staleUploadNoteHtml(target)}`;

    const openBtn = document.getElementById("s-pin-open");
    if (openBtn) openBtn.addEventListener("click", () => {
      if (res.isPbpOnly && typeof openSimplePbpPlayer === "function") openSimplePbpPlayer(res.pbpIdx);
      else if (typeof openSimplePlayer === "function") openSimplePlayer(res.mmrIdx);
    });
    const unpinBtn = document.getElementById("s-pin-unpin");
    if (unpinBtn) unpinBtn.addEventListener("click", () => {
      setPinnedParam("");
      renderPinNavButton();
      renderHomePinCard();
    });
    if (histRes) _bindMoveWinButtons(el, renderHomePinCard);
    if (!ready) {
      const loader = res.isPbpOnly ? ensurePbpHistory() : ensurePlayerData(res.mmrIdx);
      loader.then(() => {
        if (state.viewMode === "simple" && state.simpleTab === "home") renderHomePinCard();
      }).catch(() => {});
    }
  }

  function renderPlayerPinAndMovement(pl, pbp, isPbpOnly) {
    const target = isPbpOnly ? pbp : pl;
    const pinBtn = document.getElementById("pc-pin-btn");
    if (pinBtn && target) {
      const pinned = isPlayerPinned(target);
      pinBtn.classList.toggle("is-pinned", pinned);
      pinBtn.setAttribute("aria-pressed", String(pinned));
      pinBtn.innerHTML = pinned ? `<span class="pin-star" aria-hidden="true">★</span> pinned` : `☆ pin as mine`;
      pinBtn.title = pinned ? "Remove as your pinned profile on this device" : "Pin as your profile on this device to track movement";
      pinBtn.onclick = () => {
        if (isPlayerPinned(target)) {
          setPinnedParam("");
        } else {
          setPinnedParam(_paramFor(target));
          const res = resolvePinnedPlayer();
          if (res) recordLocalPinSnapshot(res);
        }
        renderPinNavButton();
        renderPlayerPinAndMovement(pl, pbp, isPbpOnly);
      };
    }

    const mvEl = document.getElementById("pc-movement");
    if (!mvEl || !target) return;
    if (isPlayerPinned(target)) {
      recordLocalPinSnapshot({ raw: getPinnedParam(), mmrIdx: pl ? pl.idx : -1, pbpIdx: pbp ? pbp.idx : -1, pl, pbp, isPbpOnly });
    }
    const ready = !IS_SPLIT_DATA || (isPbpOnly ? _pbpHistLoaded : (pl && pl.timeline !== null));
    if (!ready) {
      mvEl.classList.remove("hidden");
      mvEl.innerHTML = `<span class="muted">Loading movement history...</span>`;
      if (isPbpOnly) {
        ensurePbpHistory().then(() => {
          if (state.viewMode === "simple" && state.simpleTab === "player" && state.simplePbpOnlyIdx === pbp.idx) {
            renderPlayerPinAndMovement(pl, pbp, isPbpOnly);
          }
        }).catch(() => {});
      }
      return;
    }

    const histRes = _resolveBaselines(pl, pbp, isPbpOnly);
    const hasAnyWindow = MOVE_WINDOWS.some(w => !!histRes.baselines[w.id]);
    const pinned = isPlayerPinned(target);
    if (!hasAnyWindow && !pinned && !histRes.hasServerHist) {
      mvEl.classList.add("hidden");
      mvEl.innerHTML = "";
      return;
    }
    mvEl.classList.remove("hidden");
    mvEl.innerHTML = _renderMoveStripHtml(histRes, "card", false);
    _bindMoveWinButtons(mvEl, () => renderPlayerPinAndMovement(pl, pbp, isPbpOnly));
  }

  renderPinNavButton();
