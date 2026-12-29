#!/usr/bin/env bash
# Run as a short-lived Docker helper on Proxygate's network and the peer's PID namespace.
set -euo pipefail
here=$1
there=$2
here_ip=$3
there_ip=$4
peer_subnet=$5
link_complete=0
trap 'if (( ! link_complete )); then ip link delete "$here" 2>/dev/null || true; fi' EXIT
ip link add "$here" type veth peer name "$there"
ip address add "$here_ip" dev "$here"
ip link set "$there" netns 1
nsenter -t 1 -n ip link set "$there" up
nsenter -t 1 -n ip address add "$there_ip" dev "$there"
nsenter -t 1 -n ip route add default via "${here_ip%%/*}" dev "$there"
ip link set "$here" up
if [[ -n $peer_subnet ]]; then
    nsenter -t 1 -n ip address add "$peer_subnet" dev "$there"
    ip route add "$peer_subnet" via "${there_ip%%/*}" dev "$here"
fi
link_complete=1
