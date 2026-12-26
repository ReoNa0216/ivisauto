#!/bin/sh
set -eu

repo=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
no_pip=false
target=''
while [ "$#" -gt 0 ]; do
    case "$1" in
        --no-pip) no_pip=true ;;
        --target-dir)
            if [ "$#" -lt 2 ] || [ -z "$2" ]; then
                printf '%s\n' '--target-dir requires a directory' >&2
                exit 2
            fi
            target=$2
            shift
            ;;
        *) printf 'Usage: %s [--no-pip] [--target-dir DIR]\n' "$0" >&2; exit 2 ;;
    esac
    shift
done

if [ "$no_pip" = false ]; then
    python=python3
    if command -v python >/dev/null 2>&1; then python=python; fi
    "$python" -m pip install -e "$repo"
fi

install_skill() {
    destination=$1/$2
    mkdir -p "$destination"
    cp -R "$repo/$3/." "$destination/"
    printf 'Installed %s in %s\n' "$2" "$destination"
}

install_skills() {
    install_skill "$1" live-image-analysis skill
    install_skill "$1" ivis-batch-sop skills/ivis-batch-sop
}

if [ -n "$target" ]; then
    install_skills "$target"
else
    found=false
    for directory in "$HOME/.agents/skills" "$HOME/.claude/skills" "$HOME/.codex/skills" \
                     "$HOME/my-skills-library" "$HOME/.gemini/config/skills"; do
        if [ -d "$directory" ]; then
            install_skills "$directory"
            found=true
        fi
    done
    if [ "$found" = false ]; then install_skills "$HOME/.agents/skills"; fi
fi
