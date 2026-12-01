"""The error a pipeline config is refused with."""

from __future__ import annotations


class PipelineError(Exception):
    """A pipeline config is missing, malformed, or inconsistent."""
