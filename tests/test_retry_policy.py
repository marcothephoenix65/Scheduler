from app.core.config import RetryPolicyConfig, settings
from app.core.retry import compute_next_retry_delay_seconds, resolve_retry_policy


def test_resolve_retry_policy_uses_defaults_when_no_overrides(monkeypatch):
    monkeypatch.setattr(settings, "initial_backoff_seconds", 5)
    monkeypatch.setattr(settings, "backoff_multiplier", 3)
    monkeypatch.setattr(settings, "max_backoff_seconds", 600)
    monkeypatch.setattr(settings, "retry_overrides_by_queue", {})
    monkeypatch.setattr(settings, "retry_overrides_by_job_type", {})

    policy = resolve_retry_policy("emails", "send_welcome")

    assert policy.initial_backoff_seconds == 5
    assert policy.backoff_multiplier == 3
    assert policy.max_backoff_seconds == 600


def test_resolve_retry_policy_prefers_job_type_over_queue(monkeypatch):
    monkeypatch.setattr(
        settings,
        "retry_overrides_by_queue",
        {
            "emails": RetryPolicyConfig(
                initial_backoff_seconds=10,
                backoff_multiplier=2,
                max_backoff_seconds=120,
            )
        },
    )
    monkeypatch.setattr(
        settings,
        "retry_overrides_by_job_type",
        {
            "send_welcome": RetryPolicyConfig(
                initial_backoff_seconds=2,
                backoff_multiplier=4,
                max_backoff_seconds=90,
            )
        },
    )

    policy = resolve_retry_policy("emails", "send_welcome")

    assert policy.initial_backoff_seconds == 2
    assert policy.backoff_multiplier == 4
    assert policy.max_backoff_seconds == 90


def test_compute_next_retry_delay_applies_jitter_and_floor(monkeypatch):
    monkeypatch.setattr(settings, "backoff_jitter_min_factor", 0.8)
    monkeypatch.setattr(settings, "backoff_jitter_max_factor", 1.2)

    policy = RetryPolicyConfig(
        initial_backoff_seconds=5,
        backoff_multiplier=3,
        max_backoff_seconds=600,
    )

    # When jitter is fixed at 1.0, attempt 3 should be 5 * 3^(3-1) = 45
    import app.core.retry as retry_module

    monkeypatch.setattr(retry_module.random, "uniform", lambda _a, _b: 1.0)

    delay = compute_next_retry_delay_seconds(3, policy)
    assert delay == 45
