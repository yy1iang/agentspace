#!/usr/bin/env python3
"""One-shot mount operations for the disposable Docker namespace test."""

import ctypes
import os
import re
import stat
import sys
from pathlib import Path

kernel = ctypes.CDLL(None, use_errno=True)
kernel.mount.argtypes = [
    ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_ulong,
    ctypes.c_void_p,
]
kernel.umount2.argtypes = [ctypes.c_char_p, ctypes.c_int]
kernel.setns.argtypes = [ctypes.c_int, ctypes.c_int]

MS_BIND = 4096
MNT_DETACH = 2
CLONE_NEWNS = 0x00020000


def check(result):
    if result != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def bind(source, destination):
    check(kernel.mount(os.fsencode(source), os.fsencode(destination), None,
                       MS_BIND, None))


def unmount(path):
    check(kernel.umount2(os.fsencode(path), MNT_DETACH))


def mounts():
    return {re.sub(r"\\([0-7]{3})", lambda value: chr(int(value[1], 8)),
                   line.split()[4]) for line in Path("/proc/self/mountinfo").read_text().splitlines()}


def safe_destination(path, create):
    current = Path("/")
    for part in Path(path).parts[1:]:
        current = current / part
        if create:
            try:
                current.mkdir(mode=0o755)
            except FileExistsError:
                pass
        mode = current.lstat()
        if not stat.S_ISDIR(mode.st_mode) or mode.st_uid != 0:
            raise ValueError("Destination component is agent-controlled: {}".format(current))
        if mode.st_mode & 0o022 and not mode.st_mode & stat.S_ISVTX:
            raise ValueError("Destination component permits replacement: {}".format(current))
    return current


def target_mount(action, path, stage, readonly):
    proc = Path("/proc/1")
    with open(proc / "ns/mnt", "rb") as namespace:
        root = os.open(str(proc / "root"), os.O_DIRECTORY | os.O_RDONLY)
        check(kernel.setns(namespace.fileno(), CLONE_NEWNS))
        os.fchdir(root)
        os.chroot(".")
        os.close(root)
        os.chdir("/")
    if action == "revoke":
        safe_destination(str(Path(path).parent), False)
        unmount(path)
        return
    target = safe_destination(path, True)
    visible_mounts = mounts()
    if str(target) in visible_mounts or any(target.iterdir()):
        raise ValueError("Publication target is in use")
    source = Path("/run/grant-transfer") / stage
    if str(source) not in visible_mounts:
        raise ValueError("Staged bind did not propagate")
    assert bool(os.statvfs(source).f_flag & os.ST_RDONLY) == readonly
    bind(source, target)
    if bool(os.statvfs(target).f_flag & os.ST_RDONLY) != readonly:
        unmount(target)
        raise ValueError("Mounted directory had unexpected permissions")


def prepare_anchor(uid):
    path = "/transfer/anchor"
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    anchor = os.open(path, flags)
    try:
        meta = os.fstat(anchor)
        if (stat.S_IMODE(meta.st_mode) != 0o700 or
                not (meta.st_uid == uid or (meta.st_uid, meta.st_gid) == (0, 0))):
            raise ValueError("Unexpected anchor ownership or permissions")
        if any(p == path or p.startswith(path + "/") for p in mounts()):
            raise ValueError("Anchor already contains a mount")
        # Only the helper can inspect the slot after the first bootstrap.
        slot = os.open("slot", flags, dir_fd=anchor)
        try:
            meta = os.fstat(slot)
            if (meta.st_uid != uid or stat.S_IMODE(meta.st_mode) != 0o700 or
                    os.listdir(slot) or os.listdir(anchor) != ["slot"]):
                raise ValueError("Unexpected grant staging contents or permissions")
        finally:
            os.close(slot)
        os.fchown(anchor, 0, 0)
        pinned = "/proc/self/fd/{}".format(anchor)
        bind(pinned, pinned)
    finally:
        os.close(anchor)


def main():
    action = sys.argv[1]
    if action == "anchor":
        prepare_anchor(int(sys.argv[2]))
    elif action == "unanchor":
        unmount("/transfer/anchor")
        os.chown("/transfer/anchor", int(sys.argv[2]), int(sys.argv[3]))
    elif action == "prepare-home":
        os.chown("/selected", 0, int(sys.argv[2]))
        os.chmod("/selected", 0o1770)
    elif action == "revoke":
        target_mount(action, sys.argv[2], "", False)
    elif action == "grant":
        path, stage, mode = sys.argv[2:5]
        if len(sys.argv) == 7:
            source = os.stat("/selected")
            if (source.st_dev, source.st_ino) != tuple(map(int, sys.argv[5:])):
                raise ValueError("Source identity changed before staging")
        if any(path.startswith("/selected/") for path in mounts()):
            raise ValueError("Source contains a nested mount")
        target = Path("/transfer") / stage
        # A killed helper can leave its private staging mount behind.
        if str(target) in mounts():
            unmount(target)
        assert bool(os.statvfs("/selected").f_flag & os.ST_RDONLY) == (mode == "ro")
        bind("/selected", target)
        try:
            child = os.fork()
            if child == 0:
                try:
                    target_mount(action, path, stage, mode == "ro")
                except (OSError, ValueError, AssertionError) as error:
                    print("Mount refused: {}".format(error), file=sys.stderr, flush=True)
                    os._exit(1)
                os._exit(0)
            _, status = os.waitpid(child, 0)
            if status:
                raise RuntimeError("Mount publication failed")
        finally:
            unmount(target)
    else:
        raise ValueError("Unknown operation")


if __name__ == "__main__":
    main()
