"""Добавляет корень hacaton в sys.path для импорта пакета bots."""

from __future__ import annotations

import os
import sys
from pathlib import Path

# Verification isolation: set before importing bots.*/app.* so no .env/credentials are loaded.
os.environ["HACATON_VERIFICATION"] = "1"
for _secret_env in (
    "LLM_API_KEY",
    "TELEGRAM_MODERATOR_BOT_TOKEN",
    "TELEGRAM_CONFIG_BOT_TOKEN",
    "TELEGRAM_SUPPORT_BOT_TOKEN",
    "VK_GROUP_TOKEN",
    "MAX_BOT_TOKEN",
    "JWT_SECRET",
):
    os.environ[_secret_env] = ""

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
