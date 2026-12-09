import unittest
import re
from dataclasses import dataclass, field
from os import terminal_size
from unittest.mock import patch

from pginspect.command import run
from pginspect.inspect import Limits, inspect as render
from pginspect.reader import Field, Kind, ReadError
from pginspect.render import Line, compact, terminal_width, use_color


def inspect(reader, value, limits=Limits()):
    return render(reader, value, limits, verbose=True)


@dataclass
class Type:
    name: str
    kind: Kind
    fields: tuple = ()
    element: object = None


@dataclass
class Value:
    type: Type
    data: object = None
    address: int = 0
    members: dict = field(default_factory=dict)


def struct(name, first, *fields):
    return Type(name, Kind.STRUCT, (
        Field(*first, 0), *(Field(key, type_, (i + 1) * 64) for i, (key, type_) in enumerate(fields)),
    ))


def pointer(type_):
    return Type(type_.name + " *", Kind.POINTER, element=type_)


class FakeReader:
    def __init__(self):
        self.memory = {}
        self.reads = []
        self.tags = {}
        self.types = {}

    def type_of(self, value):
        return value.type

    def kind(self, type_):
        return type_.kind

    def name(self, type_):
        return type_.name

    def fields(self, type_):
        return type_.fields

    def element_type(self, type_):
        return type_.element

    def lookup(self, name):
        if name not in self.types:
            raise ReadError(f"missing type {name}")
        return self.types[name]

    def enum_name(self, type_, number):
        return self.tags.get(number)

    def member(self, value, name):
        self.reads.append(("member", value.address, name))
        if name not in value.members:
            raise ReadError(f"missing {name}")
        return value.members[name]

    def address(self, value):
        return value.address

    def object_at(self, address, type_):
        self.reads.append(("address", address, type_.name))
        if address not in self.memory:
            raise ReadError("cannot read address")
        return self.memory[address]

    def integer(self, value, signed=False):
        return value.data if signed or value.data >= 0 else value.data % (1 << 32)

    def floating(self, value):
        return value.data

    def item(self, value, index):
        self.reads.append(("item", value.address, index))
        return value.data[index]


class InspectorTests(unittest.TestCase):
    def setUp(self):
        self.reader = FakeReader()
        self.tag = Type("NodeTag", Kind.ENUM)
        self.int = Type("int", Kind.SIGNED)
        self.node = struct("Node", ("type", self.tag))
        self.node_ptr = pointer(self.node)
        self.base = struct("Plan", ("type", self.tag), ("lefttree", self.node_ptr),
                           ("righttree", self.node_ptr))
        self.char_ptr = pointer(Type("char", Kind.CHAR))
        self.custom = struct("FuturePlan", ("arbitrary_base_name", self.base), ("cost", self.int),
                             ("text", self.char_ptr))
        self.reader.types = {t.name: t for t in (self.node, self.base, self.custom)}
        self.reader.tags[101] = "T_FuturePlan"

    def add(self, address, left=0, right=0, text=None):
        base = Value(self.base, address=address, members={
            "type": Value(self.tag, 101),
            "lefttree": Value(self.node_ptr, address=left),
            "righttree": Value(self.node_ptr, address=right),
        })
        self.reader.memory[address] = Value(self.custom, address=address, members={
            "arbitrary_base_name": base, "type": Value(self.tag, 101),
            "cost": Value(self.int, 42), "text": text or Value(self.char_ptr),
        })
        return Value(self.node_ptr, address=address)

    def test_inherited_fields_cycle_and_shared_child(self):
        root = self.add(1, left=2, right=2)
        self.add(2, right=1)
        output = inspect(self.reader, root)
        self.assertEqual(output.splitlines(), [
            "FuturePlan",
            "  lefttree: FuturePlan",
            "    lefttree: NULL",
            "    righttree: <cycle -> root>",
            "    cost: 42",
            "    text: NULL",
            "  righttree: <ref -> root.lefttree>",
            "  cost: 42",
            "  text: NULL",
        ])
        self.assertEqual(inspect(self.reader, root), output)

    def test_self_cycle(self):
        output = inspect(self.reader, self.add(7, left=7))
        self.assertIn("lefttree: <cycle -> root>", output)

    def test_compact_tree_groups_fields_hides_nulls_and_preserves_references(self):
        root = self.add(1, left=2, right=2)
        self.add(2, right=1)
        self.assertEqual(render(self.reader, root).splitlines(), [
            "FuturePlan [cost=42]",
            "├─ FuturePlan · left [cost=42]",
            "│  └─ <cycle -> root> · right",
            "└─ <ref -> root.lefttree> · right",
        ])

    def test_compact_details_precede_child_plans(self):
        output = compact([
            Line(0, "", "Sort", plan=True),
            Line(1, "lefttree", "SeqScan", plan=True),
            Line(2, "targetlist", "List (1)"),
            Line(3, "[0]", "ScanTarget"),
            Line(1, "targetlist", "List (1)"),
            Line(2, "[0]", "SortTarget"),
        ])
        self.assertEqual(output.splitlines(), [
            "Sort",
            "   [targetlist] List (1)",
            "      SortTarget",
            "└─ SeqScan · left",
            "      [targetlist] List (1)",
            "         ScanTarget",
        ])

    def test_compact_wrapped_fields_align_under_first_attribute(self):
        first = "x" * 70
        output = compact([
            Line(0, "", "PlannedStmt"),
            Line(1, "planTree", "MergeJoin", plan=True),
            Line(2, "first", first, scalar=True),
            Line(2, "second", "2", scalar=True),
            Line(2, "lefttree", "SeqScan", plan=True),
            Line(1, "rtable", "List (1)"),
        ])
        header = "└─ MergeJoin · plan ["
        self.assertEqual(output.splitlines(), [
            "PlannedStmt",
            header + f"first={first}",
            " " * len(header) + "second=2]",
            "   └─ SeqScan · left",
            "   [rtable] List (1)",
        ])

    def test_compact_uses_available_width_and_reserves_the_closing_bracket(self):
        def display(width):
            return compact([
                Line(0, "", "Plan"),
                Line(1, "cost", "1234", scalar=True),
                Line(1, "rows", "20", scalar=True),
            ], width)

        self.assertEqual(display(24), "Plan [cost=1234 rows=20]")
        self.assertEqual(display(23), "Plan [cost=1234\n      rows=20]")

    def test_terminal_width_uses_live_columns_then_environment_or_default(self):
        with patch("pginspect.render.os.get_terminal_size", return_value=terminal_size((84, 24))):
            with patch.dict("os.environ", {"COLUMNS": "71"}, clear=True):
                self.assertEqual(terminal_width(), 84)
        with patch("pginspect.render.os.get_terminal_size", side_effect=OSError):
            with patch.dict("os.environ", {"COLUMNS": "71"}, clear=True):
                self.assertEqual(terminal_width(), 71)
            with patch.dict("os.environ", {}, clear=True):
                self.assertEqual(terminal_width(), 100)

    def test_color_preserves_wrapping_and_highlights_references(self):
        def display(color):
            return compact([
                Line(0, "", "Sort", plan=True),
                Line(1, "cost", "1234", scalar=True),
                Line(1, "rows", "20", scalar=True),
                Line(1, "lefttree", "<ref -> root>"),
            ], 23, color=color)

        colored = display(True)
        self.assertIn("\x1b[1;36mSort\x1b[0m", colored)
        self.assertIn("\x1b[35m<ref -> root>\x1b[0m", colored)
        self.assertEqual(re.sub(r"\x1b\[[0-9;]*m", "", colored), display(False))

    def test_color_auto_respects_no_color_and_redirects(self):
        with patch.dict("os.environ", {"TERM": "xterm"}, clear=True):
            with patch("pginspect.render.os.isatty", return_value=True):
                self.assertTrue(use_color("auto"))
                with patch.dict("os.environ", {"NO_COLOR": "1"}):
                    self.assertFalse(use_color("auto"))
                    self.assertTrue(use_color("always"))
            with patch("pginspect.render.os.isatty", return_value=False):
                self.assertFalse(use_color("auto"))

    def test_null_and_unreadable_values_do_not_break_siblings(self):
        output = inspect(self.reader, self.add(1, right=666))
        self.assertIn("lefttree: NULL\n  righttree: <unreadable: cannot read address>\n  cost: 42", output)
        self.assertEqual(inspect(self.reader, Value(self.node_ptr)), "NULL")

    def test_depth_and_work_limits_prevent_child_reads(self):
        for address in range(1, 1501):
            self.add(address, left=address + 1)
        root = Value(self.node_ptr, address=1)
        output = inspect(self.reader, root, Limits(depth=1, work=20))
        self.assertIn("lefttree: FuturePlan\n    <depth limit>\n  righttree: NULL", output)
        self.assertNotIn(("address", 3, "Node"), self.reader.reads)
        self.reader.reads.clear()
        output = inspect(self.reader, root, Limits(work=2))
        self.assertEqual(output, "FuturePlan\n  lefttree: FuturePlan\n    <work limit>")
        self.assertNotIn(("member", 2, "lefttree"), self.reader.reads)
        output = inspect(self.reader, root, Limits(depth=2000, work=1300))
        self.assertEqual(output.count("FuturePlan"), 1300)
        self.assertIn("<work limit>", output)

    def test_string_limit_bounds_memory_reads(self):
        chars = [Value(self.char_ptr.element, byte) for byte in b"abcd\x00"]
        text = Value(self.char_ptr, chars, address=9)
        output = inspect(self.reader, self.add(1, text=text), Limits(string=2))
        self.assertIn('text: "ab" <string limit>', output)
        self.assertEqual([read for read in self.reader.reads if read[0] == "item"],
                         [("item", 9, 0), ("item", 9, 1)])

    def make_list(self, tag_name, length=2, capacity=2):
        cell_type = Type("ListCell", Kind.OTHER)
        items = [
            Value(cell_type, members={
                "int_value": Value(self.int, -1), "oid_value": Value(self.int, -1),
                "xid_value": Value(self.int, -1), "ptr_value": Value(self.node_ptr, address=50),
            }),
            Value(cell_type, members={"int_value": Value(self.int, 1)}),
        ]
        list_type = struct("List", ("type", self.tag), ("length", self.int),
                           ("max_length", self.int), ("elements", pointer(cell_type)))
        self.reader.types["List"] = list_type
        self.reader.tags[202] = f"T_{tag_name}"
        lst = Value(list_type, address=8, members={
            "type": Value(self.tag, 202), "length": Value(self.int, length),
            "max_length": Value(self.int, capacity),
            "elements": Value(pointer(cell_type), items, 9),
        })
        self.reader.memory[8] = lst
        return Value(pointer(list_type), address=8)

    def test_lists_decode_signedness_and_bound_reads(self):
        for tag, displayed in (("IntList", "-1"), ("OidList", "4294967295"), ("XidList", "4294967295")):
            with self.subTest(tag=tag):
                self.reader.reads.clear()
                output = inspect(self.reader, self.make_list(tag), Limits(items=1))
                self.assertEqual(output, f"{tag} (2)\n  [0]: {displayed}\n  [...]: <item limit: 1 omitted>")
                self.assertNotIn(("item", 9, 1), self.reader.reads)

    def test_unknown_list_elements_stay_opaque(self):
        output = inspect(self.reader, self.make_list("List", 1))
        self.assertEqual(output, "List (1)\n  [0]: 0x32")
        self.assertNotIn(("address", 50, "Node"), self.reader.reads)

    def test_compact_scalar_lists_inline_values_and_limit_marker(self):
        value = self.make_list("IntList")
        self.assertEqual(render(self.reader, value), "IntList (2) [-1, 1]")
        for tag, first in (("IntList", "-1"), ("OidList", "4294967295"), ("XidList", "4294967295")):
            with self.subTest(tag=tag):
                self.reader.reads.clear()
                self.assertEqual(render(self.reader, self.make_list(tag), Limits(items=1)),
                                 f"{tag} (2) [{first}, <item limit: 1 omitted>]")
                self.assertNotIn(("item", 9, 1), self.reader.reads)

    def test_compact_bitmap_displays_binary_and_absolute_bit_positions(self):
        output = compact([
            Line(0, "", "Bitmapset"),
            Line(1, "words", "[3]"),
            Line(2, "[0]", "14", bitmap_word=(0, 32)),
            Line(2, "[1]", "0", bitmap_word=(1, 32)),
            Line(2, "[2]", "5", bitmap_word=(2, 32)),
        ])
        self.assertEqual(output.splitlines()[2:], [
            "      0b1110 (set bits: 1-3)",
            "      0b0 (set bits: none)",
            "      0b101 (set bits: 64, 66)",
        ])

    def test_corrupt_list_length_is_not_read(self):
        with self.assertRaisesRegex(ReadError, "invalid IntList length"):
            inspect(self.reader, self.make_list("IntList", length=3))
        self.assertFalse(any(read[0] == "item" for read in self.reader.reads))

    def test_unknown_node_tag_and_non_node_root(self):
        root = self.add(1)
        self.reader.tags.clear()
        self.assertEqual(inspect(self.reader, root), "<unknown NodeTag 101>")
        with self.assertRaisesRegex(ReadError, "expected a PostgreSQL Node"):
            inspect(self.reader, Value(self.int, 1))

    def test_command_only_evaluates_read_only_expressions(self):
        root = self.add(1)
        expressions = []

        def evaluate(expression):
            expressions.append(expression)
            return root

        self.reader.evaluate = evaluate
        self.assertEqual(run(self.reader, "--verbose --depth=0\t(Node *) queryDesc -> plannedstmt"),
                         "FuturePlan\n  <depth limit>")
        self.assertEqual(expressions, ["(Node *) queryDesc -> plannedstmt"])
        for expression in ("plan = other", "f()", "list[i++]", "--depth=257 plan", "--work=0 plan"):
            with self.subTest(expression=expression), self.assertRaises(ReadError):
                run(self.reader, expression)
        self.assertEqual(len(expressions), 1)

    def test_expression_error_distinguishes_missing_debug_symbols(self):
        def evaluate(expression):
            raise ReadError("unknown variable queryDesc")

        self.reader.evaluate = evaluate
        with self.assertRaisesRegex(ReadError, "^unknown variable queryDesc$"):
            run(self.reader, "queryDesc->plannedstmt")
        del self.reader.types["Node"]
        with self.assertRaisesRegex(ReadError, "Load debug symbols matching the postgres executable"):
            run(self.reader, "queryDesc->plannedstmt")


if __name__ == "__main__":
    unittest.main()
