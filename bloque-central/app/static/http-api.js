/* ==========================================================================
   Bloque Central · Adaptador real para el add-on de Home Assistant
   --------------------------------------------------------------------------
   Implementa la misma interfaz que MockMinecraftApi, pero hablando con la API
   del backend (server.py) mediante fetch() relativo:
       GET  api/health
       GET  api/state
       POST api/action   { type, ... }
       POST api/restart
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
        throw new Error(message);
      }
      if (data && data.ok === false && !('state' in data)) {
        throw new Error(data.error || 'La operación no se pudo completar.');
      }
      return data;
    }

    /* --------------------------- conexión / estado ------------------------- */
    async connect() {
      try {
        const health = await this._request('health');
        if (!health || health.ok !== true) return false;
        const data = await this._request('state');
        if (!data || !data.state) return false;
        this._applyState(data.state, true);
        return true;
      } catch (_) {
        return false;
      }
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

      return JSON.stringify({
        server: {
          state: server.state,
          name: server.name,
          motd: server.motd,
          address: server.address,
          version: server.version,
          runtime: server.runtime,
          memory: server.memory,
          maxPlayers: server.maxPlayers,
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
        logs: (s.logs || []).map((l) => `${l.ts}|${l.level}|${l.text}`),
        meta: {
          demo: meta.demo,
          container: meta.container || '',
          error: meta.error || null,
          restart,
        },
      });
    }

    _applyState(state, forceEmit = false) {
      this._state = state;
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
      if (this._polling) return this.getState();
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

    async announce(rawMessage) {
      const message = String(rawMessage ?? '').trim();
      if (!message) throw new Error('Escribe un mensaje para anunciar.');
      if (message.length > 200) throw new Error('El anuncio no puede superar los 200 caracteres.');
      await this._action({ type: 'announce', message });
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
  }

  window.HttpMinecraftApi = HttpMinecraftApi;
})();
