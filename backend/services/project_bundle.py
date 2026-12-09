"""Portable Helix projects. Zip members are data, never commands or host paths."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import RLock
from typing import Annotated, BinaryIO, Iterator, Literal, Self
from uuid import UUID, uuid4
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo
from zlib import error as DecompressionError

from pydantic import Field, FiniteFloat, ValidationError, model_serializer, model_validator

from backend.models.project_manifest import (
    AutoDockProfile, ContactAnnotation, ContactReportRef, FlexibleResidue, ManifestRecord, PairAttempt,
    ReceptorBondLock, RunPlan,
)
from backend.models.project_scenes import StoredSceneList
from backend.models.project_viewer_exports import EXPORT_NAMES, ViewerExport


MANIFEST = "manifest.json"
MAX_MANIFEST = 8 * 1024 * 1024
MAX_FILE = 512 * 1024 * 1024
MAX_TOTAL = 2 * 1024 * 1024 * 1024
MAX_FILES = 12_000
CHUNK = 1024 * 1024
ARTIFACT_PATH = re.compile(r"files/[0-9a-f]{32}\.(?:pdbqt|pdb|pqr|cif|sdf|mol2|txt|log|csv|json|png|zip)")
STRUCTURE_EXTENSIONS = {
    "receptor": frozenset({".pdb", ".pdbqt", ".cif", ".mol2"}),
    "ligand": frozenset({".pdb", ".pdbqt", ".cif", ".sdf", ".mol2"}),
}
_manifest_write_lock = RLock()


class BundleError(ValueError):
    """Invalid archive, data, or local project integrity."""


class BundleConflict(BundleError):
    """A project with this identity already exists in the destination."""


class BundleMissing(BundleError):
    """A portable project is not installed in the active workspace."""


class ProjectArtifact(ManifestRecord):
    path: str
    role: Literal["receptor", "ligand", "grid", "config", "log", "poses", "contacts", "export", "structure_source", "receptor_flex"]
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size_bytes: Annotated[int, Field(strict=True, gt=0, le=MAX_FILE)]
    label: str = Field(default="", max_length=160)


class LibraryDescriptors(ManifestRecord):
    rdkit_version: str = Field(min_length=1, max_length=40)
    molecular_weight_da: Annotated[FiniteFloat, Field(gt=0)]
    logp: FiniteFloat
    tpsa_angstrom2: Annotated[FiniteFloat, Field(ge=0)]
    donors: Annotated[int, Field(ge=0)]
    acceptors: Annotated[int, Field(ge=0)]
    rotatable_bonds: Annotated[int, Field(ge=0)]


class LibrarySdfRecord(ManifestRecord):
    artifact_path: str
    source_path: str
    source_ordinal: Annotated[int, Field(ge=1)]
    mol_block_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    descriptors: LibraryDescriptors | None = None


LigandAtomNumber = Annotated[int, Field(strict=True, ge=1, le=512)]
LigandAtomPair = tuple[LigandAtomNumber, LigandAtomNumber]


class LigandTorsionRule(ManifestRecord):
    smarts: str = Field(min_length=1, max_length=128)
    pair: LigandAtomPair


class LigandFlexibilityProfile(ManifestRecord):
    flexible_amides: bool = Field(default=False, strict=True)
    rigid_macrocycles: bool = Field(default=False, strict=True)
    ring_cut: LigandAtomPair | None = None
    locked_torsion: LigandTorsionRule | None = None


class LibraryLigandPreparation(ManifestRecord):
    source_path: str
    prepared_path: str
    conformer_path: str
    coordinate_mode: Literal["source-3d", "etkdg-v3-seed42"]
    rdkit_version: str = Field(min_length=1, max_length=40)
    meeko_version: str = Field(min_length=1, max_length=40)
    source_heavy_atoms: Annotated[int, Field(gt=0, le=512)]
    flexibility: LigandFlexibilityProfile | None = None
    emitted_branches: Annotated[int, Field(ge=0, le=512)] | None = None
    ring_cuts: tuple[LigandAtomPair, ...] = ()


class ReceptorCleaningOptions(ManifestRecord):
    keep_chain: str = Field(default="", max_length=1)
    remove_water: bool = Field(default=True, strict=True)
    remove_ligands: bool = Field(default=True, strict=True)
    remove_ions: bool = Field(default=True, strict=True)


class LibraryReceptorPreparation(ManifestRecord):
    source_path: str
    clean_path: str
    prepared_path: str
    options: ReceptorCleaningOptions
    meeko_version: str = Field(min_length=1, max_length=40)
    warnings: tuple[str, ...] = ()
    flex_path: str | None = None
    flexible_residues: tuple[FlexibleResidue, ...] = Field(default=(), max_length=8)
    bond_locks: tuple[ReceptorBondLock, ...] = Field(default=(), max_length=64)

    @model_validator(mode="after")
    def validate_bond_locks(self) -> Self:
        locks = [(lock.residue, lock.atoms) for lock in self.bond_locks]
        if locks != sorted(set(locks)) or any(residue not in self.flexible_residues for residue, _ in locks):
            raise ValueError("Bond locks must be distinct, ordered, and belong to selected flexible residues")
        return self

    @model_serializer(mode="wrap")
    def serialize_preparation(self, handler):
        result = handler(self)
        if self.flex_path is None:
            result.pop("flex_path", None)
            result.pop("flexible_residues", None)
        if not self.bond_locks:
            result.pop("bond_locks", None)
        return result


class LibraryProviderRecord(ManifestRecord):
    provider: Literal["rcsb", "pubchem", "chembl"]
    identifier: str = Field(min_length=1, max_length=48)
    url: str = Field(min_length=1, max_length=512)
    retrieved_at: datetime
    source_path: str
    artifact_path: str
    coordinates: Literal["archive", "provider-3d", "provider-2d"]


class ReceptorEditOptions(ManifestRecord):
    keep_chain: str = Field(default="", pattern=r"^[A-Za-z0-9]?$", max_length=1)
    remove_water: bool = Field(default=False, strict=True)
    remove_explicit_hydrogens: bool = Field(default=False, strict=True)
    remove_hetero_codes: tuple[Annotated[str, Field(pattern=r"^[A-Z0-9]{1,3}$")], ...] = Field(default=(), max_length=20)


class LibraryReceptorEdit(ManifestRecord):
    source_path: str
    edited_path: str
    options: ReceptorEditOptions
    atom_delta: Annotated[int, Field(gt=0)]
    residue_delta: Annotated[int, Field(ge=0)]


class PdbFixerProfile(ManifestRecord):
    method: Literal["pdbfixer"]
    replace_nonstandard: bool = True
    heterogens: Literal["keep", "water", "none"] = "none"
    add_heavy: bool = True
    add_hydrogens: bool = True
    ph: Annotated[FiniteFloat, Field(ge=0, le=14)] = 7.0


class Pdb2pqrProfile(ManifestRecord):
    method: Literal["pdb2pqr"]
    force_field: Literal["PARSE", "AMBER", "CHARMM", "TYL06", "PEOEPB", "SWANSON"] = "PARSE"
    propka: bool = True
    ph: Annotated[FiniteFloat, Field(ge=0, le=14)] = 7.0
    debump: bool = True
    optimize_hydrogens: bool = True
    drop_water: bool = True
    neutral_n: bool = False
    neutral_c: bool = False


ReceptorTransformProfile = Annotated[PdbFixerProfile | Pdb2pqrProfile, Field(discriminator="method")]


class LibraryReceptorTransform(ManifestRecord):
    source_path: str
    output_path: str
    profile: ReceptorTransformProfile
    tool_version: str = Field(min_length=1, max_length=40)
    engine_version: str = Field(default="", max_length=40)
    effective_arguments: tuple[str, ...] = Field(max_length=64)
    output_atoms: Annotated[int, Field(gt=0)]


class PlipSiteReference(ManifestRecord):
    receptor_path: str
    reference_path: str
    site: Annotated[str, Field(pattern=r"^[A-Z0-9]{1,3}:[A-Za-z0-9]?:-?[0-9]{1,4}$")]


class PortableProject(ManifestRecord):
    format: Literal["helixcore.project"] = "helixcore.project"
    version: Literal[1] = 1
    project_id: UUID
    copied_from: UUID | None = None
    migrated_from: str | None = Field(default=None, max_length=64)
    name: str = Field(min_length=1, max_length=160)
    target_name: str = Field(default="", max_length=160)
    pdb_id: str = Field(default="", max_length=16)
    notes: str = Field(default="", max_length=16_000)
    created_at: datetime
    artifacts: tuple[ProjectArtifact, ...] = Field(default=(), max_length=MAX_FILES)
    runs: tuple[RunPlan, ...] = ()
    attempts: tuple[PairAttempt, ...] = ()
    contact_reports: tuple[ContactReportRef, ...] = ()
    contact_annotations: tuple[ContactAnnotation, ...] = ()
    library_sdf_records: tuple[LibrarySdfRecord, ...] = ()
    archived_structure_paths: tuple[str, ...] = ()
    ligand_preparations: tuple[LibraryLigandPreparation, ...] = ()
    receptor_preparations: tuple[LibraryReceptorPreparation, ...] = ()
    provider_records: tuple[LibraryProviderRecord, ...] = ()
    receptor_edits: tuple[LibraryReceptorEdit, ...] = ()
    receptor_transforms: tuple[LibraryReceptorTransform, ...] = ()
    plip_site_references: tuple[PlipSiteReference, ...] = Field(default=(), max_length=64)
    pose_scenes: tuple[StoredSceneList, ...] = Field(default=(), max_length=256)
    viewer_exports: tuple[ViewerExport, ...] = Field(default=(), max_length=256)

    @model_serializer(mode="wrap")
    def omit_empty_plip_reference_list(self, handler):
        result = handler(self)
        if not self.plip_site_references:
            result.pop("plip_site_references", None)
        if not self.pose_scenes:
            result.pop("pose_scenes", None)
        if not self.viewer_exports:
            result.pop("viewer_exports", None)
        return result

    @model_validator(mode="after")
    def check_references(self) -> Self:
        names = set()
        structure_hashes = set()
        for item in self.artifacts:
            if not ARTIFACT_PATH.fullmatch(item.path) or item.path in names:
                raise ValueError("Invalid or duplicate project artifact path")
            names.add(item.path)
            if item.role in {"receptor", "ligand"}:
                structure_hashes.add((item.role, item.sha256, item.size_bytes))
        if sum(item.size_bytes for item in self.artifacts) > MAX_TOTAL:
            raise ValueError("Project exceeds the artifact size limit")
        run_ids = set()
        job_ids = set()
        receptors_by_job = {}
        native_runs_by_job: dict[UUID, int] = {}
        artifacts_by_path = {item.path: item for item in self.artifacts}
        reference_sites = set()
        for row in self.plip_site_references:
            receptor = artifacts_by_path.get(row.receptor_path)
            reference = artifacts_by_path.get(row.reference_path)
            key = (row.receptor_path, row.site)
            if (not receptor or receptor.role != "receptor" or not receptor.path.endswith(".pdbqt")
                or not reference or reference.role != "structure_source" or not reference.path.endswith(".sdf")
                or key in reference_sites):
                raise ValueError("Invalid or duplicate retained-site reference")
            reference_sites.add(key)
        if len(set(self.archived_structure_paths)) != len(self.archived_structure_paths) or any(
            path not in artifacts_by_path or artifacts_by_path[path].role not in {"receptor", "ligand"}
            for path in self.archived_structure_paths
        ):
            raise ValueError("Archived library structures must reference unique receptor or ligand artifacts")
        library_paths = set()
        library_hashes = set()
        for record in self.library_sdf_records:
            original = artifacts_by_path.get(record.source_path)
            molecule = artifacts_by_path.get(record.artifact_path)
            if (
                not original or original.role != "structure_source" or not original.path.endswith(".sdf")
                or not molecule or molecule.role != "ligand" or not molecule.path.endswith(".sdf")
                or record.artifact_path in library_paths or record.mol_block_sha256 in library_hashes
            ):
                raise ValueError("Invalid or duplicate SDF library record")
            library_paths.add(record.artifact_path)
            library_hashes.add(record.mol_block_sha256)
        prepared_paths = set()
        for record in self.ligand_preparations:
            ligand = artifacts_by_path.get(record.prepared_path)
            coordinates = artifacts_by_path.get(record.conformer_path)
            if (record.source_path not in library_paths or not ligand or ligand.role != "ligand"
                or not ligand.path.endswith(".pdbqt") or not coordinates or coordinates.role != "structure_source"
                or not coordinates.path.endswith(".sdf") or record.prepared_path in prepared_paths):
                raise ValueError("Invalid library ligand preparation references")
            prepared_paths.add(record.prepared_path)
        clean_paths = set()
        flex_paths = {}
        flex_paths_seen = set()
        for record in self.receptor_preparations:
            source = artifacts_by_path.get(record.source_path)
            clean = artifacts_by_path.get(record.clean_path)
            receptor = artifacts_by_path.get(record.prepared_path)
            if (not source or source.role != "receptor" or not source.path.endswith(".pdb")
                or not clean or clean.role != "structure_source" or not clean.path.endswith(".pdb")
                or not receptor or receptor.role != "receptor" or not receptor.path.endswith(".pdbqt")
                or record.clean_path in clean_paths or record.prepared_path in prepared_paths):
                raise ValueError("Invalid or duplicate receptor preparation references")
            clean_paths.add(record.clean_path)
            prepared_paths.add(record.prepared_path)
            flexible = artifacts_by_path.get(record.flex_path)
            if (bool(record.flex_path) != bool(record.flexible_residues)
                or len(set(record.flexible_residues)) != len(record.flexible_residues)
                or (record.flex_path is not None and (not flexible or flexible.role != "receptor_flex"
                    or not flexible.path.endswith(".pdbqt") or flexible.path in flex_paths_seen))):
                raise ValueError("Invalid or duplicate flexible receptor preparation references")
            if flexible:
                flex_paths[record.prepared_path] = flexible
                flex_paths_seen.add(flexible.path)
        provider_keys = set()
        transform_outputs = set()
        for record in self.receptor_transforms:
            source, output = artifacts_by_path.get(record.source_path), artifacts_by_path.get(record.output_path)
            role, extension = ("receptor", ".pdb") if record.profile.method == "pdbfixer" else ("structure_source", ".pqr")
            if (not source or not output or source.role != "receptor" or not source.path.endswith(".pdb")
                or output.role != role or not output.path.endswith(extension) or source.path == output.path
                or record.output_path in transform_outputs):
                raise ValueError("Invalid receptor transformation references")
            transform_outputs.add(record.output_path)
        edit_paths = set()
        for record in self.receptor_edits:
            source = artifacts_by_path.get(record.source_path)
            edited = artifacts_by_path.get(record.edited_path)
            if (not source or not edited or source.role != "receptor" or edited.role != "receptor"
                or not source.path.endswith(".pdb") or not edited.path.endswith(".pdb")
                or source.path == edited.path or record.edited_path in edit_paths):
                raise ValueError("Invalid or duplicate receptor edit references")
            edit_paths.add(record.edited_path)
        for record in self.provider_records:
            source = artifacts_by_path.get(record.source_path)
            artifact = artifacts_by_path.get(record.artifact_path)
            if (not source or not artifact or (record.provider, record.identifier, record.source_path) in provider_keys
                or (record.provider == "rcsb" and (record.coordinates != "archive" or source != artifact
                    or artifact.role != "receptor" or not artifact.path.endswith((".pdb", ".cif"))))
                or (record.provider != "rcsb" and (record.artifact_path not in library_paths
                    or source.role != "structure_source" or not source.path.endswith(".sdf")
                    or record.coordinates != ("provider-3d" if record.provider == "pubchem" else "provider-2d")))):
                raise ValueError("Invalid or duplicate provider structure references")
            provider_keys.add((record.provider, record.identifier, record.source_path))
        for run in self.runs:
            if run.project_id != self.project_id or run.run_id in run_ids:
                raise ValueError("Invalid or duplicate run identity")
            run_ids.add(run.run_id)
            run_structures = {row.version_id: row for row in run.structures}
            for grid in run.grids:
                item = flex_paths.get(run_structures[grid.receptor_version_id].artifact_path)
                binding = grid.flexible_input
                if bool(item) != bool(binding) or (item and binding and
                    (item.path, item.sha256, item.size_bytes) != (binding.artifact_path, binding.sha256, binding.size_bytes)):
                    raise ValueError("Run flexible input does not match its exact prepared receptor")
            for pair in run.pairs:
                if pair.job_id in job_ids:
                    raise ValueError("Duplicate job identity in project history")
                job_ids.add(pair.job_id)
                receptors_by_job[pair.job_id] = pair.receptor_version_id
                if isinstance(run.profile, AutoDockProfile):
                    native_runs_by_job[pair.job_id] = run.profile.modes
            for structure in run.structures:
                if (structure.role, structure.sha256, structure.size_bytes) not in structure_hashes:
                    raise ValueError("Run references a missing or mismatched structure artifact")
                if structure.artifact_path is not None:
                    item = artifacts_by_path.get(structure.artifact_path)
                    if not item or (item.role, item.sha256, item.size_bytes) != (
                        structure.role, structure.sha256, structure.size_bytes,
                    ):
                        raise ValueError("Run references the wrong structure file")
        attempt_ids = set()
        counts: dict[UUID, int] = {}
        previous: dict[UUID, str] = {}
        for attempt in self.attempts:
            if attempt.job_id not in job_ids or attempt.attempt_id in attempt_ids:
                raise ValueError("Invalid attempt identity")
            attempt_ids.add(attempt.attempt_id)
            expected = counts.get(attempt.job_id, 0) + 1
            if attempt.ordinal != expected or (expected > 1 and previous[attempt.job_id] not in {"failed", "interrupted"}):
                raise ValueError("Invalid attempt order")
            counts[attempt.job_id], previous[attempt.job_id] = expected, attempt.status
            for role, path in (("config", attempt.config_path), ("log", attempt.log_path), ("poses", attempt.poses_path)):
                if path is not None and (path not in artifacts_by_path or artifacts_by_path[path].role != role):
                    raise ValueError("Attempt references the wrong output artifact")
            if attempt.poses and attempt.poses[-1].byte_end > artifacts_by_path[attempt.poses_path].size_bytes:
                raise ValueError("Pose range is outside the output file")
            native_count = native_runs_by_job.get(attempt.job_id)
            if native_count is not None and attempt.status == "succeeded":
                if (len(attempt.poses) != native_count
                    or {pose.native_run for pose in attempt.poses} != set(range(1, native_count + 1))
                    or any(pose.rmsd_lower_angstrom is not None or pose.rmsd_upper_angstrom is not None for pose in attempt.poses)):
                    raise ValueError("Standalone AutoDock4 poses do not match the saved search plan")
            elif any(pose.native_run is not None or pose.rmsd_lower_angstrom is None or pose.rmsd_upper_angstrom is None
                     for pose in attempt.poses):
                raise ValueError("Vina poses require RMSD bounds and cannot have AutoDock run numbers")
        attempt_by_id = {row.attempt_id: row for row in self.attempts}
        scene_poses = set()
        scene_pairs = {pair.job_id: (run.run_id, pair) for run in self.runs for pair in run.pairs} if self.pose_scenes or self.viewer_exports else {}
        for group in (*self.pose_scenes, *self.viewer_exports):
            binding = group.binding
            attempt = attempt_by_id.get(binding.pose.attempt_id)
            if (not attempt or binding.pose.source_ordinal > len(attempt.poses)
                or attempt.job_id != binding.pair_id):
                raise ValueError("Invalid Viewer pose reference")
            run_id, pair = scene_pairs[attempt.job_id]
            if (run_id != binding.run_id or pair.receptor_version_id != binding.receptor_version_id
                or pair.ligand_version_id != binding.ligand_version_id):
                raise ValueError("Viewer reference does not match its run and structure versions")
            if isinstance(group, StoredSceneList):
                if binding.pose in scene_poses:
                    raise ValueError("Duplicate Viewer scene pose")
                scene_poses.add(binding.pose)
        export_ids, export_paths = set(), set()
        for record in self.viewer_exports:
            item = artifacts_by_path.get(record.artifact_path)
            extension = EXPORT_NAMES[record.kind][1]
            if (not item or item.role != "export" or not item.path.endswith("." + extension)
                or record.export_id in export_ids or item.path in export_paths):
                raise ValueError("Invalid or duplicate Viewer export reference")
            export_ids.add(record.export_id)
            export_paths.add(item.path)
        if any(path.endswith(".zip") and path not in export_paths for path in artifacts_by_path):
            raise ValueError("ZIP artifacts must be explicitly referenced Viewer exports")
        reports_seen = set()
        for report in self.contact_reports:
            attempt = attempt_by_id.get(report.pose.attempt_id)
            item = artifacts_by_path.get(report.artifact_path)
            key = (report.pose, report.method)
            if (
                not attempt or report.pose.source_ordinal > len(attempt.poses)
                or receptors_by_job[attempt.job_id] != report.receptor_version_id
                or not item or item.role != "contacts" or key in reports_seen
            ):
                raise ValueError("Invalid or duplicate contact report reference")
            reports_seen.add(key)
        annotations_seen = set()
        for annotation in self.contact_annotations:
            key = (annotation.pose, annotation.site_id, annotation.receptor_record)
            if (annotation.pose, "helix-distance-v1") not in reports_seen or key in annotations_seen:
                raise ValueError("Invalid or duplicate contact annotation")
            annotations_seen.add(key)
        if not self.name.strip():
            raise ValueError("Project name is required")
        return self


def _manifest(raw: bytes) -> PortableProject:
    if len(raw) > MAX_MANIFEST:
        raise BundleError("Project manifest is too large")
    try:
        def unique(items: list[tuple[str, object]]) -> dict:
            result = dict(items)
            if len(result) != len(items):
                raise ValueError("Duplicate manifest key")
            return result

        data = json.loads(raw, object_pairs_hook=unique)
        if (
            not isinstance(data, dict) or data.get("format") != "helixcore.project"
            or type(data.get("version")) is not int or data["version"] != 1
        ):
            raise ValueError("Unknown format or version")
        return PortableProject.model_validate(data)
    except (ValueError, RecursionError) as exc:
        raise BundleError("Invalid or unsupported Helix project manifest") from exc


def _verify_stream(source: BinaryIO, artifact: ProjectArtifact, target: BinaryIO) -> None:
    digest = sha256()
    total = 0
    for chunk in iter(lambda: source.read(CHUNK), b""):
        total += len(chunk)
        if total > artifact.size_bytes:
            raise BundleError("Project artifact has an unexpected size")
        digest.update(chunk)
        target.write(chunk)
    if total != artifact.size_bytes or digest.hexdigest() != artifact.sha256:
        raise BundleError("Project artifact checksum or size did not match")


def _check_members(bundle: ZipFile) -> dict[str, ZipInfo]:
    members = bundle.infolist()
    if len(members) > MAX_FILES + 1:
        raise BundleError("Project archive contains too many files")
    found: dict[str, ZipInfo] = {}
    for entry in members:
        name = entry.filename
        mode = stat.S_IFMT(entry.external_attr >> 16)
        if (
            name != entry.orig_filename or (name != MANIFEST and not ARTIFACT_PATH.fullmatch(name))
            or entry.is_dir() or mode not in {0, stat.S_IFREG} or entry.flag_bits & 1
            or entry.compress_type not in {ZIP_STORED, ZIP_DEFLATED} or name in found
        ):
            raise BundleError("Project archive contains an unsupported, unsafe, or duplicate member")
        if entry.file_size > (MAX_MANIFEST if name == MANIFEST else MAX_FILE):
            raise BundleError("Project archive member exceeds the size limit")
        found[name] = entry
    if MANIFEST not in found:
        raise BundleError("Project archive is missing manifest.json")
    if sum(entry.file_size for entry in members) > MAX_TOTAL + MAX_MANIFEST:
        raise BundleError("Project archive exceeds the size limit")
    return found


class PortableProjectStore:
    def __init__(self, workspace: Path):
        self.root = workspace / "portable_projects"

    def _directory(self, project_id: UUID) -> Path:
        target = self.root / project_id.hex
        if target.is_symlink() or (target.exists() and target.resolve().parent != self.root.resolve()):
            raise BundleError("Project directory is not workspace-owned")
        return target

    def read(self, project_id: UUID) -> PortableProject:
        manifest = self._directory(project_id) / MANIFEST
        if not manifest.is_file():
            raise BundleMissing("Portable project not found")
        if manifest.is_symlink() or manifest.stat().st_size > MAX_MANIFEST:
            raise BundleError("Local project manifest is invalid")
        data = _manifest(manifest.read_bytes())
        if data.project_id != project_id:
            raise BundleError("Local project identity does not match its directory")
        return data

    def read_artifact(self, project: PortableProject, path: str) -> tuple[ProjectArtifact, Path]:
        item = next((record for record in project.artifacts if record.path == path), None)
        if item is None:
            raise BundleMissing("Project artifact not found")
        return item, self._local_file(self._directory(project.project_id), item)

    def update_history(self, project_id: UUID, transform, outputs: tuple[tuple[str, str, bytes], ...] = (), *,
                       labels: tuple[str, ...] | None = None) -> PortableProject:
        """Publish checked output artifacts and their references in one manifest replacement."""
        with _manifest_write_lock:
            current = self.read(project_id)
            directory = self._directory(project_id)
            files = directory / "files"
            if files.is_symlink() or files.resolve() != directory.resolve() / "files":
                raise BundleError("Project files directory is not workspace-owned")
            if labels is not None and len(labels) != len(outputs):
                raise BundleError("Project output labels do not match the output files")
            artifacts = [
                ProjectArtifact(
                    path=f"files/{uuid4().hex}.{extension}", role=role,
                    size_bytes=len(data), sha256=sha256(data).hexdigest(),
                    label=labels[index] if labels is not None else f"{role}.{extension}",
                )
                for index, (role, extension, data) in enumerate(outputs)
            ]
            updated = PortableProject.model_validate({
                **current.model_dump(), **transform(current, artifacts),
                "artifacts": (*current.artifacts, *artifacts),
            })
            raw = updated.model_dump_json().encode("utf-8")
            if len(raw) > MAX_MANIFEST:
                raise BundleError("Project manifest is too large")
            written = []
            temp = None
            try:
                for artifact, (_, _, data) in zip(artifacts, outputs, strict=True):
                    blob = directory / artifact.path
                    with blob.open("xb") as stream:
                        written.append(blob)
                        stream.write(data)
                with NamedTemporaryFile(dir=directory, prefix=".manifest-", delete=False) as stream:
                    temp = Path(stream.name)
                    stream.write(raw)
                os.replace(temp, directory / MANIFEST)
            except Exception:
                for blob in written:
                    blob.unlink(missing_ok=True)
                if temp:
                    temp.unlink(missing_ok=True)
                raise
            return updated

    def list(self) -> list[PortableProject]:
        if not self.root.exists():
            return []
        result = []
        for path in self.root.iterdir():
            if not re.fullmatch(r"[0-9a-f]{32}", path.name):
                continue
            try:
                result.append(self.read(UUID(hex=path.name)))
            except (BundleError, OSError):
                continue
        return sorted(result, key=lambda item: (item.name.casefold(), item.project_id))

    @contextmanager
    def _staging(self, project_id: UUID) -> Iterator[Path]:
        self.root.mkdir(parents=True, exist_ok=True)
        final = self._directory(project_id)
        if final.exists():
            raise BundleConflict("A portable project with this ID already exists")
        with TemporaryDirectory(prefix=".incoming-", dir=self.root) as temporary:
            directory = Path(temporary) / "project"
            directory.mkdir()
            (directory / "files").mkdir()
            yield directory
            # The source is a nonempty directory on the same volume. A completed
            # peer import is likewise nonempty, so rename cannot replace it.
            try:
                os.rename(directory, final)
            except OSError as exc:
                if final.exists():
                    raise BundleConflict("A portable project with this ID already exists") from exc
                raise

    @staticmethod
    def _write_manifest(directory: Path, project: PortableProject) -> None:
        raw = project.model_dump_json().encode("utf-8")
        if len(raw) > MAX_MANIFEST:
            raise BundleError("Project manifest is too large")
        (directory / MANIFEST).write_bytes(raw)

    @staticmethod
    def _local_file(directory: Path, artifact: ProjectArtifact) -> Path:
        file = directory / artifact.path
        if not file.is_file() or file.is_symlink() or file.resolve() != directory.resolve() / artifact.path:
            raise BundleError("A project artifact is missing or does not belong to this project")
        return file

    def create(self, name: str, *, target_name: str = "", pdb_id: str = "", notes: str = "",
               migrated_from: str | None = None) -> PortableProject:
        try:
            project = PortableProject(
                project_id=uuid4(), name=name.strip(), target_name=target_name,
                pdb_id=pdb_id, notes=notes, migrated_from=migrated_from, created_at=datetime.now(timezone.utc),
            )
        except ValidationError as exc:
            raise BundleError("Invalid portable project details") from exc
        with self._staging(project.project_id) as directory:
            self._write_manifest(directory, project)
        return project

    def attach_structure(self, project_id: UUID, role: Literal["receptor", "ligand"], name: str,
                         stream: BinaryIO) -> PortableProject:
        extension = Path(name).suffix.lower()
        if extension not in STRUCTURE_EXTENSIONS.get(role, ()):
            raise BundleError("Select a supported receptor or ligand structure file")
        # Only the basename label is persisted; the file is not resolved from this input.
        label = re.split(r"[/\\]", name)[-1].strip()
        if not label or len(label) > 160 or any(ord(char) < 32 for char in label):
            raise BundleError("Invalid structure filename")
        with _manifest_write_lock:
            project = self.read(project_id)
            if len(project.artifacts) >= MAX_FILES:
                raise BundleError("Project contains too many files")
            directory = self._directory(project_id)
            files = directory / "files"
            if files.is_symlink() or files.resolve() != directory.resolve() / "files":
                raise BundleError("Project files directory is not workspace-owned")
            artifact_path = f"files/{uuid4().hex}{extension}"
            data_path = directory / artifact_path
            manifest_temp: Path | None = None
            written = False
            try:
                file_hash = sha256()
                size = 0
                remaining = min(MAX_FILE, MAX_TOTAL - sum(item.size_bytes for item in project.artifacts))
                with data_path.open("xb") as target:
                    written = True
                    for chunk in iter(lambda: stream.read(CHUNK), b""):
                        size += len(chunk)
                        if size > remaining:
                            raise BundleError("Project exceeds the artifact size limit")
                        file_hash.update(chunk)
                        target.write(chunk)
                if not size:
                    raise BundleError("Structure file is empty")
                artifact = ProjectArtifact(
                    path=artifact_path, label=label, role=role, sha256=file_hash.hexdigest(), size_bytes=size,
                )
                project = project.model_copy(update={"artifacts": (*project.artifacts, artifact)})
                raw = project.model_dump_json().encode("utf-8")
                if len(raw) > MAX_MANIFEST:
                    raise BundleError("Project manifest is too large")
                with NamedTemporaryFile(dir=directory, prefix=".manifest-", delete=False) as temporary:
                    manifest_temp = Path(temporary.name)
                    temporary.write(raw)
                os.replace(manifest_temp, directory / MANIFEST)
                return project
            except Exception:
                if written:
                    data_path.unlink(missing_ok=True)
                if manifest_temp:
                    manifest_temp.unlink(missing_ok=True)
                raise

    def save_as(self, source_id: UUID, name: str) -> PortableProject:
        source = self.read(source_id)
        self._require_settled_history(source)
        project_id = uuid4()
        try:
            copy = PortableProject.model_validate({
                **source.model_dump(), "project_id": project_id, "copied_from": source_id,
                "created_at": datetime.now(timezone.utc), "name": name.strip(),
                "runs": [run.model_copy(update={"project_id": project_id}) for run in source.runs],
            })
        except ValidationError as exc:
            raise BundleError("Invalid project copy details") from exc
        with self._staging(project_id) as target:
            for item in source.artifacts:
                with self._local_file(self._directory(source_id), item).open("rb") as data:
                    with (target / item.path).open("xb") as output:
                        _verify_stream(data, item, output)
            self._write_manifest(target, copy)
        return copy

    def export(self, project_id: UUID, stream: BinaryIO) -> None:
        project = self.read(project_id)
        self._require_settled_history(project)
        directory = self._directory(project_id)
        with ZipFile(stream, "w", compression=ZIP_DEFLATED) as bundle:
            bundle.writestr(MANIFEST, project.model_dump_json())
            for item in project.artifacts:
                with self._local_file(directory, item).open("rb") as data, bundle.open(item.path, "w") as output:
                    _verify_stream(data, item, output)

    @staticmethod
    def _require_settled_history(project: PortableProject) -> None:
        if any(attempt.status in {"queued", "running"} for attempt in project.attempts):
            raise BundleConflict("Wait for the active run to finish or recover the interrupted run before copying or exporting")

    def import_archive(self, stream: BinaryIO) -> PortableProject:
        try:
            with ZipFile(stream, "r") as bundle:
                members = _check_members(bundle)
                project = _manifest(bundle.read(members[MANIFEST]))
                if set(members) != {MANIFEST, *(item.path for item in project.artifacts)}:
                    raise BundleError("Archive files do not match the project manifest")
                with self._staging(project.project_id) as directory:
                    for item in project.artifacts:
                        if members[item.path].file_size != item.size_bytes:
                            raise BundleError("Project artifact has an unexpected size")
                        with bundle.open(members[item.path]) as source, (directory / item.path).open("xb") as target:
                            _verify_stream(source, item, target)
                    self._write_manifest(directory, project)
            return project
        except (BadZipFile, DecompressionError, EOFError, NotImplementedError) as exc:
            raise BundleError("Cannot read this Helix project archive") from exc
