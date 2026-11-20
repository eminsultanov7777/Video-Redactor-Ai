"""Windows access control for the data root.

The data root holds the database, backups, logs and the session token. When the
studio *creates* a data root, it gives it a protected (non-inherited) DACL that
grants full control only to the current user, SYSTEM and the Administrators
group; new files and folders inside inherit it. An existing folder's ACL is
never changed: :func:`broad_access` reports whether broad groups can access it,
so Diagnostics can warn.

ACLs are inspected from the binary security descriptor returned by the Win32
API and parsed into typed ACEs (not by pattern-matching SDDL text). The
assessment fails closed:

* every allow ACE for a broad group (Everyone, Users, Authenticated Users, ...)
  is reported, including conditional/callback and object allow ACEs and
  inherit-only ACEs (which grant access to the folder's contents);
* deny ACEs never cancel a reported allow (effective-access evaluation is not
  attempted, so the result can only err towards a warning);
* a missing (NULL) DACL, an ACE type that is not a known allow/deny type, or a
  malformed descriptor is reported as requiring review - never as private.

Implemented with the Win32 security API through ctypes (no shell commands).
On other platforms these functions are no-ops.
"""

from __future__ import annotations

import ctypes
import os
import struct
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

DACL_SECURITY_INFORMATION = 0x00000004
PROTECTED_DACL_SECURITY_INFORMATION = 0x80000000
SDDL_REVISION_1 = 1
TOKEN_QUERY = 0x0008
TOKEN_USER_CLASS = 1

SE_DACL_PRESENT = 0x0004
SE_SELF_RELATIVE = 0x8000
INHERIT_ONLY_ACE = 0x08

ACCESS_ALLOWED = 0x00
ACCESS_DENIED = 0x01
ACCESS_ALLOWED_OBJECT = 0x05
ACCESS_DENIED_OBJECT = 0x06
ACCESS_ALLOWED_CALLBACK = 0x09
ACCESS_DENIED_CALLBACK = 0x0A
ACCESS_ALLOWED_CALLBACK_OBJECT = 0x0B
ACCESS_DENIED_CALLBACK_OBJECT = 0x0C
ALLOW_TYPES = {ACCESS_ALLOWED, ACCESS_ALLOWED_OBJECT, ACCESS_ALLOWED_CALLBACK, ACCESS_ALLOWED_CALLBACK_OBJECT}
DENY_TYPES = {ACCESS_DENIED, ACCESS_DENIED_OBJECT, ACCESS_DENIED_CALLBACK, ACCESS_DENIED_CALLBACK_OBJECT}
OBJECT_TYPES = {ACCESS_ALLOWED_OBJECT, ACCESS_DENIED_OBJECT, ACCESS_ALLOWED_CALLBACK_OBJECT,
                ACCESS_DENIED_CALLBACK_OBJECT}
CALLBACK_TYPES = {ACCESS_ALLOWED_CALLBACK, ACCESS_DENIED_CALLBACK, ACCESS_ALLOWED_CALLBACK_OBJECT,
                  ACCESS_DENIED_CALLBACK_OBJECT}

#: Well-known principals that make a folder accessible to other accounts on the machine.
BROAD_PRINCIPALS = {
    "S-1-1-0": "Everyone",
    "S-1-5-32-545": "Users",
    "S-1-5-11": "Authenticated Users",
    "S-1-5-4": "Interactive",
    "S-1-5-32-546": "Guests",
    "S-1-5-7": "Anonymous Logon",
    "S-1-2-0": "Local",
    "S-1-5-2": "Network",
}


class AclError(OSError):
    pass


@dataclass(frozen=True)
class Ace:
    type: int
    flags: int
    mask: int
    sid: str | None


@dataclass(frozen=True)
class AclAssessment:
    #: Broad groups with an allow ACE, e.g. "Everyone", "Users (conditional)".
    broad: tuple[str, ...]
    #: Rules that could not be interpreted; each requires review.
    unknown: tuple[str, ...]

    @property
    def private(self) -> bool:
        return not self.broad and not self.unknown

    def messages(self) -> list[str]:
        return [*self.broad, *(f"{item} - requires review" for item in self.unknown)]


# --------------------------------------------------------------------------- binary parsing

class _Malformed(ValueError):
    pass


def _sid_string(data: bytes, offset: int) -> tuple[str, int]:
    if offset + 8 > len(data):
        raise _Malformed("SID header out of bounds")
    revision, count = data[offset], data[offset + 1]
    authority = int.from_bytes(data[offset + 2:offset + 8], "big")
    end = offset + 8 + 4 * count
    if revision != 1 or count > 15 or end > len(data):
        raise _Malformed("invalid SID")
    subs = struct.unpack_from(f"<{count}I", data, offset + 8)
    return "S-1-" + "-".join(str(part) for part in (authority, *subs)), end


def parse_dacl(descriptor: bytes) -> list[Ace] | None:
    """Typed ACEs of a self-relative security descriptor's DACL; ``None`` means a NULL DACL."""
    if len(descriptor) < 20:
        raise _Malformed("security descriptor too short")
    _revision, _sbz1, control, _owner, _group, _sacl, dacl_offset = struct.unpack_from("<BBHIIII", descriptor, 0)
    if not control & SE_SELF_RELATIVE:
        raise _Malformed("security descriptor is not self-relative")
    if not control & SE_DACL_PRESENT or dacl_offset == 0:
        return None
    if dacl_offset + 8 > len(descriptor):
        raise _Malformed("DACL out of bounds")
    _acl_revision, _sbz1, acl_size, ace_count, _sbz2 = struct.unpack_from("<BBHHH", descriptor, dacl_offset)
    acl_end = dacl_offset + acl_size
    if acl_end > len(descriptor):
        raise _Malformed("DACL size out of bounds")
    aces: list[Ace] = []
    position = dacl_offset + 8
    for _ in range(ace_count):
        if position + 4 > acl_end:
            raise _Malformed("ACE header out of bounds")
        ace_type, ace_flags, ace_size = struct.unpack_from("<BBH", descriptor, position)
        if ace_size < 8 or position + ace_size > acl_end:
            raise _Malformed("ACE size out of bounds")
        ace_end = position + ace_size
        sid = None
        mask = struct.unpack_from("<I", descriptor, position + 4)[0]
        if ace_type in ALLOW_TYPES | DENY_TYPES:
            cursor = position + 8
            if ace_type in OBJECT_TYPES:
                if cursor + 4 > ace_end:
                    raise _Malformed("object ACE flags out of bounds")
                object_flags = struct.unpack_from("<I", descriptor, cursor)[0]
                cursor += 4 + (16 if object_flags & 1 else 0) + (16 if object_flags & 2 else 0)
            sid, sid_end = _sid_string(descriptor[:ace_end], cursor)
            if sid_end > ace_end:
                raise _Malformed("ACE SID out of bounds")
        aces.append(Ace(ace_type, ace_flags, mask, sid))
        position = ace_end
    return aces


def assess_descriptor(descriptor: bytes) -> AclAssessment:
    try:
        aces = parse_dacl(descriptor)
    except _Malformed as exc:
        return AclAssessment((), (f"unreadable access list ({exc})",))
    if aces is None:
        return AclAssessment(("Everyone (no access list: full access for all)",), ())
    broad: list[str] = []
    unknown: list[str] = []
    for ace in aces:
        if ace.type in DENY_TYPES:
            continue  # deny ACEs never cancel a reported allow (fail closed)
        if ace.type not in ALLOW_TYPES:
            unknown.append(f"unrecognised access rule type 0x{ace.type:02x}")
            continue
        if ace.mask == 0 or ace.sid not in BROAD_PRINCIPALS:
            continue
        name = BROAD_PRINCIPALS[ace.sid]
        qualifiers = []
        if ace.type in CALLBACK_TYPES:
            qualifiers.append("conditional")
        if ace.flags & INHERIT_ONLY_ACE:
            qualifiers.append("contents only")
        label = f"{name} ({', '.join(qualifiers)})" if qualifiers else name
        if label not in broad:
            broad.append(label)
    return AclAssessment(tuple(broad), tuple(unknown))


# --------------------------------------------------------------------------- Win32 access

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


def descriptor_from_sddl(sddl: str) -> bytes:
    """Self-relative binary security descriptor for an SDDL string (built by Windows itself)."""
    advapi, kernel = _advapi(), _kernel()
    advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.ULONG)]
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    pointer = ctypes.c_void_p()
    size = wintypes.ULONG()
    if not advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, SDDL_REVISION_1, ctypes.byref(pointer),
                                                                       ctypes.byref(size)):
        raise AclError(ctypes.get_last_error(), "invalid security descriptor string")
    try:
        return ctypes.string_at(pointer, size.value)
    finally:
        kernel.LocalFree(pointer)


def make_private(path: Path) -> None:
    """Replace ``path``'s DACL with the private one. Only for folders the studio has just created."""
    if os.name != "nt":
        return
    advapi = _advapi()
    advapi.SetFileSecurityW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p]
    descriptor = ctypes.create_string_buffer(descriptor_from_sddl(private_sddl(current_user_sid())))
    if not advapi.SetFileSecurityW(str(path), DACL_SECURITY_INFORMATION | PROTECTED_DACL_SECURITY_INFORMATION,
                                   descriptor):
        raise AclError(ctypes.get_last_error(), f"could not restrict access to {path}")


def file_descriptor(path: Path) -> bytes:
    """The DACL part of ``path``'s security descriptor, self-relative, as returned by Windows."""
    advapi = _advapi()
    advapi.GetFileSecurityW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                        ctypes.POINTER(wintypes.DWORD)]
    size = wintypes.DWORD()
    advapi.GetFileSecurityW(str(path), DACL_SECURITY_INFORMATION, None, 0, ctypes.byref(size))
    buffer = ctypes.create_string_buffer(max(size.value, 1))
    if not advapi.GetFileSecurityW(str(path), DACL_SECURITY_INFORMATION, buffer, size, ctypes.byref(size)):
        raise AclError(ctypes.get_last_error(), f"could not read the access list of {path}")
    return buffer.raw[: size.value]


def dacl_sddl(path: Path) -> str:
    """SDDL text of ``path``'s DACL (for display and tests; not used for the assessment)."""
    advapi, kernel = _advapi(), _kernel()
    advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(wintypes.ULONG)]
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    buffer = ctypes.create_string_buffer(file_descriptor(path))
    text = wintypes.LPWSTR()
    if not advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW(
        buffer, SDDL_REVISION_1, DACL_SECURITY_INFORMATION, ctypes.byref(text), None
    ):
        raise AclError(ctypes.get_last_error(), "could not convert the access list")
    try:
        return str(text.value)
    finally:
        kernel.LocalFree(text)


def assess_path(path: Path) -> AclAssessment:
    if os.name != "nt" or not path.exists():
        return AclAssessment((), ())
    return assess_descriptor(file_descriptor(path))


def broad_access(path: Path) -> list[str]:
    """Why ``path`` is not private: broad groups allowed access and rules needing review; [] if private."""
    return assess_path(path).messages()
