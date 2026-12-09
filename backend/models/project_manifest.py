"""Versioned portable-project identities, independent of legacy workspace JSON."""

from __future__ import annotations

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, model_serializer, model_validator


class ManifestRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class StructureVersion(ManifestRecord):
    asset_id: UUID
    version_id: UUID
    role: Literal["receptor", "ligand"]
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size_bytes: Annotated[int, Field(strict=True, gt=0)]
    artifact_path: str | None = None


PositiveLength = Annotated[FiniteFloat, Field(gt=0)]


class PhysicalGrid(ManifestRecord):
    """Engine-neutral coordinates; sizes are edge lengths, not point counts."""

    center_angstrom: tuple[FiniteFloat, FiniteFloat, FiniteFloat]
    size_angstrom: tuple[PositiveLength, PositiveLength, PositiveLength]
    spacing_angstrom: PositiveLength | None = None


FlexibleResidue = Annotated[str, Field(pattern=r"^[A-Za-z0-9]?:-?\d{1,4}[A-Za-z]?$")]
ReceptorAtomName = Annotated[str, Field(pattern=r"^[A-Z0-9]{1,4}$")]


class ReceptorBondLock(ManifestRecord):
    residue: FlexibleResidue
    atoms: tuple[ReceptorAtomName, ReceptorAtomName]

    @model_validator(mode="after")
    def validate_atoms(self) -> Self:
        if self.atoms[0] >= self.atoms[1]:
            raise ValueError("Supply two distinct atom names in alphabetical order")
        return self


class FlexibleInput(ManifestRecord):
    artifact_path: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size_bytes: Annotated[int, Field(strict=True, gt=0)]


class GridRevision(ManifestRecord):
    revision_id: UUID
    receptor_version_id: UUID
    box: PhysicalGrid
    placement: Literal["whole_receptor", "residue", "manual"]
    flexible_input: FlexibleInput | None = None

    @model_serializer(mode="wrap")
    def serialize_grid(self, handler):
        result = handler(self)
        if self.flexible_input is None:
            result.pop("flexible_input", None)
        return result


class PairPlan(ManifestRecord):
    job_id: UUID
    receptor_version_id: UUID
    ligand_version_id: UUID
    grid_revision_id: UUID


class PoseKey(ManifestRecord):
    """Stable pose identity independent of rank, score, and source MODEL label."""

    attempt_id: UUID
    source_ordinal: Annotated[int, Field(strict=True, ge=1)]


class PoseRecord(ManifestRecord):
    key: PoseKey
    model_serial: int
    score_kcal_mol: FiniteFloat
    rmsd_lower_angstrom: FiniteFloat | None
    rmsd_upper_angstrom: FiniteFloat | None
    native_run: Annotated[int, Field(ge=1)] | None = None
    byte_start: Annotated[int, Field(ge=0)]
    byte_end: Annotated[int, Field(gt=0)]

    @model_validator(mode="after")
    def validate_range(self) -> Self:
        if self.byte_end <= self.byte_start:
            raise ValueError("Invalid pose byte range")
        if any((self.native_run is None) != (value is not None)
               for value in (self.rmsd_lower_angstrom, self.rmsd_upper_angstrom)):
            raise ValueError("Pose metrics must match the originating engine")
        return self

    @model_serializer(mode="wrap")
    def serialize_pose(self, handler):
        values = handler(self)
        if self.native_run is None:
            values.pop("native_run", None)
        return values


class ContactReportRef(ManifestRecord):
    pose: PoseKey
    receptor_version_id: UUID
    artifact_path: str
    method: Literal["helix-distance-v1", "external-plip-local"]


class ContactAnnotation(ManifestRecord):
    pose: PoseKey
    site_id: UUID
    receptor_record: Annotated[int, Field(ge=1)]
    note: str = Field(min_length=1, max_length=300)


class PairAttempt(ManifestRecord):
    attempt_id: UUID
    job_id: UUID
    ordinal: Annotated[int, Field(ge=1)]
    status: Literal["queued", "running", "succeeded", "failed", "cancelled", "interrupted"]
    wall_seconds: Annotated[FiniteFloat, Field(ge=0)] | None = None
    error: str | None = Field(default=None, max_length=500)
    config_path: str | None = None
    log_path: str | None = None
    poses_path: str | None = None
    poses: tuple[PoseRecord, ...] = ()

    @model_validator(mode="after")
    def validate_poses(self) -> Self:
        if self.status == "succeeded" and not (self.poses_path and self.config_path and self.log_path and self.poses):
            raise ValueError("Successful attempts need a config, log, and indexed pose output")
        if self.status != "succeeded" and self.poses:
            raise ValueError("Incomplete attempts cannot advertise reviewable poses")
        peak = 0
        for ordinal, pose in enumerate(self.poses, 1):
            if pose.key != PoseKey(attempt_id=self.attempt_id, source_ordinal=ordinal) or pose.byte_start < peak:
                raise ValueError("Invalid pose identity or overlapping poses")
            peak = pose.byte_end
        return self


VinaScoring = Literal["vina", "vinardo", "ad4"]


class AutoGridIdentity(ManifestRecord):
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    version: Literal["AutoGrid 4.2.6"]


class VinaProfile(ManifestRecord):
    """Effective settings for the first supported engine; never use ambient defaults on retry."""

    engine: Literal["vina"] = "vina"
    executable_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    executable_version: str = Field(min_length=1, max_length=160)
    scoring: VinaScoring = "vina"
    autogrid: AutoGridIdentity | None = None
    seed: Annotated[int, Field(strict=True, ge=1, le=2147483647)]
    exhaustiveness: Annotated[int, Field(strict=True, ge=1, le=128)]
    cpu_per_pair: Annotated[int, Field(strict=True, ge=1)]
    modes: Annotated[int, Field(strict=True, ge=1)]

    @model_validator(mode="after")
    def validate_profile(self) -> Self:
        if (self.scoring == "ad4") != (self.autogrid is not None):
            raise ValueError("Only AD4 maps require an AutoGrid identity")
        return self

    @model_serializer(mode="wrap")
    def serialize_profile(self, handler):
        values = handler(self)
        # Older readers forbid unknown keys; keep ordinary Vina profiles unchanged.
        if self.autogrid is None:
            values.pop("autogrid", None)
        return values


AutoDockSearch = Literal["lga", "ga", "local", "annealing"]

AnnealingAngle = Annotated[FiniteFloat, Field(strict=True, ge=0.01, le=180)]
AnnealingReduction = Annotated[FiniteFloat, Field(strict=True, ge=0.01, le=1)]


class AutoDockAnnealingMoves(ManifestRecord):
    translation_angstrom: Annotated[FiniteFloat, Field(strict=True, ge=0.01, le=10)] = 0.2
    rotation_degrees: AnnealingAngle = 5.0
    torsion_degrees: AnnealingAngle = 5.0
    translation_factor: AnnealingReduction = 1.0
    rotation_factor: AnnealingReduction = 1.0
    torsion_factor: AnnealingReduction = 1.0


class AutoDockAnnealingInitialization(ManifestRecord):
    max_initial_energy_kcal_mol: Annotated[FiniteFloat, Field(strict=True, ge=0, le=1000)] = 0.0
    max_attempts: Annotated[int, Field(strict=True, ge=1, le=10000)] = 10000


class AutoDockAnnealingOptions(ManifestRecord):
    cycles: Annotated[int, Field(strict=True, ge=1, le=100)] = 20
    accepted_steps: Annotated[int, Field(strict=True, ge=1, le=30000)] = 1000
    rejected_steps: Annotated[int, Field(strict=True, ge=1, le=30000)] = 1000
    initial_rt_cal_per_mol: Annotated[FiniteFloat, Field(strict=True, ge=0.01, le=10000)] = 100.0
    schedule: Literal["linear", "geometric"] = "linear"
    cooling_factor: Annotated[FiniteFloat, Field(strict=True, ge=0.01, le=0.9999)] | None = None
    state_selection: Literal["minimum", "last"] = "minimum"
    moves: AutoDockAnnealingMoves | None = None
    initialization: AutoDockAnnealingInitialization | None = None

    @model_validator(mode="after")
    def validate_schedule(self) -> Self:
        if (self.schedule == "geometric") != (self.cooling_factor is not None):
            raise ValueError("Only geometric annealing requires a cooling factor")
        return self

    @model_serializer(mode="wrap")
    def serialize_options(self, handler):
        result = handler(self)
        if self.moves is None:
            result.pop("moves", None)
        if self.initialization is None:
            result.pop("initialization", None)
        return result


class QuickVinaProfile(ManifestRecord):
    """QuickVina-W has a Vina-format pose file but no selectable scoring key."""

    engine: Literal["qvinaw"] = "qvinaw"
    scoring: Literal["qvinaw"] = "qvinaw"
    executable_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    executable_version: str = Field(pattern=r"^QuickVina-W 1\.1(?: |$)", max_length=160)
    seed: Annotated[int, Field(strict=True, ge=1, le=2147483647)]
    exhaustiveness: Annotated[int, Field(strict=True, ge=1, le=128)]
    cpu_per_pair: Annotated[int, Field(strict=True, ge=1)]
    modes: Annotated[int, Field(strict=True, ge=1, le=50)]
    energy_range: Annotated[FiniteFloat, Field(ge=0, le=100)] = 3.0

    @property
    def autogrid(self) -> None:
        return None


class AutoDockProfile(ManifestRecord):
    engine: Literal["autodock4"] = "autodock4"
    scoring: Literal["autodock4"] = "autodock4"
    executable_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    executable_version: Literal["AutoDock 4.2.6"]
    autogrid: AutoGridIdentity
    search: AutoDockSearch
    population: Annotated[int, Field(strict=True, ge=2, le=300)] = 150
    evaluations: Annotated[int, Field(strict=True, ge=250, le=10_000_000)]
    seed: Annotated[int, Field(strict=True, ge=1, le=2147483647)]
    modes: Annotated[int, Field(strict=True, ge=1, le=50)]
    cpu_per_pair: Literal[1] = 1
    annealing: AutoDockAnnealingOptions | None = None

    @model_validator(mode="after")
    def validate_search(self) -> Self:
        if (self.search == "annealing") != (self.annealing is not None):
            raise ValueError("Simulated annealing settings apply only to the simulated annealing search")
        return self

    @model_serializer(mode="wrap")
    def serialize_profile(self, handler):
        values = handler(self)
        if self.annealing is None:
            values.pop("annealing", None)
        return values


class RunPlan(ManifestRecord):
    """Immutable queued inputs; attempt records are appended separately."""

    schema_version: Literal[1] = 1
    project_id: UUID
    run_id: UUID
    profile: VinaProfile | AutoDockProfile | QuickVinaProfile
    structures: tuple[StructureVersion, ...] = Field(min_length=2)
    grids: tuple[GridRevision, ...] = Field(min_length=1)
    pairs: tuple[PairPlan, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_relationships(self) -> Self:
        structures = {record.version_id: record for record in self.structures}
        grids = {grid.revision_id: grid for grid in self.grids}
        if len(structures) != len(self.structures):
            raise ValueError("Duplicate asset version ID")
        if len(grids) != len(self.grids):
            raise ValueError("Duplicate grid revision ID")
        roles: dict[UUID, str] = {}
        for record in self.structures:
            if roles.setdefault(record.asset_id, record.role) != record.role:
                raise ValueError("An asset cannot change molecular role across versions")
        for grid in self.grids:
            if grid.flexible_input is not None and (self.profile.engine != "vina" or self.profile.scoring != "vina"):
                raise ValueError("Flexible receptors currently require the default Vina profile")
            if (self.profile.autogrid is not None) != (grid.box.spacing_angstrom is not None):
                raise ValueError("Explicit spacing belongs only to an AD4 maps grid")
            receptor = structures.get(grid.receptor_version_id)
            if receptor is None or receptor.role != "receptor":
                raise ValueError("Grid must reference a receptor asset version in the run")
        seen_jobs: set[UUID] = set()
        seen_pairs: set[tuple[UUID, UUID]] = set()
        for pair in self.pairs:
            if pair.job_id in seen_jobs:
                raise ValueError("Duplicate job ID")
            key = (pair.receptor_version_id, pair.ligand_version_id)
            if key in seen_pairs:
                raise ValueError("Pair is already scheduled in this run")
            grid = grids.get(pair.grid_revision_id)
            if grid is None or grid.receptor_version_id != pair.receptor_version_id:
                raise ValueError("Pair grid does not match the exact receptor version")
            ligand = structures.get(pair.ligand_version_id)
            if ligand is None or ligand.role != "ligand":
                raise ValueError("Pair must reference a ligand asset version in the run")
            seen_jobs.add(pair.job_id)
            seen_pairs.add(key)
        return self
