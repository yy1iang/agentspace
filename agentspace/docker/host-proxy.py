#!/usr/bin/env python3
"""Opt one host command into the pilot HTTP proxy via an authenticated relay."""

import base64
import os
from pathlib import Path
import secrets
import socket
import socketserver
import subprocess
import sys
import threading


PROXY_KEYS = {"http_proxy", "https_proxy", "all_proxy", "no_proxy"}


def direct_environment():
    return {key: value for key, value in os.environ.items() if key.lower() not in PROXY_KEYS}


class Request(socketserver.StreamRequestHandler):
    def handle(self):
        self.connection.settimeout(10)
        start = self.rfile.readline(8192)
        headers = []
        auth = b""
        while sum(map(len, headers)) < 32768:
            line = self.rfile.readline(8192)
            if not line or line in (b"\r\n", b"\n"):
                break
            if line.lower().startswith(b"proxy-authorization:"):
                auth = line.split(b":", 1)[1].strip()
                continue
            headers.append(line)
        else:
            return
        if not secrets.compare_digest(auth, self.server.authorization):
            self.wfile.write(b'HTTP/1.1 407 Proxy Authentication Required\r\n'
                             b'Proxy-Authenticate: Basic realm="synthetic-pilot"\r\n'
                             b'Connection: close\r\nContent-Length: 0\r\n\r\n')
            return
        self.connection.settimeout(None)
        headers = [line for line in headers if line.split(b":", 1)[0].lower()
                   not in (b"connection", b"proxy-connection")]
        generation = self.server.profile_generation()
        body = subprocess.Popen(
            ["docker", "exec", "-i", self.server.gate, "/usr/bin/python3",
             "/pilot/stream-ssh.py", "7890"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        finished = threading.Event()

        def monitor_profile():
            while not finished.wait(0.1):
                if self.server.profile_generation() != generation:
                    try:
                        self.connection.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    if body.poll() is None:
                        body.terminate()
                    return

        threading.Thread(target=monitor_profile, daemon=True).start()
        try:
            body.stdin.write(start + b"".join(headers) + b"Connection: close\r\n\r\n")
            body.stdin.flush()

            def pump():
                try:
                    for chunk in iter(lambda: self.rfile.read1(65536), b""):
                        body.stdin.write(chunk)
                        body.stdin.flush()
                    body.stdin.close()
                except OSError:
                    pass

            threading.Thread(target=pump, daemon=True).start()
            for data in iter(lambda: body.stdout.read1(65536), b""):
                self.wfile.write(data)
        except OSError:
            pass
        finally:
            finished.set()
            if body.poll() is None:
                body.terminate()
                body.wait()


class ProxyServer(socketserver.ThreadingTCPServer):
    daemon_threads = True

    def profile_generation(self):
        try:
            return self.profile.read_bytes()
        except FileNotFoundError:
            return b""


def main():
    gate, marker, action, separator, *command = sys.argv[1:]
    if separator != "--" or not command:
        raise SystemExit("Usage: host-proxy <container> <run|direct> -- <command>")
    environment = direct_environment()
    if action == "direct":
        os.execvpe(command[0], command, environment)
    if action != "run":
        raise SystemExit("Unknown action")
    secret = secrets.token_urlsafe(24)
    with ProxyServer(("127.0.0.1", 0), Request) as server:
        server.gate = gate
        server.profile = Path(marker)
        server.authorization = b"Basic " + base64.b64encode(("pilot:" + secret).encode())
        port = server.server_address[1]
        url = "http://pilot:{}@127.0.0.1:{}".format(secret, port)
        for key in ("http_proxy", "https_proxy", "all_proxy"):
            environment[key] = url
            environment[key.upper()] = url
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            return subprocess.call(command, env=environment)
        finally:
            server.shutdown()


if __name__ == "__main__":
    sys.exit(main())
