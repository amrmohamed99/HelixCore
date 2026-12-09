"""Offline project queue and native-output format regressions."""

import asyncio
from io import BytesIO
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from backend.routers import projects
from backend.services import project_docking as docking
from backend.services.project_bundle import BundleError, PortableProjectStore
from backend.services.project_engines import project_engine


def create_run_inputs(store):
    # Synthetic, single-atom inputs exercise the queue without a docking executable.
    atom = b"ATOM      1  C   UNK A   1       0.000   0.000   0.000  1.00  0.00     0.000 C\n"
    project = store.create("Synthetic queue test")
    for n in range(2):
        project = store.attach_structure(project.project_id, "receptor", f"receptor-{n}.pdbqt", BytesIO(atom))
    for n in range(3):
        raw = b"ROOT\n" + atom + b"ENDROOT\nTORSDOF 0\n"
        project = store.attach_structure(project.project_id, "ligand", f"ligand-{n}.pdbqt", BytesIO(raw))
    return project, {
        "receptors": [
            {"artifact_path": item.path, "grid": {"center_angstrom": [0, 0, 0], "size_angstrom": [12, 12, 12]}}
            for item in project.artifacts if item.role == "receptor"
        ],
        "ligands": [item.path for item in project.artifacts if item.role == "ligand"],
        "cpu_budget": 2, "concurrency": 2, "cpu_per_pair": 1, "exhaustiveness": 2,
    }


@pytest.fixture
def environment(tmp_path, monkeypatch):
    monkeypatch.setattr(projects, "WORKSPACE_DIR", str(tmp_path))
    monkeypatch.setenv("HELIX_PROJECT_DOCKING_TOOLS", str(tmp_path / "test-docking-tools.json"))
    store = PortableProjectStore(tmp_path)
    scheduler = docking.ProjectQueue()
    monkeypatch.setattr(projects, "queue", scheduler)
    app = FastAPI()
    app.include_router(projects.router, prefix="/api/projects")
    with TestClient(app) as client:
        yield store, scheduler, client


def project_url(project):
    return f"/api/projects/portable/{project.project_id}"


def until_terminal(client, base, *, timeout=40):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        response = client.get(base)
        assert response.status_code == 200, response.text
        state = response.json()
        if state["attempts"] and not any(row["status"] in ("queued", "running") for row in state["attempts"]):
            return state
        sleep(0.05)
    pytest.fail(f"Pair queue did not finish: {state['attempts']}")


def test_queue_reduces_capacity_without_killing_peer_and_cancels_target(environment, monkeypatch):
    store, scheduler, client = environment
    project, body = create_run_inputs(store)
    started, finished = [], []
    gate = {}
    monkeypatch.setattr(docking, "engine_identity", lambda: (Path("fake"), "a" * 64, "AutoDock Vina fixture"))

    async def fake(store, plan, pair, attempt, binary, cancel):
        started.append(pair.job_id)
        event = gate[pair.job_id] = asyncio.Event()
        docking.update_attempt(store, plan.project_id, attempt.model_copy(update={"status": "running"}))
        while not event.is_set() and not cancel.is_set():
            await asyncio.sleep(0.01)
        status = "cancelled" if cancel.is_set() else "failed"
        finished.append((pair.job_id, status))
        docking.update_attempt(store, plan.project_id, attempt.model_copy(update={"status": status}))

    monkeypatch.setattr(docking, "execute_pair", fake)
    base = project_url(project)
    response = client.post(base + "/runs", json=body)
    assert response.status_code == 202, response.text
    run = response.json()
    url = base + "/runs/" + run["run_id"]
    deadline = monotonic() + 5
    try:
        while len(started) < 2 and monotonic() < deadline:
            sleep(0.01)
        assert len(started) == 2
        assert client.get(base + "/run-activity").json() == {"status": "active", "run_id": run["run_id"]}
        other = store.create("Unrelated project")
        assert client.get(project_url(other) + "/run-activity").json() == {"status": "idle", "run_id": None}
        assert client.get(base + "/archive").status_code == 409
        assert client.post(base + "/copy", json={"name": "Unfinished copy"}).status_code == 409
        assert client.post(url + "/concurrency", json={"concurrency": 1}).status_code == 200
        assert client.post(url + "/concurrency", json={"concurrency": 3}).status_code == 422
        assert client.post(url + "/cancel", params={"job_id": str(started[0])}).status_code == 202
        while not finished and monotonic() < deadline:
            sleep(0.01)
        assert finished == [(started[0], "cancelled")]
        sleep(0.35)
        assert len(started) == 2  # remaining live peer consumes the only slot
        assert client.post(url + "/cancel").status_code == 202
        result = until_terminal(client, base)
        assert [item["status"] for item in result["attempts"]] == ["cancelled"] * 6
        assert client.post(url + "/retry", json={"job_ids": [str(started[0])]}).status_code == 422
    finally:
        if scheduler.active:
            client.post(url + "/cancel")


def test_restart_recovery_preserves_prior_attempt(environment, monkeypatch):
    store, _, client = environment
    project, body = create_run_inputs(store)
    identity = (Path("fake"), "b" * 64, "AutoDock Vina fixture")
    monkeypatch.setattr(docking, "engine_identity", lambda: identity)
    plan = docking.make_plan(store, project.project_id, docking.ProjectRunRequest.model_validate(body), identity)
    source = docking.initialize_run(store, plan)
    stale = source.attempts[0].model_copy(update={"status": "running"})
    docking.update_attempt(store, plan.project_id, stale)

    async def fail(store, plan, pair, attempt, binary, cancel):
        docking.update_attempt(store, plan.project_id, attempt.model_copy(update={"status": "failed"}))

    monkeypatch.setattr(docking, "execute_pair", fail)
    base = project_url(project)
    url = base + f"/runs/{plan.run_id}"
    assert client.get(base + "/run-activity").json() == {"status": "interrupted", "run_id": str(plan.run_id)}
    assert client.post(url + "/recover").status_code == 200
    assert client.get(base + "/run-activity").json() == {"status": "idle", "run_id": None}
    before = store.read(project.project_id).attempts
    assert [row.status for row in before] == ["interrupted"] * 6
    retry = client.post(url + "/retry", json={"job_ids": [str(stale.job_id)]})
    assert retry.status_code == 202, retry.text
    until_terminal(client, base)
    after = store.read(project.project_id).attempts
    assert after[:-1] == before
    assert after[-1].attempt_id != stale.attempt_id
    assert after[-1].job_id == stale.job_id and after[-1].ordinal == 2 and after[-1].status == "failed"


def test_pose_indices_are_byte_stable_for_crlf_and_reused_model_labels():
    entry = b"MODEL 9\r\nREMARK VINA RESULT: -2.0 0.0 0.0\r\nATOM    1\r\nENDMDL\r\n"
    raw = b"REMARK header\r\n" + entry * 2
    poses = project_engine("vina").index(raw, uuid4())
    assert [row.key.source_ordinal for row in poses] == [1, 2]
    assert [row.model_serial for row in poses] == [9, 9]
    assert raw[poses[1].byte_start:poses[1].byte_end] == entry
    with pytest.raises(BundleError):
        project_engine("vina").index(raw[:-5], uuid4())


def test_autodock_parser_rejects_incomplete_native_output():
    from backend.services.project_ad4 import extract_dlg_poses, index_autodock_poses
    with pytest.raises(BundleError, match="successful completion"):
        extract_dlg_poses(b"DOCKED: MODEL 1\n")
    with pytest.raises(BundleError, match="lacks unique run"):
        index_autodock_poses(b"MODEL 1\nUSER    Run = 1\nENDMDL\n", uuid4())


def test_ad4_map_file_must_match_exact_grid_and_point_count(tmp_path):
    from backend.models.project_manifest import PhysicalGrid
    from backend.services.project_autogrid import verify_maps
    box = PhysicalGrid(center_angstrom=(0., 0., 0.), size_angstrom=(.75, .75, .75), spacing_angstrom=.375)
    headers = (b"GRID_PARAMETER_FILE affinity.gpf\nGRID_DATA_FILE affinity.maps.fld\n"
               b"MACROMOLECULE receptor.pdbqt\nSPACING 0.375\nNELEMENTS 2 2 2\nCENTER 0 0 0\n")
    for name in ("A", "e", "d"):
        (tmp_path / f"affinity.{name}.map").write_bytes(headers + b"1.0\n" * 27)
    assert len(verify_maps(tmp_path, box, ("A",))) == 3
    (tmp_path / "affinity.A.map").write_bytes(headers.replace(b"CENTER 0", b"CENTER 1") + b"1.0\n" * 27)
    with pytest.raises(BundleError, match="geometry differs"):
        verify_maps(tmp_path, box, ("A",))
    (tmp_path / "affinity.A.map").write_bytes(headers + b"1.0\n" * 26)
    with pytest.raises(BundleError, match="point count differs"):
        verify_maps(tmp_path, box, ("A",))
