#!/usr/bin/env python3
"""Pasarela mínima de mantenimiento para Bloque Central.

Se ejecuta en un contenedor pequeño (python:3.12-alpine) en red del host
mientras el servidor principal está en Apagado Suave:

- Escucha en el mismo puerto que el servidor principal (por defecto 25565).
- Si la conexión es un ping de la lista de servidores, responde con el
  mensaje (2 líneas con colores §) y el icono de mantenimiento editables.
- Si la conexión es un intento de entrar a jugar, reenvía el TCP en bruto al
  servidor de espera (por defecto 127.0.0.1:25566). El login, la autenticación,
  el cifrado y los mods los sigue gestionando el servidor de espera.

Solo usa la biblioteca estándar de Python. Lee config.json en cada conexión,
así que los cambios de mensaje/icono se aplican sin reiniciar el contenedor.
"""
from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")
DRAIN_FLAG = os.path.join(BASE_DIR, "drain.flag")
DRAINED_FLAG = os.path.join(BASE_DIR, "drained.flag")

_active_lock = threading.Lock()
_active_clients = 0

COLOR_CODES = {
    "0": "black", "1": "dark_blue", "2": "dark_green", "3": "dark_aqua",
    "4": "dark_red", "5": "dark_purple", "6": "gold", "7": "gray",
    "8": "dark_gray", "9": "blue", "a": "green", "b": "aqua",
    "c": "red", "d": "light_purple", "e": "yellow", "f": "white",
}
FORMAT_CODES = {
    "k": "obfuscated", "l": "bold", "m": "strikethrough",
    "n": "underlined", "o": "italic",
}


def read_config() -> dict:
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def legacy_component(text: str) -> dict:
    """Convierte texto con códigos § de Minecraft en un componente JSON."""
    style: dict = {}
    extra: list[dict] = []
    buf: list[str] = []

    def flush() -> None:
        if buf:
            part = {"text": "".join(buf)}
            part.update(style)
            extra.append(part)
            buf.clear()

    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "§" and i + 1 < len(text):
            code = text[i + 1].lower()
            if code in COLOR_CODES:
                flush()
                style = {"color": COLOR_CODES[code]}
            elif code in FORMAT_CODES:
                flush()
                style = dict(style)
                style[FORMAT_CODES[code]] = True
            elif code == "r":
                flush()
                style = {}
            i += 2
            continue
        buf.append(ch)
        i += 1
    flush()
    if not extra:
        return {"text": ""}
    if len(extra) == 1 and len(extra[0]) == 1:
        return {"text": extra[0]["text"]}
    return {"text": "", "extra": extra}


def build_status(config: dict, protocol_version) -> dict:
    line1 = str(config.get("message1") or "§c§lMANTENIMIENTO")
    line2 = str(config.get("message2") or "")
    text = line1 + (("\n" + line2) if line2 else "")
    version_name = str(config.get("versionName") or "Mantenimiento")
    try:
        protocol = int(protocol_version)
    except (TypeError, ValueError):
        protocol = 0
    sample_name = str(config.get("sampleName") or "§7Mantenimiento")
    status = {
        "version": {"name": version_name, "protocol": protocol},
        "players": {
            "max": 20,
            "online": 0,
            "sample": [{"name": sample_name, "id": "00000000-0000-0000-0000-000000000000"}],
        },
        "description": legacy_component(text),
        "enforcesSecureChat": False,
    }
    icon = config.get("iconBase64")
    if isinstance(icon, str) and icon.strip():
        status["favicon"] = "data:image/png;base64," + icon.strip()
    return status


# ---------------------------------------------------------------------------
# Protocolo Minecraft (solo lo imprescindible: handshake, status y login TCP)
# ---------------------------------------------------------------------------
def encode_varint(value: int) -> bytes:
    value = int(value)
    if value < 0:
        value &= 0xFFFFFFFF
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            break
    return bytes(out)


def decode_varint_bytes(data: bytes, offset: int = 0) -> tuple[int, int]:
    value = 0
    shift = 0
    for _ in range(5):
        if offset >= len(data):
            raise ValueError("VarInt incompleto")
        byte = data[offset]
        offset += 1
        value |= (byte & 0x7F) << shift
        if not (byte & 0x80):
            return value, offset
        shift += 7
    raise ValueError("VarInt demasiado largo")


def read_exact(sock: socket.socket, count: int) -> bytes:
    chunks = []
    remaining = count
    while remaining > 0:
        chunk = sock.recv(remaining)
        if not chunk:
            raise EOFError("Conexión cerrada")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def read_varint_sock(sock: socket.socket) -> tuple[int, bytes]:
    value = 0
    shift = 0
    raw = bytearray()
    for _ in range(5):
        byte = read_exact(sock, 1)[0]
        raw.append(byte)
        value |= (byte & 0x7F) << shift
        if not (byte & 0x80):
            return value, bytes(raw)
        shift += 7
    raise ValueError("VarInt demasiado largo")


def read_packet(sock: socket.socket) -> tuple[bytes, bytes]:
    length, raw_len = read_varint_sock(sock)
    if length <= 0 or length > 2 * 1024 * 1024:
        raise ValueError("Paquete inválido")
    body = read_exact(sock, length)
    return body, raw_len + body


def encode_string(text: str) -> bytes:
    data = text.encode("utf-8")
    return encode_varint(len(data)) + data


def make_packet(packet_id: int, payload: bytes = b"") -> bytes:
    body = encode_varint(packet_id) + payload
    return encode_varint(len(body)) + body


def parse_handshake(body: bytes) -> tuple[int, str, int, int]:
    if not body or body[0] != 0x00:
        raise ValueError("No es un handshake")
    offset = 1
    protocol, offset = decode_varint_bytes(body, offset)
    host_len, offset = decode_varint_bytes(body, offset)
    host = body[offset:offset + host_len].decode("utf-8", "replace")
    offset += host_len
    port = int.from_bytes(body[offset:offset + 2], "big")
    offset += 2
    next_state, offset = decode_varint_bytes(body, offset)
    return protocol, host, port, next_state


def send_login_disconnect(conn: socket.socket, config: dict) -> None:
    reason_text = str(
        config.get("offlineMessage")
        or "§cEl mundo de espera no está disponible ahora mismo.\n§7Inténtalo de nuevo en unos segundos."
    )
    reason = json.dumps(legacy_component(reason_text), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    conn.sendall(make_packet(0x00, encode_string(reason.decode("utf-8"))))


def serve_status(conn: socket.socket, config: dict, protocol_version: int) -> None:
    try:
        conn.settimeout(5.0)
        try:
            read_packet(conn)  # Status Request
        except Exception:
            pass
        status = build_status(config, protocol_version)
        payload_json = json.dumps(status, ensure_ascii=False, separators=(",", ":"))
        conn.sendall(make_packet(0x00, encode_string(payload_json)))
        try:
            ping_body, _raw = read_packet(conn)
            if ping_body and ping_body[0] == 0x01 and len(ping_body) >= 9:
                conn.sendall(make_packet(0x01, ping_body[1:9]))
        except Exception:
            pass
    except OSError:
        pass


def _pipe(src: socket.socket, dst: socket.socket) -> None:
    try:
        while True:
            data = src.recv(65536)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    finally:
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass


def proxy_login(conn: socket.socket, raw_handshake: bytes, config: dict) -> None:
    host = str(config.get("standbyHost") or "127.0.0.1")
    try:
        port = int(config.get("standbyPort") or 25566)
    except (TypeError, ValueError):
        port = 25566
    try:
        backend = socket.create_connection((host, port), timeout=6.0)
    except OSError:
        try:
            # Consumir el Login Start pendiente para cerrar sin RST y que el cliente muestre el mensaje.
            conn.settimeout(1.0)
            try:
                read_packet(conn)
            except Exception:
                pass
            send_login_disconnect(conn, config)
            try:
                conn.shutdown(socket.SHUT_WR)
            except OSError:
                pass
            time.sleep(0.1)
        except OSError:
            pass
        return
    try:
        conn.settimeout(None)
        backend.settimeout(None)
        backend.sendall(raw_handshake)
        up = threading.Thread(target=_pipe, args=(conn, backend), daemon=True)
        down = threading.Thread(target=_pipe, args=(backend, conn), daemon=True)
        up.start()
        down.start()
        up.join()
        down.join()
    finally:
        for sock in (backend, conn):
            try:
                sock.close()
            except OSError:
                pass


def handle_client(conn: socket.socket) -> None:
    global _active_clients
    with _active_lock:
        _active_clients += 1
    try:
        conn.settimeout(10.0)
        config = read_config()
        try:
            body, raw_handshake = read_packet(conn)
            protocol, _host, _port, next_state = parse_handshake(body)
        except Exception:
            return
        if next_state == 1:
            serve_status(conn, config, protocol)
        elif next_state in (2, 3):
            # 2 = login normal, 3 = login por transferencia (/transfer)
            proxy_login(conn, raw_handshake, config)
    except OSError:
        pass
    finally:
        try:
            conn.close()
        except OSError:
            pass
        with _active_lock:
            _active_clients -= 1


def serve() -> None:
    config = read_config()
    host = str(config.get("listenHost") or "0.0.0.0")
    try:
        port = int(config.get("listenPort") or 25565)
    except (TypeError, ValueError):
        port = 25565
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind((host, port))
    server.listen(128)
    server.settimeout(0.3)
    print(
        f"[maintenance] escuchando en {host}:{port} -> standby {config.get('standbyHost', '127.0.0.1')}:{config.get('standbyPort', 25566)}",
        flush=True,
    )
    try:
        while not os.path.exists(DRAIN_FLAG):
            try:
                conn, _addr = server.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=handle_client, args=(conn,), daemon=True).start()
    except KeyboardInterrupt:
        pass
    finally:
        try:
            server.close()
        except OSError:
            pass
    if os.path.exists(DRAIN_FLAG):
        # Drenaje: se libera el puerto para el servidor principal sin cortar las
        # conexiones que ya están pasando por la pasarela hacia el mundo de espera.
        try:
            with open(DRAINED_FLAG, "w", encoding="utf-8") as handle:
                handle.write("1")
        except OSError:
            pass
        print("[maintenance] drenando: puerto liberado, esperando conexiones activas…", flush=True)
        while True:
            with _active_lock:
                active = _active_clients
            if active <= 0:
                break
            time.sleep(0.2)


if __name__ == "__main__":
    serve()
