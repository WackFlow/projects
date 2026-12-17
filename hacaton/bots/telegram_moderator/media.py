"""Bounded, memory-only Telegram media preparation; no provider calls or logging."""

import asyncio
import base64
import hashlib
import random
from collections import OrderedDict
from io import BytesIO
from time import monotonic
from typing import Any, TypeGuard

from PIL import Image

_MIB = 1024 * 1024
_DEADLINE = 10
_COOLDOWN = 5
_recent: OrderedDict[int, float] = OrderedDict()
_busy: set[int] = set()


def _positive(value: Any, limit: int) -> TypeGuard[int]:
    return type(value) is int and 0 < value <= limit


def _fits(file: Any, limit: int) -> bool:
    return bool(getattr(file, "file_id", None)) and _positive(
        getattr(file, "file_size", None), limit
    )


def _pixels(width: int, height: int, side: int, area: int) -> bool:
    return _positive(width, side) and _positive(height, side) and width * height <= area


class _Sink(BytesIO):
    """aiogram writes sequential chunks. For documents retain only the digest."""

    def __init__(self, size: int, digest: bool):
        super().__init__()
        self.remaining = size
        self.sha = hashlib.sha256() if digest else None

    def write(self, data: Any, /) -> int:
        self.remaining -= len(data)
        if self.remaining < 0:
            raise ValueError("oversized download")
        if self.sha is not None:
            self.sha.update(data)
            return len(data)
        return super().write(data)


async def _download(bot: Any, file: Any, limit: int, *, digest: bool = False) -> bytes:
    if not _fits(file, limit):
        raise ValueError("invalid size")
    with _Sink(file.file_size, digest) as sink:
        await bot.download(file.file_id, destination=sink, timeout=4, chunk_size=32768, seek=False)
        if sink.remaining:
            raise ValueError("incomplete download")
        return sink.sha.digest() if sink.sha is not None else sink.getvalue()


def _encode(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _jpeg(image: Image.Image) -> str | None:
    for quality in (80, 55):
        with BytesIO() as output:
            image.save(output, "JPEG", quality=quality)
            if output.tell() <= _MIB // 2:
                return _encode(output.getvalue())
    return None


def _render(files: list[bytes], collage: bool) -> str | None:
    edge = 256 if collage else 768
    canvas = Image.new("RGB", (1024, 1024), "white") if collage else None
    for index, data in enumerate(files):
        try:
            with Image.open(BytesIO(data), formats=("JPEG", "WEBP", "PNG")) as image:
                if getattr(image, "is_animated", False) or not _pixels(
                    image.width,
                    image.height,
                    512 if collage else 4096,
                    512**2 if collage else 8_000_000,
                ):
                    raise ValueError("invalid image")
                image.thumbnail((edge, edge), Image.Resampling.LANCZOS)
                # Flatten transparency and discard all metadata, including EXIF.
                tile = image.convert("RGBA")
                if canvas is None:
                    photo = Image.new("RGB", tile.size, "white")
                    photo.paste(tile, mask=tile)
                    return _jpeg(photo)
                x = index % 4 * edge + (edge - tile.width) // 2
                y = index // 4 * edge + (edge - tile.height) // 2
                canvas.paste(tile, (x, y), tile)
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
            if not index:  # Never substitute a pack sample for the actual message.
                return None
    return _jpeg(canvas) if canvas is not None else None


def _sticker_file(sticker: Any) -> Any:
    if (
        getattr(sticker, "is_animated", False)
        or getattr(sticker, "is_video", False)
        or not _fits(sticker, _MIB // 2)
    ):
        sticker = getattr(sticker, "thumbnail", None)
    if _fits(sticker, _MIB // 2) and _pixels(sticker.width, sticker.height, 512, 512**2):
        return sticker
    return None


async def _stickers(bot: Any, sent: Any) -> str | None:
    first = _sticker_file(sent)
    if not first:
        return None
    files = [await _download(bot, first, _MIB // 2)]
    if name := getattr(sent, "set_name", None):
        # Pack enrichment is optional; reserve time for rendering the sent sticker.
        try:
            async with asyncio.timeout(4):
                pack = await bot.get_sticker_set(name)
                seen = {getattr(sent, "file_unique_id", None) or sent.file_id}
                choices = []
                for item in pack.stickers[:200]:
                    uid = getattr(item, "file_unique_id", None) or item.file_id
                    if uid not in seen and (source := _sticker_file(item)):
                        seen.add(uid)
                        choices.append(source)
                sample = random.sample(choices, min(15, len(choices)))
                for offset in range(0, len(sample), 3):
                    batch = await asyncio.gather(
                        *(_download(bot, f, _MIB // 2) for f in sample[offset : offset + 3]),
                        return_exceptions=True,
                    )
                    files.extend(data for data in batch if isinstance(data, bytes))
        except Exception:
            pass  # Telegram errors may contain sensitive URLs; never log them.
    return await asyncio.to_thread(_render, files, True)


async def _prepare(message: Any, bot: Any, kind: str) -> str | None:
    if kind == "hash":
        return (await _download(bot, message.document, 10 * _MIB, digest=True)).hex()
    if kind == "stickers":
        return await _stickers(bot, message.sticker)
    if kind == "vision":
        photos = getattr(message, "photo", None) or [message.animation.thumbnail]
        valid = [
            p for p in photos if _fits(p, 3 * _MIB) and _pixels(p.width, p.height, 4096, 8_000_000)
        ]
        if not valid:
            return None
        photo = max(valid, key=lambda p: p.width * p.height)
        data = await _download(bot, photo, 3 * _MIB)
        return await asyncio.to_thread(_render, [data], False)
    if kind == "stt":
        voice = getattr(message, "voice", None)
        clip = voice or message.video_note
        if not _positive(clip.duration, 60):
            return None
        if not voice and not _positive(clip.length, 1024):
            return None
        if voice and getattr(clip, "mime_type", None) not in (None, "audio/ogg"):
            return None
        data = await _download(bot, clip, 2 * _MIB)
        valid_container = data.startswith(b"OggS") if voice else data[4:8] == b"ftyp"
        return _encode(data) if valid_container else None
    return None


async def prepare_media(message: Any, bot: Any, kind: str) -> str | None:
    """Return SHA-256 hex or raw base64. Fail closed on missing metadata or I/O errors."""
    uid = getattr(getattr(message, "from_user", None), "id", None)
    if not _positive(uid, 2**63 - 1) or kind not in ("hash", "stt", "vision", "stickers"):
        return None
    # Admission is synchronous on the polling loop: never queue unbounded work.
    now = monotonic()
    if uid in _busy or len(_busy) >= 4 or _recent.get(uid, -_COOLDOWN) + _COOLDOWN > now:
        return None
    _recent[uid] = now
    _recent.move_to_end(uid)
    if len(_recent) > 4096:
        _recent.popitem(last=False)
    _busy.add(uid)
    try:
        async with asyncio.timeout(_DEADLINE):
            return await _prepare(message, bot, kind)
    except Exception:
        return None
    finally:
        _busy.remove(uid)
