"""
Reading state an earlier run saved, without trusting it.

Run state is read back on ``--resume``, possibly written by an older
launcher, possibly damaged. A resumed run must not die over one bad
bookkeeping entry, so every model read from it derives from
:class:`SavedModel` and is read with :data:`FROM_STATE`:

- a malformed value takes the field's default, or the value the class
  lists in ``RESTORED_AS``;
- a record whose required field is malformed is dropped, by the
  :data:`KEPT` list or mapping it sits in;
- a key this launcher does not know is ignored, so state written by a
  newer launcher still reads.

A model built in Python is validated as usual: none of this applies.
"""

from __future__ import annotations

from typing import Annotated, Any, ClassVar, Final

from pydantic import (
    BaseModel,
    ConfigDict,
    ValidationError,
    ValidationInfo,
    ValidatorFunctionWrapHandler,
    WrapValidator,
    model_validator,
)
from pydantic_core import PydanticCustomError

#: Passed as the validation context when reading saved run state.
FROM_STATE: Final = {'run_state': True}


def from_state(info: ValidationInfo) -> bool:
    """Whether this validation reads run state (:data:`FROM_STATE`)."""
    context = info.context
    return isinstance(context, dict) and context.get('run_state') is True


class SavedModel(BaseModel):
    """
    The base of every record read back from run state.

    Frozen, like the dataclasses these replaced. Read with
    :data:`FROM_STATE`, a malformed value takes its default instead of
    refusing the record (see the module docstring).
    """

    model_config = ConfigDict(frozen=True, extra='forbid')

    #: What a required field restores as when it is missing or
    #: malformed in saved state. A required field not listed here drops
    #: the whole record instead.
    RESTORED_AS: ClassVar[dict[str, object]] = {}

    @model_validator(mode='wrap')
    @classmethod
    def _leniently(
        cls,
        data: Any,
        handler: ValidatorFunctionWrapHandler,
        info: ValidationInfo,
    ) -> Any:
        """
        Read a saved record, putting defaults in place of bad values.

        :param data: The saved record.
        :param handler: pydantic's own validation of the record.
        :param info: Carries :data:`FROM_STATE` when reading state.
        :returns: The record.
        :raises ValidationError: When a required field is malformed and
            has no ``RESTORED_AS`` value, so the record is dropped.
        """
        if not from_state(info) or not isinstance(data, dict):
            return handler(data)
        entry = {
            key: value for key, value in data.items()
            if key in cls.model_fields
        }
        for key, value in cls.RESTORED_AS.items():
            entry.setdefault(key, value)
        try:
            return handler(entry)
        except ValidationError as exc:
            errors = exc.errors()
            if not all(error['loc'] for error in errors):
                raise  # a check on the record as a whole failed
            bad = {error['loc'][0] for error in errors}
            return handler(cls._without(entry, bad, exc))

    @classmethod
    def _without(
        cls,
        entry: dict[str, object],
        bad: set[int | str],
        exc: ValidationError,
    ) -> dict[str, object]:
        """
        *entry* with each malformed value replaced by its default.

        :param entry: The record's known keys.
        :param bad: The fields that failed.
        :param exc: The failure, re-raised when a field cannot default.
        :returns: The record to validate again.
        :raises ValidationError: When a failed field is required and has
            no ``RESTORED_AS`` value.
        """
        kept = dict(entry)
        for name in bad:
            if name in cls.RESTORED_AS:
                kept[str(name)] = cls.RESTORED_AS[str(name)]
            elif cls.model_fields[str(name)].is_required():
                raise exc
            else:
                kept.pop(str(name), None)
        return kept


def _kept(
    value: Any, handler: ValidatorFunctionWrapHandler, info: ValidationInfo
) -> Any:
    """
    Validate a saved list or mapping one entry at a time.

    An entry that fails is dropped and the rest are kept. Each entry is
    checked by the field's own validation, called on a one-entry list
    or mapping, so nested models are read with the same context. The
    entries kept are validated once more as a whole, which is why a
    tuple (what a validated list becomes) is read like a list.

    :param value: The saved list or mapping.
    :param handler: pydantic's validation of the whole field.
    :param info: Carries :data:`FROM_STATE` when reading state.
    :returns: The entries that validated.
    :raises PydanticCustomError: If it is neither a list nor a mapping,
        so the field takes its default.
    """
    if not from_state(info):
        return handler(value)
    if isinstance(value, dict):
        merged: dict[object, object] = {}
        for key, item in value.items():
            try:
                merged.update(handler({key: item}))
            except ValidationError:
                continue
        return handler(merged)
    if isinstance(value, (list, tuple)):
        entries: list[object] = []
        for item in value:
            try:
                entries.extend(handler([item]))
            except ValidationError:
                continue
        return handler(entries)
    raise PydanticCustomError('saved_entries', 'must be a list or mapping')


#: A saved list or mapping whose bad entries are dropped, not refused.
KEPT: Final = WrapValidator(_kept)

#: Saved strings, such as ids or URLs. A string in place of the list
#: used to be read letter by letter; it now restores as none.
Strings = Annotated[tuple[str, ...], KEPT]

#: Saved ``(role, text)`` message pairs, oldest first.
Pairs = Annotated[tuple[tuple[str, str], ...], KEPT]
