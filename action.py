#!/usr/bin/env python3
"""Udfører en bestilling fra administrationstjenesten: brug en model eller slet en model. Køres som root af llm-action.service.

Bestillingsfilen er skrevet af en bruger uden rettigheder og behandles derfor som fremmede data: den læses uden at følge links, fjernes, før
noget sker, og kontrolleres igen. Kun modellerne i manage.CATALOG, og kun de to handlinger. Skiftet laves af install.sh, så de samme
kontroller gælder som i menuen.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

try:
    import fcntl
except ImportError:                                              # kun udviklingsmaskinen; serveren er Debian
    fcntl = None

sys.path.insert(0, str(Path(__file__).resolve().parent))         # -I tager scriptets mappe ud af stien; den er root-ejet
import manage as m                                               # noqa: E402

INSTALL = "opt/llm-server/setup/install.sh"
UPDATE = "opt/llm-server/setup/llm-update"
_NEWER = re.compile(r"^Version (\d{1,6}\.\d{1,6}\.\d{1,6}) er klar", re.M)
LOCK = "run/llm-server-install.lock"                            # samme lås som install.sh
HF = "https://huggingface.co"
MAX_ANSWER = 4_000_000                                          # svaret fra Hugging Faces API
SPARE = 4_000_000_000                                           # diskplads, der skal være til overs; som install.sh
SPLIT = re.compile(r"(.+)-(\d{5})-of-(\d{5})\.gguf")
LOCK_TRIES, LOCK_PAUSE = 360, 10                                # en upload venter op til en time på en anden ændring


def read_request(path: Path, every: dict) -> dict | None:
    """Bestillingen, hvis den er gyldig. Kaldet fjerner den ikke."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as fh:
            raw = fh.read(2 * m.MAX_BODY + 1) if stat.S_ISREG(os.fstat(fh.fileno()).st_mode) else b""
    except OSError:
        raw = b""
    try:
        d = json.loads(raw) if len(raw) <= 2 * m.MAX_BODY else None
    except (ValueError, RecursionError):
        return None
    if isinstance(d, dict) and d.get("action") in m.SERVER_ACTIONS:
        return {"action": d["action"]} if set(d) == {"action"} else None
    if not isinstance(d, dict) or d.get("action") not in m.ACTIONS:
        return None
    if d["action"] == "add":                       # nøglen regnes ud fra adressen; bestillingens egen bruges ikke
        key = m.url_key(d.get("url"))
        return {"action": "add", "model": key, "url": d["url"]} if key else None
    if not isinstance(d.get("model"), str) or d["model"] not in every:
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
        print(f"{path.name} kunne ikke fjernes: {exc.strerror}", flush=True)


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


def save_update(root: Path, data: dict) -> None:
    path = root / m.UPDATE_FILE
    staged = path.with_suffix(".new")
    staged.write_text(json.dumps(data), encoding="utf-8")
    os.chmod(staged, 0o644)
    os.replace(staged, path)


def update_error(output: str) -> str:
    errors = [ln[5:].strip() for ln in output.splitlines() if ln.startswith("FEJL:")]
    if not errors:
        return "llm-update fejlede; se loggen: journalctl -u llm-action"
    if len(errors) == 1:
        return errors[0][:300]
    return f"{errors[-1]} (årsag: {errors[0]})"[:300]      # efter en tilbagerulning står årsagen i den første linje


def check(root: Path, run, now) -> str | None:
    """Spørg GitHub (llm-update --check: underskriften kontrolleres, og intet installeres). → fejltekst eller None."""
    code, output = run(["/bin/bash", str(root / UPDATE), "--check"])
    installed = m.read(root / m.VERSION_FILE).strip()
    newer = _NEWER.search(output) if code == 0 else None
    if newer:                                   # linjerne efter overskriften er udgavens noter
        save_update(root, {"checked": now(), "latest": newer.group(1), "notes": output[newer.end():].partition("\n")[2].strip()[:m.MAX_NOTES], "error": ""})
        return None
    if code in (0, 3):
        save_update(root, {"checked": now(), "latest": installed, "notes": "", "error": ""})
        return None
    error = update_error(output)
    save_update(root, {"checked": now(), "latest": "", "notes": "", "error": error})
    return error


def update(root: Path, run, now, lock=None) -> str | None:
    """Installér den nyeste underskrevne udgave, som menuen gør det (den gamle lægges tilbage, hvis den nye ikke kan startes)."""
    with (lock or install_lock)(root) as free:          # låsen slippes igen: install.sh tager den selv
        if not free:
            return "en anden ændring er i gang på LLM-serveren; prøv igen, når den er færdig"
    code, output = run(["/bin/bash", str(root / UPDATE), "--apply"])
    if code:
        return update_error(output)
    save_update(root, {"checked": now(), "latest": m.read(root / m.VERSION_FILE).strip(), "notes": "", "error": ""})
    return None


def active_key(root: Path) -> str | None:
    name = m.unit_value(m.read(root / m.UNIT_FILE), "--alias")
    return next((k for k, c in m.known(root).items() if c["name"] == name), None)


def use(root: Path, model: str, run, state, lock=None) -> str | None:
    """Skift model. → fejltekst eller None. Kan den nye ikke tages i brug, sættes den gamle tilbage."""
    entry = m.registry(root).get(model)
    if entry and not all((root / m.MODEL_DIR / f).is_file() for f, *_ in entry["parts"]):     # en afbrudt hentning gøres færdig
        with (lock or install_lock)(root) as free:
            if not free:
                return "en anden ændring er i gang på LLM-serveren; prøv igen, når den er færdig"
            try:
                download(root, model, entry, run)
            except Problem as exc:
                return str(exc)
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
    for name, *_ in m.known(root)[model]["parts"]:             # kun navne fra kataloget og registret, aldrig fra bestillingen
        for path in (folder / name, folder / f"{name}.part"):
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                return f"filen kunne ikke slettes ({exc.strerror})"
    if model not in m.CATALOG:
        register(root, model, None)
    return None


# ---------- hent en model fra Hugging Face ----------

class Problem(Exception):
    """Tekst til portalen."""


def register(root: Path, key: str, entry: dict | None) -> None:
    """Skriv (eller fjern) en post i modelregistret."""
    data = m.registry(root)
    data.pop(key, None)
    if entry is not None:
        data[key] = entry
    path = root / m.REGISTRY_FILE
    staged = path.with_suffix(".new")
    staged.write_text(json.dumps(data), encoding="utf-8")
    os.chmod(staged, 0o644)
    os.replace(staged, path)


def hf_json(url: str):
    try:
        with urllib.request.urlopen(url, timeout=30) as res:            # noqa: S310 (altid HF + kontrollerede dele)
            return json.loads(res.read(MAX_ANSWER))
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403, 404):
            raise Problem("modellen findes ikke, eller kræver login hos Hugging Face; kun offentlige modeller kan hentes") from None
        raise Problem(f"Hugging Face svarede med fejl {exc.code}") from None
    except (OSError, ValueError, RecursionError):
        raise Problem("Hugging Face kunne ikke spørges; har LLM-serveren internet?") from None


def model_name(file: str, key: str, every: dict) -> str:
    """Navnet, modellen kører under (--alias): ud af filnavnet og entydigt."""
    split = SPLIT.fullmatch(file)
    stem = split.group(1) if split else file[:-len(".gguf")]
    name = re.sub(r"[^a-z0-9._-]+", "-", stem.lower()).strip("-._")[:56] or key
    taken = {e["name"] for k, e in every.items() if k != key}
    return f"{name}-{key[1:5]}" if name in taken else name


def entry_for(root: Path, key: str, files: list, source: dict | None) -> dict:
    """Posten til registret ud af (fil, størrelse, sha256); Problem, hvis den ikke kan bruges på denne server."""
    every = m.known(root)
    for other, e in every.items():
        same = {f for f, *_ in e["parts"]} & {f for f, *_ in files}
        if other != key and same:
            raise Problem(f"filen {sorted(same)[0]} findes allerede som modellen {e['name']}")
    total = sum(size for _f, size, _s in files)
    need = math.ceil(total * 1.1 / 1e9) + 3               # modellen låses i hukommelsen; plus kontekst og system
    have = (m.meminfo(m.read(root / "proc/meminfo"))["total"] or 0) // 1_000_000_000
    if need > have:
        raise Problem(f"modellen kræver ca. {need} GB RAM; serveren har {have} GB")
    entry = {"name": model_name(files[0][0], key, every), "ram_gb": need, "parts": [list(f) for f in files], "source": source}
    if not m.valid_entry(entry):
        raise Problem("filerne har navne eller størrelser, der ikke kan bruges")
    return entry


def lookup(root: Path, url: str, key: str, get=hf_json) -> dict:
    """Slå filen (og de øvrige dele af en delt model) op hos Hugging Face: commit, størrelse og SHA-256."""
    org, repo, rev, path = m.HF_URL.fullmatch(url).groups()
    info = get(f"{HF}/api/models/{org}/{repo}/revision/{rev}")
    commit = info.get("sha") if isinstance(info, dict) else None
    if not (isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40}", commit)):
        raise Problem("Hugging Faces svar kan ikke læses")
    folder, _, name = path.rpartition("/")
    tree = get(f"{HF}/api/models/{org}/{repo}/tree/{commit}" + (f"/{folder}" if folder else ""))
    found = {t["path"]: t for t in (tree if isinstance(tree, list) else []) if isinstance(t, dict) and isinstance(t.get("path"), str)}
    split = SPLIT.fullmatch(name)
    count = int(split.group(3)) if split else 1
    if not 0 < count <= m.MAX_PARTS:
        raise Problem("modellen har for mange dele")
    names = [f"{split.group(1)}-{i:05d}-of-{split.group(3)}.gguf" for i in range(1, count + 1)] if split else [name]
    files = []
    for n in names:
        lfs = found.get(f"{folder}/{n}" if folder else n, {}).get("lfs")
        if not (isinstance(lfs, dict) and isinstance(lfs.get("oid"), str) and m.SHA_RE.fullmatch(lfs["oid"]) and type(lfs.get("size")) is int):
            raise Problem(f"{n} findes ikke i modellens filer, eller har ingen kontrolsum")
        files.append((n, lfs["size"], lfs["oid"]))
    return entry_for(root, key, files, {"repo": f"{org}/{repo}", "commit": commit, "folder": folder})


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def missing_bytes(folder: Path, parts: list) -> int:
    return sum(max(size - m.size_of(folder / f"{f}.part"), 0) for f, size, _s in parts if not (folder / f).is_file())


def download(root: Path, key: str, entry: dict, run) -> None:
    """Hent de filer, der mangler, med fortsættelse og kontrolsum. En afbrudt hentning ligger som .part til næste gang."""
    folder, src = root / m.MODEL_DIR, entry.get("source")
    if src is None:
        raise Problem("modellens filer mangler; upload dem igen")
    free, need = shutil.disk_usage(folder).free, missing_bytes(folder, entry["parts"]) + SPARE
    if free < need:
        raise Problem(f"for lidt diskplads: der skal bruges {need // 10**9} GB, og der er {free // 10**9} GB ledig. Slet en model først")
    register(root, key, entry)                  # før hentningen, så portalen viser fremgangen
    for name, size, digest in entry["parts"]:
        if (folder / name).is_file():
            continue
        part = folder / f"{name}.part"
        if not part.is_file() or part.stat().st_size < size:
            sub = f"{src['folder']}/{name}" if src["folder"] else name
            code, _out = run(["curl", "-fL", "--proto", "=https", "--proto-redir", "=https", "--connect-timeout", "30", "--speed-limit", "1000",
                              "--speed-time", "300", "--retry", "5", "--retry-delay", "5", "-C", "-", "-sS", "-o", str(part),
                              f"{HF}/{src['repo']}/resolve/{src['commit']}/{sub}"])
            if code:
                raise Problem(f"{name} kunne ikke hentes; bestil den igen, så fortsætter hentningen, hvor den slap")
        if sha256(part) != digest:
            part.unlink()
            raise Problem(f"kontrolsummen for {name} passer ikke; filen er slettet")
        os.chmod(part, 0o644)
        os.replace(part, folder / name)


# ---------- en model uploadet fra en pc ----------

def read_upload(path: Path) -> list[str] | None:
    """Filnavnene i upload-tjenestens bestilling, hvis den er gyldig. Kaldet fjerner den ikke."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as fh:
            raw = fh.read(20_000) if stat.S_ISREG(os.fstat(fh.fileno()).st_mode) else b""
        files = json.loads(raw)["files"]
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None
    good = isinstance(files, list) and 0 < len(files) <= m.MAX_PARTS and all(isinstance(f, str) and m.FILE_RE.fullmatch(f) for f in files)
    return sorted(files) if good and len(set(files)) == len(files) else None


def upload_key(files: list[str]) -> str:
    return "c" + hashlib.sha256(("upload/" + "/".join(files)).encode()).hexdigest()[:10]


def whole_model(files: list[str]) -> bool:
    """Én fil, eller alle delene af én delt model."""
    split = SPLIT.fullmatch(files[0])
    if not split:
        return len(files) == 1
    return files == [f"{split.group(1)}-{i:05d}-of-{split.group(3)}.gguf" for i in range(1, int(split.group(3)) + 1)]


def inspect(path: Path) -> tuple[os.stat_result, str]:
    """Kontrollér en uploadet fil og gør den til roots. → (stat, sha256). Mappen tilhører upload-brugeren, så alt sker på den åbnede
    fil; der læses højst den størrelse, filen havde, og er den ændret imens, afvises den."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    except OSError:
        raise Problem(f"{path.name} kunne ikke åbnes; upload filen igen") from None
    with os.fdopen(fd, "rb") as fh:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or os.path.islink(path):
            raise Problem(f"{path.name} er ikke en almindelig fil")
        if fh.read(4) != b"GGUF":
            raise Problem(f"{path.name} er ikke en GGUF-fil")
        digest, left = hashlib.sha256(b"GGUF"), info.st_size - 4
        while left > 0:
            data = fh.read(min(1 << 20, left))
            if not data:
                break
            digest.update(data)
            left -= len(data)
        after = os.fstat(fd)
        if left or (after.st_size, after.st_mtime_ns) != (info.st_size, info.st_mtime_ns):
            raise Problem(f"{path.name} blev ændret undervejs; upload den igen")
        if hasattr(os, "fchown"):
            if os.geteuid() == 0:
                os.fchown(fd, 0, 0)
            os.fchmod(fd, 0o644)
    return info, digest.hexdigest()


def move(path: Path, target: Path, info: os.stat_result) -> None:
    """Flyt den kontrollerede fil på plads; er det ikke længere den samme fil, afvises den."""
    os.replace(path, target)
    moved = os.lstat(target)
    if (moved.st_dev, moved.st_ino) != (info.st_dev, info.st_ino):
        clear_request(target)
        raise Problem(f"{path.name} blev skiftet ud undervejs")


def take_in(root: Path, files: list[str]) -> str | None:
    """Kontrollér alle filer, skriv posten i registret, og flyt dem så. Posten skrives før flytningen: afbrydes den af et strømsvigt,
    står modellen som delvis i portalen og kan slettes eller uploades igen."""
    incoming, folder, key = root / m.INCOMING_DIR, root / m.MODEL_DIR, upload_key(files)
    moved, registered = [], False
    try:
        if not whole_model(files):
            raise Problem("vælg én model: alle delene af den og intet andet")
        sizes = []
        for name in files:
            if os.path.lexists(folder / name):
                raise Problem(f"{name} findes allerede på serveren")
            sizes.append(m.size_of(incoming / name))
        entry_for(root, key, [(n, size or 1, "0" * 64) for n, size in zip(files, sizes)], None)     # RAM og navne, før noget læses
        checked = [(name, *inspect(incoming / name)) for name in files]
        register(root, key, entry_for(root, key, [(name, info.st_size, digest) for name, info, digest in checked], None))
        registered = True
        for name, info, _digest in checked:
            move(incoming / name, folder / name, info)
            moved.append(folder / name)
    except BaseException as exc:
        for path in (*moved, *(incoming / n for n in files)):
            clear_request(path)
        if registered:
            register(root, key, None)
        if isinstance(exc, Problem):
            return str(exc)
        raise
    return None


def register_upload(root: Path, files: list[str], lock=install_lock, sleep=time.sleep) -> str | None:
    """Vent på, at en anden ændring bliver færdig: en stor upload skal ikke sendes igen, fordi menuen eller et skift var i gang."""
    for _ in range(LOCK_TRIES):
        with lock(root) as free:
            if free:
                return take_in(root, files)
        sleep(LOCK_PAUSE)
    for name in files:
        clear_request(root / m.INCOMING_DIR / name)
    return "en anden ændring har været i gang på LLM-serveren i en time; upload igen, når den er færdig"


def prune(root: Path) -> None:
    """Fjern uploadede modeller uden en eneste fil (afbrudt mellem registrering og flytning): de kan ikke hentes igen."""
    for key, entry in m.registry(root).items():
        names = [f for f, *_ in entry["parts"]]
        if entry.get("source") is None and not any((root / m.MODEL_DIR / n).exists() for n in names):
            register(root, key, None)


def add(root: Path, url: str, model: str, run, get=hf_json, lock=install_lock) -> str | None:
    with lock(root) as free:
        if not free:
            return "en anden ændring er i gang på LLM-serveren; prøv igen, når den er færdig"
        try:
            download(root, model, m.registry(root).get(model) or lookup(root, url, model, get), run)
        except Problem as exc:
            return str(exc)
    return None


def uploaded(top: Path, now, lock, sleep) -> int:
    """Upload-tjenestens bestilling: kontrollér filerne og tag dem i kataloget."""
    files = read_upload(top / m.UPLOAD_REQUEST_FILE)
    try:
        if files is not None:
            job = {"state": "running", "action": "upload", "model": upload_key(files), "started": now()}
            save(top, job)
    finally:
        clear_request(top / m.UPLOAD_REQUEST_FILE)
        clear_request(top / m.TICKET_FILE)          # billetten gælder én upload
    if files is None:
        print("ingen gyldig upload", flush=True)
        return 0
    try:
        error = register_upload(top, files, lock, sleep)
    except BaseException:
        save(top, {**job, "state": "failed", "finished": now(), "error": "en fejl på LLM-serveren; se loggen: journalctl -u llm-action"})
        raise
    save(top, {**job, "state": "failed" if error else "ok", "finished": now(), **({"error": error} if error else {})})
    return 0


def main(root: str = "/", run=shell, state=m.unit_state, now=time.time, lock=install_lock, get=hf_json, sleep=time.sleep) -> int:
    top = Path(root)
    prune(top)
    if not os.path.lexists(top / m.REQUEST_FILE) and os.path.lexists(top / m.UPLOAD_REQUEST_FILE):
        return uploaded(top, now, lock, sleep)
    req = read_request(top / m.REQUEST_FILE, m.known(root))
    try:
        if req is not None:
            job = {"state": "running", "action": req["action"], "model": req.get("model", ""), "started": now()}
            save(top, job)              # før bestillingen fjernes, så den aldrig ser færdig ud imellem
    finally:
        clear_request(top / m.REQUEST_FILE)
    if req is None:
        print("ingen gyldig bestilling", flush=True)
        return 0
    try:
        if req["action"] == "check":
            error = check(top, run, now)
        elif state("llm-hunt.service") in ("active", "activating"):
            error = "natanalysens prøve kører på LLM-serveren; stop den i menuen først"
        elif req["action"] == "update":
            error = update(top, run, now, lock)
        elif req["action"] == "use":
            error = use(top, req["model"], run, state, lock)
        elif req["action"] == "add":
            error = add(top, req["url"], req["model"], run, get, lock)
        else:
            error = delete(top, req["model"], lock)
    except BaseException:
        save(top, {**job, "state": "failed", "finished": now(), "error": "en fejl på LLM-serveren; se loggen: journalctl -u llm-action"})
        raise
    save(top, {**job, "state": "failed" if error else "ok", "finished": now(), **({"error": error} if error else {})})
    return 0


if __name__ == "__main__":
    sys.exit(main())
