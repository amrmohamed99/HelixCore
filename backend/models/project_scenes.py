"""Portable, bounded pose scene state; never persist Mol* refs or transforms."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, model_validator

from backend.models.project_manifest import ManifestRecord, PoseKey

Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Number = Annotated[float, Field(allow_inf_nan=False, ge=-1e7, le=1e7, strict=True)]
Vector = tuple[Number, Number, Number]
Repr = Literal["cartoon", "ball-and-stick", "spacefill", "surface", "atoms"]


class SceneCamera(ManifestRecord):
    position: Vector
    target: Vector
    up: Vector
    radius: Annotated[Number, Field(ge=0)]
    radiusMax: Annotated[Number, Field(gt=0)]
    fov: Annotated[Number, Field(gt=0, lt=3.142)]
    mode: Literal["perspective", "orthographic"]
    fog: Annotated[Number, Field(ge=0, le=100)]
    clipFar: Annotated[bool, Field(strict=True)]
    minNear: Annotated[Number, Field(ge=0)]
    minFar: Annotated[Number, Field(ge=0)]

    @model_validator(mode="after")
    def nondegenerate_camera(self):
        direction = tuple(a - b for a, b in zip(self.position, self.target, strict=True))
        x, y, z = direction
        a, b, c = self.up
        if max(abs(y*c-z*b), abs(z*a-x*c), abs(x*b-y*a)) < 1e-8:
            raise ValueError("Scene camera orientation is degenerate")
        return self


class PoseScene(ManifestRecord):
    id: Annotated[int, Field(strict=True, ge=1, le=2**31-1)]
    name: Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[^\x00-\x1f\x7f]+$")]
    camera: SceneCamera
    tint: Literal["", "#d05a61", "#6386e9", "#36ae88", "#ba891c"]
    # Null means the original receptor/overlay presets, not global cartoon.
    representation: Repr | None


class PoseSceneBinding(ManifestRecord):
    run_id: UUID
    pair_id: UUID
    receptor_version_id: UUID
    ligand_version_id: UUID
    pose: PoseKey
    receptor_sha256: Digest
    overlay_sha256: Digest


class SceneList(ManifestRecord):
    binding: PoseSceneBinding
    revision: UUID | None
    scenes: tuple[PoseScene, ...] = Field(max_length=30)

    @model_validator(mode="after")
    def unique_entries(self):
        if (len({row.id for row in self.scenes}) != len(self.scenes)
            or len({row.name.strip().casefold() for row in self.scenes}) != len(self.scenes)
            or any(not row.name.strip() or row.name != row.name.strip() for row in self.scenes)):
            raise ValueError("Scene IDs and names must be unique, with nonempty trimmed names")
        return self


class StoredSceneList(SceneList):
    revision: UUID
