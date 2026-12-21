import http.client
import json
from unittest.mock import MagicMock, patch

import pytest

from sonarr_client import SonarrClient, SonarrError


@pytest.fixture
def client():
    return SonarrClient("https://example.com", "my-api-key")


@pytest.fixture
def https_conn():
    """The connection the client opens, answering 200 with an empty JSON list by default"""
    with patch("http.client.HTTPSConnection") as mock_connection:
        conn = mock_connection.return_value
        conn.getresponse.return_value = MagicMock(status=200, **{"read.return_value": b"[]"})
        conn.connection_class = mock_connection
        yield conn


@pytest.fixture
def no_retry_wait(monkeypatch):
    monkeypatch.setattr(SonarrClient.call_endpoint.retry, "sleep", lambda _: None)


def test_no_double_slash_in_path(https_conn):
    SonarrClient("https://example.com/", "my-api-key").call_endpoint("GET", "/series")

    method, path = https_conn.request.call_args[0]
    assert method == "GET"
    assert path == "/api/v3/series"


def test_call_endpoint_success(https_conn, client):
    https_conn.getresponse.return_value.read.return_value = b'[{"id": 1}]'

    result = client.call_endpoint("GET", "/episodes")

    https_conn.connection_class.assert_called_once_with("example.com", timeout=SonarrClient.TIMEOUT_SECONDS)
    assert https_conn.request.call_args.kwargs["headers"] == {"X-Api-Key": "my-api-key", "Content-Type": "application/json"}
    assert result == [{"id": 1}]
    https_conn.close.assert_called_once_with()


def test_call_endpoint_empty_response_returns_none(https_conn, client):
    https_conn.getresponse.return_value.read.return_value = b""

    assert client.call_endpoint("PUT", "/episode/monitor") is None


@pytest.mark.parametrize("base_url, connection_class, host, path", [
    ("http://192.168.1.1:8989", "HTTPConnection", "192.168.1.1:8989", "/api/v3/series"),
    ("https://sonarr.example.com", "HTTPSConnection", "sonarr.example.com", "/api/v3/series"),
    ("http://localhost:8989/sonarr", "HTTPConnection", "localhost:8989", "/sonarr/api/v3/series"),
])
def test_call_endpoint_connection_for_scheme(base_url, connection_class, host, path):
    with patch(f"http.client.{connection_class}") as mock_connection:
        mock_conn = mock_connection.return_value
        mock_conn.getresponse.return_value = MagicMock(status=200, **{"read.return_value": b"[]"})

        SonarrClient(base_url, "my-api-key").call_endpoint("GET", "/series")

    mock_connection.assert_called_once_with(host, timeout=SonarrClient.TIMEOUT_SECONDS)
    assert mock_conn.request.call_args[0][1] == path


def test_call_endpoint_sends_params_and_json_body(https_conn, client):
    client.call_endpoint("put", "/episode/monitor", params={"seriesId": 10},
                         json_data={"episodeIds": [101, 102], "monitored": True})

    (method, path), kwargs = https_conn.request.call_args
    assert method == "PUT"
    # The API key goes in a header, never in the URL
    assert path == "/api/v3/episode/monitor?seriesId=10"
    assert json.loads(kwargs["body"]) == {"episodeIds": [101, 102], "monitored": True}


def test_call_endpoint_without_json_sends_no_body(https_conn, client):
    client.call_endpoint("GET", "/series")

    assert https_conn.request.call_args.kwargs["body"] is None


def test_call_endpoint_does_not_modify_callers_params(https_conn, client):
    params = {"seriesId": 10}

    client.call_endpoint("GET", "/episode", params=params)

    assert params == {"seriesId": 10}


@pytest.mark.parametrize("failure, expected_error, expected_attempts", [
    (MagicMock(status=404, **{"read.return_value": b"not found"}), SonarrError, 1),
    (MagicMock(status=401, **{"read.return_value": b"unauthorized"}), SonarrError, 1),
    (MagicMock(status=503, **{"read.return_value": b"unavailable"}), SonarrError, 5),
    (TimeoutError("timed out"), TimeoutError, 5),
    (ConnectionRefusedError("refused"), ConnectionRefusedError, 5),
    (http.client.BadStatusLine("garbage"), http.client.BadStatusLine, 5),
])
def test_call_endpoint_retries_only_temporary_failures(https_conn, client, no_retry_wait, failure, expected_error, expected_attempts):
    if isinstance(failure, Exception):
        https_conn.getresponse.side_effect = failure
    else:
        https_conn.getresponse.return_value = failure

    with pytest.raises(expected_error):
        client.call_endpoint("GET", "/series")

    assert https_conn.request.call_count == expected_attempts
    # The connection is closed after every attempt, failed or not
    assert https_conn.close.call_count == expected_attempts


def test_call_endpoint_error_message(https_conn, client):
    https_conn.getresponse.return_value = MagicMock(status=404, **{"read.return_value": b"not found"})

    with pytest.raises(SonarrError) as excinfo:
        client.call_endpoint("POST", "/fail-endpoint")

    assert excinfo.value.status == 404
    assert "API call failed with status: 404" in str(excinfo.value)


def test_call_endpoint_recovers_after_temporary_failure(https_conn, client, no_retry_wait):
    https_conn.getresponse.side_effect = [
        MagicMock(status=503, **{"read.return_value": b""}),
        MagicMock(status=200, **{"read.return_value": b'{"ok": true}'}),
    ]

    assert client.call_endpoint("GET", "/system/status") == {"ok": True}
