"""Project-backed Vina runs; the legacy folder-based docking path is unchanged."""

from __future__ import annotations

import asyncio
from hashlib import sha256
import logging
import os
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from time import monotonic
from typing import Literal, Self
from uuid import UUID, uuid4

from pydantic import Field, model_validator

from backend.config import find_vina
from backend.models.project_manifest import (
    AutoDockAnnealingOptions, AutoDockProfile, AutoDockSearch, AutoGridIdentity, FlexibleInput, GridRevision, ManifestRecord, PairAttempt, PairPlan, PhysicalGrid,
    QuickVinaProfile, RunPlan, StructureVersion, VinaProfile, VinaScoring,
)
from backend.services.project_bundle import BundleConflict, BundleError, BundleMissing, PortableProject, PortableProjectStore
from backend.services.job_manager import job_manager
from backend.services.project_engines import MAX_ENGINE_OUTPUT, EngineIdentity, executable_digest, project_engine
from backend.services.project_autogrid import grid_intervals, identify_autogrid
from backend.services.project_pose_files import verified_bytes
from backend.services.project_resources import log_with_resources
from backend.utils.pdbqt_utils import validate_ligand_pdbqt, validate_receptor_pdbqt


MAX_PAIRS = 256
logger = logging.getLogger(__name__)


class ReceptorSetup(ManifestRecord):
    artifact_path: str
    grid: PhysicalGrid
    placement: Literal["manual", "whole_receptor", "residue"] = "manual"


class AutoDockOptions(ManifestRecord):
    search: AutoDockSearch = "lga"
    evaluations: int = Field(default=250_000, strict=True, ge=250, le=10_000_000)
    population: int = Field(default=150, strict=True, ge=2, le=300)
    annealing: AutoDockAnnealingOptions | None = None

    @model_validator(mode="after")
    def validate_search(self) -> Self:
        if (self.search == "annealing") != (self.annealing is not None):
            raise ValueError("Simulated annealing settings apply only to the simulated annealing search")
        if self.annealing is not None and {"population", "evaluations"} & self.model_fields_set:
            raise ValueError("Genetic search settings do not apply to simulated annealing")
        return self


class ProjectRunRequest(ManifestRecord):
    receptors: tuple[ReceptorSetup, ...] = Field(min_length=1, max_length=MAX_PAIRS)
    ligands: tuple[str, ...] = Field(min_length=1, max_length=MAX_PAIRS)
    scoring: VinaScoring | Literal["autodock4", "qvinaw"] = "vina"
    autodock: AutoDockOptions | None = None
    energy_range: float | None = Field(default=None, ge=0, le=100, allow_inf_nan=False)
    seed: int = Field(default=42, strict=True, ge=1, le=2147483647)
    exhaustiveness: int = Field(default=8, strict=True, ge=1, le=128)
    cpu_per_pair: int = Field(default=1, strict=True, ge=1)
    concurrency: int = Field(default=1, strict=True, ge=1, le=32)
    cpu_budget: int = Field(default=1, strict=True, ge=1)
    modes: int = Field(default=9, strict=True, ge=1, le=50)


def engine_identity() -> EngineIdentity:
    return project_engine("vina").identity()


def engine_for_scoring(scoring: str) -> str:
    return scoring if scoring in {"autodock4", "qvinaw"} else "vina"


def identity_for_engine(engine: str) -> EngineIdentity:
    return engine_identity() if engine == "vina" else project_engine(engine).identity()


def validated_structure(store: PortableProjectStore, project: PortableProject, path: str,
                        role: str, expected: StructureVersion | None = None) -> tuple[StructureVersion, Path]:
    item, file = store.read_artifact(project, path)
    if item.role != role or file.suffix != ".pdbqt":
        raise BundleError(f"Select a prepared {role} PDBQT from this project")
    if file.stat().st_size != item.size_bytes:
        raise BundleError(f"Stored {role} size changed")
    digest = sha256()
    with file.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest() != item.sha256 or (expected and expected.sha256 != item.sha256):
        raise BundleError(f"Stored {role} checksum changed")
    try:
        validator = validate_receptor_pdbqt if role == "receptor" else validate_ligand_pdbqt
        validator(str(file))
    except (OSError, ValueError) as exc:
        raise BundleError(f"Invalid prepared {role} PDBQT: {exc}") from exc
    version = UUID(hex=file.stem)
    return StructureVersion(
        asset_id=version, version_id=version, role=role, artifact_path=path,
        sha256=item.sha256, size_bytes=item.size_bytes,
    ), file


def make_plan(store: PortableProjectStore, project_id: UUID, request: ProjectRunRequest,
              identity: EngineIdentity) -> RunPlan:
    count = len(request.receptors) * len(request.ligands)
    if count > MAX_PAIRS:
        raise BundleError(f"Select at most {MAX_PAIRS} receptor–ligand pairs per run")
    if request.cpu_budget > (os.cpu_count() or 1) or request.concurrency * request.cpu_per_pair > request.cpu_budget:
        raise BundleError("Concurrency × CPUs per pair must fit the total CPU budget and host capacity")
    if len(set(request.ligands)) != len(request.ligands) or len({item.artifact_path for item in request.receptors}) != len(request.receptors):
        raise BundleError("Select each receptor and ligand only once per run")
    standalone = request.scoring == "autodock4"
    if standalone != (request.autodock is not None) or (standalone and request.cpu_per_pair != 1):
        raise BundleError("Standalone AutoDock4 requires explicit search settings and exactly one CPU per pair")
    engine = engine_for_scoring(request.scoring)
    if request.energy_range is not None and engine != "qvinaw":
        raise BundleError("Energy range is currently editable only for QuickVina-W")
    adapter = project_engine(engine)
    adapter.validate_scoring(request.scoring, identity)
    for setup in request.receptors:
        if standalone or request.scoring == "ad4":
            grid_intervals(setup.grid)
        else:
            adapter.validate_grid(setup.grid)
    grid_tool = identify_autogrid() if standalone or request.scoring == "ad4" else None
    grid_identity = AutoGridIdentity(sha256=grid_tool[1], version=grid_tool[2]) if grid_tool else None
    project = store.read(project_id)
    if set(project.archived_structure_paths).intersection(
        [*(item.artifact_path for item in request.receptors), *request.ligands]
    ):
        raise BundleConflict("Restore archived structures before using them in a new run")
    receptors = [validated_structure(store, project, item.artifact_path, "receptor")[0] for item in request.receptors]
    ligands = [validated_structure(store, project, path, "ligand")[0] for path in request.ligands]
    flexible_paths = {row.prepared_path: row.flex_path for row in project.receptor_preparations if row.flex_path}
    if request.scoring != "vina" and any(row.artifact_path in flexible_paths for row in receptors):
        raise BundleError("Flexible receptors currently require the default Vina profile")
    grids = []
    for receptor, setup in zip(receptors, request.receptors, strict=True):
        binding = None
        if flex_path := flexible_paths.get(receptor.artifact_path):
            item, _ = store.read_artifact(project, flex_path)
            raw = verified_bytes(store, project, flex_path, role="receptor_flex")
            binding = FlexibleInput(artifact_path=flex_path, sha256=sha256(raw).hexdigest(), size_bytes=item.size_bytes)
        grids.append(GridRevision(revision_id=uuid4(), receptor_version_id=receptor.version_id,
                                  box=setup.grid, placement=setup.placement, flexible_input=binding))
    engine_settings = dict(executable_sha256=identity[1], executable_version=identity[2],
                           seed=request.seed, modes=request.modes, cpu_per_pair=request.cpu_per_pair)
    if standalone and request.autodock is not None:
        profile = AutoDockProfile(**engine_settings, autogrid=grid_identity, **request.autodock.model_dump())
    elif engine == "qvinaw":
        profile = QuickVinaProfile(**engine_settings, exhaustiveness=request.exhaustiveness,
                                   energy_range=request.energy_range if request.energy_range is not None else 3.0)
    else:
        profile = VinaProfile(**engine_settings, autogrid=grid_identity, scoring=request.scoring,
                              exhaustiveness=request.exhaustiveness)
    return RunPlan(
        project_id=project_id, run_id=uuid4(), structures=(*receptors, *ligands), grids=tuple(grids),
        profile=profile,
        pairs=tuple(PairPlan(job_id=uuid4(), receptor_version_id=grid.receptor_version_id,
                             ligand_version_id=ligand.version_id, grid_revision_id=grid.revision_id)
                    for grid in grids for ligand in ligands),
    )


def copy_input(source: Path, target: Path, expected: StructureVersion) -> None:
    copyfile(source, target)
    checksum = sha256()
    with target.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(chunk)
    if target.stat().st_size != expected.size_bytes or checksum.hexdigest() != expected.sha256:
        raise BundleError(f"Stored {expected.role} was modified during staging")


def _get_run(project: PortableProject, run_id: UUID) -> RunPlan:
    run = next((run for run in project.runs if run.run_id == run_id), None)
    if run is None:
        raise BundleMissing("Project run not found")
    return run


def update_attempt(store: PortableProjectStore, project_id: UUID, attempt: PairAttempt,
                   outputs: tuple[tuple[str, str, bytes], ...] = ()) -> None:
    def transform(project, artifacts):
        paths = {artifact.role + "_path": artifact.path for artifact in artifacts}
        replacement = attempt.model_copy(update=paths)
        return {"attempts": [replacement if row.attempt_id == attempt.attempt_id else row for row in project.attempts]}
    store.update_history(project_id, transform, outputs)


def initialize_run(store: PortableProjectStore, plan: RunPlan) -> PortableProject:
    attempts = [PairAttempt(attempt_id=uuid4(), job_id=pair.job_id, ordinal=1, status="queued") for pair in plan.pairs]
    def attach(project, _):
        if set(project.archived_structure_paths).intersection(row.artifact_path for row in plan.structures):
            raise BundleConflict("A structure was archived during setup. Restore it before starting a new run.")
        return {"runs": (*project.runs, plan), "attempts": (*project.attempts, *attempts)}
    return store.update_history(plan.project_id, attach)


def mark_interrupted(store: PortableProjectStore, project_id: UUID, run_id: UUID) -> PortableProject:
    def transform(project, _):
        jobs = {pair.job_id for pair in _get_run(project, run_id).pairs}
        return {"attempts": [
            row.model_copy(update={"status": "interrupted", "error": "The run stopped before this pair finished"})
            if row.job_id in jobs and row.status in {"queued", "running"} else row for row in project.attempts
        ]}
    return store.update_history(project_id, transform)


async def execute_pair(store: PortableProjectStore, plan: RunPlan, pair: PairPlan, attempt: PairAttempt,
                       binary: Path, cancel: asyncio.Event, timeout: float = 600) -> None:
    start = monotonic()
    state, error, poses = "failed", None, ()
    adapter = project_engine(plan.profile.engine)
    grid = next(row for row in plan.grids if row.revision_id == pair.grid_revision_id)
    config = adapter.config(plan, grid)
    outputs = [("config", "txt", config)]
    project = store.read(plan.project_id)
    structures = {row.version_id: row for row in plan.structures}
    update_attempt(store, plan.project_id, attempt.model_copy(update={"status": "running"}))
    try:
        if cancel.is_set():
            state = "cancelled"
        else:
            rec = structures[pair.receptor_version_id]
            lig = structures[pair.ligand_version_id]
            _, receptor = await asyncio.to_thread(validated_structure, store, project, rec.artifact_path, "receptor", rec)
            _, ligand = await asyncio.to_thread(validated_structure, store, project, lig.artifact_path, "ligand", lig)
            with TemporaryDirectory(prefix="helix-pair-") as temp:
                work = Path(temp)
                await asyncio.to_thread(copy_input, receptor, work / "receptor.pdbqt", rec)
                await asyncio.to_thread(copy_input, ligand, work / "ligand.pdbqt", lig)
                if flex := grid.flexible_input:
                    raw = await asyncio.to_thread(verified_bytes, store, project, flex.artifact_path, role="receptor_flex")
                    if len(raw) != flex.size_bytes or sha256(raw).hexdigest() != flex.sha256:
                        raise BundleError("Flexible receptor side chains changed before launch")
                    (work / "sidechains.pdbqt").write_bytes(raw)
                if await asyncio.to_thread(executable_digest, binary) != plan.profile.executable_sha256:
                    raise BundleError("The planned engine executable changed before launch; start a new run or restore that build")
                if plan.profile.autogrid:
                    result = await adapter.run_with_maps(binary, work, config, attempt.attempt_id, cancel, timeout,
                                                         grid, plan.profile.autogrid, plan)
                else:
                    result = await adapter.run(binary, work, config, attempt.attempt_id, cancel, timeout)
                state, error, poses = result.status, result.error, result.poses
                if result.config is not None:
                    outputs[0] = ("config", "txt", result.config)
                outputs.append(("log", "log", log_with_resources(result.log, result.resources, MAX_ENGINE_OUTPUT)))
                if result.raw is not None:
                    outputs.append(("poses", "pdbqt", result.raw))
    except asyncio.CancelledError:
        state, error, poses = "interrupted", "Execution interrupted", ()
        raise
    except (OSError, ValueError) as exc:
        error = str(exc)[:500]
        if not any(row[0] == "log" for row in outputs):
            outputs.append(("log", "log", (error + "\n").encode("utf-8", errors="replace")))
    finally:
        update_attempt(store, plan.project_id, attempt.model_copy(update={
            "status": state, "error": error, "wall_seconds": monotonic() - start, "poses": poses,
        }), tuple(outputs))


class ProjectQueue:
    """One workspace coordinator, sharing the legacy application's global job reservation."""

    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.active: tuple[UUID, UUID] | None = None
        self.cancellations: dict[UUID, asyncio.Event] = {}
        self.task: asyncio.Task | None = None
        self.concurrency = 1
        self.cpu_budget = 1
        self.cpu_per_pair = 1
        self.changed = asyncio.Event()

    async def start(self, store: PortableProjectStore, project_id: UUID, request: ProjectRunRequest) -> RunPlan:
        async with self.lock:
            identity = await asyncio.to_thread(identity_for_engine, engine_for_scoring(request.scoring))
            plan = await asyncio.to_thread(make_plan, store, project_id, request, identity)
            tracker = await job_manager.begin("Project Docking", total=len(plan.pairs))
            try:
                project = initialize_run(store, plan)
                self._launch(store, plan, project, identity[0], request.concurrency, request.cpu_budget, tracker.id)
            except BaseException:
                await job_manager.finish(tracker.id, "error", "Could not initialize the project run")
                raise
            return plan

    async def retry(self, store: PortableProjectStore, project_id: UUID, run_id: UUID,
                    job_ids: tuple[UUID, ...], concurrency: int, cpu_budget: int) -> PortableProject:
        async with self.lock:
            source = store.read(project_id)
            plan = _get_run(source, run_id)
            if concurrency * plan.profile.cpu_per_pair > cpu_budget or cpu_budget > (os.cpu_count() or 1):
                raise BundleError("Concurrency × CPUs per pair must fit the total CPU budget and host capacity")
            identity = await asyncio.to_thread(identity_for_engine, plan.profile.engine)
            if identity[1] != plan.profile.executable_sha256 or identity[2] != plan.profile.executable_version:
                raise BundleError("This retry requires the original docking executable build")
            adapter = project_engine(plan.profile.engine)
            await asyncio.to_thread(adapter.validate_scoring, plan.profile.scoring, identity)
            if plan.profile.autogrid:
                tool = await asyncio.to_thread(identify_autogrid)
                if tool[1:] != (plan.profile.autogrid.sha256, plan.profile.autogrid.version):
                    raise BundleError("This retry requires the original AutoGrid executable build")
            tracker = await job_manager.begin("Project Docking Retry", total=len(job_ids))
            try:
                def transform(project, _):
                    pairs = {pair.job_id for pair in plan.pairs}
                    latest = {attempt.job_id: attempt for attempt in project.attempts if attempt.job_id in pairs}
                    if any(row.status in {"queued", "running"} for row in latest.values()):
                        raise BundleError("Recover the unfinished run before retrying")
                    if len(set(job_ids)) != len(job_ids) or any(
                        key not in latest or latest[key].status not in {"failed", "interrupted"} for key in job_ids
                    ):
                        raise BundleError("Retry accepts only failed or interrupted pairs within this run")
                    extra = [PairAttempt(attempt_id=uuid4(), job_id=key, ordinal=latest[key].ordinal + 1,
                                         status="queued") for key in job_ids]
                    return {"attempts": (*project.attempts, *extra)}
                project = store.update_history(project_id, transform)
                self._launch(store, plan, project, identity[0], concurrency, cpu_budget, tracker.id)
                return project
            except BaseException:
                await job_manager.finish(tracker.id, "error", "Could not initialize the retry")
                raise

    def _launch(self, store, plan, project, binary, concurrency, cpu_budget, tracker_id) -> None:
        pairs = {pair.job_id: pair for pair in plan.pairs}
        queued = [row for row in project.attempts if row.job_id in pairs and row.status == "queued"]
        self.active = (plan.project_id, plan.run_id)
        self.cancellations = {row.job_id: asyncio.Event() for row in queued}
        self.concurrency, self.cpu_budget, self.cpu_per_pair = concurrency, cpu_budget, plan.profile.cpu_per_pair
        self.changed.clear()
        self.task = asyncio.create_task(self._run(store, plan, pairs, queued, binary, tracker_id))

    async def recover(self, store, project_id, run_id) -> PortableProject:
        async with self.lock:
            if self.active == (project_id, run_id):
                raise BundleError("This run is still active")
            return mark_interrupted(store, project_id, run_id)

    async def cancel(self, project_id: UUID, run_id: UUID, job_id: UUID | None) -> None:
        async with self.lock:
            if self.active != (project_id, run_id) or (job_id is not None and job_id not in self.cancellations):
                raise BundleError("No matching active project pair to cancel")
            events = [self.cancellations[job_id]] if job_id is not None else self.cancellations.values()
            for event in events:
                event.set()
            self.changed.set()

    async def set_concurrency(self, project_id: UUID, run_id: UUID, concurrency: int) -> None:
        async with self.lock:
            if self.active != (project_id, run_id):
                raise BundleError("This run is not active")
            if concurrency * self.cpu_per_pair > self.cpu_budget:
                raise BundleError("Concurrency would exceed the run CPU budget")
            self.concurrency = concurrency
            self.changed.set()

    async def _run(self, store, plan, pairs, queued, binary, tracker_id):
        running: set[asyncio.Task] = set()
        errors = []
        status, message = "completed", "Project docking finished"
        total = len(queued)
        try:
            while queued or running:
                tracker = await job_manager.get_active(tracker_id)
                if tracker.status == "terminating":
                    for event in self.cancellations.values():
                        event.set()
                # Record pending cancellations immediately, without borrowing a CPU slot.
                for attempt in list(queued):
                    if self.cancellations[attempt.job_id].is_set():
                        update_attempt(store, plan.project_id, attempt.model_copy(update={
                            "status": "cancelled", "wall_seconds": 0.0, "error": "Cancelled before start",
                        }))
                        queued.remove(attempt)
                if tracker.status != "paused":
                    while queued and len(running) < self.concurrency:
                        attempt = queued.pop(0)
                        running.add(asyncio.create_task(execute_pair(
                            store, plan, pairs[attempt.job_id], attempt, binary, self.cancellations[attempt.job_id],
                        )))
                if not running and not queued:
                    break
                wake = asyncio.create_task(self.changed.wait())
                try:
                    done, _ = await asyncio.wait(
                        (*running, wake), timeout=0.25, return_when=asyncio.FIRST_COMPLETED,
                    )
                finally:
                    wake.cancel()
                    await asyncio.gather(wake, return_exceptions=True)
                self.changed.clear()
                finished = done & running
                running.difference_update(finished)
                for task in finished:
                    if error := task.exception():
                        errors.append(error)
                if errors:
                    raise ExceptionGroup("Project pair persistence failed", errors)
                current = total - len(queued) - len(running)
                await job_manager.update(tracker_id, current=current, progress=int(100 * current / total),
                                         message=f"Project pairs finished: {current}/{total}")
            if any(event.is_set() for event in self.cancellations.values()):
                status, message = "cancelled", "Project docking finished with cancellations"
        except asyncio.CancelledError:
            status, message = "cancelled", "Project docking interrupted"
            raise
        except Exception:
            logger.exception("Project docking failed for run %s", plan.run_id)
            status, message = "error", "Project docking stopped; recover unfinished pairs"
        finally:
            for task in running:
                task.cancel()
            await asyncio.gather(*running, return_exceptions=True)
            try:
                if status == "error" or (status == "cancelled" and (queued or running)):
                    mark_interrupted(store, plan.project_id, plan.run_id)
            finally:
                self.active = None
                self.cancellations = {}
                await job_manager.finish(tracker_id, status, message, progress=100 if not (queued or running) else None)


queue = ProjectQueue()
