  // SIMPLE MODE VIEW LAYER & MODE SWITCHING (SHARED SITE_DATA)
  const VIEW_MODE_KEY = "jv_view_mode";
  const pKey = (name, id) => name + "::" + id;
  const sortedNums = arr => arr.filter(v => v !== null && v !== undefined && !Number.isNaN(v)).sort((a, b) => a - b);

  const ROLE_ORDER = ["spiker", "setter", "libero", "srv", "blk"];
  const ROLE_CFG = {
    spiker: {
      label: "Spiker", short: "S", advTab: "spiker", color: "var(--role-spiker)", ink: "var(--role-spiker)", src: roleSpikers,
      eff: r => (100 * r.sum_epa) / (r.att + 40),
      gridCols: "minmax(180px,1.6fr) repeat(5, minmax(66px,0.65fr))",
      desc: "Qualified Spikers (min 100 rallies, 40 swings) ranked by Expected Points Added per 100 attacks.",
      primaryStat: r => `${fmt(r.kill_pct, 1)}% kills`,
      detail: r => `${r.att.toLocaleString()} swings · ${fmt(r.true_hit, 3)} hitting · ${fmt(r.err_pct, 1)}% errors`,
      tip: "Attacking output and efficiency across spikes and tips.",
      sub: r => `${r.is_primary ? "Primary" : "Hybrid"} · ${r.att.toLocaleString()} swings (${r.spk} spikes, ${r.tip} tips)`,
      podiumStat: r => `${fmt(r.kill_pct, 1)}% kills · ${fmt(r.true_hit, 3)} hit`,
      cols: [
        { lbl: "Spiker Eff", tip: "Expected points added per 100 attacks above human baseline", val: (r, eff) => fmt(eff, 1, true), main: true },
        { lbl: "Kill %", tip: "True kills divided by total attacks", val: r => fmt(r.kill_pct, 1) + "%" },
        { lbl: "Hitting %", tip: "True hitting efficiency: (Kills minus errors) / swings", val: r => fmt(r.true_hit, 3) },
        { lbl: "Error %", tip: "Out-of-bounds, net, or stuff-blocked swing rate", val: r => fmt(r.err_pct, 1) + "%" },
        { lbl: "Tip %", tip: "Share of swings that are tips rather than full spikes", val: r => fmt(r.tip_pct, 1) + "%" }
      ]
    },
    setter: {
      label: "Setter", short: "ST", advTab: "setter", color: "var(--role-setter)", ink: "var(--role-setter)", src: roleSetters,
      eff: r => (100 * r.sum_delta) / (r.act + 40),
      gridCols: "minmax(180px,1.6fr) repeat(5, minmax(66px,0.65fr))",
      desc: "Qualified Setters (min 100 rallies, 40 actions) ranked by set-outcome Expected Points Added per 100 sets.",
      primaryStat: r => `${fmt(r.att_pct, 1)}% attackable`,
      detail: r => `${r.act.toLocaleString()} sets · ${fmt(r.tm_hit, 3)} team hitting · ${fmt(r.err_pct, 1)}% errors`,
      tip: "How often sets put attackers into clean scoring swings.",
      sub: r => `${r.is_primary ? "Primary" : "Spot"} · ${r.act.toLocaleString()} actions${r.dumps ? ` (${r.dumps} dumps)` : ""}`,
      podiumStat: r => `${fmt(r.att_pct, 1)}% attackable · ${fmt(r.tm_hit, 3)} team hit`,
      cols: [
        { lbl: "Setter Eff", tip: "Set-quality points added per 100 sets above human baseline", val: (r, eff) => fmt(eff, 1, true), main: true },
        { lbl: "Attackable %", tip: "Sets leading directly to a team swing or scoring dump", val: r => fmt(r.att_pct, 1) + "%" },
        { lbl: "Team Hit", tip: "Team hitting efficiency on swings off this setter's sets", val: r => fmt(r.tm_hit, 3) },
        { lbl: "Assist %", tip: "Box-score assist conversion per set", val: r => r.box_ast_pct !== null ? fmt(r.box_ast_pct, 1) + "%" : "-" },
        { lbl: "Error %", tip: "Terminal setting or dump error rate", val: r => fmt(r.err_pct, 1) + "%" }
      ]
    },
    libero: {
      label: "Libero", short: "L", advTab: "libero", color: "var(--role-libero)", ink: "var(--role-libero-ink)", src: roleLiberos,
      eff: r => (100 * r.sum_delta) / (r.fc_n + 40),
      gridCols: "minmax(180px,1.6fr) repeat(5, minmax(66px,0.65fr))",
      desc: "Qualified Liberos ranked by first-contact pass quality on serve-receives and floor digs.",
      primaryStat: r => `${fmt(r.clean, 1)}% clean passes`,
      detail: r => `${r.fc_n.toLocaleString()} passes (${r.sr_n} serve-receive, ${r.dig_n} digs) · ${fmt(r.in_sys, 1)}% in-system · ${fmt(r.sec_pct, 1)}% 2nd-touch`,
      tip: "Serve-receive and floor dig reliability keeping the offense in system.",
      sub: r => `${r.is_primary ? "Primary" : "Hybrid"} · ${r.fc_n.toLocaleString()} passes (${r.sr_n} SR, ${r.dig_n} digs) · ${fmt(r.err_pct, 1)}% err`,
      podiumStat: r => `${fmt(r.clean, 1)}% clean · ${fmt(r.in_sys, 1)}% in-system`,
      cols: [
        { lbl: "Libero Eff", tip: "Pass-grade points added per 100 first contacts above human baseline", val: (r, eff) => fmt(eff, 1, true), main: true },
        { lbl: "Clean %", tip: "Passes avoiding terminal errors, shanks, or caroms", val: r => fmt(r.clean, 1) + "%" },
        { lbl: "In-System %", tip: "Passes leading directly to a clean team attack", val: r => fmt(r.in_sys, 1) + "%" },
        { lbl: "Serve-Rcv", tip: "Serve-receive rating relative to human baseline", val: r => fmt(r.sr_eff, 1, true) },
        { lbl: "Floor Dig", tip: "Hard floor-dig rating off opponent attacks and tips", val: r => fmt(r.dig_eff, 1, true) }
      ]
    },
    srv: {
      label: "Server", short: "SV", advTab: "specialists", color: "var(--role-server)", ink: "var(--role-server)", src: specServers,
      eff: r => (100 * r.sum_d) / (r.n + 40),
      gridCols: "minmax(180px,1.6fr) repeat(5, minmax(66px,0.65fr))",
      desc: "Qualified Servers ranked by scoring pressure created from the service line.",
      primaryStat: r => `${fmt(r.ace_pct, 1)}% aces`,
      detail: r => `${r.n.toLocaleString()} serves (${r.jmp_n} jump, ${r.flt_n} float) · ${fmt(r.err_pct, 1)}% faults`,
      tip: "Direct aces and tough serve pressure against opposing passers.",
      sub: r => `${r.n.toLocaleString()} serves (${r.jmp_n} jump, ${r.flt_n} float)`,
      podiumStat: r => `${fmt(r.ace_pct, 1)}% aces`,
      cols: [
        { lbl: "Serve Eff", tip: "Serve pressure points per 100 serves above human baseline", val: (r, eff) => fmt(eff, 1, true), main: true },
        { lbl: "Ace %", tip: "Direct aces plus serves forcing a failed pass", val: r => fmt(r.ace_pct, 1) + "%" },
        { lbl: "Fault %", tip: "Serve error percentage", val: r => fmt(r.err_pct, 1) + "%" },
        { lbl: "Opp In-Sys %", tip: "Opponent in-system attack rate allowed off serve (lower is better)", val: r => fmt(r.opp_g3_pct, 1) + "%" },
        { lbl: "Float %", tip: "Share of serves that are float serves", val: r => fmt(r.flt_pct, 0) + "%" }
      ]
    },
    blk: {
      label: "Blocker", short: "B", advTab: "specialists", color: "var(--role-blocker)", ink: "var(--role-blocker)", src: specBlockers,
      eff: r => (100 * r.sum_d) / (r.n + 40),
      gridCols: "minmax(180px,1.6fr) repeat(4, minmax(76px,0.75fr))",
      desc: "Qualified Blockers ranked by net block impact shutting down attacks or keeping balls playable.",
      primaryStat: r => `${fmt(r.stuff_pct, 1)}% stuff blocks`,
      detail: r => `${r.n.toLocaleString()} blocks · ${fmt(r.inplay_pct, 1)}% kept in play`,
      tip: "Net blocks winning the rally outright or slowing swings for defenders.",
      sub: r => `${r.n.toLocaleString()} blocks across ${r.rallies.toLocaleString()} rallies`,
      podiumStat: r => `${fmt(r.stuff_pct, 1)}% stuff`,
      cols: [
        { lbl: "Block Eff", tip: "Block points added per 100 net blocks above human baseline", val: (r, eff) => fmt(eff, 1, true), main: true },
        { lbl: "Stuff %", tip: "Blocks winning the point outright", val: r => fmt(r.stuff_pct, 1) + "%" },
        { lbl: "In-Play %", tip: "Blocks deflected safely to keep play alive", val: r => fmt(r.inplay_pct, 1) + "%" },
        { lbl: "Error %", tip: "Blocks tooled out or resulting in an immediate point loss", val: r => fmt(r.err_pct, 1) + "%" }
      ]
    }
  };

  const ROLE_STORE = {};
  ROLE_ORDER.forEach(k => {
    const cfg = ROLE_CFG[k];
    const sorted = [...cfg.src].filter(r => r.qualified).sort((a, b) => cfg.eff(b) - cfg.eff(a));
    ROLE_STORE[k] = {
      sorted,
      vals: sortedNums(sorted.map(cfg.eff)),
      byMmr: new Map(cfg.src.filter(r => r.mmr_idx >= 0).map(r => [r.mmr_idx, r])),
      byKey: new Map(cfg.src.map(r => [pKey(r.name, r.id), r])),
      rankByKey: new Map(sorted.map((r, i) => [pKey(r.name, r.id), i + 1]))
    };
  });

  const sQualVpmVals = sortedNums(qualPlayers.map(p => p.vpm));
  const sQualRapmVals = sortedNums(qualPlayers.map(p => p.rapm));
  const sQualEpaVals = sortedNums(qualPlayers.map(p => p.epa_100r));
  const sMmrPool = mmrPlayers.filter(m => m.gp >= 3);
  const sMmrVals = sortedNums((sMmrPool.length >= 10 ? sMmrPool : mmrPlayers).map(m => m.bt_mmr));
  const sBoxPool = players.filter(p => p.box_r && p.box_m >= 10);
  const sBoxRef = sBoxPool.length >= 10 ? sBoxPool : players.filter(p => p.box_r && p.box_m >= 5);
  const sBoxPtsVals = sortedNums(sBoxRef.map(p => p.box_r.pts));
  const sBoxDigVals = sortedNums(sBoxRef.map(p => p.box_r.dig));
  const sBoxSetVals = sortedNums(sBoxRef.map(p => p.box_r.set));
  const sBoxBlkVals = sortedNums(sBoxRef.map(p => p.box_r.blk));

  function sPct(val, vals) {
    if (!vals.length || val === null || val === undefined || Number.isNaN(val)) return 50;
    let c = 0;
    for (const v of vals) if (v <= val) c++;
    return Math.max(1, Math.min(99, Math.round((100 * c) / vals.length)));
  }

  function sTier(pct) {
    if (pct >= 88) return "Elite";
    if (pct >= 70) return "Strong";
    if (pct >= 45) return "Solid";
    if (pct >= 25) return "Average";
    return "Developing";
  }

  function sBarColor(pct) {
    return pct >= 80 ? "var(--pos)" : (pct >= 50 ? "var(--accent)" : (pct >= 25 ? "var(--warn)" : "var(--ink-muted)"));
  }

  function sOrd(n) {
    const m = n % 100;
    if (m >= 11 && m <= 13) return `${n}th`;
    const r = n % 10;
    return `${n}${r === 1 ? "st" : (r === 2 ? "nd" : (r === 3 ? "rd" : "th"))}`;
  }

  const VB_WATERMARK_SVG = `<svg class="vb-watermark" viewBox="0 0 32 32" fill="none" aria-hidden="true"><circle cx="16" cy="16" r="14" stroke="#ffffff" stroke-width="1.6" /><path stroke="#ffffff" stroke-width="1.4" d="M16 16Q19.6 9.8 16 2M16 16Q19.57 22.22 28.12 23M16 16Q8.83 15.98 3.88 23M17.75 10.51Q23.8 13.6 29.31 11.67M19.88 20.26Q14.18 23.95 13.09 29.69M10.37 17.23Q10.02 10.45 5.6 6.63" /></svg>`;

  function playerInitials(name) {
    const clean = String(name || "").replace(/[^A-Za-z0-9 ]+/g, " ").trim();
    const parts = clean.split(/\s+/).filter(Boolean);
    if (parts.length >= 2) return (parts[0][0] + parts[1][0]).toUpperCase();
    const s = parts[0] || String(name || "?");
    const caps = s.match(/[A-Z]/g);
    if (caps && caps.length >= 2) return (caps[0] + caps[1]).toUpperCase();
    return s.slice(0, 2).toUpperCase();
  }

  function rankBadgeHtml(rk) {
    return `<span class="s-rank-badge ${rk === 1 ? "is-r1" : (rk <= 3 ? "is-top" : "")}">${rk}</span>`;
  }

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

  Object.assign(state, {
    viewMode: "simple",
    simpleTab: hasPbp ? "home" : "player",
    simpleRole: "spiker",
    simpleLbMode: hasPbp ? "impact" : "mmr",
    simpleLbLimit: 15,
    simpleRoleLimit: 15,
    simpleRoleSearch: "",
    simpleMatchLimit: 10,
    simpleCmpA: initCmpA,
    simpleCmpB: initCmpB
  });

  function getSimpleSkills(mmrIdx) {
    if (!hasPbp || mmrIdx < 0 || !mmrPlayers[mmrIdx]) return [];
    const pl = mmrPlayers[mmrIdx];
    const key = pKey(pl.name, pl.id);
    return ROLE_ORDER.map(k => {
      const cfg = ROLE_CFG[k], st = ROLE_STORE[k];
      const rec = st.byKey.get(key) || st.byMmr.get(mmrIdx);
      if (!rec) return null;
      const pct = sPct(cfg.eff(rec), st.vals);
      return {
        key: k, label: cfg.label, short: cfg.short, advTab: cfg.advTab, pct, tier: sTier(pct), qualified: rec.qualified,
        rk: st.rankByKey.get(key) || null, poolN: st.sorted.length, color: cfg.color, ink: cfg.ink,
        primaryStat: cfg.primaryStat(rec), detail: cfg.detail(rec), tip: cfg.tip
      };
    }).filter(Boolean).sort((a, b) => (b.qualified - a.qualified) || (b.pct - a.pct));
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
    const parts = [];
    const partial = isPartialPbp(pl, pbp);
    if (pbp && pbp.qualified && !partial) {
      const vpmRk = [...qualPlayers].sort((a, b) => b.vpm - a.vpm).findIndex(x => x.idx === pbp.idx) + 1;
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
    if (r.mmr_idx >= 0) openSimplePlayer(r.mmr_idx);
    else setViewMode("advanced", { targetTab: advTab });
  }

  // HOME TAB
  function renderSimpleHome() {
    if (!hasPbp) { renderSimplePlayer(); return; }
    const qualSortedVpm = [...qualPlayers].sort((a, b) => b.vpm - a.vpm);
    const topPlayer = qualSortedVpm[0];
    const topRole = role => ROLE_STORE[role].sorted[0];
    const bSpk = topRole("spiker"), bSet = topRole("setter"), bLib = topRole("libero");

    const kpiCards = [
      topPlayer ? {
        hero: true, badge: "#1", lbl: "overall player", color: "", ink: "",
        val: topPlayer.name,
        sub: `${fmt(topPlayer.vpm, 1, true)} VPM · ${Math.round(topPlayer.mmr_gp ? (100 * topPlayer.mmr_w / topPlayer.mmr_gp) : 0)}% win rate`,
        tip: "Highest Volleyball Plus-Minus across qualified players",
        mmrIdx: topPlayer.mmr_idx, advTab: "scatter"
      } : null,
      bSpk ? {
        badge: ROLE_CFG.spiker.short, lbl: "#1 spiker", color: ROLE_CFG.spiker.color, ink: ROLE_CFG.spiker.ink,
        val: bSpk.name,
        sub: `${fmt(bSpk.kill_pct, 1)}% kills · ${fmt(bSpk.true_hit, 3)} hit · ${bSpk.att.toLocaleString()} swings`,
        tip: "Top qualified Spiker by attacking Expected Points Added",
        mmrIdx: bSpk.mmr_idx, advTab: "spiker"
      } : null,
      bSet ? {
        badge: ROLE_CFG.setter.short, lbl: "#1 setter", color: ROLE_CFG.setter.color, ink: ROLE_CFG.setter.ink,
        val: bSet.name,
        sub: `${fmt(bSet.att_pct, 1)}% attackable · ${fmt(bSet.tm_hit, 3)} team hit`,
        tip: "Top qualified Setter by setting pass-to-attack quality",
        mmrIdx: bSet.mmr_idx, advTab: "setter"
      } : null,
      bLib ? {
        badge: ROLE_CFG.libero.short, lbl: "#1 libero", color: ROLE_CFG.libero.color, ink: ROLE_CFG.libero.ink,
        val: bLib.name,
        sub: `${fmt(bLib.clean, 1)}% clean · ${fmt(bLib.in_sys, 1)}% in-system`,
        tip: "Top qualified Libero on serve-receives and floor digs",
        mmrIdx: bLib.mmr_idx, advTab: "libero"
      } : null
    ].filter(Boolean);

    const kpiEl = document.getElementById("s-home-kpis");
    kpiEl.innerHTML = kpiCards.map((c, i) => `
      <div class="${c.hero ? "s-hero-card" : "s-kpi-card is-clickable"}" data-hkpi="${i}" title="${esc(c.tip)}">
        ${c.hero ? VB_WATERMARK_SVG : ""}
        <div class="s-kpi-head">
          <span class="role-badge ${c.hero ? "is-hero" : ""}" style="${c.hero ? "" : `background:${c.color};`}">${esc(c.badge)}</span>
          <span class="s-kpi-lbl" style="${c.ink ? `color:${c.ink};` : ""}">${esc(c.lbl)}</span>
        </div>
        <div class="s-kpi-val">${esc(c.val)}</div>
        <div class="s-kpi-sub">${esc(c.sub)}</div>
      </div>`).join("");
    kpiEl.querySelectorAll("[data-hkpi]").forEach(el => {
      const c = kpiCards[Number(el.dataset.hkpi)];
      if (c) el.addEventListener("click", () => openRoleRowOrProfile(c, c.advTab));
    });

    const btnImp = document.getElementById("s-lb-impact-btn");
    const btnMmr = document.getElementById("s-lb-mmr-btn");
    const isImp = state.simpleLbMode === "impact";
    btnImp.classList.toggle("is-active", isImp); btnImp.setAttribute("aria-pressed", String(isImp));
    btnMmr.classList.toggle("is-active", !isImp); btnMmr.setAttribute("aria-pressed", String(!isImp));

    const noteEl = document.getElementById("s-lb-note");
    const lbList = document.getElementById("s-lb-list");
    const moreWrap = document.getElementById("s-lb-more-wrap");

    if (isImp) {
      noteEl.textContent = `Ranked by Volleyball Plus-Minus across ${qualSortedVpm.length} regular players · Role #1 to #3 badges color-coded`;
      lbList.classList.add("has-grid-head");
      const headHtml = `<div class="s-lb-head">
        <span>player</span>
        <span title="Team-equivalent expected scoring margin per 100 rallies above average">vpm</span>
        <span title="On/off team scoring margin per 100 rallies adjusted for teammates and opponents">rapm</span>
        <span title="Per-touch play-by-play scoring value per 100 rallies">epa / 100r</span>
      </div>`;
      const rowsHtml = qualSortedVpm.slice(0, state.simpleLbLimit).map((p, idx) => {
        const m = p.mmr_idx >= 0 ? mmrPlayers[p.mmr_idx] : null;
        const badges = getTop3RoleBadges(pKey(p.name, p.id));
        const recStr = m ? `${m.w}-${m.l} (${Math.round(m.win_pct)}% wins) · ${Math.round(m.bt_mmr).toLocaleString()} mmr` : `${p.rallies.toLocaleString()} rallies`;
        return `<button type="button" class="s-row s-lb-row" data-midx="${p.mmr_idx}" title="Open ${esc(p.name)}'s Player Card">
          <div class="s-row-left">
            ${rankBadgeHtml(idx + 1)}
            <div class="s-row-main">
              <div class="s-row-title-line"><span class="s-row-title">${esc(p.name)}</span>${roleTagsHtml(badges)}</div>
              <span class="s-row-sub">${esc(recStr)}</span>
            </div>
          </div>
          <span class="s-lb-col ${p.vpm >= 0 ? "pos" : "neg"}">${fmt(p.vpm, 1, true)}</span>
          <span class="s-lb-col ${p.rapm >= 0 ? "pos" : "neg"}">${fmt(p.rapm, 1, true)}</span>
          <span class="s-lb-col ${p.epa_100r >= 0 ? "pos" : "neg"}">${fmt(p.epa_100r, 2, true)}</span>
          <div class="s-lb-metrics-mob">
            <span>VPM <b class="${p.vpm >= 0 ? "pos" : "neg"}">${fmt(p.vpm, 1, true)}</b></span>
            <span>RAPM <b class="${p.rapm >= 0 ? "pos" : "neg"}">${fmt(p.rapm, 1, true)}</b></span>
            <span>EPA <b class="${p.epa_100r >= 0 ? "pos" : "neg"}">${fmt(p.epa_100r, 2, true)}</b></span>
          </div>
        </button>`;
      }).join("");
      lbList.innerHTML = headHtml + rowsHtml;
      moreWrap.innerHTML = qualSortedVpm.length > 15
        ? `<button type="button" class="btn btn-sm" id="s-lb-more-btn">${state.simpleLbLimit < qualSortedVpm.length ? `show top 50 of ${qualSortedVpm.length}` : "show top 15"}</button>`
        : "";
      lbList.querySelectorAll("[data-midx]").forEach(btn => btn.addEventListener("click", () => {
        const midx = Number(btn.dataset.midx);
        if (midx >= 0) openSimplePlayer(midx);
        else { state.pinned = qualSortedVpm.find(x => x.name === btn.querySelector(".s-row-title").textContent) || state.pinned; setViewMode("advanced", { targetTab: "scatter" }); }
      }));
    } else {
      noteEl.textContent = `Ranked by Skill Rating across all ${mmrPlayers.length} online players`;
      lbList.classList.remove("has-grid-head");
      lbList.innerHTML = mmrPlayers.slice(0, state.simpleLbLimit).map((m, idx) => {
        const pct = sPct(m.bt_mmr, sMmrVals);
        const badges = getTop3RoleBadges(pKey(m.name, m.id));
        const streakTxt = Math.abs(m.cur_streak) >= 2 ? ` · ${fmtStreak(m.cur_streak)} streak` : "";
        return `<button type="button" class="s-row" data-midx="${m.idx}" title="Open ${esc(m.name)}'s Player Card">
          <div class="s-row-left">
            ${rankBadgeHtml(idx + 1)}
            <div class="s-row-main">
              <div class="s-row-title-line"><span class="s-row-title">${esc(m.name)}</span>${roleTagsHtml(badges)}</div>
              <span class="s-row-sub">${m.w}-${m.l} (${Math.round(m.win_pct)}% win rate)${streakTxt}</span>
            </div>
          </div>
          <div class="s-row-right">
            <span class="s-row-val">${Math.round(m.bt_mmr).toLocaleString()}</span>
            <div class="s-mini-bar"><div class="s-mini-fill" style="width:${pct}%;background:${sBarColor(pct)};"></div></div>
          </div>
        </button>`;
      }).join("");
      moreWrap.innerHTML = mmrPlayers.length > 15
        ? `<button type="button" class="btn btn-sm" id="s-lb-more-btn">${state.simpleLbLimit < mmrPlayers.length ? `show top 50 of ${mmrPlayers.length}` : "show top 15"}</button>`
        : "";
      lbList.querySelectorAll("[data-midx]").forEach(btn => btn.addEventListener("click", () => openSimplePlayer(Number(btn.dataset.midx))));
    }
    const moreBtn = document.getElementById("s-lb-more-btn");
    if (moreBtn) moreBtn.addEventListener("click", () => { state.simpleLbLimit = state.simpleLbLimit > 15 ? 15 : 50; renderSimpleHome(); });

    // Top 3 by role podiums
    const podiumKeys = ["spiker", "setter", "libero"].filter(k => ROLE_STORE[k].sorted.length);
    const specQuick = ["srv", "blk"].map(k => ({ key: k, top: ROLE_STORE[k].sorted[0] })).filter(x => x.top);
    const skEl = document.getElementById("s-skill-leaders");
    skEl.innerHTML = podiumKeys.map(k => {
      const cfg = ROLE_CFG[k];
      const rows = ROLE_STORE[k].sorted.slice(0, 3);
      return `<div class="s-podium-group">
        <div class="s-podium-hdr">
          <span class="s-podium-role-wrap"><span class="role-badge role-badge-sm" style="background:${cfg.color};">${esc(cfg.short)}</span><span class="s-podium-role" style="color:${cfg.ink};">${esc(cfg.label)}</span></span>
          <button type="button" class="quick-link" data-role-jump="${k}">all ${cfg.label.toLowerCase()}s</button>
        </div>
        ${rows.map((r, i) => `
          <button type="button" class="s-podium-row" data-pod-role="${k}" data-pod-i="${i}" title="${r.mmr_idx >= 0 ? `Open ${esc(r.name)}'s Player Card` : `View ${esc(cfg.label)} leaderboard`}">
            <span class="s-row-left" style="gap:8px;">
              <span style="min-width:18px;font-weight:800;color:${cfg.ink};font-variant-numeric:tabular-nums;">${i + 1}.</span>
              <span class="s-row-title" style="font-size:var(--text-sm);">${esc(r.name)}</span>
            </span>
            <span class="muted tabnum" style="flex-shrink:0;">${esc(cfg.podiumStat(r))}</span>
          </button>`).join("")}
      </div>`;
    }).join("") + (specQuick.length ? `<div class="s-podium-group">${specQuick.map(x => {
      const c = ROLE_CFG[x.key];
      return `<button type="button" class="s-podium-row" data-role-jump="${x.key}">
        <span class="s-row-left" style="gap:8px;">
          <span class="role-badge role-badge-sm" style="background:${c.color};">${esc(c.short)}</span>
          <span class="s-row-title" style="font-size:var(--text-sm);color:${c.ink};">#1 ${esc(c.label.toLowerCase())}</span>
        </span>
        <span class="muted tabnum">${esc(x.top.name)} · ${esc(c.podiumStat(x.top))}</span>
      </button>`;
    }).join("")}</div>` : "");

    skEl.querySelectorAll("[data-role-jump]").forEach(btn => btn.addEventListener("click", () => {
      state.simpleRole = btn.dataset.roleJump; state.simpleRoleLimit = 15; switchSimpleTab("roles");
    }));
    skEl.querySelectorAll("[data-pod-role]").forEach(btn => btn.addEventListener("click", () => {
      const k = btn.dataset.podRole;
      const r = ROLE_STORE[k].sorted[Number(btn.dataset.podI)];
      if (r && r.mmr_idx >= 0) openSimplePlayer(r.mmr_idx);
      else { state.simpleRole = k; state.simpleRoleLimit = 15; switchSimpleTab("roles"); }
    }));

    // Recent Matches feed (In-Game Scoreboard Motif)
    const mEl = document.getElementById("s-recent-matches");
    const totalMatches = SITE_DATA.matches.length;
    const recentIdxs = [];
    for (let mi = totalMatches - 1; mi >= Math.max(0, totalMatches - 6); mi--) recentIdxs.push(mi);
    mEl.innerHTML = recentIdxs.map(mi => {
      const [ts, mode, stage, sa, sb, wA, tA, tB] = SITE_DATA.matches[mi];
      const winTeam = wA ? tA : tB, loseTeam = wA ? tB : tA;
      const wScore = wA ? sa : sb, lScore = wA ? sb : sa;
      const grades = MATCH_GRADES[String(mi)];
      const mvp = grades ? [...grades].filter(r => r[1] >= 0).sort((a, b) => b[4] - a[4])[0] : null;
      const targetIdx = mvp ? mvp[1] : winTeam.find(x => x >= 0);
      return `<button type="button" class="s-sb-match" data-match-i="${mi}" data-target-mmr="${targetIdx ?? -1}">
        <div class="s-sb-strip">
          <span class="s-pill-home">${esc(teamPillLabel(winTeam, mvp ? mvp[1] : -1))}</span>
          <span class="s-pill-score">${wScore} - ${lScore}</span>
          <span class="s-pill-away">${esc(teamPillLabel(loseTeam, -1))}</span>
        </div>
        <div class="s-sb-meta tabnum">
          <span>${esc(mode)} · ${esc(stage)} · ${esc(ts.slice(5))}</span>
          <span>${mvp ? `standout: ${esc(mvp[0])}` : "click for rosters"}</span>
        </div>
      </button>`;
    }).join("");
    mEl.querySelectorAll("[data-match-i]").forEach(btn => btn.addEventListener("click", () => {
      const mi = Number(btn.dataset.matchI), tIdx = Number(btn.dataset.targetMmr);
      if (tIdx >= 0 && mmrPlayers[tIdx]) {
        openSimplePlayer(tIdx);
        const tlIdx = mmrPlayers[tIdx].timeline.findIndex(g => g.matchIdx === mi);
        if (tlIdx >= 0) { state.profSelectedGame = tlIdx; renderSimplePlayer(); }
      }
    }));

    const upEl = document.getElementById("s-home-upsell");
    upEl.innerHTML = upsellHtml("Want scatter charts, formula sliders, and full play-by-play data?", "switch to advanced", "scatter");
    bindUpsellButtons(upEl);
  }

  // PLAYER CARD TAB
  function populateSimplePlayerSelect() {
    const sel = document.getElementById("s-player-select");
    if (!sel) return;
    if (!sel.options.length) {
      [...mmrPlayers].sort((a, b) => b.gp - a.gp || b.bt_mmr - a.bt_mmr)
        .forEach(p => sel.add(new Option(`${p.name} (${p.gp} games · ${Math.round(p.bt_mmr)} rating)`, p.idx)));
    }
    sel.value = String(state.profileIdx);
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
      topImpact ? { lbl: "Match standout", r: topImpact, txt: `${topImpact[4] >= 0 ? "+" : ""}${fmt(topImpact[4], 1)} team pts` } : null,
      bestSpk ? { lbl: "Top spiker", r: bestSpk, txt: `${bestSpk[6]} swings` } : null,
      bestSet ? { lbl: "Top setter", r: bestSet, txt: `${bestSet[8]} sets` } : null,
      bestLib ? { lbl: "Top libero", r: bestLib, txt: `${bestLib[10]} passes` } : null
    ].filter(Boolean);
    if (!pick.length) return "";
    return `<div class="s-standout-grid">${pick.map(x => `
      <div><span class="muted">${esc(x.lbl)}:</span> ${x.r[1] >= 0
        ? `<button type="button" class="quick-link" data-open-mmr="${x.r[1]}">${esc(x.r[0])}</button>`
        : `<b>${esc(x.r[0])}</b>`} <span class="muted">(${esc(x.txt)})</span></div>`).join("")}</div>`;
  }

  function renderSimplePlayer() {
    populateSimplePlayerSelect();
    const pl = mmrPlayers[state.profileIdx];
    if (!pl) return;
    const pbp = pbpByMmrIdx.get(pl.idx) || null;
    const key = pKey(pl.name, pl.id);
    const skills = getSimpleSkills(pl.idx);
    const partialPbp = isPartialPbp(pl, pbp);
    const badges = partialPbp ? [] : getTop3RoleBadges(key);
    const tl = pl.timeline;
    const last10 = tl.slice(-10);
    const l10W = last10.filter(g => g.won).length;

    document.getElementById("s-player-head").innerHTML = `<div class="s-player-head-flex">
      <div class="s-avatar">${esc(playerInitials(pl.name))}</div>
      <div style="min-width:0;">
        <h2>${esc(pl.name)} <span class="muted" style="font-weight:500;">${esc(pl.id)}</span>${roleTagsHtml(badges)}</h2>
        <p class="muted prose" style="margin-top:3px;">${esc(buildPlayerTakeaway(pl, pbp, skills))}</p>
      </div>
    </div>`;

    const vpmRank = pbp && pbp.qualified ? [...qualPlayers].sort((a, b) => b.vpm - a.vpm).findIndex(x => x.idx === pbp.idx) + 1 : 0;
    const vpmVal = pbp && pbp.qualified ? `${fmt(pbp.vpm, 1, true)}${pbp.vpm_se != null ? ` ±${fmt(pbp.vpm_se, 1)}` : ""}` : "";
    const vpmSub = pbp && pbp.qualified ? (partialPbp ? `Partial PBP: ${pbp.pbp_s} of ${pl.gp} games · ${pbp.rallies.toLocaleString()} rallies` : `Rank #${vpmRank} of ${qualPlayers.length} · ${pbp.rallies.toLocaleString()} rallies`) : "";
    const kpiCards = [
      pbp && pbp.qualified
        ? { lbl: "volleyball plus-minus", val: vpmVal, cls: pbp.vpm >= 0 ? "pos" : "neg", sub: vpmSub, tip: "Expected team point margin per 100 rallies above average from play-by-play recorded sessions only." }
        : { lbl: "peak rating", val: Math.round(pl.peak_elo).toLocaleString(), cls: "", sub: `Low: ${Math.round(pl.low_elo).toLocaleString()} · ${pl.gp} online games`, tip: "Highest match-by-match rating reached." },
      { lbl: "skill rating (mmr)", val: Math.round(pl.bt_mmr).toLocaleString(), cls: "", sub: `Rank #${pl.rank} of ${mmrPlayers.length} players`, tip: "Bradley-Terry rating adjusted for teammate and opponent strength." },
      { lbl: "match record", val: `${Math.round(pl.win_pct)}%`, cls: "", sub: `${pl.w}W - ${pl.l}L (${pl.gp} games)`, tip: "Online match wins, losses, and win percentage." },
      { lbl: "recent form", val: `${l10W}-${last10.length - l10W} last ${last10.length || 0}`, cls: "", sub: `Streak: ${fmtStreak(pl.cur_streak)} · Best: ${pl.longest_win}W`, tip: "Win-loss record over the last 10 recorded matches." }
    ];
    document.getElementById("s-player-kpis").innerHTML = kpiCards.map(c => `<div class="s-kpi-card" title="${esc(c.tip)}"><span class="s-kpi-lbl muted">${esc(c.lbl)}</span><div class="s-kpi-val tabnum ${c.cls}">${esc(c.val)}</div><span class="s-kpi-sub">${esc(c.sub)}</span></div>`).join("");

    const skEl = document.getElementById("s-player-skills");
    const boxHtml = renderBoxProfileHtml(pbp);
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
      skEl.innerHTML = partialPbp
        ? `${boxHtml}${roleHtml}<p class="muted" style="margin-top:8px;">Play-by-play role stats above cover ${pbp.pbp_s} recorded games (${pbp.rallies.toLocaleString()} rallies) out of ${pl.gp} total matches.</p>`
        : `${roleHtml}${pbp && pbp.box_r && pbp.box_m >= 3 ? `<p class="muted" style="margin-top:8px;">Box averages (${pbp.box_m} games, /100R): ${fmt(pbp.box_r.pts, 1)} pts · ${fmt(pbp.box_r.spk, 1)} spk · ${fmt(pbp.box_r.blk, 1)} blk · ${fmt(pbp.box_r.dig, 1)} dig · ${fmt(pbp.box_r.rcv, 1)} rcv · ${fmt(pbp.box_r.set, 1)} set · ${fmt(pbp.box_r.ast, 1)} ast · ${fmt(pbp.box_r.ace, 1)} ace.</p>` : ""}`;
    } else {
      const mPct = sPct(pl.bt_mmr, sMmrVals);
      skEl.innerHTML = `${boxHtml}
        <div class="s-skill-item">
          <div class="s-skill-top"><span class="s-skill-lbl">Overall rating rank</span><span class="s-skill-meta">${Math.round(pl.bt_mmr).toLocaleString()} · <b style="color:var(--ink);">${sTier(mPct)}</b> (${sOrd(mPct)} pct)</span></div>
          <div class="s-bar-track"><div class="s-bar-fill" style="width:${mPct}%;background:${sBarColor(mPct)};"></div></div>
        </div>
        <div class="s-skill-item">
          <div class="s-skill-top"><span class="s-skill-lbl">Win rate</span><span class="s-skill-meta">${Math.round(pl.win_pct)}% across ${pl.gp} online matches</span></div>
          <div class="s-bar-track"><div class="s-bar-fill" style="width:${Math.min(100, Math.round(pl.win_pct))}%;background:${pl.win_pct >= 50 ? "var(--pos)" : "var(--warn)"};"></div></div>
        </div>
        <p class="muted">Play-by-play role breakdowns appear once live court telemetry is recorded for this player (peak rating ${Math.round(pl.peak_elo).toLocaleString()}).</p>`;
    }

    const mu = computeMatchupsFor(pl.idx);
    const bestMate = [...mu].filter(x => x.withTot >= 2).sort((a, b) => (b.ww / b.withTot - a.ww / a.withTot) || b.withTot - a.withTot)[0];
    const freqMate = [...mu].filter(x => x.withTot >= 1).sort((a, b) => b.withTot - a.withTot)[0];
    const toughOpp = [...mu].filter(x => x.vsTot >= 2).sort((a, b) => (a.vw / a.vsTot - b.vw / b.vsTot) || b.vsTot - a.vsTot)[0];
    const lb = ROLE_STORE.libero.byKey.get(key) || ROLE_STORE.libero.byMmr.get(pl.idx);
    const sp = ROLE_STORE.spiker.byKey.get(key) || ROLE_STORE.spiker.byMmr.get(pl.idx);
    const br = pbp && pbp.box_r && pbp.box_m >= 3 ? pbp.box_r : null;
    const kvItems = [
      br ? { lbl: "Box scoring / 100R", val: `${fmt(br.pts, 1)} pts · ${fmt(br.spk, 1)} spk (${pbp.box_m}g)`, cls: "" } : null,
      pbp && pbp.box_m >= 5 && pbp.box_margin != null ? { lbl: "Box-score point margin", val: `${fmt(pbp.box_margin, 2, true)} / 100R (${pbp.box_m}g)`, cls: pbp.box_margin >= 0 ? "pos" : "neg" } : null,
      br && partialPbp ? { lbl: "Box defense / 100R", val: `${fmt(br.dig, 1)} dig · ${fmt(br.rcv, 1)} rcv · ${fmt(br.blk, 1)} blk`, cls: "" } : null,
      pbp && pbp.qualified ? { lbl: partialPbp ? "Rally RAPM (partial PBP)" : "Rally Adjusted Plus-Minus", val: fmt(pbp.rapm, 1, true), cls: pbp.rapm >= 0 ? "pos" : "neg" } : null,
      pbp && pbp.qualified && !partialPbp ? { lbl: "Expected Points Added", val: `${fmt(pbp.epa_100r, 2, true)} / 100R`, cls: pbp.epa_100r >= 0 ? "pos" : "neg" } : null,
      { lbl: "Best win streak", val: `${pl.longest_win} wins`, cls: pl.longest_win >= 5 ? "pos" : "" },
      { lbl: "Peak rating", val: Math.round(pl.peak_elo).toLocaleString(), cls: "" },
      lb && !partialPbp ? { lbl: "Libero clean pass rate", val: `${fmt(lb.clean, 1)}% (${lb.fc_n.toLocaleString()} passes)`, cls: lb.clean >= 94 ? "pos" : "" } : null,
      sp && !partialPbp ? { lbl: "Spiker kill rate", val: `${fmt(sp.kill_pct, 1)}% (${sp.att.toLocaleString()} swings)`, cls: "" } : null,
      bestMate ? { lbl: "Best duo partner", val: `${bestMate.name} (${bestMate.ww}-${bestMate.wl})`, mmrIdx: bestMate.idx } : null,
      freqMate && (!bestMate || freqMate.idx !== bestMate.idx) ? { lbl: "Most frequent teammate", val: `${freqMate.name} (${freqMate.ww}-${freqMate.wl})`, mmrIdx: freqMate.idx } : null,
      toughOpp ? { lbl: "Toughest opponent", val: `${toughOpp.name} (${toughOpp.vw}-${toughOpp.vl})`, mmrIdx: toughOpp.idx } : null
    ].filter(Boolean).slice(0, 8);

    const hlEl = document.getElementById("s-player-highlights");
    hlEl.innerHTML = `<div class="s-hl-grid">${kvItems.map(it => `<div class="s-hl-tile"><span class="muted">${esc(it.lbl)}</span><span class="s-hl-val tabnum ${it.cls || ""}">${it.mmrIdx !== undefined ? `<button type="button" class="quick-link" data-open-mmr="${it.mmrIdx}" style="font-size:0.95rem;font-weight:700;text-align:left;">${esc(it.val)}</button>` : esc(it.val)}</span></div>`).join("")}</div>`;
    syncPlayerNameLinks(hlEl);

    const selIdx = Math.min(state.profSelectedGame, Math.max(0, tl.length - 1));
    const rev = [...tl].reverse();
    const mEl = document.getElementById("s-player-matches");
    if (!tl.length) {
      mEl.innerHTML = `<p class="muted">No matches recorded.</p>`;
    } else {
      mEl.innerHTML = `<div class="s-match-list">${rev.slice(0, state.simpleMatchLimit).map(g => {
        const gi = g.gno - 1, isSel = gi === selIdx, dNum = Math.round(g.delta);
        const linkList = idxs => idxs.map(x => x < 0 ? `<span class="muted">[CPU]</span>` : `<button type="button" class="quick-link" data-open-mmr="${x}">${esc(mmrPlayers[x].name)}</button>`).join(", ") || "-";
        return `<div class="s-match-row ${isSel ? "is-selected" : ""}" data-sgi="${gi}">
          <div class="s-match-top">
            <span class="s-match-left"><span class="${g.won ? "s-pill-home" : "s-pill-away"}">${g.won ? "win" : "loss"}</span><span class="s-pill-score">${esc(g.setsStr)}</span><span class="muted">${esc(g.mode)} · ${esc(g.stage)}</span></span>
            <span><b class="${dNum >= 0 ? "pos" : "neg"}">${dNum >= 0 ? "+" : ""}${dNum}</b> rating <span class="muted">· ${esc(g.ts.slice(5))}</span></span>
          </div>
          ${isSel ? `<div class="s-match-recap"><div><span class="muted">With:</span> ${linkList(g.mates)}</div><div><span class="muted">Against:</span> ${linkList(g.opps)}</div>${renderMatchStandoutsHtml(g.matchIdx)}</div>` : ""}
        </div>`;
      }).join("")}</div>${rev.length > 10 ? `<div style="margin-top:10px;"><button type="button" class="btn btn-sm" id="s-m-more-btn">${state.simpleMatchLimit < rev.length ? `show all ${rev.length} matches` : "show recent 10"}</button></div>` : ""}`;
      mEl.querySelectorAll("[data-sgi]").forEach(row => row.addEventListener("click", () => { state.profSelectedGame = Number(row.dataset.sgi); renderSimplePlayer(); }));
      syncPlayerNameLinks(mEl);
      const mMore = document.getElementById("s-m-more-btn");
      if (mMore) mMore.addEventListener("click", () => { state.simpleMatchLimit = state.simpleMatchLimit > 10 ? 10 : rev.length; renderSimplePlayer(); });
    }

    const upEl = document.getElementById("s-player-upsell");
    upEl.innerHTML = upsellHtml(`Want ${pl.name}'s full rating chart, matchup table, and match-by-match stats?`, "switch to advanced", "profile");
    bindUpsellButtons(upEl);
  }

  // ROLE LEADERS TAB (MULTI-METRIC PER ROLE)
  function renderSimpleRoles() {
    if (!hasPbp) return;
    const roleKey = ROLE_CFG[state.simpleRole] ? state.simpleRole : "spiker";
    const cfg = ROLE_CFG[roleKey], st = ROLE_STORE[roleKey];
    document.querySelectorAll("#s-role-tabs [data-srole]").forEach(btn => {
      const on = btn.dataset.srole === roleKey;
      btn.classList.toggle("is-active", on);
      btn.setAttribute("aria-pressed", String(on));
    });
    document.getElementById("s-role-desc").textContent = cfg.desc;

    const q = state.simpleRoleSearch.trim().toLowerCase();
    const allRows = st.sorted.map((r, idx) => ({ r, rk: idx + 1, eff: cfg.eff(r) }));
    const filtered = allRows.filter(x => !q || x.r.name.toLowerCase().includes(q));
    const shown = filtered.slice(0, state.simpleRoleLimit);

    document.getElementById("s-role-count").textContent = `${filtered.length} qualified ${cfg.label.toLowerCase()}s`;
    const listEl = document.getElementById("s-role-list");
    listEl.style.setProperty("--role-cols", cfg.gridCols);
    if (!shown.length) {
      listEl.classList.remove("has-grid-head");
      listEl.innerHTML = `<p class="muted" style="padding:12px 4px;">No ${cfg.label.toLowerCase()}s match that filter.</p>`;
    } else {
      listEl.classList.add("has-grid-head");
      const headHtml = `<div class="s-role-head"><span>${esc(cfg.label.toLowerCase())}</span>${cfg.cols.map(c => `<span title="${esc(c.tip)}">${esc(c.lbl.toLowerCase())}</span>`).join("")}</div>`;
      const rowsHtml = shown.map(({ r, rk, eff }) => `<button type="button" class="s-row s-role-row" data-rrk="${rk}" title="${r.mmr_idx >= 0 ? `Open ${esc(r.name)}'s Player Card` : `Open full ${esc(cfg.label)} view in Advanced`}">
          <div class="s-row-left">
            ${rankBadgeHtml(rk)}
            <div class="s-row-main"><span class="s-row-title">${esc(r.name)}</span><span class="s-row-sub">${esc(cfg.sub(r))}</span></div>
          </div>
          ${cfg.cols.map(c => `<span class="s-role-col ${c.main ? "is-main" : ""}" style="${c.main ? `color:${cfg.ink};` : ""}">${esc(c.val(r, eff))}</span>`).join("")}
          <div class="s-role-mob">${cfg.cols.map(c => `<span>${esc(c.lbl)} <b style="color:${c.main ? cfg.ink : "var(--ink)"};">${esc(c.val(r, eff))}</b></span>`).join("")}</div>
        </button>`).join("");
      listEl.innerHTML = headHtml + rowsHtml;
      listEl.querySelectorAll("[data-rrk]").forEach(btn => btn.addEventListener("click", () => {
        const item = shown.find(x => x.rk === Number(btn.dataset.rrk));
        if (item) openRoleRowOrProfile(item.r, cfg.advTab);
      }));
    }

    const moreEl = document.getElementById("s-role-more-wrap");
    moreEl.innerHTML = filtered.length > 15 ? `<button type="button" class="btn btn-sm" id="s-role-more-btn">${state.simpleRoleLimit < filtered.length ? `show all ${filtered.length}` : "show top 15"}</button>` : "";
    const moreBtn = document.getElementById("s-role-more-btn");
    if (moreBtn) moreBtn.addEventListener("click", () => { state.simpleRoleLimit = state.simpleRoleLimit > 15 ? 15 : filtered.length; renderSimpleRoles(); });

    const upEl = document.getElementById("s-roles-upsell");
    upEl.innerHTML = upsellHtml(`Want error bars, sample-size sliders, and full ${cfg.label} charts?`, "switch to advanced", cfg.advTab);
    bindUpsellButtons(upEl);
  }

  // HEAD-TO-HEAD TAB
  function populateSimpleCompareSelects() {
    const selA = document.getElementById("s-cmp-a"), selB = document.getElementById("s-cmp-b");
    if (!selA || !selB) return;
    if (!selA.options.length) {
      [...mmrPlayers].sort((a, b) => b.gp - a.gp || b.bt_mmr - a.bt_mmr).forEach(p => {
        const lbl = `${p.name} (${p.gp} games · ${Math.round(p.bt_mmr)})`;
        selA.add(new Option(lbl, p.idx));
        selB.add(new Option(lbl, p.idx));
      });
    }
    selA.value = String(state.simpleCmpA);
    selB.value = String(state.simpleCmpB);
  }

  function renderSimpleCompare() {
    populateSimpleCompareSelects();
    const pA = mmrPlayers[state.simpleCmpA], pB = mmrPlayers[state.simpleCmpB];
    if (!pA || !pB) return;

    const qEl = document.getElementById("s-cmp-quick");
    if (qEl && mmrPlayers.length >= 2) {
      const topByGp = [...mmrPlayers].filter(m => m.idx !== state.simpleCmpA).sort((a, b) => b.gp - a.gp || b.bt_mmr - a.bt_mmr).slice(0, 5);
      qEl.innerHTML = `<span class="muted">Quick match:</span>` + topByGp.map(m => `<button type="button" class="quick-link" data-qcmp="${m.idx}">vs ${esc(m.name)}</button>`).join("");
      qEl.querySelectorAll("[data-qcmp]").forEach(btn => btn.addEventListener("click", () => { state.simpleCmpB = Number(btn.dataset.qcmp); renderSimpleCompare(); }));
    }

    const pbpA = pbpByMmrIdx.get(pA.idx) || null, pbpB = pbpByMmrIdx.get(pB.idx) || null;
    const skA = new Map(getSimpleSkills(pA.idx).map(s => [s.key, s]));
    const skB = new Map(getSimpleSkills(pB.idx).map(s => [s.key, s]));
    const sharedInfo = computeMatchupsFor(pA.idx).find(x => x.idx === pB.idx);

    const bannerHtml = `<div class="s-h2h-banner">
      <button type="button" class="s-h2h-pill s-pill-home" style="max-width:none;" data-open-mmr="${pA.idx}">${esc(pA.name)}</button>
      <span class="s-pill-score">vs</span>
      <button type="button" class="s-h2h-pill s-pill-away" style="max-width:none;" data-open-mmr="${pB.idx}">${esc(pB.name)}</button>
    </div>`;
    const sideHtml = (pl, pbp, isB) => `<div class="s-h2h-side">
      <div class="between"><h3><span class="dot" style="background:${isB ? "var(--role-spiker)" : "var(--role-libero)"};"></span>${esc(pl.name)}</h3><button type="button" class="quick-link" data-open-mmr="${pl.idx}">open card</button></div>
      <div class="tabnum" style="font-family:var(--font-display);font-size:var(--text-heading);font-weight:700;">${Math.round(pl.bt_mmr).toLocaleString()} mmr <span class="muted" style="font-weight:600;">(#${pl.rank})</span></div>
      <div class="muted tabnum">${pl.w}-${pl.l} (${Math.round(pl.win_pct)}% win rate) · ${pbp && pbp.qualified ? `${fmt(pbp.vpm, 1, true)} VPM` : `Peak ${Math.round(pl.peak_elo).toLocaleString()}`}</div>
    </div>`;

    const h2hLine = sharedInfo && sharedInfo.shared > 0
      ? `Played <b>${sharedInfo.shared}</b> shared games: ${esc(pA.name)} is <b>${sharedInfo.vw}-${sharedInfo.vl}</b> against ${esc(pB.name)}, and <b>${sharedInfo.ww}-${sharedInfo.wl}</b> as teammates.`
      : `No shared online matches recorded between ${esc(pA.name)} and ${esc(pB.name)} yet.`;
    const sumEl = document.getElementById("s-cmp-summary");
    sumEl.innerHTML = `${bannerHtml}<div class="s-h2h-pair">${sideHtml(pA, pbpA, false)}${sideHtml(pB, pbpB, true)}</div><div class="band muted">${h2hLine}</div>`;
    syncPlayerNameLinks(sumEl);

    const hasQual = (pbpA && pbpA.qualified) || (pbpB && pbpB.qualified);
    const pbpRow = (lbl, key, vals, d) => !hasQual ? null : {
      lbl,
      aPct: pbpA && pbpA.qualified ? sPct(pbpA[key], vals) : null,
      bPct: pbpB && pbpB.qualified ? sPct(pbpB[key], vals) : null,
      aTxt: pbpA && pbpA.qualified ? fmt(pbpA[key], d, true) : "-",
      bTxt: pbpB && pbpB.qualified ? fmt(pbpB[key], d, true) : "-"
    };
    const rows = [
      pbpRow("overall impact (vpm)", "vpm", sQualVpmVals, 1),
      pbpRow("rally adjusted +/-", "rapm", sQualRapmVals, 1),
      pbpRow("expected points added", "epa_100r", sQualEpaVals, 2),
      { lbl: "skill rating (mmr)", aPct: sPct(pA.bt_mmr, sMmrVals), bPct: sPct(pB.bt_mmr, sMmrVals), aTxt: Math.round(pA.bt_mmr).toLocaleString(), bTxt: Math.round(pB.bt_mmr).toLocaleString() },
      { lbl: "win rate", aPct: Math.min(99, Math.max(1, Math.round(pA.win_pct))), bPct: Math.min(99, Math.max(1, Math.round(pB.win_pct))), aTxt: `${Math.round(pA.win_pct)}%`, bTxt: `${Math.round(pB.win_pct)}%` },
      ...ROLE_ORDER.map(k => {
        const a = skA.get(k), b = skB.get(k);
        return (a || b) ? { lbl: ROLE_CFG[k].label.toLowerCase(), aPct: a ? a.pct : null, bPct: b ? b.pct : null, aTxt: a ? a.primaryStat : "-", bTxt: b ? b.primaryStat : "-" } : null;
      })
    ].filter(Boolean);

    document.getElementById("s-cmp-bars").innerHTML = `<div class="s-cmp-list">${rows.map(r => {
      const aWin = r.aPct !== null && (r.bPct === null || r.aPct > r.bPct);
      const bWin = r.bPct !== null && (r.aPct === null || r.bPct > r.aPct);
      return `<div class="s-cmp-item">
        <div class="between tabnum">
          <span style="color:var(--pos);font-weight:${aWin ? 800 : 600};">${esc(r.aTxt)}</span>
          <span style="font-family:var(--font-display);font-weight:700;color:var(--ink-muted);font-size:0.82rem;">${esc(r.lbl)}</span>
          <span style="color:var(--neg);font-weight:${bWin ? 800 : 600};">${esc(r.bTxt)}</span>
        </div>
        <div class="s-cmp-bars">
          <div class="s-cmp-track is-a"><div class="s-cmp-fill" style="width:${r.aPct ?? 0}%;background:var(--role-libero);"></div></div>
          <div class="s-cmp-track"><div class="s-cmp-fill" style="width:${r.bPct ?? 0}%;background:var(--role-spiker);"></div></div>
        </div>
      </div>`;
    }).join("")}</div>`;

    const upEl = document.getElementById("s-cmp-upsell");
    upEl.innerHTML = upsellHtml("Want the full radar chart, advanced efficiency table, and all metrics side by side?", "switch to advanced", "compare");
    bindUpsellButtons(upEl);
  }

  // SIMPLE NAVIGATION & MODE SWITCHER
  function renderSimpleActiveTab() {
    if (state.simpleTab === "home") renderSimpleHome();
    else if (state.simpleTab === "player") renderSimplePlayer();
    else if (state.simpleTab === "roles") renderSimpleRoles();
    else if (state.simpleTab === "compare") renderSimpleCompare();
  }

  function switchSimpleTab(tabName) {
    if (!hasPbp && (tabName === "home" || tabName === "roles")) tabName = "player";
    state.simpleTab = tabName;
    document.querySelectorAll("#nav-tabs-simple .tab-btn").forEach(b => b.setAttribute("aria-selected", b.dataset.simpleTab === tabName ? "true" : "false"));
    document.querySelectorAll("#simple-root .simple-panel").forEach(p => p.classList.add("hidden"));
    document.getElementById("simple-" + tabName).classList.remove("hidden");
    renderSimpleActiveTab();
  }

  function openSimplePlayer(mmrIdx) {
    if (mmrIdx < 0 || mmrIdx >= mmrPlayers.length) return;
    state.profileIdx = mmrIdx;
    const pl = mmrPlayers[mmrIdx];
    state.profSelectedGame = Math.max(0, pl.timeline.length - 1);
    state.simpleMatchLimit = 10;
    const pbp = pbpByMmrIdx.get(mmrIdx);
    if (pbp) { state.pinned = pbp; state.pinnedMmr = null; }
    else { state.pinned = null; state.pinnedMmr = pl; }
    switchSimpleTab("player");
  }

  function handleSimpleSearchPick(item) {
    if (item.mmr) { openSimplePlayer(item.mmr.idx); return; }
    if (item.pbp) { state.pinned = item.pbp; state.pinnedMmr = null; setViewMode("advanced", { targetTab: "scatter" }); }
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
    document.getElementById("open-glossary").classList.toggle("hidden", isSimple);
    document.getElementById("footer-glossary").classList.toggle("hidden", isSimple);

    const m = SITE_DATA.meta;
    document.getElementById("hdr-sub").textContent = isSimple
      ? `${m.mmr_matches} matches · ${m.mmr_players} players`
      : [`${m.mmr_matches} matches`, `${m.mmr_players} players`, m.has_pbp ? `${m.pbp_rallies.toLocaleString()} rallies (${m.pbp_qualified} qualified)` : (m.box_matches ? `${m.box_matches} box matches` : "")].filter(Boolean).join(" · ");
    renderSearchDropdown();
  }

  function setViewMode(nextMode, opts = {}) {
    const mode = nextMode === "advanced" ? "advanced" : "simple";
    const { persist = true, syncUrl = true, targetTab = null, fromInit = false } = opts;
    let advTab = targetTab || state.tab;

    if (!fromInit && mode === "advanced") {
      const profSel = document.getElementById("prof-select");
      if (profSel) profSel.value = String(state.profileIdx);
      const matchups = computeMatchupsFor(state.profileIdx);
      state.minShared = matchups.some(x => x.shared >= 2) ? 2 : 1;
      document.getElementById("min-shared").value = state.minShared;
      document.getElementById("min-shared-val").textContent = state.minShared;

      if (hasPbp) {
        const pA = pbpByMmrIdx.get(state.simpleCmpA), pB = pbpByMmrIdx.get(state.simpleCmpB);
        if (pA) { state.cmpA = pA.idx; document.getElementById("cmp-a").value = pA.idx; }
        if (pB) { state.cmpB = pB.idx; document.getElementById("cmp-b").value = pB.idx; }
      }
      if (!targetTab) {
        if (state.simpleTab === "player") advTab = "profile";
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
        if (state.pinned && state.pinned.mmr_idx >= 0) state.profileIdx = state.pinned.mmr_idx;
        else if (state.pinnedMmr) state.profileIdx = state.pinnedMmr.idx;
      }
      const plA = players[state.cmpA], plB = players[state.cmpB];
      if (plA && plA.mmr_idx >= 0) state.simpleCmpA = plA.mmr_idx;
      if (plB && plB.mmr_idx >= 0) state.simpleCmpB = plB.mmr_idx;

      if (state.tab === "profile") state.simpleTab = "player";
      else if (state.tab === "compare") state.simpleTab = "compare";
      else if (["spiker", "setter", "libero"].includes(state.tab)) { state.simpleTab = "roles"; state.simpleRole = state.tab; }
      else if (state.tab === "specialists") { state.simpleTab = "roles"; state.simpleRole = state.specMode === "blk" ? "blk" : "srv"; }
      else state.simpleTab = hasPbp ? "home" : "player";
    }

    state.viewMode = mode;
    if (persist) { try { localStorage.setItem(VIEW_MODE_KEY, mode); } catch (_) {} }
    if (syncUrl) {
      try {
        const url = new URL(window.location.href);
        url.searchParams.set("mode", mode);
        window.history.replaceState(null, "", url.toString());
      } catch (_) {}
    }

    syncModeChrome();
    if (mode === "simple") switchSimpleTab(state.simpleTab);
    else switchTab(advTab);
  }

  document.getElementById("mode-btn-simple").addEventListener("click", () => { if (state.viewMode !== "simple") setViewMode("simple"); });
  document.getElementById("mode-btn-advanced").addEventListener("click", () => { if (state.viewMode !== "advanced") setViewMode("advanced"); });
  document.querySelectorAll("#nav-tabs-simple .tab-btn").forEach(btn => btn.addEventListener("click", () => switchSimpleTab(btn.dataset.simpleTab)));
  document.getElementById("s-lb-impact-btn").addEventListener("click", () => { state.simpleLbMode = "impact"; state.simpleLbLimit = 15; renderSimpleHome(); });
  document.getElementById("s-lb-mmr-btn").addEventListener("click", () => { state.simpleLbMode = "mmr"; state.simpleLbLimit = 15; renderSimpleHome(); });
  document.getElementById("s-player-select").addEventListener("change", e => openSimplePlayer(Number(e.target.value)));
  document.getElementById("s-player-cmp-btn").addEventListener("click", () => {
    state.simpleCmpA = state.profileIdx;
    if (state.simpleCmpB === state.simpleCmpA && mmrPlayers.length > 1) state.simpleCmpB = mmrPlayers.find(m => m.idx !== state.simpleCmpA).idx;
    switchSimpleTab("compare");
  });
  document.getElementById("s-player-adv-link").addEventListener("click", () => setViewMode("advanced", { targetTab: "profile" }));
  document.querySelectorAll("#s-role-tabs [data-srole]").forEach(btn => btn.addEventListener("click", () => { state.simpleRole = btn.dataset.srole; state.simpleRoleLimit = 15; renderSimpleRoles(); }));
  document.getElementById("s-role-search").addEventListener("input", e => { state.simpleRoleSearch = e.target.value; renderSimpleRoles(); });
  document.getElementById("s-cmp-a").addEventListener("change", e => { state.simpleCmpA = Number(e.target.value); renderSimpleCompare(); });
  document.getElementById("s-cmp-b").addEventListener("change", e => { state.simpleCmpB = Number(e.target.value); renderSimpleCompare(); });
  document.getElementById("s-cmp-swap").addEventListener("click", () => { const tmp = state.simpleCmpA; state.simpleCmpA = state.simpleCmpB; state.simpleCmpB = tmp; renderSimpleCompare(); });

  if (!hasPbp) ["home", "roles"].forEach(t => document.querySelector(`[data-simple-tab="${t}"]`).classList.add("hidden"));

  (function initViewMode() {
    let urlMode = null;
    try { urlMode = new URLSearchParams(window.location.search).get("mode"); } catch (_) {}
    const qMode = urlMode ? urlMode.trim().toLowerCase() : null;
    let savedMode = null;
    try { savedMode = localStorage.getItem(VIEW_MODE_KEY); } catch (_) {}
    const initial = (qMode === "simple" || qMode === "advanced") ? qMode : (savedMode === "simple" || savedMode === "advanced" ? savedMode : "simple");
    setViewMode(initial, { persist: false, syncUrl: false, fromInit: true });
  })();
