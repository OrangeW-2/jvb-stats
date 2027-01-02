  // TAB 3: UNIVERSAL PLAYER PROFILE & MATCHUPS
  const profSelect = document.getElementById("prof-select");
  const profFilter = document.getElementById("prof-filter");
  let _profFilterLast = null;
  function populateProfileSelect(filter = "") {
    if (!profSelect) return;
    const q = filter.trim().toLowerCase();
    const sorted = [...mmrPlayers].sort((a, b) => b.gp - a.gp || b.bt_mmr - a.bt_mmr);
    const list = sorted.filter(p => !q || p.name.toLowerCase().includes(q) || p.id.toLowerCase().includes(q));
    const frag = document.createDocumentFragment();
    list.forEach(p => frag.appendChild(new Option(`${p.name}${p.is_blacklisted ? " [BLACKLISTED]" : ""} ${p.id} (${p.gp} GP · ${p.bt_mmr.toFixed(0)} MMR)`, p.idx)));
    profSelect.replaceChildren(frag);
    _profFilterLast = q;
    if (list.length && !list.some(p => p.idx === state.profileIdx)) {
      state.profileIdx = list[0].idx;
      state.profLogLimit = 25;
      state.profSelectedGame = list[0].timeline ? Math.max(0, list[0].timeline.length - 1) : -1;
    }
    profSelect.value = String(state.profileIdx);
  }

  function computeMatchupsFor(mmrIdx) {
    const pl = mmrPlayers[mmrIdx];
    if (!pl || !pl.timeline) return [];
    const agg = new Map();
    const ensure = idx => {
      if (!agg.has(idx)) {
        const m = mmrPlayers[idx];
        agg.set(idx, { idx, name: m.name, id: m.id, bt_mmr: m.bt_mmr, ww: 0, wl: 0, vw: 0, vl: 0 });
      }
      return agg.get(idx);
    };
    pl.timeline.forEach(g => {
      const seenM = new Set(), seenO = new Set();
      g.mates.forEach(x => {
        if (x < 0 || seenM.has(x)) return; seenM.add(x);
        const rec = ensure(x); if (g.won) rec.ww++; else rec.wl++;
      });
      g.opps.forEach(x => {
        if (x < 0 || seenO.has(x)) return; seenO.add(x);
        const rec = ensure(x);
        if (g.won) rec.vw++; else rec.vl++;
      });
    });
    return [...agg.values()].map(d => ({ ...d, withTot: d.ww + d.wl, vsTot: d.vw + d.vl, shared: d.ww + d.wl + d.vw + d.vl }));
  }

  function formatPlayerList(idxs) {
    return idxs.map(x => {
      if (x < 0) return "[CPU]";
      const mp = mmrPlayers[x];
      return mp.is_blacklisted ? `${mp.name} [CHEATER]` : mp.name;
    }).join(", ") || "-";
  }

  const profLogBody = document.getElementById("prof-match-log");
  if (profLogBody && !profLogBody.dataset.boundLog) {
    profLogBody.dataset.boundLog = "1";
    const pickLogRow = tr => {
      if (!tr || tr.dataset.gi === undefined) return;
      selectProfileGame(Number(tr.dataset.gi));
    };
    profLogBody.addEventListener("click", e => pickLogRow(e.target.closest("tr[data-gi]")));
    profLogBody.addEventListener("keydown", e => {
      if (e.key === "Enter" || e.key === " ") {
        const tr = e.target.closest("tr[data-gi]");
        if (tr) { e.preventDefault(); pickLogRow(tr); }
      }
    });
  }

  function updateMatchInspector(pl, selIdx) {
    const insEl = document.getElementById("match-inspector");
    if (!insEl) return;
    const tl = pl && pl.timeline;
    const gm = tl && tl[selIdx] ? tl[selIdx] : null;
    const needGrades = !!(gm && IS_SPLIT_DATA && MATCH_GRADES[String(gm.matchIdx)] === undefined);
    insEl.innerHTML = gm ? `
      <div class="between" style="margin-bottom:6px;">
        <b class="row" style="gap:6px;">Game #${gm.gno} · ${esc(gm.ts)} · ${esc(gm.mode)} (${esc(gm.stage)})${gm.ranked ? `<span class="ranked-tag">ranked</span>` : ""}</b>
        <span class="tabnum ${gm.won ? "pos" : "neg"}" style="font-weight:700;">
          ${gm.won ? "WIN" : "LOSS"} ${esc(gm.setsStr)} · Elo ${gm.elo.toFixed(1)} (${gm.delta >= 0 ? "+" : ""}${gm.delta.toFixed(1)})
        </span>
      </div>
      <div class="grid-2 muted">
        <div><b style="color:var(--ink);">Teammates:</b> ${esc(formatPlayerList(gm.mates))}</div>
        <div><b style="color:var(--ink);">Opponents:</b> ${esc(formatPlayerList(gm.opps))}</div>
      </div>
      ${needGrades ? `<div class="muted" style="margin-top:8px;">Loading match grade sheet...</div>` : (typeof renderMatchGradeSheetHtml === "function" ? renderMatchGradeSheetHtml(gm.matchIdx) : "")}` : `<span class="muted">No matches recorded.</span>`;
    if (gm && !needGrades && typeof wireMatchGradeClicks === "function") wireMatchGradeClicks(insEl);
    if (needGrades) {
      const wantMatch = gm.matchIdx;
      const wantPlayerIdx = pl.idx;
      ensureMatchData(wantMatch).then(() => {
        if (state.viewMode !== "advanced" || state.tab !== "profile" || state.profileIdx !== wantPlayerIdx) return;
        const curPl = mmrPlayers[state.profileIdx];
        const curTl = curPl && curPl.timeline;
        const curIdx = state.profSelectedGame < 0 ? Math.max(0, (curTl ? curTl.length : 1) - 1) : Math.min(state.profSelectedGame, Math.max(0, (curTl ? curTl.length : 1) - 1));
        if (curTl && curTl[curIdx] && curTl[curIdx].matchIdx === wantMatch) updateMatchInspector(curPl, curIdx);
      }).catch(err => {
        if (state.viewMode !== "advanced" || state.tab !== "profile" || state.profileIdx !== wantPlayerIdx) return;
        const curPl = mmrPlayers[state.profileIdx];
        const curTl = curPl && curPl.timeline;
        const curIdx = state.profSelectedGame < 0 ? Math.max(0, (curTl ? curTl.length : 1) - 1) : Math.min(state.profSelectedGame, Math.max(0, (curTl ? curTl.length : 1) - 1));
        if (!curTl || !curTl[curIdx] || curTl[curIdx].matchIdx !== wantMatch) return;
        const msg = err && err.message ? err.message : String(err);
        insEl.innerHTML = insEl.innerHTML.replace(
          /<div class="muted" style="margin-top:8px;">Loading match grade sheet\.\.\.<\/div>/,
          `<div class="neg" style="margin-top:8px;">Failed to load match grade sheet (${esc(msg)}). <button type="button" class="btn btn-sm" id="ins-retry-grades">Retry</button></div>`
        );
        const rBtn = document.getElementById("ins-retry-grades");
        if (rBtn) rBtn.addEventListener("click", () => updateMatchInspector(curPl, curIdx));
      });
    }
  }

  function selectProfileGame(gi) {
    const pl = mmrPlayers[state.profileIdx];
    if (!pl || !pl.timeline || !pl.timeline.length) return;
    const clamped = Math.max(0, Math.min(gi, pl.timeline.length - 1));
    state.profSelectedGame = clamped;

    const svg = document.getElementById("elo-svg");
    if (svg) {
      const prevDot = svg.querySelector("circle[data-dot-gi].is-sel-dot");
      if (prevDot) {
        prevDot.classList.remove("is-sel-dot");
        prevDot.setAttribute("r", "4");
        prevDot.setAttribute("stroke", "var(--surface)");
        prevDot.setAttribute("stroke-width", "1.2");
      }
      const nextDot = svg.querySelector(`circle[data-dot-gi="${clamped}"]`);
      if (nextDot) {
        nextDot.classList.add("is-sel-dot");
        nextDot.setAttribute("r", "6");
        nextDot.setAttribute("stroke", "var(--ink)");
        nextDot.setAttribute("stroke-width", "2");
        const halo = document.getElementById("elo-sel-halo");
        if (halo) {
          halo.setAttribute("cx", nextDot.getAttribute("cx"));
          halo.setAttribute("cy", nextDot.getAttribute("cy"));
        }
      }
    }

    updateMatchInspector(pl, clamped);

    if (profLogBody) {
      profLogBody.querySelectorAll("tr[data-gi]").forEach(tr => {
        const isCur = Number(tr.dataset.gi) === clamped;
        tr.classList.toggle("is-selected", isCur);
        tr.classList.toggle("is-active", isCur);
      });
    }
  }

  function renderProfileMatchups(pl) {
    if (!pl || !pl.timeline) return;
    document.getElementById("matchups-title").textContent = `Shared games with ${pl.name}`;
    const mSvg = document.getElementById("matchups-svg");
    mSvg.innerHTML = "";
    let mList = computeMatchupsFor(pl.idx).filter(d => d.shared >= state.minShared);
    mList.sort((a, b) => state.matchupSort === "with" ? (b.withTot - a.withTot || b.shared - a.shared) : state.matchupSort === "vs" ? (b.vsTot - a.vsTot || b.shared - a.shared) : (b.shared - a.shared || b.bt_mmr - a.bt_mmr));
    mList = mList.slice(0, 14);
    if (!mList.length) {
      mSvg.appendChild(svgEl("text", { x: 320, y: 195, "text-anchor": "middle", fill: "var(--ink-muted)", "font-size": 13 }, `No players with >= ${state.minShared} shared games.`));
      return;
    }

    const rowH = 25, mH = 44 + mList.length * rowH + 14;
    mSvg.setAttribute("viewBox", `0 0 640 ${mH}`);
    const cx0 = 395, maxHalf = 108, maxTot = Math.max(...mList.map(d => Math.max(d.withTot, d.vsTot)), 1);
    const sc = v => (v / maxTot) * maxHalf;
    mSvg.appendChild(svgEl("text", { x: cx0 - 12, y: 20, "text-anchor": "end", fill: "var(--ink)", "font-size": 12, "font-weight": 600 }, "As teammate (W-L)"));
    mSvg.appendChild(svgEl("text", { x: cx0 + 12, y: 20, "text-anchor": "start", fill: "var(--ink)", "font-size": 12, "font-weight": 600 }, "As opponent (W-L)"));
    mSvg.appendChild(svgEl("line", { x1: cx0, y1: 30, x2: cx0, y2: mH - 12, stroke: "var(--ink-muted)", "stroke-dasharray": "3,3", "stroke-opacity": 0.55 }));

    mList.forEach((d, i) => {
      const y = 38 + i * rowH;
      const shortNm = d.name.length > 14 ? d.name.slice(0, 13) + "…" : d.name;
      const nmEl = svgEl("text", { x: 186, y: y + 14, "text-anchor": "end", fill: "var(--link)", "font-size": 12, "font-weight": 500, role: "button", tabindex: "0", style: "cursor:pointer;" }, `${shortNm} (${d.bt_mmr.toFixed(0)})`);
      const act = () => openPlayerProfile(d.idx);
      nmEl.addEventListener("click", act);
      bindKeyActivate(nmEl, act);
      mSvg.appendChild(nmEl);

      const wwW = sc(d.ww), wlW = sc(d.wl), vwW = sc(d.vw), vlW = sc(d.vl);
      if (wwW) mSvg.appendChild(svgEl("rect", { x: cx0 - 6 - wwW, y: y + 3, width: wwW, height: 14, fill: "var(--pos)", rx: 2 }));
      if (wlW) mSvg.appendChild(svgEl("rect", { x: cx0 - 6 - wwW - wlW, y: y + 3, width: wlW, height: 14, fill: "var(--neg)", rx: 2 }));
      if (d.withTot) mSvg.appendChild(svgEl("text", { x: cx0 - 12 - wwW - wlW, y: y + 14, "text-anchor": "end", fill: "var(--ink-muted)", "font-size": 12 }, `${d.ww}-${d.wl}`));

      if (vwW) mSvg.appendChild(svgEl("rect", { x: cx0 + 6, y: y + 3, width: vwW, height: 14, fill: "var(--pos)", rx: 2 }));
      if (vlW) mSvg.appendChild(svgEl("rect", { x: cx0 + 6 + vwW, y: y + 3, width: vlW, height: 14, fill: "var(--neg)", rx: 2 }));
      if (d.vsTot) mSvg.appendChild(svgEl("text", { x: cx0 + 12 + vwW + vlW, y: y + 14, fill: "var(--ink-muted)", "font-size": 12 }, `${d.vw}-${d.vl}`));
    });
  }

  function renderProfileMatchLog(tl, selIdx) {
    if (!profLogBody) return;
    const revTl = [...tl].reverse();
    const shown = revTl.slice(0, state.profLogLimit);
    profLogBody.innerHTML = shown.map(g => {
      const gi = g.gno - 1;
      const isCur = gi === selIdx;
      return `<tr class="clickable ${isCur ? "is-selected is-active" : ""}" data-gi="${gi}" tabindex="0">
        <td class="left muted">${g.gno}</td>
        <td class="left">${esc(g.ts.slice(5))}</td>
        <td class="left">${esc(g.mode)} ${esc(g.stage)}${g.ranked ? ` <span class="ranked-tag">ranked</span>` : ""}</td>
        <td class="right"><b class="${g.won ? "pos" : "neg"}">${g.won ? "W" : "L"}</b></td>
        <td class="right">${esc(g.setsStr)}</td>
        <td class="right">${g.elo.toFixed(1)}</td>
      </tr>`;
    }).join("");

    const moreEl = document.getElementById("prof-log-more");
    if (moreEl) {
      const rem = revTl.length - shown.length;
      if (revTl.length > 25) {
        moreEl.innerHTML = `<div class="row" style="gap:8px;margin-top:8px;justify-content:center;">
          ${rem > 0 ? `<button type="button" class="btn btn-sm" id="prof-log-step-btn">Show 25 more</button><button type="button" class="btn btn-sm btn-ghost" id="prof-log-all-btn">Show all (${revTl.length})</button>` : ""}
          ${state.profLogLimit > 25 ? `<button type="button" class="btn btn-sm btn-ghost" id="prof-log-less-btn">Collapse to 25</button>` : ""}
        </div>`;
        const stepB = document.getElementById("prof-log-step-btn");
        const allB = document.getElementById("prof-log-all-btn");
        const lessB = document.getElementById("prof-log-less-btn");
        const curSel = () => state.profSelectedGame < 0 ? Math.max(0, tl.length - 1) : Math.min(state.profSelectedGame, Math.max(0, tl.length - 1));
        if (stepB) stepB.addEventListener("click", () => { state.profLogLimit = Math.min(revTl.length, state.profLogLimit + 25); renderProfileMatchLog(tl, curSel()); });
        if (allB) allB.addEventListener("click", () => { state.profLogLimit = revTl.length; renderProfileMatchLog(tl, curSel()); });
        if (lessB) lessB.addEventListener("click", () => { state.profLogLimit = 25; renderProfileMatchLog(tl, curSel()); });
      } else {
        moreEl.innerHTML = "";
      }
    }
  }

  function renderProfile() {
    if (profSelect && !profSelect.options.length) populateProfileSelect(profFilter ? profFilter.value : "");
    const pl = mmrPlayers[state.profileIdx];
    if (!pl) return;
    const pbp = pbpByMmrIdx.get(pl.idx);
    const blReason = blacklistReason(pl) || blacklistReason(pbp);
    const tabProf = document.getElementById("tab-profile");
    if (tabProf) tabProf.classList.toggle("is-blacklisted", Boolean(blReason));
    const profBan = document.getElementById("prof-shame-banner");
    if (profBan) {
      profBan.classList.toggle("hidden", !blReason);
      profBan.innerHTML = blReason ? blacklistShameBannerHtml(pl.name, blReason) : "";
    }

    const cmpBtn = document.getElementById("prof-compare-btn");
    if (hasPbp && pbp) {
      cmpBtn.classList.remove("hidden");
      cmpBtn.onclick = () => {
        state.cmpA = pbp.idx;
        if (state.cmpB === pbp.idx && players.length > 1) state.cmpB = pbp.idx === 0 ? 1 : 0;
        populateCompareSelects();
        switchTab("compare");
      };
    } else {
      cmpBtn.classList.add("hidden");
    }

    const cards = [
      { lbl: "Global BT MMR", val: `${pl.bt_mmr.toFixed(1)} ±${fmt(pl.bt_se, 0)}`, sub: blReason ? `BLACKLISTED (${blReason})` : `Rank #${pl.rank} / ${eligibleMmrPlayers.length}` },
      { lbl: "Chronological Elo", val: pl.elo_mmr.toFixed(1), sub: `Peak ${pl.peak_elo.toFixed(1)} · Low ${pl.low_elo.toFixed(1)}` },
      { lbl: "Match record", val: `${pl.w}-${pl.l} (${pl.win_pct.toFixed(1)}%)`, sub: `${pl.gp} online matches` },
      { lbl: "Streaks", val: fmtStreak(pl.cur_streak), sub: `Best win streak: ${pl.longest_win}W` },
      pbp && pbp.qualified
        ? { lbl: "Impact (VPM / RAPM)", val: `${fmt(pbp.vpm, 2, true)} ±${fmt(pbp.vpm_se, 1)}`, sub: `RAPM ${fmt(pbp.rapm, 2, true)} · ${pbp.rallies}R` }
        : { lbl: "PBP efficiency", val: pbp ? `${pbp.rallies}R` : "N/A", sub: pbp ? "Unqualified (<100R)" : "No PBP telemetry" },
      pbp && pbp.qualified
        ? { lbl: "Efficiency (V-Eff / 7d)", val: `${fmt(pbp.v_eff, 2, true)}`, sub: `7d VPM ${fmt(pbp.rec_vpm, 1, true)} · Hit ${fmtPct(pbp.true_hit, 1)}` }
        : { lbl: "Wins Above Repl", val: "-", sub: "Needs >=100 PBP rallies" }
    ];
    document.getElementById("prof-summary").innerHTML = cards.map(c => `
      <div class="ledger-item">
        <div class="muted">${esc(c.lbl)}</div>
        <div class="kpi-val tabnum">${esc(c.val)}</div>
        <div class="ledger-sub tabnum">${esc(c.sub)}</div>
      </div>`).join("");
    if (typeof renderProfileRoleDossier === "function") renderProfileRoleDossier(pl);

    if (pl.timeline === null) {
      document.getElementById("prof-traj-sub").textContent = `Loading chronological matches for ${pl.name}...`;
      document.getElementById("elo-svg").innerHTML = "";
      document.getElementById("match-inspector").innerHTML = `<span class="muted">Loading match history...</span>`;
      if (profLogBody) profLogBody.innerHTML = `<tr><td colspan="6" class="muted">Loading matches...</td></tr>`;
      const logMoreEl = document.getElementById("prof-log-more");
      if (logMoreEl) logMoreEl.innerHTML = "";
      document.getElementById("matchups-title").textContent = `Shared games with ${pl.name}`;
      document.getElementById("matchups-svg").innerHTML = "";
      ensurePlayerData(pl.idx).then(() => {
        if (state.profileIdx !== pl.idx) return;
        if (state.profSelectedGame < 0 || state.profSelectedGame >= pl.timeline.length) {
          state.profSelectedGame = Math.max(0, pl.timeline.length - 1);
        }
        const matchups = computeMatchupsFor(pl.idx);
        state.minShared = matchups.some(x => x.shared >= 2) ? 2 : 1;
        document.getElementById("min-shared").value = state.minShared;
        document.getElementById("min-shared-val").textContent = state.minShared;
        if (state.viewMode === "advanced" && state.tab === "profile") renderProfile();
      }).catch(err => {
        if (state.profileIdx === pl.idx) {
          const msg = err && err.message ? err.message : String(err);
          document.getElementById("prof-traj-sub").textContent = `Failed to load match history (${msg}).`;
          const insEl = document.getElementById("match-inspector");
          insEl.innerHTML = `<span class="neg">Failed to load match history (${esc(msg)}).</span> <button type="button" class="btn btn-sm" id="prof-retry-btn">Retry</button>`;
          const rBtn = document.getElementById("prof-retry-btn");
          if (rBtn) rBtn.addEventListener("click", () => renderProfile());
        }
      });
      return;
    }

    const tl = pl.timeline;
    const span = tl.length ? `${tl[0].ts.slice(0, 10)} to ${tl[tl.length - 1].ts.slice(0, 10)}` : "";
    document.getElementById("prof-traj-sub").textContent = `${pl.name} (${pl.id}): ${tl.length} chronological matches (${span}). Hover or click any node to inspect.`;

    // Elo SVG
    const svg = document.getElementById("elo-svg");
    svg.innerHTML = "";
    const W = 960, H = 320, pad = { l: 58, r: 58, t: 26, b: 40 };
    const pw = W - pad.l - pad.r, ph = H - pad.t - pad.b;
    const elos = tl.map(g => g.elo).concat([1500]);
    const eMin = Math.floor((Math.min(...elos) - 25) / 25) * 25;
    const eMax = Math.ceil((Math.max(...elos) + 25) / 25) * 25;
    const sx = gno => tl.length <= 1 ? (pad.l + pw / 2) : pad.l + ((gno - 1) / (tl.length - 1)) * pw;
    const sy = e => pad.t + ph - ((e - eMin) / Math.max(1, eMax - eMin)) * ph;

    const defs = svgEl("defs");
    const grad = svgEl("linearGradient", { id: "elo-area-grad", x1: "0", y1: "0", x2: "0", y2: "1" });
    grad.appendChild(svgEl("stop", { offset: "0%", "stop-color": "var(--chart-1)", "stop-opacity": "0.22" }));
    grad.appendChild(svgEl("stop", { offset: "100%", "stop-color": "var(--chart-1)", "stop-opacity": "0.0" }));
    defs.appendChild(grad);
    svg.appendChild(defs);

    for (let i = 0; i <= 4; i++) {
      const ev = eMin + (i / 4) * (eMax - eMin), y = sy(ev);
      svg.appendChild(svgEl("line", { x1: pad.l, y1: y, x2: pad.l + pw, y2: y, stroke: "var(--line)", "stroke-opacity": 0.65, "stroke-dasharray": "2,3" }));
      svg.appendChild(svgEl("text", { x: pad.l - 8, y: y + 4, "text-anchor": "end", fill: "var(--ink-muted)", "font-size": 12 }, Math.round(ev)));
    }
    svg.appendChild(svgEl("line", { x1: pad.l, y1: sy(1500), x2: pad.l + pw, y2: sy(1500), stroke: "var(--ink-muted)", "stroke-dasharray": "4,4", "stroke-opacity": 0.55 }));

    const stepX = Math.max(1, Math.ceil(tl.length / 8));
    tl.forEach((g, idx) => {
      if (idx === 0 || idx === tl.length - 1 || (idx + 1) % stepX === 0) {
        svg.appendChild(svgEl("text", { x: sx(g.gno), y: H - 14, "text-anchor": "middle", fill: "var(--ink-muted)", "font-size": 12 }, "#" + g.gno));
      }
    });

    if (state.rollingWin && tl.length >= 2) {
      const syP = p => pad.t + ph - p * ph;
      [0.25, 0.5, 0.75, 1.0].forEach(p => svg.appendChild(svgEl("text", { x: W - pad.r + 8, y: syP(p) + 4, fill: "var(--chart-2)", "font-size": 12 }, Math.round(p * 100) + "%")));
      let dR = "";
      tl.forEach((g, i) => {
        const sl = tl.slice(Math.max(0, i - 9), i + 1);
        const wp = sl.reduce((s, x) => s + (x.won ? 1 : 0), 0) / sl.length;
        dR += (i === 0 ? "M" : "L") + `${sx(g.gno).toFixed(1)},${syP(wp).toFixed(1)}`;
      });
      svg.appendChild(svgEl("path", { d: dR, fill: "none", stroke: "var(--chart-2)", "stroke-width": 1.8, "stroke-opacity": 0.8, "stroke-dasharray": "5,3" }));
    }

    if (tl.length >= 2) {
      let dL = "", dA = "";
      tl.forEach((g, i) => {
        const x = sx(g.gno).toFixed(1), y = sy(g.elo).toFixed(1);
        dL += (i === 0 ? "M" : "L") + `${x},${y}`;
        dA += (i === 0 ? `M${x},${sy(eMin).toFixed(1)} L${x},${y}` : ` L${x},${y}`);
      });
      dA += ` L${sx(tl.length).toFixed(1)},${sy(eMin).toFixed(1)} Z`;
      svg.appendChild(svgEl("path", { d: dA, fill: "url(#elo-area-grad)" }));
      svg.appendChild(svgEl("path", { d: dL, fill: "none", stroke: "var(--chart-1)", "stroke-width": 2.4 }));
    }

    const selIdx = state.profSelectedGame < 0 ? Math.max(0, tl.length - 1) : Math.min(state.profSelectedGame, Math.max(0, tl.length - 1));
    let peakG = tl[0], lowG = tl[0];
    const selHalo = svgEl("circle", {
      id: "elo-sel-halo",
      cx: tl[selIdx] ? sx(tl[selIdx].gno) : -20,
      cy: tl[selIdx] ? sy(tl[selIdx].elo) : -20,
      r: 10, fill: "var(--chart-1)", "fill-opacity": 0.18
    });
    svg.appendChild(selHalo);

    tl.forEach((g, i) => {
      if (g.elo > peakG.elo) peakG = g;
      if (g.elo < lowG.elo) lowG = g;
      const isSel = i === selIdx;
      const cx = sx(g.gno), cy = sy(g.elo);
      svg.appendChild(svgEl("circle", {
        "data-dot-gi": i,
        class: isSel ? "is-sel-dot" : "",
        cx, cy, r: isSel ? 6 : 4,
        fill: g.won ? "var(--pos)" : "var(--neg)",
        stroke: isSel ? "var(--ink)" : "var(--surface)",
        "stroke-width": isSel ? 2 : 1.2
      }));
      const hit = svgEl("circle", {
        "data-hit-gi": i, cx, cy, r: 10, fill: "transparent",
        tabindex: "0", role: "button",
        "aria-label": `Game #${g.gno}: ${g.won ? "Win" : "Loss"} ${g.setsStr}`,
        style: "cursor:pointer;"
      });
      const pick = () => selectProfileGame(i);
      hit.addEventListener("mouseenter", pick);
      hit.addEventListener("focus", pick);
      hit.addEventListener("click", pick);
      bindKeyActivate(hit, pick);
      svg.appendChild(hit);
    });

    if (tl.length > 1) {
      const placeTag = (g, dy, col, txt) => {
        const anchor = g.gno <= tl.length * 0.15 ? "start" : (g.gno >= tl.length * 0.85 ? "end" : "middle");
        const x = anchor === "start" ? Math.max(pad.l + 4, sx(g.gno)) : (anchor === "end" ? Math.min(pad.l + pw - 4, sx(g.gno)) : sx(g.gno));
        const y = Math.max(pad.t + 12, Math.min(pad.t + ph - 6, sy(g.elo) + dy));
        svg.appendChild(svgEl("text", {
          x, y, "text-anchor": anchor, fill: col, "font-size": 12, "font-weight": 600,
          style: "paint-order:stroke;stroke:var(--surface-subtle);stroke-width:3px;stroke-linejoin:round;"
        }, txt));
      };
      placeTag(peakG, -10, "var(--pos)", `Peak ${peakG.elo.toFixed(1)} (#${peakG.gno})`);
      if (lowG.gno !== peakG.gno) placeTag(lowG, 18, "var(--neg)", `Low ${lowG.elo.toFixed(1)} (#${lowG.gno})`);
    }

    updateMatchInspector(pl, selIdx);
    renderProfileMatchLog(tl, selIdx);
    renderProfileMatchups(pl);
  }

  const onProfFilter = debounce(val => {
    const prevIdx = state.profileIdx;
    populateProfileSelect(val);
    if (state.profileIdx !== prevIdx) state.profLogLimit = 25;
    renderProfile();
  }, 150);
  profFilter.addEventListener("input", e => onProfFilter(e.target.value));
  profSelect.addEventListener("change", e => openPlayerProfile(Number(e.target.value)));
  bindStateCheck("chk-rolling", "rollingWin", () => renderProfile());
  const renderMatchupsRaf = rafThrottle(() => renderProfileMatchups(mmrPlayers[state.profileIdx]));
  document.getElementById("min-shared").addEventListener("input", e => {
    state.minShared = Number(e.target.value);
    document.getElementById("min-shared-val").textContent = state.minShared;
    renderMatchupsRaf();
  });
  document.getElementById("matchup-sort").addEventListener("change", e => { state.matchupSort = e.target.value; renderProfileMatchups(mmrPlayers[state.profileIdx]); });

  // TAB 4: METHODOLOGY & VALIDATION
  function renderEngine() {
    if (!hasPbp) return;
    const m = SITE_DATA.meta;
    document.getElementById("bpm-sub").textContent = `Scaled to pts = +3.0 across ${m.box_matches} box-score matches (LOO-CV R² = ${m.bpm_r2 ?? "-"}). Passive volume touches turn negative once points are controlled.`;
    document.getElementById("cv-sub").textContent = `Out-of-sample rally log-loss (longer bar = lower loss) and Spearman-Brown split-half reliability across ${m.pbp_qualified} qualified players.`;

    const svg = document.getElementById("kinds-svg");
    svg.innerHTML = "";
    const kinds = SITE_DATA.markov_kinds;
    const valFn = k => state.kindMetric === "epa" ? k[2] : (state.kindMetric === "v_all" ? 100 * k[3] : (state.kindMetric === "v_nt" ? 100 * k[4] : k[1]));
    const vals = kinds.map(valFn);
    const minV = state.kindMetric === "epa" ? Math.min(...vals, 0) : 0, maxV = Math.max(...vals, 1);
    const padL = minV < 0 ? 142 : 96, padR = 72, iw = 580 - padL - padR;
    const lblX = minV < 0 ? 78 : padL - 10;
    const sx0 = padL + ((0 - minV) / (maxV - minV)) * iw;
    const sc = v => padL + ((v - minV) / (maxV - minV)) * iw;
    svg.appendChild(svgEl("line", { x1: sx0, y1: 18, x2: sx0, y2: 318, stroke: "var(--ink-muted)", "stroke-dasharray": "3,3", "stroke-opacity": 0.55 }));
    kinds.forEach((k, i) => {
      const v = valFn(k), y = 24 + i * 26, sel = k[0] === state.selectedKind;
      const xStart = Math.min(sx0, sc(v)), bw = Math.max(2, Math.abs(sc(v) - sx0));
      const rect = svgEl("rect", {
        x: xStart, y: y + 2, width: bw, height: 18, rx: 3,
        fill: state.kindMetric === "epa" ? (v >= 0 ? "var(--pos)" : "var(--neg)") : "var(--chart-1)",
        "fill-opacity": sel ? 1 : 0.72,
        stroke: sel ? "var(--ink)" : "none", "stroke-width": sel ? 1.6 : 0, style: "cursor:pointer;"
      });
      const lbl = svgEl("text", { x: lblX, y: y + 15, "text-anchor": "end", fill: "var(--ink)", "font-size": 12, "font-weight": sel ? 700 : 500, style: "cursor:pointer;" }, k[0]);
      const pick = () => { state.selectedKind = k[0]; renderEngine(); };
      rect.addEventListener("click", pick); lbl.addEventListener("click", pick);
      svg.appendChild(rect); svg.appendChild(lbl);
      const txtVal = state.kindMetric === "count" ? `${k[1]}` : (state.kindMetric === "epa" ? `${v >= 0 ? "+" : ""}${v.toFixed(2)}` : `${v.toFixed(1)}%`);
      svg.appendChild(svgEl("text", { x: v >= 0 ? xStart + bw + 7 : xStart - 7, y: y + 15, "text-anchor": v >= 0 ? "start" : "end", fill: "var(--ink-muted)", "font-size": 12 }, txtVal));
    });

    document.getElementById("substate-title").textContent = "Sub-states: " + state.selectedKind;
    const rows = SITE_DATA.markov_states.filter(s => s[0] === state.selectedKind).sort((a, b) => a[1] - b[1] || a[2].localeCompare(b[2]));
    document.getElementById("substate-body").innerHTML = rows.map(s => `
      <tr>
        <td class="left">T${s[1]}</td><td class="left muted">${esc(s[2])}</td>
        <td class="right">${s[3]}</td>
        <td class="right">${(100 * s[4]).toFixed(1)}%</td>
        <td class="right pri"><b>${s[6] !== null ? (100 * s[6]).toFixed(1) + "%" : "-"}</b></td>
        <td class="right">${(100 * s[7]).toFixed(1)}%</td>
      </tr>`).join("");

    // BPM Weights
    const bpmSvg = document.getElementById("bpm-svg");
    bpmSvg.innerHTML = "";
    const bpm = SITE_DATA.bpm_weights;
    if (bpm.length) {
      const bMin = Math.min(0, ...bpm.map(b => Math.min(b[1], b[2]))) - 0.3;
      const bMax = Math.max(0, ...bpm.map(b => Math.max(b[1], b[2]))) + 0.3;
      const bPadL = 62, bPadR = 148, bW = 560 - bPadL - bPadR;
      const scB = v => bPadL + ((v - bMin) / (bMax - bMin)) * bW;
      const zeroX = scB(0);
      bpmSvg.appendChild(svgEl("line", { x1: zeroX, y1: 22, x2: zeroX, y2: 266, stroke: "var(--ink-muted)", "stroke-dasharray": "3,3", "stroke-opacity": 0.55 }));
      bpm.forEach((b, i) => {
        const y = 30 + i * 29;
        bpmSvg.appendChild(svgEl("text", { x: bPadL - 10, y: y + 15, "text-anchor": "end", fill: "var(--ink)", "font-size": 12, "font-weight": 600 }, b[0]));
        const ox = Math.min(zeroX, scB(b[1])), ow = Math.max(2, Math.abs(scB(b[1]) - zeroX));
        const ex = Math.min(zeroX, scB(b[2])), ew = Math.max(2, Math.abs(scB(b[2]) - zeroX));
        bpmSvg.appendChild(svgEl("rect", { x: ox, y: y + 2, width: ow, height: 9, fill: "var(--chart-2)", rx: 2 }));
        bpmSvg.appendChild(svgEl("rect", { x: ex, y: y + 13, width: ew, height: 9, fill: b[2] >= 0 ? "var(--chart-1)" : "var(--neg)", rx: 2 }));
        bpmSvg.appendChild(svgEl("text", { x: Math.max(ox + ow, ex + ew) + 8, y: y + 16, fill: "var(--ink-muted)", "font-size": 12 }, `Off ${b[1].toFixed(1)} / Emp ${b[2] >= 0 ? "+" : ""}${b[2].toFixed(2)}`));
      });
      bpmSvg.appendChild(svgEl("rect", { x: bPadL, y: 279, width: 12, height: 8, fill: "var(--chart-2)", rx: 2 }));
      bpmSvg.appendChild(svgEl("text", { x: bPadL + 18, y: 287, fill: "var(--ink)", "font-size": 12 }, "In-game MVP"));
      bpmSvg.appendChild(svgEl("rect", { x: bPadL + 130, y: 279, width: 12, height: 8, fill: "var(--chart-1)", rx: 2 }));
      bpmSvg.appendChild(svgEl("text", { x: bPadL + 148, y: 287, fill: "var(--ink)", "font-size": 12 }, "Empirical LOO-CV BPM"));
    }

    // CV Chart (dynamic scale so lower log-loss cleanly reads as longer bar)
    const cvSvg = document.getElementById("cv-svg");
    cvSvg.innerHTML = "";
    const cvRows = SITE_DATA.cv_bench;
    if (cvRows.length) {
      const losses = cvRows.map(c => c[2]);
      const lMax = Math.max(...losses) + 0.0012;
      const lMin = Math.min(...losses) - 0.0012;
      const cPadL = 186, cPadR = 148, cW = 560 - cPadL - cPadR;
      cvRows.forEach((c, i) => {
        const y = 16 + i * 28;
        const w = Math.max(10, ((lMax - c[2]) / Math.max(1e-6, lMax - lMin)) * cW);
        const last = i === cvRows.length - 1;
        cvSvg.appendChild(svgEl("text", { x: cPadL - 10, y: y + 14, "text-anchor": "end", fill: "var(--ink)", "font-size": 12, "font-weight": last ? 700 : 500 }, c[0]));
        cvSvg.appendChild(svgEl("rect", { x: cPadL, y: y + 2, width: cW, height: 16, rx: 3, fill: "var(--line)", "fill-opacity": 0.4 }));
        cvSvg.appendChild(svgEl("rect", { x: cPadL, y: y + 2, width: w, height: 16, rx: 3, fill: last ? "var(--pos)" : "var(--chart-1)" }));
        cvSvg.appendChild(svgEl("text", { x: cPadL + w + 8, y: y + 14, fill: "var(--ink-muted)", "font-size": 12 }, `${c[2].toFixed(5)} · AUC ${c[4].toFixed(3)}`));
      });
    }

    // Reliability Chart
    const relSvg = document.getElementById("rel-svg");
    relSvg.innerHTML = "";
    const rPadL = 196, rPadR = 142, rW = 560 - rPadL - rPadR;
    SITE_DATA.reliability.forEach((r, i) => {
      const y = 12 + i * 23;
      const barW = Math.max(4, Math.min(1, r[2]) * rW);
      relSvg.appendChild(svgEl("text", { x: rPadL - 10, y: y + 13, "text-anchor": "end", fill: "var(--ink)", "font-size": 12 }, r[0]));
      relSvg.appendChild(svgEl("rect", { x: rPadL, y: y + 3, width: rW, height: 12, rx: 2, fill: "var(--line)", "fill-opacity": 0.4 }));
      relSvg.appendChild(svgEl("rect", { x: rPadL, y: y + 3, width: barW, height: 12, rx: 2, fill: r[2] >= 0.6 ? "var(--pos)" : "var(--warn)" }));
      relSvg.appendChild(svgEl("text", { x: rPadL + barW + 8, y: y + 13, fill: "var(--ink-muted)", "font-size": 12 }, `SB ${r[2].toFixed(2)} (r=${r[1].toFixed(2)})`));
    });
  }
  document.getElementById("kind-metric").addEventListener("change", e => { state.kindMetric = e.target.value; renderEngine(); });

  // Glossary Modal (100% player-agnostic)
  const GLOSSARY_GROUPS = [
    {
      title: "Core composite and efficiency metrics",
      items: [
        ["VPM", "Volleyball Plus-Minus", `Flagship overall effectiveness rating (team-equivalent expected point margin per 100 rallies above average): ${Math.round(SITE_DATA.meta.default_w_epa * 100)}% calibrated PBP EPA/100R + ${100 - Math.round(SITE_DATA.meta.default_w_epa * 100)}% Rally RAPM (auto-tuned out-of-fold).`],
        ["O-VPM / D-VPM", "Offensive & Defensive VPM", "Additive split of VPM (O-VPM + D-VPM = VPM) combining offensive PBP EPA + Sideout RAPM vs. defensive PBP EPA + Serve RAPM."],
        ["V-Eff", "Volleyball Touch Efficiency", "Lobby- and role-centered outcome-aware play-by-play Expected Points Added per 100 Touches (EPA/100T). Measures per-touch execution quality across all five actions without positional role-mix or lobby-tier bias."],
        ["EPA", "Expected Points Added", "Zero-sum change in rally win probability caused by a contact: V(after) - V(before). Positive EPA increases your team's rally win odds."],
        ["Usage (Use)", "Touch Share per Rally", "Attributed contacts divided by rallies played."],
        ["V-WAR", "Volleyball Wins Above Replacement", "Cumulative Best-of-3 (21-pt) match wins contributed above replacement level (p20 of qualified humans), scaled by 1/team_size slot exposure."]
      ]
    },
    {
      title: "Lineup impact and matchmaking ratings",
      items: [
        ["RAPM", "Regularized Adjusted Plus-Minus", "Ridge regression (alpha = 40) predicting rally outcomes from on-court lineups, controlling for teammates, opponents, CPU fills, and serving team."],
        ["Serve / Sideout RAPM", "Phase-Split RAPM", "Serve RAPM measures breakpoint impact when your team serves; Sideout RAPM measures receive/offense impact when returning serve."],
        ["BT MMR", "Global Bradley-Terry MMR", "L2-regularized logistic skill rating fitted across all verified matches simultaneously, scaled to Elo units and centered at 1500 (no match-order bias)."],
        ["Elo MMR", "Chronological Team Elo", "Sequential match-by-match rating (start 1500, K = 32) updated from mean team Elo after each game."]
      ]
    },
    {
      title: "Volleyball splits and validation",
      items: [
        ["TrueHit%", "True Hitting Percentage", "(True Kills - Direct & Stuff-Blocked Attack Errors) / Attack Attempts, including kills forced off a failed defensive touch."],
        ["TrueAce% / ServeErr%", "Serve Splits", "TrueAce% counts direct aces plus serves forcing a failed receive/shank; ServeErr% is direct serve fault rate."],
        ["Shank%", "Bad Shank Rate", "Share of defensive/receive touches tagged shank that did not lead to an in-system attack. Clean high-power digs are graded by their next-touch outcome and do not count."],
        ["Empirical BPM", "LOO-CV Box Plus-Minus", "Match point-margin weights learned via Leave-One-Out Ridge regression across box-score matches, compared against the game's hardcoded MVP weights."],
        ["V_all / V_nt", "Markov State Values", "V_all = overall empirical win probability after a state; V_nt = win probability conditioned on the rally continuing (used in EPA to prevent mixture bias)."],
        ["SB", "Spearman-Brown Reliability", "Full-sample reliability estimate 2r / (1 + r) from odd/even rally split-half correlation r."]
      ]
    },
    {
      title: "Role metrics (Spiker, Setter, Libero)",
      items: [
        ["A-Eff / A-VPM", "Spiker Attack Efficiency & Impact", "Opponent- and context-adjusted attack value per 100 attempts (spikes and tips, excluding setter dumps) scored on the full attack-outcome ladder (direct & deflected kills, block tools, OOS scrambles, clean digs, stuff blocks, and errors), shrunk by m=40 (A-Eff) or per 100 rallies at m=150 (A-VPM)."],
        ["A-RAPM", "Causal Attack RAPM", "Pure outcome-only causal Attack RAPM adjusting simultaneously for opposing defenders, cohort, and rally context on the full attack-outcome ladder (no power/tip style features)."],
        ["S-Eff / S-VPM", "Setter Contact Delivery & Defense-Adjusted 2T Impact", "Contact-only empirical-Bayes setter rating combining incoming-threat-adjusted set delivery (S_*) with opponent-defense-adjusted 2nd-touch offense (D_*) per 100 actions. 2nd-touch attacks, tips, and dumps are adjusted out-of-fold for opposing defense strength (estimated jointly across spiker swings and setter 2nd-touch attacks), opposing CPUs, and 4v4 vs. 5v5 court coverage; pure sets stay unadjusted. S-VPM remains cumulative setting value per 100 rallies."],
        ["Att% (Setter)", "Attackable Set Rate", "Share of setting actions producing a 3rd-touch teammate attack or an active 2nd-touch dump."],
        ["L-Eff / L-VPM", "Libero OAA + Two-Way + Defensive RAPM", "50/50 blend of Two-Way Outs Above Average (phase-stratified touch quality + coverage saves against untouched kills/aces + non-spiker 2nd-touch impact, shrunk by m=550 threats) and Prior-Informed Defensive RAPM controlling for opponent server/attacker strength and defending setter."],
        ["SR-OAA / Dig-OAA / Cov-OAA", "Serve Passing, Digging & Coverage (vs. Average)", "Compares a player to an average non-setter defender facing the same serves (SR-OAA) or spikes/tips/dumps (Dig-OAA). 0.0 is average; higher means more balls kept alive and passed cleanly. Unlike plain Pass %, diving for tough balls and reaching ones teammates would let hit the floor (Cov-OAA) both earn credit, while bad sets after a good pass are neutralized."],
        ["2nd%T / 2nd-Eff", "Libero Second-Touch Share & Non-Setter Delivery", "2nd%T is the share of a libero's own touches taken as the team's second contact (bump-set, 2nd-touch attack, or dump) when the designated setter does not take it. 2nd-Eff grades those touches against a dedicated non-setter 2nd-touch baseline (m=25) so emergency bump-sets are not penalized against full-time setters while 2nd-touch offense earns full credit."],
        ["SP-RAPM / Disr-RAPM / Blk-Eff", "Serve Disruption & Net Blocking", "SP-RAPM is opponent- and teammate-adjusted serve pressure combining log-odds aces (projected to a standard ~9% high-level ace lobby so casual-lobby aces do not inflate ratings) and faults with 4x non-ace disruption (c1+c2 quality, 2T offense vs overpasses, setter/non-setter disruption, c2 set power, pass-to-set time dt12, receive/set coordinates, and replay snapshots when tracked: 2+ defenders diving/rolling, 4.5 m+ forced receiver sprint, and standing vs diving deep passes past 11 m) so disruption carries the majority of the rating. Disr-RAPM isolates pure non-ace disruption. Blk-Eff measures lobby-centered outcome-aware EPA on touched blocks only (m=60)."],
        ["Opp-MMR Adj", "Opponent Lobby Baseline", "Removed. A 5-fold linear adjustment on opposing lineup BT MMR did not improve Libero pass-grade or Setter delivery split-half reliability, and it concentrated a structural tax on the single local recorder. Role grades now use raw out-of-fold pass, set, and attack outcomes."],
        ["+/-1 SE / Last 7d", "Uncertainty & Recent Form", "+/-1 SE shows posterior standard error from per-event variance or Bradley-Terry Hessian; Last 7d isolates the trailing 7 days of telemetry."],
        ["G3 / G2 / G1 / G0", "DataVolley Pass-Grade Ladder", "G3_insys_att leads to attack/dump; G_overpass_nt caps lucky bounce overpasses; G2_insys_tip; G1_carom_alive is a carom kept on-side; G1_oos; G2_blk_neutral and G2_set_neutral neutralize opponent blocks on clean passes (missed setter jumpsets) and setter errors; G0_err is a terminal error. Shank tags are graded by their next-touch outcome."]
      ]
    }
  ];

  const SIMPLE_GLOSSARY_GROUPS = [
    {
      title: "Overall ratings & rankings",
      items: [
        ["MMR", "Skill Rating", "Overall win-loss rating across all verified matches, centered around 1500. Beating stronger teams raises it faster; losing to weaker teams drops it more."],
        ["VPM", "Overall Impact", "Main all-around stat estimating extra points added to your team per 100 rallies compared to an average player (0.0 is average). Splits cleanly into Offense (O-VPM) + Defense (D-VPM) = VPM."],
        ["Per-Touch", "Touch Impact (100 = Avg)", "Measures how much each of a player's touches improves their team's odds of winning a rally, shown on the shared 100-centered scale (100 = qualified average, ~117+ = Elite). Match Recaps still show single-game Match EPA."],
        ["RAPM", "Team Impact (+/-)", "Measures whether a team wins more rallies with this player on the court, adjusted for how strong their teammates and opponents are."],
        ["Peak Elo", "Highest Match Rating", "Highest sequential match-by-match rating a player has reached. Unlike MMR, Elo updates one match at a time in chronological order."],
        ["Percentiles", "0-99 Rank Scale", "Shows how a player compares to other qualified players (90th pct = top 10%). Skill bars and the compare radar use percentiles so different stats share one scale."]
      ]
    },
    {
      title: "Spiking & setting",
      items: [
        ["Spiker Eff", "Attacking Impact (100 = Avg)", "Overall attacking rating across spikes and tips on a shared 100-centered scale: 100 is an average qualified spiker, ~117+ is Elite, and ~125+ is top 5%."],
        ["Kill-Err % / Kills / 100R", "Net Finishing & Scoring Pace", "Kill-Err % is kills minus errors divided by swings (shown with + or -). Kills / 100R is how many attack points they score per 100 rallies played."],
        ["Kill % / Error %", "Finishing & Mistakes", "Kill % is how often a swing scores a point. Error % is how often a swing goes out, hits the net, or gets blocked for a point loss (lower is better)."],
        ["Setter Eff", "Setting Impact (100 = Avg)", "Overall setting rating based on how often sets create clean attacks and how well 2nd-touch attacks, tips, and dumps score against opposing defenses. 100 is an average qualified setter, ~117+ is Elite."],
        ["Set % / Attackable %", "Setting Workload & Quality", "Set % is the share of this player's own touches spent setting or attacking on the 2nd touch. Attackable % is how often a set gives a teammate a clean swing (or puts up a live 2nd-touch attack)."],
        ["Kill-Err %", "Scoring Off Their Sets", "After this setter's sets: teammate kills minus errors divided by swings (shown with + or -). Positive means hitters score more points than they give away on errors and blocks."],
        ["Dump Win %", "2nd-Touch Surprise Attacks", "How often a setter's surprise attack, tip, or dump on the 2nd touch wins the point right away. Only shown for setters with at least 15 tries (total tries appear under their name)."]
      ]
    },
    {
      title: "Defense, serving & blocking",
      items: [
        ["Libero Eff", "Overall Defense (100 = Avg)", "How well this player keeps the ball alive and playable on the shared 100-centered scale (100 = average qualified libero, ~117+ = Elite). Combines passing serves, digging spikes, and chasing down tough balls others let drop."],
        ["Receives / Digs", "Serve Passing & Spike Digging (100 = Avg)", "Compare a defender to an average qualified libero facing the same serves (Receives) or spikes and tips (Digs). 100 is average, ~115+ is strong, and below 90 means more drops or rough passes. Unlike plain Pass %, diving for a hard spike and chasing down balls others leave alone both count, and a bad set after your good pass never hurts you."],
        ["Pass-to-Attack % / Error %", "Setting Up Attacks & Mistakes", "Pass-to-Attack % is how often a pass or dig leads directly to a teammate's attack or dump (excludes tips, bumps, free balls, and overpasses). Error % is how often a pass or dig loses the point right away (lower is better)."],
        ["Serve Eff / Disrupt / Disrupt %", "Serving Pressure (100 = Avg)", "Serve Eff balances aces, faults, and knock-off-balance passes equally in tougher lobbies, adjusted for how strong the opposing receivers are (100 = average qualified server, ~117+ = Elite). Disrupt rates received serves on the same 100 scale without aces or faults. Disrupt % is how often a received serve breaks a clean pass and set."],
        ["Block Eff / Blocks / 100R", "Net Blocking (100 = Avg)", "Block Eff rates touched blocks at the net on the shared 100-centered scale (100 = average qualified blocker, ~117+ = Elite). Blocks / 100R is how many blocks a player touches per 100 rallies; Stuff % wins points outright while Error % loses them."]
      ]
    },
    {
      title: "Player card & match terms",
      items: [
        ["Qualified / Small Sample", "Leaderboard Minimums", "Players need at least 100 recorded rallies for the main leaderboard, plus higher role-specific rally and touch minimums for role tabs. Smaller samples still show on player cards."],
        ["Primary / Hybrid / Spot", "Role Share", "Shows whether a player spends most of their rallies in that role (Primary) or splits time across multiple roles (Hybrid or Spot)."],
        ["PBP / Box Stats", "Data Sources", "PBP (play-by-play) tracks every touch in recorded matches. Box stats are end-of-match totals (pts, spk, blk, dig, rcv, set, ast, ace) shown per 100 rallies (/100R)."],
        ["Performance Trend", "Recent 10-Game Form", "Looks at a player's last 10 matches to show whether their recent win rate and rating change are climbing, steady, or cooling."],
        ["Official Rank", "In-Game Ranked Tier", "In-game ranked ladder badge from Novice up through Rookie, Amateur, Semi-Pro, Pro, All-Star, and National."]
      ]
    }
  ];

  const glossaryModal = document.getElementById("glossary-modal"), glossarySearch = document.getElementById("glossary-search");
  const glossaryTitle = document.getElementById("glossary-title"), glossarySub = document.getElementById("glossary-sub");
  let glossaryFullOverride = false;
  const matchGlossaryItem = ([c, n, d], q) => !q || c.toLowerCase().includes(q) || n.toLowerCase().includes(q) || d.toLowerCase().includes(q);
  function renderGlossary(filter = "") {
    const q = filter.trim().toLowerCase();
    const isSimpleMode = state.viewMode === "simple";
    const useSimple = isSimpleMode && !glossaryFullOverride;
    const groups = useSimple ? SIMPLE_GLOSSARY_GROUPS : GLOSSARY_GROUPS;

    glossaryTitle.textContent = useSimple ? "Quick stats guide" : "Metrics and acronyms glossary";
    if (glossarySub) {
      glossarySub.textContent = useSimple
        ? "Plain-English guide to the ratings, roles, and stats shown in Simple mode."
        : "Reference for every volleyball, impact, and validation term on this site.";
    }
    glossarySearch.placeholder = useSimple ? "Search stats (e.g. VPM, MMR, Kill %)..." : "Filter terms (e.g. RAPM, V_nt)...";

    const cheatHtml = (useSimple && !q) ? `<div class="band glossary-cheat">
      <div class="glossary-cheat-item"><b>Role ratings (100 = avg)</b><span>Spiker, Setter, Libero, Serve &amp; Block Eff all use one scale: 100 is average, ~117+ is Elite.</span></div>
      <div class="glossary-cheat-item"><b>+ / - numbers</b><span>For VPM &amp; RAPM, 0.0 is average. Positive (+) is above average; negative (-) is below.</span></div>
      <div class="glossary-cheat-item"><b>Skill Rating (MMR)</b><span>Centered around 1500. Higher means a stronger win-loss record.</span></div>
      <div class="glossary-cheat-item"><b>Percentiles (pct)</b><span>0 to 99 rank vs. qualified players. 90th pct = top 10%.</span></div>
    </div>` : "";

    const html = groups.map(g => {
      const hits = g.items.filter(item => matchGlossaryItem(item, q));
      if (!hits.length) return "";
      return `<div><h3 style="margin-bottom:8px;">${esc(g.title)}</h3><div class="glossary-grid">${hits.map(([c, n, d]) => `
        <div class="glossary-item">
          <div class="between"><b class="pri">${esc(c)}</b><span class="muted">${esc(n)}</span></div>
          <p class="prose" style="font-size:var(--text-sm);">${esc(d)}</p>
        </div>`).join("")}</div></div>`;
    }).join("");

    let bodyHtml = cheatHtml + html;
    if (!html) {
      const advHasHit = useSimple && q && GLOSSARY_GROUPS.some(g => g.items.some(item => matchGlossaryItem(item, q)));
      bodyHtml = advHasHit
        ? `<div class="s-upsell"><span>No beginner guide entries match "${esc(filter)}", but it appears in the full glossary.</span><button type="button" class="btn btn-sm" id="glossary-mode-switch">show full glossary</button></div>`
        : `<p class="muted">No glossary entries match "${esc(filter)}".</p>`;
    } else if (isSimpleMode) {
      bodyHtml += useSimple
        ? `<div class="s-upsell"><span>Want formulas, Markov states, or Advanced mode acronyms?</span><button type="button" class="btn btn-sm" id="glossary-mode-switch">show full glossary</button></div>`
        : `<div class="s-upsell"><span>Viewing the full Advanced glossary.</span><button type="button" class="btn btn-sm" id="glossary-mode-switch">back to simple guide</button></div>`;
    }

    const bodyEl = document.getElementById("glossary-body");
    bodyEl.innerHTML = bodyHtml;
    const sw = document.getElementById("glossary-mode-switch");
    if (sw) sw.addEventListener("click", () => { glossaryFullOverride = !glossaryFullOverride; renderGlossary(glossarySearch.value); });
  }
  const openGlossary = () => { glossaryFullOverride = false; renderGlossary(glossarySearch.value); openModal(glossaryModal, glossarySearch); };
  document.getElementById("open-glossary").addEventListener("click", openGlossary);
  document.getElementById("footer-glossary").addEventListener("click", openGlossary);
  document.getElementById("close-glossary").addEventListener("click", () => closeModal(glossaryModal));
  glossaryModal.addEventListener("click", e => { if (e.target === glossaryModal) closeModal(glossaryModal); });
  glossarySearch.addEventListener("input", e => renderGlossary(e.target.value));

  document.addEventListener("keydown", e => {
    if (e.key === "Escape" && !glossaryModal.classList.contains("hidden")) closeModal(glossaryModal);
  });

  function renderActiveTab() {
    if (state.tab === "scatter") { renderScatter(); renderSandboxTable(); }
    else if (state.tab === "spiker") { renderSpikerTab(); }
    else if (state.tab === "setter") { renderSetterTab(); }
    else if (state.tab === "libero") { renderLiberoTab(); }
    else if (state.tab === "specialists") { renderSpecialistsTab(); }
    else if (state.tab === "compare") { renderCompare(); renderMainTable(); }
    else if (state.tab === "profile") { renderProfile(); }
    else if (state.tab === "engine") { renderEngine(); }
  }

  // Graceful MMR-only mode if dataset has no PBP telemetry
  if (!hasPbp) {
    ["scatter", "spiker", "setter", "libero", "specialists", "engine"].forEach(t => {
      document.querySelector(`[data-tab="${t}"]`).classList.add("hidden");
    });
  }

  initHeader();
  recomputeSandbox();
  syncSandboxLabels();
  // Initial view render is triggered by initViewMode() in app_simple.js
