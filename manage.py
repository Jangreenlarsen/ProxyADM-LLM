#!/usr/bin/env python3
"""Administrationstjenesten: proxyen kan spørge om serverens tilstand, uden at nogen logger ind.

Kører som sin egen bruger uden rettigheder, på sin egen port med sin egen nøgle, og kun proxyen kan nå den (firewall og systemd).
GET /status fortæller, hvordan serveren har det. POST /action bestiller «brug model» eller «slet model» for en model i kataloget herunder,
eller «søg efter opdatering» og «opdatér» af serverens egne scripts (llm-update): tjenesten skriver kun bestillingen, og root-enheden llm-action (action.py) kontrollerer den igen og udfører den.
Nøgle og certifikat får tjenesten af systemd (LoadCredential).

    manage.py --port 8444 --api-port 8443
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import http.server
import json
import os
import re
import secrets
import shutil
import ssl
import subprocess
import time
import urllib.request
from pathlib import Path

VERSION_FILE = "opt/llm-server/setup/VERSION"
UNIT_FILE = "etc/systemd/system/llm-server.service"
MODEL_DIR = "srv/llm-server/models"
TIMEOUT = 10                    # sekunder pr. forbindelse; en klient, der tier, må ikke holde en tråd for evigt
MIN_KEY = 32
REQUEST_FILE = "run/llm-manage/request.json"            # tjenestens RuntimeDirectory; llm-action.path holder øje
ACTION_FILE = "var/lib/llm-server-action/action.json"   # skrevet af root, læst af alle
REGISTRY_FILE = "var/lib/llm-server-action/models.json"   # modeller hentet udefra; skrevet af root, læst af alle
ACTIONS = ("use", "delete", "add")
SERVER_ACTIONS = ("check", "update")                   # llm-update: ingen model, og portalen kan ikke vælge, hvad der installeres
UPDATE_FILE = "var/lib/llm-server-action/update.json"    # seneste søgning efter en ny udgave; skrevet af root, læst af alle
MAX_NOTES = 2000
_VERSION = re.compile(r"(\d{1,6})\.(\d{1,6})\.(\d{1,6})")
TICKET_FILE = "run/llm-manage/ticket.json"             # billetten til en upload (kun dens sha256); upload.py læser den
UPLOAD_REQUEST_FILE = "run/llm-upload/request.json"    # upload-tjenestens bestilling til root
INCOMING_DIR = "srv/llm-server/incoming"
UPLOAD_PORT = 8445
TICKET_TTL = 3600
MAX_BODY = 1024
MAX_PARTS = 50
CTX = 16384                     # kontekst for modeller uden for kataloget
KEY_RE = re.compile(r"c[0-9a-f]{10}")
NAME_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
FILE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,150}\.gguf")
SHA_RE = re.compile(r"[0-9a-f]{64}")
_PART = r"[A-Za-z0-9][A-Za-z0-9._-]{0,150}"
# Kun filer på huggingface.co: <udgiver>/<repo>/resolve|blob/<gren eller commit>/<sti>.gguf
HF_URL = re.compile(rf"https://huggingface\.co/({_PART})/({_PART})/(?:resolve|blob)/({_PART})/((?:{_PART}/){{0,4}}{_PART}\.gguf)(?:\?download=true)?")
# Modellerne, install.sh kan hente. En test holder navne, filer og størrelser lig install.sh
CATALOG = {
    "26b": {"name": "gemma-4-26b-a4b", "ram_gb": 24, "parts": (("gemma-4-26B-A4B-it-Q4_0.gguf", 14618145824),)},
    "e4b": {"name": "gemma-4-e4b", "ram_gb": 8, "parts": (("gemma-4-E4B-it-Q4_0.gguf", 4590807392),)},
    "qwen4": {"name": "qwen4-35b-a3b", "ram_gb": 40, "parts": (("Qwen4-35B-A3B-Q4_K_M-00001-of-00003.gguf", 10948032),
                                                             ("Qwen4-35B-A3B-Q4_K_M-00002-of-00003.gguf", 27989660224),
                                                             ("Qwen4-35B-A3B-Q4_K_M-00003-of-00003.gguf", 4897230240))},
}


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


def size_of(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:                     # filen er væk, eller omdøbt, mens der tælles
        return 0


def valid_entry(e) -> bool:
    """En post i modelregistret. Filen skrives af root, men navnene ender i en tjenestes ExecStart, så de kontrolleres ved hver læsning."""
    try:
        return bool(NAME_RE.fullmatch(e["name"])) and type(e["ram_gb"]) is int and 0 < e["ram_gb"] < 10_000 and 0 < len(e["parts"]) <= MAX_PARTS \
            and all(len(p) == 3 and FILE_RE.fullmatch(p[0]) and type(p[1]) is int and p[1] > 0 and SHA_RE.fullmatch(p[2]) for p in e["parts"])
    except (KeyError, TypeError):
        return False


def registry(root: str | Path = "/") -> dict:
    try:
        data = json.loads(read(Path(root) / REGISTRY_FILE) or "{}")
    except (ValueError, RecursionError):
        return {}
    return {k: e for k, e in data.items() if KEY_RE.fullmatch(k) and valid_entry(e)} if isinstance(data, dict) else {}


def known(root: str | Path = "/") -> dict:
    """Kataloget og de hentede modeller."""
    return {**CATALOG, **registry(root)}


def url_key(url: str) -> str:
    """Nøglen for en hentet model ud fra adressen; '' hvis adressen ikke er en .gguf på huggingface.co."""
    found = HF_URL.fullmatch(url) if isinstance(url, str) else None
    if not found or ".." in url:
        return ""
    return "c" + hashlib.sha256("/".join(found.groups()).encode()).hexdigest()[:10]


def model_spec(key: str, root: str = "/") -> str:
    """En hentet model til install.sh: «navn ram kontekst», derefter «fil størrelse sha256» pr. fil. '' hvis den ikke findes."""
    e = registry(root).get(key)
    return "\n".join([f"{e['name']} {e['ram_gb']} {CTX}", *(f"{f} {size} {sha}" for f, size, sha in e["parts"])]) if e else ""


def catalog(folder: Path, active: str, models_: dict | None = None) -> list[dict]:
    """Hver model i kataloget og registret: hentet, delvist hentet og i brug."""
    out = []
    for key, c in (models_ or CATALOG).items():
        whole = [(folder / f).is_file() for f, *_ in c["parts"]]
        started = any((folder / f"{f}.part").is_file() for f, *_ in c["parts"])
        got = sum(size_of(folder / f) or size_of(folder / f"{f}.part") for f, *_ in c["parts"])
        out.append({"key": key, "name": c["name"], "ram_gb": c["ram_gb"], "bytes": sum(p[1] for p in c["parts"]), "custom": key not in CATALOG,
                    "have": all(whole), "partial": not all(whole) and (started or any(whole) or key not in CATALOG),
                    "active": c["name"] == active, "got": got})
    return out


def unit_state(unit: str) -> str:
    try:
        res = subprocess.run(["systemctl", "is-active", unit], capture_output=True, encoding="utf-8", timeout=TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return (res.stdout or "").strip() or "unknown"


def last_action(root: str = "/", state=unit_state) -> dict | None:
    """Den seneste bestilling og hvordan det gik. En bestilling, root ikke har taget endnu, er også i gang.
    Står den som i gang, uden at enheden kører, blev den afbrudt."""
    pending = read(Path(root) / REQUEST_FILE)
    if pending:
        try:
            d = json.loads(pending)
            return {"state": "running", "action": d["action"], "model": d.get("model", "")}
        except (ValueError, KeyError, TypeError):
            pass
    try:
        d = json.loads(read(Path(root) / ACTION_FILE) or "null")
    except ValueError:
        return None
    if not isinstance(d, dict):
        return None
    if d.get("state") == "running" and state("llm-action.service") not in ("active", "activating"):
        d = {**d, "state": "failed", "error": "ændringen blev afbrudt, fx af en genstart"}
    return d


def version_of(text) -> tuple | None:
    found = _VERSION.fullmatch(text) if isinstance(text, str) else None
    return tuple(int(x) for x in found.groups()) if found else None


def update_info(root: str | Path = "/") -> dict:
    """Det, den seneste søgning fandt. Om der er noget nyt, regnes ud fra den installerede version, så svaret også passer efter en opdatering."""
    try:
        d = json.loads(read(Path(root) / UPDATE_FILE) or "null")
    except (ValueError, RecursionError):
        d = None
    d = d if isinstance(d, dict) else {}
    latest, now = version_of(d.get("latest")), version_of(read(Path(root) / VERSION_FILE).strip())
    available = bool(latest and now and latest > now)
    return {"checked": d["checked"] if type(d.get("checked")) in (int, float) else None, "latest": d["latest"] if latest else "",
            "available": available, "notes": str(d.get("notes") or "")[:MAX_NOTES] if available else "", "error": str(d.get("error") or "")[:300]}


class Refused(Exception):
    """Bestillingen afvises; teksten vises i portalen."""

    def __init__(self, code: int, text: str):
        super().__init__(text)
        self.code = code


def ticket(root: str = "/", now=time.time) -> dict:
    """En ny billet til upload-siden. Kun dens sha256 gemmes; selve billetten får proxyen og ingen andre."""
    token, expires = secrets.token_urlsafe(32), int(now()) + TICKET_TTL
    path = Path(root) / TICKET_FILE
    staged = path.with_suffix(".tmp")
    staged.write_text(json.dumps({"sha256": hashlib.sha256(token.encode()).hexdigest(), "expires": expires}), encoding="utf-8")
    os.chmod(staged, 0o640)                             # upload-tjenesten er med i gruppen
    os.replace(staged, path)
    return {"action": "ticket", "ticket": token, "port": UPLOAD_PORT, "expires": expires}


def order(raw: bytes, root: str = "/", state=unit_state) -> dict:
    """Kontrollér en bestilling og læg den til root-enheden."""
    try:
        d = json.loads(raw)
    except (ValueError, RecursionError):
        raise Refused(400, "bestillingen kan ikke læses") from None
    top = Path(root)
    every = known(root)
    if d == {"action": "ticket"}:
        return ticket(root)
    server = d in [{"action": a} for a in SERVER_ACTIONS]
    if isinstance(d, dict) and set(d) == {"action", "url"} and d["action"] == "add":
        if not url_key(d["url"]):
            raise Refused(400, "adressen skal være en .gguf-fil på huggingface.co (…/resolve/… eller …/blob/…)")
        d = {"action": "add", "model": url_key(d["url"]), "url": d["url"]}
    elif not server and (not isinstance(d, dict) or set(d) != {"action", "model"} or d["action"] not in ("use", "delete")
                         or not isinstance(d["model"], str) or d["model"] not in every):
        raise Refused(400, "ukendt handling eller model")
    path = top / REQUEST_FILE
    if path.exists() or (last_action(root, state) or {}).get("state") == "running":
        raise Refused(409, "en anden ændring er i gang; vent til den er færdig")
    if d["action"] != "check" and state("llm-hunt.service") in ("active", "activating"):
        raise Refused(409, "natanalysens prøve kører på LLM-serveren; stop den i menuen først")
    entry = None if server else next((c for c in catalog(top / MODEL_DIR, unit_value(read(top / UNIT_FILE), "--alias"), every) if c["key"] == d["model"]), None)
    if d["action"] == "add" and entry and entry["have"]:
        raise Refused(409, "modellen ligger allerede på serveren")
    if d["action"] == "delete" and entry["active"]:
        raise Refused(409, "modellen er i brug og kan ikke slettes; skift model først")
    if d["action"] == "delete" and not (entry["have"] or entry["partial"]):
        raise Refused(409, "modellen ligger ikke på serveren")
    if d["action"] == "use" and entry["active"] and state("llm-server.service") == "active":
        raise Refused(409, "modellen er allerede i brug")
    staged = path.with_suffix(".new")
    staged.write_text(json.dumps(d), encoding="utf-8")
    os.replace(staged, path)
    return d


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
        "catalog": catalog(top / MODEL_DIR, unit_value(unit, "--alias"), known(root)),
        "action": last_action(root),
        "update": update_info(root),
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

    def _allowed(self) -> bool:
        given = self.headers.get("Authorization", "")
        if hmac.compare_digest(given.encode("utf-8", "replace"), f"Bearer {self.server.key}".encode()):
            return True
        self._answer(401, {"error": "forkert nøgle"})
        return False

    def do_POST(self) -> None:          # noqa: N802
        if not self._allowed():
            return
        if self.path != "/action":
            self._answer(404, {"error": "ukendt"})
            return
        length = self.headers.get("Content-Length", "")
        if not length.isdigit() or int(length) > MAX_BODY:
            self._answer(413, {"error": "bestillingen er for stor"})
            return
        try:
            done = self.server.submit(self.rfile.read(int(length)))
        except Refused as exc:
            self._answer(exc.code, {"error": str(exc)})
            return
        except OSError:
            self._answer(500, {"error": "bestillingen kunne ikke gemmes"})
            return
        self._answer(202, done)

    def do_GET(self) -> None:           # noqa: N802
        if not self._allowed():
            return
        if self.path != "/status":
            self._answer(404, {"error": "ukendt"})
            return
        self._answer(200, self.server.report())

    def log_message(self, fmt: str, *args) -> None:          # kun afsender og statuskode; aldrig headere
        print(f"{self.client_address[0]} {fmt % args}", flush=True)


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, key: str, context: ssl.SSLContext | None, report, submit=order):
        self.key, self.context, self.report, self.submit = key, context, report, submit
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


def uploaded_files(root: str = "/") -> list[str]:
    """Filerne i modeller uploadet fra en pc: de har ingen kilde og må ikke slettes for at få plads."""
    return [f for e in registry(Path(root)).values() if e.get("source") is None for f, *_ in e["parts"]]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int)
    ap.add_argument("--api-port", type=int)
    ap.add_argument("--model-spec", help="udskriv en hentet models filer (til install.sh)")
    ap.add_argument("--uploaded-files", action="store_true", help="udskriv filerne i uploadede modeller (til install.sh)")
    a = ap.parse_args()
    if a.uploaded_files:
        print(" ".join(uploaded_files()))
        return
    if a.model_spec is not None:
        spec = model_spec(a.model_spec)
        if not spec:
            raise SystemExit(1)
        print(spec)
        return
    if a.port is None or a.api_port is None:
        ap.error("--port og --api-port skal angives")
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
