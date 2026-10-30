# Generation groundwork — heredocs, module catalog, dry run, required variables

**Written:** 2026-10-30. **Status: built.** **Why:** AI generation is next. A generator needs to know the vocabulary
(catalog), to check a candidate without publishing it (dry run) and to get its idiomatic output
past the gate (heredocs). The owner then needs to know which variables a script expects before
running it (required variables).

## H — quoted heredocs pass the gate

`bashlex` rejects a quoted heredoc delimiter (`<<'EOF'`, `<<"EOF"`, `<<-'EOF'`) at any nesting
level, so any `raw_shell` using one is refused today with `compiled_script_invalid` — while
`shellcheck` accepts it and bash runs it.

| # | Decision |
|---|---|
| **H1** | bashlex parses a **copy** of the script in which every heredoc is replaced by a redirect from `/dev/null`, its body and terminator removed. shellcheck and storage see the real script, unchanged. (The first draft kept an empty unquoted heredoc; bashlex refuses even that inside a subshell, and every step is compiled into one) |
| **H2** | Bodies are removed rather than kept: an unquoted heredoc body is parsed for expansions, and the body of a quoted one is literal text that may not parse at all (`$(` in a config file) |
| **H3** | A `<<` that is not a heredoc operator (inside quotes - tracked across lines since `RUN_REPORT_SPEC.md` -, in a comment, `<<<`) is left alone; if the rewrite misreads something, the cost is a bashlex finding on a script shellcheck would also judge — never a script reaching storage unchecked, because shellcheck always runs on the real text |

## C — `GET /api/v1/modules`

No credentials, `Cache-Control: public, max-age=3600`. `{items: [{name, summary, example,
json_schema}]}` in a fixed order, `json_schema` being the module's JSON Schema exactly as the API
validates it (not `schema`, which shadows a Pydantic `BaseModel` attribute). The order and the summaries live in one domain table, `domain/steps/catalog.py`, with a test
that it names every `ModuleName` — a module cannot be added without describing it.

## V — `POST /api/v1/playbooks/validate`

Owner-authenticated. Body `{os_target, context?, steps}` — the create shape without a title.

| # | Decision |
|---|---|
| **V1** | A shape error is the usual **422**; a gate refusal is **200** `{ok: false, findings: [{field, code, message}]}`. Validation is what was asked for, so a refusal is the answer, not an error |
| **V2** | `ok: true` carries `script` — the exact text the gate checked — and `required_variables` |
| **V3** | Nothing is stored: no step row, no version, no compiled script. Steps are canonicalised in memory only |
| **V4** | The preview header carries the nil version id and number 0, because no version exists. It is a preview of the body, not of the bytes a future link will serve |
| **V5** | `503 gate_unavailable` when the checker is down, as on publish |
| **V6** | Throttled per user (60 per 10 minutes): every call runs shellcheck, and a generator retrying in a loop is the expected caller |

## R — required variables

`required_variables: string[]` on every version shape (and in a validate result), sorted.

| # | Decision |
|---|---|
| **R1** | Every `${NAME}` placeholder in an `env` value, version or step context — the documented secrets mechanism |
| **R2** | Plus every `${NAME}` / `$NAME` an author's `raw_shell` reads, where `NAME` is upper-case, never assigned in that script, not exported by the context, and not a variable the shell or the OS provides (`HOME`, `PATH`, …). Under `set -u` each of these stops the run when unset, so listing them is the only warning the owner gets |
| **R3** | It is advisory: a heuristic over `raw_shell` can miss a variable built dynamically. Placeholders in env values (R1) are exact |

## Tests

Quoted heredoc in `raw_shell` publishes, and a script that is broken *outside* the heredoc is
still refused; catalog names every module; validate stores nothing and returns findings as 200;
required variables: placeholder in env, `$NAME` read in a script, a variable assigned in the
script is not required, `HOME` is not required.

## As built

- **bashlex refuses every heredoc inside `( … )`**, not only quoted ones. The first view replaced
  quoted delimiters with an unquoted word and passed its unit tests - which were top-level - then
  failed the real gate. The view now turns each heredoc into `</dev/null`; the unit tests wrap
  every case in the subshell the compiler emits.
- A shell-layer test runs a `raw_shell` heredoc on Debian: the body lands verbatim, indentation
  included, because `raw_shell` bodies are emitted at column zero.
- Nine mutations, all caught.
