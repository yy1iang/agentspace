"""Local regression checks for the installer. No daemon, network or real installation needed."""
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tarfile
import tempfile
import types
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
DIST = HERE.parent / "dist"
sys.path.insert(0, str(HERE.parents[1] / "agentspace/docker"))
import dns_policy


class Package(unittest.TestCase):
    def test_alidns_profile(self):
        self.assertEqual(dns_policy.docker_dns_flags(), ["--dns", "223.5.5.5", "--dns", "223.6.6.6"])
        bundle = DIST / "agent-space-1.5.0-linux-amd64.tar.gz"
        with tempfile.TemporaryDirectory() as folder, tarfile.open(bundle) as tar:
            for member in tar:
                name = member.name.split("/", 2)[-1]
                if name in ("live_profile.py", "dns_policy.py") or name.startswith("yaml/"):
                    dest = Path(folder) / name
                    self.assertIn(Path(folder).resolve(), dest.resolve().parents)
                    dest.parent.mkdir(exist_ok=True)
                    dest.write_bytes(tar.extractfile(member).read())
            # Exercise the packaged implementation and bundled YAML parser in isolation.
            subprocess.run([sys.executable, "-IB", "-c", r"""
import sys
sys.path.insert(0, sys.argv[1])
import live_profile, yaml
profile = live_profile.read_profile("dns: {nameserver: [other.invalid]}\nrules: ['MATCH,DIRECT']")
cfg = yaml.safe_load(live_profile.build_profile(profile))
assert cfg["dns"]["default-nameserver"] == ["223.5.5.5", "223.6.6.6"]
assert cfg["dns"]["nameserver"] == ["https://223.5.5.5/dns-query", "https://dns.alidns.com/dns-query"]
assert cfg["rules"][-1] == "MATCH,DIRECT"
""", folder], check=True)

    def test_dns_check(self):
        fail = types.SimpleNamespace(returncode=6, stdout="000 ")
        ok = types.SimpleNamespace(returncode=0, stdout="200 101.6.15.130")
        fake = types.SimpleNamespace(returncode=0, stdout="200 198.18.1.3")
        with patch("subprocess.run", side_effect=[fail, ok]) as fetch:
            dns_policy.check()
            for call, host in zip(fetch.call_args_list, ("223.5.5.5", "dns.alidns.com")):
                argv = call[0][0]
                self.assertEqual(argv[argv.index("--doh-url")+1], "https://" + host + "/dns-query")
                self.assertIn("mirrors.tuna.tsinghua.edu.cn", argv[-1])
        with patch("subprocess.run", side_effect=[fake, fail]), self.assertRaises(SystemExit):
            dns_policy.check()

    def test_dns_activation(self):
        deploy = runpy.run_path(str(HERE / "install.py"))["deploy"]
        args = types.SimpleNamespace(action="upgrade", confirm_replace=True,
                                     check_dns=True, offline=False)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            old = root / "releases/v1"
            old.mkdir(parents=True)
            target = root / "releases/v2"
            target.mkdir(parents=True)
            (root / "current").symlink_to(old)
            saved = old / "dns-preset"
            saved.write_text("global\n")
            calls = []
            def command(path, action, *args, **kwargs):
                if path == "docker":
                    self.assertIn("--pull=never", args)
                    self.assertIn("--read-only", args)
                    self.assertEqual([args[i+1] for i, x in enumerate(args) if x == "--dns"],
                                     ["223.5.5.5", "223.6.6.6"])
                    raise subprocess.CalledProcessError(1, "docker")
                calls.append((action, (root / "current").resolve()))
                if calls[-1] == ("up", target):
                    raise RuntimeError("startup failed")
            deploy.__globals__.update(build=lambda *a: target, verify_release=lambda *a: None,
                                      freeze=lambda *a: None, register=lambda *a: None, cmd=command)
            info, m = {"cli":"asctl"}, {"release":"v2"}
            with patch("subprocess.run", side_effect=subprocess.CalledProcessError(1,"docker")):
                (target / "image-id").write_text("sha256:" + "a"*64)
                (target / "docker/src").mkdir(parents=True)
                (target / "docker/src/dns_policy.py").touch()
                with self.assertRaisesRegex(ValueError, "validation failed"):
                    deploy(root, info, args, m)
            self.assertEqual(calls, [])
            self.assertEqual((root / "current").resolve(), old)
            self.assertEqual(saved.read_text().strip(), "global")
            self.assertFalse((target / "dns-preset").exists())
            args.check_dns, args.offline = False, True
            with patch("subprocess.run") as run, self.assertRaisesRegex(RuntimeError, "startup failed"):
                deploy(root, info, args, m)
            self.assertEqual(run.call_count, 1)
            self.assertEqual(calls, [("down", old), ("up", target), ("up", old)])
            self.assertEqual((root / "current").resolve(), old)
            self.assertEqual(saved.read_text().strip(), "global")
            self.assertFalse((target / "dns-preset").exists())

    def test_offline_image_creation(self):
        install = runpy.run_path(str(HERE / "install.py"))
        with tempfile.TemporaryDirectory() as folder:
            archive = Path(folder) / "input with spaces.tar.gz"
            archive.write_bytes(b"verified local archive")
            def check(*args, **kwargs):
                self.assertEqual(args[:3], ("docker", "image", "import"))
                self.assertEqual(args[-2:], ("-", "fixture:local"))
                self.assertIn("LABEL owner=123", args)
                self.assertEqual(kwargs["stdin"].read(), archive.read_bytes())
            install["import_image"].__globals__["cmd"] = check
            install["import_image"](archive, "fixture:local", "owner=123")
        pilot = runpy.run_path(str(HERE.parents[1] / "agentspace/docker/pilot.py"))
        pilot["docker"].__globals__["run"] = lambda argv, quiet: argv
        for action in ("run", "create"):
            self.assertEqual(pilot["docker"](action, "sha256:fixture"),
                             ["docker", action, "--pull=never", "sha256:fixture"])
        self.assertEqual(pilot["docker"]("network", "create", "probe"),
                         ["docker", "network", "create", "probe"])

    def test_offline_filesystem(self):
        bundle = DIST / "agent-space-1.5.0-linux-amd64.tar.gz"
        with tarfile.open(bundle) as release:
            prefix = bundle.name[:-7] + "/context/"
            self.assertEqual([f for f in release.getnames() if f.startswith(prefix)],
                             [prefix + "ubuntu-rootfs.tar.gz"])
            data = release.extractfile(prefix + "ubuntu-rootfs.tar.gz").read()
        with tarfile.open(fileobj=io.BytesIO(data)) as fs:
            paths = {m.name: m for m in fs}
            for name in ("usr/sbin/sshd", "usr/bin/apt-get", "usr/bin/python3",
                         "usr/bin/bash", "var/lib/dpkg/status"):
                self.assertIn(name, paths)
            self.assertFalse(any(name.startswith(("etc/ssh/ssh_host_", "pilot/", "root/.ssh/",
                                                   "home/", "build-packages/")) for name in paths))
            for name in ("etc/machine-id", "etc/hostname", "etc/hosts", "etc/resolv.conf"):
                self.assertEqual(paths[name].size, 0)

    def test_apt_transaction(self):
        apt = runpy.run_path(str(HERE.parents[1] / "agentspace/docker/apt-store.py"))
        with tempfile.TemporaryDirectory() as folder:
            store = Path(folder)
            manifest, pending = store / "installed.json", store / "pending.json"
            current = {"fixture:all": "1"}
            apt["save"].__globals__.update(STORE=store, MANIFEST=manifest, PENDING=pending,
                                          installed=lambda: current)
            def package(version):
                data = version.encode()
                rec = dict(sha256=hashlib.sha256(data).hexdigest(), version=version)
                apt["archive"](rec).write_bytes(data)
                return {"fixture:all": rec}
            manifest.write_text(json.dumps(package("1")))
            pending.write_text(json.dumps(package("2")))
            with patch("subprocess.check_output", return_value=""):
                apt["save"]()
                self.assertEqual(json.loads(manifest.read_text())["fixture:all"]["version"], "1")
                pending.write_text(json.dumps(package("2")))
                current["fixture:all"] = "2"
                apt["save"]()
                saved = json.loads(manifest.read_text())
                self.assertEqual(saved["fixture:all"]["version"], "2")
                self.assertEqual(len(list(store.glob("*.deb"))), 1)
                current.clear()
                apt["archive"](saved["fixture:all"]).write_bytes(b"corrupt")
                with patch("subprocess.run") as run, self.assertRaisesRegex(RuntimeError, "Damaged"):
                    apt["restore"](saved)
                run.assert_not_called()
                apt["save"]()
                self.assertEqual(json.loads(manifest.read_text()), {})
                self.assertEqual(list(store.glob("*.deb")), [])

    def test_interactive_prompt(self):
        pilot = runpy.run_path(str(HERE.parents[1] / "agentspace/docker/pilot.py"))
        sync = pilot["shell_startup"]
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            sync.__globals__["STATE"] = state
            homes = [state / pilot[role] / "home" for role in ("AGENT", "GATE")]
            for home in homes:
                home.mkdir(parents=True)
                (home / ".bashrc").write_text(pilot["LEGACY_PROMPT"] + "alias ll='ls -alF'\n")
            sync()
            sync()
            for home in homes:
                rc = (home / ".bashrc").read_text()
                self.assertEqual(rc.count(pilot["BASH_PROMPT"]), 1)
                self.assertIn("alias ll=", rc)
                self.assertEqual("host-bash-aliases.bash" in rc, home == homes[0])
                for term, no_color, color in (("xterm-256color", "", "38;5;32"),
                                              ("xterm", "", "34"), ("dumb", "", ""),
                                              ("xterm-256color", "1", "")):
                    prompt = subprocess.check_output(
                        ["bash", "--noprofile", "--norc", "-ic",
                         '. "$HOME/.bash_profile"; printf %s "$PS1"'],
                        env={"HOME": str(home), "PATH": os.defpath, "TERM": term, "NO_COLOR": no_color},
                        stderr=subprocess.DEVNULL, universal_newlines=True)
                    plain = r"\u@\h \w % "
                    if color:
                        self.assertIn(r"\[\e[" + color + r"m\]", prompt)
                        self.assertEqual(prompt.count(r"\["), prompt.count(r"\]"))
                        self.assertTrue(prompt.endswith(r"\[\e[39m\] % "))
                    else:
                        self.assertEqual(prompt, plain)
            (homes[1] / ".bashrc").write_text("PS1='custom> '\n")
            sync()
            self.assertEqual((homes[1] / ".bashrc").read_text(), "PS1='custom> '\n")

    def test_systemd_unit_discovery(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            check = runpy.run_path(str(HERE / "install.py"))["check_names"]
            info = dict(root=str(root), cli="asctl", docker_bin="/usr/bin/docker",
                        id="1"*24, manual=False, unit="agent-space-1000-test", prefix="host")
            checks = []

            def query(*args):
                if args[0] == "docker":
                    return ""
                self.assertEqual(args[:3], ("systemctl", "--user", "list-unit-files"))
                self.assertTrue(all(arg.startswith("--") for arg in args[3:]))
                checks.append(args)
                return listing

            check.__globals__.update(BIN=root, UNITS=root, out=query)
            listing = "agent-space-1000-test2.service enabled enabled\n"
            check(root, info, False)
            self.assertEqual(len(checks), 1)
            for suffix in (".timer", ".service"):
                listing = info["unit"] + suffix + " disabled enabled\n"
                with self.assertRaisesRegex(ValueError, "already has"):
                    check(root, info, False)
            info["manual"] = True
            check(root, info, False)
            self.assertEqual(len(checks), 3)

    def test_archive(self):
        bundle = DIST / "agent-space-1.5.0-linux-amd64.tar.gz"
        checksum = Path(str(bundle) + ".sha256").read_text().split()[0]
        self.assertEqual(hashlib.sha256(bundle.read_bytes()).hexdigest(), checksum)
        with tarfile.open(bundle) as tar:
            files = {}
            for entry in tar:
                prefix, name = entry.name.split("/", 1)
                self.assertEqual(prefix, bundle.name[:-7])
                self.assertNotIn("..", Path(name).parts)
                self.assertFalse(Path(name).is_absolute())
                self.assertTrue(entry.isfile())
                self.assertNotIn(name, files)
                data = tar.extractfile(entry).read()
                if name.endswith(".py"):
                    compile(data, name, "exec")
                if name.endswith((".sh", ".py", ".yaml", ".md")):
                    self.assertNotRegex(data, rb"/Users/|/home/[A-Za-z0-9_-]+/\.ssh/|BEGIN .*PRIVATE KEY|github_pat_[a-zA-Z0-9_]{20,}")
                if name in ("install.py", "install.sh", "client.py", "README.md", "src/runtime.py"):
                    self.assertEqual(data, (HERE / Path(name).name).read_bytes())
                if name == "manifest.json":
                    manifest = json.loads(data)
                else:
                    files[name] = hashlib.sha256(data).hexdigest()
        self.assertEqual(files, manifest["files"])
        self.assertEqual(files["src/apt-store.py"], hashlib.sha256(
            (HERE.parents[1] / "agentspace/docker/apt-store.py").read_bytes()).hexdigest())
        self.assertEqual(manifest["arch"], "amd64")
        self.assertEqual(manifest["version"], "1.5.0")

    def test_tamper(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            check = runpy.run_path(str(HERE / "install.py"))["verified_package"]
            check.__globals__["BASE"] = root
            (root / "file").write_text("first")
            (root / "manifest.json").write_text(json.dumps({
                "version": "1.0.0", "files": {"file": hashlib.sha256(b"first").hexdigest()}}))
            check()
            (root / "file").write_text("changed")
            with self.assertRaisesRegex(ValueError, "Integrity"):
                check()

    def test_launcher_migration(self):
        for suffix in ("", "-lab"):
            with self.subTest(instance=suffix), tempfile.TemporaryDirectory() as folder:
                base = Path(folder).resolve()
                root, public, units = base / "selected root", base / "bin", base / "units"
                for path in (root / "bin", public, units):
                    path.mkdir(parents=True)
                installer = runpy.run_path(str(HERE / "install.py"))
                migrate = installer["migrate_launcher"]
                migrate.__globals__.update(CLI="asctl" + suffix, BIN=public, UNITS=units,
                                          system=lambda *args: None)
                info = dict(root=str(root), cli="agent" + suffix, python=sys.executable,
                            docker_bin="/usr/bin/docker", id="1"*24, manual=False, unit="test")
                old, new = root / "bin/agent", root / "bin/asctl"
                old.write_text(installer["launcher_text"](root, info))
                old_link = public / info["cli"]
                if suffix:
                    old_link.write_text("unrelated program")
                else:
                    old_link.symlink_to(old)
                for path, text in installer["unit_files"](info).items():
                    path.write_text(text)
                shortcut = public / ("asctl" + suffix)
                shortcut.write_text("occupied")
                with self.assertRaisesRegex(ValueError, "already exists"):
                    migrate(root, info)
                self.assertTrue(old.exists())
                shortcut.unlink()
                migrate(root, info)
                installer["register"](root, info)
                self.assertFalse(old.exists())
                self.assertEqual(shortcut.resolve(), new)
                if suffix:
                    self.assertEqual(old_link.read_text(), "unrelated program")
                else:
                    self.assertFalse(old_link.is_symlink())
                self.assertEqual(json.loads((root / "instance.json").read_text())["cli"],
                                 shortcut.name)
                service = (units / "test.service").read_text()
                self.assertIn('ExecStart="{}" reconcile'.format(new), service)
                self.assertIn("ConditionPathExists=" + str(new), service)

    def test_mixed_case_host(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            info = dict(cli="asctl", root=str(root), host="buildnode", user="example", uid=2317,
                        gid=2305, home="/home/example", allocation={}, prefix="buildnode",
                        id="0"*24, manual=True, filesystem="disk")
            (root / "instance.json").write_text(json.dumps(info))
            (root / "image-id").write_text("unused")
            pilot = types.SimpleNamespace(HOST="BuildNode", UID=2317, GID=2305,
                HOME=Path(info["home"]), ACCOUNT=types.SimpleNamespace(pw_name="example"),
                RESERVED=(), storage_identity=lambda: "disk",
                run=lambda *a, **kw: types.SimpleNamespace(stdout="disk"))
            with patch.dict(sys.modules, pilot=pilot), patch.dict("os.environ"), patch.object(sys, "path", list(sys.path)):
                configure = runpy.run_path(str(HERE / "runtime.py"))["configure"]
                configure.__globals__.update(root=root, release=root)
                configure()
                self.assertEqual(pilot.AGENT, "buildnode-agentspace")
                pilot.HOST = "another"
                with self.assertRaisesRegex(RuntimeError, "changed"):
                    configure()


if __name__ == "__main__":
    unittest.main()
