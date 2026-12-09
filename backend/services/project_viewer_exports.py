"""Store bounded Viewer outputs without reading or extracting the user's downloads."""

from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
from struct import unpack
from uuid import uuid4
from zipfile import BadZipFile, ZipFile
from zlib import error as DecompressionError

from backend.models.project_viewer_exports import EXPORT_NAMES, ViewerExport
from backend.services.project_bundle import BundleConflict, BundleError, BundleMissing
from backend.services.project_pose_files import verified_bytes
from backend.services.project_scenes import viewer_pose_binding

MAX_VIEWER_EXPORT_BYTES = 64 * 1024 * 1024


def _png(data):
    if len(data) < 45 or not data.startswith(b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR") or data[-12:] != b"\0\0\0\0IEND\xaeB\x60\x82":
        raise BundleError("Viewer export is not a complete PNG.")
    width, height = unpack(">II", data[16:24])
    if not (1 <= width <= 4096 and 1 <= height <= 4096):
        raise BundleError("Viewer PNG dimensions are outside the supported range.")
    return width, height


def _validate(kind, data, binding):
    if kind == "viewport":
        _png(data)
        return
    try:
        with ZipFile(BytesIO(data)) as archive:
            entries = archive.infolist()
            names = {entry.filename for entry in entries}
            if (not entries or len(entries) != len(names) or len(entries) > 241
                or sum(entry.file_size for entry in entries) > MAX_VIEWER_EXPORT_BYTES):
                raise BundleError("Viewer ZIP has too many members or exceeds its size limit.")
            manifest_name = "manifest.json" if kind == "coordinates" else "timeline.json"
            if manifest_name not in names or archive.getinfo(manifest_name).file_size > 256 * 1024:
                raise BundleError("Viewer ZIP is missing its bounded manifest.")
            manifest = json.loads(archive.read(manifest_name))
            if kind == "frames":
                frames = manifest["frames"]
                expected = [f"frame-{index:04d}.png" for index in range(1, len(frames) + 1)]
                if (manifest.get("schema") != "helix.viewer-frame-sequence/1" or not expected
                    or [row["file"] for row in frames] != expected or names != {manifest_name, *expected}):
                    raise BundleError("Viewer frame sequence does not match its manifest.")
                for name in expected:
                    if _png(archive.read(name)) != (480, 320):
                        raise BundleError("Viewer frame has incorrect dimensions.")
            else:
                context = manifest["context"]
                reference = (str(binding.run_id), str(binding.pair_id), str(binding.pose.attempt_id),
                             binding.pose.source_ordinal, str(binding.receptor_version_id), str(binding.ligand_version_id))
                observed = tuple(context[key] for key in ("run", "pair", "attempt", "poseOrdinal", "receptorVersion", "ligandVersion"))
                layers = manifest["layers"]
                files = {row["file"] for row in layers}
                if (manifest.get("schema") != "helix.scene-coordinates/1" or context.get("kind") != "project-pose"
                    or observed != reference or not 1 <= len(layers) <= 2 or len(files) != len(layers)
                    or files - {"primary.cif", "overlay.cif"} or names != {manifest_name, *files}):
                    raise BundleError("Viewer coordinate manifest does not match this project pose.")
                for row in layers:
                    expected = binding.receptor_sha256 if row["file"] == "primary.cif" else binding.overlay_sha256
                    if row["viewerInputSha256"] != expected or row["outputSha256"] != sha256(archive.read(row["file"])).hexdigest():
                        raise BundleError("Viewer coordinate archive has a mismatched layer checksum.")
    except (BadZipFile, DecompressionError, ValueError, TypeError, AttributeError, RuntimeError, KeyError, NotImplementedError) as exc:
        if isinstance(exc, BundleError):
            raise
        raise BundleError("Viewer export does not match a supported ZIP format.") from exc


def retain_export(store, project_id, attempt_id, ordinal, kind, receptor_hash, overlay_hash, data):
    if not data or len(data) > MAX_VIEWER_EXPORT_BYTES:
        raise BundleError("Viewer exports must be between 1 byte and 64 MiB.")
    title, extension, _ = EXPORT_NAMES[kind]
    project = store.read(project_id)
    binding = viewer_pose_binding(store, project, attempt_id, ordinal)
    if (binding.receptor_sha256, binding.overlay_sha256) != (receptor_hash, overlay_hash):
        raise BundleConflict("The loaded Viewer inputs differ from the verified pose. Reopen the pose before saving an export.")
    _validate(kind, data, binding)

    def attach(current, artifacts):
        if len(current.viewer_exports) >= 256:
            raise BundleError("This project has reached its saved Viewer export limit.")
        record = ViewerExport(export_id=uuid4(), kind=kind, binding=binding, artifact_path=artifacts[0].path,
                              created_at=datetime.now(timezone.utc))
        return {"viewer_exports": (*current.viewer_exports, record)}

    return store.update_history(project_id, attach, (("export", extension, data),), labels=(title,)).viewer_exports[-1]


def read_export(store, project_id, export_id):
    project = store.read(project_id)
    record = next((row for row in project.viewer_exports if row.export_id == export_id), None)
    if not record:
        raise BundleMissing("Viewer export not found in this project.")
    data = verified_bytes(store, project, record.artifact_path, role="export", max_bytes=MAX_VIEWER_EXPORT_BYTES)
    _, extension, media_type = EXPORT_NAMES[record.kind]
    return data, f"helix-{record.kind}-pose-{record.binding.pose.source_ordinal}.{extension}", media_type
