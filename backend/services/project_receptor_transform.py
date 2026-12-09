"""Optional CPU-only receptor preprocessing and separate electrostatics output."""

from functools import lru_cache
import json
from math import isfinite
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore
from time import monotonic

from backend.services.plip_runtime import _external_environment, _external_loader
from backend.services.project_bundle import BundleConflict, BundleError, PdbFixerProfile
from backend.services.project_library import MAX_SDF_BYTES, validate_structure_file
from backend.services.receptor_preprocess_worker import WorkerError, capabilities, fix_pdb

_slot = BoundedSemaphore(1)
_RUNTIME_ENV = "HELIX_PREPROCESS_PYTHON"
_UNAVAILABLE = {"pdbfixer": False, "pdb2pqr": False}
_WORKER_FILE = Path(__file__).with_name("receptor_preprocess_worker.py")


def _runtime_python() -> Path:
    path = Path(os.environ.get(_RUNTIME_ENV, ""))
    try:
        # Use the original path to keep venv/pyvenv.cfg discovery on Unix.
        target = path.resolve(strict=True)
        if (not path.is_absolute() or not target.is_file() or not os.access(path, os.X_OK)
                or target == Path(sys.executable).resolve() and getattr(sys, "frozen", False)
                or os.name == "nt" and (path.suffix.lower() != ".exe" or target.drive.startswith("\\\\"))):
            raise ValueError()
    except (OSError, RuntimeError, ValueError) as exc:
        raise BundleError(f"Set {_RUNTIME_ENV} to the absolute path of a separate local Python executable.") from exc
    return path


def _external_worker(executable, folder, args, timeout):
    env = _external_environment()
    for key in ("PYTHONPATH", "PYTHONHOME", "OPENMM_PLUGIN_DIR"):
        env.pop(key, None)
    source = _WORKER_FILE.read_text(encoding="utf-8")
    with _external_loader():
        process = subprocess.Popen([str(executable), "-I", "-B", "-c", source, *args], cwd=folder, env=env,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    with process:
        try:
            status = process.wait(timeout=timeout)
        except BaseException:
            process.kill()
            process.wait()
            raise
    receipt = folder / "worker-result.json"
    if status or receipt.is_symlink() or not receipt.is_file() or receipt.stat().st_size > 16_384:
        raise BundleError("Optional preprocessing worker did not complete. No output was saved.")
    parsed = json.loads(receipt.read_bytes())
    if not isinstance(parsed, dict):
        raise BundleError("Optional preprocessing worker returned an invalid result.")
    if "error" in parsed:
        raise BundleError(str(parsed["error"])[:300])
    return parsed


@lru_cache(maxsize=8)
def _probe(executable, _fingerprint, _interval):
    with TemporaryDirectory(prefix="helix-preprocessing-check-") as directory:
        available = _external_worker(executable, Path(directory), ["probe"], 20).get("available", {})
    return {key: isinstance(available, dict) and available.get(key) is True for key in _UNAVAILABLE}


def transform_capabilities():
    if not getattr(sys, "frozen", False) and _RUNTIME_ENV not in os.environ:
        return capabilities()
    try:
        executable = _runtime_python()
        meta = executable.stat()
        return _probe(executable, (meta.st_size, meta.st_mtime_ns), int(monotonic() // 30)).copy()
    except (BundleError, OSError, ValueError, subprocess.TimeoutExpired):
        return _UNAVAILABLE.copy()


def _pqr_arguments(profile):
    if (profile.neutral_n or profile.neutral_c) and profile.force_field != "PARSE":
        raise BundleError("Neutral termini require the PARSE force field")
    if not profile.propka and profile.ph != 7.0:
        raise BundleError("pH selection requires PROPKA")
    args = [f"--ff={profile.force_field}", "--keep-chain"]
    if profile.propka:
        args.extend(("--titration-state-method=propka", f"--with-ph={profile.ph:g}"))
    for flag, apply in (("--nodebump", not profile.debump), ("--noopt", not profile.optimize_hydrogens),
                        ("--drop-water", profile.drop_water), ("--neutraln", profile.neutral_n), ("--neutralc", profile.neutral_c)):
        if apply:
            args.append(flag)
    return args


def _pqr_atoms(output):
    if b"PDB2PQR was unable to assign charges" in output:
        raise BundleError("PDB2PQR omitted atoms with unsupported charge assignments. Review or edit the input before retrying.")
    count = 0
    try:
        for row in output.decode("ascii").splitlines():
            if not row.startswith(("ATOM  ", "HETATM")):
                continue
            x, y, z, charge, radius = map(float, row.split()[-5:])
            if not all(isfinite(value) for value in (x, y, z, charge, radius)) or radius < 0:
                raise ValueError()
            count += 1
    except (ValueError, UnicodeError) as exc:
        raise BundleError("PDB2PQR output has invalid coordinates, charge, or radius") from exc
    if not count:
        raise BundleError("PDB2PQR returned no atom records")
    return count


def run_receptor_transform(profile, raw, scratch):
    if not _slot.acquire(blocking=False):
        raise BundleConflict("Another optional preprocessing run is active. Try again when it finishes.")
    try:
        return _run_receptor_transform(profile, raw, scratch)
    finally:
        _slot.release()


def _run_receptor_transform(profile, raw, scratch):
    method = profile.method
    if not transform_capabilities()[method]:
        raise BundleError(f"The verified {method} runtime is not installed in this Helix backend")
    lines = raw.splitlines()
    if sum(line.startswith(b"MODEL ") for line in lines) > 1:
        raise BundleError("Optional preprocessing currently requires one PDB model")
    if sum(line.startswith((b"ATOM  ", b"HETATM")) for line in lines) > 40000:
        raise BundleError("Optional preprocessing is limited to 40,000 input atom records")
    folder = Path(scratch)
    source = folder / "source.pdb"
    source.write_bytes(raw)
    fixer = isinstance(profile, PdbFixerProfile)
    extension = "pdb" if fixer else "pqr"
    output = folder / f"derived.{extension}"
    external = getattr(sys, "frozen", False) or _RUNTIME_ENV in os.environ
    try:
        if fixer:
            if external:
                (folder / "profile.json").write_text(profile.model_dump_json(), encoding="ascii")
                arguments = _external_worker(_runtime_python(), folder, ["pdbfixer"], 180).get("arguments")
                if (not isinstance(arguments, list) or len(arguments) > 12 or
                        any(not isinstance(arg, str) or len(arg) > 100 for arg in arguments)):
                    raise BundleError("Optional preprocessing worker returned invalid effective settings.")
            else:
                arguments = fix_pdb(profile.model_dump(), source, output)
        else:
            arguments = _pqr_arguments(profile)
            if any(line.startswith(b"HETATM") and line[17:20].strip() not in {b"HOH", b"WAT"}
                   for line in lines):
                raise BundleError("PDB2PQR currently accepts protein and water only. Edit a project copy to remove other heterogens first.")
            # The CLI installs a root logger and uses process-wide state. Keep it isolated.
            if external:
                _external_worker(_runtime_python(), folder, ["pdb2pqr", *arguments], 90)
            else:
                result = subprocess.run([sys.executable, "-m", "pdb2pqr", *arguments, source.name, output.name],
                                        cwd=folder, capture_output=True, timeout=90, check=False,
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                if result.returncode:
                    raise BundleError("PDB2PQR did not complete for this input and profile. No output was saved.")
        if output.is_symlink() or not output.is_file() or not 0 < output.stat().st_size <= MAX_SDF_BYTES:
            raise BundleError("Preprocessing returned no valid output or exceeded the size limit")
        blob = output.read_bytes()
        if fixer:
            validate_structure_file(blob, ".pdb", "receptor")
            count = sum(line.startswith((b"ATOM  ", b"HETATM")) for line in blob.splitlines())
        else:
            count = _pqr_atoms(blob)
    except BundleError:
        raise
    except WorkerError as exc:
        raise BundleError(str(exc)) from exc
    except subprocess.TimeoutExpired as exc:
        raise BundleError(f"{method} exceeded the {180 if fixer else 90}-second limit. No output was saved.") from exc
    except Exception as exc:
        raise BundleError(f"{method} could not preprocess this PDB with the selected options. No output was saved.") from exc
    return blob, extension, arguments, count
