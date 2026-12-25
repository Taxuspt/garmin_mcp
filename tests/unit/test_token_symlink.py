"""garminconnect 0.3.22 refuses symlinked token paths; say so before any login.

The library's real token loading and saving run here; only HTTP is replaced.
"""

import os
from pathlib import Path
from unittest.mock import Mock

import pytest
from garminconnect import Garmin
from garminconnect.client import Client

import garmin_mcp
from garmin_mcp import auth_cli, token_utils

pytestmark = pytest.mark.skipif(os.name != "posix", reason="needs POSIX symlinks")

TOKENS = '{"di_token": "a", "di_refresh_token": "b", "di_client_id": "c"}'


@pytest.fixture
def real_store(tmp_path):
    store = tmp_path.resolve() / "real" / "tokens"
    store.mkdir(parents=True)
    (store / "garmin_tokens.json").write_text(TOKENS)
    return store


@pytest.fixture
def no_network(monkeypatch):
    """Fail on any API request or password login."""
    request = Mock(side_effect=AssertionError("contacted Garmin"))
    login = Mock(side_effect=AssertionError("sent a password login"))
    monkeypatch.setattr(Client, "_run_request", request)
    monkeypatch.setattr(Client, "login", login)
    return request, login


def _linked_path(kind, real_store):
    root = real_store.parent.parent
    link = root / "link"
    if kind == "directory":
        link.symlink_to(real_store)
        return link, link
    link.symlink_to(real_store.parent)
    return link / "tokens", link


@pytest.mark.parametrize("credentials", [(None, None), ("user@example.invalid", "unused")])
@pytest.mark.parametrize("kind", ["directory", "parent"])
def test_server_names_symlink_without_logging_in(
    kind, credentials, real_store, no_network, monkeypatch, capsys
):
    path, link = _linked_path(kind, real_store)
    monkeypatch.setenv("GARMINTOKENS", str(path))

    assert garmin_mcp.init_api(*credentials) is None

    err = capsys.readouterr().err
    assert f"symlink '{link}'" in err
    assert f"the real path instead: '{real_store}'" in err
    assert "Garmin rejected them" not in err
    assert "--force-reauth" not in err
    for call in no_network:
        call.assert_not_called()


@pytest.mark.parametrize("force", [False, True])
def test_cli_stops_before_asking_for_credentials(force, real_store, no_network, monkeypatch, capsys):
    path, link = _linked_path("directory", real_store)
    credentials = Mock(side_effect=AssertionError("asked for credentials"))
    monkeypatch.setattr(auth_cli, "get_credentials", credentials)

    assert auth_cli.authenticate(str(path), str(path.parent / "b64"), force_reauth=force) is False

    assert f"symlink '{link}'" in capsys.readouterr().err
    credentials.assert_not_called()


@pytest.mark.parametrize("command", [auth_cli.verify_tokens, auth_cli.diagnose_tokens])
def test_verify_and_diagnose_name_symlink(command, real_store, no_network, capsys):
    path, link = _linked_path("directory", real_store)

    assert command(str(path), False) is False

    out = capsys.readouterr().out
    assert f"symlink '{link}'" in out
    assert "--force-reauth" not in out


def test_symlinked_file_is_named_and_reauth_replaces_it(
    real_store, no_network, monkeypatch, tmp_path, capsys
):
    store = tmp_path.resolve() / "store"
    store.mkdir()
    token_file = store / "garmin_tokens.json"
    token_file.symlink_to(real_store / "garmin_tokens.json")
    monkeypatch.setenv("GARMINTOKENS", str(store))

    assert garmin_mcp.init_api(None, None) is None
    err = capsys.readouterr().err
    assert f"Token file '{token_file}' is a symlink" in err
    assert "Garmin rejected them" not in err

    # The advice works: the library can still save here, replacing the link.
    assert token_utils.describe_token_symlink(str(store), saving=True) == ""
    client = Garmin().client
    client.loads(TOKENS)
    client.dump(str(store))
    assert not token_file.is_symlink()
    assert token_utils.describe_token_symlink(str(store)) == ""


def test_ordinary_and_root_owned_paths_are_accepted(real_store, monkeypatch):
    assert token_utils.describe_token_symlink(str(real_store)) == ""
    assert token_utils.describe_token_symlink(str(real_store / "missing")) == ""

    path, _ = _linked_path("directory", real_store)
    real_lstat = Path.lstat

    def root_owned(self):
        stat = real_lstat(self)
        return Mock(st_uid=0, st_mode=stat.st_mode)

    monkeypatch.setattr(Path, "lstat", root_owned)
    assert token_utils.describe_token_symlink(str(path)) == ""


def test_advice_never_recommends_an_unusable_path(tmp_path):
    root = tmp_path.resolve()
    (root / "a").symlink_to(root / "b")
    (root / "b").symlink_to(root / "a")
    (root / "secret").write_text(TOKENS)
    (root / "tokens.json").symlink_to(root / "secret")

    for path in (root / "a", root / "tokens.json"):
        message = token_utils.describe_token_symlink(str(path))
        assert "a directory without symlinks" in message
        assert "real path" not in message


def test_unreadable_paths_are_reported_without_a_traceback(real_store, no_network, monkeypatch):
    def denied(self):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "is_symlink", denied)
    message = token_utils.describe_token_symlink(str(real_store), saving=True)
    assert "cannot be checked for symlinks: Permission denied" in message

    # An unreadable token file is left for the token load to report.
    monkeypatch.setattr(Path, "is_symlink", lambda self: denied(self) if self.name.endswith(".json") else False)
    assert token_utils.describe_token_symlink(str(real_store)) == ""
