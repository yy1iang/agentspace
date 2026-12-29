#!/usr/bin/env bash
set -euo pipefail
umask 077
storage=${1:?pilot storage path required}
image=${2:?local Docker image required}
scratch=$(mktemp -d "$storage/docker-mount-probe.XXXXXXXX")
second=
name=agentspace-mount-probe-${scratch##*.}
owner=$(id -u):$(id -g)
image_id=$(docker image inspect --format '{{.Id}}' "$image")
guard=0
started=0
mkdir -p "$scratch/anchor/slot" "$scratch/ro"
printf '%s\n' synthetic > "$scratch/ro/sentinel"
script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
common=(--pull=never --rm --network none --cap-drop ALL --cap-add SYS_ADMIN --cap-add CHOWN
  --cap-add SYS_CHROOT --cap-add SYS_PTRACE --cap-add DAC_OVERRIDE
  --security-opt apparmor=unconfined --security-opt no-new-privileges
  --mount "type=bind,src=$script_dir/mount-helper.py,dst=/mount-helper.py,readonly"
  --entrypoint /usr/bin/python3)
anchor() {
    docker run "${common[@]}" --mount "type=bind,src=$scratch,dst=/transfer,bind-propagation=rshared" \
        "$image_id" /mount-helper.py "$1" "$(id -u)" "$(id -g)"
}
cleanup() {
    result=$?
    trap - EXIT
    if (( started )); then docker container rm -f "$name" >/dev/null || result=1; fi
    if (( guard )); then anchor unanchor || result=1; fi
    if mountpoint -q "$scratch/anchor"; then
        printf 'Disposable mount still present at %s\n' "$scratch/anchor" >&2
        exit 1
    fi
    rm -f "$scratch/ro/sentinel"
    rmdir "$scratch/ro" "$scratch/anchor/slot" "$scratch/anchor" "$scratch" || result=1
    if [[ -n $second ]]; then
        rm -f "$second/sentinel" "$second/proof"
        rmdir "$second" || result=1
    fi
    exit "$result"
}
trap cleanup EXIT
ensure_anchor() {
    PYTHONPATH="$script_dir" python3 -B - "$scratch" "$image_id" <<'PY'
import sys
import pilot
pilot.STAGE = pilot.Path(sys.argv[1])
pilot.ensure_anchor(sys.argv[2])
PY
}
ensure_anchor
guard=1
findmnt --mountpoint "$scratch/anchor" --noheadings -o TARGET,PROPAGATION
# Simulate reboot in the disposable tree only. Leave the protected inode intact.
docker run "${common[@]}" --mount "type=bind,src=$scratch,dst=/transfer,bind-propagation=rshared" \
    "$image_id" -c 'import runpy; runpy.run_path("/mount-helper.py")["unmount"]("/transfer/anchor")'
if mountpoint -q "$scratch/anchor"; then exit 1; fi
[[ $(stat -c '%u:%g:%a' "$scratch/anchor") == 0:0:700 ]]
ensure_anchor
ensure_anchor
findmnt --mountpoint "$scratch/anchor" --noheadings -o TARGET,PROPAGATION
printf 'Restored the protected grant anchor after simulated mount loss.\n'
docker run --pull=never -d --name "$name" --label agentspace.probe=live-mount --network none \
    --cap-drop ALL --security-opt no-new-privileges --user "$owner" \
    --mount "type=bind,src=$scratch/anchor,dst=/run/grant-transfer,bind-propagation=rslave" \
    --entrypoint /usr/bin/python3 "$image_id" -u -c '
import errno, sys, time
from pathlib import Path
directory = Path(sys.argv[1])
held = None
print("observer ready")
while True:
    try:
        if held is None:
            held = (directory / "sentinel").open()
            print("read visible", held.read().strip())
        try:
            with (directory / "sentinel").open("r+"):
                print("WRITE WINDOW")
        except OSError as error:
            if error.errno not in (errno.EROFS, errno.ENOENT):
                raise
        if held is not None and not (directory / "sentinel").exists():
            held.seek(0)
            print("after revoke, open handle still reads", held.read().strip())
            held.close()
            held = None
    except FileNotFoundError:
        pass
    time.sleep(0.001)
' "$scratch/ro" >/dev/null
started=1
second=$(mktemp -d /tmp/docker-mount-probe.XXXXXXXX)
printf '%s\n' synthetic > "$second/sentinel"
generation=$(docker inspect --format '{{.Id}} {{.State.Pid}} {{.State.StartedAt}}' "$name")
publish() {
    local path=$1 mode=$2
    local source="type=bind,src=$path,dst=/selected"
    if [[ $mode == ro ]]; then source+=,readonly; fi
    docker run "${common[@]}" --pid "container:$name" \
        --mount "type=bind,src=$scratch/anchor,dst=/transfer,bind-propagation=rshared" \
        --mount "$source" "$image_id" /mount-helper.py grant "$path" slot "$mode"
}
revoke() {
    docker run "${common[@]}" --pid "container:$name" \
        "$image_id" /mount-helper.py revoke "$1"
}
publish "$scratch/ro" ro
docker exec --user "$owner" "$name" cat "$scratch/ro/sentinel"
revoke "$scratch/ro"
docker exec --user "$owner" "$name" test ! -e "$scratch/ro/sentinel"
docker exec --user "$owner" "$name" test ! -x /run/grant-transfer
publish "$second" rw
docker exec --user "$owner" "$name" sh -c 'umask 077; printf ok > "$1/proof"' sh "$second"
[[ $(stat -c '%u:%g' "$second/proof") == "$owner" && $(cat "$second/proof") == ok ]]
revoke "$second"
docker exec --user "$owner" "$name" test ! -e "$second/sentinel"
[[ $(docker inspect --format '{{.Id}} {{.State.Pid}} {{.State.StartedAt}}' "$name") == "$generation" ]]
observation=$(docker logs "$name")
printf '%s\n' "$observation"
[[ $observation == *"read visible synthetic"* && $observation == *"after revoke, open handle still reads synthetic"* ]]
[[ $observation != *"WRITE WINDOW"* ]]
printf 'Same-process RO, RW and normal revocation passed on two absolute paths.\n'
