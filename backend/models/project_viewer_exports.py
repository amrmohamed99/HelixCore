"""Archive references for explicitly retained project-pose Viewer exports."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from backend.models.project_manifest import ManifestRecord
from backend.models.project_scenes import PoseSceneBinding

ExportKind = Literal["coordinates", "viewport", "frames"]
EXPORT_NAMES: dict[str, tuple[str, str, str]] = {
    "coordinates": ("Viewer coordinates", "zip", "application/zip"),
    "viewport": ("Viewport PNG", "png", "image/png"),
    "frames": ("Viewer timeline frames", "zip", "application/zip"),
}


class ViewerExport(ManifestRecord):
    export_id: UUID
    kind: ExportKind
    binding: PoseSceneBinding
    artifact_path: str
    created_at: datetime
