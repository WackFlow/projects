from datetime import UTC, datetime, timedelta

from httpx import AsyncClient

from app.db import get_session_factory
from app.models.entities import Chat, ChatDailyStat, Incident, IncidentAppeal, Organization
from app.services.stats import bump_daily_stat

URL = "/api/panel/analytics/dashboard"


async def test_real_dashboard(client: AsyncClient) -> None:
    login = await client.post(
        "/api/panel/auth/register",
        json={
            "email": "stats@example.org",
            "password": "test" + "-pass-" + "12345",
            "name": "Stats",
            "org_name": "Stats",
        },
    )
    data = login.json()
    from tests.conftest import complete_onboarding

    await complete_onboarding(data["user"]["id"])
    auth = {"Authorization": f"Bearer {data['token']}"}
    assert (await client.get(URL, headers=auth)).status_code == 403
    async with get_session_factory()() as session:
        org = await session.get(Organization, data["org"]["id"])
        assert org is not None
        org.status = "approved"
        chat = Chat(org_id=org.id, external_id="123", title="Analytics", platform="telegram")
        session.add(chat)
        await session.flush()
        cid = chat.id
        await bump_daily_stat(session, chat=chat, messages=1, incidents=1, category="SPAM")
        await bump_daily_stat(session, chat=chat, messages=2, layer="L1", tokens_saved=80)
        await bump_daily_stat(session, chat=chat, messages=1, llm_cached_calls=1)
        await bump_daily_stat(session, chat=chat, messages=1, llm_calls=1)
        now = datetime.now(UTC)
        session.add(
            ChatDailyStat(
                chat_id=cid,
                org_id=org.id,
                day=(now - timedelta(days=2)).date().isoformat(),
                messages_total=9,
                categories={},
            )
        )
        incident = Incident(
            org_id=org.id,
            chat_id=cid,
            verdict="block",
            category="SPAM",
            source="raid",
            action_taken="mute",
            trace={"L0": {"simhash_matched": True}},
        )
        session.add(incident)
        await session.flush()
        session.add(
            IncidentAppeal(
                org_id=org.id, incident_id=incident.id, sla_due_at=now - timedelta(minutes=1)
            )
        )
        await session.commit()
    assert (await client.get(URL + "?window=48h", headers=auth)).status_code == 422
    result = (await client.get(URL + "?window=24h", headers=auth)).json()
    assert len(result["series"]) == 24
    assert sum(v["messages"] for v in result["series"]) == 5
    assert sum(v["violations"] for v in result["series"]) == 1
    assert (
        result["categories"]["SPAM"]
        == result["categories"]["RAID"]
        == result["categories"]["SIMHASH"]
        == 1
    )
    assert result["cascade"] == {
        "l0": 1,
        "l1": 2,
        "cache": 1,
        "l2": 1,
        "tokens_saved": 80,
        "usd_saved": 0.00008,
    }
    assert result["actions"]["mute"] == 1
    assert result["chats"][0]["block_rate"] == 20
    assert result["appeals"]["overdue"] == result["appeals"]["open"] == 1
    daily = (await client.get(URL, headers=auth)).json()
    assert len(daily["series"]) == 7
    assert sum(v["messages"] for v in daily["series"]) == 14
    legacy = (await client.get("/api/panel/stats", headers=auth)).json()
    assert legacy["categories"] == {"SPAM": 1}


async def test_demo_dashboard(client: AsyncClient) -> None:
    login = (await client.post("/api/panel/auth/demo")).json()
    auth = {"Authorization": f"Bearer {login['token']}"}
    for window in ("24h", "14d", "30d"):
        response = await client.get(URL, params={"window": window}, headers=auth)
        assert response.status_code == 200, response.text
        data = response.json()
        assert len(data["series"]) == int(window[:-1])
        buckets = [datetime.fromisoformat(v["bucket"]) for v in data["series"]]
        assert all(b.tzinfo == UTC for b in buckets)
        assert len(set(buckets)) == len(buckets) and buckets == sorted(buckets)
        assert (
            sum(v["messages"] for v in data["series"])
            == sum(data["cascade"][k] for k in ("l0", "l1", "cache", "l2"))
            > 0
        )
        assert data["actions"]["dry_run"] > 0
        assert data["appeals"] == {
            "open": 2,
            "overdue": 0,
            "resolved": 1,
            "rejected": 1,
            "within_sla": 2,
        }
        assert data["categories"]["SIMHASH"] and data["categories"]["RAID"]
        assert len(data["chats"]) == 5
    top = data["chats"][0]
    url = f"{URL}?window=30d&chat_id={top['id']}"
    scoped = (await client.get(url, headers=auth)).json()
    assert scoped["chats"] == [top]
    assert sum(v["messages"] for v in scoped["series"]) == top["messages"]
    other = (await client.post("/api/panel/auth/demo")).json()
    assert (
        await client.get(url, headers={"Authorization": f"Bearer {other['token']}"})
    ).status_code == 404
