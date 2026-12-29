#!/usr/bin/env python3
"""Build a deterministic offline Linux archive from an explicit file allowlist."""
import argparse
import gzip
import hashlib
import io
import json
from pathlib import Path
import re
import tarfile

HERE = Path(__file__).resolve().parent
SRC = HERE.parents[1] / "agentspace"
PINNED = {
    "ubuntu-rootfs.tar.gz": "ab506389949c78b1aaaf8866f1bcb585dc96682ec03ad8e9ce2fb76ba89e4e9e",
    "mihomo": "7a0d59da2e678d56c899a3db996a2ad8963286c4f3634b0451435db248f13fa1",
}
RUNTIME = """pilot.py apt-store.py health.py network-policy.sh mihomo-control.sh live_profile.py dns_policy.py
mount-helper.py link.sh host-proxy.py stream-ssh.py ssh-entry.sh fetch-profile.py
synthetic-endpoint.py allow.yaml deny.yaml verify-network.py probe-live-mounts.sh""".split()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("assets", type=Path)
    cli.add_argument("--version", default="1.5.0")
    cli.add_argument("--out", type=Path, default=HERE.parent / "dist")
    cli.add_argument("--arch", choices=("amd64", "arm64"), default="amd64")
    cli.add_argument("--pins", type=Path, help="Reviewed JSON hashes for replacement native inputs")
    args = cli.parse_args()
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", args.version):
        cli.error("Use a numeric x.y.z release")
    files = {
        f: (HERE / f).read_bytes() for f in ("install.sh", "install.py", "client.py", "README.md")
    }
    for f in RUNTIME:
        files["src/" + f] = (SRC / "docker" / f).read_bytes()
    for f in ("sync-keys.py", "synthetic-mihomo.yaml"):
        files["src/" + f] = (SRC / f).read_bytes()
    files["src/runtime.py"] = (HERE / "runtime.py").read_bytes()
    pins = json.loads(args.pins.read_text()) if args.pins else PINNED
    for f in PINNED:
        data = (args.assets / f).read_bytes()
        if digest(data) != pins[f]:
            cli.error("Unexpected digest for " + f)
        files[("tools/" if f == "mihomo" else "context/") + f] = data
    machine = {"amd64": 62, "arm64": 183}[args.arch]
    for data in [files["tools/mihomo"]]:
        if data[:4] != b"\x7fELF" or int.from_bytes(data[18:20], "little") != machine:
            cli.error("Mihomo architecture mismatch")
    with tarfile.open(args.assets / "ubuntu-rootfs.tar.gz") as archive:
        bash = next(
            member
            for member in archive
            if member.name.lstrip("./") in ("bin/bash", "usr/bin/bash") and member.isfile()
        )
        if int.from_bytes(archive.extractfile(bash).read(20)[18:20], "little") != machine:
            cli.error("Ubuntu Base architecture mismatch")
    for f in (args.assets / "yaml").glob("*.py"):
        files["src/yaml/" + f.name] = f.read_bytes()
    files["src/yaml/LICENSE"] = (args.assets / "PyYAML-6.0.dist-info/LICENSE").read_bytes()
    if "src/yaml/__init__.py" not in files:
        cli.error("Missing PyYAML")
    files["manifest.json"] = json.dumps(
        {
            "version": args.version,
            "arch": args.arch,
            "files": {k: digest(v) for k, v in files.items()},
        },
        indent=2,
        sort_keys=True,
    ).encode()
    args.out.mkdir(parents=True, exist_ok=True)
    prefix = "agent-space-{}-linux-{}".format(args.version, args.arch)
    dest = args.out / (prefix + ".tar.gz")
    with dest.open("wb") as stream, gzip.GzipFile(
        filename="", mode="wb", fileobj=stream, mtime=0, compresslevel=4
    ) as z:
        with tarfile.open(fileobj=z, mode="w|") as archive:
            for f, data in sorted(files.items()):
                entry = tarfile.TarInfo(prefix + "/" + f)
                entry.size = len(data)
                entry.mode = 0o755 if f in ("install.sh", "client.py", "tools/mihomo") else 0o644
                archive.addfile(entry, io.BytesIO(data))
    checksum = digest(dest.read_bytes()) + "  " + dest.name
    dest.with_name(dest.name + ".sha256").write_text(checksum + "\n")
    print(checksum)


if __name__ == "__main__":
    main()
