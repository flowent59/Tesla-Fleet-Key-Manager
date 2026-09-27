#!/usr/bin/env python3
"""Smoke-test the documented reverse-proxy examples against the real public server.

For each example in tesla_fleet_key_manager/app/proxy_examples/ this script
runs the real proxy in Docker (host network), in front of a real
``uvicorn public_server:app`` on 127.0.0.1:8099 serving a throw-away key, and
checks over HTTPS that:

* the official Tesla path returns 200 with the exact PEM, without redirect;
* no other path (legacy path, add-on health/admin/API paths, traversal
  attempts, prefix neighbours) reaches the add-on.

The examples are used verbatim; only the placeholder upstream IP is replaced
by 127.0.0.1 and a test TLS certificate is provided by the harness.

Requirements: Docker, curl, openssl. Usage: python tests/proxy/smoke.py [proxy ...]
Images can be overridden with NGINX_IMAGE, CADDY_IMAGE, TRAEFIK_IMAGE,
CLOUDFLARED_IMAGE.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
APP_DIR = REPO / "tesla_fleet_key_manager" / "app"
EXAMPLES = APP_DIR / "proxy_examples"
sys.path.insert(0, str(APP_DIR))

from constants import LEGACY_WELL_KNOWN_PATHS, WELL_KNOWN_PATH  # noqa: E402

DOMAIN = "ha.example.com"
PLACEHOLDER_IP = "192.168.1.10"
UPSTREAM_PORT = 8099
HTTPS_PORT = 18443

IMAGES = {
    "nginx": os.environ.get("NGINX_IMAGE", "nginx:1.27-alpine"),
    "caddy": os.environ.get("CADDY_IMAGE", "caddy:2.8-alpine"),
    "traefik": os.environ.get("TRAEFIK_IMAGE", "traefik:v3.1"),
    "cloudflared": os.environ.get("CLOUDFLARED_IMAGE", "cloudflare/cloudflared:2024.10.0"),
}

# (method, path) that must never be answered by the add-on through the proxy.
FORBIDDEN = [
    ("GET", "/"),
    ("GET", "/health"),
    ("GET", "/api/status"),
    ("GET", "/api/health"),
    ("POST", "/api/key/generate"),
    ("POST", "/api/key/regenerate"),
    ("GET", "/api/key/public.pem"),
    ("GET", "/.well-known/appspecific/"),
    ("GET", WELL_KNOWN_PATH + ".bak"),
    ("GET", WELL_KNOWN_PATH + "/"),
    ("GET", WELL_KNOWN_PATH + "/../../../health"),
    ("GET", "/.well-known/appspecific/../../health"),
    *[("GET", p) for p in LEGACY_WELL_KNOWN_PATHS],
]


def sh(*cmd: str, check: bool = True, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, check=check, text=True, capture_output=True, **kw)


def example(name: str) -> str:
    text = (EXAMPLES / name).read_text(encoding="utf-8")
    assert PLACEHOLDER_IP in text, f"{name}: placeholder IP missing"
    return text.replace(PLACEHOLDER_IP, "127.0.0.1")


def curl(method: str, path: str) -> tuple[int, str, str]:
    """HTTPS request through the proxy; returns (status, body, location)."""
    out = sh(
        "curl", "-sk", "--noproxy", "*", "--path-as-is", "-X", method, "--max-time", "10",
        "--resolve", f"{DOMAIN}:{HTTPS_PORT}:127.0.0.1",
        "-o", "/dev/stdout", "-w", "\n%{http_code} %{redirect_url}",
        f"https://{DOMAIN}:{HTTPS_PORT}{path}", check=False,
    ).stdout
    body, _, meta = out.rpartition("\n")
    status, _, location = meta.partition(" ")
    return int(status or 0), body, location


def wait_https(timeout: float = 30) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if curl("GET", "/")[0] != 0:
            return
        time.sleep(0.5)
    raise RuntimeError("proxy did not start")


def check_http_proxy(name: str, expected_pem: str) -> list[str]:
    errors = []
    status, body, location = curl("GET", WELL_KNOWN_PATH)
    if status != 200 or body.strip() != expected_pem.strip():
        errors.append(f"official path -> {status} {body[:60]!r} {location}")
    for method, path in FORBIDDEN:
        status, body, _ = curl(method, path)
        # Any add-on answer (key, "ok" health, FastAPI JSON error, 405) is a leak.
        leaked = (
            "BEGIN PUBLIC KEY" in body
            or body.strip() == "ok"
            or body.lstrip().startswith('{"detail"')
            or status in (200, 405)
        )
        if leaked:
            errors.append(f"{method} {path} not blocked by the proxy ({status} {body[:40]!r})")
    return errors


def run_nginx(tmp: Path) -> None:
    (tmp / "tesla.conf").write_text(example("nginx.conf"))
    (tmp / "nginx.conf").write_text(
        "events {}\nhttp {\n server {\n"
        f"  listen {HTTPS_PORT} ssl;\n  server_name {DOMAIN};\n"
        "  ssl_certificate /t/cert.pem;\n  ssl_certificate_key /t/key.pem;\n"
        "  include /t/tesla.conf;\n"
        '  location / { return 418 "home-assistant"; }\n'
        " }\n}\n"
    )
    sh("docker", "rm", "-f", "tfk-nginx", check=False)
    sh("docker", "run", "-d", "--name", "tfk-nginx", "--network", "host",
       "-v", f"{tmp}:/t:ro", IMAGES["nginx"], "nginx", "-c", "/t/nginx.conf", "-g", "daemon off;")


def run_caddy(tmp: Path) -> None:
    (tmp / "Caddyfile").write_text(
        "{\n\tadmin off\n\tlocal_certs\n\tskip_install_trust\n"
        f"\thttps_port {HTTPS_PORT}\n\thttp_port 18080\n}}\n\n" + example("Caddyfile")
    )
    sh("docker", "rm", "-f", "tfk-caddy", check=False)
    sh("docker", "run", "-d", "--name", "tfk-caddy", "--network", "host",
       "-v", f"{tmp}:/t:ro", IMAGES["caddy"],
       "caddy", "run", "--config", "/t/Caddyfile", "--adapter", "caddyfile")


def run_traefik(tmp: Path) -> None:
    (tmp / "dynamic.yml").write_text(example("traefik.yml"))
    sh("docker", "rm", "-f", "tfk-traefik", check=False)
    sh("docker", "run", "-d", "--name", "tfk-traefik", "--network", "host",
       "-v", f"{tmp}:/t:ro", IMAGES["traefik"],
       f"--entrypoints.websecure.address=:{HTTPS_PORT}",
       "--providers.file.filename=/t/dynamic.yml", "--log.level=INFO")


def check_cloudflared(tmp: Path) -> list[str]:
    """cloudflared cannot open a tunnel here; check which ingress rule matches."""
    (tmp / "config.yml").write_text("tunnel: 00000000-0000-0000-0000-000000000000\n"
                                    "credentials-file: /dev/null\n" + example("cloudflared.yml"))
    base = ["docker", "run", "--rm", "-v", f"{tmp}:/t:ro", IMAGES["cloudflared"],
            "tunnel", "--config", "/t/config.yml", "ingress"]
    errors = []
    validate = sh(*base, "validate", check=False)
    if validate.returncode != 0:
        errors.append(f"ingress validate failed: {validate.stdout}{validate.stderr}")

    def rule_for(path: str) -> str:
        res = sh(*base, "rule", f"https://{DOMAIN}{path}", check=False)
        return res.stdout + res.stderr

    if f"127.0.0.1:{UPSTREAM_PORT}" not in rule_for(WELL_KNOWN_PATH):
        errors.append("official path is not routed to the add-on")
    for _, path in FORBIDDEN:
        if f"127.0.0.1:{UPSTREAM_PORT}" in rule_for(path):
            errors.append(f"{path} is routed to the add-on")
    return errors


def main(selected: list[str]) -> int:
    runners = {"nginx": run_nginx, "caddy": run_caddy, "traefik": run_traefik}
    selected = selected or [*runners, "cloudflared"]
    failures: dict[str, list[str]] = {}

    with tempfile.TemporaryDirectory(prefix="tfk-proxy-") as tmpdir:
        tmp = Path(tmpdir)
        os.chmod(tmp, 0o755)
        data = tmp / "data"
        sh("openssl", "req", "-x509", "-nodes", "-days", "1",
           "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
           "-subj", f"/CN={DOMAIN}", "-addext", f"subjectAltName=DNS:{DOMAIN}",
           "-keyout", str(tmp / "key.pem"), "-out", str(tmp / "cert.pem"))
        os.chmod(tmp / "key.pem", 0o644)  # throw-away test certificate, read by containers

        env = {**os.environ, "DATA_DIR": str(data), "LOG_LEVEL": "warning"}
        sh(sys.executable, "-c", "import keys; keys.generate_keypair()", cwd=APP_DIR, env=env)
        expected_pem = (data / "public.pem").read_text()
        server = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "public_server:app", "--host", "127.0.0.1",
             "--port", str(UPSTREAM_PORT), "--no-access-log"],
            cwd=APP_DIR, env=env,
        )
        try:
            time.sleep(2)
            for name in selected:
                print(f"== {name} ({IMAGES[name]})", flush=True)
                if name == "cloudflared":
                    failures[name] = check_cloudflared(tmp)
                    continue
                runners[name](tmp)
                try:
                    wait_https()
                    failures[name] = check_http_proxy(name, expected_pem)
                except Exception as exc:  # noqa: BLE001 - report and continue
                    failures[name] = [f"{type(exc).__name__}: {exc}"]
                finally:
                    if failures[name]:
                        print(sh("docker", "logs", f"tfk-{name}", check=False).stderr[-2000:])
                    sh("docker", "rm", "-f", f"tfk-{name}", check=False)
        finally:
            server.terminate()
            server.wait(timeout=10)

    for name, errors in failures.items():
        print(f"{'FAIL' if errors else 'OK  '} {name}")
        for err in errors:
            print(f"     - {err}")
    return 1 if any(failures.values()) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
