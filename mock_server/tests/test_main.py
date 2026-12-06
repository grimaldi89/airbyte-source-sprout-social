import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from sprout_mock.__main__ import parse_args


def test_env_and_flags(monkeypatch):
    monkeypatch.setenv("SPROUT_MOCK_API_TOKENS", "a, b")
    monkeypatch.setenv("SPROUT_MOCK_RATE_LIMIT", "0")
    args = parse_args(["--port", "9"])
    assert args.api_tokens == ["a", "b"] and args.rate_limit == 0 and args.port == 9
    assert parse_args(["--api-token", "c"]).api_tokens == ["c"]


def test_runs_as_module_with_frozen_clock():
    env = {**os.environ, "SPROUT_MOCK_PORT": "0"}
    proc = subprocess.Popen([sys.executable, "-m", "sprout_mock", "--host", "127.0.0.1", "--port", "18765",
                             "--now", "2025-01-01T00:00:00Z", "--quiet"],
                            cwd=Path(__file__).parents[1], env=env, stderr=subprocess.PIPE, text=True)
    try:
        assert "listening on 127.0.0.1:18765" in proc.stderr.readline()
        for _ in range(50):
            try:
                with urllib.request.urlopen("http://127.0.0.1:18765/_mock/health") as r:
                    assert json.load(r)["now"] == "2025-01-01T00:00:00+00:00"
                break
            except OSError:
                time.sleep(0.1)
        else:
            raise AssertionError("server did not start")
    finally:
        proc.terminate()
        proc.wait(5)
