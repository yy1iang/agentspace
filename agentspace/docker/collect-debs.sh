#!/usr/bin/env bash
# Run in the existing online Ubuntu 26 container with authenticated APT lists.
set -euo pipefail
umask 077
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
mkdir -p "$scratch/debs/partial"
cat > "$scratch/status"
apt-get -q -y --download-only --no-install-recommends \
    -o Debug::NoLocking=1 \
    -o "Dir::State::status=$scratch/status" \
    -o "Dir::Cache::archives=$scratch/debs" \
    install bash ca-certificates curl iproute2 iptables openssh-server python3 procps >&2
shopt -s nullglob
files=("$scratch"/debs/*.deb)
(( ${#files[@]} > 0 ))
tar -C "$scratch/debs" -cf - -- "${files[@]##*/}"
