#!/usr/bin/env bash
set -euo pipefail
name=$1
number=$2
group=$3
user_home=$4
extra_groups=$5
shift 5
if [[ ${1:-} == restore-apt ]]; then
    /usr/bin/python3 -IB /pilot/apt-store.py enable
elif [[ $# -gt 0 ]]; then
    /bin/bash /pilot/network-policy.sh init-gate "$@"
    touch /run/gateway-ready
fi
mkdir -p /run/sshd
getent group "$group" >/dev/null || printf 'dev%d:x:%d:\n' "$group" "$group" >> /etc/group
if getent passwd "$number" >/dev/null || getent passwd "$name" >/dev/null; then
    echo "Container account or numeric UID conflicts with the base image" >&2
    exit 1
fi
printf '%s:x:%s:%s::%s:/bin/bash\n' "$name" "$number" "$group" "$user_home" >> /etc/passwd
printf '%s:*:1:0:99999:7:::\n' "$name" >> /etc/shadow
if [[ $extra_groups != - ]]; then
    IFS=, read -ra groups <<< "$extra_groups"
    for group in "${groups[@]}"; do
        if getent group "$group" >/dev/null; then
            old_name=$(getent group "$group" | cut -d: -f1)
            sed -i "/^$old_name:/s/\$/,$name/" /etc/group
        else
            printf 'dev%d:x:%d:%s\n' "$group" "$group" "$name" >> /etc/group
        fi
    done
fi
exec /usr/sbin/sshd -D -e -f /run/owner-ssh/sshd.conf
