"""Deterministic, portable reproducibility bundles for finished workbench jobs."""

import hashlib
import json
from pathlib import PurePosixPath
import platform
import sys
import zipfile
from io import BytesIO

FORMAT = "generative-art-reproducibility-v1"
MAX_BUNDLE_BYTES = 256 * 1024 * 1024


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


def _archive_name(value):
    path = PurePosixPath(value)
    if path.is_absolute() or not path.parts or any(part in {"", ".", ".."} for part in path.parts):
        raise ValueError(f"unsafe bundle path: {value!r}")
    return str(path)


def _json(data):
    return (json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")


def build_bundle(job, artifacts, sources, dependency_files):
    """Return a deterministic ZIP; inputs are iterables of (archive path, bytes).

    Absolute workstation paths and job.json are deliberately excluded. Source
    hashes are verified by the caller before this function packages the bytes.
    """
    entries = {}

    def add(path, data, prefix=""):
        name = _archive_name(prefix + path)
        if name in entries:
            raise ValueError(f"duplicate bundle path: {name}")
        if not isinstance(data, bytes):
            raise TypeError(f"bundle entry is not bytes: {name}")
        entries[name] = data

    artifact_records = []
    for path, data in sorted(artifacts):
        add(path, data)
        artifact_records.append({"path": _archive_name(path), "size": len(data), "sha256": _sha256(data)})

    source_records = {}
    for path, data in sorted(sources):
        name = _archive_name(path)
        add(name, data, "sources/")
        source_records[name] = {"sha256": _sha256(data), "size": len(data)}

    dependency_records = {}
    for path, data in sorted(dependency_files):
        name = _archive_name(path)
        add(name, data, "dependencies/")
        dependency_records[name] = {"sha256": _sha256(data), "size": len(data)}

    recipe = job.get("recipe")
    if not isinstance(recipe, dict):
        raise ValueError("a finished job must include its recipe")
    add("recipe.json", _json(recipe))

    manifest = {
        "format": FORMAT,
        "job": {
            "id": job.get("id"),
            "created": job.get("created"),
            "status": job.get("status"),
            "returncode": job.get("returncode"),
        },
        "recipe": recipe,
        "command_argv": job.get("command", []),
        "artifacts": artifact_records,
        "sources": source_records,
        "dependencies": {
            "files": dependency_records,
            "python": sys.version,
            "platform": {
                "system": platform.system(),
                "release": platform.release(),
                "machine": platform.machine(),
            },
        },
        "reproduce": "Load recipe.json into the workbench with matching source revisions and dependencies.",
        "limitations": "Hashes identify inputs; they do not guarantee identical output across different runtimes or platforms.",
    }
    add("manifest.json", _json(manifest))

    output = BytesIO()
    size = 0
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name, data in sorted(entries.items()):
            size += len(data)
            if size > MAX_BUNDLE_BYTES:
                raise ValueError("reproducibility bundle exceeds 256 MiB uncompressed")
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data)
    return output.getvalue()
