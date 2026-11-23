"""The agent's installer, `GET /install.sh` (ONBOARDING_PLAN O0b).

It runs as root on a stranger's machine, piped from curl, so everything it does is visible here:
it downloads one release binary, refuses it unless its SHA-256 equals the value pinned in this text
(served by us over TLS, a second channel from the release host's), installs it and hands the
machine token to `scriptsh agent install` on stdin.

The token is the only secret, and the one-liner (`… | sudo sh -s -- --token ssmt_…`) exposes it: it
is in the argv of `sudo` and of the `sh` that reads this script for the whole run (any local user's
`ps`), in sudo's log and in the person's shell history. That residual is accepted because an
onboarding token is bounded: it expires with its one-hour enrolment window unless it enrols a
machine, and enrols at most five (`MACHINES_SPEC.md` M22). What the script adds is nothing more:
it never echoes or exports the token, never writes it to a file, and never puts it on the command
line of a process it starts - `scriptsh` reads it from a pipe fed by the `printf` builtin.

The whole body is one function called on the last line, so a download cut anywhere defines at most
part of a function and runs nothing.

Every rendered value is checked against a strict pattern before it is placed between single
quotes, so no value can close the quote: the script is text we generate, never text we escape.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

VERSION_PATTERN: Final = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]{1,40})?$")
SHA256_PATTERN: Final = re.compile(r"^[0-9a-f]{64}$")
KEY_ID_PATTERN: Final = re.compile(r"^[0-9A-F]{16}$")
ORIGIN_PATTERN: Final = re.compile(r"^https://[A-Za-z0-9.-]{1,253}(?::[0-9]{1,5})?$")
RELEASES_PATTERN: Final = re.compile(
    r"^(?:https://[A-Za-z0-9.-]{1,253}|http://(?:127\.0\.0\.1|localhost))(?::[0-9]{1,5})?"
    r"(?:/[A-Za-z0-9._~-]+)*$"
)


@dataclass(frozen=True, slots=True)
class CliRelease:
    version: str
    sha256_amd64: str
    sha256_arm64: str
    releases_url: str


def _checked(value: str, pattern: re.Pattern[str], what: str) -> str:
    if not pattern.fullmatch(value):
        raise ValueError(f"{what} is malformed: {value!r}")
    return value


TEMPLATE: Final = """#!/bin/sh
# script.sh agent installer, served by __SERVER__/install.sh
#   curl -fsSL __SERVER__/install.sh | sudo sh -s -- --token ssmt_...
# Downloads scriptsh __VERSION__, refuses it unless its SHA-256 matches the value pinned below,
# installs it to /usr/local/bin/scriptsh and enrols this server with the token, read on stdin.
# Everything is inside main, called on the last line: a cut download runs nothing.
set -eu

fail() {
    printf 'scriptsh install: %s\\n' "$1" >&2
    exit 1
}

main() {
    scriptsh_version='__VERSION__'
    scriptsh_server='__SERVER__'
    scriptsh_key_id='__KEY_ID__'
    scriptsh_releases='__RELEASES__'
    sha256_amd64='__SHA256_AMD64__'
    sha256_arm64='__SHA256_ARM64__'

    token=''
    while [ "$#" -gt 0 ]; do
        case "$1" in
            --token)
                [ "$#" -ge 2 ] || fail 'pass the machine token after --token'
                token="$2"
                shift 2
                ;;
            --token=*)
                token="${1#--token=}"
                shift
                ;;
            *)
                fail 'the only argument is --token ssmt_...'
                ;;
        esac
    done
    set --

    case "$token" in
        ssmt_*) ;;
        *) fail 'pass a machine token: --token ssmt_...' ;;
    esac
    case "$token" in
        *[!A-Za-z0-9_-]*) fail 'the machine token has characters a token never has' ;;
    esac

    [ "$(id -u)" -eq 0 ] || fail 'run it as root: ... | sudo sh -s -- --token ssmt_...'
    [ "$(uname -s)" = Linux ] || fail 'the agent runs on Linux only'

    machine="$(uname -m)"
    case "$machine" in
        x86_64 | amd64)
            arch=amd64
            expected="$sha256_amd64"
            ;;
        aarch64 | arm64)
            arch=arm64
            expected="$sha256_arm64"
            ;;
        *) fail "no scriptsh build for this architecture: $machine" ;;
    esac
    if command -v getconf >/dev/null 2>&1 && [ "$(getconf LONG_BIT)" = 32 ]; then
        fail "this is a 32-bit system on a $machine kernel; scriptsh is built for 64-bit only"
    fi
    if [ ! -d /run/systemd/system ] || ! command -v systemctl >/dev/null 2>&1; then
        fail 'no systemd here: install scriptsh by hand, run: scriptsh agent run'
    fi
    command -v sha256sum >/dev/null 2>&1 || fail 'sha256sum is needed to check the download'

    url="$scriptsh_releases/v$scriptsh_version/scriptsh-linux-$arch"
    staged="/usr/local/bin/.scriptsh.$$"
    download="$(mktemp)"
    trap 'rm -f "$download" "$staged"' EXIT
    trap 'exit 1' HUP INT TERM

    protocols='=https'
    case "$scriptsh_releases" in
        http://127.0.0.1[:/]* | http://localhost[:/]*) protocols='=http,https' ;;
    esac

    printf 'Downloading scriptsh %s for linux/%s\\n' "$scriptsh_version" "$arch"
    if command -v curl >/dev/null 2>&1; then
        curl -fsSL --proto "$protocols" --proto-redir "$protocols" --tlsv1.2 \\
            --connect-timeout 10 --max-time 300 -o "$download" "$url" ||
            fail "could not download $url"
    elif command -v wget >/dev/null 2>&1; then
        wget -q -T 60 -O "$download" "$url" || fail "could not download $url"
    else
        fail 'curl or wget is needed to download scriptsh'
    fi

    actual="$(sha256sum "$download" | cut -d ' ' -f 1)"
    [ "$actual" = "$expected" ] ||
        fail "the download's SHA-256 is $actual, not the pinned $expected: nothing was installed"

    mkdir -p /usr/local/bin
    cp "$download" "$staged"
    chmod 0755 "$staged"
    mv -f "$staged" /usr/local/bin/scriptsh
    printf 'Installed /usr/local/bin/scriptsh %s\\n' "$scriptsh_version"

    printf '%s\\n' "$token" |
        /usr/local/bin/scriptsh agent install \\
            --server "$scriptsh_server" --key-id "$scriptsh_key_id" --token-stdin
}

main "$@"
"""


def install_script(release: CliRelease, *, server: str, key_id: str) -> str:
    values = {
        "__VERSION__": _checked(release.version, VERSION_PATTERN, "The CLI version"),
        "__SHA256_AMD64__": _checked(release.sha256_amd64, SHA256_PATTERN, "The amd64 SHA-256"),
        "__SHA256_ARM64__": _checked(release.sha256_arm64, SHA256_PATTERN, "The arm64 SHA-256"),
        "__RELEASES__": _checked(release.releases_url, RELEASES_PATTERN, "The releases URL"),
        "__SERVER__": _checked(server, ORIGIN_PATTERN, "The server origin"),
        "__KEY_ID__": _checked(key_id, KEY_ID_PATTERN, "The signing key id"),
    }
    rendered = TEMPLATE
    for placeholder, value in values.items():
        rendered = rendered.replace(placeholder, value)
    return rendered
