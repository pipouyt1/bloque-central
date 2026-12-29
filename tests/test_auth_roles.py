"""Pruebas de cuentas múltiples y roles de Bloque Central.

Ejecutar desde la raíz del repositorio:
    python3 -m unittest discover -s tests -v
"""
from __future__ import annotations

import base64
import copy
import http.client
import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1] / "bloque-central" / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import server  # noqa: E402


class FakeExtras:
    def __init__(self):
        self.audit_entries = []
        self.actions = []
        self.public_announcements = []
        self.data_dir = ""

    def audit(self, user, action, detail=""):
        self.audit_entries.append((user, action, detail))

    def handle_action(self, action, payload):
        self.actions.append((action, dict(payload)))
        return {"action": action}

    def public_announcements_state(self):
        return copy.deepcopy(self.public_announcements)

    def _public_media_dir(self):
        return os.path.join(self.data_dir, "bloque-central", "public-media")

    def public_media_path(self, filename):
        return server.ExtrasManager.public_media_path(self, filename)


class FakeBridge:
    def __init__(self, data_dir=None, public_status_enabled=True):
        self.extras = FakeExtras()
        self.data_dir = data_dir or ""
        self.extras.data_dir = self.data_dir
        self.public_status_enabled = public_status_enabled
        self.state = {
            "server": {
                "state": "online", "name": "mc-server", "motd": "§aHola\n§bMundo",
                "address": "play.example:25565", "addressDefault": "play.example:25565",
                "addressCustom": False, "version": "Paper 1.21",
                "memory": 8.0, "ramUsed": 5.6, "cpu": 39, "uptimeSeconds": 90000,
                "maxPlayers": 20, "iconUrl": "api/server-icon?v=12345",
            },
            "world": {"name": "world", "difficulty": "normal", "weather": "clear", "time": "day", "clock": "07:00"},
            "worlds": {"activeId": "principal", "items": [{"id": "principal", "name": "Mundo Principal", "active": True}]},
            "instances": {
                "primary": {"name": "mc-server", "worldName": "Mundo Principal"},
                "items": [
                    {"id": "sec1", "name": "Creativo", "worldName": "Creativo", "running": True},
                    {"id": "sec2", "name": "Mods", "worldName": "Mods", "running": False},
                ],
            },
            "ram": {"ok": True, "totalGb": 16, "usedGb": 8},
            "players": [{"name": "Alex"}, {"name": "Steve"}],
            "extras": {
                "integrations": {
                    "webhookUrl": "https://discord.example/secret",
                    "telegramBotToken": "123:secret",
                    "telegramChatId": "999",
                    "discordBotToken": "discord-secret",
                    "discordChannelId": "555",
                    "curseforgeApiKey": "cf-secret",
                    "chatBridgeToken": "bridge-secret",
                    "backupRetention": 7,
                    "mapUrl": "http://map.local",
                },
                "audit": [{"ts": "2026-01-01T00:00:00Z", "user": "admin", "action": "panel.action", "detail": "/api/restart"}],
                "backups": {"items": []},
            },
            "configFiles": [{"name": "server.properties", "sizeBytes": 100, "modifiedAt": "2026-01-01T00:00:00Z"}],
        }

    def get_state(self):
        return copy.deepcopy(self.state)

    def set_server_address(self, raw):
        try:
            normalized = server.normalize_server_address(raw)
        except ValueError as exc:
            raise server.ActionError(str(exc), 400)
        default = self.state["server"].get("addressDefault") or ""
        self.state["server"]["address"] = normalized or default
        self.state["server"]["addressCustom"] = bool(normalized)
        return {"address": self.state["server"]["address"], "custom": bool(normalized), "defaultAddress": default}

    def action_set_time(self, preset):
        return {"preset": preset}

    def action_save_world(self):
        return {"saved": True}

    def action_set_difficulty(self, level):
        return {"level": level}

    def action_run_command(self, raw, allow_any=False):
        self.last_command = {"raw": raw, "allow_any": allow_any}
        return {"ok": True, "output": "ok", "allowAny": allow_any}


class PanelHttpMixin:
    def start_server(self, auth, bridge):
        self.auth = auth
        self.bridge = bridge
        self.httpd = server.BridgeHTTPServer(("127.0.0.1", 0), bridge, str(APP_DIR / "static"), auth=auth)
        self.httpd.handle_error = lambda *args: None  # el cliente de prueba cierra conexiones sin leer errores
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    def tearDown(self):
        if getattr(self, "httpd", None) is not None:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.thread.join(timeout=2)

    def request(self, method, path, payload=None, cookie=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {}
        body = None
        if payload is not None:
            body = json.dumps(payload)
            headers["Content-Type"] = "application/json"
        if cookie:
            headers["Cookie"] = cookie
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        headers_out = {k.lower(): v for k, v in resp.getheaders()}
        conn.close()
        try:
            data = json.loads(raw.decode("utf-8")) if raw else None
        except Exception:
            data = raw.decode("utf-8", "replace")
        return resp.status, data, headers_out

    def login(self, username, password, totp=""):
        status, data, headers = self.request(
            "POST", "/api/auth/login", {"username": username, "password": password, "totp": totp}
        )
        cookie = None
        set_cookie = headers.get("set-cookie") or ""
        if set_cookie.startswith(f"{server.AUTH_SESSION_COOKIE}="):
            cookie = set_cookie.split(";", 1)[0]
        return status, data, cookie


class AuthManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.auth = server.AuthManager(
            {"panel_auth_enabled": True, "panel_username": "admin", "panel_password": "admin-pass-123"},
            self.tmp.name,
        )

    def test_builtin_admin_and_role_permissions(self):
        admin = self.auth.authenticate("admin", "admin-pass-123")
        self.assertIsNotNone(admin)
        self.assertEqual(admin["role"], "admin")
        self.assertTrue(admin["builtin"])
        self.assertIn("users.manage", self.auth.permissions_of("admin"))
        mod = self.auth.create_user("mod1", "mod-pass-123", "moderator")
        self.assertEqual(mod["role"], "moderator")
        self.assertEqual(
            self.auth.permissions_of("mod1"),
            frozenset({"server.control", "players.manage", "content.manage", "audit.view"}),
        )
        self.assertFalse(self.auth.has_permission("mod1", "users.manage"))
        self.auth.create_user("view1", "view-pass-123", "viewer")
        self.assertEqual(self.auth.permissions_of("view1"), frozenset())

    def test_users_persist_and_login_is_case_insensitive(self):
        self.auth.create_user("ModUno", "mod-pass-123", "moderator")
        reloaded = server.AuthManager(
            {"panel_auth_enabled": True, "panel_username": "admin", "panel_password": "admin-pass-123"},
            self.tmp.name,
        )
        account = reloaded.authenticate("moduno", "mod-pass-123")
        self.assertIsNotNone(account)
        self.assertEqual(account["username"], "ModUno")
        self.assertEqual(account["role"], "moderator")

    def test_duplicate_and_invalid_users_rejected(self):
        self.auth.create_user("mod1", "mod-pass-123", "moderator")
        with self.assertRaises(ValueError):
            self.auth.create_user("MOD1", "mod-pass-123", "viewer")
        with self.assertRaises(ValueError):
            self.auth.create_user("admin", "mod-pass-123", "viewer")
        with self.assertRaises(ValueError):
            self.auth.create_user("x", "mod-pass-123", "viewer")
        with self.assertRaises(ValueError):
            self.auth.create_user("mod2", "corta", "viewer")
        with self.assertRaises(ValueError):
            self.auth.create_user("mod2", "mod-pass-123", "superadmin")

    def test_builtin_account_is_protected(self):
        with self.assertRaises(ValueError):
            self.auth.update_user("admin", role="viewer")
        with self.assertRaises(ValueError):
            self.auth.delete_user("admin", actor="admin")
        with self.assertRaises(ValueError):
            self.auth.change_password("admin", "admin-pass-123", "nueva-pass-123")

    def test_password_change_keeps_only_current_session(self):
        self.auth.create_user("mod1", "mod-pass-123", "moderator")
        keep = self.auth.create_session("mod1")
        other = self.auth.create_session("mod1")
        self.auth.change_password("mod1", "mod-pass-123", "new-pass-456", keep_token=keep)
        self.assertEqual(self.auth.session_user(keep), "mod1")
        self.assertIsNone(self.auth.session_user(other))
        self.assertIsNone(self.auth.authenticate("mod1", "mod-pass-123"))
        self.assertIsNotNone(self.auth.authenticate("mod1", "new-pass-456"))

    def test_update_password_revokes_sessions_and_role_change_is_immediate(self):
        self.auth.create_user("mod1", "mod-pass-123", "moderator")
        token = self.auth.create_session("mod1")
        self.assertEqual(self.auth.role_of("mod1"), "moderator")
        self.auth.update_user("mod1", role="viewer")
        self.assertEqual(self.auth.session_user(token), "mod1")
        self.assertEqual(self.auth.role_of("mod1"), "viewer")
        self.auth.update_user("mod1", password="reset-pass-789", keep_token=token)
        self.assertEqual(self.auth.session_user(token), "mod1")
        second = self.auth.create_session("mod1")
        self.auth.delete_user("mod1", actor="admin")
        self.assertIsNone(self.auth.session_user(token))
        self.assertIsNone(self.auth.session_user(second))

    def test_totp_is_per_account(self):
        self.auth.create_user("mod1", "mod-pass-123", "moderator")
        setup = self.auth.setup_totp("mod1")
        code = self.auth._totp_code_for(setup["secret"], int(time.time() // 30))
        self.auth.enable_totp(code, "mod1")
        self.assertTrue(self.auth.is_totp_enabled("mod1"))
        self.assertFalse(self.auth.is_totp_enabled("admin"))
        reloaded = server.AuthManager(
            {"panel_auth_enabled": True, "panel_username": "admin", "panel_password": "admin-pass-123"},
            self.tmp.name,
        )
        self.assertTrue(reloaded.is_totp_enabled("mod1"))
        self.assertFalse(reloaded.is_totp_enabled("admin"))
        self.assertTrue(reloaded.verify_totp(code, "mod1"))

    def test_filter_state_for_role_hides_secrets_and_admin_data(self):
        state = copy.deepcopy(FakeBridge().state)
        filtered = server.filter_state_for_role(state, server.AUTH_ROLE_PERMISSIONS["moderator"])
        self.assertNotIn("configFiles", filtered)
        # El moderador conserva la auditoría (audit.view) pero no los secretos.
        self.assertIn("audit", filtered["extras"])
        self.assertEqual(filtered["extras"]["integrations"]["webhookUrl"], "")
        self.assertEqual(filtered["extras"]["integrations"]["telegramBotToken"], "")
        self.assertEqual(filtered["extras"]["integrations"]["chatBridgeToken"], "")
        self.assertEqual(filtered["extras"]["integrations"]["backupRetention"], 7)
        viewer_state = server.filter_state_for_role(copy.deepcopy(FakeBridge().state), server.AUTH_ROLE_PERMISSIONS["viewer"])
        self.assertNotIn("audit", viewer_state["extras"])
        admin_state = server.filter_state_for_role(copy.deepcopy(FakeBridge().state), server.AUTH_ROLE_PERMISSIONS["admin"])
        self.assertEqual(admin_state["extras"]["integrations"]["webhookUrl"], "https://discord.example/secret")


class RolesHttpTests(PanelHttpMixin, unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        auth = server.AuthManager(
            {"panel_auth_enabled": True, "panel_username": "admin", "panel_password": "admin-pass-123"},
            self.tmp.name,
        )
        self.start_server(auth, FakeBridge())

    def test_full_roles_flow(self):
        status, data, admin_cookie = self.login("admin", "admin-pass-123")
        self.assertEqual(status, 200)
        self.assertEqual(data["role"], "admin")
        self.assertEqual(data["state"]["session"]["role"], "admin")
        self.assertEqual(len(data["state"]["users"]), 1)
        self.assertTrue(admin_cookie)

        # Crear moderador y lector
        status, data, _ = self.request(
            "POST", "/api/users/create", {"username": "mod1", "password": "mod-pass-123", "role": "moderator"}, admin_cookie
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(data["state"]["users"]), 2)
        status, _, _ = self.request(
            "POST", "/api/users/create", {"username": "view1", "password": "view-pass-123", "role": "viewer"}, admin_cookie
        )
        self.assertEqual(status, 200)

        # El moderador entra: sin usuarios ni secretos de integraciones
        status, data, mod_cookie = self.login("mod1", "mod-pass-123")
        self.assertEqual(status, 200)
        self.assertEqual(data["role"], "moderator")
        mod_state = data["state"]
        self.assertEqual(mod_state["session"]["role"], "moderator")
        self.assertNotIn("users", mod_state)
        self.assertNotIn("configFiles", mod_state)
        self.assertEqual(mod_state["extras"]["integrations"]["discordBotToken"], "")
        self.assertIn("audit", mod_state["extras"])

        # Moderador puede controlar el servidor y el contenido permitido
        status, data, _ = self.request("POST", "/api/action", {"type": "set_time", "preset": "night"}, mod_cookie)
        self.assertEqual(status, 200)
        self.assertEqual(data["result"], {"preset": "night"})
        status, data, _ = self.request("POST", "/api/extras/backup_start", {"label": "manual"}, mod_cookie)
        self.assertEqual(status, 200)
        self.assertEqual(self.bridge.extras.actions[-1][0], "backup_start")
        self.assertEqual(self.bridge.extras.actions[-1][1]["_user"], "mod1")

        # Moderador no puede tocar sistema, usuarios ni integraciones
        for method, path, payload in (
            ("POST", "/api/users/create", {"username": "x1", "password": "password-123", "role": "viewer"}),
            ("POST", "/api/extras/config_read", {"name": "server.properties"}),
            ("POST", "/api/extras/integrations_update", {"backupRetention": 3}),
            ("POST", "/api/extras/addon_upload", {}),
            ("POST", "/api/extras/backup_restore", {"name": "backup-1.zip"}),
        ):
            status, data, _ = self.request(method, path, payload, mod_cookie)
            self.assertEqual(status, 403, f"{path}: {data}")
            self.assertTrue(data.get("forbidden"))

        # El lector entra: solo lectura
        status, data, view_cookie = self.login("view1", "view-pass-123")
        self.assertEqual(status, 200)
        self.assertEqual(data["role"], "viewer")
        view_state = data["state"]
        self.assertEqual(view_state["session"]["permissions"], [])
        self.assertNotIn("audit", view_state["extras"])
        self.assertNotIn("users", view_state)
        self.assertNotIn("configFiles", view_state)

        # Lector no puede ejecutar nada
        for path, payload in (
            ("/api/action", {"type": "set_time", "preset": "day"}),
            ("/api/extras/backup_start", {"label": "manual"}),
            ("/api/extras/map_refresh", {}),
            ("/api/restart", {}),
            ("/api/instances/start", {"id": "x"}),
        ):
            status, data, _ = self.request("POST", path, payload, view_cookie)
            self.assertEqual(status, 403, f"{path}: {data}")
            self.assertTrue(data.get("forbidden"))
        # Pero sí puede leer estado y salud
        status, data, _ = self.request("GET", "/api/state", cookie=view_cookie)
        self.assertEqual(status, 200)
        self.assertEqual(data["session"]["role"], "viewer")
        status, data, _ = self.request("GET", "/api/health", cookie=view_cookie)
        self.assertEqual(status, 200)
        self.assertEqual(data["authRole"], "viewer")

        # El admin cambia el rol del moderador: su sesión abierta lo refleja al instante
        status, data, _ = self.request(
            "POST", "/api/users/update", {"username": "mod1", "role": "viewer"}, admin_cookie
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["user"]["role"], "viewer")
        status, data, _ = self.request("GET", "/api/state", cookie=mod_cookie)
        self.assertEqual(status, 200)
        self.assertEqual(data["session"]["role"], "viewer")
        status, data, _ = self.request("POST", "/api/action", {"type": "set_time", "preset": "day"}, mod_cookie)
        self.assertEqual(status, 403)

        # Eliminar usuario invalida su sesión
        status, _, _ = self.request("POST", "/api/users/delete", {"username": "view1"}, admin_cookie)
        self.assertEqual(status, 200)
        status, data, _ = self.request("GET", "/api/state", cookie=view_cookie)
        self.assertEqual(status, 401)

    def test_session_password_change_and_own_totp(self):
        status, _, admin_cookie = self.login("admin", "admin-pass-123")
        self.assertEqual(status, 200)
        self.request(
            "POST", "/api/users/create", {"username": "mod1", "password": "mod-pass-123", "role": "moderator"}, admin_cookie
        )
        status, _, mod_cookie = self.login("mod1", "mod-pass-123")
        self.assertEqual(status, 200)
        status, data, _ = self.request(
            "POST", "/api/auth/password", {"currentPassword": "mod-pass-123", "newPassword": "nueva-pass-456"}, mod_cookie
        )
        self.assertEqual(status, 200, data)
        # La sesión actual sigue viva, la contraseña antigua ya no sirve
        status, _, _ = self.request("GET", "/api/state", cookie=mod_cookie)
        self.assertEqual(status, 200)
        status, _, _ = self.login("mod1", "mod-pass-123")
        self.assertEqual(status, 401)
        status, _, new_cookie = self.login("mod1", "nueva-pass-456")
        self.assertEqual(status, 200)
        self.assertTrue(new_cookie)

        # La cuenta principal no cambia su contraseña desde el panel
        status, data, _ = self.request(
            "POST", "/api/auth/password", {"currentPassword": "admin-pass-123", "newPassword": "otra-pass-123"}, admin_cookie
        )
        self.assertEqual(status, 400)
        self.assertIn("panel_password", data["error"])

        # 2FA propio para cuenta local: activar y usarlo en el login
        status, data, _ = self.request("POST", "/api/auth/totp/setup", {}, new_cookie)
        self.assertEqual(status, 200)
        secret = data["result"]["secret"]
        code = self.auth._totp_code_for(secret, int(time.time() // 30))
        status, data, _ = self.request("POST", "/api/auth/totp/enable", {"code": code}, new_cookie)
        self.assertEqual(status, 200, data)
        self.assertTrue(data["state"]["session"]["totpEnabled"])
        status, data, _ = self.login("mod1", "nueva-pass-456")
        self.assertEqual(status, 401)
        self.assertTrue(data.get("totpRequired"))
        status, data, _ = self.login("mod1", "nueva-pass-456", totp=code)
        self.assertEqual(status, 200)
        self.assertEqual(data["user"], "mod1")

    def test_console_arbitrary_commands_only_for_admin(self):
        status, _, admin_cookie = self.login("admin", "admin-pass-123")
        self.assertEqual(status, 200)
        status, data, _ = self.request(
            "POST", "/api/action", {"type": "run_command", "command": "gamemode creative Alex"}, admin_cookie
        )
        self.assertEqual(status, 200, data)
        self.assertTrue(data["result"]["allowAny"])
        self.assertEqual(self.bridge.last_command, {"raw": "gamemode creative Alex", "allow_any": True})

        self.request("POST", "/api/users/create", {"username": "mod1", "password": "mod-pass-123", "role": "moderator"}, admin_cookie)
        status, _, mod_cookie = self.login("mod1", "mod-pass-123")
        self.assertEqual(status, 200)
        status, data, _ = self.request(
            "POST", "/api/action", {"type": "run_command", "command": "gamemode creative Alex"}, mod_cookie
        )
        self.assertEqual(status, 200, data)
        self.assertFalse(data["result"]["allowAny"])
        self.assertEqual(self.bridge.last_command, {"raw": "gamemode creative Alex", "allow_any": False})

        self.request("POST", "/api/users/create", {"username": "view1", "password": "view-pass-123", "role": "viewer"}, admin_cookie)
        status, _, view_cookie = self.login("view1", "view-pass-123")
        self.assertEqual(status, 200)
        status, data, _ = self.request(
            "POST", "/api/action", {"type": "run_command", "command": "list"}, view_cookie
        )
        self.assertEqual(status, 403)
        self.assertTrue(data.get("forbidden"))

    def test_admin_user_management_validations(self):
        status, _, admin_cookie = self.login("admin", "admin-pass-123")
        self.assertEqual(status, 200)
        # No se puede editar ni eliminar la cuenta principal
        status, data, _ = self.request(
            "POST", "/api/users/update", {"username": "admin", "role": "viewer"}, admin_cookie
        )
        self.assertEqual(status, 400)
        status, data, _ = self.request("POST", "/api/users/delete", {"username": "admin"}, admin_cookie)
        self.assertEqual(status, 400)
        # Restablecer contraseña de un usuario local cierra sus sesiones
        self.request(
            "POST", "/api/users/create", {"username": "mod1", "password": "mod-pass-123", "role": "moderator"}, admin_cookie
        )
        status, _, mod_cookie = self.login("mod1", "mod-pass-123")
        self.assertEqual(status, 200)
        status, data, _ = self.request(
            "POST", "/api/users/update", {"username": "mod1", "password": "reset-pass-789"}, admin_cookie
        )
        self.assertEqual(status, 200, data)
        status, _, _ = self.request("GET", "/api/state", cookie=mod_cookie)
        self.assertEqual(status, 401)
        status, _, _ = self.login("mod1", "reset-pass-789")
        self.assertEqual(status, 200)
        # La auditoría registra quién gestionó usuarios
        actions = [(u, a) for (u, a, _d) in self.bridge.extras.audit_entries]
        self.assertIn(("admin", "users.create"), actions)
        self.assertIn(("admin", "users.update"), actions)


class PublicStatusBuilderTests(unittest.TestCase):
    def test_public_status_is_sanitized_and_complete(self):
        bridge = FakeBridge()
        announcements = [
            {"id": "a1", "title": "Mantenimiento", "body": "El viernes a las 22:00", "createdAt": "2026-12-26T10:00:00Z", "imagePath": "api/public/announcement-image/ann-a1.png"},
            {"id": "a2", "title": "Malicioso", "body": "No debe colarse", "imagePath": "https://evil.example/x.png"},
        ]
        status = server.build_public_status(bridge.state, announcements)

        self.assertEqual(status["server"]["online"], True)
        self.assertEqual(status["server"]["motd"], "Hola\nMundo")
        self.assertEqual(status["server"]["address"], "play.example:25565")
        self.assertEqual(status["server"]["iconPath"], "api/public/icon?v=12345")
        self.assertEqual(status["metrics"]["uptimeSeconds"], 90000)
        self.assertEqual(status["metrics"]["ramPercent"], 70.0)
        self.assertEqual(status["metrics"]["cpuPercent"], 39.0)
        self.assertEqual(status["metrics"]["playersOnline"], 2)
        self.assertEqual(status["metrics"]["playersMax"], 20)
        self.assertEqual(status["metrics"]["instancesOnline"], 2)
        self.assertEqual(status["metrics"]["instancesTotal"], 3)
        self.assertEqual(status["world"]["name"], "Mundo Principal")
        self.assertEqual(status["players"], ["Alex", "Steve"])
        self.assertEqual([i["name"] for i in status["instances"]], ["mc-server", "Creativo", "Mods"])
        self.assertEqual(status["announcements"][0]["title"], "Mantenimiento")
        self.assertEqual(status["announcements"][0]["imagePath"], "api/public/announcement-image/ann-a1.png")
        self.assertIsNone(status["announcements"][1]["imagePath"])

        serialized = json.dumps(status, ensure_ascii=False)
        for forbidden in (
            "webhook", "discord-secret", "telegram", "curseforge", "chatBridgeToken",
            "audit", "configFiles", "logs", "backups", "server.properties", "server-icon.png",
        ):
            self.assertNotIn(forbidden, serialized)

    def test_public_status_offline(self):
        bridge = FakeBridge()
        bridge.state["server"]["state"] = "offline"
        status = server.build_public_status(bridge.state)
        self.assertFalse(status["server"]["online"])
        self.assertEqual(status["metrics"]["uptimeSeconds"], 0)
        self.assertIsNone(status["metrics"]["ramPercent"])
        self.assertIsNone(status["metrics"]["cpuPercent"])
        self.assertEqual(status["metrics"]["playersOnline"], 0)
        self.assertEqual(status["players"], [])
        self.assertEqual(status["metrics"]["instancesOnline"], 1)  # solo la secundaria en marcha
        self.assertEqual(status["metrics"]["instancesTotal"], 3)

    def test_public_announcement_storage_and_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            obj = object.__new__(server.ExtrasManager)
            obj.data_dir = tmp
            obj._lock = threading.RLock()
            obj._public_announcements = []
            obj._audit = deque(maxlen=250)
            obj.bridge = types.SimpleNamespace(public_status_enabled=True)

            state = obj.add_public_announcement({"title": "  Mantenimiento\nviernes  ", "body": "Hola\r\nmundo"}, user="admin")
            self.assertEqual(len(state["announcements"]), 1)
            item = state["announcements"][0]
            self.assertEqual(item["title"], "Mantenimiento viernes")
            self.assertEqual(item["body"], "Hola\nmundo")
            self.assertTrue(os.path.isfile(os.path.join(tmp, "bloque-central", "public-announcements.json")))

            reloaded = object.__new__(server.ExtrasManager)
            reloaded.data_dir = tmp
            reloaded._public_announcements = reloaded._load_public_announcements()
            self.assertEqual(reloaded._public_announcements[0]["body"], "Hola\nmundo")

            with self.assertRaises(Exception):
                obj.add_public_announcement({"title": "Sin texto", "body": "   "}, user="admin")
            with self.assertRaises(Exception):
                obj.add_public_announcement({"title": "x" * 81, "body": "ok"}, user="admin")
            with self.assertRaises(Exception):
                obj.add_public_announcement({"title": "ok", "body": "x" * 801}, user="admin")

            state = obj.delete_public_announcement(item["id"], user="admin")
            self.assertEqual(state["announcements"], [])
            with self.assertRaises(Exception):
                obj.delete_public_announcement("no-existe", user="admin")

    def test_public_announcement_image_upload_and_delete(self):
        import base64
        png = b"\x89PNG\r\n\x1a\n" + b"fake-png-data"
        data_url = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
        alt = base64.b64encode(b"GIF89a" + b"fake-gif").decode("ascii")
        with tempfile.TemporaryDirectory() as tmp:
            obj = object.__new__(server.ExtrasManager)
            obj.data_dir = tmp
            obj._lock = threading.RLock()
            obj._public_announcements = []
            obj._audit = deque(maxlen=250)
            obj.bridge = types.SimpleNamespace(public_status_enabled=True)

            state = obj.add_public_announcement({"title": "Con foto", "body": "Mira esto", "imageBase64": data_url}, user="mod1")
            item = state["announcements"][0]
            self.assertTrue(item["imagePath"].startswith("api/public/announcement-image/ann-"))
            self.assertTrue(item["imagePath"].endswith(".png"))
            filename = item["imagePath"].rsplit("/", 1)[1]
            full = os.path.join(tmp, "bloque-central", "public-media", filename)
            self.assertTrue(os.path.isfile(full))
            with open(full, "rb") as handle:
                self.assertEqual(handle.read(), png)
            found = obj.public_media_path(filename)
            self.assertIsNotNone(found)
            self.assertEqual(found[1], "image/png")
            self.assertIsNone(obj.public_media_path("../users.json"))
            self.assertIsNone(obj.public_media_path("no-existe.png"))

            second = obj.add_public_announcement({"title": "GIF", "body": "Otro", "imageBase64": alt}, user="mod1")
            gif_filename = second["announcements"][0]["imagePath"].rsplit("/", 1)[1]
            self.assertTrue(gif_filename.endswith(".gif"))
            self.assertTrue(os.path.isfile(os.path.join(tmp, "bloque-central", "public-media", gif_filename)))

            with self.assertRaises(Exception):
                obj.add_public_announcement({"title": "Malo", "body": "x", "imageBase64": base64.b64encode(b"<html>no</html>").decode()}, user="mod1")
            with self.assertRaises(Exception):
                obj.add_public_announcement({"title": "Malo", "body": "x", "imageBase64": "data:image/png;base64,@@@@"}, user="mod1")

            obj.delete_public_announcement(item["id"], user="mod1")
            self.assertFalse(os.path.isfile(full))


class _WebhookCaptureHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        self.server.captured.append({"path": self.path, "headers": dict(self.headers), "body": body})
        self.send_response(204)
        self.end_headers()

    def log_message(self, fmt, *args):
        pass


class PublicAnnouncementWebhookTests(unittest.TestCase):
    def start_capture(self):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), _WebhookCaptureHandler)
        httpd.captured = []
        thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        return httpd, f"http://127.0.0.1:{httpd.server_address[1]}/hook"

    def make_extras(self, tmp, webhook_url=""):
        obj = object.__new__(server.ExtrasManager)
        obj.data_dir = tmp
        obj._lock = threading.RLock()
        obj._public_announcements = []
        obj._audit = deque(maxlen=250)
        obj._settings = {"webhookUrl": webhook_url}
        obj.bridge = types.SimpleNamespace(public_status_enabled=True)
        return obj

    def test_types_pin_order_and_persistence(self):
        with tempfile.TemporaryDirectory() as tmp:
            obj = self.make_extras(tmp)
            state = obj.add_public_announcement(
                {"title": "Aviso importante", "body": "Texto", "type": "warning", "pinned": True},
                user="mod1",
            )
            first = state["announcements"][0]
            self.assertEqual(first["type"], "warning")
            self.assertEqual(first["typeLabel"], "Advertencia")
            self.assertTrue(first["pinned"])
            self.assertFalse(state["webhookConfigured"])

            state = obj.add_public_announcement({"title": "Normal", "body": "Otro texto"}, user="mod1")
            self.assertEqual([a["title"] for a in state["announcements"]], ["Aviso importante", "Normal"])
            normal = next(a for a in state["announcements"] if a["title"] == "Normal")
            self.assertEqual(normal["type"], "announcement")
            self.assertEqual(normal["typeLabel"], "Anuncio")
            self.assertFalse(normal["pinned"])

            state = obj.set_public_announcement_pin(normal["id"], True, user="mod1")
            self.assertTrue(all(a["pinned"] for a in state["announcements"]))
            self.assertEqual([a["title"] for a in state["announcements"]], ["Normal", "Aviso importante"])
            state = obj.set_public_announcement_pin(normal["id"], False, user="mod1")
            self.assertEqual(state["announcements"][0]["title"], "Aviso importante")

            reloaded = self.make_extras(tmp)
            reloaded._public_announcements = reloaded._load_public_announcements()
            views = reloaded.public_announcements_state()
            self.assertEqual(views[0]["type"], "warning")
            self.assertTrue(views[0]["pinned"])
            self.assertEqual(views[1]["type"], "announcement")
            self.assertFalse(views[1]["pinned"])

            with self.assertRaises(Exception):
                obj.add_public_announcement({"title": "Malo", "body": "x", "type": "inventado"}, user="mod1")

    def test_webhook_generic_sends_markdown_and_image(self):
        httpd, url = self.start_capture()
        png = b"\x89PNG\r\n\x1a\n" + b"fake-image"
        data_url = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
        with tempfile.TemporaryDirectory() as tmp:
            obj = self.make_extras(tmp, webhook_url=url)
            state = obj.add_public_announcement(
                {
                    "title": "Mantenimiento", "body": "El viernes a las 22:00",
                    "type": "maintenance", "pinned": True, "sendToWebhook": True,
                    "imageBase64": data_url,
                },
                user="admin",
            )
            result = state["webhookResult"]
            self.assertTrue(result["sent"], result)
            self.assertEqual(result["configured"], True)
            self.assertEqual(len(httpd.captured), 1)
            payload = json.loads(httpd.captured[0]["body"].decode("utf-8"))
            self.assertEqual(payload["title"], "Mantenimiento")
            self.assertEqual(payload["type"], "maintenance")
            self.assertEqual(payload["typeLabel"], "Mantenimiento programado")
            self.assertTrue(payload["pinned"])
            self.assertEqual(payload["content"], "# Mantenimiento\n**Mantenimiento programado**\n\nEl viernes a las 22:00")
            self.assertTrue(payload["content"].startswith("# Mantenimiento"))
            self.assertTrue(payload["imageBase64"].startswith("data:image/png;base64,"))
            self.assertEqual(payload["imageFilename"], "ann-" + state["announcements"][0]["id"] + ".png")

            state = obj.add_public_announcement(
                {"title": "Solo título", "body": "Hola", "type": "announcement", "sendToWebhook": True},
                user="admin",
            )
            self.assertTrue(state["webhookResult"]["sent"])
            payload = json.loads(httpd.captured[1]["body"].decode("utf-8"))
            self.assertEqual(payload["content"], "# Solo título\n\nHola")
            self.assertNotIn("imageBase64", payload)

            # Reenviar un anuncio existente desde el panel
            announcement_id = state["announcements"][0]["id"]
            resent = obj.send_public_announcement_webhook(announcement_id, user="admin")
            self.assertTrue(resent["webhookResult"]["sent"])
            self.assertEqual(len(httpd.captured), 3)

    def test_webhook_not_configured_does_not_break_announcement(self):
        with tempfile.TemporaryDirectory() as tmp:
            obj = self.make_extras(tmp, webhook_url="")
            state = obj.add_public_announcement(
                {"title": "Sin webhook", "body": "Texto", "sendToWebhook": True}, user="admin"
            )
            self.assertEqual(len(state["announcements"]), 1)
            self.assertFalse(state["webhookResult"]["sent"])
            self.assertFalse(state["webhookResult"]["configured"])
            self.assertTrue(state["webhookResult"]["skipped"])

    def test_discord_webhook_multipart_with_image(self):
        httpd, url = self.start_capture()
        with tempfile.TemporaryDirectory() as tmp:
            obj = self.make_extras(tmp)
            png = b"\x89PNG\r\n\x1a\n" + b"discord-image"
            obj._post_discord_webhook(url, "# Título\n\nTexto normal", png, "ann-test.png", "image/png")
            self.assertEqual(len(httpd.captured), 1)
            captured = httpd.captured[0]
            ctype = captured["headers"].get("Content-Type", "")
            self.assertTrue(ctype.startswith("multipart/form-data; boundary="))
            body = captured["body"]
            self.assertIn(b'name="payload_json"', body)
            self.assertIn("# Título\\n\\nTexto normal".encode("utf-8"), body)
            self.assertIn(b"attachment://ann-test.png", body)
            self.assertIn(b'name="files[0]"; filename="ann-test.png"', body)
            self.assertIn(png, body)

            # Sin imagen: JSON simple con content Markdown
            obj._post_discord_webhook(url, "# Solo texto\n\nHola", None)
            payload = json.loads(httpd.captured[1]["body"].decode("utf-8"))
            self.assertEqual(payload, {"content": "# Solo texto\n\nHola"})


class ConsoleCommandTests(unittest.TestCase):
    def make_bridge(self):
        bridge = object.__new__(server.MinecraftBridge)
        bridge._action_lock = threading.RLock()
        bridge._state_lock = threading.RLock()
        bridge._server_cache = {"state": "online"}
        bridge._restart = None
        bridge._world_op = None
        bridge._profile_op = None
        bridge._soft_op = None
        bridge._action_logs = deque(maxlen=50)
        bridge._world_query_ts = time.time()
        bridge.commands = []
        bridge.refresh_calls = []

        def fake_rcon(command, timeout=8.0):
            bridge.commands.append(command)
            if command in ("stop", "restart"):
                return None
            return f"out:{command}"

        def fake_refresh(force_files=False):
            bridge.refresh_calls.append(force_files)

        bridge._rcon_safe = fake_rcon
        bridge._refresh_after_action = fake_refresh
        return bridge

    def test_admin_can_run_any_command(self):
        bridge = self.make_bridge()
        result = bridge.action_run_command("gamemode creative Alex", allow_any=True)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["output"], "out:gamemode creative Alex")
        self.assertEqual(bridge.commands[-1], "gamemode creative Alex")
        self.assertTrue(bridge.refresh_calls[-1])  # refresca también archivos (ops/whitelist)

        # Formas de comandos conocidos fuera de la allowlist también pasan para admin.
        for command in ("time set 1000", "save-all flush", "whitelist list", "ban Alex", "give Alex diamond 1"):
            result = bridge.action_run_command(command, allow_any=True)
            self.assertTrue(result["ok"], f"{command}: {result}")
            self.assertEqual(result["output"], f"out:{command}")
            self.assertEqual(bridge.commands[-1], command)

    def test_non_admin_is_limited_to_allowlist(self):
        bridge = self.make_bridge()
        result = bridge.action_run_command("gamemode creative Alex", allow_any=False)
        self.assertFalse(result["ok"])
        self.assertIn("Comando no permitido", result["error"])
        self.assertEqual(bridge.commands, [])

        result = bridge.action_run_command("list", allow_any=False)
        self.assertTrue(result["ok"], result)
        self.assertEqual(bridge.commands, ["list"])

        result = bridge.action_run_command("say Hola a todos", allow_any=False)
        self.assertTrue(result["ok"], result)

    def test_admin_stop_command_closing_rcon(self):
        bridge = self.make_bridge()
        result = bridge.action_run_command("stop", allow_any=True)
        self.assertTrue(result["ok"], result)
        self.assertIn("deteniendo", result["output"])
        self.assertEqual(bridge.commands, ["stop"])

    def test_admin_command_too_long(self):
        bridge = self.make_bridge()
        result = bridge.action_run_command("give Alex diamond " + "x" * 4000, allow_any=True)
        self.assertFalse(result["ok"])
        self.assertIn("demasiado largo", result["error"])
        self.assertEqual(bridge.commands, [])


class ServerAddressTests(unittest.TestCase):
    def test_normalize_server_address(self):
        self.assertEqual(server.normalize_server_address("192.168.1.100:25565"), "192.168.1.100:25565")
        self.assertEqual(server.normalize_server_address("  play.example.com:25565  "), "play.example.com:25565")
        self.assertEqual(server.normalize_server_address("localhost"), "localhost")
        self.assertEqual(server.normalize_server_address("10.0.0.5"), "10.0.0.5")
        self.assertEqual(server.normalize_server_address("[::1]:25565"), "[::1]:25565")
        self.assertEqual(server.normalize_server_address("::1"), "::1")
        self.assertEqual(server.normalize_server_address("   "), "")
        for bad in (
            "http://192.168.1.10:25565", "192.168.1.10:99999", "192.168.1.10:abc",
            "con espacios:25565", "192.168.1.10:0", "host/roto", "[::1", "host:1:2",
        ):
            with self.assertRaises(ValueError, msg=bad):
                server.normalize_server_address(bad)

    def test_bridge_set_server_address_persists_and_resets(self):
        with tempfile.TemporaryDirectory() as tmp:
            options = {
                "container_name": "mc-server", "server_address": "10.0.0.1:25565",
                "max_log_lines": 200, "data_dir": tmp, "watchdog_enabled": True,
                "ha_reserve_gb": 2.0, "watchdog_critical_gb": 1.0, "public_status_enabled": True,
            }
            bridge = server.MinecraftBridge.__new__(server.MinecraftBridge)
            # Inicializamos solo lo necesario para la dirección visible.
            bridge.data_dir = tmp
            bridge._configured_address = "10.0.0.1:25565"
            bridge.address = bridge._configured_address
            bridge._display_address_custom = False
            bridge._state_lock = threading.RLock()
            bridge._action_logs = deque(maxlen=10)
            bridge._server_cache = {"address": bridge.address, "addressDefault": bridge._configured_address, "addressCustom": False}
            bridge._stop_event = threading.Event()
            bridge._load_display_address()
            result = bridge.set_server_address("mi-servidor.example:25565")
            self.assertEqual(result["address"], "mi-servidor.example:25565")
            self.assertTrue(result["custom"])
            self.assertTrue(os.path.isfile(os.path.join(tmp, "bloque-central", "server-settings.json")))
            self.assertEqual(bridge._server_cache["address"], "mi-servidor.example:25565")

            reloaded = server.MinecraftBridge.__new__(server.MinecraftBridge)
            reloaded.data_dir = tmp
            reloaded._configured_address = "10.0.0.1:25565"
            reloaded.address = reloaded._configured_address
            reloaded._display_address_custom = False
            reloaded._load_display_address()
            self.assertEqual(reloaded.address, "mi-servidor.example:25565")
            self.assertTrue(reloaded._display_address_custom)

            with self.assertRaises(server.ActionError):
                bridge.set_server_address("bad address")
            result = bridge.set_server_address("")
            self.assertEqual(result["address"], "10.0.0.1:25565")
            self.assertFalse(result["custom"])
            self.assertFalse(os.path.exists(os.path.join(tmp, "bloque-central", "server-settings.json")))


class PublicStatusHttpTests(PanelHttpMixin, unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        with open(os.path.join(self.tmp.name, server.SERVER_ICON_FILENAME), "wb") as handle:
            handle.write(b"\x89PNG\r\n\x1a\nfake-icon")
        auth = server.AuthManager(
            {"panel_auth_enabled": True, "panel_username": "admin", "panel_password": "admin-pass-123"},
            self.tmp.name,
        )
        self.start_server(auth, FakeBridge(data_dir=self.tmp.name))

    def test_public_endpoints_do_not_require_login(self):
        self.bridge.extras.public_announcements = [
            {"id": "a1", "title": "Torneo", "body": "Este sábado", "createdAt": "2026-12-26T10:00:00Z"}
        ]
        status, data, _ = self.request("GET", "/api/public/status")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["status"]["server"]["online"], True)
        self.assertEqual(data["status"]["announcements"][0]["title"], "Torneo")
        self.assertEqual(data["status"]["metrics"]["ramPercent"], 70.0)
        self.assertNotIn("discord-secret", json.dumps(data))
        self.assertNotIn("configFiles", json.dumps(data))

        for path in ("/status", "/status/", "/estado", "/public"):
            status, body, headers = self.request("GET", path)
            self.assertEqual(status, 200, path)
            self.assertIn("text/html", headers.get("content-type", ""))
            self.assertIn("Bloque Central", body)
            self.assertIn("api/public/status", body)

        status, body, headers = self.request("GET", "/api/public/icon")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("content-type"), "image/png")
        self.assertIn("fake-icon", body)

        # El panel privado sigue protegido.
        status, data, _ = self.request("GET", "/api/state")
        self.assertEqual(status, 401)
        status, data, _ = self.request("POST", "/api/action", {"type": "set_time", "preset": "day"})
        self.assertEqual(status, 401)

    def test_public_announcement_image_and_server_address(self):
        media_dir = os.path.join(self.tmp.name, "bloque-central", "public-media")
        os.makedirs(media_dir, exist_ok=True)
        with open(os.path.join(media_dir, "ann-test.png"), "wb") as handle:
            handle.write(b"\x89PNG\r\n\x1a\nimagen-publica")
        status, body, headers = self.request("GET", "/api/public/announcement-image/ann-test.png")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("content-type"), "image/png")
        self.assertIn("imagen-publica", body)
        status, data, _ = self.request("GET", "/api/public/announcement-image/..%2Fusers.json")
        self.assertEqual(status, 404)

        status, _, admin_cookie = self.login("admin", "admin-pass-123")
        self.assertEqual(status, 200)
        status, data, _ = self.request("POST", "/api/server/address", {"address": "nuevo.example:25566"}, admin_cookie)
        self.assertEqual(status, 200, data)
        self.assertEqual(data["result"]["address"], "nuevo.example:25566")
        self.assertEqual(data["state"]["server"]["address"], "nuevo.example:25566")
        status, data, _ = self.request("GET", "/api/public/status")
        self.assertEqual(data["status"]["server"]["address"], "nuevo.example:25566")

        status, data, _ = self.request("POST", "/api/server/address", {"address": "http://malo"}, admin_cookie)
        self.assertEqual(status, 400)
        status, data, _ = self.request("POST", "/api/server/address", {"address": ""}, admin_cookie)
        self.assertEqual(status, 200, data)
        self.assertEqual(data["result"]["address"], "play.example:25565")
        self.assertFalse(data["result"]["custom"])

        self.request("POST", "/api/users/create", {"username": "view1", "password": "view-pass-123", "role": "viewer"}, admin_cookie)
        status, _, view_cookie = self.login("view1", "view-pass-123")
        self.assertEqual(status, 200)
        status, data, _ = self.request("POST", "/api/server/address", {"address": "otro.example:25565"}, view_cookie)
        self.assertEqual(status, 403)

    def test_public_status_can_be_disabled(self):
        self.bridge.public_status_enabled = False
        for path in ("/api/public/status", "/api/public/icon", "/api/public/announcement-image/ann-test.png", "/status", "/estado", "/public"):
            status, data, _ = self.request("GET", path)
            self.assertEqual(status, 404, path)
            self.assertFalse(data.get("ok"))

    def test_announcement_actions_follow_roles(self):
        status, data, admin_cookie = self.login("admin", "admin-pass-123")
        self.assertEqual(status, 200)
        self.request("POST", "/api/users/create", {"username": "mod1", "password": "mod-pass-123", "role": "moderator"}, admin_cookie)
        self.request("POST", "/api/users/create", {"username": "view1", "password": "view-pass-123", "role": "viewer"}, admin_cookie)
        status, _, mod_cookie = self.login("mod1", "mod-pass-123")
        self.assertEqual(status, 200)
        status, _, view_cookie = self.login("view1", "view-pass-123")
        self.assertEqual(status, 200)

        status, data, _ = self.request("POST", "/api/extras/public_announcement_add", {"title": "Aviso", "body": "Hola"}, mod_cookie)
        self.assertEqual(status, 200, data)
        self.assertEqual(self.bridge.extras.actions[-1][0], "public_announcement_add")
        status, data, _ = self.request("POST", "/api/extras/public_announcement_delete", {"id": "a1"}, mod_cookie)
        self.assertEqual(status, 200, data)
        status, data, _ = self.request("POST", "/api/extras/public_announcement_add", {"title": "Aviso", "body": "Hola"}, view_cookie)
        self.assertEqual(status, 403)
        self.assertTrue(data.get("forbidden"))


if __name__ == "__main__":
    unittest.main()
