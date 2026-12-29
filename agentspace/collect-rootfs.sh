#!/usr/bin/env bash
# Run in the proxied build environment. Use the release signing keyring supplied by Ubuntu.
set -euo pipefail
umask 077
staging=$(mktemp -d)
trap 'rm -rf -- "$staging"' EXIT
cd "$staging"

arch=$(dpkg --print-architecture)
case "$arch" in
    amd64|arm64) ;;
    *) printf 'Unsupported Ubuntu Base architecture %s\n' "$arch" >&2; exit 1 ;;
esac
release=26.04.1
archive="ubuntu-base-$release-base-$arch.tar.gz"
url=https://cdimage.ubuntu.com/ubuntu-base/releases/26.04/release
download() {
    curl --fail --silent --show-error --location --max-time 180 --output "$1" "$url/$1"
}
download SHA256SUMS
download SHA256SUMS.gpg
gpgv --keyring /usr/share/keyrings/ubuntu-archive-keyring.gpg SHA256SUMS.gpg SHA256SUMS >&2
download "$archive"
awk -v name="$archive" '$2 == ("*" name) || $2 == name {print}' SHA256SUMS > selected.sha256
sha256sum --check selected.sha256 >&2
cat "$archive"
