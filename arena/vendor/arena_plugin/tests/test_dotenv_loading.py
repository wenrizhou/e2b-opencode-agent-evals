import importlib
import os
import sys


def test_api_loads_dotenv_from_working_directory(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("ARENA_PLUGIN_DB_TYPE=mysql\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ARENA_PLUGIN_DB_TYPE", raising=False)
    sys.modules.pop("arena_plugin.api", None)

    importlib.import_module("arena_plugin.api")

    assert os.environ.get("ARENA_PLUGIN_DB_TYPE") == "mysql"
