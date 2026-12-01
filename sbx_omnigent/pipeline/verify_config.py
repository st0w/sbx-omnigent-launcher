"""The ``verify:`` block: the gate run before publishing."""

from __future__ import annotations

from sbx_omnigent.pipeline.errors import PipelineError
from sbx_omnigent.pipeline.model import PipelineConfig


def _validate_verify_setup(config: PipelineConfig) -> None:
    """
    Refuse a gate that has no way to prepare its own sandbox.

    The gate runs in a FRESH VM with no project toolchain. The builders
    are told how to install one by the top-level ``setup:``, but that
    text is prose addressed to an agent and cannot be run as a shell —
    it used to be pasted into the gate's script, which failed on its
    first word and was reported as the branch failing its tests.

    So when a pipeline tells its agents to install a toolchain, the gate
    must be told too, in shell. ``verify.setup: ""`` states explicitly
    that the command prepares itself (a repo script that installs what
    it needs) and silences this.

    :param config: The assembled pipeline.
    :raises PipelineError: If the gate would run with no prologue while
        the agents are being told to install a toolchain.
    """
    spec = config.verify
    if spec is None or spec.setup is not None:
        return
    if not (config.setup or '').strip():
        return
    raise PipelineError(
        'this pipeline has a setup: block, so its agents are told to '
        'install a toolchain — but verify.setup is not set, and the '
        'verification gate runs in a FRESH sandbox that has none. '
        'setup: is prose for agents and is NOT shell, so it cannot be '
        'reused here. Add the install commands as shell under '
        'verify.setup:, or set verify.setup: "" if verify.command '
        'installs what it needs itself.'
    )
