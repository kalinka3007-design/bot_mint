import json
import subprocess
import sys


def test_save_writes_valid_json_and_preserves_counters(tmp_path):
    stats_file = tmp_path / "stats.json"
    code = """
import stats_store
stats_store.bump("starts", 3)
stats_store.bump("funnel.master_menu")
stats_store.save()
"""
    import os

    env = os.environ.copy()
    env.pop("DATABASE_URL", None)
    env["STATS_FILE"] = str(stats_file)

    result = subprocess.run(
        [sys.executable, "-c", code],
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    data = json.loads(stats_file.read_text(encoding="utf-8"))
    assert data["starts"] == 3
    assert data["funnel"]["master_menu"] == 1
    assert "started_at" in data


def test_save_replaces_previous_valid_file(tmp_path):
    stats_file = tmp_path / "stats.json"
    stats_file.write_text('{"old": true}', encoding="utf-8")

    code = """
import stats_store
stats_store.bump("clicks", 2)
stats_store.save()
"""
    import os

    env = os.environ.copy()
    env.pop("DATABASE_URL", None)
    env["STATS_FILE"] = str(stats_file)

    result = subprocess.run(
        [sys.executable, "-c", code],
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    data = json.loads(stats_file.read_text(encoding="utf-8"))
    assert data["clicks"] == 2
    assert "old" not in data
