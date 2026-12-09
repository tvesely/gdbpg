from contextlib import ExitStack, contextmanager

import gdb

from .reader import Field, Kind, ReadError


@contextmanager
def reading():
    try:
        yield
    except (gdb.error, ValueError, OverflowError) as error:
        raise ReadError(str(error)) from error


def canonical(type_):
    return type_.strip_typedefs().unqualified()


class GdbReader:
    def evaluate(self, expression):
        with reading(), ExitStack() as stack:
            for setting in ("may-call-functions", "may-write-memory", "may-write-registers"):
                stack.enter_context(gdb.with_parameter(setting, False))
            return gdb.parse_and_eval(expression)

    def type_of(self, value):
        if value.is_optimized_out:
            raise ReadError("value was optimized out")
        return canonical(value.type)

    def kind(self, type_):
        code = type_.code
        if code == gdb.TYPE_CODE_INT:
            if self.name(type_) == "char":
                return Kind.CHAR
            return Kind.SIGNED if type_.is_signed else Kind.UNSIGNED
        return {
            gdb.TYPE_CODE_PTR: Kind.POINTER,
            gdb.TYPE_CODE_STRUCT: Kind.STRUCT,
            gdb.TYPE_CODE_ARRAY: Kind.ARRAY,
            gdb.TYPE_CODE_ENUM: Kind.ENUM,
            gdb.TYPE_CODE_CHAR: Kind.CHAR,
            gdb.TYPE_CODE_BOOL: Kind.BOOL,
            gdb.TYPE_CODE_FLT: Kind.FLOAT,
        }.get(code, Kind.OTHER)

    def name(self, type_):
        return type_.tag or type_.name or str(type_)

    def fields(self, type_):
        with reading():
            return tuple(
                Field(field.name or "", canonical(field.type), field.bitpos)
                for field in type_.fields()
            )

    def element_type(self, type_):
        return canonical(type_.target())

    def array_length(self, type_):
        with reading():
            low, high = type_.range()
            return max(0, high - low + 1)

    def byte_size(self, type_):
        with reading():
            return type_.sizeof

    def lookup(self, name):
        with reading():
            return canonical(gdb.lookup_type(name))

    def enum_name(self, type_, number):
        with reading():
            return next((field.name for field in type_.fields() if field.enumval == number), None)

    def member(self, value, name):
        with reading():
            return value[name]

    def item(self, value, index):
        with reading():
            return value[index]

    def integer(self, value, signed=False):
        with reading():
            number = int(value)
            if not signed and number < 0:
                return number % (1 << (value.type.sizeof * 8))
            return number

    def floating(self, value):
        with reading():
            return float(value)

    def address(self, value):
        with reading():
            if self.kind(self.type_of(value)) is Kind.POINTER:
                return int(value)
            return int(value.address) if value.address is not None else 0

    def object_at(self, address, type_):
        with reading():
            return gdb.Value(address).cast(type_.pointer()).dereference()
