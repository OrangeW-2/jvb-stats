  // MATCH RECAP MODAL
  const matchModalEl = document.getElementById("match-modal");
  const closeMatchBtn = document.getElementById("close-match-modal");
  const matchCopyBtn = document.getElementById("match-copy-link");

  function closeMatchModal(opts = {}) {
    state.openMatchIdx = -1;
    if (matchModalEl) closeModal(matchModalEl);
    if (!opts.skipUrl && typeof syncUrlState === "function") syncUrlState({ push: false });
  }

  function openMatchModal(matchIdx, opts = {}) {
    const body = document.getElementById("match-modal-body");
    if (!matchModalEl || !body) return;
    if (!Number.isInteger(matchIdx) || matchIdx < 0) return;
    state.openMatchIdx = matchIdx;
    matchModalEl.dataset.loadingMatch = String(matchIdx);
    const m = getMatchByIdx(matchIdx);
    if (IS_SPLIT_DATA && (!m || MATCH_GRADES[String(matchIdx)] === undefined)) {
      body.innerHTML = `<p class="muted">Loading match recap...</p>`;
      const modalBox = matchModalEl.querySelector(".modal-box");
    if (modalBox) modalBox.style.maxWidth = "780px";
    openModal(matchModalEl, closeMatchBtn);
      ensureMatchData(matchIdx).then(() => {
        if (!matchModalEl.classList.contains("hidden") && matchModalEl.dataset.loadingMatch === String(matchIdx)) {
          openMatchModal(matchIdx, { skipUrl: true });
        }
      }).catch(err => {
        if (!matchModalEl.classList.contains("hidden") && matchModalEl.dataset.loadingMatch === String(matchIdx)) {
          const msg = err && err.message ? err.message : String(err);
          body.innerHTML = `<p class="neg">Failed to load match recap (${esc(msg)}).</p><button type="button" class="btn btn-sm" id="match-modal-retry">Retry</button>`;
          const rBtn = document.getElementById("match-modal-retry");
          if (rBtn) rBtn.addEventListener("click", () => openMatchModal(matchIdx, { skipUrl: true }));
        }
      });
      if (!opts.skipUrl && typeof syncUrlState === "function") syncUrlState({ push: false });
      return;
    }
    if (!m) {
      body.innerHTML = `<p class="muted">Match data unavailable.</p>`;
      const modalBox = matchModalEl.querySelector(".modal-box");
    if (modalBox) modalBox.style.maxWidth = "780px";
    openModal(matchModalEl, closeMatchBtn);
      return;
    }
    const [ts, mode, stage, sa, sb, wA, tA, tB, isRanked] = m;
    const winTeam = wA ? tA : tB, loseTeam = wA ? tB : tA;
    const wScore = wA ? sa : sb, lScore = wA ? sb : sa;
    const winSide = wA ? 0 : 1;

    const rosterBtns = team => team.map(idx => idx < 0
      ? `<span class="muted" style="font-size:var(--text-sm);">[CPU]</span>`
      : `<button type="button" class="quick-link" data-modal-mmr="${idx}">${esc(mmrPlayers[idx].name)} <span class="muted tabnum" style="font-weight:600;">(${Math.round(mmrPlayers[idx].bt_mmr)})</span></button>`
    ).join("<br/>");

    const grades = MATCH_GRADES[String(matchIdx)];
    let gradeHtml = "";
    if (grades && grades.length) {
      const sorted = [...grades].sort((a, b) => ((a[2] === winSide ? 0 : 1) - (b[2] === winSide ? 0 : 1)) || (b[4] - a[4]));
      const fmtRole = (v, n) => v !== null ? `${fmt(v, 1, true)} <span class="muted">(${n})</span>` : "-";
      const fmtLib = (v, n, r) => {
        if (v === null) return "-";
        const hasSc = r.length > 19 && r[18] !== null && r[18] !== undefined;
        const hasTq = r.length > 20 && r[20] !== null && r[20] !== undefined;
        const scTip = hasSc
          ? `Combined defense (touch qual + own saves vs untouched drops in your zone, no credit for teammate rescues). ${hasTq ? `Touches only: ${fmt(r[20], 1, true)} (${n}) · ` : ""}Coverage: ${fmt(r[18], 1, true)} · Est. untouched: ${fmt(r[19], 1)}`
          : "";
        return `<span${scTip ? ` title="${esc(scTip)}"` : ""}>${fmt(v, 1, true)} <span class="muted">(${n})</span></span>${hasSc ? `<div class="muted" style="font-size:10px;line-height:1.15;">${hasTq ? `T:${fmt(r[20], 1, true)} · ` : `SC:${fmt(r[18], 1, true)} · `}u:${fmt(r[19], 1)}</div>` : ""}`;
      };
      const fmtSet = (v, n, r) => {
        if (v === null) return "-";
        const hasSub = r.length > 17 && r[17] !== undefined;
        const sub = hasSub
          ? `Pure Set ${r[13] !== null ? fmt(r[13], 1, true) : "-"} · 2T ${r[14] !== null ? fmt(r[14], 1, true) : "-"} (${r[15]}) · Ast ${r[16]}/${r[17]}`
          : "";
        return `<span${sub ? ` title="${esc(sub)}"` : ""}>${fmt(v, 1, true)} <span class="muted">(${n})</span></span>${hasSub ? `<div class="muted" style="font-size:10px;line-height:1.15;">P:${r[13] !== null ? fmt(r[13], 1, true) : "-"} · 2T:${r[15]} · A:${r[16]}</div>` : ""}`;
      };
      const fmtBlk = (v, n) => (v !== null && v !== undefined && n > 0) ? `<span class="${v >= 0 ? "pos" : "neg"}">${fmt(v, 2, true)}</span> <span class="muted">(${n})</span>` : "-";
      gradeHtml = `<div>
        <h3 style="margin-bottom:8px;">player impact breakdown</h3>
        <div class="tbl-wrap" style="max-height:300px;">
          <table class="tabnum">
            <thead><tr><th class="left">Player</th><th class="left">Team</th><th>Rallies</th><th title="Expected team points added in this match">Impact (EPA)</th><th>Spiker</th><th>Setter</th><th title="Combined defense (touch quality + own saves vs untouched drops in your zone) on tracked matches; touch quality only on older matches without snapshots.">Libero</th><th title="Total blocking EPA added in this match (block count)">Block</th></tr></thead>
            <tbody>${sorted.map(r => {
              const nm = safeName(r[0], "");
              const isWin = r[2] === winSide;
              const pMatch = r[1] < 0 ? players.find(p => p.name === nm) : null;
              const canClick = r[1] >= 0 || !!pMatch;
              return `<tr class="${canClick ? "clickable" : ""}" data-modal-mmr="${r[1]}" data-modal-pbp="${pMatch ? pMatch.idx : -1}"${canClick ? ' tabindex="0"' : ""}>
                <td class="left"><b>${esc(nm)}</b></td>
                <td class="left"><span class="${isWin ? "pos" : "neg"}" style="font-weight:700;">${isWin ? "Win" : "Loss"}</span></td>
                <td class="right">${r[3]}</td>
                <td class="right ${r[4] >= 0 ? "pos" : "neg"}"><b>${fmt(r[4], 2, true)}</b></td>
                <td class="right">${fmtRole(r[5], r[6])}</td>
                <td class="right">${fmtSet(r[7], r[8], r)}</td>
                <td class="right">${fmtLib(r[9], r[10], r)}</td>
                <td class="right">${fmtBlk(r[11], r[12])}</td>
              </tr>`;
            }).join("")}</tbody>
          </table>
        </div>
      </div>`;
    } else {
      gradeHtml = `<p class="muted">Play-by-play player breakdown was not recorded for this match.</p>`;
    }

    body.innerHTML = `
      <div class="s-sb-strip">
        <span class="s-pill-home">${esc(teamPillLabel(winTeam, -1))}</span>
        <span class="s-pill-score">${wScore} - ${lScore}</span>
        <span class="s-pill-away">${esc(teamPillLabel(loseTeam, -1))}</span>
      </div>
      <div class="row muted tabnum" style="gap:8px;justify-content:center;">
        ${isRanked ? `<span class="ranked-tag">ranked</span>` : ""}
        <span>${esc(mode)}</span><span>·</span><span>${esc(stage)}</span><span>·</span><span>${esc(ts)}</span>
      </div>
      <div class="s-h2h-pair">
        <div class="s-h2h-side"><div class="pc-stat-card-hdr" style="color:var(--pos);">winning team</div><div>${rosterBtns(winTeam)}</div></div>
        <div class="s-h2h-side"><div class="pc-stat-card-hdr" style="color:var(--neg);">losing team</div><div>${rosterBtns(loseTeam)}</div></div>
      </div>
      ${gradeHtml}`;

    body.querySelectorAll("[data-modal-mmr]").forEach(el => {
      const mIdx = Number(el.dataset.modalMmr), pIdx = Number(el.dataset.modalPbp ?? -1);
      if (mIdx >= 0) {
        const act = () => { closeMatchModal({ skipUrl: true }); openSimplePlayer(mIdx); };
        el.addEventListener("click", act);
        bindKeyActivate(el, act);
      } else if (pIdx >= 0) {
        const act = () => { closeMatchModal({ skipUrl: true }); openSimplePbpPlayer(pIdx); };
        el.addEventListener("click", act);
        bindKeyActivate(el, act);
      }
    });
    const modalBox = matchModalEl.querySelector(".modal-box");
    if (modalBox) modalBox.style.maxWidth = "780px";
    openModal(matchModalEl, closeMatchBtn);
    if (!opts.skipUrl && typeof syncUrlState === "function") syncUrlState({ push: false });
  }

  if (closeMatchBtn) closeMatchBtn.addEventListener("click", () => closeMatchModal());
  if (matchModalEl) matchModalEl.addEventListener("click", e => { if (e.target === matchModalEl) closeMatchModal(); });
  if (matchCopyBtn) {
    matchCopyBtn.addEventListener("click", () => {
      if (typeof syncUrlState === "function") syncUrlState({ push: false });
      const u = new URL(window.location.href);
      if (state.openMatchIdx >= 0) u.searchParams.set("match", String(state.openMatchIdx));
      copyText(u.toString(), matchCopyBtn, null, "Copied link");
    });
  }
  document.addEventListener("keydown", e => {
    if (e.key === "Escape" && matchModalEl && !matchModalEl.classList.contains("hidden")) closeMatchModal();
  });
