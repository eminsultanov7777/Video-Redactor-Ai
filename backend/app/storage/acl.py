"""Windows access control for the data root.

The data root holds the database, backups, logs and the session token. When the
studio *creates* a data root, it gives it a protected (non-inherited) DACL that
grants full control only to the current user, SYSTEM and the Administrators
group; new files and folders inside inherit it. An existing folder's ACL is
never changed: :func:`broad_access` reports whether Everyone, Users or
Authenticated Users can access it, so Diagnostics can warn.

Implemented with the Win32 security API through ctypes (no shell commands).
On other platforms these functions are no-ops.
"""

from __future__ import annotations

import ctypes
import os
import re
from ctypes import wintypes
from pathlib import Path

DACL_SECURITY_INFORMATION = 0x00000004
PROTECTED_DACL_SECURITY_INFORMATION = 0x80000000
SDDL_REVISION_1 = 1
TOKEN_QUERY = 0x0008
TOKEN_USER_CLASS = 1

#: Well-known principals that make a folder readable by other accounts on the machine.
BROAD_PRINCIPALS = {
    "WD": "Everyone", "S-1-1-0": "Everyone",
    "BU": "Users", "S-1-5-32-545": "Users",
    "AU": "Authenticated Users", "S-1-5-11": "Authenticated Users",
    "IU": "Interactive", "S-1-5-4": "Interactive",
}
_ALLOW_ACE = re.compile(r"\((A|OA);[^;]*;[^;]*;[^;]*;[^;]*;([^;)]+)\)")


class AclError(OSError):
    pass


def _advapi() -> ctypes.WinDLL:
    return ctypes.WinDLL("advapi32", use_last_error=True)


def _kernel() -> ctypes.WinDLL:
    return ctypes.WinDLL("kernel32", use_last_error=True)


def current_user_sid() -> str:
    kernel, advapi = _kernel(), _advapi()
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    advapi.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                           ctypes.POINTER(wintypes.DWORD)]
    advapi.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    token = wintypes.HANDLE()
    if not advapi.OpenProcessToken(kernel.GetCurrentProcess(), TOKEN_QUERY, ctypes.byref(token)):
        raise AclError(ctypes.get_last_error(), "OpenProcessToken failed")
    try:
        size = wintypes.DWORD()
        advapi.GetTokenInformation(token, TOKEN_USER_CLASS, None, 0, ctypes.byref(size))
        buffer = ctypes.create_string_buffer(size.value)
        if not advapi.GetTokenInformation(token, TOKEN_USER_CLASS, buffer, size, ctypes.byref(size)):
            raise AclError(ctypes.get_last_error(), "GetTokenInformation failed")
        sid_pointer = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p))[0]  # TOKEN_USER.User.Sid
        text = wintypes.LPWSTR()
        if not advapi.ConvertSidToStringSidW(sid_pointer, ctypes.byref(text)):
            raise AclError(ctypes.get_last_error(), "ConvertSidToStringSidW failed")
        try:
            return str(text.value)
        finally:
            kernel.LocalFree(text)
    finally:
        kernel.CloseHandle(token)


def private_sddl(user_sid: str) -> str:
    """Protected DACL: full control for the user, SYSTEM and Administrators, inherited by children."""
    return f"D:P(A;OICI;FA;;;{user_sid})(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)"


def make_private(path: Path) -> None:
    """Replace ``path``'s DACL with the private one. Only for folders the studio has just created."""
    if os.name != "nt":
        return
    advapi, kernel = _advapi(), _kernel()
    advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.ULONG)]
    advapi.SetFileSecurityW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p]
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    descriptor = ctypes.c_void_p()
    if not advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        private_sddl(current_user_sid()), SDDL_REVISION_1, ctypes.byref(descriptor), None
    ):
        raise AclError(ctypes.get_last_error(), "could not build the private security descriptor")
    try:
        if not advapi.SetFileSecurityW(str(path), DACL_SECURITY_INFORMATION | PROTECTED_DACL_SECURITY_INFORMATION,
                                       descriptor):
            raise AclError(ctypes.get_last_error(), f"could not restrict access to {path}")
    finally:
        kernel.LocalFree(descriptor)


def dacl_sddl(path: Path) -> str:
    advapi, kernel = _advapi(), _kernel()
    advapi.GetFileSecurityW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                        ctypes.POINTER(wintypes.DWORD)]
    advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(wintypes.ULONG)]
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    size = wintypes.DWORD()
    advapi.GetFileSecurityW(str(path), DACL_SECURITY_INFORMATION, None, 0, ctypes.byref(size))
    buffer = ctypes.create_string_buffer(max(size.value, 1))
    if not advapi.GetFileSecurityW(str(path), DACL_SECURITY_INFORMATION, buffer, size, ctypes.byref(size)):
        raise AclError(ctypes.get_last_error(), f"could not read the access list of {path}")
    text = wintypes.LPWSTR()
    if not advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW(
        buffer, SDDL_REVISION_1, DACL_SECURITY_INFORMATION, ctypes.byref(text), None
    ):
        raise AclError(ctypes.get_last_error(), "could not convert the access list")
    try:
        return str(text.value)
    finally:
        kernel.LocalFree(text)


def broad_access(path: Path) -> list[str]:
    """Names of broad groups (Everyone, Users, ...) allowed any access to ``path``; [] if none."""
    if os.name != "nt" or not path.exists():
        return []
    names = {BROAD_PRINCIPALS[sid] for _kind, sid in _ALLOW_ACE.findall(dacl_sddl(path)) if sid in BROAD_PRINCIPALS}
    return sorted(names)
