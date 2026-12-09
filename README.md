# gdbpg

`pgprint` prints PostgreSQL query trees, plans, and other internal nodes in GDB
and LLDB. Tested with PostgreSQL 15–19 on Linux. Originally forked from
[Tomas Vondra's gdbpg](https://github.com/tvondra/gdbpg).

## Usage

Use a Python-enabled debugger (Python 3.10+) and matching PostgreSQL debug
symbols. Keep `pginspect/` next to the debugger scripts.

```text
(gdb) source /path/to/gdbpg/gdbpg.py
(lldb) command script import /path/to/gdbpg/lldbpg.py
```

For example, break at `standard_ExecutorStart`, run `SELECT 1;`, and print the plan:

```text
pgprint queryDesc->plannedstmt
```

![Color terminal output from pgprint](docs/pgprint-example.svg)

Use `--verbose` for a field-by-field dump or `--work=5000` to raise the
inspection budget. Color is automatic in a terminal; use `--color=always`
to force it.

To reproduce the example against a PostgreSQL build with debug symbols:

```sh
python3 tests/integration.py --bindir /path/to/postgres/bin \
  --debuggers lldb --fixtures smoke --show-output
```
