import asyncio
import base64
import hashlib
from io import BytesIO
from types import SimpleNamespace as Obj
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from PIL import Image

from bots.common.engine_client import EngineClient, EngineError
from bots.telegram_moderator import main, media


@pytest.fixture(autouse=True)
def reset_limits(monkeypatch):
    monkeypatch.setattr(media, "_recent", media.OrderedDict())


class Bot:
    def __init__(self):
        self.payloads: dict[str, bytes] = {}
        self.calls: list[str] = []
        self.get_sticker_set = AsyncMock()

    def file(self, name, data, **fields):
        self.payloads[name] = data
        return Obj(file_id=name, file_size=len(data), **fields)

    async def download(self, name, destination, **kwargs):
        self.calls.append(name)
        data = self.payloads[name]
        destination.write(data[:2])
        destination.write(data[2:])
        if name == "document":
            assert not destination.getvalue()


def image(width=64, color="red", fmt="PNG"):
    out = BytesIO()
    Image.new("RGB", (width, 64), color).save(out, fmt)
    return out.getvalue()


def message(uid=1, /, **fields):
    return Obj(from_user=Obj(id=uid), **fields)


async def test_digest_throttled_across_chats_and_kinds():
    bot = Bot()
    doc = bot.file("document", b"abcdef")
    result = await media.prepare_media(message(document=doc), bot, "hash")
    assert result == hashlib.sha256(b"abcdef").hexdigest()
    voice = bot.file("ogg", b"OggSvoice", duration=10)
    assert await media.prepare_media(message(voice=voice), bot, "stt") is None
    assert await media.prepare_media(message(2, voice=voice), bot, "stt")
    assert bot.calls == ["document", "ogg"]


@pytest.mark.parametrize("declared", [3, 5])
async def test_truncated_and_overrun(declared):
    bot = Bot()
    doc = bot.file("document", b"data")
    doc.file_size = declared
    assert await media.prepare_media(message(document=doc), bot, "hash") is None
    assert bot.calls == ["document"]


@pytest.mark.parametrize(
    ("kind", "fields"),
    [
        ("hash", {"document": Obj(file_id="x", file_size=None)}),
        ("hash", {"document": Obj(file_id="x", file_size=10 * 1024**2 + 1)}),
        ("vision", {"photo": [Obj(file_id="x", file_size=1, width=3500, height=3500)]}),
        ("stt", {"voice": Obj(file_id="x", file_size=1, duration=61)}),
        ("stt", {"voice": Obj(file_id="x", file_size=1, duration=0)}),
        ("stt", {"voice": Obj(file_id="x", file_size=1, duration=1, mime_type="audio/mp3")}),
        ("stt", {"video_note": Obj(file_id="x", file_size=1, duration=1, length=1025)}),
        ("stt", {"voice": Obj(file_id="x", file_size=2 * 1024**2 + 1, duration=10)}),
        ("stickers", {"sticker": Obj(file_id="x", is_animated=True, thumbnail=None)}),
        ("stickers", {"sticker": Obj(file_id="x", file_size=1, width=513, height=512)}),
    ],
)
async def test_denied_before_download(kind, fields):
    bot = Bot()
    assert await media.prepare_media(message(**fields), bot, kind) is None
    assert not bot.calls


@pytest.mark.parametrize(
    ("field", "data"), [("voice", b"OggSabc"), ("video_note", b"0000ftypmp42")]
)
async def test_stt_container(field, data):
    bot = Bot()
    clip = bot.file(field, data, duration=60, length=640)
    result = await media.prepare_media(message(**{field: clip}), bot, "stt")
    assert result and base64.b64decode(result, validate=True) == data
    bot.payloads[field] = bytes(len(data))
    assert await media.prepare_media(message(2, **{field: clip}), bot, "stt") is None


async def test_photo_and_animation_preview_only():
    bot = Bot()
    photo = bot.file("preview", image(1536), width=1536, height=64)
    animation = Obj(file_id="animation", thumbnail=photo)
    for msg in (message(photo=[photo]), message(2, animation=animation)):
        result = await media.prepare_media(msg, bot, "vision")
        assert result
        with Image.open(BytesIO(base64.b64decode(result, validate=True))) as decoded:
            assert decoded.format == "JPEG" and decoded.size == (768, 32)
    assert bot.calls == ["preview", "preview"]
    lied = bot.file("lied", image(4097), width=64, height=64)
    assert await media.prepare_media(message(3, photo=[lied]), bot, "vision") is None


async def test_pack_sent_first_unique_sample_and_thumbnails():
    bot = Bot()
    red = bot.file("preview", image(fmt="WEBP"), width=64, height=64)
    sent = Obj(file_id="video", is_video=True, thumbnail=red, set_name="pack", file_unique_id="u")
    pack = [Obj(file_id="duplicate", file_unique_id="u", thumbnail=red, is_video=True)]
    for i in range(25):
        thumb = bot.file(str(i), image(color="blue"), width=64, height=64)
        pack.append(Obj(file_id=f"animation{i}", is_animated=True, thumbnail=thumb))
    bot.get_sticker_set.return_value = Obj(stickers=pack)
    result = await media.prepare_media(message(sticker=sent), bot, "stickers")
    assert result and bot.calls[0] == "preview" and len(set(bot.calls)) == len(bot.calls) == 16
    with Image.open(BytesIO(base64.b64decode(result, validate=True))) as decoded:
        assert decoded.format == "JPEG" and decoded.size == (1024, 1024)
        assert decoded.getpixel((128, 128)) == pytest.approx((255, 0, 0), abs=5)
        assert decoded.getpixel((896, 896)) == pytest.approx((0, 0, 255), abs=5)


async def test_static_sticker_missing_optional_size_uses_bounded_thumbnail():
    bot = Bot()
    preview = bot.file("preview", image(), width=64, height=64)
    sent = Obj(file_id="static", file_size=None, thumbnail=preview)
    assert await media.prepare_media(message(sticker=sent), bot, "stickers")
    assert bot.calls == ["preview"]


async def test_optional_pack_failure_and_invalid_sent():
    bot = Bot()
    sent = bot.file("static", image(), width=64, height=64, set_name="pack")
    bot.get_sticker_set.side_effect = TimeoutError
    assert await media.prepare_media(message(sticker=sent), bot, "stickers")
    bot.payloads["static"] = bytes(sent.file_size)
    assert await media.prepare_media(message(2, sticker=sent), bot, "stickers") is None


async def test_deadline_and_cancellation_release_slot(monkeypatch):
    entered = asyncio.Event()

    async def slow(*args, **kwargs):
        entered.set()
        await asyncio.Event().wait()

    bot = Obj(download=slow)
    msg = message(document=Obj(file_id="doc", file_size=10))
    task = asyncio.create_task(media.prepare_media(msg, bot, "hash"))
    await asyncio.wait_for(entered.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    monkeypatch.setattr(media, "_DEADLINE", 0.01)
    assert await media.prepare_media(message(2, document=msg.document), bot, "hash") is None
    assert not media._busy


async def dispatch(bot: Any, client: Any, *, edit=False, caption=None, **fields):
    msg: Any = message(
        chat=Obj(id=-42, type="supergroup"),
        message_id=55,
        new_chat_members=[],
        text=None,
        caption=caption,
        **fields,
    )
    bot.id = 42
    handler = main.on_edited_message if edit else main.on_message
    args: Any = {} if edit else {"settings": Obj(telegram_moderator_bot_username="moderator")}
    await handler(
        msg,
        bot,
        client,
        executor=Mock(),
        checker=AsyncMock(is_admin=AsyncMock(return_value=False)),
        event_update=Obj(update_id=123),
        **args,
    )


@pytest.mark.parametrize("caption", [None, "/ban 123", "/link CODE", "/report", "mute 123"])
async def test_internal_preflight_only_then_delivery(caption, monkeypatch):
    bot = Bot()
    client = Mock(spec=EngineClient)
    client.send_event = EngineClient.send_event.__get__(client)
    client.media_plan = EngineClient.media_plan.__get__(client)
    client._post = AsyncMock(side_effect=[{"plan": "hash"}, {"actions": []}])
    command = AsyncMock()
    monkeypatch.setattr(main, "_handle_command", command)
    await dispatch(bot, client, caption=caption, document=bot.file("document", b"abc"))
    command.assert_not_awaited()
    plan, delivery = client._post.await_args_list
    assert plan.args[0] == "/internal/media-plan" and delivery.args[0] == "/internal/events"
    event = plan.args[1]
    assert event["message"]["text"] == (caption or "")
    assert event["update_id"] == 123 and event["bot_id"] == 42
    assert "media" not in event and "media" not in event["message"]
    assert delivery.args[1] == {
        **event,
        "media": {"kind": "hash", "data": hashlib.sha256(b"abc").hexdigest()},
    }


@pytest.mark.parametrize("plan", [None, "blocked", "hash", TimeoutError(), EngineError("error")])
async def test_edit_declined_or_failed_preflight_keeps_plain_event(plan):
    bot = Bot()
    client = AsyncMock()
    client.media_plan.side_effect = [plan]
    client.send_event.return_value = {}
    preview = bot.file("thumb", image(), width=64, height=64)
    await dispatch(
        bot,
        client,
        edit=True,
        animation=Obj(thumbnail=preview),
        document=bot.file("document", b"abc"),
        via_bot=Obj(id=17),
        caption="/ban",
        caption_entities=[Obj(type="custom_emoji")],
    )
    event = client.media_plan.await_args.args[0]
    client.send_event.assert_awaited_once_with(event)
    assert not bot.calls and "media" not in event and event["type"] == "edit"
    payload = event["message"]
    assert payload["inline_bot"] and payload["custom_emoji"]
    assert [a["kind"] for a in payload["attachments"]] == ["animation"]


@pytest.mark.parametrize("kind", ["game", "contact", "location", "poll"])
async def test_metadata_only_captionless(kind):
    client = AsyncMock()
    client.send_event.return_value = {}
    fields: dict[str, Any] = {kind: Obj()}
    await dispatch(Bot(), client, **fields)
    client.media_plan.assert_not_awaited()
    assert client.send_event.await_args.args[0]["message"]["attachments"] == [{"kind": kind}]
