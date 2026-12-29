#!/usr/bin/env python3
"""Owner-side controls for Agentspace and Proxygate. Run on the Linux host."""

import argparse
import fcntl
import getpass
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import shlex
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
import warnings

import dns_policy


CLI_NAME = "asctl"
SOURCE = Path(__file__).resolve().parent
ROOT = SOURCE.parent
STATE = ROOT / "state"
STAGE = STATE / "transfer"
ACCOUNT = pwd.getpwuid(os.getuid())
UID = os.getuid()
GID = os.getgid()
HOME = Path(ACCOUNT.pw_dir)
HOST = socket.gethostname().split(".")[0]
AGENT = HOST + "-agentspace"
GATE = HOST + "-proxygate"
FIXTURE = HOST + "-proxygate-fixture"
LABEL = "io.agentspace.synthetic.owner"
SUPERVISOR = "agentspace-docker-pilot"
RESERVED = ("/proc", "/dev", "/sys", "/run", "/etc", "/usr", "/bin", "/sbin",
            "/root", "/boot", "/lib", "/lib64", "/var", str(ROOT.parent),
            str(HOME / ".ssh"), str(HOME / ".local/share/agentspace-native-vscode"),
            str(HOME / ".config/systemd"), str(HOME / ".local/state"))
BASE_IMAGE = "agentspace-synthetic:ubuntu26"
PROFILE_URL = "http://192.0.2.2:18080/profiles/"
UPLINK = HOST + "-proxygate-uplink"
CONFIG = """Port 2222
ListenAddress 127.0.0.1
HostKey /root/pilot-identity/ssh_host_ed25519_key
AuthorizedKeysFile /run/owner-keys/authorized_keys
AllowUsers {name}
UsePAM no
PermitRootLogin no
PasswordAuthentication no
KbdInteractiveAuthentication no
AuthenticationMethods publickey
StrictModes yes
PermitTTY yes
AllowAgentForwarding no
AllowTcpForwarding {forward}
PermitOpen 127.0.0.1:* localhost:* [::1]:*
PermitListen none
AllowStreamLocalForwarding no
GatewayPorts no
X11Forwarding no
PermitTunnel no
PermitUserRC no
PermitUserEnvironment no
Subsystem sftp internal-sftp
"""


def run(argv, quiet=False):
    return subprocess.run([str(arg) for arg in argv], check=True,
                          stdout=subprocess.PIPE if quiet else None,
                          universal_newlines=quiet)


def docker(*args, **kwargs):
    if args[0] in ("run", "create"):
        args = (args[0], "--pull=never") + args[1:]
    return run(["docker"] + list(args), kwargs.get("quiet", False))


def encoded_mount(source, target, readonly=False, propagation=None):
    import csv
    import io
    output = io.StringIO()
    fields = ["type=bind", "src=" + str(source), "dst=" + str(target)]
    if readonly:
        fields.append("readonly")
    if propagation:
        fields.append("bind-propagation=" + propagation)
    csv.writer(output, lineterminator="").writerow(fields)
    return ["--mount", output.getvalue()]


def here_image():
    return docker("image", "inspect", "--format", "{{.Id}}", BASE_IMAGE,
                  quiet=True).stdout.strip()


def read_container(name):
    probe = subprocess.run(["docker", "container", "inspect", name],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
    if probe.returncode and "No such container" in probe.stderr:
        return None
    if probe.returncode and ("Cannot connect to the Docker daemon" in probe.stderr or
                             "error during connect" in probe.stderr):
        raise RuntimeError("Docker daemon unavailable. Check the socket and service.")
    probe.check_returncode()
    info = json.loads(probe.stdout)[0]
    if (info["Config"]["Labels"] or {}).get(LABEL) != str(UID):
        raise ValueError("Unexpected container owns the name {}".format(name))
    return info


def shared_helper(image, args, target=None, origin=None, propagation=False, bootstrap=False):
    flags = ["--network", "none", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
             "--security-opt", "apparmor=unconfined", "--cap-add", "SYS_ADMIN",
             "--cap-add", "SYS_CHROOT", "--cap-add", "SYS_PTRACE", "--cap-add", "DAC_OVERRIDE"]
    if target:
        flags += ["--pid", "container:" + target]
    if bootstrap:
        flags += ["--cap-add", "CHOWN"]
    if propagation:
        flags += encoded_mount(STAGE if bootstrap else STAGE / "anchor", "/transfer",
                               propagation="rshared")
    if origin:
        flags += encoded_mount(origin[0], "/selected", readonly=origin[1])
    flags += encoded_mount(SOURCE / "mount-helper.py", "/mount-helper.py", readonly=True)
    docker("run", "--rm", *flags, "--entrypoint", "/usr/bin/python3", image,
           "/mount-helper.py", *args, quiet=True)


def generation(name):
    info = read_container(name)
    if not info or not info["State"]["Running"]:
        raise RuntimeError("{} is not running".format(name))
    return (info["Id"], info["State"]["Pid"], info["State"]["StartedAt"])


def data_file(path, value):
    with tempfile.NamedTemporaryFile(mode="w", dir=str(path.parent), delete=False) as stream:
        tmp = stream.name
        try:
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(tmp, str(path))
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)


def provision_path(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    meta = path.lstat()
    if not stat.S_ISDIR(meta.st_mode) or meta.st_uid != UID or meta.st_mode & 0o077:
        raise ValueError("Expected private owner directory: {}".format(path))


def ensure_anchor(image):
    # The bind mount disappears at reboot. Its protected backing directory survives.
    anchor = STAGE / "anchor"
    anchor.mkdir(mode=0o700, exist_ok=True)
    meta = anchor.lstat()
    if not stat.S_ISDIR(meta.st_mode) or stat.S_IMODE(meta.st_mode) != 0o700:
        raise ValueError("Unsafe grant anchor permissions")
    if (meta.st_uid, meta.st_gid) == (0, 0):
        if host_mount(anchor):
            return
    elif meta.st_uid == UID and not host_mount(anchor):
        provision_path(anchor / "slot")
    else:
        raise ValueError("Unexpected grant anchor owner or mount")
    shared_helper(image, ["anchor", UID, GID], propagation=True, bootstrap=True)
    if not host_mount(anchor):
        raise RuntimeError("Grant anchor did not propagate to the host")


def initialize(image):
    for path in (STATE, STAGE, STATE / "owner-keys", STATE / "synthetic", STATE / "real-profiles"):
        provision_path(path)
    ensure_anchor(image)
    for name in (AGENT, GATE):
        provision_path(STATE / name)
        identity = STATE / name / "identity"
        provision_path(identity)
        key = identity / "ssh_host_ed25519_key"
        if not key.exists():
            run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key])
        conf = STATE / name / "sshd.conf"
        data_file(conf, CONFIG.format(name=ACCOUNT.pw_name, forward="local" if name == AGENT else "no"))
        os.chmod(str(conf), 0o644)
        home_path = STATE / name / "home"
        if not home_path.exists():
            provision_path(home_path)
            for dirname in (".vscode-server", ".cache", ".config", ".local"):
                provision_path(home_path / dirname)
            data_file(home_path / ".bashrc", BASH_PROMPT + "alias ll='ls -alF'\n")
            shared_helper(image, ["prepare-home", GID], origin=(home_path, False), bootstrap=True)
        home_meta = home_path.lstat()
        if (home_meta.st_uid, home_meta.st_gid, stat.S_IMODE(home_meta.st_mode)) != (0, GID, 0o1770):
            raise ValueError("Unexpected private home permissions")
    shell_startup()
    shell_aliases()
    data_file(STATE / "agent-resolv.conf", "nameserver 192.0.2.53\noptions timeout:2 attempts:1\n")
    settings = proxy_settings()
    settings["exceptions"] = [record for record in settings["exceptions"] if record["persistent"]]
    filename = settings["profiles"][settings["active"]]
    data_file(STATE / "synthetic/config.yaml", profile_config(filename, settings["exceptions"]))
    data_file(STATE / "proxy-settings.json", json.dumps(settings, indent=2) + "\n")
    key_sync()


def key_sync():
    run([sys.executable, SOURCE / "sync-keys.py", "--bare-only", STATE / "owner-keys"], True)


PORTABLE_ALIASES = {
    "l": "ls", "la": "ls", "ll": "ls", "ls": "ls",
    "grep": "grep", "egrep": "egrep", "fgrep": "fgrep",
}
SHELL_ALIAS_BLOCK = """# BEGIN Agentspace host aliases
if [[ $- == *i* && -r /pilot/host-bash-aliases.bash ]]; then
    . /pilot/host-bash-aliases.bash
fi
# END Agentspace host aliases
"""
BASH_LOGIN = """# Load the interactive settings for SSH login shells.
if [[ $- == *i* && -r $HOME/.bashrc ]]; then
    . "$HOME/.bashrc"
fi
"""


LEGACY_PROMPT = r"PS1='\u@\h:\w\$ '" + "\n"
BASH_PROMPT = r"""# Agent Space prompt. Keep escape sequences out of Readline's cursor count.
if [[ $- == *i* ]]; then
    if [[ -n ${NO_COLOR:-} || -z ${TERM:-} || $TERM == dumb ]]; then
        PS1='\u@\h \w % '
    elif [[ $TERM == *256color* || $TERM == *direct* || ${COLORTERM:-} == truecolor ]]; then
        PS1='\[\e[38;5;32m\]\u\[\e[39m\]@\[\e[38;5;32m\]\h\[\e[39m\] \[\e[38;5;28m\]\w\[\e[39m\] % '
    else
        PS1='\[\e[34m\]\u\[\e[39m\]@\[\e[34m\]\h\[\e[39m\] \[\e[32m\]\w\[\e[39m\] % '
    fi
fi
"""


def shell_startup():
    for role in (AGENT, GATE):
        home_path = STATE / role / "home"
        bashrc = home_path / ".bashrc"
        if bashrc.is_symlink() or not bashrc.is_file() or bashrc.stat().st_uid != UID:
            raise ValueError("Expected an owner-controlled .bashrc for " + role)
        current = bashrc.read_text()
        updated = current
        # Replace only the shipped first line. User overrides and environment
        # activation code later in the file retain their original precedence.
        if current.startswith(LEGACY_PROMPT):
            updated = BASH_PROMPT + current[len(LEGACY_PROMPT):]
        if role == AGENT and "# BEGIN Agentspace host aliases" not in updated:
            updated = updated.rstrip("\n") + "\n\n" + SHELL_ALIAS_BLOCK
        if current != updated:
            data_file(bashrc, updated)
        if not any(os.path.lexists(str(home_path / name))
                   for name in (".bash_profile", ".bash_login", ".profile")):
            with (home_path / ".bash_profile").open("x") as profile:
                profile.write(BASH_LOGIN)


def shell_aliases():
    # Copy literal aliases for portable commands. Never evaluate host startup code.
    aliases = {}
    for filename in (".bashrc", ".bash_aliases"):
        file = HOME / filename
        if not file.is_file() or file.stat().st_uid != UID:
            continue
        for line in file.read_text().splitlines():
            if not line.lstrip().startswith("alias "):
                continue
            try:
                fields = shlex.split(line, comments=True)
            except ValueError:
                continue
            if len(fields) != 2 or "=" not in fields[1]:
                continue
            name, value = fields[1].split("=", 1)
            if re.fullmatch(r"[A-Za-z0-9_.=-]+(?:[ \t]+[A-Za-z0-9_.=-]+)*", value):
                if value.split()[0] == PORTABLE_ALIASES.get(name):
                    aliases[name] = value
    content = "# Portable aliases synchronized from the host shell files.\n"
    content += "".join("alias {}={}\n".format(name, shlex.quote(value))
                       for name, value in sorted(aliases.items()))
    target = SOURCE / "host-bash-aliases.bash"
    if target.is_file() and target.read_text() == content:
        return
    data_file(target, content)
    os.chmod(str(target), 0o644)


def host_mount(path):
    return subprocess.run(["mountpoint", "-q", str(path)]).returncode == 0


def ensure_uplink():
    matches = docker("network", "ls", "--filter", "name=^{}$".format(UPLINK),
                     "--format", "{{.Name}}", quiet=True).stdout.splitlines()
    if UPLINK not in matches:
        docker("network", "create", "--driver", "bridge", "--label", LABEL + "=" + str(UID),
               UPLINK, quiet=True)
    network = json.loads(docker("network", "inspect", UPLINK, quiet=True).stdout)[0]
    if (network["Driver"] != "bridge" or network["Internal"] or
            (network.get("Labels") or {}).get(LABEL) != str(UID)):
        raise ValueError("Unexpected settings on the Proxygate uplink network")


APT_TARGET = "/var/lib/agentspace-apt"
APT_LABEL = "io.agentspace.apt.cache"


def apt_store(image):
    path = STATE / "apt"
    path.mkdir(mode=0o700, exist_ok=True)
    meta = path.lstat()
    if meta.st_uid == UID:
        provision_path(path)
        if any(path.iterdir()):
            raise ValueError("Refusing to adopt existing APT data")
        docker("run", "--rm", "--network", "none", "--cap-drop", "ALL",
               "--cap-add", "CHOWN", "--security-opt", "no-new-privileges",
               *encoded_mount(path, "/store"), "--entrypoint", "/usr/bin/python3",
               image, "-I", "-c", "import os; os.chown('/store', 0, 0)")
        meta = path.lstat()
    if (meta.st_uid, meta.st_gid, meta.st_mode) != (0, 0, stat.S_IFDIR | 0o700):
        raise ValueError("Unexpected APT directory ownership or permissions")
    return path


def apt_cache():
    owner = "{}:{}:{}:{}".format(LABEL, UID, AGENT, STATE)
    tag = "agentspace-apt-" + hashlib.sha256(owner.encode()).hexdigest()[:24] + ":current"
    image = docker("image", "ls", "-q", "--no-trunc", tag, quiet=True).stdout.strip()
    if not image:
        return tag, None, None
    info = json.loads(docker("image", "inspect", tag, quiet=True).stdout)[0]
    labels = info["Config"]["Labels"] or {}
    if info["Id"] != image or labels.get(LABEL) != str(UID) or APT_LABEL not in labels:
        raise ValueError("Unexpected image owns " + tag)
    return tag, image, labels[APT_LABEL]


def apt_image(base, store, running=None):
    # No session, project, account, device or gateway state enters the builder.
    flags = ["--network", "none", "--cap-drop", "ALL", "--security-opt", "no-new-privileges"]
    flags += encoded_mount(store, APT_TARGET, readonly=True)
    flags += encoded_mount(SOURCE / "apt-store.py", "/apt-store.py", readonly=True)
    command = ["--entrypoint", "/usr/bin/python3", base, "-IB", "/apt-store.py"]
    if running:
        key = docker("exec", "-u", "0", running, "/usr/bin/python3", "-IB",
                     "/pilot/apt-store.py", "key", quiet=True).stdout.strip()
    else:
        key = docker("run", "--rm", *flags, *command, "key", quiet=True).stdout.strip()
    tag, cached, signature = apt_cache()
    if key == "empty":
        if cached and not running:
            docker("image", "rm", tag, quiet=True)
        return base
    if not re.fullmatch("[0-9a-f]{64}", key):
        raise ValueError("Invalid package fingerprint")
    wanted = "v1:" + base + ":" + key
    if cached and signature == wanted:
        return cached
    for cap in ("SETUID", "SETGID", "CHOWN", "DAC_OVERRIDE", "FOWNER", "SYS_CHROOT", "KILL"):
        flags += ["--cap-add", cap]
    builder = docker("create", *flags, "--label", LABEL + "=" + str(UID),
                     "--label", APT_LABEL + "=" + wanted, *command, "bake", key,
                     quiet=True).stdout.strip()
    try:
        docker("start", "--attach", builder)
        if docker("inspect", "-f", "{{.State.ExitCode}}", builder, quiet=True).stdout.strip() != "0":
            raise RuntimeError("Offline package image build failed")
        if cached and not running:
            docker("image", "rm", tag, quiet=True)
        # Committing to the tag can leave the previous ID in use until replacement.
        return docker("commit", builder, tag, quiet=True).stdout.strip()
    finally:
        docker("rm", "-f", builder, quiet=True)


def create_container(image, name):
    network = "none"
    startup = []
    if name == GATE:
        ensure_uplink()
        network = UPLINK
        # No external traffic until both namespaces have their final policy.
        startup = ["fixture"]
    flags = ["--detach", "--name", name, "--hostname", name, "--label", LABEL + "=" + str(UID),
             "--network", network, "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
             "--sysctl", "net.ipv6.conf.all.disable_ipv6=1"]
    flags += encoded_mount(SOURCE, "/pilot", readonly=True)
    if name == FIXTURE:
        docker("run", *flags, "--user", "{}:{}".format(UID, GID),
               "--entrypoint", "/usr/bin/python3", image, "/pilot/synthetic-endpoint.py",
               quiet=True)
        return
    for cap in ("AUDIT_WRITE", "SETUID", "SETGID", "DAC_OVERRIDE", "SYS_CHROOT", "CHOWN", "FOWNER", "KILL"):
        flags += ["--cap-add", cap]
    if name == AGENT:
        store = apt_store(image)
        image = apt_image(image, store)
        flags += encoded_mount(store, APT_TARGET)
        startup = ["restore-apt"]
        flags += compute_flags()
        flags += encoded_mount(STAGE / "anchor", "/run/grant-transfer", propagation="rslave")
        flags += encoded_mount(STATE / "agent-resolv.conf", "/etc/resolv.conf", readonly=True)
    else:
        flags += ["--cap-add", "NET_ADMIN", "--cap-add", "NET_RAW", "--device", "/dev/net/tun",
                  "--sysctl", "net.ipv4.ip_forward=1"]
        resolv = STATE / "gateway-resolv.conf"
        data_file(resolv, "".join("nameserver " + ip + "\n" for ip in dns_policy.BOOTSTRAP))
        os.chmod(str(resolv), 0o644)
        flags += encoded_mount(resolv, "/etc/resolv.conf", readonly=True)
        provision_path(STATE / "mihomo-data")
        flags += encoded_mount(STATE / "mihomo-data", "/var/lib/pilot-mihomo")
        flags += encoded_mount(ROOT.parent / "tools/mihomo", "/pilot-mihomo", readonly=True)
        flags += encoded_mount(STATE / "synthetic", "/pilot-config", readonly=True)
    flags += encoded_mount(STATE / "owner-keys", "/run/owner-keys", readonly=True)
    flags += encoded_mount(STATE / name / "sshd.conf", "/run/owner-ssh/sshd.conf", readonly=True)
    flags += encoded_mount(STATE / name / "identity", "/root/pilot-identity", readonly=True)
    flags += encoded_mount(STATE / name / "home", HOME)
    excluded = {GID, 0}
    try:
        excluded.add(__import__("grp").getgrnam("docker").gr_gid)
    except KeyError:
        pass
    if Path("/var/run/docker.sock").exists():
        excluded.add(Path("/var/run/docker.sock").stat().st_gid)
    groups = ",".join(str(group) for group in os.getgroups() if group not in excluded)
    docker("run", *flags, "--entrypoint", "/bin/bash", image, "/pilot/ssh-entry.sh",
           ACCOUNT.pw_name, UID, GID, HOME, groups or "-", *startup, quiet=True)
    if name == AGENT:
        try:
            docker("exec", AGENT, "bash", "-c",
                   "for i in {1..9000}; do test -s /run/sshd.pid && exit 0; sleep .2; done; exit 1")
        except subprocess.CalledProcessError:
            docker("logs", "--tail", "30", AGENT)
            raise RuntimeError("Agentspace startup or APT restore failed. Saved packages retained.")
    if name == GATE:
        docker("exec", GATE, "bash", "-c",
               "for i in {1..100}; do test -e /run/gateway-ready && exit 0; sleep .1; done; exit 1")


def compute_flags():
    flags = ["--cpuset-cpus", ",".join(map(str, sorted(os.sched_getaffinity(0))))]
    for entry in Path("/proc/self/cgroup").read_text().splitlines():
        _, controllers, group_path = entry.split(":", 2)
        if controllers == "" or "memory" in controllers.split(","):
            cgroup = Path("/sys/fs/cgroup")
            if controllers:
                cgroup = cgroup / "memory"
            variable = "memory.limit_in_bytes" if controllers else "memory.max"
            for parent in (cgroup / group_path.lstrip("/"), *(
                    cgroup / group_path.lstrip("/")).parents):
                if parent != cgroup and cgroup not in parent.parents:
                    break
                limit = parent / variable
                if limit.is_file():
                    value = limit.read_text().strip()
                    if value.isdigit() and int(value) < 2 ** 60:
                        flags += ["--memory", value]
                        break
    # Preserve scheduler-controlled AMD assignments if a scheduler provided one.
    if os.access("/dev/kfd", os.R_OK | os.W_OK) and "ROCR_VISIBLE_DEVICES" not in os.environ:
        render_nodes = []
        for device in sorted(Path("/dev/dri").glob("renderD*")):
            vendor = Path("/sys/class/drm") / device.name / "device/vendor"
            if vendor.is_file() and vendor.read_text().strip() == "0x1002":
                try:
                    fd = os.open(str(device), os.O_RDWR | os.O_NONBLOCK)
                except OSError:
                    continue
                else:
                    os.close(fd)
                    render_nodes.append(str(device))
        if render_nodes:
            for device in ["/dev/kfd"] + render_nodes:
                flags.extend(["--device", device])
    gpu_tool = shutil.which("nvidia-smi")
    if gpu_tool:
        result = subprocess.run([gpu_tool, "--query-gpu=uuid", "--format=csv,noheader"],
                                stdout=subprocess.PIPE, universal_newlines=True, timeout=10)
        if result.returncode == 0:
            available = [line.strip() for line in result.stdout.splitlines()
                         if re.fullmatch(r"GPU-[0-9a-fA-F-]+", line.strip())]
            allocation = os.environ.get("CUDA_VISIBLE_DEVICES")
            if allocation is not None:
                requested = set(allocation.split(","))
                available = [gpu for index, gpu in enumerate(available)
                             if gpu in requested or str(index) in requested]
            if available:
                flags.extend(["--gpus", '"device={}"'.format(",".join(available)),
                              "--env", "NVIDIA_DRIVER_CAPABILITIES=compute,utility"])
    return flags


def link_between(image, router, peer, *arguments):
    target, _, _ = generation(peer)
    route, _, _ = generation(router)
    flags = ["--network", "container:" + route, "--pid", "container:" + target,
             "--cap-drop", "ALL", "--cap-add", "SYS_ADMIN", "--cap-add", "NET_ADMIN",
             "--cap-add", "SYS_PTRACE", "--security-opt", "no-new-privileges"]
    docker("run", "--rm", *flags, *encoded_mount(SOURCE / "link.sh", "/link.sh", readonly=True),
           "--entrypoint", "/bin/bash", image, "/link.sh", *arguments, quiet=True)


def link(image, peer, *arguments):
    link_between(image, GATE, peer, *arguments)


def proxy(action):
    docker("exec", GATE, "/bin/bash", "/pilot/mihomo-control.sh", action)


def reconcile():
    if (STATE / "paused").exists():
        return
    if not all((read_container(name) or {}).get("State", {}).get("Running")
               for name in (AGENT, GATE)):
        for name in (AGENT, FIXTURE, GATE):
            remove(name)
        up()
        restore()
    else:
        key_sync()
        shell_aliases()
        grants = grant_db()
        recover_pending(grants)
        settings = proxy_settings()
        configure_network(real_profile(settings["profiles"][settings["active"]]))
        hold = STATE / "proxy-held"
        if not hold.exists():
            proxy("start")
        elif hold.read_text().strip() == "rollback failed":
            proxy("stop")
        retry_grants(grants)


def profile_config(filename, exceptions):
    if real_profile(filename):
        config = json.loads((STATE / "real-profiles" / filename).read_text())
        helper = __import__("live_profile")
        return helper.build_profile(config)
    base = (SOURCE / "synthetic-mihomo.yaml").read_text().split("rules:", 1)[0]
    # This pilot accepts only its own two credential-free YAML fixtures.
    rules = (SOURCE / filename).read_text()
    if filename == "allow.yaml":
        for item in exceptions:
            address, protocol, port = item["address"], item["protocol"], item["port"]
            exception = "  - AND,((IP-CIDR,{}/32),(NETWORK,{}),(DST-PORT,{})),DIRECT\n".format(
                address, protocol, port)
            rules = rules.replace("  - MATCH,REJECT\n", exception + "  - MATCH,REJECT\n")
    return "external-controller: 127.0.0.1:9090\nport: 7890\n" + base + rules


def real_profile(filename):
    return filename.startswith("real-") and filename.endswith(".json")


def proxy_settings():
    path = STATE / "proxy-settings.json"
    if path.exists():
        return json.loads(path.read_text())
    return {"active": "allow", "profiles": {"allow": "allow.yaml", "deny": "deny.yaml"},
            "exceptions": []}


def apply_profile(settings):
    config = STATE / "synthetic/config.yaml"
    previous = config.read_text()
    profile = settings["profiles"][settings["active"]]
    old_settings = proxy_settings()
    was_real = real_profile(old_settings["profiles"][old_settings["active"]])
    use_real = real_profile(profile)
    candidate = profile_config(profile, settings["exceptions"])
    draft = config.with_name("check.yaml")
    try:
        data_file(draft, candidate)
        checked = subprocess.run(["docker", "exec", GATE, "/pilot-mihomo", "-d",
                                  "/var/lib/pilot-mihomo", "-f", "/pilot-config/check.yaml", "-t"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if checked.returncode:
            raise ValueError("Mihomo rejected the candidate YAML.")
    finally:
        if draft.exists():
            draft.unlink()
    data_file(STATE / "proxy-generation", str(time.time_ns() if hasattr(time, "time_ns") else time.time()) + "\n")
    def reload_rules(config_data):
        docker("exec", GATE, "curl", "-fsS", "--max-time", "4", "-X", "DELETE",
               "http://127.0.0.1:9090/connections", quiet=True)
        result = subprocess.run(["docker", "exec", "-i", GATE, "curl", "-fsS",
                                 "--max-time", "6", "-X", "PUT", "-H",
                                 "Content-Type: application/json", "--data-binary", "@-",
                                 "http://127.0.0.1:9090/configs?force=true"],
                                input=json.dumps({"payload": config_data}),
                                universal_newlines=True, check=True)
        docker("exec", GATE, "ip", "route", "replace", "default", "dev", "mihomo",
               "table", "105", "metric", "100", quiet=True)
        docker("exec", GATE, "curl", "-fsS", "--max-time", "4", "-X", "DELETE",
               "http://127.0.0.1:9090/connections", quiet=True)
        return result
    try:
        configure_network(use_real)
        # Hot reload closes active connections without replacing either shell.
        reload_rules(candidate)
        data_file(config, candidate)
        data_file(STATE / "proxy-settings.json", json.dumps(settings, indent=2) + "\n")
    except BaseException:
        try:
            data_file(config, previous)
            configure_network(was_real, force=True)
            try:
                reload_rules(previous)
            except (OSError, subprocess.SubprocessError):
                proxy("stop")
                proxy("start")
            proxy("status")
        except BaseException:
            # Never keep serving a candidate after a failed rollback.
            try:
                data_file(STATE / "proxy-held", "rollback failed\n")
            finally:
                proxy("stop")
            raise RuntimeError("Profile rollback failed. Mihomo held down pending owner recovery.")
        raise
    hold = STATE / "proxy-held"
    if hold.exists():
        hold.unlink()


def private_url():
    if not sys.stdin.isatty():
        raise ValueError("Run profile add in an interactive SSH session for private URL entry.")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            return getpass.getpass("Mihomo HTTPS subscription URL (hidden): ")
        except getpass.GetPassWarning:
            raise ValueError("Terminal cannot hide input. Use an interactive SSH session.") from None


def import_live_profile(name, url):
    ensure_uplink()
    dns_flags = dns_policy.docker_dns_flags()
    reader = subprocess.run(
        ["docker", "run", "--pull=never", "--rm", "-i", "--network", UPLINK, *dns_flags,
         "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
         "--user", "{}:{}".format(UID, GID)] +
        encoded_mount(SOURCE / "fetch-profile.py", "/fetch-profile.py", readonly=True) +
        ["--entrypoint", "/usr/bin/python3", here_image(), "/fetch-profile.py"],
        input=url.encode(), stdout=subprocess.PIPE, check=True)
    helper = __import__("live_profile")
    validated = helper.read_profile(reader.stdout)
    filename = "real-" + name + ".json"
    provision_path(STATE / "real-profiles")
    data_file(STATE / "real-profiles" / filename, json.dumps(validated))
    return filename


def manage_profiles(action, name):
    settings = proxy_settings()
    if action == "list":
        print(json.dumps({"active": settings["active"], "profiles": settings["profiles"]}, indent=2))
        return
    if not name or not re.fullmatch(r"[a-zA-Z0-9_-]+", name):
        raise ValueError("Provide a profile name")
    if action == "add":
        if name in settings["profiles"]:
            raise ValueError("Profile name already exists")
        url = private_url()
        if url in (PROFILE_URL + "allow.yaml", PROFILE_URL + "deny.yaml"):
            filename = url.rsplit("/", 1)[1]
            # The built-in profiles are local even while the fixture is off.
            if not (SOURCE / filename).is_file():
                raise ValueError("Missing built-in profile")
        else:
            filename = import_live_profile(name, url)
        settings["profiles"][name] = filename
        data_file(STATE / "proxy-settings.json", json.dumps(settings, indent=2) + "\n")
    elif action == "use":
        if name not in settings["profiles"]:
            raise ValueError("Unknown profile")
        settings["active"] = name
        apply_profile(settings)
    elif action == "remove":
        filename = settings["profiles"].get(name)
        if filename is None:
            raise ValueError("Unknown profile")
        if name in ("allow", "deny") or settings["active"] == name:
            raise ValueError("Switch profiles before removing one. Built-in profiles are retained.")
        del settings["profiles"][name]
        data_file(STATE / "proxy-settings.json", json.dumps(settings, indent=2) + "\n")
        if real_profile(filename):
            (STATE / "real-profiles" / filename).unlink()
    else:
        raise ValueError("Expected profile add, list, use or remove")


def network_exceptions(action, address, port, protocol, persistent):
    settings = proxy_settings()
    if action == "list":
        print(json.dumps(settings["exceptions"], indent=2))
        return
    if address != "198.51.100.2" or port != 18080 or protocol != "tcp":
        raise ValueError("Synthetic exceptions can reach only 198.51.100.2 TCP port 18080")
    existing = settings["exceptions"]
    settings["exceptions"] = []
    if action == "allow":
        settings["exceptions"].append({"address": address, "port": port, "protocol": protocol,
                                       "persistent": persistent})
    elif action != "revoke" or not existing:
        raise ValueError("No matching exception to revoke")
    apply_profile(settings)


def flow_table(source):
    result = docker("exec", GATE, "curl", "-fsS", "--max-time", "5",
                    "http://127.0.0.1:9090/connections", quiet=True)
    entries = []
    for item in json.loads(result.stdout).get("connections") or []:
        meta = item["metadata"]
        kind = "agent" if meta["sourceIP"] == "198.19.0.1" else "host"
        if source and kind != source:
            continue
        entries.append({"source": kind, "destination": meta.get("host") or meta["destinationIP"],
                        "port": meta["destinationPort"], "rule": item.get("rule"),
                        "route": item.get("chains"), "upload": item.get("upload"),
                        "download": item.get("download")})
    print(json.dumps(entries, indent=2))


def agent_firewall(image, mode, blocked):
    # Join only the network namespace. No additional capability in Agentspace.
    docker("run", "--rm", "--network", "container:" + generation(AGENT)[0],
           "--cap-drop", "ALL", "--cap-add", "NET_ADMIN", "--cap-add", "NET_RAW",
           "--security-opt", "no-new-privileges", "--read-only",
           *encoded_mount(SOURCE / "network-policy.sh", "/policy.sh", readonly=True),
           "--entrypoint", "/bin/bash", image, "/policy.sh", "agent", mode, *blocked)


def configure_network(real, force=False):
    mode = "public" if real else "fixture"
    blocked = list(__import__("live_profile").RESERVED_RANGES)
    marker = STATE / "network.json"
    fixture = read_container(FIXTURE)
    desired = {"mode": mode, "blocked": blocked, "agent": list(generation(AGENT)),
               "gate": list(generation(GATE))}
    if not real and fixture and fixture["State"]["Running"]:
        desired["fixture"] = list(generation(FIXTURE))
    if (not force and marker.exists() and json.loads(marker.read_text()) == desired and
            ((real and not fixture) or (not real and "fixture" in desired))):
        return
    image = here_image()
    if marker.exists():
        marker.unlink()
    docker("exec", GATE, "bash", "/pilot/network-policy.sh", "gate", mode, *blocked)
    agent_firewall(image, mode, blocked)
    if real:
        if fixture:
            remove(FIXTURE)
    else:
        if "fixture" not in desired:
            if fixture:
                remove(FIXTURE)
            create_container(image, FIXTURE)
            desired["fixture"] = list(generation(FIXTURE))
        if not interface_present("test0"):
            link(image, FIXTURE, "test0", "server0", "192.0.2.1/30", "192.0.2.2/30", "198.51.100.2/32")
    if not interface_present("gate0"):
        link(image, AGENT, "gate0", "agent0", "198.19.0.2/30", "198.19.0.1/30", "")
    data_file(marker, json.dumps(desired, sort_keys=True) + "\n")


def interface_present(name):
    return subprocess.run(["docker", "exec", GATE, "test", "-d", "/sys/class/net/" + name],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def setup_gateway(real):
    configure_network(real, force=True)
    if not (STATE / "proxy-held").exists():
        proxy("start")


def remove(name):
    if read_container(name):
        docker("container", "rm", "--force", name, quiet=True)


def up():
    image = here_image()
    initialize(image)
    for name in (AGENT, GATE, FIXTURE):
        if read_container(name):
            raise ValueError("A pilot container already exists. Use status or down explicitly.")
    settings = proxy_settings()
    real = real_profile(settings["profiles"][settings["active"]])
    try:
        for name in (GATE, AGENT):
            create_container(image, name)
        setup_gateway(real)
        for name in (AGENT, GATE):
            generation(name)
    except BaseException:
        for name in (AGENT, FIXTURE, GATE):
            remove(name)
        raise
    print("Proxygate is running with {}.".format("its internet uplink" if real else "the synthetic upstream"))


def under(path, parent):
    return path == parent or path.startswith(parent.rstrip("/") + "/")


def overlap(first, second):
    return under(first, second) or under(second, first)


def check_grant(raw, mode):
    path = Path(raw)
    if not path.is_absolute() or path.resolve(strict=True) != path or str(path) != raw:
        raise ValueError("Use a canonical absolute directory path without symlinks.")
    if any(ord(char) < 32 for char in raw):
        raise ValueError("The path contains control characters.")
    docker_root = docker("info", "--format", "{{.DockerRootDir}}", quiet=True).stdout.strip()
    if raw == "/" or any(overlap(raw, protected) for protected in RESERVED + (docker_root,)):
        raise ValueError("The path overlaps protected system or pilot data.")
    meta = path.stat()
    permissions = os.R_OK | os.X_OK | (os.W_OK if mode == "rw" else 0)
    if not stat.S_ISDIR(meta.st_mode) or not os.access(str(path), permissions):
        raise ValueError("Your host account cannot access this directory in the requested mode.")
    for entry in Path("/proc/self/mountinfo").read_text().splitlines():
        mount = re.sub(r"\\([0-7]{3})", lambda item: chr(int(item[1], 8)), entry.split()[4])
        if mount != raw and under(mount, raw):
            raise ValueError("The source contains a nested mount.")
    return meta


def grant_db():
    file = STATE / "grants.json"
    return json.loads(file.read_text()) if file.exists() else {}


def save_grants(grants):
    data_file(STATE / "grants.json", json.dumps(grants, indent=2, sort_keys=True) + "\n")


def mounted(path):
    table = docker("exec", AGENT, "cat", "/proc/self/mountinfo", quiet=True).stdout
    return any(path == re.sub(r"\\([0-7]{3})", lambda item: chr(int(item[1], 8)),
                              line.split()[4]) for line in table.splitlines())


def remove_mount(path):
    target = generation(AGENT)
    if mounted(path):
        shared_helper(here_image(), ["revoke", path], target=target[0])
    if generation(AGENT) != target or mounted(path):
        raise RuntimeError("Failed to verify revocation")


def grant(path, mode, persistent, grants, restoring=False):
    meta = check_grant(path, mode)
    for existing in grants:
        if (existing != path or not restoring) and overlap(path, existing):
            raise ValueError("Folder overlaps an existing grant.")
    if restoring and grants[path]["identity"] != [meta.st_dev, meta.st_ino]:
        raise ValueError("The persistent folder changed identity.")
    target = generation(AGENT)
    grants[path] = {"mode": mode, "persistent": persistent, "generation": list(target),
                    "state": "restoring" if restoring else "pending",
                    "identity": [meta.st_dev, meta.st_ino]}
    save_grants(grants)
    try:
        shared_helper(here_image(), ["grant", path, "slot", mode, meta.st_dev, meta.st_ino],
                      target=target[0], origin=(path, mode == "ro"), propagation=True)
        if target != generation(AGENT) or not mounted(path):
            raise RuntimeError("Cannot verify the live grant")
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError):
        if generation(AGENT) == target:
            remove_mount(path)
        if not restoring:
            del grants[path]
        else:
            grants[path]["state"] = "unavailable"
        save_grants(grants)
        raise
    grants[path]["state"] = "active"
    save_grants(grants)
    print("{} {} {}".format(path, mode, "persistent" if persistent else "temporary"))


def retry_grants(grants):
    # Only previously committed, persistent grants may be retried. The original
    # identity survives a missing source, a replacement and interrupted restore.
    for path, record in list(grants.items()):
        if not record["persistent"] or record["state"] != "unavailable":
            continue
        previous = record.get("reason")
        try:
            meta = Path(path).lstat()
            if [meta.st_dev, meta.st_ino] != record["identity"]:
                reason = "source identity changed"
            else:
                grant(path, record["mode"], True, grants, restoring=True)
                continue
        except FileNotFoundError:
            reason = "waiting for source"
        except (ValueError, OSError, RuntimeError, subprocess.SubprocessError):
            reason = "validation or mount failed"
        if previous != reason or grants[path].get("reason") != reason:
            grants[path]["reason"] = reason
            save_grants(grants)
            if previous != reason:
                print("Grant unavailable {} ({})".format(path, reason), file=sys.stderr)


def restore():
    grants = grant_db()
    for path, record in list(grants.items()):
        if not record["persistent"] or record["state"] in ("revoking", "pending"):
            del grants[path]
        else:
            record["state"] = "unavailable"
    save_grants(grants)
    retry_grants(grants)


def strict_revoke(path, grants):
    before = generation(AGENT)
    grants[path]["state"] = "revoking"
    save_grants(grants)
    remove(AGENT)
    if read_container(AGENT):
        raise RuntimeError("Old agent container is still present")
    image = here_image()
    try:
        create_container(image, AGENT)
        settings = proxy_settings()
        configure_network(real_profile(settings["profiles"][settings["active"]]), force=True)
        if generation(AGENT) == before or mounted(path):
            raise RuntimeError("Cannot verify replacement and revocation")
        restore()
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError):
        remove(AGENT)
        raise
    print("Revoked and replaced the agent session. Previously copied data is unaffected.")


def recover_pending(grants):
    for path, record in list(grants.items()):
        if record["state"] in ("pending", "restoring"):
            if list(generation(AGENT)) == record["generation"]:
                remove_mount(path)
            if record["state"] == "restoring" and record["persistent"]:
                record["state"] = "unavailable"
            else:
                del grants[path]
            save_grants(grants)


def relay(name):
    if name not in (AGENT, GATE):
        raise ValueError("Unknown SSH endpoint")
    key_sync()
    if name == AGENT:
        shell_aliases()
    generation(name)
    os.execvp("docker", ["docker", "exec", "-i", "--user", "{}:{}".format(UID, GID), name,
                        "/usr/bin/python3", "/pilot/stream-ssh.py"])


def storage_identity():
    return run(["findmnt", "-n", "-o", "SOURCE,FSTYPE,UUID", "-T", ROOT],
               quiet=True).stdout.strip()


def validate_storage():
    # Check the marker before creating any directory, lock or key snapshot.
    marker = STATE / "filesystem"
    if not marker.is_file():
        raise RuntimeError("Waiting for initialized pilot storage (filesystem marker absent)")
    for path in (STATE, marker):
        meta = path.lstat()
        expected = stat.S_ISDIR if path == STATE else stat.S_ISREG
        if not expected(meta.st_mode) or meta.st_uid != UID or meta.st_mode & 0o077:
            raise RuntimeError("Unexpected storage owner, permissions or type")
    actual = storage_identity()
    if not actual or marker.read_text().strip() != actual:
        raise RuntimeError("Pilot storage filesystem changed. Waiting for the expected volume.")
    return actual


def main():
    if UID == 0 or not re.fullmatch(r"[a-zA-Z0-9_.-]+", ACCOUNT.pw_name):
        raise SystemExit("Run as the ordinary host account")
    if sys.argv[1:2] == ["host-proxy"]:
        os.execv(sys.executable, [sys.executable, str(SOURCE / "host-proxy.py"), GATE,
                                 str(STATE / "proxy-generation")] + sys.argv[2:])
    parser = argparse.ArgumentParser(prog=CLI_NAME, description=__doc__)
    parser.add_argument("action", choices=("up", "down", "status", "doctor", "proxy", "ssh", "keys", "reconcile",
                                           "grant", "revoke", "list", "profile", "network", "flows", "shell-sync",
                                           "packages", "dns"))
    parser.add_argument("argument", nargs="?")
    parser.add_argument("operand", nargs="?")
    parser.add_argument("--port", type=int, default=18080)
    parser.add_argument("--protocol", default="tcp")
    parser.add_argument("--source", choices=("agent", "host"))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--ro", action="store_true")
    mode.add_argument("--rw", action="store_true")
    lifetime = parser.add_mutually_exclusive_group()
    lifetime.add_argument("--persist", action="store_true")
    lifetime.add_argument("--temporary", action="store_true")
    parser.add_argument("--strict", action="store_true")
    parser.add_argument("--json", action="store_true", help="machine-readable status")
    args = parser.parse_args()
    if args.json and args.action != "status":
        parser.error("--json is only valid for status")
    if args.action == "status":
        import health
        sys.exit(health.show(sys.modules[__name__], args.json))
    marker = STATE / "filesystem"
    if args.action == "doctor":
        print("Host {} kernel {} UID:GID {}:{}".format(HOST, os.uname().release, UID, GID))
        print("Storage", validate_storage() if marker.exists() else storage_identity() + " (uninitialized)")
        docker("info", "--format", "Docker storage {{.DockerRootDir}} ({{.Driver}})")
        print("Image {}".format(here_image()))
        print("Compute options {}".format(compute_flags()))
        return
    if args.action != "up" or marker.exists():
        validate_storage()
    if args.action == "ssh":
        relay(args.argument)
    if args.action == "dns":
        if args.argument not in (None, "show", "check") or args.operand:
            parser.error("expected dns show or dns check")
        dns_policy.describe()
        if args.argument == "check":
            docker("exec", "--user", "{}:{}".format(UID, GID), generation(GATE)[0],
                   "/usr/bin/python3", "-IB", "/pilot/dns_policy.py")
            print("Gateway check passed. Use {} verify-network for the agent path.".format(CLI_NAME))
        return
    if args.action == "packages" and args.argument in (None, "list") and not args.operand:
        docker("exec", "--user", "0", generation(AGENT)[0], "/usr/bin/python3",
               "-IB", "/pilot/apt-store.py", "list")
        return
    if args.action == "keys":
        for name in (AGENT, GATE):
            fields = (STATE / name / "identity/ssh_host_ed25519_key.pub").read_text().split()
            print(name, *fields[:2])
        return
    if args.action == "up" and not marker.exists():
        if STATE.exists() and any(STATE.iterdir()):
            raise RuntimeError("Existing state has no storage marker. Check the selected volume.")
        provision_path(STATE)
        data_file(marker, storage_identity() + "\n")
    with (STATE / "owner.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        validate_storage()
        if args.action == "packages":
            if args.argument != "build" or args.operand:
                parser.error("expected packages list or packages build")
            base = here_image()
            print("Agentspace image", apt_image(base, apt_store(base), generation(AGENT)[0]))
        elif args.action == "up":
            for flag in ("paused", "proxy-held"):
                if (STATE / flag).exists():
                    (STATE / flag).unlink()
            up()
            restore()
        elif args.action == "down":
            data_file(STATE / "paused", "yes\n")
            for name in (AGENT, FIXTURE, GATE):
                remove(name)
        elif args.action == "reconcile":
            reconcile()
        elif args.action == "proxy":
            if args.argument not in ("start", "stop", "crash", "status"):
                parser.error("expected proxy start, stop, crash or status")
            hold = STATE / "proxy-held"
            if args.argument in ("stop", "crash"):
                data_file(hold, "yes\n")
            proxy(args.argument)
            if args.argument == "start" and hold.exists():
                hold.unlink()
        elif args.action == "shell-sync":
            shell_startup()
            shell_aliases()
        elif args.action == "profile":
            manage_profiles(args.argument, args.operand)
        elif args.action == "network":
            network_exceptions(args.argument, args.operand, args.port, args.protocol, args.persist)
        elif args.action == "flows":
            flow_table(args.source)
        elif args.action in ("grant", "revoke", "list"):
            grants = grant_db()
            recover_pending(grants)
            path = args.argument
            if args.action == "grant":
                if not path or not (args.ro or args.rw):
                    parser.error("grant requires an absolute path and --ro or --rw")
                grant(path, "rw" if args.rw else "ro", args.persist, grants)
            elif args.action == "revoke":
                if path not in grants:
                    parser.error("No grant for that path")
                if args.strict:
                    if not sys.stdin.isatty() or input("End all agent sessions for strict revocation? [y/N] ").lower() != "y":
                        print("Cancelled")
                        return
                    strict_revoke(path, grants)
                else:
                    grants[path]["state"] = "revoking"
                    save_grants(grants)
                    remove_mount(path)
                    del grants[path]
                    save_grants(grants)
                    print("Revoked. Existing open handles can remain accessible.")
            else:
                print(json.dumps(grants, indent=2, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as error:
        print("Docker pilot: {}".format(error), file=sys.stderr)
        sys.exit(1)
