  // STATLOCKER-INSPIRED GAME-STYLED PLAYER CARD MODULE

  const PC_PAGE_SIZE = 8;
  const PC_IMPACT_SCALE = 3.5;
  const PC_BLK_EPA_SCALE = 0.75;
  const PC_NORM_BAR_SCALE = 35;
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
        .forEach(p => frag.appendChild(new Option(`${p.name}${p.is_blacklisted ? " [BLACKLISTED]" : ""} (${p.gp}g · ${Math.round(p.bt_mmr)} mmr)`, p.idx)));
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
    const humans = rows.filter(r => r[1] >= 0 && !isBlacklistedRow(r[1]));
    const pool = humans.length ? humans : rows.filter(r => !isBlacklistedRow(r[1]));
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
      const pChip = x.r[1] >= 0 && typeof portraitHeadChipHtml === "function" ? portraitHeadChipHtml(x.r[1], "is-xs") : "";
      return `<div><span class="muted">${esc(x.lbl)}:</span> ${x.r[1] >= 0
        ? `<button type="button" class="quick-link" data-open-mmr="${x.r[1]}">${esc(nm)}</button>${pChip}`
        : `<b>${esc(nm)}</b>`} <span class="muted">(${esc(x.txt)})</span></div>`;
    }).join("")}</div>`;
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

  function pcNormInkColor(score, qualified) {
    if (!qualified || score === null || !Number.isFinite(score)) return "var(--ink-muted)";
    const r = Math.round(score);
    if (r >= NORM_GOLD_MIN) return "var(--norm-gold)";
    if (r >= NORM_POS_MIN) return "var(--pos)";
    if (r >= NORM_MID_MIN) return "var(--ink)";
    if (r >= NORM_WARN_MIN) return "var(--norm-warn)";
    return "var(--neg)";
  }

  function pcRoleStripHtml(skills, partialPbp) {
    if (!skills.length || partialPbp) return "";
    const byK = new Map(skills.map(s => [s.key, s]));
    const chips = ROLE_ORDER.map(k => {
      const s = byK.get(k);
      if (!s || s.norm === null || !Number.isFinite(s.norm)) return "";
      const r = Math.round(s.norm);
      const cls = !s.qualified ? " is-small" : (r >= NORM_GOLD_MIN ? " is-gold" : "");
      const tip = s.qualified
        ? (s.rk ? `${s.label}: ${r} (#${s.rk} of ${s.poolN} · ${s.detail})` : `${s.label}: ${r} (Disqualified · ${s.detail})`)
        : `${s.label}: ~${r}* (Small sample · ${s.detail})`;
      return `<div class="pc-rchip${cls}" title="${esc(tip)}"><span class="pc-rchip-k"><span class="pc-rchip-dot" style="background:${s.ink};"></span>${esc(s.short)}</span><span class="pc-rchip-v" style="color:${pcNormInkColor(s.norm, s.qualified)};">${s.qualified ? r : `~${r}*`}</span></div>`;
    }).filter(Boolean).join("");
    return chips ? `<div class="pc-role-strip">${chips}</div>` : "";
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
      const isBl = isBlacklistedRow(pl) || isBlacklistedRow(pbp);
      const pillHtml = normPillHtml(s.eff, SIMPLE_NORM[s.key], s.qualified, s.qualified ? "100 = qualified role average" : "Small sample — rating may swing widely");
      const rkTxt = isBl ? `<b class="neg">Disqualified</b>`
        : (s.qualified && s.rk ? `<b style="color:${s.rk <= 3 ? s.ink : "var(--ink)"};">#${s.rk} of ${s.poolN}</b> (${sOrd(s.pct)} pct)` : `<b style="color:var(--ink);">Small sample</b> (${sOrd(s.pct)} pct)`);
      const fillStyle = s.qualified ? `width:${s.pct}%;background:${isBl ? "var(--neg)" : s.color};` : `width:${s.pct}%;background:var(--ink-muted);opacity:0.45;`;
      return `<div class="s-skill-item${s.qualified ? "" : " is-dim"}" title="${esc(s.tip)}">
        <div class="s-skill-top"><span class="s-skill-lbl" style="color:${s.ink};">${pillHtml}<span>${esc(s.label.toLowerCase())} · ${esc(s.primaryStat)}</span></span><span class="s-skill-meta">${rkTxt}</span></div>
        <div class="s-bar-track"><div class="s-bar-fill" style="${fillStyle}"></div><div class="s-bar-avg" title="100 = average"></div></div>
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
      const srOff = lb.sr_eff !== null ? normScore(lb.sr_eff, SIMPLE_NORM.sr) - SIMPLE_NORM_AVG : null;
      const digOff = lb.dig_eff !== null ? normScore(lb.dig_eff, SIMPLE_NORM.dig) - SIMPLE_NORM_AVG : null;
      const fmtBarNorm = off => String(Math.round(SIMPLE_NORM_AVG + off));
      cards.push(`<div class="pc-rcard">
        <div class="pc-rcard-title" style="color:var(--role-libero-ink);">${roleBadgeHtml("libero", ROLE_CFG.libero, "role-badge-xs")}libero${chip("libero")}</div>
        ${pcDivBarRowHtml("Receives", srOff, PC_NORM_BAR_SCALE, "var(--role-libero)", "Serve receiving vs average qualified libero (100 = average)", fmtBarNorm)}
        ${pcDivBarRowHtml("Digs", digOff, PC_NORM_BAR_SCALE, "var(--role-libero)", "Digging attacks and tips vs average qualified libero (100 = average)", fmtBarNorm)}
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

  function pcBannerLeftHtml(pl, pbp, isPbpOnly, headerActionsHtml) {
    if (isPbpOnly) {
      const key = pKey(pbp.name, pbp.id);
      const blReason = blacklistReason(pbp);
      const badges = blReason ? [] : getTop3RoleBadges(key);
      const vpmRank = !blReason && pbp.qualified ? (defRankMap.get(pbp.name + pbp.id) || 0) : 0;
      const sp = ROLE_STORE.spiker.byKey.get(key), st = ROLE_STORE.setter.byKey.get(key), lb = ROLE_STORE.libero.byKey.get(key);
      const roleLbl = pcRoleSummaryLabel(sp, st, lb);
      const ptsG = pcPtsPerGame(pbp);
      const pUpper = !blReason && typeof portraitHeroUpperHtml === "function" ? portraitHeroUpperHtml(null, pbp, true) : "";
      const tierTxt = blReason
        ? `BLACKLISTED · DISQUALIFIED FROM ALL RANKINGS · ${pbp.rallies.toLocaleString()} rallies`
        : `${vpmRank ? `#${vpmRank} vpm · ` : ""}${pbp.rallies.toLocaleString()} rallies${roleLbl ? ` · ${esc(roleLbl)}` : ""}`;
      return `<div class="pc-banner-left">
        <div class="pc-identity">
          <div class="pc-banner-id">
            ${pUpper}
            <div style="min-width:0;flex:1;">
              <div class="pc-banner-top-row">
                <div class="pc-name-row"><h2 class="pc-name">${esc(pbp.name)}</h2>${blacklistPillHtml(blReason)}${supporterPillHtml(isSupporterRow(pbp))}${contributorPillHtml(contribUploadCount(pbp))}${dupTagHtml(_pcPbpDups, pbp)}${roleTagsHtml(badges)}</div>
                ${headerActionsHtml || ""}
              </div>
              <div class="pc-tier-sub tabnum">${tierTxt}</div>
            </div>
          </div>
        </div>
        <div class="pc-banner-kpis">
          <div class="pc-bkpi"><b class="tabnum ${pbp.vpm >= 0 ? "pos" : "neg"}">${esc(fmt(pbp.vpm, 1, true))}</b><span>${blReason ? "impact (dq)" : "impact"}</span></div>
          <div class="pc-bkpi"><b class="tabnum"><span class="${pbp.o_vpm >= 0 ? "pos" : "neg"}">${fmt(pbp.o_vpm, 1, true)}</span> / <span class="${pbp.d_vpm >= 0 ? "pos" : "neg"}">${fmt(pbp.d_vpm, 1, true)}</span></b><span>off / def</span></div>
          <div class="pc-bkpi"><b class="tabnum">${ptsG !== null ? fmt(ptsG, 1) : "-"}</b><span>pts / game</span></div>
          <div class="pc-bkpi"><b class="tabnum">${pbp.pbp_s || 1}</b><span>sessions</span></div>
        </div>
      </div>`;
    }
    const key = pKey(pl.name, pl.id);
    const blReason = blacklistReason(pl) || blacklistReason(pbp);
    const partialPbp = isPartialPbp(pl, pbp);
    const badges = (blReason || partialPbp) ? [] : getTop3RoleBadges(key);
    const rankInfo = blReason ? null : decodeOfficialRank(pl.official_rk);
    const tlReady = pl.timeline !== null;
    const rankedCount = tlReady ? pl.timeline.filter(g => g.ranked).length : 0;
    const sp = ROLE_STORE.spiker.byKey.get(key) || ROLE_STORE.spiker.byMmr.get(pl.idx);
    const st = ROLE_STORE.setter.byKey.get(key) || ROLE_STORE.setter.byMmr.get(pl.idx);
    const lb = ROLE_STORE.libero.byKey.get(key) || ROLE_STORE.libero.byMmr.get(pl.idx);
    const roleLbl = pcRoleSummaryLabel(sp, st, lb);
    const ptsG = pcPtsPerGame(pbp);
    const vpmRank = !blReason && pbp && pbp.qualified ? (defRankMap.get(pbp.name + pbp.id) || 0) : 0;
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
    const metaParts = blReason
      ? [`<span class="pc-banner-mmr tabnum">${Math.round(pl.bt_mmr).toLocaleString()}</span>`, `BLACKLISTED · DISQUALIFIED`, roleLbl ? esc(roleLbl) : ""]
      : [rankInfo ? esc(rankInfo.label) : "", `<span class="pc-banner-mmr tabnum">${Math.round(pl.bt_mmr).toLocaleString()}</span>`, `#${pl.rank} overall`, roleLbl ? esc(roleLbl) : ""];
    const pUpper = !blReason && typeof portraitHeroUpperHtml === "function" ? portraitHeroUpperHtml(pl, pbp, false) : "";
    return `<div class="pc-banner-left">
      <div class="pc-identity">
        <div class="pc-banner-id">
          ${pUpper}${rankInfo ? pcRankEmblemImg(rankInfo, 40) : ""}
          <div style="min-width:0;flex:1;">
            <div class="pc-banner-top-row">
              <div class="pc-name-row"><h2 class="pc-name">${esc(pl.name)}</h2>${blacklistPillHtml(blReason)}${supporterPillHtml(isSupporterRow(pl) || isSupporterRow(pbp))}${contributorPillHtml(contribUploadCount(pl) || contribUploadCount(pbp))}${dupTagHtml(_pcMmrDups, pl)}${roleTagsHtml(badges)}</div>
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
          ? `<div class="pc-bkpi"><b class="tabnum ${pbp.vpm >= 0 ? "pos" : "neg"}">${fmt(pbp.vpm, 1, true)}</b><span class="tabnum">${blReason ? "impact (dq)" : `impact${vpmRank ? ` (#${vpmRank})` : ""}`}</span></div>`
          : `<div class="pc-bkpi"><b class="tabnum">${Math.round(pl.bt_mmr).toLocaleString()}</b><span>${blReason ? "rating (dq)" : "rating"}</span></div>`}
        <div class="pc-bkpi"><b class="tabnum">${ptsG !== null ? fmt(ptsG, 1) : "-"}</b><span>pts / game</span></div>
        <div class="pc-bkpi"><b class="tabnum">${kpiGp}</b><span class="tabnum">${isScoped ? `of ${pl.gp}` : gamesSub}</span></div>
      </div>
    </div>`;
  }

  function syncSimplePlayerBlacklistUi(name, reason) {
    const isBl = Boolean(reason);
    const secEl = document.getElementById("simple-player");
    if (secEl) secEl.classList.toggle("is-blacklisted", isBl);
    const banEl = document.getElementById("pc-shame-banner");
    if (banEl) {
      banEl.classList.toggle("hidden", !isBl);
      banEl.innerHTML = isBl ? blacklistShameBannerHtml(name, reason) : "";
    }
  }

  function renderSimplePbpPlayer(pbp) {
    const key = pKey(pbp.name, pbp.id);
    const skills = getSimpleSkillsByKey(key, -1);
    syncPcSubtabsUi();

    const sp = ROLE_STORE.spiker.byKey.get(key), st = ROLE_STORE.setter.byKey.get(key), lb = ROLE_STORE.libero.byKey.get(key);
    const filtEl = document.getElementById("pc-filters");
    if (filtEl) { filtEl.classList.add("hidden"); filtEl.innerHTML = ""; }

    const heroEl = document.getElementById("pc-hero");
    const blReason = blacklistReason(pbp);
    const isBl = Boolean(blReason);
    const pbpSup = !isBl && isSupporterRow(pbp);
    const fullHtml = !isBl && typeof portraitHeroFullHtml === "function" ? portraitHeroFullHtml(null, pbp, true) : "";
    syncSimplePlayerBlacklistUi(pbp.name, blReason);
    heroEl.classList.toggle("is-blacklisted", isBl);
    heroEl.classList.toggle("is-supporter", pbpSup);
    heroEl.classList.toggle("is-contributor", !isBl && !pbpSup && isContributorRow(pbp));
    heroEl.classList.toggle("has-portrait-full", Boolean(fullHtml));
    heroEl.innerHTML = `${VB_WATERMARK_SVG}${pcBannerLeftHtml(null, pbp, true, "")}${fullHtml}<div id="pc-banner-chart" class="pc-chart-card"></div>`;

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
          ${pcRadarSectionHtml("overview", null, pbp)}
          ${pcRoleStripHtml(skills, false)}
          ${pcRoleCardsHtml(sp, st, lb, null, pbp, true)}
        </aside>
      </div>`;
      bindPcRadars(bodyEl, null, pbp);
    } else if (state.pcTab === "roles") {
      bodyEl.innerHTML = `<div class="grid-2">
        <div class="panel"><h3>what they're best at</h3><p class="muted prose">${esc(pbp.name)} has ${pbp.rallies.toLocaleString()} play-by-play rallies tracked (${fmt(pbp.vpm, 1, true)} VPM, ${fmt(pbp.v_eff, 1, true)} V-Eff).</p><div class="s-skill-list">${roleHtml || `<p class="muted">No role-specific breakdowns recorded yet.</p>`}</div></div>
        <div class="panel">${pcRadarSectionHtml("playstyle shape", null, pbp)}</div>
      </div>`;
      bindPcRadars(bodyEl, null, pbp);
    } else {
      bodyEl.innerHTML = `<div class="panel"><h3>teammates &amp; opponents</h3><p class="muted prose">Teammate and opponent win-loss records require recorded online match logs, which are not yet on file for ${esc(pbp.name)}.</p></div>`;
    }

    const upEl = document.getElementById("s-player-upsell");
    upEl.innerHTML = upsellHtml(`Want ${pbp.name}'s scatter plot position, formula sandbox, and raw play-by-play breakdowns?`, "switch to advanced", "scatter");
    bindUpsellButtons(upEl);
    if (typeof updateDocumentTitle === "function") updateDocumentTitle();
  }

  function pcUploadNudgeHtml(pl, pbp) {
    if (isBlacklistedRow(pl) || isBlacklistedRow(pbp)) return "";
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
    const blReason = blacklistReason(pl) || blacklistReason(pbp);
    const isBl = Boolean(blReason);
    const plSup = !isBl && (isSupporterRow(pl) || isSupporterRow(pbp));
    const fullHtml = !isBl && typeof portraitHeroFullHtml === "function" ? portraitHeroFullHtml(pl, pbp, false) : "";
    syncSimplePlayerBlacklistUi(pl.name, blReason);
    heroEl.classList.toggle("is-blacklisted", isBl);
    heroEl.classList.toggle("is-supporter", plSup);
    heroEl.classList.toggle("is-contributor", !isBl && !plSup && (isContributorRow(pl) || isContributorRow(pbp)));
    heroEl.classList.toggle("has-portrait-full", Boolean(fullHtml));
    heroEl.innerHTML = `${VB_WATERMARK_SVG}${pcBannerLeftHtml(pl, pbp, false, "")}${fullHtml}<div id="pc-banner-chart" class="pc-chart-card"></div>`;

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

      const linkList = idxs => idxs.map(x => {
        if (x < 0) return `<span class="muted">[CPU]</span>`;
        const mp = mmrPlayers[x];
        return `<button type="button" class="quick-link${mp.is_blacklisted ? " bl-name" : ""}" data-open-mmr="${x}">${esc(mp.name)}</button>${blacklistTagHtml(mp)}`;
      }).join(", ") || "-";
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
          ${pcRadarSectionHtml("overview", pl, pbp)}
          ${pcRoleStripHtml(skills, partialPbp)}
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
      bindPcRadars(bodyEl, pl, pbp);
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
        <div class="panel">${pcRadarSectionHtml("playstyle shape", pl, pbp)}</div>
      </div>`;
      bindPcRadars(bodyEl, pl, pbp);

    } else if (state.pcTab === "duos") {
      const mu = computeMatchupsFor(pl.idx);
      const mates = [...mu].filter(x => x.withTot >= 1).sort((a, b) => b.withTot - a.withTot || (b.ww - a.ww)).slice(0, 12);
      const opps = [...mu].filter(x => x.vsTot >= 1).sort((a, b) => b.vsTot - a.vsTot || (b.vw - a.vw)).slice(0, 12);
      const duoList = (arr, isOpp) => !arr.length
        ? `<p class="muted">No shared matches recorded yet.</p>`
        : `<div class="s-row-list">${arr.map(x => {
            const w = isOpp ? x.vw : x.ww, l = isOpp ? x.vl : x.wl, tot = w + l, pct = Math.round(100 * w / tot);
            const isBlX = isBlacklistedRow(x.idx);
            const pChip = !isBlX && typeof portraitHeadChipHtml === "function" ? portraitHeadChipHtml(x.idx, "is-sm") : "";
            return `<button type="button" class="s-row" data-open-mmr="${x.idx}">
              <div class="s-row-left">
                <div class="s-row-main"><div class="s-row-title-line"><span class="s-row-title${isBlX ? " bl-name" : ""}">${esc(x.name)}</span>${blacklistTagHtml(x.idx)}${pChip}</div><span class="s-row-sub">${tot} games ${isOpp ? "against" : "together"} · ${Math.round(x.bt_mmr)} mmr</span></div>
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
