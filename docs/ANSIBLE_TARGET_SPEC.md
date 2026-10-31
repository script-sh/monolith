# Ansible as a compile target

**Written:** 2026-10-31. **Status: built** 2026-10-31. **Governs:** `TRUST_WAVE.md` T4, `FEATURES.md` Phase 6
"Multi-target compilation". **Builds on:** `COMPILE_TARGETS_SPEC.md` (T1, T2, T5, T7, T8).

Teams that already run Ansible want a playbook they can put in their repository and run with their
inventory, not a `curl` line. This is the fourth target of the same version.

## Decisions

| # | Decision | Reason |
|---|---|---|
| **A1** | `GET /versions/{id}/targets/ansible` returns one play: `hosts: all`, `become: true`, `gather_facts: false`. The inventory and `--limit` choose the machines | The version describes a state, not where it goes |
| **A2** | **One task per step, running that step's own checked fragment** with `ansible.builtin.shell` under `/bin/bash`, named `[i/n] <label>`; the whole document is re-checked by the publish gate at request time, as the Dockerfile is | The same fragments as Bash and the Dockerfile are what make "the same desired state" a property of the construction. Native modules (`apt`, `user`, `lineinfile`…) would be a second implementation of every module, each with its own edge cases |
| **A3** | **Every fragment is tagged `!unsafe`** | Ansible templates every string with Jinja. A step whose text contains `{{ … }}` or `{% … %}` would otherwise be evaluated on the controller - a template injection from playbook text |
| **A4** | Required variables arrive through the play's `environment`, each `"{{ NAME \| mandatory }}"`: passed with `-e` or from a vault on the controller, never written into the file | The same rule as the script: secrets are resolved where it runs, and a missing one stops before the first task |
| **A5** | Alpine first ensures bash with `ansible.builtin.raw`; apt targets refresh the index once before the first step, as the script does | The fragments need bash; `raw` needs nothing on the host |
| **A6** | Stated, not hidden: every step task reports **changed**, and check mode skips them. The fragments are idempotent, but they do not tell Ansible whether they changed anything | Saying "ok" would be a guess either way |
| **A7** | Deterministic, a header names the version, target and compilers; the YAML is parsed back before it is returned and must give back every fragment unchanged; `media_type: application/yaml`, filename `playbook-v<n>.yml`. No step is refused: a play runs on live hosts, so services and kernel settings are fine | As T8 |

## As built

- `domain/compiler/ansible.py`, pure. The use case runs it through the same gate step as the
  Dockerfile (`CompileTarget._from_fragments`).
- Verified with `ansible-core` 2.18 on Alpine: the play reaches the state, `{{ 7 * 7 }}` in a step is
  written as text, and without `DB_URL` the play stops before any step. Mutation-checked: with the
  tag removed the same step writes `49`.

## Out of scope

Native Ansible modules, roles and collections, handlers, inventories, reporting changed/ok per task.

## Tests that must exist

- shell: the play runs with the real `ansible-playbook` against the container itself and the steps'
  effect is there; a step whose text contains `{{ 7 * 7 }}` writes that text, not `49`.
- unit: one task per step in order, the Alpine and apt preludes, `mandatory` per variable, the
  YAML round trip, deterministic bytes.
- e2e: the target answers for a published version.
