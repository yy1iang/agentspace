#!/usr/bin/env bash
# Replace only this container's IPv4 filter table. The host firewall is untouched.
set -euo pipefail
role=$1
mode=$2
shift 2
[[ $mode == public || $mode == fixture ]]
if [[ $role == init-gate ]]; then
    ip route replace blackhole default table 105 metric 32767
    ip rule add pref 100 iif gate0 lookup 105
    role=gate
fi
[[ $role == agent || $role == gate ]]
{
    cat <<'RULES'
*filter
:INPUT DROP [0:0]
:FORWARD DROP [0:0]
:OUTPUT DROP [0:0]
:ROUTED_OUT - [0:0]
-A INPUT -i lo -j ACCEPT
RULES
    if [[ $role == agent ]]; then
        cat <<'RULES'
-A INPUT -i agent0 -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
-A OUTPUT -o lo -j ACCEPT
-A OUTPUT -o agent0 -s 198.19.0.1 -d 192.0.2.53 -p udp --dport 53 -j ACCEPT
-A OUTPUT -o agent0 -s 198.19.0.1 -d 192.0.2.53 -p tcp --dport 53 -j ACCEPT
RULES
        if [[ $mode == fixture ]]; then
            for ip in 192.0.2.2 198.51.100.2; do
                echo "-A OUTPUT -o agent0 -d $ip -p tcp --dport 18080 -j ACCEPT"
            done
            echo '-A OUTPUT -o agent0 -d 192.0.2.2 -p udp --dport 1053 -j ACCEPT'
        fi
        echo '-A OUTPUT -o agent0 -s 198.19.0.1 -j ROUTED_OUT'
    else
        # No forwarding path between Agentspace and the Docker bridge.
        # Restrict loopback to local services, excluding Docker's embedded DNS.
        cat <<'RULES'
-A OUTPUT -o lo -d 127.0.0.1 -j ACCEPT
-A FORWARD -i gate0 -s 198.19.0.1 -o mihomo -j ACCEPT
-A FORWARD -i mihomo -o gate0 -d 198.19.0.1 -j ACCEPT
RULES
        if [[ $mode == public ]]; then
            echo '-A INPUT -i eth0 -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT'
            echo '-A OUTPUT -o eth0 -j ROUTED_OUT'
        else
            echo '-A INPUT -i test0 -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT'
            for ip in 192.0.2.2 198.51.100.2; do
                echo "-A OUTPUT -o test0 -d $ip -p tcp --dport 18080 -j ACCEPT"
            done
            echo '-A OUTPUT -o test0 -d 192.0.2.2 -p udp --dport 1053 -j ACCEPT'
        fi
    fi
    for network in "$@"; do
        echo "-A ROUTED_OUT -d $network -j REJECT"
    done
    if [[ $mode == public ]]; then
        echo '-A ROUTED_OUT -j ACCEPT'
    else
        echo '-A ROUTED_OUT -j REJECT'
    fi
    echo COMMIT
} | iptables-restore -w 5
