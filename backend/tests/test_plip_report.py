from hashlib import sha256
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from backend.services.plip_report import GROUPS, PlipReportError, parse_plip_site


BENZAMIDINE = "PXXJHWLDUBFPOL-UHFFFAOYSA-N"
ZINC = "HCHKCACWOHOZIP-UHFFFAOYSA-N"


def report_with_site(*, site="LIG:Z:1", key=BENZAMIDINE, rows=True):
    root = ET.Element("report")
    ET.SubElement(root, "plipversion").text = "3.0.1"
    binding = ET.SubElement(root, "bindingsite")
    identifiers = ET.SubElement(binding, "identifiers")
    for name, value in zip(("hetid", "chain", "position"), site.split(":"), strict=True):
        ET.SubElement(identifiers, name).text = value
    ET.SubElement(identifiers, "inchikey").text = key
    ET.SubElement(identifiers, "composite").text = "False"
    ET.SubElement(ET.SubElement(identifiers, "members"), "member").text = site
    groups = ET.SubElement(binding, "interactions")
    for group, (tag, metrics, points) in GROUPS.items():
        contacts = ET.SubElement(groups, group)
        if not rows:
            continue
        row = ET.SubElement(contacts, tag, id="1")
        for metric in metrics:
            ET.SubElement(row, metric).text = "3.75"
        for point in points:
            coordinate = ET.SubElement(row, point)
            for axis, value in zip("xyz", ("0", "-3.25", "2"), strict=True):
                ET.SubElement(coordinate, axis).text = value
        ET.SubElement(row, "resnr").text = "99"
        if group in ("pi_stacks", "pi_cation_interactions"):
            indices = ET.SubElement(row, "lig_idx_list")
            for value in ("57", "58", "59"):
                ET.SubElement(indices, "idx").text = value
        if group == "metal_complexes":
            ET.SubElement(row, "metal_idx").text = "91"
            ET.SubElement(row, "target_idx").text = "53"
            ET.SubElement(row, "geometry").text = "tetrahedral"
    return root


def test_contact_groups_keep_native_metrics_coordinates_and_ids():
    xml = ET.tostring(report_with_site())
    report = parse_plip_site(xml, expected_site="LIG:Z:1", expected_inchikey=BENZAMIDINE)
    assert report.xml_sha256 == sha256(xml).hexdigest()
    assert report.version == "3.0.1"
    assert [row.kind for row in report.contacts] == [data[0] for data in GROUPS.values()]
    stacked = next(row for row in report.contacts if row.kind == "pi_stack")
    assert dict(stacked.metrics) == {"centdist": 3.75, "angle": 3.75, "offset": 3.75}
    assert dict(stacked.coordinates)["ligcoo"] == (0, -3.25, 2)
    assert dict(stacked.atom_indices)["lig_idx_list"] == (57, 58, 59)
    metal = next(row for row in report.contacts if row.kind == "metal_complex")
    assert dict(metal.coordinates)["metalcoo"] == (0, -3.25, 2)
    assert dict(metal.atom_indices) == {"metal_idx": (91,), "target_idx": (53,)}
    assert dict(metal.attributes)["geometry"] == "tetrahedral"


def test_empty_site_is_distinct_from_missing_or_wrong_site():
    xml = ET.tostring(report_with_site(site="LIG: :1", rows=False))
    assert parse_plip_site(xml, expected_site="LIG::1", expected_inchikey=BENZAMIDINE).contacts == ()
    with pytest.raises(PlipReportError, match="exact PLIP ligand site"):
        parse_plip_site(xml, expected_site="LIG:Z:1", expected_inchikey=BENZAMIDINE)


@pytest.mark.parametrize("selected_first", [False, True])
def test_multi_site_selects_full_identity_and_never_borrows_another_sites_rows(selected_first):
    root = report_with_site(rows=False)
    unrelated = report_with_site(site="LIG:Y:1").find("bindingsite")
    root.insert(2 if selected_first else 1, unrelated)
    xml = ET.tostring(root)
    selected = parse_plip_site(xml, expected_site="LIG:Z:1", expected_inchikey=BENZAMIDINE)
    assert selected.xml_sha256 == sha256(xml).hexdigest()
    assert selected.contacts == ()
    other = parse_plip_site(xml, expected_site="LIG:Y:1", expected_inchikey=BENZAMIDINE)
    assert len(other.contacts) == len(GROUPS)
    ET.SubElement(unrelated.find("identifiers/members"), "member").text = "LIG:Z:1"
    with pytest.raises(PlipReportError, match="composite"):
        parse_plip_site(ET.tostring(root), expected_site="LIG:Z:1", expected_inchikey=BENZAMIDINE)


@pytest.mark.parametrize(("mutate", "message"), [
    (lambda node: setattr(node.find("plipversion"), "text", "2.3.0"), "version"),
    (lambda node: setattr(node.find(".//inchikey"), "text", ZINC), "chemical identity"),
    (lambda node: setattr(node.find(".//composite"), "text", "True"), "composite"),
    (lambda node: setattr(node.find(".//chain"), "text", "Q"), "composite"),
    (lambda node: node.append(node.find("bindingsite")), "exact PLIP ligand site"),
    (lambda node: setattr(node.find(".//centdist"), "text", "nan"), "Non-finite"),
    (lambda node: setattr(node.find(".//target_idx"), "text", "0"), "atom index"),
])
def test_reject_invalid_provenance_or_contact_payload(mutate, message):
    node = report_with_site()
    mutate(node)
    with pytest.raises(PlipReportError, match=message):
        parse_plip_site(ET.tostring(node), expected_site="LIG:Z:1", expected_inchikey=BENZAMIDINE)


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16-le"])
def test_reject_xml_entities(encoding):
    xml = b'<!DOCTYPE report [<!ENTITY entity "test">]><report>&entity;</report>'
    with pytest.raises(PlipReportError, match="entities"):
        parse_plip_site(xml.decode().encode(encoding), expected_site="LIG:Z:1", expected_inchikey=BENZAMIDINE)


def _endpoint_fixture(kind, reverse=False):
    from types import SimpleNamespace

    def atom(serial, label, chain, resnum, position, element):
        return f"HETATM{serial:5d} {element:>4s} {label:>3s} {chain}{resnum:4d}    {position:8.3f}{0:8.3f}{0:8.3f}{1:6.2f}{0:6.2f}{'':10}{element:>2s}"

    root = report_with_site(rows=False)
    site = root.find("bindingsite")
    group = next(group for group, spec in GROUPS.items() if spec[0] == kind)
    _, metric_names, point_names = GROUPS[group]
    row = ET.SubElement(site.find("interactions/" + group), kind, id="1")
    for metric in metric_names:
        ET.SubElement(row, metric).text = "1.5"
    for point in point_names:
        coordinate = ET.SubElement(row, point)
        x = {"ligcoo": 0, "protcoo": 3, "watercoo": 1.5, "metalcoo": 0, "targetcoo": 3}[point]
        for axis, value in zip("xyz", (x, 0, 0), strict=True):
            ET.SubElement(coordinate, axis).text = str(value)
    for name, value in {"restype": "ASP", "reschain": "A", "resnr": "7",
                        "restype_lig": "LIG", "reschain_lig": "Z", "resnr_lig": "1"}.items():
        ET.SubElement(row, name).text = value
    ligand_el, receptor_el = "N", "O"
    if kind in ("hydrogen_bond", "water_bridge"):
        donor, acceptor = (("donoridx", "acceptoridx") if kind == "hydrogen_bond"
                           else ("donor_idx", "acceptor_idx"))
        ET.SubElement(row, donor).text = "2" if reverse else "1"
        ET.SubElement(row, acceptor).text = "1" if reverse else "2"
        ET.SubElement(row, "protisdon").text = str(reverse)
        if kind == "water_bridge":
            ET.SubElement(row, "water_idx").text = "3"
    elif kind in ("salt_bridge", "pi_cation_interaction"):
        for name, idx in (("lig_idx_list", "1"), ("prot_idx_list", "2")):
            ET.SubElement(ET.SubElement(row, name), "idx").text = idx
        ET.SubElement(row, "protispos" if kind == "salt_bridge" else "protcharged").text = str(reverse)
    elif kind == "halogen_bond":
        ligand_el = "I"
        ET.SubElement(row, "don_idx").text = "1"
        ET.SubElement(row, "acc_idx").text = "2"
    elif kind == "metal_complex":
        ligand_el = "ZN"
        for name, value in {"metal_idx": "1", "metal_type": "Zn", "target_idx": "2",
                            "location": "protein.sidechain"}.items():
            ET.SubElement(row, name).text = value
    ET.SubElement(ET.SubElement(site, "mappings"), "smiles_to_pdb").text = "1:1"
    pdb = "\n".join([atom(1, "LIG", "Z", 1, 0, ligand_el), atom(2, "ASP", "A", 7, 3, receptor_el),
                    atom(3, "HOH", "A", 8, 1.5, "O")]).encode()
    return root, row, SimpleNamespace(data=pdb, site="LIG:Z:1", inchikey=BENZAMIDINE, ligand_serials=(1,))


@pytest.mark.parametrize(("kind", "reverse"), [
    ("hydrogen_bond", False), ("hydrogen_bond", True), ("water_bridge", False), ("water_bridge", True),
    ("salt_bridge", False), ("salt_bridge", True), ("pi_cation_interaction", False), ("pi_cation_interaction", True),
    ("halogen_bond", False), ("metal_complex", False),
])
def test_extended_endpoint_contract(kind, reverse):
    from backend.services.plip_pose_report import validate_pose_report
    xml, row, source = _endpoint_fixture(kind, reverse)
    assert validate_pose_report(ET.tostring(xml), source).contacts[0].kind == kind
    point = row.find("targetcoo" if kind == "metal_complex" else "protcoo")
    point.find("x").text = "9"
    with pytest.raises(PlipReportError, match="coordinates do not match"):
        validate_pose_report(ET.tostring(xml), source)


def test_water_and_metal_cannot_borrow_unrelated_atoms():
    from backend.services.plip_pose_report import validate_pose_report
    xml, _, source = _endpoint_fixture("water_bridge")
    source.data = source.data.replace(b"HOH", b"SER")
    with pytest.raises(PlipReportError, match="does not refer to water"):
        validate_pose_report(ET.tostring(xml), source)
    xml, row, source = _endpoint_fixture("metal_complex")
    row.find("metal_idx").text = "2"
    with pytest.raises(PlipReportError, match="outside its attributed molecule"):
        validate_pose_report(ET.tostring(xml), source)


def test_unmet_prerequisites_describe_input_not_contact_counts():
    from backend.services.plip_pose_report import unmet_input_prerequisites
    _, _, source = _endpoint_fixture("water_bridge")
    assert set(dict(unmet_input_prerequisites(source))) == {"metal_complex", "hydrogen_bond"}
    source.data = source.data.replace(b"HOH", b"SER")
    assert set(dict(unmet_input_prerequisites(source))) == {"metal_complex", "hydrogen_bond", "water_bridge"}
    _, _, source = _endpoint_fixture("metal_complex")
    assert "metal_complex" not in dict(unmet_input_prerequisites(source))


def test_runtime_fixed_arguments_and_provenance(monkeypatch):
    import sys
    from types import SimpleNamespace
    from backend.services import plip_runtime as runtime

    launcher = Path(sys.executable).resolve()
    monkeypatch.setenv("HELIX_PLIP", str(launcher))
    source = SimpleNamespace(data=b"local projection", pose_sha256="pose", conformer_sha256="conformer")
    receipt = object()
    visited = []

    def launch(argv, *, cwd, stderr):
        visited.append(cwd)
        assert argv == [str(launcher), *runtime.CLI_ARGS]
        assert stderr.writable()
        assert (cwd / "pose.pdb").read_bytes() == source.data
        assert not (cwd / "contacts.xml").exists()
        (cwd / "contacts.xml").write_bytes(b"<report/>")

    def accept(xml, input_pose):
        assert xml == b"<report/>" and input_pose is source
        return receipt

    monkeypatch.setattr(runtime, "_run_external", launch)
    monkeypatch.setattr(runtime, "validate_pose_report", accept)
    monkeypatch.setattr(runtime, "unmet_input_prerequisites", lambda source: (("water_bridge", "No water"),))
    result = runtime.run_plip(source)
    assert result.report is receipt
    assert result.input_sha256 == sha256(source.data).hexdigest()
    assert result.launcher_sha256 == runtime._file_sha256(launcher)
    assert result.pose_sha256 == "pose" and result.conformer_sha256 == "conformer"
    assert not result.unverified_classes
    assert set(result.pose_verified_classes) == {data[0] for data in GROUPS.values()}
    assert result.unmet_prerequisites == (("water_bridge", "No water"),)
    assert not visited[0].exists()


@pytest.mark.parametrize("outcome", ["timeout", "missing", "changed", "oversize"])
def test_runtime_errors_do_not_become_empty_results(monkeypatch, outcome):
    import sys
    from types import SimpleNamespace
    from backend.services import plip_runtime as runtime

    monkeypatch.setenv("HELIX_PLIP", sys.executable)
    source = SimpleNamespace(data=b"projection", site="LIG:Z:1", inchikey=BENZAMIDINE)

    def launch(argv, *, cwd, **kwargs):
        if outcome == "timeout":
            raise runtime.subprocess.TimeoutExpired(argv, 1)
        if outcome == "changed":
            (cwd / "pose.pdb").write_bytes(b"changed")
        if outcome == "oversize":
            (cwd / "contacts.xml").write_bytes(b"x" * (runtime.MAX_XML_BYTES + 8))

    monkeypatch.setattr(runtime, "_run_external", launch)
    error = PlipReportError if outcome == "oversize" else runtime.PlipExecutionError
    match = {"timeout": "time limit", "missing": "expected XML", "changed": "changed during", "oversize": "too large"}
    with pytest.raises(error, match=match[outcome]):
        runtime.run_plip(source)
    assert not runtime._run_lock.locked()


def test_runtime_inchikey_prerequisite_failure_is_actionable(monkeypatch):
    import sys
    from types import SimpleNamespace
    from backend.services import plip_runtime as runtime

    monkeypatch.setenv("HELIX_PLIP", sys.executable)

    def fail(argv, *, stderr, **kwargs):
        stderr.write(b"private diagnostic\nValueError: inchikey is not a recognised Open Babel format\n")
        raise runtime.subprocess.CalledProcessError(1, argv)

    monkeypatch.setattr(runtime, "_run_external", fail)
    with pytest.raises(runtime.PlipExecutionError, match="Open Babel build with InChI support") as caught:
        runtime.run_plip(SimpleNamespace(data=b"projection"))
    assert "private diagnostic" not in str(caught.value)
    assert not runtime._run_lock.locked()


@pytest.mark.parametrize("platform", ["linux", "win32", "darwin"])
def test_external_plip_environment_keeps_only_external_search_paths(tmp_path, monkeypatch, platform):
    import os
    from backend.services import plip_runtime as runtime

    bundled = tmp_path / "frozen"
    tools = tmp_path / "tools"
    external = tmp_path / "tools-user" / "lib"
    monkeypatch.setattr(runtime.sys, "platform", platform)
    monkeypatch.setattr(runtime.sys, "_MEIPASS", str(bundled), raising=False)
    monkeypatch.setenv("HELIX_TOOLS_DIR", str(tools))
    monkeypatch.setenv("BABEL_DATADIR", str(tools / "OpenBabel" / "data"))
    monkeypatch.setenv("BABEL_LIBDIR", str(external))
    contaminated = os.pathsep.join(map(str, (bundled / "lib", external, tools / "OpenBabel")))
    monkeypatch.setenv("PATH", contaminated)
    monkeypatch.setenv("LD_LIBRARY_PATH", contaminated)
    monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", str(external.parent) if platform == "linux" else "ignored")
    monkeypatch.setenv("DYLD_LIBRARY_PATH", contaminated)
    result = runtime._external_environment()
    assert result["PATH"] == result["DYLD_LIBRARY_PATH"] == str(external)
    assert result["LD_LIBRARY_PATH"] == str(external.parent if platform == "linux" else external)
    assert result["BABEL_LIBDIR"] == str(external)
    assert "BABEL_DATADIR" not in result
    assert os.environ["PATH"] == contaminated and "BABEL_DATADIR" in os.environ
    if platform == "linux":
        monkeypatch.delenv("LD_LIBRARY_PATH_ORIG")
        assert "LD_LIBRARY_PATH" not in runtime._external_environment()
