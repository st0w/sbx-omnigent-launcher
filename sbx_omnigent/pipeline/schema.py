"""
The base model and field types a pipeline file is validated with.

Every block of a ``pipeline.yaml`` is a frozen pydantic model deriving
from :class:`FileModel`, and every field takes one of the types below.
Each type refuses a bad value in the launcher's own words, and
:func:`sbx_omnigent.pipeline.refusals.refusal` puts the key's name in
front, so an operator reads ``verify.cpus must be a positive integer``
rather than pydantic's wording.
"""

from __future__ import annotations

import re
from typing import Annotated, Final

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    ValidationInfo,
    model_validator,
)
from pydantic.fields import FieldInfo
from pydantic_core import PydanticCustomError

#: Passed as the validation context when the input is a pipeline file,
#: so :class:`FileModel` holds it to the file's spelling. A model the
#: launcher builds in Python is validated without it.
FROM_FILE: Final = {'pipeline_file': True}

#: Error types :mod:`sbx_omnigent.pipeline.refusals` words. ``FIELD``
#: follows the key's name (``disk.per_vm_gb must be a number``),
#: ``BLOCK`` follows the block's name and a colon (``stage 'x': ...``),
#: ``WHOLE`` stands alone, and ``MISSING`` names a required key.
FIELD: Final = 'pipeline_field'
BLOCK: Final = 'pipeline_block'
WHOLE: Final = 'pipeline_whole'
MISSING: Final = 'pipeline_missing'


def field_error(message: str) -> PydanticCustomError:
    """
    A refusal worded to follow the name of the key it is about.

    The message travels in the context, not the template, so braces in
    it (``{coverage_min}``) are never read as placeholders.

    :param message: e.g. ``'must be a positive integer'``.
    :returns: The error, to raise.
    """
    return PydanticCustomError(FIELD, '{message}', {'message': message})


def block_error(message: str) -> PydanticCustomError:
    """
    A refusal worded to follow the name of a block and a colon.

    :param message: e.g. ``'run must be an agent name'``.
    :returns: The error, to raise.
    """
    return PydanticCustomError(BLOCK, '{message}', {'message': message})


def whole_error(message: str) -> PydanticCustomError:
    """
    A refusal that already names everything it is about.

    :param message: The whole sentence an operator reads.
    :returns: The error, to raise.
    """
    return PydanticCustomError(WHOLE, '{message}', {'message': message})


def is_file(info: ValidationInfo) -> bool:
    """Whether this validation reads a file (:data:`FROM_FILE`)."""
    context = info.context
    return isinstance(context, dict) and context.get('pipeline_file') is True


def file_keys(model: type[BaseModel]) -> dict[str, str]:
    """
    Map each key a file may write for *model* to its field's name.

    A field with a ``validation_alias`` is written under the alias
    (``from``, ``timeout``), because that is the documented key.

    :param model: The model class.
    :returns: ``{file key: field name}``, in declaration order.
    """
    return {
        _file_key(name, info): name
        for name, info in model.model_fields.items()
    }


def _file_key(name: str, info: FieldInfo) -> str:
    """:returns: The field's alias when it is a string, else *name*."""
    alias = info.validation_alias
    return alias if isinstance(alias, str) else name


class FileModel(BaseModel):
    """
    The base of every model a pipeline file is read into.

    Frozen, like the dataclasses these models replaced, and refusing
    unknown keys: a misspelt key used to be ignored, so the stage ran
    without it and nothing said so.
    """

    model_config = ConfigDict(
        frozen=True, extra='forbid', populate_by_name=True
    )

    @model_validator(mode='before')
    @classmethod
    def _as_written(cls, data: object, info: ValidationInfo) -> object:
        """
        Hold a block read from a file to what the file may say.

        A key set to null means the same as leaving it out, as it
        always has. Every unknown key is named at once, with the keys
        the block takes, and a missing required key says what it is
        for. Only the documented spelling of a key is accepted from a
        file; the field's Python name (``from_branch``) is not.

        :param data: The raw block.
        :param info: Carries :data:`FROM_FILE` when reading a file.
        :returns: The block, without its null keys.
        :raises PydanticCustomError: On a block that is not a mapping,
            an unknown key, or a missing required one.
        """
        if not is_file(info):
            return data
        if not isinstance(data, dict):
            raise field_error('must be a mapping')
        keys = file_keys(cls)
        unknown = [repr(str(key)) for key in data if key not in keys]
        if unknown:
            raise block_error(
                f'unknown key(s) {", ".join(unknown)}; expected '
                f'{", ".join(keys)}'
            )
        present = {k: v for k, v in data.items() if v is not None}
        for key, name in keys.items():
            field = cls.model_fields[name]
            if field.is_required() and key not in present:
                raise PydanticCustomError(
                    MISSING,
                    '{key} is required',
                    {'key': key, 'why': field.description or ''},
                )
        return present


def _text(value: object) -> str:
    """:returns: *value* stripped, when it is a non-empty string."""
    if not isinstance(value, str) or not value.strip():
        raise field_error('must be a non-empty string')
    return value.strip()


#: A non-empty string, stripped.
Text = Annotated[str, BeforeValidator(_text)]


def _shell(value: object) -> str:
    """:returns: *value*, when it is a string; empty is allowed."""
    if not isinstance(value, str):
        raise field_error('must be a string')
    return value


#: Shell text, kept as written. Empty states there is nothing to run.
Shell = Annotated[str, BeforeValidator(_shell)]


def _flag(value: object) -> bool:
    """:returns: *value*, when it is a boolean."""
    if not isinstance(value, bool):
        raise field_error(f'must be true or false, not {value!r}')
    return value


#: ``true`` or ``false``, and nothing that merely reads as one.
Flag = Annotated[bool, BeforeValidator(_flag)]


def _number(value: object) -> float:
    """:returns: *value* as a float, when it is an int or float."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise field_error('must be a number')
    return float(value)


def _positive_number(value: object) -> float:
    """:returns: *value* as a float, when it is above zero."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise field_error('must be a positive number')
    if value <= 0:
        raise field_error('must be a positive number')
    return float(value)


#: A number of seconds, or another quantity, above zero.
PositiveNumber = Annotated[float, BeforeValidator(_positive_number)]


def _non_negative(value: object) -> float:
    """:returns: *value* as a float, when it is zero or more."""
    number = _number(value)
    if number < 0:
        raise field_error('must not be negative')
    return number


#: A number of zero or more: zeroing a term is a legitimate setting.
NonNegativeNumber = Annotated[float, BeforeValidator(_non_negative)]


def _percent(value: object) -> float:
    """:returns: *value* as a float, when it is from 0 to 100."""
    number = _number(value)
    if not 0 <= number <= 100:
        raise field_error('must be between 0 and 100')
    return number


#: A percentage, 0 to 100 inclusive.
Percent = Annotated[float, BeforeValidator(_percent)]


def _positive_int(value: object) -> int:
    """:returns: *value*, when it is an integer of one or more."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise field_error('must be a positive integer')
    return value


#: A count of one or more, such as a number of CPUs.
PositiveInt = Annotated[int, BeforeValidator(_positive_int)]


def _memory(value: object) -> str:
    """:returns: *value* stripped, when it is a non-empty string."""
    if not isinstance(value, str) or not value.strip():
        raise field_error("must be a non-empty string, e.g. '8g'")
    return value.strip()


#: A memory size for sbx, e.g. ``8g``.
Memory = Annotated[str, BeforeValidator(_memory)]


def list_of(value: object, message: str) -> list[object]:
    """
    *value* as a list, when it is one.

    A tuple is accepted too, for a model built in Python.

    :param value: The raw value.
    :param message: The refusal, e.g. ``'must be a list of hosts'``.
    :returns: The entries.
    :raises PydanticCustomError: If it is not a list.
    """
    if not isinstance(value, (list, tuple)):
        raise field_error(message)
    return list(value)


def _globs(value: object) -> list[object]:
    """:returns: The entries of a list of glob patterns."""
    return list_of(value, 'must be a list of glob patterns')


#: Glob patterns, each a non-empty string.
Globs = Annotated[tuple[Text, ...], BeforeValidator(_globs)]


def _names(message: str) -> BeforeValidator:
    """
    A validator for a name, or a list of names, as a tuple.

    :param message: The refusal for anything else.
    :returns: The validator.
    """
    def check(value: object) -> tuple[str, ...]:
        if isinstance(value, str):
            return (value,)
        if isinstance(value, (list, tuple)) and all(
            isinstance(name, str) for name in value
        ):
            return tuple(value)
        raise field_error(message)

    return BeforeValidator(check)


#: The agents a stage runs: one name, or a list of them.
AgentNames = Annotated[
    tuple[str, ...], _names('must be an agent name or list of names')
]

#: The stages a stage waits for: one id, or a list of them.
StageNames = Annotated[tuple[str, ...], _names('must be a name or list')]


#: One declared host: a DNS name or IPv4 address, with an optional
#: port. Deliberately narrower than what ``sbx`` accepts as a rule.
_EGRESS_HOST_RE = re.compile(
    r'(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)*'
    r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?'
    r'(?::([1-9][0-9]{0,4}))?'
)


def _host(value: object) -> str:
    """
    One ``egress`` host the pipeline will fetch from (#41).

    It is a concrete target checked before any turn against what the
    VMs may reach, not an allow rule: patterns, URLs and comma lists
    are refused, and so is IPv6, which ``sbx`` needs in bracket form.

    :param value: The raw entry.
    :returns: The host.
    :raises PydanticCustomError: If it is not ``host`` or ``host:port``.
    """
    match = (
        _EGRESS_HOST_RE.fullmatch(value) if isinstance(value, str) else None
    )
    if match is None or int(match.group(1) or '1') > 65535:
        raise field_error(
            "must be a host or host:port, e.g. 'sh.rustup.rs' or "
            f"'deb.debian.org:80', not {value!r}"
        )
    return match.group(0)


def _hosts(value: object) -> list[object]:
    """:returns: The entries of the ``egress`` list."""
    return list_of(value, "must be a list of hosts, e.g. ['sh.rustup.rs']")


#: The hosts a pipeline's setup and gate fetch from.
Hosts = Annotated[
    tuple[Annotated[str, BeforeValidator(_host)], ...],
    BeforeValidator(_hosts),
]
