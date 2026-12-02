"""The runner installs a pipeline's agents at the start of each run.

Each agent is installed through ``POST /v1/agents`` as the runner's own
account, from the pipeline file as it is then, so an edit reaches the
next run without a server restart.

Run: python -m unittest tests.test_runner_agents
"""

from __future__ import annotations

import io
import json
import re
import tarfile
import tempfile
import unittest
from pathlib import Path

import yaml
from omnigent.server.bundles import validate_agent_bundle

from sbx_omnigent.pipeline.bundles import installed_agent_name
from sbx_omnigent.pipeline.load import load_pipeline
from sbx_omnigent.pipeline.model import PipelineConfig
from sbx_omnigent.runner.agents import AgentInstaller, install_agents
from sbx_omnigent.runner.errors import PipelineRunError

_SERVER = 'http://127.0.0.1:6767'

_PIPELINE = """\
name: m
repo: ./p
context: Use the project's own test runner.
agents:
  build: {template: coder}
  sec: {prompt: Review it., skills: skills}
"""


class _Server:
    """Stands in for ``POST /v1/agents``, keeping every bundle sent."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str, dict[str, str]]] = []
        self.bundles: dict[str, bytes] = {}
        self.reply: tuple[int, bytes] | None = None

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        body: bytes | None,
        timeout: float,
    ) -> tuple[int, bytes]:
        self.sent.append((method, url, headers))
        assert body is not None
        bundle = _bundle_part(headers['Content-Type'], body)
        name = _spec(bundle)['name']
        self.bundles[name] = bundle
        if self.reply is not None:
            return self.reply
        return 200, json.dumps({'id': f'ag_{name}', 'name': name,
                                'object': 'agent'}).encode()

    def iter_lines(self, *args: object, **kwargs: object) -> None:
        raise AssertionError('no stream is opened')


def _bundle_part(content_type: str, body: bytes) -> bytes:
    """:returns: The ``bundle`` part of a multipart body."""
    boundary = re.fullmatch(
        r'multipart/form-data; boundary=(\w+)', content_type
    )
    assert boundary is not None, content_type
    parts = body.split(f'--{boundary.group(1)}'.encode())
    assert parts[-1] == b'--\r\n', parts[-1]
    (part,) = parts[1:-1]
    head, _, data = part.partition(b'\r\n\r\n')
    assert b'name="bundle"' in head and b'application/gzip' in head
    return data.removesuffix(b'\r\n')


def _spec(bundle: bytes) -> dict[str, object]:
    """:returns: The bundle's ``config.yaml``."""
    with tarfile.open(fileobj=io.BytesIO(bundle), mode='r:gz') as tar:
        member = tar.extractfile('config.yaml')
        assert member is not None
        spec = yaml.safe_load(member.read())
    assert isinstance(spec, dict)
    return spec


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / 'skills').mkdir()
        (root / 'skills' / 'SKILL.md').write_text('a skill', 'utf-8')
        path = root / 'pipeline.yaml'
        path.write_text(_PIPELINE, encoding='utf-8')
        self.config: PipelineConfig = load_pipeline(path)
        self.server = _Server()

    def install(self) -> dict[str, str]:
        return install_agents(
            self.config, AgentInstaller(f'{_SERVER}/', self.server)
        )

    def refused(self, status: int, body: object) -> str:
        self.server.reply = (status, json.dumps(body).encode())
        with self.assertRaises(PipelineRunError) as cm:
            self.install()
        return str(cm.exception)


class TestInstall(_Base):
    def test_each_agent_is_installed_under_its_own_name(self) -> None:
        self.assertEqual(self.install(), {
            'build': 'ag_pipeline-m-build', 'sec': 'ag_pipeline-m-sec',
        })
        self.assertEqual(installed_agent_name('m', 'build'),
                         'pipeline-m-build')

    def test_it_posts_each_bundle_to_the_agents_route(self) -> None:
        self.install()
        self.assertEqual(
            [(method, url) for method, url, _ in self.server.sent],
            [('POST', f'{_SERVER}/v1/agents')] * 2,
        )

    def test_omnigent_accepts_each_bundle(self) -> None:
        # The validator POST /v1/agents runs, with its upload rules on.
        self.install()
        for name, bundle in self.server.bundles.items():
            with self.subTest(agent=name):
                spec = validate_agent_bundle(
                    bundle, enforce_handler_allowlist=True
                )
                self.assertEqual(spec.name, name)

    def test_the_bundle_carries_the_prompt_context_and_skills(self) -> None:
        self.install()
        bundle = self.server.bundles['pipeline-m-sec']
        prompt = str(_spec(bundle)['prompt'])
        self.assertIn('Review it.', prompt)
        self.assertIn("Use the project's own test runner.", prompt)
        with tarfile.open(fileobj=io.BytesIO(bundle), mode='r:gz') as tar:
            self.assertEqual(sorted(tar.getnames()),
                             ['config.yaml', 'skills/SKILL.md'])

    def test_the_same_file_gives_the_same_bundle(self) -> None:
        self.install()
        first = dict(self.server.bundles)
        self.install()
        self.assertEqual(self.server.bundles, first)

    def test_nothing_about_this_host_travels(self) -> None:
        self.install()
        bundle = self.server.bundles['pipeline-m-sec']
        with tarfile.open(fileobj=io.BytesIO(bundle), mode='r:gz') as tar:
            for member in tar.getmembers():
                with self.subTest(member=member.name):
                    self.assertEqual(
                        (member.uid, member.gid, member.uname,
                         member.gname, member.mtime),
                        (0, 0, '', '', 0),
                    )
                    self.assertTrue(member.isfile())


class TestRefusals(_Base):
    def test_a_server_without_user_agents_says_so(self) -> None:
        message = self.refused(
            404, {'detail': 'user agents are not supported'}
        )
        self.assertIn('does not install agents for a run', message)
        self.assertIn('user agents are not supported', message)

    def test_a_name_held_by_a_server_agent_is_named(self) -> None:
        message = self.refused(409, {'error': {
            'code': 'conflict',
            'message': "'pipeline-m-build' is a server agent",
        }})
        self.assertIn("installing agent 'pipeline-m-build'", message)
        self.assertIn('is a server agent', message)

    def test_any_other_status_is_reported(self) -> None:
        message = self.refused(413, {'detail': 'bundle too large'})
        self.assertIn('HTTP 413: bundle too large', message)

    def test_a_reply_that_is_not_an_agent_is_refused(self) -> None:
        message = self.refused(200, {'id': 7})
        self.assertIn('not an agent', message)

    def test_an_agent_installed_under_another_name_is_refused(
        self,
    ) -> None:
        message = self.refused(200, {'id': 'ag', 'name': 'other'})
        self.assertIn("installed 'other' instead", message)


if __name__ == '__main__':
    unittest.main()
