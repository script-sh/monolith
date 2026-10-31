# Known vulnerabilities in installed packages

**Written:** 2026-11-01. **Status: built** 2026-11-01. **Governs:** `FEATURES.md` Phase 6 "SBOM + CVE
scanning". **Builds on:** `RUN_HISTORY_SPEC.md`, `MACHINES_SPEC.md`, `DRIFT_SPEC.md`.

A `package` step names what a server installs but not which version: the distribution decides that
at run time, and a security update changes it later. So the useful question is not "does nginx have
CVEs" - every package has some - but "does the nginx **on this machine** have one that already has
a fix". Only the machine knows its version.

## Decisions

| # | Decision | Reason |
|---|---|---|
| **V1** | **The machine says what it has.** A report (compiler v7, only with `SCRIPTSH_REPORT`) carries the installed **source** package and version of each package the playbook installs: `packages=nginx=1.22.1-9,glibc=2.36-9%2Bdeb12u14`. `dpkg-query` `${source:Package}`/`${source:Version}` on Debian and Ubuntu, the `{origin}` of `apk list -I` on Alpine. Only the playbook's own packages, never the machine's whole inventory | OSV keys distribution advisories on source packages (`libssl3` is `openssl`). A playbook's packages are what its owner chose and can act on; a full inventory is more than a run report should carry |
| **V2** | Kept on the run, validated: at most one entry per step, names `[a-z0-9][a-z0-9+._-]*`, versions `[A-Za-z0-9.+~:_-]+`, each under 100 characters | A report is a claim from anyone who can pull (H5); bounded like every other field |
| **V3** | **Looked up in [OSV](https://osv.dev)**, the open database Debian, Ubuntu and Alpine publish to, by a job (`scan-packages`, every 15 minutes) and never in the report request: the `(ecosystem, package, version)` triples of the last 30 days' runs, each re-checked after a day, through `querybatch`, with every advisory fetched once and kept | The report endpoint stays fast and independent of a third party; advisories change slowly; one triple serves every machine that reports it |
| **V4** | Ecosystem from the run's `os`: `debian-12` → `Debian:12`, `ubuntu-24.04` → `Ubuntu:24.04:LTS` (LTS releases) or `Ubuntu:24.10`, `alpine-3.22.2` → `Alpine:v3.22`. Anything else is not scanned | The names OSV uses, checked against its API |
| **V5** | **A finding is fixable when the advisory names a fixed version** for that ecosystem and package; the rest are counted as "no fix yet", most of them rated unimportant by the distribution | "Upgrade to X" is something to do; a list of every advisory ever is noise |
| **V6** | `GET /playbooks/{id}/vulnerabilities` (view): per machine, its latest reported packages and for each the fixable advisories (id, CVE, summary, fixed version) and the count without a fix, plus when they were checked. Not yet checked is said, not shown as clean | The Machines tab already groups by machine |
| **V7** | Stated: a step installs a package but does not upgrade it, so fixing means upgrading on the machine; nothing is sent to OSV but distribution, package and version | Honest about what the platform does and does not do |

## As built

- Compiler v7: `_packages()` in every script, called only while sending a report and unable to fail
  it. `domain/packages/advisories.py` holds the parsing, the ecosystem names and the assessment;
  `OsvClient` is the adapter; `scan-packages` is in `deploy/crontab.example`.
- Checked against the live OSV API while designing: exact distribution versions are answered, and
  Debian keys advisories on source packages (`arch=source`).
- Verified live against the real OSV: an Alpine machine reported `jq`, `openssl` and `nginx` at
  current versions and was clean; a report of `openssl 3.5.0-r0` came back with 48 fixable
  advisories, shown on the Machines tab as "upgrade to 3.5.8-r0 or later".
- Fixed on the way: the Machines tab now carries a drift check's steps (`drifted`) on the last run
  and in the timeline; it showed "Would change steps" with no numbers.
- Mutation-checked: without encoding `+`, Debian's `2.36-9+deb12u14` arrives as `2.36-9 deb12u14`.

## Out of scope

The machine's other packages, language ecosystems (pip, npm), notifications on new findings,
upgrading from the playbook.

## Tests that must exist

- shell, real images: a reported run carries the source package and version (`libc6` arrives as
  `glibc`) and a `+` in a version arrives intact.
- unit: ecosystem mapping; a fixed event makes a finding fixable, its absence counts it.
- integration: the job reads triples, asks OSV once per triple (mocked), keeps advisories, skips
  what was checked within a day, and survives OSV being down.
- e2e: a report with packages is stored; the endpoint shows a machine's fixable findings.
