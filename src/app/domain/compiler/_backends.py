"""One step's body, for one target. The text here runs as root on somebody else's machine.

Two rules shape every line below.

**Guard before act, in `if` form and never with `&&`.** A trailing `guard && action` returns
non-zero whenever the guard is false, and under `set -e` that aborts the run on the *happy* path -
the likeliest way to write an idempotency guard that kills the script it was meant to protect.

**Every operand is `shlex.quote`d.** The payload validators are deliberately permissive: a path
only has to be absolute with no empty, `.` or `..` segment, so `/tmp/x;id`, `/etc/$(id)` and
`/etc/a b` are all storable today. Quoting - not the `--` guard, which only stops an operand being
read as an option - is what makes them inert.
"""

import re
from shlex import quote

from src.app.domain.playbooks.value_objects.os_target import Family
from src.app.domain.steps.payloads.modules import (
    AssertPayload,
    CommandPayload,
    CronPayload,
    DirectoryPayload,
    DownloadPayload,
    FilePayload,
    GroupPayload,
    LineInFilePayload,
    PackagePayload,
    RawShellPayload,
    ServicePayload,
    StepPayload,
    SysctlPayload,
    TemplatePayload,
    UserPayload,
)

# Refreshing the index is not free and not always wanted, so it is emitted once above every
# subshell and only when the version installs something. Its failure is swallowed: a transient
# mirror error should not abort a run that would have succeeded from cache, and if the package
# genuinely is not there, the install that follows fails loudly on its own.
APT_UPDATE = (
    "DEBIAN_FRONTEND=noninteractive apt-get update"
    " || echo 'script.sh: package index not refreshed' >&2"
)


# DRIFT_SPEC D2: the first statement of every branch that changes something. In a check run
# (`SCRIPTSH_CHECK` set) it leaves the step's subshell with 3, "would change", before anything is
# touched; otherwise it does nothing. Inline rather than a function, so a fragment stays whole on
# its own in a Dockerfile or an Ansible task.
DRIFT = (
    '[ -z "${SCRIPTSH_CHECK:-}" ] || exit 3; '
    '[ -z "${SCRIPTSH_STATUS_FILE:-}" ] || '
    'printf \'mark %s changed\\n\' "${_step:-0}" >> "$SCRIPTSH_STATUS_FILE"'
)
# D3: a step that cannot be checked without being run is not run at all in a check: 4.
UNCHECKED = (
    '[ -z "${SCRIPTSH_CHECK:-}" ] || exit 4; '
    '[ -z "${SCRIPTSH_STATUS_FILE:-}" ] || '
    'printf \'mark %s ran\\n\' "${_step:-0}" >> "$SCRIPTSH_STATUS_FILE"'
)


def uses_apt(family: Family) -> bool:
    return family is Family.APT


def needs_index_refresh(family: Family, payloads: list[StepPayload]) -> bool:
    return uses_apt(family) and any(isinstance(p, PackagePayload) for p in payloads)


def _package(payload: PackagePayload, family: Family) -> str:
    raw_name = payload.name_for(family)
    name = quote(raw_name)
    if uses_apt(family):
        # Not `dpkg -s`: for a package removed but not purged it exits 0 and reports
        # `deinstall ok config-files`, so a guard built on it skips the install for a package
        # that is not installed - the step then reports success having changed nothing.
        installed = (
            f"dpkg-query -W -f='${{db:Status-Status}}' -- {name} 2>/dev/null | grep -qx installed"
        )
        install = f"DEBIAN_FRONTEND=noninteractive apt-get install -y -- {name}"
        remove = f"DEBIAN_FRONTEND=noninteractive apt-get remove -y -- {name}"
        purge = f"DEBIAN_FRONTEND=noninteractive apt-get purge -y -- {name}"
        held = (
            f"dpkg-query -W -f='${{db:Status-Status}}' -- {name} 2>/dev/null"
            " | grep -Eqx 'installed|config-files'"
        )
    else:
        # Matched on output rather than exit code: apk-tools has not been consistent about the
        # latter across versions, while the former is empty when absent and the name when present.
        installed = f"apk info -e -- {name} | grep -q ."
        install = f"apk add -- {name}"
        remove = f"apk del -- {name}"
        purge = remove
        held = installed

    if payload.state == "present":
        if payload.version is not None:
            return _pinned(payload.version, raw_name, uses_apt(family))
        return f"if ! {installed}; then {DRIFT}; {install}; fi"
    if payload.state == "latest":
        return _latest(name, uses_apt(family), installed, install)
    if payload.state == "purged":
        return f"if {held}; then {DRIFT}; {purge}; fi"
    return f"if {installed}; then {DRIFT}; {remove}; fi"


def _pinned(version: str, raw_name: str, apt: bool) -> str:
    name = quote(raw_name)
    if apt:
        wanted = quote(f"installed {version}")
        query = f"dpkg-query -W -f='${{db:Status-Status}} ${{Version}}' -- {name} 2>/dev/null"
        current = f'[ "$({query})" = {wanted} ]'
        install = (
            "DEBIAN_FRONTEND=noninteractive apt-get install -y --allow-downgrades -- "
            f"{name}={quote(version)}"
        )
        return f"if ! {current}; then {DRIFT}; {install}; fi"
    listed = quote(f"{raw_name}-{version}")
    current = f"apk info -e -v -- {name} 2>/dev/null | grep -Fqx -- {listed}"
    return f"if ! {current}; then {DRIFT}; apk add -- {name}={quote(version)}; fi"


def _latest(name: str, apt: bool, installed: str, install: str) -> str:
    """A drift check skips the index refresh, so `latest` is judged against the index the machine
    already has; the apply branch refreshes first on apk, the script's own refresh covers apt."""
    if apt:
        candidate = f"apt-cache policy {name} | awk '/Candidate:/ {{ print $2 }}'"
        running = f"dpkg-query -W -f='${{Version}}' -- {name}"
        upgrade = f"DEBIAN_FRONTEND=noninteractive apt-get install -y --only-upgrade -- {name}"
        return (
            f"if ! {installed}; then {DRIFT}; {install}; else\n"
            f"  _cand=$({candidate}) || _cand=''; _have=$({running})\n"
            '  if [ -n "$_cand" ] && [ "$_cand" != "(none)" ] && [ "$_cand" != "$_have" ]; then '
            f"{DRIFT}; {upgrade}; fi\n"
            "fi"
        )
    behind = (
        f"apk version -- {name} 2>/dev/null"
        " | awk 'NR > 1 && $2 == \"<\" { found = 1 } END { exit !found }'"
    )
    return (
        f"if ! {installed}; then {DRIFT}; apk update; {install}; else\n"
        f"  if {behind}; then {DRIFT}; apk update; apk add --upgrade -- {name}; fi\n"
        "fi"
    )


def _directory(payload: DirectoryPayload) -> str:
    path = quote(payload.path)
    if payload.state == "present":
        # `install -d` is idempotent by itself and re-applies mode and owner, so this is the one
        # form in the table with no guard in front of it.
        owner = [] if payload.owner is None else ["-o", quote(payload.owner)]
        install = " ".join(["install", "-d", "-m", quote(payload.mode), *owner, "--", path])
        settled = [f"[ -d {path} ]", _mode_is(path, payload.mode)]
        if payload.owner is not None:
            settled.append(_owner_is(path, payload.owner))
        return f"if ! {{ {' && '.join(settled)}; }}; then {DRIFT}; {install}; fi"
    # `rmdir`, never `rm -rf`: somebody who wrote "this directory should not exist" did not write
    # "delete whatever is inside it", and a non-empty directory failing the step is the safer
    # reading of a path that arrived as JSON.
    return f"if [ -d {path} ]; then {DRIFT}; rmdir -- {path}; fi"


def _command(payload: CommandPayload) -> str:
    # No `--`: most allowlisted binaries do not accept one, and `ip -- addr` simply fails. What
    # protects this line is the allowlist on argv[0] plus the quoting of every element.
    return " ".join(quote(argument) for argument in payload.argv)


def literal(text: str) -> str:
    """Text the author wrote, as one double-quoted word that expands to exactly itself.

    Not `shlex.quote`: single quotes would be inert too, but shellcheck reports `$X` inside them
    as SC2016 at info severity, so every file mentioning a variable would be refused by the gate.
    Not a quoted heredoc either: bashlex, which the gate also runs, rejects `<<'EOF'` outright.
    Inside double quotes exactly four characters are special, and escaping each of them leaves
    nothing to expand - newlines and tabs pass through, so a multi-line file stays readable.
    """
    escaped = text.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$").replace("`", "\\`")
    return f'"{escaped}"'


_PLACEHOLDER = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}")


def template_literal(text: str) -> str:
    """Like `literal`, except that a complete `${NAME}` is left to expand on the target (N8).
    Every other `$` - `$host`, `$(…)` - is escaped, so a template has exactly one expansion form,
    the documented secrets placeholder."""
    pieces: list[str] = []
    cursor = 0
    for match in _PLACEHOLDER.finditer(text):
        pieces.append(literal(text[cursor : match.start()])[1:-1])
        pieces.append(match.group(0))
        cursor = match.end()
    pieces.append(literal(text[cursor:])[1:-1])
    return f'"{"".join(pieces)}"'


def _write_if_different(path: str, raw_path: str, value: str, mode: str, owner: str | None) -> str:
    """`_content` assigned once, compared byte for byte with `cmp`, written through a temp file
    and `mv`, then mode and owner re-applied - the `file` module's shape, shared."""
    return "\n".join(
        [
            f"_content={value}",
            f"if ! printf '%s' \"$_content\" | cmp -s - {path}; then",
            f"  {DRIFT}",
            f"  _tmp=$(mktemp {quote(raw_path + '.XXXXXX')})",
            '  printf \'%s\' "$_content" > "$_tmp"',
            f'  mv -f "$_tmp" {path}',
            "fi",
            *_ownership(path, mode, owner),
        ]
    )


def _ownership(path: str, mode: str, owner: str | None) -> list[str]:
    """Checked on every run, outside any content guard: mode and owner drift on their own."""
    lines = [f"if ! {_mode_is(path, mode)}; then {DRIFT}; chmod {quote(mode)} {path}; fi"]
    if owner is not None:
        lines.append(
            f"if ! {_owner_is(path, owner)}; then {DRIFT}; chown {quote(owner)} {path}; fi"
        )
    return lines


def _mode_is(path: str, mode: str) -> str:
    """`stat -c %a` prints the mode without leading zeros, in GNU coreutils and BusyBox alike."""
    return f'[ "$(stat -c %a {path})" = {quote(format(int(mode, 8), "o"))} ]'


def _owner_is(path: str, owner: str) -> str:
    """`user` or `user:group`, compared in the form it was written."""
    shown = "%U:%G" if ":" in owner else "%U"
    return f'[ "$(stat -c {shown} {path})" = {quote(owner)} ]'


def _file(payload: FilePayload) -> str:
    path = quote(payload.path)
    if payload.state == "absent":
        # `rm -f` on a directory fails, which is the point: "this file should not exist" said
        # nothing about a directory that happens to be there.
        return f"if [ -e {path} ] || [ -L {path} ]; then {DRIFT}; rm -f {path}; fi"
    # Assigned once and compared with `cmp` against the exact bytes. Not through `$(…)`, which
    # strips trailing newlines: a file differing only in its final newline would compare equal
    # and never be fixed. A missing file makes `cmp` exit 2, which `!` turns into a write.
    return "\n".join(
        [
            f"_content={literal(payload.content)}",
            f"if ! printf '%s' \"$_content\" | cmp -s - {path}; then",
            f"  {DRIFT}",
            f"  _tmp=$(mktemp {quote(payload.path + '.XXXXXX')})",
            '  printf \'%s\' "$_content" > "$_tmp"',
            f'  mv -f "$_tmp" {path}',
            "fi",
            *_ownership(path, payload.mode, payload.owner),
        ]
    )


def _line_in_file(payload: LineInFilePayload) -> str:
    path = quote(payload.path)
    line = literal(payload.line)
    if payload.state == "present":
        # The newline is added first when the file lacks a trailing one, or the new line would
        # fuse with the last - `tail -c1` captured through `$(…)` is empty exactly when the last
        # byte is a newline.
        return "\n".join(
            [
                f"if ! grep -qxF -- {line} {path} 2>/dev/null; then",
                f"  {DRIFT}",
                f'  if [ -s {path} ] && [ -n "$(tail -c1 {path})" ]; then',
                f"    printf '\\n' >> {path}",
                "  fi",
                f"  printf '%s\\n' {line} >> {path}",
                "fi",
            ]
        )
    # Rewritten through `cat >` rather than `mv`, so the file keeps its inode, mode and owner.
    # `grep -v` exits 1 when it selects nothing - every line was the one being removed - which
    # is a success here, not a failure.
    return "\n".join(
        [
            f"if grep -qxF -- {line} {path} 2>/dev/null; then",
            f"  {DRIFT}",
            f"  _tmp=$(mktemp {quote(payload.path + '.XXXXXX')})",
            f'  grep -vxF -- {line} {path} > "$_tmp" || true',
            f'  cat "$_tmp" > {path}',
            '  rm -f "$_tmp"',
            "fi",
        ]
    )


def _service(payload: ServicePayload, family: Family) -> str:
    name = quote(payload.name)
    lines: list[str] = []
    if uses_apt(family):
        if payload.enabled is True:
            lines.append(
                f"if ! systemctl is-enabled --quiet {name}; then "
                f"{DRIFT}; systemctl enable {name}; fi"
            )
        elif payload.enabled is False:
            lines.append(
                f"if systemctl is-enabled --quiet {name}; then "
                f"{DRIFT}; systemctl disable {name}; fi"
            )
        if payload.state == "started":
            lines.append(
                f"if ! systemctl is-active --quiet {name}; then {DRIFT}; systemctl start {name}; fi"
            )
        elif payload.state == "stopped":
            lines.append(
                f"if systemctl is-active --quiet {name}; then {DRIFT}; systemctl stop {name}; fi"
            )
        elif payload.state in ("restarted", "reloaded"):
            verb = "restart" if payload.state == "restarted" else "reload"
            lines.append(f"{UNCHECKED}; systemctl {verb} {name}")
        return "\n".join(lines)

    # OpenRC. `rc-update show` prints "  name | runlevels"; the first field is compared whole,
    # because a word match would find `nginx` inside `nginx-debug`. The match happens inside awk,
    # which reads to the end: a `| grep -q` would exit on the first hit, and under pipefail the
    # SIGPIPE it leaves upstream makes the pipeline report "absent" for a service that is there -
    # turning an idempotent enable into a repeat and silently skipping a disable. CI caught it.
    in_default = (
        f"rc-update show default | awk -v s={name} '$1 == s {{ found = 1 }} END {{ exit !found }}'"
    )
    running = f"rc-service {name} status >/dev/null 2>&1"
    if payload.enabled is True:
        lines.append(f"if ! {in_default}; then {DRIFT}; rc-update add {name} default; fi")
    elif payload.enabled is False:
        lines.append(f"if {in_default}; then {DRIFT}; rc-update del {name} default; fi")
    if payload.state == "started":
        lines.append(f"if ! {running}; then {DRIFT}; rc-service {name} start; fi")
    elif payload.state == "stopped":
        lines.append(f"if {running}; then {DRIFT}; rc-service {name} stop; fi")
    elif payload.state in ("restarted", "reloaded"):
        verb = "restart" if payload.state == "restarted" else "reload"
        lines.append(f"{UNCHECKED}; rc-service {name} {verb}")
    return "\n".join(lines)


def _user(payload: UserPayload, family: Family) -> str:
    name = quote(payload.name)
    exists = f"id -u {name} >/dev/null 2>&1"
    if payload.state == "absent":
        # The home directory stays (M11): deleting data on the strength of a JSON field is the
        # `rm -rf` the directory module already refuses.
        remove = f"userdel {name}" if uses_apt(family) else f"deluser {name}"
        return f"if {exists}; then {DRIFT}; {remove}; fi"

    shell = None if payload.shell is None else quote(payload.shell)
    home = None if payload.home is None else quote(payload.home)
    if uses_apt(family):
        create = ["useradd"]
        create += ["--system"] if payload.system else ["--create-home"]
        create += [] if shell is None else ["--shell", shell]
        create += [] if home is None else ["--home-dir", home]
    else:
        create = ["adduser", "-D"]
        create += ["-S"] if payload.system else []
        create += [] if shell is None else ["-s", shell]
        create += [] if home is None else ["-h", home]
    lines = [f"if ! {exists}; then {DRIFT}; {' '.join([*create, name])}; fi"]

    if shell is not None and uses_apt(family):
        # Reconciled where `usermod` exists. BusyBox has none, so on Alpine the shell is set at
        # creation only (M10) - a stated limit rather than a package installed behind the
        # author's back.
        current = f"awk -F: -v u={name} '$1 == u {{print $7}}' /etc/passwd"
        lines.append(
            f'if [ "$({current})" != {shell} ]; then {DRIFT}; usermod --shell {shell} {name}; fi'
        )

    for group in payload.groups or []:
        # Matched inside awk for the same pipefail reason as the OpenRC guard above: a pipeline
        # ending in `grep -q` can report a group as missing when it is not. And not a `case` or a
        # `[[ == ]]` glob, which bashlex cannot parse.
        member = (
            f"id -nG {name} | awk -v g={quote(group)} "
            "'{ for (i = 1; i <= NF; i++) if ($i == g) found = 1 } END { exit !found }'"
        )
        if uses_apt(family):
            add = f"usermod -aG {quote(group)} {name}"
        else:
            add = f"addgroup {name} {quote(group)}"
        lines.append(f"if ! {member}; then {DRIFT}; {add}; fi")
    return "\n".join(lines)


def _download(payload: DownloadPayload) -> str:
    path = quote(payload.path)
    url = quote(payload.url)
    digest = quote(payload.sha256)
    # Hashed from stdin, so the output is "<hash>  -" whatever the path contains: GNU sha256sum
    # prefixes a line with a backslash when the file name needs escaping.
    matches = f'[ -f {path} ] && [ "$(sha256sum < {path} | cut -c1-64)" = {digest} ]'
    fetched = f'[ "$(sha256sum < "$_tmp" | cut -c1-64)" = {digest} ]'
    return "\n".join(
        [
            f"if ! {{ {matches}; }}; then",
            f"  {DRIFT}",
            f"  _tmp=$(mktemp {quote(payload.path + '.XXXXXX')})",
            "  if command -v curl >/dev/null 2>&1; then",
            f"    curl -fsSL --proto '=https' -o \"$_tmp\" {url}",
            "  elif command -v wget >/dev/null 2>&1; then",
            f'    wget -q -O "$_tmp" {url}',
            "  else",
            '    rm -f "$_tmp"',
            "    echo 'script.sh: download needs curl or wget' >&2",
            "    exit 1",
            "  fi",
            f"  if ! {fetched}; then",
            '    rm -f "$_tmp"',
            f"    echo {quote('script.sh: checksum mismatch for ' + payload.url)} >&2",
            "    exit 1",
            "  fi",
            f'  mv -f "$_tmp" {path}',
            "fi",
            *_ownership(path, payload.mode, payload.owner),
        ]
    )


def _sysctl(payload: SysctlPayload) -> str:
    key = quote(payload.key)
    value = literal(payload.value)
    conf = quote(f"/etc/sysctl.d/60-script-sh-{payload.key}.conf")
    setting = literal(f"{payload.key} = {payload.value}")
    # Persisted first, applied second: a value that cannot be applied live (a read-only key in a
    # container) still stops the run, but only after the reboot-time setting is in place.
    return "\n".join(
        [
            f"if ! printf '%s\\n' {setting} | cmp -s - {conf}; then",
            f"  {DRIFT}",
            f"  printf '%s\\n' {setting} > {conf}",
            "fi",
            f'if [ "$(sysctl -n {key})" != {value} ]; then',
            f"  {DRIFT}",
            f"  sysctl -w {literal(payload.key + '=' + payload.value)} >/dev/null",
            "fi",
        ]
    )


def _group(payload: GroupPayload, family: Family) -> str:
    name = quote(payload.name)
    exists = f"awk -F: -v g={name} '$1 == g {{ found = 1 }} END {{ exit !found }}' /etc/group"
    if payload.state == "absent":
        remove = f"groupdel {name}" if uses_apt(family) else f"delgroup {name}"
        return f"if {exists}; then {DRIFT}; {remove}; fi"
    if uses_apt(family):
        create = " ".join(["groupadd", *(["--system"] if payload.system else []), name])
    else:
        create = " ".join(["addgroup", *(["-S"] if payload.system else []), name])
    return f"if ! {exists}; then {DRIFT}; {create}; fi"


def _fail(message: str) -> str:
    return f"echo {literal('script.sh: ' + message)} >&2; exit 1"


def _assert(payload: AssertPayload) -> str:
    """Each check names what it found and what it wanted (N1). `exit 1` leaves the subshell, and
    `set -e` in the parent then stops the whole run."""
    lines: list[str] = []
    if payload.arch is not None:
        wanted = " ".join(payload.arch)
        lines.append(
            f"if ! uname -m | awk -v a={quote(wanted)} "
            '\'BEGIN { n = split(a, ok, " ") } '
            "{ for (i = 1; i <= n; i++) if ($0 == ok[i]) found = 1 } "
            "END { exit !found }'; then"
        )
        lines.append(
            f'  echo "script.sh: this machine is $(uname -m), the playbook expects: {wanted}" >&2'
        )
        lines.append("  exit 1")
        lines.append("fi")
    for command in payload.commands or []:
        lines.append(
            f"if ! command -v {quote(command)} >/dev/null 2>&1; then "
            f"{_fail('required command not found: ' + command)}; fi"
        )
    if payload.min_free_mb is not None:
        path = quote(payload.path)
        lines.append(f"_free=$(df -Pm {path} | awk 'NR == 2 {{ print $4 }}')")
        lines.append(f'if [ "$_free" -lt {payload.min_free_mb} ]; then')
        lines.append(
            f"  echo {literal('script.sh: ' + payload.path + ' has ')}"
            f'"${{_free}} MB free, the playbook needs {payload.min_free_mb} MB" >&2'
        )
        lines.append("  exit 1")
        lines.append("fi")
    if payload.min_memory_mb is not None:
        lines.append("_memory=$(awk '/^MemTotal:/ { print int($2 / 1024) }' /proc/meminfo)")
        lines.append(f'if [ "$_memory" -lt {payload.min_memory_mb} ]; then')
        lines.append(
            f'  echo "script.sh: this machine has ${{_memory}} MB of memory, the playbook needs '
            f'{payload.min_memory_mb} MB" >&2'
        )
        lines.append("  exit 1")
        lines.append("fi")
    return "\n".join(lines)


_CRON_SHORTCUTS = {
    "@hourly": "0 * * * *",
    "@daily": "0 0 * * *",
    "@weekly": "0 0 * * 0",
    "@monthly": "0 0 1 * *",
    "@yearly": "0 0 1 1 *",
    "@annually": "0 0 1 1 *",
}


def _cron(payload: CronPayload, family: Family) -> str:
    schedule = _CRON_SHORTCUTS.get(payload.schedule, payload.schedule)
    # cron turns an unescaped % into a newline and feeds the rest to stdin (N5).
    command = payload.command.replace("%", "\\%")
    if uses_apt(family):
        raw_path = f"/etc/cron.d/script-sh-{payload.name}"
        path = quote(raw_path)
        if payload.state == "absent":
            return f"if [ -e {path} ]; then {DRIFT}; rm -f {path}; fi"
        content = (
            "# managed by script.sh\n"
            "SHELL=/bin/sh\n"
            "PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin\n"
            f"{schedule} {payload.user} {command}\n"
        )
        return _write_if_different(path, raw_path, literal(content), "0644", "root")

    # BusyBox crond reads one file per user. The entry carries its marker at the end of the
    # line, where crond hands it to sh as a comment; it is matched as the exact end, in awk (N6).
    crontab = quote(f"/etc/crontabs/{payload.user}")
    marker = f" # script.sh:{payload.name}"
    entry = literal(f"{schedule} {command}{marker}")
    drop = (
        f"awk -v m={quote(marker)} "
        "'length($0) < length(m) || substr($0, length($0) - length(m) + 1) != m' "
        f'{crontab} > "$_tmp"'
    )
    marked = (
        f"awk -v m={quote(marker)} "
        "'length($0) >= length(m) && substr($0, length($0) - length(m) + 1) == m { found = 1 } "
        f"END {{ exit !found }}' {crontab}"
    )
    if payload.state == "absent":
        return "\n".join(
            [
                f"if [ -f {crontab} ] && {marked}; then",
                f"  {DRIFT}",
                "  _tmp=$(mktemp)",
                f"  {drop}",
                f'  cat "$_tmp" > {crontab}',
                '  rm -f "$_tmp"',
                "fi",
            ]
        )
    return "\n".join(
        [
            f"if [ ! -e {crontab} ]; then {DRIFT}; touch {crontab}; fi",
            f"if ! {_mode_is(crontab, '0600')}; then {DRIFT}; chmod 0600 {crontab}; fi",
            f"if ! grep -qxF -- {entry} {crontab}; then",
            f"  {DRIFT}",
            "  _tmp=$(mktemp)",
            f"  {drop}",
            f"  printf '%s\\n' {entry} >> \"$_tmp\"",
            f'  cat "$_tmp" > {crontab}',
            '  rm -f "$_tmp"',
            "fi",
        ]
    )


def _template(payload: TemplatePayload) -> str:
    return _write_if_different(
        quote(payload.path),
        payload.path,
        template_literal(payload.content),
        payload.mode,
        payload.owner,
    )


_LABEL_LIMIT = 80


def label_of(payload: StepPayload) -> str:
    """What the run report prints for a step: the module and the one field that names its
    subject. One line, bounded, because it goes to somebody's terminal mid-run."""
    match payload:
        case PackagePayload() | ServicePayload() | UserPayload() | GroupPayload():
            subject = payload.name
        case DirectoryPayload() | FilePayload() | LineInFilePayload() | TemplatePayload():
            subject = payload.path
        case DownloadPayload():
            subject = payload.path
        case CommandPayload():
            subject = " ".join(payload.argv)
        case RawShellPayload():
            subject = next(
                (line.strip() for line in payload.script.split("\n") if line.strip()), ""
            )
        case SysctlPayload():
            subject = f"{payload.key} = {payload.value}"
        case CronPayload():
            subject = payload.name
        case AssertPayload():
            subject = "preconditions"
    label = f"{payload.module} {subject}".replace("\t", " ")
    return label if len(label) <= _LABEL_LIMIT else f"{label[: _LABEL_LIMIT - 1]}…"


def body_of(payload: StepPayload, family: Family) -> str:
    match payload:
        case PackagePayload():
            return _package(payload, family)
        case DirectoryPayload():
            return _directory(payload)
        case CommandPayload():
            return _command(payload)
        case RawShellPayload():
            return payload.script
        case FilePayload():
            return _file(payload)
        case LineInFilePayload():
            return _line_in_file(payload)
        case ServicePayload():
            return _service(payload, family)
        case UserPayload():
            return _user(payload, family)
        case DownloadPayload():
            return _download(payload)
        case SysctlPayload():
            return _sysctl(payload)
        case GroupPayload():
            return _group(payload, family)
        case AssertPayload():
            return _assert(payload)
        case CronPayload():
            return _cron(payload, family)
        case TemplatePayload():
            return _template(payload)
