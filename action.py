#!/usr/bin/env python3
"""Udfører en bestilling fra administrationstjenesten: brug en model eller slet en model. Køres som root af llm-action.service.

Bestillingsfilen er skrevet af en bruger uden rettigheder og behandles derfor som fremmede data: den læses uden at følge links, fjernes, før
noget sker, og kontrolleres igen. Kun modellerne i manage.CATALOG, og kun de to handlinger. Skiftet laves af install.sh, så de samme
kontroller gælder som i menuen.
"""
from __future__ import annotations

import contextlib
import json
import os
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

try:
    import fcntl
except ImportError:                                              # kun udviklingsmaskinen; serveren er Debian
    fcntl = None

sys.path.insert(0, str(Path(__file__).resolve().parent))         # -I tager scriptets mappe ud af stien; den er root-ejet
import manage as m                                               # noqa: E402

INSTALL = "opt/llm-server/setup/install.sh"
LOCK = "run/llm-server-install.lock"                            # samme lås som install.sh


def read_request(path: Path) -> dict | None:
    """Bestillingen, hvis den er gyldig. Kaldet fjerner den ikke."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as fh:
            raw = fh.read(m.MAX_BODY + 1) if stat.S_ISREG(os.fstat(fh.fileno()).st_mode) else b""
    except OSError:
        raw = b""
    try:
        d = json.loads(raw) if len(raw) <= m.MAX_BODY else None
    except (ValueError, RecursionError):
        return None
    if not isinstance(d, dict) or d.get("action") not in m.ACTIONS or not isinstance(d.get("model"), str) or d["model"] not in m.CATALOG:
        return None
    return {"action": d["action"], "model": d["model"]}


def clear_request(path: Path) -> None:
    """Fjern bestillingen, også hvis den er en mappe: bliver den liggende, starter path-enheden igen og igen. Links følges ikke."""
    try:
        if stat.S_ISDIR(os.lstat(path).st_mode):
            shutil.rmtree(path)
        else:
            os.unlink(path)
    except FileNotFoundError:
        pass
    except OSError as exc:
        print(f"bestillingen kunne ikke fjernes: {exc.strerror}", flush=True)


def save(root: Path, state: dict) -> None:
    path = root / m.ACTION_FILE
    staged = path.with_suffix(".new")
    staged.write_text(json.dumps(state), encoding="utf-8")
    os.chmod(staged, 0o644)
    os.replace(staged, path)


def shell(args: list[str]) -> tuple[int, str]:
    """Kør og send alt til journalen; outputtet gives også tilbage, så fejlen kan vises i portalen."""
    lines = []
    with subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace") as p:
        for line in p.stdout:
            print(line, end="", flush=True)
            lines.append(line)
            del lines[:-200]
    return p.returncode, "".join(lines)


def why(output: str) -> str:
    """Den sidste FEJL-linje fra install.sh, uden råd, der kun giver mening på kommandolinjen."""
    errors = [ln[5:].strip() for ln in output.splitlines() if ln.startswith("FEJL:")]
    text = errors[-1] if errors else "installationen fejlede; se loggen i LLM-serverens menu"
    if "--make-room" in text:
        text = text.split("Med --make-room")[0].strip() + " Slet en model først."
    return text[:300]


def active_key(root: Path) -> str | None:
    name = m.unit_value(m.read(root / m.UNIT_FILE), "--alias")
    return next((k for k, c in m.CATALOG.items() if c["name"] == name), None)


def use(root: Path, model: str, run, state) -> str | None:
    """Skift model. → fejltekst eller None. Kan den nye ikke tages i brug, sættes den gamle tilbage."""
    before = active_key(root)
    code, output = run(["/bin/bash", str(root / INSTALL), "--model", model])
    if code == 0:
        return None
    error = why(output).rstrip(". ") + "."
    if before and before != model and (active_key(root) != before or state("llm-server.service") != "active"):
        back, _out = run(["/bin/bash", str(root / INSTALL), "--model", before])
        error += " Den tidligere model er sat tilbage." if back == 0 else " Den tidligere model kunne heller ikke startes; se loggen i menuen."
    return error


@contextlib.contextmanager
def install_lock(root: Path):
    """Sandt, hvis ingen installation eller ændring er i gang; låsen holdes, til blokken er slut."""
    with open(root / LOCK, "a", encoding="utf-8") as fh:
        if fcntl is not None:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                yield False
                return
        yield True


def delete(root: Path, model: str, lock=install_lock) -> str | None:
    with lock(root) as free:                 # ellers kunne filerne forsvinde under et skift, menuen eller en opdatering laver
        return remove(root, model) if free else "en anden ændring er i gang på LLM-serveren; prøv igen, når den er færdig"


def remove(root: Path, model: str) -> str | None:
    if active_key(root) == model:
        return "modellen er i brug og kan ikke slettes"
    folder = root / m.MODEL_DIR
    for name, _size in m.CATALOG[model]["parts"]:            # kun navne fra kataloget, aldrig fra bestillingen
        for path in (folder / name, folder / f"{name}.part"):
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                return f"filen kunne ikke slettes ({exc.strerror})"
    return None


def main(root: str = "/", run=shell, state=m.unit_state, now=time.time, lock=install_lock) -> int:
    top = Path(root)
    req = read_request(top / m.REQUEST_FILE)
    try:
        if req is not None:
            job = {"state": "running", **req, "started": now()}
            save(top, job)              # før bestillingen fjernes, så den aldrig ser færdig ud imellem
    finally:
        clear_request(top / m.REQUEST_FILE)
    if req is None:
        print("ingen gyldig bestilling", flush=True)
        return 0
    try:
        if state("llm-hunt.service") in ("active", "activating"):
            error = "natanalysens prøve kører på LLM-serveren; stop den i menuen først"
        elif req["action"] == "use":
            error = use(top, req["model"], run, state)
        else:
            error = delete(top, req["model"], lock)
    except BaseException:
        save(top, {**job, "state": "failed", "finished": now(), "error": "en fejl på LLM-serveren; se loggen: journalctl -u llm-action"})
        raise
    save(top, {**job, "state": "failed" if error else "ok", "finished": now(), **({"error": error} if error else {})})
    return 0


if __name__ == "__main__":
    sys.exit(main())
