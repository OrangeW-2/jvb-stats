  // Theme initialization & toggle (Just Volleyball Light default, Dark option)
  const rawTheme = storageGet("jv_theme", "light");
  const savedTheme = (rawTheme === "dark" || rawTheme === "light") ? rawTheme : "light";
  document.documentElement.setAttribute("data-theme", savedTheme);
  const themeBtn = document.getElementById("theme-toggle");
  const SUN_SVG = `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41"/></svg>`;
  const MOON_SVG = `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/></svg>`;
  function syncThemeBtn() {
    if (!themeBtn) return;
    const toDark = (document.documentElement.getAttribute("data-theme") || "light") === "light";
    themeBtn.innerHTML = `${toDark ? MOON_SVG : SUN_SVG}<span>${toDark ? "dark" : "light"}</span>`;
    themeBtn.setAttribute("aria-label", toDark ? "Switch to dark theme" : "Switch to light theme");
  }
  syncThemeBtn();
  if (themeBtn) {
    themeBtn.addEventListener("click", () => {
      const nxt = (document.documentElement.getAttribute("data-theme") || "light") === "dark" ? "light" : "dark";
      document.documentElement.setAttribute("data-theme", nxt);
      storageSet("jv_theme", nxt);
      syncThemeBtn();
    });
  }

  const KOFI_URL = "https://ko-fi.com/orangew_";
  const ARCH_NAMES = ["Elite Both", "Pure Efficiency", "Effective Anchor", "Developing", "Box-Only (<100R)"];
  const ARCH_COLORS = ["var(--chart-1)", "var(--chart-2)", "var(--chart-3)", "var(--chart-4)", "var(--chart-5)"];
  const IS_SPLIT_DATA = !!(SITE_DATA.meta && SITE_DATA.meta.split);

  const _supRaw = SITE_DATA.supporters || {};
  const SUPPORTER_MMR = new Set(Array.isArray(_supRaw.mmr) ? _supRaw.mmr : []);
  const SUPPORTER_PBP = new Set(Array.isArray(_supRaw.pbp) ? _supRaw.pbp : []);
  const OWNER_MMR = new Set(Array.isArray(_supRaw.owner_mmr) ? _supRaw.owner_mmr : []);
  const OWNER_PBP = new Set(Array.isArray(_supRaw.owner_pbp) ? _supRaw.owner_pbp : []);
  const SUPPORTER_KEYS = new Set();
  const OWNER_KEYS = new Set();

  const _conRaw = SITE_DATA.contributors || {};
  const CONTRIB_MMR_N = new Map((Array.isArray(_conRaw.mmr) ? _conRaw.mmr : []).map(([i, n]) => [i, n]));
  const CONTRIB_PBP_N = new Map((Array.isArray(_conRaw.pbp) ? _conRaw.pbp : []).map(([i, n]) => [i, n]));
  const CONTRIB_KEY_N = new Map();

  const _blRaw = SITE_DATA.blacklist || {};
  const BLACKLIST_MMR = new Map((Array.isArray(_blRaw.mmr) ? _blRaw.mmr : []).map(e => Array.isArray(e) ? [e[0], String(e[1] || "Cheating")] : [e, "Cheating"]));
  const BLACKLIST_PBP = new Map((Array.isArray(_blRaw.pbp) ? _blRaw.pbp : []).map(e => Array.isArray(e) ? [e[0], String(e[1] || "Cheating")] : [e, "Cheating"]));
  const BLACKLIST_KEYS = new Map();

  let _mmrRankSeq = 0;
  const mmrPlayers = SITE_DATA.mmr_players.map((r, i) => {
    const nm = safeName(r[0], r[1]);
    const blReason = BLACKLIST_MMR.get(i) || "";
    const isBl = Boolean(blReason);
    const isOwner = !isBl && OWNER_MMR.has(i), isSup = !isBl && (isOwner || SUPPORTER_MMR.has(i));
    const contribN = isBl ? 0 : (CONTRIB_MMR_N.get(i) || 0);
    if (isBl) BLACKLIST_KEYS.set(nm + "::" + r[1], blReason);
    if (isSup) SUPPORTER_KEYS.add(nm + "::" + r[1]);
    if (isOwner) OWNER_KEYS.add(nm + "::" + r[1]);
    if (contribN) CONTRIB_KEY_N.set(nm + "::" + r[1], contribN);
    return {
      idx: i, rank: isBl ? null : ++_mmrRankSeq, name: nm, id: r[1], bt_mmr: r[2], elo_mmr: r[3],
      gp: r[4], w: r[5], l: r[6], bt_se: r[7] ?? null,
      official_rk: (r[8] !== undefined && r[8] !== null) ? r[8] : null,
      win_pct: r[4] ? (100 * r[5] / r[4]) : 0,
      peak_elo: r[9] ?? r[3], low_elo: r[10] ?? r[3], cur_streak: r[11] ?? 0, longest_win: r[12] ?? 0,
      is_blacklisted: isBl, blacklist_reason: blReason,
      is_supporter: isSup, is_owner: isOwner, is_contributor: contribN > 0, contrib_n: contribN,
      timeline: IS_SPLIT_DATA ? null : [], _perf: null, _hist: null,
      _rad: (!IS_SPLIT_DATA && SITE_DATA.player_radars) ? (SITE_DATA.player_radars[String(i)] || null) : null
    };
  });
  const eligibleMmrPlayers = mmrPlayers.filter(m => !m.is_blacklisted);
  const rankedMmrPlayers = Array.isArray(SITE_DATA.ranked_mmr_players)
    ? SITE_DATA.ranked_mmr_players.map(r => {
        const base = mmrPlayers[r[0]];
        if (!base) return null;
        return {
          idx: r[0], name: base.name, id: base.id, bt_mmr: r[1], elo_mmr: r[2],
          gp: r[3], w: r[4], l: r[5], bt_se: r[6] ?? null,
          win_pct: r[3] ? (100 * r[4] / r[3]) : 0, cur_streak: 0,
          is_blacklisted: !!base.is_blacklisted, blacklist_reason: base.blacklist_reason || "",
          is_supporter: !!base.is_supporter, is_owner: !!base.is_owner,
        };
      }).filter(Boolean)
    : [];

  function computeAllPlayerMatchStats() {
    const eloByIdx = new Float64Array(mmrPlayers.length);
    eloByIdx.fill(1500.0);
    let cpuElo = 1500.0;
    const getE = i => (i < 0 ? cpuElo : eloByIdx[i]);
    const addE = (i, d) => { if (i < 0) cpuElo += d; else eloByIdx[i] += d; };
    SITE_DATA.matches.forEach((m, mi) => {
      const [ts, mode, stage, sa, sb, wA, tA, tB, isRanked] = m, ranked = !!isRanked;
      const rA = tA.reduce((s, x) => s + getE(x), 0) / tA.length, rB = tB.reduce((s, x) => s + getE(x), 0) / tB.length;
      const dA = 32.0 * ((wA ? 1.0 : 0.0) - 1.0 / (1.0 + Math.pow(10.0, (rB - rA) / 400.0)));
      tA.forEach(x => addE(x, dA));
      tB.forEach(x => addE(x, -dA));
      const pushSide = (team, oppTeam, won, setsStr, delta) => {
        const seen = new Set();
        team.forEach(pi => {
          if (pi < 0 || seen.has(pi)) return;
          seen.add(pi);
          const pl = mmrPlayers[pi], eloNow = eloByIdx[pi], gno = pl.timeline.length + 1;
          pl.timeline.push({ gno, matchIdx: mi, ts, mode, stage, won, setsStr, elo: eloNow, delta, ranked, mates: team.filter(x => x !== pi), opps: oppTeam.slice() });
          if (gno === 1) { pl.peak_elo = eloNow; pl.low_elo = eloNow; }
          else { if (eloNow > pl.peak_elo) pl.peak_elo = eloNow; if (eloNow < pl.low_elo) pl.low_elo = eloNow; }
          if (won) { pl.cur_streak = pl.cur_streak > 0 ? pl.cur_streak + 1 : 1; if (pl.cur_streak > pl.longest_win) pl.longest_win = pl.cur_streak; }
          else { pl.cur_streak = pl.cur_streak < 0 ? pl.cur_streak - 1 : -1; }
        });
      };
      pushSide(tA, tB, !!wA, `${sa}-${sb}`, dA);
      pushSide(tB, tA, !wA, `${sb}-${sa}`, -dA);
    });
  }
  if (!IS_SPLIT_DATA && Array.isArray(SITE_DATA.matches)) computeAllPlayerMatchStats();

  function mapPbpRow(r, i, isRanked) {
    const nm = safeName(r[0], r[1]);
    const blReason = (r[2] >= 0 ? BLACKLIST_MMR.get(r[2]) : "") || (!isRanked ? (BLACKLIST_PBP.get(i) || "") : "") || (BLACKLIST_KEYS.get(nm + "::" + r[1]) || "");
    const isBl = Boolean(blReason);
    const isOwner = !isBl && ((r[2] >= 0 && OWNER_MMR.has(r[2])) || (!isRanked && OWNER_PBP.has(i)) || OWNER_KEYS.has(nm + "::" + r[1]));
    const isSup = !isBl && (isOwner || (r[2] >= 0 && SUPPORTER_MMR.has(r[2])) || (!isRanked && SUPPORTER_PBP.has(i)) || SUPPORTER_KEYS.has(nm + "::" + r[1]));
    const contribN = isBl ? 0 : ((r[2] >= 0 ? CONTRIB_MMR_N.get(r[2]) : 0) || (!isRanked ? (CONTRIB_PBP_N.get(i) || 0) : 0) || (CONTRIB_KEY_N.get(nm + "::" + r[1]) || 0));
    if (isBl) BLACKLIST_KEYS.set(nm + "::" + r[1], blReason);
    if (isSup) SUPPORTER_KEYS.add(nm + "::" + r[1]);
    if (isOwner) OWNER_KEYS.add(nm + "::" + r[1]);
    if (contribN) CONTRIB_KEY_N.set(nm + "::" + r[1], contribN);
    return {
      idx: i, name: nm, id: r[1], mmr_idx: r[2], arch: r[3], qualified: r[3] !== 4,
      vpm: r[4], o_vpm: r[5], d_vpm: r[6], v_eff: r[7], epa_100r: r[8], o_epa_100r: r[9], d_epa_100r: r[10],
      usage: r[11], true_hit: r[12], att: r[13], true_ace: r[14], srv_err: r[15], shank: r[16],
      rapm: r[17], srv_rapm: r[18], side_rapm: r[19], v_war: r[20], slot_exp: r[21], rallies: r[22], touches: r[23],
      bt_mmr: r[24], elo_mmr: r[25], mmr_gp: r[26], mmr_w: r[27], mmr_l: r[28],
      box_m: r[29], box_mvp_r: r[30], box_margin: r[31], box_bpm8: r[32],
      vpm_se: r[33] ?? null, rec_vpm: r[34] ?? null, rec_veff: r[35] ?? null, rec_r: r[36] ?? 0, pbp_s: r[37] ?? 0,
      box_r: r[38] ? { pts: r[38][0], spk: r[38][1], blk: r[38][2], rcv: r[38][3], set: r[38][4], ast: r[38][5], ace: r[38][6], dig: r[38][7] } : null,
      is_blacklisted: isBl, blacklist_reason: blReason,
      is_supporter: isSup, is_owner: isOwner, is_contributor: contribN > 0, contrib_n: contribN,
      custom_vpm: r[4], custom_war: r[20]
    };
  }
  const players = SITE_DATA.pbp_players.map((r, i) => mapPbpRow(r, i, false));
  const rankedPlayers = Array.isArray(SITE_DATA.ranked_pbp_players) ? SITE_DATA.ranked_pbp_players.map((r, i) => mapPbpRow(r, i, true)) : [];

  const BL_BAN_SVG = `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9.5"/><path d="M5.3 5.3l13.4 13.4"/></svg>`;
  const BL_BAN_LG_SVG = `<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9.5"/><path d="M5.3 5.3l13.4 13.4"/></svg>`;
  function blacklistReason(r) {
    if (r === null || r === undefined) return "";
    if (typeof r === "number") return r >= 0 ? (BLACKLIST_MMR.get(r) || "") : "";
    if (r.blacklist_reason) return r.blacklist_reason;
    if (typeof r.mmr_idx === "number" && r.mmr_idx >= 0 && BLACKLIST_MMR.has(r.mmr_idx)) return BLACKLIST_MMR.get(r.mmr_idx);
    if (typeof r.idx === "number" && r.idx >= 0) {
      if (mmrPlayers[r.idx] === r && BLACKLIST_MMR.has(r.idx)) return BLACKLIST_MMR.get(r.idx);
      if (players[r.idx] === r && BLACKLIST_PBP.has(r.idx)) return BLACKLIST_PBP.get(r.idx);
    }
    return (r.name && r.id && BLACKLIST_KEYS.get(r.name + "::" + r.id)) || "";
  }
  function isBlacklistedRow(r) { return Boolean(blacklistReason(r)); }
  function blacklistTagHtml(r) {
    const reason = blacklistReason(r);
    if (!reason) return "";
    const tag = reason.toLowerCase() === "cheating" ? "cheater" : "blacklisted";
    return `<span class="bl-tag" title="${esc(`Blacklisted for ${reason.toLowerCase()}`)}" aria-label="${esc(`Blacklisted: ${reason}`)}">${tag}</span>`;
  }
  function blacklistPillHtml(reason) {
    if (!reason) return "";
    return `<span class="bl-pill" title="${esc(`Permanently blacklisted for ${reason.toLowerCase()} — stripped from all leaderboards`)}">${BL_BAN_SVG}<span>Blacklisted · ${esc(reason)}</span></span>`;
  }
  function blacklistShameBannerHtml(name, reason) {
    if (!reason) return "";
    const isCheat = reason.toLowerCase() === "cheating";
    const head = isCheat ? "Blacklisted for cheating" : `Blacklisted · ${reason}`;
    const desc = isCheat
      ? `<b>${esc(name)}</b> was caught cheating and permanently blacklisted from jvb-stats. Stripped from all leaderboards, rankings, and awards — this profile stays archived in red as a public wall of shame.`
      : `<b>${esc(name)}</b> has been permanently blacklisted from jvb-stats (${esc(reason)}) and stripped from all leaderboards, rankings, and awards.`;
    return `<div class="bl-shame-banner" role="alert">
      <span class="bl-shame-ico" aria-hidden="true">${BL_BAN_LG_SVG}</span>
      <div class="bl-shame-body">
        <div class="bl-shame-head"><span class="bl-shame-title">${esc(head)}</span><span class="bl-shame-stamp">Disqualified</span></div>
        <div class="bl-shame-desc">${desc}</div>
      </div>
    </div>`;
  }

  const SUP_SPARK_SVG = `<svg width="12" height="12" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><path d="M8 1l1.7 4.7L14.5 7.5 9.7 9.3 8 14 6.3 9.3 1.5 7.5l4.8-1.8z"/></svg>`;
  const SUP_BALL_SVG = `<svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="12" cy="12" r="9.5"/><path d="M12 12c2.2-3.5 1-7.5 0-9.5M12 12c3 2.8 6.8 2.8 9.2 1.8M12 12c-4.5 0-7.5 2.5-8.5 5.2"/></svg>`;
  function isOwnerRow(r) {
    if (!r || isBlacklistedRow(r)) return false;
    if (r.is_owner) return true;
    if (typeof r.mmr_idx === "number" && r.mmr_idx >= 0 && OWNER_MMR.has(r.mmr_idx)) return true;
    return !!(r.name && r.id && OWNER_KEYS.has(r.name + "::" + r.id));
  }
  function isSupporterRow(r) {
    if (!r || isBlacklistedRow(r)) return false;
    if (r.is_supporter || isOwnerRow(r)) return true;
    if (typeof r.mmr_idx === "number" && r.mmr_idx >= 0 && SUPPORTER_MMR.has(r.mmr_idx)) return true;
    return !!(r.name && r.id && SUPPORTER_KEYS.has(r.name + "::" + r.id));
  }
  function supporterMarkHtml(r) {
    if (isOwnerRow(r)) return `<span class="sup-mark is-owner" title="jvb-stats Owner" aria-label="Site Owner">${SUP_SPARK_SVG}</span>`;
    return isSupporterRow(r) ? `<span class="sup-mark" title="jvb-stats Supporter" aria-label="Supporter">${SUP_SPARK_SVG}</span>` : "";
  }
  const CONTRIB_SVG = `<svg width="11" height="11" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8 10.5V2.5M4.5 6 8 2.5 11.5 6M2.5 12.5h11"/></svg>`;
  function contribUploadCount(r) {
    if (!r || isBlacklistedRow(r)) return 0;
    if (r.contrib_n) return r.contrib_n;
    if (typeof r.mmr_idx === "number" && r.mmr_idx >= 0 && CONTRIB_MMR_N.has(r.mmr_idx)) return CONTRIB_MMR_N.get(r.mmr_idx);
    return (r.name && r.id && CONTRIB_KEY_N.get(r.name + "::" + r.id)) || 0;
  }
  function isContributorRow(r) { return contribUploadCount(r) > 0; }
  function contributorMarkHtml(r) {
    const n = contribUploadCount(r);
    return n > 0 ? `<span class="contrib-mark" title="Replay Contributor (${n} uploads)" aria-label="Contributor">${CONTRIB_SVG}</span>` : "";
  }
  function contributorPillHtml(n) {
    return n > 0 ? `<span class="contrib-pill" title="Uploaded ${n} replay bundles to keep jvb-stats updated">${CONTRIB_SVG}<span>Contributor</span></span>` : "";
  }
  function supporterPillHtml(isSup) {
    return isSup ? `<a class="sup-pill" href="${KOFI_URL}" target="_blank" rel="noopener noreferrer" title="Helps keep jvb-stats running on Ko-fi">${SUP_BALL_SVG}<span>Supporter</span></a>` : "";
  }
  const SUPPORTERS_VISIBLE_ROWS = 3;
  let _cachedSupporterRoster = null;
  function _shuffleSupporters(arr) {
    for (let i = arr.length - 1; i > 0; i--) {
      const j = Math.floor(Math.random() * (i + 1));
      [arr[i], arr[j]] = [arr[j], arr[i]];
    }
    return arr;
  }
  function getSupporterRoster() {
    if (_cachedSupporterRoster) return _cachedSupporterRoster;
    const owners = [], others = [], seenMmr = new Set();
    const pushEntry = e => (e.is_owner ? owners : others).push(e);
    mmrPlayers.forEach(m => {
      if (!isSupporterRow(m)) return;
      seenMmr.add(m.idx);
      const pbp = pbpByMmrIdx.get(m.idx) || null;
      pushEntry({ name: m.name, id: m.id, mmr: m, pbp, is_supporter: true, is_owner: isOwnerRow(m) || isOwnerRow(pbp) });
    });
    players.forEach(p => {
      if (!isSupporterRow(p) || (p.mmr_idx >= 0 && seenMmr.has(p.mmr_idx))) return;
      pushEntry({ name: p.name, id: p.id, mmr: null, pbp: p, is_supporter: true, is_owner: isOwnerRow(p) });
    });
    owners.sort((a, b) => a.name.localeCompare(b.name, undefined, { sensitivity: "base" }));
    _cachedSupporterRoster = [...owners, ..._shuffleSupporters(others)];
    return _cachedSupporterRoster;
  }
  function renderSupportersPanel(panelEl, listEl, countEl, openMmr, openPbp) {
    if (!panelEl || !listEl) return;
    const roster = getSupporterRoster();
    if (!roster.length) { panelEl.classList.add("hidden"); return; }
    panelEl.classList.remove("hidden");
    const scrolls = roster.length > SUPPORTERS_VISIBLE_ROWS;
    listEl.classList.toggle("is-scrollable", scrolls);
    if (countEl) {
      countEl.textContent = String(roster.length);
      countEl.classList.toggle("hidden", !scrolls);
    }
    listEl.innerHTML = roster.map((s, i) => {
      const meta = s.mmr
        ? `#${s.mmr.rank} · ${Math.round(s.mmr.bt_mmr).toLocaleString()} mmr`
        : (s.pbp ? `${s.pbp.rallies.toLocaleString()} rallies` : "");
      const icoTitle = s.is_owner ? "jvb-stats Owner" : "jvb-stats Supporter";
      const tip = s.is_owner ? `jvb-stats Owner · Open ${s.name}'s Player Card` : `Open ${s.name}'s Player Card`;
      return `<button type="button" class="s-sup-row${s.is_owner ? " is-owner" : ""}" data-sup-i="${i}" title="${esc(tip)}">
        <span class="s-row-left"><span class="s-sup-ico" title="${icoTitle}" aria-label="${icoTitle}">${SUP_SPARK_SVG}</span><span class="s-row-title is-supporter">${esc(s.name)}</span></span>
        ${meta ? `<span class="s-sup-meta">${esc(meta)}</span>` : ""}
      </button>`;
    }).join("");
    listEl.querySelectorAll("[data-sup-i]").forEach(btn => btn.addEventListener("click", () => {
      const s = roster[Number(btn.dataset.supI)];
      if (!s) return;
      if (s.mmr && typeof openMmr === "function") openMmr(s.mmr.idx);
      else if (s.pbp && typeof openPbp === "function") openPbp(s.pbp.idx);
    }));
  }
  const rankedPbpByMmrIdx = new Map();
  rankedPlayers.forEach(p => { if (p.mmr_idx >= 0) rankedPbpByMmrIdx.set(p.mmr_idx, p); });

  const pbpByMmrIdx = new Map();
  players.forEach(p => { if (p.mmr_idx >= 0) pbpByMmrIdx.set(p.mmr_idx, p); });
  const qualPlayers = players.filter(p => p.qualified && !p.is_blacklisted);
  const defRankMap = new Map();
  [...qualPlayers].sort((a, b) => b.vpm - a.vpm).forEach((p, idx) => defRankMap.set(p.name + p.id, idx + 1));
  const defaultMmrPool = eligibleMmrPlayers.length ? eligibleMmrPlayers : mmrPlayers;
  const defaultMmrPlayer = defaultMmrPool.length ? [...defaultMmrPool].sort((a, b) => b.gp - a.gp || b.bt_mmr - a.bt_mmr)[0] : null;
  const hasPbp = !!SITE_DATA.meta.has_pbp && qualPlayers.length > 0;

  const state = {
    tab: hasPbp ? "scatter" : "profile",
    xKey: "v_eff", yKey: "vpm", sizeKey: "rallies", colorKey: "arch", minRallies: 100, search: "", activePreset: "eff_vpm",
    pinned: qualPlayers[0] || players[0] || null, pinnedMmr: null, wEpa: SITE_DATA.meta.default_w_epa, mShr: SITE_DATA.meta.default_m, tilt: 0,
    cmpA: 0, cmpB: Math.min(1, Math.max(0, players.length - 1)),
    tblMode: hasPbp ? "eff" : "mmr", tblSort: { key: hasPbp ? "vpm" : "bt_mmr", dir: -1 },
    tblArch: "all", tblSearch: "", mainTblLimit: 50,
    profileIdx: defaultMmrPlayer ? defaultMmrPlayer.idx : 0,
    profSelectedGame: defaultMmrPlayer && defaultMmrPlayer.timeline ? Math.max(0, defaultMmrPlayer.timeline.length - 1) : -1,
    profLogLimit: 25, rollingWin: true, minShared: 2, matchupSort: "total", kindMetric: "epa", selectedKind: "attack", openMatchIdx: -1
  };

  function initHeader() {
    const m = SITE_DATA.meta;
    const summaryParts = [`${m.mmr_matches} matches`, `${m.mmr_players} players`];
    if (m.has_pbp) summaryParts.push(`${m.pbp_rallies.toLocaleString()} rallies (${m.pbp_qualified} qualified)`);
    else if (m.box_matches) summaryParts.push(`${m.box_matches} box matches`);
    document.getElementById("hdr-sub").textContent = summaryParts.join(" · ");

    const footerParts = [`${m.date_min} to ${m.date_max}`, `${m.mmr_matches} matches`, `${m.mmr_players} players`];
    if (m.has_pbp) footerParts.push(`${m.pbp_contacts.toLocaleString()} contacts across ${m.pbp_sessions} sessions`);
    footerParts.push(`Updated ${m.generated_utc}`);
    document.getElementById("footer-meta").textContent = footerParts.join(" · ");

    const strip = document.getElementById("kpi-strip");
    if (!hasPbp) document.getElementById("tab-profile").prepend(strip);
    const cards = [];
    const mmrPool = eligibleMmrPlayers.length ? eligibleMmrPlayers : mmrPlayers;
    if (hasPbp) {
      const topVpm = [...qualPlayers].sort((a, b) => b.vpm - a.vpm)[0], topMmr = mmrPool[0];
      const topEff = [...qualPlayers].sort((a, b) => b.v_eff - a.v_eff)[0], topRapm = [...qualPlayers].sort((a, b) => b.rapm - a.rapm)[0];
      cards.push(
        { lbl: "#1 Overall VPM", val: topVpm.name, sub: `${fmt(topVpm.vpm, 2, true)} ±${fmt(topVpm.vpm_se, 1)} (${topVpm.rallies}R)`, tip: "Volleyball Plus-Minus leader among qualified players", mmrIdx: topVpm.mmr_idx },
        { lbl: "#1 Global BT MMR", val: topMmr.name, sub: `${topMmr.bt_mmr.toFixed(1)} ±${fmt(topMmr.bt_se, 0)} (${topMmr.w}-${topMmr.l})`, tip: "Global Regularized Bradley-Terry MMR leader across all players", mmrIdx: topMmr.idx },
        { lbl: "#1 Touch efficiency (V-Eff)", val: topEff.name, sub: `${fmt(topEff.v_eff, 2, true)} EPA/100T`, tip: "Highest lobby-centered outcome-aware EPA per 100 touches among qualified players", mmrIdx: topEff.mmr_idx },
        { lbl: "#1 Lineup RAPM", val: topRapm.name, sub: `${fmt(topRapm.rapm, 2, true)} pts/100R`, tip: "Highest Ridge Regularized Adjusted Plus-Minus", mmrIdx: topRapm.mmr_idx }
      );
    } else {
      const qualMmr = mmrPool.filter(x => x.gp >= 5), topMmr = mmrPool[0];
      const winLeader = [...(qualMmr.length ? qualMmr : mmrPool)].sort((a, b) => b.win_pct - a.win_pct || b.gp - a.gp)[0];
      const topElo = [...mmrPool].sort((a, b) => b.elo_mmr - a.elo_mmr)[0], mostActive = [...mmrPool].sort((a, b) => b.gp - a.gp || b.bt_mmr - a.bt_mmr)[0];
      cards.push(
        { lbl: "#1 Global BT MMR", val: topMmr ? topMmr.name : "-", sub: topMmr ? `${topMmr.bt_mmr.toFixed(1)} (${topMmr.w}-${topMmr.l})` : "", tip: "Global Bradley-Terry MMR leader", mmrIdx: topMmr ? topMmr.idx : null },
        { lbl: "#1 Chronological Elo", val: topElo ? topElo.name : "-", sub: topElo ? `${topElo.elo_mmr.toFixed(1)} (${topElo.gp} GP)` : "", tip: "Sequential team Elo leader", mmrIdx: topElo ? topElo.idx : null },
        { lbl: "#1 Win% (5+ GP)", val: winLeader ? winLeader.name : "-", sub: winLeader ? `${winLeader.win_pct.toFixed(1)}% (${winLeader.w}-${winLeader.l})` : "", tip: "Best match win rate with >= 5 GP", mmrIdx: winLeader ? winLeader.idx : null },
        { lbl: "Most active", val: mostActive ? mostActive.name : "-", sub: mostActive ? `${mostActive.gp} GP (${mostActive.w}-${mostActive.l})` : "", tip: "Most online matches recorded", mmrIdx: mostActive ? mostActive.idx : null }
      );
    }
    strip.innerHTML = cards.map((c, ci) => {
      const canClick = c.mmrIdx !== undefined && c.mmrIdx !== null && c.mmrIdx >= 0;
      return `<div class="ledger-item ${canClick ? "is-clickable" : ""}" data-kpi="${ci}"${canClick ? ' role="button" tabindex="0"' : ""} title="${esc(c.tip)}"><div class="muted">${esc(c.lbl)}</div><div class="kpi-val tabnum">${esc(c.val)}</div><div class="ledger-sub tabnum">${esc(c.sub)}</div></div>`;
    }).join("");
    strip.querySelectorAll(".ledger-item.is-clickable").forEach(el => {
      const c = cards[Number(el.dataset.kpi)], act = () => openPlayerProfile(c.mmrIdx);
      el.addEventListener("click", act);
      bindKeyActivate(el, act);
    });
  }

  function switchTab(tabName, opts = {}) {
    if (state.tab && state.tab !== "about") state.prevAdvTab = state.tab;
    state.tab = tabName;
    document.querySelectorAll("#nav-tabs-advanced .tab-btn").forEach(b => b.setAttribute("aria-selected", b.dataset.tab === tabName ? "true" : "false"));
    document.querySelectorAll("#advanced-root .tab-panel").forEach(p => p.classList.add("hidden"));
    const aboutEl = document.getElementById("page-about");
    if (tabName === "about") {
      if (aboutEl) { aboutEl.classList.remove("hidden"); if (typeof renderAboutPage === "function") renderAboutPage(); }
    } else {
      if (aboutEl) aboutEl.classList.add("hidden");
      const targetPanel = document.getElementById("tab-" + state.tab);
      if (targetPanel) targetPanel.classList.remove("hidden");
      renderActiveTab();
    }
    if (!opts.keepScroll && state.viewMode === "advanced") window.scrollTo(0, 0);
    if (!opts.skipUrl && typeof syncUrlState === "function") syncUrlState({ push: !opts.replaceUrl });
    if (typeof updateDocumentTitle === "function") updateDocumentTitle();
  }
  document.querySelectorAll("#nav-tabs-advanced .tab-btn").forEach(btn => btn.addEventListener("click", () => switchTab(btn.dataset.tab)));

  function openPlayerProfile(mmrIdx, opts = {}) {
    if (mmrIdx < 0 || mmrIdx >= mmrPlayers.length) return;
    if (state.viewMode === "simple" && typeof openSimplePlayer === "function") { openSimplePlayer(mmrIdx, opts); return; }
    if (state.profileIdx !== mmrIdx) state.profLogLimit = 25;
    state.profileIdx = mmrIdx;
    const pl = mmrPlayers[mmrIdx];
    state.profSelectedGame = pl.timeline ? Math.max(0, pl.timeline.length - 1) : -1;
    const profSel = document.getElementById("prof-select");
    if (profSel && profSel.options.length) profSel.value = String(mmrIdx);
    if (pl.timeline) {
      const matchups = computeMatchupsFor(mmrIdx);
      state.minShared = matchups.some(x => x.shared >= 2) ? 2 : 1;
      document.getElementById("min-shared").value = state.minShared;
      document.getElementById("min-shared-val").textContent = state.minShared;
    }
    switchTab("profile", opts);
  }

  function recomputeSandbox() {
    if (!hasPbp) return;
    const wE = state.wEpa, wR = 1 - wE, m = state.mShr, kEpa = SITE_DATA.meta.k_epa, oMult = 1 + state.tilt / 100, dMult = 1 - state.tilt / 100;
    for (const p of players) {
      const shr = p.rallies / (p.rallies + m);
      const oComp = wR * p.side_rapm + wE * (p.o_epa_100r * shr * kEpa), dComp = wR * p.srv_rapm + wE * (p.d_epa_100r * shr * kEpa);
      const rawV = wR * p.rapm + wE * (p.epa_100r * shr * kEpa);
      p.custom_vpm = state.tilt === 0 ? rawV : (0.5 * rawV + 0.5 * (oMult * oComp + dMult * dComp));
    }
    const qVals = qualPlayers.map(p => p.custom_vpm).sort((a, b) => a - b);
    const repl = qVals[Math.floor(0.2 * (qVals.length - 1))] || 0;
    for (const p of players) p.custom_war = (0.5 * ((p.custom_vpm - repl) / 100) * p.slot_exp) * (SITE_DATA.meta.bo3_slope / SITE_DATA.meta.bo3_rallies);
  }

  const AXES = [
    { key: "v_eff", label: "V-Eff (EPA / 100 Touches)", zero: true },
    { key: "vpm", label: "VPM (Blended Pts / 100 Rallies)", zero: true },
    { key: "custom_vpm", label: "Custom VPM (Sandbox)", zero: true },
    { key: "o_vpm", label: "O-VPM (Offense)", zero: true },
    { key: "d_vpm", label: "D-VPM (Defense & Serve)", zero: true },
    { key: "usage", label: "Usage (Touches / Rally)", zero: false },
    { key: "rapm", label: "Rally RAPM (/ 100 Rallies)", zero: true },
    { key: "srv_rapm", label: "Serve RAPM", zero: true },
    { key: "side_rapm", label: "Sideout RAPM", zero: true },
    { key: "true_hit", label: "True Hitting %", zero: true, pct: true },
    { key: "true_ace", label: "True Ace %", zero: false },
    { key: "bt_mmr", label: "BT MMR", zero: false },
    { key: "v_war", label: "V-WAR (Match Wins)", zero: true },
    { key: "box_mvp_r", label: "Box Naive MVP / Rally", zero: false },
    { key: "box_margin", label: "Box Team Margin / 100R", zero: true },
    { key: "a_eff", label: "A-Eff (Spiker EPA / 100 Att)", zero: true },
    { key: "a_arch", label: "A-RAPM (Causal Attack RAPM)", zero: true },
    { key: "s_eff", label: "S-Eff (Setter Archetype EB)", zero: true },
    { key: "l_eff", label: "L-Eff (Libero OAA + Def-RAPM / 100 Threats)", zero: true },
    { key: "sr_eff", label: "SR-OAA (Serve-Receive / 100 SR Threats)", zero: true },
    { key: "dig_eff", label: "Dig-OAA (Floor Hard-Dig / 100 Attack Threats)", zero: true },
    { key: "sp_eff", label: "SP-Eff (Serve Pressure / 100 Srv)", zero: true },
    ...((SITE_DATA.specialists && SITE_DATA.specialists.blockers && SITE_DATA.specialists.blockers.length) ? [{ key: "blk_eff", label: "Blk-Eff (Blocking / 100 Blk)", zero: true }] : []),
    { key: "rec_vpm", label: "Last 7d VPM (Pts / 100 Rallies)", zero: true },
    { key: "rec_veff", label: "Last 7d V-Eff (EPA / 100 Touches)", zero: true }
  ];
  const AXIS_MAP = Object.fromEntries(AXES.map(a => [a.key, a]));
  const selX = document.getElementById("sel-x"), selY = document.getElementById("sel-y");
  AXES.forEach(a => { selX.add(new Option(a.label, a.key)); selY.add(new Option(a.label, a.key)); });
  selX.value = state.xKey; selY.value = state.yKey;

  function syncPresetButtons() {
    document.querySelectorAll("#preset-btns [data-preset]").forEach(b => {
      const on = b.dataset.preset === state.activePreset;
      b.classList.toggle("is-active", on);
      b.setAttribute("aria-pressed", on ? "true" : "false");
    });
  }

  function renderScatter() {
    if (!hasPbp) return;
    const svg = document.getElementById("scatter-svg");
    svg.innerHTML = "";
    const W = 820, H = 450, pad = { l: 64, r: 28, t: 22, b: 48 }, pw = W - pad.l - pad.r, ph = H - pad.t - pad.b;
    const xMeta = AXIS_MAP[state.xKey], yMeta = AXIS_MAP[state.yKey];
    const pts = players.filter(p => !p.is_blacklisted && p.rallies >= state.minRallies && p[state.xKey] !== null && p[state.yKey] !== null);
    if (!pts.length) { svg.appendChild(svgEl("text", { x: W / 2, y: H / 2, "text-anchor": "middle", fill: "var(--ink-muted)", "font-size": 13 }, "No players match the current filter.")); return; }

    const xs = pts.map(p => p[state.xKey]), ys = pts.map(p => p[state.yKey]);
    let xMin = Math.min(...xs), xMax = Math.max(...xs), yMin = Math.min(...ys), yMax = Math.max(...ys);
    const xPad = (xMax - xMin || 1) * 0.08, yPad = (yMax - yMin || 1) * 0.1;
    xMin -= xPad; xMax += xPad; yMin -= yPad; yMax += yPad;
    const sx = v => pad.l + ((v - xMin) / (xMax - xMin)) * pw, sy = v => pad.t + ph - ((v - yMin) / (yMax - yMin)) * ph;

    for (let i = 0; i <= 5; i++) {
      const xv = xMin + (i / 5) * (xMax - xMin), yv = yMin + (i / 5) * (yMax - yMin), gx = sx(xv), gy = sy(yv);
      svg.appendChild(svgEl("line", { x1: gx, y1: pad.t, x2: gx, y2: pad.t + ph, stroke: "var(--line)", "stroke-opacity": 0.65, "stroke-dasharray": "2,3" }));
      svg.appendChild(svgEl("line", { x1: pad.l, y1: gy, x2: pad.l + pw, y2: gy, stroke: "var(--line)", "stroke-opacity": 0.65, "stroke-dasharray": "2,3" }));
      svg.appendChild(svgEl("text", { x: gx, y: H - 24, "text-anchor": "middle", fill: "var(--ink-muted)", "font-size": 12 }, xMeta.pct ? fmtPct(xv, 0) : (Math.abs(xv) >= 100 ? xv.toFixed(0) : xv.toFixed(1))));
      svg.appendChild(svgEl("text", { x: pad.l - 8, y: gy + 4, "text-anchor": "end", fill: "var(--ink-muted)", "font-size": 12 }, yMeta.pct ? fmtPct(yv, 0) : (Math.abs(yv) >= 100 ? yv.toFixed(0) : yv.toFixed(1))));
    }
    if (xMeta.zero && xMin < 0 && xMax > 0) svg.appendChild(svgEl("line", { x1: sx(0), y1: pad.t, x2: sx(0), y2: pad.t + ph, stroke: "var(--ink-muted)", "stroke-opacity": 0.5, "stroke-dasharray": "5,4" }));
    if (yMeta.zero && yMin < 0 && yMax > 0) svg.appendChild(svgEl("line", { x1: pad.l, y1: sy(0), x2: pad.l + pw, y2: sy(0), stroke: "var(--ink-muted)", "stroke-opacity": 0.5, "stroke-dasharray": "5,4" }));
    svg.appendChild(svgEl("text", { x: pad.l + pw / 2, y: H - 6, "text-anchor": "middle", fill: "var(--ink)", "font-size": 12, "font-weight": 600 }, xMeta.label));
    svg.appendChild(svgEl("text", { x: 16, y: pad.t + ph / 2, "text-anchor": "middle", fill: "var(--ink)", "font-size": 12, "font-weight": 600, transform: `rotate(-90 16 ${pad.t + ph / 2})` }, yMeta.label));

    const sMax = Math.max(...pts.map(p => Math.max(0, Number(p[state.sizeKey] || 0))), 1);
    const getRadius = p => state.sizeKey === "uniform" ? 6 : 4.5 + 12.5 * Math.sqrt(Math.max(0, Number(p[state.sizeKey] || 0)) / sMax);
    const getColor = p => state.colorKey === "arch" ? ARCH_COLORS[p.arch] : (state.colorKey === "veff" ? (p.v_eff >= 0 ? "var(--pos)" : "var(--neg)") : ((!state.pinnedMmr && state.pinned && state.pinned.idx === p.idx) ? "var(--chart-1)" : "var(--chart-4)"));
    const legEl = document.getElementById("scatter-legend");
    legEl.innerHTML = state.colorKey === "arch"
      ? [0, 1, 2, 3].map(c => `<span class="legend-item"><span class="dot" style="background:${ARCH_COLORS[c]}"></span>${ARCH_NAMES[c]}</span>`).join("")
      : (state.colorKey === "veff" ? `<span class="legend-item"><span class="dot" style="background:var(--pos)"></span>V-Eff &ge; 0</span><span class="legend-item"><span class="dot" style="background:var(--neg)"></span>V-Eff &lt; 0</span>` : `<span class="legend-item"><span class="dot" style="background:var(--chart-1)"></span>Pinned player</span>`);

    const q = state.search.trim().toLowerCase(), tt = document.getElementById("scatter-tooltip"), ordered = [...pts].sort((a, b) => a.rallies - b.rallies);
    const labelTargets = new Set();
    [...pts].sort((a, b) => b.vpm - a.vpm).slice(0, 4).forEach(p => labelTargets.add(p.idx));
    [...pts].sort((a, b) => b.v_eff - a.v_eff).slice(0, 3).forEach(p => labelTargets.add(p.idx));
    [...pts].sort((a, b) => b.rapm - a.rapm).slice(0, 3).forEach(p => labelTargets.add(p.idx));
    [...pts].sort((a, b) => b.rallies - a.rallies).slice(0, 4).forEach(p => labelTargets.add(p.idx));

    ordered.forEach(p => {
      const cx = sx(p[state.xKey]), cy = sy(p[state.yKey]), r = getRadius(p);
      const isMatch = q && (p.name.toLowerCase().includes(q) || p.id.toLowerCase().includes(q));
      const isPinned = !state.pinnedMmr && state.pinned && state.pinned.idx === p.idx;
      const baseStroke = (isPinned || isMatch) ? "var(--ink)" : "var(--surface)", baseWidth = (isPinned || isMatch) ? 2.4 : 1.2;
      const circ = svgEl("circle", { cx, cy, r, fill: getColor(p), "fill-opacity": q ? (isMatch ? 0.95 : 0.22) : 0.85, stroke: baseStroke, "stroke-width": baseWidth, style: "cursor:pointer;" });
      circ.addEventListener("mouseenter", e => {
        circ.setAttribute("stroke", "var(--ink)"); circ.setAttribute("stroke-width", "2.4");
        tt.innerHTML = `<div><b>${esc(p.name)}</b> <span class="muted">${esc(p.id)}</span></div><div class="muted">${ARCH_NAMES[p.arch]} · ${p.rallies}R · ${p.touches}T</div><div style="display:grid;grid-template-columns:1fr 1fr;gap:2px 10px;margin-top:6px;" class="tabnum"><span>VPM: <b>${fmt(p.vpm, 2, true)}</b> (±${fmt(p.vpm_se, 1)})</span><span>V-Eff: <b>${fmt(p.v_eff, 2, true)}</b></span><span>RAPM: <b>${fmt(p.rapm, 2, true)}</b></span><span>Use: <b>${fmt(p.usage, 2)}</b></span><span>TrueHit%: <b>${fmtPct(p.true_hit, 1)}</b></span><span>BT MMR: <b>${fmt(p.bt_mmr, 1)}</b></span></div>`;
        tt.classList.remove("hidden"); placeTooltip(tt, e, 270, 140);
      });
      circ.addEventListener("mousemove", e => placeTooltip(tt, e, 270, 140));
      circ.addEventListener("mouseleave", () => { circ.setAttribute("stroke", baseStroke); circ.setAttribute("stroke-width", baseWidth); tt.classList.add("hidden"); });
      circ.addEventListener("click", () => { state.pinned = p; state.pinnedMmr = null; renderScatter(); });
      svg.appendChild(circ);
    });

    const placedBoxes = [];
    const labelCands = pts.filter(p => (q && (p.name.toLowerCase().includes(q) || p.id.toLowerCase().includes(q))) || (!state.pinnedMmr && state.pinned && state.pinned.idx === p.idx) || labelTargets.has(p.idx))
      .sort((a, b) => (((!state.pinnedMmr && state.pinned && state.pinned.idx === b.idx) ? 1 : 0) - ((!state.pinnedMmr && state.pinned && state.pinned.idx === a.idx) ? 1 : 0)) || (b.rallies - a.rallies));
    labelCands.forEach(p => {
      const cx = sx(p[state.xKey]), cy = sy(p[state.yKey]), r = getRadius(p), txt = p.name, bw = txt.length * 6.5 + 6, bh = 14;
      const isPinned = !state.pinnedMmr && state.pinned && state.pinned.idx === p.idx;
      const cands = [
        { x: cx + r + 5, y: cy + 4, a: "start", bx: cx + r + 5, by: cy + 4 },
        { x: cx - r - 5, y: cy + 4, a: "end", bx: cx - r - 5 - bw, by: cy + 4 },
        { x: cx, y: cy - r - 5, a: "middle", bx: cx - bw / 2, by: cy - r - 5 },
        { x: cx, y: cy + r + 14, a: "middle", bx: cx - bw / 2, by: cy + r + 14 }
      ];
      let chosen = cands.find(c => c.bx >= pad.l && c.bx + bw <= W - pad.r && c.by - bh >= pad.t && c.by <= H - pad.b && !placedBoxes.some(b => !(c.bx + bw < b.x || c.bx > b.x + b.w || c.by < b.y - b.h || c.by - bh > b.y)));
      if (!chosen && isPinned) chosen = cands[0];
      if (chosen) {
        placedBoxes.push({ x: chosen.bx, y: chosen.by, w: bw, h: bh });
        svg.appendChild(svgEl("text", { x: chosen.x, y: chosen.y, "text-anchor": chosen.a, fill: "var(--ink)", "font-size": 12, "font-weight": isPinned ? 700 : 500 }, txt));
      }
    });

    const ins = document.getElementById("scatter-inspector");
    if (state.pinnedMmr) {
      const m = state.pinnedMmr;
      const rkStr = m.is_blacklisted ? "Blacklisted" : `#${m.rank} / ${eligibleMmrPlayers.length}`;
      ins.innerHTML = `<div class="between"><div class="row" style="gap:8px;"><b style="font-size:var(--text-body);"${m.is_blacklisted ? ' class="bl-name"' : ""}>${esc(m.name)}</b>${blacklistTagHtml(m)}<span class="muted">${esc(m.id)} · No play-by-play telemetry (&lt;100R)</span></div><button id="ins-prof-btn" type="button" class="btn btn-sm btn-primary">View profile</button></div><div class="row tabnum" style="gap:4px 14px;font-size:var(--text-sm);"><span>BT MMR: <b>${fmt(m.bt_mmr, 1)}</b> (${rkStr})</span><span>Elo: <b>${fmt(m.elo_mmr, 1)}</b></span><span>Peak: <b>${fmt(m.peak_elo, 1)}</b></span><span>Record: <b>${m.w}-${m.l}</b> (${fmt(m.win_pct, 1)}%)</span></div>`;
      document.getElementById("ins-prof-btn").addEventListener("click", () => openPlayerProfile(m.idx));
    } else {
      const p = state.pinned || pts[0];
      ins.innerHTML = `<div class="between"><div class="row" style="gap:8px;"><b style="font-size:var(--text-body);"${p.is_blacklisted ? ' class="bl-name"' : ""}>${esc(p.name)}</b>${blacklistTagHtml(p)}<span class="muted">${esc(p.id)} · ${ARCH_NAMES[p.arch]}</span></div><div class="row" style="gap:6px;">${p.mmr_idx >= 0 ? `<button id="ins-prof-btn" type="button" class="btn btn-sm btn-primary">View profile</button>` : ""}<button id="ins-cmp-btn" type="button" class="btn btn-sm">Compare</button></div></div><div class="row tabnum" style="gap:4px 14px;font-size:var(--text-sm);"><span>VPM: <b>${fmt(p.vpm, 2, true)}</b> ±${fmt(p.vpm_se, 1)} (O ${fmt(p.o_vpm, 1, true)} / D ${fmt(p.d_vpm, 1, true)})</span><span>Custom: <b class="pri">${fmt(p.custom_vpm, 2, true)}</b></span><span>V-Eff: <b>${fmt(p.v_eff, 2, true)}</b></span><span>7d VPM: <b>${fmt(p.rec_vpm, 1, true)}</b></span><span>RAPM: <b>${fmt(p.rapm, 2, true)}</b></span><span>TrueHit%: <b>${fmtPct(p.true_hit, 1)}</b></span><span>MMR: <b>${fmt(p.bt_mmr, 1)}</b></span><span>${p.rallies}R / ${p.touches}T</span></div>`;
      const pBtn = document.getElementById("ins-prof-btn");
      if (pBtn) pBtn.addEventListener("click", () => openPlayerProfile(p.mmr_idx));
      document.getElementById("ins-cmp-btn").addEventListener("click", () => {
        state.cmpA = p.idx;
        if (state.cmpB === p.idx && players.length > 1) state.cmpB = p.idx === 0 ? 1 : 0;
        populateCompareSelects();
        switchTab("compare");
      });
    }
  }

  const sandboxTbody = document.getElementById("sandbox-top12");
  if (sandboxTbody && !sandboxTbody.dataset.boundSand) {
    sandboxTbody.dataset.boundSand = "1";
    const pickSandboxRow = tr => { if (!tr || !tr.dataset.pidx) return; state.pinned = players[Number(tr.dataset.pidx)]; state.pinnedMmr = null; renderScatter(); renderSandboxTable(); };
    sandboxTbody.addEventListener("click", e => pickSandboxRow(e.target.closest("tr[data-pidx]")));
    sandboxTbody.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") { const tr = e.target.closest("tr[data-pidx]"); if (tr) { e.preventDefault(); pickSandboxRow(tr); } } });
  }

  function renderSandboxTable() {
    if (!hasPbp) return;
    recomputeSandbox();
    const tbody = document.getElementById("sandbox-top12"), titleEl = document.getElementById("sandbox-table-title");
    const ranked = [...qualPlayers].sort((a, b) => b.custom_vpm - a.custom_vpm).map((p, idx) => ({ p, rank: idx + 1 }));
    const q = state.search.trim().toLowerCase(), filtered = q ? ranked.filter(({ p }) => p.name.toLowerCase().includes(q) || p.id.toLowerCase().includes(q)) : ranked;
    titleEl.textContent = q ? `Custom VPM matches (${filtered.length} of ${ranked.length})` : "Live Top 12 by Custom VPM (vs. default rank)";
    const list = filtered.slice(0, 12);
    if (!list.length) { tbody.innerHTML = `<tr><td colspan="5" class="left muted" style="padding:12px;">No qualified PBP players match (check search results for MMR-only players).</td></tr>`; return; }
    tbody.innerHTML = list.map(({ p, rank }) => {
      const diff = (defRankMap.get(p.name + p.id) || 0) - rank;
      const shiftHtml = diff > 0 ? `<span class="pos">+${diff}</span>` : (diff < 0 ? `<span class="neg">${diff}</span>` : `<span class="muted">-</span>`);
      const isPinned = !state.pinnedMmr && state.pinned && state.pinned.idx === p.idx;
      return `<tr class="clickable ${isPinned ? "is-selected" : ""}" data-pidx="${p.idx}" tabindex="0"><td class="left muted">${rank}</td><td class="left" style="font-weight:500;max-width:130px;overflow:hidden;text-overflow:ellipsis;">${esc(p.name)}</td><td class="right" style="font-weight:600;">${fmt(p.custom_vpm, 2, true)}</td><td class="right">${fmt(p.custom_war, 2, true)}</td><td class="right">${shiftHtml}</td></tr>`;
    }).join("");
  }

  const pbpMmrSet = new Set(players.filter(p => p.mmr_idx >= 0).map(p => p.mmr_idx));
  const unifiedIndex = [
    ...players.map(p => ({ kind: "pbp", name: p.name, id: p.id, pbp: p, mmr: p.mmr_idx >= 0 ? mmrPlayers[p.mmr_idx] : null })),
    ...mmrPlayers.filter(m => !pbpMmrSet.has(m.idx)).map(m => ({ kind: "mmr", name: m.name, id: m.id, pbp: null, mmr: m }))
  ];
  function searchAllPlayers(query) {
    const q = query.trim().toLowerCase();
    if (!q) return [];
    const hits = unifiedIndex.filter(it => it.name.toLowerCase().includes(q) || it.id.toLowerCase().includes(q));
    hits.sort((a, b) => {
      const an = a.name.toLowerCase(), bn = b.name.toLowerCase();
      const ae = an === q ? 0 : (an.startsWith(q) ? 1 : 2), be = bn === q ? 0 : (bn.startsWith(q) ? 1 : 2);
      if (ae !== be) return ae - be;
      if (a.kind !== b.kind) return a.kind === "pbp" ? -1 : 1;
      const as = a.pbp ? a.pbp.vpm : (a.mmr ? (a.mmr.bt_mmr - 1500) / 25 : -999), bs = b.pbp ? b.pbp.vpm : (b.mmr ? (b.mmr.bt_mmr - 1500) / 25 : -999);
      return bs - as;
    });
    return hits;
  }

  const mainSearchInput = document.getElementById("main-player-search"), mainSearchResults = document.getElementById("main-search-results");
  const mainSearchClear = document.getElementById("main-search-clear"), mainSearchStatus = document.getElementById("main-search-status");
  const mainSearchKbd = document.getElementById("main-search-kbd"), mainSearchWrap = document.getElementById("main-search-wrap");
  mainSearchStatus.textContent = `${qualPlayers.length} PBP · ${mmrPlayers.length} MMR`;
  mainSearchInput.setAttribute("role", "combobox");
  mainSearchInput.setAttribute("aria-autocomplete", "list");
  mainSearchInput.setAttribute("aria-controls", "main-search-results");
  mainSearchInput.setAttribute("aria-expanded", "false");
  mainSearchResults.setAttribute("role", "listbox");

  let searchShown = [], searchActiveIdx = -1;
  function syncSearchActive() {
    const opts = mainSearchResults.querySelectorAll('[role="option"]');
    opts.forEach((opt, i) => {
      const on = i === searchActiveIdx;
      opt.classList.toggle("is-active", on);
      opt.setAttribute("aria-selected", on ? "true" : "false");
      if (on) opt.scrollIntoView({ block: "nearest" });
    });
    if (searchActiveIdx >= 0 && opts[searchActiveIdx]) mainSearchInput.setAttribute("aria-activedescendant", opts[searchActiveIdx].id);
    else mainSearchInput.removeAttribute("aria-activedescendant");
  }

  function selectSearchResult(item) {
    mainSearchResults.classList.add("hidden");
    mainSearchInput.setAttribute("aria-expanded", "false");
    mainSearchInput.removeAttribute("aria-activedescendant");
    searchActiveIdx = -1;
    if (state.viewMode === "simple" && typeof handleSimpleSearchPick === "function") { handleSimpleSearchPick(item); return; }
    if (state.tab !== "scatter") {
      if (item.mmr) { openPlayerProfile(item.mmr.idx); return; }
      if (item.pbp) { state.pinned = item.pbp; state.pinnedMmr = null; switchTab("scatter"); return; }
    }
    if (item.kind === "pbp" && item.pbp) {
      state.pinned = item.pbp; state.pinnedMmr = null;
      if (state.minRallies > item.pbp.rallies && item.pbp.rallies >= 100) {
        state.minRallies = 100; document.getElementById("min-rallies").value = 100; document.getElementById("min-rallies-val").textContent = 100;
      }
    } else if (item.mmr) { state.pinned = null; state.pinnedMmr = item.mmr; }
    renderScatter(); renderSandboxTable();
  }

  function renderSearchDropdown() {
    const q = state.search.trim(), isSimple = state.viewMode === "simple";
    searchActiveIdx = -1; mainSearchInput.removeAttribute("aria-activedescendant");
    if (!q) {
      searchShown = []; mainSearchResults.classList.add("hidden"); mainSearchInput.setAttribute("aria-expanded", "false");
      mainSearchClear.classList.add("hidden"); mainSearchKbd.classList.remove("hidden");
      mainSearchStatus.textContent = isSimple ? `${mmrPlayers.length} players` : `${qualPlayers.length} PBP · ${mmrPlayers.length} MMR`;
      return;
    }
    mainSearchClear.classList.remove("hidden"); mainSearchKbd.classList.add("hidden");
    const matches = searchAllPlayers(q);
    mainSearchStatus.textContent = `${matches.length} match${matches.length === 1 ? "" : "es"}`;
    if (!matches.length) {
      searchShown = []; mainSearchResults.innerHTML = `<div class="muted" style="padding:12px 14px;display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px;"><span>No players match "${esc(q)}". Can't find yourself?</span><button type="button" class="btn btn-sm btn-primary" data-open-upload>upload data</button></div>`;
      mainSearchResults.classList.remove("hidden"); mainSearchInput.setAttribute("aria-expanded", "true"); return;
    }
    searchShown = matches.slice(0, 12);
    const ddOpt = (idx, left, right) => `<button type="button" id="main-search-opt-${idx}" role="option" aria-selected="false" class="dd-item" data-ri="${idx}"><span class="row" style="gap:6px;min-width:0;">${left}</span><span class="tabnum muted">${right}</span></button>`;
    const sChip = tgt => typeof portraitHeadChipHtml === "function" ? portraitHeadChipHtml(tgt, "is-xs") : "";
    mainSearchResults.innerHTML = searchShown.map((it, idx) => {
      const bl = isBlacklistedRow(it.mmr || it.pbp);
      const blR = blacklistReason(it.mmr || it.pbp);
      const nmHtml = bl ? `<b class="bl-name">${esc(it.name)}</b>${blacklistTagHtml(it.mmr || it.pbp)}` : `<b>${esc(it.name)}</b>${sChip(it.mmr || it.pbp)}`;
      if (isSimple) {
        if (it.mmr) { const m = it.mmr; return ddOpt(idx, `${nmHtml} <span class="muted">${esc(m.id)}</span>`, bl ? `<b class="neg">Blacklisted · ${esc(blR)}</b> · ${m.w}-${m.l}` : `Rating <b style="color:var(--ink)">${Math.round(m.bt_mmr).toLocaleString()}</b> (#${m.rank}) · ${m.w}-${m.l} (${Math.round(m.win_pct)}% wins)`); }
        const p = it.pbp; return ddOpt(idx, `${nmHtml} <span class="muted">${esc(p.id)}</span>`, bl ? `<b class="neg">Blacklisted · ${esc(blR)}</b>` : `${p.rallies.toLocaleString()} tracked rallies`);
      }
      if (it.kind === "pbp") { const p = it.pbp; return ddOpt(idx, `${nmHtml} <span class="muted">${esc(p.id)} · ${bl ? "Blacklisted" : ARCH_NAMES[p.arch]}</span>`, bl ? `<b class="neg">Disqualified · ${esc(blR)}</b> · ${p.rallies}R` : `VPM <b style="color:var(--ink)">${fmt(p.vpm, 2, true)}</b> · V-Eff <b>${fmt(p.v_eff, 2, true)}</b> · RAPM <b>${fmt(p.rapm, 2, true)}</b> · ${p.rallies}R`); }
      const m = it.mmr; return ddOpt(idx, `${nmHtml} <span class="muted">${esc(m.id)} · MMR only</span>`, bl ? `<b class="neg">Disqualified · ${esc(blR)}</b> · ${m.w}-${m.l}` : `BT MMR <b style="color:var(--ink)">${fmt(m.bt_mmr, 1)}</b> (#${m.rank}) · ${m.w}-${m.l} (${m.gp} GP)`);
    }).join("");
    mainSearchResults.classList.remove("hidden"); mainSearchInput.setAttribute("aria-expanded", "true");
  }

  mainSearchResults.addEventListener("click", e => {
    const btn = e.target.closest("button[data-ri]");
    if (btn && searchShown[Number(btn.dataset.ri)]) selectSearchResult(searchShown[Number(btn.dataset.ri)]);
  });
  const applyMainSearch = debounce(() => { renderSearchDropdown(); if (state.viewMode !== "simple" && state.tab === "scatter") { renderScatter(); renderSandboxTable(); } }, 150);
  mainSearchInput.addEventListener("input", e => { state.search = e.target.value; applyMainSearch(); });
  mainSearchInput.addEventListener("focus", () => { if (state.search.trim()) renderSearchDropdown(); });
  mainSearchInput.addEventListener("keydown", e => {
    if (e.key === "ArrowDown") {
      if (mainSearchResults.classList.contains("hidden") && state.search.trim()) renderSearchDropdown();
      if (searchShown.length) { e.preventDefault(); searchActiveIdx = (searchActiveIdx + 1) % searchShown.length; syncSearchActive(); }
    } else if (e.key === "ArrowUp") {
      if (searchShown.length) { e.preventDefault(); searchActiveIdx = searchActiveIdx <= 0 ? searchShown.length - 1 : searchActiveIdx - 1; syncSearchActive(); }
    } else if (e.key === "Enter") {
      const picked = (searchActiveIdx >= 0 && searchShown[searchActiveIdx]) || searchAllPlayers(state.search)[0];
      if (picked) { e.preventDefault(); selectSearchResult(picked); }
    } else if (e.key === "Escape") {
      state.search = ""; mainSearchInput.value = ""; renderSearchDropdown();
      if (state.viewMode !== "simple" && state.tab === "scatter") { renderScatter(); renderSandboxTable(); }
      mainSearchInput.blur();
    }
  });
  mainSearchClear.addEventListener("click", () => { state.search = ""; mainSearchInput.value = ""; renderSearchDropdown(); if (state.viewMode !== "simple" && state.tab === "scatter") { renderScatter(); renderSandboxTable(); } mainSearchInput.focus(); });
  document.addEventListener("click", e => { if (!mainSearchWrap.contains(e.target)) { mainSearchResults.classList.add("hidden"); mainSearchInput.setAttribute("aria-expanded", "false"); } });
  document.addEventListener("keydown", e => {
    if (e.key === "/" && !e.ctrlKey && !e.metaKey && !e.altKey && !isAnyModalOpen()) {
      const ae = document.activeElement, tag = (ae && ae.tagName) || "";
      if (tag !== "INPUT" && tag !== "TEXTAREA" && tag !== "SELECT" && !(ae && ae.isContentEditable) && !(e.target && e.target.isContentEditable)) { e.preventDefault(); mainSearchInput.focus(); }
    }
  });

  ["sel-x", "sel-y", "sel-size", "sel-color"].forEach(id => {
    document.getElementById(id).addEventListener("change", e => {
      state[{ "sel-x": "xKey", "sel-y": "yKey", "sel-size": "sizeKey", "sel-color": "colorKey" }[id]] = e.target.value;
      if (id === "sel-x" || id === "sel-y") { state.activePreset = null; syncPresetButtons(); }
      renderScatter();
    });
  });
  const renderScatterRaf = rafThrottle(renderScatter);
  document.getElementById("min-rallies").addEventListener("input", e => { state.minRallies = Number(e.target.value); document.getElementById("min-rallies-val").textContent = state.minRallies; renderScatterRaf(); });
  document.querySelectorAll("[data-preset]").forEach(btn => btn.addEventListener("click", () => {
    const presets = { eff_vpm: ["v_eff", "vpm", 100], use_eff: ["usage", "v_eff", 100], off_def: ["o_vpm", "d_vpm", 100], rapm_eff: ["v_eff", "rapm", 100], recent7d: ["rec_veff", "rec_vpm", 100], mvp_margin: ["box_mvp_r", "box_margin", 100] };
    const [xk, yk, mr] = presets[btn.dataset.preset];
    state.xKey = xk; state.yKey = yk; state.minRallies = mr; state.activePreset = btn.dataset.preset;
    selX.value = xk; selY.value = yk; document.getElementById("min-rallies").value = mr; document.getElementById("min-rallies-val").textContent = mr;
    syncPresetButtons(); renderScatter();
  }));
  function syncSandboxLabels() {
    const wp = Math.round(state.wEpa * 100);
    document.getElementById("lbl-wepa").textContent = `${wp}% EPA / ${100 - wp}% RAPM`;
    document.getElementById("lbl-m").textContent = state.mShr;
    document.getElementById("lbl-tilt").textContent = state.tilt === 0 ? "Balanced (50/50)" : (state.tilt > 0 ? `+${state.tilt}% Offense` : `${state.tilt}% Defense`);
  }
  const renderSandboxRaf = rafThrottle(() => { renderSandboxTable(); renderScatter(); });
  const sldWepaInit = document.getElementById("sld-wepa");
  if (sldWepaInit) sldWepaInit.value = Math.round(state.wEpa * 100);
  syncSandboxLabels();
  document.getElementById("sld-wepa").addEventListener("input", e => { state.wEpa = Number(e.target.value) / 100; syncSandboxLabels(); renderSandboxRaf(); });
  document.getElementById("sld-m").addEventListener("input", e => { state.mShr = Number(e.target.value); syncSandboxLabels(); renderSandboxRaf(); });
  document.getElementById("sld-tilt").addEventListener("input", e => { state.tilt = Number(e.target.value); syncSandboxLabels(); renderSandboxRaf(); });
  document.getElementById("reset-sandbox").addEventListener("click", () => {
    state.wEpa = SITE_DATA.meta.default_w_epa; state.mShr = SITE_DATA.meta.default_m; state.tilt = 0;
    document.getElementById("sld-wepa").value = Math.round(state.wEpa * 100); document.getElementById("sld-m").value = state.mShr; document.getElementById("sld-tilt").value = 0;
    syncSandboxLabels(); renderSandboxTable(); renderScatter();
  });

  // TAB 2: COMPARE & LEADERBOARDS
  const cmpA = document.getElementById("cmp-a"), cmpB = document.getElementById("cmp-b");
  function populateCompareSelects() {
    if (!cmpA || !cmpB) return;
    if (!cmpA.options.length && players.length) {
      const fA = document.createDocumentFragment(), fB = document.createDocumentFragment();
      players.forEach((p, i) => { const lbl = `${p.name} (${p.rallies}R)`; fA.appendChild(new Option(lbl, i)); fB.appendChild(new Option(lbl, i)); });
      cmpA.appendChild(fA); cmpB.appendChild(fB);
    }
    cmpA.value = String(state.cmpA); cmpB.value = String(state.cmpB);
  }
  document.getElementById("radar-qual-lbl").textContent = `Qualified (n=${qualPlayers.length})`;
  document.getElementById("tbl-mode-eff").textContent = `Efficiency & VPM (${players.filter(p => !p.is_blacklisted).length})`;
  document.getElementById("tbl-mode-mmr").textContent = `Global MMR (${eligibleMmrPlayers.length})`;

  if (hasPbp) {
    const chipsEl = document.getElementById("quick-chips"), chipIdxs = [];
    const pushTop = arr => { const x = arr.find(q => !chipIdxs.includes(q.idx) && q.idx !== 0); if (x) chipIdxs.push(x.idx); };
    ["vpm", "v_eff", "d_vpm", "rapm", "bt_mmr", "rallies"].forEach(k => pushTop([...qualPlayers].sort((a, b) => (b[k] || 0) - (a[k] || 0))));
    const lbl = document.createElement("span"); lbl.className = "muted"; lbl.textContent = "Quick compare:"; chipsEl.appendChild(lbl);
    chipIdxs.forEach(idx => {
      const b = document.createElement("button"); b.type = "button"; b.className = "quick-link"; b.textContent = "vs " + players[idx].name;
      b.onclick = () => { state.cmpB = idx; populateCompareSelects(); renderCompare(); if (typeof syncUrlState === "function") syncUrlState({ push: false }); };
      chipsEl.appendChild(b);
    });
  } else {
    document.getElementById("compare-cards").classList.add("hidden");
    document.getElementById("tbl-mode-eff").classList.add("hidden");
    document.getElementById("tbl-arch-filter").classList.add("hidden");
    const mmrBtn = document.getElementById("tbl-mode-mmr"); mmrBtn.classList.add("is-active"); mmrBtn.setAttribute("aria-selected", "true");
  }

  const RADAR_AXES = [
    { key: "o_vpm", lbl: "O-VPM" }, { key: "d_vpm", lbl: "D-VPM" }, { key: "v_eff", lbl: "V-Eff" },
    { key: "true_hit", lbl: "TrueHit%" }, { key: "true_ace", lbl: "TrueAce%" }, { key: "rapm", lbl: "RAPM" }
  ];
  const _pctRankPools = new Map();
  if (qualPlayers.length) {
    RADAR_AXES.forEach(ax => _pctRankPools.set(ax.key, qualPlayers.map(p => p[ax.key]).filter(v => v !== null && v !== undefined && Number.isFinite(v)).sort((a, b) => a - b)));
  }
  function pctRank(key, val) {
    let vals = _pctRankPools.get(key);
    if (!vals) { vals = qualPlayers.map(p => p[key]).filter(v => v !== null && v !== undefined && Number.isFinite(v)).sort((a, b) => a - b); _pctRankPools.set(key, vals); }
    if (!vals.length || val === null || val === undefined) return 0.5;
    let lo = 0, hi = vals.length;
    while (lo < hi) { const mid = (lo + hi) >>> 1; if (vals[mid] <= val) lo = mid + 1; else hi = mid; }
    return lo / vals.length;
  }

  function renderCompare() {
    if (!hasPbp || !players.length) return;
    populateCompareSelects();
    const pA = players[state.cmpA], pB = players[state.cmpB], svg = document.getElementById("radar-svg");
    svg.innerHTML = "";
    const cx = 210, cy = 165, R = 108;
    const radPt = (i, frac) => {
      const a = -Math.PI / 2 + (2 * Math.PI * i) / RADAR_AXES.length;
      return [cx + R * frac * Math.cos(a), cy + R * frac * Math.sin(a)];
    };
    const ringPts = f => RADAR_AXES.map((_, i) => radPt(i, f));
    svg.appendChild(svgEl("path", { d: roundedPolyPath(ringPts(1.0), 12), fill: "var(--rad-band-1)", stroke: "var(--line)", "stroke-width": 2 }));
    svg.appendChild(svgEl("path", { d: roundedPolyPath(ringPts(0.66), 8), fill: "var(--rad-band-2)", "fill-opacity": 0.62 }));
    svg.appendChild(svgEl("path", { d: roundedPolyPath(ringPts(0.33), 5), fill: "var(--rad-band-1)", "fill-opacity": 0.72 }));
    RADAR_AXES.forEach((ax, i) => {
      const [sx, sy] = radPt(i, 1.0);
      const a = -Math.PI / 2 + (2 * Math.PI * i) / RADAR_AXES.length;
      svg.appendChild(svgEl("line", { x1: cx, y1: cy, x2: sx.toFixed(1), y2: sy.toFixed(1), stroke: "var(--line)", "stroke-width": 1.25, "stroke-opacity": 0.75 }));
      svg.appendChild(svgEl("text", { x: (cx + (R + 24) * Math.cos(a)).toFixed(1), y: (cy + (R + 20) * Math.sin(a) + 4).toFixed(1), "text-anchor": "middle", fill: "var(--ink)", "font-family": "Fredoka,sans-serif", "font-size": 12, "font-weight": 700 }, ax.lbl));
    });
    svg.appendChild(svgEl("path", { d: roundedPolyPath(ringPts(0.5), 6), fill: "none", stroke: "var(--ink-muted)", "stroke-width": 1.35, "stroke-dasharray": "4 3", "stroke-opacity": 0.48 }));
    const drawPoly = (p, col, dash) => {
      const coords = RADAR_AXES.map((ax, i) => radPt(i, Math.max(0.08, pctRank(ax.key, p[ax.key]))));
      const pts = coords.map(c => `${c[0].toFixed(1)},${c[1].toFixed(1)}`).join(" ");
      svg.appendChild(svgEl("polygon", { points: pts, fill: col, "fill-opacity": 0.24, stroke: col, "stroke-width": 2.8, "stroke-linejoin": "round", ...(dash ? { "stroke-dasharray": dash } : {}) }));
      coords.forEach(([x, y]) => svg.appendChild(svgEl("circle", { cx: x.toFixed(1), cy: y.toFixed(1), r: 4.2, fill: col, stroke: "var(--surface)", "stroke-width": 1.8 })));
    };
    drawPoly(pA, "var(--chart-1)", null); drawPoly(pB, "var(--chart-2)", "5,3");
    svg.appendChild(svgEl("circle", { cx: 22, cy: 322, r: 5.5, fill: "var(--chart-1)", stroke: "var(--surface)", "stroke-width": 1.5 }));
    svg.appendChild(svgEl("text", { x: 33, y: 326, fill: "var(--ink)", "font-family": "Fredoka,sans-serif", "font-size": 12, "font-weight": 700 }, pA.name));
    svg.appendChild(svgEl("circle", { cx: 220, cy: 322, r: 5.5, fill: "var(--chart-2)", stroke: "var(--surface)", "stroke-width": 1.5 }));
    svg.appendChild(svgEl("text", { x: 231, y: 326, fill: "var(--ink)", "font-family": "Fredoka,sans-serif", "font-size": 12, "font-weight": 700 }, pB.name));

    const metrics = [
      { lbl: "VPM (Pts/100R)", k: "vpm", d: 2, plus: true }, { lbl: "O-VPM", k: "o_vpm", d: 2, plus: true },
      { lbl: "D-VPM", k: "d_vpm", d: 2, plus: true }, { lbl: "V-Eff (EPA/100T)", k: "v_eff", d: 2, plus: true },
      { lbl: "Rally RAPM", k: "rapm", d: 2, plus: true }, { lbl: "Usage (Touches/R)", k: "usage", d: 2, plus: false },
      { lbl: "True Hitting %", k: "true_hit", d: 1, plus: false, pct: true }, { lbl: "True Ace %", k: "true_ace", d: 1, plus: false, unit: "%" },
      { lbl: "BT MMR", k: "bt_mmr", d: 1, plus: false }, { lbl: "V-WAR", k: "v_war", d: 2, plus: true }
    ];
    const boundsFor = (k, va, vb) => {
      let mn = Infinity, mx = -Infinity;
      for (const q of qualPlayers) { const v = q[k]; if (v !== null && v !== undefined && Number.isFinite(v)) { if (v < mn) mn = v; if (v > mx) mx = v; } }
      for (const v of [va, vb]) { if (v !== null && v !== undefined && Number.isFinite(v)) { if (v < mn) mn = v; if (v > mx) mx = v; } }
      if (!Number.isFinite(mn) || !Number.isFinite(mx)) return [0, 1];
      const pad = mx > mn ? (mx - mn) * 0.04 : Math.max(1, Math.abs(mx) * 0.1);
      return [mn - pad, mx + pad];
    };
    const norm = (v, mn, mx) => (v === null || v === undefined || !Number.isFinite(v)) ? 0 : Math.max(0, Math.min(100, (100 * (v - mn)) / (mx - mn)));
    document.getElementById("cmp-bars").innerHTML = metrics.map(m => {
      const va = pA[m.k], vb = pB[m.k], [mn, mx] = boundsFor(m.k, va, vb);
      const aWins = va !== null && vb !== null && va > vb, bWins = va !== null && vb !== null && vb > va;
      const fmtM = v => m.pct ? fmtPct(v, m.d, m.plus) : (fmt(v, m.d, m.plus) + (v !== null && v !== undefined && !Number.isNaN(v) && m.unit ? m.unit : ""));
      return `<div><div class="between tabnum"><span style="font-weight:500;">${m.lbl}</span><span><span style="color:${aWins ? "var(--chart-1)" : "var(--ink-muted)"};font-weight:${aWins ? 700 : 500};">${fmtM(va)}</span><span class="muted"> vs </span><span style="color:${bWins ? "var(--chart-2)" : "var(--ink-muted)"};font-weight:${bWins ? 700 : 500};">${fmtM(vb)}</span></span></div><div style="display:grid;grid-template-columns:1fr 1fr;gap:6px;margin-top:4px;"><div class="bar-track" style="display:flex;justify-content:flex-end;"><div class="bar-fill" style="width:${norm(va, mn, mx)}%;background:var(--chart-1);opacity:${aWins ? 1 : 0.65};"></div></div><div class="bar-track"><div class="bar-fill" style="width:${norm(vb, mn, mx)}%;background:var(--chart-2);opacity:${bWins ? 1 : 0.65};"></div></div></div></div>`;
    }).join("");
    if (typeof renderCompareRoles === "function") renderCompareRoles(pA, pB);
    if (typeof updateDocumentTitle === "function") updateDocumentTitle();
  }

  const mainTblHead = document.getElementById("main-tbl-head"), mainTblBody = document.getElementById("main-tbl-body");
  if (mainTblHead && !mainTblHead.dataset.boundTbl) {
    mainTblHead.dataset.boundTbl = "1";
    const onSortTh = th => {
      if (!th || !th.dataset.sort) return;
      const k = th.dataset.sort;
      if (state.tblSort.key === k) state.tblSort.dir *= -1;
      else { state.tblSort.key = k; state.tblSort.dir = k === "name" ? 1 : -1; }
      state.mainTblLimit = 50; renderMainTable();
    };
    mainTblHead.addEventListener("click", e => onSortTh(e.target.closest("th[data-sort]")));
    mainTblHead.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") { const th = e.target.closest("th[data-sort]"); if (th) { e.preventDefault(); onSortTh(th); } } });
  }
  if (mainTblBody && !mainTblBody.dataset.boundTbl) {
    mainTblBody.dataset.boundTbl = "1";
    const onRowAct = (tr, e) => {
      if (!tr) return;
      if (tr.dataset.pidx !== undefined) {
        const idx = Number(tr.dataset.pidx);
        if (e && e.shiftKey) state.cmpA = idx; else state.cmpB = idx;
        populateCompareSelects(); renderCompare();
        if (typeof syncUrlState === "function") syncUrlState({ push: false });
      } else if (tr.dataset.midx !== undefined) openPlayerProfile(Number(tr.dataset.midx));
    };
    mainTblBody.addEventListener("click", e => onRowAct(e.target.closest("tr.clickable"), e));
    mainTblBody.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") { const tr = e.target.closest("tr.clickable"); if (tr) { e.preventDefault(); onRowAct(tr, e); } } });
  }

  function renderMainTable() {
    const q = state.tblSearch.trim().toLowerCase(), isEff = state.tblMode === "eff" && hasPbp;
    document.getElementById("tbl-hint").textContent = isEff
      ? "Click any column header to sort. Click a row to set Player B (Shift+Click sets Player A) in the comparator above."
      : "Click any column header to sort. Click any player row to open their Elo history and matchup profile.";
    const cols = isEff ? [
      { k: "name", lbl: "Player", left: true, tip: "Display name and last 4 SteamID digits" },
      { k: "arch", lbl: "Archetype", left: true, tip: "Efficiency vs. Effectiveness quadrant" },
      { k: "vpm", lbl: "VPM", tip: "Volleyball Plus-Minus: expected team pts/100 rallies (O-VPM + D-VPM)" },
      { k: "o_vpm", lbl: "O-VPM", tip: "Offensive VPM: offensive PBP EPA + Sideout RAPM" },
      { k: "d_vpm", lbl: "D-VPM", tip: "Defensive VPM: defensive PBP EPA + Serve RAPM" },
      { k: "v_eff", lbl: "V-Eff", tip: "Expected Points Added (EPA) per 100 touches" },
      { k: "true_hit", lbl: "TrueHit%", tip: "(True Kills - Direct Attack Errors) / Attack Attempts" },
      { k: "usage", lbl: "Use", tip: "Usage rate: attributed touches per rally played" },
      { k: "rapm", lbl: "RAPM", tip: "Regularized Adjusted Plus-Minus (pts/100 rallies)" },
      { k: "v_war", lbl: "V-WAR", tip: "BO3-21 match Wins Above Replacement (p20 baseline)" },
      { k: "bt_mmr", lbl: "MMR", tip: "Global Regularized Bradley-Terry MMR (mean 1500)" },
      { k: "rallies", lbl: "Rallies", tip: "Play-by-play telemetry rallies played" }
    ] : [
      { k: "name", lbl: "Player", left: true, tip: "Display name and last 4 SteamID digits" },
      { k: "bt_mmr", lbl: "BT MMR", tip: "Global Regularized Bradley-Terry MMR (removes chronological bias)" },
      { k: "elo_mmr", lbl: "Elo MMR", tip: "Sequential Chronological Team Elo (start 1500, K=32)" },
      { k: "peak_elo", lbl: "Peak Elo", tip: "Highest chronological Elo reached" },
      { k: "gp", lbl: "GP", tip: "Verified online games played" }, { k: "w", lbl: "W", tip: "Match wins" }, { k: "l", lbl: "L", tip: "Match losses" },
      { k: "win_pct", lbl: "Win%", tip: "Match win percentage" }, { k: "cur_streak", lbl: "Streak", tip: "Current consecutive win/loss streak" }
    ];
    mainTblHead.innerHTML = `<tr><th class="left">#</th>` + cols.map(c => {
      const isCur = state.tblSort.key === c.k, ariaSort = isCur ? (state.tblSort.dir > 0 ? "ascending" : "descending") : "none";
      return `<th class="sort ${c.left ? "left" : ""}" data-sort="${c.k}" tabindex="0" aria-sort="${ariaSort}" title="${esc(c.tip)}">${c.lbl}${isCur ? (state.tblSort.dir < 0 ? " ▼" : " ▲") : ""}</th>`;
    }).join("") + `</tr>`;

    const list = isEff
      ? players.filter(p => !p.is_blacklisted && (state.tblArch === "all" || p.arch === Number(state.tblArch)) && (!q || p.name.toLowerCase().includes(q) || p.id.toLowerCase().includes(q)))
      : eligibleMmrPlayers.filter(p => !q || p.name.toLowerCase().includes(q) || p.id.toLowerCase().includes(q));
    const sk = (!isEff && list.length && !(state.tblSort.key in list[0])) ? "bt_mmr" : state.tblSort.key, sd = state.tblSort.dir;
    list.sort((a, b) => sk === "name" ? sd * String(a[sk]).localeCompare(String(b[sk])) : sd * ((a[sk] ?? -1e9) - (b[sk] ?? -1e9)));

    const shown = list.slice(0, state.mainTblLimit);
    mainTblBody.innerHTML = isEff ? shown.map((p, i) => `
      <tr class="clickable" data-pidx="${p.idx}" tabindex="0">
        <td class="left muted">${i + 1}</td><td class="left"><b>${esc(p.name)}</b> <span class="muted">${esc(p.id)}</span></td>
        <td class="left"><span class="dot" style="background:${ARCH_COLORS[p.arch]}"></span>${ARCH_NAMES[p.arch]}</td>
        <td class="right ${valCls(p.vpm)}"><b>${fmt(p.vpm, 2, true)}</b> <span class="muted">±${fmt(p.vpm_se, 1)}</span></td>
        <td class="right">${fmt(p.o_vpm, 2, true)}</td><td class="right">${fmt(p.d_vpm, 2, true)}</td>
        <td class="right ${valCls(p.v_eff)}">${fmt(p.v_eff, 2, true)}</td><td class="right">${fmtPct(p.true_hit, 1)}</td>
        <td class="right">${fmt(p.usage, 2)}</td><td class="right ${valCls(p.rapm)}">${fmt(p.rapm, 2, true)}</td>
        <td class="right">${fmt(p.v_war, 2, true)}</td><td class="right">${fmt(p.bt_mmr, 1)}</td><td class="right">${p.rallies}</td>
      </tr>`).join("") : shown.map((p, i) => {
      const stCls = p.cur_streak > 0 ? "pos" : (p.cur_streak < 0 ? "neg" : "muted");
      return `<tr class="clickable" data-midx="${p.idx}" tabindex="0">
        <td class="left muted">${i + 1}</td><td class="left"><b>${esc(p.name)}</b> <span class="muted">${esc(p.id)}</span></td>
        <td class="right"><b>${p.bt_mmr.toFixed(1)}</b> <span class="muted">±${fmt(p.bt_se, 0)}</span></td>
        <td class="right">${p.elo_mmr.toFixed(1)}</td><td class="right">${p.peak_elo.toFixed(1)}</td>
        <td class="right">${p.gp}</td><td class="right">${p.w}</td><td class="right">${p.l}</td>
        <td class="right">${p.win_pct.toFixed(1)}%</td><td class="right"><span class="${stCls}">${fmtStreak(p.cur_streak)}</span></td>
      </tr>`;
    }).join("");

    const moreEl = document.getElementById("main-tbl-more");
    if (moreEl) {
      const rem = list.length - shown.length;
      if (list.length > 50) {
        moreEl.innerHTML = `<div class="row" style="gap:8px;margin-top:10px;justify-content:center;">${rem > 0 ? `<button type="button" class="btn btn-sm" id="main-tbl-step-btn">Show 50 more</button><button type="button" class="btn btn-sm btn-ghost" id="main-tbl-all-btn">Show all (${list.length})</button>` : ""}${state.mainTblLimit > 50 ? `<button type="button" class="btn btn-sm btn-ghost" id="main-tbl-less-btn">Collapse to 50</button>` : ""}</div>`;
        const stepB = document.getElementById("main-tbl-step-btn"), allB = document.getElementById("main-tbl-all-btn"), lessB = document.getElementById("main-tbl-less-btn");
        if (stepB) stepB.addEventListener("click", () => { state.mainTblLimit = Math.min(list.length, state.mainTblLimit + 50); renderMainTable(); });
        if (allB) allB.addEventListener("click", () => { state.mainTblLimit = list.length; renderMainTable(); });
        if (lessB) lessB.addEventListener("click", () => { state.mainTblLimit = 50; renderMainTable(); });
      } else moreEl.innerHTML = "";
    }
  }

  cmpA.addEventListener("change", e => { state.cmpA = Number(e.target.value); renderCompare(); if (typeof syncUrlState === "function") syncUrlState({ push: false }); });
  cmpB.addEventListener("change", e => { state.cmpB = Number(e.target.value); renderCompare(); if (typeof syncUrlState === "function") syncUrlState({ push: false }); });
  document.getElementById("cmp-swap").addEventListener("click", () => { const tmp = state.cmpA; state.cmpA = state.cmpB; state.cmpB = tmp; populateCompareSelects(); renderCompare(); if (typeof syncUrlState === "function") syncUrlState({ push: false }); });
  const setTblMode = mode => {
    const isEff = mode === "eff";
    state.tblMode = mode; state.tblSort = { key: isEff ? "vpm" : "bt_mmr", dir: -1 }; state.mainTblLimit = 50;
    document.getElementById("tbl-arch-filter").classList.toggle("hidden", !isEff);
    const effB = document.getElementById("tbl-mode-eff"), mmrB = document.getElementById("tbl-mode-mmr");
    effB.classList.toggle("is-active", isEff); effB.setAttribute("aria-selected", String(isEff));
    mmrB.classList.toggle("is-active", !isEff); mmrB.setAttribute("aria-selected", String(!isEff));
    renderMainTable();
  };
  document.getElementById("tbl-mode-eff").addEventListener("click", () => setTblMode("eff"));
  document.getElementById("tbl-mode-mmr").addEventListener("click", () => setTblMode("mmr"));
  document.getElementById("tbl-arch-filter").addEventListener("change", e => { state.tblArch = e.target.value; state.mainTblLimit = 50; renderMainTable(); });
  const applyTblSearch = debounce(() => { state.mainTblLimit = 50; renderMainTable(); }, 150);
  document.getElementById("tbl-search").addEventListener("input", e => { state.tblSearch = e.target.value; applyTblSearch(); });
