"""The layered context, resolved and turned into a subshell prologue.

`env` merges key by key with the step's key winning; `cwd`, `run_as` and `umask` are replaced
whole. The asymmetry is the point: `env` is a bag of independent facts, while `cwd` is one fact,
and merging scalars would mean a step could never override the version's working directory without
also restating everything else.

One consequence worth stating rather than discovering: `StepContext` normalises an empty mapping to
`None`, so there is no spelling of "run this step with *none* of the version's env". Key-by-key
merge makes an inherited variable unremovable.
"""

from shlex import quote

from src.app.domain.steps.payloads.context import StepContext


def merge(version: StepContext, step: StepContext) -> StepContext:
    merged_env = {**(version.env or {}), **(step.env or {})}
    return StepContext(
        cwd=step.cwd if step.cwd is not None else version.cwd,
        env=merged_env or None,
        run_as=step.run_as if step.run_as is not None else version.run_as,
        umask=step.umask if step.umask is not None else version.umask,
    )


def prologue_lines(context: StepContext) -> list[str]:
    """`run_as` is absent on purpose: the gate refuses a version that sets it, because `runuser`
    does not exist on Alpine and `su -c` would mean re-quoting the whole step body - and getting
    that wrong yields a script that runs as the wrong user without failing.
    """
    lines: list[str] = []
    if context.umask is not None:
        # Not quoted, and it does not need to be: the payload pins it to ^[0-7]{3,4}$.
        lines.append(f"umask {context.umask}")
    if context.cwd is not None:
        lines.append(f"cd -- {quote(context.cwd)}")
    for name in sorted(context.env or {}):
        # The value is double-quoted, alone among the operands this compiler emits, because a
        # ${NAME} secret has to expand on the target. What makes that safe is the gate's
        # whole-value rule, which admits no `$` outside a complete ${NAME} and no backtick,
        # backslash or quote at all. The key needs no quoting: `export KEY=` is not a quotable
        # position, and the payload pins it to a POSIX variable name.
        lines.append(f'export {name}="{(context.env or {})[name]}"')
    return lines
