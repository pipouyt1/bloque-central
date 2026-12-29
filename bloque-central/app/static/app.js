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
    players: { title: 'Jugadores', subtitle: 'Permisos, ranking, tiempo jugado y sanciones' },
    world: { title: 'Mundo', subtitle: 'Hora, clima y dificultad en tiempo real' },
    worlds: { title: 'Mundos', subtitle: 'Crea, guarda y alterna entre tus mundos' },
    instances: { title: 'Instancias', subtitle: 'Servidores secundarios, RAM y watchdog' },
    backups: { title: 'Backups', subtitle: 'Copias de seguridad, perfiles y tareas programadas' },
    tools: { title: 'Herramientas', subtitle: 'Estadísticas, plugins/mods, mapa, archivos y rendimiento' },
    system: { title: 'Sistema', subtitle: 'Integraciones, notificaciones, seguridad y auditoría' },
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

  const SOFT_SHUTDOWN_FALLBACK_STEPS = [
    { key: 'prepare', label: 'Preparando el mundo destino', detail: 'Iniciando la instancia secundaria y aceptando transferencias' },
    { key: 'notice', label: 'Mostrando la barra de jefe', detail: 'Avisando a los jugadores conectados' },
    { key: 'transfer', label: 'Transfiriendo jugadores', detail: 'Enviando a todos al mundo destino' },
    { key: 'stop', label: 'Apagando el servidor principal', detail: 'Guardando el mundo y deteniendo mc-server' },
    { key: 'maintenance', label: 'Activando el modo mantenimiento', detail: 'Mostrando el mensaje y redirigiendo la dirección original al mundo de espera' },
    { key: 'save', label: 'Guardando estado', detail: 'El servidor principal queda apagado suavemente' },
  ];

  const SOFT_RETURN_FALLBACK_STEPS = [
    { key: 'prepare', label: 'Preparando la devolución', detail: 'Liberando el puerto original sin cortar a los jugadores conectados' },
    { key: 'start', label: 'Iniciando el servidor principal', detail: 'Deteniendo mantenimiento, arrancando mc-server y esperando RCON' },
    { key: 'transfer', label: 'Avisando y devolviendo a todos', detail: 'Barra de jefe en el mundo destino y transferencia al mundo original' },
    { key: 'finish', label: 'Finalizando', detail: 'Servidor principal de vuelta en línea' },
  ];

  const CHAT_COLORS = ['gold', 'yellow', 'aqua', 'green', 'red', 'light_purple', 'blue', 'white', 'gray'];

  function colorOptionsHtml(selected) {
    const value = String(selected || '').toLowerCase();
    return CHAT_COLORS.map((c) => `<option value="${c}"${value === c ? ' selected' : ''}>${c}</option>`).join('');
  }

  const BOSSBAR_COLORS = [
    { value: 'yellow', label: 'Amarillo' },
    { value: 'green', label: 'Verde' },
    { value: 'blue', label: 'Azul' },
    { value: 'red', label: 'Rojo' },
    { value: 'purple', label: 'Morado' },
    { value: 'pink', label: 'Rosa' },
    { value: 'white', label: 'Blanco' },
  ];

  const SOFT_RESTART_FALLBACK_STEPS = [
    { key: 'prepare', label: 'Preparando el mundo de espera', detail: 'Iniciando la instancia y aceptando transferencias' },
    { key: 'transfer', label: 'Avisando y transfiriendo jugadores', detail: 'Barra de jefe y paso al mundo de espera' },
    { key: 'stop', label: 'Deteniendo el servidor principal', detail: 'Guardando el mundo para aplicar los cambios' },
    { key: 'maintenance', label: 'Activando el modo mantenimiento', detail: 'La dirección original redirige al mundo de espera' },
    { key: 'start', label: 'Iniciando el servidor principal', detail: 'Esperando a que RCON responda' },
    { key: 'check', label: 'Comprobando mods y datapacks', detail: 'Verificando instalación y errores de carga' },
    { key: 'return', label: 'Devolviendo a los jugadores', detail: 'Volviendo al mundo original si todo está correcto' },
  ];

  const DELAY_OPTIONS_SECONDS = [
    { value: 3, label: '3 segundos' },
    { value: 5, label: '5 segundos' },
    { value: 8, label: '8 segundos' },
    { value: 12, label: '12 segundos' },
  ];
  const DELAY_OPTIONS_MINUTES = [
    { value: 60, label: '1 minuto' },
    { value: 120, label: '2 minutos' },
    { value: 180, label: '3 minutos' },
    { value: 240, label: '4 minutos' },
    { value: 300, label: '5 minutos' },
  ];

  function delayOptionsHtml(selected = 5) {
    const selectedValue = Number(selected);
    const render = (items) => items.map((item) => `<option value="${item.value}"${item.value === selectedValue ? ' selected' : ''}>${item.label}</option>`).join('');
    return `<optgroup label="Segundos">${render(DELAY_OPTIONS_SECONDS)}</optgroup><optgroup label="Minutos">${render(DELAY_OPTIONS_MINUTES)}</optgroup>`;
  }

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
    authEnabled: false,
    authUser: '',
    authRole: '',
    authRoleLabel: '',
    authPermissions: [],
    authBuiltin: false,
    authPasswordSource: 'disabled',
    totpEnabled: false,
    publicAnnouncementImage: null,
    publicAnnouncementType: 'announcement',
    publicAnnouncementPinned: false,
    publicAnnouncementSendWebhook: true,
    lastErrorId: null,
    swapAlertActive: false,
  };

  const ROLE_LABELS = {
    admin: 'Administrador',
    moderator: 'Moderador',
    viewer: 'Solo lectura',
  };

  const ANNOUNCEMENT_TYPES = [
    { id: 'announcement', label: 'Anuncio', tone: 'green' },
    { id: 'info', label: 'Información', tone: 'blue' },
    { id: 'warning', label: 'Advertencia', tone: 'amber' },
    { id: 'critical', label: 'Error grave', tone: 'red' },
    { id: 'maintenance', label: 'Mantenimiento programado', tone: 'purple' },
  ];
  const ANNOUNCEMENT_TYPE_MAP = Object.fromEntries(ANNOUNCEMENT_TYPES.map((item) => [item.id, item]));

  let modalSeq = 0;
  let actionLock = false;
  let modalRoot = null;
  let toastRoot = null;
  let panelStarted = false;
  let metricsTimer = null;

  /* ------------------------------------------------------------------------
     Helpers generales
     ------------------------------------------------------------------------ */
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  /* ------------------------------------------------------------------------
     Roles y permisos (espejo de los permisos del backend)
     ------------------------------------------------------------------------ */
  function can(permission) {
    if (!permission || permission === 'view') return true;
    if (!ui.authEnabled) return true;
    return Array.isArray(ui.authPermissions) && ui.authPermissions.includes(permission);
  }

  function permissionDeniedToast() {
    showToast('Tu rol no permite realizar esta acción.', 'error');
  }

  function applySessionFromState(state) {
    if (!state || typeof state !== 'object') return;
    const s = state.session;
    if (s && typeof s === 'object') {
      ui.authEnabled = Boolean(s.authEnabled);
      ui.authUser = s.user || ui.authUser || '';
      ui.authRole = s.role || '';
      ui.authRoleLabel = s.roleLabel || ROLE_LABELS[s.role] || '';
      ui.authPermissions = Array.isArray(s.permissions) ? s.permissions.slice() : [];
      ui.authBuiltin = Boolean(s.builtin);
      ui.authPasswordSource = s.passwordSource || 'disabled';
      if (typeof s.totpEnabled === 'boolean') {
        ui.totpEnabled = s.totpEnabled;
        if (api) api.totpEnabled = s.totpEnabled;
      }
    }
  }

  const ACTION_PERMS = {
    'restart-playit': 'server.control', 'restart': 'server.control', 'dismiss-last-error': 'server.control',
    'swap-activate': 'server.control', 'swap-deactivate': 'server.control', 'swap-delete': 'server.control',
    'set-time': 'server.control', 'set-diff': 'server.control', 'set-weather': 'server.control',
    'save-world': 'server.control', 'soft-shutdown': 'server.control', 'soft-return': 'server.control',
    'repair-gateway': 'server.control', 'edit-maintenance': 'server.control',
    'open-create-world': 'server.control', 'open-create-instance': 'server.control',
    'instance-start': 'server.control', 'instance-stop': 'server.control', 'instance-edit-memory': 'server.control',
    'instance-sync': 'server.control', 'instance-toggle-protect': 'server.control', 'instance-delete': 'server.control',
    'dismiss-watchdog': 'server.control', 'switch-world': 'server.control', 'delete-world': 'server.control',
    'edit-server-profile': 'server.control', 'server-start': 'server.control', 'server-stop': 'server.control',
    'vacation-enable': 'server.control', 'vacation-disable': 'server.control', 'vacation-exit-start': 'server.control',
    'alert-dismiss': 'server.control',
    'toggle-op': 'players.manage', 'remove-op': 'players.manage', 'whitelist-toggle': 'players.manage',
    'remove-whitelist': 'players.manage', 'open-announce': 'players.manage', 'open-bossbar-announce': 'players.manage',
    'player-msg': 'players.manage', 'player-moderate': 'players.manage', 'player-pardon': 'players.manage',
    'cmd-chip': 'players.manage',
    'datapack-delete': 'content.manage', 'playtime-reset': 'content.manage', 'backup-now': 'content.manage',
    'backup-delete': 'content.manage', 'scheduler-toggle': 'content.manage', 'scheduler-run': 'content.manage',
    'scheduler-delete': 'content.manage', 'tool-pregen-start': 'content.manage', 'tool-pregen-status': 'content.manage',
    'tool-pregen-pause': 'content.manage', 'tool-pregen-cancel': 'content.manage', 'tool-lag-health': 'content.manage',
    'tool-lag-start': 'content.manage', 'tool-lag-stop': 'content.manage', 'tool-cleanup-items': 'content.manage',
    'tool-save-all': 'content.manage', 'addon-refresh-health': 'content.manage', 'addon-check-updates': 'content.manage',
    'server-update-check': 'content.manage', 'map-refresh': 'content.manage',
    'backup-restore': 'system.manage', 'addon-toggle': 'system.manage', 'addon-delete': 'system.manage',
    'addon-update': 'system.manage', 'server-update-apply': 'system.manage', 'profile-apply': 'system.manage',
    'profile-delete': 'system.manage', 'config-load': 'system.manage', 'config-save': 'system.manage',
    'chat-token-regen': 'system.manage',
    'public-announcement-delete': 'content.manage', 'public-announcement-image-clear': 'content.manage',
    'public-announcement-pin': 'content.manage', 'public-announcement-webhook': 'content.manage',
    'server-address-reset': 'server.control',
    'user-create': 'users.manage', 'user-edit': 'users.manage', 'user-delete': 'users.manage',
  };

  const FORM_PERMS = {
    'op-form': 'players.manage', 'wl-form': 'players.manage', 'console-form': 'players.manage',
    'primary-memory-form': 'server.control', 'swap-create-form': 'server.control',
    'profile-save-form': 'system.manage', 'scheduler-add-form': 'content.manage',
    'public-announcement-form': 'content.manage', 'server-address-form': 'server.control',
    'integrations-form': 'system.manage', 'user-form': 'users.manage',
  };

  /* ------------------------------------------------------------------------
     Tema claro / oscuro
     ------------------------------------------------------------------------ */
  function currentTheme() {
    return document.documentElement.dataset.theme === 'light' ? 'light' : 'dark';
  }

  function applyTheme(theme, persist = true) {
    const next = theme === 'light' ? 'light' : 'dark';
    document.documentElement.dataset.theme = next;
    if (persist) {
      try { localStorage.setItem('bc_theme', next); } catch (_) { /* sin almacenamiento */ }
    }
    const btn = $('#theme-toggle');
    if (btn) {
      const isLight = next === 'light';
      btn.title = isLight ? 'Cambiar a modo oscuro' : 'Cambiar a modo claro';
      btn.setAttribute('aria-label', btn.title);
      const use = btn.querySelector('use');
      if (use) use.setAttribute('href', isLight ? '#i-moon' : '#i-sun');
    }
  }

  function toggleTheme() {
    applyTheme(currentTheme() === 'light' ? 'dark' : 'light', true);
  }

  function initTheme() {
    applyTheme(currentTheme(), false);
    if (window.matchMedia) {
      const mq = window.matchMedia('(prefers-color-scheme: light)');
      const onChange = (event) => {
        let saved = null;
        try { saved = localStorage.getItem('bc_theme'); } catch (_) { saved = null; }
        if (!saved) applyTheme(event.matches ? 'light' : 'dark', false);
      };
      if (mq.addEventListener) mq.addEventListener('change', onChange);
      else if (mq.addListener) mq.addListener(onChange);
    }
  }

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

  function formatBytes(bytes) {
    const value = Number(bytes);
    if (!Number.isFinite(value) || value <= 0) return '—';
    if (value >= 1024 ** 3) return `${(value / 1024 ** 3).toFixed(2)} GB`;
    if (value >= 1024 ** 2) return `${(value / 1024 ** 2).toFixed(1)} MB`;
    if (value >= 1024) return `${(value / 1024).toFixed(0)} KB`;
    return `${value} B`;
  }

  function formatPlaytime(seconds) {
    const total = Math.max(0, Math.floor(Number(seconds) || 0));
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor((total % 3600) / 60);
    if (hours >= 24) {
      const days = Math.floor(hours / 24);
      return `${days}d ${hours % 24}h ${minutes}m`;
    }
    if (hours > 0) return `${hours}h ${minutes}m`;
    if (minutes > 0) return `${minutes}m ${total % 60}s`;
    return `${total % 60}s`;
  }

  function extrasOf(s) {
    return (s && s.extras) || {};
  }

  function taskScheduleLabel(task) {
    const target = task.destinationId
      ? ` · destino: ${task.destinationId}`
      : (task.instanceId ? ` · instancia: ${task.instanceId}` : '');
    if (task.type === 'idle_stop') return `Tras ${task.minutes || 30} min sin jugadores`;
    if (task.type === 'secondary_idle_stop') return `Tras ${task.minutes || 30} min sin jugadores${target}`;
    const times = [];
    if (task.time) times.push(task.time);
    (task.times || []).forEach((t) => { if (t && !times.includes(t)) times.push(t); });
    if (times.length) return `Cada día a las ${times.join(', ')}${target}`;
    if (Number(task.intervalMinutes) > 0) return `Cada ${task.intervalMinutes} min${target}`;
    return `Sin horario${target}`;
  }

  const TASK_TYPE_META = {
    backup: 'Backup',
    restart: 'Reinicio',
    announce: 'Anuncio',
    cleanup: 'Limpieza de objetos',
    idle_stop: 'Apagado por inactividad',
    summary: 'Resumen diario/semanal',
    maintenance: 'Mantenimiento programado (apagado suave)',
    soft_shutdown: 'Apagado Suave programado',
    secondary_start: 'Encender instancia secundaria',
    secondary_stop: 'Apagar instancia secundaria',
    secondary_idle_stop: 'Apagar instancia por inactividad',
    primary_start: 'Encender servidor principal',
    primary_stop: 'Apagar servidor principal',
    vacation_start: 'Iniciar modo vacaciones',
    whitelist_on: 'Activar lista blanca',
    whitelist_off: 'Desactivar lista blanca',
  };

  function renderSparkline(samples, key, { color = '#3b82f6', max = null, height = 56, width = 320, suffix = '' } = {}) {
    const values = (samples || []).map((s) => (typeof s[key] === 'number' ? s[key] : null));
    const present = values.filter((v) => v !== null);
    if (present.length < 2) {
      return `<div class="spark-empty">Recopilando datos…</div>`;
    }
    const top = max !== null ? max : Math.max(...present, 1);
    const bottom = Math.min(0, ...present);
    const span = Math.max(1, top - bottom);
    const points = [];
    values.forEach((v, index) => {
      if (v === null) return;
      const x = (index / Math.max(1, values.length - 1)) * width;
      const y = height - ((v - bottom) / span) * (height - 6) - 3;
      points.push(`${x.toFixed(1)},${y.toFixed(1)}`);
    });
    const last = present[present.length - 1];
    return `
      <div class="spark-wrap">
        <svg class="spark" viewBox="0 0 ${width} ${height}" preserveAspectRatio="none" role="img" aria-label="Gráfica">
          <polyline fill="none" stroke="${color}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round" points="${points.join(' ')}"></polyline>
        </svg>
        <span class="spark-value">${escapeHtml(String(Math.round(last * 10) / 10))}${escapeHtml(suffix)}</span>
      </div>`;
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

  function openAnnounceModal(initialMode = 'chat') {
    if (!ui.state) return;
    const startMode = initialMode === 'bossbar' ? 'bossbar' : initialMode === 'title' ? 'title' : 'chat';
    const softActive = Boolean(ui.state.soft && ui.state.soft.active);
    if (ui.state.server.state !== 'online' && !(softActive && startMode === 'bossbar')) return;

    const html = `
      <div class="modal-backdrop">
        <div class="modal modal-md" role="dialog" aria-modal="true" aria-labelledby="announce-title">
          <button type="button" class="modal-x" data-close aria-label="Cerrar">${icon('x')}</button>
          <div class="modal-icon tone-gold">${icon('megaphone')}</div>
          <h3 id="announce-title">Anunciar en el servidor</h3>
          <p id="announce-help">Elige cómo quieres mostrar el anuncio a todos los jugadores conectados.</p>
          <div class="announce-mode-tabs" role="group" aria-label="Tipo de anuncio">
            <button type="button" class="announce-mode-btn active" data-announce-mode="chat" aria-pressed="true">${icon('megaphone')} Chat</button>
            <button type="button" class="announce-mode-btn" data-announce-mode="title" aria-pressed="false">${icon('monitor')} Pantalla completa</button>
            <button type="button" class="announce-mode-btn" data-announce-mode="bossbar" aria-pressed="false">${icon('bar-chart')} Barra de jefe</button>
          </div>
          <form class="modal-form" id="announce-form" novalidate>
            <label class="form-label" for="announce-input" id="announce-main-label">Mensaje</label>
            <textarea class="textarea" id="announce-input" rows="3" maxlength="200" placeholder="Ej.: ¡Evento PvP esta noche a las 21:00!" spellcheck="false"></textarea>
            <div class="char-count" id="announce-count">0 / 200</div>
            <div id="announce-subtitle-wrap" hidden>
              <label class="form-label" for="announce-subtitle">Subtítulo (opcional)</label>
              <input class="input" id="announce-subtitle" type="text" maxlength="120" placeholder="Ej.: Esta noche a las 21:00" spellcheck="false" autocapitalize="sentences" />
              <div class="char-count" id="announce-subtitle-count">0 / 120</div>
            </div>
            <div id="announce-duration-wrap" hidden>
              <label class="form-label" for="announce-duration">Duración en pantalla</label>
              <select class="input" id="announce-duration">
                <option value="2">2 segundos</option>
                <option value="4" selected>4 segundos</option>
                <option value="6">6 segundos</option>
                <option value="8">8 segundos</option>
              </select>
            </div>
            <div id="announce-bossbar-color-wrap" hidden>
              <label class="form-label" for="announce-bossbar-color">Color de la barra de jefe</label>
              <select class="input" id="announce-bossbar-color">
                ${BOSSBAR_COLORS.map((c) => `<option value="${c.value}"${c.value === 'yellow' ? ' selected' : ''}>${c.label}</option>`).join('')}
              </select>
            </div>
            <div id="announce-preview" class="announce-preview" hidden aria-hidden="true">
              <div class="announce-preview-bar">${icon('monitor')} Vista previa en el juego</div>
              <div class="announce-preview-screen">
                <div class="announce-preview-title" id="announce-preview-title">Tu título aquí</div>
                <div class="announce-preview-sub" id="announce-preview-sub"></div>
              </div>
            </div>
            <div id="announce-bossbar-preview" class="announce-bossbar-preview" data-color="yellow" hidden aria-hidden="true">
              <div class="announce-bossbar-label"><span id="announce-bossbar-preview-text">Tu anuncio aquí</span></div>
              <div class="announce-bossbar-track"><span></span></div>
            </div>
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
    const help = $('#announce-help', root);
    const mainLabel = $('#announce-main-label', root);
    const subtitleWrap = $('#announce-subtitle-wrap', root);
    const subtitleInput = $('#announce-subtitle', root);
    const subtitleCount = $('#announce-subtitle-count', root);
    const durationWrap = $('#announce-duration-wrap', root);
    const durationSelect = $('#announce-duration', root);
    const bossbarColorWrap = $('#announce-bossbar-color-wrap', root);
    const bossbarColor = $('#announce-bossbar-color', root);
    const preview = $('#announce-preview', root);
    const previewTitle = $('#announce-preview-title', root);
    const previewSub = $('#announce-preview-sub', root);
    const bossbarPreview = $('#announce-bossbar-preview', root);
    const bossbarPreviewText = $('#announce-bossbar-preview-text', root);
    const error = $('#announce-error', root);
    const sendBtn = $('#announce-send', root);

    let mode = 'chat';

    const showError = (message) => {
      error.textContent = message;
      error.hidden = false;
    };

    const updateCounts = () => {
      count.textContent = `${input.value.length} / ${input.maxLength}`;
      count.classList.toggle('is-near', input.value.length >= input.maxLength - 20);
      subtitleCount.textContent = `${subtitleInput.value.length} / 120`;
      subtitleCount.classList.toggle('is-near', subtitleInput.value.length >= 100);
    };

    const updatePreview = () => {
      if (mode === 'bossbar') {
        bossbarPreviewText.textContent = input.value.trim() || 'Tu anuncio aquí';
        bossbarPreview.dataset.color = bossbarColor.value || 'yellow';
        return;
      }
      if (mode !== 'title') return;
      const title = input.value.trim();
      const subtitle = subtitleInput.value.trim();
      previewTitle.textContent = title || 'Tu título aquí';
      previewSub.textContent = subtitle;
      previewSub.hidden = !subtitle;
    };

    const setMode = (nextMode) => {
      mode = nextMode === 'title' ? 'title' : nextMode === 'bossbar' ? 'bossbar' : 'chat';
      const isTitle = mode === 'title';
      const isBossbar = mode === 'bossbar';
      $$('.announce-mode-btn', root).forEach((btn) => {
        const active = btn.dataset.announceMode === mode;
        btn.classList.toggle('active', active);
        btn.setAttribute('aria-pressed', String(active));
      });
      help.innerHTML = isTitle
        ? 'El título aparecerá <strong>en toda la pantalla</strong> de todos los jugadores con letra grande. El subtítulo es opcional y se muestra debajo.'
        : isBossbar
          ? 'El mensaje aparecerá en la <strong>barra de jefe</strong> (la barra superior de la pantalla) de los jugadores. Durante un apagado suave se envía al mundo destino; si no, al servidor principal.'
          : 'El mensaje aparecerá en el chat de todos los jugadores conectados mediante <code>say</code>.';
      mainLabel.textContent = isTitle ? 'Título (letra grande)' : isBossbar ? 'Mensaje para la barra de jefe' : 'Mensaje';
      input.maxLength = isTitle ? 90 : isBossbar ? 160 : 200;
      input.rows = isTitle || isBossbar ? 2 : 3;
      input.placeholder = isTitle
        ? 'Ej.: ¡EVENTO PVP!'
        : isBossbar
          ? 'Ej.: ¡Evento PvP en 10 minutos!'
          : 'Ej.: ¡Evento PvP esta noche a las 21:00!';
      subtitleWrap.hidden = !isTitle;
      durationWrap.hidden = !isTitle;
      preview.hidden = !isTitle;
      bossbarColorWrap.hidden = !isBossbar;
      bossbarPreview.hidden = !isBossbar;
      error.hidden = true;
      updateCounts();
      updatePreview();
      if (input && document.contains(input)) input.focus({ preventScroll: true });
    };

    $$('.announce-mode-btn', root).forEach((btn) => {
      btn.addEventListener('click', () => setMode(btn.dataset.announceMode));
    });

    input.addEventListener('input', () => {
      updateCounts();
      updatePreview();
      error.hidden = true;
    });

    subtitleInput.addEventListener('input', () => {
      updateCounts();
      updatePreview();
      error.hidden = true;
    });
    bossbarColor.addEventListener('change', () => {
      updatePreview();
      error.hidden = true;
    });

    input.addEventListener('keydown', (event) => {
      if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) {
        event.preventDefault();
        form.requestSubmit();
      }
    });
    subtitleInput.addEventListener('keydown', (event) => {
      if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) {
        event.preventDefault();
        form.requestSubmit();
      }
    });

    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      const message = input.value.trim();
      if (mode === 'bossbar') {
        if (!message) {
          showError('Escribe un mensaje para la barra de jefe.');
          input.focus();
          return;
        }
        if (message.length > 160) {
          showError('El mensaje de la barra de jefe no puede superar los 160 caracteres.');
          input.focus();
          return;
        }
        if (actionLock) return;
        const color = bossbarColor.value || 'yellow';
        sendBtn.disabled = true;
        sendBtn.innerHTML = `${icon('loader', 'spin')} Enviando…`;
        closeModal();
        await performAction(
          () => api.announce({ mode: 'bossbar', message, color }),
          'Anuncio en barra de jefe enviado'
        );
        return;
      }
      if (mode === 'title') {
        if (!message) {
          showError('Escribe un título para mostrar en pantalla completa.');
          input.focus();
          return;
        }
        if (message.length > 90) {
          showError('El título no puede superar los 90 caracteres.');
          input.focus();
          return;
        }
        const subtitle = subtitleInput.value.trim();
        if (subtitle.length > 120) {
          showError('El subtítulo no puede superar los 120 caracteres.');
          subtitleInput.focus();
          return;
        }
        if (actionLock) return;
        const stay = Number(durationSelect.value) || 4;
        const payload = {
          mode: 'title',
          message,
          subtitle,
          times: { fadeIn: 0.5, stay, fadeOut: 0.5 },
        };
        sendBtn.disabled = true;
        sendBtn.innerHTML = `${icon('loader', 'spin')} Enviando…`;
        closeModal();
        await performAction(() => api.announce(payload), 'Anuncio a pantalla completa enviado');
        return;
      }
      if (!message) {
        showError('Escribe un mensaje antes de enviarlo.');
        input.focus();
        return;
      }
      if (actionLock) return;
      sendBtn.disabled = true;
      sendBtn.innerHTML = `${icon('loader', 'spin')} Enviando…`;
      closeModal();
      await performAction(() => api.announce({ mode: 'chat', message }), 'Anuncio enviado al chat');
    });

    setMode(startMode);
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
        const currentStep = stepsList.querySelector('.restart-step.is-current');
        if (currentStep) {
          currentStep.classList.remove('is-current');
          currentStep.classList.add('is-error');
          const indicator = currentStep.querySelector('.step-indicator');
          if (indicator) indicator.innerHTML = icon('x');
        }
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
    const initialQuietRcon = s.server.broadcastRconToOps === false;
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

            <label class="profile-quiet-check" for="profile-quiet-rcon">
              <input type="checkbox" id="profile-quiet-rcon" ${initialQuietRcon ? 'checked' : ''} />
              <span>
                <strong>Ocultar los logs de RCON en el chat de operadores</strong>
                <small>Evita que las acciones del panel (hora, clima, barra de jefe, anuncios, transferencias…) muestren la respuesta de los comandos en el chat global de los operadores. Pone <code>broadcast-rcon-to-ops=false</code> y <code>broadcast-console-to-ops=false</code> en <code>server.properties</code>. Los anuncios, títulos y barras de jefe siguen funcionando igual.</small>
              </span>
            </label>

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
    const quietCheck = $('#profile-quiet-rcon', root);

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
    quietCheck.addEventListener('change', () => { error.hidden = true; });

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
      const quietNow = Boolean(quietCheck.checked);
      const quietChanged = quietNow !== initialQuietRcon;
      if (!motdChanged && !iconChanged && !quietChanged) {
        closeModal();
        showToast('No hay cambios que guardar.', 'info');
        return;
      }
      const payload = {
        motd,
        removeIcon: iconChange.type === 'remove',
        iconBase64: iconChange.type === 'write' ? iconChange.dataUrl.split(',')[1] : null,
      };
      if (quietChanged) payload.quietRconChat = quietNow;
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
    const serverMemory = Number(s.server.memory);
    const hasServerMemory = s.server.memory !== null && s.server.memory !== undefined && Number.isFinite(serverMemory) && serverMemory > 0;
    const ramPct = online && hasServerMemory ? clampNumber(Math.round((s.server.ramUsed / serverMemory) * 100), 0, 100) : 0;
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
          <div class="stat-value"><span data-live="ram">${ramText}</span><small>GB / ${hasServerMemory ? `${escapeHtml(String(serverMemory))} GB` : 'límite desconocido'}</small></div>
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

    const extras = extrasOf(s);
    const playtime = extras.playtime || { items: [], events: [] };
    const banned = (extras.moderation && extras.moderation.banned) || [];
    const bannedNames = new Set(banned.map((b) => String(b.name || '').toLowerCase()));
    const playtimeItems = (playtime.items || []).slice(0, 20);
    const leaderboardMarkup = playtimeItems.length
      ? playtimeItems.map((item) => {
          const stats = item.stats || null;
          const isBanned = bannedNames.has(String(item.name || '').toLowerCase());
          const statsText = stats
            ? `${stats.deaths} muertes · ${stats.mobKills} mobs · ${stats.mined} bloques minados`
            : 'Sin estadísticas de mundo';
          return `
            <div class="lb-row${item.online ? ' is-online' : ''}">
              <span class="lb-rank rank-${Math.min(item.rank || 0, 4)}">${item.rank === 1 ? icon('crown') : `#${item.rank}`}</span>
              ${playerAvatar(item.name, 'avatar sm')}
              <div class="lb-main">
                <span class="player-name">${escapeHtml(item.name)} ${item.online ? '<span class="mini-pill tone-green"><span class="badge-dot"></span> en línea</span>' : ''} ${isBanned ? '<span class="badge badge-op">BANEADO</span>' : ''}</span>
                <span class="op-sub">${escapeHtml(statsText)}</span>
              </div>
              <div class="lb-metrics">
                <div><strong>${formatPlaytime(item.totalSeconds)}</strong><small>total</small></div>
                <div><strong>${formatPlaytime(item.todaySeconds || 0)}</strong><small>hoy</small></div>
                <div><strong>${formatPlaytime(item.weekSeconds || 0)}</strong><small>7 días</small></div>
                <div><strong>${item.online ? formatPlaytime(item.sessionSeconds || 0) : `${item.sessions || 0}`}</strong><small>${item.online ? 'sesión actual' : 'sesiones'}</small></div>
              </div>
              <div class="lb-actions">
                <button type="button" class="btn btn-ghost btn-sm" data-action="player-msg" data-player="${escapeHtml(item.name)}" ${disabled}>${icon('send')} Mensaje</button>
                <button type="button" class="btn btn-ghost btn-sm" data-action="player-moderate" data-player="${escapeHtml(item.name)}" ${disabled}>${icon('shield')} Sancionar</button>
                ${isBanned ? `<button type="button" class="btn btn-ghost btn-sm" data-action="player-pardon" data-player="${escapeHtml(item.name)}" ${disabled}>${icon('check')} Perdonar</button>` : ''}
              </div>
            </div>`;
        }).join('')
      : emptyState('crown', 'Todavía no hay tiempo jugado', 'El panel registrará automáticamente cuánto juega cada persona en cuanto entre al servidor.');

    const events = (playtime.events || []).slice(-12).reverse();
    const eventsMarkup = events.length
      ? events.map((ev) => `<div class="event-row"><span class="event-dot ${ev.type === 'join' ? 'is-join' : 'is-leave'}"></span><span><strong>${escapeHtml(ev.name)}</strong> ${ev.type === 'join' ? 'entró' : `salió${ev.seconds ? ` (${formatPlaytime(ev.seconds)})` : ''}`}</span><small>${escapeHtml(formatLogTime(ev.ts) || '')}</small></div>`).join('')
      : `<div class="empty-inline">${icon('clock')}<span>Sin conexiones registradas todavía.</span></div>`;

    const bannedMarkup = banned.length
      ? banned.map((b) => `<div class="event-row"><span class="event-dot is-leave"></span><span><strong>${escapeHtml(b.name)}</strong> · ${escapeHtml(b.reason || 'Sin motivo')}${b.expires && b.expires !== 'forever' ? ` · hasta ${escapeHtml(String(b.expires).slice(0, 16).replace('T', ' '))}` : ''}</span><button type="button" class="btn btn-ghost btn-sm" data-action="player-pardon" data-player="${escapeHtml(b.name)}" ${disabled}>${icon('check')} Perdonar</button></div>`).join('')
      : `<div class="empty-inline">${icon('shield')}<span>No hay jugadores baneados.</span></div>`;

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
      </div>

      <section class="card leaderboard-card">
        <div class="card-head">
          <div>
            <h3 class="section-title">${icon('crown')} Ranking de tiempo jugado <span class="count-pill">${playtimeItems.length}</span></h3>
            <p class="section-sub">Tiempo total histórico por jugador (incluye datos de Minecraft y el registro del panel) · hoy y últimos 7 días.</p>
          </div>
          <div class="card-head-actions">
            <span class="chip">${icon('activity')} Total: ${formatPlaytime(playtime.totalSeconds || 0)}</span>
            <button type="button" class="btn btn-ghost btn-sm" data-action="playtime-reset">${icon('rotate')} Reiniciar contadores</button>
          </div>
        </div>
        <div class="lb-list">${leaderboardMarkup}</div>
      </section>

      <div class="two-col">
        <section class="card">
          <div class="card-head">
            <div>
              <h3 class="section-title">${icon('clock')} Historial de conexiones</h3>
              <p class="section-sub">Últimas entradas y salidas detectadas.</p>
            </div>
          </div>
          <div class="event-list">${eventsMarkup}</div>
        </section>
        <section class="card">
          <div class="card-head">
            <div>
              <h3 class="section-title">${icon('shield')} Sanciones y baneados <span class="count-pill">${banned.length}</span></h3>
              <p class="section-sub">Kick, ban, tempban y mensajes privados por RCON.</p>
            </div>
          </div>
          <div class="event-list">${bannedMarkup}</div>
        </section>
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
    const meta = (s && s.meta) || {};
    const opBusy = Boolean(
      (meta.restart && meta.restart.active)
      || (meta.worldOp && meta.worldOp.active)
      || (meta.profileOp && meta.profileOp.active)
      || (meta.softOp && meta.softOp.active)
      || (s.soft && s.soft.active)
    );
    const worldActionDisabled = opBusy ? 'disabled' : '';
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
                : `<button type="button" class="btn btn-gold" data-action="switch-world" data-world-id="${escapeHtml(world.id)}" ${worldActionDisabled}>${icon('rotate')} Activar mundo</button>
                   <button type="button" class="btn btn-ghost world-delete-btn" data-action="delete-world" data-world-id="${escapeHtml(world.id)}" ${worldActionDisabled} title="Borrar mundo" aria-label="Borrar mundo ${escapeHtml(world.name)}">${icon('trash')}</button>`}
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
            <button type="button" class="btn btn-ghost" data-action="open-datapacks">${icon('hard-drive')} Datapacks</button>
            <button type="button" class="btn btn-ghost" data-action="open-resourcepack">${icon('image')} Resource pack</button>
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
          const route = resolvePortRoute(s, tunnel.localPort, tunnel);
          let routingHtml = '';
          if (route.kind === 'orphan') {
            routingHtml = `
              <div class="playit-route is-orphan">
                ${icon('alert')}
                <span>${escapeHtml(route.label)}: ningún servidor escucha en ese puerto. Crea una instancia secundaria en el puerto <strong>${escapeHtml(String(tunnel.localPort))}</strong>.</span>
                <button type="button" class="btn btn-ghost btn-sm" data-action="open-create-instance" data-port="${escapeHtml(String(tunnel.localPort))}">${icon('plus')} Crear instancia</button>
              </div>`;
          } else if (route.kind === 'panel') {
            const scheme = String(tunnel.tunnelType || '').toLowerCase() === 'https' ? 'https' : 'http';
            const panelHref = domain ? `${scheme}://${domain}` : '';
            routingHtml = `
              <div class="playit-route is-green">
                ${icon('lock')}
                <span>Enrutado a: <strong>${escapeHtml(route.label)}</strong> · protegido por inicio de sesión</span>
                ${panelHref ? `<a class="btn btn-ghost btn-sm" href="${escapeHtml(panelHref)}" target="_blank" rel="noopener">${icon('globe')} Abrir</a>` : ''}
              </div>`;
          } else if (route.kind === 'primary' || route.kind === 'secondary') {
            routingHtml = `
              <div class="playit-route is-${escapeHtml(route.tone)}">
                ${icon(route.kind === 'primary' ? 'shield' : 'server')}
                <span>Enrutado a: <strong>${escapeHtml(route.label)}</strong></span>
              </div>`;
          } else {
            routingHtml = `<div class="playit-route">${icon('globe')} <span>${escapeHtml(route.label)}</span></div>`;
          }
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
                ${routingHtml}
              </div>
              <div class="playit-tunnel-actions">
                ${domain && active ? `<button type="button" class="btn btn-ghost btn-sm" data-action="copy-text" data-copy="${escapeHtml(domain)}">${icon('copy')} Copiar dirección</button>` : ''}
              </div>
            </div>`;
        }).join('')
      : emptyState('wifi', 'Sin túneles visibles', 'Comprueba que el agente playit-agent esté en marcha y que tu cuenta tenga un túnel configurado.');

    const panel = s.panel || {};
    const panelPort = Number(panel.publicPort || 18099);
    const panelTarget = String(panel.publicTarget || `127.0.0.1:${panelPort}`);
    const publicTunnel = panel.publicTunnel || null;
    const publicUrl = String(panel.publicUrl || '').trim();
    const tunnelName = publicTunnel ? escapeHtml(publicTunnel.name || 'Playit') : '';
    const panelMarkup = publicTunnel
      ? `
        <section class="card panel-access-card${publicTunnel.active ? ' is-ready' : ' is-off'}">
          <div class="panel-access-head">
            <div class="instance-icon${publicTunnel.active ? ' is-primary' : ''}">${icon('lock')}</div>
            <div class="panel-access-title">
              <h3 class="section-title">${icon('globe')} Panel de Bloque Central en playit.gg</h3>
              <p class="section-sub">${publicTunnel.active ? 'Túnel público detectado y enrutado directamente al panel.' : 'Hay un túnel apuntando al panel, pero está deshabilitado en playit.gg.'}</p>
            </div>
            <span class="mini-pill tone-${publicTunnel.active ? 'green' : 'red'}">${icon(publicTunnel.active ? 'check' : 'alert')} ${publicTunnel.active ? 'Enrutado al panel' : 'Deshabilitado'}</span>
          </div>
          <div class="panel-access-ready">
            <div class="panel-access-url">
              ${publicUrl
                ? `<code>${escapeHtml(publicUrl)}</code>
                   <button type="button" class="icon-btn subtle" data-action="copy-text" data-copy="${escapeHtml(publicUrl)}" title="Copiar dirección" aria-label="Copiar dirección del panel">${icon('copy')}</button>`
                : '<span class="playit-no-domain">Túnel detectado; esperando dominio público…</span>'}
            </div>
            ${publicUrl && publicTunnel.active ? `<a class="btn btn-primary btn-sm" href="${escapeHtml(publicUrl)}" target="_blank" rel="noopener">${icon('log-in')} Abrir panel público</a>` : ''}
          </div>
          <div class="instance-tunnel">${icon('wifi')} <span>Túnel <code>${tunnelName}</code> → <code>${escapeHtml(panelTarget)}</code>. El acceso está protegido por el inicio de sesión del panel; usa una contraseña fuerte en <code>panel_password</code>.</span></div>
        </section>`
      : `
        <section class="card panel-access-card">
          <div class="panel-access-head">
            <div class="instance-icon">${icon('globe')}</div>
            <div class="panel-access-title">
              <h3 class="section-title">${icon('lock')} Panel de Bloque Central en playit.gg</h3>
              <p class="section-sub">Con playit Premium puedes crear un túnel <strong>Website (HTTPS)</strong> para abrir el panel desde fuera de casa.</p>
            </div>
          </div>
          <ol class="panel-access-steps">
            <li>En playit.gg crea un túnel nuevo de tipo <strong>Website (HTTPS)</strong> (HTTPs).</li>
            <li>Elige tu agente <code>${escapeHtml(p.container || 'playit-agent')}</code> y el dominio que quieras.</li>
            <li>En <strong>Origin Config</strong> pon Local IP <code>127.0.0.1</code>, Http Port <code>${escapeHtml(String(panelPort))}</code> y TLS Termination <code>letsencrypt</code>.</li>
            <li>Pulsa <strong>Create Tunnel</strong>. En menos de 15 s aparecerá aquí como <strong>Enrutado al panel</strong>.</li>
          </ol>
          <div class="panel-access-target">
            <span>Destino local para el túnel:</span>
            <code>${escapeHtml(panelTarget)}</code>
            <button type="button" class="icon-btn subtle" data-action="copy-text" data-copy="${escapeHtml(panelTarget)}" title="Copiar destino" aria-label="Copiar destino del túnel">${icon('copy')}</button>
          </div>
          <p class="worlds-footnote">${icon('shield')} <span>El add-on publica el panel en el puerto del host <code>${escapeHtml(String(panelPort))}</code> para que el agente de playit.gg pueda alcanzarlo. El acceso sigue protegido por el inicio de sesión del panel; usa una contraseña fuerte en <code>panel_password</code>.</span></p>
        </section>`;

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

      ${panelMarkup}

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
        <span>El agente se consulta cada 15 s. Cada túnel se enruta según su <code>local_port</code>: <code>25565</code> va a la instancia principal, <code>25566</code>, <code>25567</code>… a las instancias secundarias y <code>${escapeHtml(String(panelPort))}</code> al panel de Bloque Central. Para cambiar el puerto destino de un túnel, edítalo en el panel de playit.gg: la API pública no permite cambiar <code>local_port</code> desde aquí. La clave del agente se lee localmente del contenedor y nunca se envía al navegador. La API key de cuenta es opcional (<code>playit_api_key</code>; requiere playit Premium). Reiniciar el agente corta el túnel unos segundos, pero no detiene Minecraft.</span>
      </p>`;
  }

  /* ------------------------------------------------------------------------
     Multiinstancia + watchdog de RAM
     ------------------------------------------------------------------------ */
  function normalizeInstances(s) {
    const inst = (s && s.instances) || {};
    const items = Array.isArray(inst.items) ? inst.items : [];
    const primary = inst.primary || {
      id: 'primary',
      role: 'primary',
      name: 'mc-server',
      port: 25565,
      worldId: 'principal',
      worldName: '—',
      memoryGb: null,
      memoryDetectedGb: null,
      protected: true,
      engine: 'Paper',
      engineType: 'PAPER',
    };
    const settings = inst.settings || {
      primaryMemoryGb: primary.memoryGb ?? null,
      primaryMemoryDetectedGb: primary.memoryDetectedGb ?? null,
      primaryMemoryEditable: true,
      primaryBudgetOnly: true,
    };
    return { primary, items, settings };
  }

  function formatGb(value, digits = 1) {
    if (value === null || value === undefined || value === '') return '—';
    const n = Number(value);
    return Number.isFinite(n) ? `${n.toFixed(digits)} GB` : '—';
  }

  function boldRiskMessage(message) {
    return escapeHtml(String(message || '')).replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>');
  }

  function getInactiveWorlds(s) {
    const worlds = (s && s.worlds && Array.isArray(s.worlds.items)) ? s.worlds.items : [];
    const inst = normalizeInstances(s);
    const assigned = new Set(inst.items.map((item) => item.worldId));
    return worlds.filter((w) => w.id !== s.worlds.activeId && !assigned.has(w.id));
  }

  function instanceStateMeta(item) {
    if (item.running) return { label: 'En línea', tone: 'green', icon: 'zap' };
    if (item.pausedByWatchdog || item.state === 'paused_ram') return { label: 'Pausada por RAM', tone: 'red', icon: 'alert' };
    if (item.oomKilled) return { label: 'OOM killer', tone: 'red', icon: 'alert' };
    if (item.state === 'starting') return { label: 'Iniciando…', tone: 'amber', icon: 'clock' };
    return { label: 'Detenida', tone: 'neutral', icon: 'clock' };
  }

  function findTunnelByPort(s, port) {
    const tunnels = (s && s.playit && Array.isArray(s.playit.tunnels)) ? s.playit.tunnels : [];
    const target = Number(port);
    if (!Number.isFinite(target)) return null;
    return tunnels.find((t) => Number(t.localPort) === target) || null;
  }

  function resolvePortRoute(s, port, tunnel = null) {
    const inst = normalizeInstances(s);
    const panel = (s && s.panel) || {};
    const p = Number(port);
    if (!Number.isFinite(p)) return { kind: 'none', label: 'Túnel sin puerto local', tone: 'neutral' };
    const panelPort = Number(panel.publicPort || 18099);
    if (Number.isFinite(panelPort) && p === panelPort) {
      return { kind: 'panel', label: 'Panel de Bloque Central (este panel)', tone: 'green' };
    }
    if (Number(inst.primary.port) === p) {
      return {
        kind: 'primary',
        label: `Instancia principal «${inst.primary.name || 'mc-server'}» · ${inst.primary.worldName || 'mundo activo'}`,
        tone: 'green',
      };
    }
    const item = inst.items.find((i) => Number(i.port) === p);
    if (item) {
      const meta = instanceStateMeta(item);
      return { kind: 'secondary', item, label: `Instancia «${item.name}» · mundo «${item.worldName || item.worldId}»`, tone: meta.tone };
    }
    const tunnelType = String((tunnel && tunnel.tunnelType) || '').toLowerCase();
    if (tunnelType === 'https' || tunnelType === 'http') {
      return { kind: 'web', label: `Sitio web en el puerto local ${p}`, tone: 'neutral' };
    }
    return { kind: 'orphan', label: `Puerto ${p} sin instancia`, tone: 'amber' };
  }

  function renderRamBanner(s) {
    const wd = (s && s.watchdog) || {};
    const ram = (s && s.ram) || {};
    if (wd.alert && wd.alert.active) {
      const paused = wd.alert.level === 'paused';
      const tone = wd.alert.level === 'paused' || wd.alert.level === 'critical' ? 'red' : 'amber';
      return `
        <div class="ram-banner tone-${tone}" role="alert">
          <span class="ram-banner-ico">${icon(paused ? 'clock' : 'alert')}</span>
          <div class="ram-banner-text">
            <strong>${escapeHtml(wd.alert.title || 'Aviso de RAM')}</strong>
            <span>${boldRiskMessage(wd.alert.message || '')}</span>
          </div>
          <div class="ram-banner-actions">
            <button type="button" class="btn btn-ghost btn-sm" data-action="nav" data-view="instances">${icon('server')} Ver instancias</button>
            <button type="button" class="icon-btn subtle" data-action="dismiss-watchdog" title="Ocultar aviso" aria-label="Ocultar aviso">${icon('x')}</button>
          </div>
        </div>`;
    }
    if (ram.ok && (ram.level === 'warning' || ram.level === 'critical')) {
      const critical = ram.level === 'critical';
      return `
        <div class="ram-banner tone-${critical ? 'red' : 'amber'}" role="status">
          <span class="ram-banner-ico">${icon('alert')}</span>
          <div class="ram-banner-text">
            <strong>RAM ${critical ? 'crítica' : 'baja'}</strong>
            <span>Quedan ${formatGb(ram.availableGb)} disponibles de ${formatGb(ram.totalGb)}; umbral ${critical ? 'crítico' : 'de aviso'} ${formatGb(critical ? ram.criticalThresholdGb : ram.warningThresholdGb)}. ${wd.enabled === false ? 'El watchdog está desactivado.' : 'Si sigue bajando, el watchdog pausará la instancia secundaria más reciente.'}</span>
          </div>
          <div class="ram-banner-actions">
            <button type="button" class="btn btn-ghost btn-sm" data-action="nav" data-view="instances">${icon('server')} Ver instancias</button>
          </div>
        </div>`;
    }
    return '';
  }

  function renderSwapBanner(s) {
    const sw = s && s.swap;
    if (!sw || !sw.alert || !sw.alert.active) return '';
    const alert = sw.alert;
    const fileActive = Boolean(sw.file && sw.file.active);
    return `
      <div class="ram-banner tone-red swap-alert-banner" role="alert">
        <span class="ram-banner-ico">${icon('hard-drive')}</span>
        <div class="ram-banner-text">
          <strong>${escapeHtml(alert.title || 'Swap en uso')}</strong>
          <span>${escapeHtml(alert.message || 'El sistema está usando memoria swap; el rendimiento puede bajar.')}</span>
        </div>
        <div class="ram-banner-actions">
          <button type="button" class="btn btn-ghost btn-sm" data-action="nav" data-view="instances">${icon('server')} Ver instancias</button>
          ${fileActive ? `<button type="button" class="btn btn-ghost btn-sm" data-action="swap-deactivate">${icon('power')} Desactivar swap</button>` : ''}
        </div>
      </div>`;
  }

  function renderVacationBanner(s) {
    const cfg = (s && s.extras && s.extras.integrations) || {};
    if (!cfg.vacationMode) return '';
    const message = escapeHtml(cfg.vacationMessage || 'El servidor está de vacaciones. Volvemos pronto.');
    const since = cfg.vacationSince ? escapeHtml(formatLogTime(cfg.vacationSince) || '') : '';
    return `
      <div class="soft-banner" role="status">
        <span class="soft-banner-ico">${icon('moon')}</span>
        <div class="ram-banner-text">
          <strong>Modo vacaciones activo</strong>
          <span>${message}${since ? ` <small>(desde ${since})</small>` : ''} El servidor principal está detenido; puedes programar una tarea <strong>Encender servidor principal</strong> o salir del modo vacaciones.</span>
        </div>
        <div class="ram-banner-actions">
          <button type="button" class="btn btn-ghost btn-sm" data-action="vacation-disable">${icon('x')} Salir del modo vacaciones</button>
          <button type="button" class="btn btn-primary btn-sm" data-action="vacation-exit-start">${icon('zap')} Salir e iniciar servidor</button>
        </div>
      </div>`;
  }

  function renderSoftBanner(s) {
    const soft = (s && s.soft) || {};
    if (!soft.active) return '';
    const destName = escapeHtml(soft.destinationName || 'el mundo alternativo');
    const host = escapeHtml(soft.destinationHost || '—');
    const port = escapeHtml(String(soft.destinationTransferPort || '—'));
    const health = s && s.healthCheck ? s.healthCheck : null;
    const healthFailed = Boolean(health && health.ok === false);
    const healthNote = healthFailed
      ? `<span class="soft-health-error">${icon('alert')} <span>El último reinicio seguro no devolvió a los jugadores: ${escapeHtml((health.errors || []).slice(0, 3).join(' · ') || 'revisa el Registro del add-on')}</span></span>`
      : '';
    const gatewayAlert = soft.gatewayAlert && soft.gatewayAlert.active ? soft.gatewayAlert : null;
    const gatewayNote = gatewayAlert
      ? `<span class="soft-health-error">${icon('alert')} <span><strong>${escapeHtml(gatewayAlert.title || 'Pasarela de mantenimiento caída')}:</strong> ${escapeHtml(gatewayAlert.message || 'La dirección original de playit.gg no responde.')}</span></span>`
      : '';
    return `
      <div class="soft-banner" role="status">
        <span class="soft-banner-ico">${icon('power')}</span>
        <div class="ram-banner-text">
          <strong>Servidor principal apagado suavemente</strong>
          <span>La dirección original muestra el <strong>mensaje de mantenimiento</strong> y redirige al mundo de espera. Los jugadores están en <strong>«${destName}»</strong> (<code>${host}:${port}</code>). Pulsa <strong>Devolver a todos</strong> para reactivar el mundo original y traerlos de vuelta.</span>
          ${healthNote}
          ${gatewayNote}
        </div>
        <div class="ram-banner-actions">
          ${gatewayAlert ? `<button type="button" class="btn btn-warn btn-sm" data-action="repair-gateway">${icon('rotate')} Reactivar pasarela</button>` : ''}
          <button type="button" class="btn btn-ghost btn-sm" data-action="open-bossbar-announce">${icon('bar-chart')} Barra de jefe</button>
          <button type="button" class="btn btn-ghost btn-sm" data-action="edit-maintenance">${icon('monitor')} Mantenimiento</button>
          <button type="button" class="btn btn-primary btn-sm" data-action="soft-return">${icon('rotate')} Devolver a todos</button>
        </div>
      </div>`;
  }

  function renderInstances(s) {
    const inst = normalizeInstances(s);
    const primary = inst.primary;
    const items = inst.items;
    const ram = s.ram || {};
    const wd = s.watchdog || {};
    const soft = (s && s.soft) || {};
    const softActive = Boolean(soft.active);
    const inactiveWorlds = getInactiveWorlds(s);
    const ramOk = Boolean(ram.ok);
    const totalKnown = ram.totalKnown !== undefined ? Boolean(ram.totalKnown) : (ram.totalGb !== null && ram.totalGb !== undefined);
    const availableKnown = ram.availableKnown !== undefined ? Boolean(ram.availableKnown) : ramOk;
    const total = totalKnown && ram.totalGb !== null && ram.totalGb !== undefined ? Number(ram.totalGb) : null;
    const available = availableKnown && ram.availableGb !== null && ram.availableGb !== undefined ? Number(ram.availableGb) : null;
    const used = availableKnown && ram.usedGb !== null && ram.usedGb !== undefined ? Number(ram.usedGb) : null;
    const usable = availableKnown && ram.usableForMcGb !== null && ram.usableForMcGb !== undefined ? Math.max(0, Number(ram.usableForMcGb)) : null;
    const usedPct = total && used !== null ? clampNumber(Math.round((used / total) * 100), 0, 100) : 0;
    const usablePct = total && usable !== null ? clampNumber(Math.round((usable / total) * 100), 0, 100) : 0;
    const swapText = Number(ram.swapTotalGb) > 0
      ? `${formatGb(Math.max(0, Number(ram.swapTotalGb) - Number(ram.swapFreeGb || 0)))} / ${formatGb(ram.swapTotalGb)} (${Number(ram.swapUsedPct || 0).toFixed(1)}%)`
      : (availableKnown ? 'Sin swap' : '—');
    const levelMeta = !ramOk
      ? { label: totalKnown ? 'Solo total detectado' : 'Sin datos de RAM', tone: totalKnown ? 'amber' : 'neutral', icon: 'info' }
      : ram.level === 'critical'
        ? { label: 'RAM crítica', tone: 'red', icon: 'alert' }
        : ram.level === 'warning'
          ? { label: 'RAM baja', tone: 'amber', icon: 'alert' }
          : { label: 'RAM estable', tone: 'green', icon: 'shield' };
    const ramSourceLabel = ram.source === 'procfs+docker'
      ? '/proc/meminfo + Docker /info'
      : ram.source === 'procfs'
        ? '/proc/meminfo'
        : ram.source === 'docker'
          ? 'Docker /info (solo total)'
          : 'sin fuente disponible';
    const swap = s.swap || {};
    const swapFile = swap.file || {};
    const swapTotal = Number(swap.totalGb) || 0;
    const swapUsed = Number(swap.usedGb) || 0;
    const swapFree = Number(swap.freeGb) || 0;
    const swapUsedPct = Number(swap.usedPct) || 0;
    const swapAlert = Boolean(swap.alert && swap.alert.active);
    const swapLimits = swap.limits || {};
    const swapMinGb = Number(swapLimits.minGb) || 0.5;
    const swapMaxGb = Number(swapLimits.maxGb) || 16;
    const swapStatus = swapAlert
      ? { label: 'En uso · rendimiento', tone: 'red', icon: 'alert' }
      : swapFile.active
        ? { label: 'Activa sin uso', tone: 'green', icon: 'shield' }
        : swapFile.exists
          ? { label: 'Inactiva', tone: 'neutral', icon: 'clock' }
          : swapTotal > 0
            ? { label: 'Swap del sistema', tone: 'blue', icon: 'info' }
            : { label: 'Sin swap', tone: 'neutral', icon: 'info' };

    const runningCount = items.filter((i) => i.running).length;
    const pausedCount = items.filter((i) => i.pausedByWatchdog || i.state === 'paused_ram').length;
    const primaryState = STATE_META[s.server.state] || STATE_META.offline;
    const lastAction = wd.lastAction;
    const lastActionText = lastAction
      ? `Última pausa automática: «${escapeHtml(lastAction.instanceName || lastAction.instanceId || '—')}» (mundo «${escapeHtml(lastAction.worldName || '—')}», puerto ${escapeHtml(String(lastAction.port ?? '—'))}) el ${escapeHtml(formatLogTime(lastAction.at))}; había ${formatGb(lastAction.availableBeforeGb)} disponibles (umbral ${formatGb(lastAction.criticalThresholdGb)}).`
      : 'Todavía no ha hecho falta pausar ninguna instancia secundaria.';

    const secondaryCards = items.map((item) => {
      const meta = instanceStateMeta(item);
      const paused = Boolean(item.pausedByWatchdog) || item.state === 'paused_ram';
      const running = Boolean(item.running);
      const tunnel = findTunnelByPort(s, item.port);
      const usage = item.memUsageGb;
      const usageText = running && usage !== null && usage !== undefined ? `· uso ${Number(usage).toFixed(1)} GB` : '';
      const safeId = escapeHtml(String(item.id));
      return `
        <article class="card instance-card${running ? ' is-running' : ''}${paused ? ' is-paused' : ''}">
          <div class="instance-head">
            <div class="instance-icon">${icon('server')}</div>
            <div class="instance-head-text">
              <h3 class="world-name">${escapeHtml(item.name || item.worldName || item.id)}</h3>
              <p class="world-meta">${icon('globe')} Mundo: ${escapeHtml(item.worldName || item.worldId)}</p>
            </div>
            <span class="mini-pill tone-${meta.tone}">${icon(meta.icon)} ${meta.label}</span>
          </div>
          <div class="instance-facts">
            <span class="chip">${icon('wifi')} Puerto ${escapeHtml(String(item.port))}</span>
            <span class="chip">${icon('layers')} ${escapeHtml(item.engine || primary.engine || 'Minecraft')}</span>
            <span class="chip">${icon('hard-drive')} RAM ${formatGb(item.memoryGb)} <span class="chip-live" data-live="instance-mem" data-instance-id="${safeId}">${usageText}</span></span>
            ${item.protected ? `<span class="chip">${icon('shield')} Protegida</span>` : ''}
          </div>
          ${paused ? `
            <div class="instance-paused-note">
              ${icon('alert')}
              <div>
                <strong>Pausada por exceso de RAM.</strong>
                <span>El watchdog la detuvo${item.pausedAt ? ` el ${escapeHtml(formatLogTime(item.pausedAt))}` : ''} para proteger HA y al servidor principal. El mundo sigue asignado; libera RAM o reduce la RAM asignada y pulsa Reanudar.</span>
              </div>
            </div>` : ''}
          ${!running && item.oomKilled ? `
            <div class="instance-paused-note">
              ${icon('alert')}
              <div>
                <strong>Detenida por el OOM killer de Docker.</strong>
                <span>El contenedor superó su límite de memoria (${formatGb(item.containerLimitGb)}). Revisa la RAM asignada antes de volver a iniciarla.</span>
              </div>
            </div>` : ''}
          <div class="instance-tunnel">
            ${tunnel
              ? `${icon('wifi')} <span>Túnel <code>${escapeHtml(tunnel.name || tunnel.domain || 'playit')}</code>${tunnel.domain ? ` → <code>${escapeHtml(tunnel.domain)}</code>` : ''} (puerto local ${escapeHtml(String(item.port))})</span>`
              : `${icon('info')} <span>Ningún túnel de playit apunta al puerto ${escapeHtml(String(item.port))} todavía. Configúralo en playit.gg.</span>`}
          </div>
          <div class="instance-actions">
            ${running
              ? `<button type="button" class="btn btn-ghost btn-sm" data-action="instance-stop" data-instance-id="${safeId}">${icon('clock')} Detener</button>`
              : `<button type="button" class="btn btn-primary btn-sm" data-action="instance-start" data-instance-id="${safeId}">${icon(paused ? 'rotate' : 'zap')} ${paused ? 'Reanudar' : 'Iniciar'}</button>`}
            <button type="button" class="btn btn-ghost btn-sm" data-action="instance-edit-memory" data-instance-id="${safeId}" ${running ? 'disabled title="Detén la instancia para cambiar su RAM"' : ''}>${icon('sliders')} Editar RAM</button>
            <button type="button" class="btn btn-ghost btn-sm" data-action="instance-sync" data-instance-id="${safeId}" ${running ? 'disabled title="Detén la instancia para sincronizar mods y configuración"' : ''}>${icon('rotate')} Sincronizar mods</button>
            <button type="button" class="btn btn-ghost btn-sm" data-action="instance-toggle-protect" data-instance-id="${safeId}" data-protected="${item.protected ? 'false' : 'true'}">${icon('shield')} ${item.protected ? 'Desproteger' : 'Proteger'}</button>
            <button type="button" class="btn btn-ghost btn-sm instance-delete-btn" data-action="instance-delete" data-instance-id="${safeId}">${icon('trash')} Eliminar</button>
          </div>
        </article>`;
    }).join('');

    const secondaryMarkup = items.length
      ? secondaryCards
      : `<div class="card instance-empty">${emptyState('server', 'Sin instancias secundarias', 'Crea una instancia para tener otro mundo en línea a la vez, con su propio puerto, contenedor y RAM.')}</div>`;

    const createTile = `
      <button type="button" class="card world-create-tile instance-create-tile" data-action="open-create-instance" ${inactiveWorlds.length ? '' : 'disabled'}>
        <span class="world-create-icon">${icon('plus')}</span>
        <strong>Nueva instancia secundaria</strong>
        <small>${inactiveWorlds.length
          ? `Elige uno de los ${inactiveWorlds.length} ${inactiveWorlds.length === 1 ? 'mundo guardado' : 'mundos guardados'} y asígnale puerto y RAM.`
          : 'No hay mundos guardados inactivos. Crea uno en Mundos o elimina una instancia para liberar su mundo.'}</small>
      </button>`;

    const alertMarkup = (wd.alert && wd.alert.active) ? `
      <section class="card ram-alert-card tone-${wd.alert.level === 'paused' || wd.alert.level === 'critical' ? 'red' : 'amber'}">
        <div class="ram-alert-main">
          <span class="ram-banner-ico">${icon(wd.alert.level === 'paused' ? 'clock' : 'alert')}</span>
          <div class="ram-banner-text">
            <strong>${escapeHtml(wd.alert.title || 'Aviso de RAM')}</strong>
            <span>${boldRiskMessage(wd.alert.message || '')}</span>
          </div>
        </div>
        <button type="button" class="btn btn-ghost btn-sm" data-action="dismiss-watchdog">${icon('x')} Ocultar aviso</button>
      </section>` : '';

    return `
      <section class="card worlds-banner">
        <div class="worlds-banner-text">
          <div class="hero-eyebrow"><span class="pulse-dot"></span><span>Multiinstancia</span></div>
          <h2>Varios mundos en línea a la vez</h2>
          <p class="hero-sub">Cada instancia secundaria es un contenedor independiente con su propio mundo, puerto y RAM. Playit enruta cada túnel al puerto local que le configures en playit.gg; el watchdog protege HA y al servidor principal si falta memoria.</p>
          <div class="worlds-banner-actions">
            <button type="button" class="btn btn-primary" data-action="open-create-instance" ${inactiveWorlds.length ? '' : 'disabled'}>${icon('plus')} Nueva instancia</button>
            <span class="chip">${icon('server')} ${items.length} ${items.length === 1 ? 'secundaria' : 'secundarias'} · ${runningCount} en línea</span>
            <span class="chip${pausedCount ? ' danger' : ''}">${icon('alert')} ${pausedCount} pausadas por RAM</span>
          </div>
        </div>
      </section>

      ${alertMarkup}

      <section class="card ram-card">
        <div class="card-head">
          <div>
            <h3 class="section-title">${icon('activity')} Watchdog de RAM</h3>
            <p class="section-sub">RAM real del host detectada con <code>${escapeHtml(ramSourceLabel)}</code>${ram.ncpu ? ` · ${escapeHtml(String(ram.ncpu))} núcleos` : ''}. Nunca se asume un valor. El servidor principal siempre está protegido: el watchdog solo pausa instancias secundarias.</p>
          </div>
          <span class="mini-pill tone-${levelMeta.tone}">${icon(levelMeta.icon)} ${levelMeta.label}</span>
        </div>
        ${!ramOk ? `
          <div class="playit-warning ram-read-warning">${icon('alert')}<span>${escapeHtml(ram.error || 'No se pudo detectar la RAM del host.')}</span></div>` : ''}
        <div class="ram-metrics">
          <div class="ram-metric"><span>RAM total del host</span><strong data-live="ram-total">${formatGb(total)}</strong></div>
          <div class="ram-metric"><span>Disponible</span><strong data-live="ram-available">${formatGb(available)}</strong></div>
          <div class="ram-metric"><span>En uso</span><strong data-live="ram-used">${formatGb(used)}</strong></div>
          <div class="ram-metric"><span>Swap</span><strong data-live="ram-swap">${escapeHtml(swapText)}</strong></div>
          <div class="ram-metric is-highlight"><span>Utilizable para MC</span><strong data-live="ram-usable">${formatGb(usable)}</strong><small>disponible − reserva HA (${formatGb(ram.reserveHaGb)})</small></div>
          <div class="ram-metric"><span>Umbral crítico</span><strong>${formatGb(ram.criticalThresholdGb)}</strong><small>pausa tras ${wd.criticalNeeded || 3} muestras seguidas</small></div>
        </div>
        <div class="ram-bars">
          <div class="ram-bar-row"><span>Memoria en uso del host</span><span data-live="ram-used-pct">${total && used !== null ? `${usedPct}%` : '—'}</span></div>
          <div class="bar ram-bar"><span data-live="ram-used-bar" style="width:${usedPct}%"></span></div>
          <div class="ram-bar-row"><span>Disponible para Minecraft tras reserva de HA</span><span data-live="ram-usable-pct">${total && usable !== null ? `${usablePct}%` : '—'}</span></div>
          <div class="bar ram-bar is-usable"><span data-live="ram-usable-bar" style="width:${usablePct}%"></span></div>
        </div>
        <div class="ram-watchdog-line">
          <span class="mini-pill tone-${wd.enabled === false ? 'neutral' : 'green'}">${icon(wd.enabled === false ? 'clock' : 'shield')} Watchdog ${wd.enabled === false ? 'desactivado' : 'activo'}</span>
          <span class="chip">${icon('hard-drive')} Reserva HA: <strong>${formatGb(wd.reserveHaGb ?? ram.reserveHaGb)}</strong></span>
          <span class="chip">${icon('alert')} Aviso por debajo de <strong>${formatGb(wd.warningThresholdGb ?? ram.warningThresholdGb)}</strong></span>
          ${ram.dockerTotalGb !== undefined && ram.dockerTotalGb !== null ? `<span class="chip">${icon('server')} Docker: ${formatGb(ram.dockerTotalGb)}</span>` : ''}
          <span class="chip">${icon('clock')} Pausa la secundaria más reciente no protegida</span>
        </div>
        <p class="worlds-footnote ram-footnote">${icon('info')}<span>${lastActionText} Los umbrales se pueden ajustar en la configuración del add-on (<code>watchdog_enabled</code>, <code>ha_reserve_gb</code>, <code>watchdog_critical_gb</code>).</span></p>
      </section>

      <section class="card ram-card swap-card">
        <div class="card-head">
          <div>
            <h3 class="section-title">${icon('hard-drive')} Memoria swap</h3>
            <p class="section-sub">Amplía la memoria usando disco. Si el sistema la usa, el rendimiento baja: el panel te avisará al instante con un aviso y una notificación en Home Assistant.</p>
          </div>
          <span class="mini-pill tone-${swapStatus.tone}">${icon(swapStatus.icon)} ${swapStatus.label}</span>
        </div>
        ${swapAlert && swap.alert ? `<div class="playit-warning ram-read-warning swap-inuse-warning">${icon('alert')}<span>${escapeHtml(swap.alert.message || '')}</span></div>` : ''}
        <div class="ram-metrics">
          <div class="ram-metric"><span>Swap total del sistema</span><strong data-live="swap-total">${formatGb(swapTotal)}</strong></div>
          <div class="ram-metric${swapAlert ? ' is-danger' : ''}"><span>En uso</span><strong data-live="swap-used">${formatGb(swapUsed)}</strong></div>
          <div class="ram-metric"><span>Libre</span><strong data-live="swap-free">${formatGb(swapFree)}</strong></div>
          <div class="ram-metric"><span>Porcentaje usado</span><strong data-live="swap-pct">${swapTotal > 0 ? `${swapUsedPct.toFixed(1)} %` : '—'}</strong></div>
          <div class="ram-metric"><span>Archivo del panel</span><strong>${swapFile.exists ? formatGb(swapFile.sizeGb) : 'Sin crear'}</strong><small>${escapeHtml(swap.path || 'bloque-central/swap/swapfile')}</small></div>
          <div class="ram-metric"><span>Estado del archivo</span><strong>${swapFile.active ? 'Activa' : (swapFile.exists ? 'Inactiva' : 'Sin archivo')}</strong><small>${swapFile.exists ? 'Se reactiva al iniciar el add-on si está activada' : 'Se guarda en el disco de datos'}</small></div>
          <div class="ram-metric${swap.diskLow ? ' is-danger' : ''}"><span>Disco libre</span><strong>${formatGb(swap.diskFreeGb)}</strong><small>${swap.diskTotalGb ? `de ${formatGb(swap.diskTotalGb)} en total` : 'espacio en el disco de datos'}${swap.diskLow ? ' · poco espacio' : ''}</small></div>
        </div>
        <p class="form-hint">Crear la swap usa un contenedor auxiliar privilegiado temporal para ejecutar <code>swapon</code> en el host. El archivo ocupa disco (mejor SSD que HDD) y puede desgastarlo; si se empieza a usar, el panel muestra un aviso rojo y envía una notificación persistente a Home Assistant.</p>
        ${!swapFile.exists ? `
          <form class="swap-form-row" data-form="swap-create-form" autocomplete="off">
            <div class="swap-size-field">
              <label class="form-label" for="swap-size-input">Tamaño de la swap (GB)</label>
              <input class="input" id="swap-size-input" type="number" min="${swapMinGb}" max="${swapMaxGb}" step="0.5" value="2" />
            </div>
            <button type="submit" class="btn btn-primary">${icon('plus')} Crear y activar swap</button>
            <span class="form-hint">Entre ${swapMinGb} y ${swapMaxGb} GB · se reserva 1 GB libre en disco</span>
          </form>` : `
          <div class="swap-actions">
            ${swapFile.active
              ? `<button type="button" class="btn btn-ghost" data-action="swap-deactivate">${icon('power')} Desactivar swap</button>`
              : `<button type="button" class="btn btn-primary" data-action="swap-activate">${icon('zap')} Activar swap</button>`}
            <button type="button" class="btn btn-ghost swap-delete-btn" data-action="swap-delete">${icon('trash')} Eliminar archivo de swap</button>
          </div>`}
      </section>

      <div class="section-heading">
        <div>
          <h3 class="section-title">${icon('server')} Servidores</h3>
          <p class="section-sub">La instancia principal y las secundarias comparten el motor del servidor principal (${escapeHtml(primary.engine || 'Minecraft')}).</p>
        </div>
      </div>

      <div class="instances-grid">
        <article class="card instance-card is-primary">
          <div class="instance-head">
            <div class="instance-icon is-primary">${icon('server')}</div>
            <div class="instance-head-text">
              <h3 class="world-name">${escapeHtml(primary.name || 'mc-server')}</h3>
              <p class="world-meta">${icon('shield')} Instancia principal · siempre protegida</p>
            </div>
            <span class="mini-pill tone-${softActive && s.server.state !== 'online' ? 'red' : s.server.state === 'online' ? 'green' : 'neutral'}">${icon(softActive && s.server.state !== 'online' ? 'power' : s.server.state === 'online' ? 'zap' : 'clock')} ${escapeHtml(softActive && s.server.state !== 'online' ? 'Apagado suave' : primaryState.label)}</span>
          </div>
          <div class="instance-facts">
            <span class="chip">${icon('wifi')} Puerto ${escapeHtml(String(primary.port ?? 25565))}</span>
            <span class="chip">${icon('globe')} Mundo: ${escapeHtml(primary.worldName || '—')}</span>
            <span class="chip">${icon('layers')} ${escapeHtml(primary.engine || 'Minecraft')}</span>
          </div>
          <p class="world-note">${icon('info')} <span>El watchdog nunca detiene ni modifica el servidor principal. Un túnel de playit que apunte al puerto ${escapeHtml(String(primary.port ?? 25565))} entra en el mundo activo del servidor principal.</span></p>
          <form class="primary-memory-form" data-form="primary-memory-form" autocomplete="off">
            <label class="form-label" for="primary-memory-input">RAM del servidor principal (GB)</label>
            <div class="input-group">
              <input class="input" id="primary-memory-input" data-draft type="number" min="0.5" max="64" step="0.5" value="${primary.memoryGb === null || primary.memoryGb === undefined ? '' : escapeHtml(String(primary.memoryGb))}" placeholder="${primary.memoryDetectedGb !== null && primary.memoryDetectedGb !== undefined ? escapeHtml(String(primary.memoryDetectedGb)) : 'Detectar automáticamente'}" />
              <button type="submit" class="btn btn-ghost btn-sm">${icon('save')} Guardar</button>
            </div>
            <p class="form-hint">${primary.memoryDetectedGb !== null && primary.memoryDetectedGb !== undefined
              ? `Detectado automáticamente en <code>mc-server</code>: <strong>${formatGb(primary.memoryDetectedGb)}</strong>. `
              : 'No se pudo detectar la RAM de <code>mc-server</code>; el panel no asume ningún valor. Puedes declararla aquí o revisar el contenedor. '}Presupuesto mostrado en el panel; los estimados de nuevas instancias usan la RAM disponible real del host (disponible − reserva HA). La RAM real del contenedor principal se ajusta con <code>MEMORY</code> en su configuración de Docker; el panel no lo recrea para no interrumpir el servidor.</p>
          </form>
          <div class="primary-soft-actions">
            ${softActive ? `
              <div class="instance-paused-note soft-note">
                ${icon('power')}
                <div>
                  <strong>Apagado suave activo.</strong>
                  <span>La dirección original muestra el mensaje de mantenimiento y redirige al mundo de espera. Los jugadores están en «${escapeHtml(soft.destinationName || 'el mundo alternativo')}» (${escapeHtml(String(soft.destinationHost || '—'))}:${escapeHtml(String(soft.destinationTransferPort || '—'))}). Pulsa «Devolver al mundo original» para arrancar el principal y traerlos de vuelta.</span>
                </div>
              </div>
              <div class="instance-actions">
                <button type="button" class="btn btn-ghost btn-sm" data-action="open-bossbar-announce">${icon('bar-chart')} Barra de jefe</button>
                <button type="button" class="btn btn-ghost btn-sm" data-action="edit-maintenance">${icon('monitor')} Mantenimiento</button>
                <button type="button" class="btn btn-primary btn-sm" data-action="soft-return">${icon('rotate')} Devolver al mundo original</button>
              </div>` : `
              <button type="button" class="btn btn-warn btn-sm primary-soft-btn" data-action="soft-shutdown" ${s.server.state === 'online' && items.length ? '' : 'disabled'} title="${items.length ? 'Apaga el servidor principal transfiriendo a los jugadores a otro mundo' : 'Crea primero una instancia secundaria (otro mundo)'}">${icon('power')} Apagado suave</button>
              <p class="form-hint">${items.length ? 'Transfiere a los jugadores a una instancia secundaria con barra de jefe y apaga el principal; después podrás devolverlos.' : 'Crea una instancia secundaria en esta misma pestaña para poder transferir jugadores a otro mundo.'}</p>`}
          </div>
        </article>
        ${secondaryMarkup}
        ${createTile}
      </div>

      <p class="worlds-footnote">
        ${icon('info')}
        <span>Cada instancia secundaria guarda sus datos en <code>/share/mc-instances/&lt;id&gt;/data</code>. Los túneles de playit.gg se enrutan por su <code>local_port</code>: para cambiar el destino de un túnel, edita su puerto local en el panel de playit.gg (la API pública no permite cambiarlo desde aquí). El watchdog guarda el mundo y detiene la instancia más reciente; nunca reanuda solo, pulsa <strong>Reanudar</strong> cuando liberes RAM.</span>
      </p>`;
  }

  function renderEstimateBox(info) {
    if (!info || !info.estimate || !info.risk) {
      return '<p class="form-hint">Calculando estimado de RAM…</p>';
    }
    const e = info.estimate;
    const r = info.risk;
    const hasUsable = r.usableGb !== null && r.usableGb !== undefined;
    return `
      <div class="estimate-box">
        <div class="estimate-summary">
          <div class="estimate-big">
            <span>RAM estimada</span>
            <strong>${formatGb(e.estimatedGb)}</strong>
            <small>rango ${e.rangeLowGb.toFixed(1)}–${e.rangeHighGb.toFixed(1)} GB</small>
          </div>
          <div class="estimate-detail">
            <span>${icon('layers')} ${escapeHtml(e.engineLabel)}: base ${e.baseGb.toFixed(1)} GB + ${escapeHtml(e.addonsLabel)} = ${e.addonsGb.toFixed(2)} GB</span>
            <span>${icon('globe')} Mundo (${Number(e.worldSizeGb || 0).toFixed(2)} GB en disco): +${e.worldExtraGb.toFixed(2)} GB</span>
            <span>${icon('activity')} Heap ${e.heapGb.toFixed(2)} GB + overhead JVM ${e.nativeOverheadGb.toFixed(2)} GB</span>
            <span>${icon('hard-drive')} RAM asignada ${e.assignedMemoryGb.toFixed(1)} GB → máximo reservado ${e.maxReservedGb.toFixed(2)} GB (límite Docker ${e.containerLimitGb.toFixed(2)} GB)</span>
          </div>
        </div>
        <div class="ram-risk-box risk-${escapeHtml(r.level)}" role="${r.level === 'risk' ? 'alert' : 'status'}">
          <strong>${icon(r.level === 'ok' ? 'check' : 'alert')} ${escapeHtml(r.title || '')}</strong>
          <p>${boldRiskMessage(r.message || '')}</p>
          ${hasUsable ? `<div class="risk-meta"><span>Disponible para MC: <strong>${formatGb(r.usableGb)}</strong></span><span>Margen: <strong>${formatGb(r.marginGb)}</strong></span><span>Reserva HA: <strong>${formatGb(r.reserveGb)}</strong></span></div>` : ''}
        </div>
      </div>`;
  }

  /* ------------------------------------------------------------------------
     Vista: Consola
     ------------------------------------------------------------------------ */
  function renderConsole(s) {
    const online = s.server.state === 'online';
    const filterText = String(ui.drafts['console-filter'] || '').trim().toLowerCase();
    const levelFilter = String(ui.drafts['console-level'] || 'all');
    const filtered = (s.logs || []).filter((log) => {
      if (levelFilter !== 'all' && String(log.level || '') !== levelFilter) return false;
      if (filterText && !String(log.text || '').toLowerCase().includes(filterText)) return false;
      return true;
    });
    const logs = filtered.length
      ? filtered.map(renderLogLine).join('')
      : `<div class="log-line"><span class="log-text">${(s.logs || []).length ? 'Ninguna línea coincide con el filtro.' : 'La consola está vacía.'}</span></div>`;

    const quickCommands = ['list', 'tps', 'save-all'];
    const isAdminConsole = !ui.authEnabled || ui.authRole === 'admin';

    return `
      <section class="card console-card">
        <div class="console-head">
          <div class="console-head-left">
            <span class="console-dots" aria-hidden="true"><span></span><span></span><span></span></span>
            <span class="console-title">${icon('terminal')} ${escapeHtml(s.server.name)} — consola en vivo</span>
          </div>
          <span class="mini-pill tone-${online ? 'easy' : 'hard'}"><span class="badge-dot"></span> ${online ? 'RCON conectado' : 'Sin conexión'}</span>
          ${isAdminConsole ? '<span class="mini-pill tone-purple">Admin · cualquier comando</span>' : '<span class="mini-pill tone-neutral">Comandos permitidos</span>'}
        </div>
        <div class="console-tools">
          <input class="input input-sm" id="console-filter" data-draft type="search" placeholder="Buscar en la consola…" value="${escapeHtml(ui.drafts['console-filter'] || '')}" aria-label="Filtrar consola" />
          <select class="input input-sm" id="console-level" data-draft aria-label="Filtrar por nivel">
            <option value="all"${levelFilter === 'all' ? ' selected' : ''}>Todos los niveles</option>
            ${['info', 'join', 'chat', 'rcon', 'warn', 'error', 'ok'].map((lvl) => `<option value="${lvl}"${levelFilter === lvl ? ' selected' : ''}>${lvl.toUpperCase()}</option>`).join('')}
          </select>
          <a class="btn btn-ghost btn-sm" href="api/logs/download" download>${icon('save')} Descargar logs</a>
        </div>

        <div class="console-body" id="console-scroll" role="log" aria-label="Salida de la consola del servidor" aria-live="polite" tabindex="0">${logs}</div>

        <form class="console-input-row" data-form="console-form" autocomplete="off">
          <span class="console-prompt">mc-server:~$</span>
          <input class="console-input" id="console-input" data-draft type="text" placeholder="${isAdminConsole ? 'Escribe cualquier comando… (ej. gamemode creative Alex, give, tp, time set 1000)' : 'Escribe un comando permitido… (ej. list, tps, time set night)'}" value="${escapeHtml(ui.drafts['console-input'] || '')}" ${online ? '' : 'disabled'} spellcheck="false" autocomplete="off" autocapitalize="off" aria-label="Comando para el servidor" />
          <button class="btn btn-primary btn-sm" type="submit" ${online ? '' : 'disabled'}>${icon('send')} Ejecutar</button>
        </form>

        <div class="quick-cmds">
          <span class="quick-label">Comandos rápidos</span>
          ${quickCommands.map((cmd) => `<button type="button" class="cmd-chip" data-action="cmd-chip" data-cmd="${cmd}" ${online ? '' : 'disabled'}>${cmd}</button>`).join('')}
        </div>
      </section>

      <p class="console-tip">
        ${icon('shield')}
        ${isAdminConsole
          ? '<span><strong>Modo administrador:</strong> puedes ejecutar cualquier comando de Minecraft/Paper/Forge por RCON (<code>gamemode</code>, <code>give</code>, <code>tp</code>, <code>ban</code>, <code>reload</code>, <code>time set 1000</code>…). Se registra en la consola y en la auditoría; úsalo con cuidado.</span>'
          : '<span><strong>Allowlist del puente:</strong> solo se ejecutan comandos permitidos, nunca una consola arbitraria. Prueba <code>time set night</code>, <code>difficulty hard</code>, <code>weather rain</code>, <code>op AlexCraft</code> o <code>say Hola a todos</code>.</span>'}
      </p>`;
  }

  /* ------------------------------------------------------------------------
     Vista: Backups, perfiles y tareas programadas
     ------------------------------------------------------------------------ */
  function renderBackups(s) {
    const e = extrasOf(s);
    const backups = e.backups || { items: [] };
    const tasks = (e.scheduler && e.scheduler.tasks) || [];
    const profiles = e.profiles || [];
    const instances = (s.instances && s.instances.items) || [];
    const op = backups.op;
    const restoreOp = backups.restoreOp;
    const profileOp = e.profileOp;
    const canSystem = can('system.manage');
    const autoShutdownAllowed = !(e.integrations && e.integrations.allowAutoShutdown === false);
    const opBanner = (obj, label) => {
      if (!obj) return '';
      if (obj.active) return `<div class="op-banner is-active">${icon('loader', 'spin')} <span><strong>${escapeHtml(label)}:</strong> ${escapeHtml(obj.step || 'En curso…')}</span></div>`;
      if (obj.error) return `<div class="op-banner is-error">${icon('alert')} <span><strong>${escapeHtml(label)} falló:</strong> ${escapeHtml(obj.error)}</span></div>`;
      if (obj.done) return `<div class="op-banner is-ok">${icon('check')} <span><strong>${escapeHtml(label)}:</strong> ${escapeHtml(obj.step || 'Completado')}${obj.name ? ` (${escapeHtml(obj.name)})` : ''}</span></div>`;
      return '';
    };
    const backupRows = (backups.items || []).length
      ? backups.items.map((b) => `
          <div class="data-row">
            <div class="data-main">
              <strong>${escapeHtml(b.name)}</strong>
              <small>${escapeHtml(formatLogTime(b.createdAt) || b.createdAt || '')} · ${escapeHtml(formatBytes(b.sizeBytes))} · ${escapeHtml(b.label || 'manual')}</small>
            </div>
            <div class="data-actions">
              ${canSystem ? `<a class="btn btn-ghost btn-sm" href="api/backups/download?name=${encodeURIComponent(b.name)}" download>${icon('save')} Descargar</a>
              <button type="button" class="btn btn-warn btn-sm" data-action="backup-restore" data-name="${escapeHtml(b.name)}" ${op && op.active ? 'disabled' : ''}>${icon('rotate')} Restaurar</button>` : ''}
              <button type="button" class="btn btn-ghost btn-sm" data-action="backup-delete" data-name="${escapeHtml(b.name)}">${icon('trash')} Borrar</button>
            </div>
          </div>`).join('')
      : emptyState('hard-drive', 'Todavía no hay backups', 'Crea uno manualmente o programa un backup automático en Tareas programadas.');

    const profileRows = profiles.length
      ? profiles.map((p) => {
          const targets = [`<option value="primary">Servidor principal</option>`].concat(instances.map((i) => `<option value="${escapeHtml(i.id)}">Instancia: ${escapeHtml(i.name || i.worldName || i.id)}</option>`)).join('');
          return `
            <div class="data-row">
              <div class="data-main">
                <strong>${escapeHtml(p.name)}</strong>
                <small>${escapeHtml(formatLogTime(p.createdAt) || '')} · ${escapeHtml(formatBytes(p.sizeBytes))}</small>
              </div>
              <div class="data-actions">
                <select class="input input-sm" data-profile-target="${escapeHtml(p.id)}" aria-label="Destino del perfil">${targets}</select>
                <button type="button" class="btn btn-primary btn-sm" data-action="profile-apply" data-id="${escapeHtml(p.id)}">${icon('upload')} Aplicar</button>
                <button type="button" class="btn btn-ghost btn-sm" data-action="profile-delete" data-id="${escapeHtml(p.id)}">${icon('trash')}</button>
              </div>
            </div>`;
        }).join('')
      : `<div class="empty-inline">${icon('layers')}<span>Guarda un perfil para reutilizar tus mods, plugins y configuración en otra instancia.</span></div>`;

    const taskRows = tasks.length
      ? tasks.map((t) => `
          <div class="data-row">
            <div class="data-main">
              <strong>${escapeHtml(TASK_TYPE_META[t.type] || t.type)} ${t.enabled ? '<span class="mini-pill tone-green"><span class="badge-dot"></span> activa</span>' : '<span class="mini-pill">pausada</span>'}</strong>
              <small>${escapeHtml(taskScheduleLabel(t))}${t.message ? ` · “${escapeHtml(t.message)}”` : ''}${t.lastRun ? ` · última vez ${escapeHtml(formatLogTime(t.lastRun) || '')}` : ''}</small>
            </div>
            <div class="data-actions">
              <button type="button" class="btn btn-ghost btn-sm" data-action="scheduler-toggle" data-id="${escapeHtml(t.id)}" data-enabled="${t.enabled ? 'false' : 'true'}">${icon(t.enabled ? 'clock' : 'zap')} ${t.enabled ? 'Pausar' : 'Activar'}</button>
              <button type="button" class="btn btn-ghost btn-sm" data-action="scheduler-run" data-id="${escapeHtml(t.id)}">${icon('zap')} Ejecutar ahora</button>
              <button type="button" class="btn btn-ghost btn-sm" data-action="scheduler-delete" data-id="${escapeHtml(t.id)}">${icon('trash')}</button>
            </div>
          </div>`).join('')
      : `<div class="empty-inline">${icon('timer')}<span>No hay tareas programadas. Añade un reinicio diario, un backup automático o un anuncio recurrente.</span></div>`;

    return `
      <div class="stack">
        <section class="card">
          <div class="card-head">
            <div>
              <h3 class="section-title">${icon('hard-drive')} Copias de seguridad <span class="count-pill">${backups.count || 0}</span></h3>
              <p class="section-sub">Se guardan en <code>${escapeHtml(backups.dir || 'bloque-central/backups')}</code> · retención: ${backups.retention || 7} backups · total ${formatBytes(backups.totalBytes)}.</p>
            </div>
            <div class="card-head-actions">
              <button type="button" class="btn btn-primary" data-action="backup-now" ${op && op.active ? 'disabled' : ''}>${icon('save')} Crear backup ahora</button>
            </div>
          </div>
          ${opBanner(op, 'Backup')}
          ${opBanner(restoreOp, 'Restauración')}
          <div class="data-list">${backupRows}</div>
          <p class="section-hint">${icon('info')} El backup incluye mundos activos y guardados, configuración, mods, plugins, datapacks y resource pack. Restaurar detiene el servidor, crea una copia previa automática y lo vuelve a iniciar.</p>
        </section>

        <section class="card ${canSystem ? '' : 'perm-hidden'}">
          <div class="card-head">
            <div>
              <h3 class="section-title">${icon('layers')} Perfiles de configuración</h3>
              <p class="section-sub">Guarda mods, plugins, config, server.properties, bukkit.yml y spigot.yml para aplicarlos a otra instancia.</p>
            </div>
          </div>
          ${opBanner(profileOp, 'Perfil')}
          <form class="inline-form" data-form="profile-save-form" autocomplete="off">
            <label class="form-label" for="profile-name-input">Nombre del perfil</label>
            <div class="input-group">
              <span class="input-wrap"><span class="input-icon">${icon('layers')}</span>
                <input class="input" id="profile-name-input" data-draft type="text" maxlength="48" placeholder="Ej. Servidor con mods" value="${escapeHtml(ui.drafts['profile-name-input'] || '')}" />
              </span>
              <button class="btn btn-gold" type="submit">${icon('save')} Guardar perfil actual</button>
            </div>
          </form>
          <div class="data-list">${profileRows}</div>
        </section>

        <section class="card">
          <div class="card-head">
            <div>
              <h3 class="section-title">${icon('timer')} Tareas programadas <span class="count-pill">${tasks.length}</span></h3>
              <p class="section-sub">Reinicios diarios, backups automáticos, anuncios recurrentes, limpieza de objetos y apagado por inactividad.</p>
            </div>
          </div>
          <form class="task-form" data-form="scheduler-add-form" autocomplete="off">
            <div class="form-grid">
              <label class="field"><span>Tipo</span>
                <select class="input" id="task-type-input" name="type">
                  <option value="backup">Backup</option>
                  <option value="restart">Reinicio diario</option>
                  <option value="announce">Anuncio recurrente</option>
                  <option value="cleanup">Limpieza de objetos</option>
                  <option value="summary">Resumen diario/semanal</option>
                  <option value="maintenance">Mantenimiento programado (apagado suave)</option>
                  <option value="soft_shutdown">Apagado Suave programado</option>
                  <option value="secondary_start">Encender instancia secundaria</option>
                  <option value="secondary_stop">Apagar instancia secundaria</option>
                  <option value="secondary_idle_stop">Apagar instancia por inactividad</option>
                  <option value="primary_start">Encender servidor principal</option>
                  <option value="primary_stop">Apagar servidor principal</option>
                  <option value="vacation_start">Iniciar modo vacaciones (apagar principal)</option>
                  <option value="whitelist_on">Activar lista blanca</option>
                  <option value="whitelist_off">Desactivar lista blanca</option>
                  <option value="idle_stop">Apagado del principal por inactividad</option>
                </select>
              </label>
              <label class="field"><span>Instancia (secundaria o destino de mantenimiento)</span>
                <select class="input" id="task-instance-input" name="instanceId">
                  <option value="">— Ninguna —</option>
                  ${instances.map((i) => `<option value="${escapeHtml(i.id)}">${escapeHtml(i.name || i.worldName || i.id)}</option>`).join('')}
                </select>
              </label>
              <label class="field"><span>Hora diaria (HH:MM, opcional)</span>
                <input class="input" id="task-time-input" name="time" type="time" value="" />
              </label>
              <label class="field"><span>Horas extra (HH:MM separadas por comas)</span>
                <input class="input" id="task-times-input" name="times" type="text" placeholder="Ej. 22:00, 02:00" value="" />
              </label>
              <label class="field"><span>O cada X minutos (opcional)</span>
                <input class="input" id="task-interval-input" name="intervalMinutes" type="number" min="0" max="10080" placeholder="Ej. 120" value="" />
              </label>
              <label class="field"><span>Minutos sin jugadores (apagado)</span>
                <input class="input" id="task-minutes-input" name="minutes" type="number" min="1" max="1440" placeholder="Ej. 30" value="" />
              </label>
              <label class="field field-wide"><span>Mensaje (solo anuncios o modo vacaciones)</span>
                <input class="input" id="task-message-input" name="message" type="text" maxlength="256" placeholder="Ej. ¡Disfruta del servidor!" value="" />
              </label>
              <label class="field"><span>Texto de la barra de jefe (Apagado Suave)</span>
                <input class="input" id="task-bossbar-text-input" type="text" maxlength="200" placeholder="Opcional" value="" />
              </label>
              <label class="field"><span>Color de la barra de jefe</span>
                <select class="input" id="task-bossbar-color-input">
                  ${BOSSBAR_COLORS.map((c) => `<option value="${c.value}">${c.label}</option>`).join('')}
                </select>
              </label>
              <label class="field"><span>Retardo del Apagado Suave (segundos)</span>
                <input class="input" id="task-delay-input" type="number" min="0" max="300" placeholder="5" value="" />
              </label>
            </div>
            <div class="form-actions">
              <button class="btn btn-primary" type="submit">${icon('plus')} Añadir tarea</button>
              <span class="form-hint">Indica una hora diaria o un intervalo en minutos según el tipo.</span>
            </div>
          </form>
          <div class="data-list">${taskRows}</div>
          ${autoShutdownAllowed ? '' : `<div class="op-banner is-error">${icon('alert')} <span><strong>Apagado automático desactivado:</strong> las tareas que apagan el servidor (inactividad, apagado del principal, vacaciones programadas, secundarias y mantenimiento) no se ejecutarán hasta que lo vuelvas a permitir en <button type="button" class="link-btn" data-action="nav" data-view="system">Sistema</button>.</span></div>`}
        </section>
      </div>`;
  }

  /* ------------------------------------------------------------------------
     Vista: Herramientas (estadísticas, plugins/mods, servidor, mapa, archivos)
     ------------------------------------------------------------------------ */
  function renderTools(s) {
    const e = extrasOf(s);
    const online = s.server.state === 'online';
    const stats = e.stats || { samples: [], peaks: {}, alerts: [] };
    const summary = e.summary || stats.summary || {};
    const alerts = e.alerts || [];
    const addons = e.addons || { plugins: [], mods: [], updates: {}, health: { errors: [], missingDependencies: [] } };
    const addonHealth = addons.health || { errors: [], missingDependencies: [] };
    const serverUpdate = e.serverUpdate || {};
    const tools = e.tools || {};
    const mapState = e.map || { players: [] };
    const configFiles = e.configFiles || [];
    const configDraft = ui.drafts['config-editor'] || '';
    const canSystem = can('system.manage');
    const samples = stats.samples || [];
    const alertRows = alerts.length
      ? alerts.map((a) => `<div class="alert-row tone-${a.level === 'error' ? 'red' : 'amber'}">${icon('alert')}<div><strong>${escapeHtml(a.title || a.id)}</strong><span>${escapeHtml(a.message || '')}</span></div><button type="button" class="icon-btn subtle" data-action="alert-dismiss" data-id="${escapeHtml(a.id)}" title="Descartar">${icon('x')}</button></div>`).join('')
      : `<div class="empty-inline">${icon('check')}<span>Sin alertas activas.</span></div>`;

    const addonSection = (kind, label) => {
      const list = addons[kind] || [];
      const rows = list.length
        ? list.map((item) => {
            const update = (addons.updates || {})[item.file] || Object.values(addons.updates || {}).find((u) => u.kind === kind && (u.name === item.name || u.currentFile === item.file));
            const meta = item.metadata || {};
            const missing = item.missingDependencies || [];
            return `
              <div class="data-row">
                <div class="data-main">
                  <strong>${escapeHtml(item.name)} ${item.enabled ? '<span class="mini-pill tone-green"><span class="badge-dot"></span> activo</span>' : '<span class="mini-pill">desactivado</span>'} ${update ? `<span class="mini-pill tone-amber">actualización ${escapeHtml(update.latestVersion)}${update.source ? ` · ${escapeHtml(update.source)}` : ''}</span>` : ''} ${missing.length ? `<span class="mini-pill tone-red">faltan: ${escapeHtml(missing.join(', '))}</span>` : ''}</strong>
                  <small>${meta.version ? `v${escapeHtml(String(meta.version))} · ` : ''}${escapeHtml(formatBytes(item.sizeBytes))} · ${escapeHtml(formatLogTime(item.modifiedAt) || '')}</small>
                </div>
                ${canSystem ? `<div class="data-actions">
                  ${update ? `<button type="button" class="btn btn-gold btn-sm" data-action="addon-update" data-kind="${kind}" data-name="${escapeHtml(item.name)}">${icon('upload')} Actualizar a ${escapeHtml(update.latestVersion)}</button>` : ''}
                  <button type="button" class="btn btn-ghost btn-sm" data-action="addon-toggle" data-kind="${kind}" data-name="${escapeHtml(item.name)}">${icon(item.enabled ? 'clock' : 'zap')} ${item.enabled ? 'Desactivar' : 'Activar'}</button>
                  <button type="button" class="btn btn-ghost btn-sm" data-action="addon-delete" data-kind="${kind}" data-name="${escapeHtml(item.name)}">${icon('trash')}</button>
                </div>` : ''}
              </div>`;
          }).join('')
        : `<div class="empty-inline">${icon('hard-drive')}<span>No hay ${label.toLowerCase()} instalados.</span></div>`;
      return `
        <div class="addon-col">
          <div class="addon-head">
            <h4>${escapeHtml(label)} <span class="count-pill">${list.length}</span></h4>
            ${canSystem ? `<label class="btn btn-ghost btn-sm upload-btn">${icon('upload')} Subir .jar<input type="file" accept=".jar" data-addon-upload="${kind}" hidden /></label>` : ''}
          </div>
          <div class="data-list">${rows}</div>
        </div>`;
    };

    const mapPlayers = mapState.players || [];
    const mapRows = mapPlayers.length
      ? mapPlayers.map((p) => `<div class="data-row"><div class="data-main"><strong>${escapeHtml(p.name)}</strong><small>${escapeHtml(p.dimension || '')}</small></div><code class="coord">X ${p.x} · Y ${p.y} · Z ${p.z}</code></div>`).join('')
      : `<div class="empty-inline">${icon('globe')}<span>${mapState.updatedAt ? 'No se encontraron posiciones de jugadores en línea.' : 'Pulsa «Actualizar posiciones» para consultar a los jugadores conectados.'}</span></div>`;

    const mapUrl = mapState.mapUrl || (e.integrations && e.integrations.mapUrl) || '';
    const mapBlock = mapUrl
      ? `<div class="map-embed"><iframe src="${escapeHtml(mapUrl)}" title="Mapa del servidor" loading="lazy"></iframe></div><p class="section-hint">${icon('info')} Si el mapa no se incrusta (algunos plugins lo bloquean), <a href="${escapeHtml(mapUrl)}" target="_blank" rel="noopener">ábrelo en una pestaña nueva</a>.</p>`
      : `<p class="section-hint">${icon('info')} Configura la URL de BlueMap/Dynmap en <button type="button" class="link-btn" data-action="nav" data-view="system">Sistema</button> para verlo aquí incrustado.</p>`;

    const updateOp = serverUpdate.op;
    const serverUpdateBlock = serverUpdate.available
      ? `<div class="op-banner is-ok">${icon('upload')} <span>Hay una actualización disponible: <strong>${escapeHtml(serverUpdate.latestVersion || '')}</strong>${serverUpdate.latestBuild ? ` (build ${escapeHtml(String(serverUpdate.latestBuild))})` : ''}. Se creará un backup antes de recrear el contenedor.</span>${canSystem ? `<button type="button" class="btn btn-gold btn-sm" data-action="server-update-apply">${icon('upload')} Actualizar servidor</button>` : ''}</div>`
      : '';
    const lastOut = tools.lastOutput;
    const lastOutBlock = lastOut
      ? `<pre class="tool-output">${escapeHtml(`[${lastOut.tool}] ${lastOut.at || ''}\n${lastOut.output || ''}`)}</pre>`
      : '';

    return `
      <div class="stack">
        <section class="card">
          <div class="card-head">
            <div>
              <h3 class="section-title">${icon('activity')} Estadísticas y resumen</h3>
              <p class="section-sub">Muestreo cada ~25 s · ${samples.length} puntos recientes · pico de jugadores: ${summary.peakPlayers || stats.peaks?.players || 0}.</p>
            </div>
            <div class="card-head-actions">
              ${online
                ? `<button type="button" class="btn btn-ghost btn-sm" data-action="server-stop">${icon('power')} Detener servidor</button>`
                : `<button type="button" class="btn btn-primary btn-sm" data-action="server-start">${icon('zap')} Iniciar servidor</button>`}
            </div>
          </div>
          <div class="summary-grid">
            <div class="summary-card"><span>Top jugador</span><strong>${escapeHtml((summary.topPlayer && summary.topPlayer.name) || '—')}</strong><small>${summary.topPlayer ? formatPlaytime(summary.topPlayer.totalSeconds) : 'Sin datos'}</small></div>
            <div class="summary-card"><span>Tiempo total</span><strong>${summary.totalPlaytimeHours !== undefined ? `${summary.totalPlaytimeHours} h` : '—'}</strong><small>${summary.weekPlaytimeHours !== undefined ? `${summary.weekPlaytimeHours} h esta semana` : ''}</small></div>
            <div class="summary-card"><span>Backups</span><strong>${summary.backupsCount !== undefined ? summary.backupsCount : 0}</strong><small>${summary.lastBackup ? escapeHtml(summary.lastBackup) : 'Sin backups'}</small></div>
            <div class="summary-card"><span>Alertas activas</span><strong>${alerts.length}</strong><small>TPS, RAM, disco, errores</small></div>
          </div>
          <div class="charts-grid">
            <div class="chart-card"><h4>${icon('zap')} CPU (%)</h4>${renderSparkline(samples, 'cpu', { color: '#f59e0b', max: 100, suffix: '%' })}</div>
            <div class="chart-card"><h4>${icon('server')} RAM usada (GB)</h4>${renderSparkline(samples, 'ramUsed', { color: '#3b82f6', suffix: ' GB' })}</div>
            <div class="chart-card"><h4>${icon('users')} Jugadores</h4>${renderSparkline(samples, 'players', { color: '#22c55e', suffix: '' })}</div>
            <div class="chart-card"><h4>${icon('activity')} TPS</h4>${renderSparkline(samples, 'tps', { color: '#8b5cf6', max: 20, suffix: '' })}</div>
            <div class="chart-card"><h4>${icon('hard-drive')} Disco libre (GB)</h4>${renderSparkline(samples, 'diskFreeGb', { color: '#14b8a6', suffix: ' GB' })}</div>
            <div class="chart-card"><h4>${icon('server')} Swap usada (GB)</h4>${renderSparkline(samples, 'swapUsedGb', { color: '#ef4444', suffix: ' GB' })}</div>
          </div>
          <div class="alert-list">${alertRows}</div>
        </section>

        <section class="card">
          <div class="card-head">
            <div>
              <h3 class="section-title">${icon('hard-drive')} Plugins y mods</h3>
              <p class="section-sub">Motor detectado: ${escapeHtml(addons.engine || '—')} · los cambios requieren reiniciar el servidor.</p>
            </div>
            <div class="card-head-actions">
              <button type="button" class="btn btn-ghost btn-sm" data-action="addon-refresh-health">${icon('shield')} Revisar salud</button>
              <button type="button" class="btn btn-ghost btn-sm" data-action="addon-check-updates">${icon('rotate')} Buscar actualizaciones</button>
              <span class="chip">${addons.checkedAt ? `Revisado ${escapeHtml(formatLogTime(addons.checkedAt) || '')}` : 'Sin revisar'}</span>
            </div>
          </div>
          ${addons.error ? `<div class="op-banner is-error">${icon('alert')} <span>${escapeHtml(addons.error)}</span></div>` : ''}
          ${(addonHealth.missingDependencies || []).length ? `<div class="op-banner is-error">${icon('alert')} <span><strong>Dependencias faltantes:</strong> ${addonHealth.missingDependencies.map((d) => `${escapeHtml(d.name)} → ${escapeHtml((d.missing || []).join(', '))}`).join(' · ')}</span></div>` : ''}
          ${(addonHealth.errors || []).length ? `<div class="op-banner is-error">${icon('alert')} <div><strong>Errores de carga detectados en la consola:</strong>${addonHealth.errors.slice(0, 5).map((err) => `<div class="health-error-line">${err.name ? `<strong>${escapeHtml(err.name)}:</strong> ` : ''}${escapeHtml(err.message)}</div>`).join('')}</div></div>` : ''}
          <div class="addons-grid">${addonSection('plugins', 'Plugins')}${addonSection('mods', 'Mods')}</div>
          <p class="section-hint">${icon('info')} Las actualizaciones se buscan en Modrinth, Hangar (plugins), SpigotMC (Spiget) y CurseForge (si configuras su API key en Sistema).</p>
        </section>

        <section class="card">
          <div class="card-head">
            <div>
              <h3 class="section-title">${icon('rotate')} Actualizador del servidor</h3>
              <p class="section-sub">Versión actual: <strong>${escapeHtml(serverUpdate.currentVersion || s.server.version || '—')}</strong> · motor ${escapeHtml(serverUpdate.engine || '—')}.</p>
            </div>
            <div class="card-head-actions">
              <button type="button" class="btn btn-ghost btn-sm" data-action="server-update-check">${icon('rotate')} Comprobar actualización</button>
            </div>
          </div>
          ${serverUpdate.error ? `<div class="op-banner is-error">${icon('alert')} <span>${escapeHtml(serverUpdate.error)}</span></div>` : ''}
          ${updateOp ? (updateOp.active ? `<div class="op-banner is-active">${icon('loader', 'spin')} <span>${escapeHtml(updateOp.step || 'Actualizando…')}</span></div>` : updateOp.error ? `<div class="op-banner is-error">${icon('alert')} <span>${escapeHtml(updateOp.error)}</span></div>` : updateOp.done ? `<div class="op-banner is-ok">${icon('check')} <span>Servidor actualizado a ${escapeHtml(updateOp.targetVersion || '')}.</span></div>` : '') : ''}
          ${serverUpdateBlock}
          ${!serverUpdate.available && !serverUpdate.error ? `<p class="section-hint">${icon('info')} Pulsa «Comprobar actualización» para consultar la última versión de Paper, Purpur, Spigot, Vanilla, Fabric, Quilt, Forge o NeoForge (según el motor configurado). La actualización crea un backup y recrea el contenedor conservando variables, puertos y volumen.</p>` : ''}
        </section>

        <div class="two-col">
          <section class="card">
            <div class="card-head">
              <div>
                <h3 class="section-title">${icon('globe')} Mapa y posiciones</h3>
                <p class="section-sub">BlueMap/Dynmap: ${tools.bluemap ? 'BlueMap detectado' : tools.dynmap ? 'Dynmap detectado' : 'no detectado'} · última consulta: ${escapeHtml(formatLogTime(mapState.updatedAt) || '—')}.</p>
              </div>
              <button type="button" class="btn btn-ghost btn-sm" data-action="map-refresh" ${online ? '' : 'disabled'}>${icon('rotate')} Actualizar posiciones</button>
            </div>
            ${mapBlock}
            <div class="data-list">${mapRows}</div>
          </section>

          <section class="card">
            <div class="card-head">
              <div>
                <h3 class="section-title">${icon('sliders')} Rendimiento y limpieza</h3>
                <p class="section-sub">Chunky: ${tools.chunky ? 'instalado' : 'no instalado'} · Spark: ${tools.spark ? 'instalado' : 'no instalado'}.</p>
              </div>
            </div>
            <div class="tool-grid">
              <div class="tool-box">
                <h4>${icon('layers')} Pre-generar chunks (Chunky)</h4>
                <div class="input-group">
                  <input class="input input-sm" id="chunky-radius-input" data-draft type="number" min="16" max="30000" placeholder="Radio (bloques)" value="${escapeHtml(ui.drafts['chunky-radius-input'] || '1000')}" ${tools.chunky && online ? '' : 'disabled'} />
                  <button type="button" class="btn btn-primary btn-sm" data-action="tool-pregen-start" ${tools.chunky && online ? '' : 'disabled'}>${icon('zap')} Iniciar</button>
                </div>
                <div class="tool-actions">
                  <button type="button" class="btn btn-ghost btn-sm" data-action="tool-pregen-status" ${tools.chunky && online ? '' : 'disabled'}>Estado</button>
                  <button type="button" class="btn btn-ghost btn-sm" data-action="tool-pregen-pause" ${tools.chunky && online ? '' : 'disabled'}>Pausar</button>
                  <button type="button" class="btn btn-ghost btn-sm" data-action="tool-pregen-cancel" ${tools.chunky && online ? '' : 'disabled'}>Cancelar</button>
                </div>
                ${!tools.chunky ? `<p class="section-hint">Sube el plugin Chunky en Plugins y reinicia el servidor para usar esta función.</p>` : ''}
              </div>
              <div class="tool-box">
                <h4>${icon('activity')} Análisis de lag (Spark)</h4>
                <div class="tool-actions">
                  <button type="button" class="btn btn-ghost btn-sm" data-action="tool-lag-health" ${tools.spark && online ? '' : 'disabled'}>${icon('activity')} Salud</button>
                  <button type="button" class="btn btn-ghost btn-sm" data-action="tool-lag-start" ${tools.spark && online ? '' : 'disabled'}>${icon('zap')} Iniciar perfilado</button>
                  <button type="button" class="btn btn-ghost btn-sm" data-action="tool-lag-stop" ${tools.spark && online ? '' : 'disabled'}>Detener</button>
                </div>
                ${!tools.spark ? `<p class="section-hint">Sube el plugin Spark en Plugins y reinicia el servidor para analizar el lag.</p>` : ''}
              </div>
              <div class="tool-box">
                <h4>${icon('trash')} Limpieza</h4>
                <div class="tool-actions">
                  <button type="button" class="btn btn-ghost btn-sm" data-action="tool-cleanup-items" ${online ? '' : 'disabled'}>${icon('trash')} Eliminar objetos del suelo</button>
                  <button type="button" class="btn btn-ghost btn-sm" data-action="tool-save-all" ${online ? '' : 'disabled'}>${icon('save')} Guardar mundo</button>
                </div>
              </div>
            </div>
            ${lastOutBlock}
          </section>
        </div>

        <section class="card ${canSystem ? '' : 'perm-hidden'}">
          <div class="card-head">
            <div>
              <h3 class="section-title">${icon('pencil')} Explorador y editor de archivos</h3>
              <p class="section-sub">Edita la configuración del servidor con validación y copia previa automática. Se aplica al reiniciar.</p>
            </div>
          </div>
          <div class="config-toolbar">
            <select class="input" id="config-file-select" data-draft aria-label="Archivo de configuración">
              ${configFiles.map((f) => `<option value="${escapeHtml(f.name)}"${(ui.drafts['config-file-select'] || 'server.properties') === f.name ? ' selected' : ''}>${escapeHtml(f.name)}${f.sizeBytes !== null && f.sizeBytes !== undefined ? ` (${formatBytes(f.sizeBytes)})` : ' (no existe)'}</option>`).join('')}
            </select>
            <button type="button" class="btn btn-ghost btn-sm" data-action="config-load">${icon('eye')} Cargar</button>
            <button type="button" class="btn btn-primary btn-sm" data-action="config-save">${icon('save')} Guardar archivo</button>
          </div>
          <textarea class="config-editor" id="config-editor" data-draft spellcheck="false" rows="14" placeholder="Selecciona un archivo y pulsa Cargar…">${escapeHtml(configDraft)}</textarea>
        </section>
      </div>`;
  }

  /* ------------------------------------------------------------------------
     Vista: Sistema (integraciones, 2FA, auditoría)
     ------------------------------------------------------------------------ */
  function renderSystem(s) {
    const e = extrasOf(s);
    const cfg = e.integrations || {};
    const audit = e.audit || [];
    const totpEnabled = Boolean((api && api.totpEnabled) || ui.totpEnabled);
    const bridgeUrl = `${window.location.origin}${window.location.pathname.replace(/\/[^/]*$/, '/')}api/bridge/chat`;
    const canSystem = can('system.manage');
    const canUsers = can('users.manage');
    const canAudit = can('audit.view');
    const canControl = can('server.control');
    const canContent = can('content.manage');
    const users = Array.isArray(s.users) ? s.users : [];
    const isDemo = Boolean(s.meta && s.meta.demo);
    const publicState = (e && e.publicStatus) || {};
    const publicEnabled = publicState.enabled !== false;
    const publicAnnouncements = Array.isArray(publicState.announcements) ? publicState.announcements : [];
    const publicLimits = publicState.limits || {};
    const webhookConfigured = Boolean(publicState.webhookConfigured);
    const imageMaxBytes = Number(publicLimits.imageMaxBytes || 4 * 1024 * 1024);
    const imageMaxMb = Math.max(1, Math.round(imageMaxBytes / (1024 * 1024)));
    const panelBasePath = window.location.pathname.replace(/\/[^/]*$/, '/');
    const publicRelativeUrl = `${panelBasePath}status`;
    const publicUrl = `${window.location.origin}${publicRelativeUrl}`;
    const publicAnnouncementRows = publicAnnouncements.length
      ? publicAnnouncements.map((a) => {
          const preview = String(a.body || '').replace(/\s+/g, ' ');
          const typeMeta = ANNOUNCEMENT_TYPE_MAP[a.type] || ANNOUNCEMENT_TYPE_MAP.announcement;
          return `<div class="data-row">
            <div class="data-main">
              <strong><span class="mini-pill tone-${typeMeta.tone}">${escapeHtml(a.typeLabel || typeMeta.label)}</span> ${a.pinned ? '<span class="mini-pill tone-gold">Fijado</span> ' : ''}${escapeHtml(a.title || 'Anuncio sin título')}${a.imagePath ? ' <span class="mini-pill tone-blue">Con imagen</span>' : ''}</strong>
              <small>${escapeHtml(preview.slice(0, 160))}${preview.length > 160 ? '…' : ''}${a.createdAt ? ` · ${escapeHtml(formatLogTime(a.createdAt) || a.createdAt)}` : ''}</small>
            </div>
            <div class="data-actions">
              <button type="button" class="btn btn-ghost btn-sm" data-action="public-announcement-pin" data-id="${escapeHtml(a.id || '')}" data-pinned="${a.pinned ? 'true' : 'false'}">${icon('stars')} ${a.pinned ? 'Desfijar' : 'Fijar'}</button>
              ${webhookConfigured ? `<button type="button" class="btn btn-ghost btn-sm" data-action="public-announcement-webhook" data-id="${escapeHtml(a.id || '')}">${icon('send')} Webhook</button>` : ''}
              <button type="button" class="btn btn-ghost btn-sm" data-action="public-announcement-delete" data-id="${escapeHtml(a.id || '')}">${icon('trash')} Eliminar</button>
            </div>
          </div>`;
        }).join('')
      : `<div class="empty-inline">${icon('megaphone')}<span>Todavía no hay anuncios públicos. Escribe arriba el primero para que aparezca en <code>/status</code>.</span></div>`;
    const publicCard = (!isDemo && canContent) ? `
        <section class="card">
          <div class="card-head">
            <div>
              <h3 class="section-title">${icon('globe')} Página pública <code>/status</code></h3>
              <p class="section-sub">Muestra el estado del servidor, uptime, RAM/CPU, jugadores conectados, mundo, instancias y anuncios sin iniciar sesión. No expone logs, tokens ni configuración.</p>
            </div>
            <span class="mini-pill tone-${publicEnabled ? 'green' : 'neutral'}"><span class="badge-dot"></span> ${publicEnabled ? 'activada' : 'desactivada'}</span>
          </div>
          ${publicEnabled ? `
            <div class="bridge-box">
              <label class="form-label" for="public-status-url">Dirección pública (compártela sin contraseña)</label>
              <div class="input-group">
                <input class="input input-sm" id="public-status-url" type="text" readonly value="${escapeHtml(publicUrl)}" />
                <button type="button" class="btn btn-ghost btn-sm" data-action="copy-text" data-copy="${escapeHtml(publicUrl)}">${icon('copy')} Copiar</button>
                <a class="btn btn-primary btn-sm" href="${escapeHtml(publicRelativeUrl)}" target="_blank" rel="noopener">${icon('globe')} Abrir</a>
              </div>
              <p class="section-hint">${icon('info')} También responde en <code>/estado</code> y <code>/public</code>. Se actualiza sola cada 5 s.</p>
            </div>` : `<p class="section-hint">${icon('info')} La página pública está desactivada en la configuración del add-on (<code>public_status_enabled: false</code>). Actívala y reinicia el add-on para publicarla.</p>`}
          <div class="bridge-box">
            <h4 class="section-title">${icon('megaphone')} Anuncios visibles en la página pública</h4>
            <form class="inline-form" data-form="public-announcement-form" autocomplete="off">
              <label class="form-label" for="pub-ann-type">Tipo de anuncio</label>
              <select class="input" id="pub-ann-type">
                ${ANNOUNCEMENT_TYPES.map((item) => `<option value="${item.id}"${ui.publicAnnouncementType === item.id ? ' selected' : ''}>${escapeHtml(item.label)}</option>`).join('')}
              </select>
              <label class="form-label" for="pub-ann-title">Título (opcional)</label>
              <input class="input" id="pub-ann-title" data-draft type="text" maxlength="${escapeHtml(String(publicLimits.titleMax || 80))}" placeholder="Ej. Mantenimiento el viernes a las 22:00" value="${escapeHtml(ui.drafts['pub-ann-title'] || '')}" />
              <label class="form-label" for="pub-ann-body">Texto del anuncio</label>
              <textarea class="input" id="pub-ann-body" data-draft rows="3" maxlength="${escapeHtml(String(publicLimits.bodyMax || 800))}" placeholder="Escribe aquí el anuncio que verán todos los jugadores…">${escapeHtml(ui.drafts['pub-ann-body'] || '')}</textarea>
              <label class="form-label" for="pub-ann-image">Imagen (opcional · PNG, JPG, WebP o GIF, máx. ${escapeHtml(String(imageMaxMb))} MB)</label>
              <div class="input-group">
                <input class="input" id="pub-ann-image" type="file" accept="image/png,image/jpeg,image/webp,image/gif" />
                ${ui.publicAnnouncementImage ? `<button type="button" class="btn btn-ghost btn-sm" data-action="public-announcement-image-clear">${icon('x')} Quitar imagen</button>` : ''}
              </div>
              ${ui.publicAnnouncementImage ? `<div class="pub-image-preview"><img src="${escapeHtml(ui.publicAnnouncementImage.dataUrl)}" alt="Vista previa del anuncio" /><span>${escapeHtml(ui.publicAnnouncementImage.name || 'imagen')} · se publicará junto al anuncio</span></div>` : ''}
              <div class="check-grid">
                <label class="check-row"><input type="checkbox" id="pub-ann-pinned" ${ui.publicAnnouncementPinned ? 'checked' : ''} /> <span>Fijar anuncio (aparece primero en la página pública)</span></label>
                <label class="check-row"><input type="checkbox" id="pub-ann-webhook" ${webhookConfigured && ui.publicAnnouncementSendWebhook !== false ? 'checked' : ''} ${webhookConfigured ? '' : 'disabled'} /> <span>Enviar también al webhook configurado${webhookConfigured ? '' : ' (configura la URL del webhook en Integraciones)'}</span></label>
              </div>
              <div class="tool-actions">
                <button class="btn btn-primary btn-sm" type="submit">${icon('send')} Publicar anuncio</button>
                <span class="form-hint">Si dejas el título vacío, se mostrará solo el texto. En el webhook se envía el título como encabezado grande (<code>#</code>), el texto debajo y la imagen adjunta. Máximo ${escapeHtml(String(publicLimits.max || 30))} anuncios.</span>
              </div>
            </form>
            <div class="data-list">${publicAnnouncementRows}</div>
          </div>
        </section>` : '';
    const addressInputValue = ui.drafts['server-address-input'] !== undefined
      ? ui.drafts['server-address-input']
      : (s.server.address || '');
    const addressCard = (!isDemo && canControl) ? `
        <section class="card">
          <div class="card-head">
            <div>
              <h3 class="section-title">${icon('globe')} Dirección del servidor</h3>
              <p class="section-sub">IP o dominio que se muestra en la barra superior, el botón de copiar, el resumen y la página pública <code>/status</code>.</p>
            </div>
            <span class="mini-pill tone-${s.server.addressCustom ? 'blue' : 'neutral'}"><span class="badge-dot"></span> ${s.server.addressCustom ? 'Personalizada' : 'Del add-on'}</span>
          </div>
          <form class="inline-form" data-form="server-address-form" autocomplete="off">
            <label class="form-label" for="server-address-input">Dirección visible (host:puerto)</label>
            <div class="input-group">
              <input class="input" id="server-address-input" data-draft type="text" maxlength="120" placeholder="${escapeHtml(s.server.addressDefault || '192.168.1.100:25565')}" value="${escapeHtml(addressInputValue)}" />
              <button class="btn btn-primary" type="submit">${icon('save')} Guardar dirección</button>
              <button type="button" class="btn btn-ghost" data-action="server-address-reset">${icon('rotate')} Usar la del add-on</button>
            </div>
            <p class="section-hint">${icon('info')} Se guarda en <code>bloque-central/server-settings.json</code> y se aplica al instante. Valor configurado en el add-on: <code>${escapeHtml(s.server.addressDefault || '—')}</code>.</p>
          </form>
        </section>` : '';
    const auditRows = audit.length
      ? audit.map((a) => `<div class="data-row"><div class="data-main"><strong>${escapeHtml(a.action || '')}</strong><small>${escapeHtml(a.detail || '')}</small></div><div class="data-meta"><span>${escapeHtml(a.user || '')}</span><small>${escapeHtml(formatLogTime(a.ts) || '')}</small></div></div>`).join('')
      : `<div class="empty-inline">${icon('shield')}<span>Sin actividad registrada todavía.</span></div>`;

    const userRows = users.length
      ? users.map((u) => {
          const isSelf = String(u.username || '').toLowerCase() === String(ui.authUser || '').toLowerCase();
          const roleTone = u.role === 'admin' ? 'purple' : u.role === 'moderator' ? 'blue' : 'neutral';
          const sourceLabel = u.builtin
            ? (u.passwordSource === 'config' ? 'Cuenta principal · contraseña definida en panel_password' : 'Cuenta principal · contraseña inicial generada en el Registro')
            : 'Cuenta local';
          return `
            <div class="data-row">
              <div class="data-main">
                <strong>${escapeHtml(u.username)} ${isSelf ? '<span class="mini-pill tone-green">Tú</span>' : ''} <span class="mini-pill tone-${roleTone}">${escapeHtml(u.roleLabel || ROLE_LABELS[u.role] || u.role)}</span> ${u.builtin ? '<span class="mini-pill tone-gold">Integrada</span>' : ''} ${u.totpEnabled ? '<span class="mini-pill tone-green">2FA</span>' : ''}</strong>
                <small>${escapeHtml(sourceLabel)}</small>
              </div>
              <div class="data-actions">
                ${u.builtin ? '' : `<button type="button" class="btn btn-ghost btn-sm" data-action="user-edit" data-username="${escapeHtml(u.username)}">${icon('pencil')} Editar</button>
                <button type="button" class="btn btn-ghost btn-sm" data-action="user-delete" data-username="${escapeHtml(u.username)}" ${isSelf ? 'disabled title="No puedes eliminar tu propia cuenta"' : ''}>${icon('trash')} Eliminar</button>`}
              </div>
            </div>`;
        }).join('')
      : `<div class="empty-inline">${icon('users')}<span>Cargando cuentas…</span></div>`;

    const usersCard = (canUsers && ui.authEnabled) ? `
        <section class="card">
          <div class="card-head">
            <div>
              <h3 class="section-title">${icon('users')} Usuarios y roles</h3>
              <p class="section-sub">Cuentas locales del panel (se guardan en <code>bloque-central/users.json</code>). La cuenta principal se define en la configuración del add-on.</p>
            </div>
            <div class="card-head-actions">
              <button type="button" class="btn btn-primary btn-sm" data-action="user-create">${icon('user-plus')} Nuevo usuario</button>
            </div>
          </div>
          <div class="data-list users-list">${userRows}</div>
          <div class="role-legend">
            <div><strong>Administrador</strong><span>Control total: servidor, jugadores, contenido, sistema, integraciones, archivos de configuración y usuarios.</span></div>
            <div><strong>Moderador</strong><span>Control del servidor, jugadores, mundos, instancias, backups, tareas, plugins/mods y herramientas. Sin integraciones, archivos de configuración, actualizaciones del servidor ni usuarios.</span></div>
            <div><strong>Solo lectura</strong><span>Puede ver el panel, la consola y las métricas, pero no ejecutar acciones.</span></div>
          </div>
        </section>` : '';

    return `
      <div class="stack">
        <section class="card ${canSystem ? '' : 'perm-hidden'}">
          <div class="card-head">
            <div>
              <h3 class="section-title">${icon('wifi')} Integraciones y notificaciones</h3>
              <p class="section-sub">Home Assistant, Discord/webhook, Telegram y sensores. Los avisos se envían en segundo plano.</p>
            </div>
          </div>
          <form class="settings-form" data-form="integrations-form" autocomplete="off">
            <div class="form-grid">
              <label class="field field-wide"><span>Webhook (Discord o genérico)</span>
                <input class="input" id="int-webhook" type="url" placeholder="https://discord.com/api/webhooks/…" value="${escapeHtml(cfg.webhookUrl || '')}" />
              </label>
              <label class="field"><span>Token del bot de Telegram</span>
                <input class="input" id="int-tg-token" type="password" placeholder="123456:ABC…" value="${escapeHtml(cfg.telegramBotToken || '')}" autocomplete="off" />
              </label>
              <label class="field"><span>Chat ID de Telegram</span>
                <input class="input" id="int-tg-chat" type="text" placeholder="-100123456789" value="${escapeHtml(cfg.telegramChatId || '')}" />
              </label>
              <label class="field"><span>Token del bot de Discord (para leer y escribir)</span>
                <input class="input" id="int-discord-token" type="password" placeholder="MTIz…" value="${escapeHtml(cfg.discordBotToken || '')}" autocomplete="off" />
              </label>
              <label class="field"><span>ID del canal de Discord</span>
                <input class="input" id="int-discord-channel" type="text" placeholder="123456789012345678" value="${escapeHtml(cfg.discordChannelId || '')}" />
              </label>
              <label class="field"><span>API key de CurseForge (opcional, actualizaciones)</span>
                <input class="input" id="int-curseforge-key" type="password" placeholder="$2a$10$…" value="${escapeHtml(cfg.curseforgeApiKey || '')}" autocomplete="off" />
              </label>
              <label class="field"><span>Prefijo de anuncios del servidor</span>
                <input class="input" id="int-chat-prefix" type="text" maxlength="40" placeholder="[Servidor]" value="${escapeHtml(cfg.chatPrefix !== undefined ? cfg.chatPrefix : '[Servidor]')}" />
              </label>
              <label class="field"><span>Color del prefijo</span>
                <select class="input" id="int-chat-prefix-color">${colorOptionsHtml(cfg.chatPrefixColor || 'gold')}</select>
              </label>
              <label class="field"><span>Color del texto</span>
                <select class="input" id="int-chat-text-color">${colorOptionsHtml(cfg.chatTextColor || 'white')}</select>
              </label>
              <label class="field"><span>URL del mapa (BlueMap/Dynmap)</span>
                <input class="input" id="int-map-url" type="url" placeholder="http://192.168.1.16:8100" value="${escapeHtml(cfg.mapUrl || '')}" />
              </label>
              <label class="field"><span>Retención de backups</span>
                <input class="input" id="int-retention" type="number" min="1" max="60" value="${escapeHtml(String(cfg.backupRetention || 7))}" />
              </label>
              <label class="field"><span>Minutos sin jugadores para apagar</span>
                <input class="input" id="int-idle-minutes" type="number" min="1" max="1440" value="${escapeHtml(String(cfg.idleStopMinutes || 30))}" />
              </label>
            </div>
            <div class="check-grid">
              <label class="check-row"><input type="checkbox" id="int-ha" ${cfg.haSensors ? 'checked' : ''} /> <span>Sensores en Home Assistant${cfg.haTokenPresent ? '' : ' (requiere homeassistant_api)'}</span></label>
              <label class="check-row"><input type="checkbox" id="int-join" ${cfg.notifyJoinLeave ? 'checked' : ''} /> <span>Avisar entradas y salidas de jugadores</span></label>
              <label class="check-row"><input type="checkbox" id="int-chat" ${cfg.notifyChat ? 'checked' : ''} /> <span>Reenviar chat del juego a webhook/Telegram</span></label>
              <label class="check-row"><input type="checkbox" id="int-errors" ${cfg.notifyErrors ? 'checked' : ''} /> <span>Avisar errores del panel y de la consola</span></label>
              <label class="check-row"><input type="checkbox" id="int-backups" ${cfg.notifyBackups ? 'checked' : ''} /> <span>Avisar cuando termina un backup</span></label>
              <label class="check-row"><input type="checkbox" id="int-idle-enabled" ${cfg.idleStopEnabled ? 'checked' : ''} /> <span>Apagar el servidor principal tras inactividad</span></label>
              <label class="check-row"><input type="checkbox" id="int-allow-auto-shutdown" ${cfg.allowAutoShutdown !== false ? 'checked' : ''} /> <span>Permitir apagado automático del servidor (inactividad, horarios, vacaciones y mantenimiento programados)</span></label>
            </div>
            <div class="form-actions">
              <button class="btn btn-primary" type="submit">${icon('save')} Guardar integraciones</button>
              <span class="form-hint">Los anuncios del panel y los mensajes del puente (Discord/Telegram/URL del puente) se envían con <code>tellraw</code>, sin el prefijo <code>[Rcon]</code>. El prefijo vacío muestra solo el mensaje.</span>
            </div>
          </form>
        </section>

        <div class="two-col">
          <section class="card ${canControl ? '' : 'perm-hidden'}">
            <div class="card-head">
              <div>
                <h3 class="section-title">${icon('moon')} Modo vacaciones</h3>
                <p class="section-sub">Detiene el servidor principal y muestra un aviso; programa una tarea «Encender servidor principal» para reactivarlo automáticamente.</p>
              </div>
              <span class="mini-pill tone-${cfg.vacationMode ? 'amber' : 'green'}"><span class="badge-dot"></span> ${cfg.vacationMode ? 'activado' : 'desactivado'}</span>
            </div>
            <div class="bridge-box">
              <label class="form-label" for="vacation-message-input">Mensaje de vacaciones</label>
              <input class="input" id="vacation-message-input" type="text" maxlength="200" value="${escapeHtml(cfg.vacationMessage || 'El servidor está de vacaciones. Volvemos pronto.')}" />
              ${cfg.vacationMode ? `<p class="section-hint">${icon('info')} Activado${cfg.vacationSince ? ` el ${escapeHtml(formatLogTime(cfg.vacationSince) || '')}` : ''}. El servidor principal está detenido.</p>` : ''}
              <div class="tool-actions">
                ${cfg.vacationMode
                  ? `<button type="button" class="btn btn-ghost btn-sm" data-action="vacation-disable">${icon('x')} Salir del modo vacaciones</button>
                     <button type="button" class="btn btn-primary btn-sm" data-action="vacation-exit-start">${icon('zap')} Salir e iniciar servidor</button>`
                  : `<button type="button" class="btn btn-warn btn-sm" data-action="vacation-enable">${icon('moon')} Activar modo vacaciones</button>`}
              </div>
            </div>
          </section>

          <section class="card ${canSystem ? '' : 'perm-hidden'}">
            <div class="card-head">
              <div>
                <h3 class="section-title">${icon('send')} Puente de chat entrante</h3>
                <p class="section-sub">Permite que un bot externo (Discord, Telegram u otro) escriba en el chat del juego.</p>
              </div>
            </div>
            <div class="bridge-box">
              <label class="form-label">URL del puente</label>
              <div class="input-group">
                <input class="input input-sm" id="chat-bridge-url" type="text" readonly value="${escapeHtml(bridgeUrl)}" />
                <button type="button" class="btn btn-ghost btn-sm" data-action="copy-text" data-copy="${escapeHtml(bridgeUrl)}">${icon('copy')} Copiar</button>
              </div>
              <label class="form-label">Token</label>
              <div class="input-group">
                <input class="input input-sm" id="chat-bridge-token" type="text" readonly value="${escapeHtml(cfg.chatBridgeToken || '')}" />
                <button type="button" class="btn btn-ghost btn-sm" data-action="copy-text" data-copy="${escapeHtml(cfg.chatBridgeToken || '')}">${icon('copy')} Copiar</button>
              </div>
              <p class="section-hint">${icon('info')} Envía un POST JSON a esa URL: <code>{"token":"…","name":"Discord","message":"Hola"}</code> (o GET con <code>?token=…&amp;name=…&amp;message=…</code>). Se ejecuta <code>say [name] mensaje</code> por RCON.</p>
              <button type="button" class="btn btn-ghost btn-sm" data-action="chat-token-regen">${icon('rotate')} Regenerar token</button>
              <p class="section-hint">${icon('send')} <span><strong>Discord:</strong> ${cfg.discordBotToken && cfg.discordChannelId ? ((cfg.discordGateway && cfg.discordGateway.connected) ? `bot conectado${cfg.discordGateway.user ? ` como ${escapeHtml(cfg.discordGateway.user)}` : ''}; los mensajes del canal se reenvían al juego y el chat del juego se envía al canal.` : ((cfg.discordGateway && cfg.discordGateway.connecting) ? 'conectando al gateway…' : `sin conexión${cfg.discordGateway && cfg.discordGateway.lastError ? ` (${escapeHtml(cfg.discordGateway.lastError)})` : ''}.`)) : 'añade el token del bot y el ID del canal en Integraciones para un puente bidireccional real (activa «Message Content Intent» en el portal de desarrolladores de Discord).'}</span></p>
            </div>
          </section>

          <section class="card">
            <div class="card-head">
              <div>
                <h3 class="section-title">${icon('shield')} Seguridad del panel</h3>
                <p class="section-sub">Inicio de sesión con límite de intentos y sesiones en memoria · verificación en dos pasos (TOTP).</p>
              </div>
              <span class="mini-pill tone-${totpEnabled ? 'green' : 'amber'}"><span class="badge-dot"></span> 2FA ${totpEnabled ? 'activado' : 'desactivado'}</span>
            </div>
            ${ui.authEnabled ? (totpEnabled
              ? `<form class="inline-form" data-form="totp-disable-form" autocomplete="off">
                  <label class="form-label" for="totp-disable-code">Desactivar 2FA (código actual de 6 dígitos)</label>
                  <div class="input-group">
                    <input class="input" id="totp-disable-code" type="text" inputmode="numeric" maxlength="6" placeholder="123456" />
                    <button class="btn btn-warn" type="submit">${icon('shield')} Desactivar 2FA</button>
                  </div>
                </form>`
              : `<div class="tool-actions">
                  <button type="button" class="btn btn-primary" data-action="totp-setup">${icon('key')} Activar verificación en dos pasos</button>
                </div>
                <p class="section-hint">${icon('info')} Se te mostrará un secreto y una URL <code>otpauth://</code> para añadir a Google Authenticator, Aegis, Authy o similar. Al iniciar sesión se pedirá el código de 6 dígitos.</p>`) : `<p class="section-hint">${icon('info')} El inicio de sesión del panel está desactivado en la configuración del add-on.</p>`}
            ${ui.authEnabled ? (ui.authBuiltin
              ? `<p class="section-hint">${icon('info')} La contraseña de la cuenta principal se cambia en <strong>Configuración → panel_password</strong> del add-on.</p>`
              : `<form class="inline-form" data-form="password-form" autocomplete="off">
                  <label class="form-label" for="pwd-current">Cambiar mi contraseña</label>
                  <div class="form-grid">
                    <label class="field"><span>Contraseña actual</span><input class="input" id="pwd-current" type="password" autocomplete="current-password" /></label>
                    <label class="field"><span>Nueva contraseña (mín. 8 caracteres)</span><input class="input" id="pwd-new" type="password" autocomplete="new-password" /></label>
                    <label class="field"><span>Repite la nueva contraseña</span><input class="input" id="pwd-confirm" type="password" autocomplete="new-password" /></label>
                  </div>
                  <p class="form-error" id="pwd-error" role="alert" hidden></p>
                  <div class="tool-actions"><button class="btn btn-primary btn-sm" type="submit">${icon('key')} Actualizar contraseña</button></div>
                </form>`) : ''}
          </section>
        </div>

        ${addressCard}
        ${usersCard}
        ${publicCard}

        <section class="card ${canAudit ? '' : 'perm-hidden'}">
          <div class="card-head">
            <div>
              <h3 class="section-title">${icon('eye')} Registro de auditoría</h3>
              <p class="section-sub">Últimas acciones realizadas desde el panel y eventos relevantes (se guardan en <code>bloque-central/audit.log</code>).</p>
            </div>
          </div>
          <div class="data-list audit-list">${auditRows}</div>
        </section>
      </div>`;
  }

  const RENDERERS = {
    overview: renderOverview,
    players: renderPlayers,
    world: renderWorld,
    worlds: renderWorlds,
    instances: renderInstances,
    backups: renderBackups,
    tools: renderTools,
    system: renderSystem,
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

  function renderErrorBanner(s) {
    const err = s && s.meta && s.meta.lastError;
    if (!err) return '';
    const when = formatLogTime(err.at);
    return `
      <div class="error-banner" role="alert">
        <span class="error-banner-icon">${icon('alert')}</span>
        <div class="error-banner-text">
          <strong>${escapeHtml(err.operation || 'Operación fallida')}</strong>
          <span>${escapeHtml(err.message || 'Ocurrió un error inesperado.')}</span>
          <small>${when ? `${escapeHtml(when)} · ` : ''}la operación se detuvo</small>
        </div>
        <div class="error-banner-actions">
          <button type="button" class="btn btn-ghost btn-sm" data-action="nav" data-view="console">${icon('terminal')} Ver consola</button>
          <button type="button" class="btn btn-ghost btn-sm" data-action="dismiss-last-error">${icon('x')} Descartar</button>
        </div>
      </div>`;
  }

  function renderRoleBanner() {
    if (!ui.authEnabled) return '';
    if (ui.authRole === 'viewer') {
      return `<div class="op-banner">${icon('lock')} <span><strong>Modo solo lectura:</strong> tu cuenta «${escapeHtml(ui.authUser)}» puede ver el panel, pero no ejecutar acciones ni cambiar la configuración. Pide a un administrador que te asigne otro rol si lo necesitas.</span></div>`;
    }
    return '';
  }

  function updateChrome(s) {
    const softActive = Boolean(s.soft && s.soft.active);
    const st = (softActive && s.server.state !== 'online')
      ? { label: 'Apagado suave', status: 'offline', side: 'is-offline', hero: 'is-offline', busy: false }
      : (STATE_META[s.server.state] || STATE_META.offline);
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

    const errorRoot = $('#error-banner-root');
    if (errorRoot) {
      errorRoot.innerHTML = renderErrorBanner(s);
      const err = s.meta && s.meta.lastError;
      if (err && err.id && err.id !== ui.lastErrorId) {
        ui.lastErrorId = err.id;
        showToast(`Error: ${err.message || err.operation || 'la operación se detuvo'}`, 'error');
      }
    }

    const bannerRoot = $('#ram-banner-root');
    if (bannerRoot) bannerRoot.innerHTML = renderRoleBanner() + renderVacationBanner(s) + renderSoftBanner(s) + renderRamBanner(s) + renderSwapBanner(s);
    const swapInUse = Boolean(s.swap && s.swap.alert && s.swap.alert.active);
    if (swapInUse && !ui.swapAlertActive) {
      showToast(`Swap en uso: el rendimiento puede bajar (${formatGb(s.swap.alert.usedGb)} de ${formatGb(s.swap.alert.totalGb)}).`, 'error');
    }
    ui.swapAlertActive = swapInUse;

    const instBadge = $('#nav-instances-badge');
    if (instBadge) {
      const instances = (s.instances && Array.isArray(s.instances.items)) ? s.instances.items : [];
      const attention = instances.some((i) => i.pausedByWatchdog || i.oomKilled || i.state === 'paused_ram')
        || Boolean(s.watchdog && s.watchdog.alert && s.watchdog.alert.active)
        || Boolean(s.ram && s.ram.ok && s.ram.level === 'critical');
      instBadge.hidden = instances.length === 0;
      instBadge.textContent = String(instances.length);
      instBadge.classList.toggle('nav-badge-alert', attention);
    }

    const demo = isDemoState(s);

    const logoutBtn = $('#logout-btn');
    if (logoutBtn) {
      const showLogout = Boolean(ui.authEnabled) && !demo;
      logoutBtn.hidden = !showLogout;
      if (showLogout) logoutBtn.title = ui.authUser ? `Cerrar sesión (${ui.authUser})` : 'Cerrar sesión';
    }

    const userChip = $('#user-chip');
    if (userChip) {
      const showChip = Boolean(ui.authEnabled) && !demo && Boolean(ui.authUser);
      userChip.hidden = !showChip;
      if (showChip) {
        const roleLabel = ui.authRoleLabel || ROLE_LABELS[ui.authRole] || ui.authRole || '';
        const nameEl = $('#user-name');
        if (nameEl) nameEl.textContent = ui.authUser;
        const roleEl = $('#user-role');
        if (roleEl) {
          roleEl.textContent = roleLabel;
          const tone = ui.authRole === 'admin' ? 'purple' : ui.authRole === 'moderator' ? 'blue' : 'neutral';
          roleEl.className = `mini-pill tone-${tone}`;
        }
        userChip.title = `${ui.authUser} · ${roleLabel}`;
      }
    }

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
      restartBtn.hidden = !can('server.control');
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
    setAll('[data-live="ram-pct"]', ramTotal > 0 ? `${ramPct}% RAM` : 'RAM');
    $$('[data-live="ram-bar"]').forEach((el) => { el.style.width = `${ramPct}%`; });
    setAll('[data-live="cpu"]', online ? `${Math.round(Number(s.server.cpu) || 0)}%` : '0%');

    setAll('[data-live="world-date"]', worldDateLabel(s));
    setAll('[data-live="world-short"]', worldShortLabel(s));
    const timeMeta = TIME_META[s.world.time] || TIME_META.day;
    setAll('[data-live="world-pill"]', `${timeMeta.label} · ${getWorldClock(s)}`);
    if (s.playit) {
      setAll('[data-live="playit-uptime"]', formatDuration(s.playit.uptimeSeconds || 0));
    }

    if (s.ram) {
      const ram = s.ram;
      const totalKnown = ram.totalKnown !== undefined ? Boolean(ram.totalKnown) : ram.totalGb !== null && ram.totalGb !== undefined;
      const availableKnown = ram.availableKnown !== undefined ? Boolean(ram.availableKnown) : ram.ok === true;
      const totalRam = totalKnown && ram.totalGb !== null && ram.totalGb !== undefined ? Number(ram.totalGb) : null;
      const availableRam = availableKnown && ram.availableGb !== null && ram.availableGb !== undefined ? Number(ram.availableGb) : null;
      const usedRam = availableKnown && ram.usedGb !== null && ram.usedGb !== undefined ? Number(ram.usedGb) : null;
      const usableRam = availableKnown && ram.usableForMcGb !== null && ram.usableForMcGb !== undefined ? Math.max(0, Number(ram.usableForMcGb)) : null;
      const swapText = Number(ram.swapTotalGb) > 0
        ? `${formatGb(Math.max(0, Number(ram.swapTotalGb) - Number(ram.swapFreeGb || 0)))} / ${formatGb(ram.swapTotalGb)} (${Number(ram.swapUsedPct || 0).toFixed(1)}%)`
        : 'Sin swap';
      setAll('[data-live="ram-total"]', formatGb(totalRam));
      setAll('[data-live="ram-available"]', formatGb(availableRam));
      setAll('[data-live="ram-used"]', formatGb(usedRam));
      setAll('[data-live="ram-usable"]', formatGb(usableRam));
      setAll('[data-live="ram-swap"]', swapText);
      const usedPct = totalRam && usedRam !== null ? clampNumber(Math.round((usedRam / totalRam) * 100), 0, 100) : 0;
      const usablePct = totalRam && usableRam !== null ? clampNumber(Math.round((usableRam / totalRam) * 100), 0, 100) : 0;
      setAll('[data-live="ram-used-pct"]', totalRam && usedRam !== null ? `${usedPct}%` : '—');
      setAll('[data-live="ram-usable-pct"]', totalRam && usableRam !== null ? `${usablePct}%` : '—');
      $$('[data-live="ram-used-bar"]').forEach((el) => { el.style.width = `${usedPct}%`; });
      $$('[data-live="ram-usable-bar"]').forEach((el) => { el.style.width = `${usablePct}%`; });
    }

    if (s.swap) {
      const sw = s.swap;
      const swTotal = sw.totalGb === null || sw.totalGb === undefined ? null : Number(sw.totalGb);
      setAll('[data-live="swap-total"]', formatGb(swTotal));
      setAll('[data-live="swap-used"]', formatGb(sw.usedGb));
      setAll('[data-live="swap-free"]', formatGb(sw.freeGb));
      setAll('[data-live="swap-pct"]', swTotal && swTotal > 0 ? `${Number(sw.usedPct || 0).toFixed(1)} %` : '—');
    }

    if (s.instances && Array.isArray(s.instances.items)) {
      $$('[data-live="instance-mem"]').forEach((el) => {
        const item = s.instances.items.find((i) => i.id === el.dataset.instanceId);
        if (!item) return;
        const running = Boolean(item.running);
        const usage = item.memUsageGb;
        el.textContent = running && usage !== null && usage !== undefined ? `· uso ${Number(usage).toFixed(1)} GB` : '';
      });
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
     Inicio de sesión del panel
     ------------------------------------------------------------------------ */
  function setAppHidden(hidden) {
    const app = $('#app');
    if (app) app.hidden = Boolean(hidden);
  }

  function hideAuthScreen() {
    const root = $('#auth-root');
    if (root) {
      root.hidden = true;
      root.innerHTML = '';
    }
    setAppHidden(false);
  }

  function showAuthScreen(message = '') {
    ui.state = null;
    const root = $('#auth-root');
    if (!root) return;
    setAppHidden(true);
    root.hidden = false;
    root.innerHTML = `
      <div class="auth-shell">
        <div class="auth-card" role="main" aria-labelledby="auth-title">
          <div class="auth-brand">
            <div class="brand-mark" aria-hidden="true">
              <svg viewBox="0 0 32 32" shape-rendering="crispEdges">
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
              </svg>
            </div>
            <div class="brand-text">
              <div class="brand-name">Bloque Central</div>
              <div class="brand-sub">Panel de Minecraft</div>
            </div>
          </div>
          <div class="auth-icon">${icon('lock')}</div>
          <h1 id="auth-title">Inicia sesión</h1>
          <p class="auth-sub">Este panel está protegido con su propio usuario y contraseña, independiente de las cuentas de Home Assistant.</p>
          ${message ? `<div class="auth-message" role="status">${icon('info')} <span>${escapeHtml(message)}</span></div>` : ''}
          <form id="auth-form" class="auth-form" novalidate autocomplete="on">
            <label class="form-label" for="auth-username">Usuario</label>
            <input class="input" id="auth-username" name="username" type="text" autocomplete="username" autocapitalize="none" spellcheck="false" placeholder="admin" required />
            <label class="form-label" for="auth-password">Contraseña</label>
            <div class="auth-password-wrap">
              <input class="input" id="auth-password" name="password" type="password" autocomplete="current-password" placeholder="Tu contraseña" required />
              <button type="button" class="icon-btn subtle auth-eye" id="auth-toggle-password" aria-label="Mostrar contraseña" title="Mostrar contraseña">${icon('eye')}</button>
            </div>
            <div id="auth-totp-wrap" ${api && api.totpEnabled ? '' : 'hidden'}>
              <label class="form-label" for="auth-totp">Código de verificación (2FA)</label>
              <input class="input" id="auth-totp" name="totp" type="text" inputmode="numeric" maxlength="6" autocomplete="one-time-code" placeholder="123456" />
            </div>
            <p class="auth-error" id="auth-error" role="alert" hidden></p>
            <button type="submit" class="btn btn-primary auth-submit" id="auth-submit">${icon('log-in')} Entrar</button>
          </form>
          <p class="auth-hint">${icon('info')} <span>¿Primera vez? La contraseña inicial aparece en la pestaña <strong>Registro</strong> del add-on. Puedes cambiarla en <strong>Configuración → panel_password</strong>. La sesión caduca a las 12 horas o al reiniciar el add-on.</span></p>
        </div>
      </div>`;

    const form = $('#auth-form', root);
    const usernameInput = $('#auth-username', root);
    const passwordInput = $('#auth-password', root);
    const totpWrap = $('#auth-totp-wrap', root);
    const totpInput = $('#auth-totp', root);
    const error = $('#auth-error', root);
    const submitBtn = $('#auth-submit', root);
    const toggleBtn = $('#auth-toggle-password', root);

    const showError = (text) => {
      error.textContent = text;
      error.hidden = false;
    };

    if (toggleBtn) {
      toggleBtn.addEventListener('click', () => {
        const visible = passwordInput.type === 'text';
        passwordInput.type = visible ? 'password' : 'text';
        toggleBtn.title = visible ? 'Mostrar contraseña' : 'Ocultar contraseña';
        toggleBtn.setAttribute('aria-label', toggleBtn.title);
      });
    }

    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      if (submitBtn.disabled) return;
      const username = usernameInput.value.trim();
      const password = passwordInput.value;
      if (!username || !password) {
        showError('Escribe tu usuario y tu contraseña.');
        (username ? passwordInput : usernameInput).focus();
        return;
      }
      if (!api || typeof api.login !== 'function') {
        showError('El inicio de sesión no está disponible en este momento.');
        return;
      }
      error.hidden = true;
      submitBtn.disabled = true;
      const original = submitBtn.innerHTML;
      submitBtn.innerHTML = `${icon('loader', 'spin')} Entrando…`;
      try {
        const totpCode = totpInput ? totpInput.value.trim() : '';
        if (totpWrap && !totpWrap.hidden && !totpCode) {
          showError('Escribe el código de 6 dígitos de tu app de autenticación.');
          totpInput.focus();
          submitBtn.innerHTML = original;
          submitBtn.disabled = false;
          return;
        }
        await api.login(username, password, totpCode);
        ui.authEnabled = Boolean(api.authEnabled);
        const loginState = typeof api.getState === 'function' ? api.getState() : null;
        if (loginState) applySessionFromState(loginState);
        ui.authUser = api.authUser || username;
        ui.authRole = api.authRole || ui.authRole || '';
        ui.authRoleLabel = api.authRoleLabel || ROLE_LABELS[ui.authRole] || '';
        ui.authPermissions = Array.isArray(api.authPermissions) ? api.authPermissions.slice() : ui.authPermissions;
        ui.totpEnabled = Boolean(api.totpEnabled);
        hideAuthScreen();
        if (!panelStarted) startPanel(api);
        else if (ui.state) {
          updateChrome(ui.state);
          updateTopbarMeta();
          renderActiveView();
        }
        showToast('Sesión iniciada', 'success');
      } catch (err) {
        if (err && (err.totpRequired || (err.data && err.data.totpRequired))) {
          if (totpWrap) totpWrap.hidden = false;
          ui.totpEnabled = true;
          api.totpEnabled = true;
          if (totpInput) { totpInput.value = ''; totpInput.focus(); }
        }
        showError(err && err.message ? err.message : 'No se pudo iniciar sesión. Inténtalo de nuevo.');
        passwordInput.value = '';
        if (!(err && (err.totpRequired || (err.data && err.data.totpRequired))) && passwordInput) passwordInput.focus();
        submitBtn.innerHTML = original;
        submitBtn.disabled = false;
      }
    });

    if (usernameInput) usernameInput.focus({ preventScroll: true });
  }

  async function handleLogout() {
    if (actionLock || !api || typeof api.logout !== 'function') return;
    actionLock = true;
    try {
      await api.logout();
    } catch (_) {
      // Aunque falle la petición, ocultamos el panel y pedimos credenciales.
    } finally {
      actionLock = false;
    }
    closeModal(true);
    ui.drafts = Object.create(null);
    ui.publicAnnouncementImage = null;
    showAuthScreen('Has cerrado sesión. Vuelve a iniciar sesión para entrar.');
  }

  /* ------------------------------------------------------------------------
     Apagado suave + devolución al mundo original
     ------------------------------------------------------------------------ */
  function softDefaultText(destName) {
    return `El servidor principal se apaga. Te llevamos a «${destName}»…`;
  }

  function maintenanceIconMarkup(url) {
    return url
      ? `<img src="${escapeHtml(url)}" alt="Icono de mantenimiento" />`
      : SERVER_ICON_FALLBACK_SVG;
  }

  function renderMaintenanceEditor(prefix, prefs, currentIconUrl) {
    const m1 = prefs && typeof prefs.message1 === 'string' && prefs.message1 ? prefs.message1 : '§c§lMANTENIMIENTO';
    const m2 = prefs && typeof prefs.message2 === 'string' ? prefs.message2 : '§7Entra y te llevamos al mundo de espera';
    const customUrl = prefs && prefs.iconBase64 ? `data:image/png;base64,${prefs.iconBase64}` : null;
    const previewIcon = customUrl || currentIconUrl || null;
    const plain1 = stripMinecraftColors(m1) || 'MANTENIMIENTO';
    const plain2 = stripMinecraftColors(m2);
    return `
      <div class="maintenance-fields">
        <div class="profile-icon-row maintenance-icon-row">
          <div class="profile-icon-preview maintenance-icon-preview" id="${prefix}-icon-preview">${maintenanceIconMarkup(previewIcon)}</div>
          <div class="profile-icon-controls">
            <span class="form-label">Icono de mantenimiento (opcional)</span>
            <div class="profile-icon-buttons">
              <button type="button" class="btn btn-ghost btn-sm" id="${prefix}-icon-pick">${icon('upload')} Elegir icono</button>
              <button type="button" class="btn btn-ghost btn-sm" id="${prefix}-icon-remove">${icon('trash')} Quitar icono</button>
            </div>
            <input type="file" id="${prefix}-icon-input" accept="image/png,image/jpeg,image/webp" hidden />
            <p class="form-hint" id="${prefix}-icon-status">Opcional (64×64). Si no eliges uno, se usa el icono actual del servidor.</p>
          </div>
        </div>
        <label class="form-label" for="${prefix}-line1">Mensaje de mantenimiento · línea 1</label>
        <input class="input" id="${prefix}-line1" type="text" maxlength="60" value="${escapeHtml(m1)}" placeholder="§c§lMANTENIMIENTO" spellcheck="false" />
        <label class="form-label" for="${prefix}-line2">Línea 2 (opcional)</label>
        <input class="input" id="${prefix}-line2" type="text" maxlength="60" value="${escapeHtml(m2)}" placeholder="§7Entra y te llevamos al mundo de espera" spellcheck="false" />
        <p class="form-hint">Puedes usar colores de Minecraft con <code>§</code> (por ejemplo <code>§c§lMANTENIMIENTO</code>). Se muestra en la lista de servidores de la dirección original durante el Apagado Suave; al entrar, el jugador pasa al mundo de espera.</p>
        <div class="maintenance-preview" aria-hidden="true">
          <div class="maintenance-preview-icon" id="${prefix}-preview-icon">${maintenanceIconMarkup(previewIcon)}</div>
          <div class="maintenance-preview-text">
            <strong>Bloque Central</strong>
            <span id="${prefix}-preview-line1">${escapeHtml(plain1)}</span>
            <span id="${prefix}-preview-line2"${plain2 ? '' : ' hidden'}>${escapeHtml(plain2)}</span>
          </div>
          <span class="maintenance-preview-status">Mantenimiento</span>
        </div>
      </div>`;
  }

  function bindMaintenanceEditor(root, prefix, prefs, currentIconUrl, showError) {
    const initialCustom = prefs && prefs.iconBase64 ? `data:image/png;base64,${prefs.iconBase64}` : null;
    const fallbackIcon = currentIconUrl || null;
    let iconChange = { type: 'keep', dataUrl: null };
    const line1 = $(`#${prefix}-line1`, root);
    const line2 = $(`#${prefix}-line2`, root);
    const iconPreview = $(`#${prefix}-icon-preview`, root);
    const previewIcon = $(`#${prefix}-preview-icon`, root);
    const preview1 = $(`#${prefix}-preview-line1`, root);
    const preview2 = $(`#${prefix}-preview-line2`, root);
    const pickBtn = $(`#${prefix}-icon-pick`, root);
    const removeBtn = $(`#${prefix}-icon-remove`, root);
    const fileInput = $(`#${prefix}-icon-input`, root);
    const iconStatus = $(`#${prefix}-icon-status`, root);
    const defaultStatus = 'Opcional (64×64). Si no eliges uno, se usa el icono actual del servidor.';

    const currentIcon = () => {
      if (iconChange.type === 'write') return iconChange.dataUrl;
      if (iconChange.type === 'remove') return fallbackIcon;
      return initialCustom || fallbackIcon;
    };
    const updateIcon = () => {
      const markup = maintenanceIconMarkup(currentIcon());
      iconPreview.innerHTML = markup;
      previewIcon.innerHTML = markup;
      removeBtn.disabled = iconChange.type === 'remove' || (!initialCustom && iconChange.type !== 'write');
    };
    const updatePreview = () => {
      preview1.textContent = stripMinecraftColors(line1.value) || 'MANTENIMIENTO';
      const second = stripMinecraftColors(line2.value);
      preview2.textContent = second;
      preview2.hidden = !second;
    };

    updateIcon();
    line1.addEventListener('input', updatePreview);
    line2.addEventListener('input', updatePreview);
    pickBtn.addEventListener('click', () => {
      if (!pickBtn.disabled) fileInput.click();
    });
    fileInput.addEventListener('change', async () => {
      const file = fileInput.files && fileInput.files[0];
      fileInput.value = '';
      if (!file) return;
      pickBtn.disabled = true;
      iconStatus.textContent = 'Procesando imagen…';
      try {
        const dataUrl = await resizeImageFileToPng(file, 64);
        iconChange = { type: 'write', dataUrl };
        updateIcon();
        iconStatus.textContent = `${file.name} · se usará como icono de mantenimiento (64×64).`;
        if (typeof showError === 'function') {
          const errEl = root.querySelector('[data-error], #announce-error, #server-profile-error');
          if (errEl) errEl.hidden = true;
        }
      } catch (err) {
        if (typeof showError === 'function') showError(err && err.message ? err.message : 'No se pudo procesar la imagen.');
        iconStatus.textContent = defaultStatus;
      } finally {
        pickBtn.disabled = false;
        updateIcon();
      }
    });
    removeBtn.addEventListener('click', () => {
      if (removeBtn.disabled) return;
      iconChange = { type: 'remove', dataUrl: null };
      updateIcon();
      iconStatus.textContent = 'Se usará el icono actual del servidor (o el predeterminado) si existe.';
    });

    return {
      getPayload() {
        const payload = { message1: line1.value.trim(), message2: line2.value.trim() };
        if (iconChange.type === 'write' && iconChange.dataUrl) payload.iconBase64 = iconChange.dataUrl.split(',')[1];
        else if (iconChange.type === 'remove') payload.removeIcon = true;
        return payload;
      },
    };
  }

  function runSoftShutdownFlow(payload) {
    runProgressFlow({
      runningTitle: 'Apagado suave en curso',
      subtitle: 'Preparando el mundo destino, avisando con la barra de jefe y apagando el servidor principal…',
      successTitle: 'Apagado suave completado',
      successSubtitle: 'El servidor principal está apagado y los jugadores están en el mundo destino.',
      successNote: 'Usa «Devolver a todos» cuando quieras traerlos de vuelta.',
      errorTitle: 'No se pudo completar el apagado suave',
      successToast: 'Apagado suave completado',
      errorToast: 'Falló el apagado suave',
      fallbackSteps: SOFT_SHUTDOWN_FALLBACK_STEPS,
      execute: (onStep) => api.startSoftShutdown(payload, onStep),
    });
  }

  function runSoftReturnFlow(payload) {
    runProgressFlow({
      runningTitle: 'Devolviendo a todos al mundo original',
      subtitle: 'Iniciando el servidor principal, avisando en el mundo destino y transfiriendo a los jugadores…',
      successTitle: 'Todos de vuelta en el mundo original',
      successSubtitle: 'El servidor principal está en línea y los jugadores han sido devueltos.',
      successNote: 'El mundo destino sigue disponible en la pestaña Instancias.',
      errorTitle: 'No se pudo completar la devolución',
      successToast: 'Jugadores devueltos al mundo original',
      errorToast: 'Falló la devolución al mundo original',
      fallbackSteps: SOFT_RETURN_FALLBACK_STEPS,
      execute: (onStep) => api.startSoftReturn(payload, onStep),
    });
  }

  async function openSoftShutdownModal() {
    if (!ui.state || actionLock) return;
    if (ui.state.server.state !== 'online') {
      showToast('El servidor principal no está en línea en este momento.', 'error');
      return;
    }
    let options = null;
    try {
      options = await api.softOptions();
    } catch (err) {
      showToast(err && err.message ? err.message : 'No se pudieron cargar los mundos destino.', 'error');
      return;
    }
    const destinations = (options && Array.isArray(options.destinations)) ? options.destinations : [];
    if (!destinations.length) {
      openConfirm({
        tone: 'gold',
        iconName: 'server',
        title: 'No hay mundo destino',
        message: 'Para hacer un apagado suave necesitas al menos una <strong>instancia secundaria</strong> (otro mundo en otro puerto) que reciba a los jugadores. Créala primero en la pestaña Instancias.',
        confirmText: 'Ir a Instancias',
        cancelText: 'Cerrar',
        onConfirm: () => { switchView('instances'); },
      });
      return;
    }
    const targetFor = (dest) => dest.transferTarget || dest.lanTarget || { host: '', port: dest.port, source: 'lan' };
    const first = destinations[0];
    const initialTarget = targetFor(first);
    const initialText = softDefaultText(first.name);
    const html = `
      <div class="modal-backdrop">
        <div class="modal modal-md" role="dialog" aria-modal="true" aria-labelledby="soft-shutdown-title">
          <button type="button" class="modal-x" data-close aria-label="Cerrar">${icon('x')}</button>
          <div class="modal-icon tone-gold">${icon('power')}</div>
          <h3 id="soft-shutdown-title">Apagado suave del servidor principal</h3>
          <p>Los jugadores serán avisados con una <strong>barra de jefe</strong> y transferidos automáticamente a otro mundo. Después el servidor principal se apagará sin reiniciarse; podrás devolverlos cuando quieras.</p>
          <form class="modal-form" id="soft-shutdown-form" novalidate autocomplete="off">
            <label class="form-label" for="soft-dest-select">Mundo destino (instancia secundaria)</label>
            <select class="input" id="soft-dest-select">
              ${destinations.map((d) => `<option value="${escapeHtml(d.id)}">${escapeHtml(d.name)} · puerto ${escapeHtml(String(d.port))} · ${d.running ? 'en línea' : 'detenida'}</option>`).join('')}
            </select>
            <p class="form-hint soft-target-hint" id="soft-target-hint"></p>
            <div class="instance-form-row">
              <div>
                <label class="form-label" for="soft-dest-host">Host de destino</label>
                <input class="input" id="soft-dest-host" type="text" value="${escapeHtml(String(initialTarget.host || ''))}" placeholder="dominio.playit.gg o IP" spellcheck="false" autocomplete="off" />
              </div>
              <div>
                <label class="form-label" for="soft-dest-port">Puerto de destino</label>
                <input class="input" id="soft-dest-port" type="number" min="1" max="65535" value="${escapeHtml(String(initialTarget.port || first.port))}" />
              </div>
            </div>
            <p class="form-hint">Los jugadores se conectan a esta dirección con <code>/transfer</code>. Para jugadores que entran por playit.gg debe ser el dominio del túnel de la instancia destino (los túneles Minecraft Java usan el puerto 25565).</p>
            <label class="form-label" for="soft-bossbar-text">Anuncio en barra de jefe</label>
            <input class="input" id="soft-bossbar-text" type="text" maxlength="160" value="${escapeHtml(initialText)}" placeholder="Mensaje para los jugadores" />
            <div class="char-count" id="soft-bossbar-count">${initialText.length} / 160</div>
            <div class="instance-form-row">
              <div>
                <label class="form-label" for="soft-bossbar-color">Color de la barra</label>
                <select class="input" id="soft-bossbar-color">
                  ${BOSSBAR_COLORS.map((c) => `<option value="${c.value}"${c.value === 'yellow' ? ' selected' : ''}>${c.label}</option>`).join('')}
                </select>
              </div>
              <div>
                <label class="form-label" for="soft-delay">Aviso antes de transferir</label>
                <select class="input" id="soft-delay">
                  ${delayOptionsHtml(5)}
                </select>
              </div>
            </div>
            ${renderMaintenanceEditor('soft-maint', options.maintenance, ui.state.server.iconUrl)}
            <label class="protect-check">
              <input type="checkbox" id="soft-confirm-check" />
              <span>Entiendo que el servidor principal se apagará, la dirección original mostrará el mensaje de mantenimiento y los jugadores serán transferidos al mundo destino.</span>
            </label>
            <p class="form-error" data-error role="alert" hidden></p>
            <div class="modal-actions">
              <button type="button" class="btn btn-ghost" data-close>Cancelar</button>
              <button type="submit" class="btn btn-warn" id="soft-shutdown-submit">${icon('power')} Apagar y transferir</button>
            </div>
          </form>
        </div>
      </div>`;

    const root = openModal(html, { dismissible: true });
    const form = $('#soft-shutdown-form', root);
    const select = $('#soft-dest-select', root);
    const hostInput = $('#soft-dest-host', root);
    const portInput = $('#soft-dest-port', root);
    const hint = $('#soft-target-hint', root);
    const bossInput = $('#soft-bossbar-text', root);
    const bossCount = $('#soft-bossbar-count', root);
    const colorSelect = $('#soft-bossbar-color', root);
    const delaySelect = $('#soft-delay', root);
    const confirmCheck = $('#soft-confirm-check', root);
    const error = form.querySelector('[data-error]');
    const maintEditor = bindMaintenanceEditor(root, 'soft-maint', options.maintenance, ui.state.server.iconUrl, (msg) => {
      error.textContent = msg;
      error.hidden = false;
    });
    let currentDefaultText = initialText;

    const updateTargetFields = (dest) => {
      const target = targetFor(dest);
      hostInput.value = target.host || '';
      portInput.value = String(target.port || dest.port || '');
      if (dest.transferTarget) {
        hint.className = 'form-hint soft-target-hint is-ok';
        hint.innerHTML = `${icon('check')} <span>Túnel de playit detectado para el puerto ${escapeHtml(String(dest.port))}: <code>${escapeHtml(String(dest.transferTarget.host))}</code>${Number(dest.transferTarget.port) !== 25565 ? ` · puerto ${escapeHtml(String(dest.transferTarget.port))}` : ''}.</span>`;
      } else {
        hint.className = 'form-hint soft-target-hint is-warn';
        hint.innerHTML = `${icon('alert')} <span>Sin túnel de playit activo para el puerto ${escapeHtml(String(dest.port))}. Se usará la dirección LAN; los jugadores remotos no podrán entrar salvo que escribas aquí el dominio y puerto públicos.</span>`;
      }
    };
    updateTargetFields(first);

    select.addEventListener('change', () => {
      const dest = destinations[select.selectedIndex] || destinations[0];
      updateTargetFields(dest);
      const newDefault = softDefaultText(dest.name);
      if (!bossInput.value.trim() || bossInput.value.trim() === currentDefaultText) {
        bossInput.value = newDefault;
        bossCount.textContent = `${newDefault.length} / 160`;
        bossCount.classList.toggle('is-near', newDefault.length >= 140);
      }
      currentDefaultText = newDefault;
      error.hidden = true;
    });
    bossInput.addEventListener('input', () => {
      bossCount.textContent = `${bossInput.value.length} / 160`;
      bossCount.classList.toggle('is-near', bossInput.value.length >= 140);
      error.hidden = true;
    });

    form.addEventListener('submit', (event) => {
      event.preventDefault();
      error.hidden = true;
      const dest = destinations[select.selectedIndex] || destinations[0];
      const host = hostInput.value.trim();
      const port = Number(portInput.value);
      const text = bossInput.value.trim();
      if (!host || /[\s/]/.test(host)) {
        error.textContent = 'Escribe un host de destino válido (sin espacios ni barras).';
        error.hidden = false;
        hostInput.focus();
        return;
      }
      if (!Number.isInteger(port) || port < 1 || port > 65535) {
        error.textContent = 'El puerto de destino debe estar entre 1 y 65535.';
        error.hidden = false;
        portInput.focus();
        return;
      }
      if (!text) {
        error.textContent = 'Escribe un mensaje para la barra de jefe.';
        error.hidden = false;
        bossInput.focus();
        return;
      }
      if (!confirmCheck.checked) {
        error.textContent = 'Marca la casilla para confirmar el apagado suave.';
        error.hidden = false;
        confirmCheck.focus();
        return;
      }
      const maint = maintEditor.getPayload();
      if (!maint.message1) {
        error.textContent = 'Escribe la primera línea del mensaje de mantenimiento.';
        error.hidden = false;
        const firstLine = root.querySelector('#soft-maint-line1');
        if (firstLine) firstLine.focus();
        return;
      }
      closeModal();
      runSoftShutdownFlow({
        destinationId: dest.id,
        destinationHost: host,
        destinationPort: port,
        bossbarText: text,
        bossbarColor: colorSelect.value || 'yellow',
        delaySeconds: Number(delaySelect.value) || 5,
        maintenanceMessage1: maint.message1,
        maintenanceMessage2: maint.message2,
        maintenanceIconBase64: maint.iconBase64 || null,
        maintenanceRemoveIcon: Boolean(maint.removeIcon),
      });
    });
  }

  function openSoftReturnModal() {
    if (!ui.state || actionLock) return;
    const soft = ui.state.soft || {};
    if (!soft.active) {
      showToast('No hay ningún apagado suave activo.', 'error');
      return;
    }
    const destName = soft.destinationName || 'el mundo alternativo';
    const defaultText = `El mundo original está listo. Te devolvemos desde «${destName}»…`;
    const primaryTarget = soft.primaryTarget || {};
    const targetLabel = primaryTarget.host ? `${primaryTarget.host}${primaryTarget.port ? `:${primaryTarget.port}` : ''}` : 'el mundo original';
    const html = `
      <div class="modal-backdrop">
        <div class="modal modal-md" role="dialog" aria-modal="true" aria-labelledby="soft-return-title">
          <button type="button" class="modal-x" data-close aria-label="Cerrar">${icon('x')}</button>
          <div class="modal-icon tone-green">${icon('rotate')}</div>
          <h3 id="soft-return-title">Devolver a todos al mundo original</h3>
          <p>Se iniciará el servidor principal (<strong>${escapeHtml(soft.primaryName || 'mc-server')}</strong>), se avisará en <strong>«${escapeHtml(destName)}»</strong> con una barra de jefe y se transferirán todos los jugadores de vuelta a <code>${escapeHtml(targetLabel)}</code>.</p>
          <form class="modal-form" id="soft-return-form" novalidate autocomplete="off">
            <label class="form-label" for="soft-return-bossbar">Anuncio en barra de jefe (en el mundo destino)</label>
            <input class="input" id="soft-return-bossbar" type="text" maxlength="160" value="${escapeHtml(defaultText)}" />
            <div class="char-count" id="soft-return-count">${defaultText.length} / 160</div>
            <div class="instance-form-row">
              <div>
                <label class="form-label" for="soft-return-color">Color de la barra</label>
                <select class="input" id="soft-return-color">
                  ${BOSSBAR_COLORS.map((c) => `<option value="${c.value}"${c.value === 'green' ? ' selected' : ''}>${c.label}</option>`).join('')}
                </select>
              </div>
              <div>
                <label class="form-label" for="soft-return-delay">Aviso antes de transferir</label>
                <select class="input" id="soft-return-delay">
                  ${delayOptionsHtml(5)}
                </select>
              </div>
            </div>
            <p class="form-error" data-error role="alert" hidden></p>
            <div class="modal-actions">
              <button type="button" class="btn btn-ghost" data-close>Cancelar</button>
              <button type="submit" class="btn btn-primary" id="soft-return-submit">${icon('rotate')} Iniciar y devolver</button>
            </div>
          </form>
        </div>
      </div>`;

    const root = openModal(html, { dismissible: true });
    const form = $('#soft-return-form', root);
    const bossInput = $('#soft-return-bossbar', root);
    const count = $('#soft-return-count', root);
    const colorSelect = $('#soft-return-color', root);
    const delaySelect = $('#soft-return-delay', root);
    const error = form.querySelector('[data-error]');

    bossInput.addEventListener('input', () => {
      count.textContent = `${bossInput.value.length} / 160`;
      count.classList.toggle('is-near', bossInput.value.length >= 140);
      error.hidden = true;
    });
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      error.hidden = true;
      const text = bossInput.value.trim();
      if (!text) {
        error.textContent = 'Escribe un mensaje para la barra de jefe.';
        error.hidden = false;
        bossInput.focus();
        return;
      }
      closeModal();
      runSoftReturnFlow({
        bossbarText: text,
        bossbarColor: colorSelect.value || 'yellow',
        delaySeconds: Number(delaySelect.value) || 4,
      });
    });
  }

  async function openMaintenanceModal() {
    if (!ui.state || actionLock) return;
    let options = null;
    try {
      options = await api.softOptions();
    } catch (err) {
      showToast(err && err.message ? err.message : 'No se pudo cargar el mensaje de mantenimiento.', 'error');
      return;
    }
    const prefs = (options && options.maintenance) || {};
    const html = `
      <div class="modal-backdrop">
        <div class="modal modal-md" role="dialog" aria-modal="true" aria-labelledby="maintenance-title">
          <button type="button" class="modal-x" data-close aria-label="Cerrar">${icon('x')}</button>
          <div class="modal-icon tone-gold">${icon('monitor')}</div>
          <h3 id="maintenance-title">Mensaje de mantenimiento</h3>
          <p>Este mensaje se muestra en la lista de servidores de la <strong>dirección original</strong> mientras el servidor principal está en Apagado Suave. Al intentar entrar, el jugador es redirigido al mundo de espera. Los cambios se aplican al instante.</p>
          <form class="modal-form" id="maintenance-form" novalidate autocomplete="off">
            ${renderMaintenanceEditor('maint-edit', prefs, ui.state.server.iconUrl)}
            <p class="form-error" data-error role="alert" hidden></p>
            <div class="modal-actions">
              <button type="button" class="btn btn-ghost" data-close>Cancelar</button>
              <button type="submit" class="btn btn-primary" id="maintenance-save-btn">${icon('save')} Guardar mensaje</button>
            </div>
          </form>
        </div>
      </div>`;

    const root = openModal(html, { dismissible: true });
    const form = $('#maintenance-form', root);
    const error = form.querySelector('[data-error]');
    const submitBtn = $('#maintenance-save-btn', root);
    const showError = (msg) => {
      error.textContent = msg;
      error.hidden = false;
    };
    const editor = bindMaintenanceEditor(root, 'maint-edit', prefs, ui.state.server.iconUrl, showError);

    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      error.hidden = true;
      const payload = editor.getPayload();
      if (!payload.message1) {
        showError('Escribe la primera línea del mensaje de mantenimiento.');
        root.querySelector('#maint-edit-line1')?.focus();
        return;
      }
      if (actionLock) return;
      const original = submitBtn.innerHTML;
      submitBtn.disabled = true;
      submitBtn.innerHTML = `${icon('loader', 'spin')} Guardando…`;
      try {
        await api.updateMaintenance(payload);
        closeModal();
        showToast('Mensaje de mantenimiento actualizado', 'success');
      } catch (err) {
        showError(err && err.message ? err.message : 'No se pudo guardar el mensaje de mantenimiento.');
        submitBtn.innerHTML = original;
        submitBtn.disabled = false;
      }
    });
  }

  /* ------------------------------------------------------------------------
     Reinicio seguro + datapacks
     ------------------------------------------------------------------------ */
  function formatBytes(value) {
    const n = Number(value) || 0;
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    return `${(n / (1024 * 1024)).toFixed(1)} MB`;
  }

  function readFileAsBase64(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => {
        const result = String(reader.result || '');
        resolve(result.includes(',') ? result.split(',', 2)[1] : result);
      };
      reader.onerror = () => reject(new Error('No se pudo leer el archivo.'));
      reader.readAsDataURL(file);
    });
  }

  function runSafeRestartFlow(payload) {
    runProgressFlow({
      runningTitle: 'Reinicio seguro en curso',
      subtitle: 'Los jugadores esperan en el mundo de espera mientras se reinicia y comprueba el servidor principal…',
      successTitle: 'Reinicio seguro completado',
      successSubtitle: 'Mods y datapacks comprobados sin errores. Todos vuelven al mundo original.',
      successNote: 'Los jugadores han sido devueltos automáticamente al mundo original.',
      errorTitle: 'El reinicio seguro se detuvo',
      successToast: 'Reinicio seguro completado',
      errorToast: 'El reinicio seguro necesita atención',
      fallbackSteps: SOFT_RESTART_FALLBACK_STEPS,
      execute: (onStep) => api.startSafeRestart(payload, onStep),
    });
  }

  function handleRestartClick() {
    if (!ui.state || ui.state.server.state !== 'online' || actionLock) return;
    openSafeRestartModal();
  }

  async function openSafeRestartModal(preset = {}) {
    if (!ui.state || actionLock) return;
    if (ui.state.server.state !== 'online') {
      showToast('El servidor principal no está en línea en este momento.', 'error');
      return;
    }
    let options = null;
    try {
      options = await api.softOptions();
    } catch (err) {
      showToast(err && err.message ? err.message : 'No se pudieron cargar los mundos de espera.', 'error');
      return;
    }
    const destinations = (options && Array.isArray(options.destinations)) ? options.destinations : [];
    if (!destinations.length) {
      if (preset && preset.fromDatapack) {
        openConfirm({
          tone: 'warn',
          iconName: 'rotate',
          title: preset.confirmTitle || 'Reiniciar para aplicar los datapacks',
          message: preset.confirmMessage || 'No hay ninguna instancia de espera creada, así que el reinicio normal desconectará a los jugadores unos segundos. Para que esperen en otro mundo, crea una instancia secundaria en <strong>Instancias</strong>.',
          confirmText: 'Reiniciar ahora',
          cancelText: 'Más tarde',
          onConfirm: runRestartFlow,
        });
      } else {
        openRestartConfirm();
      }
      return;
    }
    const targetFor = (dest) => dest.transferTarget || dest.lanTarget || { host: '', port: dest.port, source: 'lan' };
    const first = destinations[0];
    const initialTarget = targetFor(first);
    const initialText = preset.bossbarText || `Reinicio del servidor: te llevamos a «${first.name}» mientras se aplican los cambios…`;
    const html = `
      <div class="modal-backdrop">
        <div class="modal modal-md" role="dialog" aria-modal="true" aria-labelledby="safe-restart-title">
          <button type="button" class="modal-x" data-close aria-label="Cerrar">${icon('x')}</button>
          <div class="modal-icon tone-gold">${icon('rotate')}</div>
          <h3 id="safe-restart-title">Reinicio seguro del servidor</h3>
          <p>${preset.reason ? `<strong>${escapeHtml(preset.reason)}.</strong> ` : ''}Los jugadores serán avisados con una <strong>barra de jefe</strong> y transferidos al mundo de espera. Después se reiniciará el servidor principal, se comprobará que los mods y datapacks estén instalados y sin errores, y si todo está bien volverán automáticamente al mundo original.</p>
          <form class="modal-form" id="safe-restart-form" novalidate autocomplete="off">
            <label class="form-label" for="safe-restart-dest">Mundo de espera</label>
            <select class="input" id="safe-restart-dest">
              ${destinations.map((d) => `<option value="${escapeHtml(d.id)}">${escapeHtml(d.name)} · puerto ${escapeHtml(String(d.port))} · ${d.running ? 'en línea' : 'detenida'}</option>`).join('')}
            </select>
            <p class="form-hint soft-target-hint" id="safe-restart-target-hint"></p>
            <div class="instance-form-row">
              <div>
                <label class="form-label" for="safe-restart-host">Host de destino</label>
                <input class="input" id="safe-restart-host" type="text" value="${escapeHtml(String(initialTarget.host || ''))}" placeholder="dominio.playit.gg o IP" spellcheck="false" autocomplete="off" />
              </div>
              <div>
                <label class="form-label" for="safe-restart-port">Puerto de destino</label>
                <input class="input" id="safe-restart-port" type="number" min="1" max="65535" value="${escapeHtml(String(initialTarget.port || first.port))}" />
              </div>
            </div>
            <label class="form-label" for="safe-restart-bossbar">Anuncio en barra de jefe</label>
            <input class="input" id="safe-restart-bossbar" type="text" maxlength="160" value="${escapeHtml(initialText)}" />
            <div class="char-count" id="safe-restart-count">${initialText.length} / 160</div>
            <div class="instance-form-row">
              <div>
                <label class="form-label" for="safe-restart-color">Color de la barra</label>
                <select class="input" id="safe-restart-color">
                  ${BOSSBAR_COLORS.map((c) => `<option value="${c.value}"${c.value === 'yellow' ? ' selected' : ''}>${c.label}</option>`).join('')}
                </select>
              </div>
              <div>
                <label class="form-label" for="safe-restart-delay">Aviso antes de transferir</label>
                <select class="input" id="safe-restart-delay">
                  ${delayOptionsHtml(5)}
                </select>
              </div>
            </div>
            <p class="form-hint">Mientras el servidor principal se reinicia, la dirección original mostrará el mensaje de mantenimiento configurado y redirigirá al mundo de espera. Si la comprobación de mods o datapacks falla, los jugadores se quedan en el mundo de espera y podrás devolverlos a mano.</p>
            <label class="protect-check">
              <input type="checkbox" id="safe-restart-confirm" />
              <span>Entiendo que el servidor se reiniciará y los jugadores esperarán en el mundo destino.</span>
            </label>
            <p class="form-error" data-error role="alert" hidden></p>
            <div class="modal-actions">
              <button type="button" class="btn btn-ghost" data-close>Cancelar</button>
              <button type="submit" class="btn btn-warn" id="safe-restart-submit">${icon('rotate')} Reiniciar con espera</button>
            </div>
          </form>
        </div>
      </div>`;

    const root = openModal(html, { dismissible: true });
    const form = $('#safe-restart-form', root);
    const select = $('#safe-restart-dest', root);
    const hostInput = $('#safe-restart-host', root);
    const portInput = $('#safe-restart-port', root);
    const hint = $('#safe-restart-target-hint', root);
    const bossInput = $('#safe-restart-bossbar', root);
    const bossCount = $('#safe-restart-count', root);
    const colorSelect = $('#safe-restart-color', root);
    const delaySelect = $('#safe-restart-delay', root);
    const confirmCheck = $('#safe-restart-confirm', root);
    const error = form.querySelector('[data-error]');
    let currentDefaultText = initialText;

    const updateTargetFields = (dest) => {
      const target = targetFor(dest);
      hostInput.value = target.host || '';
      portInput.value = String(target.port || dest.port || '');
      if (dest.transferTarget) {
        hint.className = 'form-hint soft-target-hint is-ok';
        hint.innerHTML = `${icon('check')} <span>Túnel de playit detectado para el puerto ${escapeHtml(String(dest.port))}: <code>${escapeHtml(String(dest.transferTarget.host))}</code>${Number(dest.transferTarget.port) !== 25565 ? ` · puerto ${escapeHtml(String(dest.transferTarget.port))}` : ''}.</span>`;
      } else {
        hint.className = 'form-hint soft-target-hint is-warn';
        hint.innerHTML = `${icon('alert')} <span>Sin túnel de playit activo para el puerto ${escapeHtml(String(dest.port))}. Se usará la dirección LAN; los jugadores remotos no podrán entrar salvo que escribas aquí el dominio y puerto públicos.</span>`;
      }
    };
    updateTargetFields(first);
    select.addEventListener('change', () => {
      const dest = destinations[select.selectedIndex] || destinations[0];
      updateTargetFields(dest);
      const newDefault = `Reinicio del servidor: te llevamos a «${dest.name}» mientras se aplican los cambios…`;
      if (!bossInput.value.trim() || bossInput.value.trim() === currentDefaultText) {
        bossInput.value = newDefault;
        bossCount.textContent = `${newDefault.length} / 160`;
        bossCount.classList.toggle('is-near', newDefault.length >= 140);
      }
      currentDefaultText = newDefault;
      error.hidden = true;
    });
    bossInput.addEventListener('input', () => {
      bossCount.textContent = `${bossInput.value.length} / 160`;
      bossCount.classList.toggle('is-near', bossInput.value.length >= 140);
      error.hidden = true;
    });
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      error.hidden = true;
      const dest = destinations[select.selectedIndex] || destinations[0];
      const host = hostInput.value.trim();
      const port = Number(portInput.value);
      const text = bossInput.value.trim();
      if (!host || /[\s/]/.test(host)) {
        error.textContent = 'Escribe un host de destino válido (sin espacios ni barras).';
        error.hidden = false;
        hostInput.focus();
        return;
      }
      if (!Number.isInteger(port) || port < 1 || port > 65535) {
        error.textContent = 'El puerto de destino debe estar entre 1 y 65535.';
        error.hidden = false;
        portInput.focus();
        return;
      }
      if (!text) {
        error.textContent = 'Escribe un mensaje para la barra de jefe.';
        error.hidden = false;
        bossInput.focus();
        return;
      }
      if (!confirmCheck.checked) {
        error.textContent = 'Marca la casilla para confirmar el reinicio seguro.';
        error.hidden = false;
        confirmCheck.focus();
        return;
      }
      closeModal();
      runSafeRestartFlow({
        destinationId: dest.id,
        destinationHost: host,
        destinationPort: port,
        bossbarText: text,
        bossbarColor: colorSelect.value || 'yellow',
        delaySeconds: Number(delaySelect.value) || 5,
      });
    });
  }

  async function openDatapacksModal(worldId = null) {
    if (!ui.state) return;
    let data = null;
    try {
      data = await api.listDatapacks(worldId || undefined);
    } catch (err) {
      showToast(err && err.message ? err.message : 'No se pudieron cargar los datapacks.', 'error');
      return;
    }
    if (!data) return;
    const worlds = Array.isArray(data.worlds) ? data.worlds : [];
    const currentWorld = data.worldId;
    const isGlobal = Boolean(data.global) || currentWorld === '__global__';
    const entries = Array.isArray(data.datapacks) ? data.datapacks : [];
    const rows = entries.length
      ? entries.map((entry) => `
          <div class="datapack-row">
            <div class="datapack-icon">${icon(entry.type === 'folder' ? 'layers' : 'hard-drive')}</div>
            <div class="datapack-info">
              <strong>${escapeHtml(entry.name)}${entry.global && !isGlobal ? ' <span class="datapack-badge">Global</span>' : ''}</strong>
              <small>${entry.type === 'folder' ? 'Carpeta' : 'ZIP'} · ${escapeHtml(formatBytes(entry.sizeBytes))}${entry.global && !isGlobal ? ' · se aplica a todos los mundos' : ''}</small>
            </div>
            ${isGlobal || !entry.global ? `<button type="button" class="btn btn-ghost btn-sm datapack-del" data-action="datapack-delete" data-world-id="${escapeHtml(String(currentWorld))}" data-name="${escapeHtml(String(entry.name))}" title="Eliminar datapack" aria-label="Eliminar datapack ${escapeHtml(String(entry.name))}">${icon('trash')}</button>` : ''}
          </div>`).join('')
      : `<div class="datapack-empty">${icon('hard-drive')} <span>${isGlobal ? 'No hay datapacks globales instalados.' : 'No hay datapacks instalados en este mundo.'}</span></div>`;
    const html = `
      <div class="modal-backdrop">
        <div class="modal modal-md" role="dialog" aria-modal="true" aria-labelledby="datapacks-title">
          <button type="button" class="modal-x" data-close aria-label="Cerrar">${icon('x')}</button>
          <div class="modal-icon tone-gold">${icon('hard-drive')}</div>
          <h3 id="datapacks-title">Datapacks</h3>
          <p>Gestiona los datapacks de cada mundo o los <strong>datapacks globales</strong>, que se copian automáticamente en todos los mundos: el activo, los guardados y las instancias secundarias.</p>
          <div class="modal-form">
            <label class="form-label" for="datapacks-world-select">Mundo</label>
            <select class="input" id="datapacks-world-select">
              ${worlds.map((w) => `<option value="${escapeHtml(String(w.id))}"${w.id === currentWorld ? ' selected' : ''}>${escapeHtml(w.name)}${w.active ? ' · activo' : ''}</option>`).join('')}
            </select>
            <div class="datapacks-upload-row">
              <input type="file" id="datapacks-file-input" accept=".zip,application/zip" hidden />
              <button type="button" class="btn btn-primary btn-sm" id="datapacks-upload-btn">${icon('upload')} Subir datapack (.zip)</button>
              <span class="form-hint" id="datapacks-upload-status">Máx. 30 MB · debe incluir <code>pack.mcmeta</code></span>
            </div>
            <div class="datapack-list">${rows}</div>
            <p class="form-hint">${isGlobal
              ? 'Estás viendo los <strong>datapacks globales</strong>: al subir o borrar uno se aplicará en todos los mundos y, en el mundo activo, con un <strong>Reinicio Seguro</strong> (los jugadores esperan en el mundo de espera mientras se comprueba que no haya errores). Si un mundo tiene un datapack local con el mismo nombre, prevalece el global.'
              : data.activeWorld
                ? 'Estás viendo el mundo activo: al subir o borrar un datapack se aplicará con un <strong>Reinicio Seguro</strong> (los jugadores esperan en el mundo de espera mientras se comprueba que no haya errores).'
                : 'Mundo guardado inactivo: los cambios se aplicarán cuando lo actives como mundo principal.'}</p>
            <p class="form-error" id="datapacks-error" role="alert" hidden></p>
            <div class="modal-actions">
              <button type="button" class="btn btn-ghost" data-close>Cerrar</button>
            </div>
          </div>
        </div>
      </div>`;

    const root = openModal(html, { dismissible: true });
    const select = $('#datapacks-world-select', root);
    const uploadBtn = $('#datapacks-upload-btn', root);
    const fileInput = $('#datapacks-file-input', root);
    const status = $('#datapacks-upload-status', root);
    const error = $('#datapacks-error', root);
    const defaultStatus = 'Máx. 30 MB · debe incluir pack.mcmeta';

    const showErr = (message) => {
      error.textContent = message;
      error.hidden = false;
    };

    select.addEventListener('change', () => {
      openDatapacksModal(select.value);
    });
    uploadBtn.addEventListener('click', () => {
      if (!uploadBtn.disabled) fileInput.click();
    });
    fileInput.addEventListener('change', async () => {
      const file = fileInput.files && fileInput.files[0];
      fileInput.value = '';
      if (!file) return;
      error.hidden = true;
      if (!/\.zip$/i.test(file.name)) {
        showErr('El datapack debe ser un archivo .zip.');
        return;
      }
      if (file.size > 30 * 1024 * 1024) {
        showErr('El datapack supera el máximo de 30 MB.');
        return;
      }
      uploadBtn.disabled = true;
      status.textContent = 'Leyendo archivo…';
      try {
        const base64 = await readFileAsBase64(file);
        status.textContent = 'Subiendo datapack…';
        const res = await api.uploadDatapack(currentWorld, file.name, base64);
        showToast(isGlobal ? `Datapack global «${file.name}» subido y aplicado a todos los mundos` : `Datapack «${file.name}» subido`, 'success');
        if (res && res.needsRestart) {
          closeModal();
          openSafeRestartModal({
            fromDatapack: true,
            reason: isGlobal ? `Aplicar el datapack global «${file.name}»` : `Aplicar el datapack «${file.name}»`,
            bossbarText: `Reinicio para aplicar el datapack «${file.name}»…`,
          });
        } else {
          openDatapacksModal(currentWorld);
        }
      } catch (err) {
        showErr(err && err.message ? err.message : 'No se pudo subir el datapack.');
        status.textContent = defaultStatus;
        uploadBtn.disabled = false;
      }
    });
  }

  function confirmDatapackDelete(worldId, name) {
    if (!ui.state || actionLock) return;
    const activeId = ui.state.worlds ? ui.state.worlds.activeId : null;
    const isGlobal = worldId === '__global__';
    const isActive = isGlobal || worldId === activeId;
    const where = isGlobal ? 'de <strong>todos los mundos</strong> (activo, guardados e instancias)' : 'del mundo';
    const when = isActive
      ? 'Al afectar al mundo activo, se aplicará con un <strong>Reinicio Seguro</strong>.'
      : 'El mundo está guardado; se aplicará cuando lo actives.';
    openConfirm({
      tone: 'danger',
      iconName: 'trash',
      title: isGlobal ? `¿Eliminar el datapack global «${name}»?` : `¿Eliminar el datapack «${name}»?`,
      message: `Se borrará <code>${escapeHtml(name)}</code> ${where}. ${when}`,
      confirmText: 'Eliminar datapack',
      cancelText: 'Cancelar',
      onConfirm: async () => {
        try {
          const res = await api.deleteDatapack(worldId, name);
          showToast(isGlobal ? `Datapack global «${name}» eliminado de todos los mundos` : `Datapack «${name}» eliminado`, 'success');
          if (res && res.needsRestart) {
            if (normalizeInstances(ui.state).items.length > 0) {
              openSafeRestartModal({
                fromDatapack: true,
                reason: isGlobal ? `Eliminar el datapack global «${name}»` : `Aplicar la eliminación de «${name}»`,
                bossbarText: 'Reinicio para aplicar los cambios en los datapacks…',
              });
            } else {
              openDatapacksModal(worldId);
            }
          } else {
            openDatapacksModal(worldId);
          }
        } catch (err) {
          showToast(err && err.message ? err.message : 'No se pudo eliminar el datapack.', 'error');
        }
      },
    });
  }

  /* ------------------------------------------------------------------------
     Resource pack del servidor
     ------------------------------------------------------------------------ */
  function formatResourcepackDate(value) {
    if (!value) return '';
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return '';
    try {
      return date.toLocaleString('es', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
    } catch (_) {
      return date.toLocaleString();
    }
  }

  async function openResourcepackModal(refresh = false) {
    if (!ui.state) return;
    let rp = null;
    try {
      rp = await api.getResourcepack(Boolean(refresh));
    } catch (err) {
      showToast(err && err.message ? err.message : 'No se pudo cargar el resource pack.', 'error');
      return;
    }
    if (!rp) return;
    const limits = rp.limits || {};
    const maxBytes = Number(limits.maxBytes) || 100 * 1024 * 1024;
    const maxPrompt = Number(limits.maxPrompt) || 200;
    const maxMb = Math.round(maxBytes / (1024 * 1024));
    const pack = rp.pack || null;
    const detected = Array.isArray(rp.detectedBaseUrls) ? rp.detectedBaseUrls : [];
    const urlMode = rp.urlMode === 'custom' ? 'custom' : 'auto';
    const hasPack = Boolean(rp.hasPack && pack);
    const appliedOk = Boolean(rp.applied && rp.applied.matches && rp.applied.url);
    const pending = hasPack && !appliedOk;
    const selectedBase = rp.baseUrl || '';
    const uploadedLabel = pack ? formatResourcepackDate(pack.uploadedAt) : '';
    const detectedOptions = detected.map((item) => (
      `<option value="${escapeHtml(String(item.url))}"${item.url === selectedBase ? ' selected' : ''}>${escapeHtml(String(item.url))}${item.active ? '' : ' · inactivo'}</option>`
    )).join('');
    const detectedHtml = detected.length
      ? `<label class="form-label" for="rp-base-url">Dominio detectado en playit.gg</label>
         <select class="input" id="rp-base-url">
           <option value=""${selectedBase ? '' : ' selected'}>Automático (usar el primero detectado)</option>
           ${detectedOptions}
         </select>`
      : `<p class="rp-warn">${icon('alert')} <span>No se detectó ningún túnel <strong>Website (HTTPS)</strong> de playit.gg apuntando a <code>127.0.0.1:18099</code>. Créalo en playit.gg (o revisa que el agente esté en línea), espera unos segundos y pulsa <strong>Actualizar detección</strong>. También puedes usar una URL personalizada.</span></p>`;
    const packCard = hasPack
      ? `<div class="datapack-icon">${icon('image')}</div>
         <div class="datapack-info">
           <strong>${escapeHtml(String(pack.filename || 'pack.zip'))}</strong>
           <small>${escapeHtml(formatBytes(Number(pack.sizeBytes) || 0))}${uploadedLabel ? ` · subido ${escapeHtml(uploadedLabel)}` : ''} · SHA-1 <code>${escapeHtml(String(pack.sha1 || '').slice(0, 12))}…</code></small>
         </div>
         <span class="rp-status ${appliedOk ? 'is-ok' : 'is-pending'}">${appliedOk ? 'Aplicado' : 'Sin aplicar'}</span>`
      : `<div class="datapack-icon">${icon('image')}</div>
         <div class="datapack-info">
           <strong>Sin resource pack subido</strong>
           <small>Sube un .zip con <code>pack.mcmeta</code> en la raíz y la carpeta <code>assets</code>.</small>
         </div>
         <span class="rp-status is-empty">Inactivo</span>`;
    const html = `
      <div class="modal-backdrop">
        <div class="modal modal-md" role="dialog" aria-modal="true" aria-labelledby="resourcepack-title">
          <button type="button" class="modal-x" data-close aria-label="Cerrar">${icon('x')}</button>
          <div class="modal-icon tone-gold">${icon('image')}</div>
          <h3 id="resourcepack-title">Resource pack del servidor</h3>
          <p>Minecraft descargará este resource pack automáticamente al unirse. El add-on sirve el archivo en una URL pública a través de tu túnel <strong>Website (HTTPS)</strong> de playit.gg; el resto del panel sigue protegido con login.</p>
          <div class="modal-form">
            <div class="rp-pack-card">${packCard}</div>
            <div class="datapacks-upload-row">
              <input type="file" id="rp-file-input" accept=".zip,application/zip" hidden />
              <button type="button" class="btn btn-primary btn-sm" id="rp-upload-btn">${icon('upload')} ${hasPack ? 'Reemplazar resource pack (.zip)' : 'Subir resource pack (.zip)'}</button>
              <span class="form-hint" id="rp-upload-status">Máx. ${maxMb} MB · debe incluir <code>pack.mcmeta</code></span>
            </div>
            <label class="form-label" for="rp-url-mode">URL de descarga</label>
            <select class="input" id="rp-url-mode">
              <option value="auto"${urlMode === 'auto' ? ' selected' : ''}>Automática · túnel Website (HTTPS) de playit.gg</option>
              <option value="custom"${urlMode === 'custom' ? ' selected' : ''}>Personalizada · escribir URL manualmente</option>
            </select>
            <div id="rp-auto-block"${urlMode === 'auto' ? '' : ' hidden'}>
              ${detectedHtml}
              <div class="rp-url-row">
                <span class="form-hint">URL pública del pack:</span>
                <button type="button" class="btn btn-ghost btn-sm" id="rp-refresh-btn">${icon('rotate')} Actualizar detección</button>
              </div>
              <code class="rp-url-preview" id="rp-url-preview">—</code>
            </div>
            <div id="rp-custom-block"${urlMode === 'custom' ? '' : ' hidden'}>
              <label class="form-label" for="rp-custom-url">URL personalizada del .zip</label>
              <input class="input" id="rp-custom-url" type="url" maxlength="600" value="${escapeHtml(String(rp.customUrl || ''))}" placeholder="https://tu-dominio.playit.gg/resourcepack/.../pack.zip" spellcheck="false" autocomplete="off" />
              <p class="form-hint">Debe apuntar directamente al archivo .zip (usa el mismo archivo subido aquí para que el SHA-1 coincida).</p>
            </div>
            <label class="protect-check rp-required-check">
              <input type="checkbox" id="rp-required"${rp.required ? ' checked' : ''} />
              <span><strong>Obligatorio para jugar</strong> (<code>require-resource-pack</code>): si el jugador rechaza el pack o falla la descarga, se le desconecta y no puede entrar. Solo se aplica al servidor principal; en las instancias de espera el pack se ofrece como opcional.</span>
            </label>
            <label class="form-label" for="rp-prompt">Mensaje del prompt (opcional)</label>
            <input class="input" id="rp-prompt" type="text" maxlength="${maxPrompt}" value="${escapeHtml(String(rp.prompt || ''))}" placeholder="Acepta el resource pack para jugar" autocomplete="off" />
            <div class="char-count" id="rp-prompt-count">${String(rp.prompt || '').length} / ${maxPrompt}</div>
            <p class="form-hint">Al guardar se escriben <code>resource-pack</code>, <code>resource-pack-sha1</code>, <code>require-resource-pack</code>, <code>resource-pack-prompt</code> y <code>resource-pack-id</code> en <code>server.properties</code> del servidor principal y de las instancias secundarias. En el principal se aplica con un <strong>Reinicio Seguro</strong>. En las instancias secundarias el pack se ofrece automáticamente pero <strong>no es obligatorio</strong>, para no bloquear a los jugadores al ser transferidos al mundo de espera.</p>
            <p class="form-hint">${icon('info')} En playit.gg: <strong>Tunnels → Create Tunnel → Website (HTTPS)</strong>, destino local <code>127.0.0.1:18099</code>. Si ya tienes el túnel del panel, sirve el mismo dominio.</p>
            <p class="form-error" id="rp-error" role="alert" hidden></p>
            <div class="modal-actions">
              ${hasPack ? `<button type="button" class="btn btn-ghost rp-delete-btn" id="rp-delete-btn">${icon('trash')} Quitar pack</button>` : ''}
              <button type="button" class="btn btn-ghost" data-close>Cerrar</button>
              <button type="button" class="btn btn-primary" id="rp-save-btn"${hasPack ? '' : ' disabled'}>${icon('save')} Guardar y aplicar</button>
            </div>
          </div>
        </div>
      </div>`;

    const root = openModal(html, { dismissible: true });
    const error = $('#rp-error', root);
    const showErr = (message) => {
      error.textContent = message;
      error.hidden = false;
    };
    const modeSelect = $('#rp-url-mode', root);
    const autoBlock = $('#rp-auto-block', root);
    const customBlock = $('#rp-custom-block', root);
    const baseSelect = $('#rp-base-url', root);
    const customInput = $('#rp-custom-url', root);
    const preview = $('#rp-url-preview', root);
    const requiredCheck = $('#rp-required', root);
    const promptInput = $('#rp-prompt', root);
    const promptCount = $('#rp-prompt-count', root);
    const fileInput = $('#rp-file-input', root);
    const uploadBtn = $('#rp-upload-btn', root);
    const status = $('#rp-upload-status', root);
    const defaultStatus = `Máx. ${maxMb} MB · debe incluir pack.mcmeta`;

    const updatePreview = () => {
      const mode = modeSelect.value === 'custom' ? 'custom' : 'auto';
      autoBlock.hidden = mode !== 'auto';
      customBlock.hidden = mode !== 'custom';
      if (mode === 'custom') {
        preview.textContent = customInput.value.trim() || '—';
        return;
      }
      const base = ((baseSelect && baseSelect.value) || (detected[0] && detected[0].url) || '').replace(/\/+$/, '');
      preview.textContent = (base && rp.publicPath) ? `${base}${rp.publicPath}` : '—';
    };
    modeSelect.addEventListener('change', updatePreview);
    if (baseSelect) baseSelect.addEventListener('change', updatePreview);
    customInput.addEventListener('input', updatePreview);
    promptInput.addEventListener('input', () => {
      promptCount.textContent = `${promptInput.value.length} / ${maxPrompt}`;
    });
    updatePreview();

    const refreshBtn = $('#rp-refresh-btn', root);
    if (refreshBtn) refreshBtn.addEventListener('click', () => openResourcepackModal(true));
    uploadBtn.addEventListener('click', () => {
      if (!uploadBtn.disabled) fileInput.click();
    });
    fileInput.addEventListener('change', async () => {
      const file = fileInput.files && fileInput.files[0];
      fileInput.value = '';
      if (!file) return;
      error.hidden = true;
      if (!/\.zip$/i.test(file.name)) {
        showErr('El resource pack debe ser un archivo .zip.');
        return;
      }
      if (file.size > maxBytes) {
        showErr(`El resource pack supera el máximo de ${maxMb} MB.`);
        return;
      }
      uploadBtn.disabled = true;
      status.textContent = 'Leyendo archivo…';
      try {
        const base64 = await readFileAsBase64(file);
        status.textContent = 'Subiendo resource pack…';
        await api.uploadResourcepack(file.name, base64);
        showToast(`Resource pack «${file.name}» subido. Pulsa «Guardar y aplicar» para activarlo.`, 'success');
        openResourcepackModal();
      } catch (err) {
        showErr(err && err.message ? err.message : 'No se pudo subir el resource pack.');
        status.textContent = defaultStatus;
        uploadBtn.disabled = false;
      }
    });

    const saveBtn = $('#rp-save-btn', root);
    saveBtn.addEventListener('click', async () => {
      error.hidden = true;
      if (!hasPack) {
        showErr('Sube primero un resource pack (.zip).');
        return;
      }
      const payload = {
        required: Boolean(requiredCheck.checked),
        prompt: promptInput.value,
        urlMode: modeSelect.value === 'custom' ? 'custom' : 'auto',
        baseUrl: baseSelect ? baseSelect.value : '',
        customUrl: customInput.value,
      };
      saveBtn.disabled = true;
      try {
        const res = await api.applyResourcepack(payload);
        showToast('Resource pack guardado en server.properties', 'success');
        closeModal();
        if (res && res.needsRestart) {
          openSafeRestartModal({
            fromDatapack: true,
            fromResourcepack: true,
            reason: 'Aplicar el resource pack del servidor',
            bossbarText: 'Reinicio para aplicar el resource pack…',
            confirmTitle: 'Reiniciar para aplicar el resource pack',
            confirmMessage: 'No hay ninguna instancia de espera creada, así que el reinicio normal desconectará a los jugadores unos segundos. Para que esperen en otro mundo, crea una instancia secundaria en <strong>Instancias</strong>.',
          });
        } else {
          openResourcepackModal();
        }
      } catch (err) {
        showErr(err && err.message ? err.message : 'No se pudo guardar el resource pack.');
        saveBtn.disabled = false;
      }
    });

    const deleteBtn = $('#rp-delete-btn', root);
    if (deleteBtn) {
      deleteBtn.addEventListener('click', () => {
        openConfirm({
          tone: 'danger',
          iconName: 'trash',
          title: '¿Quitar el resource pack?',
          message: 'Se eliminará el archivo subido y se quitará de <code>server.properties</code> del servidor principal y de las instancias secundarias. Los jugadores dejarán de recibirlo al entrar.',
          confirmText: 'Quitar resource pack',
          cancelText: 'Cancelar',
          onConfirm: async () => {
            try {
              const res = await api.deleteResourcepack();
              showToast('Resource pack eliminado', 'success');
              if (res && res.needsRestart) {
                openSafeRestartModal({
                  fromDatapack: true,
                  fromResourcepack: true,
                  reason: 'Quitar el resource pack del servidor',
                  bossbarText: 'Reinicio para quitar el resource pack…',
                  confirmTitle: 'Reiniciar para quitar el resource pack',
                  confirmMessage: 'No hay ninguna instancia de espera creada, así que el reinicio normal desconectará a los jugadores unos segundos. Para que esperen en otro mundo, crea una instancia secundaria en <strong>Instancias</strong>.',
                });
              } else {
                openResourcepackModal();
              }
            } catch (err) {
              showToast(err && err.message ? err.message : 'No se pudo eliminar el resource pack.', 'error');
            }
          },
        });
      });
    }
  }

  function submitSwapCreateForm(form) {
    if (!ui.state || actionLock) return;
    const input = form.querySelector('#swap-size-input');
    if (!input) return;
    const value = Number(input.value);
    const swap = ui.state.swap || {};
    const limits = swap.limits || {};
    const minGb = Number(limits.minGb) || 0.5;
    const maxGb = Number(limits.maxGb) || 16;
    if (!Number.isFinite(value) || value < minGb || value > maxGb) {
      showToast(`El tamaño de swap debe estar entre ${minGb} y ${maxGb} GB.`, 'error');
      input.focus();
      return;
    }
    const rounded = Math.round(value * 2) / 2;
    openConfirm({
      tone: 'warn',
      iconName: 'hard-drive',
      title: `¿Crear una swap de ${rounded} GB?`,
      message: `Se creará un archivo de swap de <strong>${rounded} GB</strong> en el disco de datos y se activará en el host mediante un contenedor auxiliar privilegiado temporal. La swap usa disco y <strong>puede bajar el rendimiento</strong> cuando el sistema empieza a usarla; el panel te avisará en cuanto se use.`,
      confirmText: 'Crear y activar swap',
      cancelText: 'Cancelar',
      onConfirm: async () => {
        await performAction(() => api.createSwap(rounded), `Swap de ${rounded} GB creada y activada`);
      },
    });
  }

  function confirmDeactivateSwap() {
    if (!ui.state || actionLock) return;
    openConfirm({
      tone: 'warn',
      iconName: 'power',
      title: '¿Desactivar la swap?',
      message: 'Se ejecutará <code>swapoff</code> y los datos que estén en swap volverán a la RAM. Si no hay RAM libre suficiente, la desactivación puede fallar. El archivo de swap se conserva.',
      confirmText: 'Desactivar swap',
      cancelText: 'Cancelar',
      onConfirm: async () => {
        await performAction(() => api.deactivateSwap(), 'Swap desactivada');
      },
    });
  }

  function confirmDeleteSwap() {
    if (!ui.state || actionLock) return;
    const swap = ui.state.swap || {};
    const file = swap.file || {};
    openConfirm({
      tone: 'danger',
      iconName: 'trash',
      title: '¿Eliminar el archivo de swap?',
      message: `${file.active ? 'Se desactivará la swap y se ' : 'Se '}borrará <code>${escapeHtml(String(swap.path || 'bloque-central/swap/swapfile'))}</code> del disco. Podrás crear otra cuando quieras.`,
      confirmText: 'Eliminar swap',
      cancelText: 'Cancelar',
      onConfirm: async () => {
        await performAction(() => api.deleteSwap(), 'Archivo de swap eliminado');
      },
    });
  }

  /* ------------------------------------------------------------------------
     Acciones: multiinstancia + watchdog
     ------------------------------------------------------------------------ */
  async function submitPrimaryMemoryForm(form) {
    if (!ui.state) return;
    const input = form.querySelector('#primary-memory-input');
    if (!input) return;
    const value = Number(input.value);
    if (!Number.isFinite(value) || value < 0.5 || value > 64) {
      showToast('La RAM del servidor principal debe estar entre 0.5 y 64 GB.', 'error');
      input.focus();
      return;
    }
    const rounded = Math.round(value * 2) / 2;
    await performAction(
      () => api.setPrimaryMemory(rounded),
      `Presupuesto de RAM del servidor principal: ${rounded.toFixed(1)} GB`
    );
  }

  async function openCreateInstanceModal(preset = {}) {
    if (!ui.state || actionLock) return;
    const inactive = getInactiveWorlds(ui.state);
    if (!inactive.length) {
      showToast('No hay mundos guardados inactivos. Crea un mundo en Mundos o elimina una instancia para liberar el suyo.', 'error');
      return;
    }
    const presetWorldId = preset && preset.worldId ? String(preset.worldId) : null;
    const presetPort = preset && preset.port ? Number(preset.port) : null;
    const selectedWorld = inactive.find((w) => w.id === presetWorldId) || inactive[0];
    const html = `
      <div class="modal-backdrop">
        <div class="modal modal-lg" role="dialog" aria-modal="true" aria-labelledby="create-instance-title">
          <button type="button" class="modal-x" data-close aria-label="Cerrar">${icon('x')}</button>
          <div class="modal-icon tone-gold">${icon('server')}</div>
          <h3 id="create-instance-title">Nueva instancia secundaria</h3>
          <p>Cada instancia es un contenedor independiente con su propio mundo, puerto y RAM. Elige un mundo guardado (no el activo del servidor principal).</p>
          <form class="modal-form" id="instance-create-form" novalidate autocomplete="off">
            <label class="form-label" for="instance-world-select">Mundo</label>
            <select class="input" id="instance-world-select">
              ${inactive.map((w) => `<option value="${escapeHtml(w.id)}"${w.id === selectedWorld.id ? ' selected' : ''}>${escapeHtml(w.name)}</option>`).join('')}
            </select>
            <div class="instance-form-row">
              <div>
                <label class="form-label" for="instance-port-input">Puerto local</label>
                <input class="input" id="instance-port-input" data-draft type="number" min="1024" max="65535" value="${presetPort || ''}" placeholder="Sugerido" />
              </div>
              <div>
                <label class="form-label" for="instance-memory-input">RAM asignada (GB)</label>
                <input class="input" id="instance-memory-input" data-draft type="number" min="0.5" max="64" step="0.5" placeholder="Sugerida" />
              </div>
            </div>
            <p class="form-hint">El puerto es el que pondrás como <code>local_port</code> en el túnel de playit.gg (<code>127.0.0.1:PUERTO</code>). La RAM asignada se puede cambiar después con la instancia detenida.</p>
            <div class="estimate-toolbar">
              <span class="form-label">Estimado de RAM</span>
              <button type="button" class="btn btn-ghost btn-sm" id="instance-recalc-btn">${icon('rotate')} Recalcular</button>
            </div>
            <div id="instance-estimate-box" aria-live="polite">${renderEstimateBox(null)}</div>
            <label class="risk-check" id="instance-risk-check" hidden>
              <input type="checkbox" id="instance-force-check" />
              <span>Entiendo el riesgo y quiero iniciar la instancia igualmente.</span>
            </label>
            <label class="protect-check">
              <input type="checkbox" id="instance-protected-check" />
              <span>Marcar como protegida: el watchdog avisará, pero no la pausará automáticamente.</span>
            </label>
            <p class="form-error" data-error role="alert" hidden></p>
            <div class="modal-actions">
              <button type="button" class="btn btn-ghost" data-close>Cancelar</button>
              <button type="submit" class="btn btn-primary" id="instance-create-submit">${icon('plus')} Crear instancia</button>
            </div>
          </form>
        </div>
      </div>`;

    const root = openModal(html, { dismissible: true });
    const form = $('#instance-create-form', root);
    const worldSelect = $('#instance-world-select', root);
    const portInput = $('#instance-port-input', root);
    const memoryInput = $('#instance-memory-input', root);
    const estimateBox = $('#instance-estimate-box', root);
    const riskCheck = $('#instance-risk-check', root);
    const forceCheck = $('#instance-force-check', root);
    const protectedCheck = $('#instance-protected-check', root);
    const recalcBtn = $('#instance-recalc-btn', root);
    const submitBtn = $('#instance-create-submit', root);
    const error = form.querySelector('[data-error]');

    let currentInfo = null;

    const updateSubmit = () => {
      const risk = Boolean(currentInfo && currentInfo.risk && currentInfo.risk.level === 'risk');
      riskCheck.hidden = !risk;
      if (!risk) forceCheck.checked = false;
      submitBtn.disabled = !currentInfo || (risk && !forceCheck.checked);
    };

    const recalc = async ({ keepPort = true } = {}) => {
      error.hidden = true;
      estimateBox.innerHTML = renderEstimateBox(null);
      submitBtn.disabled = true;
      try {
        const mem = memoryInput.value.trim();
        const info = await api.estimateInstance(worldSelect.value, mem === '' ? undefined : mem);
        currentInfo = info;
        estimateBox.innerHTML = renderEstimateBox(info);
        memoryInput.placeholder = `Sugerida: ${info.estimate.suggestedMemoryGb.toFixed(1)} GB`;
        if (!keepPort || !portInput.value.trim()) portInput.value = String(info.suggestedPort);
        updateSubmit();
      } catch (err) {
        currentInfo = null;
        estimateBox.innerHTML = `<div class="ram-risk-box risk-risk"><p>${escapeHtml(err && err.message ? err.message : 'No se pudo calcular el estimado.')}</p></div>`;
        updateSubmit();
      }
    };

    worldSelect.addEventListener('change', () => {
      memoryInput.value = '';
      delete ui.drafts['instance-memory-input'];
      portInput.value = '';
      delete ui.drafts['instance-port-input'];
      recalc({ keepPort: false });
    });
    memoryInput.addEventListener('change', () => recalc({ keepPort: true }));
    recalcBtn.addEventListener('click', () => recalc({ keepPort: true }));
    forceCheck.addEventListener('change', updateSubmit);

    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      if (submitBtn.disabled || !currentInfo) return;
      error.hidden = true;
      const risk = currentInfo.risk && currentInfo.risk.level === 'risk';
      if (risk && !forceCheck.checked) {
        error.textContent = 'Marca la casilla para confirmar que entiendes el riesgo de RAM.';
        error.hidden = false;
        return;
      }
      const rawPort = portInput.value.trim();
      const rawMemory = memoryInput.value.trim();
      const payload = {
        worldId: worldSelect.value,
        port: rawPort === '' ? undefined : Number(rawPort),
        memoryGb: rawMemory === '' ? undefined : Number(rawMemory),
        protected: Boolean(protectedCheck.checked),
        force: Boolean(risk && forceCheck.checked),
      };
      const original = submitBtn.innerHTML;
      submitBtn.disabled = true;
      submitBtn.innerHTML = `${icon('loader', 'spin')} Creando instancia…`;
      try {
        await api.createInstance(payload);
        closeModal();
        showToast('Instancia secundaria creada y en marcha', 'success');
      } catch (err) {
        error.textContent = err && err.message ? err.message : 'No se pudo crear la instancia.';
        error.hidden = false;
        submitBtn.innerHTML = original;
        updateSubmit();
      }
    });

    recalc({ keepPort: Boolean(presetPort) });
  }

  async function openEditInstanceModal(id) {
    if (!ui.state || actionLock) return;
    const inst = normalizeInstances(ui.state);
    const item = inst.items.find((i) => i.id === String(id ?? ''));
    if (!item) return;
    if (item.running) {
      showToast('Detén la instancia secundaria para cambiar su RAM asignada.', 'error');
      return;
    }
    const html = `
      <div class="modal-backdrop">
        <div class="modal modal-md" role="dialog" aria-modal="true" aria-labelledby="edit-instance-title">
          <button type="button" class="modal-x" data-close aria-label="Cerrar">${icon('x')}</button>
          <div class="modal-icon tone-gold">${icon('sliders')}</div>
          <h3 id="edit-instance-title">Editar RAM de «${escapeHtml(item.name)}»</h3>
          <p>Cambia la RAM asignada a esta instancia secundaria. El contenedor debe estar detenido; el cambio se aplica la próxima vez que se inicie. Puerto: <strong>${escapeHtml(String(item.port))}</strong>.</p>
          <form class="modal-form" id="instance-edit-form" novalidate autocomplete="off">
            <label class="form-label" for="instance-edit-memory">RAM asignada (GB)</label>
            <input class="input" id="instance-edit-memory" data-draft type="number" min="0.5" max="64" step="0.5" value="${escapeHtml(String(item.memoryGb))}" />
            <div class="estimate-toolbar">
              <span class="form-label">Estimado de RAM</span>
              <button type="button" class="btn btn-ghost btn-sm" id="instance-edit-recalc-btn">${icon('rotate')} Recalcular</button>
            </div>
            <div id="instance-edit-estimate-box" aria-live="polite">${renderEstimateBox(null)}</div>
            <p class="form-error" data-error role="alert" hidden></p>
            <div class="modal-actions">
              <button type="button" class="btn btn-ghost" data-close>Cancelar</button>
              <button type="submit" class="btn btn-primary" id="instance-edit-submit">${icon('save')} Guardar RAM</button>
            </div>
          </form>
        </div>
      </div>`;

    const root = openModal(html, { dismissible: true });
    const form = $('#instance-edit-form', root);
    const input = $('#instance-edit-memory', root);
    const estimateBox = $('#instance-edit-estimate-box', root);
    const recalcBtn = $('#instance-edit-recalc-btn', root);
    const submitBtn = $('#instance-edit-submit', root);
    const error = form.querySelector('[data-error]');

    const recalc = async () => {
      estimateBox.innerHTML = renderEstimateBox(null);
      try {
        const raw = input.value.trim();
        const info = await api.estimateInstance(item.worldId, raw === '' ? undefined : raw);
        estimateBox.innerHTML = renderEstimateBox(info);
      } catch (err) {
        estimateBox.innerHTML = `<div class="ram-risk-box risk-risk"><p>${escapeHtml(err && err.message ? err.message : 'No se pudo calcular el estimado.')}</p></div>`;
      }
    };

    input.addEventListener('change', recalc);
    recalcBtn.addEventListener('click', recalc);
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      error.hidden = true;
      const value = Number(input.value);
      if (!Number.isFinite(value) || value < 0.5 || value > 64) {
        error.textContent = 'La RAM asignada debe estar entre 0.5 y 64 GB.';
        error.hidden = false;
        input.focus();
        return;
      }
      const rounded = Math.round(value * 2) / 2;
      const original = submitBtn.innerHTML;
      submitBtn.disabled = true;
      submitBtn.innerHTML = `${icon('loader', 'spin')} Guardando…`;
      try {
        await api.updateInstance(item.id, { memoryGb: rounded });
        closeModal();
        showToast(`RAM de «${item.name}» actualizada a ${rounded.toFixed(1)} GB`, 'success');
      } catch (err) {
        error.textContent = err && err.message ? err.message : 'No se pudo actualizar la instancia.';
        error.hidden = false;
        submitBtn.innerHTML = original;
        submitBtn.disabled = false;
      }
    });

    recalc();
  }

  async function handleStartInstance(id) {
    if (!ui.state || actionLock) return;
    const item = normalizeInstances(ui.state).items.find((i) => i.id === String(id ?? ''));
    if (!item) return;
    const wasPaused = Boolean(item.pausedByWatchdog) || item.state === 'paused_ram';
    let info = null;
    try {
      info = await api.estimateInstance(item.worldId, item.memoryGb);
    } catch (_) {
      info = null;
    }
    const risk = Boolean(info && info.risk && info.risk.level === 'risk');
    if (wasPaused || risk) {
      const ram = ui.state.ram || {};
      const title = wasPaused ? `¿Reanudar «${item.name}» pausada por RAM?` : `¿Iniciar «${item.name}» con riesgo de RAM?`;
      const message = wasPaused
        ? `El watchdog la pausó por exceso de RAM. ${risk ? boldRiskMessage(info.risk.message) : `RAM disponible ahora: ${formatGb(ram.availableGb)} (${formatGb(info && info.risk ? info.risk.usableGb : ram.usableForMcGb)} utilizables tras la reserva de HA).`}`
        : boldRiskMessage(info.risk.message);
      openConfirm({
        tone: risk ? 'danger' : 'warn',
        iconName: 'alert',
        title,
        message,
        confirmText: risk ? 'Iniciar de todos modos' : 'Reanudar',
        cancelText: 'Cancelar',
        onConfirm: () => performAction(
          () => api.startInstance(item.id, risk),
          risk ? 'Instancia iniciada (riesgo de RAM aceptado)' : wasPaused ? 'Instancia reanudada' : 'Instancia secundaria iniciada'
        ),
      });
      return;
    }
    await performAction(
      () => api.startInstance(item.id, false),
      wasPaused ? 'Instancia reanudada' : 'Instancia secundaria iniciada'
    );
  }

  function handleStopInstance(id) {
    if (!ui.state || actionLock) return;
    const item = normalizeInstances(ui.state).items.find((i) => i.id === String(id ?? ''));
    if (!item || !item.running) return;
    openConfirm({
      tone: 'warn',
      iconName: 'clock',
      title: `¿Detener «${item.name}»?`,
      message: `Se guardará el mundo y se detendrá el contenedor de la instancia secundaria (puerto <strong>${escapeHtml(String(item.port))}</strong>). Los jugadores conectados se desconectarán; el servidor principal no se toca.`,
      confirmText: 'Detener instancia',
      cancelText: 'Cancelar',
      onConfirm: () => performAction(() => api.stopInstance(item.id), 'Instancia secundaria detenida'),
    });
  }

  function handleSyncInstance(id) {
    if (!ui.state || actionLock) return;
    const item = normalizeInstances(ui.state).items.find((i) => i.id === String(id ?? ''));
    if (!item) return;
    if (item.running) {
      showToast('Detén la instancia secundaria para sincronizar mods y configuración.', 'error');
      return;
    }
    openConfirm({
      tone: 'warn',
      iconName: 'rotate',
      title: `¿Sincronizar «${item.name}» con el servidor principal?`,
      message: 'Se reemplazarán en esta instancia las carpetas <code>mods/</code>, <code>plugins/</code> y <code>config/</code> y los archivos de configuración del servidor por los del servidor principal. <strong>El mundo no se toca.</strong> Úsalo después de añadir o cambiar mods en el servidor principal.',
      confirmText: 'Sincronizar mods',
      cancelText: 'Cancelar',
      onConfirm: () => performAction(() => api.syncInstance(item.id), 'Mods y configuración sincronizados'),
    });
  }

  async function handleToggleProtect(id, nextProtected) {
    if (!ui.state || actionLock) return;
    const item = normalizeInstances(ui.state).items.find((i) => i.id === String(id ?? ''));
    if (!item) return;
    await performAction(
      () => api.updateInstance(item.id, { protected: Boolean(nextProtected) }),
      nextProtected ? `«${item.name}» marcada como protegida` : `«${item.name}» ya no está protegida`
    );
  }

  function handleDeleteInstance(id) {
    if (!ui.state || actionLock) return;
    const item = normalizeInstances(ui.state).items.find((i) => i.id === String(id ?? ''));
    if (!item) return;
    openConfirm({
      tone: 'danger',
      iconName: 'trash',
      title: `¿Eliminar la instancia «${item.name}»?`,
      message: `Se detendrá y eliminará su contenedor (puerto <strong>${escapeHtml(String(item.port))}</strong>). <strong>El mundo no se borra</strong>: vuelve al almacén de mundos para que puedas usarlo en otra instancia o en el servidor principal.`,
      confirmText: 'Eliminar instancia',
      cancelText: 'Cancelar',
      onConfirm: () => performAction(() => api.deleteInstance(item.id), 'Instancia eliminada; el mundo volvió al almacén'),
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
      const result = await api.runCommand(cmd);
      if (result && result.ok === false) {
        showToast(result.error || 'No se pudo ejecutar el comando.', 'error');
      }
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
     Acciones y modales de las funciones extra
     ------------------------------------------------------------------------ */
  function openPlayerMessageModal(name) {
    const safeName = escapeHtml(name);
    const html = `
      <div class="modal-backdrop">
        <div class="modal modal-sm" role="dialog" aria-modal="true">
          <button type="button" class="modal-x" data-close aria-label="Cerrar">${icon('x')}</button>
          <div class="modal-icon tone-gold">${icon('send')}</div>
          <h3>Mensaje privado a ${safeName}</h3>
          <p>Se enviará con <code>tell ${safeName} …</code> por RCON.</p>
          <form id="player-msg-form" autocomplete="off">
            <label class="form-label" for="player-msg-text">Mensaje</label>
            <textarea class="input" id="player-msg-text" rows="3" maxlength="256" placeholder="Escribe el mensaje…"></textarea>
            <p class="form-error" id="player-msg-error" role="alert" hidden></p>
            <div class="modal-actions">
              <button type="button" class="btn btn-ghost" data-close>Cancelar</button>
              <button type="submit" class="btn btn-primary">${icon('send')} Enviar</button>
            </div>
          </form>
        </div>
      </div>`;
    const root = openModal(html);
    const form = $('#player-msg-form', root);
    const input = $('#player-msg-text', root);
    const errEl = $('#player-msg-error', root);
    if (input) input.focus();
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      const message = input.value.trim();
      if (!message) {
        errEl.textContent = 'Escribe un mensaje.';
        errEl.hidden = false;
        input.focus();
        return;
      }
      closeModal();
      await performAction(() => api.moderatePlayer({ action: 'msg', name, message }), `Mensaje enviado a ${name}`);
    });
  }

  function openPlayerModerateModal(name) {
    const safeName = escapeHtml(name);
    const html = `
      <div class="modal-backdrop">
        <div class="modal modal-sm" role="dialog" aria-modal="true">
          <button type="button" class="modal-x" data-close aria-label="Cerrar">${icon('x')}</button>
          <div class="modal-icon tone-danger">${icon('shield')}</div>
          <h3>Sancionar a ${safeName}</h3>
          <form id="player-mod-form" autocomplete="off">
            <label class="form-label" for="player-mod-action">Acción</label>
            <select class="input" id="player-mod-action">
              <option value="kick">Expulsar (kick)</option>
              <option value="ban">Ban permanente</option>
              <option value="tempban">Ban temporal (tempban)</option>
            </select>
            <div id="player-mod-duration-wrap" hidden>
              <label class="form-label" for="player-mod-duration">Duración (ej. 30m, 2h, 7d)</label>
              <input class="input" id="player-mod-duration" type="text" maxlength="12" placeholder="2h" />
            </div>
            <label class="form-label" for="player-mod-reason">Motivo</label>
            <input class="input" id="player-mod-reason" type="text" maxlength="120" placeholder="Motivo de la sanción" />
            <p class="form-error" id="player-mod-error" role="alert" hidden></p>
            <div class="modal-actions">
              <button type="button" class="btn btn-ghost" data-close>Cancelar</button>
              <button type="submit" class="btn btn-danger-solid">${icon('shield')} Aplicar</button>
            </div>
          </form>
        </div>
      </div>`;
    const root = openModal(html);
    const form = $('#player-mod-form', root);
    const actionSel = $('#player-mod-action', root);
    const durWrap = $('#player-mod-duration-wrap', root);
    const durInput = $('#player-mod-duration', root);
    const reasonInput = $('#player-mod-reason', root);
    const errEl = $('#player-mod-error', root);
    const sync = () => { if (durWrap) durWrap.hidden = actionSel.value !== 'tempban'; };
    actionSel.addEventListener('change', sync);
    sync();
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      const action = actionSel.value;
      const duration = durInput.value.trim();
      if (action === 'tempban' && !/^\d+[smhdw]$/i.test(duration)) {
        errEl.textContent = 'Duración inválida. Usa por ejemplo 30m, 2h o 7d.';
        errEl.hidden = false;
        durInput.focus();
        return;
      }
      const payload = { action, name, reason: reasonInput.value.trim(), duration };
      closeModal();
      await performAction(() => api.moderatePlayer(payload), `Acción «${action}» aplicada a ${name}`);
    });
  }

  function confirmPardon(name) {
    openConfirm({
      tone: 'green', iconName: 'check', title: `¿Perdonar a ${escapeHtml(name)}?`,
      message: `Se ejecutará <code>pardon ${escapeHtml(name)}</code> y podrá volver a entrar si la lista blanca lo permite.`,
      confirmText: 'Sí, perdonar',
      onConfirm: () => performAction(() => api.moderatePlayer({ action: 'pardon', name }), `${name} ha sido perdonado`),
    });
  }

  function confirmDeleteBackup(name) {
    openConfirm({
      tone: 'danger', iconName: 'trash', title: '¿Borrar este backup?',
      message: `Se eliminará <code>${escapeHtml(name)}</code> de forma permanente.`,
      confirmText: 'Sí, borrar',
      onConfirm: () => performAction(() => api.deleteBackup(name), 'Backup borrado'),
    });
  }

  function confirmRestoreBackup(name) {
    openConfirm({
      tone: 'warn', iconName: 'rotate', title: '¿Restaurar este backup?',
      message: `Se detendrá el servidor, se creará una copia previa automática y se restaurará <code>${escapeHtml(name)}</code> (mundos, configuración, mods/plugins). Después el servidor se reiniciará.`,
      confirmText: 'Sí, restaurar',
      onConfirm: () => performAction(() => api.restoreBackup(name), 'Restauración iniciada'),
    });
  }

  function confirmDeleteProfile(id) {
    openConfirm({
      tone: 'danger', iconName: 'trash', title: '¿Borrar este perfil?',
      message: `Se eliminará el perfil <code>${escapeHtml(id)}</code>. No afecta al servidor actual.`,
      confirmText: 'Sí, borrar',
      onConfirm: () => performAction(() => api.deleteProfile(id), 'Perfil borrado'),
    });
  }

  function confirmDeleteTask(id) {
    openConfirm({
      tone: 'danger', iconName: 'trash', title: '¿Borrar esta tarea programada?',
      message: 'Dejará de ejecutarse automáticamente.',
      confirmText: 'Sí, borrar',
      onConfirm: () => performAction(() => api.deleteScheduledTask(id), 'Tarea borrada'),
    });
  }

  function confirmDeleteAddon(kind, name) {
    openConfirm({
      tone: 'danger', iconName: 'trash', title: `¿Borrar ${escapeHtml(name)}?`,
      message: `Se eliminará de la carpeta <code>${escapeHtml(kind)}</code>. Reinicia el servidor para aplicar el cambio.`,
      confirmText: 'Sí, borrar',
      onConfirm: () => performAction(() => api.deleteAddon(kind, name), 'Archivo eliminado'),
    });
  }

  function confirmCleanupItems() {
    openConfirm({
      tone: 'warn', iconName: 'trash', title: '¿Eliminar objetos del suelo?',
      message: 'Se ejecutará <code>kill @e[type=item]</code> por RCON: desaparecerán los objetos tirados en el suelo. Los jugadores, mobs y bloques no se tocan.',
      confirmText: 'Sí, limpiar',
      onConfirm: () => performAction(() => api.runTool('cleanup_items'), 'Limpieza ejecutada'),
    });
  }

  function confirmStopServer() {
    openConfirm({
      tone: 'danger', iconName: 'power', title: '¿Detener el servidor?',
      message: 'Se guardará el mundo y se detendrá <code>mc-server</code>. No se reiniciará solo; podrás iniciarlo de nuevo desde Herramientas.',
      confirmText: 'Sí, detener',
      onConfirm: () => performAction(() => api.stopServer('detención manual desde el panel'), 'Servidor detenido'),
    });
  }

  function confirmResetPlaytime() {
    openConfirm({
      tone: 'danger', iconName: 'rotate', title: '¿Reiniciar los contadores de tiempo jugado?',
      message: 'Se pondrán a cero las horas registradas por el panel. Las estadísticas históricas de Minecraft seguirán mostrándose como respaldo.',
      confirmText: 'Sí, reiniciar',
      onConfirm: () => performAction(() => api.resetPlaytime(), 'Contadores reiniciados'),
    });
  }

  function confirmApplyProfile(id, target) {
    const targetLabel = target === 'primary' ? 'el servidor principal' : `la instancia ${target}`;
    openConfirm({
      tone: 'warn', iconName: 'layers', title: '¿Aplicar perfil?',
      message: `Se reemplazarán mods, plugins, config y server.properties de ${escapeHtml(targetLabel)} con el perfil <code>${escapeHtml(id)}</code>. Se hará un backup previo y el servidor se reiniciará.`,
      confirmText: 'Sí, aplicar',
      onConfirm: () => performAction(() => api.applyProfile(id, target), 'Aplicación de perfil iniciada'),
    });
  }

  function confirmAddonUpdate(kind, name) {
    openConfirm({
      tone: 'gold', iconName: 'upload', title: `¿Actualizar ${escapeHtml(name)}?`,
      message: 'Se descargará la última versión desde Modrinth, se guardará una copia del archivo actual en <code>bloque-central/addon-backups</code> y se reemplazará. Reinicia el servidor para aplicarla.',
      confirmText: 'Sí, actualizar',
      onConfirm: () => performAction(() => api.updateAddon(kind, name), 'Actualización instalada'),
    });
  }

  function confirmServerUpdate() {
    openConfirm({
      tone: 'warn', iconName: 'rotate', title: '¿Actualizar el servidor?',
      message: 'Se creará un backup previo, se recreará el contenedor con la nueva versión y se esperará a que RCON responda. Si falla, podrás restaurar el backup <code>pre-server-update</code>.',
      confirmText: 'Sí, actualizar',
      onConfirm: () => performAction(() => api.applyServerUpdate(), 'Actualización iniciada'),
    });
  }

  async function openTotpSetupModal() {
    try {
      const data = await api.totpSetup();
      const setup = (data && data.result) || data || {};
      const html = `
        <div class="modal-backdrop">
          <div class="modal modal-sm" role="dialog" aria-modal="true">
            <button type="button" class="modal-x" data-close aria-label="Cerrar">${icon('x')}</button>
            <div class="modal-icon tone-gold">${icon('key')}</div>
            <h3>Activar verificación en dos pasos</h3>
            <p>Añade este secreto a tu app de autenticación (Google Authenticator, Aegis, Authy…) o usa la URL <code>otpauth://</code>.</p>
            <div class="totp-secret"><span>Secreto</span><code>${escapeHtml(setup.secret || '')}</code></div>
            <div class="totp-secret"><span>URI</span><code class="break">${escapeHtml(setup.uri || '')}</code></div>
            <form id="totp-enable-form" autocomplete="off">
              <label class="form-label" for="totp-enable-code">Código de 6 dígitos que muestra la app</label>
              <input class="input" id="totp-enable-code" type="text" inputmode="numeric" maxlength="6" placeholder="123456" required />
              <p class="form-error" id="totp-enable-error" role="alert" hidden></p>
              <div class="modal-actions">
                <button type="button" class="btn btn-ghost" data-close>Cancelar</button>
                <button type="submit" class="btn btn-primary">${icon('shield')} Activar 2FA</button>
              </div>
            </form>
          </div>
        </div>`;
      const root = openModal(html);
      const form = $('#totp-enable-form', root);
      const input = $('#totp-enable-code', root);
      const errEl = $('#totp-enable-error', root);
      if (input) input.focus();
      form.addEventListener('submit', async (event) => {
        event.preventDefault();
        const code = input.value.trim();
        if (!/^\d{6}$/.test(code)) {
          errEl.textContent = 'Escribe el código de 6 dígitos.';
          errEl.hidden = false;
          return;
        }
        try {
          await api.totpEnable(code);
          if (api) api.totpEnabled = true;
          ui.totpEnabled = true;
          closeModal();
          showToast('Verificación en dos pasos activada', 'success');
          renderActiveView();
        } catch (err) {
          errEl.textContent = err && err.message ? err.message : 'Código incorrecto.';
          errEl.hidden = false;
        }
      });
    } catch (err) {
      showToast(err && err.message ? err.message : 'No se pudo iniciar la configuración de 2FA.', 'error');
    }
  }

  function uploadAddonFile(input) {
    const kind = input.dataset.addonUpload;
    const file = input.files && input.files[0];
    if (!file) return;
    if (!file.name.toLowerCase().endsWith('.jar')) {
      showToast('Selecciona un archivo .jar', 'error');
      input.value = '';
      return;
    }
    const reader = new FileReader();
    reader.onload = async () => {
      const result = String(reader.result || '');
      const base64 = result.includes(',') ? result.split(',', 2)[1] : result;
      await performAction(() => api.uploadAddon({ kind, filename: file.name, dataBase64: base64 }), 'Archivo subido. Reinicia el servidor para aplicarlo.');
      input.value = '';
    };
    reader.onerror = () => {
      showToast('No se pudo leer el archivo.', 'error');
      input.value = '';
    };
    reader.readAsDataURL(file);
  }

  function submitProfileSaveForm(form) {
    const input = $('#profile-name-input', form);
    const name = input ? input.value.trim() : '';
    if (!name) {
      showToast('Escribe un nombre para el perfil.', 'error');
      if (input) input.focus();
      return;
    }
    delete ui.drafts['profile-name-input'];
    performAction(() => api.saveProfile(name), 'Perfil guardado');
  }

  async function submitSchedulerAddForm(form) {
    const type = $('#task-type-input', form)?.value || 'backup';
    const time = $('#task-time-input', form)?.value || '';
    const rawTimes = $('#task-times-input', form)?.value.trim() || '';
    const times = rawTimes ? rawTimes.split(/[,\s]+/).map((v) => v.trim()).filter(Boolean) : [];
    const interval = Number($('#task-interval-input', form)?.value || 0);
    const minutes = Number($('#task-minutes-input', form)?.value || 0);
    const message = $('#task-message-input', form)?.value.trim() || '';
    const targetId = $('#task-instance-input', form)?.value || '';
    const bossbarText = $('#task-bossbar-text-input', form)?.value.trim() || '';
    const bossbarColor = $('#task-bossbar-color-input', form)?.value || 'yellow';
    const delayRaw = $('#task-delay-input', form)?.value;
    const payload = { type, enabled: true, time, times, intervalMinutes: interval, minutes, message };
    if (type !== 'announce' && type !== 'vacation_start') payload.message = '';
    if (type === 'maintenance' || type === 'soft_shutdown') {
      if (!targetId) {
        showToast('Elige la instancia destino para el Apagado Suave programado.', 'error');
        return;
      }
      payload.destinationId = targetId;
      payload.bossbarText = bossbarText;
      payload.bossbarColor = bossbarColor;
      payload.delaySeconds = delayRaw === '' || delayRaw === null || delayRaw === undefined ? 5 : Number(delayRaw);
    } else if (type === 'secondary_start' || type === 'secondary_stop' || type === 'secondary_idle_stop') {
      if (!targetId) {
        showToast('Elige la instancia secundaria para esta tarea.', 'error');
        return;
      }
      payload.instanceId = targetId;
    }
    const ok = await performAction(() => api.addScheduledTask(payload), 'Tarea programada añadida');
    if (ok) {
      ['task-time-input', 'task-interval-input', 'task-minutes-input', 'task-message-input', 'task-times-input', 'task-bossbar-text-input', 'task-delay-input'].forEach((id) => { delete ui.drafts[id]; });
      form.reset();
    }
  }

  async function submitIntegrationsForm(form) {
    const val = (id) => { const el = $(`#${id}`, form); return el ? el.value.trim() : ''; };
    const chk = (id) => { const el = $(`#${id}`, form); return el ? Boolean(el.checked) : false; };
    const payload = {
      webhookUrl: val('int-webhook'),
      telegramBotToken: val('int-tg-token'),
      telegramChatId: val('int-tg-chat'),
      discordBotToken: val('int-discord-token'),
      discordChannelId: val('int-discord-channel'),
      curseforgeApiKey: val('int-curseforge-key'),
      chatPrefix: val('int-chat-prefix'),
      chatPrefixColor: val('int-chat-prefix-color'),
      chatTextColor: val('int-chat-text-color'),
      mapUrl: val('int-map-url'),
      backupRetention: Number(val('int-retention') || 7),
      idleStopMinutes: Number(val('int-idle-minutes') || 30),
      haSensors: chk('int-ha'),
      notifyJoinLeave: chk('int-join'),
      notifyChat: chk('int-chat'),
      notifyErrors: chk('int-errors'),
      notifyBackups: chk('int-backups'),
      idleStopEnabled: chk('int-idle-enabled'),
      allowAutoShutdown: chk('int-allow-auto-shutdown'),
    };
    await performAction(() => api.updateIntegrations(payload), 'Integraciones guardadas');
  }

  async function submitTotpDisableForm(form) {
    const input = $('#totp-disable-code', form);
    const code = input ? input.value.trim() : '';
    if (!/^\d{6}$/.test(code)) {
      showToast('Escribe el código actual de 6 dígitos.', 'error');
      if (input) input.focus();
      return;
    }
    try {
      await api.totpDisable(code);
      if (api) api.totpEnabled = false;
      ui.totpEnabled = false;
      showToast('Verificación en dos pasos desactivada', 'success');
      renderActiveView();
    } catch (err) {
      showToast(err && err.message ? err.message : 'Código incorrecto.', 'error');
    }
  }

  async function submitPasswordForm(form) {
    const cur = ($('#pwd-current', form) || {}).value || '';
    const nw = ($('#pwd-new', form) || {}).value || '';
    const cf = ($('#pwd-confirm', form) || {}).value || '';
    const errEl = $('#pwd-error', form);
    const fail = (msg) => {
      if (errEl) { errEl.textContent = msg; errEl.hidden = false; }
      showToast(msg, 'error');
    };
    if (!cur || !nw) return fail('Rellena todos los campos de contraseña.');
    if (nw.length < 8) return fail('La nueva contraseña debe tener al menos 8 caracteres.');
    if (nw !== cf) return fail('Las contraseñas nuevas no coinciden.');
    const ok = await performAction(() => api.changePassword(cur, nw), 'Contraseña actualizada');
    if (ok) {
      form.reset();
      if (errEl) errEl.hidden = true;
    }
  }

  function roleOptionsHtml(selected) {
    return Object.entries(ROLE_LABELS)
      .map(([id, label]) => `<option value="${id}"${id === selected ? ' selected' : ''}>${escapeHtml(label)}</option>`)
      .join('');
  }

  function openUserModal(username = '') {
    const editing = Boolean(username);
    const users = (ui.state && Array.isArray(ui.state.users)) ? ui.state.users : [];
    const user = editing ? users.find((u) => String(u.username || '').toLowerCase() === String(username).toLowerCase()) : null;
    if (editing && !user) {
      showToast('Usuario no encontrado. Recarga el estado e inténtalo de nuevo.', 'error');
      return;
    }
    const html = `
      <div class="modal-backdrop">
        <div class="modal modal-sm" role="dialog" aria-modal="true" aria-labelledby="user-modal-title">
          <button type="button" class="modal-x" data-close aria-label="Cerrar">${icon('x')}</button>
          <div class="modal-icon tone-gold">${icon(editing ? 'pencil' : 'user-plus')}</div>
          <h3 id="user-modal-title">${editing ? `Editar usuario «${escapeHtml(username)}»` : 'Nuevo usuario'}</h3>
          <form id="user-form" data-form="user-form" data-mode="${editing ? 'edit' : 'create'}" data-username="${escapeHtml(editing ? username : '')}" autocomplete="off">
            ${editing ? '' : `<label class="form-label" for="user-username">Usuario</label>
            <input class="input" id="user-username" type="text" maxlength="32" autocapitalize="none" spellcheck="false" placeholder="Ej. moderador1" required />`}
            <label class="form-label" for="user-role-select">Rol</label>
            <select class="input" id="user-role-select">${roleOptionsHtml(editing && user ? user.role : 'viewer')}</select>
            <label class="form-label" for="user-password">${editing ? 'Nueva contraseña (opcional)' : 'Contraseña'}</label>
            <input class="input" id="user-password" type="password" autocomplete="new-password" placeholder="${editing ? 'Déjala vacía para no cambiarla' : 'Mínimo 8 caracteres'}" ${editing ? '' : 'required'} />
            <p class="form-hint">${editing ? 'Si escribes una contraseña nueva se cerrarán las sesiones abiertas de este usuario.' : 'El usuario se guarda con la contraseña cifrada (PBKDF2) en bloque-central/users.json.'}</p>
            <p class="form-error" id="user-form-error" role="alert" hidden></p>
            <div class="modal-actions">
              <button type="button" class="btn btn-ghost" data-close>Cancelar</button>
              <button type="submit" class="btn btn-primary">${icon('save')} ${editing ? 'Guardar cambios' : 'Crear usuario'}</button>
            </div>
          </form>
        </div>
      </div>`;
    const root = openModal(html, { dismissible: true });
    if (editing) {
      const roleSel = $('#user-role-select', root);
      if (roleSel) roleSel.focus();
    } else {
      const nameInput = $('#user-username', root);
      if (nameInput) nameInput.focus();
    }
  }

  async function submitUserForm(form) {
    const mode = form.dataset.mode === 'edit' ? 'edit' : 'create';
    const errEl = $('#user-form-error', form);
    const fail = (msg) => {
      if (errEl) { errEl.textContent = msg; errEl.hidden = false; }
      showToast(msg, 'error');
    };
    const role = ($('#user-role-select', form) || {}).value || 'viewer';
    const password = ($('#user-password', form) || {}).value || '';
    let username;
    if (mode === 'create') {
      username = (($('#user-username', form) || {}).value || '').trim();
      if (!username) return fail('Escribe un nombre de usuario.');
      if (password.length < 8) return fail('La contraseña debe tener al menos 8 caracteres.');
    } else {
      username = form.dataset.username || '';
      if (password && password.length < 8) return fail('La nueva contraseña debe tener al menos 8 caracteres.');
    }
    if (errEl) errEl.hidden = true;
    const ok = await performAction(async () => {
      if (mode === 'create') await api.createUser({ username, password, role });
      else {
        const payload = { username, role };
        if (password) payload.password = password;
        await api.updateUser(payload);
      }
      return true;
    }, mode === 'create' ? 'Usuario creado' : 'Usuario actualizado');
    if (ok) closeModal(true);
  }

  function confirmDeleteUser(username) {
    if (!username) return;
    if (String(username).toLowerCase() === String(ui.authUser || '').toLowerCase()) {
      showToast('No puedes eliminar tu propia cuenta.', 'error');
      return;
    }
    openConfirm({
      tone: 'warn',
      iconName: 'trash',
      title: `¿Eliminar al usuario «${escapeHtml(username)}»?`,
      message: 'Se borrarán su cuenta, su 2FA y se cerrarán sus sesiones abiertas. Esta acción no se puede deshacer.',
      confirmText: 'Sí, eliminar',
      onConfirm: () => performAction(() => api.deleteUser(username), 'Usuario eliminado'),
    });
  }

  async function submitPublicAnnouncementForm(form) {
    const titleInput = $('#pub-ann-title', form);
    const bodyInput = $('#pub-ann-body', form);
    const title = titleInput ? titleInput.value.trim() : '';
    const body = bodyInput ? bodyInput.value.trim() : '';
    if (!body) {
      showToast('Escribe el texto del anuncio.', 'error');
      if (bodyInput) bodyInput.focus();
      return;
    }
    const typeSelect = $('#pub-ann-type', form);
    const pinnedInput = $('#pub-ann-pinned', form);
    const webhookInput = $('#pub-ann-webhook', form);
    const type = typeSelect ? typeSelect.value : (ui.publicAnnouncementType || 'announcement');
    const pinned = pinnedInput ? Boolean(pinnedInput.checked) : Boolean(ui.publicAnnouncementPinned);
    const sendToWebhook = Boolean(webhookInput && webhookInput.checked && !webhookInput.disabled);
    const payload = { title, body, type, pinned, sendToWebhook };
    if (ui.publicAnnouncementImage && ui.publicAnnouncementImage.dataUrl) {
      payload.imageBase64 = ui.publicAnnouncementImage.dataUrl;
    }
    const response = await performAction(() => api.addPublicAnnouncement(payload), null);
    if (response) {
      const webhookResult = response.result && response.result.webhookResult;
      delete ui.drafts['pub-ann-title'];
      delete ui.drafts['pub-ann-body'];
      ui.publicAnnouncementImage = null;
      ui.publicAnnouncementType = 'announcement';
      ui.publicAnnouncementPinned = false;
      ui.publicAnnouncementSendWebhook = true;
      renderActiveView();
      if (webhookResult && webhookResult.requested) {
        if (webhookResult.sent) showToast('Anuncio publicado y enviado al webhook', 'success');
        else showToast(`Anuncio publicado, pero el webhook falló: ${webhookResult.error || 'error desconocido'}`, 'error');
      } else {
        showToast('Anuncio publicado en la página pública', 'success');
      }
    }
  }

  function handlePublicAnnouncementImageSelect(input) {
    const file = input && input.files && input.files[0];
    if (!file) return;
    const allowed = ['image/png', 'image/jpeg', 'image/webp', 'image/gif'];
    if (!allowed.includes(String(file.type || '').toLowerCase())) {
      showToast('Formato no admitido: usa PNG, JPG, WebP o GIF.', 'error');
      input.value = '';
      return;
    }
    const maxBytes = 4 * 1024 * 1024;
    if (file.size > maxBytes) {
      showToast('La imagen es demasiado grande (máximo 4 MB).', 'error');
      input.value = '';
      return;
    }
    const reader = new FileReader();
    reader.onload = () => {
      const dataUrl = String(reader.result || '');
      if (!dataUrl.startsWith('data:image/')) {
        showToast('No se pudo leer la imagen.', 'error');
        return;
      }
      ui.publicAnnouncementImage = { name: file.name, dataUrl };
      renderActiveView();
    };
    reader.onerror = () => showToast('No se pudo leer la imagen.', 'error');
    reader.readAsDataURL(file);
  }

  async function submitServerAddressForm(form) {
    const input = $('#server-address-input', form);
    const address = input ? input.value.trim() : '';
    const ok = await performAction(() => api.setServerAddress(address), address ? 'Dirección del servidor actualizada' : 'Dirección restablecida a la del add-on');
    if (ok) {
      delete ui.drafts['server-address-input'];
      renderActiveView();
    }
  }

  function confirmDeletePublicAnnouncement(id) {
    if (!id) return;
    openConfirm({
      tone: 'warn',
      iconName: 'trash',
      title: '¿Eliminar este anuncio público?',
      message: 'Dejará de mostrarse en la página pública <code>/status</code>. Esta acción no se puede deshacer.',
      confirmText: 'Sí, eliminar',
      onConfirm: () => performAction(() => api.deletePublicAnnouncement(id), 'Anuncio eliminado'),
    });
  }

  async function loadConfigFile() {
    const select = $('#config-file-select');
    const name = select ? select.value : 'server.properties';
    ui.drafts['config-file-select'] = name;
    const ok = await performAction(async () => {
      const data = await api.readConfigFile(name);
      const result = (data && data.result) || data || {};
      ui.drafts['config-editor'] = result.content || '';
      return true;
    }, null);
    if (ok) {
      showToast(`Archivo ${name} cargado`, 'success');
      renderActiveView();
    }
  }

  async function saveConfigFile() {
    const select = $('#config-file-select');
    const name = select ? select.value : 'server.properties';
    const editor = $('#config-editor');
    const content = editor ? editor.value : (ui.drafts['config-editor'] || '');
    await performAction(async () => {
      await api.writeConfigFile(name, content);
      return true;
    }, `Archivo ${name} guardado (se guardó copia previa)`);
  }

  /* ------------------------------------------------------------------------
     Eventos globales
     ------------------------------------------------------------------------ */
  function handleClick(event) {
    const target = event.target instanceof Element ? event.target.closest('[data-action]') : null;
    if (!target || target.disabled) return;

    const requiredPermission = ACTION_PERMS[target.dataset.action];
    if (requiredPermission && !can(requiredPermission)) {
      permissionDeniedToast();
      return;
    }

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
        handleRestartClick();
        break;
      case 'open-datapacks':
        openDatapacksModal();
        break;
      case 'open-resourcepack':
        openResourcepackModal();
        break;
      case 'toggle-theme':
        toggleTheme();
        break;
      case 'dismiss-last-error':
        performAction(() => api.dismissLastError(), null);
        break;
      case 'swap-activate':
        performAction(() => api.activateSwap(), 'Swap activada');
        break;
      case 'swap-deactivate':
        confirmDeactivateSwap();
        break;
      case 'swap-delete':
        confirmDeleteSwap();
        break;
      case 'datapack-delete':
        confirmDatapackDelete(target.dataset.worldId, target.dataset.name);
        break;
      case 'logout':
        handleLogout();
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
      case 'open-bossbar-announce':
        openAnnounceModal('bossbar');
        break;
      case 'soft-shutdown':
        openSoftShutdownModal();
        break;
      case 'soft-return':
        openSoftReturnModal();
        break;
      case 'repair-gateway':
        performAction(() => api.repairGateway(), 'Pasarela de mantenimiento reactivada');
        break;
      case 'edit-maintenance':
        openMaintenanceModal();
        break;
      case 'open-create-world':
        openCreateWorldModal();
        break;
      case 'open-create-instance':
        openCreateInstanceModal({
          port: target.dataset.port ? Number(target.dataset.port) : null,
          worldId: target.dataset.worldId || null,
        });
        break;
      case 'instance-start':
        handleStartInstance(target.dataset.instanceId);
        break;
      case 'instance-stop':
        handleStopInstance(target.dataset.instanceId);
        break;
      case 'instance-edit-memory':
        openEditInstanceModal(target.dataset.instanceId);
        break;
      case 'instance-sync':
        handleSyncInstance(target.dataset.instanceId);
        break;
      case 'instance-toggle-protect':
        handleToggleProtect(target.dataset.instanceId, target.dataset.protected === 'true');
        break;
      case 'instance-delete':
        handleDeleteInstance(target.dataset.instanceId);
        break;
      case 'dismiss-watchdog':
        performAction(() => api.dismissWatchdog(), null);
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
      case 'player-msg':
        openPlayerMessageModal(target.dataset.player);
        break;
      case 'player-moderate':
        openPlayerModerateModal(target.dataset.player);
        break;
      case 'player-pardon':
        confirmPardon(target.dataset.player);
        break;
      case 'playtime-reset':
        confirmResetPlaytime();
        break;
      case 'backup-now':
        performAction(() => api.backupNow('manual'), 'Backup iniciado');
        break;
      case 'backup-delete':
        confirmDeleteBackup(target.dataset.name);
        break;
      case 'backup-restore':
        confirmRestoreBackup(target.dataset.name);
        break;
      case 'profile-apply': {
        const id = target.dataset.id;
        const sel = document.querySelector(`[data-profile-target="${CSS.escape(id)}"]`);
        confirmApplyProfile(id, sel ? sel.value : 'primary');
        break;
      }
      case 'profile-delete':
        confirmDeleteProfile(target.dataset.id);
        break;
      case 'scheduler-toggle':
        performAction(() => api.updateScheduledTask(target.dataset.id, { enabled: target.dataset.enabled === 'true' }), target.dataset.enabled === 'true' ? 'Tarea activada' : 'Tarea pausada');
        break;
      case 'scheduler-run':
        performAction(() => api.runScheduledTask(target.dataset.id), 'Tarea ejecutada');
        break;
      case 'scheduler-delete':
        confirmDeleteTask(target.dataset.id);
        break;
      case 'alert-dismiss':
        performAction(() => api.dismissAlert(target.dataset.id), null);
        break;
      case 'server-start':
        performAction(() => api.startServer(), 'Servidor iniciado');
        break;
      case 'server-stop':
        confirmStopServer();
        break;
      case 'vacation-enable': {
        const input = document.querySelector('#vacation-message-input');
        const message = input ? input.value.trim() : '';
        openConfirm({
          tone: 'warn', iconName: 'moon', title: '¿Activar el modo vacaciones?',
          message: 'Se guardará el mundo y se detendrá el servidor principal. El aviso de vacaciones se mostrará en el panel; podrás salir manualmente o programar una tarea «Encender servidor principal».',
          confirmText: 'Sí, activar',
          onConfirm: () => performAction(() => api.enableVacation(message), 'Modo vacaciones activado'),
        });
        break;
      }
      case 'vacation-disable':
        performAction(() => api.disableVacation(false), 'Modo vacaciones desactivado');
        break;
      case 'vacation-exit-start':
        performAction(() => api.disableVacation(true), 'Modo vacaciones desactivado; servidor iniciado');
        break;
      case 'addon-refresh-health':
        performAction(() => api.refreshAddonHealth(), 'Salud de plugins/mods revisada');
        break;
      case 'addon-check-updates':
        performAction(() => api.checkAddonUpdates(), 'Búsqueda de actualizaciones completada');
        break;
      case 'addon-toggle':
        performAction(() => api.toggleAddon(target.dataset.kind, target.dataset.name), 'Estado cambiado (reinicia el servidor)');
        break;
      case 'addon-delete':
        confirmDeleteAddon(target.dataset.kind, target.dataset.name);
        break;
      case 'addon-update':
        confirmAddonUpdate(target.dataset.kind, target.dataset.name);
        break;
      case 'server-update-check':
        performAction(() => api.checkServerUpdate(), 'Comprobación completada');
        break;
      case 'server-update-apply':
        confirmServerUpdate();
        break;
      case 'map-refresh':
        performAction(() => api.refreshMap(), 'Posiciones actualizadas');
        break;
      case 'tool-pregen-start': {
        const radius = Number((document.querySelector('#chunky-radius-input') || {}).value || 1000);
        performAction(() => api.runTool('pregen_start', { radius }), 'Pre-generación iniciada');
        break;
      }
      case 'tool-pregen-status':
        performAction(() => api.runTool('pregen_status'), 'Estado consultado');
        break;
      case 'tool-pregen-pause':
        performAction(() => api.runTool('pregen_pause'), 'Pre-generación pausada');
        break;
      case 'tool-pregen-cancel':
        performAction(() => api.runTool('pregen_cancel'), 'Pre-generación cancelada');
        break;
      case 'tool-lag-health':
        performAction(() => api.runTool('lag_health'), 'Informe de Spark recibido');
        break;
      case 'tool-lag-start':
        performAction(() => api.runTool('lag_start'), 'Perfilado de Spark iniciado');
        break;
      case 'tool-lag-stop':
        performAction(() => api.runTool('lag_stop'), 'Perfilado de Spark detenido');
        break;
      case 'tool-cleanup-items':
        confirmCleanupItems();
        break;
      case 'tool-save-all':
        performAction(() => api.runTool('save_all'), 'Mundo guardado');
        break;
      case 'config-load':
        loadConfigFile();
        break;
      case 'config-save':
        saveConfigFile();
        break;
      case 'user-create':
        openUserModal();
        break;
      case 'user-edit':
        openUserModal(target.dataset.username || '');
        break;
      case 'user-delete':
        confirmDeleteUser(target.dataset.username || '');
        break;
      case 'public-announcement-delete':
        confirmDeletePublicAnnouncement(target.dataset.id || '');
        break;
      case 'public-announcement-image-clear':
        ui.publicAnnouncementImage = null;
        renderActiveView();
        break;
      case 'public-announcement-pin': {
        const nextPinned = target.dataset.pinned !== 'true';
        performAction(() => api.setPublicAnnouncementPin(target.dataset.id || '', nextPinned), nextPinned ? 'Anuncio fijado' : 'Anuncio desfijado');
        break;
      }
      case 'public-announcement-webhook': {
        const announcementId = target.dataset.id || '';
        performAction(async () => {
          const res = await api.sendPublicAnnouncementWebhook(announcementId);
          const wr = res && res.result && res.result.webhookResult;
          if (wr && wr.sent) showToast('Anuncio enviado al webhook', 'success');
          else showToast(`No se pudo enviar al webhook: ${(wr && wr.error) || 'error desconocido'}`, 'error');
          return res;
        }, null);
        break;
      }
      case 'server-address-reset':
        delete ui.drafts['server-address-input'];
        performAction(() => api.setServerAddress(''), 'Dirección restablecida a la del add-on');
        break;
      case 'totp-setup':
        openTotpSetupModal();
        break;
      case 'chat-token-regen':
        openConfirm({
          tone: 'warn', iconName: 'rotate', title: '¿Regenerar el token del puente de chat?',
          message: 'El token anterior dejará de funcionar; tendrás que actualizarlo en tu bot externo.',
          confirmText: 'Sí, regenerar',
          onConfirm: () => performAction(() => api.updateIntegrations({ regenerateChatToken: true }), 'Token regenerado'),
        });
        break;
      default:
        break;
    }
  }

  function handleSubmit(event) {
    const form = event.target instanceof Element ? event.target.closest('form[data-form]') : null;
    if (!form) return;
    event.preventDefault();

    const requiredPermission = FORM_PERMS[form.dataset.form];
    if (requiredPermission && !can(requiredPermission)) {
      permissionDeniedToast();
      return;
    }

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
      case 'primary-memory-form':
        submitPrimaryMemoryForm(form);
        break;
      case 'swap-create-form':
        submitSwapCreateForm(form);
        break;
      case 'profile-save-form':
        submitProfileSaveForm(form);
        break;
      case 'scheduler-add-form':
        submitSchedulerAddForm(form);
        break;
      case 'integrations-form':
        submitIntegrationsForm(form);
        break;
      case 'totp-disable-form':
        submitTotpDisableForm(form);
        break;
      case 'password-form':
        submitPasswordForm(form);
        break;
      case 'user-form':
        submitUserForm(form);
        break;
      case 'public-announcement-form':
        submitPublicAnnouncementForm(form);
        break;
      case 'server-address-form':
        submitServerAddressForm(form);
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
      if (target.id === 'console-filter') renderActiveView();
    }
  }

  function handleChange(event) {
    const target = event.target;
    if (!(target instanceof HTMLElement)) return;
    if (target.id === 'console-level') {
      ui.drafts['console-level'] = target.value;
      renderActiveView();
      return;
    }
    if (target.id === 'pub-ann-type') {
      ui.publicAnnouncementType = target.value || 'announcement';
      return;
    }
    if (target.id === 'pub-ann-pinned') {
      ui.publicAnnouncementPinned = Boolean(target.checked);
      return;
    }
    if (target.id === 'pub-ann-webhook') {
      ui.publicAnnouncementSendWebhook = Boolean(target.checked);
      return;
    }
    if (target.id === 'pub-ann-image') {
      if (!can('content.manage')) {
        permissionDeniedToast();
        target.value = '';
        return;
      }
      handlePublicAnnouncementImageSelect(target);
      return;
    }
    if (target.matches && target.matches('[data-addon-upload]')) {
      if (!can('system.manage')) {
        permissionDeniedToast();
        target.value = '';
        return;
      }
      uploadAddonFile(target);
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
      real.onAuthLost = () => {
        showAuthScreen('Tu sesión expiró. Vuelve a iniciar sesión.');
      };
      const connected = await real.connect();
      if (connected) {
        ui.authEnabled = Boolean(real.authEnabled);
        ui.authUser = real.authUser || '';
        ui.authRole = real.authRole || '';
        ui.authRoleLabel = real.authRoleLabel || '';
        ui.authPermissions = Array.isArray(real.authPermissions) ? real.authPermissions.slice() : [];
        return real;
      }
      if (real.pendingAuth) {
        ui.authEnabled = true;
        return real;
      }
    }
    return new window.MockMinecraftApi();
  }

  function startPanel(apiInstance) {
    if (panelStarted) return;
    panelStarted = true;
    setAppHidden(false);
    window.mcApi = apiInstance; // útil para depurar desde la consola del navegador
    ui.totpEnabled = Boolean(apiInstance.totpEnabled);

    apiInstance.subscribe((state) => {
      if (!state) return;
      const authRoot = $('#auth-root');
      if (authRoot && !authRoot.hidden) hideAuthScreen();
      applySessionFromState(state);
      ui.state = state;
      updateChrome(state);
      updateTopbarMeta();
      renderActiveView();
    });

    // Métricas "en vivo": cada 2 s se actualizan los números sin re-renderizar
    // la vista, para no perder el foco mientras escribes en un formulario.
    // En modo real, tickMetrics() consulta `api/state`; solo emite si cambia
    // algo estructural (jugadores, logs, mundo, etc.).
    if (!metricsTimer) {
      metricsTimer = setInterval(async () => {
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
  }

  async function init() {
    modalRoot = $('#modal-root');
    toastRoot = $('#toast-root');
    initTheme();

    document.addEventListener('click', handleClick);
    document.addEventListener('submit', handleSubmit);
    document.addEventListener('input', handleInput);
    document.addEventListener('change', handleChange);
    document.addEventListener('keydown', handleKeydown);

    const params = new URLSearchParams(window.location.search);
    const isHttp = window.location.protocol === 'http:' || window.location.protocol === 'https:';
    if (isHttp && params.get('demo') !== '1') setAppHidden(true); // sin parpadeo antes de decidir login/demo

    api = await selectApi();
    if (api && api.pendingAuth) {
      showAuthScreen();
      return;
    }
    startPanel(api);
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
