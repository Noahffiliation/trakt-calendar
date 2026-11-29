"""
Unit tests for TraktAPI Client.
"""

import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests

from trakt_api import TraktAPIError, TraktClient, _write_env_atomic, update_env_file


def test_trakt_client_init_requires_client_id():
    with pytest.raises(ValueError, match="Client ID is required"):
        TraktClient(client_id="")


def test_trakt_client_headers():
    client_pub = TraktClient(client_id="test_id")
    headers = client_pub._get_headers()
    assert headers["trakt-api-key"] == "test_id"
    assert "Authorization" not in headers

    client_auth = TraktClient(client_id="test_id", access_token="test_token")
    headers_auth = client_auth._get_headers()
    assert headers_auth["Authorization"] == "Bearer test_token"


@patch.object(requests.Session, "get")
def test_get_watchlist_public_pagination(mock_get):
    client = TraktClient(client_id="test_id", username="johndoe")

    mock_resp_1 = MagicMock()
    mock_resp_1.status_code = 200
    mock_resp_1.json.return_value = [{"type": "movie", "movie": {"title": "Movie 1"}}]
    mock_resp_1.headers = {"X-Pagination-Page-Count": "2"}

    mock_resp_2 = MagicMock()
    mock_resp_2.status_code = 200
    mock_resp_2.json.return_value = [{"type": "show", "show": {"title": "Show 1"}}]
    mock_resp_2.headers = {"X-Pagination-Page-Count": "2"}

    mock_get.side_effect = [mock_resp_1, mock_resp_2]

    items = client.get_watchlist()
    assert len(items) == 2
    assert items[0]["movie"]["title"] == "Movie 1"
    assert items[1]["show"]["title"] == "Show 1"
    assert mock_get.call_count == 2


@patch.object(requests.Session, "get")
def test_get_watched_shows(mock_get):
    client = TraktClient(client_id="test_id", username="johndoe")

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = [
        {"plays": 10, "show": {"title": "Watched Show", "ids": {"trakt": 999}}}
    ]
    mock_get.return_value = mock_resp

    watched = client.get_watched_shows()
    assert len(watched) == 1
    assert watched[0]["show"]["ids"]["trakt"] == 999
    mock_get.assert_called_once_with(
        "https://api.trakt.tv/users/johndoe/watched/shows",
        headers=client._get_headers(),
        params={"extended": "full,progress", "specials": "true", "page": 1, "limit": 100},
        timeout=30,
    )


@patch.object(requests.Session, "get")
def test_get_hidden_show_ids(mock_get):
    client = TraktClient(client_id="test_id", access_token="test_token")

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = [{"show": {"ids": {"trakt": 555}}}]
    mock_get.return_value = mock_resp

    hidden_ids = client.get_hidden_show_ids()
    assert 555 in hidden_ids


@patch.object(requests.Session, "get")
def test_get_show_seasons_with_episodes(mock_get):
    client = TraktClient(client_id="test_id", username="johndoe")

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = [
        {
            "number": 1,
            "episodes": [
                {
                    "season": 1,
                    "number": 1,
                    "title": "Pilot",
                    "first_aired": "2026-07-20T00:00:00.000Z",
                }
            ],
        }
    ]
    mock_get.return_value = mock_resp

    seasons = client.get_show_seasons_with_episodes(show_id=12345)
    assert len(seasons) == 1
    assert seasons[0]["episodes"][0]["title"] == "Pilot"


@patch.object(requests.Session, "post")
@patch.object(requests.Session, "get")
def test_auto_refresh_on_401(mock_get, mock_post, tmp_path):
    token_file = tmp_path / "refreshed.json"
    client = TraktClient(
        client_id="cid",
        access_token="old_acc",
        client_secret="csecret",
        refresh_token="old_ref",
        refreshed_tokens_file=str(token_file),
    )

    mock_401 = MagicMock()
    mock_401.status_code = 401

    mock_200 = MagicMock()
    mock_200.status_code = 200
    mock_200.json.return_value = [{"type": "movie"}]

    mock_get.side_effect = [mock_401, mock_200]

    mock_token_resp = MagicMock()
    mock_token_resp.status_code = 200
    mock_token_resp.json.return_value = {"access_token": "new_acc", "refresh_token": "new_ref"}
    mock_post.return_value = mock_token_resp

    items = client.get_watchlist()
    assert len(items) == 1
    assert client.access_token == "new_acc"
    assert client.refresh_token == "new_ref"
    mock_post.assert_called_once_with(
        "https://auth.trakt.tv/oauth/token",
        json={
            "refresh_token": "old_ref",
            "client_id": "cid",
            "client_secret": "csecret",
            "redirect_uri": "urn:ietf:wg:oauth:2.0:oob",
            "grant_type": "refresh_token",
        },
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "trakt-api-version": "2",
            "trakt-api-key": "cid",
        },
        timeout=30,
    )


def test_corrupted_cache_fallback(tmp_path):
    corrupted_file = tmp_path / "corrupted_cache.json"
    corrupted_file.write_text("{invalid json content", encoding="utf-8")

    client = TraktClient(client_id="test_id", cache_file=str(corrupted_file))
    assert client._show_cache == {}


def test_atomic_save_cache(tmp_path):
    cache_file = tmp_path / "test_cache.json"
    client = TraktClient(client_id="test_id", cache_file=str(cache_file))
    client._show_cache = {"123": {"timestamp": 123456}}
    client._save_cache()

    assert cache_file.exists()
    assert "123" in cache_file.read_text(encoding="utf-8")


def test_save_refreshed_tokens_to_file(tmp_path):
    token_file = tmp_path / "refreshed.json"
    client = TraktClient(
        client_id="test_id",
        access_token="new_access_123",
        refresh_token="new_refresh_456",
        refreshed_tokens_file=str(token_file),
    )
    client._save_refreshed_tokens()

    assert token_file.exists()
    assert (token_file.stat().st_mode & 0o777) == 0o600
    content = token_file.read_text(encoding="utf-8")
    assert "new_access_123" in content
    assert "new_refresh_456" in content


def test_save_refreshed_tokens_github_output(tmp_path):
    token_file = tmp_path / "refreshed.json"
    github_output_file = tmp_path / "github_output.txt"
    github_output_file.write_text("", encoding="utf-8")

    client = TraktClient(
        client_id="test_id",
        access_token="tok_abc",
        refresh_token="ref_xyz",
        refreshed_tokens_file=str(token_file),
    )

    with patch.dict("os.environ", {"GITHUB_OUTPUT": str(github_output_file)}):
        client._save_refreshed_tokens()

    assert github_output_file.exists()
    output_text = github_output_file.read_text(encoding="utf-8")
    assert "refreshed_access_token=tok_abc" in output_text
    assert "refreshed_refresh_token=ref_xyz" in output_text
    assert "tokens_refreshed=true" in output_text


def test_save_refreshed_tokens_noop_if_empty(tmp_path):
    token_file = tmp_path / "refreshed.json"
    client = TraktClient(
        client_id="test_id",
        access_token=None,
        refresh_token=None,
        refreshed_tokens_file=str(token_file),
    )
    client._save_refreshed_tokens()
    assert not token_file.exists()


def test_is_last_page_helper():
    from trakt_api import _is_last_page

    assert (
        _is_last_page({"X-Pagination-Page-Count": "3"}, page=3, item_count=100, limit=100) is True
    )
    assert (
        _is_last_page({"X-Pagination-Page-Count": "3"}, page=2, item_count=100, limit=100) is False
    )
    assert _is_last_page({}, page=1, item_count=50, limit=100) is True
    assert _is_last_page({}, page=1, item_count=100, limit=100) is False


def test_is_rate_limited_helper():
    from trakt_api import _is_rate_limited

    resp_429 = MagicMock(status_code=429)
    assert _is_rate_limited(resp_429) is True

    resp_cf = MagicMock(status_code=503, text="Error from Cloudflare")
    assert _is_rate_limited(resp_cf) is True

    resp_rl = MagicMock(status_code=500, text="You have been rate limited")
    assert _is_rate_limited(resp_rl) is True

    resp_200 = MagicMock(status_code=200, text="OK")
    assert _is_rate_limited(resp_200) is False

    resp_404 = MagicMock(status_code=404, text="Not Found")
    assert _is_rate_limited(resp_404) is False


def test_get_retry_wait_sec():
    from trakt_api import _get_retry_wait_sec

    resp_retry_after = MagicMock(headers={"Retry-After": "4"})
    assert _get_retry_wait_sec(resp_retry_after, attempt=1) == 5

    resp_no_header = MagicMock(headers={})
    assert _get_retry_wait_sec(resp_no_header, attempt=3) == 6


def test_make_http_request_non_get():
    from trakt_api import _make_http_request

    mock_session = MagicMock()
    _make_http_request(
        "POST", "https://api.trakt.tv/test", headers={}, params=None, session=mock_session
    )
    mock_session.request.assert_called_once_with(
        "POST", "https://api.trakt.tv/test", headers={}, params=None, timeout=30
    )

    # Without session fallback
    with patch("requests.request") as mock_req:
        _make_http_request(
            "DELETE", "https://api.trakt.tv/del", headers={}, params=None, session=None
        )
        mock_req.assert_called_once()


def test_handle_page_error():
    from trakt_api import _handle_page_error

    resp = MagicMock(status_code=500, text="Internal Error")
    with pytest.raises(TraktAPIError):
        _handle_page_error(resp, "https://api.trakt.tv/ep", raise_on_error=True)

    # Should not raise when raise_on_error is False
    _handle_page_error(resp, "https://api.trakt.tv/ep", raise_on_error=False)


def test_save_refreshed_tokens_exceptions(tmp_path):
    client = TraktClient(
        client_id="test_id",
        access_token="tok_1",
        refresh_token="ref_1",
        refreshed_tokens_file=str(tmp_path / "inaccessible" / "file.json"),
    )
    with (
        patch("builtins.open", side_effect=PermissionError("Denied")),
        patch.dict("os.environ", {"GITHUB_OUTPUT": str(tmp_path / "gh_out.txt")}),
        patch("os.path.exists", return_value=True),
    ):
        # Should catch exceptions and log warnings without crashing
        client._save_refreshed_tokens()


def test_try_refresh_token_edge_cases():
    # Missing credentials
    with patch.dict("os.environ", {}, clear=True):
        client_no_secret = TraktClient(client_id="cid", client_secret=None, refresh_token=None)
        assert client_no_secret._try_refresh_token() is False

    # 400 Bad Request response
    client = TraktClient(client_id="cid", client_secret="csec", refresh_token="rtok")
    mock_fail_resp = MagicMock(status_code=400, text="Invalid Grant")
    with patch.object(client.session, "post", return_value=mock_fail_resp):
        assert client._try_refresh_token() is False
        assert client._refresh_failed is True

    # 200 OK with incomplete payload keeps existing credentials
    client_incomplete = TraktClient(
        client_id="cid",
        access_token="orig_acc",
        client_secret="csec",
        refresh_token="orig_ref",
    )
    mock_incomplete_resp = MagicMock(status_code=200)
    mock_incomplete_resp.json.return_value = {"access_token": "only_acc"}
    with patch.object(client_incomplete.session, "post", return_value=mock_incomplete_resp):
        assert client_incomplete._try_refresh_token() is False
        assert client_incomplete._refresh_failed is True
        assert client_incomplete.access_token == "orig_acc"
        assert client_incomplete.refresh_token == "orig_ref"

    # Exception during request
    client_exc = TraktClient(client_id="cid", client_secret="csec", refresh_token="rtok")
    with patch.object(
        client_exc.session, "post", side_effect=requests.RequestException("Connection error")
    ):
        assert client_exc._try_refresh_token() is False
        assert client_exc._refresh_failed is True


def test_save_cache_exception(tmp_path):
    client = TraktClient(client_id="test_id", cache_file=str(tmp_path / "cache.json"))
    with patch("builtins.open", side_effect=OSError("Disk write error")):
        client._save_cache()


def test_request_with_retry_rate_limit():
    client = TraktClient(client_id="test_id")
    mock_429 = MagicMock(status_code=429, headers={"Retry-After": "1"})
    mock_200 = MagicMock(status_code=200)

    with (
        patch.object(client.session, "get", side_effect=[mock_429, mock_200]),
        patch("time.sleep") as mock_sleep,
    ):
        resp = client._request_with_retry("GET", "https://api.trakt.tv/test", max_retries=2)
        assert resp.status_code == 200
        mock_sleep.assert_called_once_with(2)


def test_get_user_endpoint_no_auth():
    client = TraktClient(client_id="test_id", access_token=None, username=None)
    with pytest.raises(ValueError, match="Either access_token or username must be provided"):
        client._get_user_endpoint("sync/watchlist", "watchlist")


def test_fetch_paginated_list_non_list_response():
    client = TraktClient(client_id="test_id", username="johndoe")
    mock_resp = MagicMock(status_code=200)
    mock_resp.json.return_value = {"error": "Not a list"}
    mock_resp.headers = {}

    with patch.object(client.session, "get", return_value=mock_resp):
        items = client._fetch_paginated_list("https://api.trakt.tv/test")
        assert items == []


def test_get_hidden_show_ids_edge_cases():
    # No access token
    client_no_token = TraktClient(client_id="test_id", access_token=None)
    assert client_no_token.get_hidden_show_ids() == set()

    # Exception during section request
    client_auth = TraktClient(client_id="test_id", access_token="atok")
    with patch.object(client_auth.session, "get", side_effect=Exception("Network failure")):
        hidden = client_auth.get_hidden_show_ids()
        assert hidden == set()

    # Non-list JSON payload returns empty set
    mock_non_list = MagicMock(status_code=200)
    mock_non_list.json.return_value = {"unexpected": "dict"}
    with patch.object(client_auth.session, "get", return_value=mock_non_list):
        assert client_auth.get_hidden_show_ids() == set()

    # Stops iterating hidden sections once 401 refresh has failed
    client_401 = TraktClient(
        client_id="test_id",
        access_token="bad_acc",
        client_secret="csec",
        refresh_token="bad_ref",
    )
    mock_401 = MagicMock(status_code=401, text="Unauthorized")
    mock_400 = MagicMock(
        status_code=400,
        text='{"error":"invalid_grant","error_description":"invalid refresh token"}',
    )
    with (
        patch.object(client_401.session, "get", return_value=mock_401) as mock_get,
        patch.object(client_401.session, "post", return_value=mock_400) as mock_post,
    ):
        hidden = client_401.get_hidden_show_ids()
        assert hidden == set()
        assert mock_get.call_count == 1
        assert mock_post.call_count == 1


def test_get_show_seasons_with_episodes_caching_and_errors(tmp_path):
    cache_file = tmp_path / "seasons_cache.json"
    client = TraktClient(client_id="test_id", username="johndoe", cache_file=str(cache_file))

    # Pre-populate cache
    import time

    client._show_cache = {
        "100": {"timestamp": time.time(), "seasons": [{"number": 1, "episodes": []}]},
        "200": {
            "timestamp": time.time() - (25 * 3600),  # Expired for active show
            "seasons": [{"number": 1, "episodes": []}],
        },
    }

    # 1. Cache hit within TTL
    seasons_100 = client.get_show_seasons_with_episodes(100, show_status="returning series")
    assert len(seasons_100) == 1

    # 2. Cache hit for ended show despite expired timestamp
    seasons_200_ended = client.get_show_seasons_with_episodes(200, show_status="ended")
    assert len(seasons_200_ended) == 1

    # 3. 404 Not Found response
    mock_404 = MagicMock(status_code=404, text="Not Found")
    with patch.object(client.session, "get", return_value=mock_404), patch("time.sleep"):
        seasons_404 = client.get_show_seasons_with_episodes(999, show_status="returning series")
        assert seasons_404 == []


def test_request_with_retry_exhausted_retries():
    client = TraktClient(client_id="test_id")
    mock_429 = MagicMock(status_code=429, headers={})
    with patch.object(client.session, "get", return_value=mock_429), patch("time.sleep"):
        resp = client._request_with_retry("GET", "https://api.trakt.tv/exhaust", max_retries=2)
        assert resp.status_code == 429


def test_request_with_retry_zero_retries():
    client = TraktClient(client_id="test_id")
    mock_200 = MagicMock(status_code=200)
    with patch.object(client.session, "get", return_value=mock_200):
        resp = client._request_with_retry("GET", "https://api.trakt.tv/test", max_retries=0)
        assert resp.status_code == 200


def test_fetch_paginated_list_error_no_raise():
    client = TraktClient(client_id="test_id", username="johndoe")
    mock_500 = MagicMock(status_code=500, text="Server error")
    with patch.object(client.session, "get", return_value=mock_500):
        items = client._fetch_paginated_list("https://api.trakt.tv/test", raise_on_error=False)
        assert items == []


def test_get_show_seasons_with_episodes_error():
    client = TraktClient(client_id="test_id", username="johndoe")
    mock_500 = MagicMock(status_code=500, text="Server Error")
    with (
        patch.object(client.session, "get", return_value=mock_500),
        patch("time.sleep"),
        pytest.raises(TraktAPIError),
    ):
        client.get_show_seasons_with_episodes(888, show_status="returning series")


def test_get_show_seasons_with_episodes_live_fetch(tmp_path):
    cache_file = tmp_path / "new_cache.json"
    client = TraktClient(client_id="test_id", username="johndoe", cache_file=str(cache_file))

    mock_200 = MagicMock(status_code=200)
    mock_200.json.return_value = [{"number": 1, "episodes": [{"title": "Fresh Ep"}]}]

    with patch.object(client.session, "get", return_value=mock_200), patch("time.sleep"):
        seasons = client.get_show_seasons_with_episodes(12345, show_status="returning series")
        assert len(seasons) == 1
        assert seasons[0]["episodes"][0]["title"] == "Fresh Ep"
        assert "12345" in client._show_cache


def test_update_env_file_existing(tmp_path):
    env_path = tmp_path / ".env"
    env_path.write_text(
        "# Header comment\n"
        "EXISTING_KEY=old_value\n"
        "TRAKT_ACCESS_TOKEN=old_acc\n"
        "TRAKT_REFRESH_TOKEN=old_ref\n"
        "# Footer comment\n",
        encoding="utf-8",
    )

    success = update_env_file(
        env_path,
        {"TRAKT_ACCESS_TOKEN": "new_acc_val", "TRAKT_REFRESH_TOKEN": "new_ref_val"},
    )
    assert success is True

    content = env_path.read_text(encoding="utf-8")
    assert "# Header comment\n" in content
    assert "EXISTING_KEY=old_value\n" in content
    assert "TRAKT_ACCESS_TOKEN=new_acc_val\n" in content
    assert "TRAKT_REFRESH_TOKEN=new_ref_val\n" in content
    assert "# Footer comment\n" in content


def test_update_env_file_append_and_create(tmp_path):
    env_path = tmp_path / ".env"
    # When file does not exist and create_if_missing is False
    assert update_env_file(env_path, {"KEY": "val"}, create_if_missing=False) is False

    # When file does not exist and create_if_missing is True
    assert update_env_file(env_path, {"KEY1": "val1"}, create_if_missing=True) is True
    content = env_path.read_text(encoding="utf-8")
    assert "KEY1=val1\n" in content

    # Append new key to existing file without trailing newline
    env_path.write_text("FOO=bar", encoding="utf-8")
    assert update_env_file(env_path, {"BAZ": "qux"}) is True
    content = env_path.read_text(encoding="utf-8")
    assert "FOO=bar\n" in content
    assert "BAZ=qux\n" in content


def test_save_refreshed_tokens_updates_env_file(tmp_path):
    env_path = tmp_path / ".env"
    env_path.write_text(
        "TRAKT_ACCESS_TOKEN=initial_acc\nTRAKT_REFRESH_TOKEN=initial_ref\n", encoding="utf-8"
    )
    token_file = tmp_path / "refreshed.json"

    client = TraktClient(
        client_id="cid",
        access_token="updated_acc",
        refresh_token="updated_ref",
        refreshed_tokens_file=str(token_file),
        env_file=str(env_path),
    )
    client._save_refreshed_tokens()

    env_content = env_path.read_text(encoding="utf-8")
    assert "TRAKT_ACCESS_TOKEN=updated_acc\n" in env_content
    assert "TRAKT_REFRESH_TOKEN=updated_ref\n" in env_content


def test_refresh_failed_circuit_breaker(tmp_path):
    token_file = tmp_path / "refreshed.json"
    client = TraktClient(
        client_id="cid",
        access_token="bad_acc",
        client_secret="secret",
        refresh_token="bad_ref",
        refreshed_tokens_file=str(token_file),
    )

    mock_401 = MagicMock(status_code=401, text="Unauthorized")
    mock_400 = MagicMock(
        status_code=400,
        text='{"error_description":"session not found","error":"invalid_grant"}',
    )

    with (
        patch.object(client.session, "get", return_value=mock_401),
        patch.object(client.session, "post", return_value=mock_400) as mock_post,
    ):
        # First call gets 401, triggers _try_refresh_token, which returns 400 (fails)
        resp1 = client._request_with_retry("GET", "https://api.trakt.tv/users/hidden/dropped")
        assert resp1.status_code == 401
        assert client._refresh_failed is True
        assert mock_post.call_count == 1

        # Second call also gets 401, but circuit breaker is active (_refresh_failed is True)
        # It must NOT call post again to try refreshing
        resp2 = client._request_with_retry("GET", "https://api.trakt.tv/sync/watchlist")
        assert resp2.status_code == 401
        assert mock_post.call_count == 1  # Not incremented!


def test_update_env_file_permissions(tmp_path):
    env_path = tmp_path / ".env"
    # When creating a new file, it should have 0o600 permissions
    assert update_env_file(env_path, {"SECRET_KEY": "val"}, create_if_missing=True) is True
    assert (env_path.stat().st_mode & 0o777) == 0o600

    # When updating an existing file, existing mode is preserved
    env_path.chmod(0o640)
    assert update_env_file(env_path, {"SECRET_KEY": "val2"}) is True
    assert (env_path.stat().st_mode & 0o777) == 0o640


def test_write_env_atomic_oserror_handling(tmp_path, monkeypatch):
    env_path = tmp_path / ".env"
    env_path.write_text("KEY=val\n", encoding="utf-8")

    original_stat = Path.stat

    # Simulate path.stat() raising OSError for env_path
    def mock_stat(self, *args, **kwargs):
        if str(self) == str(env_path):
            raise OSError("stat failed")
        return original_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", mock_stat)
    _write_env_atomic(env_path, ["KEY=new\n"])
    assert env_path.read_text(encoding="utf-8") == "KEY=new\n"

    other_path = tmp_path / "other"
    other_path.touch()
    assert other_path.stat() is not None

    monkeypatch.undo()

    # Simulate os.chmod() raising OSError
    def mock_chmod(path, mode):
        raise OSError("chmod failed")

    monkeypatch.setattr(os, "chmod", mock_chmod)
    _write_env_atomic(env_path, ["KEY=chmod_fail\n"])
    assert env_path.read_text(encoding="utf-8") == "KEY=chmod_fail\n"


def test_get_movie_releases_caching_and_errors(tmp_path):
    import time

    cache_file = tmp_path / "movie_releases_cache.json"
    client = TraktClient(client_id="test_id", username="johndoe", cache_file=str(cache_file))

    client._show_cache = {
        "movie_releases_100_us": {
            "timestamp": time.time(),
            "releases": [{"release_date": "2026-10-01", "release_type": "digital"}],
        },
        "movie_releases_200_us": {
            "timestamp": time.time() - (25 * 3600),
            "releases": [{"release_date": "2026-09-01", "release_type": "digital"}],
        },
    }

    # 1. Cache hit within TTL
    releases_100 = client.get_movie_releases(100, country="us")
    assert len(releases_100) == 1
    assert releases_100[0]["release_type"] == "digital"

    # 2. Live fetch after TTL expiration (and without country parameter)
    mock_200 = MagicMock(status_code=200)
    mock_200.json.return_value = [
        {"release_date": "2026-11-15", "release_type": "digital", "note": "Netflix"}
    ]
    with patch.object(client.session, "get", return_value=mock_200), patch("time.sleep"):
        releases_200 = client.get_movie_releases(200, country="")
        assert len(releases_200) == 1
        assert releases_200[0]["note"] == "Netflix"
        assert "movie_releases_200" in client._show_cache

    # 3. Non-list JSON response fallback
    mock_non_list = MagicMock(status_code=200)
    mock_non_list.json.return_value = {"unexpected": "dict"}
    with patch.object(client.session, "get", return_value=mock_non_list), patch("time.sleep"):
        releases_non_list = client.get_movie_releases(300, country="us")
        assert releases_non_list == []

    # 4. 404 Not Found response
    mock_404 = MagicMock(status_code=404, text="Not Found")
    with patch.object(client.session, "get", return_value=mock_404), patch("time.sleep"):
        assert client.get_movie_releases(404, country="us") == []

    # 5. 500 Server Error response
    mock_500 = MagicMock(status_code=500, text="Server Error")
    with (
        patch.object(client.session, "get", return_value=mock_500),
        patch("time.sleep"),
        pytest.raises(TraktAPIError),
    ):
        client.get_movie_releases(500, country="us")


@patch.object(requests.Session, "get")
def test_get_watched_movies(mock_get):
    client = TraktClient(client_id="test_id", username="johndoe")

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = [
        {"plays": 1, "movie": {"title": "Watched Movie", "ids": {"trakt": 777}}}
    ]
    mock_get.return_value = mock_resp

    watched = client.get_watched_movies()
    assert len(watched) == 1
    assert watched[0]["movie"]["ids"]["trakt"] == 777


def test_build_refresh_token_payload_options():
    from trakt_api import build_refresh_token_payload

    with patch.dict("os.environ", {}, clear=True):
        payload = build_refresh_token_payload(client_id="cid", refresh_token="rtok")
        assert payload == {
            "refresh_token": "rtok",
            "client_id": "cid",
            "redirect_uri": "urn:ietf:wg:oauth:2.0:oob",
            "grant_type": "refresh_token",
        }

    with patch.dict("os.environ", {"TRAKT_REDIRECT_URI": "http://localhost:8080/callback"}):
        payload_env = build_refresh_token_payload(
            client_id="cid", refresh_token="rtok", client_secret="sec"
        )
        assert payload_env["redirect_uri"] == "http://localhost:8080/callback"
        assert payload_env["client_secret"] == "sec"


def test_try_refresh_token_without_client_secret_and_custom_auth_url(tmp_path):
    token_file = tmp_path / "refreshed.json"
    mock_resp = MagicMock(status_code=200)
    mock_resp.json.return_value = {"access_token": "acc2", "refresh_token": "ref2"}

    with patch.dict(
        "os.environ",
        {"TRAKT_AUTH_URL": "https://custom.auth.trakt.tv/"},
        clear=True,
    ):
        client = TraktClient(
            client_id="cid",
            access_token="acc1",
            refresh_token="ref1",
            refreshed_tokens_file=str(token_file),
            env_file="",
        )
        with patch.object(client.session, "post", return_value=mock_resp) as mock_post:
            assert client._try_refresh_token() is True

    mock_post.assert_called_once_with(
        "https://custom.auth.trakt.tv/oauth/token",
        json={
            "refresh_token": "ref1",
            "client_id": "cid",
            "redirect_uri": "urn:ietf:wg:oauth:2.0:oob",
            "grant_type": "refresh_token",
        },
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "trakt-api-version": "2",
            "trakt-api-key": "cid",
        },
        timeout=30,
    )
    assert client.access_token == "acc2"
    assert client.refresh_token == "ref2"
