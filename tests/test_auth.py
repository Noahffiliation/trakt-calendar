"""
Unit tests for auth.py authentication flow.
"""

from unittest.mock import MagicMock, patch

import pytest

import auth


def test_auth_main_missing_credentials():
    with (
        patch.dict("os.environ", {}, clear=True),
        patch("builtins.input", side_effect=["", ""]),
        pytest.raises(SystemExit) as exc_info,
    ):
        auth.main([])
    assert exc_info.value.code == 1


def test_auth_main_device_code_failure():
    mock_response = MagicMock()
    mock_response.status_code = 400
    mock_response.text = "Bad Request"

    with (
        patch.dict("os.environ", {"TRAKT_CLIENT_ID": "cid", "TRAKT_CLIENT_SECRET": "csecret"}),
        patch("requests.post", return_value=mock_response),
        pytest.raises(SystemExit) as exc_info,
    ):
        auth.main([])
    assert exc_info.value.code == 1


def test_auth_main_success(capsys):
    device_code_resp = MagicMock()
    device_code_resp.status_code = 200
    device_code_resp.json.return_value = {
        "device_code": "dcode",
        "user_code": "ucode",
        "verification_url": "https://trakt.tv/activate",
        "expires_in": 600,
    }

    token_resp = MagicMock()
    token_resp.status_code = 200
    token_resp.json.return_value = {"access_token": "acc_tok", "refresh_token": "ref_tok"}

    with (
        patch.dict("os.environ", {"TRAKT_CLIENT_ID": "cid", "TRAKT_CLIENT_SECRET": "csecret"}),
        patch("requests.post", side_effect=[device_code_resp, token_resp]),
        patch("builtins.input", return_value=""),
    ):
        auth.main([])

    captured = capsys.readouterr().out
    assert "TRAKT_ACCESS_TOKEN=acc_tok" in captured
    assert "TRAKT_REFRESH_TOKEN=ref_tok" in captured


def test_auth_main_token_failure(capsys):
    device_code_resp = MagicMock()
    device_code_resp.status_code = 200
    device_code_resp.json.return_value = {
        "device_code": "dcode",
        "user_code": "ucode",
        "verification_url": "https://trakt.tv/activate",
        "expires_in": 600,
    }

    token_resp = MagicMock()
    token_resp.status_code = 400
    token_resp.text = "Denied"

    with (
        patch.dict("os.environ", {"TRAKT_CLIENT_ID": "cid", "TRAKT_CLIENT_SECRET": "csecret"}),
        patch("requests.post", side_effect=[device_code_resp, token_resp]),
        patch("builtins.input", return_value=""),
    ):
        auth.main([])

    captured = capsys.readouterr().out
    assert "Failed to obtain access token" in captured


def test_refresh_oauth_token_success():
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"access_token": "new_acc", "refresh_token": "new_ref"}

    with patch("requests.post", return_value=mock_resp) as mock_post:
        res = auth.refresh_oauth_token("cid", "csecret", "reftok")
        assert res == {"access_token": "new_acc", "refresh_token": "new_ref"}
        mock_post.assert_called_once_with(
            "https://auth.trakt.tv/oauth/token",
            json={
                "refresh_token": "reftok",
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


def test_refresh_oauth_token_failure(capsys):
    mock_resp = MagicMock()
    mock_resp.status_code = 401
    mock_resp.text = "Unauthorized"

    with patch("requests.post", return_value=mock_resp):
        res = auth.refresh_oauth_token("cid", "csecret", "reftok")
        assert res is None
        captured = capsys.readouterr().out
        assert "Failed to refresh token: 401" in captured


def test_auth_main_refresh_flag_success(capsys):
    mock_token_data = {"access_token": "refreshed_acc", "refresh_token": "refreshed_ref"}
    with (
        patch.dict(
            "os.environ",
            {
                "TRAKT_CLIENT_ID": "cid",
                "TRAKT_CLIENT_SECRET": "csecret",
                "TRAKT_REFRESH_TOKEN": "rtok",
            },
        ),
        patch("sys.argv", ["auth.py", "--refresh"]),
        patch("auth.refresh_oauth_token", return_value=mock_token_data),
    ):
        auth.main()

    captured = capsys.readouterr().out
    assert "Token refresh successful!" in captured
    assert "Update your .env file or environment variables" in captured


def test_auth_main_refresh_missing_refresh_token():
    with (
        patch.dict(
            "os.environ", {"TRAKT_CLIENT_ID": "cid", "TRAKT_CLIENT_SECRET": "csecret"}, clear=True
        ),
        patch("builtins.input", return_value=""),
        pytest.raises(SystemExit) as exc_info,
    ):
        auth.main(["--refresh"])
    assert exc_info.value.code == 1


def test_auth_main_refresh_failure():
    with (
        patch.dict(
            "os.environ",
            {
                "TRAKT_CLIENT_ID": "cid",
                "TRAKT_CLIENT_SECRET": "csecret",
                "TRAKT_REFRESH_TOKEN": "rtok",
            },
        ),
        patch("auth.refresh_oauth_token", return_value=None),
        pytest.raises(SystemExit) as exc_info,
    ):
        auth.main(["--refresh"])
    assert exc_info.value.code == 1


def test_auth_dunder_main():
    import runpy

    with (
        patch.dict("os.environ", {}, clear=True),
        patch("dotenv.load_dotenv"),
        patch("builtins.input", side_effect=["", ""]),
        pytest.raises(SystemExit),
    ):
        runpy.run_path("auth.py", run_name="__main__")


def test_auth_main_success_updates_env_file(tmp_path, capsys):
    env_file = tmp_path / ".env"
    device_code_resp = MagicMock()
    device_code_resp.status_code = 200
    device_code_resp.json.return_value = {
        "device_code": "dcode",
        "user_code": "ucode",
        "verification_url": "https://trakt.tv/activate",
        "expires_in": 600,
    }

    token_resp = MagicMock()
    token_resp.status_code = 200
    token_resp.json.return_value = {"access_token": "acc_tok_999", "refresh_token": "ref_tok_888"}

    with (
        patch.dict(
            "os.environ",
            {
                "TRAKT_CLIENT_ID": "cid",
                "TRAKT_CLIENT_SECRET": "csecret",
                "ENV_FILE": str(env_file),
            },
        ),
        patch("requests.post", side_effect=[device_code_resp, token_resp]),
        patch("builtins.input", return_value=""),
    ):
        auth.main([])

    captured = capsys.readouterr().out
    assert "Automatically updated" in captured
    env_content = env_file.read_text(encoding="utf-8")
    assert "TRAKT_ACCESS_TOKEN=acc_tok_999\n" in env_content
    assert "TRAKT_REFRESH_TOKEN=ref_tok_888\n" in env_content


def test_auth_main_refresh_updates_env_file(tmp_path, capsys):
    env_file = tmp_path / ".env"
    env_file.write_text("TRAKT_ACCESS_TOKEN=old\nTRAKT_REFRESH_TOKEN=old\n", encoding="utf-8")
    mock_token_data = {"access_token": "new_ref_acc", "refresh_token": "new_ref_tok"}

    with (
        patch.dict(
            "os.environ",
            {
                "TRAKT_CLIENT_ID": "cid",
                "TRAKT_CLIENT_SECRET": "csecret",
                "TRAKT_REFRESH_TOKEN": "rtok",
                "ENV_FILE": str(env_file),
            },
        ),
        patch("auth.refresh_oauth_token", return_value=mock_token_data),
    ):
        auth.main(["--refresh"])

    captured = capsys.readouterr().out
    assert "Automatically updated" in captured
    env_content = env_file.read_text(encoding="utf-8")
    assert "TRAKT_ACCESS_TOKEN=new_ref_acc\n" in env_content
    assert "TRAKT_REFRESH_TOKEN=new_ref_tok\n" in env_content


def test_save_tokens_to_env_removes_stale_refreshed_tokens_file(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("TRAKT_ACCESS_TOKEN=old\nTRAKT_REFRESH_TOKEN=old\n", encoding="utf-8")
    stale_tokens = tmp_path / ".trakt_refreshed_tokens.json"
    stale_tokens.write_text(
        '{"access_token": "stale_acc", "refresh_token": "stale_ref"}', encoding="utf-8"
    )

    with patch.dict("os.environ", {"ENV_FILE": str(env_file)}):
        auth._save_tokens_to_env("fresh_acc", "fresh_ref")

    assert not stale_tokens.exists()
    env_content = env_file.read_text(encoding="utf-8")
    assert "TRAKT_ACCESS_TOKEN=fresh_acc\n" in env_content
    assert "TRAKT_REFRESH_TOKEN=fresh_ref\n" in env_content


def test_save_tokens_to_env_keeps_refreshed_file_on_write_error(tmp_path, capsys):
    env_file = tmp_path / ".env"
    stale_tokens = tmp_path / ".trakt_refreshed_tokens.json"
    stale_tokens.write_text('{"access_token": "a", "refresh_token": "r"}', encoding="utf-8")

    with (
        patch.dict("os.environ", {"ENV_FILE": str(env_file)}),
        patch("auth.update_env_file", side_effect=OSError("disk full")),
    ):
        auth._save_tokens_to_env("fresh_acc", "fresh_ref")

    assert stale_tokens.exists()
    assert "Could not automatically update" in capsys.readouterr().out


def test_auth_device_flow_uses_auth_host(capsys):
    device_code_resp = MagicMock()
    device_code_resp.status_code = 200
    device_code_resp.json.return_value = {
        "device_code": "dcode",
        "user_code": "ucode",
        "verification_url": "https://auth.trakt.tv/activate",
        "expires_in": 600,
    }

    token_resp = MagicMock()
    token_resp.status_code = 200
    token_resp.json.return_value = {"access_token": "acc_tok", "refresh_token": "ref_tok"}

    with (
        patch.dict("os.environ", {"TRAKT_CLIENT_ID": "cid", "TRAKT_CLIENT_SECRET": "csecret"}),
        patch("requests.post", side_effect=[device_code_resp, token_resp]) as mock_post,
        patch("builtins.input", return_value=""),
    ):
        auth.main([])

    assert mock_post.call_count == 2
    assert mock_post.call_args_list[0].args[0] == "https://auth.trakt.tv/oauth/device/code"
    assert mock_post.call_args_list[1].args[0] == "https://auth.trakt.tv/oauth/device/token"
    assert "https://auth.trakt.tv/activate" in capsys.readouterr().out


def test_auth_incomplete_token_responses(tmp_path, capsys):
    env_file = tmp_path / ".env"
    env_file.write_text("TRAKT_ACCESS_TOKEN=keep_acc\nTRAKT_REFRESH_TOKEN=keep_ref\n")

    # Incomplete refresh response exits with code 1 and keeps existing .env
    with (
        patch.dict(
            "os.environ",
            {
                "TRAKT_CLIENT_ID": "cid",
                "TRAKT_CLIENT_SECRET": "csecret",
                "TRAKT_REFRESH_TOKEN": "rtok",
                "ENV_FILE": str(env_file),
            },
        ),
        patch("auth.refresh_oauth_token", return_value={"access_token": "only_acc"}),
        pytest.raises(SystemExit) as exc_info,
    ):
        auth.main(["--refresh"])
    assert exc_info.value.code == 1
    assert "incomplete response" in capsys.readouterr().out
    assert "TRAKT_ACCESS_TOKEN=keep_acc\n" in env_file.read_text(encoding="utf-8")

    # Incomplete device token response keeps existing .env
    token_resp = MagicMock()
    token_resp.status_code = 200
    token_resp.json.return_value = {"access_token": "only_acc"}
    with (
        patch.dict("os.environ", {"ENV_FILE": str(env_file)}),
        patch("requests.post", return_value=token_resp),
    ):
        auth._exchange_device_token("cid", "csecret", "dcode")
    assert "incomplete token response" in capsys.readouterr().out
    assert "TRAKT_ACCESS_TOKEN=keep_acc\n" in env_file.read_text(encoding="utf-8")
