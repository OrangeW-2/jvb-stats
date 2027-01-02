  // PLAYER CHARACTER PORTRAITS (FLAT R2 WEBP/PNG, NO SKIN CONFIG DOWNLOADS)
  const _rawPortraits = (SITE_DATA && SITE_DATA.portraits && typeof SITE_DATA.portraits === "object")
    ? SITE_DATA.portraits : null;
  const _portraitBase = (_rawPortraits && typeof _rawPortraits.base === "string" && _rawPortraits.base)
    ? _rawPortraits.base : "https://jvb-upload.jvb-stats.workers.dev/avatar/";
  const _portraitByMmr = new Map();
  const _portraitByPbp = new Map();
  const _portraitByKey = new Map();

  function _parsePortraitSpec(spec) {
    if (typeof spec !== "string" || !spec) return null;
    const dot = spec.indexOf(".");
    if (dot < 0) {
      if (!/^[0-9a-f]{12}$/.test(spec)) return null;
      return { id: spec, ext: "webp", crops: "huf" };
    }
    const id = spec.slice(0, dot);
    const rest = spec.slice(dot + 1);
    const parts = rest.split(":");
    if (!/^[0-9a-f]{12}$/.test(id) || parts.length !== 2) return null;
    const ext = parts[0] === "p" ? "png" : (parts[0] === "w" ? "webp" : "");
    const crops = parts[1];
    if (!ext || !/^[huf]{1,3}$/.test(crops)) return null;
    return { id, ext, crops };
  }

  if (_rawPortraits) {
    for (const pair of (Array.isArray(_rawPortraits.mmr) ? _rawPortraits.mmr : [])) {
      if (!Array.isArray(pair) || pair.length < 2) continue;
      const idx = Number(pair[0]), ent = _parsePortraitSpec(pair[1]);
      if (!Number.isInteger(idx) || !ent) continue;
      _portraitByMmr.set(idx, ent);
      const m = mmrPlayers[idx];
      if (m) _portraitByKey.set(`${m.name}::${m.id}`, ent);
    }
    for (const pair of (Array.isArray(_rawPortraits.pbp) ? _rawPortraits.pbp : [])) {
      if (!Array.isArray(pair) || pair.length < 2) continue;
      const idx = Number(pair[0]), ent = _parsePortraitSpec(pair[1]);
      if (!Number.isInteger(idx) || !ent) continue;
      _portraitByPbp.set(idx, ent);
      const p = players[idx];
      if (p) _portraitByKey.set(`${p.name}::${p.id}`, ent);
    }
  }

  function getPortraitEntry(target) {
    if (target === null || target === undefined) return null;
    if (typeof target === "number") return target >= 0 ? (_portraitByMmr.get(target) || null) : null;
    if (typeof target !== "object") return null;
    if (typeof target.mmr_idx === "number" && target.mmr_idx >= 0 && _portraitByMmr.has(target.mmr_idx)) {
      return _portraitByMmr.get(target.mmr_idx);
    }
    if (typeof target.idx === "number" && target.idx >= 0) {
      if (mmrPlayers[target.idx] === target && _portraitByMmr.has(target.idx)) return _portraitByMmr.get(target.idx);
      if (players[target.idx] === target && _portraitByPbp.has(target.idx)) return _portraitByPbp.get(target.idx);
    }
    if (typeof target.name === "string" && typeof target.id === "string") {
      return _portraitByKey.get(`${target.name}::${target.id}`) || null;
    }
    return null;
  }

  const _CROP_FALLBACKS = {
    h: ["h", "u", "f"],
    u: ["u", "h", "f"],
    f: ["f", "u", "h"]
  };

  function portraitUrl(target, prefer = "h") {
    const ent = getPortraitEntry(target);
    if (!ent) return null;
    const order = _CROP_FALLBACKS[prefer] || _CROP_FALLBACKS.h;
    for (const c of order) {
      if (ent.crops.includes(c)) return `${_portraitBase}${ent.id}/${c}.${ent.ext}`;
    }
    return null;
  }

  function hasPlayerPortrait(target) {
    return getPortraitEntry(target) !== null;
  }

  function _portraitTarget(pl, pbp, isPbpOnly) {
    return isPbpOnly ? pbp : (pl || pbp);
  }

  function hasFullHeroPortrait(pl, pbp, isPbpOnly) {
    const ent = getPortraitEntry(_portraitTarget(pl, pbp, isPbpOnly));
    return Boolean(ent && ent.crops.includes("f"));
  }

  function portraitHeadChipHtml(target, cls = "") {
    const url = portraitUrl(target, "h");
    if (!url) return "";
    return `<span class="sk-guard sk-head-chip${cls ? " " + cls : ""}" aria-hidden="true"><img class="sk-img" src="${esc(url)}" alt="" loading="lazy" decoding="async" draggable="false" /></span>`;
  }

  function portraitNavHeadHtml(target) {
    const url = portraitUrl(target, "h");
    if (!url) return "";
    return `<span class="sk-guard sk-nav-head" aria-hidden="true"><img class="sk-img" src="${esc(url)}" alt="" decoding="async" draggable="false" /></span>`;
  }

  function portraitHeroUpperHtml(pl, pbp, isPbpOnly) {
    const url = portraitUrl(_portraitTarget(pl, pbp, isPbpOnly), "u");
    if (!url) return "";
    const hasFull = hasFullHeroPortrait(pl, pbp, isPbpOnly);
    return `<span class="sk-guard sk-hero-upper${hasFull ? " is-mobile-only" : ""}" aria-hidden="true"><img class="sk-img" src="${esc(url)}" alt="" decoding="async" draggable="false" /></span>`;
  }

  function portraitHeroFullHtml(pl, pbp, isPbpOnly) {
    if (!hasFullHeroPortrait(pl, pbp, isPbpOnly)) return "";
    const url = portraitUrl(_portraitTarget(pl, pbp, isPbpOnly), "f");
    if (!url) return "";
    return `<div class="sk-guard sk-hero-full" aria-hidden="true"><img class="sk-img" src="${esc(url)}" alt="" decoding="async" draggable="false" /></div>`;
  }

  function portraitUpperCutoutHtml(target, cls = "") {
    const url = portraitUrl(target, "u");
    if (!url) return "";
    return `<span class="sk-guard sk-upper-cutout${cls ? " " + cls : ""}" aria-hidden="true"><img class="sk-img" src="${esc(url)}" alt="" loading="lazy" decoding="async" draggable="false" /></span>`;
  }

  // CSP-safe error fallback + prevent casual right-click/drag saving on portrait images.
  document.addEventListener("error", e => {
    const el = e.target;
    if (el && el.tagName === "IMG" && el.classList && el.classList.contains("sk-img")) {
      const wrap = el.closest(".sk-guard");
      if (wrap) wrap.classList.add("is-broken");
    }
  }, true);
  document.addEventListener("contextmenu", e => {
    if (e.target && e.target.closest && e.target.closest(".sk-guard")) e.preventDefault();
  });
  document.addEventListener("dragstart", e => {
    if (e.target && e.target.closest && e.target.closest(".sk-guard")) e.preventDefault();
  });
