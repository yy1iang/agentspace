#!/usr/bin/env python3
"""Prepare a Docker export of a never-started clean build for offline import."""
import gzip
import hashlib
from pathlib import Path
import sys
import tarfile


def prepare(source, dest):
    # Retain ownership, modes, links and extended metadata from the Linux tar.
    with tarfile.open(source, "r|*") as incoming, dest.open("xb") as out, gzip.GzipFile(
        filename="", mode="wb", fileobj=out, mtime=0, compresslevel=6
    ) as compressed, tarfile.open(fileobj=compressed, mode="w|") as archive:
        for member in incoming:
            name = member.name.removeprefix("./")
            if name in (".dockerenv", "var/lib/systemd/random-seed"):
                continue
            if name.startswith("/") or ".." in Path(name).parts:
                raise ValueError("Unexpected path " + name)
            if not member.isdir() and name.startswith((
                "home/", "root/.ssh/", "etc/ssh/ssh_host_", "pilot/", "run/owner-", "build-packages/"
            )):
                raise ValueError("Unexpected private or runtime file " + name)
            if member.isfile() and (name.startswith("var/log/") or name in (
                "etc/machine-id", "var/lib/dbus/machine-id", "etc/hostname", "etc/hosts", "etc/resolv.conf"
            )):
                member.size = 0
                member.pax_headers.pop("size", None)
            archive.addfile(member, incoming.extractfile(member) if member.isfile() and member.size else None)
    print(hashlib.sha256(dest.read_bytes()).hexdigest(), dest)


if __name__ == "__main__":
    prepare(Path(sys.argv[1]), Path(sys.argv[2]))
