"""DATA_ROOT link validation and fail-closed ACL assessment (Codex M1 audit, P1)."""

from __future__ import annotations

import os
import struct
import subprocess
from pathlib import Path

import pytest

from app.storage import acl
from app.storage.acl import assess_descriptor, current_user_sid, dacl_sddl, descriptor_from_sddl, private_sddl
from app.storage.paths import SENSITIVE_FOLDERS, DataLayout, DataRootNotPrivateError, UnsafeDataRootError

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


# --------------------------------------------------------------------------- privacy as a startup invariant

def grant_everyone(path: Path) -> None:
    subprocess.run(["icacls", str(path), "/grant", "*S-1-1-0:(OI)(CI)R"], check=True, capture_output=True)


def failing_once(monkeypatch, real):
    """Patch paths.make_private to fail on its first call only; returns the call log."""
    from app.storage import paths

    calls: list[Path] = []

    def make_private(path: Path) -> None:
        calls.append(path)
        if len(calls) == 1:
            raise acl.AclError(5, "simulated failure to apply the access list")
        real(path)

    monkeypatch.setattr(paths, "make_private", make_private)
    return calls


def test_failed_first_acl_application_is_retried_never_skipped(tmp_path, monkeypatch):
    from app.storage import paths

    calls = failing_once(monkeypatch, paths.make_private)
    root = tmp_path / "studio"
    layout = DataLayout(root)
    with pytest.raises(DataRootNotPrivateError, match="could not make the data folder"):
        layout.ensure()
    assert root.is_dir() and list(root.iterdir()) == [], "nothing may be created under an unsecured root"
    # The next start must not treat the leftover folder as a valid existing root.
    layout.ensure()
    assert calls == [root, root], "the private access list was not applied again"
    assert dacl_sddl(root).startswith("D:P") and layout.access_warnings() == {}
    assert all((root / name).is_dir() for name in SENSITIVE_FOLDERS)


def test_a_root_whose_acl_keeps_failing_is_refused_on_every_start(tmp_path, monkeypatch):
    from app.storage import paths

    def always_fails(path: Path) -> None:
        raise acl.AclError(5, "simulated failure")

    monkeypatch.setattr(paths, "make_private", always_fails)
    root = tmp_path / "studio"
    for _ in range(3):
        with pytest.raises(DataRootNotPrivateError):
            DataLayout(root).ensure()
        assert list(root.iterdir()) == []


def test_crash_between_creating_and_securing_the_root_is_recovered(tmp_path):
    """Simulates a crash after mkdir: an empty root with an inherited, broad access list."""
    root = tmp_path / "studio"
    root.mkdir()
    grant_everyone(root)
    assert acl.broad_access(root) == ["Everyone"]
    layout = DataLayout(root)
    layout.ensure()
    assert acl.broad_access(root) == [] and dacl_sddl(root).startswith("D:P")
    assert layout.access_warnings() == {}


def test_acl_verification_failure_prevents_startup(tmp_path, monkeypatch):
    from app.storage import paths

    monkeypatch.setattr(paths, "make_private", lambda path: None)  # "succeeds" but changes nothing
    root = tmp_path / "studio"
    root.mkdir()
    grant_everyone(root)
    with pytest.raises(DataRootNotPrivateError, match="Everyone"):
        DataLayout(root).ensure()
    assert list(root.iterdir()) == []


def test_an_unreadable_access_list_prevents_startup(tmp_path, monkeypatch):
    from app.storage import paths

    def unreadable(path: Path):
        raise acl.AclError(5, "access denied")

    monkeypatch.setattr(paths, "assess_path", unreadable)
    root = tmp_path / "studio"
    root.mkdir()
    with pytest.raises(DataRootNotPrivateError, match="could not be read"):
        DataLayout(root).ensure()
    assert list(root.iterdir()) == []


def test_an_access_rule_needing_review_prevents_startup(tmp_path, monkeypatch):
    from app.storage import paths

    monkeypatch.setattr(paths, "assess_path",
                        lambda path: acl.AclAssessment((), ("unrecognised access rule type 0x11",)))
    root = tmp_path / "studio"
    with pytest.raises(DataRootNotPrivateError, match="requires review"):
        DataLayout(root).ensure()
    assert list(root.iterdir()) == []


def test_an_existing_root_with_content_and_broad_access_is_refused_unchanged(tmp_path):
    root = tmp_path / "studio"
    root.mkdir()
    (root / "notes.txt").write_text("user data", encoding="utf-8")
    grant_everyone(root)
    before = dacl_sddl(root)
    with pytest.raises(DataRootNotPrivateError, match="Everyone"):
        DataLayout(root).ensure()
    assert dacl_sddl(root) == before, "a folder that already holds data must not be re-permissioned"
    assert not (root / "db").exists()


def test_an_existing_private_root_is_used_unchanged(tmp_path):
    layout = DataLayout(tmp_path / "studio")
    layout.ensure()
    (layout.root / "media" / "clip.bin").write_bytes(b"x")
    before = dacl_sddl(layout.root)
    DataLayout(tmp_path / "studio").ensure()
    assert dacl_sddl(layout.root) == before
    assert (layout.root / "media" / "clip.bin").read_bytes() == b"x"


def test_an_existing_inherited_private_root_is_accepted_without_changes(tmp_path):
    """A folder created by hand inside the user's profile inherits a user-only access list."""
    root = tmp_path / "handmade"
    root.mkdir()
    (root / "keep.txt").write_text("x", encoding="utf-8")
    assert acl.broad_access(root) == []
    before = dacl_sddl(root)
    DataLayout(root).ensure()
    assert dacl_sddl(root) == before
