"""Record and check what a HOL Light checkpoint was built from.

make_checkpoint.py writes MANIFEST_NAME into the checkpoint directory. It
lists, each with its MD5:

- the HOL Light build products that the checkpointed process ran or loaded
  (ocaml-hol, hol.ml, the .cmo/.cma files);
- every file in HOL Light's loaded_files when the checkpoint was taken: the
  HOL Light sources loaded by hol.ml and the files loaded, directly or through
  nested needs/loadt, by the checkpoint's extra loads.

loaded_files holds (base name, MD5 digest) pairs, recorded by HOL Light when
it loaded each file, but no directory: arm/proofs/base.ml and
x86/proofs/base.ml both appear as base.ml. resolve_loaded_files finds the
path of each one by looking, under the HOL Light directory and the include
directories, for a file with that base name and that MD5.

This resolution is a heuristic. When several files have the same base name
and the same contents, it takes the shallowest one, which need not be the
one HOL Light loaded; a later edit to the file that was loaded is then
missed. It can be replaced once HOL Light's loader records the full path of
each loaded file; then the lookup is needed only for older HOL Light.

A checkpoint is stale when a recorded file no longer has its MD5 (or is gone),
or when the recipe it was built with differs from the configured one. Files
are always hashed; modification times are not used.

A checkpoint made before manifests existed has no manifest. For those, the
check falls back to comparing the checkpoint's mtime with the mtimes of the
HOL Light build products.
"""

import hashlib
import json
import os

MANIFEST_NAME = "hol-mcp-manifest.json"
MANIFEST_VERSION = 1

# Files in the HOL Light directory that the ocaml-hol process started by
# make_checkpoint.py runs or loads before any HOL source file. A rebuild of
# HOL Light (make) changes them.
BUILD_PRODUCTS = (
    "ocaml-hol",
    "hol.ml",
    "hol_loader.cmo",
    "pa_j.cmo",
    "bignum.cmo",
    "hol_lib.cma",
    "hol_lib.cmo",
)

# Directories not searched when resolving loaded files: the opam switch, VCS
# metadata and checkpoint directories cannot hold files that HOL loaded.
SKIP_DIRS = {"_opam", ".git", ".hg", ".svn", "__pycache__", "node_modules"}

# Limit on the number of reasons reported, so that a big change (for example
# a git checkout in an include directory) does not flood the status output.
MAX_REASONS = 20


def md5_file(path):
    digest = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _try_md5(path):
    """The MD5 of path, or None if it cannot be read."""
    try:
        return md5_file(path)
    except OSError:
        return None


def build_product_paths(hol_dir):
    return [
        os.path.join(hol_dir, name)
        for name in BUILD_PRODUCTS
        if os.path.isfile(os.path.join(hol_dir, name))
    ]


def _skip_dir(name):
    return name in SKIP_DIRS or name.endswith(".ckpt") or name.startswith(".hol-")


def resolve_loaded_files(loaded, search_dirs):
    """Find the paths of HOL Light's loaded files.

    loaded: (base name, hex MD5) pairs from loaded_files. Returns one entry
    per distinct pair: {"name", "md5", "path"}, where path is a file under
    search_dirs with that base name and that MD5, or None if there is none.
    If several files qualify (copies of the same file), the one in the
    earliest search directory and, within it, the fewest directories deep is
    taken: a copy, such as a web site's copy of the HOL Light sources, is
    deeper than the original."""
    wanted = list(dict.fromkeys(loaded))
    names = {name for name, _ in wanted}

    candidates = {}  # base name -> [(search dir index, depth, path)]
    seen_dirs = set()
    for index, top in enumerate(search_dirs):
        top = os.path.realpath(top)
        if top in seen_dirs or not os.path.isdir(top):
            continue
        seen_dirs.add(top)
        for dirpath, dirnames, filenames in os.walk(top):
            dirnames[:] = [d for d in dirnames if not _skip_dir(d)]
            depth = os.path.relpath(dirpath, top).count(os.sep)
            for filename in filenames:
                if filename in names:
                    candidates.setdefault(filename, []).append(
                        (index, depth, os.path.join(dirpath, filename))
                    )

    hashes = {}
    entries = []
    for name, md5 in wanted:
        found = None
        for _, _, path in sorted(candidates.get(name, [])):
            if path not in hashes:
                hashes[path] = _try_md5(path)
            if hashes[path] == md5:
                found = path
                break
        entries.append({"name": name, "md5": md5, "path": found})
    return entries


def build_manifest(hol_dir, include_dirs, loads, loaded):
    """The manifest of a checkpoint of HOL Light in hol_dir, built with the
    recipe (include_dirs, loads), whose loaded_files held loaded.

    Directories are recorded with symbolic links resolved (realpath), as
    staleness compares them. Relative include directories are relative to
    hol_dir, the working directory of the checkpointed process."""
    hol_dir = os.path.realpath(hol_dir)
    include_dirs = [os.path.realpath(os.path.join(hol_dir, d)) for d in include_dirs]
    return {
        "version": MANIFEST_VERSION,
        "hol_dir": hol_dir,
        "recipe": {"include_dirs": include_dirs, "loads": list(loads)},
        "build_products": [
            {"path": path, "md5": md5_file(path)}
            for path in build_product_paths(hol_dir)
        ],
        "loaded_files": resolve_loaded_files(loaded, [hol_dir] + include_dirs),
    }


def write_manifest(ckpt_dir, manifest):
    with open(os.path.join(ckpt_dir, MANIFEST_NAME), "w") as f:
        json.dump(manifest, f, indent=1)
        f.write("\n")


def read_manifest(ckpt_dir):
    """Return the manifest of ckpt_dir, or None if there is none.

    Raises ValueError if the manifest exists but cannot be used."""
    path = os.path.join(ckpt_dir, MANIFEST_NAME)
    if not os.path.isfile(path):
        return None
    try:
        with open(path) as f:
            manifest = json.load(f)
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"unreadable manifest {path}: {exc}") from exc
    if not isinstance(manifest, dict) or manifest.get("version") != MANIFEST_VERSION:
        raise ValueError(f"unsupported manifest version in {path}")
    if not _well_formed(manifest):
        raise ValueError(f"malformed manifest {path}")
    return manifest


def _is_str_list(value):
    return isinstance(value, list) and all(isinstance(v, str) for v in value)


def _well_formed(manifest):
    """Whether manifest has every field that staleness reads, of the right
    type."""
    recipe = manifest.get("recipe")
    build_products = manifest.get("build_products")
    loaded_files = manifest.get("loaded_files")
    return (
        isinstance(manifest.get("hol_dir"), str)
        and isinstance(recipe, dict)
        and _is_str_list(recipe.get("include_dirs"))
        and _is_str_list(recipe.get("loads"))
        and isinstance(build_products, list)
        and all(
            isinstance(e, dict)
            and isinstance(e.get("path"), str)
            and isinstance(e.get("md5"), str)
            for e in build_products
        )
        and isinstance(loaded_files, list)
        and all(
            isinstance(e, dict)
            and isinstance(e.get("name"), str)
            and isinstance(e.get("md5"), str)
            and (e.get("path") is None or isinstance(e.get("path"), str))
            for e in loaded_files
        )
    )


def _changed(path, md5):
    """Why path no longer has the MD5 md5, or None if it still does."""
    if not os.path.lexists(path):
        return f"{path} is missing"
    current = _try_md5(path)
    if current is None:
        return f"{path} is unreadable"
    if current != md5:
        return f"{path} changed after the checkpoint was made"
    return None


def _normalize_recipe(recipe):
    """recipe with its include directories' symbolic links resolved, so that
    a directory named through a link compares equal to its target."""
    return {
        "include_dirs": [os.path.realpath(d) for d in recipe["include_dirs"]],
        "loads": list(recipe["loads"]),
    }


def _staleness_without_manifest(checkpoint_files, hol_dir, note):
    """A checkpoint without a usable manifest is stale if a build product of
    HOL Light is newer than it. Changes in source files cannot be detected."""
    try:
        ckpt_mtime = min(os.stat(p).st_mtime_ns for p in checkpoint_files)
    except OSError as exc:
        return True, [f"checkpoint files unreadable: {exc}"]
    newer = []
    for path in build_product_paths(hol_dir):
        try:
            if os.stat(path).st_mtime_ns > ckpt_mtime:
                newer.append(f"{path} is newer than the checkpoint")
        except OSError:
            pass
    return bool(newer), (newer + [note])[:MAX_REASONS]


def staleness(ckpt_dir, checkpoint_files, hol_dir, recipe):
    """Return (stale, reasons) for the checkpoint in ckpt_dir.

    reasons explain stale, and may also hold notes on what could not be
    checked (then they are non-empty while stale is False). stale is False
    when there is nothing to compare (no checkpoint files). recipe is the
    configured recipe of the checkpoint, or None to skip comparing recipes (a
    checkpoint made by hand with make_checkpoint.py has no recipe in the
    configuration)."""
    if not checkpoint_files:
        return False, []
    try:
        manifest = read_manifest(ckpt_dir)
    except ValueError as exc:
        _, reasons = _staleness_without_manifest(
            checkpoint_files, hol_dir,
            f"{exc}; only HOL Light build products were compared, by "
            "modification time",
        )
        return True, reasons
    if manifest is None:
        return _staleness_without_manifest(
            checkpoint_files, hol_dir,
            f"no {MANIFEST_NAME} (checkpoint made by an older "
            "make_checkpoint.py): only HOL Light build products were "
            "compared, by modification time",
        )

    reasons = []
    if os.path.realpath(hol_dir) != os.path.realpath(manifest["hol_dir"]):
        reasons.append(
            f"made with HOL Light directory {manifest['hol_dir']}, "
            f"not {os.path.realpath(hol_dir)}"
        )
    if recipe is not None and (
        _normalize_recipe(recipe) != _normalize_recipe(manifest["recipe"])
    ):
        reasons.append("the configured recipe differs from the one the "
                       "checkpoint was made with")

    checks = [(e["path"], e["md5"]) for e in manifest["build_products"]]
    unresolved = []
    for entry in manifest["loaded_files"]:
        if entry["path"] is None:
            unresolved.append(entry["name"])
        else:
            checks.append((entry["path"], entry["md5"]))

    for path, md5 in checks:
        if len(reasons) >= MAX_REASONS:
            break
        reason = _changed(path, md5)
        if reason:
            reasons.append(reason)
    stale = bool(reasons)

    if unresolved and len(reasons) < MAX_REASONS:
        reasons.append(
            "not checked, as no file with the name and contents HOL Light "
            "recorded was found under the HOL Light and include directories "
            "when the checkpoint was made: " + ", ".join(sorted(unresolved))
        )
    return stale, reasons
