"""Windows access control for the data root.

The data root holds the database, backups, logs and the session token. When the
studio *creates* a data root, it gives it a protected (non-inherited) DACL that
grants full control only to the current user, SYSTEM and the Administrators
group; new files and folders inside inherit it. An existing folder's ACL is
never changed.

Privacy policy (an allowlist of principals, not a blocklist of "broad" groups).
A folder is private only if **every** allow ACE in its DACL grants access to a
permitted SID:

* the current user's SID, read from this process's access token;
* SYSTEM (``S-1-5-18``);
* BUILTIN Administrators (``S-1-5-32-544``);
* OWNER RIGHTS (``S-1-3-4``) only when the folder's owner SID, read from the same
  security descriptor, is itself one of the above (OWNER RIGHTS grants access to
  whoever owns the object).

SIDs are compared as SIDs; account names are used only to make messages
readable. Every allow form is examined - ordinary, object, callback/conditional
(``XA``/``ZA``), inherited and inherit-only (which grants access to the folder's
contents). The assessment fails closed:

* deny ACEs never cancel an allow (effective access is not computed, so the
  result can only err towards refusing);
* a NULL DACL, an ACE type that is not a known allow/deny type, a malformed
  descriptor, or a failure to read the ACL or resolve the current user's SID
  is never reported as private.

ACLs are read as binary security descriptors from the Win32 API (ctypes, no
shell commands) and parsed into typed ACEs. On other platforms these
functions are no-ops.
"""

from __future__ import annotations

import ctypes
import os
import struct
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

OWNER_SECURITY_INFORMATION = 0x00000001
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

SYSTEM_SID = "S-1-5-18"
ADMINISTRATORS_SID = "S-1-5-32-544"
OWNER_RIGHTS_SID = "S-1-3-4"

#: Friendly names for well-known groups that make a folder accessible to other accounts on the
#: machine. Used for readable messages only; the privacy decision is the permitted-SID allowlist.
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
    #: Principals outside the permitted set that an allow ACE grants access to,
    #: e.g. "Everyone", "Users (conditional)", "CodexSandboxUsers (S-1-5-21-...-1002)".
    unapproved: tuple[str, ...]
    #: Rules that could not be interpreted; each requires review.
    unknown: tuple[str, ...]

    @property
    def private(self) -> bool:
        return not self.unapproved and not self.unknown

    def messages(self) -> list[str]:
        return [*self.unapproved, *(f"{item} - requires review" for item in self.unknown)]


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


def parse_owner(descriptor: bytes) -> str | None:
    """Owner SID of a self-relative security descriptor, or ``None`` if it carries no owner."""
    if len(descriptor) < 20:
        raise _Malformed("security descriptor too short")
    owner_offset = struct.unpack_from("<I", descriptor, 4)[0]
    if owner_offset == 0:
        return None
    return _sid_string(descriptor, owner_offset)[0]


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


def assess_descriptor(descriptor: bytes, permitted: frozenset[str],
                      describe=None) -> AclAssessment:
    """Apply the permitted-principal policy to a self-relative security descriptor.

    ``permitted`` is the set of SIDs allowed to hold access; ``describe`` optionally turns a SID
    into a readable name for messages (it never influences the decision).
    """
    try:
        aces = parse_dacl(descriptor)
        owner = parse_owner(descriptor)
    except _Malformed as exc:
        return AclAssessment((), (f"unreadable access list ({exc})",))
    if aces is None:
        return AclAssessment(("Everyone (no access list: full access for all)",), ())
    unapproved: list[str] = []
    unknown: list[str] = []
    for ace in aces:
        if ace.type in DENY_TYPES:
            continue  # deny ACEs never cancel an allow (fail closed)
        if ace.type not in ALLOW_TYPES or ace.sid is None:
            unknown.append(f"unrecognised access rule type 0x{ace.type:02x}")
            continue
        if ace.mask == 0:
            continue  # an allow ACE that grants nothing
        if ace.sid in permitted:
            continue
        if ace.sid == OWNER_RIGHTS_SID and owner is not None and owner in permitted:
            continue  # OWNER RIGHTS resolves to the owner, which is itself permitted
        label = _label(ace, owner, describe)
        if label not in unapproved:
            unapproved.append(label)
    return AclAssessment(tuple(unapproved), tuple(unknown))


def _label(ace: Ace, owner: str | None, describe) -> str:
    sid = str(ace.sid)
    if sid in BROAD_PRINCIPALS:
        name = BROAD_PRINCIPALS[sid]
    elif sid == OWNER_RIGHTS_SID:
        name = f"OWNER RIGHTS (owner {owner or 'unknown'} is not permitted)"
    else:
        display = None
        if describe is not None:
            try:
                display = describe(sid)
            except Exception:  # a name is only for the message; never affects the decision
                display = None
        name = f"{display} ({sid})" if display else sid
    qualifiers = []
    if ace.type in CALLBACK_TYPES:
        qualifiers.append("conditional")
    if ace.flags & INHERIT_ONLY_ACE:
        qualifiers.append("contents only")
    return f"{name} ({', '.join(qualifiers)})" if qualifiers else name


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


def permitted_sids() -> frozenset[str]:
    """The SIDs allowed to hold access to the data root; raises AclError if the user SID is unknown."""
    return frozenset({current_user_sid(), SYSTEM_SID, ADMINISTRATORS_SID})


def account_name(sid: str) -> str | None:
    """``DOMAIN\\name`` for a SID, for messages only."""
    advapi, kernel = _advapi(), _kernel()
    advapi.ConvertStringSidToSidW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
    advapi.LookupAccountSidW.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p, wintypes.LPWSTR,
                                         ctypes.POINTER(wintypes.DWORD), wintypes.LPWSTR,
                                         ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(ctypes.c_int)]
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    pointer = ctypes.c_void_p()
    if not advapi.ConvertStringSidToSidW(sid, ctypes.byref(pointer)):
        return None
    try:
        name, domain = ctypes.create_unicode_buffer(256), ctypes.create_unicode_buffer(256)
        name_size, domain_size, use = wintypes.DWORD(256), wintypes.DWORD(256), ctypes.c_int()
        if not advapi.LookupAccountSidW(None, pointer, name, ctypes.byref(name_size), domain,
                                        ctypes.byref(domain_size), ctypes.byref(use)):
            return None
        return f"{domain.value}\\{name.value}" if domain.value else name.value
    finally:
        kernel.LocalFree(pointer)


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
    """Owner and DACL of ``path``'s security descriptor, self-relative, as returned by Windows."""
    advapi = _advapi()
    advapi.GetFileSecurityW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                        ctypes.POINTER(wintypes.DWORD)]
    size = wintypes.DWORD()
    requested = OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION
    advapi.GetFileSecurityW(str(path), requested, None, 0, ctypes.byref(size))
    buffer = ctypes.create_string_buffer(max(size.value, 1))
    if not advapi.GetFileSecurityW(str(path), requested, buffer, size, ctypes.byref(size)):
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
    """The permitted-principal assessment of ``path``. Raises AclError if the ACL cannot be read
    or the current user's SID cannot be determined (callers must treat that as not private)."""
    if os.name != "nt" or not path.exists():
        return AclAssessment((), ())
    return assess_descriptor(file_descriptor(path), permitted_sids(), describe=account_name)


def broad_access(path: Path) -> list[str]:
    """Why ``path`` is not private: principals outside the permitted set and rules needing review."""
    return assess_path(path).messages()
