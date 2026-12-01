"""YAML for configs: a strict loader and a block-scalar dumper."""

from __future__ import annotations

import yaml


class _BlockDumper(yaml.SafeDumper):
    """A SafeDumper that renders multi-line strings as block scalars."""


def _repr_str(
    dumper: yaml.SafeDumper, data: str
) -> yaml.nodes.ScalarNode:
    """Represent multi-line strings with a ``|`` block scalar."""
    style = '|' if '\n' in data else None
    return dumper.represent_scalar(
        'tag:yaml.org,2002:str', data, style=style
    )


_BlockDumper.add_representer(str, _repr_str)


class _DuplicateKey(yaml.YAMLError):
    """A mapping in the config defines the same key twice."""

    def __init__(self, key: object, first: yaml.Mark, again: yaml.Mark):
        self.key = key
        self.first = first
        self.again = again
        super().__init__(f'duplicate key {key!r}')


class _StrictLoader(yaml.SafeLoader):
    """
    A ``SafeLoader`` that REFUSES a repeated mapping key.

    PyYAML accepts a duplicate silently and keeps the LAST one, so a
    config can parse clean, validate clean, and still not mean what it
    says. Live on 2026-08-14 a ``verify:`` block ended up with two
    ``command:`` keys — the coverage gate the operator had just added
    and the weaker command it was meant to replace. The gate ran the
    weak one, ``coverage_min: 95`` sat referenced by nothing, and the
    only reason it was caught was rendering the gate program through
    the runner's real code path. A run would otherwise have published
    against a gate everyone believed was enforcing coverage.

    Duplicates are detected on the RAW pairs, before
    :meth:`SafeConstructor.flatten_mapping` resolves any ``<<`` merge —
    so this flags what is literally written twice in the file, and
    never an explicit key legitimately overriding a merged one.
    """

    #: The ``<<`` merge key. It has no constructor of its own (the base
    #: class resolves it in ``flatten_mapping``), so constructing it
    #: here would raise "could not determine a constructor" and break
    #: every anchor/merge config that loads fine today.
    _MERGE_TAG = 'tag:yaml.org,2002:merge'

    def construct_mapping(
        self, node: yaml.MappingNode, deep: bool = False
    ) -> dict[object, object]:
        seen: dict[object, yaml.Mark] = {}
        for key_node, _value in node.value:
            if key_node.tag == self._MERGE_TAG:
                continue
            key = self.construct_object(key_node, deep=deep)
            try:
                duplicate = key in seen
            except TypeError:
                # Unhashable key: let the base class raise its own
                # "found unhashable key" error rather than masking it.
                continue
            if duplicate:
                raise _DuplicateKey(key, seen[key], key_node.start_mark)
            seen[key] = key_node.start_mark
        return super().construct_mapping(node, deep=deep)
