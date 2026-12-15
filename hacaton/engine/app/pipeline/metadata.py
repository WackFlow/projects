"""Инспекция метаданных вложений/отправителей/топиков/форвардов (Фаза 4.3)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core.events import Event
from app.pipeline.base import Category, Finding, Severity

EXECUTABLE_EXTENSIONS = {
    ".exe",
    ".scr",
    ".bat",
    ".cmd",
    ".com",
    ".pif",
    ".vbs",
    ".vbe",
    ".js",
    ".jse",
    ".wsf",
    ".wsh",
    ".ps1",
    ".msi",
    ".dll",
    ".lnk",
    ".hta",
    ".apk",
    ".jar",
    ".docm",
    ".xlsm",
    ".pptm",
    ".elf",
    ".bin",
    ".sh",
}
ARCHIVE_EXTENSIONS = {".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".cab", ".iso"}
EXECUTABLE_MIME_HINTS = (
    "x-msdownload",
    "x-dosexec",
    "x-executable",
    "vnd.microsoft.portable-executable",
    "java-archive",
    "x-sh",
    "x-bat",
    "vnd.android.package-archive",
    "vnd.ms-office",
    "macroenabled",
)
ARCHIVE_MIME_HINTS = (
    "application/zip",
    "application/x-zip",
    "application/x-rar",
    "application/x-7z-compressed",
    "application/x-tar",
    "application/gzip",
    "application/x-bzip",
    "application/x-xz",
)


@dataclass(slots=True)
class MetadataInspection:
    findings: list[Finding] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)


def _classify_attachment(item: dict[str, Any]) -> dict[str, Any]:
    file_name = str(item.get("file_name") or item.get("filename") or "").strip()
    mime_type = str(item.get("mime_type") or item.get("content_type") or "").strip().lower()
    caption = str(item.get("caption") or "").strip()
    suffix = Path(file_name).suffix.lower() if file_name else ""
    is_executable = suffix in EXECUTABLE_EXTENSIONS or any(
        hint in mime_type for hint in EXECUTABLE_MIME_HINTS
    )
    is_archive = suffix in ARCHIVE_EXTENSIONS or any(
        hint in mime_type for hint in ARCHIVE_MIME_HINTS
    )
    nested_executable = is_archive and any(
        token in file_name.lower()
        for token in (".exe", ".scr", ".bat", ".js", ".vbs", ".ps1", ".apk", ".jar", ".docm")
    )
    return {
        "file_name": file_name[:200],
        "mime_type": mime_type[:120],
        "is_executable": is_executable,
        "is_archive": is_archive,
        "nested_executable": nested_executable,
        "has_caption": bool(caption),
        "file_size": item.get("file_size"),
    }


def inspect_message_metadata(event: Event) -> MetadataInspection:
    message = event.message
    if message is None:
        return MetadataInspection()
    inspection = MetadataInspection()
    attachments_summary: list[dict[str, Any]] = []
    for raw in message.attachments or []:
        if not isinstance(raw, dict):
            continue
        attachment = _classify_attachment(raw)
        attachments_summary.append(attachment)
        label = attachment["file_name"] or attachment["mime_type"] or "attachment"
        if attachment["is_executable"]:
            inspection.findings.append(
                Finding(
                    rule_id="meta.executable_attachment",
                    title="Опасное исполняемое вложение",
                    category=Category.PHISHING,
                    severity=Severity.CRITICAL,
                    score=95,
                    detector="metadata",
                    explain=f"Вложение «{label}» является исполняемым или макросодержащим файлом",
                    evidence=label,
                    force_action="block",
                )
            )
        elif attachment["nested_executable"]:
            inspection.findings.append(
                Finding(
                    rule_id="meta.archive_with_executable",
                    title="Архив с исполняемым файлом",
                    category=Category.PHISHING,
                    severity=Severity.HIGH,
                    score=75,
                    detector="metadata",
                    explain=f"Архив «{label}» содержит/маскирует исполняемый файл",
                    evidence=label,
                    force_action="block",
                )
            )
        elif attachment["is_archive"]:
            inspection.findings.append(
                Finding(
                    rule_id="meta.archive_attachment",
                    title="Архивное вложение",
                    category=Category.PHISHING,
                    severity=Severity.MEDIUM,
                    score=30,
                    detector="metadata",
                    explain=f"Архивное вложение «{label}» требует проверки",
                    evidence=label,
                )
            )
    caption_text = (message.caption or "").strip()
    sender_chat = (message.sender_chat or "").strip()
    forward_origin = (message.forward_origin or message.forwarded_from or "").strip()
    summary: dict[str, Any] = {
        "attachments": attachments_summary,
        "captions": [caption_text[:300]] if caption_text else [],
        "sender_chat": sender_chat[:200] if sender_chat else None,
        "topic_id": message.topic_id,
        "topic_name": (message.topic_name or "")[:200] or None,
        "forward_origin": forward_origin[:200] if forward_origin else None,
        "is_forwarded": bool(message.is_forwarded or forward_origin),
        "is_channel_post": bool(message.is_channel_post),
    }
    suspicious_origin = any(
        token in forward_origin.lower()
        for token in ("bot", "support", "admin", "security", "bank", "official")
    )
    if suspicious_origin:
        inspection.findings.append(
            Finding(
                rule_id="meta.suspicious_forward_origin",
                title="Подозрительный источник пересылки",
                category=Category.PHISHING,
                severity=Severity.MEDIUM,
                score=45,
                detector="metadata",
                explain=f"Сообщение переслано из подозрительного источника «{forward_origin[:80]}»",
                evidence=forward_origin[:120],
            )
        )
    if sender_chat and sender_chat.lower() not in {"channel", "chat"}:
        summary["sender_chat_present"] = True
    if caption_text:
        summary["caption_length"] = len(caption_text)
    inspection.summary = summary
    return inspection
