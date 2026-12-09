from uuid import UUID

import pytest
from pydantic import ValidationError

from backend.models.project_manifest import PhysicalGrid, PoseKey, RunPlan


def key(number: int) -> str:
    return str(UUID(int=number))


def run_data() -> dict:
    structures = [
        {
            "asset_id": key(index + 10),
            "version_id": key(index),
            "role": "receptor" if index < 3 else "ligand",
            "sha256": f"{index:064x}",
            "size_bytes": 30,
        }
        for index in range(1, 6)
    ]
    grids = [
        {
            "revision_id": key(20 + index),
            "receptor_version_id": key(index),
            "box": {"center_angstrom": [index, 0, 0], "size_angstrom": [12, 14, 15]},
            "placement": "manual",
        }
        for index in (1, 2)
    ]
    pairs = [
        {
            "job_id": key(30 + index),
            "receptor_version_id": key(receptor),
            "ligand_version_id": key(ligand),
            "grid_revision_id": key(20 + receptor),
        }
        for index, (receptor, ligand) in enumerate(
            (r, l) for r in (1, 2) for l in (3, 4, 5)
        )
    ]
    profile = dict(
        executable_sha256="a" * 64,
        executable_version="AutoDock Vina v1.2.6 (test identity)",
        seed=42,
        exhaustiveness=8,
        cpu_per_pair=1,
        modes=9,
    )
    return dict(project_id=key(60), run_id=key(61), profile=profile, structures=structures, grids=grids, pairs=pairs)


def test_six_pair_identity_round_trips_without_collapsing_distinct_grids():
    plan = RunPlan.model_validate(run_data())
    assert len({row.job_id for row in plan.pairs}) == 6
    assert len({grid.box.center_angstrom for grid in plan.grids}) == 2
    assert RunPlan.model_validate_json(plan.model_dump_json()) == plan
    assert plan.profile.seed == 42
    with pytest.raises(ValidationError, match="frozen"):
        plan.grids[0].box.center_angstrom = (1.0, 1.0, 1.0)


@pytest.mark.parametrize("problem", ["wrong_grid", "unknown_grid", "wrong_ligand", "duplicate_pair", "duplicate_job"])
def test_malformed_pair_graph_is_rejected(problem):
    data = run_data()
    pair = data["pairs"][0]
    if problem == "wrong_grid":
        pair["grid_revision_id"] = key(22)
    elif problem == "unknown_grid":
        pair["grid_revision_id"] = key(99)
    elif problem == "wrong_ligand":
        pair["ligand_version_id"] = key(1)
    elif problem == "duplicate_pair":
        data["pairs"].append(dict(pair, job_id=key(99)))
    else:
        data["pairs"][1]["job_id"] = pair["job_id"]
    with pytest.raises(ValidationError):
        RunPlan.model_validate(data)


@pytest.mark.parametrize("bad", [0, -1, float("inf"), float("nan")])
def test_nonphysical_grid_lengths_rejected(bad):
    with pytest.raises(ValidationError):
        PhysicalGrid(center_angstrom=(0, 0, 0), size_angstrom=(bad, 12, 15))


def test_pose_identity_distinguishes_retries_and_source_ordinal():
    a = PoseKey(attempt_id=UUID(int=1), source_ordinal=1)
    assert a != PoseKey(attempt_id=UUID(int=2), source_ordinal=1)
    assert a != PoseKey(attempt_id=UUID(int=1), source_ordinal=2)
    with pytest.raises(ValidationError):
        PoseKey(attempt_id=UUID(int=1), source_ordinal=0)


@pytest.mark.parametrize("field, value", [("scoring", "ad4"), ("seed", 0), ("exhaustiveness", 129), ("cpu_per_pair", True)])
def test_unsupported_or_invalid_effective_profile_is_not_silently_defaulted(field, value):
    data = run_data()
    data["profile"][field] = value
    with pytest.raises(ValidationError):
        RunPlan.model_validate(data)
