#!/usr/bin/env python3
"""Upload af en modelfil fra en pc (ProxyADM FEATURES #180 trin 3b).

Kører som sin egen bruger uden rettigheder og kan kun nås fra admin-nettet (firewall og systemd), port 8445. Adgang kræver en billet, som
ProxyADM har bestilt hos administrationstjenesten; den står i adressen efter «#», så den aldrig sendes i en forespørgselslinje eller logges.
Filerne lægges i incoming/. Tjenesten kan ikke selv tage en model i brug: root-enheden llm-action (action.py) kontrollerer filerne igen og
flytter dem på plads. Nøgle og certifikat får tjenesten af systemd (LoadCredential).

    upload.py --port 8445
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import http.server
import json
import os
import shutil
import ssl
import sys
import threading
import time
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))         # -I tager scriptets mappe ud af stien; den er root-ejet
import action as a                                               # noqa: E402 - reglerne for en model; root kontrollerer igen
import manage as m                                               # noqa: E402

TIMEOUT = 120                   # sekunder uden data, før en forbindelse lukkes
MAX_FILE = 200 * 10**9
FINISH = 12 * 3600            # så længe må en upload, der er begyndt i tide, tage
SPARE = 4 * 10**9               # diskplads, der skal være til overs; som install.sh
CHUNK = 1 << 20
IDLE = 3600                  # så længe får efterladte filer lov at ligge, før de fjernes
SWEEP = 600
CHECK_FREE = 10**9           # så ofte ses der efter ledig plads under modtagelsen

PAGE = """<!doctype html>
<html lang="da"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Upload af model</title><link rel="stylesheet" href="/upload.css"></head>
<body><main>
<h1>Upload en model til LLM-serveren</h1>
<p>Vælg en <code>.gguf</code>-fil. Er modellen delt i flere filer (…-00001-of-00003.gguf), så vælg dem alle på én gang.</p>
<input type="file" id="files" accept=".gguf" multiple>
<button type="button" id="go">Upload</button>
<progress id="bar" max="1" value="0" hidden></progress>
<p id="msg" role="status"></p>
</main><script src="/upload.js"></script></body></html>
"""

STYLE = """body { font-family: system-ui, sans-serif; margin: 0; background: #f4f5f7; color: #1c1e21; }
main { max-width: 40rem; margin: 3rem auto; background: #fff; padding: 1.5rem 2rem; border-radius: .6rem; border: 1px solid #ddd; }
button { padding: .5rem 1.2rem; margin-left: .5rem; }
progress:not([hidden]) { display: block; width: 100%; height: 1.2rem; margin-top: 1rem; }
.error { color: #b00020; }
"""

SCRIPT = """"use strict";
const ticket = location.hash.slice(1);
history.replaceState(null, "", "/");
const $ = (s) => document.querySelector(s);
const say = (text, bad) => { $("#msg").textContent = text; $("#msg").className = bad ? "error" : ""; };
const head = { Authorization: "Bearer " + ticket };

async function call(path, body) {
  const res = await fetch(path, { method: "POST", headers: { ...head, "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const got = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(got.error || "fejl " + res.status);
}

const send = (file, show) => new Promise((done, fail) => {
  const x = new XMLHttpRequest();
  x.open("PUT", "/file/" + encodeURIComponent(file.name));
  x.setRequestHeader("Authorization", head.Authorization);
  x.upload.onprogress = (e) => show(e.loaded);
  x.onload = () => {
    if (x.status === 201) return done();
    let why = "fejl " + x.status;
    try { why = JSON.parse(x.responseText).error || why; } catch (e) { /* svaret er ikke JSON */ }
    fail(new Error(why));
  };
  x.onerror = () => fail(new Error("forbindelsen blev afbrudt"));
  x.send(file);
});

$("#go").addEventListener("click", async () => {
  const files = [...$("#files").files];
  if (!ticket) return say("Siden skal åbnes fra ProxyADM (Administration → LLM-server → Serveren).", true);
  if (!files.length) return say("Vælg mindst én fil.", true);
  $("#go").disabled = $("#files").disabled = true;
  const total = files.reduce((a, f) => a + f.size, 0);
  let before = 0;
  $("#bar").hidden = false;
  try {
    await call("/check", { files: files.map((f) => ({ name: f.name, size: f.size })) });
    for (const [i, f] of files.entries()) {
      await send(f, (loaded) => {
        $("#bar").value = (before + loaded) / total;
        say(`Sender ${f.name} (${i + 1} af ${files.length}): ${Math.floor(100 * (before + loaded) / total)} %. Luk ikke siden.`);
      });
      before += f.size;
    }
    await call("/done", { files: files.map((f) => f.name) });
    say("Filerne er modtaget. LLM-serveren kontrollerer dem nu. Gå tilbage til ProxyADM; modellen står under «Modeller» om lidt.");
  } catch (e) {
    say("Det lykkedes ikke: " + e.message, true);
    $("#go").disabled = $("#files").disabled = false;
  }
});
"""

PAGES = {"/": ("text/html; charset=utf-8", PAGE), "/upload.css": ("text/css; charset=utf-8", STYLE), "/upload.js": ("text/javascript; charset=utf-8", SCRIPT)}
HEADERS = (("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; form-action 'none'; base-uri 'none'; frame-ancestors 'none'"),
           ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "no-referrer"), ("Cache-Control", "no-store"))


def ticket_hash(given: str, root: str, now, started: str = "") -> str:
    """Billettens sha256, hvis den er den gældende og ikke udløbet; ellers ''. Udløbstiden gælder starten: den billet, der har
    begyndt en upload (started), gælder FINISH længere, så en stor fil kan nå frem."""
    try:
        t = json.loads(m.read(Path(root) / m.TICKET_FILE) or "null")
        mine = hashlib.sha256(given.encode("utf-8", "replace")).hexdigest()
        return mine if given and hmac.compare_digest(mine, t["sha256"]) and now() < t["expires"] + (FINISH if mine == started else 0) else ""
    except (ValueError, KeyError, TypeError):
        return ""


class Refused(Exception):
    def __init__(self, code: int, text: str):
        super().__init__(text)
        self.code = code


def check_name(root: str, name, size) -> None:
    """Må en fil med dette navn og denne størrelse uploades? Refused med grunden, hvis ikke."""
    if not isinstance(name, str) or not m.FILE_RE.fullmatch(name):
        raise Refused(400, "filnavnet skal ende på .gguf og kun have bogstaver, tal, punktum, bindestreg og understreg")
    if type(size) is not int or not 4 <= size <= MAX_FILE:
        raise Refused(400, f"{name}: størrelsen kan ikke bruges")
    top = Path(root)
    if (top / m.MODEL_DIR / name).exists():
        raise Refused(409, f"{name} findes allerede på serveren")
    free = shutil.disk_usage(top / m.INCOMING_DIR).free
    if free < size + SPARE:
        raise Refused(507, f"for lidt diskplads: {name} kræver {(size + SPARE) // 10**9} GB, og der er {free // 10**9} GB ledig. Slet en model først")


def check_all(root: str, listed) -> None:
    """Må disse filer uploades sammen? Samme regler som root bruger bagefter, så intet afvises efter en lang upload."""
    if not (isinstance(listed, list) and 0 < len(listed) <= m.MAX_PARTS and all(isinstance(f, dict) for f in listed)):
        raise Refused(400, "vælg mindst én fil")
    for f in listed:
        check_name(root, f.get("name"), f.get("size"))
    files = sorted((f["name"], f["size"]) for f in listed)
    names = [n for n, _s in files]
    if len(set(names)) != len(names) or not a.whole_model(names):
        raise Refused(400, "vælg én model: alle delene af den og intet andet")
    try:
        a.entry_for(Path(root), a.upload_key(names), [(n, size, "0" * 64) for n, size in files], None)
    except a.Problem as exc:
        raise Refused(400, str(exc)) from None
    total, free = sum(size for _n, size in files), shutil.disk_usage(Path(root) / m.INCOMING_DIR).free
    if free < total + SPARE:
        raise Refused(507, f"for lidt diskplads: modellen kræver {(total + SPARE) // 10**9} GB, og der er {free // 10**9} GB ledig. Slet en model først")


def clean(root: str, owner: str) -> None:
    """En ny billet begynder forfra: det, en tidligere upload efterlod, fjernes, så det ikke fylder disken."""
    folder = Path(root) / m.INCOMING_DIR
    mark = folder / ".ticket"
    if m.read(mark) == owner:
        return
    for f in folder.iterdir():
        if f.name.endswith((".gguf", ".gguf.part")):
            f.unlink(missing_ok=True)
    mark.write_text(owner, encoding="utf-8")


def receive(root: str, name: str, length: int, stream) -> None:
    folder = Path(root) / m.INCOMING_DIR
    part = folder / f"{name}.part"
    try:
        with open(part, "wb") as fh:
            first = stream.read(4)
            if first != b"GGUF":
                raise Refused(400, f"{name} er ikke en GGUF-fil")
            fh.write(first)
            left, seen = length - len(first), 0
            while left:
                if seen >= CHECK_FREE:
                    seen = 0
                    if shutil.disk_usage(folder).free < SPARE:
                        raise Refused(507, "disken er ved at være fuld")
                block = stream.read(min(CHUNK, left))
                if not block:
                    raise Refused(400, "forbindelsen blev afbrudt")
                fh.write(block)
                left -= len(block)
                seen += len(block)
        os.replace(part, folder / name)
    finally:
        part.unlink(missing_ok=True)


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "llm-upload"
    sys_version = ""
    timeout = TIMEOUT

    def _send(self, code: int, kind: str, data: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        for name, value in HEADERS:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def _answer(self, code: int, body: dict) -> None:
        if code >= 400:
            self.close_connection = True            # resten af en afvist fil læses ikke
        self._send(code, "application/json", json.dumps(body).encode("utf-8"))

    def _ticket(self) -> str:
        given = self.headers.get("Authorization", "")
        owner = ticket_hash(given[len("Bearer "):] if given.startswith("Bearer ") else "", self.server.root, self.server.now, self.server.started)
        if not owner:
            self._answer(401, {"error": "billetten er udløbet eller forkert; hent en ny i ProxyADM"})
        return owner

    def do_GET(self) -> None:           # noqa: N802
        if self.path not in PAGES:
            self._answer(404, {"error": "ukendt"})
            return
        kind, text = PAGES[self.path]
        self._send(200, kind, text.encode("utf-8"))

    def do_POST(self) -> None:          # noqa: N802
        length = self.headers.get("Content-Length", "")
        if not length.isdigit() or int(length) > 20_000:
            self._answer(413, {"error": "forespørgslen er for stor"})
            return
        raw = self.rfile.read(int(length))          # læses først: ellers får browseren en afbrudt forbindelse i stedet for forklaringen
        owner = self._ticket()
        if not owner:
            return
        try:
            body = json.loads(raw)
            if self.path == "/check" and isinstance(body, dict):
                clean(self.server.root, owner)
                check_all(self.server.root, body.get("files"))
                self.server.started = owner
            elif self.path == "/done" and isinstance(body, dict):
                self.server.done(body.get("files"))
            else:
                raise Refused(404, "ukendt")
        except Refused as exc:
            self._answer(exc.code, {"error": str(exc)})
        except (ValueError, RecursionError):
            self._answer(400, {"error": "forespørgslen kan ikke læses"})
        except OSError:
            self._answer(500, {"error": "LLM-serveren kunne ikke skrive; se journalctl -u llm-upload"})
        else:
            self._answer(200, {"ok": True})

    def do_PUT(self) -> None:           # noqa: N802
        if not self._ticket():
            return
        length = self.headers.get("Content-Length", "")
        name = urllib.parse.unquote(self.path[len("/file/"):]) if self.path.startswith("/file/") else ""
        if not self.server.busy.acquire(timeout=3):        # oprydningen holder den et øjeblik; en anden upload holder den længe
            self._answer(409, {"error": "en anden fil uploades lige nu"})
            return
        try:
            check_name(self.server.root, name, int(length) if length.isdigit() else None)
            receive(self.server.root, name, int(length), self.rfile)
        except Refused as exc:
            self._answer(exc.code, {"error": str(exc)})
        except OSError:
            self._answer(500, {"error": "filen kunne ikke gemmes"})
        else:
            self._answer(201, {"ok": True})
        finally:
            self.server.busy.release()

    def log_message(self, fmt: str, *args) -> None:          # kun afsender og statuskode; aldrig headere
        print(f"{self.client_address[0]} {fmt % args}", flush=True)


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, context: ssl.SSLContext | None, root: str = "/", now=time.time):
        self.context, self.root, self.now, self.busy = context, root, now, threading.Lock()
        self.started = ""                                     # kontrolsummen af den billet, der har begyndt en upload
        self.swept = 0.0
        super().__init__(address, Handler)

    def service_actions(self) -> None:
        if self.now() - self.swept >= SWEEP:
            self.swept = self.now()
            self.sweep()

    def sweep(self) -> None:
        """Fjern det, en afbrudt eller opgivet upload efterlod, så det ikke fylder disken uden at kunne ses i portalen. Intet røres,
        mens der modtages, mens en bestilling venter, eller mens root arbejder med filerne."""
        top = Path(self.root)
        if not self.busy.acquire(blocking=False):
            return
        try:
            if os.path.lexists(top / m.UPLOAD_REQUEST_FILE):
                return
            try:
                job = json.loads(m.read(top / m.ACTION_FILE) or "null")
                if job["state"] == "running" and job["action"] == "upload" and self.now() - job["started"] < 24 * 3600:
                    return
            except (ValueError, KeyError, TypeError):
                pass
            files = [f for f in (top / m.INCOMING_DIR).iterdir() if f.name.endswith((".gguf", ".gguf.part"))]
            if files and self.now() - max(f.stat().st_mtime for f in files) > IDLE:
                for f in files:
                    f.unlink(missing_ok=True)
        except OSError as exc:
            print(f"oprydningen i incoming fejlede: {exc.strerror}", flush=True)
        finally:
            self.busy.release()

    def done(self, files) -> None:
        """Bed root om at kontrollere og tage filerne i kataloget."""
        folder = Path(self.root) / m.INCOMING_DIR
        if not (isinstance(files, list) and 0 < len(files) <= m.MAX_PARTS and all(isinstance(f, str) and m.FILE_RE.fullmatch(f) and (folder / f).is_file() for f in files)):
            raise Refused(400, "filerne er ikke uploadet færdigt")
        path = Path(self.root) / m.UPLOAD_REQUEST_FILE
        staged = path.with_suffix(".new")
        staged.write_text(json.dumps({"files": files}), encoding="utf-8")
        os.replace(staged, path)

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
    a = ap.parse_args()
    cred = Path(os.environ["CREDENTIALS_DIRECTORY"])
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(cred / "cert.pem", cred / "tls.key")
    Server(("0.0.0.0", a.port), ctx).serve_forever()


if __name__ == "__main__":
    main()
