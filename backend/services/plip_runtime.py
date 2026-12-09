"""Opt-in process boundary for a separately installed, local PLIP executable."""

from __future__ import annotations

from dataclasses import dataclass, field
from contextlib import contextmanager
from hashlib import file_digest, sha256
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Lock
from typing import TYPE_CHECKING

from backend.services.plip_pose_report import POSE_VERIFIED_CLASSES, unmet_input_prerequisites, validate_pose_report
from backend.services.plip_report import GROUPS, MAX_XML_BYTES, PlipSiteReport

if TYPE_CHECKING:
    from backend.services.plip_pose_input import PlipPoseInput


CLI_ARGS = ("-q", "-f", "pose.pdb", "--nofix", "--nohydro", "--nofixfile",
            "--maxthreads", "1", "-x", "--name", "contacts", "-o", ".")
METHOD = "external-plip-local"
TIMEOUT_SECONDS = 90
_MAX_DIAGNOSTIC_BYTES = 32 * 1024
_run_lock = Lock()


class PlipUnavailable(RuntimeError):
    pass


class PlipBusy(RuntimeError):
    pass


class PlipExecutionError(RuntimeError):
    pass


@dataclass(frozen=True)
class PlipRun:
    report: PlipSiteReport
    input_sha256: str
    launcher_sha256: str
    pose_sha256: str
    conformer_sha256: str
    # The launcher digest does not identify Python, Open Babel, or the full tool environment.
    args: tuple[str, ...] = CLI_ARGS
    pose_verified_classes: tuple[str, ...] = POSE_VERIFIED_CLASSES
    # Endpoint validation can reject bad rows for every XML class. This field
    # describes end-to-end saved Helix pose evidence, not the XML schema.
    unverified_classes: tuple[str, ...] = tuple(
        value[0] for value in GROUPS.values() if value[0] not in POSE_VERIFIED_CLASSES
    )
    unmet_prerequisites: tuple[tuple[str, str], ...] = ()
    method: str = METHOD
    raw_xml: bytes = field(default=b"", repr=False)


def _local_executable() -> Path:
    path = Path(os.environ.get("HELIX_PLIP", ""))
    try:
        if not path.is_absolute() or (os.name == "nt" and path.drive.startswith("\\\\")):
            raise ValueError
        path = path.resolve(strict=True)
        if (not path.is_file() or not os.access(path, os.X_OK)
            or (os.name == "nt" and (path.suffix.lower() != ".exe" or path.drive.startswith("\\\\")))):
            raise ValueError
    except (OSError, RuntimeError, ValueError) as exc:
        raise PlipUnavailable("Set HELIX_PLIP to the absolute path of an independently installed local PLIP executable") from exc
    return path


def _file_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def _external_environment() -> dict[str, str]:
    """Keep the user's external tool environment, not Helix's bundled libraries."""
    env = os.environ.copy()
    bundle = getattr(sys, "_MEIPASS", None)
    roots = [Path(root).resolve() for root in (bundle, env.get("HELIX_TOOLS_DIR")) if root]

    def bundled(value: str) -> bool:
        path = Path(value)
        return path.is_absolute() and any(path.resolve().is_relative_to(root) for root in roots)

    if bundle and sys.platform.startswith("linux"):
        original = env.pop("LD_LIBRARY_PATH_ORIG", None)
        if original:
            env["LD_LIBRARY_PATH"] = original
        else:
            env.pop("LD_LIBRARY_PATH", None)
    for key in ("PATH", "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH", "DYLD_FALLBACK_LIBRARY_PATH"):
        if key in env:
            env[key] = os.pathsep.join(part for part in env[key].split(os.pathsep) if not bundled(part))
    for key in ("BABEL_DATADIR", "BABEL_LIBDIR"):
        if bundled(env.get(key, "")):
            env.pop(key, None)
    return env


@contextmanager
def _external_loader():
    """Reset the frozen Windows DLL directory only while creating the child."""
    if sys.platform != "win32" or not getattr(sys, "_MEIPASS", None):
        yield
        return
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    get_directory = kernel.GetDllDirectoryW
    get_directory.argtypes = (wintypes.DWORD, wintypes.LPWSTR)
    get_directory.restype = wintypes.DWORD
    set_directory = kernel.SetDllDirectoryW
    set_directory.argtypes = (wintypes.LPCWSTR,)
    set_directory.restype = wintypes.BOOL
    ctypes.set_last_error(0)
    size = get_directory(0, None)
    if not size and ctypes.get_last_error():
        raise ctypes.WinError(ctypes.get_last_error())
    if not size:
        yield
        return
    prior = ctypes.create_unicode_buffer(size)
    length = get_directory(size, prior)
    if not 0 < length < size:
        raise OSError("Could not read the frozen Windows DLL directory")
    if not set_directory(None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield
    finally:
        if not set_directory(prior.value):
            raise ctypes.WinError(ctypes.get_last_error())


def _run_external(argv, *, cwd, stderr):
    env = _external_environment()
    with _external_loader():
        process = subprocess.Popen(
            argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=stderr,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    with process:
        try:
            result = process.wait(timeout=TIMEOUT_SECONDS)
        except BaseException:
            process.kill()
            process.wait()
            raise
        if result:
            raise subprocess.CalledProcessError(result, argv)


def run_plip(source: PlipPoseInput) -> PlipRun:
    """Run one exact projection; do not install PLIP or turn failures into empty reports."""
    path = _local_executable()
    if not _run_lock.acquire(blocking=False):
        raise PlipBusy("Another PLIP analysis is running")
    try:
        with TemporaryDirectory(prefix="helix-plip-") as directory:
            root = Path(directory)
            pdb = root / "pose.pdb"
            pdb.write_bytes(source.data)
            digest = _file_sha256(path)
            input_digest = sha256(source.data).hexdigest()
            # Keep local tool diagnostics out of the API. Only classify a known
            # prerequisite failure, and read a bounded tail of the process log.
            with (root / "runner.stderr").open("w+b") as diagnostic:
                try:
                    _run_external([str(path), *CLI_ARGS], cwd=root, stderr=diagnostic)
                except subprocess.CalledProcessError as exc:
                    length = diagnostic.seek(0, os.SEEK_END)
                    diagnostic.seek(max(0, length - _MAX_DIAGNOSTIC_BYTES))
                    if b"inchikey is not a recognised Open Babel format" in diagnostic.read(_MAX_DIAGNOSTIC_BYTES):
                        raise PlipExecutionError(
                            "This PLIP installation cannot write InChIKeys. Configure an Open Babel build with InChI support."
                        ) from exc
                    raise PlipExecutionError("PLIP exited unsuccessfully. Check the configured installation and input.") from exc
            if _file_sha256(path) != digest or _file_sha256(pdb) != input_digest:
                raise PlipExecutionError("The PLIP launcher or pose input changed during analysis")
            result = root / "contacts.xml"
            if result.is_symlink() or not result.is_file():
                raise PlipExecutionError("PLIP did not produce the expected XML report")
            with result.open("rb") as stream:
                xml = stream.read(MAX_XML_BYTES + 1)
        return PlipRun(validate_pose_report(xml, source), input_digest,
                       digest, source.pose_sha256, source.conformer_sha256,
                       unmet_prerequisites=unmet_input_prerequisites(source), raw_xml=xml)
    except subprocess.TimeoutExpired as exc:
        raise PlipExecutionError("PLIP analysis exceeded its time limit") from exc
    except OSError as exc:
        raise PlipExecutionError("Could not run PLIP or read its XML report") from exc
    finally:
        _run_lock.release()
