"""
The unit and polkit rule a project's agents start runs through.

The rule runs in Node against a stand-in for polkit's ``addRule``, so
what it allows is checked as code, not read. The unit and the rule are
templates: the tests also check that they and ``setup-campaign.sh``
name the same files. Run from the repository root.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

_UNIT = Path('deploy/host/omni-PROJECT-campaign@.service')
_RULE = Path('deploy/host/omni-PROJECT-campaign.rules')
_SETUP = Path('deploy/host/setup-campaign.sh')

#: Loads the rule, then prints what it answers each request given.
_HARNESS = '''
const fs = require('fs');
const src = fs.readFileSync(process.argv[2], 'utf8');
let rule = null;
const polkit = {
  Result: {YES: 'yes', NO: 'no', NOT_HANDLED: 'not handled'},
  addRule: (f) => { rule = f; },
};
new Function('polkit', src)(polkit);
const answers = JSON.parse(process.argv[3]).map(([id, user, verb, unit]) =>
  rule({id: id, lookup: (key) => ({verb: verb, unit: unit})[key]},
       {user: user}));
console.log(JSON.stringify(answers));
'''

_MANAGE = 'org.freedesktop.systemd1.manage-units'


def _service_settings(unit: Path) -> dict[str, str]:
    """:returns: Each ``Key=value`` line of the unit's ``[Service]``."""
    section = ''
    found: dict[str, str] = {}
    for raw in unit.read_text().splitlines():
        line = raw.strip()
        if line.startswith('['):
            section = line
        elif section == '[Service]' and '=' in line:
            key, value = line.split('=', 1)
            found[key] = value
    return found


@unittest.skipUnless(shutil.which('node'), 'needs Node to run the rule')
class TestThePolkitRule(unittest.TestCase):
    def answers(self, *requests: tuple[str, str, str, str]) -> list[str]:
        """
        What the rule, installed for project ``demo``, answers.

        :param requests: ``(action, user, verb, unit)`` each.
        :returns: The rule's answer to each.
        """
        with tempfile.TemporaryDirectory() as top:
            rule = Path(top, 'rule.js')
            rule.write_text(_RULE.read_text().replace('PROJECT', 'demo'))
            harness = Path(top, 'harness.js')
            harness.write_text(_HARNESS)
            result = subprocess.run(
                ['node', str(harness), str(rule), json.dumps(requests)],
                capture_output=True, text=True, check=True, timeout=30,
                env={'PATH': os.environ.get('PATH', '/usr/bin:/bin')},
            )
        answers: list[str] = json.loads(result.stdout)
        return answers

    def test_the_agent_may_start_a_run(self) -> None:
        units = (
            'omni-demo-campaign@m6-1.service',
            'omni-demo-campaign@_x.service',
            f'omni-demo-campaign@{"a" * 64}.service',
        )
        requests = [(_MANAGE, 'agent-demo', 'start', u) for u in units]
        self.assertEqual(self.answers(*requests), ['yes'] * len(units))

    def test_nothing_else_is_allowed(self) -> None:
        run = 'omni-demo-campaign@m6-1.service'
        requests = [
            (_MANAGE, 'agent-demo', verb, run) for verb in (
                'stop', 'restart', 'reload', 'try-restart',
                'reload-or-restart', 'kill', '',
            )
        ] + [
            (_MANAGE, user, 'start', run)
            for user in ('agent-other', 'run-demo', 'agent-demo2', '')
        ] + [
            (_MANAGE, 'agent-demo', 'start', unit) for unit in (
                'omni-other-campaign@m6-1.service',
                'omni-demo-2-campaign@m6-1.service',
                'omni-demo-campaign@.service',
                'omni-demo-campaign@-x.service',
                'omni-demo-campaign@.x.service',
                'omni-demo-campaign@m6\\x2d1.service',
                'omni-demo-campaign@m6-1.service\n',
                'omni-demo-campaign@m6-1.timer',
                'xomni-demo-campaign@m6-1.service',
                f'omni-demo-campaign@{"a" * 65}.service',
                'omnigent-server.service',
                'omni-sbx-service.service',
            )
        ] + [
            (action, 'agent-demo', 'start', run) for action in (
                'org.freedesktop.systemd1.manage-unit-files',
                'org.freedesktop.systemd1.set-environment',
                'org.freedesktop.systemd1.reload-daemon',
            )
        ]
        answers = self.answers(*requests)
        for request, answer in zip(requests, answers, strict=True):
            with self.subTest(request=request):
                self.assertEqual(answer, 'not handled')


class TestTheTemplatesAgree(unittest.TestCase):
    def test_the_unit_runs_the_launch_script_with_the_run_id(self) -> None:
        start = _service_settings(_UNIT)['ExecStart']
        program, argument = start.split()
        self.assertEqual(argument, '%i')
        self.assertTrue(program.startswith('/path/to/launcher/'))
        self.assertTrue(
            Path(program.removeprefix('/path/to/launcher/')).is_file()
        )

    def test_the_checks_run_first_so_a_refusal_fails_the_start(
        self,
    ) -> None:
        settings = _service_settings(_UNIT)
        self.assertEqual(
            settings['ExecStartPre'].split(),
            [settings['ExecStart'].split()[0], '--check', '%i'],
        )

    def test_the_unit_runs_as_the_projects_runner(self) -> None:
        settings = _service_settings(_UNIT)
        self.assertEqual(settings['User'], 'run-PROJECT')
        self.assertEqual(settings['Group'], 'run-PROJECT')

    def test_the_unit_reads_the_env_file_setup_checks(self) -> None:
        env_dir = re.search(
            r'^readonly ENV_DIR=(\S+)$', _SETUP.read_text(), re.MULTILINE
        )
        assert env_dir is not None
        self.assertEqual(
            _service_settings(_UNIT)['EnvironmentFile'],
            f'{env_dir.group(1)}/PROJECT.env',
        )

    def test_a_run_that_ends_is_not_started_again(self) -> None:
        self.assertEqual(_service_settings(_UNIT)['Restart'], 'no')

    def test_the_vm_budget_still_sees_other_users_runs(self) -> None:
        self.assertNotIn('ProtectProc', _service_settings(_UNIT))

    def test_the_rule_names_the_units_instances(self) -> None:
        self.assertIn(
            f'^{_UNIT.name.removesuffix(".service")}', _RULE.read_text()
        )


if __name__ == '__main__':
    unittest.main()
