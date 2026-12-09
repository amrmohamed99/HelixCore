"""Executable boundary for project docking; no project storage or queue ownership."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Literal, Protocol
from uuid import UUID
from time import monotonic

from backend.config import find_vina
from backend.models.project_manifest import AutoDockProfile, AutoGridIdentity, GridRevision, PhysicalGrid, PoseKey, PoseRecord, QuickVinaProfile, RunPlan
from backend.services.project_ad4 import docking_parameters, extract_dlg_poses, identify_autodock, index_autodock_poses
from backend.services.project_bundle import BundleError
from backend.services.project_flexible import residue_labels, split_flexible_pose
from backend.services.project_autogrid import MAP_PREFIX, grid_intervals, grid_parameters, identify_autogrid, pdbqt_types, verify_maps
from backend.services.project_resources import DirectProcessSampler, StageResources

MAX_ENGINE_OUTPUT = 32 * 1024 * 1024
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
EngineIdentity = tuple[Path, str, str]


def tool_settings_path() -> Path:
    configured = os.environ.get("HELIX_PROJECT_DOCKING_TOOLS")
    if configured:
        return Path(configured)
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return base / "HelixCore" / "project-docking-tools.json"


def vina_tool_source() -> str:
    if "HELIX_VINA" in os.environ:
        return "environment"
    return "saved" if tool_settings_path().exists() else "automatic"


def _saved_tool() -> tuple[Path, str, str] | None:
    try:
        with tool_settings_path().open("rb") as stream:
            data = stream.read(16_385)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise BundleError("Could not read the saved Vina setup. Reset it or choose the executable again.") from exc
    try:
        if len(data) > 16_384:
            raise ValueError("Tool setting is too large")
        values = json.loads(data)
        if not isinstance(values, dict) or set(values) != {"schema", "path", "sha256", "version"} or values["schema"] != 1:
            raise ValueError("Unexpected tool settings schema")
        file, checksum, version = values["path"], values["sha256"], values["version"]
        if not all(isinstance(value, str) for value in (file, checksum, version)):
            raise ValueError("Invalid tool setting type")
        path = Path(file)
        if not path.is_absolute() or not re.fullmatch(r"[0-9a-f]{64}", checksum) or not 1 <= len(version) <= 160:
            raise ValueError("Invalid saved Vina fields")
        return path, checksum, version
    except (TypeError, ValueError, OSError) as exc:
        raise BundleError("Saved Vina setup is invalid. Reset it or choose the executable again.") from exc


def executable_digest(path: Path) -> str:
    checksum = sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(chunk)
    return checksum.hexdigest()


def engine_identity() -> EngineIdentity:
    # Respect a configured override without silently substituting the bundle if
    # that path is stale. Legacy folder mode keeps its own resolution rules.
    override = os.environ.get("HELIX_VINA")
    saved = None
    if override is not None:
        configured = Path(override)
        if not configured.is_absolute() or not configured.is_file():
            raise BundleError("HELIX_VINA must point to an existing absolute executable path")
        binary = override
    else:
        saved = _saved_tool()
        binary = saved[0] if saved else find_vina()
    if not binary:
        raise BundleError("AutoDock Vina is not available")
    try:
        path = Path(binary).resolve()
        if saved and (path != saved[0] or not path.is_file()):
            raise BundleError("The saved Vina executable moved. Choose it again or reset the tool path.")
        checksum = executable_digest(path)
        if saved and checksum != saved[1]:
            raise BundleError("The saved Vina executable changed. Choose it again or reset the tool path.")
        version = subprocess.run(
            [str(path), "--version"], check=True, capture_output=True, text=True,
            timeout=8, creationflags=NO_WINDOW, cwd=path.parent,
        )
        banner = (version.stdout or version.stderr).strip()
    except (OSError, RuntimeError, subprocess.SubprocessError, UnicodeError) as exc:
        raise BundleError("Could not establish the Vina executable identity") from exc
    if not banner.startswith("AutoDock Vina") or len(banner) > 160:
        raise BundleError("Unrecognized Vina version output")
    if saved and banner != saved[2]:
        raise BundleError("The saved Vina version changed. Choose it again or reset the tool path.")
    return path, checksum, banner


def effective_config(plan: RunPlan, grid: GridRevision) -> bytes:
    fields = {}
    if plan.profile.scoring == "ad4":
        fields["maps"] = MAP_PREFIX
    else:
        for field, values in (("center", grid.box.center_angstrom), ("size", grid.box.size_angstrom)):
            fields.update({f"{field}_{axis}": value for axis, value in zip("xyz", values, strict=True)})
    if isinstance(plan.profile, QuickVinaProfile):
        fields.update(energy_range=plan.profile.energy_range)
    else:
        fields.update(scoring=plan.profile.scoring)
    fields.update(exhaustiveness=plan.profile.exhaustiveness, seed=plan.profile.seed,
                  num_modes=plan.profile.modes, cpu=plan.profile.cpu_per_pair)
    if grid.flexible_input:
        fields["flex"] = "sidechains.pdbqt"
    return "".join(f"{key} = {value}\n" for key, value in fields.items()).encode("ascii")


def index_poses(raw: bytes, attempt_id: UUID) -> tuple[PoseRecord, ...]:
    poses = []
    start = serial = metrics = None
    found_atoms = False
    offset = 0
    for line in raw.splitlines(keepends=True):
        if line.startswith(b"MODEL "):
            if start is not None:
                raise BundleError("Vina output contains an unclosed model")
            start, serial, metrics, found_atoms = offset, int(line.split()[1]), None, False
        elif start is not None and line.startswith(b"REMARK VINA RESULT:"):
            metrics = tuple(float(value) for value in line.split()[3:6])
        elif start is not None and line.startswith((b"ATOM  ", b"HETATM")):
            found_atoms = True
        elif line.startswith(b"ENDMDL"):
            if start is None or not metrics or len(metrics) != 3 or not all(map(math.isfinite, metrics)) or not found_atoms:
                raise BundleError("Vina output contains a model without valid atoms and scores")
            poses.append(PoseRecord(
                key=PoseKey(attempt_id=attempt_id, source_ordinal=len(poses) + 1),
                model_serial=serial, score_kcal_mol=metrics[0], rmsd_lower_angstrom=metrics[1],
                rmsd_upper_angstrom=metrics[2], byte_start=start, byte_end=offset + len(line),
            ))
            start = None
        offset += len(line)
    if start is not None or not poses:
        raise BundleError("Vina output is missing complete pose models")
    return tuple(poses)


@dataclass(frozen=True)
class EngineResult:
    status: Literal["succeeded", "failed", "cancelled"]
    error: str | None
    log: bytes
    raw: bytes | None = None
    poses: tuple[PoseRecord, ...] = ()
    config: bytes | None = None
    resources: tuple[StageResources, ...] = ()


class ProjectEngine(Protocol):
    name: str

    def identity(self) -> EngineIdentity: ...
    def validate_scoring(self, scoring: str, identity: EngineIdentity) -> None: ...
    def validate_grid(self, grid: PhysicalGrid) -> None: ...
    def config(self, plan: RunPlan, grid: GridRevision) -> bytes: ...
    def index(self, raw: bytes, attempt_id: UUID) -> tuple[PoseRecord, ...]: ...
    async def run(self, binary: Path, work: Path, config: bytes, attempt_id: UUID,
                  cancel: asyncio.Event, timeout: float) -> EngineResult: ...
    async def run_with_maps(self, binary: Path, work: Path, config: bytes, attempt_id: UUID,
                            cancel: asyncio.Event, timeout: float, grid: GridRevision,
                            autogrid_identity: AutoGridIdentity, plan: RunPlan | None = None) -> EngineResult: ...


class VinaEngine:
    name = "vina"
    display_name = "Vina"

    def identity(self) -> EngineIdentity:
        return engine_identity()

    def validate_scoring(self, scoring: str, identity: EngineIdentity) -> None:
        if scoring == "vina":
            return  # Retain the existing default, including older Vina builds.
        if scoring not in {"vinardo", "ad4"}:
            raise BundleError(f"Unsupported scoring profile: {scoring}")
        label = "Vinardo" if scoring == "vinardo" else "AD4 maps"
        try:
            result = subprocess.run([str(identity[0]), "--help"], check=True, capture_output=True, text=True,
                                    timeout=8, creationflags=NO_WINDOW, cwd=identity[0].parent)
        except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
            raise BundleError(f"Could not verify {label} support in this AutoDock Vina executable") from exc
        lines = (result.stdout + "\n" + result.stderr).splitlines()
        if not any("--scoring" in line and re.search(rf"\b{scoring}\b", line, flags=re.IGNORECASE) for line in lines) or (
            scoring == "ad4" and not any("--maps " in line for line in lines)
        ):
            raise BundleError(f"This AutoDock Vina executable does not advertise {label} support")

    def validate_grid(self, grid: PhysicalGrid) -> None:
        if any(not 1 <= length <= 126 for length in grid.size_angstrom):
            raise BundleError("Vina grid edges must be between 1 and 126 Å")
        if grid.spacing_angstrom is not None:
            raise BundleError("Grid spacing is not an editable parameter for this Vina workflow")

    def config(self, plan: RunPlan, grid: GridRevision) -> bytes:
        return effective_config(plan, grid)

    def index(self, raw: bytes, attempt_id: UUID) -> tuple[PoseRecord, ...]:
        return index_poses(raw, attempt_id)

    async def run(self, binary: Path, work: Path, config: bytes, attempt_id: UUID,
                  cancel: asyncio.Event, timeout: float) -> EngineResult:
        return await self._run_vina(binary, work, config, attempt_id, cancel, timeout)

    async def run_with_maps(self, binary: Path, work: Path, config: bytes, attempt_id: UUID,
                            cancel: asyncio.Event, timeout: float, grid: GridRevision,
                            autogrid_identity: AutoGridIdentity, plan: RunPlan | None = None) -> EngineResult:
        deadline = monotonic() + timeout
        try:
            path, checksum, version = await asyncio.to_thread(identify_autogrid)
            if checksum != autogrid_identity.sha256 or version != autogrid_identity.version:
                raise BundleError("The run requires the original AutoGrid executable build")
            receptor, ligand = await asyncio.gather(
                asyncio.to_thread(pdbqt_types, work / "receptor.pdbqt"),
                asyncio.to_thread(pdbqt_types, work / "ligand.pdbqt"),
            )
            gpf = grid_parameters(grid.box, receptor, ligand)
        except (OSError, ValueError) as exc:
            return EngineResult("failed", str(exc)[:500], (str(exc) + "\n").encode("utf-8"))
        (work / "affinity.gpf").write_bytes(gpf)
        sampler = DirectProcessSampler("autogrid")
        status, error = await _run_process([str(path), "-p", "affinity.gpf", "-l", "autogrid.glg"],
                                           work, "autogrid-stdout.log", "AutoGrid", cancel, max(0, deadline - monotonic()), sampler=sampler)
        details = b"AutoGrid parameter file:\n" + gpf + b"\nAutoGrid execution:\n" + _read_log(work / "autogrid-stdout.log")
        glg = _read_log(work / "autogrid.glg")
        details += b"\nAutoGrid report:\n" + glg
        if status != "succeeded":
            return EngineResult(status, error, details[:MAX_ENGINE_OUTPUT], resources=sampler.result())
        try:
            if b"Successful Completion." not in glg:
                raise BundleError("AutoGrid did not report successful completion")
            hashes = await asyncio.to_thread(verify_maps, work, grid.box, ligand)
        except BundleError as exc:
            return EngineResult("failed", str(exc)[:500], (details + b"\n" + str(exc).encode())[:MAX_ENGINE_OUTPUT], resources=sampler.result())
        map_receipt = json.dumps({"geometry": grid.box.model_dump(), "autoGridVersion": version,
                                  "autoGridSha256": checksum, "mapSha256": hashes}, sort_keys=True).encode()
        if deadline <= monotonic() and not cancel.is_set():
            return EngineResult("failed", "AD4 maps workflow exceeded its time limit", details[:MAX_ENGINE_OUTPUT], resources=sampler.result())
        result = await self._consume_maps(binary, work, config, attempt_id, cancel, max(0, deadline - monotonic()), plan)
        return EngineResult(result.status, result.error,
                            (b"AD4 map receipt: " + map_receipt + b"\n\n" + details + b"\nMap consumer:\n" + result.log)[:MAX_ENGINE_OUTPUT],
                            result.raw, result.poses, result.config, sampler.result() + result.resources)

    async def _consume_maps(self, binary, work, config, attempt_id, cancel, timeout, plan) -> EngineResult:
        return await self._run_vina(binary, work, config, attempt_id, cancel, timeout, maps=True)

    async def _run_vina(self, binary: Path, work: Path, config: bytes, attempt_id: UUID,
                        cancel: asyncio.Event, timeout: float, *, maps: bool = False) -> EngineResult:
        if cancel.is_set():
            return EngineResult("cancelled", "Cancelled before engine start", b"Cancelled before engine start.\n")
        conf, raw_file, log = work / f"{self.name}.txt", work / "poses.pdbqt", work / f"{self.name}.log"
        conf.write_bytes(config)
        args = [str(binary), "--config", conf.name, "--ligand", "ligand.pdbqt", "--out", raw_file.name]
        if not maps:
            args.extend(["--receptor", "receptor.pdbqt"])
        sampler = DirectProcessSampler("docking")
        status, error = await _run_process(args, work, log.name, self.display_name, cancel, timeout, sampler=sampler)
        poses, raw = (), None
        if raw_file.is_file():
            with raw_file.open("rb") as stream:
                data = stream.read(MAX_ENGINE_OUTPUT + 1)
                if 0 < len(data) <= MAX_ENGINE_OUTPUT:
                    raw = data
        if status == "succeeded":
            if raw is None:
                error = f"{self.display_name} pose output is missing or exceeds the size limit"
            else:
                try:
                    poses = self.index(raw, attempt_id)
                    if (work / "sidechains.pdbqt").exists():
                        expected = residue_labels((work / "sidechains.pdbqt").read_bytes())
                        for pose in poses:
                            split_flexible_pose(raw[pose.byte_start:pose.byte_end], expected)
                    status = "succeeded"
                except (ValueError, IndexError) as exc:
                    poses = ()
                    error = str(exc)[:500]
        if error and status != "cancelled":
            status = "failed"
        data = _read_log(log)
        return EngineResult(status, error, data or b"No engine log was emitted.\n", raw, poses, resources=sampler.result())


def _read_log(file: Path, limit: int = MAX_ENGINE_OUTPUT // 3) -> bytes:
    try:
        with file.open("rb") as stream:
            return stream.read(limit)
    except FileNotFoundError:
        return b""


async def _run_process(args: list[str], work: Path, log: str, label: str,
                       cancel: asyncio.Event, timeout: float, *, sampler: DirectProcessSampler | None = None
                       ) -> tuple[Literal["succeeded", "failed", "cancelled"], str | None]:
    if cancel.is_set():
        return "cancelled", "Cancelled before engine start"
    if timeout <= 0:
        return "failed", f"{label} has no time remaining"
    with (work / log).open("wb") as stream:
        proc = subprocess.Popen(args, stdout=stream, stderr=subprocess.STDOUT, cwd=work, creationflags=NO_WINDOW)
        waited = asyncio.create_task(asyncio.to_thread(proc.wait))
        cancellation = asyncio.create_task(cancel.wait())
        sampling = asyncio.create_task(sampler.observe(proc)) if sampler is not None else None
        try:
            done, _ = await asyncio.wait((waited, cancellation), timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
            if cancellation in done:
                return "cancelled", "Cancelled by user"
            if waited not in done:
                return "failed", f"{label} timed out after {timeout:g} seconds"
            if proc.returncode:
                return "failed", f"{label} exited with code {proc.returncode}; see attempt log"
            return "succeeded", None
        finally:
            if sampling is not None:
                sampling.cancel()
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
            await waited
            cancellation.cancel()
            await asyncio.gather(cancellation, *((sampling,) if sampling is not None else ()), return_exceptions=True)


class AutoDock4Engine(VinaEngine):
    # Reuse AutoGrid orchestration, but not the Vina CLI or parser.
    name = "autodock4"

    def identity(self) -> EngineIdentity:
        return identify_autodock()

    def validate_scoring(self, scoring: str, identity: EngineIdentity) -> None:
        if scoring != "autodock4":
            raise BundleError("Standalone AutoDock4 requires its own scoring profile")

    def validate_grid(self, grid: PhysicalGrid) -> None:
        grid_intervals(grid)

    def index(self, raw: bytes, attempt_id: UUID) -> tuple[PoseRecord, ...]:
        return index_autodock_poses(raw, attempt_id)

    def config(self, plan: RunPlan, grid: GridRevision) -> bytes:
        counts = " ".join(map(str, grid_intervals(grid.box)))
        return (f"AutoDock4 grid: {counts} intervals at {grid.box.spacing_angstrom} A\n"
                "The effective docking parameter file is generated per ligand and saved in its attempt.\n").encode("ascii")

    async def run(self, binary, work, config, attempt_id, cancel, timeout) -> EngineResult:
        raise BundleError("Standalone AutoDock4 must run with verified AutoGrid maps")

    async def _consume_maps(self, binary, work, config, attempt_id, cancel, timeout, plan) -> EngineResult:
        if plan is None or not isinstance(plan.profile, AutoDockProfile):
            raise BundleError("Standalone AutoDock4 requires an immutable search profile")
        if not all((work / f"{MAP_PREFIX}.maps.{suffix}").is_file() for suffix in ("fld", "xyz")):
            return EngineResult("failed", "AutoGrid field or coordinate index is missing", b"Missing AutoGrid field/index.\n")
        dpf = await asyncio.to_thread(docking_parameters, plan.profile, work / "ligand.pdbqt")
        (work / "docking.dpf").write_bytes(dpf)
        sampler = DirectProcessSampler("docking")
        status, error = await _run_process([str(binary), "-p", "docking.dpf", "-l", "autodock.dlg"],
                                           work, "autodock-stdout.log", "AutoDock4", cancel, timeout, sampler=sampler)
        dlg = _read_log(work / "autodock.dlg", MAX_ENGINE_OUTPUT // 2)
        log = b"AutoDock4 execution:\n" + _read_log(work / "autodock-stdout.log", MAX_ENGINE_OUTPUT // 12) + b"\nOriginal AutoDock4 DLG:\n" + dlg
        if status != "succeeded":
            return EngineResult(status, error, log, config=dpf, resources=sampler.result())
        try:
            raw = extract_dlg_poses(dlg)
            poses = self.index(raw, attempt_id)
            if len(poses) != plan.profile.modes or {pose.native_run for pose in poses} != set(range(1, plan.profile.modes + 1)):
                raise BundleError("AutoDock4 did not produce each configured search run exactly once")
        except (ValueError, IndexError) as exc:
            return EngineResult("failed", str(exc)[:500], log, config=dpf, resources=sampler.result())
        return EngineResult("succeeded", None, log, raw, poses, dpf, sampler.result())


class QuickVinaEngine(VinaEngine):
    name = "qvinaw"
    display_name = "QuickVina-W"

    def identity(self) -> EngineIdentity:
        override = os.environ.get("HELIX_QVINAW")
        candidate = override if override is not None else shutil.which("qvinaw") or shutil.which("qvina-w")
        if not candidate or not Path(candidate).is_absolute() or not Path(candidate).is_file():
            raise BundleError("QuickVina-W 1.1 requires qvinaw on PATH or an absolute HELIX_QVINAW executable path")
        try:
            path = Path(candidate).resolve()
            digest = executable_digest(path)
            probe = subprocess.run([str(path), "--version"], check=True, capture_output=True, text=True, timeout=8,
                                   cwd=path.parent, creationflags=NO_WINDOW)
            banner = (probe.stdout or probe.stderr).strip()
        except (OSError, RuntimeError, subprocess.SubprocessError, UnicodeError) as exc:
            raise BundleError("Could not verify the QuickVina-W executable") from exc
        if len(banner) > 160 or not re.fullmatch(r"QuickVina-W 1\.1(?: [^\r\n]+)?", banner):
            raise BundleError("The executable is not QuickVina-W 1.1")
        return path, digest, banner

    def validate_scoring(self, scoring: str, identity: EngineIdentity) -> None:
        if scoring != "qvinaw":
            raise BundleError("QuickVina-W has no selectable scoring profile")

    async def run(self, binary: Path, work: Path, config: bytes, attempt_id: UUID,
                  cancel: asyncio.Event, timeout: float) -> EngineResult:
        # Some rigid receptors exported for Vina have a PDB END marker, which
        # the older QuickVina-W parser rejects. Strip only a terminal marker,
        # in the staged copy. Do not filter atoms or ignore unknown records.
        receptor = work / "receptor.pdbqt"
        original = receptor.read_bytes()
        lines = original.splitlines(keepends=True)
        terminal = next((index for index in range(len(lines) - 1, -1, -1) if lines[index].strip()), None)
        normalized = terminal is not None and lines[terminal].strip() == b"END"
        if normalized:
            effective = b"".join(lines[:terminal] + lines[terminal + 1:])
            receptor.write_bytes(effective)
        result = await super().run(binary, work, config, attempt_id, cancel, timeout)
        if not normalized:
            return result
        provenance = (f"QuickVina-W staged input: removed one terminal END marker from receptor.pdbqt.\n"
                      f"Original receptor SHA-256: {sha256(original).hexdigest()}\n"
                      f"Staged receptor SHA-256: {sha256(effective).hexdigest()}\n\n").encode("ascii")
        return replace(result, log=provenance + result.log)

    async def run_with_maps(self, *args, **kwargs) -> EngineResult:
        raise BundleError("QuickVina-W does not use the AD4 maps workflow")


_PROJECT_ENGINES: dict[str, ProjectEngine] = {
    "vina": VinaEngine(), "autodock4": AutoDock4Engine(), "qvinaw": QuickVinaEngine(),
}


def project_engine(name: str) -> ProjectEngine:
    try:
        return _PROJECT_ENGINES[name]
    except KeyError:
        raise BundleError(f"Unsupported project docking engine: {name}") from None
