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
import http.client
import json
import mimetypes
import os
import re
import shutil
import signal
import socket
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.request
from collections import deque
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, unquote, urlparse

APP_VERSION = "0.6.0"
DEFAULT_OPTIONS = {
    "container_name": "mc-server",
    "server_address": "homeassistant.local:25565",
    "max_log_lines": 220,
    "data_dir": "/share/servidor",
    "playit_container": "playit-agent",
    "playit_api_key": "",
}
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


def parse_memory_gb(inspect: dict) -> float:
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
    return 6.0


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
    return {
        "container_name": container,
        "server_address": address,
        "max_log_lines": max_logs,
        "data_dir": data_dir,
        "playit_container": playit_container,
        "playit_api_key": playit_api_key,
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


def normalize_playit_tunnel(raw, source: str):
    if not isinstance(raw, dict):
        return None
    tunnel_id = str(raw.get("id") or "").strip()
    if not tunnel_id:
        return None
    if source == "agent":
        disabled = raw.get("disabled")
        active = not bool(disabled)
        disabled_reason = disabled if isinstance(disabled, str) and disabled else ("disabled" if disabled else None)
    else:
        disabled_reason = raw.get("disabled_reason") or None
        if isinstance(disabled_reason, dict):
            disabled_reason = str(disabled_reason.get("reason") or disabled_reason.get("type") or "")
        active = bool(raw.get("active", True)) and not bool(disabled_reason)
        disabled_reason = str(disabled_reason) if disabled_reason else None
    origin = raw.get("origin") if isinstance(raw.get("origin"), dict) else {}
    origin_data = origin.get("data") if isinstance(origin.get("data"), dict) else {}
    local_ip = raw.get("local_ip") or origin_data.get("local_ip") or ""
    local_port = raw.get("local_port")
    if local_port is None:
        local_port = origin_data.get("local_port")
    try:
        local_port = int(local_port) if local_port is not None else None
    except (TypeError, ValueError):
        local_port = None
    region = raw.get("region")
    if isinstance(region, dict):
        region = region.get("name") or region.get("id") or ""
    return {
        "id": tunnel_id,
        "name": str(raw.get("name") or "Túnel").strip(),
        "domain": _playit_domain(raw.get("domain")) or str(raw.get("assigned_domain") or "").strip() or str(raw.get("custom_domain") or "").strip(),
        "localIp": str(local_ip or ""),
        "localPort": local_port,
        "proto": str(raw.get("proto") or raw.get("port_type") or ""),
        "tunnelType": str(raw.get("tunnel_type") or ""),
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
        self.address = options.get("server_address") or ""
        self.max_logs = int(options.get("max_log_lines") or 220)
        self.data_dir = str(options.get("data_dir") or "/share/servidor")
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

        self._state_lock = threading.RLock()
        self._refresh_lock = threading.Lock()
        self._playit_refresh_lock = threading.Lock()
        self._action_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._started_at = time.time()

        self._server_cache = {
            "name": self.container,
            "motd": "Minecraft Server",
            "address": self.address,
            "edition": "Java Edition",
            "version": "",
            "runtime": "",
            "memory": 6.0,
            "maxPlayers": 20,
            "iconUrl": None,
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
            "updatedAt": utc_now_iso(),
        }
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
            "logs": [dict(item) for item in logs],
            "meta": meta,
        }

    def get_state(self) -> dict:
        with self._state_lock:
            return self._compose_state_locked()

    def _add_action_log(self, level: str, text: str) -> None:
        with self._state_lock:
            self._action_logs.append({"ts": utc_now_iso(), "level": level, "text": text})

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
        with self._state_lock:
            for entry in entries:
                key = f"{entry['ts']}|{entry['text']}"
                if key in self._seen_log_keys:
                    continue
                self._seen_log_keys.add(key)
                self._seen_log_order.append(key)
                self._log_ring.append(entry)
            while len(self._seen_log_order) > 6000:
                old = self._seen_log_order.popleft()
                self._seen_log_keys.discard(old)
            self._log_initialized = True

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
                with self._state_lock:
                    self._server_cache["motd"] = motd
                    self._level_name = level_name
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
    def _assert_ready(self) -> None:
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

    def action_announce(self, raw_message) -> dict:
        message = normalize_message(raw_message)
        with self._action_lock:
            self._assert_ready()
            self._rcon_or_raise(f"say {message}")
            self._add_action_log("rcon", f"say {message}")
            self._add_action_log("chat", f"Anuncio: {message}")
            self._add_action_log("ok", "Anuncio enviado a todos los jugadores.")
            self._refresh_after_action()
        return {}

    def action_run_command(self, raw) -> dict:
        """Consola con allowlist. Nunca lanza ActionError: devuelve {ok, error?}."""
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

                if head == "time" and len(rest) == 2 and rest[0].lower() == "set":
                    preset = rest[1].lower()
                    if preset not in TIME_PRESETS:
                        raise ActionError("Uso: time set day|noon|night|midnight")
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

                if head == "difficulty" and len(rest) == 1:
                    level = rest[0].lower()
                    if level not in DIFFICULTIES:
                        raise ActionError("Uso: difficulty peaceful|easy|normal|hard")
                    self._rcon_or_raise(f"difficulty {level}")
                    self._add_action_log("rcon", f"difficulty {level}")
                    self._add_action_log("info", f"Dificultad cambiada a {level}.")
                    self._add_action_log("out", f"The difficulty has been set to {level}")
                    with self._state_lock:
                        self._world_cache["difficulty"] = level
                    self._world_query_ts = time.time()
                    self._refresh_after_action()
                    return {"ok": True, "output": f"The difficulty has been set to {level}"}

                if head == "weather" and len(rest) == 1:
                    kind = rest[0].lower()
                    if kind not in WEATHERS:
                        raise ActionError("Uso: weather clear|rain|thunder")
                    self._rcon_or_raise(f"weather {kind}")
                    self._add_action_log("rcon", f"weather {kind}")
                    self._add_action_log("info", f"Clima cambiado a {kind}.")
                    self._add_action_log("out", f"Set the weather to {kind}")
                    with self._state_lock:
                        self._world_cache["weather"] = kind
                    self._refresh_after_action()
                    return {"ok": True, "output": f"Set the weather to {kind}"}

                if head == "say":
                    if not arg:
                        raise ActionError("Uso: say <mensaje>")
                    message = normalize_message(arg)
                    self._rcon_or_raise(f"say {message}")
                    self._add_action_log("rcon", f"say {message}")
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
                    raise ActionError("Uso: whitelist on|off|add <jugador>|remove <jugador>")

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
            self._assert_ready()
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
            self._assert_ready()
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
                raise RuntimeError("El servidor no se detuvo a tiempo.")
            self._add_action_log("info", "Servidor detenido.")
            self.refresh_state()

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
                old_active_needs_restore = False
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
                old_active_needs_restore = False
                self._add_action_log("ok", f"Mundo «{target_name}» creado.")

            # Paso 3: restaurar la política de reinicio y arrancar el contenedor.
            step = 3
            self._set_world_step(3)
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
            self.refresh_state()
        except Exception as exc:
            message = str(exc) or "Error inesperado durante la operación de mundos."
            if old_active_needs_restore and old_active_id:
                try:
                    self._activate_stored_world(old_active_id, level)
                    if meta_updated:
                        self._write_worlds_meta_required(
                            {"version": 1, "activeId": old_active_id, "items": old_items}
                        )
                except Exception:
                    pass
                with self._state_lock:
                    self._worlds_active_id = old_active_id
                    self._worlds_items = copy.deepcopy(old_items)
            if policy_changed:
                try:
                    self._restore_policy_and_start(old_policy)
                except Exception:
                    pass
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

    def start_profile_update(self, raw_motd, icon_base64=None, remove_icon=False) -> None:
        with self._action_lock:
            self._assert_ready()
            motd = clean_motd(raw_motd)
            remove = bool(remove_icon)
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
                args=(motd, icon_bytes, icon_mode),
                name="mc-profile",
                daemon=True,
            ).start()

    def _profile_worker(self, motd: str, icon_bytes, icon_mode: str) -> None:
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
            try:
                self.refresh_state(force_files=True)
            except Exception:
                pass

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
    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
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

    def _read_json_body(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            length = 0
        if length > 65536:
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

    # -------------------------------------------------------------------- GET
    def do_GET(self):
        path = _normalize_request_path(self.path)
        if path == "/api/health":
            self._send_json(
                200,
                {"ok": True, "app": "bloque-central", "version": APP_VERSION, "demo": False},
            )
            return
        if path == "/api/state":
            try:
                state = self.bridge.get_state()
                self._send_json(200, {"ok": True, "state": state, "version": APP_VERSION})
            except Exception as exc:  # pragma: no cover - defensivo
                self._send_json(500, {"ok": False, "error": f"Error interno: {exc}"})
            return
        if path == "/api/server-icon":
            self._send_server_icon()
            return

        if path in ("", "/"):
            self._send_static("index.html")
            return
        self._send_static(path.lstrip("/"))

    def do_HEAD(self):
        path = _normalize_request_path(self.path)
        if path == "/api/health":
            self._send_json(200, {"ok": True, "app": "bloque-central", "version": APP_VERSION})
            return
        if path == "/api/server-icon":
            self._send_server_icon()
            return
        if path in ("", "/"):
            self._send_static("index.html")
            return
        self._send_static(path.lstrip("/"))

    # ------------------------------------------------------------------- POST
    def do_POST(self):
        path = _normalize_request_path(self.path)

        if path == "/api/restart":
            try:
                self._read_json_body()
                self.bridge.start_restart()
                self._send_json(200, {"ok": True, "state": self.bridge.get_state()})
            except ActionError as exc:
                self._send_json(exc.status, {"ok": False, "error": str(exc)})
            except Exception as exc:  # pragma: no cover - defensivo
                self._send_json(500, {"ok": False, "error": f"Error interno: {exc}"})
            return

        if path == "/api/playit/restart":
            try:
                self._read_json_body()
                self.bridge.restart_playit_agent()
                self._send_json(200, {"ok": True, "state": self.bridge.get_state()})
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
                )
                self._send_json(200, {"ok": True, "state": self.bridge.get_state()})
            except ActionError as exc:
                self._send_json(exc.status, {"ok": False, "error": str(exc)})
            except Exception as exc:  # pragma: no cover - defensivo
                self._send_json(500, {"ok": False, "error": f"Error interno: {exc}"})
            return

        if path == "/api/worlds/create":
            try:
                payload = self._read_json_body()
                self.bridge.start_world_create(payload.get("name"))
                self._send_json(200, {"ok": True, "state": self.bridge.get_state()})
            except ActionError as exc:
                self._send_json(exc.status, {"ok": False, "error": str(exc)})
            except Exception as exc:  # pragma: no cover - defensivo
                self._send_json(500, {"ok": False, "error": f"Error interno: {exc}"})
            return

        if path == "/api/worlds/switch":
            try:
                payload = self._read_json_body()
                self.bridge.start_world_switch(payload.get("id"))
                self._send_json(200, {"ok": True, "state": self.bridge.get_state()})
            except ActionError as exc:
                self._send_json(exc.status, {"ok": False, "error": str(exc)})
            except Exception as exc:  # pragma: no cover - defensivo
                self._send_json(500, {"ok": False, "error": f"Error interno: {exc}"})
            return

        if path == "/api/worlds/delete":
            try:
                payload = self._read_json_body()
                self.bridge.start_world_delete(payload.get("id"), payload.get("confirmName"))
                self._send_json(200, {"ok": True, "state": self.bridge.get_state()})
            except ActionError as exc:
                self._send_json(exc.status, {"ok": False, "error": str(exc)})
            except Exception as exc:  # pragma: no cover - defensivo
                self._send_json(500, {"ok": False, "error": f"Error interno: {exc}"})
            return

        if path == "/api/action":
            try:
                payload = self._read_json_body()
                action_type = str(payload.get("type") or "").strip().lower()
                result = self._dispatch_action(action_type, payload)
                self._send_json(
                    200,
                    {"ok": True, "state": self.bridge.get_state(), "result": result},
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
            return bridge.action_announce(payload.get("message"))
        if action_type == "run_command":
            return bridge.action_run_command(payload.get("command"))
        raise ActionError("Acción no reconocida.", 400)


class BridgeHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, bridge: MinecraftBridge, static_dir: str):
        self.bridge = bridge
        self.static_dir = static_dir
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

    # Primera carga síncrona (sin consultar versión aún) para servir estado real cuanto antes.
    try:
        bridge.refresh_state(force_files=True)
    except Exception as exc:
        print(f"[bloque-central] Carga inicial con errores: {exc}", flush=True)
    bridge.start_background()

    httpd = BridgeHTTPServer(("0.0.0.0", port), bridge, static_dir)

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
