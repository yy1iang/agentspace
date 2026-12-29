#!/usr/bin/env python3
"""Validate a live pair. Pass --interrupt to briefly kill and restart Mihomo."""
import argparse
import fcntl
import ipaddress
import subprocess
import time
from urllib.parse import urlsplit

import pilot as p
from dns_policy import TARGET


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def run_in(name, *cmd):
    return p.docker("exec", name, *cmd, quiet=True).stdout.strip()


def user(name, *cmd):
    return subprocess.run(["docker", "exec", "--user", "{}:{}".format(p.UID, p.GID), name] +
                          list(cmd), stdout=subprocess.PIPE, universal_newlines=True,
                          timeout=25)


def check_policy(name):
    if name == p.AGENT:
        text = p.docker("run", "--rm", "--network", "container:" + p.generation(name)[0],
                        "--cap-drop", "ALL", "--cap-add", "NET_ADMIN", "--cap-add", "NET_RAW",
                        "--security-opt", "no-new-privileges", "--read-only",
                        "--entrypoint", "/usr/sbin/iptables", p.here_image(),
                        "-S", "ROUTED_OUT", quiet=True).stdout
    else:
        text = run_in(name, "iptables", "-S", "ROUTED_OUT")
    expected = ["-A ROUTED_OUT -d {} -j REJECT --reject-with icmp-port-unreachable".format(net)
                for net in __import__("live_profile").RESERVED_RANGES]
    rules = [line for line in text.splitlines() if line.startswith("-A ")]
    require(rules == expected + ["-A ROUTED_OUT -j ACCEPT"], "Unexpected outbound policy on " + name)
    print(name, "verified outbound policy without host or LAN blocks", flush=True)


def https(addr=None):
    cmd = ["curl", "-4", "-fs", "--noproxy", "*", "--connect-timeout", "4",
           "--max-time", "15", "-o", "/dev/null", "-w", "%{http_code} %{remote_ip}"]
    if addr:
        cmd += ["--resolve", urlsplit(TARGET).hostname + ":443:" + addr]
    return user(p.AGENT, *cmd, TARGET)


def tun_bytes():
    return int(run_in(p.GATE, "cat", "/sys/class/net/mihomo/statistics/tx_bytes"))


def verify(interrupt):
    settings = p.proxy_settings()
    require(p.real_profile(settings["profiles"][settings["active"]]), "Select a live profile first")
    p.proxy("status")
    agent = p.read_container(p.AGENT)
    gate = p.read_container(p.GATE)
    require(agent["HostConfig"]["NetworkMode"] == "none", "Unexpected Docker network")
    require(set(gate["NetworkSettings"]["Networks"]) == {p.UPLINK}, "Unexpected uplink")
    require(not p.read_container(p.FIXTURE) and not p.read_container(p.GATE + "-egress"),
            "Auxiliary containers still present")
    default = run_in(p.AGENT, "ip", "-4", "route", "show", "default")
    require(default.splitlines() == ["default via 198.19.0.2 dev agent0"], "Extra route")
    for name in (p.AGENT, p.GATE):
        require(run_in(name, "cat", "/proc/sys/net/ipv6/conf/all/disable_ipv6") == "1",
                "IPv6 is enabled")
    status = user(p.AGENT, "cat", "/proc/self/status")
    status.check_returncode()
    caps = dict(line.split(":", 1) for line in status.stdout.splitlines() if ":" in line)
    require(int(caps["CapEff"], 16) == 0 and not int(caps["CapBnd"], 16) & ((1 << 12) | (1 << 13))
            and int(caps["NoNewPrivs"]) == 1, "Unexpected agent privileges")
    user(p.AGENT, "test", "!", "-S", "/var/run/docker.sock").check_returncode()
    print("Only agent0 via Proxygate, no NET_ADMIN, NET_RAW, Docker socket or IPv6", flush=True)
    for name in (p.AGENT, p.GATE):
        check_policy(name)
    before = tun_bytes()
    result = https()
    require(result.returncode != 6, "Agent DNS lookup failed. Run {} dns check.".format(p.CLI_NAME))
    result.check_returncode()
    require(result.stdout.startswith("200 ") and tun_bytes() > before, "Missing HTTPS or TUN traffic")
    ip = str(ipaddress.IPv4Address(result.stdout.split()[1]))
    require(https(ip).stdout.startswith("200 "), "Fixed-IP baseline failed")
    dns = ["timeout", "4", "getent", "ahostsv4", urlsplit(TARGET).hostname]
    user(p.AGENT, *dns).check_returncode()
    print("HTTPS, fixed-IP HTTPS, DNS and Mihomo tunnel counters passed", flush=True)
    if not interrupt:
        return
    original = p.generation(p.AGENT)
    try:
        p.proxy("crash")
        for _ in range(50):
            routes = run_in(p.GATE, "ip", "route", "show", "table", "105")
            if "mihomo" not in routes:
                break
            time.sleep(.1)
        require(routes.splitlines() == ["blackhole default metric 32767"], "Unexpected fallback route")
        require(https(ip).returncode in (7, 28), "Fixed-IP HTTPS did not fail closed")
        require(user(p.AGENT, *dns).returncode in (2, 124), "DNS did not fail closed")
        print("Mihomo down. Only blackhole route remains, fixed-IP HTTPS and DNS blocked", flush=True)
    finally:
        p.proxy("start")
    require(p.generation(p.AGENT) == original and https().stdout.startswith("200 "),
            "Agentspace did not recover")
    print("Mihomo recovered and HTTPS returned 200 in the same Agentspace", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--interrupt", action="store_true")
    args = parser.parse_args()
    with (p.STATE / "owner.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        verify(args.interrupt)
