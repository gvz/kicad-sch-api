"""Round-trip and API tests for KiCad buses, bus entries and bus aliases.

Fixture provenance (tests/reference_kicad_projects/bus/bus.kicad_sch):
    The file was hand-written (a bus, two bus entries, two wires from the entry
    ends, a bus label and two member labels, plus a legacy ``bus_alias``) and
    normalised with ``kicad-cli sch upgrade --force`` (KiCad 10.0.4, format
    version 20260306), then checked with ``kicad-cli sch erc``. KiCad drops the
    ``bus_alias`` from the .kicad_sch when it rewrites the file (KiCad 10 keeps
    aliases in the project file), so the saved fixture has no ``bus_alias``.
    Legacy alias handling is therefore tested separately on an inline document.
    KiCad refuses to load a ``bus`` with more than two points, so the fixture
    bus has exactly two.
"""

import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List

import pytest
import sexpdata

import kicad_sch_api as ksa
from kicad_sch_api.core.parser import SExpressionParser
from kicad_sch_api.core.types import WireType

FIXTURE = Path(__file__).parent / "reference_kicad_projects" / "bus" / "bus.kicad_sch"
TRACKED = ("bus", "bus_entry", "wire", "label", "bus_alias")

LEGACY_ALIAS_DOC = """(kicad_sch
	(version 20250114)
	(generator "eeschema")
	(generator_version "9.0")
	(uuid "11111111-1111-4111-8111-111111111111")
	(paper "A4")
	(lib_symbols)
	(bus_alias "DATA"
		(members "D0" "D1")
	)
	(bus_alias "CTRL"
		(members "RD" "WR" "CS")
	)
	(sheet_instances
		(path "/"
			(page "1")
		)
	)
)
"""


def _normalise(node: Any) -> Any:
    """Turn a parsed s-expression into plain nested lists of strings and numbers.

    A ``(justify left bottom)`` is dropped: it is KiCad's default and the label
    writer always emits it, whereas KiCad omits it for the bus label.
    """
    if isinstance(node, list):
        return [
            _normalise(n)
            for n in node
            if not (
                isinstance(n, list)
                and [str(x) for x in n] == ["justify", "left", "bottom"]
            )
        ]
    if isinstance(node, sexpdata.Symbol):
        return str(node)
    if isinstance(node, float) and node.is_integer():
        return int(node)
    return node


def _tracked_elements(path: Path) -> List[str]:
    """Sorted, normalised repr of every top-level tracked element in a file."""
    tree = sexpdata.loads(path.read_text())
    found = []
    for item in tree[1:]:
        if isinstance(item, list) and item and str(item[0]) in TRACKED:
            found.append(repr(_normalise(item)))
    return sorted(found)


def test_kicad_saved_bus_round_trip(tmp_path: Path) -> None:
    """Load a KiCad-saved bus schematic, save it, compare the bus-related elements."""
    sch = ksa.load_schematic(str(FIXTURE))
    out = tmp_path / "bus.kicad_sch"
    sch.save(str(out))

    before = _tracked_elements(FIXTURE)
    after = _tracked_elements(out)
    assert sum(1 for e in before if e.startswith("['bus_entry'")) == 2
    assert sum(1 for e in before if e.startswith("['bus',")) == 1
    assert before == after


def test_bus_entry_negative_size_survives(tmp_path: Path) -> None:
    """Entry direction is the sign of size; it must survive a load/save cycle."""
    sch = ksa.load_schematic(str(FIXTURE))
    sizes = sorted((e.size.x, e.size.y) for e in sch.bus_entries)
    assert sizes == [(2.54, -2.54), (2.54, 2.54)]


def test_legacy_bus_alias_round_trip(tmp_path: Path) -> None:
    """Legacy (bus_alias NAME (members ...)) elements are parsed and written back."""
    src = tmp_path / "alias.kicad_sch"
    src.write_text(LEGACY_ALIAS_DOC)

    parser = SExpressionParser()
    data = parser.parse_file(src)
    assert data["bus_aliases"] == [
        {"name": "DATA", "members": ["D0", "D1"]},
        {"name": "CTRL", "members": ["RD", "WR", "CS"]},
    ]

    sch = ksa.load_schematic(str(src))
    out = tmp_path / "alias_out.kicad_sch"
    sch.save(str(out))
    assert _tracked_elements(src) == _tracked_elements(out)
    assert len(_tracked_elements(out)) == 2
    # Members must be quoted strings in the raw text (the normaliser hides the difference)
    text = out.read_text()
    assert '(members "D0" "D1")' in text
    assert '(members "RD" "WR" "CS")' in text


def test_bus_alias_member_with_special_characters(tmp_path: Path) -> None:
    """Member names containing spaces, parentheses or quotes stay valid s-expressions."""
    sch = ksa.create_schematic("alias_special")
    sch._data["bus_aliases"].append({"name": "ODD", "members": ["A 0", "B(1)", 'C"2']})
    out = tmp_path / "special.kicad_sch"
    sch.save(str(out))
    assert '(members "A 0" "B(1)" "C\\"2")' in out.read_text()
    data = SExpressionParser().parse_file(out)
    assert data["bus_aliases"] == [{"name": "ODD", "members": ["A 0", "B(1)", 'C"2']}]


def test_add_bus_and_entry_api(tmp_path: Path) -> None:
    """add_bus / add_bus_entry create elements that survive save and reload."""
    sch = ksa.create_schematic("bus_api")
    bus_uuid = sch.add_bus([(50.8, 50.8), (50.8, 63.5)])
    entry_uuid = sch.add_bus_entry((50.8, 53.34))
    assert bus_uuid and entry_uuid

    out = tmp_path / "api.kicad_sch"
    sch.save(str(out))

    reloaded = ksa.load_schematic(str(out))
    buses = [w for w in reloaded.wires if w.wire_type == WireType.BUS]
    assert len(buses) == 1
    assert buses[0].uuid == bus_uuid
    assert len(reloaded.bus_entries) == 1
    entry = list(reloaded.bus_entries)[0]
    assert entry.uuid == entry_uuid
    assert (entry.size.x, entry.size.y) == (2.54, 2.54)
    assert (entry.position.x, entry.position.y) == (50.8, 53.34)


def test_add_bus_entry_custom_size(tmp_path: Path) -> None:
    """A negative y size (down-left to up-right entry) is written and read back."""
    sch = ksa.create_schematic("bus_api")
    sch.add_bus_entry((10.16, 20.32), size=(2.54, -2.54))
    out = tmp_path / "neg.kicad_sch"
    sch.save(str(out))
    entry = list(ksa.load_schematic(str(out)).bus_entries)[0]
    assert (entry.size.x, entry.size.y) == (2.54, -2.54)
    assert "(size 2.54 -2.54)" in out.read_text()


def test_add_bus_rejects_single_point() -> None:
    """A bus needs at least two points."""
    sch = ksa.create_schematic("bus_api")
    with pytest.raises(ValueError):
        sch.add_bus([(0.0, 0.0)])


def test_bus_entries_in_data_are_serialised() -> None:
    """The raw-dict path (append to _data, serialise via the parser) emits bus_entries."""
    sch = ksa.create_schematic("bus_raw")
    sch._data["bus_entries"].append(
        {
            "uuid": "0b0b0b0b-0b0b-4b0b-8b0b-0b0b0b0b0b0b",
            "position": {"x": 25.4, "y": 25.4},
            "size": {"x": 2.54, "y": 2.54},
            "stroke_width": 0.0,
            "stroke_type": "default",
        }
    )
    sch._data["bus_aliases"].append({"name": "A", "members": ["A0", "A1"]})
    text = sexpdata.dumps(sch._parser._schematic_data_to_sexp(sch._data))
    assert "bus_entry" in text
    assert "bus_alias" in text


@pytest.mark.skipif(shutil.which("kicad-cli") is None, reason="kicad-cli not available")
def test_generated_bus_passes_erc(tmp_path: Path) -> None:
    """A generated bus with two entries, wires, resistors and labels has 0 ERC errors.

    KiCad 10 reports label_dangling for any net that has no pin on it, so the
    member wires end on resistor pins; the far pins are marked no-connect.
    """
    sch = ksa.create_schematic("bus_erc")
    sch.add_bus([(50.8, 50.8), (50.8, 76.2)])
    sch.add_label("D[0..1]", position=(50.8, 76.2), rotation=90)
    ends = []
    for i, (entry_y, size_y) in enumerate([(53.34, 2.54), (68.58, -2.54)]):
        sch.add_bus_entry((50.8, entry_y), size=(2.54, size_y))
        ends.append((53.34, entry_y + size_y))
    for i, (ex, ey) in enumerate(ends):
        ref = f"R{i + 1}"
        sch.components.add("Device:R", ref, "10k", position=(ex + 15.24, ey), rotation=90)
        pin1 = sch.get_component_pin_position(ref, "1")
        pin2 = sch.get_component_pin_position(ref, "2")
        near, far = sorted([pin1, pin2], key=lambda p: p.x)
        sch.add_wire((ex, ey), (near.x, near.y))
        sch.add_label(f"D{i}", position=((ex + near.x) / 2, ey))
        sch.no_connects.add((far.x, far.y))

    out = tmp_path / "erc.kicad_sch"
    sch.save(str(out))
    report = tmp_path / "erc.rpt"
    result = subprocess.run(
        ["kicad-cli", "sch", "erc", "--severity-error", "-o", str(report), str(out)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "Found 0 violations" in result.stdout, report.read_text()
