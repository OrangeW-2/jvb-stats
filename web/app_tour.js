  // FIRST-TIME WELCOME GUIDE & CROSS-TAB SIMPLE TOUR
  const GUIDE_DISMISSED_KEY = "jv_guide_dismissed";
  const CHANGELOG_SEEN_KEY = "jv_changelog_seen";

  const GUIDE_ICONS = {
    card: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="8" r="4"/><path d="M4 20c0-4 3.6-6 8-6s8 2 8 6"/></svg>`,
    roles: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 9H4a2 2 0 0 1 0-4h2"/><path d="M18 9h2a2 2 0 0 0 0-4h-2"/><path d="M6 5h12v4a6 6 0 0 1-12 0V5Z"/><path d="M12 15v4"/><path d="M8 19h8"/></svg>`,
    compare: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8 3 4 7l4 4"/><path d="M4 7h16"/><path d="m16 21 4-4-4-4"/><path d="M20 17H4"/></svg>`,
    upload: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg>`,
    search: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/></svg>`,
    close: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 6 6 18"/><path d="M6 6l12 12"/></svg>`,
  };

  const tourShieldEl = document.getElementById("tour-shield");
  const tourRingEl = document.getElementById("tour-ring");
  const tourPopoverEl = document.getElementById("tour-popover");
  let activeTourSteps = [];
  let tourIndex = -1;
  let tourTriggerEl = null;
  let tourOrigin = null;
  let tourPlayer = null; // { mmrIdx, pbpIdx, name, pickedInTour }
  let tourSettleTimer = 0;
  let tourRepositionTimer = 0;
  let tourStepSeq = 0;

  function markLatestChangelogSeenIfUnset() {
    if (storageGet(CHANGELOG_SEEN_KEY, "")) return;
    const entries = (SITE_DATA && Array.isArray(SITE_DATA.changelog)) ? SITE_DATA.changelog : [];
    const latestId = entries.length ? String(entries[0].id || entries[0].date || "") : "";
    if (latestId) storageSet(CHANGELOG_SEEN_KEY, latestId);
  }

  function dismissWelcomeGuide() {
    storageSet(GUIDE_DISMISSED_KEY, "1");
    markLatestChangelogSeenIfUnset();
    const box = document.getElementById("s-welcome-guide");
    if (box) box.classList.add("hidden");
  }

  function getTourTargetPlayer() {
    if (tourPlayer && (tourPlayer.mmrIdx >= 0 || tourPlayer.pbpIdx >= 0)) return tourPlayer;
    if (typeof resolvePinnedPlayer === "function") {
      const pin = resolvePinnedPlayer();
      if (pin && !pin.missing) {
        const name = pin.isPbpOnly ? pin.pbp.name : pin.pl.name;
        return { mmrIdx: pin.mmrIdx, pbpIdx: pin.pbpIdx, name, pickedInTour: false };
      }
    }
    if (state.simplePbpOnlyIdx >= 0 && players[state.simplePbpOnlyIdx]) {
      const pbp = players[state.simplePbpOnlyIdx];
      return { mmrIdx: -1, pbpIdx: pbp.idx, name: pbp.name, pickedInTour: false };
    }
    const pl = mmrPlayers[state.profileIdx] || mmrPlayers[0];
    if (pl) {
      const pbp = pbpByMmrIdx.get(pl.idx);
      return { mmrIdx: pl.idx, pbpIdx: pbp ? pbp.idx : -1, name: pl.name, pickedInTour: false };
    }
    if (players.length) return { mmrIdx: -1, pbpIdx: players[0].idx, name: players[0].name, pickedInTour: false };
    return null;
  }

  function openTourTargetPlayer(tp, subTab) {
    if (subTab) state.pcTab = subTab;
    if (tp && tp.mmrIdx >= 0 && mmrPlayers[tp.mmrIdx]) {
      openSimplePlayer(tp.mmrIdx, { skipUrl: true, keepScroll: true });
    } else if (tp && tp.pbpIdx >= 0 && players[tp.pbpIdx]) {
      openSimplePbpPlayer(tp.pbpIdx, { skipUrl: true, keepScroll: true });
    } else {
      switchSimpleTab("player", { skipUrl: true, keepScroll: true });
    }
  }

  function getTourPinObject(tp) {
    if (!tp) return null;
    if (tp.mmrIdx >= 0 && mmrPlayers[tp.mmrIdx]) return mmrPlayers[tp.mmrIdx];
    if (tp.pbpIdx >= 0 && players[tp.pbpIdx]) return players[tp.pbpIdx];
    return null;
  }

  function isTourPlayerPinned(tp) {
    const obj = getTourPinObject(tp);
    return !!(obj && typeof isPlayerPinned === "function" && isPlayerPinned(obj));
  }

  function toggleTourPlayerPin(tp) {
    const obj = getTourPinObject(tp);
    if (!obj || typeof setPinnedParam !== "function") return;
    if (isTourPlayerPinned(tp)) {
      setPinnedParam("");
    } else {
      const param = typeof encodePlayerParam === "function" ? encodePlayerParam(obj) : obj.name;
      setPinnedParam(param);
      const res = resolvePinnedPlayer();
      if (res && typeof recordLocalPinSnapshot === "function") recordLocalPinSnapshot(res);
    }
    if (typeof renderPinNavButton === "function") renderPinNavButton();
    if (state.simpleTab === "player") renderSimplePlayer();
    else if (state.simpleTab === "home" && typeof renderHomePinCard === "function") renderHomePinCard();
  }

  function getRecentMatchesPanel() {
    const list = document.getElementById("s-recent-matches");
    return (list && list.closest(".panel")) || list;
  }

  function buildTourSteps() {
    const steps = [];
    if (hasPbp) {
      steps.push(
        {
          id: "search",
          tab: "home",
          target: () => document.getElementById("main-search-wrap"),
          title: "Find your profile",
          body: "Type any Steam name or last 4 digits here (or press / anywhere). Pick yourself below to preview your own card during the rest of this tour.",
          extra: "finder",
        },
        {
          id: "kpis",
          tab: "home",
          target: () => document.getElementById("s-home-kpis"),
          title: "#1 leaders at a glance",
          body: "The top strip spotlights the current #1 player overall plus the top Spiker, Setter, and Libero. Click any card to jump right to their profile.",
        },
        {
          id: "leaderboard",
          tab: "home",
          target: () => document.querySelector("#simple-home .grid-12 > .panel:first-child"),
          title: "Top Players and Ranked",
          body: "Flip between Overall Impact (VPM, extra points per 100 rallies), All Players (Skill Rating), and Ranked. Click a column header to sort or any row to open their card.",
        },
        {
          id: "recent",
          tab: "home",
          target: getRecentMatchesPanel,
          title: "Recent matches and recaps",
          body: "See the latest online lobbies with scores and top performers. Click any match card here or in your match history for the full box score, team bars, and player breakdown.",
        }
      );
    }
    steps.push(
      {
        id: "player-hero",
        tab: "player",
        subTab: "matches",
        target: () => document.getElementById("pc-hero"),
        title: () => {
          const tp = getTourTargetPlayer();
          return tp ? `${tp.name}'s Player Card` : "Player Card";
        },
        body: "See rank badge, Skill Rating, win rate, Overall Impact, last 10 results, and a 24h to 30d rating trend graph all in one header.",
      },
      {
        id: "player-pin",
        tab: "player",
        subTab: "matches",
        target: () => document.getElementById("pc-pin-btn"),
        title: "Pin your profile",
        body: "No login required. Pinning saves your profile in this browser, adds a shortcut in the top bar, and puts your trend card right at the top of Home.",
        extra: "pin",
      },
      {
        id: "player-subtabs",
        tab: "player",
        subTab: "matches",
        target: () => document.getElementById("pc-subtabs"),
        title: "Matches, Roles, and Duos",
        body: "Filter games by All, Ranked, Last 20, 4v4, or 5v5, and click any match for its full recap. Try each section below to see it live.",
        extra: "subtabs",
      }
    );
    if (hasPbp) {
      steps.push({
        id: "roles",
        tab: "roles",
        target: () => document.getElementById("s-role-tabs"),
        title: "Role Leaders",
        body: "Switch positions to see who leads each role strictly on that role's touches. Short lucky streaks stay protected, and every column sorts with one click.",
        extra: "roleKey",
      });
    }
    steps.push(
      {
        id: "compare",
        tab: "compare",
        target: () => document.querySelector("#simple-compare .panel:first-child"),
        title: "Head-to-Head comparison",
        body: "Compare any two players side by side with shared win-loss records (against and as teammates), ratings, and skill bars across every role.",
      },
      {
        id: "tools",
        tab: hasPbp ? "home" : "player",
        target: () => document.querySelector(".nav-utils"),
        title: "Upload, glossary, and views",
        body: "Everything else lives in the top bar. You can replay this tour anytime from About or Quick guide in the footer.",
        extra: "tools",
      }
    );
    return steps;
  }

  function resolveStepTarget(step) {
    if (!step) return null;
    const el = typeof step.target === "function" ? step.target() : document.querySelector(step.target);
    if (!el || el.closest(".hidden")) return null;
    return el;
  }

  function scrollTargetIntoView(target) {
    if (!target) return;
    if (target.closest(".topbar")) return;
    const rect = target.getBoundingClientRect();
    const vh = window.innerHeight;
    const isMob = window.innerWidth <= 640;
    const topbar = document.querySelector(".topbar");
    const topReserve = (topbar ? topbar.getBoundingClientRect().height : 60) + 16;
    const popH = isMob ? Math.min(vh * 0.48, (tourPopoverEl && tourPopoverEl.offsetHeight) || 230) : 0;
    const botReserve = isMob ? popH + 20 : 28;
    const availH = Math.max(120, vh - topReserve - botReserve);
    let desiredTop = rect.height <= availH
      ? window.scrollY + rect.top - topReserve - Math.max(0, Math.min(48, (availH - rect.height) * 0.25))
      : window.scrollY + rect.top - topReserve;
    desiredTop = Math.max(0, desiredTop);
    const alreadyGood = rect.top >= topReserve - 4 && rect.bottom <= vh - botReserve + 4;
    if (alreadyGood && Math.abs(window.scrollY - desiredTop) < 36) return;
    const reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    window.scrollTo({ top: desiredTop, behavior: reduced ? "auto" : "smooth" });
  }

  function positionTour() {
    if (tourIndex < 0 || tourIndex >= activeTourSteps.length || !tourRingEl || !tourPopoverEl) return;
    const target = resolveStepTarget(activeTourSteps[tourIndex]);
    if (!target) return;
    const rect = target.getBoundingClientRect();
    const pad = 6;
    const rx = Math.max(4, rect.left - pad);
    const ry = Math.max(4, rect.top - pad);
    const rw = Math.min(window.innerWidth - rx - 4, rect.width + pad * 2);
    const rh = Math.min(window.innerHeight - ry - 4, rect.height + pad * 2);
    tourRingEl.style.left = `${rx}px`;
    tourRingEl.style.top = `${ry}px`;
    tourRingEl.style.width = `${Math.max(24, rw)}px`;
    tourRingEl.style.height = `${Math.max(24, rh)}px`;

    const vw = window.innerWidth;
    const vh = window.innerHeight;
    if (vw > 640) {
      const popW = tourPopoverEl.offsetWidth || 380;
      const popH = tourPopoverEl.offsetHeight || 220;
      const gap = 16;
      const roomBelow = vh - (rect.bottom + gap);
      const roomAbove = rect.top - gap;
      const roomRight = vw - (rect.right + gap);
      const roomLeft = rect.left - gap;
      let left;
      let top;
      if (roomBelow >= popH + 12) {
        top = rect.bottom + gap;
        left = Math.max(12, Math.min(vw - popW - 12, rect.left));
      } else if (roomAbove >= popH + 12) {
        top = rect.top - popH - gap;
        left = Math.max(12, Math.min(vw - popW - 12, rect.left));
      } else if (roomRight >= popW + 12) {
        left = rect.right + gap;
        top = Math.max(76, Math.min(vh - popH - 12, rect.top));
      } else if (roomLeft >= popW + 12) {
        left = rect.left - popW - gap;
        top = Math.max(76, Math.min(vh - popH - 12, rect.top));
      } else {
        left = Math.max(12, vw - popW - 16);
        top = Math.max(76, vh - popH - 16);
      }
      tourPopoverEl.style.left = `${Math.round(left)}px`;
      tourPopoverEl.style.top = `${Math.round(top)}px`;
    } else {
      tourPopoverEl.style.left = "";
      tourPopoverEl.style.top = "";
    }
  }

  const onTourViewportChange = rafThrottle(() => positionTour());

  function onTourKeydown(e) {
    if (tourIndex < 0) return;
    const ae = document.activeElement;
    const inField = ae && (ae.tagName === "INPUT" || ae.tagName === "TEXTAREA" || ae.tagName === "SELECT" || ae.isContentEditable);
    if (e.key === "Escape") {
      e.preventDefault();
      endTour({ dismissGuide: true, restore: true });
    } else if (!inField && e.key === "ArrowRight") {
      if (tourIndex + 1 < activeTourSteps.length) showTourStep(tourIndex + 1);
    } else if (!inField && e.key === "ArrowLeft") {
      if (tourIndex > 0) showTourStep(tourIndex - 1);
    }
  }

  function restoreTourOrigin() {
    if (!tourOrigin) return;
    state.profileIdx = tourOrigin.profileIdx;
    state.simplePbpOnlyIdx = tourOrigin.simplePbpOnlyIdx;
    state.pcTab = tourOrigin.pcTab;
    state.simpleCmpA = tourOrigin.simpleCmpA;
    state.simpleCmpB = tourOrigin.simpleCmpB;
    switchSimpleTab(tourOrigin.simpleTab, { skipUrl: true, keepScroll: true });
    window.scrollTo(0, tourOrigin.scrollY || 0);
  }

  function endTour({ dismissGuide = true, restore = false, openCard = false } = {}) {
    const chosen = tourPlayer;
    tourIndex = -1;
    activeTourSteps = [];
    tourStepSeq++;
    if (tourSettleTimer) { clearTimeout(tourSettleTimer); tourSettleTimer = 0; }
    if (tourRepositionTimer) { clearTimeout(tourRepositionTimer); tourRepositionTimer = 0; }
    if (tourShieldEl) tourShieldEl.classList.add("hidden");
    if (tourRingEl) tourRingEl.classList.add("hidden");
    if (tourPopoverEl) tourPopoverEl.classList.add("hidden");
    window.removeEventListener("scroll", onTourViewportChange, true);
    window.removeEventListener("resize", onTourViewportChange);
    document.removeEventListener("keydown", onTourKeydown);
    if (dismissGuide) dismissWelcomeGuide();
    if (openCard && chosen) {
      openTourTargetPlayer(chosen, "matches");
      if (typeof syncUrlState === "function") syncUrlState({ push: true });
    } else if (restore) {
      restoreTourOrigin();
    } else if (state.simpleTab === "home" && typeof renderHomePinCard === "function") {
      renderHomePinCard();
    }
    tourOrigin = null;
    tourPlayer = null;
    if (tourTriggerEl && tourTriggerEl.isConnected) {
      try { tourTriggerEl.focus({ preventScroll: true }); } catch (_) { tourTriggerEl.focus(); }
    }
    tourTriggerEl = null;
  }

  function renderTourExtra(step) {
    if (step.extra === "finder") {
      const tp = getTourTargetPlayer();
      const pinned = typeof resolvePinnedPlayer === "function" ? resolvePinnedPlayer() : null;
      const pickedLabel = (tourPlayer && tourPlayer.pickedInTour)
        ? `Previewing <strong>${esc(tourPlayer.name)}</strong>`
        : (pinned && !pinned.missing ? `Pinned as <strong>${esc(pinned.isPbpOnly ? pinned.pbp.name : pinned.pl.name)}</strong>` : "");
      return `<div class="tour-pop-extra">
        ${pickedLabel ? `<div class="tour-find-picked"><span>${pickedLabel}</span>${tourPlayer && tourPlayer.pickedInTour ? `<button type="button" class="quick-link" id="tour-find-clear">change</button>` : ""}</div>` : ""}
        <input id="tour-find-input" class="tour-find-input" type="text" placeholder="Search your Steam name or last 4 digits..." autocomplete="off" aria-label="Find your player profile for this tour" />
        <div id="tour-find-list" class="tour-find-list hidden"></div>
        <div class="tour-tab-row"><strong>Tabs:</strong> Home &middot; Player Card &middot; Role Leaders &middot; Head-to-Head &middot; About</div>
        ${tp && !pickedLabel ? `<span class="tour-note">Skipping ahead previews ${esc(tp.name)}.</span>` : ""}
      </div>`;
    }
    if (step.extra === "pin") {
      const tp = getTourTargetPlayer();
      const pinned = isTourPlayerPinned(tp);
      return `<div class="tour-pop-extra">
        ${tp ? `<button type="button" id="tour-pin-toggle" class="btn btn-sm${pinned ? "" : " btn-yellow"}">${pinned ? `★ ${esc(tp.name)} is pinned` : `☆ Pin ${esc(tp.name)} as mine`}</button>` : ""}
        <span class="tour-note">Copy Link and Compare sit right beside it on every card.</span>
      </div>`;
    }
    if (step.extra === "subtabs") {
      const cur = state.pcTab || "matches";
      const tabDesc = {
        matches: "Match history with filters and clickable full Match Recaps.",
        roles: "Team-relative hexagon radar and plain visual bars across every role.",
        duos: "Your most frequent teammates and head-to-head opponents.",
      };
      return `<div class="tour-pop-extra">
        <div class="seg-control" role="tablist" aria-label="Preview Player Card section">
          <button type="button" role="tab" class="seg-btn${cur === "matches" ? " is-active" : ""}" aria-selected="${cur === "matches"}" data-tour-pctab="matches">matches</button>
          <button type="button" role="tab" class="seg-btn${cur === "roles" ? " is-active" : ""}" aria-selected="${cur === "roles"}" data-tour-pctab="roles">roles</button>
          <button type="button" role="tab" class="seg-btn${cur === "duos" ? " is-active" : ""}" aria-selected="${cur === "duos"}" data-tour-pctab="duos">duos</button>
        </div>
        <span id="tour-pctab-note" class="tour-note">${esc(tabDesc[cur] || tabDesc.matches)}</span>
      </div>`;
    }
    if (step.extra === "roleKey") {
      const roleLine = hasBlockers
        ? "Spiker &middot; Setter &middot; Libero &middot; Server &middot; Blocker"
        : "Spiker &middot; Setter &middot; Libero &middot; Server";
      return `<div class="tour-pop-extra"><span class="tour-note"><strong>Roles:</strong> ${roleLine}. Use the search box to find yourself in any list.</span></div>`;
    }
    if (step.extra === "tools") {
      return `<div class="tour-pop-extra">
        <ul class="tour-tool-list">
          <li><strong>Upload Data:</strong> Drop your volleyball folder to add missing matches. Chat, settings, and tokens are removed in your browser first.</li>
          <li><strong>Glossary:</strong> Plain-English guide to every stat on the site.</li>
          <li><strong>Simple / Advanced:</strong> Switch anytime for scatter plots, Elo timelines, and full tables.</li>
        </ul>
      </div>`;
    }
    return "";
  }

  function bindTourExtras(step) {
    if (step.extra === "finder") {
      const inp = document.getElementById("tour-find-input");
      const listEl = document.getElementById("tour-find-list");
      const clr = document.getElementById("tour-find-clear");
      if (clr) {
        clr.addEventListener("click", () => {
          tourPlayer = null;
          renderTourPopover(tourIndex);
          positionTour();
          const nextInp = document.getElementById("tour-find-input");
          if (nextInp) nextInp.focus();
        });
      }
      if (inp && listEl) {
        inp.addEventListener("input", () => {
          const q = inp.value.trim();
          if (!q) { listEl.innerHTML = ""; listEl.classList.add("hidden"); positionTour(); return; }
          const hits = searchAllPlayers(q).slice(0, 5);
          if (!hits.length) {
            listEl.innerHTML = `<span class="tour-note" style="padding:4px 6px;">No match yet. You can upload your folder later to add yourself.</span>`;
          } else {
            listEl.innerHTML = hits.map((it, i) => {
              const nm = it.mmr ? it.mmr.name : it.pbp.name;
              const id4 = it.mmr ? it.mmr.id : it.pbp.id;
              const meta = it.mmr ? `${Math.round(it.mmr.bt_mmr).toLocaleString()} mmr · ${it.mmr.gp}g` : `${it.pbp.rallies.toLocaleString()}R`;
              return `<button type="button" class="tour-find-item" data-tfind="${i}"><span><strong>${esc(nm)}</strong> <span class="muted">${esc(id4)}</span></span><span class="muted tabnum">${esc(meta)}</span></button>`;
            }).join("");
            listEl.querySelectorAll("[data-tfind]").forEach(btn => btn.addEventListener("click", () => {
              const it = hits[Number(btn.dataset.tfind)];
              if (!it) return;
              tourPlayer = {
                mmrIdx: it.mmr ? it.mmr.idx : -1,
                pbpIdx: it.pbp ? it.pbp.idx : -1,
                name: it.mmr ? it.mmr.name : it.pbp.name,
                pickedInTour: true,
              };
              renderTourPopover(tourIndex);
              positionTour();
              const nextBtn = document.getElementById("tour-next");
              if (nextBtn) nextBtn.focus();
            }));
          }
          listEl.classList.remove("hidden");
          positionTour();
        });
      }
    } else if (step.extra === "pin") {
      const btn = document.getElementById("tour-pin-toggle");
      if (btn) {
        btn.addEventListener("click", () => {
          toggleTourPlayerPin(getTourTargetPlayer());
          renderTourPopover(tourIndex);
          positionTour();
        });
      }
    } else if (step.extra === "subtabs") {
      const noteEl = document.getElementById("tour-pctab-note");
      const tabDesc = {
        matches: "Match history with filters and clickable full Match Recaps.",
        roles: "Team-relative hexagon radar and plain visual bars across every role.",
        duos: "Your most frequent teammates and head-to-head opponents.",
      };
      tourPopoverEl.querySelectorAll("[data-tour-pctab]").forEach(btn => btn.addEventListener("click", () => {
        const sub = btn.dataset.tourPctab;
        state.pcTab = sub;
        renderSimplePlayer();
        tourPopoverEl.querySelectorAll("[data-tour-pctab]").forEach(b => {
          const on = b.dataset.tourPctab === sub;
          b.classList.toggle("is-active", on);
          b.setAttribute("aria-selected", String(on));
        });
        if (noteEl) noteEl.textContent = tabDesc[sub] || "";
        positionTour();
      }));
    }
  }

  function renderTourPopover(idx) {
    if (!tourPopoverEl || idx < 0 || idx >= activeTourSteps.length) return;
    const step = activeTourSteps[idx];
    const isFirst = idx === 0;
    const isLast = idx === activeTourSteps.length - 1;
    const title = typeof step.title === "function" ? step.title() : step.title;
    const pct = Math.round(((idx + 1) / activeTourSteps.length) * 100);
    const tp = getTourTargetPlayer();
    const showOpenCard = isLast && tp && tourPlayer && tourPlayer.pickedInTour && !isTourPlayerPinned(tp);

    tourPopoverEl.innerHTML = `
      <div class="tour-pop-top">
        <h3 id="tour-title">${esc(title)}</h3>
        <button id="tour-skip" type="button" class="tour-close-btn" aria-label="Close tour" title="Close tour (Esc)">${GUIDE_ICONS.close}</button>
      </div>
      <p id="tour-body" class="tour-pop-body">${esc(step.body)}</p>
      ${renderTourExtra(step)}
      <div class="tour-progress" aria-hidden="true"><div class="tour-progress-fill" style="width:${pct}%"></div></div>
      <div class="tour-pop-foot">
        <span class="tour-step-count">${idx + 1} / ${activeTourSteps.length}</span>
        <div class="tour-pop-actions">
          ${isFirst ? `<button id="tour-skip-txt" type="button" class="btn btn-sm">skip</button>` : `<button id="tour-back" type="button" class="btn btn-sm">back</button>`}
          ${showOpenCard ? `<button id="tour-open-card" type="button" class="btn btn-sm">open card</button>` : ""}
          <button id="tour-next" type="button" class="btn btn-sm btn-primary">${isLast ? "done" : "next"}</button>
        </div>
      </div>`;

    const skipBtn = document.getElementById("tour-skip");
    const skipTxt = document.getElementById("tour-skip-txt");
    const backBtn = document.getElementById("tour-back");
    const openBtn = document.getElementById("tour-open-card");
    const nextBtn = document.getElementById("tour-next");
    if (skipBtn) skipBtn.addEventListener("click", () => endTour({ dismissGuide: true, restore: true }));
    if (skipTxt) skipTxt.addEventListener("click", () => endTour({ dismissGuide: true, restore: true }));
    if (backBtn) backBtn.addEventListener("click", () => { if (tourIndex > 0) showTourStep(tourIndex - 1); });
    if (openBtn) openBtn.addEventListener("click", () => endTour({ dismissGuide: true, openCard: true }));
    if (nextBtn) nextBtn.addEventListener("click", () => {
      if (tourIndex + 1 < activeTourSteps.length) showTourStep(tourIndex + 1);
      else endTour({ dismissGuide: true, restore: false });
    });
    bindTourExtras(step);
  }

  function prepareStepView(step, seq) {
    if (step.tab === "player") {
      const tp = getTourTargetPlayer();
      openTourTargetPlayer(tp, step.subTab || "matches");
      if (IS_SPLIT_DATA && tp && tp.mmrIdx >= 0 && mmrPlayers[tp.mmrIdx] && mmrPlayers[tp.mmrIdx].timeline === null) {
        ensurePlayerData(tp.mmrIdx).then(() => {
          if (seq === tourStepSeq && tourIndex >= 0) positionTour();
        }).catch(() => {});
      }
      return;
    }
    if (step.tab === "compare") {
      const tp = getTourTargetPlayer();
      if (tp && tp.mmrIdx >= 0 && mmrPlayers[tp.mmrIdx]) {
        state.simpleCmpA = tp.mmrIdx;
        if (state.simpleCmpB === tp.mmrIdx && mmrPlayers.length > 1) {
          const opp = [...mmrPlayers].filter(m => m.idx !== tp.mmrIdx).sort((a, b) => b.gp - a.gp || b.bt_mmr - a.bt_mmr)[0];
          if (opp) state.simpleCmpB = opp.idx;
        }
      }
      switchSimpleTab("compare", { skipUrl: true, keepScroll: true });
      return;
    }
    if (step.tab === "roles") {
      switchSimpleTab("roles", { skipUrl: true, keepScroll: true });
      return;
    }
    if (step.tab === "home") {
      switchSimpleTab("home", { skipUrl: true, keepScroll: true });
    }
  }

  function showTourStep(idx) {
    if (!tourPopoverEl || idx < 0 || idx >= activeTourSteps.length) { endTour({ dismissGuide: true }); return; }
    tourIndex = idx;
    const seq = ++tourStepSeq;
    const step = activeTourSteps[idx];
    prepareStepView(step, seq);
    const target = resolveStepTarget(step);
    if (!target) {
      if (idx + 1 < activeTourSteps.length) showTourStep(idx + 1);
      else endTour({ dismissGuide: true });
      return;
    }

    renderTourPopover(idx);
    scrollTargetIntoView(target);
    positionTour();
    const reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (tourSettleTimer) clearTimeout(tourSettleTimer);
    if (tourRepositionTimer) clearTimeout(tourRepositionTimer);
    tourSettleTimer = setTimeout(() => { if (seq === tourStepSeq) positionTour(); }, reduced ? 0 : 220);
    tourRepositionTimer = setTimeout(() => { if (seq === tourStepSeq) positionTour(); }, reduced ? 0 : 480);

    const nextBtn = document.getElementById("tour-next");
    if (nextBtn) {
      try { nextBtn.focus({ preventScroll: true }); } catch (_) { nextBtn.focus(); }
    }
  }

  function startSimpleTour(triggerEl = null) {
    if (!tourShieldEl || !tourRingEl || !tourPopoverEl) return;
    tourOrigin = {
      simpleTab: state.simpleTab,
      profileIdx: state.profileIdx,
      simplePbpOnlyIdx: state.simplePbpOnlyIdx,
      pcTab: state.pcTab,
      simpleCmpA: state.simpleCmpA,
      simpleCmpB: state.simpleCmpB,
      scrollY: window.scrollY || 0,
    };
    tourPlayer = null;
    if (state.viewMode !== "simple") setViewMode("simple", { persist: false, syncUrl: false, keepScroll: true });
    activeTourSteps = buildTourSteps();
    if (!activeTourSteps.length) return;
    tourTriggerEl = triggerEl || document.activeElement;
    tourShieldEl.classList.remove("hidden");
    tourRingEl.classList.remove("hidden");
    tourPopoverEl.classList.remove("hidden");
    window.addEventListener("scroll", onTourViewportChange, true);
    window.addEventListener("resize", onTourViewportChange);
    document.addEventListener("keydown", onTourKeydown);
    showTourStep(0);
  }

  function initWelcomeGuide() {
    const box = document.getElementById("s-welcome-guide");
    if (!box) return;
    if (!hasPbp || storageGet(GUIDE_DISMISSED_KEY, "") === "1") {
      box.classList.add("hidden");
      return;
    }
    const pinned = typeof resolvePinnedPlayer === "function" ? resolvePinnedPlayer() : null;
    const hasPinned = !!(pinned && !pinned.missing);
    const finderHtml = hasPinned
      ? ""
      : `<div class="welcome-finder">
          <div class="welcome-finder-field">
            <span class="welcome-finder-ico">${GUIDE_ICONS.search}</span>
            <input id="welcome-player-search" class="welcome-finder-input" type="text" placeholder="Find your Steam name to jump right to your card..." autocomplete="off" aria-label="Find your player profile" />
            <div id="welcome-finder-dd" class="welcome-finder-dd hidden" role="listbox" aria-label="Matching players"></div>
          </div>
          <span class="welcome-finder-note">Or press <kbd class="kbd-hint">/</kbd> anytime to search</span>
        </div>`;
    const roleList = hasBlockers ? "Spikers, Setters, Liberos, Servers, and Blockers" : "Spikers, Setters, Liberos, and Servers";
    box.innerHTML = `
      <div class="welcome-head">
        <div class="welcome-copy">
          <h2>New to Just Volleyball Stats?</h2>
          <p class="muted prose">Take a quick guided tour across every tab on Simple, or jump straight to your profile.</p>
        </div>
        <div class="welcome-actions">
          <button id="welcome-tour-btn" type="button" class="btn btn-sm btn-primary">take guided tour</button>
          <button id="welcome-dismiss-btn" type="button" class="btn btn-sm">dismiss</button>
        </div>
      </div>
      ${finderHtml}
      <div class="welcome-grid">
        <button type="button" class="welcome-step" data-welcome-act="player">
          <span class="welcome-step-top"><span class="welcome-ico">${GUIDE_ICONS.card}</span><span>Player Card</span></span>
          <span class="welcome-desc">See rank, trend graph, match recaps, role shape, and top teammates. Pin yours to keep it on Home.</span>
        </button>
        <button type="button" class="welcome-step" data-welcome-act="roles">
          <span class="welcome-step-top"><span class="welcome-ico">${GUIDE_ICONS.roles}</span><span>Role Leaders</span></span>
          <span class="welcome-desc">Top ${roleList}, graded strictly on each role's touches.</span>
        </button>
        <button type="button" class="welcome-step" data-welcome-act="compare">
          <span class="welcome-step-top"><span class="welcome-ico">${GUIDE_ICONS.compare}</span><span>Head-to-Head</span></span>
          <span class="welcome-desc">Compare any two players side by side with ratings, role bars, and shared match record.</span>
        </button>
        <button type="button" class="welcome-step" data-welcome-act="upload">
          <span class="welcome-step-top"><span class="welcome-ico">${GUIDE_ICONS.upload}</span><span>Upload Matches</span></span>
          <span class="welcome-desc">Drop your volleyball folder to add missing lobbies. Chat, settings, and tokens are stripped locally.</span>
        </button>
      </div>
      <div class="welcome-foot">
        <span>Need plain-English stat definitions or full charts?</span>
        <div class="quick-links">
          <button id="welcome-glossary-btn" type="button" class="quick-link">Quick stats guide</button>
          <span aria-hidden="true">&middot;</span>
          <button id="welcome-about-btn" type="button" class="quick-link">About &amp; privacy</button>
          <span aria-hidden="true">&middot;</span>
          <button id="welcome-adv-btn" type="button" class="quick-link">Switch to Advanced</button>
          <span aria-hidden="true">&middot;</span>
          <a class="quick-link" href="${STATS_DISCORD_URL}" target="_blank" rel="noopener noreferrer">Stats Discord</a>
        </div>
      </div>`;
    box.classList.remove("hidden");

    const tourBtn = document.getElementById("welcome-tour-btn");
    const dismissBtn = document.getElementById("welcome-dismiss-btn");
    const glossBtn = document.getElementById("welcome-glossary-btn");
    const aboutBtn = document.getElementById("welcome-about-btn");
    const advBtn = document.getElementById("welcome-adv-btn");
    if (tourBtn) tourBtn.addEventListener("click", () => startSimpleTour(tourBtn));
    if (dismissBtn) dismissBtn.addEventListener("click", dismissWelcomeGuide);
    if (glossBtn) glossBtn.addEventListener("click", () => { const el = document.getElementById("open-glossary"); if (el) el.click(); });
    if (aboutBtn) aboutBtn.addEventListener("click", () => openAboutPage());
    if (advBtn) advBtn.addEventListener("click", () => setViewMode("advanced"));

    const finderInp = document.getElementById("welcome-player-search");
    const finderDd = document.getElementById("welcome-finder-dd");
    if (finderInp && finderDd) {
      const closeDd = () => { finderDd.classList.add("hidden"); };
      finderInp.addEventListener("input", debounce(() => {
        const q = finderInp.value.trim();
        if (!q) { finderDd.innerHTML = ""; closeDd(); return; }
        const hits = searchAllPlayers(q).slice(0, 6);
        if (!hits.length) {
          finderDd.innerHTML = `<div class="muted" style="padding:8px 10px;">No players match "${esc(q)}". Use Upload Data to add your lobbies.</div>`;
        } else {
          finderDd.innerHTML = hits.map((it, i) => {
            const nm = it.mmr ? it.mmr.name : it.pbp.name;
            const id4 = it.mmr ? it.mmr.id : it.pbp.id;
            const meta = it.mmr ? `${Math.round(it.mmr.bt_mmr).toLocaleString()} mmr · ${it.mmr.gp}g` : `${it.pbp.rallies.toLocaleString()}R`;
            return `<button type="button" role="option" class="dd-item" data-wfind="${i}"><span><strong>${esc(nm)}</strong> <span class="muted">${esc(id4)}</span></span><span class="tabnum muted">${esc(meta)}</span></button>`;
          }).join("");
          finderDd.querySelectorAll("[data-wfind]").forEach(btn => btn.addEventListener("click", () => {
            const it = hits[Number(btn.dataset.wfind)];
            if (!it) return;
            closeDd();
            if (it.mmr) openSimplePlayer(it.mmr.idx);
            else if (it.pbp) openSimplePbpPlayer(it.pbp.idx);
          }));
        }
        finderDd.classList.remove("hidden");
      }, 120));
      finderInp.addEventListener("keydown", e => {
        if (e.key === "Escape") { finderInp.value = ""; closeDd(); finderInp.blur(); }
        else if (e.key === "Enter") {
          const top = searchAllPlayers(finderInp.value.trim())[0];
          if (top) {
            e.preventDefault();
            closeDd();
            if (top.mmr) openSimplePlayer(top.mmr.idx);
            else if (top.pbp) openSimplePbpPlayer(top.pbp.idx);
          }
        }
      });
      document.addEventListener("click", e => {
        if (!finderInp.contains(e.target) && !finderDd.contains(e.target)) closeDd();
      });
    }

    box.querySelectorAll("[data-welcome-act]").forEach(btn => {
      btn.addEventListener("click", () => {
        const act = btn.dataset.welcomeAct;
        if (act === "player") {
          const tp = getTourTargetPlayer();
          if (tp && tp.mmrIdx >= 0) openSimplePlayer(tp.mmrIdx);
          else if (tp && tp.pbpIdx >= 0) openSimplePbpPlayer(tp.pbpIdx);
          else switchSimpleTab("player");
        } else if (act === "roles") {
          switchSimpleTab("roles");
        } else if (act === "compare") {
          switchSimpleTab("compare");
        } else if (act === "upload") {
          const trigger = document.getElementById("open-upload");
          if (trigger) trigger.click();
        }
      });
    });
  }

  if (tourShieldEl) tourShieldEl.addEventListener("click", () => endTour({ dismissGuide: true, restore: true }));
  const footerGuideBtn = document.getElementById("footer-guide");
  if (footerGuideBtn) footerGuideBtn.addEventListener("click", () => startSimpleTour(footerGuideBtn));
  window.startSimpleTour = startSimpleTour;
  initWelcomeGuide();
