from datetime import timedelta

from integrateiq.modules.executions.service import retry_delay
from integrateiq.modules.workflows.schemas import RetryPolicy


def test_retry_delay_caps_exponential_backoff_and_honors_provider_floor() -> None:
    policy = RetryPolicy(initial_delay_seconds=3, max_delay_seconds=10, jitter=False)
    delays = [retry_delay(policy, n, timedelta(0)).total_seconds() for n in range(4)]
    assert delays == [3, 6, 10, 10]
    assert retry_delay(policy, 1, timedelta(seconds=30)) == timedelta(seconds=30)


def test_jitter_stays_in_upper_half_of_capped_delay() -> None:
    policy = RetryPolicy(initial_delay_seconds=4, max_delay_seconds=10)
    for n, cap in enumerate([4, 8, 10, 10]):
        delay = retry_delay(policy, n, timedelta(0)).total_seconds()
        assert cap / 2 <= delay <= cap
