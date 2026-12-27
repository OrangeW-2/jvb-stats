  // BIRTHDAY OVERLAY (triggers on every visit whose local date is Dec 28)
  (function initBirthdayOverlay() {
    const BDAY_MONTH = 11; // December (0-indexed)
    const BDAY_DAY = 28;
    const HOLD_MS = 3700;
    const FADE_MS = 850;
    const CLEANUP_MS = HOLD_MS + FADE_MS + 100;
    const SECOND_BURST_MS = 380;
    const GRAVITY = 560;
    const AIR_DRAG = 0.985;
    const COLORS = ["#45d05e", "#ffd426", "#2563eb", "#f97316", "#ec4899", "#a855f7", "#ef4444", "#38bdf8"];

    const now = new Date();
    if (now.getMonth() !== BDAY_MONTH || now.getDate() !== BDAY_DAY) return;

    const SVG_NS = "http://www.w3.org/2000/svg";
    const reducedMotion = typeof window.matchMedia === "function"
      && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

    const overlay = document.createElement("div");
    overlay.id = "bday-overlay";
    overlay.className = "bday-overlay";
    overlay.setAttribute("role", "status");
    overlay.setAttribute("aria-live", "polite");

    const canvas = document.createElement("canvas");
    canvas.className = "bday-canvas";
    canvas.setAttribute("aria-hidden", "true");

    const balloonLayer = document.createElement("div");
    balloonLayer.className = "bday-balloons";
    balloonLayer.setAttribute("aria-hidden", "true");

    // Flank the viewport so the centered message stays readable.
    const balloonSpecs = [
      { x: 5,  w: 68, color: "#ec4899", delay: 0.00, dur: 4.5, sway: 14, rot: 5, restY: 20 },
      { x: 12, w: 80, color: "#2563eb", delay: 0.14, dur: 4.1, sway: 18, rot: 6, restY: 56 },
      { x: 19, w: 62, color: "#45d05e", delay: 0.28, dur: 4.7, sway: 12, rot: 4, restY: 12 },
      { x: 26, w: 72, color: "#f97316", delay: 0.06, dur: 4.3, sway: 16, rot: 5, restY: 66 },
      { x: 34, w: 58, color: "#a855f7", delay: 0.42, dur: 4.9, sway: 15, rot: 4, restY: 8 },
      { x: 66, w: 60, color: "#38bdf8", delay: 0.36, dur: 4.8, sway: 15, rot: 4, restY: 10 },
      { x: 74, w: 74, color: "#ef4444", delay: 0.10, dur: 4.2, sway: 16, rot: 6, restY: 64 },
      { x: 81, w: 64, color: "#ffd426", delay: 0.24, dur: 4.6, sway: 13, rot: 5, restY: 16 },
      { x: 88, w: 82, color: "#45d05e", delay: 0.04, dur: 4.0, sway: 18, rot: 5, restY: 52 },
      { x: 95, w: 66, color: "#ec4899", delay: 0.30, dur: 4.5, sway: 14, rot: 6, restY: 26 },
    ];

    function svgEl(tag, attrs) {
      const el = document.createElementNS(SVG_NS, tag);
      for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, String(v));
      return el;
    }

    function createBalloon(spec) {
      const wrap = document.createElement("div");
      wrap.className = "bday-balloon";
      wrap.style.setProperty("--bday-x", `${spec.x}%`);
      wrap.style.setProperty("--bday-w", `${spec.w}px`);
      wrap.style.setProperty("--bday-dur", `${spec.dur}s`);
      wrap.style.setProperty("--bday-delay", `${spec.delay}s`);
      wrap.style.setProperty("--bday-sway", `${spec.sway}px`);
      wrap.style.setProperty("--bday-sway-dur", `${(1.8 + (spec.x % 5) * 0.2).toFixed(1)}s`);
      wrap.style.setProperty("--bday-rot", `${spec.rot}deg`);
      wrap.style.setProperty("--bday-rest-y", `${spec.restY}%`);

      const sway = document.createElement("div");
      sway.className = "bday-balloon-sway";
      const svg = svgEl("svg", { viewBox: "0 0 64 132", width: 64, height: 132, fill: "none" });
      svg.appendChild(svgEl("path", {
        d: "M32 69 C24 85, 40 99, 29 116 C25 122, 31 127, 33 131",
        stroke: "#334155", "stroke-width": 2, "stroke-linecap": "round", opacity: 0.72,
      }));
      svg.appendChild(svgEl("path", {
        d: "M32 63 L27 71 L37 71 Z",
        fill: spec.color, stroke: "#111827", "stroke-width": 2.2, "stroke-linejoin": "round",
      }));
      svg.appendChild(svgEl("ellipse", {
        cx: 32, cy: 33, rx: 25, ry: 30,
        fill: spec.color, stroke: "#111827", "stroke-width": 2.4,
      }));
      svg.appendChild(svgEl("path", {
        d: "M19 20 C16 25, 16 32, 18 37",
        stroke: "rgba(255,255,255,0.62)", "stroke-width": 4.2, "stroke-linecap": "round",
      }));
      svg.appendChild(svgEl("circle", { cx: 23, cy: 13, r: 2.3, fill: "rgba(255,255,255,0.68)" }));
      sway.appendChild(svg);
      wrap.appendChild(sway);
      return wrap;
    }

    function createSparkle(cls, fill) {
      const svg = svgEl("svg", { class: `bday-sparkle ${cls}`, viewBox: "0 0 24 24", "aria-hidden": "true" });
      svg.appendChild(svgEl("path", {
        d: "M12 1 L14.8 9.2 L23 12 L14.8 14.8 L12 23 L9.2 14.8 L1 12 L9.2 9.2 Z",
        fill, stroke: "#111827", "stroke-width": 1.6, "stroke-linejoin": "round",
      }));
      return svg;
    }

    for (const spec of balloonSpecs) balloonLayer.appendChild(createBalloon(spec));

    const stage = document.createElement("div");
    stage.className = "bday-stage";
    const banner = document.createElement("div");
    banner.className = "bday-banner";
    banner.textContent = "its my birthday! woo!";
    banner.appendChild(createSparkle("bday-sparkle-l", "#45d05e"));
    banner.appendChild(createSparkle("bday-sparkle-r", "#ec4899"));
    stage.appendChild(banner);

    overlay.append(canvas, balloonLayer, stage);
    document.body.appendChild(overlay);

    const particles = [];
    const ctx = canvas.getContext("2d");
    let width = 0;
    let height = 0;
    let rafId = 0;
    let lastTs = 0;
    let burstTimer = 0;

    function resizeCanvas() {
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      width = window.innerWidth;
      height = window.innerHeight;
      canvas.width = Math.round(width * dpr);
      canvas.height = Math.round(height * dpr);
      if (ctx) ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    }

    function spawnBurst(originX, originY, count, baseAngle, spread, minSpd, maxSpd) {
      for (let i = 0; i < count; i++) {
        const angle = baseAngle + (Math.random() - 0.5) * spread;
        const speed = minSpd + Math.random() * (maxSpd - minSpd);
        const shapeRoll = Math.random();
        particles.push({
          x: originX + (Math.random() - 0.5) * 28,
          y: originY + (Math.random() - 0.5) * 20,
          vx: Math.cos(angle) * speed,
          vy: Math.sin(angle) * speed,
          w: shapeRoll < 0.25 ? 8 : 7 + Math.random() * 6,
          h: shapeRoll < 0.25 ? 8 : shapeRoll < 0.6 ? 12 + Math.random() * 6 : 4 + Math.random() * 3,
          circle: shapeRoll < 0.25,
          color: COLORS[Math.floor(Math.random() * COLORS.length)],
          rot: Math.random() * Math.PI * 2,
          vrot: (Math.random() - 0.5) * 11,
          tilt: Math.random() * Math.PI * 2,
          vtilt: (Math.random() - 0.5) * 9,
        });
      }
    }

    function drawStaticConfetti() {
      if (!ctx) return;
      ctx.clearRect(0, 0, width, height);
      for (let i = 0; i < 65; i++) {
        ctx.save();
        ctx.translate(Math.random() * width, Math.random() * height);
        ctx.rotate(Math.random() * Math.PI * 2);
        ctx.fillStyle = COLORS[i % COLORS.length];
        ctx.fillRect(-5, -3, 10, 6);
        ctx.restore();
      }
    }

    function tick(ts) {
      if (!ctx) return;
      const dt = Math.max(0, Math.min((ts - lastTs) / 1000, 0.05));
      lastTs = ts;
      ctx.clearRect(0, 0, width, height);

      for (let i = particles.length - 1; i >= 0; i--) {
        const p = particles[i];
        p.vx *= Math.pow(AIR_DRAG, dt * 60);
        p.vy = p.vy * Math.pow(AIR_DRAG, dt * 60) + GRAVITY * dt;
        p.x += p.vx * dt;
        p.y += p.vy * dt;
        p.rot += p.vrot * dt;
        p.tilt += p.vtilt * dt;

        if (p.y > height + 40) {
          particles.splice(i, 1);
          continue;
        }

        const scaleY = 0.2 + Math.abs(Math.cos(p.tilt)) * 0.8;
        ctx.save();
        ctx.translate(p.x, p.y);
        ctx.rotate(p.rot);
        ctx.scale(1, scaleY);
        ctx.fillStyle = p.color;
        if (p.circle) {
          ctx.beginPath();
          ctx.arc(0, 0, p.w * 0.45, 0, Math.PI * 2);
          ctx.fill();
        } else {
          ctx.fillRect(-p.w / 2, -p.h / 2, p.w, p.h);
        }
        ctx.restore();
      }

      rafId = requestAnimationFrame(tick);
    }

    resizeCanvas();
    window.addEventListener("resize", resizeCanvas);

    if (reducedMotion) {
      drawStaticConfetti();
    } else if (ctx) {
      const mobileScale = width < 640 ? 0.72 : 1;
      spawnBurst(width * 0.16, height * 0.62, 58, -Math.PI * 0.34, 0.85, 360 * mobileScale, 820 * mobileScale);
      spawnBurst(width * 0.84, height * 0.62, 58, -Math.PI * 0.66, 0.85, 360 * mobileScale, 820 * mobileScale);
      spawnBurst(width * 0.5, height * 0.48, 42, -Math.PI / 2, Math.PI * 1.15, 220 * mobileScale, 560 * mobileScale);

      burstTimer = window.setTimeout(() => {
        spawnBurst(width * 0.3, height * 0.22, 34, Math.PI * 0.36, 1.3, 120 * mobileScale, 360 * mobileScale);
        spawnBurst(width * 0.7, height * 0.22, 34, Math.PI * 0.64, 1.3, 120 * mobileScale, 360 * mobileScale);
      }, SECOND_BURST_MS);

      lastTs = performance.now();
      rafId = requestAnimationFrame(tick);
    }

    window.setTimeout(() => {
      overlay.classList.add("is-fading");
    }, HOLD_MS);

    window.setTimeout(() => {
      if (burstTimer) window.clearTimeout(burstTimer);
      if (rafId) cancelAnimationFrame(rafId);
      window.removeEventListener("resize", resizeCanvas);
      overlay.remove();
    }, CLEANUP_MS);
  })();
