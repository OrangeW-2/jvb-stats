  // STATLOCKER-INSPIRED GAME-STYLED PLAYER CARD MODULE

  const PC_PAGE_SIZE = 10;

  function populateSimplePlayerSelect() {
    const sel = document.getElementById("s-player-select");
    if (!sel) return;
    if (!sel.options.length) {
      [...mmrPlayers].sort((a, b) => b.gp - a.gp || b.bt_mmr - a.bt_mmr)
        .forEach(p => sel.add(new Option(`${p.name} (${p.gp}g · ${Math.round(p.bt_mmr)} mmr)`, p.idx)));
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
    { name: "Novice", color: "#64748b", text: "#ffffff" },
    { name: "Rookie", color: "#b45309", text: "#ffffff" },
    { name: "Amateur", color: "#22c55e", text: "#111827" },
    { name: "Semi-Pro", color: "#0ea5e9", text: "#ffffff" },
    { name: "Pro", color: "#2563eb", text: "#ffffff" },
    { name: "All-Star", color: "#9333ea", text: "#ffffff" }
  ];

  function decodeOfficialRank(rk) {
    if (rk === null || rk === undefined || rk < 0) return null;
    if (rk >= 18) {
      return { rk: 18, name: "National", div: "", glyph: "★", label: "National", color: "#ffd426", text: "#111827" };
    }
    const tier = OFFICIAL_RANK_TIERS[Math.floor(rk / 3)] || OFFICIAL_RANK_TIERS[0];
    const div = String(3 - (rk % 3));
    return { rk, name: tier.name, div, glyph: div, label: `${tier.name} ${div}`, color: tier.color, text: tier.text };
  }

  function pcRankEmblemSvg(rankInfo, size = 36) {
    return `<svg width="${size}" height="${size}" viewBox="0 0 40 40" fill="none" aria-hidden="true" style="flex-shrink:0;filter:drop-shadow(0 2px 4px rgba(17,24,39,0.22));">
      <path d="M20 3L34 9.5V20.5C34 28.5 27.9 34.4 20 37C12.1 34.4 6 28.5 6 20.5V9.5L20 3Z" fill="${rankInfo.color}" stroke="#111827" stroke-width="2.2" stroke-linejoin="round"/>
      <path d="M20 7.2L30 11.8V20.2C30 26.2 25.5 30.7 20 32.8C14.5 30.7 10 26.2 10 20.2V11.8L20 7.2Z" fill="#ffffff" fill-opacity="0.18"/>
      <text x="20" y="25.5" text-anchor="middle" fill="${rankInfo.text}" font-family="Fredoka,sans-serif" font-size="14" font-weight="800">${esc(rankInfo.glyph)}</text>
    </svg>`;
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
    const sName = nm => typeof safeName === "function" ? safeName(nm, "") : nm;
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
      const nm = sName(x.r[0]);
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
      const fill = up ? "var(--role-libero)" : "var(--neg)";
      const xPos = (x0 + i * (bw + gap)).toFixed(1);
      return `<rect x="${xPos}" y="${y.toFixed(1)}" width="${bw}" height="${h.toFixed(1)}" rx="2.5" fill="${fill}" fill-opacity="${up ? 0.92 : 0.85}"><title>${esc(x.lbl)}</title></rect>`;
    }).join("");
    const avgVal = vals.reduce((s, x) => s + x.v, 0) / vals.length;
    const sub = useEpa
      ? `avg <b>${fmt(avgVal, 2, true)}</b> epa/g`
      : `<b>${recent.filter(g => g.won).length}W - ${recent.filter(g => !g.won).length}L</b>`;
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
    const rings = [0.25, 0.5, 0.75, 1.0].map(f => {
      const pts = axes.map((_, i) => pt(i, f).map(v => v.toFixed(1)).join(",")).join(" ");
      return `<polygon points="${pts}" fill="none" stroke="var(--line)" stroke-width="1" stroke-opacity="0.75"/>`;
    }).join("");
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
      const lx = cx + (R + 22) * Math.cos(a);
      const ly = cy + (R + 18) * Math.sin(a) + 4;
      const anchor = Math.abs(Math.cos(a)) < 0.2 ? "middle" : (Math.cos(a) > 0 ? "start" : "end");
      return `<text x="${lx.toFixed(1)}" y="${ly.toFixed(1)}" text-anchor="${anchor}" fill="${ax.has ? "var(--ink)" : "var(--ink-muted)"}" font-family="Fredoka,sans-serif" font-size="11" font-weight="700">${esc(ax.lbl)}</text>`;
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
      btns += `<button type="button" class="pc-pg-btn ${n === page ? "is-active" : ""}" data-pc-page="${n}">${n}</button>`;
      prev = n;
    });
    btns += `<button type="button" class="pc-pg-btn" data-pc-page="${page + 1}" ${page >= totalPages ? "disabled" : ""}>next »</button>`;
    return `<div class="pc-pager">${btns}</div>`;
  }

  function renderSimplePbpPlayer(pbp) {
    const key = pKey(pbp.name, pbp.id);
    const skills = getSimpleSkillsByKey(key, -1);
    const badges = getTop3RoleBadges(key);
    const vpmRank = pbp.qualified ? [...qualPlayers].sort((a, b) => b.vpm - a.vpm).findIndex(x => x.idx === pbp.idx) + 1 : 0;

    if (state.pcTab !== "matches" && state.pcTab !== "roles" && state.pcTab !== "duos") state.pcTab = "matches";
    document.querySelectorAll("#pc-subtabs [data-pc-tab]").forEach(btn => {
      const on = btn.dataset.pcTab === state.pcTab;
      btn.classList.toggle("is-active", on);
      btn.setAttribute("aria-selected", String(on));
    });

    document.getElementById("pc-hero").innerHTML = `
      ${VB_WATERMARK_SVG}
      <div class="pc-hero-left">
        <div class="pc-avatar">${esc(playerInitials(pbp.name))}</div>
        <div class="pc-identity">
          <div class="pc-name-row">
            <h2 class="pc-name">${esc(pbp.name)}</h2>
            <span class="muted tabnum" style="font-weight:600;">${esc(pbp.id)}</span>
            ${roleTagsHtml(badges)}
          </div>
          <div class="pc-tier-row">
            <div>
              <div class="pc-tier-name">Play-by-Play Profile</div>
              <div class="pc-tier-sub tabnum">${vpmRank ? `#${vpmRank} of ${qualPlayers.length} vpm · ` : ""}${pbp.rallies.toLocaleString()} rallies · ${pbp.touches.toLocaleString()} touches</div>
            </div>
          </div>
        </div>
      </div>
      <div class="pc-hero-right">
        <div class="pc-hero-stat">
          <span class="pc-stat-lbl">vpm impact</span>
          <span class="pc-stat-big tabnum ${pbp.vpm >= 0 ? "pos" : "neg"}">${esc(fmt(pbp.vpm, 1, true))}</span>
          <span class="pc-stat-sub tabnum">O ${fmt(pbp.o_vpm, 1, true)} / D ${fmt(pbp.d_vpm, 1, true)}</span>
        </div>
        <div class="pc-hero-stat">
          <span class="pc-stat-lbl">rally rapm</span>
          <span class="pc-stat-big tabnum ${pbp.rapm >= 0 ? "pos" : "neg"}">${esc(fmt(pbp.rapm, 1, true))}</span>
          <span class="pc-stat-sub tabnum">±${fmt(pbp.vpm_se ?? 0, 1)} SE</span>
        </div>
        <div class="pc-hero-stat">
          <span class="pc-stat-lbl">epa / 100r</span>
          <span class="pc-stat-big tabnum ${pbp.epa_100r >= 0 ? "pos" : "neg"}">${esc(fmt(pbp.epa_100r, 2, true))}</span>
          <span class="pc-stat-sub tabnum">V-Eff ${fmt(pbp.v_eff, 1, true)}</span>
        </div>
      </div>`;

    const bodyEl = document.getElementById("pc-body");
    const sp = ROLE_STORE.spiker.byKey.get(key), st = ROLE_STORE.setter.byKey.get(key), lb = ROLE_STORE.libero.byKey.get(key);
    const br = pbp.box_r && pbp.box_m >= 3 ? pbp.box_r : null;
    const kvRows = items => items.map(([k, v, cls, tip]) => `<div class="pc-kv"${tip ? ` title="${esc(tip)}"` : ""}><span>${esc(k)}</span><b class="tabnum ${cls || ""}">${esc(v)}</b></div>`).join("");

    if (state.pcTab === "matches") {
      bodyEl.innerHTML = `<div class="pc-split">
        <div class="panel pc-matches-panel">
          <h3>match history</h3>
          <div class="band">
            <p class="prose">Match-level MMR history is not recorded for <b>${esc(pbp.name)}</b> yet. Their stats come from recorded play-by-play court telemetry (${pbp.rallies.toLocaleString()} rallies across ${pbp.pbp_s || 1} session${(pbp.pbp_s || 1) === 1 ? "" : "s"}).</p>
          </div>
          <div class="s-skill-list" style="margin-top:4px;">
            ${skills.length ? skills.map(s => `<div class="s-skill-item" title="${esc(s.tip)}">
              <div class="s-skill-top"><span class="s-skill-lbl" style="color:${s.ink};">${esc(s.label.toLowerCase())} · ${esc(s.primaryStat)}</span><span class="s-skill-meta">${s.qualified && s.rk ? `<b style="color:${s.rk <= 3 ? s.ink : "var(--ink)"};">#${s.rk} of ${s.poolN}</b>` : `<b style="color:var(--ink);">Small sample</b>`} (${sOrd(s.pct)} pct)</span></div>
              <div class="s-bar-track"><div class="s-bar-fill" style="width:${s.pct}%;background:${s.color};"></div></div>
              <div class="muted">${esc(s.detail)}</div>
            </div>`).join("") : `<p class="muted">No role-qualified telemetry logged yet.</p>`}
          </div>
        </div>
        <aside class="panel pc-side">
          <h3>overview</h3>
          <div class="pc-ov-kpis">
            <div class="pc-ov-tile"><span class="pc-stat-lbl">rallies</span><span class="pc-ov-val tabnum">${pbp.rallies.toLocaleString()}</span><span class="pc-stat-sub tabnum">${pbp.touches.toLocaleString()} touches</span></div>
            <div class="pc-ov-tile"><span class="pc-stat-lbl">o / d vpm</span><span class="pc-ov-val tabnum" style="font-size:0.98rem;"><span class="${pbp.o_vpm >= 0 ? "pos" : "neg"}">${fmt(pbp.o_vpm, 1, true)}</span> / <span class="${pbp.d_vpm >= 0 ? "pos" : "neg"}">${fmt(pbp.d_vpm, 1, true)}</span></span><span class="pc-stat-sub tabnum">off / def</span></div>
            <div class="pc-ov-tile"><span class="pc-stat-lbl">usage</span><span class="pc-ov-val tabnum">${fmt(pbp.usage, 2)}</span><span class="pc-stat-sub tabnum">touches / R</span></div>
          </div>
          <div class="pc-radar-box is-clickable" title="Click to inspect full role breakdown" data-pc-jump="roles">${pcRadarSvg(null, pbp, skills)}</div>
          <div class="pc-stat-grid">
            <div class="pc-stat-card"><div class="pc-stat-card-hdr" style="color:var(--role-spiker);">offense</div>${kvRows([["kill %", sp ? `${fmt(sp.kill_pct, 1)}%` : "-"], ["true hit %", sp ? fmt(sp.true_hit, 3) : "-"], ["pts / 100r", br ? fmt(br.pts, 1) : "-"], ["spikes / 100r", br ? fmt(br.spk, 1) : "-"]])}</div>
            <div class="pc-stat-card"><div class="pc-stat-card-hdr" style="color:var(--role-setter);">setting &amp; net</div>${kvRows([["attackable %", st ? `${fmt(st.att_pct, 1)}%` : "-"], ["team hit %", st ? fmt(st.tm_hit, 3) : "-"], ["blocks / 100r", br ? fmt(br.blk, 1) : "-"], ["aces / 100r", br ? fmt(br.ace, 1) : "-"]])}</div>
            <div class="pc-stat-card" style="grid-column:1 / -1;"><div class="pc-stat-card-hdr" style="color:var(--role-libero-ink);">defense</div>${kvRows([["clean pass %", lb ? `${fmt(lb.clean, 1)}%` : "-", lb && lb.clean >= 94 ? "pos" : ""], ["in-system %", lb ? `${fmt(lb.in_sys, 1)}%` : "-"], ["digs / 100r", br ? fmt(br.dig, 1) : "-"], ["receives / 100r", br ? fmt(br.rcv, 1) : "-"]])}</div>
          </div>
        </aside>
      </div>`;
      bodyEl.querySelectorAll("[data-pc-jump]").forEach(el => el.addEventListener("click", () => {
        state.pcTab = el.dataset.pcJump; renderSimplePlayer(); syncUrlState({ push: false });
      }));
    } else if (state.pcTab === "roles") {
      const roleHtml = skills.length
        ? skills.map(s => `<div class="s-skill-item" title="${esc(s.tip)}">
            <div class="s-skill-top"><span class="s-skill-lbl" style="color:${s.ink};">${esc(s.label.toLowerCase())} · ${esc(s.primaryStat)}</span><span class="s-skill-meta">${s.qualified && s.rk ? `<b style="color:${s.rk <= 3 ? s.ink : "var(--ink)"};">#${s.rk} of ${s.poolN}</b>` : `<b style="color:var(--ink);">Small sample</b>`} (${sOrd(s.pct)} pct)</span></div>
            <div class="s-bar-track"><div class="s-bar-fill" style="width:${s.pct}%;background:${s.color};"></div></div>
            <div class="muted">${esc(s.detail)}</div>
          </div>`).join("")
        : `<p class="muted">No role-specific breakdowns recorded yet.</p>`;
      bodyEl.innerHTML = `<div class="grid-2">
        <div class="panel"><h3>what they're best at</h3><p class="muted prose">${esc(pbp.name)} has ${pbp.rallies.toLocaleString()} play-by-play rallies tracked (${fmt(pbp.vpm, 1, true)} VPM, ${fmt(pbp.v_eff, 1, true)} V-Eff).</p><div class="s-skill-list">${roleHtml}</div></div>
        <div class="panel"><h3>role shape radar</h3><p class="muted">Percentile balance across all five volleyball roles (relative to qualified players).</p><div class="pc-radar-box" style="margin-top:6px;">${pcRadarSvg(null, pbp, skills)}</div></div>
      </div>`;
    } else {
      bodyEl.innerHTML = `<div class="panel"><h3>teammates &amp; opponents</h3><p class="muted prose">Teammate and opponent win-loss records require recorded online match logs, which are not yet on file for ${esc(pbp.name)}.</p></div>`;
    }

    const upEl = document.getElementById("s-player-upsell");
    upEl.innerHTML = upsellHtml(`Want ${pbp.name}'s scatter plot position, formula sandbox, and raw play-by-play breakdowns?`, "switch to advanced", "scatter");
    bindUpsellButtons(upEl);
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

    // Precompute per-match PBP stats for this player
    const perfByMatch = new Map();
    if (tlReady) {
      pl.timeline.forEach(g => {
        const pf = getMatchPerfFor(pl, g.matchIdx);
        if (pf) perfByMatch.set(g.matchIdx, pf);
      });
    }

    if (state.pcTab !== "matches" && state.pcTab !== "roles" && state.pcTab !== "duos") state.pcTab = "matches";
    document.querySelectorAll("#pc-subtabs [data-pc-tab]").forEach(btn => {
      const on = btn.dataset.pcTab === state.pcTab;
      btn.classList.toggle("is-active", on);
      btn.setAttribute("aria-selected", String(on));
    });

    // HERO BANNER
    const vpmRank = pbp && pbp.qualified ? [...qualPlayers].sort((a, b) => b.vpm - a.vpm).findIndex(x => x.idx === pbp.idx) + 1 : 0;
    const heroPrimary = pbp && pbp.qualified
      ? { lbl: "vpm impact", val: fmt(pbp.vpm, 1, true), cls: pbp.vpm >= 0 ? "pos" : "neg", sub: `O ${fmt(pbp.o_vpm, 1, true)} / D ${fmt(pbp.d_vpm, 1, true)}` }
      : { lbl: "win rate", val: `${Math.round(pl.win_pct)}%`, cls: pl.win_pct >= 50 ? "pos" : "neg", sub: `${pl.w}W - ${pl.l}L (${pl.gp}g)` };
    const heroRankBlock = rankInfo
      ? `<div class="pc-tier-row">
          ${pcRankEmblemSvg(rankInfo, 36)}
          <div>
            <div class="pc-tier-name">${esc(rankInfo.label)} <span class="pc-tier-mmr tabnum">${Math.round(pl.bt_mmr).toLocaleString()} mmr</span></div>
            <div class="pc-tier-sub tabnum">official rank · #${pl.rank} of ${mmrPlayers.length}${vpmRank ? ` · #${vpmRank} vpm` : ""} · ${pl.gp} games</div>
          </div>
        </div>`
      : `<div class="pc-tier-row">
          <div>
            <div class="pc-tier-name tabnum">${Math.round(pl.bt_mmr).toLocaleString()} mmr</div>
            <div class="pc-tier-sub tabnum">#${pl.rank} of ${mmrPlayers.length}${vpmRank ? ` · #${vpmRank} vpm` : ""} · ${pl.gp} games</div>
          </div>
        </div>`;

    document.getElementById("pc-hero").innerHTML = `
      ${VB_WATERMARK_SVG}
      <div class="pc-hero-left">
        <div class="pc-avatar">${esc(playerInitials(pl.name))}</div>
        <div class="pc-identity">
          <div class="pc-name-row">
            <h2 class="pc-name">${esc(pl.name)}</h2>
            <span class="muted tabnum" style="font-weight:600;">${esc(pl.id)}</span>
            ${roleTagsHtml(badges)}
          </div>
          ${heroRankBlock}
        </div>
      </div>
      <div class="pc-hero-right">
        <div class="pc-hero-stat">
          <span class="pc-stat-lbl">${esc(heroPrimary.lbl)}</span>
          <span class="pc-stat-big tabnum ${heroPrimary.cls}">${esc(heroPrimary.val)}</span>
          <span class="pc-stat-sub tabnum">${esc(heroPrimary.sub)}</span>
        </div>
        <div class="pc-hero-stat">
          <span class="pc-stat-lbl">${tlReady ? `impact trend (last ${Math.min(20, pl.timeline.length)})` : "impact trend"}</span>
          ${tlReady ? pcTrendBarsSvg(pl, perfByMatch) : `<span class="muted">loading...</span>`}
        </div>
        <div class="pc-hero-stat">
          <span class="pc-stat-lbl">performance trend</span>
          ${tlReady ? `<div class="pc-trend-pill ${trend.cls}">
            <span class="pc-trend-circle">${trend.arrow}</span>
            <div>
              <div class="pc-trend-lbl">${esc(trend.lbl)}</div>
              <div class="pc-stat-sub tabnum">${esc(trend.sub)} · ${esc(trend.deltaTxt)}</div>
            </div>
          </div>` : `<span class="muted">loading...</span>`}
        </div>
      </div>`;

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
          bodyEl.innerHTML = `<div class="panel"><p class="neg">Failed to load match history (${esc(err.message)}).</p></div>`;
        }
      });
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

      // Overview sidebar scope (all vs last 20)
      const isRecent = state.pcOvScope === "recent";
      const ovGames = isRecent ? pl.timeline.slice(-20) : pl.timeline;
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
      const kvRows = items => items.map(([k, v, cls, tip]) => `<div class="pc-kv"${tip ? ` title="${esc(tip)}"` : ""}><span>${esc(k)}</span><b class="tabnum ${cls || ""}">${esc(v)}</b></div>`).join("");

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
            return `<div class="pc-match-item ${g.won ? "is-win" : "is-loss"} ${isSel ? "is-selected" : ""}" data-sgi="${gi}">
              <div class="pc-match-main">
                <div class="pc-match-left">
                  ${badgeHtml}
                  <div class="pc-match-info">
                    <div class="pc-match-top-line">
                      <span class="s-pill-score">${esc(g.setsStr)}</span>
                      <span class="pc-match-stage">${esc(g.stage)}</span>
                      <span class="muted">${esc(g.mode)}</span>
                      ${g.ranked ? `<span class="ranked-tag">ranked</span>` : ""}
                    </div>
                    <div class="pc-match-stat tabnum">${statLine}</div>
                  </div>
                </div>
                <div class="pc-match-mid">
                  <span class="${g.won ? "s-pill-home" : "s-pill-away"}">${g.won ? "win" : "loss"}</span>
                </div>
                <div class="pc-match-right tabnum">
                  <span class="pc-delta ${dNum >= 0 ? "pos" : "neg"}">${dNum >= 0 ? "+" : ""}${dNum} mmr</span>
                  <span class="pc-date">${esc(g.ts.slice(5))}</span>
                </div>
              </div>
              ${isSel ? `<div class="s-match-recap"><div><span class="muted">With:</span> ${linkList(g.mates)}</div><div><span class="muted">Against:</span> ${linkList(g.opps)}</div>${IS_SPLIT_DATA && MATCH_GRADES[String(g.matchIdx)] === undefined ? `<div class="muted" style="padding-top:4px;">Loading match breakdown...</div>` : renderMatchStandoutsHtml(g.matchIdx)}<div style="padding-top:4px;"><button type="button" class="btn btn-sm" data-open-match-modal="${g.matchIdx}">full match recap</button></div></div>` : ""}
            </div>`;
          }).join("");

      const modeOpts = rankedCount > 0 ? ["all", "ranked", "4v4", "5v5"] : ["all", "4v4", "5v5"];
      const peakEloTip = "Highest chronological match Elo reached (distinct from global Bradley-Terry MMR)";
      const tile2Html = avgOvEpa !== null
        ? `<div class="pc-ov-tile" title="Average Expected Points Added per recorded match in selected scope">
            <span class="pc-stat-lbl">match epa</span>
            <span class="pc-ov-val tabnum ${avgOvEpa >= 0 ? "pos" : "neg"}">${fmt(avgOvEpa, 2, true)}</span>
            <span class="pc-stat-sub tabnum">${ovEpas.length}g PBP avg</span>
          </div>`
        : `<div class="pc-ov-tile" title="Net chronological Elo change over selected matches">
            <span class="pc-stat-lbl">elo delta</span>
            <span class="pc-ov-val tabnum ${ovDelta >= 0 ? "pos" : "neg"}">${ovDelta >= 0 ? "+" : ""}${Math.round(ovDelta)}</span>
            <span class="pc-stat-sub tabnum">${isRecent ? `last ${ovGames.length}g` : "career net"}</span>
          </div>`;
      const tile3Html = pbp && pbp.qualified
        ? `<div class="pc-ov-tile" title="Offensive and Defensive Volleyball Plus-Minus per 100 rallies">
            <span class="pc-stat-lbl">o / d vpm</span>
            <span class="pc-ov-val tabnum" style="font-size:0.98rem;"><span class="${pbp.o_vpm >= 0 ? "pos" : "neg"}">${fmt(pbp.o_vpm, 1, true)}</span> / <span class="${pbp.d_vpm >= 0 ? "pos" : "neg"}">${fmt(pbp.d_vpm, 1, true)}</span></span>
            <span class="pc-stat-sub tabnum">${pbp.rallies.toLocaleString()}R · ±${fmt(pbp.vpm_se ?? 0, 1)}</span>
          </div>`
        : `<div class="pc-ov-tile" title="${esc(peakEloTip)}">
            <span class="pc-stat-lbl">peak elo</span>
            <span class="pc-ov-val tabnum">${Math.round(pl.peak_elo).toLocaleString()}</span>
            <span class="pc-stat-sub tabnum">low ${Math.round(pl.low_elo).toLocaleString()}</span>
          </div>`;
      const matchCardRows = isRecent
        ? [
            ["matches", String(ovGames.length)],
            ["ranked", ovRanked ? String(ovRanked) : "-"],
            ["net elo", `${ovDelta >= 0 ? "+" : ""}${Math.round(ovDelta)}`, ovDelta >= 0 ? "pos" : "neg"],
            ["best streak", `${ovBestStreak}W`, ovBestStreak >= 5 ? "pos" : ""]
          ]
        : [
            ["total matches", String(pl.gp)],
            ["ranked games", rankedCount ? String(rankedCount) : "-"],
            ["peak elo", Math.round(pl.peak_elo).toLocaleString(), "", peakEloTip],
            ["best streak", `${pl.longest_win}W`, pl.longest_win >= 5 ? "pos" : ""]
          ];

      bodyEl.innerHTML = `<div class="pc-split">
        <div class="panel pc-matches-panel">
          <div class="between">
            <div class="row" style="gap:10px;">
              <h3>match history</h3>
              <span class="muted tabnum">${filtered.length} games · click any match for rosters</span>
            </div>
            <div class="seg-control" role="group" aria-label="Filter match mode">
              ${modeOpts.map(m => `<button type="button" class="seg-btn ${state.pcModeFilter === m ? "is-active" : ""}" data-pc-mode="${m}">${m}</button>`).join("")}
            </div>
          </div>
          <div class="pc-match-list">${matchRowsHtml}</div>
          ${pcPaginationHtml(state.pcPage, totalPages)}
        </div>

        <aside class="panel pc-side">
          <div class="between">
            <h3>overview</h3>
            <div class="seg-control" role="group" aria-label="Overview scope">
              <button type="button" class="seg-btn ${state.pcOvScope === "all" ? "is-active" : ""}" data-pc-scope="all">all</button>
              <button type="button" class="seg-btn ${state.pcOvScope === "recent" ? "is-active" : ""}" data-pc-scope="recent">last 20</button>
            </div>
          </div>

          <div class="pc-ov-kpis">
            <div class="pc-ov-tile">
              <span class="pc-stat-lbl">win rate</span>
              <span class="pc-ov-val tabnum ${ovPct >= 50 ? "pos" : "neg"}">${ovPct.toFixed(1)}%</span>
              <span class="pc-stat-sub tabnum">${ovW}W - ${ovL}L</span>
            </div>
            ${tile2Html}
            ${tile3Html}
          </div>

          <div class="pc-radar-box is-clickable" title="Click to inspect full role breakdown" data-pc-jump="roles">
            ${pcRadarSvg(pl, pbp, skills)}
          </div>

          ${isRecent ? `<span class="muted" style="font-size:0.74rem;">Offense, setting, and defense below reflect career averages (all matches).</span>` : ""}
          <div class="pc-stat-grid">
            <div class="pc-stat-card">
              <div class="pc-stat-card-hdr" style="color:var(--role-libero-ink);">${isRecent ? `matches (last ${ovGames.length})` : "matches"}</div>
              ${kvRows(matchCardRows)}
            </div>
            <div class="pc-stat-card">
              <div class="pc-stat-card-hdr" style="color:var(--role-spiker);">offense</div>
              ${kvRows([
                ["kill %", sp ? `${fmt(sp.kill_pct, 1)}%` : "-"],
                ["true hit %", sp ? fmt(sp.true_hit, 3) : "-"],
                ["pts / 100r", br ? fmt(br.pts, 1) : "-"],
                ["spikes / 100r", br ? fmt(br.spk, 1) : "-"]
              ])}
            </div>
            <div class="pc-stat-card">
              <div class="pc-stat-card-hdr" style="color:var(--role-setter);">setting &amp; net</div>
              ${kvRows([
                ["attackable %", st ? `${fmt(st.att_pct, 1)}%` : "-"],
                ["team hit %", st ? fmt(st.tm_hit, 3) : "-"],
                ["blocks / 100r", br ? fmt(br.blk, 1) : "-"],
                ["aces / 100r", br ? fmt(br.ace, 1) : "-"]
              ])}
            </div>
            <div class="pc-stat-card">
              <div class="pc-stat-card-hdr" style="color:var(--role-libero-ink);">defense</div>
              ${kvRows([
                ["clean pass %", lb ? `${fmt(lb.clean, 1)}%` : "-", lb && lb.clean >= 94 ? "pos" : ""],
                ["in-system %", lb ? `${fmt(lb.in_sys, 1)}%` : "-"],
                ["digs / 100r", br ? fmt(br.dig, 1) : "-"],
                ["receives / 100r", br ? fmt(br.rcv, 1) : "-"]
              ])}
            </div>
          </div>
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
      bodyEl.querySelectorAll("[data-sgi]").forEach(row => row.addEventListener("click", () => {
        const gi = Number(row.dataset.sgi);
        state.pcExpandedGame = state.pcExpandedGame === gi ? -1 : gi;
        state.profSelectedGame = gi;
        renderSimplePlayer();
      }));
      if (IS_SPLIT_DATA && state.pcExpandedGame >= 0) {
        const expG = pl.timeline[state.pcExpandedGame];
        if (expG && MATCH_GRADES[String(expG.matchIdx)] === undefined) {
          const wantGi = state.pcExpandedGame;
          ensureMatchData(expG.matchIdx).then(() => {
            if (state.viewMode === "simple" && state.simpleTab === "player" && state.profileIdx === pl.idx && state.pcExpandedGame === wantGi) renderSimplePlayer();
          }).catch(() => {});
        }
      }
      bodyEl.querySelectorAll("[data-open-match-modal]").forEach(btn => btn.addEventListener("click", e => {
        e.stopPropagation();
        openMatchModal(Number(btn.dataset.openMatchModal));
      }));
      bodyEl.querySelectorAll("[data-pc-jump]").forEach(el => el.addEventListener("click", () => {
        state.pcTab = el.dataset.pcJump; renderSimplePlayer(); syncUrlState({ push: false });
      }));
      syncPlayerNameLinks(bodyEl);

    } else if (state.pcTab === "roles") {
      const boxHtml = renderBoxProfileHtml(pbp);
      let rolesBodyHtml = "";
      if (skills.length) {
        const roleHtml = skills.map(s => {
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
                <div class="s-avatar" style="width:32px;height:32px;border-radius:10px;font-size:0.78rem;box-shadow:none;">${esc(playerInitials(x.name))}</div>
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
  }

  // MATCH RECAP MODAL
  const matchModalEl = document.getElementById("match-modal");
  function closeMatchModal() {
    if (matchModalEl) matchModalEl.classList.add("hidden");
  }
  function openMatchModal(matchIdx) {
    const body = document.getElementById("match-modal-body");
    if (!matchModalEl || !body) return;
    matchModalEl.dataset.loadingMatch = String(matchIdx);
    const m = getMatchByIdx(matchIdx);
    if (IS_SPLIT_DATA && (!m || MATCH_GRADES[String(matchIdx)] === undefined)) {
      body.innerHTML = `<p class="muted">Loading match recap...</p>`;
      matchModalEl.classList.remove("hidden");
      ensureMatchData(matchIdx).then(() => {
        if (!matchModalEl.classList.contains("hidden") && matchModalEl.dataset.loadingMatch === String(matchIdx)) openMatchModal(matchIdx);
      }).catch(err => {
        if (!matchModalEl.classList.contains("hidden") && matchModalEl.dataset.loadingMatch === String(matchIdx)) {
          body.innerHTML = `<p class="neg">Failed to load match recap (${esc(err.message)}).</p>`;
        }
      });
      return;
    }
    if (!m) {
      body.innerHTML = `<p class="muted">Match data unavailable.</p>`;
      matchModalEl.classList.remove("hidden");
      return;
    }
    const [ts, mode, stage, sa, sb, wA, tA, tB, isRanked] = m;
    const winTeam = wA ? tA : tB, loseTeam = wA ? tB : tA;
    const wScore = wA ? sa : sb, lScore = wA ? sb : sa;
    const winSide = wA ? 0 : 1;
    const sName = nm => typeof safeName === "function" ? safeName(nm, "") : nm;

    const rosterBtns = team => team.map(idx => idx < 0
      ? `<span class="muted" style="font-size:var(--text-sm);">[CPU]</span>`
      : `<button type="button" class="quick-link" data-modal-mmr="${idx}">${esc(mmrPlayers[idx].name)} <span class="muted tabnum" style="font-weight:600;">(${Math.round(mmrPlayers[idx].bt_mmr)})</span></button>`
    ).join("<br/>");

    const grades = MATCH_GRADES[String(matchIdx)];
    let gradeHtml = "";
    if (grades && grades.length) {
      const sorted = [...grades].sort((a, b) => ((a[2] === winSide ? 0 : 1) - (b[2] === winSide ? 0 : 1)) || (b[4] - a[4]));
      const fmtRole = (v, n) => v !== null ? `${fmt(v, 1, true)} <span class="muted">(${n})</span>` : "-";
      gradeHtml = `<div>
        <h3 style="margin-bottom:8px;">player impact breakdown</h3>
        <div class="tbl-wrap" style="max-height:300px;">
          <table class="tabnum">
            <thead><tr><th class="left">Player</th><th class="left">Team</th><th>Rallies</th><th title="Expected team points added in this match">Impact (EPA)</th><th>Spiker</th><th>Setter</th><th>Libero</th></tr></thead>
            <tbody>${sorted.map(r => {
              const nm = sName(r[0]);
              const isWin = r[2] === winSide;
              const pMatch = r[1] < 0 ? players.find(p => p.name === nm) : null;
              const canClick = r[1] >= 0 || !!pMatch;
              return `<tr class="${canClick ? "clickable" : ""}" data-modal-mmr="${r[1]}" data-modal-pbp="${pMatch ? pMatch.idx : -1}">
                <td class="left"><b>${esc(nm)}</b></td>
                <td class="left"><span class="${isWin ? "pos" : "neg"}" style="font-weight:700;">${isWin ? "Win" : "Loss"}</span></td>
                <td class="right">${r[3]}</td>
                <td class="right ${r[4] >= 0 ? "pos" : "neg"}"><b>${fmt(r[4], 2, true)}</b></td>
                <td class="right">${fmtRole(r[5], r[6])}</td>
                <td class="right">${fmtRole(r[7], r[8])}</td>
                <td class="right">${fmtRole(r[9], r[10])}</td>
              </tr>`;
            }).join("")}</tbody>
          </table>
        </div>
      </div>`;
    } else {
      gradeHtml = `<p class="muted">Play-by-play player breakdown was not recorded for this match.</p>`;
    }

    body.innerHTML = `
      <div class="s-sb-strip">
        <span class="s-pill-home">${esc(teamPillLabel(winTeam, -1))}</span>
        <span class="s-pill-score">${wScore} - ${lScore}</span>
        <span class="s-pill-away">${esc(teamPillLabel(loseTeam, -1))}</span>
      </div>
      <div class="row muted tabnum" style="gap:8px;justify-content:center;">
        ${isRanked ? `<span class="ranked-tag">ranked</span>` : ""}
        <span>${esc(mode)}</span><span>·</span><span>${esc(stage)}</span><span>·</span><span>${esc(ts)}</span>
      </div>
      <div class="s-h2h-pair">
        <div class="s-h2h-side"><div class="pc-stat-card-hdr" style="color:var(--pos);">winning team</div><div>${rosterBtns(winTeam)}</div></div>
        <div class="s-h2h-side"><div class="pc-stat-card-hdr" style="color:var(--neg);">losing team</div><div>${rosterBtns(loseTeam)}</div></div>
      </div>
      ${gradeHtml}`;

    body.querySelectorAll("[data-modal-mmr]").forEach(el => {
      const mIdx = Number(el.dataset.modalMmr), pIdx = Number(el.dataset.modalPbp ?? -1);
      if (mIdx >= 0) el.addEventListener("click", () => { closeMatchModal(); openSimplePlayer(mIdx); });
      else if (pIdx >= 0) el.addEventListener("click", () => { closeMatchModal(); openSimplePbpPlayer(pIdx); });
    });
    matchModalEl.classList.remove("hidden");
  }

  const closeMatchBtn = document.getElementById("close-match-modal");
  if (closeMatchBtn) closeMatchBtn.addEventListener("click", closeMatchModal);
  if (matchModalEl) matchModalEl.addEventListener("click", e => { if (e.target === matchModalEl) closeMatchModal(); });
  document.addEventListener("keydown", e => { if (e.key === "Escape" && matchModalEl && !matchModalEl.classList.contains("hidden")) closeMatchModal(); });

  // SHAREABLE URLS & HISTORY HYDRATION
  function encodePlayerParam(pl) {
    if (!pl) return "";
    const d = String(pl.id || "").replace(/\D/g, "");
    return d ? `${pl.name}~${d}` : pl.name;
  }

  function findPlayerByParam(raw) {
    const q = String(raw || "").trim();
    if (!q) return { mmrIdx: -1, pbpIdx: -1 };
    const tilde = q.lastIndexOf("~");
    const namePart = tilde > 0 ? q.slice(0, tilde) : q;
    const digitPart = tilde > 0 ? q.slice(tilde + 1).replace(/\D/g, "") : "";
    const matchIn = arr => {
      if (digitPart) {
        const hit = arr.find(x => x.name.toLowerCase() === namePart.toLowerCase() && String(x.id || "").replace(/\D/g, "").endsWith(digitPart));
        if (hit) return hit;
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

  function syncUrlState({ push = true } = {}) {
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
      } else if (!isSimple && tab === "profile") {
        if (mmrPlayers[state.profileIdx]) sp.set("p", encodePlayerParam(mmrPlayers[state.profileIdx]));
      }
      if (tab === "compare") {
        const aPl = isSimple ? mmrPlayers[state.simpleCmpA] : players[state.cmpA];
        const bPl = isSimple ? mmrPlayers[state.simpleCmpB] : players[state.cmpB];
        if (aPl) sp.set("a", encodePlayerParam(aPl));
        if (bPl) sp.set("b", encodePlayerParam(bPl));
      }
      const nextSearch = "?" + sp.toString();
      if (window.location.search === nextSearch) return;
      url.search = nextSearch;
      window.history[push ? "pushState" : "replaceState"](null, "", url.toString());
    } catch (_) {}
  }

  function applyUrlState(searchStr, opts = {}) {
    const sp = new URLSearchParams(searchStr || "");
    const qMode = (sp.get("mode") || "").trim().toLowerCase();
    let savedMode = null;
    try { savedMode = localStorage.getItem(VIEW_MODE_KEY); } catch (_) {}
    const mode = (qMode === "simple" || qMode === "advanced")
      ? qMode
      : (opts.fromInit && (savedMode === "simple" || savedMode === "advanced") ? savedMode : "simple");

    const qRole = (sp.get("role") || "").trim().toLowerCase();
    if (ROLE_CFG[qRole] && (qRole !== "blk" || hasBlockers)) state.simpleRole = qRole;
    if (qRole === "srv" || (qRole === "blk" && hasBlockers)) {
      state.specMode = qRole;
      const sB = document.getElementById("r-spec-mode-srv"), bB = document.getElementById("r-spec-mode-blk");
      if (sB && bB) {
        sB.classList.toggle("is-active", qRole === "srv"); sB.setAttribute("aria-pressed", String(qRole === "srv"));
        bB.classList.toggle("is-active", qRole === "blk"); bB.setAttribute("aria-pressed", String(qRole === "blk"));
      }
    }

    const pHit = findPlayerByParam(sp.get("p"));
    if (pHit.mmrIdx >= 0) {
      state.simplePbpOnlyIdx = -1;
      state.profileIdx = pHit.mmrIdx;
      const pl = mmrPlayers[pHit.mmrIdx];
      state.profSelectedGame = pl.timeline ? Math.max(0, pl.timeline.length - 1) : -1;
      const profSel = document.getElementById("prof-select");
      if (profSel) profSel.value = String(pHit.mmrIdx);
      const pbp = pbpByMmrIdx.get(pHit.mmrIdx);
      state.pinned = pbp || null; state.pinnedMmr = pbp ? null : pl;
    } else if (pHit.pbpIdx >= 0) {
      state.simplePbpOnlyIdx = pHit.pbpIdx;
      state.pinned = players[pHit.pbpIdx]; state.pinnedMmr = null;
    }

    const aHit = findPlayerByParam(sp.get("a")), bHit = findPlayerByParam(sp.get("b"));
    if (aHit.mmrIdx >= 0) state.simpleCmpA = aHit.mmrIdx;
    if (bHit.mmrIdx >= 0) state.simpleCmpB = bHit.mmrIdx;
    if (aHit.pbpIdx >= 0) { state.cmpA = aHit.pbpIdx; const el = document.getElementById("cmp-a"); if (el) el.value = String(aHit.pbpIdx); }
    if (bHit.pbpIdx >= 0) { state.cmpB = bHit.pbpIdx; const el = document.getElementById("cmp-b"); if (el) el.value = String(bHit.pbpIdx); }

    const qTab = (sp.get("tab") || "").trim().toLowerCase();
    const validSimple = ["home", "player", "roles", "compare", "about"];
    const validAdv = ["scatter", "spiker", "setter", "libero", "specialists", "compare", "profile", "engine", "about"];
    let advTab = null;
    if (mode === "simple") {
      state.simpleTab = validSimple.includes(qTab) ? qTab : (pHit.mmrIdx >= 0 || pHit.pbpIdx >= 0 ? "player" : (hasPbp ? "home" : "player"));
    } else {
      advTab = validAdv.includes(qTab) ? qTab : (hasPbp ? "scatter" : "profile");
    }
    setViewMode(mode, { persist: false, syncUrl: false, targetTab: advTab, fromInit: true, keepScroll: opts.fromInit || opts.fromPop });
  }

  document.querySelectorAll("#pc-subtabs [data-pc-tab]").forEach(btn => {
    btn.addEventListener("click", () => {
      state.pcTab = btn.dataset.pcTab;
      renderSimplePlayer();
      syncUrlState({ push: false });
    });
  });

  (function initViewMode() {
    applyUrlState(window.location.search, { fromInit: true });
  })();
