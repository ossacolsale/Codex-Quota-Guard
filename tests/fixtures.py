"""Synthetic account and window inputs shared by Phase 3 tests."""

from codex_quota_guard.quota import Binding


NOW = 1_800_000_000
BINDING = Binding("synthetic-profile", "synthetic-user", "synthetic-account", frozenset({"synthetic-model"}))


def account_result() -> dict:
    return {"account": {"type": "chatgpt"}, "userId": BINDING.user_id, "requiresOpenaiAuth": True}


def quota_result(five_hour=25, weekly=40, *, sampled_at=NOW) -> dict:
    return {
        "accountId": BINDING.account_id,
        "ordinaryUsageAllowed": True,
        "rateLimitsByLimitId": {
            "codex": {
                "limitId": "codex",
                "primary": {"usedPercent": five_hour, "windowDurationMins": 300, "resetsAt": sampled_at + 100},
                "secondary": {"usedPercent": weekly, "windowDurationMins": 10_080, "resetsAt": sampled_at + 1000},
            }
        },
    }
