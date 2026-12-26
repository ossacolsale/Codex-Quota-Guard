#!/usr/bin/env bash
# Run only the signed Phase 7.1 fixture on a manually disconnected host.
set -euo pipefail
export PATH=/usr/bin:/bin
umask 077

review_hooks=
scenario=warning
prepare_args=()
warning_only=
wrapper=
wrapper_allow=
if [[ ${1-} == --wrapper-enforce || ${1-} == --wrapper-shadow || ${1-} == --wrapper-allow ]]; then
    wrapper=${1#--wrapper-}
    if [[ $wrapper == allow ]]; then
        wrapper=enforce
        wrapper_allow=1
    fi
    review_hooks=1
    scenario=suite
    prepare_args+=(--wrapper "$wrapper")
    shift
elif [[ ${1-} == --review-hooks || ${1-} == --prompt-denial || ${1-} == --suite || ${1-} == --warning-only ]]; then
    review_hooks=1
    if [[ $1 == --prompt-denial ]]; then
        scenario=prompt
    elif [[ $1 == --suite || $1 == --warning-only ]]; then
        scenario=suite
        prepare_args+=(--suite)
        if [[ $1 == --warning-only ]]; then
            warning_only=1
        fi
    fi
    shift
fi
archive=${1:-${XDG_CONFIG_HOME:-$HOME/.config}/Code/CachedExtensionVSIXs/openai.chatgpt-26.1204.51411-linux-x64}
if (( $# > 1 )) || [[ $archive != /* || ! -f $archive || -L $archive ]]; then
    printf '%s\n' 'Usage: bash experiments/phase5/run_local_editor.sh [--suite|--warning-only|--review-hooks|--prompt-denial|--wrapper-enforce|--wrapper-shadow|--wrapper-allow] [/absolute/path/to/verified/VSIX]' >&2
    exit 2
fi
if (( EUID == 0 )); then
    printf '%s\n' 'Run from the non-root desktop session.' >&2
    exit 2
fi
repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
cd -- "$repo"

check_routes() {
    /usr/bin/python3 -Es -c 'from experiments.phase5.editor_fixture import verify_local_routes; verify_local_routes()'
}
check_routes

verify() {
    local expected=$1 file=$2 sum
    sum=$(/usr/bin/sha256sum -- "$file")
    if [[ ${sum%% *} != "$expected" ]]; then
        printf 'Unexpected digest for %s\n' "$file" >&2
        exit 1
    fi
}
verify e9ee8634387f71cd5a1e763fd54296285fd1f0733a0e74ecf31ada8ba15ee5d6 "$archive"
verify ddb31f390f7a0bddfec09a731ab7e7fce974fe47bd85460c93a37325afb34a67 /usr/share/code/code
verify 160a47a7a6a97c94b87eb614bc4f060d8d2252306a19122ee06159fff217c2e3 /usr/share/code/bin/code

display=()
if [[ ${DISPLAY-} =~ ^:[0-9]+(\.[0-9]+)?$ ]]; then
    display+=("DISPLAY=$DISPLAY")
    if [[ ${XAUTHORITY-} == /* ]]; then
        display+=("XAUTHORITY=$XAUTHORITY")
    fi
fi
if [[ ${WAYLAND_DISPLAY-} =~ ^wayland-[0-9]+$ && ${XDG_RUNTIME_DIR-} == "/run/user/$EUID" &&
      -S $XDG_RUNTIME_DIR/$WAYLAND_DISPLAY ]]; then
    display+=("WAYLAND_DISPLAY=$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY")
fi
if (( ${#display[@]} == 0 )); then
    printf '%s\n' 'Run the command in a terminal in the local graphical session.' >&2
    exit 2
fi

stage=$(/usr/bin/python3 -Es -m experiments.phase5.prepare_local_editor "${prepare_args[@]}" --archive "$archive")
printf 'Fixture directory: %s\n' "$stage"
mkdir -m 700 -- "$stage/run"
mock_pid=
cleanup() {
    local status=$?
    if [[ -n $mock_pid ]]; then
        kill "$mock_pid" 2>/dev/null || true
        wait "$mock_pid" 2>/dev/null || true
    fi
    printf 'exit=%s\n' "$status" >>"$stage/launcher.log"
}
trap cleanup EXIT
printf '%s\n' 'phase=copy-vsix' >"$stage/launcher.log"
# Freeze the verified archive in the disposable profile before handing it to the installer.
cp -- "$archive" "$stage/codex.vsix"
chmod 400 -- "$stage/codex.vsix"
verify e9ee8634387f71cd5a1e763fd54296285fd1f0733a0e74ecf31ada8ba15ee5d6 "$stage/codex.vsix"
touch -- "$stage/context-via-mcp"

clean_env=(
    /usr/bin/env -i PATH=/usr/bin:/bin LANG=C.UTF-8 "HOME=$stage/home"
    "CODEX_HOME=$stage/profile" "XDG_RUNTIME_DIR=$stage/run"
    "TMPDIR=$stage/tmp" "TMP=$stage/tmp" "TEMP=$stage/tmp"
    "DBUS_SESSION_BUS_ADDRESS=unix:path=$stage/run/no-session-bus"
)
editor=(/usr/share/code/bin/code --user-data-dir "$stage/user-data" --extensions-dir "$stage/extensions")
check_routes
printf '%s\n' 'phase=install-vsix' >>"$stage/launcher.log"
/usr/bin/timeout 120s "${clean_env[@]}" "${editor[@]}" --install-extension "$stage/codex.vsix"
shopt -s nullglob
installed=("$stage"/extensions/openai.chatgpt-26.1204.51411*)
if (( ${#installed[@]} != 1 )); then
    printf '%s\n' 'The exact extension was not installed in the disposable profile.' >&2
    exit 1
fi
verify 5b6424f6519e584d692a3ee8462ce9531af77f93e9dad5e025370d63442256b1 \
    "${installed[0]}/bin/linux-x86_64/codex"
rm -f -- "$stage/codex.vsix"

printf '%s\n' 'phase=start-mock' >>"$stage/launcher.log"
"${clean_env[@]}" /usr/bin/python3 -Es -m experiments.phase5.editor_fixture "$stage" serve-local 8765 \
    >"$stage/mock-process.log" 2>&1 &
mock_pid=$!
ready=
for (( attempt=0; attempt<20; attempt++ )); do
    kill -0 "$mock_pid" || exit 1
    if [[ -f $stage/mock.ready ]] &&
       /usr/bin/curl -q -fsS --noproxy '*' --max-time 1 http://127.0.0.1:8765/v1/models >/dev/null 2>&1; then
        ready=1
        break
    fi
    sleep 0.1
done
if [[ -z $ready ]]; then
    printf '%s\n' 'The synthetic loopback provider did not start.' >&2
    exit 1
fi

printf 'Keep the machine offline until you close the disposable editor window.\n'
if [[ -n $review_hooks ]]; then
    printf 'In Codex scegli Review hooks (oppure digita /hooks), approva i quattro hook di prova, poi digita /exit.\n'
    check_routes
    (
        cd -- "$stage/workspace"
        "${clean_env[@]}" "TERM=${TERM:-xterm}" "${installed[0]}/bin/linux-x86_64/codex" --no-daemon
    )
    if [[ $scenario != suite ]]; then
        printf '%s\n' "$scenario" >"$stage/case"
        printf 'Nella finestra VS Code, apri Codex e invia fixture una volta.\n'
    fi
    if [[ $scenario == prompt ]]; then
        printf 'È atteso un messaggio di blocco di Codex Quota Guard.\n'
    fi
else
    printf 'Start with the untrusted baseline. Read %s/docs/FEASIBILITY_TEST_REPORT.md for the cases.\n' "$repo"
fi
check_routes
printf '%s\n' 'phase=open-editor' >>"$stage/launcher.log"
if [[ $scenario == suite ]]; then
    fixture=("${clean_env[@]}" /usr/bin/python3 -Es -m experiments.phase5.editor_fixture "$stage")
    summary_args=()
    if [[ -n $wrapper_allow ]]; then
        cases=(patch-allow)
        summary_args=(wrapper enforce patch-allow)
    elif [[ -n $wrapper ]]; then
        cases=(terminal-allow empty)
        summary_args=(wrapper "$wrapper")
    elif [[ -n $warning_only ]]; then
        cases=(warning)
        summary_args=(warning)
    else
        mapfile -t cases < <(/usr/bin/python3 -Es -c 'from experiments.phase5.editor_fixture import SUITE_CASES; print(*SUITE_CASES, sep="\n")')
    fi
    "${fixture[@]}" suite-case "${cases[0]}"
    "${clean_env[@]}" "${display[@]}" "${editor[@]}" --new-window --wait "$stage/workspace" &
    editor_pid=$!
    printf 'Apri Codex nella finestra di prova. Usa GPT-6.2-Sol e un nuovo thread per ogni caso.\n'
    for selected in "${cases[@]}"; do
        check_routes
        kill -0 "$editor_pid" 2>/dev/null || break
        if [[ $selected != "${cases[0]}" ]]; then
            "${fixture[@]}" suite-case "$selected"
        fi
        printf '\nCaso %s. Invia fixture e attendi CQG_SYNTHETIC_DONE, un blocco o un errore.\n' "$selected"
        if ! read -r -p 'Poi premi Invio qui. Digita q e Invio per fermare la serie. ' choice || [[ $choice == q ]]; then
            break
        fi
        if [[ $selected == warning ]] && ! "${fixture[@]}" suite-ready; then
            printf 'Il primo caso non ha rilevato insieme apply_patch dichiarato e il prompt hook. La serie si ferma.\n'
            break
        fi
    done
    printf 'Chiudi la finestra VS Code di prova prima di riconnettere la rete.\n'
    wait "$editor_pid"
    "${fixture[@]}" suite-summary "${summary_args[@]}"
else
    "${clean_env[@]}" "${display[@]}" "${editor[@]}" --new-window --wait "$stage/workspace"
fi
printf 'Sanitized fixture evidence, when available: %s/hook.jsonl and %s/mock.jsonl\n' "$stage" "$stage"
