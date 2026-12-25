"""The local models, from huggingface.co, once, after somebody has agreed. Prints nothing and asks nothing:
plan_models() says what would come from where, get_models() gets exactly that.

Nothing in memdepot but this and checker.py opens a connection to another computer. This one sends the name of a file and nothing else: no
account, no token, no numbers about use. Every file is pinned by its sum, and one that differs is thrown away."""
from __future__ import annotations

import hashlib
import http.client
import os
import shutil
import ssl
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import files, models
from .client import Client
from .errors import MemdepotError
from .home import Home
from .text import digest

HOST = "https://huggingface.co"
TRIES, SILENCE = 5, 30                 # times that a broken line is taken up again, and seconds without a byte that count as broken
BLOCK = 1 << 20
# Where systems keep the certificates they trust. The Python that uv brings looks for them in one of these places only.
BUNDLES = ("/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt", "/etc/ssl/ca-bundle.pem", "/etc/ssl/cert.pem")


@dataclass(frozen=True)
class File:
    model: str
    name: str
    url: str
    path: str
    bytes: int
    sum: str


@dataclass(frozen=True)
class Plan:
    files: tuple[File, ...]            # that are missing
    bytes: int                         # that would come, without what an earlier try has left
    there: tuple[str, ...]             # models that are complete already
    folder: str
    host: str
    licenses: tuple[tuple[str, str], ...]
    approval: str = ""


def plan_models(home: Home, rerank: bool = False) -> Plan:
    """`rerank`: also the second model, which puts the first results in order again. It is off unless somebody asks for it."""
    missing, there, wanted = [], [], (models.MEANING, models.RERANK)[:2 if rerank else 1]
    for spec in wanted:
        if models.installed(home.models, spec, again=True):
            there.append(spec.repo)
            continue
        folder = models.folder(home.models, spec)
        for name, (size, sum_) in spec.files.items():
            path = folder / name
            if not (path.exists() and path.stat().st_size == size and _sum(path) == sum_):
                missing.append(File(spec.repo, name, f"{HOST}/{spec.repo}/resolve/{spec.revision}/{name}", str(path), size, sum_))
    left = sum(f.bytes - _part_size(f) for f in missing)
    plan = Plan(tuple(missing), left, tuple(there), str(home.models), HOST.partition("//")[2], tuple((s.repo, s.license) for s in wanted))
    return Plan(**{**plan.__dict__, "approval": digest([plan.licenses, [[f.url, f.path, f.sum] for f in missing]])[:32]})


def get_models(home: Home, plan: Plan, progress: Callable[[int, int], None] = lambda done, all_: None) -> list[str]:
    """`progress` hears how many bytes of all are there. A stop loses nothing: the next call goes on where this one was. Returns the
    models that are complete."""
    rerank = len(plan.licenses) > 1
    if plan_models(home, rerank).approval != plan.approval:
        raise MemdepotError("changed", "this is not what was shown before; look again", "plan_changed")
    need = plan.bytes + (64 << 20)
    if plan.files and shutil.disk_usage(home.folder).free < need:
        raise MemdepotError("download_failed", f"the models need {need >> 20} MB, and there is less room at {home.models}", "no_room", megabytes=need >> 20, folder=str(home.models))
    if any(os.path.lexists(f.path) for f in plan.files):         # Windows does not replace a file that a server has in memory
        _stop(home)
    done, all_ = 0, sum(f.bytes for f in plan.files)
    for f in plan.files:
        _get(f, lambda here, before=done: progress(before + here, all_))
        done += f.bytes
    was = home.settings().get("rerank")
    changed = rerank != (was is True)
    if changed:
        home.keep(rerank=rerank or None)
    if plan.files or changed:              # a server looks for the models when it starts
        try:
            _stop(home)
        except BaseException:
            if changed:                    # it did not work, so it is as it was
                home.keep(rerank=was)
            raise
    return [s.repo for s in (models.MEANING, models.RERANK) if models.installed(home.models, s)]


def _stop(home: Home) -> None:
    """The server ends; the next request starts another one."""
    client = Client(home, "setup")
    try:
        client.ask("stop")
    finally:
        client.close()


def _sum(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _part(f: File) -> Path:
    return Path(f"{f.path}.{f.sum[:8]}.part")


def _part_size(f: File) -> int:
    size = files.own_size(_part(f))
    return size if size is not None and size <= f.bytes else 0


def _get(f: File, progress: Callable[[int], None]) -> None:
    part, tries = _part(f), 0
    files.private_folder(part.parent)
    if files.own_size(part) is None and os.path.lexists(part):
        part.unlink()                      # its name can be guessed: a link that leads elsewhere, another kind of file. Not ours
    while (have := _part_size(f)) < f.bytes:
        try:
            _more(f, part, have, progress)
        except (OSError, http.client.HTTPException) as e:          # URLError and time limits are OSErrors
            if isinstance(e, urllib.error.HTTPError) and e.code < 500 and e.code not in (408, 416, 429):
                raise MemdepotError("download_failed", f"{HOST} does not give out {f.name} of {f.model}: {e.code}", "not_given_out", host=HOST.partition("//")[2], file=f.name, model=f.model, status=e.code) from e
            if isinstance(e, urllib.error.HTTPError) and e.code == 416:
                part.unlink()
            if (files.own_size(part) or 0) > have:                  # it came further than the last time
                tries = 0
            tries += 1
            if tries >= TRIES:
                raise MemdepotError("download_failed", f"the line to {HOST.partition('//')[2]} breaks again and again ({getattr(e, 'reason', None) or type(e).__name__});"
                                    " what has come is kept, and the next try goes on from there", "line_breaks", host=HOST.partition("//")[2]) from e
            time.sleep(min(8, 2 ** tries) / 4)
    if _sum(part) != f.sum:
        part.unlink()
        raise MemdepotError("download_failed", f"{f.name} of {f.model} is not the file it should be; it was thrown away", "wrong_file", file=f.name, model=f.model)
    files.replace(part, Path(f.path))


def _more(f: File, part: Path, have: int, progress: Callable[[int], None]) -> None:
    ask = urllib.request.Request(f.url, headers={"User-Agent": "memdepot", "Accept-Encoding": "identity", **({"Range": f"bytes={have}-"} if have else {})})
    with _open(ask) as answer:
        if have and answer.status != 206:  # the whole file again
            have = 0
        with os.fdopen(files.open_own(part), "wb") as out:
            out.truncate(have)
            out.seek(have)
            while have < f.bytes and (block := answer.read(min(BLOCK, f.bytes - have))):
                out.write(block)
                have += len(block)
                progress(have)
    if have < f.bytes:
        raise http.client.IncompleteRead(b"", f.bytes - have)


class _OnlyHttps(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith("https://") and not newurl.startswith(HOST):
            raise urllib.error.HTTPError(newurl, 400, "sent on to a line that is not private", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def trust() -> ssl.SSLContext:
    found = ssl.create_default_context()
    if bundle := next((p for p in BUNDLES if os.path.isfile(p)), None):
        found.load_verify_locations(bundle)
    return found


def _open(ask: urllib.request.Request):
    return urllib.request.build_opener(_OnlyHttps, urllib.request.HTTPSHandler(context=trust())).open(ask, timeout=SILENCE)
