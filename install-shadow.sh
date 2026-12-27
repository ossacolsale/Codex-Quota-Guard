#!/usr/bin/env bash
# Guided local install for an independently reviewed checkout.
set -euo pipefail
export PATH=/usr/bin:/bin
umask 077
if (( EUID == 0 )); then
    printf '%s\n' 'Usa il tuo utente desktop, senza sudo.' >&2
    exit 2
fi

if [[ $HOME != "$(/usr/bin/python3 -I -S -c 'import os, pwd; print(pwd.getpwuid(os.getuid()).pw_dir)')" ]]; then
    printf '%s\n' 'La directory HOME deve corrispondere al tuo utente desktop.' >&2
    exit 2
fi
managed="$HOME/.local/state/cqg-shadow"
editor="$HOME/.codex"
reader=""
staged=false
guided=false
hooks=false
local_vsix=""
while (( $# )); do
    case $1 in
        --hooks) hooks=true; shift ;;
        --staged) staged=true; shift ;;
        --guided-login) guided=true; shift ;;
        --reader-profile|--vsix)
            if (( $# < 2 )) || [[ $2 != /* ]]; then
                printf 'Serve un percorso assoluto dopo %s.\n' "$1" >&2
                exit 2
            fi
            if [[ $1 == --vsix ]]; then local_vsix=$2; else reader=$2; fi
            shift 2
            ;;
        *) break ;;
    esac
done
if "$guided" && { ! "$staged" || "$hooks" || [[ ! -t 0 ]]; }; then
    echo 'Guided login requires the reviewed staged installer and an interactive terminal.' >&2
    exit 2
fi
vsix=${4:-$local_vsix}
launcher="$HOME/.local/bin/cqg"
plan=false
if [[ ${1:-} == --plan && $# == 1 ]]; then
    plan=true
    shift
elif (( ! $# )); then
    plan=true
fi

for directory in "$HOME/.local" "$HOME/.local/state" "$managed" "$HOME/.local/bin"; do
    if [[ -L $directory ]] || { [[ -e $directory ]] && [[ ! -d $directory || ! -O $directory ]]; }; then
        printf 'Directory non idonea: %s\n' "$directory" >&2
        exit 1
    fi
done
if (( $# != 0 && ($# < 3 || $# > 4) )); then
    printf '%s\n' 'Uso: bash install-shadow.sh [--hooks] [--reader-profile PATH] [--vsix PATH] [--plan | COMMIT SHA256_GUARD SHA256_PYTHON [VSIX]]' >&2
    exit 2
fi

reviewed=${1:-}
guard_pin=${2:-}
python_pin=${3:-}
if (( $# )) && [[ ! $reviewed =~ ^[0-9a-f]{40}$ || ! $guard_pin =~ ^[0-9a-f]{64}$ || ! $python_pin =~ ^[0-9a-f]{64}$ ]]; then
    printf '%s\n' 'Servono il commit completo e le due impronte SHA-256 verificate.' >&2
    exit 2
fi
source_repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)

fingerprint() {
    /usr/bin/python3 -I -S -c 'import json,sys; print(json.load(sys.stdin)[sys.argv[1]])' "$1"
}

verify() {
    local sum
    sum=$(/usr/bin/sha256sum -- "$2")
    if [[ ${sum%% *} != "$1" ]]; then
        printf 'Impronta inattesa per %s\n' "$2" >&2
        exit 1
    fi
}

verify_installed_native() {
    /usr/bin/python3 -I -S - "$source_repo" "$1" "$native_dir" <<'PY'
from pathlib import Path
import sys

source, archive, installed = map(Path, sys.argv[1:])
sys.path.insert(0, str(source))
from codex_quota_guard.launcher import pinned_file, signed_vsix_inventory

for name, digest in signed_vsix_inventory(archive).items():
    with pinned_file(installed / name.removeprefix("native/"), digest):
        pass
PY
}

stage_launcher() {
    launcher_stage=$(mktemp -- "$managed/operator-launcher.XXXXXXXX")
    trap 'rm -f -- "$launcher_stage"' EXIT
    /usr/bin/python3 -I -S - "$1" "$managed" "$guard_pin" "$python_pin" >"$launcher_stage" <<'PY'
import shlex
import sys

source, root, guard, python = sys.argv[1:]
sys.path.insert(0, source)
from codex_quota_guard.management import _BOOTSTRAP

command = shlex.join([
    "/usr/bin/env", "-i", "PATH=/usr/bin:/bin", "/usr/bin/python3", "-I", "-S", "-c",
    _BOOTSTRAP, python, guard, root + "/packages/guard.pyz", "--managed", root,
])
print("#!/bin/bash")
print("set -euo pipefail")
print("if (( $# == 0 )); then set -- status; fi")
print('if [[ $1 == status && $# == 1 ]]; then set -- status --human; fi')
print(f'exec {command} "$@"')
PY
    chmod 700 -- "$launcher_stage"
}

stage_reviewed_bundle() {
    work=$(mktemp -d)
    trap 'rm -rf -- "$work"' EXIT
    if "$staged"; then
        cp -R -- "$source_repo/codex_quota_guard" "$work/"
    else
        git -C "$source_repo" archive "$reviewed" codex_quota_guard | tar -xf - -C "$work"
    fi
    /usr/bin/python3 -I -S -c '
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from experiments.phase5.qualify_identity import build_guard_bundle
root = Path(sys.argv[2])
build_guard_bundle(root / "codex_quota_guard", root / "guard.pyz")
' "$source_repo" "$work"
    verify "$guard_pin" "$work/guard.pyz"
}

upgrade=false
if ! "$hooks" && [[ -e $launcher || -L $launcher || -e $managed/control || -L $managed/control ]]; then
    if "$plan"; then
        printf '%s\n' 'Installazione presente. Da terminale puoi aggiornare il solo operatore CQG e mantenere i file degli hook esistenti.'
        exit 0
    fi
    verify "$python_pin" /usr/bin/python3
    stage_reviewed_bundle
    /usr/bin/python3 -I -S -c '
import runpy, sys
sys.path.insert(0, sys.argv.pop(1))
runpy.run_module("experiments.phase5.install_terminal", run_name="__main__")
' "$source_repo" "$managed" "$launcher" "$work/guard.pyz" "$reviewed" "$python_pin" "$guard_pin"
    exit
fi

if [[ -e $managed/.cqg-upgrade || -L $managed/.cqg-upgrade ]]; then
    printf '%s\n' 'Migrazione interrotta. Rilancia con la stessa release per completarla dal backup privato.'
    if "$plan"; then exit 0; fi
    upgrade=true
elif [[ -e $launcher || -L $launcher || -e $managed/control || -L $managed/control ]]; then
    pins=()
    if (( $# )); then pins=("$python_pin" "$guard_pin"); fi
    report=$(/usr/bin/python3 -I -S - "$source_repo" "$managed" "$launcher" "${pins[@]}" <<'PY'
import runpy
import sys

sys.path.insert(0, sys.argv.pop(1))
runpy.run_module("experiments.phase5.install_plan", run_name="__main__")
PY
)
    issue=$(fingerprint profile_issue <<<"$report")
    if [[ $issue != None ]]; then printf '%s\n' "$issue"; fi
    case $(fingerprint action <<<"$report") in
        keep)
            printf '%s\n' 'Bundle già aggiornato. Le quattro dichiarazioni Guard coincidono con la ricevuta: nessuna nuova approvazione.'
            exit 0
            ;;
        restore_launcher)
            printf '%s\n' 'Dichiarazioni Guard presenti. Serve soltanto ripristinare il launcher cqg.'
            if (( ! $# )); then
                printf '%s\n' 'Rilancia con il commit e le impronte già approvati per eseguire il ripristino.'
                exit 0
            fi
            verify "$python_pin" /usr/bin/python3
            verify "$guard_pin" "$managed/packages/guard.pyz"
            stage_launcher "$source_repo"
            mkdir -p -- "$HOME/.local/bin"
            ln -T -- "$launcher_stage" "$launcher"
            printf 'Launcher ripristinato: %s\n' "$launcher"
            exit 0
            ;;
        review_upgrade)
            printf '%s\n' 'La release richiesta cambia il bundle o Python. Vanno ripubblicate e riautorizzate solo le quattro dichiarazioni Guard.'
            if "$plan"; then exit 0; fi
            upgrade=true
            ;;
    esac
fi

if "$plan"; then
    printf '%s\n' 'Prima installazione. Usa install.sh con profilo lettore e VSIX verificato.'
    exit 0
fi

if "$upgrade"; then vsix="$managed/packages/extension.vsix"; fi
if [[ $reader != /* || $vsix != /* ]]; then
    printf '%s\n' 'Servono --reader-profile e --vsix con percorsi assoluti.' >&2
    exit 2
fi
if "$hooks"; then
    verify ddb31f390f7a0bddfec09a731ab7e7fce974fe47bd85460c93a37325afb34a67 /usr/share/code/code
    verify 160a47a7a6a97c94b87eb614bc4f060d8d2252306a19122ee06159fff217c2e3 /usr/share/code/bin/code
    native_dir=$(/usr/bin/python3 -I -S - "$HOME" "$vsix" <<'PY'
import json
from pathlib import Path
import sys

root = Path(sys.argv[1]) / ".vscode/extensions"
try:
    entries = json.loads((root / "extensions.json").read_bytes())
    installed = [item for item in entries if item["identifier"]["id"].lower() == "openai.chatgpt"]
except (OSError, ValueError, KeyError, TypeError):
    sys.exit("Impossibile verificare l'estensione globale di VS Code.")
if len(installed) != 1 or installed[0].get("version") != "26.1204.51411":
    version = installed[0].get("version") if len(installed) == 1 else None
    print(f"In VS Code usa «Extensions: Install from VSIX…» con questo pacchetto locale:\n{sys.argv[2]}",
          file=sys.stderr)
    sys.exit(f"Hook VS Code: trovata versione {version or 'non determinata'}. "
             "Per pubblicare le dichiarazioni serve la versione qualificata 26.1204.51411.")
location = installed[0].get("relativeLocation")
if location not in ("openai.chatgpt-26.1204.51411", "openai.chatgpt-26.1204.51411-linux-x64"):
    sys.exit("Percorso dell'estensione qualificata non riconosciuto.")
extension = root / location
if extension.resolve() != extension:
    sys.exit("Percorso dell'estensione qualificata non valido.")
print(extension / "bin/linux-x86_64")
PY
)
    verify 5b6424f6519e584d692a3ee8462ce9531af77f93e9dad5e025370d63442256b1 \
        "$native_dir/codex"
fi
verify "$python_pin" /usr/bin/python3
verify e9ee8634387f71cd5a1e763fd54296285fd1f0733a0e74ecf31ada8ba15ee5d6 "$vsix"

if "$hooks" && /usr/bin/pgrep -u "$EUID" -x code >/dev/null; then
    printf '%s\n' 'Chiudi tutte le finestre di VS Code e rilancia questo comando.' >&2
    exit 1
fi
if "$upgrade"; then
    verify_installed_native "$vsix"
    stage_reviewed_bundle
    /usr/bin/python3 -I -S -c '
import runpy, sys
sys.path.insert(0, sys.argv.pop(1))
runpy.run_module("experiments.phase5.upgrade_shadow", run_name="__main__")
' "$source_repo" "$managed" "$launcher" "$editor" "$reader" "$work/guard.pyz" "$reviewed" "$python_pin" "$guard_pin"
    exit
fi
if [[ ! -e $managed && ! -L $managed ]]; then
    mkdir -p -- "$HOME/.local/state"
    mkdir -m 700 -- "$managed"
    mkdir -m 700 -- "$managed/home" "$managed/packages" "$managed/source"
    if "$staged"; then
        cp -R -- "$source_repo/codex_quota_guard" "$source_repo/experiments" "$managed/source/"
    else
        git -C "$source_repo" archive "$reviewed" | tar -xf - -C "$managed/source"
    fi
    printf '%s\n' "$reviewed" >"$managed/source-revision"
    (cd -- "$managed/source"
     /usr/bin/python3 -Es -m experiments.phase5.qualify_identity "$managed" --stage-release "$vsix")
fi
if [[ ! -f $managed/source-revision || -L $managed/source-revision || -L $managed/source ||
      -L $managed/packages || ! -f $managed/cqg-approval.json ||
      $(cat -- "$managed/source-revision") != "$reviewed" ]]; then
    printf '%s\n' 'Preparazione locale incompleta o incompatibile.' >&2
    exit 1
fi
verify "$guard_pin" "$managed/packages/guard.pyz"
verify "$python_pin" "$managed/packages/python3"
cd -- "$managed/source"
if "$hooks"; then verify_installed_native "$managed/packages/extension.vsix"; fi
cqg=(/usr/bin/python3 -Es -m codex_quota_guard --managed "$managed")
enroll=(enroll --reader-profile "$reader")
if "$hooks"; then enroll+=(--editor-profile "$editor"); else enroll+=(--standalone); fi

if [[ ! -e $managed/cqg-deployment.json ]]; then
    if "$guided"; then
        /usr/bin/python3 -I -S -B -c '
import runpy, sys
sys.path.insert(0, sys.argv.pop(1))
runpy.run_module("experiments.phase5.setup_wizard", run_name="__main__")
' "$managed/source" login "$managed" "$reader"
    fi
    preview=$("${cqg[@]}" "${enroll[@]}")
    printf '%s\n' "$preview"
    generation=$(fingerprint release_generation <<<"$preview")
    printf '%s\n' 'Verifica che il lettore usi l’account e il workspace di fatturazione da monitorare.'
    if "$guided"; then
        read -r -p 'Type PAIR (or ASSOCIA) to authorize the quota read, local pairing and terminal observer: ' answer
    else
        read -r -p 'Scrivi ASSOCIA per autorizzare una lettura delle quote e il salvataggio locale dell’associazione: ' answer
    fi
    [[ $answer == ASSOCIA || ( $guided == true && $answer == PAIR ) ]] || exit 1
    "${cqg[@]}" "${enroll[@]}" --confirm-pairing --reviewed-release "$generation"
fi

preview=$("${cqg[@]}" setup --shadow)
printf '%s\n' "$preview"
approval=$(fingerprint approval <<<"$preview")
if "$hooks"; then
    printf '%s\n' 'Se hooks.json esiste, la procedura ne conserva una copia privata. Conferma solo dopo aver verificato che il file non contenga credenziali.'
    read -r -p 'Scrivi INSTALLA SHADOW per approvare queste sole dichiarazioni in hooks.json: ' answer
elif "$guided"; then
    # The wizard already obtained explicit consent to prepare the standalone
    # local observer; pairing was separately confirmed above. No hooks here.
    answer='INSTALLA SHADOW'
else
    read -r -p 'Scrivi INSTALLA SHADOW per attivare il lettore da terminale: ' answer
fi
[[ $answer == 'INSTALLA SHADOW' ]] || exit 1
if "$hooks" && /usr/bin/pgrep -u "$EUID" -x code >/dev/null; then
    printf '%s\n' 'VS Code è ancora aperto. Chiudilo e rilancia questo comando.' >&2
    exit 1
fi
if "$hooks" && [[ -f $editor/hooks.json && ! -L $editor/hooks.json && ! -e $managed/hooks.before.json ]]; then
    (set -o noclobber; cat -- "$editor/hooks.json" >"$managed/hooks.before.json")
fi

stage_launcher "$managed/source"
mkdir -p -- "$HOME/.local/bin"
"${cqg[@]}" setup --shadow --approve "$approval"
if ! ln -T -- "$launcher_stage" "$launcher"; then
    if "$hooks"; then "${cqg[@]}" rollback; fi
    printf '%s\n' 'Impossibile pubblicare cqg.' >&2
    exit 1
fi
if "$hooks"; then
    printf '\nApri VS Code e approva solo le quattro dichiarazioni Guard nella revisione nativa degli hook.\n'
fi
printf 'Stato: %s status\nDisattivazione: %s disable\n' "$launcher" "$launcher"
