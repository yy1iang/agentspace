# MetaCubeXD for Proxygate

On your Mac, double-click [Open MetaCubeXD.command](Open%20MetaCubeXD.command). Enter the trusted Linux host SSH alias when prompted. The launcher opens the default browser, signs it into the local session and takes it to [MetaCubeXD](http://127.0.0.1:9090/ui/). Use that same browser profile. If a page asks you to use the launcher, or the Mac has been asleep or disconnected, run the launcher again. A plain URL does not grant access.

- [Overview](http://127.0.0.1:9090/ui/#/overview) shows traffic rates, memory and connection counts.
- [Connections](http://127.0.0.1:9090/ui/#/connections) shows active destinations, routing decisions and counters. A quiet proxy can show an empty table. Source 198.19.0.1 is Agentspace. Opted-in host programs use the local relay. Ordinary host traffic stays outside these views.
- [Proxies](http://127.0.0.1:9090/ui/#/proxies) offers node selection and latency tests. Available groups depend on the active profile. Closing a connection or choosing another node can affect running applications.
- [Rules](http://127.0.0.1:9090/ui/#/rules) shows the current policy. The live profile uses silent logging. The Logs view may be empty.

Double-click [Stop MetaCubeXD.command](Stop%20MetaCubeXD.command) and enter the same SSH alias to end dashboard access. Closing a tab leaves the tunnel running. Stopping the dashboard leaves Mihomo and the containers running. This is an on-demand Mac launcher, with no login item or automatic startup. Use the launcher again after replacing Proxygate.

## Terminal usage

From this directory on the Mac, with Python 3.9+ and an existing verified SSH host alias, run the following as needed.

```bash
python3 -I -B dashboard.py --host myserver
python3 -I -B dashboard.py --host myserver --status
python3 -I -B check.py
python3 -I -B dashboard.py --host myserver --stop
```

Other deployments can use `--host SERVER`, `--instance NAME` for named instances, and a distinct `--port 19090`. Use matching options for status and stop. The host needs noninteractive SSH access to the local Docker CLI. The server path to Proxygate's private home and socket must fit the Linux Unix socket path limit. The launcher reports a conflict if the local port is occupied. This add-on is distributed separately from the Linux installer. Keep the files in this folder together.

## How it works

The launcher checks the [official web release](https://github.com/MetaCubeX/metacubexd/releases/tag/v1.281.1) against the pinned SHA-256 digest `fc9da9bdeebfad817584379cb955d38188417a961e3ba2f0a345de1cdf9b0b1e`. It copies missing or changed files into Proxygate's private `~/.local/share/metacubexd-1.281.1/`. The gateway process runs as the account UID and reads the verified archive directly. No image rebuild or public web service is needed.

SSH on the host forwards the Mac’s IPv4 loopback port to a private Unix socket in the shared backing directory of Proxygate's home. The server handles web requests inside Proxygate and talks only to its local Mihomo controller. Neither Docker ports nor container SSH forwarding are enabled. The Mac worker holds the connection open and maintains a private session file under `~/Library/Caches/AgentSpace`. Keep this file private. The login page exchanges a URL fragment for an HTTP-only session cookie. The dashboard rejects cross-origin requests. Only use this with trusted local software and a trusted SSH host.

The dashboard allows reading traffic, rules and proxy groups, selecting proxies, running latency tests and closing connections. The built-in panel can display controls for changing core settings or restarting services. The bridge blocks those actions. Use `asctl profile` and `asctl proxy` on the trusted host for those operations. The upstream distribution is covered by the included [MIT license](MetaCubeXD-LICENSE).
