"""Signal broadcast through the real host, migrations and tenant RLS."""

import pytest

from .signal_broadcast_support import exercise_broadcast, exercise_multifile_start_release, exercise_start_lifecycle


pytestmark = pytest.mark.usefixtures("host_db")


@pytest.mark.parametrize("throw_kind", ["throw", "end"])
@pytest.mark.parametrize("catch_kind", ["catch", "boundary", "gateway"])
def test_broadcast_three_instances_and_signal_start_exactly_once(throw_kind, catch_kind):
    exercise_broadcast(throw_kind=throw_kind, catch_kind=catch_kind)


def test_celery_poller_drains_durable_broadcast_in_bounded_batches():
    exercise_broadcast(use_celery=True, limit=1)


@pytest.mark.parametrize("status", ["paused", "draft", "deleted"])
def test_signal_starts_follow_model_lifecycle(status):
    exercise_start_lifecycle(status)


def test_signal_starts_follow_all_published_files_and_captured_release():
    exercise_multifile_start_release()
