#!/bin/sh
set -eu
AGENTSPACE_ORIGINAL_UMASK=$(umask)
export AGENTSPACE_ORIGINAL_UMASK
umask 077
cd "$(dirname "$0")"
if [ -n "${AGENTSPACE_PYTHON:-}" ]; then
    interpreter=$AGENTSPACE_PYTHON
elif [ -x /usr/bin/python3 ] && /usr/bin/python3 -c 'import sys;sys.exit(sys.version_info < (3,6))'; then
    interpreter=/usr/bin/python3
else
    interpreter=$(command -v python3) || { echo 'Python 3.6+ required' >&2; exit 1; }
fi
exec "$interpreter" -I -B install.py "$@"
