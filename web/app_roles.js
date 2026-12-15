  // ROLE METRICS (SPIKER, SETTER, LIBERO)
  const ROLES = SITE_DATA.roles || null;
  const roleSpikers = ROLES ? ROLES.spikers.map((r, i) => ({
    idx: i, name: safeName(r[0], r[1]), id: r[1], mmr_idx: r[2], is_primary: r[3] === 1, qualified: r[4] === 1,
    rallies: r[5], att: r[6], spk: r[7], tip: r[8], sum_epa: r[9], a_eff_raw: r[10],
    a_eff: (100 * r[9]) / (r[6] + 40), a_vpm: r[11], att_share: r[12], att_per_r: r[13],
    true_hit: r[14], kill_pct: r[15], err_pct: r[16], tip_pct: r[17],
    blk_epa: r[18], blk_n: r[19], o_vpm: r[20], vpm: r[21], rec_eff: r[22] ?? null, rec_n: r[23] ?? 0,
    a_arch: r[24] ?? null, a_arch_se: r[25] ?? null, a_arch_lam: r[26] ?? null, a_arch_cluster: r[27] ?? -1
  })) : [];

  const roleSetters = ROLES ? ROLES.setters.map((r, i) => ({
    idx: i, name: safeName(r[0], r[1]), id: r[1], mmr_idx: r[2], is_primary: r[3] === 1, qualified: r[4] === 1,
    rallies: r[5], act: r[6], dumps: r[7], sum_delta: r[8], s_eff_raw: r[9],
    s_eff_legacy: (100 * r[8]) / Math.max(1, r[6] + 40),
    s_eff: r[26] ?? ((100 * r[8]) / Math.max(1, r[6] + 40)), s_vpm: r[10], set_share: r[11], sets_per_r: r[12],
    att_pct: r[13], err_pct: r[14], tm_hit: r[15], tm_att: r[16],
    box_ast_pct: r[17], box_ast: r[18], box_sets: r[19], vpm: r[20], dump_epa: r[21],
    blk_epa: r[22], blk_n: r[23], rec_eff: r[24] ?? null, rec_n: r[25] ?? 0,
    s_arch: r[26] ?? null, s_arch_se: r[27] ?? null, s_arch_lam: r[28] ?? null, s_arch_cluster: r[29] ?? -1,
    dump_win_pct: r[30] ?? null, dump_win: r[31] ?? 0
  })) : [];

  const roleLiberos = ROLES ? ROLES.liberos.map((r, i) => ({
    idx: i, name: safeName(r[0], r[1]), id: r[1], mmr_idx: r[2], is_primary: r[3] === 1, qualified: r[4] === 1,
    rallies: r[5], fc_n: r[6], sr_n: r[7], dig_n: r[8], sum_delta: r[9], l_eff_base: r[10],
    l_eff: r[10], l_vpm: r[11], sr_eff: r[12], dig_eff: r[13],
    fc_share: r[14], fc_per_r: r[15], in_sys: r[16], clean: r[17], err_pct: r[18], sc_pct: r[19],
    vpm: r[20], rec_eff: r[21] ?? null, rec_n: r[22] ?? 0, blk_neut_pct: r[23] ?? 0,
    sec_n: r[24] ?? 0, sec_pct: r[25] ?? null, sec_per_r: r[26] ?? null,
    sec_eff: r[27] ?? null, sec_atk_pct: r[28] ?? null,
    opp_n: r[29] ?? 0, cov_oaa: r[30] ?? null, rapm_adj: r[31] ?? r[10],
    h1_scaled: r[32] ?? r[10], sr_opp_n: r[33] ?? 0, dig_opp_n: r[34] ?? 0
  })) : [];

  // Attach qualified role efficiency metrics onto main scatter player objects
  const spkMap = new Map(roleSpikers.filter(r => r.qualified).map(r => [r.name + "::" + r.id, r]));
  const setMap = new Map(roleSetters.filter(r => r.qualified).map(r => [r.name + "::" + r.id, r]));
  const libMap = new Map(roleLiberos.filter(r => r.qualified).map(r => [r.name + "::" + r.id, r]));
  players.forEach(p => {
    const key = p.name + "::" + p.id;
    const kr = spkMap.get(key), sr = setMap.get(key), lr = libMap.get(key);
    p.a_eff = kr ? kr.a_eff : null;
    p.a_arch = kr ? kr.a_arch : null;
    p.s_eff = sr ? sr.s_eff : null;
    p.l_eff = lr ? lr.l_eff : null;
    p.sr_eff = lr ? lr.sr_eff : null;
    p.dig_eff = lr ? lr.dig_eff : null;
  });

  const LOW_CONF_MIN_EVENTS = 100;

  Object.assign(state, {
    rKM: 40, rKPrimary: false, rKUnqual: false, rKErr: true, rKDimLow: false, rKRecent: false, rKMode: "load", rKSearch: "", rKSel: 0, rKSort: { key: "a_eff", dir: -1 },
    rSM: 40, rSPrimary: false, rSUnqual: false, rSErr: true, rSDimLow: false, rSRecent: false, rSSearch: "", rSSel: 0, rSSort: { key: "s_eff", dir: -1 },
    rLM: (ROLES && ROLES.meta && ROLES.meta.libero_opp_shrink) || 550, rLPrimary: false, rLUnqual: false, rLErr: true, rLDimLow: false, rLRecent: false, rLMode: "sr_dig", rLSearch: "", rLSel: 0, rLSort: { key: "l_eff", dir: -1 }
  });

  function valCls(v) {
    if (v === null || v === undefined || Number.isNaN(v)) return "";
    return v > 0 ? "pos" : (v < 0 ? "neg" : "");
  }

  function renderRoleKpis(elId, cards, onPickIdx) {
    const el = document.getElementById(elId);
    if (!el) return;
    el.innerHTML = cards.map((c, ci) => {
      const canClick = onPickIdx && c.pickIdx !== undefined && c.pickIdx !== null;
      return `<div class="ledger-item ${canClick ? "is-clickable" : ""}" data-rkpi="${ci}"${canClick ? ' role="button" tabindex="0"' : ""} title="${esc(c.tip || "")}">
        <div class="muted">${esc(c.lbl)}</div>
        <div class="kpi-val tabnum">${esc(c.val)}</div>
        <div class="ledger-sub tabnum">${esc(c.sub)}</div>
      </div>`;
    }).join("");
    if (onPickIdx) {
      el.querySelectorAll(".ledger-item.is-clickable").forEach(node => {
        const c = cards[Number(node.dataset.rkpi)];
        const act = () => onPickIdx(c.pickIdx);
        node.addEventListener("click", act);
        bindKeyActivate(node, act);
      });
    }
  }

  function renderRoleLegend(elId, primaryLabel, secondaryLabel, showUnqual, dimLowConf) {
    const el = document.getElementById(elId);
    if (!el) return;
    el.innerHTML =
      `<span class="legend-item"><span class="dot" style="background:var(--chart-1)"></span>${esc(primaryLabel)}</span>` +
      `<span class="legend-item"><span class="dot" style="background:var(--chart-2)"></span>${esc(secondaryLabel)}</span>` +
      (showUnqual ? `<span class="legend-item"><span class="dot" style="background:var(--chart-1);opacity:0.4;"></span>Faded: unqualified sample</span>` : "") +
      (dimLowConf ? `<span class="legend-item"><span class="dot" style="background:var(--ink-muted);opacity:0.35;"></span>Greyed: low confidence (&lt;${LOW_CONF_MIN_EVENTS} events)</span>` : "");
  }

  function renderRoleScatter(svgId, tipId, rows, cfg) {
    const svg = document.getElementById(svgId);
    const tip = document.getElementById(tipId);
    if (!svg) return;
    svg.innerHTML = "";
    const W = 640, H = 340, pad = { l: 62, r: 24, t: 20, b: 44 };
    const iw = W - pad.l - pad.r, ih = H - pad.t - pad.b;

    const valid = rows.filter(p => {
      const xv = cfg.xFn(p), yv = cfg.yFn(p);
      return xv !== null && xv !== undefined && Number.isFinite(xv) && yv !== null && yv !== undefined && Number.isFinite(yv);
    });
    if (!valid.length) {
      svg.appendChild(svgEl("text", { x: W / 2, y: H / 2, "text-anchor": "middle", fill: "var(--ink-muted)", "font-size": 13 }, "No players match the current filter."));
      return;
    }

    const xs = valid.map(cfg.xFn), ys = valid.map(cfg.yFn);
    let xMin = Math.min(...xs), xMax = Math.max(...xs);
    let yMin = Math.min(...ys), yMax = Math.max(...ys);
    const xPad = (xMax - xMin || 1) * 0.1, yPad = (yMax - yMin || 1) * 0.12;
    xMin -= xPad; xMax += xPad; yMin -= yPad; yMax += yPad;

    const sx = x => pad.l + ((x - xMin) / (xMax - xMin)) * iw;
    const sy = y => pad.t + ih - ((y - yMin) / (yMax - yMin)) * ih;

    for (let i = 0; i <= 4; i++) {
      const yv = yMin + (i / 4) * (yMax - yMin), yy = sy(yv);
      svg.appendChild(svgEl("line", { x1: pad.l, y1: yy, x2: W - pad.r, y2: yy, stroke: "var(--line)", "stroke-opacity": 0.65, "stroke-dasharray": "2,3" }));
      svg.appendChild(svgEl("text", { x: pad.l - 7, y: yy + 4, "text-anchor": "end", fill: "var(--ink-muted)", "font-size": 12 }, yv.toFixed(1)));
      const xv = xMin + (i / 4) * (xMax - xMin), xx = sx(xv);
      svg.appendChild(svgEl("line", { x1: xx, y1: pad.t, x2: xx, y2: H - pad.b, stroke: "var(--line)", "stroke-opacity": 0.65, "stroke-dasharray": "2,3" }));
      svg.appendChild(svgEl("text", { x: xx, y: H - pad.b + 16, "text-anchor": "middle", fill: "var(--ink-muted)", "font-size": 12 }, xv.toFixed(cfg.xDec)));
    }
    if (xMin < 0 && xMax > 0) {
      svg.appendChild(svgEl("line", { x1: sx(0), y1: pad.t, x2: sx(0), y2: H - pad.b, stroke: "var(--ink-muted)", "stroke-dasharray": "4,3", "stroke-opacity": 0.55 }));
    }
    if (yMin < 0 && yMax > 0) {
      svg.appendChild(svgEl("line", { x1: pad.l, y1: sy(0), x2: W - pad.r, y2: sy(0), stroke: "var(--ink-muted)", "stroke-dasharray": "4,3", "stroke-opacity": 0.55 }));
    }

    svg.appendChild(svgEl("text", { x: pad.l + iw / 2, y: H - 6, "text-anchor": "middle", fill: "var(--ink)", "font-size": 12, "font-weight": 600 }, cfg.xLabel));
    svg.appendChild(svgEl("text", { x: 14, y: pad.t + ih / 2, "text-anchor": "middle", fill: "var(--ink)", "font-size": cfg.yLabel.length > 36 ? 11 : 12, "font-weight": 600, transform: `rotate(-90 14 ${pad.t + ih / 2})` }, cfg.yLabel));

    const labelPool = cfg.dimLowConf && cfg.isLowConfFn ? valid.filter(p => !cfg.isLowConfFn(p)) : valid;
    const labelIdxs = new Set((labelPool.length ? labelPool : valid).slice(0, 6).map(p => p.idx));
    labelIdxs.add(cfg.selIdx);
    const placedBoxes = [];

    const drawOrder = [...valid].sort((a, b) => (a.idx === cfg.selIdx ? 1 : 0) - (b.idx === cfg.selIdx ? 1 : 0));
    if (cfg.showErrBars) {
      drawOrder.forEach(p => {
        const xv = cfg.xFn(p), yv = cfg.yFn(p);
        const cx = sx(xv), cy = sy(yv);
        const dimmed = Boolean(cfg.dimLowConf && cfg.isLowConfFn && cfg.isLowConfFn(p));
        const col = dimmed ? "var(--ink-muted)" : (p.is_primary ? "var(--chart-1)" : "var(--chart-2)");
        const isSel = p.idx === cfg.selIdx;
        const wAttrs = {
          stroke: isSel ? "var(--ink)" : col,
          "stroke-opacity": isSel ? 0.78 : (dimmed ? 0.22 : 0.38),
          "stroke-width": isSel ? 1.8 : 1.15
        };
        const seY = cfg.ySeFn ? cfg.ySeFn(p) : null;
        if (seY !== null && seY !== undefined && Number.isFinite(seY) && seY > 0) {
          const rawTop = sy(yv + seY), rawBot = sy(yv - seY);
          const yTop = Math.max(pad.t, rawTop), yBot = Math.min(H - pad.b, rawBot);
          if (yBot > yTop) {
            svg.appendChild(svgEl("line", { x1: cx, y1: yTop, x2: cx, y2: yBot, ...wAttrs }));
            if (rawTop >= pad.t) svg.appendChild(svgEl("line", { x1: cx - 3, y1: yTop, x2: cx + 3, y2: yTop, ...wAttrs }));
            if (rawBot <= H - pad.b) svg.appendChild(svgEl("line", { x1: cx - 3, y1: yBot, x2: cx + 3, y2: yBot, ...wAttrs }));
          }
        }
        const seX = cfg.xSeFn ? cfg.xSeFn(p) : null;
        if (seX !== null && seX !== undefined && Number.isFinite(seX) && seX > 0) {
          const rawL = sx(xv - seX), rawR = sx(xv + seX);
          const xL = Math.max(pad.l, rawL), xR = Math.min(W - pad.r, rawR);
          if (xR > xL) {
            svg.appendChild(svgEl("line", { x1: xL, y1: cy, x2: xR, y2: cy, ...wAttrs }));
            if (rawL >= pad.l) svg.appendChild(svgEl("line", { x1: xL, y1: cy - 3, x2: xL, y2: cy + 3, ...wAttrs }));
            if (rawR <= W - pad.r) svg.appendChild(svgEl("line", { x1: xR, y1: cy - 3, x2: xR, y2: cy + 3, ...wAttrs }));
          }
        }
      });
    }

    drawOrder.forEach(p => {
      const cx = sx(cfg.xFn(p)), cy = sy(cfg.yFn(p)), r = cfg.rFn(p);
      const dimmed = Boolean(cfg.dimLowConf && cfg.isLowConfFn && cfg.isLowConfFn(p));
      const col = dimmed ? "var(--ink-muted)" : (p.is_primary ? "var(--chart-1)" : "var(--chart-2)");
      const isSel = p.idx === cfg.selIdx;
      const baseStroke = isSel ? "var(--ink)" : "var(--surface)";
      const baseWidth = isSel ? 2.4 : 1.2;
      const fillOp = dimmed ? (isSel ? 0.7 : 0.28) : (p.qualified ? 0.85 : 0.42);
      const dot = svgEl("circle", {
        cx, cy, r, fill: col, "fill-opacity": fillOp,
        stroke: baseStroke, "stroke-width": baseWidth, style: "cursor:pointer;"
      });
      dot.addEventListener("mouseenter", e => {
        dot.setAttribute("stroke", "var(--ink)");
        dot.setAttribute("stroke-width", "2.4");
        tip.innerHTML = cfg.tipHtml(p);
        tip.classList.remove("hidden");
        placeTooltip(tip, e, 250, 120);
      });
      dot.addEventListener("mousemove", e => placeTooltip(tip, e, 250, 120));
      dot.addEventListener("mouseleave", () => {
        dot.setAttribute("stroke", baseStroke);
        dot.setAttribute("stroke-width", baseWidth);
        tip.classList.add("hidden");
      });
      dot.addEventListener("click", () => cfg.onSelect(p.idx));
      svg.appendChild(dot);
    });

    // Place selected player's label first, then top labels without collisions
    const labelOrder = valid.filter(p => labelIdxs.has(p.idx))
      .sort((a, b) => (b.idx === cfg.selIdx ? 1 : 0) - (a.idx === cfg.selIdx ? 1 : 0));
    labelOrder.forEach(p => {
      const cx = sx(cfg.xFn(p)), cy = sy(cfg.yFn(p)), r = cfg.rFn(p);
      const isSel = p.idx === cfg.selIdx;
      const lbl = p.name + (p.qualified ? "" : " *");
      const bw = lbl.length * 6.4 + 8, bh = 14;
      const cands = [
        { x: cx + r + 5, y: cy + 4, anchor: "start", boxX: cx + r + 5, boxY: cy + 4 },
        { x: cx - r - 5, y: cy + 4, anchor: "end", boxX: cx - r - 5 - bw, boxY: cy + 4 },
        { x: cx, y: cy - r - 5, anchor: "middle", boxX: cx - bw / 2, boxY: cy - r - 5 },
        { x: cx, y: cy + r + 14, anchor: "middle", boxX: cx - bw / 2, boxY: cy + r + 14 }
      ];
      let chosen = null;
      for (const c of cands) {
        if (c.boxX < pad.l || c.boxX + bw > W - pad.r || c.boxY - bh < pad.t || c.boxY > H - pad.b) continue;
        let hit = false;
        for (const b of placedBoxes) {
          if (!(c.boxX + bw < b.x || c.boxX > b.x + b.w || c.boxY < b.y - b.h || c.boxY - bh > b.y)) { hit = true; break; }
        }
        if (!hit) { chosen = c; break; }
      }
      if (!chosen && isSel) chosen = cands[0];
      if (chosen) {
        placedBoxes.push({ x: chosen.boxX, y: chosen.boxY, w: bw, h: bh });
        svg.appendChild(svgEl("text", {
          x: chosen.x, y: chosen.y, "text-anchor": chosen.anchor,
          fill: isSel ? "var(--ink)" : "var(--ink-muted)",
          "font-size": 12, "font-weight": isSel ? 700 : 500
        }, lbl));
      }
    });
  }

  const LADDER_LABELS = {
    D_win: "2nd-touch kill",
    S_win: "Set win",
    S_overpass: "Set overpass",
    S_att: "Attackable set",
    D_alive: "2nd-touch attack in play",
    S_reset: "Reset pass",
    S_tip: "Tipped attack",
    S_oos: "Out of system",
    S_err: "Set error",
    D_err: "2nd-touch attack error",
    G3_insys_att: "G3: In-system attack",
    G_overpass_nt: "Overpass (capped)",
    G2_insys_tip: "G2: In-system tip",
    G1_carom_alive: "G1: Carom alive",
    G1_oos: "G1: Out of system",
    G2_blk_neutral: "G2: Neutral opp. block",
    G2_set_neutral: "G2: Neutral set error",
    G0_err: "G0: Direct error"
  };

  function renderRoleHBar(svgId, rows, maxVal, colorFn, labelFn) {
    const svg = document.getElementById(svgId);
    if (!svg) return;
    svg.innerHTML = "";
    if (!rows.length) {
      svg.appendChild(svgEl("text", { x: 290, y: 100, "text-anchor": "middle", fill: "var(--ink-muted)", "font-size": 13 }, "Insufficient data."));
      return;
    }
    const parts = svg.getAttribute("viewBox").split(" ");
    const W = Number(parts[2]), H = Number(parts[3]);
    const minRaw = Math.min(0, ...rows.map(r => r[2]));
    const maxRaw = Math.max(maxVal, ...rows.map(r => r[2]));
    const span = (maxRaw - minRaw) || 1;
    const padL = 190, padR = 126, padT = 10, rowH = (H - padT - 10) / rows.length;
    const iw = W - padL - padR;
    const zeroX = padL + ((0 - minRaw) / span) * iw;
    const sx = v => padL + ((v - minRaw) / span) * iw;

    if (minRaw < 0) {
      svg.appendChild(svgEl("line", { x1: zeroX, y1: padT, x2: zeroX, y2: H - 10, stroke: "var(--ink-muted)", "stroke-dasharray": "3,3", "stroke-opacity": 0.65 }));
    }
    rows.forEach((row, i) => {
      const y = padT + i * rowH, v = row[2];
      const barH = Math.max(9, rowH - 8);
      const xPos = sx(Math.min(0, v));
      const barW = Math.max(2, Math.abs(sx(v) - zeroX));
      const disp = LADDER_LABELS[row[0]] || row[0];
      svg.appendChild(svgEl("text", { x: padL - 10, y: y + rowH * 0.63, "text-anchor": "end", fill: "var(--ink)", "font-size": 12 }, disp));
      if (minRaw >= 0) {
        svg.appendChild(svgEl("rect", { x: padL, y: y + 4, width: iw, height: barH, rx: 3, fill: "var(--line)", "fill-opacity": 0.45 }));
      }
      svg.appendChild(svgEl("rect", { x: xPos, y: y + 4, width: barW, height: barH, rx: 3, fill: colorFn(row), "fill-opacity": 0.88 }));
      const valX = v >= 0 ? (xPos + barW + 8) : (zeroX + 8);
      svg.appendChild(svgEl("text", { x: valX, y: y + rowH * 0.63, fill: "var(--ink-muted)", "font-size": 12 }, labelFn(row)));
    });
  }

  const _roleTblLimits = new Map();
  const _roleTblCbs = new WeakMap();
  function resetRoleTblLimit(bodyId) {
    _roleTblLimits.set(bodyId, 50);
  }

  function renderRoleTable(headId, bodyId, rows, cols, sortState, selIdx, onSort, onSelect, rowCellsFn, rowClsFn, onPaginate) {
    const head = document.getElementById(headId), body = document.getElementById(bodyId);
    if (!head || !body) return;
    _roleTblCbs.set(head, onSort);
    _roleTblCbs.set(body, onSelect);
    if (!head.dataset.boundRoleTbl) {
      head.dataset.boundRoleTbl = "1";
      const doSort = th => { const cb = _roleTblCbs.get(head); if (th && th.dataset.sort && cb) cb(th.dataset.sort); };
      head.addEventListener("click", e => doSort(e.target.closest("th[data-sort]")));
      head.addEventListener("keydown", e => {
        if (e.key === "Enter" || e.key === " ") {
          const th = e.target.closest("th[data-sort]");
          if (th) { e.preventDefault(); doSort(th); }
        }
      });
    }
    if (!body.dataset.boundRoleTbl) {
      body.dataset.boundRoleTbl = "1";
      const doSel = tr => { const cb = _roleTblCbs.get(body); if (tr && tr.dataset.idx !== undefined && cb) cb(Number(tr.dataset.idx)); };
      body.addEventListener("click", e => doSel(e.target.closest("tr[data-idx]")));
      body.addEventListener("keydown", e => {
        if (e.key === "Enter" || e.key === " ") {
          const tr = e.target.closest("tr[data-idx]");
          if (tr) { e.preventDefault(); doSel(tr); }
        }
      });
    }

    head.innerHTML = `<tr><th class="left">#</th>` + cols.map(c => {
      const isCur = sortState.key === c.k;
      const ariaSort = isCur ? (sortState.dir > 0 ? "ascending" : "descending") : "none";
      return `<th class="sort ${c.left ? "left" : ""}" data-sort="${c.k}" tabindex="0" aria-sort="${ariaSort}" title="${esc(c.tip)}">${c.lbl}${isCur ? (sortState.dir < 0 ? " ▼" : " ▲") : ""}</th>`;
    }).join("") + `</tr>`;
    const sk = sortState.key, sd = sortState.dir;
    const sorted = [...rows].sort((a, b) => sk === "name"
      ? sd * a.name.localeCompare(b.name)
      : sd * (((a[sk] === true ? 1 : a[sk] === false ? 0 : a[sk]) ?? -1e9) - ((b[sk] === true ? 1 : b[sk] === false ? 0 : b[sk]) ?? -1e9)));

    const limit = _roleTblLimits.get(bodyId) || 50;
    const shown = sorted.slice(0, limit);
    body.innerHTML = shown.map((r, i) => `
      <tr class="clickable ${r.idx === selIdx ? "is-selected" : ""} ${rowClsFn ? rowClsFn(r) : ""}" data-idx="${r.idx}" tabindex="0">
        <td class="left muted">${i + 1}</td>
        ${rowCellsFn(r)}
      </tr>`).join("");

    const wrap = body.closest(".tbl-wrap");
    let moreEl = wrap && wrap.parentElement ? wrap.parentElement.querySelector(`[data-role-more="${bodyId}"]`) : null;
    if (!moreEl && wrap && wrap.parentElement) {
      moreEl = document.createElement("div");
      moreEl.dataset.roleMore = bodyId;
      wrap.insertAdjacentElement("afterend", moreEl);
    }
    if (moreEl) {
      const rem = sorted.length - shown.length;
      if (sorted.length > 50) {
        moreEl.innerHTML = `<div class="row" style="gap:8px;margin-top:8px;justify-content:center;">
          ${rem > 0 ? `<button type="button" class="btn btn-sm" data-rmore="step">Show 50 more</button><button type="button" class="btn btn-sm btn-ghost" data-rmore="all">Show all (${sorted.length})</button>` : ""}
          ${limit > 50 ? `<button type="button" class="btn btn-sm btn-ghost" data-rmore="less">Collapse to 50</button>` : ""}
        </div>`;
        const redraw = () => (onPaginate ? onPaginate() : renderRoleTable(headId, bodyId, rows, cols, sortState, selIdx, onSort, onSelect, rowCellsFn, rowClsFn, onPaginate));
        const stepB = moreEl.querySelector('[data-rmore="step"]');
        const allB = moreEl.querySelector('[data-rmore="all"]');
        const lessB = moreEl.querySelector('[data-rmore="less"]');
        if (stepB) stepB.addEventListener("click", () => { _roleTblLimits.set(bodyId, Math.min(sorted.length, limit + 50)); redraw(); });
        if (allB) allB.addEventListener("click", () => { _roleTblLimits.set(bodyId, sorted.length); redraw(); });
        if (lessB) lessB.addEventListener("click", () => { _roleTblLimits.set(bodyId, 50); redraw(); });
      } else {
        moreEl.innerHTML = "";
      }
    }
  }

  function detailGridHtml(items) {
    return `<div class="kv-grid">` + items.map(([lbl, val, cls]) => `
      <div class="kv-row">
        <span class="muted">${esc(lbl)}</span>
        <span class="kv-val tabnum ${cls || ""}">${esc(val)}</span>
      </div>`).join("") + `</div>`;
  }

  // SPIKER TAB
  function renderSpikerTab() {
    if (!hasPbp || !roleSpikers.length) return;
    const rm = ROLES.meta;
    const rows = roleSpikers.map(p => {
      const baseEff = (100 * p.sum_epa) / Math.max(1, p.att + state.rKM);
      return {
        ...p,
        a_eff: state.rKRecent ? p.rec_eff : baseEff,
        a_se: (rm.spk_sigma || 25.0) / Math.sqrt(Math.max(1, (state.rKRecent ? p.rec_n : p.att) + state.rKM)),
        low_conf: !p.qualified || (state.rKRecent ? p.rec_n < 15 : p.att < LOW_CONF_MIN_EVENTS)
      };
    });
    const qList = rows.filter(p => p.qualified && p.a_eff !== null);
    const byEff = [...qList].sort((a, b) => b.a_eff - a.a_eff);
    const byAvpm = [...qList].sort((a, b) => b.a_vpm - a.a_vpm);
    const byHit = [...qList].sort((a, b) => (b.true_hit ?? -9) - (a.true_hit ?? -9));
    const byArch = [...qList].sort((a, b) => (b.a_arch ?? -9e9) - (a.a_arch ?? -9e9));
    const primCnt = qList.filter(p => p.is_primary).length;
    renderRoleKpis("spiker-kpis", [
      byEff[0] ? { lbl: `Top Spiker (A-Eff, m=${state.rKM}${state.rKRecent ? ", 7d" : ""})`, val: byEff[0].name, sub: `${fmt(byEff[0].a_eff, 2, true)} (${byEff[0].att} att)`, tip: "Highest Bayesian-shrunk Attack EPA per 100 attempts", pickIdx: byEff[0].idx } : { lbl: "Top Spiker", val: "-", sub: "" },
      byArch[0] ? { lbl: `Top A-Arch (K=${rm.spk_arch_k || 5})`, val: byArch[0].name, sub: `${fmt(byArch[0].a_arch, 2, true)} (${byArch[0].att} att)`, tip: "Archetype-EB predictive attack rating: 50% standardized A-Eff delta + 50% TrueHit event value, shrunk toward the player's pre-event style archetype", pickIdx: byArch[0].idx } : { lbl: "Top A-Arch", val: "-", sub: "" },
      byAvpm[0] ? { lbl: "Top volume attack (A-VPM)", val: byAvpm[0].name, sub: `${fmt(byAvpm[0].a_vpm, 2, true)} (${fmt(byAvpm[0].att_per_r, 2)}/R)`, tip: "Highest cumulative attack impact per 100 rallies", pickIdx: byAvpm[0].idx } : { lbl: "Top A-VPM", val: "-", sub: "" },
      byHit[0] ? { lbl: "Top TrueHit%", val: byHit[0].name, sub: `${fmt(byHit[0].true_hit, 3)} (${fmt(byHit[0].kill_pct, 1)}% kill)`, tip: "Highest (True Kills - Direct Attack Errors) / Attempts", pickIdx: byHit[0].idx } : { lbl: "Top TrueHit%", val: "-", sub: "" },
      { lbl: "Qualified spikers", val: `${qList.length} players`, sub: `${primCnt} primary (>=50%R) · ${rm.spiker_events_human.toLocaleString()} att`, tip: "Qualified players with >=100 Spiker rallies and >=20 attacks" }
    ], idx => { state.rKSel = idx; renderSpikerTab(); });

    renderRoleLegend("r-spiker-legend", "Primary spiker (>=50%R)", "Secondary / spot", state.rKUnqual, state.rKDimLow);
    const q = state.rKSearch.trim().toLowerCase();
    const list = rows.filter(p => (state.rKUnqual || p.qualified) && (!state.rKPrimary || p.is_primary) && (!state.rKRecent || p.a_eff !== null) && (!q || p.name.toLowerCase().includes(q)));
    const p = list.find(x => x.idx === state.rKSel) || list[0] || rows[state.rKSel] || rows[0];
    if (p && state.rKSel !== p.idx && list.some(x => x.idx === p.idx)) state.rKSel = p.idx;
    const isLoad = state.rKMode === "load";
    const isArch = state.rKMode === "arch";
    renderRoleScatter("r-spiker-svg", "r-spiker-tip", list, {
      xFn: (isLoad || isArch) ? p => p.att_per_r : p => p.true_hit,
      yFn: isArch ? p => p.a_arch : p => p.a_eff,
      ySeFn: isArch ? p => p.a_arch_se : p => p.a_se,
      showErrBars: state.rKErr,
      dimLowConf: state.rKDimLow,
      isLowConfFn: p => p.low_conf,
      rFn: p => Math.max(4.5, Math.min(13, Math.sqrt(p.att) * 0.5)),
      xDec: (isLoad || isArch) ? 2 : 3,
      xLabel: (isLoad || isArch) ? "Attack workload (attempts / rally)" : "True hitting % ((kills - err) / att)",
      yLabel: isArch ? `A-Arch (Archetype EB, K=${rm.spk_arch_k || 5})` : `A-Eff (attack EPA / 100 att, m=${state.rKM})`,
      selIdx: state.rKSel,
      tipHtml: p => isArch
        ? `<b>${esc(p.name)}</b><br/>A-Arch: <b>${fmt(p.a_arch, 2, true)}</b> (±${fmt(p.a_arch_se, 1)}) · A-Eff: ${fmt(p.a_eff, 2, true)}<br/>Att: ${p.att} · λ: ${fmt(p.a_arch_lam, 2)} · Arch ${p.a_arch_cluster}`
        : `<b>${esc(p.name)}</b><br/>A-Eff: <b>${fmt(p.a_eff, 2, true)}</b> (±${fmt(p.a_se, 1)}) · A-VPM: ${fmt(p.a_vpm, 2, true)}<br/>Att: ${p.att} (${p.spk} spk, ${p.tip} tip) · TrueHit%: ${fmt(p.true_hit, 3)}`,
      onSelect: idx => { state.rKSel = idx; renderSpikerTab(); }
    });

    const det = document.getElementById("r-spiker-detail");
    det.innerHTML = `
      <div class="between" style="padding-bottom:6px;">
        <div>
          <h3 style="font-size:var(--text-heading);">${esc(p.name)} ${p.qualified ? "" : '<span class="muted">(unq)</span>'}</h3>
          <div class="muted">${p.is_primary ? "Primary spiker" : "Secondary / hybrid"} · ${p.rallies}R</div>
        </div>
        <div style="text-align:right;">
          <div class="muted">A-Eff (m=${state.rKM})</div>
          <div class="kpi-val tabnum ${valCls(p.a_eff)}">${fmt(p.a_eff, 2, true)} <span class="muted" style="font-size:var(--text-sm);font-weight:500;">±${fmt(p.a_se, 1)}</span></div>
        </div>
      </div>
      ${detailGridHtml([
        ["A-Eff raw (m=0)", fmt(p.a_eff_raw, 2, true), valCls(p.a_eff_raw)],
        ["A-VPM (/100R)", fmt(p.a_vpm, 2, true), valCls(p.a_vpm)],
        ["Attacks (Spk / Tip)", `${p.att} (${p.spk} / ${p.tip})`, ""],
        ["Att share / Att/R", `${fmt(p.att_share, 1)}% / ${fmt(p.att_per_r, 2)}`, ""],
        ["TrueHit%", fmt(p.true_hit, 3), valCls(p.true_hit)],
        ["A-Arch (predictive)", fmt(p.a_arch, 2, true), valCls(p.a_arch)],
        ["A-Arch λ / cluster", `${fmt(p.a_arch_lam, 2)} / ${p.a_arch_cluster}`, ""],
        ["Kill% / Err% / Tip%", `${fmt(p.kill_pct, 1)}% / ${fmt(p.err_pct, 1)}% / ${fmt(p.tip_pct, 1)}%`, ""],
        ["Block EPA/100R (Blk)", `${fmt(p.blk_epa, 2, true)} (${p.blk_n})`, valCls(p.blk_epa)],
        [`Last 7d (${p.rec_n} att)`, fmt(p.rec_eff, 2, true), valCls(p.rec_eff)],
        ["O-VPM / Overall VPM", `${fmt(p.o_vpm, 2, true)} / ${fmt(p.vpm, 2, true)}`, ""]
      ])}
      ${p.mmr_idx >= 0 ? `<button id="r-k-open-prof" type="button" class="btn btn-sm btn-primary" style="margin-top:auto;">Open full profile</button>` : ""}`;
    const btn = document.getElementById("r-k-open-prof");
    if (btn) btn.onclick = () => openPlayerProfile(p.mmr_idx);

    const cols = [
      { k: "name", lbl: "Player", left: true, tip: "Player display name" },
      { k: "is_primary", lbl: "Role", left: true, tip: "Primary spiker (>=50% of rallies) vs Hybrid" },
      { k: "a_eff", lbl: "A-Eff", tip: "Context-centered attack & tip EPA per 100 attempts above human baseline at shrinkage m" },
      { k: "a_arch", lbl: "A-Arch", tip: "Archetype-EB predictive attack rating: 50% standardized A-Eff delta + 50% TrueHit event value, shrunk toward the player's pre-event style archetype" },
      { k: "a_vpm", lbl: "A-VPM", tip: "Attack value per 100 rallies (m=150)" },
      { k: "att", lbl: "Att", tip: "Total attack attempts (spikes + tips)" },
      { k: "att_share", lbl: "Att%T", tip: "Share of touches that are attacks" },
      { k: "true_hit", lbl: "TrueHit%", tip: "(True Kills - Direct & Blocked Attack Errors) / Attempts" },
      { k: "kill_pct", lbl: "Kill%", tip: "True kills per attack attempt" },
      { k: "err_pct", lbl: "Err%", tip: "Direct attack error rate" },
      { k: "tip_pct", lbl: "Tip%", tip: "Share of attacks that are tips" },
      { k: "o_vpm", lbl: "O-VPM", tip: "Overall Offensive VPM" },
      { k: "vpm", lbl: "VPM", tip: "Overall Volleyball Plus-Minus" }
    ];
    renderRoleTable("r-spiker-tbl-head", "r-spiker-tbl-body", list, cols, state.rKSort, state.rKSel,
      k => { state.rKSort = { key: k, dir: state.rKSort.key === k ? -state.rKSort.dir : (k === "name" ? 1 : -1) }; resetRoleTblLimit("r-spiker-tbl-body"); renderSpikerTab(); },
      idx => { state.rKSel = idx; renderSpikerTab(); },
      r => `
        <td class="left"><b>${esc(r.name)}</b>${r.qualified ? "" : ' <span class="muted">(unq)</span>'}</td>
        <td class="left">${r.is_primary ? "Primary" : "Hybrid"}</td>
        <td class="right ${valCls(r.a_eff)}"><b>${fmt(r.a_eff, 2, true)}</b></td>
        <td class="right ${valCls(r.a_arch)}">${fmt(r.a_arch, 2, true)}</td>
        <td class="right">${fmt(r.a_vpm, 2, true)}</td>
        <td class="right">${r.att}</td>
        <td class="right">${fmt(r.att_share, 1)}%</td>
        <td class="right">${fmt(r.true_hit, 3)}</td>
        <td class="right">${fmt(r.kill_pct, 1)}%</td>
        <td class="right">${fmt(r.err_pct, 1)}%</td>
        <td class="right">${fmt(r.tip_pct, 1)}%</td>
        <td class="right">${fmt(r.o_vpm, 2, true)}</td>
        <td class="right">${fmt(r.vpm, 2, true)}</td>`,
      r => (state.rKDimLow && r.low_conf ? "is-low-conf" : ""),
      renderSpikerTab);
  }

  // SETTER TAB
  function renderSetterTab() {
    if (!hasPbp || !roleSetters.length) return;
    const rm = ROLES.meta;
    document.getElementById("setter-sub").textContent =
      `Latent-archetype EB S-Eff: 50% standardized set-delivery delta + 50% Attackable Set% per 2nd-touch action, shrunk toward a pre-event style archetype (K=${rm.set_arch_k || 2}) across ${rm.setter_events_human.toLocaleString()} actions.`;

    const rows = roleSetters.map(p => ({
      ...p,
      s_se: p.s_arch_se ?? ((rm.set_sigma || 18.0) / Math.sqrt(Math.max(1, p.act + 40))),
      low_conf: !p.qualified || p.act < LOW_CONF_MIN_EVENTS
    }));
    const qList = rows.filter(p => p.qualified && p.s_eff !== null);
    const byEff = [...qList].sort((a, b) => b.s_eff - a.s_eff);
    const bySvpm = [...qList].sort((a, b) => b.s_vpm - a.s_vpm);
    const byAtt = [...qList].sort((a, b) => b.att_pct - a.att_pct);
    const primCnt = qList.filter(p => p.is_primary).length;
    renderRoleKpis("setter-kpis", [
      byEff[0] ? { lbl: `Top Setter (S-Eff, Archetype EB, K=${rm.set_arch_k || 2})`, val: byEff[0].name, sub: `${fmt(byEff[0].s_eff, 2, true)} (${byEff[0].act} acts / ${byEff[0].dumps} 2T)`, tip: "Top qualified setter by latent-archetype empirical-Bayes delivery efficiency", pickIdx: byEff[0].idx } : { lbl: "Top S-Eff", val: "-", sub: "" },
      bySvpm[0] ? { lbl: "Top Setter (S-VPM)", val: bySvpm[0].name, sub: `${fmt(bySvpm[0].s_vpm, 2, true)} (${fmt(bySvpm[0].sets_per_r, 2)}/R)`, tip: "Top qualified setter by cumulative setting value per 100 rallies", pickIdx: bySvpm[0].idx } : { lbl: "Top S-VPM", val: "-", sub: "" },
      byAtt[0] ? { lbl: "Top attackable %", val: byAtt[0].name, sub: `${fmt(byAtt[0].att_pct, 1)}% (${fmt(byAtt[0].err_pct, 1)}% err)`, tip: "Highest share of 2nd-touch actions creating a 3rd-touch attack or active 2nd-touch attack", pickIdx: byAtt[0].idx } : { lbl: "Top Att%", val: "-", sub: "" },
      { lbl: "Qualified setters", val: `${qList.length} players`, sub: `${primCnt} primary (>=50%R)`, tip: "Qualified setters (>=250R and >=100 2nd-touch actions across designated setter sessions)" }
    ], idx => { state.rSSel = idx; renderSetterTab(); });

    renderRoleLegend("r-setter-legend", "Primary setter (>=50%R)", "Secondary / spot", state.rSUnqual, state.rSDimLow);
    const q = state.rSSearch.trim().toLowerCase();
    const list = rows.filter(p => (state.rSUnqual || p.qualified) && (!state.rSPrimary || p.is_primary) && (!state.rSRecent || p.s_eff !== null) && (!q || p.name.toLowerCase().includes(q)));
    const p = list.find(x => x.idx === state.rSSel) || list[0] || rows[state.rSSel] || rows[0];
    if (p && state.rSSel !== p.idx && list.some(x => x.idx === p.idx)) state.rSSel = p.idx;
    renderRoleScatter("r-setter-svg", "r-setter-tip", list, {
      xFn: p => p.sets_per_r, yFn: p => p.s_eff,
      ySeFn: p => p.s_se, showErrBars: state.rSErr, dimLowConf: state.rSDimLow, isLowConfFn: p => p.low_conf,
      rFn: p => Math.max(4.5, Math.min(12.5, Math.sqrt(p.act) * 0.65)), xDec: 2,
      xLabel: "Setting workload (2nd-touch sets + attacks / rally)",
      yLabel: "S-Eff (Archetype EB, legacy-scaled)",
      selIdx: state.rSSel,
      tipHtml: p => `<b>${esc(p.name)}</b><br/>S-Eff: <b>${fmt(p.s_eff, 2, true)}</b> (±${fmt(p.s_se, 1)}) · S-VPM: ${fmt(p.s_vpm, 2, true)}<br/>Acts: ${p.act} (${p.dumps} 2T att) · Att%: ${fmt(p.att_pct, 1)}%`,
      onSelect: idx => { state.rSSel = idx; renderSetterTab(); }
    });

    const det = document.getElementById("r-setter-detail");
    det.innerHTML = `
      <div class="between" style="padding-bottom:6px;">
        <div>
          <h3 style="font-size:var(--text-heading);">${esc(p.name)} ${p.qualified ? "" : '<span class="muted">(unq)</span>'}</h3>
          <div class="muted">${p.is_primary ? "Primary setter" : "Secondary / spot"} · ${p.rallies}R</div>
        </div>
        <div style="text-align:right;">
          <div class="muted">S-Eff (Archetype EB)</div>
          <div class="kpi-val tabnum ${valCls(p.s_eff)}">${fmt(p.s_eff, 2, true)} <span class="muted" style="font-size:var(--text-sm);font-weight:500;">±${fmt(p.s_se, 1)}</span></div>
        </div>
      </div>
      ${detailGridHtml([
        ["Legacy S-Eff (m=40)", fmt(p.s_eff_legacy, 2, true), valCls(p.s_eff_legacy)],
        ["Legacy S-Eff raw (m=0)", fmt(p.s_eff_raw, 2, true), valCls(p.s_eff_raw)],
        ["Archetype λ / cluster", `${fmt(p.s_arch_lam, 2)} / ${p.s_arch_cluster}`, ""],
        ["S-VPM (/100R)", fmt(p.s_vpm, 2, true), valCls(p.s_vpm)],
        ["Actions (2T Att)", `${p.act} (${p.dumps})`, ""],
        ["Set share / Acts/R", `${fmt(p.set_share, 1)}% / ${fmt(p.sets_per_r, 2)}`, ""],
        ["Attackable% / Err%", `${fmt(p.att_pct, 1)}% / ${fmt(p.err_pct, 1)}%`, ""],
        ["Box Ast/Set", p.box_ast_pct !== null ? `${fmt(p.box_ast_pct, 1)}% (${p.box_ast}/${p.box_sets})` : "-", ""],
        ["Teammate TrueHit%", `${fmt(p.tm_hit, 3)} (${p.tm_att})`, ""],
        ["2nd-T Att EPA", fmt(p.dump_epa, 1, true), valCls(p.dump_epa)],
        ["2nd-T Win%", p.dump_win_pct !== null ? `${fmt(p.dump_win_pct, 1)}% (${p.dump_win}/${p.dumps})` : "-", ""],
        ["Overall VPM", fmt(p.vpm, 2, true), valCls(p.vpm)]
      ])}
      ${p.mmr_idx >= 0 ? `<button id="r-s-open-prof" type="button" class="btn btn-sm btn-primary" style="margin-top:auto;">Open full profile</button>` : ""}`;
    const btn = document.getElementById("r-s-open-prof");
    if (btn) btn.onclick = () => openPlayerProfile(p.mmr_idx);

    const cols = [
      { k: "name", lbl: "Player", left: true, tip: "Player display name" },
      { k: "is_primary", lbl: "Role", left: true, tip: "Primary setter (>=50% of rallies in designated setter sessions) vs Spot" },
      { k: "s_eff", lbl: "S-Eff", tip: "Latent-archetype empirical-Bayes setter rating: 50% standardized set-delivery delta + 50% Attackable Set%, shrunk toward the player's pre-event style archetype" },
      { k: "s_vpm", lbl: "S-VPM", tip: "Setting impact per 100 rallies played (m=150)" },
      { k: "act", lbl: "Act", tip: "Total 2nd-touch set + 2nd-touch attack, tip, and dump actions" },
      { k: "dumps", lbl: "2T Att", tip: "2nd-touch setter attacks, tips, and dumps" },
      { k: "dump_win_pct", lbl: "2T Win%", tip: "Success rate on 2nd-touch setter attacks, tips, and dumps scoring a point (>=5 2T attempts)" },
      { k: "set_share", lbl: "Set%T", tip: "Share of touches that are 2nd-touch sets or setter attacks, tips, and dumps" },
      { k: "att_pct", lbl: "Att%", tip: "Share of 2nd-touch actions yielding 3rd-touch attack or active 2nd-touch attack" },
      { k: "err_pct", lbl: "Err%", tip: "Direct terminal set or 2nd-touch attack error rate" },
      { k: "tm_hit", lbl: "TmHit%", tip: "Teammate TrueHit% immediately after player's set" },
      { k: "box_ast_pct", lbl: "Ast/Set", tip: "Box-score assist conversion % (>=10 box sets)" },
      { k: "vpm", lbl: "VPM", tip: "Overall Volleyball Plus-Minus" }
    ];
    renderRoleTable("r-setter-tbl-head", "r-setter-tbl-body", list, cols, state.rSSort, state.rSSel,
      k => { state.rSSort = { key: k, dir: state.rSSort.key === k ? -state.rSSort.dir : (k === "name" ? 1 : -1) }; resetRoleTblLimit("r-setter-tbl-body"); renderSetterTab(); },
      idx => { state.rSSel = idx; renderSetterTab(); },
      r => `
        <td class="left"><b>${esc(r.name)}</b>${r.qualified ? "" : ' <span class="muted">(unq)</span>'}</td>
        <td class="left">${r.is_primary ? "Primary" : "Spot"}</td>
        <td class="right ${valCls(r.s_eff)}"><b>${fmt(r.s_eff, 2, true)}</b></td>
        <td class="right">${fmt(r.s_vpm, 2, true)}</td>
        <td class="right">${r.act}</td>
        <td class="right">${r.dumps}</td>
        <td class="right">${r.dump_win_pct !== null ? fmt(r.dump_win_pct, 1) + "%" : "-"}</td>
        <td class="right">${fmt(r.set_share, 1)}%</td>
        <td class="right">${fmt(r.att_pct, 1)}%</td>
        <td class="right">${fmt(r.err_pct, 1)}%</td>
        <td class="right">${fmt(r.tm_hit, 3)}</td>
        <td class="right">${r.box_ast_pct !== null ? fmt(r.box_ast_pct, 1) + "%" : "-"}</td>
        <td class="right">${fmt(r.vpm, 2, true)}</td>`,
      r => (state.rSDimLow && r.low_conf ? "is-low-conf" : ""),
      renderSetterTab);

    renderRoleHBar("r-set-ladder-svg", ROLES.set_ladder, 100,
      r => r[2] >= 56 ? "var(--pos)" : (r[2] >= 45 ? "var(--chart-1)" : (r[2] > 0 ? "var(--warn)" : "var(--neg)")),
      r => `${r[2].toFixed(1)}% (${r[1]})`);
    const setRel = ROLES.rel.filter(r => r[4] === "set" || r[4] === "rej" || (r[4] === "old" && r[0].includes("Set")));
    renderRoleHBar("r-set-rel-svg", setRel, 0.9,
      r => r[4] === "set" ? "var(--chart-1)" : (r[4] === "old" ? "var(--chart-4)" : "var(--neg)"),
      r => `SB ${r[2].toFixed(3)} (n=${r[3]})`);
  }

  // LIBERO TAB
  function renderLiberoTab() {
    if (!hasPbp || !roleLiberos.length) return;
    const rm = ROLES.meta;
    const oaaScale = rm.libero_oaa_scale || 2.5;
    document.getElementById("libero-sub").textContent =
      `5-fold phase-aware OAA + Prior-Informed Defensive RAPM across ${(rm.libero_threats_n || rm.libero_events_human).toLocaleString()} incoming threats (mean drift ${fmt(rm.mean_human_lib_delta_100, 2, true)} pts/100), including untouched kills/aces and ${(rm.lib2_events_human || 0).toLocaleString()} non-setter 2nd touches on a dedicated non-setter baseline.`;

    const baseRows = roleLiberos.map(p => {
      const h1AtM = oaaScale * (100 * p.sum_delta) / Math.max(1, p.opp_n + state.rLM);
      const baseEff = 0.5 * h1AtM + 0.5 * p.rapm_adj;
      return {
        ...p,
        l_eff: state.rLRecent ? p.rec_eff : baseEff,
        l_se: (rm.lib_sigma || 24.0) / Math.sqrt(Math.max(1, (state.rLRecent ? p.rec_n : p.opp_n) + state.rLM)),
        sr_se: p.sr_opp_n > 0 ? (rm.sr_sigma || 21.0) / Math.sqrt(p.sr_opp_n + 200) : null,
        dig_se: p.dig_opp_n > 0 ? (rm.dig_sigma || 26.0) / Math.sqrt(p.dig_opp_n + 250) : null,
        sec_se: p.sec_n > 0 ? (rm.lib2_sigma || 21.0) / Math.sqrt(p.sec_n + 25) : null,
        low_conf: !p.qualified || (state.rLRecent ? p.rec_n < 40 : p.fc_n < LOW_CONF_MIN_EVENTS)
      };
    });
    const qBase = baseRows.filter(p => p.qualified && p.l_eff !== null);
    const secVals = qBase.map(p => p.sec_pct).filter(v => v !== null && Number.isFinite(v)).sort((a, b) => a - b);
    const secT1 = secVals.length ? secVals[Math.floor(secVals.length / 3)] : null;
    const secT2 = secVals.length ? secVals[Math.floor((2 * secVals.length) / 3)] : null;
    const rows = baseRows.map(p => ({
      ...p,
      sec_role: (p.sec_pct === null || secT1 === null) ? "First-contact"
        : (p.sec_pct <= secT1 ? "Defensive" : (p.sec_pct <= secT2 ? "Balanced" : "Distributor"))
    }));
    const qList = rows.filter(p => p.qualified && p.l_eff !== null);
    const byLeff = [...qList].sort((a, b) => b.l_eff - a.l_eff);
    const bySr = [...qList].filter(p => p.sr_eff !== null).sort((a, b) => b.sr_eff - a.sr_eff);
    const byDig = [...qList].filter(p => p.dig_eff !== null).sort((a, b) => b.dig_eff - a.dig_eff);
    const byCov = [...qList].filter(p => p.cov_oaa !== null).sort((a, b) => b.cov_oaa - a.cov_oaa);
    const primCnt = qList.filter(p => p.is_primary).length;
    renderRoleKpis("libero-kpis", [
      byLeff[0] ? { lbl: `Top Libero (L-Eff, m=${state.rLM}${state.rLRecent ? ", 7d" : ""})`, val: byLeff[0].name, sub: `${fmt(byLeff[0].l_eff, 2, true)} (${byLeff[0].fc_n} FC)`, tip: "Top qualified player by OAA + Two-Way + Prior-Informed Defensive RAPM", pickIdx: byLeff[0].idx } : { lbl: "Top L-Eff", val: "-", sub: "" },
      bySr[0] ? { lbl: "Top serve-receive (SR-OAA)", val: bySr[0].name, sub: `${fmt(bySr[0].sr_eff, 2, true)} (${bySr[0].sr_n} SR)`, tip: "Top serve-receive Outs Above Average (reach + pass quality)", pickIdx: bySr[0].idx } : { lbl: "Top SR-OAA", val: "-", sub: "" },
      byDig[0] ? { lbl: "Top floor dig (Dig-OAA)", val: byDig[0].name, sub: `${fmt(byDig[0].dig_eff, 2, true)} (${byDig[0].dig_n} digs)`, tip: "Top floor-dig Outs Above Average off attacks, tips, dumps, and block covers", pickIdx: byDig[0].idx } : { lbl: "Top Dig-OAA", val: "-", sub: "" },
      byCov[0] ? { lbl: "Top coverage (Cov-OAA)", val: byCov[0].name, sub: `${fmt(byCov[0].cov_oaa, 2, true)} (${byCov[0].opp_n} opp)`, tip: "Top Saves Above Expected from preventing untouched kills and aces", pickIdx: byCov[0].idx } : { lbl: "Top Cov-OAA", val: "-", sub: "" },
      { lbl: "Qualified liberos", val: `${qList.length} players`, sub: `${primCnt} primary liberos`, tip: "Qualified players with >=100 non-setter rallies and >=40 first contacts" }
    ], idx => { state.rLSel = idx; renderLiberoTab(); });

    renderRoleLegend("r-libero-legend", "Primary libero", "Two-way / hybrid", state.rLUnqual, state.rLDimLow);
    const q = state.rLSearch.trim().toLowerCase();
    const list = rows.filter(p => (state.rLUnqual || p.qualified) && (!state.rLPrimary || p.is_primary) && (!state.rLRecent || p.l_eff !== null) && (!q || p.name.toLowerCase().includes(q)));
    const p = list.find(x => x.idx === state.rLSel) || list[0] || rows[state.rLSel] || rows[0];
    if (p && state.rLSel !== p.idx && list.some(x => x.idx === p.idx)) state.rLSel = p.idx;
    const isSrDig = state.rLMode === "sr_dig";
    const isSec = state.rLMode === "second";
    const exTitle = document.getElementById("r-lib-explorer-title");
    if (exTitle) exTitle.textContent = isSrDig ? "Libero explorer (dot size = first contacts)"
      : (isSec ? "Libero explorer (dot size = second contacts)" : "Libero explorer (dot size = defensive threats faced)");
    renderRoleScatter("r-libero-svg", "r-libero-tip", list, {
      xFn: isSrDig ? p => p.sr_eff : (isSec ? p => p.sec_pct : p => p.fc_per_r),
      yFn: isSrDig ? p => p.dig_eff : (isSec ? p => p.sec_eff : p => p.l_eff),
      xSeFn: isSrDig ? p => p.sr_se : null,
      ySeFn: isSrDig ? p => p.dig_se : (isSec ? p => p.sec_se : p => p.l_se),
      showErrBars: state.rLErr,
      dimLowConf: state.rLDimLow,
      isLowConfFn: p => p.low_conf,
      rFn: p => Math.max(4.5, Math.min(12.5, Math.sqrt(isSec ? p.sec_n : p.fc_n) * (isSec ? 0.85 : 0.55))),
      xDec: isSrDig || isSec ? 1 : 2,
      xLabel: isSrDig ? "Serve-receive SR-OAA (pts / 100 SR threats)" : (isSec ? "Second-touch share (2nd%T of own touches)" : "First-contact workload (first contacts / rally)"),
      yLabel: isSrDig ? "Floor Dig-OAA (pts / 100 attack threats)" : (isSec ? "2nd-Eff (pts / 100 2nd, non-setter baseline)" : `Libero L-Eff (OAA + Def-RAPM, m=${state.rLM})`),
      selIdx: state.rLSel,
      tipHtml: p => `<b>${esc(p.name)}</b><br/>L-Eff: <b>${fmt(p.l_eff, 2, true)}</b> (±${fmt(p.l_se, 1)}) · Def-RAPM: ${fmt(p.rapm_adj, 2, true)} · OAA+2nd: ${fmt(p.h1_scaled, 2, true)}<br/>SR-OAA: ${fmt(p.sr_eff, 2, true)} · Dig-OAA: ${fmt(p.dig_eff, 2, true)} · Cov-OAA: ${fmt(p.cov_oaa, 2, true)}<br/>2nd: ${p.sec_n} (${fmt(p.sec_pct, 1)}%T, ${fmt(p.sec_atk_pct, 0)}% atk) · 2nd-Eff: ${fmt(p.sec_eff, 2, true)}<br/>FC: ${p.fc_n} (${fmt(p.fc_per_r, 2)}/R) · Opp: ${p.opp_n} · InSys: ${fmt(p.in_sys, 1)}% · VPM: ${fmt(p.vpm, 2, true)}`,
      onSelect: idx => { state.rLSel = idx; renderLiberoTab(); }
    });

    const det = document.getElementById("r-libero-detail");
    det.innerHTML = `
      <div class="between" style="padding-bottom:6px;">
        <div>
          <h3 style="font-size:var(--text-heading);">${esc(p.name)} ${p.qualified ? "" : '<span class="muted">(unq)</span>'}</h3>
          <div class="muted">${p.is_primary ? "Primary libero" : "Two-way / hybrid"} · ${p.sec_role} · ${p.rallies}R</div>
        </div>
        <div style="text-align:right;">
          <div class="muted">L-Eff (m=${state.rLM})</div>
          <div class="kpi-val tabnum ${valCls(p.l_eff)}">${fmt(p.l_eff, 2, true)} <span class="muted" style="font-size:var(--text-sm);font-weight:500;">±${fmt(p.l_se, 1)}</span></div>
        </div>
      </div>
      ${detailGridHtml([
        [`SR-OAA (${p.sr_n} SR)`, fmt(p.sr_eff, 2, true), valCls(p.sr_eff)],
        [`Dig-OAA (${p.dig_n} Digs)`, fmt(p.dig_eff, 2, true), valCls(p.dig_eff)],
        [`Cov-OAA (${p.opp_n} Opp)`, fmt(p.cov_oaa, 2, true), valCls(p.cov_oaa)],
        ["OAA+2nd / Def-RAPM", `${fmt(p.h1_scaled, 2, true)} / ${fmt(p.rapm_adj, 2, true)}`, valCls(p.rapm_adj)],
        ["L-VPM (/100R)", fmt(p.l_vpm, 2, true), valCls(p.l_vpm)],
        [`FC (${p.fc_n}) / FC%T`, `${fmt(p.fc_share, 1)}% (${fmt(p.fc_per_r, 2)}/R)`, ""],
        [`2nd (${p.sec_n}) / 2nd%T`, `${fmt(p.sec_pct, 1)}% (${fmt(p.sec_per_r, 2)}/R)`, ""],
        ["2nd-Eff (Non-Set, m=25)", fmt(p.sec_eff, 2, true), valCls(p.sec_eff)],
        ["2nd attack% (of 2nd)", `${fmt(p.sec_atk_pct, 1)}%`, ""],
        ["In-System% / Clean%", `${fmt(p.in_sys, 1)}% / ${fmt(p.clean, 1)}%`, ""],
        ["Err% / Carom%", `${fmt(p.err_pct, 1)}% / ${fmt(p.sc_pct, 1)}%`, ""],
        [`Blk-Neutral% / 7d (${p.rec_n})`, `${fmt(p.blk_neut_pct, 1)}% / ${fmt(p.rec_eff, 1, true)}`, ""],
        ["Overall VPM", fmt(p.vpm, 2, true), valCls(p.vpm)]
      ])}
      ${p.mmr_idx >= 0 ? `<button id="r-l-open-prof" type="button" class="btn btn-sm btn-primary" style="margin-top:auto;">Open full profile</button>` : ""}`;
    const btn = document.getElementById("r-l-open-prof");
    if (btn) btn.onclick = () => openPlayerProfile(p.mmr_idx);

    const cols = [
      { k: "name", lbl: "Player", left: true, tip: "Player display name" },
      { k: "is_primary", lbl: "Role", left: true, tip: "Primary libero (>=35% non-spiker rallies or FC >= 1.3x attacks) vs Hybrid" },
      { k: "l_eff", lbl: "L-Eff", tip: "Composite Libero rating: 50% Two-Way OAA (m) + 50% Prior-Informed Def-RAPM" },
      { k: "sr_eff", lbl: "SR-OAA", tip: "Serve-Receive Outs Above Average (reach + phase pass quality)" },
      { k: "dig_eff", lbl: "Dig-OAA", tip: "Floor Dig Outs Above Average (reach + dig quality off attacks/tips/dumps/blocks)" },
      { k: "cov_oaa", lbl: "Cov-OAA", tip: "Saves Above Expected: team survival credit from preventing untouched kills/aces" },
      { k: "rapm_adj", lbl: "L-RAPM", tip: "Opponent- and setter-adjusted non-block Defensive Survival RAPM centered on Two-Way OAA" },
      { k: "fc_n", lbl: "FC", tip: "Total cross-net non-block first contacts" },
      { k: "sec_pct", lbl: "2nd%T", tip: "Share of touches taken as the team's second contact (distributor / 2nd-touch attack duty)" },
      { k: "sec_n", lbl: "2nd", tip: "Total second contacts taken as a non-setter" },
      { k: "sec_eff", lbl: "2nd-Eff", tip: "Second-touch delivery & attack value vs non-setter baseline (pts / 100 2nd, m=25)" },
      { k: "in_sys", lbl: "InSys%", tip: "Share of passes leading to clean attack/dump (G3)" },
      { k: "clean", lbl: "Clean%", tip: "Passes avoiding terminal error or carom; shanks are graded by outcome" },
      { k: "sc_pct", lbl: "Carom%", tip: "Carom rate on first contacts" },
      { k: "vpm", lbl: "VPM", tip: "Overall Volleyball Plus-Minus" }
    ];
    renderRoleTable("r-libero-tbl-head", "r-libero-tbl-body", list, cols, state.rLSort, state.rLSel,
      k => { state.rLSort = { key: k, dir: state.rLSort.key === k ? -state.rLSort.dir : (k === "name" ? 1 : -1) }; resetRoleTblLimit("r-libero-tbl-body"); renderLiberoTab(); },
      idx => { state.rLSel = idx; renderLiberoTab(); },
      r => `
        <td class="left"><b>${esc(r.name)}</b>${r.qualified ? "" : ' <span class="muted">(unq)</span>'}</td>
        <td class="left">${r.is_primary ? "Primary" : "Hybrid"}</td>
        <td class="right ${valCls(r.l_eff)}"><b>${fmt(r.l_eff, 2, true)}</b></td>
        <td class="right ${valCls(r.sr_eff)}">${fmt(r.sr_eff, 2, true)}</td>
        <td class="right ${valCls(r.dig_eff)}">${fmt(r.dig_eff, 2, true)}</td>
        <td class="right ${valCls(r.cov_oaa)}">${fmt(r.cov_oaa, 2, true)}</td>
        <td class="right ${valCls(r.rapm_adj)}">${fmt(r.rapm_adj, 2, true)}</td>
        <td class="right">${r.fc_n}</td>
        <td class="right">${fmt(r.sec_pct, 1)}%</td>
        <td class="right">${r.sec_n}</td>
        <td class="right ${valCls(r.sec_eff)}">${fmt(r.sec_eff, 2, true)}</td>
        <td class="right">${fmt(r.in_sys, 1)}%</td>
        <td class="right">${fmt(r.clean, 1)}%</td>
        <td class="right">${fmt(r.sc_pct, 1)}%</td>
        <td class="right">${fmt(r.vpm, 2, true)}</td>`,
      r => (state.rLDimLow && r.low_conf ? "is-low-conf" : ""),
      renderLiberoTab);

    renderRoleHBar("r-pass-ladder-svg", ROLES.pass_ladder, 100,
      r => r[2] >= 55 ? "var(--pos)" : (r[2] >= 45 ? "var(--chart-1)" : (r[2] > 5 ? "var(--warn)" : "var(--neg)")),
      r => `${r[2].toFixed(1)}% (${r[1]})`);
    const libRel = ROLES.rel.filter(r => r[4] === "lib" || r[0].includes("FC") || r[0].includes("Old Pass-Grade"));
    renderRoleHBar("r-lib-rel-svg", libRel, 0.95,
      r => r[4] === "lib" ? "var(--chart-1)" : "var(--chart-4)",
      r => `SB ${r[2].toFixed(3)} (n=${r[3]})`);
  }

  // Event wiring for Spiker / Setter / Libero tabs
  const renderSpikerRaf = rafThrottle(renderSpikerTab);
  const renderSpikerSearch = debounce(() => { resetRoleTblLimit("r-spiker-tbl-body"); renderSpikerTab(); }, 150);
  document.getElementById("r-k-m-slider").addEventListener("input", e => { state.rKM = Number(e.target.value); document.getElementById("r-k-m-val").textContent = state.rKM; renderSpikerRaf(); });
  document.getElementById("r-k-primary-only").addEventListener("change", e => { state.rKPrimary = e.target.checked; resetRoleTblLimit("r-spiker-tbl-body"); renderSpikerTab(); });
  const kUnqEl = document.getElementById("r-k-show-unqual");
  kUnqEl.checked = state.rKUnqual;
  kUnqEl.addEventListener("change", e => { state.rKUnqual = e.target.checked; resetRoleTblLimit("r-spiker-tbl-body"); renderSpikerTab(); });
  document.getElementById("r-k-err-bars").addEventListener("change", e => { state.rKErr = e.target.checked; renderSpikerTab(); });
  document.getElementById("r-k-dim-low").addEventListener("change", e => { state.rKDimLow = e.target.checked; renderSpikerTab(); });
  document.getElementById("r-k-recent").addEventListener("change", e => { state.rKRecent = e.target.checked; resetRoleTblLimit("r-spiker-tbl-body"); renderSpikerTab(); });
  document.getElementById("r-k-search").addEventListener("input", e => { state.rKSearch = e.target.value; renderSpikerSearch(); });
  const setSpkMode = mode => {
    state.rKMode = mode;
    [["r-spk-mode-load", "load"], ["r-spk-mode-hit", "hit"], ["r-spk-mode-arch", "arch"]].forEach(([id, m]) => {
      const b = document.getElementById(id);
      if (!b) return;
      b.classList.toggle("is-active", m === mode);
      b.setAttribute("aria-pressed", m === mode ? "true" : "false");
    });
    renderSpikerTab();
  };
  document.getElementById("r-spk-mode-load").addEventListener("click", () => setSpkMode("load"));
  document.getElementById("r-spk-mode-hit").addEventListener("click", () => setSpkMode("hit"));
  document.getElementById("r-spk-mode-arch").addEventListener("click", () => setSpkMode("arch"));

  const renderSetterSearch = debounce(() => { resetRoleTblLimit("r-setter-tbl-body"); renderSetterTab(); }, 150);
  document.getElementById("r-s-primary-only").addEventListener("change", e => { state.rSPrimary = e.target.checked; resetRoleTblLimit("r-setter-tbl-body"); renderSetterTab(); });
  const sUnqEl = document.getElementById("r-s-show-unqual");
  sUnqEl.checked = state.rSUnqual;
  sUnqEl.addEventListener("change", e => { state.rSUnqual = e.target.checked; resetRoleTblLimit("r-setter-tbl-body"); renderSetterTab(); });
  document.getElementById("r-s-err-bars").addEventListener("change", e => { state.rSErr = e.target.checked; renderSetterTab(); });
  document.getElementById("r-s-dim-low").addEventListener("change", e => { state.rSDimLow = e.target.checked; renderSetterTab(); });
  document.getElementById("r-s-search").addEventListener("input", e => { state.rSSearch = e.target.value; renderSetterSearch(); });

  const renderLiberoRaf = rafThrottle(renderLiberoTab);
  const renderLiberoSearch = debounce(() => { resetRoleTblLimit("r-libero-tbl-body"); renderLiberoTab(); }, 150);
  document.getElementById("r-l-m-slider").addEventListener("input", e => { state.rLM = Number(e.target.value); document.getElementById("r-l-m-val").textContent = state.rLM; renderLiberoRaf(); });
  document.getElementById("r-l-primary-only").addEventListener("change", e => { state.rLPrimary = e.target.checked; resetRoleTblLimit("r-libero-tbl-body"); renderLiberoTab(); });
  const lUnqEl = document.getElementById("r-l-show-unqual");
  lUnqEl.checked = state.rLUnqual;
  lUnqEl.addEventListener("change", e => { state.rLUnqual = e.target.checked; resetRoleTblLimit("r-libero-tbl-body"); renderLiberoTab(); });
  document.getElementById("r-l-err-bars").addEventListener("change", e => { state.rLErr = e.target.checked; renderLiberoTab(); });
  document.getElementById("r-l-dim-low").addEventListener("change", e => { state.rLDimLow = e.target.checked; renderLiberoTab(); });
  document.getElementById("r-l-recent").addEventListener("change", e => { state.rLRecent = e.target.checked; resetRoleTblLimit("r-libero-tbl-body"); renderLiberoTab(); });
  document.getElementById("r-l-search").addEventListener("input", e => { state.rLSearch = e.target.value; renderLiberoSearch(); });
  const setLibMode = mode => {
    state.rLMode = mode;
    [["r-lib-mode-sr", "sr_dig"], ["r-lib-mode-load", "load"], ["r-lib-mode-second", "second"]].forEach(([id, m]) => {
      const b = document.getElementById(id);
      if (!b) return;
      b.classList.toggle("is-active", m === mode);
      b.setAttribute("aria-pressed", m === mode ? "true" : "false");
    });
    renderLiberoTab();
  };
  document.getElementById("r-lib-mode-sr").addEventListener("click", () => setLibMode("sr_dig"));
  document.getElementById("r-lib-mode-load").addEventListener("click", () => setLibMode("load"));
  document.getElementById("r-lib-mode-second").addEventListener("click", () => setLibMode("second"));
