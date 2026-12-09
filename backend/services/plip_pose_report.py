"""Check real PLIP report endpoints against the exact pose projection."""

import math
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from backend.services.plip_report import PlipContact, PlipReportError, PlipSiteReport, parse_plip_site

if TYPE_CHECKING:
    from backend.services.plip_pose_input import PlipPoseInput


# The last five classes passed native PLIP with controlled, seeded pose geometry.
# This is a report integration check, not a finding from a docking experiment.
POSE_VERIFIED_CLASSES = (
    "hydrophobic_interaction", "pi_stack", "hydrogen_bond", "salt_bridge",
    "pi_cation_interaction", "halogen_bond", "water_bridge", "metal_complex",
)
_WATER_RESIDUES = frozenset({"HOH", "WAT", "H2O", "DOD"})
_METALS = frozenset({"ZN", "FE", "MN", "MG", "CA", "CU", "NI", "CO"})


@dataclass(frozen=True)
class _PoseAtom:
    element: str
    point: tuple[float, float, float]
    residue: tuple[str, str, str, str]
    record: str = "ATOM"
    altloc: str = ""
    charge: str = ""


def _pose_atoms(data: bytes) -> dict[int, _PoseAtom]:
    atoms: dict[int, _PoseAtom] = {}
    for line in data.decode("ascii").splitlines():
        if line.startswith(("ATOM  ", "HETATM")):
            serial = int(line[6:11])
            if serial in atoms:
                raise PlipReportError("The pose projection contains a duplicate atom ID")
            atoms[serial] = _PoseAtom(
                line[76:78].strip().upper(),
                (float(line[30:38]), float(line[38:46]), float(line[46:54])),
                (line[17:20].strip(), line[21].strip(), line[22:26].strip(), line[26].strip()),
                line[:6].strip(), line[16].strip(), line[78:80].strip(),
            )
    return atoms


def _prerequisites(atoms: dict[int, _PoseAtom], ligand: set[int]) -> tuple[tuple[str, str], ...]:
    """Only report provable input absences; presence is not sufficient for detection."""
    missing = []
    if not any(i not in ligand and atom.element == "O" and atom.residue[0] in _WATER_RESIDUES
               for i, atom in atoms.items()):
        missing.append(("water_bridge", "No water oxygen was retained in the input."))
    if not any(atom.element in _METALS for i, atom in atoms.items() if i in ligand):
        missing.append(("metal_complex", "The selected PLIP ligand site contains no supported metal."))
    if not any(atom.element == "H" for atom in atoms.values()):
        missing.append(("hydrogen_bond", "The input has no explicit hydrogens; this method does not add them."))
    return tuple(missing)


def unmet_input_prerequisites(source: "PlipPoseInput") -> tuple[tuple[str, str], ...]:
    return _prerequisites(_pose_atoms(source.data), set(source.ligand_serials))


def _centroid(atoms: dict[int, _PoseAtom], indices) -> tuple[float, float, float]:
    return tuple(math.fsum(atoms[i].point[axis] for i in indices) / len(indices) for axis in range(3))


def validate_pose_report(xml: bytes, source: "PlipPoseInput") -> PlipSiteReport:
    report = parse_plip_site(xml, expected_site=source.site, expected_inchikey=source.inchikey)
    return _validate_endpoints(report, _pose_atoms(source.data), set(source.ligand_serials))


def _validate_endpoints(report: PlipSiteReport, atoms: dict[int, _PoseAtom], ligand: set[int], *,
                        excluded_partners: frozenset[int] = frozenset()) -> PlipSiteReport:
    if not ligand or not ligand <= atoms.keys():
        raise PlipReportError("The input pose lacks its projected ligand atoms")
    heavy = {serial for serial in ligand if atoms[serial].element != "H"}
    if report.ligand_map is None or set(report.ligand_map) != heavy:
        raise PlipReportError("PLIP ligand atom IDs do not match the posed heavy atoms")

    def endpoint(contact: PlipContact, ids: str, xyz: str, side: str, count: int | None,
                 elements: frozenset[str] | None = None):
        indices = dict(contact.atom_indices).get(ids, ())
        point = dict(contact.coordinates)[xyz]
        domain = heavy if side == "ligand" else atoms.keys() - ligand - excluded_partners
        if (not indices or (count is not None and len(indices) != count)
            or len(set(indices)) != len(indices) or not set(indices) <= domain):
            raise PlipReportError("A PLIP contact references atoms outside its attributed molecule")
        centroid = _centroid(atoms, indices)
        if any(abs(a - b) > .0011 for a, b in zip(centroid, point, strict=True)):
            raise PlipReportError("PLIP atom or centroid coordinates do not match the saved pose")
        if elements is not None and any(atoms[i].element not in elements for i in indices):
            raise PlipReportError("PLIP contact atom elements do not match the reported endpoint")
        if side == "water":
            if any(atoms[i].residue[0] not in _WATER_RESIDUES for i in indices):
                raise PlipReportError("A PLIP water endpoint does not refer to water in the input")
            return
        # PLIP does not expose a PDB insertion code in these XML fields. Refuse
        # to attribute a contact by a truncated residue label in that case.
        attrs = dict(contact.attributes)
        suffix = "_lig" if side == "ligand" else ""
        keys = tuple(key + suffix for key in ("restype", "reschain", "resnr"))
        if not set(keys) <= attrs.keys():
            raise PlipReportError("PLIP contact lacks residue labels")
        label = tuple(attrs[key] for key in keys)
        if any(atoms[i].residue != (*label, "") for i in indices):
            raise PlipReportError("PLIP residue labels do not identify the projected contact atoms")

    def flag(contact: PlipContact, name: str) -> bool:
        value = dict(contact.attributes).get(name)
        if value not in {"True", "False"}:
            raise PlipReportError(f"PLIP direction field {name} is not a boolean")
        return value == "True"

    for contact in report.contacts:
        kind = contact.kind
        if kind == "hydrophobic_interaction":
            endpoint(contact, "ligcarbonidx", "ligcoo", "ligand", 1, frozenset({"C"}))
            endpoint(contact, "protcarbonidx", "protcoo", "protein", 1, frozenset({"C"}))
        elif kind in ("pi_stack", "salt_bridge", "pi_cation_interaction"):
            if kind == "salt_bridge":
                flag(contact, "protispos")
            elif kind == "pi_cation_interaction":
                flag(contact, "protcharged")
            endpoint(contact, "lig_idx_list", "ligcoo", "ligand", None)
            endpoint(contact, "prot_idx_list", "protcoo", "protein", None)
        elif kind in ("hydrogen_bond", "water_bridge"):
            donor, acceptor = (("donoridx", "acceptoridx") if kind == "hydrogen_bond"
                               else ("donor_idx", "acceptor_idx"))
            lig_id, prot_id = (acceptor, donor) if flag(contact, "protisdon") else (donor, acceptor)
            endpoint(contact, lig_id, "ligcoo", "ligand", 1)
            endpoint(contact, prot_id, "protcoo", "protein", 1)
            if kind == "water_bridge":
                endpoint(contact, "water_idx", "watercoo", "water", 1, frozenset({"O"}))
        elif kind == "halogen_bond":
            endpoint(contact, "don_idx", "ligcoo", "ligand", 1, frozenset({"F", "CL", "BR", "I"}))
            endpoint(contact, "acc_idx", "protcoo", "protein", 1, frozenset({"O", "N", "S"}))
        elif kind == "metal_complex":
            attrs = dict(contact.attributes)
            # PLIP attaches these rows to a metal-containing ligand site. A
            # crystal metal site cannot be attributed to a different docked ligand.
            metal_type = attrs.get("metal_type", "").upper()
            if metal_type not in _METALS:
                raise PlipReportError("PLIP metal type is outside the supported projection elements")
            endpoint(contact, "metal_idx", "metalcoo", "ligand", 1, frozenset({metal_type}))
            location = attrs.get("location")
            if location in {"protein.sidechain", "protein.mainchain"}:
                endpoint(contact, "target_idx", "targetcoo", "protein", 1)
            elif location == "water":
                endpoint(contact, "target_idx", "targetcoo", "water", 1, frozenset({"O"}))
            elif location == "ligand":
                endpoint(contact, "target_idx", "targetcoo", "ligand", 1)
            else:
                raise PlipReportError("PLIP metal target location is not recognized")
        else:
            raise PlipReportError(f"No pose-validated endpoint mapping for PLIP class {contact.kind}")
    return report


@dataclass(frozen=True)
class CheckedPlipSite:
    report: PlipSiteReport
    origin: str
    center: tuple[float, float, float]
    unmet_prerequisites: tuple[tuple[str, str], ...]


def _retained_groups(atoms: dict[int, _PoseAtom], docked: set[int]) -> dict[str, set[int]]:
    groups: dict[tuple[str, ...], set[int]] = {}
    for serial, atom in atoms.items():
        groups.setdefault(atom.residue, set()).add(serial)
    insertion_labels = {residue[:3] for residue in groups if residue[3]}
    return {":".join(residue[:3]): serials for residue, serials in groups.items()
            if not residue[3] and residue[0] not in _WATER_RESIDUES and not serials.intersection(docked)
            and all(atoms[i].record == "HETATM" and not atoms[i].altloc for i in serials)
            and residue[:3] not in insertion_labels}


def retained_reference_keys(source: "PlipPoseInput", reference_molecules) -> dict[str, str]:
    """Bind explicit 3D reference chemistry by a bijection of elements and coordinates.

    The reference is not inferred from PDBQT partial charges or PLIP output.
    Reject coincident atom matches and references that disagree about a site.
    """
    from rdkit import Chem
    from rdkit.Chem import inchi

    atoms = _pose_atoms(source.data)
    groups = _retained_groups(atoms, set(source.ligand_serials))
    found: dict[str, set[str]] = {}
    for molecule in reference_molecules:
        if (molecule is None or molecule.GetNumConformers() != 1 or not molecule.GetConformer().Is3D()
                or len(Chem.GetMolFrags(molecule)) != 1):
            raise PlipReportError("Use a single-molecule 3D SDF reference for a retained site.")
        conformer = molecule.GetConformer()
        heavy = [(atom.GetSymbol().upper(), tuple(conformer.GetAtomPosition(atom.GetIdx())))
                 for atom in molecule.GetAtoms() if atom.GetAtomicNum() > 1]
        if not heavy or len(heavy) > 512 or any(not math.isfinite(x) for _, point in heavy for x in point):
            raise PlipReportError("Retained-site reference coordinates or atom count are invalid.")
        matches = []
        for site, serials in groups.items():
            ids = {i for i in serials if atoms[i].element != "H"}
            if len(ids) != len(heavy):
                continue
            used = set()
            for element, coords in heavy:
                candidates = [i for i in ids if atoms[i].element == element and all(
                    abs(a-b) <= .0011 for a, b in zip(coords, atoms[i].point, strict=True))]
                if len(candidates) != 1 or candidates[0] in used:
                    break
                used.add(candidates[0])
            if used == ids:
                matches.append(site)
        key = inchi.MolToInchiKey(molecule)
        if len(matches) != 1 or not key:
            raise PlipReportError("The 3D SDF reference must match exactly one retained site's heavy atoms.")
        found.setdefault(matches[0], set()).add(key)
    if any(len(keys) != 1 for keys in found.values()):
        raise PlipReportError("The retained-site references disagree about the same site's chemistry.")
    return {site: next(iter(keys)) for site, keys in found.items()}


def checked_plip_sites(xml: bytes, source: "PlipPoseInput", primary: PlipSiteReport, *,
                       retained_references: dict[str, str] | None = None
                       ) -> tuple[tuple[CheckedPlipSite, ...], tuple[tuple[str, str], ...]]:
    """Find secondaries using the checked projection, not identifiers supplied by XML alone.

    Organic reference keys must come from independently verified, atom-matched
    structure inputs. Without a reference, PDBQT does not establish bond orders.
    """
    from rdkit import Chem
    from rdkit.Chem import inchi
    from backend.services.plip_report import plip_site_labels

    atoms = _pose_atoms(source.data)
    docked = set(source.ligand_serials)
    groups = _retained_groups(atoms, docked)
    checked = [CheckedPlipSite(primary, "docked_pose", _centroid(atoms, primary.ligand_map),
                              _prerequisites(atoms, docked))]
    unavailable = []
    references = retained_references or {}
    for label in plip_site_labels(xml):
        if label == primary.site:
            continue
        indices = groups.get(label)
        if not indices:
            unavailable.append((label, "PLIP site does not match one unambiguous retained residue."))
            continue
        first = atoms[min(indices)]
        key = references.get(label)
        if len(indices) == 1 and first.element in _METALS and first.residue[0] == first.element:
            if first.charge and not re.fullmatch(r"[1-9][+-]", first.charge):
                unavailable.append((label, "The retained metal charge field is not supported."))
                continue
            charge = first.charge[::-1] if first.charge else ""
            # Use the exact molecular representation sent to PLIP. No charge
            # is assumed for a blank field; this is not an oxidation-state claim.
            metal = Chem.MolFromSmiles(f"[{first.element.title()}{charge}]")
            key = inchi.MolToInchiKey(metal) if metal else None
        if not key:
            unavailable.append((label, "No independent chemical reference for this retained site."))
            continue
        try:
            report = parse_plip_site(xml, expected_site=label, expected_inchikey=key)
            _validate_endpoints(report, atoms, indices, excluded_partners=frozenset(docked))
        except PlipReportError as exc:
            unavailable.append((label, str(exc)))
            continue
        checked.append(CheckedPlipSite(report, "retained_site", _centroid(atoms, report.ligand_map),
                                       _prerequisites(atoms, indices)))
    return tuple(checked), tuple(unavailable)
