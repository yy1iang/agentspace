"""Validate subscription YAML and retain the owner-managed network controls."""

import copy
import json
import re
from urllib.parse import urlsplit

import yaml
from dns_policy import BOOTSTRAP, DOH


# Special-use space for loopback, test links, the tunnel, multicast and reserved addresses.
RESERVED_RANGES = (
    "0.0.0.0/8", "127.0.0.0/8", "192.0.0.0/24", "192.0.2.0/24",
    "192.88.99.0/24", "198.18.0.0/15", "198.51.100.0/24", "203.0.113.0/24",
    "224.0.0.0/4", "240.0.0.0/4",
)
POLICY_TAGS = ("proxies", "proxy-groups", "proxy-providers", "rule-providers", "rules", "sub-rules")


def read_profile(payload):
    try:
        raw = yaml.safe_load(payload)
        if not isinstance(raw, dict):
            raise ValueError
        # Invalid keys, unexpected YAML types and recursive anchors fail before reload.
        selected = {key: raw[key] for key in POLICY_TAGS if key in raw}
        selected = json.loads(json.dumps(selected, allow_nan=False))
        rules = selected.get("rules")
        if not isinstance(rules, list) or not rules or any(not isinstance(rule, str) for rule in rules):
            raise ValueError
        for category in ("proxy-providers", "rule-providers"):
            values = selected.get(category, {})
            if not isinstance(values, dict):
                raise ValueError
            for name, provider in values.items():
                if (not re.fullmatch(r"[A-Za-z0-9_.-]+", name) or not isinstance(provider, dict) or
                        provider.get("type") not in ("http", "inline")):
                    raise ValueError
                # Provider writers stay inside their own state directory.
                provider.pop("path", None)
                if provider["type"] == "http":
                    url = urlsplit(provider.get("url", ""))
                    if url.scheme != "https" or not url.hostname:
                        raise ValueError
                    provider["path"] = "{}/{}.yaml".format(category, name)
        return selected
    except (yaml.YAMLError, ValueError, TypeError, RecursionError, AttributeError):
        # PyYAML diagnostics can include plaintext YAML and embedded passwords.
        raise ValueError("Invalid or unsupported Mihomo YAML. A rules list and HTTPS or inline providers are required.") from None


def build_profile(profile):
    result = copy.deepcopy(profile)
    result["rules"] = (
        ["IP-CIDR,{},REJECT,no-resolve".format(net) for net in RESERVED_RANGES]
        + ["IP-CIDR6,::/0,REJECT,no-resolve"] + result["rules"]
    )
    result.update({
        "mode": "rule", "allow-lan": False, "ipv6": False, "log-level": "silent",
        "external-controller": "127.0.0.1:9090", "port": 7890,
        "dns": {
            "enable": True, "ipv6": False, "enhanced-mode": "redir-host",
            "default-nameserver": list(BOOTSTRAP),
            "nameserver": list(DOH),
        },
        "tun": {
            "enable": True, "device": "mihomo", "stack": "gvisor", "auto-route": False,
            "auto-detect-interface": False, "dns-hijack": ["any:53"],
        },
    })
    return yaml.safe_dump(result, allow_unicode=True, sort_keys=False)
