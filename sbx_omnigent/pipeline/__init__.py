"""Declarative pipeline config: parse, validate, materialize agents.

A ``pipeline.yaml`` declares a swarm/pipeline as ``agents:`` (who) +
``stages:`` (the DAG) + ``publish:``/``task:`` (what to do). This module
turns that file into typed config and materializes each declared agent
into a namespaced Omnigent bundle dir so the server registers it at
startup (the only way a managed, model-pinnable agent reaches the
server — see ``docs/PIPELINES.md``).

Design invariants this module encodes:

- Each agent's PROMPT comes from a shipped role ``template`` (e.g.
  ``coder``, ``tdd-writer``, ``planner``, ``security-reviewer``,
  ``bug-reviewer``, ``judge``) OR an inline ``prompt`` / ``prompt_file``
  override. Per-agent ``skills:`` (a directory) is copied in verbatim,
  Polly-style.
- Model / effort are NOT baked into the bundle — native harnesses ignore
  a spec-declared model, so the runner pins them per session at create
  (``model_override`` / ``reasoning_effort``). Materialization sets
  the prompt, harness, skills, and os_env.
- Agent names are NAMESPACED by the pipeline so an inline role can never
  clobber a shipped bundle (registration upserts by name).

Stage semantics (writer isolation, branch inheritance, gates) are parsed
here into typed form but EXECUTED by the runner (Stage 3).
"""
