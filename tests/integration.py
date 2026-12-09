"""Run the same PostgreSQL fixtures through one or both real debuggers."""

import argparse
from difflib import unified_diff
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile


REPO = Path(__file__).resolve().parents[1]
ANSI_COLOR = re.compile(r"\x1b\[[0-9;]*m")
SETUP = """\
CREATE TABLE pgprint_a (id integer);
CREATE TABLE pgprint_b (id integer);
"""
JOIN = """\
SELECT a.id FROM pgprint_a a JOIN pgprint_b b USING (id);
"""
APPEND = """\
SELECT id FROM pgprint_a UNION ALL SELECT id FROM pgprint_b;
"""
PARSE = """\
SELECT a.id, v.n, CASE v.n WHEN 1 THEN 10 WHEN 2 THEN 20 ELSE 0 END AS kind FROM pgprint_a a JOIN (VALUES (1), (2)) v(n) ON a.id = v.n WHERE a.id = ANY (ARRAY[1,2]) ORDER BY a.id, v.n;
"""
FIXTURES = {
    "smoke": ("SELECT 1;\n", "standard_ExecutorStart", "queryDesc->plannedstmt"),
    "memory": ("SELECT 1;\n", "standard_ExecutorRun", "TopMemoryContext"),
    "plan": (JOIN, "standard_ExecutorStart", "queryDesc->plannedstmt"),
    "parse": (PARSE, "standard_planner", "parse"),
    "path": (JOIN, "set_cheapest", "parent_rel"),
    "state": (JOIN, "standard_ExecutorRun", "queryDesc->planstate"),
    "append": (APPEND, "standard_ExecutorRun", "queryDesc->planstate"),
}
BEGIN = "PGPRINT_BEGIN"
END = "PGPRINT_END"


def execute(args, *, cwd, source=None):
    env = {**os.environ, "LC_ALL": "C", "DEBUGINFOD_URLS": ""}
    try:
        columns = os.get_terminal_size().columns
    except OSError:
        pass  # A piped invocation can still inherit COLUMNS.
    else:
        if columns > 0:
            env["COLUMNS"] = str(columns)
    result = subprocess.run(
        args, cwd=cwd, input=source, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        encoding="utf-8", errors="replace", timeout=120,
        env=env,
    )
    if result.returncode:
        raise RuntimeError(f"{shlex.join(map(str, args))} failed:\n{result.stdout}")
    return result.stdout


def inspect_fixture(debugger, executable, backend, base, data, name, color):
    source, breakpoint, expr = FIXTURES[name]
    sql = base / f"{name}.sql"
    sql.write_text(source, encoding="ascii")
    args = ["--single", "-D", str(data), "postgres"]
    if debugger == "gdb":
        commands = [
            "set confirm off",
            f'source {REPO / "gdbpg.py"}',
            f"break {breakpoint}",
            f"run {shlex.join(args)} < {shlex.quote(str(sql))}",
            f"echo {BEGIN}\\n",
            f"pgprint --color={color} {expr}",
            f"echo {END}\\n",
        ]
        cli = [executable, "-nx", "-q", "-batch", str(backend)]
    else:
        commands = [
            "settings set auto-confirm true",
            "settings set target.disable-aslr false",
            f'command script import "{REPO / "lldbpg.py"}"',
            f"breakpoint set --name {breakpoint}",
            f"process launch -i {shlex.quote(str(sql))} -- {shlex.join(args)}",
            f'script print("{BEGIN}")',
            f"pgprint --color={color} {expr}",
            f'script print("{END}")',
        ]
        cli = [executable, "--no-lldbinit", "--batch", str(backend)]
    for command in commands:
        cli += ["-ex" if debugger == "gdb" else "-o", command]
    output = execute(cli, cwd=base)
    _, start, body = output.partition(f"\n{BEGIN}\n")
    body, stop, _ = body.partition(f"\n{END}\n")
    if not start or not stop:
        raise AssertionError(f"{debugger}/{name} did not run pgprint:\n{output}")
    return "\n".join(line for line in body.splitlines() if not line.startswith("(lldb) ")).rstrip()


def verify(name, output):
    def normalize(match):
        indent, branch, text = match.groups()
        indent = "  " * (len(indent) // 3 + bool(branch))
        if branch:
            node, separator, suffix = text.partition(" · ")
            if separator:
                label, _, attributes = suffix.partition(" [")
                label = {"left": "lefttree", "right": "righttree", "plan": "planTree"}.get(label, label)
                text = f"[{label}] {node}" + (" [" + attributes if attributes else "")
            if not node.startswith("<"):
                text = "-> " + text
        return indent + text

    output = re.sub(r"(?m)^((?:│  |   )*)([├└]─ )?(\S.*)$", normalize, output)
    if name in ("state", "append"):
        output = "-> " + output
    expectations = {
        "smoke": [r"^PlannedStmt \[", r"^  -> \[planTree\] Result \[", r"^    \[targetlist\] List \(1\)$",
                  r"^      TargetEntry \[", r"^        \[expr\] Const \["],
        "memory": [r'^AllocSetContext \[', r'\bmem_allocated=[1-9][0-9]*',
                   r'name="TopMemoryContext"', r"^  \[firstchild\] \w+Context \["],
        "parse": [
            r"^Query \[", r"^  \[rtable\] List \(3\)\n    RangeTblEntry \[",
            r"^    \[fromlist\] List \(1\)\n      JoinExpr \[",
            r"^  \[targetList\] List \(3\)\n    TargetEntry \[",
            r"^  \[sortClause\] List \(2\)\n    SortGroupClause \[",
            r"\[quals\] ScalarArrayOpExpr \[[^\n]*(?:\n[ ]+[a-z]\w*=.*)*\n"
            r"      \[args\] List \(2\)\n        Var \[",
            r"^([ ]+)\[values_lists\] List \(2\)\n\1  List \(1\)\n\1    Const \[",
            r"^      \[expr\] CaseExpr \[[^\n]*\n"
            r"(?:        \[arg\] Var \[[^\n]*\n(?:[ ]+[a-z]\w*=.*\n)*)?"
            r"        \[args\] List \(2\)\n          CaseWhen \[",
            r"^            \[result\] Const \[",
        ],
        "plan": [r"^PlannedStmt \[", r"^  -> \[planTree\] (?:\w+Join|NestLoop) \[",
                 r"^    -> \[lefttree\] \w+", r"^    -> \[righttree\] \w+", r"^  \[rtable\] List \(",
                 r'(?m)^        \[colnames\] List \(1\)\n          String \[sval="id"\]$'],
        "path": [r"^RelOptInfo \[", r"^  \[pathlist\] List \(", r"^    -> \w*Path \[",
                 r"^\s+\[parent\] <cycle -> root>$"],
        "state": [r"^-> \w+State \[", r"^  -> \[lefttree\] \w+State \[", r"^  -> \[righttree\] \w+State \[",
                  r"^  -> \[planTree\] (?:\w+Join|NestLoop) \["],
        "append": [r"^-> AppendState \[", r"^  \[appendplans\] \[2\]$", r"^    -> SeqScanState \[",
                   r"^  -> \[planTree\] Append \[", r"^    \[appendplans\] List \(2\)$",
                   r"^      <ref -> root\.appendplans\[0\]\.plan>$",
                   r"^      <ref -> root\.appendplans\[1\]\.plan>$"],
    }
    for pattern in expectations[name]:
        if not re.search(pattern, output, re.M):
            raise AssertionError(f"{name}: missing {pattern!r}\n{output}")
    if name == "plan" and re.search(r"^  \[permInfos\]", output, re.M):
        if not re.search(r"^  \[permInfos\] List \(2\)\n    RTEPermissionInfo \[relid=", output, re.M):
            raise AssertionError(f"{name}: permInfos entries were not decoded\n{output}")
    if name == "parse" and re.search(r"^  \[rteperminfos\]", output, re.M):
        if not re.search(r"^  \[rteperminfos\] List \(1\)\n    RTEPermissionInfo \[", output, re.M):
            raise AssertionError(f"{name}: rteperminfos entries were not decoded\n{output}")
    if "<unreadable:" in output or "unavailable in debug symbols" in output:
        raise AssertionError(f"{name}: an expected value could not be read\n{output}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bindir", type=Path, required=True)
    parser.add_argument("--debuggers", nargs="+", choices=("gdb", "lldb"), default=("gdb", "lldb"))
    parser.add_argument("--gdb", default="gdb")
    parser.add_argument("--lldb", default="lldb")
    parser.add_argument("--fixtures", nargs="+", choices=tuple(FIXTURES),
                        default=tuple(name for name in FIXTURES if name != "memory"))
    parser.add_argument("--show-output", action="store_true", help="print each fixture's pgprint output")
    parser.add_argument("--color", choices=("auto", "always", "never"), default="auto")
    args = parser.parse_args()
    color = args.color
    if color == "auto":
        color = "always" if (
            os.isatty(1) and not os.environ.get("NO_COLOR") and os.environ.get("TERM") != "dumb"
        ) else "never"
    bindir = args.bindir.resolve()
    backend = bindir / "postgres"
    with tempfile.TemporaryDirectory(prefix="pgprint-") as directory:
        base = Path(directory)
        data = base / "data"
        execute([bindir / "initdb", "-D", data, "--no-locale", "--auth=trust", "--no-sync"], cwd=base)
        setup = execute([backend, "--single", "-D", data, "postgres"], cwd=base, source=SETUP)
        if "ERROR:" in setup:
            raise AssertionError(setup)
        for name in args.fixtures:
            outputs = {}
            for debugger in args.debuggers:
                output = inspect_fixture(debugger, getattr(args, debugger), backend, base, data, name, color)
                plain = ANSI_COLOR.sub("", output)
                verify(name, plain)
                # Debuggers can wrap the same fields at different widths in batch mode.
                normalized = re.sub(r"\n[ │]+(?=[a-zA-Z_]\w*=)", " ", plain)
                outputs[debugger] = re.sub(r"\b0x[0-9a-f]+\b", "<address>", normalized)
                print(f"{debugger}/{name}: OK", flush=True)
                if args.show_output:
                    print(output, flush=True)
            if len(outputs) == 2 and outputs["gdb"] != outputs["lldb"]:
                diff = unified_diff(outputs["gdb"].splitlines(), outputs["lldb"].splitlines(), "GDB", "LLDB")
                raise AssertionError(f"{name}: debugger output differs:\n" + "\n".join(diff))


if __name__ == "__main__":
    main()
