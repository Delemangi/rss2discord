from collections.abc import Callable
from functools import partial
from itertools import pairwise
from math import nextafter
from typing import Literal

import pytest

from rss2discord.runtime.scheduler import (
    JobOutcome,
    JobTiming,
    RuntimeScheduler,
    ScheduledJob,
    SchedulerControl,
    SchedulerJobs,
)


class FakeSchedulerClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleep_calls: list[float] = []
        self._sleep_result = True

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> bool:
        self.sleep_calls.append(seconds)
        self.now += seconds
        return self._sleep_result

    def interrupt_next_sleep(self) -> None:
        self._sleep_result = False


def test_scheduler_runs_ordinary_and_price_jobs_immediately_and_by_deadline() -> (
    None
):  # Given
    clock = FakeSchedulerClock()
    events: list[tuple[str, float]] = []

    def run_ordinary() -> None:
        events.append(("ordinary", clock.now))

    def run_price() -> None:
        events.append(("price", clock.now))

    def sleep_until_after_hour(seconds: float) -> bool:
        clock.sleep_calls.append(seconds)
        clock.now += seconds
        return clock.now < 3900

    scheduler = RuntimeScheduler(
        jobs=SchedulerJobs(
            ordinary=(
                ScheduledJob("ordinary", "ordinary", interval=300, run=run_ordinary),
            ),
            prices=(ScheduledJob("price", "price", interval=3600, run=run_price),),
        ),
        control=SchedulerControl(
            monotonic=clock.monotonic,
            sleep=sleep_until_after_hour,
            is_shutdown_requested=lambda: False,
        ),
    )

    # When
    scheduler.run()

    # Then
    assert events[:4] == [
        ("ordinary", 0),
        ("price", 0),
        ("ordinary", 300),
        ("ordinary", 600),
    ]
    assert events[-2:] == [("price", 3600), ("ordinary", 3600)]
    assert clock.sleep_calls == [300] * 13


def test_scheduler_runs_once_when_a_sleep_overruns_a_job_deadline() -> None:
    # Given
    clock = FakeSchedulerClock()
    events: list[float] = []

    def run_ordinary() -> None:
        events.append(clock.now)

    def oversleep_once(seconds: float) -> bool:
        clock.sleep_calls.append(seconds)
        clock.now += 1000
        return len(clock.sleep_calls) == 1

    scheduler = RuntimeScheduler(
        jobs=SchedulerJobs(
            ordinary=(
                ScheduledJob("ordinary", "ordinary", interval=300, run=run_ordinary),
            ),
            prices=(),
        ),
        control=SchedulerControl(
            monotonic=clock.monotonic,
            sleep=oversleep_once,
            is_shutdown_requested=lambda: False,
        ),
    )

    # When
    scheduler.run()

    # Then
    assert events == [0, 1000]
    assert clock.sleep_calls == [300, 200]


def test_scheduler_runs_ordinary_immediately_after_price_job_overruns_deadline() -> (
    None
):
    # Given
    clock = FakeSchedulerClock()
    events: list[tuple[str, float]] = []

    def run_ordinary() -> None:
        events.append(("ordinary", clock.now))

    def run_price() -> None:
        events.append(("price", clock.now))
        clock.now += 1000

    def fail_on_sleep(seconds: float) -> bool:
        raise AssertionError(
            f"scheduler slept for {seconds} seconds instead of catching up",
        )

    scheduler = RuntimeScheduler(
        jobs=SchedulerJobs(
            ordinary=(
                ScheduledJob("ordinary", "ordinary", interval=300, run=run_ordinary),
            ),
            prices=(ScheduledJob("price", "price", interval=3600, run=run_price),),
        ),
        control=SchedulerControl(
            monotonic=clock.monotonic,
            sleep=fail_on_sleep,
            is_shutdown_requested=lambda: len(events) >= 3,
        ),
    )

    # When
    scheduler.run()

    # Then
    assert events == [
        ("ordinary", 0),
        ("price", 0),
        ("ordinary", 1000),
    ]


def test_scheduler_stops_when_its_sleep_is_interrupted() -> None:
    # Given
    clock = FakeSchedulerClock()
    events: list[float] = []
    clock.interrupt_next_sleep()

    scheduler = RuntimeScheduler(
        jobs=SchedulerJobs(
            ordinary=(
                ScheduledJob(
                    "ordinary",
                    "ordinary",
                    interval=300,
                    run=lambda: events.append(clock.now),
                ),
            ),
            prices=(),
        ),
        control=SchedulerControl(
            monotonic=clock.monotonic,
            sleep=clock.sleep,
            is_shutdown_requested=lambda: False,
        ),
    )

    # When
    scheduler.run()

    # Then
    assert events == [0]
    assert clock.sleep_calls == [300]


def test_scheduler_closes_price_jobs_after_interrupted_sleep() -> None:
    clock = FakeSchedulerClock()
    clock.interrupt_next_sleep()
    events: list[str] = []
    scheduler = RuntimeScheduler(
        jobs=SchedulerJobs(
            ordinary=(
                ScheduledJob("ordinary", "ordinary", interval=300, run=lambda: None),
            ),
            prices=(
                ScheduledJob(
                    "price",
                    "price",
                    interval=3600,
                    run=lambda: events.append("run"),
                    close=lambda: events.append("close"),
                ),
            ),
        ),
        control=SchedulerControl(
            monotonic=clock.monotonic,
            sleep=clock.sleep,
            is_shutdown_requested=lambda: False,
        ),
    )

    scheduler.run()

    assert events == ["run", "close"]


def test_scheduler_preserves_run_failure_and_attempts_every_close() -> None:
    clock = FakeSchedulerClock()
    closed: list[str] = []

    def fail_run() -> None:
        raise RuntimeError("run failed")

    def fail_close() -> None:
        closed.append("first")
        raise ValueError("first close failed")

    scheduler = RuntimeScheduler(
        jobs=SchedulerJobs(
            ordinary=(
                ScheduledJob("ordinary", "ordinary", interval=300, run=fail_run),
            ),
            prices=(
                ScheduledJob(
                    "first",
                    "price",
                    interval=3600,
                    run=lambda: None,
                    close=fail_close,
                ),
                ScheduledJob(
                    "second",
                    "price",
                    interval=3600,
                    run=lambda: None,
                    close=lambda: closed.append("second"),
                ),
            ),
        ),
        control=SchedulerControl(
            monotonic=clock.monotonic,
            sleep=clock.sleep,
            is_shutdown_requested=lambda: False,
        ),
    )

    with pytest.raises(RuntimeError, match="run failed") as error:
        scheduler.run()

    assert closed == ["first", "second"]
    assert error.value.__notes__ == ["Job cleanup failed: first close failed"]


def test_scheduler_groups_multiple_cleanup_failures_without_primary_failure() -> None:
    clock = FakeSchedulerClock()
    clock.interrupt_next_sleep()

    def fail_first_close() -> None:
        raise ValueError("first close failed")

    def fail_second_close() -> None:
        raise TypeError("second close failed")

    scheduler = RuntimeScheduler(
        jobs=SchedulerJobs(
            ordinary=(
                ScheduledJob("ordinary", "ordinary", interval=300, run=lambda: None),
            ),
            prices=(
                ScheduledJob(
                    "first",
                    "price",
                    interval=3600,
                    run=lambda: None,
                    close=fail_first_close,
                ),
                ScheduledJob(
                    "second",
                    "price",
                    interval=3600,
                    run=lambda: None,
                    close=fail_second_close,
                ),
            ),
        ),
        control=SchedulerControl(
            monotonic=clock.monotonic,
            sleep=clock.sleep,
            is_shutdown_requested=lambda: False,
        ),
    )

    with pytest.raises(ExceptionGroup) as error:
        scheduler.run()

    assert [str(failure) for failure in error.value.exceptions] == [
        "first close failed",
        "second close failed",
    ]


def test_scheduler_does_not_treat_outer_handled_exception_as_primary() -> None:
    clock = FakeSchedulerClock()
    clock.interrupt_next_sleep()

    def fail_close() -> None:
        raise RuntimeError("close failed")

    def fail_outer() -> None:
        raise ValueError("outer failure")

    scheduler = RuntimeScheduler(
        jobs=SchedulerJobs(
            ordinary=(
                ScheduledJob("ordinary", "ordinary", interval=300, run=lambda: None),
            ),
            prices=(
                ScheduledJob(
                    "price",
                    "price",
                    interval=3600,
                    run=lambda: None,
                    close=fail_close,
                ),
            ),
        ),
        control=SchedulerControl(
            monotonic=clock.monotonic,
            sleep=clock.sleep,
            is_shutdown_requested=lambda: False,
        ),
    )

    outer_notes: list[str] | None = None
    try:
        fail_outer()
    except ValueError as outer_error:
        with pytest.raises(ExceptionGroup, match="Job cleanup failed"):
            scheduler.run()
        outer_notes = getattr(outer_error, "__notes__", None)

    assert outer_notes is None


def test_long_ordinary_job_does_not_starve_prices_or_next_feed() -> None:
    clock = FakeSchedulerClock()
    events: list[tuple[str, float]] = []
    timings: list[JobTiming] = []

    def slow() -> None:
        events.append(("slow", clock.now))
        clock.now += 1000

    RuntimeScheduler(
        SchedulerJobs(
            ordinary=(
                ScheduledJob("slow", "ordinary", 300, slow),
                ScheduledJob(
                    "next",
                    "ordinary",
                    300,
                    lambda: events.append(("next", clock.now)),
                ),
            ),
            prices=(
                ScheduledJob(
                    "price-a",
                    "price",
                    500,
                    lambda: events.append(("price-a", clock.now)),
                ),
                ScheduledJob(
                    "price-b",
                    "price",
                    500,
                    lambda: events.append(("price-b", clock.now)),
                ),
            ),
            ordinary_gap=61,
        ),
        SchedulerControl(clock.monotonic, clock.sleep, lambda: len(events) >= 4),
        observer=timings.append,
    ).run()

    assert events == [("slow", 0), ("price-a", 1000), ("price-b", 1000), ("next", 1061)]
    assert clock.sleep_calls == [61]
    assert timings[0] == JobTiming("slow", "ordinary", 0, 0, 1000)
    assert timings[-1] == JobTiming("next", "ordinary", 0, 1061, 1061)


def test_job_duration_keeps_original_phase_and_skips_missed_slots() -> None:
    clock = FakeSchedulerClock()
    starts: list[float] = []

    def run() -> None:
        starts.append(clock.now)
        clock.now += 25

    RuntimeScheduler(
        SchedulerJobs((ScheduledJob("a", "ordinary", 10, run),), ()),
        SchedulerControl(clock.monotonic, clock.sleep, lambda: len(starts) == 3),
    ).run()
    assert starts == [0, 30, 60]
    assert clock.sleep_calls == [5, 5]


def test_extreme_overrun_skips_arithmetically_and_preserves_due_peer() -> None:
    clock = FakeSchedulerClock()
    starts: list[float] = []

    def overrun() -> None:
        starts.append(clock.now)
        clock.now += 1_000_000_000_000

    RuntimeScheduler(
        SchedulerJobs(
            (ScheduledJob("slow", "ordinary", 1, overrun),),
            (ScheduledJob("peer", "price", 1, lambda: starts.append(clock.now)),),
        ),
        SchedulerControl(clock.monotonic, clock.sleep, lambda: len(starts) == 2),
    ).run()
    assert starts == [0, 1_000_000_000_000]
    assert clock.sleep_calls == []


@pytest.mark.parametrize("kind", ["ordinary", "price"])
@pytest.mark.parametrize("interval", [1e-320, 5e-324, 1e-20])
@pytest.mark.parametrize("duration", [0.1, 1_000_000_000_000.0])
def test_tiny_interval_overrun_preserves_peer_and_future_deadline(
    kind: Literal["ordinary", "price"],
    interval: float,
    duration: float,
) -> None:
    clock = FakeSchedulerClock()
    events: list[tuple[str, float]] = []

    def tiny() -> None:
        events.append(("tiny", clock.now))
        clock.now += duration

    jobs = (
        ScheduledJob("tiny", kind, interval, tiny),
        ScheduledJob("peer", kind, 300, lambda: events.append(("peer", clock.now))),
    )
    RuntimeScheduler(
        SchedulerJobs(
            jobs if kind == "ordinary" else (),
            jobs if kind == "price" else (),
        ),
        SchedulerControl(clock.monotonic, clock.sleep, lambda: len(events) == 3),
    ).run()

    assert events == [
        ("tiny", 0),
        ("peer", duration),
        ("tiny", nextafter(duration, float("inf"))),
    ]
    assert clock.sleep_calls == [nextafter(duration, float("inf")) - duration]


@pytest.mark.parametrize("kind", ["ordinary", "price"])
@pytest.mark.parametrize(
    ("started_at", "interval"),
    [(1.0, 1e-320), (1.0, 5e-324), (1e16, 0.1)],
)
def test_zero_duration_sub_ulp_interval_sleeps_before_every_repeat(
    kind: Literal["ordinary", "price"],
    started_at: float,
    interval: float,
) -> None:
    clock = FakeSchedulerClock()
    clock.now = started_at
    starts: list[float] = []
    jobs = (ScheduledJob("tiny", kind, interval, lambda: starts.append(clock.now)),)
    RuntimeScheduler(
        SchedulerJobs(
            jobs if kind == "ordinary" else (),
            jobs if kind == "price" else (),
        ),
        SchedulerControl(clock.monotonic, clock.sleep, lambda: len(starts) == 3),
    ).run()

    second = nextafter(started_at, float("inf"))
    third = nextafter(second, float("inf"))
    assert starts == [started_at, second, third]
    assert clock.sleep_calls == [second - started_at, third - second]


def test_empty_scheduler_finishes_without_sleeping() -> None:
    clock = FakeSchedulerClock()
    RuntimeScheduler(
        SchedulerJobs((), ()),
        SchedulerControl(clock.monotonic, clock.sleep, lambda: False),
    ).run()
    assert clock.sleep_calls == []


@pytest.mark.parametrize("gap", [0, 61])
def test_price_convoy_is_bounded_and_both_classes_keep_getting_service(
    gap: float,
) -> None:
    clock = FakeSchedulerClock()
    events: list[tuple[str, float]] = []

    def ordinary(name: str) -> None:
        events.append((name, clock.now))

    def price(name: str) -> None:
        events.append((name, clock.now))
        clock.now += 124

    RuntimeScheduler(
        SchedulerJobs(
            tuple(
                ScheduledJob(
                    f"ordinary-{index}",
                    "ordinary",
                    300,
                    partial(ordinary, f"ordinary-{index}"),
                )
                for index in range(34)
            ),
            tuple(
                ScheduledJob(
                    f"price-{index}",
                    "price",
                    300,
                    partial(price, f"price-{index}"),
                )
                for index in range(4)
            ),
            ordinary_gap=gap,
        ),
        SchedulerControl(clock.monotonic, clock.sleep, lambda: len(events) >= 140),
    ).run()

    assert events[:5] == [
        ("ordinary-0", 0),
        ("price-0", 0),
        ("ordinary-1", 124),
        ("price-1", 124),
        ("ordinary-2", 248),
    ]
    ordinary_events = [(name, at) for name, at in events if name.startswith("ordinary")]
    assert [name for name, _ in ordinary_events[:34]] == [
        f"ordinary-{index}" for index in range(34)
    ]
    # Once ready, an ordinary job waits only for the current price callback,
    # rather than all four simultaneously due 124-second price callbacks.
    assert all(
        following - previous == 124
        for (_, previous), (_, following) in pairwise(ordinary_events)
    )
    for index in range(4):
        starts = [at for name, at in events if name == f"price-{index}"]
        assert len(starts) > 10
        # Fixed-phase deadlines can change peer order; this is not strict
        # round-robin within the price class, but service remains bounded.
        assert max(b - a for a, b in pairwise(starts)) <= 5 * 124


def test_skipped_job_preserves_gap_phase_and_does_not_emit_attempt_timing() -> None:
    clock = FakeSchedulerClock()
    events: list[tuple[str, float]] = []
    timings: list[JobTiming] = []

    def skip() -> JobOutcome:
        events.append(("skip", clock.now))
        return JobOutcome.SKIPPED

    RuntimeScheduler(
        SchedulerJobs(
            (
                ScheduledJob("skip", "ordinary", 60, skip),
                ScheduledJob(
                    "attempt",
                    "ordinary",
                    60,
                    lambda: events.append(("attempt", clock.now)),
                ),
            ),
            (),
            ordinary_gap=61,
        ),
        SchedulerControl(clock.monotonic, clock.sleep, lambda: len(events) >= 6),
        observer=timings.append,
    ).run()

    assert events == [
        ("skip", 0),
        ("attempt", 0),
        ("skip", 61),
        ("attempt", 61),
        ("skip", 122),
        ("attempt", 122),
    ]
    assert [timing.scheduled_at for timing in timings] == [0, 60, 120]
    assert [timing.name for timing in timings] == ["attempt"] * 3


def test_overdue_skips_advance_fixed_phase_without_catchup_or_gap() -> None:
    clock = FakeSchedulerClock()
    skips: list[float] = []

    def skip() -> JobOutcome:
        skips.append(clock.now)
        return JobOutcome.SKIPPED

    def price() -> None:
        clock.now += 1000

    RuntimeScheduler(
        SchedulerJobs(
            (ScheduledJob("skip", "ordinary", 300, skip),),
            (ScheduledJob("price", "price", 3600, price),),
            ordinary_gap=61,
        ),
        SchedulerControl(clock.monotonic, clock.sleep, lambda: len(skips) >= 3),
    ).run()

    assert skips == [0, 1000, 1200]
    assert clock.sleep_calls == [200]


def test_failed_job_observation_cannot_mask_primary_exception() -> None:
    clock = FakeSchedulerClock()

    def fail_job() -> None:
        raise ValueError("primary")

    def fail_observer(timing: JobTiming) -> None:
        assert timing.name == "a"
        raise RuntimeError("observer")

    scheduler = RuntimeScheduler(
        SchedulerJobs((ScheduledJob("a", "ordinary", 1, fail_job),), ()),
        SchedulerControl(clock.monotonic, clock.sleep, lambda: False),
        observer=fail_observer,
    )
    with pytest.raises(ValueError, match="primary") as caught:
        scheduler.run()
    assert caught.value.__notes__ == ["Job timing observer failed: RuntimeError"]


@pytest.mark.parametrize(
    ("interval", "first_duration", "horizon"),
    [(60, 0, 86400), (300, 240, 3600)],
)
def test_gap_preserves_overdue_feed_priority_despite_price_cursor_resets(
    interval: float,
    first_duration: float,
    horizon: float,
) -> None:
    clock = FakeSchedulerClock()
    events: list[tuple[str, float]] = []

    def first() -> None:
        events.append(("first", clock.now))
        clock.now += first_duration

    RuntimeScheduler(
        SchedulerJobs(
            (
                ScheduledJob("first", "ordinary", interval, first),
                ScheduledJob(
                    "second",
                    "ordinary",
                    interval,
                    lambda: events.append(("second", clock.now)),
                ),
            ),
            (
                ScheduledJob(
                    "price",
                    "price",
                    interval,
                    lambda: events.append(("price", clock.now)),
                ),
            ),
            ordinary_gap=61,
        ),
        SchedulerControl(clock.monotonic, clock.sleep, lambda: clock.now >= horizon),
    ).run()

    ordinary = [(name, at) for name, at in events if name != "price"]
    assert len(ordinary) > 10
    assert [name for name, _ in ordinary] == [
        "first" if index % 2 == 0 else "second" for index in range(len(ordinary))
    ]
    assert ordinary[1] == ("second", first_duration + 61)
    for (name, previous), (_, following) in pairwise(ordinary):
        duration = first_duration if name == "first" else 0
        assert following - previous >= duration + 61
    for name in ("first", "second", "price"):
        starts = [at for kind, at in events if kind == name]
        assert starts[-1] >= horizon - 2 * (interval + first_duration + 61)


def test_staggered_initial_deadlines_spread_each_job_class() -> None:
    # Given
    clock = FakeSchedulerClock()
    events: list[tuple[str, float]] = []

    def runner(name: str) -> Callable[[], None]:
        return lambda: events.append((name, clock.now))

    ordinary = tuple(
        ScheduledJob(f"ordinary-{index}", "ordinary", 120, runner(f"ordinary-{index}"))
        for index in range(4)
    )
    prices = tuple(
        ScheduledJob(f"price-{index}", "price", 120, runner(f"price-{index}"))
        for index in range(2)
    )

    def sleep(seconds: float) -> bool:
        clock.sleep_calls.append(seconds)
        clock.now += seconds
        return clock.now < 120

    scheduler = RuntimeScheduler(
        SchedulerJobs(
            ordinary,
            prices,
            stagger_initial=True,
        ),
        SchedulerControl(clock.monotonic, sleep, lambda: False),
    )

    # When
    scheduler.run()

    # Then - each class is phased across its own interval
    assert [at for name, at in events if name.startswith("ordinary")][:4] == [
        0,
        30,
        60,
        90,
    ]
    assert [at for name, at in events if name.startswith("price")][:2] == [0, 60]


def test_restarted_jobs_continue_from_their_last_run() -> None:
    # Given
    clock = FakeSchedulerClock()
    events: list[tuple[str, float]] = []

    def job(name: str, interval: float, age: float | None) -> ScheduledJob:
        return ScheduledJob(
            name,
            "ordinary",
            interval,
            lambda: events.append((name, clock.now)),
            last_run_age=age,
        )

    def sleep(seconds: float) -> bool:
        clock.now += seconds
        return clock.now < 200

    scheduler = RuntimeScheduler(
        SchedulerJobs(
            (
                job("recent", 100, 40),
                job("overdue", 100, 130),
                job("very-overdue", 100, 350),
                job("new", 100, None),
            ),
            (),
            stagger_initial=True,
        ),
        SchedulerControl(clock.monotonic, sleep, lambda: False),
    )

    # When
    scheduler.run()

    # Then - overdue jobs run at once, oldest first, and keep their own phase;
    # a new job follows them without waiting
    assert events == [
        ("very-overdue", 0),
        ("overdue", 0),
        ("new", 0),
        ("very-overdue", 50),
        ("recent", 60),
        ("overdue", 70),
        ("new", 100),
        ("very-overdue", 150),
        ("recent", 160),
        ("overdue", 170),
    ]


@pytest.mark.parametrize("age", [-1, float("nan"), float("inf")])
def test_last_run_age_must_be_nonnegative_and_finite(age: float) -> None:
    with pytest.raises(ValueError, match="Last run age"):
        ScheduledJob("feed", "ordinary", 60, lambda: None, last_run_age=age)


def test_host_gap_delays_only_jobs_on_the_same_host() -> None:
    # Given
    clock = FakeSchedulerClock()
    events: list[tuple[str, float]] = []
    jobs = (
        ScheduledJob(
            "slow-a",
            "ordinary",
            100,
            lambda: events.append(("slow-a", clock.now)),
            host="slow.test",
        ),
        ScheduledJob(
            "slow-b",
            "ordinary",
            100,
            lambda: events.append(("slow-b", clock.now)),
            host="slow.test",
        ),
        ScheduledJob(
            "fast",
            "ordinary",
            100,
            lambda: events.append(("fast", clock.now)),
            host="fast.test",
        ),
    )

    def sleep(seconds: float) -> bool:
        clock.sleep_calls.append(seconds)
        clock.now += seconds
        return clock.now < 100

    scheduler = RuntimeScheduler(
        SchedulerJobs(
            jobs,
            (),
            host_gaps={"slow.test": 30},
        ),
        SchedulerControl(clock.monotonic, sleep, lambda: False),
    )

    # When
    scheduler.run()

    # Then - the second slow-host job waits for that host only
    assert events[:3] == [
        ("slow-a", 0),
        ("fast", 0),
        ("slow-b", 30),
    ]


def test_default_host_gap_applies_to_every_host() -> None:
    # Given
    clock = FakeSchedulerClock()
    events: list[tuple[str, float]] = []

    def make_job(name: str, host: str) -> ScheduledJob:
        return ScheduledJob(
            name,
            "ordinary",
            100,
            lambda: events.append((name, clock.now)),
            host=host,
        )

    def sleep(seconds: float) -> bool:
        clock.sleep_calls.append(seconds)
        clock.now += seconds
        return clock.now < 100

    scheduler = RuntimeScheduler(
        SchedulerJobs(
            (make_job("first", "one.test"), make_job("second", "one.test")),
            (),
            default_host_gap=10,
        ),
        SchedulerControl(clock.monotonic, sleep, lambda: False),
    )

    # When
    scheduler.run()

    # Then
    assert events[:2] == [("first", 0), ("second", 10)]


def _run_jobs_on_a_host(
    outcomes: dict[str, list[JobOutcome]],
    *,
    until: float,
) -> list[tuple[str, float]]:
    """Run jobs named "<host>-<letter>", each check taking one second."""
    clock = FakeSchedulerClock()
    events: list[tuple[str, float]] = []

    def check(name: str) -> JobOutcome:
        events.append((name, clock.now))
        clock.now += 1
        remaining = outcomes[name]
        return remaining.pop(0) if remaining else JobOutcome.ATTEMPTED

    def sleep(seconds: float) -> bool:
        clock.now += seconds
        return clock.now < until

    RuntimeScheduler(
        SchedulerJobs(
            tuple(
                ScheduledJob(
                    name,
                    "ordinary",
                    10_000,
                    partial(check, name),
                    host=name.partition("-")[0],
                )
                for name in outcomes
            ),
            (),
        ),
        SchedulerControl(clock.monotonic, sleep, lambda: False),
    ).run()
    return events


def test_an_unavailable_host_is_probed_until_it_answers() -> None:
    down = JobOutcome.UNAVAILABLE

    events = _run_jobs_on_a_host(
        {
            "down-a": [down],
            "down-b": [down],
            "down-c": [down],
            "down-d": [],
            "down-e": [],
            "up-a": [],
        },
        until=5_000,
    )

    assert events == [
        ("down-a", 0),
        ("down-b", 1),
        ("up-a", 2),
        # One job tries the host after each pause; an answer releases the rest.
        ("down-c", 302),
        ("down-d", 603),
        ("down-e", 604),
    ]


def test_an_answer_between_failures_does_not_pause_the_host() -> None:
    down = JobOutcome.UNAVAILABLE

    events = _run_jobs_on_a_host(
        {"site-a": [down], "site-b": [], "site-c": [down], "site-d": []},
        until=5_000,
    )

    assert events == [("site-a", 0), ("site-b", 1), ("site-c", 2), ("site-d", 3)]


def test_one_failing_job_never_pauses_its_host() -> None:
    clock = FakeSchedulerClock()
    events: list[float] = []

    def check() -> JobOutcome:
        events.append(clock.now)
        return JobOutcome.UNAVAILABLE

    def sleep(seconds: float) -> bool:
        clock.now += seconds
        return clock.now < 250

    RuntimeScheduler(
        SchedulerJobs((ScheduledJob("only", "ordinary", 60, check, host="a"),), ()),
        SchedulerControl(clock.monotonic, sleep, lambda: False),
    ).run()

    assert events == [0, 60, 120, 180, 240]
