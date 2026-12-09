"""Structure source and provenance endpoints for the 3D viewer."""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from backend.models.schemas import (
    StructureInspectRequest,
    StructureLoadRequest,
    StructureLoadResponse,
)
from backend.services.structure_sources import (
    StructureSourceError,
    inspect_local_structure,
    load_structure,
)


router = APIRouter()


@router.get("/sources")
def list_structure_sources():
    """Return the source keys implemented by the desktop structure viewer."""
    return {
        "sources": [
            "pdb",
            "pdb_ihm",
            "swiss_model",
            "alphafold",
            "model_archive",
            "pubchem",
            "url",
            "local_file",
        ]
    }


@router.post("/load", response_model=StructureLoadResponse)
def load_remote_structure(request: StructureLoadRequest):
    """Download a structure from a supported public source and record provenance."""
    try:
        return StructureLoadResponse(asset=load_structure(request))
    except StructureSourceError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/inspect", response_model=StructureLoadResponse)
def inspect_structure(request: StructureInspectRequest):
    """Validate and fingerprint a local structure before rendering it."""
    try:
        return StructureLoadResponse(asset=inspect_local_structure(request.path))
    except StructureSourceError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class HydrogenCopyRequest(BaseModel):
    pdb: str = Field(min_length=1, max_length=1_000_000)
    atom_serial: int = Field(ge=1, le=99999, strict=True)


@router.post("/copy/hydrogens")
def fill_copy_hydrogens(request: HydrogenCopyRequest):
    """Return a transient PDB copy without writing to the workspace."""
    from backend.services.viewer_hydrogen import ViewerHydrogenError, add_viewer_hydrogens

    try:
        pdb, added = add_viewer_hydrogens(request.pdb, request.atom_serial)
    except ViewerHydrogenError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"pdb": pdb, "added": added, "atom_serial": request.atom_serial}


class ResidueCopyRequest(HydrogenCopyRequest):
    target: str = Field(pattern=r"^[A-Z]{1,3}$")


@router.post("/copy/residue", include_in_schema=False)
def substitute_copy_residue(request: ResidueCopyRequest):
    """Preview one residue substitution without writing the source or workspace."""
    from backend.services.viewer_residue import ViewerResidueError, replace_residue

    try:
        return replace_residue(request.pdb, request.atom_serial, request.target)
    except ViewerResidueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
