/* ==========================================================================
   Tombola Webapp — Client Application
   - Gestione ruoli isolata per scheda (sessionStorage):
       1) Tabellone (al massimo 1 attivo lato server, con heartbeat + release)
       2) Giocatore (max 1 cartella per utente, predisposto a più cartelle)
   - Animazione Panariello su Canvas + rotazione numeri sincronizzata alla velocità
   - Sintesi audio Web Audio API + lettura vocale italiana opzionale
   - Sincronizzazione real-time via Server-Sent Events (/api/events)
   ========================================================================== */

(() => {
  "use strict";

  const STORAGE_KEYS = {
    role: "tombola_role",
    boardToken: "tombola_board_token",
    boardName: "tombola_board_name",
    playerToken: "tombola_player_token",
    playerName: "tombola_player_name",
    autoMark: "tombola_auto_mark",
  };

  // Stato client
  const app = {
    role: null, // null | 'board' | 'player'
    boardToken: sessionStorage.getItem(STORAGE_KEYS.boardToken) || null,
    playerToken: sessionStorage.getItem(STORAGE_KEYS.playerToken) || null,
    state: null,
    player: null,
    smorfia: {},
    sse: null,
    heartbeatTimer: null,
    localNextDrawAt: null, // performance.now() timestamp della prossima estrazione automatica
    localNextDrawTotalMs: null,
    overviewCollapsed: false,
    isAnimating: false,
    lastAnimatedKey: null,
    soundEnabled: true,
    voiceEnabled: false,
    autoMark: sessionStorage.getItem(STORAGE_KEYS.autoMark) !== "false",
    audioCtx: null,
    boardDrum: null,
    playerDrum: null,
    confettiParticles: [],
    confettiRunning: false,
  };

  const $ = (id) => document.getElementById(id);

  // ========================================================================
  // Audio sintetizzato (Web Audio API, zero file esterni) + Voce Italiana
  // ========================================================================
  function ensureAudioCtx() {
    if (!app.soundEnabled) return null;
    if (!app.audioCtx) {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (Ctx) app.audioCtx = new Ctx();
    }
    if (app.audioCtx && app.audioCtx.state === "suspended") {
      app.audioCtx.resume().catch(() => {});
    }
    return app.audioCtx;
  }

  function playTickSound(pitch = 420) {
    const ctx = ensureAudioCtx();
    if (!ctx) return;
    const now = ctx.currentTime;
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = "triangle";
    osc.frequency.setValueAtTime(pitch, now);
    osc.frequency.exponentialRampToValueAtTime(pitch * 0.65, now + 0.04);
    gain.gain.setValueAtTime(0.06, now);
    gain.gain.exponentialRampToValueAtTime(0.001, now + 0.045);
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start(now);
    osc.stop(now + 0.05);
  }

  function playRevealSound() {
    const ctx = ensureAudioCtx();
    if (!ctx) return;
    const now = ctx.currentTime;
    [523.25, 659.25, 783.99].forEach((freq, i) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "sine";
      osc.frequency.setValueAtTime(freq, now + i * 0.055);
      gain.gain.setValueAtTime(0.09, now + i * 0.055);
      gain.gain.exponentialRampToValueAtTime(0.001, now + i * 0.055 + 0.28);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(now + i * 0.055);
      osc.stop(now + i * 0.055 + 0.3);
    });
  }

  function playPrizeFanfare() {
    const ctx = ensureAudioCtx();
    if (!ctx) return;
    const now = ctx.currentTime;
    const notes = [523.25, 659.25, 783.99, 1046.5, 783.99, 1046.5];
    const times = [0, 0.1, 0.2, 0.32, 0.48, 0.6];
    notes.forEach((freq, idx) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "triangle";
      osc.frequency.setValueAtTime(freq, now + times[idx]);
      gain.gain.setValueAtTime(0.12, now + times[idx]);
      gain.gain.exponentialRampToValueAtTime(0.001, now + times[idx] + 0.36);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(now + times[idx]);
      osc.stop(now + times[idx] + 0.38);
    });
  }

  function speakNumber(number, smorfiaText) {
    if (!app.voiceEnabled || !("speechSynthesis" in window)) return;
    try {
      window.speechSynthesis.cancel();
      const utter = new SpeechSynthesisUtterance(`${number}. ${smorfiaText || ""}`);
      utter.lang = "it-IT";
      utter.rate = 1.04;
      window.speechSynthesis.speak(utter);
    } catch {
      // Ignora se non supportato
    }
  }

  // ========================================================================
  // Panariello / Estrattore animato su Canvas
  // ========================================================================
  class PanarielloDrum {
    constructor(canvas) {
      this.canvas = canvas;
      this.ctx = canvas.getContext("2d");
      this.w = canvas.width;
      this.h = canvas.height;
      this.cx = this.w / 2;
      this.cy = this.h / 2;
      this.radius = this.w / 2 - 12;
      this.spinning = false;
      this.spinSpeed = 1;
      this.angle = 0;
      this.balls = [];
      this._initBalls();
      this._loop = this._loop.bind(this);
      requestAnimationFrame(this._loop);
    }

    _initBalls() {
      const count = this.w >= 140 ? 18 : 10;
      const palette = ["#fdf6e3", "#f7da8c", "#f3d49b", "#e8c474", "#f9e9c2"];
      this.balls = [];
      for (let i = 0; i < count; i++) {
        const a = (Math.PI * 2 * i) / count;
        const dist = (0.25 + Math.random() * 0.55) * this.radius;
        this.balls.push({
          x: this.cx + Math.cos(a) * dist,
          y: this.cy + Math.sin(a) * dist,
          vx: (Math.random() - 0.5) * 1.1,
          vy: (Math.random() - 0.5) * 1.1,
          r: this.w >= 140 ? 11 : 7,
          num: Math.floor(Math.random() * 90) + 1,
          color: palette[i % palette.length],
        });
      }
    }

    setSpinning(active, speedMultiplier = 1) {
      this.spinning = active;
      this.spinSpeed = speedMultiplier;
      if (active) {
        for (const b of this.balls) {
          const boost = 3.2 * speedMultiplier;
          b.vx = (Math.random() - 0.5) * boost * 2;
          b.vy = (Math.random() - 0.5) * boost * 2;
          b.num = Math.floor(Math.random() * 90) + 1;
        }
      }
    }

    _loop() {
      const ctx = this.ctx;
      ctx.clearRect(0, 0, this.w, this.h);

      // Rotazione del cestello
      const rotDelta = this.spinning ? 0.08 * this.spinSpeed : 0.006;
      this.angle += rotDelta;

      // Raggi metallici del cestello rotante
      ctx.save();
      ctx.translate(this.cx, this.cy);
      ctx.rotate(this.angle);
      ctx.strokeStyle = "rgba(228, 181, 84, 0.28)";
      ctx.lineWidth = 1.5;
      for (let i = 0; i < 6; i++) {
        const theta = (Math.PI * i) / 3;
        ctx.beginPath();
        ctx.moveTo(Math.cos(theta) * -this.radius, Math.sin(theta) * -this.radius);
        ctx.lineTo(Math.cos(theta) * this.radius, Math.sin(theta) * this.radius);
        ctx.stroke();
      }
      ctx.restore();

      // Fisica delle palline nel panariello
      for (const b of this.balls) {
        if (this.spinning) {
          // Forza centrifuga / mescolamento
          b.vx += (Math.random() - 0.5) * 0.7 * this.spinSpeed;
          b.vy += (Math.random() - 0.5) * 0.7 * this.spinSpeed;
          const maxV = 5.5 * Math.min(2.2, this.spinSpeed);
          b.vx = Math.max(-maxV, Math.min(maxV, b.vx));
          b.vy = Math.max(-maxV, Math.min(maxV, b.vy));
        } else {
          // Moto dolce a riposo + leggera gravità
          b.vy += 0.04;
          b.vx *= 0.985;
          b.vy *= 0.985;
        }

        b.x += b.vx;
        b.y += b.vy;

        // Rimbalzo sul bordo circolare
        const dx = b.x - this.cx;
        const dy = b.y - this.cy;
        const dist = Math.hypot(dx, dy);
        const maxDist = this.radius - b.r - 2;
        if (dist > maxDist && dist > 0) {
          const nx = dx / dist;
          const ny = dy / dist;
          b.x = this.cx + nx * maxDist;
          b.y = this.cy + ny * maxDist;
          const dot = b.vx * nx + b.vy * ny;
          b.vx -= 1.85 * dot * nx;
          b.vy -= 1.85 * dot * ny;
        }

        // Disegno pallina
        ctx.beginPath();
        ctx.arc(b.x, b.y, b.r, 0, Math.PI * 2);
        ctx.fillStyle = b.color;
        ctx.fill();
        ctx.lineWidth = 1.2;
        ctx.strokeStyle = "#b68425";
        ctx.stroke();

        if (this.w >= 140) {
          ctx.fillStyle = "#2b1806";
          ctx.font = "bold 9px sans-serif";
          ctx.textAlign = "center";
          ctx.textBaseline = "middle";
          ctx.fillText(String(b.num), b.x, b.y + 0.5);
        }
      }

      // Riflesso vetro del panariello
      const grad = ctx.createRadialGradient(
        this.cx - this.radius * 0.35,
        this.cy - this.radius * 0.35,
        4,
        this.cx,
        this.cy,
        this.radius
      );
      grad.addColorStop(0, "rgba(255, 255, 255, 0.2)");
      grad.addColorStop(0.5, "rgba(255, 255, 255, 0.02)");
      grad.addColorStop(1, "rgba(0, 0, 0, 0.25)");
      ctx.beginPath();
      ctx.arc(this.cx, this.cy, this.radius + 2, 0, Math.PI * 2);
      ctx.fillStyle = grad;
      ctx.fill();

      requestAnimationFrame(this._loop);
    }
  }

  // ========================================================================
  // Confetti celebrativi per i premi
  // ========================================================================
  function launchConfetti(count = 110) {
    const canvas = $("confetti-canvas");
    const ctx = canvas.getContext("2d");
    canvas.width = window.innerWidth;
    canvas.height = window.innerHeight;
    const colors = ["#f7da8c", "#e4b554", "#e54848", "#34d399", "#fdf6e3", "#fbbf24"];

    for (let i = 0; i < count; i++) {
      app.confettiParticles.push({
        x: canvas.width * (0.2 + Math.random() * 0.6),
        y: -20 - Math.random() * 120,
        vx: (Math.random() - 0.5) * 7,
        vy: 2.5 + Math.random() * 5,
        size: 6 + Math.random() * 7,
        rot: Math.random() * Math.PI * 2,
        vrot: (Math.random() - 0.5) * 0.25,
        color: colors[i % colors.length],
        life: 1,
      });
    }

    if (app.confettiRunning) return;
    app.confettiRunning = true;

    function step() {
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      app.confettiParticles = app.confettiParticles.filter((p) => p.y < canvas.height + 30 && p.life > 0.02);
      for (const p of app.confettiParticles) {
        p.x += p.vx;
        p.y += p.vy;
        p.vy += 0.09;
        p.rot += p.vrot;
        p.life *= 0.992;
        ctx.save();
        ctx.translate(p.x, p.y);
        ctx.rotate(p.rot);
        ctx.globalAlpha = Math.min(1, p.life);
        ctx.fillStyle = p.color;
        ctx.fillRect(-p.size / 2, -p.size / 3, p.size, p.size * 0.66);
        ctx.restore();
      }
      if (app.confettiParticles.length > 0) {
        requestAnimationFrame(step);
      } else {
        app.confettiRunning = false;
        ctx.clearRect(0, 0, canvas.width, canvas.height);
      }
    }
    requestAnimationFrame(step);
  }

  // ========================================================================
  // Helpers API & UI Toasts
  // ========================================================================
  async function apiPost(path, payload = {}) {
    const res = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json().catch(() => ({ ok: false, error: "Risposta non valida dal server." }));
    return { status: res.status, data };
  }

  async function apiGet(path) {
    const res = await fetch(path, { cache: "no-store" });
    const data = await res.json().catch(() => ({ ok: false, error: "Risposta non valida dal server." }));
    return { status: res.status, data };
  }

  let statusToastTimer = null;
  function showStatusToast(message, isError = false) {
    const el = $("status-toast");
    el.textContent = message;
    el.classList.toggle("error", isError);
    el.classList.remove("hidden");
    clearTimeout(statusToastTimer);
    statusToastTimer = setTimeout(() => el.classList.add("hidden"), 4200);
  }

  let prizeToastTimer = null;
  function showPrizeToast(newPrizes) {
    if (!newPrizes || newPrizes.length === 0) return;
    const latest = newPrizes[newPrizes.length - 1];
    const winnersNames = latest.winners.map((w) => w.owner_name).join(", ");
    $("prize-toast-icon").textContent = latest.key === "tombola" ? "★" : "✦";
    $("prize-toast-title").textContent = `${latest.label.toUpperCase()}!`;
    $("prize-toast-detail").textContent =
      `Vinto da ${winnersNames} con il numero ${latest.won_at_number}` +
      (latest.amount > 0 ? ` (${formatEuro(latest.amount)})` : "");

    const toast = $("prize-toast");
    toast.classList.remove("hidden");
    clearTimeout(prizeToastTimer);
    prizeToastTimer = setTimeout(
      () => toast.classList.add("hidden"),
      latest.key === "tombola" ? 8000 : 5200
    );

    playPrizeFanfare();
    launchConfetti(latest.key === "tombola" ? 200 : 100);
  }

  function formatEuro(val) {
    const num = Number(val || 0);
    return `€ ${num.toFixed(2).replace(".", ",")}`;
  }

  function formatSeconds(ms) {
    return `${(Number(ms) / 1000).toFixed(1)}s`;
  }

  // ========================================================================
  // Gestione Viste
  // ========================================================================
  function showView(viewName) {
    $("view-landing").classList.toggle("hidden", viewName !== "landing");
    $("view-board").classList.toggle("hidden", viewName !== "board");
    $("view-player").classList.toggle("hidden", viewName !== "player");
  }

  // ========================================================================
  // Costruzione Griglia Tabellone 1-90 (6 Cartelle 3x5)
  // ========================================================================
  function buildBoardGrid() {
    const container = $("tombola-board-grid");
    container.innerHTML = "";
    const roman = ["I", "II", "III", "IV", "V", "VI"];
    let blockIndex = 0;

    for (let blockRow = 0; blockRow < 3; blockRow++) {
      for (let blockCol = 0; blockCol < 2; blockCol++) {
        const blockEl = document.createElement("div");
        blockEl.className = "board-block";

        const startNum = blockRow * 30 + blockCol * 5 + 1;
        const endNum = startNum + 24;
        const header = document.createElement("div");
        header.className = "board-block-label";
        header.innerHTML = `<span>Cartella ${roman[blockIndex]}</span><span>${startNum}–${endNum}</span>`;
        blockEl.appendChild(header);

        const cellsWrap = document.createElement("div");
        cellsWrap.className = "board-block-cells";
        for (let r = 0; r < 3; r++) {
          const base = (blockRow * 3 + r) * 10 + blockCol * 5 + 1;
          for (let n = base; n < base + 5; n++) {
            const cell = document.createElement("div");
            cell.className = "board-cell";
            cell.dataset.num = String(n);
            cell.textContent = String(n);
            cellsWrap.appendChild(cell);
          }
        }
        blockEl.appendChild(cellsWrap);
        container.appendChild(blockEl);
        blockIndex++;
      }
    }
  }

  function buildHistoryModalGrid() {
    const container = $("modal-history-grid");
    container.innerHTML = "";
    for (let n = 1; n <= 90; n++) {
      const cell = document.createElement("div");
      cell.className = "mini-board-cell";
      cell.dataset.num = String(n);
      cell.textContent = String(n);
      container.appendChild(cell);
    }
  }

  function buildPlayerOverviewGrid() {
    const container = $("player-overview-grid");
    container.innerHTML = "";
    const roman = ["I", "II", "III", "IV", "V", "VI"];
    let blockIndex = 0;

    for (let blockRow = 0; blockRow < 3; blockRow++) {
      for (let blockCol = 0; blockCol < 2; blockCol++) {
        const blockEl = document.createElement("div");
        blockEl.className = "overview-block";

        const startNum = blockRow * 30 + blockCol * 5 + 1;
        const endNum = startNum + 24;
        const header = document.createElement("div");
        header.className = "overview-block-label";
        header.innerHTML = `<span>Cartella ${roman[blockIndex]}</span><span>${startNum}–${endNum}</span>`;
        blockEl.appendChild(header);

        const cellsWrap = document.createElement("div");
        cellsWrap.className = "overview-block-cells";
        for (let r = 0; r < 3; r++) {
          const base = (blockRow * 3 + r) * 10 + blockCol * 5 + 1;
          for (let n = base; n < base + 5; n++) {
            const cell = document.createElement("div");
            cell.className = "overview-cell";
            cell.dataset.num = String(n);
            cell.textContent = String(n);
            cellsWrap.appendChild(cell);
          }
        }
        blockEl.appendChild(cellsWrap);
        container.appendChild(blockEl);
        blockIndex++;
      }
    }
  }

  function syncServerCountdown(settings) {
    if (!settings || !settings.auto_running || settings.next_draw_in_ms === null || settings.next_draw_in_ms === undefined) {
      app.localNextDrawAt = null;
      app.localNextDrawTotalMs = null;
      return;
    }
    app.localNextDrawAt = performance.now() + Number(settings.next_draw_in_ms);
    app.localNextDrawTotalMs = Number(
      settings.next_draw_total_ms || settings.effective_interval_ms || settings.auto_interval_ms || 4000
    );
  }

  function updateCountdownDisplay() {
    const s = app.state;
    const targets = [
      {
        box: $("board-timer-box"),
        label: $("board-timer-label"),
        value: $("board-timer-value"),
        fill: $("board-timer-fill"),
        manualText: "Manuale — premi Estrai",
      },
      {
        box: $("player-timer-box"),
        label: $("player-timer-label"),
        value: $("player-timer-value"),
        fill: $("player-timer-fill"),
        manualText: "Manuale (Banditore)",
      },
    ];

    for (const t of targets) {
      if (!t.box) continue;
      t.box.classList.remove("active", "drawing", "manual");

      if (!s || s.status === "finished" || s.remaining_count === 0) {
        t.box.classList.add("manual");
        t.label.textContent = "Prossima estrazione";
        t.value.textContent = s && s.status === "finished" ? "Partita conclusa" : "In attesa";
        t.fill.style.width = "0%";
        continue;
      }

      if (app.isAnimating) {
        t.box.classList.add("drawing");
        t.label.textContent = "Estrazione";
        t.value.textContent = "In corso...";
        t.fill.style.width = "100%";
        continue;
      }

      if (s.settings && s.settings.auto_running && app.localNextDrawAt !== null) {
        const remainingMs = Math.max(0, app.localNextDrawAt - performance.now());
        const totalMs = Math.max(250, app.localNextDrawTotalMs || s.settings.effective_interval_ms || 4000);
        const pct = Math.max(0, Math.min(100, (remainingMs / totalMs) * 100));

        t.box.classList.add("active");
        t.label.textContent = "Prossimo numero tra";
        t.value.textContent = remainingMs <= 50 ? "Estrazione..." : `${(remainingMs / 1000).toFixed(1)}s`;
        t.fill.style.width = `${pct.toFixed(1)}%`;
      } else {
        t.box.classList.add("manual");
        t.label.textContent = "Prossima estrazione";
        t.value.textContent = t.manualText;
        t.fill.style.width = "0%";
      }
    }
  }

  // ========================================================================
  // Rendering Stato Globale su Landing, Tabellone e Giocatore
  // ========================================================================
  function renderAll() {
    if (!app.state) return;
    renderLanding();
    if (app.role === "board") {
      renderBoardView();
    } else if (app.role === "player") {
      renderPlayerView();
    }
    renderHistoryModal();
  }

  function renderLanding() {
    const s = app.state;
    const boardActive = s.board.active;
    const badge = $("board-availability-badge");
    const btnClaim = $("btn-claim-board");
    const lockedNote = $("board-locked-note");

    if (boardActive) {
      badge.textContent = `● Attivo (${s.board.holder_name})`;
      badge.className = "availability-badge occupied";
      btnClaim.disabled = true;
      lockedNote.textContent =
        `Il tabellone è già in uso da "${s.board.holder_name}". ` +
        "È consentito al massimo 1 tabellone alla volta: potrai aprirlo quando verrà rilasciato.";
      lockedNote.classList.remove("hidden");
    } else {
      badge.textContent = "● Disponibile";
      badge.className = "availability-badge available";
      btnClaim.disabled = false;
      lockedNote.classList.add("hidden");
    }

    const pCount = s.players.count;
    $("players-count-badge").textContent =
      pCount === 1 ? "1 giocatore in sala" : `${pCount} giocatori in sala`;

    const statusMap = {
      waiting: "In attesa di iniziare",
      playing: "Partita in corso",
      finished: "Partita conclusa",
    };
    const cardsLabel = s.players.cards_sold === 1 ? "1 cartella in gioco" : `${s.players.cards_sold} cartelle in gioco`;
    $("landing-room-summary").textContent =
      `Partita #${s.game_id} • ${statusMap[s.status] || s.status} • ` +
      `${s.drawn.length}/90 estratti • ${cardsLabel}`;
  }

  function renderBoardView() {
    const s = app.state;
    $("board-holder-label").textContent = s.board.holder_name || "Banditore";
    $("board-game-label").textContent = `Partita #${s.game_id}`;
    $("board-drawn-count").textContent = String(s.drawn.length);
    $("board-remaining-count").textContent = String(s.remaining_count);

    // Griglia 1-90 (non aggiorniamo l'ultimo numero mentre è ancora in animazione)
    const drawnList = s.drawn;
    const latestNum = drawnList.length > 0 ? drawnList[drawnList.length - 1] : null;
    const drawnSet = new Set(drawnList);

    document.querySelectorAll("#tombola-board-grid .board-cell").forEach((cell) => {
      const n = Number(cell.dataset.num);
      const isDrawn = drawnSet.has(n);
      const isLatest = n === latestNum;
      cell.classList.toggle("drawn", isDrawn);
      cell.classList.toggle("latest", isLatest);
    });

    // Pallina se non stiamo animando
    if (!app.isAnimating) {
      const ball = $("board-ball");
      if (latestNum !== null) {
        $("board-ball-num").textContent = String(latestNum);
        ball.className = "drawn-ball";
        $("board-smorfia").textContent = app.smorfia[latestNum] || (s.last_draw && s.last_draw.smorfia) || "";
        $("board-reveal-label").textContent =
          s.status === "finished" ? "PARTITA TERMINATA — ULTIMO NUMERO" : "ULTIMO NUMERO ESTRATTO";
      } else {
        $("board-ball-num").textContent = "--";
        ball.className = "drawn-ball idle";
        $("board-smorfia").textContent = "Premi «Estrai Numero» o Barra Spaziatrice per iniziare";
        $("board-reveal-label").textContent = "PRONTO PER L'ESTRAZIONE";
      }
      $("board-drum-caption").textContent =
        s.status === "finished" ? "Tombola completata!" : "Panariello pronto";
    }

    // Ultimi estratti
    renderRecentStrip("board-recent-strip", drawnList);

    // Pulsanti estrazione / auto
    const finished = s.status === "finished" || s.remaining_count === 0;
    $("btn-draw-number").disabled = app.isAnimating || finished;
    $("btn-draw-number").textContent = finished
      ? "Partita Terminata"
      : app.isAnimating
        ? "Estrazione in corso..."
        : "Estrai Numero";

    const autoBtn = $("btn-toggle-auto");
    autoBtn.disabled = finished;
    autoBtn.classList.toggle("active-auto", Boolean(s.settings.auto_running));
    autoBtn.textContent = s.settings.auto_running ? "■ Ferma Auto-Estrazione" : "▶ Auto-Estrazione";

    // Controlli velocità
    const preset = s.settings.speed_preset;
    document.querySelectorAll("#speed-preset-buttons button").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.speed === preset);
    });
    $("slider-anim-ms").value = String(s.settings.animation_ms);
    $("lbl-anim-ms").textContent = formatSeconds(s.settings.animation_ms);
    $("slider-auto-ms").value = String(s.settings.auto_interval_ms);
    $("lbl-auto-ms").textContent = formatSeconds(s.settings.auto_interval_ms);

    // Config premi
    const priceInput = $("input-card-price");
    if (document.activeElement !== priceInput) {
      priceInput.value = Number(s.settings.card_price).toFixed(2);
    }
    $("toggle-board-participates").checked = Boolean(s.settings.board_participates);

    // Lista premi
    renderPrizesList("board-prizes-list", "board-prize-pool", s.prizes);

    // Lista giocatori
    renderPlayersList(s.players);

    // Aggiorna subito il timer
    updateCountdownDisplay();
  }

  function renderPlayerView() {
    const s = app.state;
    const p = app.player;
    if (!p) return;

    $("player-name-heading").textContent = p.name;
    $("player-drawn-badge").textContent = String(s.drawn.length);

    const statusText = s.board.active
      ? `Tabellone attivo (${s.board.holder_name}) • Partita #${s.game_id}`
      : `In attesa del Tabellone • Partita #${s.game_id}`;
    $("player-game-status").textContent = statusText;

    // Ultimo numero estratto (se non in animazione)
    const latestNum = s.drawn.length > 0 ? s.drawn[s.drawn.length - 1] : null;
    if (!app.isAnimating) {
      const ball = $("player-ball");
      if (latestNum !== null) {
        $("player-ball-num").textContent = String(latestNum);
        ball.className = "drawn-ball drawn-ball-sm";
        $("player-smorfia").textContent = app.smorfia[latestNum] || (s.last_draw && s.last_draw.smorfia) || "";
        $("player-reveal-label").textContent =
          s.status === "finished" ? "PARTITA CONCLUSA" : "ULTIMO NUMERO ESTRATTO";
      } else {
        $("player-ball-num").textContent = "--";
        ball.className = "drawn-ball drawn-ball-sm idle";
        $("player-smorfia").textContent = "In attesa della prima estrazione...";
        $("player-reveal-label").textContent = "IN ATTESA";
        $("player-match-badge").classList.add("hidden");
      }
    }

    renderRecentStrip("player-recent-strip", s.drawn);
    renderPrizesList("player-prizes-list", "player-prize-pool", s.prizes);

    $("player-card-price-pill").textContent = `Costo: ${formatEuro(s.prizes.card_price)}`;
    $("toggle-auto-mark").checked = app.autoMark;

    // Anteprima vs Cartella acquistata
    const hasCard = p.cards && p.cards.length > 0;
    $("player-buy-stage").classList.toggle("hidden", hasCard);
    $("player-owned-stage").classList.toggle("hidden", !hasCard);

    if (!hasCard) {
      renderTombolaCardGrid("player-preview-grid", p.preview_grid, null, new Set());
    } else {
      const card = p.cards[0];
      const drawnSet = new Set(s.drawn);
      $("owned-card-title").textContent = `La tua Cartella #${card.serial}`;
      $("owned-card-serial").textContent = `CARTELLA #${card.serial} • ${p.name.toUpperCase()}`;

      const cardNums = card.grid.flat().filter((n) => n !== null);
      const hitCount = cardNums.filter((n) => drawnSet.has(n)).length;
      $("owned-card-total-progress").textContent = `${hitCount} / 15 estratti`;

      renderTombolaCardGrid("player-owned-grid", card.grid, card, drawnSet);

      // Avanzamento per riga
      const rowProgressEl = $("player-row-progress");
      rowProgressEl.innerHTML = "";
      card.grid.forEach((row, idx) => {
        const nums = row.filter((n) => n !== null);
        const hits = nums.filter((n) => drawnSet.has(n)).length;
        const pill = document.createElement("div");
        pill.className = "row-pill" + (hits === 5 ? " complete" : "");
        pill.textContent = `Riga ${idx + 1}: ${hits}/5`;
        rowProgressEl.appendChild(pill);
      });
    }

    // Vista dall'alto del Tabellone 1-90 live
    renderPlayerOverviewBoard();
    updateCountdownDisplay();
  }

  function renderPlayerOverviewBoard() {
    const s = app.state;
    const p = app.player;
    if (!s) return;

    $("overview-drawn-counter").textContent = `${s.drawn.length} / 90 estratti`;
    $("player-overview-wrap").classList.toggle("hidden", app.overviewCollapsed);
    $("btn-toggle-overview").textContent = app.overviewCollapsed ? "Mostra Tabellone" : "Comprimi";

    const drawnSet = new Set(s.drawn);
    const latestNum = s.drawn.length > 0 ? s.drawn[s.drawn.length - 1] : null;
    const myCardNums = new Set();
    if (p && p.cards && p.cards.length > 0) {
      for (const card of p.cards) {
        for (const row of card.grid) {
          for (const n of row) {
            if (n !== null) myCardNums.add(n);
          }
        }
      }
    }

    document.querySelectorAll("#player-overview-grid .overview-cell").forEach((cell) => {
      const n = Number(cell.dataset.num);
      cell.classList.toggle("drawn", drawnSet.has(n));
      cell.classList.toggle("latest", n === latestNum);
      cell.classList.toggle("on-card", myCardNums.has(n));
    });
  }

  function renderTombolaCardGrid(containerId, grid, ownedCard, drawnSet) {
    const container = $(containerId);
    container.innerHTML = "";
    if (!grid) return;

    const markedSet = ownedCard ? new Set(ownedCard.marked || []) : new Set();
    const latestNum = app.state && app.state.drawn.length > 0
      ? app.state.drawn[app.state.drawn.length - 1]
      : null;

    for (let r = 0; r < 3; r++) {
      for (let c = 0; c < 9; c++) {
        const val = grid[r][c];
        const cell = document.createElement("div");
        if (val === null) {
          cell.className = "card-cell empty";
        } else {
          const isDrawn = drawnSet.has(val);
          const isMarked = ownedCard && (app.autoMark ? isDrawn : markedSet.has(val));
          cell.className = "card-cell has-number";
          if (ownedCard) {
            cell.classList.add("interactive");
            cell.dataset.num = String(val);
            cell.dataset.cardId = ownedCard.card_id;
          }
          if (isMarked) {
            cell.classList.add("marked");
          } else if (ownedCard && isDrawn && !app.autoMark) {
            cell.classList.add("drawn-unmarked");
          }
          if (ownedCard && isDrawn && val === latestNum) {
            cell.classList.add("just-hit");
          }
          const span = document.createElement("span");
          span.textContent = String(val);
          cell.appendChild(span);
        }
        container.appendChild(cell);
      }
    }
  }

  function renderRecentStrip(containerId, drawnList) {
    const el = $(containerId);
    el.innerHTML = "";
    if (!drawnList || drawnList.length === 0) {
      el.innerHTML = '<span class="recent-empty">Nessun numero</span>';
      return;
    }
    const recent = drawnList.slice(-6).reverse();
    for (const num of recent) {
      const chip = document.createElement("span");
      chip.className = "recent-chip";
      chip.textContent = String(num);
      el.appendChild(chip);
    }
  }

  function renderPrizesList(containerId, poolId, prizesData) {
    $(poolId).textContent = `Montepremi: ${formatEuro(prizesData.pool)}`;
    const list = $(containerId);
    list.innerHTML = "";

    for (const p of prizesData.items) {
      const item = document.createElement("div");
      item.className = "prize-item";
      if (p.won) item.classList.add("is-won");
      else if (p.is_next) item.classList.add("is-next");

      let statusHtml = "";
      if (p.won) {
        const names = p.winners.map((w) => w.owner_name).join(", ");
        statusHtml = `
          <span class="prize-badge won">Vinto al n° ${p.won_at_number}</span>
          <span class="prize-winners-text">${escapeHtml(names)}</span>
        `;
      } else if (p.is_next) {
        statusHtml = '<span class="prize-badge next">In palio ora</span>';
      } else {
        statusHtml = '<span class="prize-badge waiting">In attesa</span>';
      }

      item.innerHTML = `
        <div class="prize-item-top">
          <span class="prize-name">${escapeHtml(p.label)}</span>
          <span class="prize-amount">${formatEuro(p.amount)}</span>
        </div>
        <div class="prize-desc">${escapeHtml(p.description)}</div>
        <div class="prize-status">${statusHtml}</div>
      `;
      list.appendChild(item);
    }
  }

  function renderPlayersList(playersData) {
    const sold = playersData.cards_sold;
    $("board-players-summary").textContent =
      `${playersData.count} in sala • ${sold} ${sold === 1 ? "cartella" : "cartelle"}`;

    const list = $("board-players-list");
    list.innerHTML = "";
    if (!playersData.players.length) {
      list.innerHTML = '<li class="empty-item">In attesa di giocatori...</li>';
      return;
    }

    for (const p of playersData.players) {
      const li = document.createElement("li");
      li.className = "player-row";
      li.innerHTML = `
        <span class="player-row-name">${escapeHtml(p.name)}</span>
        <span class="player-row-badge ${p.has_card ? "ready" : "picking"}">
          ${p.has_card ? "✓ 1 cartella" : "Sta scegliendo..."}
        </span>
      `;
      list.appendChild(li);
    }
  }

  function renderHistoryModal() {
    if (!app.state) return;
    const drawnSet = new Set(app.state.drawn);
    const latest = app.state.drawn.length ? app.state.drawn[app.state.drawn.length - 1] : null;
    document.querySelectorAll("#modal-history-grid .mini-board-cell").forEach((cell) => {
      const n = Number(cell.dataset.num);
      cell.classList.toggle("drawn", drawnSet.has(n));
      cell.classList.toggle("latest", n === latest);
    });
  }

  function escapeHtml(str) {
    return String(str || "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;");
  }

  // ========================================================================
  // Animazione di Estrazione sincronizzata alla velocità scelta
  // ========================================================================
  function runDrawAnimation(drawEvent) {
    const animKey = `${drawEvent.game_id}-${drawEvent.draw_index}-${drawEvent.number}`;
    if (app.lastAnimatedKey === animKey) {
      // Già animato (es. ricevuto sia dalla risposta POST che dall'evento SSE)
      return;
    }
    app.lastAnimatedKey = animKey;

    const duration = Math.max(180, Number(drawEvent.animation_ms || 1400));
    const speedMultiplier = Math.max(0.6, Math.min(3.5, 1400 / duration));
    app.isAnimating = true;

    const isBoard = app.role === "board";
    const isPlayer = app.role === "player";
    const drum = isBoard ? app.boardDrum : isPlayer ? app.playerDrum : null;
    const ballEl = isBoard ? $("board-ball") : isPlayer ? $("player-ball") : null;
    const ballNumEl = isBoard ? $("board-ball-num") : isPlayer ? $("player-ball-num") : null;
    const smorfiaEl = isBoard ? $("board-smorfia") : isPlayer ? $("player-smorfia") : null;
    const revealLbl = isBoard ? $("board-reveal-label") : isPlayer ? $("player-reveal-label") : null;

    if (isBoard) {
      $("btn-draw-number").disabled = true;
      $("btn-draw-number").textContent = "Estrazione in corso...";
      $("board-drum-caption").textContent = "Mescolamento nel panariello...";
    }
    if (isPlayer) {
      $("player-match-badge").classList.add("hidden");
    }

    if (drum) drum.setSpinning(true, speedMultiplier);
    if (drawEvent.settings) {
      if (app.state) app.state.settings = drawEvent.settings;
      syncServerCountdown(drawEvent.settings);
    }
    updateCountdownDisplay();
    if (ballEl) {
      ballEl.classList.remove("idle", "revealed");
      ballEl.classList.add("rolling");
    }
    if (revealLbl) revealLbl.textContent = "ESTRAZIONE IN CORSO...";
    if (smorfiaEl) smorfiaEl.textContent = "Il panariello sta girando...";

    const startTime = performance.now();
    let lastTick = 0;

    function tick(now) {
      const elapsed = now - startTime;
      const progress = Math.min(1, elapsed / duration);

      // Intervallo di cambio numero che rallenta verso la fine (effetto suspence!)
      const stepMs = 38 + Math.pow(progress, 2.2) * 185;
      if (now - lastTick >= stepMs && progress < 1) {
        lastTick = now;
        const fakeNum = Math.floor(Math.random() * 90) + 1;
        if (ballNumEl) ballNumEl.textContent = String(fakeNum);
        playTickSound(360 + progress * 260);
      }

      if (progress < 1) {
        requestAnimationFrame(tick);
      } else {
        finishDrawAnimation(drawEvent, drum, ballEl, ballNumEl, smorfiaEl, revealLbl);
      }
    }

    requestAnimationFrame(tick);
  }

  function finishDrawAnimation(drawEvent, drum, ballEl, ballNumEl, smorfiaEl, revealLbl) {
    app.isAnimating = false;
    if (drum) drum.setSpinning(false, 1);

    // Aggiorniamo lo stato locale con il risultato finale dell'estrazione
    if (app.state) {
      app.state.drawn = drawEvent.drawn;
      app.state.remaining_count = drawEvent.remaining_count;
      app.state.status = drawEvent.status;
      app.state.prizes = drawEvent.prizes;
      app.state.last_draw = drawEvent;
      if (drawEvent.settings) {
        app.state.settings = drawEvent.settings;
      } else {
        app.state.settings.auto_running = drawEvent.auto_running;
      }
    }

    if (ballNumEl) ballNumEl.textContent = String(drawEvent.number);
    if (ballEl) {
      ballEl.classList.remove("rolling", "idle");
      // Forza riavvio animazione CSS reveal
      void ballEl.offsetWidth;
      ballEl.classList.add("revealed");
    }
    if (smorfiaEl) smorfiaEl.textContent = drawEvent.smorfia || app.smorfia[drawEvent.number] || "";
    if (revealLbl) {
      revealLbl.textContent =
        drawEvent.status === "finished" ? "PARTITA TERMINATA — ULTIMO NUMERO" : "NUMERO ESTRATTO";
    }

    playRevealSound();
    if (app.role === "board") {
      speakNumber(drawEvent.number, drawEvent.smorfia);
    }

    renderAll();

    // Controlla se il numero estratto è nella cartella del giocatore
    if (app.role === "player" && app.player && app.player.cards.length > 0) {
      const nums = app.player.cards[0].grid.flat();
      if (nums.includes(drawEvent.number)) {
        $("player-match-badge").classList.remove("hidden");
      }
    }

    // Mostra celebrazione premi se vinti su questa estrazione
    if (drawEvent.new_prizes && drawEvent.new_prizes.length > 0) {
      showPrizeToast(drawEvent.new_prizes);
    }
  }

  // ========================================================================
  // Loop aggiornamento visivo Countdown (sincronizzato col server)
  // ========================================================================
  function startCountdownClock() {
    setInterval(updateCountdownDisplay, 80);
  }

  // ========================================================================
  // SSE Real-Time Connection
  // ========================================================================
  function connectSSE() {
    if (app.sse) {
      app.sse.close();
    }
    const es = new EventSource("/api/events");
    app.sse = es;

    const setConnected = (connected) => {
      ["board-conn-dot", "player-conn-dot"].forEach((id) => {
        const el = $(id);
        if (!el) return;
        el.classList.toggle("dot-live", connected);
        el.classList.toggle("dot-offline", !connected);
      });
    };

    es.onopen = () => setConnected(true);
    es.onerror = () => setConnected(false);

    es.addEventListener("init", (ev) => {
      const payload = JSON.parse(ev.data);
      app.state = payload.data;
      syncServerCountdown(app.state.settings);
      setConnected(true);
      renderAll();
    });

    es.addEventListener("board_status", (ev) => {
      const msg = JSON.parse(ev.data);
      if (app.state) {
        app.state.board = msg.data;
        renderAll();
      }
    });

    es.addEventListener("players_updated", (ev) => {
      const msg = JSON.parse(ev.data);
      if (app.state) {
        app.state.players = msg.data;
        renderAll();
      }
    });

    es.addEventListener("prizes_updated", (ev) => {
      const msg = JSON.parse(ev.data);
      if (app.state) {
        app.state.prizes = msg.data;
        renderAll();
      }
    });

    es.addEventListener("settings_updated", (ev) => {
      const msg = JSON.parse(ev.data);
      if (app.state) {
        app.state.settings = msg.data;
        syncServerCountdown(msg.data);
        renderAll();
      }
    });

    es.addEventListener("number_drawn", (ev) => {
      const msg = JSON.parse(ev.data);
      const drawEvent = msg.data;
      if (app.role === "board" || app.role === "player") {
        runDrawAnimation(drawEvent);
      } else if (app.state) {
        app.state.drawn = drawEvent.drawn;
        app.state.remaining_count = drawEvent.remaining_count;
        app.state.status = drawEvent.status;
        app.state.prizes = drawEvent.prizes;
        app.state.last_draw = drawEvent;
        renderLanding();
      }
    });

    es.addEventListener("game_reset", async (ev) => {
      const msg = JSON.parse(ev.data);
      app.isAnimating = false;
      app.lastAnimatedKey = null;
      app.state = msg.data.state;
      syncServerCountdown(app.state.settings);
      if (app.role === "player" && app.playerToken) {
        await refreshPlayerProfile();
        showStatusToast("È iniziata una nuova partita! Scegli la tua cartella.");
      } else if (app.role === "board") {
        showStatusToast("Nuova partita avviata!");
      }
      renderAll();
    });
  }

  // ========================================================================
  // Azioni Tabellone
  // ========================================================================
  async function claimBoard(name, existingToken = null) {
    const { data } = await apiPost("/api/board/claim", {
      name,
      board_token: existingToken,
    });
    if (!data.ok) {
      showStatusToast(data.error || "Impossibile aprire il tabellone.", true);
      if (data.board && app.state) {
        app.state.board = data.board;
        renderLanding();
      }
      return false;
    }

    app.role = "board";
    app.boardToken = data.board_token;
    app.state = data.state;
    syncServerCountdown(app.state.settings);
    sessionStorage.setItem(STORAGE_KEYS.role, "board");
    sessionStorage.setItem(STORAGE_KEYS.boardToken, data.board_token);
    sessionStorage.setItem(STORAGE_KEYS.boardName, data.holder_name);

    startBoardHeartbeat();
    showView("board");
    if (!app.boardDrum) {
      app.boardDrum = new PanarielloDrum($("board-drum-canvas"));
    }
    renderAll();
    return true;
  }

  function startBoardHeartbeat() {
    stopBoardHeartbeat();
    app.heartbeatTimer = setInterval(async () => {
      if (app.role !== "board" || !app.boardToken) return;
      const { data } = await apiPost("/api/board/heartbeat", { board_token: app.boardToken });
      if (!data.ok) {
        stopBoardHeartbeat();
        app.localNextDrawAt = null;
        app.role = null;
        app.boardToken = null;
        sessionStorage.removeItem(STORAGE_KEYS.role);
        sessionStorage.removeItem(STORAGE_KEYS.boardToken);
        showView("landing");
        showStatusToast("La sessione del tabellone è scaduta.", true);
      }
    }, 6000);
  }

  function stopBoardHeartbeat() {
    if (app.heartbeatTimer) {
      clearInterval(app.heartbeatTimer);
      app.heartbeatTimer = null;
    }
  }

  async function releaseBoard() {
    stopBoardHeartbeat();
    app.localNextDrawAt = null;
    if (app.boardToken) {
      await apiPost("/api/board/release", { board_token: app.boardToken });
    }
    app.role = null;
    app.boardToken = null;
    sessionStorage.removeItem(STORAGE_KEYS.role);
    sessionStorage.removeItem(STORAGE_KEYS.boardToken);
    showView("landing");
    showStatusToast("Tabellone rilasciato. Ora un altro utente può aprirlo.");
  }

  async function triggerDraw() {
    if (app.role !== "board" || !app.boardToken || app.isAnimating) return;
    const { data } = await apiPost("/api/board/draw", { board_token: app.boardToken });
    if (!data.ok) {
      showStatusToast(data.error || "Errore durante l'estrazione.", true);
      return;
    }
    runDrawAnimation(data.draw);
  }

  async function updateBoardSettings(patch) {
    if (app.role !== "board" || !app.boardToken) return;
    const { data } = await apiPost("/api/board/settings", {
      board_token: app.boardToken,
      ...patch,
    });
    if (!data.ok) {
      showStatusToast(data.error || "Impossibile aggiornare le impostazioni.", true);
      return;
    }
    if (app.state) {
      app.state.settings = data.settings;
      app.state.prizes = data.prizes;
      syncServerCountdown(data.settings);
      renderBoardView();
    }
  }

  // ========================================================================
  // Azioni Giocatore
  // ========================================================================
  async function joinPlayer(name, existingToken = null) {
    const { data } = await apiPost("/api/player/join", {
      name,
      player_token: existingToken,
    });
    if (!data.ok) {
      showStatusToast(data.error || "Impossibile entrare come giocatore.", true);
      return false;
    }

    app.role = "player";
    app.playerToken = data.player_token;
    app.player = data.player;
    app.state = data.state;
    syncServerCountdown(app.state.settings);
    sessionStorage.setItem(STORAGE_KEYS.role, "player");
    sessionStorage.setItem(STORAGE_KEYS.playerToken, data.player_token);
    sessionStorage.setItem(STORAGE_KEYS.playerName, data.player.name);

    showView("player");
    if (!app.playerDrum) {
      app.playerDrum = new PanarielloDrum($("player-drum-canvas"));
    }
    renderAll();
    return true;
  }

  async function refreshPlayerProfile() {
    if (!app.playerToken) return false;
    const { data } = await apiGet(`/api/player/me?token=${encodeURIComponent(app.playerToken)}`);
    if (!data.ok) return false;
    app.player = data.player;
    app.state = data.state;
    return true;
  }

  async function rerollCard() {
    if (!app.playerToken) return;
    const { data } = await apiPost("/api/player/reroll", { player_token: app.playerToken });
    if (!data.ok) {
      showStatusToast(data.error || "Errore nel cambio cartella.", true);
      return;
    }
    app.player = data.player;
    playTickSound(540);
    renderPlayerView();
  }

  async function buyCard() {
    if (!app.playerToken) return;
    const { data } = await apiPost("/api/player/buy-card", { player_token: app.playerToken });
    if (!data.ok) {
      showStatusToast(data.error || "Impossibile acquistare la cartella.", true);
      return;
    }
    app.player = data.player;
    app.state = data.state;
    playRevealSound();
    showStatusToast(`Cartella #${data.card.serial} acquistata! Buona fortuna!`);
    renderPlayerView();
  }

  async function toggleCardMark(cardId, num) {
    if (!app.playerToken) return;
    if (app.autoMark) {
      showStatusToast("Disattiva «Segna automaticamente» per mettere i segnalini a mano.");
      return;
    }
    const { data } = await apiPost("/api/player/mark", {
      player_token: app.playerToken,
      card_id: cardId,
      number: num,
    });
    if (!data.ok) {
      showStatusToast(data.error || "Numero non ancora estratto.", true);
      return;
    }
    app.player.cards = app.player.cards.map((c) => (c.card_id === cardId ? data.card : c));
    playTickSound(620);
    renderPlayerView();
  }

  async function leavePlayer() {
    if (app.playerToken) {
      await apiPost("/api/player/leave", { player_token: app.playerToken });
    }
    app.role = null;
    app.playerToken = null;
    app.player = null;
    sessionStorage.removeItem(STORAGE_KEYS.role);
    sessionStorage.removeItem(STORAGE_KEYS.playerToken);
    showView("landing");
    showStatusToast("Sei uscito dalla partita.");
  }

  // ========================================================================
  // Event Listeners UI
  // ========================================================================
  function bindEvents() {
    // Landing forms
    $("form-claim-board").addEventListener("submit", async (e) => {
      e.preventDefault();
      ensureAudioCtx();
      const name = $("input-board-name").value.trim() || "Banditore";
      await claimBoard(name, app.boardToken);
    });

    $("form-join-player").addEventListener("submit", async (e) => {
      e.preventDefault();
      ensureAudioCtx();
      const name = $("input-player-name").value.trim();
      if (!name) {
        showStatusToast("Inserisci il tuo nome per iniziare.", true);
        return;
      }
      await joinPlayer(name, app.playerToken);
    });

    // Tabellone controls
    $("btn-draw-number").addEventListener("click", () => {
      ensureAudioCtx();
      triggerDraw();
    });

    $("btn-toggle-auto").addEventListener("click", () => {
      ensureAudioCtx();
      if (!app.state) return;
      const nextVal = !app.state.settings.auto_running;
      updateBoardSettings({ auto_running: nextVal });
    });

    // Preset velocità
    document.querySelectorAll("#speed-preset-buttons button").forEach((btn) => {
      btn.addEventListener("click", () => {
        updateBoardSettings({ speed_preset: btn.dataset.speed });
      });
    });

    // Slider velocità personalizzata
    $("slider-anim-ms").addEventListener("input", (e) => {
      $("lbl-anim-ms").textContent = formatSeconds(e.target.value);
    });
    $("slider-anim-ms").addEventListener("change", (e) => {
      updateBoardSettings({ animation_ms: Number(e.target.value) });
    });

    $("slider-auto-ms").addEventListener("input", (e) => {
      $("lbl-auto-ms").textContent = formatSeconds(e.target.value);
    });
    $("slider-auto-ms").addEventListener("change", (e) => {
      updateBoardSettings({ auto_interval_ms: Number(e.target.value) });
    });

    // Configurazione premi
    $("input-card-price").addEventListener("change", (e) => {
      const val = parseFloat(e.target.value);
      if (!Number.isNaN(val) && val >= 0) {
        updateBoardSettings({ card_price: val });
      }
    });

    $("toggle-board-participates").addEventListener("change", (e) => {
      updateBoardSettings({ board_participates: e.target.checked });
    });

    // Audio & Voce
    const toggleSound = () => {
      app.soundEnabled = !app.soundEnabled;
      const label = app.soundEnabled ? "Suoni: ON" : "Suoni: OFF";
      $("btn-board-sound").textContent = label;
      $("btn-player-sound").textContent = label;
      if (app.soundEnabled) playTickSound(520);
    };
    $("btn-board-sound").addEventListener("click", toggleSound);
    $("btn-player-sound").addEventListener("click", toggleSound);

    $("btn-board-voice").addEventListener("click", () => {
      app.voiceEnabled = !app.voiceEnabled;
      $("btn-board-voice").textContent = app.voiceEnabled ? "Voce: ON" : "Voce: OFF";
      if (app.voiceEnabled) {
        speakNumber("Voce attiva", "Pronto per la Tombola");
      }
    });

    // Reset partita & Rilascio tabellone
    $("btn-board-reset").addEventListener("click", () => {
      $("modal-reset").classList.remove("hidden");
    });

    $("btn-confirm-reset").addEventListener("click", async () => {
      const clearCards = $("chk-reset-clear-cards").checked;
      $("modal-reset").classList.add("hidden");
      const { data } = await apiPost("/api/board/reset", {
        board_token: app.boardToken,
        clear_cards: clearCards,
      });
      if (!data.ok) {
        showStatusToast(data.error || "Errore nel reset partita.", true);
      }
    });

    $("btn-board-release").addEventListener("click", releaseBoard);

    // Scorciatoia Barra Spaziatrice sul Tabellone
    document.addEventListener("keydown", (e) => {
      if (e.code === "Space" && app.role === "board") {
        const tag = document.activeElement && document.activeElement.tagName;
        if (tag === "INPUT" || tag === "TEXTAREA" || tag === "BUTTON") return;
        e.preventDefault();
        triggerDraw();
      }
    });

    // Player controls
    $("btn-reroll-card").addEventListener("click", rerollCard);
    $("btn-buy-card").addEventListener("click", buyCard);
    $("btn-player-leave").addEventListener("click", leavePlayer);

    $("toggle-auto-mark").addEventListener("change", (e) => {
      app.autoMark = e.target.checked;
      sessionStorage.setItem(STORAGE_KEYS.autoMark, String(app.autoMark));
      renderPlayerView();
    });

    $("player-owned-grid").addEventListener("click", (e) => {
      const cell = e.target.closest(".card-cell.interactive");
      if (!cell) return;
      toggleCardMark(cell.dataset.cardId, Number(cell.dataset.num));
    });

    $("btn-player-history").addEventListener("click", () => {
      renderHistoryModal();
      $("modal-history").classList.remove("hidden");
    });

    $("btn-toggle-overview").addEventListener("click", () => {
      app.overviewCollapsed = !app.overviewCollapsed;
      renderPlayerOverviewBoard();
    });

    // Chiusura modali
    document.querySelectorAll("[data-close-modal]").forEach((el) => {
      el.addEventListener("click", () => {
        $(el.dataset.closeModal).classList.add("hidden");
      });
    });

    // Rilascio pulito del tabellone se la scheda viene chiusa (pagehide)
    window.addEventListener("pagehide", () => {
      if (app.role === "board" && app.boardToken && navigator.sendBeacon) {
        const blob = new Blob(
          [JSON.stringify({ board_token: app.boardToken })],
          { type: "application/json" }
        );
        navigator.sendBeacon("/api/board/release", blob);
      }
    });
  }

  // ========================================================================
  // Avvio Applicazione
  // ========================================================================
  async function init() {
    buildBoardGrid();
    buildPlayerOverviewGrid();
    buildHistoryModalGrid();
    bindEvents();
    startCountdownClock();

    // Carica dizionario Smorfia e stato iniziale in parallelo
    const [smorfiaRes, stateRes] = await Promise.all([
      apiGet("/api/smorfia"),
      apiGet("/api/state"),
    ]);

    if (smorfiaRes.data && smorfiaRes.data.ok) {
      app.smorfia = smorfiaRes.data.smorfia;
    }
    if (stateRes.data && stateRes.data.ok) {
      app.state = stateRes.data.state;
      syncServerCountdown(app.state.settings);
    }

    connectSSE();

    // Ripristina eventuale sessione precedente di questa scheda (es. dopo F5)
    const savedRole = sessionStorage.getItem(STORAGE_KEYS.role);
    if (savedRole === "board" && app.boardToken) {
      const savedName = sessionStorage.getItem(STORAGE_KEYS.boardName) || "Banditore";
      const ok = await claimBoard(savedName, app.boardToken);
      if (ok) return;
      sessionStorage.removeItem(STORAGE_KEYS.role);
      sessionStorage.removeItem(STORAGE_KEYS.boardToken);
      app.boardToken = null;
    } else if (savedRole === "player" && app.playerToken) {
      const ok = await refreshPlayerProfile();
      if (ok) {
        app.role = "player";
        showView("player");
        if (!app.playerDrum) {
          app.playerDrum = new PanarielloDrum($("player-drum-canvas"));
        }
        renderAll();
        return;
      }
      sessionStorage.removeItem(STORAGE_KEYS.role);
      sessionStorage.removeItem(STORAGE_KEYS.playerToken);
      app.playerToken = null;
    }

    showView("landing");
    renderLanding();
  }

  document.addEventListener("DOMContentLoaded", init);
})();
