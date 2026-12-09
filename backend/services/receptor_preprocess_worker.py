"""Isolated, local entry point for the optional receptor preprocessing tools."""

from importlib.metadata import PackageNotFoundError, version
import json
from pathlib import Path
import sys


SUPPORTED_VERSIONS = {"pdbfixer": "1.12.0", "openmm": "8.6.1", "pdb2pqr": "3.6.2", "propka": "3.5.1"}


class WorkerError(ValueError):
    pass


def capabilities(check_imports=False):
    found = {}
    for module, target in SUPPORTED_VERSIONS.items():
        try:
            found[module] = version(module) == target
        except PackageNotFoundError:
            found[module] = False
    result = {"pdbfixer": found["pdbfixer"] and found["openmm"],
              "pdb2pqr": found["pdb2pqr"] and found["propka"]}
    if check_imports:
        if result["pdbfixer"]:
            try:
                from openmm import Platform
                from pdbfixer import PDBFixer  # noqa: F401
                Platform.getPlatformByName("Reference")
            except Exception:
                result["pdbfixer"] = False
        if result["pdb2pqr"]:
            try:
                from pdb2pqr.main import main  # noqa: F401
                import propka  # noqa: F401
            except Exception:
                result["pdb2pqr"] = False
    return result


def fix_pdb(profile, source, destination):
    from openmm import Platform
    from openmm.app import PDBFile
    from pdbfixer import PDBFixer

    if not profile["add_hydrogens"] and profile["ph"] != 7.0:
        raise WorkerError("pH selection requires hydrogen addition")

    class OfflinePdbFixer(PDBFixer):
        def _downloadCCDDefinition(self, residueName):
            raise WorkerError("PDBFixer requires an external residue definition for this input. "
                              "Choose a supported local residue, remove unsupported heterogens, or disable hydrogen addition.")

    fixer = OfflinePdbFixer(filename=str(source), platform=Platform.getPlatformByName("Reference"))
    fixer.findMissingResidues()
    fixer.missingResidues = {}
    effective = ["platform=Reference", "add_missing_residues=false", "external_residue_definitions=false"]
    if profile["replace_nonstandard"]:
        fixer.findNonstandardResidues()
        fixer.replaceNonstandardResidues()
        effective.append("replace_nonstandard=true")
    if profile["heterogens"] != "keep":
        fixer.removeHeterogens(keepWater=profile["heterogens"] == "water")
    effective.append(f"heterogens={profile['heterogens']}")
    if profile["add_heavy"]:
        fixer.findMissingAtoms()
        fixer.addMissingAtoms(seed=42)
        effective.extend(("add_missing_heavy=true", "heavy_atom_seed=42"))
    if profile["add_hydrogens"]:
        fixer.addMissingHydrogens(profile["ph"])
        effective.append(f"add_hydrogens_ph={profile['ph']:g}")
    with destination.open("w", encoding="ascii") as stream:
        PDBFile.writeFile(fixer.topology, fixer.positions, stream, keepIds=True)
    return effective


def _worker():
    operation = sys.argv[1]
    if operation == "probe":
        return {"available": capabilities(check_imports=True)}
    if operation not in {"pdbfixer", "pdb2pqr"} or not capabilities().get(operation):
        raise WorkerError("The configured runtime no longer matches Helix's pinned tool versions.")
    if operation == "pdbfixer":
        profile = json.loads(Path("profile.json").read_text(encoding="ascii"))
        return {"arguments": fix_pdb(profile, Path("source.pdb"), Path("derived.pdb"))}
    from pdb2pqr.main import main
    # Match pdb2pqr's module CLI without invoking another interpreter.
    sys.argv = ["pdb2pqr", *sys.argv[2:], "source.pdb", "derived.pqr"]
    main()
    return {}


if __name__ == "__main__":
    try:
        result = _worker()
    except WorkerError as exc:
        result = {"error": str(exc)}
    Path("worker-result.json").write_text(json.dumps(result), encoding="ascii")
