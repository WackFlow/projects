from datetime import UTC, datetime, timedelta

from httpx import AsyncClient
from sqlalchemy import select

from app.db import get_session_factory
from app.models.entities import IncidentAppeal, Membership

QUEUE = "/api/panel/appeals"


async def _demo(client: AsyncClient) -> tuple[int, dict[str, str]]:
    response = await client.post("/api/panel/auth/demo")
    assert response.status_code == 200, response.text
    data = response.json()
    return data["org"]["id"], {"Authorization": f"Bearer {data['token']}"}


async def test_queue_filters_and_resolution(client: AsyncClient) -> None:
    org_id, auth = await _demo(client)
    path = f"{QUEUE}?kind=appeal&status=open&limit=1"
    first = (await client.get(path, headers=auth)).json()
    assert first["can_resolve"] and first["total"] == 2 and len(first["items"]) == 1
    row = first["items"][0]
    assert row["reason"] and row["incident"]["trace"]["decision"]
    assert row["incident"]["id"] == row["incident_id"]
    second = (await client.get(f"{path}&offset=1", headers=auth)).json()["items"][0]
    assert second["id"] != row["id"]
    async with get_session_factory()() as session:
        appeal = await session.get(IncidentAppeal, row["id"])
        assert appeal is not None and appeal.org_id == org_id
        appeal.sla_due_at = datetime.now(UTC) - timedelta(days=30)
        await session.commit()
    overdue = (await client.get(f"{path}&overdue=true", headers=auth)).json()["items"][0]
    assert overdue["id"] == row["id"] and overdue["overdue"]
    for item, status, label, expected in (
        (row, "resolved", "false_positive", "approved"),
        (second, "rejected", "true_positive", "rejected"),
    ):
        url = f"{QUEUE}/{item['id']}"
        result = await client.patch(url, headers=auth, json={"status": status})
        assert result.status_code == 200 and result.json()["resolved_at"]
        assert result.json()["incident_status"] == expected and result.json()["label"] == label
        replay = await client.patch(url, headers=auth, json={"status": "rejected"})
        assert replay.status_code == 409
        closed = (await client.get(f"{QUEUE}?status={status}", headers=auth)).json()["items"]
        saved = next(entry for entry in closed if entry["id"] == item["id"])
        assert saved["label"] == label and saved["incident"]["status"] == expected
        assert not saved["overdue"]
    assert (await client.get(path, headers=auth)).json()["total"] == 0
    reopened = await client.patch(f"{QUEUE}/{row['id']}", headers=auth, json={"status": "open"})
    assert reopened.json()["incident_status"] == "appealed"
    assert reopened.json()["label"] is None and reopened.json()["resolved_at"] is None


async def test_queue_isolation_and_viewer(client: AsyncClient) -> None:
    assert (await client.get(QUEUE)).status_code == 401
    org_id, auth = await _demo(client)
    row = (await client.get(f"{QUEUE}?status=open", headers=auth)).json()["items"][0]
    url = f"{QUEUE}/{row['id']}"
    payload = {"status": "resolved"}
    _, other = await _demo(client)
    foreign = (await client.get(f"{QUEUE}?status=open", headers=other)).json()["items"][0]
    assert (await client.patch(url, headers=other, json=payload)).status_code == 404
    async with get_session_factory()() as session:
        appeal = await session.get(IncidentAppeal, row["id"])
        assert appeal is not None
        appeal.incident_id = foreign["incident_id"]
        await session.commit()
    assert (await client.patch(url, headers=auth, json=payload)).status_code == 404
    async with get_session_factory()() as session:
        member = await session.scalar(select(Membership).where(Membership.org_id == org_id))
        assert member is not None
        member.role = "viewer"
        await session.commit()
    page = (await client.get(f"{QUEUE}?status=open", headers=auth)).json()
    assert not page["can_resolve"]
    assert next(item for item in page["items"] if item["id"] == row["id"])["incident"] is None
    assert (await client.patch(url, headers=auth, json=payload)).status_code == 403
