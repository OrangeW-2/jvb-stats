  // STATLOCKER-INSPIRED GAME-STYLED PLAYER CARD MODULE

  const PC_PAGE_SIZE = 10;
  const _matchGradeErr = new Map();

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

  function getMatchPerfFor(pl, matchIdx) {
    let epa, rallies, spkN, setN, libN;
    const cached = pl._perf && pl._perf.get(matchIdx);
    if (cached) {
      [epa, rallies, spkN, setN, libN] = cached;
    } else {
      const rows = MATCH_GRADES[String(matchIdx)];
      if (!rows || !rows.length) return null;
      const me = rows.find(r => r[1] === pl.idx);
      if (!me) return null;
      epa = me[4]; rallies = me[3]; spkN = me[6]; setN = me[8]; libN = me[10];
    }
    let roleKey = null;
    if (setN >= 4 && setN >= spkN) roleKey = "setter";
    else if (spkN >= 3 && spkN >= libN * 0.55) roleKey = "spiker";
    else if (libN >= 3) roleKey = "libero";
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

  function pcTrendBarsSvg(pl, perfByMatch) {
    const recent = pl.timeline.slice(-20);
    if (!recent.length) return `<span class="muted">no games</span>`;
    const pbpVals = recent.map(g => perfByMatch.get(g.matchIdx)).filter(Boolean);
    const useEpa = pbpVals.length >= Math.max(3, Math.floor(recent.length * 0.4));
    const vals = recent.map(g => {
      const pf = perfByMatch.get(g.matchIdx);
      const v = useEpa && pf ? pf.epa : g.delta;
      return { v, won: g.won, lbl: useEpa && pf ? `${fmt(pf.epa, 1, true)} epa (${g.setsStr})` : `${Math.round(g.delta) >= 0 ? "+" : ""}${Math.round(g.delta)} mmr (${g.setsStr})` };
    });
    const maxAbs = Math.max(1.5, ...vals.map(x => Math.abs(x.v)));
    const W = 176, H = 44, mid = 26, bw = 5.5, gap = 3;
    const x0 = Math.max(2, (W - (vals.length * (bw + gap) - gap)) / 2);
    const bars = vals.map((x, i) => {
      const h = Math.max(4, Math.min(mid - 3, (Math.abs(x.v) / maxAbs) * (mid - 4)));
      const up = x.v >= 0;
      const y = up ? (mid - h) : mid;
      return `<rect x="${(x0 + i * (bw + gap)).toFixed(1)}" y="${y.toFixed(1)}" width="${bw}" height="${h.toFixed(1)}" rx="2.5" fill="${up ? "var(--role-libero)" : "var(--neg)"}" fill-opacity="${up ? 0.92 : 0.85}"><title>${esc(x.lbl)}</title></rect>`;
    }).join("");
    const avgVal = vals.reduce((s, x) => s + x.v, 0) / vals.length;
    const sub = useEpa ? `avg <b>${fmt(avgVal, 2, true)}</b> epa/g` : `<b>${recent.filter(g => g.won).length}W - ${recent.filter(g => !g.won).length}L</b>`;
    return `<svg width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" style="display:block;overflow:visible;">
      <line x1="2" y1="${mid}" x2="${W - 2}" y2="${mid}" stroke="var(--line)" stroke-width="1" stroke-dasharray="2,2"/>
      ${bars}
    </svg><div class="pc-stat-sub tabnum">${sub}</div>`;
  }

  function pcPerfTrend(pl) {
    const last10 = pl.timeline.slice(-10);
    const l10W = last10.filter(g => g.won).length;
    const l10L = last10.length - l10W;
    const l10Pct = last10.length ? (100 * l10W / last10.length) : pl.win_pct;
    const netDelta = last10.reduce((s, g) => s + g.delta, 0);
    if (last10.length >= 3 && (netDelta >= 15 || l10Pct >= pl.win_pct + 6)) {
      return { lbl: "climbing", cls: "is-up", arrow: "↑", sub: `${l10W}-${l10L} last ${last10.length}`, deltaTxt: `${netDelta >= 0 ? "+" : ""}${Math.round(netDelta)} mmr` };
    }
    if (last10.length >= 3 && (netDelta <= -15 || l10Pct <= pl.win_pct - 6)) {
      return { lbl: "cooling", cls: "is-dn", arrow: "↓", sub: `${l10W}-${l10L} last ${last10.length}`, deltaTxt: `${Math.round(netDelta)} mmr` };
    }
    return { lbl: "steady", cls: "is-flat", arrow: "→", sub: `${l10W}-${l10L} last ${last10.length}`, deltaTxt: `${netDelta >= 0 ? "+" : ""}${Math.round(netDelta)} mmr` };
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

    const W = 280, H = 224, cx = 140, cy = 114, R = 74, n = axes.length;
    const pt = (i, frac) => {
      const a = -Math.PI / 2 + (2 * Math.PI * i) / n;
      return [cx + R * frac * Math.cos(a), cy + R * frac * Math.sin(a)];
    };
    const rings = [0.25, 0.5, 0.75, 1.0].map(f => `<polygon points="${axes.map((_, i) => pt(i, f).map(v => v.toFixed(1)).join(",")).join(" ")}" fill="none" stroke="var(--line)" stroke-width="1" stroke-opacity="0.75"/>`).join("");
    const spokes = axes.map((_, i) => {
      const [x, y] = pt(i, 1);
      return `<line x1="${cx}" y1="${cy}" x2="${x.toFixed(1)}" y2="${y.toFixed(1)}" stroke="var(--line)" stroke-width="1" stroke-opacity="0.75"/>`;
    }).join("");
    const polyPts = axes.map((ax, i) => pt(i, Math.max(0.12, ax.pct / 100)).map(v => v.toFixed(1)).join(",")).join(" ");
    const dots = axes.map((ax, i) => {
      const [x, y] = pt(i, Math.max(0.12, ax.pct / 100));
      return ax.has ? `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="4" fill="${ax.color}" stroke="var(--surface)" stroke-width="1.5"><title>${esc(ax.lbl)}: ${sOrd(ax.pct)} pct</title></circle>` : "";
    }).join("");
    const labels = axes.map((ax, i) => {
      const a = -Math.PI / 2 + (2 * Math.PI * i) / n;
      const anchor = Math.abs(Math.cos(a)) < 0.2 ? "middle" : (Math.cos(a) > 0 ? "start" : "end");
      return `<text x="${(cx + (R + 22) * Math.cos(a)).toFixed(1)}" y="${(cy + (R + 18) * Math.sin(a) + 4).toFixed(1)}" text-anchor="${anchor}" fill="${ax.has ? "var(--ink)" : "var(--ink-muted)"}" font-family="Fredoka,sans-serif" font-size="11" font-weight="700">${esc(ax.lbl)}</text>`;
    }).join("");

    return `<svg viewBox="0 0 ${W} ${H}" class="pc-radar-svg" role="img" aria-label="Role percentile radar">
      ${rings}${spokes}
      <polygon points="${polyPts}" fill="var(--role-libero)" fill-opacity="0.24" stroke="var(--role-libero)" stroke-width="2.2" stroke-linejoin="round"/>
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

  function pcSkillBarsHtml(skills, partialPbp, pl, pbp) {
    if (!skills.length) return "";
    return skills.map(s => {
      if (partialPbp) {
        return `<div class="s-skill-item" title="${esc(s.tip)}">
          <div class="s-skill-top"><span class="s-skill-lbl" style="color:${s.ink};">${esc(s.label.toLowerCase())}</span><span class="s-skill-meta">${esc(s.primaryStat)} · <b style="color:var(--ink);">Partial PBP (${pbp.pbp_s} of ${pl.gp} games)</b></span></div>
          <div class="muted">${esc(s.detail)}</div>
        </div>`;
      }
      const rkTxt = s.qualified && s.rk ? `<b style="color:${s.rk <= 3 ? s.ink : "var(--ink)"};">#${s.rk} of ${s.poolN}</b>` : `<b style="color:var(--ink);">Small sample</b>`;
      return `<div class="s-skill-item" title="${esc(s.tip)}">
        <div class="s-skill-top"><span class="s-skill-lbl" style="color:${s.ink};">${esc(s.label.toLowerCase())} · ${esc(s.primaryStat)}</span><span class="s-skill-meta">${rkTxt} (${sOrd(s.pct)} pct)</span></div>
        <div class="s-bar-track"><div class="s-bar-fill" style="width:${s.pct}%;background:${s.color};"></div></div>
        <div class="muted">${esc(s.detail)}</div>
      </div>`;
    }).join("");
  }

  function pcSideStatCardsHtml(sp, st, lb, br, matchCardRows, scopeLabel) {
    const kvRows = items => items.map(([k, v, cls, tip]) => `<div class="pc-kv"${tip ? ` title="${esc(tip)}"` : ""}><span>${esc(k)}</span><b class="tabnum ${cls || ""}">${esc(v)}</b></div>`).join("");
    const matchesBlock = matchCardRows ? `<div class="pc-stat-card"><div class="pc-stat-card-hdr" style="color:var(--role-libero-ink);">${esc(scopeLabel || "matches")}</div>${kvRows(matchCardRows.rows)}</div>` : "";
    const defSpan = matchCardRows ? "" : ' style="grid-column:1 / -1;"';
    return `<div class="pc-stat-grid">
      ${matchesBlock}
      <div class="pc-stat-card"><div class="pc-stat-card-hdr" style="color:var(--role-spiker);">offense</div>${kvRows([["kill %", sp ? `${fmt(sp.kill_pct, 1)}%` : "-"], ["error %", sp ? `${fmt(sp.err_pct, 1)}%` : "-"], ["pts / 100r", br ? fmt(br.pts, 1) : "-"], ["spikes / 100r", br ? fmt(br.spk, 1) : "-"]])}</div>
      <div class="pc-stat-card"><div class="pc-stat-card-hdr" style="color:var(--role-setter);">setting &amp; net</div>${kvRows([["attackable %", st ? `${fmt(st.att_pct, 1)}%` : "-"], ["set % of touches", st ? `${fmt(st.set_share, 1)}%` : "-"], ["blocks / 100r", br ? fmt(br.blk, 1) : "-"], ["aces / 100r", br ? fmt(br.ace, 1) : "-"]])}</div>
      <div class="pc-stat-card"${defSpan}><div class="pc-stat-card-hdr" style="color:var(--role-libero-ink);">defense</div>${kvRows([["pass-to-attack %", lb ? `${fmt(lb.in_sys, 1)}%` : "-"], ["pass % of touches", lb ? `${fmt(lb.fc_share, 1)}%` : "-"], ["digs / 100r", br ? fmt(br.dig, 1) : "-"], ["receives / 100r", br ? fmt(br.rcv, 1) : "-"]])}</div>
    </div>`;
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

  function renderSimplePbpPlayer(pbp) {
    const key = pKey(pbp.name, pbp.id);
    const skills = getSimpleSkillsByKey(key, -1);
    const badges = getTop3RoleBadges(key);
    const vpmRank = pbp.qualified ? (defRankMap.get(pbp.name + pbp.id) || 0) : 0;
    syncPcSubtabsUi();

    document.getElementById("pc-hero").innerHTML = `
      ${VB_WATERMARK_SVG}
      <div class="pc-hero-left">
        <div class="pc-identity">
          <div class="pc-name-row"><h2 class="pc-name">${esc(pbp.name)}</h2><span class="muted tabnum" style="font-weight:600;">${esc(pbp.id)}</span>${roleTagsHtml(badges)}</div>
          <div class="pc-tier-row"><div><div class="pc-tier-name">Play-by-Play Profile</div><div class="pc-tier-sub tabnum">${vpmRank ? `#${vpmRank} of ${qualPlayers.length} vpm · ` : ""}${pbp.rallies.toLocaleString()} rallies · ${pbp.touches.toLocaleString()} touches</div></div></div>
        </div>
      </div>
      <div class="pc-hero-right">
        <div class="pc-hero-stat"><span class="pc-stat-lbl">vpm impact</span><span class="pc-stat-big tabnum ${pbp.vpm >= 0 ? "pos" : "neg"}">${esc(fmt(pbp.vpm, 1, true))}</span><span class="pc-stat-sub tabnum">O ${fmt(pbp.o_vpm, 1, true)} / D ${fmt(pbp.d_vpm, 1, true)}</span></div>
        <div class="pc-hero-stat"><span class="pc-stat-lbl">rally rapm</span><span class="pc-stat-big tabnum ${pbp.rapm >= 0 ? "pos" : "neg"}">${esc(fmt(pbp.rapm, 1, true))}</span><span class="pc-stat-sub tabnum">±${fmt(pbp.vpm_se ?? 0, 1)} SE</span></div>
        <div class="pc-hero-stat"><span class="pc-stat-lbl">epa / 100r</span><span class="pc-stat-big tabnum ${pbp.epa_100r >= 0 ? "pos" : "neg"}">${esc(fmt(pbp.epa_100r, 2, true))}</span><span class="pc-stat-sub tabnum">V-Eff ${fmt(pbp.v_eff, 1, true)}</span></div>
      </div>`;

    if (typeof renderPlayerPinAndMovement === "function") renderPlayerPinAndMovement(null, pbp, true);
    const bodyEl = document.getElementById("pc-body");
    const sp = ROLE_STORE.spiker.byKey.get(key), st = ROLE_STORE.setter.byKey.get(key), lb = ROLE_STORE.libero.byKey.get(key);
    const br = pbp.box_r && pbp.box_m >= 3 ? pbp.box_r : null;
    const roleHtml = pcSkillBarsHtml(skills, false, null, pbp);

    if (state.pcTab === "matches") {
      bodyEl.innerHTML = `${pcUploadNudgeHtml(null, pbp)}<div class="pc-split">
        <div class="panel pc-matches-panel">
          <h3>match history</h3>
          <div class="band"><p class="prose">Match-level MMR history is not recorded for <b>${esc(pbp.name)}</b> yet. Their stats come from recorded play-by-play court telemetry (${pbp.rallies.toLocaleString()} rallies across ${pbp.pbp_s || 1} session${(pbp.pbp_s || 1) === 1 ? "" : "s"}).</p></div>
          <div class="s-skill-list" style="margin-top:4px;">${roleHtml || `<p class="muted">No role-qualified telemetry logged yet.</p>`}</div>
        </div>
        <aside class="panel pc-side">
          <h3>overview</h3>
          <div class="pc-ov-kpis">
            <div class="pc-ov-tile"><span class="pc-stat-lbl">rallies</span><span class="pc-ov-val tabnum">${pbp.rallies.toLocaleString()}</span><span class="pc-stat-sub tabnum">${pbp.touches.toLocaleString()} touches</span></div>
            <div class="pc-ov-tile"><span class="pc-stat-lbl">o / d vpm</span><span class="pc-ov-val tabnum" style="font-size:0.98rem;"><span class="${pbp.o_vpm >= 0 ? "pos" : "neg"}">${fmt(pbp.o_vpm, 1, true)}</span> / <span class="${pbp.d_vpm >= 0 ? "pos" : "neg"}">${fmt(pbp.d_vpm, 1, true)}</span></span><span class="pc-stat-sub tabnum">off / def</span></div>
            <div class="pc-ov-tile"><span class="pc-stat-lbl">usage</span><span class="pc-ov-val tabnum">${fmt(pbp.usage, 2)}</span><span class="pc-stat-sub tabnum">touches / R</span></div>
          </div>
          <div class="pc-radar-box is-clickable" role="button" tabindex="0" title="Click to inspect full role breakdown" data-pc-jump="roles">${pcRadarSvg(null, pbp, skills)}</div>
          ${pcSideStatCardsHtml(sp, st, lb, br, null, "")}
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
    const trend = tlReady ? pcPerfTrend(pl) : null;
    const rankedCount = tlReady ? pl.timeline.filter(g => g.ranked).length : 0;

    const perfByMatch = new Map();
    if (tlReady) {
      pl.timeline.forEach(g => {
        const pf = getMatchPerfFor(pl, g.matchIdx);
        if (pf) perfByMatch.set(g.matchIdx, pf);
      });
    }
    syncPcSubtabsUi();

    const vpmRank = pbp && pbp.qualified ? (defRankMap.get(pbp.name + pbp.id) || 0) : 0;
    const heroPrimary = pbp && pbp.qualified
      ? { lbl: "vpm impact", val: fmt(pbp.vpm, 1, true), cls: pbp.vpm >= 0 ? "pos" : "neg", sub: `O ${fmt(pbp.o_vpm, 1, true)} / D ${fmt(pbp.d_vpm, 1, true)}` }
      : { lbl: "win rate", val: `${Math.round(pl.win_pct)}%`, cls: pl.win_pct >= 50 ? "pos" : "neg", sub: `${pl.w}W - ${pl.l}L (${pl.gp}g)` };
    const heroRankBlock = rankInfo
      ? `<div class="pc-tier-row">${pcRankEmblemImg(rankInfo, 44)}<div><div class="pc-tier-name">${esc(rankInfo.label)} <span class="pc-tier-mmr tabnum">${Math.round(pl.bt_mmr).toLocaleString()} mmr</span></div><div class="pc-tier-sub tabnum">official rank · #${pl.rank} of ${mmrPlayers.length}${vpmRank ? ` · #${vpmRank} vpm` : ""} · ${pl.gp} games</div></div></div>`
      : `<div class="pc-tier-row"><div><div class="pc-tier-name tabnum">${Math.round(pl.bt_mmr).toLocaleString()} mmr</div><div class="pc-tier-sub tabnum">#${pl.rank} of ${mmrPlayers.length}${vpmRank ? ` · #${vpmRank} vpm` : ""} · ${pl.gp} games</div></div></div>`;

    document.getElementById("pc-hero").innerHTML = `
      ${VB_WATERMARK_SVG}
      <div class="pc-hero-left">
        <div class="pc-identity">
          <div class="pc-name-row"><h2 class="pc-name">${esc(pl.name)}</h2><span class="muted tabnum" style="font-weight:600;">${esc(pl.id)}</span>${roleTagsHtml(badges)}</div>
          ${heroRankBlock}
        </div>
      </div>
      <div class="pc-hero-right">
        <div class="pc-hero-stat"><span class="pc-stat-lbl">${esc(heroPrimary.lbl)}</span><span class="pc-stat-big tabnum ${heroPrimary.cls}">${esc(heroPrimary.val)}</span><span class="pc-stat-sub tabnum">${esc(heroPrimary.sub)}</span></div>
        <div class="pc-hero-stat"><span class="pc-stat-lbl">${tlReady ? `impact trend (last ${Math.min(20, pl.timeline.length)})` : "impact trend"}</span>${tlReady ? pcTrendBarsSvg(pl, perfByMatch) : `<span class="muted">loading...</span>`}</div>
        <div class="pc-hero-stat"><span class="pc-stat-lbl">performance trend</span>${tlReady ? `<div class="pc-trend-pill ${trend.cls}"><span class="pc-trend-circle">${trend.arrow}</span><div><div class="pc-trend-lbl">${esc(trend.lbl)}</div><div class="pc-stat-sub tabnum">${esc(trend.sub)} · ${esc(trend.deltaTxt)}</div></div></div>` : `<span class="muted">loading...</span>`}</div>
      </div>`;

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
      if (state.pcModeFilter === "ranked" && !rankedCount) state.pcModeFilter = "all";
      const revAll = [...pl.timeline].reverse();
      const filtered = state.pcModeFilter === "all"
        ? revAll
        : (state.pcModeFilter === "ranked" ? revAll.filter(g => g.ranked) : revAll.filter(g => g.mode === state.pcModeFilter));
      const totalPages = Math.max(1, Math.ceil(filtered.length / PC_PAGE_SIZE));
      if (state.pcPage > totalPages) state.pcPage = totalPages;
      if (state.pcPage < 1) state.pcPage = 1;
      const pageItems = filtered.slice((state.pcPage - 1) * PC_PAGE_SIZE, state.pcPage * PC_PAGE_SIZE);

      if (state.pcOvScope === "ranked" && !rankedCount) state.pcOvScope = "all";
      const isRecent = state.pcOvScope === "recent";
      const isRankedScope = state.pcOvScope === "ranked";
      const isScoped = isRecent || isRankedScope;
      const ovGames = isRecent ? pl.timeline.slice(-20) : (isRankedScope ? pl.timeline.filter(g => g.ranked) : pl.timeline);
      const ovW = ovGames.filter(g => g.won).length;
      const ovL = ovGames.length - ovW;
      const ovPct = ovGames.length ? (100 * ovW / ovGames.length) : 0;
      const ovDelta = ovGames.reduce((s, g) => s + g.delta, 0);
      const ovRanked = ovGames.filter(g => g.ranked).length;
      let ovBestStreak = 0, curW = 0;
      ovGames.forEach(g => { curW = g.won ? curW + 1 : 0; if (curW > ovBestStreak) ovBestStreak = curW; });
      const ovEpas = ovGames.map(g => perfByMatch.get(g.matchIdx)).filter(Boolean);
      const avgOvEpa = ovEpas.length ? ovEpas.reduce((s, pf) => s + pf.epa, 0) / ovEpas.length : null;

      const sp = ROLE_STORE.spiker.byKey.get(key) || ROLE_STORE.spiker.byMmr.get(pl.idx);
      const st = ROLE_STORE.setter.byKey.get(key) || ROLE_STORE.setter.byMmr.get(pl.idx);
      const lb = ROLE_STORE.libero.byKey.get(key) || ROLE_STORE.libero.byMmr.get(pl.idx);
      const br = pbp && pbp.box_r && pbp.box_m >= 3 ? pbp.box_r : null;

      const linkList = idxs => idxs.map(x => x < 0 ? `<span class="muted">[CPU]</span>` : `<button type="button" class="quick-link" data-open-mmr="${x}">${esc(mmrPlayers[x].name)}</button>`).join(", ") || "-";
      const matchRowsHtml = !pageItems.length
        ? `<p class="muted" style="padding:12px 4px;">No matches recorded for this filter.</p>`
        : pageItems.map(g => {
            const gi = g.gno - 1, isSel = gi === state.pcExpandedGame, dNum = Math.round(g.delta);
            const pf = perfByMatch.get(g.matchIdx);
            const roleCfg = pf && pf.roleKey ? ROLE_CFG[pf.roleKey] : null;
            const badgeHtml = roleCfg
              ? `<span class="role-badge" style="background:${roleCfg.color};" title="Primary match role: ${esc(roleCfg.label)}">${esc(roleCfg.short)}</span>`
              : `<span class="role-badge" style="background:${g.won ? "var(--home-bg)" : "var(--away-bg)"};color:${g.won ? "var(--home-ink)" : "var(--away-ink)"};font-size:0.78rem;">${g.won ? "W" : "L"}</span>`;
            const statLine = pf
              ? `${pf.spkN} spk · ${pf.setN} set · ${pf.libN} pass · <span class="pc-match-epa ${pf.epa >= 0 ? "pos" : "neg"}" title="Expected team points added in this match">${fmt(pf.epa, 1, true)} epa</span>`
              : `with ${esc(teamPillLabel(g.mates, -1))}`;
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
            return `<div class="pc-match-item ${g.won ? "is-win" : "is-loss"} ${isSel ? "is-selected" : ""}" data-sgi="${gi}" role="button" tabindex="0" aria-expanded="${isSel ? "true" : "false"}">
              <div class="pc-match-main">
                <div class="pc-match-left">
                  ${badgeHtml}
                  <div class="pc-match-info">
                    <div class="pc-match-top-line"><span class="s-pill-score">${esc(g.setsStr)}</span><span class="pc-match-stage">${esc(g.stage)}</span><span class="muted">${esc(g.mode)}</span>${g.ranked ? `<span class="ranked-tag">ranked</span>` : ""}</div>
                    <div class="pc-match-stat tabnum">${statLine}</div>
                  </div>
                </div>
                <div class="pc-match-mid"><span class="${g.won ? "s-pill-home" : "s-pill-away"}">${g.won ? "win" : "loss"}</span></div>
                <div class="pc-match-right tabnum"><span class="pc-delta ${dNum >= 0 ? "pos" : "neg"}">${dNum >= 0 ? "+" : ""}${dNum} mmr</span><span class="pc-date">${esc(g.ts.slice(5))}</span></div>
              </div>
              ${isSel ? `<div class="s-match-recap"><div><span class="muted">With:</span> ${linkList(g.mates)}</div><div><span class="muted">Against:</span> ${linkList(g.opps)}</div>${recapDetails}<div style="padding-top:4px;"><button type="button" class="btn btn-sm" data-open-match-modal="${g.matchIdx}">full match recap</button></div></div>` : ""}
            </div>`;
          }).join("");

      const modeOpts = rankedCount > 0 ? ["all", "ranked", "4v4", "5v5"] : ["all", "4v4", "5v5"];
      const peakEloTip = "Highest chronological match Elo reached (distinct from global Bradley-Terry MMR)";
      const tile2Html = avgOvEpa !== null
        ? `<div class="pc-ov-tile" title="Average Expected Points Added per recorded match in selected scope"><span class="pc-stat-lbl">match epa</span><span class="pc-ov-val tabnum ${avgOvEpa >= 0 ? "pos" : "neg"}">${fmt(avgOvEpa, 2, true)}</span><span class="pc-stat-sub tabnum">${ovEpas.length}g PBP avg</span></div>`
        : `<div class="pc-ov-tile" title="Net chronological Elo change over selected matches"><span class="pc-stat-lbl">elo delta</span><span class="pc-ov-val tabnum ${ovDelta >= 0 ? "pos" : "neg"}">${ovDelta >= 0 ? "+" : ""}${Math.round(ovDelta)}</span><span class="pc-stat-sub tabnum">${isRecent ? `last ${ovGames.length}g` : (isRankedScope ? "ranked net" : "career net")}</span></div>`;
      const rkPbp = isRankedScope ? (rankedPbpByMmrIdx.get(pl.idx) || null) : null;
      const tilePbp = rkPbp || (pbp && pbp.qualified ? pbp : null);
      const tile3Lbl = rkPbp ? "ranked o/d vpm" : "o / d vpm";
      const tile3Sub = tilePbp ? `${tilePbp.rallies.toLocaleString()}R · ±${fmt(tilePbp.vpm_se ?? 0, 1)}${isRankedScope && !rkPbp ? " (career)" : ""}` : "";
      const tile3Html = tilePbp
        ? `<div class="pc-ov-tile" title="Offensive and Defensive Volleyball Plus-Minus per 100 rallies"><span class="pc-stat-lbl">${tile3Lbl}</span><span class="pc-ov-val tabnum" style="font-size:0.98rem;"><span class="${tilePbp.o_vpm >= 0 ? "pos" : "neg"}">${fmt(tilePbp.o_vpm, 1, true)}</span> / <span class="${tilePbp.d_vpm >= 0 ? "pos" : "neg"}">${fmt(tilePbp.d_vpm, 1, true)}</span></span><span class="pc-stat-sub tabnum">${tile3Sub}</span></div>`
        : `<div class="pc-ov-tile" title="${esc(peakEloTip)}"><span class="pc-stat-lbl">peak elo</span><span class="pc-ov-val tabnum">${Math.round(pl.peak_elo).toLocaleString()}</span><span class="pc-stat-sub tabnum">low ${Math.round(pl.low_elo).toLocaleString()}</span></div>`;
      const ovScopeLabel = isRecent ? `matches (last ${ovGames.length})` : (isRankedScope ? "matches (ranked)" : "matches");
      const matchCardRows = isScoped ? {
        n: ovGames.length,
        rows: [
          ["matches", String(ovGames.length)],
          isRankedScope ? ["of total", String(pl.gp)] : ["ranked", ovRanked ? String(ovRanked) : "-"],
          ["net elo", `${ovDelta >= 0 ? "+" : ""}${Math.round(ovDelta)}`, ovDelta >= 0 ? "pos" : "neg"],
          ["best streak", `${ovBestStreak}W`, ovBestStreak >= 5 ? "pos" : ""],
        ]
      } : {
        n: pl.gp,
        rows: [["total matches", String(pl.gp)], ["ranked games", rankedCount ? String(rankedCount) : "-"], ["peak elo", Math.round(pl.peak_elo).toLocaleString(), "", peakEloTip], ["best streak", `${pl.longest_win}W`, pl.longest_win >= 5 ? "pos" : ""]]
      };
      const ovScopeOpts = rankedCount > 0
        ? [["all", "all"], ["ranked", "ranked"], ["recent", "last 20"]]
        : [["all", "all"], ["recent", "last 20"]];

      bodyEl.innerHTML = `${pcUploadNudgeHtml(pl, pbp)}<div class="pc-split">
        <div class="panel pc-matches-panel">
          <div class="between">
            <div class="row" style="gap:10px;"><h3>match history</h3><span class="muted tabnum">${filtered.length} games · click any match for rosters</span></div>
            <div class="seg-control" role="group" aria-label="Filter match mode">
              ${modeOpts.map(m => `<button type="button" class="seg-btn ${state.pcModeFilter === m ? "is-active" : ""}" aria-pressed="${state.pcModeFilter === m ? "true" : "false"}" data-pc-mode="${m}">${m}</button>`).join("")}
            </div>
          </div>
          <div class="pc-match-list">${matchRowsHtml}</div>
          ${pcPaginationHtml(state.pcPage, totalPages)}
        </div>
        <aside class="panel pc-side">
          <div class="between">
            <h3>overview</h3>
            <div class="seg-control" role="group" aria-label="Overview scope">
              ${ovScopeOpts.map(([val, lbl]) => `<button type="button" class="seg-btn ${state.pcOvScope === val ? "is-active" : ""}" aria-pressed="${state.pcOvScope === val ? "true" : "false"}" data-pc-scope="${val}">${lbl}</button>`).join("")}
            </div>
          </div>
          <div class="pc-ov-kpis">
            <div class="pc-ov-tile"><span class="pc-stat-lbl">win rate</span><span class="pc-ov-val tabnum ${ovPct >= 50 ? "pos" : "neg"}">${ovPct.toFixed(1)}%</span><span class="pc-stat-sub tabnum">${ovW}W - ${ovL}L</span></div>
            ${tile2Html}${tile3Html}
          </div>
          <div class="pc-radar-box is-clickable" role="button" tabindex="0" title="Click to inspect full role breakdown" data-pc-jump="roles">${pcRadarSvg(pl, pbp, skills)}</div>
          ${isScoped ? `<span class="muted" style="font-size:0.74rem;">Offense, setting, and defense below reflect career averages (all matches).</span>` : ""}
          ${pcSideStatCardsHtml(sp, st, lb, br, matchCardRows, ovScopeLabel)}
        </aside>
      </div>`;

      bodyEl.querySelectorAll("[data-pc-mode]").forEach(b => b.addEventListener("click", () => {
        state.pcModeFilter = b.dataset.pcMode; state.pcPage = 1; renderSimplePlayer();
      }));
      bodyEl.querySelectorAll("[data-pc-scope]").forEach(b => b.addEventListener("click", () => {
        state.pcOvScope = b.dataset.pcScope; renderSimplePlayer();
      }));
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
