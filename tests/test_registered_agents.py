"""A run refuses agents registered from an older pipeline file.

The server registers each agent's bundle once, at startup. A prompt,
context, template or skills edit made after that used to reach no run,
silently. The server now records a fingerprint of each bundle it
registered, and the runner refuses to start when the pipeline file's
bundles no longer match.

Run: .venv/bin/python -m unittest tests.test_registered_agents
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import click

from sbx_omnigent import entrypoint as E
from sbx_omnigent import registered_agents
from sbx_omnigent import server_pipeline as SP
from sbx_omnigent.pipeline.bundles import bundle_digests
from sbx_omnigent.pipeline.load import load_pipeline
from sbx_omnigent.pipeline.model import PipelineConfig
from sbx_omnigent.runner.preflight.agents import refuse_stale_agents

_PIPE = (
    'name: p\n'
    'repo: ./p\n'
    'agents:\n'
    '  build: {template: coder, model: claude-sonnet-5}\n'
    '  sec: {prompt: Review it.}\n'
)


class _Files(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.wt = str(self.root / 'wt')
        self.pipe = self.root / 'pipeline.yaml'

    def config(self, text: str = _PIPE) -> PipelineConfig:
        self.pipe.write_text(text, encoding='utf-8')
        return load_pipeline(self.pipe)

    def edited(self, old: str, new: str) -> PipelineConfig:
        return self.config(_PIPE.replace(old, new))


class TestFingerprints(_Files):
    def test_the_same_file_gives_the_same_fingerprints(self) -> None:
        self.assertEqual(bundle_digests(self.config()),
                         bundle_digests(self.config()))

    def test_each_agent_has_its_own(self) -> None:
        digests = bundle_digests(self.config())
        self.assertEqual(set(digests), {'build', 'sec'})
        self.assertNotEqual(digests['build'], digests['sec'])

    def test_what_the_bundle_holds_changes_it(self) -> None:
        before = bundle_digests(self.config())['sec']
        for old, new in (
            ('Review it.', 'Review it twice.'),
            ('sec: {prompt: Review it.}',
             'sec: {template: security-reviewer}'),
            ('sec: {prompt: Review it.}',
             'sec: {prompt: Review it., harness: codex-native}'),
            ('repo: ./p\n', 'repo: ./p\ncontext: Rust only.\n'),
        ):
            with self.subTest(change=new):
                self.assertNotEqual(
                    bundle_digests(self.edited(old, new))['sec'], before
                )

    def test_model_and_effort_do_not(self) -> None:
        # The runner pins them per session, so no restart is needed.
        before = bundle_digests(self.config())['build']
        after = bundle_digests(self.edited(
            'model: claude-sonnet-5', 'model: claude-opus-5, effort: high'
        ))['build']
        self.assertEqual(after, before)

    def test_a_skills_file_changes_it(self) -> None:
        skills = self.root / 'skills'
        skills.mkdir()
        (skills / 'one.md').write_text('first', encoding='utf-8')
        with_skills = _PIPE.replace(
            'sec: {prompt: Review it.}',
            'sec: {prompt: Review it., skills: skills}',
        )
        before = bundle_digests(self.config(with_skills))['sec']
        (skills / 'one.md').write_text('second', encoding='utf-8')
        self.assertNotEqual(
            bundle_digests(self.config(with_skills))['sec'], before
        )


class TestTheRecord(_Files):
    def test_it_reads_back_what_was_published(self) -> None:
        record = registered_agents.RegisteredAgents(
            pipeline='p', agents={'build': 'abc'}
        )
        registered_agents.publish(self.wt, record)
        self.assertEqual(registered_agents.read(self.wt), record)

    def test_only_its_owner_can_read_it(self) -> None:
        registered_agents.publish(
            self.wt, registered_agents.RegisteredAgents(pipeline='p',
                                                        agents={})
        )
        mode = os.stat(
            os.path.join(self.wt, registered_agents.AGENTS_FILE)
        ).st_mode
        self.assertEqual(mode & 0o077, 0)

    def test_a_missing_record_says_to_restart(self) -> None:
        with self.assertRaises(registered_agents.RegistrationError) as cm:
            registered_agents.read(self.wt)
        self.assertIn('Restart the server', str(cm.exception))

    def test_a_malformed_record_says_to_restart(self) -> None:
        os.makedirs(self.wt)
        path = os.path.join(self.wt, registered_agents.AGENTS_FILE)
        for body in ('{not json', '[]', json.dumps({'pipeline': 'p'}),
                     json.dumps({'version': 2, 'pipeline': 'p',
                                 'agents': {}}),
                     json.dumps({'pipeline': 'p', 'agents': {'a': 1}})):
            with self.subTest(body=body):
                Path(path).write_text(body, encoding='utf-8')
                with self.assertRaises(registered_agents.RegistrationError):
                    registered_agents.read(self.wt)


class TestTheServerRecordsWhatItRegistered(_Files):
    def setUp(self) -> None:
        super().setUp()
        env = mock.patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(SP._PIPELINE_AGENTS_ENV, None)
        agents = mock.patch.object(
            SP, '_PIPELINE_AGENTS_ROOT', self.root / 'agents'
        )
        agents.start()
        self.addCleanup(agents.stop)

    def start_server(self) -> None:
        E._build_sbx_config({
            'server_url': 'http://host.docker.internal:6767',
            'sbx': {'worktree_root': self.wt},
        })

    def test_it_publishes_each_agents_fingerprint(self) -> None:
        config = self.config()
        SP.register_pipeline_agents(str(self.pipe),
                                    register_dirs=E._append_builtin_agent_dirs)
        self.start_server()
        record = registered_agents.read(self.wt)
        self.assertEqual(record.pipeline, 'p')
        self.assertEqual(record.agents, bundle_digests(config))

    def test_without_a_pipeline_it_publishes_nothing(self) -> None:
        self.start_server()
        self.assertFalse(os.path.exists(
            os.path.join(self.wt, registered_agents.AGENTS_FILE)
        ))


class TestTheRunnerRefusesStaleAgents(_Files):
    def register(self, config: PipelineConfig) -> None:
        registered_agents.publish(self.wt, registered_agents.RegisteredAgents(
            pipeline=config.name, agents=bundle_digests(config)
        ))

    def refused(self, config: PipelineConfig) -> str:
        with self.assertRaises(click.ClickException) as cm:
            refuse_stale_agents(config, self.wt)
        return cm.exception.message

    def test_current_agents_run(self) -> None:
        config = self.config()
        self.register(config)
        refuse_stale_agents(config, self.wt)

    def test_a_prompt_edited_since_the_start_is_refused(self) -> None:
        self.register(self.config())
        message = self.refused(self.edited('Review it.', 'Review it twice.'))
        self.assertIn('agent(s) sec differ', message)
        self.assertIn('Restart the server', message)

    def test_an_agent_added_or_removed_is_refused(self) -> None:
        self.register(self.config())
        added = self.edited('  sec:', '  judge: {template: judge}\n  sec:')
        self.assertIn('agent(s) judge differ', self.refused(added))
        removed = self.edited('  sec: {prompt: Review it.}\n', '')
        self.assertIn('agent(s) sec differ', self.refused(removed))

    def test_another_pipelines_agents_are_refused(self) -> None:
        self.register(self.config())
        other = self.edited('name: p', 'name: q')
        self.assertIn("pipeline 'p', not 'q'", self.refused(other))

    def test_no_record_is_refused(self) -> None:
        self.assertIn('Restart the server', self.refused(self.config()))


if __name__ == '__main__':
    unittest.main()
