# Agent Space

Run a coding agent on a Linux Docker host and choose which project directories it can see. Connect through **SSH or VS Code Remote SSH**, keep the same absolute paths and file ownership as on the host, and route agent traffic through a dedicated Mihomo gateway.

[Download v1.5.0 for Linux x86-64](https://github.com/yy1iang/agentspace/releases/download/v1.5.0/agent-space-1.5.0-linux-amd64.tar.gz) · [SHA-256](https://github.com/yy1iang/agentspace/releases/download/v1.5.0/agent-space-1.5.0-linux-amd64.tar.gz.sha256) · [Installation guide](agent-space/installer/README.md) · [Instructions for installation agents](AGENTS.md)

## How it works

```mermaid
flowchart LR
    W["Workstation<br/>SSH or VS Code"] -->|SSH| H["Linux host<br/>asctl"]
    H -->|SSH relay| A["Agentspace<br/>private home"]
    F["Granted host directories"] -->|same absolute paths| A
    A -->|traffic and DNS| P["Proxygate<br/>Mihomo"]
    H -.->|opted-in programs| P
    P -->|YAML rules| N["Direct or upstream proxy"]
    D["MetaCubeXD on Mac"] -.->|SSH tunnel via host| P
```

| Component | What it does |
| --- | --- |
| `<host>-agentspace` | Runs the agent as the host user's numeric UID and GID in Ubuntu. Its home is separate. Add or detach directory grants while sessions are running. Supported GPUs are detected from host devices, permissions and runtime configuration. |
| `<host>-proxygate` | Provides the agent's network route. Mihomo handles DNS and routing, including private IPv4 destinations. A fallback route blocks agent egress if Mihomo stops. The owner can also opt individual host commands into the proxy. |
| `asctl` | Runs on the trusted host. Manages the pair, folder grants, profiles, flow reports and cached system packages. A user systemd timer normally restores the pair after reboot. |
| [MetaCubeXD](agent-space/dashboard/README.md) | Optional Mac launcher for traffic, active connections, rules and node selection. It uses a local SSH tunnel and ships separately in this repository. |

**Trust boundary.** The host operator needs full local Docker access. The installer uses short-lived helpers with elevated capabilities for mounts and networking. Keep Docker access, host credentials and the Proxygate shell with trusted maintainers. Agentspace has no Docker socket. Anyone who can read a granted directory can copy its contents. A read-only grant still exposes secrets within it. Use a separate VM when workloads require a separate kernel.

## Install from the release

Use a **Linux x86-64** host with a regular SSH account, standard local Docker Engine, Python 3.6+, Bash, `/dev/net/tun` and a writable filesystem with shared mount propagation. The default setup requires user systemd and lingering. Check the [full prerequisites and manual mode](agent-space/installer/README.md#requirements) first. The installer runs without `sudo`.

Download **both** linked assets above, or transfer them from a connected machine. GitHub's automatic source archives omit the Ubuntu filesystem and Mihomo binary. The standalone 84.4 MiB bundle works without Docker Hub, a registry mirror or an existing image cache.

On the Linux host, run the following from the download directory. Stop if checksum verification fails.

```bash
set -e
sha256sum -c agent-space-1.5.0-linux-amd64.tar.gz.sha256
tar -xzf agent-space-1.5.0-linux-amd64.tar.gz
cd agent-space-1.5.0-linux-amd64
./install.sh preflight
./install.sh install --offline
~/.local/bin/asctl status
```

Choose a private storage directory outside any project that you plan to grant. Docker keeps its image layers in the daemon's own storage. The installer creates a private home for each role. A fresh deployment has **zero project grants** and a **reject-all bootstrap profile**. A healthy local status is possible while offline.

For a connected installation, use `./install.sh install --check-dns` in place of the offline command. It checks AliDNS over HTTPS and the Tsinghua Debian mirror before activation. The bundled image is used in either mode. VS Code Server, extensions and newly requested APT packages need their own downloads or local sources.

## Connect from your workstation

Replace `myserver` with an existing, verified SSH alias for the Linux host. Run this from the unpacked release directory on your Mac or Linux workstation, or use [client.py](agent-space/installer/client.py) from the source tree.

```bash
python3 client.py myserver --output "$HOME/.ssh/agent-space-myserver"
ssh -F "$HOME/.ssh/agent-space-myserver/config" myserver-agentspace
```

The helper generates two aliases and pins their separate host keys in a new directory. Add the printed `Include` directive near the top of your workstation's SSH config, then choose **Remote-SSH → Connect to Host → myserver-agentspace** in VS Code. Reserve `myserver-proxygate` for gateway administration. Eligible public keys sync from the host. Private keys stay on the workstation.

## Grant a directory

Run owner commands on the **Linux host**. Replace the example with a directory you are comfortable sharing in full.

```bash
export PATH="$HOME/.local/bin:$PATH"
asctl grant /data/project --ro --temporary
asctl list
```

Open `/data/project` inside Agentspace. Choose `--rw` for editing and `--persist` to restore the grant after container replacement. A symlink cannot grant access to an otherwise invisible path.

Use `asctl revoke /data/project` to detach it. Open handles can survive. For stronger revocation, `asctl revoke /data/project --strict` asks before ending all agent sessions and replacing Agentspace. Copies already made remain available.

## Enable outbound traffic

Enter a trusted final HTTPS subscription URL at the hidden prompt on the host. Keep credentials out of command arguments, tickets and chat. Switching profiles closes existing managed connections.

```bash
asctl profile add personal
asctl profile use personal
asctl dns check
asctl verify-network
```

`personal` is a label of your choice. Repeat with another label for a second YAML profile. `dns check` tests the gateway directly. `verify-network` tests DNS, hostname and fixed-IP HTTPS, routes and tunnel counters from Agentspace. The active YAML must permit the test destination.

| Task | Host command |
| --- | --- |
| See profiles and select one | `asctl profile list` and `asctl profile use NAME` |
| Proxy one host command | `asctl host-proxy run -- curl -I https://mirrors.tuna.tsinghua.edu.cn/` |
| Inspect managed connections | `asctl flows --source agent` or `asctl flows --source host` |
| Check the pair locally | `asctl status --json` |
| Prepare the cached image after owner APT changes | `asctl packages build` |

Live profiles use AliDNS. The host's system resolver stays unchanged. Ordinary host connections do not appear in the gateway dashboard. On a Mac, run `python3 -IB agent-space/dashboard/dashboard.py --host myserver` from the source checkout to open the dashboard.

## Maintenance and development

- [APT persistence](agent-space/installer/README.md#persistent-apt-packages) covers owner-installed packages and cached offline replay. Arbitrary edits to system files do not persist across replacement.
- [Upgrade, rollback and removal](agent-space/installer/README.md#upgrade-rollback-and-removal) covers session interruption, retained data and image cleanup. Named instances use `--instance NAME` and `asctl-NAME`.
- [Build and test](BUILD.md) explains how to reproduce the bundle, check the archive and test on a disposable Docker host.
- [Third-party components](THIRD_PARTY.md) lists the bundled dependencies and upstream sources.

The [installer](agent-space/installer/) handles host checks, storage, activation and rollback. The [Docker runtime](agentspace/docker/) implements grants, networking, health checks and package retention. The [dashboard](agent-space/dashboard/) is independent of the Linux installation.
