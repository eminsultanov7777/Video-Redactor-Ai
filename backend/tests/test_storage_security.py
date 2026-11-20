"""DATA_ROOT link validation and fail-closed ACL assessment (Codex M1 audit, P1)."""

from __future__ import annotations

import os
import struct
import subprocess
from pathlib import Path

import pytest

from app.storage import acl
from app.storage.acl import assess_descriptor, current_user_sid, dacl_sddl, descriptor_from_sddl, private_sddl
from app.storage.paths import DataLayout, UnsafeDataRootError

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows junctions, symbolic links and ACLs")


def junction(link: Path, target: Path) -> Path:
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
    return link


def symlink_or_skip(link: Path, target: Path) -> Path:
    try:
        os.symlink(target, link, target_is_directory=True)
    except OSError as exc:  # needs Developer Mode or the symlink privilege
        pytest.skip(f"cannot create a directory symbolic link here: {exc}")
    return link


# --------------------------------------------------------------------------- DATA_ROOT links

def test_a_junction_data_root_is_rejected_and_its_target_left_untouched(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    before = dacl_sddl(target)
    with pytest.raises(UnsafeDataRootError, match="junction"):
        DataLayout(junction(tmp_path / "data-link", target))
    assert dacl_sddl(target) == before and list(target.iterdir()) == []


def test_a_data_root_beneath_a_junction_is_rejected(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    link = junction(tmp_path / "via-link", target)
    with pytest.raises(UnsafeDataRootError, match="junction"):
        DataLayout(link / "studio")
    assert not (target / "studio").exists()


def test_a_symbolic_link_data_root_is_rejected(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    with pytest.raises(UnsafeDataRootError, match="symbolic link"):
        DataLayout(symlink_or_skip(tmp_path / "data-symlink", target))


def test_symbolic_link_components_are_rejected_without_the_symlink_privilege(tmp_path, monkeypatch):
    """Creating a real directory symlink needs Developer Mode; this checks the rejection logic
    with the link detection stubbed for one path component."""
    from app.storage import paths

    link = tmp_path / "pretend-link"
    real = paths.reparse_kind
    monkeypatch.setattr(paths, "reparse_kind", lambda path: "symbolic link" if path == link else real(path))
    with pytest.raises(UnsafeDataRootError, match="symbolic link"):
        DataLayout(link)
    with pytest.raises(UnsafeDataRootError, match="symbolic link"):
        DataLayout(link / "studio")


def test_a_junction_swapped_in_after_validation_is_caught_before_use(tmp_path):
    root = tmp_path / "studio"
    layout = DataLayout(root)  # valid when configured: does not exist yet
    target = tmp_path / "elsewhere"
    target.mkdir()
    before = dacl_sddl(target)
    junction(root, target)
    with pytest.raises(UnsafeDataRootError):
        layout.ensure()
    assert dacl_sddl(target) == before, "the swapped-in target must not be re-permissioned or used"
    assert list(target.iterdir()) == []


def test_a_data_folder_replaced_by_a_junction_is_rejected(tmp_path):
    layout = DataLayout(tmp_path / "studio")
    layout.ensure()
    outside = tmp_path / "outside"
    outside.mkdir()
    (layout.root / "backups").rmdir()
    junction(layout.root / "backups", outside)
    with pytest.raises(UnsafeDataRootError, match="backups"):
        layout.ensure()


def test_a_new_root_is_always_initialised_private(tmp_path):
    layout = DataLayout(tmp_path / "fresh" / "studio")
    layout.ensure()
    assert dacl_sddl(layout.root).startswith("D:P")
    assert layout.access_warnings() == {}


# --------------------------------------------------------------------------- typed ACL assessment

def sddl(text: str) -> list[str]:
    return assess_descriptor(descriptor_from_sddl(text)).messages()


def test_ordinary_broad_allow_aces_are_reported():
    assert sddl("D:(A;OICI;GR;;;WD)") == ["Everyone"]
    assert sddl("D:(A;OICI;FA;;;BU)(A;;FA;;;AU)") == ["Users", "Authenticated Users"]


def test_conditional_allow_ace_xa_is_reported():
    assert sddl("D:(XA;OICI;GR;;;WD;(Member_of {SID(BU)}))") == ["Everyone (conditional)"]


def test_inherited_and_inherit_only_aces_are_reported():
    assert sddl("D:(A;OICIID;FA;;;BU)") == ["Users"]
    assert sddl("D:(A;OICIIO;FA;;;WD)") == ["Everyone (contents only)"]


def test_deny_aces_never_cancel_a_broad_allow():
    assert sddl("D:(D;;FA;;;WD)(A;;FA;;;WD)") == ["Everyone"]  # conservative: still a warning
    assert sddl("D:(A;;FA;;;WD)(D;;FA;;;WD)") == ["Everyone"]
    assert sddl("D:(D;;FA;;;WD)") == []


def test_private_and_narrow_access_lists_are_private():
    assert sddl(private_sddl(current_user_sid())) == []
    assert sddl("D:(A;;FA;;;SY)(A;;FA;;;BA)") == []
    assert sddl("D:(A;;0x0;;;WD)") == []  # an allow ACE granting nothing


def test_a_null_dacl_is_reported_as_open_to_everyone():
    assert sddl("D:NO_ACCESS_CONTROL") == ["Everyone (no access list: full access for all)"]


# Raw self-relative descriptors, for ACE forms SDDL cannot express or that must be malformed.

def sid_bytes(sid: str) -> bytes:
    parts = [int(x) for x in sid.split("-")[2:]]
    authority, subs = parts[0], parts[1:]
    return bytes([1, len(subs)]) + authority.to_bytes(6, "big") + struct.pack(f"<{len(subs)}I", *subs)


def ace(ace_type: int, body: bytes, flags: int = 0) -> bytes:
    return struct.pack("<BBH", ace_type, flags, 4 + len(body)) + body


def descriptor(*aces: bytes) -> bytes:
    acl_body = b"".join(aces)
    acl_bytes = struct.pack("<BBHHH", 2, 0, 8 + len(acl_body), len(aces), 0) + acl_body
    header = struct.pack("<BBHIIII", 1, 0, acl.SE_SELF_RELATIVE | acl.SE_DACL_PRESENT, 0, 0, 0, 20)
    return header + acl_bytes


def test_callback_object_allow_ace_za_is_reported():
    guid = bytes(range(16))
    body = struct.pack("<II", 0x120089, 1) + guid + sid_bytes("S-1-1-0") + b"artx"  # condition data
    assert assess_descriptor(descriptor(ace(acl.ACCESS_ALLOWED_CALLBACK_OBJECT, body))).messages() == [
        "Everyone (conditional)"]


def test_object_allow_ace_with_both_guids_is_reported():
    body = struct.pack("<II", 0x1F01FF, 3) + bytes(16) + bytes(16) + sid_bytes("S-1-5-32-545")
    assert assess_descriptor(descriptor(ace(acl.ACCESS_ALLOWED_OBJECT, body))).messages() == ["Users"]


def test_unsupported_ace_forms_fail_closed():
    label = ace(0x11, struct.pack("<I", 0x1) + sid_bytes("S-1-16-8192"))  # mandatory label in a DACL
    result = assess_descriptor(descriptor(label))
    assert not result.private
    assert result.messages() == ["unrecognised access rule type 0x11 - requires review"]


@pytest.mark.parametrize("data", [
    b"",                                                                    # too short
    struct.pack("<BBHIIII", 1, 0, 0x8004, 0, 0, 0, 500),                    # DACL offset out of bounds
    descriptor(ace(acl.ACCESS_ALLOWED, b"\x00" * 4)),                       # allow ACE without a SID
    struct.pack("<BBHIIII", 1, 0, 0x0004, 0, 0, 0, 20) + bytes(8),          # not self-relative
])
def test_malformed_descriptors_fail_closed(data):
    result = assess_descriptor(data)
    assert not result.private and result.messages()[0].startswith("unreadable access list")


def test_folder_warnings_include_rules_that_need_review(tmp_path, monkeypatch):
    layout = DataLayout(tmp_path / "studio")
    layout.ensure()
    monkeypatch.setattr(acl, "file_descriptor", lambda path: descriptor(ace(0x11, struct.pack("<I", 1)
                                                                            + sid_bytes("S-1-16-8192"))))
    warnings = layout.access_warnings()
    assert set(warnings) == {"db", "backups", "logs", "run"}
    assert warnings["db"] == ["unrecognised access rule type 0x11 - requires review"]
