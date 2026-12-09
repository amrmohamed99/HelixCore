#!/usr/bin/env python3
"""Smoke-test a newly frozen Helix backend with isolated data and tools."""

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, build_opener


@contextmanager
def owned_backend(command: list[str], cwd: Path, env: dict[str, str], output):
    with subprocess.Popen(command, cwd=cwd, env=env, stdout=output, stderr=subprocess.STDOUT) as child:
        try:
            yield child
        finally:
            if child.poll() is None:
                try:
                    child.terminate()
                    child.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=5)


def smoke(executable: Path, tools: Path, log: Path) -> dict:
    vina = tools / ("vina.exe" if sys.platform == "win32" else "vina")
    if not executable.is_file() or not vina.is_file():
        raise ValueError("A frozen executable and staged Vina are required.")
    version_result = subprocess.run(
        [str(vina), "--version"], cwd=tools, capture_output=True, text=True, timeout=8, check=True)
    expected_vina = (version_result.stdout or version_result.stderr).strip()
    if not expected_vina.startswith("AutoDock Vina v1.2.6"):
        raise ValueError("The staged executable does not report AutoDock Vina v1.2.6.")
    # Do not allow automatic discovery of a different Vina from the host PATH.

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    opener = build_opener(ProxyHandler({}))
    base = f"http://127.0.0.1:{port}"

    def read(route: str) -> bytes:
        with opener.open(base + route, timeout=12) as response:
            return response.read(2**20)

    with tempfile.TemporaryDirectory(prefix="helix-frozen-smoke-") as root, log.open("xb") as output:
        env = {key: value for key, value in os.environ.items() if not key.startswith("HELIX_")}
        env.update(HELIX_HOST="127.0.0.1", HELIX_PORT=str(port), HELIX_TOOLS_DIR=str(tools),
                   HELIX_WORKSPACE_DIR=str(Path(root) / "workspace"),
                   HELIX_PROJECT_DOCKING_TOOLS=str(Path(root) / "tool-settings.json"),
                   XDG_DATA_HOME=root, APPDATA=root, LOCALAPPDATA=root, PATH=str(tools))
        # Avoid validating a Python-environment fallback in place of frozen imports.
        env.pop("PYTHONPATH", None)
        env.pop("PYTHONHOME", None)
        with owned_backend([str(executable)], executable.parent, env, output) as child:
            until = time.monotonic() + 60
            while time.monotonic() < until and child.poll() is None:
                try:
                    health = json.loads(read("/api/health"))
                except (URLError, TimeoutError):
                    time.sleep(0.25)
                    continue
                if health.get("status") != "online" or not health.get("version"):
                    raise RuntimeError("Unexpected backend health response.")
                break
            else:
                raise RuntimeError(f"Frozen backend did not start; see {log}.")

            svg = read("/api/system/mol-svg?" + urlencode({"smiles": "CCO"}))
            if b"<svg" not in svg or b"</svg>" not in svg:
                raise RuntimeError("Frozen RDKit did not render ethanol to SVG.")
            if json.loads(read("/api/projects/portable")) != {"projects": []}:
                raise RuntimeError("Portable project list was not empty in the isolated workspace.")
            tools_status = json.loads(read("/api/projects/portable/tools/docking-capabilities"))
            if not (tools_status.get("available") and tools_status.get("source") == "automatic"
                    and tools_status.get("version") == expected_vina):
                raise RuntimeError("The frozen project engine did not resolve the staged Vina v1.2.6.")
            if child.poll() is not None:
                raise RuntimeError("Frozen backend exited during the smoke test.")
        with executable.open("rb") as stream:
            backend_sha256 = hashlib.file_digest(stream, "sha256").hexdigest()
        with vina.open("rb") as stream:
            vina_sha256 = hashlib.file_digest(stream, "sha256").hexdigest()
        return {"backend": health["version"], "backend_sha256": backend_sha256,
                "vina": tools_status["version"], "vina_sha256": vina_sha256,
                "rdkit_svg": True, "fresh_projects_workspace": True, "process_exited": True}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", required=True, type=Path)
    parser.add_argument("--tools", required=True, type=Path)
    parser.add_argument("--log", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(smoke(args.backend.resolve(), args.tools.resolve(), args.log.resolve()), indent=2))


if __name__ == "__main__":
    main()
