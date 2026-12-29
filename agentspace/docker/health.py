"""Read-only owner diagnostics. Never include configuration bodies or Docker environments."""
import json
from pathlib import Path
import subprocess


def output(*args):
    try:
        r = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           universal_newlines=True, timeout=8)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip() if not r.returncode else None


def supervisor(name):
    if name is None:
        return {"timer": "manual", "last_result": "unknown", "last_exit": "unknown"}
    timer = output("systemctl", "--user", "is-active", name + ".timer")
    result = output("systemctl", "--user", "show", name + ".service",
                    "-p", "Result", "-p", "ExecMainExitTimestamp")
    props = dict(line.split("=", 1) for line in (result or "").splitlines() if "=" in line)
    return {"timer": timer or "inactive or unavailable",
            "last_result": props.get("Result", "unknown"),
            "last_exit": props.get("ExecMainExitTimestamp") or "unknown"}


# Observe mount points and identities from the agent user's perspective.
MOUNTS = r"""
import json, os, re, sys
paths = set(sys.argv[1:])
seen = {}
for line in open('/proc/self/mountinfo'):
    fields = line.split()
    path = re.sub(r'\\([0-7]{3})', lambda m:chr(int(m[1],8)), fields[4])
    if path not in paths:
        continue
    try:
        st = os.stat(path)
        seen[path] = {'identity':[st.st_dev, st.st_ino],
                      'mode':'ro' if 'ro' in fields[5].split(',') else 'rw'}
    except OSError:
        seen[path] = {'error':'inaccessible'}
print(json.dumps(seen))
"""


def check_grants(p, grants, agent):
    observed = None
    if agent and grants:
        raw = output("docker", "exec", "-u", "{}:{}".format(p.UID, p.GID),
                     agent["Id"], "python3", "-c", MOUNTS, *grants)
        if raw:
            observed = json.loads(raw)
    result = []
    for path, rec in sorted(grants.items()):
        item = None if observed is None else observed.get(path)
        try:
            stat = Path(path).lstat()
            source = "same" if rec["identity"] == [stat.st_dev, stat.st_ino] else "changed"
        except OSError:
            source = "missing or inaccessible"
        if observed is None:
            mount = "unknown"
        elif item is None:
            mount = "absent"
        elif item.get("identity") != rec["identity"]:
            mount = "identity mismatch or inaccessible"
        else:
            mount = item["mode"]
        current = bool(agent and rec.get("generation") == [
            agent["Id"], agent["State"]["Pid"], agent["State"]["StartedAt"]])
        result.append({"path": path, "mode": rec["mode"], "persistent": rec["persistent"],
                       "state": rec["state"], "source": source, "observed": mount,
                       "reason": rec.get("reason"), "current_generation": current,
                       "ok": current and mount == rec["mode"] and source == "same"
                             and rec["state"] == "active"})
    return result


def inspect_health(p):
    report = {"host": p.HOST, "supervisor": supervisor(p.SUPERVISOR),
              "containers": {}, "grants": [], "issues": []}
    issues = report["issues"]
    try:
        p.validate_storage()
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        report["storage"] = str(exc) if isinstance(exc, RuntimeError) else "unavailable"
        issues.append("Check the expected storage mount and marker")
        return report
    report["storage"] = "verified"
    report["anchor"] = p.host_mount(p.STAGE / "anchor")
    report["paused"] = (p.STATE / "paused").exists()
    report["proxy_held"] = (p.STATE / "proxy-held").exists()
    settings = p.proxy_settings()
    profile = settings["active"]
    real = p.real_profile(settings["profiles"][profile])
    report.update(profile=profile, network="public" if real else "fixture",
                  dns_preset="alidns", connectivity="not tested")
    if report["paused"]:
        issues.append("Intentional pause ({} up resumes)".format(p.CLI_NAME))
    if report["proxy_held"]:
        issues.append("Mihomo held down ({} proxy start resumes)".format(p.CLI_NAME))
    if not report["anchor"]:
        issues.append("Grant staging mount unavailable")
    if report["supervisor"]["timer"] not in ("active", "manual"):
        issues.append("Check user timer")
    if report["supervisor"]["last_result"] not in ("success", "unknown"):
        issues.append("Last supervisor run failed")
    grants = p.grant_db()
    running = {}
    version = output("docker", "version", "--format", "{{.Server.Version}}")
    report["docker"] = version or "unavailable"
    if not version:
        issues.append("Docker daemon unavailable")
    else:
        for name in (p.AGENT, p.GATE) if real else (p.AGENT, p.GATE, p.FIXTURE):
            try:
                info = p.read_container(name)
                state = info["State"]["Status"] if info else "missing"
            except (ValueError, subprocess.SubprocessError):
                state = "unverified"
            report["containers"][name] = state
            if state == "running":
                running[name] = info
            else:
                issues.append("{} {}".format(name, state))
    if p.AGENT in running:
        routes = output("docker", "exec", p.AGENT, "ip", "-4", "route", "show", "default")
        report["agent_route"] = routes or "missing"
        if routes != "default via 198.19.0.2 dev agent0" or running[p.AGENT]["HostConfig"]["NetworkMode"] != "none":
            issues.append("Unexpected Agentspace network or default route")
    if p.GATE in running:
        routes = (output("docker", "exec", p.GATE, "ip", "route", "show", "table", "105") or "").splitlines()
        routes = [" ".join(line.split()) for line in routes]
        rules = output("docker", "exec", p.GATE, "ip", "rule", "show") or ""
        route = "default dev mihomo scope link metric 100"
        fallback = "blackhole default metric 32767"
        report["tunnel"] = route in routes
        report["blackhole"] = fallback in routes
        report["policy_route"] = "iif gate0 lookup 105" in rules
        report["mihomo"] = output("docker", "exec", p.GATE, "bash", "/pilot/mihomo-control.sh", "status") is not None
        report["controller"] = output("docker", "exec", p.GATE, "curl", "-fsS", "--max-time", "3",
                                      "-o", "/dev/null", "http://127.0.0.1:9090/version") is not None
        if not report["mihomo"] or not report["controller"]:
            issues.append("Mihomo or its controller is unavailable")
        if set(routes) != {route, fallback} or not report["policy_route"]:
            issues.append("Check tunnel and fallback routing in table 105")
    report["grants"] = check_grants(p, grants, running.get(p.AGENT))
    if any(not row["ok"] for row in report["grants"]):
        issues.append("Check grant sources and observed mounts")
    return report


def show(p, as_json):
    try:
        report = inspect_health(p)
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
        report = {"host": p.HOST, "issues": ["Unable to verify owner state or runtime data"]}
    report["healthy"] = not report["issues"]
    if as_json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(report["host"], "healthy" if report["healthy"] else "needs attention")
        print("Storage", report.get("storage", "unknown"), "| Docker", report.get("docker", "unknown"))
        service = report.get("supervisor")
        if service:
            print("Timer", service["timer"], "| Last run", service["last_result"], service["last_exit"])
        if "profile" in report:
            print("DNS AliDNS", "| External connectivity", report["connectivity"])
            print("Active profile", report["profile"], "| Network", report["network"],
                  "| Grant staging", "mounted" if report["anchor"] else "absent")
        for name, status in report.get("containers", {}).items():
            print(name, status)
        if "agent_route" in report:
            print("Agent route", report["agent_route"])
        if "mihomo" in report:
            print(" | ".join("{} {}".format(k, "ok" if report[k] else "missing")
                             for k in ("mihomo", "controller", "policy_route", "tunnel", "blackhole")))
        if "grants" in report:
            print("Grants", len(report["grants"]))
        for row in report.get("grants", []):
            print(" ", row["path"], row["mode"], "persistent" if row["persistent"] else "temporary",
                  row["state"], "| source", row["source"], "| mounted", row["observed"],
                  row["reason"] or "")
        for issue in report["issues"]:
            print("!", issue)
    return 0 if report["healthy"] else 1
