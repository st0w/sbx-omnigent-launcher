"""The shipped role templates an agent takes its prompt from."""

from __future__ import annotations

from pathlib import Path

from sbx_omnigent.pipeline.errors import PipelineError

#: Shipped role prompt templates live here (Path-relative, like the
#: packaged ``agents/`` bundles — works for the editable install).
_TEMPLATES_DIR = Path(__file__).resolve().parent.parent / 'templates'


def available_templates() -> list[str]:
    """
    List the shipped role-template names (sorted).

    :returns: Template stems, e.g. ``['bug-reviewer', 'coder', ...]``,
        or ``[]`` when the templates dir is absent (stripped wheel).
    """
    try:
        return sorted(p.stem for p in _TEMPLATES_DIR.glob('*.md'))
    except OSError:
        return []


def template_prompt(name: str) -> str:
    """
    Load a shipped role template's prompt text.

    :param name: Template name, e.g. ``'coder'`` (no extension).
    :returns: The template's prompt text.
    :raises PipelineError: When no such template ships.
    """
    path = _TEMPLATES_DIR / f'{name}.md'
    try:
        return path.read_text(encoding='utf-8')
    except OSError as exc:
        raise PipelineError(
            f'unknown template {name!r}; available: '
            f'{", ".join(available_templates()) or "(none)"}'
        ) from exc
