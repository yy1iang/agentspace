"""Host-side launcher. All settings are private and outside the shared source mount."""

import json
import os
from pathlib import Path
import subprocess
import sys

src = Path(__file__).resolve().parent
release = src.parents[1]
root = src.parents[3]
sys.path.insert(0, str(src))
import pilot as p


def configure():
    info = json.loads((root / "instance.json").read_text())
    if (str(root), p.HOST.lower(), p.UID, p.GID, p.ACCOUNT.pw_name, str(p.HOME)) != (
        info["root"],
        info["host"],
        info["uid"],
        info["gid"],
        info["user"],
        info["home"],
    ):
        raise RuntimeError("Installation host, path or account changed")
    os.environ.pop("DOCKER_CONTEXT", None)
    os.environ["DOCKER_HOST"] = "unix:///var/run/docker.sock"
    for key, value in info["allocation"].items():
        os.environ[key] = value
    p.CLI_NAME = info["cli"]
    p.AGENT = info["prefix"] + "-agentspace"
    p.GATE = info["prefix"] + "-proxygate"
    p.FIXTURE = p.GATE + "-fixture"
    p.UPLINK = p.GATE + "-uplink"
    p.STATE = root / "state"
    p.STAGE = p.STATE / "transfer"
    p.LABEL = "io.agentspace.install." + info["id"]
    p.SUPERVISOR = info["unit"] if not info["manual"] else None
    p.BASE_IMAGE = (release / "image-id").read_text().strip()
    p.RESERVED += (str(root), str(p.HOME / ".local/bin"), str(p.HOME / ".config/agent-space"))
    if (
        p.storage_identity() != info["filesystem"]
        or p.storage_identity()
        != p.run(
            ["findmnt", "-n", "-o", "SOURCE,FSTYPE,UUID", "-T", root], quiet=True
        ).stdout.strip()
    ):
        raise RuntimeError("Expected installation filesystem unavailable")
    if (root / "removed").exists():
        raise RuntimeError("Installation removed. Reinstall from the verified archive.")
    return info


if __name__ == "__main__":
    try:
        info = configure()
        if sys.argv[1:] == ["client-info"]:
            p.validate_storage()
            pins = {}
            for name in (p.AGENT, p.GATE):
                pins[name] = (
                    (p.STATE / name / "identity/ssh_host_ed25519_key.pub").read_text().split()[1]
                )
            print(json.dumps({"prefix": info["prefix"], "user": info["user"], "keys": pins}))
        elif sys.argv[1:] == ["verify-network"]:
            import runpy
            import fcntl

            p.validate_storage()
            with (p.STATE / "owner.lock").open("r") as lock:
                fcntl.flock(lock, fcntl.LOCK_SH)
                runpy.run_path(str(src / "verify-network.py"))["verify"](False)
        elif sys.argv[1:] in (["release-anchor"], ["release-anchor", "--remove-images"]):
            p.validate_storage()
            if not (p.STATE / "paused").is_file() or any(
                p.read_container(n) for n in (p.AGENT, p.GATE, p.FIXTURE)
            ):
                raise RuntimeError("Stop this deployment before releasing its anchor")
            if p.host_mount(p.STAGE / "anchor"):
                p.shared_helper(
                    p.here_image(), ["unanchor", p.UID, p.GID], propagation=True, bootstrap=True
                )
            if p.host_mount(p.STAGE / "anchor"):
                raise RuntimeError("Anchor still mounted")
            if "--remove-images" in sys.argv:
                tag, cached, _ = p.apt_cache()
                if cached:
                    p.docker("image", "rm", tag)
        else:
            p.main()
    except (ValueError, KeyError, RuntimeError, OSError, subprocess.SubprocessError) as error:
        sys.exit("Agent Space: {}".format(error))
