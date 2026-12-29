#!/usr/bin/env python3
"""Bloque Central - puente local entre el panel HTML y mc-server.

Se ejecuta como add-on local de Home Assistant (ingress en el puerto 8099).
No usa dependencias externas: solo la librería estándar de Python.

- Habla con Docker por el socket Unix (/var/run/docker.sock).
- Ejecuta RCON dentro del contenedor mc-server con `rcon-cli` (itzg/minecraft-server).
- Lee ops.json, whitelist.json y server.properties con `cat` vía Docker exec.
- Sirve el panel estático y una API JSON que consume `http-api.js`.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import http.client
import io
import ipaddress
import json
import math
import mimetypes
import os
import re
import secrets
import shutil
import signal
import socket
import struct
import sys
import threading
import time
import unicodedata
import urllib.error
import uuid
import zipfile
import urllib.request
from collections import deque
from datetime import datetime, timezone
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, unquote, urlencode, urlparse

try:
    from features import ExtrasManager, build_tellraw_command
except Exception as _features_import_error:  # pragma: no cover - defensivo
    ExtrasManager = None
    build_tellraw_command = None
    print(f"[bloque-central] Aviso: no se pudo cargar features.py: {_features_import_error}", flush=True)

APP_VERSION = "0.28.0"
DEFAULT_OPTIONS = {
    "container_name": "mc-server",
    "server_address": "homeassistant.local:25565",
    "max_log_lines": 220,
    "data_dir": "/share/servidor",
    "playit_container": "playit-agent",
    "playit_api_key": "",
    "watchdog_enabled": True,
    "ha_reserve_gb": 2.0,
    "watchdog_critical_gb": 1.0,
    "panel_auth_enabled": True,
    "panel_username": "admin",
    "panel_password": "",
    "public_status_enabled": True,
}
# Puerto del host donde se publica el panel (mapeado en config.yaml) para que
# playit-agent (que corre en la red del host) pueda apuntar un túnel HTTPS aquí.
PANEL_PUBLIC_PORT = int(os.environ.get("BLOQUE_PANEL_PUBLIC_PORT") or 18099)
# --- Inicio de sesión del panel ---
AUTH_STATE_FILENAME = "auth.json"
AUTH_SESSION_COOKIE = "bc_session"
AUTH_SESSION_TTL = 12 * 3600
AUTH_MAX_SESSIONS = 20
AUTH_MAX_FAILURES = 6
AUTH_FAILURE_WINDOW = 300.0
AUTH_LOCK_SECONDS = 300.0
AUTH_PBKDF2_ITERATIONS = 210000
AUTH_GENERATED_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"
AUTH_USERS_FILENAME = "users.json"
SERVER_SETTINGS_FILENAME = "server-settings.json"
PUBLIC_MEDIA_SUBDIR = "public-media"
PUBLIC_ANNOUNCEMENT_MAX_BODY_BYTES = 12 * 1024 * 1024
AUTH_PASSWORD_MIN_LENGTH = 8
AUTH_PASSWORD_MAX_LENGTH = 256
AUTH_MAX_LOCAL_USERS = 50
AUTH_USERNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,31}$")
AUTH_RESERVED_USERNAMES = frozenset({"sistema", "panel", "local"})
# --- Roles y permisos del panel ---
# admin: control total · moderator: operación diaria · viewer: solo lectura.
AUTH_ROLES = ("admin", "moderator", "viewer")
AUTH_ROLE_LABELS = {
    "admin": "Administrador",
    "moderator": "Moderador",
    "viewer": "Solo lectura",
}
AUTH_ROLE_DESCRIPTIONS = {
    "admin": "Control total: servidor, jugadores, contenido, sistema, integraciones y usuarios.",
    "moderator": "Control del servidor, jugadores, mundos, instancias, backups, tareas, plugins/mods y herramientas. Sin integraciones, archivos de configuración, actualizaciones del servidor ni usuarios.",
    "viewer": "Solo lectura: puede ver el panel, la consola y las métricas, pero no ejecutar acciones.",
}
AUTH_ROLE_PERMISSIONS = {
    "admin": frozenset({
        "server.control", "players.manage", "content.manage",
        "system.manage", "users.manage", "audit.view",
    }),
    "moderator": frozenset({
        "server.control", "players.manage", "content.manage", "audit.view",
    }),
    "viewer": frozenset(),
}
AUTH_INTEGRATION_SECRET_KEYS = (
    "webhookUrl", "telegramBotToken", "telegramChatId", "discordBotToken",
    "discordChannelId", "curseforgeApiKey", "chatBridgeToken",
)
# Acciones de /api/action y su permiso.
ACTION_PERMISSIONS = {
    "set_time": "server.control",
    "set_difficulty": "server.control",
    "set_weather": "server.control",
    "save_world": "server.control",
    "op": "players.manage",
    "deop": "players.manage",
    "set_whitelist": "players.manage",
    "whitelist_add": "players.manage",
    "whitelist_remove": "players.manage",
    "announce": "players.manage",
    "bossbar_announce": "players.manage",
    "announce_bossbar": "players.manage",
    "run_command": "players.manage",
}
# Acciones de /api/extras/<acción> y su permiso.
EXTRAS_ACTION_PERMISSIONS = {
    "playtime_reset": "content.manage",
    "backup_start": "content.manage",
    "backup_delete": "content.manage",
    "backup_restore": "system.manage",
    "scheduler_add": "content.manage",
    "scheduler_update": "content.manage",
    "scheduler_delete": "content.manage",
    "scheduler_run": "content.manage",
    "player_moderate": "players.manage",
    "addon_upload": "system.manage",
    "addon_toggle": "system.manage",
    "addon_delete": "system.manage",
    "addon_check_updates": "content.manage",
    "addon_health": "content.manage",
    "addon_update": "system.manage",
    "server_check_update": "content.manage",
    "server_apply_update": "system.manage",
    "profile_save": "system.manage",
    "profile_delete": "system.manage",
    "profile_apply": "system.manage",
    "map_refresh": "content.manage",
    "tool_run": "content.manage",
    "config_read": "system.manage",
    "config_write": "system.manage",
    "integrations_update": "system.manage",
    "alert_dismiss": "server.control",
    "server_start": "server.control",
    "server_stop": "server.control",
    "vacation_enable": "server.control",
    "vacation_disable": "server.control",
    "public_announcement_add": "content.manage",
    "public_announcement_delete": "content.manage",
    "public_announcement_pin": "content.manage",
    "public_announcement_webhook": "content.manage",
}
# Rutas POST fijas y su permiso ("view" = cualquier sesión válida).
POST_ROUTE_PERMISSIONS = {
    "/api/restart": "server.control",
    "/api/playit/restart": "server.control",
    "/api/server/profile": "server.control",
    "/api/server/address": "server.control",
    "/api/worlds/create": "server.control",
    "/api/worlds/switch": "server.control",
    "/api/worlds/delete": "server.control",
    "/api/instances/estimate": "view",
    "/api/instances/create": "server.control",
    "/api/instances/start": "server.control",
    "/api/instances/stop": "server.control",
    "/api/instances/update": "server.control",
    "/api/instances/delete": "server.control",
    "/api/instances/sync": "content.manage",
    "/api/instances/primary-memory": "server.control",
    "/api/watchdog/dismiss": "server.control",
    "/api/error/dismiss": "server.control",
    "/api/swap/create": "server.control",
    "/api/swap/activate": "server.control",
    "/api/swap/deactivate": "server.control",
    "/api/swap/delete": "server.control",
    "/api/soft/options": "view",
    "/api/soft/shutdown": "server.control",
    "/api/soft/return": "server.control",
    "/api/soft/maintenance": "server.control",
    "/api/soft/bossbar": "players.manage",
    "/api/soft/restart": "server.control",
    "/api/soft/repair-gateway": "server.control",
    "/api/datapacks/list": "view",
    "/api/datapacks/upload": "content.manage",
    "/api/datapacks/delete": "content.manage",
    "/api/resourcepack/get": "view",
    "/api/resourcepack/upload": "content.manage",
    "/api/resourcepack/apply": "content.manage",
    "/api/resourcepack/delete": "content.manage",
}
# --- Apagado suave + barra de jefe ---
SOFT_STATE_FILENAME = "soft-shutdown.json"
BOSSBAR_ID = "bloque:aviso"
BOSSBAR_COLORS = ("blue", "green", "pink", "purple", "red", "yellow", "white")
BOSSBAR_DEFAULT_COLOR = "yellow"
BOSSBAR_MAX_LENGTH = 160
SOFT_DEFAULT_DELAY = 5.0
TRANSFER_HOST_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]{0,251}[A-Za-z0-9])?$")
MAINTENANCE_CONTAINER_NAME = "bc-maintenance"
MAINTENANCE_SCRIPT_NAME = "maintenance_gateway.py"
MAINTENANCE_MEMORY_BYTES = 48 * 1024 * 1024
MAINTENANCE_DEFAULT_MESSAGE1 = "§c§lMANTENIMIENTO"
MAINTENANCE_DEFAULT_MESSAGE2 = "§7Entra y te llevamos al mundo de espera"
MAINTENANCE_DEFAULT_OFFLINE = "§cEl mundo de espera no está disponible ahora mismo.\n§7Inténtalo de nuevo en unos segundos."
SOFT_MAX_DELAY_SECONDS = 300.0
SOFT_TRANSFER_VERIFY_TIMEOUT = 12.0
TRANSFER_PREFLIGHT_ENABLED = True
TRANSFER_PREFLIGHT_TIMEOUT = 4.0
# --- Memoria swap ---
SWAP_STATE_FILENAME = "swap.json"
SWAP_SUBDIR = "swap"
SWAP_FILE_NAME = "swapfile"
SWAP_HELPER_CONTAINER = "bc-swap-helper"
SWAP_MIN_GB = 0.5
SWAP_MAX_GB = 16.0
SWAP_ALERT_USED_GB = 0.10
SWAP_ALERT_CLEAR_GB = 0.05
SWAP_MIN_FREE_MARGIN_GB = 1.0
DATAPACK_MAX_BYTES = 30 * 1024 * 1024
DATAPACK_MAX_BODY_BYTES = 42 * 1024 * 1024
DATAPACK_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,80}\.zip$", re.I)
GLOBAL_DATAPACKS_ID = "__global__"
GLOBAL_DATAPACKS_SUBDIR = "global-datapacks"
GLOBAL_DATAPACKS_MANIFEST = "global-datapacks.json"
RESOURCEPACK_STATE_FILENAME = "resourcepack.json"
RESOURCEPACK_SUBDIR = "resourcepack"
RESOURCEPACK_STORED_NAME = "pack.zip"
RESOURCEPACK_MAX_BYTES = 100 * 1024 * 1024
RESOURCEPACK_MAX_BODY_BYTES = 136 * 1024 * 1024
RESOURCEPACK_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,100}\.zip$", re.I)
RESOURCEPACK_PROMPT_MAX = 200
DATAPACK_ERROR_PATTERNS = (
    re.compile(r"(failed to load|couldn't load|could not load|error loading|failed to parse|couldn't parse|invalid).{0,80}data ?pack", re.I),
    re.compile(r"data ?pack.{0,80}(failed|error|invalid|couldn't|could not|exception)", re.I),
    re.compile(r"pack\.mcmeta", re.I),
    re.compile(r"failed to load pack", re.I),
    re.compile(r"error reading pack", re.I),
)
MOD_ERROR_PATTERNS = (
    re.compile(r"ModLoadingException", re.I),
    re.compile(r"Failed to load mod", re.I),
    re.compile(r"Mod .{0,80}(failed to load|encountered an error)", re.I),
    re.compile(r"Missing or unsupported mandatory dependencies", re.I),
    re.compile(r"Mod file .{0,80} is missing", re.I),
    re.compile(r"Unable to load mod", re.I),
    re.compile(r"FML encountered an error", re.I),
)
# --- Multiinstancia + watchdog de RAM ---
MEMINFO_PATH = os.environ.get("BLOQUE_MEMINFO_PATH", "/proc/meminfo")
INSTANCE_CONTAINER_PREFIX = "bc-secondary-"
INSTANCE_PORT_START = 25566
INSTANCE_PORT_MAX = 25650
WATCHDOG_INTERVAL = 2.0
WATCHDOG_CRITICAL_SAMPLES = 3
RAM_RISK_TITLE = "Aviso de RAM"
RAM_RISK_MESSAGE = (
    "Aviso de RAM, Este servidor **NO** tiene la suficiente ram para correr este servidor "
    "secundario, al correrlo pones tus mundos, servidor, y HA en riesgo, SOLO has esto si "
    "estas seguro que no te pasaras del limite"
)
MINECRAFT_PORT = 25565
PRIMARY_PROTECTED_NOTE = "El servidor principal siempre está protegido y nunca lo pausa el watchdog."
PLAYIT_DEFAULT_CONTAINER = "playit-agent"
PLAYIT_REFRESH_INTERVAL = 15.0
PLAYIT_API_BASE = "https://api.playit.gg"
PLAYIT_ERROR_MESSAGES = {
    "InvalidApiKey": "API key de cuenta inválida.",
    "InvalidAgentKey": "La clave del agente playit no es válida.",
    "ScopeNotAllowed": "La API key de cuenta no tiene permiso para leer túneles (ScopeNotAllowed).",
    "AuthRequired": "Falta la autenticación para la API de playit.",
    "AccountDoesNotExist": "La cuenta de playit no existe.",
    "NotAllowedWithReadOnly": "La clave del agente es de solo lectura.",
    "AgentNotSelfManaged": "El agente no es autogestionado.",
    "SelfManagedAgentCanOnlyAffectSelf": "El agente solo puede consultar sus propios datos.",
}
PLAYER_NAME_RE = re.compile(r"^[A-Za-z0-9_]{3,16}$")
TIME_PRESETS = ("day", "noon", "night", "midnight")
DIFFICULTIES = ("peaceful", "easy", "normal", "hard")
WEATHERS = ("clear", "rain", "thunder")
# Valores reales de `/time set ...` en Java Edition (tick 0 = 06:00).
TIME_CLOCKS = {"day": "07:00", "noon": "12:00", "night": "19:00", "midnight": "00:00"}
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
RCON_LOG_NOISE = ("Thread RCON Client", "RCON Listener", "RCON running on")
PAPER_PREFIX_RES = (
    re.compile(r"^\[[0-9:]+(?: (INFO|WARN|ERROR|DEBUG|TRACE))?\]\s*\[[^\]]+\]\s*:\s*"),
    re.compile(r"^\[[0-9:]+(?: (INFO|WARN|ERROR|DEBUG|TRACE))?\]\s*:\s*"),
)
# Formato típico de Forge / Vanilla:
#   [12:34:56] [Server thread/INFO] [minecraft/DedicatedServer]: mensaje
#   [12:34:56] [main/INFO] [cpw.mods.modlauncher.Launcher/MODLAUNCHER]: mensaje
FORGE_PREFIX_RES = (
    re.compile(
        r"^\[[0-9:]+\]\s*\[[^\]]+/(INFO|WARN|ERROR|DEBUG|TRACE|FATAL)\]\s*(?:\[[^\]]+\]\s*)*:\s*"
    ),
    re.compile(
        r"^\[[^\]]+/(INFO|WARN|ERROR|DEBUG|TRACE|FATAL)\]\s*(?:\[[^\]]+\]\s*)*:\s*"
    ),
)
LOG_PREFIX_RES = PAPER_PREFIX_RES + FORGE_PREFIX_RES
# Los servidores Forge con mods pueden tardar bastante en abrir RCON tras un reinicio.
RCON_READY_TIMEOUT = 300.0
# Crear un mundo nuevo con mods puede tardar aún más (generación inicial).
WORLD_CREATE_RCON_TIMEOUT = 420.0
WORLD_CREATE_MIN_FREE_GB = 1.5

# Gestión de varios mundos. El add-on monta /share (mapa "share" en config.yaml)
# y accede directamente a la carpeta de datos de mc-server (/share/servidor).
# Así puede mover carpetas de mundo aunque el contenedor esté detenido.
WORLDS_STATE_SUBDIR = "bloque-central"
WORLDS_META_FILENAME = "worlds.json"
WORLDS_STORAGE_SUBDIR = "bloque-central/worlds"
MAX_WORLDS = 24
WORLD_NAME_RE = re.compile(r"^[\w \-]{2,32}$", re.UNICODE)
WORLD_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
LEVEL_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,48}$")

# Perfil del servidor (descripción/MOTD e icono server-icon.png)
SERVER_ICON_FILENAME = "server-icon.png"
PROFILE_MOTD_MAX_LINES = 2
PROFILE_MOTD_MAX_LINE_LEN = 60
PROFILE_ICON_MAX_BYTES = 256 * 1024
_PROP_ESCAPE_RE = re.compile(r"\\(u[0-9a-fA-F]{4}|[ntr\\:= ])")


# ---------------------------------------------------------------------------
# Errores
# ---------------------------------------------------------------------------
class DockerError(Exception):
    """Fallo hablando con el daemon de Docker."""


class ActionError(Exception):
    """Error de validación o de ejecución de una acción del panel."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = int(status)


# ---------------------------------------------------------------------------
# Cliente Docker mínimo por socket Unix (stdlib)
# ---------------------------------------------------------------------------
class _UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, socket_path: str, timeout: float = 12.0):
        super().__init__("localhost", timeout=timeout)
        self._socket_path = socket_path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._socket_path)
        self.sock = sock


def demux_docker_stream(data: bytes) -> bytes:
    """Convierte el stream multiplexado de Docker (sin TTY) a texto plano."""
    if not data:
        return b""
    # Formato multiplexado: [stream(1)][0][0][0][size(4 big-endian)] + payload
    if len(data) >= 8 and data[0] in (0, 1, 2) and data[1:4] == b"\x00\x00\x00":
        out = bytearray()
        index = 0
        total = len(data)
        while index + 8 <= total:
            if data[index] not in (0, 1, 2) or data[index + 1:index + 4] != b"\x00\x00\x00":
                # Stream inesperado: devolvemos el resto tal cual.
                out.extend(data[index:])
                break
            size = int.from_bytes(data[index + 4:index + 8], "big")
            start = index + 8
            end = min(start + size, total)
            out.extend(data[start:end])
            index = end
        return bytes(out)
    return data


class DockerClient:
    def __init__(self, socket_path: str = "/var/run/docker.sock"):
        self.socket_path = socket_path

    def _raw(self, method: str, path: str, body=None, timeout: float = 12.0):
        conn = _UnixHTTPConnection(self.socket_path, timeout=timeout)
        headers = {"Host": "docker"}
        payload = None
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        try:
            conn.request(method, path, body=payload, headers=headers)
            resp = conn.getresponse()
            data = resp.read()
            status = resp.status
            content_type = resp.getheader("Content-Type") or ""
        except (OSError, http.client.HTTPException) as exc:
            raise DockerError(f"No se pudo conectar con Docker: {exc}") from exc
        finally:
            try:
                conn.close()
            except Exception:
                pass
        if status >= 400:
            message = ""
            try:
                obj = json.loads(data.decode("utf-8", "replace"))
                if isinstance(obj, dict):
                    message = str(obj.get("message") or obj.get("error") or "")
            except Exception:
                message = data.decode("utf-8", "replace").strip()
            raise DockerError(message or f"Docker respondió HTTP {status}")
        return data, content_type

    def _json(self, method: str, path: str, body=None, timeout: float = 12.0):
        data, _ = self._raw(method, path, body=body, timeout=timeout)
        if not data:
            return {}
        try:
            return json.loads(data.decode("utf-8", "replace"))
        except Exception as exc:
            raise DockerError(f"Respuesta JSON inválida de Docker: {exc}") from exc

    def inspect(self, name: str) -> dict:
        return self._json("GET", f"/containers/{quote(name, safe='')}/json", timeout=8.0)

    def exec_run(self, name: str, cmd: list[str], timeout: float = 10.0) -> str:
        container = quote(name, safe="")
        created = self._json(
            "POST",
            f"/containers/{container}/exec",
            body={"AttachStdout": True, "AttachStderr": True, "Tty": False, "Cmd": cmd},
            timeout=8.0,
        )
        exec_id = created.get("Id") or created.get("id")
        if not exec_id:
            raise DockerError("Docker no devolvió un ID de exec.")
        data, _ = self._raw(
            "POST",
            f"/exec/{exec_id}/start",
            body={"Detach": False, "Tty": False},
            timeout=timeout,
        )
        text = demux_docker_stream(data).decode("utf-8", "replace")
        text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
        # Docker exec devuelve HTTP 200 aunque el proceso salga con error;
        # consultamos el código de salida para no confundir un fallo con éxito.
        try:
            info = self._json("GET", f"/exec/{exec_id}/json", timeout=5.0)
        except DockerError:
            info = {}
        exit_code = info.get("ExitCode") if isinstance(info, dict) else None
        if exit_code not in (None, 0):
            raise DockerError(text or f"El comando terminó con código {exit_code}.")
        return text

    def logs(self, name: str, tail: int = 400) -> str:
        container = quote(name, safe="")
        query = f"stdout=1&stderr=1&timestamps=1&tail={int(tail)}"
        data, _ = self._raw("GET", f"/containers/{container}/logs?{query}", timeout=10.0)
        return demux_docker_stream(data).decode("utf-8", "replace")

    def stats(self, name: str, timeout: float = 7.0) -> dict:
        container = quote(name, safe="")
        return self._json("GET", f"/containers/{container}/stats?stream=false", timeout=timeout)

    def info(self) -> dict:
        """Información del daemon de Docker (incluye MemTotal del host y NCPU)."""
        return self._json("GET", "/info", timeout=6.0)

    def pull_image(self, image: str, timeout: float = 180.0) -> None:
        """Descarga una imagen del registro (solo si no está ya en local)."""
        name, tag = str(image), "latest"
        last_slash = name.rfind("/")
        if ":" in name[last_slash + 1:]:
            name, tag = name.rsplit(":", 1)
        query = urlencode({"fromImage": name, "tag": tag})
        self._raw("POST", f"/images/create?{query}", timeout=timeout)

    def start(self, name: str) -> None:
        self._raw("POST", f"/containers/{quote(name, safe='')}/start", timeout=20.0)

    def restart(self, name: str) -> None:
        self._raw("POST", f"/containers/{quote(name, safe='')}/restart?t=10", timeout=30.0)

    def update_restart_policy(self, name: str, policy_name: str) -> None:
        """Cambia la política de reinicio del contenedor (no, always, unless-stopped...)."""
        body = {"RestartPolicy": {"Name": str(policy_name or "no"), "MaximumRetryCount": 0}}
        self._json(
            "POST",
            f"/containers/{quote(name, safe='')}/update",
            body=body,
            timeout=10.0,
        )

    def create_container(self, name: str, body: dict) -> str:
        query = quote(name, safe="")
        created = self._json("POST", f"/containers/create?name={query}", body=body, timeout=20.0)
        container_id = created.get("Id") if isinstance(created, dict) else None
        if not container_id:
            raise DockerError("Docker no devolvió el ID del contenedor creado.")
        return str(container_id)

    def remove(self, name: str, force: bool = True, volumes: bool = False) -> None:
        query = f"force={1 if force else 0}&v={1 if volumes else 0}"
        self._raw("DELETE", f"/containers/{quote(name, safe='')}?{query}", timeout=20.0)

    def stop(self, name: str, timeout: int = 20) -> None:
        self._raw("POST", f"/containers/{quote(name, safe='')}/stop?t={int(timeout)}", timeout=float(timeout) + 10.0)

    def kill(self, name: str) -> None:
        self._raw("POST", f"/containers/{quote(name, safe='')}/kill", timeout=15.0)


# ---------------------------------------------------------------------------
# Utilidades de parseo
# ---------------------------------------------------------------------------
def strip_ansi(text) -> str:
    return ANSI_RE.sub("", str(text or ""))


def to_iso_ms(dt: datetime) -> str:
    dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def utc_now_iso() -> str:
    return to_iso_ms(datetime.now(timezone.utc))


def parse_docker_ts(value: str):
    """Parsea timestamps RFC3339 (con nanosegundos) a datetime UTC."""
    if not value:
        return None
    value = value.strip()
    match = re.match(
        r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:\d{2})$",
        value,
    )
    if not match:
        return None
    base, frac, tz = match.groups()
    frac = ((frac or "")[:6]).ljust(6, "0")
    tz = "+00:00" if tz == "Z" else tz
    try:
        return datetime.fromisoformat(f"{base}.{frac}{tz}").astimezone(timezone.utc)
    except ValueError:
        return None


def parse_properties(text: str) -> dict:
    props = {}
    for line in str(text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or line.startswith("!"):
            continue
        if "=" in line:
            key, value = line.split("=", 1)
            props[key.strip()] = value.strip()
    return props


def decode_properties_unicode(value: str) -> str:
    def _repl(match):
        try:
            return chr(int(match.group(1), 16))
        except ValueError:
            return match.group(0)

    return re.sub(r"\\u([0-9a-fA-F]{4})", _repl, str(value or ""))


def decode_properties_text(value: str) -> str:
    """Decodifica escapes de Java properties (\\uXXXX, \\n, \\t, \\\\, etc.)."""
    def _repl(match):
        token = match.group(1)
        if token.startswith("u"):
            try:
                return chr(int(token[1:], 16))
            except ValueError:
                return match.group(0)
        return {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", ":": ":", "=": "=", " ": " "}.get(token, token)

    return _PROP_ESCAPE_RE.sub(_repl, str(value or ""))


def encode_properties_motd(motd: str) -> str:
    """Codifica el MOTD como valor seguro de server.properties (ASCII + escapes)."""
    out = []
    for ch in str(motd or ""):
        if ch == "\n":
            out.append("\\n")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "\\":
            out.append("\\\\")
        elif 32 <= ord(ch) <= 126:
            out.append(ch)
        else:
            out.append(f"\\u{ord(ch):04x}")
    return "".join(out)


def update_server_properties_motd(text: str, motd: str) -> str:
    """Reemplaza (o añade) la línea motd= en server.properties conservando el resto."""
    encoded = encode_properties_motd(motd)
    newline = "\r\n" if "\r\n" in (text or "") else "\n"
    ends_with_newline = (text or "").endswith(("\n", "\r"))
    lines = (text or "").splitlines()
    replaced = False
    for index, line in enumerate(lines):
        stripped = line.lstrip()
        if stripped.startswith("#") or stripped.startswith("!"):
            continue
        match = re.match(r"^(\s*)motd\s*[=:]", line)
        if match:
            lines[index] = f"{match.group(1)}motd={encoded}"
            replaced = True
            break
    if not replaced:
        lines.append(f"motd={encoded}")
    result = newline.join(lines)
    if ends_with_newline or not text:
        result += newline
    return result


def clean_motd(raw) -> str:
    text = str(raw if raw is not None else "").replace("\r\n", "\n").replace("\r", "\n")
    text = "".join(ch for ch in text if ch in ("\n", "\t") or ord(ch) >= 32)
    lines = [re.sub(r"[ \t]+$", "", line.strip()) for line in text.split("\n")]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    if not lines:
        raise ActionError("Escribe una descripción para el servidor.")
    if len(lines) > PROFILE_MOTD_MAX_LINES:
        raise ActionError(f"La descripción admite como máximo {PROFILE_MOTD_MAX_LINES} líneas.")
    for line in lines:
        if len(line) > PROFILE_MOTD_MAX_LINE_LEN:
            raise ActionError(f"Cada línea puede tener como máximo {PROFILE_MOTD_MAX_LINE_LEN} caracteres.")
    return "\n".join(lines)


def decode_server_icon(raw) -> bytes:
    if raw is None:
        raise ActionError("No se recibió ninguna imagen.")
    text = str(raw).strip()
    if not text:
        raise ActionError("La imagen está vacía.")
    if text.lower().startswith("data:") and "," in text:
        text = text.split(",", 1)[1]
    text = re.sub(r"\s+", "", text)
    try:
        data = base64.b64decode(text, validate=True)
    except Exception as exc:
        raise ActionError("La imagen no es un base64 válido.") from exc
    if len(data) > PROFILE_ICON_MAX_BYTES:
        raise ActionError("La imagen del icono es demasiado grande.")
    if len(data) < 24 or not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ActionError("El icono debe ser una imagen PNG de 64×64 píxeles.")
    width = int.from_bytes(data[16:20], "big")
    height = int.from_bytes(data[20:24], "big")
    if width != 64 or height != 64:
        raise ActionError("El icono debe medir exactamente 64×64 píxeles.")
    return data


def parse_env(inspect: dict) -> dict:
    env = {}
    for item in ((inspect.get("Config") or {}).get("Env") or []):
        if isinstance(item, str) and "=" in item:
            key, value = item.split("=", 1)
            env[key] = value
    return env


def parse_memory_gb(inspect: dict):
    """RAM asignada al contenedor (env MEMORY/MAX_MEMORY o límite Docker). None si no se puede detectar."""
    env = parse_env(inspect)
    raw = env.get("MEMORY") or env.get("MAX_MEMORY") or ""
    match = re.match(r"^\s*(\d+(?:\.\d+)?)\s*([KMG])?i?B?\s*$", str(raw), re.I)
    if match:
        value = float(match.group(1))
        unit = (match.group(2) or "M").upper()
        if unit == "K":
            value /= 1024 * 1024
        elif unit == "M":
            value /= 1024
        return max(0.5, round(value, 2))
    limit = (inspect.get("HostConfig") or {}).get("Memory") or 0
    try:
        limit = float(limit)
    except (TypeError, ValueError):
        limit = 0.0
    if limit > 0:
        return max(0.5, round(limit / (1024 ** 3), 2))
    return None


def parse_player_list(text: str):
    clean = strip_ansi(text).strip()
    match = re.search(
        r"There are (\d+) of a max(?: of)? (\d+) players online:?\s*(.*)",
        clean,
        re.I | re.S,
    )
    if not match:
        return None
    count = int(match.group(1))
    max_players = int(match.group(2))
    names_raw = match.group(3).strip()
    names = [name.strip() for name in names_raw.split(",") if name.strip()] if names_raw else []
    return count, max_players, names


def parse_tps(text: str):
    clean = strip_ansi(text)
    match = re.search(r"TPS from last 1m, 5m, 15m:\s*(.*)", clean, re.I)
    if not match:
        return None
    numbers = re.findall(r"\d+(?:[.,]\d+)?", match.group(1))
    if not numbers:
        return None
    try:
        return float(numbers[0].replace(",", "."))
    except ValueError:
        return None


def parse_difficulty(text: str):
    low = strip_ansi(text).lower()
    for level in DIFFICULTIES:
        if re.search(rf"\b{level}\b", low):
            return level
    return None


def parse_ticks(text: str):
    """Formato moderno (1.21+/Paper/Forge): '... is at 6000 tick(s)'."""
    clean = strip_ansi(text)
    match = re.search(r"at\s+(-?\d+)\s+tick", clean, re.I)
    if not match:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


def parse_legacy_ticks(text: str):
    """Formato antiguo de `time query daytime`: 'The time is 6000'."""
    clean = strip_ansi(text)
    match = re.search(r"The time is\s+(-?\d+)", clean, re.I)
    if not match:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


def ticks_to_clock_and_preset(ticks: int):
    ticks_in_day = ticks % 24000
    total_minutes = (360 + ticks_in_day * 0.06) % 1440
    hours = int(total_minutes // 60)
    minutes = int(total_minutes % 60)
    clock = f"{hours:02d}:{minutes:02d}"
    hour = hours + minutes / 60.0
    if 6 <= hour < 11:
        preset = "day"
    elif 11 <= hour < 15:
        preset = "noon"
    elif 15 <= hour < 19:
        preset = "day"
    elif 19 <= hour < 24:
        preset = "night"
    else:
        preset = "midnight"
    return clock, preset


def parse_version(text: str, env_type: str = "") -> tuple[str, bool]:
    clean = strip_ansi(text)
    match = re.search(
        r"running\s+([A-Za-z][A-Za-z0-9]*)\s+version\s+([0-9][^\s(@]*)",
        clean,
        re.I,
    )
    if match:
        product = match.group(1)
        if product.lower() == "paper":
            product = "Paper"
        number = match.group(2).split("-")[0]
        return f"{product} {number}", True
    fallback = str(env_type or "").strip().title() or "Minecraft"
    return fallback, False


def clean_player_name(raw) -> str:
    name = str(raw if raw is not None else "").strip()
    if not name:
        raise ActionError("Escribe un nombre de jugador.")
    if not PLAYER_NAME_RE.match(name):
        raise ActionError(
            "Nombre inválido: usa entre 3 y 16 caracteres (letras, números o guion bajo)."
        )
    return name


def normalize_message(raw) -> str:
    message = re.sub(r"[\r\n]+", " ", str(raw if raw is not None else "")).strip()
    if not message:
        raise ActionError("Escribe un mensaje para anunciar.")
    if len(message) > 200:
        raise ActionError("El anuncio no puede superar los 200 caracteres.")
    return message


def normalize_title_text(raw) -> str:
    text = re.sub(r"[\r\n]+", " ", str(raw if raw is not None else "")).strip()
    if not text:
        raise ActionError("Escribe un título para mostrar en pantalla completa.")
    if len(text) > 90:
        raise ActionError("El título no puede superar los 90 caracteres.")
    return text


def normalize_subtitle_text(raw) -> str:
    text = re.sub(r"[\r\n]+", " ", str(raw if raw is not None else "")).strip()
    if len(text) > 120:
        raise ActionError("El subtítulo no puede superar los 120 caracteres.")
    return text


def parse_title_times(raw) -> dict:
    """Duración del anuncio a pantalla completa en segundos y ticks de Minecraft."""
    source = raw if isinstance(raw, dict) else {}

    def seconds(key, default, low, high):
        try:
            value = float(source.get(key, default))
        except (TypeError, ValueError):
            value = default
        return round(max(low, min(high, value)), 2)

    fade_in = seconds("fadeIn", 0.5, 0.0, 10.0)
    stay = seconds("stay", 4.0, 0.5, 30.0)
    fade_out = seconds("fadeOut", 0.5, 0.0, 10.0)
    return {
        "fadeIn": fade_in,
        "stay": stay,
        "fadeOut": fade_out,
        "fadeInTicks": int(round(fade_in * 20)),
        "stayTicks": max(10, int(round(stay * 20))),
        "fadeOutTicks": int(round(fade_out * 20)),
    }


# ---------------------------------------------------------------------------
# Varios mundos: validación y scripts que se ejecutan dentro del contenedor
# ---------------------------------------------------------------------------
def clean_world_name(raw) -> str:
    name = re.sub(r"\s+", " ", str(raw if raw is not None else "")).strip()
    if not name:
        raise ActionError("Escribe un nombre para el mundo.")
    if not (2 <= len(name) <= 32):
        raise ActionError("El nombre del mundo debe tener entre 2 y 32 caracteres.")
    if not WORLD_NAME_RE.match(name):
        raise ActionError(
            "Nombre inválido: usa letras, números, espacios, guion o guion bajo (2 a 32 caracteres)."
        )
    return name


def slugify_world_name(name: str) -> str:
    normalized = unicodedata.normalize("NFKD", str(name or ""))
    ascii_text = "".join(ch for ch in normalized if not unicodedata.combining(ch))
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")
    slug = slug[:28].strip("-")
    return slug or "mundo"


def _world_folders(level_name: str) -> list[str]:
    level = level_name if LEVEL_NAME_RE.match(level_name or "") else "world"
    return [level, f"{level}_nether", f"{level}_the_end"]


def _chown_path(path: str, uid: int, gid: int, recursive: bool = False) -> tuple[int, int]:
    """Ajusta el propietario de path (y su contenido si recursive) a uid:gid.

    Devuelve (cambiados, fallidos). En sistemas sin os.lchown (Windows) no hace nada.
    """
    lchown = getattr(os, "lchown", None)
    if lchown is None:
        return 0, 0
    changed = 0
    failed = 0

    def _apply(target: str) -> None:
        nonlocal changed, failed
        try:
            st = os.lstat(target)
            if int(st.st_uid) == uid and int(st.st_gid) == gid:
                return
            lchown(target, uid, gid)
            changed += 1
        except OSError:
            failed += 1

    _apply(path)
    if recursive and os.path.isdir(path) and not os.path.islink(path):
        for base, dirs, files in os.walk(path, followlinks=False):
            for name in dirs:
                _apply(os.path.join(base, name))
            for name in files:
                _apply(os.path.join(base, name))
    return changed, failed


def compute_stats(stats: dict) -> tuple[float, float]:
    """Devuelve (cpu_percent, memoria_usada_gb) a partir de /stats de Docker."""
    cpu = 0.0
    try:
        cpu_stats = stats.get("cpu_stats") or {}
        pre_cpu = stats.get("precpu_stats") or {}
        cpu_total = float(((cpu_stats.get("cpu_usage") or {}).get("total_usage")) or 0)
        pre_total = float(((pre_cpu.get("cpu_usage") or {}).get("total_usage")) or 0)
        sys_total = float(cpu_stats.get("system_cpu_usage") or 0)
        pre_sys = float(pre_cpu.get("system_cpu_usage") or 0)
        online = cpu_stats.get("online_cpus")
        if not online:
            percpu = (cpu_stats.get("cpu_usage") or {}).get("percpu_usage") or []
            online = len(percpu) if isinstance(percpu, list) and percpu else 1
        cpu_delta = cpu_total - pre_total
        sys_delta = sys_total - pre_sys
        if cpu_delta > 0 and sys_delta > 0:
            cpu = (cpu_delta / sys_delta) * float(online) * 100.0
    except (TypeError, ValueError, ZeroDivisionError, AttributeError):
        cpu = 0.0

    mem_bytes = 0.0
    try:
        mem_stats = stats.get("memory_stats") or {}
        usage = float(mem_stats.get("usage") or 0)
        details = mem_stats.get("stats") or {}
        inactive = 0.0
        for key in ("inactive_file", "total_inactive_file", "cache"):
            try:
                candidate = float(details.get(key) or 0)
            except (TypeError, ValueError):
                candidate = 0.0
            if candidate > inactive:
                inactive = candidate
        mem_bytes = max(0.0, usage - inactive)
    except (TypeError, ValueError, AttributeError):
        mem_bytes = 0.0
    return max(0.0, cpu), round(mem_bytes / (1024 ** 3), 3)


def _clean_docker_log_line(rest: str):
    """Limpia prefijos de Paper/Forge/Vanilla y clasifica una línea. Devuelve (nivel, texto) o None."""
    text = strip_ansi(rest).strip()
    if not text:
        return None
    prefix_level = ""
    changed = True
    while changed:
        changed = False
        for pattern in LOG_PREFIX_RES:
            match = pattern.match(text)
            if match:
                if match.group(1) and not prefix_level:
                    prefix_level = match.group(1).lower()
                text = text[match.end():].strip()
                changed = True
    if not text:
        return None
    if any(noise in text for noise in RCON_LOG_NOISE):
        return None

    low = text.lower()
    if re.match(r"^<[^>]+>\s", text):
        level = "chat"
    elif prefix_level in ("error", "fatal") or "error" in low or "exception" in low or "fatal" in low or "caused by:" in low:
        level = "error"
    elif prefix_level == "warn" or "warn" in low:
        level = "warn"
    elif "joined the game" in low:
        level = "join"
    elif "done (" in low and "for help" in low:
        level = "ok"
    else:
        level = "info"
    return level, text


def parse_docker_log_lines(raw: str):
    """Convierte la salida de `docker logs --timestamps` en entradas del panel."""
    entries = []
    if not raw:
        return entries
    for line in raw.replace("\r", "\n").split("\n"):
        line = line.strip()
        if not line:
            continue
        ts = None
        rest = line
        match = re.match(
            r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2}))\s?(.*)$",
            line,
        )
        if match:
            ts_raw, rest = match.group(1), match.group(2)
            dt = parse_docker_ts(ts_raw)
            if dt is not None:
                ts = to_iso_ms(dt)
        if ts is None:
            ts = utc_now_iso()
        cleaned = _clean_docker_log_line(rest)
        if not cleaned:
            continue
        level, text = cleaned
        entries.append({"ts": ts, "level": level, "text": text})
    return entries


# ---------------------------------------------------------------------------
# Opciones
# ---------------------------------------------------------------------------
def load_options() -> dict:
    options = dict(DEFAULT_OPTIONS)
    path = os.environ.get("BLOQUE_OPTIONS", "/data/options.json")
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        if isinstance(data, dict):
            for key in list(options.keys()):
                if key in data and data[key] is not None:
                    options[key] = data[key]
    except FileNotFoundError:
        pass
    except Exception as exc:
        print(f"[bloque-central] No se pudo leer {path}: {exc}", flush=True)

    env_overrides = {
        "BLOQUE_CONTAINER": "container_name",
        "BLOQUE_ADDRESS": "server_address",
        "BLOQUE_MAX_LOGS": "max_log_lines",
        "BLOQUE_DATA_DIR": "data_dir",
        "BLOQUE_PLAYIT_CONTAINER": "playit_container",
        "BLOQUE_PLAYIT_API_KEY": "playit_api_key",
        "BLOQUE_WATCHDOG_ENABLED": "watchdog_enabled",
        "BLOQUE_HA_RESERVE_GB": "ha_reserve_gb",
        "BLOQUE_WATCHDOG_CRITICAL_GB": "watchdog_critical_gb",
        "BLOQUE_PANEL_AUTH_ENABLED": "panel_auth_enabled",
        "BLOQUE_PANEL_USERNAME": "panel_username",
        "BLOQUE_PANEL_PASSWORD": "panel_password",
        "BLOQUE_PUBLIC_STATUS_ENABLED": "public_status_enabled",
    }
    for env_key, option_key in env_overrides.items():
        value = os.environ.get(env_key)
        if value:
            options[option_key] = value

    container = str(options.get("container_name") or "mc-server").strip() or "mc-server"
    address = str(options.get("server_address") or "").strip()
    try:
        max_logs = int(options.get("max_log_lines") or 220)
    except (TypeError, ValueError):
        max_logs = 220
    max_logs = max(50, min(600, max_logs))
    data_dir = str(options.get("data_dir") or "/share/servidor").strip() or "/share/servidor"
    playit_container = str(options.get("playit_container") or PLAYIT_DEFAULT_CONTAINER).strip() or PLAYIT_DEFAULT_CONTAINER
    playit_api_key = str(options.get("playit_api_key") or "").strip()

    def _as_bool(value, default=True):
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off"):
            return False
        return default

    def _as_float(value, default, low, high):
        try:
            number = float(value)
        except (TypeError, ValueError):
            return default
        return max(low, min(high, number))

    watchdog_enabled = _as_bool(options.get("watchdog_enabled"), True)
    ha_reserve_gb = _as_float(options.get("ha_reserve_gb"), 2.0, 0.0, 64.0)
    watchdog_critical_gb = _as_float(options.get("watchdog_critical_gb"), 1.0, 0.2, 64.0)
    panel_auth_enabled = _as_bool(options.get("panel_auth_enabled"), True)
    panel_username = str(options.get("panel_username") or "admin").strip()[:64] or "admin"
    panel_password = str(options.get("panel_password") or "")
    public_status_enabled = _as_bool(options.get("public_status_enabled"), True)
    return {
        "container_name": container,
        "server_address": address,
        "max_log_lines": max_logs,
        "data_dir": data_dir,
        "playit_container": playit_container,
        "playit_api_key": playit_api_key,
        "watchdog_enabled": watchdog_enabled,
        "ha_reserve_gb": ha_reserve_gb,
        "watchdog_critical_gb": watchdog_critical_gb,
        "panel_auth_enabled": panel_auth_enabled,
        "panel_username": panel_username,
        "panel_password": panel_password,
        "public_status_enabled": public_status_enabled,
    }


# ---------------------------------------------------------------------------
# Inicio de sesión del panel (independiente de las cuentas de Home Assistant)
# ---------------------------------------------------------------------------
class AuthManager:
    """Autenticación local del panel con varios usuarios y roles.

    - La cuenta principal (panel_username / panel_password) es siempre
      administradora y no se puede borrar; su contraseña se gestiona en la
      configuración del add-on (o se genera en el primer arranque).
    - Las cuentas adicionales se guardan en bloque-central/users.json con
      contraseña PBKDF2-HMAC-SHA256 y rol (admin, moderator o viewer).
    - Cada cuenta puede activar su propia verificación en dos pasos (TOTP).
    - Las sesiones viven en memoria (se cierran al reiniciar el add-on) y usan
      una cookie HttpOnly + SameSite=Strict.
    """

    def __init__(self, options: dict, data_dir: str):
        self.enabled = bool(options.get("panel_auth_enabled", True))
        username = str(options.get("panel_username") or "admin").strip()[:64]
        self.username = username or "admin"
        self._data_dir = str(data_dir or "")
        self._lock = threading.RLock()
        self._sessions: dict[str, dict] = {}
        self._failures: dict[str, dict] = {}
        self._accounts: dict[str, dict] = {}
        self._totp_pending: dict[str, str] = {}
        self.generated_password = None
        self.source = "disabled"
        if not self.enabled:
            return
        configured = options.get("panel_password")
        configured = configured if isinstance(configured, str) else str(configured or "")
        if configured:
            salt, digest, iterations = self._derive(configured)
            self.source = "config"
        else:
            salt, digest, iterations = self._load_or_generate_password()
            self.source = "generated"
        builtin = {
            "username": self.username,
            "key": self.username.casefold(),
            "role": "admin",
            "salt": salt,
            "hash": digest,
            "iterations": iterations,
            "totp_secret": None,
            "builtin": True,
            "source": self.source,
            "created_at": None,
            "updated_at": None,
        }
        self._accounts[builtin["key"]] = builtin
        self._load_totp()
        self._load_users()

    # ------------------------------- roles/permisos -------------------------
    def role_of(self, username) -> str | None:
        if not self.enabled:
            return "admin"
        account = self._find_account(username)
        return account["role"] if account else None

    def permissions_of(self, username) -> frozenset[str]:
        if not self.enabled:
            return AUTH_ROLE_PERMISSIONS["admin"]
        account = self._find_account(username)
        if not account:
            return frozenset()
        return AUTH_ROLE_PERMISSIONS.get(account["role"], frozenset())

    def has_permission(self, username, permission: str) -> bool:
        if not permission or permission == "view":
            return bool(username)
        return permission in self.permissions_of(username)

    # ------------------------------- 2FA (TOTP) ----------------------------
    def _totp_path(self) -> str:
        return os.path.join(self._data_dir, WORLDS_STATE_SUBDIR, "auth_totp.json")

    def _load_totp(self) -> None:
        try:
            with open(self._totp_path(), "r", encoding="utf-8") as handle:
                data = json.load(handle)
            if isinstance(data, dict) and data.get("enabled") and isinstance(data.get("secret"), str) and len(data["secret"]) >= 16:
                account = self._find_account(self.username)
                if account:
                    account["totp_secret"] = data["secret"]
        except Exception:
            pass

    def _save_builtin_totp(self, secret: str | None) -> None:
        path = self._totp_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        payload = {"version": 1, "enabled": bool(secret), "secret": secret or "", "updatedAt": utc_now_iso()}
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)

    def _save_totp_for(self, account: dict) -> None:
        if account.get("builtin"):
            self._save_builtin_totp(account.get("totp_secret"))
        else:
            self._save_users()

    @property
    def totp_enabled(self) -> bool:
        return self.is_totp_enabled()

    def is_totp_enabled(self, username=None) -> bool:
        account = self._find_account(username or self.username)
        return bool(account and account.get("totp_secret"))

    @staticmethod
    def _new_totp_secret() -> str:
        return base64.b32encode(os.urandom(20)).decode("ascii").rstrip("=")

    @staticmethod
    def _totp_code_for(secret: str, counter: int) -> str:
        padded = secret.upper() + "=" * ((8 - len(secret) % 8) % 8)
        key = base64.b32decode(padded)
        digest = hmac.new(key, struct.pack(">Q", int(counter)), hashlib.sha1).digest()
        offset = digest[-1] & 0x0F
        value = (struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF) % 1000000
        return f"{value:06d}"

    def _verify_totp_with(self, secret: str | None, code, now: float | None = None, window: int = 1) -> bool:
        if not secret:
            return False
        text = re.sub(r"\s+", "", str(code or ""))
        if not re.match(r"^\d{6}$", text):
            return False
        now = time.time() if now is None else float(now)
        counter = int(now // 30)
        for delta in range(-window, window + 1):
            if hmac.compare_digest(text, self._totp_code_for(secret, counter + delta)):
                return True
        return False

    def verify_totp(self, code, username=None, now: float | None = None) -> bool:
        account = self._find_account(username or self.username)
        return self._verify_totp_with(account.get("totp_secret") if account else None, code, now=now)

    def setup_totp(self, username=None) -> dict:
        account = self._find_account(username or self.username)
        if not account:
            raise ValueError("Cuenta no encontrada.")
        if account.get("totp_secret"):
            raise ValueError("La verificación en dos pasos ya está activada.")
        secret = self._new_totp_secret()
        self._totp_pending[account["key"]] = secret
        label = quote(f"Bloque Central:{account['username']}")
        uri = f"otpauth://totp/{label}?secret={secret}&issuer=Bloque%20Central&algorithm=SHA1&digits=6&period=30"
        return {"secret": secret, "uri": uri, "issuer": "Bloque Central", "account": account["username"]}

    def enable_totp(self, code, username=None) -> bool:
        account = self._find_account(username or self.username)
        if not account:
            raise ValueError("Cuenta no encontrada.")
        if account.get("totp_secret"):
            raise ValueError("La verificación en dos pasos ya está activada.")
        pending = self._totp_pending.get(account["key"])
        if not pending:
            raise ValueError("Primero genera un código QR/secreto nuevo.")
        if not self._verify_totp_with(pending, code):
            raise ValueError("Código de verificación incorrecto. Revisa la hora de tu dispositivo e inténtalo de nuevo.")
        old_secret = account.get("totp_secret")
        old_updated = account.get("updated_at")
        account["totp_secret"] = pending
        account["updated_at"] = utc_now_iso()
        try:
            self._save_totp_for(account)
        except OSError as exc:
            account["totp_secret"] = old_secret
            account["updated_at"] = old_updated
            raise ValueError(f"No se pudo guardar el 2FA: {exc}")
        self._totp_pending.pop(account["key"], None)
        return True

    def disable_totp(self, code, username=None) -> bool:
        account = self._find_account(username or self.username)
        if not account:
            raise ValueError("Cuenta no encontrada.")
        if not account.get("totp_secret"):
            return True
        if not self._verify_totp_with(account.get("totp_secret"), code):
            raise ValueError("Código 2FA incorrecto.")
        old_secret = account.get("totp_secret")
        old_updated = account.get("updated_at")
        account["totp_secret"] = None
        account["updated_at"] = utc_now_iso()
        try:
            self._save_totp_for(account)
        except OSError as exc:
            account["totp_secret"] = old_secret
            account["updated_at"] = old_updated
            raise ValueError(f"No se pudo guardar el 2FA: {exc}")
        self._totp_pending.pop(account["key"], None)
        return True

    # ------------------------------- cuentas -------------------------------
    def _state_path(self) -> str:
        return os.path.join(self._data_dir, WORLDS_STATE_SUBDIR, AUTH_STATE_FILENAME)

    def _users_path(self) -> str:
        return os.path.join(self._data_dir, WORLDS_STATE_SUBDIR, AUTH_USERS_FILENAME)

    @staticmethod
    def _derive(password: str, salt: bytes | None = None, iterations: int = AUTH_PBKDF2_ITERATIONS) -> tuple[bytes, bytes, int]:
        salt = bytes(salt) if salt is not None else os.urandom(16)
        iterations = int(iterations or AUTH_PBKDF2_ITERATIONS)
        digest = hashlib.pbkdf2_hmac("sha256", str(password).encode("utf-8"), salt, iterations)
        return salt, digest, iterations

    def _load_or_generate_password(self) -> tuple[bytes, bytes, int]:
        path = self._state_path()
        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            if isinstance(data, dict):
                salt = bytes.fromhex(str(data.get("salt") or ""))
                digest = bytes.fromhex(str(data.get("hash") or ""))
                iterations = int(data.get("iterations") or 0)
                if len(salt) >= 8 and len(digest) == 32 and 10000 <= iterations <= 5000000:
                    return salt, digest, iterations
        except FileNotFoundError:
            pass
        except Exception as exc:
            print(f"[bloque-central] Aviso: no se pudo leer {path} ({exc}); se generará una contraseña nueva.", flush=True)

        groups = ["".join(secrets.choice(AUTH_GENERATED_ALPHABET) for _ in range(4)) for _ in range(3)]
        password = "-".join(groups)
        salt, digest, iterations = self._derive(password)
        self.generated_password = password
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            payload = {
                "version": 1,
                "salt": salt.hex(),
                "hash": digest.hex(),
                "iterations": iterations,
                "generatedAt": utc_now_iso(),
            }
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, path)
        except OSError as exc:
            print(f"[bloque-central] Aviso: no se pudo guardar {path}: {exc}. La contraseña generada durará hasta reiniciar el add-on.", flush=True)
        print(
            f"[bloque-central] Inicio de sesión activado para el usuario '{self.username}'. "
            f"Contraseña inicial generada: {password} — cámbiala en la configuración del add-on (panel_password).",
            flush=True,
        )
        return salt, digest, iterations

    def _load_users(self) -> None:
        path = self._users_path()
        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except FileNotFoundError:
            return
        except Exception as exc:
            print(f"[bloque-central] Aviso: no se pudo leer {path} ({exc}); se ignoran las cuentas locales.", flush=True)
            return
        items = data.get("users") if isinstance(data, dict) else None
        if not isinstance(items, list):
            return
        loaded = 0
        for item in items:
            if not isinstance(item, dict):
                continue
            username = str(item.get("username") or "").strip()
            if not username or username.casefold() in AUTH_RESERVED_USERNAMES:
                continue
            if not AUTH_USERNAME_RE.match(username):
                continue
            key = username.casefold()
            if key in self._accounts:
                print(f"[bloque-central] Aviso: la cuenta local '{username}' coincide con otra cuenta y se ignora.", flush=True)
                continue
            try:
                salt = bytes.fromhex(str(item.get("salt") or ""))
                digest = bytes.fromhex(str(item.get("hash") or ""))
                iterations = int(item.get("iterations") or 0)
            except Exception:
                continue
            if len(salt) < 8 or len(digest) != 32 or not (10000 <= iterations <= 5000000):
                continue
            role = str(item.get("role") or "viewer").strip().lower()
            if role not in AUTH_ROLES:
                role = "viewer"
            secret = item.get("totpSecret")
            if not (isinstance(secret, str) and len(secret) >= 16):
                secret = None
            self._accounts[key] = {
                "username": username,
                "key": key,
                "role": role,
                "salt": salt,
                "hash": digest,
                "iterations": iterations,
                "totp_secret": secret,
                "builtin": False,
                "source": "local",
                "created_at": item.get("createdAt"),
                "updated_at": item.get("updatedAt"),
            }
            loaded += 1
            if loaded >= AUTH_MAX_LOCAL_USERS:
                break
        if loaded:
            print(f"[bloque-central] {loaded} cuenta(s) local(es) cargada(s) desde {path}.", flush=True)

    def _save_users(self) -> None:
        path = self._users_path()
        items = []
        for account in sorted(self._accounts.values(), key=lambda a: a["username"].casefold()):
            if account.get("builtin"):
                continue
            items.append({
                "username": account["username"],
                "role": account["role"],
                "salt": account["salt"].hex(),
                "hash": account["hash"].hex(),
                "iterations": int(account["iterations"]),
                "totpSecret": account.get("totp_secret") or None,
                "createdAt": account.get("created_at"),
                "updatedAt": account.get("updated_at"),
            })
        payload = {"version": 1, "users": items}
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)

    def _find_account(self, username) -> dict | None:
        if not isinstance(username, str) or not username.strip():
            return None
        return self._accounts.get(username.strip().casefold())

    def account_public(self, account: dict) -> dict:
        role = account.get("role") or "viewer"
        return {
            "username": account["username"],
            "role": role,
            "roleLabel": AUTH_ROLE_LABELS.get(role, role),
            "builtin": bool(account.get("builtin")),
            "totpEnabled": bool(account.get("totp_secret")),
            "passwordSource": account.get("source") or "local",
            "createdAt": account.get("created_at"),
            "updatedAt": account.get("updated_at"),
        }

    def get_user(self, username) -> dict | None:
        with self._lock:
            account = self._find_account(username)
            return self.account_public(account) if account else None

    def list_users(self) -> list[dict]:
        with self._lock:
            accounts = sorted(
                self._accounts.values(),
                key=lambda a: (0 if a.get("builtin") else 1, a["username"].casefold()),
            )
            return [self.account_public(acc) for acc in accounts]

    def authenticate(self, username, password) -> dict | None:
        if not self.enabled:
            return None
        user_text = str(username or "").strip()
        if not isinstance(password, str):
            password = ""
        account = self._find_account(user_text)
        # Deriva siempre para no filtrar por tiempo si el usuario existe o no.
        salt = account["salt"] if account else b"\0" * 16
        iterations = int(account["iterations"]) if account else AUTH_PBKDF2_ITERATIONS
        derived = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
        if not account:
            return None
        if not hmac.compare_digest(derived, account["hash"]):
            return None
        return self.account_public(account)

    def verify(self, username, password) -> bool:
        return self.authenticate(username, password) is not None

    @staticmethod
    def _validate_username(raw) -> str:
        username = str(raw or "").strip()
        if not username:
            raise ValueError("Escribe un nombre de usuario.")
        if username.casefold() in AUTH_RESERVED_USERNAMES:
            raise ValueError("Ese nombre de usuario está reservado por el sistema.")
        if not AUTH_USERNAME_RE.match(username):
            raise ValueError("Usuario inválido: de 2 a 32 caracteres, debe empezar por letra o número y solo puede usar letras, números, punto, guion o guion bajo.")
        return username

    @staticmethod
    def _validate_password(raw) -> str:
        password = raw if isinstance(raw, str) else ("" if raw is None else str(raw))
        if len(password) < AUTH_PASSWORD_MIN_LENGTH:
            raise ValueError(f"La contraseña debe tener al menos {AUTH_PASSWORD_MIN_LENGTH} caracteres.")
        if len(password) > AUTH_PASSWORD_MAX_LENGTH:
            raise ValueError("La contraseña es demasiado larga.")
        return password

    def create_user(self, username, password, role) -> dict:
        if not self.enabled:
            raise ValueError("El inicio de sesión del panel está desactivado en la configuración del add-on.")
        with self._lock:
            username = self._validate_username(username)
            key = username.casefold()
            if key in self._accounts:
                raise ValueError("Ya existe una cuenta con ese nombre de usuario.")
            local_count = sum(1 for acc in self._accounts.values() if not acc.get("builtin"))
            if local_count >= AUTH_MAX_LOCAL_USERS:
                raise ValueError(f"Se alcanzó el máximo de {AUTH_MAX_LOCAL_USERS} cuentas locales.")
            role_norm = str(role or "").strip().lower()
            if role_norm not in AUTH_ROLES:
                raise ValueError("Rol inválido. Usa admin, moderator o viewer.")
            password = self._validate_password(password)
            salt, digest, iterations = self._derive(password)
            now = utc_now_iso()
            account = {
                "username": username,
                "key": key,
                "role": role_norm,
                "salt": salt,
                "hash": digest,
                "iterations": iterations,
                "totp_secret": None,
                "builtin": False,
                "source": "local",
                "created_at": now,
                "updated_at": now,
            }
            self._accounts[key] = account
            try:
                self._save_users()
            except OSError as exc:
                self._accounts.pop(key, None)
                raise ValueError(f"No se pudo guardar la cuenta: {exc}")
            return self.account_public(account)

    def update_user(self, username, role=None, password=None, keep_token=None) -> dict:
        if not self.enabled:
            raise ValueError("El inicio de sesión del panel está desactivado en la configuración del add-on.")
        with self._lock:
            account = self._find_account(str(username or "").strip())
            if not account:
                raise ValueError("La cuenta no existe.")
            if account.get("builtin"):
                raise ValueError("La cuenta principal se gestiona en la configuración del add-on (panel_username / panel_password).")
            snapshot = dict(account)
            role_given = role is not None and str(role).strip() != ""
            password_given = password is not None and str(password) != ""
            if not role_given and not password_given:
                raise ValueError("No hay cambios que guardar.")
            if role_given:
                role_norm = str(role).strip().lower()
                if role_norm not in AUTH_ROLES:
                    raise ValueError("Rol inválido. Usa admin, moderator o viewer.")
                account["role"] = role_norm
            if password_given:
                password = self._validate_password(password)
                salt, digest, iterations = self._derive(password)
                account["salt"] = salt
                account["hash"] = digest
                account["iterations"] = iterations
            account["updated_at"] = utc_now_iso()
            try:
                self._save_users()
            except OSError as exc:
                account.clear()
                account.update(snapshot)
                raise ValueError(f"No se pudo guardar la cuenta: {exc}")
            if password_given:
                self.destroy_user_sessions(account["username"], keep_token=keep_token)
            return self.account_public(account)

    def delete_user(self, username, actor=None) -> bool:
        if not self.enabled:
            raise ValueError("El inicio de sesión del panel está desactivado en la configuración del add-on.")
        with self._lock:
            account = self._find_account(str(username or "").strip())
            if not account:
                raise ValueError("La cuenta no existe.")
            if account.get("builtin"):
                raise ValueError("La cuenta principal no se puede eliminar.")
            if actor and str(actor).strip().casefold() == account["key"]:
                raise ValueError("No puedes eliminar tu propia cuenta.")
            key = account["key"]
            self._accounts.pop(key, None)
            try:
                self._save_users()
            except OSError as exc:
                self._accounts[key] = account
                raise ValueError(f"No se pudo guardar la cuenta: {exc}")
            self._totp_pending.pop(key, None)
            self.destroy_user_sessions(account["username"])
            return True

    def change_password(self, username, current_password, new_password, keep_token=None) -> bool:
        if not self.enabled:
            raise ValueError("El inicio de sesión del panel está desactivado en la configuración del add-on.")
        with self._lock:
            account = self._find_account(str(username or "").strip())
            if not account:
                raise ValueError("La cuenta no existe.")
            if account.get("builtin"):
                raise ValueError("La contraseña de la cuenta principal se cambia en la configuración del add-on (panel_password).")
            if not isinstance(current_password, str):
                current_password = ""
            derived = hashlib.pbkdf2_hmac(
                "sha256", current_password.encode("utf-8"), account["salt"], int(account["iterations"])
            )
            if not hmac.compare_digest(derived, account["hash"]):
                raise ValueError("La contraseña actual no es correcta.")
            password = self._validate_password(new_password)
            salt, digest, iterations = self._derive(password)
            snapshot = dict(account)
            account["salt"] = salt
            account["hash"] = digest
            account["iterations"] = iterations
            account["updated_at"] = utc_now_iso()
            try:
                self._save_users()
            except OSError as exc:
                account.clear()
                account.update(snapshot)
                raise ValueError(f"No se pudo guardar la contraseña: {exc}")
            self.destroy_user_sessions(account["username"], keep_token=keep_token)
            return True

    # ------------------------------- sesiones ------------------------------
    def _cleanup_sessions(self, now: float) -> None:
        expired = [
            token for token, entry in self._sessions.items()
            if entry["expires"] <= now or not self._find_account(entry.get("user"))
        ]
        for token in expired:
            self._sessions.pop(token, None)

    def create_session(self, username=None, now: float | None = None) -> str:
        if not self.enabled:
            raise ValueError("El inicio de sesión del panel está desactivado.")
        now = time.time() if now is None else float(now)
        account = self._find_account(username or self.username)
        if not account:
            raise ValueError("Cuenta no encontrada.")
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._cleanup_sessions(now)
            while len(self._sessions) >= AUTH_MAX_SESSIONS:
                oldest = min(self._sessions, key=lambda key: self._sessions[key]["created"])
                self._sessions.pop(oldest, None)
            self._sessions[token] = {
                "user": account["username"],
                "created": now,
                "expires": now + AUTH_SESSION_TTL,
            }
        return token

    def session_user(self, token, now: float | None = None) -> str | None:
        if not self.enabled or not token:
            return None
        now = time.time() if now is None else float(now)
        with self._lock:
            entry = self._sessions.get(str(token))
            if not entry:
                return None
            if entry["expires"] <= now:
                self._sessions.pop(str(token), None)
                return None
            account = self._find_account(entry.get("user"))
            if not account:
                self._sessions.pop(str(token), None)
                return None
            return account["username"]

    def validate_session(self, token, now: float | None = None) -> bool:
        return self.session_user(token, now) is not None

    def destroy_session(self, token) -> None:
        if not token:
            return
        with self._lock:
            self._sessions.pop(str(token), None)

    def destroy_user_sessions(self, username, keep_token=None) -> None:
        key = str(username or "").strip().casefold()
        with self._lock:
            victims = [
                token for token, entry in self._sessions.items()
                if str(entry.get("user") or "").casefold() == key and token != keep_token
            ]
            for token in victims:
                self._sessions.pop(token, None)

    def _failure_key(self, ip) -> str:
        return str(ip or "local")[:80]

    def check_rate_limit(self, ip, now: float | None = None) -> tuple[bool, int]:
        now = time.time() if now is None else float(now)
        key = self._failure_key(ip)
        with self._lock:
            entry = self._failures.get(key)
            if entry and now - entry.get("first", 0) > AUTH_FAILURE_WINDOW and entry.get("locked_until", 0) <= now:
                self._failures.pop(key, None)
                entry = None
            locked_until = float(entry.get("locked_until", 0)) if entry else 0.0
            if locked_until > now:
                return False, max(1, int(math.ceil(locked_until - now)))
            return True, 0

    def record_failure(self, ip, now: float | None = None) -> None:
        now = time.time() if now is None else float(now)
        key = self._failure_key(ip)
        with self._lock:
            entry = self._failures.get(key)
            if not entry or (now - entry.get("first", 0) > AUTH_FAILURE_WINDOW and entry.get("locked_until", 0) <= now):
                entry = {"count": 0, "first": now, "locked_until": 0.0}
            entry["count"] = int(entry.get("count", 0)) + 1
            if entry["count"] >= AUTH_MAX_FAILURES:
                entry["locked_until"] = now + AUTH_LOCK_SECONDS
                entry["count"] = 0
                entry["first"] = now
            self._failures[key] = entry

    def record_success(self, ip) -> None:
        with self._lock:
            self._failures.pop(self._failure_key(ip), None)

    @staticmethod
    def cookie_header(token: str, secure: bool = False) -> str:
        parts = [
            f"{AUTH_SESSION_COOKIE}={token}",
            "Path=/",
            "HttpOnly",
            "SameSite=Strict",
            f"Max-Age={AUTH_SESSION_TTL}",
        ]
        if secure:
            parts.append("Secure")
        return "; ".join(parts)

    @staticmethod
    def clear_cookie_header(secure: bool = False) -> str:
        parts = [
            f"{AUTH_SESSION_COOKIE}=",
            "Path=/",
            "HttpOnly",
            "SameSite=Strict",
            "Max-Age=0",
        ]
        if secure:
            parts.append("Secure")
        return "; ".join(parts)


def cookie_session_token(cookie_header: str | None) -> str | None:
    if not cookie_header:
        return None
    cookie = SimpleCookie()
    try:
        cookie.load(cookie_header)
    except Exception:
        return None
    morsel = cookie.get(AUTH_SESSION_COOKIE)
    return morsel.value if morsel else None


def filter_state_for_role(state: dict, permissions) -> dict:
    """Quita del estado lo que el rol no debe ver (secretos, usuarios, auditoría).

    El estado se compone nuevo en cada petición, así que se puede sanear in situ.
    """
    perms = set(permissions or ())
    if not isinstance(state, dict):
        return state
    if "users.manage" not in perms:
        state.pop("users", None)
    if "audit.view" not in perms and isinstance(state.get("extras"), dict):
        state["extras"].pop("audit", None)
    if "system.manage" not in perms:
        state.pop("configFiles", None)
        extras = state.get("extras")
        if isinstance(extras, dict):
            integrations = extras.get("integrations")
            if isinstance(integrations, dict):
                for key in AUTH_INTEGRATION_SECRET_KEYS:
                    if key in integrations:
                        integrations[key] = ""
    return state


def normalize_server_address(raw) -> str:
    """Valida la dirección visible del servidor (host[:puerto] o IPv6 [..]:puerto).

    Devuelve la cadena recortada o "" si se envía vacía (usar la del add-on).
    Lanza ValueError con un mensaje claro si no es válida.
    """
    text = str(raw if raw is not None else "").strip()
    if not text:
        return ""
    if len(text) > 120:
        raise ValueError("La dirección es demasiado larga (máximo 120 caracteres).")
    if any(ord(ch) < 32 or ch.isspace() for ch in text):
        raise ValueError("La dirección no puede contener espacios ni caracteres de control.")
    if any(ch in text for ch in "/?#@\\"):
        raise ValueError("Escribe solo host:puerto o IP:puerto, sin http:// ni rutas.")
    host = text
    port = None
    if text.startswith("["):
        end = text.find("]")
        if end == -1:
            raise ValueError("Dirección IPv6 inválida: falta el corchete de cierre ']'.")
        host = text[1:end]
        rest = text[end + 1:]
        if rest:
            if not rest.startswith(":"):
                raise ValueError("Dirección inválida: usa [IPv6]:puerto.")
            port = rest[1:]
        try:
            ipaddress.IPv6Address(host)
        except ValueError:
            raise ValueError("Dirección IPv6 inválida.")
    elif text.count(":") == 1:
        host, port = text.rsplit(":", 1)
    elif text.count(":") > 1:
        try:
            ipaddress.IPv6Address(text)
        except ValueError:
            raise ValueError("Dirección inválida: usa host:puerto, IP:puerto o [IPv6]:puerto.")
    if port is not None:
        if not re.match(r"^\d{1,5}$", port):
            raise ValueError("El puerto debe ser un número entre 1 y 65535.")
        if not (1 <= int(port) <= 65535):
            raise ValueError("El puerto debe estar entre 1 y 65535.")
    if not host:
        raise ValueError("Escribe un host o una IP.")
    is_ipv4 = False
    try:
        ipaddress.IPv4Address(host)
        is_ipv4 = True
    except ValueError:
        is_ipv4 = False
    if not is_ipv4:
        try:
            ipaddress.IPv6Address(host)
        except ValueError:
            hostname_re = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$")
            if not hostname_re.match(host):
                raise ValueError("Host inválido: usa un dominio, una IP o localhost.")
    return text


def build_public_status(state: dict, announcements=None) -> dict:
    """Resumen seguro para la página pública (/status), sin datos sensibles.

    Solo incluye estado del servidor, métricas básicas, mundo activo, nombres
    de jugadores conectados, instancias y anuncios públicos. Nunca logs, rutas,
    tokens, configuración, auditoría ni información de administración.
    """
    state = state if isinstance(state, dict) else {}
    server = state.get("server") if isinstance(state.get("server"), dict) else {}
    world_state = state.get("world") if isinstance(state.get("world"), dict) else {}
    worlds_state = state.get("worlds") if isinstance(state.get("worlds"), dict) else {}
    instances_state = state.get("instances") if isinstance(state.get("instances"), dict) else {}
    ram_state = state.get("ram") if isinstance(state.get("ram"), dict) else {}

    raw_state = str(server.get("state") or "offline").strip().lower() or "offline"
    online = raw_state == "online"

    motd = re.sub(r"§[0-9A-FK-ORa-fk-orx]", "", str(server.get("motd") or "")).strip()[:200]
    address = str(server.get("address") or "").strip()[:120]
    version = str(server.get("version") or "").strip()[:80]

    try:
        max_players = int(server.get("maxPlayers") or 20)
    except (TypeError, ValueError):
        max_players = 20
    if max_players <= 0:
        max_players = 20

    players = []
    raw_players = state.get("players") if isinstance(state.get("players"), list) else []
    if online:
        for item in raw_players[:200]:
            name = item.get("name") if isinstance(item, dict) else item
            name = str(name or "").strip()[:32]
            if name and name not in players:
                players.append(name)

    uptime_seconds = 0
    if online:
        try:
            uptime_seconds = max(0, int(server.get("uptimeSeconds") or 0))
        except (TypeError, ValueError):
            uptime_seconds = 0

    ram_percent = None
    cpu_percent = None
    if online:
        memory = server.get("memory")
        ram_used = server.get("ramUsed")
        if isinstance(memory, (int, float)) and memory > 0 and isinstance(ram_used, (int, float)):
            ram_percent = round(max(0.0, min(100.0, float(ram_used) / float(memory) * 100.0)), 1)
        elif ram_state.get("ok") and ram_state.get("totalGb") and ram_state.get("usedGb") is not None:
            try:
                ram_percent = round(max(0.0, min(100.0, float(ram_state["usedGb"]) / float(ram_state["totalGb"]) * 100.0)), 1)
            except (TypeError, ValueError, ZeroDivisionError):
                ram_percent = None
        if server.get("cpu") is not None:
            try:
                cpu_percent = round(max(0.0, min(100.0, float(server.get("cpu")))), 1)
            except (TypeError, ValueError):
                cpu_percent = None

    world_name = str(world_state.get("name") or "").strip()
    active_id = worlds_state.get("activeId")
    for item in worlds_state.get("items") or []:
        if isinstance(item, dict) and item.get("id") == active_id:
            world_name = str(item.get("name") or world_name).strip()
            break
    if not world_name:
        world_name = str(worlds_state.get("levelName") or "world").strip() or "world"

    primary = instances_state.get("primary") if isinstance(instances_state.get("primary"), dict) else {}
    instances = [
        {
            "name": str(primary.get("name") or server.get("name") or "Servidor principal")[:64],
            "role": "principal",
            "online": bool(online),
            "world": str(primary.get("worldName") or world_name)[:64],
        }
    ]
    secondary_running = 0
    for item in instances_state.get("items") or []:
        if not isinstance(item, dict):
            continue
        running = bool(item.get("running"))
        if running:
            secondary_running += 1
        instances.append({
            "name": str(item.get("name") or item.get("worldName") or item.get("id") or "Instancia")[:64],
            "role": "secundaria",
            "online": running,
            "world": str(item.get("worldName") or "")[:64],
        })

    clean_announcements = []
    if isinstance(announcements, list):
        for item in announcements[:30]:
            if not isinstance(item, dict):
                continue
            body = str(item.get("body") or "").strip()
            if not body:
                continue
            image_path = str(item.get("imagePath") or "").strip()
            if not image_path.startswith("api/public/announcement-image/"):
                image_path = ""
            type_id = str(item.get("type") or "announcement").strip().lower()
            type_labels = {
                "announcement": "Anuncio", "info": "Información", "warning": "Advertencia",
                "critical": "Error grave", "maintenance": "Mantenimiento programado",
            }
            if type_id not in type_labels:
                type_id = "announcement"
            clean_announcements.append({
                "id": str(item.get("id") or "")[:40],
                "title": str(item.get("title") or "").strip()[:80],
                "body": body[:800],
                "type": type_id,
                "typeLabel": type_labels[type_id],
                "pinned": bool(item.get("pinned")),
                "createdAt": item.get("createdAt") or item.get("created_at"),
                "imagePath": image_path or None,
            })
        clean_announcements.sort(key=lambda item: 0 if item.get("pinned") else 1)

    raw_icon = str(server.get("iconUrl") or "").strip()
    icon_path = None
    if raw_icon:
        version_part = raw_icon.split("v=", 1)[1] if "v=" in raw_icon else ""
        version_part = re.sub(r"[^A-Za-z0-9_.-]", "", version_part)[:64]
        icon_path = "api/public/icon" + (f"?v={version_part}" if version_part else "")

    return {
        "updatedAt": utc_now_iso(),
        "server": {
            "online": online,
            "state": raw_state,
            "motd": motd,
            "address": address,
            "version": version,
            "maxPlayers": max_players,
            "iconPath": icon_path,
        },
        "metrics": {
            "uptimeSeconds": uptime_seconds,
            "ramPercent": ram_percent,
            "cpuPercent": cpu_percent,
            "playersOnline": len(players),
            "playersMax": max_players,
            "instancesOnline": (1 if online else 0) + secondary_running,
            "instancesTotal": 1 + max(0, len(instances) - 1),
        },
        "world": {
            "name": world_name[:64],
            "difficulty": str(world_state.get("difficulty") or "")[:20],
            "weather": str(world_state.get("weather") or "")[:20],
            "time": str(world_state.get("time") or "")[:20],
            "clock": str(world_state.get("clock") or "")[:10],
        },
        "players": players,
        "instances": instances[:41],
        "announcements": clean_announcements,
    }


# ---------------------------------------------------------------------------
# Apagado suave, transferencia entre instancias y barra de jefe (utilidades)
# ---------------------------------------------------------------------------
def normalize_bossbar_text(raw, default=None) -> str:
    text = re.sub(r"[\r\n]+", " ", str(raw if raw is not None else "")).strip()
    if not text:
        if default is not None:
            return default
        raise ActionError("Escribe un mensaje para la barra de jefe.")
    if len(text) > BOSSBAR_MAX_LENGTH:
        raise ActionError(f"El mensaje de la barra de jefe no puede superar los {BOSSBAR_MAX_LENGTH} caracteres.")
    return text


def normalize_bossbar_color(raw) -> str:
    color = str(raw if raw is not None else "").strip().lower()
    return color if color in BOSSBAR_COLORS else BOSSBAR_DEFAULT_COLOR


def normalize_delay_seconds(raw, default=SOFT_DEFAULT_DELAY) -> float:
    try:
        value = float(raw if raw is not None and raw != "" else default)
    except (TypeError, ValueError):
        value = default
    return round(max(0.0, min(SOFT_MAX_DELAY_SECONDS, value)), 1)


def normalize_transfer_host(raw) -> str:
    host = str(raw if raw is not None else "").strip()
    if not host or len(host) > 253 or not TRANSFER_HOST_RE.match(host):
        raise ActionError("Host de destino inválido. Usa un dominio o IP sin puerto ni espacios.", 400)
    return host


def normalize_transfer_port(raw, default=None) -> int:
    if raw is None or raw == "":
        if default is not None:
            return int(default)
        raise ActionError("Puerto de destino inválido.", 400)
    try:
        port = int(str(raw).strip())
    except (TypeError, ValueError):
        raise ActionError("Puerto de destino inválido.", 400)
    if not (1 <= port <= 65535):
        raise ActionError("El puerto de destino debe estar entre 1 y 65535.", 400)
    return port


def split_host_port(value, default_port=25565) -> tuple[str, int]:
    """Separa 'host', 'host:puerto' o '[ipv6]:puerto' en (host, puerto)."""
    text = str(value or "").strip()
    if not text:
        return "", int(default_port)
    if "://" in text:
        text = text.split("://", 1)[1]
    text = text.split("/", 1)[0].strip()
    if text.startswith("["):
        end = text.find("]")
        if end > 0:
            host = text[1:end]
            rest = text[end + 1:]
            if rest.startswith(":") and rest[1:].isdigit():
                return host, int(rest[1:])
            return host, int(default_port)
    if text.count(":") == 1:
        host, port_text = text.rsplit(":", 1)
        if port_text.isdigit():
            return host, int(port_text)
    return text, int(default_port)


def properties_flag_is_true(properties_path: str, key: str) -> bool:
    try:
        with open(properties_path, "r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                stripped = line.strip()
                if stripped.startswith(key + "="):
                    return stripped.split("=", 1)[1].strip().lower() == "true"
    except OSError:
        return False
    return False


def ensure_server_property(properties_path: str, key: str, value: str) -> bool:
    """Fija key=value en server.properties. Devuelve True si el archivo cambió."""
    wanted = f"{key}={value}"
    try:
        with open(properties_path, "r", encoding="utf-8", errors="replace") as handle:
            lines = handle.read().splitlines()
        existed = True
    except FileNotFoundError:
        lines = ["#Minecraft server properties"]
        existed = False
    except OSError as exc:
        raise RuntimeError(f"No se pudo leer {properties_path}: {exc}") from exc
    new_lines = []
    found = False
    changed = False
    for line in lines:
        if line.strip().startswith(key + "="):
            found = True
            if line.strip() != wanted:
                new_lines.append(wanted)
                changed = True
            else:
                new_lines.append(line)
        else:
            new_lines.append(line)
    if not found:
        new_lines.append(wanted)
        changed = True
    if changed or not existed:
        try:
            os.makedirs(os.path.dirname(properties_path) or ".", exist_ok=True)
            tmp = properties_path + ".tmp"
            with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
                handle.write("\n".join(new_lines) + "\n")
            os.replace(tmp, properties_path)
        except OSError as exc:
            raise RuntimeError(f"No se pudo actualizar {properties_path}: {exc}") from exc
        return True
    return False


def ensure_accepts_transfers(properties_path: str) -> bool:
    """Pone accepts-transfers=true en server.properties (lo necesita /transfer)."""
    return ensure_server_property(properties_path, "accepts-transfers", "true")


def ensure_quiet_rcon_properties(properties_path: str, quiet: bool = True) -> bool:
    """Oculta (o muestra) los logs de comandos de RCON/consola en el chat de operadores."""
    value = "false" if quiet else "true"
    changed = ensure_server_property(properties_path, "broadcast-rcon-to-ops", value)
    changed = ensure_server_property(properties_path, "broadcast-console-to-ops", value) or changed
    return changed


def ensure_spigot_connection_throttle_disabled(config_path: str) -> bool:
    """Pone settings.connection-throttle: -1 en bukkit.yml o spigot.yml. Devuelve True si cambió.

    En Paper moderno la opción vive en bukkit.yml (settings.connection-throttle: 4000);
    en versiones antiguas de Spigot estaba en spigot.yml. Se aplica en ambos por si acaso.
    Con playit.gg (y con la pasarela de mantenimiento) muchos jugadores llegan al servidor
    desde la misma IP; el throttle (4 s por defecto) los expulsa con
    «Connection throttled! Please wait before reconnecting.» al transferirlos en masa.
    """
    try:
        with open(config_path, "r", encoding="utf-8", errors="replace") as handle:
            lines = handle.read().splitlines()
        existed = True
    except FileNotFoundError:
        lines = ["settings:", "  connection-throttle: -1"]
        existed = False
    except OSError as exc:
        raise RuntimeError(f"No se pudo leer {config_path}: {exc}") from exc
    pattern = re.compile(r"^(\s*)connection-throttle\s*:\s*.*$")
    settings_re = re.compile(r"^settings\s*:\s*(#.*)?$")
    changed = False
    found = False
    new_lines = []
    for line in lines:
        match = pattern.match(line)
        if match:
            found = True
            wanted = f"{match.group(1)}connection-throttle: -1"
            if line.rstrip() != wanted:
                new_lines.append(wanted)
                changed = True
            else:
                new_lines.append(line)
        else:
            new_lines.append(line)
    if not found:
        inserted = False
        out = []
        for line in new_lines:
            out.append(line)
            if not inserted and settings_re.match(line):
                out.append("  connection-throttle: -1")
                inserted = True
        if not inserted:
            if out and out[-1].strip():
                out.append("")
            out.extend(["settings:", "  connection-throttle: -1"])
        new_lines = out
        changed = True
    if changed or not existed:
        try:
            os.makedirs(os.path.dirname(config_path) or ".", exist_ok=True)
            tmp = config_path + ".bc.tmp"
            with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
                handle.write("\n".join(new_lines) + "\n")
            os.replace(tmp, config_path)
        except OSError as exc:
            raise RuntimeError(f"No se pudo actualizar {config_path}: {exc}") from exc
        return True
    return False


def read_server_properties(properties_path: str) -> dict:
    """Lee server.properties como diccionario clave → valor (líneas key=value)."""
    props: dict[str, str] = {}
    try:
        with open(properties_path, "r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                stripped = line.strip()
                if not stripped or stripped.startswith("#") or stripped.startswith("!"):
                    continue
                if "=" in stripped:
                    key, value = stripped.split("=", 1)
                elif ":" in stripped:
                    key, value = stripped.split(":", 1)
                else:
                    continue
                props[key.strip()] = value.strip()
    except OSError:
        pass
    return props


def resourcepack_prompt_json(prompt: str) -> str:
    """Convierte el mensaje del prompt en un componente JSON de Minecraft (solo ASCII)."""
    text = " ".join(str(prompt or "").split()).strip()
    if not text:
        return ""
    return json.dumps({"text": text}, ensure_ascii=True)


def resourcepack_properties_escape(value: str) -> str:
    """Escapa un valor para que java.util.Properties.load lo lea tal cual."""
    return str(value or "").replace("\\", "\\\\")


def resourcepack_pack_id(sha1: str) -> str:
    """UUID estable del resource pack a partir de su SHA-1."""
    digest = str(sha1 or "").strip().lower()
    if not digest:
        return ""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"https://bloque-central/resourcepack/{digest}"))


def write_resourcepack_properties(
    properties_path: str,
    url: str = "",
    sha1: str = "",
    required: bool = False,
    prompt: str = "",
    pack_id: str = "",
) -> bool:
    """Escribe (o limpia) las claves de resource pack del servidor en server.properties."""
    url = str(url or "").strip()
    sha1 = str(sha1 or "").strip().lower() if url else ""
    prompt_value = resourcepack_properties_escape(prompt) if url else ""
    pack_id_value = pack_id if (url and sha1) else ""
    changed = ensure_server_property(properties_path, "resource-pack", url)
    changed = ensure_server_property(properties_path, "resource-pack-sha1", sha1) or changed
    changed = ensure_server_property(properties_path, "require-resource-pack", "true" if (url and required) else "false") or changed
    changed = ensure_server_property(properties_path, "resource-pack-prompt", prompt_value) or changed
    changed = ensure_server_property(properties_path, "resource-pack-id", pack_id_value) or changed
    return changed


# ---------------------------------------------------------------------------
# Multiinstancia + watchdog de RAM: utilidades puras (testeables)
# ---------------------------------------------------------------------------
def read_host_memory(path: str | None = None) -> dict:
    """Lee /proc/meminfo del host (en Docker ve la memoria del host)."""
    target = path or MEMINFO_PATH
    values = {}
    try:
        with open(target, "r", encoding="utf-8") as handle:
            for line in handle:
                if ":" not in line:
                    continue
                key, rest = line.split(":", 1)
                parts = rest.strip().split()
                if parts and parts[0].isdigit():
                    values[key.strip()] = int(parts[0])  # kB
    except OSError as exc:
        return {"ok": False, "error": f"No se pudo leer {target}: {exc}"}
    if "MemTotal" not in values:
        return {"ok": False, "error": f"{target} no tiene MemTotal."}

    def gb(kb):
        return round(float(kb) / (1024.0 * 1024.0), 2)

    total = values.get("MemTotal", 0)
    available = values.get("MemAvailable")
    if available is None:
        available = values.get("MemFree", 0) + values.get("Buffers", 0) + values.get("Cached", 0)
    swap_total = values.get("SwapTotal", 0)
    swap_free = values.get("SwapFree", 0)
    swap_used = max(0, swap_total - swap_free)
    return {
        "ok": True,
        "totalKb": total,
        "availableKb": available,
        "totalGb": gb(total),
        "availableGb": gb(available),
        "usedGb": round(max(0.0, gb(total) - gb(available)), 2),
        "swapTotalGb": gb(swap_total),
        "swapFreeGb": gb(swap_free),
        "swapUsedPct": round((swap_used / swap_total * 100.0), 1) if swap_total > 0 else 0.0,
    }


def _read_cgroup_memory_limit() -> dict:
    """Límite de memoria del contenedor del add-on (informativo, no es la RAM del host)."""
    candidates = (
        ("cgroup-v2", "/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory.current"),
        ("cgroup-v1", "/sys/fs/cgroup/memory/memory.limit_in_bytes", "/sys/fs/cgroup/memory/memory.usage_in_bytes"),
    )
    for source, limit_path, usage_path in candidates:
        try:
            with open(limit_path, "r", encoding="utf-8") as handle:
                raw = handle.read().strip()
        except OSError:
            continue
        if not raw or raw == "max":
            return {"source": source, "limitGb": None, "usageGb": None}
        if not raw.isdigit():
            continue
        limit = int(raw)
        if limit >= (1 << 60):
            return {"source": source, "limitGb": None, "usageGb": None}
        usage_gb = None
        try:
            with open(usage_path, "r", encoding="utf-8") as handle:
                usage = int(handle.read().strip())
            usage_gb = round(usage / (1024.0 ** 3), 2)
        except (OSError, ValueError):
            usage_gb = None
        return {"source": source, "limitGb": round(limit / (1024.0 ** 3), 2), "usageGb": usage_gb}
    return {"source": None, "limitGb": None, "usageGb": None}


def detect_host_memory(path: str | None = None, docker_info: dict | None = None) -> dict:
    """Detecta la RAM real del host combinando /proc/meminfo y Docker /info.

    - /proc/meminfo aporta total, disponible y swap en tiempo real.
    - Docker /info aporta MemTotal del host (autoritativo) y NCPU.
    - Nunca se asume un total: si no hay ninguna fuente fiable, totalKnown=False.
    """
    proc = read_host_memory(path)
    docker_total_bytes = None
    ncpu = None
    if isinstance(docker_info, dict):
        try:
            docker_total_bytes = int(docker_info.get("MemTotal") or 0) or None
        except (TypeError, ValueError):
            docker_total_bytes = None
        try:
            ncpu = int(docker_info.get("NCPU") or 0) or None
        except (TypeError, ValueError):
            ncpu = None
    docker_total_gb = round(docker_total_bytes / (1024.0 ** 3), 2) if docker_total_bytes else None
    cgroup = _read_cgroup_memory_limit()
    base = {
        "totalKnown": False,
        "availableKnown": False,
        "totalGb": None,
        "availableGb": None,
        "usedGb": None,
        "swapTotalGb": None,
        "swapFreeGb": None,
        "swapUsedPct": None,
        "level": "unknown",
        "source": None,
        "totalSource": None,
        "dynamicSource": None,
        "dockerTotalGb": docker_total_gb,
        "procTotalGb": None,
        "ncpu": ncpu,
        "cgroupLimitGb": cgroup.get("limitGb"),
        "mismatch": False,
        "error": None,
    }
    if proc.get("ok"):
        proc_total = float(proc.get("totalGb") or 0.0)
        mismatch = bool(
            docker_total_gb and proc_total > 0
            and abs(proc_total - docker_total_gb) / docker_total_gb > 0.05
        )
        if mismatch and docker_total_gb and proc_total < docker_total_gb:
            # /proc/meminfo virtualizado (p. ej. límite del contenedor): el total real es el del host.
            base.update({
                "ok": False,
                "totalKnown": True,
                "totalGb": docker_total_gb,
                "source": "docker",
                "totalSource": "docker",
                "procTotalGb": proc_total,
                "mismatch": True,
                "error": (
                    f"La lectura de /proc/meminfo ({proc_total:.2f} GB) no coincide con la RAM real del host "
                    f"detectada por Docker ({docker_total_gb:.2f} GB). Se muestra el total real, pero no la memoria "
                    "disponible en tiempo real; el watchdog no pausará instancias hasta que coincidan."
                ),
            })
            return base
        base.update({
            "ok": True,
            "totalKnown": True,
            "availableKnown": True,
            "totalGb": proc["totalGb"],
            "availableGb": proc["availableGb"],
            "usedGb": proc["usedGb"],
            "swapTotalGb": proc["swapTotalGb"],
            "swapFreeGb": proc["swapFreeGb"],
            "swapUsedPct": proc["swapUsedPct"],
            "source": "procfs+docker" if docker_total_gb else "procfs",
            "totalSource": "procfs",
            "dynamicSource": "procfs",
            "procTotalGb": proc_total,
        })
        return base
    if docker_total_gb:
        base.update({
            "ok": False,
            "totalKnown": True,
            "totalGb": docker_total_gb,
            "source": "docker",
            "totalSource": "docker",
            "error": (
                f"No se pudo leer /proc/meminfo ({proc.get('error') or 'error desconocido'}). "
                f"Docker detectó {docker_total_gb:.2f} GB de RAM total del host, pero no la memoria disponible "
                "en tiempo real; el watchdog queda en espera."
            ),
        })
        return base
    base["ok"] = False
    base["error"] = (
        f"No se pudo detectar la RAM del host: /proc/meminfo ({proc.get('error') or 'sin datos'}) "
        "y Docker /info no respondieron. No se asumirá ningún valor."
    )
    return base


def engine_display_name(engine_type: str) -> str:
    raw = str(engine_type or "").strip()
    upper = raw.upper()
    if "NEOFORGE" in upper:
        return "NeoForge"
    if "FORGE" in upper:
        return "Forge"
    if "PURPUR" in upper:
        return "Purpur"
    if "PAPER" in upper:
        return "Paper"
    if "SPIGOT" in upper or "BUKKIT" in upper:
        return "Spigot"
    if "FABRIC" in upper:
        return "Fabric"
    if "QUILT" in upper:
        return "Quilt"
    if "VANILLA" in upper or "MINECRAFT" in upper:
        return "Vanilla"
    return raw.title() if raw else "Desconocido"


def parse_memory_env_gb(value) -> float | None:
    """Convierte valores tipo 6G, 6144M, 6GB a GB."""
    match = re.match(r"^\s*(\d+(?:\.\d+)?)\s*([KMG])?i?B?\s*$", str(value or ""), re.I)
    if not match:
        return None
    number = float(match.group(1))
    unit = (match.group(2) or "M").upper()
    if unit == "K":
        number /= 1024 * 1024
    elif unit == "M":
        number /= 1024
    return max(0.5, round(number, 2))


def jvm_native_overhead_gb(heap_gb: float) -> float:
    return round(0.6 + 0.18 * float(heap_gb), 2)


def estimate_secondary_ram(engine_type: str, mods_count: int, plugins_count: int, world_size_gb: float = 0.0, memory_gb=None) -> dict:
    """Estimado heurístico y transparente de RAM para una instancia secundaria."""
    label = engine_display_name(engine_type)
    low = label.lower()
    mods = max(0, int(mods_count or 0))
    plugins = max(0, int(plugins_count or 0))
    if low == "neoforge":
        base, addons, addon_label = 2.0, mods * 0.09, f"{mods} mods × 0,09 GB"
    elif low == "forge":
        base, addons, addon_label = 1.8, mods * 0.09, f"{mods} mods × 0,09 GB"
    elif low in ("fabric", "quilt"):
        base, addons, addon_label = 1.4, mods * 0.06, f"{mods} mods × 0,06 GB"
    elif low in ("paper", "purpur", "spigot", "bukkit"):
        base, addons, addon_label = 1.3, plugins * 0.04, f"{plugins} plugins × 0,04 GB"
    else:
        base, addons, addon_label = 0.8, 0.0, "sin mods/plugins"
    world_extra = round(max(0.2, min(0.6, 0.2 + max(0.0, float(world_size_gb or 0.0)) * 0.05)), 2)
    heap = round(base + addons + world_extra, 2)
    native = jvm_native_overhead_gb(heap)
    estimated = round(heap + native, 2)
    range_low = round(estimated * 0.85, 2)
    range_high = round(estimated * 1.25, 2)
    suggested = max(0.5, math.ceil(estimated * 2.0) / 2.0)
    if memory_gb is None or memory_gb == "":
        assigned = suggested
    else:
        try:
            assigned = float(memory_gb)
        except (TypeError, ValueError):
            assigned = suggested
    assigned = max(0.5, min(64.0, round(assigned * 2.0) / 2.0))
    max_reserved = round(assigned + jvm_native_overhead_gb(assigned), 2)
    container_limit = round(max_reserved + 0.25, 2)
    return {
        "engineLabel": label,
        "engineType": str(engine_type or ""),
        "baseGb": base,
        "addonsGb": round(addons, 2),
        "addonsLabel": addon_label,
        "modsCount": mods,
        "pluginsCount": plugins,
        "worldSizeGb": round(float(world_size_gb or 0.0), 2),
        "worldExtraGb": world_extra,
        "heapGb": heap,
        "nativeOverheadGb": native,
        "estimatedGb": estimated,
        "rangeLowGb": range_low,
        "rangeHighGb": range_high,
        "suggestedMemoryGb": suggested,
        "assignedMemoryGb": assigned,
        "maxReservedGb": max_reserved,
        "containerLimitGb": container_limit,
    }


def evaluate_ram_risk(estimate: dict, ram: dict, reserve_gb: float) -> dict:
    """Compara el estimado con la RAM disponible (descontando la reserva de HA)."""
    if not ram or not ram.get("ok"):
        if ram and ram.get("totalKnown"):
            message = (
                f"Se detectó la RAM total del host ({ram.get('totalGb')} GB), pero no la memoria disponible "
                "en tiempo real; revisa la RAM manualmente antes de iniciar servidores secundarios."
            )
        else:
            message = "No se pudo detectar la RAM del host; revisa la RAM manualmente antes de iniciar servidores secundarios."
        return {
            "level": "caution",
            "title": "No se pudo leer la RAM del host",
            "message": message,
            "usableGb": None,
            "marginGb": None,
        }
    available = float(ram.get("availableGb") or 0.0)
    usable = round(max(0.0, available - float(reserve_gb or 0.0)), 2)
    estimated = float(estimate["estimatedGb"])
    assigned = float(estimate["assignedMemoryGb"])
    max_reserved = float(estimate["maxReservedGb"])
    margin = round(usable - max_reserved, 2)
    if estimated > usable or assigned > usable:
        return {
            "level": "risk",
            "title": RAM_RISK_TITLE,
            "message": RAM_RISK_MESSAGE,
            "reason": "estimated_exceeds_usable" if estimated > usable else "assigned_exceeds_usable",
            "usableGb": usable,
            "marginGb": margin,
            "estimatedGb": estimated,
            "assignedMemoryGb": assigned,
            "maxReservedGb": max_reserved,
            "availableGb": available,
            "reserveGb": round(float(reserve_gb or 0.0), 2),
        }
    if max_reserved > usable:
        return {
            "level": "caution",
            "title": "RAM justa",
            "message": (
                f"Cabe justo: el estimado ({estimated:.1f} GB) cabe en lo disponible para Minecraft "
                f"({usable:.1f} GB), pero el máximo reservado ({max_reserved:.1f} GB) lo supera. "
                "Si el servidor usa toda su heap podría faltar RAM; considera bajar la RAM asignada."
            ),
            "reason": "max_reserved_exceeds_usable",
            "usableGb": usable,
            "marginGb": margin,
            "estimatedGb": estimated,
            "assignedMemoryGb": assigned,
            "maxReservedGb": max_reserved,
            "availableGb": available,
            "reserveGb": round(float(reserve_gb or 0.0), 2),
        }
    return {
        "level": "ok",
        "title": "RAM suficiente",
        "message": (
            f"RAM suficiente: estimado {estimated:.1f} GB (máx. {max_reserved:.1f} GB), "
            f"disponible para Minecraft {usable:.1f} GB, margen {margin:.1f} GB."
        ),
        "reason": "ok",
        "usableGb": usable,
        "marginGb": margin,
        "estimatedGb": estimated,
        "assignedMemoryGb": assigned,
        "maxReservedGb": max_reserved,
        "availableGb": available,
        "reserveGb": round(float(reserve_gb or 0.0), 2),
    }


# ---------------------------------------------------------------------------
# playit.gg: estado del agente y de los túneles (solo lectura + reinicio local)
# ---------------------------------------------------------------------------
def default_playit_status(container: str, api_key_configured: bool = False) -> dict:
    return {
        "container": container,
        "agentRunning": False,
        "agentStatus": "unknown",
        "uptimeSeconds": 0,
        "image": "",
        "startedAt": None,
        "agentKeyConfigured": False,
        "agentKeyOk": None,
        "agentError": None,
        "agentId": None,
        "accountStatus": None,
        "agentType": None,
        "apiKeyConfigured": bool(api_key_configured),
        "apiKeyOk": None,
        "apiError": None,
        "tunnels": [],
        "pending": [],
        "containerError": None,
        "updatedAt": None,
    }


def playit_error_message(response) -> str:
    if not isinstance(response, dict):
        return "Respuesta inválida de la API de playit."
    if response.get("status") == "success":
        return None
    data = response.get("data")
    code = ""
    if isinstance(data, dict):
        msg_type = str(data.get("type") or "")
        message = data.get("message")
        if msg_type == "network":
            detail = message if isinstance(message, str) and message else "error de red"
            return f"No se pudo contactar con la API de playit: {detail}"
        if msg_type == "http":
            detail = message if isinstance(message, str) and message else "error HTTP"
            return f"La API de playit respondió con un error: {detail}"
        if isinstance(message, str):
            code = message
        elif isinstance(message, dict):
            code = str(message.get("message") or message.get("type") or "")
        if not code:
            code = str(data.get("type") or "")
    elif isinstance(data, str):
        code = data
    for key, friendly in PLAYIT_ERROR_MESSAGES.items():
        if code == key or key in code:
            return friendly
    return code or "Error desconocido de la API de playit."


def _playit_domain(value) -> str:
    if isinstance(value, dict):
        return str(value.get("name") or value.get("parent") or "").strip()
    if isinstance(value, str):
        return value.strip()
    return ""


def _clean_playit_domain(value) -> str:
    text = _playit_domain(value)
    if not text:
        return ""
    if "://" in text:
        text = text.split("://", 1)[1]
    text = text.split("/", 1)[0].strip()
    return text


def _playit_field_map(value) -> dict:
    """Normaliza agent_config.fields / origin.data.config.fields a {nombre: valor}."""
    result = {}
    if isinstance(value, list):
        for item in value:
            if isinstance(item, dict):
                name = str(item.get("name") or "").strip().lower()
                if name:
                    result[name] = item.get("value")
    elif isinstance(value, dict):
        for key, val in value.items():
            name = str(key or "").strip().lower()
            if name:
                result[name] = val
    return result


def normalize_playit_tunnel(raw, source: str):
    if not isinstance(raw, dict):
        return None
    tunnel_id = str(raw.get("id") or "").strip()
    if not tunnel_id:
        return None
    if source == "agent":
        raw_reason = raw.get("disabled_reason")
        if raw_reason:
            disabled_reason = str(raw_reason)
        else:
            disabled = raw.get("disabled")
            disabled_reason = disabled if isinstance(disabled, str) and disabled else ("disabled" if disabled else None)
        active = not bool(disabled_reason)
        if raw.get("enabled") is False:
            active = False
            disabled_reason = disabled_reason or "disabled"
    else:
        disabled_reason = raw.get("disabled_reason") or None
        if isinstance(disabled_reason, dict):
            disabled_reason = str(disabled_reason.get("reason") or disabled_reason.get("type") or "")
        active = bool(raw.get("active", True)) and not bool(disabled_reason)
        disabled_reason = str(disabled_reason) if disabled_reason else None
    origin = raw.get("origin") if isinstance(raw.get("origin"), dict) else {}
    origin_data = origin.get("data") if isinstance(origin.get("data"), dict) else {}
    agent_config = raw.get("agent_config") if isinstance(raw.get("agent_config"), dict) else {}
    fields = _playit_field_map(agent_config.get("fields"))
    if not fields:
        origin_config = origin_data.get("config") if isinstance(origin_data.get("config"), dict) else {}
        fields = _playit_field_map(origin_config.get("fields"))
    tunnel_type = str(raw.get("tunnel_type") or raw.get("tunnelType") or "").strip()
    local_ip = raw.get("local_ip") or origin_data.get("local_ip") or fields.get("local_ip") or ""
    local_port = raw.get("local_port")
    if local_port is None:
        local_port = origin_data.get("local_port")
    if local_port is None:
        http_port = 0
        https_port = 0
        try:
            http_port = int(fields.get("http_port") or 0)
        except (TypeError, ValueError):
            http_port = 0
        try:
            https_port = int(fields.get("https_port") or 0)
        except (TypeError, ValueError):
            https_port = 0
        local_port = http_port or https_port or fields.get("local_port")
        if not tunnel_type:
            if http_port:
                tunnel_type = "http"
            elif https_port:
                tunnel_type = "https"
    try:
        local_port = int(local_port) if local_port is not None and str(local_port) != "" else None
    except (TypeError, ValueError):
        local_port = None
    region = raw.get("region")
    if isinstance(region, dict):
        region = region.get("name") or region.get("id") or ""
    domain = (
        _clean_playit_domain(raw.get("domain"))
        or _clean_playit_domain(raw.get("assigned_domain"))
        or _clean_playit_domain(raw.get("display_address"))
        or _clean_playit_domain(raw.get("custom_domain"))
    )
    return {
        "id": tunnel_id,
        "name": str(raw.get("name") or "Túnel").strip(),
        "domain": domain,
        "localIp": str(local_ip or ""),
        "localPort": local_port,
        "proto": str(raw.get("proto") or raw.get("port_type") or ""),
        "tunnelType": tunnel_type,
        "active": bool(active),
        "disabledReason": disabled_reason,
        "firewallId": str(raw.get("firewall_id") or ""),
        "region": str(region or ""),
        "source": source,
    }


def merge_playit_tunnels(agent_tunnels: list[dict], account_tunnels: list[dict]) -> list[dict]:
    merged: list[dict] = []
    by_id: dict[str, dict] = {}
    for tunnel in agent_tunnels:
        copy_tunnel = dict(tunnel)
        by_id[tunnel["id"]] = copy_tunnel
        merged.append(copy_tunnel)
    for tunnel in account_tunnels:
        existing = by_id.get(tunnel["id"])
        if existing is None:
            copy_tunnel = dict(tunnel)
            by_id[tunnel["id"]] = copy_tunnel
            merged.append(copy_tunnel)
            continue
        # La respuesta de cuenta manda en active/disabled/firewall/region;
        # la del agente suele traer el dominio y el destino local completos.
        existing["active"] = tunnel["active"]
        existing["disabledReason"] = tunnel["disabledReason"]
        for key in ("name", "domain", "localIp", "localPort", "proto", "tunnelType", "firewallId", "region"):
            if tunnel.get(key) not in (None, ""):
                existing[key] = tunnel[key]
        existing["source"] = "account+agent"
    return merged


class PlayitClient:
    """Consulta el contenedor playit-agent y la API de playit.gg (solo lectura).

    - La clave del agente (SECRET_KEY del contenedor) se lee localmente vía Docker
      y se usa contra /agents/rundata para obtener agente + túneles + dominios.
    - Si hay `playit_api_key` (API key de cuenta, playit Premium), se intenta
      además /tunnels/list. Si la key no tiene scope, se devuelve un error
      descriptivo sin romper el resto.
    - Ninguna de las dos claves sale nunca en el estado que consume el panel.
    """

    def __init__(self, docker, container: str = PLAYIT_DEFAULT_CONTAINER, api_key: str = "", api_base: str | None = None):
        self.docker = docker
        self.container = str(container or PLAYIT_DEFAULT_CONTAINER).strip() or PLAYIT_DEFAULT_CONTAINER
        self.api_key = str(api_key or "").strip()
        self.api_base = str(api_base or os.environ.get("PLAYIT_API_BASE") or PLAYIT_API_BASE).rstrip("/")

    @property
    def api_key_configured(self) -> bool:
        return bool(self.api_key)

    def empty_status(self) -> dict:
        return default_playit_status(self.container, self.api_key_configured)

    def _api_post(self, path: str, payload: dict, headers: dict, timeout: float = 7.0) -> dict:
        url = f"{self.api_base}{path}"
        body = json.dumps(payload or {}).encode("utf-8")
        request_headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "bloque-central/" + APP_VERSION,
        }
        request_headers.update(headers or {})
        request = urllib.request.Request(url, data=body, headers=request_headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read().decode("utf-8", "replace")
                parsed = json.loads(raw or "{}")
                return parsed if isinstance(parsed, dict) else {"status": "error", "data": {"type": "invalid", "message": "Respuesta inválida"}}
        except urllib.error.HTTPError as exc:
            raw = ""
            try:
                raw = exc.read().decode("utf-8", "replace")
            except Exception:
                raw = ""
            if raw:
                try:
                    parsed = json.loads(raw)
                    if isinstance(parsed, dict) and "status" in parsed:
                        return parsed
                except Exception:
                    pass
            return {"status": "error", "data": {"type": "http", "message": f"HTTP {exc.code}"}}
        except Exception as exc:
            return {"status": "error", "data": {"type": "network", "message": str(exc)}}

    def get_status(self) -> dict:
        info = self.empty_status()
        info["updatedAt"] = utc_now_iso()
        inspect = None
        try:
            inspect = self.docker.inspect(self.container)
        except DockerError as exc:
            message = str(exc)
            low = message.lower()
            if "no such container" in low or "not found" in low:
                info["agentStatus"] = "not_found"
            else:
                info["agentStatus"] = "unavailable"
                info["containerError"] = message
            inspect = None

        agent_tunnels: list[dict] = []
        account_tunnels: list[dict] = []
        if inspect is not None:
            state = inspect.get("State") or {}
            info["agentRunning"] = bool(state.get("Running"))
            info["agentStatus"] = str(state.get("Status") or ("running" if info["agentRunning"] else "stopped")).lower()
            started = parse_docker_ts(state.get("StartedAt") or "") if info["agentRunning"] else None
            info["uptimeSeconds"] = max(0, int(time.time() - started.timestamp())) if started else 0
            info["startedAt"] = to_iso_ms(started) if started else None
            info["image"] = str(((inspect.get("Config") or {}).get("Image")) or "")
            env = parse_env(inspect)
            secret = env.get("SECRET_KEY") or env.get("PLAYIT_SECRET_KEY") or env.get("AGENT_SECRET_KEY") or ""
            info["agentKeyConfigured"] = bool(secret)
            if info["agentRunning"] and secret:
                response = self._api_post("/agents/rundata", {}, {"Authorization": f"Agent-Key {secret}"})
                if isinstance(response, dict) and response.get("status") == "success":
                    data = response.get("data") or {}
                    info["agentKeyOk"] = True
                    info["agentId"] = data.get("agent_id")
                    info["accountStatus"] = data.get("account_status")
                    info["agentType"] = data.get("agent_type")
                    for raw_tunnel in data.get("tunnels") or []:
                        tunnel = normalize_playit_tunnel(raw_tunnel, "agent")
                        if tunnel:
                            agent_tunnels.append(tunnel)
                    for pending in data.get("pending") or []:
                        if isinstance(pending, dict):
                            info["pending"].append({
                                "id": str(pending.get("id") or ""),
                                "name": str(pending.get("name") or ""),
                                "tunnelType": str(pending.get("tunnel_type") or ""),
                                "proto": str(pending.get("proto") or ""),
                                "disabled": bool(pending.get("is_disabled")),
                            })
                else:
                    info["agentKeyOk"] = False
                    info["agentError"] = playit_error_message(response)

        if self.api_key:
            response = self._api_post("/tunnels/list", {}, {"Authorization": f"Api-Key {self.api_key}"})
            if isinstance(response, dict) and response.get("status") == "success":
                info["apiKeyOk"] = True
                data = response.get("data") or {}
                for raw_tunnel in data.get("tunnels") or []:
                    tunnel = normalize_playit_tunnel(raw_tunnel, "account")
                    if tunnel:
                        account_tunnels.append(tunnel)
            else:
                info["apiKeyOk"] = False
                info["apiError"] = playit_error_message(response)

        info["tunnels"] = merge_playit_tunnels(agent_tunnels, account_tunnels)
        info["updatedAt"] = utc_now_iso()
        return info


# ---------------------------------------------------------------------------
# Puente Minecraft
# ---------------------------------------------------------------------------
class MinecraftBridge:
    def __init__(self, docker, options: dict, playit_client=None):
        self.docker = docker
        self.container = options["container_name"]
        self._configured_address = str(options.get("server_address") or "").strip()
        self.address = self._configured_address
        self._display_address_custom = False
        self.max_logs = int(options.get("max_log_lines") or 220)
        self.data_dir = str(options.get("data_dir") or "/share/servidor")
        self._load_display_address()
        playit_container = str(options.get("playit_container") or PLAYIT_DEFAULT_CONTAINER).strip() or PLAYIT_DEFAULT_CONTAINER
        playit_api_key = str(options.get("playit_api_key") or "").strip()
        self.playit = playit_client or PlayitClient(docker, playit_container, playit_api_key)
        if hasattr(self.playit, "empty_status"):
            self._playit_state = self.playit.empty_status()
        else:
            self._playit_state = default_playit_status(
                getattr(self.playit, "container", playit_container),
                bool(playit_api_key),
            )

        # Multiinstancia + watchdog
        self.watchdog_enabled = bool(options.get("watchdog_enabled", True))
        self.ha_reserve_gb = float(options.get("ha_reserve_gb", 2.0))
        self.watchdog_critical_gb = float(options.get("watchdog_critical_gb", 1.0))
        self.public_status_enabled = bool(options.get("public_status_enabled", True))
        self._instances_items: list[dict] = []
        self._instances_settings = {"primaryMemoryGb": None}
        self._instances_runtime: dict[str, dict] = {}
        self._instance_meta_loaded = False
        self._primary_env: dict = {}
        self._primary_image = "itzg/minecraft-server"
        self._primary_host_data_dir = None
        self._data_owner_ids = None
        self._primary_port = MINECRAFT_PORT
        self._mods_count = 0
        self._plugins_count = 0
        self._detected_primary_memory_gb = None
        self._ram_state = {"ok": False, "level": "unknown", "sampledAt": None, "error": "Sin muestrear"}
        self._watchdog_critical_streak = 0
        self._watchdog_last_pause_ts = 0.0
        self._watchdog_last_action = None
        self._watchdog_alert = None
        self._oom_notified: set = set()
        # Apagado suave + barra de jefe
        self._soft_state = self._default_soft_state()
        self._soft_op = None
        self._maintenance_prefs = self._default_maintenance_prefs()
        self._addon_image_ref = None
        self._gateway_runtime = {"running": False, "listening": None, "checkedAt": None}
        self._gateway_alert = None
        self._gateway_last_restart_ts = 0.0
        self._gateway_last_check_ts = 0.0
        self._primary_container_ips: set[str] = set()
        self._primary_container_names: set[str] = set()
        self._last_health_check = None
        self._last_error = None
        self._swap_lock = threading.RLock()
        self._swap_meta = self._default_swap_meta()
        self._swap_alert = None
        self._global_datapacks_manifest: list[str] = []
        self._datapacks_lock = threading.RLock()
        # Resource pack del servidor
        self._resourcepack_lock = threading.RLock()
        self._resourcepack_meta = self._default_resourcepack_meta()

        self._state_lock = threading.RLock()
        self._refresh_lock = threading.Lock()
        self._playit_refresh_lock = threading.Lock()
        self._instances_lock = threading.RLock()
        self._watchdog_lock = threading.Lock()
        self._action_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._started_at = time.time()

        self._server_cache = {
            "name": self.container,
            "motd": "Minecraft Server",
            "address": self.address,
            "addressDefault": self._configured_address,
            "addressCustom": self._display_address_custom,
            "edition": "Java Edition",
            "version": "",
            "runtime": "",
            "memory": None,
            "maxPlayers": 20,
            "iconUrl": None,
            "broadcastRconToOps": True,
            "state": "offline",
            "uptimeSeconds": 0,
            "tps": None,
            "cpu": 0,
            "ramUsed": 0.0,
        }
        self._world_cache = {
            "name": "world",
            "day": None,
            "time": "day",
            "weather": "clear",
            "difficulty": "normal",
            "clock": "06:00",
        }
        self._players = []
        self._ops = []
        self._whitelist = {"enabled": False, "names": []}
        self._sessions = {}
        self._meta_error = None
        self._running = False
        self._restart = None

        # Varios mundos
        self._level_name = "world"
        self._worlds_active_id = "principal"
        self._worlds_items: list[dict] = []
        self._world_op = None
        self._profile_op = None

        self._version_cache = ""
        self._version_full = False
        self._version_ts = 0.0
        self._files_ts = 0.0
        self._world_query_ts = 0.0
        self._tps_ts = 0.0
        self._tps_supported = True  # Paper/Spigot tienen `tps`; Forge/Vanilla no.
        self._log_initialized = False
        self._log_ring = deque(maxlen=self.max_logs)
        self._action_logs = deque(maxlen=110)
        self._seen_log_keys = set()
        self._seen_log_order = deque()
        self._stats_cache = {"cpu": 0.0, "ram": 0.0, "ts": 0.0}
        try:
            self.refresh_ram_state()
        except Exception:
            pass
        try:
            self._refresh_instances_meta()
        except Exception:
            pass
        try:
            self._refresh_soft_meta()
        except Exception as exc:
            print(f"[bloque-central] Aviso leyendo apagado suave: {exc}", flush=True)
        try:
            self._refresh_maintenance_meta()
        except Exception as exc:
            print(f"[bloque-central] Aviso leyendo mensaje de mantenimiento: {exc}", flush=True)
        try:
            self._load_global_datapacks_manifest()
        except Exception as exc:
            print(f"[bloque-central] Aviso leyendo datapacks globales: {exc}", flush=True)
        try:
            self._load_resourcepack_meta()
        except Exception as exc:
            print(f"[bloque-central] Aviso leyendo resource pack: {exc}", flush=True)
        try:
            self._load_swap_meta()
        except Exception as exc:
            print(f"[bloque-central] Aviso leyendo configuración de swap: {exc}", flush=True)
        # Funciones extra (playtime, backups, programador, estadísticas, etc.)
        self.extras = ExtrasManager(self) if ExtrasManager is not None else None

    # ----------------------------- estado ---------------------------------
    def _compose_state_locked(self) -> dict:
        logs = list(self._log_ring) + list(self._action_logs)
        logs.sort(key=lambda item: item.get("ts") or "")
        if len(logs) > self.max_logs:
            logs = logs[-self.max_logs:]
        meta = {
            "demo": False,
            "container": self.container,
            "error": self._meta_error,
            "restart": copy.deepcopy(self._restart) if self._restart else None,
            "worldOp": copy.deepcopy(self._world_op) if self._world_op else None,
            "profileOp": copy.deepcopy(self._profile_op) if self._profile_op else None,
            "softOp": copy.deepcopy(self._soft_op) if self._soft_op else None,
            "lastError": copy.deepcopy(self._last_error),
            "updatedAt": utc_now_iso(),
        }
        soft_state = copy.deepcopy(self._soft_state)
        soft_state["gatewayRunning"] = bool(self._gateway_runtime.get("running"))
        soft_state["gatewayListening"] = self._gateway_runtime.get("listening")
        soft_state["gatewayAlert"] = copy.deepcopy(self._gateway_alert)
        return {
            "server": copy.deepcopy(self._server_cache),
            "world": copy.deepcopy(self._world_cache),
            "players": [dict(player) for player in self._players],
            "ops": list(self._ops),
            "whitelist": {
                "enabled": bool(self._whitelist.get("enabled")),
                "names": list(self._whitelist.get("names") or []),
            },
            "worlds": {
                "activeId": self._worlds_active_id,
                "items": copy.deepcopy(self._worlds_items),
                "levelName": self._level_name,
            },
            "playit": copy.deepcopy(self._playit_state),
            "panel": self._compose_panel_access_locked(),
            "instances": self._compose_instances_locked(),
            "soft": soft_state,
            "healthCheck": copy.deepcopy(self._last_health_check),
            "ram": copy.deepcopy(self._ram_state),
            "swap": self.swap_state(),
            "watchdog": self._compose_watchdog_state_locked(),
            "logs": [dict(item) for item in logs],
            "meta": meta,
            "extras": self.extras.compose_state() if self.extras is not None else {},
        }

    def get_state(self) -> dict:
        with self._instances_lock:
            with self._state_lock:
                return self._compose_state_locked()

    def _add_action_log(self, level: str, text: str) -> None:
        with self._state_lock:
            self._action_logs.append({"ts": utc_now_iso(), "level": level, "text": text})

    # ------------------------- dirección visible del servidor -------------
    def _server_settings_path(self) -> str:
        return os.path.join(self.data_dir, WORLDS_STATE_SUBDIR, SERVER_SETTINGS_FILENAME)

    def _load_display_address(self) -> None:
        path = self._server_settings_path()
        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except FileNotFoundError:
            return
        except Exception as exc:
            print(f"[bloque-central] Aviso: no se pudo leer {path}: {exc}", flush=True)
            return
        if not isinstance(data, dict):
            return
        raw = str(data.get("serverAddress") or "").strip()
        if not raw:
            return
        try:
            normalized = normalize_server_address(raw)
        except ValueError as exc:
            print(f"[bloque-central] Aviso: dirección guardada inválida en {path}: {exc}", flush=True)
            return
        if normalized:
            self.address = normalized
            self._display_address_custom = True

    def set_server_address(self, raw) -> dict:
        """Cambia la dirección visible (barra superior, copiar IP y /status)."""
        try:
            normalized = normalize_server_address(raw)
        except ValueError as exc:
            raise ActionError(str(exc), 400)
        path = self._server_settings_path()
        with self._state_lock:
            effective = normalized or self._configured_address
            try:
                if normalized:
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    tmp = path + ".tmp"
                    with open(tmp, "w", encoding="utf-8") as handle:
                        json.dump({"version": 1, "serverAddress": normalized, "updatedAt": utc_now_iso()}, handle, ensure_ascii=False, indent=2)
                    os.replace(tmp, path)
                else:
                    try:
                        os.remove(path)
                    except FileNotFoundError:
                        pass
            except OSError as exc:
                raise ActionError(f"No se pudo guardar la dirección del servidor: {exc}", 500)
            self.address = effective
            self._display_address_custom = bool(normalized)
            self._server_cache["address"] = effective
            self._server_cache["addressDefault"] = self._configured_address
            self._server_cache["addressCustom"] = bool(normalized)
        self._add_action_log(
            "info",
            f"Dirección del servidor actualizada a {effective}." if normalized
            else f"Dirección del servidor restablecida a la del add-on ({effective}).",
        )
        return {
            "address": effective,
            "custom": bool(normalized),
            "defaultAddress": self._configured_address,
        }

    def _apply_restart_override_locked(self) -> None:
        if not self._restart or not self._restart.get("active"):
            return
        step = int(self._restart.get("step") or 0)
        if step in (0, 1):
            self._server_cache["state"] = "restarting"
        elif step in (2, 3):
            self._server_cache["state"] = "starting"

    def _set_restart_step(self, step: int) -> None:
        with self._state_lock:
            if self._restart and self._restart.get("active"):
                self._restart["step"] = int(step)
            self._apply_restart_override_locked()

    def _apply_world_override_locked(self) -> None:
        if not self._world_op or not self._world_op.get("active"):
            return
        # Borrar un mundo inactivo no detiene ni reinicia el servidor.
        if self._world_op.get("type") == "delete":
            return
        step = int(self._world_op.get("step") or 0)
        if step in (0, 1, 2):
            self._server_cache["state"] = "restarting"
        elif step in (3, 4):
            self._server_cache["state"] = "starting"

    def _set_world_step(self, step: int) -> None:
        with self._state_lock:
            if self._world_op and self._world_op.get("active"):
                self._world_op["step"] = int(step)
            self._apply_world_override_locked()

    def _apply_profile_override_locked(self) -> None:
        if not self._profile_op or not self._profile_op.get("active"):
            return
        step = int(self._profile_op.get("step") or 0)
        if step in (0, 1):
            self._server_cache["state"] = "restarting"
        elif step in (2, 3):
            self._server_cache["state"] = "starting"

    def _set_profile_step(self, step: int) -> None:
        with self._state_lock:
            if self._profile_op and self._profile_op.get("active"):
                self._profile_op["step"] = int(step)
            self._apply_profile_override_locked()

    # ----------------------------- Docker helpers -------------------------
    def _rcon_safe(self, command: str, timeout: float = 8.0):
        try:
            return self.docker.exec_run(self.container, ["rcon-cli", command], timeout=timeout)
        except DockerError:
            return None

    def _rcon_or_raise(self, command: str, timeout: float = 8.0) -> str:
        text = self._rcon_safe(command, timeout=timeout)
        if text is None:
            raise ActionError(
                "No se pudo ejecutar el comando por RCON. Revisa que el servidor esté en línea.",
                502,
            )
        return text

    def _chat_announce_command(self, message: str) -> str:
        """Comando tellraw para anuncios (evita el prefijo [Rcon] que añade /say)."""
        extras = getattr(self, "extras", None)
        if extras is not None:
            return extras.build_announce_command(message)
        if build_tellraw_command is not None:
            return build_tellraw_command("[Servidor]", message, "gold", "white")
        return f"say {message}"

    def _exec_safe(self, cmd: list[str], timeout: float = 8.0):
        try:
            return self.docker.exec_run(self.container, cmd, timeout=timeout)
        except DockerError:
            return None

    def _refresh_logs(self) -> None:
        initial = not self._log_initialized
        tail = 3000 if initial else 400
        try:
            raw = self.docker.logs(self.container, tail=tail)
        except DockerError:
            return
        entries = parse_docker_log_lines(raw)
        new_entries = []
        with self._state_lock:
            for entry in entries:
                key = f"{entry['ts']}|{entry['text']}"
                if key in self._seen_log_keys:
                    continue
                self._seen_log_keys.add(key)
                self._seen_log_order.append(key)
                self._log_ring.append(entry)
                new_entries.append(entry)
            while len(self._seen_log_order) > 6000:
                old = self._seen_log_order.popleft()
                self._seen_log_keys.discard(old)
            self._log_initialized = True
        extras = getattr(self, "extras", None)
        if extras is not None and new_entries:
            try:
                extras.process_log_entries(new_entries, initial=initial)
            except Exception as exc:  # pragma: no cover - defensivo
                print(f"[bloque-central] Aviso procesando logs para integraciones: {exc}", flush=True)

    def _refresh_files(self) -> None:
        self._files_ts = time.time()
        props = None
        props_text = self._exec_safe(["cat", "/data/server.properties"])
        if props_text is not None:
            props = parse_properties(props_text)
            if props:
                motd = decode_properties_text(props.get("motd", "")).strip() or "Minecraft Server"
                raw_level = (props.get("level-name") or "world").strip() or "world"
                level_name = raw_level if LEVEL_NAME_RE.match(raw_level) else "world"
                try:
                    server_port = int(str(props.get("server-port") or MINECRAFT_PORT).strip())
                except (TypeError, ValueError):
                    server_port = MINECRAFT_PORT
                if not (1024 <= server_port <= 65535):
                    server_port = MINECRAFT_PORT
                with self._state_lock:
                    self._server_cache["motd"] = motd
                    self._level_name = level_name
                    self._primary_port = server_port
                    self._world_cache["name"] = level_name
                    self._whitelist["enabled"] = (props.get("white-list", "false").strip().lower() == "true")
                    if "difficulty" in props and props["difficulty"].strip().lower() in DIFFICULTIES:
                        self._world_cache["difficulty"] = props["difficulty"].strip().lower()
                    try:
                        max_players = int(props.get("max-players") or 0)
                    except (TypeError, ValueError):
                        max_players = 0
                    if max_players > 0 and not self._players:
                        self._server_cache["maxPlayers"] = max_players
                    broadcast_rcon = str(props.get("broadcast-rcon-to-ops", "true")).strip().lower()
                    self._server_cache["broadcastRconToOps"] = broadcast_rcon != "false"

        # Icono del servidor (server-icon.png en la carpeta de datos).
        icon_url = None
        icon_path = os.path.join(self.data_dir, SERVER_ICON_FILENAME)
        try:
            if os.path.isfile(icon_path):
                icon_url = f"api/server-icon?v={os.stat(icon_path).st_mtime_ns}"
        except OSError:
            icon_url = None
        with self._state_lock:
            self._server_cache["iconUrl"] = icon_url

        # Conteo de mods/plugins para el estimador de RAM de secundarias.
        try:
            mods_count = len([n for n in os.listdir(os.path.join(self.data_dir, "mods")) if n.lower().endswith(".jar")])
        except OSError:
            mods_count = 0
        try:
            plugins_dir = os.path.join(self.data_dir, "plugins")
            plugins_count = 0
            for name in os.listdir(plugins_dir):
                if name.lower().endswith(".jar") and os.path.isfile(os.path.join(plugins_dir, name)):
                    plugins_count += 1
        except OSError:
            plugins_count = 0
        with self._state_lock:
            self._mods_count = mods_count
            self._plugins_count = plugins_count

        try:
            self._refresh_instances_meta()
        except Exception as exc:  # pragma: no cover - defensivo
            print(f"[bloque-central] Error leyendo instancias: {exc}", flush=True)

        ops_text = self._exec_safe(["cat", "/data/ops.json"])
        if ops_text is not None:
            try:
                data = json.loads(ops_text or "[]")
                names = []
                if isinstance(data, list):
                    for item in data:
                        if isinstance(item, dict) and isinstance(item.get("name"), str) and item["name"].strip():
                            names.append(item["name"].strip())
                with self._state_lock:
                    self._ops = names
            except Exception:
                pass

        wl_text = self._exec_safe(["cat", "/data/whitelist.json"])
        if wl_text is not None:
            try:
                data = json.loads(wl_text or "[]")
                names = []
                if isinstance(data, list):
                    for item in data:
                        if isinstance(item, dict) and isinstance(item.get("name"), str) and item["name"].strip():
                            names.append(item["name"].strip())
                with self._state_lock:
                    self._whitelist["names"] = names
            except Exception:
                pass

        # La lista de mundos se lee del contenedor, salvo mientras hay una
        # operación de mundos en curso (la controla el worker de la operación).
        if not (self._world_op and self._world_op.get("active")):
            try:
                self._refresh_worlds_meta()
            except Exception as exc:  # pragma: no cover - defensivo
                print(f"[bloque-central] Error leyendo mundos: {exc}", flush=True)

    def _parse_worlds_meta(self, text):
        try:
            data = json.loads(text or "")
        except Exception:
            return None
        if not isinstance(data, dict):
            return None
        raw_items = data.get("items")
        if not isinstance(raw_items, list):
            return None
        items = []
        seen = set()
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            world_id = str(item.get("id") or "").strip()
            name = str(item.get("name") or "").strip()
            if not WORLD_ID_RE.match(world_id) or not name or world_id in seen:
                continue
            seen.add(world_id)
            created = item.get("createdAt")
            played = item.get("lastPlayedAt")
            items.append({
                "id": world_id,
                "name": name[:64],
                "createdAt": created if isinstance(created, str) and created else None,
                "lastPlayedAt": played if isinstance(played, str) and played else None,
            })
        if not items:
            return None
        active_id = str(data.get("activeId") or "").strip()
        if active_id not in seen:
            active_id = items[0]["id"]
        return {"version": 1, "activeId": active_id, "items": items}

    def _default_worlds_meta(self) -> dict:
        return {
            "version": 1,
            "activeId": "principal",
            "items": [
                {
                    "id": "principal",
                    "name": "Mundo principal",
                    "createdAt": None,
                    "lastPlayedAt": None,
                }
            ],
        }

    def _worlds_meta_path(self) -> str:
        return os.path.join(self.data_dir, WORLDS_STATE_SUBDIR, WORLDS_META_FILENAME)

    def _worlds_storage_root(self) -> str:
        return os.path.join(self.data_dir, WORLDS_STORAGE_SUBDIR)

    def _write_worlds_meta_required(self, meta: dict) -> None:
        path = self._worlds_meta_path()
        tmp_path = path + ".tmp"
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(tmp_path, "w", encoding="utf-8") as handle:
                json.dump(meta, handle, ensure_ascii=False, indent=2)
            os.replace(tmp_path, path)
        except OSError as exc:
            raise RuntimeError(
                f"No se pudo guardar la lista de mundos en {path}: {exc}. "
                "Revisa la opción data_dir y el mapeo /share del add-on."
            ) from exc

    def _refresh_worlds_meta(self) -> dict:
        meta = None
        try:
            with open(self._worlds_meta_path(), "r", encoding="utf-8") as handle:
                meta = self._parse_worlds_meta(handle.read())
        except OSError:
            meta = None
        if meta is None:
            # Primera vez: el mundo que ya existe en la carpeta de datos pasa a
            # llamarse "Mundo principal" y se convierte en el mundo activo.
            meta = self._default_worlds_meta()
            try:
                self._write_worlds_meta_required(meta)
            except RuntimeError as exc:
                print(f"[bloque-central] Aviso: {exc}", flush=True)
        with self._state_lock:
            self._worlds_active_id = meta["activeId"]
            self._worlds_items = meta["items"]
        return meta

    def _data_owner(self):
        """UID/GID con el que corre el servidor de Minecraft dentro de su contenedor.

        El add-on corre como root, así que todo lo que crea o reescribe en /data
        (la misma carpeta que ve mc-server) queda propiedad de root y el servidor
        (uid 1000 en la imagen itzg) no puede escribir ahí: aparecen errores como
        «AccessDeniedException: ./world/session.lock» o
        «Can not write to file server.properties». Usamos como referencia el
        dueño de la carpeta de datos (o UID/GID del contenedor) para corregirlo.
        """
        if os.name != "posix" or not hasattr(os, "geteuid") or os.geteuid() != 0:
            return None
        cached = self._data_owner_ids
        if cached:
            return cached
        uid = gid = None
        try:
            st = os.stat(self.data_dir)
            if int(st.st_uid) != 0:
                uid, gid = int(st.st_uid), int(st.st_gid)
        except OSError:
            pass
        if uid is None:
            with self._state_lock:
                env = dict(self._primary_env)
            try:
                uid = int(str(env.get("UID") or "1000"))
            except (TypeError, ValueError):
                uid = 1000
            try:
                gid = int(str(env.get("GID") or str(uid)))
            except (TypeError, ValueError):
                gid = uid
        if uid == 0:
            uid = gid = 1000
        self._data_owner_ids = (uid, gid)
        return self._data_owner_ids

    def _fix_data_ownership(self, path: str, recursive: bool = False) -> int:
        """Corrige el propietario de un archivo/carpeta de /data para que mc-server pueda escribir."""
        if not path or not os.path.lexists(path):
            return 0
        owner = self._data_owner()
        if not owner:
            return 0
        try:
            changed, _failed = _chown_path(path, owner[0], owner[1], recursive=recursive)
        except Exception:
            return 0
        return changed

    def _ensure_accepts_transfers(self, properties_path: str) -> bool:
        """Activa accepts-transfers y deja server.properties propiedad del usuario de Minecraft."""
        changed = ensure_accepts_transfers(properties_path)
        self._fix_data_ownership(properties_path)
        return changed

    def repair_data_ownership(self) -> int:
        """Repara archivos/carpetas de /data que hayan quedado propiedad de root.

        Se ejecuta al iniciar el add-on para recuperar servidores que quedaron en
        bootloop por «AccessDeniedException: ./world/session.lock» o
        «Can not write to file server.properties».
        """
        owner = self._data_owner()
        if not owner:
            return 0
        uid, gid = owner
        total_changed = 0
        total_failed = 0

        def _fix(path: str, recursive: bool) -> None:
            nonlocal total_changed, total_failed
            if not path or not os.path.lexists(path):
                return
            try:
                changed, failed = _chown_path(path, uid, gid, recursive=recursive)
            except Exception:
                return
            total_changed += changed
            total_failed += failed

        def _repair_entry(path: str) -> None:
            try:
                st = os.lstat(path)
            except OSError:
                return
            if int(st.st_uid) == uid and int(st.st_gid) == gid:
                return
            _fix(path, recursive=os.path.isdir(path) and not os.path.islink(path))

        def _repair_data_root(data_root: str) -> None:
            if not os.path.isdir(data_root):
                return
            try:
                st = os.lstat(data_root)
            except OSError:
                return
            if int(st.st_uid) != uid or int(st.st_gid) != gid:
                _fix(data_root, recursive=False)
            try:
                children = os.listdir(data_root)
            except OSError:
                children = []
            for child in children:
                if child == WORLDS_STATE_SUBDIR:
                    continue
                _repair_entry(os.path.join(data_root, child))

        # 1) Carpeta de datos principal: server.properties, bukkit.yml, spigot.yml,
        #    world, world_nether, world_the_end, mods, plugins…
        _repair_data_root(self.data_dir)

        # 2) Mundos guardados en bloque-central/worlds (por si quedaron de root).
        storage_root = self._worlds_storage_root()
        if os.path.isdir(storage_root):
            try:
                world_ids = os.listdir(storage_root)
            except OSError:
                world_ids = []
            for world_id in world_ids:
                world_dir = os.path.join(storage_root, world_id)
                if os.path.isdir(world_dir):
                    _repair_data_root(world_dir)

        # 3) Instancias secundarias (copias hechas por el add-on como root).
        instances_root = self._instances_base_dir()
        if os.path.isdir(instances_root):
            try:
                instance_ids = os.listdir(instances_root)
            except OSError:
                instance_ids = []
            for instance_id in instance_ids:
                data_root = os.path.join(instances_root, instance_id, "data")
                if os.path.isdir(data_root):
                    _repair_data_root(data_root)

        if total_failed:
            print(
                f"[bloque-central] Aviso: no se pudo cambiar el propietario de {total_failed} archivo(s) "
                f"en {self.data_dir} (revisa los permisos de la carpeta compartida).",
                flush=True,
            )
        return total_changed

    def _backup_datapack_target(self, target: str, label: str) -> None:
        try:
            backups = os.path.join(self.data_dir, "bloque-central", "datapack-backups")
            os.makedirs(backups, exist_ok=True)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
            dest = os.path.join(backups, f"{stamp}-{label}-{os.path.basename(target)}")
            if os.path.isdir(target):
                shutil.copytree(target, dest)
            elif os.path.isfile(target):
                shutil.copy2(target, dest)
        except OSError:
            pass

    def _remove_path(self, path: str) -> None:
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path)
        elif os.path.lexists(path):
            os.remove(path)

    def _park_active_world(self, world_id: str, level_name: str) -> None:
        """Mueve las carpetas del mundo activo al almacén (mismo sistema de archivos)."""
        storage = os.path.join(self._worlds_storage_root(), world_id)
        try:
            os.makedirs(self._worlds_storage_root(), exist_ok=True)
            self._remove_path(storage)
            os.makedirs(storage, exist_ok=True)
            for folder in _world_folders(level_name):
                src = os.path.join(self.data_dir, folder)
                dst = os.path.join(storage, folder)
                if os.path.isdir(src):
                    self._remove_path(dst)
                    os.rename(src, dst)
        except OSError as exc:
            raise RuntimeError(f"No se pudo guardar el mundo actual: {exc}") from exc

    def _activate_stored_world(self, world_id: str, level_name: str) -> None:
        """Coloca en la carpeta de datos las carpetas de un mundo guardado."""
        storage = os.path.join(self._worlds_storage_root(), world_id)
        folders = _world_folders(level_name)
        main_folder = folders[0]
        if not os.path.isdir(os.path.join(storage, main_folder)):
            raise RuntimeError(
                "No se encontró la carpeta del mundo seleccionado en el almacén."
            )
        try:
            for folder in folders:
                src = os.path.join(storage, folder)
                dst = os.path.join(self.data_dir, folder)
                if os.path.isdir(src):
                    self._remove_path(dst)
                    os.rename(src, dst)
                    self._fix_data_ownership(dst, recursive=True)
            shutil.rmtree(storage, ignore_errors=True)
        except OSError as exc:
            raise RuntimeError(f"No se pudo activar el mundo seleccionado: {exc}") from exc

    def _refresh_version(self, env: dict) -> None:
        self._version_ts = time.time()
        output = self._rcon_safe("version", timeout=15.0) or ""
        with self._state_lock:
            env_type = env.get("TYPE", "")
            candidate, full = parse_version(output, env_type)
            if not full:
                env_version = str(env.get("VERSION") or "").strip()
                if env_version and env_version.upper() not in ("LATEST", "SNAPSHOT", "RELEASE"):
                    candidate = f"{candidate} {env_version}"
            if candidate:
                self._version_cache = candidate
                self._server_cache["version"] = candidate
            self._version_full = full

    def _refresh_logs_safe(self) -> None:
        try:
            self._refresh_logs()
        except Exception as exc:  # pragma: no cover - defensivo
            print(f"[bloque-central] Error leyendo logs: {exc}", flush=True)

    def refresh_state(self, force_files: bool = False) -> None:
        with self._refresh_lock:
            now = time.time()
            inspect = None
            error = None
            try:
                inspect = self.docker.inspect(self.container)
            except DockerError as exc:
                error = str(exc)

            if inspect is None:
                with self._state_lock:
                    self._meta_error = error or "No se pudo inspeccionar el contenedor."
                    self._running = False
                    self._server_cache["state"] = "offline"
                    self._server_cache["uptimeSeconds"] = 0
                    self._server_cache["tps"] = None
                    self._server_cache["cpu"] = 0
                    self._server_cache["ramUsed"] = 0.0
                    self._players = []
                    self._sessions = {}
                    self._apply_restart_override_locked()
                    self._apply_world_override_locked()
                    self._apply_profile_override_locked()
                self._refresh_logs_safe()
                return

            state = inspect.get("State") or {}
            running = bool(state.get("Running"))
            health = str(((state.get("Health") or {}).get("Status")) or "").lower()
            env = parse_env(inspect)
            started_at = parse_docker_ts(state.get("StartedAt") or "") if running else None
            uptime = max(0, int(time.time() - started_at.timestamp())) if started_at else 0
            memory_gb = parse_memory_gb(inspect)
            host_data_dir = None
            for mount in inspect.get("Mounts") or []:
                if isinstance(mount, dict) and mount.get("Destination") == "/data" and mount.get("Source"):
                    host_data_dir = str(mount.get("Source"))
                    break
            container_ips: set[str] = set()
            try:
                networks = ((inspect.get("NetworkSettings") or {}).get("Networks") or {})
                for network in networks.values():
                    ip = str((network or {}).get("IPAddress") or "").strip()
                    if ip:
                        container_ips.add(ip.lower())
            except Exception:
                container_ips = set()
            container_names: set[str] = set()
            for value in (inspect.get("Id"), (inspect.get("Config") or {}).get("Hostname"), self.container):
                text = str(value or "").strip().lower()
                if text:
                    container_names.add(text)
                    if len(text) >= 12:
                        container_names.add(text[:12])
            with self._state_lock:
                self._primary_env = dict(env)
                self._primary_image = str(((inspect.get("Config") or {}).get("Image")) or self._primary_image)
                self._detected_primary_memory_gb = memory_gb
                self._primary_container_ips = container_ips
                self._primary_container_names = container_names
                if host_data_dir:
                    self._primary_host_data_dir = host_data_dir

            with self._state_lock:
                self._running = running
                self._server_cache["name"] = self.container
                self._server_cache["address"] = self.address
                self._server_cache["memory"] = memory_gb

            if not running:
                with self._state_lock:
                    self._meta_error = None
                    self._server_cache["state"] = "offline"
                    self._server_cache["uptimeSeconds"] = 0
                    self._server_cache["tps"] = None
                    self._server_cache["cpu"] = 0
                    self._server_cache["ramUsed"] = 0.0
                    self._players = []
                    self._sessions = {}
                    self._apply_restart_override_locked()
                    self._apply_world_override_locked()
                    self._apply_profile_override_locked()
                if self.extras is not None:
                    try:
                        self.extras.observe_online([], now)
                    except Exception:
                        pass
                self._refresh_logs_safe()
                return

            self._refresh_logs_safe()

            if force_files or self._files_ts == 0.0 or now - self._files_ts > 20.0:
                try:
                    self._refresh_files()
                except Exception as exc:  # pragma: no cover - defensivo
                    print(f"[bloque-central] Error leyendo archivos: {exc}", flush=True)

            # La versión se consulta un poco después de arrancar y luego muy de vez.
            version_due = (
                (self._version_ts == 0.0 and now - self._started_at > 3.0)
                or (self._version_ts > 0.0 and now - self._version_ts > (600.0 if self._version_full else 20.0))
            )
            if version_due:
                try:
                    self._refresh_version(env)
                except Exception:
                    pass

            rcon_ok = False
            list_text = self._rcon_safe("list")
            if list_text is not None:
                parsed_list = parse_player_list(list_text)
                if parsed_list is not None:
                    rcon_ok = True
                    _count, max_players, names = parsed_list
                    now_ts = time.time()
                    with self._state_lock:
                        new_sessions = {}
                        for name in names:
                            if name in self._sessions:
                                new_sessions[name] = self._sessions[name]
                            else:
                                new_sessions[name] = now_ts
                        self._sessions = new_sessions
                        self._players = [
                            {
                                "name": name,
                                "ping": None,
                                "sessionSeconds": max(0, int(now_ts - new_sessions[name])),
                            }
                            for name in names
                        ]
                        if max_players > 0:
                            self._server_cache["maxPlayers"] = max_players
                    if self.extras is not None:
                        try:
                            self.extras.observe_online(names, now_ts)
                        except Exception:
                            pass

            if rcon_ok:
                # TPS cada 4 s (Paper) y hora/dificultad cada 10 s: suficiente para
                # el panel y reduce las conexiones RCON (cada `rcon-cli` genera ruido).
                # En Forge/Vanilla el comando `tps` no existe: se reintenta cada 60 s
                # y el panel muestra "—" / "Sin datos".
                tps_interval = 4.0 if self._tps_supported else 60.0
                if self._tps_ts == 0.0 or now - self._tps_ts > tps_interval:
                    tps_text = self._rcon_safe("tps")
                    tps_value = parse_tps(tps_text) if tps_text is not None else None
                    self._tps_supported = tps_value is not None
                    with self._state_lock:
                        self._server_cache["tps"] = round(tps_value, 2) if tps_value is not None else None
                    self._tps_ts = now

                if self._world_query_ts == 0.0 or now - self._world_query_ts > 10.0:
                    # Formato moderno: `time query day` -> "... at N tick(s)".
                    # Formato antiguo (Forge/Vanilla <= 1.20): `time query daytime` -> "The time is N".
                    ticks = None
                    timeline_text = self._rcon_safe("time query day")
                    if timeline_text is not None:
                        ticks = parse_ticks(timeline_text)
                    if ticks is None:
                        legacy_text = self._rcon_safe("time query daytime")
                        if legacy_text is not None:
                            ticks = parse_legacy_ticks(legacy_text)
                    diff_text = self._rcon_safe("difficulty")
                    difficulty = parse_difficulty(diff_text) if diff_text is not None else None
                    with self._state_lock:
                        if ticks is not None:
                            clock, preset = ticks_to_clock_and_preset(ticks)
                            self._world_cache["clock"] = clock
                            self._world_cache["time"] = preset
                        if difficulty:
                            self._world_cache["difficulty"] = difficulty
                    self._world_query_ts = now
            else:
                with self._state_lock:
                    self._server_cache["tps"] = None

            with self._state_lock:
                self._meta_error = None
                if rcon_ok:
                    base_state = "online"
                elif health == "starting" or uptime < 120:
                    base_state = "starting"
                else:
                    base_state = "offline"
                    self._meta_error = "El servidor está arrancado pero RCON no responde."
                self._server_cache["state"] = base_state
                self._server_cache["uptimeSeconds"] = uptime
                self._server_cache["cpu"] = int(round(self._stats_cache["cpu"])) if rcon_ok else 0
                self._server_cache["ramUsed"] = round(float(self._stats_cache["ram"]), 2) if rcon_ok else 0.0
                self._apply_restart_override_locked()
                self._apply_world_override_locked()
                self._apply_profile_override_locked()

    def _refresh_after_action(self, force_files: bool = False) -> None:
        try:
            self.refresh_state(force_files=force_files)
        except Exception as exc:  # pragma: no cover - defensivo
            print(f"[bloque-central] Error refrescando tras acción: {exc}", flush=True)

    # ----------------------------- validaciones ---------------------------
    def _assert_no_active_ops(self) -> None:
        with self._state_lock:
            restart = self._restart
            if restart and restart.get("active"):
                raise ActionError("Hay un reinicio en curso. Espera a que termine.", 409)
            world_op = self._world_op
            if world_op and world_op.get("active"):
                raise ActionError("Hay una operación de mundos en curso. Espera a que termine.", 409)
            profile_op = self._profile_op
            if profile_op and profile_op.get("active"):
                raise ActionError("Hay una actualización del perfil en curso. Espera a que termine.", 409)
            soft_op = self._soft_op
            if soft_op and soft_op.get("active"):
                raise ActionError("Hay un apagado suave o una devolución en curso. Espera a que termine.", 409)

    def _assert_ready(self) -> None:
        self._assert_no_active_ops()
        with self._state_lock:
            if self._server_cache.get("state") != "online":
                raise ActionError("El servidor no está en línea en este momento.", 409)

    # ----------------------------- acciones -------------------------------
    def action_set_time(self, preset) -> dict:
        preset = str(preset or "").strip().lower()
        if preset not in TIME_PRESETS:
            raise ActionError("Hora del mundo no válida.")
        with self._action_lock:
            self._assert_ready()
            self._rcon_or_raise(f"time set {preset}")
            self._add_action_log("rcon", f"time set {preset}")
            self._add_action_log("info", f"Hora del mundo cambiada a {preset}.")
            with self._state_lock:
                self._world_cache["time"] = preset
                self._world_cache["clock"] = TIME_CLOCKS[preset]
            self._world_query_ts = time.time()
            self._refresh_after_action()
        return {}

    def action_set_difficulty(self, level) -> dict:
        level = str(level or "").strip().lower()
        if level not in DIFFICULTIES:
            raise ActionError("Dificultad no válida.")
        with self._action_lock:
            self._assert_ready()
            self._rcon_or_raise(f"difficulty {level}")
            self._add_action_log("rcon", f"difficulty {level}")
            self._add_action_log("info", f"Dificultad cambiada a {level}.")
            with self._state_lock:
                self._world_cache["difficulty"] = level
            self._world_query_ts = time.time()
            self._refresh_after_action()
        return {}

    def action_set_weather(self, kind) -> dict:
        kind = str(kind or "").strip().lower()
        if kind not in WEATHERS:
            raise ActionError("Clima no válido.")
        with self._action_lock:
            self._assert_ready()
            self._rcon_or_raise(f"weather {kind}")
            self._add_action_log("rcon", f"weather {kind}")
            self._add_action_log("info", f"Clima cambiado a {kind}.")
            with self._state_lock:
                self._world_cache["weather"] = kind
            self._refresh_after_action()
        return {}

    def action_op(self, raw_name) -> dict:
        with self._action_lock:
            self._assert_ready()
            name = clean_player_name(raw_name)
            existing = next((item for item in self._ops if item.lower() == name.lower()), None)
            if existing:
                raise ActionError(f"{existing} ya es administrador (OP).", 409)
            online = next((p["name"] for p in self._players if p["name"].lower() == name.lower()), None)
            final = online or name
            self._rcon_or_raise(f"op {final}")
            self._add_action_log("rcon", f"op {final}")
            self._add_action_log("ok", f"{final} ahora es administrador (OP).")
            with self._state_lock:
                if not any(item.lower() == final.lower() for item in self._ops):
                    self._ops.append(final)
            self._refresh_after_action(force_files=True)
            return {"name": final}

    def action_deop(self, raw_name) -> dict:
        with self._action_lock:
            self._assert_ready()
            name = str(raw_name if raw_name is not None else "").strip()
            existing = next((item for item in self._ops if item.lower() == name.lower()), None)
            if not existing:
                raise ActionError(f"{name or 'Ese jugador'} no es administrador.", 409)
            self._rcon_or_raise(f"deop {existing}")
            self._add_action_log("rcon", f"deop {existing}")
            self._add_action_log("info", f"Se quitó el OP a {existing}.")
            with self._state_lock:
                self._ops = [item for item in self._ops if item.lower() != existing.lower()]
            self._refresh_after_action(force_files=True)
            return {"name": existing}

    def action_set_whitelist(self, enabled) -> dict:
        next_value = bool(enabled)
        with self._action_lock:
            self._assert_ready()
            self._rcon_or_raise(f"whitelist {'on' if next_value else 'off'}")
            self._add_action_log("rcon", f"whitelist {'on' if next_value else 'off'}")
            self._add_action_log("info", f"Lista blanca {'activada' if next_value else 'desactivada'}.")
            with self._state_lock:
                self._whitelist["enabled"] = next_value
            self._refresh_after_action(force_files=True)
        return {}

    def action_whitelist_add(self, raw_name) -> dict:
        with self._action_lock:
            self._assert_ready()
            name = clean_player_name(raw_name)
            existing = next((item for item in self._whitelist["names"] if item.lower() == name.lower()), None)
            if existing:
                raise ActionError(f"{existing} ya está en la lista blanca.", 409)
            online = next((p["name"] for p in self._players if p["name"].lower() == name.lower()), None)
            final = online or name
            self._rcon_or_raise(f"whitelist add {final}")
            self._add_action_log("rcon", f"whitelist add {final}")
            self._add_action_log("info", f"{final} añadido a la lista blanca.")
            with self._state_lock:
                if not any(item.lower() == final.lower() for item in self._whitelist["names"]):
                    self._whitelist["names"].append(final)
            self._refresh_after_action(force_files=True)
            return {"name": final}

    def action_whitelist_remove(self, raw_name) -> dict:
        with self._action_lock:
            self._assert_ready()
            name = str(raw_name if raw_name is not None else "").strip()
            existing = next((item for item in self._whitelist["names"] if item.lower() == name.lower()), None)
            if not existing:
                raise ActionError(f"{name or 'Ese jugador'} no está en la lista blanca.", 409)
            self._rcon_or_raise(f"whitelist remove {existing}")
            self._add_action_log("rcon", f"whitelist remove {existing}")
            self._add_action_log("info", f"{existing} eliminado de la lista blanca.")
            with self._state_lock:
                self._whitelist["names"] = [
                    item for item in self._whitelist["names"] if item.lower() != existing.lower()
                ]
            self._refresh_after_action(force_files=True)
            return {"name": existing}

    def action_save_world(self) -> dict:
        with self._action_lock:
            self._assert_ready()
            self._rcon_or_raise("save-all", timeout=12.0)
            self._add_action_log("rcon", "save-all")
            self._add_action_log("ok", "Mundo guardado correctamente.")
            self._refresh_after_action()
        return {}

    def action_announce(self, raw_message, raw_subtitle=None, raw_mode="chat", raw_times=None) -> dict:
        mode = str(raw_mode if raw_mode is not None else "chat").strip().lower() or "chat"
        if mode not in ("chat", "title"):
            raise ActionError("Modo de anuncio no válido.", 400)
        if mode == "title":
            title = normalize_title_text(raw_message)
            subtitle = normalize_subtitle_text(raw_subtitle)
            times = parse_title_times(raw_times)
            times_cmd = (
                f"title @a times {times['fadeInTicks']} {times['stayTicks']} {times['fadeOutTicks']}"
            )
            with self._action_lock:
                self._assert_ready()
                self._rcon_or_raise(times_cmd)
                self._add_action_log("rcon", times_cmd)
                if subtitle:
                    subtitle_json = json.dumps({"text": subtitle}, ensure_ascii=False)
                    subtitle_cmd = f"title @a subtitle {subtitle_json}"
                    self._rcon_or_raise(subtitle_cmd)
                    self._add_action_log("rcon", subtitle_cmd)
                title_json = json.dumps({"text": title}, ensure_ascii=False)
                title_cmd = f"title @a title {title_json}"
                self._rcon_or_raise(title_cmd)
                self._add_action_log("rcon", title_cmd)
                label = f"{title} — {subtitle}" if subtitle else title
                self._add_action_log("chat", f"Pantalla completa: {label}")
                self._add_action_log("ok", "Anuncio a pantalla completa enviado a todos los jugadores.")
                self._refresh_after_action()
            return {"mode": "title", "title": title, "subtitle": subtitle, "times": times}
        message = normalize_message(raw_message)
        with self._action_lock:
            self._assert_ready()
            announce_cmd = self._chat_announce_command(message)
            self._rcon_or_raise(announce_cmd)
            self._add_action_log("rcon", announce_cmd)
            self._add_action_log("chat", f"Anuncio: {message}")
            self._add_action_log("ok", "Anuncio enviado a todos los jugadores.")
            self._refresh_after_action()
        return {"mode": "chat", "message": message}

    def action_run_command(self, raw, allow_any: bool = False) -> dict:
        """Consola: allowlist para moderadores; los administradores pueden ejecutar cualquier comando.

        Nunca lanza ActionError: devuelve {ok, error?}.
        """
        cmd = re.sub(r"\s+", " ", str(raw if raw is not None else "").strip())
        if not cmd:
            self._add_action_log("error", "Escribe un comando.")
            self._refresh_after_action()
            return {"ok": False, "error": "Escribe un comando."}

        self._add_action_log("input", f"> {cmd}")
        permissions_changed = False
        try:
            with self._action_lock:
                self._assert_ready()
                parts = cmd.split(" ")
                head = parts[0].lower()
                rest = parts[1:]
                arg = " ".join(rest)

                if head == "list" and not rest:
                    text = self._rcon_or_raise("list")
                    parsed = parse_player_list(text)
                    if parsed is not None:
                        count, max_players, names = parsed
                        output = f"There are {count} of a max of {max_players} players online: {', '.join(names)}"
                    else:
                        output = strip_ansi(text).strip()
                    self._add_action_log("rcon", "list")
                    self._add_action_log("out", output)
                    self._refresh_after_action()
                    return {"ok": True, "output": output}

                if head == "tps" and not rest:
                    text = self._rcon_or_raise("tps")
                    output = " ".join(strip_ansi(text).split()) or "TPS no disponible."
                    self._add_action_log("rcon", "tps")
                    self._add_action_log("out", output)
                    self._refresh_after_action()
                    return {"ok": True, "output": output}

                if head == "save-all" and not rest:
                    self._rcon_or_raise("save-all", timeout=12.0)
                    self._add_action_log("rcon", "save-all")
                    self._add_action_log("ok", "Mundo guardado correctamente.")
                    self._add_action_log("out", "Saved the game")
                    self._refresh_after_action()
                    return {"ok": True, "output": "Saved the game"}

                if head == "time" and len(rest) == 2 and rest[0].lower() == "set" and rest[1].lower() in TIME_PRESETS:
                    preset = rest[1].lower()
                    self._rcon_or_raise(f"time set {preset}")
                    self._add_action_log("rcon", f"time set {preset}")
                    self._add_action_log("info", f"Hora del mundo cambiada a {preset}.")
                    self._add_action_log("out", f"Set the time to {preset}")
                    with self._state_lock:
                        self._world_cache["time"] = preset
                        self._world_cache["clock"] = TIME_CLOCKS[preset]
                    self._world_query_ts = time.time()
                    self._refresh_after_action()
                    return {"ok": True, "output": f"Set the time to {preset}"}

                if head == "difficulty" and len(rest) == 1 and rest[0].lower() in DIFFICULTIES:
                    level = rest[0].lower()
                    self._rcon_or_raise(f"difficulty {level}")
                    self._add_action_log("rcon", f"difficulty {level}")
                    self._add_action_log("info", f"Dificultad cambiada a {level}.")
                    self._add_action_log("out", f"The difficulty has been set to {level}")
                    with self._state_lock:
                        self._world_cache["difficulty"] = level
                    self._world_query_ts = time.time()
                    self._refresh_after_action()
                    return {"ok": True, "output": f"The difficulty has been set to {level}"}

                if head == "weather" and len(rest) == 1 and rest[0].lower() in WEATHERS:
                    kind = rest[0].lower()
                    self._rcon_or_raise(f"weather {kind}")
                    self._add_action_log("rcon", f"weather {kind}")
                    self._add_action_log("info", f"Clima cambiado a {kind}.")
                    self._add_action_log("out", f"Set the weather to {kind}")
                    with self._state_lock:
                        self._world_cache["weather"] = kind
                    self._refresh_after_action()
                    return {"ok": True, "output": f"Set the weather to {kind}"}

                if head == "say" and arg:
                    message = normalize_message(arg)
                    announce_cmd = self._chat_announce_command(message)
                    self._rcon_or_raise(announce_cmd)
                    self._add_action_log("rcon", announce_cmd)
                    self._add_action_log("chat", f"Anuncio: {message}")
                    self._add_action_log("ok", "Anuncio enviado a todos los jugadores.")
                    self._refresh_after_action()
                    return {"ok": True, "output": "Mensaje anunciado en el chat."}

                if head == "op":
                    if len(rest) != 1:
                        raise ActionError("Uso: op <jugador>")
                    name = clean_player_name(rest[0])
                    existing = next((item for item in self._ops if item.lower() == name.lower()), None)
                    if existing:
                        raise ActionError(f"{existing} ya es administrador (OP).")
                    online = next((p["name"] for p in self._players if p["name"].lower() == name.lower()), None)
                    final = online or name
                    self._rcon_or_raise(f"op {final}")
                    self._add_action_log("rcon", f"op {final}")
                    self._add_action_log("ok", f"{final} ahora es administrador (OP).")
                    with self._state_lock:
                        if not any(item.lower() == final.lower() for item in self._ops):
                            self._ops.append(final)
                    permissions_changed = True
                    self._refresh_after_action(force_files=True)
                    return {"ok": True, "output": f"{final} ahora es OP."}

                if head == "deop":
                    if len(rest) != 1:
                        raise ActionError("Uso: deop <jugador>")
                    name = rest[0].strip()
                    existing = next((item for item in self._ops if item.lower() == name.lower()), None)
                    if not existing:
                        raise ActionError(f"{name or 'Ese jugador'} no es administrador.")
                    self._rcon_or_raise(f"deop {existing}")
                    self._add_action_log("rcon", f"deop {existing}")
                    self._add_action_log("info", f"Se quitó el OP a {existing}.")
                    with self._state_lock:
                        self._ops = [item for item in self._ops if item.lower() != existing.lower()]
                    permissions_changed = True
                    self._refresh_after_action(force_files=True)
                    return {"ok": True, "output": f"{existing} ya no es OP."}

                if head == "whitelist":
                    sub = rest[0].lower() if rest else ""
                    if sub in ("on", "off") and len(rest) == 1:
                        enabled = sub == "on"
                        self._rcon_or_raise(f"whitelist {sub}")
                        self._add_action_log("rcon", f"whitelist {sub}")
                        self._add_action_log("info", f"Lista blanca {'activada' if enabled else 'desactivada'}.")
                        self._add_action_log("out", f"Whitelist is now {'on' if enabled else 'off'}.")
                        with self._state_lock:
                            self._whitelist["enabled"] = enabled
                        permissions_changed = True
                        self._refresh_after_action(force_files=True)
                        return {"ok": True, "output": f"Whitelist {'on' if enabled else 'off'}"}
                    if sub == "add" and len(rest) == 2:
                        name = clean_player_name(rest[1])
                        existing = next((item for item in self._whitelist["names"] if item.lower() == name.lower()), None)
                        if existing:
                            raise ActionError(f"{existing} ya está en la lista blanca.")
                        online = next((p["name"] for p in self._players if p["name"].lower() == name.lower()), None)
                        final = online or name
                        self._rcon_or_raise(f"whitelist add {final}")
                        self._add_action_log("rcon", f"whitelist add {final}")
                        self._add_action_log("info", f"{final} añadido a la lista blanca.")
                        self._add_action_log("out", f"Added {final} to the whitelist")
                        with self._state_lock:
                            if not any(item.lower() == final.lower() for item in self._whitelist["names"]):
                                self._whitelist["names"].append(final)
                        permissions_changed = True
                        self._refresh_after_action(force_files=True)
                        return {"ok": True, "output": f"{final} añadido a la lista blanca."}
                    if sub == "remove" and len(rest) == 2:
                        name = rest[1].strip()
                        existing = next((item for item in self._whitelist["names"] if item.lower() == name.lower()), None)
                        if not existing:
                            raise ActionError(f"{name or 'Ese jugador'} no está en la lista blanca.")
                        self._rcon_or_raise(f"whitelist remove {existing}")
                        self._add_action_log("rcon", f"whitelist remove {existing}")
                        self._add_action_log("info", f"{existing} eliminado de la lista blanca.")
                        self._add_action_log("out", f"Removed {existing} from the whitelist")
                        with self._state_lock:
                            self._whitelist["names"] = [
                                item for item in self._whitelist["names"] if item.lower() != existing.lower()
                            ]
                        permissions_changed = True
                        self._refresh_after_action(force_files=True)
                        return {"ok": True, "output": f"{existing} eliminado de la lista blanca."}
                    if not allow_any:
                        raise ActionError("Uso: whitelist on|off|add <jugador>|remove <jugador>")

                if allow_any:
                    if len(cmd) > 4000:
                        raise ActionError("El comando es demasiado largo (máximo 4000 caracteres).")
                    self._add_action_log("rcon", cmd)
                    text = self._rcon_safe(cmd, timeout=15.0)
                    if text is None:
                        if head in ("stop", "restart"):
                            output = (
                                "Comando enviado: el servidor se está deteniendo."
                                if head == "stop"
                                else "Comando enviado: el servidor se está reiniciando."
                            )
                            self._add_action_log("info", output)
                            self._add_action_log("out", output)
                            self._world_query_ts = 0.0
                            self._refresh_after_action()
                            return {"ok": True, "output": output}
                        raise ActionError("No se pudo ejecutar el comando por RCON. Revisa que el servidor esté en línea.")
                    output = strip_ansi(text).strip()
                    self._add_action_log("out", output or "(sin salida)")
                    self._world_query_ts = 0.0
                    self._refresh_after_action(force_files=True)
                    return {"ok": True, "output": output}

                raise ActionError(
                    "Comando no permitido desde el panel. Prueba con: list, tps, save-all, "
                    "time set …, difficulty …, weather …, say …, op …, deop … o whitelist …"
                )
        except ActionError as exc:
            message = str(exc)
            self._add_action_log("error", message)
            self._refresh_after_action(force_files=permissions_changed)
            return {"ok": False, "error": message}
        except Exception as exc:  # pragma: no cover - defensivo
            message = f"Error inesperado ejecutando el comando: {exc}"
            self._add_action_log("error", message)
            self._refresh_after_action(force_files=permissions_changed)
            return {"ok": False, "error": message}

    # ----------------------------- reinicio -------------------------------
    def start_restart(self) -> None:
        with self._action_lock:
            with self._state_lock:
                if self._restart and self._restart.get("active"):
                    raise ActionError("Ya hay un reinicio en curso.", 409)
                if self._world_op and self._world_op.get("active"):
                    raise ActionError("Hay una operación de mundos en curso. Espera a que termine.", 409)
                if self._profile_op and self._profile_op.get("active"):
                    raise ActionError("Hay una actualización del perfil en curso. Espera a que termine.", 409)
                if self._soft_op and self._soft_op.get("active"):
                    raise ActionError("Hay un apagado suave o una devolución en curso. Espera a que termine.", 409)
                if self._server_cache.get("state") != "online":
                    raise ActionError("El servidor no está en línea en este momento.", 409)
                self._restart = {"active": True, "step": 0, "done": False, "error": None}
                self._apply_restart_override_locked()
            self._add_action_log("rcon", "save-all")
            self._add_action_log("warn", "Reinicio solicitado desde el panel. Guardando mundo…")
            threading.Thread(target=self._restart_worker, name="mc-restart", daemon=True).start()

    def _wait_container_running(self, expected: bool, timeout: float) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline and not self._stop_event.is_set():
            try:
                inspect = self.docker.inspect(self.container)
                running = bool(((inspect.get("State") or {}).get("Running")))
            except DockerError:
                running = None
            if running is expected:
                return True
            time.sleep(0.35)
        return False

    def _restart_worker(self) -> None:
        current_step = 0
        try:
            # Paso 0: guardar mundo
            current_step = 0
            self._set_restart_step(0)
            try:
                self._rcon_or_raise("save-all", timeout=12.0)
            except ActionError:
                pass  # si falla, el stop de abajo fallará y se reportará el error
            time.sleep(0.5)
            self.refresh_state()

            # Paso 1: detener por RCON
            current_step = 1
            self._set_restart_step(1)
            self._add_action_log("rcon", "stop")
            try:
                self._rcon_safe("stop", timeout=8.0)
            except Exception:
                pass
            self._add_action_log("info", "Servidor detenido. Reiniciando contenedor mc-server…")
            if not self._wait_container_running(False, timeout=25.0):
                raise RuntimeError("El servidor no se detuvo a tiempo.")
            self.refresh_state()

            # Paso 2: esperar a que Docker lo levante (o levantarlo nosotros)
            current_step = 2
            self._set_restart_step(2)
            started = self._wait_container_running(True, timeout=10.0)
            if not started:
                try:
                    self.docker.start(self.container)
                except DockerError:
                    pass
                started = self._wait_container_running(True, timeout=35.0)
            if not started:
                raise RuntimeError("El contenedor mc-server no volvió a iniciarse.")
            self._add_action_log("info", "Contenedor mc-server iniciado. Cargando el servidor…")
            self.refresh_state()

            # Paso 3: esperar a que RCON responda
            current_step = 3
            self._set_restart_step(3)
            ready = False
            deadline = time.time() + RCON_READY_TIMEOUT
            while time.time() < deadline and not self._stop_event.is_set():
                text = self._rcon_safe("list", timeout=4.0)
                if text is not None and parse_player_list(text) is not None:
                    ready = True
                    break
                self.refresh_state()
                time.sleep(1.5)
            if not ready:
                raise RuntimeError("El servidor no respondió por RCON después de iniciar.")
            self.refresh_state()

            with self._state_lock:
                self._restart = {"active": False, "step": 4, "done": True, "error": None}
            self._clear_last_error()
            self.refresh_state()
        except Exception as exc:
            message = str(exc) or "Error inesperado durante el reinicio."
            with self._state_lock:
                self._restart = {
                    "active": False,
                    "step": current_step,
                    "done": True,
                    "error": message,
                }
            self._add_action_log("error", f"No se pudo reiniciar: {message}")
            self._set_last_error("restart", message, "Reinicio del servidor")
            try:
                self.refresh_state()
            except Exception:
                pass

    # ----------------------------- varios mundos --------------------------
    def _safe_level_name(self) -> str:
        with self._state_lock:
            level = self._level_name or "world"
        return level if LEVEL_NAME_RE.match(level) else "world"

    def _get_restart_policy(self) -> str:
        try:
            inspect = self.docker.inspect(self.container)
            policy = (((inspect.get("HostConfig") or {}).get("RestartPolicy") or {}).get("Name")) or "no"
            return str(policy)
        except DockerError:
            return "no"

    def _update_restart_policy(self, policy: str) -> None:
        try:
            self.docker.update_restart_policy(self.container, policy or "no")
        except DockerError as exc:
            raise RuntimeError(f"No se pudo cambiar la política de reinicio del contenedor: {exc}") from exc

    def _restore_policy_and_start(self, policy: str) -> None:
        self._update_restart_policy(policy or "unless-stopped")
        running = False
        try:
            inspect = self.docker.inspect(self.container)
            running = bool(((inspect.get("State") or {}).get("Running")))
        except DockerError:
            running = False
        if not running:
            try:
                self.docker.start(self.container)
            except DockerError:
                pass
        if not self._wait_container_running(True, timeout=35.0):
            raise RuntimeError("El contenedor mc-server no volvió a iniciarse.")

    def _wait_rcon_ready(self, timeout: float) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline and not self._stop_event.is_set():
            text = self._rcon_safe("list", timeout=4.0)
            if text is not None and parse_player_list(text) is not None:
                return True
            try:
                self.refresh_state()
            except Exception:
                pass
            time.sleep(1.5)
        return False

    def _persist_worlds_meta(self, active_id: str, items: list[dict]) -> None:
        meta = {"version": 1, "activeId": active_id, "items": copy.deepcopy(items)}
        self._write_worlds_meta_required(meta)
        with self._state_lock:
            self._worlds_active_id = active_id
            self._worlds_items = copy.deepcopy(items)

    def start_world_switch(self, raw_id) -> None:
        world_id = str(raw_id if raw_id is not None else "").strip()
        with self._action_lock:
            self._assert_no_active_ops()
            with self._state_lock:
                if not self._worlds_items:
                    raise ActionError(
                        "La lista de mundos aún no está disponible. Espera un momento e inténtalo de nuevo.",
                        409,
                    )
                if world_id == self._worlds_active_id:
                    raise ActionError("Ese mundo ya está activo.", 409)
                target = next((w for w in self._worlds_items if w.get("id") == world_id), None)
                if target is None:
                    raise ActionError("El mundo seleccionado no existe.", 404)
                target_name = str(target.get("name") or world_id)
                self._world_op = {
                    "active": True,
                    "type": "switch",
                    "step": 0,
                    "done": False,
                    "error": None,
                    "targetId": world_id,
                    "targetName": target_name,
                }
                self._apply_world_override_locked()
            self._add_action_log(
                "warn",
                f"Cambiando al mundo «{target_name}». Guardando y deteniendo el servidor…",
            )
            threading.Thread(
                target=self._world_worker,
                args=("switch", world_id, None),
                name="mc-world-switch",
                daemon=True,
            ).start()

    def start_world_create(self, raw_name) -> None:
        with self._action_lock:
            self._assert_ready()
            name = clean_world_name(raw_name)
            try:
                free_gb = shutil.disk_usage(self.data_dir).free / (1024 ** 3)
            except OSError:
                free_gb = None
            if free_gb is not None and free_gb < WORLD_CREATE_MIN_FREE_GB:
                raise ActionError(
                    f"No hay espacio suficiente en disco para crear un mundo nuevo (libre: {free_gb:.2f} GB; "
                    f"se necesita al menos {WORLD_CREATE_MIN_FREE_GB:g} GB). Libera espacio (por ejemplo, elimina o reduce "
                    "la swap en Instancias → Memoria swap o borra mundos guardados que no uses) e inténtalo de nuevo.",
                    409,
                )
            with self._state_lock:
                if len(self._worlds_items) >= MAX_WORLDS:
                    raise ActionError(f"Se alcanzó el máximo de {MAX_WORLDS} mundos.", 400)
                if any(str(w.get("name") or "").casefold() == name.casefold() for w in self._worlds_items):
                    raise ActionError("Ya existe un mundo con ese nombre.", 409)
                existing_ids = {str(w.get("id")) for w in self._worlds_items}
                base = slugify_world_name(name)
                slug = base
                counter = 2
                while slug in existing_ids:
                    suffix = f"-{counter}"
                    slug = f"{base[:36 - len(suffix)].rstrip('-')}{suffix}"
                    counter += 1
                self._world_op = {
                    "active": True,
                    "type": "create",
                    "step": 0,
                    "done": False,
                    "error": None,
                    "targetId": slug,
                    "targetName": name,
                }
                self._apply_world_override_locked()
            self._add_action_log(
                "warn",
                f"Creando mundo «{name}». Guardando y deteniendo el servidor…",
            )
            threading.Thread(
                target=self._world_worker,
                args=("create", slug, name),
                name="mc-world-create",
                daemon=True,
            ).start()

    def start_world_delete(self, raw_id, raw_confirm) -> None:
        world_id = str(raw_id if raw_id is not None else "").strip()
        confirm = str(raw_confirm if raw_confirm is not None else "").strip()
        with self._action_lock:
            self._assert_no_active_ops()
            with self._state_lock:
                if not self._worlds_items:
                    raise ActionError(
                        "La lista de mundos aún no está disponible. Espera un momento e inténtalo de nuevo.",
                        409,
                    )
                if world_id == self._worlds_active_id:
                    raise ActionError("No puedes borrar el mundo activo. Activa otro mundo primero.", 409)
                target = next((w for w in self._worlds_items if w.get("id") == world_id), None)
                if target is None:
                    raise ActionError("El mundo seleccionado no existe.", 404)
                target_name = str(target.get("name") or world_id)
                if confirm.casefold() != target_name.casefold():
                    raise ActionError("El nombre de confirmación no coincide con el del mundo.", 400)
                self._world_op = {
                    "active": True,
                    "type": "delete",
                    "step": 0,
                    "done": False,
                    "error": None,
                    "targetId": world_id,
                    "targetName": target_name,
                }
            self._add_action_log("warn", f"Borrando mundo «{target_name}»…")
            threading.Thread(
                target=self._delete_worker,
                args=(world_id, target_name),
                name="mc-world-delete",
                daemon=True,
            ).start()

    def _delete_worker(self, world_id: str, target_name: str) -> None:
        step = 0
        storage = os.path.join(self._worlds_storage_root(), world_id)
        try:
            # Paso 0: comprobar (el mundo ya está inactivo en el almacén).
            step = 0
            self._set_world_step(0)
            self.refresh_state()

            # Paso 1: borrar las carpetas guardadas y actualizar la lista.
            step = 1
            self._set_world_step(1)
            self._add_action_log("info", "Eliminando las carpetas guardadas del mundo…")
            try:
                if os.path.lexists(storage):
                    self._remove_path(storage)
            except OSError as exc:
                raise RuntimeError(f"No se pudieron borrar los archivos del mundo: {exc}") from exc

            with self._state_lock:
                active_id = self._worlds_active_id
                new_items = [copy.deepcopy(w) for w in self._worlds_items if w.get("id") != world_id]
            self._persist_worlds_meta(active_id, new_items)
            self._add_action_log("ok", f"Mundo «{target_name}» borrado del almacén.")
            self._clear_last_error()
            with self._state_lock:
                self._world_op = {
                    "active": False,
                    "type": "delete",
                    "step": 2,
                    "done": True,
                    "error": None,
                    "targetId": world_id,
                    "targetName": target_name,
                }
            self.refresh_state()
        except Exception as exc:
            message = str(exc) or "Error inesperado al borrar el mundo."
            with self._state_lock:
                self._world_op = {
                    "active": False,
                    "type": "delete",
                    "step": step,
                    "done": True,
                    "error": message,
                    "targetId": world_id,
                    "targetName": target_name,
                }
            self._add_action_log("error", f"No se pudo borrar el mundo «{target_name}»: {message}")
            self._set_last_error("world", message, f"Borrar mundo «{target_name}»")
            try:
                self.refresh_state()
            except Exception:
                pass

    def _world_worker(self, op_type: str, target_id: str, new_name) -> None:
        step = 0
        level = self._safe_level_name()
        old_policy = "unless-stopped"
        policy_changed = False
        old_active_id = "principal"
        old_items: list[dict] = []
        old_active_needs_restore = False
        meta_updated = False
        target_name = new_name or target_id

        with self._state_lock:
            old_active_id = self._worlds_active_id
            old_items = copy.deepcopy(self._worlds_items)
            if self._world_op:
                target_name = str(self._world_op.get("targetName") or target_name)

        try:
            # Paso 0: guardar mundo y detener el servidor de forma controlada.
            step = 0
            self._set_world_step(0)
            self._add_action_log("rcon", "save-all")
            try:
                self._rcon_or_raise("save-all", timeout=12.0)
            except ActionError:
                pass
            old_policy = self._get_restart_policy() or "unless-stopped"
            # Pausamos el reinicio automático para que Docker no arranque el
            # servidor mientras movemos las carpetas de los mundos.
            self._update_restart_policy("no")
            policy_changed = True
            self._add_action_log("rcon", "stop")
            try:
                self._rcon_safe("stop", timeout=8.0)
            except Exception:
                pass
            if not self._wait_container_running(False, timeout=30.0):
                try:
                    self.docker.stop(self.container, timeout=15)
                except DockerError:
                    pass
                if not self._wait_container_running(False, timeout=10.0):
                    raise RuntimeError("El servidor no se detuvo a tiempo.")
            self._add_action_log("info", "Servidor detenido.")
            self.refresh_state()

            # Copia de seguridad automática antes de tocar los mundos.
            extras = getattr(self, "extras", None)
            if extras is not None:
                pre_name = extras._auto_backup("pre-world")
                if pre_name:
                    self._add_action_log("info", f"Copia previa automática creada: {pre_name}.")

            # Paso 1: mover el mundo activo al almacén de mundos.
            step = 1
            self._set_world_step(1)
            old_name = next((str(w.get("name") or old_active_id) for w in old_items if w.get("id") == old_active_id), old_active_id)
            self._add_action_log("info", f"Guardando mundo actual «{old_name}» en el almacén…")
            self._park_active_world(old_active_id, level)
            old_active_needs_restore = True

            # Paso 2: activar el mundo destino o preparar el mundo nuevo.
            step = 2
            self._set_world_step(2)
            if op_type == "switch":
                self._add_action_log("info", f"Activando mundo «{target_name}»…")
                try:
                    self._activate_stored_world(target_id, level)
                except Exception:
                    try:
                        self._activate_stored_world(old_active_id, level)
                        old_active_needs_restore = False
                    except Exception:
                        pass
                    raise
                now_iso = utc_now_iso()
                items = copy.deepcopy(old_items)
                for item in items:
                    if item.get("id") == target_id:
                        item["lastPlayedAt"] = now_iso
                try:
                    self._persist_worlds_meta(target_id, items)
                except Exception:
                    try:
                        self._activate_stored_world(old_active_id, level)
                        old_active_needs_restore = False
                    except Exception:
                        pass
                    raise
                meta_updated = True
                self._add_action_log("ok", f"Mundo «{target_name}» activado.")
            else:
                self._add_action_log("info", f"Preparando mundo nuevo «{target_name}»…")
                now_iso = utc_now_iso()
                items = copy.deepcopy(old_items)
                items.append({
                    "id": target_id,
                    "name": target_name,
                    "createdAt": now_iso,
                    "lastPlayedAt": now_iso,
                })
                try:
                    self._persist_worlds_meta(target_id, items)
                except Exception:
                    try:
                        self._activate_stored_world(old_active_id, level)
                        old_active_needs_restore = False
                    except Exception:
                        pass
                    raise
                meta_updated = True
                self._add_action_log("ok", f"Mundo «{target_name}» creado.")

            # Paso 3: aplicar los datapacks globales y arrancar el contenedor.
            step = 3
            self._set_world_step(3)
            try:
                self._sync_global_datapacks()
            except Exception as exc:  # pragma: no cover - defensivo
                print(f"[bloque-central] Aviso aplicando datapacks globales: {exc}", flush=True)
            self._restore_policy_and_start(old_policy)
            policy_changed = False
            self._add_action_log("info", "Contenedor mc-server iniciado. Cargando el servidor…")
            self.refresh_state()

            # Paso 4: esperar a que el servidor (y el mundo nuevo) estén listos.
            step = 4
            self._set_world_step(4)
            if op_type == "create":
                self._add_action_log("info", "Generando el mundo nuevo y esperando a que el servidor responda…")
                ready = self._wait_rcon_ready(WORLD_CREATE_RCON_TIMEOUT)
            else:
                self._add_action_log("info", f"Esperando a que «{target_name}» esté listo…")
                ready = self._wait_rcon_ready(RCON_READY_TIMEOUT)
            if not ready:
                raise RuntimeError("El servidor no respondió por RCON después de iniciar.")
            old_active_needs_restore = False
            self.refresh_state()

            with self._state_lock:
                self._world_op = {
                    "active": False,
                    "type": op_type,
                    "step": 5,
                    "done": True,
                    "error": None,
                    "targetId": target_id,
                    "targetName": target_name,
                }
            self._add_action_log("ok", f"El mundo «{target_name}» ya está en línea.")
            self._clear_last_error()
            self.refresh_state()
        except Exception as exc:
            message = str(exc) or "Error inesperado durante la operación de mundos."
            restored = False
            if old_active_needs_restore and old_active_id:
                try:
                    if op_type == "switch" and meta_updated:
                        # Devolver el mundo destino al almacén antes de restaurar el anterior.
                        try:
                            self._park_active_world(target_id, level)
                        except Exception:
                            pass
                    elif op_type == "create":
                        # Borrar la carpeta parcial del mundo nuevo si se llegó a crear.
                        for folder in _world_folders(level):
                            partial = os.path.join(self.data_dir, folder)
                            if os.path.isdir(partial):
                                try:
                                    self._remove_path(partial)
                                except OSError:
                                    pass
                    self._activate_stored_world(old_active_id, level)
                    if meta_updated:
                        self._write_worlds_meta_required(
                            {"version": 1, "activeId": old_active_id, "items": old_items}
                        )
                    restored = True
                except Exception:
                    restored = False
                with self._state_lock:
                    self._worlds_active_id = old_active_id
                    self._worlds_items = copy.deepcopy(old_items)
                if restored:
                    message = f"{message} Se restauró el mundo anterior."
            if policy_changed:
                try:
                    self._restore_policy_and_start(old_policy)
                except Exception as rec_exc:
                    message += f" (No se pudo volver a iniciar el servidor principal: {rec_exc})"
            try:
                logs_tail = strip_ansi(self.docker.logs(self.container, tail=40) or "").strip()
            except Exception:
                logs_tail = ""
            if logs_tail:
                snippet = " | ".join(line.strip() for line in logs_tail.splitlines()[-4:] if line.strip())[:320]
                if snippet:
                    message = f"{message} Últimas líneas del servidor: {snippet}"
            with self._state_lock:
                self._world_op = {
                    "active": False,
                    "type": op_type,
                    "step": step,
                    "done": True,
                    "error": message,
                    "targetId": target_id,
                    "targetName": target_name,
                }
            self._add_action_log("error", f"No se pudo completar la operación de mundos: {message}")
            self._set_last_error("world", message, f"Operación de mundos ({op_type})")
            try:
                self.refresh_state()
            except Exception:
                pass

    # ----------------------------- perfil del servidor --------------------
    def _write_file_atomic(self, path: str, data: bytes) -> None:
        tmp_path = path + ".bc.tmp"
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(tmp_path, "wb") as handle:
            handle.write(data)
        os.replace(tmp_path, path)
        self._fix_data_ownership(path)

    def start_profile_update(self, raw_motd, icon_base64=None, remove_icon=False, quiet_rcon_chat=None) -> None:
        with self._action_lock:
            self._assert_ready()
            motd = clean_motd(raw_motd)
            remove = bool(remove_icon)
            quiet = None if quiet_rcon_chat is None else bool(quiet_rcon_chat)
            icon_bytes = None
            icon_mode = "keep"
            if remove:
                icon_mode = "remove"
            elif icon_base64 is not None and str(icon_base64).strip() != "":
                icon_bytes = decode_server_icon(icon_base64)
                icon_mode = "write"
            with self._state_lock:
                self._profile_op = {"active": True, "step": 0, "done": False, "error": None}
                self._apply_profile_override_locked()
            self._add_action_log("warn", "Actualizando el perfil del servidor (descripción e icono)…")
            threading.Thread(
                target=self._profile_worker,
                args=(motd, icon_bytes, icon_mode, quiet),
                name="mc-profile",
                daemon=True,
            ).start()

    def _profile_worker(self, motd: str, icon_bytes, icon_mode: str, quiet_rcon_chat=None) -> None:
        step = 0
        old_policy = "unless-stopped"
        policy_changed = False
        props_path = os.path.join(self.data_dir, "server.properties")
        icon_path = os.path.join(self.data_dir, SERVER_ICON_FILENAME)
        old_props_bytes = None
        old_icon_bytes = None
        icon_existed = False
        props_changed = False
        icon_changed = False
        try:
            # Paso 0: guardar y detener el servidor de forma controlada.
            step = 0
            self._set_profile_step(0)
            self._add_action_log("rcon", "save-all")
            try:
                self._rcon_or_raise("save-all", timeout=12.0)
            except ActionError:
                pass
            old_policy = self._get_restart_policy() or "unless-stopped"
            self._update_restart_policy("no")
            policy_changed = True
            self._add_action_log("rcon", "stop")
            try:
                self._rcon_safe("stop", timeout=8.0)
            except Exception:
                pass
            if not self._wait_container_running(False, timeout=30.0):
                raise RuntimeError("El servidor no se detuvo a tiempo.")
            self._add_action_log("info", "Servidor detenido.")
            self.refresh_state()

            # Paso 1: aplicar cambios en server.properties y server-icon.png.
            step = 1
            self._set_profile_step(1)
            try:
                with open(props_path, "rb") as handle:
                    old_props_bytes = handle.read()
            except OSError as exc:
                raise RuntimeError(
                    f"No se pudo leer server.properties en {props_path}. Revisa la opción data_dir: {exc}"
                ) from exc
            old_props_text = old_props_bytes.decode("utf-8", "replace")
            icon_existed = os.path.isfile(icon_path)
            if icon_existed:
                try:
                    with open(icon_path, "rb") as handle:
                        old_icon_bytes = handle.read()
                except OSError:
                    old_icon_bytes = None

            new_props_text = update_server_properties_motd(old_props_text, motd)
            self._write_file_atomic(props_path, new_props_text.encode("utf-8"))
            props_changed = True
            self._add_action_log("info", "Descripción del servidor actualizada.")
            if quiet_rcon_chat is not None:
                ensure_quiet_rcon_properties(props_path, bool(quiet_rcon_chat))
                if quiet_rcon_chat:
                    self._add_action_log("info", "Logs de RCON/consola en el chat de operadores: ocultos.")
                else:
                    self._add_action_log("info", "Logs de RCON/consola en el chat de operadores: visibles.")

            if icon_mode == "write" and icon_bytes is not None:
                self._write_file_atomic(icon_path, icon_bytes)
                icon_changed = True
                self._add_action_log("info", "Icono del servidor actualizado (64×64).")
            elif icon_mode == "remove":
                if os.path.isfile(icon_path):
                    os.remove(icon_path)
                    icon_changed = True
                self._add_action_log("info", "Icono del servidor eliminado.")

            # Paso 2: restaurar la política de reinicio y arrancar el contenedor.
            step = 2
            self._set_profile_step(2)
            self._restore_policy_and_start(old_policy)
            policy_changed = False
            self._add_action_log("info", "Contenedor mc-server iniciado. Cargando el servidor…")
            self.refresh_state(force_files=True)

            # Paso 3: esperar a que RCON responda.
            step = 3
            self._set_profile_step(3)
            if not self._wait_rcon_ready(RCON_READY_TIMEOUT):
                raise RuntimeError("El servidor no respondió por RCON después de iniciar.")
            self.refresh_state(force_files=True)

            with self._state_lock:
                self._profile_op = {"active": False, "step": 4, "done": True, "error": None}
            self._add_action_log("ok", "Perfil del servidor actualizado y aplicado.")
            self._clear_last_error()
            self.refresh_state(force_files=True)
        except Exception as exc:
            message = str(exc) or "Error inesperado al actualizar el perfil del servidor."
            # Si el fallo fue antes de arrancar el servidor, restauramos los archivos.
            if step <= 2:
                try:
                    if props_changed and old_props_bytes is not None:
                        self._write_file_atomic(props_path, old_props_bytes)
                    if icon_changed:
                        if icon_existed and old_icon_bytes is not None:
                            self._write_file_atomic(icon_path, old_icon_bytes)
                        elif not icon_existed and os.path.isfile(icon_path):
                            os.remove(icon_path)
                except Exception:
                    pass
            if policy_changed:
                try:
                    self._restore_policy_and_start(old_policy)
                except Exception:
                    pass
            with self._state_lock:
                self._profile_op = {"active": False, "step": step, "done": True, "error": message}
            self._add_action_log("error", f"No se pudo actualizar el perfil del servidor: {message}")
            self._set_last_error("profile", message, "Actualizar perfil del servidor")
            try:
                self.refresh_state(force_files=True)
            except Exception:
                pass

    # ----------------------------- multiinstancia + RAM watchdog ----------
    def _instances_meta_path(self) -> str:
        return os.path.join(self.data_dir, WORLDS_STATE_SUBDIR, "instances.json")

    def _parse_instances_meta(self, text):
        try:
            data = json.loads(text or "")
        except Exception:
            return None
        if not isinstance(data, dict):
            return None
        settings = {"primaryMemoryGb": None}
        raw_settings = data.get("settings")
        if isinstance(raw_settings, dict) and raw_settings.get("primaryMemoryGb") is not None:
            try:
                settings["primaryMemoryGb"] = max(0.5, min(64.0, float(raw_settings["primaryMemoryGb"])))
            except (TypeError, ValueError):
                pass
        items = []
        raw_items = data.get("items")
        if isinstance(raw_items, list):
            for item in raw_items:
                if not isinstance(item, dict):
                    continue
                iid = str(item.get("id") or "").strip()
                world_id = str(item.get("worldId") or iid).strip()
                if not WORLD_ID_RE.match(iid) or not WORLD_ID_RE.match(world_id):
                    continue
                try:
                    port = int(item.get("port") or 0)
                except (TypeError, ValueError):
                    port = 0
                if not (1024 <= port <= 65535):
                    continue
                try:
                    memory = max(0.5, min(64.0, float(item.get("memoryGb") or 2.0)))
                except (TypeError, ValueError):
                    memory = 2.0
                world_meta = item.get("worldMeta") if isinstance(item.get("worldMeta"), dict) else {}
                items.append({
                    "id": iid,
                    "name": str(item.get("name") or item.get("worldName") or world_id)[:64],
                    "worldId": world_id,
                    "worldName": str(item.get("worldName") or world_meta.get("name") or item.get("name") or world_id)[:64],
                    "worldMeta": {
                        "createdAt": world_meta.get("createdAt") if isinstance(world_meta.get("createdAt"), str) else None,
                        "lastPlayedAt": world_meta.get("lastPlayedAt") if isinstance(world_meta.get("lastPlayedAt"), str) else None,
                    },
                    "port": port,
                    "memoryGb": round(memory, 2),
                    "protected": bool(item.get("protected")),
                    "createdAt": item.get("createdAt") if isinstance(item.get("createdAt"), str) else utc_now_iso(),
                    "startedAt": item.get("startedAt") if isinstance(item.get("startedAt"), str) else None,
                    "pausedByWatchdog": bool(item.get("pausedByWatchdog")),
                    "pausedAt": item.get("pausedAt") if isinstance(item.get("pausedAt"), str) else None,
                    "pauseReason": item.get("pauseReason") if isinstance(item.get("pauseReason"), str) else None,
                    "containerName": str(item.get("containerName") or (INSTANCE_CONTAINER_PREFIX + iid)),
                    "engine": str(item.get("engine") or ""),
                    "engineType": str(item.get("engineType") or ""),
                })
        return {"version": 1, "settings": settings, "items": items}

    def _write_instances_meta_file(self, data: dict) -> None:
        path = self._instances_meta_path()
        tmp = path + ".tmp"
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        except OSError as exc:
            raise RuntimeError(f"No se pudo guardar {path}: {exc}") from exc

    def _persist_instances_meta(self) -> None:
        with self._state_lock:
            payload = {
                "version": 1,
                "settings": {"primaryMemoryGb": self._instances_settings.get("primaryMemoryGb")},
                "items": copy.deepcopy(self._instances_items),
            }
        self._write_instances_meta_file(payload)

    def _refresh_instances_meta(self) -> None:
        with self._instances_lock:
            meta = None
            try:
                with open(self._instances_meta_path(), "r", encoding="utf-8") as handle:
                    meta = self._parse_instances_meta(handle.read())
            except OSError:
                meta = None
            if meta is None:
                if not self._instance_meta_loaded:
                    with self._state_lock:
                        self._instances_items = []
                        self._instances_settings = {"primaryMemoryGb": None}
                    self._instance_meta_loaded = True
                return
            with self._state_lock:
                self._instances_items = meta["items"]
                self._instances_settings = meta["settings"]
                self._instance_meta_loaded = True

    def _primary_memory_budget_gb(self):
        with self._state_lock:
            setting = self._instances_settings.get("primaryMemoryGb")
            if setting is not None:
                try:
                    return round(max(0.5, min(64.0, float(setting))), 2)
                except (TypeError, ValueError):
                    pass
            detected = self._detected_primary_memory_gb
        if detected is None:
            return None
        try:
            return round(float(detected), 2)
        except (TypeError, ValueError):
            return None

    def _primary_engine_label(self) -> str:
        with self._state_lock:
            env = dict(self._primary_env)
        return engine_display_name(env.get("TYPE") or "Paper")

    def _compose_instances_locked(self) -> dict:
        primary_world_name = self._world_cache.get("name") or "world"
        for item in self._worlds_items:
            if item.get("id") == self._worlds_active_id:
                primary_world_name = item.get("name") or primary_world_name
                break
        primary = {
            "id": "primary",
            "role": "primary",
            "name": self.container,
            "port": self._primary_port,
            "worldId": self._worlds_active_id,
            "worldName": primary_world_name,
            "memoryGb": self._primary_memory_budget_gb(),
            "memoryDetectedGb": self._detected_primary_memory_gb,
            "protected": True,
            "engine": self._primary_engine_label(),
            "engineType": self._primary_env.get("TYPE") or "PAPER",
            "modsCount": self._mods_count,
            "pluginsCount": self._plugins_count,
        }
        items = []
        for defn in self._instances_items:
            rt = self._instances_runtime.get(defn["id"], {})
            running = bool(rt.get("running"))
            if running:
                state = "running"
            elif defn.get("pausedByWatchdog"):
                state = "paused_ram"
            else:
                state = "stopped"
            item = copy.deepcopy(defn)
            limit = rt.get("containerLimitGb")
            if not limit:
                try:
                    limit = estimate_secondary_ram(defn.get("engineType") or self._primary_env.get("TYPE") or "PAPER", 0, 0, 0.0, defn.get("memoryGb"))["containerLimitGb"]
                except Exception:
                    limit = None
            item.update({
                "state": state,
                "running": running,
                "status": rt.get("status") or ("running" if running else "missing"),
                "memUsageGb": rt.get("memUsageGb"),
                "containerLimitGb": limit,
                "oomKilled": bool(rt.get("oomKilled")),
                "exists": bool(rt.get("exists")),
                "role": "secondary",
            })
            items.append(item)
        return {
            "primary": primary,
            "items": items,
            "settings": {
                "primaryMemoryGb": self._primary_memory_budget_gb(),
                "primaryMemoryDetectedGb": self._detected_primary_memory_gb,
                "primaryMemoryEditable": True,
                "primaryBudgetOnly": True,
            },
        }

    def _compose_panel_access_locked(self) -> dict:
        tunnels = []
        if isinstance(self._playit_state, dict) and isinstance(self._playit_state.get("tunnels"), list):
            tunnels = self._playit_state["tunnels"]
        public_tunnel = None
        fallback_tunnel = None
        for tunnel in tunnels:
            if not isinstance(tunnel, dict) or tunnel.get("localPort") != PANEL_PUBLIC_PORT:
                continue
            tunnel_type = str(tunnel.get("tunnelType") or "").lower()
            proto = str(tunnel.get("proto") or "").lower()
            if fallback_tunnel is None:
                fallback_tunnel = tunnel
            if tunnel_type in ("https", "http") or "http" in proto:
                public_tunnel = tunnel
                break
        if public_tunnel is None:
            public_tunnel = fallback_tunnel
        public_url = ""
        if public_tunnel:
            domain = str(public_tunnel.get("domain") or "").strip()
            if domain:
                scheme = "https" if str(public_tunnel.get("tunnelType") or "").lower() == "https" else "http"
                public_url = f"{scheme}://{domain}"
        return {
            "internalPort": 8099,
            "publicPort": PANEL_PUBLIC_PORT,
            "publicTarget": f"127.0.0.1:{PANEL_PUBLIC_PORT}",
            "publicTunnel": copy.deepcopy(public_tunnel) if public_tunnel else None,
            "publicUrl": public_url,
        }

    # ----------------------------- memoria swap ---------------------------
    def _default_swap_meta(self) -> dict:
        return {
            "version": 1,
            "enabled": False,
            "sizeGb": 0.0,
            "createdAt": None,
            "updatedAt": None,
            "lastActivatedAt": None,
            "lastDeactivatedAt": None,
        }

    def _swap_meta_path(self) -> str:
        return os.path.join(self.data_dir, WORLDS_STATE_SUBDIR, SWAP_STATE_FILENAME)

    def _swap_dir(self) -> str:
        return os.path.join(self.data_dir, WORLDS_STATE_SUBDIR, SWAP_SUBDIR)

    def _swap_file_path(self) -> str:
        return os.path.join(self._swap_dir(), SWAP_FILE_NAME)

    def _swap_host_dir(self) -> str:
        primary_host = self._primary_host_data_dir
        if primary_host:
            return os.path.join(os.path.normpath(primary_host), WORLDS_STATE_SUBDIR, SWAP_SUBDIR).replace("\\", "/")
        addon_path = self._swap_dir()
        if addon_path.startswith("/share/"):
            return "/mnt/data/supervisor/share/" + addon_path[len("/share/"):]
        return addon_path

    def _load_swap_meta(self) -> None:
        meta = self._default_swap_meta()
        raw = None
        try:
            with open(self._swap_meta_path(), "r", encoding="utf-8") as handle:
                raw = json.load(handle)
        except Exception:
            raw = None
        if isinstance(raw, dict):
            meta["enabled"] = bool(raw.get("enabled"))
            try:
                meta["sizeGb"] = max(0.0, min(SWAP_MAX_GB, float(raw.get("sizeGb") or 0.0)))
            except (TypeError, ValueError):
                meta["sizeGb"] = 0.0
            for key in ("createdAt", "updatedAt", "lastActivatedAt", "lastDeactivatedAt"):
                val = raw.get(key)
                if isinstance(val, str) and val.strip():
                    meta[key] = val.strip()
        with self._swap_lock:
            self._swap_meta = meta

    def _persist_swap_meta(self) -> None:
        with self._swap_lock:
            payload = copy.deepcopy(self._swap_meta)
        path = self._swap_meta_path()
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        except OSError as exc:
            raise ActionError(f"No se pudo guardar la configuración de swap: {exc}", 500) from exc

    def _read_proc_swaps(self) -> list[dict]:
        entries: list[dict] = []
        try:
            with open("/proc/swaps", "r", encoding="utf-8", errors="replace") as handle:
                lines = handle.read().splitlines()[1:]
        except OSError:
            return entries
        for line in lines:
            parts = line.split()
            if len(parts) < 4:
                continue
            try:
                size_kb = int(parts[2])
                used_kb = int(parts[3])
            except ValueError:
                size_kb = used_kb = 0
            entries.append({"filename": parts[0], "type": parts[1], "sizeKb": size_kb, "usedKb": used_kb})
        return entries

    def _swap_file_active(self) -> bool:
        entries = self._read_proc_swaps()
        if entries:
            for entry in entries:
                filename = str(entry.get("filename") or "").replace("\\", "/").rstrip("/")
                if filename == SWAP_FILE_NAME or filename.endswith("/" + SWAP_FILE_NAME):
                    return True
            return False
        # Sin /proc/swaps disponible (p. ej. fuera de Linux): usar el estado guardado.
        with self._swap_lock:
            return bool(self._swap_meta.get("enabled")) and os.path.isfile(self._swap_file_path())

    def _swap_file_info(self) -> dict:
        path = self._swap_file_path()
        exists = os.path.isfile(path)
        size_bytes = 0
        if exists:
            try:
                size_bytes = os.path.getsize(path)
            except OSError:
                size_bytes = 0
        return {
            "exists": exists,
            "sizeBytes": size_bytes,
            "sizeGb": round(size_bytes / (1024 ** 3), 2) if size_bytes else 0.0,
        }

    def _run_swap_helper(self, script: str, timeout: float = 120.0) -> tuple[bool, str]:
        """Ejecuta un script en un contenedor auxiliar privilegiado con la carpeta de swap montada en /swap."""
        host_dir = self._swap_host_dir()
        image_ref = self._detect_addon_image() or "python:3.12-alpine"
        name = SWAP_HELPER_CONTAINER
        body = {
            "Image": image_ref,
            "Cmd": ["sh", "-c", script],
            "Labels": {"bloque-central.managed": "true", "bloque-central.role": "swap-helper"},
            "HostConfig": {
                "Binds": [f"{host_dir}:/swap:rw"],
                "NetworkMode": "none",
                "Privileged": True,
                "Memory": 32 * 1024 * 1024,
                "MemorySwap": 32 * 1024 * 1024,
                "RestartPolicy": {"Name": "no"},
            },
        }
        try:
            self.docker.remove(name, force=True)
        except DockerError:
            pass
        try:
            self.docker.create_container(name, body)
            self.docker.start(name)
        except DockerError as exc:
            try:
                self.docker.remove(name, force=True)
            except DockerError:
                pass
            raise ActionError(f"No se pudo iniciar el contenedor auxiliar de swap: {exc}", 502) from exc
        finished = self._wait_named_container_running(name, False, timeout)
        exit_code = None
        try:
            inspect = self.docker.inspect(name)
            exit_code = (inspect.get("State") or {}).get("ExitCode")
        except DockerError:
            pass
        output = ""
        try:
            output = self.docker.logs(name, tail=60) or ""
        except DockerError:
            output = ""
        try:
            self.docker.remove(name, force=True)
        except DockerError:
            pass
        ok = bool(finished and exit_code in (0, None))
        text = output.strip()
        return ok, text or ("" if ok else f"código de salida {exit_code}")

    def swap_state(self) -> dict:
        with self._state_lock:
            ram = copy.deepcopy(self._ram_state)
            alert = copy.deepcopy(self._swap_alert)
        with self._swap_lock:
            meta = copy.deepcopy(self._swap_meta)
        total = float(ram.get("swapTotalGb") or 0.0)
        free = float(ram.get("swapFreeGb") or 0.0) if total > 0 else 0.0
        used = round(max(0.0, total - free), 2) if total > 0 else 0.0
        used_pct = round((used / total) * 100.0, 1) if total > 0 else 0.0
        info = self._swap_file_info()
        active = self._swap_file_active() if info["exists"] else False
        size_gb = info["sizeGb"]
        if info["exists"] and not size_gb and meta.get("sizeGb"):
            size_gb = round(float(meta.get("sizeGb") or 0.0), 2)
        try:
            disk = shutil.disk_usage(self.data_dir)
            disk_free_gb = round(disk.free / (1024 ** 3), 2)
            disk_total_gb = round(disk.total / (1024 ** 3), 2)
        except OSError:
            disk_free_gb = None
            disk_total_gb = None
        return {
            "totalGb": round(total, 2),
            "diskFreeGb": disk_free_gb,
            "diskTotalGb": disk_total_gb,
            "diskLow": bool(disk_free_gb is not None and disk_free_gb < WORLD_CREATE_MIN_FREE_GB),
            "usedGb": used,
            "freeGb": round(free, 2),
            "usedPct": used_pct,
            "inUse": bool(alert and alert.get("active")),
            "alert": alert,
            "file": {
                "exists": info["exists"],
                "sizeGb": size_gb,
                "active": active,
                "enabled": bool(meta.get("enabled")),
            },
            "settings": {"sizeGb": round(float(meta.get("sizeGb") or 0.0), 2)},
            "limits": {"minGb": SWAP_MIN_GB, "maxGb": SWAP_MAX_GB, "alertUsedGb": SWAP_ALERT_USED_GB},
            "path": f"{WORLDS_STATE_SUBDIR}/{SWAP_SUBDIR}/{SWAP_FILE_NAME}",
            "createdAt": meta.get("createdAt"),
            "updatedAt": meta.get("updatedAt"),
        }

    def create_swap(self, raw_size_gb) -> dict:
        try:
            size = round(float(raw_size_gb) * 2.0) / 2.0
        except (TypeError, ValueError):
            raise ActionError("Tamaño de swap inválido.", 400)
        if not (SWAP_MIN_GB <= size <= SWAP_MAX_GB):
            raise ActionError(
                f"El tamaño de swap debe estar entre {SWAP_MIN_GB:g} y {SWAP_MAX_GB:g} GB.",
                400,
            )
        with self._swap_lock:
            swap_path = self._swap_file_path()
            if os.path.isfile(swap_path):
                raise ActionError(
                    "Ya existe un archivo de swap. Actívalo, desactívalo o elimínalo antes de crear otro.",
                    409,
                )
            swap_dir = self._swap_dir()
            try:
                os.makedirs(swap_dir, exist_ok=True)
                free_gb = shutil.disk_usage(swap_dir).free / (1024 ** 3)
            except OSError as exc:
                raise ActionError(f"No se pudo preparar la carpeta de swap: {exc}", 500) from exc
            if free_gb < size + SWAP_MIN_FREE_MARGIN_GB:
                raise ActionError(
                    f"No hay espacio suficiente en disco para una swap de {size:g} GB "
                    f"(libre: {free_gb:.1f} GB; se reserva {SWAP_MIN_FREE_MARGIN_GB:g} GB de margen).",
                    409,
                )
            count_mb = int(round(size * 1024))
            script = (
                "set -e; "
                f"if fallocate -l {count_mb}M /swap/{SWAP_FILE_NAME} 2>/dev/null; then :; "
                f"else dd if=/dev/zero of=/swap/{SWAP_FILE_NAME} bs=1M count={count_mb} status=none; fi; "
                f"chmod 600 /swap/{SWAP_FILE_NAME}; "
                f"mkswap /swap/{SWAP_FILE_NAME} >/dev/null; "
                f"swapon /swap/{SWAP_FILE_NAME}; "
                "echo SWAP_OK"
            )
            ok, output = self._run_swap_helper(script, timeout=max(60.0, size * 25.0))
            if not ok:
                try:
                    if os.path.isfile(swap_path):
                        os.remove(swap_path)
                except OSError:
                    pass
                raise ActionError(
                    f"No se pudo crear/activar la swap ({output or 'error desconocido'}). "
                    "Comprueba que el sistema permita swapon y que el disco de datos sea compatible (por ejemplo ext4).",
                    502,
                )
            now = utc_now_iso()
            self._swap_meta = {
                **self._default_swap_meta(),
                "enabled": True,
                "sizeGb": size,
                "createdAt": now,
                "updatedAt": now,
                "lastActivatedAt": now,
            }
            self._persist_swap_meta()
        self._add_action_log(
            "warn",
            f"Swap creada y activada: {size:g} GB en {WORLDS_STATE_SUBDIR}/{SWAP_SUBDIR}/{SWAP_FILE_NAME}. "
            "El rendimiento puede bajar si el sistema empieza a usarla.",
        )
        self.refresh_ram_state()
        return {"swap": self.swap_state()}

    def activate_swap(self) -> dict:
        with self._swap_lock:
            if not os.path.isfile(self._swap_file_path()):
                raise ActionError("No hay ningún archivo de swap creado.", 404)
            if not self._swap_file_active():
                script = f"set -e; swapon /swap/{SWAP_FILE_NAME}; echo SWAP_OK"
                ok, output = self._run_swap_helper(script, timeout=30.0)
                if not ok:
                    raise ActionError(f"No se pudo activar la swap ({output or 'error desconocido'}).", 502)
                now = utc_now_iso()
                self._swap_meta.update({"enabled": True, "updatedAt": now, "lastActivatedAt": now})
                self._persist_swap_meta()
        self._add_action_log("warn", "Swap activada.")
        self.refresh_ram_state()
        return {"swap": self.swap_state()}

    def deactivate_swap(self) -> dict:
        with self._swap_lock:
            if not self._swap_file_active():
                raise ActionError("La swap ya está desactivada.", 409)
            script = f"set -e; swapoff /swap/{SWAP_FILE_NAME}; echo SWAP_OK"
            ok, output = self._run_swap_helper(script, timeout=90.0)
            if not ok:
                raise ActionError(
                    f"No se pudo desactivar la swap ({output or 'error desconocido'}). "
                    "Puede que no haya RAM libre suficiente para traer de vuelta los datos; libera memoria e inténtalo de nuevo.",
                    502,
                )
            now = utc_now_iso()
            self._swap_meta.update({"enabled": False, "updatedAt": now, "lastDeactivatedAt": now})
            self._persist_swap_meta()
        self._add_action_log("info", "Swap desactivada (el archivo se conserva).")
        self.refresh_ram_state()
        return {"swap": self.swap_state()}

    def delete_swap(self) -> dict:
        with self._swap_lock:
            path = self._swap_file_path()
            if self._swap_file_active():
                script = f"set -e; swapoff /swap/{SWAP_FILE_NAME}; echo SWAP_OK"
                ok, output = self._run_swap_helper(script, timeout=90.0)
                if not ok:
                    raise ActionError(
                        f"No se pudo desactivar la swap antes de eliminarla ({output or 'error desconocido'}).",
                        502,
                    )
            try:
                if os.path.lexists(path):
                    os.remove(path)
            except OSError as exc:
                raise ActionError(f"No se pudo eliminar el archivo de swap: {exc}", 500) from exc
            now = utc_now_iso()
            self._swap_meta = {**self._default_swap_meta(), "updatedAt": now, "lastDeactivatedAt": now}
            self._persist_swap_meta()
        self._add_action_log("info", "Archivo de swap eliminado.")
        self.refresh_ram_state()
        return {"swap": self.swap_state()}

    def ensure_swap_on_start(self) -> dict:
        with self._swap_lock:
            meta = copy.deepcopy(self._swap_meta)
        if not meta.get("enabled") or not os.path.isfile(self._swap_file_path()):
            return {"ok": True, "skipped": True}
        if self._swap_file_active():
            return {"ok": True, "active": True}
        try:
            script = f"set -e; swapon /swap/{SWAP_FILE_NAME}; echo SWAP_OK"
            ok, output = self._run_swap_helper(script, timeout=30.0)
            if ok:
                self._add_action_log("info", "Swap reactivada automáticamente al iniciar el add-on.")
            else:
                self._add_action_log("warn", f"No se pudo reactivar la swap al iniciar: {output}")
            return {"ok": ok, "output": output}
        except Exception as exc:
            self._add_action_log("warn", f"No se pudo reactivar la swap al iniciar: {exc}")
            return {"ok": False, "error": str(exc)}

    def _notify_swap_ha(self, in_use: bool, message: str) -> None:
        token = str(os.environ.get("SUPERVISOR_TOKEN") or "").strip()
        if not token:
            return

        def worker():
            base = "http://supervisor/core/api/services/persistent_notification"
            headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
            try:
                if in_use:
                    payload = {
                        "title": "Bloque Central: swap en uso",
                        "message": message,
                        "notification_id": "bloque_central_swap",
                    }
                    req = urllib.request.Request(
                        base + "/create",
                        data=json.dumps(payload).encode("utf-8"),
                        headers=headers,
                        method="POST",
                    )
                else:
                    payload = {"notification_id": "bloque_central_swap"}
                    req = urllib.request.Request(
                        base + "/dismiss",
                        data=json.dumps(payload).encode("utf-8"),
                        headers=headers,
                        method="POST",
                    )
                with urllib.request.urlopen(req, timeout=4) as resp:
                    resp.read()
            except Exception:
                pass

        threading.Thread(target=worker, name="swap-notify", daemon=True).start()

    def _update_swap_alert(self, ram_state: dict) -> None:
        total = float(ram_state.get("swapTotalGb") or 0.0)
        free = float(ram_state.get("swapFreeGb") or 0.0) if total > 0 else 0.0
        used = round(max(0.0, total - free), 2) if total > 0 else 0.0
        used_pct = round((used / total) * 100.0, 1) if total > 0 else 0.0
        with self._state_lock:
            previous = copy.deepcopy(self._swap_alert)
        was_active = bool(previous and previous.get("active"))
        if not was_active and total > 0 and used >= SWAP_ALERT_USED_GB:
            message = (
                f"El sistema está usando swap: {used:.2f} GB de {total:.2f} GB ({used_pct:.1f} %). "
                "Usar swap baja el rendimiento del servidor y de Home Assistant; libera RAM o reduce instancias."
            )
            alert = {
                "active": True,
                "level": "warning",
                "title": "Swap en uso",
                "message": message,
                "usedGb": used,
                "totalGb": total,
                "usedPct": used_pct,
                "at": utc_now_iso(),
            }
            with self._state_lock:
                self._swap_alert = alert
            self._add_action_log("warn", message)
            self._notify_swap_ha(True, message)
        elif was_active and (total <= 0 or used < SWAP_ALERT_CLEAR_GB):
            with self._state_lock:
                self._swap_alert = None
            self._add_action_log("info", "La swap ha dejado de usarse; el rendimiento vuelve a la normalidad.")
            self._notify_swap_ha(False, "La swap ha dejado de usarse; el rendimiento vuelve a la normalidad.")
        elif was_active:
            with self._state_lock:
                if self._swap_alert:
                    self._swap_alert.update({"usedGb": used, "totalGb": total, "usedPct": used_pct})

    def _compose_watchdog_state_locked(self) -> dict:
        return {
            "enabled": bool(self.watchdog_enabled),
            "criticalSamples": int(self._watchdog_critical_streak),
            "criticalNeeded": WATCHDOG_CRITICAL_SAMPLES,
            "reserveHaGb": round(float(self.ha_reserve_gb), 2),
            "criticalGb": round(float(self.watchdog_critical_gb), 2),
            "criticalThresholdGb": self._ram_state.get("criticalThresholdGb"),
            "warningThresholdGb": self._ram_state.get("warningThresholdGb"),
            "lastAction": copy.deepcopy(self._watchdog_last_action),
            "alert": copy.deepcopy(self._watchdog_alert),
            "primaryProtected": True,
            "note": PRIMARY_PROTECTED_NOTE,
        }

    def _docker_host_info(self) -> dict:
        info_fn = getattr(self.docker, "info", None)
        if not callable(info_fn):
            return {}
        try:
            info = info_fn()
            return info if isinstance(info, dict) else {}
        except Exception:
            return {}

    def refresh_ram_state(self) -> dict:
        with self._state_lock:
            reserve = float(self.ha_reserve_gb)
            critical_cfg = float(self.watchdog_critical_gb)
        raw = detect_host_memory(MEMINFO_PATH, self._docker_host_info())
        total = raw.get("totalGb")
        available = raw.get("availableGb")
        critical = warning = usable = None
        level = "unknown"
        if total is not None:
            critical = round(max(critical_cfg, float(total) * 0.06), 2)
            warning = round(max(critical + 0.75, float(total) * 0.18), 2)
        if raw.get("ok") and available is not None and total is not None:
            available = float(available)
            usable = round(max(0.0, available - reserve), 2)
            if available < critical:
                level = "critical"
            elif available < warning:
                level = "warning"
            else:
                level = "ok"
        swap_total = float(raw.get("swapTotalGb") or 0.0)
        swap_free = float(raw.get("swapFreeGb") or 0.0) if swap_total > 0 else 0.0
        swap_used = round(max(0.0, swap_total - swap_free), 2) if swap_total > 0 else 0.0
        state = {
            "ok": bool(raw.get("ok")),
            "totalKnown": bool(raw.get("totalKnown")),
            "availableKnown": bool(raw.get("availableKnown")),
            "totalGb": total,
            "availableGb": available,
            "usedGb": raw.get("usedGb"),
            "swapTotalGb": round(swap_total, 2),
            "swapFreeGb": round(swap_free, 2),
            "swapUsedGb": swap_used,
            "swapUsedPct": round((swap_used / swap_total * 100.0), 1) if swap_total > 0 else 0.0,
            "reserveHaGb": round(reserve, 2),
            "usableForMcGb": usable,
            "criticalThresholdGb": critical,
            "warningThresholdGb": warning,
            "level": level,
            "source": raw.get("source"),
            "totalSource": raw.get("totalSource"),
            "dynamicSource": raw.get("dynamicSource"),
            "dockerTotalGb": raw.get("dockerTotalGb"),
            "ncpu": raw.get("ncpu"),
            "cgroupLimitGb": raw.get("cgroupLimitGb"),
            "mismatch": bool(raw.get("mismatch")),
            "error": raw.get("error"),
            "sampledAt": utc_now_iso(),
        }
        with self._state_lock:
            self._ram_state = state
        self._update_swap_alert(state)
        return state

    def _refresh_instances_runtime(self) -> None:
        with self._instances_lock:
            items = copy.deepcopy(self._instances_items)
        runtime = {}
        for defn in items:
            cname = self._secondary_container_name(defn)
            entry = {
                "exists": False,
                "running": False,
                "status": "missing",
                "oomKilled": False,
                "memUsageGb": None,
                "containerLimitGb": None,
            }
            try:
                inspect = self.docker.inspect(cname)
                entry["exists"] = True
                st = inspect.get("State") or {}
                entry["running"] = bool(st.get("Running"))
                entry["status"] = str(st.get("Status") or ("running" if entry["running"] else "exited"))
                entry["oomKilled"] = bool(st.get("OOMKilled"))
                limit = (((inspect.get("HostConfig") or {}).get("Memory")) or 0)
                if limit:
                    entry["containerLimitGb"] = round(float(limit) / (1024 ** 3), 2)
                if entry["running"]:
                    try:
                        stats = self.docker.stats(cname, timeout=3.0)
                        _cpu, ram_gb = compute_stats(stats)
                        entry["memUsageGb"] = round(ram_gb, 2)
                    except Exception:
                        pass
            except DockerError:
                pass
            runtime[defn["id"]] = entry
        with self._instances_lock:
            self._instances_runtime = runtime

    def _world_size_gb(self, world_id: str) -> float:
        root = os.path.join(self._worlds_storage_root(), world_id)
        total = 0
        try:
            for base, _dirs, files in os.walk(root):
                for name in files:
                    try:
                        total += os.path.getsize(os.path.join(base, name))
                    except OSError:
                        pass
        except OSError:
            return 0.0
        return round(total / (1024 ** 3), 3)

    def _next_free_instance_port_locked(self) -> int:
        with self._state_lock:
            used = {MINECRAFT_PORT, int(self._primary_port or MINECRAFT_PORT)}
            used |= {int(item.get("port") or 0) for item in self._instances_items}
            start = max(INSTANCE_PORT_START, int(self._primary_port or MINECRAFT_PORT) + 1)
            for port in range(start, INSTANCE_PORT_MAX + 1):
                if port not in used:
                    return port
        raise ActionError("No hay puertos libres para más instancias secundarias.", 409)

    def estimate_instance(self, raw_world_id, memory_gb=None) -> dict:
        world_id = str(raw_world_id if raw_world_id is not None else "").strip()
        with self._state_lock:
            if world_id == self._worlds_active_id:
                raise ActionError("Ese mundo es el activo del servidor principal. Elige un mundo guardado inactivo.", 409)
            world = next((w for w in self._worlds_items if w.get("id") == world_id), None)
            existing = None
            if world is None:
                existing = next(
                    (d for d in self._instances_items if d.get("id") == world_id or d.get("worldId") == world_id),
                    None,
                )
            if world is None and existing is None:
                raise ActionError("El mundo seleccionado no está disponible en el almacén (puede estar activo o en otra instancia).", 404)
            env = dict(self._primary_env)
            mods = self._mods_count
            plugins = self._plugins_count
            world_name = (world.get("name") if world else None) or (existing.get("worldName") or existing.get("name")) or world_id
        if existing is not None:
            world_size = self._secondary_world_size_gb(existing["id"])
            world_id = existing.get("worldId") or world_id
        else:
            world_size = self._world_size_gb(world_id)
        engine_type = env.get("TYPE") or "PAPER"
        estimate = estimate_secondary_ram(engine_type, mods, plugins, world_size, memory_gb)
        ram = self.refresh_ram_state()
        risk = evaluate_ram_risk(estimate, ram, self.ha_reserve_gb)
        with self._instances_lock:
            suggested_port = self._next_free_instance_port_locked()
        return {
            "worldId": world_id,
            "worldName": world_name,
            "worldSizeGb": world_size,
            "estimate": estimate,
            "ram": copy.deepcopy(ram),
            "risk": risk,
            "suggestedPort": suggested_port,
        }

    def _require_no_primary_op_locked(self) -> None:
        if self._restart and self._restart.get("active"):
            raise ActionError("Hay un reinicio del servidor principal en curso. Espera a que termine.", 409)
        if self._world_op and self._world_op.get("active"):
            raise ActionError("Hay una operación de mundos en curso. Espera a que termine.", 409)
        if self._profile_op and self._profile_op.get("active"):
            raise ActionError("Hay una actualización del perfil en curso. Espera a que termine.", 409)
        if self._soft_op and self._soft_op.get("active"):
            raise ActionError("Hay un apagado suave o una devolución en curso. Espera a que termine.", 409)

    # ----------------------------- ciclo de vida de secundarias -----------
    def _secondary_container_name(self, defn: dict) -> str:
        return str(defn.get("containerName") or (INSTANCE_CONTAINER_PREFIX + str(defn.get("id"))))

    def _instances_base_dir(self) -> str:
        return os.path.join(os.path.dirname(os.path.normpath(self.data_dir)), "mc-instances")

    def _secondary_data_dir(self, instance_id: str) -> str:
        return os.path.join(self._instances_base_dir(), instance_id, "data")

    def _secondary_host_data_dir(self, instance_id: str) -> str:
        """Ruta de la carpeta de datos tal como la ve el daemon de Docker (host)."""
        with self._state_lock:
            primary_host = self._primary_host_data_dir
        if primary_host:
            base = os.path.dirname(os.path.normpath(primary_host))
            return os.path.join(base, "mc-instances", instance_id, "data").replace("\\", "/")
        addon_path = self._secondary_data_dir(instance_id)
        if addon_path.startswith("/share/"):
            return "/mnt/data/supervisor/share/" + addon_path[len("/share/"):]
        return addon_path

    def _secondary_world_size_gb(self, instance_id: str) -> float:
        data_dir = self._secondary_data_dir(instance_id)
        level = self._safe_level_name()
        total = 0
        for folder in _world_folders(level):
            root = os.path.join(data_dir, folder)
            if not os.path.isdir(root):
                continue
            for base, _dirs, files in os.walk(root):
                for name in files:
                    try:
                        total += os.path.getsize(os.path.join(base, name))
                    except OSError:
                        pass
        return round(total / (1024 ** 3), 3)

    def _estimate_for_existing_locked(self, defn: dict):
        ram = self.refresh_ram_state()
        with self._state_lock:
            env = dict(self._primary_env)
            mods = self._mods_count
            plugins = self._plugins_count
        estimate = estimate_secondary_ram(
            defn.get("engineType") or env.get("TYPE") or "PAPER",
            mods,
            plugins,
            self._secondary_world_size_gb(defn["id"]),
            defn.get("memoryGb"),
        )
        risk = evaluate_ram_risk(estimate, ram, self.ha_reserve_gb)
        return estimate, ram, risk

    def _wait_named_container_running(self, name: str, expected: bool, timeout: float) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline and not self._stop_event.is_set():
            try:
                inspect = self.docker.inspect(name)
                running = bool(((inspect.get("State") or {}).get("Running")))
            except DockerError:
                running = None
            if running is expected:
                return True
            time.sleep(0.35)
        return False

    def _clone_primary_data_for_instance(self, dst_data_dir: str, level_name: str) -> None:
        src = os.path.normpath(self.data_dir)
        if not os.path.isdir(src):
            raise RuntimeError(f"No se encontró la carpeta de datos principal: {src}")
        if os.path.exists(dst_data_dir):
            shutil.rmtree(dst_data_dir)
        os.makedirs(dst_data_dir, exist_ok=True)
        ignore_top = {
            "world", level_name, f"{level_name}_nether", f"{level_name}_the_end",
            "world_nether", "world_the_end", "bloque-central", "playit",
            "logs", "crash-reports", "cache", ".cache",
        }

        def ignore_func(directory, names):
            if os.path.abspath(directory) == os.path.abspath(src):
                return {name for name in names if name in ignore_top}
            return set()

        shutil.copytree(src, dst_data_dir, ignore=ignore_func, dirs_exist_ok=True)
        self._fix_data_ownership(dst_data_dir, recursive=True)

    def _move_world_folders(self, level_name: str, src_dir: str, dst_dir: str) -> None:
        for folder in _world_folders(level_name):
            src = os.path.join(src_dir, folder)
            if os.path.isdir(src):
                dst = os.path.join(dst_dir, folder)
                if os.path.lexists(dst):
                    self._remove_path(dst)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                os.rename(src, dst)
                self._fix_data_ownership(dst, recursive=True)

    def _build_secondary_env(self, memory_gb: float) -> list[str]:
        with self._state_lock:
            env_raw = dict(self._primary_env)
        skip = {"MEMORY", "INIT_MEMORY", "MAX_MEMORY", "RCON_PASSWORD", "RCON_PORT", "ENABLE_RCON", "EULA", "SERVER_PORT"}
        env = [f"{k}={v}" for k, v in env_raw.items() if k not in skip and not str(k).startswith("PLAYIT_")]
        env.extend([
            f"MEMORY={int(round(float(memory_gb) * 1024))}M",
            "ENABLE_RCON=true",
            "RCON_PASSWORD=" + secrets.token_urlsafe(24),
            "EULA=TRUE",
            "SERVER_PORT=25565",
        ])
        return env

    def _start_secondary_container(self, defn: dict) -> None:
        cname = self._secondary_container_name(defn)
        data_dir = self._secondary_host_data_dir(defn["id"])
        memory_gb = float(defn.get("memoryGb") or 2.0)
        limit_gb = estimate_secondary_ram(defn.get("engineType") or "PAPER", 0, 0, 0.0, memory_gb)["containerLimitGb"]
        limit_bytes = int(limit_gb * (1024 ** 3))
        with self._state_lock:
            image = self._primary_image or "itzg/minecraft-server"
        body = {
            "Image": image,
            "Env": self._build_secondary_env(memory_gb),
            "Labels": {
                "bloque-central.managed": "true",
                "bloque-central.role": "secondary",
                "bloque-central.instance": defn["id"],
                "bloque-central.world": defn.get("worldId") or defn["id"],
            },
            "ExposedPorts": {"25565/tcp": {}},
            "HostConfig": {
                "Binds": [f"{data_dir}:/data"],
                "PortBindings": {"25565/tcp": [{"HostIp": "0.0.0.0", "HostPort": str(int(defn["port"]))}]},
                "RestartPolicy": {"Name": "no"},
                "Memory": limit_bytes,
                "MemorySwap": limit_bytes,
                "NetworkMode": "bridge",
            },
        }
        try:
            props_path = os.path.join(self._secondary_data_dir(defn["id"]), "server.properties")
            self._ensure_accepts_transfers(props_path)
            ensure_quiet_rcon_properties(props_path, True)
            self._fix_data_ownership(props_path)
            self._apply_resourcepack_to_properties(props_path)
            self._apply_no_connection_throttle_to_dir(self._secondary_data_dir(defn["id"]))
        except Exception as exc:
            raise ActionError(f"No se pudo preparar server.properties de la instancia: {exc}", 500) from exc
        try:
            self.docker.remove(cname, force=True)
        except DockerError:
            pass
        self.docker.create_container(cname, body)
        self.docker.start(cname)

    def _stop_secondary_container(self, defn: dict, timeout: float = 30.0) -> bool:
        cname = self._secondary_container_name(defn)
        try:
            inspect = self.docker.inspect(cname)
            running = bool(((inspect.get("State") or {}).get("Running")))
        except DockerError:
            return False
        if not running:
            return True
        try:
            self.docker.exec_run(cname, ["rcon-cli", "save-all"], timeout=8.0)
        except DockerError:
            pass
        try:
            self.docker.exec_run(cname, ["rcon-cli", "stop"], timeout=8.0)
        except DockerError:
            pass
        if self._wait_named_container_running(cname, False, timeout):
            return True
        try:
            self.docker.stop(cname, timeout=15)
        except DockerError:
            pass
        if self._wait_named_container_running(cname, False, 10.0):
            return True
        try:
            self.docker.kill(cname)
        except DockerError:
            pass
        return self._wait_named_container_running(cname, False, 5.0)

    def create_secondary(self, raw_world_id, raw_port=None, memory_gb=None, protected=False, force=False) -> dict:
        with self._action_lock:
            with self._state_lock:
                self._require_no_primary_op_locked()
            with self._instances_lock:
                info = self.estimate_instance(raw_world_id, memory_gb)
                estimate = info["estimate"]
                risk = info["risk"]
                world_id = info["worldId"]
                world_name = info["worldName"]
                if raw_port in (None, ""):
                    port = int(info["suggestedPort"])
                else:
                    try:
                        port = int(raw_port)
                    except (TypeError, ValueError):
                        raise ActionError("Puerto inválido.", 400)
                with self._state_lock:
                    used_ports = {MINECRAFT_PORT, int(self._primary_port or MINECRAFT_PORT)}
                    used_ports |= {int(i.get("port") or 0) for i in self._instances_items}
                    if not (1024 <= port <= 65535):
                        raise ActionError("Puerto inválido: usa un número entre 1024 y 65535.", 400)
                    if port in used_ports:
                        raise ActionError(f"El puerto {port} ya está en uso por otra instancia o por el servidor principal.", 409)
                    if any(item.get("id") == world_id for item in self._instances_items):
                        raise ActionError("Ese mundo ya está asignado a una instancia secundaria.", 409)
                    old_world_items = copy.deepcopy(self._worlds_items)
                    world_item = next((w for w in old_world_items if w.get("id") == world_id), None)
                    if world_item is None:
                        raise ActionError("El mundo ya no está disponible en el almacén.", 409)
                    active_id = self._worlds_active_id
                if risk["level"] == "risk" and not force:
                    raise ActionError(risk["message"], 409)
                instance_id = world_id
                level_name = self._safe_level_name()
                data_dir = self._secondary_data_dir(instance_id)
                storage = os.path.join(self._worlds_storage_root(), world_id)
                cname = INSTANCE_CONTAINER_PREFIX + instance_id
                defn = {
                    "id": instance_id,
                    "name": world_name,
                    "worldId": world_id,
                    "worldName": world_name,
                    "worldMeta": {
                        "createdAt": world_item.get("createdAt"),
                        "lastPlayedAt": world_item.get("lastPlayedAt"),
                    },
                    "port": port,
                    "memoryGb": round(float(estimate["assignedMemoryGb"]), 2),
                    "protected": bool(protected),
                    "createdAt": utc_now_iso(),
                    "startedAt": None,
                    "pausedByWatchdog": False,
                    "pausedAt": None,
                    "pauseReason": None,
                    "containerName": cname,
                    "engine": estimate["engineLabel"],
                    "engineType": estimate["engineType"],
                }
                world_moved = False
                container_attempted = False
                try:
                    self._clone_primary_data_for_instance(data_dir, level_name)
                    self._move_world_folders(level_name, storage, data_dir)
                    world_moved = True
                    if not os.path.isdir(os.path.join(data_dir, level_name)):
                        raise RuntimeError(f"No se encontró la carpeta del mundo «{level_name}» en el almacén.")
                    new_world_items = [w for w in old_world_items if w.get("id") != world_id]
                    self._persist_worlds_meta(active_id, new_world_items)
                    with self._state_lock:
                        self._instances_items.append(copy.deepcopy(defn))
                    self._persist_instances_meta()
                    try:
                        self._sync_global_datapacks()
                    except Exception as exc:  # pragma: no cover - defensivo
                        print(f"[bloque-central] Aviso aplicando datapacks globales a la instancia: {exc}", flush=True)
                    container_attempted = True
                    self._start_secondary_container(defn)
                    with self._state_lock:
                        for item in self._instances_items:
                            if item.get("id") == instance_id:
                                item["startedAt"] = utc_now_iso()
                    self._persist_instances_meta()
                    if risk["level"] == "risk":
                        self._add_action_log("warn", "Instancia secundaria iniciada con riesgo de RAM (forzado por el usuario). " + RAM_RISK_MESSAGE)
                    elif risk["level"] == "caution":
                        self._add_action_log("warn", f"Instancia secundaria «{world_name}» creada en el puerto {port} con aviso de RAM: {risk['message']}")
                    else:
                        self._add_action_log("warn", f"Instancia secundaria «{world_name}» creada en el puerto {port} (RAM asignada {estimate['assignedMemoryGb']:.1f} GB, estimado {estimate['estimatedGb']:.1f} GB).")
                    self._refresh_instances_runtime()
                    return {}
                except Exception as exc:
                    if container_attempted:
                        try:
                            self.docker.remove(cname, force=True)
                        except Exception:
                            pass
                    if world_moved:
                        try:
                            if os.path.exists(storage):
                                self._remove_path(storage)
                            os.makedirs(storage, exist_ok=True)
                            self._move_world_folders(level_name, data_dir, storage)
                        except Exception:
                            pass
                        try:
                            self._persist_worlds_meta(active_id, old_world_items)
                        except Exception:
                            pass
                    try:
                        if os.path.exists(data_dir):
                            shutil.rmtree(data_dir, ignore_errors=True)
                        parent = os.path.dirname(data_dir)
                        if os.path.isdir(parent) and not os.listdir(parent):
                            os.rmdir(parent)
                    except Exception:
                        pass
                    with self._state_lock:
                        self._instances_items = [i for i in self._instances_items if i.get("id") != instance_id]
                    try:
                        self._persist_instances_meta()
                    except Exception:
                        pass
                    if isinstance(exc, ActionError):
                        raise
                    raise ActionError(f"No se pudo crear la instancia secundaria: {exc}", 500) from exc

    def start_secondary(self, raw_id, force=False) -> dict:
        with self._action_lock:
            with self._state_lock:
                self._require_no_primary_op_locked()
            with self._instances_lock:
                instance_id = str(raw_id if raw_id is not None else "").strip()
                defn = next((d for d in self._instances_items if d.get("id") == instance_id), None)
                if defn is None:
                    raise ActionError("La instancia secundaria no existe.", 404)
                running = bool(self._instances_runtime.get(instance_id, {}).get("running"))
                if running:
                    raise ActionError("La instancia secundaria ya está en ejecución.", 409)
                estimate, _ram, risk = self._estimate_for_existing_locked(defn)
                if risk["level"] == "risk" and not force:
                    raise ActionError(risk["message"], 409)
                try:
                    self._sync_global_datapacks()
                except Exception as exc:  # pragma: no cover - defensivo
                    print(f"[bloque-central] Aviso aplicando datapacks globales antes de iniciar: {exc}", flush=True)
                try:
                    self._start_secondary_container(defn)
                except DockerError as exc:
                    raise ActionError(f"No se pudo iniciar la instancia secundaria: {exc}", 502) from exc
                now = utc_now_iso()
                with self._state_lock:
                    for item in self._instances_items:
                        if item.get("id") == instance_id:
                            item["startedAt"] = now
                            item["pausedByWatchdog"] = False
                            item["pausedAt"] = None
                            item["pauseReason"] = None
                    if self._watchdog_alert and self._watchdog_alert.get("instanceId") == instance_id:
                        self._watchdog_alert = None
                self._persist_instances_meta()
                label = defn.get("worldName") or defn.get("name") or instance_id
                if risk["level"] == "risk":
                    self._add_action_log("warn", f"Instancia «{label}» iniciada con riesgo de RAM (forzado por el usuario). " + RAM_RISK_MESSAGE)
                else:
                    self._add_action_log("info", f"Instancia secundaria «{label}» iniciada en el puerto {defn.get('port')} (RAM asignada {estimate['assignedMemoryGb']:.1f} GB).")
                self._refresh_instances_runtime()
                return {}

    def stop_secondary(self, raw_id) -> dict:
        with self._instances_lock:
            instance_id = str(raw_id if raw_id is not None else "").strip()
            defn = next((d for d in self._instances_items if d.get("id") == instance_id), None)
            if defn is None:
                raise ActionError("La instancia secundaria no existe.", 404)
            self._stop_secondary_container(defn)
            with self._state_lock:
                for item in self._instances_items:
                    if item.get("id") == instance_id:
                        item["pausedByWatchdog"] = False
                        item["pausedAt"] = None
                        item["pauseReason"] = None
            self._persist_instances_meta()
            self._add_action_log("info", f"Instancia secundaria «{defn.get('worldName') or defn.get('name')}» detenida.")
            self._refresh_instances_runtime()
        return {}

    def update_secondary(self, raw_id, memory_gb=None, protected=None) -> dict:
        with self._instances_lock:
            instance_id = str(raw_id if raw_id is not None else "").strip()
            defn = next((d for d in self._instances_items if d.get("id") == instance_id), None)
            if defn is None:
                raise ActionError("La instancia secundaria no existe.", 404)
            running = bool(self._instances_runtime.get(instance_id, {}).get("running"))
            if memory_gb is not None and memory_gb != "":
                if running:
                    raise ActionError("Detén la instancia secundaria para cambiar su RAM asignada.", 409)
                try:
                    memory = round(float(memory_gb) * 2.0) / 2.0
                except (TypeError, ValueError):
                    raise ActionError("RAM asignada inválida.", 400)
                if not (0.5 <= memory <= 64.0):
                    raise ActionError("La RAM asignada debe estar entre 0.5 y 64 GB.", 400)
                defn["memoryGb"] = memory
            if protected is not None:
                defn["protected"] = bool(protected)
            self._persist_instances_meta()
            self._add_action_log("info", f"Instancia secundaria «{defn.get('worldName') or defn.get('name')}» actualizada (RAM {defn.get('memoryGb')} GB, protegida: {'sí' if defn.get('protected') else 'no'}).")
        return {}

    def delete_secondary(self, raw_id) -> dict:
        with self._action_lock:
            with self._state_lock:
                self._require_no_primary_op_locked()
            with self._instances_lock:
                instance_id = str(raw_id if raw_id is not None else "").strip()
                defn = next((d for d in self._instances_items if d.get("id") == instance_id), None)
                if defn is None:
                    raise ActionError("La instancia secundaria no existe.", 404)
                defn = copy.deepcopy(defn)
                cname = self._secondary_container_name(defn)
                data_dir = self._secondary_data_dir(defn["id"])
                level = self._safe_level_name()
                self._stop_secondary_container(defn)
                try:
                    self.docker.remove(cname, force=True)
                except DockerError:
                    pass
                storage = os.path.join(self._worlds_storage_root(), defn["id"])
                if not os.path.isdir(os.path.join(data_dir, level)):
                    raise ActionError("No se encontró la carpeta del mundo de la instancia; no se eliminó la definición.", 500)
                try:
                    if os.path.exists(storage):
                        self._remove_path(storage)
                    os.makedirs(storage, exist_ok=True)
                    self._move_world_folders(level, data_dir, storage)
                except OSError as exc:
                    raise ActionError(f"No se pudo devolver el mundo al almacén: {exc}", 500) from exc
                world_item = {
                    "id": defn["id"],
                    "name": defn.get("worldName") or defn.get("name") or defn["id"],
                    "createdAt": (defn.get("worldMeta") or {}).get("createdAt"),
                    "lastPlayedAt": utc_now_iso(),
                }
                with self._state_lock:
                    active_id = self._worlds_active_id
                    new_world_items = copy.deepcopy(self._worlds_items)
                if not any(w.get("id") == world_item["id"] for w in new_world_items):
                    new_world_items.append(world_item)
                self._persist_worlds_meta(active_id, new_world_items)
                with self._state_lock:
                    self._instances_items = [d for d in self._instances_items if d.get("id") != defn["id"]]
                    if self._watchdog_alert and self._watchdog_alert.get("instanceId") == defn["id"]:
                        self._watchdog_alert = None
                self._persist_instances_meta()
                try:
                    if os.path.isdir(data_dir):
                        shutil.rmtree(data_dir, ignore_errors=True)
                    parent = os.path.dirname(data_dir)
                    if os.path.isdir(parent) and not os.listdir(parent):
                        os.rmdir(parent)
                except OSError:
                    pass
                self._add_action_log("info", f"Instancia secundaria «{defn.get('worldName') or defn.get('name')}» eliminada; el mundo volvió al almacén.")
                self._refresh_instances_runtime()
        return {}

    def set_primary_memory(self, raw_memory) -> dict:
        try:
            memory = round(float(raw_memory) * 2.0) / 2.0
        except (TypeError, ValueError):
            raise ActionError("RAM asignada inválida.", 400)
        if not (0.5 <= memory <= 64.0):
            raise ActionError("La RAM del servidor principal debe estar entre 0.5 y 64 GB.", 400)
        with self._instances_lock:
            with self._state_lock:
                self._instances_settings["primaryMemoryGb"] = memory
            self._persist_instances_meta()
            self._add_action_log("info", f"Presupuesto declarado del servidor principal actualizado a {memory:.1f} GB (valor mostrado en el panel; los estimados usan la RAM disponible real del host).")
        return {}

    def sync_secondary(self, raw_id) -> dict:
        """Copia mods/plugins/configuración del servidor principal a una secundaria detenida."""
        with self._instances_lock:
            instance_id = str(raw_id if raw_id is not None else "").strip()
            defn = next((d for d in self._instances_items if d.get("id") == instance_id), None)
            if defn is None:
                raise ActionError("La instancia secundaria no existe.", 404)
            cname = self._secondary_container_name(defn)
            try:
                inspect = self.docker.inspect(cname)
                if ((inspect.get("State") or {}).get("Running")):
                    raise ActionError("Detén la instancia secundaria para sincronizar mods y configuración.", 409)
            except DockerError:
                pass
            src = os.path.normpath(self.data_dir)
            dst = self._secondary_data_dir(instance_id)
            if not os.path.isdir(src) or not os.path.isdir(dst):
                raise ActionError("No se encontró la carpeta de datos del servidor principal o de la instancia.", 500)
            copied = []
            try:
                for folder in ("mods", "plugins", "config"):
                    src_dir = os.path.join(src, folder)
                    if not os.path.isdir(src_dir):
                        continue
                    dst_dir = os.path.join(dst, folder)
                    if os.path.lexists(dst_dir):
                        self._remove_path(dst_dir)
                    shutil.copytree(src_dir, dst_dir, dirs_exist_ok=True)
                    self._fix_data_ownership(dst_dir, recursive=True)
                    copied.append(folder + "/")
                for filename in ("server.properties", "ops.json", "whitelist.json", "banned-ips.json", "banned-players.json"):
                    src_file = os.path.join(src, filename)
                    if os.path.isfile(src_file):
                        dst_file = os.path.join(dst, filename)
                        shutil.copy2(src_file, dst_file)
                        self._fix_data_ownership(dst_file)
                        copied.append(filename)
                dest_props = os.path.join(dst, "server.properties")
                self._ensure_accepts_transfers(dest_props)
                ensure_quiet_rcon_properties(dest_props, True)
                self._fix_data_ownership(dest_props)
                self._apply_resourcepack_to_properties(dest_props)
                self._apply_no_connection_throttle_to_dir(dst)
            except OSError as exc:
                raise ActionError(f"No se pudo sincronizar la instancia: {exc}", 500) from exc
            label = defn.get("worldName") or defn.get("name") or instance_id
            detail = ", ".join(copied) if copied else "sin mods/plugins/config que copiar"
            self._add_action_log("info", f"Instancia secundaria «{label}» sincronizada desde el servidor principal ({detail}).")
        return {"copied": copied}

    def dismiss_watchdog_alert(self) -> dict:
        with self._state_lock:
            self._watchdog_alert = None
        return {}

    def _set_last_error(self, source: str, message: str, operation: str | None = None, extra: dict | None = None) -> dict:
        entry = {
            "id": secrets.token_hex(6),
            "source": str(source or "panel"),
            "operation": str(operation or source or "Operación"),
            "message": str(message or "Error inesperado."),
            "at": utc_now_iso(),
        }
        if isinstance(extra, dict):
            entry.update(extra)
        with self._state_lock:
            self._last_error = entry
        extras = getattr(self, "extras", None)
        if extras is not None:
            try:
                extras.on_error(entry["operation"], entry["message"])
            except Exception:
                pass
        return entry

    def dismiss_last_error(self) -> dict:
        with self._state_lock:
            self._last_error = None
        return {}

    def _clear_last_error(self) -> None:
        with self._state_lock:
            self._last_error = None

    # ----------------------------- datapacks ------------------------------
    def _datapacks_world_options(self) -> list[dict]:
        with self._state_lock:
            active_id = self._worlds_active_id
            items = copy.deepcopy(self._worlds_items)
        active = next((w for w in items if w.get("id") == active_id), None)
        active_name = (active.get("name") if active else None) or "Mundo principal"
        options = [
            {
                "id": GLOBAL_DATAPACKS_ID,
                "name": "Datapacks globales (todos los mundos)",
                "active": False,
                "global": True,
            },
            {"id": active_id, "name": active_name, "active": True, "global": False},
        ]
        for item in items:
            if item.get("id") != active_id:
                options.append({
                    "id": item.get("id"),
                    "name": item.get("name") or item.get("id"),
                    "active": False,
                    "global": False,
                })
        return options

    def _global_datapacks_dir(self) -> str:
        return os.path.join(self.data_dir, WORLDS_STATE_SUBDIR, GLOBAL_DATAPACKS_SUBDIR)

    def _global_datapacks_manifest_path(self) -> str:
        return os.path.join(self.data_dir, WORLDS_STATE_SUBDIR, GLOBAL_DATAPACKS_MANIFEST)

    def _global_datapack_names(self) -> list[str]:
        return [entry["name"] for entry in self._datapack_entries(self._global_datapacks_dir())]

    def _load_global_datapacks_manifest(self) -> None:
        names = None
        try:
            with open(self._global_datapacks_manifest_path(), "r", encoding="utf-8") as handle:
                data = json.load(handle)
            if isinstance(data, dict) and isinstance(data.get("datapacks"), list):
                names = [str(n) for n in data["datapacks"] if isinstance(n, str) and n.strip()]
            elif isinstance(data, list):
                names = [str(n) for n in data if isinstance(n, str) and n.strip()]
        except OSError:
            names = None
        except Exception:
            names = None
        with self._state_lock:
            if names is None:
                # Sin manifiesto todavía: lo que haya en la carpeta global se
                # considera ya sincronizado en los mundos.
                self._global_datapacks_manifest = self._global_datapack_names()
            else:
                self._global_datapacks_manifest = names

    def _save_global_datapacks_manifest(self, names: list[str]) -> None:
        path = self._global_datapacks_manifest_path()
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(
                    {"version": 1, "datapacks": sorted(names, key=lambda value: value.lower())},
                    handle,
                    ensure_ascii=False,
                    indent=2,
                )
            os.replace(tmp, path)
        except OSError as exc:
            print(f"[bloque-central] Aviso guardando manifiesto de datapacks globales: {exc}", flush=True)

    def _world_datapack_targets(self) -> list[tuple[str, str]]:
        """Devuelve (etiqueta, carpeta datapacks) de todos los mundos conocidos."""
        with self._state_lock:
            level = self._level_name or "world"
            active_id = self._worlds_active_id
            items = copy.deepcopy(self._worlds_items)
            instances = copy.deepcopy(self._instances_items)
        if not LEVEL_NAME_RE.match(level):
            level = "world"
        targets = [
            ("mundo activo", os.path.join(self.data_dir, level, "datapacks")),
        ]
        storage_root = self._worlds_storage_root()
        for item in items:
            world_id = item.get("id")
            if not world_id or world_id == active_id:
                continue
            world_root = os.path.join(storage_root, world_id, level)
            if os.path.isdir(world_root):
                label = item.get("name") or world_id
                targets.append((f"mundo guardado «{label}»", os.path.join(world_root, "datapacks")))
        for defn in instances:
            instance_id = defn.get("id")
            if not instance_id:
                continue
            world_root = os.path.join(self._secondary_data_dir(instance_id), level)
            if os.path.isdir(world_root):
                label = defn.get("worldName") or defn.get("name") or instance_id
                targets.append((f"instancia «{label}»", os.path.join(world_root, "datapacks")))
        return targets

    def _sync_global_datapacks(self, removed_names=None) -> dict:
        """Copia los datapacks globales a todos los mundos y quita los eliminados."""
        with self._datapacks_lock:
            global_dir = self._global_datapacks_dir()
            global_names = self._global_datapack_names()
            with self._state_lock:
                previous = set(self._global_datapacks_manifest or [])
            current = set(global_names)
            remove_names = sorted((previous - current) | (set(removed_names or []) - current))
            copied = 0
            failed = 0
            targets = self._world_datapack_targets()
            if global_names or remove_names:
                for label, datapacks_dir in targets:
                    try:
                        if not global_names and not os.path.isdir(datapacks_dir):
                            continue
                        world_root = os.path.dirname(datapacks_dir)
                        os.makedirs(datapacks_dir, exist_ok=True)
                        # El add-on corre como root: si creó world/ o world/datapacks
                        # (mundo nuevo), hay que devolvérselos al usuario de mc-server
                        # o Paper fallará con AccessDeniedException en session.lock.
                        if world_root:
                            self._fix_data_ownership(world_root, recursive=False)
                        self._fix_data_ownership(datapacks_dir, recursive=True)
                        for name in remove_names:
                            target = os.path.join(datapacks_dir, name)
                            if os.path.lexists(target):
                                self._remove_path(target)
                        for name in global_names:
                            src = os.path.join(global_dir, name)
                            if not os.path.isfile(src):
                                continue
                            dst = os.path.join(datapacks_dir, name)
                            tmp = dst + ".bc.tmp"
                            shutil.copy2(src, tmp)
                            os.replace(tmp, dst)
                            copied += 1
                    except OSError as exc:
                        failed += 1
                        print(
                            f"[bloque-central] Aviso aplicando datapacks globales en {label}: {exc}",
                            flush=True,
                        )
            with self._state_lock:
                self._global_datapacks_manifest = list(global_names)
            self._save_global_datapacks_manifest(global_names)
            return {
                "worlds": len(targets),
                "copied": copied,
                "removed": len(remove_names),
                "failed": failed,
            }

    def _resolve_world_datapack_dir(self, raw_world_id=None):
        with self._state_lock:
            active_id = self._worlds_active_id
            items = copy.deepcopy(self._worlds_items)
        active = next((w for w in items if w.get("id") == active_id), None)
        active_name = (active.get("name") if active else None) or "Mundo principal"
        level = self._safe_level_name()
        world_id = str(raw_world_id if raw_world_id is not None else "").strip() or active_id
        if world_id == GLOBAL_DATAPACKS_ID:
            return GLOBAL_DATAPACKS_ID, "Datapacks globales", self._global_datapacks_dir(), True
        if world_id == active_id:
            world_root = os.path.join(self.data_dir, level)
            world_name = active_name
            is_active = True
        else:
            item = next((w for w in items if w.get("id") == world_id), None)
            if item is None:
                raise ActionError("El mundo seleccionado no existe.", 404)
            world_root = os.path.join(self._worlds_storage_root(), world_id, level)
            world_name = item.get("name") or world_id
            is_active = False
        return world_id, world_name, os.path.join(world_root, "datapacks"), is_active

    def _datapack_entries(self, datapacks_dir: str) -> list[dict]:
        entries = []
        if not os.path.isdir(datapacks_dir):
            return entries
        try:
            names = sorted(os.listdir(datapacks_dir), key=lambda value: value.lower())
        except OSError:
            return entries
        for name in names:
            if name.startswith("."):
                continue
            full = os.path.join(datapacks_dir, name)
            if os.path.isdir(full):
                total = 0
                for base, _dirs, files in os.walk(full):
                    for filename in files:
                        try:
                            total += os.path.getsize(os.path.join(base, filename))
                        except OSError:
                            pass
                entries.append({"name": name, "type": "folder", "sizeBytes": total})
            elif name.lower().endswith(".zip"):
                try:
                    size = os.path.getsize(full)
                except OSError:
                    size = 0
                entries.append({"name": name, "type": "zip", "sizeBytes": size})
        return entries

    def list_datapacks(self, raw_world_id=None) -> dict:
        world_id, world_name, datapacks_dir, is_active = self._resolve_world_datapack_dir(raw_world_id)
        is_global = world_id == GLOBAL_DATAPACKS_ID
        entries = self._datapack_entries(datapacks_dir)
        if is_global:
            for entry in entries:
                entry["global"] = True
        else:
            global_names = set(self._global_datapack_names())
            for entry in entries:
                entry["global"] = entry["name"] in global_names
        return {
            "worldId": world_id,
            "worldName": world_name,
            "global": is_global,
            "activeWorld": is_active,
            "worlds": self._datapacks_world_options(),
            "datapacks": entries,
        }

    def upload_datapack(self, raw_world_id, raw_filename, raw_base64, overwrite: bool = False) -> dict:
        with self._datapacks_lock:
            return self._upload_datapack_locked(raw_world_id, raw_filename, raw_base64, overwrite)

    def _upload_datapack_locked(self, raw_world_id, raw_filename, raw_base64, overwrite: bool = False) -> dict:
        world_id, world_name, datapacks_dir, is_active = self._resolve_world_datapack_dir(raw_world_id)
        is_global = world_id == GLOBAL_DATAPACKS_ID
        filename = str(raw_filename or "").strip()
        if (
            not filename
            or "/" in filename
            or "\\" in filename
            or ".." in filename
            or not DATAPACK_NAME_RE.match(filename)
        ):
            raise ActionError(
                "Nombre de datapack inválido. Usa un archivo .zip sin rutas (letras, números, espacios, guion o guion bajo).",
                400,
            )
        encoded = str(raw_base64 or "").strip()
        if encoded.startswith("data:") and "," in encoded:
            encoded = encoded.split(",", 1)[1]
        if not encoded:
            raise ActionError("No se recibió el archivo del datapack.", 400)
        try:
            data = base64.b64decode(encoded, validate=True)
        except Exception:
            raise ActionError("El archivo del datapack no es base64 válido.", 400)
        if not data:
            raise ActionError("El archivo del datapack está vacío.", 400)
        if len(data) > DATAPACK_MAX_BYTES:
            raise ActionError(
                f"El datapack supera el máximo permitido de {DATAPACK_MAX_BYTES // (1024 * 1024)} MB.",
                413,
            )
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                names = archive.namelist()
                if "pack.mcmeta" not in names:
                    raise ActionError(
                        "El archivo no parece un datapack válido: falta pack.mcmeta en la raíz del ZIP.",
                        400,
                    )
                meta_text = archive.read("pack.mcmeta").decode("utf-8", "replace")
                try:
                    meta = json.loads(meta_text)
                except Exception:
                    raise ActionError("pack.mcmeta no contiene JSON válido.", 400)
                if not isinstance(meta, dict) or not isinstance(meta.get("pack"), dict):
                    raise ActionError("pack.mcmeta no tiene el formato de datapack esperado.", 400)
        except zipfile.BadZipFile:
            raise ActionError("El archivo no es un ZIP válido.", 400)
        if not is_global and filename in set(self._global_datapack_names()):
            raise ActionError(
                f"«{filename}» ya existe como datapack global. Gestiónalo desde «Datapacks globales» o usa otro nombre.",
                409,
            )
        dest = os.path.join(datapacks_dir, filename)
        if os.path.exists(dest) and not overwrite:
            raise ActionError(f"Ya existe un datapack llamado «{filename}». Bórralo primero o usa otro nombre.", 409)
        if os.path.exists(dest):
            self._backup_datapack_target(dest, "pre-overwrite")
        try:
            os.makedirs(datapacks_dir, exist_ok=True)
            tmp = dest + ".tmp"
            with open(tmp, "wb") as handle:
                handle.write(data)
            os.replace(tmp, dest)
        except OSError as exc:
            raise ActionError(f"No se pudo guardar el datapack: {exc}", 500) from exc
        if not is_global:
            # Si el mundo activo aún no tenía carpeta, os.makedirs la creó como root.
            self._fix_data_ownership(os.path.dirname(datapacks_dir), recursive=False)
            self._fix_data_ownership(datapacks_dir, recursive=True)
        if is_global:
            summary = self._sync_global_datapacks()
            self._add_action_log(
                "info",
                f"Datapack global «{filename}» subido y aplicado a {summary['worlds']} mundo(s).",
            )
        else:
            self._add_action_log("info", f"Datapack «{filename}» subido al mundo «{world_name}».")
        return {
            "worldId": world_id,
            "global": is_global,
            "name": filename,
            "needsRestart": is_active,
            "datapacks": self._datapack_entries(datapacks_dir),
        }

    def delete_datapack(self, raw_world_id, raw_name) -> dict:
        with self._datapacks_lock:
            return self._delete_datapack_locked(raw_world_id, raw_name)

    def _delete_datapack_locked(self, raw_world_id, raw_name) -> dict:
        world_id, world_name, datapacks_dir, is_active = self._resolve_world_datapack_dir(raw_world_id)
        is_global = world_id == GLOBAL_DATAPACKS_ID
        name = str(raw_name or "").strip()
        if not name or "/" in name or "\\" in name or name in (".", "..") or name.startswith("."):
            raise ActionError("Nombre de datapack inválido.", 400)
        if not is_global and name in set(self._global_datapack_names()):
            raise ActionError(
                f"«{name}» es un datapack global y se aplica a todos los mundos. Elimínalo desde «Datapacks globales».",
                409,
            )
        target = os.path.join(datapacks_dir, name)
        if not os.path.exists(target):
            raise ActionError("El datapack no existe.", 404)
        self._backup_datapack_target(target, "pre-delete")
        try:
            self._remove_path(target)
        except OSError as exc:
            raise ActionError(f"No se pudo eliminar el datapack: {exc}", 500) from exc
        if is_global:
            summary = self._sync_global_datapacks(removed_names=[name])
            self._add_action_log(
                "info",
                f"Datapack global «{name}» eliminado de {summary['worlds']} mundo(s).",
            )
        else:
            self._add_action_log("info", f"Datapack «{name}» eliminado del mundo «{world_name}».")
        return {
            "worldId": world_id,
            "global": is_global,
            "name": name,
            "needsRestart": is_active,
            "datapacks": self._datapack_entries(datapacks_dir),
        }

    # ----------------------------- resource pack --------------------------
    def _resourcepack_dir(self) -> str:
        return os.path.join(self.data_dir, WORLDS_STATE_SUBDIR, RESOURCEPACK_SUBDIR)

    def _resourcepack_file_path(self) -> str:
        return os.path.join(self._resourcepack_dir(), RESOURCEPACK_STORED_NAME)

    def _resourcepack_meta_path(self) -> str:
        return os.path.join(self.data_dir, WORLDS_STATE_SUBDIR, RESOURCEPACK_STATE_FILENAME)

    def _default_resourcepack_meta(self) -> dict:
        return {
            "version": 1,
            "enabled": False,
            "filename": None,
            "sizeBytes": 0,
            "sha1": "",
            "uploadedAt": None,
            "required": False,
            "prompt": "",
            "urlMode": "auto",
            "baseUrl": "",
            "customUrl": "",
            "token": "",
        }

    def _load_resourcepack_meta(self) -> None:
        meta = self._default_resourcepack_meta()
        raw = None
        try:
            with open(self._resourcepack_meta_path(), "r", encoding="utf-8") as handle:
                raw = json.load(handle)
        except Exception:
            raw = None
        if isinstance(raw, dict):
            meta["enabled"] = bool(raw.get("enabled"))
            filename = raw.get("filename")
            if (
                isinstance(filename, str)
                and filename.strip()
                and "/" not in filename
                and "\\" not in filename
                and ".." not in filename
            ):
                meta["filename"] = filename.strip()
            try:
                meta["sizeBytes"] = max(0, int(raw.get("sizeBytes") or 0))
            except (TypeError, ValueError):
                meta["sizeBytes"] = 0
            sha1 = str(raw.get("sha1") or "").strip().lower()
            if re.fullmatch(r"[0-9a-f]{40}", sha1):
                meta["sha1"] = sha1
            uploaded_at = raw.get("uploadedAt")
            if isinstance(uploaded_at, str) and uploaded_at.strip():
                meta["uploadedAt"] = uploaded_at.strip()
            meta["required"] = bool(raw.get("required"))
            prompt = raw.get("prompt")
            if isinstance(prompt, str):
                meta["prompt"] = " ".join(prompt.split()).strip()[:RESOURCEPACK_PROMPT_MAX]
            meta["urlMode"] = "custom" if str(raw.get("urlMode") or "").strip().lower() == "custom" else "auto"
            base_url = str(raw.get("baseUrl") or "").strip().rstrip("/")
            if base_url.startswith(("http://", "https://")):
                meta["baseUrl"] = base_url[:300]
            custom_url = str(raw.get("customUrl") or "").strip()
            if custom_url:
                meta["customUrl"] = custom_url[:600]
            token = str(raw.get("token") or "").strip()
            if re.fullmatch(r"[A-Za-z0-9_-]{16,128}", token):
                meta["token"] = token
        with self._resourcepack_lock:
            self._resourcepack_meta = meta

    def _persist_resourcepack_meta_locked(self) -> None:
        path = self._resourcepack_meta_path()
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(self._resourcepack_meta, handle, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        except OSError as exc:
            raise ActionError(f"No se pudo guardar la configuración del resource pack: {exc}", 500) from exc

    def _resourcepack_has_file(self) -> bool:
        return os.path.isfile(self._resourcepack_file_path())

    def _resourcepack_detected_base_urls(self) -> list[dict]:
        """Túneles HTTP/HTTPS de playit.gg que apuntan al puerto público del panel."""
        with self._state_lock:
            playit_state = copy.deepcopy(self._playit_state) if isinstance(self._playit_state, dict) else {}
        tunnels = playit_state.get("tunnels") if isinstance(playit_state.get("tunnels"), list) else []
        found: list[dict] = []
        seen: set[str] = set()
        for tunnel in tunnels:
            if not isinstance(tunnel, dict):
                continue
            try:
                local_port = int(tunnel.get("localPort"))
            except (TypeError, ValueError):
                continue
            if local_port != PANEL_PUBLIC_PORT:
                continue
            tunnel_type = str(tunnel.get("tunnelType") or "").lower()
            proto = str(tunnel.get("proto") or "").lower()
            if not (tunnel_type in ("https", "http") or "http" in proto):
                continue
            domain = str(tunnel.get("domain") or "").strip().lower()
            if not domain or domain in seen:
                continue
            scheme = "https" if (tunnel_type == "https" or "https" in proto) else "http"
            seen.add(domain)
            found.append({
                "url": f"{scheme}://{domain}",
                "domain": domain,
                "name": str(tunnel.get("name") or domain),
                "active": bool(tunnel.get("active")),
                "tunnelId": str(tunnel.get("id") or ""),
                "tunnelType": tunnel_type or proto,
            })
        found.sort(key=lambda item: (not item["active"], item["url"]))
        return found

    def _resourcepack_effective_url(self, meta: dict) -> str:
        if meta.get("urlMode") == "custom":
            return str(meta.get("customUrl") or "").strip()
        if not meta.get("filename") or not meta.get("token"):
            return ""
        base = str(meta.get("baseUrl") or "").strip().rstrip("/")
        if not base:
            detected = self._resourcepack_detected_base_urls()
            base = detected[0]["url"] if detected else ""
        if not base:
            return ""
        return f"{base}/resourcepack/{meta['token']}/{quote(str(meta['filename']))}"

    def _resourcepack_expected_properties(self, meta: dict, required_allowed: bool = True) -> dict:
        enabled = bool(meta.get("enabled")) and self._resourcepack_has_file()
        url = self._resourcepack_effective_url(meta) if enabled else ""
        sha1 = str(meta.get("sha1") or "").strip().lower() if url else ""
        required = (bool(meta.get("required")) and required_allowed) if url else False
        prompt_json = resourcepack_prompt_json(meta.get("prompt") or "") if url else ""
        prompt_value = resourcepack_properties_escape(prompt_json) if url else ""
        return {
            "resource-pack": url,
            "resource-pack-sha1": sha1,
            "require-resource-pack": "true" if required else "false",
            "resource-pack-prompt": prompt_value,
            "resource-pack-id": resourcepack_pack_id(sha1) if (url and sha1) else "",
        }

    def _resourcepack_applied_info(self, meta: dict) -> dict:
        props = read_server_properties(os.path.join(self.data_dir, "server.properties"))
        expected = self._resourcepack_expected_properties(meta)
        applied = {
            "url": props.get("resource-pack", ""),
            "sha1": props.get("resource-pack-sha1", ""),
            "required": props.get("require-resource-pack", "false").strip().lower() == "true",
            "hasPrompt": bool(props.get("resource-pack-prompt", "").strip()),
        }
        applied["matches"] = all([
            applied["url"] == expected["resource-pack"],
            applied["sha1"] == expected["resource-pack-sha1"],
            applied["required"] == (expected["require-resource-pack"] == "true"),
            props.get("resource-pack-prompt", "") == expected["resource-pack-prompt"],
            props.get("resource-pack-id", "") == expected["resource-pack-id"],
        ])
        return applied

    def _secondary_properties_paths(self) -> list[str]:
        with self._state_lock:
            instances = copy.deepcopy(self._instances_items)
        paths: list[str] = []
        for defn in instances:
            instance_id = defn.get("id")
            if not instance_id:
                continue
            data_dir = self._secondary_data_dir(instance_id)
            if os.path.isdir(data_dir):
                paths.append(os.path.join(data_dir, "server.properties"))
        return paths

    def _apply_no_connection_throttle_to_dir(self, data_dir: str) -> list[str]:
        """Desactiva el throttle de conexiones en bukkit.yml y spigot.yml de una carpeta de datos."""
        changed: list[str] = []
        for name in ("bukkit.yml", "spigot.yml"):
            path = os.path.join(data_dir, name)
            try:
                if ensure_spigot_connection_throttle_disabled(path):
                    self._fix_data_ownership(path)
                    changed.append(path)
            except Exception as exc:  # pragma: no cover - defensivo
                print(f"[bloque-central] Aviso actualizando {path}: {exc}", flush=True)
        return changed

    def _apply_no_connection_throttle_primary(self) -> list[str]:
        changed = self._apply_no_connection_throttle_to_dir(self.data_dir)
        if changed:
            self._add_action_log(
                "info",
                "Throttle de conexiones desactivado en bukkit.yml/spigot.yml (connection-throttle: -1) para permitir transferencias y conexiones vía playit.gg.",
            )
        return changed

    def _apply_resourcepack_to_properties(self, properties_path: str) -> bool:
        """Escribe en server.properties de una secundaria el resource pack configurado.

        En las instancias secundarias el pack se ofrece pero nunca es obligatorio:
        así nadie queda bloqueado al ser transferido al mundo de espera (por ejemplo
        si su cliente no vuelve a mostrar el prompt o falla la descarga).
        """
        with self._resourcepack_lock:
            meta = copy.deepcopy(self._resourcepack_meta)
        expected = self._resourcepack_expected_properties(meta, required_allowed=False)
        raw_prompt = resourcepack_prompt_json(meta.get("prompt") or "") if expected["resource-pack"] else ""
        changed = write_resourcepack_properties(
            properties_path,
            url=expected["resource-pack"],
            sha1=expected["resource-pack-sha1"],
            required=False,
            prompt=raw_prompt,
            pack_id=expected["resource-pack-id"],
        )
        self._fix_data_ownership(properties_path)
        return changed

    def _write_resourcepack_to_server_properties(self) -> list[str]:
        """Aplica el resource pack al server.properties del principal y de las secundarias."""
        with self._resourcepack_lock:
            meta = copy.deepcopy(self._resourcepack_meta)
        expected_primary = self._resourcepack_expected_properties(meta, required_allowed=True)
        expected_secondary = self._resourcepack_expected_properties(meta, required_allowed=False)
        raw_prompt = resourcepack_prompt_json(meta.get("prompt") or "") if expected_primary["resource-pack"] else ""

        def _kwargs(expected: dict) -> dict:
            return {
                "url": expected["resource-pack"],
                "sha1": expected["resource-pack-sha1"],
                "required": expected["require-resource-pack"] == "true",
                "prompt": raw_prompt,
                "pack_id": expected["resource-pack-id"],
            }

        primary = os.path.join(self.data_dir, "server.properties")
        try:
            write_resourcepack_properties(primary, **_kwargs(expected_primary))
        except Exception as exc:
            raise ActionError(f"No se pudo actualizar server.properties: {exc}", 500) from exc
        self._fix_data_ownership(primary)
        updated = [primary]
        for path in self._secondary_properties_paths():
            try:
                write_resourcepack_properties(path, **_kwargs(expected_secondary))
                self._fix_data_ownership(path)
                updated.append(path)
            except Exception as exc:
                print(f"[bloque-central] Aviso escribiendo resource pack en {path}: {exc}", flush=True)
        return updated

    def get_resourcepack_serving_info(self) -> dict:
        """Datos para que el servidor HTTP público sirva el archivo del resource pack."""
        with self._resourcepack_lock:
            meta = copy.deepcopy(self._resourcepack_meta)
            path = self._resourcepack_file_path()
            has_file = os.path.isfile(path)
        return {
            "enabled": bool(meta.get("enabled")) and has_file,
            "token": str(meta.get("token") or ""),
            "filename": str(meta.get("filename") or ""),
            "sha1": str(meta.get("sha1") or ""),
            "path": path,
            "sizeBytes": int(meta.get("sizeBytes") or 0),
        }

    def resourcepack_state(self, refresh: bool = False) -> dict:
        if refresh:
            try:
                self.refresh_playit()
            except Exception:
                pass
        with self._resourcepack_lock:
            meta = copy.deepcopy(self._resourcepack_meta)
            has_file = self._resourcepack_has_file()
        detected = self._resourcepack_detected_base_urls()
        effective_url = self._resourcepack_effective_url(meta) if has_file else ""
        public_path = (
            f"/resourcepack/{meta['token']}/{quote(str(meta['filename']))}"
            if meta.get("token") and meta.get("filename")
            else ""
        )
        applied = self._resourcepack_applied_info(meta)
        with self._state_lock:
            panel_url = (self._compose_panel_access_locked() or {}).get("publicUrl") or ""
        return {
            "enabled": bool(meta.get("enabled")) and has_file,
            "hasPack": has_file,
            "pack": {
                "filename": meta.get("filename"),
                "sizeBytes": int(meta.get("sizeBytes") or 0),
                "sha1": meta.get("sha1") or "",
                "uploadedAt": meta.get("uploadedAt"),
            } if has_file else None,
            "required": bool(meta.get("required")),
            "prompt": meta.get("prompt") or "",
            "urlMode": meta.get("urlMode") or "auto",
            "baseUrl": meta.get("baseUrl") or "",
            "customUrl": meta.get("customUrl") or "",
            "publicPath": public_path,
            "effectiveUrl": effective_url,
            "detectedBaseUrls": detected,
            "panelPublicUrl": panel_url,
            "applied": applied,
            "limits": {
                "maxBytes": RESOURCEPACK_MAX_BYTES,
                "maxPrompt": RESOURCEPACK_PROMPT_MAX,
                "minecraftMaxBytes": 250 * 1024 * 1024,
            },
        }

    def upload_resourcepack(self, raw_filename, raw_base64) -> dict:
        filename = str(raw_filename or "").strip()
        if (
            not filename
            or "/" in filename
            or "\\" in filename
            or ".." in filename
            or not RESOURCEPACK_NAME_RE.match(filename)
        ):
            raise ActionError(
                "Nombre de resource pack inválido. Usa un archivo .zip sin rutas (letras, números, espacios, guion o guion bajo).",
                400,
            )
        encoded = str(raw_base64 or "").strip()
        if encoded.startswith("data:") and "," in encoded:
            encoded = encoded.split(",", 1)[1]
        if not encoded:
            raise ActionError("No se recibió el archivo del resource pack.", 400)
        try:
            data = base64.b64decode(encoded, validate=True)
        except Exception:
            raise ActionError("El archivo del resource pack no es base64 válido.", 400)
        if not data:
            raise ActionError("El archivo del resource pack está vacío.", 400)
        if len(data) > RESOURCEPACK_MAX_BYTES:
            raise ActionError(
                f"El resource pack supera el máximo permitido de {RESOURCEPACK_MAX_BYTES // (1024 * 1024)} MB.",
                413,
            )
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                names = archive.namelist()
                if "pack.mcmeta" not in names:
                    raise ActionError(
                        "El archivo no parece un resource pack válido: falta pack.mcmeta en la raíz del ZIP.",
                        400,
                    )
                meta_text = archive.read("pack.mcmeta").decode("utf-8", "replace")
                try:
                    mcmeta = json.loads(meta_text)
                except Exception:
                    raise ActionError("pack.mcmeta no contiene JSON válido.", 400)
                if not isinstance(mcmeta, dict) or not isinstance(mcmeta.get("pack"), dict):
                    raise ActionError("pack.mcmeta no tiene el formato de resource pack esperado.", 400)
        except zipfile.BadZipFile:
            raise ActionError("El archivo no es un ZIP válido.", 400)
        sha1 = hashlib.sha1(data).hexdigest()
        dest = self._resourcepack_file_path()
        with self._resourcepack_lock:
            try:
                os.makedirs(self._resourcepack_dir(), exist_ok=True)
                tmp = dest + ".tmp"
                with open(tmp, "wb") as handle:
                    handle.write(data)
                os.replace(tmp, dest)
            except OSError as exc:
                raise ActionError(f"No se pudo guardar el resource pack: {exc}", 500) from exc
            meta = self._resourcepack_meta
            if not meta.get("token"):
                meta["token"] = secrets.token_urlsafe(24)
            meta["enabled"] = True
            meta["filename"] = filename
            meta["sizeBytes"] = len(data)
            meta["sha1"] = sha1
            meta["uploadedAt"] = utc_now_iso()
            self._persist_resourcepack_meta_locked()
        self._add_action_log(
            "info",
            f"Resource pack «{filename}» subido ({len(data) / (1024 * 1024):.1f} MB, SHA-1 {sha1[:12]}…).",
        )
        return {"resourcepack": self.resourcepack_state(), "needsRestart": False}

    def apply_resourcepack(self, raw_required, raw_prompt=None, raw_url_mode=None, raw_base_url=None, raw_custom_url=None) -> dict:
        with self._resourcepack_lock:
            if not self._resourcepack_has_file():
                raise ActionError("Sube primero un resource pack (.zip) antes de aplicarlo.", 400)
            required = bool(raw_required)
            prompt = " ".join(str(raw_prompt or "").split()).strip()
            if len(prompt) > RESOURCEPACK_PROMPT_MAX:
                raise ActionError(
                    f"El mensaje del prompt no puede superar los {RESOURCEPACK_PROMPT_MAX} caracteres.",
                    400,
                )
            url_mode = "custom" if str(raw_url_mode or "").strip().lower() == "custom" else "auto"
            custom_url = str(raw_custom_url or "").strip()
            base_url = str(raw_base_url or "").strip().rstrip("/")
            if url_mode == "custom":
                parsed = urlparse(custom_url)
                if not custom_url or parsed.scheme not in ("http", "https") or not parsed.netloc:
                    raise ActionError(
                        "Escribe una URL personalizada válida que empiece por http:// o https://.",
                        400,
                    )
                if len(custom_url) > 600:
                    raise ActionError("La URL personalizada es demasiado larga.", 400)
            else:
                detected = self._resourcepack_detected_base_urls()
                detected_urls = {item["url"] for item in detected}
                if base_url:
                    if base_url not in detected_urls:
                        raise ActionError(
                            "El dominio elegido ya no está detectado en playit.gg. Vuelve a abrir la ventana y elige otro o usa una URL personalizada.",
                            409,
                        )
                elif not detected:
                    raise ActionError(
                        "No se detectó ningún túnel Website (HTTPS) de playit.gg apuntando al panel (127.0.0.1:18099). "
                        "Crea ese túnel en playit.gg, espera unos segundos y pulsa «Actualizar detección», o usa una URL personalizada.",
                        409,
                    )
            meta = self._resourcepack_meta
            meta["required"] = required
            meta["prompt"] = prompt
            meta["urlMode"] = url_mode
            meta["baseUrl"] = base_url if url_mode == "auto" else ""
            meta["customUrl"] = custom_url if url_mode == "custom" else ""
            meta["enabled"] = True
            self._persist_resourcepack_meta_locked()
            effective = self._resourcepack_effective_url(meta)
        updated = self._write_resourcepack_to_server_properties()
        self._add_action_log(
            "info",
            f"Resource pack aplicado en server.properties ({len(updated)} servidor(es)); obligatorio: {'sí' if required else 'no'}. URL: {effective}",
        )
        return {"resourcepack": self.resourcepack_state(), "needsRestart": bool(self._running)}

    def delete_resourcepack(self) -> dict:
        with self._resourcepack_lock:
            meta = self._resourcepack_meta
            meta.update({
                "enabled": False,
                "filename": None,
                "sizeBytes": 0,
                "sha1": "",
                "uploadedAt": None,
                "token": "",
            })
            self._persist_resourcepack_meta_locked()
            try:
                path = self._resourcepack_file_path()
                if os.path.lexists(path):
                    os.remove(path)
            except OSError as exc:
                raise ActionError(f"No se pudo eliminar el resource pack: {exc}", 500) from exc
        self._write_resourcepack_to_server_properties()
        self._add_action_log("info", "Resource pack eliminado y quitado de server.properties.")
        return {"resourcepack": self.resourcepack_state(), "needsRestart": bool(self._running)}

    # ----------------------------- apagado suave + barra de jefe ----------
    def _default_soft_state(self) -> dict:
        return {
            "active": False,
            "destinationId": None,
            "destinationName": None,
            "destinationPort": None,
            "destinationHost": None,
            "destinationTransferPort": None,
            "destinationSource": None,
            "primaryName": self.container if hasattr(self, "container") else "mc-server",
            "primaryTarget": None,
            "primaryOldPolicy": "unless-stopped",
            "bossbarText": None,
            "bossbarColor": None,
            "startedAt": None,
            "lastReturnAt": None,
            "lastDestinationId": None,
            "lastDestinationName": None,
        }

    def _soft_state_path(self) -> str:
        return os.path.join(self.data_dir, WORLDS_STATE_SUBDIR, SOFT_STATE_FILENAME)

    def _parse_soft_state(self, text):
        try:
            data = json.loads(text or "")
        except Exception:
            return None
        if not isinstance(data, dict):
            return None
        state = self._default_soft_state()
        state["active"] = bool(data.get("active"))
        dest_id = str(data.get("destinationId") or "").strip()
        state["destinationId"] = dest_id if WORLD_ID_RE.match(dest_id) else None
        for key in ("destinationName", "destinationHost", "bossbarText", "bossbarColor", "startedAt", "lastReturnAt", "lastDestinationName"):
            value = data.get(key)
            state[key] = value if isinstance(value, str) and value else None
        last_id = str(data.get("lastDestinationId") or "").strip()
        state["lastDestinationId"] = last_id if WORLD_ID_RE.match(last_id) else None
        for key in ("destinationPort", "destinationTransferPort"):
            try:
                value = int(data.get(key)) if data.get(key) is not None else None
            except (TypeError, ValueError):
                value = None
            state[key] = value if value and 1 <= value <= 65535 else None
        target = data.get("primaryTarget")
        if isinstance(target, dict) and target.get("host") and target.get("port"):
            try:
                state["primaryTarget"] = {
                    "host": normalize_transfer_host(target.get("host")),
                    "port": normalize_transfer_port(target.get("port")),
                    "source": str(target.get("source") or "playit"),
                    "tunnel": target.get("tunnel") if isinstance(target.get("tunnel"), dict) else None,
                }
            except ActionError:
                state["primaryTarget"] = None
        policy = str(data.get("primaryOldPolicy") or "").strip()
        state["primaryOldPolicy"] = policy if policy in ("no", "always", "unless-stopped", "on-failure") else "unless-stopped"
        state["destinationSource"] = str(data.get("destinationSource") or "") or None
        return state

    def _refresh_soft_meta(self) -> None:
        state = None
        try:
            with open(self._soft_state_path(), "r", encoding="utf-8") as handle:
                state = self._parse_soft_state(handle.read())
        except OSError:
            state = None
        if state is not None:
            with self._state_lock:
                self._soft_state = state

    # --- mensaje de mantenimiento + mini pasarela host ---
    def _default_maintenance_prefs(self) -> dict:
        return {
            "message1": MAINTENANCE_DEFAULT_MESSAGE1,
            "message2": MAINTENANCE_DEFAULT_MESSAGE2,
            "iconBase64": None,
        }

    def _maintenance_prefs_path(self) -> str:
        return os.path.join(self.data_dir, WORLDS_STATE_SUBDIR, "maintenance.json")

    def _maintenance_bundle_dir(self) -> str:
        return os.path.join(self.data_dir, WORLDS_STATE_SUBDIR, "maintenance")

    def _maintenance_host_bundle_dir(self) -> str:
        with self._state_lock:
            primary_host = self._primary_host_data_dir
        if primary_host:
            path = os.path.join(os.path.normpath(primary_host), WORLDS_STATE_SUBDIR, "maintenance")
            return path.replace("\\", "/")
        addon_path = self._maintenance_bundle_dir()
        if addon_path.startswith("/share/"):
            return "/mnt/data/supervisor/share/" + addon_path[len("/share/"):]
        return addon_path

    def _refresh_maintenance_meta(self) -> None:
        prefs = self._default_maintenance_prefs()
        try:
            with open(self._maintenance_prefs_path(), "r", encoding="utf-8") as handle:
                data = json.load(handle)
            if isinstance(data, dict):
                for key in ("message1", "message2"):
                    value = data.get(key)
                    if isinstance(value, str):
                        value = re.sub(r"[\r\n]+", " ", value).strip()
                        if key == "message1" and not value:
                            value = MAINTENANCE_DEFAULT_MESSAGE1
                        if len(value) <= 60:
                            prefs[key] = value
                icon = data.get("iconBase64")
                if isinstance(icon, str) and icon.strip() and len(icon) <= 500000:
                    prefs["iconBase64"] = icon.strip()
        except FileNotFoundError:
            pass
        except Exception as exc:
            print(f"[bloque-central] Aviso leyendo {self._maintenance_prefs_path()}: {exc}", flush=True)
        with self._state_lock:
            self._maintenance_prefs = prefs

    def _persist_maintenance_prefs(self) -> None:
        with self._state_lock:
            payload = copy.deepcopy(self._maintenance_prefs)
        path = self._maintenance_prefs_path()
        tmp = path + ".tmp"
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        except OSError as exc:
            raise RuntimeError(f"No se pudo guardar {path}: {exc}") from exc

    def _apply_maintenance_update_payload(self, payload: dict, base: dict) -> dict:
        prefs = copy.deepcopy(base or self._default_maintenance_prefs())
        if "message1" in payload and payload.get("message1") is not None:
            line = re.sub(r"[\r\n]+", " ", str(payload.get("message1"))).strip()
            if not line:
                line = MAINTENANCE_DEFAULT_MESSAGE1
            if len(line) > 60:
                raise ActionError("La primera línea del mensaje de mantenimiento no puede superar los 60 caracteres.", 400)
            prefs["message1"] = line
        if "message2" in payload and payload.get("message2") is not None:
            line = re.sub(r"[\r\n]+", " ", str(payload.get("message2"))).strip()
            if len(line) > 60:
                raise ActionError("La segunda línea del mensaje de mantenimiento no puede superar los 60 caracteres.", 400)
            prefs["message2"] = line
        if payload.get("removeIcon"):
            prefs["iconBase64"] = None
        elif payload.get("iconBase64") not in (None, ""):
            icon_bytes = decode_server_icon(payload.get("iconBase64"))
            prefs["iconBase64"] = base64.b64encode(icon_bytes).decode("ascii")
        return prefs

    def _write_maintenance_bundle(self, standby_port: int, prefs: dict) -> None:
        bundle_dir = self._maintenance_bundle_dir()
        os.makedirs(bundle_dir, exist_ok=True)
        script_src = os.path.join(os.path.dirname(os.path.abspath(__file__)), MAINTENANCE_SCRIPT_NAME)
        if not os.path.isfile(script_src):
            raise RuntimeError(f"No se encontró el script de mantenimiento: {script_src}")
        script_dst = os.path.join(bundle_dir, MAINTENANCE_SCRIPT_NAME)
        try:
            shutil.copyfile(script_src, script_dst)
            with open(script_dst, "r", encoding="utf-8") as handle:
                script_text = handle.read()
            with open(script_dst, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(script_text)
        except OSError as exc:
            raise RuntimeError(f"No se pudo preparar el script de mantenimiento: {exc}") from exc
        icon_base64 = prefs.get("iconBase64")
        if not icon_base64:
            icon_path = os.path.join(self.data_dir, SERVER_ICON_FILENAME)
            try:
                if os.path.isfile(icon_path):
                    with open(icon_path, "rb") as handle:
                        icon_base64 = base64.b64encode(handle.read()).decode("ascii")
            except OSError:
                icon_base64 = None
        config = {
            "listenHost": "0.0.0.0",
            "listenPort": int(self._primary_port or MINECRAFT_PORT),
            "standbyHost": "127.0.0.1",
            "standbyPort": int(standby_port or 25566),
            "message1": prefs.get("message1") or MAINTENANCE_DEFAULT_MESSAGE1,
            "message2": prefs.get("message2") if prefs.get("message2") is not None else MAINTENANCE_DEFAULT_MESSAGE2,
            "iconBase64": icon_base64,
            "versionName": "Mantenimiento",
            "sampleName": "§7Mantenimiento",
            "offlineMessage": MAINTENANCE_DEFAULT_OFFLINE,
        }
        config_path = os.path.join(bundle_dir, "config.json")
        tmp = config_path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(config, handle, ensure_ascii=False, indent=2)
            os.replace(tmp, config_path)
        except OSError as exc:
            raise RuntimeError(f"No se pudo escribir {config_path}: {exc}") from exc

    def _maintenance_is_running(self) -> bool:
        try:
            inspect = self.docker.inspect(MAINTENANCE_CONTAINER_NAME)
            return bool(((inspect.get("State") or {}).get("Running")))
        except DockerError:
            return False

    def _stop_maintenance_gateway(self, remove: bool = True) -> None:
        try:
            inspect = self.docker.inspect(MAINTENANCE_CONTAINER_NAME)
            if ((inspect.get("State") or {}).get("Running")):
                self.docker.stop(MAINTENANCE_CONTAINER_NAME, timeout=4)
        except DockerError:
            pass
        if remove:
            try:
                self.docker.remove(MAINTENANCE_CONTAINER_NAME, force=True)
            except DockerError:
                pass

    def _detect_addon_image(self):
        """Obtiene la imagen local del propio add-on para reutilizarla sin descargar nada."""
        if self._addon_image_ref:
            return self._addon_image_ref
        candidates = []
        hostname = os.environ.get("HOSTNAME") or ""
        if hostname:
            candidates.append(hostname)
        try:
            detected = socket.gethostname()
            if detected:
                candidates.append(detected)
        except Exception:
            pass
        # Nombres habituales del contenedor del add-on en Home Assistant.
        candidates.extend([
            "addon_local_bloque_central",
            "local_bloque_central",
            "local-bloque-central",
            "addon_bloque_central",
            "bloque_central",
        ])
        seen = set()
        for candidate in candidates:
            candidate = str(candidate).strip()
            if not candidate or candidate in seen:
                continue
            seen.add(candidate)
            try:
                inspect = self.docker.inspect(candidate)
            except DockerError:
                continue
            image = str(
                inspect.get("Image")
                or (inspect.get("Config") or {}).get("Image")
                or ""
            ).strip()
            if image:
                self._addon_image_ref = image
                return image
        return None

    def _maintenance_flag_path(self, name: str) -> str:
        return os.path.join(self._maintenance_bundle_dir(), name)

    def _drain_maintenance_gateway(self, timeout: float = 4.0) -> bool:
        """Pide a la pasarela que cierre el puerto de escucha pero mantenga las conexiones activas."""
        if not self._maintenance_is_running():
            return False
        drain = self._maintenance_flag_path("drain.flag")
        drained = self._maintenance_flag_path("drained.flag")
        try:
            if os.path.exists(drained):
                os.remove(drained)
            with open(drain, "w", encoding="utf-8") as handle:
                handle.write("1")
        except OSError:
            return False
        deadline = time.time() + timeout
        while time.time() < deadline and not self._stop_event.is_set():
            if os.path.isfile(drained):
                return True
            time.sleep(0.1)
        return os.path.isfile(drained)

    def _start_maintenance_gateway(self, standby_port: int, prefs: dict) -> None:
        self._write_maintenance_bundle(standby_port, prefs)
        for flag in ("drain.flag", "drained.flag"):
            try:
                flag_path = self._maintenance_flag_path(flag)
                if os.path.exists(flag_path):
                    os.remove(flag_path)
            except OSError:
                pass
        host_bundle = self._maintenance_host_bundle_dir()
        # La imagen del add-on ya está en el Docker local (está basada en python:3.12-alpine)
        # y trae Python; así no hace falta descargar ni tener la etiqueta python:3.12-alpine.
        image_ref = self._detect_addon_image()
        if not image_ref:
            image_ref = "python:3.12-alpine"
            try:
                self.docker.pull_image(image_ref)
            except Exception:
                pass
        body = {
            "Image": image_ref,
            "Cmd": ["python3", "-S", "-B", "/app/" + MAINTENANCE_SCRIPT_NAME],
            "WorkingDir": "/app",
            "Labels": {
                "bloque-central.managed": "true",
                "bloque-central.role": "maintenance",
            },
            "HostConfig": {
                "Binds": [f"{host_bundle}:/app:rw"],
                "NetworkMode": "host",
                "Memory": MAINTENANCE_MEMORY_BYTES,
                "MemorySwap": MAINTENANCE_MEMORY_BYTES,
                "RestartPolicy": {"Name": "no", "MaximumRetryCount": 0},
            },
        }
        try:
            self.docker.remove(MAINTENANCE_CONTAINER_NAME, force=True)
        except DockerError:
            pass
        listen_port = int(self._primary_port or MINECRAFT_PORT)
        last_error = None
        for _attempt in range(6):
            try:
                self.docker.create_container(MAINTENANCE_CONTAINER_NAME, body)
                self.docker.start(MAINTENANCE_CONTAINER_NAME)
            except DockerError as exc:
                last_error = str(exc)
                try:
                    self.docker.remove(MAINTENANCE_CONTAINER_NAME, force=True)
                except DockerError:
                    pass
                time.sleep(0.5)
                continue
            time.sleep(0.35)
            running = self._maintenance_is_running()
            listening = self._gateway_listening_check(listen_port) if running else False
            # Si el contenedor sigue arrancando (Python tarda un poco), esperar un momento a que escuche.
            deadline = time.time() + 3.0
            while running and listening is False and time.time() < deadline:
                time.sleep(0.25)
                running = self._maintenance_is_running()
                listening = self._gateway_listening_check(listen_port) if running else False
            if running and listening is not False:
                with self._state_lock:
                    self._gateway_runtime = {"running": True, "listening": listening, "checkedAt": utc_now_iso()}
                    self._gateway_alert = None
                return
            logs = ""
            try:
                logs = (self.docker.logs(MAINTENANCE_CONTAINER_NAME, tail=20) or "").strip()
            except DockerError:
                logs = ""
            if running:
                last_error = f"la pasarela arrancó pero no está escuchando en el puerto {listen_port}"
            else:
                last_error = f"el contenedor se detuvo al arrancar (¿puerto {listen_port} ocupado?)"
            if logs:
                last_error += f": {logs[-300:]}"
            try:
                self.docker.remove(MAINTENANCE_CONTAINER_NAME, force=True)
            except DockerError:
                pass
            time.sleep(0.6)
        raise RuntimeError(f"No se pudo iniciar la pasarela de mantenimiento: {last_error or 'error desconocido'}")

    def _gateway_listening_check(self, port: int):
        """Comprueba desde dentro de la pasarela que acepta conexiones TCP en su puerto.

        Devuelve True/False, o None si no se pudo comprobar (p. ej. Docker exec no disponible).
        """
        if not self._maintenance_is_running():
            return False
        code = (
            "import socket,sys;"
            "s=socket.create_connection(('127.0.0.1', int(sys.argv[1])), 2.0);"
            "s.close();print('OK')"
        )
        try:
            output = self.docker.exec_run(
                MAINTENANCE_CONTAINER_NAME,
                ["python3", "-S", "-c", code, str(int(port))],
                timeout=6.0,
            )
            return "OK" in (output or "")
        except DockerError:
            return None

    def _main_tunnel_container_conflict(self, primary_port: int):
        """Detecta si el túnel principal de playit apunta al contenedor mc-server en vez de al host."""
        with self._state_lock:
            tunnels = copy.deepcopy(self._playit_state.get("tunnels") or []) if isinstance(self._playit_state, dict) else []
            ips = set(self._primary_container_ips or set())
            names = set(self._primary_container_names or set())
        for tunnel in tunnels:
            if not isinstance(tunnel, dict) or not tunnel.get("active"):
                continue
            if tunnel.get("localPort") != primary_port:
                continue
            tunnel_type = str(tunnel.get("tunnelType") or "").lower()
            if tunnel_type in ("https", "http"):
                continue
            local_ip = str(tunnel.get("localIp") or "").strip()
            key = local_ip.lower()
            if key and (key in ips or key in names):
                return {"tunnel": tunnel, "localIp": local_ip}
        return None

    def repair_maintenance_gateway(self) -> dict:
        with self._state_lock:
            if not self._soft_state.get("active"):
                raise ActionError("No hay ningún apagado suave activo.", 409)
            dest_port = int(self._soft_state.get("destinationPort") or 0)
            prefs = copy.deepcopy(self._maintenance_prefs)
        try:
            self._stop_maintenance_gateway(remove=True)
            self._start_maintenance_gateway(dest_port, prefs)
        except Exception as exc:
            raise ActionError(f"No se pudo reactivar la pasarela de mantenimiento: {exc}", 502) from exc
        with self._state_lock:
            self._gateway_runtime = {"running": True, "listening": None, "checkedAt": utc_now_iso()}
            self._gateway_alert = None
        self._add_action_log("ok", "Pasarela de mantenimiento reactivada manualmente.")
        return {"gateway": copy.deepcopy(self._gateway_runtime)}

    def _maintenance_health_tick(self) -> None:
        """Vigila que la pasarela de mantenimiento siga viva mientras el Apagado Suave está activo."""
        now = time.time()
        with self._state_lock:
            soft_active = bool(self._soft_state.get("active"))
            soft_op_active = bool(self._soft_op and self._soft_op.get("active"))
            dest_port = int(self._soft_state.get("destinationPort") or 0)
            last_check = float(self._gateway_last_check_ts or 0.0)
        if not soft_active:
            if self._gateway_runtime.get("running") or self._gateway_alert:
                with self._state_lock:
                    self._gateway_runtime = {"running": False, "listening": None, "checkedAt": utc_now_iso()}
                    self._gateway_alert = None
            return
        if soft_op_active:
            return
        if now - last_check < 5.0:
            return
        with self._state_lock:
            self._gateway_last_check_ts = now
        port = int(self._primary_port or MINECRAFT_PORT)
        running = self._maintenance_is_running()
        listening = self._gateway_listening_check(port) if running else False
        healthy = bool(running and listening is not False)
        with self._state_lock:
            self._gateway_runtime = {"running": running, "listening": listening, "checkedAt": utc_now_iso()}
        if healthy:
            if self._gateway_alert:
                with self._state_lock:
                    self._gateway_alert = None
                self._add_action_log("ok", "La pasarela de mantenimiento vuelve a estar activa.")
            return
        with self._state_lock:
            last_try = float(self._gateway_last_restart_ts or 0.0)
        if now - last_try < 8.0:
            return
        with self._state_lock:
            self._gateway_last_restart_ts = now
        try:
            with self._state_lock:
                prefs = copy.deepcopy(self._maintenance_prefs)
            self._stop_maintenance_gateway(remove=True)
            self._start_maintenance_gateway(dest_port, prefs)
            self._add_action_log("warn", "La pasarela de mantenimiento no estaba activa; se reinició automáticamente.")
            with self._state_lock:
                self._gateway_runtime = {"running": True, "listening": None, "checkedAt": utc_now_iso()}
                self._gateway_alert = None
        except Exception as exc:
            message = (
                f"La pasarela de mantenimiento no está activa y no se pudo reiniciar: {exc}. "
                "La dirección original de playit.gg no responderá hasta arreglarlo; pulsa «Devolver a todos» para recuperar el servidor principal."
            )
            with self._state_lock:
                self._gateway_alert = {
                    "active": True,
                    "title": "Pasarela de mantenimiento caída",
                    "message": message,
                    "at": utc_now_iso(),
                }
            self._add_action_log("error", message)
            self._set_last_error("soft", message, "Mantenimiento")

    def update_maintenance_config(self, payload: dict) -> dict:
        payload = payload if isinstance(payload, dict) else {}
        with self._action_lock:
            with self._state_lock:
                base = copy.deepcopy(self._maintenance_prefs)
                soft = copy.deepcopy(self._soft_state)
            new_prefs = self._apply_maintenance_update_payload(payload, base)
            with self._state_lock:
                self._maintenance_prefs = new_prefs
            self._persist_maintenance_prefs()
            live = False
            if soft.get("active") and self._maintenance_is_running():
                self._write_maintenance_bundle(int(soft.get("destinationPort") or 0), new_prefs)
                live = True
            self._add_action_log(
                "ok",
                "Mensaje de mantenimiento actualizado" + (" y aplicado al instante." if live else "."),
            )
        return {"maintenance": copy.deepcopy(new_prefs), "live": live}

    def _persist_soft_state(self) -> None:
        with self._state_lock:
            payload = copy.deepcopy(self._soft_state)
        path = self._soft_state_path()
        tmp = path + ".tmp"
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        except OSError as exc:
            raise RuntimeError(f"No se pudo guardar {path}: {exc}") from exc

    def _rcon_in(self, container_name: str, command: str, timeout: float = 8.0, required: bool = False):
        try:
            return self.docker.exec_run(container_name, ["rcon-cli", command], timeout=timeout)
        except DockerError as exc:
            if required:
                raise ActionError(
                    f"No se pudo ejecutar el comando por RCON en {container_name}: {exc}",
                    502,
                ) from exc
            return None

    def _show_bossbar(self, container_name: str, text: str, color: str) -> dict:
        text = normalize_bossbar_text(text)
        color = normalize_bossbar_color(color)
        payload = json.dumps({"text": text}, ensure_ascii=False)
        self._rcon_in(container_name, f"bossbar remove {BOSSBAR_ID}", required=False)
        commands = [
            f"bossbar add {BOSSBAR_ID} {payload}",
            f"bossbar set {BOSSBAR_ID} color {color}",
            f"bossbar set {BOSSBAR_ID} style progress",
            f"bossbar set {BOSSBAR_ID} max 100",
            f"bossbar set {BOSSBAR_ID} value 100",
            f"bossbar set {BOSSBAR_ID} players @a",
            f"bossbar set {BOSSBAR_ID} visible true",
        ]
        for cmd in commands:
            self._rcon_in(container_name, cmd, required=True)
        return {"text": text, "color": color}

    def _hide_bossbar(self, container_name: str) -> None:
        self._rcon_in(container_name, f"bossbar remove {BOSSBAR_ID}", required=False)

    def _soft_countdown(self, container_name: str, seconds: float) -> None:
        total = float(seconds or 0.0)
        if total <= 0:
            return
        remaining = total
        while remaining > 0 and not self._stop_event.is_set():
            value = max(0, min(100, int(round((remaining / total) * 100))))
            self._rcon_in(container_name, f"bossbar set {BOSSBAR_ID} value {value}", required=False)
            chunk = min(1.0, remaining)
            self._stop_event.wait(chunk)
            remaining -= chunk

    def _secondary_is_running(self, defn: dict) -> bool:
        cname = self._secondary_container_name(defn)
        try:
            inspect = self.docker.inspect(cname)
            return bool(((inspect.get("State") or {}).get("Running")))
        except DockerError:
            return False

    def _list_players_in(self, container_name: str):
        """Jugadores conectados según RCON `list` en un contenedor, o None si no responde."""
        text = self._rcon_in(container_name, "list", timeout=5.0, required=False)
        if text is None:
            return None
        parsed = parse_player_list(text)
        if parsed is None:
            return None
        return list(parsed[2])

    def _preflight_transfer_target(self, host: str, port, label: str) -> None:
        """Comprueba que el mundo de espera acepta conexiones TCP antes de transferir a nadie."""
        if not TRANSFER_PREFLIGHT_ENABLED:
            return
        target_host = str(host or "").strip()
        try:
            target_port = int(port)
        except (TypeError, ValueError):
            target_port = 0
        if not target_host or target_port <= 0:
            raise RuntimeError(
                f"La dirección del mundo de espera «{label}» no es válida ({host}:{port}). "
                "El servidor principal no se ha tocado."
            )
        try:
            with socket.create_connection((target_host, target_port), timeout=TRANSFER_PREFLIGHT_TIMEOUT):
                return
        except OSError as exc:
            raise RuntimeError(
                f"No se pudo conectar con el mundo de espera «{label}» en {target_host}:{target_port} ({exc}). "
                "El servidor principal no se ha tocado. Revisa que exista un túnel Minecraft Java de playit.gg "
                "apuntando al puerto local de la instancia, o escribe su dominio público y puerto 25565 en «Host de destino»."
            ) from exc

    def _verify_transfer_arrival(self, target_container: str, expected_names, timeout: float | None = None) -> dict:
        """Comprueba por RCON que los jugadores transferidos llegaron de verdad al destino."""
        wait_seconds = SOFT_TRANSFER_VERIFY_TIMEOUT if timeout is None else float(timeout)
        expected = [str(name) for name in (expected_names or []) if str(name).strip()]
        if not expected:
            return {"expected": 0, "arrived": 0, "names": [], "ok": True}
        deadline = time.time() + wait_seconds
        arrived: list[str] = []
        while time.time() < deadline and not self._stop_event.is_set():
            current = self._list_players_in(target_container)
            if current is not None:
                lowered = {name.lower() for name in current}
                arrived = [name for name in expected if name.lower() in lowered]
                if len(arrived) >= len(expected):
                    break
            if self._stop_event.wait(0.5):
                break
        return {"expected": len(expected), "arrived": len(arrived), "names": arrived, "ok": len(arrived) > 0}

    def _wait_secondary_rcon_ready(self, container_name: str, timeout: float) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline and not self._stop_event.is_set():
            text = self._rcon_in(container_name, "list", timeout=4.0, required=False)
            if text is not None:
                return True
            time.sleep(1.5)
        return False

    def _ensure_secondary_accepts_transfers(self, defn: dict) -> None:
        props_path = os.path.join(self._secondary_data_dir(defn["id"]), "server.properties")
        was_true = properties_flag_is_true(props_path, "accepts-transfers")
        self._ensure_accepts_transfers(props_path)
        pack_changed = False
        try:
            pack_changed = self._apply_resourcepack_to_properties(props_path)
        except Exception as exc:  # pragma: no cover - defensivo
            print(f"[bloque-central] Aviso aplicando resource pack a la instancia: {exc}", flush=True)
        throttle_changed = False
        try:
            throttle_changed = bool(self._apply_no_connection_throttle_to_dir(self._secondary_data_dir(defn["id"])))
        except Exception as exc:  # pragma: no cover - defensivo
            print(f"[bloque-central] Aviso actualizando bukkit.yml/spigot.yml de la instancia: {exc}", flush=True)
        if was_true and not pack_changed and not throttle_changed:
            return
        if self._secondary_is_running(defn):
            label = defn.get("worldName") or defn.get("name") or defn.get("id")
            self._add_action_log("info", f"Aplicando configuración pendiente en «{label}» (reinicio necesario)…")
            self._stop_secondary_container(defn)
            self._start_secondary_container(defn)
            if not self._wait_secondary_rcon_ready(self._secondary_container_name(defn), RCON_READY_TIMEOUT):
                raise RuntimeError(f"La instancia destino «{label}» no respondió por RCON tras aplicar la configuración pendiente.")
            self._refresh_instances_runtime()

    def _active_tunnels_snapshot(self) -> list[dict]:
        with self._state_lock:
            tunnels = self._playit_state.get("tunnels") if isinstance(self._playit_state, dict) else []
            return copy.deepcopy(tunnels) if isinstance(tunnels, list) else []

    def _target_from_tunnel_for_port(self, port, tunnels=None) -> dict | None:
        try:
            port = int(port)
        except (TypeError, ValueError):
            return None
        if tunnels is None:
            tunnels = self._active_tunnels_snapshot()
        candidates = []
        for tunnel in tunnels:
            if not isinstance(tunnel, dict):
                continue
            if not tunnel.get("active") or not tunnel.get("domain"):
                continue
            if tunnel.get("localPort") != port:
                continue
            tunnel_type = str(tunnel.get("tunnelType") or "").lower()
            if tunnel_type in ("https", "http"):
                continue
            candidates.append(tunnel)
        if not candidates:
            return None
        candidates.sort(key=lambda t: 0 if "minecraft" in str(t.get("tunnelType") or "").lower() else 1)
        tunnel = candidates[0]
        host, transfer_port = split_host_port(tunnel.get("domain"), 25565)
        if not host:
            return None
        return {
            "host": host,
            "port": transfer_port,
            "source": "playit",
            "tunnel": {
                "id": tunnel.get("id"),
                "name": tunnel.get("name"),
                "domain": tunnel.get("domain"),
                "tunnelType": tunnel.get("tunnelType"),
                "localPort": tunnel.get("localPort"),
            },
        }

    def _target_from_lan(self, port: int) -> dict:
        host, _addr_port = split_host_port(self.address, 25565)
        return {
            "host": host or "127.0.0.1",
            "port": int(port or 25565),
            "source": "lan",
            "tunnel": None,
        }

    def soft_options(self) -> dict:
        with self._instances_lock:
            items = copy.deepcopy(self._instances_items)
        with self._state_lock:
            runtime = copy.deepcopy(self._instances_runtime)
            tunnels = copy.deepcopy(self._playit_state.get("tunnels") or []) if isinstance(self._playit_state, dict) else []
            primary_port = int(self._primary_port or MINECRAFT_PORT)
            maintenance = copy.deepcopy(self._maintenance_prefs)
        destinations = []
        for defn in items:
            target = self._target_from_tunnel_for_port(defn.get("port"), tunnels)
            destinations.append({
                "id": defn["id"],
                "name": defn.get("worldName") or defn.get("name") or defn["id"],
                "port": defn["port"],
                "running": bool(runtime.get(defn["id"], {}).get("running")),
                "protected": bool(defn.get("protected")),
                "transferTarget": target,
                "lanTarget": self._target_from_lan(defn["port"]),
                "tunnel": target["tunnel"] if target else None,
            })
        primary_target = self._target_from_tunnel_for_port(primary_port, tunnels) or self._target_from_lan(primary_port)
        return {
            "destinations": destinations,
            "primaryTarget": primary_target,
            "maintenance": maintenance,
            "gatewayRunning": self._maintenance_is_running(),
            "gatewayPort": primary_port,
        }

    def _set_soft_step(self, step: int, message: str) -> None:
        with self._state_lock:
            self._soft_op = {
                **(self._soft_op or {}),
                "active": True,
                "step": int(step),
                "done": False,
                "error": None,
                "message": message,
            }

    def start_soft_shutdown(
        self,
        raw_destination_id,
        raw_bossbar_text=None,
        raw_color=None,
        raw_host=None,
        raw_port=None,
        raw_delay=None,
        maintenance_message1=None,
        maintenance_message2=None,
        maintenance_icon_base64=None,
        maintenance_remove_icon=False,
    ) -> None:
        destination_id = str(raw_destination_id if raw_destination_id is not None else "").strip()
        with self._action_lock:
            with self._state_lock:
                if self._soft_op and self._soft_op.get("active"):
                    raise ActionError("Ya hay un apagado suave o una devolución en curso.", 409)
                if self._soft_state.get("active"):
                    raise ActionError("El servidor principal ya está apagado suavemente. Devuélvelo al mundo original antes de repetirlo.", 409)
                if self._restart and self._restart.get("active"):
                    raise ActionError("Hay un reinicio en curso. Espera a que termine.", 409)
                if self._world_op and self._world_op.get("active"):
                    raise ActionError("Hay una operación de mundos en curso. Espera a que termine.", 409)
                if self._profile_op and self._profile_op.get("active"):
                    raise ActionError("Hay una actualización del perfil en curso. Espera a que termine.", 409)
                if self._server_cache.get("state") != "online":
                    raise ActionError("El servidor principal no está en línea en este momento.", 409)
                primary_port = int(self._primary_port or MINECRAFT_PORT)
            with self._instances_lock:
                defn = next((copy.deepcopy(d) for d in self._instances_items if d.get("id") == destination_id), None)
            if defn is None:
                raise ActionError("La instancia destino no existe.", 404)
            label = defn.get("worldName") or defn.get("name") or defn["id"]
            default_text = f"El servidor principal se apaga. Te llevamos a «{label}»…"
            text = normalize_bossbar_text(raw_bossbar_text, default=default_text)
            color = normalize_bossbar_color(raw_color)
            delay = normalize_delay_seconds(raw_delay, SOFT_DEFAULT_DELAY)
            fallback_target = self._target_from_tunnel_for_port(defn["port"]) or self._target_from_lan(defn["port"])
            has_host = raw_host is not None and str(raw_host).strip() != ""
            has_port = raw_port is not None and str(raw_port).strip() != ""
            if has_host or has_port:
                host = normalize_transfer_host(raw_host) if has_host else normalize_transfer_host(fallback_target["host"])
                port = normalize_transfer_port(raw_port, fallback_target["port"]) if has_port else normalize_transfer_port(None, fallback_target["port"])
                target = {"host": host, "port": port, "source": "manual", "tunnel": None}
            else:
                target = fallback_target
            primary_target = self._target_from_tunnel_for_port(primary_port) or self._target_from_lan(primary_port)
            if target.get("source") == "lan" and primary_target.get("source") == "playit":
                raise ActionError(
                    f"No hay ningún túnel de playit activo para el mundo de espera «{label}» (puerto local {defn['port']}). "
                    "El servidor principal sí es público, así que los jugadores remotos no podrían entrar al mundo de espera usando la dirección LAN. "
                    f"Crea en playit.gg un túnel Minecraft Java apuntando a 127.0.0.1:{defn['port']} y espera a que aparezca, "
                    "o escribe el dominio público y el puerto 25565 en «Host de destino».",
                    409,
                )
            conflict = self._main_tunnel_container_conflict(primary_port)
            if conflict:
                raise ActionError(
                    f"El túnel principal de playit.gg apunta directamente al contenedor «{self.container}» ({conflict['localIp']}:{primary_port}). "
                    "Durante el Apagado Suave ese contenedor se detiene y la pasarela de mantenimiento no sería alcanzable por la dirección de playit.gg. "
                    f"En playit.gg edita el túnel principal y pon como destino local 127.0.0.1:{primary_port} (o la IP del host); después vuelve a intentarlo.",
                    409,
                )
            old_policy = self._get_restart_policy() or "unless-stopped"
            update_payload = {}
            if maintenance_message1 is not None:
                update_payload["message1"] = maintenance_message1
            if maintenance_message2 is not None:
                update_payload["message2"] = maintenance_message2
            if maintenance_icon_base64 not in (None, ""):
                update_payload["iconBase64"] = maintenance_icon_base64
            if maintenance_remove_icon:
                update_payload["removeIcon"] = True
            with self._state_lock:
                base_prefs = copy.deepcopy(self._maintenance_prefs)
            new_prefs = self._apply_maintenance_update_payload(update_payload, base_prefs)
            with self._state_lock:
                self._maintenance_prefs = new_prefs
            self._persist_maintenance_prefs()
            with self._state_lock:
                self._soft_op = {
                    "active": True,
                    "type": "shutdown",
                    "step": 0,
                    "done": False,
                    "error": None,
                    "message": "Preparando el apagado suave…",
                    "destinationId": destination_id,
                    "destinationName": label,
                }
            self._add_action_log(
                "warn",
                f"Apagado suave solicitado: los jugadores se transferirán a «{label}» ({target['host']}:{target['port']}).",
            )
            threading.Thread(
                target=self._soft_shutdown_worker,
                args=(defn, target, primary_target, text, color, delay, old_policy, new_prefs),
                name="soft-shutdown",
                daemon=True,
            ).start()

    def _soft_shutdown_worker(self, defn, target, primary_target, text, color, delay, old_policy, maintenance_prefs) -> None:
        step = 0
        label = defn.get("worldName") or defn.get("name") or defn["id"]
        cname = self._secondary_container_name(defn)
        try:
            try:
                self._apply_no_connection_throttle_primary()
            except Exception as exc:  # pragma: no cover - defensivo
                print(f"[bloque-central] Aviso desactivando connection-throttle: {exc}", flush=True)
            # Paso 0: instancia destino lista (y con accepts-transfers=true).
            step = 0
            if self._secondary_is_running(defn):
                self._set_soft_step(step, f"Comprobando la instancia destino «{label}»…")
                self._ensure_secondary_accepts_transfers(defn)
            else:
                self._set_soft_step(step, f"Iniciando la instancia destino «{label}»…")
                self._start_secondary_container(defn)
                if not self._wait_secondary_rcon_ready(cname, RCON_READY_TIMEOUT):
                    raise RuntimeError(f"La instancia destino «{label}» no respondió por RCON.")
                self._refresh_instances_runtime()
                self._add_action_log("info", f"Instancia destino «{label}» iniciada y lista para recibir jugadores.")

            # Paso 1: comprobar que el mundo de espera acepta conexiones antes de avisar o transferir.
            self._preflight_transfer_target(target["host"], int(target["port"]), label)
            step = 1
            self._set_soft_step(step, "Mostrando el anuncio en la barra de jefe…")
            self._show_bossbar(self.container, text, color)
            self._add_action_log("rcon", f"bossbar add {BOSSBAR_ID} {json.dumps({'text': text}, ensure_ascii=False)}")
            if delay > 0:
                self._soft_countdown(self.container, delay)

            # Paso 2: transferir a todos los jugadores al mundo destino y comprobar que llegan.
            step = 2
            self._set_soft_step(step, f"Transfiriendo jugadores a «{label}»…")
            players_before = self._list_players_in(self.container) or []
            transfer_cmd = f"transfer {target['host']} {int(target['port'])} @a"
            self._rcon_in(self.container, transfer_cmd, required=True)
            self._add_action_log("rcon", transfer_cmd)
            self._add_action_log("ok", f"Jugadores transferidos a «{label}» ({target['host']}:{target['port']}).")
            self._hide_bossbar(self.container)
            arrival = self._verify_transfer_arrival(cname, players_before)
            if arrival["expected"] and arrival["arrived"] == 0:
                raise RuntimeError(
                    f"Ninguno de los {arrival['expected']} jugadores conectados llegó al mundo de espera «{label}» "
                    f"({target['host']}:{target['port']}). Se detuvo el apagado suave antes de tocar el servidor principal; "
                    "revisa el túnel o la dirección de destino."
                )
            if arrival["arrived"] < arrival["expected"]:
                self._add_action_log(
                    "warn",
                    f"Solo llegaron {arrival['arrived']} de {arrival['expected']} jugadores al mundo de espera «{label}»; el resto se desconectó.",
                )
            elif arrival["expected"]:
                self._add_action_log("ok", f"Verificado: {arrival['arrived']} jugador(es) en el mundo de espera «{label}».")
            if not self._stop_event.wait(2.0):
                pass
            try:
                self._show_bossbar(cname, text, color)
            except Exception:
                pass

            # Paso 3: guardar y apagar el servidor principal sin reinicio automático.
            step = 3
            self._set_soft_step(step, "Apagando el servidor principal…")
            self._rcon_in(self.container, "save-all", timeout=12.0, required=False)
            self._update_restart_policy("no")
            self._add_action_log("rcon", "stop")
            self._rcon_in(self.container, "stop", timeout=8.0, required=False)
            if not self._wait_container_running(False, timeout=30.0):
                try:
                    self.docker.stop(self.container, timeout=15)
                except DockerError:
                    pass
                if not self._wait_container_running(False, timeout=10.0):
                    raise RuntimeError("El servidor principal no se detuvo a tiempo.")

            # Paso 4: activar la pasarela de mantenimiento en el puerto original.
            step = 4
            self._set_soft_step(step, "Activando el modo mantenimiento en la dirección original…")
            self._start_maintenance_gateway(int(defn.get("port") or 0), maintenance_prefs)
            with self._state_lock:
                self._gateway_runtime = {"running": True, "listening": None, "checkedAt": utc_now_iso()}
                self._gateway_alert = None
            self._add_action_log(
                "ok",
                f"Modo mantenimiento activo en el puerto {int(self._primary_port or MINECRAFT_PORT)}: mensaje editable y redirección al mundo de espera.",
            )

            # Paso 5: persistir el estado activo del apagado suave.
            step = 5
            self._set_soft_step(step, "Guardando el estado del apagado suave…")
            now = utc_now_iso()
            with self._state_lock:
                self._soft_state = {
                    **self._default_soft_state(),
                    "active": True,
                    "destinationId": defn["id"],
                    "destinationName": label,
                    "destinationPort": int(defn.get("port") or 0),
                    "destinationHost": target["host"],
                    "destinationTransferPort": int(target["port"]),
                    "destinationSource": target.get("source"),
                    "primaryName": self.container,
                    "primaryTarget": copy.deepcopy(primary_target),
                    "primaryOldPolicy": old_policy,
                    "bossbarText": text,
                    "bossbarColor": color,
                    "startedAt": now,
                }
            self._persist_soft_state()
            self.refresh_state()
            with self._state_lock:
                self._soft_op = {
                    "active": False,
                    "type": "shutdown",
                    "step": 6,
                    "done": True,
                    "error": None,
                    "message": "Apagado suave completado.",
                    "destinationId": defn["id"],
                    "destinationName": label,
                }
            self._add_action_log("ok", f"Apagado suave completado: servidor principal apagado, modo mantenimiento activo y jugadores en «{label}».")
            self._clear_last_error()
        except Exception as exc:
            message = str(exc) or "Error inesperado durante el apagado suave."
            notes: list[str] = []
            try:
                self._hide_bossbar(self.container)
            except Exception:
                pass
            try:
                self._stop_maintenance_gateway(remove=True)
            except Exception:
                pass
            # Si el principal quedó detenido por un fallo, intentar recuperarlo; si no se puede,
            # dejar el estado de espera utilizable para que «Devolver a todos» pueda rescatar la situación.
            primary_running = False
            try:
                inspect = self.docker.inspect(self.container)
                primary_running = bool(((inspect.get("State") or {}).get("Running")))
            except Exception:
                primary_running = False
            if not primary_running:
                try:
                    self._update_restart_policy(old_policy)
                except Exception as rec_exc:
                    notes.append(f"no se pudo restaurar la política de reinicio ({rec_exc})")
                try:
                    self.docker.start(self.container)
                    if self._wait_container_running(True, timeout=35.0):
                        primary_running = True
                    else:
                        notes.append("el contenedor principal no volvió a iniciarse")
                except Exception as rec_exc:
                    notes.append(f"no se pudo iniciar el contenedor principal ({rec_exc})")
            if primary_running:
                with self._state_lock:
                    soft_active = bool(self._soft_state.get("active"))
                if soft_active:
                    with self._state_lock:
                        self._soft_state = self._default_soft_state()
                    try:
                        self._persist_soft_state()
                    except Exception:
                        pass
                message = f"{message} El servidor principal sigue en línea."
            else:
                try:
                    self._start_maintenance_gateway(int(defn.get("port") or 0), maintenance_prefs)
                except Exception as gw_exc:
                    notes.append(f"la pasarela de mantenimiento no se pudo activar ({gw_exc})")
                with self._state_lock:
                    previous_started = (self._soft_state or {}).get("startedAt")
                    self._soft_state = {
                        **self._default_soft_state(),
                        "active": True,
                        "destinationId": defn["id"],
                        "destinationName": label,
                        "destinationPort": int(defn.get("port") or 0),
                        "destinationHost": target["host"],
                        "destinationTransferPort": int(target["port"]),
                        "destinationSource": target.get("source"),
                        "primaryName": self.container,
                        "primaryTarget": copy.deepcopy(primary_target),
                        "primaryOldPolicy": old_policy,
                        "bossbarText": text,
                        "bossbarColor": color,
                        "startedAt": previous_started or utc_now_iso(),
                    }
                try:
                    self._persist_soft_state()
                except Exception:
                    pass
                message = (
                    f"{message} El servidor principal quedó detenido; los jugadores pueden seguir en el mundo de espera «{label}». "
                    "Revisa el problema y pulsa «Devolver a todos» para recuperar el servidor principal."
                )
            if notes:
                message += " Avisos: " + "; ".join(notes) + "."
            with self._state_lock:
                self._soft_op = {
                    "active": False,
                    "type": "shutdown",
                    "step": step,
                    "done": True,
                    "error": message,
                    "message": message,
                    "destinationId": defn["id"],
                    "destinationName": label,
                }
            self._set_last_error("soft", message, "Apagado suave", {"instanceId": defn["id"]})
            self._add_action_log("error", f"No se pudo completar el apagado suave: {message}")
            try:
                self.refresh_state()
                self._refresh_instances_runtime()
            except Exception:
                pass

    def start_soft_return(self, raw_bossbar_text=None, raw_color=None, raw_delay=None) -> None:
        with self._action_lock:
            with self._state_lock:
                if self._soft_op and self._soft_op.get("active"):
                    raise ActionError("Ya hay un apagado suave o una devolución en curso.", 409)
                if not self._soft_state.get("active"):
                    raise ActionError("No hay ningún apagado suave activo.", 409)
                if self._restart and self._restart.get("active"):
                    raise ActionError("Hay un reinicio en curso. Espera a que termine.", 409)
                if self._world_op and self._world_op.get("active"):
                    raise ActionError("Hay una operación de mundos en curso. Espera a que termine.", 409)
                if self._profile_op and self._profile_op.get("active"):
                    raise ActionError("Hay una actualización del perfil en curso. Espera a que termine.", 409)
                soft_snapshot = copy.deepcopy(self._soft_state)
                primary_port = int(self._primary_port or MINECRAFT_PORT)
            dest_name = soft_snapshot.get("destinationName") or "el mundo alternativo"
            default_text = f"El mundo original está listo. Te devolvemos desde «{dest_name}»…"
            text = normalize_bossbar_text(raw_bossbar_text, default=default_text)
            color = normalize_bossbar_color(raw_color)
            delay = normalize_delay_seconds(raw_delay, 4.0)
            primary_target = soft_snapshot.get("primaryTarget")
            if not isinstance(primary_target, dict) or not primary_target.get("host"):
                primary_target = self._target_from_tunnel_for_port(primary_port) or self._target_from_lan(primary_port)
            with self._state_lock:
                self._soft_op = {
                    "active": True,
                    "type": "return",
                    "step": 0,
                    "done": False,
                    "error": None,
                    "message": "Preparando el regreso al mundo original…",
                }
            self._add_action_log("warn", "Devolución al mundo original solicitada. Iniciando el servidor principal…")
            threading.Thread(
                target=self._soft_return_worker,
                args=(soft_snapshot, primary_target, text, color, delay),
                name="soft-return",
                daemon=True,
            ).start()

    def _soft_return_worker(self, soft_snapshot, primary_target, text, color, delay) -> None:
        step = 0
        old_policy = soft_snapshot.get("primaryOldPolicy") or "unless-stopped"
        dest_id = soft_snapshot.get("destinationId")
        try:
            with self._instances_lock:
                dest_defn = next((copy.deepcopy(d) for d in self._instances_items if d.get("id") == dest_id), None)
            dest_name = (
                soft_snapshot.get("destinationName")
                or (dest_defn.get("worldName") if dest_defn else None)
                or dest_id
                or "el mundo alternativo"
            )

            # Paso 0: drenar la pasarela de mantenimiento. Cierra su puerto de escucha para
            # que el servidor principal pueda arrancar en 25565, pero mantiene vivas las
            # conexiones de los jugadores que entraron por la dirección original hasta que
            # reciban la transferencia al mundo original.
            step = 0
            if self._maintenance_is_running():
                self._set_soft_step(step, "Liberando el puerto original sin cortar a los jugadores conectados…")
                drained = self._drain_maintenance_gateway(timeout=4.0)
                if drained:
                    self._add_action_log(
                        "info",
                        "Pasarela de mantenimiento en drenaje: puerto original liberado; las conexiones existentes siguen activas.",
                    )
                else:
                    self._add_action_log(
                        "warn",
                        "La pasarela de mantenimiento no confirmó el drenaje; se detendrá para liberar el puerto.",
                    )
                    self._stop_maintenance_gateway(remove=True)
            else:
                self._set_soft_step(step, "Preparando la devolución al mundo original…")

            # Paso 1: arrancar el servidor principal (la pasarela sigue viva con las conexiones existentes).
            step = 1
            self._set_soft_step(step, "Iniciando el servidor principal…")
            self._ensure_accepts_transfers(os.path.join(self.data_dir, "server.properties"))
            self._apply_no_connection_throttle_primary()
            self._update_restart_policy(old_policy)
            try:
                inspect = self.docker.inspect(self.container)
                primary_running = bool(((inspect.get("State") or {}).get("Running")))
            except DockerError:
                primary_running = False
            if not primary_running:
                try:
                    self.docker.start(self.container)
                except DockerError as exc:
                    raise RuntimeError(f"No se pudo iniciar el contenedor principal: {exc}") from exc
                if not self._wait_container_running(True, timeout=35.0):
                    raise RuntimeError("El contenedor principal no volvió a iniciarse.")
            if not self._wait_rcon_ready(RCON_READY_TIMEOUT):
                raise RuntimeError("El servidor principal no respondió por RCON después de iniciar.")
            self.refresh_state()
            self._add_action_log("ok", "Servidor principal de nuevo en línea.")

            # Paso 2: avisar en la instancia destino y devolver a todos los jugadores al mundo original.
            step = 2
            if dest_defn is not None and self._secondary_is_running(dest_defn):
                cname = self._secondary_container_name(dest_defn)
                self._set_soft_step(step, f"Devolviendo jugadores desde «{dest_name}»…")
                self._show_bossbar(cname, text, color)
                if delay > 0:
                    self._soft_countdown(cname, delay)
                players_before = self._list_players_in(cname) or []
                transfer_cmd = f"transfer {primary_target['host']} {int(primary_target['port'])} @a"
                self._rcon_in(cname, transfer_cmd, required=True)
                self._add_action_log("rcon", transfer_cmd)
                self._add_action_log("ok", f"Jugadores devueltos al mundo original ({primary_target['host']}:{primary_target['port']}).")
                self._hide_bossbar(cname)
                arrival = self._verify_transfer_arrival(self.container, players_before)
                if arrival["expected"] and arrival["arrived"] == 0:
                    raise RuntimeError(
                        f"Ninguno de los {arrival['expected']} jugadores llegó de vuelta al servidor principal "
                        f"({primary_target['host']}:{primary_target['port']})."
                    )
                if arrival["arrived"] < arrival["expected"]:
                    self._add_action_log(
                        "warn",
                        f"Solo volvieron {arrival['arrived']} de {arrival['expected']} jugadores al servidor principal.",
                    )
                if self._stop_event.wait(2.0):
                    pass
            else:
                self._add_action_log("warn", "La instancia destino no está en ejecución; no había jugadores que devolver.")

            # La pasarela en drenaje ya no escucha; ahora que las transferencias se han
            # entregado y las conexiones antiguas se han cerrado, se elimina del todo.
            self._stop_maintenance_gateway(remove=True)

            # Paso 3: limpiar el estado de apagado suave.
            step = 3
            self._set_soft_step(step, "Finalizando la devolución…")
            now = utc_now_iso()
            with self._state_lock:
                self._soft_state = {
                    **self._default_soft_state(),
                    "active": False,
                    "lastReturnAt": now,
                    "lastDestinationId": dest_id,
                    "lastDestinationName": dest_name,
                }
            self._persist_soft_state()
            self.refresh_state()
            with self._state_lock:
                self._soft_op = {
                    "active": False,
                    "type": "return",
                    "step": 4,
                    "done": True,
                    "error": None,
                    "message": "Jugadores devueltos al mundo original.",
                }
            self._add_action_log("ok", "Todos los jugadores han vuelto al mundo original. El servidor principal está en línea.")
            self._clear_last_error()
        except Exception as exc:
            message = str(exc) or "Error inesperado durante la devolución al mundo original."
            notes: list[str] = []
            with self._state_lock:
                soft_active = bool(self._soft_state.get("active"))
            if soft_active:
                try:
                    if not self._maintenance_is_running():
                        with self._state_lock:
                            prefs = copy.deepcopy(self._maintenance_prefs)
                        self._start_maintenance_gateway(int(soft_snapshot.get("destinationPort") or 0), prefs)
                        notes.append("se reactivó la pasarela de mantenimiento para que los jugadores sigan pudiendo entrar al mundo de espera")
                except Exception as gw_exc:
                    notes.append(f"no se pudo reactivar la pasarela de mantenimiento ({gw_exc})")
            if notes:
                message += " Avisos: " + "; ".join(notes) + "."
            with self._state_lock:
                self._soft_op = {
                    "active": False,
                    "type": "return",
                    "step": step,
                    "done": True,
                    "error": message,
                    "message": message,
                }
            self._set_last_error("soft", message, "Devolver a todos")
            self._add_action_log("error", f"No se pudo devolver a todos al mundo original: {message}")
            try:
                self.refresh_state()
                self._refresh_instances_runtime()
            except Exception:
                pass

    # ----------------------------- reinicio seguro ------------------------
    def run_startup_health_check(self, started_at_iso: str) -> dict:
        """Comprueba mods y datapacks del servidor principal tras un reinicio."""
        errors = []
        _world_id, _world_name, datapacks_dir, _is_active = self._resolve_world_datapack_dir(None)
        datapack_names = [entry["name"] for entry in self._datapack_entries(datapacks_dir)]

        recent_texts = []
        try:
            raw_logs = self.docker.logs(self.container, tail=1200)
            parsed = parse_docker_log_lines(raw_logs)
            for entry in parsed:
                ts = str(entry.get("ts") or "")
                if started_at_iso and ts and ts < started_at_iso:
                    continue
                recent_texts.append(str(entry.get("text") or ""))
        except DockerError:
            pass

        for text in recent_texts:
            if any(pattern.search(text) for pattern in DATAPACK_ERROR_PATTERNS):
                errors.append(f"Datapack: {text[:220]}")
            elif any(pattern.search(text) for pattern in MOD_ERROR_PATTERNS):
                errors.append(f"Mod: {text[:220]}")

        if datapack_names:
            listed = self._rcon_safe("datapack list", timeout=8.0)
            if listed is None:
                errors.append("No se pudo comprobar la lista de datapacks por RCON.")
            else:
                clean_list = strip_ansi(listed)
                lowered = clean_list.lower()
                if "unknown or incomplete command" not in lowered and "unknown command" not in lowered:
                    for name in datapack_names:
                        if name not in clean_list:
                            errors.append(f"Datapack no instalado/cargado: {name}")

        if self._rcon_safe("list", timeout=5.0) is None:
            errors.append("El servidor no respondió por RCON tras el reinicio.")

        mods_count = 0
        try:
            mods_dir = os.path.join(self.data_dir, "mods")
            if os.path.isdir(mods_dir):
                mods_count = len([name for name in os.listdir(mods_dir) if name.lower().endswith(".jar")])
        except OSError:
            pass

        deduped = list(dict.fromkeys(errors))[:10]
        report = {
            "ok": not deduped,
            "errors": deduped,
            "datapacks": datapack_names,
            "modsCount": mods_count,
            "checkedAt": utc_now_iso(),
            "startedAt": started_at_iso,
        }
        with self._state_lock:
            self._last_health_check = report
        return report

    def start_safe_restart(
        self,
        raw_destination_id,
        raw_bossbar_text=None,
        raw_color=None,
        raw_host=None,
        raw_port=None,
        raw_delay=None,
    ) -> None:
        destination_id = str(raw_destination_id if raw_destination_id is not None else "").strip()
        with self._action_lock:
            with self._state_lock:
                if self._soft_op and self._soft_op.get("active"):
                    raise ActionError("Ya hay un apagado suave, un reinicio seguro o una devolución en curso.", 409)
                if self._soft_state.get("active"):
                    raise ActionError("Hay un apagado suave activo. Devuelve primero a los jugadores al mundo original.", 409)
                if self._restart and self._restart.get("active"):
                    raise ActionError("Hay un reinicio en curso. Espera a que termine.", 409)
                if self._world_op and self._world_op.get("active"):
                    raise ActionError("Hay una operación de mundos en curso. Espera a que termine.", 409)
                if self._profile_op and self._profile_op.get("active"):
                    raise ActionError("Hay una actualización del perfil en curso. Espera a que termine.", 409)
                if self._server_cache.get("state") != "online":
                    raise ActionError("El servidor principal no está en línea en este momento.", 409)
                primary_port = int(self._primary_port or MINECRAFT_PORT)
            with self._instances_lock:
                defn = next((copy.deepcopy(d) for d in self._instances_items if d.get("id") == destination_id), None)
            if defn is None:
                raise ActionError("La instancia destino no existe.", 404)
            label = defn.get("worldName") or defn.get("name") or defn["id"]
            default_text = f"Reinicio del servidor: te llevamos a «{label}» mientras se aplican los cambios…"
            text = normalize_bossbar_text(raw_bossbar_text, default=default_text)
            color = normalize_bossbar_color(raw_color)
            delay = normalize_delay_seconds(raw_delay, SOFT_DEFAULT_DELAY)
            fallback_target = self._target_from_tunnel_for_port(defn["port"]) or self._target_from_lan(defn["port"])
            has_host = raw_host is not None and str(raw_host).strip() != ""
            has_port = raw_port is not None and str(raw_port).strip() != ""
            if has_host or has_port:
                host = normalize_transfer_host(raw_host) if has_host else normalize_transfer_host(fallback_target["host"])
                port = normalize_transfer_port(raw_port, fallback_target["port"]) if has_port else normalize_transfer_port(None, fallback_target["port"])
                target = {"host": host, "port": port, "source": "manual", "tunnel": None}
            else:
                target = fallback_target
            primary_target = self._target_from_tunnel_for_port(primary_port) or self._target_from_lan(primary_port)
            if target.get("source") == "lan" and primary_target.get("source") == "playit":
                raise ActionError(
                    f"No hay ningún túnel de playit activo para el mundo de espera «{label}» (puerto local {defn['port']}). "
                    "El servidor principal sí es público, así que los jugadores remotos no podrían entrar al mundo de espera usando la dirección LAN. "
                    f"Crea en playit.gg un túnel Minecraft Java apuntando a 127.0.0.1:{defn['port']} y espera a que aparezca, "
                    "o escribe el dominio público y el puerto 25565 en «Host de destino».",
                    409,
                )
            conflict = self._main_tunnel_container_conflict(primary_port)
            if conflict:
                raise ActionError(
                    f"El túnel principal de playit.gg apunta directamente al contenedor «{self.container}» ({conflict['localIp']}:{primary_port}). "
                    "Durante el Reinicio Seguro ese contenedor se detiene y la pasarela de mantenimiento no sería alcanzable por la dirección de playit.gg. "
                    f"En playit.gg edita el túnel principal y pon como destino local 127.0.0.1:{primary_port} (o la IP del host); después vuelve a intentarlo.",
                    409,
                )
            old_policy = self._get_restart_policy() or "unless-stopped"
            with self._state_lock:
                maintenance_prefs = copy.deepcopy(self._maintenance_prefs)
                self._soft_op = {
                    "active": True,
                    "type": "restart",
                    "step": 0,
                    "done": False,
                    "error": None,
                    "message": "Preparando el reinicio seguro…",
                    "destinationId": destination_id,
                    "destinationName": label,
                }
            self._add_action_log(
                "warn",
                f"Reinicio seguro solicitado: los jugadores esperarán en «{label}» ({target['host']}:{target['port']}) mientras se comprueban mods y datapacks.",
            )
            threading.Thread(
                target=self._safe_restart_worker,
                args=(defn, target, primary_target, text, color, delay, old_policy, maintenance_prefs),
                name="mc-safe-restart",
                daemon=True,
            ).start()

    def _safe_restart_worker(self, defn, target, primary_target, text, color, delay, old_policy, maintenance_prefs) -> None:
        step = 0
        label = defn.get("worldName") or defn.get("name") or defn["id"]
        cname = self._secondary_container_name(defn)
        try:
            try:
                self._apply_no_connection_throttle_primary()
            except Exception as exc:  # pragma: no cover - defensivo
                print(f"[bloque-central] Aviso desactivando connection-throttle: {exc}", flush=True)
            # Paso 0: mundo de espera listo.
            step = 0
            if self._secondary_is_running(defn):
                self._set_soft_step(step, f"Comprobando el mundo de espera «{label}»…")
                self._ensure_secondary_accepts_transfers(defn)
            else:
                self._set_soft_step(step, f"Iniciando el mundo de espera «{label}»…")
                self._start_secondary_container(defn)
                if not self._wait_secondary_rcon_ready(cname, RCON_READY_TIMEOUT):
                    raise RuntimeError(f"La instancia destino «{label}» no respondió por RCON.")
                self._refresh_instances_runtime()
                self._add_action_log("info", f"Instancia destino «{label}» iniciada y lista para recibir jugadores.")

            # Paso 1: comprobar que el mundo de espera acepta conexiones, avisar y transferir.
            self._preflight_transfer_target(target["host"], int(target["port"]), label)
            step = 1
            self._set_soft_step(step, f"Avisando y transfiriendo jugadores a «{label}»…")
            self._show_bossbar(self.container, text, color)
            self._add_action_log("rcon", f"bossbar add {BOSSBAR_ID} {json.dumps({'text': text}, ensure_ascii=False)}")
            if delay > 0:
                self._soft_countdown(self.container, delay)
            players_before = self._list_players_in(self.container) or []
            transfer_cmd = f"transfer {target['host']} {int(target['port'])} @a"
            self._rcon_in(self.container, transfer_cmd, required=True)
            self._add_action_log("rcon", transfer_cmd)
            self._add_action_log("ok", f"Jugadores transferidos a «{label}» ({target['host']}:{target['port']}).")
            self._hide_bossbar(self.container)
            arrival = self._verify_transfer_arrival(cname, players_before)
            if arrival["expected"] and arrival["arrived"] == 0:
                raise RuntimeError(
                    f"Ninguno de los {arrival['expected']} jugadores conectados llegó al mundo de espera «{label}» "
                    f"({target['host']}:{target['port']}). Se detuvo el reinicio seguro antes de tocar el servidor principal; "
                    "revisa el túnel o la dirección de destino."
                )
            if arrival["arrived"] < arrival["expected"]:
                self._add_action_log(
                    "warn",
                    f"Solo llegaron {arrival['arrived']} de {arrival['expected']} jugadores al mundo de espera «{label}»; el resto se desconectó.",
                )
            elif arrival["expected"]:
                self._add_action_log("ok", f"Verificado: {arrival['arrived']} jugador(es) en el mundo de espera «{label}».")
            if self._stop_event.wait(2.0):
                pass
            try:
                self._show_bossbar(cname, text, color)
            except Exception:
                pass

            # Paso 2: guardar y detener el principal (sin reinicio automático mientras comprobamos).
            step = 2
            self._set_soft_step(step, "Guardando y deteniendo el servidor principal para aplicar los cambios…")
            self._rcon_in(self.container, "save-all", timeout=12.0, required=False)
            self._update_restart_policy("no")
            self._add_action_log("rcon", "stop")
            self._rcon_in(self.container, "stop", timeout=8.0, required=False)
            if not self._wait_container_running(False, timeout=30.0):
                try:
                    self.docker.stop(self.container, timeout=15)
                except DockerError:
                    pass
                if not self._wait_container_running(False, timeout=10.0):
                    raise RuntimeError("El servidor principal no se detuvo a tiempo.")

            # Paso 3: pasarela de mantenimiento y estado de apagado suave (para poder devolver a mano si falla).
            step = 3
            self._set_soft_step(step, "Activando el modo mantenimiento en la dirección original…")
            self._start_maintenance_gateway(int(defn.get("port") or 0), maintenance_prefs)
            with self._state_lock:
                self._gateway_runtime = {"running": True, "listening": None, "checkedAt": utc_now_iso()}
                self._gateway_alert = None
            now = utc_now_iso()
            with self._state_lock:
                self._soft_state = {
                    **self._default_soft_state(),
                    "active": True,
                    "destinationId": defn["id"],
                    "destinationName": label,
                    "destinationPort": int(defn.get("port") or 0),
                    "destinationHost": target["host"],
                    "destinationTransferPort": int(target["port"]),
                    "destinationSource": target.get("source"),
                    "primaryName": self.container,
                    "primaryTarget": copy.deepcopy(primary_target),
                    "primaryOldPolicy": old_policy,
                    "bossbarText": text,
                    "bossbarColor": color,
                    "startedAt": now,
                }
            self._persist_soft_state()

            # Paso 4: drenar la pasarela (libera 25565 sin cortar conexiones) y arrancar el principal.
            step = 4
            self._set_soft_step(step, "Iniciando el servidor principal…")
            drained = self._drain_maintenance_gateway(timeout=4.0)
            if drained:
                self._add_action_log(
                    "info",
                    "Pasarela de mantenimiento en drenaje: puerto original liberado; las conexiones existentes siguen activas.",
                )
            else:
                self._add_action_log("warn", "La pasarela de mantenimiento no confirmó el drenaje; se detendrá para liberar el puerto.")
                self._stop_maintenance_gateway(remove=True)
            self._ensure_accepts_transfers(os.path.join(self.data_dir, "server.properties"))
            self._apply_no_connection_throttle_primary()
            self._update_restart_policy("no")
            restart_started = utc_now_iso()
            try:
                self.docker.start(self.container)
            except DockerError as exc:
                raise RuntimeError(f"No se pudo iniciar el contenedor principal: {exc}") from exc
            if not self._wait_container_running(True, timeout=35.0):
                raise RuntimeError("El contenedor principal no volvió a iniciarse.")
            if not self._wait_rcon_ready(RCON_READY_TIMEOUT):
                raise RuntimeError("El servidor principal no respondió por RCON después de iniciar.")
            self.refresh_state()
            self._add_action_log("info", "Servidor principal iniciado. Comprobando mods y datapacks…")

            # Paso 5: comprobar que mods y datapacks están instalados y sin errores.
            step = 5
            self._set_soft_step(step, "Comprobando que los mods y datapacks estén instalados y sin errores…")
            if self._stop_event.wait(1.5):
                pass
            report = self.run_startup_health_check(restart_started)
            if not report["ok"]:
                summary = "; ".join(report["errors"][:3])
                message = (
                    f"El servidor principal arrancó con errores: {summary}. "
                    f"Los jugadores siguen en «{label}» y la dirección original muestra el mantenimiento; "
                    "revisa el Registro y pulsa «Devolver a todos» cuando lo corrijas."
                )
                self._update_restart_policy("no")
                self._rcon_in(self.container, "stop", timeout=8.0, required=False)
                if not self._wait_container_running(False, timeout=20.0):
                    try:
                        self.docker.stop(self.container, timeout=10)
                    except DockerError:
                        pass
                self._stop_maintenance_gateway(remove=True)
                gateway_error = None
                try:
                    self._start_maintenance_gateway(int(defn.get("port") or 0), maintenance_prefs)
                except Exception as gw_exc:
                    gateway_error = str(gw_exc)
                    message += f" (No se pudo reactivar la pasarela de mantenimiento: {gw_exc})"
                with self._state_lock:
                    self._soft_op = {
                        "active": False,
                        "type": "restart",
                        "step": 5,
                        "done": True,
                        "error": message,
                        "message": message,
                        "destinationId": defn["id"],
                        "destinationName": label,
                    }
                self._add_action_log("error", f"Reinicio seguro detenido: {message}")
                self._set_last_error("soft", message, "Reinicio Seguro", {"instanceId": defn["id"]})
                self.refresh_state()
                self._refresh_instances_runtime()
                return

            # Paso 6: todo correcto; restaurar política y devolver a todos al mundo original.
            step = 6
            self._set_soft_step(step, "Todo correcto. Devolviendo a los jugadores al mundo original…")
            self._update_restart_policy(old_policy)
            if self._secondary_is_running(defn):
                return_text = "Reinicio completado. Volviendo al mundo original…"
                self._show_bossbar(cname, return_text, "green")
                if self._stop_event.wait(2.0):
                    pass
                players_before = self._list_players_in(cname) or []
                transfer_back = f"transfer {primary_target['host']} {int(primary_target['port'])} @a"
                self._rcon_in(cname, transfer_back, required=True)
                self._add_action_log("rcon", transfer_back)
                self._add_action_log("ok", f"Jugadores devueltos al mundo original ({primary_target['host']}:{primary_target['port']}).")
                self._hide_bossbar(cname)
                arrival = self._verify_transfer_arrival(self.container, players_before)
                if arrival["expected"] and arrival["arrived"] == 0:
                    raise RuntimeError(
                        f"Ninguno de los {arrival['expected']} jugadores llegó de vuelta al servidor principal "
                        f"({primary_target['host']}:{primary_target['port']})."
                    )
                if arrival["arrived"] < arrival["expected"]:
                    self._add_action_log(
                        "warn",
                        f"Solo volvieron {arrival['arrived']} de {arrival['expected']} jugadores al servidor principal.",
                    )
                if self._stop_event.wait(2.0):
                    pass
            else:
                self._add_action_log("warn", "La instancia destino no está en ejecución; no había jugadores que devolver.")
            self._stop_maintenance_gateway(remove=True)
            now = utc_now_iso()
            with self._state_lock:
                self._soft_state = {
                    **self._default_soft_state(),
                    "active": False,
                    "lastReturnAt": now,
                    "lastDestinationId": defn["id"],
                    "lastDestinationName": label,
                }
            self._persist_soft_state()
            self.refresh_state()
            self._refresh_instances_runtime()
            with self._state_lock:
                self._soft_op = {
                    "active": False,
                    "type": "restart",
                    "step": 7,
                    "done": True,
                    "error": None,
                    "message": "Reinicio seguro completado.",
                    "destinationId": defn["id"],
                    "destinationName": label,
                }
            self._add_action_log("ok", "Reinicio seguro completado: mods y datapacks comprobados sin errores y jugadores devueltos al mundo original.")
            self._clear_last_error()
        except Exception as exc:
            message = str(exc) or "Error inesperado durante el reinicio seguro."
            with self._state_lock:
                soft_active = bool(self._soft_state.get("active"))
            if soft_active:
                # Mantener a los jugadores en el mundo de espera y la dirección original en mantenimiento.
                try:
                    self._update_restart_policy("no")
                    self._rcon_in(self.container, "stop", timeout=8.0, required=False)
                    if not self._wait_container_running(False, timeout=20.0):
                        try:
                            self.docker.stop(self.container, timeout=10)
                        except DockerError:
                            pass
                except Exception:
                    pass
                self._stop_maintenance_gateway(remove=True)
                try:
                    self._start_maintenance_gateway(int(defn.get("port") or 0), maintenance_prefs)
                except Exception as gw_exc:
                    message += f" (No se pudo reactivar la pasarela de mantenimiento: {gw_exc})"
                with self._state_lock:
                    self._soft_op = {
                        "active": False,
                        "type": "restart",
                        "step": step,
                        "done": True,
                        "error": message,
                        "message": message,
                        "destinationId": defn["id"],
                        "destinationName": label,
                    }
                self._add_action_log("error", f"Reinicio seguro detenido: {message}")
                self._set_last_error("soft", message, "Reinicio Seguro", {"instanceId": defn["id"]})
                try:
                    self.refresh_state()
                    self._refresh_instances_runtime()
                except Exception:
                    pass
                return
            try:
                self._hide_bossbar(self.container)
            except Exception:
                pass
            self._stop_maintenance_gateway(remove=True)
            try:
                inspect = self.docker.inspect(self.container)
                primary_running = bool(((inspect.get("State") or {}).get("Running")))
            except DockerError:
                primary_running = False
            if not primary_running:
                try:
                    self._update_restart_policy(old_policy)
                    self.docker.start(self.container)
                except Exception:
                    pass
            with self._state_lock:
                self._soft_op = {
                    "active": False,
                    "type": "restart",
                    "step": step,
                    "done": True,
                    "error": message,
                    "message": message,
                    "destinationId": defn["id"],
                    "destinationName": label,
                }
            self._add_action_log("error", f"No se pudo completar el reinicio seguro: {message}")
            self._set_last_error("soft", message, "Reinicio Seguro", {"instanceId": defn["id"]})
            try:
                self.refresh_state()
                self._refresh_instances_runtime()
            except Exception:
                pass

    def action_bossbar_announce(self, raw_message, raw_color=None) -> dict:
        text = normalize_bossbar_text(raw_message)
        color = normalize_bossbar_color(raw_color)
        with self._action_lock:
            with self._state_lock:
                if self._soft_op and self._soft_op.get("active"):
                    raise ActionError("Hay un apagado suave o una devolución en curso. Espera a que termine.", 409)
                soft_active = bool(self._soft_state.get("active"))
                soft_snapshot = copy.deepcopy(self._soft_state)
                primary_online = self._server_cache.get("state") == "online"
            targets = []
            if soft_active:
                with self._instances_lock:
                    dest_defn = next(
                        (copy.deepcopy(d) for d in self._instances_items if d.get("id") == soft_snapshot.get("destinationId")),
                        None,
                    )
                if dest_defn is not None and self._secondary_is_running(dest_defn):
                    cname = self._secondary_container_name(dest_defn)
                    self._show_bossbar(cname, text, color)
                    targets.append(cname)
            if primary_online:
                self._show_bossbar(self.container, text, color)
                targets.append(self.container)
            if not targets:
                raise ActionError("No hay ningún servidor en línea donde mostrar la barra de jefe.", 409)
            payload = json.dumps({"text": text}, ensure_ascii=False)
            self._add_action_log("rcon", f"bossbar add {BOSSBAR_ID} {payload}")
            self._add_action_log("chat", f"Barra de jefe: {text}")
            self._add_action_log("ok", f"Anuncio en barra de jefe enviado a {', '.join(targets)}.")
            self._refresh_after_action()
        return {"text": text, "color": color, "targets": targets}

    # ----------------------------- watchdog de RAM ------------------------
    def _set_watchdog_alert(self, level: str, title: str, message: str, instance_id=None) -> None:
        with self._state_lock:
            self._watchdog_alert = {
                "id": secrets.token_hex(4),
                "level": level,
                "title": title,
                "message": message,
                "instanceId": instance_id,
                "at": utc_now_iso(),
                "active": True,
            }

    def _pause_secondary_for_ram(self, defn: dict, ram: dict) -> bool:
        with self._instances_lock:
            cname = self._secondary_container_name(defn)
            self._stop_secondary_container(defn)
            now = utc_now_iso()
            label = defn.get("name") or defn.get("worldName") or defn["id"]
            world_name = defn.get("worldName") or label
            message = (
                f"Uno de los servidores fue pausado por exceso de RAM: «{label}» "
                f"(mundo «{world_name}», puerto {defn.get('port')}). El servidor principal sigue en línea. "
                "Libera RAM o reduce la memoria asignada antes de reanudarlo."
            )
            with self._state_lock:
                for item in self._instances_items:
                    if item.get("id") == defn["id"]:
                        item["pausedByWatchdog"] = True
                        item["pausedAt"] = now
                        item["pauseReason"] = "Exceso de RAM"
                try:
                    self._persist_instances_meta()
                except Exception:
                    pass
                self._watchdog_last_action = {
                    "type": "paused",
                    "instanceId": defn["id"],
                    "instanceName": label,
                    "worldName": world_name,
                    "port": defn.get("port"),
                    "at": now,
                    "availableBeforeGb": ram.get("availableGb"),
                    "criticalThresholdGb": ram.get("criticalThresholdGb"),
                    "reason": "Exceso de RAM",
                }
                self._watchdog_alert = {
                    "id": secrets.token_hex(4),
                    "level": "paused",
                    "title": "Aviso de RAM",
                    "message": message,
                    "instanceId": defn["id"],
                    "at": now,
                    "active": True,
                }
                self._action_logs.append({"ts": now, "level": "warn", "text": message})
                existing = self._instances_runtime.get(defn["id"], {})
                self._instances_runtime[defn["id"]] = {
                    "exists": True,
                    "running": False,
                    "status": "exited",
                    "oomKilled": False,
                    "memUsageGb": 0.0,
                    "containerLimitGb": existing.get("containerLimitGb"),
                }
        return True

    def watchdog_tick(self, now=None) -> dict:
        with self._watchdog_lock:
            ram = self.refresh_ram_state()
            self._refresh_instances_runtime()
            with self._state_lock:
                enabled = bool(self.watchdog_enabled)
                level = ram.get("level")
                if level == "critical" and enabled:
                    self._watchdog_critical_streak += 1
                else:
                    self._watchdog_critical_streak = 0
                streak = self._watchdog_critical_streak
                items = copy.deepcopy(self._instances_items)
                runtime = copy.deepcopy(self._instances_runtime)
                if enabled and level != "critical" and self._watchdog_alert and self._watchdog_alert.get("level") == "critical":
                    self._watchdog_alert = None
            # Registrar una sola vez si Docker marcó una secundaria como OOMKilled.
            for defn in items:
                rt = runtime.get(defn["id"], {})
                iid = defn["id"]
                if rt.get("oomKilled"):
                    if iid not in self._oom_notified:
                        self._oom_notified.add(iid)
                        self._add_action_log(
                            "warn",
                            f"La instancia secundaria «{defn.get('name') or iid}» fue detenida por el OOM killer de Docker (límite de memoria del contenedor).",
                        )
                elif iid in self._oom_notified:
                    self._oom_notified.discard(iid)
            if enabled and streak >= WATCHDOG_CRITICAL_SAMPLES:
                candidates = []
                with self._state_lock:
                    soft_dest = self._soft_state.get("destinationId") if self._soft_state.get("active") else None
                for defn in items:
                    rt = runtime.get(defn["id"], {})
                    if soft_dest and defn.get("id") == soft_dest:
                        continue  # el servidor de espera no se pausa durante el Apagado Suave
                    if rt.get("running") and not defn.get("protected"):
                        candidates.append(defn)
                if candidates:
                    # La más reciente (por startedAt; desempate por createdAt) y no protegida.
                    candidates.sort(
                        key=lambda d: (str(d.get("startedAt") or ""), str(d.get("createdAt") or "")),
                        reverse=True,
                    )
                    victim = candidates[0]
                    try:
                        self._pause_secondary_for_ram(victim, ram)
                    except Exception as exc:
                        self._set_watchdog_alert(
                            "critical",
                            "Aviso de RAM",
                            f"No se pudo pausar la instancia «{victim.get('name')}» por exceso de RAM: {exc}",
                            instance_id=victim.get("id"),
                        )
                    with self._state_lock:
                        self._watchdog_critical_streak = 0
                    self._refresh_instances_runtime()
                else:
                    has_paused = any(d.get("pausedByWatchdog") for d in items)
                    running_protected = [
                        d for d in items
                        if runtime.get(d["id"], {}).get("running") and d.get("protected")
                    ]
                    if has_paused:
                        # Mantener el aviso de pausa (no sustituirlo por el aviso genérico de RAM crítica).
                        msg = None
                    elif running_protected:
                        msg = (
                            "La RAM está en nivel crítico, pero todas las instancias secundarias en ejecución están marcadas como protegidas; "
                            "el watchdog no las pausará. El servidor principal no se toca. Libera RAM o desmarca una instancia como protegida."
                        )
                    else:
                        msg = (
                            "La RAM está en nivel crítico y no hay servidores secundarios en ejecución que se puedan pausar. "
                            "El servidor principal no se toca; libera memoria o revisa Home Assistant."
                        )
                    if msg:
                        with self._state_lock:
                            already = bool(
                                self._watchdog_alert
                                and self._watchdog_alert.get("level") == "critical"
                                and self._watchdog_alert.get("message") == msg
                            )
                        if not already:
                            self._set_watchdog_alert("critical", "Aviso de RAM", msg)
            try:
                self._maintenance_health_tick()
            except Exception as exc:  # pragma: no cover - defensivo
                print(f"[bloque-central] Aviso vigilando la pasarela de mantenimiento: {exc}", flush=True)
            return self.get_state()

    def _watchdog_loop(self) -> None:
        while not self._stop_event.is_set():
            started = time.time()
            try:
                self.watchdog_tick()
            except Exception as exc:  # pragma: no cover - defensivo
                print(f"[bloque-central] Error en watchdog de RAM: {exc}", flush=True)
            elapsed = time.time() - started
            self._stop_event.wait(max(0.5, WATCHDOG_INTERVAL - elapsed))

    # ----------------------------- bucles de fondo ------------------------
    def _monitor_loop(self) -> None:
        # Esperamos un poco antes del primer ciclo: main() ya hizo una carga inicial.
        if self._stop_event.wait(2.0):
            return
        while not self._stop_event.is_set():
            started = time.time()
            try:
                self.refresh_state()
            except Exception as exc:  # pragma: no cover - defensivo
                print(f"[bloque-central] Error en monitor: {exc}", flush=True)
            elapsed = time.time() - started
            self._stop_event.wait(max(0.5, 2.0 - elapsed))

    def _stats_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                stats = self.docker.stats(self.container, timeout=6.0)
                cpu, ram = compute_stats(stats)
                with self._state_lock:
                    self._stats_cache = {"cpu": cpu, "ram": ram, "ts": time.time()}
            except Exception:
                with self._state_lock:
                    self._stats_cache = {"cpu": 0.0, "ram": 0.0, "ts": time.time()}
            self._stop_event.wait(4.0)

    # ----------------------------- playit.gg ------------------------------
    def refresh_playit(self) -> dict:
        with self._playit_refresh_lock:
            try:
                status = self.playit.get_status()
            except Exception as exc:  # pragma: no cover - defensivo
                with self._state_lock:
                    status = copy.deepcopy(self._playit_state)
                status["agentStatus"] = status.get("agentStatus") or "unavailable"
                status["agentError"] = f"Error consultando playit.gg: {exc}"
                status["updatedAt"] = utc_now_iso()
            with self._state_lock:
                self._playit_state = status
            return status

    def restart_playit_agent(self) -> dict:
        with self._action_lock:
            container = str(getattr(self.playit, "container", PLAYIT_DEFAULT_CONTAINER) or PLAYIT_DEFAULT_CONTAINER)
            try:
                self.docker.inspect(container)
            except DockerError as exc:
                raise ActionError(
                    f"No se encontró el contenedor del agente de playit ({container}). "
                    "Revisa la opción playit_container del add-on.",
                    404,
                ) from exc
            try:
                self.docker.restart(container)
            except DockerError as exc:
                raise ActionError(f"No se pudo reiniciar el agente de playit.gg: {exc}", 502) from exc
            self._add_action_log("info", "Agente de playit.gg reiniciado.")
            try:
                self.refresh_playit()
            except Exception:
                pass
        return {}

    def _playit_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.refresh_playit()
            except Exception as exc:  # pragma: no cover - defensivo
                print(f"[bloque-central] Error en monitor de playit: {exc}", flush=True)
            self._stop_event.wait(PLAYIT_REFRESH_INTERVAL)

    def start_background(self) -> None:
        threading.Thread(target=self._monitor_loop, name="mc-monitor", daemon=True).start()
        threading.Thread(target=self._stats_loop, name="mc-stats", daemon=True).start()
        threading.Thread(target=self._playit_loop, name="playit-monitor", daemon=True).start()
        threading.Thread(target=self._watchdog_loop, name="ram-watchdog", daemon=True).start()
        if self.extras is not None:
            threading.Thread(target=self.extras.extras_loop, name="bc-extras", daemon=True).start()

    def stop(self) -> None:
        self._stop_event.set()


# ---------------------------------------------------------------------------
# Servidor HTTP (estático + API)
# ---------------------------------------------------------------------------
def _normalize_request_path(raw_path: str) -> str:
    path = unquote(urlparse(raw_path).path or "/")
    # Si el proxy de ingress no quitó el prefijo, lo quitamos nosotros.
    match = re.match(r"^/api/hassio_ingress/[^/]+(/.*)?$", path)
    if match:
        path = match.group(1) or "/"
    return path or "/"


class BridgeRequestHandler(BaseHTTPRequestHandler):
    server_version = f"BloqueCentral/{APP_VERSION}"
    protocol_version = "HTTP/1.1"

    @property
    def bridge(self) -> MinecraftBridge:
        return self.server.bridge  # type: ignore[attr-defined]

    @property
    def static_dir(self) -> str:
        return self.server.static_dir  # type: ignore[attr-defined]

    def log_message(self, fmt, *args):  # silencioso salvo BLOQUE_DEBUG
        if os.environ.get("BLOQUE_DEBUG"):
            sys.stderr.write("[http] " + (fmt % args) + "\n")

    # ------------------------------------------------------------------ utils
    def _send_json(self, status: int, payload: dict, extra_headers=None) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for name, value in (extra_headers or []):
                self.send_header(str(name), str(value))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_static(self, rel_path: str) -> None:
        static_root = os.path.realpath(self.static_dir)
        candidate = os.path.realpath(os.path.join(static_root, rel_path))
        if candidate != static_root and not candidate.startswith(static_root + os.sep):
            self._send_json(404, {"ok": False, "error": "No encontrado."})
            return
        if not os.path.isfile(candidate):
            self._send_json(404, {"ok": False, "error": "No encontrado."})
            return
        ctype = mimetypes.guess_type(candidate)[0] or "application/octet-stream"
        if candidate.endswith(".html"):
            ctype = "text/html; charset=utf-8"
        elif candidate.endswith(".css"):
            ctype = "text/css; charset=utf-8"
        elif candidate.endswith(".js"):
            ctype = "text/javascript; charset=utf-8"
        elif ctype.startswith("text/"):
            ctype += "; charset=utf-8"
        try:
            with open(candidate, "rb") as handle:
                body = handle.read()
        except OSError:
            self._send_json(500, {"ok": False, "error": "No se pudo leer el archivo."})
            return
        try:
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_server_icon(self) -> None:
        icon_path = os.path.join(self.bridge.data_dir, SERVER_ICON_FILENAME)
        try:
            with open(icon_path, "rb") as handle:
                body = handle.read()
        except OSError:
            self._send_json(404, {"ok": False, "error": "El servidor no tiene icono."})
            return
        try:
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_text_download(self, filename: str, text: str) -> None:
        body = text.encode("utf-8", "replace")
        safe_name = re.sub(r'[^A-Za-z0-9._-]', '_', filename or "archivo.txt")
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Disposition", f'attachment; filename="{safe_name}"')
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_file_download(self, path: str, filename: str, content_type: str = "application/octet-stream") -> None:
        try:
            size = os.path.getsize(path)
            handle = open(path, "rb")
        except OSError:
            self._send_json(404, {"ok": False, "error": "Archivo no encontrado."})
            return
        safe_name = re.sub(r'[^A-Za-z0-9._-]', '_', filename or "archivo")
        try:
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(size))
            self.send_header("Content-Disposition", f'attachment; filename="{safe_name}"')
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if self.command != "HEAD":
                with handle:
                    shutil.copyfileobj(handle, self.wfile, 256 * 1024)
            else:
                handle.close()
        except (BrokenPipeError, ConnectionResetError):
            try:
                handle.close()
            except Exception:
                pass

    def _send_resourcepack_file(self, path: str) -> None:
        """Sirve el resource pack activo en /resourcepack/<token>/<archivo> sin pedir login."""
        parts = [part for part in path.split("/") if part != ""]
        if len(parts) != 3 or parts[0] != "resourcepack":
            self._send_json(404, {"ok": False, "error": "Resource pack no encontrado."})
            return
        token, filename = parts[1], parts[2]
        info = self.bridge.get_resourcepack_serving_info()
        if (
            not info["enabled"]
            or not info["token"]
            or not info["filename"]
            or not hmac.compare_digest(token, info["token"])
            or filename != info["filename"]
        ):
            self._send_json(404, {"ok": False, "error": "Resource pack no encontrado."})
            return
        try:
            size = os.path.getsize(info["path"])
            handle = open(info["path"], "rb")
        except OSError:
            self._send_json(404, {"ok": False, "error": "Resource pack no encontrado."})
            return
        safe_name = info["filename"].replace('"', "").replace("\r", "").replace("\n", "")
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Length", str(size))
            self.send_header("Content-Disposition", f'attachment; filename="{safe_name}"')
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if info["sha1"]:
                self.send_header("ETag", f'"{info["sha1"]}"')
            self.end_headers()
            if self.command != "HEAD":
                with handle:
                    shutil.copyfileobj(handle, self.wfile, 256 * 1024)
            else:
                handle.close()
        except (BrokenPipeError, ConnectionResetError):
            try:
                handle.close()
            except Exception:
                pass

    def _read_json_body_safe(self) -> dict:
        try:
            return self._read_json_body()
        except ActionError:
            return {}

    def _read_json_body(self, max_bytes: int = 65536):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            length = 0
        if length > max_bytes:
            raise ActionError("El cuerpo de la petición es demasiado grande.", 413)
        raw = self.rfile.read(length) if length > 0 else b""
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception:
            raise ActionError("JSON inválido.", 400)
        if not isinstance(data, dict):
            raise ActionError("Se esperaba un objeto JSON.", 400)
        return data

    # ------------------------------------------------------------------ auth
    @property
    def auth(self) -> AuthManager | None:
        return getattr(self.server, "auth", None)

    def _cookie_token(self) -> str | None:
        return cookie_session_token(self.headers.get("Cookie"))

    def _authenticated_user(self):
        auth = self.auth
        if not auth or not auth.enabled:
            return (auth.username if auth else "local")
        token = self._cookie_token()
        return auth.session_user(token)

    def _current_role(self) -> str | None:
        auth = self.auth
        if not auth or not auth.enabled:
            return "admin"
        user = self._authenticated_user()
        if not user:
            return None
        return auth.role_of(user) or "viewer"

    def _has_permission(self, permission: str | None) -> bool:
        if not permission or permission == "view":
            return True
        auth = self.auth
        user = self._authenticated_user()
        if not auth or not auth.enabled:
            return True
        return bool(user and auth.has_permission(user, permission))

    def _require_auth(self) -> bool:
        if self._authenticated_user() is not None:
            return True
        self._send_json(
            401,
            {"ok": False, "error": "Inicio de sesión requerido.", "authRequired": True},
        )
        return False

    def _require_permission(self, permission: str | None) -> bool:
        if not self._require_auth():
            return False
        if self._has_permission(permission):
            return True
        role = self._current_role() or "viewer"
        self._send_json(
            403,
            {
                "ok": False,
                "error": f"Tu rol ({AUTH_ROLE_LABELS.get(role, role)}) no permite realizar esta acción.",
                "forbidden": True,
                "requiredPermission": permission,
            },
        )
        return False

    def _client_state(self, user=None) -> dict:
        auth = self.auth
        state = self.bridge.get_state()
        auth_enabled = bool(auth and auth.enabled)
        if user is None:
            user = self._authenticated_user()
        if not auth_enabled:
            if isinstance(state, dict):
                state["session"] = {
                    "user": (auth.username if auth else "local"),
                    "role": "admin",
                    "roleLabel": AUTH_ROLE_LABELS["admin"],
                    "permissions": sorted(AUTH_ROLE_PERMISSIONS["admin"]),
                    "authEnabled": False,
                    "builtin": True,
                    "passwordSource": "disabled",
                    "totpEnabled": False,
                }
            return state
        if not user or not isinstance(state, dict):
            return state
        role = auth.role_of(user) or "viewer"
        perms = auth.permissions_of(user)
        state = filter_state_for_role(state, perms)
        account = auth.get_user(user) or {}
        state["session"] = {
            "user": user,
            "role": role,
            "roleLabel": AUTH_ROLE_LABELS.get(role, role),
            "permissions": sorted(perms),
            "authEnabled": True,
            "builtin": bool(account.get("builtin")),
            "passwordSource": account.get("passwordSource") or "local",
            "totpEnabled": bool(account.get("totpEnabled")),
        }
        if "users.manage" in perms:
            state["users"] = auth.list_users()
        return state

    def _is_https_request(self) -> bool:
        proto = str(self.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
        if proto == "https":
            return True
        return str(self.headers.get("X-Forwarded-Ssl") or "").strip().lower() == "on"

    def _client_ip(self) -> str:
        forwarded = str(self.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
        if forwarded:
            return forwarded
        try:
            return str(self.client_address[0])
        except Exception:
            return "local"

    def _health_payload(self) -> dict:
        auth = self.auth
        auth_enabled = bool(auth and auth.enabled)
        user = self._authenticated_user()
        authenticated = user is not None
        payload = {
            "ok": True,
            "app": "bloque-central",
            "version": APP_VERSION,
            "demo": False,
            "authEnabled": auth_enabled,
            "authenticated": bool(authenticated),
            "authRequired": bool(auth_enabled and not authenticated),
        }
        if auth_enabled and authenticated:
            role = auth.role_of(user) or "viewer"
            perms = auth.permissions_of(user)
            payload["authUser"] = user
            payload["authRole"] = role
            payload["authRoleLabel"] = AUTH_ROLE_LABELS.get(role, role)
            payload["authPermissions"] = sorted(perms)
            payload["totpEnabled"] = bool(auth.is_totp_enabled(user))
        elif auth_enabled:
            # Para la pantalla de login: indica si la cuenta principal usa 2FA.
            payload["totpEnabled"] = bool(auth and auth.totp_enabled)
        return payload

    def _handle_bridge_chat_get(self) -> None:
        extras = self.bridge.extras
        if extras is None:
            self._send_json(503, {"ok": False, "error": "Funciones extra no disponibles."})
            return
        query = urllib.parse.parse_qs(urlparse(self.path).query)
        payload = {
            "token": (query.get("token") or [""])[0],
            "name": (query.get("name") or ["Externo"])[0],
            "message": (query.get("message") or [""])[0],
        }
        try:
            result = extras.inbound_chat(payload)
            self._send_json(200, {"ok": True, "result": result})
        except ActionError as exc:
            self._send_json(exc.status, {"ok": False, "error": str(exc)})
        except Exception as exc:
            self._send_json(500, {"ok": False, "error": str(exc)})

    def _handle_login(self) -> None:
        auth = self.auth
        if not auth or not auth.enabled:
            self._send_json(400, {"ok": False, "error": "El inicio de sesión está desactivado en este add-on."})
            return
        try:
            payload = self._read_json_body()
        except ActionError as exc:
            self._send_json(exc.status, {"ok": False, "error": str(exc)})
            return
        ip = self._client_ip()
        allowed, retry_after = auth.check_rate_limit(ip)
        if not allowed:
            self._send_json(
                429,
                {
                    "ok": False,
                    "error": f"Demasiados intentos fallidos. Espera {retry_after} s antes de volver a intentarlo.",
                    "retryAfterSeconds": retry_after,
                },
                [("Retry-After", str(retry_after))],
            )
            return
        username = str(payload.get("username") or "").strip()
        password = payload.get("password")
        if not isinstance(password, str):
            password = ""
        account = auth.authenticate(username, password)
        if not account:
            auth.record_failure(ip)
            if self.bridge.extras is not None:
                self.bridge.extras.audit(ip, "auth.login.failed", f"usuario={username[:32]}")
            self._send_json(
                401,
                {"ok": False, "error": "Usuario o contraseña incorrectos.", "authRequired": True, "totpEnabled": bool(auth.totp_enabled)},
            )
            return
        account_name = account["username"]
        if auth.is_totp_enabled(account_name) and not auth.verify_totp(payload.get("totp"), username=account_name):
            auth.record_failure(ip)
            if self.bridge.extras is not None:
                self.bridge.extras.audit(ip, "auth.login.totp_failed", f"usuario={account_name[:32]}")
            self._send_json(
                401,
                {"ok": False, "error": "Código de verificación en dos pasos incorrecto o faltante.", "authRequired": True, "totpRequired": True, "totpEnabled": True},
            )
            return
        auth.record_success(ip)
        token = auth.create_session(account_name)
        if self.bridge.extras is not None:
            self.bridge.extras.audit(account_name, "auth.login", f"ip={ip} rol={account['role']}")
        headers = [("Set-Cookie", auth.cookie_header(token, secure=self._is_https_request()))]
        role = account["role"]
        perms = auth.permissions_of(account_name)
        self._send_json(
            200,
            {
                "ok": True,
                "user": account_name,
                "role": role,
                "roleLabel": AUTH_ROLE_LABELS.get(role, role),
                "permissions": sorted(perms),
                "authEnabled": True,
                "totpEnabled": bool(account.get("totpEnabled")),
                "state": self._client_state(user=account_name),
            },
            headers,
        )

    def _handle_totp_request(self, path: str) -> None:
        auth = self.auth
        if not auth or not auth.enabled:
            self._send_json(400, {"ok": False, "error": "El inicio de sesión está desactivado."})
            return
        try:
            payload = self._read_json_body()
            user = self._authenticated_user()
            if not user:
                self._send_json(401, {"ok": False, "error": "Inicio de sesión requerido.", "authRequired": True})
                return
            if path == "/api/auth/totp/setup":
                setup = auth.setup_totp(user)
                if self.bridge.extras is not None:
                    self.bridge.extras.audit(user, "auth.totp.setup", "Secreto 2FA generado")
                self._send_json(200, {"ok": True, "result": setup})
                return
            if path == "/api/auth/totp/enable":
                auth.enable_totp(payload.get("code"), username=user)
                if self.bridge.extras is not None:
                    self.bridge.extras.audit(user, "auth.totp.enable", "2FA activado")
                self._send_json(200, {"ok": True, "state": self._client_state()})
                return
            if path == "/api/auth/totp/disable":
                auth.disable_totp(payload.get("code"), username=user)
                if self.bridge.extras is not None:
                    self.bridge.extras.audit(user, "auth.totp.disable", "2FA desactivado")
                self._send_json(200, {"ok": True, "state": self._client_state()})
                return
            self._send_json(404, {"ok": False, "error": "No encontrado."})
        except ActionError as exc:
            self._send_json(exc.status, {"ok": False, "error": str(exc)})
        except ValueError as exc:
            self._send_json(400, {"ok": False, "error": str(exc)})
        except Exception as exc:  # pragma: no cover - defensivo
            self._send_json(500, {"ok": False, "error": f"Error interno: {exc}"})

    def _handle_password_change(self) -> None:
        auth = self.auth
        if not auth or not auth.enabled:
            self._send_json(400, {"ok": False, "error": "El inicio de sesión está desactivado en este add-on."})
            return
        try:
            payload = self._read_json_body()
            user = self._authenticated_user()
            if not user:
                self._send_json(401, {"ok": False, "error": "Inicio de sesión requerido.", "authRequired": True})
                return
            current = payload.get("currentPassword")
            if not isinstance(current, str):
                current = ""
            auth.change_password(user, current, payload.get("newPassword"), keep_token=self._cookie_token())
            if self.bridge.extras is not None:
                self.bridge.extras.audit(user, "auth.password.change", "Contraseña actualizada")
            self._send_json(200, {"ok": True, "state": self._client_state(user=user)})
        except ActionError as exc:
            self._send_json(exc.status, {"ok": False, "error": str(exc)})
        except ValueError as exc:
            self._send_json(400, {"ok": False, "error": str(exc)})
        except Exception as exc:  # pragma: no cover - defensivo
            self._send_json(500, {"ok": False, "error": f"Error interno: {exc}"})

    def _handle_users_get(self) -> None:
        auth = self.auth
        if not auth or not auth.enabled:
            self._send_json(400, {"ok": False, "error": "El inicio de sesión está desactivado en este add-on."})
            return
        roles = [
            {"id": role, "label": AUTH_ROLE_LABELS[role], "description": AUTH_ROLE_DESCRIPTIONS[role]}
            for role in AUTH_ROLES
        ]
        self._send_json(200, {"ok": True, "users": auth.list_users(), "roles": roles})

    def _handle_users_post(self, path: str) -> None:
        auth = self.auth
        if not auth or not auth.enabled:
            self._send_json(400, {"ok": False, "error": "El inicio de sesión está desactivado en este add-on."})
            return
        try:
            payload = self._read_json_body()
            actor = self._authenticated_user() or "panel"
            result_user = None
            if path == "/api/users/create":
                result_user = auth.create_user(payload.get("username"), payload.get("password"), payload.get("role"))
                if self.bridge.extras is not None:
                    self.bridge.extras.audit(actor, "users.create", f"{result_user['username']} rol={result_user['role']}")
            elif path == "/api/users/update":
                username = str(payload.get("username") or "").strip()
                role = payload.get("role") if "role" in payload else None
                password = payload.get("password") if payload.get("password") not in (None, "") else None
                keep_token = self._cookie_token() if username.casefold() == actor.casefold() else None
                result_user = auth.update_user(username, role=role, password=password, keep_token=keep_token)
                detail = f"{result_user['username']} rol={result_user['role']}"
                if password is not None:
                    detail += " (contraseña restablecida)"
                if self.bridge.extras is not None:
                    self.bridge.extras.audit(actor, "users.update", detail)
            elif path == "/api/users/delete":
                username = str(payload.get("username") or "").strip()
                auth.delete_user(username, actor=actor)
                if self.bridge.extras is not None:
                    self.bridge.extras.audit(actor, "users.delete", username[:64])
            else:
                self._send_json(404, {"ok": False, "error": "No encontrado."})
                return
            self._send_json(200, {"ok": True, "user": result_user, "state": self._client_state()})
        except ActionError as exc:
            self._send_json(exc.status, {"ok": False, "error": str(exc)})
        except ValueError as exc:
            self._send_json(400, {"ok": False, "error": str(exc)})
        except Exception as exc:  # pragma: no cover - defensivo
            self._send_json(500, {"ok": False, "error": f"Error interno: {exc}"})

    def _handle_logout(self) -> None:
        auth = self.auth
        user = self._authenticated_user() or (auth.username if auth else "panel")
        token = self._cookie_token()
        if auth and token:
            auth.destroy_session(token)
        if self.bridge.extras is not None:
            try:
                self.bridge.extras.audit(user, "auth.logout", "")
            except Exception:
                pass
        headers = []
        if auth:
            headers.append(("Set-Cookie", auth.clear_cookie_header(secure=self._is_https_request())))
        self._send_json(200, {"ok": True}, headers)

    # ------------------------------------------------------- página pública
    def _public_status_enabled(self) -> bool:
        return bool(getattr(self.bridge, "public_status_enabled", True))

    def _public_announcements(self) -> list:
        extras = self.bridge.extras
        if extras is None or not hasattr(extras, "public_announcements_state"):
            return []
        try:
            return extras.public_announcements_state()
        except Exception:
            return []

    def _handle_public_status(self) -> None:
        if not self._public_status_enabled():
            self._send_json(404, {"ok": False, "error": "La página pública está desactivada."})
            return
        try:
            status = build_public_status(self.bridge.get_state(), self._public_announcements())
            self._send_json(200, {"ok": True, "status": status})
        except Exception as exc:  # pragma: no cover - defensivo
            self._send_json(500, {"ok": False, "error": f"Error interno: {exc}"})

    def _handle_public_page(self) -> None:
        if not self._public_status_enabled():
            self._send_json(404, {"ok": False, "error": "La página pública está desactivada."})
            return
        self._send_static("public.html")

    def _send_public_announcement_image(self, filename: str) -> None:
        if not self._public_status_enabled():
            self._send_json(404, {"ok": False, "error": "La página pública está desactivada."})
            return
        name = str(filename or "").strip().strip("/")
        extras = self.bridge.extras
        found = extras.public_media_path(name) if extras is not None and hasattr(extras, "public_media_path") else None
        if not found:
            self._send_json(404, {"ok": False, "error": "Imagen no encontrada."})
            return
        full, ctype = found
        try:
            with open(full, "rb") as handle:
                body = handle.read()
        except OSError:
            self._send_json(404, {"ok": False, "error": "Imagen no encontrada."})
            return
        try:
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "public, max-age=300")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    # -------------------------------------------------------------------- GET
    def do_GET(self):
        path = _normalize_request_path(self.path)
        if path.startswith("/resourcepack/"):
            self._send_resourcepack_file(path)
            return
        if path == "/api/health":
            self._send_json(200, self._health_payload())
            return
        if path == "/api/bridge/chat":
            self._handle_bridge_chat_get()
            return
        if path == "/api/public/status":
            self._handle_public_status()
            return
        if path == "/api/public/icon":
            if not self._public_status_enabled():
                self._send_json(404, {"ok": False, "error": "La página pública está desactivada."})
                return
            self._send_server_icon()
            return
        if path.startswith("/api/public/announcement-image/"):
            self._send_public_announcement_image(path[len("/api/public/announcement-image/"):])
            return
        if path in ("/status", "/status/", "/estado", "/estado/", "/public", "/public/"):
            self._handle_public_page()
            return
        if path == "/api/state":
            if not self._require_auth():
                return
            try:
                state = self._client_state()
                self._send_json(200, {"ok": True, "state": state, "version": APP_VERSION, "session": state.get("session")})
            except Exception as exc:  # pragma: no cover - defensivo
                self._send_json(500, {"ok": False, "error": f"Error interno: {exc}"})
            return
        if path == "/api/users":
            if not self._require_permission("users.manage"):
                return
            self._handle_users_get()
            return
        if path == "/api/server-icon":
            if not self._require_auth():
                return
            self._send_server_icon()
            return
        if path == "/api/logs/download":
            if not self._require_auth():
                return
            extras = self.bridge.extras
            text = extras.logs_text() if extras is not None else ""
            if not text:
                try:
                    text = strip_ansi(self.bridge.docker.logs(self.bridge.container, tail=3000) or "")
                except Exception:
                    text = ""
            self._send_text_download("bloque-central-consola.txt", text)
            return
        if path == "/api/backups/download":
            if not self._require_permission("system.manage"):
                return
            query = urllib.parse.parse_qs(urlparse(self.path).query)
            name = str((query.get("name") or [""])[0]).strip()
            extras = self.bridge.extras
            if extras is None or not name or os.path.basename(name) != name or not name.startswith("backup-") or not name.endswith(".zip"):
                self._send_json(400, {"ok": False, "error": "Backup inválido."})
                return
            full = extras._backup_zip_path(name)
            if not os.path.isfile(full):
                self._send_json(404, {"ok": False, "error": "El backup no existe."})
                return
            self._send_file_download(full, name, "application/zip")
            return

        if path in ("", "/"):
            self._send_static("index.html")
            return
        self._send_static(path.lstrip("/"))

    def do_HEAD(self):
        path = _normalize_request_path(self.path)
        if path.startswith("/resourcepack/"):
            self._send_resourcepack_file(path)
            return
        if path == "/api/health":
            self._send_json(200, self._health_payload())
            return
        if path == "/api/public/status":
            self._handle_public_status()
            return
        if path == "/api/public/icon":
            if not self._public_status_enabled():
                self._send_json(404, {"ok": False, "error": "La página pública está desactivada."})
                return
            self._send_server_icon()
            return
        if path.startswith("/api/public/announcement-image/"):
            self._send_public_announcement_image(path[len("/api/public/announcement-image/"):])
            return
        if path in ("/status", "/status/", "/estado", "/estado/", "/public", "/public/"):
            self._handle_public_page()
            return
        if path == "/api/server-icon":
            if not self._require_auth():
                return
            self._send_server_icon()
            return
        if path in ("", "/"):
            self._send_static("index.html")
            return
        self._send_static(path.lstrip("/"))

    # ------------------------------------------------------------------- POST
    def do_POST(self):
        path = _normalize_request_path(self.path)

        if path == "/api/auth/login":
            self._handle_login()
            return
        if path == "/api/auth/logout":
            self._read_json_body_safe()
            self._handle_logout()
            return
        if path == "/api/bridge/chat":
            try:
                payload = self._read_json_body(max_bytes=16384)
                extras = self.bridge.extras
                if extras is None:
                    raise ActionError("Funciones extra no disponibles.", 503)
                result = extras.inbound_chat(payload)
                self._send_json(200, {"ok": True, "result": result})
            except ActionError as exc:
                self._send_json(exc.status, {"ok": False, "error": str(exc)})
            except Exception as exc:  # pragma: no cover - defensivo
                self._send_json(500, {"ok": False, "error": f"Error interno: {exc}"})
            return

        if not self._require_auth():
            return

        if path.startswith("/api/auth/totp/"):
            self._handle_totp_request(path)
            return

        if path == "/api/auth/password":
            self._handle_password_change()
            return

        if path.startswith("/api/users/"):
            if not self._require_permission("users.manage"):
                return
            self._handle_users_post(path)
            return

        if path.startswith("/api/extras/"):
            action = path[len("/api/extras/"):].strip().lower()
            required = EXTRAS_ACTION_PERMISSIONS.get(action, "system.manage")
            if not self._require_permission(required):
                return
            try:
                extras = self.bridge.extras
                if extras is None:
                    raise ActionError("Funciones extra no disponibles.", 503)
                if action == "addon_upload":
                    max_bytes = 320 * 1024 * 1024
                elif action == "public_announcement_add":
                    max_bytes = PUBLIC_ANNOUNCEMENT_MAX_BODY_BYTES
                else:
                    max_bytes = 2 * 1024 * 1024
                payload = self._read_json_body(max_bytes=max_bytes)
                payload["_user"] = self._authenticated_user() or "panel"
                result = extras.handle_action(action, payload)
                self._send_json(200, {"ok": True, "state": self._client_state(), "result": result})
            except ActionError as exc:
                self._send_json(exc.status, {"ok": False, "error": str(exc)})
            except Exception as exc:  # pragma: no cover - defensivo
                self._send_json(500, {"ok": False, "error": f"Error interno: {exc}"})
            return

        route_permission = POST_ROUTE_PERMISSIONS.get(path)
        if route_permission and not self._require_permission(route_permission):
            return

        if self.bridge.extras is not None and not path.startswith("/api/auth/"):
            try:
                self.bridge.extras.audit(self._authenticated_user() or "panel", "panel.action", path)
            except Exception:
                pass

        if path == "/api/restart":
            try:
                self._read_json_body()
                self.bridge.start_restart()
                self._send_json(200, {"ok": True, "state": self._client_state()})
            except ActionError as exc:
                self._send_json(exc.status, {"ok": False, "error": str(exc)})
            except Exception as exc:  # pragma: no cover - defensivo
                self._send_json(500, {"ok": False, "error": f"Error interno: {exc}"})
            return

        if path == "/api/playit/restart":
            try:
                self._read_json_body()
                self.bridge.restart_playit_agent()
                self._send_json(200, {"ok": True, "state": self._client_state()})
            except ActionError as exc:
                self._send_json(exc.status, {"ok": False, "error": str(exc)})
            except Exception as exc:  # pragma: no cover - defensivo
                self._send_json(500, {"ok": False, "error": f"Error interno: {exc}"})
            return

        if path == "/api/server/profile":
            try:
                payload = self._read_json_body()
                self.bridge.start_profile_update(
                    payload.get("motd"),
                    payload.get("iconBase64"),
                    bool(payload.get("removeIcon")),
                    payload.get("quietRconChat") if isinstance(payload.get("quietRconChat"), bool) else None,
                )
                self._send_json(200, {"ok": True, "state": self._client_state()})
            except ActionError as exc:
                self._send_json(exc.status, {"ok": False, "error": str(exc)})
            except Exception as exc:  # pragma: no cover - defensivo
                self._send_json(500, {"ok": False, "error": f"Error interno: {exc}"})
            return

        if path == "/api/server/address":
            try:
                payload = self._read_json_body()
                result = self.bridge.set_server_address(payload.get("address"))
                self._send_json(200, {"ok": True, "state": self._client_state(), "result": result})
            except ActionError as exc:
                self._send_json(exc.status, {"ok": False, "error": str(exc)})
            except Exception as exc:  # pragma: no cover - defensivo
                self._send_json(500, {"ok": False, "error": f"Error interno: {exc}"})
            return

        if path == "/api/worlds/create":
            try:
                payload = self._read_json_body()
                self.bridge.start_world_create(payload.get("name"))
                self._send_json(200, {"ok": True, "state": self._client_state()})
            except ActionError as exc:
                self._send_json(exc.status, {"ok": False, "error": str(exc)})
            except Exception as exc:  # pragma: no cover - defensivo
                self._send_json(500, {"ok": False, "error": f"Error interno: {exc}"})
            return

        if path == "/api/worlds/switch":
            try:
                payload = self._read_json_body()
                self.bridge.start_world_switch(payload.get("id"))
                self._send_json(200, {"ok": True, "state": self._client_state()})
            except ActionError as exc:
                self._send_json(exc.status, {"ok": False, "error": str(exc)})
            except Exception as exc:  # pragma: no cover - defensivo
                self._send_json(500, {"ok": False, "error": f"Error interno: {exc}"})
            return

        if path == "/api/worlds/delete":
            try:
                payload = self._read_json_body()
                self.bridge.start_world_delete(payload.get("id"), payload.get("confirmName"))
                self._send_json(200, {"ok": True, "state": self._client_state()})
            except ActionError as exc:
                self._send_json(exc.status, {"ok": False, "error": str(exc)})
            except Exception as exc:  # pragma: no cover - defensivo
                self._send_json(500, {"ok": False, "error": f"Error interno: {exc}"})
            return

        instance_routes = {
            "/api/instances/estimate": lambda p: self.bridge.estimate_instance(p.get("worldId"), p.get("memoryGb")),
            "/api/instances/create": lambda p: self.bridge.create_secondary(
                p.get("worldId"), p.get("port"), p.get("memoryGb"), bool(p.get("protected")), bool(p.get("force"))
            ),
            "/api/instances/start": lambda p: self.bridge.start_secondary(p.get("id"), bool(p.get("force"))),
            "/api/instances/stop": lambda p: self.bridge.stop_secondary(p.get("id")),
            "/api/instances/update": lambda p: self.bridge.update_secondary(p.get("id"), p.get("memoryGb"), p.get("protected")),
            "/api/instances/delete": lambda p: self.bridge.delete_secondary(p.get("id")),
            "/api/instances/sync": lambda p: self.bridge.sync_secondary(p.get("id")),
            "/api/instances/primary-memory": lambda p: self.bridge.set_primary_memory(p.get("memoryGb")),
            "/api/watchdog/dismiss": lambda p: self.bridge.dismiss_watchdog_alert(),
            "/api/error/dismiss": lambda p: self.bridge.dismiss_last_error(),
            "/api/swap/create": lambda p: self.bridge.create_swap(p.get("sizeGb")),
            "/api/swap/activate": lambda p: self.bridge.activate_swap(),
            "/api/swap/deactivate": lambda p: self.bridge.deactivate_swap(),
            "/api/swap/delete": lambda p: self.bridge.delete_swap(),
        }
        soft_routes = {
            "/api/soft/options": lambda p: self.bridge.soft_options(),
            "/api/soft/shutdown": lambda p: self.bridge.start_soft_shutdown(
                p.get("destinationId"),
                p.get("bossbarText"),
                p.get("bossbarColor"),
                p.get("destinationHost"),
                p.get("destinationPort"),
                p.get("delaySeconds"),
                p.get("maintenanceMessage1"),
                p.get("maintenanceMessage2"),
                p.get("maintenanceIconBase64"),
                bool(p.get("maintenanceRemoveIcon")),
            ),
            "/api/soft/return": lambda p: self.bridge.start_soft_return(
                p.get("bossbarText"),
                p.get("bossbarColor"),
                p.get("delaySeconds"),
            ),
            "/api/soft/maintenance": lambda p: self.bridge.update_maintenance_config(p),
            "/api/soft/bossbar": lambda p: self.bridge.action_bossbar_announce(
                p.get("message"),
                p.get("color") or p.get("bossbarColor"),
            ),
            "/api/soft/restart": lambda p: self.bridge.start_safe_restart(
                p.get("destinationId"),
                p.get("bossbarText"),
                p.get("bossbarColor"),
                p.get("destinationHost"),
                p.get("destinationPort"),
                p.get("delaySeconds"),
            ),
            "/api/soft/repair-gateway": lambda p: self.bridge.repair_maintenance_gateway(),
            "/api/datapacks/list": lambda p: self.bridge.list_datapacks(p.get("worldId")),
            "/api/datapacks/upload": lambda p: self.bridge.upload_datapack(
                p.get("worldId"), p.get("filename"), p.get("dataBase64"), bool(p.get("overwrite"))
            ),
            "/api/datapacks/delete": lambda p: self.bridge.delete_datapack(p.get("worldId"), p.get("name")),
            "/api/resourcepack/get": lambda p: self.bridge.resourcepack_state(bool(p.get("refresh"))),
            "/api/resourcepack/upload": lambda p: self.bridge.upload_resourcepack(
                p.get("filename"), p.get("dataBase64")
            ),
            "/api/resourcepack/apply": lambda p: self.bridge.apply_resourcepack(
                p.get("required"), p.get("prompt"), p.get("urlMode"), p.get("baseUrl"), p.get("customUrl")
            ),
            "/api/resourcepack/delete": lambda p: self.bridge.delete_resourcepack(),
        }
        if path in instance_routes or path in soft_routes:
            try:
                if path == "/api/datapacks/upload":
                    max_bytes = DATAPACK_MAX_BODY_BYTES
                elif path == "/api/resourcepack/upload":
                    max_bytes = RESOURCEPACK_MAX_BODY_BYTES
                else:
                    max_bytes = 65536
                payload = self._read_json_body(max_bytes=max_bytes)
                result = (instance_routes.get(path) or soft_routes[path])(payload)
                self._send_json(200, {"ok": True, "state": self._client_state(), "result": result})
            except ActionError as exc:
                self._send_json(exc.status, {"ok": False, "error": str(exc)})
            except Exception as exc:  # pragma: no cover - defensivo
                self._send_json(500, {"ok": False, "error": f"Error interno: {exc}"})
            return

        if path == "/api/action":
            try:
                payload = self._read_json_body()
                action_type = str(payload.get("type") or "").strip().lower()
                required = ACTION_PERMISSIONS.get(action_type)
                if required is None:
                    raise ActionError("Acción no reconocida.", 400)
                if not self._require_permission(required):
                    return
                if self.bridge.extras is not None:
                    try:
                        self.bridge.extras.audit(self._authenticated_user() or "panel", f"action.{action_type}", "")
                    except Exception:
                        pass
                result = self._dispatch_action(action_type, payload)
                self._send_json(
                    200,
                    {"ok": True, "state": self._client_state(), "result": result},
                )
            except ActionError as exc:
                self._send_json(exc.status, {"ok": False, "error": str(exc)})
            except Exception as exc:  # pragma: no cover - defensivo
                self._send_json(500, {"ok": False, "error": f"Error interno: {exc}"})
            return

        self._send_json(404, {"ok": False, "error": "No encontrado."})

    def _dispatch_action(self, action_type: str, payload: dict):
        bridge = self.bridge
        if action_type == "set_time":
            return bridge.action_set_time(payload.get("preset"))
        if action_type == "set_difficulty":
            return bridge.action_set_difficulty(payload.get("level"))
        if action_type == "set_weather":
            return bridge.action_set_weather(payload.get("kind"))
        if action_type == "op":
            return bridge.action_op(payload.get("name"))
        if action_type == "deop":
            return bridge.action_deop(payload.get("name"))
        if action_type == "set_whitelist":
            return bridge.action_set_whitelist(bool(payload.get("enabled")))
        if action_type == "whitelist_add":
            return bridge.action_whitelist_add(payload.get("name"))
        if action_type == "whitelist_remove":
            return bridge.action_whitelist_remove(payload.get("name"))
        if action_type == "save_world":
            return bridge.action_save_world()
        if action_type == "announce":
            return bridge.action_announce(
                payload.get("message"),
                payload.get("subtitle"),
                payload.get("mode") or "chat",
                payload.get("times"),
            )
        if action_type in ("bossbar_announce", "announce_bossbar"):
            return bridge.action_bossbar_announce(
                payload.get("message"),
                payload.get("color") or payload.get("bossbarColor"),
            )
        if action_type == "run_command":
            allow_any = True
            auth = self.auth
            if auth and auth.enabled:
                allow_any = self._current_role() == "admin"
            return bridge.action_run_command(payload.get("command"), allow_any=allow_any)
        raise ActionError("Acción no reconocida.", 400)


class BridgeHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, bridge: MinecraftBridge, static_dir: str, auth: AuthManager | None = None):
        self.bridge = bridge
        self.static_dir = static_dir
        self.auth = auth
        super().__init__(address, BridgeRequestHandler)


def default_static_dir() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")


def main() -> None:
    options = load_options()
    socket_path = os.environ.get("DOCKER_SOCKET", "/var/run/docker.sock")
    static_dir = os.environ.get("BLOQUE_STATIC") or default_static_dir()
    try:
        port = int(os.environ.get("BLOQUE_PORT") or os.environ.get("PORT") or 8099)
    except ValueError:
        port = 8099

    print(
        f"[bloque-central] v{APP_VERSION} · contenedor={options['container_name']} · "
        f"socket={socket_path} · static={static_dir}",
        flush=True,
    )

    bridge = MinecraftBridge(DockerClient(socket_path), options)

    # Reparar propietario de archivos/carpetas de /data que hayan quedado como root
    # (el add-on corre como root y mc-server como uid 1000). Sin esto, Paper falla con
    # «AccessDeniedException: ./world/session.lock» y «Can not write to file server.properties».
    ownership_fixed = 0
    try:
        ownership_fixed = bridge.repair_data_ownership()
        if ownership_fixed:
            print(
                f"[bloque-central] Propietario corregido en {ownership_fixed} archivo(s)/carpeta(s) de {options['data_dir']} "
                "para que el servidor de Minecraft pueda escribir.",
                flush=True,
            )
    except Exception as exc:
        print(f"[bloque-central] Aviso reparando propietario de archivos: {exc}", flush=True)

    # Primera carga síncrona (sin consultar versión aún) para servir estado real cuanto antes.
    try:
        bridge.refresh_state(force_files=True)
        bridge._refresh_instances_runtime()
        bridge._sync_global_datapacks()
        bridge.ensure_swap_on_start()
        bridge._apply_no_connection_throttle_primary()
        if bridge.extras is not None:
            try:
                bridge.extras.sample_stats(force=True)
                bridge.extras.push_ha_sensors(force=True)
            except Exception:
                pass
        if ownership_fixed:
            bridge._add_action_log(
                "info",
                f"Se corrigió el propietario de {ownership_fixed} archivo(s)/carpeta(s) del servidor que habían quedado como root "
                "(causa de «AccessDeniedException: ./world/session.lock» y «Can not write to file server.properties»).",
            )
    except Exception as exc:
        print(f"[bloque-central] Carga inicial con errores: {exc}", flush=True)
    bridge.start_background()

    auth = AuthManager(options, options["data_dir"])
    if auth.enabled and auth.source == "config":
        print(
            f"[bloque-central] Inicio de sesión activado para el usuario '{auth.username}' "
            "(contraseña definida en panel_password).",
            flush=True,
        )
    elif not auth.enabled:
        print("[bloque-central] Inicio de sesión del panel desactivado (panel_auth_enabled=false).", flush=True)

    httpd = BridgeHTTPServer(("0.0.0.0", port), bridge, static_dir, auth=auth)

    def _shutdown(signum, _frame):
        print(f"[bloque-central] Señal {signum} recibida, cerrando…", flush=True)
        bridge.stop()
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    try:
        signal.signal(signal.SIGTERM, _shutdown)
        signal.signal(signal.SIGINT, _shutdown)
    except (ValueError, OSError):
        pass

    print(f"[bloque-central] Escuchando en 0.0.0.0:{port} (ingress)", flush=True)
    try:
        httpd.serve_forever(poll_interval=0.5)
    finally:
        bridge.stop()
        httpd.server_close()
        print("[bloque-central] Detenido.", flush=True)


if __name__ == "__main__":
    main()
