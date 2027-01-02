  // PLAYER CARD 6-AXIS HEXAGON RADAR MODULE

  const PC_RAD_WINS = [["7d", "7d"], ["14d", "14d"], ["30d", "1m"], ["all", "all"]];
  const PC_HEX_LABELS = ["spiking", "setting", "blocking", "serving", "digging", "receiving"];
  const PC_HEX_COLORS = [
    "var(--role-spiker)",
    "var(--role-setter)",
    "var(--role-blocker)",
    "var(--role-server)",
    "var(--role-libero-ink)",
    "var(--role-libero-ink)"
  ];
  const PC_RAD_W = 372, PC_RAD_H = 252, PC_RAD_CX = 186, PC_RAD_CY = 126, PC_RAD_R = 75;
  const PC_RAD_FLOOR = 12;
  const PC_PCT_MIN_N = [20, 35, 10, 20, 20, 20];
  const PC_SRV_EFF_SHRINK = 40;
  const _libSrEffRef = sortedNums(roleLiberos.filter(r => r.qualified && r.sr_eff !== null).map(r => r.sr_eff));
  const _libDigEffRef = sortedNums(roleLiberos.filter(r => r.qualified && r.dig_eff !== null).map(r => r.dig_eff));
  const _srvSpEffRef = sortedNums(ROLE_STORE.srv.sorted.map(r => (100 * r.sum_d) / (r.n + PC_SRV_EFF_SHRINK)));
  const PC_PCT_REFS = [ROLE_STORE.spiker.vals, ROLE_STORE.setter.vals, ROLE_STORE.blk.vals, _srvSpEffRef, _libDigEffRef, _libSrEffRef];
  const PC_PCT_NORM = [SIMPLE_NORM.spiker, SIMPLE_NORM.setter, SIMPLE_NORM.blk, SIMPLE_NORM.srv_sp, SIMPLE_NORM.dig, SIMPLE_NORM.sr];
  let _pcRadPid = -2;
  let _pcRadWin = "auto";
  let _pcRadMode = "team";

  function pcSoftScale(rawVals) {
    const pres = rawVals.filter(v => v !== null && v !== undefined && Number.isFinite(v));
    if (!pres.length) return rawVals.map(() => null);
    const mn = Math.min(...pres), mx = Math.max(...pres), sp = mx - mn;
    if (sp < 1e-6) return rawVals.map(v => (v !== null && v !== undefined && Number.isFinite(v)) ? 50 : null);
    const hs = Math.min(30, Math.max(10, sp * 0.6));
    const lo = 50 - hs, hi = 50 + hs;
    return rawVals.map(v => (v !== null && v !== undefined && Number.isFinite(v)) ? Math.round(lo + ((v - mn) / sp) * (hi - lo)) : null);
  }

  function pcResolveRadWin(rad) {
    if (!rad) return "all";
    if (_pcRadWin !== "auto") return _pcRadWin;
    for (const w of ["14d", "30d", "all"]) if (rad[w] && rad[w][0] >= 3) return w;
    for (const w of ["7d", "14d", "30d", "all"]) if (rad[w] && rad[w][0] >= 1) return w;
    return "all";
  }

  const PC_HEX_META = [
    ["Spiker Eff", "True Hit %", "Swings"],
    ["Setter Eff", "Attackable %", "Sets"],
    ["Block Eff", "Stuff %", "Blocks"],
    ["Serve Eff", "Disrupt %", "Serves"],
    ["Dig Eff", "Pass-to-atk", "Digs"],
    ["Receive Eff", "Pass-to-atk", "Receives"],
  ];

  function pcHexTipRows(ai, st, allSt) {
    const dash = "\u2014";
    const meta = PC_HEX_META[ai] || ["Eff", "Rate", "Plays"];
    const nSt = PC_PCT_NORM[ai];
    if (!st) return [[meta[0], "No data"]];
    const rows = [];
    if (ai !== 3 && st[4] !== null && st[4] !== undefined) {
      rows.push(["Team share", `${st[4]}%`]);
    }
    rows.push(["vs Team", st[1] !== null && st[1] !== undefined ? fmtNormDelta(st[1], nSt) : dash]);
    if (allSt && allSt[0] !== null && allSt[0] !== undefined && st[0] !== null && st[0] !== undefined) {
      rows.push(["vs all", fmtNormDelta(st[0] - allSt[0], nSt)]);
    }
    rows.push([meta[1], st[2] !== null && st[2] !== undefined ? `${fmt(st[2], 1)}%` : dash]);
    rows.push([meta[2], st[3] !== null && st[3] !== undefined ? Number(st[3]).toLocaleString() : dash]);
    return rows;
  }

  function pcPctWinAxes(entry, allEntry, careerAxes) {
    const dash = "\u2014";
    return PC_HEX_LABELS.map((lbl, i) => {
      const meta = PC_HEX_META[i];
      const minN = PC_PCT_MIN_N[i];
      const st = entry ? entry[3][i] : null;
      const ref = PC_PCT_REFS[i];
      if (!st || st[0] === null || st[0] === undefined || !ref || !ref.length) {
        return { lbl, pct: null, has: false, rows: [[meta[0], "No data"]] };
      }
      const n = Number(st[3] || 0);
      if (n < minN) {
        return { lbl, pct: null, has: false, rows: [[meta[2], `${n.toLocaleString()} (min ${minN})`]] };
      }
      const pct = sPct(st[0], ref);
      const allSt = allEntry ? allEntry[3][i] : null;
      const cAx = careerAxes && careerAxes[i] && careerAxes[i].has ? careerAxes[i] : null;
      const allPct = cAx
        ? cAx.pct
        : ((allSt && allSt[0] !== null && allSt[0] !== undefined && Number(allSt[3] || 0) >= minN) ? sPct(allSt[0], ref) : null);
      const rows = [[meta[0], fmtNorm(st[0], PC_PCT_NORM[i])]];
      if (allPct !== null) {
        const dp = Math.round(pct - allPct);
        const effDiff = (allSt && allSt[0] !== null && allSt[0] !== undefined && Number(allSt[3] || 0) >= minN)
          ? ` (${fmtNormDelta(st[0] - allSt[0], PC_PCT_NORM[i])})`
          : "";
        rows.push(["vs all", `${dp >= 0 ? "+" : ""}${dp} pct${effDiff}`]);
      }
      rows.push([meta[1], st[2] !== null && st[2] !== undefined ? `${fmt(st[2], 1)}%` : dash]);
      rows.push([meta[2], n.toLocaleString()]);
      return { lbl, pct, has: true, rows };
    });
  }

  function pcRoleRecs(pl, pbp) {
    const key = pbp ? pKey(pbp.name, pbp.id) : (pl ? pKey(pl.name, pl.id) : "");
    const mIdx = pl ? pl.idx : -1;
    const getR = k => (key && ROLE_STORE[k].byKey.get(key)) || (mIdx >= 0 ? ROLE_STORE[k].byMmr.get(mIdx) : null);
    return { key, sp: getR("spiker"), st: getR("setter"), bk: getR("blk"), sr: getR("srv"), lb: getR("libero") };
  }

  function pcPctHexModel(recs) {
    const { key, sp, st, bk, sr, lb } = recs;
    const rkTxt = (roleK, rec) => {
      if (!rec) return null;
      const rk = ROLE_STORE[roleK].rankByKey.get(key);
      return (rec.qualified && rk) ? `#${rk} of ${ROLE_STORE[roleK].sorted.length}` : "Small sample";
    };
    const mk = (i, pct, rows) => ({ lbl: PC_HEX_LABELS[i], color: PC_HEX_COLORS[i], pct, has: pct !== null, rows });
    const smallRow = (i, n) => [[PC_HEX_META[i][2], `${Number(n).toLocaleString()} (min ${PC_PCT_MIN_N[i]})`]];
    const okSp = !!(sp && sp.att >= PC_PCT_MIN_N[0]);
    const okSt = !!(st && st.act >= PC_PCT_MIN_N[1]);
    const okBk = !!(bk && bk.n >= PC_PCT_MIN_N[2]);
    const okSr = !!(sr && sr.n >= PC_PCT_MIN_N[3]);
    const okDig = !!(lb && lb.dig_n >= PC_PCT_MIN_N[4] && lb.dig_eff !== null);
    const okRcv = !!(lb && lb.sr_n >= PC_PCT_MIN_N[5] && lb.sr_eff !== null);
    return [
      mk(0, okSp ? sPct(ROLE_CFG.spiker.eff(sp), ROLE_STORE.spiker.vals) : null,
        okSp ? [["Spiker Eff", fmtNorm(ROLE_CFG.spiker.eff(sp), SIMPLE_NORM.spiker)], ["True Hit %", fmtPct(sp.true_hit, 1)], ["Rank", rkTxt("spiker", sp)]]
          : (sp && sp.att > 0 ? smallRow(0, sp.att) : [["Spiker", "No data"]])),
      mk(1, okSt ? sPct(ROLE_CFG.setter.eff(st), ROLE_STORE.setter.vals) : null,
        okSt ? [["Setter Eff", fmtNorm(ROLE_CFG.setter.eff(st), SIMPLE_NORM.setter)], ["Attackable %", `${fmt(st.att_pct, 1)}%`], ["Rank", rkTxt("setter", st)]]
          : (st && st.act > 0 ? smallRow(1, st.act) : [["Setter", "No data"]])),
      mk(2, okBk ? sPct(ROLE_CFG.blk.eff(bk), ROLE_STORE.blk.vals) : null,
        okBk ? [["Block Eff", fmtNorm(ROLE_CFG.blk.eff(bk), SIMPLE_NORM.blk)], ["Stuff %", `${fmt(bk.stuff_pct, 1)}%`], ["Rank", rkTxt("blk", bk)]]
          : (bk && bk.n > 0 ? smallRow(2, bk.n) : [["Blocker", "No data"]])),
      mk(3, okSr ? sPct(ROLE_CFG.srv.eff(sr), ROLE_STORE.srv.vals) : null,
        okSr ? [["Serve Eff", fmtNorm(ROLE_CFG.srv.eff(sr), SIMPLE_NORM.srv)], ["Disrupt %", sr.disrupt_pct !== null ? `${fmt(sr.disrupt_pct, 1)}%` : "\u2014"], ["Rank", rkTxt("srv", sr)]]
          : (sr && sr.n > 0 ? smallRow(3, sr.n) : [["Server", "No data"]])),
      mk(4, okDig ? sPct(lb.dig_eff, _libDigEffRef) : null,
        okDig ? [["Dig Eff", fmtNorm(lb.dig_eff, SIMPLE_NORM.dig)], ["Pass-to-atk", `${fmt(lb.in_sys, 1)}%`], ["Digs", lb.dig_n.toLocaleString()]]
          : (lb && lb.dig_n > 0 ? smallRow(4, lb.dig_n) : [["Digs", "No data"]])),
      mk(5, okRcv ? sPct(lb.sr_eff, _libSrEffRef) : null,
        okRcv ? [["Receive Eff", fmtNorm(lb.sr_eff, SIMPLE_NORM.sr)], ["Pass-to-atk", `${fmt(lb.in_sys, 1)}%`], ["Receives", lb.sr_n.toLocaleString()]]
          : (lb && lb.sr_n > 0 ? smallRow(5, lb.sr_n) : [["Receives", "No data"]]))
    ];
  }

  function pcRadarModel(pl, pbp) {
    const rad = pl && pl._rad ? pl._rad : null;
    const recs = pcRoleRecs(pl, pbp);
    const { sp, st, bk, sr, lb } = recs;
    const hasPct = !!(sp || st || bk || sr || lb || rad);
    const mode = (_pcRadMode === "pct" && hasPct) ? "pct" : "team";

    if (mode === "pct") {
      if (rad) {
        const win = pcResolveRadWin(rad);
        const allEntry = rad.all || null;
        const careerAxes = (sp || st || bk || sr || lb) ? pcPctHexModel(recs) : pcPctWinAxes(allEntry, null, null);
        if (win === "all") {
          return { mode: "pct", hasPct, hasWins: true, win: "all", rad, g: allEntry ? allEntry[0] : 0, empty: false, ghost: null, axes: careerAxes };
        }
        const entry = rad[win] || null;
        const ghost = careerAxes.map(a => a.has ? a.pct : null);
        return {
          mode: "pct", hasPct, hasWins: true, win, rad, g: entry ? entry[0] : 0, empty: !entry, ghost,
          axes: entry ? pcPctWinAxes(entry, allEntry, careerAxes) : PC_HEX_LABELS.map(lbl => ({ lbl, pct: null, has: false, rows: [] }))
        };
      }
      return { mode: "pct", hasPct, hasWins: false, win: "all", rad: null, g: 0, empty: false, ghost: null, axes: pcPctHexModel(recs) };
    }
    if (rad) {
      const win = pcResolveRadWin(rad);
      const entry = rad[win] || null;
      const allEntry = (win !== "all" && rad.all) ? rad.all : null;
      return {
        mode: "team", hasPct, hasWins: true, win, rad, g: entry ? entry[0] : 0, empty: !entry,
        ghost: allEntry ? allEntry[1] : null,
        axes: PC_HEX_LABELS.map((lbl, i) => {
          const stObj = entry ? entry[3][i] : null;
          return {
            lbl,
            pct: entry ? entry[1][i] : null,
            eff: stObj ? stObj[0] : null,
            has: !!(entry && entry[1][i] !== null),
            rows: entry ? pcHexTipRows(i, stObj, allEntry ? allEntry[3][i] : null) : []
          };
        })
      };
    }
    if (hasPct) {
      const scaleEff = (v, sc) => (v !== null && v !== undefined && Number.isFinite(v)) ? Math.round(50 + 44 * Math.tanh(v / sc)) : null;
      const effs = [sp ? ROLE_CFG.spiker.eff(sp) : null, st ? ROLE_CFG.setter.eff(st) : null, bk ? ROLE_CFG.blk.eff(bk) : null, sr ? ROLE_CFG.srv.eff(sr) : null, (lb && lb.dig_n > 0) ? lb.dig_eff : null, (lb && lb.sr_n > 0) ? lb.sr_eff : null];
      const sc = effs.map((v, i) => scaleEff(v, [6.5, 2.8, 4.5, 5.5, 3.3, 3.1][i]));
      const rowsList = [
        sp ? [["True Hit %", fmtPct(sp.true_hit, 1)], ["Swings", sp.att.toLocaleString()]] : [["Spiker Eff", "No data"]],
        st ? [["Attackable %", `${fmt(st.att_pct, 1)}%`], ["Sets", st.act.toLocaleString()]] : [["Setter Eff", "No data"]],
        bk ? [["Stuff %", `${fmt(bk.stuff_pct, 1)}%`], ["Blocks", bk.n.toLocaleString()]] : [["Block Eff", "No data"]],
        sr ? [["Disrupt %", sr.disrupt_pct !== null ? `${fmt(sr.disrupt_pct, 1)}%` : "\u2014"], ["Serves", sr.n.toLocaleString()]] : [["Serve Eff", "No data"]],
        (lb && lb.dig_n > 0) ? [["Pass-to-atk", `${fmt(lb.in_sys, 1)}%`], ["Digs", lb.dig_n.toLocaleString()]] : [["Dig Eff", "No data"]],
        (lb && lb.sr_n > 0) ? [["Pass-to-atk", `${fmt(lb.in_sys, 1)}%`], ["Receives", lb.sr_n.toLocaleString()]] : [["Receive Eff", "No data"]]
      ];
      return {
        mode: "team", hasPct, hasWins: false, win: "all", rad: null, g: pbp ? (pbp.pbp_s || 0) : 0, empty: false, ghost: null,
        axes: PC_HEX_LABELS.map((lbl, i) => ({ lbl, pct: sc[i], eff: effs[i], has: sc[i] !== null, rows: rowsList[i] }))
      };
    }
    if (pl) {
      const sc = pcSoftScale([sPct(pl.bt_mmr, sMmrVals), pl.win_pct, sPct(pl.peak_elo, sMmrVals), Math.min(99, Math.max(10, pl.longest_win * 10))]);
      return {
        mode: "team", hasPct: false, hasWins: false, win: "all", rad: null, g: pl.gp, empty: false, ghost: null,
        axes: [
          { lbl: "rating", color: "var(--accent)", pct: sc[0], has: true, rows: [["Skill rating", Math.round(pl.bt_mmr).toLocaleString()], ["Rank", pl.rank ? `#${pl.rank}` : "Blacklisted"]] },
          { lbl: "win rate", color: "var(--role-libero-ink)", pct: sc[1], has: true, rows: [["Win %", `${pl.win_pct.toFixed(1)}%`], ["Record", `${pl.w}W - ${pl.l}L`]] },
          { lbl: "peak elo", color: "var(--rad-gold)", pct: sc[2], has: true, rows: [["Peak Elo", Math.round(pl.peak_elo).toLocaleString()]] },
          { lbl: "streak", color: "var(--role-spiker)", pct: sc[3], has: true, rows: [["Best win streak", String(pl.longest_win)]] }
        ]
      };
    }
    return { mode: "team", hasPct: false, hasWins: false, win: "all", rad: null, g: 0, empty: true, ghost: null, axes: PC_HEX_LABELS.map(lbl => ({ lbl, pct: null, has: false, rows: [] })) };
  }

  function pcRadarHeaderHtml(title, model) {
    const isPct = model.mode === "pct";
    const activeCls = isPct ? " is-blue" : " is-gold";
    let ctrls = "";
    if (model.hasWins) {
      const winsHtml = PC_RAD_WINS.map(([k, lbl]) => {
        const on = k === model.win;
        const gN = model.rad[k] ? model.rad[k][0] : 0;
        return `<button type="button" class="pc-rad-btn${on ? activeCls : ""}${gN === 0 ? " is-empty" : ""}" aria-pressed="${on}" data-rad-win="${k}">${lbl}</button>`;
      }).join("");
      ctrls += `<div class="pc-rad-pills" role="group" aria-label="Time window">${winsHtml}</div>`;
    } else if (isPct) {
      ctrls += `<span class="pc-rad-tag">career</span>`;
    }
    if (model.hasPct) {
      ctrls += `<div class="pc-rad-pills" role="group" aria-label="Radar mode">
        <button type="button" class="pc-rad-btn${!isPct ? " is-gold" : ""}" aria-pressed="${!isPct}" data-rad-mode="team">team</button>
        <button type="button" class="pc-rad-btn${isPct ? " is-blue" : ""}" aria-pressed="${isPct}" data-rad-mode="pct">pct</button>
      </div>`;
    }
    return `<div class="pc-rad-hdr"><h3>${esc(title)}</h3>${ctrls ? `<div class="pc-rad-ctrls">${ctrls}</div>` : ""}</div>`;
  }

  function pcRadarBoxInnerHtml(model) {
    const W = PC_RAD_W, H = PC_RAD_H, cx = PC_RAD_CX, cy = PC_RAD_CY, R = PC_RAD_R, axes = model.axes, n = axes.length;
    const isPct = model.mode === "pct";
    const strokeClr = isPct ? "var(--accent)" : "var(--rad-gold)";
    const fillClr = isPct ? "var(--accent)" : "var(--rad-gold-fill)";
    const pt = (i, frac) => {
      const a = -Math.PI / 2 + (2 * Math.PI * i) / n;
      return [cx + R * frac * Math.cos(a), cy + R * frac * Math.sin(a)];
    };
    const ringPts = f => axes.map((_, i) => pt(i, f));
    const plate = [
      `<path d="${roundedPolyPath(ringPts(1.0), 10)}" fill="var(--rad-band-1)" stroke="var(--line)" stroke-width="2"/>`,
      `<path d="${roundedPolyPath(ringPts(0.66), 7)}" fill="var(--rad-band-2)" fill-opacity="0.62"/>`,
      `<path d="${roundedPolyPath(ringPts(0.33), 4)}" fill="var(--rad-band-1)" fill-opacity="0.72"/>`
    ].join("");
    const spokes = axes.map((_, i) => {
      const [x, y] = pt(i, 1);
      return `<line x1="${cx}" y1="${cy}" x2="${x.toFixed(1)}" y2="${y.toFixed(1)}" stroke="var(--line)" stroke-width="1.25" stroke-opacity="0.75"/>`;
    }).join("");
    const avgRing = `<path d="${roundedPolyPath(ringPts(0.5), 5)}" fill="none" stroke="var(--ink-muted)" stroke-width="1.35" stroke-dasharray="4 3" stroke-opacity="0.48"/>`;

    let bodySvg = "";
    if (model.empty) {
      const labels = axes.map((ax, i) => {
        const a = -Math.PI / 2 + (2 * Math.PI * i) / n, cos = Math.cos(a), sin = Math.sin(a);
        const anchor = Math.abs(cos) < 0.2 ? "middle" : (cos > 0 ? "start" : "end");
        const lx = cx + (R + 16) * cos;
        const ly = cy + (R + 16) * sin + (sin > 0.6 ? 10 : sin < -0.6 ? -3 : 4);
        return `<text x="${lx.toFixed(1)}" y="${ly.toFixed(1)}" text-anchor="${anchor}" fill="var(--ink-muted)" font-family="Fredoka,sans-serif" font-size="12" font-weight="700">${esc(ax.lbl)}</text>`;
      }).join("");
      const winLbl = (PC_RAD_WINS.find(x => x[0] === model.win) || ["", model.win])[1];
      bodySvg = `${labels}<text x="${cx}" y="${cy + 4}" text-anchor="middle" fill="var(--ink-muted)" font-family="Fredoka,sans-serif" font-size="12" font-weight="700">no matches in ${esc(winLbl)}</text>`;
    } else {
      const floorPct = PC_RAD_FLOOR;
      const fracs = axes.map(ax => Math.max(floorPct, ax.has ? ax.pct : floorPct) / 100);
      const polyPts = fracs.map((f, i) => pt(i, f).map(v => v.toFixed(1)).join(",")).join(" ");
      let ghostSvg = "";
      if (Array.isArray(model.ghost) && model.ghost.length === n && model.ghost.some(v => v !== null && v !== undefined)) {
        const gPts = model.ghost.map((v, i) => pt(i, Math.max(floorPct, (v !== null && v !== undefined) ? v : floorPct) / 100).map(x => x.toFixed(1)).join(",")).join(" ");
        ghostSvg = `<polygon points="${gPts}" fill="none" stroke="${strokeClr}" stroke-width="1.8" stroke-dasharray="4 3" stroke-opacity="0.46" stroke-linejoin="round" pointer-events="none"/>`;
      }
      const verts = axes.map((ax, i) => {
        const [x, y] = pt(i, fracs[i]);
        const a = -Math.PI / 2 + (2 * Math.PI * i) / n, cos = Math.cos(a), sin = Math.sin(a);
        const anchor = Math.abs(cos) < 0.2 ? "middle" : (cos > 0 ? "start" : "end");
        const lx = cx + (R + 16) * cos;
        const ly = cy + (R + 16) * sin + (sin > 0.6 ? 10 : sin < -0.6 ? -3 : 4);
        const axCol = ax.color || PC_HEX_COLORS[i] || strokeClr;
        const dot = ax.has
          ? `<circle class="pc-vtx-dot" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="5" fill="${axCol}" stroke="var(--surface)" stroke-width="2"/>`
          : `<circle class="pc-vtx-dot" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="3.6" fill="var(--rad-band-1)" stroke="var(--ink-muted)" stroke-width="1.5" stroke-dasharray="2 1.5"/>`;
        const pipSpan = `<tspan fill="${ax.has ? axCol : "var(--ink-muted)"}"${ax.has ? "" : ' fill-opacity="0.45"'} font-size="8.5" dy="-1">\u25CF</tspan><tspan dy="1"> ${esc(ax.lbl)}</tspan>`;
        const numSpan = (isPct && ax.has) ? ` <tspan fill="${axCol}" font-weight="700">${esc(sOrd(ax.pct))}</tspan>` : "";
        return `<g class="pc-vtx" data-vi="${i}" tabindex="0" role="button" aria-label="${esc(ax.lbl)}${ax.has ? `: ${isPct ? sOrd(ax.pct) : `${ax.pct}%`}` : ""}">
          <circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="15" fill="transparent"/>
          ${dot}
          <text class="pc-vtx-lbl" x="${lx.toFixed(1)}" y="${ly.toFixed(1)}" text-anchor="${anchor}" fill="${ax.has ? "var(--ink)" : "var(--ink-muted)"}" font-family="Fredoka,sans-serif" font-size="12" font-weight="700">${pipSpan}${numSpan}</text>
        </g>`;
      }).join("");
      bodySvg = `${ghostSvg}<polygon points="${polyPts}" fill="${fillClr}" fill-opacity="${isPct ? "0.24" : "0.34"}" stroke="${strokeClr}" stroke-width="3" stroke-linejoin="round"/>${verts}`;
    }

    return `<div class="pc-radar-stage"><svg viewBox="0 0 ${W} ${H}" class="pc-radar-svg" role="img" aria-label="Player hexagon radar">${plate}${spokes}${avgRing}${bodySvg}</svg><div class="pc-radar-tip hidden"></div></div>`;
  }

  function pcRadarSectionHtml(title, pl, pbp) {
    const pid = pl ? pl.idx : -1;
    if (pid !== _pcRadPid) { _pcRadPid = pid; _pcRadWin = "auto"; _pcRadMode = "team"; }
    const model = pcRadarModel(pl, pbp);
    return `<div class="pc-rad-wrap" data-pc-rad="${esc(title)}">${pcRadarHeaderHtml(title, model)}<div class="pc-radar-box">${pcRadarBoxInnerHtml(model)}</div></div>`;
  }

  function bindPcRadars(root, pl, pbp) {
    root.querySelectorAll("[data-pc-rad]").forEach(wrap => {
      const title = wrap.dataset.pcRad || "overview";
      const mount = () => {
        const model = pcRadarModel(pl, pbp);
        const isPct = model.mode === "pct";
        const accent = isPct ? "var(--accent)" : "var(--rad-gold)";
        wrap.innerHTML = `${pcRadarHeaderHtml(title, model)}<div class="pc-radar-box">${pcRadarBoxInnerHtml(model)}</div>`;
        wrap.querySelectorAll("[data-rad-win]").forEach(btn => {
          btn.addEventListener("click", () => { _pcRadWin = btn.dataset.radWin; mount(); });
        });
        wrap.querySelectorAll("[data-rad-mode]").forEach(btn => {
          btn.addEventListener("click", () => { _pcRadMode = btn.dataset.radMode; mount(); });
        });
        if (model.empty) return;
        const box = wrap.querySelector(".pc-radar-box");
        const stage = wrap.querySelector(".pc-radar-stage");
        const tip = wrap.querySelector(".pc-radar-tip");
        if (!stage || !tip) return;
        const W = PC_RAD_W, H = PC_RAD_H, cx = PC_RAD_CX, cy = PC_RAD_CY, R = PC_RAD_R, n = model.axes.length;
        const floorPct = PC_RAD_FLOOR;
        let pinnedIdx = -1;

        const showTip = i => {
          const ax = model.axes[i];
          if (!ax) return;
          const frac = Math.max(floorPct, ax.has ? ax.pct : floorPct) / 100;
          const a = -Math.PI / 2 + (2 * Math.PI * i) / n;
          const vx = cx + R * frac * Math.cos(a), vy = cy + R * frac * Math.sin(a);
          tip.style.left = `${Math.max(24, Math.min(76, (vx / W) * 100)).toFixed(1)}%`;
          tip.style.top = `${Math.max(16, Math.min(86, (vy / H) * 100 - 4)).toFixed(1)}%`;
          tip.style.transform = vy < 76 ? "translate(-50%, 16px)" : "translate(-50%, -100%)";
          const nSt = PC_PCT_NORM[i];
          const valTxt = ax.has
            ? (isPct ? sOrd(ax.pct) : (ax.eff !== null && ax.eff !== undefined ? (nSt ? fmtNorm(ax.eff, nSt) : fmt(ax.eff, 1, true)) : `${ax.pct}%`))
            : "\u2014";
          const axCol = ax.has ? (ax.color || PC_HEX_COLORS[i] || accent) : "var(--ink-muted)";
          tip.innerHTML = `<div class="pc-rtip-top"><span>${esc(ax.lbl)}</span><span class="tabnum" style="color:${axCol};">${esc(valTxt)}</span></div>${ax.rows.map(([k, v]) => `<div class="pc-rtip-row"><span>${esc(k)}</span><span class="tabnum">${esc(v)}</span></div>`).join("")}`;
          tip.classList.remove("hidden");
          stage.querySelectorAll(".pc-vtx").forEach((g, gi) => {
            const dot = g.querySelector(".pc-vtx-dot"), lbl = g.querySelector(".pc-vtx-lbl");
            const gAx = model.axes[gi];
            const gCol = gAx.color || PC_HEX_COLORS[gi] || accent;
            if (dot) dot.setAttribute("r", gi === i ? "6.6" : (gAx.has ? "5" : "3.6"));
            if (lbl) lbl.setAttribute("fill", gi === i ? (gAx.has ? gCol : accent) : (gAx.has ? "var(--ink)" : "var(--ink-muted)"));
          });
        };
        const hideTip = () => {
          pinnedIdx = -1;
          tip.classList.add("hidden");
          stage.querySelectorAll(".pc-vtx").forEach((g, gi) => {
            const dot = g.querySelector(".pc-vtx-dot"), lbl = g.querySelector(".pc-vtx-lbl");
            if (dot) dot.setAttribute("r", model.axes[gi].has ? "5" : "3.6");
            if (lbl) lbl.setAttribute("fill", model.axes[gi].has ? "var(--ink)" : "var(--ink-muted)");
          });
        };
        stage.querySelectorAll(".pc-vtx").forEach(g => {
          const i = Number(g.dataset.vi);
          g.addEventListener("mouseenter", () => showTip(i));
          g.addEventListener("focus", () => showTip(i));
          g.addEventListener("click", e => {
            e.stopPropagation();
            if (pinnedIdx === i) hideTip();
            else { pinnedIdx = i; showTip(i); }
          });
        });
        stage.addEventListener("mouseleave", () => { if (pinnedIdx < 0) hideTip(); });
        if (box) box.addEventListener("click", () => { if (pinnedIdx >= 0) hideTip(); });
      };
      mount();
    });
  }
