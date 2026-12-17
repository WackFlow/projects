import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.events import Event
from app.models.entities import Chat, ChatSettings
from app.pipeline.base import Category, Finding, Severity, aggregate
from app.services import analysis_service as analysis
from app.services import event_service as events
from app.services.policy_service import apply_policy_config, portable_policy, validate_advanced


def test_preset_copy_keeps_group_opt_in_local() -> None:
    defaults = validate_advanced({})
    assert defaults["incident_cards_in_group"] is False
    assert defaults["moderation_preset"] == "custom"
    with pytest.raises(ValueError):
        validate_advanced({"incident_cards_in_group": "true"})
    with pytest.raises(ValueError):
        validate_advanced({"moderation_preset": "unknown"})
    chat = Chat(mode="auto")
    for opt_in in (False, True):
        source = ChatSettings(
            review_threshold=40,
            block_threshold=85,
            advanced={"moderation_preset": "soft", "incident_cards_in_group": not opt_in},
        )
        target = ChatSettings(advanced={"incident_cards_in_group": opt_in})
        apply_policy_config(chat, target, portable_policy(chat, source))
        assert target.advanced["incident_cards_in_group"] is opt_in
        assert target.advanced["moderation_preset"] == "soft"


def signal(rule: str, score: int, category: Category = Category.TOXICITY) -> Finding:
    return Finding(rule, rule, category, Severity.from_score(score), score, "test")


@pytest.mark.parametrize(
    ("finding", "expected"),
    [
        (signal("tox_ml_threat", 84), "review"),
        (signal("tox_ml_threat", 85), "block"),
        (signal("tox_self_harm_intent", 92), "block"),
        (signal("recruit_drug_trade", 90, Category.RECRUITMENT), "block"),
        (signal("scam_offer", 85, Category.SCAM), "block"),
        (signal("tox_hate_group", 85), "block"),
        (signal("tox_lexicon_directed", 90), "review"),
        (signal("spam", 99, Category.SPAM), "review"),
        (signal("tox_lexicon_solo", 38), "allow"),
    ],
)
@pytest.mark.asyncio
async def test_soft_analysis(
    monkeypatch: pytest.MonkeyPatch, finding: Finding, expected: str
) -> None:
    monkeypatch.setattr(analysis, "get_blacklist_values", AsyncMock(return_value=[]))
    monkeypatch.setattr(analysis, "load_link_lists", Mock())
    monkeypatch.setattr(analysis, "tfidf_score_text", Mock(return_value=0))
    detector = Mock(return_value=SimpleNamespace(findings=[finding], verdict=aggregate([finding])))
    monkeypatch.setattr(analysis, "analyze_l1", detector)
    quiet = finding.rule_id == "tox_lexicon_solo"
    outcome = await analysis.analyze_text(
        Mock(spec=AsyncSession), text="test", soft_preset=True, use_llm=quiet, cache=Mock()
    )
    assert detector.call_args.kwargs["block_threshold"] == 85
    assert outcome.action == expected
    assert outcome.requires_manual_review is (expected == "review")
    assert outcome.trace.get("quiet_log", False) is quiet
    assert not outcome.llm_called


@pytest.mark.asyncio
@pytest.mark.parametrize("shadow", [True, False])
async def test_quiet_event_journal_only(monkeypatch: pytest.MonkeyPatch, shadow: bool) -> None:
    settings = ChatSettings(
        advanced={"moderation_preset": "soft", "incident_cards_in_group": True},
        review_threshold=40,
        block_threshold=85,
        custom_rules_text="",
    )
    chat = Chat(id=1, org_id=1, platform="telegram", mode="auto", settings=settings)
    event = Event.model_validate(
        {
            "type": "message",
            "chat": {"external_id": "-1"},
            "user": {"id": "2"},
            "message": {"id": "3", "text": "бля, как же я устал"},
        }
    )
    cache = Mock(get=AsyncMock(return_value=None))
    cache.scope.return_value = Mock(get_list=AsyncMock(return_value=[]), push_bounded=AsyncMock())
    monkeypatch.setattr(events, "get_context_cache", lambda: cache)
    for name in ("create_initial_policy_version", "_global_ban_scope", "_update_activity"):
        monkeypatch.setattr(events, name, AsyncMock(return_value=None))
    monkeypatch.setattr(events, "assign_simhash_cluster", AsyncMock(return_value=None))
    monkeypatch.setattr(events, "bump_daily_stat", AsyncMock())
    hook = AsyncMock()
    monkeypatch.setattr(events, "dispatch_webhooks", hook)
    journal = AsyncMock(return_value=(SimpleNamespace(id=42), False))
    monkeypatch.setattr(events, "_create_incident_once", journal)
    monkeypatch.setattr(analysis, "get_blacklist_values", AsyncMock(return_value=[]))
    monkeypatch.setattr(analysis, "tfidf_score_text", Mock(return_value=0))
    monkeypatch.setattr(analysis, "_record_usage", AsyncMock())
    response = await events._process_event(
        AsyncMock(spec=AsyncSession), event, chat, cache, "test", time.perf_counter(), shadow
    )
    assert response.verdict == "allow" and response.incident_id == 42
    assert not response.actions and response.dry_run is shadow
    assert journal.await_args is not None
    assert journal.await_args.kwargs["action_taken"] == "quiet_log"
    assert journal.await_args.kwargs["actions"] == []
    hook.assert_not_awaited()
