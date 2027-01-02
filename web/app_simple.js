  // SIMPLE MODE VIEW LAYER & MODE SWITCHING (SHARED SITE_DATA)
  const VIEW_MODE_KEY = "jv_view_mode";
  const pKey = (name, id) => name + "::" + id;
  const plur = (n, s, p = s + "s") => `${n} ${n === 1 ? s : p}`;
  const pbpByKey = new Map(players.map(p => [pKey(p.name, p.id), p]));
  const sortedNums = arr => arr.filter(v => v !== null && v !== undefined && !Number.isNaN(v)).sort((a, b) => a - b);
  function dupNameSet(arr) {
    const seen = new Set(), dups = new Set();
    for (const x of arr) { if (seen.has(x.name)) dups.add(x.name); else seen.add(x.name); }
    return dups;
  }
  const dupTagHtml = (dups, item) => (dups.has(item.name) && item.id) ? ` <span class="muted tabnum" style="font-size:0.75rem;">${esc(item.id)}</span>` : "";

  const ROLE_ICON_PATHS = {
    spiker: '<path d="M5 5l14 14"/><path d="M19 9v10H9"/>',
    setter: '<path d="M4 17c3-9 13-9 16 0"/><path d="M12 4v4"/><path d="M9.5 6.5 12 4l2.5 2.5"/>',
    libero: '<path d="M12 3l7 3v5c0 5-3.5 8.5-7 10-3.5-1.5-7-5-7-10V6l7-3z"/>',
    srv: '<path d="M13 2 3 14h9l-1 8 10-12h-9l1-8z"/>',
    blk: '<rect x="4" y="4" width="6" height="16" rx="2"/><rect x="14" y="4" width="6" height="16" rx="2"/>'
  };
  const roleIconSvg = (k, sz = 16) => ROLE_ICON_PATHS[k] ? `<svg class="role-ic" width="${sz}" height="${sz}" viewBox="0 0 24 24" aria-hidden="true">${ROLE_ICON_PATHS[k]}</svg>` : "";
  const roleBadgeHtml = (k, cfg, cls = "") => `<span class="role-badge${cls ? " " + cls : ""}" style="background:${cfg.color};" title="${esc(cfg.label)}">${roleIconSvg(k, cls.includes("sm") ? 13 : 16)}</span>`;

  const ROLE_ORDER = ["spiker", "setter", "libero", "srv", "blk"];
  const ROLE_CFG = {
    spiker: {
      label: "Spiker", short: "SPK", advTab: "spiker", color: "var(--role-spiker)", ink: "var(--role-spiker)", src: roleSpikers,
      eff: r => (100 * r.sum_epa) / (r.att + 40),
      gridCols: "minmax(180px,1.6fr) repeat(5, minmax(66px,0.65fr))",
      desc: "Qualified Spikers (min 750 rallies, 200 swings). 100 is an average spiker (+15 per tier above average).",
      primaryStat: r => `${fmt(r.kill_pct, 1)}% kills`,
      detail: r => `${r.att.toLocaleString()} swings · ${fmt(r.att_share, 1)}% of their touches · ${fmt(r.err_pct, 1)}% errors`,
      tip: "How well this player scores on spikes and tips.",
      sub: r => `${r.is_primary ? "Primary" : "Hybrid"} · ${r.att.toLocaleString()} swings (${plur(r.spk, "spike")}, ${plur(r.tip, "tip")})`,
      podiumStat: r => `${fmt(r.kill_pct, 1)}% kills · ${fmt(r.err_pct, 1)}% err`,
      cols: [
        { lbl: "Spiker Eff", sortKey: "eff", norm: "spiker", tip: "Overall attacking rating across spikes and tips (100 = qualified spiker average, ~117+ = Elite)", val: (r, eff) => fmtNorm(eff, SIMPLE_NORM.spiker), main: true },
        { lbl: "Kill %", sortKey: "kill_pct", tip: "How often a swing scores a point", val: r => fmt(r.kill_pct, 1) + "%" },
        { lbl: "Error %", sortKey: "err_pct", asc: true, tip: "How often a swing goes out, hits the net, or gets blocked for a point loss (lower is better)", val: r => fmt(r.err_pct, 1) + "%" },
        { lbl: "Kills / 100R", sortKey: "kills_100r", sortVal: r => r.att_per_r * r.kill_pct, tip: "Attack kills scored per 100 rallies played (combines volume and finishing)", val: r => fmt(r.att_per_r * r.kill_pct, 1) },
        { lbl: "Kill-Err %", sortKey: "true_hit", tip: "Kills minus errors per swing (can be negative; same math as Setter Kill-Err %)", val: r => fmtPct(r.true_hit, 1, true) }
      ]
    },
    setter: {
      label: "Setter", short: "SET", advTab: "setter", color: "var(--role-setter)", ink: "var(--role-setter)", src: roleSetters,
      eff: r => r.s_eff,
      gridCols: "minmax(180px,1.6fr) repeat(5, minmax(70px,0.68fr))",
      desc: "Qualified Setters (min 600 rallies, 300 sets). 100 is an average setter (+15 per tier above average).",
      primaryStat: r => `${fmt(r.att_pct, 1)}% attackable`,
      detail: r => `${r.act.toLocaleString()} sets · ${fmt(r.set_share, 1)}% of their touches · ${fmt(r.err_pct, 1)}% errors`,
      tip: "How often sets give teammates clean swings that turn into points.",
      sub: r => `${r.is_primary ? "Primary" : "Spot"} · ${r.act.toLocaleString()} sets${r.dumps ? ` (${plur(r.dumps, "dump")})` : ""}`,
      podiumStat: r => `${fmt(r.att_pct, 1)}% attackable · ${fmtPct(r.tm_hit, 1, true)} kill-err`,
      cols: [
        { lbl: "Setter Eff", sortKey: "eff", norm: "setter", tip: "Overall setting rating combining clean sets and 2nd-touch offense (100 = qualified setter average, ~117+ = Elite)", val: (r, eff) => fmtNorm(eff, SIMPLE_NORM.setter), main: true },
        { lbl: "Attackable %", sortKey: "att_pct", tip: "How often a set gives a teammate a clean swing (or puts up a live 2nd-touch attack)", val: r => fmt(r.att_pct, 1) + "%" },
        { lbl: "Kill-Err %", sortKey: "tm_hit", tip: "After this setter's sets: teammate kills minus errors per swing (can be negative; bad sets lead to blocks and errors)", val: r => fmtPct(r.tm_hit, 1, true) },
        { lbl: "Dump Win %", sortKey: "dump_win_pct", sortVal: r => r.dumps >= 15 ? r.dump_win_pct : null, tip: "How often a setter's surprise attack, tip, or dump wins the point right away (min 15 tries; count shown under name)", val: r => (r.dumps >= 15 && r.dump_win_pct !== null) ? fmt(r.dump_win_pct, 1) + "%" : "-" },
        { lbl: "Set %", sortKey: "set_share", tip: "Percent of this player's own touches spent setting or attacking on the 2nd touch", val: r => fmt(r.set_share, 1) + "%" }
      ]
    },
    libero: {
      label: "Libero", short: "LIB", advTab: "libero", color: "var(--role-libero)", ink: "var(--role-libero-ink)", src: roleLiberos,
      eff: getLiberoEff,
      gridCols: "minmax(180px,1.5fr) repeat(5, minmax(74px,0.7fr))",
      desc: "Qualified Liberos (min 750 rallies, 200 passes). 100 is an average libero; higher means more tough serves and spikes saved and passed cleanly.",
      primaryStat: r => `${fmt(r.in_sys, 1)}% pass-to-attack`,
      detail: r => `${r.fc_n.toLocaleString()} passes (${r.sr_n} rec, ${r.dig_n} digs) · ${fmt(r.fc_share, 1)}% of their touches · ${fmt(r.err_pct, 1)}% errors`,
      tip: "How many more tough serves and spikes this player keeps alive and playable than an average defender.",
      sub: r => `${r.is_primary ? "Primary" : "Hybrid"} · ${r.fc_n.toLocaleString()} passes (${r.sr_n} rec, ${r.dig_n} digs)`,
      podiumStat: r => `${fmt(r.in_sys, 1)}% to attack · ${fmt(r.err_pct, 1)}% err`,
      cols: [
        { lbl: "Libero Eff", sortKey: "eff", norm: "libero", tip: "Overall defense rating combining serve passing, spike digging, and chasing down balls others drop (100 = qualified libero average, ~117+ = Elite)", val: (r, eff) => fmtNorm(eff, SIMPLE_NORM.libero), main: true },
        { lbl: "Receives", sortKey: "sr_eff", norm: "sr", tip: "Serve passing vs. an average qualified libero facing the same serves (100 = average). Getting to tough serves and keeping them playable both help.", val: r => fmtNorm(r.sr_eff, SIMPLE_NORM.sr) },
        { lbl: "Digs", sortKey: "dig_eff", norm: "dig", tip: "Digging spikes and tips vs. an average qualified libero facing the same hits (100 = average). Rewards hard digs and saves others let drop.", val: r => fmtNorm(r.dig_eff, SIMPLE_NORM.dig) },
        { lbl: "Pass-to-Attack %", sortKey: "in_sys", tip: "How often a pass or dig leads directly to a teammate's attack or dump (excludes tips, bumps, free balls, and overpasses)", val: r => fmt(r.in_sys, 1) + "%" },
        { lbl: "Error %", sortKey: "err_pct", asc: true, tip: "How often a pass or dig loses the point right away (lower is better)", val: r => fmt(r.err_pct, 1) + "%" }
      ]
    },
    srv: {
      label: "Server", short: "SRV", advTab: "specialists", color: "var(--role-server)", ink: "var(--role-server)", src: specServers,
      eff: r => r.srv_rapm ?? ((100 * r.sum_d) / (r.n + 40)),
      gridCols: "minmax(180px,1.6fr) repeat(5, minmax(66px,0.65fr))",
      desc: "Qualified Servers (min 300 rallies, 35 serves). 100 is an average server, adjusted for opponent receiver strength.",
      primaryStat: r => `${fmt(r.ace_pct, 1)}% aces · ${r.disrupt_pct !== null ? fmt(r.disrupt_pct, 0) + "% disrupt" : "-"}`,
      detail: r => `${r.n.toLocaleString()} serves (${r.jmp_n} jump, ${r.flt_n} float) · ${fmt(r.err_pct, 1)}% faults`,
      tip: "How well this player disrupts passers and scores aces against the receivers they face.",
      sub: r => `${r.n.toLocaleString()} serves (${r.jmp_n} jump, ${r.flt_n} float)`,
      podiumStat: r => `${fmt(r.ace_pct, 1)}% aces · ${r.disrupt_pct !== null ? fmt(r.disrupt_pct, 0) + "% disr" : "-"}`,
      cols: [
        { lbl: "Serve Eff", sortKey: "eff", norm: "srv", tip: "Overall serving rating balancing aces, faults, and passing disruption, adjusted for receiver strength (100 = qualified server average, ~117+ = Elite)", val: (r, eff) => fmtNorm(eff, SIMPLE_NORM.srv), main: true },
        { lbl: "Disrupt", sortKey: "disr_rapm", norm: "disr", tip: "How strongly received serves knock passing off balance, excluding aces and faults (100 = average)", val: r => fmtNorm(r.disr_rapm, SIMPLE_NORM.disr) },
        { lbl: "Disrupt %", sortKey: "disrupt_pct", tip: "How often a received serve breaks a clean pass and set", val: r => r.disrupt_pct !== null ? fmt(r.disrupt_pct, 1) + "%" : "-" },
        { lbl: "Ace %", sortKey: "ace_pct", tip: "How often a serve scores an ace or forces an unplayable pass", val: r => fmt(r.ace_pct, 1) + "%" },
        { lbl: "Fault %", sortKey: "err_pct", asc: true, tip: "How often a serve goes out or into the net (lower is better)", val: r => fmt(r.err_pct, 1) + "%" }
      ]
    },
    blk: {
      label: "Blocker", short: "BLK", advTab: "specialists", color: "var(--role-blocker)", ink: "var(--role-blocker)", src: specBlockers,
      eff: r => (100 * r.sum_d) / (r.n + BLK_EFF_SHRINK),
      gridCols: "minmax(180px,1.6fr) repeat(4, minmax(72px,0.75fr))",
      desc: "Qualified Blockers (min 250 rallies, 50 blocks). 100 is an average blocker (+15 per tier above average).",
      primaryStat: r => `${fmt(r.stuff_pct, 1)}% stuff blocks`,
      detail: r => `${r.n.toLocaleString()} blocks · ${fmt(r.inplay_pct, 1)}% kept in play`,
      tip: "How well this player stuffs spikes or slows them down for defenders.",
      sub: r => `${r.n.toLocaleString()} blocks across ${r.rallies.toLocaleString()} rallies`,
      podiumStat: r => `${fmt(r.stuff_pct, 1)}% stuff`,
      cols: [
        { lbl: "Block Eff", sortKey: "eff", norm: "blk", tip: "Blocking rating for stuffing swings or slowing balls down at the net (100 = qualified blocker average, ~117+ = Elite)", val: (r, eff) => fmtNorm(eff, SIMPLE_NORM.blk), main: true },
        { lbl: "Blocks / 100R", sortKey: "blk_100r", sortVal: r => (100 * r.n) / Math.max(1, r.rallies), tip: "Blocks touched per 100 block-tracked rallies played", val: r => fmt((100 * r.n) / Math.max(1, r.rallies), 1) },
        { lbl: "Stuff %", sortKey: "stuff_pct", tip: "How often a block wins the point right away", val: r => fmt(r.stuff_pct, 1) + "%" },
        { lbl: "Error %", sortKey: "err_pct", asc: true, tip: "How often a block gets hit out of bounds or loses the point right away (lower is better)", val: r => fmt(r.err_pct, 1) + "%" }
      ]
    }
  };

  const ROLE_STORE = {};
  ROLE_ORDER.forEach(k => {
    const cfg = ROLE_CFG[k];
    const sorted = [...cfg.src].filter(r => r.qualified && !isBlacklistedRow(r)).sort((a, b) => cfg.eff(b) - cfg.eff(a));
    ROLE_STORE[k] = {
      sorted,
      vals: sortedNums(sorted.map(cfg.eff)),
      byMmr: new Map(cfg.src.filter(r => r.mmr_idx >= 0).map(r => [r.mmr_idx, r])),
      byKey: new Map(cfg.src.map(r => [pKey(r.name, r.id), r])),
      rankByKey: new Map(sorted.map((r, i) => [pKey(r.name, r.id), i + 1]))
    };
  });
  const sQualVpmVals = sortedNums(qualPlayers.map(p => p.vpm)), sQualOVpmVals = sortedNums(qualPlayers.map(p => p.o_vpm));
  const sQualDVpmVals = sortedNums(qualPlayers.map(p => p.d_vpm)), sQualEpaVals = sortedNums(qualPlayers.map(p => p.v_eff));
  const SIMPLE_NORM = {
    spiker: fitNormStats(ROLE_STORE.spiker.vals), setter: fitNormStats(ROLE_STORE.setter.vals),
    libero: fitNormStats(ROLE_STORE.libero.vals), srv: fitNormStats(ROLE_STORE.srv.vals), blk: fitNormStats(ROLE_STORE.blk.vals),
    sr: fitNormStats(ROLE_STORE.libero.sorted.map(r => r.sr_eff)), dig: fitNormStats(ROLE_STORE.libero.sorted.map(r => r.dig_eff)),
    disr: fitNormStats(ROLE_STORE.srv.sorted.map(r => r.disr_rapm)), srv_sp: fitNormStats(ROLE_STORE.srv.sorted.map(r => (100 * r.sum_d) / (r.n + 40))),
    set_leg: fitNormStats(ROLE_STORE.setter.sorted.map(r => r.s_eff_legacy)), lib_h1: fitNormStats(ROLE_STORE.libero.sorted.map(r => r.h1_scaled)),
    vpm: fitNormStats(sQualVpmVals), epa: fitNormStats(sQualEpaVals)
  };
  const sMmrPool = eligibleMmrPlayers.filter(m => m.gp >= 3);
  const sMmrVals = sortedNums((sMmrPool.length >= 10 ? sMmrPool : eligibleMmrPlayers).map(m => m.bt_mmr));
  const sBoxPool = players.filter(p => p.box_r && p.box_m >= 10);
  const sBoxRef = sBoxPool.length >= 10 ? sBoxPool : players.filter(p => p.box_r && p.box_m >= 5);
  const sBoxPtsVals = sortedNums(sBoxRef.map(p => p.box_r.pts));
  const sBoxDigVals = sortedNums(sBoxRef.map(p => p.box_r.dig));
  const sBoxSetVals = sortedNums(sBoxRef.map(p => p.box_r.set));
  const sBoxBlkVals = sortedNums(sBoxRef.map(p => p.box_r.blk));

  function teamPillLabel(teamIdxs, preferIdx) {
    const humans = teamIdxs.filter(x => x >= 0 && mmrPlayers[x]);
    if (!humans.length) return "[CPU]";
    const leadIdx = (preferIdx >= 0 && humans.includes(preferIdx)) ? preferIdx : humans[0];
    const extra = teamIdxs.length - 1;
    return extra > 0 ? `${mmrPlayers[leadIdx].name} + ${extra}` : mmrPlayers[leadIdx].name;
  }

  function getTop3RoleBadges(key) {
    return ["spiker", "setter", "libero"]
      .map(role => ({ role, label: ROLE_CFG[role].label, rk: ROLE_STORE[role].rankByKey.get(key), color: ROLE_CFG[role].color, ink: ROLE_CFG[role].ink }))
      .filter(x => x.rk && x.rk <= 3)
      .sort((a, b) => a.rk - b.rk);
  }

  function roleTagsHtml(badges) {
    if (!badges || !badges.length) return "";
    return `<span class="s-role-tags">${badges.map(b =>
      `<span class="s-role-tag" style="color:${b.ink};"><span class="s-role-dot" style="background:${b.color};"></span>#${b.rk} ${esc(b.label)}</span>`
    ).join("")}</span>`;
  }

  const initCmpA = (hasPbp && players[state.cmpA] && players[state.cmpA].mmr_idx >= 0)
    ? players[state.cmpA].mmr_idx
    : (defaultMmrPlayer ? defaultMmrPlayer.idx : 0);
  const initCmpB = (hasPbp && players[state.cmpB] && players[state.cmpB].mmr_idx >= 0)
    ? players[state.cmpB].mmr_idx
    : (mmrPlayers.length > 1 ? (mmrPlayers[0].idx === initCmpA ? mmrPlayers[1].idx : mmrPlayers[0].idx) : 0);

  const RECENT_MATCHES_DEFAULT = 3;
  const RECENT_MATCHES_STEP = 6;
  Object.assign(state, {
    viewMode: "simple",
    simpleTab: hasPbp ? "home" : "player",
    simpleRole: "spiker",
    simpleLbMode: hasPbp ? "impact" : "mmr",
    simpleLbSort: { key: "vpm", dir: -1 },
    simpleLbLimit: 15,
    simpleRoleSort: { key: "eff", dir: -1 },
    simpleRoleLimit: 15,
    simpleRoleSearch: "",
    simpleRecentLimit: RECENT_MATCHES_DEFAULT,
    simplePbpOnlyIdx: -1,
    simpleMatchLimit: 10,
    simpleCmpA: initCmpA,
    simpleCmpB: initCmpB,
    pcTab: "matches",
    pcOvScope: "all",
    pcModeFilter: "all",
    pcPage: 1,
    pcExpandedGame: -1
  });

  function getSimpleSkillsByKey(key, mmrIdx = -1) {
    if (!hasPbp || !key) return [];
    return ROLE_ORDER.map(k => {
      const cfg = ROLE_CFG[k], st = ROLE_STORE[k];
      const rec = st.byKey.get(key) || (mmrIdx >= 0 ? st.byMmr.get(mmrIdx) : null);
      if (!rec) return null;
      const eff = cfg.eff(rec), pct = sPct(eff, st.vals), norm = normScore(eff, SIMPLE_NORM[k]);
      return {
        key: k, label: cfg.label, short: cfg.short, advTab: cfg.advTab, eff, norm, pct, tier: sTier(pct), qualified: rec.qualified,
        rk: st.rankByKey.get(key) || null, poolN: st.sorted.length, color: cfg.color, ink: cfg.ink,
        primaryStat: cfg.primaryStat(rec), detail: cfg.detail(rec), tip: cfg.tip
      };
    }).filter(Boolean).sort((a, b) => (b.qualified - a.qualified) || ((b.norm ?? -1e9) - (a.norm ?? -1e9)) || (b.pct - a.pct));
  }

  function getSimpleSkills(mmrIdx) {
    if (!hasPbp || mmrIdx < 0 || !mmrPlayers[mmrIdx]) return [];
    const pl = mmrPlayers[mmrIdx];
    return getSimpleSkillsByKey(pKey(pl.name, pl.id), mmrIdx);
  }

  function isPartialPbp(pl, pbp) {
    return !!(pbp && pbp.qualified && pl.gp > 0 && pbp.pbp_s > 0 && pbp.pbp_s < pl.gp * 0.4);
  }

  function renderBoxProfileHtml(pbp) {
    if (!pbp || !pbp.box_r || pbp.box_m < 3) return "";
    const br = pbp.box_r;
    const rows = [
      {
        lbl: `Scoring (${pbp.box_m}g box)`, color: "var(--role-spiker)", pct: sPct(br.pts, sBoxPtsVals),
        meta: `${fmt(br.pts, 1)} pts / 100R`,
        detail: `${fmt(br.spk, 1)} spk · ${fmt(br.blk, 1)} blk · ${fmt(br.ace, 1)} ace per 100 rallies`
      }
    ];
    if (br.set >= 15 || br.ast >= 5) {
      rows.push({
        lbl: `Setting (${pbp.box_m}g box)`, color: "var(--role-setter)", pct: sPct(br.set, sBoxSetVals),
        meta: `${fmt(br.set, 1)} set / 100R`,
        detail: `${fmt(br.ast, 1)} ast · ${fmt(br.blk, 1)} blk per 100 rallies`
      });
    } else if (br.blk >= 5) {
      rows.push({
        lbl: `Blocking (${pbp.box_m}g box)`, color: "var(--role-blocker)", pct: sPct(br.blk, sBoxBlkVals),
        meta: `${fmt(br.blk, 1)} blk / 100R`,
        detail: `${fmt(br.pts, 1)} pts · ${fmt(br.dig, 1)} dig per 100 rallies`
      });
    }
    rows.push({
      lbl: `Defense (${pbp.box_m}g box)`, color: "var(--role-libero)", ink: "var(--role-libero-ink)", pct: sPct(br.dig, sBoxDigVals),
      meta: `${fmt(br.dig, 1)} dig / 100R`,
      detail: `${fmt(br.rcv, 1)} rcv · ${fmt(br.blk, 1)} blk per 100 rallies`
    });
    const summary = `Box averages (${pbp.box_m} games, /100R): ${fmt(br.pts, 1)} pts · ${fmt(br.spk, 1)} spk · ${fmt(br.blk, 1)} blk · ${fmt(br.dig, 1)} dig · ${fmt(br.rcv, 1)} rcv · ${fmt(br.set, 1)} set · ${fmt(br.ast, 1)} ast · ${fmt(br.ace, 1)} ace`;
    return rows.map(r => `<div class="s-skill-item">
      <div class="s-skill-top"><span class="s-skill-lbl" style="color:${r.ink || r.color};">${esc(r.lbl)}</span><span class="s-skill-meta">${esc(r.meta)} · <b style="color:var(--ink);">${sOrd(r.pct)} pct</b></span></div>
      <div class="s-bar-track"><div class="s-bar-fill" style="width:${r.pct}%;background:${r.color};"></div></div>
      <div class="muted">${esc(r.detail)}</div>
    </div>`).join("") + `<p class="muted" style="margin:6px 0 10px;">${esc(summary)}</p>`;
  }

  function buildPlayerTakeaway(pl, pbp, skills) {
    if (pl && pl.is_blacklisted) return `Blacklisted for ${(pl.blacklist_reason || "cheating").toLowerCase()} and stripped from all rankings and leaderboards.`;
    const parts = [];
    const partial = isPartialPbp(pl, pbp);
    if (pbp && pbp.qualified && !partial) {
      const vpmRk = defRankMap.get(pbp.name + pbp.id) || 0;
      parts.push(`Ranked #${vpmRk} of ${qualPlayers.length} overall (Volleyball Plus-Minus ${fmt(pbp.vpm, 1, true)}) across ${pbp.rallies.toLocaleString()} rallies (${Math.round(pl.win_pct)}% win rate across ${pl.gp} games).`);
    } else {
      parts.push(`Ranked #${pl.rank} of ${mmrPlayers.length} players (${Math.round(pl.bt_mmr).toLocaleString()} Skill Rating, ${Math.round(pl.win_pct)}% win rate across ${pl.gp} games).`);
      if (pbp && pbp.box_r && pbp.box_m >= 3) {
        const br = pbp.box_r;
        const mainBox = (br.set >= 20)
          ? `${fmt(br.set, 1)} set, ${fmt(br.ast, 1)} ast, ${fmt(br.pts, 1)} pts`
          : `${fmt(br.pts, 1)} pts, ${fmt(br.spk, 1)} spk, ${fmt(br.dig, 1)} dig`;
        parts.push(`Box score (${pbp.box_m} games): ${mainBox} / 100R.`);
      }
      if (pbp && pbp.qualified) {
        const seTxt = pbp.vpm_se != null ? ` ±${fmt(pbp.vpm_se, 1)}` : "";
        parts.push(`Play-by-play telemetry covers ${pbp.pbp_s} of ${pl.gp} games (${pbp.rallies.toLocaleString()} rallies · VPM ${fmt(pbp.vpm, 1, true)}${seTxt}).`);
      }
    }
    if (!partial) {
      const qualSkills = skills.filter(s => s.qualified);
      const best = qualSkills.length ? qualSkills : skills;
      if (best.length >= 2) {
        const r0 = best[0].rk && best[0].rk <= 3 ? ` (#${best[0].rk})` : "";
        const r1 = best[1].rk && best[1].rk <= 3 ? ` (#${best[1].rk})` : "";
        parts.push(`Top roles: ${best[0].label}${r0} (${best[0].primaryStat}) and ${best[1].label}${r1} (${best[1].primaryStat}).`);
      } else if (best.length === 1) {
        const r0 = best[0].rk && best[0].rk <= 3 ? ` (#${best[0].rk})` : "";
        parts.push(`Primary role: ${best[0].label}${r0} (${best[0].primaryStat}).`);
      }
    }
    if (pl.cur_streak >= 3) parts.push(`Currently on a ${pl.cur_streak}-game win streak.`);
    else if (pl.cur_streak <= -3) parts.push(`On a ${Math.abs(pl.cur_streak)}-game losing streak.`);
    return parts.join(" ");
  }

  function upsellHtml(msg, btnText, targetAdvTab) {
    return `<div class="s-upsell"><span>${esc(msg)}</span><button type="button" class="btn btn-sm" data-go-adv="${esc(targetAdvTab)}">${esc(btnText)}</button></div>`;
  }

  function bindUpsellButtons(root) {
    root.querySelectorAll("[data-go-adv]").forEach(btn => btn.addEventListener("click", () => setViewMode("advanced", { targetTab: btn.dataset.goAdv })));
  }

  function syncPlayerNameLinks(container) {
    container.querySelectorAll("[data-open-mmr]").forEach(node => {
      node.addEventListener("click", e => { e.stopPropagation(); openSimplePlayer(Number(node.dataset.openMmr)); });
    });
  }

  function openRoleRowOrProfile(r, advTab) {
    if (r.mmr_idx >= 0) { openSimplePlayer(r.mmr_idx); return; }
    const p = pbpByKey.get(pKey(r.name, r.id));
    if (p) { openSimplePbpPlayer(p.idx); return; }
    setViewMode("advanced", { targetTab: advTab });
  }

  // HOME TAB
  function renderSimpleHome() {
    if (!hasPbp) { renderSimplePlayer(); return; }
    if (typeof renderHomePinCard === "function") renderHomePinCard();
    const topPlayer = qualPlayers.find(p => defRankMap.get(p.name + p.id) === 1) || qualPlayers[0];
    const topRole = role => ROLE_STORE[role].sorted[0];
    const bSpk = topRole("spiker"), bSet = topRole("setter"), bLib = topRole("libero");

    const kpiCards = [
      topPlayer ? {
        hero: true, badge: "#1", lbl: "overall player", color: "", ink: "",
        val: topPlayer.name, name: topPlayer.name, id: topPlayer.id,
        sub: `${fmt(topPlayer.vpm, 1, true)} VPM · ${Math.round(topPlayer.mmr_gp ? (100 * topPlayer.mmr_w / topPlayer.mmr_gp) : 0)}% win rate`,
        tip: "Highest Volleyball Plus-Minus across qualified players",
        mmr_idx: topPlayer.mmr_idx, advTab: "scatter"
      } : null,
      bSpk ? {
        roleKey: "spiker", badge: ROLE_CFG.spiker.short, lbl: "#1 spiker", color: ROLE_CFG.spiker.color, ink: ROLE_CFG.spiker.ink,
        val: bSpk.name, name: bSpk.name, id: bSpk.id,
        sub: `${fmt(bSpk.kill_pct, 1)}% kills · ${fmt(bSpk.err_pct, 1)}% err · ${bSpk.att.toLocaleString()} swings`,
        tip: "Top qualified Spiker by attacking impact",
        mmr_idx: bSpk.mmr_idx, advTab: "spiker"
      } : null,
      bSet ? {
        roleKey: "setter", badge: ROLE_CFG.setter.short, lbl: "#1 setter", color: ROLE_CFG.setter.color, ink: ROLE_CFG.setter.ink,
        val: bSet.name, name: bSet.name, id: bSet.id,
        sub: `${fmt(bSet.att_pct, 1)}% attackable · ${fmt(bSet.set_share, 1)}% of their touches`,
        tip: "Top qualified Setter by setting impact",
        mmr_idx: bSet.mmr_idx, advTab: "setter"
      } : null,
      bLib ? {
        roleKey: "libero", badge: ROLE_CFG.libero.short, lbl: "#1 libero", color: ROLE_CFG.libero.color, ink: ROLE_CFG.libero.ink,
        val: bLib.name, name: bLib.name, id: bLib.id,
        sub: `${fmt(bLib.in_sys, 1)}% pass-to-attack · ${fmt(bLib.err_pct, 1)}% errors`,
        tip: "Top qualified Libero by passing and digging impact",
        mmr_idx: bLib.mmr_idx, advTab: "libero"
      } : null
    ].filter(Boolean);

    const kpiEl = document.getElementById("s-home-kpis");
    kpiEl.innerHTML = kpiCards.map((c, i) => {
      const kpiArt = typeof portraitUpperCutoutHtml === "function" ? portraitUpperCutoutHtml(c, "sk-kpi-upper") : "";
      return `
      <div class="${c.hero ? "s-hero-card" : "s-kpi-card is-clickable"}${kpiArt ? " has-portrait" : ""}" data-hkpi="${i}" role="button" tabindex="0" title="${esc(c.tip)}">
        ${c.hero ? VB_WATERMARK_SVG : ""}${kpiArt}
        <div class="s-kpi-head">
          ${c.hero ? `<span class="role-badge is-hero">${esc(c.badge)}</span>` : roleBadgeHtml(c.roleKey, ROLE_CFG[c.roleKey], "role-badge-sm")}
          <span class="s-kpi-lbl" style="${c.ink ? `color:${c.ink};` : ""}">${esc(c.lbl)}</span>
        </div>
        <div class="s-kpi-val">${esc(c.val)}</div>
        <div class="s-kpi-sub">${esc(c.sub)}</div>
      </div>`;
    }).join("");
    kpiEl.querySelectorAll("[data-hkpi]").forEach(el => {
      const c = kpiCards[Number(el.dataset.hkpi)];
      if (c) {
        const act = () => openRoleRowOrProfile(c, c.advTab);
        el.addEventListener("click", act);
        bindKeyActivate(el, act);
      }
    });

    const hasRk = rankedMmrPlayers.length > 0 || rankedPlayers.length > 0;
    const useRkPbp = rankedPlayers.length >= 10;
    if (!hasRk && state.simpleLbMode === "ranked") state.simpleLbMode = "mmr";
    const btnImp = document.getElementById("s-lb-impact-btn");
    const btnMmr = document.getElementById("s-lb-mmr-btn");
    const btnRk = document.getElementById("s-lb-ranked-btn");
    const isImp = state.simpleLbMode === "impact";
    const isRk = hasRk && state.simpleLbMode === "ranked";
    btnImp.classList.toggle("is-active", isImp); btnImp.setAttribute("aria-pressed", String(isImp));
    btnMmr.classList.toggle("is-active", !isImp && !isRk); btnMmr.setAttribute("aria-pressed", String(!isImp && !isRk));
    if (btnRk) {
      btnRk.classList.toggle("hidden", !hasRk);
      btnRk.classList.toggle("is-active", isRk); btnRk.setAttribute("aria-pressed", String(isRk));
    }

    const noteEl = document.getElementById("s-lb-note");
    const lbList = document.getElementById("s-lb-list");
    const moreWrap = document.getElementById("s-lb-more-wrap");
    let lbTotal = mmrPlayers.length;

    if (isImp || (isRk && useRkPbp)) {
      const lbCols = [
        { key: "vpm", lbl: "vpm", name: "Volleyball Plus-Minus", tip: "Expected team scoring margin per 100 rallies above average (Offense + Defense = VPM)" },
        { key: "o_vpm", lbl: "offense", name: "Offense (O-VPM)", tip: "Offensive points added per 100 rallies above average" },
        { key: "d_vpm", lbl: "defense", name: "Defense (D-VPM)", tip: "Defensive points added per 100 rallies above average" },
        { key: "v_eff", lbl: "per-touch", name: "Per-Touch Rating", tip: "Play-by-play per-touch impact (EPA per 100 touches) on the shared 100 scale (100 = qualified average, ~117+ = Elite)" },
        { key: "bt_mmr", lbl: "mmr", name: "Skill Rating (MMR)", tip: "Overall win-loss Skill Rating across verified matches (1500 = average)" }
      ];
      const sk = state.simpleLbSort.key, sd = state.simpleLbSort.dir;
      const sortMeta = lbCols.find(c => c.key === sk) || lbCols[0];
      const srcPool = isRk ? rankedPlayers.filter(p => !p.is_blacklisted) : qualPlayers;
      const qualSorted = [...srcPool].sort((a, b) => {
        const va = a[sortMeta.key], vb = b[sortMeta.key];
        const na = va == null || Number.isNaN(va), nb = vb == null || Number.isNaN(vb);
        if (na && nb) return b.vpm - a.vpm;
        if (na) return 1;
        if (nb) return -1;
        return (va - vb) * sd || (b.vpm - a.vpm);
      });
      lbTotal = qualSorted.length;
      const dups = dupNameSet(qualSorted);
      const rkSince = SITE_DATA.meta.ranked_date_min ? ` since ${SITE_DATA.meta.ranked_date_min}` : "";
      noteEl.textContent = isRk
        ? `Ranked ${sortMeta.name} across ${lbTotal.toLocaleString()} qualified players (${Number(SITE_DATA.meta.ranked_pbp_rallies || 0).toLocaleString()} rallies${rkSince})`
        : `Ranked by ${sortMeta.name} across ${lbTotal.toLocaleString()} qualified players (min 100 rallies)`;
      lbList.classList.add("has-grid-head");
      const headHtml = `<div class="s-lb-head"><span>player</span>${lbCols.map(c => {
        const ariaSort = sortMeta.key === c.key ? (sd < 0 ? "descending" : "ascending") : "none";
        return `<button type="button" class="s-sort-hdr ${sortMeta.key === c.key ? "is-active" : ""}" data-lbsort="${c.key}" aria-sort="${ariaSort}" title="${esc(c.tip)}">${esc(c.lbl)}${sortMeta.key === c.key ? (sd < 0 ? " ▼" : " ▲") : ""}</button>`;
      }).join("")}</div>`;
      const rowsHtml = qualSorted.slice(0, state.simpleLbLimit).map((p, idx) => {
        const m = isRk ? (p.bt_mmr !== null ? { w: p.mmr_w, l: p.mmr_l, win_pct: p.mmr_gp ? 100 * p.mmr_w / p.mmr_gp : 0, bt_mmr: p.bt_mmr } : null) : (p.mmr_idx >= 0 ? mmrPlayers[p.mmr_idx] : null);
        const badges = getTop3RoleBadges(pKey(p.name, p.id));
        const recStr = m ? `${m.w}-${m.l} (${Math.round(m.win_pct)}%) · ${p.rallies.toLocaleString()}R` : `${p.rallies.toLocaleString()} rallies · PBP only`;
        const vpmPill = normValuePillHtml(p.vpm, SIMPLE_NORM.vpm, fmt(p.vpm, 1, true));
        const ptPill = normPillHtml(p.v_eff, SIMPLE_NORM.epa);
        const mmrTxt = m ? Math.round(m.bt_mmr).toLocaleString() : "-";
        return `<button type="button" class="s-row s-lb-row" data-midx="${p.mmr_idx}" data-pidx="${p.idx}" title="Open ${esc(p.name)}'s Player Card">
          <div class="s-row-left">
            ${rankBadgeHtml(idx + 1)}
            <div class="s-row-main">
              <div class="s-row-title-line"><span class="s-row-title${isSupporterRow(p) ? " is-supporter" : (isContributorRow(p) ? " is-contributor" : "")}">${esc(p.name)}</span>${typeof portraitHeadChipHtml === "function" ? portraitHeadChipHtml(p) : ""}${supporterMarkHtml(p)}${contributorMarkHtml(p)}${dupTagHtml(dups, p)}${roleTagsHtml(badges)}</div>
              <span class="s-row-sub">${esc(recStr)}</span>
            </div>
          </div>
          <span class="s-lb-col is-main">${vpmPill}</span>
          <span class="s-lb-col">${fmt(p.o_vpm, 1, true)}</span>
          <span class="s-lb-col">${fmt(p.d_vpm, 1, true)}</span>
          <span class="s-lb-col">${ptPill}</span>
          <span class="s-lb-col muted">${esc(mmrTxt)}</span>
          <div class="s-lb-metrics-mob"><span>VPM ${vpmPill}</span><span>O/D <b>${fmt(p.o_vpm, 1, true)} / ${fmt(p.d_vpm, 1, true)}</b></span><span>Per-Touch ${ptPill}</span>${m ? `<span>MMR <b>${esc(mmrTxt)}</b></span>` : ""}</div>
        </button>`;
      }).join("");
      lbList.innerHTML = headHtml + rowsHtml;
      lbList.querySelectorAll("[data-lbsort]").forEach(btn => btn.addEventListener("click", () => {
        const k = btn.dataset.lbsort;
        state.simpleLbSort = state.simpleLbSort.key === k ? { key: k, dir: -state.simpleLbSort.dir } : { key: k, dir: -1 };
        renderSimpleHome();
      }));
      lbList.querySelectorAll("[data-midx]").forEach(btn => btn.addEventListener("click", () => {
        const midx = Number(btn.dataset.midx), pidx = Number(btn.dataset.pidx);
        if (isRk) state.pcOvScope = "ranked";
        if (midx >= 0) openSimplePlayer(midx);
        else if (!isRk) openSimplePbpPlayer(pidx);
      }));
    } else {
      const rkMinGp = rankedMmrPlayers.filter(m => !m.is_blacklisted && m.gp >= 5);
      const rkPool = rkMinGp.length >= 15 ? rkMinGp : rankedMmrPlayers.filter(m => !m.is_blacklisted);
      const pool = isRk ? rkPool : eligibleMmrPlayers;
      lbTotal = pool.length;
      const vals = isRk ? pool.map(m => m.bt_mmr).sort((a, b) => a - b) : sMmrVals;
      const dups = dupNameSet(pool);
      const rkSince = SITE_DATA.meta.ranked_date_min ? ` since ${SITE_DATA.meta.ranked_date_min}` : "";
      noteEl.textContent = isRk
        ? `Ranked Skill Rating${rkMinGp.length >= 15 ? " (min 5 games" : " (all"}${rkSince} · ${Number(SITE_DATA.meta.ranked_matches || 0).toLocaleString()} matches)`
        : `Ranked by Skill Rating across all ${eligibleMmrPlayers.length} online players`;
      lbList.classList.remove("has-grid-head");
      lbList.innerHTML = pool.slice(0, state.simpleLbLimit).map((m, idx) => {
        const pct = sPct(m.bt_mmr, vals);
        const badges = getTop3RoleBadges(pKey(m.name, m.id));
        const streakTxt = !isRk && Math.abs(m.cur_streak) >= 2 ? ` · ${fmtStreak(m.cur_streak)} streak` : "";
        return `<button type="button" class="s-row" data-midx="${m.idx}" title="Open ${esc(m.name)}'s Player Card">
          <div class="s-row-left">
            ${rankBadgeHtml(idx + 1)}
            <div class="s-row-main">
              <div class="s-row-title-line"><span class="s-row-title${isSupporterRow(m) ? " is-supporter" : (isContributorRow(m) ? " is-contributor" : "")}">${esc(m.name)}</span>${typeof portraitHeadChipHtml === "function" ? portraitHeadChipHtml(m) : ""}${supporterMarkHtml(m)}${contributorMarkHtml(m)}${dupTagHtml(dups, m)}${roleTagsHtml(badges)}</div>
              <span class="s-row-sub">${m.w}-${m.l} (${Math.round(m.win_pct)}% win rate)${streakTxt}</span>
            </div>
          </div>
          <div class="s-row-right">
            <span class="s-row-val">${Math.round(m.bt_mmr).toLocaleString()}</span>
            <div class="s-mini-bar"><div class="s-mini-fill" style="width:${pct}%;background:${sBarColor(pct)};"></div></div>
          </div>
        </button>`;
      }).join("");
      lbList.querySelectorAll("[data-midx]").forEach(btn => btn.addEventListener("click", () => {
        if (isRk) state.pcOvScope = "ranked";
        openSimplePlayer(Number(btn.dataset.midx));
      }));
    }
    const shownN = Math.min(lbTotal, state.simpleLbLimit);
    moreWrap.innerHTML = lbTotal > 15
      ? `<div class="s-lb-actions">${shownN < lbTotal ? `<button type="button" class="btn btn-sm" id="s-lb-more-btn">show more (showing ${shownN} of ${lbTotal})</button>` : ""}${state.simpleLbLimit > 15 ? `<button type="button" class="btn btn-sm btn-ghost" id="s-lb-collapse-btn">collapse to 15</button>` : ""}</div>`
      : "";
    const moreBtn = document.getElementById("s-lb-more-btn");
    if (moreBtn) moreBtn.addEventListener("click", () => { state.simpleLbLimit = Math.min(lbTotal, state.simpleLbLimit + 35); renderSimpleHome(); });
    const colBtn = document.getElementById("s-lb-collapse-btn");
    if (colBtn) colBtn.addEventListener("click", () => { state.simpleLbLimit = 15; renderSimpleHome(); });

    // Top 3 by role podiums
    const podiumKeys = ["spiker", "setter", "libero"].filter(k => ROLE_STORE[k].sorted.length);
    const specQuick = ["srv", "blk"].map(k => ({ key: k, top: ROLE_STORE[k].sorted[0] })).filter(x => x.top);
    const skEl = document.getElementById("s-skill-leaders");
    skEl.innerHTML = podiumKeys.map(k => {
      const cfg = ROLE_CFG[k];
      const rows = ROLE_STORE[k].sorted.slice(0, 3);
      return `<div class="s-podium-group">
        <div class="s-podium-hdr">
          <span class="s-podium-role-wrap">${roleBadgeHtml(k, cfg, "role-badge-sm")}<span class="s-podium-role" style="color:${cfg.ink};">${esc(cfg.label)}</span></span>
          <button type="button" class="quick-link" data-role-jump="${k}">all ${cfg.label.toLowerCase()}s</button>
        </div>
        ${rows.map((r, i) => `
          <button type="button" class="s-podium-row" data-pod-role="${k}" data-pod-i="${i}" title="Open ${esc(r.name)}'s Player Card">
            <span class="s-row-left" style="gap:8px;">
              <span style="min-width:18px;font-weight:800;color:${cfg.ink};font-variant-numeric:tabular-nums;">${i + 1}.</span>
              <span class="s-row-title${isSupporterRow(r) ? " is-supporter" : (isContributorRow(r) ? " is-contributor" : "")}" style="font-size:var(--text-sm);">${esc(r.name)}</span>${supporterMarkHtml(r)}${contributorMarkHtml(r)}
            </span>
            <span class="muted tabnum" style="flex-shrink:0;">${esc(cfg.podiumStat(r))}</span>
          </button>`).join("")}
      </div>`;
    }).join("") + (specQuick.length ? `<div class="s-podium-group">${specQuick.map(x => {
      const c = ROLE_CFG[x.key];
      return `<button type="button" class="s-podium-row" data-role-jump="${x.key}">
        <span class="s-row-left" style="gap:8px;">
          ${roleBadgeHtml(x.key, c, "role-badge-sm")}
          <span class="s-row-title" style="font-size:var(--text-sm);color:${c.ink};">#1 ${esc(c.label.toLowerCase())}</span>
        </span>
        <span class="muted tabnum">${esc(x.top.name)} · ${esc(c.podiumStat(x.top))}</span>
      </button>`;
    }).join("")}</div>` : "");

    skEl.querySelectorAll("[data-role-jump]").forEach(btn => btn.addEventListener("click", () => {
      state.simpleRole = btn.dataset.roleJump; state.simpleRoleSort = { key: "eff", dir: -1 }; state.simpleRoleLimit = 15; switchSimpleTab("roles");
    }));
    skEl.querySelectorAll("[data-pod-role]").forEach(btn => btn.addEventListener("click", () => {
      const k = btn.dataset.podRole, r = ROLE_STORE[k].sorted[Number(btn.dataset.podI)];
      if (r) openRoleRowOrProfile(r, ROLE_CFG[k].advTab);
    }));

    // Recent Matches feed (In-Game Scoreboard Motif)
    const mEl = document.getElementById("s-recent-matches");
    const recentEntries = IS_SPLIT_DATA
      ? RECENT_MATCHES.map(([mi, m]) => [mi, m])
      : SITE_DATA.matches.slice(-24).map((m, i, arr) => [SITE_DATA.matches.length - arr.length + i, m]);
    const maxRecent = recentEntries.length;
    const limRecent = Math.min(maxRecent, state.simpleRecentLimit);
    const shownRecent = limRecent > 0 ? recentEntries.slice(-limRecent).reverse() : [];
    mEl.innerHTML = shownRecent.map(([mi, m]) => {
      const [ts, mode, stage, sa, sb, wA, tA, tB, isRanked] = m;
      const winTeam = wA ? tA : tB, loseTeam = wA ? tB : tA;
      const wScore = wA ? sa : sb, lScore = wA ? sb : sa;
      const grades = MATCH_GRADES[String(mi)];
      const mvp = grades ? [...grades].filter(r => r[1] >= 0 && !isBlacklistedRow(r[1])).sort((a, b) => b[4] - a[4])[0] : null;
      const mvpName = mvp ? (typeof safeName === "function" ? safeName(mvp[0], "") : mvp[0]) : "";
      return `<button type="button" class="s-sb-match" data-match-i="${mi}" title="Open full match recap">
        <div class="s-sb-strip">
          <span class="s-pill-home">${esc(teamPillLabel(winTeam, mvp ? mvp[1] : -1))}</span>
          <span class="s-pill-score">${wScore} - ${lScore}</span>
          <span class="s-pill-away">${esc(teamPillLabel(loseTeam, -1))}</span>
        </div>
        <div class="s-sb-meta tabnum">
          <span class="row" style="gap:6px;">${isRanked ? `<span class="ranked-tag">ranked</span>` : ""}${esc(mode)} · ${esc(stage)} · ${esc(ts.slice(5))}</span>
          <span>${mvp ? `standout: ${esc(mvpName)}` : "view recap"}</span>
        </div>
      </button>`;
    }).join("");
    mEl.querySelectorAll("[data-match-i]").forEach(btn => btn.addEventListener("click", () => {
      if (typeof openMatchModal === "function") openMatchModal(Number(btn.dataset.matchI));
    }));
    const recMoreEl = document.getElementById("s-recent-more-wrap");
    if (recMoreEl) {
      recMoreEl.innerHTML = maxRecent > RECENT_MATCHES_DEFAULT
        ? `<div class="s-lb-actions">${limRecent < maxRecent ? `<button type="button" class="btn btn-sm" id="s-rec-more-btn">show more matches</button>` : ""}${limRecent > RECENT_MATCHES_DEFAULT ? `<button type="button" class="btn btn-sm btn-ghost" id="s-rec-less-btn">show ${RECENT_MATCHES_DEFAULT}</button>` : ""}</div>`
        : "";
      const rmB = document.getElementById("s-rec-more-btn"), rlB = document.getElementById("s-rec-less-btn");
      if (rmB) rmB.addEventListener("click", () => { state.simpleRecentLimit = Math.min(maxRecent, state.simpleRecentLimit + RECENT_MATCHES_STEP); renderSimpleHome(); });
      if (rlB) rlB.addEventListener("click", () => { state.simpleRecentLimit = RECENT_MATCHES_DEFAULT; renderSimpleHome(); });
    }
    renderSupportersPanel(
      document.getElementById("s-supporters-panel"),
      document.getElementById("s-supporters-list"),
      document.getElementById("s-supporters-count"),
      openSimplePlayer,
      openSimplePbpPlayer
    );

    const upEl = document.getElementById("s-home-upsell");
    upEl.innerHTML = upsellHtml("Want scatter charts, formula sliders, and full play-by-play data?", "switch to advanced", "scatter");
    bindUpsellButtons(upEl);
  }

  // ROLE LEADERS TAB (MULTI-METRIC PER ROLE)
  function renderSimpleRoles() {
    if (!hasPbp) return;
    if (!hasBlockers && state.simpleRole === "blk") state.simpleRole = "spiker";
    const roleKey = hasOwn(ROLE_CFG, state.simpleRole) ? state.simpleRole : "spiker";
    const cfg = ROLE_CFG[roleKey], st = ROLE_STORE[roleKey];
    document.querySelectorAll("#s-role-tabs [data-srole]").forEach(btn => {
      const on = btn.dataset.srole === roleKey;
      btn.classList.toggle("is-active", on);
      btn.setAttribute("aria-pressed", String(on));
    });
    document.getElementById("s-role-desc").textContent = cfg.desc;

    const q = state.simpleRoleSearch.trim().toLowerCase();
    const sortCol = cfg.cols.find(c => c.sortKey === state.simpleRoleSort.key) || cfg.cols[0];
    const sk = sortCol.sortKey;
    const sd = state.simpleRoleSort.dir;
    const allRows = st.sorted.map((r, idx) => ({ r, rk: idx + 1, eff: cfg.eff(r) }));
    const filtered = allRows.filter(x => !q || x.r.name.toLowerCase().includes(q));
    const getSortV = x => sk === "eff" ? x.eff : (sortCol.sortVal ? sortCol.sortVal(x.r, x.eff) : x.r[sk]);
    filtered.sort((a, b) => {
      const va = getSortV(a), vb = getSortV(b);
      const na = va == null || Number.isNaN(va), nb = vb == null || Number.isNaN(vb);
      if (na && nb) return a.rk - b.rk;
      if (na) return 1;
      if (nb) return -1;
      return (va - vb) * sd || (a.rk - b.rk);
    });
    const shown = filtered.slice(0, state.simpleRoleLimit);
    const dups = dupNameSet(st.sorted);

    document.getElementById("s-role-count").textContent = `${filtered.length} qualified ${cfg.label.toLowerCase()}s`;
    const listEl = document.getElementById("s-role-list");
    listEl.style.setProperty("--role-cols", cfg.gridCols);
    if (!shown.length) {
      listEl.classList.remove("has-grid-head");
      listEl.innerHTML = `<div class="muted" style="padding:12px 4px;display:flex;flex-wrap:wrap;align-items:center;gap:8px 12px;"><span>No ${cfg.label.toLowerCase()}s match that filter. Can't find yourself?</span><button type="button" class="btn btn-sm" data-open-upload>upload data</button></div>`;
    } else {
      listEl.classList.add("has-grid-head");
      const headHtml = `<div class="s-role-head"><span>${esc(cfg.label.toLowerCase())}</span>${cfg.cols.map(c => {
        const ariaSort = sk === c.sortKey ? (sd < 0 ? "descending" : "ascending") : "none";
        return `<button type="button" class="s-sort-hdr ${sk === c.sortKey ? "is-active" : ""}" data-rsort="${c.sortKey}" aria-sort="${ariaSort}" title="${esc(c.tip)}">${esc(c.lbl.toLowerCase())}${sk === c.sortKey ? (sd < 0 ? " ▼" : " ▲") : ""}</button>`;
      }).join("")}</div>`;
      const cellHtml = (c, r, eff) => c.norm ? normPillHtml(c.sortKey === "eff" ? eff : r[c.sortKey], SIMPLE_NORM[c.norm]) : esc(c.val(r, eff));
      const rowsHtml = shown.map(({ r, eff }, idx) => `<button type="button" class="s-row s-role-row" data-ri="${idx}" title="Open ${esc(r.name)}'s Player Card">
          <div class="s-row-left">
            ${rankBadgeHtml(idx + 1)}
            <div class="s-row-main"><div class="s-row-title-line"><span class="s-row-title${isSupporterRow(r) ? " is-supporter" : (isContributorRow(r) ? " is-contributor" : "")}">${esc(r.name)}</span>${typeof portraitHeadChipHtml === "function" ? portraitHeadChipHtml(r) : ""}${supporterMarkHtml(r)}${contributorMarkHtml(r)}${dupTagHtml(dups, r)}</div><span class="s-row-sub">${esc(cfg.sub(r))}</span></div>
          </div>
          ${cfg.cols.map(c => `<span class="s-role-col ${c.main ? "is-main" : ""}">${cellHtml(c, r, eff)}</span>`).join("")}
          <div class="s-role-mob">${cfg.cols.map(c => `<span>${esc(c.lbl)} ${c.norm ? cellHtml(c, r, eff) : `<b style="color:var(--ink);">${esc(c.val(r, eff))}</b>`}</span>`).join("")}</div>
        </button>`).join("");
      listEl.innerHTML = headHtml + rowsHtml;
      listEl.querySelectorAll("[data-rsort]").forEach(btn => btn.addEventListener("click", () => {
        const k = btn.dataset.rsort, col = cfg.cols.find(c => c.sortKey === k);
        state.simpleRoleSort = state.simpleRoleSort.key === k ? { key: k, dir: -state.simpleRoleSort.dir } : { key: k, dir: col && col.asc ? 1 : -1 };
        renderSimpleRoles();
      }));
      listEl.querySelectorAll("[data-ri]").forEach(btn => btn.addEventListener("click", () => {
        const item = shown[Number(btn.dataset.ri)];
        if (item) openRoleRowOrProfile(item.r, cfg.advTab);
      }));
    }

    const moreEl = document.getElementById("s-role-more-wrap");
    const rem = filtered.length - shown.length;
    moreEl.innerHTML = filtered.length > 15
      ? `<div class="s-lb-actions">${rem > 25 ? `<button type="button" class="btn btn-sm" id="s-role-step-btn">show 25 more</button>` : ""}${rem > 0 ? `<button type="button" class="btn btn-sm ${rem > 25 ? "btn-ghost" : ""}" id="s-role-all-btn">show all ${filtered.length}</button>` : ""}${state.simpleRoleLimit > 15 ? `<button type="button" class="btn btn-sm btn-ghost" id="s-role-less-btn">collapse to 15</button>` : ""}</div>`
      : "";
    const stepB = document.getElementById("s-role-step-btn"), allB = document.getElementById("s-role-all-btn"), lessB = document.getElementById("s-role-less-btn");
    if (stepB) stepB.addEventListener("click", () => { state.simpleRoleLimit = Math.min(filtered.length, state.simpleRoleLimit + 25); renderSimpleRoles(); });
    if (allB) allB.addEventListener("click", () => { state.simpleRoleLimit = filtered.length; renderSimpleRoles(); });
    if (lessB) lessB.addEventListener("click", () => { state.simpleRoleLimit = 15; renderSimpleRoles(); });

    const upEl = document.getElementById("s-roles-upsell");
    upEl.innerHTML = upsellHtml(`Want error bars, sample-size sliders, and full ${cfg.label} charts?`, "switch to advanced", cfg.advTab);
    bindUpsellButtons(upEl);
  }

  // HEAD-TO-HEAD TAB
  function populateSimpleCompareSelects() {
    const selA = document.getElementById("s-cmp-a"), selB = document.getElementById("s-cmp-b");
    if (!selA || !selB) return;
    if (!selA.options.length) {
      const fA = document.createDocumentFragment();
      const fB = document.createDocumentFragment();
      [...mmrPlayers].sort((a, b) => b.gp - a.gp || b.bt_mmr - a.bt_mmr).forEach(p => {
        const lbl = `${p.name} (${p.gp} games · ${Math.round(p.bt_mmr)})`;
        fA.appendChild(new Option(lbl, p.idx));
        fB.appendChild(new Option(lbl, p.idx));
      });
      selA.appendChild(fA);
      selB.appendChild(fB);
    }
    selA.value = String(state.simpleCmpA);
    selB.value = String(state.simpleCmpB);
  }

  function renderSimpleCompare() {
    populateSimpleCompareSelects();
    const pA = mmrPlayers[state.simpleCmpA], pB = mmrPlayers[state.simpleCmpB];
    if (!pA || !pB) return;

    const qEl = document.getElementById("s-cmp-quick");
    if (qEl && eligibleMmrPlayers.length >= 2) {
      const topByGp = [...eligibleMmrPlayers].filter(m => m.idx !== state.simpleCmpA).sort((a, b) => b.gp - a.gp || b.bt_mmr - a.bt_mmr).slice(0, 5);
      qEl.innerHTML = `<span class="muted">Quick match:</span>` + topByGp.map(m => `<button type="button" class="quick-link" data-qcmp="${m.idx}">vs ${esc(m.name)}</button>`).join("");
      qEl.querySelectorAll("[data-qcmp]").forEach(btn => btn.addEventListener("click", () => { state.simpleCmpB = Number(btn.dataset.qcmp); renderSimpleCompare(); syncUrlState({ push: false }); }));
    }

    const pbpA = pbpByMmrIdx.get(pA.idx) || null, pbpB = pbpByMmrIdx.get(pB.idx) || null;
    const skA = new Map(getSimpleSkills(pA.idx).map(s => [s.key, s]));
    const skB = new Map(getSimpleSkills(pB.idx).map(s => [s.key, s]));

    const bannerHtml = `<div class="s-h2h-banner">
      <button type="button" class="s-h2h-pill is-a${pA.is_blacklisted ? " is-blacklisted" : ""}" data-open-mmr="${pA.idx}">${esc(pA.name)}</button>
      <span class="s-pill-score">vs</span>
      <button type="button" class="s-h2h-pill is-b${pB.is_blacklisted ? " is-blacklisted" : ""}" data-open-mmr="${pB.idx}">${esc(pB.name)}</button>
    </div>`;
    const sideHtml = (pl, pbp, isB) => {
      const h2hArt = !pl.is_blacklisted && typeof portraitUpperCutoutHtml === "function" ? portraitUpperCutoutHtml(pl, "sk-h2h-upper") : "";
      const rkLbl = pl.is_blacklisted ? "Blacklisted" : `#${pl.rank}`;
      return `<div class="s-h2h-side${h2hArt ? " has-portrait" : ""}${pl.is_blacklisted ? " is-blacklisted" : ""}">
      ${h2hArt}
      <div class="between"><h3 class="row" style="gap:6px;"><span class="dot" style="background:${pl.is_blacklisted ? "var(--neg)" : (isB ? "var(--chart-2)" : "var(--chart-1)")};"></span><span${pl.is_blacklisted ? ' class="bl-name"' : ""}>${esc(pl.name)}</span>${blacklistTagHtml(pl)}</h3><button type="button" class="quick-link" data-open-mmr="${pl.idx}">open card</button></div>
      <div class="tabnum" style="font-family:var(--font-display);font-size:var(--text-heading);font-weight:700;">${Math.round(pl.bt_mmr).toLocaleString()} mmr <span class="muted" style="font-weight:600;">(${rkLbl})</span></div>
      <div class="muted tabnum">${pl.w}-${pl.l} (${Math.round(pl.win_pct)}% win rate) · ${pbp && pbp.qualified ? `${fmt(pbp.vpm, 1, true)} VPM` : `Peak ${Math.round(pl.peak_elo).toLocaleString()}`}</div>
    </div>`;
    };

    let h2hLine;
    if (IS_SPLIT_DATA && pA.timeline === null) {
      h2hLine = "Loading head-to-head match history...";
      ensurePlayerData(pA.idx).then(() => {
        if (state.viewMode === "simple" && state.simpleTab === "compare" && state.simpleCmpA === pA.idx) renderSimpleCompare();
      }).catch(err => {
        const band = document.querySelector("#s-cmp-summary .band");
        if (band) band.textContent = `Could not load match history (${err.message}).`;
      });
    } else {
      const sharedInfo = computeMatchupsFor(pA.idx).find(x => x.idx === pB.idx);
      h2hLine = sharedInfo && sharedInfo.shared > 0
        ? `Played <b>${sharedInfo.shared}</b> shared games: ${esc(pA.name)} is <b>${sharedInfo.vw}-${sharedInfo.vl}</b> against ${esc(pB.name)}, and <b>${sharedInfo.ww}-${sharedInfo.wl}</b> as teammates.`
        : `No shared online matches recorded between ${esc(pA.name)} and ${esc(pB.name)} yet.`;
    }
    const sumEl = document.getElementById("s-cmp-summary");
    sumEl.innerHTML = `${bannerHtml}<div class="s-h2h-pair">${sideHtml(pA, pbpA, false)}${sideHtml(pB, pbpB, true)}</div><div class="band muted">${h2hLine}</div>`;
    syncPlayerNameLinks(sumEl);

    const hasQual = (pbpA && pbpA.qualified) || (pbpB && pbpB.qualified);
    const pbpRow = (lbl, key, vals, fmtFn) => !hasQual ? null : {
      lbl,
      aPct: pbpA && pbpA.qualified ? sPct(pbpA[key], vals) : null,
      bPct: pbpB && pbpB.qualified ? sPct(pbpB[key], vals) : null,
      aHtml: pbpA && pbpA.qualified ? fmtFn(pbpA[key]) : "-",
      bHtml: pbpB && pbpB.qualified ? fmtFn(pbpB[key]) : "-"
    };
    const roleValHtml = s => s ? `${normPillHtml(s.eff, SIMPLE_NORM[s.key], s.qualified, s.qualified ? "" : "Small sample")} <span class="muted" style="font-weight:500;">(${esc(s.primaryStat)})</span>` : "-";
    const rows = [
      pbpRow("overall impact (vpm)", "vpm", sQualVpmVals, v => normValuePillHtml(v, SIMPLE_NORM.vpm, fmt(v, 1, true))),
      pbpRow("offense (o-vpm)", "o_vpm", sQualOVpmVals, v => esc(fmt(v, 1, true))),
      pbpRow("defense (d-vpm)", "d_vpm", sQualDVpmVals, v => esc(fmt(v, 1, true))),
      pbpRow("per-touch rating", "v_eff", sQualEpaVals, v => normPillHtml(v, SIMPLE_NORM.epa)),
      { lbl: "skill rating (mmr)", aPct: sPct(pA.bt_mmr, sMmrVals), bPct: sPct(pB.bt_mmr, sMmrVals), aHtml: esc(Math.round(pA.bt_mmr).toLocaleString()), bHtml: esc(Math.round(pB.bt_mmr).toLocaleString()) },
      { lbl: "win rate", tip: "Bar shows raw win rate (0–100%); other bars show percentile among qualified players", aPct: Math.min(99, Math.max(1, Math.round(pA.win_pct))), bPct: Math.min(99, Math.max(1, Math.round(pB.win_pct))), aHtml: esc(`${Math.round(pA.win_pct)}%`), bHtml: esc(`${Math.round(pB.win_pct)}%`) },
      ...ROLE_ORDER.map(k => {
        const a = skA.get(k), b = skB.get(k);
        return (a || b) ? { lbl: `${ROLE_CFG[k].label.toLowerCase()} eff`, aPct: a ? a.pct : null, bPct: b ? b.pct : null, aHtml: roleValHtml(a), bHtml: roleValHtml(b) } : null;
      })
    ].filter(Boolean);

    document.getElementById("s-cmp-bars").innerHTML = `<div class="s-cmp-list">${rows.map(r => {
      const aWin = r.aPct !== null && (r.bPct === null || r.aPct > r.bPct);
      const bWin = r.bPct !== null && (r.aPct === null || r.bPct > r.aPct);
      return `<div class="s-cmp-item"${r.tip ? ` title="${esc(r.tip)}"` : ""}>
        <div class="between tabnum">
          <span style="color:var(--chart-1);font-weight:${aWin ? 800 : 600};">${r.aHtml}</span>
          <span style="font-family:var(--font-display);font-weight:700;color:var(--ink-muted);font-size:0.82rem;">${esc(r.lbl)}</span>
          <span style="color:var(--chart-2);font-weight:${bWin ? 800 : 600};">${r.bHtml}</span>
        </div>
        <div class="s-cmp-bars">
          <div class="s-cmp-track is-a"><div class="s-cmp-fill" style="width:${r.aPct ?? 0}%;background:var(--chart-1);"></div></div>
          <div class="s-cmp-track"><div class="s-cmp-fill" style="width:${r.bPct ?? 0}%;background:var(--chart-2);"></div></div>
        </div>
      </div>`;
    }).join("")}</div>`;

    const upEl = document.getElementById("s-cmp-upsell");
    upEl.innerHTML = upsellHtml("Want the full radar chart, advanced efficiency table, and all metrics side by side?", "switch to advanced", "compare");
    bindUpsellButtons(upEl);
    if (typeof updateDocumentTitle === "function") updateDocumentTitle();
  }

  // SIMPLE NAVIGATION & MODE SWITCHER
  function renderSimpleActiveTab() {
    if (state.simpleTab === "home") renderSimpleHome();
    else if (state.simpleTab === "player") renderSimplePlayer();
    else if (state.simpleTab === "roles") renderSimpleRoles();
    else if (state.simpleTab === "compare") renderSimpleCompare();
    else if (state.simpleTab === "about" && typeof renderAboutPage === "function") renderAboutPage();
  }

  function switchSimpleTab(tabName, opts = {}) {
    if (!hasPbp && (tabName === "home" || tabName === "roles")) tabName = "player";
    state.simpleTab = tabName;
    document.querySelectorAll("#nav-tabs-simple .tab-btn").forEach(b => b.setAttribute("aria-selected", b.dataset.simpleTab === tabName ? "true" : "false"));
    document.querySelectorAll("#simple-root .simple-panel").forEach(p => p.classList.add("hidden"));
    const aboutEl = document.getElementById("page-about");
    if (tabName === "about") {
      if (aboutEl) aboutEl.classList.remove("hidden");
    } else {
      if (aboutEl) aboutEl.classList.add("hidden");
      const panelEl = document.getElementById("simple-" + tabName);
      if (panelEl) panelEl.classList.remove("hidden");
    }
    renderSimpleActiveTab();
    if (!opts.keepScroll) window.scrollTo(0, 0);
    if (!opts.skipUrl && typeof syncUrlState === "function") syncUrlState({ push: !opts.replaceUrl });
    if (typeof updateDocumentTitle === "function") updateDocumentTitle();
  }

  function openSimplePlayer(mmrIdx, opts = {}) {
    if (mmrIdx < 0 || mmrIdx >= mmrPlayers.length) return;
    state.simplePbpOnlyIdx = -1;
    state.profileIdx = mmrIdx;
    const pl = mmrPlayers[mmrIdx];
    state.profSelectedGame = pl.timeline ? Math.max(0, pl.timeline.length - 1) : -1;
    state.pcExpandedGame = -1;
    state.pcPage = 1;
    state.pcModeFilter = "all";
    const pbp = pbpByMmrIdx.get(mmrIdx);
    if (pbp) { state.pinned = pbp; state.pinnedMmr = null; }
    else { state.pinned = null; state.pinnedMmr = pl; }
    switchSimpleTab("player", opts);
  }

  function openSimplePbpPlayer(pbpIdx, opts = {}) {
    if (pbpIdx < 0 || pbpIdx >= players.length) return;
    const pbp = players[pbpIdx];
    if (pbp.mmr_idx >= 0) { openSimplePlayer(pbp.mmr_idx, opts); return; }
    state.simplePbpOnlyIdx = pbpIdx;
    state.pinned = pbp;
    state.pinnedMmr = null;
    switchSimpleTab("player", opts);
  }

  function handleSimpleSearchPick(item) {
    if (item.mmr) { openSimplePlayer(item.mmr.idx); return; }
    if (item.pbp) { openSimplePbpPlayer(item.pbp.idx); }
  }

  function syncModeChrome() {
    const isSimple = state.viewMode === "simple";
    document.documentElement.setAttribute("data-mode", state.viewMode);
    document.getElementById("mode-btn-simple").classList.toggle("is-active", isSimple);
    document.getElementById("mode-btn-simple").setAttribute("aria-pressed", String(isSimple));
    document.getElementById("mode-btn-advanced").classList.toggle("is-active", !isSimple);
    document.getElementById("mode-btn-advanced").setAttribute("aria-pressed", String(!isSimple));
    document.getElementById("nav-tabs-simple").classList.toggle("hidden", !isSimple);
    document.getElementById("nav-tabs-advanced").classList.toggle("hidden", isSimple);
    document.getElementById("simple-root").classList.toggle("hidden", !isSimple);
    document.getElementById("advanced-root").classList.toggle("hidden", isSimple);

    const m = SITE_DATA.meta;
    document.getElementById("hdr-sub").textContent = isSimple
      ? (m.has_pbp ? `${m.mmr_matches} matches · ${m.pbp_rallies.toLocaleString()} rallies` : `${m.mmr_matches} matches`)
      : [`${m.mmr_matches} matches`, `${m.mmr_players} players`, m.has_pbp ? `${m.pbp_rallies.toLocaleString()} rallies (${m.pbp_qualified} qualified)` : (m.box_matches ? `${m.box_matches} box matches` : "")].filter(Boolean).join(" · ");
    document.getElementById("open-glossary").title = isSimple ? "Open beginner-friendly stats guide" : "Open searchable metric glossary";
    document.getElementById("footer-glossary").textContent = isSimple ? "Open stats guide" : "Open metric glossary";
    if (!glossaryModal.classList.contains("hidden")) { glossaryFullOverride = false; renderGlossary(glossarySearch.value); }
    renderSearchDropdown();
  }

  function setViewMode(nextMode, opts = {}) {
    const mode = nextMode === "advanced" ? "advanced" : "simple";
    const { persist = true, syncUrl = true, targetTab = null, fromInit = false, replaceUrl = false, keepScroll = false } = opts;
    let advTab = targetTab || state.tab;

    if (!fromInit && mode === "advanced") {
      const profSel = document.getElementById("prof-select");
      if (profSel && profSel.options.length) profSel.value = String(state.profileIdx);
      const profPl = mmrPlayers[state.profileIdx];
      if (profPl && profPl.timeline) {
        const matchups = computeMatchupsFor(state.profileIdx);
        state.minShared = matchups.some(x => x.shared >= 2) ? 2 : 1;
        document.getElementById("min-shared").value = state.minShared;
        document.getElementById("min-shared-val").textContent = state.minShared;
      }

      if (hasPbp) {
        const pA = pbpByMmrIdx.get(state.simpleCmpA), pB = pbpByMmrIdx.get(state.simpleCmpB);
        if (pA) state.cmpA = pA.idx;
        if (pB) state.cmpB = pB.idx;
        if (typeof populateCompareSelects === "function") populateCompareSelects();
      }
      if (!targetTab) {
        if (state.simpleTab === "about") advTab = "about";
        else if (state.simpleTab === "player") advTab = state.simplePbpOnlyIdx >= 0 ? "scatter" : "profile";
        else if (state.simpleTab === "compare") advTab = "compare";
        else if (state.simpleTab === "roles") {
          if (state.simpleRole === "srv" || state.simpleRole === "blk") {
            advTab = "specialists";
            state.specMode = state.simpleRole;
            const sB = document.getElementById("r-spec-mode-srv"), bB = document.getElementById("r-spec-mode-blk");
            sB.classList.toggle("is-active", state.specMode === "srv"); sB.setAttribute("aria-pressed", String(state.specMode === "srv"));
            bB.classList.toggle("is-active", state.specMode === "blk"); bB.setAttribute("aria-pressed", String(state.specMode === "blk"));
          } else advTab = state.simpleRole;
        } else advTab = hasPbp ? "scatter" : "profile";
      }
    } else if (!fromInit && mode === "simple") {
      if (state.tab === "scatter") {
        if (state.pinned && state.pinned.mmr_idx >= 0) { state.profileIdx = state.pinned.mmr_idx; state.simplePbpOnlyIdx = -1; }
        else if (state.pinned) { state.simplePbpOnlyIdx = state.pinned.idx; }
        else if (state.pinnedMmr) { state.profileIdx = state.pinnedMmr.idx; state.simplePbpOnlyIdx = -1; }
      }
      const plA = players[state.cmpA], plB = players[state.cmpB];
      if (plA && plA.mmr_idx >= 0) state.simpleCmpA = plA.mmr_idx;
      if (plB && plB.mmr_idx >= 0) state.simpleCmpB = plB.mmr_idx;

      if (state.tab === "about") state.simpleTab = "about";
      else if (state.tab === "profile") { state.simplePbpOnlyIdx = -1; state.simpleTab = "player"; }
      else if (state.tab === "compare") state.simpleTab = "compare";
      else if (["spiker", "setter", "libero"].includes(state.tab)) { state.simpleTab = "roles"; state.simpleRole = state.tab; }
      else if (state.tab === "specialists") { state.simpleTab = "roles"; state.simpleRole = (state.specMode === "blk" && hasBlockers) ? "blk" : "srv"; }
      else state.simpleTab = hasPbp ? "home" : "player";
    }

    state.viewMode = mode;
    if (persist) storageSet(VIEW_MODE_KEY, mode);

    syncModeChrome();
    const navOpts = { skipUrl: true, replaceUrl: true, keepScroll: fromInit || keepScroll };
    if (mode === "simple") switchSimpleTab(state.simpleTab, navOpts);
    else switchTab(advTab, navOpts);
    if (syncUrl && typeof syncUrlState === "function") syncUrlState({ push: !fromInit && !replaceUrl });
  }

  document.getElementById("mode-btn-simple").addEventListener("click", () => { if (state.viewMode !== "simple") setViewMode("simple"); });
  document.getElementById("mode-btn-advanced").addEventListener("click", () => { if (state.viewMode !== "advanced") setViewMode("advanced"); });
  document.querySelectorAll("#nav-tabs-simple .tab-btn").forEach(btn => btn.addEventListener("click", () => switchSimpleTab(btn.dataset.simpleTab)));
  document.getElementById("s-lb-impact-btn").addEventListener("click", () => { state.simpleLbMode = "impact"; state.simpleLbLimit = 15; renderSimpleHome(); });
  document.getElementById("s-lb-mmr-btn").addEventListener("click", () => { state.simpleLbMode = "mmr"; state.simpleLbLimit = 15; renderSimpleHome(); });
  const sLbRkBtn = document.getElementById("s-lb-ranked-btn");
  if (sLbRkBtn) sLbRkBtn.addEventListener("click", () => { state.simpleLbMode = "ranked"; state.simpleLbLimit = 15; renderSimpleHome(); });
  document.getElementById("s-player-select").addEventListener("change", e => { const v = Number(e.target.value); if (v >= 0) openSimplePlayer(v, { replaceUrl: true }); });
  document.getElementById("s-player-cmp-btn").addEventListener("click", () => {
    if (state.simplePbpOnlyIdx >= 0) {
      state.cmpA = state.simplePbpOnlyIdx;
      if (state.cmpB === state.cmpA && players.length > 1) state.cmpB = players.find(p => p.idx !== state.cmpA).idx;
      if (typeof populateCompareSelects === "function") populateCompareSelects();
      setViewMode("advanced", { targetTab: "compare" });
      return;
    }
    state.simpleCmpA = state.profileIdx;
    if (state.simpleCmpB === state.simpleCmpA && mmrPlayers.length > 1) state.simpleCmpB = mmrPlayers.find(m => m.idx !== state.simpleCmpA).idx;
    switchSimpleTab("compare");
  });
  document.getElementById("s-player-adv-link").addEventListener("click", () => {
    if (state.simplePbpOnlyIdx >= 0) { state.pinned = players[state.simplePbpOnlyIdx]; state.pinnedMmr = null; setViewMode("advanced", { targetTab: "scatter" }); }
    else setViewMode("advanced", { targetTab: "profile" });
  });
  document.querySelectorAll("#s-role-tabs [data-srole]").forEach(btn => btn.addEventListener("click", () => {
    state.simpleRole = btn.dataset.srole; state.simpleRoleSort = { key: "eff", dir: -1 }; state.simpleRoleLimit = 15;
    renderSimpleRoles(); if (typeof syncUrlState === "function") syncUrlState({ push: false });
  }));
  const applySimpleRoleSearch = debounce(() => { state.simpleRoleLimit = 15; renderSimpleRoles(); }, 150);
  document.getElementById("s-role-search").addEventListener("input", e => { state.simpleRoleSearch = e.target.value; applySimpleRoleSearch(); });
  document.getElementById("s-cmp-a").addEventListener("change", e => { state.simpleCmpA = Number(e.target.value); renderSimpleCompare(); if (typeof syncUrlState === "function") syncUrlState({ push: false }); });
  document.getElementById("s-cmp-b").addEventListener("change", e => { state.simpleCmpB = Number(e.target.value); renderSimpleCompare(); if (typeof syncUrlState === "function") syncUrlState({ push: false }); });
  document.getElementById("s-cmp-swap").addEventListener("click", () => { const tmp = state.simpleCmpA; state.simpleCmpA = state.simpleCmpB; state.simpleCmpB = tmp; renderSimpleCompare(); if (typeof syncUrlState === "function") syncUrlState({ push: false }); });
  const sCmpCopyBtn = document.getElementById("s-cmp-copy-link");
  if (sCmpCopyBtn) {
    sCmpCopyBtn.addEventListener("click", () => {
      if (typeof syncUrlState === "function") syncUrlState({ push: false });
      copyText(window.location.href, sCmpCopyBtn, null, "Copied link");
    });
  }

  if (!hasPbp) ["home", "roles"].forEach(t => document.querySelector(`[data-simple-tab="${t}"]`).classList.add("hidden"));
  if (!hasBlockers) {
    const blkTab = document.querySelector('#s-role-tabs [data-srole="blk"]');
    if (blkTab) blkTab.classList.add("hidden");
  }
