  // GOLD SPLIT-BUCKET DATA CACHE & LAZY LOADERS
  const SPEC = SITE_DATA.specialists || null;
  const MATCH_GRADES = SITE_DATA.match_grades || {};
  const RECENT_MATCHES = IS_SPLIT_DATA ? (SITE_DATA.recent_matches || []) : [];
  const MATCH_CACHE = new Map();
  const MATCH_ID_RE = /^m[0-9a-f]{10}$/i;
  const MATCH_ID_TO_IDX = new Map();
  let _matchIdsPromise = null;
  let _matchIdsLoaded = false;
  function _indexMatchId(mi, m) {
    if (m && typeof m[9] === "string" && m[9]) {
      MATCH_ID_TO_IDX.set(m[9].toLowerCase(), mi);
    }
  }
  if (IS_SPLIT_DATA) {
    RECENT_MATCHES.forEach(([mi, m, grades]) => {
      MATCH_CACHE.set(mi, m);
      _indexMatchId(mi, m);
      if (grades !== undefined) MATCH_GRADES[String(mi)] = grades;
    });
  } else if (Array.isArray(SITE_DATA.matches)) {
    SITE_DATA.matches.forEach((m, mi) => _indexMatchId(mi, m));
  }
  const _pBucketCache = new Map();
  const _mBucketCache = new Map();
  const _dataQs = () => {
    const v = (SITE_DATA.meta && SITE_DATA.meta.data_ver) || (typeof DATA_VER === "string" ? DATA_VER : "");
    return v ? `?v=${encodeURIComponent(v)}` : "";
  };

  function getMatchByIdx(mi) {
    return IS_SPLIT_DATA ? (MATCH_CACHE.get(mi) || null) : ((SITE_DATA.matches && SITE_DATA.matches[mi]) || null);
  }

  function _unwrapBucket(bucket) {
    const expectedVer = (SITE_DATA.meta && SITE_DATA.meta.data_ver) || (typeof DATA_VER === "string" ? DATA_VER : "");
    if (bucket && typeof bucket.ver === "string" && expectedVer && bucket.ver !== expectedVer) {
      showDataSkewBanner();
      throw new Error("Site updated; please reload page");
    }
    const raw = bucket && typeof bucket.ver === "string" && bucket.items ? bucket.items : bucket;
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
      throw new Error("Invalid bucket payload");
    }
    return raw;
  }

  function ensurePlayerData(mmrIdx) {
    if (!IS_SPLIT_DATA) return Promise.resolve(mmrPlayers[mmrIdx] || null);
    if (mmrIdx < 0 || mmrIdx >= mmrPlayers.length) return Promise.resolve(null);
    const target = mmrPlayers[mmrIdx];
    if (target.timeline !== null) return Promise.resolve(target);
    const nBuckets = (SITE_DATA.meta && SITE_DATA.meta.player_buckets) || 64;
    const b = mmrIdx % nBuckets;
    let p = _pBucketCache.get(b);
    if (!p) {
      const url = `data/players/b_${String(b).padStart(2, "0")}.json${_dataQs()}`;
      p = fetchJsonWithTimeout(url, 15000).then(bucket => {
        const raw = _unwrapBucket(bucket);
        for (const [k, entry] of Object.entries(raw)) {
          const pi = Number(k);
          const pl = mmrPlayers[pi];
          if (!pl) continue;
          pl.timeline = (entry.tl || []).map(row => ({
            gno: row[0], matchIdx: row[1], ts: row[2], mode: row[3], stage: row[4],
            won: !!row[5], setsStr: row[6], elo: row[7], delta: row[8],
            ranked: !!row[9], mates: row[10], opps: row[11]
          }));
          const perfMap = new Map();
          if (entry.perf) {
            for (const [mk, pv] of Object.entries(entry.perf)) perfMap.set(Number(mk), pv);
          }
          pl._perf = perfMap;
          pl._hist = entry.hist || null;
          pl._t14 = entry.t14 || null;
          pl._rad = entry.rad || null;
        }
        for (let pi = b; pi < mmrPlayers.length; pi += nBuckets) {
          if (mmrPlayers[pi].timeline === null) {
            mmrPlayers[pi].timeline = [];
            mmrPlayers[pi]._perf = new Map();
            mmrPlayers[pi]._rad = null;
          }
        }
        return raw;
      }).catch(err => {
        _pBucketCache.delete(b);
        throw err;
      });
      _pBucketCache.set(b, p);
    }
    return p.then(() => mmrPlayers[mmrIdx]);
  }

  function ensureMatchData(matchIdx) {
    if (!IS_SPLIT_DATA) {
      return Promise.resolve({ m: getMatchByIdx(matchIdx), grades: MATCH_GRADES[String(matchIdx)] ?? null });
    }
    if (MATCH_CACHE.has(matchIdx) && hasOwn(MATCH_GRADES, String(matchIdx))) {
      return Promise.resolve({ m: MATCH_CACHE.get(matchIdx), grades: MATCH_GRADES[String(matchIdx)] });
    }
    const nBuckets = (SITE_DATA.meta && SITE_DATA.meta.match_buckets) || 32;
    const b = matchIdx % nBuckets;
    let p = _mBucketCache.get(b);
    if (!p) {
      const url = `data/matches/b_${String(b).padStart(2, "0")}.json${_dataQs()}`;
      p = fetchJsonWithTimeout(url, 15000).then(bucket => {
        const raw = _unwrapBucket(bucket);
        for (const [k, entry] of Object.entries(raw)) {
          const mi = Number(k);
          if (entry && entry.m) {
            MATCH_CACHE.set(mi, entry.m);
            _indexMatchId(mi, entry.m);
          }
          MATCH_GRADES[String(mi)] = entry ? (entry.grades ?? null) : null;
        }
        return raw;
      }).catch(err => {
        _mBucketCache.delete(b);
        throw err;
      });
      _mBucketCache.set(b, p);
    }
    return p.then(() => {
      if (!hasOwn(MATCH_GRADES, String(matchIdx))) {
        MATCH_GRADES[String(matchIdx)] = null;
      }
      return { m: MATCH_CACHE.get(matchIdx) || null, grades: MATCH_GRADES[String(matchIdx)] };
    });
  }

  function getMatchParam(mi) {
    const m = getMatchByIdx(mi);
    return (m && typeof m[9] === "string" && m[9]) ? m[9] : String(mi);
  }

  function resolveMatchParamSync(raw) {
    const q = String(raw || "").trim();
    if (!q) return { found: false, idx: -1, pending: false };
    if (/^\d+$/.test(q)) {
      const n = Number(q);
      const total = IS_SPLIT_DATA
        ? Number((SITE_DATA.meta && SITE_DATA.meta.total_matches) || 0)
        : (Array.isArray(SITE_DATA.matches) ? SITE_DATA.matches.length : 0);
      const ok = Number.isInteger(n) && n >= 0 && (!total || n < total);
      return { found: ok, idx: ok ? n : -1, pending: false };
    }
    if (MATCH_ID_RE.test(q)) {
      const key = q.toLowerCase();
      if (MATCH_ID_TO_IDX.has(key)) return { found: true, idx: MATCH_ID_TO_IDX.get(key), pending: false };
      if (!IS_SPLIT_DATA || _matchIdsLoaded) return { found: false, idx: -1, pending: false };
      return { found: false, idx: -1, pending: true };
    }
    return { found: false, idx: -1, pending: false };
  }

  function resolveMatchParam(raw) {
    const syncHit = resolveMatchParamSync(raw);
    if (!syncHit.pending) return Promise.resolve(syncHit.idx);
    const key = String(raw || "").trim().toLowerCase();
    if (!_matchIdsPromise) {
      _matchIdsPromise = fetchJsonWithTimeout(`data/match_ids.json${_dataQs()}`, 15000).then(doc => {
        const expectedVer = (SITE_DATA.meta && SITE_DATA.meta.data_ver) || (typeof DATA_VER === "string" ? DATA_VER : "");
        if (doc && typeof doc.ver === "string" && expectedVer && doc.ver !== expectedVer) {
          showDataSkewBanner();
          throw new Error("Site updated; please reload page");
        }
        if (!doc || !Array.isArray(doc.ids)) {
          throw new Error("Invalid match ID index");
        }
        for (let mi = 0; mi < doc.ids.length; mi++) {
          const mid = doc.ids[mi];
          if (typeof mid === "string" && mid) MATCH_ID_TO_IDX.set(mid.toLowerCase(), mi);
        }
        _matchIdsLoaded = true;
        return MATCH_ID_TO_IDX;
      }).catch(err => {
        _matchIdsPromise = null;
        throw err;
      });
    }
    return _matchIdsPromise.then(() => (MATCH_ID_TO_IDX.has(key) ? MATCH_ID_TO_IDX.get(key) : -1));
  }

  // SERVE PRESSURE, BLOCKING, PROFILE DOSSIER, MATCH GRADE SHEETS & COMPARE ROLES

  const specServers = SPEC ? SPEC.servers.map((r, i) => ({
    idx: i, name: safeName(r[0], r[1]), id: r[1], mmr_idx: r[2], qualified: r[3] === 1, rallies: r[4],
    n: r[5], jmp_n: r[6], flt_n: r[7], sum_d: r[8], eff_raw: r[9], sp_vpm: r[10],
    ace_pct: r[11], err_pct: r[12], opp_g3_pct: r[13], flt_pct: r[14], vpm: r[15],
    rec_eff: r[16], rec_n: r[17], jmp_eff: r[18], flt_eff: r[19],
    srv_rapm: r[20] ?? null, set_rcv_pct: r[21] ?? null, nonset_t2_pct: r[22] ?? null, opp_sos: r[23] ?? null,
    disr_rapm: r[24] ?? null, ace_err_rapm: r[25] ?? null,
    disrupt_pct: (r[13] !== null && r[13] !== undefined) ? +(100 - r[13]).toFixed(1) : null,
    is_primary: (r[14] ?? 0) < 50
  })) : [];

  const BLK_EFF_SHRINK = 60;
  const specBlockers = SPEC ? SPEC.blockers.map((r, i) => ({
    idx: i, name: safeName(r[0], r[1]), id: r[1], mmr_idx: r[2], qualified: r[3] === 1, rallies: r[4],
    n: r[5], stuff_n: r[6], inplay_n: r[7], err_n: r[8], sum_d: r[9], eff_raw: r[10],
    blk_vpm: r[11], stuff_pct: r[12], inplay_pct: r[13], err_pct: r[14], blk_epa_r: r[15],
    vpm: r[16], rec_eff: r[17], rec_n: r[18], srv_rapm: r[19] ?? null, is_primary: (r[12] ?? 0) >= 35
  })) : [];

  const srvByKey = new Map(specServers.filter(r => r.qualified).map(r => [r.name + "::" + r.id, r]));
  const blkByKey = new Map(specBlockers.filter(r => r.qualified).map(r => [r.name + "::" + r.id, r]));
  players.forEach(p => {
    const key = p.name + "::" + p.id;
    const sr = srvByKey.get(key), bl = blkByKey.get(key);
    p.sp_eff = sr ? (100 * sr.sum_d) / (sr.n + 40) : null;
    p.blk_eff = bl ? (100 * bl.sum_d) / (bl.n + BLK_EFF_SHRINK) : null;
  });

  const hasBlockers = specBlockers.length > 0;
  if (!hasBlockers) {
    const bBtn = document.getElementById("r-spec-mode-blk");
    if (bBtn) bBtn.classList.add("hidden");
    const specTabBtn = document.querySelector('#nav-tabs-advanced [data-tab="specialists"]');
    if (specTabBtn) specTabBtn.textContent = "serve";
    const specH2 = document.querySelector("#tab-specialists h2");
    if (specH2) specH2.textContent = "Serve pressure";
    const specSub = document.getElementById("spec-sub");
    if (specSub) specSub.textContent = "Balanced serve pressure (SP-RAPM & SP-Eff) weighting non-ace pass disruption alongside aces and faults.";
  }

  Object.assign(state, {
    specMode: "srv", specMSrv: 40, specMBlk: BLK_EFF_SHRINK, specUnqual: false, specErr: true, specDimLow: false, specRecent: false,
    specSearch: "", specSelSrv: 0, specSelBlk: 0,
    specSortSrv: { key: "srv_rapm", dir: -1 }, specSortBlk: { key: "eff", dir: -1 }
  });

  function renderSpecialistsTab() {
    if (!hasPbp || !SPEC) return;
    const sm = SPEC.meta;
    if (!hasBlockers && state.specMode === "blk") state.specMode = "srv";
    const isSrv = state.specMode === "srv";
    const mS = isSrv ? state.specMSrv : state.specMBlk;
    const mSld = document.getElementById("r-spec-m-slider");
    const mVal = document.getElementById("r-spec-m-val");
    if (mSld) mSld.value = String(mS);
    if (mVal) mVal.textContent = String(mS);
    const srcRows = isSrv ? specServers : specBlockers;
    if (!srcRows.length) return;
    const sig = isSrv ? (sm.srv_sigma || 20) : (sm.blk_sigma || 30);
    const lowMin = isSrv ? 60 : 80;

    const rows = srcRows.filter(p => !isBlacklistedRow(p)).map(p => {
      const eff_all = (100 * p.sum_d) / Math.max(1, p.n + mS);
      return {
        ...p,
        eff_all,
        eff: state.specRecent ? p.rec_eff : eff_all,
        se: sig / Math.sqrt(Math.max(1, (state.specRecent ? Math.max(0, p.rec_n) : p.n) + mS)),
        per_r: p.n / Math.max(1, p.rallies),
        low_conf: !p.qualified || (state.specRecent ? p.rec_n < 15 : p.n < lowMin)
      };
    });

    const qList = rows.filter(p => p.qualified && p.eff !== null);
    const byEff = [...qList].sort((a, b) => isSrv ? ((b.srv_rapm ?? b.eff) - (a.srv_rapm ?? a.eff)) : (b.eff - a.eff));
    const lblEff = isSrv ? "SP-Eff" : "Blk-Eff";
    const subSb = isSrv ? `Serve SB ${fmt(sm.srv_rapm_sess_sb ?? sm.srv_sb, 3)}${sm.disr_rapm_sess_sb !== undefined && sm.disr_rapm_sess_sb !== null ? ` · Disr SB ${fmt(sm.disr_rapm_sess_sb, 3)}` : ""}` : `Block SB ${fmt(sm.blk_sb, 3)}`;
    document.getElementById("spec-sub").textContent = isSrv
      ? `5-fold OOF serve pressure across ${sm.srv_events_human.toLocaleString()} human serves balancing high-level log-odds aces/faults (~9% baseline) and non-ace receive/set disruption (${fmt(sm.srv_disr_weight || 4, 1)}x disruption weight; ${subSb}).`
      : `5-fold OOF net blocking across ${sm.blk_events_human.toLocaleString()} human touched blocks (${subSb}). Blk-Eff scores touched blocks only; no-touch space coverage / funnel blocking shows up in Serve RAPM.`;
    document.getElementById("r-spec-chart-title").textContent = isSrv ? "Serve pressure explorer (dot = serves)" : "Blocking explorer (dot = blocks)";
    document.getElementById("r-spec-tbl-title").textContent = isSrv ? "Serve pressure leaderboard" : "Front-row blocking leaderboard";
    document.getElementById("r-spec-tbl-note").textContent = isSrv
      ? "Eligibility: >=20 serves (>=35 serves & >=300R qualified). Default sort: opponent-adjusted SP-RAPM. Blue = Jump server, Orange = Float-heavy (>=50%)."
      : "Eligibility: >=10 blocks (>=50 blocks & >=250R qualified). Blue = >=35% stuff rate.";

    const secondCard = isSrv
      ? (() => {
          const bestDisr = [...qList].filter(p => p.disr_rapm !== null).sort((a, b) => b.disr_rapm - a.disr_rapm)[0];
          return bestDisr ? { lbl: "Top Disr-RAPM", val: bestDisr.name, sub: `${fmt(bestDisr.disr_rapm, 2, true)} (${bestDisr.disrupt_pct !== null ? fmt(bestDisr.disrupt_pct, 1) + "% disr" : "-"})`, tip: "Highest opponent-adjusted non-ace disruption on received serves", pickIdx: bestDisr.idx } : { lbl: "Top Disr-RAPM", val: "-", sub: "" };
        })()
      : (() => {
          const bestStf = [...qList].sort((a, b) => (b.stuff_pct ?? -9) - (a.stuff_pct ?? -9))[0];
          return bestStf ? { lbl: "Top Stuff%", val: bestStf.name, sub: `${fmt(bestStf.stuff_pct, 1)}% (${bestStf.stuff_n}/${bestStf.n})`, tip: "Highest terminal stuff-block share", pickIdx: bestStf.idx } : { lbl: "Top Stuff%", val: "-", sub: "" };
        })();
    const thirdCard = isSrv
      ? (() => {
          const bestAce = [...qList].sort((a, b) => (b.ace_pct ?? -9) - (a.ace_pct ?? -9))[0];
          return bestAce ? { lbl: "Top TrueAce%", val: bestAce.name, sub: `${fmt(bestAce.ace_pct, 1)}% (${fmt(bestAce.err_pct, 1)}% err)`, tip: "Highest true ace rate", pickIdx: bestAce.idx } : { lbl: "Top TrueAce%", val: "-", sub: "" };
        })()
      : (() => {
          const bestEpa = [...qList].sort((a, b) => b.blk_epa_r - a.blk_epa_r)[0];
          return bestEpa ? { lbl: "Top BlkEPA/100R", val: bestEpa.name, sub: `${fmt(bestEpa.blk_epa_r, 2, true)} (${bestEpa.n} blk)`, tip: "Highest lobby-centered outcome-aware block EPA per 100 block-tracked rallies", pickIdx: bestEpa.idx } : { lbl: "Top BlkEPA/100R", val: "-", sub: "" };
        })();

    const pickSel = idx => { if (isSrv) state.specSelSrv = idx; else state.specSelBlk = idx; renderSpecialistsTab(); };
    renderRoleKpis("spec-kpis", [
      byEff[0] ? { lbl: isSrv ? "Top SP-RAPM" : `Top ${lblEff} (m=${mS}${state.specRecent ? ", 7d" : ""})`, val: byEff[0].name, sub: isSrv ? `${fmt(byEff[0].srv_rapm, 2, true)} (${byEff[0].n} srv · Disr ${fmt(byEff[0].disr_rapm, 2, true)})` : `${fmt(byEff[0].eff, 2, true)} ±${fmt(byEff[0].se, 1)} (${byEff[0].n})`, tip: isSrv ? "Highest opponent- and teammate-adjusted SP-RAPM (aces/faults + disruption)" : `Highest ${lblEff}`, pickIdx: byEff[0].idx } : { lbl: `Top ${lblEff}`, val: "-", sub: "" },
      secondCard,
      thirdCard,
      { lbl: isSrv ? "Qualified servers" : "Qualified blockers", val: `${isSrv ? sm.srv_qual_n : sm.blk_qual_n} players`, sub: `${subSb}`, tip: "Reliability of specialist skill" }
    ], pickSel);

    renderRoleLegend("r-spec-legend", isSrv ? "Jump-heavy (<50% float)" : "High stuff (>=35%)", isSrv ? "Float-heavy (>=50%)" : "Touch / control (<35%)", state.specUnqual, state.specDimLow);
    const q = state.specSearch.trim().toLowerCase();
    const list = rows.filter(p => (state.specUnqual || p.qualified) && (!state.specRecent || p.eff !== null) && (!q || p.name.toLowerCase().includes(q)));
    let selIdx = isSrv ? state.specSelSrv : state.specSelBlk;
    const p = list.find(x => x.idx === selIdx) || list[0] || rows[selIdx] || rows[0];
    if (p && selIdx !== p.idx && list.some(x => x.idx === p.idx)) {
      selIdx = p.idx;
      if (isSrv) state.specSelSrv = selIdx; else state.specSelBlk = selIdx;
    }

    renderRoleScatter("r-spec-svg", "r-spec-tip", list, {
      xFn: p => p.per_r, yFn: p => p.eff, ySeFn: p => p.se,
      showErrBars: state.specErr, dimLowConf: state.specDimLow, isLowConfFn: p => p.low_conf,
      rFn: p => Math.max(4.5, Math.min(12.5, Math.sqrt(p.n) * (isSrv ? 0.55 : 0.78))), xDec: 2,
      xLabel: isSrv ? "Serve volume (serves / rally)" : "Block volume (blocks / rally)",
      yLabel: `${lblEff}${state.specRecent ? " (Last 7d)" : ""} (pts / 100, m=${mS})`,
      selIdx,
      tipHtml: p => isSrv
        ? `<b>${esc(p.name)}</b><br/>SP-RAPM: <b>${fmt(p.srv_rapm, 2, true)}</b> (Disr: ${fmt(p.disr_rapm, 2, true)} · Ace/Err: ${fmt(p.ace_err_rapm, 2, true)})<br/>SP-Eff: ${fmt(p.eff, 2, true)} (±${fmt(p.se, 1)}) · Srv: ${p.n} (${p.jmp_n} jmp, ${p.flt_n} flt)<br/>Disrupt%: ${p.disrupt_pct !== null ? fmt(p.disrupt_pct, 1) + "%" : "-"} · Ace%: ${fmt(p.ace_pct, 1)}% · Err%: ${fmt(p.err_pct, 1)}%`
        : `<b>${esc(p.name)}</b><br/>Blk-Eff: <b>${fmt(p.eff, 2, true)}</b> (±${fmt(p.se, 1)}) · SrvRAPM: ${fmt(p.srv_rapm, 2, true)}<br/>BlkEPA/100R: ${fmt(p.blk_epa_r, 2, true)} · Blk: ${p.n} (${p.stuff_n} stuff, ${p.inplay_n} touch, ${p.err_n} err)`,
      onSelect: pickSel
    });

    document.getElementById("r-spec-detail").innerHTML = `
      <div class="between" style="padding-bottom:6px;">
        <div>
          <h3 style="font-size:var(--text-heading);">${esc(p.name)} ${p.qualified ? "" : '<span class="muted">(unq)</span>'}</h3>
          <div class="muted">${isSrv ? (p.flt_pct >= 50 ? "Float-heavy" : "Jump server") : (p.stuff_pct >= 35 ? "Stuff blocker" : "Touch blocker")} · ${p.rallies}R</div>
        </div>
        <div style="text-align:right;">
          <div class="muted">${isSrv ? "SP-RAPM" : `${lblEff} (m=${mS})`}</div>
          <div class="kpi-val tabnum ${valCls(isSrv ? (p.srv_rapm ?? p.eff) : p.eff)}">${isSrv ? fmt(p.srv_rapm, 2, true) : `${fmt(p.eff, 2, true)} <span class="muted" style="font-size:var(--text-sm);font-weight:500;">±${fmt(p.se, 1)}</span>`}</div>
        </div>
      </div>
      ${detailGridHtml(isSrv ? [
        ["Disr-RAPM / AceErr-RAPM", `${fmt(p.disr_rapm, 2, true)} / ${fmt(p.ace_err_rapm, 2, true)}`, valCls(p.disr_rapm ?? p.ace_err_rapm)],
        ["SP-Eff (m=" + mS + ") / raw", `${fmt(p.eff, 2, true)} / ${fmt(p.eff_raw, 2, true)}`, valCls(p.eff)],
        ["Disrupt% / Float%", `${p.disrupt_pct !== null ? fmt(p.disrupt_pct, 1) + "%" : "-"} / ${fmt(p.flt_pct, 1)}%`, ""],
        ["TrueAce% / SrvErr%", `${fmt(p.ace_pct, 1)}% / ${fmt(p.err_pct, 1)}%`, ""],
        ["Jump / Float SP-Eff", `${fmt(p.jmp_eff, 1, true)} / ${fmt(p.flt_eff, 1, true)}`, ""],
        ["Serves (Jmp / Flt)", `${p.n} (${p.jmp_n} / ${p.flt_n})`, ""],
        ["SetRcv% / NonSet2T%", `${p.set_rcv_pct !== null ? fmt(p.set_rcv_pct, 1) + "%" : "-"} / ${p.nonset_t2_pct !== null ? fmt(p.nonset_t2_pct, 1) + "%" : "-"}`, ""],
        ["OppSoS · Last 7d (" + p.rec_n + ")", `${fmt(p.opp_sos, 2, true)} · ${fmt(p.rec_eff, 2, true)}`, ""]
      ] : [
        ["Blk-Eff raw (m=0)", fmt(p.eff_raw, 2, true), valCls(p.eff_raw)],
        ["Blk-VPM (/100R)", fmt(p.blk_vpm, 2, true), valCls(p.blk_vpm)],
        ["Blocks (Stf/Touch/Err)", `${p.n} (${p.stuff_n}/${p.inplay_n}/${p.err_n})`, ""],
        ["Stuff% / InPlay% / Err%", `${fmt(p.stuff_pct, 1)}% / ${fmt(p.inplay_pct, 1)}% / ${fmt(p.err_pct, 1)}%`, ""],
        ["BlkEPA / 100R", fmt(p.blk_epa_r, 2, true), valCls(p.blk_epa_r)],
        ["Serve RAPM (space)", fmt(p.srv_rapm, 2, true), valCls(p.srv_rapm)],
        [`Last 7d (${p.rec_n} blk)`, fmt(p.rec_eff, 2, true), valCls(p.rec_eff)],
        ["Blocks/R · VPM", `${fmt(p.per_r, 2)} · ${fmt(p.vpm, 2, true)}`, ""]
      ])}
      ${p.mmr_idx >= 0 ? `<button id="r-spec-open-prof" type="button" class="btn btn-sm btn-primary" style="margin-top:auto;">Open full profile</button>` : ""}`;
    const btn = document.getElementById("r-spec-open-prof");
    if (btn) btn.onclick = () => openPlayerProfile(p.mmr_idx);

    const cols = isSrv ? [
      { k: "name", lbl: "Player", left: true, tip: "Player display name" },
      { k: "srv_rapm", lbl: "SP-RAPM", tip: "Opponent- and teammate-adjusted serve rating combining high-level log-odds aces/faults + 4x non-ace disruption" },
      { k: "disr_rapm", lbl: "Disr-RAPM", tip: "Opponent- and teammate-adjusted pure disruption on received serves (excludes aces & faults)" },
      { k: "disrupt_pct", lbl: "Disrupt%", tip: "Share of received serves that prevent a clean in-system pass and set" },
      { k: "ace_pct", lbl: "Ace%", tip: "True ace percentage" },
      { k: "err_pct", lbl: "Err%", tip: "Serve fault percentage" },
      { k: "eff", lbl: "SP-Eff", tip: "Unadjusted serve pressure per 100 serves (m slider)" },
      { k: "n", lbl: "Srv", tip: "Total human serves tracked" },
      { k: "set_rcv_pct", lbl: "SetRcv%", tip: "Share of received serves forcing the opposing designated setter to take 1st contact" },
      { k: "nonset_t2_pct", lbl: "NonSet2T%", tip: "Share of 2nd-touch sets taken by a non-designated setter" },
      { k: "opp_sos", lbl: "OppSoS", tip: "Average receiving-team strength faced (positive = tougher receivers)" },
      { k: "rec_eff", lbl: "7d", tip: "Last 7 days SP-Eff" },
      { k: "vpm", lbl: "VPM", tip: "Overall Volleyball Plus-Minus" }
    ] : [
      { k: "name", lbl: "Player", left: true, tip: "Player display name" },
      { k: "eff", lbl: "Blk-Eff", tip: "Centered Block EPA/100 blocks (m slider)" },
      { k: "blk_vpm", lbl: "BlkVPM", tip: "Block value per 100 block-tracked rallies (m=150)" },
      { k: "n", lbl: "Blk", tip: "Total net blocks" },
      { k: "stuff_pct", lbl: "Stuff%", tip: "Terminal stuff-block rate" },
      { k: "inplay_pct", lbl: "Touch%", tip: "Blocks kept in play" },
      { k: "err_pct", lbl: "Err%", tip: "Block error / tool-out terminal rate" },
      { k: "blk_epa_r", lbl: "BlkEPA/R", tip: "Lobby-centered outcome-aware block EPA per 100 block-tracked rallies" },
      { k: "srv_rapm", lbl: "SrvRAPM", tip: "Breakpoint Serve RAPM (captures no-touch space coverage and funnel blocking)" },
      { k: "rec_eff", lbl: "7d", tip: "Last 7 days Blk-Eff" },
      { k: "vpm", lbl: "VPM", tip: "Overall Volleyball Plus-Minus" }
    ];
    const sortSt = isSrv ? state.specSortSrv : state.specSortBlk;
    renderRoleTable("r-spec-tbl-head", "r-spec-tbl-body", list, cols, sortSt, selIdx,
      k => { sortSt.dir = sortSt.key === k ? -sortSt.dir : (k === "name" ? 1 : -1); sortSt.key = k; resetRoleTblLimit("r-spec-tbl-body"); renderSpecialistsTab(); },
      pickSel,
      r => isSrv ? `
        <td class="left"><b>${esc(r.name)}</b>${r.qualified ? "" : ' <span class="muted">(unq)</span>'}</td>
        <td class="right ${valCls(r.srv_rapm)}"><b>${fmt(r.srv_rapm, 2, true)}</b></td>
        <td class="right ${valCls(r.disr_rapm)}">${fmt(r.disr_rapm, 2, true)}</td>
        <td class="right">${r.disrupt_pct !== null ? fmt(r.disrupt_pct, 1) + "%" : "-"}</td>
        <td class="right">${fmt(r.ace_pct, 1)}%</td>
        <td class="right">${fmt(r.err_pct, 1)}%</td>
        <td class="right ${valCls(r.eff)}">${fmt(r.eff, 2, true)}</td>
        <td class="right">${r.n}</td>
        <td class="right">${r.set_rcv_pct !== null ? fmt(r.set_rcv_pct, 1) + "%" : "-"}</td>
        <td class="right">${r.nonset_t2_pct !== null ? fmt(r.nonset_t2_pct, 1) + "%" : "-"}</td>
        <td class="right ${valCls(r.opp_sos)}">${fmt(r.opp_sos, 2, true)}</td>
        <td class="right ${valCls(r.rec_eff)}">${fmt(r.rec_eff, 1, true)}</td>
        <td class="right">${fmt(r.vpm, 2, true)}</td>` : `
        <td class="left"><b>${esc(r.name)}</b>${r.qualified ? "" : ' <span class="muted">(unq)</span>'}</td>
        <td class="right ${valCls(r.eff)}"><b>${fmt(r.eff, 2, true)}</b></td>
        <td class="right">${fmt(r.blk_vpm, 2, true)}</td>
        <td class="right">${r.n}</td>
        <td class="right">${fmt(r.stuff_pct, 1)}%</td>
        <td class="right">${fmt(r.inplay_pct, 1)}%</td>
        <td class="right">${fmt(r.err_pct, 1)}%</td>
        <td class="right">${fmt(r.blk_epa_r, 2, true)}</td>
        <td class="right ${valCls(r.srv_rapm)}">${fmt(r.srv_rapm, 2, true)}</td>
        <td class="right ${valCls(r.rec_eff)}">${fmt(r.rec_eff, 1, true)}</td>
        <td class="right">${fmt(r.vpm, 2, true)}</td>`,
      r => (state.specDimLow && r.low_conf ? "is-low-conf" : ""),
      renderSpecialistsTab);
  }

  // Event wiring for Serve & Block tab
  const renderSpecRaf = rafThrottle(renderSpecialistsTab);
  const renderSpecSearch = debounce(() => { resetRoleTblLimit("r-spec-tbl-body"); renderSpecialistsTab(); }, 150);
  document.getElementById("r-spec-mode-srv").addEventListener("click", () => {
    state.specMode = "srv";
    resetRoleTblLimit("r-spec-tbl-body");
    const sB = document.getElementById("r-spec-mode-srv"), bB = document.getElementById("r-spec-mode-blk");
    sB.classList.add("is-active"); sB.setAttribute("aria-pressed", "true");
    bB.classList.remove("is-active"); bB.setAttribute("aria-pressed", "false");
    renderSpecialistsTab();
    if (typeof syncUrlState === "function") syncUrlState({ push: false });
  });
  document.getElementById("r-spec-mode-blk").addEventListener("click", () => {
    state.specMode = "blk";
    resetRoleTblLimit("r-spec-tbl-body");
    const sB = document.getElementById("r-spec-mode-srv"), bB = document.getElementById("r-spec-mode-blk");
    bB.classList.add("is-active"); bB.setAttribute("aria-pressed", "true");
    sB.classList.remove("is-active"); sB.setAttribute("aria-pressed", "false");
    renderSpecialistsTab();
    if (typeof syncUrlState === "function") syncUrlState({ push: false });
  });
  document.getElementById("r-spec-m-slider").addEventListener("input", e => {
    const v = Number(e.target.value);
    if (state.specMode === "srv") state.specMSrv = v; else state.specMBlk = v;
    document.getElementById("r-spec-m-val").textContent = v;
    renderSpecRaf();
  });
  bindStateCheck("r-spec-show-unqual", "specUnqual", () => { resetRoleTblLimit("r-spec-tbl-body"); renderSpecialistsTab(); });
  bindStateCheck("r-spec-err-bars", "specErr", () => renderSpecialistsTab());
  bindStateCheck("r-spec-dim-low", "specDimLow", () => renderSpecialistsTab());
  bindStateCheck("r-spec-recent", "specRecent", () => { resetRoleTblLimit("r-spec-tbl-body"); renderSpecialistsTab(); });
  document.getElementById("r-spec-search").addEventListener("input", e => { state.specSearch = e.target.value; renderSpecSearch(); });

  function renderProfileRoleDossier(pl) {
    const el = document.getElementById("prof-role-dossier");
    if (!el || !hasPbp || !ROLES) { if (el) el.classList.add("hidden"); return; }
    const rm = ROLES.meta, sm = SPEC ? SPEC.meta : {};
    const findM = arr => arr.find(x => x.mmr_idx === pl.idx);
    const sp = findM(roleSpikers), st = findM(roleSetters), lb = findM(roleLiberos);
    const sv = findM(specServers), bk = findM(specBlockers);
    if (!sp && !st && !lb && !sv && !bk) { el.classList.add("hidden"); return; }
    el.classList.remove("hidden");

    const card = (lbl, roleKey, obj, effFn, seVal, subTxt, tab, pickFn) => obj
      ? { lbl, roleKey, val: `${fmt(effFn(obj), 2, true)} ±${fmt(seVal, 1)}`, sub: subTxt, tab, idx: obj.idx, pickFn }
      : { lbl, roleKey, val: "-", sub: "Below sample min", tab: null };
    const libSe = lb ? (rm.lib_sigma || 24) / Math.sqrt(Math.max(1, (lb.opp_n || lb.fc_n) + (rm.libero_opp_shrink || 550))) : 0;
    const cards = [
      card("Spiker A-Eff", "spiker", sp, o => (100 * o.sum_epa) / (o.att + 40), sp ? (rm.spk_sigma || 25) / Math.sqrt(sp.att + 40) : 0, sp ? `${sp.att} att · Hit ${fmtPct(sp.true_hit, 1)}` : "", "spiker", i => { state.rKSel = i; }),
      card("Setter S-Eff (Arch EB)", "setter", st, o => o.s_eff, st ? (st.s_arch_se ?? ((rm.set_sigma || 18) / Math.sqrt(st.act + 40))) : 0, st ? `${st.act} acts · Att% ${fmt(st.att_pct, 1)}%` : "", "setter", i => { state.rSSel = i; }),
      card("Libero L-Eff", "libero", lb, getLiberoEff, libSe, lb ? `${lb.fc_n} FC · InSys ${fmt(lb.in_sys, 1)}% · 2nd ${fmt(lb.sec_pct, 1)}%` : "", "libero", i => { state.rLSel = i; }),
      card("Serve SP-Eff", "srv", sv, o => (100 * o.sum_d) / (o.n + 40), sv ? (sm.srv_sigma || 25) / Math.sqrt(sv.n + 40) : 0, sv ? `${sv.n} srv · Disr ${fmt(sv.disr_rapm, 2, true)} · Ace ${fmt(sv.ace_pct, 1)}%` : "", "specialists", i => { state.specMode = "srv"; state.specSelSrv = i; }),
      ...(hasBlockers ? [card("Block Blk-Eff", "blk", bk, o => (100 * o.sum_d) / (o.n + BLK_EFF_SHRINK), bk ? (sm.blk_sigma || 30) / Math.sqrt(bk.n + BLK_EFF_SHRINK) : 0, bk ? `${bk.n} blk · Stuff ${fmt(bk.stuff_pct, 1)}%` : "", "specialists", i => { state.specMode = "blk"; state.specSelBlk = i; })] : [])
    ];
    el.classList.toggle("ledger-5", hasBlockers);
    el.classList.toggle("ledger-4", !hasBlockers);
    el.innerHTML = cards.map((c, ci) => `
      <div class="ledger-item ${c.tab ? "is-clickable" : ""}" data-doss="${ci}"${c.tab ? ' role="button" tabindex="0"' : ""}>
        <div class="muted">${esc(c.lbl)}</div>
        <div class="kpi-val tabnum">${esc(c.val)}</div>
        <div class="ledger-sub tabnum">${esc(c.sub)}</div>
        ${c.tab && typeof t14DossierSubHtml === "function" ? t14DossierSubHtml(c.roleKey, pl) : ""}
      </div>`).join("");
    el.querySelectorAll("[data-doss]").forEach(node => {
      const c = cards[Number(node.dataset.doss)];
      if (c && c.tab) {
        const act = () => { c.pickFn(c.idx); switchTab(c.tab); };
        node.addEventListener("click", act);
        bindKeyActivate(node, act);
      }
    });
  }

  function renderMatchGradeSheetHtml(matchIdx) {
    const rows = MATCH_GRADES[String(matchIdx)];
    if (!rows || !rows.length) return "";
    return `
      <div class="tbl-wrap" style="margin-top:8px;max-height:240px;">
        <table class="tabnum">
          <thead><tr><th class="left">Player</th><th class="left">Side</th><th>R</th><th title="Role-centered Expected Points Added in this match (actual rally points)">EPA (pts)</th><th>A-Eff</th><th>S-Eff</th><th title="Per-touch pass quality delta (pts/100 touches)">L-Eff</th><th title="Total blocking EPA added in this match (block count)">Blk</th></tr></thead>
          <tbody>${rows.map(r => `
            <tr class="${r[1] >= 0 ? "clickable" : ""}" data-gmidx="${r[1]}"${r[1] >= 0 ? ' tabindex="0"' : ""}>
              <td class="left"><b${isBlacklistedRow(r[1]) ? ' class="bl-name"' : ""}>${esc(safeName(r[0], ""))}</b>${blacklistTagHtml(r[1])}</td>
              <td class="left muted">${r[2] === 0 ? "A" : "B"}</td>
              <td class="right">${r[3]}</td>
              <td class="right ${valCls(r[4])}"><b>${fmt(r[4], 2, true)}</b></td>
              <td class="right ${valCls(r[5])}">${r[5] !== null ? `${fmt(r[5], 1, true)} <span class="muted">(${r[6]})</span>` : "-"}</td>
              <td class="right ${valCls(r[7])}">${r[7] !== null ? `${fmt(r[7], 1, true)} <span class="muted">(${r[8]})</span>` : "-"}</td>
              <td class="right ${valCls(r[9])}">${r[9] !== null ? `${fmt(r[9], 1, true)} <span class="muted">(${r[10]})</span>` : "-"}</td>
              <td class="right ${valCls(r[11])}">${(r[11] !== null && r[11] !== undefined && (r[12] > 0 || (r[21] && r[21].bl && ((r[21].bl[4] || 0) > 0 || (r[21].bl[6] || 0) > 0)))) ? `${fmt(r[11], 2, true)} <span class="muted">(${r[12] || 0})</span>` : "-"}</td>
            </tr>`).join("")}
          </tbody>
        </table>
      </div>`;
  }

  function wireMatchGradeClicks(container) {
    container.querySelectorAll("tr[data-gmidx]").forEach(tr => {
      const idx = Number(tr.dataset.gmidx);
      if (idx >= 0) {
        const act = () => openPlayerProfile(idx);
        tr.addEventListener("click", act);
        bindKeyActivate(tr, act);
      }
    });
  }

  function renderCompareRoles(pA, pB) {
    const panel = document.getElementById("cmp-role-panel");
    const box = document.getElementById("cmp-role-bars");
    if (!panel || !box || !hasPbp || !ROLES) { if (panel) panel.classList.add("hidden"); return; }
    const rm = ROLES.meta, sm = SPEC ? SPEC.meta : {};
    const byNameId = (arr, p) => arr.find(x => (x.name + "::" + x.id) === (p.name + "::" + p.id));
    const specs = [
      { lbl: "Spiker A-Eff", lo: -15, hi: 15, get: p => { const r = byNameId(roleSpikers, p); return r ? { v: (100 * r.sum_epa) / (r.att + 40), se: (rm.spk_sigma || 25) / Math.sqrt(r.att + 40), n: r.att + " att" } : null; } },
      { lbl: "Spiker A-RAPM", lo: -15, hi: 15, get: p => { const r = byNameId(roleSpikers, p); return r && r.a_arch !== null ? { v: r.a_arch, se: r.a_arch_se || 0, n: r.att + " att" } : null; } },
      { lbl: "Setter S-Eff (Arch EB)", lo: -12, hi: 12, get: p => { const r = byNameId(roleSetters, p); return r && r.s_eff !== null ? { v: r.s_eff, se: r.s_arch_se || 0, n: r.act + " act" } : null; } },
      { lbl: "Libero L-Eff", lo: -12, hi: 12, get: p => { const r = byNameId(roleLiberos, p); return r ? { v: getLiberoEff(r), se: (rm.lib_sigma || 24) / Math.sqrt(Math.max(1, (r.opp_n || r.fc_n) + (rm.libero_opp_shrink || 550))), n: r.fc_n + " FC" } : null; } },
      { lbl: "Libero 2nd-Eff", lo: -12, hi: 12, get: p => { const r = byNameId(roleLiberos, p); return r && r.sec_eff !== null ? { v: r.sec_eff, se: (rm.lib2_sigma || 16) / Math.sqrt(r.sec_n + 25), n: r.sec_n + " 2nd" } : null; } },
      { lbl: "Serve SP-Eff", lo: -12, hi: 12, get: p => { const r = byNameId(specServers, p); return r ? { v: (100 * r.sum_d) / (r.n + 40), se: (sm.srv_sigma || 20) / Math.sqrt(r.n + 40), n: r.n + " srv" } : null; } },
      { lbl: "Block Blk-Eff", lo: -20, hi: 20, get: p => { const r = byNameId(specBlockers, p); return r ? { v: (100 * r.sum_d) / (r.n + BLK_EFF_SHRINK), se: (sm.blk_sigma || 30) / Math.sqrt(r.n + BLK_EFF_SHRINK), n: r.n + " blk" } : null; } }
    ];
    const items = specs.map(s => ({ ...s, a: s.get(pA), b: s.get(pB) })).filter(x => x.a || x.b);
    if (!items.length) { panel.classList.add("hidden"); return; }
    panel.classList.remove("hidden");
    const pct = (v, lo, hi) => Math.max(0, Math.min(100, (100 * (v - lo)) / (hi - lo)));
    box.innerHTML = items.map(it => {
      const band = (o, col) => {
        if (!o) return `<span class="muted">-</span>`;
        const l = pct(o.v - o.se, it.lo, it.hi), r = pct(o.v + o.se, it.lo, it.hi), c = pct(o.v, it.lo, it.hi);
        return `<div style="position:relative;height:14px;background:var(--surface-subtle);border-radius:4px;">
          <div style="position:absolute;left:50%;top:0;bottom:0;width:1px;background:var(--line);"></div>
          <div style="position:absolute;left:${l}%;width:${Math.max(2, r - l)}%;top:4px;height:6px;background:${col};opacity:0.45;border-radius:3px;"></div>
          <div style="position:absolute;left:calc(${c}% - 3px);top:2px;width:6px;height:10px;background:${col};border-radius:2px;"></div>
        </div>`;
      };
      return `<div>
        <div class="between tabnum" style="margin-bottom:4px;">
          <b>${esc(it.lbl)}</b>
          <span>
            <span style="color:var(--chart-1);">${it.a ? `${fmt(it.a.v, 2, true)} ±${fmt(it.a.se, 1)} (${it.a.n})` : "-"}</span>
            <span class="muted"> vs </span>
            <span style="color:var(--chart-2);">${it.b ? `${fmt(it.b.v, 2, true)} ±${fmt(it.b.se, 1)} (${it.b.n})` : "-"}</span>
          </span>
        </div>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px;">
          ${band(it.a, "var(--chart-1)")}
          ${band(it.b, "var(--chart-2)")}
        </div>
      </div>`;
    }).join("");
  }
