# Agent Space · Linux Docker installation

The offline release installs two restricted containers for the current Linux account. Use terminal SSH or VS Code Remote SSH with the same private agent home and folder grants. Proxygate runs Mihomo and an owner shell. This package can coexist with other deployments on the same daemon.

## Requirements

- Use an ordinary Linux account with access to standard local Docker through `/var/run/docker.sock`. The installer never runs sudo. The daemon is root-owned. Its socket gives the host operator extensive authority and stays outside the containers. Rootless Docker, daemon user-namespace remapping, Docker Desktop and remote daemons are outside this release.
- The supplied archive targets Linux **x86-64**. Version 1.5.0 includes a ready-to-import Ubuntu 26.04 filesystem with the system packages already installed, Mihomo with gVisor, the Python controller and PyYAML. It works with an empty Docker image cache. Installation uses local files and the Docker socket. Only an explicitly requested connectivity test needs internet access during a fresh install. It requires no image pulls, registry login, Docker build backend, APT downloads or pip downloads.
- The host needs Python 3.6 or later, Bash, Docker CLI and Engine supporting `docker image import` and `--pull=never`, `ssh-keygen`, `findmnt`, `mountpoint`, `/dev/net/tun` and a working SSH login with an eligible bare public key in `~/.ssh/authorized_keys`. Restricted key lines are omitted. Do not remove key restrictions to make this work.
- The daemon and kernel must allow the temporary mount helpers, shared bind propagation, veth links and firewall rules. The installer tests these capabilities. The chosen filesystem must be executable, writable and shared for mount propagation. Budget at least 256 MiB of free deployment storage and 1 GiB of Docker storage plus working space for homes, profiles, tools and later releases. Both checks require 4096 free inodes where reported. Docker capacity is estimated at the nearest inspectable parent.
- Default supervision uses user systemd and lingering. If lingering is off and your account may enable it, use `./install.sh install --enable-linger`. This account-wide setting remains after uninstall. If the host lacks user systemd, use `--manual` explicitly. Arrange for a trusted supervisor to invoke the installed CLI with `reconcile` at startup and at regular intervals. Manual mode alone provides no boot or crash recovery.

## First installation

Transfer the archive and matching checksum to the target Linux machine. Substitute your release filename if different. Run these commands on the host.

```bash
sha256sum -c agent-space-1.5.0-linux-amd64.tar.gz.sha256
tar -xzf agent-space-1.5.0-linux-amd64.tar.gz
cd agent-space-1.5.0-linux-amd64
./install.sh preflight
./install.sh
```

Use a trusted copy of the checksum. The internal manifest detects changed files. Keep the extracted package directory unmodified. To select a different Python executable, set `AGENTSPACE_PYTHON` to its absolute path.

Choose a writable location from the menu or enter a dedicated absolute path. Press Enter to cancel before creating installation files. The noninteractive equivalent is `./install.sh install --root "$HOME/agent-space-data"`. Use a new location or a private empty directory you own. Avoid storing the deployment inside a project you want to grant. The Docker daemon keeps its own image and layer storage.

The default CLI is `~/.local/bin/asctl`. Container names use the short hostname with `-agentspace` and `-proxygate` appended. A second deployment requires a separate root and a distinct name, for example `./install.sh install --instance lab --root "$HOME/agent-space-lab"`. This creates `asctl-lab`, `HOST-lab-agentspace` and `HOST-lab-proxygate`. Supply `--instance lab` for subsequent installer and client commands. Use the corresponding CLI in all examples.

Installations record their host, account, numeric IDs, filesystem, instance identifier and selected interpreter. The owner CLI link remembers the chosen path. Repeating the same install checks the existing release and preserves running sessions. An existing unrelated CLI, Docker object or service unit with the selected name blocks installation. Existing pilot deployments are never imported automatically.

## AliDNS and connectivity checks

Agent Space uses AliDNS automatically on mainland China networks and elsewhere. Proxygate and the subscription downloader use `223.5.5.5` and `223.6.6.6` for bootstrap lookups. Live Mihomo profiles use DNS over HTTPS at `https://223.5.5.5/dns-query` and `https://dns.alidns.com/dns-query`. Synthetic tests keep their isolated local DNS fixture. The installer leaves host DNS, Docker daemon settings and subscription files unchanged.

Fresh interactive installs offer an optional connectivity test. Press Enter to skip it. Unattended installs and upgrades skip it unless you pass `--check-dns`.

```bash
./install.sh install --check-dns
~/.local/bin/asctl dns show
~/.local/bin/asctl dns check
```

The installer uses a temporary container from the verified local image to resolve the Tsinghua Debian mirror through each AliDNS endpoint and check HTTPS with certificate verification. A single passing endpoint is sufficient. One failure prints a warning. Two failures stop activation before existing sessions end. A failed first attempt may leave verified files and an image ready for a retry at the same storage path.

Use `asctl status` for local health and `asctl dns check` to test the endpoints directly from Proxygate. With an Internet-enabled YAML active, run `asctl verify-network` to check DNS, hostname and fixed-IP HTTPS and tunnel traffic from Agentspace. The initial bootstrap profile rejects agent traffic even when Proxygate has internet access.

To upgrade from an earlier release, run the following from the extracted installer. This replaces sessions after validation. Add the original `--instance` name for a named installation. Version 1.5.0 ignores any saved DNS preset. Rolling back to an earlier release restores that release's DNS behavior.

```bash
./install.sh upgrade --check-dns --confirm-replace
```

## Working fully offline

Use `./install.sh install --offline` to skip the external check and its prompt. The installer always uses the bundled image, even on connected machines.

The installer imports the verified filesystem from disk, assigns a local per-installation label and starts both roles with image pulls disabled. Hostname and account details come from this machine. The local Docker bridge, veth links, loopback and TUN device still have to work. An internet gateway and public DNS are unnecessary.

Use `~/.local/bin/asctl status` to check local health. The initial `bootstrap` profile rejects outbound traffic. Leave it active while disconnected. Skip subscription import and internet probes. A proxy cannot create connectivity on a disconnected machine.

Transfer trusted local Debian archives with their dependencies for additional tools. Inside the owner shell, use `apt install /path/to/packages/*.deb` instead of refreshing online repositories. Each host has its own APT cache. The archive excludes your optional packages, project files, private keys, subscriptions, VS Code Server and extensions. For fully disconnected VS Code access, separately stage the client-matched server and required extensions. Terminal SSH works independently.

## Start working

```bash
~/.local/bin/asctl status
~/.local/bin/asctl status --json
~/.local/bin/asctl profile add myprofile
~/.local/bin/asctl profile use myprofile
~/.local/bin/asctl profile list
~/.local/bin/asctl flows --source agent
~/.local/bin/asctl flows --source host
```

The starting `bootstrap` profile uses `MATCH,REJECT` and has no subscription or project grants. Supply a final HTTPS subscription URL at the hidden prompt. The importer expects a public IPv4 endpoint and at most 4 MiB of YAML. It checks TLS and does not follow redirects or retain the source URL for refresh. Profile data can contain credentials. Keep deployment storage private. Switching profiles closes existing managed connections.

On networks with a proxy router, the downloader can receive a synthetic address in `198.18.0.0/15`. If it receives only synthetic addresses it rejects the subscription before sending the HTTPS request. Agentspace can still reach public sites through Mihomo's own DNS. A successful host browser request therefore does not establish that subscription import works.

Agent internet traffic and DNS enter Mihomo. The active YAML decides routes, including private IPv4, without a special LAN override. If the tunnel goes down, a blackhole route blocks agent egress. Host programs opt in with `~/.local/bin/asctl host-proxy run -- COMMAND`. The flow report covers only managed connections. Use `~/.local/bin/asctl verify-network` with a profile that permits HTTPS to the Tsinghua Debian mirror. Built-in `allow` and `deny` profiles enable an optional offline fixture container for testing.

Grant directories safe to share in full. They appear at their original absolute paths. Replace the example paths below with actual directories.

```bash
~/.local/bin/asctl grant /data/project --rw --persist
~/.local/bin/asctl grant /data/reference --ro --temporary
~/.local/bin/asctl list
~/.local/bin/asctl revoke /data/reference
```

Normal revocation detaches the path. Open handles may survive. Adding `--strict` prompts before ending all agent sessions and replacing Agentspace. Previously made copies survive. Temporary grants expire on replacement. Persistent sources are checked against their saved identities. An unavailable original is retried. A different directory at the same path stays inaccessible.

## Persistent APT packages

From the trusted Linux host, select the Agentspace name shown by Docker. The example uses the default instance. For a named installation use its matching container name and CLI.

```bash
docker exec -it --user 0 "$(hostname -s | tr '[:upper:]' '[:lower:]')-agentspace" bash
apt update
apt install ripgrep
exit
~/.local/bin/asctl packages list
```

Version 1.2.0 captures newly installed and upgraded packages and dependencies from APT transactions in the root-only directory `ROOT/state/apt`. The first download requires a working profile or a local package source. The saved archives survive `apt clean`. APT removal drops saved packages. The original base image always returns on recreation, including any deleted base packages.

The first recreation after a change builds a local Ubuntu image from the base and checked archives in an isolated, offline builder. Run `asctl packages build` on the host after an installation to prepare it sooner without interrupting sessions. Further recreations reuse the image while the base image ID and saved package manifest match. Only Agentspace uses this image. The builder has no project grants, home, keys or proxy profile. Removing the cache causes an offline rebuild.

Allow extra disk space for the archives and Docker layers. The base must remain compatible. Rebuild stops on missing or damaged archives, dependency conflicts or failing setup scripts. Check the service journal and retain the store for recovery. Rollback to a release older than 1.2.0 leaves this store unused.

Wait for the successful save message before replacing the container. Only install trusted packages whose setup can run offline. APT hooks do not capture standalone `dpkg -i`, system-wide pip installs, edited configuration files or runtime data. The SSH user remains unprivileged. Proxygate has its own unchanged system.

## Connect from a Mac or Linux workstation

Interactive Bash sessions in both containers show `user@hostname ~/path %`. The user and host are blue, the directory is green, and the punctuation and command input use the terminal foreground. Set `NO_COLOR=1` before sourcing `~/.bashrc` to disable color. Existing custom prompts are preserved.

Use the supplied `client.py` on the workstation with an existing trusted SSH alias for the Linux host. The helper needs Python 3 and a working noninteractive host login with an already verified host key. It reads only the two container public host keys and account metadata over that SSH connection. Use a fresh output directory.

```bash
python3 client.py myserver --output "$HOME/.ssh/agent-space-myserver"
ssh -F "$HOME/.ssh/agent-space-myserver/config" myserver-agentspace
ssh -F "$HOME/.ssh/agent-space-myserver/config" myserver-proxygate
```

If the inner connection needs a specific key, append `--identity ~/.ssh/id_ed25519` to the helper command. Add the printed `Include` line near the top of the workstation's SSH configuration to make both aliases available to VS Code. The helper leaves existing configurations untouched. Proxygate shell users are trusted maintainers. Keep private keys on the workstation. No management ports are published on the host.

## Upgrade, rollback and removal

Starting with 1.1.0 the owner command is `asctl` or `asctl-NAME`. On a 1.0.x package installation, the confirmed upgrade replaces its managed launcher and removes the old package link without leaving an alias. If the old link is missing, supply the existing `--root` explicitly. Update any external scheduler and generate a fresh SSH configuration with this release's `client.py`. Replace the old Include line and compare the pinned host keys before reconnecting. The traffic filter `--source agent` is unchanged.

From the newly extracted archive, run `./install.sh upgrade --confirm-replace`. A new release builds and probes its own context before activation. The operation ends this deployment’s sessions. It preserves homes, key identities, profiles and persistent grant records. Temporary grants expire. A failed activation attempts to restore the previous release. Inspect the CLI status and service journal if a change fails. Do not force an upgrade during an intentional hold.

- `./install.sh rollback --confirm-replace` switches to the previous retained release. Check the active profile and grants afterward. Shared user data is not reverted.
- `./install.sh uninstall --confirm-replace` stops the selected deployment and removes its own containers, network, staging mount, user units and CLI link. It retains the selected root, including credentials and personal files. `--remove-images` additionally removes the installation's image tags. No shared pruning is performed.
- To reuse retained data after removal, specify the original `--root` and instance with the matching archive. Workstation SSH includes and pinned keys stay under your control.

For maintenance, `asctl down` deliberately pauses the deployment and `asctl up` resumes it. `asctl proxy stop` deliberately holds Mihomo down until `asctl proxy start`. Use `asctl status --json` to distinguish unavailable Docker, missing storage, failed routes and unavailable mounts. State lives under `ROOT/state`, with versioned code in `ROOT/releases`. Avoid manually changing ownership of the protected mount anchor or deleting a tree with live mounts.

## Scope

This personal deployment bundle contains offline binary dependencies from the existing build environment. Retain applicable upstream notices and review source and licensing requirements before redistribution. The release does not modify the host's glibc, install the separate native VS Code workaround, change Docker daemon settings or install a dashboard. Actual accelerator access requires compatible host drivers, device permissions and runtime support. The package has no embedded subscription, private SSH key, server account or project data.
