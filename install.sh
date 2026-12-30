#!/bin/sh
# Donezo installer for Linux and macOS:
#
#   curl -fsSL https://raw.githubusercontent.com/getAINow/donezo/master/install.sh | sh
#
# It downloads Donezo into ~/donezo, keeps the Python packages it needs inside that folder, and adds
# Donezo to your app menu. It never uses sudo. Run it again to update.
#
#   DONEZO_DIR=/some/folder   install there instead
#   DONEZO_NO_DESKTOP=1       server only: no app window, no app menu entry
#   DONEZO_REPO=...           get the code from another git address or folder
#
# Everything is in functions and main is called on the last line, so half a download runs nothing.
set -eu

REPO=${DONEZO_REPO:-https://github.com/getAINow/donezo.git}
DIR=${DONEZO_DIR:-$HOME/donezo}
# "ok", or why this Python will not do. Anaconda's own libstdc++ keeps the app window from drawing.
PROBE='import os, sys
base = getattr(sys, "base_prefix", sys.prefix)
print("conda" if os.path.isdir(os.path.join(base, "conda-meta")) else
      "old" if sys.version_info < (3, 10) else "ok")'

say() { printf '%s\n' "$*"; }
have() { command -v "$1" >/dev/null 2>&1; }

stop() {
    told=1
    printf '\n' >&2
    printf '%s\n' "$@" >&2
    exit 1
}

finish() {
    code=$?
    [ -z "$tmp" ] || rm -rf "$tmp"
    [ "$code" = 0 ] || [ -n "$told" ] || printf '\nDonezo was not installed. This step failed: %s.\n' "$step" >&2
}

is_donezo() { [ -e "$DIR/.git" ] && [ -f "$DIR/session_orchestrator.py" ]; }

kind_of() { "$1" -c "$PROBE" 2>/dev/null || :; }

# The first Python that can really make an environment goes into $python. The system's own comes first.
find_python() {
    dirs=$PATH
    case ":$PATH:" in *:/usr/bin:*) dirs="/usr/bin:$PATH" ;; esac
    old_ifs=$IFS
    IFS=:
    for dir in $dirs; do
        IFS=$old_ifs
        # On a Mac /usr/bin/python3 is too old, or a stand-in that opens a dialog.
        case $system:$dir in Darwin:/usr/bin) continue ;; *:/*) ;; *) continue ;; esac
        for name in python3 python3.14 python3.13 python3.12 python3.11 python3.10 python; do
            if [ ! -f "$dir/$name" ] || [ ! -x "$dir/$name" ]; then continue; fi
            case $(kind_of "$dir/$name") in
                conda) conda=1 ;;
                old) old=1 ;;
                ok)
                    if "$dir/$name" -m venv "$tmp/venv" >/dev/null 2>&1; then
                        python=$dir/$name
                        return
                    fi
                    rm -rf "$tmp/venv"
                    no_venv=${no_venv:-$name}
                    ;;
            esac
        done
    done
    IFS=$old_ifs
}

# $command: what to type on this system to get what is missing.
install_command() {
    set --
    if [ "$system" = Darwin ]; then
        if have brew; then
            [ -n "$python" ] || set -- "$@" python@3.12
            [ -n "$git" ] || set -- "$@" git
            command="brew install $*"
            return
        fi
        command=
        [ -n "$python" ] || command='open https://www.python.org/downloads/'
        [ -n "$git" ] || command="${command:+$command
    }xcode-select --install"
        return
    fi
    if have apt-get; then
        case $python:$no_venv:$old in
            ::1) command='get it from https://www.python.org/downloads/ (the one of this system version is too old)'
                 [ -n "$git" ] || command="$command
    sudo apt update && sudo apt install git"
                 return ;;
            ::) set -- python3 python3-venv ;;
            :python3:* | :python:*) set -- python3-venv ;;
            :*) set -- "$no_venv-venv" ;;
        esac
        [ -n "$git" ] || set -- "$@" git
        command="sudo apt update && sudo apt install $*"
        return
    fi
    if have dnf; then
        [ -n "$python" ] || set -- "python3${old:+.12}"
        command='sudo dnf install'
    elif have pacman; then
        [ -n "$python" ] || set -- python
        command='sudo pacman -S'
    elif have zypper; then
        [ -n "$python" ] || set -- "python3${old:+12}"
        command='sudo zypper install'
    else
        [ -n "$python" ] || set -- 'Python 3.10 or newer (with its venv module)'
        [ -n "$git" ] || set -- "$@" git
        command="your system's package manager, to install: $*"
        return
    fi
    [ -n "$git" ] || set -- "$@" git
    command="$command $*"
}

find_tools() {
    git=
    if have git; then git=1; fi
    # Without Apple's command line tools /usr/bin/git only opens a dialog.
    if [ "$system" = Darwin ] && [ "$(command -v git)" = /usr/bin/git ] && ! xcode-select -p >/dev/null 2>&1; then
        git=
    fi

    python='' conda='' old='' no_venv=''
    if is_donezo && [ "$(kind_of "$DIR/.venv/bin/python")" = ok ] \
        && "$DIR/.venv/bin/python" -m pip --version >/dev/null 2>&1; then
        python=$DIR/.venv/bin/python
        keep_venv=1
    else
        tmp=$(mktemp -d)
        find_python
    fi
    [ -z "$python" ] || [ -z "$git" ] || return 0

    install_command
    if [ -z "$python" ]; then
        if [ -n "$no_venv" ]; then missing="the venv part of Python"; else missing="Python 3.10 or newer"; fi
        [ -n "$git" ] || missing="$missing, and git"
    else
        missing=git
    fi
    set -- "Donezo needs $missing. To get it:" '' "    $command" '' 'then run this installer again.'
    [ -z "$conda" ] || [ -n "$python" ] || set -- "$@" \
        '(The Python from Anaconda was skipped: the Donezo window cannot draw with it.)'
    stop "$@"
}

get_code() {
    if is_donezo; then
        say "Updating Donezo in $DIR"
        # Only ever moves forward: your own changes are never stashed, reset or merged.
        if ! said=$(git -C "$DIR" -c merge.autoStash=false pull --ff-only --no-rebase 2>&1); then
            say "It could not be updated: there are changes of your own in it, or no network. git said:"
            say "$said" | sed 's/^/    /'
            say "Going on with the code that is already there."
        fi
    elif [ -e "$DIR" ] && { [ ! -d "$DIR" ] || [ -n "$(ls -A "$DIR")" ]; }; then
        stop "$DIR already exists and is not Donezo, so it was left alone." \
            "Move it away, or choose another folder by putting DONEZO_DIR in front of sh, like this:" '' \
            "    curl -fsSL https://raw.githubusercontent.com/getAINow/donezo/master/install.sh | DONEZO_DIR=~/donezo-app sh"
    else
        say "Downloading Donezo into $DIR"
        git clone -q "$REPO" "$DIR"
    fi
}

install_packages() {
    venv=$DIR/.venv/bin/python
    if [ -z "$keep_venv" ]; then
        "$python" -m venv --clear "$DIR/.venv"
    fi
    say "Installing the Python packages Donezo needs (inside its own folder)"
    "$venv" -m pip install --disable-pip-version-check -q -r "$DIR/requirements.txt"
    if [ -n "$desktop" ]; then
        say "Installing the app window (a few hundred MB the first time, this can take several minutes)"
        "$venv" -m pip install --disable-pip-version-check -q -r "$DIR/requirements-desktop.txt" || {
            say "The app window could not be installed, so Donezo will open in your browser instead."
        }
    fi
}

main() {
    told='' tmp='' keep_venv='' step='checking this computer'
    trap finish EXIT
    trap 'exit 130' INT TERM HUP
    system=$(uname -s)
    [ "$(id -u)" != 0 ] || stop "Do not run this as root or with sudo: Donezo installs for your own user only." \
        "Run the same line again as your normal user."
    case $DIR in /*) ;; *) DIR=$PWD/$DIR ;; esac
    desktop=1
    [ "${DONEZO_NO_DESKTOP:-}" != 1 ] || desktop=
    # Packages found through these would be missing when Donezo starts from the app menu.
    unset PYTHONPATH PYTHONHOME
    export GIT_TERMINAL_PROMPT=0

    step='looking for Python and git'
    say "Looking for Python and git"
    find_tools
    step='getting the code'
    get_code
    step='installing the Python packages'
    install_packages

    menu=
    if [ -n "$desktop" ]; then
        step='adding Donezo to the app menu'
        say "Adding Donezo to your app menu"
        if "$venv" "$DIR/donezo_app.py" --install-shortcut; then menu=1; fi
    fi

    if ! have claude; then
        say ''
        say "Donezo needs Claude Code, which was not found. Install it and sign in: https://code.claude.com/docs"
        say "Then run this installer again, so that Donezo knows where Claude Code is."
    fi

    say ''
    say "Donezo is installed in $DIR"
    if [ -n "$menu" ]; then
        where='your app menu'
        [ "$system" != Darwin ] || where='Spotlight or Launchpad'
        say "  Open it:    search for Donezo in $where, or type: donezo"
    elif [ -n "$desktop" ]; then
        say "  The app menu entry is not complete, see the lines above."
        say "  Open it:    \"$venv\" \"$DIR/donezo_app.py\""
    else
        say "  Start it:   \"$venv\" \"$DIR/session_orchestrator.py\" serve"
        say "              then open http://localhost:8992 in your browser"
    fi
    say "  Update it:  run this installer again, then quit Donezo and open it again"
    if [ -n "$desktop" ]; then
        say "  Remove it:  \"$venv\" \"$DIR/donezo_app.py\" --remove-shortcut"
        say "              then delete the folder $DIR"
    else
        say "  Remove it:  delete the folder $DIR"
    fi
}

# Nothing may read the rest of this script as its input.
main </dev/null
