"""Unit tests for token_utils module."""

import os
import tempfile
from pathlib import Path
from unittest.mock import Mock, patch, MagicMock

import pytest

from garmin_mcp.token_utils import (
    get_token_path,
    get_token_base64_path,
    resolve_token_path,
    token_exists,
    validate_tokens,
    remove_tokens,
    get_token_info,
)


class TestGetTokenPath:
    """Tests for get_token_path function."""

    def test_default_path(self):
        """Test that default path is returned when env var not set."""
        with patch.dict(os.environ, {}, clear=False):
            # Remove GARMINTOKENS if set
            os.environ.pop("GARMINTOKENS", None)
            assert Path(get_token_path()) == Path.home() / ".garminconnect"

    def test_env_var_path(self):
        """Test that environment variable path is used when set."""
        with patch.dict(os.environ, {"GARMINTOKENS": "/custom/path"}):
            assert get_token_path() == "/custom/path"

    def test_env_var_home_placeholder_is_resolved(self, monkeypatch, tmp_path):
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        monkeypatch.setenv("GARMINTOKENS", "${HOME}/.garminconnect")

        assert Path(get_token_path()) == tmp_path / ".garminconnect"


class TestResolveTokenPath:
    """Tests for token paths passed to the MCP server process."""

    def test_expands_home_placeholder(self, monkeypatch, tmp_path):
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))

        assert Path(resolve_token_path("${HOME}/.garminconnect")) == (
            tmp_path / ".garminconnect"
        )

    def test_expands_tilde_default(self, monkeypatch, tmp_path):
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))

        assert Path(resolve_token_path("~/.garminconnect")) == (
            tmp_path / ".garminconnect"
        )

    def test_expands_home_placeholder_when_home_is_unset(self, monkeypatch):
        monkeypatch.delenv("HOME", raising=False)
        expected_home = Path(os.path.expanduser("~"))

        assert Path(resolve_token_path("${HOME}/.garminconnect")) == (
            expected_home / ".garminconnect"
        )

    def test_absolute_path_is_unchanged(self, tmp_path):
        absolute_path = tmp_path / ".garminconnect"

        assert resolve_token_path(str(absolute_path)) == str(absolute_path)


class TestGetTokenBase64Path:
    """Tests for get_token_base64_path function."""

    def test_default_path(self):
        """Test that default path is returned when env var not set."""
        with patch.dict(os.environ, {}, clear=False):
            # Remove GARMINTOKENS_BASE64 if set
            os.environ.pop("GARMINTOKENS_BASE64", None)
            assert (
                Path(get_token_base64_path())
                == Path.home() / ".garminconnect_base64"
            )

    def test_env_var_path(self):
        """Test that environment variable path is used when set."""
        with patch.dict(os.environ, {"GARMINTOKENS_BASE64": "/custom/path.b64"}):
            assert get_token_base64_path() == "/custom/path.b64"

    def test_env_var_home_placeholder_is_resolved(self, monkeypatch, tmp_path):
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        monkeypatch.setenv(
            "GARMINTOKENS_BASE64", "${HOME}/.garminconnect_base64"
        )

        assert Path(get_token_base64_path()) == (
            tmp_path / ".garminconnect_base64"
        )


class TestTokenExists:
    """Tests for token_exists function."""

    def test_token_directory_exists(self):
        """Test that existing token directory is detected."""
        with tempfile.TemporaryDirectory() as tmpdir:
            assert token_exists(tmpdir) is True

    def test_token_file_exists(self):
        """Test that existing token file is detected."""
        with tempfile.NamedTemporaryFile() as tmpfile:
            assert token_exists(tmpfile.name) is True

    def test_token_not_exists(self):
        """Test that non-existent token path is detected."""
        assert token_exists("/nonexistent/path") is False

    def test_uses_default_path(self):
        """Test that default path is used when none provided."""
        with patch("garmin_mcp.token_utils.get_token_path", return_value="/test/path"):
            with patch("pathlib.Path.exists", return_value=True):
                assert token_exists() is True


class TestValidateTokens:
    """Tests for validate_tokens function."""

    def test_tokens_not_exist(self):
        """Test validation when tokens don't exist."""
        is_valid, error = validate_tokens("/nonexistent/path")
        assert is_valid is False
        assert "not found" in error.lower()

    @patch("garmin_mcp.token_utils.token_exists")
    @patch("garmin_mcp.token_utils.Garmin")
    def test_valid_tokens(self, mock_garmin, mock_exists):
        """Test validation with valid tokens."""
        mock_exists.return_value = True
        mock_garmin_instance = Mock()
        mock_garmin_instance.login = Mock()
        mock_garmin_instance.get_full_name = Mock(return_value="Test User")
        mock_garmin.return_value = mock_garmin_instance

        with tempfile.TemporaryDirectory() as tmpdir:
            is_valid, error = validate_tokens(tmpdir)

        assert is_valid is True
        assert error == ""
        mock_garmin_instance.login.assert_called_once()
        mock_garmin_instance.get_full_name.assert_called_once()

    @patch("garmin_mcp.token_utils.token_exists")
    @patch("garmin_mcp.token_utils.Garmin")
    def test_invalid_tokens_file_not_found(self, mock_garmin, mock_exists):
        """Test validation when token files not found."""
        mock_exists.return_value = True
        mock_garmin.return_value.login.side_effect = FileNotFoundError("Token files missing")

        with tempfile.TemporaryDirectory() as tmpdir:
            is_valid, error = validate_tokens(tmpdir)

        assert is_valid is False
        assert "not found in" in error.lower()

    @patch("garmin_mcp.token_utils.token_exists")
    @patch("garmin_mcp.token_utils.Garmin")
    def test_invalid_tokens_auth_failed(self, mock_garmin, mock_exists):
        """Test validation when authentication fails."""
        from garminconnect import GarminConnectConnectionError

        mock_exists.return_value = True
        mock_garmin_instance = Mock()
        auth_error = GarminConnectConnectionError("Auth failed: authentication_failed")
        mock_garmin_instance.login = Mock(side_effect=auth_error)
        mock_garmin.return_value = mock_garmin_instance

        with tempfile.TemporaryDirectory() as tmpdir:
            is_valid, error = validate_tokens(tmpdir)

        assert is_valid is False
        assert "authentication" in error.lower()

    @patch("garmin_mcp.token_utils.token_exists")
    @patch("garmin_mcp.token_utils.Garmin")
    def test_invalid_tokens_api_error(self, mock_garmin, mock_exists):
        """Test validation when API call fails."""
        mock_exists.return_value = True
        mock_garmin_instance = Mock()
        mock_garmin_instance.login = Mock()
        mock_garmin_instance.get_full_name = Mock(side_effect=Exception("API error"))
        mock_garmin.return_value = mock_garmin_instance

        with tempfile.TemporaryDirectory() as tmpdir:
            is_valid, error = validate_tokens(tmpdir)

        assert is_valid is False
        assert "authentication failed" in error.lower() or "failed" in error.lower()


class TestRemoveTokens:
    """Tests for remove_tokens function."""

    def test_remove_token_directory(self):
        """Test removing token directory."""
        with tempfile.TemporaryDirectory() as tmpdir:
            token_dir = Path(tmpdir) / "tokens"
            token_dir.mkdir()
            token_file = token_dir / "test.txt"
            token_file.write_text("test")

            assert token_dir.exists()
            remove_tokens(str(token_dir), "/nonexistent/base64")
            assert not token_dir.exists()

    def test_remove_token_file(self):
        """Test removing token file."""
        with tempfile.NamedTemporaryFile(delete=False) as tmpfile:
            tmpfile.write(b"test")
            tmpfile_path = tmpfile.name

        try:
            assert Path(tmpfile_path).exists()
            remove_tokens(tmpfile_path, "/nonexistent/base64")
            assert not Path(tmpfile_path).exists()
        finally:
            # Cleanup in case test fails
            if Path(tmpfile_path).exists():
                Path(tmpfile_path).unlink()

    def test_remove_both_paths(self):
        """Test removing both token directory and base64 file."""
        with tempfile.TemporaryDirectory() as tmpdir:
            token_dir = Path(tmpdir) / "tokens"
            token_dir.mkdir()
            base64_file = Path(tmpdir) / "tokens.b64"
            base64_file.write_text("encoded")

            assert token_dir.exists()
            assert base64_file.exists()

            remove_tokens(str(token_dir), str(base64_file))

            assert not token_dir.exists()
            assert not base64_file.exists()

    def test_remove_nonexistent_paths(self):
        """Test removing paths that don't exist (should not error)."""
        # Should not raise any exceptions
        remove_tokens("/nonexistent/path1", "/nonexistent/path2")


class TestGetTokenInfo:
    """Tests for get_token_info function."""

    def test_token_info_not_exists(self):
        """Test getting info for non-existent tokens."""
        info = get_token_info("/nonexistent/path")

        assert info["path"] == "/nonexistent/path"
        assert info["expanded_path"] == "/nonexistent/path"
        assert info["exists"] is False
        assert info["valid"] is False
        assert info["error"] == ""

    @patch("garmin_mcp.token_utils.token_exists")
    @patch("garmin_mcp.token_utils.validate_tokens")
    def test_token_info_exists_valid(self, mock_validate, mock_exists):
        """Test getting info for existing valid tokens."""
        mock_exists.return_value = True
        mock_validate.return_value = (True, "")

        with tempfile.TemporaryDirectory() as tmpdir:
            info = get_token_info(tmpdir)

        assert info["path"] == tmpdir
        assert info["expanded_path"] == tmpdir
        assert info["exists"] is True
        assert info["valid"] is True
        assert info["error"] == ""

    @patch("garmin_mcp.token_utils.token_exists")
    @patch("garmin_mcp.token_utils.validate_tokens")
    def test_token_info_exists_invalid(self, mock_validate, mock_exists):
        """Test getting info for existing invalid tokens."""
        mock_exists.return_value = True
        mock_validate.return_value = (False, "Token expired")

        with tempfile.TemporaryDirectory() as tmpdir:
            info = get_token_info(tmpdir)

        assert info["path"] == tmpdir
        assert info["exists"] is True
        assert info["valid"] is False
        assert info["error"] == "Token expired"

    @patch("garmin_mcp.token_utils.get_token_path")
    @patch("garmin_mcp.token_utils.token_exists")
    def test_uses_default_path(self, mock_exists, mock_get_path):
        """Test that default path is used when none provided."""
        mock_get_path.return_value = "~/.garminconnect"
        mock_exists.return_value = False

        info = get_token_info()

        assert Path(info["path"]) == Path.home() / ".garminconnect"
        mock_get_path.assert_called_once()


class TestInspectTokenStore:
    """inspect_token_store describes the store on disk without network access."""

    def test_missing_directory_from_env(self, monkeypatch, tmp_path):
        from garmin_mcp.token_utils import inspect_token_store

        missing = tmp_path / "nope"
        monkeypatch.setenv("GARMINTOKENS", str(missing))

        info = inspect_token_store()

        assert info["path"] == str(missing)
        assert info["source"] == f"from GARMINTOKENS={missing}"
        assert info["exists"] is False
        assert info["has_token_file"] is False
        assert info["mode"] is None

    def test_default_path_when_env_unset(self, monkeypatch, tmp_path):
        from garmin_mcp.token_utils import inspect_token_store

        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        monkeypatch.delenv("GARMINTOKENS", raising=False)

        info = inspect_token_store()

        assert info["path"] == str(tmp_path / ".garminconnect")
        assert info["source"] == "the default; GARMINTOKENS is not set"

    def test_explicit_path_reports_env_mismatch(self, monkeypatch, tmp_path):
        from garmin_mcp.token_utils import inspect_token_store

        monkeypatch.setenv("GARMINTOKENS", str(tmp_path / "elsewhere"))

        info = inspect_token_store(str(tmp_path / "here"))

        assert info["source"] == (
            f"given explicitly; GARMINTOKENS={tmp_path / 'elsewhere'} points elsewhere"
        )

    def test_directory_without_token_file(self, tmp_path):
        from garmin_mcp.token_utils import inspect_token_store

        store = tmp_path / "tokens"
        store.mkdir()
        (store / "oauth1_token.json").write_text("{}")

        info = inspect_token_store(str(store))

        assert info["exists"] and info["is_dir"]
        assert info["has_token_file"] is False
        assert info["files"] == ["oauth1_token.json"]
        assert info["mode"] is not None

    def test_corrupt_token_file(self, tmp_path):
        from garmin_mcp.token_utils import inspect_token_store

        store = tmp_path / "tokens"
        store.mkdir()
        (store / "garmin_tokens.json").write_text("{not json")

        info = inspect_token_store(str(store))

        assert info["has_token_file"] is True
        assert info["token_file_error"].startswith("unreadable or not JSON")

    def test_token_file_without_tokens(self, tmp_path):
        from garmin_mcp.token_utils import inspect_token_store

        store = tmp_path / "tokens"
        store.mkdir()
        (store / "garmin_tokens.json").write_text('{"di_token": null}')

        info = inspect_token_store(str(store))

        assert info["token_file_error"] == "no di_token/di_refresh_token inside"

    def test_good_token_file(self, tmp_path):
        from garmin_mcp.token_utils import inspect_token_store

        store = tmp_path / "tokens"
        store.mkdir()
        (store / "garmin_tokens.json").write_text(
            '{"di_token": "a", "di_refresh_token": "b", "di_client_id": "c"}'
        )

        info = inspect_token_store(str(store))

        assert info["has_token_file"] is True
        assert info["token_file_error"] == ""
        assert info["token_file"] == str(store / "garmin_tokens.json")


class TestDescribeTokenFailure:
    """describe_token_failure names the real problem and the resolved path."""

    @staticmethod
    def _good_store(tmp_path):
        store = tmp_path / "tokens"
        store.mkdir()
        (store / "garmin_tokens.json").write_text(
            '{"di_token": "a", "di_refresh_token": "b", "di_client_id": "c"}'
        )
        return store

    def test_missing_directory(self, monkeypatch, tmp_path):
        from garminconnect import GarminConnectAuthenticationError
        from garmin_mcp.token_utils import describe_token_failure

        missing = tmp_path / "nope"
        monkeypatch.setenv("GARMINTOKENS", str(missing))

        message = describe_token_failure(
            str(missing), GarminConnectAuthenticationError("Username and password are required")
        )

        assert message.startswith(f"No token directory at '{missing}' (from GARMINTOKENS={missing})")
        assert "garmin-mcp-auth" in message

    def test_directory_without_token_file_lists_contents(self, monkeypatch, tmp_path):
        from garminconnect import GarminConnectAuthenticationError
        from garmin_mcp.token_utils import describe_token_failure

        store = tmp_path / "tokens"
        store.mkdir()
        (store / "oauth1_token.json").write_text("{}")
        monkeypatch.delenv("GARMINTOKENS", raising=False)

        message = describe_token_failure(
            str(store), GarminConnectAuthenticationError("Username and password are required")
        )

        assert "has no garmin_tokens.json (found: oauth1_token.json)" in message

    def test_corrupt_token_file(self, monkeypatch, tmp_path):
        from garminconnect import GarminConnectAuthenticationError
        from garmin_mcp.token_utils import describe_token_failure

        store = tmp_path / "tokens"
        store.mkdir()
        (store / "garmin_tokens.json").write_text("garbage")

        message = describe_token_failure(
            str(store), GarminConnectAuthenticationError("Username and password are required")
        )

        assert message.startswith(f"{store / 'garmin_tokens.json'} could not be loaded")
        assert "--force-reauth" in message

    def test_rejected_tokens(self, tmp_path):
        from garminconnect import GarminConnectAuthenticationError
        from garmin_mcp.token_utils import describe_token_failure

        store = self._good_store(tmp_path)

        message = describe_token_failure(
            str(store), GarminConnectAuthenticationError("Failed to retrieve social profile")
        )

        assert "loaded but Garmin rejected them" in message
        assert "Failed to retrieve social profile" in message
        assert "--force-reauth" in message

    def test_network_failure(self, tmp_path):
        from garminconnect import GarminConnectConnectionError
        from garmin_mcp.token_utils import describe_token_failure

        store = self._good_store(tmp_path)

        message = describe_token_failure(
            str(store), GarminConnectConnectionError("Connection refused")
        )

        assert message.startswith("Could not reach Garmin Connect")
        assert "Connection refused" in message

    def test_unauthorized_connection_error_counts_as_rejection(self, tmp_path):
        from garminconnect import GarminConnectConnectionError
        from garmin_mcp.token_utils import describe_token_failure

        store = self._good_store(tmp_path)

        message = describe_token_failure(
            str(store), GarminConnectConnectionError("API Error 401 - Unauthorized")
        )

        assert "Garmin rejected them" in message

    def test_401_wrapped_in_statusless_connection_error_counts_as_rejection(self, tmp_path):
        """A 401 hidden in the cause chain is a rejection, not an outage.

        garminconnect 0.3.21 wraps a failed profile fetch in a
        GarminConnectConnectionError whose top message drops the HTTP status
        ("Login failed: Failed to retrieve social profile: ..."), so only the
        innermost cause still says 401. The old top-level short-circuit
        reported this shape as "could not reach".
        """
        from garminconnect import GarminConnectConnectionError
        from garmin_mcp.token_utils import describe_token_failure

        store = self._good_store(tmp_path)

        inner = GarminConnectConnectionError("API Error 401 - Unauthorized")
        middle = GarminConnectConnectionError(
            "Failed to retrieve social profile: GarminConnectConnectionError"
        )
        middle.__cause__ = inner
        top = GarminConnectConnectionError(
            "Login failed: Failed to retrieve social profile: GarminConnectConnectionError"
        )
        top.__cause__ = middle

        message = describe_token_failure(str(store), top)

        assert "Garmin rejected them" in message
        assert "Could not reach Garmin Connect" not in message

    def test_network_error_wrapped_in_connection_error_is_unreachable(self, tmp_path):
        """A genuine outage stays an outage once the short-circuit is gone."""
        import requests
        from garminconnect import GarminConnectConnectionError
        from garmin_mcp.token_utils import describe_token_failure

        store = self._good_store(tmp_path)

        cause = requests.exceptions.ConnectionError(
            "Max retries exceeded with url: /userprofile-service/socialProfile "
            "(NameResolutionError)"
        )
        top = GarminConnectConnectionError(
            "Login failed: Failed to retrieve social profile: ConnectionError"
        )
        top.__cause__ = cause

        message = describe_token_failure(str(store), top)

        assert message.startswith("Could not reach Garmin Connect")
        assert "Garmin rejected them" not in message

    def test_503_wrapped_in_connection_error_is_unreachable(self, tmp_path):
        """A 5xx hidden in the cause chain is still an outage, not a rejection."""
        from garminconnect import GarminConnectConnectionError
        from garmin_mcp.token_utils import describe_token_failure

        store = self._good_store(tmp_path)

        inner = GarminConnectConnectionError("API Error 503 - Service Unavailable")
        middle = GarminConnectConnectionError(
            "Failed to retrieve social profile: GarminConnectConnectionError"
        )
        middle.__cause__ = inner
        top = GarminConnectConnectionError(
            "Login failed: Failed to retrieve social profile: GarminConnectConnectionError"
        )
        top.__cause__ = middle

        message = describe_token_failure(str(store), top)

        assert message.startswith("Could not reach Garmin Connect")
        assert "Garmin rejected them" not in message

    @staticmethod
    def _login_error(store, status):
        """Run Garmin.login() against a mocked HTTP session returning `status`.

        Exercises the real garminconnect profile-fetch path instead of a
        hand-built exception chain.
        """
        from garminconnect import Garmin

        garmin = Garmin()
        garmin.client.load = lambda path: setattr(garmin.client, "di_token", "x")
        garmin.client._token_expires_soon = lambda: False
        garmin.client._refresh_session = lambda: None
        response = MagicMock()
        response.status_code = status
        response.json.return_value = {"message": "nope"}
        response.headers = {}
        response.text = "nope"
        response.content = b"nope"
        session = MagicMock()
        session.request.return_value = response
        garmin.client._api_session = session
        with patch("time.sleep", lambda seconds: None):
            try:
                garmin.login(tokenstore=str(store))
            except Exception as error:  # noqa: BLE001 - returned for assertions
                return error
        raise AssertionError(f"login unexpectedly succeeded for HTTP {status}")

    def test_login_401_from_mocked_session_counts_as_rejection(self, tmp_path):
        """garminconnect 0.3.22: a 401 profile fetch is a token rejection."""
        from garmin_mcp.token_utils import describe_token_failure

        store = self._good_store(tmp_path)
        error = self._login_error(store, 401)

        message = describe_token_failure(str(store), error)

        assert "Garmin rejected them" in message
        assert "Could not reach Garmin Connect" not in message

    def test_login_408_from_mocked_session_is_not_a_rejection(self, tmp_path):
        """A wrapped 408 must not tell the user to re-authenticate.

        garminconnect 0.3.22 wraps it as GarminConnectConnectionError
        ("Login failed: Failed to retrieve social profile: HTTP 408")
        around "API Error 408"; only 401/403 mean the tokens were rejected.
        """
        from garmin_mcp.token_utils import describe_token_failure

        store = self._good_store(tmp_path)
        error = self._login_error(store, 408)

        message = describe_token_failure(str(store), error)

        assert message.startswith("Could not reach Garmin Connect")
        assert "Garmin rejected them" not in message
        assert "--force-reauth" not in message

    def test_rate_limited(self, tmp_path):
        from garminconnect import GarminConnectTooManyRequestsError
        from garmin_mcp.token_utils import describe_token_failure

        store = self._good_store(tmp_path)

        message = describe_token_failure(
            str(store), GarminConnectTooManyRequestsError("Too many requests")
        )

        assert message.startswith("Garmin rate-limited the login (429)")
