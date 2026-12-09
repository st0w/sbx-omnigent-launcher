"""The sbx service building pipeline images for its callers."""

from __future__ import annotations

import threading
import unittest

from sbx_omnigent import egress, image
from sbx_omnigent.pipeline.errors import PipelineError
from sbx_omnigent.pipeline.image_spec import ImageSpec, tag_for
from sbx_omnigent.sbx_access.calls import Sbx, answer
from sbx_omnigent.sbx_access.config import Caller
from sbx_omnigent.sbx_access.images import TagLocks
from sbx_omnigent.sbx_access.protocol import (
    BuildImage,
    ImageState,
    Recipe,
    Reply,
)
from sbx_omnigent.vm_budget.record import BudgetError
from tests.support.sbx_vms import FakeImages, FakeVms

_ALPHA = Caller('run-alpha', 5001, 'alpha', '/srv/runs/alpha')
_BOX = 'image-build-alpha-app-3fa2c1'
_RECIPE = Recipe(
    base='ghcr.io/example/host:v1',
    setup='apt-get install -y jq',
    memory='6g',
    timeout_s=600.0,
)
_SPEC = ImageSpec(
    base='ghcr.io/example/host:v1',
    setup='apt-get install -y jq',
    memory='6g',
    timeout_s=600.0,
)
_TAG = tag_for('app', _SPEC)


def _state(recipe: Recipe = _RECIPE) -> ImageState:
    return ImageState(call='image', pipeline='app', recipe=recipe)


def _build(sandbox: str = _BOX, recipe: Recipe = _RECIPE) -> BuildImage:
    return BuildImage(
        call='build-image', sandbox=sandbox, pipeline='app', recipe=recipe
    )


class _Case(unittest.TestCase):
    def setUp(self) -> None:
        self.vms = FakeVms()
        self.images = FakeImages(self.vms)

    def ask(self, request: ImageState | BuildImage) -> Reply:
        return answer(
            request, _ALPHA,
            Sbx(vms=self.vms.vms(), images=self.images.images()),
        )


class TestWhatAnImageIsBuiltAs(_Case):
    def test_the_service_names_it_from_the_recipe(self) -> None:
        self.assertEqual(
            self.ask(_state()), Reply(ok=True, tag=_TAG, built=False)
        )

    def test_a_built_one_says_so(self) -> None:
        self.images.built_tags.add(_TAG)
        self.assertTrue(self.ask(_state()).built)

    def test_asking_makes_no_vm(self) -> None:
        self.ask(_state())
        self.assertEqual((self.vms.claimed, self.images.builds), ([], []))

    def test_a_plugin_that_cannot_be_read_is_refused(self) -> None:
        self.images.tag_error = PipelineError(
            'image.claude_plugins: absent@nowhere is not installed'
        )
        reply = self.ask(_state())
        self.assertFalse(reply.ok)
        self.assertIn('absent@nowhere', reply.error or '')

    def test_a_recipe_a_pipeline_could_not_declare_is_refused(self) -> None:
        twice = _RECIPE.model_copy(update={
            'claude_plugins': ('a@market', 'a@market'),
        })
        reply = self.ask(_state(twice))
        self.assertFalse(reply.ok)
        self.assertIn('twice', reply.error or '')


class TestBuildingAnImage(_Case):
    def test_it_is_built_as_the_tag_the_service_names(self) -> None:
        self.assertEqual(
            self.ask(_build()), Reply(ok=True, tag=_TAG, built=True)
        )
        ((tag, spec, name, _allow),) = self.images.builds
        self.assertEqual((tag, spec, name), (_TAG, _SPEC, _BOX))

    def test_the_operators_allowlist_scopes_it(self) -> None:
        self.vms.allow = ('pypi.org', 'deb.debian.org:80')
        self.ask(_build())
        self.assertEqual(
            self.images.builds[0][3], ('pypi.org', 'deb.debian.org:80')
        )

    def test_it_is_charged_to_the_callers_claim(self) -> None:
        self.ask(_build())
        self.assertEqual(self.vms.claimed, [(5001, _BOX, '6g')])

    def test_the_vm_is_up_only_while_charged(self) -> None:
        self.ask(_build())
        self.assertEqual(
            (self.images.charged_while_building, self.vms.open), ([1], 0)
        )

    def test_a_built_one_is_not_built_again_nor_charged(self) -> None:
        self.images.built_tags.add(_TAG)
        self.assertEqual(self.ask(_build()).tag, _TAG)
        self.assertEqual((self.images.builds, self.vms.claimed), ([], []))

    def test_another_projects_name_is_refused(self) -> None:
        reply = self.ask(_build('image-build-beta-app-3fa2c1'))
        self.assertFalse(reply.ok)
        self.assertIn("'alpha' may give", reply.error or '')
        self.assertEqual((self.images.builds, self.vms.claimed), ([], []))

    def test_another_kind_of_vm_is_refused(self) -> None:
        reply = self.ask(_build('egress-check-alpha-app-3fa2c1'))
        self.assertFalse(reply.ok)
        self.assertEqual(self.images.builds, [])

    def test_no_room_set_aside_builds_nothing(self) -> None:
        self.vms.budget_error = BudgetError('no room was set aside')
        reply = self.ask(_build())
        self.assertEqual(
            (reply.ok, reply.error), (False, 'no room was set aside')
        )
        self.assertEqual(self.images.builds, [])

    def test_no_allowlist_builds_nothing(self) -> None:
        self.vms.policy_error = egress.PolicyError('no allowlist published')
        reply = self.ask(_build())
        self.assertEqual(reply.error, 'no allowlist published')
        self.assertEqual(
            (self.images.builds, self.vms.claimed), ([], [])
        )

    def test_a_failed_build_says_why(self) -> None:
        self.images.build_error = image.ImageError('image.setup failed')
        reply = self.ask(_build())
        self.assertEqual(
            (reply.ok, reply.error), (False, 'image.setup failed')
        )


class TestOneBuildPerTag(_Case):
    """A second runner of the pipeline waits for the first build."""

    def _first_build(self) -> threading.Thread:
        self.images.hold = threading.Event()
        first = threading.Thread(target=self.ask, args=(_build(),))
        first.start()
        self.assertTrue(self.images.started.wait(5))
        return first

    def test_a_second_build_waits_and_does_not_build_again(self) -> None:
        first = self._first_build()
        replies: list[Reply] = []
        second = threading.Thread(
            target=lambda: replies.append(self.ask(
                _build('image-build-alpha-app-aaaaaa')
            ))
        )
        second.start()
        second.join(0.2)
        self.assertTrue(second.is_alive())
        assert self.images.hold is not None
        self.images.hold.set()
        first.join(5)
        second.join(5)
        self.assertEqual(len(self.images.builds), 1)
        self.assertEqual(replies[0].tag, _TAG)

    def test_asking_waits_for_a_build_under_way(self) -> None:
        first = self._first_build()
        replies: list[Reply] = []
        asker = threading.Thread(
            target=lambda: replies.append(self.ask(_state()))
        )
        asker.start()
        asker.join(0.2)
        self.assertTrue(asker.is_alive())
        assert self.images.hold is not None
        self.images.hold.set()
        first.join(5)
        asker.join(5)
        self.assertTrue(replies[0].built)

    def test_another_tag_does_not_wait(self) -> None:
        first = self._first_build()
        other = _RECIPE.model_copy(update={'setup': 'make other'})
        try:
            self.assertFalse(self.ask(_state(other)).built)
        finally:
            assert self.images.hold is not None
            self.images.hold.set()
            first.join(5)


class TestTagLocks(unittest.TestCase):
    def test_a_lock_nobody_needs_is_dropped(self) -> None:
        locks = TagLocks()
        with locks.held('a'):
            self.assertEqual(locks.waiting(), 1)
        self.assertEqual(locks.waiting(), 0)

    def test_it_is_kept_while_another_waits(self) -> None:
        locks = TagLocks()
        entered = threading.Event()

        def wait() -> None:
            with locks.held('a'):
                entered.set()

        with locks.held('a'):
            waiter = threading.Thread(target=wait)
            waiter.start()
            waiter.join(0.1)
            self.assertFalse(entered.is_set())
        waiter.join(5)
        self.assertEqual((entered.is_set(), locks.waiting()), (True, 0))

    def test_a_failure_lets_go(self) -> None:
        locks = TagLocks()
        with self.assertRaises(RuntimeError), locks.held('a'):
            raise RuntimeError('build failed')
        self.assertEqual(locks.waiting(), 0)


if __name__ == '__main__':
    unittest.main()
