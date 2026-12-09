from dataclasses import dataclass, field
import os
import shutil


DEFAULT_WIDTH = 100
PLAN_ATTRIBUTES = {
    name: index for index, name in enumerate(
        ("startup_cost", "total_cost", "plan_rows", "plan_width", "plan_node_id")
    )
}
EDGE_NAMES = {"planTree": "plan", "lefttree": "left", "righttree": "right"}


def is_edge(line):
    return line.plan or line.label in EDGE_NAMES


@dataclass
class Line:
    level: int
    label: str
    text: str
    plan: bool = False
    scalar: bool = False
    inline_items: bool = False
    bitmap_word: tuple[int, int] | None = None  # Word index and width in bits.
    children: list["Line"] = field(default_factory=list)

    def plain(self):
        return "  " * self.level + (f"{self.label}: " if self.label else "") + self.text


def bitmap_word(value, index, width):
    start = index * width
    members = []
    bit = 0
    while bit < width:
        if not (value >> bit) & 1:
            bit += 1
            continue
        first = bit
        while bit < width and (value >> bit) & 1:
            bit += 1
        lo, hi = start + first, start + bit - 1
        members.append(str(lo) if lo == hi else f"{lo}-{hi}")
    return f"0b{value:b} (set bits: {', '.join(members) or 'none'})"


def terminal_width():
    for fd in (1, 2):
        try:
            columns = os.get_terminal_size(fd).columns
        except OSError:
            continue
        if columns > 0:
            return columns
    return shutil.get_terminal_size(fallback=(DEFAULT_WIDTH, 24)).columns


def use_color(mode):
    if mode != "auto":
        return mode == "always"
    return os.isatty(1) and not os.environ.get("NO_COLOR") and os.environ.get("TERM") != "dumb"


def compact(lines, width=DEFAULT_WIDTH, *, color=False):
    def paint(text, code):
        return f"\x1b[{code}m{text}\x1b[0m" if color and text else text

    roots = []
    parents = []
    for line in lines:
        del parents[line.level:]
        siblings = parents[-1].children if parents else roots
        siblings.append(line)
        parents.append(line)

    output = []
    pending = [(line, "", "", "") for line in reversed(roots)]
    while pending:
        line, guides, branch, stem = pending.pop()
        indent = guides + branch
        below = guides + stem
        edge = branch.startswith(("├", "└"))
        label = f"[{line.label}] " if not edge and line.label and not line.label.startswith("[") else ""
        edge_name = EDGE_NAMES.get(line.label, line.label)
        detail = f" · {edge_name}" if edge and edge_name and not edge_name.startswith("[") else ""
        content = (bitmap_word(int(line.text), *line.bitmap_word)
                   if line.bitmap_word is not None else line.text)
        header_length = len(indent + label + content + detail)
        if line.text.startswith(("<ref ", "<cycle ")):
            text = paint(line.text, "35")
        elif line.text.startswith("<"):
            text = paint(line.text, "33")
        else:
            text = paint(content, "1;36") if line.plan else paint(content, "1")
        header = paint(indent, "2") + paint(label, "34") + text + paint(detail, "2")
        if line.inline_items and line.children:
            items = [
                paint(child.text, "33") if child.text.startswith("<") else child.text
                for child in line.children
            ]
            output.append(header + " [" + ", ".join(items) + "]")
            continue
        scalars = [
            child for child in line.children
            if child.scalar and child.text not in ("NULL", "NIL") and not child.text.startswith("0x")
        ]
        if line.plan:
            scalars.sort(key=lambda child: PLAN_ATTRIBUTES.get(child.label, len(PLAN_ATTRIBUTES)))
        if scalars:
            header += " ["
            header_length += 2
            continuation = (
                header_length if header_length <= width // 2 else min(len(indent) + 2, width // 2)
            )
            separator = ""
            for index, child in enumerate(scalars):
                length = len(child.label) + 1 + len(child.text)
                attribute = paint(child.label, "36") + "=" + child.text
                if header_length + len(separator) + length + 1 > width and (
                    index or continuation < header_length
                ):
                    output.append(header)
                    padding = below.ljust(continuation)
                    header = paint(padding, "2") + attribute
                    header_length = len(padding) + length
                else:
                    header += separator + attribute
                    header_length += len(separator) + length
                separator = " "
            output.append(header + "]")
        else:
            output.append(header)
        children = [child for child in line.children
                    if not child.scalar and child.text not in ("NULL", "NIL")]
        if line.plan:
            # Keep a node's details together before rendering its descendant plans.
            children.sort(key=is_edge)
        edges = [i for i, child in enumerate(children) if is_edge(child)]
        for index in range(len(children) - 1, -1, -1):
            child = children[index]
            continuing = bool(edges) and edges[0] <= index < edges[-1]
            guide = "│  " if continuing else "   "
            if is_edge(child):
                branch = "├─ " if continuing else "└─ "
            else:
                branch = guide
            pending.append((child, below, branch, guide))
    return "\n".join(output)
