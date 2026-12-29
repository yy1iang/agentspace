#!/usr/bin/env python3
"""Relay the outer SSH stdio to the inner sshd on the container's loopback."""

import os
import socket
import sys
import threading


def copy_input(peer):
    try:
        while True:
            data = os.read(0, 65536)
            if not data:
                break
            peer.sendall(data)
        peer.shutdown(socket.SHUT_WR)
    except OSError:
        return


port = int(sys.argv[1]) if len(sys.argv) == 2 else 2222
if port not in (2222, 7890):
    raise SystemExit("Unsupported relay destination")
with socket.create_connection(("127.0.0.1", port), timeout=5) as client:
    client.settimeout(None)
    threading.Thread(target=copy_input, args=(client,), daemon=True).start()
    for data in iter(lambda: client.recv(65536), b""):
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
