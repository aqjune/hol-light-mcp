"""Tests for checkpoint staleness detection (checkpoint_manifest.py)."""

import hashlib
import os

import checkpoint_manifest as cm
import make_checkpoint


def md5(data):
    return hashlib.md5(data).hexdigest()


def make_hol(tmp_path):
    hol = tmp_path / "hol"
    hol.mkdir()
    (hol / "ocaml-hol").write_bytes(b"binary")
    (hol / "hol.ml").write_bytes(b"hol.ml")
    (hol / "lib.ml").write_bytes(b"lib.ml")
    ckpt = hol / "hol-base.ckpt"
    ckpt.mkdir()
    image = ckpt / "ckpt_x.dmtcp"
    image.write_bytes(b"image")
    return hol, ckpt, [str(image)]


def make_s2n(tmp_path):
    """Two files with the same base name, as in s2n-bignum."""
    s2n = tmp_path / "s2n"
    for arch in ("arm", "x86"):
        (s2n / arch / "proofs").mkdir(parents=True)
        (s2n / arch / "proofs" / "base.ml").write_bytes(arch.encode())
    return s2n


def write(ckpt, hol, include_dirs, loads, loaded):
    manifest = cm.build_manifest(str(hol), include_dirs, loads, loaded)
    cm.write_manifest(str(ckpt), manifest)
    return manifest


def set_mtime(path, seconds):
    os.utime(path, ns=(seconds * 10**9, seconds * 10**9))


def test_no_checkpoint_files_is_not_stale(tmp_path):
    hol, ckpt, _ = make_hol(tmp_path)
    assert cm.staleness(str(ckpt), [], str(hol), None) == (False, [])


def test_resolve_same_base_name_by_digest(tmp_path):
    hol, _, _ = make_hol(tmp_path)
    s2n = make_s2n(tmp_path)
    (hol / "hol-base.ckpt" / "base.ml").write_bytes(b"arm")  # skipped dir
    entries = cm.resolve_loaded_files(
        [("base.ml", md5(b"arm")), ("lib.ml", md5(b"lib.ml")),
         ("gone.ml", md5(b"gone"))],
        [str(hol), str(s2n)],
    )
    assert {e["name"]: e["path"] for e in entries} == {
        "base.ml": str(s2n / "arm" / "proofs" / "base.ml"),
        "lib.ml": str(hol / "lib.ml"),
        "gone.ml": None,
    }


def test_resolve_prefers_shallowest_copy(tmp_path):
    hol, _, _ = make_hol(tmp_path)
    (hol / "web" / "site").mkdir(parents=True)
    (hol / "web" / "site" / "lib.ml").write_bytes(b"lib.ml")
    (entry,) = cm.resolve_loaded_files([("lib.ml", md5(b"lib.ml"))], [str(hol)])
    assert entry["path"] == str(hol / "lib.ml")


def test_manifest_fresh_then_source_change(tmp_path):
    hol, ckpt, files = make_hol(tmp_path)
    s2n = make_s2n(tmp_path)
    loads = ['needs "arm/proofs/base.ml"']
    manifest = write(ckpt, hol, [str(s2n)], loads,
                     [("base.ml", md5(b"arm")), ("lib.ml", md5(b"lib.ml"))])
    assert [os.path.basename(e["path"]) for e in manifest["build_products"]] == [
        "ocaml-hol", "hol.ml"]
    recipe = {"include_dirs": [str(s2n)], "loads": loads}
    assert cm.staleness(str(ckpt), files, str(hol), recipe) == (False, [])

    # Not loaded: the x86 file of the same name does not matter.
    (s2n / "x86" / "proofs" / "base.ml").write_bytes(b"x86 edited")
    assert cm.staleness(str(ckpt), files, str(hol), recipe) == (False, [])

    arm = s2n / "arm" / "proofs" / "base.ml"
    arm.write_bytes(b"arm edited")
    assert cm.staleness(str(ckpt), files, str(hol), recipe) == (
        True, [f"{arm} changed after the checkpoint was made"])


def test_same_contents_with_old_mtime_is_caught(tmp_path):
    hol, ckpt, files = make_hol(tmp_path)
    write(ckpt, hol, [], [], [("lib.ml", md5(b"lib.ml"))])
    set_mtime(hol / "lib.ml", 1_000_000_000)
    (hol / "lib.ml").write_bytes(b"LIB.ml")
    set_mtime(hol / "lib.ml", 1_000_000_000)  # mtime does not matter
    stale, reasons = cm.staleness(str(ckpt), files, str(hol), None)
    assert stale is True and reasons == [
        f"{hol / 'lib.ml'} changed after the checkpoint was made"]


def test_manifest_missing_file_and_rebuilt_hol(tmp_path):
    hol, ckpt, files = make_hol(tmp_path)
    write(ckpt, hol, [], [], [("lib.ml", md5(b"lib.ml"))])
    (hol / "lib.ml").unlink()
    (hol / "ocaml-hol").write_bytes(b"rebuilt binary")
    stale, reasons = cm.staleness(str(ckpt), files, str(hol), None)
    assert stale is True
    assert reasons == [
        f"{hol / 'ocaml-hol'} changed after the checkpoint was made",
        f"{hol / 'lib.ml'} is missing",
    ]


def test_unresolved_file_is_a_note(tmp_path):
    hol, ckpt, files = make_hol(tmp_path)
    write(ckpt, hol, [], [], [("elsewhere.ml", md5(b"x"))])
    stale, reasons = cm.staleness(str(ckpt), files, str(hol), None)
    assert stale is False
    assert len(reasons) == 1 and reasons[0].endswith(": elsewhere.ml")


def test_manifest_recipe_mismatch(tmp_path):
    hol, ckpt, files = make_hol(tmp_path)
    write(ckpt, hol, [], [], [])
    assert cm.staleness(str(ckpt), files, str(hol), None) == (False, [])
    assert cm.staleness(
        str(ckpt), files, str(hol), {"include_dirs": [], "loads": []}
    ) == (False, [])
    stale, reasons = cm.staleness(
        str(ckpt), files, str(hol), {"include_dirs": [], "loads": ['needs "a.ml"']}
    )
    assert stale is True and "recipe" in reasons[0]


def test_no_manifest_compares_build_product_mtimes(tmp_path):
    hol, ckpt, files = make_hol(tmp_path)
    for path in (hol / "ocaml-hol", hol / "hol.ml"):
        set_mtime(path, 1_000_000_000)
    set_mtime(files[0], 1_500_000_000)
    stale, reasons = cm.staleness(str(ckpt), files, str(hol), None)
    assert stale is False
    assert len(reasons) == 1 and cm.MANIFEST_NAME in reasons[0]

    set_mtime(hol / "ocaml-hol", 1_600_000_000)
    stale, reasons = cm.staleness(str(ckpt), files, str(hol), None)
    assert stale is True
    assert reasons[0] == f"{hol / 'ocaml-hol'} is newer than the checkpoint"


def test_unreadable_manifest_is_stale(tmp_path):
    hol, ckpt, files = make_hol(tmp_path)
    (ckpt / cm.MANIFEST_NAME).write_text("{not json")
    stale, reasons = cm.staleness(str(ckpt), files, str(hol), None)
    assert stale is True
    assert "unreadable manifest" in reasons[-1]


def test_symlinked_hol_and_include_dirs_are_the_same(tmp_path):
    hol, ckpt, files = make_hol(tmp_path)
    s2n = make_s2n(tmp_path)
    (tmp_path / "hol-link").symlink_to(hol)
    (tmp_path / "s2n-link").symlink_to(s2n)
    loads = ['needs "arm/proofs/base.ml"']
    # Built through the links, checked with the real paths, and vice versa.
    write(ckpt, tmp_path / "hol-link", [str(tmp_path / "s2n-link")], loads,
          [("base.ml", md5(b"arm"))])
    real = {"include_dirs": [str(s2n)], "loads": loads}
    linked = {"include_dirs": [str(tmp_path / "s2n-link")], "loads": loads}
    assert cm.staleness(str(ckpt), files, str(hol), real) == (False, [])
    write(ckpt, hol, [str(s2n)], loads, [("base.ml", md5(b"arm"))])
    assert cm.staleness(
        str(ckpt), files, str(tmp_path / "hol-link"), linked) == (False, [])


def test_malformed_manifest_is_stale(tmp_path):
    hol, ckpt, files = make_hol(tmp_path)
    manifest = write(ckpt, hol, [], [], [("lib.ml", md5(b"lib.ml"))])
    del manifest["loaded_files"][0]["md5"]
    cm.write_manifest(str(ckpt), manifest)
    stale, reasons = cm.staleness(str(ckpt), files, str(hol), None)
    assert stale is True
    assert "malformed manifest" in reasons[-1]


def test_read_loaded_files(tmp_path):
    path = tmp_path / "loaded"
    path.write_text("0123abcd base.ml\nffff name with space.ml\n")
    assert make_checkpoint.read_loaded_files(str(path)) == [
        ("base.ml", "0123abcd"), ("name with space.ml", "ffff")]


def test_ocaml_string_quoting():
    assert make_checkpoint.ocaml_string('a"b\\c') == '"a\\"b\\\\c"'
