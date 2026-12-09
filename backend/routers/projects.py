"""
Project Management — persists named projects with workspace paths,
compound lists, and notes to JSON files in workspace/projects/.
"""

import os
import json
import uuid
from datetime import datetime
from hashlib import sha256
from pathlib import Path
import re
from tempfile import NamedTemporaryFile, TemporaryDirectory, TemporaryFile
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from backend.models.schemas import PrepareReceptorRequest, Project
from backend.routers.prepare import analyze_local_pdb, clean_local_pdb, prepare_local_pdb
from backend.models.project_manifest import ContactAnnotation, FlexibleResidue, ReceptorBondLock
from backend.models.project_scenes import SceneList
from backend.models.project_viewer_exports import EXPORT_NAMES, ExportKind
from backend.config import WORKSPACE_DIR
from backend.services.project_bundle import (
    MAX_FILE, MAX_MANIFEST, MAX_TOTAL, BundleConflict, BundleError, BundleMissing, LibraryReceptorPreparation,
    LibraryReceptorEdit, LibraryReceptorTransform, LigandFlexibilityProfile, PortableProject, PortableProjectStore, ReceptorCleaningOptions,
    ReceptorEditOptions, ReceptorTransformProfile,
)
from backend.services.project_docking import ProjectRunRequest, queue
from backend.services.project_engines import MAX_ENGINE_OUTPUT, project_engine, vina_tool_source
from backend.services.project_resources import AttemptResources, read_log_resources
from backend.services.project_flexible import flexible_receptor_bonds, prepare_flexible_receptor, sidechain_candidates
from backend.services.project_autogrid import identify_autogrid
from backend.services.project_contacts import render_contacts_csv, report_for
from backend.services.project_library import MAX_SDF_BYTES, add_missing_descriptors, import_sdf, import_structure, validate_structure_file
from backend.services.project_ligand_prep import prepare_library_ligand
from backend.services.project_providers import import_provider_batch
from backend.services.project_pose_files import complex_pdb, pose_attempt, review_coordinates, select_pose, verified_bytes, verified_poses
from backend.services.project_scenes import read_pose_scenes, save_pose_scenes
from backend.services.project_viewer_exports import MAX_VIEWER_EXPORT_BYTES, read_export, retain_export
from backend.services.plip_pose_input import project_plip_input
from backend.services.plip_report import PlipReportError
from backend.services.plip_runtime import PlipBusy, PlipExecutionError, PlipUnavailable, run_plip
from backend.services.project_plip_contacts import MAX_REFERENCE_BYTES, attach_plip_site_reference, plip_contacts_csv, plip_report_for
from backend.services.project_receptor_transform import run_receptor_transform, transform_capabilities
from backend.services.receptor_preprocess_worker import SUPPORTED_VERSIONS

router = APIRouter()

PROJECTS_DIR = os.path.join(WORKSPACE_DIR, "projects")
os.makedirs(PROJECTS_DIR, exist_ok=True)


def _project_path(project_id: str) -> str:
    """Return full path for a project JSON file."""
    return os.path.join(PROJECTS_DIR, f"{project_id}.json")


@router.get("/list")
async def list_projects():
    """List all saved projects."""
    projects: list[dict] = []
    for fname in sorted(os.listdir(PROJECTS_DIR)):
        if fname.endswith(".json"):
            try:
                with open(os.path.join(PROJECTS_DIR, fname), "r") as f:
                    p = json.load(f)
                    projects.append(p)
            except (json.JSONDecodeError, OSError):
                continue
    return {"projects": projects, "count": len(projects)}


@router.post("/save")
async def save_project(project: Project):
    """Create or overwrite a named project."""
    if not project.id:
        project.id = str(uuid.uuid4())[:8]
    project.updated = datetime.now().isoformat()
    if not project.created:
        project.created = project.updated

    data = project.model_dump()
    with open(_project_path(project.id), "w") as f:
        json.dump(data, f, indent=2)

    return {"status": "saved", "id": project.id}


@router.get("/load/{project_id}")
async def load_project(project_id: str):
    """Load a single project by ID."""
    path = _project_path(project_id)
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="Project not found")
    with open(path, "r") as f:
        return json.load(f)


@router.delete("/delete/{project_id}")
async def delete_project(project_id: str):
    """Delete a project by ID."""
    path = _project_path(project_id)
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="Project not found")
    os.remove(path)
    return {"status": "deleted", "id": project_id}


class PortableProjectName(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=160)


class PortableProjectCreate(PortableProjectName):
    legacy_id: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_-]{1,64}$")


def _portable_store() -> PortableProjectStore:
    return PortableProjectStore(Path(WORKSPACE_DIR))


def _bundle_http_error(error: BundleError) -> HTTPException:
    status = 404 if isinstance(error, BundleMissing) else 409 if isinstance(error, BundleConflict) else 422
    return HTTPException(status_code=status, detail=str(error))


@router.get("/portable")
def list_portable_projects():
    return {"projects": _portable_store().list()}


@router.post("/portable", status_code=201)
def create_portable_project(body: PortableProjectCreate) -> PortableProject:
    metadata = {}
    if body.legacy_id:
        path = Path(_project_path(body.legacy_id))
        if not path.is_file() or path.is_symlink() or path.resolve().parent != Path(PROJECTS_DIR).resolve():
            raise HTTPException(status_code=404, detail="Legacy project not found")
        with path.open(encoding="utf-8") as file:
            source = json.load(file)
        # Copy metadata only; legacy session data is global and may contain
        # arbitrary absolute file paths or credentials.
        metadata = {
            key: source.get(key) or "" for key in ("target_name", "pdb_id", "notes")
        }
        metadata["migrated_from"] = body.legacy_id
    try:
        return _portable_store().create(body.name, **metadata)
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc


@router.post("/portable/import", status_code=201)
async def import_portable_project(request: Request) -> PortableProject:
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/zip":
        raise HTTPException(status_code=415, detail="Select a Helix project archive")
    max_archive = MAX_TOTAL + MAX_MANIFEST + 64 * 1024 * 1024
    size = 0
    with TemporaryFile() as file:
        async for chunk in request.stream():
            size += len(chunk)
            if size > max_archive:
                raise HTTPException(status_code=413, detail="Project archive exceeds the size limit")
            await run_in_threadpool(file.write, chunk)
        await run_in_threadpool(file.seek, 0)
        try:
            return await run_in_threadpool(_portable_store().import_archive, file)
        except BundleError as exc:
            raise _bundle_http_error(exc) from exc


@router.get("/portable/{project_id}")
def read_portable_project(project_id: uuid.UUID) -> PortableProject:
    try:
        return _portable_store().read(project_id)
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc


@router.post("/portable/{project_id}/structures", status_code=201)
async def attach_portable_structure(project_id: uuid.UUID, role: Literal["receptor", "ligand"],
                                    name: str, request: Request) -> PortableProject:
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/octet-stream":
        raise HTTPException(status_code=415, detail="Select a local structure file")
    size = 0
    with TemporaryFile() as file:
        async for chunk in request.stream():
            size += len(chunk)
            if size > MAX_FILE:
                raise HTTPException(status_code=413, detail="Structure exceeds the size limit")
            await run_in_threadpool(file.write, chunk)
        await run_in_threadpool(file.seek, 0)
        try:
            return await run_in_threadpool(_portable_store().attach_structure, project_id, role, name, file)
        except BundleError as exc:
            raise _bundle_http_error(exc) from exc


async def _read_library_upload(request: Request) -> bytes:
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/octet-stream":
        raise HTTPException(status_code=415, detail="Select a local structure file")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > MAX_SDF_BYTES:
            raise HTTPException(status_code=413, detail="Structure file exceeds 24 MiB")
        raw.extend(chunk)
    return bytes(raw)


@router.post("/portable/{project_id}/library/sdf", status_code=201)
async def import_portable_sdf(project_id: uuid.UUID, request: Request,
                              name: str = Query(min_length=1, max_length=160),
                              naming_property: str = Query(default="", max_length=100)):
    raw = await _read_library_upload(request)
    try:
        return await run_in_threadpool(import_sdf, _portable_store(), project_id, name, raw, naming_property)
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc


@router.post("/portable/{project_id}/library/files", status_code=201)
async def import_portable_structure(project_id: uuid.UUID, role: Literal["receptor", "ligand"], request: Request,
                                    name: str = Query(min_length=1, max_length=160)):
    raw = await _read_library_upload(request)
    try:
        return await run_in_threadpool(import_structure, _portable_store(), project_id, role, name, raw)
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc


@router.post("/portable/{project_id}/library/descriptors")
def index_library_descriptors(project_id: uuid.UUID):
    try:
        project, updated = add_missing_descriptors(_portable_store(), project_id)
        return {"project": project, "updated": updated}
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc


class LibraryProviderBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: Literal["rcsb", "pubchem", "chembl"]
    identifiers: list[Annotated[str, Field(min_length=1, max_length=48)]] = Field(min_length=1, max_length=10)


@router.post("/portable/{project_id}/library/providers", status_code=201)
def import_library_provider(project_id: uuid.UUID, body: LibraryProviderBatch):
    try:
        return import_provider_batch(_portable_store(), project_id, body.provider, body.identifiers)
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc


class LibraryLigandPrepRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    generate_3d: bool = Field(default=False, strict=True)
    flexibility: LigandFlexibilityProfile = Field(default_factory=LigandFlexibilityProfile)


@router.post("/portable/{project_id}/library/{asset_id}/prepare", status_code=201)
def prepare_project_ligand(project_id: uuid.UUID, asset_id: uuid.UUID, body: LibraryLigandPrepRequest):
    try:
        project, preparation = prepare_library_ligand(_portable_store(), project_id, asset_id, body.generate_3d, body.flexibility)
        return {"project": project, "preparation": preparation}
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc


class LibraryVisibility(BaseModel):
    model_config = ConfigDict(extra="forbid")
    archived: bool = Field(strict=True)


def _library_item(project: PortableProject, asset_id: uuid.UUID):
    return next((item for item in project.artifacts if item.role in {"receptor", "ligand"}
                 and Path(item.path).stem == asset_id.hex), None)


def _project_receptor_source(store, project_id, asset_id):
    project = store.read(project_id)
    item = _library_item(project, asset_id)
    if item is None or item.role != "receptor" or not item.path.endswith(".pdb"):
        raise BundleMissing("Choose a raw PDB receptor from this project")
    if item.path in project.archived_structure_paths:
        raise BundleConflict("Restore this receptor before preparing it")
    data = verified_bytes(store, project, item.path, role="receptor")
    validate_structure_file(data, ".pdb", "receptor")
    return item, data


@router.get("/portable/{project_id}/library/{asset_id}/receptor-analysis")
def analyze_project_receptor(project_id: uuid.UUID, asset_id: uuid.UUID):
    try:
        item, data = _project_receptor_source(_portable_store(), project_id, asset_id)
        with TemporaryDirectory(prefix="helix-receptor-") as scratch:
            source = Path(scratch) / "source.pdb"
            source.write_bytes(data)
            analysis = analyze_local_pdb(str(source))
        analysis.pop("pdb_path")
        return {"label": item.label, **analysis, "flexible_residue_candidates": sidechain_candidates(data)}
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc


class FlexibleReceptorSelection(ReceptorCleaningOptions):
    flexible_residues: tuple[FlexibleResidue, ...] = Field(default=(), max_length=8)

    def cleaning(self) -> ReceptorCleaningOptions:
        return ReceptorCleaningOptions.model_validate(self.model_dump(include=set(ReceptorCleaningOptions.model_fields)))

    def selected_residues(self) -> tuple[str, ...]:
        if len(set(self.flexible_residues)) != len(self.flexible_residues):
            raise BundleError("Select each flexible residue only once")
        return self.flexible_residues


class ProjectReceptorPreparation(FlexibleReceptorSelection):
    bond_locks: tuple[ReceptorBondLock, ...] = Field(default=(), max_length=64)


@router.post("/portable/{project_id}/library/{asset_id}/flexible-bonds")
def preview_project_flexible_bonds(project_id: uuid.UUID, asset_id: uuid.UUID, options: FlexibleReceptorSelection):
    """Use the same cleaning and Meeko output as preparation without saving artifacts."""
    try:
        _, data = _project_receptor_source(_portable_store(), project_id, asset_id)
        residues = options.selected_residues()
        if not residues:
            raise BundleError("Select a flexible side chain before inspecting its rotatable bonds")
        with TemporaryDirectory(prefix="helix-receptor-bonds-") as scratch:
            source, clean = (Path(scratch) / name for name in ("source.pdb", "clean.pdb"))
            source.write_bytes(data)
            request = PrepareReceptorRequest(pdb_path=str(source), **options.cleaning().model_dump())
            clean_local_pdb(request, str(clean))
            return {"residues": flexible_receptor_bonds(clean.read_bytes(), residues)}
    except ImportError as exc:
        raise HTTPException(status_code=503, detail="Meeko receptor preparation is unavailable in this installation") from exc
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc


@router.post("/portable/{project_id}/library/{asset_id}/prepare-receptor", status_code=201)
def prepare_project_receptor(project_id: uuid.UUID, asset_id: uuid.UUID, options: ProjectReceptorPreparation):
    try:
        from meeko import __version__ as meeko_version

        store = _portable_store()
        item, data = _project_receptor_source(store, project_id, asset_id)
        residues = options.selected_residues()
        locks = tuple(sorted(options.bond_locks, key=lambda lock: (lock.residue, lock.atoms)))
        if len(set((lock.residue, lock.atoms) for lock in locks)) != len(locks):
            raise BundleError("Select each bond to lock only once")
        if any(lock.residue not in residues for lock in locks):
            raise BundleError("Bond locks must belong to selected flexible residues")
        cleaning = options.cleaning()
        with TemporaryDirectory(prefix="helix-receptor-") as scratch:
            source, clean, prepared = (Path(scratch) / name for name in ("source.pdb", "clean.pdb", "rigid.pdbqt"))
            source.write_bytes(data)
            try:
                request = PrepareReceptorRequest(pdb_path=str(source), **cleaning.model_dump())
                if residues:
                    cleaned = clean_local_pdb(request, str(clean))
                    result = {**cleaned, "prep_engine": "meeko", "message": "Prepared receptor with flexible side chains"}
                else:
                    result = prepare_local_pdb(request, str(clean), str(prepared)).model_dump(
                        exclude={"clean_pdb_path", "output_path"})
            except HTTPException as exc:
                detail = str(exc.detail) if exc.status_code == 400 else "Meeko receptor preparation failed. No project output was saved."
                raise BundleError(detail) from exc
            clean_bytes = clean.read_bytes()
            prepared_bytes, flex_bytes = prepare_flexible_receptor(clean_bytes, residues, locks) if residues else (prepared.read_bytes(), b"")
        validate_structure_file(clean_bytes, ".pdb", "receptor")
        validate_structure_file(prepared_bytes, ".pdbqt", "receptor")
        preparation = None

        def save(current, outputs):
            nonlocal preparation
            if item.path in current.archived_structure_paths:
                raise BundleConflict("The source receptor was archived during preparation")
            verified_bytes(store, current, item.path, role="receptor")
            clean_output, pdbqt, *sidechains = outputs
            if any(row.source_path == item.path and row.options == cleaning and row.meeko_version == meeko_version
                   and row.flexible_residues == residues and row.bond_locks == locks
                   for row in current.receptor_preparations):
                raise BundleConflict("This exact receptor preparation is already in Project Manager")
            preparation = LibraryReceptorPreparation(
                source_path=item.path, clean_path=clean_output.path, prepared_path=pdbqt.path,
                options=cleaning, meeko_version=meeko_version, warnings=tuple(result["warnings"]),
                flex_path=sidechains[0].path if sidechains else None, flexible_residues=residues, bond_locks=locks,
            )
            return {"receptor_preparations": (*current.receptor_preparations, preparation)}

        label = item.label[:135]
        outputs = (("structure_source", "pdb", clean_bytes), ("receptor", "pdbqt", prepared_bytes))
        labels = (f"{label} · cleaned PDB", f"{label} · Meeko.pdbqt")
        if residues:
            outputs += (("receptor_flex", "pdbqt", flex_bytes),)
            labels = (labels[0], f"{label} · flexible set.pdbqt", f"{label} · side chains")
            if locks:
                tag = f"{len(locks)} bond lock" + ("s" if len(locks) > 1 else "")
                labels = (labels[0], f"{label} · flexible set ({tag}).pdbqt", f"{label} · side chains ({tag})")
        store.update_history(project_id, save, outputs, labels=labels)
        return {"preparation": preparation, "result": result}
    except ImportError as exc:
        raise HTTPException(status_code=503, detail="Meeko receptor preparation is unavailable in this installation") from exc
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc


class ReceptorEditCommit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    options: ReceptorEditOptions
    preview_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


def _receptor_edit(store, project_id, asset_id, options):
    item, data = _project_receptor_source(store, project_id, asset_id)
    with TemporaryDirectory(prefix="helix-receptor-edit-") as scratch:
        source, clean = Path(scratch) / "source.pdb", Path(scratch) / "edit.pdb"
        source.write_bytes(data)
        request = PrepareReceptorRequest(pdb_path=str(source), keep_chain=options.keep_chain,
                                         remove_water=options.remove_water, remove_ligands=False, remove_ions=False)
        try:
            summary = clean_local_pdb(request, str(clean), edit=True, remove_hetero_codes=options.remove_hetero_codes,
                                      remove_explicit_hydrogens=options.remove_explicit_hydrogens)
        except HTTPException as exc:
            raise BundleError(str(exc.detail)) from exc
        output = clean.read_bytes()
    validate_structure_file(output, ".pdb", "receptor")
    if summary["models_detected"] > 1:
        raise BundleError("Independent editing requires a single-model PDB. No models were discarded.")
    sha = sha256(item.sha256.encode() + options.model_dump_json().encode() + output).hexdigest()
    return item, output, {**summary, "preview_sha256": sha}


@router.post("/portable/{project_id}/library/{asset_id}/receptor-edit/preview")
def preview_receptor_edit(project_id: uuid.UUID, asset_id: uuid.UUID, options: ReceptorEditOptions):
    try:
        return _receptor_edit(_portable_store(), project_id, asset_id, options)[2]
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc


@router.post("/portable/{project_id}/library/{asset_id}/receptor-edit", status_code=201)
def save_receptor_edit(project_id: uuid.UUID, asset_id: uuid.UUID, body: ReceptorEditCommit):
    try:
        store = _portable_store()
        item, output, preview = _receptor_edit(store, project_id, asset_id, body.options)
        if preview["preview_sha256"] != body.preview_sha256:
            raise BundleConflict("The edit has changed. Preview the current options before saving.")
        stats = preview["integrity"]
        if not stats["atom_delta"]:
            raise BundleError("No atoms would change. No edited copy was saved.")

        def save(current, artifacts):
            if item.path in current.archived_structure_paths:
                raise BundleConflict("The source receptor was archived during editing")
            verified_bytes(store, current, item.path, role="receptor")
            edited, = artifacts
            if any(row.source_path == item.path and row.options == body.options for row in current.receptor_edits):
                raise BundleConflict("This exact edit is already in the project library")
            return {"receptor_edits": (*current.receptor_edits, LibraryReceptorEdit(
                source_path=item.path, edited_path=edited.path, options=body.options,
                atom_delta=stats["atom_delta"], residue_delta=stats["residue_delta"],
            ))}

        label = f"{item.label.removesuffix('.pdb')[:144]} · edited.pdb"
        project = store.update_history(project_id, save, (("receptor", "pdb", output),), labels=(label,))
        return {"edit": project.receptor_edits[-1]}
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc


@router.get("/portable/{project_id}/library/{asset_id}/receptor-transforms")
def list_receptor_transforms(project_id: uuid.UUID, asset_id: uuid.UUID):
    try:
        project = _portable_store().read(project_id)
        item = _library_item(project, asset_id)
        if item is None or item.role != "receptor" or not item.path.endswith(".pdb"):
            raise BundleMissing("Choose a raw PDB receptor from this project")
        return {"available": transform_capabilities(), "outputs": [
            row for row in project.receptor_transforms if row.source_path == item.path
        ]}
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc


@router.post("/portable/{project_id}/library/{asset_id}/receptor-transforms", status_code=201)
def save_receptor_transform(project_id: uuid.UUID, asset_id: uuid.UUID, profile: ReceptorTransformProfile):
    method = profile.method
    if not transform_capabilities()[method]:
        raise HTTPException(status_code=503, detail="The pinned preprocessing runtime is unavailable. "
                            "Configure a separate local Python with HELIX_PREPROCESS_PYTHON and restart Helix Core.")
    try:
        store = _portable_store()
        item, data = _project_receptor_source(store, project_id, asset_id)
        tool_version = SUPPORTED_VERSIONS[method]
        engine_version = (SUPPORTED_VERSIONS["openmm"] if method == "pdbfixer"
                          else SUPPORTED_VERSIONS["propka"] if profile.propka else "")

        def ensure_new(project):
            if any(row.source_path == item.path and row.profile == profile and row.tool_version == tool_version
                   and row.engine_version == engine_version for row in project.receptor_transforms):
                raise BundleConflict("This exact preprocessing result is already saved.")

        ensure_new(store.read(project_id))
        with TemporaryDirectory(prefix="helix-receptor-transform-") as scratch:
            output, extension, arguments, count = run_receptor_transform(profile, data, scratch)

        def save(current, artifacts):
            if item.path in current.archived_structure_paths:
                raise BundleConflict("The source receptor was archived during preprocessing")
            verified_bytes(store, current, item.path, role="receptor")
            ensure_new(current)
            derived, = artifacts
            return {"receptor_transforms": (*current.receptor_transforms, LibraryReceptorTransform(
                source_path=item.path, output_path=derived.path, profile=profile,
                tool_version=tool_version, engine_version=engine_version,
                effective_arguments=tuple(arguments), output_atoms=count,
            ))}

        role = "receptor" if extension == "pdb" else "structure_source"
        name = "PDBFixer" if method == "pdbfixer" else "PDB2PQR"
        label = f"{item.label[:140]} · {name}.{extension}"
        project = store.update_history(project_id, save, ((role, extension, output),), labels=(label,))
        return project.receptor_transforms[-1]
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc


@router.get("/portable/{project_id}/library/{asset_id}/receptor-transforms/{output_id}")
def download_receptor_transform(project_id: uuid.UUID, asset_id: uuid.UUID, output_id: uuid.UUID):
    try:
        store = _portable_store()
        project = store.read(project_id)
        item = _library_item(project, asset_id)
        row = next((row for row in project.receptor_transforms
                    if item and row.source_path == item.path and Path(row.output_path).stem == output_id.hex), None)
        if row is None:
            raise BundleMissing("Receptor preprocessing output not found")
        extension = Path(row.output_path).suffix
        return Response(verified_bytes(store, project, row.output_path), media_type="application/octet-stream",
                        headers={"Content-Disposition": f'attachment; filename="preprocessed-receptor{extension}"',
                                 "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc


@router.put("/portable/{project_id}/library/{asset_id}/visibility")
def change_library_visibility(project_id: uuid.UUID, asset_id: uuid.UUID, body: LibraryVisibility) -> PortableProject:
    def change(project, _):
        item = _library_item(project, asset_id)
        if item is None:
            raise BundleMissing("Project library structure not found")
        others = tuple(path for path in project.archived_structure_paths if path != item.path)
        return {"archived_structure_paths": (*others, item.path) if body.archived else others}

    try:
        return _portable_store().update_history(project_id, change)
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc


@router.get("/portable/{project_id}/library/{asset_id}/preview")
def preview_library_structure(project_id: uuid.UUID, asset_id: uuid.UUID):
    try:
        store = _portable_store()
        project = store.read(project_id)
        item = _library_item(project, asset_id)
        if item is None:
            raise BundleMissing("Project library structure not found")
        if Path(item.path).suffix == ".sdf" and not any(
            row.artifact_path == item.path for row in project.library_sdf_records
        ):
            raise BundleError("Reimport this SDF with the record-aware importer before previewing individual molecules")
        data = verified_bytes(store, project, item.path, role=item.role)
        try:
            return Response(data.decode("utf-8"), media_type="text/plain",
                            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})
        except UnicodeError as exc:
            raise BundleError("Structure is not readable UTF-8 text") from exc
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc


@router.post("/portable/{project_id}/copy", status_code=201)
def copy_portable_project(project_id: uuid.UUID, body: PortableProjectName) -> PortableProject:
    try:
        return _portable_store().save_as(project_id, body.name)
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc


@router.get("/portable/{project_id}/archive")
def export_portable_project(project_id: uuid.UUID) -> FileResponse:
    store = _portable_store()
    try:
        project = store.read(project_id)
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc
    path = None
    try:
        with NamedTemporaryFile(prefix="helix-project-", suffix=".zip", delete=False) as file:
            path = Path(file.name)
            store.export(project_id, file)
    except (BundleError, OSError) as exc:
        if path:
            path.unlink(missing_ok=True)
        if isinstance(exc, BundleError):
            raise _bundle_http_error(exc) from exc
        raise HTTPException(status_code=500, detail="Could not create the project archive") from exc
    safe_name = re.sub(r"[^A-Za-z0-9_-]+", "-", project.name).strip("-")[:80] or "helix"
    return FileResponse(
        path, filename=f"{safe_name}.helixproject.zip", media_type="application/zip",
        headers={"Cache-Control": "no-store"},
        background=BackgroundTask(path.unlink, missing_ok=True),
    )


class QueueCapacity(BaseModel):
    model_config = ConfigDict(extra="forbid")
    concurrency: int = Field(default=1, strict=True, ge=1, le=32)


class QueueRetry(QueueCapacity):
    cpu_budget: int = Field(default=1, strict=True, ge=1)
    job_ids: tuple[uuid.UUID, ...] = Field(min_length=1, max_length=256)


@router.get("/portable/tools/docking-capabilities")
def docking_capabilities():
    adapter = project_engine("vina")
    status = dict(available=False, source=vina_tool_source(), version=None, vina_error=None,
                  vinardo_error=None, ad4_error=None, autogrid_version=None,
                  autodock_version=None, autodock_error=None, qvinaw_version=None, qvinaw_error=None)
    try:
        identity = adapter.identity()
    except BundleError as exc:
        status.update(vina_error=str(exc), vinardo_error=str(exc), ad4_error=str(exc))
    else:
        status.update(available=True, version=identity[2])
        for scoring, field in (("vinardo", "vinardo_error"), ("ad4", "ad4_error")):
            try:
                adapter.validate_scoring(scoring, identity)
            except BundleError as exc:
                status[field] = str(exc)
    try:
        status["autogrid_version"] = identify_autogrid()[2]
    except BundleError as exc:
        status["ad4_error"] = status["ad4_error"] or str(exc)
        status["autodock_error"] = str(exc)
    try:
        status["autodock_version"] = project_engine("autodock4").identity()[2]
    except BundleError as exc:
        status["autodock_error"] = status["autodock_error"] or str(exc)
    try:
        status["qvinaw_version"] = project_engine("qvinaw").identity()[2]
    except BundleError as exc:
        status["qvinaw_error"] = str(exc)
    return status


@router.post("/portable/{project_id}/runs", status_code=202)
async def start_project_run(project_id: uuid.UUID, request: ProjectRunRequest):
    try:
        return await queue.start(_portable_store(), project_id, request)
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc


@router.get("/portable/{project_id}/runs/{run_id}")
def read_project_run(project_id: uuid.UUID, run_id: uuid.UUID):
    try:
        project = _portable_store().read(project_id)
        run = next((row for row in project.runs if row.run_id == run_id), None)
        if run is None:
            raise BundleMissing("Project run not found")
        artifacts = {item.path: item.label or item.path for item in project.artifacts}
        jobs = {row.job_id for row in run.pairs}
        adapter = project_engine(run.profile.engine)
        return {
            "plan": run, "active": queue.active == (project_id, run_id),
            "attempts": [row for row in project.attempts if row.job_id in jobs],
            "structure_labels": {item.version_id: artifacts.get(item.artifact_path, str(item.version_id))
                                 for item in run.structures},
            "effective_configs": {grid.revision_id: adapter.config(run, grid).decode("ascii") for grid in run.grids},
            "resource_measurements": None,
        }
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc


@router.get("/portable/{project_id}/run-activity", include_in_schema=False)
def read_project_run_activity(project_id: uuid.UUID):
    try:
        project = _portable_store().read(project_id)
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc
    active = queue.active
    if active and active[0] == project_id:
        return {"status": "active", "run_id": str(active[1])}
    unfinished = {row.job_id for row in project.attempts if row.status in {"queued", "running"}}
    for run in reversed(project.runs):
        if any(pair.job_id in unfinished for pair in run.pairs):
            return {"status": "interrupted", "run_id": str(run.run_id)}
    return {"status": "idle", "run_id": None}


@router.post("/portable/{project_id}/runs/{run_id}/recover")
async def recover_project_run(project_id: uuid.UUID, run_id: uuid.UUID):
    try:
        return await queue.recover(_portable_store(), project_id, run_id)
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc


@router.post("/portable/{project_id}/runs/{run_id}/retry", status_code=202)
async def restart_project_pairs(project_id: uuid.UUID, run_id: uuid.UUID, body: QueueRetry):
    try:
        return await queue.retry(_portable_store(), project_id, run_id, body.job_ids, body.concurrency, body.cpu_budget)
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc


@router.post("/portable/{project_id}/runs/{run_id}/cancel", status_code=202)
async def cancel_project_pairs(project_id: uuid.UUID, run_id: uuid.UUID, job_id: uuid.UUID | None = None):
    try:
        await queue.cancel(project_id, run_id, job_id)
        return {"status": "cancellation_requested"}
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc


@router.post("/portable/{project_id}/runs/{run_id}/concurrency")
async def update_project_concurrency(project_id: uuid.UUID, run_id: uuid.UUID, body: QueueCapacity):
    try:
        await queue.set_concurrency(project_id, run_id, body.concurrency)
        return {"concurrency": body.concurrency}
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc


@router.get("/portable/{project_id}/attempts/{attempt_id}/poses/{ordinal}")
def read_project_pose(project_id: uuid.UUID, attempt_id: uuid.UUID, ordinal: int):
    try:
        store = _portable_store()
        project = store.read(project_id)
        _, data = select_pose(store, project, pose_attempt(project, attempt_id), ordinal)
        return Response(data, media_type="chemical/x-pdbqt", headers={"Cache-Control": "no-store"})
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc


@router.get("/portable/{project_id}/attempts/{attempt_id}/poses")
def all_project_attempt_poses(project_id: uuid.UUID, attempt_id: uuid.UUID):
    try:
        store = _portable_store()
        project = store.read(project_id)
        data = verified_poses(store, project, pose_attempt(project, attempt_id))
        return Response(data, media_type="chemical/x-pdbqt", headers={"Cache-Control": "no-store"})
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc


@router.get("/portable/{project_id}/attempts/{attempt_id}/poses/{ordinal}/complex")
def export_project_pose_complex(project_id: uuid.UUID, attempt_id: uuid.UUID, ordinal: int):
    try:
        store = _portable_store()
        project = store.read(project_id)
        attempt = pose_attempt(project, attempt_id)
        _, raw = select_pose(store, project, attempt, ordinal)
        prepared, ligand = review_coordinates(store, project, attempt, raw)
        return Response(complex_pdb(prepared, ligand), media_type="chemical/x-pdb", headers={"Cache-Control": "no-store"})
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc


@router.get("/portable/{project_id}/attempts/{attempt_id}/poses/{ordinal}/coordinates")
def read_project_pose_coordinates(project_id: uuid.UUID, attempt_id: uuid.UUID, ordinal: int):
    try:
        store = _portable_store()
        project = store.read(project_id)
        attempt = pose_attempt(project, attempt_id)
        _, raw = select_pose(store, project, attempt, ordinal)
        receptor, ligand = review_coordinates(store, project, attempt, raw)
        return {"receptor": receptor.decode("ascii"), "ligand": ligand.decode("ascii")}
    except UnicodeError as exc:
        raise HTTPException(status_code=422, detail="The stored coordinates are not ASCII PDBQT") from exc
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc


@router.get("/portable/{project_id}/attempts/{attempt_id}/poses/{ordinal}/scenes", include_in_schema=False)
def get_project_pose_scenes(project_id: uuid.UUID, attempt_id: uuid.UUID, ordinal: int, response: Response):
    try:
        store = _portable_store()
        response.headers["Cache-Control"] = "no-store"
        return read_pose_scenes(store, store.read(project_id), attempt_id, ordinal)
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc


@router.post("/portable/{project_id}/attempts/{attempt_id}/poses/{ordinal}/viewer-exports/{kind}",
             status_code=201, include_in_schema=False)
async def retain_viewer_export(project_id: uuid.UUID, attempt_id: uuid.UUID, ordinal: int, kind: ExportKind,
                               request: Request,
                               receptor: Annotated[str, Query(pattern=r"^[0-9a-f]{64}$")],
                               overlay: Annotated[str, Query(pattern=r"^[0-9a-f]{64}$")]):
    if request.headers.get("content-type", "").split(";")[0] != EXPORT_NAMES[kind][2]:
        raise HTTPException(status_code=415, detail="Unexpected media type for this Viewer export.")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_VIEWER_EXPORT_BYTES:
            raise HTTPException(status_code=413, detail="Viewer exports must not exceed 64 MiB.")
        data.extend(chunk)
    try:
        return await run_in_threadpool(retain_export, _portable_store(), project_id, attempt_id, ordinal,
                                       kind, receptor, overlay, bytes(data))
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail="Could not save the Viewer export to this project.") from exc


@router.get("/portable/{project_id}/viewer-exports/{export_id}", include_in_schema=False)
def download_viewer_export(project_id: uuid.UUID, export_id: uuid.UUID):
    try:
        data, filename, media_type = read_export(_portable_store(), project_id, export_id)
        return Response(data, media_type=media_type, headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                    "Content-Disposition": f'attachment; filename="{filename}"'})
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc


@router.put("/portable/{project_id}/attempts/{attempt_id}/poses/{ordinal}/scenes", include_in_schema=False)
def put_project_pose_scenes(project_id: uuid.UUID, attempt_id: uuid.UUID, ordinal: int, state: SceneList):
    try:
        return save_pose_scenes(_portable_store(), project_id, attempt_id, ordinal, state)
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc


@router.get("/portable/{project_id}/attempts/{attempt_id}/poses/{ordinal}/plip-input")
def read_plip_pose_input(project_id: uuid.UUID, attempt_id: uuid.UUID, ordinal: int):
    """Return a prepared input, not a claim that PLIP verified or assessed it."""
    try:
        store = _portable_store()
        project = store.read(project_id)
        payload = project_plip_input(store, project, pose_attempt(project, attempt_id), ordinal)
        return Response(payload.data, media_type="chemical/x-pdb", headers={
            "Cache-Control": "no-store",
            "X-Helix-Ligand-Site": payload.site,
            "X-Helix-Ligand-InchiKey": payload.inchikey,
            "X-Helix-Conformer-SHA256": payload.conformer_sha256,
            "X-Helix-Pose-SHA256": payload.pose_sha256,
            "X-Helix-PLIP-Input-SHA256": sha256(payload.data).hexdigest(),
        })
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc


@router.post("/portable/{project_id}/attempts/{attempt_id}/poses/{ordinal}/plip-contacts", include_in_schema=False)
def analyze_project_pose_plip(project_id: uuid.UUID, attempt_id: uuid.UUID, ordinal: int, response: Response):
    """Analyze or reopen a saved external report without changing built-in contacts."""
    try:
        store = _portable_store()
        project = store.read(project_id)
        response.headers["Cache-Control"] = "no-store"
        return plip_report_for(store, project, pose_attempt(project, attempt_id), ordinal, calculate=run_plip)
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc
    except PlipReportError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except PlipUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except PlipBusy as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except PlipExecutionError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/portable/{project_id}/attempts/{attempt_id}/poses/{ordinal}/plip-contacts", include_in_schema=False)
def read_saved_plip_contacts(project_id: uuid.UUID, attempt_id: uuid.UUID, ordinal: int, response: Response):
    try:
        store = _portable_store()
        project = store.read(project_id)
        response.headers["Cache-Control"] = "no-store"
        return plip_report_for(store, project, pose_attempt(project, attempt_id), ordinal)
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc
    except PlipReportError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/portable/{project_id}/attempts/{attempt_id}/poses/{ordinal}/plip-site-reference", include_in_schema=False)
async def add_plip_site_reference(project_id: uuid.UUID, attempt_id: uuid.UUID, ordinal: int,
                                  request: Request, response: Response):
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/octet-stream":
        raise HTTPException(status_code=415, detail="Select one local 3D SDF reference.")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > MAX_REFERENCE_BYTES:
            raise HTTPException(status_code=413, detail="The retained-site reference exceeds 512 KiB.")
        raw.extend(chunk)

    def attach():
        store = _portable_store()
        project = store.read(project_id)
        return attach_plip_site_reference(store, project, pose_attempt(project, attempt_id), ordinal, bytes(raw))

    try:
        response.headers["Cache-Control"] = "no-store"
        return await run_in_threadpool(attach)
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc
    except PlipReportError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/portable/{project_id}/attempts/{attempt_id}/poses/{ordinal}/contacts")
def analyze_project_pose(project_id: uuid.UUID, attempt_id: uuid.UUID, ordinal: int):
    try:
        store = _portable_store()
        project = store.read(project_id)
        return report_for(store, project, pose_attempt(project, attempt_id), ordinal, calculate=True)
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc


@router.get("/portable/{project_id}/attempts/{attempt_id}/poses/{ordinal}/contacts")
def saved_project_contacts(project_id: uuid.UUID, attempt_id: uuid.UUID, ordinal: int):
    try:
        store = _portable_store()
        project = store.read(project_id)
        return report_for(store, project, pose_attempt(project, attempt_id), ordinal, calculate=False)
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc


class ContactNote(BaseModel):
    model_config = ConfigDict(extra="forbid")
    site_id: uuid.UUID
    receptor_record: int = Field(ge=1, strict=True)
    note: str = Field(max_length=300)


@router.get("/portable/{project_id}/attempts/{attempt_id}/poses/{ordinal}/annotations")
def read_contact_annotations(project_id: uuid.UUID, attempt_id: uuid.UUID, ordinal: int):
    try:
        project = _portable_store().read(project_id)
        attempt = pose_attempt(project, attempt_id)
        if not 1 <= ordinal <= len(attempt.poses):
            raise BundleMissing("Pose not found")
        return [row for row in project.contact_annotations if row.pose == attempt.poses[ordinal - 1].key]
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc


@router.put("/portable/{project_id}/attempts/{attempt_id}/poses/{ordinal}/annotations")
def save_contact_annotation(project_id: uuid.UUID, attempt_id: uuid.UUID, ordinal: int, body: ContactNote):
    try:
        store = _portable_store()
        project = store.read(project_id)
        report = report_for(store, project, pose_attempt(project, attempt_id), ordinal, calculate=False)
        if not report:
            raise BundleMissing("Analyze this pose before annotating its contacts")
        site = next((row for row in report.sites if row.site_id == body.site_id), None)
        if site is None or all(row.receptor_record != body.receptor_record for row in site.contacts):
            raise BundleMissing("Residue contact not found for this pose and site")
        note = body.note.strip()

        def transform(current, _):
            rows = [row for row in current.contact_annotations if (row.pose, row.site_id, row.receptor_record)
                    != (report.pose, body.site_id, body.receptor_record)]
            if note:
                rows.append(ContactAnnotation(pose=report.pose, site_id=body.site_id, receptor_record=body.receptor_record, note=note))
            return {"contact_annotations": rows}

        updated = store.update_history(project_id, transform)
        return [row for row in updated.contact_annotations if row.pose == report.pose]
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc


@router.get("/portable/{project_id}/runs/{run_id}/contacts")
def export_project_contacts(project_id: uuid.UUID, run_id: uuid.UUID, scope: Literal["table", "site", "best", "all"],
                            attempt_id: uuid.UUID | None = None, ordinal: int | None = None,
                            site_id: uuid.UUID | None = None, kind: str | None = None):
    try:
        store = _portable_store()
        data = render_contacts_csv(store, store.read(project_id), run_id, scope, attempt_id, ordinal, site_id, kind)
        return Response(data, media_type="text/csv", headers={"Cache-Control": "no-store"})
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc


@router.get("/portable/{project_id}/runs/{run_id}/plip-contacts", include_in_schema=False)
def export_project_plip_contacts(project_id: uuid.UUID, run_id: uuid.UUID, scope: Literal["table", "site", "best", "all"],
                                 attempt_id: uuid.UUID | None = None, ordinal: int | None = None,
                                 site: str | None = None, kind: str | None = None):
    try:
        store = _portable_store()
        data = plip_contacts_csv(store, store.read(project_id), run_id, scope, attempt_id, ordinal, site, kind)
        return Response(data, media_type="text/csv", headers={"Cache-Control": "no-store"})
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc
    except PlipReportError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _attempt_record_bytes(project_id: uuid.UUID, attempt_id: uuid.UUID, kind: Literal["config", "log"]) -> bytes:
    store = _portable_store()
    project = store.read(project_id)
    attempt = next((row for row in project.attempts if row.attempt_id == attempt_id), None)
    path = None if attempt is None else attempt.config_path if kind == "config" else attempt.log_path
    if path is None:
        raise BundleMissing(f"Attempt {kind} not found")
    ref, file = store.read_artifact(project, path)
    if file.stat().st_size != ref.size_bytes or ref.size_bytes > MAX_ENGINE_OUTPUT:
        raise BundleError("Attempt record size changed")
    with file.open("rb") as stream:
        raw = stream.read(ref.size_bytes + 1)
    if len(raw) != ref.size_bytes or sha256(raw).hexdigest() != ref.sha256:
        raise BundleError("Attempt record checksum changed")
    return raw


@router.get("/portable/{project_id}/attempts/{attempt_id}/resources", response_model=AttemptResources)
def read_project_attempt_resources(project_id: uuid.UUID, attempt_id: uuid.UUID, response: Response):
    try:
        result = read_log_resources(_attempt_record_bytes(project_id, attempt_id, "log"))
        response.headers["Cache-Control"] = "no-store"
        return result
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc


@router.get("/portable/{project_id}/attempts/{attempt_id}/{kind}")
def read_project_attempt_record(project_id: uuid.UUID, attempt_id: uuid.UUID, kind: Literal["config", "log"]):
    try:
        raw = _attempt_record_bytes(project_id, attempt_id, kind)
        return Response(
            raw.decode("utf-8", errors="replace"), media_type="text/plain",
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc


@router.get("/portable/{project_id}/structures/{version_id}")
def read_portable_structure(project_id: uuid.UUID, version_id: uuid.UUID):
    try:
        store = _portable_store()
        project = store.read(project_id)
        item, file = store.read_artifact(project, f"files/{version_id.hex}.pdbqt")
        if item.role not in {"receptor", "ligand"}:
            raise BundleMissing("Prepared structure not found")
        if file.stat().st_size != item.size_bytes or item.size_bytes > MAX_ENGINE_OUTPUT:
            raise BundleError("Structure is too large for the viewer or its size changed")
        raw = file.read_bytes()
        if sha256(raw).hexdigest() != item.sha256:
            raise BundleError("Structure checksum changed")
        return Response(raw, media_type="chemical/x-pdbqt", headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})
    except BundleError as exc:
        raise _bundle_http_error(exc) from exc
