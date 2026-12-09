import lldb

from .reader import Field, Kind, ReadError


def checked(value):
    if not value.IsValid():
        raise ReadError("value is unavailable")
    error = value.GetError()
    if error.Fail():
        raise ReadError(error.GetCString())
    return value


def canonical(type_):
    return type_.GetCanonicalType().GetUnqualifiedType()


class LldbReader:
    def __init__(self, context):
        self.frame = context.GetFrame()
        self.target = context.GetTarget()

    def evaluate(self, expression):
        if not self.frame.IsValid():
            raise ReadError("no selected frame")
        options = lldb.SBExpressionOptions()
        options.SetAllowJIT(False)
        options.SetFetchDynamicValue(lldb.eNoDynamicValues)
        options.SetIgnoreBreakpoints(True)
        options.SetSuppressPersistentResult(True)
        options.SetTimeoutInMicroSeconds(1_000_000)
        return checked(self.frame.EvaluateExpression(expression, options)).GetNonSyntheticValue()

    def type_of(self, value):
        return canonical(checked(value).GetType())

    def kind(self, type_):
        if type_.IsPointerType():
            return Kind.POINTER
        if type_.IsArrayType():
            return Kind.ARRAY
        type_class = type_.GetTypeClass()
        if type_class & lldb.eTypeClassEnumeration:
            return Kind.ENUM
        if type_class & lldb.eTypeClassStruct:
            return Kind.STRUCT
        flags = type_.GetTypeFlags()
        if self.name(type_) == "char":
            return Kind.CHAR
        if flags & lldb.eTypeIsScalar and self.name(type_) in ("bool", "_Bool"):
            return Kind.BOOL
        if flags & lldb.eTypeIsInteger:
            return Kind.SIGNED if flags & lldb.eTypeIsSigned else Kind.UNSIGNED
        if flags & lldb.eTypeIsFloat:
            return Kind.FLOAT
        return Kind.OTHER

    def name(self, type_):
        name = type_.GetName() or "<unnamed>"
        for prefix in ("struct ", "enum ", "union "):
            if name.startswith(prefix):
                return name[len(prefix):]
        return name

    def fields(self, type_):
        return tuple(
            Field(field.GetName() or "", canonical(field.GetType()), field.GetOffsetInBits())
            for field in (type_.GetFieldAtIndex(i) for i in range(type_.GetNumberOfFields()))
        )

    def element_type(self, type_):
        if type_.IsPointerType():
            return canonical(type_.GetPointeeType())
        return canonical(type_.GetArrayElementType())

    def array_length(self, type_):
        size = self.element_type(type_).GetByteSize()
        return type_.GetByteSize() // size if size else 0

    def byte_size(self, type_):
        return type_.GetByteSize()

    def lookup(self, name):
        type_ = self.target.FindFirstType(name)
        if not type_.IsValid():
            raise ReadError(f"type {name} is unavailable in the debug symbols")
        return canonical(type_)

    def enum_name(self, type_, number):
        members = type_.GetEnumMembers()
        for i in range(members.GetSize()):
            member = members.GetTypeEnumMemberAtIndex(i)
            if number in (member.GetValueAsSigned(), member.GetValueAsUnsigned()):
                return member.GetName()
        return None

    def member(self, value, name):
        return checked(value.GetChildMemberWithName(name)).GetNonSyntheticValue()

    def item(self, value, index):
        type_ = self.type_of(value)
        if type_.IsPointerType():
            element = self.element_type(type_)
            return self.object_at(self.address(value) + index * element.GetByteSize(), element)
        return checked(
            value.GetChildAtIndex(index, lldb.eNoDynamicValues, False)
        ).GetNonSyntheticValue()

    def integer(self, value, signed=False):
        error = lldb.SBError()
        if signed:
            number = checked(value).GetValueAsSigned(error)
        else:
            number = checked(value).GetValueAsUnsigned(error)
        if error.Fail():
            raise ReadError(error.GetCString())
        return number

    def floating(self, value):
        error = lldb.SBError()
        data = checked(value).GetData()
        size = data.GetByteSize()
        methods = {4: data.GetFloat, 8: data.GetDouble}
        if size not in methods:
            raise ReadError("unsupported floating-point width")
        number = methods[size](error, 0)
        if error.Fail():
            raise ReadError(error.GetCString())
        return number

    def address(self, value):
        if self.kind(self.type_of(value)) is Kind.POINTER:
            return self.integer(value)
        address = value.GetLoadAddress()
        return 0 if address == lldb.LLDB_INVALID_ADDRESS else address

    def object_at(self, address, type_):
        if not 0 < address < lldb.LLDB_INVALID_ADDRESS:
            raise ReadError(f"invalid address {address:#x}")
        location = self.target.ResolveLoadAddress(address)
        return checked(
            self.target.CreateValueFromAddress("pgprint", location, type_)
        ).GetNonSyntheticValue()
