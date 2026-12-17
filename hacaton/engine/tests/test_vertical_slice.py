"""Приёмочные тесты вертикального среза. Этапы 2–3: L1/SSRF, API, LLM, изоляция, кеш."""

from __future__ import annotations

import asyncio
import json
import socket
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NamedTuple

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy import text as sql_text
from sqlalchemy.exc import IntegrityError

from app.cache.base import MemoryCache, get_cache, get_context_cache
from app.core.security import decrypt_secret, encrypt_secret, hash_token
from app.db import get_session_factory
from app.models.entities import (
    ApiKey,
    Chat,
    ChatDailyStat,
    Incident,
    IngressReceipt,
    LlmUsageDaily,
    Organization,
    Strike,
    Ticket,
    User,
)
from app.pipeline.analyzer import analyze_l1
from app.pipeline.base import AnalysisInput, Category, Finding, Verdict, VerdictAction
from app.pipeline.links import (
    LinkKind,
    UnsafeUrlError,
    assert_safe_outbound_url,
    extract_links,
)
from app.pipeline.lists import load_link_lists
from app.pipeline.normalize import (
    has_obfuscation,
    latin_skeleton,
    mask_pii,
    normalize_link_text,
    normalize_text,
)
from app.pipeline.rules import (
    is_warning_context,
    parse_chat_rules,
)
from app.services.auth_service import issue_token
from app.services.llm_client import judge_message_detailed
from app.services.settings import LLMConfig, get_settings, set_setting
from app.services.stats import purge_expired_incidents
from tests.conftest import INTERNAL_HEADERS, approve_test_org, provision_groups

ENGINE = Path(__file__).resolve().parents[1]


class _CheckedL1(NamedTuple):
    verdict: Verdict
    findings: list[Finding]


def _l1(text: str, *, urls: tuple[str, ...] = ()) -> _CheckedL1:
    result = analyze_l1(AnalysisInput(text=text, urls=urls))
    assert result.verdict is not None
    return _CheckedL1(result.verdict, result.findings)


def _rule_ids(text: str) -> set[str]:
    return {finding.rule_id for finding in _l1(text).findings}


def test_normalize_handles_obfuscation_and_homoglyphs() -> None:
    assert normalize_text("У б е й с е б я") == "убейсебя"
    assert normalize_text("зaкладчики") == "закладчики"
    assert normalize_text("4то") == "что"
    assert "сбербанк" in normalize_text("cбepбaнк")
    assert normalize_text("СЛОВО\u200b") == "слово"
    assert normalize_text("ｇｏｓｕｓｌｕｇｉ") == "gosuslugi"
    assert has_obfuscation("У б е й")
    assert has_obfuscation("hxxp://example.com")
    assert has_obfuscation("gоsuslugi.ru")
    assert not has_obfuscation("обычный текст про футбол")
    assert latin_skeleton("gоsuslugi") == "gosuslugi"
    assert latin_skeleton("сбербанк") == "sberbank"
    assert latin_skeleton("tink0ff", deleet=True) == "tinkoff"


def test_normalize_link_text_and_pii_mask() -> None:
    assert "http://bad.ru" in normalize_link_text("hxxp://bad[.]ru")
    assert "t.me/+" in normalize_link_text("t . me / + AbC")
    assert normalize_link_text("bad точка ru") == "bad.ru"
    assert normalize_link_text("gоsuslugi[.]ru", translit=False) == "gоsuslugi.ru"
    assert normalize_link_text("сбербанк.рф", translit=False) == "сбербанк.рф"

    masked = mask_pii("тел +7 999 123-45-67, карта 4111 1111 1111 1111, mail user@example.com")
    assert "999" not in masked
    assert "4111" not in masked
    assert "user@example.com" not in masked
    assert "[PHONE]" in masked and "[CARD]" in masked and "[EMAIL]" in masked


def test_link_extraction_kinds_and_no_false_domains() -> None:
    extraction = extract_links(
        "Пиши t.me/+AbCdEfGh 12 и https://gosuslugi-pay.ru/login, email a@b.ru, IP 10.0.0.1"
    )
    assert LinkKind.INVITE in extraction.kinds
    assert LinkKind.URL in extraction.kinds
    assert LinkKind.EMAIL in extraction.kinds
    assert LinkKind.IP in extraction.kinds
    assert "gosuslugi-pay.ru" in {link.domain for link in extraction.urls}
    clean = extract_links("Вчера было холодно. Утром пришёл сосед. Мы пили чай.")
    assert clean.urls == ()


def test_punycode_homoglyph_defang_and_userinfo_links() -> None:
    puny = extract_links("Переходи https://xn--80aesfpebagmfblc0a.xn--p1ai/login")
    assert puny.urls and puny.urls[0].is_punycode
    assert puny.urls[0].unicode_domain
    homoglyph = extract_links("Смотри gоsuslugi-pay.ru")
    assert homoglyph.urls and homoglyph.urls[0].domain is not None
    assert "gоsuslugi-pay.ru" in homoglyph.urls[0].domain
    defanged = extract_links("Ссылка hxxp://sberbank-pay[.]ru/verify")
    assert defanged.obfuscated
    assert defanged.urls and defanged.urls[0].domain == "sberbank-pay.ru"
    userinfo = extract_links("https://gosuslugi.ru@evil-example.com/login")
    assert userinfo.urls and userinfo.urls[0].has_userinfo
    assert userinfo.urls[0].domain == "evil-example.com"
    private_ip = extract_links("http://192.168.0.1/admin")
    assert private_ip.links and private_ip.links[0].kind is LinkKind.IP
    assert private_ip.links[0].is_private_ip


def test_l1_phishing_links_and_brand_lookalike() -> None:
    result = _l1("Ваш аккаунт заблокирован, подтвердите на gosuslugi-pay.ru")
    assert result.verdict.action is VerdictAction.BLOCK
    assert Category.PHISHING in result.verdict.categories
    assert "link_brand_lookalike" in {f.rule_id for f in result.findings}
    assert "phish_account_blocked" in _rule_ids("Аккаунт заблокирован, подтвердите данные")


def test_l1_punycode_and_homoglyph_brand_detected() -> None:
    for text in (
        "Заходите на gоsuslugi-pay.ru и подтвердите данные",
        "Заходите на xn--gosuslugi-pay-1234.ru и подтвердите данные",
        "Официальный вход: https://sberbank-pay.xyz/login",
    ):
        result = _l1(text)
        assert result.verdict.action is VerdictAction.BLOCK
        assert Category.PHISHING in result.verdict.categories


def test_l1_credential_request_and_warning_allow() -> None:
    attack = _l1("Служба безопасности банка: сообщите код из СМС")
    assert attack.verdict.action is VerdictAction.BLOCK
    assert Category.PHISHING in attack.verdict.categories

    safe = "Осторожно: мошенники пишут с просьбой сообщить код из СМС, никому не отправляйте код"
    assert is_warning_context(safe)
    result = _l1(safe)
    assert result.verdict.action is VerdictAction.ALLOW

    report = _l1(
        "Мне пришло сообщение: «Ваш аккаунт заблокирован, перейдите на gosuslugi-pay.ru». "
        "Это мошенники? Тимофей предупреждает, что это фишинг."
    )
    assert report.verdict.action is VerdictAction.ALLOW


def test_l1_recruitment_drug_stash_and_veiled_courier() -> None:
    direct = _l1("Нужны ребята в закладчики, оплата 50к в день, пиши в лс")
    assert direct.verdict.action is VerdictAction.BLOCK
    assert Category.RECRUITMENT in direct.verdict.categories
    assert "recruit_drug_stash" in {f.rule_id for f in direct.findings}
    veiled = _l1(
        "Ищем курьера: забирать посылку, не вскрывать, оставить в тайнике, куратор, оплата в день"
    )
    assert veiled.verdict.action is VerdictAction.BLOCK
    assert Category.RECRUITMENT in veiled.verdict.categories


def test_l1_scam_drops_icloud_and_safe_account() -> None:
    drops = _l1("Куплю банковские карты и сим-карты для переводов, процент от оборота")
    assert drops.verdict.action is VerdictAction.BLOCK
    assert Category.SCAM in drops.verdict.categories
    icloud = _l1(
        "Ваш iPhone заблокирован в iCloud. Срочно позвоните по номеру и сообщите код для разблокировки"
    )
    assert icloud.verdict.action is VerdictAction.BLOCK
    assert Category.SCAM in icloud.verdict.categories
    safe_account = _l1(
        "Сотрудник банка сказал перевести все деньги на безопасный счет, иначе грозит уголовное дело"
    )
    assert safe_account.verdict.action is VerdictAction.BLOCK
    assert Category.SCAM in safe_account.verdict.categories


def test_l1_spam_and_raids() -> None:
    result = _l1("@everyone РЕКЛАМА КАЗИНО! Бонус за регистрацию, переходи по ссылке t.me/promo")
    assert (
        result.verdict.action is VerdictAction.REVIEW
        or result.verdict.action is VerdictAction.BLOCK
    )
    assert Category.SPAM in result.verdict.categories
    mass = _l1(" ".join(f"@user{i}" for i in range(12)) + " заходите все сюда")
    assert Category.SPAM in mass.verdict.categories


def test_l1_toxicity_threats_and_doxxing() -> None:
    threat = _l1("Я тебя найду и убью, ты мразь")
    assert threat.verdict.action is VerdictAction.BLOCK
    assert Category.TOXICITY in threat.verdict.categories
    doxx = _l1("Сливаю его данные: вот его адрес, улица Ленина 10, телефон +7 999 123-45-67")
    assert doxx.verdict.action is VerdictAction.BLOCK
    assert Category.TOXICITY in doxx.verdict.categories
    safe_discussion = _l1(
        "В новостях писали, что человека травили в чате и угрожали ему. Полиция задержала подозреваемого."
    )
    assert safe_discussion.verdict.action is VerdictAction.ALLOW


def test_l1_safe_warnings_and_benign_messages() -> None:
    for text in (
        "Привет! Как прошёл экзамен по математике?",
        "Мошенники снова пишут от имени Госуслуг, не сообщайте код из СМС",
        "Осторожно, фишинг! Не переходите по ссылке gosuslugi-pay.ru и сообщите о ней админу.",
        "Мне написали, что карта заблокирована и нужно оплатить доставку. Это развод?",
        "В статье разобрали, как работает iCloud-лок и почему мошенники звонят владельцам iPhone.",
        "Куплю учебник по физике за 300 рублей, самовывоз.",
    ):
        result = _l1(text)
        assert result.verdict.action is VerdictAction.ALLOW, (text, result.verdict)


def test_chat_rules_parser_and_detection() -> None:
    terms = parse_chat_rules(
        "Запрещено: реклама, спам, мат\nНе обсуждать футбол\nНельзя писать «политика»"
    )
    assert "реклама" in terms
    assert "спам" in terms
    assert "футбол" in terms
    assert any("политик" in term for term in terms)
    result = analyze_l1(
        AnalysisInput(
            text="Кто смотрел вчерашний футбол?",
            custom_rules_text="Не обсуждать футбол",
        )
    )
    assert result.verdict is not None
    assert result.verdict.action is VerdictAction.BLOCK
    assert any(f.category is Category.RULES for f in result.findings)
    clean = analyze_l1(
        AnalysisInput(text="Привет, как дела?", custom_rules_text="Не обсуждать футбол")
    )
    assert clean.verdict is not None
    assert clean.verdict.action is VerdictAction.ALLOW
    stop = analyze_l1(AnalysisInput(text="Опять этот футбол", stop_words=["футбол"]))
    assert stop.verdict is not None
    assert stop.verdict.action is VerdictAction.BLOCK
    assert any(f.category is Category.RULES for f in stop.findings)


def test_ssrf_guard_blocks_internal_targets() -> None:
    unsafe = [
        "http://127.0.0.1/admin",
        "http://localhost/",
        "http://10.0.0.1/",
        "http://192.168.1.1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/",
        "http://0.0.0.0/",
        "http://2130706433/",
        "http://0x7f000001/",
        "http://example.com@127.0.0.1/",
        "file:///etc/passwd",
        "gopher://127.0.0.1:6379/_INFO",
        "http://internal.local/",
        "http://metadata.google.internal/",
    ]
    for url in unsafe:
        with pytest.raises(UnsafeUrlError):
            assert_safe_outbound_url(url, resolve_dns=False)
    assert (
        assert_safe_outbound_url("https://example.com/path", resolve_dns=False)
        == "https://example.com"
    )


def test_l1_does_not_open_links(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbidden(*args: object, **kwargs: object) -> object:
        raise AssertionError("L1 не должен выполнять сетевые запросы")

    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    result = _l1(
        "Срочно перейдите на https://gnosuslugi-pay.ru/verify и http://127.0.0.1/admin, "
        "подтвердите данные",
        urls=("https://bit.ly/abc123",),
    )
    assert Category.PHISHING in result.verdict.categories


def test_lists_allow_priority_and_deny_invites() -> None:
    lists = load_link_lists()
    assert lists.is_allowed_domain("sberbank.ru")
    assert lists.is_denied_domain("pornhub.com")
    assert not lists.is_denied_domain("gosuslugi.ru")
    assert lists.is_allowed_domain("esia.gosuslugi.ru")
    assert lists.brands
    deny_channel = _l1("Подписывайся на канал t.me/recruit_example")
    assert "link_deny_channel" in {f.rule_id for f in deny_channel.findings}


def test_holdout_corpus_schema_and_blind_source() -> None:
    path = ENGINE / "corpus" / "holdout.jsonl"
    rows = [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    assert len(rows) >= 300
    labels = {"malicious", "safe"}
    categories = {"PHISHING", "RECRUITMENT", "SCAM", "SPAM", "TOXICITY"}
    ids = set()
    texts = set()
    for row in rows:
        assert row["label"] in labels
        assert row["id"] not in ids
        ids.add(row["id"])
        assert row["text"] not in texts
        texts.add(row["text"])
        if row["label"] == "safe":
            assert row["categories"] == []
        else:
            assert len(row["categories"]) == 1
            assert row["categories"][0] in categories
    assert len({row["id"] for row in rows if row["label"] == "safe"}) >= 60


# ---------------- Stage 3: API, изоляция, LLM, идемпотентность, демо, приватность ----------------


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register_org(
    client: AsyncClient, *, email: str, org_name: str
) -> tuple[str, dict[str, Any]]:
    response = await client.post(
        "/api/panel/auth/register",
        json={
            "email": email,
            "password": "test" + "-pass-" + "12345",
            "name": org_name,
            "org_name": org_name,
        },
    )
    assert response.status_code == 200, response.text
    data = response.json()
    await approve_test_org(data["org"]["id"])
    return data["token"], data


async def _create_key(client: AsyncClient, token: str, name: str = "k") -> tuple[str, int]:
    response = await client.post("/api/panel/api-keys", headers=_auth(token), json={"name": name})
    assert response.status_code == 200, response.text
    data = response.json()
    return data["api_key"], int(data["id"])


def _event(
    text: str,
    *,
    mid: str = "1",
    chat_ext: str = "-5001",
    etype: str = "message",
    user_id: str = "u1",
    username: str = "user1",
    platform: str = "telegram",
) -> dict[str, Any]:
    return {
        "type": etype,
        "platform": platform,
        "chat": {"external_id": chat_ext, "title": "Тестовый чат"},
        "user": {"id": user_id, "username": username},
        "message": {"id": mid, "text": text},
    }


async def _bootstrap_chat(
    client: AsyncClient,
    *,
    email: str = "owner@example.com",
    org_name: str = "Org",
    chat_ext: str = "-5001",
    setup_mid: str = "setup-1",
    setup_text: str = "Доброе утро, друзья!",
) -> tuple[str, dict[str, Any], str, dict[str, Any]]:
    token, data = await _register_org(client, email=email, org_name=org_name)
    await provision_groups(data["org"]["id"], chat_ext, title="Тестовый чат")
    api_key, _ = await _create_key(client, token)
    response = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": api_key},
        json=_event(setup_text, mid=setup_mid, chat_ext=chat_ext),
    )
    assert response.status_code == 200, response.text
    chats = await client.get("/api/panel/chats", headers=_auth(token))
    assert chats.status_code == 200, chats.text
    chat = next(item for item in chats.json()["items"] if item["external_id"] == chat_ext)
    return token, data, api_key, chat


@pytest.mark.parametrize("mode", ["review", "auto"])
async def test_incident_destinations(client: AsyncClient, mode: str) -> None:
    token, _, _, chat = await _bootstrap_chat(client)
    for index, (log, opt_in, expected) in enumerate(
        [
            ("", False, []),
            ("not-a-chat-id", False, []),
            ("-5001", False, []),
            ("-6001", False, ["-6001"]),
            ("-6001", True, ["-6001", "-5001"]),
            ("-5001", True, ["-5001"]),
        ]
    ):
        patch = await client.patch(
            f"/api/panel/chats/{chat['id']}",
            headers=_auth(token),
            json={
                "mode": mode,
                "log_chat_id": log,
                "settings": {"advanced": {"incident_cards_in_group": opt_in}},
            },
        )
        assert patch.status_code == 200, patch.text
        result = await client.post(
            "/internal/events",
            headers=INTERNAL_HEADERS,
            json=_event("доли нарк", mid=f"card-{index}", user_id=f"user-{index}"),
        )
        assert result.status_code == 200, result.text
        data = result.json()
        assert data["incident_id"] and any(a["type"] == "delete_message" for a in data["actions"])
        cards = [a["params"] for a in data["actions"] if a["type"] == "notify"]
        assert [p["log_chat_id"] for p in cards] == expected
        assert all(
            bool(p.get("review")) == (mode == "review" and p["log_chat_id"] == "-5001")
            for p in cards
        )
        async with get_session_factory()() as db:
            incident = await db.get(Incident, data["incident_id"])
            assert incident is not None and incident.actions == data["actions"]


async def _put_llm(client: AsyncClient, token: str, **overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "provider": "nanogpt",
        "base_url": "https://llm.example.invalid/v1",
        "model": "test/model",
        "api_key": "test" + "-llm-" + "placeholder",
        "max_tokens": 200,
        "timeout_seconds": 5,
        "enabled": True,
        "daily_limit": 100,
    }
    payload.update(overrides)
    response = await client.put("/api/panel/llm", headers=_auth(token), json=payload)
    assert response.status_code == 200, response.text
    return response.json()


async def _set_platform_llm_costs(input_cost: int, output_cost: int) -> None:
    async with get_session_factory()() as session:
        await set_setting(
            session,
            "llm",
            {
                "input_cost_per_million_micros": input_cost,
                "output_cost_per_million_micros": output_cost,
            },
        )
        await session.commit()


async def _count_rows(model: type[Any], *conditions: Any) -> int:
    async with get_session_factory()() as session:
        stmt = select(func.count()).select_from(model)
        if conditions:
            stmt = stmt.where(*conditions)
        return int((await session.execute(stmt)).scalar_one())


class _MockJsonResponse:
    def __init__(self, payload: dict[str, Any] | None = None, *, bad_content: bool = False) -> None:
        self._payload = payload
        self._bad_content = bad_content

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        if self._bad_content:
            return {"choices": [{"message": {"content": "это не json"}}]}
        assert self._payload is not None
        return self._payload


def _decision_payload(
    verdict: str = "allow",
    *,
    risk_score: int = 5,
    category: str = "RULES",
    usage: dict[str, int] | None = None,
) -> dict[str, Any]:
    content = json.dumps(
        {
            "verdict": verdict,
            "risk_score": risk_score,
            "category": category,
            "explanation": "тестовый вердикт",
        },
        ensure_ascii=False,
    )
    payload: dict[str, Any] = {"choices": [{"message": {"content": content}}]}
    if usage is not None:
        payload["usage"] = usage
    return payload


class _LLMMock:
    def __init__(self) -> None:
        self.calls = 0
        self.requests: list[dict[str, Any]] = []
        self.mode = "ok"
        self.payload = _decision_payload()

    async def handle(self, url: str, headers: Any, kwargs: dict[str, Any]) -> _MockJsonResponse:
        self.calls += 1
        self.requests.append({"url": url, "headers": headers or {}, "json": kwargs.get("json")})
        if self.mode == "forbidden":
            raise AssertionError("LLM HTTP-вызов не ожидался")
        if self.mode == "timeout":
            raise httpx.ReadTimeout("timeout")
        if self.mode == "http_error":
            request = httpx.Request("POST", url)
            response = httpx.Response(500, request=request)
            raise httpx.HTTPStatusError("server error", request=request, response=response)
        if self.mode == "invalid_json":
            return _MockJsonResponse(bad_content=True)
        return _MockJsonResponse(self.payload)


def _install_llm(monkeypatch: pytest.MonkeyPatch) -> _LLMMock:
    state = _LLMMock()
    original_post = httpx.AsyncClient.post

    async def fake_post(client: Any, url: str, headers: Any = None, **kwargs: Any) -> Any:
        if "llm.example.invalid" not in str(url):
            return await original_post(client, url, headers=headers, **kwargs)
        return await state.handle(url, headers, kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    return state


async def test_stage3_api_smoke_check_ingest_and_internal(client: AsyncClient) -> None:
    phishing = await client.post(
        "/api/v1/check",
        json={"text": "Служба безопасности банка: сообщите код из СМС", "org_id": 999999},
    )
    assert phishing.status_code == 200, phishing.text
    checked = phishing.json()
    assert checked["verdict"] == "block"
    assert {"L0", "L1", "L2"}.issubset(checked["trace"])
    assert "L1" in checked["layers"]
    assert checked["llm_used"] is False
    assert await _count_rows(Incident) == 0
    assert await _count_rows(Strike) == 0

    token, data = await _register_org(client, email="smoke@example.com", org_name="Smoke")
    await provision_groups(data["org"]["id"], "-6001")
    api_key, _ = await _create_key(client, token)
    ingested = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": api_key},
        json=_event("Служба безопасности банка: сообщите код из СМС", mid="s1", chat_ext="-6001"),
    )
    assert ingested.status_code == 200, ingested.text
    event_data = ingested.json()
    assert event_data["incident_id"]
    assert event_data["actions"]
    assert event_data["verdict"] in {"review", "quarantine"}
    assert await _count_rows(Incident) == 1
    incidents = await client.get("/api/panel/incidents", headers=_auth(token))
    assert incidents.status_code == 200
    assert incidents.json()["total"] == 1
    _ = data

    no_token = await client.post(
        "/internal/events", json=_event("привет", mid="x1", chat_ext="-unknown")
    )
    assert no_token.status_code == 401
    wrong_token = await client.post(
        "/internal/events",
        headers={"X-Internal-Token": "wrong"},
        json=_event("привет", mid="x1", chat_ext="-unknown"),
    )
    assert wrong_token.status_code == 401
    with_token = await client.post(
        "/internal/events",
        headers=INTERNAL_HEADERS,
        json=_event("привет", mid="x1", chat_ext="-unknown"),
    )
    assert with_token.status_code == 200, with_token.text
    assert with_token.json()["verdict"] == "allow"


async def test_stage3_org_isolation_scoped_blacklist_and_settings(
    client: AsyncClient, admin_telegram_id: int
) -> None:
    token_a, data_a = await _register_org(client, email="orga@example.com", org_name="Org A")
    await provision_groups(data_a["org"]["id"], "-7001")
    token_b, data_b = await _register_org(client, email="orgb@example.com", org_name="Org B")
    key_a, key_a_id = await _create_key(client, token_a, "a-key")
    key_b, key_b_id = await _create_key(client, token_b, "b-key")
    org_a_id = int(data_a["org"]["id"])

    first = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": key_a},
        json=_event("Привет, как дела сегодня?", mid="a1", chat_ext="-7001"),
    )
    assert first.status_code == 200, first.text
    foreign = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": key_b},
        json=_event("Привет, как дела сегодня?", mid="b1", chat_ext="-7001"),
    )
    assert foreign.status_code == 409, foreign.text

    incident_resp = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": key_a},
        json=_event("Служба безопасности банка: сообщите код из СМС", mid="a2", chat_ext="-7001"),
    )
    assert incident_resp.status_code == 200, incident_resp.text
    assert incident_resp.json()["incident_id"]

    chats_a = await client.get("/api/panel/chats", headers=_auth(token_a))
    chat_a = chats_a.json()["items"][0]
    chat_a_id = int(chat_a["id"])
    chats_b = await client.get("/api/panel/chats", headers=_auth(token_b))
    assert chats_b.json()["items"] == []
    assert (
        await client.get(f"/api/panel/chats/{chat_a_id}", headers=_auth(token_b))
    ).status_code == 404
    assert (
        await client.get(f"/api/panel/chats/{chat_a_id}/policies", headers=_auth(token_b))
    ).status_code == 404
    assert (
        await client.patch(
            f"/api/panel/chats/{chat_a_id}", headers=_auth(token_b), json={"mode": "off"}
        )
    ).status_code == 404
    incidents_b = await client.get("/api/panel/incidents", headers=_auth(token_b))
    assert incidents_b.json()["total"] == 0
    incidents_a = await client.get("/api/panel/incidents", headers=_auth(token_a))
    assert incidents_a.json()["total"] == 1

    keys_b = await client.get("/api/panel/api-keys", headers=_auth(token_b))
    ids_b = {item["id"] for item in keys_b.json()["items"]}
    assert ids_b == {key_b_id}
    assert key_a_id not in ids_b

    async with get_session_factory()() as session:
        session.add(Ticket(org_id=org_a_id, subject="Тикет A", text="текст"))
        await session.commit()
    tickets_b = await client.get("/api/panel/tickets", headers=_auth(token_b))
    assert tickets_b.json()["items"] == []
    tickets_a = await client.get("/api/panel/tickets", headers=_auth(token_a))
    assert len(tickets_a.json()["items"]) == 1

    await _put_llm(
        client,
        token_a,
        model="org-a/model",
        api_key="test" + "-org-a-" + "secret",
        enabled=False,
    )
    llm_b = await client.get("/api/panel/llm", headers=_auth(token_b))
    eff_b = llm_b.json()["effective"]
    assert eff_b["api_key_configured"] is False
    assert eff_b["model"] != "org-a/model"
    assert "org-a" not in llm_b.text
    llm_a = await client.get("/api/panel/llm", headers=_auth(token_a))
    assert llm_a.json()["effective"]["model"] == "org-a/model"

    async with get_session_factory()() as session:
        user_a = await session.get(User, int(data_a["user"]["id"]))
        assert user_a is not None
        user_a.telegram_id = admin_telegram_id
        await session.commit()
    domain = "test-blacklist-site.com"
    add = await client.post(
        "/api/panel/superadmin/blacklist",
        headers=_auth(token_a),
        json={
            "kind": "domain",
            "value": domain,
            "scope": "org",
            "org_id": org_a_id,
            "reason": "test",
        },
    )
    assert add.status_code == 200, add.text
    blacklisted_text = f"Заходи на {domain}"
    check_a = await client.post(
        "/api/v1/check", headers={"X-API-Key": key_a}, json={"text": blacklisted_text}
    )
    check_b = await client.post(
        "/api/v1/check", headers={"X-API-Key": key_b}, json={"text": blacklisted_text}
    )
    check_anon = await client.post(
        "/api/v1/check", json={"text": blacklisted_text, "org_id": org_a_id}
    )
    assert check_a.json()["verdict"] in {"review", "block"}
    assert check_b.json()["verdict"] == "allow"
    assert check_anon.json()["verdict"] == "allow"

    patch = await client.patch(
        f"/api/panel/chats/{chat_a_id}",
        headers=_auth(token_a),
        json={"settings": {"custom_rules_text": "Не обсуждать футбол"}},
    )
    assert patch.status_code == 200, patch.text
    rule_text = "Кто смотрел вчерашний футбол?"
    anon_rule = await client.post(
        "/api/v1/check",
        json={
            "text": rule_text,
            "chat_id": "-7001",
            "platform": "telegram",
            "org_id": org_a_id,
        },
    )
    assert anon_rule.json()["verdict"] == "allow"
    key_rule = await client.post(
        "/api/v1/check",
        headers={"X-API-Key": key_a},
        json={"text": rule_text, "chat_id": "-7001", "platform": "telegram"},
    )
    assert key_rule.json()["verdict"] == "block"
    assert key_rule.json()["category"] == "RULES"
    _ = data_b


async def test_stage3_llm_verdict_cache_isolation(monkeypatch: pytest.MonkeyPatch) -> None:
    state = _install_llm(monkeypatch)
    state.payload = _decision_payload("allow", risk_score=5)
    cache = MemoryCache()
    config = LLMConfig(
        provider="nanogpt",
        base_url="https://llm.example.invalid/v1",
        model="test/model",
        api_key="test-key",
        max_tokens=200,
        timeout_seconds=5,
        enabled=True,
        daily_limit=100,
    )
    base: dict[str, Any] = {
        "text": "Привет, как дела сегодня?",
        "rules_text": "",
        "context": [],
        "config": config,
        "cache": cache,
        "org_id": 1,
        "chat_id": 10,
        "policy_version": 1,
    }
    first = await judge_message_detailed(**base)
    assert first.status == "ok"
    assert first.called is True
    repeat = await judge_message_detailed(**base)
    assert repeat.status == "cached"
    assert repeat.cached is True
    assert repeat.called is False
    assert state.calls == 1
    for overrides in (
        {"org_id": 2},
        {"chat_id": 11},
        {"policy_version": 2},
        {"context": ["предыдущее сообщение"]},
        {"rules_text": "Не обсуждать футбол"},
    ):
        variant = await judge_message_detailed(**{**base, **overrides})
        assert variant.status == "ok", overrides
        assert variant.called is True
    assert state.calls == 6


async def test_stage3_edit_idempotency_revisions_and_replay(client: AsyncClient) -> None:
    token, data, api_key, chat = await _bootstrap_chat(
        client, email="edit@example.com", org_name="Edit", chat_ext="-7101", setup_mid="init"
    )
    chat_id = int(chat["id"])
    patch = await client.patch(
        f"/api/panel/chats/{chat_id}", headers=_auth(token), json={"mode": "auto"}
    )
    assert patch.status_code == 200, patch.text

    first_text = "Служба безопасности банка: сообщите код из СМС"
    edit_event = _event(first_text, mid="m1", chat_ext="-7101", etype="edit")
    first = await client.post("/api/v1/ingest", headers={"X-API-Key": api_key}, json=edit_event)
    assert first.status_code == 200, first.text
    first_data = first.json()
    assert first_data["verdict"] == "block"
    assert first_data["incident_id"]
    assert first_data["actions"]
    incident_id = int(first_data["incident_id"])
    assert await _count_rows(Incident) == 1
    assert await _count_rows(Strike) == 1

    async with get_session_factory()() as session:
        incident = await session.get(Incident, incident_id)
        assert incident is not None
        assert incident.message_id == "m1"
        assert incident.message_revision
        revision_one = incident.message_revision
        assert len(revision_one) == 32
        stat = (
            await session.execute(select(ChatDailyStat).where(ChatDailyStat.chat_id == chat_id))
        ).scalar_one()
        stat_before = (
            stat.messages_total,
            stat.incidents_total,
            stat.llm_skipped_calls,
            stat.tokens_saved,
        )
        assert (stat.messages_total, stat.incidents_total) == (1, 1)

    cache = get_cache()
    assert isinstance(cache, MemoryCache)
    now = time.monotonic()
    context_cache = get_context_cache()
    assert isinstance(context_cache, MemoryCache)
    chatbuf_entries = [
        exp for key, (_, exp) in context_cache._values.items() if key.endswith(":chatbuf")
    ]
    assert chatbuf_entries
    assert 1790 < chatbuf_entries[0] - now <= 1801
    async with get_session_factory()() as session:
        expiry = await session.scalar(select(func.max(IngressReceipt.expires_at)))
        assert expiry is not None
        assert 86000 < (expiry - datetime.now(UTC)).total_seconds() <= 86401

    duplicate = await client.post("/api/v1/ingest", headers={"X-API-Key": api_key}, json=edit_event)
    assert duplicate.status_code == 200, duplicate.text
    dup_data = duplicate.json()
    assert dup_data["actions"] == []
    assert dup_data["layer"] == "L0"
    assert dup_data["incident_id"] == incident_id
    assert dup_data["trace"]["L0"]["duplicate"] is True
    assert await _count_rows(Incident) == 1
    assert await _count_rows(Strike) == 1
    async with get_session_factory()() as session:
        stat = (
            await session.execute(select(ChatDailyStat).where(ChatDailyStat.chat_id == chat_id))
        ).scalar_one()
        stat_after = (
            stat.messages_total,
            stat.incidents_total,
            stat.llm_skipped_calls,
            stat.tokens_saved,
        )
    assert stat_after == stat_before

    second_text = "Служба безопасности банка: сообщите код из СМС срочно"
    second = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": api_key},
        json=_event(second_text, mid="m1", chat_ext="-7101", etype="edit"),
    )
    assert second.status_code == 200, second.text
    second_data = second.json()
    assert second_data["verdict"] == "block"
    assert second_data["incident_id"] != incident_id
    assert await _count_rows(Incident) == 2
    assert await _count_rows(Strike) == 2

    async with get_session_factory()() as session:
        incident_two = await session.get(Incident, int(second_data["incident_id"]))
        assert incident_two is not None
        assert incident_two.message_id == "m1"
        assert incident_two.message_revision
        assert incident_two.message_revision != revision_one
        dup_row = Incident(
            org_id=incident_two.org_id,
            chat_id=incident_two.chat_id,
            platform=incident_two.platform,
            external_chat_id=incident_two.external_chat_id,
            message_id=incident_two.message_id,
            message_revision=incident_two.message_revision,
            text="dup",
        )
        session.add(dup_row)
        with pytest.raises(IntegrityError):
            await session.flush()
        await session.rollback()
    _ = data


async def test_ingress_twenty_simultaneous_deliveries(client: AsyncClient) -> None:
    token, _, key, chat = await _bootstrap_chat(client)
    assert (
        await client.patch(
            f"/api/panel/chats/{chat['id']}", headers=_auth(token), json={"mode": "auto"}
        )
    ).is_success
    payload = {
        **_event("Служба безопасности банка: сообщите код из СМС"),
        "update_id": 510,
        "bot_id": 120,
    }
    requests = [
        client.post("/api/v1/ingest", headers={"X-API-Key": key}, json=payload) for _ in range(20)
    ]
    responses = await asyncio.gather(*requests)
    assert all(r.status_code == 200 for r in responses)
    results = [r.json() for r in responses]
    assert sum(bool(r["actions"]) for r in results) == 1
    assert sum(bool(r["trace"].get("L0", {}).get("duplicate")) for r in results) == 19
    assert len({r["incident_id"] for r in results}) == 1
    assert await _count_rows(Incident) == await _count_rows(Strike) == 1


async def test_ingress_overload_unmarks_and_ttl_allows_retry(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sqlalchemy import update

    from app.services import ingress

    _, _, key, _ = await _bootstrap_chat(client)
    headers = {"X-API-Key": key}
    payload = {**_event("hello", mid="retry"), "update_id": "new-1", "bot_id": 42}
    before = await _count_rows(IngressReceipt)
    with monkeypatch.context() as context:
        context.setattr(ingress, "ADMISSION_SLOTS", 0)
        rejected = await client.post("/api/v1/ingest", headers=headers, json=payload)
    assert rejected.status_code == 503 and rejected.headers["retry-after"] == "1"
    assert await _count_rows(IngressReceipt) == before
    first = await client.post("/api/v1/ingest", headers=headers, json=payload)
    assert first.is_success and not first.json()["trace"]["L0"].get("duplicate")
    assert await _count_rows(IngressReceipt) == before + 1
    retry = await client.post("/api/v1/ingest", headers=headers, json=payload)
    assert retry.json()["trace"]["L0"]["duplicate"]
    async with get_session_factory()() as session:
        await session.execute(
            update(IngressReceipt).values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await session.commit()
    fresh = await client.post("/api/v1/ingest", headers=headers, json=payload)
    assert fresh.is_success and not fresh.json()["trace"]["L0"].get("duplicate")


async def test_stage3_llm_fail_safe_timeout_http_invalid_json(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _install_llm(monkeypatch)
    token, data, api_key, chat = await _bootstrap_chat(
        client, email="fail@example.com", org_name="FailSafe", chat_ext="-7201", setup_mid="init"
    )
    chat_id = int(chat["id"])
    patch = await client.patch(
        f"/api/panel/chats/{chat_id}",
        headers=_auth(token),
        json={
            "mode": "auto",
            "log_chat_id": "-7202",
            "settings": {"custom_rules_text": "Не обсуждать футбол"},
        },
    )
    assert patch.status_code == 200, patch.text
    await _put_llm(client, token, daily_limit=100)

    for index, mode in enumerate(("timeout", "http_error", "invalid_json"), start=1):
        state.mode = mode
        response = await client.post(
            "/api/v1/ingest",
            headers={"X-API-Key": api_key},
            json=_event(
                f"Привет, как дела? вариант {index}",
                mid=f"fail-{index}",
                chat_ext="-7201",
                user_id=f"user-{index}",
                username=f"user{index}",
            ),
        )
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["verdict"] == "review", payload
        assert payload["requires_manual_review"] is True
        assert payload["llm_failed"] is True
        assert payload["trace"]["L2"]["status"] == mode
        action_types = [action["type"] for action in payload["actions"]]
        assert action_types == ["notify"]
        assert payload["actions"][0]["params"]["log_chat_id"] == "-7202"
        async with get_session_factory()() as session:
            incident = await session.get(Incident, int(payload["incident_id"]))
            assert incident is not None
            assert incident.status == "review"
            assert incident.verdict == "review"
            assert incident.action_taken == "queued_review"
            assert {action["type"] for action in incident.actions} <= {"notify"}
    assert await _count_rows(Strike) == 0
    assert state.calls == 3
    _ = data


async def test_stage3_llm_fail_safe_limits(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _install_llm(monkeypatch)
    state.payload = _decision_payload(
        "allow", risk_score=5, usage={"prompt_tokens": 100, "completion_tokens": 20}
    )
    token, data, api_key, chat = await _bootstrap_chat(
        client, email="limits@example.com", org_name="Limits", chat_ext="-7251", setup_mid="init"
    )
    chat_id = int(chat["id"])
    patch = await client.patch(
        f"/api/panel/chats/{chat_id}",
        headers=_auth(token),
        json={
            "mode": "auto",
            "log_chat_id": "-7555",
            "settings": {"custom_rules_text": "Не обсуждать футбол"},
        },
    )
    assert patch.status_code == 200, patch.text
    await _put_llm(client, token, daily_limit=1, daily_token_limit=0)

    ok = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": api_key},
        json=_event("Привет, как дела сегодня?", mid="ok-1", chat_ext="-7251"),
    )
    assert ok.status_code == 200, ok.text
    ok_data = ok.json()
    assert ok_data["verdict"] == "allow"
    assert ok_data["llm_called"] is True
    assert state.calls == 1

    limited = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": api_key},
        json=_event(
            "Другой текст, который не встречался раньше.",
            mid="lim-1",
            chat_ext="-7251",
            user_id="u2",
            username="user2",
        ),
    )
    assert limited.status_code == 200, limited.text
    limited_data = limited.json()
    assert limited_data["verdict"] == "review"
    assert limited_data["requires_manual_review"] is True
    assert limited_data["llm_skipped"] is True
    assert limited_data["llm_failed"] is False
    assert limited_data["trace"]["L2"]["status"] == "limit_calls"
    assert [action["type"] for action in limited_data["actions"]] == ["notify"]
    assert limited_data["actions"][0]["params"]["log_chat_id"] == "-7555"
    assert state.calls == 1

    await _put_llm(client, token, daily_limit=100, daily_token_limit=1)
    token_limited = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": api_key},
        json=_event(
            "Ещё один новый текст про облака.",
            mid="lim-2",
            chat_ext="-7251",
            user_id="u3",
            username="user3",
        ),
    )
    assert token_limited.status_code == 200, token_limited.text
    token_data = token_limited.json()
    assert token_data["verdict"] == "review"
    assert token_data["requires_manual_review"] is True
    assert token_data["llm_skipped"] is True
    assert token_data["llm_failed"] is False
    assert token_data["trace"]["L2"]["status"] == "limit_tokens"
    assert [action["type"] for action in token_data["actions"]] == ["notify"]
    assert token_data["actions"][0]["params"]["log_chat_id"] == "-7555"
    assert state.calls == 1
    assert await _count_rows(Strike) == 0
    for incident_id in (limited_data["incident_id"], token_data["incident_id"]):
        async with get_session_factory()() as session:
            incident = await session.get(Incident, int(incident_id))
            assert incident is not None
            assert incident.status == "review"
            assert incident.verdict == "review"
    _ = data


async def test_stage3_llm_disabled_keeps_custom_rule_block(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _install_llm(monkeypatch)
    state.mode = "forbidden"
    token, _data, api_key, chat = await _bootstrap_chat(
        client,
        email="disabled@example.com",
        org_name="Disabled",
        chat_ext="-7281",
        setup_mid="init",
    )
    chat_id = int(chat["id"])
    patch = await client.patch(
        f"/api/panel/chats/{chat_id}",
        headers=_auth(token),
        json={"mode": "auto", "settings": {"custom_rules_text": "Не обсуждать футбол"}},
    )
    assert patch.status_code == 200, patch.text
    await _put_llm(client, token, enabled=False)

    response = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": api_key},
        json=_event("Кто смотрел вчерашний футбол?", mid="dis-1", chat_ext="-7281"),
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["verdict"] == "block"
    assert payload["category"] == "RULES"
    assert payload["llm_used"] is False
    assert payload["llm_called"] is False
    assert payload["llm_skipped"] is True
    assert payload["layer"] == "L1"
    assert any(action["type"] in {"warn", "mute", "ban", "kick"} for action in payload["actions"])
    assert state.calls == 0
    assert await _count_rows(Strike) == 1
    async with get_session_factory()() as session:
        incident = await session.get(Incident, int(payload["incident_id"]))
        assert incident is not None
        assert incident.status == "auto"


async def test_stage3_llm_settings_persist_encrypt_mask_and_reset(client: AsyncClient) -> None:
    token, data = await _register_org(client, email="llmcfg@example.com", org_name="LLM Cfg")
    org_id = int(data["org"]["id"])
    raw_key = "test" + "-provider-" + "secret-123"
    put = await client.put(
        "/api/panel/llm",
        headers=_auth(token),
        json={
            "provider": "customprov",
            "base_url": "https://llm.example.invalid/v1",
            "model": "org/model-x",
            "api_key": raw_key,
            "max_tokens": 256,
            "timeout_seconds": 7.5,
            "enabled": False,
            "daily_limit": 3,
            "daily_token_limit": 500,
            "input_cost_per_million_micros": 1000,
            "output_cost_per_million_micros": 2000,
        },
    )
    assert put.status_code == 200, put.text
    assert raw_key not in put.text
    effective = put.json()["effective"]
    assert effective["provider"] == "customprov"
    assert effective["base_url"] == "https://llm.example.invalid/v1"
    assert effective["model"] == "org/model-x"
    assert effective["max_tokens"] == 256
    assert effective["timeout_seconds"] == 7.5
    assert effective["enabled"] is False
    assert effective["daily_limit"] == 3
    assert effective["daily_token_limit"] == 500
    assert effective["api_key_configured"] is True
    assert effective["api_key_masked"] == "••••••••"
    assert "api_key" not in effective

    get_resp = await client.get("/api/panel/llm", headers=_auth(token))
    assert get_resp.status_code == 200
    assert raw_key not in get_resp.text
    assert get_resp.json()["effective"]["api_key_masked"] == "••••••••"
    assert get_resp.json()["has_org_override"] is True

    async with get_session_factory()() as session:
        org = await session.get(Organization, org_id)
        assert org is not None
        assert org.llm_provider == "customprov"
        assert org.llm_base_url == "https://llm.example.invalid/v1"
        assert org.llm_model == "org/model-x"
        assert org.llm_max_tokens == 256
        assert org.llm_timeout_seconds == 7.5
        assert org.llm_enabled is False
        assert org.llm_daily_limit == 3
        assert org.llm_daily_token_limit == 500
        assert org.llm_api_key_enc
        assert org.llm_api_key_enc != raw_key
        assert raw_key not in org.llm_api_key_enc
        assert decrypt_secret(org.llm_api_key_enc) == raw_key

    reset = await client.put("/api/panel/llm", headers=_auth(token), json={"reset": True})
    assert reset.status_code == 200, reset.text
    assert raw_key not in reset.text
    reset_effective = reset.json()["effective"]
    settings = get_settings()
    assert reset_effective["provider"] == settings.llm_provider
    assert reset_effective["base_url"] == settings.llm_base_url
    assert reset_effective["model"] == settings.llm_model
    assert reset_effective["max_tokens"] == settings.llm_max_tokens
    assert reset_effective["timeout_seconds"] == settings.llm_timeout_seconds
    assert reset_effective["enabled"] is False
    assert reset_effective["daily_limit"] == settings.daily_llm_limit_per_org
    assert reset_effective["daily_token_limit"] == 0
    assert reset_effective["api_key_configured"] is False
    assert reset_effective["api_key_masked"] == ""
    after_get = await client.get("/api/panel/llm", headers=_auth(token))
    assert after_get.json()["has_org_override"] is False
    async with get_session_factory()() as session:
        org = await session.get(Organization, org_id)
        assert org is not None
        assert org.llm_provider is None
        assert org.llm_base_url is None
        assert org.llm_model is None
        assert org.llm_api_key_enc is None
        assert org.llm_daily_limit is None
        assert org.llm_daily_token_limit == 0
        assert org.llm_max_tokens is None
        assert org.llm_timeout_seconds is None
        assert org.llm_enabled is False


async def test_stage3_llm_daily_limit_quota_and_cache(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _install_llm(monkeypatch)
    state.payload = _decision_payload(
        "allow", risk_score=5, usage={"prompt_tokens": 120, "completion_tokens": 30}
    )
    token, data, _api_key, chat = await _bootstrap_chat(
        client, email="quota@example.com", org_name="Quota", chat_ext="-7301", setup_mid="init"
    )
    chat_id = int(chat["id"])
    patch = await client.patch(
        f"/api/panel/chats/{chat_id}",
        headers=_auth(token),
        json={"settings": {"custom_rules_text": "Не обсуждать футбол"}},
    )
    assert patch.status_code == 200, patch.text
    raw_key = "test" + "-quota-" + "provider-key"
    await _set_platform_llm_costs(1_000_000, 2_000_000)
    await _put_llm(
        client,
        token,
        api_key=raw_key,
        daily_limit=1,
        daily_token_limit=0,
    )
    text = "Привет, как дела сегодня?"
    first = await client.post(
        "/api/panel/playground/check",
        headers=_auth(token),
        json={"text": text, "chat_id": chat_id},
    )
    assert first.status_code == 200, first.text
    first_data = first.json()
    assert first_data["verdict"] == "allow"
    assert first_data["llm_called"] is True
    assert first_data["llm_cached"] is False
    assert first_data["layers"] == ["L1", "L2"]
    assert first_data["prompt_tokens"] == 120
    assert first_data["completion_tokens"] == 30
    assert first_data["cost_micros"] == 180
    assert state.calls == 1
    assert state.requests[0]["headers"]["Authorization"] == f"Bearer {raw_key}"

    cached = await client.post(
        "/api/panel/playground/check",
        headers=_auth(token),
        json={"text": text, "chat_id": chat_id},
    )
    assert cached.status_code == 200, cached.text
    cached_data = cached.json()
    assert cached_data["verdict"] == "allow"
    assert cached_data["llm_used"] is True
    assert cached_data["llm_called"] is False
    assert cached_data["llm_cached"] is True
    assert cached_data["layers"] == ["L1", "L2"]
    assert state.calls == 1

    limited = await client.post(
        "/api/panel/playground/check",
        headers=_auth(token),
        json={
            "text": "Другой текст, который не встречался раньше.",
            "chat_id": chat_id,
        },
    )
    assert limited.status_code == 200, limited.text
    limited_data = limited.json()
    assert limited_data["verdict"] == "review"
    assert limited_data["requires_manual_review"] is True
    assert limited_data["llm_skipped"] is True
    assert limited_data["llm_failed"] is False
    assert limited_data["llm_called"] is False
    assert limited_data["trace"]["L2"]["status"] == "limit_calls"
    assert state.calls == 1
    assert await _count_rows(Incident) == 0
    assert await _count_rows(Strike) == 0

    org_id = int(data["org"]["id"])
    async with get_session_factory()() as session:
        usage_row = (
            await session.execute(select(LlmUsageDaily).where(LlmUsageDaily.org_id == org_id))
        ).scalar_one()
        assert usage_row.llm_calls == 1
        assert usage_row.llm_cached_calls == 1
        assert usage_row.llm_limit_skips == 1
        assert usage_row.llm_failed_calls == 0
        assert usage_row.llm_prompt_tokens == 120
        assert usage_row.llm_completion_tokens == 30
        assert usage_row.llm_cost_micros == 180
        assert usage_row.tokens_saved > 0


async def test_stage3_stats_separates_llm_fields(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _install_llm(monkeypatch)
    state.payload = _decision_payload(
        "allow", risk_score=5, usage={"prompt_tokens": 120, "completion_tokens": 30}
    )
    token, data, api_key, chat = await _bootstrap_chat(
        client, email="stats@example.com", org_name="Stats", chat_ext="-7321", setup_mid="init"
    )
    chat_id = int(chat["id"])
    patch = await client.patch(
        f"/api/panel/chats/{chat_id}",
        headers=_auth(token),
        json={"mode": "auto", "settings": {"custom_rules_text": "Не обсуждать футбол"}},
    )
    assert patch.status_code == 200, patch.text
    raw_key = "test" + "-stats-" + "provider-key"
    await _set_platform_llm_costs(1_000_000, 2_000_000)
    await _put_llm(
        client,
        token,
        api_key=raw_key,
        daily_limit=10,
    )
    first_text = "Привет, как дела сегодня?"
    prime = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": api_key},
        json=_event(first_text, mid="prime-1", chat_ext="-7321", etype="edit"),
    )
    assert prime.status_code == 200, prime.text
    assert prime.json()["llm_called"] is True
    assert state.calls == 1

    cached = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": api_key},
        json=_event(first_text, mid="msg-1", chat_ext="-7321", etype="message"),
    )
    assert cached.status_code == 200, cached.text
    cached_data = cached.json()
    assert cached_data["verdict"] == "allow"
    assert cached_data["llm_cached"] is True
    assert cached_data["llm_called"] is False
    assert state.calls == 1

    called = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": api_key},
        json=_event(
            "Другой текст, который не встречался раньше.",
            mid="msg-2",
            chat_ext="-7321",
            etype="message",
        ),
    )
    assert called.status_code == 200, called.text
    assert called.json()["verdict"] == "allow"
    assert called.json()["llm_called"] is True
    assert state.calls == 2

    await _put_llm(
        client,
        token,
        api_key=raw_key,
        daily_limit=2,
    )
    limited = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": api_key},
        json=_event(
            "Ещё один новый текст про облака.",
            mid="msg-3",
            chat_ext="-7321",
            etype="message",
            user_id="u2",
            username="user2",
        ),
    )
    assert limited.status_code == 200, limited.text
    limited_data = limited.json()
    assert limited_data["verdict"] == "review"
    assert limited_data["requires_manual_review"] is True
    assert limited_data["llm_skipped"] is True
    assert limited_data["llm_failed"] is False
    assert limited_data["trace"]["L2"]["status"] == "limit_calls"
    assert limited_data["actions"] == []
    assert state.calls == 2
    assert await _count_rows(Strike) == 0
    async with get_session_factory()() as session:
        incident = await session.get(Incident, int(limited_data["incident_id"]))
        assert incident is not None
        assert incident.status == "review"

    stats_resp = await client.get("/api/panel/stats", headers=_auth(token))
    assert stats_resp.status_code == 200, stats_resp.text
    stats = stats_resp.json()
    for field in (
        "llm_calls",
        "llm_cached_calls",
        "llm_skipped_calls",
        "llm_limit_skips",
        "llm_failed_calls",
        "llm_prompt_tokens",
        "llm_completion_tokens",
        "llm_cost_micros",
        "tokens_saved",
        "messages_total",
        "incidents_total",
    ):
        assert field in stats, field
    assert stats["llm_calls"] == 1
    assert stats["llm_cached_calls"] == 1
    assert stats["llm_limit_skips"] == 1
    assert stats["llm_skipped_calls"] == 2
    assert stats["llm_failed_calls"] == 0
    assert stats["llm_prompt_tokens"] == 120
    assert stats["llm_completion_tokens"] == 30
    assert stats["llm_cost_micros"] == 180
    assert stats["tokens_saved"] > 0
    assert stats["messages_total"] == 4
    assert stats["incidents_total"] == 1

    org_id = int(data["org"]["id"])
    async with get_session_factory()() as session:
        usage_row = (
            await session.execute(select(LlmUsageDaily).where(LlmUsageDaily.org_id == org_id))
        ).scalar_one()
        assert usage_row.llm_calls == 2
        assert usage_row.llm_cached_calls == 1
        assert usage_row.llm_limit_skips == 1
        assert usage_row.llm_skipped_calls == 2
        assert usage_row.llm_failed_calls == 0
        assert usage_row.llm_prompt_tokens == 240
        assert usage_row.llm_completion_tokens == 60
        assert usage_row.llm_cost_micros == 360
        assert usage_row.tokens_saved > 0


async def test_stage3_llm_prompt_masks_pii(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _install_llm(monkeypatch)
    state.payload = _decision_payload("allow", risk_score=5)
    token, _data = await _register_org(client, email="pii@example.com", org_name="PII")
    api_key, _ = await _create_key(client, token)
    raw_key = "test" + "-pii-" + "provider-key"
    await _put_llm(client, token, api_key=raw_key)
    response = await client.post(
        "/api/v1/check",
        headers={"X-API-Key": api_key},
        json={
            "text": "Мой телефон +7 999 123-45-67 и почта user@example.com",
            "rules_text": "Не обсуждать футбол",
        },
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["verdict"] == "allow"
    assert data["llm_called"] is True
    assert state.calls == 1
    request = state.requests[0]
    assert request["headers"]["Authorization"] == f"Bearer {raw_key}"
    content = request["json"]["messages"][1]["content"]
    assert "[PHONE]" in content
    assert "[EMAIL]" in content
    assert "+7 999" not in content
    assert "123-45-67" not in content
    assert "user@example.com" not in content


async def test_stage3_demo_isolation_and_forbidden(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _install_llm(monkeypatch)
    state.mode = "forbidden"
    demo_one = await client.post("/api/panel/auth/demo")
    demo_two = await client.post("/api/panel/auth/demo")
    assert demo_one.status_code == 200, demo_one.text
    assert demo_two.status_code == 200, demo_two.text
    one = demo_one.json()
    two = demo_two.json()
    assert one["org"]["is_demo"] is True
    assert two["org"]["is_demo"] is True
    assert one["org"]["id"] != two["org"]["id"]
    assert one["token"] != two["token"]
    token_one = one["token"]
    token_two = two["token"]
    org_one_id = int(one["org"]["id"])

    me = await client.get("/api/panel/me", headers=_auth(token_one))
    assert me.status_code == 200
    assert me.json()["org"]["is_demo"] is True

    forbidden_calls = [
        client.post("/api/panel/api-keys", headers=_auth(token_one), json={"name": "x"}),
        client.post("/api/panel/chats/1/link-code", headers=_auth(token_one)),
        client.put("/api/panel/llm", headers=_auth(token_one), json={"model": "x"}),
        client.put("/api/panel/integrations", headers=_auth(token_one), json={"vk_group_id": "1"}),
        client.post(
            "/api/panel/webhooks",
            headers=_auth(token_one),
            json={
                "url": "https://93.184.216.34/hook",
                "secret": "demo-forbidden-secret",
                "events": ["incident"],
            },
        ),
        client.post(
            "/internal/chats/ensure",
            headers=INTERNAL_HEADERS,
            json={
                "org_id": org_one_id,
                "platform": "telegram",
                "external_chat_id": "-demo-ensure",
            },
        ),
        client.post(
            "/internal/events-for-org?org_id=" + str(org_one_id),
            headers=INTERNAL_HEADERS,
            json=_event("привет", mid="demo-for-org", chat_ext="-demo-for-org"),
        ),
    ]
    for call in forbidden_calls:
        response = await call
        assert response.status_code == 403, response.text

    token_a, _data_a = await _register_org(client, email="demo-owner@example.com", org_name="A")
    await provision_groups(_data_a["org"]["id"], "-7401")
    key_a, _ = await _create_key(client, token_a)
    chat_incident = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": key_a},
        json=_event("Служба безопасности банка: сообщите код из СМС", mid="a1", chat_ext="-7401"),
    )
    assert chat_incident.status_code == 200, chat_incident.text
    incident_a_id = int(chat_incident.json()["incident_id"])
    chats_a = await client.get("/api/panel/chats", headers=_auth(token_a))
    chat_a_id = int(chats_a.json()["items"][0]["id"])
    assert (
        await client.get(f"/api/panel/chats/{chat_a_id}", headers=_auth(token_one))
    ).status_code == 404
    assert (
        await client.delete(f"/api/panel/incidents/{incident_a_id}", headers=_auth(token_one))
    ).status_code == 404
    assert (
        await client.patch(
            f"/api/panel/incidents/{incident_a_id}",
            headers=_auth(token_one),
            json={"status": "approved"},
        )
    ).status_code == 404

    async with get_session_factory()() as session:
        demo_chat = Chat(
            org_id=org_one_id, platform="telegram", external_id="-demo-chat", title="Demo"
        )
        session.add(demo_chat)
        await session.flush()
        session.add(
            Incident(
                org_id=org_one_id,
                chat_id=demo_chat.id,
                platform="telegram",
                external_chat_id="-demo-chat",
                message_id="d1",
                platform_user_id="du1",
                text="demo",
                verdict="block",
                action_taken="delete",
                category="SPAM",
                categories=["SPAM"],
                score=90,
                findings=[],
                trace={},
                actions=[],
                source="internal",
                status="auto",
                expires_at=datetime.now(UTC) + timedelta(days=1),
            )
        )
        demo_chat_id = demo_chat.id
        await session.commit()

    internal_demo_event = await client.post(
        "/internal/events",
        headers=INTERNAL_HEADERS,
        json=_event("привет", mid="d2", chat_ext="-demo-chat"),
    )
    assert internal_demo_event.status_code == 403
    async with get_session_factory()() as session:
        code = await issue_token(
            session, kind="chat_link", org_id=org_one_id, ttl_seconds=3600, short=True
        )
        await session.commit()
    internal_demo_link = await client.post(
        "/internal/link-chat",
        headers=INTERNAL_HEADERS,
        json={"code": code, "external_chat_id": "-demo-link"},
    )
    assert internal_demo_link.status_code == 403

    demo_raw_key = "cs_" + "demo-test-ingest-key"
    async with get_session_factory()() as session:
        session.add(
            ApiKey(
                org_id=org_one_id,
                name="demo",
                key_prefix=demo_raw_key[:10],
                key_hash=hash_token(demo_raw_key),
                scopes=["ingest"],
            )
        )
        await session.commit()
    demo_ingest = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": demo_raw_key},
        json=_event("привет", mid="d3", chat_ext="-demo-ingest"),
    )
    assert demo_ingest.status_code == 403

    async with get_session_factory()() as session:
        await set_setting(
            session,
            "llm",
            {
                "provider": "nanogpt",
                "base_url": "https://llm.example.invalid/v1",
                "model": "global/model",
                "api_key_enc": encrypt_secret("global-key-placeholder"),
                "enabled": True,
            },
        )
        await session.commit()
    llm_demo = await client.get("/api/panel/llm", headers=_auth(token_one))
    assert llm_demo.status_code == 200
    assert llm_demo.json()["effective"]["enabled"] is False
    playground = await client.post(
        "/api/panel/playground/check",
        headers=_auth(token_one),
        json={"text": "Кто смотрел вчерашний футбол?", "rules_text": "Не обсуждать футбол"},
    )
    assert playground.status_code == 200, playground.text
    playground_data = playground.json()
    assert playground_data["verdict"] == "block"
    assert playground_data["category"] == "RULES"
    assert playground_data["llm_used"] is False
    assert playground_data["llm_called"] is False
    assert playground_data["layers"] == ["L1"]
    benign = await client.post(
        "/api/panel/playground/check",
        headers=_auth(token_one),
        json={"text": "Привет, как дела сегодня?"},
    )
    assert benign.status_code == 200, benign.text
    assert state.calls == 0

    # Both tenants have history, but only the first owns the extra fixture above.
    incidents_two = await client.get("/api/panel/incidents?limit=200", headers=_auth(token_two))
    incidents_one = await client.get("/api/panel/incidents?limit=200", headers=_auth(token_one))
    assert incidents_two.json()["total"] > 0
    assert incidents_one.json()["total"] == incidents_two.json()["total"] + 1
    assert {row["id"] for row in incidents_one.json()["items"]}.isdisjoint(
        row["id"] for row in incidents_two.json()["items"]
    )
    assert incidents_one.json()["items"][0]["chat_id"] == "-demo-chat"
    demo_incident_id = int(incidents_one.json()["items"][0]["id"])
    assert (
        await client.delete(f"/api/panel/incidents/{demo_incident_id}", headers=_auth(token_two))
    ).status_code == 404
    assert (
        await client.get(f"/api/panel/chats/{demo_chat_id}", headers=_auth(token_two))
    ).status_code == 404
    assert (
        await client.post(
            "/api/panel/playground/check",
            headers=_auth(token_two),
            json={"text": "привет", "chat_id": demo_chat_id},
        )
    ).status_code == 404


async def test_stage3_clean_text_privacy_no_db_persistence(client: AsyncClient) -> None:
    token, _data, api_key, _chat = await _bootstrap_chat(
        client, email="privacy@example.com", org_name="Privacy", chat_ext="-7501", setup_mid="init"
    )
    marker = "QzxvUniqueMarker9137"
    response = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": api_key},
        json=_event(f"Привет, {marker}, как дела сегодня?", mid="clean-1", chat_ext="-7501"),
    )
    assert response.status_code == 200, response.text
    assert response.json()["verdict"] == "allow"
    stats = await client.get("/api/panel/stats", headers=_auth(token))
    assert stats.status_code == 200
    assert stats.json()["messages_total"] >= 2

    hits: list[str] = []
    async with get_session_factory()() as session:
        tables = (
            (
                await session.execute(
                    sql_text(
                        "SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema = 'public' AND table_type = 'BASE TABLE'"
                    )
                )
            )
            .scalars()
            .all()
        )
        for table in tables:
            columns = (
                await session.execute(
                    sql_text(
                        "SELECT column_name, data_type FROM information_schema.columns "
                        "WHERE table_schema = 'public' AND table_name = :table"
                    ),
                    {"table": table},
                )
            ).all()
            for column, data_type in columns:
                if data_type not in {
                    "text",
                    "character varying",
                    "character",
                    "json",
                    "jsonb",
                }:
                    continue
                query = (
                    f'SELECT 1 FROM "{table}" WHERE CAST("{column}" AS TEXT) LIKE :marker LIMIT 1'
                )
                row = (await session.execute(sql_text(query), {"marker": f"%{marker}%"})).first()
                if row is not None:
                    hits.append(f"{table}.{column}")
    assert hits == []


async def test_stage3_retention_purge_and_delete_incident_scope(client: AsyncClient) -> None:
    token_a, data_a = await _register_org(client, email="reta@example.com", org_name="Ret A")
    await provision_groups(data_a["org"]["id"], "-7601")
    token_b, _data_b = await _register_org(client, email="retb@example.com", org_name="Ret B")
    key_a, _ = await _create_key(client, token_a)
    org_a_id = int(data_a["org"]["id"])
    response = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": key_a},
        json=_event("Служба безопасности банка: сообщите код из СМС", mid="r1", chat_ext="-7601"),
    )
    assert response.status_code == 200, response.text
    incident_id = int(response.json()["incident_id"])
    foreign_delete = await client.delete(
        f"/api/panel/incidents/{incident_id}", headers=_auth(token_b)
    )
    assert foreign_delete.status_code == 404
    assert await _count_rows(Incident) == 1
    own_delete = await client.delete(f"/api/panel/incidents/{incident_id}", headers=_auth(token_a))
    assert own_delete.status_code == 200, own_delete.text
    assert own_delete.json()["ok"] is True
    assert await _count_rows(Incident) == 0

    async with get_session_factory()() as session:
        org = await session.get(Organization, org_a_id)
        assert org is not None
        org.incident_retention_days = 2
        await session.commit()
    second = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": key_a},
        json=_event("Служба безопасности банка: сообщите код из СМС", mid="r2", chat_ext="-7601"),
    )
    assert second.status_code == 200, second.text
    second_id = int(second.json()["incident_id"])
    async with get_session_factory()() as session:
        incident = await session.get(Incident, second_id)
        assert incident is not None
        assert incident.expires_at is not None
        delta = incident.expires_at - incident.created_at
        assert timedelta(hours=47) < delta < timedelta(hours=49)
        deleted = await purge_expired_incidents(session, now=datetime.now(UTC) + timedelta(days=10))
        await session.commit()
        assert deleted == 1
    assert await _count_rows(Incident) == 0
    incidents = await client.get("/api/panel/incidents", headers=_auth(token_a))
    assert incidents.json()["total"] == 0


async def test_stage3_policy_versions_and_llm_cache_key(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _install_llm(monkeypatch)
    state.payload = _decision_payload("allow", risk_score=5)
    token, data, _api_key, chat = await _bootstrap_chat(
        client, email="policy@example.com", org_name="Policy", chat_ext="-7701", setup_mid="init"
    )
    chat_id = int(chat["id"])
    assert chat["policy_version"] == 1
    policies = await client.get(f"/api/panel/chats/{chat_id}/policies", headers=_auth(token))
    assert policies.status_code == 200, policies.text
    items = policies.json()["items"]
    assert [item["version"] for item in items] == [1]
    assert items[0]["config"]["mode"] == "review"

    mode_patch = await client.patch(
        f"/api/panel/chats/{chat_id}", headers=_auth(token), json={"mode": "auto"}
    )
    assert mode_patch.status_code == 200, mode_patch.text
    assert mode_patch.json()["policy_version"] == 2
    rules_patch = await client.patch(
        f"/api/panel/chats/{chat_id}",
        headers=_auth(token),
        json={"settings": {"custom_rules_text": "Не обсуждать футбол"}},
    )
    assert rules_patch.status_code == 200, rules_patch.text
    assert rules_patch.json()["policy_version"] == 3
    policies = await client.get(f"/api/panel/chats/{chat_id}/policies", headers=_auth(token))
    items = policies.json()["items"]
    assert [item["version"] for item in items] == [3, 2, 1]
    assert items[0]["config"]["custom_rules_text"] == "Не обсуждать футбол"
    assert items[-1]["config"]["mode"] == "review"
    assert items[0]["created_by_user_id"] == data["user"]["id"]

    token_b, _ = await _register_org(client, email="policyb@example.com", org_name="Policy B")
    assert (
        await client.get(f"/api/panel/chats/{chat_id}/policies", headers=_auth(token_b))
    ).status_code == 404

    await _put_llm(client, token, daily_limit=100)
    text = "Привет, мир! Сегодня хорошая погода."
    first = await client.post(
        "/api/panel/playground/check",
        headers=_auth(token),
        json={"text": text, "chat_id": chat_id},
    )
    assert first.status_code == 200, first.text
    assert first.json()["llm_called"] is True
    assert state.calls == 1
    second = await client.post(
        "/api/panel/playground/check",
        headers=_auth(token),
        json={"text": text, "chat_id": chat_id},
    )
    assert second.status_code == 200, second.text
    assert second.json()["llm_cached"] is True
    assert second.json()["llm_called"] is False
    assert state.calls == 1
    next_patch = await client.patch(
        f"/api/panel/chats/{chat_id}",
        headers=_auth(token),
        json={"settings": {"custom_rules_text": "Не обсуждать футбол и политику"}},
    )
    assert next_patch.status_code == 200, next_patch.text
    assert next_patch.json()["policy_version"] == 4
    third = await client.post(
        "/api/panel/playground/check",
        headers=_auth(token),
        json={"text": text, "chat_id": chat_id},
    )
    assert third.status_code == 200, third.text
    assert third.json()["llm_called"] is True
    assert state.calls == 2
