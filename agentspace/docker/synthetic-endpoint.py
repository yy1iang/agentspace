#!/usr/bin/env python3
"""Offline HTTP, YAML and DNS fixtures for the Docker pilot."""

import http.server
from pathlib import Path
import socket
import struct
import threading
import time


BODY = b"agentspace-gateway-probe\n"
QUESTION = b"\x05pilot\x07invalid\x00\x00\x01\x00\x01"
ANSWER = b"\xc0\x0c" + struct.pack("!HHIH", 1, 1, 1, 4) + socket.inet_aton("192.0.2.2")


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/profiles/"):
            filename = self.path.rsplit("/", 1)[1]
            if filename not in ("allow.yaml", "deny.yaml"):
                self.send_error(404)
                return
            body = (Path(__file__).parent / filename).read_bytes()
        elif self.path == "/stream":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(BODY)
            self.wfile.flush()
            try:
                for _ in range(20):
                    time.sleep(1)
                    self.wfile.write(BODY)
                    self.wfile.flush()
            except OSError:
                pass
            return
        else:
            body = BODY
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def udp_fixture():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
        udp.bind(("0.0.0.0", 1053))
        while True:
            request, source = udp.recvfrom(1024)
            if request == b"synthetic-udp":
                udp.sendto(request, source)
            elif request[12:12 + len(QUESTION)] == QUESTION:
                header = request[:2] + struct.pack("!HHHHH", 0x8180, 1, 1, 0, 0)
                udp.sendto(header + QUESTION + ANSWER, source)


if __name__ == "__main__":
    threading.Thread(target=udp_fixture, daemon=True).start()
    http.server.ThreadingHTTPServer(("0.0.0.0", 18080), Handler).serve_forever()
