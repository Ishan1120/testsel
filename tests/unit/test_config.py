from pathlib import Path

from dotenv import load_dotenv as real_load_dotenv

from testsel.shared import config


def test_settings_from_env_loads_dotenv_without_overriding(monkeypatch, tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "GITHUB_TOKENS=from_dotenv\nDATA_DIR=dotenv_data\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("GITHUB_TOKENS", "already_set")
    monkeypatch.delenv("DATA_DIR", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)

    calls = []

    def fake_load_dotenv(*, override=False, **_kwargs):
        calls.append(override)
        return real_load_dotenv(dotenv_path=env_file, override=override)

    monkeypatch.setattr(config, "load_dotenv", fake_load_dotenv)
    settings = config.Settings.from_env()

    assert calls == [False]
    assert settings.github_tokens == ("already_set",)
    assert settings.data_dir == Path("dotenv_data")
    assert settings.database_url == "postgresql://testsel:testsel@localhost:5432/testsel"
