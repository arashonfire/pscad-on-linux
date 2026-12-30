#!/bin/bash
#
# Run the installer's prerequisite step for real, inside a container of some
# distribution, and check that it left every tool the installer needs behind.
# This is what catches a package name that does not exist on that
# distribution, which the mocked tests in tests/deps.py cannot.
#
#   tests/deps-in-container.sh EXPECTED_MANAGER
#
# Meant to run as root in a throwaway container, e.g.
#
#   podman run --rm -v "$PWD:/src:ro" -w /src fedora:latest \
#       bash tests/deps-in-container.sh dnf
#
# The step's functions are cut out of install-pscad.sh rather than running the
# whole script, which would need a PSCAD installer and a desktop.
set -euo pipefail

expected="${1:?usage: $0 EXPECTED_MANAGER}"
script="$(dirname "$0")/../install-pscad.sh"

info() { printf '    %s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }
die()  { printf 'error: %s\n' "$*" >&2; exit 1; }

# From "detect_pkg_manager() {" up to, not including, the top-level block
# that calls it.
section=$(sed -n '/^detect_pkg_manager() {/,/^if \[ "\$SKIP_DEPS" -eq 0 \]; then/p' "$script" | sed '$d')
[ -n "$section" ] || { echo "could not find the prerequisite step in $script" >&2; exit 1; }
eval "$section"

. /etc/os-release
echo "Distribution: ${PRETTY_NAME:-$ID}"

pm=$(detect_pkg_manager)
echo "Detected: ${pm:-nothing}"
[ "$pm" = "$expected" ] || { echo "expected $expected" >&2; exit 1; }

install_deps "$pm"

status=0
for tool in wine winetricks curl gcc python3; do
    if command -v "$tool" >/dev/null; then
        echo "ok: $tool -> $(command -v "$tool")"
    else
        echo "MISSING: $tool" >&2; status=1
    fi
done
if [ "$pm" = apt ]; then
    if [[ $(dpkg-query -W -f='${Status}' wine32 2>/dev/null || true) == *" installed" ]]; then
        echo "ok: wine32"
    else
        echo "MISSING: wine32" >&2; status=1
    fi
fi
# Wine needs no display just to print its version.
echo "wine --version: $(wine --version 2>&1 || true)"

# A second run must find nothing left to do.
second=$(install_deps "$pm")
echo "$second"
[[ "$second" == *"already installed"* ]] || { echo "second run was not a no-op" >&2; status=1; }
exit "$status"
