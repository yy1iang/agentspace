#!/usr/bin/env python3
"""Serve the pinned UI and a limited same-origin Mihomo API inside Proxygate."""
import hashlib
import hmac
import http.client
import json
import mimetypes
import os
from pathlib import Path
import re
import secrets
import select
import socket
import socketserver
import sys
import tarfile
import threading
from http.server import BaseHTTPRequestHandler
from urllib.parse import unquote, urlsplit

DIGEST = "fc9da9bdeebfad817584379cb955d38188417a961e3ba2f0a345de1cdf9b0b1e"
LOOPBACK = ("127.0.0.1", 9090)
STREAMS = {"/connections", "/logs", "/traffic", "/memory"}


def load_ui(folder):
    archive = folder / "metacubexd.tgz"
    if hashlib.sha256(archive.read_bytes()).hexdigest() != DIGEST:
        raise ValueError("MetaCubeXD checksum mismatch")
    files = {}
    with tarfile.open(archive, "r:gz") as tar:
        for item in tar:
            if item.isfile():
                name = "/ui/" + item.name.removeprefix("./")
                files[name] = tar.extractfile(item).read()
    files["/ui/config.js"] = (
        b"window.__METACUBEXD_CONFIG__={defaultBackendURL:location.origin,githubToken:''};"
    )
    files["/ui/"] = files["/ui/index.html"]
    return files


def allowed(method, path):
    # Keep configuration reload, core upgrades, restart and listener changes in asctl.
    if any(part in (".", "..") for part in path.split("/")) or "\\" in path:
        return False
    if method == "GET":
        return (path in STREAMS or path in {"/", "/version", "/configs", "/rules", "/group",
                                          "/proxies", "/dns/query", "/providers", "/cache/fakeip"}
                or path.startswith(("/proxies/", "/group/", "/providers/")))
    if method == "DELETE":
        return path == "/connections" or path.startswith(("/connections/", "/proxies/"))
    return method == "PUT" and path.startswith("/proxies/")


class Dashboard(BaseHTTPRequestHandler):
    # One request per connection. Keep WebSockets open after the protocol upgrade.
    protocol_version = "HTTP/1.1"
    rbufsize = 0
    timeout = 45

    def log_message(self, *args):
        pass  # URLs and node names are private.

    def reply(self, status, data=b"", mime="text/plain", headers=()):
        self.close_connection = True
        self.send_response(status)
        self.send_header("Connection", "close")
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline' 'wasm-unsafe-eval'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; worker-src 'self' blob:; connect-src 'self' ws://" + self.server.authority + "; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        for key, value in headers:
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def handle_request(self):
        origin = "http://" + self.server.authority
        if (self.headers.get_all("Host") != [self.server.authority]
                or self.headers.get("Origin", origin) != origin
                or self.headers.get("Sec-Fetch-Site", "none") not in ("same-origin", "none")
                or self.headers.get("Transfer-Encoding")):
            return self.reply(403)
        parts = urlsplit(self.path)
        path = unquote(parts.path)
        if parts.netloc or parts.scheme or not path.startswith("/"):
            return self.reply(400)
        if path == "/session" and self.command == "POST":
            ticket = self.headers.get("X-Session", "").encode()
            if not hmac.compare_digest(ticket, self.server.ticket.encode()):
                return self.reply(403)
            return self.reply(204, headers=[("Set-Cookie", self.server.cookie + "; HttpOnly; SameSite=Strict; Path=/")])
        if path == "/open" and self.command == "GET":
            return self.reply(200, b"""<!doctype html><title>Opening MetaCubeXD</title>
<script>const ticket=location.hash.slice(1); history.replaceState(null,'','/open');
fetch('/session',{method:'POST',headers:{'X-Session':ticket}}).then(r=>{
if(r.ok)location.replace('/ui/');else document.body.textContent='Open the dashboard using the Mac launcher.'})</script>""", "text/html")
        if not any(hmac.compare_digest(c.strip().encode(), self.server.cookie.encode())
                   for c in self.headers.get("Cookie", "").split(";")):
            return self.reply(403, b"Open MetaCubeXD using the Agent Space launcher on your Mac.")
        if path == "/ui":
            return self.reply(302, headers=[("Location", "/ui/")])
        if path.startswith("/ui/") and self.command in ("GET", "HEAD"):
            data = self.server.files.get(path)
            if data is None:
                return self.reply(404)
            mime = mimetypes.guess_type(path or "")[0] or "application/octet-stream"
            if path == "/ui/":
                mime = "text/html"
            if path.endswith(".js"):
                mime = "text/javascript"
            return self.reply(200, data, mime)
        if not allowed(self.command, path):
            return self.reply(403, b"Managed by asctl")
        try:
            if self.headers.get("Upgrade", "").lower() == "websocket":
                if path not in STREAMS or self.headers.get("Origin") != origin:
                    return self.reply(403)
                return self.websocket()
            length = int(self.headers.get("Content-Length", 0))
            if not 0 <= length <= 65536:
                return self.reply(413)
            body = self.rfile.read(length) if length else None
            if self.command == "PUT" and not isinstance(json.loads(body or b"{}").get("name"), str):
                return self.reply(400)
            api = http.client.HTTPConnection(*LOOPBACK, timeout=35)
            try:
                api.request(self.command, self.path, body=body, headers={
                    "Content-Type": "application/json", "Connection": "close"})
                res = api.getresponse()
                return self.reply(res.status, res.read(), res.getheader("Content-Type", "application/json"))
            finally:
                api.close()
        except (ValueError, AttributeError, http.client.HTTPException):
            self.reply(400)
        except OSError:
            self.reply(502, b"Mihomo unavailable")

    def websocket(self):
        key = self.headers.get("Sec-WebSocket-Key", "")
        if not re.fullmatch(r"[A-Za-z0-9+/]{22}==", key):
            return self.reply(400)
        self.close_connection = True
        request = ("GET " + self.path + " HTTP/1.1\r\nHost: 127.0.0.1:9090\r\n"
                   "Connection: Upgrade\r\nUpgrade: websocket\r\nSec-WebSocket-Version: 13\r\n"
                   "Sec-WebSocket-Key: " + key + "\r\n\r\n")
        with socket.create_connection(LOOPBACK, timeout=10) as peer:
            peer.sendall(request.encode("ascii"))
            ends = {peer: self.connection, self.connection: peer}
            while True:
                for source in select.select(list(ends), [], [])[0]:
                    data = source.recv(65536)
                    if not data:
                        return
                    ends[source].sendall(data)

    do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = handle_request


class LocalServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = 64

    def handle_error(self, request, client_address):
        pass  # Never log request contents.


def main():
    os.umask(0o077)
    folder = Path(__file__).resolve().parent
    sock = Path(sys.argv[1])
    port = int(sys.argv[2])
    ticket = sys.stdin.readline().strip()
    if not re.fullmatch("[0-9a-f]{64}", ticket):
        raise SystemExit("Missing session key")
    files = load_ui(folder)
    with LocalServer(str(sock), Dashboard) as server:
        try:
            server.files = files
            server.ticket = ticket
            server.cookie = "asctl_xd_" + str(port) + "=" + secrets.token_hex(32)
            server.authority = "127.0.0.1:" + str(port)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            print("READY", flush=True)
            # SSH owns this session. EOF or a lost heartbeat retires the private socket.
            while select.select([sys.stdin], [], [], 120)[0] and sys.stdin.readline():
                pass
        finally:
            sock.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
