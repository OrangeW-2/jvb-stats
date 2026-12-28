  // WHAT'S NEW / CHANGELOG MODAL (powered by CHANGELOG.md at build time)
  (function initChangelogModal() {
    const SEEN_KEY = "jv_changelog_seen";
    const modal = document.getElementById("changelog-modal");
    const titleEl = document.getElementById("changelog-modal-title");
    const bodyEl = document.getElementById("changelog-modal-body");
    const closeBtn = document.getElementById("close-changelog");
    const openBtn = document.getElementById("footer-changelog");
    const entries = Array.isArray(SITE_DATA.changelog) ? SITE_DATA.changelog : [];
    if (!modal || !bodyEl || !entries.length) {
      if (openBtn) openBtn.classList.add("hidden");
      return;
    }

    const latest = entries[0];

    function fmtInline(raw) {
      return esc(String(raw || ""))
        .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
        .replace(/`([^`]+)`/g, "<code>$1</code>");
    }

    function safeImgSrc(raw) {
      const s = String(raw || "").trim();
      if (!s) return "";
      if (/^[a-zA-Z0-9._/-]+$/.test(s) && !s.includes("..")) return s;
      return "";
    }

    function renderImg(src, alt, isLatest) {
      const imgSrc = safeImgSrc(src);
      if (!imgSrc) return "";
      return `<img src="${esc(imgSrc)}" alt="${esc(alt)}" loading="${isLatest ? "eager" : "lazy"}" decoding="async" style="width:100%;height:auto;display:block;border-radius:10px;border:1px solid var(--line);" />`;
    }

    function renderEntry(entry, isLatest) {
      let inner = "";
      if (Array.isArray(entry.blocks) && entry.blocks.length) {
        inner = entry.blocks.map(b => {
          if (b.type === "image") return renderImg(b.src, b.alt || entry.title, isLatest);
          if (b.type === "list" && Array.isArray(b.items) && b.items.length) {
            return `<ul class="about-list" style="margin:0;padding-left:18px;display:flex;flex-direction:column;gap:6px;">${b.items.map(item => `<li>${fmtInline(item)}</li>`).join("")}</ul>`;
          }
          return "";
        }).join("");
      } else {
        const imgHtml = renderImg(entry.image, entry.image_alt || entry.title, isLatest);
        const listHtml = (entry.items || []).map(item => `<li>${fmtInline(item)}</li>`).join("");
        inner = `${imgHtml}${listHtml ? `<ul class="about-list" style="margin:0;padding-left:18px;display:flex;flex-direction:column;gap:6px;">${listHtml}</ul>` : ""}`;
      }
      const head = isLatest
        ? `<div class="between" style="gap:10px;align-items:baseline;flex-wrap:wrap;"><h3 style="margin:0;">${esc(entry.title)}</h3><span class="muted tabnum">${esc(entry.date)}</span></div>`
        : `<summary style="cursor:pointer;font-weight:700;padding:4px 0;">${esc(entry.date)} &mdash; ${esc(entry.title)}</summary>`;
      if (isLatest) {
        return `<div style="display:flex;flex-direction:column;gap:12px;">${head}${inner}</div>`;
      }
      return `<details style="border-top:1px solid var(--line);padding-top:10px;">${head}<div style="display:flex;flex-direction:column;gap:10px;margin-top:8px;">${inner}</div></details>`;
    }

    function markSeen() {
      try { localStorage.setItem(SEEN_KEY, String(latest.id || latest.date || "")); } catch (_) {}
    }

    function closeChangelog() {
      markSeen();
      closeModal(modal);
    }

    function openChangelog() {
      if (titleEl) titleEl.textContent = "What's new";
      const olderHtml = entries.slice(1).map(e => renderEntry(e, false)).join("");
      bodyEl.innerHTML = [
        renderEntry(latest, true),
        olderHtml,
        `<div class="between" style="padding-top:10px;border-top:1px solid var(--line);gap:10px;flex-wrap:wrap;">` +
          `<a class="muted" href="CHANGELOG.md" target="_blank" rel="noopener noreferrer" style="text-decoration:underline;">Read full CHANGELOG.md</a>` +
          `<button id="changelog-got-it" type="button" class="btn btn-sm btn-primary">Got it</button>` +
        `</div>`,
      ].join("");
      const gotIt = document.getElementById("changelog-got-it");
      if (gotIt) gotIt.addEventListener("click", closeChangelog);
      openModal(modal, gotIt || closeBtn);
    }

    if (closeBtn) closeBtn.addEventListener("click", closeChangelog);
    if (openBtn) openBtn.addEventListener("click", () => openChangelog());
    modal.addEventListener("click", e => { if (e.target === modal) closeChangelog(); });
    document.addEventListener("keydown", e => {
      if (e.key === "Escape" && !modal.classList.contains("hidden")) closeChangelog();
    });

    window.openChangelogModal = openChangelog;

    const params = new URLSearchParams(window.location.search || "");
    const hasDirectMatch = (params.get("match") || params.get("m") || "").trim() !== "";
    let seenId = "";
    let isBrandNewVisitor = false;
    try {
      seenId = localStorage.getItem(SEEN_KEY) || "";
      isBrandNewVisitor = !seenId && !localStorage.getItem("jv_guide_dismissed") && !localStorage.getItem("jv_my_profile_v1");
    } catch (_) {}
    const currentId = String(latest.id || latest.date || "");
    if (!hasDirectMatch && !isBrandNewVisitor && !isAnyModalOpen() && currentId && seenId !== currentId) {
      openChangelog();
    }
  })();
