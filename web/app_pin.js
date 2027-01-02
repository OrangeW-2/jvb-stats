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
    const meta = (SITE_DATA && SITE_DATA.meta) || {};
    const hasMetaHist = Number(meta.history_days || 0) > 0 || !!meta.trend14_end;
    if (!hasMetaHist) { _pbpHistLoaded = true; return Promise.resolve(); }
    if (!_pbpHistPromise) {
      const qs = (typeof _dataQs === "function") ? _dataQs() : "";
      _pbpHistPromise = fetchJsonWithTimeout(`data/players/pbp.json${qs}`, 12000).then(bucket => {
        const raw = typeof _unwrapBucket === "function" ? _unwrapBucket(bucket) : bucket;
        for (const [k, hist] of Object.entries(raw || {})) {
          const pi = Number(k);
          if (players[pi]) players[pi]._hist = hist;
        }
        const t14Map = bucket && bucket.t14 && typeof bucket.t14 === "object" ? bucket.t14 : null;
        if (t14Map) {
          for (const [k, t14] of Object.entries(t14Map)) {
            const pi = Number(k);
            if (players[pi]) players[pi]._t14 = t14;
          }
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

  function _pickInitialMoveWin(baselines) {
    if (baselines[_selectedMoveWin]) return _selectedMoveWin;
    if (baselines["24h"]) return "24h";
    for (const w of MOVE_WINDOWS) {
      if (baselines[w.id]) return w.id;
    }
    return "prev";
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
    const navHead = typeof portraitNavHeadHtml === "function" ? portraitNavHeadHtml(target) : "";
    btn.innerHTML = `${navHead || `<span class="pin-star" aria-hidden="true">★</span>`}<span class="nav-pin-name">${esc(target.name)}</span>`;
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
      el.classList.remove("is-blacklisted", "is-supporter", "is-contributor", "has-portrait-full");
      el.classList.add("hidden");
      el.innerHTML = "";
      return;
    }
    el.classList.remove("hidden");
    if (res.missing) {
      el.classList.remove("is-blacklisted", "is-supporter", "is-contributor", "has-portrait-full");
      el.innerHTML = `
        <div class="between s-pin-missing" style="flex-wrap:wrap;gap:10px;">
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
    const histRes = ready ? _resolveBaselines(res.pl, res.pbp, res.isPbpOnly) : null;
    const actionsHtml = `<div class="s-pin-actions"><button type="button" class="btn btn-sm btn-primary" id="s-pin-open">open card</button><button type="button" class="btn btn-sm" id="s-pin-unpin">unpin</button></div>`;
    const staleHtml = _staleUploadNoteHtml(target);

    const isBl = isBlacklistedRow(res.pl) || isBlacklistedRow(res.pbp);
    const fullHtml = !isBl && typeof portraitHeroFullHtml === "function" ? portraitHeroFullHtml(res.pl, res.pbp, res.isPbpOnly) : "";
    const isSup = !isBl && (isSupporterRow(res.pl) || isSupporterRow(res.pbp));
    el.classList.toggle("is-blacklisted", isBl);
    el.classList.toggle("is-supporter", isSup);
    el.classList.toggle("is-contributor", !isBl && !isSup && (isContributorRow(res.pl) || isContributorRow(res.pbp)));
    el.classList.toggle("has-portrait-full", Boolean(fullHtml));
    el.innerHTML = `${VB_WATERMARK_SVG}${pcBannerLeftHtml(res.pl, res.pbp, res.isPbpOnly, actionsHtml)}${fullHtml}<div class="pc-chart-card">${histRes ? _renderBannerTrackerHtml(histRes, res.pl, res.pbp, res.isPbpOnly) : `<div class="pc-chart-empty muted">Loading history...</div>`}</div>${staleHtml}`;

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

  function _buildTrackerSparkSvg(points, lineColor, endLbl, floorLbl) {
    const valid = points.filter(p => Number.isFinite(p.v));
    if (valid.length < 2) return "";
    const vals = valid.map(p => p.v);
    const minV = Math.min(...vals), maxV = Math.max(...vals);
    const span = Math.max(1, maxV - minV);
    const W = 300, H = 64, padTop = 8, padBot = 8, innerH = H - padTop - padBot;
    const toY = v => padTop + (1 - (v - minV) / span) * innerH;
    const xy = valid.map((p, i) => [(i / (valid.length - 1)) * W, toY(p.v)]);
    const pathD = xy.map((c, i) => `${i === 0 ? "M" : "L"}${c[0].toFixed(1)},${c[1].toFixed(1)}`).join(" ");
    const areaD = `${pathD} L${W},${H} L0,${H} Z`;
    const lastYpct = Math.max(6, Math.min(92, (xy[xy.length - 1][1] / H) * 100));
    const baseY = toY(valid[0].v).toFixed(1);
    const gid = lineColor === "var(--neg)" ? "pc-spark-neg" : (lineColor === "var(--accent)" ? "pc-spark-acc" : "pc-spark-pos");
    const endAbove = lastYpct > 26;
    return `<div class="pc-spark-wrap">
      <svg class="pc-spark-svg" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" aria-hidden="true">
        <defs><linearGradient id="${gid}" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="${lineColor}" stop-opacity="0.30"/><stop offset="100%" stop-color="${lineColor}" stop-opacity="0"/></linearGradient></defs>
        <line x1="0" y1="${baseY}" x2="${W}" y2="${baseY}" stroke="var(--line)" stroke-width="1" stroke-dasharray="3 3" vector-effect="non-scaling-stroke"/>
        <path d="${areaD}" fill="url(#${gid})"/>
        <path d="${pathD}" fill="none" stroke="${lineColor}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" vector-effect="non-scaling-stroke"/>
      </svg>
      <span class="pc-spark-end-dot" style="top:${lastYpct.toFixed(1)}%;" aria-hidden="true"></span>
      ${endLbl ? `<span class="pc-spark-end-lbl tabnum" style="top:${lastYpct.toFixed(1)}%;transform:translateY(${endAbove ? "-135%" : "45%"});">${esc(endLbl)}</span>` : ""}
      ${floorLbl ? `<span class="pc-spark-min-lbl tabnum">low ${esc(floorLbl)}</span>` : ""}
    </div>`;
  }

  function _pickTrackerSeries(histRes, activeWin, pl, pbp, isPbpOnly) {
    const serverHist = isPbpOnly ? (pbp ? pbp._hist : null) : (pl ? pl._hist : null);
    const rawS = serverHist && Array.isArray(serverHist.s) ? serverHist.s : [];
    const nowTs = histRes.nowTs;
    const winDef = MOVE_WINDOWS.find(w => w.id === activeWin) || MOVE_WINDOWS[1];
    const cutoff = (activeWin !== "prev" && winDef.targetS > 0) ? (nowTs - winDef.targetS * 1.15) : 0;
    const isVpm = isPbpOnly || !pl;
    const full = rawS.reduce((acc, r) => {
      const rawV = isVpm ? r[3] : r[2];
      const ts = Number(r[0]);
      if (rawV !== null && rawV !== undefined && Number.isFinite(ts) && Number.isFinite(Number(rawV))) {
        acc.push({ ts, v: Number(rawV) });
      }
      return acc;
    }, []);
    if (full.length >= 2) {
      const sliced = cutoff > 0 ? full.filter(p => p.ts >= cutoff) : full;
      const pts = sliced.length >= 2 ? sliced : full;
      const curVal = isVpm ? (pbp ? pbp.vpm : null) : (pl ? pl.bt_mmr : null);
      if (Number.isFinite(curVal) && pts[pts.length - 1].ts < nowTs - 60) pts.push({ ts: nowTs, v: curVal });
      return { pts, label: isVpm ? "vpm" : "rating", fmtVal: v => isVpm ? fmt(v, 1, true) : Math.round(v).toLocaleString(), isFallback: false };
    }
    if (pl && Array.isArray(pl.timeline) && pl.timeline.length >= 2) {
      const slice = activeWin === "24h" ? pl.timeline.slice(-15) : (activeWin === "7d" ? pl.timeline.slice(-25) : pl.timeline.slice(-40));
      const pts = slice.map(g => ({ ts: Number(g.ts || 0), v: Number(g.elo) })).filter(p => Number.isFinite(p.v));
      if (pts.length >= 2) return { pts, label: "elo (recent)", fmtVal: v => Math.round(v).toLocaleString(), isFallback: true };
    }
    return { pts: [], label: isVpm ? "vpm" : "rating", fmtVal: v => String(Math.round(v)), isFallback: false };
  }

  function _renderBannerTrackerHtml(histRes, pl, pbp, isPbpOnly) {
    const { nowTs, curRow, baselines } = histRes;
    const activeWin = _pickInitialMoveWin(baselines);
    _selectedMoveWin = activeWin;
    const timedWins = MOVE_WINDOWS.filter(w => w.id !== "prev");
    const winBtns = timedWins.map(w => {
      const avail = !!baselines[w.id];
      const active = w.id === activeWin;
      return `<button type="button" class="seg-btn mv-win-btn${active ? " is-active" : ""}" data-mv-win="${w.id}" data-mv-scope="card" aria-pressed="${active}" ${avail ? "" : "disabled"}>${esc(w.lbl)}</button>`;
    }).join("");
    const base = baselines[activeWin] || null;
    const hasMmr = curRow[0] !== null && base && base[1] !== null && base[1] !== undefined;
    const hasPbp = curRow.length >= 11 && base && base.length >= 12 && curRow[6] !== null && base[7] !== null && base[7] !== undefined;
    const ser = _pickTrackerSeries(histRes, activeWin, pl, pbp, isPbpOnly);

    let deltaTxt = "", deltaCls = "muted", subTxt = "vs previous update", subTip = "";
    if (base) {
      const age = _fmtRelAge(nowTs, base[0]);
      subTip = `Compared against snapshot from ${age}`;
      if (hasMmr) {
        const dBt = curRow[1] - base[2];
        const dRk = base[1] - curRow[0];
        const dGp = curRow[3] - base[4];
        deltaTxt = fmt(dBt, 1, true);
        deltaCls = dBt > 0.05 ? "pos" : (dBt < -0.05 ? "neg" : "muted");
        const rkTxt = dRk === 0 ? "Rank 0" : (dRk > 0 ? `Rank ↑${dRk}` : `Rank ↓${Math.abs(dRk)}`);
        subTxt = `${rkTxt} · ${plur(dGp, "game")}`;
      } else if (hasPbp) {
        const dVpm = curRow[6] - base[7];
        deltaTxt = fmt(dVpm, 1, true);
        deltaCls = dVpm > 0.05 ? "pos" : (dVpm < -0.05 ? "neg" : "muted");
        const dRal = curRow[8] - base[9];
        subTxt = `${dRal >= 0 ? "+" : ""}${dRal}R`;
      }
    } else if (ser.pts.length >= 2) {
      const d = ser.pts[ser.pts.length - 1].v - ser.pts[0].v;
      deltaTxt = fmt(d, ser.label === "vpm" ? 1 : 0, true);
      deltaCls = d > 0.05 ? "pos" : (d < -0.05 ? "neg" : "muted");
      subTxt = `${ser.pts.length} games`;
    } else {
      subTxt = "Tracking started";
    }

    const lineColor = deltaCls === "neg" ? "var(--neg)" : (deltaCls === "muted" ? "var(--accent)" : "var(--pos)");
    const endVal = ser.pts.length >= 2 ? ser.fmtVal(ser.pts[ser.pts.length - 1].v) : "";
    const minVal = ser.pts.length >= 2 ? ser.fmtVal(Math.min(...ser.pts.map(p => p.v))) : "";
    const svgHtml = ser.pts.length >= 2
      ? _buildTrackerSparkSvg(ser.pts, lineColor, endVal, minVal)
      : `<div class="pc-chart-empty muted">Deltas appear after the next update.</div>`;
    const headTitle = (base || !ser.isFallback) ? ser.label : "recent elo";

    return `
      <div class="pc-chart-top">
        <div class="pc-chart-meta">
          <div class="pc-chart-headline"><span class="pc-chart-lbl">${esc(headTitle)}</span>${deltaTxt ? `<span class="pc-chart-delta tabnum ${deltaCls}">${esc(deltaTxt)}</span>` : ""}</div>
          <span class="pc-chart-sub tabnum"${subTip ? ` title="${esc(subTip)}"` : ""}>${esc(subTxt)}</span>
        </div>
        <div class="seg-control mv-wins" role="group" aria-label="Rating window">${winBtns}</div>
      </div>
      ${svgHtml}`;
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

    const chartEl = document.getElementById("pc-banner-chart");
    if (!chartEl || !target) return;
    if (isPlayerPinned(target)) {
      recordLocalPinSnapshot({ raw: getPinnedParam(), mmrIdx: pl ? pl.idx : -1, pbpIdx: pbp ? pbp.idx : -1, pl, pbp, isPbpOnly });
    }
    const ready = !IS_SPLIT_DATA || (isPbpOnly ? _pbpHistLoaded : (pl && pl.timeline !== null));
    if (!ready) {
      chartEl.innerHTML = `<div class="pc-chart-empty muted">Loading history...</div>`;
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
    chartEl.innerHTML = _renderBannerTrackerHtml(histRes, pl, pbp, isPbpOnly);
    _bindMoveWinButtons(chartEl, () => renderPlayerPinAndMovement(pl, pbp, isPbpOnly));
  }

  renderPinNavButton();
