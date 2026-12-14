#!/usr/bin/env python3
"""
Recording relay for ttyd websockets. It lives outside user containers so that
learners who become root in their workspace still cannot alter the logs.

ttyd protocol (first byte of each websocket message):
  client -> server: '0' input, '1' resize (JSON), '2' pause, '3' resume,
                    '{' initial JSON auth/size message
  server -> client: '0' output, '1' window title, '2' preferences
"""

import asyncio
import codecs
import datetime
import gzip
import ipaddress
import json
import logging
import os
import pathlib
import re
import shutil
import socket
import time

import aiohttp
from aiohttp import web

LOG_DIR = pathlib.Path(os.environ.get("TERMLOG_DIR", "/data/termlogs"))
ALLOWED_PEERS = set(os.environ.get("TERMLOG_ALLOWED_PEERS", "10.0.0.3").split())
LISTEN_PORT = int(os.environ.get("TERMLOG_PORT", "8080"))
CONTAINER_ID_RE = re.compile(r"^[0-9a-f]{12}$")

logger = logging.getLogger("termlog")


def compress_cast(path):
    compressed = path.with_name(path.name + ".gz")
    partial = path.with_name(path.name + ".gz.partial")
    with open(path, "rb") as source, gzip.open(partial, "wb", compresslevel=9) as target:
        shutil.copyfileobj(source, target)
    os.replace(partial, compressed)
    path.unlink()


background_tasks = set()


async def compress_safely(path):
    try:
        await asyncio.to_thread(compress_cast, path)
    except Exception:
        logger.exception("failed to compress %s", path)


def compress_in_background(path):
    task = asyncio.create_task(compress_safely(path))
    background_tasks.add(task)
    task.add_done_callback(background_tasks.discard)


async def compress_leftover_casts():
    # At startup no session is open, so any uncompressed cast or partial archive was cut short by a crash or restart.
    for partial in LOG_DIR.glob("*/*.cast.gz.partial"):
        partial.unlink()
    for path in sorted(LOG_DIR.glob("*/*.cast")):
        await compress_safely(path)


async def start_leftover_compression(app):
    task = asyncio.create_task(compress_leftover_casts())
    background_tasks.add(task)
    task.add_done_callback(background_tasks.discard)


def user_id_from_ip(ip):
    # Inverse of dojo.utils.user_ipv4: the low 20 bits are user.id + 256.
    service_id = int(ipaddress.IPv4Address(ip)) & 0xFFFFF
    user_id = service_id - 256
    return user_id if user_id > 0 else None


class CastWriter:
    def __init__(self, path, header):
        self.start = time.monotonic()
        self.file = open(path, "a", encoding="utf-8")
        self.decoders = {
            "i": codecs.getincrementaldecoder("utf-8")(errors="replace"),
            "o": codecs.getincrementaldecoder("utf-8")(errors="replace"),
        }
        self._write(header)

    def _write(self, obj):
        self.file.write(json.dumps(obj, ensure_ascii=False) + "\n")
        self.file.flush()

    def event(self, kind, data):
        if kind in self.decoders:
            data = self.decoders[kind].decode(data)
            if not data:
                return
        self._write([round(time.monotonic() - self.start, 6), kind, data])

    def close(self):
        self.file.close()


def record_client_message(cast, payload):
    if not payload:
        return
    command, body = payload[:1], payload[1:]
    if command == b"0":
        cast.event("i", body)
    elif command == b"1":
        try:
            size = json.loads(body)
            cast.event("r", f"{size['columns']}x{size['rows']}")
        except (ValueError, KeyError, TypeError):
            pass
    elif command == b"{":
        # Initial handshake: carries the auth token, which must not be logged; keep only the size.
        try:
            size = json.loads(payload)
            cast.event("r", f"{size['columns']}x{size['rows']}")
        except (ValueError, KeyError, TypeError):
            pass


def record_server_message(cast, payload):
    if payload[:1] == b"0":
        cast.event("o", payload[1:])


def as_bytes(msg):
    return msg.data if msg.type == aiohttp.WSMsgType.BINARY else msg.data.encode()


async def pump(source, sink, record):
    async for msg in source:
        if msg.type == aiohttp.WSMsgType.BINARY:
            await sink.send_bytes(msg.data)
        elif msg.type == aiohttp.WSMsgType.TEXT:
            await sink.send_str(msg.data)
        else:
            break
        try:
            record(as_bytes(msg))
        except Exception:
            logger.exception("failed to record message")


async def handle_ws(request):
    peer = request.remote
    if peer not in ALLOWED_PEERS:
        logger.warning("rejected connection from %s", peer)
        raise web.HTTPForbidden()

    container_id = request.match_info["container_id"]
    port = int(request.match_info["port"])
    if not CONTAINER_ID_RE.match(container_id) or not 0 < port < 65536:
        raise web.HTTPNotFound()

    try:
        infos = await asyncio.get_running_loop().getaddrinfo(container_id, port, family=socket.AF_INET)
        container_ip = infos[0][4][0]
    except (OSError, IndexError):
        raise web.HTTPBadGateway()

    user_id = user_id_from_ip(container_ip)
    started = datetime.datetime.now(datetime.timezone.utc)
    user_dir = LOG_DIR / (f"user_{user_id}" if user_id else "unknown")
    user_dir.mkdir(parents=True, exist_ok=True)
    cast_path = user_dir / f"{started.strftime('%Y-%m-%dT%H-%M-%S.%fZ')}_{container_id}_{port}.cast"

    protocols = [p.strip() for p in request.headers.get("Sec-WebSocket-Protocol", "").split(",") if p.strip()]
    upstream_url = f"ws://{container_ip}:{port}/ws"
    if request.query_string:
        upstream_url += "?" + request.query_string

    session = aiohttp.ClientSession()
    try:
        try:
            upstream = await session.ws_connect(upstream_url, protocols=protocols, autoping=True, max_msg_size=0)
        except (aiohttp.ClientError, OSError):
            raise web.HTTPBadGateway()

        client = web.WebSocketResponse(protocols=protocols, autoping=True, max_msg_size=0)
        await client.prepare(request)

        cast = CastWriter(cast_path, {
            "version": 2,
            "width": 80,
            "height": 24,
            "timestamp": int(started.timestamp()),
            "env": {
                "USER_ID": str(user_id),
                "CONTAINER_ID": container_id,
                "CONTAINER_IP": container_ip,
                "PORT": str(port),
                "CLIENT_IP": request.headers.get("X-Real-IP", ""),
                "FORWARDED_FOR": request.headers.get("X-Forwarded-For", ""),
                "USER_AGENT": request.headers.get("User-Agent", ""),
                "ORIGIN": request.headers.get("Origin", ""),
            },
        })
        logger.info("session start user=%s container=%s file=%s", user_id, container_id, cast_path)
        try:
            tasks = [
                asyncio.create_task(pump(client, upstream, lambda p: record_client_message(cast, p))),
                asyncio.create_task(pump(upstream, client, lambda p: record_server_message(cast, p))),
            ]
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            cast.close()
            compress_in_background(cast_path)
            await upstream.close()
            await client.close()
            logger.info("session end user=%s container=%s", user_id, container_id)
        return client
    finally:
        await session.close()


async def handle_health(request):
    return web.Response(text="ok\n")


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    os.umask(0o077)
    app = web.Application()
    app.on_startup.append(start_leftover_compression)
    app.router.add_get("/healthz", handle_health)
    app.router.add_get("/{container_id}/{port:\\d+}/ws", handle_ws)
    web.run_app(app, port=LISTEN_PORT, access_log=None)


if __name__ == "__main__":
    main()
