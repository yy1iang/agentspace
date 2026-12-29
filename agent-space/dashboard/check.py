#!/usr/bin/env python3
"""Check the running Mac tunnel, UI, read-only API and WebSocket without logging data."""
import base64
import http.client
import json
import os
from pathlib import Path
import re
import sys

port = int(sys.argv[1]) if len(sys.argv) > 1 else 9090
base = "http://127.0.0.1:" + str(port)
state = Path.home() / "Library/Caches/AgentSpace" / ("xd-%s.json" % port)
head = {}


def query(path, status=200, headers=None, method="GET"):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request(method, path, headers=dict(head, **(headers or {})))
        res = conn.getresponse()
        assert res.status == status, (path, res.status)
        if path == "/session":
            head["Cookie"] = res.getheader("Set-Cookie").split(";")[0]
        return res.read()
    finally:
        conn.close()


query("/version", 403)
query("/session", 204, {"X-Session": json.loads(state.read_text())["ticket"]}, "POST")
query("/version", 403, {"Origin": "https://example.org"})
query("/version", 403, {"Host": "example.org"})
query("/version", 403, {"Sec-Fetch-Site": "cross-site"})
index = query("/ui/")
assert b"MetaCubeXD" in index
assert b"location.origin" in query("/ui/config.js")
module = re.search(rb'<script type="module" src="\./([^"]+)"', index).group(1).decode()
assert len(query("/ui/" + module)) > 1000
print("UI, authentication and origin checks passed")
for path, prop in [("/version","version"),("/proxies","proxies"),("/connections","connections"),
                   ("/rules","rules"),("/providers/proxies","providers")]:
    assert prop in json.loads(query(path)), path
    print(path, "OK")
for path in ("/traffic", "/connections", "/memory"):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=8)
    conn.connect()
    sock = conn.sock
    conn.request("GET", path, headers=dict(head, **{"Origin":base, "Upgrade":"websocket",
        "Connection":"Upgrade","Sec-WebSocket-Key":base64.b64encode(os.urandom(16)).decode(),
        "Sec-WebSocket-Version":"13"}))
    response = http.client.HTTPResponse(sock)
    response.begin()
    assert response.status == 101, (path, response.status)
    frame = response.fp.read(2)
    assert len(frame)==2 and frame[0] & 15 in (1,2), path
    print(path, "WebSocket data received")
    response.close()
    conn.close()
