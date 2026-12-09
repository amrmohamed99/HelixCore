"""Probe the optional executable boundary without installing third-party tools."""

from pathlib import Path
import sys

import pytest

from backend.services import project_receptor_transform as transforms


def test_frozen_catalog_never_falls_back_to_the_backend(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.delenv("HELIX_PREPROCESS_PYTHON", raising=False)
    monkeypatch.setattr(transforms, "_external_worker", lambda *_: pytest.fail("Must not start a child"))
    unavailable = {"pdbfixer": False, "pdb2pqr": False}
    assert transforms.transform_capabilities() == unavailable
    for bad in (sys.executable, "python.exe", str(tmp_path / "missing-python.exe")):
        monkeypatch.setenv("HELIX_PREPROCESS_PYTHON", bad)
        assert transforms.transform_capabilities() == unavailable


def test_runtime_explicit_probe_runs_in_scratch_and_filters_results(monkeypatch):
    monkeypatch.setenv("HELIX_PREPROCESS_PYTHON", sys.executable)
    probes = []

    def check(executable, folder, args, timeout):
        assert executable == Path(sys.executable)
        assert folder.is_dir() and args == ["probe"] and timeout == 20
        probes.append(folder)
        return {"available": {"pdbfixer": True, "pdb2pqr": 1, "unrecognized": True}}

    transforms._probe.cache_clear()
    monkeypatch.setattr(transforms, "_external_worker", check)
    try:
        result = transforms.transform_capabilities()
        assert result == {"pdbfixer": True, "pdb2pqr": False}
        result["pdbfixer"] = False
        assert transforms.transform_capabilities()["pdbfixer"] is True
        probe, = probes
        assert not probe.exists()
    finally:
        transforms._probe.cache_clear()


def test_runtime_wrong_versions_do_not_enable_a_tool(monkeypatch, tmp_path):
    monkeypatch.setenv("HELIX_PREPROCESS_PYTHON", sys.executable)
    worker = tmp_path / "worker.py"
    worker.write_text('import json\nfrom pathlib import Path\nPath("worker-result.json").write_text(json.dumps({"available": {"pdbfixer": False, "pdb2pqr": False}}))', encoding="ascii")
    monkeypatch.setattr(transforms, "_WORKER_FILE", worker)
    transforms._probe.cache_clear()
    try:
        assert transforms.transform_capabilities() == {"pdbfixer": False, "pdb2pqr": False}
    finally:
        transforms._probe.cache_clear()
