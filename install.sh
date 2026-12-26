#!/usr/bin/env bash
# Install only the pinned release source. No remote commands or package downloads.
set -euo pipefail
export PATH=/usr/bin:/bin
umask 077
revision=e8be4bca89799e2ffc1949a2d537ff591157c795
bundle=5a0b7d3c0f0cd9dfafcf633c80eb7faf04884e0cd6b1f0b4e50f573acc42b722
source_pin=1cc0b342e67bf630691c1d1855b94a35b2a30e7914c3affda91fc08511cb76f4
usage() {
    echo 'Usage: bash install.sh [--plan] [--python-sha256 SHA256 --reader-profile ABS_PATH --vsix ABS_PATH]'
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
    /usr/bin/python3 -I -S tools/build_release.py source --revision "$revision" --output "$stage/source.zip"
fi
if [[ $(sha256sum "$stage/source.zip") != "$source_pin  $stage/source.zip" ]]; then
    echo 'Reviewed source archive SHA-256 mismatch.' >&2
    exit 1
fi
/usr/bin/python3 -I -S -m zipfile -e "$stage/source.zip" "$stage"
if [[ ! -e $root/control && ! -L $root/control ]]; then
    if [[ $action == --plan ]]; then
        echo 'Fresh Linux installation: reviewed source verified. No changes made.'
        echo 'Prepare an independently reviewed Python SHA-256, dedicated reader profile and verified VSIX.'
        usage
        exit 0
    fi
    if [[ -z $reader || -z $vsix || -z $python_pin ]]; then
        usage >&2
        exit 2
    fi
    python_pin=$(/usr/bin/python3 -I -S -B -c '
import runpy, sys
sys.path.insert(0, sys.argv.pop(1))
runpy.run_module("experiments.phase5.host_release", run_name="__main__")
' "$stage" "$root" "$python_pin")
    bash "$stage/install-shadow.sh" --staged --reader-profile "$reader" --vsix "$vsix" "$revision" "$bundle" "$python_pin"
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
