"""AliDNS for Agent Space. Only the explicit check uses the network."""
import ipaddress
import subprocess
import sys
from urllib.parse import urlsplit


BOOTSTRAP = ("223.5.5.5", "223.6.6.6")
DOH = ("https://223.5.5.5/dns-query", "https://dns.alidns.com/dns-query")
TARGET = "https://mirrors.tuna.tsinghua.edu.cn/debian/dists/trixie/InRelease"


def docker_dns_flags():
    return [arg for address in BOOTSTRAP for arg in ("--dns", address)]


def describe():
    print("DNS AliDNS | Bootstrap", ", ".join(BOOTSTRAP),
          "| HTTPS DNS", ", ".join(DOH), flush=True)


def check():
    """Probe each AliDNS endpoint separately and require HTTPS to a public address."""
    good = 0
    for url in DOH:
        # Resolve the target through this endpoint, ignoring environment proxy
        # settings and user curl configuration. Never disable TLS verification.
        result = subprocess.run(
            ["/usr/bin/curl", "-q", "-4", "--noproxy", "*", "--silent",
             "--doh-url", url, "--connect-timeout", "8", "--max-time", "14",
             "--output", "/dev/null", "--write-out", "%{http_code} %{remote_ip}",
             TARGET], stdout=subprocess.PIPE, universal_newlines=True)
        fields = result.stdout.split()
        ok = False
        if not result.returncode and len(fields) == 2 and fields[0] == "200":
            try:
                address = ipaddress.IPv4Address(fields[1])
                ok = address.is_global and not address.is_multicast
            except ValueError:
                pass
        print(url, "->", urlsplit(TARGET).hostname,
              "HTTPS 200" if ok else "failed (curl {}, HTTP {})".format(
                  result.returncode, fields[0] if fields else "unknown"), flush=True)
        good += int(ok)
    if not good:
        raise SystemExit("No resolver passed DNS and HTTPS. Check access to AliDNS and the Tsinghua mirror.")
    if good < len(DOH):
        print("Warning: only one configured DNS endpoint passed.", file=sys.stderr)


if __name__ == "__main__":
    check()
