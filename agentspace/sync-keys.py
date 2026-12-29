#!/usr/bin/env python3
"""Publish an owner-managed authorized_keys snapshot for private SSH listeners."""

import argparse
import os
from pathlib import Path
import pwd
import re
import stat
import sys
import tempfile


MAX_KEYS_BYTES = 1024 * 1024
BARE_KEY = re.compile(rb"^(?:ssh-(?:ed25519|rsa|dss)|ecdsa-sha2-nistp(?:256|384|521)|sk-ssh-ed25519@openssh\.com|sk-ecdsa-sha2-nistp256@openssh\.com)[ \t]+[A-Za-z0-9+/=]+(?:[ \t]|$)")


def verify(meta, expected_type, name):
    if not expected_type(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_mode & 0o022:
        raise ValueError("{} has an unsafe owner, file type or permission mode".format(name))


def read_keys(ssh_dir):
    flags = os.O_RDONLY | os.O_NOFOLLOW
    directory = os.open(str(ssh_dir), flags | os.O_DIRECTORY)
    try:
        verify(os.fstat(directory), stat.S_ISDIR, "SSH directory")
        key_fd = os.open("authorized_keys", flags | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(key_fd, "rb") as stream:
            before = os.fstat(stream.fileno())
            verify(before, stat.S_ISREG, "authorized_keys")
            keys = stream.read(MAX_KEYS_BYTES + 1)
            after = os.stat("authorized_keys", dir_fd=directory, follow_symlinks=False)
            version = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
            if any(getattr(before, field) != getattr(after, field) for field in version):
                raise ValueError("authorized_keys changed during synchronization")
            if len(keys) > MAX_KEYS_BYTES or b"\0" in keys:
                raise ValueError("authorized_keys is too large or contains invalid bytes")
            return keys
    finally:
        os.close(directory)


def publish(directory, keys):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=str(directory), delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(keys)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(str(temporary), str(directory / "authorized_keys"))
    finally:
        if temporary and temporary.exists():
            temporary.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path,
                        help="dedicated owner-managed snapshot directory")
    parser.add_argument("--bare-only", action="store_true",
                        help="omit restricted entries that cannot safely traverse the pilot relay")
    args = parser.parse_args()
    if os.getuid() == 0:
        parser.error("run under your ordinary Linux account")

    source = Path(pwd.getpwuid(os.getuid()).pw_dir) / ".ssh"
    destination = args.destination
    try:
        if destination.resolve() == source.resolve():
            raise ValueError("snapshot directory must differ from the SSH source")
        destination.mkdir(mode=0o700, exist_ok=True)
        verify(destination.lstat(), stat.S_ISDIR, "snapshot directory")
        if destination.stat().st_mode & 0o077:
            raise ValueError("snapshot directory must be owner-only")
        try:
            keys = read_keys(source)
        except (OSError, ValueError):
            publish(destination, b"")
            raise
        if args.bare_only:
            lines = [line for line in keys.splitlines() if BARE_KEY.match(line.lstrip())]
            keys = b"\n".join(lines) + (b"\n" if lines else b"")
        publish(destination, keys)
        if args.bare_only and not keys:
            raise ValueError("no eligible unrestricted SSH public keys")
    except (OSError, ValueError) as error:
        print("SSH key snapshot unavailable: {}".format(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
