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

#: Loads the rule, then prints what it answers each request given and
#: every program it ran. A program run fails, as polkit.spawn does when
#: the program exits non-zero, unless the template is said to be there.
_HARNESS = '''
const fs = require('fs');
const src = fs.readFileSync(process.argv[2], 'utf8');
const template = JSON.parse(process.argv[4]);
const spawned = [];
let rule = null;
const polkit = {
  Result: {YES: 'yes', NO: 'no', NOT_HANDLED: 'not handled'},
  addRule: (f) => { rule = f; },
  spawn: (argv) => {
    spawned.push(argv);
    if (!template) {
      throw new Error('Error spawning helper: exited with status 1');
    }
    return '';
  },
};
new Function('polkit', src)(polkit);
const answers = JSON.parse(process.argv[3]).map(([id, user, verb, unit]) =>
  rule({id: id, lookup: (key) => ({verb: verb, unit: unit})[key]},
       {user: user}));
console.log(JSON.stringify({answers: answers, spawned: spawned}));
'''

_MANAGE = 'org.freedesktop.systemd1.manage-units'

#: A run the agent may start, for project ``demo``.
_RUN = 'omni-demo-campaign@m6-1.service'


def _setup_constant(name: str) -> str:
    """:returns: The value of ``readonly <name>=`` in the setup."""
    found = re.search(
        rf'^readonly {name}=(\S+)$', _SETUP.read_text(), re.MULTILINE
    )
    assert found is not None
    return found.group(1)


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
        :returns: The rule's answer to each, with the template there.
        """
        answers, _ = self.run_rule(list(requests), template=True)
        return answers

    def run_rule(
        self, requests: list[tuple[str, str, str, str]], *, template: bool
    ) -> tuple[list[str], list[list[str]]]:
        """
        Run the rule, installed for project ``demo``, in Node.

        :param requests: ``(action, user, verb, unit)`` each.
        :param template: Whether the unit's template is installed: every
            program the rule runs succeeds if so, and fails if not.
        :returns: The rule's answer to each request, and the argv of
            each program it ran.
        """
        with tempfile.TemporaryDirectory() as top:
            rule = Path(top, 'rule.js')
            rule.write_text(_RULE.read_text().replace('PROJECT', 'demo'))
            harness = Path(top, 'harness.js')
            harness.write_text(_HARNESS)
            result = subprocess.run(
                [
                    'node', str(harness), str(rule), json.dumps(requests),
                    json.dumps(template),
                ],
                capture_output=True, text=True, check=True, timeout=30,
                env={'PATH': os.environ.get('PATH', '/usr/bin:/bin')},
            )
        out = json.loads(result.stdout)
        answers: list[str] = out['answers']
        spawned: list[list[str]] = out['spawned']
        return answers, spawned

    def test_the_agent_may_start_a_run(self) -> None:
        units = (
            'omni-demo-campaign@m6-1.service',
            'omni-demo-campaign@_x.service',
            f'omni-demo-campaign@{"a" * 64}.service',
        )
        requests = [(_MANAGE, 'agent-demo', 'start', u) for u in units]
        self.assertEqual(self.answers(*requests), ['yes'] * len(units))

    def test_it_checks_for_the_installed_template(self) -> None:
        _, spawned = self.run_rule(
            [(_MANAGE, 'agent-demo', 'start', _RUN)], template=True
        )
        self.assertEqual(spawned, [[
            '/usr/bin/test', '-f',
            f'{_setup_constant("UNIT_DIR")}/omni-demo-campaign@.service',
        ]])

    def test_without_the_template_it_allows_nothing(self) -> None:
        # Else the agent could start a transient unit of the name.
        answers, _ = self.run_rule(
            [(_MANAGE, 'agent-demo', 'start', _RUN)], template=False
        )
        self.assertEqual(answers, ['not handled'])

    def test_it_runs_nothing_for_a_request_it_refuses(self) -> None:
        _, spawned = self.run_rule([
            (_MANAGE, 'agent-demo', 'stop', _RUN),
            (_MANAGE, 'agent-other', 'start', _RUN),
            (_MANAGE, 'agent-demo', 'start', 'omnigent-server.service'),
        ], template=True)
        self.assertEqual(spawned, [])

    def test_nothing_else_is_allowed(self) -> None:
        run = _RUN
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
        self.assertEqual(
            _service_settings(_UNIT)['EnvironmentFile'],
            f'{_setup_constant("ENV_DIR")}/PROJECT.env',
        )

    def test_the_start_waits_for_the_runners_checks(self) -> None:
        # The runner says it has started only once its credentials
        # pass (sbx_omnigent/runner/systemd_ready.py), so an agent's
        # start fails on a dead one instead of returning 0.
        self.assertEqual(_service_settings(_UNIT)['Type'], 'notify')

    def test_only_the_runner_may_say_it_has_started(self) -> None:
        self.assertEqual(_service_settings(_UNIT)['NotifyAccess'], 'main')

    def test_the_wait_for_the_checks_is_bounded(self) -> None:
        self.assertNotIn(
            _service_settings(_UNIT).get('TimeoutStartSec', 'infinity'),
            ('infinity', '0'),
        )

    def test_a_run_that_ends_is_not_started_again(self) -> None:
        self.assertEqual(_service_settings(_UNIT)['Restart'], 'no')

    def test_the_vm_budget_still_sees_other_users_runs(self) -> None:
        self.assertNotIn('ProtectProc', _service_settings(_UNIT))

    def test_the_rule_names_the_units_instances(self) -> None:
        self.assertIn(
            f'^{_UNIT.name.removesuffix(".service")}', _RULE.read_text()
        )



class TestTheSetupOrder(unittest.TestCase):
    """
    The rule is never installed while systemd lacks the template.

    setup-campaign.sh changes the host, so it never runs here: these
    read the order of its steps.
    """

    def test_the_rule_goes_in_after_systemd_sees_the_unit(self) -> None:
        text = _SETUP.read_text()
        steps = [
            text.index('omni-PROJECT-campaign@.service" \\\n'),
            text.index('\nsystemctl daemon-reload\n'),
            text.index('show -P FragmentPath'),
            text.index('omni-PROJECT-campaign.rules" \\\n'),
        ]
        self.assertEqual(steps, sorted(steps))

    def test_its_undo_removes_the_rule_before_the_unit(self) -> None:
        text = _SETUP.read_text()
        self.assertLess(
            text.index('  rm -f $RULES_DIR/$rule\n'),
            text.index('  rm -f $UNIT_DIR/$unit\n'),
        )

    def test_the_rule_of_its_old_name_goes_with_the_new_one(self) -> None:
        # It ran after a project's own rules and had no template check.
        text = _SETUP.read_text()
        self.assertIn('old_rule="60-omni-$project-campaign.rules"', text)
        self.assertGreater(
            text.index('\nrm -f -- "$RULES_DIR/$old_rule"\n'),
            text.index('omni-PROJECT-campaign.rules" \\\n'),
        )

    def test_the_rule_runs_ahead_of_a_projects_own_rules(self) -> None:
        self.assertIn(
            'rule="05-omni-$project-campaign.rules"', _SETUP.read_text()
        )


if __name__ == '__main__':
    unittest.main()
