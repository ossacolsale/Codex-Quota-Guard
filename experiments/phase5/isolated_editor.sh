#!/usr/bin/env bash
# Only for the disposable Phase 5 VS Code fixture.
set -euo pipefail

if (( $# < 3 )); then
    printf '%s\n' 'Usage: bash isolated_editor.sh STAGE PINNED_EXTENSION MODE [ARGS]' >&2
    exit 2
fi

stage=$(realpath -e -- "$1")
extension=$(realpath -e -- "$2")
mode=$3
shift 3
editor_snap=/snap/code/282
core_snap=/snap/core20/3015
native="$extension/bin/linux-x86_64/codex"
expected=d4ecbfd77bf580de8e10c5c6f1044939e85f239338cb47b865bfae282d664dcc

if [[ ! $stage =~ ^/tmp/cqg-phase5-vscode-[[:alnum:]_-]+$ ]] ||
   [[ $(stat -c '%u:%a' -- "$stage") != "$(id -u):700" ]] ||
   [[ ${extension##*/} != openai.chatgpt-26.1123.101703-linux-x64 ]] ||
   [[ $(sha256sum -- "$native" | cut -d ' ' -f 1) != "$expected" ]]; then
    printf '%s\n' 'Disposable directory or pinned extension validation failed.' >&2
    exit 1
fi

for folder in codex extensions home run source state user-data workspace; do
    if [[ ! -d "$stage/$folder" || -L "$stage/$folder" ]]; then
        printf '%s\n' 'Missing or redirected fixture directory.' >&2
        exit 1
    fi
done
if [[ ! -e "$stage/x11-tmp" ]]; then
    mkdir -m 700 -- "$stage/x11-tmp"
fi
if [[ -L "$stage/x11-tmp" || $(stat -c '%u:%a' -- "$stage/x11-tmp") != "$(id -u):700" ]]; then
    printf '%s\n' 'Invalid disposable X11 socket directory.' >&2
    exit 1
fi
if [[ ! -e "$stage/x11-tmp/.X11-unix" ]]; then
    mkdir -m 700 -- "$stage/x11-tmp/.X11-unix"
fi
if [[ ! -d "$stage/x11-tmp/.X11-unix" || -L "$stage/x11-tmp/.X11-unix" ||
      $(stat -c '%u:%a' -- "$stage/x11-tmp/.X11-unix") != "$(id -u):700" ]]; then
    printf '%s\n' 'Invalid disposable X11 socket path.' >&2
    exit 1
fi
if [[ ! -e "$stage/system" ]]; then
    mkdir -m 700 -- "$stage/system"
    printf 'root:x:0:0:Root:/root:/bin/false\nfixture:x:%s:%s:Fixture:/mnt/home:/bin/bash\n' \
        "$(id -u)" "$(id -g)" > "$stage/system/passwd"
    printf 'root:x:0:\nfixture:x:%s:\n' "$(id -g)" > "$stage/system/group"
fi
for file in system/passwd system/group; do
    if [[ -L "$stage/system" || ! -f "$stage/$file" || -L "$stage/$file" ]]; then
        printf '%s\n' 'Invalid disposable system identity fixture.' >&2
        exit 1
    fi
done

namespace=(
    /usr/bin/bwrap --unshare-net --unshare-pid --unshare-ipc --unshare-uts --hostname cqg-isolated
    --die-with-parent --cap-drop ALL --clearenv
    --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib64 /lib64
    --dir /etc --ro-bind /etc/fonts /etc/fonts
    --dir /etc/alternatives --symlink /usr/bin/mawk /etc/alternatives/awk
    --ro-bind "$stage/system/passwd" /etc/passwd --ro-bind "$stage/system/group" /etc/group
    --proc /proc --dev /dev --tmpfs /run --bind "$stage/x11-tmp" /tmp
    --bind "$stage" /mnt
    --ro-bind "$editor_snap" "$editor_snap" --ro-bind "$core_snap" /snap/core20/current
    --ro-bind "$stage/source" /mnt/source
    --ro-bind "$extension" /mnt/extensions/openai.chatgpt-26.1123.101703-linux-x64
    --setenv PATH /usr/bin:/usr/sbin:/bin --setenv LANG C.UTF-8
    --setenv HOME /mnt/home --setenv CODEX_HOME /mnt/codex
    --setenv PYTHONPATH /mnt/source --setenv XDG_RUNTIME_DIR /mnt/run
    --chdir /mnt/workspace
)
display_options=(--setenv DISPLAY :72 --setenv XAUTHORITY /mnt/display.auth)

case "$mode" in
    verify)
        exec "${namespace[@]}" /bin/bash -eu -c '
            test ! -e /home
            test ! -e /run/user
            test -z "${DISPLAY-}${WAYLAND_DISPLAY-}${XAUTHORITY-}"
            test -z "$(ip -4 route show table main)"
            test -z "$(ip -6 route show table main)"
            grep -q "^CapEff:[[:space:]]*0000000000000000$" /proc/self/status
            grep -q "^CapBnd:[[:space:]]*0000000000000000$" /proc/self/status
            /usr/bin/python3 -c "import socket; assert {name for _, name in socket.if_nameindex()} == {\"lo\"}"
            printf "%s\n" "Private display launcher mounts and network verified."
        '
        ;;
    launch)
        if [[ ! -x /usr/bin/xvfb-run || ! -x /usr/bin/Xvfb ]]; then
            printf '%s\n' 'A maintainer-installed Xvfb is required.' >&2
            exit 1
        fi
        exec "${namespace[@]}" /bin/bash -eu -c '
            test -z "$(ip -4 route show table main)"
            test -z "$(ip -6 route show table main)"
            /usr/bin/python3 -m experiments.phase5.editor_fixture /mnt serve 8765 &
            mock=$!
            trap "kill $mock 2>/dev/null || true" EXIT
            for attempt in 1 2 3 4 5; do
                if curl -fsS --noproxy "*" --max-time 1 http://127.0.0.1:8765/v1/models >/dev/null 2>&1; then
                    break
                fi
                sleep 0.1
            done
            kill -0 "$mock"
            curl -fsS --noproxy "*" --max-time 1 http://127.0.0.1:8765/v1/models >/dev/null
            umask 077
            ulimit -c 0
            display=(--server-num=72 --auth-file=/mnt/display.auth --error-file=/dev/stderr
                --server-args="-screen 0 1280x900x24 -nolisten tcp")
            editor=(/snap/code/282/usr/share/code/code --user-data-dir=/mnt/user-data --extensions-dir=/mnt/extensions
                --new-window --disable-gpu /mnt/workspace)
            export LIBGL_ALWAYS_SOFTWARE=1
            export __EGL_VENDOR_LIBRARY_FILENAMES=/usr/share/glvnd/egl_vendor.d/50_mesa.json
            /usr/bin/xvfb-run "${display[@]}" "${editor[@]}"
        '
        ;;
    screenshot)
        exec "${namespace[@]}" "${display_options[@]}" /usr/bin/import -window root /mnt/test-display.png
        ;;
    click)
        [[ $# == 2 && $1 =~ ^[0-9]{1,4}$ && $2 =~ ^[0-9]{1,4}$ ]]
        exec "${namespace[@]}" "${display_options[@]}" /usr/bin/xdotool mousemove "$1" "$2" click 1
        ;;
    key)
        [[ $# == 1 && $1 =~ ^[a-zA-Z0-9_+]+$ ]]
        exec "${namespace[@]}" "${display_options[@]}" /usr/bin/xdotool key --clearmodifiers "$1"
        ;;
    type)
        [[ $# == 1 && $1 =~ ^[a-zA-Z0-9[:space:]_.:-]{1,120}$ ]]
        exec "${namespace[@]}" "${display_options[@]}" /usr/bin/xdotool type --clearmodifiers -- "$1"
        ;;
    *)
        printf '%s\n' 'Unsupported isolated display action.' >&2
        exit 2
        ;;
esac
