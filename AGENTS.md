# Working in sbx-omnigent-launcher

The launcher runs Omnigent agents in Docker Sandbox microVMs and drives
declarative multi-agent pipelines. `README.md` explains what it does;
`docs/PIPELINES.md` explains the pipeline runner.

## Code shape

- Keep every code and test file under 1,000 lines, and aim for 300-350.
  Split by responsibility before a file reaches that, not after.
- Keep every function at McCabe complexity 10 or below (ruff `C901`).
- One responsibility per module. Several files for one responsibility go
  in one package, whose `__init__.py` holds only a docstring; import
  from the defining module.
- Files over the limit when it was adopted are listed in
  `code-shape-baseline.toml`. Never grow one. When a change shrinks one,
  lower its entry in the same change, and remove it once the file is
  within the limit. Never raise or add an entry: the
  `check-baseline-ratchet` hook and CI fail it. Split the code instead.
- Prefer composition and dependency injection over inheritance and
  mixins.

## Conventions

- Single quotes everywhere, docstrings included. Docstrings and comments
  wrap at 72 characters, code at 79.
- Docstrings say what a function does and why, with `:param:`,
  `:returns:` and `:raises:`. Keep the history behind a decision next to
  the code it explains.
- Never suppress a finding (`noqa`, `type: ignore`, `nosemgrep`): change
  the code so the rule no longer matches, or ask.
- Tests come first and use `unittest`. `tests/` is a package: helpers
  several test modules share go in `tests/support/`, and a test module
  never imports another test module. Run tests from the repository root.
- Use uv, never pip. Pin every new dependency to an exact version at
  least seven days old, and update `uv.lock`.
- A class whose instances are read from outside the process (a file,
  another program's output, an HTTP response, or state an earlier run
  saved) is a frozen pydantic model, with its checks declared on its
  fields. A value the launcher builds from data it has already checked
  stays a frozen dataclass. An operator reads a refusal in the
  launcher's words, never pydantic's: see
  `sbx_omnigent/pipeline/refusals.py`. Run state is read back
  leniently, so a resume survives a bad entry: see
  `sbx_omnigent/runner/records/saved.py`. Another program's output is
  read with its unknown keys ignored, since its format is not ours to
  fix. Some outside input still validates by hand; #248 lists it, and
  it moves one input at a time.
- Documentation never contains real filesystem paths: use placeholders
  like `/path/to/project`.

## Commands

The tests need the environment Omnigent is installed in (see "Running
the tests" in `README.md`):

```sh
/path/to/omnigent-venv/bin/python -W error -m unittest discover -s tests
SKIP=no-commit-to-branch pre-commit run --all-files
uv pip install --python /path/to/omnigent-venv/bin/python --group dev  # once
uvx mypy@1.19.0 --cache-dir=/dev/null --python-executable /path/to/omnigent-venv/bin/python sbx_omnigent
uvx semgrep scan --config auto --quiet --error
```
