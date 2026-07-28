import runtime


def test_render_flag_is_production_without_env(monkeypatch):
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.setenv("RENDER", "true")
    assert runtime.is_production_environment()


def test_local_environment_is_not_production(monkeypatch):
    monkeypatch.setenv("ENV", "development")
    monkeypatch.delenv("RENDER", raising=False)
    assert not runtime.is_production_environment()
