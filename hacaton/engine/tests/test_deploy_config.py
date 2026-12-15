"""Публичные ссылки и CORS учитывают PUBLIC_BASE_URL (деплой за Caddy)."""

from pydantic_settings import SettingsConfigDict

from app.config import Settings
from app.services.auth_service import panel_magic_link


class _NoDotenvSettings(Settings):
    model_config = SettingsConfigDict(env_file=None)


def test_public_base_url_builds_links_and_cors_origins() -> None:
    settings = _NoDotenvSettings(
        public_base_url="https://easycontur.cloud-ip.cc/",
        public_url="http://localhost:5173",
        cors_origins="http://localhost:5173,http://127.0.0.1:5173",
    )
    assert settings.public_link_base == "https://easycontur.cloud-ip.cc"
    assert (
        panel_magic_link(settings.public_link_base, "tok")
        == "https://easycontur.cloud-ip.cc/login?token=tok"
    )
    assert "https://easycontur.cloud-ip.cc" in settings.cors_origin_list
    assert "http://localhost:5173" in settings.cors_origin_list


def test_public_link_base_falls_back_to_public_url() -> None:
    settings = _NoDotenvSettings(
        public_base_url="",
        public_url="http://127.0.0.1:5173/",
    )
    assert settings.public_link_base == "http://127.0.0.1:5173"
    assert "http://127.0.0.1:5173" in settings.cors_origin_list
