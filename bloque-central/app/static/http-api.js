/* ==========================================================================
   Bloque Central · Adaptador real para el add-on de Home Assistant
   --------------------------------------------------------------------------
   Implementa la misma interfaz que MockMinecraftApi, pero hablando con la API
   del backend (server.py) mediante fetch() relativo:
       GET  api/health
       POST api/auth/login   { username, password }
       POST api/auth/logout
       GET  api/state
       POST api/action   { type, ... }
       POST api/restart
       POST api/worlds/create
       POST api/worlds/switch
       POST api/worlds/delete
       POST api/server/profile
       GET  api/server-icon
       POST api/playit/restart
       POST api/instances/estimate | create | start | stop | update | delete | sync
       POST api/instances/primary-memory
       POST api/watchdog/dismiss
       POST api/soft/options | shutdown | return | bossbar | maintenance | restart
       POST api/datapacks/list | upload | delete
       POST api/resourcepack/get | upload | apply | delete
       GET  resourcepack/<token>/<archivo>.zip  (público, sin login)
   Al servirse dentro del add-on (ingress), las rutas relativas funcionan sin
   saber el token ni el prefijo del ingress.
   ========================================================================== */
(() => {
  'use strict';

  const PLAYER_NAME_RE = /^[A-Za-z0-9_]{3,16}$/;

  const RESTART_STEPS = [
    { key: 'save', label: 'Guardando mundo', detail: 'save-all antes de apagar' },
    { key: 'stop', label: 'Deteniendo servidor', detail: 'stop limpio por RCON' },
    { key: 'start', label: 'Iniciando contenedor', detail: 'Docker levanta mc-server otra vez' },
    { key: 'wait', label: 'Esperando conexión', detail: 'Comprobando salud del servidor' },
  ];

  const WORLD_SWITCH_STEPS = [
    { key: 'save', label: 'Guardando y deteniendo el servidor', detail: 'save-all y stop por RCON' },
    { key: 'park', label: 'Guardando mundo actual', detail: 'Moviendo sus carpetas al almacén' },
    { key: 'activate', label: 'Activando mundo destino', detail: 'Colocando sus carpetas en su sitio' },
    { key: 'start', label: 'Iniciando servidor', detail: 'Docker levanta mc-server de nuevo' },
    { key: 'wait', label: 'Esperando conexión', detail: 'Comprobando que RCON responda' },
  ];

  const WORLD_CREATE_STEPS = [
    { key: 'save', label: 'Guardando y deteniendo el servidor', detail: 'save-all y stop por RCON' },
    { key: 'park', label: 'Guardando mundo actual', detail: 'Moviendo sus carpetas al almacén' },
    { key: 'create', label: 'Preparando mundo nuevo', detail: 'Se generará con semilla aleatoria al arrancar' },
    { key: 'start', label: 'Iniciando servidor', detail: 'Docker levanta mc-server de nuevo' },
    { key: 'wait', label: 'Esperando conexión', detail: 'Generando el mundo y comprobando RCON' },
  ];

  const DELETE_STEPS = [
    { key: 'check', label: 'Comprobando mundo', detail: 'Verificando que no esté activo' },
    { key: 'delete', label: 'Borrando archivos del mundo', detail: 'Eliminando sus carpetas del almacén' },
  ];

  const PROFILE_STEPS = [
    { key: 'save', label: 'Guardando y deteniendo el servidor', detail: 'save-all y stop por RCON' },
    { key: 'apply', label: 'Aplicando descripción e icono', detail: 'Editando server.properties y server-icon.png' },
    { key: 'start', label: 'Iniciando servidor', detail: 'Docker levanta mc-server de nuevo' },
    { key: 'wait', label: 'Esperando conexión', detail: 'Comprobando que RCON responda' },
  ];

  const SOFT_SHUTDOWN_STEPS = [
    { key: 'prepare', label: 'Preparando el mundo destino', detail: 'Iniciando la instancia secundaria y aceptando transferencias' },
    { key: 'notice', label: 'Mostrando la barra de jefe', detail: 'Avisando a los jugadores conectados' },
    { key: 'transfer', label: 'Transfiriendo jugadores', detail: 'Enviando a todos al mundo destino' },
    { key: 'stop', label: 'Apagando el servidor principal', detail: 'Guardando el mundo y deteniendo mc-server' },
    { key: 'maintenance', label: 'Activando el modo mantenimiento', detail: 'Mostrando el mensaje y redirigiendo la dirección original al mundo de espera' },
    { key: 'save', label: 'Guardando estado', detail: 'El servidor principal queda apagado suavemente' },
  ];

  const SOFT_RETURN_STEPS = [
    { key: 'prepare', label: 'Preparando la devolución', detail: 'Liberando el puerto original sin cortar a los jugadores conectados' },
    { key: 'start', label: 'Iniciando el servidor principal', detail: 'Deteniendo mantenimiento, arrancando mc-server y esperando RCON' },
    { key: 'transfer', label: 'Avisando y devolviendo a todos', detail: 'Barra de jefe en el mundo destino y transferencia al mundo original' },
    { key: 'finish', label: 'Finalizando', detail: 'Servidor principal de vuelta en línea' },
  ];

  const SOFT_RESTART_STEPS = [
    { key: 'prepare', label: 'Preparando el mundo de espera', detail: 'Iniciando la instancia y aceptando transferencias' },
    { key: 'transfer', label: 'Avisando y transfiriendo jugadores', detail: 'Barra de jefe y paso al mundo de espera' },
    { key: 'stop', label: 'Deteniendo el servidor principal', detail: 'Guardando el mundo para aplicar los cambios' },
    { key: 'maintenance', label: 'Activando el modo mantenimiento', detail: 'La dirección original redirige al mundo de espera' },
    { key: 'start', label: 'Iniciando el servidor principal', detail: 'Esperando a que RCON responda' },
    { key: 'check', label: 'Comprobando mods y datapacks', detail: 'Verificando instalación y errores de carga' },
    { key: 'return', label: 'Devolviendo a los jugadores', detail: 'Volviendo al mundo original si todo está correcto' },
  ];

  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const clone = (value) => (value === undefined || value === null ? value : JSON.parse(JSON.stringify(value)));

  class HttpMinecraftApi {
    constructor(base = 'api') {
      this.base = String(base || 'api').replace(/\/+$/, '');
      this._listeners = new Set();
      this._state = null;
      this._signatureValue = null;
      this._polling = false;
      this._refreshSeq = 0;
      this.authEnabled = false;
      this.authenticated = false;
      this.authUser = '';
      this.authRole = '';
      this.authRoleLabel = '';
      this.authPermissions = [];
      this.totpEnabled = false;
      this.pendingAuth = false;
      this._authLostNotified = false;
      this.onAuthLost = null;
    }

    _applySession(session) {
      if (!session || typeof session !== 'object') return;
      if (session.user) this.authUser = session.user;
      if (session.role) this.authRole = session.role;
      if (session.roleLabel) this.authRoleLabel = session.roleLabel;
      if (Array.isArray(session.permissions)) this.authPermissions = session.permissions.slice();
      if (typeof session.totpEnabled === 'boolean') this.totpEnabled = session.totpEnabled;
    }

    _notifyAuthLost() {
      if (this._authLostNotified) return;
      this._authLostNotified = true;
      this._state = null;
      this._signatureValue = null;
      this.authenticated = false;
      this.authRole = '';
      this.authRoleLabel = '';
      this.authPermissions = [];
      if (typeof this.onAuthLost === 'function') {
        try { this.onAuthLost(); } catch (err) { console.error('[http-api] onAuthLost error:', err); }
      }
    }

    /* ----------------------------- transporte ----------------------------- */
    async _request(path, options = {}) {
      const opts = {
        cache: 'no-store',
        credentials: 'same-origin',
        ...options,
      };
      if (options.body !== undefined && options.body !== null) {
        opts.headers = {
          'Content-Type': 'application/json',
          ...(options.headers || {}),
        };
      }

      let response;
      try {
        response = await fetch(`${this.base}/${path}`, opts);
      } catch (_) {
        throw new Error('No se pudo conectar con el panel. Revisa que el add-on esté iniciado.');
      }

      let data = null;
      try { data = await response.json(); } catch (_) { data = null; }

      if (!response.ok) {
        const message = data && data.error ? data.error : `Error HTTP ${response.status}`;
        const error = new Error(message);
        error.status = response.status;
        error.data = data || null;
        error.totpRequired = Boolean(data && data.totpRequired);
        error.retryAfterSeconds = data && data.retryAfterSeconds ? data.retryAfterSeconds : null;
        if (response.status === 401 && data && data.totpRequired) {
          this.totpEnabled = true;
        }
        if (
          response.status === 401 && data && data.authRequired
          && path !== 'auth/login' && path !== 'health'
        ) {
          this._notifyAuthLost();
        }
        throw error;
      }
      if (data && data.ok === false && !('state' in data)) {
        throw new Error(data.error || 'La operación no se pudo completar.');
      }
      return data;
    }

    /* --------------------------- conexión / estado ------------------------- */
    async health() {
      const health = await this._request('health');
      if (health && health.ok === true) {
        this.authEnabled = Boolean(health.authEnabled);
        this.authenticated = Boolean(health.authenticated);
        this.authUser = health.authUser || '';
        this.authRole = health.authRole || '';
        this.authRoleLabel = health.authRoleLabel || '';
        this.authPermissions = Array.isArray(health.authPermissions) ? health.authPermissions.slice() : [];
        this.totpEnabled = Boolean(health.totpEnabled);
        this.pendingAuth = Boolean(health.authRequired);
      }
      return health;
    }

    async connect() {
      try {
        const health = await this.health();
        if (!health || health.ok !== true) return false;
        if (health.authRequired && !health.authenticated) {
          this.pendingAuth = true;
          return false;
        }
        const data = await this._request('state');
        if (!data || !data.state) return false;
        this.pendingAuth = false;
        this._authLostNotified = false;
        this.authenticated = true;
        this.authUser = health.authUser || this.authUser || '';
        if (health.authRole) this.authRole = health.authRole;
        if (health.authRoleLabel) this.authRoleLabel = health.authRoleLabel;
        if (Array.isArray(health.authPermissions)) this.authPermissions = health.authPermissions.slice();
        this._applyState(data.state, true);
        return true;
      } catch (_) {
        return false;
      }
    }

    async login(username, password, totp = '') {
      const data = await this._request('auth/login', {
        method: 'POST',
        body: JSON.stringify({
          username: String(username ?? ''),
          password: String(password ?? ''),
          totp: String(totp ?? ''),
        }),
      });
      if (data && data.ok) {
        this._authLostNotified = false;
        this.pendingAuth = false;
        this.authEnabled = true;
        this.authenticated = true;
        this.authUser = data.user || '';
        this.authRole = data.role || '';
        this.authRoleLabel = data.roleLabel || '';
        this.authPermissions = Array.isArray(data.permissions) ? data.permissions.slice() : [];
        if (data.state) this._applyState(data.state, true);
      }
      return data || {};
    }

    async logout() {
      try {
        await this._request('auth/logout', { method: 'POST', body: '{}' });
      } finally {
        this._state = null;
        this._signatureValue = null;
        this.authenticated = false;
        this.authRole = '';
        this.authRoleLabel = '';
        this.authPermissions = [];
        this._authLostNotified = false;
      }
      return true;
    }

    getState() {
      return this._state ? clone(this._state) : null;
    }

    subscribe(fn) {
      this._listeners.add(fn);
      if (this._state) fn(this.getState());
      return () => this._listeners.delete(fn);
    }

    _emit() {
      const snapshot = this.getState();
      for (const fn of Array.from(this._listeners)) {
        try { fn(snapshot); } catch (err) { console.error('[http-api] listener error:', err); }
      }
    }

    /**
     * Firma "estructural" del estado: ignoramos las métricas que cambian cada
     * segundo (uptime, TPS, CPU, RAM, ping, sesión, reloj) para no re-renderizar
     * toda la vista en cada poll. Esas métricas las pinta refreshLiveUI().
     */
    _signature(state) {
      const s = state || {};
      const server = s.server || {};
      const world = s.world || {};
      const meta = s.meta || {};
      const restart = meta.restart ? {
        active: Boolean(meta.restart.active),
        step: meta.restart.step,
        done: Boolean(meta.restart.done),
        error: meta.restart.error || null,
      } : null;
      const worldOp = meta.worldOp ? {
        active: Boolean(meta.worldOp.active),
        type: meta.worldOp.type || '',
        step: meta.worldOp.step,
        done: Boolean(meta.worldOp.done),
        error: meta.worldOp.error || null,
        targetId: meta.worldOp.targetId || '',
      } : null;
      const softOp = meta.softOp ? {
        active: Boolean(meta.softOp.active),
        type: meta.softOp.type || '',
        step: meta.softOp.step,
        done: Boolean(meta.softOp.done),
        error: meta.softOp.error || null,
        message: meta.softOp.message || '',
      } : null;
      const lastError = meta.lastError ? {
        id: meta.lastError.id || '',
        source: meta.lastError.source || '',
        operation: meta.lastError.operation || '',
        message: meta.lastError.message || '',
      } : null;
      const profileOp = meta.profileOp ? {
        active: Boolean(meta.profileOp.active),
        step: meta.profileOp.step,
        done: Boolean(meta.profileOp.done),
        error: meta.profileOp.error || null,
      } : null;
      const worlds = s.worlds || {};
      const playit = s.playit || {};
      const instances = s.instances || {};
      const instancePrimary = instances.primary || {};
      const instanceSettings = instances.settings || {};
      const ram = s.ram || {};
      const swap = s.swap || {};
      const watchdog = s.watchdog || {};
      const panel = s.panel || {};
      const publicTunnel = panel.publicTunnel || null;
      const soft = s.soft || {};
      const healthCheck = s.healthCheck || null;

      return JSON.stringify({
        session: s.session ? `${s.session.user || ''}|${s.session.role || ''}|${(s.session.permissions || []).join(',')}|${s.session.totpEnabled ? '1' : '0'}` : null,
        users: (s.users || []).map((u) => `${u.username}|${u.role}|${u.builtin}|${u.totpEnabled ? '1' : '0'}`),
        server: {
          state: server.state,
          name: server.name,
          motd: server.motd,
          address: server.address,
          addressDefault: server.addressDefault || '',
          addressCustom: Boolean(server.addressCustom),
          version: server.version,
          runtime: server.runtime,
          memory: server.memory,
          maxPlayers: server.maxPlayers,
          iconUrl: server.iconUrl || null,
          broadcastRconToOps: server.broadcastRconToOps === undefined ? null : server.broadcastRconToOps,
        },
        world: {
          name: world.name,
          time: world.time,
          weather: world.weather,
          difficulty: world.difficulty,
          day: world.day === undefined ? null : world.day,
        },
        players: (s.players || []).map((p) => p.name),
        ops: s.ops || [],
        whitelist: s.whitelist || {},
        worlds: {
          activeId: worlds.activeId || null,
          items: (worlds.items || []).map((w) => `${w.id}|${w.name}|${w.createdAt || ''}|${w.lastPlayedAt || ''}`),
        },
        playit: {
          container: playit.container || '',
          agentRunning: Boolean(playit.agentRunning),
          agentStatus: playit.agentStatus || '',
          image: playit.image || '',
          agentKeyConfigured: Boolean(playit.agentKeyConfigured),
          agentKeyOk: playit.agentKeyOk === undefined ? null : playit.agentKeyOk,
          agentError: playit.agentError || null,
          containerError: playit.containerError || null,
          apiKeyConfigured: Boolean(playit.apiKeyConfigured),
          apiKeyOk: playit.apiKeyOk === undefined ? null : playit.apiKeyOk,
          apiError: playit.apiError || null,
          tunnels: (playit.tunnels || []).map((t) => `${t.id}|${t.name}|${t.domain}|${t.active}|${t.disabledReason || ''}|${t.localIp}|${t.localPort}|${t.proto}|${t.tunnelType}`),
        },
        soft: {
          active: Boolean(soft.active),
          destinationId: soft.destinationId || '',
          destinationName: soft.destinationName || '',
          destinationPort: soft.destinationPort || null,
          destinationHost: soft.destinationHost || '',
          destinationTransferPort: soft.destinationTransferPort || null,
          primaryTarget: soft.primaryTarget ? `${soft.primaryTarget.host}:${soft.primaryTarget.port}` : '',
          lastReturnAt: soft.lastReturnAt || null,
          lastDestinationName: soft.lastDestinationName || null,
          gatewayRunning: Boolean(soft.gatewayRunning),
          gatewayAlert: soft.gatewayAlert ? `${soft.gatewayAlert.at || ''}|${soft.gatewayAlert.message || ''}` : null,
        },
        healthCheck: healthCheck ? {
          ok: Boolean(healthCheck.ok),
          checkedAt: healthCheck.checkedAt || null,
          errors: healthCheck.errors || [],
          datapacks: healthCheck.datapacks || [],
          modsCount: healthCheck.modsCount || 0,
        } : null,
        healthCheckOk: healthCheck ? Boolean(healthCheck.ok) : null,
        panel: {
          publicPort: panel.publicPort === undefined ? null : panel.publicPort,
          publicTarget: panel.publicTarget || '',
          publicUrl: panel.publicUrl || '',
          publicTunnel: publicTunnel ? `${publicTunnel.id}|${publicTunnel.name}|${publicTunnel.domain}|${publicTunnel.active}|${publicTunnel.tunnelType || ''}|${publicTunnel.localPort}` : null,
        },
        instances: {
          primary: `${instancePrimary.port || ''}|${instancePrimary.worldId || ''}|${instancePrimary.worldName || ''}|${instancePrimary.memoryGb || ''}|${instancePrimary.engine || ''}|${instancePrimary.modsCount || 0}|${instancePrimary.pluginsCount || 0}`,
          items: (instances.items || []).map((i) => `${i.id}|${i.name}|${i.worldId}|${i.worldName}|${i.port}|${i.memoryGb}|${i.protected}|${i.pausedByWatchdog}|${i.state}|${i.running}|${i.oomKilled}|${i.exists}|${i.engine}|${i.pausedAt || ''}`),
          primaryMemoryGb: instanceSettings.primaryMemoryGb === undefined ? null : instanceSettings.primaryMemoryGb,
        },
        ram: {
          ok: Boolean(ram.ok),
          level: ram.level || 'unknown',
          totalKnown: Boolean(ram.totalKnown),
          availableKnown: Boolean(ram.availableKnown),
          totalGb: ram.totalGb === undefined ? null : ram.totalGb,
          reserveHaGb: ram.reserveHaGb === undefined ? null : ram.reserveHaGb,
          criticalThresholdGb: ram.criticalThresholdGb === undefined ? null : ram.criticalThresholdGb,
          warningThresholdGb: ram.warningThresholdGb === undefined ? null : ram.warningThresholdGb,
          swapTotalGb: ram.swapTotalGb === undefined ? null : ram.swapTotalGb,
          source: ram.source || '',
          ncpu: ram.ncpu === undefined ? null : ram.ncpu,
          mismatch: Boolean(ram.mismatch),
          error: ram.error || null,
        },
        swap: {
          totalGb: swap.totalGb === undefined ? null : swap.totalGb,
          alert: swap.alert ? `${swap.alert.active}|${swap.alert.at || ''}` : null,
          file: swap.file ? `${swap.file.exists}|${swap.file.active}|${swap.file.sizeGb}` : null,
        },
        watchdog: {
          enabled: Boolean(watchdog.enabled),
          reserveHaGb: watchdog.reserveHaGb === undefined ? null : watchdog.reserveHaGb,
          criticalGb: watchdog.criticalGb === undefined ? null : watchdog.criticalGb,
          criticalThresholdGb: watchdog.criticalThresholdGb === undefined ? null : watchdog.criticalThresholdGb,
          warningThresholdGb: watchdog.warningThresholdGb === undefined ? null : watchdog.warningThresholdGb,
          alert: watchdog.alert ? `${watchdog.alert.id}|${watchdog.alert.level}|${watchdog.alert.message}` : null,
          lastAction: watchdog.lastAction ? `${watchdog.lastAction.at}|${watchdog.lastAction.type}|${watchdog.lastAction.instanceId}|${watchdog.lastAction.availableBeforeGb}` : null,
        },
        logs: (s.logs || []).map((l) => `${l.ts}|${l.level}|${l.text}`),
        extras: (() => {
          const e = s.extras || {};
          const pt = e.playtime || {};
          const backups = e.backups || {};
          const stats = e.stats || {};
          return {
            playtime: (pt.items || []).map((i) => `${i.name}|${i.online}|${i.sessions}|${Math.floor((i.totalSeconds - i.sessionSeconds) / 60)}|${i.rank}`),
            events: (pt.events || []).slice(-5).map((ev) => `${ev.ts}|${ev.name}|${ev.type}`),
            backupOp: backups.op ? `${backups.op.active}|${backups.op.done}|${backups.op.step}|${backups.op.error || ''}|${backups.op.name || ''}` : null,
            restoreOp: backups.restoreOp ? `${backups.restoreOp.active}|${backups.restoreOp.done}|${backups.restoreOp.step}|${backups.restoreOp.error || ''}` : null,
            backups: (backups.items || []).map((b) => `${b.name}|${b.sizeBytes}|${b.createdAt}`),
            tasks: (e.scheduler && e.scheduler.tasks || []).map((t) => `${t.id}|${t.type}|${t.enabled}|${t.time}|${t.intervalMinutes}|${t.message || ''}|${t.minutes || ''}|${t.lastRun || ''}`),
            alerts: (e.alerts || []).map((a) => `${a.id}|${a.level}|${a.message}`),
            addons: ['plugins', 'mods'].map((k) => (e.addons && e.addons[k] || []).map((x) => `${x.kind}|${x.file}|${x.enabled}|${x.sizeBytes}|${x.metadata && x.metadata.version || ''}|${(x.missingDependencies || []).join(',')}`).join(',')).join('||'),
            addonHealth: JSON.stringify((e.addons && e.addons.health) || {}),
            addonUpdates: Object.keys((e.addons && e.addons.updates) || {}).sort().map((k) => `${k}|${e.addons.updates[k].latestVersion}|${e.addons.updates[k].source || ''}`),
            addonsCheckedAt: (e.addons && e.addons.checkedAt) || null,
            serverUpdate: e.serverUpdate ? `${e.serverUpdate.available}|${e.serverUpdate.latestVersion}|${e.serverUpdate.latestBuild}|${e.serverUpdate.error || ''}|${e.serverUpdate.op ? e.serverUpdate.op.active + '|' + e.serverUpdate.op.done + '|' + (e.serverUpdate.op.error || '') : ''}` : null,
            profiles: (e.profiles || []).map((p) => `${p.id}|${p.name}|${p.sizeBytes}|${p.createdAt}`),
            profileOp: e.profileOp ? `${e.profileOp.active}|${e.profileOp.done}|${e.profileOp.step}|${e.profileOp.error || ''}` : null,
            moderation: (e.moderation && e.moderation.banned || []).map((b) => `${b.name}|${b.reason}|${b.expires || ''}`),
            tools: e.tools ? `${e.tools.chunky}|${e.tools.spark}|${e.tools.bluemap}|${e.tools.dynmap}|${e.tools.lastOutput ? e.tools.lastOutput.at + '|' + e.tools.lastOutput.tool : ''}` : null,
            map: e.map ? `${e.map.mapUrl}|${e.map.updatedAt}|${(e.map.players || []).map((p) => p.name + ':' + p.x + ',' + p.y + ',' + p.z).join(';')}` : null,
            integrations: JSON.stringify(e.integrations || {}),
            publicStatus: e.publicStatus ? `${e.publicStatus.enabled !== false}|${Boolean(e.publicStatus.webhookConfigured)}|${(e.publicStatus.announcements || []).map((a) => `${a.id}|${a.type || ''}|${a.pinned ? '1' : '0'}|${a.title || ''}|${a.body || ''}|${a.imagePath || ''}|${a.createdAt || ''}`).join(';;')}` : '',
            audit: (e.audit || []).slice(0, 3).map((a) => `${a.ts}|${a.action}`),
            stats: `${(stats.samples || []).length}|${stats.samples && stats.samples.length ? stats.samples[stats.samples.length - 1].ts : ''}|${JSON.stringify(stats.summary || {})}`,
            summary: JSON.stringify(e.summary || {}),
            configFiles: (e.configFiles || []).map((f) => `${f.name}|${f.sizeBytes}|${f.modifiedAt}`),
          };
        })(),
        meta: {
          demo: meta.demo,
          container: meta.container || '',
          error: meta.error || null,
          restart,
          worldOp,
          profileOp,
          softOp,
          lastError,
        },
      });
    }

    _applyState(state, forceEmit = false) {
      this._state = state;
      if (state && state.session) this._applySession(state.session);
      const signature = this._signature(state);
      if (forceEmit || signature !== this._signatureValue) {
        this._signatureValue = signature;
        this._emit();
        return true;
      }
      return false;
    }

    async _refresh(forceEmit = false) {
      const data = await this._request('state');
      if (data && data.state) {
        this._applyState(data.state, forceEmit);
      }
      return this.getState();
    }

    /** Lo llama app.js cada 2 s: refresca el estado y devuelve la copia más reciente. */
    async tickMetrics() {
      if (this._polling || this.pendingAuth || !this.authenticated) return this.getState();
      this._polling = true;
      try {
        await this._refresh(false);
      } catch (_) {
        // Fallo transitorio: conservamos el último estado conocido.
      } finally {
        this._polling = false;
      }
      return this.getState();
    }

    /* ------------------------------- acciones ------------------------------ */
    async _action(payload) {
      const data = await this._request('action', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      if (data && data.state) this._applyState(data.state, true);
      return data || {};
    }

    async setTime(preset) {
      await this._action({ type: 'set_time', preset });
    }

    async setDifficulty(level) {
      await this._action({ type: 'set_difficulty', level });
    }

    async setWeather(kind) {
      await this._action({ type: 'set_weather', kind });
    }

    validatePlayerName(raw) {
      const name = String(raw ?? '').trim();
      if (!name) throw new Error('Escribe un nombre de jugador.');
      if (!PLAYER_NAME_RE.test(name)) {
        throw new Error('Nombre inválido: usa entre 3 y 16 caracteres (letras, números o guion bajo).');
      }
      return name;
    }

    validateWorldName(raw) {
      const name = String(raw ?? '').replace(/\s+/g, ' ').trim();
      if (!name) throw new Error('Escribe un nombre para el mundo.');
      if (name.length < 2 || name.length > 32) {
        throw new Error('El nombre del mundo debe tener entre 2 y 32 caracteres.');
      }
      if (!/^[\p{L}\p{N}_ -]{2,32}$/u.test(name)) {
        throw new Error('Nombre inválido: usa letras, números, espacios, guion o guion bajo (2 a 32 caracteres).');
      }
      return name;
    }

    isOp(name) {
      const needle = String(name ?? '').toLowerCase();
      const ops = (this._state && this._state.ops) || [];
      return ops.some((n) => n.toLowerCase() === needle);
    }

    async opPlayer(rawName) {
      const name = this.validatePlayerName(rawName);
      const data = await this._action({ type: 'op', name });
      return (data.result && data.result.name) || name;
    }

    async deopPlayer(rawName) {
      const name = String(rawName ?? '').trim();
      const data = await this._action({ type: 'deop', name });
      return (data.result && data.result.name) || name;
    }

    async setWhitelistEnabled(enabled) {
      await this._action({ type: 'set_whitelist', enabled: Boolean(enabled) });
    }

    async addWhitelist(rawName) {
      const name = this.validatePlayerName(rawName);
      const data = await this._action({ type: 'whitelist_add', name });
      return (data.result && data.result.name) || name;
    }

    async removeWhitelist(rawName) {
      const name = String(rawName ?? '').trim();
      const data = await this._action({ type: 'whitelist_remove', name });
      return (data.result && data.result.name) || name;
    }

    async saveWorld() {
      await this._action({ type: 'save_world' });
    }

    async announce(rawMessage, options = {}) {
      const data = rawMessage && typeof rawMessage === 'object'
        ? { ...rawMessage }
        : { message: rawMessage, ...(options || {}) };
      const requestedMode = String(data.mode || 'chat').toLowerCase();
      const mode = requestedMode === 'title' ? 'title' : requestedMode === 'bossbar' ? 'bossbar' : 'chat';
      const message = String(data.message ?? data.title ?? '').trim();
      if (mode === 'bossbar') {
        if (!message) throw new Error('Escribe un mensaje para la barra de jefe.');
        if (message.length > 160) throw new Error('El mensaje de la barra de jefe no puede superar los 160 caracteres.');
        const color = String(data.color || 'yellow').toLowerCase();
        await this._action({ type: 'bossbar_announce', message, color });
        return;
      }
      if (mode === 'title') {
        if (!message) throw new Error('Escribe un título para mostrar en pantalla completa.');
        if (message.length > 90) throw new Error('El título no puede superar los 90 caracteres.');
        const subtitle = String(data.subtitle ?? '').trim();
        if (subtitle.length > 120) throw new Error('El subtítulo no puede superar los 120 caracteres.');
        const times = data.times && typeof data.times === 'object' ? data.times : {};
        await this._action({ type: 'announce', mode: 'title', message, subtitle, times });
        return;
      }
      if (!message) throw new Error('Escribe un mensaje para anunciar.');
      if (message.length > 200) throw new Error('El anuncio no puede superar los 200 caracteres.');
      await this._action({ type: 'announce', mode: 'chat', message });
    }

    async runCommand(raw) {
      const command = String(raw ?? '').trim();
      if (!command) {
        await this._action({ type: 'run_command', command: '' });
        return { ok: false, error: 'Escribe un comando.' };
      }
      const data = await this._action({ type: 'run_command', command });
      return (data && data.result) || { ok: true };
    }

    async _runWorldOp(endpoint, payload, steps, onStep) {
      const notify = (payloadStep) => {
        try { onStep?.(payloadStep); } catch (err) { console.error('[http-api] onStep error:', err); }
      };

      const data = await this._request(endpoint, { method: 'POST', body: JSON.stringify(payload) });
      if (data && data.state) this._applyState(data.state, true);

      // El backend puede tardar hasta 420 s en crear un mundo con mods (más margen).
      const deadline = Date.now() + 480000;
      let lastStep = -1;
      let networkFailures = 0;

      while (Date.now() < deadline) {
        const state = this._state;
        const op = state && state.meta ? state.meta.worldOp : null;
        if (op) {
          if (op.error) throw new Error(op.error);
          if (op.active) {
            const index = Number.isFinite(Number(op.step)) ? Number(op.step) : 0;
            if (index !== lastStep) {
              lastStep = index;
              notify({ index, steps, done: false });
            }
          } else if (op.done) {
            try { await this._refresh(true); } catch (_) { /* usamos el último estado */ }
            notify({ index: steps.length, steps, done: true });
            return true;
          }
        }

        await sleep(400);
        try {
          await this._refresh(false);
          networkFailures = 0;
        } catch (_) {
          networkFailures += 1;
          if (networkFailures > 40) {
            throw new Error('Se perdió la conexión con el panel durante la operación de mundos.');
          }
        }
      }

      throw new Error('La operación de mundos tardó demasiado. Revisa la consola del servidor.');
    }

    async createWorld(rawName, onStep) {
      const name = this.validateWorldName(rawName);
      return this._runWorldOp('worlds/create', { name }, WORLD_CREATE_STEPS, onStep);
    }

    async switchWorld(worldId, onStep) {
      return this._runWorldOp('worlds/switch', { id: String(worldId ?? '') }, WORLD_SWITCH_STEPS, onStep);
    }

    async deleteWorld(worldId, confirmName, onStep) {
      return this._runWorldOp(
        'worlds/delete',
        { id: String(worldId ?? ''), confirmName: String(confirmName ?? '') },
        DELETE_STEPS,
        onStep
      );
    }

    async restartPlayitAgent() {
      const data = await this._request('playit/restart', { method: 'POST', body: JSON.stringify({}) });
      if (data && data.state) this._applyState(data.state, true);
      return true;
    }

    /* --------------------- multiinstancia + watchdog ---------------------- */
    async _post(path, payload) {
      const data = await this._request(path, { method: 'POST', body: JSON.stringify(payload || {}) });
      if (data && data.state) this._applyState(data.state, true);
      return data ? data.result : null;
    }

    async estimateInstance(worldId, memoryGb) {
      const payload = { worldId: String(worldId ?? '') };
      if (memoryGb !== undefined && memoryGb !== null && memoryGb !== '') payload.memoryGb = memoryGb;
      const data = await this._request('instances/estimate', { method: 'POST', body: JSON.stringify(payload) });
      return data ? data.result : null;
    }

    async createInstance(payload) {
      return this._post('instances/create', payload);
    }

    async startInstance(id, force = false) {
      return this._post('instances/start', { id: String(id ?? ''), force: Boolean(force) });
    }

    async stopInstance(id) {
      return this._post('instances/stop', { id: String(id ?? '') });
    }

    async updateInstance(id, payload) {
      return this._post('instances/update', { id: String(id ?? ''), ...(payload || {}) });
    }

    async deleteInstance(id) {
      return this._post('instances/delete', { id: String(id ?? '') });
    }

    async syncInstance(id) {
      return this._post('instances/sync', { id: String(id ?? '') });
    }

    async setPrimaryMemory(memoryGb) {
      return this._post('instances/primary-memory', { memoryGb });
    }

    async dismissWatchdog() {
      return this._post('watchdog/dismiss', {});
    }

    async dismissLastError() {
      return this._post('error/dismiss', {});
    }

    async createSwap(sizeGb) {
      return this._post('swap/create', { sizeGb });
    }

    async activateSwap() {
      return this._post('swap/activate', {});
    }

    async deactivateSwap() {
      return this._post('swap/deactivate', {});
    }

    async deleteSwap() {
      return this._post('swap/delete', {});
    }

    /* --------------------- apagado suave + barra de jefe ----------------- */
    async softOptions() {
      const data = await this._request('soft/options', { method: 'POST', body: JSON.stringify({}) });
      if (data && data.state) this._applyState(data.state, true);
      return data ? data.result : null;
    }

    async repairGateway() {
      return this._post('soft/repair-gateway', {});
    }

    async _runSoftOp(endpoint, payload, steps, onStep) {
      const notify = (payloadStep) => {
        try { onStep?.(payloadStep); } catch (err) { console.error('[http-api] onStep error:', err); }
      };
      const data = await this._request(endpoint, { method: 'POST', body: JSON.stringify(payload || {}) });
      if (data && data.state) this._applyState(data.state, true);
      const deadline = Date.now() + 900000;
      let lastStep = -1;
      let networkFailures = 0;
      while (Date.now() < deadline) {
        const state = this._state;
        const op = state && state.meta ? state.meta.softOp : null;
        if (op) {
          if (op.error) throw new Error(op.error);
          if (op.active) {
            const index = Number.isFinite(Number(op.step)) ? Number(op.step) : 0;
            if (index !== lastStep) {
              lastStep = index;
              notify({ index, steps, done: false });
            }
          } else if (op.done) {
            try { await this._refresh(true); } catch (_) { /* usamos el último estado */ }
            notify({ index: steps.length, steps, done: true });
            return true;
          }
        }
        await sleep(400);
        try {
          await this._refresh(false);
          networkFailures = 0;
        } catch (_) {
          networkFailures += 1;
          if (networkFailures > 40) {
            throw new Error('Se perdió la conexión con el panel durante la operación.');
          }
        }
      }
      throw new Error('La operación tardó demasiado. Revisa la consola del servidor.');
    }

    async startSoftShutdown(payload, onStep) {
      return this._runSoftOp('soft/shutdown', payload, SOFT_SHUTDOWN_STEPS, onStep);
    }

    async startSoftReturn(payload, onStep) {
      return this._runSoftOp('soft/return', payload, SOFT_RETURN_STEPS, onStep);
    }

    async startSafeRestart(payload, onStep) {
      return this._runSoftOp('soft/restart', payload, SOFT_RESTART_STEPS, onStep);
    }

    async listDatapacks(worldId) {
      const payload = worldId ? { worldId: String(worldId) } : {};
      const data = await this._request('datapacks/list', { method: 'POST', body: JSON.stringify(payload) });
      return data ? data.result : null;
    }

    async uploadDatapack(worldId, filename, dataBase64) {
      const data = await this._request('datapacks/upload', {
        method: 'POST',
        body: JSON.stringify({ worldId: String(worldId ?? ''), filename: String(filename ?? ''), dataBase64: String(dataBase64 ?? '') }),
      });
      return data ? data.result : null;
    }

    async deleteDatapack(worldId, name) {
      const data = await this._request('datapacks/delete', {
        method: 'POST',
        body: JSON.stringify({ worldId: String(worldId ?? ''), name: String(name ?? '') }),
      });
      return data ? data.result : null;
    }

    async getResourcepack(refresh = false) {
      const data = await this._request('resourcepack/get', {
        method: 'POST',
        body: JSON.stringify({ refresh: Boolean(refresh) }),
      });
      return data ? data.result : null;
    }

    async uploadResourcepack(filename, dataBase64) {
      const data = await this._request('resourcepack/upload', {
        method: 'POST',
        body: JSON.stringify({ filename: String(filename ?? ''), dataBase64: String(dataBase64 ?? '') }),
      });
      return data ? data.result : null;
    }

    async applyResourcepack(payload) {
      const body = payload || {};
      const data = await this._request('resourcepack/apply', {
        method: 'POST',
        body: JSON.stringify({
          required: Boolean(body.required),
          prompt: String(body.prompt ?? ''),
          urlMode: String(body.urlMode ?? 'auto'),
          baseUrl: String(body.baseUrl ?? ''),
          customUrl: String(body.customUrl ?? ''),
        }),
      });
      return data ? data.result : null;
    }

    async deleteResourcepack() {
      const data = await this._request('resourcepack/delete', {
        method: 'POST',
        body: JSON.stringify({}),
      });
      return data ? data.result : null;
    }

    async sendBossbar(message, color = 'yellow') {
      return this._action({ type: 'bossbar_announce', message, color });
    }

    async updateMaintenance(payload) {
      return this._post('soft/maintenance', payload || {});
    }

    async updateServerProfile(payload, onStep) {
      const steps = PROFILE_STEPS;
      const notify = (payloadStep) => {
        try { onStep?.(payloadStep); } catch (err) { console.error('[http-api] onStep error:', err); }
      };
      const body = { motd: String((payload && payload.motd) ?? '') };
      if (payload && payload.removeIcon) body.removeIcon = true;
      else if (payload && payload.iconBase64) body.iconBase64 = payload.iconBase64;
      if (payload && typeof payload.quietRconChat === 'boolean') body.quietRconChat = payload.quietRconChat;

      const data = await this._request('server/profile', { method: 'POST', body: JSON.stringify(body) });
      if (data && data.state) this._applyState(data.state, true);

      const deadline = Date.now() + 330000;
      let lastStep = -1;
      let networkFailures = 0;

      while (Date.now() < deadline) {
        const state = this._state;
        const op = state && state.meta ? state.meta.profileOp : null;
        if (op) {
          if (op.error) throw new Error(op.error);
          if (op.active) {
            const index = Number.isFinite(Number(op.step)) ? Number(op.step) : 0;
            if (index !== lastStep) {
              lastStep = index;
              notify({ index, steps, done: false });
            }
          } else if (op.done) {
            try { await this._refresh(true); } catch (_) { /* usamos el último estado */ }
            notify({ index: steps.length, steps, done: true });
            return true;
          }
        }
        await sleep(400);
        try {
          await this._refresh(false);
          networkFailures = 0;
        } catch (_) {
          networkFailures += 1;
          if (networkFailures > 40) {
            throw new Error('Se perdió la conexión con el panel durante la actualización del perfil.');
          }
        }
      }

      throw new Error('La actualización del perfil tardó demasiado. Revisa la consola del servidor.');
    }

    async setServerAddress(address) {
      const data = await this._request('server/address', {
        method: 'POST',
        body: JSON.stringify({ address: String(address ?? '') }),
      });
      if (data && data.state) this._applyState(data.state, true);
      return data || {};
    }

    async restartServer(onStep) {
      const steps = RESTART_STEPS;
      const notify = (payload) => {
        try { onStep?.(payload); } catch (err) { console.error('[http-api] onStep error:', err); }
      };

      const data = await this._request('restart', { method: 'POST', body: JSON.stringify({}) });
      if (data && data.state) this._applyState(data.state, true);

      // El backend espera hasta 300 s a que RCON responda tras reiniciar (Forge con mods).
      const deadline = Date.now() + 330000;
      let lastStep = -1;
      let networkFailures = 0;

      while (Date.now() < deadline) {
        const state = this._state;
        const restart = state && state.meta ? state.meta.restart : null;

        if (restart) {
          if (restart.error) throw new Error(restart.error);
          if (restart.active) {
            const index = Number.isFinite(Number(restart.step)) ? Number(restart.step) : 0;
            if (index !== lastStep) {
              lastStep = index;
              notify({ index, steps, done: false });
            }
          } else if (restart.done) {
            try { await this._refresh(true); } catch (_) { /* usamos el último estado */ }
            notify({ index: steps.length, steps, done: true });
            return true;
          }
        }

        await sleep(400);
        try {
          await this._refresh(false);
          networkFailures = 0;
        } catch (_) {
          networkFailures += 1;
          if (networkFailures > 40) {
            throw new Error('Se perdió la conexión con el panel durante el reinicio.');
          }
        }
      }

      throw new Error('El reinicio tardó demasiado. Revisa la consola del servidor.');
    }

    async _extras(action, payload = {}) {
      const data = await this._request(`extras/${action}`, {
        method: 'POST',
        body: JSON.stringify(payload || {}),
      });
      if (data && data.state) this._applyState(data.state, true);
      return data || {};
    }

    async backupNow(label = 'manual') { return this._extras('backup_start', { label }); }
    async deleteBackup(name) { return this._extras('backup_delete', { name }); }
    async restoreBackup(name) { return this._extras('backup_restore', { name }); }
    async addScheduledTask(payload) { return this._extras('scheduler_add', payload); }
    async updateScheduledTask(id, payload) { return this._extras('scheduler_update', { id, ...payload }); }
    async deleteScheduledTask(id) { return this._extras('scheduler_delete', { id }); }
    async runScheduledTask(id) { return this._extras('scheduler_run', { id }); }
    async moderatePlayer(payload) { return this._extras('player_moderate', payload); }
    async uploadAddon(payload) { return this._extras('addon_upload', payload); }
    async toggleAddon(kind, name) { return this._extras('addon_toggle', { kind, name }); }
    async deleteAddon(kind, name) { return this._extras('addon_delete', { kind, name }); }
    async checkAddonUpdates() { return this._extras('addon_check_updates', {}); }
    async refreshAddonHealth() { return this._extras('addon_health', {}); }
    async updateAddon(kind, name) { return this._extras('addon_update', { kind, name }); }
    async checkServerUpdate() { return this._extras('server_check_update', {}); }
    async applyServerUpdate() { return this._extras('server_apply_update', {}); }
    async saveProfile(name) { return this._extras('profile_save', { name }); }
    async deleteProfile(id) { return this._extras('profile_delete', { id }); }
    async applyProfile(id, target) { return this._extras('profile_apply', { id, target }); }
    async refreshMap() { return this._extras('map_refresh', {}); }
    async runTool(tool, payload = {}) { return this._extras('tool_run', { tool, ...payload }); }
    async readConfigFile(name) { return this._extras('config_read', { name }); }
    async writeConfigFile(name, content) { return this._extras('config_write', { name, content }); }
    async updateIntegrations(payload) { return this._extras('integrations_update', payload); }
    async dismissAlert(id) { return this._extras('alert_dismiss', { id }); }
    async startServer() { return this._extras('server_start', {}); }
    async stopServer(reason = '') { return this._extras('server_stop', { reason }); }
    async enableVacation(message = '') { return this._extras('vacation_enable', { message }); }
    async disableVacation(start = false) { return this._extras('vacation_disable', { start: Boolean(start) }); }
    async resetPlaytime() { return this._extras('playtime_reset', { confirm: true }); }
    async addPublicAnnouncement(payload) { return this._extras('public_announcement_add', payload || {}); }
    async deletePublicAnnouncement(id) { return this._extras('public_announcement_delete', { id }); }
    async setPublicAnnouncementPin(id, pinned) { return this._extras('public_announcement_pin', { id, pinned: Boolean(pinned) }); }
    async sendPublicAnnouncementWebhook(id) { return this._extras('public_announcement_webhook', { id }); }

    async totpSetup() {
      const data = await this._request('auth/totp/setup', { method: 'POST', body: '{}' });
      return data || {};
    }

    async totpEnable(code) {
      const data = await this._request('auth/totp/enable', { method: 'POST', body: JSON.stringify({ code }) });
      if (data && data.state) this._applyState(data.state, true);
      return data || {};
    }

    async totpDisable(code) {
      const data = await this._request('auth/totp/disable', { method: 'POST', body: JSON.stringify({ code }) });
      if (data && data.state) this._applyState(data.state, true);
      return data || {};
    }

    async changePassword(currentPassword, newPassword) {
      const data = await this._request('auth/password', {
        method: 'POST',
        body: JSON.stringify({ currentPassword: String(currentPassword ?? ''), newPassword: String(newPassword ?? '') }),
      });
      if (data && data.state) this._applyState(data.state, true);
      return data || {};
    }

    async listUsers() {
      return this._request('users');
    }

    async createUser(payload) {
      const data = await this._request('users/create', { method: 'POST', body: JSON.stringify(payload || {}) });
      if (data && data.state) this._applyState(data.state, true);
      return data || {};
    }

    async updateUser(payload) {
      const data = await this._request('users/update', { method: 'POST', body: JSON.stringify(payload || {}) });
      if (data && data.state) this._applyState(data.state, true);
      return data || {};
    }

    async deleteUser(username) {
      const data = await this._request('users/delete', { method: 'POST', body: JSON.stringify({ username: String(username ?? '') }) });
      if (data && data.state) this._applyState(data.state, true);
      return data || {};
    }
  }

  window.HttpMinecraftApi = HttpMinecraftApi;
})();
