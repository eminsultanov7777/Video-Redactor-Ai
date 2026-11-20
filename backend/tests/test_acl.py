from __future__ import annotations

import os
import subprocess

import pytest

from app.storage.acl import broad_access, current_user_sid, dacl_sddl
from app.storage.paths import SENSITIVE_FOLDERS, DataLayout

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows access control lists")


def test_a_new_data_root_is_private_and_its_folders_inherit_it(layout):
    sddl = dacl_sddl(layout.root)
    assert sddl.startswith("D:P"), sddl  # protected: nothing inherited from the parent folder
    assert current_user_sid() in sddl and ";;;SY)" in sddl and ";;;BA)" in sddl
    assert broad_access(layout.root) == []
    assert layout.access_warnings() == {}
    for name in SENSITIVE_FOLDERS:
        folder_sddl = dacl_sddl(layout.root / name)
        assert current_user_sid() in folder_sddl and "WD)" not in folder_sddl


def test_an_existing_root_is_not_changed_but_broad_access_is_reported(tmp_path):
    root = tmp_path / "existing"
    (root / "db").mkdir(parents=True)
    subprocess.run(["icacls", str(root / "db"), "/grant", "*S-1-1-0:(OI)(CI)R"], check=True, capture_output=True)
    before = dacl_sddl(root)
    layout = DataLayout(root)
    layout.ensure()
    assert dacl_sddl(root) == before, "an existing data root's access list must not be modified"
    assert layout.access_warnings() == {"db": ["Everyone"]}
