"""End-to-end test of checkpoint manifests: builds a real DMTCP checkpoint.

Needs a built HOL Light in $HOL_LIGHT_DIR and DMTCP (dmtcp_launch) on PATH;
skipped otherwise, unless HOL_MCP_REQUIRE_E2E=1 (as in CI), which makes a
missing prerequisite a failure. Takes a few minutes (HOL Light loads from
scratch).
"""

import glob
import json
import os
import shutil
import subprocess
import sys

import pytest

import checkpoint_manifest as cm

HOL_DIR = os.environ.get("HOL_LIGHT_DIR")
MCP_DIR = os.path.dirname(os.path.abspath(__file__))

PREREQUISITES = bool(
    HOL_DIR
    and os.path.isfile(os.path.join(HOL_DIR, "ocaml-hol"))
    and shutil.which("dmtcp_launch")
)
MISSING = "needs a built HOL Light in $HOL_LIGHT_DIR and dmtcp_launch on PATH"

pytestmark = pytest.mark.skipif(
    not PREREQUISITES and os.environ.get("HOL_MCP_REQUIRE_E2E") != "1",
    reason=MISSING,
)


def test_make_checkpoint_writes_a_manifest_that_tracks_loaded_files(tmp_path):
    assert PREREQUISITES, MISSING
    # A recipe file that loads another one through a nested needs, with a
    # second file of the same base name that is not loaded.
    extra = tmp_path / "extra"
    (extra / "sub").mkdir(parents=True)
    (extra / "other").mkdir()
    (extra / "foo.ml").write_text('needs "sub/bar.ml";;\nlet foo_value = 1;;\n')
    (extra / "sub" / "bar.ml").write_text("let bar_value = 2;;\n")
    (extra / "other" / "bar.ml").write_text("let other_bar_value = 3;;\n")
    ckpt = tmp_path / "ckpt"
    loads = ['loadt "foo.ml"']

    subprocess.run(
        [sys.executable, os.path.join(MCP_DIR, "make_checkpoint.py"),
         "--hol-dir", HOL_DIR, "--name", "e2e", "--output-dir", str(ckpt),
         "-I", str(extra), *loads],
        check=True, timeout=1800,
    )

    files = glob.glob(str(ckpt / "ckpt_*.dmtcp"))
    assert files
    manifest = json.loads((ckpt / cm.MANIFEST_NAME).read_text())
    paths = {e["name"]: e["path"] for e in manifest["loaded_files"]}
    hol_dir = os.path.realpath(HOL_DIR)
    assert paths["foo.ml"] == os.path.realpath(extra / "foo.ml")
    assert paths["bar.ml"] == os.path.realpath(extra / "sub" / "bar.ml")
    assert paths["fusion.ml"] == os.path.join(hol_dir, "fusion.ml")
    assert os.path.join(hol_dir, "ocaml-hol") in [
        e["path"] for e in manifest["build_products"]]

    recipe = {"include_dirs": [str(extra)], "loads": loads}
    assert cm.staleness(str(ckpt), files, HOL_DIR, recipe) == (False, [])

    # Editing the file of the same name that was not loaded changes nothing;
    # editing the one that was makes the checkpoint stale.
    (extra / "other" / "bar.ml").write_text("let other_bar_value = 4;;\n")
    assert cm.staleness(str(ckpt), files, HOL_DIR, recipe) == (False, [])
    (extra / "sub" / "bar.ml").write_text("let bar_value = 5;;\n")
    assert cm.staleness(str(ckpt), files, HOL_DIR, recipe) == (True, [
        f"{os.path.realpath(extra / 'sub' / 'bar.ml')} changed after the "
        "checkpoint was made"])
