"""
``omni-sbx-validate``: check pipeline files with the loader's checks.

Each file is loaded the way the runner would load it, or held to one
tier and checked alone (:mod:`sbx_omnigent.pipeline.alone`), so the
repo a file lives in can check it without the other half. There is no
second copy of any rule: every refusal is the loader's.

Exit status: 0 when every file passes, 1 when any is refused, 2 on a
usage error.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from textwrap import indent

import click

from sbx_omnigent.pipeline.alone import check_base, check_project
from sbx_omnigent.pipeline.errors import PipelineError
from sbx_omnigent.pipeline.load import load_pipeline
from sbx_omnigent.pipeline.model import PipelineConfig

#: How each ``--tier`` checks one file.
_CHECKS: dict[str, Callable[[Path], PipelineConfig]] = {
    'pipeline': load_pipeline,
    'base': check_base,
    'project': check_project,
}


@click.command('omni-sbx-validate')
@click.option(
    '--tier',
    type=click.Choice(sorted(_CHECKS)),
    default='pipeline',
    show_default=True,
    help=(
        'pipeline: load each file as the runner would, with every base '
        'it extends. base: check a base alone, with the bases it '
        'extends. project: check a project file alone, without reading '
        'its base.'
    ),
)
@click.argument(
    'files',
    nargs=-1,
    required=True,
    type=click.Path(dir_okay=False, path_type=Path),
)
def main(tier: str, files: tuple[Path, ...]) -> None:
    """
    Check each pipeline file, and say which pass and which are refused.

    :param tier: Which check to run on every file.
    :param files: The files.
    :raises SystemExit: 1 when any file is refused.
    """
    check = _CHECKS[tier]
    refused = 0
    for path in files:
        try:
            check(path)
        except PipelineError as exc:
            refused += 1
            click.echo(f'{path}: refused\n{indent(str(exc), "  ")}', err=True)
        else:
            click.echo(f'{path}: ok')
    if refused:
        raise SystemExit(1)
