from dataclasses import replace
import re

from .inspect import Limits, inspect
from .reader import ReadError
from .render import terminal_width, use_color


IDENTIFIER = r"[A-Za-z_][A-Za-z_0-9]*"
VARIABLE = rf"(?:{IDENTIFIER}|\${IDENTIFIER}|\$[0-9]+)"
MEMBER = rf"(?:(?:\.|->)\s*{IDENTIFIER}|\[\s*[0-9]+\s*\])"
CAST = rf"\(\s*(?:struct\s+)?{IDENTIFIER}\s*\*+\s*\)"
EXPRESSION = re.compile(
    rf"(?:{CAST}\s*)?(?:[&*]\s*)?(?:{VARIABLE}|\(\s*{VARIABLE}\s*\))"
    rf"(?:\s*{MEMBER})*"
)


def run(reader, command):
    limits = Limits()
    verbose = False
    color = "auto"
    options = {
        "--depth": ("depth", 256), "--work": ("work", 100_000),
        "--items": ("items", 10_000), "--string": ("string", 4096),
    }
    expression = command.strip()
    while expression.startswith("--"):
        option, *parts = expression.split(maxsplit=1)
        rest = parts[0] if parts else ""
        if option == "--":
            expression = rest.lstrip()
            break
        if option == "--verbose":
            verbose = True
            expression = rest
            continue
        setting, equals, text = option.partition("=")
        if setting == "--color":
            if text not in ("auto", "always", "never"):
                raise ReadError("use --color=auto, --color=always or --color=never")
            color = text
            expression = rest
            continue
        if setting not in options or not equals or not text.isascii() or not text.isdecimal():
            raise ReadError(f"invalid option {option!r}; use --verbose, --depth=N, --work=N, --items=N or --string=N")
        name, maximum = options[setting]
        if len(text) > 6 or int(text) > maximum or (name == "work" and int(text) == 0):
            raise ReadError(f"{setting} out of range")
        limits = replace(limits, **{name: int(text)})
        expression = rest.lstrip()
    if not expression:
        raise ReadError("usage: pgprint [--verbose] [--color=auto|always|never] "
                        "[--depth=N] [--work=N] [--items=N] [--string=N] <expr>")
    if not EXPRESSION.fullmatch(expression):
        raise ReadError("expected a variable or field expression (no function calls or assignments)")
    try:
        value = reader.evaluate(expression)
    except ReadError as error:
        try:
            reader.lookup("Node")
        except ReadError:
            raise ReadError(
                "PostgreSQL's Node type is unavailable. Load debug symbols matching the "
                f"postgres executable, or use a build with -O0 -g. Expression error: {error}"
            ) from None
        raise
    return inspect(reader, value, limits, verbose=verbose, width=terminal_width(), color=use_color(color))
