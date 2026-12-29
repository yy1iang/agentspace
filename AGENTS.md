# Installing Agent Space as a coding agent

Use this guide when asked to install or maintain Agent Space. Reading this repository alone does not authorize changes to a host. Follow the user's target, instance name, storage choice, connectivity constraints and interruption policy. Read the [operator guide](agent-space/installer/README.md) before changing a deployment.

## 1. Establish where to work

- **Workstation** — download a release, transfer files, prepare SSH aliases and optionally run the Mac dashboard. Keep private keys here.
- **Trusted Linux host** — run the installer and owner CLI as the intended ordinary user. Never use sudo, log in as root, change Docker daemon settings, disable SSH verification or give Docker access to an agent container.
- **Agentspace** — run project code here. Use its SSH alias for terminal and VS Code. Reserve Proxygate for trusted administrators.

Identify the server by an existing verified SSH alias. Check `hostname -s`, `id`, `uname -sm`, `docker version` and the intended account's home. Do not copy another host's UID, GID, device numbers, SSH pins or paths. Inspect `~/.local/bin/asctl` and any requested named launcher before proceeding. With an existing installation, inspect its `status --json` and `list` locally. Avoid disclosing project names, usernames, addresses or flows in shared logs.

If the user requests a test next to a working deployment, choose a unique lowercase instance name and **a separate private root**. Carry the same instance name through preflight, install, SSH setup, verification and removal. Record existing container IDs and start times to check for unintended restarts. Do not use the default owner CLI for the test.

## 2. Obtain and verify the bundle

Use the [v1.5.0 release](https://github.com/yy1iang/agentspace/releases/tag/v1.5.0) for Linux x86-64. The source checkout is missing the native assets by design. On a disconnected host, transfer the tarball and checksum from an approved connected machine. Never fall back to a registry pull or modify the host network to make installation work.

In a new private staging directory containing the two release assets, verify the published checksum and the pinned digest before extracting. Run each block only after the preceding checks succeed.

```bash
set -eu
file=agent-space-1.5.0-linux-amd64.tar.gz
printf '%s  %s\n' e0901e8d0fe9f3f3aae1dc34a4cd68112c8a3fe8470fb150e673347a0cfce6dc "$file" | sha256sum -c -
sha256sum -c "$file.sha256"
tar -xzf "$file"
cd agent-space-1.5.0-linux-amd64
./install.sh preflight
```

For a named deployment include `--instance NAME` from the first preflight. The installer checks the local Docker socket, host tools, SSH key eligibility, TUN, storage and supervision. Kernel helper probes run during installation. Do not weaken restrictions on authorized keys. Stop on an integrity failure, account mismatch, unexpected existing launcher, unsupported Docker mode or storage conflict.

## 3. Select storage and supervision

Present the eligible storage choices with free space and mount propagation. Ask for the destination when the user has not provided it. Keep the deployment outside any directory intended for grants. Use a dedicated absolute path under a writable, executable, shared mount. Budget space for Docker images, package caches and both homes separately.

The usual configuration uses a lingering systemd user timer. If lingering is disabled, explain the account-wide effect before enabling it with `install --enable-linger` when authorized. Manual mode requires explicit acceptance or a planned temporary test. It needs a separate supervisor for recovery. In manual mode add `--manual` to both preflight and install.

The following Bash example uses an **approved** path supplied in `AS_ROOT`. Set `AS_INSTANCE` to the selected name for a named installation. Leave it empty for the default.

```bash
: "${AS_ROOT:?Set the approved absolute deployment path}"
instance=${AS_INSTANCE:-}
opts=(--root "$AS_ROOT")
ctl="$HOME/.local/bin/asctl"
if [[ -n "$instance" ]]; then
  opts+=(--instance "$instance")
  ctl="$ctl-$instance"
fi
./install.sh preflight "${opts[@]}"
./install.sh install "${opts[@]}" --offline
"$ctl" status --json
"$ctl" list
```

Use `--check-dns` **instead of** `--offline` when external validation is requested. Both modes import the bundled image locally. AliDNS is automatic. The online test contacts AliDNS and the Tsinghua mirror. If it fails, report the result and keep any active deployment in place. Never silently skip a requested test.

## 4. Verify access and traffic

1. Confirm local health, expected supervision, two running roles, correct names and expected grants. On a clean install expect `bootstrap`, no grants and no agent internet. Built-in fixture profiles may start an extra test container.
2. On the workstation run `python3 client.py SERVER --output NEW_DIRECTORY` from the unpacked release. Include `--instance NAME` if applicable. Use the two printed SSH commands with `hostname`, `id` and `pwd` to verify both roles. Check that Agentspace lacks `/var/run/docker.sock`. Keep existing SSH files and host pins intact. Obtain permission before editing a shared SSH config.
3. Grant only approved absolute directories at the requested mode and lifetime. Use a disposable marker in an approved test directory for write checks. Never grant the host home, credentials, installation tree or a parent containing sensitive files. Check visibility at the identical path and use `"$ctl" list` to verify.
4. For a real profile, let the owner enter the HTTPS subscription URL into the hidden `"$ctl" profile add NAME` prompt on a trusted terminal. Never request the URL in chat, expose provider YAML or record session cookies. Activating `"$ctl" profile use NAME` closes managed connections. Use a test profile only when authorized.
5. When online checks are in scope, run `"$ctl" dns check` and, with a live profile, `"$ctl" verify-network`. Report gateway reachability and agent routing separately. Verify host proxying only through an explicit `host-proxy run` command. Do not infer internet access from container health or public IP equality.

## 5. Protect running sessions

- Do not stop the gateway, reboot, replace sessions, clear caches or uninstall to diagnose an ordinary failure. Inspect status, storage identity, available space and the user service journal first. Respect deliberate holds.
- Confirm interruption before strict revocation, upgrades, rollback or removal unless it was explicitly authorized. Regular revocation may leave open handles. Strict revocation terminates all agent sessions. Neither recovers previously copied data.
- For a confirmed upgrade use the new release's `./install.sh upgrade` with the original root, instance and `--confirm-replace`. Check grants, profile, pins and supervision afterward. Rollback changes the release and shares the existing data.
- For authorized disposable cleanup, verify the instance identity and root first. Use `./install.sh uninstall` with the exact instance options and `--confirm-replace`. Add `--remove-images` only for owned test tags. Uninstall retains private data. Never prune the daemon or delete a directory with live mounts.
- Report the installed version, instance, storage path, supervision, aliases, grant modes and actual results. Distinguish checks that passed, failed or were skipped. Include any retained files or changes requiring follow-up. Never claim reboot recovery without observing a reboot.

For source changes, follow [BUILD.md](BUILD.md). Keep credentials, machine-specific reports, generated SSH files and installers out of Git. Publish the verified bundle and matching checksum as release assets.
