#!/usr/bin/env python3
"""Open a private MetaCubeXD session through an existing Agent Space host alias."""
import argparse
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import select
import shlex
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
VERSION = "1.281.1"
ASSET = "fc9da9bdeebfad817584379cb955d38188417a961e3ba2f0a345de1cdf9b0b1e"
DISCOVER = r"""
set -eu
gate="$(hostname -s | tr '[:upper:]' '[:lower:]')$1-proxygate"
printf '%s\n' "$(id -u)" "$(id -g)" "$gate" "$HOME"
docker inspect --format '{{.Id}} {{.State.Running}} {{range .Mounts}}{{if eq .Destination "'"$HOME"'"}}{{.Source}}{{end}}{{end}}' "$gate"
"""
INSTALL = r"""
import sys, os, pathlib, tempfile, hashlib, json, runpy
os.umask(0o077)
folder = pathlib.Path(sys.argv[1])
folder.mkdir(mode=0o700, parents=True, exist_ok=True)
if folder.resolve() != folder or folder.stat().st_uid != os.getuid():
    sys.exit("Expected a private directory in Proxygate")
manifest = json.loads(sys.stdin.buffer.readline())
for name, (size, digest) in manifest.items():
    path = folder / name
    if path.is_file() and not path.is_symlink() and hashlib.sha256(path.read_bytes()).hexdigest()==digest:
        continue
    print("SEND "+name, flush=True)
    data = sys.stdin.buffer.read(size)
    if hashlib.sha256(data).hexdigest() != digest:
        sys.exit("Incomplete transfer")
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as f:
        f.write(data)
    os.replace(f.name, path)
print("SESSION", flush=True)
sys.argv = [str(folder / "serve.py"), sys.argv[2], sys.argv[3]]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


def request(path, ticket=None):
    conn = http.client.HTTPConnection("127.0.0.1", args.port, timeout=4)
    try:
        conn.request("POST" if ticket else "GET", path, headers={"X-Session": ticket} if ticket else {})
        response = conn.getresponse()
        response.read()
        return response.status
    except (OSError, http.client.HTTPException):
        return None
    finally:
        conn.close()


def session():
    if not state.exists():
        return None
    current = json.loads(state.read_text())
    if current["target"] != target:
        raise RuntimeError("Another Agent Space host uses this port. Pick another --port.")
    return current


def start_server():
    data = {name: (HERE / name).read_bytes()
            for name in ("serve.py", "metacubexd.tgz", "MetaCubeXD-LICENSE")}
    manifest = {name: [len(body), hashlib.sha256(body).hexdigest()] for name, body in data.items()}
    if manifest["metacubexd.tgz"][1] != ASSET:
        raise RuntimeError("Unexpected MetaCubeXD archive")
    ssh = ["/usr/bin/ssh", "-T", "-S", "none", "-o", "BatchMode=yes", "-o", "ConnectTimeout=40",
           "-o", "StrictHostKeyChecking=yes", "-o", "UpdateHostKeys=no", "-o", "ForwardAgent=no",
           "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3", "-o", "ExitOnForwardFailure=yes"]
    suffix = "-" + args.instance if args.instance else ""
    query = shlex.join(["sh", "-c", DISCOVER, "discover", suffix])
    info = subprocess.check_output(ssh + [args.host, query], timeout=60, text=True)
    uid, gid, gate, home, mount = info.strip().splitlines()
    cid, running, source = mount.split(" ", 2)
    if (not uid.isdecimal() or int(uid) == 0 or not gid.isdecimal()
            or not re.fullmatch("[0-9a-f]{64}", cid) or running != "true"
            or not source.startswith("/") or not source.endswith("/state/" + gate + "/home")
            or not home.startswith("/") or ":" in source):
        raise RuntimeError("Expected a running Proxygate with a persistent private home")
    sock = "/.local/xd-" + secrets.token_hex(6)
    if len((source + sock).encode()) >= 108:
        raise RuntimeError("Proxygate home path is too long for an SSH socket")
    bind = "127.0.0.1:" + str(args.port) + ":" + source + sock
    folder = home + "/.local/share/metacubexd-" + VERSION
    command = shlex.join(["docker", "exec", "-i", "-u", uid+":"+gid, cid,
                          "python3", "-I", "-B", "-u", "-c", INSTALL, folder, home+sock, str(args.port)])
    proc = subprocess.Popen(ssh + ["-L", bind, args.host, command],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    ticket = secrets.token_hex(32)
    def send(body):
        proc.stdin.write(body)
        proc.stdin.flush()
    try:
        send(json.dumps(manifest).encode() + b"\n")
        while True:
            if not select.select([proc.stdout], [], [], 90)[0]:
                raise RuntimeError("Dashboard startup timed out")
            message = proc.stdout.readline().decode().strip()
            if message.startswith("SEND "):
                send(data[message[5:]])
            elif message == "SESSION":
                send(ticket.encode() + b"\n")
            elif message == "READY":
                break
            else:
                raise RuntimeError("Proxygate could not start the dashboard")
        if request("/session", ticket) != 204:
            raise RuntimeError("Private SSH tunnel did not pass the login check")
        temp = state.with_suffix(".tmp")
        temp.write_text(json.dumps(dict(target=target, ticket=ticket)))
        temp.replace(state)
        while state.exists() and proc.poll() is None:
            if session()["ticket"] != ticket:
                break
            send(b".\n")
            for _ in range(30):
                if not state.exists() or proc.poll() is not None:
                    break
                time.sleep(1)
    finally:
        if state.exists() and session()["ticket"] == ticket:
            state.unlink()
        try:
            proc.stdin.close()
            proc.wait(timeout=6)
        except (OSError, subprocess.TimeoutExpired):
            proc.terminate()


def main():
    if args.worker:
        with lock.open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            start_server()
        return
    current = session()
    if args.stop:
        if current:
            state.unlink()
        print("Stopped dashboard access for", target)
        return
    if current and request("/session", current["ticket"]) != 204:
        state.unlink(missing_ok=True)
        current = None
    if not current:
        if args.status:
            raise SystemExit("Dashboard is offline")
        with log.open("w") as out:
            worker = subprocess.Popen([sys.executable, "-I", "-B", str(Path(__file__).resolve()),
                                       "--worker", "--host", args.host, "--port", str(args.port),
                                       "--instance", args.instance], stdin=subprocess.DEVNULL,
                                      stdout=out, stderr=out, start_new_session=True)
        for _ in range(600):
            if worker.poll() is not None:
                raise RuntimeError("Could not open dashboard. See " + str(log))
            current = session()
            if current:
                break
            time.sleep(.25)
        if not current:
            raise RuntimeError("Dashboard did not become ready")
    url = "http://127.0.0.1:" + str(args.port)
    print("MetaCubeXD", target, url + "/ui/")
    if not args.status and not args.no_open:
        # Keep the session key out of shell arguments and command history.
        script = 'open location "' + url + '/open#' + current["ticket"] + '"'
        subprocess.run(["/usr/bin/osascript", "-"], input=script, text=True, check=True)


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True, help="Trusted SSH alias for the Linux host")
    parser.add_argument("--instance", default="")
    parser.add_argument("--port", type=int, default=9090)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    actions = parser.add_mutually_exclusive_group()
    for flag in ("--stop", "--status", "--no-open"):
        actions.add_argument(flag, action="store_true")
    args = parser.parse_args()
    if (not re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_.-]*", args.host) or
            (args.instance and not re.fullmatch("[a-z][a-z0-9-]{0,22}", args.instance))
            or not 1024 <= args.port <= 65535):
        parser.error("Invalid SSH host, instance or local port")
    target = args.host + ("/" + args.instance if args.instance else "")
    cache = Path.home() / "Library/Caches/AgentSpace"
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    if cache.is_symlink() or cache.stat().st_uid != os.getuid() or cache.stat().st_mode & 0o077:
        parser.error("Expected a private cache directory")
    state = cache / ("xd-" + str(args.port) + ".json")
    log = state.with_suffix(".log")
    lock = state.with_suffix(".lock")
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        raise SystemExit(str(error))
