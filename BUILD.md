# Reproduce and test the standalone installer

The runtime uses a verified Ubuntu export and a Linux Mihomo executable. A source checkout contains neither binary. For a byte-for-byte build of v1.5.0, start from the matching [release assets](https://github.com/yy1iang/agentspace/releases/tag/v1.5.0) in `agent-space/dist/` and the matching source tag. Use a Linux machine with Python 3.9+, Bash and GNU checksum tools. No Docker daemon or network is needed for these checks.

```bash
set -eu
name=agent-space-1.5.0-linux-amd64
assets=$(mktemp -d)
(cd agent-space/dist && sha256sum -c "$name.tar.gz.sha256")
tar -xzf "agent-space/dist/$name.tar.gz" -C "$assets"
bundle="$assets/$name"
mkdir "$assets/PyYAML-6.0.dist-info"
cp "$bundle/context/ubuntu-rootfs.tar.gz" "$bundle/tools/mihomo" "$assets/"
cp -R "$bundle/src/yaml" "$assets/yaml"
cp "$bundle/src/yaml/LICENSE" "$assets/PyYAML-6.0.dist-info/LICENSE"
python3 -IB agent-space/installer/build.py "$assets" --out "$assets/rebuilt"
cmp "$assets/rebuilt/$name.tar.gz" "agent-space/dist/$name.tar.gz"
python3 -IB agent-space/installer/test_package.py -v
```

Keep the original archive until comparison succeeds. The packager checks the native input digests and machine types, writes a SHA-256 file manifest and gives the tar and gzip entries deterministic metadata. The archive tests check source consistency and tampering. The suite also exercises DNS, rollback, APT replay bookkeeping, shell prompts and launcher migration. Different compression library versions can produce different compressed streams. Investigate any mismatch before release.

## Refreshing native inputs

Use an isolated, trusted Linux builder. [collect-rootfs.sh](agentspace/collect-rootfs.sh) verifies the Ubuntu Base release. [collect-debs.sh](agentspace/docker/collect-debs.sh) expects the base dpkg status on stdin and matching authenticated Ubuntu APT lists. It emits the package tar on stdout. The [Dockerfile](agentspace/docker/Dockerfile) expects `ubuntu-base.tar.gz` and `packages.tar` in a clean build context. Build with `--pull=false --network=none --no-cache`. Export a newly created, never-started container with no attached user data. Never export a deployed workspace.

Run `python3 -IB agent-space/installer/prepare-rootfs.py export.tar ubuntu-rootfs.tar.gz` to remove identity and runtime residue. Review the package inventory, provenance, permissions and contents before changing the input pins. Obtain matching upstream Mihomo and PyYAML artifacts. Use a new version for changed content. Keep release references, pinned hashes and tests consistent. Source and licensing information is in [THIRD_PARTY.md](THIRD_PARTY.md).

## Docker acceptance checks

Use a disposable Linux x86-64 VM or a separate named instance and private storage root. Follow [AGENTS.md](AGENTS.md). Test offline import, repeated installation without replacement, SSH pins, read-only and read-write grants, detach and owner-approved strict revoke. Check a credential-free live profile on an authorized network. Confirm gateway failure blocks agent DNS and fixed-IP HTTPS and that both recover after restart. Only interrupt the disposable gateway. Check APT replay after recreation and compare the image ID on a second recreation. Exercise the user timer across an approved reboot separately.

Record the exact build, environment and skipped checks. Use instance-scoped uninstall and confirm any neighboring deployment kept its IDs and start times.
