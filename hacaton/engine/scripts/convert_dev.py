"""Разовый скрипт: конвертировать старый корпус в формат dev.jsonl."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

if isinstance(sys.stdout, io.TextIOWrapper):
    sys.stdout.reconfigure(encoding="utf-8")

SOURCE = Path(r"W:\cache\hakaton-files\tests\corpus\corpus.jsonl")
TARGET = Path(__file__).resolve().parents[1] / "corpus" / "dev.jsonl"

MAPPING = {
    "RECRUITMENT": "RECRUITMENT",
    "EXTREMISM": "RECRUITMENT",
    "VIOLENCE": "RECRUITMENT",
    "ILLEGAL_GOODS": "RECRUITMENT",
    "SCAM": "SCAM",
    "GAMBLING": "SPAM",
    "ADULT": "SPAM",
    "SPAM": "SPAM",
    "SUSPICIOUS": "SPAM",
    "PRIVACY": "TOXICITY",
    "SELF_HARM": "TOXICITY",
}


def main() -> int:
    lines: list[str] = []
    for raw in SOURCE.read_text(encoding="utf-8").splitlines():
        if not raw.strip():
            continue
        row = json.loads(raw)
        label = row.get("label", "safe")
        categories = sorted({MAPPING[c] for c in row.get("categories", []) if c in MAPPING})
        if label == "safe":
            out = {"text": row["text"], "label": "safe", "categories": [], "source": "dev"}
        else:
            out = {
                "text": row["text"],
                "label": "malicious",
                "categories": categories or ["SPAM"],
                "source": "dev",
            }
        lines.append(json.dumps(out, ensure_ascii=False))
    TARGET.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Записано {len(lines)} строк в {TARGET}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
