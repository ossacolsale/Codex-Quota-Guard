#!/usr/bin/env bash
# Install only the pinned release source. No remote commands or package downloads.
set -euo pipefail
export PATH=/usr/bin:/bin
umask 077
revision=ceaf16f1db83a5dd2f2778e438f7bf6875757a90
bundle=3294203acc19cdc8397f1a46749de8112c334dca08de1e56b90c40c310c101af
source_pin=5aabe87b098e3df62ded4e8eab53c13324fb68de85d76ff6a36f2998e2259b00
usage() {
    echo 'Usage: bash install.sh [--plan] [--python-sha256 SHA256] [--reader-profile ABS_PATH] [--vsix ABS_PATH]'
    echo 'Run without arguments for guided installation or an update. --plan is read-only.'
}
action=install
reader=""
vsix=""
python_pin=""
while (( $# )); do
    case $1 in
        --plan) action=--plan; shift ;;
        --help|-h) usage; exit 0 ;;
        --python-sha256)
            [[ ${2:-} =~ ^[0-9a-f]{64}$ && -z $python_pin ]] || { usage >&2; exit 2; }
            python_pin=$2; shift 2 ;;
        --reader-profile|--vsix)
            [[ ${2:-} == /* ]] || { usage >&2; exit 2; }
            if [[ $1 == --reader-profile ]]; then
                [[ -z $reader ]] || { usage >&2; exit 2; }
                reader=$2
            else
                [[ -z $vsix ]] || { usage >&2; exit 2; }
                vsix=$2
            fi
            shift 2 ;;
        *) usage >&2; exit 2 ;;
    esac
done
if [[ $(uname -s) != Linux || $(uname -m) != x86_64 ]] || (( EUID == 0 )); then
    echo 'Require an x86-64 Linux desktop user (no sudo).' >&2
    exit 1
fi
if ! /usr/bin/python3 -I -S -c 'import os,pwd,sys; sys.exit(not (sys.version_info >= (3,11) and os.environ.get("HOME") == pwd.getpwuid(os.getuid()).pw_dir))'; then
    echo 'Require system Python 3.11+ and your own desktop HOME.' >&2
    exit 1
fi
if [[ ! -t 0 ]]; then action=--plan; fi
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
root="$HOME/.local/state/cqg-shadow"
stage=$(mktemp -d /tmp/cqg-install-XXXXXXXX)
trap 'rm -rf -- "$stage"' EXIT
if [[ -f source.zip && ! -L source.zip ]]; then
    cp -- source.zip "$stage/source.zip"
else
    if [[ ! -d .git && ! -f .git ]]; then
        echo 'Use the tested Linux release ZIP (not the automatic GitHub source archive) or a reviewed Git checkout.' >&2
        exit 1
    fi
    # A shallow release checkout may not contain the pinned ancestor. The
    # current committed source must reproduce the exact independent source pin.
    if git cat-file -e "$revision^{tree}" 2>/dev/null; then
        source_revision=$revision
    else
        source_revision=$(git rev-parse --verify HEAD)
    fi
    /usr/bin/python3 -I -S tools/build_release.py source --revision "$source_revision" --output "$stage/source.zip"
fi
if [[ $(sha256sum "$stage/source.zip") != "$source_pin  $stage/source.zip" ]]; then
    echo 'Reviewed source archive SHA-256 mismatch.' >&2
    exit 1
fi
/usr/bin/python3 -I -S -m zipfile -e "$stage/source.zip" "$stage"
if [[ ! -e $root/control && ! -L $root/control ]]; then
    /usr/bin/python3 -I -S -B -c '
import runpy, sys
sys.path.insert(0, sys.argv[1])
runpy.run_module("experiments.phase5.setup_wizard", run_name="__main__")
' "$stage" "$PWD" "$revision" "$bundle" "$action" "$python_pin" "$reader" "$vsix"
    exit
else
    if [[ -n $reader || -n $vsix ]]; then
        echo 'Existing deployments keep their approved profiles and runtime.' >&2
        exit 2
    fi
    python_pin=$(/usr/bin/python3 -I -S -B -c '
import runpy, sys
sys.path.insert(0, sys.argv.pop(1))
runpy.run_module("experiments.phase5.host_release", run_name="__main__")
' "$stage" "$root" "$python_pin")
fi
/usr/bin/python3 -I -S -B -c '
import runpy, sys
sys.path.insert(0, sys.argv.pop(1))
runpy.run_module("experiments.phase5.install_linux", run_name="__main__")
' "$stage" "$revision" "$python_pin" "$bundle" "$action"
