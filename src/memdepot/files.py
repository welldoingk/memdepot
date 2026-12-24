"""Files that only this user may touch, on every system: locks, private files, and a list of lines that survives a stop
in the middle of a line. How that is said on Windows is in acl.py."""
from __future__ import annotations

import contextlib
import json
import os
import secrets
import stat
import sys
import time
from pathlib import Path

from . import acl

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

POSIX = sys.platform != "win32"
FAR = 1 << 40              # Windows locks bytes, not files, and nobody can read a locked one: lock where no line will ever be


# --------------------------------------------------------------------------- locks
def try_lock(fd: int, at: int = 0) -> bool:
    """The system lets go of the lock when the file is closed or the process ends, however it ends."""
    try:
        if POSIX:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:                              # it locks from where one is in the file, and one shall be there afterwards as well
            here = os.lseek(fd, 0, os.SEEK_CUR)
            os.lseek(fd, at, os.SEEK_SET)
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            finally:
                os.lseek(fd, here, os.SEEK_SET)
        return True
    except OSError:
        return False


def patiently(act):
    """Windows refuses to open, replace or delete a file while another program has it open or is just replacing it. That is
    over in a moment. Anywhere else a refusal is a refusal."""
    deadline = time.monotonic() + (0.0 if POSIX else 2.0)
    while True:
        try:
            return act()
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.01)


# --------------------------------------------------------------------------- made for this user alone, from the first moment
def open_private(path: Path, flags: int) -> int:
    """Like os.open(), and a new file is one that only this user may open."""
    if not POSIX and flags & os.O_CREAT:
        try:
            acl.windows().make(path, folder=False)
        except FileExistsError:
            if flags & os.O_EXCL:
                raise
        flags &= ~(os.O_CREAT | os.O_EXCL)
    return os.open(path, flags, 0o600)


def own_size(path: Path) -> int | None:
    """None when this is not a plain file of this user that has no other name: what is written to a link lands where it leads."""
    with contextlib.suppress(FileNotFoundError):
        return _own(os.lstat(path))
    return None


def _own(info: os.stat_result) -> int | None:
    return info.st_size if stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and (not POSIX or info.st_uid == os.getuid()) else None


def open_own(path: Path) -> int:
    """To write on in a file whose name can be guessed, or in a new one. Never through a link."""
    fd = open_private(path, os.O_WRONLY | os.O_CREAT | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0))
    if own_size(path) is None or _own(os.fstat(fd)) is None:
        os.close(fd)
        _refuse(path, "it is not a file of memdepot")
    return fd


def private_folder(folder: Path) -> None:
    """And every folder above it that is not there yet."""
    for path in reversed([folder, *folder.parents]):
        if not path.exists():
            with contextlib.suppress(FileExistsError):
                path.mkdir(mode=0o700) if POSIX else acl.windows().make(path, folder=True)


def replace(new: Path, old: Path) -> bool:
    """In one step: after a power cut it is the one or the other. An error says that nothing was replaced. When it was, and only
    the system does not promise that a power cut in the next moments leaves it so, that is no error: False."""
    if POSIX:
        fd = os.open(new, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    patiently(lambda: os.replace(new, old))
    return keep_name(old)


def keep_name(path: Path) -> bool:
    """The name of a new file is in the folder, and that has to be on the disk as well."""
    if POSIX:
        try:
            folder = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(folder)
            finally:
                os.close(folder)
        except OSError:
            return False
    return True


# --------------------------------------------------------------------------- who else could change it
def _refuse(path: Path, why: str):
    raise PermissionError(1, why, str(path))


def _own_group(gid: int) -> bool:
    """Many systems give every user a group of their own and let it write (umask 002): that is nobody else."""
    import grp
    import pwd
    try:
        me, group = pwd.getpwuid(os.getuid()), grp.getgrgid(gid)
    except KeyError:
        return False
    return gid == me.pw_gid and group.gr_name == me.pw_name and set(group.gr_mem) <= {me.pw_name}


def check_folder(folder: Path) -> None:
    """Whoever can write to the folder can put another file in the place of ours, whatever mode ours has."""
    if not POSIX:                      # who may only read it could read what SQLite puts there: new files take over its list
        if who := acl.strangers(acl.windows().read(folder), acl.windows().mine):
            _refuse(folder, f"other users can open it ({', '.join(sorted(set(who)))}); use a folder that memdepot makes itself")
        return
    info = folder.stat()
    if not stat.S_ISDIR(info.st_mode):
        _refuse(folder, "it is not a folder")
    if info.st_uid != os.getuid():
        _refuse(folder, "it belongs to another user")
    if info.st_mode & 0o002 or (info.st_mode & 0o020 and not _own_group(info.st_gid)):
        _refuse(folder, "other users can write to it (chmod go-w)")
    for above in folder.resolve().parents:
        mode = above.stat().st_mode
        if mode & stat.S_IWOTH and not mode & stat.S_ISVTX:
            _refuse(above, "every user can replace what is in it")


def read_private(path: Path, secret: bool = False) -> bytes | None:
    """None when it is not there. A link, another kind of file, or one that others may write (or read, when `secret`) is refused."""
    try:
        if not POSIX:
            return patiently(path.read_bytes)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError as e:
        if path.is_symlink():
            _refuse(path, "it is a link")
        raise e
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & (0o077 if secret else 0o022):
            _refuse(path, "it is not a private file of this user")
        return f.read()


def is_socket(path: str) -> bool:
    """A socket of this user, not a link to one."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    return stat.S_ISSOCK(info.st_mode) and info.st_uid == os.getuid()


def check_socket(path: str) -> None:
    if POSIX:
        os.lstat(path)                     # FileNotFoundError says that nobody listens
        if not is_socket(path):
            _refuse(Path(path), "it is not a socket of this user")


def write_private(path: Path, text: str, last: bool = False) -> None:
    """All of it or nothing, and never readable by others, not even for a moment. `last`: also after a power cut."""
    new = path.with_name(f"{path.name}.{secrets.token_hex(4)}")
    fd = open_private(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
    with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
        f.write(text)
        if last:
            f.flush()
            os.fsync(fd)
    try:
        patiently(lambda: os.replace(new, path))
    except PermissionError:
        new.unlink(missing_ok=True)
        raise
    if last:
        keep_name(path)


# --------------------------------------------------------------------------- a list of JSON lines
def append_lines(path: Path, rows: list) -> None:
    """All rows are on the disk afterwards, or an OSError says that they may not be. Every line that was whole stays, also the
    last one when only its line feed is missing. What a stop left of a line is cut off: the next one would be glued to it."""
    new = not path.exists()
    fd = open_private(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0))
    try:
        deadline = time.monotonic() + 30
        while not try_lock(fd, FAR):
            if time.monotonic() > deadline:
                raise TimeoutError(f"{path} stays locked")
            time.sleep(0.01)
        size = os.lseek(fd, 0, os.SEEK_END)
        end = _after_last_line(fd)
        os.lseek(fd, end, os.SEEK_SET)
        whole = b""
        while len(whole) < size - end and (more := os.read(fd, size - end - len(whole))):
            whole += more
        try:
            json.loads(whole)
            end = size                     # a line without its end
        except ValueError:
            whole = b""
        os.ftruncate(fd, end)
        os.lseek(fd, end, os.SEEK_SET)
        left = memoryview((b"\n" if whole else b"") + "".join(json.dumps(r) + "\n" for r in rows).encode())
        try:
            while left:                    # a disk that is nearly full writes a part and says so only in the count
                left = left[os.write(fd, left):]
            os.fsync(fd)
        except OSError:
            with contextlib.suppress(OSError):
                os.ftruncate(fd, end)
            raise
    finally:
        os.close(fd)
    if new and not keep_name(path):
        raise OSError(5, "the name of a new file may not be on the disk", str(path))


def _after_last_line(fd: int) -> int:
    end = os.lseek(fd, 0, os.SEEK_END)
    while end:
        start = max(0, end - 4096)
        os.lseek(fd, start, os.SEEK_SET)
        at = os.read(fd, end - start).rfind(b"\n")
        if at >= 0:
            return start + at + 1
        end = start
    return 0


def read_lines(path: Path) -> list:
    """Every line that is whole. One that is not says nothing about the others."""
    out = []
    try:
        lines = patiently(path.read_bytes).split(b"\n")
    except FileNotFoundError:
        return out
    for line in lines:
        with contextlib.suppress(ValueError):
            out.append(json.loads(line))
    return out
