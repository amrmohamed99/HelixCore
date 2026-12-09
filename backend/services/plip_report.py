"""Read a pinned external PLIP report without linking or executing PLIP."""

from dataclasses import dataclass
from hashlib import sha256
import math
import re
from xml.etree import ElementTree as ET


SUPPORTED_VERSION = "3.0.1"
MAX_XML_BYTES = 4 * 1024 * 1024
MAX_SITE_CONTACTS = 10_000
INCHI_KEY = re.compile(r"[A-Z]{14}-[A-Z]{10}-[A-Z]")
SITE = re.compile(r"[A-Z0-9]{1,3}:[A-Za-z0-9]?:-?[0-9]{1,4}")

# XML names are retained because each contact has different metrics and endpoints.
GROUPS = {
    "hydrophobic_interactions": ("hydrophobic_interaction", ("dist",), ("ligcoo", "protcoo")),
    "hydrogen_bonds": ("hydrogen_bond", ("dist_h-a", "dist_d-a", "don_angle"), ("ligcoo", "protcoo")),
    "water_bridges": ("water_bridge", ("dist_a-w", "dist_d-w", "don_angle", "water_angle"), ("ligcoo", "protcoo", "watercoo")),
    "salt_bridges": ("salt_bridge", ("dist",), ("ligcoo", "protcoo")),
    "pi_stacks": ("pi_stack", ("centdist", "angle", "offset"), ("ligcoo", "protcoo")),
    "pi_cation_interactions": ("pi_cation_interaction", ("dist", "offset"), ("ligcoo", "protcoo")),
    "halogen_bonds": ("halogen_bond", ("dist", "don_angle", "acc_angle"), ("ligcoo", "protcoo")),
    "metal_complexes": ("metal_complex", ("dist", "rms"), ("metalcoo", "targetcoo")),
}
ATOM_FIELDS = frozenset({
    "ligcarbonidx", "protcarbonidx", "donoridx", "acceptoridx", "donor_idx", "acceptor_idx",
    "don_idx", "acc_idx", "water_idx", "metal_idx", "target_idx",
})
ATOM_LISTS = frozenset({"lig_idx_list", "prot_idx_list"})


class PlipReportError(ValueError):
    """The report cannot be attributed to the requested ligand/method."""


@dataclass(frozen=True)
class PlipContact:
    kind: str
    source_id: int
    metrics: tuple[tuple[str, float], ...]
    coordinates: tuple[tuple[str, tuple[float, float, float]], ...]
    atom_indices: tuple[tuple[str, tuple[int, ...]], ...]
    attributes: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class PlipSiteReport:
    version: str
    site: str
    inchikey: str
    xml_sha256: str
    contacts: tuple[PlipContact, ...]
    ligand_map: tuple[int, ...] | None = None


def _unique(parent, tag):
    nodes = parent.findall(tag)
    if len(nodes) != 1:
        raise PlipReportError(f"Expected one PLIP {tag} field")
    return nodes[0]


def _value(node):
    if len(node):
        raise PlipReportError(f"Unexpected PLIP {node.tag} children")
    return (node.text or "").strip()


def _int(value):
    if not re.fullmatch(r"[0-9]{1,9}", value, flags=re.ASCII) or int(value) <= 0:
        raise PlipReportError("Invalid PLIP contact or atom index")
    return int(value)


def _float(value):
    try:
        number = float(value)
    except ValueError as exc:
        raise PlipReportError("Invalid PLIP numeric field") from exc
    if not math.isfinite(number):
        raise PlipReportError("Non-finite PLIP numeric field")
    return number


def _contact(row, expected_tag, metric_names, point_names):
    if row.tag != expected_tag:
        raise PlipReportError("Unexpected PLIP contact tag")
    tags = [field.tag for field in row]
    if len(tags) != len(set(tags)):
        raise PlipReportError("Duplicate PLIP contact fields")
    metrics = tuple((tag, _float(_value(_unique(row, tag)))) for tag in metric_names)
    coordinates = tuple(
        (tag, tuple(_float(_value(_unique(_unique(row, tag), axis))) for axis in "xyz"))
        for tag in point_names
    )
    atom_indices, attributes = [], []
    for field in row:
        if field.tag in ATOM_FIELDS:
            atom_indices.append((field.tag, (_int(_value(field)),)))
        elif field.tag in ATOM_LISTS:
            if any(node.tag != "idx" for node in field):
                raise PlipReportError("Unexpected PLIP atom group fields")
            atom_indices.append((field.tag, tuple(_int(_value(node)) for node in field)))
        elif field.tag not in metric_names and field.tag not in point_names:
            attributes.append((field.tag, _value(field)))
    return PlipContact(expected_tag, _int(row.get("id", "")), metrics, coordinates, tuple(atom_indices), tuple(attributes))


def _xml_root(xml: bytes) -> ET.Element:
    if not xml or len(xml) > MAX_XML_BYTES:
        raise PlipReportError("PLIP XML is empty or too large")
    try:
        # Force UTF-8 before checking for declarations; no DTD, entities, XInclude or network resolution.
        text = xml.decode("utf-8-sig")
        if "<!" in text or "\x00" in text:
            raise PlipReportError("PLIP XML declarations and entities are not supported")
        root = ET.fromstring(text)
    except (ET.ParseError, UnicodeError) as exc:
        raise PlipReportError("Invalid PLIP XML") from exc
    if root.tag != "report":
        raise PlipReportError("Not a PLIP report")
    if _value(_unique(root, "plipversion")) != SUPPORTED_VERSION:
        raise PlipReportError("PLIP XML version has not been verified")
    return root


def _site_label(ids):
    return ":".join(_value(_unique(ids, field)) for field in ("hetid", "chain", "position"))


def plip_site_labels(xml: bytes) -> tuple[str, ...]:
    """Enumerate syntactically valid labels; they are not validated site identities."""
    labels = (_site_label(_unique(site, "identifiers")) for site in _xml_root(xml).findall("bindingsite"))
    return tuple(dict.fromkeys(label for label in labels if SITE.fullmatch(label)))


def parse_plip_site(xml: bytes, *, expected_site: str, expected_inchikey: str) -> PlipSiteReport:
    """Validate site and chemistry; the caller must independently bind the XML to exact input bytes."""
    if not SITE.fullmatch(expected_site):
        raise PlipReportError("Invalid expected ligand site")
    if not INCHI_KEY.fullmatch(expected_inchikey):
        raise PlipReportError("A validated source ligand InChIKey is required")
    root = _xml_root(xml)
    matches = []
    for site in root.findall("bindingsite"):
        ids = _unique(site, "identifiers")
        primary = _site_label(ids)
        members = tuple(":".join(part.strip() for part in _value(item).split(":"))
                        for item in _unique(ids, "members").findall("member"))
        if expected_site == primary or expected_site in members:
            if primary != expected_site or members != (expected_site,) or _value(_unique(ids, "composite")) != "False":
                raise PlipReportError("PLIP site is absent or composite")
            matches.append((site, ids))
    if len(matches) != 1:
        raise PlipReportError("Expected one exact PLIP ligand site")
    site, ids = matches[0]
    key = _value(_unique(ids, "inchikey"))
    if key != expected_inchikey:
        raise PlipReportError("PLIP ligand chemical identity differs from the validated source")
    interactions = _unique(site, "interactions")
    if sorted(group.tag for group in interactions) != sorted(GROUPS):
        raise PlipReportError("PLIP interaction groups differ from the verified schema")
    rows = []
    for group in interactions:
        if len(group) > MAX_SITE_CONTACTS - len(rows):
            raise PlipReportError("PLIP site has too many contacts")
        contacts = tuple(_contact(row, *GROUPS[group.tag]) for row in group)
        if len({contact.source_id for contact in contacts}) != len(contacts):
            raise PlipReportError("Duplicate PLIP contact identity")
        rows.extend(contacts)
    mappings = site.findall("mappings")
    ligand_map = None
    if mappings:
        mapping = _value(_unique(_unique(site, "mappings"), "smiles_to_pdb"))
        if mapping:
            pairs = []
            for pair in mapping.split(","):
                if pair.count(":") != 1:
                    raise PlipReportError("Invalid PLIP ligand atom mapping")
                pairs.append(tuple(_int(value) for value in pair.split(":")))
            indices, ligand_map = (tuple(values) for values in zip(*pairs, strict=True))
            if len(set(indices)) != len(indices) or len(set(ligand_map)) != len(ligand_map):
                raise PlipReportError("Duplicate PLIP ligand atom mapping")
    return PlipSiteReport(SUPPORTED_VERSION, expected_site, key, sha256(xml).hexdigest(), tuple(rows), ligand_map)
