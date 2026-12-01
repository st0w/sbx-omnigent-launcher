"""A swarm handle survives its registry entry, and a bad entry is named.

The ``omni-sbx-swarm`` CLI reads a swarm back from its registry entry on
every command, so the entry is outside input: every missing or
malformed key is named, rather than failing later on one of them.

Run: .venv/bin/python -m unittest tests.test_swarm_handle
"""

from __future__ import annotations

import unittest

import click

from sbx_omnigent.swarm_handle import (
    Reviewer,
    SwarmHandle,
    handle_from_entry,
    handle_to_entry,
)

_HANDLE = SwarmHandle(
    swarm_id='s1',
    repo_url='https://github.com/org/proj',
    worktree_path='/w/s1',
    coder_session='conv_coder',
    reviewers=(Reviewer(role='security', session='conv_sec'),),
)


def _entry(**changes: object) -> dict[str, object]:
    """The registry entry of :data:`_HANDLE`, with *changes* applied."""
    entry = handle_to_entry(
        _HANDLE, server='http://localhost:6767', canonical_root='/c',
        worktree_root='/w',
    )
    entry.update(changes)
    return entry


def _refusal(entry: dict[str, object]) -> str:
    """:returns: Why :func:`handle_from_entry` refused *entry*."""
    try:
        handle_from_entry(entry)
    except click.ClickException as exc:
        return exc.message
    raise AssertionError('the entry was accepted')


class TestAnEntryRoundTrips(unittest.TestCase):
    def test_the_handle_comes_back_unchanged(self) -> None:
        self.assertEqual(handle_from_entry(_entry()), _HANDLE)

    def test_the_entry_carries_the_config_beside_the_handle(self) -> None:
        self.assertEqual(_entry()['server'], 'http://localhost:6767')

    def test_an_entry_without_reviewers_has_none(self) -> None:
        entry = _entry()
        del entry['reviewers']
        self.assertEqual(handle_from_entry(entry).reviewers, ())


class TestABadEntryIsNamed(unittest.TestCase):
    def test_every_missing_key_is_named(self) -> None:
        entry = _entry(reviewers=[{'role': 'security'}])
        del entry['repo_url']
        self.assertEqual(
            _refusal(entry),
            "registry entry 's1' has no repo_url, reviewers[0].session",
        )

    def test_reviewers_that_are_not_a_list_are_named(self) -> None:
        self.assertEqual(
            _refusal(_entry(reviewers='security')),
            "registry entry 's1': reviewers must be a list of mappings",
        )

    def test_a_value_of_the_wrong_type_is_named(self) -> None:
        # It used to be turned into text: a session id of 7 became '7'
        # and the turn then went to a session that does not exist.
        self.assertEqual(
            _refusal(_entry(reviewers=[{'role': 'security', 'session': 7}])),
            "registry entry 's1': reviewers[0].session must be a string",
        )


if __name__ == '__main__':
    unittest.main()
