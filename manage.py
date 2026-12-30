#!/usr/bin/env python3
"""Administrationstjenesten: proxyen kan spørge om serverens tilstand, uden at nogen logger ind.

Kører som sin egen bruger uden rettigheder, på sin egen port med sin egen nøgle, og kun proxyen kan nå den (firewall og systemd).
Den kan i denne udgave kun læse: der er ét kald, GET /status. Nøgle og certifikat får den af systemd (LoadCredential).

    manage.py --port 8444 --api-port 8443
"""
from __future__ import annotations

import argparse
import hmac
import http.server
import json
import os
import shutil
import ssl
import subprocess
import urllib.request
from pathlib import Path

VERSION_FILE = "opt/llm-server/setup/VERSION"
UNIT_FILE = "etc/systemd/system/llm-server.service"
MODEL_DIR = "srv/llm-server/models"
TIMEOUT = 10                    # sekunder pr. forbindelse; en klient, der tier, må ikke holde en tråd for evigt
MIN_KEY = 32


def read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def unit_value(unit: str, option: str) -> str:
    """Værdien efter `--option` i tjenestens ExecStart ('' findes den ikke)."""
    words = unit.replace("\\\n", " ").split()
    return words[words.index(option) + 1] if option in words[:-1] else ""


def meminfo(text: str) -> dict:
    found = {}
    for line in text.splitlines():
        name, _, rest = line.partition(":")
        if name in ("MemTotal", "MemAvailable") and rest.split():
            found[name] = int(rest.split()[0]) * 1024
    return {"total": found.get("MemTotal"), "available": found.get("MemAvailable")}


def models(folder: Path) -> list[dict]:
    """Modelfilerne på disken. En afbrudt hentning (.part) er med, så den kan ses."""
    out = []
    try:
        entries = sorted(folder.iterdir())
    except OSError:
        return out
    for f in entries:
        if f.name.endswith((".gguf", ".gguf.part")):
            try:
                out.append({"file": f.name, "bytes": f.stat().st_size})
            except OSError:
                continue
    return out


def service_state() -> str:
    try:
        res = subprocess.run(["systemctl", "is-active", "llm-server.service"], capture_output=True, encoding="utf-8", timeout=TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return (res.stdout or "").strip() or "unknown"


def api_state(port: int, cafile: str) -> str:
    """'ok', 'loading' (llama-server svarer 503, mens modellen indlæses) eller 'down'."""
    ctx = ssl.create_default_context(cafile=cafile)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=ctx))
    try:
        with opener.open(f"https://127.0.0.1:{port}/health", timeout=5) as resp:        # noqa: S310 (fast adresse)
            return "ok" if resp.status == 200 else "down"
    except urllib.error.HTTPError as exc:
        return "loading" if exc.code == 503 else "down"
    except (OSError, ValueError):
        return "down"


def status(api_port: int, cafile: str, root: str = "/", service=service_state, api=api_state) -> dict:
    top = Path(root)
    unit = read(top / UNIT_FILE)
    uptime = read(top / "proc/uptime").split()
    load = read(top / "proc/loadavg").split()
    try:
        disk = shutil.disk_usage(top / MODEL_DIR)
        space = {"total": disk.total, "free": disk.free}
    except OSError:
        space = {"total": None, "free": None}
    return {
        "version": read(top / VERSION_FILE).strip(),
        "service": service(),
        "api": api(api_port, cafile),
        "model": unit_value(unit, "--alias"),
        "model_file": Path(unit_value(unit, "--model")).name,
        "context": int(unit_value(unit, "--ctx-size") or 0),
        "models": models(top / MODEL_DIR),
        "disk": space,
        "ram": meminfo(read(top / "proc/meminfo")),
        "cores": os.cpu_count(),
        "load": float(load[0]) if load else None,
        "uptime": int(float(uptime[0])) if uptime else None,
    }


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "llm-manage"
    sys_version = ""
    timeout = TIMEOUT

    def _answer(self, code: int, body: dict) -> None:
        data = json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:           # noqa: N802
        given = self.headers.get("Authorization", "")
        if not hmac.compare_digest(given.encode("utf-8", "replace"), f"Bearer {self.server.key}".encode()):
            self._answer(401, {"error": "forkert nøgle"})
            return
        if self.path != "/status":
            self._answer(404, {"error": "ukendt"})
            return
        self._answer(200, self.server.report())

    def log_message(self, fmt: str, *args) -> None:          # kun afsender og statuskode; aldrig headere
        print(f"{self.client_address[0]} {fmt % args}", flush=True)


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, key: str, context: ssl.SSLContext | None, report):
        self.key, self.context, self.report = key, context, report
        super().__init__(address, Handler)

    def finish_request(self, request, client_address) -> None:
        """TLS-håndtrykket sker her, i forbindelsens egen tråd, så en langsom klient ikke spærrer for de næste."""
        request.settimeout(TIMEOUT)
        if self.context is not None:
            try:
                request = self.context.wrap_socket(request, server_side=True)
            except (OSError, ssl.SSLError):
                return
        super().finish_request(request, client_address)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--api-port", type=int, required=True)
    a = ap.parse_args()
    cred = Path(os.environ["CREDENTIALS_DIRECTORY"])
    key = (cred / "key").read_text(encoding="utf-8").strip()
    if len(key) < MIN_KEY:
        raise SystemExit("administrationsnøglen mangler eller er for kort")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(cred / "cert.pem", cred / "tls.key")
    cafile = str(cred / "cert.pem")
    Server(("0.0.0.0", a.port), key, ctx, lambda: status(a.api_port, cafile)).serve_forever()


if __name__ == "__main__":
    main()
