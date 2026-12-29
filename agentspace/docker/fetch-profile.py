#!/usr/bin/env python3
"""Retrieve an owner-supplied HTTPS YAML URL in a disposable network namespace."""

import ipaddress
import json
import re
import socket
import subprocess
import sys
from urllib.parse import urlsplit


def main():
    url = sys.stdin.read(8193).rstrip("\n")
    parsed = urlsplit(url)
    if (len(url) > 8192 or parsed.scheme != "https" or not parsed.hostname or
            parsed.username is not None or parsed.password is not None or parsed.fragment or
            not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?", parsed.hostname) or
            any(ord(char) < 33 or ord(char) > 126 or char in '"\\' for char in url)):
        raise ValueError("Expected an HTTPS URL with a public hostname")
    port = parsed.port or 443
    host = parsed.hostname
    addresses = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
    public = []
    for address in addresses:
        ip = ipaddress.ip_address(address[4][0])
        if ip.is_global and not ip.is_multicast and str(ip) not in public:
            public.append(str(ip))
    if not public:
        raise ValueError("The subscription hostname has no public IPv4 address")
    # Pin the validated address and pass the URL on stdin instead of putting it
    # in docker exec, a visible process argument or curl output.
    config = "url = {}\nresolve = {}\n".format(json.dumps(url), json.dumps(
        "{}:{}:{}".format(host, port, ",".join(public))))
    command = ["/usr/bin/curl", "--disable", "--globoff", "--noproxy", "*", "--proto", "=https",
               "--fail", "--silent", "--max-time", "20", "--max-filesize", "4194304",
               "--config", "-"]
    result = subprocess.run(command, input=config.encode(), stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL)
    if result.returncode or not result.stdout or len(result.stdout) > 4194304:
        raise ValueError("Could not download HTTPS YAML. Use the final subscription URL.")
    sys.stdout.buffer.write(result.stdout)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        # URL parsing errors from Python can contain the original value.
        print("Subscription download failed. Use a reachable public HTTPS URL.", file=sys.stderr)
        sys.exit(1)
