"""What the sbx service and its callers say to each other."""

from __future__ import annotations

import unittest

from sbx_omnigent.sbx_access.protocol import (
    MAX_SETUP,
    BuildImage,
    CheckEgress,
    ImageState,
    ListSandboxes,
    Probe,
    ProtocolError,
    Reply,
    Verdict,
    WhoAmI,
    read_reply,
    read_request,
    write_reply,
    write_request,
)


class TestReadingARequest(unittest.TestCase):
    def refused(self, line: bytes) -> str:
        with self.assertRaises(ProtocolError) as caught:
            read_request(line)
        return str(caught.exception)

    def test_a_probe(self) -> None:
        self.assertEqual(
            read_request(b'{"call": "probe"}'), Probe(call='probe')
        )

    def test_a_listing(self) -> None:
        self.assertEqual(
            read_request(b'{"call": "list"}'), ListSandboxes(call='list')
        )

    def test_what_a_caller_writes_is_what_the_service_reads(self) -> None:
        for request in (
            Probe(call='probe'),
            ListSandboxes(call='list'),
            WhoAmI(call='caller'),
            _check(),
            _build(),
            ImageState(call='image', pipeline='app', recipe=_build().recipe),
        ):
            with self.subTest(request=request):
                line = write_request(request)
                self.assertTrue(line.endswith(b'\n'))
                self.assertEqual(read_request(line.rstrip(b'\n')), request)

    def test_not_json(self) -> None:
        self.assertIn('not JSON', self.refused(b'probe'))

    def test_not_an_object(self) -> None:
        for line in (b'[]', b'"probe"', b'1', b'null'):
            with self.subTest(line=line):
                self.assertIn('not a JSON object', self.refused(line))

    def test_no_call(self) -> None:
        self.assertIn('names no call', self.refused(b'{}'))

    def test_an_unknown_call(self) -> None:
        self.assertIn("no call 'rm'", self.refused(b'{"call": "rm"}'))

    def test_a_call_of_the_wrong_type(self) -> None:
        self.assertIn('no call', self.refused(b'{"call": 1}'))

    def test_an_unknown_key(self) -> None:
        line = b'{"call": "probe", "argv": ["sbx", "rm"]}'
        self.assertIn("unknown key 'argv'", self.refused(line))


def _check(**fields: object) -> CheckEgress:
    raw: dict[str, object] = {
        'call': 'check-egress',
        'sandbox': 'egress-check-alpha-run-3fa2c1',
        'image': 'ghcr.io/example/host:v1',
        'hosts': ['sh.rustup.rs', 'deb.debian.org:80'],
        **fields,
    }
    return CheckEgress.model_validate(raw)


class TestAnEgressCheck(unittest.TestCase):
    """Nothing a check carries can reach sbx as a flag or a list."""

    def test_a_well_formed_check(self) -> None:
        self.assertEqual(_check().hosts, ('sh.rustup.rs', 'deb.debian.org:80'))

    def test_what_sbx_could_read_as_a_flag_is_refused(self) -> None:
        for field, value in (
            ('sandbox', '-rf'),
            ('image', '--pull'),
            ('hosts', ['--json']),
        ):
            with self.subTest(field=field), self.assertRaises(ValueError):
                _check(**{field: value})

    def test_a_host_that_is_a_list_or_a_pattern_is_refused(self) -> None:
        for host in ('a.example,b.example', '*.example', 'a b', '',
                     'https://a.example', 'a.example:0'):
            with self.subTest(host=host), self.assertRaises(ValueError):
                _check(hosts=[host])

    def test_no_hosts_or_too_many_are_refused(self) -> None:
        for hosts in ([], [f'h{i}.example' for i in range(65)]):
            with self.subTest(n=len(hosts)), self.assertRaises(ValueError):
                _check(hosts=hosts)

    def test_an_image_with_space_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            _check(image='a b')

    def test_a_refusal_names_the_field(self) -> None:
        line = b'{"call":"check-egress","sandbox":"x","image":"i",' + (
            b'"hosts":["-a"]}'
        )
        with self.assertRaisesRegex(ProtocolError, "malformed 'hosts'"):
            read_request(line)

    def test_a_missing_field_is_named(self) -> None:
        line = b'{"call":"check-egress","image":"i","hosts":["a"]}'
        with self.assertRaisesRegex(ProtocolError, "no 'sandbox'"):
            read_request(line)

    def test_the_allowlist_is_not_the_callers_to_give(self) -> None:
        line = write_request(_check()).rstrip(b'\n')[:-1] + (
            b',"allowlist":["*"]}'
        )
        with self.assertRaises(ProtocolError):
            read_request(line)


def _build(
    recipe: dict[str, object] | None = None, **fields: object
) -> BuildImage:
    raw: dict[str, object] = {
        'call': 'build-image',
        'sandbox': 'image-build-alpha-app-3fa2c1',
        'pipeline': 'app',
        'recipe': {
            'base': 'ghcr.io/example/host:v1',
            'setup': 'apt-get install -y jq',
            'cpus': 4,
            'memory': '6g',
            'timeout_s': 600.0,
            'claude_plugins': ['claude-security@claude-plugins-official'],
            **(recipe or {}),
        },
        **fields,
    }
    return BuildImage.model_validate(raw)


class TestAnImageBuild(unittest.TestCase):
    """Nothing a build carries can reach sbx as a flag, or name it."""

    def test_a_well_formed_build(self) -> None:
        self.assertEqual(_build().recipe.memory, '6g')

    def test_what_sbx_could_read_as_a_flag_is_refused(self) -> None:
        for recipe, fields in (
            (None, {'sandbox': '-rf'}),
            (None, {'pipeline': '--x'}),
            ({'base': '--pull'}, {}),
            ({'memory': '--memory'}, {}),
            ({'claude_plugins': ['--force']}, {}),
        ):
            with self.subTest(recipe=recipe, fields=fields), \
                    self.assertRaises(ValueError):
                _build(recipe, **fields)

    def test_memory_is_a_size_like_sbx_takes(self) -> None:
        for memory in ('6', '6 g', '6gb', '-6g', '', '6.5g'):
            with self.subTest(memory=memory), self.assertRaises(ValueError):
                _build({'memory': memory})

    def test_the_setup_is_bounded(self) -> None:
        for setup in ('', 'x' * (MAX_SETUP + 1)):
            with self.subTest(n=len(setup)), self.assertRaises(ValueError):
                _build({'setup': setup})

    def test_its_limits_are_bounded(self) -> None:
        for recipe in (
            {'timeout_s': 0.0}, {'timeout_s': -1.0}, {'timeout_s': 86401.0},
            {'cpus': 0}, {'cpus': 257},
            {'claude_plugins': [f'p{i}@m' for i in range(33)]},
        ):
            with self.subTest(recipe=recipe), self.assertRaises(ValueError):
                _build(recipe)

    def test_the_tag_is_not_the_callers_to_give(self) -> None:
        line = write_request(_build()).rstrip(b'\n')[:-1] + (
            b',"tag":"localhost/omni-sbx-beta:0123456789abcdef"}'
        )
        with self.assertRaisesRegex(ProtocolError, "unknown key 'tag'"):
            read_request(line)

    def test_an_unknown_key_in_the_recipe_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            _build({'egress': ['*']})


class TestReadingAReply(unittest.TestCase):
    def test_what_the_service_writes_is_what_a_caller_reads(self) -> None:
        for reply in (
            Reply(ok=True),
            Reply(ok=True, sandboxes=('a', 'b')),
            Reply(ok=False, error='no'),
            Reply(ok=True, project='alpha'),
            Reply(ok=True, tag='localhost/omni-sbx-app:0123', built=False),
            Reply(ok=True, verdicts=(
                Verdict(host='a.example', allowed=True, reason=''),
                Verdict(host='b.example', allowed=False, reason='denied'),
            )),
        ):
            with self.subTest(reply=reply):
                line = write_reply(reply)
                self.assertEqual(read_reply(line.rstrip(b'\n')), reply)

    def test_unknown_keys_are_ignored(self) -> None:
        self.assertEqual(
            read_reply(b'{"ok": true, "later": 1}'), Reply(ok=True)
        )

    def test_a_malformed_reply_is_refused(self) -> None:
        for line in (b'', b'nope', b'{}', b'{"ok": "yes"}',
                     b'{"ok": true, "sandboxes": [1]}'):
            with self.subTest(line=line), self.assertRaises(ProtocolError):
                read_reply(line)


if __name__ == '__main__':
    unittest.main()
