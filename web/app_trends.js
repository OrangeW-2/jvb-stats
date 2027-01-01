  // LAST 14-DAY VS EARLIER ROLE TRENDS (APPLES-TO-APPLES, ZERO REGRESSION-TO-ZERO BIAS)

  const T14_KEY_MAP = { spiker: "spk", setter: "set", libero: "lib", srv: "srv", blk: "blk" };
  const T14_CFG = {
    spk: { m: 40, minR: 15, minP: 15, unit: "swings", mainLbl: "attack" },
    set: { m: 40, minR: 20, minP: 20, unit: "sets", mainLbl: "setting" },
    lib: { m: 550, minR: 100, minP: 100, minFc: 20, unit: "chances", mainLbl: "defense" },
    srv: { m: 40, minR: 15, minP: 15, unit: "serves", mainLbl: "serving" },
    blk: { m: 60, minR: 15, minP: 15, unit: "blocks", mainLbl: "blocking" },
  };
  const T14_RATE_DEADBAND = 0.5;
  const T14_NORM_DEADBAND = 3;
  const T14_PCT_DEADBAND = 1.0;
  const T14_NORM_KEY = { spk: "spiker", set: "set_leg", lib: "lib_h1", srv: "srv_sp", blk: "blk" };

  function _t14SpanTip() {
    const meta = (SITE_DATA && SITE_DATA.meta) || {};
    if (meta.trend14_start && meta.trend14_end) {
      return `${meta.trend14_start} to ${meta.trend14_end} vs earlier games`;
    }
    return "Last 14 days vs earlier games";
  }

  function _t14Lookup(pl, pbp, isPbpOnly) {
    if (!IS_SPLIT_DATA && SITE_DATA && SITE_DATA.role_trends) {
      if (isPbpOnly && pbp) return SITE_DATA.role_trends.p ? (SITE_DATA.role_trends.p[String(pbp.idx)] || null) : null;
      if (pl) return SITE_DATA.role_trends.m ? (SITE_DATA.role_trends.m[String(pl.idx)] || null) : null;
      return null;
    }
    if (isPbpOnly) return pbp ? (pbp._t14 || null) : null;
    return pl ? (pl._t14 || null) : null;
  }

  function _t14RatePair(rN, rSum, pN, pSum, m, scale, minR, minP) {
    if (!rN || rN < minR) return { status: "low", rN };
    const rRaw = (scale * rSum) / rN;
    if (!pN || pN < minP) {
      return { status: "new", rN, pN: pN || 0, rVal: (scale * rSum) / (rN + m), rRaw, pVal: null, delta: null };
    }
    const pRaw = (scale * pSum) / pN;
    const pShr = (scale * pSum) / (pN + m);
    const nEff = (rN * pN) / (rN + pN);
    // Shrink difference toward the player's own earlier mean so strong players do not appear to dip.
    const delta = ((rRaw - pRaw) * nEff) / (nEff + m);
    return { status: "ok", rN, pN, rVal: pShr + delta, rRaw, pVal: pShr, pRaw, delta };
  }

  function _t14PctSub(lbl, rNum, rDen, pNum, pDen, minR, minP, lowerIsBetter, signed) {
    if (!rDen || rDen < minR || !pDen || pDen < minP) return null;
    const rPct = (100 * rNum) / rDen;
    const pPct = (100 * pNum) / pDen;
    const d = rPct - pPct;
    const mag = Math.abs(d);
    let cls = "is-flat", arrow = "";
    if (mag >= T14_PCT_DEADBAND) {
      const good = lowerIsBetter ? d < 0 : d > 0;
      cls = good ? "is-up" : "is-down";
      arrow = d > 0 ? "▲ " : "▼ ";
    }
    const fPct = v => signed ? `${v >= 0 ? "+" : ""}${fmt(v, 1)}%` : `${fmt(v, 1)}%`;
    return {
      lbl, pTxt: fPct(pPct), rTxt: fPct(rPct),
      dTxt: `${arrow}${d >= 0 ? "+" : ""}${fmt(d, 1)}%`,
      cls,
      tip: `${lbl}: ${fPct(pPct)} earlier (${pDen.toLocaleString()}) → ${fPct(rPct)} last 14d (${rDen.toLocaleString()})`,
    };
  }

  function _t14RateSub(lbl, rN, rSum, pN, pSum, m, scale, minR, minP, normStats) {
    const res = _t14RatePair(rN, rSum, pN, pSum, m, scale, minR, minP);
    if (res.status !== "ok") return null;
    if (normStats) {
      const dn = normDelta(res.delta, normStats);
      const mag = Math.abs(dn);
      const cls = mag >= T14_NORM_DEADBAND ? (dn > 0 ? "is-up" : "is-down") : "is-flat";
      const arrow = mag >= T14_NORM_DEADBAND ? (dn > 0 ? "▲ " : "▼ ") : "";
      return {
        lbl, pTxt: fmtNorm(res.pVal, normStats), rTxt: fmtNorm(res.rVal, normStats),
        dTxt: `${arrow}${fmtNormDelta(res.delta, normStats)}`,
        cls,
        tip: `${lbl}: ${fmtNorm(res.pRaw, normStats)} earlier (${pN.toLocaleString()}) → ${fmtNorm(res.rRaw, normStats)} last 14d (${rN.toLocaleString()})`,
      };
    }
    const mag = Math.abs(res.delta);
    const cls = mag >= T14_RATE_DEADBAND ? (res.delta > 0 ? "is-up" : "is-down") : "is-flat";
    const arrow = mag >= T14_RATE_DEADBAND ? (res.delta > 0 ? "▲ " : "▼ ") : "";
    return {
      lbl, pTxt: fmt(res.pVal, 1, true), rTxt: fmt(res.rVal, 1, true),
      dTxt: `${arrow}${fmt(res.delta, 1, true)}`,
      cls,
      tip: `${lbl}: ${fmt(res.pRaw, 1, true)} earlier (${pN.toLocaleString()}) → ${fmt(res.rRaw, 1, true)} last 14d (${rN.toLocaleString()})`,
    };
  }

  function computeRoleTrend14(roleKey, pl, pbp, isPbpOnly, normalized = true) {
    const meta = (SITE_DATA && SITE_DATA.meta) || {};
    if (!meta.trend14_end) return null;
    const rk = T14_KEY_MAP[roleKey] || roleKey;
    const cfg = T14_CFG[rk];
    if (!cfg) return null;
    const store = _t14Lookup(pl, pbp, isPbpOnly);
    const arr = store && Array.isArray(store[rk]) ? store[rk] : null;
    if (!arr) return { status: "none", unit: cfg.unit, minR: cfg.minR };

    const oaaScale = ((ROLES && ROLES.meta && ROLES.meta.libero_oaa_scale) || 2.5) * 100;
    let main = null, subs = [], nLabel = "";
    if (rk === "spk" && arr.length >= 8) {
      const [rN, rS, rTk, rAe, pN, pS, pTk, pAe] = arr;
      if (!rN) return { status: "none", unit: cfg.unit, minR: cfg.minR };
      main = _t14RatePair(rN, rS, pN, pS, cfg.m, 100, cfg.minR, cfg.minP);
      nLabel = `${rN.toLocaleString()} ${cfg.unit}`;
      subs = [
        _t14PctSub("Kill", rTk, rN, pTk, pN, cfg.minR, cfg.minP, false, false),
        _t14PctSub("Err", rAe, rN, pAe, pN, cfg.minR, cfg.minP, true, false),
        _t14PctSub("Kill-Err", rTk - rAe, rN, pTk - pAe, pN, cfg.minR, cfg.minP, false, true),
      ].filter(Boolean);
    } else if (rk === "set" && arr.length >= 14) {
      const [rN, rS, rAtt, rErr, rTa, rTk, rTe, pN, pS, pAtt, pErr, pTa, pTk, pTe] = arr;
      if (!rN) return { status: "none", unit: cfg.unit, minR: cfg.minR };
      main = _t14RatePair(rN, rS, pN, pS, cfg.m, 100, cfg.minR, cfg.minP);
      nLabel = `${rN.toLocaleString()} ${cfg.unit}`;
      subs = [
        _t14PctSub("Attackable", rAtt, rN, pAtt, pN, cfg.minR, cfg.minP, false, false),
        _t14PctSub("Err", rErr, rN, pErr, pN, cfg.minR, cfg.minP, true, false),
        _t14PctSub("Tm Kill-Err", rTk - rTe, rTa, pTk - pTe, pTa, 15, 15, false, true),
      ].filter(Boolean);
    } else if (rk === "lib" && arr.length >= 18) {
      const [rO, rH, rSrN, rSrD, rDgN, rDgD, rFc, rG3, rErr, pO, pH, pSrN, pSrD, pDgN, pDgD, pFc, pG3, pErr] = arr;
      if (!rO && !rFc) return { status: "none", unit: cfg.unit, minR: cfg.minR };
      main = _t14RatePair(rO, rH, pO, pH, cfg.m, oaaScale, cfg.minR, cfg.minP);
      nLabel = rFc ? `${rFc.toLocaleString()} passes` : `${rO.toLocaleString()} chances`;
      subs = [
        _t14RateSub("Receives", rSrN, rSrD, pSrN, pSrD, 200, oaaScale, 30, 30, normalized ? SIMPLE_NORM.sr : null),
        _t14RateSub("Digs", rDgN, rDgD, pDgN, pDgD, 250, oaaScale, 30, 30, normalized ? SIMPLE_NORM.dig : null),
        _t14PctSub("To attack", rG3, rFc, pG3, pFc, cfg.minFc, cfg.minFc, false, false),
        _t14PctSub("Err", rErr, rFc, pErr, pFc, cfg.minFc, cfg.minFc, true, false),
      ].filter(Boolean);
    } else if (rk === "srv" && arr.length >= 12) {
      const [rN, rS, rAce, rErr, rRcv, rG3, pN, pS, pAce, pErr, pRcv, pG3] = arr;
      if (!rN) return { status: "none", unit: cfg.unit, minR: cfg.minR };
      main = _t14RatePair(rN, rS, pN, pS, cfg.m, 100, cfg.minR, cfg.minP);
      nLabel = `${rN.toLocaleString()} ${cfg.unit}`;
      subs = [
        _t14PctSub("Ace", rAce, rN, pAce, pN, cfg.minR, cfg.minP, false, false),
        _t14PctSub("Fault", rErr, rN, pErr, pN, cfg.minR, cfg.minP, true, false),
        _t14PctSub("Disrupt", rRcv - rG3, rRcv, pRcv - pG3, pRcv, 15, 15, false, false),
      ].filter(Boolean);
    } else if (rk === "blk" && arr.length >= 8) {
      const [rN, rS, rStf, rErr, pN, pS, pStf, pErr] = arr;
      if (!rN) return { status: "none", unit: cfg.unit, minR: cfg.minR };
      main = _t14RatePair(rN, rS, pN, pS, cfg.m, 100, cfg.minR, cfg.minP);
      nLabel = `${rN.toLocaleString()} ${cfg.unit}`;
      subs = [
        _t14PctSub("Stuff", rStf, rN, pStf, pN, cfg.minR, cfg.minP, false, false),
        _t14PctSub("Err", rErr, rN, pErr, pN, cfg.minR, cfg.minP, true, false),
      ].filter(Boolean);
    } else {
      return null;
    }

    if (main.status === "low") {
      return { status: "low", rN: main.rN, minR: cfg.minR, unit: cfg.unit, nLabel };
    }
    const nSt = normalized ? SIMPLE_NORM[T14_NORM_KEY[rk]] : null;
    const fmtV = v => nSt ? fmtNorm(v, nSt) : fmt(v, 1, true);
    const span = _t14SpanTip();
    if (main.status === "new") {
      return {
        status: "new", rk, mainLbl: cfg.mainLbl, nLabel, rVal: main.rVal, rTxt: fmtV(main.rVal),
        pillTxt: "mostly recent", cls: "is-flat", subs: [],
        tip: `${span} · Last 14d: ${fmtV(main.rRaw)} (${main.rN.toLocaleString()} ${cfg.unit}) · Not enough earlier plays to compare`,
      };
    }
    const dEff = nSt ? normDelta(main.delta, nSt) : main.delta;
    const db = nSt ? T14_NORM_DEADBAND : T14_RATE_DEADBAND;
    const mag = Math.abs(dEff);
    const dTxt = nSt ? fmtNormDelta(main.delta, nSt) : fmt(main.delta, 1, true);
    const cls = mag >= db ? (dEff > 0 ? "is-up" : "is-down") : "is-flat";
    const arrow = mag >= db ? (dEff > 0 ? "▲ " : "▼ ") : "";
    const pillTxt = mag >= db ? `${arrow}${dTxt} vs earlier` : "steady vs earlier";
    const noteLib = rk === "lib" ? " (passing & digging score, without team defense mix)" : "";
    const tip = `${span}${noteLib} · Earlier: ${fmtV(main.pRaw)} (${main.pN.toLocaleString()} ${cfg.unit}) → Last 14d: ${fmtV(main.rRaw)} (${main.rN.toLocaleString()} ${cfg.unit})`;
    return {
      status: "ok", rk, mainLbl: cfg.mainLbl, nLabel,
      rVal: main.rVal, pVal: main.pVal, delta: main.delta,
      rTxt: fmtV(main.rVal), pTxt: fmtV(main.pVal),
      pillTxt, shortTxt: mag >= db ? `${arrow}${dTxt}` : "steady",
      cls, subs, tip,
    };
  }

  function t14RoleStripHtml(roleKey, pl, pbp, isPbpOnly) {
    const tr = computeRoleTrend14(roleKey, pl, pbp, isPbpOnly, true);
    if (!tr) return "";
    if (tr.status === "none") return `<div class="t14-empty">Last 14d: no plays recorded</div>`;
    if (tr.status === "low") return `<div class="t14-empty tabnum">Last 14d: ${esc(tr.nLabel)} (need ${tr.minR}+ for trend)</div>`;
    const isLib = tr.rk === "lib";
    const lblTxt = isLib ? "last 14d pass/dig" : "last 14d";
    const subsHtml = tr.subs.length
      ? `<div class="t14-subs">${tr.subs.map(s => `<span class="t14-sub tabnum" title="${esc(s.tip)}"><span class="t14-sub-lbl">${esc(s.lbl)}</span> ${esc(s.pTxt)} → <b>${esc(s.rTxt)}</b> <span class="t14-sub-d ${s.cls}">${esc(s.dTxt)}</span></span>`).join("")}</div>`
      : "";
    return `<div class="t14-box" title="${esc(tr.tip)}">
      <div class="t14-top">
        <div class="t14-head">
          <span class="t14-lbl">${esc(lblTxt)}</span>
          <b class="t14-val tabnum ${tr.cls}">${esc(tr.rTxt)}</b>
          <span class="t14-pill tabnum ${tr.cls}">${esc(tr.pillTxt)}</span>
        </div>
        <span class="t14-n tabnum">${tr.status === "ok" ? `from ${esc(tr.pTxt)} · ` : ""}${esc(tr.nLabel)}</span>
      </div>
      ${subsHtml}
    </div>`;
  }

  function t14ChipHtml(roleKey, pl, pbp, isPbpOnly) {
    const tr = computeRoleTrend14(roleKey, pl, pbp, isPbpOnly, true);
    if (!tr || tr.status !== "ok") return "";
    return `<span class="t14-chip tabnum ${tr.cls}" title="${esc(tr.tip)}">14d ${esc(tr.shortTxt)}</span>`;
  }

  function t14DossierSubHtml(roleKey, pl) {
    const tr = computeRoleTrend14(roleKey, pl, null, false, false);
    if (!tr || tr.status !== "ok") return "";
    return `<div class="t14-dossier tabnum ${tr.cls}" title="${esc(tr.tip)}">14d ${esc(tr.shortTxt)} (${esc(tr.nLabel)})</div>`;
  }
