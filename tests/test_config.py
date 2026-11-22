from __future__ import annotations

import os

from jobby.config import load_env_file


def test_load_env_file_reads_values_and_quotes(tmp_path, monkeypatch):
    names = ("JOBBY_TEST_TOKEN", "JOBBY_TEST_IDS", "JOBBY_TEST_INLINE", "JOBBY_TEST_EMPTY")
    for name in names:
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / ".env"
    path.write_text(
        "\n".join(
            [
                "# a comment",
                "",
                "export JOBBY_TEST_TOKEN='123:abc'",
                'JOBBY_TEST_IDS="111, 222"',
                "JOBBY_TEST_INLINE=value  # trailing note",
                "JOBBY_TEST_EMPTY=",
                "not a setting",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    assert load_env_file(path) == path
    assert os.environ["JOBBY_TEST_TOKEN"] == "123:abc"
    assert os.environ["JOBBY_TEST_IDS"] == "111, 222"
    assert os.environ["JOBBY_TEST_INLINE"] == "value"
    assert os.environ["JOBBY_TEST_EMPTY"] == ""


def test_load_env_file_does_not_override_the_real_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("JOBBY_TEST_TOKEN", "from-shell")
    path = tmp_path / ".env"
    path.write_text("JOBBY_TEST_TOKEN=from-file\n", encoding="utf-8")

    load_env_file(path)

    assert os.environ["JOBBY_TEST_TOKEN"] == "from-shell"


def test_load_env_file_missing_file_is_ignored(tmp_path):
    assert load_env_file(tmp_path / "missing.env") is None


def test_load_env_file_ignores_bad_keys(tmp_path, monkeypatch):
    monkeypatch.delenv("JOBBY_TEST_OK", raising=False)
    path = tmp_path / ".env"
    path.write_text("1BAD=no\nBAD-KEY=no\nJOBBY_TEST_OK=yes\n", encoding="utf-8")

    load_env_file(path)

    assert os.environ["JOBBY_TEST_OK"] == "yes"
    assert "1BAD" not in os.environ
    assert "BAD-KEY" not in os.environ
