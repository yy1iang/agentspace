#!/bin/sh
set -eu
cd "$(dirname "$0")"
printf "Trusted SSH host alias: "
IFS= read -r host
exec /usr/bin/python3 -I -B dashboard.py --host "$host" --stop
