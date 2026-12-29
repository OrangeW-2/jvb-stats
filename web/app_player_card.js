  // STATLOCKER-INSPIRED GAME-STYLED PLAYER CARD MODULE

  const PC_PAGE_SIZE = 8;
  const PC_IMPACT_SCALE = 3.5;
  const PC_BLK_EPA_SCALE = 1.5;
  const PC_SR_EFF_SCALE = 4.0;
  const PC_DIG_EFF_SCALE = 4.5;
  const PC_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const _matchGradeErr = new Map();
  const _pcMmrDups = dupNameSet(mmrPlayers);
  const _pcPbpDups = dupNameSet(players);

  function pcFmtDate(ts) {
    if (!ts || ts.length < 10) return "";
    const m = Number(ts.slice(5, 7)), d = Number(ts.slice(8, 10));
    return (m >= 1 && m <= 12 && d >= 1 && d <= 31) ? `${PC_MONTHS[m - 1]} ${d}` : ts.slice(5, 10);
  }

  function pcPtsPerGame(pbp) {
    if (!pbp || !pbp.box_r || pbp.box_m < 3 || !pbp.pbp_s || !pbp.rallies) return null;
    const rpg = pbp.rallies / pbp.pbp_s;
    const val = (pbp.box_r.pts * rpg) / 100;
    return Number.isFinite(val) ? val : null;
  }

  function pcRoleSummaryLabel(sp, st, lb) {
    const out = [];
    if (lb && lb.is_primary) out.push("Libero");
    if (st && st.is_primary) out.push("Setter");
    if (sp && sp.is_primary) out.push("Spiker");
    if (!out.length) {
      const qual = [lb && lb.qualified ? ["Libero", lb.fc_share] : null, st && st.qualified ? ["Setter", st.set_share] : null, sp && sp.qualified ? ["Spiker", sp.att_share] : null].filter(Boolean);
      qual.sort((a, b) => b[1] - a[1]);
      qual.slice(0, 2).forEach(x => out.push(x[0]));
    }
    return out.slice(0, 2).join(" / ");
  }

  function pcFormDotsHtml(pl) {
    if (!pl || !pl.timeline || !pl.timeline.length) return "";
    const last10 = pl.timeline.slice(-10);
    const netDelta = Math.round(last10.reduce((s, g) => s + g.delta, 0));
    const dots = last10.map(g => `<span class="pc-fdot ${g.won ? "is-w" : "is-l"}" title="${esc(`${g.won ? "Win" : "Loss"} ${g.setsStr} (${Math.round(g.delta) >= 0 ? "+" : ""}${Math.round(g.delta)})`)}">${g.won ? "W" : "L"}</span>`).join("");
    return `<div class="pc-form-row"><span class="pc-form-lbl">Last ${last10.length}</span><div class="pc-form-dots">${dots}</div><span class="pc-form-delta tabnum ${netDelta >= 0 ? "pos" : "neg"}">${netDelta >= 0 ? "+" : ""}${netDelta}</span></div>`;
  }

  function pcDivBarRowHtml(lbl, val, scale, fillColor, tip, fmtVal) {
    const has = val !== null && val !== undefined && Number.isFinite(val);
    const pct = has ? Math.min(48, (Math.abs(val) / scale) * 48) : 0;
    const left = has ? (val >= 0 ? 50 : 50 - pct) : 50;
    const barClr = has ? (val >= 0 ? fillColor : "var(--neg)") : "transparent";
    const valTxt = has ? fmtVal(val) : "-";
    const valCls = has ? (val > 0.005 ? "pos" : (val < -0.005 ? "neg" : "muted")) : "muted";
    return `<div class="pc-vrow"${tip ? ` title="${esc(tip)}"` : ""}>
      <span class="pc-vrow-lbl">${esc(lbl)}</span>
      <div class="pc-div-track"><div class="pc-div-zero"></div>${has ? `<div class="pc-div-fill" style="left:${left.toFixed(1)}%;width:${pct.toFixed(1)}%;background:${barClr};"></div>` : ""}</div>
      <span class="pc-vrow-val tabnum ${valCls}">${esc(valTxt)}</span>
    </div>`;
  }

  function pcPctBarRowHtml(lbl, valTxt, pct, fillColor, valColor, tip) {
    const has = pct !== null && Number.isFinite(pct);
    const w = has ? Math.max(4, Math.min(100, Math.round(pct))) : 0;
    return `<div class="pc-vrow"${tip ? ` title="${esc(tip)}"` : ""}>
      <span class="pc-vrow-lbl">${esc(lbl)}</span>
      <div class="pc-pct-track">${has ? `<div class="pc-pct-fill" style="width:${w}%;background:${fillColor};"></div>` : ""}<div class="pc-pct-avg"></div></div>
      <span class="pc-vrow-val tabnum" style="${valColor ? `color:${valColor};` : ""}">${esc(valTxt)}</span>
    </div>`;
  }

  function populateSimplePlayerSelect() {
    const sel = document.getElementById("s-player-select");
    if (!sel) return;
    if (!sel.options.length) {
      const frag = document.createDocumentFragment();
      [...mmrPlayers].sort((a, b) => b.gp - a.gp || b.bt_mmr - a.bt_mmr)
        .forEach(p => frag.appendChild(new Option(`${p.name} (${p.gp}g · ${Math.round(p.bt_mmr)} mmr)`, p.idx)));
      sel.appendChild(frag);
    }
    let tmp = sel.querySelector('option[value="-1"]');
    if (state.simplePbpOnlyIdx >= 0 && players[state.simplePbpOnlyIdx]) {
      const pbp = players[state.simplePbpOnlyIdx];
      if (!tmp) {
        tmp = new Option(`${pbp.name} (PBP only)`, "-1");
        tmp.hidden = true;
        sel.add(tmp, sel.options[0] || null);
      } else {
        tmp.textContent = `${pbp.name} (PBP only)`;
      }
      sel.value = "-1";
    } else {
      if (tmp) tmp.remove();
      sel.value = String(state.profileIdx);
    }
  }

  const OFFICIAL_RANK_TIERS = [
    { name: "Novice", slug: "novice" },
    { name: "Rookie", slug: "rookie" },
    { name: "Amateur", slug: "amateur" },
    { name: "Semi-Pro", slug: "semi-pro" },
    { name: "Pro", slug: "pro" },
    { name: "All-Star", slug: "all-star" }
  ];

  function decodeOfficialRank(rk) {
    if (rk === null || rk === undefined || rk < 0) return null;
    if (rk >= 18) {
      return { rk: 18, tier: 6, name: "National", slug: "national", div: "", label: "National" };
    }
    const tierIdx = Math.floor(rk / 3);
    const tier = OFFICIAL_RANK_TIERS[tierIdx] || OFFICIAL_RANK_TIERS[0];
    const div = String(3 - (rk % 3));
    return { rk, tier: tierIdx, name: tier.name, slug: tier.slug, div, label: `${tier.name} ${div}` };
  }

  function pcRankEmblemImg(rankInfo, size = 44) {
    return `<img class="pc-rank-badge" src="ranks/${esc(rankInfo.slug)}.svg" alt="${esc(rankInfo.name)}" width="${size}" height="${size}" decoding="async">`;
  }

  const PC_ROLE_CODE_TO_KEY = { set: "setter", spk: "spiker", lib: "libero" };

  function getMatchPerfFor(pl, matchIdx) {
    let epa, rallies, spkN, setN, libN, roleCode = null;
    const cached = pl._perf && pl._perf.get(matchIdx);
    if (cached) {
      [epa, rallies, spkN, setN, libN, roleCode] = cached;
    } else {
      const rows = MATCH_GRADES[String(matchIdx)];
      if (!rows || !rows.length) return null;
      const meIdx = rows.findIndex(r => r[1] === pl.idx);
      if (meIdx < 0) return null;
      const me = rows[meIdx];
      epa = me[4]; rallies = me[3]; spkN = me[6]; setN = me[8]; libN = me[10];
      const m = getMatchByIdx(matchIdx);
      if (m && typeof mrAssignMatchRoles === "function") {
        roleCode = mrAssignMatchRoles(
          rows, m[5] ? 0 : 1, m[5] ? m[6] : m[7], m[5] ? m[7] : m[6], m[1]
        )[meIdx] || null;
      }
    }
    let roleKey = (roleCode && PC_ROLE_CODE_TO_KEY[roleCode]) || null;
    if (!roleKey) {
      if (setN >= 4 && setN >= spkN) roleKey = "setter";
      else if (spkN >= 3 && spkN >= libN * 0.55) roleKey = "spiker";
      else if (libN >= 3) roleKey = "libero";
    }
    return { epa, rallies, spkN, setN, libN, roleKey };
  }

  function renderMatchStandoutsHtml(matchIdx) {
    const rows = MATCH_GRADES[String(matchIdx)];
    if (!rows || !rows.length) return "";
    const humans = rows.filter(r => r[1] >= 0);
    const pool = humans.length ? humans : rows;
    const topImpact = [...pool].sort((a, b) => b[4] - a[4])[0];
    const bestSpk = [...pool].filter(r => r[5] !== null).sort((a, b) => b[5] - a[5])[0];
    const bestSet = [...pool].filter(r => r[7] !== null).sort((a, b) => b[7] - a[7])[0];
    const bestLib = [...pool].filter(r => r[9] !== null).sort((a, b) => b[9] - a[9])[0];
    const pick = [
      topImpact ? { lbl: "Match standout", r: topImpact, txt: `${topImpact[4] >= 0 ? "+" : ""}${fmt(topImpact[4], 1)} epa` } : null,
      bestSpk ? { lbl: "Top spiker", r: bestSpk, txt: `${bestSpk[6]} swings` } : null,
      bestSet ? { lbl: "Top setter", r: bestSet, txt: `${bestSet[8]} sets` } : null,
      bestLib ? { lbl: "Top libero", r: bestLib, txt: `${bestLib[10]} passes` } : null
    ].filter(Boolean);
    if (!pick.length) return "";
    return `<div class="s-standout-grid">${pick.map(x => {
      const nm = safeName(x.r[0], "");
      return `<div><span class="muted">${esc(x.lbl)}:</span> ${x.r[1] >= 0
        ? `<button type="button" class="quick-link" data-open-mmr="${x.r[1]}">${esc(nm)}</button>`
        : `<b>${esc(nm)}</b>`} <span class="muted">(${esc(x.txt)})</span></div>`;
    }).join("")}</div>`;
  }

  function pcRadarSvg(pl, pbp, skills) {
    const skMap = new Map(skills.map(s => [s.key, s]));
    let axes;
    if (skills.length > 0) {
      axes = ROLE_ORDER.map(k => {
        const s = skMap.get(k);
        return { lbl: ROLE_CFG[k].label.toLowerCase(), pct: s ? s.pct : 12, has: !!s, color: ROLE_CFG[k].color };
      });
    } else if (pbp && pbp.box_r && pbp.box_m >= 3) {
      const br = pbp.box_r;
      axes = [
        { lbl: "scoring", pct: sPct(br.pts, sBoxPtsVals), has: true, color: "var(--role-spiker)" },
        { lbl: "setting", pct: sPct(br.set, sBoxSetVals), has: true, color: "var(--role-setter)" },
        { lbl: "defense", pct: sPct(br.dig, sBoxDigVals), has: true, color: "var(--role-libero)" },
        { lbl: "blocking", pct: sPct(br.blk, sBoxBlkVals), has: true, color: "var(--role-blocker)" },
        { lbl: "win rate", pct: Math.min(99, Math.max(5, Math.round(pl ? pl.win_pct : 50))), has: !!pl, color: "var(--role-server)" }
      ];
    } else if (pl) {
      axes = [
        { lbl: "rating", pct: sPct(pl.bt_mmr, sMmrVals), has: true, color: "var(--accent)" },
        { lbl: "win rate", pct: Math.min(99, Math.max(5, Math.round(pl.win_pct))), has: true, color: "var(--role-libero)" },
        { lbl: "peak elo", pct: sPct(pl.peak_elo, sMmrVals), has: true, color: "var(--brand-yellow)" },
        { lbl: "streak", pct: Math.min(99, Math.max(10, pl.longest_win * 10)), has: true, color: "var(--role-spiker)" }
      ];
    } else {
      axes = ROLE_ORDER.map(k => ({ lbl: ROLE_CFG[k].label.toLowerCase(), pct: 12, has: false, color: ROLE_CFG[k].color }));
    }

    const W = 280, H = 206, cx = 140, cy = 106, R = 70, n = axes.length;
    const pt = (i, frac) => {
      const a = -Math.PI / 2 + (2 * Math.PI * i) / n;
      return [cx + R * frac * Math.cos(a), cy + R * frac * Math.sin(a)];
    };
    const rings = [0.25, 0.5, 0.75, 1.0].map(f => {
      const isAvg = f === 0.5;
      return `<polygon points="${axes.map((_, i) => pt(i, f).map(v => v.toFixed(1)).join(",")).join(" ")}" fill="none" stroke="${isAvg ? "var(--ink-muted)" : "var(--line)"}" stroke-width="${isAvg ? "1.2" : "1"}" stroke-opacity="${isAvg ? "0.65" : "0.75"}"${isAvg ? ' stroke-dasharray="3 3"' : ""}/>`;
    }).join("");
    const spokes = axes.map((_, i) => {
      const [x, y] = pt(i, 1);
      return `<line x1="${cx}" y1="${cy}" x2="${x.toFixed(1)}" y2="${y.toFixed(1)}" stroke="var(--line)" stroke-width="1" stroke-opacity="0.75"/>`;
    }).join("");
    const polyPts = axes.map((ax, i) => pt(i, Math.max(0.12, ax.pct / 100)).map(v => v.toFixed(1)).join(",")).join(" ");
    const dots = axes.map((ax, i) => {
      const [x, y] = pt(i, Math.max(0.12, ax.pct / 100));
      return ax.has ? `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="4.2" fill="${ax.color}" stroke="var(--surface-subtle)" stroke-width="1.5"><title>${esc(ax.lbl)}: ${sOrd(ax.pct)} pct</title></circle>` : "";
    }).join("");
    const labels = axes.map((ax, i) => {
      const a = -Math.PI / 2 + (2 * Math.PI * i) / n;
      const anchor = Math.abs(Math.cos(a)) < 0.2 ? "middle" : (Math.cos(a) > 0 ? "start" : "end");
      const scoreTxt = ax.has ? ` <tspan fill="${ax.color}">${Math.round(ax.pct)}</tspan>` : "";
      return `<text x="${(cx + (R + 20) * Math.cos(a)).toFixed(1)}" y="${(cy + (R + 17) * Math.sin(a) + 4).toFixed(1)}" text-anchor="${anchor}" fill="${ax.has ? "var(--ink)" : "var(--ink-muted)"}" font-family="Fredoka,sans-serif" font-size="11" font-weight="700">${esc(ax.lbl)}${scoreTxt}</text>`;
    }).join("");

    return `<svg viewBox="0 0 ${W} ${H}" class="pc-radar-svg" role="img" aria-label="Role percentile radar">
      ${rings}${spokes}
      <polygon points="${polyPts}" fill="var(--role-libero)" fill-opacity="0.22" stroke="var(--role-libero)" stroke-width="2.2" stroke-linejoin="round"/>
      ${dots}${labels}
    </svg>`;
  }

  function pcPaginationHtml(page, totalPages) {
    if (totalPages <= 1) return "";
    const nums = [];
    const add = n => { if (!nums.includes(n)) nums.push(n); };
    add(1);
    for (let i = Math.max(1, page - 1); i <= Math.min(totalPages, page + 1); i++) add(i);
    if (page <= 2 && totalPages >= 4) add(3);
    add(totalPages);
    nums.sort((a, b) => a - b);
    let btns = `<button type="button" class="pc-pg-btn" data-pc-page="${page - 1}" ${page <= 1 ? "disabled" : ""}>« prev</button>`;
    let prev = 0;
    nums.forEach(n => {
      if (prev && n - prev > 1) btns += `<span class="pc-pg-dots">…</span>`;
      btns += `<button type="button" class="pc-pg-btn ${n === page ? "is-active" : ""}" data-pc-page="${n}"${n === page ? ' aria-current="page"' : ""}>${n}</button>`;
      prev = n;
    });
    btns += `<button type="button" class="pc-pg-btn" data-pc-page="${page + 1}" ${page >= totalPages ? "disabled" : ""}>next »</button>`;
    return `<nav class="pc-pager" aria-label="Match pages">${btns}</nav>`;
  }

  function pcSkillBarsHtml(skills, partialPbp, pl, pbp, isPbpOnly = false) {
    if (!skills.length) return "";
    const showTrend = typeof t14RoleStripHtml === "function" && (isPbpOnly ? _pbpHistLoaded || !IS_SPLIT_DATA : (!IS_SPLIT_DATA || (pl && pl.timeline !== null)));
    return skills.map(s => {
      const trendHtml = showTrend ? t14RoleStripHtml(s.key, pl, pbp, isPbpOnly) : "";
      if (partialPbp) {
        return `<div class="s-skill-item" title="${esc(s.tip)}">
          <div class="s-skill-top"><span class="s-skill-lbl" style="color:${s.ink};">${esc(s.label.toLowerCase())}</span><span class="s-skill-meta">${esc(s.primaryStat)} · <b style="color:var(--ink);">Partial PBP (${pbp.pbp_s} of ${pl.gp} games)</b></span></div>
          <div class="muted">${esc(s.detail)}</div>
          ${trendHtml}
        </div>`;
      }
      const rkTxt = s.qualified && s.rk ? `<b style="color:${s.rk <= 3 ? s.ink : "var(--ink)"};">#${s.rk} of ${s.poolN}</b>` : `<b style="color:var(--ink);">Small sample</b>`;
      return `<div class="s-skill-item" title="${esc(s.tip)}">
        <div class="s-skill-top"><span class="s-skill-lbl" style="color:${s.ink};">${esc(s.label.toLowerCase())} · ${esc(s.primaryStat)}</span><span class="s-skill-meta">${rkTxt} (${sOrd(s.pct)} pct)</span></div>
        <div class="s-bar-track"><div class="s-bar-fill" style="width:${s.pct}%;background:${s.color};"></div></div>
        <div class="muted">${esc(s.detail)}</div>
        ${trendHtml}
      </div>`;
    }).join("");
  }

  const _spkTrueHitRef = sortedNums(roleSpikers.filter(r => r.qualified && r.true_hit !== null).map(r => r.true_hit));
  const _setAstRef = sortedNums(roleSetters.filter(r => r.qualified && r.box_ast_pct !== null).map(r => r.box_ast_pct));
  const _setAttRef = sortedNums(roleSetters.filter(r => r.qualified && r.att_pct !== null).map(r => r.att_pct));

  function pcRoleCardsHtml(sp, st, lb, pl = null, pbp = null, isPbpOnly = false) {
    const cards = [];
    const chip = rk => typeof t14ChipHtml === "function" ? t14ChipHtml(rk, pl, pbp, isPbpOnly) : "";
    if (sp && sp.att > 0) {
      const kill = Math.max(0, sp.kill_pct ?? 0);
      const err = Math.max(0, sp.err_pct ?? 0);
      const live = Math.max(0, 100 - kill - err);
      const thPct = sp.true_hit !== null ? sPct(sp.true_hit, _spkTrueHitRef) : null;
      cards.push(`<div class="pc-rcard">
        <div class="pc-rcard-title" style="color:var(--role-spiker);">${roleBadgeHtml("spiker", ROLE_CFG.spiker, "role-badge-xs")}offense${chip("spiker")}</div>
        <div class="pc-stack-bar" title="${esc(`${fmt(kill, 1)}% kill · ${fmt(live, 1)}% live · ${fmt(err, 1)}% error`)}">
          <div style="width:${kill.toFixed(1)}%;background:var(--role-spiker);border-radius:99px 0 0 99px;"></div>
          <div style="width:${live.toFixed(1)}%;background:var(--line);"></div>
          <div style="width:${err.toFixed(1)}%;background:var(--neg);border-radius:0 99px 99px 0;"></div>
        </div>
        <div class="pc-stack-leg tabnum"><span><b style="color:var(--role-spiker);">${Math.round(kill)}%</b> kill</span><span>${Math.round(live)}% live</span><span><b style="color:var(--neg);">${Math.round(err)}%</b> err</span></div>
        ${pcPctBarRowHtml("Kill − Err", sp.true_hit !== null ? fmtPct(sp.true_hit, 1, true) : "-", thPct, "var(--role-spiker)", "var(--role-spiker)", "Kills minus errors per swing")}
        ${pcDivBarRowHtml("Block EPA", sp.blk_epa, PC_BLK_EPA_SCALE, "var(--role-blocker)", "Blocking impact per 100 rallies", v => fmt(v, 2, true))}
      </div>`);
    }
    if (st && st.act > 0) {
      const astPct = st.box_ast_pct !== null ? sPct(st.box_ast_pct, _setAstRef) : null;
      const attPct = st.att_pct !== null ? sPct(st.att_pct, _setAttRef) : null;
      const dumpShare = Math.max(0, Math.min(100, (100 * (st.dumps || 0)) / st.act));
      const pureShare = 100 - dumpShare;
      const dumpMeta = st.dump_win_pct !== null && st.dump_win_pct !== undefined
        ? `${st.dumps} att · ${fmt(st.dump_win_pct, 0)}% win`
        : `${st.dumps} att`;
      cards.push(`<div class="pc-rcard">
        <div class="pc-rcard-title" style="color:var(--role-setter);">${roleBadgeHtml("setter", ROLE_CFG.setter, "role-badge-xs")}setting${chip("setter")}</div>
        ${pcPctBarRowHtml("Assist / set", st.box_ast_pct !== null ? `${fmt(st.box_ast_pct, 1)}%` : "-", astPct, "var(--role-setter)", "var(--role-setter)", st.box_sets ? `${st.box_ast}/${st.box_sets} box-score assists` : "Assist conversion per set")}
        ${pcPctBarRowHtml("Clean sets", st.att_pct !== null ? `${fmt(st.att_pct, 1)}%` : "-", attPct, "var(--role-setter)", "", "Sets that lead to a clean swing or 2nd-touch attack")}
        <div class="pc-stack-bar" title="${esc(`${fmt(pureShare, 0)}% pure sets · ${fmt(dumpShare, 0)}% 2T (${dumpMeta})`)}">
          <div style="width:${pureShare.toFixed(1)}%;background:var(--role-setter);border-radius:99px 0 0 99px;"></div>
          <div style="width:${dumpShare.toFixed(1)}%;background:var(--brand-yellow);border-radius:0 99px 99px 0;"></div>
        </div>
        <div class="pc-stack-leg tabnum"><span><b style="color:var(--role-setter);">${Math.round(pureShare)}%</b> pure sets</span><span><b style="color:var(--brand-yellow);">${Math.round(dumpShare)}%</b> 2T · ${esc(dumpMeta)}</span></div>
      </div>`);
    }
    if (lb && lb.fc_n > 0) {
      cards.push(`<div class="pc-rcard">
        <div class="pc-rcard-title" style="color:var(--role-libero-ink);">${roleBadgeHtml("libero", ROLE_CFG.libero, "role-badge-xs")}libero${chip("libero")}</div>
        ${pcDivBarRowHtml("Receives", lb.sr_eff, PC_SR_EFF_SCALE, "var(--role-libero)", "Serve receiving vs average defender (0.0 = average)", v => fmt(v, 2, true))}
        ${pcDivBarRowHtml("Digs", lb.dig_eff, PC_DIG_EFF_SCALE, "var(--role-libero)", "Digging attacks and tips vs average defender (0.0 = average)", v => fmt(v, 2, true))}
      </div>`);
    }
    return cards.length ? `<div class="pc-rcards">${cards.join("")}</div>` : "";
  }

  function syncPcSubtabsUi() {
    if (state.pcTab !== "matches" && state.pcTab !== "roles" && state.pcTab !== "duos") state.pcTab = "matches";
    document.querySelectorAll("#pc-subtabs [data-pc-tab]").forEach(btn => {
      const on = btn.dataset.pcTab === state.pcTab;
      btn.classList.toggle("is-active", on);
      btn.setAttribute("aria-selected", String(on));
    });
  }

  function bindPcRadarJump(root) {
    root.querySelectorAll("[data-pc-jump]").forEach(el => {
      const jump = () => { state.pcTab = el.dataset.pcJump; renderSimplePlayer(); if (typeof syncUrlState === "function") syncUrlState({ push: false }); };
      el.addEventListener("click", jump);
      bindKeyActivate(el, jump);
    });
  }

  function pcBannerLeftHtml(pl, pbp, isPbpOnly, headerActionsHtml) {
    if (isPbpOnly) {
      const key = pKey(pbp.name, pbp.id);
      const badges = getTop3RoleBadges(key);
      const vpmRank = pbp.qualified ? (defRankMap.get(pbp.name + pbp.id) || 0) : 0;
      const sp = ROLE_STORE.spiker.byKey.get(key), st = ROLE_STORE.setter.byKey.get(key), lb = ROLE_STORE.libero.byKey.get(key);
      const roleLbl = pcRoleSummaryLabel(sp, st, lb);
      const ptsG = pcPtsPerGame(pbp);
      return `<div class="pc-banner-left">
        <div class="pc-identity">
          <div class="pc-banner-top-row">
            <div class="pc-name-row"><h2 class="pc-name">${esc(pbp.name)}</h2>${supporterPillHtml(isSupporterRow(pbp))}${dupTagHtml(_pcPbpDups, pbp)}${roleTagsHtml(badges)}</div>
            ${headerActionsHtml || ""}
          </div>
          <div class="pc-tier-sub tabnum">${vpmRank ? `#${vpmRank} vpm · ` : ""}${pbp.rallies.toLocaleString()} rallies${roleLbl ? ` · ${esc(roleLbl)}` : ""}</div>
        </div>
        <div class="pc-banner-kpis">
          <div class="pc-bkpi"><b class="tabnum ${pbp.vpm >= 0 ? "pos" : "neg"}">${esc(fmt(pbp.vpm, 1, true))}</b><span>impact</span></div>
          <div class="pc-bkpi"><b class="tabnum"><span class="${pbp.o_vpm >= 0 ? "pos" : "neg"}">${fmt(pbp.o_vpm, 1, true)}</span> / <span class="${pbp.d_vpm >= 0 ? "pos" : "neg"}">${fmt(pbp.d_vpm, 1, true)}</span></b><span>off / def</span></div>
          <div class="pc-bkpi"><b class="tabnum">${ptsG !== null ? fmt(ptsG, 1) : "-"}</b><span>pts / game</span></div>
          <div class="pc-bkpi"><b class="tabnum">${pbp.pbp_s || 1}</b><span>sessions</span></div>
        </div>
      </div>`;
    }
    const key = pKey(pl.name, pl.id);
    const partialPbp = isPartialPbp(pl, pbp);
    const badges = partialPbp ? [] : getTop3RoleBadges(key);
    const rankInfo = decodeOfficialRank(pl.official_rk);
    const tlReady = pl.timeline !== null;
    const rankedCount = tlReady ? pl.timeline.filter(g => g.ranked).length : 0;
    const sp = ROLE_STORE.spiker.byKey.get(key) || ROLE_STORE.spiker.byMmr.get(pl.idx);
    const st = ROLE_STORE.setter.byKey.get(key) || ROLE_STORE.setter.byMmr.get(pl.idx);
    const lb = ROLE_STORE.libero.byKey.get(key) || ROLE_STORE.libero.byMmr.get(pl.idx);
    const roleLbl = pcRoleSummaryLabel(sp, st, lb);
    const ptsG = pcPtsPerGame(pbp);
    const vpmRank = pbp && pbp.qualified ? (defRankMap.get(pbp.name + pbp.id) || 0) : 0;
    const isScoped = !headerActionsHtml && (state.pcOvScope !== "all" || state.pcModeFilter !== "all");
    let scopedGames = tlReady ? pl.timeline : [];
    if (tlReady && !headerActionsHtml && state.pcModeFilter !== "all") scopedGames = scopedGames.filter(g => g.mode === state.pcModeFilter);
    if (tlReady && !headerActionsHtml && state.pcOvScope === "ranked") scopedGames = scopedGames.filter(g => g.ranked);
    if (tlReady && !headerActionsHtml && state.pcOvScope === "recent") scopedGames = scopedGames.slice(-20);
    const kpiW = tlReady && isScoped ? scopedGames.filter(g => g.won).length : pl.w;
    const kpiL = tlReady && isScoped ? (scopedGames.length - kpiW) : pl.l;
    const kpiGp = tlReady && isScoped ? scopedGames.length : pl.gp;
    const kpiPct = kpiGp ? (100 * kpiW / kpiGp) : 0;
    const gamesSub = rankedCount ? `${rankedCount} ranked` : "matches";
    const metaParts = [rankInfo ? esc(rankInfo.label) : "", `<span class="pc-banner-mmr tabnum">${Math.round(pl.bt_mmr).toLocaleString()}</span>`, `#${pl.rank} overall`];
    if (roleLbl) metaParts.push(esc(roleLbl));
    return `<div class="pc-banner-left">
      <div class="pc-identity">
        <div class="pc-banner-id">
          ${rankInfo ? pcRankEmblemImg(rankInfo, 40) : ""}
          <div style="min-width:0;flex:1;">
            <div class="pc-banner-top-row">
              <div class="pc-name-row"><h2 class="pc-name">${esc(pl.name)}</h2>${supporterPillHtml(isSupporterRow(pl) || isSupporterRow(pbp))}${dupTagHtml(_pcMmrDups, pl)}${roleTagsHtml(badges)}</div>
              ${headerActionsHtml || ""}
            </div>
            <div class="pc-tier-sub tabnum">${metaParts.filter(Boolean).join(" · ")}</div>
          </div>
        </div>
      </div>
      ${tlReady ? pcFormDotsHtml(pl) : ""}
      <div class="pc-banner-kpis">
        <div class="pc-bkpi"><b class="tabnum ${kpiPct >= 50 ? "pos" : "neg"}">${kpiPct.toFixed(1)}%</b><span class="tabnum">${kpiW}W - ${kpiL}L</span></div>
        ${pbp && pbp.qualified
          ? `<div class="pc-bkpi"><b class="tabnum ${pbp.vpm >= 0 ? "pos" : "neg"}">${fmt(pbp.vpm, 1, true)}</b><span class="tabnum">impact${vpmRank ? ` (#${vpmRank})` : ""}</span></div>`
          : `<div class="pc-bkpi"><b class="tabnum">${Math.round(pl.bt_mmr).toLocaleString()}</b><span>rating</span></div>`}
        <div class="pc-bkpi"><b class="tabnum">${ptsG !== null ? fmt(ptsG, 1) : "-"}</b><span>pts / game</span></div>
        <div class="pc-bkpi"><b class="tabnum">${kpiGp}</b><span class="tabnum">${isScoped ? `of ${pl.gp}` : gamesSub}</span></div>
      </div>
    </div>`;
  }

  function renderSimplePbpPlayer(pbp) {
    const key = pKey(pbp.name, pbp.id);
    const skills = getSimpleSkillsByKey(key, -1);
    syncPcSubtabsUi();

    const sp = ROLE_STORE.spiker.byKey.get(key), st = ROLE_STORE.setter.byKey.get(key), lb = ROLE_STORE.libero.byKey.get(key);
    const filtEl = document.getElementById("pc-filters");
    if (filtEl) { filtEl.classList.add("hidden"); filtEl.innerHTML = ""; }

    const heroEl = document.getElementById("pc-hero");
    heroEl.classList.toggle("is-supporter", isSupporterRow(pbp));
    heroEl.innerHTML = `${VB_WATERMARK_SVG}${pcBannerLeftHtml(null, pbp, true, "")}<div id="pc-banner-chart" class="pc-chart-card"></div>`;

    if (typeof renderPlayerPinAndMovement === "function") renderPlayerPinAndMovement(null, pbp, true);
    const bodyEl = document.getElementById("pc-body");
    const roleHtml = pcSkillBarsHtml(skills, false, null, pbp, true);
    if (IS_SPLIT_DATA && !_pbpHistLoaded && typeof ensurePbpHistory === "function") {
      ensurePbpHistory().then(() => {
        if (state.viewMode === "simple" && state.simpleTab === "player" && state.simplePbpOnlyIdx === pbp.idx) renderSimplePbpPlayer(pbp);
      }).catch(() => {});
    }

    if (state.pcTab === "matches") {
      bodyEl.innerHTML = `${pcUploadNudgeHtml(null, pbp)}<div class="pc-split">
        <div class="panel pc-matches-panel">
          <div class="between"><h3>match history</h3><span class="muted tabnum">${pbp.pbp_s || 1} sessions</span></div>
          <div class="band"><p class="prose">Match-level MMR history is not recorded for <b>${esc(pbp.name)}</b> yet. Showing recorded court telemetry (${pbp.rallies.toLocaleString()} rallies).</p></div>
          <div class="s-skill-list" style="margin-top:4px;">${roleHtml || `<p class="muted">No role-qualified telemetry logged yet.</p>`}</div>
        </div>
        <aside class="panel pc-side">
          <h3>overview</h3>
          <div class="pc-radar-box is-clickable" role="button" tabindex="0" title="Open full role breakdown" data-pc-jump="roles">${pcRadarSvg(null, pbp, skills)}</div>
          ${pcRoleCardsHtml(sp, st, lb, null, pbp, true)}
        </aside>
      </div>`;
      bindPcRadarJump(bodyEl);
    } else if (state.pcTab === "roles") {
      bodyEl.innerHTML = `<div class="grid-2">
        <div class="panel"><h3>what they're best at</h3><p class="muted prose">${esc(pbp.name)} has ${pbp.rallies.toLocaleString()} play-by-play rallies tracked (${fmt(pbp.vpm, 1, true)} VPM, ${fmt(pbp.v_eff, 1, true)} V-Eff).</p><div class="s-skill-list">${roleHtml || `<p class="muted">No role-specific breakdowns recorded yet.</p>`}</div></div>
        <div class="panel"><h3>role shape radar</h3><p class="muted">Percentile balance across all five volleyball roles (relative to qualified players).</p><div class="pc-radar-box" style="margin-top:6px;">${pcRadarSvg(null, pbp, skills)}</div></div>
      </div>`;
    } else {
      bodyEl.innerHTML = `<div class="panel"><h3>teammates &amp; opponents</h3><p class="muted prose">Teammate and opponent win-loss records require recorded online match logs, which are not yet on file for ${esc(pbp.name)}.</p></div>`;
    }

    const upEl = document.getElementById("s-player-upsell");
    upEl.innerHTML = upsellHtml(`Want ${pbp.name}'s scatter plot position, formula sandbox, and raw play-by-play breakdowns?`, "switch to advanced", "scatter");
    bindUpsellButtons(upEl);
    if (typeof updateDocumentTitle === "function") updateDocumentTitle();
  }

  function pcUploadNudgeHtml(pl, pbp) {
    let msg = "";
    if (!pl && pbp && !pbp.qualified) {
      msg = `Only ${pbp.rallies.toLocaleString()} rallies tracked. Upload your volleyball folder to add your last ~75 matches for everyone in those lobbies.`;
    } else if (pl && pl.gp <= 3) {
      msg = `Only ${pl.gp} game${pl.gp === 1 ? "" : "s"} recorded. One upload adds your last ~75 matches for everyone in those lobbies.`;
    } else if (pl && (!pbp || !pbp.qualified)) {
      msg = `Limited play-by-play data on file. Upload your volleyball folder to add contact stats for everyone in your lobbies.`;
    } else if (pl && isPartialPbp(pl, pbp)) {
      msg = `Only part of ${esc(pl.name)}'s games have play-by-play data. Uploading your volleyball folder helps fill the gaps.`;
    }
    return msg ? `<div class="pc-upload-nudge"><span>${msg}</span><button type="button" class="btn btn-sm btn-primary" data-open-upload>upload data</button></div>` : "";
  }

  function renderSimplePlayer() {
    populateSimplePlayerSelect();
    if (state.simplePbpOnlyIdx >= 0 && players[state.simplePbpOnlyIdx]) {
      renderSimplePbpPlayer(players[state.simplePbpOnlyIdx]);
      return;
    }
    const pl = mmrPlayers[state.profileIdx];
    if (!pl) return;
    const pbp = pbpByMmrIdx.get(pl.idx) || null;
    const key = pKey(pl.name, pl.id);
    const skills = getSimpleSkills(pl.idx);
    const partialPbp = isPartialPbp(pl, pbp);
    const badges = partialPbp ? [] : getTop3RoleBadges(key);
    const rankInfo = decodeOfficialRank(pl.official_rk);
    const tlReady = pl.timeline !== null;
    const rankedCount = tlReady ? pl.timeline.filter(g => g.ranked).length : 0;
    const sp = ROLE_STORE.spiker.byKey.get(key) || ROLE_STORE.spiker.byMmr.get(pl.idx);
    const st = ROLE_STORE.setter.byKey.get(key) || ROLE_STORE.setter.byMmr.get(pl.idx);
    const lb = ROLE_STORE.libero.byKey.get(key) || ROLE_STORE.libero.byMmr.get(pl.idx);
    const roleLbl = pcRoleSummaryLabel(sp, st, lb);
    const ptsG = pcPtsPerGame(pbp);

    const perfByMatch = new Map();
    if (tlReady) {
      pl.timeline.forEach(g => {
        const pf = getMatchPerfFor(pl, g.matchIdx);
        if (pf) perfByMatch.set(g.matchIdx, pf);
      });
    }
    syncPcSubtabsUi();

    if (state.pcOvScope === "ranked" && !rankedCount) state.pcOvScope = "all";
    if (state.pcModeFilter === "ranked") state.pcModeFilter = "all";
    const filtEl = document.getElementById("pc-filters");
    if (filtEl) {
      if (state.pcTab === "matches" && tlReady) {
        const scopeOpts = rankedCount > 0 ? [["all", "all"], ["ranked", "ranked"], ["recent", "last 20"]] : [["all", "all"], ["recent", "last 20"]];
        const modeOpts = ["all", "4v4", "5v5"];
        filtEl.classList.remove("hidden");
        filtEl.innerHTML = `<div class="seg-control" role="group" aria-label="Scope">${scopeOpts.map(([v, l]) => `<button type="button" class="seg-btn ${state.pcOvScope === v ? "is-active" : ""}" aria-pressed="${state.pcOvScope === v}" data-pc-scope="${v}">${l}</button>`).join("")}</div>
          <div class="seg-control" role="group" aria-label="Mode">${modeOpts.map(m => `<button type="button" class="seg-btn ${state.pcModeFilter === m ? "is-active" : ""}" aria-pressed="${state.pcModeFilter === m}" data-pc-mode="${m}">${m === "all" ? "all" : m}</button>`).join("")}</div>`;
        filtEl.querySelectorAll("[data-pc-scope]").forEach(b => b.addEventListener("click", () => {
          state.pcOvScope = b.dataset.pcScope; state.pcPage = 1; renderSimplePlayer();
        }));
        filtEl.querySelectorAll("[data-pc-mode]").forEach(b => b.addEventListener("click", () => {
          state.pcModeFilter = b.dataset.pcMode; state.pcPage = 1; renderSimplePlayer();
        }));
      } else {
        filtEl.classList.add("hidden");
        filtEl.innerHTML = "";
      }
    }

    const isScoped = state.pcOvScope !== "all" || state.pcModeFilter !== "all";
    let scopedGames = tlReady ? pl.timeline : [];
    if (tlReady && state.pcModeFilter !== "all") scopedGames = scopedGames.filter(g => g.mode === state.pcModeFilter);
    if (tlReady && state.pcOvScope === "ranked") scopedGames = scopedGames.filter(g => g.ranked);
    if (tlReady && state.pcOvScope === "recent") scopedGames = scopedGames.slice(-20);

    const heroEl = document.getElementById("pc-hero");
    heroEl.classList.toggle("is-supporter", isSupporterRow(pl) || isSupporterRow(pbp));
    heroEl.innerHTML = `${VB_WATERMARK_SVG}${pcBannerLeftHtml(pl, pbp, false, "")}<div id="pc-banner-chart" class="pc-chart-card"></div>`;

    if (typeof renderPlayerPinAndMovement === "function") renderPlayerPinAndMovement(pl, pbp, false);
    const bodyEl = document.getElementById("pc-body");
    if (!tlReady) {
      bodyEl.innerHTML = `<div class="panel"><p class="muted">Loading match history for ${esc(pl.name)}...</p></div>`;
      const upEl = document.getElementById("s-player-upsell");
      upEl.innerHTML = upsellHtml(`Want ${pl.name}'s full Elo timeline chart, matchup graph, and raw breakdowns?`, "switch to advanced", "profile");
      bindUpsellButtons(upEl);
      ensurePlayerData(pl.idx).then(() => {
        if (state.viewMode === "simple" && state.simpleTab === "player" && state.profileIdx === pl.idx) renderSimplePlayer();
      }).catch(err => {
        if (state.viewMode === "simple" && state.simpleTab === "player" && state.profileIdx === pl.idx) {
          const msg = err && err.message ? err.message : String(err);
          bodyEl.innerHTML = `<div class="panel"><p class="neg">Failed to load match history (${esc(msg)}).</p><button type="button" class="btn btn-sm" id="pc-retry-player">Retry</button></div>`;
          const rBtn = document.getElementById("pc-retry-player");
          if (rBtn) rBtn.addEventListener("click", () => renderSimplePlayer());
        }
      });
      if (typeof updateDocumentTitle === "function") updateDocumentTitle();
      return;
    }

    if (state.pcTab === "matches") {
      const filtered = [...scopedGames].reverse();
      const totalPages = Math.max(1, Math.ceil(filtered.length / PC_PAGE_SIZE));
      if (state.pcPage > totalPages) state.pcPage = totalPages;
      if (state.pcPage < 1) state.pcPage = 1;
      const pageItems = filtered.slice((state.pcPage - 1) * PC_PAGE_SIZE, state.pcPage * PC_PAGE_SIZE);

      const linkList = idxs => idxs.map(x => x < 0 ? `<span class="muted">[CPU]</span>` : `<button type="button" class="quick-link" data-open-mmr="${x}">${esc(mmrPlayers[x].name)}</button>`).join(", ") || "-";
      const matchRowsHtml = !pageItems.length
        ? `<p class="muted" style="padding:12px 4px;">No matches recorded for this filter.</p>`
        : pageItems.map(g => {
            const gi = g.gno - 1, isSel = gi === state.pcExpandedGame, dNum = Math.round(g.delta);
            const pf = perfByMatch.get(g.matchIdx);
            const roleCfg = pf && pf.roleKey ? ROLE_CFG[pf.roleKey] : null;
            const badgeHtml = roleCfg
              ? roleBadgeHtml(pf.roleKey, roleCfg, "role-badge-sm")
              : `<span class="role-badge role-badge-sm" style="background:${g.won ? "var(--home-bg)" : "var(--away-bg)"};color:${g.won ? "var(--home-ink)" : "var(--away-ink)"};font-size:0.7rem;">${g.won ? "W" : "L"}</span>`;
            const barHtml = pf && Number.isFinite(pf.epa)
              ? (() => {
                  const pct = Math.min(48, (Math.abs(pf.epa) / PC_IMPACT_SCALE) * 48);
                  const left = pf.epa >= 0 ? 50 : 50 - pct;
                  const cls = pf.epa >= 0.4 ? "pos" : (pf.epa <= -0.4 ? "neg" : "muted");
                  const bg = pf.epa >= 0 ? "var(--role-libero)" : "var(--neg)";
                  return `<div class="pc-imp-cell" title="Expected points added vs average player"><div class="pc-imp-track"><div class="pc-imp-mid"></div><div class="pc-imp-fill" style="left:${left.toFixed(1)}%;width:${Math.max(2.5, pct).toFixed(1)}%;background:${bg};"></div></div><span class="pc-imp-num tabnum ${cls}">${fmt(pf.epa, 1, true)}</span></div>`;
                })()
              : `<div class="pc-imp-cell"><span class="muted" style="font-size:0.72rem;">${esc(g.mode)}</span></div>`;
            let recapDetails = "";
            if (isSel) {
              const gradeErr = _matchGradeErr.get(g.matchIdx);
              if (gradeErr) {
                recapDetails = `<div class="neg" style="padding-top:4px;">Failed to load match breakdown (${esc(gradeErr)}). <button type="button" class="btn btn-sm" data-retry-match-grades="${g.matchIdx}">Retry</button></div>`;
              } else if (IS_SPLIT_DATA && MATCH_GRADES[String(g.matchIdx)] === undefined) {
                recapDetails = `<div class="muted" style="padding-top:4px;">Loading match breakdown...</div>`;
              } else {
                recapDetails = renderMatchStandoutsHtml(g.matchIdx);
              }
            }
            const expMeta = `${esc(g.stage)} · ${esc(g.mode)}${g.ranked ? " · ranked" : ""}${pf ? ` · ${pf.spkN} spk · ${pf.setN} set · ${pf.libN} pass` : ""}`;
            return `<div class="pc-match-item ${g.won ? "is-win" : "is-loss"} ${isSel ? "is-selected" : ""}" data-sgi="${gi}" role="button" tabindex="0" aria-expanded="${isSel ? "true" : "false"}">
              <div class="pc-mrow">
                ${badgeHtml}
                <div class="pc-res-stack"><strong class="${g.won ? "pos" : "neg"}">${g.won ? "WIN" : "LOSS"}</strong><span class="tabnum">${esc(g.setsStr)}</span></div>
                ${barHtml}
                <div class="pc-match-right tabnum"><span class="pc-delta ${dNum >= 0 ? "pos" : "neg"}">${dNum >= 0 ? "+" : ""}${dNum}</span><span class="pc-date">${esc(pcFmtDate(g.ts))}</span></div>
              </div>
              ${isSel ? `<div class="s-match-recap"><div class="muted" style="font-size:0.75rem;">${expMeta}</div><div><span class="muted">With:</span> ${linkList(g.mates)}</div><div><span class="muted">Against:</span> ${linkList(g.opps)}</div>${recapDetails}<div style="padding-top:4px;"><button type="button" class="btn btn-sm" data-open-match-modal="${g.matchIdx}">full match recap</button></div></div>` : ""}
            </div>`;
          }).join("");

      bodyEl.innerHTML = `${pcUploadNudgeHtml(pl, pbp)}<div class="pc-split">
        <div class="panel pc-matches-panel">
          <div class="between">
            <h3>match history</h3>
            <span class="muted tabnum" style="font-weight:700;font-size:0.8rem;">${filtered.length} games</span>
          </div>
          <div class="pc-match-list">${matchRowsHtml}</div>
          ${pcPaginationHtml(state.pcPage, totalPages)}
        </div>
        <aside class="panel pc-side">
          <div class="between">
            <h3>overview</h3>
            ${isScoped ? `<span class="muted" style="font-size:0.74rem;font-weight:600;">career</span>` : ""}
          </div>
          <div class="pc-radar-box is-clickable" role="button" tabindex="0" title="Open full role breakdown" data-pc-jump="roles">${pcRadarSvg(pl, pbp, skills)}</div>
          ${pcRoleCardsHtml(sp, st, lb, pl, pbp, false)}
        </aside>
      </div>`;

      bodyEl.querySelectorAll("[data-pc-page]").forEach(b => b.addEventListener("click", () => {
        if (!b.disabled) { state.pcPage = Number(b.dataset.pcPage); renderSimplePlayer(); }
      }));
      bodyEl.querySelectorAll("[data-sgi]").forEach(row => {
        const toggleRow = e => {
          if (e && e.target && e.target !== row && e.target.closest("button, a")) return;
          const gi = Number(row.dataset.sgi);
          state.pcExpandedGame = state.pcExpandedGame === gi ? -1 : gi;
          state.profSelectedGame = gi;
          renderSimplePlayer();
        };
        row.addEventListener("click", toggleRow);
        bindKeyActivate(row, toggleRow);
      });
      bodyEl.querySelectorAll("[data-retry-match-grades]").forEach(btn => btn.addEventListener("click", e => {
        e.stopPropagation();
        _matchGradeErr.delete(Number(btn.dataset.retryMatchGrades));
        renderSimplePlayer();
      }));
      if (IS_SPLIT_DATA && state.pcExpandedGame >= 0) {
        const expG = pl.timeline[state.pcExpandedGame];
        if (expG && MATCH_GRADES[String(expG.matchIdx)] === undefined && !_matchGradeErr.has(expG.matchIdx)) {
          const wantGi = state.pcExpandedGame;
          const wantMatch = expG.matchIdx;
          ensureMatchData(wantMatch).then(() => {
            _matchGradeErr.delete(wantMatch);
            if (state.viewMode === "simple" && state.simpleTab === "player" && state.profileIdx === pl.idx && state.pcExpandedGame === wantGi) renderSimplePlayer();
          }).catch(err => {
            _matchGradeErr.set(wantMatch, err && err.message ? err.message : String(err));
            if (state.viewMode === "simple" && state.simpleTab === "player" && state.profileIdx === pl.idx && state.pcExpandedGame === wantGi) renderSimplePlayer();
          });
        }
      }
      bodyEl.querySelectorAll("[data-open-match-modal]").forEach(btn => btn.addEventListener("click", e => {
        e.stopPropagation();
        openMatchModal(Number(btn.dataset.openMatchModal));
      }));
      bindPcRadarJump(bodyEl);
      syncPlayerNameLinks(bodyEl);

    } else if (state.pcTab === "roles") {
      const boxHtml = renderBoxProfileHtml(pbp);
      let rolesBodyHtml = "";
      if (skills.length) {
        const roleHtml = pcSkillBarsHtml(skills, partialPbp, pl, pbp);
        rolesBodyHtml = partialPbp
          ? `${boxHtml}${roleHtml}<p class="muted" style="margin-top:8px;">Play-by-play role stats above cover ${pbp.pbp_s} recorded games (${pbp.rallies.toLocaleString()} rallies) out of ${pl.gp} total matches.</p>`
          : `${roleHtml}${pbp && pbp.box_r && pbp.box_m >= 3 ? `<p class="muted" style="margin-top:8px;">Box averages (${pbp.box_m} games, /100R): ${fmt(pbp.box_r.pts, 1)} pts · ${fmt(pbp.box_r.spk, 1)} spk · ${fmt(pbp.box_r.blk, 1)} blk · ${fmt(pbp.box_r.dig, 1)} dig · ${fmt(pbp.box_r.rcv, 1)} rcv · ${fmt(pbp.box_r.set, 1)} set · ${fmt(pbp.box_r.ast, 1)} ast · ${fmt(pbp.box_r.ace, 1)} ace.</p>` : ""}`;
      } else {
        const mPct = sPct(pl.bt_mmr, sMmrVals);
        rolesBodyHtml = `${boxHtml}
          <div class="s-skill-item">
            <div class="s-skill-top"><span class="s-skill-lbl">overall rating rank</span><span class="s-skill-meta">${Math.round(pl.bt_mmr).toLocaleString()} · <b style="color:var(--ink);">${sTier(mPct)}</b> (${sOrd(mPct)} pct)</span></div>
            <div class="s-bar-track"><div class="s-bar-fill" style="width:${mPct}%;background:${sBarColor(mPct)};"></div></div>
          </div>
          <p class="muted">Play-by-play role breakdowns appear once live court telemetry is recorded for this player.</p>`;
      }
      bodyEl.innerHTML = `<div class="grid-2">
        <div class="panel"><h3>what they're best at</h3><p class="muted prose">${esc(buildPlayerTakeaway(pl, pbp, skills))}</p><div class="s-skill-list">${rolesBodyHtml}</div></div>
        <div class="panel"><h3>role shape radar</h3><p class="muted">Percentile balance across all five volleyball roles (relative to qualified players).</p><div class="pc-radar-box" style="margin-top:6px;">${pcRadarSvg(pl, pbp, skills)}</div></div>
      </div>`;

    } else if (state.pcTab === "duos") {
      const mu = computeMatchupsFor(pl.idx);
      const mates = [...mu].filter(x => x.withTot >= 1).sort((a, b) => b.withTot - a.withTot || (b.ww - a.ww)).slice(0, 12);
      const opps = [...mu].filter(x => x.vsTot >= 1).sort((a, b) => b.vsTot - a.vsTot || (b.vw - a.vw)).slice(0, 12);
      const duoList = (arr, isOpp) => !arr.length
        ? `<p class="muted">No shared matches recorded yet.</p>`
        : `<div class="s-row-list">${arr.map(x => {
            const w = isOpp ? x.vw : x.ww, l = isOpp ? x.vl : x.wl, tot = w + l, pct = Math.round(100 * w / tot);
            return `<button type="button" class="s-row" data-open-mmr="${x.idx}">
              <div class="s-row-left">
                <div class="s-row-main"><span class="s-row-title">${esc(x.name)}</span><span class="s-row-sub">${tot} games ${isOpp ? "against" : "together"} · ${Math.round(x.bt_mmr)} mmr</span></div>
              </div>
              <div class="s-row-right">
                <span class="s-row-val ${pct >= 50 ? "pos" : "neg"}">${w}-${l} (${pct}%)</span>
                <div class="s-mini-bar"><div class="s-mini-fill" style="width:${pct}%;background:${pct >= 50 ? "var(--role-libero)" : "var(--neg)"};"></div></div>
              </div>
            </button>`;
          }).join("")}</div>`;
      bodyEl.innerHTML = `<div class="grid-2">
        <div class="panel"><h3>frequent teammates</h3><p class="muted">Click any teammate to open their player card.</p>${duoList(mates, false)}</div>
        <div class="panel"><h3>frequent opponents</h3><p class="muted">${esc(pl.name)}'s head-to-head record when facing each opponent.</p>${duoList(opps, true)}</div>
      </div>`;
      syncPlayerNameLinks(bodyEl);
    }

    const upEl = document.getElementById("s-player-upsell");
    upEl.innerHTML = upsellHtml(`Want ${pl.name}'s full Elo timeline chart, matchup graph, and raw breakdowns?`, "switch to advanced", "profile");
    bindUpsellButtons(upEl);
    if (typeof updateDocumentTitle === "function") updateDocumentTitle();
  }

  const pcCopyBtn = document.getElementById("pc-copy-link");
  if (pcCopyBtn && !pcCopyBtn.dataset.boundCopy) {
    pcCopyBtn.dataset.boundCopy = "1";
    pcCopyBtn.addEventListener("click", () => {
      if (typeof syncUrlState === "function") syncUrlState({ push: false });
      copyText(window.location.href, pcCopyBtn, null, "Copied link");
    });
  }
