  // ABOUT PAGE & FOOTER SOCIAL WIRING
  const STATS_DISCORD_URL = "https://discord.gg/3jnJx8TZR7";
  const KOFI_URL = "https://ko-fi.com/orangew0518";
  const KOFI_ICON = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M17 8h1a4 4 0 0 1 0 8h-1"/><path d="M3 8h14v9a4 4 0 0 1-4 4H7a4 4 0 0 1-4-4Z"/><line x1="6" y1="2" x2="6" y2="4"/><line x1="10" y1="2" x2="10" y2="4"/><line x1="14" y1="2" x2="14" y2="4"/></svg>`;
  const X_ICON = `<svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M18.244 2.25h3.308l-7.227 8.26 8.502 11.24H16.17l-5.214-6.817L4.99 21.75H1.68l7.73-8.835L1.254 2.25H8.08l4.713 6.231zm-1.161 17.52h1.833L7.084 4.126H5.117z"/></svg>`;
  const DISCORD_ICON = `<svg width="15" height="15" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M20.317 4.37a19.79 19.79 0 0 0-4.885-1.515.074.074 0 0 0-.079.037c-.21.375-.444.864-.608 1.25a18.27 18.27 0 0 0-5.487 0 12.64 12.64 0 0 0-.617-1.25.077.077 0 0 0-.079-.037A19.74 19.74 0 0 0 3.677 4.37a.07.07 0 0 0-.032.027C.533 9.046-.32 13.58.099 18.057a.082.082 0 0 0 .031.057 19.9 19.9 0 0 0 5.993 3.03.078.078 0 0 0 .084-.028c.462-.63.874-1.295 1.226-1.994a.076.076 0 0 0-.041-.106 13.1 13.1 0 0 1-1.872-.892.077.077 0 0 1-.008-.128c.126-.094.252-.192.372-.292a.074.074 0 0 1 .077-.01c3.928 1.793 8.18 1.793 12.062 0a.074.074 0 0 1 .078.01c.12.1.246.198.373.292a.077.077 0 0 1-.006.127 12.3 12.3 0 0 1-1.873.892.077.077 0 0 0-.041.107c.36.698.772 1.362 1.225 1.993a.076.076 0 0 0 .084.028 19.84 19.84 0 0 0 6.002-3.03.077.077 0 0 0 .032-.054c.5-5.177-.838-9.674-3.549-13.66a.06.06 0 0 0-.031-.03zM8.02 15.33c-1.183 0-2.157-1.085-2.157-2.419 0-1.333.956-2.419 2.157-2.419 1.21 0 2.176 1.096 2.157 2.42 0 1.333-.956 2.418-2.157 2.418zm7.975 0c-1.183 0-2.157-1.085-2.157-2.419 0-1.333.955-2.419 2.157-2.419 1.21 0 2.176 1.096 2.157 2.42 0 1.333-.946 2.418-2.157 2.418z"/></svg>`;
  const STEAM_ICON = `<svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M11.979 0C5.678 0 .511 4.86.022 11.037l6.432 2.658a3.387 3.387 0 0 1 1.912-.59c.064 0 .127.003.19.008l2.861-4.142V8.91a4.528 4.528 0 0 1 4.524-4.524c2.494 0 4.524 2.031 4.524 4.527s-2.03 4.525-4.524 4.525h-.105l-4.076 2.911c0 .052.004.105.004.159 0 1.875-1.515 3.396-3.39 3.396-1.635 0-3.016-1.173-3.331-2.727L.436 15.27C1.862 20.307 6.486 24 11.979 24c6.627 0 11.999-5.373 11.999-12S18.606 0 11.979 0zM7.54 18.21l-1.473-.61c.262.543.714.999 1.314 1.25 1.297.539 2.793-.076 3.332-1.375.263-.63.264-1.319.005-1.949s-.75-1.121-1.377-1.383c-.624-.26-1.29-.249-1.878-.03l1.523.63c.956.4 1.409 1.5 1.009 2.455-.397.957-1.497 1.41-2.454 1.012zm8.401-6.298c1.662 0 3.015-1.353 3.015-3.017 0-1.665-1.353-3.018-3.015-3.018-1.665 0-3.016 1.353-3.016 3.018 0 1.664 1.351 3.017 3.016 3.017zm0-5.284c1.249 0 2.264 1.017 2.264 2.267a2.266 2.266 0 0 1-2.264 2.265 2.266 2.266 0 0 1-2.264-2.265 2.267 2.267 0 0 1 2.264-2.267z"/></svg>`;

  function bindCopyDiscord(root) {
    root.querySelectorAll("[data-copy-discord]").forEach(btn => {
      if (btn.dataset.boundCopy) return;
      btn.dataset.boundCopy = "1";
      btn.addEventListener("click", () => {
        const handle = btn.dataset.copyDiscord || "OrangeW";
        const lbl = btn.querySelector("[data-discord-lbl]");
        copyText(handle, btn, lbl, `Copied "${handle}"`);
      });
    });
  }

  function renderAboutPage() {
    const el = document.getElementById("page-about");
    if (!el) return;
    const isAdv = state.viewMode === "advanced";
    const backTarget = (state.prevAdvTab && state.prevAdvTab !== "about") ? state.prevAdvTab : (hasPbp ? "scatter" : "profile");
    const roleListText = hasBlockers
      ? "Spikers, Setters, Liberos, Servers, and Blockers"
      : "Spikers, Setters, Liberos, and Servers";

    el.innerHTML = `
      <div class="panel">
        <div class="between">
          <h2>about just volleyball stats</h2>
          <div class="row">
            <button id="about-start-tour" type="button" class="btn btn-sm btn-primary">take 5-step tour</button>
            ${isAdv ? `<button id="about-back-adv" type="button" class="btn btn-sm">back to dashboard</button>` : ""}
          </div>
        </div>
        <p class="prose">
          Just Volleyball Stats is an <strong>unofficial, fan-made</strong> leaderboard and player tracker for <em>Just Volleyball</em>, created by <strong>OrangeW</strong>. It is not affiliated with, sponsored by, or endorsed by <strong>temkosoft</strong>, the developer of <em>Just Volleyball</em>. The game, its name, art, and trademarks belong to their creators.
        </p>
        <div class="about-grid-3">
          <div class="about-tile">
            <b>No mods</b>
            <span>Uses only the standard save and replay files the game already stores on your PC.</span>
          </div>
          <div class="about-tile">
            <b>Community uploaded</b>
            <span>Each uploaded match includes everyone in that lobby, so every upload helps fill out the stats.</span>
          </div>
          <div class="about-tile">
            <b>4v4 &amp; 5v5 online</b>
            <span>Tracks online 4v4 and 5v5 matches across leaderboards, player cards, and role rankings.</span>
          </div>
        </div>
      </div>

      <div class="grid-2">
        <div class="panel">
          <h3>How the data works</h3>
          <p class="prose muted">
            When you play <em>Just Volleyball</em>, the game saves your match history (<code>profiles.json</code>) and recent replays (<code>.vbr</code> files) on your PC. Because Just Volleyball automatically clears older <code>.vbr</code> replays, each upload only contains your last ~75 matches of replay data.
          </p>
          <p class="prose muted">
            Players share those files with the <strong>Upload Data</strong> button. Everything is cleaned in your browser before uploading: no chat logs, settings, keybinds, Steam tokens, raw 30 fps pose frames, or animation clip dumps (only match stats, contacts, coordinates, compact key-moment snapshots, and derived gameplay state like airborne, dive lock, stamina, block hit, and spin).
          </p>
          <p class="prose muted">
            Free to use with no accounts and no ads, and full SteamIDs are never shown (only display names and the last 4 digits). Because stats come from player uploads, not every match you play will appear unless someone in that lobby uploads it, and formats or ratings can change after game updates.
          </p>
          <div class="row" style="margin-top:4px;">
            <button id="about-open-upload" type="button" class="btn btn-sm btn-yellow">upload your matches</button>
          </div>
        </div>

        <div class="panel">
          <h3>How ratings work (short version)</h3>
          <ul class="about-list">
            <li><strong>Skill Rating (MMR):</strong> Goes up when you win and down when you lose, adjusted for how strong both teams were.</li>
            <li><strong>Overall Impact (VPM):</strong> Estimates how many extra points per 100 rallies a player adds over an average player (<code>0.0</code> is average; <code>+</code> is above average).</li>
            <li><strong>Role Leaders:</strong> Grades ${roleListText} strictly on the touches for that role.</li>
            <li><strong>Small sample protection:</strong> Players with fewer matches stay closer to average until they build up more games, so one lucky or unlucky match will not skew the rankings.</li>
          </ul>
          <div class="row" style="margin-top:4px;">
            <button id="about-open-glossary" type="button" class="btn btn-sm">open stats guide</button>
            ${hasPbp ? `<button id="about-open-method" type="button" class="btn btn-sm btn-ghost">view methodology (advanced)</button>` : ""}
          </div>
        </div>
      </div>

      <div class="grid-2">
        <div class="panel">
          <h3>Community &amp; creator</h3>
          <p class="prose muted">
            Join the <strong>Just Volleyball Stats Discord</strong> for updates, feedback, and upload help, or reach out to <strong>OrangeW</strong> directly on Twitter / X or Discord.
          </p>
          <div class="about-contact-row">
            <a class="btn btn-sm btn-discord about-contact-btn" href="${STATS_DISCORD_URL}" target="_blank" rel="noopener noreferrer">
              ${DISCORD_ICON}
              <span>Join Stats Discord</span>
            </a>
            <a class="btn btn-sm btn-primary about-contact-btn" href="https://x.com/OrangeW_" target="_blank" rel="noopener noreferrer">
              ${X_ICON}
              <span>@OrangeW_ on Twitter / X</span>
            </a>
            <button type="button" class="btn btn-sm about-contact-btn" data-copy-discord="OrangeW" title="Click to copy Discord username: OrangeW">
              ${DISCORD_ICON}
              <span data-discord-lbl>'OrangeW' on Discord</span>
            </button>
            <a class="btn btn-sm about-contact-btn" href="${KOFI_URL}" target="_blank" rel="noopener noreferrer">
              ${KOFI_ICON}
              <span>Support on Ko-fi</span>
            </a>
          </div>
          <p class="muted" style="font-size:0.78rem;margin-top:auto;">Note: portions of this site's code and data pipeline were written with AI coding assistance.</p>
        </div>

        <div class="panel">
          <h3>Official Just Volleyball links</h3>
          <p class="prose muted">
            Play <em>Just Volleyball</em> on Steam or follow temkosoft's official channels below.
          </p>
          <div class="about-contact-row">
            <a class="btn btn-sm about-contact-btn" href="https://store.steampowered.com/app/5037200/just_volleyball/" target="_blank" rel="noopener noreferrer">
              ${STEAM_ICON}
              <span>Just Volleyball on Steam</span>
            </a>
            <a class="btn btn-sm about-contact-btn" href="https://discord.gg/kKT98kf2wV" target="_blank" rel="noopener noreferrer">
              ${DISCORD_ICON}
              <span>Official Discord</span>
            </a>
            <a class="btn btn-sm about-contact-btn" href="https://x.com/temkosoft" target="_blank" rel="noopener noreferrer">
              ${X_ICON}
              <span>@temkosoft</span>
            </a>
          </div>
        </div>
      </div>`;

    bindCopyDiscord(el);
    const tourBtn = document.getElementById("about-start-tour");
    if (tourBtn) tourBtn.addEventListener("click", () => startSimpleTour(tourBtn));
    const backBtn = document.getElementById("about-back-adv");
    if (backBtn) backBtn.addEventListener("click", () => switchTab(backTarget));
    const upBtn = document.getElementById("about-open-upload");
    if (upBtn) upBtn.addEventListener("click", () => { const trigger = document.getElementById("open-upload"); if (trigger) trigger.click(); });
    const glBtn = document.getElementById("about-open-glossary");
    if (glBtn) glBtn.addEventListener("click", () => { const trigger = document.getElementById("open-glossary"); if (trigger) trigger.click(); });
    const mdBtn = document.getElementById("about-open-method");
    if (mdBtn) mdBtn.addEventListener("click", () => setViewMode("advanced", { targetTab: "engine" }));
  }

  function openAboutPage(opts = {}) {
    if (state.viewMode === "simple") switchSimpleTab("about", opts);
    else switchTab("about", opts);
  }

  // FIRST-TIME WELCOME GUIDE & 5-STEP SIMPLE TOUR
  const GUIDE_DISMISSED_KEY = "jv_guide_dismissed";
  const TOUR_STEPS = [
    {
      sel: "#main-search-wrap",
      title: "Search any player",
      body: "Start by finding yourself or a teammate. Type a Steam name or last 4 digits (or press / anywhere) to open their Player Card."
    },
    {
      sel: "#nav-tabs-simple",
      title: "Switch between Simple pages",
      body: "Browse Home for overall leaders and recent lobbies, Player Card for match logs and duos, Role Leaders for position ranks, and Head-to-Head for 1v1 comparisons."
    },
    {
      sel: "#simple-home .grid-12 > .panel:first-child",
      title: "Top players & recent matches",
      body: "Flip between Overall Impact (VPM) and All Players (MMR), click any player row to inspect their card, or open a recent match on the right for the full lobby recap."
    },
    {
      sel: "#mode-toggle",
      title: "Simple vs Advanced & Glossary",
      body: "Stay in Simple for clean summaries, or switch to Advanced for scatter plots, Elo timelines, and formula sliders. Open Glossary anytime if a stat term is unfamiliar."
    },
    {
      sel: "#open-upload",
      title: "Upload your matches",
      body: "Stats come from community uploads. If your lobbies are missing, click Upload Data and drop your volleyball folder: your browser strips chat, settings, and tokens locally before sending."
    }
  ];

  const tourShieldEl = document.getElementById("tour-shield");
  const tourRingEl = document.getElementById("tour-ring");
  const tourPopoverEl = document.getElementById("tour-popover");
  let activeTourSteps = [];
  let tourIndex = -1;
  let tourTriggerEl = null;
  let tourSettleTimer = 0;

  function dismissWelcomeGuide() {
    storageSet(GUIDE_DISMISSED_KEY, "1");
    const box = document.getElementById("s-welcome-guide");
    if (box) box.classList.add("hidden");
  }

  function getVisibleTourSteps() {
    return TOUR_STEPS.filter(step => {
      const el = document.querySelector(step.sel);
      if (!el || el.closest(".hidden")) return false;
      const rect = el.getBoundingClientRect();
      return rect.width > 0 && rect.height > 0;
    });
  }

  function positionTour() {
    if (tourIndex < 0 || tourIndex >= activeTourSteps.length || !tourRingEl || !tourPopoverEl) return;
    const step = activeTourSteps[tourIndex];
    const target = document.querySelector(step.sel);
    if (!target) { endTour({ dismissGuide: false }); return; }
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
      const popW = tourPopoverEl.offsetWidth || 360;
      const popH = tourPopoverEl.offsetHeight || 190;
      const left = Math.max(12, Math.min(vw - popW - 12, rect.left));
      const roomBelow = vh - (rect.bottom + 14);
      const roomAbove = rect.top - 14;
      let top;
      if (roomBelow >= popH + 12 || roomBelow >= roomAbove) {
        top = Math.min(vh - popH - 12, rect.bottom + 14);
      } else {
        top = Math.max(12, rect.top - popH - 14);
      }
      top = Math.max(12, Math.min(vh - popH - 12, top));
      tourPopoverEl.style.left = `${left}px`;
      tourPopoverEl.style.top = `${top}px`;
    } else {
      tourPopoverEl.style.left = "";
      tourPopoverEl.style.top = "";
    }
  }

  const onTourViewportChange = rafThrottle(() => positionTour());

  function onTourKeydown(e) {
    if (tourIndex < 0) return;
    if (e.key === "Escape") {
      e.preventDefault();
      endTour({ dismissGuide: true });
    } else if (e.key === "ArrowRight") {
      if (tourIndex + 1 < activeTourSteps.length) showTourStep(tourIndex + 1);
    } else if (e.key === "ArrowLeft") {
      if (tourIndex > 0) showTourStep(tourIndex - 1);
    }
  }

  function endTour({ dismissGuide = true } = {}) {
    tourIndex = -1;
    activeTourSteps = [];
    if (tourSettleTimer) { clearTimeout(tourSettleTimer); tourSettleTimer = 0; }
    if (tourShieldEl) tourShieldEl.classList.add("hidden");
    if (tourRingEl) tourRingEl.classList.add("hidden");
    if (tourPopoverEl) tourPopoverEl.classList.add("hidden");
    window.removeEventListener("scroll", onTourViewportChange, true);
    window.removeEventListener("resize", onTourViewportChange);
    document.removeEventListener("keydown", onTourKeydown);
    if (dismissGuide) dismissWelcomeGuide();
    if (tourTriggerEl && tourTriggerEl.isConnected) {
      try { tourTriggerEl.focus({ preventScroll: true }); } catch (_) { tourTriggerEl.focus(); }
    }
    tourTriggerEl = null;
  }

  function showTourStep(idx) {
    if (!tourPopoverEl || idx < 0 || idx >= activeTourSteps.length) { endTour({ dismissGuide: true }); return; }
    tourIndex = idx;
    const step = activeTourSteps[idx];
    const target = document.querySelector(step.sel);
    if (!target) { endTour({ dismissGuide: true }); return; }

    const isFirst = idx === 0;
    const isLast = idx === activeTourSteps.length - 1;
    tourPopoverEl.innerHTML = `
      <div class="tour-pop-head">
        <span class="tour-step-count">Step ${idx + 1} of ${activeTourSteps.length}</span>
        <button id="tour-skip" type="button" class="btn btn-sm">skip</button>
      </div>
      <h3 id="tour-title">${esc(step.title)}</h3>
      <p id="tour-body" class="tour-pop-body">${esc(step.body)}</p>
      <div class="tour-pop-actions">
        <button id="tour-back" type="button" class="btn btn-sm"${isFirst ? " disabled" : ""}>back</button>
        <button id="tour-next" type="button" class="btn btn-sm btn-primary">${isLast ? "done" : "next"}</button>
      </div>`;

    const skipBtn = document.getElementById("tour-skip");
    const backBtn = document.getElementById("tour-back");
    const nextBtn = document.getElementById("tour-next");
    if (skipBtn) skipBtn.addEventListener("click", () => endTour({ dismissGuide: true }));
    if (backBtn) backBtn.addEventListener("click", () => { if (tourIndex > 0) showTourStep(tourIndex - 1); });
    if (nextBtn) nextBtn.addEventListener("click", () => {
      if (tourIndex + 1 < activeTourSteps.length) showTourStep(tourIndex + 1);
      else endTour({ dismissGuide: true });
    });

    const reducedMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    target.scrollIntoView({ behavior: reducedMotion ? "auto" : "smooth", block: "center", inline: "nearest" });
    positionTour();
    if (tourSettleTimer) clearTimeout(tourSettleTimer);
    tourSettleTimer = setTimeout(positionTour, reducedMotion ? 0 : 260);
    if (nextBtn) {
      try { nextBtn.focus({ preventScroll: true }); } catch (_) { nextBtn.focus(); }
    }
  }

  function startSimpleTour(triggerEl = null) {
    if (!tourShieldEl || !tourRingEl || !tourPopoverEl) return;
    if (state.viewMode !== "simple") setViewMode("simple", { persist: false, syncUrl: false, keepScroll: true });
    if (state.simpleTab !== "home") switchSimpleTab("home", { skipUrl: true, keepScroll: true });
    activeTourSteps = getVisibleTourSteps();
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
    box.innerHTML = `
      <div class="welcome-head">
        <div class="welcome-copy">
          <h2>New to Just Volleyball Stats?</h2>
          <p class="muted prose">Here is a quick overview of what you can explore in Simple mode.</p>
        </div>
        <div class="welcome-actions">
          <button id="welcome-tour-btn" type="button" class="btn btn-sm btn-primary">take 5-step tour</button>
          <button id="welcome-dismiss-btn" type="button" class="btn btn-sm">dismiss</button>
        </div>
      </div>
      <div class="welcome-grid">
        <button type="button" class="welcome-step" data-welcome-act="search">
          <span class="welcome-step-top"><span class="welcome-num">1</span><span>Find yourself</span></span>
          <span class="welcome-desc">Type your Steam name above (or press /) to open your Player Card, match log, and top teammates.</span>
        </button>
        <button type="button" class="welcome-step" data-welcome-act="roles">
          <span class="welcome-step-top"><span class="welcome-num">2</span><span>Check leaderboards</span></span>
          <span class="welcome-desc">Browse Home for top overall players and recent lobbies, or Role Leaders for Spiker, Setter, Libero, Server, and Blocker ranks.</span>
        </button>
        <button type="button" class="welcome-step" data-welcome-act="compare">
          <span class="welcome-step-top"><span class="welcome-num">3</span><span>Compare 1v1</span></span>
          <span class="welcome-desc">Open Head-to-Head to place any two players side by side across ratings, role grades, and direct record.</span>
        </button>
        <button type="button" class="welcome-step" data-welcome-act="upload">
          <span class="welcome-step-top"><span class="welcome-num">4</span><span>Add missing matches</span></span>
          <span class="welcome-desc">Drop your volleyball folder in Upload Data. Chat logs, settings, and tokens are stripped in your browser first.</span>
        </button>
      </div>
      <div class="welcome-foot">
        <span>Want metric definitions or full analytical charts?</span>
        <div class="quick-links">
          <button id="welcome-glossary-btn" type="button" class="quick-link">Open stats guide</button>
          <span aria-hidden="true">&middot;</span>
          <button id="welcome-adv-btn" type="button" class="quick-link">Switch to Advanced</button>
          <span aria-hidden="true">&middot;</span>
          <a class="quick-link" href="${STATS_DISCORD_URL}" target="_blank" rel="noopener noreferrer">Join Stats Discord</a>
        </div>
      </div>`;
    box.classList.remove("hidden");

    const tourBtn = document.getElementById("welcome-tour-btn");
    const dismissBtn = document.getElementById("welcome-dismiss-btn");
    const glossBtn = document.getElementById("welcome-glossary-btn");
    const advBtn = document.getElementById("welcome-adv-btn");
    if (tourBtn) tourBtn.addEventListener("click", () => startSimpleTour(tourBtn));
    if (dismissBtn) dismissBtn.addEventListener("click", dismissWelcomeGuide);
    if (glossBtn) glossBtn.addEventListener("click", () => { const el = document.getElementById("open-glossary"); if (el) el.click(); });
    if (advBtn) advBtn.addEventListener("click", () => setViewMode("advanced"));

    box.querySelectorAll("[data-welcome-act]").forEach(btn => {
      btn.addEventListener("click", () => {
        const act = btn.dataset.welcomeAct;
        if (act === "search") {
          const inp = document.getElementById("main-player-search");
          if (inp) { inp.scrollIntoView({ behavior: "smooth", block: "center" }); inp.focus(); }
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

  if (tourShieldEl) tourShieldEl.addEventListener("click", () => endTour({ dismissGuide: true }));
  const footerGuideBtn = document.getElementById("footer-guide");
  if (footerGuideBtn) footerGuideBtn.addEventListener("click", () => startSimpleTour(footerGuideBtn));
  const footerAboutBtn = document.getElementById("footer-about");
  if (footerAboutBtn) footerAboutBtn.addEventListener("click", () => openAboutPage());
  bindCopyDiscord(document.querySelector(".site-footer") || document);
  initWelcomeGuide();
