  // MATCH RECAP MODAL (Simple default + Advanced full table)
  const matchModalEl = document.getElementById("match-modal");
  const closeMatchBtn = document.getElementById("close-match-modal");
  const matchCopyBtn = document.getElementById("match-copy-link");

  const MR_IC = {
    trophySm: '<svg class="mr-ic mr-ic-sm" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 9H4.5a2.5 2.5 0 0 1 0-5H6"/><path d="M18 9h1.5a2.5 2.5 0 0 0 0-5H18"/><path d="M4 22h16"/><path d="M18 2H6v7a6 6 0 0 0 12 0V2Z"/></svg>',
    zap: '<svg class="mr-ic mr-ic-sm" viewBox="0 0 24 24" aria-hidden="true"><path d="M13 2 3 14h9l-1 8 10-12h-9l1-8z"/></svg>',
    spk: '<svg class="mr-ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M5 5l14 14"/><path d="M19 9v10H9"/></svg>',
    spkSm: '<svg class="mr-ic mr-ic-sm" viewBox="0 0 24 24" aria-hidden="true"><path d="M5 5l14 14"/><path d="M19 9v10H9"/></svg>',
    set: '<svg class="mr-ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 17c3-9 13-9 16 0"/><path d="M12 4v4"/><path d="M9.5 6.5 12 4l2.5 2.5"/></svg>',
    setSm: '<svg class="mr-ic mr-ic-sm" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 17c3-9 13-9 16 0"/><path d="M12 4v4"/><path d="M9.5 6.5 12 4l2.5 2.5"/></svg>',
    lib: '<svg class="mr-ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3l7 3v5c0 5-3.5 8.5-7 10-3.5-1.5-7-5-7-10V6l7-3z"/></svg>',
    libSm: '<svg class="mr-ic mr-ic-sm" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3l7 3v5c0 5-3.5 8.5-7 10-3.5-1.5-7-5-7-10V6l7-3z"/></svg>',
    blk: '<svg class="mr-ic" viewBox="0 0 24 24" aria-hidden="true"><rect x="4" y="4" width="6" height="16" rx="2"/><rect x="14" y="4" width="6" height="16" rx="2"/></svg>',
    blkSm: '<svg class="mr-ic mr-ic-sm" viewBox="0 0 24 24" aria-hidden="true"><rect x="4" y="4" width="6" height="16" rx="2"/><rect x="14" y="4" width="6" height="16" rx="2"/></svg>',
  };

  const MR_ROLE_ORDER = { set: 0, spk: 1, lib: 2 };
  const MR_UPSET_MMR_GAP = 25;
  const MR_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const mrUi = { mode: "simple", group: "team", showSubs: false };

  function mrRoleOf(r) {
    const spkN = r[6] || 0, setN = r[8] || 0, libN = r[10] || 0;
    if (setN >= 4 && setN >= spkN && setN >= libN) return "set";
    if (spkN >= 2 || (r[5] !== null && r[5] !== undefined)) return "spk";
    if (libN > 0 || (r[9] !== null && r[9] !== undefined)) return "lib";
    if (setN > 0 || (r[7] !== null && r[7] !== undefined)) return "set";
    return "lib";
  }

  function mrAvgMmr(team) {
    const vals = team
      .filter(idx => idx >= 0 && mmrPlayers[idx] && Number.isFinite(mmrPlayers[idx].bt_mmr))
      .map(idx => mmrPlayers[idx].bt_mmr);
    return vals.length ? Math.round(vals.reduce((a, b) => a + b, 0) / vals.length) : null;
  }

  function mrShortDate(ts) {
    const mt = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(ts || ""));
    if (!mt) return String(ts || "");
    const mon = MR_MONTHS[Number(mt[2]) - 1];
    return mon ? `${mon} ${Number(mt[3])}` : `${mt[2]}-${mt[3]}`;
  }

  function mrSignedCls(v) {
    return v > 0 ? "pos" : (v < 0 ? "neg" : "muted");
  }

  function mrWeighted(rows, valIdx, cntIdx) {
    let sum = 0, n = 0;
    for (const r of rows) {
      const v = r[valIdx], c = r[cntIdx] || 0;
      if (v !== null && v !== undefined && c > 0) { sum += v * c; n += c; }
    }
    return n > 0 ? { v: sum / n, n } : null;
  }

  function mrBlockTotal(rows) {
    let sum = 0, n = 0;
    for (const r of rows) {
      const v = r[11], c = r[12] || 0;
      if (v !== null && v !== undefined && c > 0) { sum += v; n += c; }
    }
    return n > 0 ? { v: sum, n } : null;
  }

  function mrParseRows(grades, winSide, winTeam, loseTeam, mode) {
    const winSet = new Set(winTeam.filter(i => i >= 0));
    const loseSet = new Set(loseTeam.filter(i => i >= 0));
    const teamSize = mode === "5v5" ? 5 : 4;
    const maxRallies = grades.reduce((mx, r) => Math.max(mx, r[3] || 0), 0);
    const hasRosterMatch = grades.some(r => r[1] >= 0 && ((r[2] === winSide ? winSet : loseSet).has(r[1])));
    const totalPerSideCap = grades.length <= teamSize * 2;
    const items = grades.map(r => {
      const nm = safeName(r[0], "");
      const isWin = r[2] === winSide;
      const sideSet = isWin ? winSet : loseSet;
      const inRoster = r[1] >= 0 && sideSet.has(r[1]);
      const isCore = totalPerSideCap || inRoster || (!hasRosterMatch && (r[3] || 0) >= Math.max(10, maxRallies * 0.6));
      const pMatch = r[1] < 0 ? players.find(p => p.name === nm) : null;
      const mmrVal = (r[1] >= 0 && mmrPlayers[r[1]] && Number.isFinite(mmrPlayers[r[1]].bt_mmr))
        ? Math.round(mmrPlayers[r[1]].bt_mmr) : null;
      return {
        raw: r, name: nm, mmrIdx: r[1], pbpIdx: pMatch ? pMatch.idx : -1,
        canClick: r[1] >= 0 || !!pMatch, mmr: mmrVal,
        isWin, isSub: !isCore, role: mrRoleOf(r),
        rallies: r[3] || 0, epa: Number(r[4] || 0), mvp: false,
      };
    });
    const winCore = items.filter(it => it.isWin && !it.isSub).sort((a, b) => b.epa - a.epa);
    const winTop = winCore[0] || items.filter(it => it.isWin).sort((a, b) => b.epa - a.epa)[0];
    if (winTop && winTop.epa > 0) winTop.mvp = true;
    return { items, maxRallies };
  }

  function mrByRole(a, b) {
    return (Number(a.isSub) - Number(b.isSub))
      || ((MR_ROLE_ORDER[a.role] ?? 9) - (MR_ROLE_ORDER[b.role] ?? 9))
      || (b.epa - a.epa);
  }

  function mrBarHtml(epa, scale) {
    const pct = epa === 0 ? 0 : Math.min(50, Math.max(2, (Math.abs(epa) / scale) * 50));
    const left = epa >= 0 ? 50 : 50 - pct;
    const bg = epa >= 0 ? "var(--pos)" : "var(--neg)";
    return `<div class="mr-bar"><span class="mr-zero"></span><span class="mr-bfill" style="left:${left.toFixed(1)}%;width:${pct.toFixed(1)}%;background:${bg};"></span></div>`;
  }

  function mrRenderDuels(winRows, loseRows, winLabel, loseLabel) {
    const rawW = winRows.map(x => x.raw), rawL = loseRows.map(x => x.raw);
    const phases = [
      { lbl: "Spike", ic: "spk", color: "var(--role-spiker)", lv: mrWeighted(rawW, 5, 6), rv: mrWeighted(rawL, 5, 6), d: 1, floor: 5 },
      { lbl: "Set",   ic: "set", color: "var(--role-setter)", lv: mrWeighted(rawW, 7, 8), rv: mrWeighted(rawL, 7, 8), d: 1, floor: 5 },
      { lbl: "Pass",  ic: "lib", color: "var(--role-libero-ink)", lv: mrWeighted(rawW, 9, 10), rv: mrWeighted(rawL, 9, 10), d: 1, floor: 5 },
      { lbl: "Block", ic: "blk", color: "var(--role-blocker)", lv: mrBlockTotal(rawW), rv: mrBlockTotal(rawL), d: 2, floor: 1 },
    ].filter(p => p.lv || p.rv);
    if (!phases.length) return "";
    return `<div class="mr-battle"><div class="mr-duels">${phases.map(p => {
      const lv = p.lv ? p.lv.v : 0, rv = p.rv ? p.rv.v : 0;
      const lc = p.lv ? p.lv.n : 0, rc = p.rv ? p.rv.n : 0;
      const maxV = Math.max(p.floor, Math.abs(lv), Math.abs(rv));
      const lw = p.lv ? Math.min(100, (Math.abs(lv) / maxV) * 100).toFixed(0) : "0";
      const rw = p.rv ? Math.min(100, (Math.abs(rv) / maxV) * 100).toFixed(0) : "0";
      const lFill = lv < 0 ? "is-loss" : (lv > 0 && lv >= rv ? "is-win" : "is-trail");
      const rFill = rv < 0 ? "is-loss" : (rv > 0 && rv >= lv ? "is-win" : "is-trail");
      const lTxt = lv < 0 ? "neg" : (lv > 0 && lv >= rv ? "pos" : "muted");
      const rTxt = rv < 0 ? "neg" : (rv > 0 && rv >= lv ? "pos" : "muted");
      const lStr = p.lv ? fmt(lv, p.d, true) : "-";
      const rStr = p.rv ? fmt(rv, p.d, true) : "-";
      const tip = `${p.lbl}: ${winLabel} ${lStr} (${lc}) vs ${loseLabel} ${rStr} (${rc})`;
      return `<div class="mr-duel" title="${esc(tip)}">
        <div class="mr-duel-num is-l ${p.lv ? lTxt : "muted"}">${lStr}</div>
        <div class="mr-track is-l"><div class="mr-fill ${lFill}" style="width:${lw}%"></div></div>
        <div class="mr-duel-mid"><span style="color:${p.color};display:inline-flex;">${MR_IC[p.ic]}</span><span>${p.lbl}</span></div>
        <div class="mr-track"><div class="mr-fill ${rFill}" style="width:${rw}%"></div></div>
        <div class="mr-duel-num is-r ${p.rv ? rTxt : "muted"}">${rStr}</div>
      </div>`;
    }).join("")}</div></div>`;
  }

  function mrSimpleRow(it, scale) {
    const r = it.raw;
    const chips = [];
    if (r[5] !== null && r[5] !== undefined) chips.push(`<span class="mr-pd" title="Spike pts/100 (${r[6]})"><span style="color:var(--role-spiker);display:inline-flex;">${MR_IC.spkSm}</span><b class="${mrSignedCls(r[5])}">${fmt(r[5], 1, true)}</b> <span>(${r[6]})</span></span>`);
    if (r[7] !== null && r[7] !== undefined) chips.push(`<span class="mr-pd" title="Set pts/100 (${r[8]})"><span style="color:var(--role-setter);display:inline-flex;">${MR_IC.setSm}</span><b class="${mrSignedCls(r[7])}">${fmt(r[7], 1, true)}</b> <span>(${r[8]})</span></span>`);
    if (r[9] !== null && r[9] !== undefined) chips.push(`<span class="mr-pd" title="Pass pts/100 (${r[10]})"><span style="color:var(--role-libero-ink);display:inline-flex;">${MR_IC.libSm}</span><b class="${mrSignedCls(r[9])}">${fmt(r[9], 1, true)}</b> <span>(${r[10]})</span></span>`);
    if (r[11] !== null && r[11] !== undefined && (r[12] || 0) > 0) chips.push(`<span class="mr-pd" title="Block EPA (${r[12]})"><span style="color:var(--role-blocker);display:inline-flex;">${MR_IC.blkSm}</span><b class="${mrSignedCls(r[11])}">${fmt(r[11], 2, true)}</b> <span>(${r[12]})</span></span>`);
    const metaParts = [];
    if (it.mmr !== null) metaParts.push(String(it.mmr));
    metaParts.push(`${it.rallies}r`);
    chips.push(`<span class="mr-pd">${esc(metaParts.join(" · "))}</span>`);
    if (it.canClick) {
      chips.push(`<button type="button" class="mr-profile-btn" data-modal-mmr="${it.mmrIdx}" data-modal-pbp="${it.pbpIdx}">Profile</button>`);
    }
    return `<div class="mr-prow" tabindex="0">
      <div class="mr-pmain">
        <span class="mr-role-ic is-${it.role}">${MR_IC[it.role + "Sm"]}</span>
        <div class="mr-pname"><span class="mr-pname-txt">${esc(it.name)}</span>${it.mvp ? `<span class="mr-mvp" title="Match MVP">${MR_IC.trophySm}MVP</span>` : ""}</div>
        ${mrBarHtml(it.epa, scale)}
        <div class="mr-pepa ${mrSignedCls(it.epa)}">${fmt(it.epa, 2, true)}</div>
      </div>
      <div class="mr-drawer">${chips.join("")}</div>
    </div>`;
  }

  function mrAdvRow(it, scale) {
    const r = it.raw;
    const sctx = (r.length > 21 && r[21] && typeof r[21] === "object") ? r[21] : null;
    const spk = (r[5] !== null && r[5] !== undefined)
      ? `<span class="mr-vmain ${mrSignedCls(r[5])}">${fmt(r[5], 1, true)}</span><span class="mr-vn">(${r[6]})</span>`
      : '<span class="mr-dash">-</span>';
    const hasSetSub = r.length > 17 && r[17] !== undefined;
    const pureN = hasSetSub ? Math.max(0, (r[8] || 0) - (r[15] || 0)) : 0;
    const t2N = hasSetSub ? (r[15] || 0) : 0;
    const stC = sctx && sctx.st ? sctx.st : null;
    const stExtra = (stC && stC[0] !== null) ? `Tempo ${fmt(stC[0], 2)}s` : "";
    const setTip = hasSetSub
      ? `Pure Set ${r[13] !== null ? fmt(r[13], 1, true) : "-"} (${pureN}) · 2T ${r[14] !== null ? fmt(r[14], 1, true) : "-"} (${t2N}) · ${r[16]}/${r[17]} assists${stExtra ? ` · ${stExtra}` : ""}`
      : stExtra;
    const setParts = [];
    if (pureN > 0 && r[13] !== null) setParts.push(`Pure <span class="${mrSignedCls(r[13])}">${fmt(r[13], 1, true)}</span> (${pureN})`);
    if (t2N > 0 && r[14] !== null) setParts.push(`2T <span class="${mrSignedCls(r[14])}">${fmt(r[14], 1, true)}</span> (${t2N})`);
    const astLine = (hasSetSub && (r[17] || 0) > 0) ? `${r[16]}/${r[17]} assists` : "";
    const setSub = hasSetSub
      ? `${setParts.length ? `<span class="mr-vsub">${setParts.join(" · ")}</span>` : ""}${astLine ? `<span class="mr-vsub">${astLine}</span>` : ""}`
      : "";
    const set = (r[7] !== null && r[7] !== undefined)
      ? `<span${setTip ? ` title="${esc(setTip)}"` : ""}><span class="mr-vmain ${mrSignedCls(r[7])}">${fmt(r[7], 1, true)}</span><span class="mr-vn">(${r[8]})</span></span>${setSub}`
      : '<span class="mr-dash">-</span>';
    const hasSc = r.length > 19 && r[18] !== null && r[18] !== undefined;
    const hasTq = r.length > 20 && r[20] !== null && r[20] !== undefined;
    const scTip = hasSc
      ? `Combined defense (touch qual + own saves vs untouched drops in your zone, no credit for teammate rescues). ${hasTq ? `Touches only ${fmt(r[20], 1, true)} (${r[10]}) · ` : ""}Coverage ${fmt(r[18], 1, true)} · Est. untouched ${fmt(r[19], 1)}`
      : "";
    const lib = (r[9] !== null && r[9] !== undefined)
      ? `<span${scTip ? ` title="${esc(scTip)}"` : ""}><span class="mr-vmain ${mrSignedCls(r[9])}">${fmt(r[9], 1, true)}</span><span class="mr-vn">(${r[10]})</span></span>${hasSc ? `<span class="mr-vsub">${hasTq ? `T ${fmt(r[20], 1, true)} · ` : `SC ${fmt(r[18], 1, true)} · `}u ${fmt(r[19], 1)}</span>` : ""}`
      : '<span class="mr-dash">-</span>';
    const blC = sctx && sctx.bl ? sctx.bl : null;
    const blTip = blC
      ? `Speed-adjusted Block EPA (raw ${fmt(blC[0], 2, true)})${blC[1] !== null ? ` · med incoming ${fmt(blC[1], 1)} m/s` : ""}${blC[3] > 0 ? ` · Team left ${blC[2]}/${blC[3]} (${Math.round((100 * blC[2]) / blC[3])}%) open` : ""}`
      : "";
    const blSub = (blC && blC[3] > 0) ? `${Math.round((100 * blC[2]) / blC[3])}%o` : "";
    const blk = (r[11] !== null && r[11] !== undefined && (r[12] || 0) > 0)
      ? `<span${blTip ? ` title="${esc(blTip)}"` : ""}><span class="mr-vmain ${mrSignedCls(r[11])}">${fmt(r[11], 2, true)}</span><span class="mr-vn">(${r[12]})</span></span>${blSub ? `<span class="mr-vsub">${esc(blSub)}</span>` : ""}`
      : '<span class="mr-dash">-</span>';
    const subMeta = it.isSub ? `sub · ${it.rallies}r` : `${it.mmr !== null ? `${it.mmr} · ` : ""}${it.rallies}r`;
    const attr = it.canClick ? ` class="mr-arow clickable${it.isSub ? " is-sub" : ""}" data-modal-mmr="${it.mmrIdx}" data-modal-pbp="${it.pbpIdx}" tabindex="0"` : ` class="mr-arow${it.isSub ? " is-sub" : ""}"`;
    return `<tr${attr}>
      <td class="left"><div class="mr-aname">
        <span class="mr-role-ic is-${it.role}${it.isSub ? " is-sub" : ""}">${MR_IC[it.role + "Sm"]}</span>
        <div><b>${esc(it.name)}</b>${it.mvp ? ` <span class="mr-mvp" title="Match MVP">${MR_IC.trophySm}</span>` : ""}<span class="mr-vsub" style="margin-top:0;">${esc(subMeta)}</span></div>
      </div></td>
      <td><b class="${mrSignedCls(it.epa)}">${fmt(it.epa, 2, true)}</b></td>
      <td>${mrBarHtml(it.epa, scale)}</td>
      <td>${spk}</td><td>${set}</td><td>${lib}</td><td>${blk}</td>
    </tr>`;
  }

  function mrAdvFoot(rows, label) {
    const raw = rows.map(x => x.raw);
    const epa = rows.reduce((a, x) => a + x.epa, 0);
    const cell = (stat, d) => stat ? `<span class="${mrSignedCls(stat.v)}">${fmt(stat.v, d, true)}</span><span class="mr-vn">(${stat.n})</span>` : '<span class="mr-dash">-</span>';
    return `<tr class="mr-afoot">
      <td class="left">${esc(label)}</td>
      <td class="${mrSignedCls(epa)}">${fmt(epa, 2, true)}</td>
      <td></td>
      <td>${cell(mrWeighted(raw, 5, 6), 1)}</td>
      <td>${cell(mrWeighted(raw, 7, 8), 1)}</td>
      <td>${cell(mrWeighted(raw, 9, 10), 1)}</td>
      <td>${cell(mrBlockTotal(raw), 2)}</td>
    </tr>`;
  }

  function mrBindProfileLinks(root) {
    root.querySelectorAll("[data-modal-mmr]").forEach(el => {
      const mIdx = Number(el.dataset.modalMmr), pIdx = Number(el.dataset.modalPbp ?? -1);
      if (mIdx >= 0) {
        const act = e => { e.stopPropagation(); closeMatchModal({ skipUrl: true }); openSimplePlayer(mIdx); };
        el.addEventListener("click", act);
        bindKeyActivate(el, act);
      } else if (pIdx >= 0) {
        const act = e => { e.stopPropagation(); closeMatchModal({ skipUrl: true }); openSimplePbpPlayer(pIdx); };
        el.addEventListener("click", act);
        bindKeyActivate(el, act);
      }
    });
  }

  function closeMatchModal(opts = {}) {
    state.openMatchIdx = -1;
    if (matchModalEl) closeModal(matchModalEl);
    if (!opts.skipUrl && typeof syncUrlState === "function") syncUrlState({ push: false });
  }

  function mrSetHeaderState(metaText, tsTitle, showToggle) {
    const metaEl = document.getElementById("match-modal-meta");
    const segEl = document.getElementById("match-mode-switch");
    if (metaEl) {
      metaEl.textContent = metaText;
      if (tsTitle) metaEl.title = tsTitle;
      else metaEl.removeAttribute("title");
    }
    if (segEl) {
      segEl.classList.toggle("hidden", !showToggle);
      segEl.querySelectorAll("[data-mr-mode]").forEach(btn => {
        const active = btn.dataset.mrMode === mrUi.mode;
        btn.classList.toggle("is-active", active);
        btn.setAttribute("aria-selected", active ? "true" : "false");
      });
    }
  }

  function openMatchModal(matchIdx, opts = {}) {
    const body = document.getElementById("match-modal-body");
    if (!matchModalEl || !body) return;
    if (!Number.isInteger(matchIdx) || matchIdx < 0) return;
    if (!opts.preserveUi) {
      mrUi.mode = "simple";
      mrUi.group = "team";
      mrUi.showSubs = false;
    }
    state.openMatchIdx = matchIdx;
    matchModalEl.dataset.loadingMatch = String(matchIdx);
    const m = getMatchByIdx(matchIdx);
    if (IS_SPLIT_DATA && (!m || MATCH_GRADES[String(matchIdx)] === undefined)) {
      mrSetHeaderState("", "", false);
      body.innerHTML = `<p class="muted">Loading match recap...</p>`;
      openModal(matchModalEl, closeMatchBtn);
      ensureMatchData(matchIdx).then(() => {
        if (!matchModalEl.classList.contains("hidden") && matchModalEl.dataset.loadingMatch === String(matchIdx)) {
          openMatchModal(matchIdx, { skipUrl: true, preserveUi: true });
        }
      }).catch(err => {
        if (!matchModalEl.classList.contains("hidden") && matchModalEl.dataset.loadingMatch === String(matchIdx)) {
          const msg = err && err.message ? err.message : String(err);
          body.innerHTML = `<p class="neg">Failed to load match recap (${esc(msg)}).</p><button type="button" class="btn btn-sm" id="match-modal-retry">Retry</button>`;
          const rBtn = document.getElementById("match-modal-retry");
          if (rBtn) rBtn.addEventListener("click", () => openMatchModal(matchIdx, { skipUrl: true, preserveUi: true }));
        }
      });
      if (!opts.skipUrl && typeof syncUrlState === "function") syncUrlState({ push: false });
      return;
    }
    if (!m) {
      mrSetHeaderState("", "", false);
      body.innerHTML = `<p class="muted">Match data unavailable.</p>`;
      openModal(matchModalEl, closeMatchBtn);
      return;
    }

    const [ts, mode, stage, sa, sb, wA, tA, tB, isRanked] = m;
    const winTeam = wA ? tA : tB, loseTeam = wA ? tB : tA;
    const wScore = wA ? sa : sb, lScore = wA ? sb : sa;
    const winSide = wA ? 0 : 1;
    const winLabel = teamPillLabel(winTeam, -1);
    const loseLabel = teamPillLabel(loseTeam, -1);
    const winAvg = mrAvgMmr(winTeam), loseAvg = mrAvgMmr(loseTeam);
    const isUpset = winAvg !== null && loseAvg !== null && (loseAvg - winAvg) >= MR_UPSET_MMR_GAP;
    const upsetTip = isUpset ? `Underdog win: ${loseAvg - winAvg} avg rating lower` : "";
    const metaParts = [mode, stage, mrShortDate(ts)];
    if (isRanked) metaParts.unshift("ranked");

    const heroHtml = `<div class="mr-hero">
      <div class="mr-team">
        <div class="mr-tname is-win">${esc(winLabel)}</div>
        <div class="mr-tsub">${winAvg !== null ? `${winAvg} avg` : "Win"}</div>
      </div>
      <div class="mr-score-col">
        <div class="mr-score"><span class="is-win">${wScore}</span><span class="mr-sep">-</span><span>${lScore}</span></div>
        ${isUpset ? `<div class="mr-upset" title="${esc(upsetTip)}">${MR_IC.zap}<span>Upset</span></div>` : ""}
      </div>
      <div class="mr-team is-right">
        <div class="mr-tname is-loss">${esc(loseLabel)}</div>
        <div class="mr-tsub">${loseAvg !== null ? `${loseAvg} avg` : "Loss"}</div>
      </div>
    </div>`;

    const grades = MATCH_GRADES[String(matchIdx)];
    if (!grades || !grades.length) {
      mrSetHeaderState(metaParts.join(" · "), ts, false);
      const rosterLinks = team => team.map(idx => idx < 0
        ? `<span class="muted" style="font-size:var(--text-sm);">[CPU]</span>`
        : `<button type="button" class="quick-link" data-modal-mmr="${idx}">${esc(mmrPlayers[idx].name)} <span class="muted tabnum" style="font-weight:600;">(${Math.round(mmrPlayers[idx].bt_mmr)})</span></button>`
      ).join("");
      body.innerHTML = `<div class="mr-simple">${heroHtml}
        <div class="mr-nopbp-grid">
          <div><div class="mr-lhdr is-win">${MR_IC.trophySm} ${esc(winLabel)}</div><div class="mr-nopbp-list">${rosterLinks(winTeam)}</div></div>
          <div><div class="mr-lhdr is-loss">${esc(loseLabel)}</div><div class="mr-nopbp-list">${rosterLinks(loseTeam)}</div></div>
        </div>
        <p class="mr-nopbp-note">Play-by-play player breakdown was not recorded for this match.</p>
      </div>`;
      mrBindProfileLinks(body);
      openModal(matchModalEl, closeMatchBtn);
      if (!opts.skipUrl && typeof syncUrlState === "function") syncUrlState({ push: false });
      return;
    }

    mrSetHeaderState(metaParts.join(" · "), ts, true);
    const { items } = mrParseRows(grades, winSide, winTeam, loseTeam, mode);
    const maxAbsEpa = Math.max(3.0, ...items.map(it => Math.abs(it.epa)));
    const allWin = items.filter(it => it.isWin);
    const allLoss = items.filter(it => !it.isWin);
    const coreWin = allWin.filter(it => !it.isSub).sort(mrByRole);
    const coreLoss = allLoss.filter(it => !it.isSub).sort(mrByRole);
    const subCount = items.filter(it => it.isSub).length;
    const scaleTxt = fmt(maxAbsEpa, 1);

    const footText = subCount > 0
      ? `Click any player for skills · +${subCount} fill-in${subCount === 1 ? "" : "s"} in Advanced`
      : "Click any player for skills";

    const winCpu = winTeam.filter(i => i < 0).length;
    const loseCpu = loseTeam.filter(i => i < 0).length;
    const cpuSimple = n => n > 0 ? Array.from({ length: n }, () => `<div class="mr-prow is-static"><div class="mr-pmain"><span class="mr-role-ic is-sub mr-role-cpu">—</span><div class="mr-pname"><span class="mr-pname-txt muted">[CPU]</span></div><div></div><div class="mr-pepa muted">-</div></div></div>`).join("") : "";
    const cpuAdv = n => n > 0 ? Array.from({ length: n }, () => `<tr class="mr-arow is-sub"><td class="left"><div class="mr-aname"><span class="mr-role-ic is-sub mr-role-cpu">—</span><div><span class="muted">[CPU]</span></div></div></td><td class="muted">-</td><td></td><td class="mr-dash">-</td><td class="mr-dash">-</td><td class="mr-dash">-</td><td class="mr-dash">-</td></tr>`).join("") : "";
    body.innerHTML = `
      <div class="mr-simple${mrUi.mode === "simple" ? "" : " hidden"}" id="mr-view-simple">
        ${heroHtml}
        ${mrRenderDuels(allWin, allLoss, winLabel, loseLabel)}
        <div class="mr-lineups">
          <div class="mr-lgrid">
            <div><div class="mr-lhdr is-win">${MR_IC.trophySm} ${esc(winLabel)}</div>${coreWin.map(it => mrSimpleRow(it, maxAbsEpa)).join("")}${cpuSimple(winCpu)}</div>
            <div><div class="mr-lhdr is-loss">${esc(loseLabel)}</div>${coreLoss.map(it => mrSimpleRow(it, maxAbsEpa)).join("")}${cpuSimple(loseCpu)}</div>
          </div>
        </div>
        <div class="mr-foot">
          <button type="button" class="mr-foot-link" id="mr-open-adv">${esc(footText)}</button>
        </div>
      </div>
      <div class="mr-adv${mrUi.mode === "advanced" ? " is-active" : ""}" id="mr-view-adv">
        <div class="mr-adv-bar">
          <div class="mr-adv-controls">
            <div class="mr-seg" role="tablist" aria-label="Player grouping">
              <button type="button" data-mr-group="team" class="${mrUi.group === "team" ? "is-active" : ""}">By team</button>
              <button type="button" data-mr-group="rank" class="${mrUi.group === "rank" ? "is-active" : ""}">Rank all</button>
            </div>
            ${subCount > 0 ? `<span class="mr-adv-sep"></span>
            <div class="mr-seg" role="tablist" aria-label="Roster filter">
              <button type="button" data-mr-subs="hide" class="${!mrUi.showSubs ? "is-active" : ""}">Core ${items.length - subCount}</button>
              <button type="button" data-mr-subs="show" class="${mrUi.showSubs ? "is-active" : ""}">All ${items.length}</button>
            </div>` : ""}
          </div>
          <div class="mr-adv-key">
            <span title="Regular set quality (pts/100) and count"><b>Pure</b> set</span>
            <span title="2nd-touch dump/attack (pts/100) and count"><b>2T</b> dump/attack</span>
            <span title="Kills off pure sets / total team swings"><b>assists</b> kills/swings</span>
            <span title="Touches-only pass quality (pts/100)"><b>T</b> touch</span>
            <span title="Estimated untouched balls in zone"><b>u</b> missed</span>
            <span title="Team open-net rate on defense (hover Block for details)"><b>%o</b> open net</span>
          </div>
        </div>
        <div class="mr-tbl-wrap">
          <table class="mr-tbl">
            <colgroup>
              <col style="width:22%"><col style="width:8%"><col style="width:14%">
              <col style="width:12%"><col style="width:18%"><col style="width:16%"><col style="width:10%">
            </colgroup>
            <thead><tr>
              <th class="left">Player</th>
              <th colspan="2" class="center">EPA<span class="mr-th-sub">-${scaleTxt} ← 0 → +${scaleTxt}</span></th>
              <th><span class="mr-th-in"><span style="color:var(--role-spiker);display:inline-flex;">${MR_IC.spkSm}</span>Spike</span><span class="mr-th-sub">/100</span></th>
              <th><span class="mr-th-in"><span style="color:var(--role-setter);display:inline-flex;">${MR_IC.setSm}</span>Set</span><span class="mr-th-sub">/100</span></th>
              <th><span class="mr-th-in"><span style="color:var(--role-libero-ink);display:inline-flex;">${MR_IC.libSm}</span>Pass</span><span class="mr-th-sub">/100</span></th>
              <th><span class="mr-th-in"><span style="color:var(--role-blocker);display:inline-flex;">${MR_IC.blkSm}</span>Block</span><span class="mr-th-sub">EPA</span></th>
            </tr></thead>
            <tbody id="mr-adv-tbody"></tbody>
          </table>
        </div>
      </div>`;

    const renderAdvBody = () => {
      const tb = document.getElementById("mr-adv-tbody");
      if (!tb) return;
      const list = mrUi.showSubs ? items : items.filter(it => !it.isSub);
      if (mrUi.group === "team") {
        const wRows = list.filter(it => it.isWin).sort(mrByRole);
        const lRows = list.filter(it => !it.isWin).sort(mrByRole);
        const wSum = wRows.reduce((a, x) => a + x.epa, 0);
        const lSum = lRows.reduce((a, x) => a + x.epa, 0);
        const wHasSubs = allWin.some(it => it.isSub);
        const lHasSubs = allLoss.some(it => it.isSub);
        const sideNote = (sum, n, hasS) => hasS ? `${fmt(sum, 2, true)} EPA (${mrUi.showSubs ? `all ${n}` : `core ${n}`})` : `${fmt(sum, 2, true)} EPA`;
        tb.innerHTML =
          `<tr class="mr-thead is-win"><td colspan="7" class="left">${esc(winLabel)}<span class="mr-thead-meta">${sideNote(wSum, wRows.length, wHasSubs)}</span></td></tr>` +
          wRows.map(it => mrAdvRow(it, maxAbsEpa)).join("") + cpuAdv(winCpu) + mrAdvFoot(wRows, mrUi.showSubs && wHasSubs ? "Team (all)" : "Team") +
          `<tr class="mr-thead is-loss"><td colspan="7" class="left">${esc(loseLabel)}<span class="mr-thead-meta">${sideNote(lSum, lRows.length, lHasSubs)}</span></td></tr>` +
          lRows.map(it => mrAdvRow(it, maxAbsEpa)).join("") + cpuAdv(loseCpu) + mrAdvFoot(lRows, mrUi.showSubs && lHasSubs ? "Team (all)" : "Team");
      } else {
        tb.innerHTML = [...list].sort((a, b) => b.epa - a.epa).map(it => mrAdvRow(it, maxAbsEpa)).join("");
      }
      mrBindProfileLinks(tb);
    };

    const applyMode = mName => {
      mrUi.mode = mName;
      mrSetHeaderState(metaParts.join(" · "), ts, true);
      const sEl = document.getElementById("mr-view-simple");
      const aEl = document.getElementById("mr-view-adv");
      if (sEl) sEl.classList.toggle("hidden", mName !== "simple");
      if (aEl) aEl.classList.toggle("is-active", mName === "advanced");
    };

    body.querySelectorAll(".mr-prow:not(.is-static)").forEach(row => {
      const toggle = () => row.classList.toggle("is-open");
      row.addEventListener("click", toggle);
      bindKeyActivate(row, toggle);
    });
    mrBindProfileLinks(body.querySelector("#mr-view-simple") || body);

    const openAdvBtn = document.getElementById("mr-open-adv");
    if (openAdvBtn) {
      openAdvBtn.addEventListener("click", () => {
        if (subCount > 0) {
          mrUi.showSubs = true;
          body.querySelectorAll("[data-mr-subs]").forEach(b => b.classList.toggle("is-active", b.dataset.mrSubs === "show"));
        }
        renderAdvBody();
        applyMode("advanced");
      });
    }
    body.querySelectorAll("[data-mr-group]").forEach(b => b.addEventListener("click", () => {
      mrUi.group = b.dataset.mrGroup;
      body.querySelectorAll("[data-mr-group]").forEach(x => x.classList.toggle("is-active", x === b));
      renderAdvBody();
    }));
    body.querySelectorAll("[data-mr-subs]").forEach(b => b.addEventListener("click", () => {
      mrUi.showSubs = b.dataset.mrSubs === "show";
      body.querySelectorAll("[data-mr-subs]").forEach(x => x.classList.toggle("is-active", x === b));
      renderAdvBody();
    }));

    renderAdvBody();
    openModal(matchModalEl, closeMatchBtn);
    if (!opts.skipUrl && typeof syncUrlState === "function") syncUrlState({ push: false });
  }

  const mrSegEl = document.getElementById("match-mode-switch");
  if (mrSegEl) {
    mrSegEl.querySelectorAll("[data-mr-mode]").forEach(btn => {
      btn.addEventListener("click", () => {
        const nextMode = btn.dataset.mrMode;
        mrUi.mode = nextMode;
        mrSegEl.querySelectorAll("[data-mr-mode]").forEach(b => {
          const active = b.dataset.mrMode === nextMode;
          b.classList.toggle("is-active", active);
          b.setAttribute("aria-selected", active ? "true" : "false");
        });
        const sEl = document.getElementById("mr-view-simple");
        const aEl = document.getElementById("mr-view-adv");
        if (sEl) sEl.classList.toggle("hidden", nextMode !== "simple");
        if (aEl) aEl.classList.toggle("is-active", nextMode === "advanced");
      });
    });
  }

  if (closeMatchBtn) closeMatchBtn.addEventListener("click", () => closeMatchModal());
  if (matchModalEl) matchModalEl.addEventListener("click", e => { if (e.target === matchModalEl) closeMatchModal(); });
  if (matchCopyBtn) {
    matchCopyBtn.addEventListener("click", () => {
      if (typeof syncUrlState === "function") syncUrlState({ push: false });
      const u = new URL(window.location.href);
      if (state.openMatchIdx >= 0) u.searchParams.set("match", String(state.openMatchIdx));
      copyText(u.toString(), matchCopyBtn, matchCopyBtn.querySelector("span"), "Copied");
    });
  }
  document.addEventListener("keydown", e => {
    if (e.key === "Escape" && matchModalEl && !matchModalEl.classList.contains("hidden")) closeMatchModal();
  });
