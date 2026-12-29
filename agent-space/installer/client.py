#!/usr/bin/env python3
"""Generate pinned SSH config in a new directory. Never rewrite an existing SSH config."""
import argparse
import base64
import json
import os
from pathlib import Path
import re
import shlex
import subprocess

cli = argparse.ArgumentParser(description=__doc__)
cli.add_argument("host", help="existing trusted SSH host alias")
cli.add_argument("--instance", default="")
cli.add_argument("--output", type=Path, required=True)
cli.add_argument(
    "--identity", type=Path, help="local private key path for the inner SSH connection"
)
args = cli.parse_args()
if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", args.host) or (
    args.instance and not re.fullmatch(r"[a-z][a-z0-9-]{0,22}", args.instance)
):
    cli.error("Invalid alias or instance")
dest = args.output.expanduser().absolute()
identity = args.identity.expanduser().absolute() if args.identity else None
if any(c in str(dest) + str(identity) for c in '"\\\r\n%$'):
    cli.error("Unsupported output or identity path")
wrapper = "~/.local/bin/asctl" + ("-" + args.instance if args.instance else "")
ssh = [
    "ssh",
    "-T",
    "-o",
    "BatchMode=yes",
    "-o",
    "StrictHostKeyChecking=yes",
    "-o",
    "UpdateHostKeys=no",
    args.host,
]
data = json.loads(subprocess.check_output(ssh + [wrapper + " client-info"], timeout=90))
prefix = data["prefix"]
if not re.fullmatch("[a-z0-9][a-z0-9-]*", prefix) or not re.fullmatch(
    r"[a-zA-Z0-9_.-]+", data["user"]
):
    cli.error("Unexpected remote identity")
pins = []
config = []
for kind in ("agentspace", "proxygate"):
    name = prefix + "-" + kind
    alias = args.host + ("-" + args.instance if args.instance else "") + "-" + kind
    public = data["keys"][name]
    key = base64.b64decode(public, validate=True)
    if len(key) != 51 or not key.startswith(b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20"):
        cli.error("Invalid Ed25519 public key")
    pins.append(alias + " ssh-ed25519 " + public + "\n")
    proxy = " ".join(shlex.quote(arg) for arg in ssh + [wrapper + " ssh " + name])
    config.append(
        """Host {alias}
    HostName {alias}
    User {user}
    StrictHostKeyChecking yes
    UserKnownHostsFile "{dest}/known_hosts"
    UpdateHostKeys no
    ControlPath none
    ForwardAgent no
    ProxyCommand {proxy}
""".format(
            alias=alias, user=data["user"], dest=dest, proxy=proxy
        )
    )
    if identity:
        config[-1] += '    IdentityFile "{}"\n    IdentitiesOnly yes\n'.format(identity)
if len(set(data["keys"].values())) != 2:
    cli.error("Expected separate SSH host identities")
os.umask(0o077)
dest.mkdir(parents=True, exist_ok=False)
(dest / "known_hosts").write_text("".join(pins))
(dest / "config").write_text("\n".join(config))
for pin in pins:
    print("ssh -F {} {}".format(shlex.quote(str(dest / "config")), pin.split()[0]))
print('Optional SSH config directive: Include "{}/config"'.format(dest))
