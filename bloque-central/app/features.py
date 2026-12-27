"""Funciones extra de Bloque Central: tiempo jugado, backups, programador,
estadísticas, sanciones, plugins/mods, perfiles, mapa, herramientas, archivos,
integraciones con Home Assistant y auditoría.

Se mantiene aparte de server.py para no seguir engordando el puente principal.
Todas las escrituras en la carpeta de datos del servidor pasan por
bridge._fix_data_ownership() para no repetir el problema de permisos
(root del add-on vs uid 1000 de mc-server).
"""
from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import shutil
import socket
import ssl
import struct
import threading
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections import deque
from datetime import datetime, timezone

BC_SUBDIR = "bloque-central"
PLAYTIME_FILE = "playtime.json"
BACKUPS_DIR = "backups"
BACKUP_INDEX = "backups.json"
SCHEDULER_FILE = "scheduler.json"
STATS_HISTORY_FILE = "stats_history.json"
INTEGRATIONS_FILE = "integrations.json"
AUDIT_FILE = "audit.log"
PUBLIC_ANNOUNCEMENTS_FILE = "public-announcements.json"
PUBLIC_ANNOUNCEMENTS_MAX = 30
PUBLIC_ANNOUNCEMENT_TITLE_MAX = 80
PUBLIC_ANNOUNCEMENT_BODY_MAX = 800
PUBLIC_ANNOUNCEMENT_TYPE_DEFAULT = "announcement"
PUBLIC_ANNOUNCEMENT_TYPE_LABELS = {
    "announcement": "Anuncio",
    "info": "Información",
    "warning": "Advertencia",
    "critical": "Error grave",
    "maintenance": "Mantenimiento programado",
}
PUBLIC_MEDIA_SUBDIR = "public-media"
PUBLIC_ANNOUNCEMENT_IMAGE_MAX_BYTES = 4 * 1024 * 1024
PUBLIC_ANNOUNCEMENT_IMAGE_MAX_BODY_BYTES = 12 * 1024 * 1024
PUBLIC_IMAGE_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}
PUBLIC_MEDIA_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,100}$")
PROFILES_DIR = "profiles"
PROFILES_INDEX = "profiles.json"
CONFIG_BACKUPS_DIR = "config-backups"
ADDON_BACKUPS_DIR = "addon-backups"

ALLOWED_CONFIG_FILES = (
    "server.properties",
    "bukkit.yml",
    "spigot.yml",
    "whitelist.json",
    "ops.json",
    "banned-players.json",
    "banned-ips.json",
    "usercache.json",
    "eula.txt",
)

MAX_STATS_SAMPLES = 2880
MAX_PLAYTIME_EVENTS = 300
MAX_AUDIT_MEMORY = 250
BACKUP_RETENTION_DEFAULT = 7


def utc_now_iso() -> str:
    dt = datetime.now(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def iso_from_epoch(value) -> str | None:
    try:
        ts = float(value)
    except (TypeError, ValueError):
        return None
    if ts <= 0:
        return None
    dt = datetime.fromtimestamp(ts, tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def epoch_from_iso(value) -> float:
    text = str(value or "").strip()
    if not text:
        return 0.0
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        return datetime.fromisoformat(text).timestamp()
    except Exception:
        return 0.0


def _read_json(path: str, default):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data
    except Exception:
        return copy.deepcopy(default)


def _atomic_write_json(path: str, data) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".bc.tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _slug(value: str, fallback: str = "item") -> str:
    text = str(value or "").strip().lower()
    text = re.sub(r"[^a-z0-9._-]+", "-", text).strip("-._")
    return (text or fallback)[:48]


def _safe_relative_parts(name: str) -> list[str] | None:
    """Valida un nombre relativo dentro de un ZIP (sin rutas absolutas ni ..)."""
    raw = str(name or "").replace("\\", "/")
    if not raw or raw.startswith("/") or "\x00" in raw:
        return None
    parts = [p for p in raw.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return None
    return parts


def _extract_zip_safely(zip_path: str, dest_dir: str) -> None:
    os.makedirs(dest_dir, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            parts = _safe_relative_parts(info.filename)
            if not parts:
                continue
            target = os.path.join(dest_dir, *parts)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with archive.open(info, "r") as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst, 256 * 1024)


MC_CHAT_COLORS = {
    "black", "dark_blue", "dark_green", "dark_aqua", "dark_red", "dark_purple", "gold",
    "gray", "dark_gray", "blue", "green", "aqua", "red", "light_purple", "yellow", "white",
}
BOSSBAR_COLOR_NAMES = {"yellow", "green", "blue", "red", "purple", "pink", "white"}


def normalize_bossbar_color_option(value, default: str = "yellow") -> str:
    text = str(value if value is not None else "").strip().lower()
    if not text:
        return default
    if text not in BOSSBAR_COLOR_NAMES:
        raise _action_error(
            "Color de barra inválido. Usa yellow, green, blue, red, purple, pink o white.",
            400,
        )
    return text


def normalize_chat_color(value, default: str = "white") -> str:
    text = str(value if value is not None else "").strip().lower()
    if not text:
        return default
    if text in MC_CHAT_COLORS:
        return text
    if re.match(r"^#[0-9a-f]{6}$", text):
        return text
    raise _action_error(
        "Color inválido. Usa un color de Minecraft (gold, yellow, aqua, green, red, white, gray, blue…) o #RRGGBB.",
        400,
    )


def build_tellraw_command(
    prefix,
    message,
    prefix_color: str = "gold",
    text_color: str = "white",
    target: str = "@a",
    bold_prefix: bool = True,
) -> str:
    """Construye un comando tellraw sin el prefijo [Rcon] que añade /say vía RCON."""
    clean_prefix = re.sub(r"[\r\n]+", " ", str(prefix if prefix is not None else "")).strip()
    clean_message = re.sub(r"[\r\n]+", " ", str(message if message is not None else "")).strip()
    parts = []
    if clean_prefix:
        component = {"text": clean_prefix + " ", "color": normalize_chat_color(prefix_color, "gold")}
        if bold_prefix:
            component["bold"] = True
        parts.append(component)
    parts.append({"text": clean_message, "color": normalize_chat_color(text_color, "white")})
    payload = json.dumps(parts, ensure_ascii=False, separators=(",", ":"))
    return f"tellraw {target} {payload}"


BUILTIN_DEPENDENCIES = {
    "minecraft", "java", "forge", "neoforge", "fabricloader", "fabric", "quilt_loader",
    "quilt", "paper", "spigot", "bukkit", "purpur", "server", "bootstrap", "fml",
}


def _yaml_scalar(lines: list[str], key: str) -> str:
    pattern = re.compile(rf"^{re.escape(key)}\s*:\s*(.+?)\s*$")
    for line in lines:
        match = pattern.match(line)
        if match:
            value = match.group(1).strip().strip("\"'")
            if value and not value.startswith("${"):
                return value
    return ""


def _yaml_list(lines: list[str], key: str) -> list[str]:
    result: list[str] = []
    key_re = re.compile(rf"^{re.escape(key)}\s*:\s*(.*)$")
    for index, line in enumerate(lines):
        match = key_re.match(line)
        if not match:
            continue
        inline = match.group(1).strip()
        if inline:
            inline = inline.strip("[]")
            for part in re.split(r"[,\s]+", inline):
                part = part.strip().strip("\"'")
                if part:
                    result.append(part)
            break
        for follow in lines[index + 1:]:
            if not follow.strip() or follow.lstrip().startswith("#"):
                continue
            if not follow.startswith((" ", "\t")):
                break
            item = follow.strip()
            if item.startswith("-"):
                value = item[1:].strip().strip("\"'")
                if value:
                    result.append(value)
        break
    return result


def inspect_addon_file(path: str) -> dict:
    """Lee metadatos básicos de un plugin (plugin.yml/paper-plugin.yml) o mod (mods.toml/fabric.mod.json)."""
    info = {"id": "", "name": "", "version": "", "depends": [], "optionalDepends": [], "provides": [], "loader": ""}
    stem = os.path.basename(path)
    for suffix in (".jar.disabled", ".jar"):
        if stem.lower().endswith(suffix):
            stem = stem[:-len(suffix)]
            break
    info["id"] = stem
    info["name"] = stem
    try:
        with zipfile.ZipFile(path, "r") as archive:
            names = set(archive.namelist())
            plugin_file = "paper-plugin.yml" if "paper-plugin.yml" in names else ("plugin.yml" if "plugin.yml" in names else None)
            if plugin_file:
                text = archive.read(plugin_file).decode("utf-8", "replace")
                lines = text.splitlines()
                info["loader"] = "paper-plugin" if plugin_file == "paper-plugin.yml" else "bukkit-plugin"
                name = _yaml_scalar(lines, "name")
                version = _yaml_scalar(lines, "version")
                if name:
                    info["name"] = name
                    info["id"] = name
                info["version"] = version
                if plugin_file == "plugin.yml":
                    info["depends"] = _yaml_list(lines, "depend")
                    info["optionalDepends"] = _yaml_list(lines, "softdepend")
                    info["provides"] = _yaml_list(lines, "provides")
                else:
                    # paper-plugin.yml: dependencies.<scope>.<Nombre>: { required: true|false }
                    deps_required: list[str] = []
                    deps_optional: list[str] = []
                    in_deps = False
                    scope_indent = None
                    current_scope = ""
                    current_dep = None
                    for line in lines:
                        if not line.strip() or line.lstrip().startswith("#"):
                            continue
                        indent = len(line) - len(line.lstrip(" "))
                        stripped = line.strip()
                        if indent == 0:
                            in_deps = stripped.startswith("dependencies:")
                            current_scope = ""
                            current_dep = None
                            continue
                        if not in_deps:
                            continue
                        if stripped.endswith(":") and not stripped.startswith("-"):
                            key = stripped[:-1].strip()
                            if current_scope == "":
                                current_scope = key
                                scope_indent = indent
                            elif current_dep is None:
                                current_dep = key
                            continue
                        if current_dep and stripped.startswith("required:"):
                            value = stripped.split(":", 1)[1].strip().lower()
                            target = deps_required if value != "false" else deps_optional
                            if current_dep not in target:
                                target.append(current_dep)
                            if current_dep in deps_required and target is deps_optional:
                                deps_required.remove(current_dep)
                            current_dep = None
                    if not deps_required and not deps_optional:
                        # Bloque dependencies sin required explícito: tratarlos como requeridos.
                        deps_required = [
                            ln.strip()[:-1].strip()
                            for ln in lines
                            if ln.strip().endswith(":") and ln.startswith("    ") and not ln.startswith("      ")
                            and ln.strip()[:-1] not in ("server", "bootstrap", "paper", "required", "join-classpath", "load")
                        ]
                    info["depends"] = deps_required
                    info["optionalDepends"] = deps_optional
                return info
            toml_name = "META-INF/neoforge.mods.toml" if "META-INF/neoforge.mods.toml" in names else (
                "META-INF/mods.toml" if "META-INF/mods.toml" in names else None
            )
            if toml_name:
                text = archive.read(toml_name).decode("utf-8", "replace")
                try:
                    data = tomllib.loads(text)
                except Exception:
                    data = {}
                mods = data.get("mods") if isinstance(data.get("mods"), list) else []
                if mods and isinstance(mods[0], dict):
                    first = mods[0]
                    info["loader"] = "neoforge" if "neoforge" in toml_name else "forge"
                    info["id"] = str(first.get("modId") or info["id"])
                    info["name"] = str(first.get("displayName") or info["id"])
                    version = str(first.get("version") or "")
                    if version and not version.startswith("${"):
                        info["version"] = version
                required: list[str] = []
                optional: list[str] = []
                deps = data.get("dependencies") if isinstance(data.get("dependencies"), dict) else {}
                for _modid, entries in deps.items():
                    for dep in entries if isinstance(entries, list) else []:
                        if not isinstance(dep, dict):
                            continue
                        dep_id = str(dep.get("modId") or "").strip()
                        if not dep_id or dep_id.lower() in BUILTIN_DEPENDENCIES:
                            continue
                        mandatory = dep.get("mandatory", True)
                        if mandatory is False or str(mandatory).lower() == "false":
                            if dep_id not in optional:
                                optional.append(dep_id)
                        elif dep_id not in required:
                            required.append(dep_id)
                info["depends"] = required
                info["optionalDepends"] = optional
                return info
            if "fabric.mod.json" in names:
                try:
                    data = json.loads(archive.read("fabric.mod.json").decode("utf-8", "replace"))
                except Exception:
                    data = {}
                if isinstance(data, dict):
                    info["loader"] = "fabric"
                    info["id"] = str(data.get("id") or info["id"])
                    info["name"] = str(data.get("name") or info["id"])
                    info["version"] = str(data.get("version") or "")
                    depends = data.get("depends") if isinstance(data.get("depends"), dict) else {}
                    required = [str(k) for k in depends.keys() if str(k).lower() not in BUILTIN_DEPENDENCIES]
                    optional: list[str] = []
                    for key in ("recommends", "suggests"):
                        block = data.get(key)
                        if isinstance(block, dict):
                            for dep_id in block.keys():
                                if str(dep_id).lower() not in BUILTIN_DEPENDENCIES and str(dep_id) not in required and str(dep_id) not in optional:
                                    optional.append(str(dep_id))
                    info["depends"] = required
                    info["optionalDepends"] = optional
                return info
    except Exception:
        pass
    return info


class _DiscordWS:
    """Cliente WebSocket mínimo (RFC 6455) para el gateway de Discord (sin dependencias)."""

    def __init__(self, host: str = "gateway.discord.gg", path: str = "/?v=10&encoding=json", timeout: float = 10.0):
        self.host = host
        self.path = path
        self.timeout = timeout
        self.sock = None
        self.buf = bytearray()

    def connect(self) -> None:
        raw = socket.create_connection((self.host, 443), timeout=self.timeout)
        ctx = ssl.create_default_context()
        self.sock = ctx.wrap_socket(raw, server_hostname=self.host)
        self.sock.settimeout(self.timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        request = (
            f"GET {self.path} HTTP/1.1\r\n"
            f"Host: {self.host}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        ).encode("ascii")
        self.sock.sendall(request)
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("Conexión cerrada durante el handshake WebSocket.")
            data += chunk
            if len(data) > 65536:
                raise ConnectionError("Respuesta de handshake WebSocket demasiado grande.")
        header, rest = data.split(b"\r\n\r\n", 1)
        status_line = header.split(b"\r\n", 1)[0]
        if b" 101 " not in status_line + b" ":
            raise ConnectionError(f"Handshake WebSocket rechazado: {status_line[:120]!r}")
        self.buf.extend(rest)

    def close(self) -> None:
        try:
            if self.sock is not None:
                self.sock.close()
        except Exception:
            pass
        self.sock = None

    def _read_exact(self, count: int) -> bytes:
        while len(self.buf) < count:
            chunk = self.sock.recv(max(4096, count - len(self.buf)))
            if not chunk:
                raise ConnectionError("Conexión WebSocket cerrada.")
            self.buf.extend(chunk)
        out = bytes(self.buf[:count])
        del self.buf[:count]
        return out

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        header = bytearray([0x80 | (opcode & 0x0F)])
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack(">H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack(">Q", length))
        mask = os.urandom(4)
        header.extend(mask)
        masked = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def send_json(self, obj) -> None:
        self._send_frame(0x1, json.dumps(obj, separators=(",", ":")).encode("utf-8"))

    def recv_json(self, timeout: float | None = None):
        self.sock.settimeout(self.timeout if timeout is None else max(0.05, timeout))
        chunks: list[bytes] = []
        while True:
            first, second = self._read_exact(2)
            fin = bool(first & 0x80)
            opcode = first & 0x0F
            masked = bool(second & 0x80)
            length = second & 0x7F
            if length == 126:
                length = struct.unpack(">H", self._read_exact(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._read_exact(8))[0]
            mask = self._read_exact(4) if masked else None
            data = self._read_exact(length) if length else b""
            if mask:
                data = bytes(byte ^ mask[index % 4] for index, byte in enumerate(data))
            if opcode == 0x9:
                self._send_frame(0xA, data)
                continue
            if opcode == 0x8:
                raise ConnectionError("Discord cerró la conexión WebSocket.")
            if opcode == 0xA:
                continue
            if opcode in (0x1, 0x0):
                chunks.append(data)
                if fin:
                    break
                continue
        return json.loads(b"".join(chunks).decode("utf-8", "replace"))


class ExtrasManager:
    def __init__(self, bridge):
        self.bridge = bridge
        self.data_dir = str(bridge.data_dir)
        self._lock = threading.RLock()
        self._action_lock = threading.Lock()
        self._playtime = self._load_playtime()
        self._scheduler = self._load_scheduler()
        self._stats_history = self._load_stats_history()
        self._backup_index = _read_json(self._path(BACKUP_INDEX), {})
        if not isinstance(self._backup_index, dict):
            self._backup_index = {}
        self._settings = self._load_integrations()
        self._ensure_integrations_saved()
        self._public_announcements = self._load_public_announcements()
        self._alerts: dict[str, dict] = {}
        self._audit = deque(maxlen=MAX_AUDIT_MEMORY)
        self._load_audit_tail()
        self._backup_op = None
        self._restore_op = None
        self._profile_op = None
        self._server_update_op = None
        self._addons = {"plugins": [], "mods": [], "updates": {}, "checkedAt": None, "error": None, "engine": None, "health": {"errors": [], "missingDependencies": [], "checkedAt": None}}
        self._addon_meta_cache: dict[tuple, dict] = {}
        self._server_update = {"available": False, "checkedAt": None, "error": None, "currentVersion": None, "latestVersion": None, "latestBuild": None, "engine": None}
        self._profiles: list[dict] = []
        self._moderation = {"banned": [], "updatedAt": None}
        self._vanilla_stats: dict[str, dict] = {}
        self._map = {"mapUrl": self._settings.get("mapUrl") or "", "players": [], "updatedAt": None}
        self._tools = {"chunky": False, "spark": False, "bluemap": False, "dynmap": False, "lastOutput": None}
        self._summary = {}
        self._last_stats_sample = 0.0
        self._last_addons_scan = 0.0
        self._last_vanilla_scan = 0.0
        self._last_ha_push = 0.0
        self._last_playtime_save = 0.0
        self._last_telegram_poll = 0.0
        self._telegram_offset = 0
        self._discord_thread = None
        self._discord_signature = None
        self._discord_gateway_state = {"connected": False, "connecting": False, "lastError": None, "channelId": "", "user": None, "lastEventAt": None}
        self._idle_since = None
        self._secondary_idle_since: dict[str, float] = {}
        self._tps_low_streak = 0
        self._offline_streak = 0
        self._error_notified: dict[str, float] = {}
        self._notified_errors: dict[str, float] = {}
        self._last_online_names: list[str] = []
        self._last_summary_ts = 0.0
        self._last_log_entries_initialized = False
        try:
            self.refresh_addons(scan=False)
        except Exception:
            pass
        try:
            self.refresh_moderation()
        except Exception:
            pass
        try:
            self.refresh_profiles()
        except Exception:
            pass
        try:
            self.refresh_vanilla_stats()
        except Exception:
            pass
        self._refresh_summary()

    # ------------------------------------------------------------------ utils
    def _path(self, *parts) -> str:
        return os.path.join(self.data_dir, BC_SUBDIR, *parts)

    def _bc_root(self) -> str:
        return os.path.join(self.data_dir, BC_SUBDIR)

    def audit(self, user, action: str, detail: str = "") -> None:
        entry = {
            "ts": utc_now_iso(),
            "user": str(user or "sistema")[:64],
            "action": str(action or "")[:120],
            "detail": str(detail or "")[:500],
        }
        with self._lock:
            self._audit.append(entry)
        try:
            path = self._path(AUDIT_FILE)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
            # Evitar que audit.log crezca sin límite: conservar las últimas 2000 líneas.
            if os.path.getsize(path) > 2 * 1024 * 1024:
                with open(path, "r", encoding="utf-8", errors="replace") as handle:
                    tail = handle.readlines()[-2000:]
                with open(path, "w", encoding="utf-8") as handle:
                    handle.writelines(tail)
        except OSError:
            pass

    def _load_audit_tail(self) -> None:
        try:
            path = self._path(AUDIT_FILE)
            with open(path, "r", encoding="utf-8", errors="replace") as handle:
                lines = handle.readlines()[-MAX_AUDIT_MEMORY:]
            for line in lines:
                try:
                    entry = json.loads(line)
                    if isinstance(entry, dict):
                        self._audit.append(entry)
                except Exception:
                    continue
        except OSError:
            pass

    # --------------------------------------------------------------- playtime
    def _load_playtime(self) -> dict:
        data = _read_json(self._path(PLAYTIME_FILE), {})
        if not isinstance(data, dict):
            data = {}
        players = data.get("players") if isinstance(data.get("players"), dict) else {}
        open_sessions = data.get("open") if isinstance(data.get("open"), dict) else {}
        events = data.get("events") if isinstance(data.get("events"), list) else []
        return {
            "version": 1,
            "players": players,
            "open": open_sessions,
            "events": events[-MAX_PLAYTIME_EVENTS:],
            "updatedAt": data.get("updatedAt"),
        }

    def _save_playtime(self) -> None:
        with self._lock:
            self._playtime["updatedAt"] = utc_now_iso()
            data = copy.deepcopy(self._playtime)
        try:
            _atomic_write_json(self._path(PLAYTIME_FILE), data)
        except OSError:
            pass
        self._last_playtime_save = time.time()

    def _add_duration_to_days(self, player: dict, start: float, end: float) -> None:
        if end <= start:
            return
        days = player.setdefault("days", {})
        cursor = start
        guard = 0
        while cursor < end and guard < 400:
            guard += 1
            day_dt = datetime.fromtimestamp(cursor, tz=timezone.utc)
            day_key = day_dt.strftime("%Y-%m-%d")
            next_day = (day_dt.replace(hour=0, minute=0, second=0, microsecond=0).timestamp() + 86400)
            chunk_end = min(end, next_day)
            days[day_key] = round(float(days.get(day_key) or 0.0) + (chunk_end - cursor), 3)
            cursor = chunk_end
        # Conservar solo los últimos 90 días.
        if len(days) > 120:
            for key in sorted(days.keys())[:-120]:
                days.pop(key, None)

    def observe_online(self, names, now=None) -> None:
        now = time.time() if now is None else float(now)
        clean = []
        seen = set()
        for raw in names or []:
            name = str(raw or "").strip()
            if not name:
                continue
            key = name.lower()
            if key in seen:
                continue
            seen.add(key)
            clean.append((key, name))
        changed = False
        with self._lock:
            players = self._playtime["players"]
            open_sessions = self._playtime["open"]
            events = self._playtime["events"]
            for key, name in clean:
                session = open_sessions.get(key)
                if session is None:
                    open_sessions[key] = {"name": name, "start": now, "last_seen": now}
                    events.append({"ts": iso_from_epoch(now), "name": name, "type": "join"})
                    changed = True
                else:
                    session["name"] = name
                    session["last_seen"] = now
                player = players.get(key)
                if player is None:
                    player = {
                        "name": name,
                        "totalSeconds": 0.0,
                        "sessions": 0,
                        "firstJoined": iso_from_epoch(now),
                        "lastJoined": iso_from_epoch(now),
                        "lastSeen": iso_from_epoch(now),
                        "days": {},
                    }
                    players[key] = player
                else:
                    player["name"] = name
                    if not player.get("firstJoined"):
                        player["firstJoined"] = iso_from_epoch(now)
                player["lastSeen"] = iso_from_epoch(now)
            online_keys = {key for key, _ in clean}
            for key in list(open_sessions.keys()):
                if key in online_keys:
                    continue
                session = open_sessions.pop(key)
                start = float(session.get("start") or now)
                last_seen = float(session.get("last_seen") or start)
                duration = max(0.0, last_seen - start)
                player = players.get(key)
                if player is None:
                    player = {
                        "name": session.get("name") or key,
                        "totalSeconds": 0.0,
                        "sessions": 0,
                        "firstJoined": iso_from_epoch(start),
                        "lastJoined": iso_from_epoch(start),
                        "lastSeen": iso_from_epoch(last_seen),
                        "days": {},
                    }
                    players[key] = player
                player["totalSeconds"] = round(float(player.get("totalSeconds") or 0.0) + duration, 3)
                player["sessions"] = int(player.get("sessions") or 0) + 1
                player["lastSeen"] = iso_from_epoch(last_seen)
                player["lastSessionSeconds"] = round(duration, 2)
                self._add_duration_to_days(player, start, last_seen)
                events.append({"ts": iso_from_epoch(last_seen), "name": player.get("name") or key, "type": "leave", "seconds": round(duration, 1)})
                changed = True
            if len(events) > MAX_PLAYTIME_EVENTS:
                del events[:-MAX_PLAYTIME_EVENTS]
        if changed or (now - self._last_playtime_save >= 30.0):
            self._save_playtime()
        if changed:
            self._last_summary_ts = 0.0
        # Rastrear inactividad para el apagado automático.
        if clean:
            self._idle_since = None
        elif self._idle_since is None:
            self._idle_since = now
        self._last_online_names = [name for _, name in clean]

    def refresh_vanilla_stats(self, now=None) -> None:
        now = time.time() if now is None else float(now)
        if now - self._last_vanilla_scan < 55.0:
            return
        self._last_vanilla_scan = now
        level = "world"
        try:
            level = self.bridge._safe_level_name()
        except Exception:
            level = "world"
        uuid_to_name = {}
        try:
            with open(os.path.join(self.data_dir, "usercache.json"), "r", encoding="utf-8") as handle:
                data = json.load(handle)
            if isinstance(data, list):
                for item in data:
                    if isinstance(item, dict) and item.get("uuid") and item.get("name"):
                        uuid_to_name[str(item["uuid"]).lower()] = str(item["name"])
        except Exception:
            pass
        stats_dir = os.path.join(self.data_dir, level, "stats")
        result: dict[str, dict] = {}
        try:
            names = os.listdir(stats_dir)
        except OSError:
            names = []
        for filename in names:
            if not filename.lower().endswith(".json"):
                continue
            uuid = filename[:-5].lower()
            name = uuid_to_name.get(uuid)
            if not name:
                continue
            try:
                with open(os.path.join(stats_dir, filename), "r", encoding="utf-8") as handle:
                    data = json.load(handle)
            except Exception:
                continue
            custom = ((data.get("stats") or {}).get("minecraft:custom") or {}) if isinstance(data, dict) else {}
            mined = ((data.get("stats") or {}).get("minecraft:mined") or {}) if isinstance(data, dict) else {}
            try:
                play_ticks = float(custom.get("play_time") or custom.get("play_one_minute") or 0)
            except (TypeError, ValueError):
                play_ticks = 0.0
            result[name.lower()] = {
                "name": name,
                "playSeconds": round(play_ticks / 20.0, 1),
                "deaths": int(custom.get("deaths") or 0),
                "mobKills": int(custom.get("mob_kills") or 0),
                "playerKills": int(custom.get("player_kills") or 0),
                "walkKm": round(float(custom.get("walk_one_cm") or 0) / 100000.0, 2),
                "mined": int(sum(v for v in mined.values() if isinstance(v, (int, float)))),
                "jumps": int(custom.get("jump") or 0),
            }
        self._vanilla_stats = result

    def playtime_state(self, now=None) -> dict:
        now = time.time() if now is None else float(now)
        today = datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y-%m-%d")
        week_start = now - 7 * 86400
        with self._lock:
            players = copy.deepcopy(self._playtime["players"])
            open_sessions = copy.deepcopy(self._playtime["open"])
            events = copy.deepcopy(self._playtime["events"])[-60:]
        vanilla = self._vanilla_stats
        items = []
        all_keys = set(players.keys()) | set(open_sessions.keys()) | set(vanilla.keys())
        for key in all_keys:
            p = players.get(key) or {}
            session = open_sessions.get(key)
            tracked = float(p.get("totalSeconds") or 0.0)
            session_seconds = max(0.0, now - float(session.get("start") or now)) if session else 0.0
            vanilla_entry = vanilla.get(key)
            vanilla_seconds = float(vanilla_entry.get("playSeconds") or 0.0) if vanilla_entry else 0.0
            days = p.get("days") if isinstance(p.get("days"), dict) else {}
            today_seconds = float(days.get(today) or 0.0)
            week_seconds = sum(float(v or 0.0) for day, v in days.items() if epoch_from_iso(day + "T00:00:00Z") >= week_start - 86400)
            total = max(tracked + session_seconds, vanilla_seconds)
            name = p.get("name") or (session or {}).get("name") or (vanilla_entry or {}).get("name") or key
            items.append({
                "name": name,
                "online": session is not None,
                "totalSeconds": round(total, 1),
                "trackedSeconds": round(tracked + session_seconds, 1),
                "vanillaSeconds": round(vanilla_seconds, 1),
                "sessionSeconds": round(session_seconds, 1),
                "sessions": int(p.get("sessions") or 0),
                "todaySeconds": round(today_seconds + session_seconds, 1),
                "weekSeconds": round(week_seconds + session_seconds, 1),
                "lastSeen": iso_from_epoch(session.get("last_seen")) if session else p.get("lastSeen"),
                "lastJoined": iso_from_epoch(session.get("start")) if session else p.get("lastJoined"),
                "firstJoined": p.get("firstJoined"),
                "source": "panel" if (tracked > 0 or session) else "stats",
                "stats": copy.deepcopy(vanilla_entry) if vanilla_entry else None,
            })
        items.sort(key=lambda it: (-float(it["totalSeconds"]), str(it["name"]).lower()))
        for index, item in enumerate(items, start=1):
            item["rank"] = index
        return {
            "items": items,
            "events": events,
            "trackedPlayers": len(items),
            "onlinePlayers": sum(1 for it in items if it["online"]),
            "totalSeconds": round(sum(float(it["totalSeconds"]) for it in items), 1),
            "updatedAt": self._playtime.get("updatedAt"),
        }

    def reset_playtime(self, payload=None) -> dict:
        if not payload or not payload.get("confirm"):
            raise _action_error("Confirma que quieres reiniciar los contadores de tiempo jugado.", 400)
        with self._lock:
            now = time.time()
            for key, session in (self._playtime.get("open") or {}).items():
                session["start"] = now
                session["last_seen"] = now
            self._playtime["players"] = {}
            self._playtime["events"] = []
        self._save_playtime()
        self.audit(payload.get("_user") or "panel", "playtime.reset", "Contadores de tiempo jugado reiniciados")
        return {"ok": True}

    # ---------------------------------------------------------------- backups
    def _backup_sources(self) -> list[str]:
        sources = []
        try:
            level = self.bridge._safe_level_name()
        except Exception:
            level = "world"
        for folder in (level, f"{level}_nether", f"{level}_the_end"):
            if os.path.exists(os.path.join(self.data_dir, folder)):
                sources.append(folder)
        for name in (
            "server.properties", "bukkit.yml", "spigot.yml", "ops.json", "whitelist.json",
            "banned-players.json", "banned-ips.json", "usercache.json", "eula.txt", "server-icon.png",
        ):
            if os.path.isfile(os.path.join(self.data_dir, name)):
                sources.append(name)
        for folder in ("mods", "plugins", "config"):
            if os.path.isdir(os.path.join(self.data_dir, folder)):
                sources.append(folder)
        for rel in (
            "worlds", "worlds.json", "instances.json", "global-datapacks", "global-datapacks.json",
            "resourcepack", "resourcepack.json",
        ):
            if os.path.exists(os.path.join(self.data_dir, BC_SUBDIR, rel)):
                sources.append(f"{BC_SUBDIR}/{rel}")
        # Instancias secundarias (carpeta hermana mc-instances).
        if os.path.isdir(self._secondary_instances_root()):
            sources.append("mc-instances")
        return sources

    def _secondary_instances_root(self) -> str:
        return os.path.join(os.path.dirname(os.path.normpath(self.data_dir)), "mc-instances")

    def _backup_zip_path(self, name: str) -> str:
        return self._path(BACKUPS_DIR, name)

    def _list_backup_files(self) -> list[str]:
        directory = self._path(BACKUPS_DIR)
        try:
            return sorted(n for n in os.listdir(directory) if n.startswith("backup-") and n.endswith(".zip"))
        except OSError:
            return []

    def list_backups(self) -> list[dict]:
        items = []
        directory = self._path(BACKUPS_DIR)
        for name in self._list_backup_files():
            full = os.path.join(directory, name)
            try:
                st = os.stat(full)
            except OSError:
                continue
            meta = self._backup_index.get(name) if isinstance(self._backup_index.get(name), dict) else {}
            label = meta.get("label")
            if not label:
                match = re.match(r"^backup-\d{8}-\d{6}-(.+)\.zip$", name)
                label = match.group(1) if match else "manual"
            items.append({
                "name": name,
                "label": label,
                "sizeBytes": int(st.st_size),
                "createdAt": meta.get("createdAt") or iso_from_epoch(st.st_mtime),
                "createdTs": st.st_mtime,
            })
        items.sort(key=lambda it: it["createdTs"], reverse=True)
        return items

    def backups_state(self) -> dict:
        items = self.list_backups()
        return {
            "items": items,
            "count": len(items),
            "totalBytes": sum(int(it["sizeBytes"]) for it in items),
            "retention": int(self._settings.get("backupRetention") or BACKUP_RETENTION_DEFAULT),
            "dir": f"{BC_SUBDIR}/{BACKUPS_DIR}",
            "op": copy.deepcopy(self._backup_op),
            "restoreOp": copy.deepcopy(self._restore_op),
        }

    def _auto_backup(self, label: str) -> str | None:
        """Copia de seguridad automática best-effort antes de operaciones peligrosas."""
        try:
            result = self._create_backup_sync(label, internal=True)
            return result.get("name")
        except Exception as exc:
            print(f"[bloque-central] Aviso: no se pudo crear la copia previa «{label}»: {exc}", flush=True)
            return None

    def _create_backup_sync(self, label: str, internal: bool = False) -> dict:
        started = time.time()
        stamp = datetime.fromtimestamp(started, tz=timezone.utc).strftime("%Y%m%d-%H%M%S")
        safe_label = _slug(label or "manual", "manual")
        name = f"backup-{stamp}-{safe_label}.zip"
        directory = self._path(BACKUPS_DIR)
        os.makedirs(directory, exist_ok=True)
        final_path = os.path.join(directory, name)
        tmp_path = final_path + ".tmp"
        sources = self._backup_sources()
        if not internal:
            with self._lock:
                self._backup_op = {"active": True, "step": "Guardando mundo…", "done": False, "error": None, "name": name, "label": label, "startedAt": utc_now_iso()}
        try:
            # Forzar guardado del mundo si el servidor está en línea.
            try:
                self.bridge._rcon_safe("save-all", timeout=12.0)
            except Exception:
                pass
            count = 0
            with zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_DEFLATED, compresslevel=5) as archive:
                meta = {
                    "version": 1,
                    "label": label or "manual",
                    "createdAt": iso_from_epoch(started),
                    "sources": sources,
                    "appVersion": getattr(self.bridge, "app_version", None),
                }
                archive.writestr("backup-meta.json", json.dumps(meta, ensure_ascii=False, indent=2))
                for rel in sources:
                    if rel == "mc-instances":
                        secondary_root = self._secondary_instances_root()
                        if not os.path.isdir(secondary_root):
                            continue
                        for base, dirs, files in os.walk(secondary_root, followlinks=False):
                            for filename in files:
                                file_path = os.path.join(base, filename)
                                if not os.path.isfile(file_path) or os.path.islink(file_path):
                                    continue
                                arc = "mc-instances/" + os.path.relpath(file_path, secondary_root).replace("\\", "/")
                                try:
                                    archive.write(file_path, arc)
                                except OSError:
                                    continue
                                count += 1
                                if not internal and count % 200 == 0:
                                    with self._lock:
                                        if self._backup_op:
                                            self._backup_op["step"] = f"Empaquetando archivos ({count})…"
                        continue
                    full = os.path.join(self.data_dir, rel.replace("/", os.sep))
                    if os.path.isfile(full):
                        archive.write(full, rel.replace("\\", "/"))
                        count += 1
                    elif os.path.isdir(full):
                        for base, dirs, files in os.walk(full, followlinks=False):
                            for filename in files:
                                file_path = os.path.join(base, filename)
                                if not os.path.isfile(file_path) or os.path.islink(file_path):
                                    continue
                                arc = os.path.relpath(file_path, self.data_dir).replace("\\", "/")
                                try:
                                    archive.write(file_path, arc)
                                except OSError:
                                    continue
                                count += 1
                                if not internal and count % 200 == 0:
                                    with self._lock:
                                        if self._backup_op:
                                            self._backup_op["step"] = f"Empaquetando archivos ({count})…"
            os.replace(tmp_path, final_path)
            size = os.path.getsize(final_path)
            with self._lock:
                self._backup_index[name] = {"label": label or "manual", "createdAt": iso_from_epoch(started), "sizeBytes": size, "files": count}
                try:
                    _atomic_write_json(self._path(BACKUP_INDEX), self._backup_index)
                except OSError:
                    pass
            # Retención.
            retention = max(1, min(60, int(self._settings.get("backupRetention") or BACKUP_RETENTION_DEFAULT)))
            backups = self.list_backups()
            removed = []
            for old in backups[retention:]:
                try:
                    os.remove(self._backup_zip_path(old["name"]))
                    removed.append(old["name"])
                    with self._lock:
                        self._backup_index.pop(old["name"], None)
                except OSError:
                    pass
            if removed:
                with self._lock:
                    try:
                        _atomic_write_json(self._path(BACKUP_INDEX), self._backup_index)
                    except OSError:
                        pass
            elapsed = round(time.time() - started, 1)
            if not internal:
                with self._lock:
                    self._backup_op = {"active": False, "step": "Completado", "done": True, "error": None, "name": name, "label": label, "sizeBytes": size, "files": count, "elapsedSeconds": elapsed, "finishedAt": utc_now_iso()}
                self.bridge._add_action_log("ok", f"Backup «{name}» creado ({count} archivos, {round(size / (1024 * 1024), 2)} MB).")
                self.audit("sistema", "backup.create", f"{name} ({size} bytes, {count} archivos)")
                if self._settings.get("notifyBackups", True):
                    self.notify("Backup completado", f"Se creó el backup {name} ({round(size / (1024 * 1024), 2)} MB).", kind="backup", notification_id="bloque_central_backup")
            return {"name": name, "sizeBytes": size, "files": count}
        except Exception as exc:
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except OSError:
                pass
            if not internal:
                with self._lock:
                    self._backup_op = {"active": False, "step": "Error", "done": True, "error": str(exc), "name": name, "label": label, "finishedAt": utc_now_iso()}
                self.bridge._add_action_log("error", f"No se pudo crear el backup: {exc}")
                self.bridge._set_last_error("backup", f"No se pudo crear el backup: {exc}", "Crear backup")
            raise

    def start_backup(self, label="manual", payload=None) -> dict:
        with self._lock:
            if self._backup_op and self._backup_op.get("active"):
                raise _action_error("Ya hay un backup en curso. Espera a que termine.", 409)
            if self._restore_op and self._restore_op.get("active"):
                raise _action_error("Hay una restauración en curso. Espera a que termine.", 409)
            self._backup_op = {"active": True, "step": "Iniciando backup…", "done": False, "error": None, "name": None, "label": label, "startedAt": utc_now_iso()}

        def worker():
            try:
                self._create_backup_sync(label, internal=False)
            except Exception:
                pass

        threading.Thread(target=worker, name="bc-backup", daemon=True).start()
        self.audit((payload or {}).get("_user") or "panel", "backup.start", f"label={label}")
        return {"started": True}

    def delete_backup(self, name, payload=None) -> dict:
        raw = str(name or "").strip()
        if not raw or os.path.basename(raw) != raw or not raw.startswith("backup-") or not raw.endswith(".zip"):
            raise _action_error("Nombre de backup inválido.", 400)
        path = self._backup_zip_path(raw)
        if not os.path.isfile(path):
            raise _action_error("El backup no existe.", 404)
        try:
            os.remove(path)
        except OSError as exc:
            raise _action_error(f"No se pudo borrar el backup: {exc}", 500)
        with self._lock:
            self._backup_index.pop(raw, None)
            try:
                _atomic_write_json(self._path(BACKUP_INDEX), self._backup_index)
            except OSError:
                pass
        self.audit((payload or {}).get("_user") or "panel", "backup.delete", raw)
        return {"deleted": raw}

    def restore_backup(self, name, payload=None) -> dict:
        raw = str(name or "").strip()
        if not raw or os.path.basename(raw) != raw or not raw.startswith("backup-") or not raw.endswith(".zip"):
            raise _action_error("Nombre de backup inválido.", 400)
        path = self._backup_zip_path(raw)
        if not os.path.isfile(path):
            raise _action_error("El backup no existe.", 404)
        with self._lock:
            if self._restore_op and self._restore_op.get("active"):
                raise _action_error("Ya hay una restauración en curso.", 409)
            if self._backup_op and self._backup_op.get("active"):
                raise _action_error("Hay un backup en curso. Espera a que termine.", 409)
            self._restore_op = {"active": True, "step": "Preparando restauración…", "done": False, "error": None, "name": raw, "startedAt": utc_now_iso()}

        def worker():
            self._restore_worker(raw, (payload or {}).get("_user") or "panel")

        threading.Thread(target=worker, name="bc-restore", daemon=True).start()
        return {"started": True, "name": raw}

    def _restore_worker(self, name: str, user: str) -> None:
        path = self._backup_zip_path(name)
        staging = self._path("restore-staging-" + secrets.token_hex(4))
        bridge = self.bridge
        old_policy = "unless-stopped"
        policy_changed = False
        stopped = False
        running_secondaries: list[str] = []
        secondaries_restarted = False

        def set_step(step):
            with self._lock:
                if self._restore_op:
                    self._restore_op["step"] = step

        def stop_running_secondaries():
            nonlocal running_secondaries
            with bridge._state_lock:
                defs = copy.deepcopy(bridge._instances_items)
                runtime = copy.deepcopy(bridge._instances_runtime)
            running_secondaries = []
            for defn in defs:
                iid = defn.get("id")
                if iid and runtime.get(iid, {}).get("running"):
                    running_secondaries.append(iid)
                    try:
                        bridge._stop_secondary_container(defn)
                    except Exception:
                        pass

        def restart_secondaries():
            nonlocal secondaries_restarted
            if secondaries_restarted or not running_secondaries:
                return
            secondaries_restarted = True
            try:
                bridge._refresh_instances_meta()
            except Exception:
                pass
            with bridge._state_lock:
                defs = copy.deepcopy(bridge._instances_items)
            for iid in running_secondaries:
                defn = next((d for d in defs if d.get("id") == iid), None)
                if defn is None:
                    continue
                try:
                    bridge._start_secondary_container(defn)
                except Exception:
                    pass
            try:
                bridge._refresh_instances_runtime()
            except Exception:
                pass

        try:
            set_step("Creando copia de seguridad previa…")
            self._create_backup_sync("pre-restore", internal=True)
            set_step("Deteniendo el servidor y las instancias…")
            stop_running_secondaries()
            try:
                old_policy = bridge._get_restart_policy() or "unless-stopped"
            except Exception:
                old_policy = "unless-stopped"
            bridge._update_restart_policy("no")
            policy_changed = True
            try:
                bridge._rcon_safe("save-all", timeout=10.0)
                bridge._rcon_safe("stop", timeout=8.0)
            except Exception:
                pass
            if not bridge._wait_container_running(False, timeout=25.0):
                try:
                    bridge.docker.stop(bridge.container, timeout=15)
                except Exception:
                    pass
                if not bridge._wait_container_running(False, timeout=10.0):
                    raise RuntimeError("El servidor no se detuvo a tiempo para restaurar.")
            stopped = True
            set_step("Extrayendo backup…")
            _extract_zip_safely(path, staging)
            set_step("Aplicando archivos restaurados…")
            allowed_bc = {"worlds", "worlds.json", "instances.json", "global-datapacks", "global-datapacks.json", "resourcepack", "resourcepack.json"}
            for entry in os.listdir(staging):
                if entry == "backup-meta.json":
                    continue
                src = os.path.join(staging, entry)
                if entry == BC_SUBDIR:
                    bc_stage = src
                    for child in os.listdir(bc_stage):
                        if child not in allowed_bc:
                            continue
                        target = os.path.join(self.data_dir, BC_SUBDIR, child)
                        self._replace_path(os.path.join(bc_stage, child), target)
                    continue
                if entry == "mc-instances":
                    target = self._secondary_instances_root()
                    self._replace_path(src, target)
                    continue
                target = os.path.join(self.data_dir, entry)
                self._replace_path(src, target)
            set_step("Corrigiendo permisos…")
            try:
                bridge.repair_data_ownership()
            except Exception:
                pass
            set_step("Iniciando el servidor…")
            bridge._restore_policy_and_start(old_policy)
            policy_changed = False
            ready = bridge._wait_rcon_ready(60.0)
            try:
                bridge.refresh_state(force_files=True)
            except Exception:
                pass
            if not ready:
                raise RuntimeError("El servidor no respondió por RCON tras restaurar el backup.")
            restart_secondaries()
            with self._lock:
                self._restore_op = {"active": False, "step": "Completado", "done": True, "error": None, "name": name, "finishedAt": utc_now_iso()}
            bridge._add_action_log("ok", f"Backup «{name}» restaurado correctamente.")
            self.audit(user, "backup.restore", name)
            self.notify("Backup restaurado", f"Se restauró el backup {name} y el servidor está en línea.", kind="backup", notification_id="bloque_central_backup")
        except Exception as exc:
            message = str(exc)
            if policy_changed:
                try:
                    if stopped:
                        bridge._restore_policy_and_start(old_policy)
                    else:
                        bridge._update_restart_policy(old_policy)
                except Exception:
                    pass
            if running_secondaries:
                restart_secondaries()
            with self._lock:
                self._restore_op = {"active": False, "step": "Error", "done": True, "error": message, "name": name, "finishedAt": utc_now_iso()}
            bridge._add_action_log("error", f"No se pudo restaurar el backup «{name}»: {message}")
            bridge._set_last_error("backup", f"No se pudo restaurar el backup: {message}", "Restaurar backup")
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    def _replace_path(self, src: str, dst: str) -> None:
        if os.path.isdir(dst) and not os.path.islink(dst):
            shutil.rmtree(dst)
        elif os.path.lexists(dst):
            os.remove(dst)
        os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
        shutil.move(src, dst)

    # -------------------------------------------------------------- scheduler
    def _load_scheduler(self) -> dict:
        data = _read_json(self._path(SCHEDULER_FILE), {})
        tasks = data.get("tasks") if isinstance(data, dict) and isinstance(data.get("tasks"), list) else []
        clean = []
        for task in tasks:
            if isinstance(task, dict) and task.get("id") and task.get("type"):
                clean.append(task)
        return {"version": 1, "tasks": clean}

    def _save_scheduler(self) -> None:
        with self._lock:
            data = copy.deepcopy(self._scheduler)
        try:
            _atomic_write_json(self._path(SCHEDULER_FILE), data)
        except OSError:
            pass

    def _instance_defs(self) -> list[dict]:
        with self.bridge._state_lock:
            return copy.deepcopy(self.bridge._instances_items or [])

    def _instance_exists(self, instance_id: str) -> bool:
        return any(str(d.get("id")) == str(instance_id) for d in self._instance_defs())

    def _instance_label(self, instance_id: str) -> str:
        for d in self._instance_defs():
            if str(d.get("id")) == str(instance_id):
                return str(d.get("worldName") or d.get("name") or instance_id)
        return str(instance_id or "")

    def _secondary_is_running(self, instance_id: str) -> bool:
        with self.bridge._state_lock:
            runtime = copy.deepcopy(self.bridge._instances_runtime or {})
        if instance_id in runtime:
            return bool(runtime[instance_id].get("running"))
        defn = next((d for d in self._instance_defs() if str(d.get("id")) == str(instance_id)), None)
        if defn is None:
            return False
        try:
            return bool(self.bridge._secondary_is_running(defn))
        except Exception:
            return False

    def _track_secondary_players(self, now: float) -> None:
        """Rastrea jugadores en instancias secundarias para el apagado por inactividad."""
        with self.bridge._state_lock:
            defs = copy.deepcopy(self.bridge._instances_items or [])
            runtime = copy.deepcopy(self.bridge._instances_runtime or {})
        for defn in defs:
            iid = defn.get("id")
            if not iid:
                continue
            if not runtime.get(iid, {}).get("running"):
                with self._lock:
                    self._secondary_idle_since.pop(iid, None)
                continue
            container = self.bridge._secondary_container_name(defn)
            try:
                names = self.bridge._list_players_in(container)
            except Exception:
                names = None
            if names is None:
                continue
            with self._lock:
                if names:
                    self._secondary_idle_since.pop(iid, None)
                elif iid not in self._secondary_idle_since:
                    self._secondary_idle_since[iid] = now

    def _normalize_task(self, payload: dict, existing: dict | None = None) -> dict:
        base = dict(existing or {})
        task_type = str(payload.get("type", base.get("type") or "")).strip().lower()
        allowed_types = (
            "backup", "restart", "announce", "cleanup", "idle_stop", "summary",
            "maintenance", "soft_shutdown", "secondary_start", "secondary_stop", "secondary_idle_stop",
            "primary_start", "primary_stop", "vacation_start", "whitelist_on", "whitelist_off",
        )
        if task_type not in allowed_types:
            raise _action_error("Tipo de tarea inválido.", 400)
        base["type"] = task_type
        if "enabled" in payload:
            base["enabled"] = bool(payload.get("enabled"))
        else:
            base.setdefault("enabled", True)
        if "time" in payload:
            time_text = str(payload.get("time") or "").strip()
            if time_text and not re.match(r"^([01]\d|2[0-3]):[0-5]\d$", time_text):
                raise _action_error("Hora inválida. Usa formato HH:MM (24 horas).", 400)
            base["time"] = time_text
        else:
            base.setdefault("time", "")
        if "intervalMinutes" in payload:
            try:
                interval = int(payload.get("intervalMinutes") or 0)
            except (TypeError, ValueError):
                raise _action_error("Intervalo inválido.", 400)
            if interval < 0 or interval > 10080:
                raise _action_error("El intervalo debe estar entre 0 y 10080 minutos.", 400)
            base["intervalMinutes"] = interval
        else:
            base.setdefault("intervalMinutes", 0)
        if "times" in payload:
            raw_times = payload.get("times")
            if isinstance(raw_times, str):
                raw_list = re.split(r"[,\s]+", raw_times.strip())
            elif isinstance(raw_times, (list, tuple)):
                raw_list = [str(item).strip() for item in raw_times]
            else:
                raw_list = []
            cleaned_times: list[str] = []
            for item in raw_list:
                if not item:
                    continue
                if not re.match(r"^([01]\d|2[0-3]):[0-5]\d$", item):
                    raise _action_error("Hora inválida en «Horas»: usa HH:MM separadas por comas (ej. 22:00, 02:00).", 400)
                if item not in cleaned_times:
                    cleaned_times.append(item)
            if len(cleaned_times) > 16:
                raise _action_error("Puedes programar como máximo 16 horas por tarea.", 400)
            base["times"] = cleaned_times
        else:
            base.setdefault("times", [])
        if task_type == "announce":
            message = str(payload.get("message", base.get("message") or "")).strip()
            if "message" in payload or not message:
                if not message:
                    raise _action_error("El anuncio necesita un mensaje.", 400)
                base["message"] = message[:256]
        elif "message" in payload:
            base["message"] = str(payload.get("message") or "").strip()[:256]
        if task_type in ("idle_stop", "secondary_idle_stop"):
            try:
                minutes = int(payload.get("minutes", base.get("minutes") or 30))
            except (TypeError, ValueError):
                raise _action_error("Minutos inválidos.", 400)
            if minutes < 1 or minutes > 1440:
                raise _action_error("Los minutos deben estar entre 1 y 1440.", 400)
            base["minutes"] = minutes
            base.setdefault("intervalMinutes", 0)
            base.setdefault("time", "")
        if task_type in ("maintenance", "soft_shutdown"):
            dest = str(payload.get("destinationId", base.get("destinationId") or "")).strip()
            if not dest:
                raise _action_error("Elige la instancia destino para el Apagado Suave programado.", 400)
            if not self._instance_exists(dest):
                raise _action_error("La instancia destino del Apagado Suave no existe.", 404)
            base["destinationId"] = dest
            if "delaySeconds" in payload:
                try:
                    delay = int(payload.get("delaySeconds") or 5)
                except (TypeError, ValueError):
                    raise _action_error("Retardo inválido.", 400)
                if delay < 0 or delay > 300:
                    raise _action_error("El retardo debe estar entre 0 y 300 segundos.", 400)
                base["delaySeconds"] = delay
            else:
                base.setdefault("delaySeconds", 5)
            if "bossbarText" in payload:
                base["bossbarText"] = re.sub(r"[\r\n]+", " ", str(payload.get("bossbarText") or "")).strip()[:200]
            else:
                base.setdefault("bossbarText", "")
            if "bossbarColor" in payload:
                base["bossbarColor"] = normalize_bossbar_color_option(payload.get("bossbarColor"), "yellow")
            else:
                base.setdefault("bossbarColor", "yellow")
        elif task_type in ("secondary_start", "secondary_stop", "secondary_idle_stop"):
            iid = str(payload.get("instanceId", base.get("instanceId") or "")).strip()
            if not iid:
                raise _action_error("Elige la instancia secundaria para esta tarea.", 400)
            if not self._instance_exists(iid):
                raise _action_error("La instancia secundaria no existe.", 404)
            base["instanceId"] = iid
        has_schedule = bool(base.get("time")) or bool(base.get("times")) or int(base.get("intervalMinutes") or 0) > 0
        if task_type in (
            "backup", "restart", "announce", "summary", "maintenance", "soft_shutdown", "secondary_start", "secondary_stop",
            "primary_start", "primary_stop", "vacation_start", "whitelist_on", "whitelist_off",
        ) and not has_schedule:
            raise _action_error("Indica una hora (HH:MM) o un intervalo en minutos.", 400)
        if task_type == "cleanup" and not has_schedule:
            raise _action_error("Indica una hora (HH:MM) o un intervalo en minutos para la limpieza.", 400)
        base.setdefault("lastRun", None)
        base.setdefault("lastRunSlot", None)
        return base

    def add_scheduled_task(self, payload: dict, user="panel") -> dict:
        task = self._normalize_task(payload or {})
        task["id"] = secrets.token_hex(4)
        with self._lock:
            self._scheduler["tasks"].append(task)
        self._save_scheduler()
        self.audit(user, "scheduler.add", f"{task['type']} {task['id']}")
        return {"task": copy.deepcopy(task)}

    def update_scheduled_task(self, task_id, payload: dict, user="panel") -> dict:
        tid = str(task_id or "").strip()
        with self._lock:
            task = next((t for t in self._scheduler["tasks"] if t.get("id") == tid), None)
            if task is None:
                raise _action_error("La tarea programada no existe.", 404)
            updated = self._normalize_task(payload or {}, existing=task)
            task.clear()
            task.update(updated)
        self._save_scheduler()
        self.audit(user, "scheduler.update", tid)
        return {"task": copy.deepcopy(updated)}

    def delete_scheduled_task(self, task_id, user="panel") -> dict:
        tid = str(task_id or "").strip()
        with self._lock:
            before = len(self._scheduler["tasks"])
            self._scheduler["tasks"] = [t for t in self._scheduler["tasks"] if t.get("id") != tid]
            if len(self._scheduler["tasks"]) == before:
                raise _action_error("La tarea programada no existe.", 404)
        self._save_scheduler()
        self.audit(user, "scheduler.delete", tid)
        return {"deleted": tid}

    def _run_scheduled_task(self, task: dict) -> None:
        task_type = task.get("type")
        if task_type == "backup":
            try:
                self.start_backup("programado")
            except Exception:
                pass
        elif task_type == "restart":
            try:
                if self.bridge.get_state().get("server", {}).get("state") == "online":
                    self.bridge.start_restart()
                    self.bridge._add_action_log("info", "Reinicio programado iniciado.")
            except Exception as exc:
                self.bridge._add_action_log("warn", f"No se pudo ejecutar el reinicio programado: {exc}")
        elif task_type == "announce":
            message = str(task.get("message") or "").strip()
            if message:
                self.bridge._rcon_safe(self.build_announce_command(message))
                self.bridge._add_action_log("info", f"Anuncio programado enviado: {message}")
        elif task_type == "cleanup":
            if self.bridge._rcon_safe("save-all") is not None:
                self.bridge._rcon_safe("kill @e[type=item]")
                self.bridge._rcon_safe("save-all")
                self.bridge._add_action_log("info", "Limpieza programada: objetos del suelo eliminados y mundo guardado.")
        elif task_type == "idle_stop":
            self.stop_primary_server(reason=f"sin jugadores durante {task.get('minutes')} min")
        elif task_type in ("maintenance", "soft_shutdown"):
            dest = str(task.get("destinationId") or "")
            delay = task.get("delaySeconds")
            bossbar_text = task.get("bossbarText") or None
            bossbar_color = task.get("bossbarColor") or None
            self.bridge.start_soft_shutdown(dest, bossbar_text, bossbar_color, None, None, delay)
            self.bridge._add_action_log("info", f"Apagado Suave programado iniciado hacia «{self._instance_label(dest)}».")
            self.notify(
                "Apagado Suave programado",
                f"El servidor principal entra en Apagado Suave hacia «{self._instance_label(dest)}».",
                kind="info",
                notification_id="bloque_central_soft_shutdown",
            )
        elif task_type == "secondary_start":
            iid = str(task.get("instanceId") or "")
            self.bridge.start_secondary(iid, force=False)
            self.bridge._add_action_log("info", f"Instancia «{self._instance_label(iid)}» iniciada por horario.")
        elif task_type == "secondary_stop":
            iid = str(task.get("instanceId") or "")
            self.bridge.stop_secondary(iid)
            self.bridge._add_action_log("info", f"Instancia «{self._instance_label(iid)}» detenida por horario.")
        elif task_type == "secondary_idle_stop":
            iid = str(task.get("instanceId") or "")
            self.bridge.stop_secondary(iid)
            with self._lock:
                self._secondary_idle_since.pop(iid, None)
            self.bridge._add_action_log("info", f"Instancia «{self._instance_label(iid)}» detenida por inactividad.")
        elif task_type == "primary_start":
            self.start_primary_server(user="sistema", reason="inicio programado")
            self.bridge._add_action_log("info", "Servidor principal iniciado por horario.")
        elif task_type == "primary_stop":
            self.stop_primary_server(user="sistema", reason="apagado programado")
        elif task_type == "vacation_start":
            self.enable_vacation({"message": task.get("message") or ""}, user="sistema")
        elif task_type in ("whitelist_on", "whitelist_off"):
            enabled = task_type == "whitelist_on"
            self.bridge.action_set_whitelist(enabled)
            self.bridge._add_action_log("info", f"Lista blanca {'activada' if enabled else 'desactivada'} por horario.")
        elif task_type == "summary":
            self._refresh_summary(force=True)
            s = self._summary or {}
            top = s.get("topPlayer") or {}
            text = (
                f"Jugadores registrados: {s.get('trackedPlayers', 0)} · horas totales: {s.get('totalPlaytimeHours', 0)} h "
                f"(esta semana: {s.get('weekPlaytimeHours', 0)} h) · pico de jugadores: {s.get('peakPlayers', 0)} · "
                f"backups: {s.get('backupsCount', 0)} · alertas activas: {s.get('alerts', 0)}."
            )
            if top.get("name"):
                text += f" Top: {top['name']} ({round(float(top.get('totalSeconds') or 0) / 3600.0, 1)} h)."
            self.notify("Resumen de Bloque Central", text, kind="summary", notification_id="bloque_central_summary")
            self.bridge._add_action_log("info", f"Resumen enviado: {text}")
        self.audit("sistema", "scheduler.run", f"{task_type} {task.get('id')}")

    def run_scheduled_task_now(self, task_id, user="panel") -> dict:
        tid = str(task_id or "").strip()
        with self._lock:
            task = next((t for t in self._scheduler["tasks"] if t.get("id") == tid), None)
            if task is None:
                raise _action_error("La tarea programada no existe.", 404)
            task["lastRun"] = utc_now_iso()
            task["lastRunSlot"] = "manual-" + str(int(time.time()))
            snapshot = copy.deepcopy(task)
        self._save_scheduler()
        self.audit(user, "scheduler.runNow", tid)
        self._run_scheduled_task(snapshot)
        return {"ran": tid}

    def _auto_shutdown_allowed(self) -> bool:
        with self._lock:
            return bool(self._settings.get("allowAutoShutdown", True))

    def tick_scheduler(self, now=None) -> None:
        now = time.time() if now is None else float(now)
        local = time.localtime(now)
        hhmm = time.strftime("%H:%M", local)
        date_key = time.strftime("%Y-%m-%d", local)
        allow_auto_shutdown = self._auto_shutdown_allowed()
        auto_shutdown_types = ("idle_stop", "primary_stop", "vacation_start", "secondary_stop", "secondary_idle_stop", "maintenance", "soft_shutdown")
        with self._lock:
            tasks = copy.deepcopy(self._scheduler.get("tasks") or [])
        changed = False
        for task in tasks:
            if not task.get("enabled"):
                continue
            task_type = task.get("type")
            if not allow_auto_shutdown and task_type in auto_shutdown_types:
                continue
            run = False
            slot = None
            if task_type == "idle_stop":
                minutes = int(task.get("minutes") or 30)
                with self._lock:
                    idle_since = self._idle_since
                try:
                    state = self.bridge.get_state().get("server", {}).get("state")
                except Exception:
                    state = "offline"
                if state == "online" and idle_since is not None and now - idle_since >= minutes * 60:
                    slot = f"idle-{date_key}-{int(idle_since // 60)}"
                    if task.get("lastRunSlot") != slot:
                        run = True
            elif task_type == "secondary_idle_stop":
                iid = str(task.get("instanceId") or "")
                minutes = int(task.get("minutes") or 30)
                with self._lock:
                    idle_since = self._secondary_idle_since.get(iid)
                if self._secondary_is_running(iid) and idle_since is not None and now - idle_since >= minutes * 60:
                    slot = f"idle2-{iid}-{date_key}-{int(idle_since // 60)}"
                    if task.get("lastRunSlot") != slot:
                        run = True
            else:
                task_times: list[str] = []
                if task.get("time"):
                    task_times.append(str(task["time"]))
                for t in task.get("times") or []:
                    if t and str(t) not in task_times:
                        task_times.append(str(t))
                if task_times and hhmm in task_times:
                    slot = f"{date_key} {hhmm}"
                    if task.get("lastRunSlot") != slot:
                        run = True
                elif int(task.get("intervalMinutes") or 0) > 0:
                    last = epoch_from_iso(task.get("lastRun"))
                    if now - last >= int(task["intervalMinutes"]) * 60:
                        slot = f"interval-{int(now // 60)}"
                        run = True
            if not run:
                continue
            with self._lock:
                live = next((t for t in self._scheduler["tasks"] if t.get("id") == task.get("id")), None)
                if live is None:
                    continue
                live["lastRun"] = iso_from_epoch(now)
                live["lastRunSlot"] = slot
                snapshot = copy.deepcopy(live)
            changed = True
            try:
                self._run_scheduled_task(snapshot)
            except Exception as exc:
                self.bridge._add_action_log("warn", f"Error en tarea programada {task.get('type')}: {exc}")
        if changed:
            self._save_scheduler()

    def _set_vacation_state(self, active: bool, message: str | None = None) -> dict:
        with self._lock:
            self._settings["vacationMode"] = bool(active)
            if message is not None:
                self._settings["vacationMessage"] = message
            self._settings["vacationSince"] = utc_now_iso() if active else None
            snapshot = copy.deepcopy(self._settings)
        self._save_integrations()
        return snapshot

    def enable_vacation(self, payload: dict, user="panel") -> dict:
        payload = payload or {}
        message = " ".join(str(payload.get("message") or "").split())[:200]
        with self._lock:
            if not message:
                message = str(self._settings.get("vacationMessage") or "El servidor está de vacaciones. Volvemos pronto.")
        self._set_vacation_state(True, message)
        self.audit(user, "vacation.enable", message)
        self.bridge._add_action_log("warn", f"Modo vacaciones activado: {message}")
        stopped = False
        try:
            result = self.stop_primary_server(user=user, reason="modo vacaciones")
            stopped = bool(result.get("stopped") or result.get("alreadyStopped"))
        except Exception as exc:
            self.bridge._add_action_log("warn", f"No se pudo detener el servidor al activar vacaciones: {exc}")
        self.notify("Modo vacaciones", f"Modo vacaciones activado. {message}", kind="info", notification_id="bloque_central_vacation")
        return {"vacationMode": True, "message": message, "stopped": stopped}

    def disable_vacation(self, payload: dict, user="panel") -> dict:
        payload = payload or {}
        self._set_vacation_state(False)
        self._dismiss_ha_notification("bloque_central_vacation")
        self.audit(user, "vacation.disable", "start" if payload.get("start") else "")
        self.bridge._add_action_log("info", "Modo vacaciones desactivado.")
        started = False
        if payload.get("start"):
            result = self.start_primary_server(user=user, reason="salir de modo vacaciones")
            started = bool(result.get("started") or result.get("alreadyRunning"))
        return {"vacationMode": False, "started": started}

    def start_primary_server(self, user="panel", reason="") -> dict:
        with self._lock:
            was_vacation = bool(self._settings.get("vacationMode"))
        if was_vacation:
            self._set_vacation_state(False)
            self._dismiss_ha_notification("bloque_central_vacation")
            self.bridge._add_action_log("info", "Modo vacaciones desactivado al iniciar el servidor.")
        try:
            inspect = self.bridge.docker.inspect(self.bridge.container)
            running = bool((inspect.get("State") or {}).get("Running"))
        except Exception:
            running = False
        if running:
            return {"alreadyRunning": True}
        self.bridge._update_restart_policy("unless-stopped")
        try:
            self.bridge.docker.start(self.bridge.container)
        except Exception as exc:
            raise _action_error(f"No se pudo iniciar el servidor: {exc}", 500)
        self.bridge._add_action_log("info", "Servidor principal iniciado" + (f" ({reason})." if reason else " desde el panel."))
        self.audit(user, "server.start", reason or "Inicio manual del servidor principal")
        self.bridge.refresh_state(force_files=True)
        return {"started": True}

    def stop_primary_server(self, user="sistema", reason: str = "") -> dict:
        try:
            inspect = self.bridge.docker.inspect(self.bridge.container)
            running = bool((inspect.get("State") or {}).get("Running"))
        except Exception:
            running = False
        if not running:
            return {"alreadyStopped": True}
        self.bridge._update_restart_policy("no")
        self.bridge._rcon_safe("save-all", timeout=12.0)
        self.bridge._rcon_safe("stop", timeout=8.0)
        if not self.bridge._wait_container_running(False, timeout=25.0):
            try:
                self.bridge.docker.stop(self.bridge.container, timeout=15)
            except Exception:
                pass
        self.bridge._add_action_log("info", "Servidor principal detenido" + (f" ({reason})." if reason else "."))
        self.audit(user, "server.stop", reason or "Detención del servidor principal")
        self.bridge.refresh_state(force_files=True)
        return {"stopped": True}

    # ------------------------------------------------------------------ stats
    def _load_stats_history(self) -> list[dict]:
        data = _read_json(self._path(STATS_HISTORY_FILE), [])
        return data if isinstance(data, list) else []

    def sample_stats(self, now=None, force: bool = False) -> dict | None:
        now = time.time() if now is None else float(now)
        if not force and now - self._last_stats_sample < 25.0:
            return None
        self._last_stats_sample = now
        bridge = self.bridge
        try:
            with bridge._state_lock:
                server = copy.deepcopy(bridge._server_cache)
                stats_cache = copy.deepcopy(bridge._stats_cache)
                ram_state = copy.deepcopy(bridge._ram_state)
                players = list(bridge._players)
                soft = copy.deepcopy(bridge._soft_state)
        except Exception:
            return None
        try:
            disk = shutil.disk_usage(self.data_dir)
            disk_free_gb = round(disk.free / (1024 ** 3), 2)
            disk_total_gb = round(disk.total / (1024 ** 3), 2)
        except OSError:
            disk_free_gb = None
            disk_total_gb = None
        sample = {
            "ts": iso_from_epoch(now),
            "online": server.get("state") == "online",
            "state": server.get("state"),
            "players": len(players),
            "cpu": round(float(stats_cache.get("cpu") or 0.0), 1),
            "ramUsed": round(float(stats_cache.get("ram") or 0.0), 2),
            "tps": round(float(server["tps"]), 2) if isinstance(server.get("tps"), (int, float)) else None,
            "diskFreeGb": disk_free_gb,
            "diskTotalGb": disk_total_gb,
            "ramAvailableGb": ram_state.get("availableGb") if ram_state.get("ok") else None,
            "ramTotalGb": ram_state.get("totalGb") if ram_state.get("ok") else None,
            "swapUsedGb": ram_state.get("swapUsedGb"),
        }
        with self._lock:
            self._stats_history.append(sample)
            if len(self._stats_history) > MAX_STATS_SAMPLES:
                del self._stats_history[:-MAX_STATS_SAMPLES]
            data = copy.deepcopy(self._stats_history)
        try:
            _atomic_write_json(self._path(STATS_HISTORY_FILE), data)
        except OSError:
            pass
        self._evaluate_alerts(sample, soft)
        return sample

    def stats_state(self) -> dict:
        with self._lock:
            samples = copy.deepcopy(self._stats_history[-360:])
        peaks = {
            "players": max((s.get("players") or 0 for s in samples), default=0),
            "cpu": max((s.get("cpu") or 0 for s in samples), default=0),
            "ramUsed": max((s.get("ramUsed") or 0 for s in samples), default=0),
        }
        return {
            "samples": samples,
            "peaks": peaks,
            "alerts": sorted(copy.deepcopy(list(self._alerts.values())), key=lambda a: a.get("at") or "", reverse=True),
            "summary": copy.deepcopy(self._summary),
        }

    def _set_alert(self, key: str, level: str, title: str, message: str) -> None:
        with self._lock:
            existing = self._alerts.get(key)
            if existing and existing.get("message") == message:
                return
            alert = {"id": key, "level": level, "title": title, "message": message, "at": utc_now_iso()}
            self._alerts[key] = alert
        self.bridge._add_action_log("warn" if level != "error" else "error", f"{title}: {message}")
        self.notify(title, message, kind="alert", notification_id=f"bloque_central_alert_{key}")

    def _clear_alert(self, key: str) -> None:
        with self._lock:
            existed = self._alerts.pop(key, None)
        if existed:
            self._dismiss_ha_notification(f"bloque_central_alert_{key}")

    def dismiss_alert(self, key, user="panel") -> dict:
        self._clear_alert(str(key or ""))
        self.audit(user, "alert.dismiss", str(key or ""))
        return {"dismissed": str(key or "")}

    def _evaluate_alerts(self, sample: dict, soft: dict) -> None:
        online = bool(sample.get("online"))
        tps = sample.get("tps")
        if online and isinstance(tps, (int, float)) and tps < 15.0:
            self._tps_low_streak += 1
        else:
            self._tps_low_streak = 0
        if self._tps_low_streak >= 3:
            self._set_alert("tps_low", "warning", "TPS bajo", f"El servidor lleva varios muestreos con TPS bajo ({tps}). Revisa entidades, chunks o plugins.")
        elif online and (tps is None or tps >= 18.0):
            self._clear_alert("tps_low")
        ram = self.bridge._ram_state if isinstance(self.bridge._ram_state, dict) else {}
        if ram.get("ok") and ram.get("level") == "critical":
            self._set_alert("ram_critical", "error", "RAM crítica", ram.get("message") or "La RAM disponible está en nivel crítico.")
        elif ram.get("ok") and ram.get("level") != "critical":
            self._clear_alert("ram_critical")
        disk_free = sample.get("diskFreeGb")
        if disk_free is not None and disk_free < 1.5:
            self._set_alert("disk_low", "error", "Poco espacio en disco", f"Quedan {disk_free:.2f} GB libres en el disco de datos. Libera espacio o elimina backups/swap antiguos.")
        elif disk_free is not None and disk_free >= 2.0:
            self._clear_alert("disk_low")
        if not online and not (soft or {}).get("active"):
            self._offline_streak += 1
        else:
            self._offline_streak = 0
        if self._offline_streak >= 3:
            self._set_alert("server_offline", "error", "Servidor detenido", "El servidor principal no está en línea. Revisa la consola o Actividad reciente.")
        elif online:
            self._clear_alert("server_offline")

    def _refresh_summary(self, now=None, force: bool = False) -> None:
        now = time.time() if now is None else float(now)
        if not force and self._last_summary_ts > 0 and now - self._last_summary_ts < 20.0:
            return
        self._last_summary_ts = now
        playtime = self.playtime_state(now)
        items = playtime.get("items") or []
        top = items[0] if items else None
        with self._lock:
            samples = list(self._stats_history[-1440:])
            backups = self.list_backups()
            alerts = len(self._alerts)
        peak = max((int(s.get("players") or 0) for s in samples), default=0)
        week_total = sum(float(it.get("weekSeconds") or 0.0) for it in items)
        self._summary = {
            "topPlayer": {"name": top["name"], "totalSeconds": top["totalSeconds"]} if top else None,
            "trackedPlayers": len(items),
            "totalPlaytimeHours": round(float(playtime.get("totalSeconds") or 0.0) / 3600.0, 1),
            "weekPlaytimeHours": round(week_total / 3600.0, 1),
            "peakPlayers": peak,
            "backupsCount": len(backups),
            "lastBackup": backups[0]["name"] if backups else None,
            "alerts": alerts,
            "updatedAt": utc_now_iso(),
        }

    # -------------------------------------------------------------- moderation
    def refresh_moderation(self) -> None:
        banned = []
        try:
            with open(os.path.join(self.data_dir, "banned-players.json"), "r", encoding="utf-8") as handle:
                data = json.load(handle)
            if isinstance(data, list):
                for item in data:
                    if isinstance(item, dict) and item.get("name"):
                        banned.append({
                            "name": str(item.get("name")),
                            "reason": str(item.get("reason") or ""),
                            "created": item.get("created"),
                            "expires": item.get("expires"),
                            "source": item.get("source") or "",
                        })
        except Exception:
            pass
        banned.sort(key=lambda b: str(b.get("name") or "").lower())
        self._moderation = {"banned": banned, "updatedAt": utc_now_iso()}

    def moderate_player(self, payload: dict, user="panel") -> dict:
        payload = payload or {}
        action = str(payload.get("action") or "").strip().lower()
        name = str(payload.get("name") or "").strip()
        if not re.match(r"^[A-Za-z0-9_]{1,16}$", name):
            raise _action_error("Nombre de jugador inválido.", 400)
        if action not in ("kick", "ban", "tempban", "pardon", "msg"):
            raise _action_error("Acción de jugador inválida.", 400)
        reason = " ".join(str(payload.get("reason") or "").split())[:120]
        message = " ".join(str(payload.get("message") or "").split())[:256]
        if action == "kick":
            command = f"kick {name} {reason or 'Expulsado por el administrador'}"
        elif action == "ban":
            command = f"ban {name} {reason or 'Baneado por el administrador'}"
        elif action == "tempban":
            duration = str(payload.get("duration") or "").strip().lower()
            if not re.match(r"^\d+[smhdw]$", duration):
                raise _action_error("Duración inválida. Usa por ejemplo 30m, 2h o 7d.", 400)
            command = f"tempban {name} {duration} {reason or 'Baneado temporalmente'}"
        elif action == "pardon":
            command = f"pardon {name}"
        else:
            if not message:
                raise _action_error("Escribe el mensaje privado.", 400)
            command = f"tell {name} {message}"
        output = self.bridge._rcon_or_raise(command)
        if action in ("ban", "tempban", "pardon"):
            try:
                self.refresh_moderation()
            except Exception:
                pass
        self.audit(user, f"player.{action}", f"{name} {reason}".strip())
        self.bridge._add_action_log("info", f"Jugador {name}: {action} ejecutado desde el panel.")
        return {"output": output, "action": action, "name": name}

    # ------------------------------------------------------- plugins / mods
    def _addon_dir(self, kind: str) -> str:
        if kind not in ("plugins", "mods"):
            raise _action_error("Tipo inválido: usa plugins o mods.", 400)
        return os.path.join(self.data_dir, kind)

    def _collect_health_log_lines(self) -> list[tuple]:
        lines: list[tuple] = []
        try:
            with self.bridge._state_lock:
                entries = copy.deepcopy(list(self.bridge._log_ring)[-500:])
            for entry in entries:
                lines.append((entry.get("ts"), str(entry.get("level") or "info"), str(entry.get("text") or "")))
        except Exception:
            pass
        latest = os.path.join(self.data_dir, "logs", "latest.log")
        try:
            st = os.stat(latest)
            with open(latest, "r", encoding="utf-8", errors="replace") as handle:
                raw = handle.readlines()[-800:]
            start = 0
            for idx, line in enumerate(raw):
                if "starting minecraft server" in line.lower():
                    start = idx
            for line in raw[start:]:
                text = line.strip()
                if not text:
                    continue
                low = text.lower()
                if any(k in low for k in ("error", "warn", "exception", "could not load", "failed to load", "unable to load", "unknown dependency", "missing dependency", "requires")):
                    level = "error" if any(k in low for k in ("error", "exception", "failed", "could not", "unable", "unknown dependency", "missing dependency")) else "warn"
                    lines.append((iso_from_epoch(st.st_mtime), level, text[:400]))
        except OSError:
            pass
        return lines

    def _scan_addon_health(self, entries: list[dict]) -> list[dict]:
        keywords = (
            "could not load", "error occurred while enabling", "error occurred while disabling",
            "failed to load", "unable to load", "unknown dependency", "missing dependency",
            "requires ", "incompatible", "unsupported", "cannot load", "invalid plugin",
            "exception", "error",
        )
        tokens_by_file = []
        for entry in entries:
            meta = entry.get("metadata") or {}
            tokens = {
                str(entry.get("name") or "").lower(),
                str(entry.get("name") or "").lower().removesuffix(".jar").removesuffix(".disabled"),
                str(meta.get("id") or "").lower(),
                str(meta.get("name") or "").lower(),
            }
            tokens = {t for t in tokens if len(t) >= 3}
            tokens_by_file.append((entry, tokens))
        errors: list[dict] = []
        seen: set[tuple] = set()
        for ts, level, text in self._collect_health_log_lines():
            low = text.lower()
            if not any(k in low for k in keywords):
                continue
            if level not in ("error", "warn", "fatal") and not any(k in low for k in ("could not load", "error occurred", "failed to load", "unknown dependency", "missing dependency", "exception", "invalid plugin", "cannot load", "unable to load")):
                continue
            if "starting minecraft server" in low or "done (" in low:
                continue
            matched = None
            for entry, tokens in tokens_by_file:
                if any(tok in low for tok in tokens):
                    matched = entry
                    break
            if matched is None and not any(g in low for g in ("plugin", "mod ", "mods", "dependency", "dependenc")):
                continue
            key = (matched["file"] if matched else "", low[:180])
            if key in seen:
                continue
            seen.add(key)
            errors.append({
                "file": matched["file"] if matched else None,
                "name": matched["name"] if matched else None,
                "level": level,
                "message": text[:320],
                "ts": ts,
            })
            if len(errors) >= 25:
                break
        return errors

    def refresh_addons(self, scan: bool = True) -> None:
        result = {
            "plugins": [], "mods": [], "updates": {}, "checkedAt": self._addons.get("checkedAt"),
            "error": None, "engine": None,
            "health": {"errors": [], "missingDependencies": [], "checkedAt": None},
        }
        with self.bridge._state_lock:
            env = dict(self.bridge._primary_env)
        result["engine"] = str(env.get("TYPE") or "PAPER").upper()
        for kind in ("plugins", "mods"):
            directory = os.path.join(self.data_dir, kind)
            try:
                names = os.listdir(directory)
            except OSError:
                names = []
            entries = []
            for filename in sorted(names, key=str.lower):
                lower = filename.lower()
                if lower.endswith(".jar"):
                    enabled = True
                    base_name = filename
                elif lower.endswith(".jar.disabled"):
                    enabled = False
                    base_name = filename[:-9]
                else:
                    continue
                full = os.path.join(directory, filename)
                try:
                    st = os.stat(full)
                    size = int(st.st_size)
                    modified = iso_from_epoch(st.st_mtime)
                    cache_key = (full, st.st_mtime_ns, size)
                except OSError:
                    continue
                meta = self._addon_meta_cache.get(cache_key)
                if meta is None:
                    meta = inspect_addon_file(full)
                    self._addon_meta_cache[cache_key] = meta
                entries.append({
                    "name": base_name,
                    "file": filename,
                    "kind": kind,
                    "enabled": enabled,
                    "sizeBytes": size,
                    "modifiedAt": modified,
                    "metadata": copy.deepcopy(meta),
                    "missingDependencies": [],
                    "missingOptionalDependencies": [],
                })
            result[kind] = entries
        installed: set[str] = set()
        for kind in ("plugins", "mods"):
            for entry in result[kind]:
                if not entry.get("enabled"):
                    continue
                meta = entry.get("metadata") or {}
                installed.add(str(entry.get("name") or "").lower())
                installed.add(re.sub(r"\.jar(?:\.disabled)?$", "", str(entry.get("name") or ""), flags=re.I).lower())
                for key in ("id", "name"):
                    if meta.get(key):
                        installed.add(str(meta[key]).lower())
                for provided in meta.get("provides") or []:
                    installed.add(str(provided).lower())
        missing_list = []
        for kind in ("plugins", "mods"):
            for entry in result[kind]:
                meta = entry.get("metadata") or {}
                missing = [
                    dep for dep in (meta.get("depends") or [])
                    if str(dep).lower() not in installed and str(dep).lower() not in BUILTIN_DEPENDENCIES
                ]
                optional = [
                    dep for dep in (meta.get("optionalDepends") or [])
                    if str(dep).lower() not in installed and str(dep).lower() not in BUILTIN_DEPENDENCIES
                ]
                entry["missingDependencies"] = missing
                entry["missingOptionalDependencies"] = optional
                if entry.get("enabled") and missing:
                    missing_list.append({"file": entry["file"], "name": entry["name"], "missing": missing})
        errors = self._scan_addon_health([e for kind in ("plugins", "mods") for e in result[kind]])
        result["health"] = {
            "errors": errors,
            "missingDependencies": missing_list,
            "checkedAt": utc_now_iso(),
        }
        detected = {e["name"].lower() for kind in ("plugins", "mods") for e in result[kind] if e["enabled"]}
        def has(prefix):
            return any(n.startswith(prefix) for n in detected)
        self._tools["chunky"] = has("chunky")
        self._tools["spark"] = has("spark")
        self._tools["bluemap"] = has("bluemap")
        self._tools["dynmap"] = has("dynmap")
        with self._lock:
            result["updates"] = copy.deepcopy(self._addons.get("updates") or {})
            result["checkedAt"] = self._addons.get("checkedAt")
            self._addons = result
        self._last_addons_scan = time.time()

    def _sha1_file(self, path: str) -> str:
        digest = hashlib.sha1()
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def upload_addon(self, payload: dict, user="panel") -> dict:
        payload = payload or {}
        kind = str(payload.get("kind") or "").strip().lower()
        directory = self._addon_dir(kind)
        filename = os.path.basename(str(payload.get("filename") or "").strip())
        if not filename.lower().endswith(".jar") or "/" in filename or "\\" in filename or ".." in filename:
            raise _action_error("El archivo debe ser un .jar sin rutas.", 400)
        encoded = str(payload.get("dataBase64") or "").strip()
        if encoded.startswith("data:") and "," in encoded:
            encoded = encoded.split(",", 1)[1]
        try:
            data = base64.b64decode(encoded, validate=True)
        except Exception:
            raise _action_error("Archivo base64 inválido.", 400)
        if not data or len(data) > 300 * 1024 * 1024:
            raise _action_error("Archivo vacío o demasiado grande (máx. 300 MB).", 400)
        if not zipfile.is_zipfile(io.BytesIO(data)):
            raise _action_error("El .jar no es un archivo ZIP/JAR válido.", 400)
        os.makedirs(directory, exist_ok=True)
        target = os.path.join(directory, filename)
        if os.path.exists(target) or os.path.exists(target + ".disabled"):
            raise _action_error("Ya existe un archivo con ese nombre. Bórralo o renómbralo antes.", 409)
        tmp = target + ".bc.tmp"
        with open(tmp, "wb") as handle:
            handle.write(data)
        os.replace(tmp, target)
        self.bridge._fix_data_ownership(target)
        self.refresh_addons()
        self.audit(user, f"addon.upload", f"{kind}/{filename}")
        self.bridge._add_action_log("info", f"{'Plugin' if kind == 'plugins' else 'Mod'} «{filename}» subido. Reinicia el servidor para aplicarlo.")
        return {"filename": filename, "kind": kind}

    def _find_addon(self, kind: str, name: str) -> dict:
        directory = self._addon_dir(kind)
        raw = os.path.basename(str(name or "").strip())
        candidates = [raw]
        if raw.lower().endswith(".jar.disabled"):
            candidates.append(raw[:-9])
        elif raw.lower().endswith(".jar"):
            candidates.append(raw + ".disabled")
        else:
            candidates.extend([raw + ".jar", raw + ".jar.disabled"])
        for filename in candidates:
            full = os.path.join(directory, filename)
            if os.path.isfile(full):
                return {"file": filename, "path": full}
        raise _action_error("El plugin/mod no existe.", 404)

    def toggle_addon(self, payload: dict, user="panel") -> dict:
        payload = payload or {}
        kind = str(payload.get("kind") or "").strip().lower()
        self._addon_dir(kind)
        found = self._find_addon(kind, payload.get("name") or payload.get("file"))
        filename = found["file"]
        if filename.lower().endswith(".jar"):
            new_name = filename + ".disabled"
        else:
            new_name = filename[:-9]
        target = os.path.join(self._addon_dir(kind), new_name)
        if os.path.exists(target):
            raise _action_error("Ya existe un archivo con ese nombre.", 409)
        self._backup_addon_file(found["path"])
        os.rename(found["path"], target)
        self.refresh_addons()
        self.audit(user, "addon.toggle", f"{kind}/{new_name}")
        return {"file": new_name}

    def _backup_addon_file(self, path: str) -> None:
        try:
            backups = self._path(ADDON_BACKUPS_DIR)
            os.makedirs(backups, exist_ok=True)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
            shutil.copy2(path, os.path.join(backups, f"{stamp}-{os.path.basename(path)}"))
        except OSError:
            pass

    def delete_addon(self, payload: dict, user="panel") -> dict:
        payload = payload or {}
        kind = str(payload.get("kind") or "").strip().lower()
        self._addon_dir(kind)
        found = self._find_addon(kind, payload.get("name") or payload.get("file"))
        self._backup_addon_file(found["path"])
        try:
            os.remove(found["path"])
        except OSError as exc:
            raise _action_error(f"No se pudo borrar: {exc}", 500)
        self.refresh_addons()
        self.audit(user, "addon.delete", f"{kind}/{found['file']}")
        return {"deleted": found["file"]}

    def _http_json(self, url: str, data=None, headers=None, method=None, timeout=10.0):
        hdrs = {"User-Agent": "bloque-central/panel"}
        if headers:
            hdrs.update(headers)
        body = None
        if data is not None:
            body = json.dumps(data).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        req = urllib.request.Request(url, data=body, headers=hdrs, method=method or ("POST" if body is not None else "GET"))
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
        return json.loads(raw.decode("utf-8", "replace")) if raw else {}

    def _addon_version_tokens(self, entry: dict) -> tuple[str, list[str]]:
        meta = entry.get("metadata") or {}
        current = str(meta.get("version") or "").strip()
        if not current:
            match = re.search(r"[-_ ]v?(\d+(?:\.\d+)+)", str(entry.get("name") or ""))
            if match:
                current = match.group(1)
        candidates: list[str] = []
        raw_names = [meta.get("id"), meta.get("name"), entry.get("name")]
        for raw in raw_names:
            if not raw:
                continue
            text = re.sub(r"\.jar(?:\.disabled)?$", "", str(raw), flags=re.I)
            text = re.sub(r"[-_ ]v?\d+(?:\.\d+)+.*$", "", text).strip()
            if not text:
                continue
            slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
            for value in (slug, slug.replace("-bukkit", ""), slug.replace("-paper", "")):
                value = value.strip("-")
                if value and value not in candidates:
                    candidates.append(value)
        return current, candidates[:2]

    @staticmethod
    def _version_differs(current: str, latest: str, filename: str) -> bool:
        latest_text = str(latest or "").strip()
        if not latest_text:
            return False
        cur_text = str(current or "").strip()
        if cur_text and cur_text.lower() == latest_text.lower():
            return False
        cur_num = re.search(r"\d+(?:\.\d+)+", cur_text)
        lat_num = re.search(r"\d+(?:\.\d+)+", latest_text)
        if cur_num and lat_num and cur_num.group(0) == lat_num.group(0):
            return False
        fname = str(filename or "").lower()
        if latest_text.lower() in fname:
            return False
        if lat_num and lat_num.group(0) in fname:
            return False
        return True

    def _lookup_hangar_update(self, entry: dict):
        if entry.get("kind") != "plugins":
            return None
        current, candidates = self._addon_version_tokens(entry)
        for slug in candidates:
            try:
                data = self._http_json(
                    f"https://hangar.papermc.io/api/v1/projects/{urllib.parse.quote(slug)}/versions?limit=1&offset=0",
                    timeout=8.0,
                )
            except Exception:
                continue
            versions = data.get("result") if isinstance(data, dict) else data
            if not isinstance(versions, list) or not versions:
                continue
            latest = versions[0] if isinstance(versions[0], dict) else {}
            latest_version = str(latest.get("name") or latest.get("version") or "").strip()
            downloads = latest.get("downloads") if isinstance(latest.get("downloads"), dict) else {}
            url = ""
            for platform in ("PAPER", "WATERFALL", "VELOCITY"):
                if downloads.get(platform):
                    url = str(downloads[platform])
                    break
            if not url and downloads:
                url = str(next(iter(downloads.values())))
            if not url or not self._version_differs(current, latest_version, entry.get("file", "")):
                continue
            filename = os.path.basename(urllib.parse.urlparse(url).path) or entry.get("file", "")
            if not filename.lower().endswith(".jar"):
                filename = entry.get("name") or filename
            return {
                "kind": entry["kind"],
                "name": entry["name"],
                "currentFile": entry["file"],
                "latestVersion": latest_version or "?",
                "versionName": latest_version,
                "downloadUrl": url,
                "fileName": filename,
                "sha1": "",
                "projectId": f"hangar:{slug}",
                "source": "Hangar",
            }
        return None

    def _lookup_spiget_update(self, entry: dict):
        if entry.get("kind") != "plugins":
            return None
        current, candidates = self._addon_version_tokens(entry)
        meta = entry.get("metadata") or {}
        query = str(meta.get("name") or entry.get("name") or "").split("-")[0].strip()
        if not query:
            return None
        try:
            results = self._http_json(
                f"https://api.spiget.org/v2/search/resources/{urllib.parse.quote(query)}?field=name&size=10",
                timeout=8.0,
            )
        except Exception:
            return None
        if not isinstance(results, list) or not results:
            return None
        normalized = {re.sub(r"[^a-z0-9]+", "", str(v).lower()) for v in candidates + [meta.get("name") or "", entry.get("name") or ""]}
        normalized.discard("")
        chosen = None
        for item in results:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            item_name = re.sub(r"[^a-z0-9]+", "", str(item.get("name") or "").lower())
            if item_name in normalized or any(n and (n in item_name or item_name in n) for n in normalized if len(n) >= 3):
                chosen = item
                break
        if chosen is None:
            return None
        try:
            latest = self._http_json(f"https://api.spiget.org/v2/resources/{chosen['id']}/versions/latest", timeout=8.0)
        except Exception:
            return None
        latest_version = str((latest or {}).get("name") or (latest or {}).get("id") or "").strip()
        if not self._version_differs(current, latest_version, entry.get("file", "")):
            return None
        return {
            "kind": entry["kind"],
            "name": entry["name"],
            "currentFile": entry["file"],
            "latestVersion": latest_version or "?",
            "versionName": str((latest or {}).get("name") or ""),
            "downloadUrl": f"https://api.spiget.org/v2/resources/{chosen['id']}/download",
            "fileName": entry.get("file", ""),
            "sha1": "",
            "projectId": f"spiget:{chosen['id']}",
            "source": "SpigotMC",
        }

    def _lookup_curseforge_update(self, entry: dict):
        with self._lock:
            api_key = str(self._settings.get("curseforgeApiKey") or "").strip()
        if not api_key:
            return None
        current, candidates = self._addon_version_tokens(entry)
        headers = {"x-api-key": api_key, "Accept": "application/json"}
        mod = None
        for slug in candidates:
            try:
                data = self._http_json(
                    f"https://api.curseforge.com/v1/mods/search?gameId=432&slug={urllib.parse.quote(slug)}",
                    headers=headers,
                    timeout=8.0,
                )
            except Exception:
                continue
            mods = data.get("data") if isinstance(data, dict) else None
            if isinstance(mods, list) and mods:
                mod = mods[0]
                break
        if not isinstance(mod, dict) or not mod.get("id"):
            return None
        files = mod.get("latestFiles") if isinstance(mod.get("latestFiles"), list) else []
        files = [f for f in files if isinstance(f, dict)]
        if not files:
            return None
        latest_file = max(files, key=lambda f: str(f.get("fileDate") or f.get("dateModified") or ""))
        latest_version = str(latest_file.get("displayName") or latest_file.get("fileName") or "").strip()
        if not self._version_differs(current, latest_version, entry.get("file", "")):
            return None
        url = str(latest_file.get("downloadUrl") or "").strip()
        if not url and latest_file.get("id"):
            try:
                data = self._http_json(
                    f"https://api.curseforge.com/v1/mods/{mod['id']}/files/{latest_file['id']}/download-url",
                    headers=headers,
                    timeout=8.0,
                )
                url = str(data.get("data") or "").strip()
            except Exception:
                url = ""
        if not url:
            return None
        filename = os.path.basename(urllib.parse.urlparse(url).path) or latest_file.get("fileName") or entry.get("file", "")
        if not str(filename).lower().endswith(".jar"):
            filename = latest_file.get("fileName") or entry.get("file", "")
        return {
            "kind": entry["kind"],
            "name": entry["name"],
            "currentFile": entry["file"],
            "latestVersion": latest_version or "?",
            "versionName": latest_version,
            "downloadUrl": url,
            "fileName": os.path.basename(str(filename)),
            "sha1": "",
            "projectId": f"curseforge:{mod['id']}",
            "source": "CurseForge",
        }

    def check_addon_updates(self, payload=None, user="panel") -> dict:
        self.refresh_addons()
        hashes = {}
        with self._lock:
            plugins = copy.deepcopy(self._addons.get("plugins") or [])
            mods = copy.deepcopy(self._addons.get("mods") or [])
        all_entries = [e for e in plugins + mods if e.get("enabled")]
        for entry in all_entries:
            full = os.path.join(self.data_dir, entry["kind"], entry["file"])
            if not os.path.isfile(full):
                continue
            try:
                sha1 = self._sha1_file(full)
            except OSError:
                continue
            hashes[sha1] = {"kind": entry["kind"], "name": entry["name"], "file": entry["file"], "entry": entry}
        updates = {}
        source_errors: list[str] = []
        if hashes:
            try:
                response = self._http_json(
                    "https://api.modrinth.com/v2/version_files/update",
                    data={"hashes": list(hashes.keys()), "algorithm": "sha1"},
                    timeout=12.0,
                )
                for sha1, version in (response or {}).items():
                    if not isinstance(version, dict):
                        continue
                    current = hashes.get(sha1)
                    if not current:
                        continue
                    files = version.get("files") or []
                    primary = next((f for f in files if f.get("primary")), files[0] if files else None)
                    if not primary:
                        continue
                    new_sha1 = str((primary.get("hashes") or {}).get("sha1") or "").lower()
                    if new_sha1 and new_sha1 == sha1:
                        continue
                    updates[current["file"]] = {
                        "kind": current["kind"],
                        "name": current["name"],
                        "currentFile": current["file"],
                        "latestVersion": version.get("version_number") or version.get("name") or "?",
                        "versionName": version.get("name") or "",
                        "downloadUrl": primary.get("url"),
                        "fileName": primary.get("filename") or current["file"],
                        "sha1": new_sha1,
                        "projectId": version.get("project_id"),
                        "source": "Modrinth",
                    }
            except Exception as exc:
                source_errors.append(f"Modrinth: {exc}")
        # Fuentes alternativas para los que no aparecieron en Modrinth.
        for entry in all_entries:
            if entry["file"] in updates:
                continue
            for lookup in (self._lookup_hangar_update, self._lookup_spiget_update, self._lookup_curseforge_update):
                try:
                    found = lookup(entry)
                except Exception as exc:
                    source_errors.append(f"{lookup.__name__.replace('_lookup_', '').replace('_update', '').title()}: {exc}")
                    found = None
                if found and found.get("downloadUrl"):
                    updates[entry["file"]] = found
                    break
        error = source_errors[0] if source_errors and not updates else None
        with self._lock:
            self._addons["updates"] = updates
            self._addons["checkedAt"] = utc_now_iso()
            self._addons["error"] = error
            self._addons["sourceErrors"] = source_errors[:5]
        self.audit(user, "addon.checkUpdates", f"{len(updates)} actualización(es)")
        return {"updates": updates, "error": error, "sourceErrors": source_errors[:5]}

    def update_addon(self, payload: dict, user="panel") -> dict:
        payload = payload or {}
        kind = str(payload.get("kind") or "").strip().lower()
        name = str(payload.get("name") or payload.get("file") or "").strip()
        with self._lock:
            update = None
            for key, item in (self._addons.get("updates") or {}).items():
                if item.get("kind") == kind and (key == name or item.get("name") == name):
                    update = copy.deepcopy(item)
                    break
        if not update or not update.get("downloadUrl"):
            raise _action_error("No hay una actualización disponible para ese archivo. Pulsa primero «Buscar actualizaciones».", 404)
        directory = self._addon_dir(kind)
        target_name = update.get("fileName") or update.get("currentFile")
        target_name = os.path.basename(str(target_name))
        if not target_name.lower().endswith(".jar"):
            raise _action_error("Nombre de archivo de actualización inválido.", 400)
        try:
            req = urllib.request.Request(update["downloadUrl"], headers={"User-Agent": "bloque-central/panel"})
            with urllib.request.urlopen(req, timeout=40) as resp:
                data = resp.read()
        except Exception as exc:
            raise _action_error(f"No se pudo descargar la actualización: {exc}", 502)
        if not data or not zipfile.is_zipfile(io.BytesIO(data)):
            raise _action_error("El archivo descargado no es un JAR válido.", 502)
        sha1 = hashlib.sha1(data).hexdigest()
        if update.get("sha1") and sha1.lower() != str(update["sha1"]).lower():
            raise _action_error("El SHA-1 del archivo descargado no coincide.", 502)
        backups = self._path(ADDON_BACKUPS_DIR)
        os.makedirs(backups, exist_ok=True)
        current_path = os.path.join(directory, update.get("currentFile") or target_name)
        if os.path.isfile(current_path):
            try:
                shutil.copy2(current_path, os.path.join(backups, f"{int(time.time())}-{os.path.basename(current_path)}"))
            except OSError:
                pass
        target_path = os.path.join(directory, target_name)
        tmp = target_path + ".bc.tmp"
        with open(tmp, "wb") as handle:
            handle.write(data)
        os.replace(tmp, target_path)
        self.bridge._fix_data_ownership(target_path)
        if target_path != current_path and os.path.isfile(current_path):
            try:
                os.remove(current_path)
            except OSError:
                pass
        self.refresh_addons()
        self.audit(user, "addon.update", f"{kind}/{target_name} -> {update.get('latestVersion')}")
        self.bridge._add_action_log("info", f"Actualizado {kind}/{target_name} a {update.get('latestVersion')}. Reinicia el servidor para aplicarlo.")
        return {"installed": target_name, "version": update.get("latestVersion")}

    # ----------------------------------------------------------- server update
    def _latest_minecraft_release(self) -> str:
        data = self._http_json("https://piston-meta.mojang.com/mc/game/version_manifest_v2.json", timeout=10.0)
        latest = ((data or {}).get("latest") or {}).get("release")
        if not latest:
            raise RuntimeError("El manifiesto de Mojang no devolvió la última versión.")
        return str(latest)

    def _check_server_update_for_engine(self, engine: str, env: dict, current_version: str) -> dict:
        info = {
            "engine": engine,
            "currentVersion": current_version,
            "latestVersion": None,
            "latestBuild": None,
            "available": False,
            "checkedAt": utc_now_iso(),
            "error": None,
            "envChanges": {},
            "source": "",
        }
        current_mc_match = re.search(r"(\d+\.\d+(?:\.\d+)?)", current_version)
        current_mc = current_mc_match.group(1) if current_mc_match else str(env.get("VERSION") or "").strip()

        if engine == "PAPER":
            info["source"] = "PaperMC API"
            versions = self._http_json("https://api.papermc.io/v2/projects/paper", timeout=10.0).get("versions") or []
            target_version = current_mc if current_mc in versions else None
            if not target_version:
                target_version = versions[-1] if versions else None
            if not target_version:
                raise RuntimeError("La API de Paper no devolvió versiones.")
            builds = self._http_json(f"https://api.papermc.io/v2/projects/paper/versions/{urllib.parse.quote(target_version)}/builds", timeout=10.0).get("builds") or []
            if not builds:
                raise RuntimeError("La API de Paper no devolvió builds.")
            latest = max(builds, key=lambda b: int(b.get("build") or 0))
            latest_build = int(latest.get("build") or 0)
            current_build = 0
            m_build = re.search(r"-\s*(\d+)(?:-|\b)", current_version)
            if m_build:
                current_build = int(m_build.group(1))
            info["latestVersion"] = target_version
            info["latestBuild"] = latest_build
            info["available"] = bool(latest_build > current_build or target_version not in current_version)
            info["envChanges"] = {"VERSION": target_version}
            return info

        if engine == "PURPUR":
            info["source"] = "PurpurMC API"
            data = self._http_json("https://api.purpurmc.org/v2/purpur", timeout=10.0)
            versions = data.get("versions") if isinstance(data, dict) else None
            if not isinstance(versions, list) or not versions:
                raise RuntimeError("La API de Purpur no devolvió versiones.")
            target_version = current_mc if current_mc in versions else str(versions[-1])
            detail = self._http_json(f"https://api.purpurmc.org/v2/purpur/{urllib.parse.quote(target_version)}", timeout=10.0)
            builds = ((detail or {}).get("builds") or {}) if isinstance(detail, dict) else {}
            latest_build = str(builds.get("latest") or "").strip()
            if not latest_build:
                raise RuntimeError("La API de Purpur no devolvió builds.")
            current_build = str(env.get("PURPUR_BUILD") or "").strip()
            info["latestVersion"] = target_version
            info["latestBuild"] = int(latest_build) if latest_build.isdigit() else latest_build
            info["available"] = bool(target_version not in current_version or (current_build and current_build != latest_build))
            info["envChanges"] = {"VERSION": target_version, "PURPUR_BUILD": latest_build}
            return info

        if engine == "SPIGOT":
            info["source"] = "SpigotMC"
            data = self._http_json("https://hub.spigotmc.org/versions/", timeout=10.0)
            versions = []
            if isinstance(data, list):
                for item in data:
                    if isinstance(item, str):
                        versions.append(item)
                    elif isinstance(item, dict) and item.get("name"):
                        versions.append(str(item["name"]))
            versions = [v for v in versions if re.match(r"^\d+\.\d+(?:\.\d+)?$", v)]
            if not versions:
                raise RuntimeError("SpigotMC no devolvió versiones.")
            latest_version = versions[-1]
            info["latestVersion"] = latest_version
            info["available"] = bool(latest_version not in current_version and str(env.get("VERSION") or "").strip() != latest_version)
            info["envChanges"] = {"VERSION": latest_version}
            return info

        if engine in ("VANILLA",):
            info["source"] = "Mojang"
            latest_version = self._latest_minecraft_release()
            info["latestVersion"] = latest_version
            info["available"] = bool(latest_version not in current_version)
            info["envChanges"] = {"VERSION": latest_version}
            return info

        if engine in ("FABRIC", "QUILT"):
            info["source"] = "Fabric Meta" if engine == "FABRIC" else "Quilt Meta"
            url = "https://meta.fabricmc.net/v2/versions/game" if engine == "FABRIC" else "https://meta.quiltmc.org/v3/versions/game"
            data = self._http_json(url, timeout=10.0)
            entries = data if isinstance(data, list) else []
            latest_version = ""
            for item in entries:
                if isinstance(item, dict) and item.get("version") and (item.get("stable") is True or not latest_version):
                    latest_version = str(item["version"])
                    if item.get("stable") is True:
                        break
            if not latest_version:
                latest_version = self._latest_minecraft_release()
            info["latestVersion"] = latest_version
            info["available"] = bool(latest_version not in current_version)
            info["envChanges"] = {"VERSION": latest_version}
            return info

        if engine == "FORGE":
            info["source"] = "MinecraftForge"
            data = self._http_json("https://files.minecraftforge.net/net/minecraftforge/forge/promotions_slim.json", timeout=10.0)
            promos = data.get("promos") if isinstance(data, dict) else None
            if not isinstance(promos, dict) or not promos:
                raise RuntimeError("Forge no devolvió promociones.")
            mc_versions = sorted({key.rsplit("-", 1)[0] for key in promos if key.endswith(("-latest", "-recommended"))}, key=lambda v: [int(x) if x.isdigit() else 0 for x in v.split(".")])
            if not mc_versions:
                raise RuntimeError("Forge no devolvió versiones de Minecraft.")
            latest_mc = mc_versions[-1]
            forge_version = str(promos.get(f"{latest_mc}-recommended") or promos.get(f"{latest_mc}-latest") or "")
            if not forge_version:
                raise RuntimeError("Forge no devolvió versión para la última MC.")
            info["latestVersion"] = f"{latest_mc}-{forge_version}"
            info["available"] = bool(forge_version not in current_version and str(env.get("FORGE_VERSION") or "").strip() != forge_version)
            info["envChanges"] = {"VERSION": latest_mc, "FORGE_VERSION": forge_version}
            return info

        if engine == "NEOFORGE":
            info["source"] = "NeoForge Maven"
            req = urllib.request.Request("https://maven.neoforged.net/releases/net/neoforged/neoforge/maven-metadata.xml", headers={"User-Agent": "bloque-central/panel"})
            with urllib.request.urlopen(req, timeout=10.0) as resp:
                xml = resp.read().decode("utf-8", "replace")
            latest_match = re.search(r"<latest>([^<]+)</latest>", xml) or re.search(r"<release>([^<]+)</release>", xml)
            latest_version = latest_match.group(1).strip() if latest_match else ""
            if not latest_version:
                versions = re.findall(r"<version>([^<]+)</version>", xml)
                latest_version = versions[-1] if versions else ""
            if not latest_version:
                raise RuntimeError("NeoForge no devolvió versiones.")
            parts = latest_version.split(".")
            mc_version = ""
            if len(parts) >= 2 and parts[0].isdigit():
                major = parts[0]
                minor = parts[1]
                mc_version = f"1.{major}.{minor}" if minor != "0" else f"1.{major}"
            env_changes = {"NEOFORGE_VERSION": latest_version}
            if mc_version:
                env_changes["VERSION"] = mc_version
            info["latestVersion"] = latest_version
            info["latestBuild"] = latest_version
            info["available"] = bool(latest_version not in current_version and str(env.get("NEOFORGE_VERSION") or "").strip() != latest_version)
            info["envChanges"] = env_changes
            return info

        raise RuntimeError(
            f"Actualización automática no disponible para el motor {engine}. "
            "Soportados: PAPER, PURPUR, SPIGOT, VANILLA, FABRIC, QUILT, FORGE y NEOFORGE."
        )

    def check_server_update(self, payload=None, user="panel") -> dict:
        with self.bridge._state_lock:
            env = dict(self.bridge._primary_env)
            current_version = str(self.bridge._server_cache.get("version") or "")
        engine = str(env.get("TYPE") or "PAPER").upper()
        info = {
            "engine": engine,
            "currentVersion": current_version,
            "latestVersion": None,
            "latestBuild": None,
            "available": False,
            "checkedAt": utc_now_iso(),
            "error": None,
            "envChanges": {},
            "source": "",
        }
        try:
            info = self._check_server_update_for_engine(engine, env, current_version)
        except Exception as exc:
            info["error"] = f"No se pudo consultar la actualización de {engine}: {exc}"
        with self._lock:
            self._server_update = info
        self.audit(user, "server.checkUpdate", f"{engine}: {info.get('latestVersion')} build {info.get('latestBuild')}")
        return info

    def apply_server_update(self, payload=None, user="panel") -> dict:
        with self._lock:
            info = copy.deepcopy(self._server_update)
            if self._server_update_op and self._server_update_op.get("active"):
                raise _action_error("Ya hay una actualización del servidor en curso.", 409)
        if not info.get("available") or not info.get("latestVersion"):
            raise _action_error("No hay una actualización disponible. Pulsa primero «Comprobar actualización».", 409)
        target_version = info["latestVersion"]
        env_changes = info.get("envChanges") or {"VERSION": target_version}
        if not isinstance(env_changes, dict) or not env_changes:
            env_changes = {"VERSION": target_version}
        with self._lock:
            self._server_update_op = {"active": True, "step": "Preparando actualización…", "done": False, "error": None, "targetVersion": target_version, "startedAt": utc_now_iso()}

        def worker():
            bridge = self.bridge
            try:
                with self._lock:
                    if self._server_update_op:
                        self._server_update_op["step"] = "Creando backup previo…"
                self._create_backup_sync("pre-server-update", internal=True)
                with self._lock:
                    if self._server_update_op:
                        self._server_update_op["step"] = f"Recreando contenedor con versión {target_version}…"
                self._recreate_primary_env(env_changes)
                with self._lock:
                    if self._server_update_op:
                        self._server_update_op["step"] = "Esperando a que el servidor arranque…"
                ready = bridge._wait_rcon_ready(180.0)
                if not ready:
                    raise RuntimeError("El servidor no respondió por RCON tras la actualización. Usa el backup «pre-server-update» para volver atrás.")
                try:
                    bridge.refresh_state(force_files=True)
                except Exception:
                    pass
                with self._lock:
                    self._server_update_op = {"active": False, "step": "Completado", "done": True, "error": None, "targetVersion": target_version, "finishedAt": utc_now_iso()}
                    self._server_update["available"] = False
                    self._server_update["currentVersion"] = target_version
                bridge._add_action_log("ok", f"Servidor actualizado a {target_version}.")
                self.audit(user, "server.update", json.dumps(env_changes, ensure_ascii=False))
                self.notify("Servidor actualizado", f"El servidor se actualizó a la versión {target_version}.", kind="info", notification_id="bloque_central_server_update")
            except Exception as exc:
                message = str(exc)
                with self._lock:
                    self._server_update_op = {"active": False, "step": "Error", "done": True, "error": message, "targetVersion": target_version, "finishedAt": utc_now_iso()}
                bridge._add_action_log("error", f"No se pudo actualizar el servidor: {message}")
                bridge._set_last_error("server-update", f"No se pudo actualizar el servidor: {message}", "Actualizar servidor")

        threading.Thread(target=worker, name="bc-server-update", daemon=True).start()
        self.audit(user, "server.update.start", json.dumps(env_changes, ensure_ascii=False))
        return {"started": True, "targetVersion": target_version, "envChanges": env_changes}

    def _recreate_primary_env(self, changes: dict) -> None:
        bridge = self.bridge
        name = bridge.container
        inspect = bridge.docker.inspect(name)
        config = inspect.get("Config") or {}
        host = inspect.get("HostConfig") or {}
        env = list(config.get("Env") or [])
        for key, value in changes.items():
            found = False
            new_env = []
            for entry in env:
                if str(entry).split("=", 1)[0] == key:
                    new_env.append(f"{key}={value}")
                    found = True
                else:
                    new_env.append(entry)
            if not found:
                new_env.append(f"{key}={value}")
            env = new_env
        body = {"Image": config.get("Image") or "itzg/minecraft-server", "Env": env}
        for key in ("Cmd", "Entrypoint", "Labels", "ExposedPorts", "WorkingDir", "User", "Hostname", "Domainname", "Tty", "OpenStdin", "StdinOnce", "AttachStdin", "AttachStdout", "AttachStderr"):
            value = config.get(key)
            if value not in (None, [], {}):
                body[key] = value
        host_config = {}
        for key in (
            "Binds", "PortBindings", "RestartPolicy", "Memory", "MemorySwap", "MemoryReservation",
            "NanoCpus", "CpuShares", "NetworkMode", "Devices", "ExtraHosts", "CapAdd", "CapDrop",
            "SecurityOpt", "Tmpfs", "Mounts", "Dns", "DnsSearch", "Init", "Privileged",
            "ReadonlyRootfs", "Ulimits", "ShmSize", "PidsLimit", "OomKillDisable",
        ):
            value = host.get(key)
            if value not in (None, [], {}):
                host_config[key] = value
        if "RestartPolicy" not in host_config:
            host_config["RestartPolicy"] = {"Name": "unless-stopped", "MaximumRetryCount": 0}
        body["HostConfig"] = host_config
        try:
            bridge._rcon_safe("save-all", timeout=10.0)
            bridge._rcon_safe("stop", timeout=8.0)
        except Exception:
            pass
        if not bridge._wait_container_running(False, timeout=20.0):
            try:
                bridge.docker.stop(name, timeout=15)
            except Exception:
                pass
        old_env = list(config.get("Env") or [])
        try:
            bridge.docker.remove(name, force=True, volumes=False)
        except Exception as exc:
            raise RuntimeError(f"No se pudo retirar el contenedor para actualizar: {exc}")
        try:
            bridge.docker.create_container(name, body)
            bridge.docker.start(name)
        except Exception as exc:
            # Intentar restaurar el contenedor anterior.
            try:
                rollback = dict(body)
                rollback["Env"] = old_env
                try:
                    bridge.docker.remove(name, force=True, volumes=False)
                except Exception:
                    pass
                bridge.docker.create_container(name, rollback)
                bridge.docker.start(name)
            except Exception:
                pass
            raise RuntimeError(f"No se pudo recrear el contenedor: {exc}")

    # --------------------------------------------------------------- profiles
    def refresh_profiles(self) -> None:
        directory = self._path(PROFILES_DIR)
        items = []
        try:
            names = sorted(n for n in os.listdir(directory) if n.endswith(".zip"))
        except OSError:
            names = []
        for name in names:
            full = os.path.join(directory, name)
            try:
                st = os.stat(full)
            except OSError:
                continue
            meta = {}
            try:
                with zipfile.ZipFile(full, "r") as archive:
                    if "profile-meta.json" in archive.namelist():
                        meta = json.loads(archive.read("profile-meta.json").decode("utf-8", "replace"))
            except Exception:
                meta = {}
            items.append({
                "id": name[:-4],
                "name": meta.get("name") or name[:-4],
                "sizeBytes": int(st.st_size),
                "createdAt": meta.get("createdAt") or iso_from_epoch(st.st_mtime),
                "files": meta.get("files") or [],
            })
        items.sort(key=lambda it: it["createdAt"] or "", reverse=True)
        with self._lock:
            self._profiles = items

    def save_profile(self, payload: dict, user="panel") -> dict:
        payload = payload or {}
        name = str(payload.get("name") or "").strip()
        if not name or len(name) > 48:
            raise _action_error("Ponle un nombre al perfil (máx. 48 caracteres).", 400)
        profile_id = _slug(name, "perfil")
        directory = self._path(PROFILES_DIR)
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, profile_id + ".zip")
        files = []
        tmp = path + ".tmp"
        try:
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as archive:
                archive.writestr("profile-meta.json", json.dumps({"name": name, "createdAt": utc_now_iso()}, ensure_ascii=False, indent=2))
                for rel in ("mods", "plugins", "config"):
                    full = os.path.join(self.data_dir, rel)
                    if os.path.isdir(full):
                        files.append(rel + "/")
                        for base, dirs, names in os.walk(full, followlinks=False):
                            for filename in names:
                                file_path = os.path.join(base, filename)
                                if os.path.isfile(file_path):
                                    archive.write(file_path, os.path.relpath(file_path, self.data_dir).replace("\\", "/"))
                for rel in ("server.properties", "bukkit.yml", "spigot.yml"):
                    full = os.path.join(self.data_dir, rel)
                    if os.path.isfile(full):
                        archive.write(full, rel)
                        files.append(rel)
            os.replace(tmp, path)
        except Exception as exc:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass
            raise _action_error(f"No se pudo guardar el perfil: {exc}", 500)
        self.refresh_profiles()
        self.audit(user, "profile.save", f"{profile_id} ({name})")
        return {"id": profile_id, "name": name}

    def delete_profile(self, profile_id, user="panel") -> dict:
        pid = _slug(profile_id, "")
        path = os.path.join(self._path(PROFILES_DIR), pid + ".zip")
        if not pid or not os.path.isfile(path):
            raise _action_error("El perfil no existe.", 404)
        try:
            os.remove(path)
        except OSError as exc:
            raise _action_error(f"No se pudo borrar el perfil: {exc}", 500)
        self.refresh_profiles()
        self.audit(user, "profile.delete", pid)
        return {"deleted": pid}

    def apply_profile(self, payload: dict, user="panel") -> dict:
        payload = payload or {}
        pid = _slug(payload.get("id") or "", "")
        target = str(payload.get("target") or "primary").strip()
        path = os.path.join(self._path(PROFILES_DIR), pid + ".zip")
        if not pid or not os.path.isfile(path):
            raise _action_error("El perfil no existe.", 404)
        with self._lock:
            if self._profile_op and self._profile_op.get("active"):
                raise _action_error("Ya hay una aplicación de perfil en curso.", 409)
            self._profile_op = {"active": True, "step": "Preparando perfil…", "done": False, "error": None, "profileId": pid, "target": target, "startedAt": utc_now_iso()}

        def worker():
            self._apply_profile_worker(pid, path, target, user)

        threading.Thread(target=worker, name="bc-profile-apply", daemon=True).start()
        return {"started": True, "profileId": pid, "target": target}

    def _apply_profile_worker(self, pid: str, path: str, target: str, user: str) -> None:
        bridge = self.bridge
        staging = self._path("profile-staging-" + secrets.token_hex(4))
        is_secondary = target not in ("", "primary", "principal")
        defn = None
        old_policy = "unless-stopped"
        policy_changed = False
        secondary_was_running = False

        def set_step(step):
            with self._lock:
                if self._profile_op:
                    self._profile_op["step"] = step

        try:
            set_step("Creando backup previo…")
            self._create_backup_sync("pre-profile", internal=True)
            _extract_zip_safely(path, staging)
            if is_secondary:
                with bridge._state_lock:
                    defn = next((copy.deepcopy(d) for d in bridge._instances_items if d.get("id") == target), None)
                if defn is None:
                    raise RuntimeError("La instancia secundaria no existe.")
                data_root = bridge._secondary_data_dir(target)
                secondary_was_running = bool(bridge._instances_runtime.get(target, {}).get("running"))
                if secondary_was_running:
                    set_step("Deteniendo instancia…")
                    bridge._stop_secondary_container(defn)
            else:
                data_root = self.data_dir
                set_step("Deteniendo servidor principal…")
                try:
                    old_policy = bridge._get_restart_policy() or "unless-stopped"
                except Exception:
                    old_policy = "unless-stopped"
                bridge._update_restart_policy("no")
                policy_changed = True
                try:
                    bridge._rcon_safe("save-all", timeout=10.0)
                    bridge._rcon_safe("stop", timeout=8.0)
                except Exception:
                    pass
                if not bridge._wait_container_running(False, timeout=25.0):
                    try:
                        bridge.docker.stop(bridge.container, timeout=15)
                    except Exception:
                        pass
            set_step("Aplicando mods, plugins y configuración…")
            for entry in os.listdir(staging):
                if entry == "profile-meta.json":
                    continue
                src = os.path.join(staging, entry)
                dst = os.path.join(data_root, entry)
                self._replace_path(src, dst)
            if is_secondary:
                props_path = os.path.join(data_root, "server.properties")
                bridge._ensure_accepts_transfers(props_path)
                ensure_quiet = getattr(bridge, "_apply_resourcepack_to_properties", None)
                try:
                    bridge._ensure_accepts_transfers(props_path)
                    if ensure_quiet:
                        ensure_quiet(props_path)
                    bridge._apply_no_connection_throttle_to_dir(data_root)
                except Exception:
                    pass
            bridge._fix_data_ownership(data_root, recursive=True)
            if is_secondary:
                set_step("Iniciando instancia…")
                if secondary_was_running:
                    bridge._start_secondary_container(defn)
                    bridge._wait_secondary_rcon_ready(bridge._secondary_container_name(defn), 60.0)
            else:
                set_step("Iniciando servidor…")
                bridge._restore_policy_and_start(old_policy)
                policy_changed = False
                if not bridge._wait_rcon_ready(90.0):
                    raise RuntimeError("El servidor no respondió por RCON tras aplicar el perfil.")
            try:
                bridge.refresh_state(force_files=True)
            except Exception:
                pass
            with self._lock:
                self._profile_op = {"active": False, "step": "Completado", "done": True, "error": None, "profileId": pid, "target": target, "finishedAt": utc_now_iso()}
            bridge._add_action_log("ok", f"Perfil «{pid}» aplicado a {'instancia ' + target if is_secondary else 'servidor principal'}.")
            self.audit(user, "profile.apply", f"{pid} -> {target}")
            self.notify("Perfil aplicado", f"Se aplicó el perfil {pid} a {target}.", kind="info", notification_id="bloque_central_profile")
        except Exception as exc:
            message = str(exc)
            if policy_changed:
                try:
                    bridge._restore_policy_and_start(old_policy)
                except Exception:
                    pass
            with self._lock:
                self._profile_op = {"active": False, "step": "Error", "done": True, "error": message, "profileId": pid, "target": target, "finishedAt": utc_now_iso()}
            bridge._add_action_log("error", f"No se pudo aplicar el perfil: {message}")
            bridge._set_last_error("profile", f"No se pudo aplicar el perfil: {message}", "Aplicar perfil")
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    # ------------------------------------------------------------------- map
    def refresh_map(self, payload=None, user="panel") -> dict:
        bridge = self.bridge
        players = []
        if bridge._rcon_safe("list") is not None:
            try:
                state = bridge.get_state()
                names = [p.get("name") for p in state.get("players") or [] if p.get("name")]
            except Exception:
                names = []
            for name in names:
                if not re.match(r"^[A-Za-z0-9_]{1,16}$", str(name)):
                    continue
                pos_out = bridge._rcon_safe(f"data get entity {name} Pos") or ""
                dim_out = bridge._rcon_safe(f"data get entity {name} Dimension") or ""
                match = re.search(r"\[\s*(-?[\d.]+)d?,\s*(-?[\d.]+)d?,\s*(-?[\d.]+)d?\s*\]", pos_out)
                if not match:
                    continue
                dim_match = re.search(r'"(minecraft:[a-z_]+)"', dim_out)
                players.append({
                    "name": name,
                    "x": round(float(match.group(1)), 1),
                    "y": round(float(match.group(2)), 1),
                    "z": round(float(match.group(3)), 1),
                    "dimension": dim_match.group(1) if dim_match else "minecraft:overworld",
                })
        with self._lock:
            self._map = {"mapUrl": self._settings.get("mapUrl") or "", "players": players, "updatedAt": utc_now_iso()}
            snapshot = copy.deepcopy(self._map)
        if user:
            self.audit(user, "map.refresh", f"{len(players)} jugador(es)")
        return snapshot

    # ----------------------------------------------------------------- tools
    def run_tool(self, payload: dict, user="panel") -> dict:
        payload = payload or {}
        tool = str(payload.get("tool") or "").strip().lower()
        bridge = self.bridge
        self.refresh_addons()
        output = ""
        if tool == "pregen_start":
            if not self._tools.get("chunky"):
                raise _action_error("Chunky no está instalado. Sube el plugin Chunky en Plugins/Mods y reinicia el servidor.", 409)
            try:
                radius = int(payload.get("radius") or 1000)
            except (TypeError, ValueError):
                raise _action_error("Radio inválido.", 400)
            if radius < 16 or radius > 30000:
                raise _action_error("El radio debe estar entre 16 y 30000.", 400)
            bridge._rcon_or_raise(f"chunky radius {radius}")
            output = bridge._rcon_or_raise("chunky start")
        elif tool == "pregen_pause":
            if not self._tools.get("chunky"):
                raise _action_error("Chunky no está instalado.", 409)
            output = bridge._rcon_or_raise("chunky pause")
        elif tool == "pregen_cancel":
            if not self._tools.get("chunky"):
                raise _action_error("Chunky no está instalado.", 409)
            output = bridge._rcon_or_raise("chunky cancel")
        elif tool == "pregen_status":
            if not self._tools.get("chunky"):
                raise _action_error("Chunky no está instalado.", 409)
            output = bridge._rcon_or_raise("chunky status")
        elif tool in ("lag_health", "lag_start", "lag_stop"):
            if not self._tools.get("spark"):
                raise _action_error("Spark no está instalado. Sube el plugin Spark en Plugins/Mods y reinicia el servidor.", 409)
            command = {"lag_health": "spark health", "lag_start": "spark profiler start --timeout 60", "lag_stop": "spark profiler stop"}[tool]
            output = bridge._rcon_or_raise(command)
        elif tool == "cleanup_items":
            bridge._rcon_or_raise("save-all")
            output = bridge._rcon_or_raise("kill @e[type=item]")
            bridge._rcon_safe("save-all")
        elif tool == "save_all":
            output = bridge._rcon_or_raise("save-all")
        else:
            raise _action_error("Herramienta no reconocida.", 400)
        with self._lock:
            self._tools["lastOutput"] = {"tool": tool, "output": str(output or "")[:2000], "at": utc_now_iso()}
        self.audit(user, f"tool.{tool}", str(payload.get("radius") or ""))
        return {"tool": tool, "output": output}

    # ----------------------------------------------------------- config files
    def list_config_files(self) -> list[dict]:
        items = []
        for name in ALLOWED_CONFIG_FILES:
            full = os.path.join(self.data_dir, name)
            try:
                st = os.stat(full)
                items.append({"name": name, "sizeBytes": int(st.st_size), "modifiedAt": iso_from_epoch(st.st_mtime)})
            except OSError:
                items.append({"name": name, "sizeBytes": None, "modifiedAt": None})
        return items

    def _config_path(self, name: str) -> str:
        raw = str(name or "").strip()
        if raw not in ALLOWED_CONFIG_FILES:
            raise _action_error("Archivo no permitido para edición.", 400)
        return os.path.join(self.data_dir, raw)

    def read_config_file(self, payload: dict, user="panel") -> dict:
        payload = payload or {}
        name = str(payload.get("name") or "").strip()
        path = self._config_path(name)
        try:
            size = os.path.getsize(path)
            if size > 1024 * 1024:
                raise _action_error("El archivo es demasiado grande para editarlo aquí.", 413)
            with open(path, "r", encoding="utf-8", errors="replace") as handle:
                content = handle.read()
        except FileNotFoundError:
            raise _action_error("El archivo no existe.", 404)
        except OSError as exc:
            raise _action_error(f"No se pudo leer el archivo: {exc}", 500)
        return {"name": name, "content": content, "sizeBytes": size}

    def write_config_file(self, payload: dict, user="panel") -> dict:
        payload = payload or {}
        name = str(payload.get("name") or "").strip()
        path = self._config_path(name)
        content = payload.get("content")
        if not isinstance(content, str):
            raise _action_error("Contenido inválido.", 400)
        if len(content.encode("utf-8")) > 1024 * 1024:
            raise _action_error("El contenido supera 1 MB.", 413)
        if name.endswith(".json"):
            try:
                json.loads(content)
            except Exception as exc:
                raise _action_error(f"El JSON no es válido: {exc}", 400)
        backups = self._path(CONFIG_BACKUPS_DIR)
        os.makedirs(backups, exist_ok=True)
        if os.path.isfile(path):
            try:
                stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
                shutil.copy2(path, os.path.join(backups, f"{name}.{stamp}.bak"))
                existing = sorted(n for n in os.listdir(backups) if n.startswith(name + "."))
                for old in existing[:-10]:
                    try:
                        os.remove(os.path.join(backups, old))
                    except OSError:
                        pass
            except OSError:
                pass
        tmp = path + ".bc.tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        os.replace(tmp, path)
        self.bridge._fix_data_ownership(path)
        self.audit(user, "config.write", name)
        self.bridge._add_action_log("info", f"Archivo {name} editado desde el panel (se guardó copia previa).")
        return {"name": name, "sizeBytes": len(content.encode("utf-8"))}

    def logs_text(self) -> str:
        with self.bridge._state_lock:
            entries = list(self.bridge._log_ring)
        lines = []
        for entry in entries:
            lines.append(f"{entry.get('ts') or ''} [{str(entry.get('level') or 'info').upper()}] {entry.get('text') or ''}")
        return "\n".join(lines) + ("\n" if lines else "")

    # ---------------------------------------------------------- integrations
    def _default_integrations(self) -> dict:
        return {
            "webhookUrl": "",
            "telegramBotToken": "",
            "telegramChatId": "",
            "discordBotToken": "",
            "discordChannelId": "",
            "curseforgeApiKey": "",
            "chatBridgeToken": secrets.token_urlsafe(18),
            "haSensors": True,
            "notifyJoinLeave": True,
            "notifyChat": True,
            "notifyErrors": True,
            "notifyBackups": True,
            "allowAutoShutdown": True,
            "mapUrl": "",
            "backupRetention": BACKUP_RETENTION_DEFAULT,
            "idleStopEnabled": False,
            "idleStopMinutes": 30,
            "vacationMode": False,
            "vacationMessage": "El servidor está de vacaciones. Volvemos pronto.",
            "vacationSince": None,
            "chatPrefix": "[Servidor]",
            "chatPrefixColor": "gold",
            "chatTextColor": "white",
        }

    def _load_integrations(self) -> dict:
        defaults = self._default_integrations()
        data = _read_json(self._path(INTEGRATIONS_FILE), {})
        if not isinstance(data, dict):
            data = {}
        merged = {**defaults, **{k: v for k, v in data.items() if k in defaults}}
        if not merged.get("chatBridgeToken"):
            merged["chatBridgeToken"] = defaults["chatBridgeToken"]
        return merged

    def _save_integrations(self) -> None:
        with self._lock:
            data = copy.deepcopy(self._settings)
        try:
            _atomic_write_json(self._path(INTEGRATIONS_FILE), data)
        except OSError:
            pass

    def _ensure_integrations_saved(self) -> None:
        path = self._path(INTEGRATIONS_FILE)
        if not os.path.isfile(path):
            self._save_integrations()
            return
        try:
            data = _read_json(path, {})
            if not isinstance(data, dict) or not data.get("chatBridgeToken"):
                self._save_integrations()
        except Exception:
            pass

    def update_integrations(self, payload: dict, user="panel") -> dict:
        payload = payload or {}
        with self._lock:
            settings = dict(self._settings)
        for key in ("webhookUrl", "mapUrl"):
            if key in payload:
                value = str(payload.get(key) or "").strip()
                if value and not re.match(r"^https?://", value, re.I):
                    raise _action_error("La URL debe empezar por http:// o https://", 400)
                settings[key] = value[:500]
        for key in ("telegramBotToken", "telegramChatId", "discordBotToken", "discordChannelId", "curseforgeApiKey"):
            if key in payload:
                settings[key] = str(payload.get(key) or "").strip()[:300]
        for key in ("haSensors", "notifyJoinLeave", "notifyChat", "notifyErrors", "notifyBackups", "idleStopEnabled", "allowAutoShutdown"):
            if key in payload:
                settings[key] = bool(payload.get(key))
        if "backupRetention" in payload:
            try:
                retention = int(payload.get("backupRetention") or BACKUP_RETENTION_DEFAULT)
            except (TypeError, ValueError):
                raise _action_error("Retención inválida.", 400)
            if retention < 1 or retention > 60:
                raise _action_error("La retención debe estar entre 1 y 60 backups.", 400)
            settings["backupRetention"] = retention
        if "vacationMessage" in payload:
            message = " ".join(str(payload.get("vacationMessage") or "").split())[:200]
            settings["vacationMessage"] = message or "El servidor está de vacaciones. Volvemos pronto."
        if "chatPrefix" in payload:
            settings["chatPrefix"] = re.sub(r"[\r\n]+", " ", str(payload.get("chatPrefix") or "")).strip()[:40]
        for key, default in (("chatPrefixColor", "gold"), ("chatTextColor", "white")):
            if key in payload:
                settings[key] = normalize_chat_color(payload.get(key), default)
        if "idleStopMinutes" in payload:
            try:
                minutes = int(payload.get("idleStopMinutes") or 30)
            except (TypeError, ValueError):
                raise _action_error("Minutos inválidos.", 400)
            if minutes < 1 or minutes > 1440:
                raise _action_error("Los minutos deben estar entre 1 y 1440.", 400)
            settings["idleStopMinutes"] = minutes
        if payload.get("regenerateChatToken"):
            settings["chatBridgeToken"] = secrets.token_urlsafe(18)
        with self._lock:
            self._settings = settings
            self._map["mapUrl"] = settings.get("mapUrl") or ""
        self._save_integrations()
        self.audit(user, "integrations.update", "Ajustes de integraciones actualizados")
        return self.integrations_state()

    def integrations_state(self) -> dict:
        with self._lock:
            data = copy.deepcopy(self._settings)
            data["discordGateway"] = copy.deepcopy(self._discord_gateway_state)
        data["haTokenPresent"] = bool(str(os.environ.get("SUPERVISOR_TOKEN") or "").strip())
        data["chatBridgePath"] = "/api/bridge/chat"
        return data

    def chat_format(self) -> dict:
        with self._lock:
            prefix = str(self._settings.get("chatPrefix") if self._settings.get("chatPrefix") is not None else "[Servidor]")
            try:
                prefix_color = normalize_chat_color(self._settings.get("chatPrefixColor"), "gold")
            except Exception:
                prefix_color = "gold"
            try:
                text_color = normalize_chat_color(self._settings.get("chatTextColor"), "white")
            except Exception:
                text_color = "white"
        return {"prefix": prefix, "prefixColor": prefix_color, "textColor": text_color}

    def build_announce_command(self, message) -> str:
        fmt = self.chat_format()
        return build_tellraw_command(fmt["prefix"], message, fmt["prefixColor"], fmt["textColor"])

    def build_bridge_command(self, name, message, color: str = "aqua") -> str:
        prefix = f"[{name}]"
        return build_tellraw_command(prefix, message, color, "white")

    def _post_json(self, url: str, payload: dict, headers: dict | None = None, timeout: float = 5.0) -> None:
        hdrs = {"Content-Type": "application/json", "User-Agent": "bloque-central/panel"}
        if headers:
            hdrs.update(headers)
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=hdrs, method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp.read()

    def _dismiss_ha_notification(self, notification_id: str) -> None:
        token = str(os.environ.get("SUPERVISOR_TOKEN") or "").strip()
        if not token or not notification_id:
            return
        def worker():
            try:
                self._post_json(
                    "http://supervisor/core/api/services/persistent_notification/dismiss",
                    {"notification_id": notification_id},
                    headers={"Authorization": f"Bearer {token}"},
                    timeout=4.0,
                )
            except Exception:
                pass
        threading.Thread(target=worker, name="bc-ha-dismiss", daemon=True).start()

    def notify(self, title: str, message: str, kind: str = "info", notification_id: str | None = None) -> None:
        """Envía notificación a Home Assistant, webhook (Discord/genérico) y Telegram."""
        with self._lock:
            settings = copy.deepcopy(self._settings)
        token = str(os.environ.get("SUPERVISOR_TOKEN") or "").strip()
        nid = notification_id or "bloque_central_general"
        text = f"{title}: {message}"

        def worker():
            if token:
                try:
                    self._post_json(
                        "http://supervisor/core/api/services/persistent_notification/create",
                        {"title": f"Bloque Central · {title}", "message": message, "notification_id": nid},
                        headers={"Authorization": f"Bearer {token}"},
                        timeout=4.0,
                    )
                except Exception:
                    pass
            webhook = str(settings.get("webhookUrl") or "").strip()
            dc_token = str(settings.get("discordBotToken") or "").strip()
            dc_channel = str(settings.get("discordChannelId") or "").strip()
            sent_discord = False
            if dc_token and dc_channel:
                sent_discord = self._discord_send_message(f"**{title}**\n{message}"[:1900], dc_token, dc_channel)
            if webhook and not sent_discord:
                try:
                    if "discord.com/api/webhooks" in webhook or "discordapp.com/api/webhooks" in webhook:
                        payload = {"content": f"**{title}**\n{message}"[:1900]}
                    else:
                        payload = {"title": title, "message": message, "text": text, "source": "bloque-central"}
                    self._post_json(webhook, payload, timeout=5.0)
                except Exception:
                    pass
            tg_token = str(settings.get("telegramBotToken") or "").strip()
            tg_chat = str(settings.get("telegramChatId") or "").strip()
            if tg_token and tg_chat:
                try:
                    self._post_json(
                        f"https://api.telegram.org/bot{tg_token}/sendMessage",
                        {"chat_id": tg_chat, "text": text[:4000]},
                        timeout=5.0,
                    )
                except Exception:
                    pass

        threading.Thread(target=worker, name="bc-notify", daemon=True).start()

    def on_error(self, source: str, message: str) -> None:
        with self._lock:
            enabled = bool(self._settings.get("notifyErrors", True))
        if not enabled:
            return
        key = f"{source}:{str(message)[:120]}"
        now = time.time()
        with self._lock:
            last = self._notified_errors.get(key)
            if last and now - last < 300:
                return
            self._notified_errors[key] = now
        self.notify("Error en Bloque Central", f"{source}: {message}"[:900], kind="error", notification_id="bloque_central_error")

    def process_log_entries(self, entries: list[dict], initial: bool = False) -> None:
        """Detecta chat, entradas/salidas y errores nuevos en la consola."""
        if initial:
            return
        with self._lock:
            settings = copy.deepcopy(self._settings)
        for entry in entries or []:
            level = str(entry.get("level") or "")
            text = str(entry.get("text") or "").strip()
            if not text:
                continue
            if level == "chat":
                if settings.get("notifyChat", True):
                    self._forward_game_chat(text)
                continue
            low = text.lower()
            if "joined the game" in low or "left the game" in low:
                name = text.split(" ", 1)[0]
                action = "entró al servidor" if "joined the game" in low else "salió del servidor"
                self.audit("minecraft", "player.join" if "joined" in low else "player.leave", name)
                if settings.get("notifyJoinLeave", True):
                    self.notify("Jugador", f"{name} {action}.", kind="player", notification_id="bloque_central_players")
                continue
            if level == "error" and settings.get("notifyErrors", True):
                key = text[:120]
                now = time.time()
                with self._lock:
                    last = self._error_notified.get(key)
                    if last and now - last < 300:
                        continue
                    self._error_notified[key] = now
                self.notify("Error en consola de Minecraft", text[:900], kind="error", notification_id="bloque_central_console_error")

    def _forward_game_chat(self, text: str) -> None:
        with self._lock:
            settings = copy.deepcopy(self._settings)
        webhook = str(settings.get("webhookUrl") or "").strip()
        dc_token = str(settings.get("discordBotToken") or "").strip()
        dc_channel = str(settings.get("discordChannelId") or "").strip()
        tg_token = str(settings.get("telegramBotToken") or "").strip()
        tg_chat = str(settings.get("telegramChatId") or "").strip()
        if not webhook and not (dc_token and dc_channel) and not (tg_token and tg_chat):
            return

        def worker():
            sent_discord = False
            if dc_token and dc_channel:
                sent_discord = self._discord_send_message(text[:1900], dc_token, dc_channel)
            if webhook and not sent_discord:
                try:
                    if "discord.com/api/webhooks" in webhook or "discordapp.com/api/webhooks" in webhook:
                        payload = {"content": text[:1900]}
                    else:
                        payload = {"text": text, "message": text, "source": "minecraft-chat"}
                    self._post_json(webhook, payload, timeout=5.0)
                except Exception:
                    pass
            if tg_token and tg_chat:
                try:
                    self._post_json(
                        f"https://api.telegram.org/bot{tg_token}/sendMessage",
                        {"chat_id": tg_chat, "text": text[:4000]},
                        timeout=5.0,
                    )
                except Exception:
                    pass

        threading.Thread(target=worker, name="bc-chat-fwd", daemon=True).start()

    # ----------------------------------------------------- Discord (bot real)
    def _discord_send_message(self, text: str, token: str, channel_id: str) -> bool:
        try:
            self._post_json(
                f"https://discord.com/api/v10/channels/{urllib.parse.quote(channel_id)}/messages",
                {"content": str(text)[:1900]},
                headers={"Authorization": f"Bot {token}"},
                timeout=5.0,
            )
            return True
        except Exception:
            return False

    def _handle_discord_message(self, data: dict, channel_id: str, token: str = "") -> bool:
        """Procesa un evento MESSAGE_CREATE del gateway y lo reenvía al chat de Minecraft."""
        if not isinstance(data, dict):
            return False
        if str(data.get("channel_id") or "") != str(channel_id):
            return False
        author = data.get("author") if isinstance(data.get("author"), dict) else {}
        if author.get("bot") or author.get("system"):
            return False
        content = re.sub(r"\s+", " ", str(data.get("content") or "")).strip()
        if not content:
            return False
        raw_name = str(author.get("global_name") or author.get("username") or "Discord")
        name = re.sub(r"[^A-Za-z0-9_. -]", "", raw_name)[:24] or "Discord"
        message = content[:200]
        command = build_tellraw_command(f"[Discord] {name}:", message, "blue", "white")
        output = self.bridge._rcon_safe(command)
        if output is None:
            return False
        with self._lock:
            self._discord_gateway_state["lastEventAt"] = utc_now_iso()
        self.audit("discord", "chat.inbound", f"{name}: {message}")
        return True

    def _ensure_discord_gateway(self) -> None:
        with self._lock:
            settings = copy.deepcopy(self._settings)
            thread = self._discord_thread
            signature = self._discord_signature
        token = str(settings.get("discordBotToken") or "").strip()
        channel_id = str(settings.get("discordChannelId") or "").strip()
        if not token or not channel_id:
            with self._lock:
                if self._discord_signature is not None:
                    self._discord_signature = None
                    self._discord_gateway_state.update({"connected": False, "connecting": False, "lastError": None, "channelId": "", "user": None})
            return
        sig = (token, channel_id)
        if signature == sig and thread is not None and thread.is_alive():
            return
        with self._lock:
            self._discord_signature = sig
            self._discord_gateway_state = {
                "connected": False, "connecting": True, "lastError": None,
                "channelId": channel_id, "user": None, "lastEventAt": None,
            }
            self._discord_thread = threading.Thread(
                target=self._discord_gateway_loop, args=(token, channel_id),
                name="bc-discord-gateway", daemon=True,
            )
            self._discord_thread.start()

    def _discord_gateway_loop(self, token: str, channel_id: str) -> None:
        bridge = self.bridge
        seq = None
        backoff = 3.0
        while not bridge._stop_event.is_set():
            with self._lock:
                current = copy.deepcopy(self._settings)
            if str(current.get("discordBotToken") or "").strip() != token or str(current.get("discordChannelId") or "").strip() != channel_id:
                break
            ws = None
            try:
                ws = _DiscordWS()
                ws.connect()
                hello = ws.recv_json(timeout=10.0)
                if not isinstance(hello, dict) or hello.get("op") != 10:
                    raise ConnectionError("El gateway de Discord no envió HELLO.")
                interval = max(5.0, float(((hello.get("d") or {}).get("heartbeat_interval")) or 41250) / 1000.0)
                ws.send_json({
                    "op": 2,
                    "d": {
                        "token": token,
                        "intents": (1 << 9) | (1 << 15),
                        "properties": {"os": "linux", "browser": "bloque-central", "device": "bloque-central"},
                    },
                })
                next_heartbeat = time.time() + interval
                while not bridge._stop_event.is_set():
                    with self._lock:
                        live = copy.deepcopy(self._settings)
                    if str(live.get("discordBotToken") or "").strip() != token or str(live.get("discordChannelId") or "").strip() != channel_id:
                        break
                    wait = max(0.1, min(interval, next_heartbeat - time.time()))
                    try:
                        msg = ws.recv_json(timeout=wait)
                    except (TimeoutError, socket.timeout):
                        ws.send_json({"op": 1, "d": seq})
                        next_heartbeat = time.time() + interval
                        continue
                    if not isinstance(msg, dict):
                        continue
                    if msg.get("s") is not None:
                        seq = msg.get("s")
                    op = msg.get("op")
                    if op == 1:
                        ws.send_json({"op": 1, "d": seq})
                        next_heartbeat = time.time() + interval
                    elif op in (7, 9):
                        break
                    elif op == 0:
                        event = str(msg.get("t") or "")
                        payload = msg.get("d") if isinstance(msg.get("d"), dict) else {}
                        if event == "READY":
                            user = payload.get("user") if isinstance(payload.get("user"), dict) else {}
                            with self._lock:
                                self._discord_gateway_state.update({
                                    "connected": True, "connecting": False, "lastError": None,
                                    "channelId": channel_id,
                                    "user": str(user.get("username") or user.get("id") or ""),
                                })
                            backoff = 3.0
                        elif event == "MESSAGE_CREATE":
                            self._handle_discord_message(payload, channel_id, token)
                    if time.time() >= next_heartbeat:
                        ws.send_json({"op": 1, "d": seq})
                        next_heartbeat = time.time() + interval
            except Exception as exc:
                with self._lock:
                    self._discord_gateway_state.update({
                        "connected": False, "connecting": False,
                        "lastError": str(exc)[:200], "channelId": channel_id,
                    })
                backoff = min(30.0, backoff * 1.7)
            finally:
                if ws is not None:
                    ws.close()
                with self._lock:
                    self._discord_gateway_state["connected"] = False
                    self._discord_gateway_state["connecting"] = False
            if bridge._stop_event.wait(backoff):
                break

    def poll_telegram(self, now=None) -> None:
        now = time.time() if now is None else float(now)
        if now - self._last_telegram_poll < 4.0:
            return
        self._last_telegram_poll = now
        with self._lock:
            settings = copy.deepcopy(self._settings)
        token = str(settings.get("telegramBotToken") or "").strip()
        chat_id = str(settings.get("telegramChatId") or "").strip()
        if not token or not chat_id:
            return
        try:
            url = f"https://api.telegram.org/bot{token}/getUpdates?timeout=0&offset={self._telegram_offset}"
            data = self._http_json(url, timeout=5.0)
        except Exception:
            return
        for update in (data or {}).get("result") or []:
            try:
                self._telegram_offset = max(self._telegram_offset, int(update.get("update_id") or 0) + 1)
                message = update.get("message") or update.get("edited_message") or {}
                chat = message.get("chat") or {}
                if str(chat.get("id")) != chat_id:
                    continue
                text = " ".join(str(message.get("text") or "").split())
                if not text:
                    continue
                author = str((message.get("from") or {}).get("username") or (message.get("from") or {}).get("first_name") or "Telegram")
                safe = re.sub(r"[\r\n]+", " ", text)[:200]
                self.bridge._rcon_safe(build_tellraw_command(f"[Telegram] {author}:", safe, "blue", "white"))
                self.audit("telegram", "chat.inbound", safe)
            except Exception:
                continue

    def inbound_chat(self, payload: dict) -> dict:
        payload = payload or {}
        with self._lock:
            expected = str(self._settings.get("chatBridgeToken") or "")
        token = str(payload.get("token") or "")
        if not expected or not token or not hmac.compare_digest(token, expected):
            raise _action_error("Token de puente de chat inválido.", 403)
        name = re.sub(r"[^A-Za-z0-9_. -]", "", str(payload.get("name") or "Externo"))[:24] or "Externo"
        message = re.sub(r"[\r\n]+", " ", str(payload.get("message") or "")).strip()[:200]
        if not message:
            raise _action_error("Mensaje vacío.", 400)
        output = self.bridge._rcon_safe(self.build_bridge_command(name, message))
        if output is None:
            raise _action_error("El servidor no está en línea.", 409)
        self.audit(name, "chat.inbound", message)
        return {"sent": True}

    def push_ha_sensors(self, now=None, force: bool = False) -> None:
        now = time.time() if now is None else float(now)
        if not force and now - self._last_ha_push < 55.0:
            return
        self._last_ha_push = now
        token = str(os.environ.get("SUPERVISOR_TOKEN") or "").strip()
        with self._lock:
            enabled = bool(self._settings.get("haSensors", True))
        if not token or not enabled:
            return
        bridge = self.bridge
        try:
            with bridge._state_lock:
                server = copy.deepcopy(bridge._server_cache)
                ram_state = copy.deepcopy(bridge._ram_state)
            playtime = self.playtime_state(now)
            try:
                disk_free = round(shutil.disk_usage(self.data_dir).free / (1024 ** 3), 2)
            except OSError:
                disk_free = None
            sensors = {
                "server_status": (str(server.get("state") or "offline"), {"friendly_name": "Bloque Central estado", "icon": "mdi:server"}),
                "players_online": (len(bridge._players), {"friendly_name": "Bloque Central jugadores", "unit_of_measurement": "jugadores", "icon": "mdi:account-group"}),
                "tps": (server.get("tps") if isinstance(server.get("tps"), (int, float)) else None, {"friendly_name": "Bloque Central TPS", "unit_of_measurement": "TPS", "icon": "mdi:speedometer"}),
                "ram_used_gb": (round(float(server.get("ramUsed") or 0.0), 2), {"friendly_name": "Bloque Central RAM usada", "unit_of_measurement": "GB", "icon": "mdi:memory"}),
                "ram_available_gb": (ram_state.get("availableGb") if ram_state.get("ok") else None, {"friendly_name": "Bloque Central RAM disponible", "unit_of_measurement": "GB"}),
                "disk_free_gb": (disk_free, {"friendly_name": "Bloque Central disco libre", "unit_of_measurement": "GB"}),
                "playtime_total_hours": (round(float(playtime.get("totalSeconds") or 0.0) / 3600.0, 1), {"friendly_name": "Bloque Central horas jugadas", "unit_of_measurement": "h"}),
            }
        except Exception:
            return

        def worker():
            for key, (value, attrs) in sensors.items():
                if value is None:
                    continue
                payload = {"state": value, "attributes": attrs}
                try:
                    self._post_json(
                        f"http://supervisor/core/api/states/sensor.bloque_central_{key}",
                        payload,
                        headers={"Authorization": f"Bearer {token}"},
                        timeout=4.0,
                    )
                except Exception:
                    continue

        threading.Thread(target=worker, name="bc-ha-sensors", daemon=True).start()

    # -------------------------------------------------------------- tick/loop
    def tick(self, now=None) -> None:
        now = time.time() if now is None else float(now)
        try:
            self.sample_stats(now)
        except Exception as exc:
            print(f"[bloque-central] Aviso muestreando estadísticas: {exc}", flush=True)
        try:
            self.refresh_vanilla_stats(now)
        except Exception:
            pass
        if now - self._last_addons_scan >= 30.0:
            try:
                self.refresh_addons(scan=False)
            except Exception:
                pass
        try:
            self.refresh_moderation()
        except Exception:
            pass
        try:
            self._track_secondary_players(now)
        except Exception:
            pass
        try:
            self.tick_scheduler(now)
        except Exception as exc:
            print(f"[bloque-central] Aviso programador: {exc}", flush=True)
        try:
            self.poll_telegram(now)
        except Exception:
            pass
        try:
            self._ensure_discord_gateway()
        except Exception:
            pass
        try:
            self.push_ha_sensors(now)
        except Exception:
            pass
        try:
            self._refresh_summary(now)
        except Exception:
            pass
        try:
            self._idle_stop_setting_tick(now)
        except Exception:
            pass

    def _idle_stop_setting_tick(self, now: float) -> None:
        with self._lock:
            enabled = bool(self._settings.get("idleStopEnabled"))
            allow_auto_shutdown = bool(self._settings.get("allowAutoShutdown", True))
            minutes = int(self._settings.get("idleStopMinutes") or 30)
            idle_since = self._idle_since
        if not enabled or not allow_auto_shutdown or idle_since is None:
            return
        try:
            state = self.bridge.get_state().get("server", {}).get("state")
        except Exception:
            return
        if state == "online" and now - idle_since >= minutes * 60:
            self._idle_since = None
            self.stop_primary_server(reason=f"sin jugadores durante {minutes} min (apagado por inactividad)")

    def extras_loop(self) -> None:
        while not self.bridge._stop_event.is_set():
            try:
                self.tick()
            except Exception as exc:
                print(f"[bloque-central] Error en extras: {exc}", flush=True)
            self.bridge._stop_event.wait(10.0)

    # ------------------------------------------------------------- state/API
    # ------------------------------------------------- anuncios públicos
    def _public_media_dir(self) -> str:
        return self._path(PUBLIC_MEDIA_SUBDIR)

    @staticmethod
    def _normalize_public_announcement_type(raw) -> str:
        value = str(raw or "").strip().lower()
        return value if value in PUBLIC_ANNOUNCEMENT_TYPE_LABELS else PUBLIC_ANNOUNCEMENT_TYPE_DEFAULT

    @staticmethod
    def _public_announcement_view(entry: dict) -> dict:
        image = str(entry.get("image") or "").strip()
        image_path = f"api/public/announcement-image/{image}" if image and PUBLIC_MEDIA_NAME_RE.match(image) else None
        type_id = str(entry.get("type") or PUBLIC_ANNOUNCEMENT_TYPE_DEFAULT)
        if type_id not in PUBLIC_ANNOUNCEMENT_TYPE_LABELS:
            type_id = PUBLIC_ANNOUNCEMENT_TYPE_DEFAULT
        return {
            "id": str(entry.get("id") or ""),
            "title": str(entry.get("title") or ""),
            "body": str(entry.get("body") or ""),
            "type": type_id,
            "typeLabel": PUBLIC_ANNOUNCEMENT_TYPE_LABELS[type_id],
            "pinned": bool(entry.get("pinned")),
            "createdAt": entry.get("createdAt"),
            "updatedAt": entry.get("updatedAt") or entry.get("createdAt"),
            "imagePath": image_path,
        }

    def _remove_public_media(self, filename) -> None:
        name = str(filename or "").strip()
        if not name or not PUBLIC_MEDIA_NAME_RE.match(name):
            return
        try:
            os.remove(os.path.join(self._public_media_dir(), name))
        except OSError:
            pass

    @staticmethod
    def _decode_public_image(data) -> tuple[bytes, str]:
        """Devuelve (bytes, extensión) validando formato por cabecera mágica."""
        if not isinstance(data, str) or not data.strip():
            raise _action_error("La imagen está vacía.", 400)
        text = data.strip()
        if text.startswith("data:"):
            header, sep, text = text.partition(",")
            if not sep or ";base64" not in header.lower():
                raise _action_error("Imagen inválida: se esperaba un data URL base64.", 400)
        try:
            raw = base64.b64decode(text, validate=True)
        except Exception:
            raise _action_error("La imagen no es un base64 válido.", 400)
        if not raw:
            raise _action_error("La imagen está vacía.", 400)
        if len(raw) > PUBLIC_ANNOUNCEMENT_IMAGE_MAX_BYTES:
            raise _action_error(
                f"La imagen es demasiado grande (máximo {PUBLIC_ANNOUNCEMENT_IMAGE_MAX_BYTES // (1024 * 1024)} MB).",
                413,
            )
        if raw.startswith(b"\x89PNG\r\n\x1a\n"):
            return raw, "png"
        if raw.startswith(b"\xff\xd8\xff"):
            return raw, "jpg"
        if raw.startswith(b"GIF87a") or raw.startswith(b"GIF89a"):
            return raw, "gif"
        if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
            return raw, "webp"
        raise _action_error("Formato de imagen no admitido: usa PNG, JPG, WebP o GIF.", 400)

    def public_media_path(self, filename) -> tuple[str, str] | None:
        """Ruta y content-type de una imagen pública (None si no existe/no es válida)."""
        name = str(filename or "").strip()
        if not name or not PUBLIC_MEDIA_NAME_RE.match(name):
            return None
        lower = name.lower()
        ctype = None
        for ext, mime in PUBLIC_IMAGE_TYPES.items():
            if lower.endswith(ext):
                ctype = mime
                break
        if not ctype:
            return None
        full = os.path.join(self._public_media_dir(), name)
        if not os.path.isfile(full):
            return None
        return full, ctype

    def _load_public_announcements(self) -> list[dict]:
        data = _read_json(self._path(PUBLIC_ANNOUNCEMENTS_FILE), {})
        raw = data.get("items") if isinstance(data, dict) else data
        if not isinstance(raw, list):
            return []
        items = []
        for entry in raw:
            if not isinstance(entry, dict):
                continue
            body = str(entry.get("body") or "").replace("\r\n", "\n").replace("\r", "\n").strip()
            if not body:
                continue
            image = str(entry.get("image") or "").strip()
            if image and not PUBLIC_MEDIA_NAME_RE.match(image):
                image = ""
            items.append({
                "id": str(entry.get("id") or secrets.token_hex(4))[:40],
                "title": str(entry.get("title") or "").strip()[:PUBLIC_ANNOUNCEMENT_TITLE_MAX],
                "body": body[:PUBLIC_ANNOUNCEMENT_BODY_MAX],
                "type": self._normalize_public_announcement_type(entry.get("type")),
                "pinned": bool(entry.get("pinned")),
                "image": image,
                "createdAt": entry.get("createdAt") or utc_now_iso(),
                "updatedAt": entry.get("updatedAt") or entry.get("createdAt") or utc_now_iso(),
            })
            if len(items) >= PUBLIC_ANNOUNCEMENTS_MAX:
                break
        return items

    def _save_public_announcements(self) -> None:
        _atomic_write_json(
            self._path(PUBLIC_ANNOUNCEMENTS_FILE),
            {"version": 2, "items": self._public_announcements},
        )

    def public_announcements_state(self) -> list[dict]:
        with self._lock:
            items = [self._public_announcement_view(item) for item in self._public_announcements]
        # Los fijados van primero; dentro de cada grupo se conserva el orden (más recientes antes).
        items.sort(key=lambda item: 0 if item.get("pinned") else 1)
        return items

    def _public_webhook_configured(self) -> bool:
        settings = getattr(self, "_settings", None) or {}
        return bool(str(settings.get("webhookUrl") or "").strip())

    def public_status_state(self) -> dict:
        return {
            "enabled": bool(getattr(self.bridge, "public_status_enabled", True)),
            "announcements": self.public_announcements_state(),
            "limits": {
                "max": PUBLIC_ANNOUNCEMENTS_MAX,
                "titleMax": PUBLIC_ANNOUNCEMENT_TITLE_MAX,
                "bodyMax": PUBLIC_ANNOUNCEMENT_BODY_MAX,
                "imageMaxBytes": PUBLIC_ANNOUNCEMENT_IMAGE_MAX_BYTES,
            },
            "types": [
                {"id": type_id, "label": label}
                for type_id, label in PUBLIC_ANNOUNCEMENT_TYPE_LABELS.items()
            ],
            "webhookConfigured": self._public_webhook_configured(),
        }

    @staticmethod
    def _public_webhook_content(entry: dict) -> tuple[str, str]:
        title = str(entry.get("title") or "").strip()
        body = str(entry.get("body") or "").strip()
        type_id = str(entry.get("type") or PUBLIC_ANNOUNCEMENT_TYPE_DEFAULT)
        label = PUBLIC_ANNOUNCEMENT_TYPE_LABELS.get(type_id, PUBLIC_ANNOUNCEMENT_TYPE_LABELS[PUBLIC_ANNOUNCEMENT_TYPE_DEFAULT])
        heading = title or label
        lines = [f"# {heading}"]
        if title and type_id != PUBLIC_ANNOUNCEMENT_TYPE_DEFAULT:
            lines.append(f"**{label}**")
        lines.extend(["", body])
        return heading, "\n".join(lines)

    def _post_discord_webhook(self, url: str, content: str, image_bytes: bytes | None = None, image_name: str = "", image_mime: str = "") -> None:
        """Envía a un webhook de Discord: texto Markdown (# título) e imagen como adjunto."""
        payload = {"content": content[:2000]}
        if image_bytes:
            payload["embeds"] = [{"image": {"url": f"attachment://{image_name or 'anuncio.png'}"}}]
        if not image_bytes:
            self._post_json(url, payload, timeout=8.0)
            return
        boundary = "----BloqueCentral" + secrets.token_hex(12)
        filename = image_name or "anuncio.png"
        mime = image_mime or "image/png"
        chunks = [
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"payload_json\"\r\nContent-Type: application/json; charset=utf-8\r\n\r\n".encode("utf-8"),
            json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            b"\r\n",
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"files[0]\"; filename=\"{filename}\"\r\nContent-Type: {mime}\r\n\r\n".encode("utf-8"),
            image_bytes,
            b"\r\n",
            f"--{boundary}--\r\n".encode("utf-8"),
        ]
        body = b"".join(chunks)
        req = urllib.request.Request(
            url,
            data=body,
            headers={
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "User-Agent": "bloque-central/panel",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=8.0) as response:
            response.read()

    def _deliver_public_announcement_webhook(self, entry: dict, image_bytes: bytes | None = None) -> dict:
        webhook = str((getattr(self, "_settings", None) or {}).get("webhookUrl") or "").strip()
        if not webhook:
            return {"requested": True, "configured": False, "sent": False, "skipped": True, "error": "No hay webhook configurado en Sistema → Integraciones."}
        heading, content = self._public_webhook_content(entry)
        type_id = str(entry.get("type") or PUBLIC_ANNOUNCEMENT_TYPE_DEFAULT)
        label = PUBLIC_ANNOUNCEMENT_TYPE_LABELS.get(type_id, PUBLIC_ANNOUNCEMENT_TYPE_LABELS[PUBLIC_ANNOUNCEMENT_TYPE_DEFAULT])
        is_discord = "discord.com/api/webhooks" in webhook or "discordapp.com/api/webhooks" in webhook
        try:
            if is_discord:
                image_name = str(entry.get("image") or "").strip()
                ext = "." + image_name.rsplit(".", 1)[-1].lower() if "." in image_name else ""
                mime = PUBLIC_IMAGE_TYPES.get(ext, "image/png")
                if image_bytes:
                    self._post_discord_webhook(webhook, content, image_bytes, image_name or f"anuncio{ext or '.png'}", mime)
                else:
                    self._post_json(webhook, {"content": content[:2000]}, timeout=8.0)
            else:
                payload = {
                    "title": heading,
                    "type": type_id,
                    "typeLabel": label,
                    "pinned": bool(entry.get("pinned")),
                    "message": str(entry.get("body") or ""),
                    "content": content,
                    "text": content,
                    "source": "bloque-central",
                }
                if image_bytes:
                    image_name = str(entry.get("image") or "").strip()
                    ext = "." + image_name.rsplit(".", 1)[-1].lower() if "." in image_name else ".png"
                    mime = PUBLIC_IMAGE_TYPES.get(ext, "image/png")
                    payload["imageBase64"] = f"data:{mime};base64," + base64.b64encode(image_bytes).decode("ascii")
                    payload["imageFilename"] = image_name or f"anuncio{ext}"
                self._post_json(webhook, payload, timeout=8.0)
            return {"requested": True, "configured": True, "sent": True, "discord": is_discord, "error": None}
        except Exception as exc:
            return {"requested": True, "configured": True, "sent": False, "discord": is_discord, "error": str(exc)[:300]}

    def add_public_announcement(self, payload: dict, user="panel") -> dict:
        payload = payload or {}
        title = re.sub(r"[\r\n]+", " ", str(payload.get("title") or "")).strip()
        if len(title) > PUBLIC_ANNOUNCEMENT_TITLE_MAX:
            raise _action_error(f"El título no puede superar {PUBLIC_ANNOUNCEMENT_TITLE_MAX} caracteres.", 400)
        body = str(payload.get("body") or "").replace("\r\n", "\n").replace("\r", "\n").strip()
        if not body:
            raise _action_error("Escribe el texto del anuncio.", 400)
        if len(body) > PUBLIC_ANNOUNCEMENT_BODY_MAX:
            raise _action_error(f"El anuncio no puede superar {PUBLIC_ANNOUNCEMENT_BODY_MAX} caracteres.", 400)
        type_id = str(payload.get("type") or PUBLIC_ANNOUNCEMENT_TYPE_DEFAULT).strip().lower()
        if type_id not in PUBLIC_ANNOUNCEMENT_TYPE_LABELS:
            raise _action_error("Tipo de anuncio inválido.", 400)
        pinned = bool(payload.get("pinned"))
        image_data = payload.get("imageBase64")
        image_bytes = None
        image_ext = None
        if image_data:
            image_bytes, image_ext = self._decode_public_image(image_data)
        now = utc_now_iso()
        with self._lock:
            existing_ids = {str(item.get("id") or "") for item in self._public_announcements}
            announcement_id = secrets.token_hex(4)
            while announcement_id in existing_ids:
                announcement_id = secrets.token_hex(4)
            image_name = f"ann-{announcement_id}.{image_ext}" if image_bytes is not None else ""
            if image_bytes is not None:
                try:
                    media_dir = self._public_media_dir()
                    os.makedirs(media_dir, exist_ok=True)
                    with open(os.path.join(media_dir, image_name), "wb") as handle:
                        handle.write(image_bytes)
                except OSError as exc:
                    raise _action_error(f"No se pudo guardar la imagen: {exc}", 500)
            entry = {
                "id": announcement_id,
                "title": title,
                "body": body,
                "type": type_id,
                "pinned": pinned,
                "image": image_name,
                "createdAt": now,
                "updatedAt": now,
            }
            previous = copy.deepcopy(self._public_announcements)
            self._public_announcements.insert(0, entry)
            removed = self._public_announcements[PUBLIC_ANNOUNCEMENTS_MAX:]
            self._public_announcements = self._public_announcements[:PUBLIC_ANNOUNCEMENTS_MAX]
            try:
                self._save_public_announcements()
            except OSError as exc:
                self._public_announcements = previous
                if image_name:
                    self._remove_public_media(image_name)
                raise _action_error(f"No se pudo guardar el anuncio: {exc}", 500)
            for old in removed:
                if old.get("image"):
                    self._remove_public_media(old.get("image"))
        self.audit(user, "public.announcement.add", f"{(title or body)[:70]} tipo={type_id}{' fijado' if pinned else ''}")
        state = self.public_status_state()
        if bool(payload.get("sendToWebhook")):
            result = self._deliver_public_announcement_webhook(entry, image_bytes)
            state["webhookResult"] = result
            if result.get("sent"):
                self.audit(user, "public.announcement.webhook", f"{announcement_id} enviado")
            elif result.get("configured"):
                self.audit(user, "public.announcement.webhook", f"{announcement_id} error: {result.get('error')}")
        return state

    def set_public_announcement_pin(self, announcement_id, pinned, user="panel") -> dict:
        target = str(announcement_id or "").strip()
        if not target:
            raise _action_error("Anuncio inválido.", 400)
        with self._lock:
            entry = next((item for item in self._public_announcements if item.get("id") == target), None)
            if entry is None:
                raise _action_error("El anuncio no existe.", 404)
            previous = bool(entry.get("pinned"))
            entry["pinned"] = bool(pinned)
            entry["updatedAt"] = utc_now_iso()
            try:
                self._save_public_announcements()
            except OSError as exc:
                entry["pinned"] = previous
                raise _action_error(f"No se pudo guardar el anuncio: {exc}", 500)
        self.audit(user, "public.announcement.pin", f"{target} {'fijado' if pinned else 'desfijado'}")
        return self.public_status_state()

    def send_public_announcement_webhook(self, announcement_id, user="panel") -> dict:
        target = str(announcement_id or "").strip()
        if not target:
            raise _action_error("Anuncio inválido.", 400)
        with self._lock:
            entry = next((item for item in self._public_announcements if item.get("id") == target), None)
            entry_copy = copy.deepcopy(entry) if entry else None
        if entry_copy is None:
            raise _action_error("El anuncio no existe.", 404)
        image_bytes = None
        image_name = str(entry_copy.get("image") or "").strip()
        if image_name:
            found = self.public_media_path(image_name)
            if found:
                try:
                    with open(found[0], "rb") as handle:
                        image_bytes = handle.read()
                except OSError:
                    image_bytes = None
        result = self._deliver_public_announcement_webhook(entry_copy, image_bytes)
        if result.get("sent"):
            self.audit(user, "public.announcement.webhook", f"{target} enviado")
        elif result.get("configured"):
            self.audit(user, "public.announcement.webhook", f"{target} error: {result.get('error')}")
        state = self.public_status_state()
        state["webhookResult"] = result
        return state

    def delete_public_announcement(self, announcement_id, user="panel") -> dict:
        target = str(announcement_id or "").strip()
        if not target:
            raise _action_error("Anuncio inválido.", 400)
        removed_entry = None
        with self._lock:
            previous = copy.deepcopy(self._public_announcements)
            removed_entry = next((item for item in self._public_announcements if item.get("id") == target), None)
            remaining = [item for item in self._public_announcements if item.get("id") != target]
            if removed_entry is None:
                raise _action_error("El anuncio no existe.", 404)
            self._public_announcements = remaining
            try:
                self._save_public_announcements()
            except OSError as exc:
                self._public_announcements = previous
                raise _action_error(f"No se pudo guardar el anuncio: {exc}", 500)
            if removed_entry.get("image"):
                self._remove_public_media(removed_entry.get("image"))
        self.audit(user, "public.announcement.delete", target[:40])
        return self.public_status_state()

    def compose_state(self) -> dict:
        now = time.time()
        try:
            self._refresh_summary(now)
        except Exception:
            pass
        with self._lock:
            playtime = self.playtime_state(now)
            backups = self.backups_state()
            tasks = copy.deepcopy(self._scheduler.get("tasks") or [])
            alerts = sorted(copy.deepcopy(list(self._alerts.values())), key=lambda a: a.get("at") or "", reverse=True)
            audit = list(self._audit)[-80:][::-1]
            addons = copy.deepcopy(self._addons)
            server_update = copy.deepcopy(self._server_update)
            server_update["op"] = copy.deepcopy(self._server_update_op)
            profiles = copy.deepcopy(self._profiles)
            moderation = copy.deepcopy(self._moderation)
            map_state = copy.deepcopy(self._map)
            tools = copy.deepcopy(self._tools)
            stats = self.stats_state()
            settings = self.integrations_state()
            profile_op = copy.deepcopy(self._profile_op)
            summary = copy.deepcopy(self._summary)
        return {
            "playtime": playtime,
            "backups": backups,
            "scheduler": {"tasks": tasks},
            "stats": stats,
            "alerts": alerts,
            "moderation": moderation,
            "addons": addons,
            "serverUpdate": server_update,
            "profiles": profiles,
            "profileOp": profile_op,
            "map": map_state,
            "tools": tools,
            "configFiles": self.list_config_files(),
            "integrations": settings,
            "audit": audit,
            "summary": summary,
            "publicStatus": self.public_status_state(),
        }

    def handle_action(self, action: str, payload: dict) -> dict:
        action = str(action or "").strip().lower()
        payload = dict(payload or {})
        user = payload.pop("_user", None) or "panel"
        if action == "playtime_reset":
            return self.reset_playtime({**payload, "_user": user})
        if action == "backup_start":
            return self.start_backup(payload.get("label") or "manual", {**payload, "_user": user})
        if action == "backup_delete":
            return self.delete_backup(payload.get("name"), {**payload, "_user": user})
        if action == "backup_restore":
            return self.restore_backup(payload.get("name"), {**payload, "_user": user})
        if action == "scheduler_add":
            return self.add_scheduled_task(payload, user)
        if action == "scheduler_update":
            return self.update_scheduled_task(payload.get("id"), payload, user)
        if action == "scheduler_delete":
            return self.delete_scheduled_task(payload.get("id"), user)
        if action == "scheduler_run":
            return self.run_scheduled_task_now(payload.get("id"), user)
        if action == "player_moderate":
            return self.moderate_player(payload, user)
        if action == "addon_upload":
            return self.upload_addon(payload, user)
        if action == "addon_toggle":
            return self.toggle_addon(payload, user)
        if action == "addon_delete":
            return self.delete_addon(payload, user)
        if action == "addon_check_updates":
            return self.check_addon_updates(payload, user)
        if action == "addon_health":
            self.refresh_addons()
            with self._lock:
                return {"health": copy.deepcopy(self._addons.get("health") or {})}
        if action == "addon_update":
            return self.update_addon(payload, user)
        if action == "server_check_update":
            return self.check_server_update(payload, user)
        if action == "server_apply_update":
            return self.apply_server_update(payload, user)
        if action == "profile_save":
            return self.save_profile(payload, user)
        if action == "profile_delete":
            return self.delete_profile(payload.get("id"), user)
        if action == "profile_apply":
            return self.apply_profile(payload, user)
        if action == "map_refresh":
            return self.refresh_map(payload, user)
        if action == "tool_run":
            return self.run_tool(payload, user)
        if action == "config_read":
            return self.read_config_file(payload, user)
        if action == "config_write":
            return self.write_config_file(payload, user)
        if action == "integrations_update":
            return self.update_integrations(payload, user)
        if action == "alert_dismiss":
            return self.dismiss_alert(payload.get("id"), user)
        if action == "server_start":
            return self.start_primary_server(user)
        if action == "server_stop":
            return self.stop_primary_server(user, payload.get("reason") or "detención manual desde el panel")
        if action == "vacation_enable":
            return self.enable_vacation(payload, user)
        if action == "vacation_disable":
            return self.disable_vacation(payload, user)
        if action == "public_announcement_add":
            return self.add_public_announcement(payload, user)
        if action == "public_announcement_delete":
            return self.delete_public_announcement(payload.get("id"), user)
        if action == "public_announcement_pin":
            return self.set_public_announcement_pin(payload.get("id"), bool(payload.get("pinned")), user)
        if action == "public_announcement_webhook":
            return self.send_public_announcement_webhook(payload.get("id"), user)
        raise _action_error("Acción extra no reconocida.", 400)


def _action_error(message: str, status: int = 400):
    try:
        import server  # import diferido para usar la misma clase ActionError
        return server.ActionError(message, status)
    except Exception:
        return RuntimeError(message)
