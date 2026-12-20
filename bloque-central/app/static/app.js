/* ==========================================================================
   Bloque Central · Panel de Minecraft (concepto local)
   --------------------------------------------------------------------------
   app.js solo habla con una API con esta interfaz:
     getState(), subscribe(fn), setTime(), setDifficulty(), setWeather(),
     opPlayer(), deopPlayer(), setWhitelistEnabled(), addWhitelist(),
     removeWhitelist(), saveWorld(), announce(), restartServer(onStep),
     runCommand(), tickMetrics().
   En esta demo la implementación es MockMinecraftApi (mock-api.js), con
   datos simulados. Para conectar HA se cambia por un adaptador real.
   ========================================================================== */
(() => {
  'use strict';

  const MAX_PLAYERS = 20;

  /* ------------------------------------------------------------------------
     Metadatos de presentación
     ------------------------------------------------------------------------ */
  const VIEW_META = {
    overview: { title: 'Resumen', subtitle: 'Vista general de tu servidor' },
    players: { title: 'Jugadores', subtitle: 'Permisos, administradores y lista blanca' },
    world: { title: 'Mundo', subtitle: 'Hora, clima y dificultad en tiempo real' },
    worlds: { title: 'Mundos', subtitle: 'Crea, guarda y alterna entre tus mundos' },
    playit: { title: 'Playit', subtitle: 'Estado del agente y de los túneles de playit.gg' },
    console: { title: 'Consola', subtitle: 'Salida del servidor y comandos permitidos' },
  };

  const STATE_META = {
    online: { label: 'En línea', status: 'online', side: '', hero: '', busy: false },
    restarting: { label: 'Reiniciando…', status: 'is-busy', side: 'is-busy', hero: 'is-busy', busy: true },
    starting: { label: 'Iniciando…', status: 'is-busy', side: 'is-busy', hero: 'is-busy', busy: true },
    offline: { label: 'Detenido', status: 'offline', side: 'is-offline', hero: 'is-offline', busy: false },
  };

  const DIFF_ORDER = ['peaceful', 'easy', 'normal', 'hard'];
  const DIFF_META = {
    peaceful: {
      label: 'Pacífico',
      icon: 'leaf',
      tone: 'peaceful',
      description: 'Sin monstruos hostiles. La salud se regenera rápidamente y el hambre no baja a cero.',
    },
    easy: {
      label: 'Fácil',
      icon: 'shield',
      tone: 'easy',
      description: 'Los mobs hacen poco daño. El hambre puede bajar, pero no te mata.',
    },
    normal: {
      label: 'Normal',
      icon: 'sword',
      tone: 'normal',
      description: 'La experiencia equilibrada: mobs normales, hambre peligrosa y regeneración estándar.',
    },
    hard: {
      label: 'Difícil',
      icon: 'flame',
      tone: 'hard',
      description: 'Los mobs hacen mucho daño y el hambre puede ser letal. Los zombis rompen puertas.',
    },
  };

  const TIME_ORDER = ['day', 'noon', 'night', 'midnight'];
  const TIME_META = {
    day: { label: 'Día', icon: 'sunrise', clock: '07:00', tone: 'day' },
    noon: { label: 'Mediodía', icon: 'sun', clock: '12:00', tone: 'noon' },
    night: { label: 'Noche', icon: 'moon', clock: '19:00', tone: 'night' },
    midnight: { label: 'Medianoche', icon: 'stars', clock: '00:00', tone: 'midnight' },
  };

  const WEATHER_ORDER = ['clear', 'rain', 'thunder'];
  const WEATHER_META = {
    clear: { label: 'Despejado', icon: 'cloud-sun', tone: 'clear' },
    rain: { label: 'Lluvia', icon: 'cloud-rain', tone: 'rain' },
    thunder: { label: 'Tormenta', icon: 'cloud-lightning', tone: 'thunder' },
  };

  const LOG_META = {
    info: 'INFO',
    rcon: 'RCON',
    join: 'JOIN',
    chat: 'CHAT',
    warn: 'WARN',
    error: 'ERROR',
    ok: 'OK',
    input: 'CMD',
    out: 'OUT',
  };

  const RESTART_FALLBACK_STEPS = [
    { key: 'save', label: 'Guardando mundo', detail: 'save-all antes de apagar' },
    { key: 'stop', label: 'Deteniendo servidor', detail: 'stop limpio por RCON' },
    { key: 'start', label: 'Iniciando contenedor', detail: 'Docker levanta mc-server otra vez' },
    { key: 'wait', label: 'Esperando conexión', detail: 'Comprobando salud del servidor' },
  ];

  const WORLD_SWITCH_FALLBACK_STEPS = [
    { key: 'save', label: 'Guardando y deteniendo el servidor', detail: 'save-all y stop por RCON' },
    { key: 'park', label: 'Guardando mundo actual', detail: 'Moviendo sus carpetas al almacén' },
    { key: 'activate', label: 'Activando mundo destino', detail: 'Colocando sus carpetas en su sitio' },
    { key: 'start', label: 'Iniciando servidor', detail: 'Docker levanta mc-server de nuevo' },
    { key: 'wait', label: 'Esperando conexión', detail: 'Comprobando que RCON responda' },
  ];

  const WORLD_CREATE_FALLBACK_STEPS = [
    { key: 'save', label: 'Guardando y deteniendo el servidor', detail: 'save-all y stop por RCON' },
    { key: 'park', label: 'Guardando mundo actual', detail: 'Moviendo sus carpetas al almacén' },
    { key: 'create', label: 'Preparando mundo nuevo', detail: 'Se generará con semilla aleatoria al arrancar' },
    { key: 'start', label: 'Iniciando servidor', detail: 'Docker levanta mc-server de nuevo' },
    { key: 'wait', label: 'Esperando conexión', detail: 'Generando el mundo y comprobando RCON' },
  ];

  const WORLD_DELETE_FALLBACK_STEPS = [
    { key: 'check', label: 'Comprobando mundo', detail: 'Verificando que no esté activo' },
    { key: 'delete', label: 'Borrando archivos del mundo', detail: 'Eliminando sus carpetas del almacén' },
  ];

  const PROFILE_FALLBACK_STEPS = [
    { key: 'save', label: 'Guardando y deteniendo el servidor', detail: 'save-all y stop por RCON' },
    { key: 'apply', label: 'Aplicando descripción e icono', detail: 'Editando server.properties y server-icon.png' },
    { key: 'start', label: 'Iniciando servidor', detail: 'Docker levanta mc-server de nuevo' },
    { key: 'wait', label: 'Esperando conexión', detail: 'Comprobando que RCON responda' },
  ];

  const SERVER_ICON_FALLBACK_SVG = `<svg viewBox="0 0 32 32" shape-rendering="crispEdges" aria-hidden="true">
    <rect x="4" y="7" width="24" height="19" fill="#8a5a34"/>
    <rect x="4" y="7" width="24" height="8" fill="#67c84a"/>
    <rect x="4" y="15" width="6" height="4" fill="#67c84a"/>
    <rect x="17" y="15" width="5" height="4" fill="#67c84a"/>
    <rect x="27" y="15" width="1" height="3" fill="#67c84a"/>
    <rect x="4" y="7" width="24" height="2" fill="#8be66b"/>
    <rect x="9" y="20" width="5" height="4" fill="#6f4627"/>
    <rect x="20" y="18" width="4" height="4" fill="#9a683f"/>
    <rect x="14" y="24" width="4" height="2" fill="#6f4627"/>
    <rect x="25" y="22" width="3" height="3" fill="#75502e"/>
  </svg>`;

  /* ------------------------------------------------------------------------
     Estado de la interfaz
     ------------------------------------------------------------------------ */
  let api = null; // se elige en init(): HttpMinecraftApi (add-on real) o MockMinecraftApi (demo)

  const ui = {
    state: null,
    activeView: 'overview',
    drafts: Object.create(null),
    modal: null,
  };

  let modalSeq = 0;
  let actionLock = false;
  let modalRoot = null;
  let toastRoot = null;

  /* ------------------------------------------------------------------------
     Helpers generales
     ------------------------------------------------------------------------ */
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  function escapeHtml(value) {
    return String(value ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function icon(name, extraClass = '') {
    const cls = `icon${extraClass ? ` ${extraClass}` : ''}`;
    return `<svg class="${cls}" aria-hidden="true"><use href="#i-${name}"></use></svg>`;
  }

  function pad2(n) {
    return String(n).padStart(2, '0');
  }

  function formatLogTime(iso) {
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return '--:--:--';
    return `${pad2(date.getHours())}:${pad2(date.getMinutes())}:${pad2(date.getSeconds())}`;
  }

  function formatDuration(totalSeconds) {
    const seconds = Math.max(0, Math.floor(Number(totalSeconds) || 0));
    if (seconds < 60) return `${seconds}s`;
    const totalMinutes = Math.floor(seconds / 60);
    const minutes = totalMinutes % 60;
    const totalHours = Math.floor(totalMinutes / 60);
    if (totalHours < 24) {
      const hours = totalHours;
      return hours > 0 ? `${hours}h ${minutes}m` : `${minutes}m`;
    }
    const days = Math.floor(totalHours / 24);
    return `${days}d ${totalHours % 24}h`;
  }

  /* Helpers para convivir con datos simulados (mock) y datos reales (add-on) */
  function getMaxPlayers(s) {
    const max = s && s.server ? Number(s.server.maxPlayers) : NaN;
    return Number.isFinite(max) && max > 0 ? max : MAX_PLAYERS;
  }

  function getWorldClock(s) {
    if (s && s.world && typeof s.world.clock === 'string' && s.world.clock) return s.world.clock;
    const meta = TIME_META[(s && s.world && s.world.time) || 'day'] || TIME_META.day;
    return meta.clock;
  }

  function worldDateLabel(s) {
    const clock = getWorldClock(s);
    const day = s && s.world ? s.world.day : null;
    return day === null || day === undefined ? clock : `Día ${day} · ${clock}`;
  }

  function worldShortLabel(s) {
    const day = s && s.world ? s.world.day : null;
    return day === null || day === undefined ? getWorldClock(s) : `Día ${day}`;
  }

  function formatWorldDate(iso) {
    if (!iso) return '';
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return '';
    try {
      return date.toLocaleDateString('es', { day: 'numeric', month: 'short', year: 'numeric' });
    } catch (_) {
      return date.toLocaleDateString();
    }
  }

  function getActiveWorld(s) {
    const worlds = s && s.worlds ? s.worlds : null;
    if (!worlds || !Array.isArray(worlds.items)) return null;
    return worlds.items.find((item) => item.id === worlds.activeId) || null;
  }

  function getActiveWorldName(s) {
    const active = getActiveWorld(s);
    if (active) return active.name;
    return (s && s.world && s.world.name) || 'world';
  }

  function stripMinecraftColors(text) {
    return String(text ?? '').replace(/§[0-9a-fk-orx]/gi, '');
  }

  function motdDisplay(motd) {
    return stripMinecraftColors(String(motd ?? '').replace(/\r/g, ''))
      .split('\n')
      .map((line) => line.trim())
      .filter(Boolean)
      .join(' · ');
  }

  function serverIconMarkup(s, sizeClass = '') {
    const url = s && s.server ? s.server.iconUrl : null;
    const cls = `server-icon${sizeClass ? ` ${sizeClass}` : ''}`;
    if (url) {
      return `<span class="${cls}"><img src="${escapeHtml(url)}" alt="Icono del servidor" loading="lazy" /></span>`;
    }
    return `<span class="${cls} is-fallback" aria-hidden="true">${SERVER_ICON_FALLBACK_SVG}</span>`;
  }

  function isDemoState(s) {
    return !s || !s.meta || s.meta.demo !== false;
  }

  function hasTpsData(s) {
    return Boolean(
      s && s.server && s.server.state === 'online' &&
      typeof s.server.tps === 'number' && Number.isFinite(s.server.tps)
    );
  }

  function playerPingText(player) {
    if (!player || typeof player.ping !== 'number' || !Number.isFinite(player.ping)) return null;
    return `${player.ping} ms`;
  }

  function clampNumber(value, min, max) {
    return Math.max(min, Math.min(max, value));
  }

  function shadeHex(hex, amount) {
    const n = parseInt(hex.slice(1), 16);
    const r = (n >> 16) & 255;
    const g = (n >> 8) & 255;
    const b = n & 255;
    const target = amount < 0 ? 0 : 255;
    const p = Math.abs(amount);
    const mix = (channel) => Math.round(clampNumber((target - channel) * p + channel, 0, 255));
    return `#${[mix(r), mix(g), mix(b)].map((v) => v.toString(16).padStart(2, '0')).join('')}`;
  }

  /* ------------------------------------------------------------------------
     Avatares pixel-art deterministas (sin imágenes externas)
     ------------------------------------------------------------------------ */
  const AVATAR_SKINS = ['#f2c9a0', '#e8b98a', '#d49a6a', '#c58a5a', '#f6d7b8', '#b77b52'];
  const AVATAR_HAIRS = ['#2f2218', '#4b2e1b', '#141210', '#7a4a25', '#b07a2a', '#3c4d7a', '#6e2f2a', '#d0d5dd', '#5b3a8a'];
  const AVATAR_BGS = ['#3f7f5a', '#3e6fa8', '#8a4f7d', '#a06a2f', '#4a7a86', '#6b5aa6', '#a14f4f', '#5f7a3b'];

  function hashString(str) {
    let hash = 2166136261;
    for (let i = 0; i < str.length; i++) {
      hash ^= str.charCodeAt(i);
      hash = Math.imul(hash, 16777619);
    }
    return hash >>> 0;
  }

  function playerAvatar(name, extraClass = '') {
    const key = String(name);
    const h = hashString(key);
    const skin = AVATAR_SKINS[h % AVATAR_SKINS.length];
    const hair = AVATAR_HAIRS[(h >>> 4) % AVATAR_HAIRS.length];
    const bg = AVATAR_BGS[(h >>> 8) % AVATAR_BGS.length];
    const style = (h >>> 12) % 4;

    const grid = Array.from({ length: 8 }, () => Array(8).fill(skin));

    if (style === 0) {
      // Corte corto
      for (let x = 1; x <= 6; x++) grid[0][x] = hair;
      for (let x = 0; x <= 7; x++) grid[1][x] = hair;
      grid[2][0] = hair; grid[2][1] = hair; grid[2][6] = hair; grid[2][7] = hair;
      grid[3][0] = hair; grid[3][7] = hair;
    } else if (style === 1) {
      // Flequillo
      for (let x = 2; x <= 5; x++) grid[0][x] = hair;
      for (let x = 0; x <= 7; x++) grid[1][x] = hair;
      for (let x = 0; x <= 7; x++) if (x % 3 !== 1) grid[2][x] = hair;
      grid[3][0] = hair; grid[3][7] = hair;
    } else if (style === 2) {
      // Melena larga
      for (let x = 1; x <= 6; x++) grid[0][x] = hair;
      for (let y = 1; y <= 2; y++) for (let x = 0; x <= 7; x++) grid[y][x] = hair;
      for (let y = 3; y <= 5; y++) { grid[y][0] = hair; grid[y][7] = hair; }
    } else {
      // Despeinado
      for (let x = 1; x <= 6; x++) grid[0][x] = hair;
      for (let x = 0; x <= 7; x++) grid[1][x] = hair;
      [1, 2, 4, 5, 6].forEach((x) => { grid[2][x] = hair; });
      grid[3][0] = hair; grid[3][7] = hair;
    }

    // Cejas y ojos
    grid[3][1] = hair; grid[3][2] = hair; grid[3][5] = hair; grid[3][6] = hair;
    grid[4][1] = '#f7f7f2'; grid[4][2] = '#2a2e3a';
    grid[4][5] = '#2a2e3a'; grid[4][6] = '#f7f7f2';

    const skinShade = shadeHex(skin, -0.14);
    const skinSoft = shadeHex(skin, -0.09);
    const skinDark = shadeHex(skin, -0.34);
    const skinLight = shadeHex(skin, 0.1);

    // Nariz y mejillas
    grid[5][3] = skinShade; grid[5][4] = skinShade;
    grid[5][1] = skinLight; grid[5][6] = skinLight;

    // Boca
    grid[6][2] = skinSoft; grid[6][3] = skinDark; grid[6][4] = skinDark; grid[6][5] = skinSoft;

    // Barba según el hash
    if ((h >>> 17) % 4 === 0) {
      for (let x = 1; x <= 6; x++) grid[6][x] = hair;
      for (let x = 2; x <= 5; x++) grid[7][x] = hair;
    }

    // Sombreado de bordes y mentón
    for (let y = 4; y <= 7; y++) {
      grid[y][0] = shadeHex(skin, -0.1);
      grid[y][7] = shadeHex(skin, -0.18);
    }
    grid[7][1] = shadeHex(skin, -0.07);
    grid[7][2] = shadeHex(skin, -0.05);
    grid[7][5] = shadeHex(skin, -0.05);
    grid[7][6] = shadeHex(skin, -0.09);

    let rects = '';
    for (let y = 0; y < 8; y++) {
      for (let x = 0; x < 8; x++) {
        rects += `<rect x="${x}" y="${y}" width="1" height="1" fill="${grid[y][x]}"/>`;
      }
    }

    const bgTop = shadeHex(bg, 0.2);
    const bgBottom = shadeHex(bg, -0.24);
    return `<span class="avatar${extraClass ? ` ${extraClass}` : ''}" aria-hidden="true" style="background:linear-gradient(145deg, ${bgTop}, ${bgBottom})"><svg viewBox="0 0 8 8" shape-rendering="crispEdges" preserveAspectRatio="none">${rects}</svg></span>`;
  }

  /* ------------------------------------------------------------------------
     Toasts
     ------------------------------------------------------------------------ */
  function showToast(message, tone = 'success') {
    if (!toastRoot) return;
    const toast = document.createElement('div');
    toast.className = `toast toast-${tone}`;
    toast.setAttribute('role', 'status');
    const ico = tone === 'error' ? 'alert' : tone === 'info' ? 'info' : 'check';
    toast.innerHTML = `<span class="toast-ico">${icon(ico)}</span><span class="toast-text">${escapeHtml(message)}</span>`;
    toastRoot.appendChild(toast);
    requestAnimationFrame(() => toast.classList.add('show'));
    setTimeout(() => {
      toast.classList.remove('show');
      setTimeout(() => toast.remove(), 280);
    }, 3400);
    while (toastRoot.children.length > 4) {
      toastRoot.firstElementChild.remove();
    }
  }

  /* ------------------------------------------------------------------------
     Modales
     ------------------------------------------------------------------------ */
  function openModal(html, { dismissible = true } = {}) {
    const previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    ui.modal = { dismissible, previousFocus, id: ++modalSeq };
    modalRoot.innerHTML = html;
    document.body.classList.add('modal-open');

    const backdrop = $('.modal-backdrop', modalRoot);
    if (backdrop) {
      backdrop.addEventListener('mousedown', (event) => {
        if (event.target === backdrop && ui.modal && ui.modal.dismissible) closeModal();
      });
    }
    $$('[data-close]', modalRoot).forEach((el) => {
      el.addEventListener('click', () => closeModal());
    });
    return modalRoot;
  }

  function closeModal(force = false) {
    const current = ui.modal;
    if (!current) {
      modalRoot.innerHTML = '';
      document.body.classList.remove('modal-open');
      return;
    }
    if (!current.dismissible && !force) return;
    ui.modal = null;
    modalRoot.innerHTML = '';
    document.body.classList.remove('modal-open');
    if (current.previousFocus && document.contains(current.previousFocus) && !current.previousFocus.disabled) {
      try { current.previousFocus.focus({ preventScroll: true }); } catch (_) { /* noop */ }
    }
  }

  function openConfirm({
    tone = 'warn',
    iconName = 'alert',
    title,
    message,
    confirmText = 'Confirmar',
    cancelText = 'Cancelar',
    onConfirm,
  }) {
    const toneClass = tone === 'gold' ? 'tone-gold' : tone === 'danger' ? 'tone-danger' : tone === 'green' ? 'tone-green' : '';
    const confirmBtnClass = tone === 'danger' ? 'btn-danger-solid' : tone === 'gold' ? 'btn-gold' : 'btn-warn-solid';

    const html = `
      <div class="modal-backdrop">
        <div class="modal modal-sm" role="dialog" aria-modal="true" aria-labelledby="confirm-title" aria-describedby="confirm-desc">
          <button type="button" class="modal-x" data-close aria-label="Cerrar">${icon('x')}</button>
          <div class="modal-icon ${toneClass}">${icon(iconName)}</div>
          <h3 id="confirm-title">${escapeHtml(title)}</h3>
          <p id="confirm-desc">${message}</p>
          <div class="modal-actions">
            <button type="button" class="btn btn-ghost" id="confirm-cancel" data-close>${escapeHtml(cancelText)}</button>
            <button type="button" class="btn ${confirmBtnClass}" id="confirm-accept">${escapeHtml(confirmText)}</button>
          </div>
        </div>
      </div>`;

    const root = openModal(html, { dismissible: true });
    const accept = $('#confirm-accept', root);
    const cancel = $('#confirm-cancel', root);

    accept.addEventListener('click', () => {
      closeModal();
      Promise.resolve()
        .then(() => (typeof onConfirm === 'function' ? onConfirm() : undefined))
        .catch((err) => showToast(err && err.message ? err.message : 'Algo salió mal.', 'error'));
    });

    if (cancel && document.contains(cancel)) cancel.focus({ preventScroll: true });
  }

  function openAnnounceModal() {
    if (!ui.state || ui.state.server.state !== 'online') return;

    const html = `
      <div class="modal-backdrop">
        <div class="modal modal-md" role="dialog" aria-modal="true" aria-labelledby="announce-title">
          <button type="button" class="modal-x" data-close aria-label="Cerrar">${icon('x')}</button>
          <div class="modal-icon tone-gold">${icon('megaphone')}</div>
          <h3 id="announce-title">Anunciar en el servidor</h3>
          <p>El mensaje aparecerá en el chat de todos los jugadores conectados mediante <code>say</code>.</p>
          <form class="modal-form" id="announce-form" novalidate>
            <label class="form-label" for="announce-input">Mensaje</label>
            <textarea class="textarea" id="announce-input" rows="3" maxlength="200" placeholder="Ej.: ¡Evento PvP esta noche a las 21:00!" spellcheck="false"></textarea>
            <div class="char-count" id="announce-count">0 / 200</div>
            <p class="form-error" id="announce-error" role="alert" hidden></p>
            <div class="modal-actions">
              <button type="button" class="btn btn-ghost" data-close>Cancelar</button>
              <button type="submit" class="btn btn-gold" id="announce-send">${icon('send')} Enviar anuncio</button>
            </div>
          </form>
        </div>
      </div>`;

    const root = openModal(html, { dismissible: true });
    const form = $('#announce-form', root);
    const input = $('#announce-input', root);
    const count = $('#announce-count', root);
    const error = $('#announce-error', root);
    const sendBtn = $('#announce-send', root);

    if (input && document.contains(input)) input.focus({ preventScroll: true });

    const showError = (message) => {
      error.textContent = message;
      error.hidden = false;
    };

    input.addEventListener('input', () => {
      count.textContent = `${input.value.length} / 200`;
      count.classList.toggle('is-near', input.value.length >= 170);
      error.hidden = true;
    });

    input.addEventListener('keydown', (event) => {
      if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) {
        event.preventDefault();
        form.requestSubmit();
      }
    });

    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      const message = input.value.trim();
      if (!message) {
        showError('Escribe un mensaje antes de enviarlo.');
        input.focus();
        return;
      }
      if (actionLock) return;
      sendBtn.disabled = true;
      sendBtn.innerHTML = `${icon('loader', 'spin')} Enviando…`;
      closeModal();
      await performAction(() => api.announce(message), 'Anuncio enviado al chat');
    });
  }

  async function performAction(fn, successMessage) {
    if (actionLock) return false;
    actionLock = true;
    try {
      const result = await fn();
      if (successMessage) showToast(successMessage, 'success');
      return result === undefined || result === null ? true : result;
    } catch (err) {
      showToast(err && err.message ? err.message : 'Algo salió mal. Inténtalo de nuevo.', 'error');
      return false;
    } finally {
      actionLock = false;
    }
  }

  /* ------------------------------------------------------------------------
     Confirmaciones de acciones
     ------------------------------------------------------------------------ */
  function openRestartConfirm() {
    if (!ui.state || ui.state.server.state !== 'online' || actionLock) return;
    const count = ui.state.players.length;
    const playerText = count === 1
      ? '<strong>1 jugador conectado será desconectado</strong>'
      : `<strong>${count} jugadores conectados serán desconectados</strong>`;
    const message = count > 0
      ? `Se guardará el mundo y se reiniciará <strong>mc-server</strong>. ${playerText} y podrán volver en unos segundos.`
      : 'Se guardará el mundo y se reiniciará <strong>mc-server</strong>. El servidor quedará disponible de nuevo en unos segundos.';

    openConfirm({
      tone: 'warn',
      iconName: 'rotate',
      title: '¿Reiniciar el servidor?',
      message,
      confirmText: 'Sí, reiniciar',
      cancelText: 'Cancelar',
      onConfirm: runRestartFlow,
    });
  }

  /**
   * Modal de progreso reutilizable para reinicios, cambios de mundo y creación
   * de mundos. `execute(onStep)` debe devolver una promesa y llamar a onStep
   * con { index, steps, done }.
   */
  function runProgressFlow({
    runningTitle,
    subtitle = '',
    successTitle,
    successSubtitle,
    successNote = 'Operación completada.',
    errorTitle,
    successToast,
    errorToast,
    fallbackSteps,
    execute,
  }) {
    const html = `
      <div class="modal-backdrop">
        <div class="modal modal-md" role="dialog" aria-modal="true" aria-labelledby="restart-title" aria-describedby="restart-sub">
          <div class="restart-head">
            <div class="restart-orb" id="restart-orb">${icon('loader', 'spin')}</div>
            <div>
              <h3 id="restart-title">${escapeHtml(runningTitle)}</h3>
              <p id="restart-sub">${escapeHtml(subtitle)}</p>
            </div>
          </div>
          <div class="progress-track" id="restart-track"><span id="restart-bar"></span></div>
          <ul class="restart-steps" id="restart-steps"></ul>
          <div class="restart-foot">
            <span class="restart-note">${icon('shield')} <span id="restart-note-text">No cierres esta ventana.</span></span>
            <button type="button" class="btn btn-primary" id="restart-done-btn" hidden>Listo</button>
          </div>
        </div>
      </div>`;

    const root = openModal(html, { dismissible: false });
    const modalId = ui.modal.id;
    const orb = $('#restart-orb', root);
    const title = $('#restart-title', root);
    const subtitleEl = $('#restart-sub', root);
    const track = $('#restart-track', root);
    const bar = $('#restart-bar', root);
    const stepsList = $('#restart-steps', root);
    const noteText = $('#restart-note-text', root);
    const doneBtn = $('#restart-done-btn', root);
    let finished = false;

    const renderSteps = (steps, index, done) => {
      stepsList.innerHTML = steps.map((step, i) => {
        let stateClass = '';
        let indicator = String(i + 1);
        if (done || i < index) {
          stateClass = 'is-done';
          indicator = icon('check');
        } else if (i === index) {
          stateClass = 'is-current';
          indicator = icon('loader', 'spin');
        }
        return `
          <li class="restart-step ${stateClass}">
            <span class="step-indicator">${indicator}</span>
            <span>
              <strong>${escapeHtml(step.label)}</strong>
              <small>${escapeHtml(step.detail)}</small>
            </span>
          </li>`;
      }).join('');
      const pct = done ? 100 : Math.max(8, Math.round((index / steps.length) * 100));
      bar.style.width = `${pct}%`;
    };

    renderSteps(fallbackSteps, 0, false);
    doneBtn.addEventListener('click', () => closeModal(true));

    const finish = (success, errorMessage) => {
      if (finished) return;
      finished = true;
      const currentModal = ui.modal && ui.modal.id === modalId;
      if (!currentModal) return;

      if (success) {
        title.textContent = successTitle;
        subtitleEl.textContent = successSubtitle;
        orb.classList.add('is-done');
        orb.innerHTML = icon('check');
        track.classList.add('is-done');
        noteText.textContent = successNote;
        doneBtn.hidden = false;
        ui.modal.dismissible = true;
        showToast(successToast, 'success');
        setTimeout(() => {
          if (ui.modal && ui.modal.id === modalId) closeModal(true);
        }, 1800);
      } else {
        title.textContent = errorTitle;
        subtitleEl.textContent = errorMessage || 'Revisa la consola del servidor e inténtalo de nuevo.';
        orb.classList.add('is-error');
        orb.innerHTML = icon('alert');
        track.classList.add('is-error');
        bar.style.width = '100%';
        noteText.textContent = 'La operación no se completó.';
        doneBtn.hidden = false;
        doneBtn.textContent = 'Cerrar';
        doneBtn.className = 'btn btn-ghost';
        ui.modal.dismissible = true;
        showToast(errorToast, 'error');
      }
    };

    const handleStep = ({ index, steps, done }) => {
      if (!ui.modal || ui.modal.id !== modalId) return;
      const safeSteps = Array.isArray(steps) && steps.length ? steps : fallbackSteps;
      renderSteps(safeSteps, index, Boolean(done));
      if (done) finish(true);
    };

    Promise.resolve()
      .then(() => execute(handleStep))
      .catch((err) => finish(false, err && err.message ? err.message : ''));
  }

  function runRestartFlow() {
    runProgressFlow({
      runningTitle: 'Reiniciando servidor…',
      subtitle: 'Esto suele tardar unos segundos. El mundo se guarda antes de apagar.',
      successTitle: 'Servidor en línea de nuevo',
      successSubtitle: 'El reinicio terminó correctamente. Los jugadores ya pueden reconectarse.',
      successNote: 'Reinicio completado.',
      errorTitle: 'No se pudo reiniciar',
      successToast: 'Servidor reiniciado correctamente',
      errorToast: 'No se pudo reiniciar el servidor',
      fallbackSteps: RESTART_FALLBACK_STEPS,
      execute: (onStep) => api.restartServer(onStep),
    });
  }

  function runWorldSwitchFlow(world) {
    runProgressFlow({
      runningTitle: `Activando «${world.name}»…`,
      subtitle: 'Se guardará el mundo actual, se detendrá el servidor y se iniciará con el mundo seleccionado.',
      successTitle: 'Mundo activado',
      successSubtitle: `«${world.name}» ya está en marcha. Los jugadores pueden reconectarse.`,
      successNote: 'Cambio de mundo completado.',
      errorTitle: 'No se pudo activar el mundo',
      successToast: `Mundo «${world.name}» activado`,
      errorToast: 'No se pudo activar el mundo',
      fallbackSteps: WORLD_SWITCH_FALLBACK_STEPS,
      execute: (onStep) => api.switchWorld(world.id, onStep),
    });
  }

  function runWorldCreateFlow(name) {
    runProgressFlow({
      runningTitle: `Creando «${name}»…`,
      subtitle: 'Se guardará el mundo actual y el servidor generará un mundo nuevo. Puede tardar más que un reinicio normal.',
      successTitle: 'Mundo creado',
      successSubtitle: `«${name}» se creó y ya está activo. Los jugadores pueden reconectarse.`,
      successNote: 'Mundo creado y activado.',
      errorTitle: 'No se pudo crear el mundo',
      successToast: `Mundo «${name}» creado y activado`,
      errorToast: 'No se pudo crear el mundo',
      fallbackSteps: WORLD_CREATE_FALLBACK_STEPS,
      execute: (onStep) => api.createWorld(name, onStep),
    });
  }

  function openCreateWorldModal() {
    if (!ui.state || ui.state.server.state !== 'online') return;

    const html = `
      <div class="modal-backdrop">
        <div class="modal modal-md" role="dialog" aria-modal="true" aria-labelledby="create-world-title">
          <button type="button" class="modal-x" data-close aria-label="Cerrar">${icon('x')}</button>
          <div class="modal-icon tone-green">${icon('layers')}</div>
          <h3 id="create-world-title">Crear un mundo nuevo</h3>
          <p>Se guardará el mundo actual y el servidor generará uno nuevo con <strong>semilla aleatoria</strong>. El servidor se reiniciará; los jugadores se reconectarán al terminar.</p>
          <form class="modal-form" id="create-world-form" novalidate autocomplete="off">
            <label class="form-label" for="world-name-input">Nombre del mundo</label>
            <input class="input" id="world-name-input" type="text" maxlength="32" placeholder="Ej.: Aventura, Creativo, Mundo de pruebas" spellcheck="false" autocomplete="off" />
            <p class="form-hint">Entre 2 y 32 caracteres. El mundo nuevo usa la dificultad y la configuración actual del servidor.</p>
            <p class="form-error" id="world-create-error" role="alert" hidden></p>
            <div class="modal-actions">
              <button type="button" class="btn btn-ghost" data-close>Cancelar</button>
              <button type="submit" class="btn btn-primary" id="world-create-submit">${icon('plus')} Crear mundo</button>
            </div>
          </form>
        </div>
      </div>`;

    const root = openModal(html, { dismissible: true });
    const form = $('#create-world-form', root);
    const input = $('#world-name-input', root);
    const error = $('#world-create-error', root);

    if (input && document.contains(input)) input.focus({ preventScroll: true });

    const showError = (message) => {
      error.textContent = message;
      error.hidden = false;
    };

    input.addEventListener('input', () => { error.hidden = true; });
    input.addEventListener('keydown', (event) => {
      if (event.key === 'Enter') {
        event.preventDefault();
        form.requestSubmit();
      }
    });

    form.addEventListener('submit', (event) => {
      event.preventDefault();
      let name;
      try {
        name = api.validateWorldName(input.value);
      } catch (err) {
        showError(err.message);
        input.focus();
        return;
      }
      const items = (ui.state && ui.state.worlds && Array.isArray(ui.state.worlds.items)) ? ui.state.worlds.items : [];
      if (items.some((world) => String(world.name || '').toLowerCase() === name.toLowerCase())) {
        showError('Ya existe un mundo con ese nombre.');
        input.focus();
        return;
      }
      if (items.length >= 24) {
        showError('Se alcanzó el máximo de 24 mundos.');
        input.focus();
        return;
      }
      closeModal();
      runWorldCreateFlow(name);
    });
  }

  function openSwitchWorldConfirm(worldId) {
    if (!ui.state || ui.state.server.state !== 'online') return;
    const worlds = ui.state.worlds || { activeId: null, items: [] };
    const target = (worlds.items || []).find((world) => world.id === worldId);
    if (!target) return;
    if (worlds.activeId === worldId) {
      showToast('Ese mundo ya está activo.', 'info');
      return;
    }
    const activeName = getActiveWorldName(ui.state);
    const safeTarget = escapeHtml(target.name);
    const safeActive = escapeHtml(activeName);
    openConfirm({
      tone: 'warn',
      iconName: 'layers',
      title: `¿Activar «${target.name}»?`,
      message: `Se guardará el mundo actual <strong>${safeActive}</strong>, se detendrá el servidor y se iniciará con <strong>${safeTarget}</strong>. Los jugadores conectados serán desconectados y podrán volver en unos segundos.`,
      confirmText: 'Activar mundo',
      cancelText: 'Cancelar',
      onConfirm: () => runWorldSwitchFlow({ id: target.id, name: target.name }),
    });
  }

  function runProfileUpdateFlow(payload) {
    runProgressFlow({
      runningTitle: 'Aplicando cambios del servidor…',
      subtitle: 'Se reiniciará el servidor para aplicar la nueva descripción y el icono. Los jugadores podrán reconectarse en unos segundos.',
      successTitle: 'Perfil actualizado',
      successSubtitle: 'La descripción y el icono ya están aplicados. El servidor está en línea de nuevo.',
      successNote: 'Cambios aplicados.',
      errorTitle: 'No se pudo actualizar el perfil',
      successToast: 'Perfil del servidor actualizado',
      errorToast: 'No se pudo actualizar el perfil del servidor',
      fallbackSteps: PROFILE_FALLBACK_STEPS,
      execute: (onStep) => api.updateServerProfile(payload, onStep),
    });
  }

  function resizeImageFileToPng(file, size = 64) {
    return new Promise((resolve, reject) => {
      if (!file || !/^image\/(png|jpeg|webp)$/i.test(file.type || '')) {
        reject(new Error('Formato no soportado. Usa una imagen PNG, JPG o WebP.'));
        return;
      }
      if (file.size > 8 * 1024 * 1024) {
        reject(new Error('La imagen es demasiado grande (máximo 8 MB).'));
        return;
      }
      const objectUrl = URL.createObjectURL(file);
      const img = new Image();
      img.onload = () => {
        try {
          const width = img.naturalWidth || img.width;
          const height = img.naturalHeight || img.height;
          if (!width || !height) throw new Error('La imagen no es válida.');
          const canvas = document.createElement('canvas');
          canvas.width = size;
          canvas.height = size;
          const ctx = canvas.getContext('2d');
          if (!ctx) throw new Error('No se pudo procesar la imagen.');
          ctx.imageSmoothingEnabled = true;
          ctx.imageSmoothingQuality = 'high';
          const side = Math.min(width, height);
          const sx = Math.floor((width - side) / 2);
          const sy = Math.floor((height - side) / 2);
          ctx.drawImage(img, sx, sy, side, side, 0, 0, size, size);
          const dataUrl = canvas.toDataURL('image/png');
          URL.revokeObjectURL(objectUrl);
          resolve(dataUrl);
        } catch (err) {
          URL.revokeObjectURL(objectUrl);
          reject(err instanceof Error ? err : new Error('No se pudo procesar la imagen.'));
        }
      };
      img.onerror = () => {
        URL.revokeObjectURL(objectUrl);
        reject(new Error('No se pudo leer la imagen.'));
      };
      img.src = objectUrl;
    });
  }

  function openEditServerModal() {
    if (!ui.state || ui.state.server.state !== 'online') return;
    const s = ui.state;
    const currentIcon = s.server.iconUrl || null;
    let iconChange = { type: 'keep', dataUrl: null };

    const normalizeDraft = (value) => {
      const lines = String(value ?? '').replace(/\r\n?/g, '\n').split('\n').map((line) => line.trim());
      while (lines.length && !lines[0]) lines.shift();
      while (lines.length && !lines[lines.length - 1]) lines.pop();
      return lines.join('\n');
    };
    const initialMotd = normalizeDraft(s.server.motd || '');
    const iconPreviewInner = (url) => (url
      ? `<img src="${escapeHtml(url)}" alt="Vista previa del icono del servidor" />`
      : SERVER_ICON_FALLBACK_SVG);

    const html = `
      <div class="modal-backdrop">
        <div class="modal modal-md" role="dialog" aria-modal="true" aria-labelledby="profile-title">
          <button type="button" class="modal-x" data-close aria-label="Cerrar">${icon('x')}</button>
          <div class="modal-icon tone-green">${icon('image')}</div>
          <h3 id="profile-title">Perfil del servidor</h3>
          <p>Cambia la descripción que ven los jugadores en la lista de servidores y el icono del servidor. Al guardar, el servidor se reiniciará para aplicar los cambios.</p>
          <form class="modal-form" id="server-profile-form" novalidate autocomplete="off">
            <label class="form-label" for="motd-input">Descripción del servidor (MOTD)</label>
            <textarea class="textarea" id="motd-input" rows="2" maxlength="122" placeholder="Escribe una descripción para tu servidor" spellcheck="false">${escapeHtml(initialMotd)}</textarea>
            <div class="char-count" id="motd-count"></div>
            <p class="form-hint">Hasta 2 líneas de 60 caracteres. Puedes usar códigos de color de Minecraft con <code>§</code> (por ejemplo <code>§aVerde</code>).</p>

            <div class="profile-icon-row">
              <div class="profile-icon-preview" id="profile-icon-preview">${iconPreviewInner(currentIcon)}</div>
              <div class="profile-icon-controls">
                <span class="form-label">Icono del servidor</span>
                <div class="profile-icon-buttons">
                  <button type="button" class="btn btn-ghost btn-sm" id="profile-icon-pick">${icon('upload')} Elegir imagen</button>
                  <button type="button" class="btn btn-ghost btn-sm" id="profile-icon-remove">${icon('trash')} Quitar icono</button>
                </div>
                <input type="file" id="profile-icon-input" accept="image/png,image/jpeg,image/webp" hidden />
                <p class="form-hint" id="profile-icon-status">PNG, JPG o WebP. Se recorta en cuadrado y se guarda como 64×64 (<code>server-icon.png</code>).</p>
              </div>
            </div>

            <p class="form-error" id="server-profile-error" role="alert" hidden></p>
            <div class="modal-actions">
              <button type="button" class="btn btn-ghost" data-close>Cancelar</button>
              <button type="submit" class="btn btn-primary" id="profile-save-btn">${icon('check')} Guardar y aplicar</button>
            </div>
          </form>
        </div>
      </div>`;

    const root = openModal(html, { dismissible: true });
    const form = $('#server-profile-form', root);
    const motdInput = $('#motd-input', root);
    const motdCount = $('#motd-count', root);
    const error = $('#server-profile-error', root);
    const preview = $('#profile-icon-preview', root);
    const pickBtn = $('#profile-icon-pick', root);
    const removeBtn = $('#profile-icon-remove', root);
    const fileInput = $('#profile-icon-input', root);
    const status = $('#profile-icon-status', root);

    if (motdInput && document.contains(motdInput)) motdInput.focus({ preventScroll: true });

    const showError = (message) => {
      error.textContent = message;
      error.hidden = false;
    };
    const updateCount = () => {
      const len = motdInput.value.replace(/\r/g, '').length;
      motdCount.textContent = `${len} / 120`;
      motdCount.classList.toggle('is-near', len > 108);
    };
    const updateButtons = () => {
      const noIconNow = iconChange.type === 'remove' || (iconChange.type === 'keep' && !currentIcon);
      removeBtn.disabled = noIconNow;
    };

    updateCount();
    updateButtons();

    motdInput.addEventListener('input', () => {
      updateCount();
      error.hidden = true;
    });

    pickBtn.addEventListener('click', () => {
      if (!pickBtn.disabled) fileInput.click();
    });

    fileInput.addEventListener('change', async () => {
      const file = fileInput.files && fileInput.files[0];
      fileInput.value = '';
      if (!file) return;
      error.hidden = true;
      pickBtn.disabled = true;
      status.textContent = 'Procesando imagen…';
      try {
        const dataUrl = await resizeImageFileToPng(file, 64);
        iconChange = { type: 'write', dataUrl };
        preview.innerHTML = iconPreviewInner(dataUrl);
        status.textContent = `${file.name} · se guardará como icono de 64×64.`;
      } catch (err) {
        showError(err && err.message ? err.message : 'No se pudo procesar la imagen.');
        status.textContent = 'PNG, JPG o WebP. Se recorta en cuadrado y se guarda como 64×64 (server-icon.png).';
      } finally {
        pickBtn.disabled = false;
        updateButtons();
      }
    });

    removeBtn.addEventListener('click', () => {
      if (removeBtn.disabled) return;
      iconChange = { type: 'remove', dataUrl: null };
      preview.innerHTML = iconPreviewInner(null);
      status.textContent = 'Se quitará el icono del servidor al guardar.';
      error.hidden = true;
      updateButtons();
    });

    form.addEventListener('submit', (event) => {
      event.preventDefault();
      const raw = motdInput.value.replace(/\r\n?/g, '\n');
      const lines = raw.split('\n').map((line) => line.trim());
      while (lines.length && !lines[0]) lines.shift();
      while (lines.length && !lines[lines.length - 1]) lines.pop();
      if (!lines.length) {
        showError('Escribe una descripción para el servidor.');
        motdInput.focus();
        return;
      }
      if (lines.length > 2) {
        showError('La descripción admite como máximo 2 líneas.');
        motdInput.focus();
        return;
      }
      if (lines.some((line) => line.length > 60)) {
        showError('Cada línea puede tener como máximo 60 caracteres.');
        motdInput.focus();
        return;
      }
      const motd = lines.join('\n');
      const motdChanged = motd !== initialMotd;
      const iconChanged = iconChange.type !== 'keep';
      if (!motdChanged && !iconChanged) {
        closeModal();
        showToast('No hay cambios que guardar.', 'info');
        return;
      }
      const payload = {
        motd,
        removeIcon: iconChange.type === 'remove',
        iconBase64: iconChange.type === 'write' ? iconChange.dataUrl.split(',')[1] : null,
      };
      closeModal();
      runProfileUpdateFlow(payload);
    });
  }

  function runWorldDeleteFlow(world, confirmName) {
    runProgressFlow({
      runningTitle: `Borrando «${world.name}»…`,
      subtitle: 'Se eliminarán las carpetas guardadas de este mundo. El servidor no se reinicia.',
      successTitle: 'Mundo borrado',
      successSubtitle: `«${world.name}» se eliminó del almacén de mundos.`,
      successNote: 'Borrado completado.',
      errorTitle: 'No se pudo borrar el mundo',
      successToast: `Mundo «${world.name}» borrado`,
      errorToast: 'No se pudo borrar el mundo',
      fallbackSteps: WORLD_DELETE_FALLBACK_STEPS,
      execute: (onStep) => api.deleteWorld(world.id, confirmName, onStep),
    });
  }

  function openDeleteWorldModal(worldId) {
    if (!ui.state || ui.state.server.state !== 'online') return;
    const worlds = ui.state.worlds || { activeId: null, items: [] };
    const target = (worlds.items || []).find((world) => world.id === worldId);
    if (!target) return;
    if (worlds.activeId === worldId) {
      showToast('No puedes borrar el mundo activo. Activa otro mundo primero.', 'info');
      return;
    }
    const safeName = escapeHtml(target.name);

    const html = `
      <div class="modal-backdrop">
        <div class="modal modal-md" role="dialog" aria-modal="true" aria-labelledby="delete-world-title">
          <button type="button" class="modal-x" data-close aria-label="Cerrar">${icon('x')}</button>
          <div class="modal-icon tone-danger">${icon('trash')}</div>
          <h3 id="delete-world-title">Borrar «${safeName}»</h3>
          <p>Se eliminarán <strong>permanentemente</strong> las carpetas guardadas de este mundo en el almacén. <strong>Esta acción no se puede deshacer.</strong> El servidor no se reinicia y el mundo activo no se puede borrar.</p>
          <form class="modal-form" id="delete-world-form" novalidate autocomplete="off">
            <label class="form-label" for="delete-world-confirm">Escribe <strong>${safeName}</strong> para confirmar</label>
            <input class="input" id="delete-world-confirm" type="text" placeholder="${safeName}" autocomplete="off" spellcheck="false" />
            <p class="form-error" id="delete-world-error" role="alert" hidden></p>
            <div class="modal-actions">
              <button type="button" class="btn btn-ghost" data-close>Cancelar</button>
              <button type="submit" class="btn btn-danger-solid" id="delete-world-submit" disabled>${icon('trash')} Borrar mundo</button>
            </div>
          </form>
        </div>
      </div>`;

    const root = openModal(html, { dismissible: true });
    const form = $('#delete-world-form', root);
    const input = $('#delete-world-confirm', root);
    const error = $('#delete-world-error', root);
    const submit = $('#delete-world-submit', root);
    if (input && document.contains(input)) input.focus({ preventScroll: true });

    const matches = () => input.value.trim().toLowerCase() === String(target.name).toLowerCase();
    const showError = (message) => {
      error.textContent = message;
      error.hidden = false;
    };

    input.addEventListener('input', () => {
      error.hidden = true;
      submit.disabled = !matches();
    });
    input.addEventListener('keydown', (event) => {
      if (event.key === 'Enter') {
        event.preventDefault();
        form.requestSubmit();
      }
    });

    form.addEventListener('submit', (event) => {
      event.preventDefault();
      if (!matches()) {
        showError(`Escribe «${target.name}» exactamente para confirmar el borrado.`);
        input.focus();
        return;
      }
      const confirmName = input.value.trim();
      closeModal();
      runWorldDeleteFlow({ id: target.id, name: target.name }, confirmName);
    });
  }

  function handleToggleOp(rawName) {
    const name = String(rawName || '');
    if (!name || !ui.state) return;
    const isOp = ui.state.ops.some((n) => n.toLowerCase() === name.toLowerCase());
    const safeName = escapeHtml(name);

    if (isOp) {
      openConfirm({
        tone: 'warn',
        iconName: 'shield',
        title: `¿Quitar OP a ${name}?`,
        message: `<strong>${safeName}</strong> dejará de ser administrador y no podrá usar comandos de operador. Se ejecutará <code>deop ${safeName}</code>.`,
        confirmText: 'Quitar OP',
        cancelText: 'Cancelar',
        onConfirm: () => performAction(() => api.deopPlayer(name), `Se quitó el OP a ${name}`),
      });
    } else {
      openConfirm({
        tone: 'gold',
        iconName: 'crown',
        title: `¿Dar OP a ${name}?`,
        message: `<strong>${safeName}</strong> podrá ejecutar todos los comandos del servidor, incluidos <code>/gamemode</code>, <code>/ban</code> y <code>/stop</code>. Se ejecutará <code>op ${safeName}</code> por RCON.`,
        confirmText: 'Dar OP',
        cancelText: 'Cancelar',
        onConfirm: () => performAction(() => api.opPlayer(name), `${name} ahora es administrador (OP)`),
      });
    }
  }

  function openWhitelistRemoveConfirm(rawName) {
    const name = String(rawName || '');
    if (!name) return;
    const safeName = escapeHtml(name);
    openConfirm({
      tone: 'warn',
      iconName: 'shield',
      title: `¿Quitar a ${name} de la lista blanca?`,
      message: `Se ejecutará <code>whitelist remove ${safeName}</code>. Si la lista blanca está activada, <strong>${safeName}</strong> ya no podrá entrar hasta que lo añadas de nuevo.`,
      confirmText: 'Quitar de la lista',
      cancelText: 'Cancelar',
      onConfirm: () => performAction(() => api.removeWhitelist(name), `${name} eliminado de la lista blanca`),
    });
  }

  /* ------------------------------------------------------------------------
     Escena CSS del mundo
     ------------------------------------------------------------------------ */
  function renderScene(s, variant = 'hero') {
    const time = TIME_META[s.world.time] || TIME_META.day;
    const weather = WEATHER_META[s.world.weather] || WEATHER_META.clear;
    const diff = DIFF_META[s.world.difficulty] || DIFF_META.normal;
    const aria = `Mundo de Minecraft: ${time.label}, ${weather.label}, ${worldDateLabel(s)}`;
    const caption = variant === 'world'
      ? `Mundo «${getActiveWorldName(s)}» · ${time.label}`
      : `${time.label} en ${s.server.name}`;

    return `
      <div class="scene scene-${variant}" data-time="${s.world.time}" data-weather="${s.world.weather}" role="img" aria-label="${escapeHtml(aria)}">
        <div class="scene-sky"></div>
        <div class="stars"></div>
        <div class="sun"></div>
        <div class="moon"></div>
        <div class="cloud c1"></div>
        <div class="cloud c2"></div>
        <div class="cloud c3"></div>
        <div class="hills back"></div>
        <div class="hills front"></div>
        <div class="tree t2"><span class="trunk"></span><span class="leaves l1"></span><span class="leaves l2"></span><span class="leaves l3"></span></div>
        <div class="tree t1"><span class="trunk"></span><span class="leaves l1"></span><span class="leaves l2"></span><span class="leaves l3"></span></div>
        <div class="ground"></div>
        <div class="scene-tint"></div>
        <div class="rain"></div>
        <div class="flash"></div>
        <div class="scene-overlay">
          <span class="scene-chip">${icon(time.icon)} <span data-live="world-date">${escapeHtml(worldDateLabel(s))}</span></span>
          <span class="scene-chip">${icon(weather.icon)} ${weather.label}</span>
          ${variant === 'world' ? `<span class="scene-chip">${icon(diff.icon)} ${diff.label}</span>` : ''}
        </div>
        <span class="scene-caption">${escapeHtml(caption)}</span>
      </div>`;
  }

  /* ------------------------------------------------------------------------
     Componentes reutilizables
     ------------------------------------------------------------------------ */
  function emptyState(iconName, title, text) {
    return `
      <div class="empty-state">
        ${icon(iconName)}
        <strong>${escapeHtml(title)}</strong>
        <span>${escapeHtml(text)}</span>
      </div>`;
  }

  function renderLogLine(log) {
    const level = LOG_META[log.level] ? log.level : 'info';
    return `
      <div class="log-line level-${level}">
        <span class="log-time">${formatLogTime(log.ts)}</span>
        <span class="log-tag tag-${level}">${LOG_META[level]}</span>
        <span class="log-text">${escapeHtml(log.text)}</span>
      </div>`;
  }

  function renderPlayerRow(s, player) {
    const isOp = s.ops.some((n) => n.toLowerCase() === player.name.toLowerCase());
    const online = s.server.state === 'online';
    const name = escapeHtml(player.name);
    const pingText = playerPingText(player);
    return `
      <div class="player-row">
        ${playerAvatar(player.name, 'avatar')}
        <div class="player-main">
          <div class="player-name-line">
            <span class="player-name">${name}</span>
            ${isOp ? `<span class="badge badge-op">${icon('crown')} OP</span>` : ''}
            <span class="badge badge-online"><span class="badge-dot"></span>En línea</span>
          </div>
          <div class="player-meta">
            ${pingText ? `<span>${icon('signal')} <span data-live="ping" data-player="${name}">${pingText}</span></span>` : ''}
            <span>${icon('clock')} <span data-live="session" data-player="${name}">${formatDuration(player.sessionSeconds)}</span> jugando</span>
          </div>
        </div>
        <div class="player-actions">
          <button type="button" class="btn btn-sm ${isOp ? 'btn-ghost' : 'btn-gold'}" data-action="toggle-op" data-player="${name}" ${online ? '' : 'disabled'} title="${isOp ? 'Quitar permisos de administrador' : 'Dar permisos de administrador'}">
            ${icon('crown')} ${isOp ? 'Quitar OP' : 'Dar OP'}
          </button>
        </div>
      </div>`;
  }

  /* ------------------------------------------------------------------------
     Vista: Resumen
     ------------------------------------------------------------------------ */
  function renderOverview(s) {
    const st = STATE_META[s.server.state] || STATE_META.offline;
    const online = s.server.state === 'online';
    const disabled = online ? '' : 'disabled';
    const maxPlayers = getMaxPlayers(s);
    const count = s.players.length;
    const capPct = clampNumber(Math.round((count / maxPlayers) * 100), 0, 100);
    const ramPct = online && s.server.memory > 0 ? clampNumber(Math.round((s.server.ramUsed / s.server.memory) * 100), 0, 100) : 0;
    const time = TIME_META[s.world.time] || TIME_META.day;
    const diff = DIFF_META[s.world.difficulty] || DIFF_META.normal;

    const tpsAvailable = hasTpsData(s);
    const tpsValue = tpsAvailable ? s.server.tps : 0;
    const tpsText = tpsAvailable ? tpsValue.toFixed(1) : '—';
    const tpsPill = !online
      ? { tone: 'neutral', label: 'En pausa', icon: 'clock' }
      : !tpsAvailable
        ? { tone: 'neutral', label: 'Sin datos', icon: 'activity' }
        : tpsValue >= 19.5
          ? { tone: 'green', label: 'Perfecto', icon: 'zap' }
          : tpsValue >= 17
            ? { tone: 'amber', label: 'Estable', icon: 'activity' }
            : { tone: 'red', label: 'Bajo', icon: 'alert' };

    const ramText = online ? s.server.ramUsed.toFixed(1) : '0.0';
    const cpuText = online ? `${Math.round(s.server.cpu)}%` : '0%';
    const uptimeText = formatDuration(s.server.uptimeSeconds);

    const heroTitle = online ? 'Tu servidor está en línea' : st.busy ? (s.server.state === 'restarting' ? 'Reiniciando el servidor…' : 'Levantando el servidor…') : 'El servidor está detenido';
    const subtitleParts = [motdDisplay(s.server.motd), s.server.version, s.server.runtime]
      .filter((part) => part !== null && part !== undefined && String(part).trim() !== '')
      .map((part) => escapeHtml(String(part)));
    const heroSub = online
      ? `${subtitleParts.join(' · ')}. Tu mundo, bajo control desde un solo lugar.`
      : s.server.state === 'offline'
        ? 'El servidor está apagado momentáneamente. En unos segundos volverá a estar disponible.'
        : 'Esto suele tardar solo unos segundos. Estamos esperando a que el servidor responda.';

    const isDaySelected = s.world.time === 'day' || s.world.time === 'noon';
    const isNightSelected = s.world.time === 'night' || s.world.time === 'midnight';

    const difficultyButtons = DIFF_ORDER.map((key) => {
      const meta = DIFF_META[key];
      const active = s.world.difficulty === key;
      return `
        <button type="button" class="diff-btn${active ? ' active' : ''}" data-action="set-diff" data-diff="${key}" aria-pressed="${active}" ${disabled} title="Cambiar dificultad a ${meta.label}">
          <span class="diff-ico">${icon(meta.icon)}</span>
          <span>${meta.label}</span>
        </button>`;
    }).join('');

    const logs = s.logs.length
      ? `<div class="log-list compact">${s.logs.slice(-5).map(renderLogLine).join('')}</div>`
      : emptyState('terminal', 'Sin actividad todavía', 'Los eventos del servidor y los comandos RCON aparecerán aquí.');

    const playitTunnel = (s.playit && Array.isArray(s.playit.tunnels))
      ? s.playit.tunnels.find((tunnel) => tunnel.active && tunnel.domain)
      : null;

    return `
      <section class="card hero">
        <div class="hero-content">
          <div class="hero-title-row">
            ${serverIconMarkup(s, 'icon-lg')}
            <div class="hero-title-text">
              <div class="hero-eyebrow ${st.hero}">
                <span class="pulse-dot"></span>
                <span>${escapeHtml(st.label)}</span>
              </div>
              <h2>${escapeHtml(heroTitle)}</h2>
            </div>
          </div>
          <p class="hero-sub">${heroSub}</p>
          <div class="hero-chips">
            <span class="chip">${icon('server')} ${escapeHtml(s.server.name)}</span>
            <span class="chip${tpsAvailable ? ' green' : ''}">${icon('activity')} TPS <strong data-live="tps">${tpsText}</strong></span>
            <span class="chip">${icon('users')} <strong>${count}</strong> / ${maxPlayers} jugadores</span>
            <span class="chip">${icon('clock')} <span data-live="world-date">${escapeHtml(worldDateLabel(s))}</span></span>
            ${playitTunnel ? `<button type="button" class="chip chip-btn" data-action="copy-text" data-copy="${escapeHtml(playitTunnel.domain)}" title="Copiar dirección pública de playit.gg">${icon('wifi')} ${escapeHtml(playitTunnel.domain)} ${icon('copy')}</button>` : ''}
          </div>
          <div class="hero-controls">
            <span class="hero-controls-label">${icon('clock')} Hora del mundo</span>
            <div class="segmented" role="group" aria-label="Cambiar hora del mundo">
              <button type="button" class="${isDaySelected ? 'active' : ''}" data-action="set-time" data-time="day" aria-pressed="${isDaySelected}" ${disabled}>
                ${icon('sun')} Día
              </button>
              <button type="button" class="${isNightSelected ? 'active' : ''}" data-action="set-time" data-time="night" aria-pressed="${isNightSelected}" ${disabled}>
                ${icon('moon')} Noche
              </button>
            </div>
            <button type="button" class="btn btn-ghost btn-sm hero-edit-btn" data-action="edit-server-profile" ${disabled} title="Editar la descripción y el icono del servidor">
              ${icon('pencil')} Editar perfil
            </button>
          </div>
        </div>
        ${renderScene(s, 'hero')}
      </section>

      <div class="stats-grid">
        <article class="card stat-card" data-tone="green">
          <div class="stat-top">
            <span class="stat-label">Jugadores</span>
            <span class="stat-icon">${icon('users')}</span>
          </div>
          <div class="stat-value"><span>${count}</span><small>/ ${maxPlayers}</small></div>
          <div class="stat-foot">
            <div class="stat-meta"><span>Capacidad ocupada</span><span>${capPct}%</span></div>
            <div class="bar"><span style="width:${capPct}%"></span></div>
          </div>
        </article>

        <article class="card stat-card" data-tone="green">
          <div class="stat-top">
            <span class="stat-label">Rendimiento</span>
            <span class="stat-icon">${icon('activity')}</span>
          </div>
          <div class="stat-metric-row">
            <div class="stat-value"><span data-live="tps">${tpsText}</span><small>TPS</small></div>
            <svg class="spark" viewBox="0 0 84 30" aria-hidden="true">
              <path class="spark-area" d="M0 22 L12 19 L24 21 L36 11 L48 15 L60 8 L72 10 L84 5 L84 30 L0 30 Z"/>
              <polyline class="spark-line" points="0,22 12,19 24,21 36,11 48,15 60,8 72,10 84,5"/>
            </svg>
          </div>
          <div class="stat-foot">
            <div class="stat-meta">
              <span>Objetivo 20.0</span>
              <span class="mini-pill tone-${tpsPill.tone}">${icon(tpsPill.icon)} ${tpsPill.label}</span>
            </div>
          </div>
        </article>

        <article class="card stat-card" data-tone="blue">
          <div class="stat-top">
            <span class="stat-label">Recursos</span>
            <span class="stat-icon">${icon('hard-drive')}</span>
          </div>
          <div class="stat-value"><span data-live="ram">${ramText}</span><small>GB / ${s.server.memory} GB</small></div>
          <div class="stat-foot">
            <div class="stat-meta">
              <span>CPU <strong data-live="cpu">${cpuText}</strong></span>
              <span data-live="ram-pct">${ramPct}% RAM</span>
            </div>
            <div class="bar"><span data-live="ram-bar" style="width:${ramPct}%"></span></div>
          </div>
        </article>

        <article class="card stat-card" data-tone="amber">
          <div class="stat-top">
            <span class="stat-label">Tiempo activo</span>
            <span class="stat-icon">${icon('timer')}</span>
          </div>
          <div class="stat-value"><span data-live="uptime">${uptimeText}</span></div>
          <div class="stat-foot">
            <div class="stat-meta">
              <span>Desde el último reinicio</span>
              <span class="mini-pill tone-amber">${icon('globe')} <span data-live="world-short">${escapeHtml(worldShortLabel(s))}</span></span>
            </div>
          </div>
        </article>
      </div>

      <div class="overview-grid">
        <section class="card">
          <div class="card-head">
            <div>
              <h3 class="section-title">${icon('users')} Jugadores en línea <span class="count-pill">${count}</span></h3>
              <p class="section-sub">${count ? 'Conectados ahora mismo en tu servidor.' : 'Nadie conectado en este momento.'}</p>
            </div>
            <button type="button" class="btn btn-ghost btn-sm" data-action="nav" data-view="players">
              Gestionar ${icon('chevron')}
            </button>
          </div>
          ${count
            ? `<div class="list">${s.players.map((p) => renderPlayerRow(s, p)).join('')}</div>`
            : emptyState('users', 'Nadie conectado ahora mismo', 'Cuando alguien entre, aparecerá aquí con su tiempo de sesión y permisos.')}
        </section>

        <div class="stack">
          <section class="card">
            <div class="card-head">
              <div>
                <h3 class="section-title">${icon('sliders')} Dificultad</h3>
                <p class="section-sub">Se aplica al instante con <code>difficulty</code>.</p>
              </div>
              <span class="mini-pill tone-${diff.tone}">${icon(diff.icon)} ${diff.label}</span>
            </div>
            <div class="difficulty-grid">${difficultyButtons}</div>
            <p class="diff-desc">${icon('info')}<span>${diff.description}</span></p>
          </section>

          <section class="card">
            <div class="card-head">
              <div>
                <h3 class="section-title">${icon('zap')} Acciones rápidas</h3>
                <p class="section-sub">Atajos para el día a día.</p>
              </div>
            </div>
            <div class="action-grid">
              <button type="button" class="action-btn" data-action="save-world" ${disabled}>${icon('save')}<span>Guardar mundo</span></button>
              <button type="button" class="action-btn" data-action="open-announce" ${disabled}>${icon('megaphone')}<span>Anunciar</span></button>
              <button type="button" class="action-btn" data-action="nav" data-view="console">${icon('terminal')}<span>Consola</span></button>
            </div>
          </section>
        </div>
      </div>

      <section class="card activity-card">
        <div class="card-head">
          <div>
            <h3 class="section-title">${icon('activity')} Actividad reciente</h3>
            <p class="section-sub">Últimos eventos del servidor y comandos RCON.</p>
          </div>
          <button type="button" class="btn btn-ghost btn-sm" data-action="nav" data-view="console">
            Abrir consola ${icon('chevron')}
          </button>
        </div>
        ${logs}
      </section>`;
  }

  /* ------------------------------------------------------------------------
     Vista: Jugadores
     ------------------------------------------------------------------------ */
  function renderPlayers(s) {
    const online = s.server.state === 'online';
    const disabled = online ? '' : 'disabled';
    const maxPlayers = getMaxPlayers(s);
    const count = s.players.length;
    const ops = s.ops;
    const wl = s.whitelist;

    const opsMarkup = ops.length
      ? ops.map((name) => `
          <div class="op-row">
            ${playerAvatar(name, 'avatar sm')}
            <div class="op-main">
              <span class="player-name">${escapeHtml(name)}</span>
              <span class="op-sub">Administrador</span>
            </div>
            <span class="badge badge-op">${icon('crown')} OP</span>
            <button type="button" class="icon-btn danger" data-action="remove-op" data-player="${escapeHtml(name)}" ${disabled} title="Quitar OP a ${escapeHtml(name)}" aria-label="Quitar OP a ${escapeHtml(name)}">${icon('trash')}</button>
          </div>`).join('')
      : `<div class="empty-inline">${icon('crown')}<span>Todavía no hay administradores.</span></div>`;

    const wlMarkup = wl.names.length
      ? wl.names.map((name) => `
          <span class="wl-chip">
            ${playerAvatar(name, 'avatar xs')}
            <span>${escapeHtml(name)}</span>
            <button type="button" class="wl-remove" data-action="remove-whitelist" data-player="${escapeHtml(name)}" ${disabled} aria-label="Quitar a ${escapeHtml(name)} de la lista blanca" title="Quitar de la lista blanca">${icon('x')}</button>
          </span>`).join('')
      : `<div class="empty-inline">${icon('users')}<span>La lista está vacía.</span></div>`;

    const wlNote = wl.enabled
      ? 'Lista blanca activada: solo entran los nombres de la lista.'
      : 'Lista blanca desactivada: cualquiera puede entrar.';

    return `
      <div class="players-layout">
        <section class="card">
          <div class="card-head">
            <div>
              <h3 class="section-title">${icon('users')} Jugadores en línea <span class="count-pill">${count}</span></h3>
              <p class="section-sub">${count} de ${maxPlayers} plazas ocupadas · los permisos se aplican al instante por RCON.</p>
            </div>
            <span class="mini-pill tone-green"><span class="badge-dot"></span> ${count} conectados</span>
          </div>
          ${count
            ? `<div class="list">${s.players.map((p) => renderPlayerRow(s, p)).join('')}</div>`
            : emptyState('users', 'Nadie conectado ahora mismo', 'Cuando alguien entre al servidor aparecerá aquí con su tiempo de sesión y permisos.')}
        </section>

        <div class="stack">
          <section class="card">
            <div class="card-head">
              <div>
                <h3 class="section-title">${icon('crown')} Administradores (OP)</h3>
                <p class="section-sub">Pueden usar todos los comandos del servidor.</p>
              </div>
              <span class="count-pill">${ops.length}</span>
            </div>
            <div class="op-list">${opsMarkup}</div>
            <form class="inline-form" data-form="op-form" novalidate autocomplete="off">
              <label class="form-label" for="op-name-input">Dar OP a un jugador</label>
              <div class="input-group">
                <span class="input-wrap">
                  <span class="input-icon">${icon('user-plus')}</span>
                  <input class="input" id="op-name-input" data-draft type="text" maxlength="16" placeholder="Nombre exacto (ej. AlexCraft)" value="${escapeHtml(ui.drafts['op-name-input'] || '')}" ${disabled} spellcheck="false" autocomplete="off" autocapitalize="off" />
                </span>
                <button class="btn btn-gold" type="submit" ${disabled}>${icon('crown')} Dar OP</button>
              </div>
              <p class="form-hint">El jugador debe haber entrado al servidor al menos una vez. Se ejecuta <code>op &lt;nombre&gt;</code> por RCON.</p>
              <p class="form-error" data-error role="alert" hidden></p>
            </form>
          </section>

          <section class="card">
            <div class="card-head">
              <div>
                <h3 class="section-title">${icon('shield')} Lista blanca <span class="count-pill">${wl.names.length}</span></h3>
                <p class="section-sub">Controla quién tiene permitido entrar.</p>
              </div>
              <button type="button" class="switch${wl.enabled ? ' on' : ''}" role="switch" aria-checked="${wl.enabled}" aria-label="Activar o desactivar la lista blanca" data-action="whitelist-toggle" ${disabled} title="${wl.enabled ? 'Desactivar lista blanca' : 'Activar lista blanca'}">
                <span class="switch-thumb"></span>
              </button>
            </div>
            <div class="wl-status${wl.enabled ? ' on' : ''}">
              ${icon(wl.enabled ? 'shield' : 'info')}
              <span>${wlNote}</span>
            </div>
            <div class="wl-list">${wlMarkup}</div>
            <form class="inline-form" data-form="wl-form" novalidate autocomplete="off">
              <label class="form-label" for="wl-name-input">Añadir jugador a la lista</label>
              <div class="input-group">
                <span class="input-wrap">
                  <span class="input-icon">${icon('user-plus')}</span>
                  <input class="input" id="wl-name-input" data-draft type="text" maxlength="16" placeholder="Nombre del jugador" value="${escapeHtml(ui.drafts['wl-name-input'] || '')}" ${disabled} spellcheck="false" autocomplete="off" autocapitalize="off" />
                </span>
                <button class="btn btn-ghost" type="submit" ${disabled}>${icon('plus')} Añadir</button>
              </div>
              <p class="form-error" data-error role="alert" hidden></p>
            </form>
          </section>
        </div>
      </div>`;
  }

  /* ------------------------------------------------------------------------
     Vista: Mundo
     ------------------------------------------------------------------------ */
  function renderWorld(s) {
    const online = s.server.state === 'online';
    const disabled = online ? '' : 'disabled';
    const time = TIME_META[s.world.time] || TIME_META.day;
    const weather = WEATHER_META[s.world.weather] || WEATHER_META.clear;

    const presets = TIME_ORDER.map((key) => {
      const meta = TIME_META[key];
      const active = s.world.time === key;
      return `
        <button type="button" class="preset-btn${active ? ' active' : ''}" data-action="set-time" data-time="${key}" aria-pressed="${active}" ${disabled} title="Ejecutar time set ${key}">
          <span class="preset-ico">${icon(meta.icon)}</span>
          <strong>${meta.label}</strong>
          <small>${meta.clock}</small>
        </button>`;
    }).join('');

    const weatherButtons = WEATHER_ORDER.map((key) => {
      const meta = WEATHER_META[key];
      const active = s.world.weather === key;
      return `
        <button type="button" class="weather-btn${active ? ' active' : ''}" data-action="set-weather" data-weather="${key}" aria-pressed="${active}" ${disabled} title="Ejecutar weather ${key}">
          ${icon(meta.icon)}
          <span>${meta.label}</span>
        </button>`;
    }).join('');

    const diffRows = DIFF_ORDER.map((key) => {
      const meta = DIFF_META[key];
      const active = s.world.difficulty === key;
      return `
        <button type="button" class="diff-row${active ? ' active' : ''}" data-action="set-diff" data-diff="${key}" aria-pressed="${active}" ${disabled}>
          <span class="diff-ico">${icon(meta.icon)}</span>
          <span class="diff-text">
            <strong>${meta.label}</strong>
            <small>${meta.description}</small>
          </span>
          <span class="diff-check">${icon('check')}</span>
        </button>`;
    }).join('');

    return `
      <section class="card world-scene-card">
        ${renderScene(s, 'world')}
      </section>

      <div class="world-grid">
        <div class="stack">
          <section class="card">
            <div class="card-head">
              <div>
                <h3 class="section-title">${icon('clock')} Hora del mundo</h3>
                <p class="section-sub">Cambia el ciclo del día al instante con <code>time set</code>.</p>
              </div>
              <span class="mini-pill tone-${time.tone}">${icon(time.icon)} <span data-live="world-pill">${escapeHtml(`${time.label} · ${getWorldClock(s)}`)}</span></span>
            </div>
            <div class="preset-grid">${presets}</div>
          </section>

          <section class="card">
            <div class="card-head">
              <div>
                <h3 class="section-title">${icon('cloud')} Clima</h3>
                <p class="section-sub">Despejado, lluvia o tormenta con <code>weather</code>.</p>
              </div>
              <span class="mini-pill tone-${weather.tone}">${icon(weather.icon)} ${weather.label}</span>
            </div>
            <div class="weather-options">${weatherButtons}</div>
          </section>

          <section class="card">
            <div class="card-head">
              <div>
                <h3 class="section-title">${icon('zap')} Acciones del mundo</h3>
                <p class="section-sub">Guarda el progreso o habla con todos los jugadores.</p>
              </div>
            </div>
            <div class="world-actions">
              <button type="button" class="btn btn-ghost" data-action="save-world" ${disabled}>${icon('save')} Guardar mundo</button>
              <button type="button" class="btn btn-ghost" data-action="open-announce" ${disabled}>${icon('megaphone')} Anunciar mensaje</button>
            </div>
          </section>
        </div>

        <section class="card">
          <div class="card-head">
            <div>
              <h3 class="section-title">${icon('sliders')} Dificultad</h3>
              <p class="section-sub">Afecta el daño de mobs, el hambre y la regeneración.</p>
            </div>
          </div>
          <div class="diff-list">${diffRows}</div>
          <p class="diff-desc">${icon('info')} <span>Los cambios se aplican en caliente y quedan registrados en la consola. En Hardcore, el juego bloquea el cambio de dificultad.</span></p>
        </section>
      </div>`;
  }

  /* ------------------------------------------------------------------------
     Vista: Mundos (varios mundos: crear y alternar)
     ------------------------------------------------------------------------ */
  function renderWorlds(s) {
    const online = s.server.state === 'online';
    const disabled = online ? '' : 'disabled';
    const worlds = (s && s.worlds) || { activeId: null, items: [] };
    const items = Array.isArray(worlds.items) ? worlds.items : [];
    const active = items.find((w) => w.id === worlds.activeId) || null;
    const ordered = items.slice().sort((a, b) => Number(b.id === worlds.activeId) - Number(a.id === worlds.activeId));
    const time = TIME_META[s.world.time] || TIME_META.day;
    const weather = WEATHER_META[s.world.weather] || WEATHER_META.clear;
    const diff = DIFF_META[s.world.difficulty] || DIFF_META.normal;

    const cards = ordered.map((world) => {
      const isActive = world.id === worlds.activeId;
      const createdText = world.createdAt ? `Creado el ${escapeHtml(formatWorldDate(world.createdAt))}` : 'Mundo original';
      return `
        <article class="card world-card${isActive ? ' is-active' : ''}">
          <div class="world-card-top">
            <div class="world-icon${isActive ? ' is-active' : ''}">${icon('globe')}</div>
            <div class="world-card-badges">
              ${isActive
                ? `<span class="mini-pill tone-green"><span class="badge-dot"></span> Activo</span>`
                : `<span class="mini-pill tone-neutral">${icon('save')} Guardado</span>`}
            </div>
          </div>
          <div class="world-card-body">
            <h3 class="world-name">${escapeHtml(world.name)}</h3>
            <p class="world-meta">${icon('clock')} <span>${createdText}</span></p>
            ${isActive
              ? `<div class="world-detail-chips">
                  <span class="chip">${icon(time.icon)} <span data-live="world-date">${escapeHtml(worldDateLabel(s))}</span></span>
                  <span class="chip">${icon(diff.icon)} ${diff.label}</span>
                  <span class="chip">${icon(weather.icon)} ${weather.label}</span>
                </div>`
              : `<p class="world-note">${icon('layers')} <span>Guardado en el almacén de mundos. Actívalo para jugar en él.</span></p>`}
          </div>
          <div class="world-card-foot">
            <div class="world-card-actions">
              ${isActive
                ? `<button type="button" class="btn btn-ghost world-active-btn" disabled>${icon('check')} Mundo activo</button>`
                : `<button type="button" class="btn btn-gold" data-action="switch-world" data-world-id="${escapeHtml(world.id)}" ${disabled}>${icon('rotate')} Activar mundo</button>
                   <button type="button" class="btn btn-ghost world-delete-btn" data-action="delete-world" data-world-id="${escapeHtml(world.id)}" ${disabled} title="Borrar mundo" aria-label="Borrar mundo ${escapeHtml(world.name)}">${icon('trash')}</button>`}
            </div>
          </div>
        </article>`;
    }).join('');

    const createTile = `
      <button type="button" class="card world-create-tile" data-action="open-create-world" ${disabled}>
        <span class="world-create-icon">${icon('plus')}</span>
        <strong>Crear mundo nuevo</strong>
        <small>Se generará un mundo nuevo con semilla aleatoria.</small>
      </button>`;

    return `
      <section class="card worlds-banner">
        <div class="worlds-banner-text">
          <div class="hero-eyebrow">
            <span class="pulse-dot"></span>
            <span>Biblioteca de mundos</span>
          </div>
          <h2>Tus mundos, bajo control</h2>
          <p class="hero-sub">Solo un mundo está activo a la vez. Al activar o crear otro, el servidor guarda el mundo actual, se detiene y vuelve a arrancar con el mundo elegido. Los jugadores se reconectan al terminar.</p>
          <div class="worlds-banner-actions">
            <button type="button" class="btn btn-primary" data-action="open-create-world" ${disabled}>${icon('plus')} Crear mundo</button>
            <span class="chip">${icon('layers')} ${items.length} ${items.length === 1 ? 'mundo' : 'mundos'}</span>
            <span class="chip green">${icon('globe')} Activo: ${escapeHtml(active ? active.name : '—')}</span>
          </div>
        </div>
      </section>

      <div class="worlds-grid">${cards}${createTile}</div>

      <p class="worlds-footnote">
        ${icon('info')}
        <span>Los mundos se guardan dentro de la carpeta de datos de Minecraft, en <code>bloque-central/worlds</code>. Los mods, plugins y la configuración son globales del servidor; al alternar solo cambian las carpetas del mundo. Crear o activar un mundo reinicia el servidor; borrar un mundo inactivo no lo reinicia.</span>
      </p>`;
  }

  /* ------------------------------------------------------------------------
     Vista: Playit.gg
     ------------------------------------------------------------------------ */
  function renderPlayit(s) {
    const p = s.playit || null;
    if (!p) {
      return `<section class="card">${emptyState('wifi', 'Sin datos de playit.gg', 'El add-on todavía no ha consultado el estado de playit.gg.')}</section>`;
    }
    const tunnels = Array.isArray(p.tunnels) ? p.tunnels : [];
    const activeTunnel = tunnels.find((tunnel) => tunnel.active && tunnel.domain);
    const agentStatus = String(p.agentStatus || 'unknown');
    const agentExists = !['not_found', 'unknown'].includes(agentStatus);
    let agentLabel = 'Comprobando…';
    let agentTone = 'neutral';
    let agentIcon = 'clock';
    if (agentStatus === 'not_found') {
      agentLabel = 'No encontrado';
      agentTone = 'red';
      agentIcon = 'alert';
    } else if (p.agentRunning) {
      agentLabel = 'En línea';
      agentTone = 'green';
      agentIcon = 'wifi';
    } else if (agentStatus === 'unavailable') {
      agentLabel = 'Sin acceso';
      agentTone = 'red';
      agentIcon = 'alert';
    } else if (agentStatus !== 'unknown') {
      agentLabel = 'Detenido';
      agentTone = 'amber';
      agentIcon = 'alert';
    }

    const agentKeyConfigured = Boolean(p.agentKeyConfigured);
    const agentKeyLabel = !agentKeyConfigured ? 'No disponible' : p.agentKeyOk === true ? 'Conectada' : p.agentKeyOk === false ? 'Error' : 'Pendiente';
    const agentKeyTone = !agentKeyConfigured ? 'neutral' : p.agentKeyOk === true ? 'green' : p.agentKeyOk === false ? 'red' : 'neutral';

    const apiKeyConfigured = Boolean(p.apiKeyConfigured);
    const apiKeyLabel = !apiKeyConfigured ? 'No configurada' : p.apiKeyOk === true ? 'Conectada' : p.apiKeyOk === false ? 'Error' : 'Pendiente';
    const apiKeyTone = !apiKeyConfigured ? 'neutral' : p.apiKeyOk === true ? 'green' : p.apiKeyOk === false ? 'red' : 'neutral';

    const restartDisabled = (!agentExists || agentStatus === 'unavailable') ? 'disabled' : '';
    const updatedText = p.updatedAt ? `Actualizado ${formatLogTime(p.updatedAt)}` : 'Sin actualizar';

    let warnings = '';
    if (agentStatus === 'not_found') {
      warnings += `<div class="playit-warning">${icon('alert')}<span>No se encontró el contenedor <code>${escapeHtml(p.container || 'playit-agent')}</code>. Revisa la opción <code>playit_container</code> en la configuración del add-on.</span></div>`;
    } else if (p.containerError) {
      warnings += `<div class="playit-warning">${icon('alert')}<span>${escapeHtml(p.containerError)}</span></div>`;
    }
    if (p.agentError) {
      warnings += `<div class="playit-warning">${icon('alert')}<span>Clave del agente: ${escapeHtml(p.agentError)}</span></div>`;
    }
    if (p.apiError) {
      warnings += `<div class="playit-warning">${icon('key')}<span>API key de cuenta: ${escapeHtml(p.apiError)}</span></div>`;
    }

    const tunnelsMarkup = tunnels.length
      ? tunnels.map((tunnel) => {
          const active = Boolean(tunnel.active);
          const domain = String(tunnel.domain || '').trim();
          const localTarget = `${tunnel.localIp || '127.0.0.1'}:${tunnel.localPort ?? '—'}`;
          const proto = String(tunnel.proto || '').toUpperCase();
          return `
            <div class="playit-tunnel${active ? '' : ' is-disabled'}">
              <div class="playit-tunnel-icon">${icon('globe')}</div>
              <div class="playit-tunnel-main">
                <div class="playit-tunnel-title">
                  <span class="player-name">${escapeHtml(tunnel.name || 'Túnel')}</span>
                  ${active
                    ? `<span class="badge badge-online"><span class="badge-dot"></span>Activo</span>`
                    : `<span class="badge badge-offline"><span class="badge-dot"></span>Deshabilitado</span>`}
                  ${tunnel.tunnelType ? `<span class="badge badge-neutral">${escapeHtml(tunnel.tunnelType)}</span>` : ''}
                </div>
                <div class="playit-domain-line">
                  ${domain
                    ? `<code class="playit-domain">${escapeHtml(domain)}</code>
                       <button type="button" class="icon-btn subtle" data-action="copy-text" data-copy="${escapeHtml(domain)}" title="Copiar dominio" aria-label="Copiar dominio ${escapeHtml(domain)}">${icon('copy')}</button>`
                    : `<span class="playit-no-domain">Sin dominio asignado</span>`}
                </div>
                <div class="player-meta">
                  <span>${icon('server')} ${escapeHtml(localTarget)}</span>
                  ${proto ? `<span>${icon('wifi')} ${escapeHtml(proto)}</span>` : ''}
                  ${tunnel.region ? `<span>${icon('globe')} ${escapeHtml(tunnel.region)}</span>` : ''}
                  ${!active && tunnel.disabledReason ? `<span>${icon('alert')} Motivo: ${escapeHtml(tunnel.disabledReason)}</span>` : ''}
                </div>
              </div>
              <div class="playit-tunnel-actions">
                ${domain && active ? `<button type="button" class="btn btn-ghost btn-sm" data-action="copy-text" data-copy="${escapeHtml(domain)}">${icon('copy')} Copiar dirección</button>` : ''}
              </div>
            </div>`;
        }).join('')
      : emptyState('wifi', 'Sin túneles visibles', 'Comprueba que el agente playit-agent esté en marcha y que tu cuenta tenga un túnel configurado.');

    return `
      <div class="stats-grid playit-stats">
        <article class="card stat-card" data-tone="${agentTone === 'green' ? 'green' : agentTone === 'red' ? 'red' : 'amber'}">
          <div class="stat-top">
            <span class="stat-label">Agente playit.gg</span>
            <span class="stat-icon">${icon('wifi')}</span>
          </div>
          <div class="stat-value"><span class="playit-value">${escapeHtml(agentLabel)}</span></div>
          <div class="stat-foot">
            <div class="stat-meta">
              <span><code>${escapeHtml(p.container || 'playit-agent')}</code></span>
              <span class="mini-pill tone-${agentTone}">${icon(agentIcon)} ${p.agentRunning ? 'en servicio' : 'sin servicio'}</span>
            </div>
            <div class="stat-meta">
              <span>Tiempo activo</span>
              <span data-live="playit-uptime">${formatDuration(p.uptimeSeconds || 0)}</span>
            </div>
          </div>
        </article>

        <article class="card stat-card" data-tone="blue">
          <div class="stat-top">
            <span class="stat-label">Clave del agente</span>
            <span class="stat-icon">${icon('shield')}</span>
          </div>
          <div class="stat-value"><span class="playit-value">${escapeHtml(agentKeyLabel)}</span></div>
          <div class="stat-foot">
            <div class="stat-meta">
              <span>${p.agentId ? `ID ${escapeHtml(String(p.agentId).slice(0, 13))}…` : 'SECRET_KEY del contenedor'}</span>
              <span class="mini-pill tone-${agentKeyTone}">${icon('shield')} ${escapeHtml(p.accountStatus || 'sin datos')}</span>
            </div>
          </div>
        </article>

        <article class="card stat-card" data-tone="${apiKeyTone === 'green' ? 'green' : apiKeyTone === 'red' ? 'red' : 'amber'}">
          <div class="stat-top">
            <span class="stat-label">API key de cuenta</span>
            <span class="stat-icon">${icon('key')}</span>
          </div>
          <div class="stat-value"><span class="playit-value">${escapeHtml(apiKeyLabel)}</span></div>
          <div class="stat-foot">
            <div class="stat-meta">
              <span>${apiKeyConfigured ? 'playit_api_key configurada' : 'Opcional · añádela en el add-on'}</span>
            </div>
          </div>
        </article>
      </div>

      <section class="card playit-tunnels-card">
        <div class="card-head">
          <div>
            <h3 class="section-title">${icon('globe')} Túneles de playit.gg <span class="count-pill">${tunnels.length}</span></h3>
            <p class="section-sub">${activeTunnel ? `Dirección pública activa: ${escapeHtml(activeTunnel.domain)}` : 'Direcciones públicas y destino local de tus túneles.'}</p>
          </div>
          <div class="playit-head-actions">
            <span class="mini-pill tone-neutral">${icon('clock')} ${escapeHtml(updatedText)}</span>
            <button type="button" class="btn btn-warn btn-sm" data-action="restart-playit" ${restartDisabled} title="Reiniciar el contenedor del agente de playit.gg">${icon('rotate')} Reiniciar agente</button>
          </div>
        </div>
        ${warnings}
        ${tunnelsMarkup}
      </section>

      <p class="worlds-footnote playit-footnote">
        ${icon('info')}
        <span>El agente se consulta cada 15 s. La clave del agente se lee localmente del contenedor y nunca se envía al navegador. La API key de cuenta es opcional (<code>playit_api_key</code> en la configuración del add-on; requiere playit Premium y permiso para listar túneles). Reiniciar el agente corta el túnel unos segundos, pero no detiene Minecraft.</span>
      </p>`;
  }

  /* ------------------------------------------------------------------------
     Vista: Consola
     ------------------------------------------------------------------------ */
  function renderConsole(s) {
    const online = s.server.state === 'online';
    const logs = s.logs.length
      ? s.logs.map(renderLogLine).join('')
      : `<div class="log-line"><span class="log-text">La consola está vacía.</span></div>`;

    const quickCommands = ['list', 'tps', 'save-all'];

    return `
      <section class="card console-card">
        <div class="console-head">
          <div class="console-head-left">
            <span class="console-dots" aria-hidden="true"><span></span><span></span><span></span></span>
            <span class="console-title">${icon('terminal')} ${escapeHtml(s.server.name)} — consola en vivo</span>
          </div>
          <span class="mini-pill tone-${online ? 'easy' : 'hard'}"><span class="badge-dot"></span> ${online ? 'RCON conectado' : 'Sin conexión'}</span>
        </div>

        <div class="console-body" id="console-scroll" role="log" aria-label="Salida de la consola del servidor" aria-live="polite" tabindex="0">${logs}</div>

        <form class="console-input-row" data-form="console-form" autocomplete="off">
          <span class="console-prompt">mc-server:~$</span>
          <input class="console-input" id="console-input" data-draft type="text" placeholder="Escribe un comando permitido… (ej. list, tps, time set night)" value="${escapeHtml(ui.drafts['console-input'] || '')}" ${online ? '' : 'disabled'} spellcheck="false" autocomplete="off" autocapitalize="off" aria-label="Comando para el servidor" />
          <button class="btn btn-primary btn-sm" type="submit" ${online ? '' : 'disabled'}>${icon('send')} Ejecutar</button>
        </form>

        <div class="quick-cmds">
          <span class="quick-label">Comandos rápidos</span>
          ${quickCommands.map((cmd) => `<button type="button" class="cmd-chip" data-action="cmd-chip" data-cmd="${cmd}" ${online ? '' : 'disabled'}>${cmd}</button>`).join('')}
        </div>
      </section>

      <p class="console-tip">
        ${icon('shield')}
        <span><strong>Allowlist del puente:</strong> solo se ejecutan comandos permitidos, nunca una consola arbitraria. Prueba <code>time set night</code>, <code>difficulty hard</code>, <code>weather rain</code>, <code>op AlexCraft</code> o <code>say Hola a todos</code>.</span>
      </p>`;
  }

  const RENDERERS = {
    overview: renderOverview,
    players: renderPlayers,
    world: renderWorld,
    worlds: renderWorlds,
    playit: renderPlayit,
    console: renderConsole,
  };

  /* ------------------------------------------------------------------------
     Renderizado, vistas y chrome
     ------------------------------------------------------------------------ */
  function getViewEl(name) {
    return document.querySelector(`[data-view-panel="${name}"]`);
  }

  function updateTopbarMeta() {
    const meta = VIEW_META[ui.activeView] || VIEW_META.overview;
    const titleEl = $('#topbar-title');
    const subEl = $('#topbar-subtitle');
    if (titleEl) titleEl.textContent = meta.title;
    if (subEl) subEl.textContent = meta.subtitle;
    document.title = `${meta.title} · Bloque Central`;
  }

  function updateChrome(s) {
    const st = STATE_META[s.server.state] || STATE_META.offline;
    const online = s.server.state === 'online';

    const pill = $('#status-pill');
    if (pill) {
      pill.className = `status-pill ${st.status}`;
      const text = $('#status-text');
      if (text) text.textContent = st.label;
    }

    const sideState = $('#side-state');
    if (sideState) sideState.className = `side-state ${st.side}`.trim();
    const sideText = $('#side-state-text');
    if (sideText) sideText.textContent = st.label;
    const sideVersion = $('#side-version');
    if (sideVersion) sideVersion.textContent = s.server.version || 'Minecraft';

    const ipValue = $('#ip-value');
    if (ipValue) ipValue.textContent = s.server.address || 'Sin IP';

    const badge = $('#nav-players-badge');
    if (badge) badge.textContent = String(s.players.length);

    const demo = isDemoState(s);
    const note = $('#connection-note');
    if (note) note.classList.toggle('is-live', !demo);
    const noteIconUse = $('#connection-note-icon use');
    if (noteIconUse) noteIconUse.setAttribute('href', demo ? '#i-info' : '#i-shield');
    const noteText = $('#connection-note-text');
    if (noteText) {
      if (demo) {
        noteText.innerHTML = '<strong>Modo concepto.</strong> Datos simulados en tu PC. Todavía no está conectado a Home Assistant.';
      } else {
        const container = escapeHtml((s.meta && s.meta.container) || 'mc-server');
        noteText.innerHTML = `<strong>Conectado.</strong> Panel enlazado a ${container} con RCON y Docker.`;
      }
    }

    const restartBtn = $('#restart-btn');
    if (restartBtn) {
      restartBtn.disabled = !online;
      const use = restartBtn.querySelector('use');
      if (use) use.setAttribute('href', !online && st.busy ? '#i-loader' : '#i-rotate');
      const svg = restartBtn.querySelector('svg');
      if (svg) svg.classList.toggle('spin', !online && st.busy);
      const label = $('#restart-btn-text');
      if (label) label.textContent = !online && st.busy ? 'Reiniciando…' : 'Reiniciar';
    }

    $$('.nav-btn').forEach((btn) => {
      const active = btn.dataset.view === ui.activeView;
      btn.classList.toggle('active', active);
      if (active) btn.setAttribute('aria-current', 'page');
      else btn.removeAttribute('aria-current');
    });
  }

  function renderActiveView({ forceScrollBottom = false } = {}) {
    if (!ui.state) return;
    const el = getViewEl(ui.activeView);
    if (!el) return;

    const active = document.activeElement;
    const focusId = active && active.id && active.dataset && active.dataset.draft !== undefined ? active.id : null;
    const focusPos = focusId && typeof active.selectionStart === 'number' ? active.selectionStart : null;

    const oldConsole = $('#console-scroll');
    const wasConsoleNearBottom = oldConsole
      ? oldConsole.scrollHeight - oldConsole.scrollTop - oldConsole.clientHeight < 56
      : true;

    const renderer = RENDERERS[ui.activeView] || renderOverview;
    el.innerHTML = renderer(ui.state);

    if (ui.activeView === 'console') {
      const scroller = $('#console-scroll');
      if (scroller && (forceScrollBottom || wasConsoleNearBottom)) {
        scroller.scrollTop = scroller.scrollHeight;
      }
    }

    if (focusId) {
      const input = document.getElementById(focusId);
      if (input && !input.disabled) {
        input.focus({ preventScroll: true });
        const pos = Math.min(input.value.length, focusPos === null ? input.value.length : focusPos);
        try { input.setSelectionRange(pos, pos); } catch (_) { /* noop */ }
      }
    }
  }

  function switchView(view) {
    if (!VIEW_META[view] || !ui.state) return;
    ui.activeView = view;

    Object.keys(VIEW_META).forEach((key) => {
      const el = getViewEl(key);
      if (!el) return;
      const active = key === view;
      el.classList.toggle('active', active);
      el.hidden = !active;
    });

    $$('.nav-btn').forEach((btn) => {
      const active = btn.dataset.view === view;
      btn.classList.toggle('active', active);
      if (active) btn.setAttribute('aria-current', 'page');
      else btn.removeAttribute('aria-current');
    });

    updateTopbarMeta();
    renderActiveView({ forceScrollBottom: view === 'console' });
    window.scrollTo({ top: 0, behavior: 'auto' });
  }

  /** Actualiza solo los valores "en vivo" sin re-renderizar la vista. */
  function refreshLiveUI() {
    const s = ui.state;
    if (!s) return;
    const online = s.server.state === 'online';

    const setAll = (selector, value) => {
      $$(selector).forEach((el) => {
        if (el.textContent !== value) el.textContent = value;
      });
    };

    setAll('[data-live="uptime"]', formatDuration(s.server.uptimeSeconds));
    setAll('[data-live="tps"]', hasTpsData(s) ? s.server.tps.toFixed(1) : '—');

    const ramTotal = Number(s.server.memory) || 0;
    const ramUsed = Number(s.server.ramUsed) || 0;
    const ramText = online ? ramUsed.toFixed(1) : '0.0';
    setAll('[data-live="ram"]', ramText);
    const ramPct = online && ramTotal > 0 ? clampNumber(Math.round((ramUsed / ramTotal) * 100), 0, 100) : 0;
    setAll('[data-live="ram-pct"]', `${ramPct}% RAM`);
    $$('[data-live="ram-bar"]').forEach((el) => { el.style.width = `${ramPct}%`; });
    setAll('[data-live="cpu"]', online ? `${Math.round(Number(s.server.cpu) || 0)}%` : '0%');

    setAll('[data-live="world-date"]', worldDateLabel(s));
    setAll('[data-live="world-short"]', worldShortLabel(s));
    const timeMeta = TIME_META[s.world.time] || TIME_META.day;
    setAll('[data-live="world-pill"]', `${timeMeta.label} · ${getWorldClock(s)}`);
    if (s.playit) {
      setAll('[data-live="playit-uptime"]', formatDuration(s.playit.uptimeSeconds || 0));
    }

    $$('[data-live="ping"]').forEach((el) => {
      const player = s.players.find((p) => p.name === el.dataset.player);
      const text = playerPingText(player);
      if (text) el.textContent = text;
    });
    $$('[data-live="session"]').forEach((el) => {
      const player = s.players.find((p) => p.name === el.dataset.player);
      if (player) el.textContent = formatDuration(player.sessionSeconds);
    });
  }

  /* ------------------------------------------------------------------------
     Acciones
     ------------------------------------------------------------------------ */
  async function copyText(rawText, label = 'Texto') {
    const text = String(rawText ?? '').trim();
    if (!text) return;
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
      } else {
        const helper = document.createElement('textarea');
        helper.value = text;
        helper.setAttribute('readonly', '');
        helper.style.position = 'fixed';
        helper.style.opacity = '0';
        document.body.appendChild(helper);
        helper.select();
        document.execCommand('copy');
        helper.remove();
      }
      showToast(`Copiado: ${text}`, 'success');
    } catch (_) {
      showToast(`No se pudo copiar ${String(label).toLowerCase()}. Selecciónalo manualmente.`, 'error');
    }
  }

  async function copyAddress() {
    const text = ui.state && ui.state.server ? ui.state.server.address : '';
    await copyText(text, 'la IP');
  }

  function openRestartPlayitConfirm() {
    if (!ui.state || !ui.state.playit) return;
    const playit = ui.state.playit;
    const container = playit.container || 'playit-agent';
    if (['not_found', 'unknown', 'unavailable'].includes(String(playit.agentStatus || 'unknown'))) return;
    openConfirm({
      tone: 'warn',
      iconName: 'wifi',
      title: '¿Reiniciar el agente de playit.gg?',
      message: `Se reiniciará el contenedor <strong>${escapeHtml(container)}</strong>. El túnel público se cortará unos segundos y volverá a conectarse automáticamente. El servidor de Minecraft no se detiene.`,
      confirmText: 'Reiniciar agente',
      cancelText: 'Cancelar',
      onConfirm: () => performAction(() => api.restartPlayitAgent(), 'Agente de playit.gg reiniciado'),
    });
  }

  async function handleSetTime(preset) {
    const meta = TIME_META[preset];
    if (!meta || !ui.state) return;
    if (ui.state.world.time === preset) return;
    await performAction(() => api.setTime(preset), `Hora del mundo: ${meta.label}`);
  }

  async function handleSetDifficulty(level) {
    const meta = DIFF_META[level];
    if (!meta || !ui.state) return;
    if (ui.state.world.difficulty === level) return;
    await performAction(() => api.setDifficulty(level), `Dificultad cambiada a ${meta.label}`);
  }

  async function handleSetWeather(kind) {
    const meta = WEATHER_META[kind];
    if (!meta || !ui.state) return;
    if (ui.state.world.weather === kind) return;
    await performAction(() => api.setWeather(kind), `Clima cambiado a ${meta.label}`);
  }

  async function handleSaveWorld(btn) {
    if (actionLock || !ui.state || ui.state.server.state !== 'online') return;
    const original = btn.innerHTML;
    btn.disabled = true;
    btn.innerHTML = `${icon('loader', 'spin')} Guardando…`;
    const ok = await performAction(() => api.saveWorld(), 'Mundo guardado correctamente');
    if (!ok && btn.isConnected) {
      btn.disabled = false;
      btn.innerHTML = original;
    }
  }

  async function handleWhitelistToggle() {
    if (!ui.state || actionLock) return;
    const next = !ui.state.whitelist.enabled;
    if (next && ui.state.whitelist.names.length === 0) {
      openConfirm({
        tone: 'warn',
        iconName: 'shield',
        title: '¿Activar la lista blanca vacía?',
        message: 'La lista está vacía: si activas la lista blanca ahora, <strong>nadie podrá entrar</strong> hasta que añadas jugadores.',
        confirmText: 'Activar igualmente',
        cancelText: 'Cancelar',
        onConfirm: () => performAction(() => api.setWhitelistEnabled(true), 'Lista blanca activada'),
      });
      return;
    }
    await performAction(
      () => api.setWhitelistEnabled(next),
      next ? 'Lista blanca activada' : 'Lista blanca desactivada'
    );
  }

  function showFormError(form, message) {
    const error = form.querySelector('[data-error]');
    if (!error) return;
    error.textContent = message;
    error.hidden = false;
  }

  function clearFormError(form) {
    const error = form.querySelector('[data-error]');
    if (!error) return;
    error.hidden = true;
    error.textContent = '';
  }

  function submitOpForm(form) {
    if (!ui.state) return;
    const input = form.querySelector('#op-name-input');
    clearFormError(form);

    let name;
    try {
      name = api.validatePlayerName(input.value);
    } catch (err) {
      showFormError(form, err.message);
      input.focus();
      return;
    }

    const existingOp = ui.state.ops.find((n) => n.toLowerCase() === name.toLowerCase());
    if (existingOp) {
      showFormError(form, `${existingOp} ya es administrador (OP).`);
      input.focus();
      return;
    }

    const onlinePlayer = ui.state.players.find((p) => p.name.toLowerCase() === name.toLowerCase());
    const displayName = onlinePlayer ? onlinePlayer.name : name;
    const safeName = escapeHtml(displayName);

    openConfirm({
      tone: 'gold',
      iconName: 'crown',
      title: `¿Dar OP a ${displayName}?`,
      message: `<strong>${safeName}</strong> podrá ejecutar todos los comandos del servidor, incluidos <code>/gamemode</code>, <code>/ban</code> y <code>/stop</code>. Se ejecutará <code>op ${safeName}</code> por RCON.`,
      confirmText: 'Dar OP',
      cancelText: 'Cancelar',
      onConfirm: async () => {
        const done = await performAction(() => api.opPlayer(displayName), `${displayName} ahora es administrador (OP)`);
        if (done) {
          delete ui.drafts['op-name-input'];
          const el = document.getElementById('op-name-input');
          if (el) el.value = '';
        }
      },
    });
  }

  async function submitWhitelistForm(form) {
    if (!ui.state) return;
    const input = form.querySelector('#wl-name-input');
    clearFormError(form);

    let name;
    try {
      name = api.validatePlayerName(input.value);
    } catch (err) {
      showFormError(form, err.message);
      input.focus();
      return;
    }

    const existing = ui.state.whitelist.names.find((n) => n.toLowerCase() === name.toLowerCase());
    if (existing) {
      showFormError(form, `${existing} ya está en la lista blanca.`);
      input.focus();
      return;
    }

    const onlinePlayer = ui.state.players.find((p) => p.name.toLowerCase() === name.toLowerCase());
    const displayName = onlinePlayer ? onlinePlayer.name : name;
    delete ui.drafts['wl-name-input'];
    input.value = '';
    await performAction(
      () => api.addWhitelist(displayName),
      `${displayName} añadido a la lista blanca`
    );
  }

  async function executeConsole(raw) {
    const cmd = String(raw ?? '').trim();
    if (!cmd) return;
    if (!ui.state || ui.state.server.state !== 'online') {
      showToast('El servidor no está en línea en este momento.', 'error');
      return;
    }
    try {
      await api.runCommand(cmd);
    } catch (err) {
      showToast(err && err.message ? err.message : 'No se pudo ejecutar el comando.', 'error');
    }
    if (ui.activeView === 'console' && !ui.modal) focusConsoleInput();
  }

  function focusConsoleInput() {
    const input = document.getElementById('console-input');
    if (input && !input.disabled) {
      input.focus({ preventScroll: true });
      const end = input.value.length;
      try { input.setSelectionRange(end, end); } catch (_) { /* noop */ }
    }
  }

  async function submitConsoleForm(form) {
    const input = form.querySelector('#console-input');
    if (!input) return;
    const raw = input.value;
    if (!raw.trim()) {
      input.focus();
      return;
    }
    delete ui.drafts['console-input'];
    input.value = '';
    await executeConsole(raw);
  }

  /* ------------------------------------------------------------------------
     Eventos globales
     ------------------------------------------------------------------------ */
  function handleClick(event) {
    const target = event.target instanceof Element ? event.target.closest('[data-action]') : null;
    if (!target || target.disabled) return;

    switch (target.dataset.action) {
      case 'nav':
        switchView(target.dataset.view);
        break;
      case 'copy-ip':
        copyAddress();
        break;
      case 'copy-text':
        copyText(target.dataset.copy || '');
        break;
      case 'restart-playit':
        openRestartPlayitConfirm();
        break;
      case 'restart':
        openRestartConfirm();
        break;
      case 'set-time':
        handleSetTime(target.dataset.time);
        break;
      case 'set-diff':
        handleSetDifficulty(target.dataset.diff);
        break;
      case 'set-weather':
        handleSetWeather(target.dataset.weather);
        break;
      case 'toggle-op':
        handleToggleOp(target.dataset.player);
        break;
      case 'remove-op':
        handleToggleOp(target.dataset.player);
        break;
      case 'whitelist-toggle':
        handleWhitelistToggle();
        break;
      case 'remove-whitelist':
        openWhitelistRemoveConfirm(target.dataset.player);
        break;
      case 'save-world':
        handleSaveWorld(target);
        break;
      case 'open-announce':
        openAnnounceModal();
        break;
      case 'open-create-world':
        openCreateWorldModal();
        break;
      case 'switch-world':
        openSwitchWorldConfirm(target.dataset.worldId);
        break;
      case 'delete-world':
        openDeleteWorldModal(target.dataset.worldId);
        break;
      case 'edit-server-profile':
        openEditServerModal();
        break;
      case 'cmd-chip':
        executeConsole(target.dataset.cmd);
        break;
      default:
        break;
    }
  }

  function handleSubmit(event) {
    const form = event.target instanceof Element ? event.target.closest('form[data-form]') : null;
    if (!form) return;
    event.preventDefault();

    switch (form.dataset.form) {
      case 'op-form':
        submitOpForm(form);
        break;
      case 'wl-form':
        submitWhitelistForm(form);
        break;
      case 'console-form':
        submitConsoleForm(form);
        break;
      default:
        break;
    }
  }

  function handleInput(event) {
    const target = event.target;
    if (!(target instanceof HTMLElement)) return;
    if (target.dataset && target.dataset.draft !== undefined) {
      ui.drafts[target.id] = target.value;
      const form = target.closest('form');
      if (form) clearFormError(form);
    }
  }

  function handleKeydown(event) {
    if (event.key === 'Escape' && ui.modal && ui.modal.dismissible) {
      closeModal();
    }
  }

  /* ------------------------------------------------------------------------
     Inicialización
     ------------------------------------------------------------------------ */
  /**
   * Elige el adaptador:
   *  - Si la página se sirve por http(s) y `api/health` responde (add-on real),
   *    usa HttpMinecraftApi.
   *  - Si se abre como archivo local o no hay backend, usa MockMinecraftApi.
   *  - Se puede forzar la demo con `?demo=1`.
   */
  async function selectApi() {
    const params = new URLSearchParams(window.location.search);
    const forceDemo = params.get('demo') === '1';
    const isHttp = window.location.protocol === 'http:' || window.location.protocol === 'https:';
    if (!forceDemo && isHttp && typeof window.HttpMinecraftApi === 'function') {
      const real = new window.HttpMinecraftApi('api');
      if (await real.connect()) return real;
    }
    return new window.MockMinecraftApi();
  }

  async function init() {
    modalRoot = $('#modal-root');
    toastRoot = $('#toast-root');

    document.addEventListener('click', handleClick);
    document.addEventListener('submit', handleSubmit);
    document.addEventListener('input', handleInput);
    document.addEventListener('keydown', handleKeydown);

    api = await selectApi();
    window.mcApi = api; // útil para depurar desde la consola del navegador

    api.subscribe((state) => {
      if (!state) return;
      ui.state = state;
      updateChrome(state);
      updateTopbarMeta();
      renderActiveView();
    });

    // Métricas "en vivo": cada 2 s se actualizan los números sin re-renderizar
    // la vista, para no perder el foco mientras escribes en un formulario.
    // En modo real, tickMetrics() consulta `api/state`; solo emite si cambia
    // algo estructural (jugadores, logs, mundo, etc.).
    setInterval(async () => {
      if (!ui.state || !api) return;
      try {
        const snapshot = await api.tickMetrics();
        if (snapshot) {
          ui.state = snapshot;
          refreshLiveUI();
        }
      } catch (_) {
        // Fallo transitorio: conservamos el último estado conocido.
      }
    }, 2000);
  }

  function boot() {
    init().catch((err) => {
      console.error('[bloque-central] Error inicializando el panel:', err);
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
