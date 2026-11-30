"""Ollama 拉取时 -partial 分片被提前删掉，应该自动重试一次而不是直接报失败。"""
from __future__ import annotations


def test_partial_remove_error_matches_windows_message():
    from backend.services.platform_deploy import _is_partial_remove_error

    err = (r"remove E:\local-ai-workbench\models\ollama\blobs"
           r"\sha256-a3de-partial-0: The system cannot find the file specified.")
    assert _is_partial_remove_error(err) is True


def test_partial_remove_error_ignores_other_errors():
    from backend.services.platform_deploy import _is_partial_remove_error

    assert _is_partial_remove_error("pull model manifest: file does not exist") is False
    assert _is_partial_remove_error("read tcp: connection reset by peer") is False
