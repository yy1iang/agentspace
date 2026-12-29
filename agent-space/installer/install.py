#!/usr/bin/env python3
"""Install an isolated, versioned Agent Space pair on a local Linux Docker daemon."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import pwd
import re
import secrets
import shlex
import shutil
import socket
import stat
import subprocess
import sys
import tempfile

BASE = Path(__file__).resolve().parent
UID, GID = os.getuid(), os.getgid()
USER = pwd.getpwuid(UID)
HOME = Path(USER.pw_dir)
HOST = socket.gethostname().split(".")[0].lower()
BIN = HOME / ".local/bin"
UNITS = HOME / ".config/systemd/user"
CLI = "asctl"
MIB = 1024 * 1024
SOCK = "unix:///var/run/docker.sock"


def require(ok, error):
    if not ok:
        raise ValueError(error)


def cmd(*args, **options):
    args = [str(x) for x in args]
    return subprocess.run(args, check=True, universal_newlines=True, **options)


def out(*args):
    return cmd(*args, stdout=subprocess.PIPE, timeout=30).stdout.strip()


def exists(path):
    return os.path.lexists(str(path))


def digest(file):
    h = hashlib.sha256()
    with file.open("rb") as stream:
        for data in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(data)
    return h.hexdigest()


def atomic(path, text, mode=0o600):
    with tempfile.NamedTemporaryFile(dir=str(path.parent), mode="w", delete=False) as f:
        f.write(text)
        os.fchmod(f.fileno(), mode)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, str(path))


def link(path, target):
    tmp = path.with_name("." + path.name + "." + secrets.token_hex(6))
    tmp.symlink_to(str(target))
    os.replace(str(tmp), str(path))


def verified_package():
    mf = BASE / "manifest.json"
    require(mf.is_file(), "Use the extracted release archive, or build it with build.py")
    m = json.loads(mf.read_text())
    require(re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", m["version"]), "Invalid version")
    files = {str(f.relative_to(BASE)) for f in BASE.rglob("*") if f.is_file()}
    require(
        files == set(m["files"]) | {"manifest.json"}, "Incomplete or modified package file list"
    )
    for rel, sha in m["files"].items():
        file = BASE / rel
        require(file.resolve() == file and digest(file) == sha, "Integrity check failed for " + rel)
    m["release"] = m["version"] + "-" + digest(mf)[:12]
    return m


def mount(path, fields="SOURCE,FSTYPE,UUID"):
    return out("findmnt", "-n", "-o", fields, "-T", path)


def disk(path):
    s = os.statvfs(str(path))
    return {
        "path": str(path),
        "free_mib": s.f_bavail * s.f_frsize // MIB,
        "inodes": s.f_favail,
        "filesystem": mount(path),
        "propagation": mount(path, "PROPAGATION"),
    }


def compatible(m, args):
    require(UID != 0 and GID != 0, "Use the ordinary host account with Docker access")
    require(
        platform.system() == "Linux" and sys.version_info >= (3, 6),
        "Linux and Python 3.6+ required",
    )
    arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(platform.machine())
    require(arch == m["arch"], "Use a native Linux bundle for " + platform.machine())
    require(
        re.fullmatch(r"[a-zA-Z0-9_.-]+", USER.pw_name)
        and HOME.is_absolute()
        and HOME != Path("/")
        and not any(c in str(HOME) for c in "\n\r:"),
        "Unsupported login identity",
    )
    require(re.fullmatch(r"[a-z0-9][a-z0-9-]*", HOST), "Invalid short hostname")
    prefix = HOST + ("-" + args.instance if args.instance else "")
    require(len(prefix + "-proxygate") <= 63, "Shorten the hostname or instance name")
    needed = ["docker", "bash", "findmnt", "mountpoint", "ssh-keygen"] + (
        [] if args.manual else ["systemctl", "loginctl"]
    )
    missing = [s for s in needed if not shutil.which(s)]
    require(not missing, "Missing host commands: " + ", ".join(missing))
    require(
        os.environ.get("DOCKER_HOST", SOCK) == SOCK
        and os.environ.get("DOCKER_CONTEXT", "default") == "default",
        "Select the standard local Docker socket and default context",
    )
    require(Path("/var/run/docker.sock").is_socket(), "Missing /var/run/docker.sock")
    os.environ["DOCKER_HOST"] = SOCK
    os.environ.pop("DOCKER_CONTEXT", None)
    docker = json.loads(out("docker", "info", "--format", "{{json .}}"))
    require(
        docker.get("OSType") == "linux"
        and not any(s in str(docker.get("SecurityOptions")) for s in ("rootless", "userns")),
        "Requires standard local Docker without user namespace remapping",
    )
    require(Path("/dev/net/tun").is_char_device(), "Missing /dev/net/tun for the Mihomo tunnel")
    docker_root = Path(docker["DockerRootDir"])
    near = docker_root
    while not os.access(str(near), os.X_OK) and near != near.parent:
        near = near.parent
    info = {
        "host": HOST,
        "prefix": prefix,
        "user": USER.pw_name,
        "uid": UID,
        "gid": GID,
        "home": str(HOME),
        "groups": sorted(os.getgroups()),
        "unit": "agent-space-{}-{}".format(UID, args.instance or "default"),
        "manual": args.manual,
        "cli": CLI,
        "docker_root": str(docker_root),
        "python": sys.executable,
        "docker_bin": shutil.which("docker"),
        "allocation": {
            key: os.environ[key]
            for key in ("CUDA_VISIBLE_DEVICES", "ROCR_VISIBLE_DEVICES")
            if key in os.environ
        },
    }
    if not args.manual:
        out("systemctl", "--user", "show-environment")
        linger = out("loginctl", "show-user", str(UID), "-p", "Linger")
        if linger != "Linger=yes" and args.enable_linger and args.action == "install":
            # Delay changing this account setting until after a storage selection.
            info["needs_linger"] = True
        else:
            require(
                linger == "Linger=yes",
                "Enable user lingering for boot service (--enable-linger), or use --manual",
            )
    details = {
        "system": platform.release(),
        "arch": arch,
        "python": sys.version.split()[0],
        "docker": docker["ServerVersion"],
        "driver": docker["Driver"],
        "security": docker.get("SecurityOptions"),
        "docker_capacity_at": disk(near),
        "cpu_count": len(os.sched_getaffinity(0)),
        "ram_mib": os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") // MIB,
        "gpu_nodes": [
            str(x)
            for path in ("nvidia[0-9]*", "kfd", "dri/renderD*")
            for x in Path("/dev").glob(path)
        ],
    }
    sys.path.insert(0, str(BASE / "src"))
    import pilot

    details["compute_flags"] = pilot.compute_flags()
    mask = os.umask(0o077)
    details["installer_umask"] = oct(mask)
    details["login_umask"] = os.environ.get("AGENTSPACE_ORIGINAL_UMASK", "unknown")
    print(json.dumps(dict(info, **details), indent=2), flush=True)
    if args.action != "uninstall":
        for key in (HOME / ".ssh", HOME / ".ssh/authorized_keys"):
            st = key.lstat()
            require(
                not key.is_symlink() and st.st_uid == UID and not st.st_mode & 0o022,
                "Unsafe SSH authorization source " + str(key),
            )
        import runpy

        keys = runpy.run_path(str(BASE / "src/sync-keys.py"))
        require(
            any(
                keys["BARE_KEY"].match(k.strip())
                for k in keys["read_keys"](HOME / ".ssh").splitlines()
            ),
            "Host has no unrestricted public key usable through the relay",
        )
    return info, details


def candidates(prefix):
    paths = [HOME / ("agent-space-" + prefix)]
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        target = Path(line.split()[4])
        if (
            target == Path("/")
            or target.parts[1:2] not in (("mnt",), ("media",), ("data",), ("scratch",), ("work",))
            or line.split(" - ", 1)[1].split()[0] in ("overlay", "squashfs", "tmpfs")
            or not os.access(str(target), os.X_OK)
        ):
            continue
        for base in (target / "dev" / USER.pw_name / "containers", target / USER.pw_name, target):
            if os.access(str(base), os.W_OK | os.X_OK) and base.is_dir():
                paths.append(base / ("agent-space-" + prefix))
                break
    return list(dict.fromkeys(paths))


def choose(prefix, inspect=False):
    options = candidates(prefix)
    for i, path in enumerate(options):
        diskinfo = disk(path.parent)
        print(
            "[{}] {}  {} MiB free, {} inodes, {} propagation".format(
                i + 1, path, diskinfo["free_mib"], diskinfo["inodes"], diskinfo["propagation"]
            )
        )
    if inspect:
        return
    selection = input("Select a number or type an absolute path (Enter cancels) ").strip()
    if not selection:
        sys.exit("Cancelled before installation")
    if selection.isdecimal():
        require(1 <= int(selection) <= len(options), "Invalid storage choice")
        return options[int(selection) - 1]
    return Path(selection).expanduser()


def storage(path, info, details, action):
    require(
        path.is_absolute()
        and path not in (HOME, Path("/"))
        and ".." not in path.parts
        and re.fullmatch(r"[a-zA-Z0-9_+./@ -]+", str(path)),
        "Choose a dedicated absolute path without shell metacharacters",
    )
    near = path
    while not exists(near):
        near = near.parent
    require(
        near.resolve() == near and near.is_dir() and os.access(str(near), os.W_OK | os.X_OK),
        "Select a writable path without symbolic links",
    )
    for reserved in (
        Path(info["docker_root"]),
        BASE,
        HOME / ".ssh",
        UNITS,
        BIN,
        HOME / ".local/share/agentspace-native-vscode",
    ):
        require(
            path != reserved and reserved not in path.parents and path not in reserved.parents,
            "Selected path overlaps managed data",
        )
    if exists(path):
        st = path.lstat()
        require(
            st.st_uid == UID and not st.st_mode & 0o077,
            "Existing root must be private and owned by this account",
        )
        require(
            not any(path.iterdir()) or (path / "instance.json").is_file(),
            "Refusing nonempty unmanaged storage",
        )
    volume = disk(near)
    print("Selected storage", json.dumps(volume), flush=True)
    if action != "uninstall":
        require(
            "shared" in volume["propagation"] and "noexec" not in mount(near, "OPTIONS").split(","),
            "A shared, executable filesystem is required for live mount propagation",
        )
        for item, minimum in ((volume, 256), (details["docker_capacity_at"], 1024)):
            require(
                item["free_mib"] >= minimum and (item["inodes"] < 0 or item["inodes"] >= 4096),
                "Insufficient free space or inodes at " + item["path"],
            )
    info.update(root=str(path), filesystem=volume["filesystem"])


def unit_files(info):
    """Render exact owned files so removal can refuse unrelated or edited units."""
    if info["manual"]:
        return {}
    unit = info["unit"]
    service = """[Unit]
Description=Agent Space {id}
ConditionPathExists={root}/bin/{executable}

[Service]
Type=oneshot
UMask=0077
Environment="PATH={docker_dir}:/usr/local/bin:/usr/bin:/bin:/usr/local/sbin:/usr/sbin:/sbin"
ExecStart="{root}/bin/{executable}" reconcile
TimeoutStartSec=2100
""".format(
        executable=info["cli"].split("-")[0], docker_dir=Path(info["docker_bin"]).parent, **info
    )
    timer = """[Unit]
Description=Agent Space {id}

[Timer]
OnStartupSec=5s
OnUnitInactiveSec=25s
AccuracySec=2s

[Install]
WantedBy=timers.target
""".format(
        **info
    )
    return {UNITS / (unit + ".service"): service, UNITS / (unit + ".timer"): timer}


def check_names(root, info, known):
    launcher = BIN / CLI
    if exists(launcher):
        require(
            known
            and launcher.is_symlink()
            and os.readlink(str(launcher)) == str(root / "bin/asctl"),
            "CLI name occupied. Choose --instance NAME",
        )
    units = unit_files(info)
    if units and not known:
        # systemd 255 exits 1 for a filtered query with no matches. Query the
        # whole list so a failed systemctl call is still a hard error.
        listing = out("systemctl", "--user", "list-unit-files", "--no-legend", "--no-pager", "--full")
        installed = {line.split()[0] for line in listing.splitlines() if line.strip()}
        require(not any(path.name in installed for path in units),
                "A user unit already has the selected name")
    for path, content in units.items():
        if exists(path):
            target = str(root / "bin" / info["cli"].split("-")[0])
            previous = content.replace("ConditionPathExists=" + target,
                                       'ConditionPathExists="' + target + '"')
            require(
                known and not path.is_symlink() and path.read_text() in (
                    content, previous, content.replace("TimeoutStartSec=2100", "TimeoutStartSec=180"),
                    previous.replace("TimeoutStartSec=2100", "TimeoutStartSec=180")),
                "Refusing to modify unrelated or edited user unit " + str(path),
            )
    containers = out("docker", "ps", "-a", "--format", "{{.Names}}").splitlines()
    networks = out("docker", "network", "ls", "--format", "{{.Name}}").splitlines()
    for suffix in ("-agentspace", "-proxygate", "-proxygate-fixture", "-proxygate-uplink"):
        n = info["prefix"] + suffix
        is_net = suffix == "-proxygate-uplink"
        if n in (networks if is_net else containers):
            require(known, n + " already exists. Use --instance NAME")
            obj = json.loads(out("docker", "network" if is_net else "container", "inspect", n))[0]
            labels = (obj if is_net else obj["Config"]).get("Labels") or {}
            require(
                labels.get("io.agentspace.install." + info["id"]) == str(UID),
                "Foreign resource " + n,
            )


def system(*args):
    cmd("systemctl", "--user", *args)


def freeze(info):
    if not info["manual"]:
        for suffix in (".timer", ".service"):
            if (UNITS / (info["unit"] + suffix)).exists():
                system("stop", info["unit"] + suffix)


def register(root, info):
    wrapper = BIN / CLI
    BIN.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not exists(wrapper):
        wrapper.symlink_to(str(root / "bin/asctl"))
    if not info["manual"]:
        UNITS.mkdir(mode=0o700, parents=True, exist_ok=True)
        for f, content in unit_files(info).items():
            if not exists(f) or f.read_text() != content:
                atomic(f, content)
        system("daemon-reload")
        system("enable", "--now", info["unit"] + ".timer")


def import_image(rootfs, tag, owner):
    # Only stdin is accepted here. An import source argument could be a URL.
    with rootfs.open("rb") as stream:
        cmd("docker", "image", "import",
            "--change", "LABEL " + owner,
            "--change", "ENV LANG=C.UTF-8 LC_ALL=C.UTF-8",
            "--change", "WORKDIR /", "-", tag, stdin=stream)


def build(root, info, m):
    releases = root / "releases"
    releases.mkdir(exist_ok=True)
    release = releases / m["release"]
    if (
        release.is_dir()
        and (root / "removed").exists()
        and not out(
            "docker", "image", "ls", "--quiet", "agent-space-{}:{}".format(info["id"], m["release"])
        )
    ):
        require(not release.is_symlink(), "Unexpected release symlink")
        release.rename(releases / (".retired-" + secrets.token_hex(6)))
    if release.exists():
        verify_release(release, info)
        return release
    tmp = Path(tempfile.mkdtemp(prefix=".prepare-", dir=str(releases)))
    tag = "agent-space-{}:{}".format(info["id"], m["release"])
    try:
        shutil.copytree(str(BASE / "src"), str(tmp / "docker/src"))
        shutil.copytree(str(BASE / "tools"), str(tmp / "tools"))
        shutil.copytree(str(BASE / "context"), str(tmp / "context"))
        shutil.copyfile(str(BASE / "manifest.json"), str(tmp / "manifest.json"))
        for f in (tmp / "docker/src").rglob("*"):
            f.chmod(0o755 if f.is_dir() else 0o644)
        (tmp / "docker/src").chmod(0o755)
        (tmp / "tools/mihomo").chmod(0o755)
        require(not out("docker", "image", "ls", "--quiet", tag), "Image tag occupied " + tag)
        rootfs = tmp / "context/ubuntu-rootfs.tar.gz"
        require(digest(rootfs) == m["files"]["context/ubuntu-rootfs.tar.gz"],
                "Staged Ubuntu filesystem failed verification")
        import_image(rootfs, tag, "io.agentspace.install." + info["id"] + "=" + str(UID))
        image = out("docker", "image", "inspect", tag, "--format", "{{.Id}}")
        atomic(tmp / "image-id", image + "\n")
        # Use the selected volumes, actual account and kernel before enrolling services.
        cmd(
            "docker",
            "run",
            "--pull=never",
            "--rm",
            "--network",
            "none",
            "--cap-drop",
            "ALL",
            "--cap-add",
            "NET_ADMIN",
            "--cap-add",
            "NET_RAW",
            "--device",
            "/dev/net/tun",
            "--security-opt",
            "no-new-privileges",
            "--mount",
            "type=bind,src=" + str(tmp / "tools/mihomo") + ",dst=/test-mihomo,readonly",
            "--entrypoint",
            "/bin/bash",
            image,
            "-ec",
            "test -c /dev/net/tun; iptables -S >/dev/null; /test-mihomo -v; "
            'if getent passwd "$1" >/dev/null || getent passwd "$2" >/dev/null; then '
            'echo "Image account collision" >&2; exit 1; fi',
            "check",
            USER.pw_name,
            UID,
        )
        cmd("bash", tmp / "docker/src/probe-live-mounts.sh", root, image)
        tmp.rename(release)
    except BaseException:
        # Never prune a shared daemon or traverse a failed probe's mount tree.
        if (tmp / "image-id").exists():
            owned = (tmp / "image-id").read_text().strip()
            if out("docker", "image", "inspect", tag, "--format", "{{.Id}}") == owned:
                subprocess.run(["docker", "image", "rm", tag])
        print("Incomplete release staging retained at", tmp, file=sys.stderr)
        raise
    return release


def verify_release(release, info):
    require(
        release.is_dir()
        and not release.is_symlink()
        and release.parent == Path(info["root"]) / "releases",
        "Invalid release location",
    )
    f = release / "manifest.json"
    m = json.loads(f.read_text())
    require(release.name == m["version"] + "-" + digest(f)[:12], "Release manifest mismatch")
    for rel, h in m["files"].items():
        if rel.startswith(("src/", "tools/", "context/")):
            file = (release / "docker" if rel.startswith("src/") else release) / rel
            require(file.resolve() == file and digest(file) == h, "Installed file changed: " + rel)
    image = (release / "image-id").read_text().strip()
    require(re.fullmatch("sha256:[0-9a-f]{64}", image), "Invalid image ID")
    obj = json.loads(out("docker", "image", "inspect", image))[0]
    require(
        obj["Config"]["Labels"].get("io.agentspace.install." + info["id"]) == str(UID),
        "Image does not belong to this deployment",
    )


def launcher_text(root, info):
    return """#!/bin/sh
set -eu
umask 077
exec {} -I -B {} "$@"
""".format(
        shlex.quote(info["python"]), shlex.quote(str(root / "current/docker/src/runtime.py"))
    )


def migrate_launcher(root, info):
    """Migrate only the verified package launcher and its own public symlink."""
    old, new = root / "bin/agent", root / "bin/asctl"
    old_link = BIN / info["cli"]
    require(not exists(new) and not exists(BIN / CLI), "asctl launcher already exists")
    require(old.is_file() and not old.is_symlink() and old.read_text() == launcher_text(root, info),
            "Previous package launcher was changed")
    owned_link = old_link.is_symlink() and os.readlink(str(old_link)) == str(old)
    updated = dict(info, cli=CLI)
    previous = {path: path.read_text() for path in unit_files(info) if exists(path)}
    old.rename(new)
    try:
        for path, content in unit_files(updated).items():
            if path in previous and previous[path] != content:
                atomic(path, content)
        atomic(root / "instance.json", json.dumps(updated, indent=2) + "\n")
        if owned_link:
            old_link.unlink()
    except BaseException:
        new.rename(old)
        for path, content in previous.items():
            atomic(path, content)
        atomic(root / "instance.json", json.dumps(info, indent=2) + "\n")
        raise
    info.update(updated)


def initialize(root, info):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(mount(root) == info["filesystem"], "Filesystem changed")
    (root / "bin").mkdir(mode=0o700)
    (root / "state").mkdir(mode=0o700)
    state = root / "state"
    (state / "real-profiles").mkdir(mode=0o700)
    atomic(state / "filesystem", info["filesystem"] + "\n")
    atomic(state / "real-profiles/real-bootstrap.json", json.dumps({"rules": ["MATCH,REJECT"]}))
    settings = {
        "active": "bootstrap",
        "profiles": {
            "bootstrap": "real-bootstrap.json",
            "allow": "allow.yaml",
            "deny": "deny.yaml",
        },
        "exceptions": [],
    }
    atomic(state / "proxy-settings.json", json.dumps(settings, indent=2) + "\n")
    atomic(root / "bin/asctl", launcher_text(root, info), 0o700)
    atomic(root / "instance.json", json.dumps(info, indent=2) + "\n")


def uninstall(root, info, action):
    launcher = root / "bin/asctl"
    if exists(root / "removed"):
        print("Already removed. Retained", root)
        return
    require(action.confirm_replace, "Uninstall ends sessions. Re-run with --confirm-replace")
    freeze(info)
    if exists(root / "current"):
        cmd(launcher, "down")
        options = ["--remove-images"] if (
            action.remove_images and (root / "current/docker/src/apt-store.py").exists()
        ) else []
        cmd(launcher, "release-anchor", *options)
    net = info["prefix"] + "-proxygate-uplink"
    if net in out("docker", "network", "ls", "--format", "{{.Name}}").splitlines():
        check_names(root, info, True)
        cmd("docker", "network", "rm", net)
    if not info["manual"] and (UNITS / (info["unit"] + ".timer")).exists():
        system("disable", info["unit"] + ".timer")
        for path, content in unit_files(info).items():
            if exists(path) and path.read_text() == content:
                path.unlink()
        system("daemon-reload")
    if exists(BIN / CLI) and (BIN / CLI).is_symlink() and os.readlink(str(BIN / CLI)) == str(launcher):
        (BIN / CLI).unlink()
    atomic(root / "removed", "data retained\n")
    print("Removed services and CLI. Private data and release files retained at", root)
    if action.remove_images:
        for release in (root / "releases").glob("[0-9]*"):
            tag = "agent-space-{}:{}".format(info["id"], release.name)
            # An older retained release can already have lost its tag on a prior uninstall.
            if not out("docker", "image", "ls", "--quiet", tag):
                continue
            verify_release(release, info)
            if (
                out("docker", "image", "inspect", tag, "--format", "{{.Id}}")
                == (release / "image-id").read_text().strip()
            ):
                cmd("docker", "image", "rm", tag)
        print("Release image tags removed. Reinstall from the archive to rebuild.")


def validate_dns(target):
    import dns_policy

    image = (target / "image-id").read_text().strip()
    require(re.fullmatch("sha256:[0-9a-f]{64}", image), "Invalid image ID")
    flags = dns_policy.docker_dns_flags()
    # A disposable probe sees neither the owner's files nor the live proxy.
    with (target / "docker/src/dns_policy.py").open("rb") as script:
        try:
            cmd("docker", "run", "--pull=never", "--rm", "-i", "--network", "bridge",
                "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                "--user", "{}:{}".format(UID, GID), *flags, "--entrypoint", "/usr/bin/python3",
                image, "-IB", "-", stdin=script)
        except subprocess.CalledProcessError:
            raise ValueError("DNS validation failed before activation. Check AliDNS connectivity "
                             "or use --offline to skip the external check.") from None
    print("DNS and HTTPS probe passed. Agent traffic still follows the active profile.")


def deploy(root, info, args, m):
    import dns_policy

    launcher = root / "bin/asctl"
    active = root / "current"
    old = active.resolve() if active.is_symlink() else None
    removed = (root / "removed").exists()
    migrating = info["cli"] != CLI
    if migrating:
        require(args.action == "upgrade" and args.confirm_replace,
                "Use upgrade --confirm-replace to migrate this older package to asctl")
        require(not (root / "activation-pending").exists(),
                "Finish the interrupted installation with its original package first")
    if args.action == "uninstall":
        uninstall(root, info, args)
        return
    if old:
        require(old.parent == root / "releases", "Unexpected current link")
    if args.action == "rollback":
        require(old and (root / "previous").is_symlink() and not removed, "No previous release")
        target = (root / "previous").resolve()
        verify_release(target, info)
    else:
        dns_policy.describe()
        target = root / "releases" / m["release"]
        if old and old != target and not removed:
            require(
                args.action == "upgrade",
                "A different release is installed. Use upgrade --confirm-replace",
            )
        if old and old != target and not removed:
            require(args.confirm_replace, "Upgrade replaces this instance. Add --confirm-replace")
        target = build(root, info, m)
        if not (args.check_dns or args.offline) and (not old or removed) and sys.stdin.isatty():
            answer = input("Test AliDNS and HTTPS to the Tsinghua mirror before activation? [y/N] ")
            require(answer.strip().lower() in ("", "n", "no", "y", "yes"), "Choose yes or no")
            args.check_dns = answer.strip().lower() in ("y", "yes")
        if args.check_dns:
            validate_dns(target)
        else:
            print("External check skipped. Use {} dns check when connected.".format(CLI))
    if (old == target and not migrating and not removed
            and not (root / "activation-pending").exists()):
        # Repair missing owner shortcuts without restarting an active pair.
        if not exists(BIN / CLI) or any(not exists(f) for f in unit_files(info)):
            register(root, info)
        print("Same release. No containers replaced.", flush=True)
        cmd(launcher, "status")
        return
    if old and not removed and (root / "activation-pending").exists():
        require(
            args.confirm_replace,
            "Interrupted activation. Inspect this instance and retry with --confirm-replace",
        )
        freeze(info)
        cmd(launcher, "down")
        old = None
    if old and not removed:
        require(args.confirm_replace, "Rollback ends sessions. Add --confirm-replace")
        require(
            not any((root / "state" / f).exists() for f in ("paused", "proxy-held")),
            "Resolve intentional holds before upgrading",
        )
        verify_release(old, info)
        freeze(info)
    if migrating:
        try:
            migrate_launcher(root, info)
        except BaseException:
            if old and not removed and not info["manual"]:
                system("start", info["unit"] + ".timer")
            raise
    if old and not removed:
        cmd(launcher, "down")
    if removed:
        (root / "removed").unlink()
    atomic(root / "activation-pending", target.name + "\n")
    try:
        link(active, target)
        cmd(launcher, "up")
        register(root, info)
        cmd(launcher, "status")
    except BaseException:
        freeze(info)
        subprocess.run([str(launcher), "down"])
        if old and not removed:
            link(active, old)
            cmd(launcher, "up")
            register(root, info)
            (root / "activation-pending").unlink()
            print("Restored previous release", old.name, file=sys.stderr)
        elif removed:
            atomic(root / "removed", "activation failed\n")
        else:
            print("Activation failed. Data retained. Inspect before retrying.", file=sys.stderr)
        raise
    if old and old != target:
        link(root / "previous", old)
    (root / "activation-pending").unlink()
    print("Installed", target.name, "at", root)
    print("Owner CLI", BIN / CLI)
    print("Use the client.py helper on your workstation to generate pinned SSH aliases.")
    if json.loads((root / "state/proxy-settings.json").read_text())["active"] == "bootstrap":
        print(
            "The bootstrap profile rejects unmatched traffic. Add and activate your YAML profile on the host."
        )
    if info["manual"]:
        print("Manual mode. Run the owner CLI with reconcile from your external supervisor.")


def main():
    global CLI
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        nargs="?",
        default="install",
        choices=("preflight", "install", "upgrade", "rollback", "uninstall"),
    )
    parser.add_argument("--root", type=Path)
    checks = parser.add_mutually_exclusive_group()
    checks.add_argument("--check-dns", action="store_true",
                        help="Require a successful AliDNS and HTTPS probe before activation")
    checks.add_argument("--offline", action="store_true", help="Skip all external installation probes")
    parser.add_argument("--instance", default="")
    parser.add_argument(
        "--manual",
        action="store_true",
        help="No user timer. Run reconcile through an external supervisor.",
    )
    parser.add_argument(
        "--enable-linger",
        action="store_true",
        help="Ask logind to enable boot startup for this user",
    )
    parser.add_argument(
        "--confirm-replace", action="store_true", help="Authorize ending this instance's sessions"
    )
    parser.add_argument(
        "--remove-images",
        action="store_true",
        help="Uninstall only. Remove owned release image tags.",
    )
    args = parser.parse_args()
    require(args.action in ("install", "upgrade") or not (args.check_dns or args.offline),
            "--check-dns and --offline apply to install and upgrade only")
    require(
        not args.instance or re.fullmatch("[a-z][a-z0-9-]{0,22}", args.instance),
        "Use a lowercase instance name",
    )
    suffix = "-" + args.instance if args.instance else ""
    CLI = "asctl" + suffix
    require(
        not args.remove_images or args.action == "uninstall", "--remove-images requires uninstall"
    )
    m = verified_package()
    wrapper = BIN / CLI
    path = args.root.expanduser() if args.root else None
    if path is None and wrapper.is_symlink():
        dest = Path(os.readlink(str(wrapper)))
        if dest.is_absolute() and dest.parts[-2:] == ("bin", "asctl"):
            path = dest.parent.parent
    if path is None and args.action == "upgrade":
        previous = BIN / ("agent" + suffix)
        if previous.is_symlink():
            dest = Path(os.readlink(str(previous)))
            if dest.is_absolute() and dest.parts[-2:] == ("bin", "agent") and (dest.parents[1] / "instance.json").is_file():
                path = dest.parents[1]
    if path and (path / "instance.json").is_file():
        args.manual = json.loads((path / "instance.json").read_text())["manual"]
    info, details = compatible(m, args)
    if not path:
        path = choose(info["prefix"], args.action == "preflight")
    if path:
        storage(path, info, details, args.action)
    known = bool(path and (path / "instance.json").is_file())
    if known:
        require(not (path / "instance.json").is_symlink(), "Unexpected instance descriptor")
        saved = json.loads((path / "instance.json").read_text())
        for key in (
            "uid",
            "gid",
            "home",
            "user",
            "host",
            "prefix",
            "root",
            "filesystem",
            "unit",
        ):
            require(info[key] == saved[key], "Instance mismatch for " + key)
        require(saved["cli"] in (CLI, "agent" + suffix), "Instance mismatch for cli")
        require(re.fullmatch("[a-f0-9]{24}", saved["id"]), "Invalid instance ID")
        info = saved
    else:
        require(
            args.action in ("install", "preflight"), "No installed instance at the selected path"
        )
        info["id"] = secrets.token_hex(12)
    check_names(path, info, known)
    if args.action == "preflight":
        print("Read-only checks passed. Kernel helper probes run during installation.")
        return
    if info.pop("needs_linger", False):
        cmd("loginctl", "enable-linger", str(UID))
        require(
            out("loginctl", "show-user", str(UID), "-p", "Linger") == "Linger=yes",
            "Linger unavailable",
        )
    if not known:
        initialize(path, info)
    with (path / "install.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        check_names(path, info, known)
        deploy(path, info, args, m)


if __name__ == "__main__":
    try:
        main()
    except (
        ValueError,
        KeyError,
        OSError,
        RuntimeError,
        subprocess.SubprocessError,
        EOFError,
    ) as err:
        sys.exit("Agent Space: " + str(err))
