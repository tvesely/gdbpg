import json
from dataclasses import dataclass
from typing import Callable, Iterator

from .reader import Kind, ReadError, Reader
from .render import DEFAULT_WIDTH, Line, compact


# PostgreSQL's C types do not describe the element type of these containers.
NODE_LISTS = {
    "Alias": {"colnames"},
    "Query": {
        "cteList", "rtable", "rteperminfos", "mergeActionList", "targetList",
        "returningList", "groupClause", "groupingSets", "windowClause",
        "distinctClause", "sortClause", "rowMarks", "withCheckOptions",
    },
    "FromExpr": {"fromlist"},
    "JoinExpr": {"usingClause"},
    "RangeTblEntry": {
        "joinaliasvars", "functions", "values_lists", "securityQuals", "groupexprs",
    },
    "GroupingSet": {"content"},
    "WindowClause": {"partitionClause", "orderClause"},
    "PlannedStmt": {"subplans", "rtable", "permInfos", "rowMarks", "appendRelations", "invalItems"},
    "Plan": {"targetlist", "qual", "initPlan"},
    "PlanState": {"initPlan", "subPlan"},
    "Append": {"appendplans"},
    "MergeAppend": {"mergeplans"},
    "BitmapAnd": {"bitmapplans"},
    "BitmapOr": {"bitmapplans"},
    "RelOptInfo": {"pathlist", "partial_pathlist"},
    "AppendPath": {"subpaths", "partial_subpaths"},
    "MergeAppendPath": {"subpaths"},
    "BitmapAndPath": {"bitmapquals"},
    "BitmapOrPath": {"bitmapquals"},
    "Join": {"joinqual"},
    "HashJoin": {"hashclauses"},
    "MergeJoin": {"mergeclauses"},
    "OpExpr": {"args"},
    "ScalarArrayOpExpr": {"args"},
    "ArrayExpr": {"elements"},
    "CaseExpr": {"args"},
    "FuncExpr": {"args"},
    "BoolExpr": {"args"},
}
CHILD_ARRAYS = {
    ("AppendState", "appendplans"): "as_nplans",
    ("MergeAppendState", "mergeplans"): "ms_nplans",
    ("BitmapAndState", "bitmapplans"): "nplans",
    ("BitmapOrState", "bitmapplans"): "nplans",
}
SCALAR_LISTS = {"IntList": "int_value", "OidList": "oid_value", "XidList": "xid_value"}
FIRST_FIELDS = {
    name: i for i, name in enumerate((
        "planTree", "lefttree", "righttree", "subplan", "appendplans", "mergeplans",
        "bitmapplans", "outerjoinpath", "innerjoinpath", "subpath", "subpaths",
        "pathlist", "partial_pathlist", "targetlist", "qual",
    ))
}
LATE_FIELDS = {"parent", "state", "plan"}
CONTEXT_TYPES = {"EState", "ExprContext", "ExprState", "TupleTableSlot"}


@dataclass(frozen=True)
class Limits:
    depth: int = 12
    work: int = 1000
    items: int = 24
    string: int = 128


@dataclass
class Entry:
    path: str
    level: int
    children: Iterator[tuple[str, Callable]]
    address: int = 0


def inspect(
    reader: Reader, value, limits: Limits = Limits(), *, verbose: bool = False,
    width: int = DEFAULT_WIDTH, color: bool = False,
) -> str:
    lines = Inspector(reader, limits).run(value)
    return "\n".join(line.plain() for line in lines) if verbose else compact(lines, width, color=color)


class Inspector:
    def __init__(self, reader, limits):
        self.reader = reader
        self.limits = limits
        self.active = set()
        self.expanded = {}
        self.lines = []

    def emit(self, level, label, text, style=""):
        self.lines.append(Line(level, label, text, plan=style == "plan", scalar=style == "scalar",
                               inline_items=style == "inline-items",
                               bitmap_word=style if isinstance(style, tuple) else None))

    def run(self, value):
        root = self.reader.type_of(value)
        if self.reader.kind(root) is Kind.POINTER:
            root = self.reader.element_type(root)
        if not self.node_layout(root)[1]:
            raise ReadError("expected a PostgreSQL Node or typed Node pointer (check the debug symbols)")
        stack = [Entry("root", 0, iter([("", lambda: self.describe(value, track=True))]))]
        remaining = self.limits.work
        while stack:
            current = stack[-1]
            child = next(current.children, None)
            if child is None:
                stack.pop()
                if current.address:
                    self.active.remove(current.address)
                continue
            if remaining <= 0:
                self.emit(current.level, "", "<work limit>")
                break
            remaining -= 1
            label, describe = child
            suffix = label if label.startswith("[") else f".{label}" if label else ""
            path = current.path + suffix
            if current.level > self.limits.depth:
                self.emit(current.level, "", "<depth limit>")
                current.children = iter(())
                continue
            try:
                text, address, children, *style = describe()
            except ReadError as error:
                if not label:
                    raise
                self.emit(current.level, label, f"<unreadable: {error}>")
                continue
            style = style[0] if style else ""
            if not style and label and not label.startswith("[") and children is None and not text.startswith("<"):
                style = "scalar"
            self.emit(current.level, label, text, style)
            if children is not None:
                if address:
                    self.active.add(address)
                    self.expanded[address] = path
                stack.append(Entry(path, current.level + 1, iter(children), address))
        return self.lines

    def node_layout(self, type_):
        r = self.reader
        bases = []
        while r.kind(type_) is Kind.STRUCT:
            fields = r.fields(type_)
            if not fields or fields[0].offset != 0:
                break
            first = fields[0]
            if r.kind(first.type) is Kind.ENUM and r.name(first.type) == "NodeTag":
                return bases + [(type_, fields[1:], None)], first
            if not first.name or r.kind(first.type) is not Kind.STRUCT or len(bases) == 32:
                break
            bases.append((type_, fields[1:], first.name))
            type_ = first.type
        return [], None

    def describe(self, value, *, node_items=False, track=False, declared=None, context=False):
        r = self.reader
        type_ = r.type_of(value) if declared is None else declared
        kind = r.kind(type_)
        pointer = kind is Kind.POINTER
        if pointer:
            address = r.address(value)
            type_ = r.element_type(type_)
            if not address:
                return ("NIL" if r.name(type_) == "List" else "NULL", 0, None)
            if r.kind(type_) is Kind.CHAR:
                return self.string(value), 0, None
        else:
            address = r.address(value) if track else 0
        bases, tag_field = self.node_layout(type_)
        if tag_field is None:
            if pointer:
                return hex(address), 0, None
            return self.scalar(value, type_)
        if pointer or track:
            if address in self.active:
                return f"<cycle -> {self.expanded[address]}>", 0, None
            if address in self.expanded:
                return f"<ref -> {self.expanded[address]}>", 0, None
        if not pointer and not address:
            # Inline expressions have no independent identity but still need their tag.
            address = r.address(value)
        if address:
            header = r.object_at(address, r.lookup("Node"))
            tag_value = r.member(header, "type")
        else:
            tag_value = value
            for _, _, member in bases[:-1]:
                tag_value = r.member(tag_value, member)
            tag_value = r.member(tag_value, tag_field.name)
        number = r.integer(tag_value)
        tag = r.enum_name(tag_field.type, number)
        name = tag[2:] if tag and tag.startswith("T_") else None
        identity = address if pointer or track else 0
        if name in SCALAR_LISTS or name == "List":
            if r.name(type_) not in ("Node", "List"):
                return f"<{name}: incompatible with {r.name(type_)}>", 0, None
            obj = r.object_at(address, r.lookup("List")) if address else value
            length = r.integer(r.member(obj, "length"), signed=True)
            capacity = r.integer(r.member(obj, "max_length"), signed=True)
            if not 0 < length <= capacity:
                raise ReadError(f"invalid {name} length {length} (capacity {capacity})")
            style = "inline-items" if name in SCALAR_LISTS else ""
            return f"{name} ({length})", identity, self.list_children(obj, name, length, node_items), style
        if not name or name == "Invalid":
            return f"<unknown NodeTag {number}>", 0, None
        if context and any(r.name(base) in CONTEXT_TYPES for base, _, _ in bases):
            return (f"{name} @ {address:#x}" if address else name), 0, None
        try:
            concrete = r.lookup(name)
        except ReadError:
            return f"<{name}: concrete type unavailable in debug symbols>", 0, None
        layout, concrete_tag = self.node_layout(concrete)
        if concrete_tag is None or (
            r.name(type_) != "Node" and not any(r.name(base) == r.name(type_) for base, _, _ in layout)
        ):
            return f"<{name}: incompatible with {r.name(type_)}>", 0, None
        if not address and r.name(type_) != r.name(concrete):
            raise ReadError("cannot cast an addressless value to its concrete type")
        obj = r.object_at(address, concrete) if address else value
        style = "plan" if any(r.name(base) in ("Plan", "Path", "PlanState") for base, _, _ in layout) else ""
        return name, identity, self.node_children(obj, layout), style

    def scalar(self, value, type_):
        r = self.reader
        kind = r.kind(type_)
        if kind is Kind.ARRAY:
            length = r.array_length(type_)
            return f"[{length}]", 0, self.indexed(length, lambda i: self.describe(r.item(value, i)))
        if kind is Kind.ENUM:
            number = r.integer(value, signed=True)
            return r.enum_name(type_, number) or str(number), 0, None
        if kind is Kind.CHAR:
            return repr(chr(r.integer(value) & 255)), 0, None
        if kind is Kind.BOOL:
            return ("true" if r.integer(value) else "false"), 0, None
        if kind in (Kind.SIGNED, Kind.UNSIGNED):
            return str(r.integer(value, signed=kind is Kind.SIGNED)), 0, None
        if kind is Kind.FLOAT:
            return str(r.floating(value)), 0, None
        return f"<{r.name(type_)}>", 0, None

    def string(self, value):
        r = self.reader
        data = bytearray()
        for index in range(self.limits.string):
            byte = r.integer(r.item(value, index)) & 255
            if not byte:
                break
            data.append(byte)
        else:
            return json.dumps(data.decode("utf-8", "backslashreplace")) + " <string limit>"
        return json.dumps(data.decode("utf-8", "backslashreplace"))

    def node_children(self, value, layout):
        fields = []
        prefix = ()
        for type_, members, base in layout:
            fields.extend((self.reader.name(type_), field, prefix) for field in members if field.name)
            prefix += (base,)
        fields.sort(key=lambda entry: (
            2 if entry[1].name in LATE_FIELDS else 0 if entry[1].name in FIRST_FIELDS else 1,
            FIRST_FIELDS.get(entry[1].name, 0),
        ))
        for owner, field, path in fields:
            yield field.name, lambda owner=owner, field=field, path=path: self.field(value, owner, field, path)

    def field(self, obj, owner, field, path):
        r = self.reader
        for member in path:
            obj = r.member(obj, member)
        value = r.member(obj, field.name)
        count = CHILD_ARRAYS.get((owner, field.name))
        if count:
            length = r.integer(r.member(obj, count), signed=True)
            address = r.address(value)
            if length < 0 or (length and not address):
                raise ReadError(f"invalid child array (count {length}, pointer {address:#x})")
            return f"[{length}]", 0, self.indexed(length, lambda i: self.describe(r.item(value, i)))
        if owner == "Bitmapset" and field.name == "words":
            length = r.integer(r.member(obj, "nwords"), signed=True)
            if length < 0:
                raise ReadError(f"invalid Bitmapset word count {length}")
            words = r.address(value)
            word_type = r.element_type(field.type)
            if length and not words:
                raise ReadError("Bitmapset words address is unavailable")
            size = r.byte_size(word_type)

            def word(index):
                value = r.integer(r.object_at(words + index * size, word_type))
                return str(value), 0, None, (index, size * 8)

            return f"[{length}]", 0, self.indexed(length, word)
        return self.describe(
            value, node_items=field.name in NODE_LISTS.get(owner, ()), declared=field.type,
            context=True,
        )

    def list_children(self, obj, name, length, node_items):
        r = self.reader

        def child(index):
            elements = r.member(obj, "elements")
            if not r.address(elements):
                raise ReadError("list elements pointer is null")
            cell = r.item(elements, index)
            field = SCALAR_LISTS.get(name)
            if field:
                return str(r.integer(r.member(cell, field), signed=name == "IntList")), 0, None
            pointer = r.member(cell, "ptr_value")
            address = r.address(pointer)
            if not address or not node_items:
                return (hex(address) if address else "NULL"), 0, None
            node = r.object_at(address, r.lookup("Node"))
            # Some known node lists contain other lists (e.g. VALUES rows).
            return self.describe(node, node_items=True, track=True)

        return self.indexed(length, child)

    def indexed(self, length, child):
        for index in range(min(length, self.limits.items)):
            yield f"[{index}]", lambda index=index: child(index)
        if length > self.limits.items:
            yield "[...]", lambda: (f"<item limit: {length - self.limits.items} omitted>", 0, None)
