import sys
from pathlib import Path

import gdb

sys.path.insert(0, str(Path(__file__).resolve().parent))

from pginspect.command import run
from pginspect.gdb_reader import GdbReader
from pginspect.reader import ReadError


class PgPrint(gdb.Command):
    """Inspect a PostgreSQL node without running code in the backend."""

    def __init__(self):
        super().__init__("pgprint", gdb.COMMAND_DATA)

    def invoke(self, argument, from_tty):
        self.dont_repeat()
        try:
            gdb.write(run(GdbReader(), argument) + "\n")
        except ReadError as error:
            raise gdb.GdbError(f"pgprint: {error}") from None


PgPrint()
