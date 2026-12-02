"""
The retired ``omni-sbx server --pipeline`` flag.

The server used to load one pipeline file at startup: it registered the
file's agents and booted every agent VM from its image, so one server
served one pipeline. The runner now installs each run's agents
(:mod:`sbx_omnigent.runner.agents`) and records each run's image
(:mod:`sbx_omnigent.run_image`), so one server serves every pipeline
and the flag does nothing. It is still taken out of the arguments, with
a warning, so a server unit that passes it keeps starting.
"""

from __future__ import annotations

import sys


def extract_pipeline_flag(
    argv: list[str],
) -> tuple[list[str], str | None]:
    """
    Pull ``--pipeline PATH`` (``-P PATH`` / ``--pipeline=PATH``) out.

    The flag is ours, not Omnigent's, so it must be stripped before the
    stock CLI parses the rest.

    :param argv: Process args without ``argv[0]``.
    :returns: ``(cleaned_argv, pipeline_path_or_None)``; last wins.
    :raises SystemExit: When the flag is given with no path argument.
    """
    cleaned: list[str] = []
    pipeline: str | None = None
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok in ('--pipeline', '-P'):
            if i + 1 >= len(argv):
                raise SystemExit(f'{tok} requires a path argument')
            pipeline = argv[i + 1]
            i += 2
            continue
        if tok.startswith('--pipeline='):
            pipeline = tok.split('=', 1)[1]
            i += 1
            continue
        cleaned.append(tok)
        i += 1
    return cleaned, pipeline


def warn_retired_pipeline_flag(path: str) -> None:
    """
    Say that ``--pipeline`` no longer does anything.

    :param path: The file it named.
    """
    print(
        f'[sbx-omnigent] NOTE: --pipeline {path} is ignored. Each run '
        f'now installs its own agents and boots its own image, so the '
        f'server serves every pipeline; remove the flag from the '
        f'server command.',
        file=sys.stderr,
    )
