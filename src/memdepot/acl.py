"""Who may open a file on Windows. `chmod` means nothing there; a file has a list of who may do what (ACL), and a new one takes
the list of its folder. So our folders are made with a list that names this user and nobody else, from the first moment,
and everything SQLite or we put into them later has the same one.

The part that decides is text in, answer out (SDDL, how Windows writes such a list), so it is tested on every system."""
from __future__ import annotations

import ctypes
import re
from pathlib import Path

# the system, the administrators, and "whoever owns it": they can take any file, whatever its list says
TRUSTED = {"SY", "BA", "OW", "CO", "S-1-5-18", "S-1-5-32-544", "S-1-3-4", "S-1-3-0"}


def only(sid: str, folder: bool) -> str:
    """Not inherited from above (P); what is made inside takes it over (OICI)."""
    return f"D:P(A;{'OICI' if folder else ''};FA;;;{sid})"


def entries(sddl: str) -> list[list[str]] | None:
    """(kind, flags, rights, object, object, who, and for some a condition). None: there is no list, and nobody is kept out."""
    found = re.search(r"D:([A-Z_]*)", sddl)
    if not found or "NO_ACCESS_CONTROL" in found[1]:
        return None
    out, depth = [], 0
    for c in sddl[found.end():]:
        if c == "(" and not depth:
            out.append("")
        depth += (c == "(") - (c == ")")
        if not depth and c != ")":
            break                          # the next part, S: for what is written down about it
        out[-1] += c
    return [x[1:-1].split(";", 6) for x in out]


def strangers(sddl: str, mine: set[str]) -> list[str]:
    """Whom this lets in besides this user and the system. A list that is not there lets in everybody."""
    owner = re.match(r"O:(S-[\d-]+|[A-Z]{2})", sddl)
    out = [owner[1]] if owner and owner[1] not in mine | TRUSTED else []
    if (listed := entries(sddl)) is None:
        return [*out, "everybody"]
    for entry in listed:
        if len(entry) < 6:                 # one we cannot read
            out.append("somebody")
        elif "A" in entry[0] and entry[2] not in ("", "0x0") and entry[5] not in mine | TRUSTED:
            out.append(entry[5])
    return out


class _Attributes(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("descriptor", ctypes.c_void_p), ("inherit", ctypes.c_int)]


class _Windows:
    def __init__(self):
        text, void, number = ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_uint32
        at = ctypes.POINTER
        self.security, self.kernel = ctypes.WinDLL("advapi32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
        for library, name, result, *arguments in (
                (self.kernel, "GetCurrentProcess", void), (self.kernel, "LocalFree", void, void), (self.kernel, "CloseHandle", ctypes.c_int, void),
                (self.kernel, "CreateFileW", void, text, number, number, at(_Attributes), number, number, void),
                (self.kernel, "CreateDirectoryW", ctypes.c_int, text, at(_Attributes)),
                (self.security, "OpenProcessToken", ctypes.c_int, void, number, at(void)),
                (self.security, "GetTokenInformation", ctypes.c_int, void, ctypes.c_int, void, number, at(number)),
                (self.security, "ConvertSidToStringSidW", ctypes.c_int, void, at(void)),
                (self.security, "ConvertStringSecurityDescriptorToSecurityDescriptorW", ctypes.c_int, text, number, at(void), void),
                (self.security, "ConvertSecurityDescriptorToStringSecurityDescriptorW", ctypes.c_int, void, number, number, at(void), void),
                (self.security, "GetNamedSecurityInfoW", number, text, ctypes.c_int, number, void, void, void, void, at(void))):
            call = getattr(library, name)
            call.restype, call.argtypes = result, arguments
        self.sid = self._sid()
        kept = self._descriptor(only(self.sid, False))
        self.mine = {self.sid, entries(self._text(kept))[0][5]}          # Windows has short names for some users
        self.kernel.LocalFree(kept)

    @staticmethod
    def _worked(result) -> None:
        if not result:
            raise ctypes.WinError(ctypes.get_last_error())

    def _taken(self, pointer: ctypes.c_void_p) -> str:
        value = ctypes.wstring_at(pointer)
        self.kernel.LocalFree(pointer)
        return value

    def _sid(self) -> str:
        token, size, text = ctypes.c_void_p(), ctypes.c_uint32(), ctypes.c_void_p()
        self._worked(self.security.OpenProcessToken(self.kernel.GetCurrentProcess(), 8, ctypes.byref(token)))          # TOKEN_QUERY
        try:
            self.security.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))               # TokenUser: a pointer to the SID comes first
            user = ctypes.create_string_buffer(size.value)
            self._worked(self.security.GetTokenInformation(token, 1, user, size, ctypes.byref(size)))
            self._worked(self.security.ConvertSidToStringSidW(ctypes.cast(user, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.byref(text)))
            return self._taken(text)
        finally:
            self.kernel.CloseHandle(token)

    def _descriptor(self, sddl: str) -> ctypes.c_void_p:
        out = ctypes.c_void_p()
        self._worked(self.security.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, ctypes.byref(out), None))
        return out

    def _text(self, descriptor: ctypes.c_void_p) -> str:
        out = ctypes.c_void_p()
        self._worked(self.security.ConvertSecurityDescriptorToStringSecurityDescriptorW(descriptor, 1, 5, ctypes.byref(out), None))
        return self._taken(out)

    def read(self, path: Path) -> str:
        """The owner and the list."""
        out = ctypes.c_void_p()
        if failed := self.security.GetNamedSecurityInfoW(str(path), 1, 5, None, None, None, None, ctypes.byref(out)):
            raise ctypes.WinError(failed)
        try:
            return self._text(out)
        finally:
            self.kernel.LocalFree(out)

    def make(self, path: Path, folder: bool) -> None:
        """New, or FileExistsError. It never has another list, not for a moment."""
        kept = self._descriptor(only(self.sid, folder))
        try:
            how = _Attributes(ctypes.sizeof(_Attributes), kept.value, 0)
            if folder:
                self._worked(self.kernel.CreateDirectoryW(str(path), ctypes.byref(how)))
                return
            handle = self.kernel.CreateFileW(str(path), 0xC0000000, 7, ctypes.byref(how), 1, 0x80, None)          # read and write, shared, CREATE_NEW
            self._worked(handle not in (None, ctypes.c_void_p(-1).value))
            self.kernel.CloseHandle(handle)
        finally:
            self.kernel.LocalFree(kept)


_windows: _Windows | None = None


def windows() -> _Windows:
    global _windows
    _windows = _windows or _Windows()
    return _windows
