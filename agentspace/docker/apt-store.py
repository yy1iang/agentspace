"""Keep Agentspace's APT archives across replacement. Run only as container root."""

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile

STORE = Path("/var/lib/agentspace-apt")
MANIFEST = STORE / "installed.json"
PENDING = STORE / "pending.json"
HOOK = Path("/etc/apt/apt.conf.d/99agentspace")
CONFIG = """DPkg::Pre-Install-Pkgs { "/usr/bin/python3 -IB /pilot/apt-store.py stage"; };
DPkg::Post-Invoke { "/usr/bin/python3 -IB /pilot/apt-store.py save"; };
"""
FIELDS = "${Package}:${Architecture}\\t${Version}"


def write(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as f:
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            os.replace(f.name, path)
            fd = os.open(path.parent, os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            if os.path.exists(f.name):
                os.unlink(f.name)


def installed():
    rows = subprocess.check_output(
        ["dpkg-query", "-W", "-f=" + FIELDS + "\\t${db:Status-Status}\\n"], text=True)
    return {name: version for name, version, status in
            (row.split("\t") for row in rows.splitlines()) if status == "installed"}


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def archive(record):
    value = record["sha256"]
    if not re.fullmatch("[a-f0-9]{64}", value):
        raise ValueError("Invalid APT archive digest")
    return STORE / (value + ".deb")


def stage(paths):
    # APT protocol v1 sends one local archive pathname per line before dpkg runs.
    pending = {}
    for path in paths:
        with tempfile.NamedTemporaryFile(dir=STORE, delete=False) as f:
            tmp = Path(f.name)
            try:
                with open(path.rstrip("\n"), "rb") as src:
                    shutil.copyfileobj(src, f, length=1024 * 1024)
                f.flush()
                os.fsync(f.fileno())
                name, version = subprocess.check_output(
                    ["dpkg-deb", "--show", "--showformat=" + FIELDS, tmp], text=True
                ).split("\t")
                record = {"version": version, "sha256": digest(tmp)}
                os.replace(tmp, archive(record))
                pending[name] = record
            finally:
                tmp.unlink(missing_ok=True)
    write(PENDING, json.dumps(pending))


def save():
    if subprocess.check_output(["dpkg", "--audit"]):
        raise RuntimeError("Incomplete dpkg transaction. Keeping the last saved package set.")
    current = installed()
    saved = json.loads(MANIFEST.read_text())
    pending = json.loads(PENDING.read_text()) if PENDING.exists() else {}
    saved.update({k: v for k, v in pending.items() if current.get(k) == v["version"]})
    saved = {k: v for k, v in saved.items() if current.get(k) == v["version"]}
    auto = set(subprocess.check_output(["apt-mark", "showauto"], text=True).splitlines())
    for name, record in saved.items():
        record["auto"] = name in auto or name.partition(":")[0] in auto
        if not archive(record).is_file():
            raise RuntimeError("Missing archive for " + name)
    write(MANIFEST, json.dumps(saved, indent=2, sort_keys=True) + "\n")
    PENDING.unlink(missing_ok=True)
    keep = {archive(record) for record in saved.values()}
    for path in STORE.glob("*.deb"):
        if path not in keep:
            path.unlink()
    print("Agentspace saved {} APT packages for offline restore.".format(len(saved)))


def restore(saved):
    current = installed()
    paths = []
    auto = []
    for name, record in saved.items():
        path = archive(record)
        if digest(path) != record["sha256"]:
            raise RuntimeError("Damaged archive for " + name)
        if current.get(name) != record["version"]:
            paths.append(str(path))
        if record["auto"]:
            auto.append(name.removesuffix(":all"))
    if paths:
        env = dict(os.environ, DEBIAN_FRONTEND="noninteractive")
        # APT needs its local file transport even for absolute paths. Disable all
        # repository sources while the new container still has no network.
        with tempfile.TemporaryDirectory() as empty:
            sources = Path(empty) / "empty.list"
            sources.touch()
            subprocess.run(["apt-get", "-y", "-o", "Dir::Etc::sourcelist=" + str(sources),
                            "-o", "Dir::Etc::sourceparts=" + empty, "--no-install-recommends",
                            "--no-remove", "-o", "Dpkg::Options::=--force-confold", "install",
                            *paths], check=True, env=env)
        current = installed()
        if any(current.get(k) != v["version"] for k, v in saved.items()):
            raise RuntimeError("Restored package versions differ from the saved set")
        if auto:
            subprocess.run(["apt-mark", "auto", *auto], check=True)


def key():
    if not MANIFEST.exists():
        if any(STORE.iterdir()):
            raise RuntimeError("Missing Agentspace package manifest")
        return "empty"
    return digest(MANIFEST) if json.loads(MANIFEST.read_text()) else "empty"


def main(action):
    meta = STORE.lstat()
    if (os.geteuid() or not stat.S_ISDIR(meta.st_mode) or meta.st_uid or
            stat.S_IMODE(meta.st_mode) != 0o700 or
            not any(line.split()[4] == str(STORE)
                    for line in Path("/proc/self/mountinfo").read_text().splitlines())):
        raise RuntimeError("Expected a private, root-owned Agentspace APT mount")
    if action == "key":
        print(key())
    elif action == "bake":
        expected = sys.argv[2]
        if key() != expected:
            raise RuntimeError("Package state changed before build")
        restore(json.loads(MANIFEST.read_text()))
        if key() != expected:
            raise RuntimeError("Package state changed during build")
    elif action == "enable":
        if HOOK.exists():
            raise RuntimeError("APT hook already present")
        if not MANIFEST.exists():
            if any(STORE.iterdir()):
                raise RuntimeError("Missing Agentspace package manifest")
            write(MANIFEST, "{}\n")
        saved = json.loads(MANIFEST.read_text())
        current = installed()
        if any(current.get(k) != v["version"] for k, v in saved.items()):
            raise RuntimeError("Chosen image does not contain the saved package versions")
        # The image builder never installs these hooks.
        write(HOOK, CONFIG)
        HOOK.chmod(0o644)
    elif action == "stage":
        stage(sys.stdin)
    elif action == "save":
        save()
    elif action == "list":
        saved = json.loads(MANIFEST.read_text())
        for name, record in sorted(saved.items()):
            print(name, record["version"], "auto" if record["auto"] else "manual")
        print("{} saved APT packages".format(len(saved)))
    else:
        raise ValueError("Unknown action")


if __name__ == "__main__":
    main(sys.argv[1])
