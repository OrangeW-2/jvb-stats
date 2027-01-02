  // MATCH RECAP MODAL (Simple true box score default + Advanced full table)
  const matchModalEl = document.getElementById("match-modal");
  const closeMatchBtn = document.getElementById("close-match-modal");
  const matchCopyBtn = document.getElementById("match-copy-link");

  const MR_IC = {
    trophySm: '<svg class="mr-ic mr-ic-sm" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 9H4.5a2.5 2.5 0 0 1 0-5H6"/><path d="M18 9h1.5a2.5 2.5 0 0 0 0-5H18"/><path d="M4 22h16"/><path d="M18 2H6v7a6 6 0 0 0 12 0V2Z"/></svg>',
    zap: '<svg class="mr-ic mr-ic-sm" viewBox="0 0 24 24" aria-hidden="true"><path d="M13 2 3 14h9l-1 8 10-12h-9l1-8z"/></svg>',
    spkSm: '<svg class="mr-ic mr-ic-sm" viewBox="0 0 24 24" aria-hidden="true"><path d="M5 5l14 14"/><path d="M19 9v10H9"/></svg>',
    setSm: '<svg class="mr-ic mr-ic-sm" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 17c3-9 13-9 16 0"/><path d="M12 4v4"/><path d="M9.5 6.5 12 4l2.5 2.5"/></svg>',
    libSm: '<svg class="mr-ic mr-ic-sm" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3l7 3v5c0 5-3.5 8.5-7 10-3.5-1.5-7-5-7-10V6l7-3z"/></svg>',
    blkSm: '<svg class="mr-ic mr-ic-sm" viewBox="0 0 24 24" aria-hidden="true"><rect x="4" y="4" width="6" height="16" rx="2"/><rect x="14" y="4" width="6" height="16" rx="2"/></svg>',
  };

  const MR_ROLE_ORDER = { set: 0, spk: 1, lib: 2 };
  const MR_UPSET_MMR_GAP = 25;
  const MR_SMALL_2T_N = 10;
  const MR_EP_CATS = [
    { key: "atk", label: "Attacks" },
    { key: "t2", label: "2nd-touch" },
    { key: "set", label: "Sets" },
    { key: "blk", label: "Blocks" },
    { key: "srv", label: "Serves" },
    { key: "def", label: "Pass & dig" },
    { key: "oth", label: "Other" },
  ];
  const MR_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const mrUi = { mode: "simple", group: "team", showSubs: false };
  let mrEpaTipEl = null;
  let mrEpaTipActive = null;

  function mrHideEpaTip() {
    if (mrEpaTipEl) mrEpaTipEl.classList.add("hidden");
    mrEpaTipActive = null;
  }

  function mrEnsureEpaTip() {
    if (mrEpaTipEl) return mrEpaTipEl;
    mrEpaTipEl = document.createElement("div");
    mrEpaTipEl.id = "mr-epa-tip";
    mrEpaTipEl.className = "mr-epa-tip hidden";
    mrEpaTipEl.setAttribute("role", "tooltip");
    document.body.appendChild(mrEpaTipEl);
    return mrEpaTipEl;
  }

  function mrEpDetail(catIdx, n, it) {
    const bx = it.bx, r = it.raw;
    const parts = [];
    if (catIdx === 0 && bx) {
      if (bx[1] === n) {
        if (bx[0]) parts.push(`${bx[0]} kill${bx[0] === 1 ? "" : "s"}`);
        if (bx[2]) {
          const wh = bx.length > 24 ? (bx[24] || 0) : 0;
          parts.push(`${bx[2]} err${wh ? ` (${wh} whiff)` : ""}`);
        }
        if (bx[3]) parts.push(`${bx[3]} stuffed`);
      } else if (bx[1] === 0 && (bx[7] || 0) > 0) {
        parts.push(`${bx[7]} kill${bx[7] === 1 ? "" : "s"}`);
      }
    } else if (catIdx === 1 && bx && bx[5] === n) {
      if (bx[4]) parts.push(`${bx[4]} kill${bx[4] === 1 ? "" : "s"}`);
      if (bx[6]) parts.push(`${bx[6]} err/stuffed`);
    } else if (catIdx === 2) {
      const astN = (bx && bx.length >= 24 && bx[21] === n)
        ? (bx[22] || 0)
        : ((r.length > 17 && (r[8] || 0) > 0) ? (r[16] || 0) : 0);
      if (astN > 0) parts.push(`${astN} ast`);
      if (bx && (bx[18] || 0) > 0) parts.push(`${bx[18]} err`);
    } else if (catIdx === 3 && bx && bx[9] === n) {
      if (bx[8]) parts.push(`${bx[8]} stuff${bx[8] === 1 ? "" : "s"}`);
    } else if (catIdx === 4 && bx && bx[11] === n) {
      if (bx[10]) parts.push(`${bx[10]} ace${bx[10] === 1 ? "" : "s"}`);
      if (bx[12]) parts.push(`${bx[12]} missed`);
    } else if (catIdx === 5 && bx && (bx[15] === n || (bx.length > 25 && bx[15] + (bx[25] || 0) === n) || (bx.length > 25 && (bx[25] || 0) > 0))) {
      if (bx[13]) parts.push(`${bx[13]} rcv`);
      if (bx[14]) parts.push(`${bx[14]} dig`);
      if (bx[16]) parts.push(`${bx[16]} lost`);
      if (bx.length > 20 && bx[20]) parts.push(`${bx[20]} open drop${bx[20] === 1 ? "" : "s"}`);
      if (bx.length > 25 && bx[25]) parts.push(`${bx[25]} dropped ball${bx[25] === 1 ? "" : "s"}`);
    }
    return parts.join(" · ");
  }

  function mrEpaTipHtml(it) {
    const ep = it.ep;
    const rows = [];
    for (let i = 0; i < MR_EP_CATS.length; i++) {
      const n = Number(ep[7 + i] || 0);
      if (n <= 0) continue;
      rows.push({ idx: i, label: MR_EP_CATS[i].label, val: Number(ep[i] || 0), n, detail: mrEpDetail(i, n, it) });
    }
    rows.sort((a, b) => (b.val - a.val) || (b.n - a.n));
    const maxAbs = Math.max(0.5, ...rows.map(rw => Math.abs(rw.val)));
    const rowsHtml = rows.map(rw => {
      const pct = rw.val === 0 ? 0 : Math.min(50, Math.max(2, (Math.abs(rw.val) / maxAbs) * 50));
      const left = rw.val >= 0 ? 50 : 50 - pct;
      const bg = rw.val >= 0 ? "var(--pos)" : "var(--neg)";
      return `<div class="mr-et-row">
        <div class="mr-et-lbl">
          <span class="mr-et-name">${esc(rw.label)} <span class="mr-et-n">(${rw.n})</span></span>
          ${rw.detail ? `<span class="mr-et-sub">${esc(rw.detail)}</span>` : ""}
        </div>
        <div class="mr-et-bar"><span class="mr-zero"></span><span class="mr-bfill" style="left:${left.toFixed(1)}%;width:${pct.toFixed(1)}%;background:${bg};"></span></div>
        <span class="mr-et-val ${mrSignedCls(rw.val)}">${fmt(rw.val, 2, true)}</span>
      </div>`;
    }).join("");
    return `<div class="mr-et-hdr">
        <div>
          <div class="mr-et-title">${esc(it.name)} · Match EPA</div>
          <div class="mr-et-desc">Points added vs. a typical play at this lobby level</div>
        </div>
        <b class="mr-et-total ${mrSignedCls(it.epa)}">${fmt(it.epa, 2, true)}</b>
      </div>
      <div class="mr-et-list">${rowsHtml}</div>`;
  }

  function mrPlaceEpaTip(anchorEl, tipEl) {
    const r = anchorEl.getBoundingClientRect();
    const tw = tipEl.offsetWidth || 280;
    const th = tipEl.offsetHeight || 180;
    const pad = 12, gap = 8;
    let left = r.left + (r.width - tw) / 2;
    left = Math.max(pad, Math.min(window.innerWidth - tw - pad, left));
    let top = r.bottom + gap;
    if (top + th > window.innerHeight - pad && r.top - th - gap >= pad) {
      top = r.top - th - gap;
    }
    top = Math.max(pad, Math.min(window.innerHeight - th - pad, top));
    tipEl.style.left = `${Math.round(left)}px`;
    tipEl.style.top = `${Math.round(top)}px`;
  }

  function mrShowEpaTip(anchorEl, it) {
    if (!it || !it.ep) return;
    const tip = mrEnsureEpaTip();
    tip.innerHTML = mrEpaTipHtml(it);
    tip.classList.remove("hidden");
    mrPlaceEpaTip(anchorEl, tip);
    mrEpaTipActive = anchorEl;
  }

  function mrBindEpaTips(root, itemsByIdx) {
    root.querySelectorAll("[data-epa-idx]").forEach(el => {
      const it = itemsByIdx[Number(el.dataset.epaIdx)];
      if (!it || !it.ep) return;
      el.addEventListener("pointerenter", e => {
        if (e.pointerType !== "touch") mrShowEpaTip(el, it);
      });
      el.addEventListener("pointerleave", e => {
        if (e.pointerType !== "touch" && mrEpaTipActive === el) mrHideEpaTip();
      });
      el.addEventListener("click", e => {
        if (!window.matchMedia || !window.matchMedia("(hover: none)").matches) return;
        e.stopPropagation();
        if (mrEpaTipActive === el) mrHideEpaTip();
        else mrShowEpaTip(el, it);
      });
    });
  }

  const MR_ROLE_KEYS = ["set", "spk", "lib"];
  // Empirical per-rally touch rates for (sets, swings, blocks, receives, digs, other_def).
  const MR_ROLE_RATES = [
    [0.75, 0.065, 0.030, 0.010, 0.028, 0.140],
    [0.080, 0.300, 0.026, 0.100, 0.065, 0.135],
    [0.060, 0.085, 0.004, 0.100, 0.125, 0.145],
  ];
  const MR_ROLE_LOG_RATES = MR_ROLE_RATES.map(row => row.map(v => Math.log(v)));
  const MR_ROLE_SUM_RATES = MR_ROLE_RATES.map(row => row.reduce((a, b) => a + b, 0));
  const MR_ROLE_TIE_EPS = 1e-12;

  function mrNumOrZero(val) {
    if (val === null || val === undefined || val === 0) return 0;
    const v = Number(val);
    if (!Number.isFinite(v)) throw new Error(`Non-finite match grade value: ${String(val)}`);
    return v;
  }

  function mrRoleFeats(r) {
    const ctx = (r.length > 21 && r[21] && typeof r[21] === "object") ? r[21] : null;
    const bx = (ctx && Array.isArray(ctx.bx)) ? ctx.bx : null;
    const ep = (ctx && Array.isArray(ctx.ep) && ctx.ep.length >= 14) ? ctx.ep : null;
    const setsEp = ep ? (mrNumOrZero(ep[9]) + mrNumOrZero(ep[8])) : 0;
    const setsBx = (bx && bx.length >= 24) ? (mrNumOrZero(bx[21]) + mrNumOrZero(bx[5])) : 0;
    const sets = Math.max(mrNumOrZero(r[8]), setsEp, setsBx);
    const swBx = (bx && bx.length > 1) ? mrNumOrZero(bx[1]) : 0;
    const swEp = ep ? mrNumOrZero(ep[7]) : 0;
    const sw = Math.max(mrNumOrZero(r[6]), swBx, swEp);
    const blk = Math.max(mrNumOrZero(r[12]), (bx && bx.length > 9) ? mrNumOrZero(bx[9]) : 0);
    const df = (bx && bx.length > 15) ? mrNumOrZero(bx[15]) : mrNumOrZero(r[10]);
    const rcv = (bx && bx.length > 13) ? mrNumOrZero(bx[13]) : 0;
    const dig = (bx && bx.length > 14) ? mrNumOrZero(bx[14]) : 0;
    const othDef = Math.max(0, df - rcv - dig);
    const ral = Math.max(1, mrNumOrZero(r[3]));
    const tot = sets + sw + blk + df;
    return [sets, sw, blk, rcv, dig, othDef, ral, tot];
  }

  function mrPlayerRoleLL(f) {
    const [sets, sw, blk, rcv, dig, othDef, ral] = f;
    return MR_ROLE_LOG_RATES.map((lr, k) =>
      sets * lr[0] + sw * lr[1] + blk * lr[2] + rcv * lr[3] + dig * lr[4] + othDef * lr[5] - ral * MR_ROLE_SUM_RATES[k]
    );
  }

  function mrCoreFlags(grades, winSide, winTeam, loseTeam, mode) {
    const winSet = new Set(winTeam.filter(i => i >= 0));
    const loseSet = new Set(loseTeam.filter(i => i >= 0));
    const teamSize = mode === "5v5" ? 5 : 4;
    const maxRallies = grades.reduce((mx, r) => Math.max(mx, mrNumOrZero(r[3])), 0);
    const hasRosterMatch = grades.some(r => r[1] >= 0 && ((r[2] === winSide ? winSet : loseSet).has(r[1])));
    const totalPerSideCap = grades.length <= teamSize * 2;
    const rallyThresh = Math.max(10, maxRallies * 0.6);
    return grades.map(r => {
      const sideSet = r[2] === winSide ? winSet : loseSet;
      const inRoster = r[1] >= 0 && sideSet.has(r[1]);
      return totalPerSideCap || inRoster || (!hasRosterMatch && mrNumOrZero(r[3]) >= rallyThresh);
    });
  }

  function mrAssignSideRoles(sideRows, coreFlags, teamSize) {
    const n = sideRows.length;
    if (!n) return [];
    const feats = sideRows.map(mrRoleFeats);
    const lls = feats.map(mrPlayerRoleLL);
    const out = new Array(n).fill(null);
    let coreIdx = [];
    for (let i = 0; i < n; i++) {
      if (coreFlags[i]) coreIdx.push(i);
    }
    if (coreIdx.length > teamSize) {
      coreIdx.sort((a, b) => (feats[b][6] - feats[a][6]) || (feats[b][7] - feats[a][7]) || (a - b));
      coreIdx = coreIdx.slice(0, teamSize);
    }
    const mC = coreIdx.length;
    if (mC > 0) {
      const caps = [1, 2, Math.max(1, teamSize - 3)];
      let bestScore = -Infinity;
      let bestAssign = [];
      const cur = new Array(mC).fill(0);
      const dfs = (pos, c0, c1, c2, sc) => {
        if (pos === mC) {
          if (sc > bestScore + MR_ROLE_TIE_EPS) {
            bestScore = sc;
            bestAssign = cur.slice();
          }
          return;
        }
        const ll = lls[coreIdx[pos]];
        if (c0 < caps[0]) { cur[pos] = 0; dfs(pos + 1, c0 + 1, c1, c2, sc + ll[0]); }
        if (c1 < caps[1]) { cur[pos] = 1; dfs(pos + 1, c0, c1 + 1, c2, sc + ll[1]); }
        if (c2 < caps[2]) { cur[pos] = 2; dfs(pos + 1, c0, c1, c2 + 1, sc + ll[2]); }
      };
      dfs(0, 0, 0, 0, 0);
      for (let pos = 0; pos < mC; pos++) out[coreIdx[pos]] = MR_ROLE_KEYS[bestAssign[pos]];
    }
    for (let i = 0; i < n; i++) {
      if (out[i] === null) {
        const ll = lls[i];
        let bestK = 0, bestV = ll[0];
        for (let k = 1; k < 3; k++) {
          if (ll[k] > bestV + MR_ROLE_TIE_EPS) { bestV = ll[k]; bestK = k; }
        }
        out[i] = MR_ROLE_KEYS[bestK];
      }
    }
    return out;
  }

  function mrAssignMatchRoles(grades, winSide, winTeam, loseTeam, mode, preCoreFlags) {
    if (!grades || !grades.length) return [];
    const teamSize = mode === "5v5" ? 5 : 4;
    const coreFlags = preCoreFlags || mrCoreFlags(grades, winSide, winTeam, loseTeam, mode);
    const result = new Array(grades.length).fill(null);
    for (const side of [0, 1]) {
      const idxs = [];
      for (let i = 0; i < grades.length; i++) {
        if (grades[i][2] === side) idxs.push(i);
      }
      if (!idxs.length) continue;
      const sideRoles = mrAssignSideRoles(
        idxs.map(i => grades[i]),
        idxs.map(i => coreFlags[i]),
        teamSize
      );
      for (let j = 0; j < idxs.length; j++) result[idxs[j]] = sideRoles[j];
    }
    for (let i = 0; i < result.length; i++) {
      if (result[i] === null) throw new Error(`Invalid match grade side value ${String(grades[i][2])} at row ${i}`);
    }
    return result;
  }

  function mrAvgMmr(team) {
    const vals = team
      .filter(idx => idx >= 0 && mmrPlayers[idx] && Number.isFinite(mmrPlayers[idx].bt_mmr))
      .map(idx => mmrPlayers[idx].bt_mmr);
    return vals.length ? Math.round(vals.reduce((a, b) => a + b, 0) / vals.length) : null;
  }

  function mrShortDate(ts) {
    const mt = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(ts || ""));
    if (!mt) return String(ts || "");
    const mon = MR_MONTHS[Number(mt[2]) - 1];
    return mon ? `${mon} ${Number(mt[3])}` : `${mt[2]}-${mt[3]}`;
  }

  function mrSignedCls(v) {
    return v > 0 ? "pos" : (v < 0 ? "neg" : "muted");
  }

  function mrWeighted(rows, valIdx, cntIdx) {
    let sum = 0, n = 0;
    for (const r of rows) {
      const v = r[valIdx], c = r[cntIdx] || 0;
      if (v !== null && v !== undefined && c > 0) { sum += v * c; n += c; }
    }
    return n > 0 ? { v: sum / n, n } : null;
  }

  function mrBlCtx(r) {
    const ctx = (r.length > 21 && r[21] && typeof r[21] === "object") ? r[21] : null;
    return ctx && Array.isArray(ctx.bl) ? ctx.bl : null;
  }

  function mrHasBlk(r, blC) {
    if (r[11] === null || r[11] === undefined) return false;
    return (r[12] || 0) > 0 || !!(blC && ((blC[4] || 0) > 0 || (blC[6] || 0) > 0));
  }

  function mrBlockTotal(rows) {
    let sum = 0, n = 0, any = false;
    for (const r of rows) {
      if (mrHasBlk(r, mrBlCtx(r))) { sum += r[11]; n += (r[12] || 0); any = true; }
    }
    return any ? { v: sum, n } : null;
  }

  function mrParseRows(grades, winSide, winTeam, loseTeam, mode) {
    const maxRallies = grades.reduce((mx, r) => Math.max(mx, r[3] || 0), 0);
    const coreFlags = mrCoreFlags(grades, winSide, winTeam, loseTeam, mode);
    const roles = mrAssignMatchRoles(grades, winSide, winTeam, loseTeam, mode, coreFlags);
    const items = grades.map((r, idx) => {
      const nm = safeName(r[0], "");
      const isWin = r[2] === winSide;
      const isCore = coreFlags[idx];
      const pMatch = r[1] < 0 ? players.find(p => p.name === nm) : null;
      const mmrVal = (r[1] >= 0 && mmrPlayers[r[1]] && Number.isFinite(mmrPlayers[r[1]].bt_mmr))
        ? Math.round(mmrPlayers[r[1]].bt_mmr) : null;
      const ctx = (r.length > 21 && r[21] && typeof r[21] === "object") ? r[21] : null;
      const ep = (ctx && Array.isArray(ctx.ep) && ctx.ep.length >= 14) ? ctx.ep : null;
      const isBl = isBlacklistedRow(r[1] >= 0 ? r[1] : pMatch);
      return {
        raw: r, ctx, bx: ctx && Array.isArray(ctx.bx) ? ctx.bx : null, ep,
        epIdx: 0,
        name: nm, mmrIdx: r[1], pbpIdx: pMatch ? pMatch.idx : -1,
        canClick: r[1] >= 0 || !!pMatch, mmr: mmrVal,
        isWin, isSub: !isCore, isBlacklisted: isBl, role: roles[idx],
        rallies: r[3] || 0, epa: Number(r[4] || 0), mvp: false,
      };
    });
    items.forEach((it, idx) => { it.epIdx = idx; });
    const winCore = items.filter(it => it.isWin && !it.isSub && !it.isBlacklisted).sort((a, b) => b.epa - a.epa);
    const winTop = winCore[0] || items.filter(it => it.isWin && !it.isBlacklisted).sort((a, b) => b.epa - a.epa)[0];
    if (winTop && winTop.epa > 0) winTop.mvp = true;
    const firstCtx = items.find(it => it.ctx && Array.isArray(it.ctx.tw))?.ctx || null;
    const teamWon = firstCtx ? { [0]: firstCtx.tw[0], [1]: firstCtx.tw[1] } : null;
    const teamDir = (firstCtx && Array.isArray(firstCtx.td)) ? { [0]: firstCtx.td[0], [1]: firstCtx.td[1] } : null;
    const teamErr = (firstCtx && Array.isArray(firstCtx.te)) ? { [0]: firstCtx.te[0], [1]: firstCtx.te[1] } : null;
    return { items, maxRallies, teamWon, teamDir, teamErr };
  }

  function mrByRole(a, b) {
    return (Number(a.isSub) - Number(b.isSub))
      || ((MR_ROLE_ORDER[a.role] ?? 9) - (MR_ROLE_ORDER[b.role] ?? 9))
      || (b.epa - a.epa);
  }

  function mrBarHtml(epa, scale) {
    const pct = epa === 0 ? 0 : Math.min(50, Math.max(2, (Math.abs(epa) / scale) * 50));
    const left = epa >= 0 ? 50 : 50 - pct;
    const bg = epa >= 0 ? "var(--pos)" : "var(--neg)";
    return `<div class="mr-bar"><span class="mr-zero"></span><span class="mr-bfill" style="left:${left.toFixed(1)}%;width:${pct.toFixed(1)}%;background:${bg};"></span></div>`;
  }

  // bx: 0=kill,1=att,2=att_err,3=stuffed,4=t2_kill,5=t2_n,6=t2_err,
  // 7=other_kill,8=stuff,9=blk,10=ace,11=srv,12=srv_err,13=rcv,14=dig,15=def,16=def_err,
  // 17=hit_err,18=set_err,19=other_err
  function mrPortraitChip(it) {
    if (it.isBlacklisted || typeof portraitHeadChipHtml !== "function") return "";
    const tgt = it.mmrIdx >= 0 ? it.mmrIdx : (it.pbpIdx >= 0 ? players[it.pbpIdx] : null);
    return tgt !== null ? portraitHeadChipHtml(tgt, "is-xs") : "";
  }
  function mrBlTag(it) {
    if (!it.isBlacklisted) return "";
    return blacklistTagHtml(it.mmrIdx >= 0 ? it.mmrIdx : (it.pbpIdx >= 0 ? players[it.pbpIdx] : null));
  }

  function mrSimpleRow(it, scale) {
    const r = it.raw, bx = it.bx;
    const attr = it.canClick ? ` class="mr-brow clickable" data-modal-mmr="${it.mmrIdx}" data-modal-pbp="${it.pbpIdx}" tabindex="0"` : ` class="mr-brow"`;
    const nameCell = `<td class="left"><div class="mr-bcell"><span class="mr-role-ic is-${it.role}">${MR_IC[it.role + "Sm"]}</span><span class="mr-bname${it.isBlacklisted ? " bl-name" : ""}">${esc(it.name)}</span>${mrBlTag(it)}${mrPortraitChip(it)}${it.mvp ? `<span class="mr-mvp-pill" title="Match MVP">mvp</span>` : ""}</div></td>`;
    const epaAttr = it.ep ? ` class="mr-epa-trig" data-epa-idx="${it.epIdx}"` : ` title="${esc(`Match EPA: ${fmt(it.epa, 2, true)}`)}"`;
    const epaCell = `<td${epaAttr}><div class="mr-bepa"><span class="mr-bepa-val ${mrSignedCls(it.epa)}">${fmt(it.epa, 2, true)}</span>${mrBarHtml(it.epa, scale)}</div></td>`;
    if (!bx) {
      return `<tr${attr}>${nameCell}${epaCell}<td class="mr-dash">-</td><td class="mr-dash">-</td><td class="mr-dash">-</td><td class="mr-dash">-</td><td class="mr-dash">-</td><td class="mr-dash">-</td></tr>`;
    }
    const pts = bx[0] + bx[4] + bx[7] + bx[8] + bx[10];
    const pParts = [];
    if (bx[0]) pParts.push(`${bx[0]} kill${bx[0] === 1 ? "" : "s"}`);
    if (bx[4]) pParts.push(`${bx[4]} 2T kill${bx[4] === 1 ? "" : "s"}`);
    if (bx[7]) pParts.push(`${bx[7]} other kill${bx[7] === 1 ? "" : "s"}`);
    if (bx[8]) pParts.push(`${bx[8]} stuff${bx[8] === 1 ? "" : "s"}`);
    if (bx[10]) pParts.push(`${bx[10]} ace${bx[10] === 1 ? "" : "s"}`);
    if (bx[11] > 0) pParts.push(`${bx[12]} srv err / ${bx[11]} srv`);
    const ptsCell = `<td class="${pts ? "mr-bpts" : "mr-dash"}"${pParts.length ? ` title="${esc(pParts.join(" · "))}"` : ""}>${pts}</td>`;

    let errCell = `<td class="mr-dash">-</td>`;
    if (bx.length >= 20) {
      const eSrv = bx[12] || 0, eHit = bx[17] || 0, eSet = bx[18] || 0, eOth = bx[19] || 0;
      const eWhiff = (bx.length > 24 ? bx[24] : 0) || 0;
      const eDrop = (bx.length > 25 ? bx[25] : 0) || 0;
      const totErr = eSrv + eHit + eSet + eOth + eDrop;
      const eParts = [];
      if (eHit) eParts.push(`${eHit} hit${eHit === 1 ? "" : "s"} out/net${eWhiff ? ` (${eWhiff} whiff)` : ""}`);
      if (eSrv) eParts.push(`${eSrv} bad srv${eSrv === 1 ? "" : "s"}`);
      if (eSet) eParts.push(`${eSet} set drop/fault${eSet === 1 ? "" : "s"}`);
      if (eDrop) eParts.push(`${eDrop} dropped ball${eDrop === 1 ? "" : "s"}`);
      if (eOth) eParts.push(`${eOth} other fault${eOth === 1 ? "" : "s"}`);
      const errTip = totErr ? eParts.join(" · ") : "0 self-inflicted errors";
      errCell = `<td class="${totErr ? "mr-berr" : "mr-dash"}" title="${esc(errTip)}">${totErr}</td>`;
    }

    let atkCell = `<td class="mr-dash">-</td>`;
    const whTag = (bx.length > 24 && bx[24]) ? ` (${bx[24]} whiff)` : "";
    if (bx[5] > 0 && bx[1] > 0) {
      const totK = bx[0] + bx[4], totA = bx[1] + bx[5];
      const tip = `2nd-touch: ${bx[4]}/${bx[5]} (${bx[6]} err/stuffed) · swings: ${bx[0]}/${bx[1]} (${bx[2]} err${whTag} · ${bx[3]} stuffed)`;
      atkCell = `<td title="${esc(tip)}"><span class="mr-bval">${totK}</span><span class="mr-bden">/${totA}</span></td>`;
    } else if (bx[5] > 0) {
      const tip = `2nd-touch: ${bx[4]} kill${bx[4] === 1 ? "" : "s"} / ${bx[5]} plays · ${bx[6]} err/stuffed`;
      atkCell = `<td title="${esc(tip)}"><span class="mr-btag">2T</span><span class="mr-bval">${bx[4]}</span><span class="mr-bden">/${bx[5]}</span></td>`;
    } else if (bx[1] > 0) {
      const tip = `${bx[0]} kill${bx[0] === 1 ? "" : "s"} / ${bx[1]} swings · ${bx[2]} err${whTag} · ${bx[3]} stuffed`;
      atkCell = `<td title="${esc(tip)}"><span class="mr-bval">${bx[0]}</span><span class="mr-bden">/${bx[1]}</span></td>`;
    } else if (it.ep && (it.ep[7] || 0) > 0) {
      const legA = it.ep[7], legK = bx[7] || 0;
      const tip = `${legK} kill${legK === 1 ? "" : "s"} / ${legA} swings`;
      atkCell = `<td title="${esc(tip)}"><span class="mr-bval">${legK}</span><span class="mr-bden">/${legA}</span></td>`;
    }

    const blC = it.ctx && Array.isArray(it.ctx.bl) ? it.ctx.bl : null;
    const blMissParts = [];
    if (blC && (blC[4] || 0) > 0) blMissParts.push(`${blC[4]} near drop${blC[4] === 1 ? "" : "s"}`);
    const blkCell = bx[9] > 0
      ? `<td title="${esc(`${bx[8]} stuff${bx[8] === 1 ? "" : "s"} · ${bx[9]} block touch${bx[9] === 1 ? "" : "es"}${blMissParts.length ? ` · ${blMissParts.join(" · ")}` : ""}`)}"><span class="mr-bval">${bx[8]}</span><span class="mr-bden">/${bx[9]}</span></td>`
      : `<td class="mr-dash">-</td>`;

    let setCell = `<td class="mr-dash">-</td>`;
    if (bx.length >= 24) {
      const setN = bx[21] || 0, astN = bx[22] || 0, tmaN = bx[23] || 0;
      if (setN > 0) {
        const tip = `${setN} set${setN === 1 ? "" : "s"} · ${astN}/${tmaN} assists`;
        setCell = `<td title="${esc(tip)}"><span class="mr-bval">${setN}</span> <span class="mr-bden">· ${astN} ast</span></td>`;
      }
    } else {
      const hasSetSub = r.length > 17 && r[17] !== undefined;
      const pureN = hasSetSub ? Math.max(0, (r[8] || 0) - (r[15] || 0)) : 0;
      if (pureN > 0) {
        setCell = `<td title="${esc(`${pureN} pure sets · ${r[16]}/${r[17]} assists`)}"><span class="mr-bval">${pureN}</span> <span class="mr-bden">· ${r[16]} ast</span></td>`;
      } else if (it.ep && (it.ep[9] || 0) > 0) {
        const epSetN = it.ep[9];
        setCell = `<td title="${esc(`${epSetN} set${epSetN === 1 ? "" : "s"}`)}"><span class="mr-bval">${epSetN}</span></td>`;
      }
    }

    const hasSc = r.length > 19 && r[18] !== null && r[18] !== undefined && r[19] !== null && r[19] !== undefined;
    const openDropTxt = (bx.length > 20 && bx[20]) ? ` · ${bx[20]} open drop${bx[20] === 1 ? "" : "s"}` : "";
    const dropBlameTxt = (bx.length > 25 && bx[25]) ? ` · ${bx[25]} dropped ball${bx[25] === 1 ? "" : "s"}` : "";
    const defTip = `${bx[13]} rcv · ${bx[14]} dig · ${bx[16]} lost${openDropTxt}${dropBlameTxt}${hasSc ? ` · ${fmt(r[19], 1)} missed` : ""}`;
    const defCell = (bx[15] > 0 || (bx.length > 25 && bx[25] > 0))
      ? `<td title="${esc(defTip)}"><span class="mr-bval">${bx[15]}</span></td>`
      : `<td class="mr-dash">-</td>`;

    return `<tr${attr}>${nameCell}${epaCell}${ptsCell}${errCell}${atkCell}${blkCell}${setCell}${defCell}</tr>`;
  }

  function mrAdvRow(it, scale) {
    const r = it.raw, sctx = it.ctx;
    const spC = sctx && sctx.sp ? sctx.sp : null;
    const spTip = spC
      ? `vs block ${spC[2] + spC[3]}/${spC[0]} (open ${spC[1]}, solo ${spC[2]}, dbl ${spC[3]})${spC[4] !== null ? ` · med ${fmt(spC[4], 1)} m/s` : ""}${spC[5] !== null ? ` · hit ${fmt(spC[5], 2)}m` : ""}`
      : "";
    const spk = (r[5] !== null && r[5] !== undefined)
      ? `<span${spTip ? ` title="${esc(spTip)}"` : ""}><span class="mr-vmain ${mrSignedCls(r[5])}">${fmt(r[5], 1, true)}</span><span class="mr-vn">(${r[6]})</span></span>`
      : '<span class="mr-dash">-</span>';

    const hasSetSub = r.length > 17 && r[17] !== undefined;
    const pureN = hasSetSub ? Math.max(0, (r[8] || 0) - (r[15] || 0)) : 0;
    const t2N = hasSetSub ? (r[15] || 0) : 0;
    const t2Small = t2N > 0 && t2N < MR_SMALL_2T_N && r[14] !== null;
    const t2Pts = t2N > 0 && r[14] !== null ? (r[14] * t2N) / 100 : null;
    const stC = sctx && sctx.st ? sctx.st : null;
    const stExtraParts = [];
    if (stC && stC[0] !== null && stC[0] !== undefined) stExtraParts.push(`Tempo ${fmt(stC[0], 2)}s`);
    if (stC && stC.length >= 4) {
      const seParts = [];
      if (stC[1] > 0) seParts.push(`${stC[1]} spiker whiff${stC[1] === 1 ? "" : "s"}`);
      if (stC[2] > 0) seParts.push(`${stC[2]} bad set${stC[2] === 1 ? "" : "s"}`);
      if (stC[3] > 0) seParts.push(`${stC[3]} fault${stC[3] === 1 ? "" : "s"}`);
      if (seParts.length) stExtraParts.push(`Set errs: ${seParts.join(", ")}`);
    }
    const stExtra = stExtraParts.join(" · ");
    const t2TipPart = t2N > 0 && r[14] !== null
      ? `2T ${fmt(r[14], 1, true)} (${t2N}, ${fmt(t2Pts, 2, true)} pts total${t2Small ? ", small sample" : ""})`
      : `2T - (${t2N})`;
    const setTip = hasSetSub
      ? `Pure Set ${r[13] !== null ? fmt(r[13], 1, true) : "-"} (${pureN}) · ${t2TipPart} · ${r[16]}/${r[17]} assists${stExtra ? ` · ${stExtra}` : ""}`
      : stExtra;
    const setParts = [];
    if (pureN > 0 && r[13] !== null) setParts.push(`Pure <span class="${mrSignedCls(r[13])}">${fmt(r[13], 1, true)}</span> (${pureN})`);
    if (t2N > 0 && r[14] !== null) setParts.push(`2T <span class="${mrSignedCls(r[14])}${t2Small ? " mr-small-n" : ""}">${fmt(r[14], 1, true)}${t2Small ? "*" : ""}</span> (${t2N})`);
    const astLine = (hasSetSub && (r[17] || 0) > 0) ? `${r[16]}/${r[17]} assists` : "";
    const setSub = hasSetSub
      ? `${setParts.length ? `<span class="mr-vsub">${setParts.join(" · ")}</span>` : ""}${astLine ? `<span class="mr-vsub">${astLine}</span>` : ""}`
      : "";
    const set = (r[7] !== null && r[7] !== undefined)
      ? `<span${setTip ? ` title="${esc(setTip)}"` : ""}><span class="mr-vmain ${mrSignedCls(r[7])}">${fmt(r[7], 1, true)}</span><span class="mr-vn">(${r[8]})</span></span>${setSub}`
      : '<span class="mr-dash">-</span>';

    const hasSc = r.length > 19 && r[18] !== null && r[18] !== undefined;
    const hasTq = r.length > 20 && r[20] !== null && r[20] !== undefined;
    const scTip = hasSc
      ? `Combined defense (touch qual + own saves vs untouched drops in your zone, no credit for teammate rescues). ${hasTq ? `Touches only ${fmt(r[20], 1, true)} (${r[10]}) · ` : ""}Coverage ${fmt(r[18], 1, true)} · Est. untouched ${fmt(r[19], 1)}`
      : "";
    const lib = (r[9] !== null && r[9] !== undefined)
      ? `<span${scTip ? ` title="${esc(scTip)}"` : ""}><span class="mr-vmain ${mrSignedCls(r[9])}">${fmt(r[9], 1, true)}</span><span class="mr-vn">(${r[10]})</span></span>${hasSc ? `<span class="mr-vsub">${hasTq ? `T ${fmt(r[20], 1, true)} · ` : `SC ${fmt(r[18], 1, true)} · `}u ${fmt(r[19], 1)}</span>` : ""}`
      : '<span class="mr-dash">-</span>';

    const blC = sctx && sctx.bl ? sctx.bl : null;
    const blTipParts = [];
    if (blC) {
      if (blC[0] !== null && blC[0] !== undefined) blTipParts.push(`Speed-adjusted Block EPA (raw ${fmt(blC[0], 2, true)})`);
      else blTipParts.push("Block EPA (0 touches)");
      if (blC[1] !== null && blC[1] !== undefined) blTipParts.push(`med incoming ${fmt(blC[1], 1)} m/s`);
      if ((blC[4] || 0) > 0) blTipParts.push(`${blC[4]} near drop${blC[4] === 1 ? "" : "s"} (${fmt(blC[5] || 0, 2, true)})`);
      if (blC[3] > 0) blTipParts.push(`Team left ${blC[2]}/${blC[3]} (${Math.round((100 * blC[2]) / blC[3])}%) open`);
    }
    const blTip = blTipParts.join(" · ");
    const blSub = (blC && blC[3] > 0) ? `${Math.round((100 * blC[2]) / blC[3])}%o` : "";
    const blk = mrHasBlk(r, blC)
      ? `<span${blTip ? ` title="${esc(blTip)}"` : ""}><span class="mr-vmain ${mrSignedCls(r[11])}">${fmt(r[11], 2, true)}</span><span class="mr-vn">(${r[12] || 0})</span></span>${blSub ? `<span class="mr-vsub">${esc(blSub)}</span>` : ""}`
      : '<span class="mr-dash">-</span>';

    const subMeta = it.isSub ? `sub · ${it.rallies}r` : `${it.mmr !== null ? `${it.mmr} · ` : ""}${it.rallies}r`;
    const attr = it.canClick ? ` class="mr-arow clickable${it.isSub ? " is-sub" : ""}" data-modal-mmr="${it.mmrIdx}" data-modal-pbp="${it.pbpIdx}" tabindex="0"` : ` class="mr-arow${it.isSub ? " is-sub" : ""}"`;
    const epaAdvAttr = it.ep ? ` class="mr-epa-trig" data-epa-idx="${it.epIdx}"` : ` title="${esc(`Match EPA: ${fmt(it.epa, 2, true)}`)}"`;
    return `<tr${attr}>
      <td class="left"><div class="mr-aname">
        <span class="mr-role-ic is-${it.role}${it.isSub ? " is-sub" : ""}">${MR_IC[it.role + "Sm"]}</span>
        <div><span class="row" style="gap:5px;"><b${it.isBlacklisted ? ' class="bl-name"' : ""}>${esc(it.name)}</b>${mrBlTag(it)}${mrPortraitChip(it)}${it.mvp ? `<span class="mr-mvp-pill" title="Match MVP">mvp</span>` : ""}</span><span class="mr-vsub" style="margin-top:0;">${esc(subMeta)}</span></div>
      </div></td>
      <td${epaAdvAttr}><b class="${mrSignedCls(it.epa)}">${fmt(it.epa, 2, true)}</b></td>
      <td${epaAdvAttr}>${mrBarHtml(it.epa, scale)}</td>
      <td>${spk}</td><td>${set}</td><td>${lib}</td><td>${blk}</td>
    </tr>`;
  }

  function mrAdvFoot(rows, label) {
    const raw = rows.map(x => x.raw);
    const epa = rows.reduce((a, x) => a + x.epa, 0);
    const cell = (stat, d) => stat ? `<span class="${mrSignedCls(stat.v)}">${fmt(stat.v, d, true)}</span><span class="mr-vn">(${stat.n})</span>` : '<span class="mr-dash">-</span>';
    return `<tr class="mr-afoot">
      <td class="left">${esc(label)}</td>
      <td class="${mrSignedCls(epa)}">${fmt(epa, 2, true)}</td>
      <td></td>
      <td>${cell(mrWeighted(raw, 5, 6), 1)}</td>
      <td>${cell(mrWeighted(raw, 7, 8), 1)}</td>
      <td>${cell(mrWeighted(raw, 9, 10), 1)}</td>
      <td>${cell(mrBlockTotal(raw), 2)}</td>
    </tr>`;
  }

  function mrBindProfileLinks(root) {
    root.querySelectorAll("[data-modal-mmr]").forEach(el => {
      const mIdx = Number(el.dataset.modalMmr), pIdx = Number(el.dataset.modalPbp ?? -1);
      if (mIdx >= 0) {
        const act = e => { e.stopPropagation(); closeMatchModal({ skipUrl: true }); openSimplePlayer(mIdx); };
        el.addEventListener("click", act);
        bindKeyActivate(el, act);
      } else if (pIdx >= 0) {
        const act = e => { e.stopPropagation(); closeMatchModal({ skipUrl: true }); openSimplePbpPlayer(pIdx); };
        el.addEventListener("click", act);
        bindKeyActivate(el, act);
      }
    });
  }

  function closeMatchModal(opts = {}) {
    mrHideEpaTip();
    state.openMatchIdx = -1;
    if (matchModalEl) closeModal(matchModalEl);
    if (!opts.skipUrl && typeof syncUrlState === "function") syncUrlState({ push: false });
  }

  function openMatchNotFound(rawMatch) {
    const body = document.getElementById("match-modal-body");
    if (!matchModalEl || !body) return;
    state.openMatchIdx = -1;
    delete matchModalEl.dataset.loadingMatch;
    mrSetHeaderState("", "", false);
    body.innerHTML = `<p class="muted">Match "${esc(String(rawMatch || ""))}" was not found in the current dataset.</p>`;
    openModal(matchModalEl, closeMatchBtn);
  }

  function mrSetHeaderState(metaText, tsTitle, showToggle) {
    const metaEl = document.getElementById("match-modal-meta");
    const segEl = document.getElementById("match-mode-switch");
    if (metaEl) {
      metaEl.textContent = metaText;
      if (tsTitle) metaEl.title = tsTitle;
      else metaEl.removeAttribute("title");
    }
    if (segEl) {
      segEl.classList.toggle("hidden", !showToggle);
      segEl.querySelectorAll("[data-mr-mode]").forEach(btn => {
        const active = btn.dataset.mrMode === mrUi.mode;
        btn.classList.toggle("is-active", active);
        btn.setAttribute("aria-selected", active ? "true" : "false");
      });
    }
  }

  function openMatchModal(matchIdx, opts = {}) {
    const body = document.getElementById("match-modal-body");
    if (!matchModalEl || !body) return;
    if (!Number.isInteger(matchIdx) || matchIdx < 0) return;
    if (!opts.preserveUi) {
      mrUi.mode = "simple";
      mrUi.group = "team";
      mrUi.showSubs = false;
    }
    state.openMatchIdx = matchIdx;
    matchModalEl.dataset.loadingMatch = String(matchIdx);
    const m = getMatchByIdx(matchIdx);
    if (IS_SPLIT_DATA && (!m || MATCH_GRADES[String(matchIdx)] === undefined)) {
      mrSetHeaderState("", "", false);
      body.innerHTML = `<p class="muted">Loading match recap...</p>`;
      openModal(matchModalEl, closeMatchBtn);
      ensureMatchData(matchIdx).then(() => {
        if (!matchModalEl.classList.contains("hidden") && matchModalEl.dataset.loadingMatch === String(matchIdx)) {
          openMatchModal(matchIdx, { skipUrl: !!opts.skipUrl, preserveUi: true });
        }
      }).catch(err => {
        if (!matchModalEl.classList.contains("hidden") && matchModalEl.dataset.loadingMatch === String(matchIdx)) {
          const msg = err && err.message ? err.message : String(err);
          body.innerHTML = `<p class="neg">Failed to load match recap (${esc(msg)}).</p><button type="button" class="btn btn-sm" id="match-modal-retry">Retry</button>`;
          const rBtn = document.getElementById("match-modal-retry");
          if (rBtn) rBtn.addEventListener("click", () => openMatchModal(matchIdx, { skipUrl: !!opts.skipUrl, preserveUi: true }));
        }
      });
      if (m && !opts.skipUrl && typeof syncUrlState === "function") syncUrlState({ push: false });
      return;
    }
    if (!m) {
      mrSetHeaderState("", "", false);
      body.innerHTML = `<p class="muted">Match data unavailable.</p>`;
      openModal(matchModalEl, closeMatchBtn);
      return;
    }

    const [ts, mode, stage, sa, sb, wA, tA, tB, isRanked] = m;
    const winTeam = wA ? tA : tB, loseTeam = wA ? tB : tA;
    const wScore = wA ? sa : sb, lScore = wA ? sb : sa;
    const winSide = wA ? 0 : 1, loseSide = 1 - winSide;
    const winLabel = teamPillLabel(winTeam, -1);
    const loseLabel = teamPillLabel(loseTeam, -1);
    const winAvg = mrAvgMmr(winTeam), loseAvg = mrAvgMmr(loseTeam);
    const isUpset = winAvg !== null && loseAvg !== null && (loseAvg - winAvg) >= MR_UPSET_MMR_GAP;
    const upsetTip = isUpset ? `Underdog win: ${loseAvg - winAvg} avg rating lower` : "";
    const metaParts = [mode, stage, mrShortDate(ts)];
    if (isRanked) metaParts.unshift("ranked");

    const heroHtml = `<div class="mr-hero">
      <div class="mr-team">
        <div class="mr-tname is-win">${esc(winLabel)}</div>
        <div class="mr-tsub">${winAvg !== null ? `${winAvg} avg` : "Win"}</div>
      </div>
      <div class="mr-score-col">
        <div class="mr-score"><span class="is-win">${wScore}</span><span class="mr-sep">-</span><span>${lScore}</span></div>
        ${isUpset ? `<div class="mr-upset" title="${esc(upsetTip)}">${MR_IC.zap}<span>Upset</span></div>` : ""}
      </div>
      <div class="mr-team is-right">
        <div class="mr-tname is-loss">${esc(loseLabel)}</div>
        <div class="mr-tsub">${loseAvg !== null ? `${loseAvg} avg` : "Loss"}</div>
      </div>
    </div>`;

    const grades = MATCH_GRADES[String(matchIdx)];
    if (!grades || !grades.length) {
      mrSetHeaderState(metaParts.join(" · "), ts, false);
      const rosterLinks = team => team.map(idx => idx < 0
        ? `<span class="muted" style="font-size:var(--text-sm);">[CPU]</span>`
        : `<button type="button" class="quick-link" data-modal-mmr="${idx}">${esc(mmrPlayers[idx].name)} <span class="muted tabnum" style="font-weight:600;">(${Math.round(mmrPlayers[idx].bt_mmr)})</span></button>`
      ).join("");
      body.innerHTML = `<div class="mr-simple">${heroHtml}
        <div class="mr-nopbp-grid">
          <div><div class="mr-lhdr is-win">${MR_IC.trophySm} ${esc(winLabel)}</div><div class="mr-nopbp-list">${rosterLinks(winTeam)}</div></div>
          <div><div class="mr-lhdr is-loss">${esc(loseLabel)}</div><div class="mr-nopbp-list">${rosterLinks(loseTeam)}</div></div>
        </div>
        <p class="mr-nopbp-note">Play-by-play player breakdown was not recorded for this match.</p>
      </div>`;
      mrBindProfileLinks(body);
      openModal(matchModalEl, closeMatchBtn);
      if (!opts.skipUrl && typeof syncUrlState === "function") syncUrlState({ push: false });
      return;
    }

    mrSetHeaderState(metaParts.join(" · "), ts, true);
    const { items, teamWon, teamDir, teamErr } = mrParseRows(grades, winSide, winTeam, loseTeam, mode);
    const maxAbsEpa = Math.max(3.0, ...items.map(it => Math.abs(it.epa)));
    const allWin = items.filter(it => it.isWin);
    const allLoss = items.filter(it => !it.isWin);
    const coreWin = allWin.filter(it => !it.isSub).sort(mrByRole);
    const coreLoss = allLoss.filter(it => !it.isSub).sort(mrByRole);
    const winSubs = allWin.filter(it => it.isSub).length;
    const loseSubs = allLoss.filter(it => it.isSub).length;
    const subCount = winSubs + loseSubs;
    const winCpu = winTeam.filter(i => i < 0).length;
    const loseCpu = loseTeam.filter(i => i < 0).length;
    const scaleTxt = fmt(maxAbsEpa, 1);

    const bandStat = (side, sideSubs, oppSubs, sideCpu, oppCpu) => {
      if (!teamWon || teamWon[side] === undefined || teamWon[side] === null) return "";
      const won = Number(teamWon[side] || 0);
      const inclNote = (hasS, hasC) => (hasS && hasC) ? " (incl. fill-ins & CPUs)" : (hasS ? " (incl. fill-ins)" : (hasC ? " (incl. CPUs)" : ""));
      if (teamErr) {
        const ownErr = Number(teamErr[side] || 0), oppErr = Number(teamErr[1 - side] || 0);
        if (won === 0 && ownErr === 0) return "";
        const earned = Math.max(0, won - oppErr);
        const ownNote = inclNote(sideSubs > 0, sideCpu > 0);
        const oppNote = inclNote(oppSubs > 0, oppCpu > 0);
        const tip = `${earned} earned on plays${ownNote} · ${oppErr} from opponent errors${oppNote} · ${ownErr} own errors made${ownNote}`;
        return `<span class="mr-band-stat" title="${esc(tip)}">${earned} / ${won} earned · ${ownErr} err</span>`;
      }
      if (!won || !teamDir) return "";
      const dir = Number(teamDir[side] || 0), oppErr = Math.max(0, won - dir);
      const tip = `${dir} from kills, 2T, blocks & aces${inclNote(sideSubs > 0, sideCpu > 0)} · ${oppErr} from opponent errors`;
      return `<span class="mr-band-stat" title="${esc(tip)}">${dir} / ${won} on plays</span>`;
    };
    const cpuBox = n => n > 0 ? Array.from({ length: n }, () => `<tr class="mr-brow"><td class="left"><div class="mr-bcell"><span class="mr-role-ic is-sub mr-role-cpu">—</span><span class="muted">[CPU]</span></div></td><td class="mr-dash">-</td><td class="mr-dash">-</td><td class="mr-dash">-</td><td class="mr-dash">-</td><td class="mr-dash">-</td><td class="mr-dash">-</td><td class="mr-dash">-</td></tr>`).join("") : "";
    const cpuAdv = n => n > 0 ? Array.from({ length: n }, () => `<tr class="mr-arow is-sub"><td class="left"><div class="mr-aname"><span class="mr-role-ic is-sub mr-role-cpu">—</span><div><span class="muted">[CPU]</span></div></div></td><td class="muted">-</td><td></td><td class="mr-dash">-</td><td class="mr-dash">-</td><td class="mr-dash">-</td><td class="mr-dash">-</td></tr>`).join("") : "";

    const subHintParts = [];
    if (winSubs) subHintParts.push(`+${winSubs} on ${winLabel}`);
    if (loseSubs) subHintParts.push(`+${loseSubs} on ${loseLabel}`);
    const footText = subCount > 0
      ? `Hover any stat for breakdown · ${subHintParts.join(", ")} in Advanced`
      : "Hover any stat for breakdown";

    body.innerHTML = `
      <div class="mr-simple${mrUi.mode === "simple" ? "" : " hidden"}" id="mr-view-simple">
        ${heroHtml}
        <div class="mr-box-wrap">
          <table class="mr-box">
            <colgroup>
              <col style="width:24%"><col style="width:12%"><col style="width:8%"><col style="width:8%">
              <col style="width:13%"><col style="width:10%"><col style="width:15%"><col style="width:10%">
            </colgroup>
            <thead><tr>
              <th class="left">player</th>
              <th>EPA</th>
              <th>pts</th>
              <th title="Self-inflicted errors: bad serves, hit outs/nets, set drops/faults, and ball-handling faults">err</th>
              <th><span class="th-ic"><span style="color:var(--role-spiker);display:inline-flex;">${MR_IC.spkSm}</span>attack</span></th>
              <th><span class="th-ic"><span style="color:var(--role-blocker);display:inline-flex;">${MR_IC.blkSm}</span>blk</span></th>
              <th><span class="th-ic"><span style="color:var(--role-setter);display:inline-flex;">${MR_IC.setSm}</span>set · ast</span></th>
              <th><span class="th-ic"><span style="color:var(--role-libero-ink);display:inline-flex;">${MR_IC.libSm}</span>def</span></th>
            </tr></thead>
            <tbody>
              <tr class="mr-box-band is-win"><td colspan="8"><div class="mr-band-flex"><span>${esc(winLabel)}</span>${bandStat(winSide, winSubs, loseSubs, winCpu, loseCpu)}</div></td></tr>
              ${coreWin.map(it => mrSimpleRow(it, maxAbsEpa)).join("")}${cpuBox(winCpu)}
              <tr class="mr-box-spacer"><td colspan="8"></td></tr>
              <tr class="mr-box-band is-loss"><td colspan="8"><div class="mr-band-flex"><span>${esc(loseLabel)}</span>${bandStat(loseSide, loseSubs, winSubs, loseCpu, winCpu)}</div></td></tr>
              ${coreLoss.map(it => mrSimpleRow(it, maxAbsEpa)).join("")}${cpuBox(loseCpu)}
            </tbody>
          </table>
        </div>
        <div class="mr-foot">
          <button type="button" class="mr-foot-link" id="mr-open-adv">${esc(footText)}</button>
        </div>
      </div>
      <div class="mr-adv${mrUi.mode === "advanced" ? " is-active" : ""}" id="mr-view-adv">
        <div class="mr-adv-bar">
          <div class="mr-adv-controls">
            <div class="mr-seg" role="tablist" aria-label="Player grouping">
              <button type="button" role="tab" aria-selected="${mrUi.group === "team" ? "true" : "false"}" data-mr-group="team" class="${mrUi.group === "team" ? "is-active" : ""}">By team</button>
              <button type="button" role="tab" aria-selected="${mrUi.group === "rank" ? "true" : "false"}" data-mr-group="rank" class="${mrUi.group === "rank" ? "is-active" : ""}">Rank all</button>
            </div>
            ${subCount > 0 ? `<span class="mr-adv-sep"></span>
            <div class="mr-seg" role="tablist" aria-label="Roster filter">
              <button type="button" role="tab" aria-selected="${!mrUi.showSubs ? "true" : "false"}" data-mr-subs="hide" class="${!mrUi.showSubs ? "is-active" : ""}">Core ${items.length - subCount}</button>
              <button type="button" role="tab" aria-selected="${mrUi.showSubs ? "true" : "false"}" data-mr-subs="show" class="${mrUi.showSubs ? "is-active" : ""}">All ${items.length}</button>
            </div>` : ""}
          </div>
          <div class="mr-adv-key">
            <span title="Regular set quality (pts/100) and count"><b>Pure</b> set</span>
            <span title="2nd-touch dump/attack (pts/100) and count; * means under ${MR_SMALL_2T_N} plays (hover for total pts)"><b>2T</b> dump/attack</span>
            <span title="Kills off pure sets / total team swings"><b>assists</b> kills/swings</span>
            <span title="Touches-only pass quality (pts/100)"><b>T</b> touch</span>
            <span title="Estimated untouched balls in zone"><b>u</b> missed</span>
            <span title="Team open-net rate on defense (hover Block for details)"><b>%o</b> open net</span>
          </div>
        </div>
        <div class="mr-tbl-wrap">
          <table class="mr-tbl">
            <colgroup>
              <col style="width:22%"><col style="width:8%"><col style="width:14%">
              <col style="width:12%"><col style="width:18%"><col style="width:16%"><col style="width:10%">
            </colgroup>
            <thead><tr>
              <th class="left">Player</th>
              <th colspan="2" class="center">EPA<span class="mr-th-sub">-${scaleTxt} ← 0 → +${scaleTxt}</span></th>
              <th><span class="mr-th-in"><span style="color:var(--role-spiker);display:inline-flex;">${MR_IC.spkSm}</span>Spike</span><span class="mr-th-sub">/100</span></th>
              <th><span class="mr-th-in"><span style="color:var(--role-setter);display:inline-flex;">${MR_IC.setSm}</span>Set</span><span class="mr-th-sub">/100</span></th>
              <th><span class="mr-th-in"><span style="color:var(--role-libero-ink);display:inline-flex;">${MR_IC.libSm}</span>Pass</span><span class="mr-th-sub">/100</span></th>
              <th><span class="mr-th-in"><span style="color:var(--role-blocker);display:inline-flex;">${MR_IC.blkSm}</span>Block</span><span class="mr-th-sub">EPA</span></th>
            </tr></thead>
            <tbody id="mr-adv-tbody"></tbody>
          </table>
        </div>
      </div>`;

    const renderAdvBody = () => {
      const tb = document.getElementById("mr-adv-tbody");
      if (!tb) return;
      const list = mrUi.showSubs ? items : items.filter(it => !it.isSub);
      if (mrUi.group === "team") {
        const wRows = list.filter(it => it.isWin).sort(mrByRole);
        const lRows = list.filter(it => !it.isWin).sort(mrByRole);
        const wSum = wRows.reduce((a, x) => a + x.epa, 0);
        const lSum = lRows.reduce((a, x) => a + x.epa, 0);
        const sideNote = (sum, n, hasS) => hasS ? `${fmt(sum, 2, true)} EPA (${mrUi.showSubs ? `all ${n}` : `core ${n}`})` : `${fmt(sum, 2, true)} EPA`;
        tb.innerHTML =
          `<tr class="mr-thead is-win"><td colspan="7" class="left">${esc(winLabel)}<span class="mr-thead-meta">${sideNote(wSum, wRows.length, winSubs > 0)}</span></td></tr>` +
          wRows.map(it => mrAdvRow(it, maxAbsEpa)).join("") + cpuAdv(winCpu) + mrAdvFoot(wRows, mrUi.showSubs && winSubs > 0 ? "Team (all)" : "Team") +
          `<tr class="mr-thead is-loss"><td colspan="7" class="left">${esc(loseLabel)}<span class="mr-thead-meta">${sideNote(lSum, lRows.length, loseSubs > 0)}</span></td></tr>` +
          lRows.map(it => mrAdvRow(it, maxAbsEpa)).join("") + cpuAdv(loseCpu) + mrAdvFoot(lRows, mrUi.showSubs && loseSubs > 0 ? "Team (all)" : "Team");
      } else {
        tb.innerHTML = [...list].sort((a, b) => b.epa - a.epa).map(it => mrAdvRow(it, maxAbsEpa)).join("");
      }
      mrBindProfileLinks(tb);
      mrBindEpaTips(tb, items);
    };

    const applyMode = mName => {
      mrHideEpaTip();
      mrUi.mode = mName;
      mrSetHeaderState(metaParts.join(" · "), ts, true);
      const sEl = document.getElementById("mr-view-simple");
      const aEl = document.getElementById("mr-view-adv");
      if (sEl) sEl.classList.toggle("hidden", mName !== "simple");
      if (aEl) aEl.classList.toggle("is-active", mName === "advanced");
    };

    const simpleWrap = body.querySelector("#mr-view-simple") || body;
    mrBindProfileLinks(simpleWrap);
    mrBindEpaTips(simpleWrap, items);

    const openAdvBtn = document.getElementById("mr-open-adv");
    if (openAdvBtn) {
      openAdvBtn.addEventListener("click", () => {
        if (subCount > 0) {
          mrUi.showSubs = true;
          body.querySelectorAll("[data-mr-subs]").forEach(b => {
            const active = b.dataset.mrSubs === "show";
            b.classList.toggle("is-active", active);
            b.setAttribute("aria-selected", active ? "true" : "false");
          });
        }
        renderAdvBody();
        applyMode("advanced");
      });
    }
    body.querySelectorAll("[data-mr-group]").forEach(b => b.addEventListener("click", () => {
      mrHideEpaTip();
      mrUi.group = b.dataset.mrGroup;
      body.querySelectorAll("[data-mr-group]").forEach(x => {
        x.classList.toggle("is-active", x === b);
        x.setAttribute("aria-selected", x === b ? "true" : "false");
      });
      renderAdvBody();
    }));
    body.querySelectorAll("[data-mr-subs]").forEach(b => b.addEventListener("click", () => {
      mrHideEpaTip();
      mrUi.showSubs = b.dataset.mrSubs === "show";
      body.querySelectorAll("[data-mr-subs]").forEach(x => {
        x.classList.toggle("is-active", x === b);
        x.setAttribute("aria-selected", x === b ? "true" : "false");
      });
      renderAdvBody();
    }));

    renderAdvBody();
    openModal(matchModalEl, closeMatchBtn);
    if (!opts.skipUrl && typeof syncUrlState === "function") syncUrlState({ push: false });
  }

  const mrSegEl = document.getElementById("match-mode-switch");
  if (mrSegEl) {
    mrSegEl.querySelectorAll("[data-mr-mode]").forEach(btn => {
      btn.addEventListener("click", () => {
        mrHideEpaTip();
        const nextMode = btn.dataset.mrMode;
        mrUi.mode = nextMode;
        mrSegEl.querySelectorAll("[data-mr-mode]").forEach(b => {
          const active = b.dataset.mrMode === nextMode;
          b.classList.toggle("is-active", active);
          b.setAttribute("aria-selected", active ? "true" : "false");
        });
        const sEl = document.getElementById("mr-view-simple");
        const aEl = document.getElementById("mr-view-adv");
        if (sEl) sEl.classList.toggle("hidden", nextMode !== "simple");
        if (aEl) aEl.classList.toggle("is-active", nextMode === "advanced");
      });
    });
  }

  if (closeMatchBtn) closeMatchBtn.addEventListener("click", () => closeMatchModal());
  if (matchModalEl) matchModalEl.addEventListener("click", e => { if (e.target === matchModalEl) closeMatchModal(); });
  if (matchCopyBtn) {
    matchCopyBtn.addEventListener("click", () => {
      if (typeof syncUrlState === "function") syncUrlState({ push: false });
      const u = new URL(window.location.href);
      if (state.openMatchIdx >= 0) u.searchParams.set("match", getMatchParam(state.openMatchIdx));
      copyText(u.toString(), matchCopyBtn, matchCopyBtn.querySelector("span"), "Copied");
    });
  }
  document.addEventListener("keydown", e => {
    if (e.key === "Escape" && matchModalEl && !matchModalEl.classList.contains("hidden")) closeMatchModal();
  });
  document.addEventListener("click", e => {
    if (mrEpaTipActive && !mrEpaTipActive.contains(e.target)) mrHideEpaTip();
  });
  document.addEventListener("scroll", mrHideEpaTip, { passive: true, capture: true });
  window.addEventListener("resize", mrHideEpaTip, { passive: true });
