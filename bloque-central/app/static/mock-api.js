/* ==========================================================================
   Bloque Central · API simulada (modo concepto local)
   --------------------------------------------------------------------------
   Esta clase imita lo que más adelante hará el puente real:
     - getState() / subscribe(fn)
     - setTime(preset), setDifficulty(level), setWeather(kind)
     - opPlayer(name), deopPlayer(name)
     - setWhitelistEnabled(bool), addWhitelist(name), removeWhitelist(name)
     - saveWorld(), announce(message)
     - restartServer(onStep)
     - runCommand(raw)  → consola con allowlist
     - tickMetrics()    → métricas "en vivo" (lo llama app.js cada 2 s)

   Todos los métodos asíncronos devuelven promesas y lanzan Error con
   mensajes en español cuando algo no es válido. Para conectar el HA real
   solo hay que sustituir esta clase por un adaptador que llame al puente
   `mc-bridge` (misma forma de estado y mismas acciones).
   ========================================================================== */
(() => {
  'use strict';

  const PLAYER_NAME_RE = /^[A-Za-z0-9_]{3,16}$/;
  const TIME_PRESETS = ['day', 'noon', 'night', 'midnight'];
  const DIFFICULTIES = ['peaceful', 'easy', 'normal', 'hard'];
  const WEATHERS = ['clear', 'rain', 'thunder'];
  const MAX_PLAYERS = 20;

  const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const clone = (value) => JSON.parse(JSON.stringify(value));
  const isoAgo = (secondsAgo) => new Date(Date.now() - secondsAgo * 1000).toISOString();
  const MAX_WORLDS = 24;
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

  let nextLogId = 1;

  class MockMinecraftApi {
    constructor() {
      this._listeners = new Set();
      this.reset();
    }

    /** Reinicia el estado de la demo a su punto inicial. */
    reset() {
      nextLogId = 1;
      this._datapacks = { principal: [], creativo: [], aventura: [], __global__: [] };
      this._resourcepack = {
        enabled: false,
        hasPack: false,
        pack: null,
        required: false,
        prompt: '',
        urlMode: 'auto',
        baseUrl: '',
        customUrl: '',
        publicPath: '',
        effectiveUrl: '',
        detectedBaseUrls: [
          {
            url: 'https://bloque-central-demo.playit.plus',
            domain: 'bloque-central-demo.playit.plus',
            name: 'Bloque Central',
            active: true,
            tunnelId: 'tun-demo-3',
            tunnelType: 'https',
          },
        ],
        panelPublicUrl: 'https://bloque-central-demo.playit.plus',
        applied: { url: '', sha1: '', required: false, hasPrompt: false, matches: true },
        limits: { maxBytes: 100 * 1024 * 1024, maxPrompt: 200, minecraftMaxBytes: 250 * 1024 * 1024 },
      };
      this._swap = {
        totalGb: 0,
        usedGb: 0,
        freeGb: 0,
        usedPct: 0,
        inUse: false,
        alert: null,
        file: { exists: false, sizeGb: 0, active: false, enabled: false },
        settings: { sizeGb: 0 },
        limits: { minGb: 0.5, maxGb: 16, alertUsedGb: 0.1 },
        path: 'bloque-central/swap/swapfile',
      };

      this.state = {
        server: {
          name: 'mc-server',
          motd: 'A Minecraft Server',
          address: '192.168.1.100:25565',
          edition: 'Java Edition',
          version: 'Paper 26.3',
          runtime: 'Java 25',
          memory: 6,              // GB
          maxPlayers: 20,
          iconUrl: null,
          broadcastRconToOps: true,
          state: 'online',        // online | restarting | offline | starting
          uptimeSeconds: 2 * 3600 + 14 * 60,
          tps: 20.0,
          cpu: 14,                // %
          ramUsed: 2.8,           // GB
        },
        world: {
          name: 'world',
          day: 42,
          time: 'day',            // day | noon | night | midnight
          weather: 'clear',       // clear | rain | thunder
          difficulty: 'easy',     // peaceful | easy | normal | hard
        },
        players: [
          { name: 'crispetas', ping: 18, sessionSeconds: 3600 + 32 * 60 },
          { name: 'AlexCraft', ping: 34, sessionSeconds: 48 * 60 },
          { name: 'LunaMine', ping: 27, sessionSeconds: 22 * 60 },
        ],
        ops: ['crispetas'],
        whitelist: {
          enabled: false,
          names: ['crispetas', 'AlexCraft', 'LunaMine'],
        },
        worlds: {
          activeId: 'principal',
          items: [
            { id: 'principal', name: 'Mundo principal', createdAt: null, lastPlayedAt: null },
            { id: 'creativo', name: 'Mundo creativo', createdAt: isoAgo(86400 * 5), lastPlayedAt: isoAgo(86400 * 2) },
            { id: 'aventura', name: 'Aventura en mods', createdAt: isoAgo(86400 * 3), lastPlayedAt: isoAgo(86400) },
          ],
        },
        playit: {
          container: 'playit-agent',
          agentRunning: true,
          agentStatus: 'running',
          uptimeSeconds: 2 * 3600 + 36 * 60,
          image: 'ghcr.io/playit-cloud/playit-agent:2.1',
          startedAt: isoAgo(2 * 3600 + 36 * 60),
          agentKeyConfigured: true,
          agentKeyOk: true,
          agentError: null,
          agentId: 'demo-agent-0001',
          accountStatus: 'ready',
          agentType: 'assignable',
          apiKeyConfigured: false,
          apiKeyOk: null,
          apiError: null,
          containerError: null,
          updatedAt: isoAgo(8),
          pending: [],
          tunnels: [
            {
              id: 'demo-tunnel-1',
              name: 'Minecraft Java',
              domain: 'mi-servidor.tun.ply.gg',
              localIp: '127.0.0.1',
              localPort: 25565,
              proto: 'tcp',
              tunnelType: 'minecraft-java',
              active: true,
              disabledReason: null,
              firewallId: '',
              region: '',
              source: 'agent',
            },
            {
              id: 'demo-tunnel-2',
              name: 'Mundo creativo',
              domain: 'creativo-demo.tun.ply.gg',
              localIp: '127.0.0.1',
              localPort: 25566,
              proto: 'tcp',
              tunnelType: 'minecraft-java',
              active: true,
              disabledReason: null,
              firewallId: '',
              region: '',
              source: 'agent',
            },
          ],
        },
        panel: {
          internalPort: 8099,
          publicPort: 18099,
          publicTarget: '127.0.0.1:18099',
          publicTunnel: null,
          publicUrl: '',
        },
        maintenance: {
          message1: '§c§lMANTENIMIENTO',
          message2: '§7Entra y te llevamos al mundo de espera',
          iconBase64: null,
        },
        healthCheck: null,
        soft: {
          active: false,
          destinationId: null,
          destinationName: null,
          destinationPort: null,
          destinationHost: null,
          destinationTransferPort: null,
          destinationSource: null,
          primaryTarget: null,
          bossbarText: null,
          bossbarColor: null,
          startedAt: null,
          lastReturnAt: null,
          lastDestinationId: null,
          lastDestinationName: null,
        },
        instances: {
          primary: {
            id: 'primary',
            role: 'primary',
            name: 'mc-server',
            port: 25565,
            worldId: 'principal',
            worldName: 'Mundo principal',
            memoryGb: 6,
            protected: true,
            engine: 'Paper',
            engineType: 'PAPER',
            modsCount: 0,
            pluginsCount: 2,
          },
          items: [],
          settings: { primaryMemoryGb: 6, primaryMemoryEditable: true, primaryBudgetOnly: true },
        },
        ram: {
          ok: true,
          totalGb: 11.53,
          availableGb: 6.93,
          usedGb: 4.6,
          swapTotalGb: 3.8,
          swapFreeGb: 3.6,
          swapUsedPct: 5.3,
          reserveHaGb: 2,
          usableForMcGb: 4.93,
          criticalThresholdGb: 1.0,
          warningThresholdGb: 2.08,
          level: 'ok',
          sampledAt: isoAgo(1),
          source: '/proc/meminfo',
        },
        watchdog: {
          enabled: true,
          criticalSamples: 0,
          criticalNeeded: 3,
          reserveHaGb: 2,
          criticalGb: 1,
          criticalThresholdGb: 1.0,
          warningThresholdGb: 2.08,
          lastAction: null,
          alert: null,
          primaryProtected: true,
          note: 'El servidor principal siempre está protegido y nunca lo pausa el watchdog.',
        },
        logs: [
          { id: nextLogId++, ts: isoAgo(8050), level: 'info', text: 'Iniciando contenedor mc-server (itzg/minecraft-server)…' },
          { id: nextLogId++, ts: isoAgo(8042), level: 'info', text: 'Paper 26.3 cargado correctamente · Java 25 · 6144 MB de RAM.' },
          { id: nextLogId++, ts: isoAgo(8038), level: 'ok', text: 'Done (2.418s)! For help, type "help".' },
          { id: nextLogId++, ts: isoAgo(8010), level: 'rcon', text: 'Puente RCON conectado en 127.0.0.1:25575.' },
          { id: nextLogId++, ts: isoAgo(3800), level: 'join', text: 'crispetas se ha unido al juego.' },
          { id: nextLogId++, ts: isoAgo(2920), level: 'join', text: 'AlexCraft se ha unido al juego.' },
          { id: nextLogId++, ts: isoAgo(1340), level: 'join', text: 'LunaMine se ha unido al juego.' },
        ],
        meta: { demo: true, softOp: null, lastError: null },
      };
      this.state.swap = clone(this._swap);
      this._configDemo = {
        'server.properties': 'motd=A Minecraft Server\nwhite-list=false\nlevel-name=world\ndifficulty=easy\nmax-players=20\n',
        'bukkit.yml': 'settings:\n  connection-throttle: -1\n',
        'spigot.yml': 'settings:\n  connection-throttle: -1\n',
        'whitelist.json': '[]\n',
        'ops.json': '[{"name": "crispetas", "level": 4}]\n',
        'banned-players.json': '[]\n',
        'banned-ips.json': '[]\n',
        'usercache.json': '[]\n',
        'eula.txt': 'eula=true\n',
      };
      this.state.extras = this._makeExtras();
    }

    _makeExtras() {
      const now = Date.now();
      const ago = (sec) => new Date(now - sec * 1000).toISOString();
      const items = [
        { name: 'crispetas', online: true, totalSeconds: 452340, trackedSeconds: 452340, vanillaSeconds: 449000, sessionSeconds: 5792, sessions: 84, todaySeconds: 5400, weekSeconds: 32000, lastSeen: ago(5), lastJoined: ago(5792), firstJoined: ago(86400 * 90), source: 'panel', rank: 1, stats: { deaths: 12, mobKills: 340, playerKills: 2, walkKm: 120.4, mined: 15400, jumps: 900 } },
        { name: 'AlexCraft', online: true, totalSeconds: 218400, trackedSeconds: 218400, vanillaSeconds: 215000, sessionSeconds: 2880, sessions: 41, todaySeconds: 3600, weekSeconds: 14500, lastSeen: ago(4), lastJoined: ago(2880), firstJoined: ago(86400 * 60), source: 'panel', rank: 2, stats: { deaths: 27, mobKills: 180, playerKills: 0, walkKm: 64.2, mined: 7200, jumps: 410 } },
        { name: 'LunaMine', online: true, totalSeconds: 98760, trackedSeconds: 98760, vanillaSeconds: 96000, sessionSeconds: 1320, sessions: 19, todaySeconds: 1800, weekSeconds: 6100, lastSeen: ago(3), lastJoined: ago(1320), firstJoined: ago(86400 * 20), source: 'panel', rank: 3, stats: { deaths: 5, mobKills: 60, playerKills: 0, walkKm: 18.5, mined: 2400, jumps: 120 } },
        { name: 'MinerPro', online: false, totalSeconds: 43800, trackedSeconds: 43800, vanillaSeconds: 43000, sessionSeconds: 0, sessions: 8, todaySeconds: 0, weekSeconds: 2400, lastSeen: ago(86400 * 2), lastJoined: ago(86400 * 3), firstJoined: ago(86400 * 30), source: 'panel', rank: 4, stats: { deaths: 9, mobKills: 44, playerKills: 0, walkKm: 9.1, mined: 5100, jumps: 90 } },
      ];
      const samples = [];
      for (let i = 59; i >= 0; i -= 1) {
        samples.push({
          ts: ago(i * 120),
          online: true,
          state: 'online',
          players: 2 + Math.round(Math.sin(i / 6) * 1 + 1),
          cpu: Math.round(12 + Math.sin(i / 5) * 8 + (i % 3) * 2),
          ramUsed: Number((2.4 + Math.sin(i / 9) * 0.5).toFixed(2)),
          tps: Number((19.4 + Math.sin(i / 8) * 0.5).toFixed(2)),
          diskFreeGb: 42.5,
          diskTotalGb: 128,
          ramAvailableGb: 6.9,
          ramTotalGb: 11.53,
          swapUsedGb: 0.2,
        });
      }
      const tasks = [
        { id: 'demo1', type: 'backup', enabled: true, time: '04:00', intervalMinutes: 0, message: '', minutes: 0, lastRun: null, lastRunSlot: null },
        { id: 'demo2', type: 'restart', enabled: false, time: '06:00', intervalMinutes: 0, message: '', minutes: 0, lastRun: null, lastRunSlot: null },
        { id: 'demo3', type: 'announce', enabled: true, time: '', intervalMinutes: 120, message: '¡Disfruta del servidor!', minutes: 0, lastRun: ago(3600), lastRunSlot: null },
      ];
      return {
        playtime: { items, events: [
          { ts: ago(5792), name: 'crispetas', type: 'join' },
          { ts: ago(2880), name: 'AlexCraft', type: 'join' },
          { ts: ago(1320), name: 'LunaMine', type: 'join' },
        ], trackedPlayers: items.length, onlinePlayers: 3, totalSeconds: items.reduce((a, b) => a + b.totalSeconds, 0), updatedAt: ago(5) },
        backups: {
          items: [
            { name: 'backup-20261221-040000-programado.zip', label: 'programado', sizeBytes: 182 * 1024 * 1024, createdAt: ago(3600 * 5), createdTs: (now - 3600 * 5000) / 1000 },
            { name: 'backup-20261220-040000-programado.zip', label: 'programado', sizeBytes: 176 * 1024 * 1024, createdAt: ago(3600 * 29), createdTs: (now - 3600 * 29000) / 1000 },
          ],
          count: 2, totalBytes: 358 * 1024 * 1024, retention: 7, dir: 'bloque-central/backups', op: null, restoreOp: null,
        },
        scheduler: { tasks },
        stats: { samples, peaks: { players: 4, cpu: 24, ramUsed: 2.9 }, alerts: [], summary: {} },
        alerts: [],
        moderation: { banned: [], updatedAt: ago(10) },
        addons: {
          plugins: [
            { name: 'Chunky', file: 'Chunky-1.4.0.jar', kind: 'plugins', enabled: true, sizeBytes: 4200000, modifiedAt: ago(86400 * 4) },
            { name: 'Spark', file: 'spark-1.10.0.jar', kind: 'plugins', enabled: true, sizeBytes: 1800000, modifiedAt: ago(86400 * 6) },
          ],
          mods: [],
          updates: {},
          checkedAt: null,
          error: null,
          engine: 'PAPER',
          health: { errors: [], missingDependencies: [], checkedAt: null },
        },
        serverUpdate: { available: false, checkedAt: null, error: null, currentVersion: 'Paper 26.3', latestVersion: null, latestBuild: null, engine: 'PAPER', op: null },
        profiles: [
          { id: 'principal', name: 'Servidor principal', sizeBytes: 24 * 1024 * 1024, createdAt: ago(86400 * 2), files: ['plugins/', 'config/', 'server.properties'] },
        ],
        profileOp: null,
        map: { mapUrl: '', players: [
          { name: 'crispetas', x: 128.4, y: 64.0, z: -320.2, dimension: 'minecraft:overworld' },
          { name: 'AlexCraft', x: -40.2, y: 72.0, z: 210.8, dimension: 'minecraft:overworld' },
        ], updatedAt: ago(30) },
        tools: { chunky: true, spark: true, bluemap: false, dynmap: false, lastOutput: null },
        configFiles: Object.keys(this._configDemo || {}).map((name) => ({ name, sizeBytes: (this._configDemo[name] || '').length, modifiedAt: ago(86400) })),
        integrations: { webhookUrl: '', telegramBotToken: '', telegramChatId: '', discordBotToken: '', discordChannelId: '', curseforgeApiKey: '', chatPrefix: '[Servidor]', chatPrefixColor: 'gold', chatTextColor: 'white', chatBridgeToken: 'demo-chat-token', haSensors: true, notifyJoinLeave: true, notifyChat: true, notifyErrors: true, notifyBackups: true, allowAutoShutdown: true, mapUrl: '', backupRetention: 7, idleStopEnabled: false, idleStopMinutes: 30, vacationMode: false, vacationMessage: 'El servidor está de vacaciones. Volvemos pronto.', vacationSince: null, haTokenPresent: false, chatBridgePath: '/api/bridge/chat', discordGateway: { connected: false, connecting: false, lastError: null, channelId: '', user: null } },
        audit: [
          { ts: ago(600), user: 'admin', action: 'backup.create', detail: 'backup-20261221-040000-programado.zip' },
          { ts: ago(3600), user: 'admin', action: 'panel.action', detail: '/api/restart' },
        ],
        summary: { topPlayer: { name: 'crispetas', totalSeconds: 452340 }, trackedPlayers: 4, totalPlaytimeHours: 225.9, weekPlaytimeHours: 15.4, peakPlayers: 4, backupsCount: 2, lastBackup: 'backup-20261221-040000-programado.zip', alerts: 0, updatedAt: ago(5) },
      };
    }

    /** Devuelve una copia del estado actual. */
    getState() {
      return clone(this.state);
    }

    /** Suscribe una función a los cambios de estado. Devuelve unsubscribe. */
    subscribe(fn) {
      this._listeners.add(fn);
      fn(this.getState());
      return () => this._listeners.delete(fn);
    }

    _emit() {
      const snapshot = this.getState();
      for (const fn of this._listeners) {
        try { fn(snapshot); } catch (err) { console.error('[mock-api] listener error:', err); }
      }
    }

    _log(level, text) {
      this.state.logs.push({ id: nextLogId++, ts: new Date().toISOString(), level, text });
      if (this.state.logs.length > 260) {
        this.state.logs.splice(0, this.state.logs.length - 260);
      }
    }

    _assertOnline() {
      if (this.state.server.state !== 'online') {
        throw new Error('El servidor no está en línea en este momento.');
      }
    }

    _cleanName(raw) {
      return String(raw ?? '').trim();
    }

    _validateName(raw) {
      const name = this._cleanName(raw);
      if (!name) throw new Error('Escribe un nombre de jugador.');
      if (!PLAYER_NAME_RE.test(name)) {
        throw new Error('Nombre inválido: usa entre 3 y 16 caracteres (letras, números o guion bajo).');
      }
      return name;
    }

    _findPlayer(name) {
      const needle = String(name).toLowerCase();
      return this.state.players.find((p) => p.name.toLowerCase() === needle);
    }

    _isOp(name) {
      const needle = String(name).toLowerCase();
      return this.state.ops.some((n) => n.toLowerCase() === needle);
    }

    /* ----------------------------------------------------------------------
       Mundo
       ---------------------------------------------------------------------- */

    async setTime(preset) {
      this._assertOnline();
      if (!TIME_PRESETS.includes(preset)) throw new Error('Hora del mundo no válida.');
      if (this.state.world.time === preset) return;
      await delay(240);
      this._assertOnline();
      this.state.world.time = preset;
      this._log('rcon', `time set ${preset}`);
      this._log('info', `Hora del mundo cambiada a ${preset}.`);
      this._emit();
    }

    async setDifficulty(level) {
      this._assertOnline();
      if (!DIFFICULTIES.includes(level)) throw new Error('Dificultad no válida.');
      if (this.state.world.difficulty === level) return;
      await delay(240);
      this._assertOnline();
      this.state.world.difficulty = level;
      this._log('rcon', `difficulty ${level}`);
      this._log('info', `Dificultad cambiada a ${level}.`);
      this._emit();
    }

    async setWeather(kind) {
      this._assertOnline();
      if (!WEATHERS.includes(kind)) throw new Error('Clima no válido.');
      if (this.state.world.weather === kind) return;
      await delay(240);
      this._assertOnline();
      this.state.world.weather = kind;
      this._log('rcon', `weather ${kind}`);
      this._log('info', `Clima cambiado a ${kind}.`);
      this._emit();
    }

    /* ----------------------------------------------------------------------
       Jugadores y permisos
       ---------------------------------------------------------------------- */

    /** Valida un nombre sin ejecutar nada (útil para formularios). */
    validatePlayerName(raw) {
      return this._validateName(raw);
    }

    isOp(name) {
      return this._isOp(name);
    }

    async opPlayer(rawName) {
      this._assertOnline();
      const name = this._validateName(rawName);
      const existing = this.state.ops.find((n) => n.toLowerCase() === name.toLowerCase());
      if (existing) throw new Error(`${existing} ya es administrador (OP).`);
      await delay(380);
      this._assertOnline();

      const known = this._findPlayer(name);
      const finalName = known ? known.name : name;
      this.state.ops.push(finalName);
      this._log('rcon', `op ${finalName}`);
      this._log('ok', `${finalName} ahora es administrador (OP).`);
      this._emit();
      return finalName;
    }

    async deopPlayer(rawName) {
      this._assertOnline();
      const name = this._cleanName(rawName);
      const index = this.state.ops.findIndex((n) => n.toLowerCase() === name.toLowerCase());
      if (index === -1) throw new Error(`${name || 'Ese jugador'} no es administrador.`);
      await delay(320);
      this._assertOnline();

      const [removed] = this.state.ops.splice(index, 1);
      this._log('rcon', `deop ${removed}`);
      this._log('info', `Se quitó el OP a ${removed}.`);
      this._emit();
      return removed;
    }

    async setWhitelistEnabled(enabled) {
      this._assertOnline();
      const next = Boolean(enabled);
      if (this.state.whitelist.enabled === next) return;
      await delay(240);
      this._assertOnline();

      this.state.whitelist.enabled = next;
      this._log('rcon', `whitelist ${next ? 'on' : 'off'}`);
      this._log('info', `Lista blanca ${next ? 'activada' : 'desactivada'}.`);
      this._emit();
    }

    async addWhitelist(rawName) {
      this._assertOnline();
      const name = this._validateName(rawName);
      const existing = this.state.whitelist.names.find((n) => n.toLowerCase() === name.toLowerCase());
      if (existing) throw new Error(`${existing} ya está en la lista blanca.`);
      await delay(340);
      this._assertOnline();

      const known = this._findPlayer(name);
      const finalName = known ? known.name : name;
      this.state.whitelist.names.push(finalName);
      this._log('rcon', `whitelist add ${finalName}`);
      this._log('info', `${finalName} añadido a la lista blanca.`);
      this._emit();
      return finalName;
    }

    async removeWhitelist(rawName) {
      this._assertOnline();
      const name = this._cleanName(rawName);
      const index = this.state.whitelist.names.findIndex((n) => n.toLowerCase() === name.toLowerCase());
      if (index === -1) throw new Error(`${name || 'Ese jugador'} no está en la lista blanca.`);
      await delay(300);
      this._assertOnline();

      const [removed] = this.state.whitelist.names.splice(index, 1);
      this._log('rcon', `whitelist remove ${removed}`);
      this._log('info', `${removed} eliminado de la lista blanca.`);
      this._emit();
      return removed;
    }

    /* ----------------------------------------------------------------------
       Acciones generales
       ---------------------------------------------------------------------- */

    async saveWorld() {
      this._assertOnline();
      await delay(850);
      this._assertOnline();
      this._log('rcon', 'save-all');
      this._log('ok', 'Mundo guardado correctamente.');
      this._emit();
    }

    async announce(rawMessage, options = {}) {
      this._assertOnline();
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
        await delay(280);
        this._log('rcon', `bossbar add bloque:aviso ${JSON.stringify({ text: message })}`);
        this._log('rcon', `bossbar set bloque:aviso color ${color}`);
        this._log('chat', `Barra de jefe: ${message}`);
        this._log('ok', `Anuncio en barra de jefe enviado (${color}).`);
        this._emit();
        return;
      }
      if (mode === 'title') {
        if (!message) throw new Error('Escribe un título para mostrar en pantalla completa.');
        if (message.length > 90) throw new Error('El título no puede superar los 90 caracteres.');
        const subtitle = String(data.subtitle ?? '').trim();
        if (subtitle.length > 120) throw new Error('El subtítulo no puede superar los 120 caracteres.');
        const times = data.times && typeof data.times === 'object' ? data.times : {};
        const stay = Math.max(0.5, Math.min(30, Number(times.stay) || 4));
        const fadeIn = Math.max(0, Math.min(10, Number(times.fadeIn) || 0.5));
        const fadeOut = Math.max(0, Math.min(10, Number(times.fadeOut) || 0.5));
        const ticks = [Math.round(fadeIn * 20), Math.max(10, Math.round(stay * 20)), Math.round(fadeOut * 20)];
        await delay(320);
        this._assertOnline();
        this._log('rcon', `title @a times ${ticks.join(' ')}`);
        if (subtitle) this._log('rcon', `title @a subtitle ${JSON.stringify({ text: subtitle })}`);
        this._log('rcon', `title @a title ${JSON.stringify({ text: message })}`);
        this._log('chat', `Pantalla completa: ${message}${subtitle ? ` — ${subtitle}` : ''}`);
        this._log('ok', 'Anuncio a pantalla completa enviado a todos los jugadores.');
        this._emit();
        return;
      }
      if (!message) throw new Error('Escribe un mensaje para anunciar.');
      if (message.length > 200) throw new Error('El anuncio no puede superar los 200 caracteres.');
      await delay(320);
      this._assertOnline();

      this._log('rcon', `say ${message}`);
      this._log('chat', `Anuncio: ${message}`);
      this._log('ok', 'Anuncio enviado a todos los jugadores.');
      this._emit();
    }

    /* ----------------------------------------------------------------------
       Reinicio (simula el flujo real: save-all → stop → Docker relanza → healthy)
       ---------------------------------------------------------------------- */

    async restartServer(onStep) {
      const current = this.state.server.state;
      if (current === 'restarting' || current === 'starting') throw new Error('Ya hay un reinicio en curso.');
      if (current !== 'online') throw new Error('El servidor no está en línea.');

      const notify = (payload) => {
        try { onStep?.(payload); } catch (err) { console.error('[mock-api] onStep error:', err); }
      };

      const previousPlayers = this.state.players.map((p) => ({ ...p }));
      const steps = [
        { key: 'save', label: 'Guardando mundo', detail: 'save-all antes de apagar' },
        { key: 'stop', label: 'Deteniendo servidor', detail: 'stop limpio por RCON' },
        { key: 'start', label: 'Iniciando contenedor', detail: 'Docker levanta mc-server otra vez' },
        { key: 'wait', label: 'Esperando conexión', detail: 'Comprobando salud del servidor' },
      ];

      // Paso 0: guardando
      this.state.server.state = 'restarting';
      this.state.server.tps = 0;
      this.state.server.cpu = 0;
      this._log('rcon', 'save-all');
      this._log('warn', 'Reinicio solicitado desde el panel. Guardando mundo…');
      this._emit();
      notify({ index: 0, steps });
      await delay(760);

      // Paso 1: deteniendo
      this._log('rcon', 'stop');
      this._log('info', 'Servidor detenido. Reiniciando contenedor mc-server…');
      this.state.server.state = 'offline';
      this.state.players = [];
      this.state.server.ramUsed = 0;
      this.state.server.tps = 0;
      this._emit();
      notify({ index: 1, steps });
      await delay(880);

      // Paso 2: arrancando contenedor
      this.state.server.state = 'starting';
      this._log('info', 'Contenedor mc-server iniciado. Cargando Paper 26.3…');
      this._emit();
      notify({ index: 2, steps });
      await delay(1050);
      this.state.server.ramUsed = 1.6;

      // Paso 3: esperando a que responda
      notify({ index: 3, steps });
      await delay(950);

      // Listo
      this.state.server.state = 'online';
      this.state.server.uptimeSeconds = 3;
      this.state.server.tps = 20.0;
      this.state.server.cpu = 11;
      this.state.server.ramUsed = 2.6;
      this._log('ok', 'Done (2.418s)! For help, type "help".');
      this.state.players = previousPlayers.map((p) => ({
        ...p,
        ping: Math.max(12, Math.round(p.ping - 3 + (Math.random() * 4 - 2))),
      }));
      for (const player of this.state.players) {
        this._log('join', `${player.name} se ha reconectado.`);
      }
      this._emit();
      notify({ index: steps.length, steps, done: true });
      return true;
    }

    /* ----------------------------------------------------------------------
       Varios mundos (simulación)
       ---------------------------------------------------------------------- */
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

    _slugifyWorldName(name) {
      const slug = String(name)
        .normalize('NFKD')
        .replace(/[\u0300-\u036f]/g, '')
        .toLowerCase()
        .replace(/[^a-z0-9]+/g, '-')
        .replace(/^-+|-+$/g, '')
        .slice(0, 28)
        .replace(/-+$/g, '');
      return slug || 'mundo';
    }

    _uniqueWorldId(name) {
      const base = this._slugifyWorldName(name);
      const existing = new Set((this.state.worlds.items || []).map((world) => world.id));
      let slug = base;
      let counter = 2;
      while (existing.has(slug)) {
        const suffix = `-${counter}`;
        slug = `${base.slice(0, 36 - suffix.length).replace(/-+$/g, '')}${suffix}`;
        counter += 1;
      }
      return slug;
    }

    async switchWorld(worldId, onStep) {
      this._assertOnline();
      const worlds = this.state.worlds;
      const target = worlds.items.find((world) => world.id === worldId);
      if (!target) throw new Error('El mundo seleccionado no existe.');
      if (worlds.activeId === worldId) throw new Error('Ese mundo ya está activo.');

      const steps = WORLD_SWITCH_STEPS;
      const notify = (payload) => {
        try { onStep?.(payload); } catch (err) { console.error('[mock-api] onStep error:', err); }
      };
      const playersBackup = this.state.players.map((player) => ({ ...player }));

      this._log('rcon', 'save-all');
      this._log('warn', `Cambiando al mundo «${target.name}». Guardando y deteniendo el servidor…`);
      for (let i = 0; i < steps.length; i++) {
        notify({ index: i, steps, done: false });
        await delay(360);
      }

      const now = new Date().toISOString();
      target.lastPlayedAt = now;
      worlds.activeId = worldId;
      this.state.world.name = worldId;
      this.state.server.uptimeSeconds = 3;
      this._log('rcon', 'stop');
      this._log('info', `Mundo «${target.name}» activado. Servidor reiniciado.`);
      this.state.players = playersBackup;
      for (const player of this.state.players) this._log('join', `${player.name} se ha reconectado.`);
      this._log('ok', `El mundo «${target.name}» ya está en línea.`);
      this._emit();
      notify({ index: steps.length, steps, done: true });
      return true;
    }

    async createWorld(rawName, onStep) {
      this._assertOnline();
      const name = this.validateWorldName(rawName);
      const worlds = this.state.worlds;
      if (worlds.items.some((world) => world.name.toLowerCase() === name.toLowerCase())) {
        throw new Error('Ya existe un mundo con ese nombre.');
      }
      if (worlds.items.length >= MAX_WORLDS) {
        throw new Error(`Se alcanzó el máximo de ${MAX_WORLDS} mundos.`);
      }
      const id = this._uniqueWorldId(name);
      const steps = WORLD_CREATE_STEPS;
      const notify = (payload) => {
        try { onStep?.(payload); } catch (err) { console.error('[mock-api] onStep error:', err); }
      };
      const playersBackup = this.state.players.map((player) => ({ ...player }));

      this._log('rcon', 'save-all');
      this._log('warn', `Creando mundo «${name}». Guardando y deteniendo el servidor…`);
      for (let i = 0; i < steps.length; i++) {
        notify({ index: i, steps, done: false });
        await delay(360);
      }

      const now = new Date().toISOString();
      worlds.items.push({ id, name, createdAt: now, lastPlayedAt: now });
      worlds.activeId = id;
      this.state.world.name = id;
      this.state.world.day = 1;
      this.state.world.time = 'day';
      this.state.world.weather = 'clear';
      this.state.server.uptimeSeconds = 3;
      this._log('rcon', 'stop');
      this._log('info', `Mundo «${name}» creado y activado.`);
      this.state.players = playersBackup;
      for (const player of this.state.players) this._log('join', `${player.name} se ha reconectado.`);
      this._log('ok', `El mundo «${name}» ya está en línea.`);
      this._emit();
      notify({ index: steps.length, steps, done: true });
      return { id, name };
    }

    async deleteWorld(worldId, confirmName, onStep) {
      this._assertOnline();
      const worlds = this.state.worlds;
      const target = worlds.items.find((world) => world.id === worldId);
      if (!target) throw new Error('El mundo seleccionado no existe.');
      if (worlds.activeId === worldId) throw new Error('No puedes borrar el mundo activo. Activa otro mundo primero.');
      if (String(confirmName ?? '').trim().toLowerCase() !== target.name.toLowerCase()) {
        throw new Error('El nombre de confirmación no coincide con el del mundo.');
      }
      const steps = DELETE_STEPS;
      const notify = (payload) => {
        try { onStep?.(payload); } catch (err) { console.error('[mock-api] onStep error:', err); }
      };

      this._log('warn', `Borrando mundo «${target.name}»…`);
      for (let i = 0; i < steps.length; i++) {
        notify({ index: i, steps, done: false });
        await delay(340);
      }
      worlds.items = worlds.items.filter((world) => world.id !== worldId);
      this._log('info', 'Eliminando las carpetas guardadas del mundo…');
      this._log('ok', `Mundo «${target.name}» borrado del almacén.`);
      this._emit();
      notify({ index: steps.length, steps, done: true });
      return true;
    }

    async restartPlayitAgent() {
      await delay(500);
      const playit = this.state.playit;
      if (playit) {
        playit.agentRunning = true;
        playit.agentStatus = 'running';
        playit.uptimeSeconds = 2;
        playit.agentKeyOk = true;
        playit.agentError = null;
        playit.updatedAt = new Date().toISOString();
      }
      this._log('info', 'Agente de playit.gg reiniciado.');
      this._emit();
      return true;
    }

    /* ----------------------------------------------------------------------
       Perfil del servidor (descripción/MOTD e icono) — simulación
       ---------------------------------------------------------------------- */
    _cleanMotd(raw) {
      const text = String(raw ?? '').replace(/\r\n?/g, '\n').replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f]/g, '');
      const lines = text.split('\n').map((line) => line.trim()).filter((line, index, arr) => {
        if (line !== '') return true;
        const before = arr.slice(0, index).some((item) => item.trim() !== '');
        const after = arr.slice(index + 1).some((item) => item.trim() !== '');
        return before && after;
      });
      while (lines.length && !lines[0]) lines.shift();
      while (lines.length && !lines[lines.length - 1]) lines.pop();
      if (!lines.length) throw new Error('Escribe una descripción para el servidor.');
      if (lines.length > 2) throw new Error('La descripción admite como máximo 2 líneas.');
      for (const line of lines) {
        if (line.length > 60) throw new Error('Cada línea puede tener como máximo 60 caracteres.');
      }
      return lines.join('\n');
    }

    async updateServerProfile(payload, onStep) {
      this._assertOnline();
      const data = payload || {};
      const motd = this._cleanMotd(data.motd);
      const removeIcon = Boolean(data.removeIcon);
      const iconBase64 = !removeIcon && data.iconBase64 ? String(data.iconBase64) : null;
      const steps = PROFILE_STEPS;
      const notify = (stepPayload) => {
        try { onStep?.(stepPayload); } catch (err) { console.error('[mock-api] onStep error:', err); }
      };
      const playersBackup = this.state.players.map((player) => ({ ...player }));

      this._log('rcon', 'save-all');
      this._log('warn', 'Actualizando el perfil del servidor (descripción e icono)…');
      for (let i = 0; i < steps.length; i++) {
        notify({ index: i, steps, done: false });
        await delay(320);
      }

      this.state.server.motd = motd;
      if (removeIcon) {
        this.state.server.iconUrl = null;
        this._log('info', 'Icono del servidor eliminado.');
      } else if (iconBase64) {
        this.state.server.iconUrl = `data:image/png;base64,${iconBase64}`;
        this._log('info', 'Icono del servidor actualizado (64×64).');
      }
      this._log('info', 'Descripción del servidor actualizada.');
      if (typeof data.quietRconChat === 'boolean') {
        this.state.server.broadcastRconToOps = !data.quietRconChat;
        this._log('info', data.quietRconChat
          ? 'Logs de RCON/consola en el chat de operadores: ocultos.'
          : 'Logs de RCON/consola en el chat de operadores: visibles.');
      }
      this._log('rcon', 'stop');
      this.state.server.uptimeSeconds = 3;
      this.state.players = playersBackup;
      for (const player of this.state.players) this._log('join', `${player.name} se ha reconectado.`);
      this._log('ok', 'Perfil del servidor actualizado y aplicado.');
      this._emit();
      notify({ index: steps.length, steps, done: true });
      return true;
    }

    /* ----------------------------------------------------------------------
       Multiinstancia + watchdog de RAM (simulación para la demo)
       ---------------------------------------------------------------------- */

    _ramRiskMessage() {
      return 'Aviso de RAM, Este servidor **NO** tiene la suficiente ram para correr este servidor secundario, al correrlo pones tus mundos, servidor, y HA en riesgo, SOLO has esto si estas seguro que no te pasaras del limite';
    }

    _estimateMock(worldId, memoryGb, worldSizeGb = 0.05) {
      const existing = this.state.instances.items.find((i) => i.worldId === worldId);
      const world = this.state.worlds.items.find((w) => w.id === worldId) || (existing ? { id: worldId, name: existing.worldName || existing.name } : null);
      if (!world || worldId === this.state.worlds.activeId) {
        throw new Error('Ese mundo no está disponible en el almacén para una instancia secundaria.');
      }
      const primary = this.state.instances.primary;
      const engineLabel = primary.engine || 'Paper';
      const mods = Number(primary.modsCount) || 0;
      const plugins = Number(primary.pluginsCount) || 0;
      const isForge = /forge/i.test(engineLabel);
      const isModded = isForge || /fabric|quilt/i.test(engineLabel);
      const base = isForge ? 1.8 : 1.3;
      const addons = isModded ? mods * 0.09 : plugins * 0.04;
      const addonsLabel = isModded ? `${mods} mods × 0,09 GB` : `${plugins} plugins × 0,04 GB`;
      const worldExtra = Math.max(0.2, Math.min(0.6, 0.2 + Number(worldSizeGb) * 0.05));
      const heap = Math.round((base + addons + worldExtra) * 100) / 100;
      const native = Math.round((0.6 + 0.18 * heap) * 100) / 100;
      const estimated = Math.round((heap + native) * 100) / 100;
      const suggested = Math.max(0.5, Math.ceil(estimated * 2) / 2);
      let assigned = memoryGb === undefined || memoryGb === null || memoryGb === '' ? suggested : Number(memoryGb);
      if (!Number.isFinite(assigned) || assigned <= 0) assigned = suggested;
      assigned = Math.max(0.5, Math.min(64, Math.round(assigned * 2) / 2));
      const maxReserved = Math.round((assigned + (0.6 + 0.18 * assigned)) * 100) / 100;
      const estimate = {
        engineLabel,
        engineType: primary.engineType || 'PAPER',
        baseGb: base,
        addonsGb: Math.round(addons * 100) / 100,
        addonsLabel,
        modsCount: mods,
        pluginsCount: plugins,
        worldSizeGb: Number(worldSizeGb),
        worldExtraGb: Math.round(worldExtra * 100) / 100,
        heapGb: heap,
        nativeOverheadGb: native,
        estimatedGb: estimated,
        rangeLowGb: Math.round(estimated * 0.85 * 100) / 100,
        rangeHighGb: Math.round(estimated * 1.25 * 100) / 100,
        suggestedMemoryGb: suggested,
        assignedMemoryGb: assigned,
        maxReservedGb: maxReserved,
        containerLimitGb: Math.round((maxReserved + 0.25) * 100) / 100,
      };
      const ram = this.state.ram;
      const usable = Math.max(0, Math.round((ram.availableGb - ram.reserveHaGb) * 100) / 100);
      const margin = Math.round((usable - maxReserved) * 100) / 100;
      let risk;
      if (estimated > usable || assigned > usable) {
        risk = {
          level: 'risk',
          title: 'Aviso de RAM',
          message: this._ramRiskMessage(),
          usableGb: usable,
          marginGb: margin,
          estimatedGb: estimated,
          assignedMemoryGb: assigned,
          maxReservedGb: maxReserved,
          availableGb: ram.availableGb,
          reserveGb: ram.reserveHaGb,
        };
      } else if (maxReserved > usable) {
        risk = {
          level: 'caution',
          title: 'RAM justa',
          message: `Cabe justo: el estimado (${estimated.toFixed(1)} GB) cabe en lo disponible para Minecraft (${usable.toFixed(1)} GB), pero el máximo reservado (${maxReserved.toFixed(1)} GB) lo supera. Si el servidor usa toda su heap podría faltar RAM; considera bajar la RAM asignada.`,
          usableGb: usable,
          marginGb: margin,
          estimatedGb: estimated,
          assignedMemoryGb: assigned,
          maxReservedGb: maxReserved,
          availableGb: ram.availableGb,
          reserveGb: ram.reserveHaGb,
        };
      } else {
        risk = {
          level: 'ok',
          title: 'RAM suficiente',
          message: `RAM suficiente: estimado ${estimated.toFixed(1)} GB (máx. ${maxReserved.toFixed(1)} GB), disponible para Minecraft ${usable.toFixed(1)} GB, margen ${margin.toFixed(1)} GB.`,
          usableGb: usable,
          marginGb: margin,
          estimatedGb: estimated,
          assignedMemoryGb: assigned,
          maxReservedGb: maxReserved,
          availableGb: ram.availableGb,
          reserveGb: ram.reserveHaGb,
        };
      }
      const usedPorts = new Set([25565, ...this.state.instances.items.map((i) => i.port)]);
      let suggestedPort = 25566;
      while (usedPorts.has(suggestedPort)) suggestedPort += 1;
      return { worldId, worldName: world.name, worldSizeGb, estimate, ram: clone(ram), risk, suggestedPort };
    }

    async estimateInstance(worldId, memoryGb) {
      await delay(120);
      return clone(this._estimateMock(String(worldId ?? ''), memoryGb));
    }

    async createInstance(payload = {}) {
      await delay(350);
      const worldId = String(payload.worldId ?? '');
      const info = this._estimateMock(worldId, payload.memoryGb);
      const id = worldId;
      let port = payload.port === undefined || payload.port === null || payload.port === '' ? info.suggestedPort : Number(payload.port);
      if (!Number.isInteger(port) || port < 1024 || port > 65535) throw new Error('Puerto inválido: usa un número entre 1024 y 65535.');
      const usedPorts = new Set([25565, ...this.state.instances.items.map((i) => i.port)]);
      if (usedPorts.has(port)) throw new Error(`El puerto ${port} ya está en uso por otra instancia o por el servidor principal.`);
      if (this.state.instances.items.some((i) => i.id === id)) throw new Error('Ese mundo ya está asignado a una instancia secundaria.');
      if (info.risk.level === 'risk' && !payload.force) throw new Error(info.risk.message);
      const world = this.state.worlds.items.find((w) => w.id === worldId);
      const now = new Date().toISOString();
      const item = {
        id,
        name: info.worldName,
        worldId,
        worldName: info.worldName,
        worldMeta: { createdAt: world ? world.createdAt : null, lastPlayedAt: world ? world.lastPlayedAt : null },
        port,
        memoryGb: info.estimate.assignedMemoryGb,
        protected: Boolean(payload.protected),
        createdAt: now,
        startedAt: now,
        pausedByWatchdog: false,
        pausedAt: null,
        pauseReason: null,
        containerName: `bc-secondary-${id}`,
        engine: info.estimate.engineLabel,
        engineType: info.estimate.engineType,
        state: 'running',
        running: true,
        status: 'running',
        memUsageGb: Math.round(info.estimate.estimatedGb * 0.72 * 10) / 10,
        containerLimitGb: info.estimate.containerLimitGb,
        oomKilled: false,
        exists: true,
        role: 'secondary',
      };
      this.state.instances.items.push(item);
      this.state.worlds.items = this.state.worlds.items.filter((w) => w.id !== worldId);
      if (info.risk.level === 'risk') {
        this._log('warn', `Instancia secundaria «${item.name}» iniciada con riesgo de RAM (forzado por el usuario). ${this._ramRiskMessage()}`);
      } else {
        this._log('warn', `Instancia secundaria «${item.name}» creada en el puerto ${port} (RAM asignada ${item.memoryGb} GB, estimado ${info.estimate.estimatedGb} GB).`);
      }
      this._emit();
      return {};
    }

    async startInstance(id, force = false) {
      await delay(350);
      const item = this.state.instances.items.find((i) => i.id === String(id ?? ''));
      if (!item) throw new Error('La instancia secundaria no existe.');
      if (item.running) throw new Error('La instancia secundaria ya está en ejecución.');
      const info = this._estimateMock(item.worldId, item.memoryGb);
      if (info.risk.level === 'risk' && !force) throw new Error(info.risk.message);
      item.running = true;
      item.state = 'running';
      item.status = 'running';
      item.pausedByWatchdog = false;
      item.pausedAt = null;
      item.pauseReason = null;
      item.startedAt = new Date().toISOString();
      item.memUsageGb = Math.round(info.estimate.estimatedGb * 0.72 * 10) / 10;
      if (this.state.watchdog.alert && this.state.watchdog.alert.instanceId === item.id) this.state.watchdog.alert = null;
      this._log(info.risk.level === 'risk' ? 'warn' : 'info', info.risk.level === 'risk'
        ? `Instancia «${item.name}» iniciada con riesgo de RAM (forzado por el usuario). ${this._ramRiskMessage()}`
        : `Instancia secundaria «${item.name}» iniciada en el puerto ${item.port} (RAM asignada ${item.memoryGb} GB).`);
      this._emit();
      return {};
    }

    async stopInstance(id) {
      await delay(250);
      const item = this.state.instances.items.find((i) => i.id === String(id ?? ''));
      if (!item) throw new Error('La instancia secundaria no existe.');
      item.running = false;
      item.state = 'stopped';
      item.status = 'exited';
      item.memUsageGb = 0;
      item.pausedByWatchdog = false;
      item.pausedAt = null;
      item.pauseReason = null;
      this._log('info', `Instancia secundaria «${item.name}» detenida.`);
      this._emit();
      return {};
    }

    async updateInstance(id, payload = {}) {
      await delay(180);
      const item = this.state.instances.items.find((i) => i.id === String(id ?? ''));
      if (!item) throw new Error('La instancia secundaria no existe.');
      if (payload.memoryGb !== undefined && payload.memoryGb !== null && payload.memoryGb !== '') {
        if (item.running) throw new Error('Detén la instancia secundaria para cambiar su RAM asignada.');
        const memory = Math.round(Number(payload.memoryGb) * 2) / 2;
        if (!Number.isFinite(memory) || memory < 0.5 || memory > 64) throw new Error('La RAM asignada debe estar entre 0.5 y 64 GB.');
        item.memoryGb = memory;
      }
      if (payload.protected !== undefined) item.protected = Boolean(payload.protected);
      this._log('info', `Instancia secundaria «${item.name}» actualizada (RAM ${item.memoryGb} GB, protegida: ${item.protected ? 'sí' : 'no'}).`);
      this._emit();
      return {};
    }

    async deleteInstance(id) {
      await delay(350);
      const item = this.state.instances.items.find((i) => i.id === String(id ?? ''));
      if (!item) throw new Error('La instancia secundaria no existe.');
      this.state.instances.items = this.state.instances.items.filter((i) => i.id !== item.id);
      if (!this.state.worlds.items.some((w) => w.id === item.id)) {
        this.state.worlds.items.push({
          id: item.id,
          name: item.worldName || item.name,
          createdAt: item.worldMeta ? item.worldMeta.createdAt : null,
          lastPlayedAt: new Date().toISOString(),
        });
      }
      if (this.state.watchdog.alert && this.state.watchdog.alert.instanceId === item.id) this.state.watchdog.alert = null;
      this._log('info', `Instancia secundaria «${item.name}» eliminada; el mundo volvió al almacén.`);
      this._emit();
      return {};
    }

    async syncInstance(id) {
      await delay(250);
      const item = this.state.instances.items.find((i) => i.id === String(id ?? ''));
      if (!item) throw new Error('La instancia secundaria no existe.');
      if (item.running) throw new Error('Detén la instancia secundaria para sincronizar mods y configuración.');
      this._log('info', `Instancia secundaria «${item.name}» sincronizada desde el servidor principal (mods/, config/).`);
      this._emit();
      return { copied: ['mods/', 'plugins/', 'config/'] };
    }

    async setPrimaryMemory(memoryGb) {
      await delay(150);
      const memory = Math.round(Number(memoryGb) * 2) / 2;
      if (!Number.isFinite(memory) || memory < 0.5 || memory > 64) throw new Error('La RAM del servidor principal debe estar entre 0.5 y 64 GB.');
      this.state.instances.settings.primaryMemoryGb = memory;
      this.state.instances.primary.memoryGb = memory;
      this._log('info', `Presupuesto declarado del servidor principal actualizado a ${memory.toFixed(1)} GB (valor mostrado en el panel).`);
      this._emit();
      return {};
    }

    async dismissWatchdog() {
      await delay(100);
      this.state.watchdog.alert = null;
      this._emit();
      return {};
    }

    async dismissLastError() {
      await delay(60);
      if (this.state.meta) this.state.meta.lastError = null;
      this._emit();
      return {};
    }

    _syncMockSwap() {
      this.state.swap = clone(this._swap);
    }

    async createSwap(sizeGb) {
      await delay(300);
      const size = Math.round(Number(sizeGb) * 2) / 2;
      if (!Number.isFinite(size) || size < 0.5 || size > 16) {
        throw new Error('El tamaño de swap debe estar entre 0.5 y 16 GB.');
      }
      if (this._swap.file.exists) {
        throw new Error('Ya existe un archivo de swap. Actívalo, desactívalo o elimínalo antes de crear otro.');
      }
      this._swap.totalGb = size;
      this._swap.freeGb = size;
      this._swap.usedGb = 0;
      this._swap.usedPct = 0;
      this._swap.inUse = false;
      this._swap.alert = null;
      this._swap.file = { exists: true, sizeGb: size, active: true, enabled: true };
      this._swap.settings = { sizeGb: size };
      this._log('warn', `Swap creada y activada: ${size} GB. El rendimiento puede bajar si el sistema empieza a usarla.`);
      this._syncMockSwap();
      this._emit();
      return { swap: clone(this._swap) };
    }

    async activateSwap() {
      await delay(200);
      if (!this._swap.file.exists) throw new Error('No hay ningún archivo de swap creado.');
      this._swap.file.active = true;
      this._swap.file.enabled = true;
      this._swap.totalGb = this._swap.file.sizeGb;
      this._swap.freeGb = this._swap.totalGb;
      this._swap.usedGb = 0;
      this._swap.usedPct = 0;
      this._log('warn', 'Swap activada.');
      this._syncMockSwap();
      this._emit();
      return { swap: clone(this._swap) };
    }

    async deactivateSwap() {
      await delay(200);
      if (!this._swap.file.active) throw new Error('La swap ya está desactivada.');
      this._swap.file.active = false;
      this._swap.file.enabled = false;
      this._swap.totalGb = 0;
      this._swap.freeGb = 0;
      this._swap.usedGb = 0;
      this._swap.usedPct = 0;
      this._swap.inUse = false;
      this._swap.alert = null;
      this._log('info', 'Swap desactivada (el archivo se conserva).');
      this._syncMockSwap();
      this._emit();
      return { swap: clone(this._swap) };
    }

    async deleteSwap() {
      await delay(200);
      this._swap.totalGb = 0;
      this._swap.freeGb = 0;
      this._swap.usedGb = 0;
      this._swap.usedPct = 0;
      this._swap.inUse = false;
      this._swap.alert = null;
      this._swap.file = { exists: false, sizeGb: 0, active: false, enabled: false };
      this._swap.settings = { sizeGb: 0 };
      this._log('info', 'Archivo de swap eliminado.');
      this._syncMockSwap();
      this._emit();
      return { swap: clone(this._swap) };
    }

    /* ----------------------------------------------------------------------
       Apagado suave + barra de jefe (simulación para la demo)
       ---------------------------------------------------------------------- */

    _mockTransferTarget(port) {
      const tunnel = (this.state.playit.tunnels || []).find((t) => {
        const type = String(t.tunnelType || '').toLowerCase();
        return t.active && t.domain && Number(t.localPort) === Number(port) && type !== 'https' && type !== 'http';
      });
      if (!tunnel) return null;
      const parts = String(tunnel.domain).split(':');
      const host = parts[0];
      const portNum = parts[1] && /^\d+$/.test(parts[1]) ? Number(parts[1]) : 25565;
      return {
        host,
        port: portNum,
        source: 'playit',
        tunnel: { id: tunnel.id, name: tunnel.name, domain: tunnel.domain, tunnelType: tunnel.tunnelType, localPort: tunnel.localPort },
      };
    }

    async softOptions() {
      await delay(120);
      const destinations = this.state.instances.items.map((item) => {
        const target = this._mockTransferTarget(item.port);
        return {
          id: item.id,
          name: item.worldName || item.name,
          port: item.port,
          running: Boolean(item.running),
          protected: Boolean(item.protected),
          transferTarget: target,
          lanTarget: { host: '192.168.1.100', port: item.port, source: 'lan', tunnel: null },
          tunnel: target ? target.tunnel : null,
        };
      });
      const primaryTarget = this._mockTransferTarget(25565) || { host: '192.168.1.100', port: 25565, source: 'lan', tunnel: null };
      return clone({
        destinations,
        primaryTarget,
        maintenance: this.state.maintenance,
        gatewayRunning: Boolean(this.state.soft && this.state.soft.active),
        gatewayPort: 25565,
      });
    }

    async startSafeRestart(payload = {}, onStep) {
      this._assertOnline();
      const destinationId = String(payload.destinationId || '');
      const dest = this.state.instances.items.find((i) => i.id === destinationId);
      if (!dest) throw new Error('La instancia destino no existe.');
      const steps = [0, 1, 2, 3, 4, 5, 6];
      for (const index of steps) {
        onStep?.({ index, steps: null, done: false });
        await delay(190);
      }
      const label = dest.worldName || dest.name;
      const target = this._mockTransferTarget(dest.port) || { host: '192.168.1.100', port: dest.port };
      const primaryTarget = this._mockTransferTarget(25565) || { host: '192.168.1.100', port: 25565 };
      const text = String(payload.bossbarText || `Reinicio del servidor: te llevamos a «${label}» mientras se aplican los cambios…`).trim();
      const color = String(payload.bossbarColor || 'yellow').toLowerCase();
      dest.running = true;
      dest.state = 'running';
      dest.memUsageGb = 1.4;
      this._log('info', `Instancia destino «${label}» iniciada y lista para recibir jugadores.`);
      this._log('rcon', `bossbar add bloque:aviso ${JSON.stringify({ text })}`);
      this._log('rcon', `bossbar set bloque:aviso color ${color}`);
      this._log('rcon', `transfer ${target.host} ${target.port} @a`);
      this._log('ok', `Jugadores transferidos a «${label}» (${target.host}:${target.port}).`);
      this._log('rcon', 'stop');
      this._log('ok', 'Modo mantenimiento activo en el puerto 25565 mientras se reinicia el principal.');
      this._log('info', 'Servidor principal iniciado. Comprobando mods y datapacks…');
      const datapacks = (this._datapacks[this.state.worlds.activeId] || []).map((d) => d.name);
      this.state.healthCheck = {
        ok: true,
        errors: [],
        datapacks,
        modsCount: 0,
        checkedAt: new Date().toISOString(),
        startedAt: new Date().toISOString(),
      };
      this._log('ok', 'Mods y datapacks comprobados sin errores.');
      this._log('rcon', `transfer ${primaryTarget.host} ${primaryTarget.port} @a`);
      this._log('ok', `Jugadores devueltos al mundo original (${primaryTarget.host}:${primaryTarget.port}).`);
      this._log('ok', 'Reinicio seguro completado: jugadores devueltos al mundo original.');
      this.state.server.state = 'online';
      this.state.server.uptimeSeconds = 3;
      this.state.server.tps = 20.0;
      this.state.server.cpu = 12;
      this.state.server.ramUsed = 2.8;
      this.state.soft = {
        ...this.state.soft,
        active: false,
        lastReturnAt: new Date().toISOString(),
        lastDestinationId: dest.id,
        lastDestinationName: label,
      };
      this._emit();
      onStep?.({ index: steps.length, steps: null, done: true });
      return true;
    }

    async listDatapacks(worldId) {
      await delay(100);
      const GLOBAL_ID = '__global__';
      const activeId = this.state.worlds.activeId;
      const items = this.state.worlds.items || [];
      const activeItem = items.find((w) => w.id === activeId);
      const worlds = [
        { id: GLOBAL_ID, name: 'Datapacks globales (todos los mundos)', active: false, global: true },
        { id: activeId, name: (activeItem && activeItem.name) || 'Mundo principal', active: true, global: false },
        ...items.filter((w) => w.id !== activeId).map((w) => ({ id: w.id, name: w.name, active: false, global: false })),
      ];
      const wid = worldId ? String(worldId) : activeId;
      if (!worlds.some((w) => w.id === wid)) throw new Error('El mundo seleccionado no existe.');
      if (!this._datapacks[wid]) this._datapacks[wid] = [];
      if (!this._datapacks[GLOBAL_ID]) this._datapacks[GLOBAL_ID] = [];
      const isGlobal = wid === GLOBAL_ID;
      const globalEntries = this._datapacks[GLOBAL_ID] || [];
      const globalNames = new Set(globalEntries.map((d) => d.name));
      if (!isGlobal) {
        const synced = (this._datapacks[wid] || []).filter((d) => !d.global || globalNames.has(d.name));
        globalEntries.forEach((g) => {
          const existing = synced.find((d) => d.name === g.name);
          if (existing) existing.global = true;
          else synced.push({ ...g, global: true });
        });
        this._datapacks[wid] = synced;
      }
      const datapacks = (this._datapacks[wid] || [])
        .map((d) => ({ ...d, global: isGlobal || globalNames.has(d.name) }))
        .sort((a, b) => a.name.localeCompare(b.name));
      return clone({
        worldId: wid,
        worldName: isGlobal ? 'Datapacks globales' : (worlds.find((w) => w.id === wid) || {}).name,
        global: isGlobal,
        activeWorld: isGlobal || wid === activeId,
        worlds,
        datapacks,
      });
    }

    async uploadDatapack(worldId, filename, dataBase64) {
      await delay(220);
      const GLOBAL_ID = '__global__';
      const activeId = this.state.worlds.activeId;
      const wid = worldId ? String(worldId) : activeId;
      const isGlobal = wid === GLOBAL_ID;
      if (!isGlobal && !(this.state.worlds.items || []).some((w) => w.id === wid)) {
        throw new Error('El mundo seleccionado no existe.');
      }
      const name = String(filename || '').trim();
      if (!/\.zip$/i.test(name) || name.includes('/') || name.includes('\\')) {
        throw new Error('El datapack debe ser un archivo .zip con un nombre válido.');
      }
      if (!String(dataBase64 || '').trim()) throw new Error('No se recibió el archivo del datapack.');
      if (!this._datapacks[GLOBAL_ID]) this._datapacks[GLOBAL_ID] = [];
      const globalNames = new Set(this._datapacks[GLOBAL_ID].map((d) => d.name));
      if (!isGlobal && globalNames.has(name)) {
        throw new Error(`«${name}» ya existe como datapack global. Gestiónalo desde «Datapacks globales» o usa otro nombre.`);
      }
      if (!this._datapacks[wid]) this._datapacks[wid] = [];
      if (this._datapacks[wid].some((d) => d.name.toLowerCase() === name.toLowerCase())) {
        throw new Error(`Ya existe un datapack llamado «${name}». Bórralo primero o usa otro nombre.`);
      }
      const sizeBytes = Math.round((String(dataBase64).length * 3) / 4);
      this._datapacks[wid].push({ name, type: 'zip', sizeBytes, global: isGlobal });
      if (isGlobal) {
        Object.keys(this._datapacks).forEach((key) => {
          if (key === GLOBAL_ID) return;
          const list = this._datapacks[key];
          const existing = list.find((d) => d.name === name);
          if (existing) existing.global = true;
          else list.push({ name, type: 'zip', sizeBytes, global: true });
        });
      }
      this._log('info', isGlobal ? `Datapack global «${name}» subido y aplicado a todos los mundos.` : `Datapack «${name}» subido.`);
      this._emit();
      return clone({
        worldId: wid,
        global: isGlobal,
        name,
        needsRestart: isGlobal || wid === activeId,
        datapacks: this._datapacks[wid].slice().sort((a, b) => a.name.localeCompare(b.name)),
      });
    }

    async deleteDatapack(worldId, name) {
      await delay(180);
      const GLOBAL_ID = '__global__';
      const activeId = this.state.worlds.activeId;
      const wid = worldId ? String(worldId) : activeId;
      const isGlobal = wid === GLOBAL_ID;
      if (!isGlobal && (this._datapacks[GLOBAL_ID] || []).some((d) => d.name === String(name || ''))) {
        throw new Error(`«${String(name || '')}» es un datapack global y se aplica a todos los mundos. Elimínalo desde «Datapacks globales».`);
      }
      const list = this._datapacks[wid] || [];
      const index = list.findIndex((d) => d.name === String(name || ''));
      if (index < 0) throw new Error('El datapack no existe.');
      const [removed] = list.splice(index, 1);
      if (isGlobal) {
        Object.keys(this._datapacks).forEach((key) => {
          if (key === GLOBAL_ID) return;
          this._datapacks[key] = this._datapacks[key].filter((d) => d.name !== removed.name);
        });
      }
      this._log('info', isGlobal ? `Datapack global «${removed.name}» eliminado de todos los mundos.` : `Datapack «${removed.name}» eliminado.`);
      this._emit();
      return clone({
        worldId: wid,
        global: isGlobal,
        name: removed.name,
        needsRestart: isGlobal || wid === activeId,
        datapacks: list.slice().sort((a, b) => a.name.localeCompare(b.name)),
      });
    }

    _resourcepackRecompute() {
      const rp = this._resourcepack;
      rp.publicPath = (rp.hasPack && rp.pack)
        ? `/resourcepack/demo-token/${encodeURIComponent(rp.pack.filename)}`
        : '';
      if (!rp.hasPack || !rp.pack) {
        rp.effectiveUrl = '';
      } else if (rp.urlMode === 'custom') {
        rp.effectiveUrl = String(rp.customUrl || '').trim();
      } else {
        const base = String(rp.baseUrl || '').trim().replace(/\/+$/, '')
          || (rp.detectedBaseUrls[0] && rp.detectedBaseUrls[0].url) || '';
        rp.effectiveUrl = base ? `${base}/resourcepack/demo-token/${encodeURIComponent(rp.pack.filename)}` : '';
      }
      const active = Boolean(rp.hasPack && rp.pack && rp.enabled && rp.effectiveUrl);
      const expected = active
        ? { url: rp.effectiveUrl, sha1: rp.pack.sha1, required: Boolean(rp.required), hasPrompt: Boolean(rp.prompt) }
        : { url: '', sha1: '', required: false, hasPrompt: false };
      const prev = rp.applied || {};
      rp.applied = {
        ...expected,
        matches: Boolean(
          prev.url === expected.url
          && prev.sha1 === expected.sha1
          && Boolean(prev.required) === expected.required
          && Boolean(prev.hasPrompt) === expected.hasPrompt
        ),
      };
    }

    async getResourcepack(refresh = false) {
      await delay(100);
      if (refresh) await delay(150);
      return clone(this._resourcepack);
    }

    async uploadResourcepack(filename, dataBase64) {
      await delay(220);
      const name = String(filename || '').trim();
      if (!/^[A-Za-z0-9][A-Za-z0-9._ -]{0,100}\.zip$/i.test(name) || name.includes('..')) {
        throw new Error('Nombre de resource pack inválido. Usa un archivo .zip sin rutas.');
      }
      const raw = String(dataBase64 || '').trim();
      if (!raw) throw new Error('No se recibió el archivo del resource pack.');
      const sizeBytes = Math.round((raw.length * 3) / 4);
      if (sizeBytes > this._resourcepack.limits.maxBytes) {
        const maxMb = Math.round(this._resourcepack.limits.maxBytes / (1024 * 1024));
        throw new Error(`El resource pack supera el máximo permitido de ${maxMb} MB.`);
      }
      let hash = '';
      for (let i = 0; i < 40; i += 1) {
        const code = raw.charCodeAt((i * 97 + name.length * 13) % raw.length) || 0;
        hash += ((code + i * 7) % 16).toString(16);
      }
      const rp = this._resourcepack;
      rp.hasPack = true;
      rp.enabled = true;
      rp.pack = { filename: name, sizeBytes, sha1: hash, uploadedAt: new Date().toISOString() };
      this._resourcepackRecompute();
      this._log('info', `Resource pack «${name}» subido (${(sizeBytes / (1024 * 1024)).toFixed(1)} MB).`);
      this._emit();
      return clone({ resourcepack: rp, needsRestart: false });
    }

    async applyResourcepack(payload = {}) {
      await delay(200);
      const rp = this._resourcepack;
      if (!rp.hasPack || !rp.pack) throw new Error('Sube primero un resource pack (.zip) antes de aplicarlo.');
      const prompt = String(payload.prompt ?? '').replace(/\s+/g, ' ').trim();
      if (prompt.length > rp.limits.maxPrompt) {
        throw new Error(`El mensaje del prompt no puede superar los ${rp.limits.maxPrompt} caracteres.`);
      }
      const urlMode = String(payload.urlMode || 'auto') === 'custom' ? 'custom' : 'auto';
      const customUrl = String(payload.customUrl || '').trim();
      const baseUrl = String(payload.baseUrl || '').trim().replace(/\/+$/, '');
      if (urlMode === 'custom') {
        if (!/^https?:\/\/[^\s]+$/i.test(customUrl)) {
          throw new Error('Escribe una URL personalizada válida que empiece por http:// o https://.');
        }
      } else {
        const detected = rp.detectedBaseUrls.map((d) => d.url);
        if (baseUrl && !detected.includes(baseUrl)) {
          throw new Error('El dominio elegido ya no está detectado en playit.gg. Vuelve a abrir la ventana y elige otro o usa una URL personalizada.');
        }
        if (!baseUrl && !detected.length) {
          throw new Error('No se detectó ningún túnel Website (HTTPS) de playit.gg apuntando al panel (127.0.0.1:18099). Crea ese túnel en playit.gg, espera unos segundos y pulsa «Actualizar detección», o usa una URL personalizada.');
        }
      }
      rp.required = Boolean(payload.required);
      rp.prompt = prompt;
      rp.urlMode = urlMode;
      rp.baseUrl = urlMode === 'auto' ? baseUrl : '';
      rp.customUrl = urlMode === 'custom' ? customUrl : '';
      rp.enabled = true;
      this._resourcepackRecompute();
      rp.applied = {
        url: rp.effectiveUrl,
        sha1: rp.pack.sha1,
        required: rp.required,
        hasPrompt: Boolean(rp.prompt),
        matches: true,
      };
      this._log('info', `Resource pack aplicado en server.properties; obligatorio: ${rp.required ? 'sí' : 'no'}.`);
      this._emit();
      return clone({ resourcepack: rp, needsRestart: true });
    }

    async deleteResourcepack() {
      await delay(180);
      const rp = this._resourcepack;
      rp.enabled = false;
      rp.hasPack = false;
      rp.pack = null;
      rp.publicPath = '';
      rp.effectiveUrl = '';
      rp.applied = { url: '', sha1: '', required: false, hasPrompt: false, matches: true };
      this._log('info', 'Resource pack eliminado y quitado de server.properties.');
      this._emit();
      return clone({ resourcepack: rp, needsRestart: true });
    }

    async updateMaintenance(payload = {}) {
      await delay(150);
      const current = this.state.maintenance || { message1: '§c§lMANTENIMIENTO', message2: '', iconBase64: null };
      const next = { ...current };
      if (payload.message1 !== undefined && payload.message1 !== null) {
        const line = String(payload.message1).trim();
        if (!line) next.message1 = '§c§lMANTENIMIENTO';
        else if (line.length > 60) throw new Error('La primera línea del mensaje de mantenimiento no puede superar los 60 caracteres.');
        else next.message1 = line;
      }
      if (payload.message2 !== undefined && payload.message2 !== null) {
        const line = String(payload.message2).trim();
        if (line.length > 60) throw new Error('La segunda línea del mensaje de mantenimiento no puede superar los 60 caracteres.');
        next.message2 = line;
      }
      if (payload.removeIcon) next.iconBase64 = null;
      else if (payload.iconBase64) next.iconBase64 = String(payload.iconBase64);
      this.state.maintenance = next;
      const live = Boolean(this.state.soft && this.state.soft.active);
      this._log('ok', 'Mensaje de mantenimiento actualizado' + (live ? ' y aplicado al instante.' : '.'));
      this._emit();
      return clone({ maintenance: next, live });
    }

    async repairGateway() {
      await delay(200);
      this._log('ok', 'Pasarela de mantenimiento reactivada manualmente.');
      this._emit();
      return {};
    }

    async startSoftShutdown(payload = {}, onStep) {
      this._assertOnline();
      const destinationId = String(payload.destinationId || '');
      const dest = this.state.instances.items.find((i) => i.id === destinationId);
      if (!dest) throw new Error('La instancia destino no existe.');
      const steps = [0, 1, 2, 3, 4];
      for (const index of steps) {
        onStep?.({ index, steps: null, done: false });
        await delay(220);
      }
      const label = dest.worldName || dest.name;
      if (payload.maintenanceMessage1 !== undefined && payload.maintenanceMessage1 !== null) {
        this.state.maintenance.message1 = String(payload.maintenanceMessage1).trim() || '§c§lMANTENIMIENTO';
      }
      if (payload.maintenanceMessage2 !== undefined && payload.maintenanceMessage2 !== null) {
        this.state.maintenance.message2 = String(payload.maintenanceMessage2).trim();
      }
      if (payload.maintenanceRemoveIcon) this.state.maintenance.iconBase64 = null;
      else if (payload.maintenanceIconBase64) this.state.maintenance.iconBase64 = String(payload.maintenanceIconBase64);
      const text = String(payload.bossbarText || `El servidor principal se apaga. Te llevamos a «${label}»…`).trim();
      const color = String(payload.bossbarColor || 'yellow').toLowerCase();
      const host = String(payload.destinationHost || this._mockTransferTarget(dest.port)?.host || '192.168.1.100');
      const port = Number(payload.destinationPort || this._mockTransferTarget(dest.port)?.port || dest.port);
      dest.running = true;
      dest.state = 'running';
      dest.memUsageGb = 1.4;
      this._log('info', `Instancia destino «${label}» iniciada y lista para recibir jugadores.`);
      this._log('rcon', `bossbar add bloque:aviso ${JSON.stringify({ text })}`);
      this._log('rcon', `bossbar set bloque:aviso color ${color}`);
      this._log('rcon', `transfer ${host} ${port} @a`);
      this._log('ok', `Jugadores transferidos a «${label}» (${host}:${port}).`);
      this._log('rcon', 'stop');
      this._log('ok', 'Modo mantenimiento activo en el puerto 25565: mensaje editable y redirección al mundo de espera.');
      this._softPlayersBackup = clone(this.state.players);
      this.state.players = [];
      this.state.server.state = 'offline';
      this.state.server.uptimeSeconds = 0;
      this.state.server.cpu = 0;
      this.state.server.ramUsed = 0;
      this.state.server.tps = null;
      const primaryTarget = this._mockTransferTarget(25565) || { host: '192.168.1.100', port: 25565, source: 'lan', tunnel: null };
      this.state.soft = {
        ...this.state.soft,
        active: true,
        destinationId: dest.id,
        destinationName: label,
        destinationPort: dest.port,
        destinationHost: host,
        destinationTransferPort: port,
        destinationSource: payload.destinationHost ? 'manual' : (this._mockTransferTarget(dest.port) ? 'playit' : 'lan'),
        primaryTarget,
        bossbarText: text,
        bossbarColor: color,
        startedAt: new Date().toISOString(),
      };
      this._log('ok', `Apagado suave completado: servidor principal apagado y jugadores en «${label}».`);
      this._emit();
      onStep?.({ index: steps.length, steps: null, done: true });
      return true;
    }

    async startSoftReturn(payload = {}, onStep) {
      if (!this.state.soft || !this.state.soft.active) throw new Error('No hay ningún apagado suave activo.');
      const steps = [0, 1, 2];
      for (const index of steps) {
        onStep?.({ index, steps: null, done: false });
        await delay(240);
      }
      const dest = this.state.instances.items.find((i) => i.id === this.state.soft.destinationId);
      const label = this.state.soft.destinationName || (dest && dest.name) || 'el mundo alternativo';
      const text = String(payload.bossbarText || `El mundo original está listo. Te devolvemos desde «${label}»…`).trim();
      const color = String(payload.bossbarColor || 'yellow').toLowerCase();
      const target = this.state.soft.primaryTarget || { host: '192.168.1.100', port: 25565 };
      this._log('ok', 'Servidor principal de nuevo en línea.');
      if (dest && dest.running) {
        this._log('rcon', `bossbar add bloque:aviso ${JSON.stringify({ text })}`);
        this._log('rcon', `bossbar set bloque:aviso color ${color}`);
        this._log('rcon', `transfer ${target.host} ${target.port} @a`);
        this._log('ok', `Jugadores devueltos al mundo original (${target.host}:${target.port}).`);
      }
      this.state.server.state = 'online';
      this.state.server.uptimeSeconds = 3;
      this.state.server.tps = 20.0;
      this.state.server.cpu = 12;
      this.state.server.ramUsed = 2.8;
      this.state.players = this._softPlayersBackup || [];
      this.state.soft = {
        ...this.state.soft,
        active: false,
        destinationId: null,
        destinationName: null,
        destinationHost: null,
        destinationTransferPort: null,
        primaryTarget: null,
        bossbarText: null,
        bossbarColor: null,
        lastReturnAt: new Date().toISOString(),
        lastDestinationId: dest ? dest.id : this.state.soft.destinationId,
        lastDestinationName: label,
      };
      this._log('ok', 'Todos los jugadores han vuelto al mundo original. El servidor principal está en línea.');
      this._emit();
      onStep?.({ index: steps.length, steps: null, done: true });
      return true;
    }

    async sendBossbar(message, color = 'yellow') {
      const text = String(message ?? '').trim();
      if (!text) throw new Error('Escribe un mensaje para la barra de jefe.');
      if (text.length > 160) throw new Error('El mensaje de la barra de jefe no puede superar los 160 caracteres.');
      await delay(200);
      this._log('rcon', `bossbar add bloque:aviso ${JSON.stringify({ text })}`);
      this._log('rcon', `bossbar set bloque:aviso color ${String(color || 'yellow').toLowerCase()}`);
      this._log('chat', `Barra de jefe: ${text}`);
      this._log('ok', 'Anuncio en barra de jefe enviado.');
      this._emit();
      return {};
    }

    /* ----------------------------------------------------------------------
       Métricas "en vivo" (app.js las actualiza cada 2 s sin re-renderizar todo)
       ---------------------------------------------------------------------- */

    tickMetrics() {
      const s = this.state;
      if (s.server.state !== 'online') return this.getState();

      s.server.uptimeSeconds += 2;
      s.server.tps = Math.min(20, Math.max(19.7, s.server.tps + (Math.random() - 0.45) * 0.12));
      s.server.cpu = Math.round(Math.min(24, Math.max(8, s.server.cpu + (Math.random() - 0.5) * 3)));
      s.server.ramUsed = Math.min(s.server.memory - 0.5, Math.max(2.4, s.server.ramUsed + (Math.random() - 0.5) * 0.06));

      for (const player of s.players) {
        player.ping = Math.round(Math.min(60, Math.max(12, player.ping + (Math.random() - 0.5) * 4)));
        player.sessionSeconds += 2;
      }
      if (s.playit && s.playit.agentRunning) s.playit.uptimeSeconds += 2;
      if (s.instances && Array.isArray(s.instances.items)) {
        for (const item of s.instances.items) {
          if (item.running) {
            const current = Number(item.memUsageGb) || 1.5;
            const limit = Math.max(1.5, Number(item.containerLimitGb || 3) * 0.8);
            item.memUsageGb = Math.round(Math.min(limit, Math.max(1.1, current + (Math.random() - 0.5) * 0.08)) * 10) / 10;
          }
        }
      }
      return this.getState();
    }

    /* ----------------------------------------------------------------------
       Consola con allowlist
       ---------------------------------------------------------------------- */

    async runCommand(raw) {
      const cmd = String(raw ?? '').trim().replace(/\s+/g, ' ');
      if (!cmd) {
        this._log('error', 'Escribe un comando.');
        this._emit();
        return { ok: false, error: 'Escribe un comando.' };
      }

      this._log('input', `> ${cmd}`);

      const finish = (output) => {
        if (output) this._log('out', output);
        this._emit();
        return { ok: true, output };
      };

      try {
        this._assertOnline();
        const parts = cmd.split(' ');
        const head = parts[0].toLowerCase();
        const rest = parts.slice(1);
        const arg = rest.join(' ');

        if (head === 'list' && rest.length === 0) {
          await delay(150);
          const names = this.state.players.map((p) => p.name).join(', ');
          return finish(`There are ${this.state.players.length} of a max of ${MAX_PLAYERS} players online: ${names}`);
        }

        if (head === 'tps' && rest.length === 0) {
          await delay(150);
          const tps = this.state.server.tps.toFixed(1);
          return finish(`TPS from last 1m, 5m, 15m: ${tps}, ${tps}, ${tps}`);
        }

        if (head === 'save-all' && rest.length === 0) {
          await delay(520);
          this._log('rcon', 'save-all');
          this._log('ok', 'Mundo guardado correctamente.');
          return finish('Saved the game');
        }

        if (head === 'time' && rest.length === 2 && rest[0].toLowerCase() === 'set') {
          const preset = rest[1].toLowerCase();
          if (!TIME_PRESETS.includes(preset)) {
            throw new Error('Uso: time set day|noon|night|midnight');
          }
          if (this.state.world.time === preset) return finish(`La hora ya es ${preset}.`);
          await delay(230);
          this.state.world.time = preset;
          this._log('rcon', `time set ${preset}`);
          this._log('info', `Hora del mundo cambiada a ${preset}.`);
          return finish(`Set the time to ${preset}`);
        }

        if (head === 'difficulty' && rest.length === 1) {
          const level = rest[0].toLowerCase();
          if (!DIFFICULTIES.includes(level)) {
            throw new Error('Uso: difficulty peaceful|easy|normal|hard');
          }
          if (this.state.world.difficulty === level) return finish(`La dificultad ya es ${level}.`);
          await delay(230);
          this.state.world.difficulty = level;
          this._log('rcon', `difficulty ${level}`);
          this._log('info', `Dificultad cambiada a ${level}.`);
          return finish(`The difficulty has been set to ${level}`);
        }

        if (head === 'weather' && rest.length === 1) {
          const kind = rest[0].toLowerCase();
          if (!WEATHERS.includes(kind)) {
            throw new Error('Uso: weather clear|rain|thunder');
          }
          if (this.state.world.weather === kind) return finish(`El clima ya es ${kind}.`);
          await delay(230);
          this.state.world.weather = kind;
          this._log('rcon', `weather ${kind}`);
          this._log('info', `Clima cambiado a ${kind}.`);
          return finish(`Set the weather to ${kind}`);
        }

        if (head === 'say') {
          if (!arg) throw new Error('Uso: say <mensaje>');
          await this.announce(arg);
          return { ok: true };
        }

        if (head === 'op') {
          if (rest.length !== 1) throw new Error('Uso: op <jugador>');
          const name = await this.opPlayer(rest[0]);
          return { ok: true, output: `${name} ahora es OP.` };
        }

        if (head === 'deop') {
          if (rest.length !== 1) throw new Error('Uso: deop <jugador>');
          const name = await this.deopPlayer(rest[0]);
          return { ok: true, output: `${name} ya no es OP.` };
        }

        if (head === 'whitelist') {
          const sub = (rest[0] || '').toLowerCase();
          if (sub === 'on' && rest.length === 1) {
            if (this.state.whitelist.enabled) return finish('La lista blanca ya está activada.');
            await this.setWhitelistEnabled(true);
            return { ok: true };
          }
          if (sub === 'off' && rest.length === 1) {
            if (!this.state.whitelist.enabled) return finish('La lista blanca ya está desactivada.');
            await this.setWhitelistEnabled(false);
            return { ok: true };
          }
          if (sub === 'add' && rest.length === 2) {
            const name = await this.addWhitelist(rest[1]);
            return { ok: true, output: `${name} añadido a la lista blanca.` };
          }
          if (sub === 'remove' && rest.length === 2) {
            const name = await this.removeWhitelist(rest[1]);
            return { ok: true, output: `${name} eliminado de la lista blanca.` };
          }
          throw new Error('Uso: whitelist on|off|add <jugador>|remove <jugador>');
        }

        throw new Error(
          'Comando no permitido desde el panel. Prueba con: list, tps, save-all, time set …, difficulty …, weather …, say …, op …, deop … o whitelist …'
        );
      } catch (err) {
        const message = err && err.message ? err.message : 'No se pudo ejecutar el comando.';
        this._log('error', message);
        this._emit();
        return { ok: false, error: message };
      }
    }
    /* ------------------------- funciones extra (demo) ---------------------- */
    async backupNow(label = 'manual') {
      await delay(250);
      const e = this.state.extras;
      const name = `backup-20261222-000000-${label}.zip`;
      const item = { name, label, sizeBytes: 185 * 1024 * 1024, createdAt: new Date().toISOString(), createdTs: Date.now() / 1000 };
      e.backups.items.unshift(item);
      e.backups.count = e.backups.items.length;
      e.backups.totalBytes = e.backups.items.reduce((a, b) => a + b.sizeBytes, 0);
      e.summary.backupsCount = e.backups.count;
      e.summary.lastBackup = name;
      e.backups.op = { active: false, done: true, step: 'Completado', error: null, name, label, finishedAt: new Date().toISOString() };
      this._log('ok', `Backup «${name}» creado (demo).`);
      this._emit();
      return { result: { name } };
    }

    async deleteBackup(name) {
      const e = this.state.extras;
      e.backups.items = e.backups.items.filter((b) => b.name !== name);
      e.backups.count = e.backups.items.length;
      e.backups.totalBytes = e.backups.items.reduce((a, b) => a + b.sizeBytes, 0);
      this._emit();
      return { result: { deleted: name } };
    }

    async restoreBackup(name) {
      const e = this.state.extras;
      e.backups.restoreOp = { active: false, done: true, step: 'Completado', error: null, name, finishedAt: new Date().toISOString() };
      this._log('ok', `Backup «${name}» restaurado (demo).`);
      this._emit();
      return { result: { started: true, name } };
    }

    async addScheduledTask(payload) {
      const task = {
        id: `demo${Date.now().toString(36)}`,
        type: payload.type,
        enabled: payload.enabled !== false,
        time: payload.time || '',
        intervalMinutes: Number(payload.intervalMinutes || 0),
        message: payload.message || '',
        minutes: Number(payload.minutes || 0),
        instanceId: payload.instanceId || '',
        destinationId: payload.destinationId || '',
        delaySeconds: Number(payload.delaySeconds || 5),
        times: Array.isArray(payload.times) ? payload.times : [],
        bossbarText: payload.bossbarText || '',
        bossbarColor: payload.bossbarColor || 'yellow',
        lastRun: null,
        lastRunSlot: null,
      };
      this.state.extras.scheduler.tasks.push(task);
      this._emit();
      return { result: { task } };
    }

    async updateScheduledTask(id, payload) {
      const task = this.state.extras.scheduler.tasks.find((t) => t.id === id);
      if (task) Object.assign(task, payload, { id });
      this._emit();
      return { result: { task } };
    }

    async deleteScheduledTask(id) {
      this.state.extras.scheduler.tasks = this.state.extras.scheduler.tasks.filter((t) => t.id !== id);
      this._emit();
      return { result: { deleted: id } };
    }

    async runScheduledTask(id) {
      const task = this.state.extras.scheduler.tasks.find((t) => t.id === id);
      if (task) task.lastRun = new Date().toISOString();
      this._log('info', `Tarea programada ejecutada (demo): ${task ? task.type : id}.`);
      this._emit();
      return { result: { ran: id } };
    }

    async moderatePlayer(payload) {
      const { action, name, reason = '', duration = '', message = '' } = payload || {};
      if (!name) throw new Error('Escribe un nombre de jugador.');
      if (action === 'ban' || action === 'tempban') {
        const banned = this.state.extras.moderation.banned;
        if (!banned.some((b) => b.name.toLowerCase() === name.toLowerCase())) {
          banned.push({ name, reason: reason || 'Baneado por el administrador', created: new Date().toISOString(), expires: action === 'tempban' ? new Date(Date.now() + 86400000).toISOString() : 'forever', source: 'panel' });
        }
      } else if (action === 'pardon') {
        this.state.extras.moderation.banned = this.state.extras.moderation.banned.filter((b) => b.name.toLowerCase() !== name.toLowerCase());
      }
      if (action === 'kick') {
        this.state.players = this.state.players.filter((p) => p.name.toLowerCase() !== name.toLowerCase());
      }
      this._log('info', `Jugador ${name}: ${action} (demo)${message ? ': ' + message : ''}.`);
      this._emit();
      return { result: { output: 'ok (demo)', action, name } };
    }

    async uploadAddon(payload) {
      const kind = payload.kind === 'mods' ? 'mods' : 'plugins';
      const entry = { name: payload.filename, file: payload.filename, kind, enabled: true, sizeBytes: Math.round((payload.dataBase64 || '').length * 0.75), modifiedAt: new Date().toISOString() };
      this.state.extras.addons[kind].push(entry);
      this._emit();
      return { result: { filename: payload.filename, kind } };
    }

    async toggleAddon(kind, name) {
      const list = this.state.extras.addons[kind] || [];
      const item = list.find((x) => x.name === name || x.file === name);
      if (item) {
        item.enabled = !item.enabled;
        item.file = item.enabled ? item.name : `${item.name}.disabled`;
      }
      this._emit();
      return { result: { file: item ? item.file : name } };
    }

    async deleteAddon(kind, name) {
      this.state.extras.addons[kind] = (this.state.extras.addons[kind] || []).filter((x) => x.name !== name && x.file !== name);
      this._emit();
      return { result: { deleted: name } };
    }

    async checkAddonUpdates() {
      await delay(300);
      this.state.extras.addons.checkedAt = new Date().toISOString();
      this.state.extras.addons.updates = {};
      this._emit();
      return { result: { updates: {}, error: null } };
    }

    async refreshAddonHealth() {
      this._emit();
      return { result: { health: this.state.extras.addons.health || { errors: [], missingDependencies: [] } } };
    }

    async updateAddon(kind, name) {
      this._emit();
      return { result: { installed: name, version: 'demo' } };
    }

    async checkServerUpdate() {
      await delay(300);
      this.state.extras.serverUpdate = { ...this.state.extras.serverUpdate, checkedAt: new Date().toISOString(), available: false, error: null };
      this._emit();
      return { result: this.state.extras.serverUpdate };
    }

    async applyServerUpdate() {
      this.state.extras.serverUpdate.op = { active: false, done: true, step: 'Completado', error: null };
      this._emit();
      return { result: { started: true } };
    }

    async saveProfile(name) {
      const id = String(name || 'perfil').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '') || 'perfil';
      const item = { id, name, sizeBytes: 12 * 1024 * 1024, createdAt: new Date().toISOString(), files: ['plugins/', 'config/', 'server.properties'] };
      this.state.extras.profiles.unshift(item);
      this._emit();
      return { result: item };
    }

    async deleteProfile(id) {
      this.state.extras.profiles = this.state.extras.profiles.filter((p) => p.id !== id);
      this._emit();
      return { result: { deleted: id } };
    }

    async applyProfile(id, target) {
      this.state.extras.profileOp = { active: false, done: true, step: 'Completado', error: null, profileId: id, target, finishedAt: new Date().toISOString() };
      this._log('ok', `Perfil ${id} aplicado a ${target} (demo).`);
      this._emit();
      return { result: { started: true } };
    }

    async refreshMap() {
      this.state.extras.map.updatedAt = new Date().toISOString();
      this._emit();
      return { result: this.state.extras.map };
    }

    async runTool(tool, payload = {}) {
      await delay(250);
      const output = tool === 'pregen_start' ? `Chunky iniciado con radio ${payload.radius || 1000} (demo).`
        : tool === 'cleanup_items' ? 'Objetos del suelo eliminados (demo).'
        : tool.startsWith('lag_') ? 'Spark: informe de salud OK (demo).' : 'Comando ejecutado (demo).';
      this.state.extras.tools.lastOutput = { tool, output, at: new Date().toISOString() };
      this._log('info', output);
      this._emit();
      return { result: { tool, output } };
    }

    async readConfigFile(name) {
      const content = (this._configDemo && this._configDemo[name]) || '';
      return { result: { name, content, sizeBytes: content.length } };
    }

    async writeConfigFile(name, content) {
      this._configDemo = this._configDemo || {};
      this._configDemo[name] = content;
      const f = this.state.extras.configFiles.find((x) => x.name === name);
      if (f) { f.sizeBytes = content.length; f.modifiedAt = new Date().toISOString(); }
      this._emit();
      return { result: { name, sizeBytes: content.length } };
    }

    async updateIntegrations(payload) {
      const cur = this.state.extras.integrations;
      Object.assign(cur, payload || {});
      if (payload && payload.regenerateChatToken) cur.chatBridgeToken = 'demo-' + Math.random().toString(36).slice(2, 12);
      this.state.extras.map.mapUrl = cur.mapUrl || '';
      this._emit();
      return { result: cur };
    }

    async dismissAlert(id) {
      this.state.extras.alerts = this.state.extras.alerts.filter((a) => a.id !== id);
      this._emit();
      return { result: { dismissed: id } };
    }

    async startServer() {
      if (this.state.server.state !== 'online') {
        this.state.server.state = 'online';
        this.state.server.uptimeSeconds = 1;
        this.state.players = [
          { name: 'crispetas', ping: 18, sessionSeconds: 0 },
          { name: 'AlexCraft', ping: 34, sessionSeconds: 0 },
        ];
        this._log('ok', 'Servidor iniciado desde el panel (demo).');
        this._emit();
      }
      return { result: { started: true } };
    }

    async stopServer(reason = '') {
      this.state.server.state = 'offline';
      this.state.server.uptimeSeconds = 0;
      this.state.players = [];
      this._log('info', `Servidor detenido (demo)${reason ? ': ' + reason : ''}.`);
      this._emit();
      return { result: { stopped: true } };
    }

    async enableVacation(message = '') {
      const cfg = this.state.extras.integrations;
      cfg.vacationMode = true;
      cfg.vacationSince = new Date().toISOString();
      if (message) cfg.vacationMessage = message;
      this.state.server.state = 'offline';
      this.state.server.uptimeSeconds = 0;
      this.state.players = [];
      this._log('warn', `Modo vacaciones activado (demo): ${cfg.vacationMessage}`);
      this._emit();
      return { result: { vacationMode: true, message: cfg.vacationMessage, stopped: true } };
    }

    async disableVacation(start = false) {
      const cfg = this.state.extras.integrations;
      cfg.vacationMode = false;
      cfg.vacationSince = null;
      if (start) {
        this.state.server.state = 'online';
        this.state.server.uptimeSeconds = 1;
        this.state.players = [{ name: 'crispetas', ping: 18, sessionSeconds: 0 }];
      }
      this._log('info', 'Modo vacaciones desactivado (demo).');
      this._emit();
      return { result: { vacationMode: false, started: Boolean(start) } };
    }

    async resetPlaytime() {
      this.state.extras.playtime.items = [];
      this.state.extras.playtime.events = [];
      this._emit();
      return { result: { ok: true } };
    }

    async totpSetup() { return { ok: true, result: { secret: 'JBSWY3DPEHPK3PXP', uri: 'otpauth://totp/Bloque%20Central:admin?secret=JBSWY3DPEHPK3PXP&issuer=Bloque%20Central' } }; }
    async totpEnable() { this._emit(); return { ok: true }; }
    async totpDisable() { this._emit(); return { ok: true }; }
  }

  window.MockMinecraftApi = MockMinecraftApi;
})();
