"""Receptor-preparation engine boundary tests."""

import asyncio

import pytest
from fastapi import HTTPException

from backend.models.schemas import PrepareReceptorRequest
from backend.routers import prepare as prepare_router


def test_receptor_preparation_fails_closed_when_meeko_fails(tmp_path, monkeypatch):
    source_path = tmp_path / "receptor.pdb"
    source = (
        "ATOM      1  N   ALA A   1       0.000   0.000   0.000  1.00 20.00           N\n"
        "ATOM      2  CA  ALA A   1       1.450   0.000   0.000  1.00 20.00           C\n"
        "END\n"
    )
    source_path.write_text(source, encoding="utf-8")
    monkeypatch.setattr(prepare_router, "WORKSPACE_DIR", str(tmp_path / "workspace"))
    monkeypatch.setattr(
        prepare_router,
        "prepare_receptor_pdbqt",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("synthetic Meeko failure")),
    )

    with pytest.raises(HTTPException) as caught:
        asyncio.run(
            prepare_router.prepare_receptor(
                PrepareReceptorRequest(pdb_path=str(source_path))
            )
        )

    assert caught.value.status_code == 500
    assert "no Open Babel fallback" in caught.value.detail
    assert source_path.read_text(encoding="utf-8") == source
    assert not (tmp_path / "workspace" / "prepared_receptors" / "receptor.pdbqt").exists()
