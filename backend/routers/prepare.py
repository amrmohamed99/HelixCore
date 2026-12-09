"""
Receptor Preparation — PDB → cleaned/stripped PDBQT for docking.

Steps:
1. Fetch PDB from RCSB if needed
2. Strip water (HOH), ions, and non-standard residues
3. Select a chain (optional)
4. Prepare a rigid-receptor PDBQT with Meeko
"""

import os
import requests
from fastapi import APIRouter, HTTPException

from backend.config import WORKSPACE_DIR
from backend.utils.pdb_integrity import analyze_pdb_integrity, compare_integrity
from backend.utils.receptor_prep import prepare_receptor_pdbqt

router = APIRouter()


from backend.models.schemas import PrepareReceptorRequest, PrepareReceptorResponse, AnalyzePDBRequest


@router.post("/analyze")
async def analyze_pdb(req: AnalyzePDBRequest):
    """Analyze a PDB file — list chains, ligands, waters, and ions."""
    pdb_path = req.pdb_path
    pdb_id = req.pdb_id
    if pdb_id and not pdb_path:
        out_dir = os.path.join(WORKSPACE_DIR, "fetched_pdb")
        os.makedirs(out_dir, exist_ok=True)
        pdb_path = os.path.join(out_dir, f"{pdb_id.upper()}.pdb")
        if not os.path.exists(pdb_path):
            url = f"https://files.rcsb.org/download/{pdb_id.upper()}.pdb"
            r = requests.get(url, timeout=30)
            if r.status_code != 200:
                raise HTTPException(status_code=404, detail=f"PDB {pdb_id} not found on RCSB")
            with open(pdb_path, "w") as f:
                f.write(r.text)

    if not pdb_path:
        raise HTTPException(status_code=400, detail="No PDB path provided")
    if os.path.isdir(pdb_path):
        pdb_files = [f for f in os.listdir(pdb_path) if f.lower().endswith(('.pdb', '_clean.pdb'))]
        if pdb_files:
            raise HTTPException(
                status_code=400,
                detail=f"Path is a directory, not a file. Available PDB files: {', '.join(sorted(pdb_files))}",
            )
        raise HTTPException(status_code=400, detail="Path is a directory and contains no .pdb files")
    if not os.path.isfile(pdb_path):
        raise HTTPException(status_code=400, detail=f"PDB file not found: {os.path.basename(pdb_path)}")

    return analyze_local_pdb(pdb_path)


def analyze_local_pdb(pdb_path: str) -> dict:
    chains: set[str] = set()
    ligands: set[str] = set()
    water_count = 0
    ion_residues: set[str] = set()
    atom_count = 0
    known_ions = {"NA", "CL", "MG", "ZN", "CA", "FE", "MN", "K", "NI", "CU", "CO", "CD", "HG"}

    # Water residues: HOH/DOD = crystallographic; WAT = legacy PDB; SOL/TIP3/TP3 = MD outputs
    _WATER_RESIDUES = {"HOH", "WAT", "DOD", "SOL", "TIP3", "TP3"}

    with open(pdb_path, "r") as f:
        for line in f:
            if line.startswith(("ATOM  ", "HETATM")):
                atom_count += 1
                chain = line[21].strip()
                if chain:
                    chains.add(chain)
                resname = line[17:20].strip()
                if line.startswith("HETATM"):
                    if resname in _WATER_RESIDUES:
                        water_count += 1
                    elif resname in known_ions:
                        ion_residues.add(resname)
                    else:
                        ligands.add(resname)

    return {
        "pdb_path": pdb_path,
        "chains": sorted(chains),
        "ligands": sorted(ligands),
        "water_count": water_count,
        "ions": sorted(ion_residues),
        "atom_count": atom_count,
        "integrity": analyze_pdb_integrity(pdb_path),
    }


@router.post("/run", response_model=PrepareReceptorResponse)
async def prepare_receptor(req: PrepareReceptorRequest):
    """Clean a PDB and convert to PDBQT for docking."""
    pdb_path = req.pdb_path
    if not os.path.isfile(pdb_path):
        raise HTTPException(status_code=400, detail="PDB file not found")

    out_dir = os.path.join(WORKSPACE_DIR, "prepared_receptors")
    os.makedirs(out_dir, exist_ok=True)

    basename = os.path.splitext(os.path.basename(pdb_path))[0]
    clean_pdb = os.path.join(out_dir, f"{basename}_clean.pdb")
    output_pdbqt = os.path.join(out_dir, f"{basename}.pdbqt")

    return prepare_local_pdb(req, clean_pdb, output_pdbqt)


def clean_local_pdb(req: PrepareReceptorRequest, clean_pdb: str, *, edit: bool = False,
                    remove_hetero_codes: tuple[str, ...] = (), remove_explicit_hydrogens: bool = False) -> dict:
    pdb_path = req.pdb_path
    # Step 1: Read and clean PDB
    kept_lines: list[str] = []
    removed_waters = 0
    removed_ligands = 0
    removed_ions = 0
    removed_targeted_hetero = 0
    removed_hydrogens = 0
    models_detected = 0
    first_model_complete = False
    processing_model = True
    kept_atom_records = 0
    kept_hetero_residues: set[str] = set()
    kept_serials: set[str] = set()
    connectivity: list[list[str]] = []
    known_ions = {"NA", "CL", "MG", "ZN", "CA", "FE", "MN", "K", "NI", "CU", "CO", "CD", "HG"}

    with open(pdb_path, "r", encoding="utf-8-sig" if edit else None) as f:
        for line in f:
            tag = line[:6].strip()
            if edit and tag == "CONECT":
                payload = line.rstrip("\r\n")
                connectivity.append([payload[i:i + 5] for i in range(6, len(payload), 5)])
                continue
            if tag == "MODEL":
                models_detected += 1
                processing_model = models_detected == 1
                continue

            if tag == "ENDMDL":
                if models_detected == 1 and processing_model:
                    first_model_complete = True
                    processing_model = False
                continue

            if first_model_complete and models_detected:
                if tag == "END":
                    kept_lines.append(line)
                continue

            if not processing_model:
                continue

            if not line.startswith(("ATOM  ", "HETATM", "TER", "END")):
                if line.startswith(("HEADER", "TITLE", "REMARK", "CRYST1")):
                    kept_lines.append(line)
                continue

            if line.startswith(("TER", "END")):
                kept_lines.append(line)
                continue

            resname = line[17:20].strip()
            chain = line[21].strip()

            # Filter by chain
            if req.keep_chain and chain != req.keep_chain:
                continue

            # Remove waters (HOH/WAT/DOD/SOL/TIP3/TP3)
            _WATER_RESIDUES = {"HOH", "WAT", "DOD", "SOL", "TIP3", "TP3"}
            if req.remove_water and resname in _WATER_RESIDUES:
                removed_waters += 1
                continue

            # Remove ligands
            if req.remove_ligands and line.startswith("HETATM") and resname not in known_ions and resname not in _WATER_RESIDUES:
                removed_ligands += 1
                continue

            # Remove ions
            if req.remove_ions and resname in known_ions:
                removed_ions += 1
                continue

            if line.startswith("HETATM") and resname in remove_hetero_codes:
                removed_targeted_hetero += 1
                continue

            if remove_explicit_hydrogens and line[76:78].strip().upper() in {"H", "D"}:
                removed_hydrogens += 1
                continue

            if line.startswith(("ATOM  ", "HETATM")):
                kept_atom_records += 1
                if edit:
                    kept_serials.add(line[6:11])
                if line.startswith("HETATM") and resname not in _WATER_RESIDUES:
                    kept_hetero_residues.add(resname)

            kept_lines.append(line)

    if kept_atom_records == 0:
        raise HTTPException(status_code=400, detail="No atoms remained after cleaning — check filters")

    if edit and connectivity:
        linked = []
        for root, *neighbors in (row for row in connectivity if row):
            targets = [serial for serial in neighbors if serial in kept_serials]
            if root in kept_serials and targets:
                linked.append("CONECT" + root + "".join(targets) + "\n")
        end_at = next((i for i, line in enumerate(kept_lines) if line.strip() == "END"), len(kept_lines))
        kept_lines[end_at:end_at] = linked

    with open(clean_pdb, "w", encoding="utf-8" if edit else None, newline="\n" if edit else None) as f:
        f.writelines(kept_lines)

    integrity = compare_integrity(pdb_path, clean_pdb)
    warnings: list[str] = []
    if models_detected > 1:
        warnings.append(f"Source contains {models_detected} MODEL sections; only the first model was {'edited' if edit else 'prepared'}.")
    if req.keep_chain:
        warnings.append(f"Only chain {req.keep_chain} was retained." if edit else f"Only chain {req.keep_chain} was retained for receptor preparation.")
    if removed_ligands:
        warnings.append(f"Removed {removed_ligands} ligand/cofactor atom records before docking receptor preparation.")
    if removed_ions:
        warnings.append(f"Removed {removed_ions} ion atom records; metal-dependent sites may require manual treatment.")
    if kept_hetero_residues and not edit:
        warnings.append(
            "Kept HETATM residue(s) in the clean PDB, but Meeko receptor PDBQT preparation may omit unsupported cofactors: "
            + ", ".join(sorted(kept_hetero_residues))
        )

    return dict(removed_waters=removed_waters, removed_ligands=removed_ligands, removed_ions=removed_ions,
                removed_targeted_hetero=removed_targeted_hetero, removed_hydrogens=removed_hydrogens,
                integrity=integrity, warnings=warnings, models_detected=models_detected)


def prepare_local_pdb(req: PrepareReceptorRequest, clean_pdb: str, output_pdbqt: str) -> PrepareReceptorResponse:
    cleaning = clean_local_pdb(req, clean_pdb)
    removed_waters, removed_ligands, removed_ions, integrity, warnings, models_detected = (
        cleaning[key] for key in ("removed_waters", "removed_ligands", "removed_ions", "integrity", "warnings", "models_detected")
    )
    # Step 2: Convert to rigid receptor PDBQT with Meeko only. A failed
    # preparation must never silently switch engines or return a stale output.
    prep_engine = "meeko"
    if os.path.exists(output_pdbqt):
        os.remove(output_pdbqt)
    try:
        prep_report = prepare_receptor_pdbqt(clean_pdb, output_pdbqt)
        if prep_report["skipped_residues"]:
            warnings.append("Meeko skipped unsupported residues: " + ", ".join(prep_report["skipped_residues"]))
    except Exception as meeko_error:
        raise HTTPException(
            status_code=500,
            detail=(
                "Meeko receptor preparation failed; no Open Babel fallback is enabled. "
                f"The source PDB was not modified. Reason: {meeko_error}"
            ),
        ) from meeko_error

    if not os.path.isfile(output_pdbqt):
        raise HTTPException(status_code=500, detail="PDBQT output not created")

    return PrepareReceptorResponse(
        output_path=output_pdbqt,
        clean_pdb_path=clean_pdb,
        removed_waters=removed_waters,
        removed_ligands=removed_ligands,
        removed_ions=removed_ions,
        message=(
            f"Receptor prepared with {prep_engine}: removed {removed_waters} waters, {removed_ligands} ligand atoms, {removed_ions} ions"
            + (f", kept first of {models_detected} models" if models_detected > 1 else "")
        ),
        integrity=integrity,
        prep_engine=prep_engine,
        warnings=warnings,
    )
