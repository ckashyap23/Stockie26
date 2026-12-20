from __future__ import annotations

from intraday_analysis_service import config


def test_reads_its_own_env_not_the_repository_root(tmp_path, monkeypatch):
    service = tmp_path / "intraday_analysis_service"
    service.mkdir()
    (tmp_path / ".env").write_text("SUPABASE_CONN_STR=root-value\n", encoding="utf-8")
    (service / ".env").write_text("SUPABASE_CONN_STR=service-value\nKITE_API_KEY=k\n", encoding="utf-8")
    for name in ("SUPABASE_CONN_STR", "KITE_API_KEY", "INTRADAY_ENV_FILE", "DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(config, "SERVICE_ROOT", service)
    monkeypatch.chdir(tmp_path)
    config.load_environment()
    assert config.database_url() == "service-value"


def test_variables_already_set_win(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("SUPABASE_CONN_STR=file-value\n", encoding="utf-8")
    monkeypatch.setattr(config, "SERVICE_ROOT", tmp_path)
    monkeypatch.delenv("INTRADAY_ENV_FILE", raising=False)
    monkeypatch.setenv("SUPABASE_CONN_STR", "railway-value")
    config.load_environment()
    assert config.database_url() == "railway-value"