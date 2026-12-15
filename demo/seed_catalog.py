from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any

API = os.environ.get("API", "http://localhost:8000/api/v1")
TEAM = os.environ.get("LIBRARY_TEAM", "script.sh Library")
ALL = ["ubuntu", "debian", "alpine"]
APT = ["ubuntu", "debian"]


def pkg(
    name: str, apk: str | None = None, apt: str | None = None, state: str = "present"
) -> dict[str, Any]:
    payload: dict[str, Any] = {"module": "package", "name": name, "state": state}
    if apk or apt:
        payload["names"] = {k: v for k, v in (("apk", apk), ("apt", apt)) if v}
    return {"payload": payload}


def pkgs(*names: str) -> list[dict[str, Any]]:
    return [pkg(name) for name in names]


def svc(name: str, enabled: bool = True, state: str = "started") -> dict[str, Any]:
    return {"payload": {"module": "service", "name": name, "enabled": enabled, "state": state}}


def file(path: str, content: str, mode: str = "0644") -> dict[str, Any]:
    return {"payload": {"module": "file", "path": path, "content": content, "mode": mode}}


def directory(path: str, mode: str = "0755") -> dict[str, Any]:
    return {"payload": {"module": "directory", "path": path, "mode": mode}}


def line(path: str, text: str) -> dict[str, Any]:
    return {"payload": {"module": "line_in_file", "path": path, "line": text}}


def sysctl(key: str, value: str) -> dict[str, Any]:
    return {"payload": {"module": "sysctl", "key": key, "value": value}}


def cron(name: str, schedule: str, command: str, user: str = "root") -> dict[str, Any]:
    return {
        "payload": {
            "module": "cron",
            "name": name,
            "schedule": schedule,
            "command": command,
            "user": user,
        }
    }


def user(name: str, groups: list[str] | None = None, shell: str = "/bin/bash") -> dict[str, Any]:
    return {
        "payload": {
            "module": "user",
            "name": name,
            "groups": groups,
            "shell": shell,
            "home": f"/home/{name}",
        }
    }


def room(min_free_mb: int, min_memory_mb: int | None = None) -> dict[str, Any]:
    return {
        "payload": {
            "module": "assert",
            "path": "/",
            "min_free_mb": min_free_mb,
            "min_memory_mb": min_memory_mb,
        }
    }


PLAYBOOKS: list[tuple[str, list[str], list[str], list[dict[str, Any]]]] = [
    (
        "Nginx static site",
        APT,
        ["web", "nginx"],
        [
            room(500),
            pkg("nginx"),
            directory("/var/www/site"),
            file("/var/www/site/index.html", "<h1>It works</h1>\n"),
            file(
                "/etc/nginx/conf.d/site.conf",
                "server {\n  listen 8081;\n  root /var/www/site;\n  index index.html;\n}\n",
            ),
            svc("nginx"),
        ],
    ),
    (
        "PostgreSQL server",
        APT,
        ["database", "postgres"],
        [
            room(2000, 1024),
            pkg("postgresql"),
            pkg("postgresql-contrib"),
            svc("postgresql"),
        ],
    ),
    (
        "Redis cache",
        APT,
        ["cache", "redis"],
        [
            pkg("redis-server"),
            sysctl("vm.overcommit_memory", "1"),
            line("/etc/redis/redis.conf", "maxmemory-policy allkeys-lru"),
            svc("redis-server"),
        ],
    ),
    (
        "Docker engine with a deploy user",
        APT,
        ["containers", "docker"],
        [
            room(5000),
            pkg("docker.io"),
            user("deploy", ["docker"]),
            svc("docker"),
        ],
    ),
    (
        "Hardened SSH",
        APT,
        ["security", "ssh"],
        [
            line("/etc/ssh/sshd_config", "PermitRootLogin no"),
            line("/etc/ssh/sshd_config", "PasswordAuthentication no"),
            line("/etc/ssh/sshd_config", "MaxAuthTries 3"),
            line("/etc/ssh/sshd_config", "X11Forwarding no"),
            svc("ssh", True, "restarted"),
        ],
    ),
    (
        "Fail2ban for SSH",
        APT,
        ["security"],
        [
            pkg("fail2ban"),
            file(
                "/etc/fail2ban/jail.local",
                "[sshd]\nenabled = true\nmaxretry = 4\nbantime = 1h\nfindtime = 10m\n",
            ),
            svc("fail2ban"),
        ],
    ),
    (
        "Journald size limits",
        APT,
        ["logs", "base"],
        [
            directory("/etc/systemd/journald.conf.d"),
            file(
                "/etc/systemd/journald.conf.d/size.conf",
                "[Journal]\nSystemMaxUse=200M\nMaxRetentionSec=2week\n",
            ),
            {
                "payload": {
                    "module": "command",
                    "argv": ["systemctl", "restart", "systemd-journald"],
                }
            },
        ],
    ),
    (
        "Automatic security updates",
        APT,
        ["security", "updates"],
        [
            pkg("unattended-upgrades"),
            file(
                "/etc/apt/apt.conf.d/20auto-upgrades",
                'APT::Periodic::Update-Package-Lists "1";\n'
                'APT::Periodic::Unattended-Upgrade "1";\n',
            ),
        ],
    ),
    (
        "Python backend workstation",
        APT,
        ["dev", "python"],
        [
            room(3000),
            *pkgs(
                "python3",
                "python3-venv",
                "python3-pip",
                "git",
                "build-essential",
                "libpq-dev",
                "curl",
            ),
            directory("/opt/projects"),
        ],
    ),
    (
        "Node.js workstation",
        APT,
        ["dev", "node"],
        [room(2000), *pkgs("nodejs", "npm", "git", "build-essential")],
    ),
    (
        "Go workstation",
        APT,
        ["dev", "go"],
        [room(2000), *pkgs("golang-go", "git", "make", "gcc")],
    ),
    (
        "Java 21 runtime",
        ["ubuntu"],
        ["dev", "java"],
        [
            pkg("openjdk-21-jre-headless"),
            user("app", None, "/usr/sbin/nologin"),
            directory("/opt/app"),
        ],
    ),
    (
        "Rust build prerequisites",
        APT,
        ["dev", "rust"],
        [room(3000), *pkgs("build-essential", "curl", "pkg-config", "libssl-dev", "git")],
    ),
    (
        "Node exporter for Prometheus",
        APT,
        ["monitoring"],
        [pkg("prometheus-node-exporter"), svc("prometheus-node-exporter")],
    ),
    (
        "Time sync with chrony",
        APT,
        ["base", "time"],
        [pkg("chrony"), svc("chrony")],
    ),
    (
        "Log rotation for an app",
        APT,
        ["logs"],
        [
            directory("/var/log/myapp"),
            file(
                "/etc/logrotate.d/myapp",
                "/var/log/myapp/*.log {\n  daily\n  rotate 14\n  compress\n"
                "  missingok\n  notifempty\n}\n",
            ),
        ],
    ),
    (
        "Kernel tuning for busy web servers",
        APT,
        ["tuning", "kernel"],
        [
            sysctl("net.core.somaxconn", "4096"),
            sysctl("net.ipv4.tcp_tw_reuse", "1"),
            sysctl("vm.swappiness", "10"),
            sysctl("fs.file-max", "200000"),
        ],
    ),
    (
        "Nightly backup of /srv/app",
        APT,
        ["backup"],
        [
            directory("/var/backups/app", "0750"),
            file(
                "/usr/local/bin/backup-app.sh",
                "#!/bin/sh\ntar -czf /var/backups/app/app-$(date +%F).tar.gz /srv/app\n"
                "find /var/backups/app -name 'app-*.tar.gz' -mtime +7 -delete\n",
                "0755",
            ),
            cron("backup-app", "30 2 * * *", "/usr/local/bin/backup-app.sh"),
        ],
    ),
    (
        "Memcached",
        APT,
        ["cache"],
        [pkg("memcached"), line("/etc/memcached.conf", "-m 128"), svc("memcached")],
    ),
    (
        "HAProxy load balancer",
        APT,
        ["web", "loadbalancer"],
        [
            pkg("haproxy"),
            file(
                "/etc/haproxy/conf.d-example.cfg",
                "frontend web\n  bind *:80\n  default_backend app\n"
                "backend app\n  balance roundrobin\n  server app1 10.0.0.11:8080 check\n"
                "  server app2 10.0.0.12:8080 check\n",
            ),
            svc("haproxy"),
        ],
    ),
    (
        "Mosquitto MQTT broker",
        APT,
        ["iot", "messaging"],
        [pkg("mosquitto"), pkg("mosquitto-clients"), svc("mosquitto")],
    ),
    (
        "Certbot with automatic renewal",
        APT,
        ["security", "tls"],
        [
            pkg("certbot"),
            cron("certbot-renew", "17 3 * * *", "certbot renew --quiet"),
        ],
    ),
    (
        "Caddy web server",
        APT,
        ["web"],
        [pkg("caddy"), svc("caddy")],
    ),
    (
        "Developer essentials",
        ALL,
        ["base", "dev"],
        [pkg("curl"), pkg("git"), pkg("vim"), pkg("tmux"), pkg("htop"), pkg("rsync")],
    ),
    (
        "Network diagnostics kit",
        ALL,
        ["base", "network"],
        [
            pkg("curl"),
            pkg("tcpdump"),
            pkg("traceroute"),
            pkg("bind-tools", apk="bind-tools", apt="dnsutils"),
            pkg("mtr"),
        ],
    ),
    (
        "Sysadmin toolbox",
        ALL,
        ["base", "ops"],
        [pkg("htop"), pkg("ncdu"), pkg("jq"), pkg("rsync"), pkg("tmux")],
    ),
]


class Client:
    def __init__(self) -> None:
        self.token = ""

    def call(self, method: str, path: str, body: Any = None) -> Any:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(API + path, data=data, method=method)
        request.add_header("Content-Type", "application/json")
        if self.token:
            request.add_header("Authorization", f"Bearer {self.token}")
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                raw = response.read()
        except urllib.error.HTTPError as error:
            raise SystemExit(
                f"{method} {path}: {error.code} {error.read().decode()[:400]}"
            ) from error
        return json.loads(raw) if raw else None


def main() -> None:
    client = Client()
    login = client.call(
        "POST",
        "/auth/login",
        {"email": os.environ["LIBRARY_EMAIL"], "password": os.environ["LIBRARY_PASSWORD"]},
    )
    client.token = login["access_token"]
    workspaces = client.call("GET", "/workspaces")
    team = next((w for w in workspaces["items"] if w["name"] == TEAM), None)
    if team is None:
        team = client.call("POST", "/workspaces", {"name": TEAM})
    workspace_id = team["id"]
    have: set[str] = set()
    offset = 0
    while True:
        page = client.call("GET", f"/playbooks?workspace={workspace_id}&limit=100&offset={offset}")
        have |= {row["title"] for row in page["items"]}
        offset += 100
        if offset >= page["total"]:
            break
    for title, targets, tags, steps in PLAYBOOKS:
        if title in have:
            continue
        created = client.call(
            "POST",
            "/playbooks",
            {"title": title, "targets": targets, "workspace_id": workspace_id, "steps": steps},
        )
        playbook_id = created["id"] if "id" in created else created["playbook"]["id"]
        client.call("PATCH", f"/playbooks/{playbook_id}/access", {"visibility": "public"})
        client.call("PUT", f"/playbooks/{playbook_id}/tags", {"tags": tags})
        client.call("PUT", f"/playbooks/{playbook_id}/listing", {})
        print("published", title, file=sys.stderr)


if __name__ == "__main__":
    main()
