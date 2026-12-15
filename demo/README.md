# Demo fleet

Eight machines for showing the product, each a container on the stack's network with its own
name and address, an `sshd`, and a `scriptsh agent` enrolled into your workspace:

| machine | role | talks to |
|---|---|---|
| `web-1`, `web-2` | web | `app-*` on 8080, and the internet on 443; `web-1` pulses the CPU for 3 min every 10 |
| `app-1` .. `app-5` | app | `db-1` on 5432 (1 to 5 connections, so lines differ in width) |
| `db-1` | db | listens on 5432 |

```
make up                          # the platform first
MACHINE_TOKEN=ssmt_... make demo-up
make demo-ssh m=web-1            # ssh in as `demo` (passwordless sudo)
make demo-down                   # stop, keep enrolment
make demo-reset                  # stop and forget the machines
```

SSH ports are `127.0.0.1:2201` (web-1) to `2208` (app-5); the key is `demo/id_ed25519`
(created on first run, never committed). The agent comes from `../cli/bin/scriptsh`
(`make build` in `cli/`); override with `SCRIPTSH_BIN`. Containers have no systemd, so a
`service` step cannot run here; package, file, user and command steps can.

## Catalog

`LIBRARY_EMAIL=... LIBRARY_PASSWORD=... python3 demo/seed_catalog.py` publishes 26 playbooks (web servers,
databases, hardening, dev workstations, monitoring, tuning, backups) into the team
`script.sh Library` of that account and lists them in the catalog; running it again skips the
titles that exist. Publishing is throttled to 30 versions per 10 minutes per person.
