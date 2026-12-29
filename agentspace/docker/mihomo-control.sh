#!/usr/bin/env bash
set -euo pipefail
route=(default dev mihomo table 105 metric 100)
pid_file=/run/pilot-mihomo.pid
kill_old() {
    if [[ -f $pid_file ]]; then
        local old
        read -r old < "$pid_file"
        if [[ $(readlink "/proc/$old/exe" || :) == /pilot-mihomo ]]; then
            kill "$1" "$old"
        fi
    fi
}
case $1 in
    start)
        if [[ -f $pid_file ]] && [[ $(readlink "/proc/$(cat "$pid_file")/exe" || :) == /pilot-mihomo ]]; then exit 0; fi
        mkdir -m 700 -p /var/lib/pilot-mihomo
        if ! /pilot-mihomo -d /var/lib/pilot-mihomo -f /pilot-config/config.yaml -t >/dev/null 2>&1; then
            echo "Mihomo rejected the current profile" >&2
            exit 1
        fi
        /pilot-mihomo -d /var/lib/pilot-mihomo -f /pilot-config/config.yaml > /run/pilot-mihomo.log 2>&1 &
        pid=$!
        printf '%s\n' "$pid" > "$pid_file"
        for (( n=0; n<80; n++ )); do
            kill -0 "$pid"
            if ip link show mihomo >/dev/null 2>&1; then
                ip route replace "${route[@]}"
                exit 0
            fi
            sleep .1
        done
        kill "$pid"
        exit 1 ;;
    stop)
        # Let Mihomo close client sockets while its TUN route still exists.
        curl -fsS --max-time 2 -X DELETE http://127.0.0.1:9090/connections >/dev/null 2>&1 || :
        ip route del "${route[@]}" 2>/dev/null || :
        kill_old -TERM
        for (( n=0; n<50; n++ )); do
            if ! ip link show mihomo >/dev/null 2>&1; then exit 0; fi
            sleep .1
        done
        kill_old -KILL
        for (( n=0; n<25; n++ )); do
            if ! ip link show mihomo >/dev/null 2>&1; then exit 0; fi
            sleep .1
        done
        exit 1 ;;
    crash) kill_old -KILL ;;
    status)
        [[ -f $pid_file ]] && [[ $(readlink "/proc/$(cat "$pid_file")/exe" || :) == /pilot-mihomo ]] &&
          ip link show mihomo >/dev/null ;;
    *) exit 2 ;;
esac
