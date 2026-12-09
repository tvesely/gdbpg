import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from pginspect.command import run
from pginspect.lldb_reader import LldbReader
from pginspect.reader import ReadError


def pgprint(debugger, command, context, result, internal_dict):
    try:
        result.AppendMessage(run(LldbReader(context), command))
    except ReadError as error:
        result.SetError(f"pgprint: {error}")


def __lldb_init_module(debugger, internal_dict):
    debugger.HandleCommand(f"command script add -f {__name__}.pgprint pgprint")
