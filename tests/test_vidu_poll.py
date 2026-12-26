"""Regression tests for Vidu task polling and atomic asset download.

Vidu renders paid tasks server-side for up to several minutes; a single 429,
502 or socket timeout while polling must not abandon the task. Terminal 4xx
responses still fail fast, every error/diagnostic names the task id, and
downloads never leave a truncated asset at the final path.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest

from dramaser.providers import vidu as vidu_module
from dramaser.providers.vidu import ViduProvider


class _Response:
    def __init__(self, status_code: int, payload: dict | None = None, text: str = ""):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self.text = text or json.dumps(self._payload, ensure_ascii=False)

    def json(self) -> dict:
        return self._payload


class _StubClient:
    """Minimal httpx.Client stand-in for the polling/create/download paths."""

    def __init__(
        self,
        get_sequence: list | None = None,
        *,
        post_response: _Response | None = None,
        stream_response: "_StreamResponse | None" = None,
        default_get: _Response | None = None,
    ) -> None:
        self.get_sequence = list(get_sequence or [])
        self.post_response = post_response or _Response(200, {"id": "task-1"})
        self.stream_response = stream_response
        self.default_get = default_get or _Response(200, {"state": "processing"})
        self.get_calls: list[str] = []
        self.post_calls: list[tuple[str, dict]] = []

    def post(self, url: str, json: dict | None = None) -> _Response:
        self.post_calls.append((url, json or {}))
        return self.post_response

    def get(self, url: str) -> _Response:
        self.get_calls.append(url)
        if self.get_sequence:
            item = self.get_sequence.pop(0)
            if isinstance(item, Exception):
                raise item
            return item
        return self.default_get

    def stream(self, method: str, url: str):
        assert method == "GET"
        return _StreamContext(self.stream_response or _StreamResponse())


class _StreamContext:
    def __init__(self, response: "_StreamResponse") -> None:
        self.response = response

    def __enter__(self) -> "_StreamResponse":
        return self.response

    def __exit__(self, *exc_info) -> bool:
        return False


class _StreamResponse:
    def __init__(self, chunks: tuple[bytes, ...] = (), error: Exception | None = None):
        self.chunks = chunks
        self.error = error

    def raise_for_status(self) -> None:
        return None

    def iter_bytes(self):
        yield from self.chunks
        if self.error is not None:
            raise self.error


def _success(url: str = "https://cdn.example/video.mp4") -> _Response:
    return _Response(200, {"state": "success", "video_url": url})


def _provider(monkeypatch, client: _StubClient) -> ViduProvider:
    monkeypatch.setattr(vidu_module, "POLL_INTERVAL_S", 0.0)
    provider = ViduProvider(api_key="test-key")
    provider._client.close()
    provider._client = client
    return provider


# ---------------------------------------------------------------------------
# Polling
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "first",
    [
        _Response(429, {"message": "rate limited"}),
        _Response(502, {"message": "bad gateway"}),
        httpx.ReadTimeout("timed out"),
    ],
    ids=["429", "502", "read-timeout"],
)
def test_poll_retries_transient_errors_until_success(monkeypatch, first) -> None:
    client = _StubClient([first, _success()])
    provider = _provider(monkeypatch, client)

    url = provider._poll_task("task-1")

    assert url == "https://cdn.example/video.mp4"
    assert len(client.get_calls) == 2
    for call in client.get_calls:
        assert "task-1" in call


def test_poll_processing_then_success_control(monkeypatch) -> None:
    client = _StubClient(
        [_Response(200, {"state": "processing"}), _success("https://cdn.example/a.mp4")]
    )
    provider = _provider(monkeypatch, client)

    assert provider._poll_task("task-1") == "https://cdn.example/a.mp4"
    assert len(client.get_calls) == 2


def test_poll_retry_diagnostic_names_task_id(monkeypatch, capsys) -> None:
    client = _StubClient([_Response(429, {"message": "slow down"}), _success()])
    provider = _provider(monkeypatch, client)

    provider._poll_task("task-1")

    captured = capsys.readouterr()
    assert "task-1" in captured.err + captured.out


@pytest.mark.parametrize("status", [401, 404])
def test_poll_terminal_4xx_fails_fast_with_task_id(monkeypatch, status) -> None:
    client = _StubClient([_Response(status, {"message": "denied"})])
    provider = _provider(monkeypatch, client)

    with pytest.raises(SystemExit) as exc_info:
        provider._poll_task("task-1")

    assert "task-1" in str(exc_info.value)
    assert len(client.get_calls) == 1


def test_poll_timeout_names_task_id(monkeypatch) -> None:
    now = [0.0]

    def fake_monotonic() -> float:
        return now[0]

    def fake_sleep(seconds: float) -> None:
        now[0] += seconds or 1.0

    monkeypatch.setattr(
        vidu_module,
        "time",
        SimpleNamespace(monotonic=fake_monotonic, sleep=fake_sleep),
    )
    monkeypatch.setattr(vidu_module, "TASK_TIMEOUT_S", 5.0)
    client = _StubClient(default_get=_Response(200, {"state": "processing"}))
    provider = _provider(monkeypatch, client)
    monkeypatch.setattr(vidu_module, "POLL_INTERVAL_S", 1.0)

    with pytest.raises(SystemExit) as exc_info:
        provider._poll_task("task-1")

    assert "task-1" in str(exc_info.value)
    assert len(client.get_calls) >= 2


def test_create_task_reads_id(monkeypatch) -> None:
    client = _StubClient(post_response=_Response(200, {"id": "task-1"}))
    provider = _provider(monkeypatch, client)

    assert provider._create_task({"model": "viduq1"}) == "task-1"
    assert client.post_calls[0][0].endswith("/ent/v2/img2video")


# ---------------------------------------------------------------------------
# Atomic download
# ---------------------------------------------------------------------------


def test_download_writes_final_file(monkeypatch, tmp_path) -> None:
    client = _StubClient(
        stream_response=_StreamResponse(chunks=(b"video-", b"bytes"))
    )
    provider = _provider(monkeypatch, client)
    out_path = tmp_path / "assets" / "ep01_s01.mp4"

    provider._download("https://cdn.example/v.mp4", out_path)

    assert out_path.read_bytes() == b"video-bytes"
    assert [p.name for p in out_path.parent.iterdir()] == ["ep01_s01.mp4"]


def test_download_stream_error_leaves_no_partial_file(monkeypatch, tmp_path) -> None:
    client = _StubClient(
        stream_response=_StreamResponse(
            chunks=(b"truncated-",), error=httpx.ReadError("connection dropped")
        )
    )
    provider = _provider(monkeypatch, client)
    out_path = tmp_path / "assets" / "ep01_s01.mp4"

    with pytest.raises(httpx.ReadError):
        provider._download("https://cdn.example/v.mp4", out_path)

    assert not out_path.exists()
    assert list(out_path.parent.iterdir()) == []
