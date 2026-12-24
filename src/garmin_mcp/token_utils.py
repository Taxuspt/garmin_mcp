"""Token management utilities for Garmin MCP authentication."""

import json
import os
from pathlib import Path
from typing import Tuple

import requests
from garminconnect import (
    Garmin,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)

from garmin_mcp.write_errors import _upstream

# The one file garminconnect reads from the token directory.
TOKEN_FILE_NAME = "garmin_tokens.json"


def read_secret_env(name: str) -> str | None:
    """Return $NAME, or the contents of the file named by $NAME_FILE.

    Raises ValueError when both are set, or when the file cannot be read
    (missing, mistyped or unreadable secret mounts), so callers can report
    a clean message instead of an OSError traceback.
    """
    value = os.environ.get(name)
    file_path = os.environ.get(f"{name}_FILE")
    if value and file_path:
        raise ValueError(f"Must only provide one of {name} and {name}_FILE, got both")
    if file_path:
        try:
            with open(file_path, "r") as fh:
                return fh.read().rstrip()
        except OSError as exc:
            raise ValueError(
                f"Cannot read {name}_FILE '{file_path}': {exc.strerror or exc}"
            ) from exc
    return value


def resolve_token_path(path: str) -> str:
    """Resolve environment variables and the user-home marker in a token path.

    Some MCP clients leave ``${HOME}`` unresolved when it comes from a nested
    user-config default. The explicit replacement also covers Windows, where
    ``HOME`` may be unset but Python can still resolve ``~`` via ``USERPROFILE``.
    """
    expanded = os.path.expandvars(path)
    expanded = expanded.replace("${HOME}", os.path.expanduser("~"))
    return os.path.expanduser(expanded)


def describe_token_symlink(token_path: str, saving: bool = False) -> str:
    """Explain which symlink stops garminconnect from using a token path.

    garminconnect 0.3.22 refuses a token path that is, or passes through, a
    symlink not owned by root, so a planted link cannot redirect tokens. It
    also refuses to read a token file that is itself a symlink. Saving replaces
    such a file, so with ``saving`` only the first case counts.

    Returns "" when no symlink is in the way.
    """
    path = Path(resolve_token_path(token_path))
    for link in (path, *path.parents):
        try:
            refused = link.is_symlink() and not (
                os.name == "posix" and link.lstat().st_uid == 0
            )
        except OSError as exc:
            return f"Token path '{path}' cannot be checked for symlinks: {exc.strerror or exc}."
        if refused:
            real = os.path.realpath(path)
            # A link loop has no real path, and garminconnect treats a path
            # without a .json suffix as a directory.
            usable = not os.path.islink(real) and (
                os.path.isdir(real)
                or not os.path.exists(real)
                or real.lower().endswith(".json")
            )
            target = f"the real path instead: '{real}'" if usable else "a directory without symlinks"
            return (
                f"Token path '{path}' goes through the symlink '{link}', which "
                f"garminconnect refuses to use. Set GARMINTOKENS (or --token-path) to {target}."
            )
    try:
        token_file = path if path.is_file() else path / TOKEN_FILE_NAME
        file_is_link = token_file.is_symlink()
    except OSError:
        return ""  # Unreadable, not symlinked; loading it reports the real error.
    if not saving and hasattr(os, "O_NOFOLLOW") and file_is_link:
        return (
            f"Token file '{token_file}' is a symlink, which garminconnect refuses to "
            "read. Replace it with a regular file, or run garmin-mcp-auth "
            "--force-reauth to save new tokens there."
        )
    return ""


def save_tokens(client, token_path: str) -> None:
    """Save a logged-in garminconnect client's tokens with owner-only permissions.

    When Garmin's token exchange fails, garminconnect falls back to a web
    session cookie that it cannot save: dump() would then write empty tokens
    over any good ones already there. Refuse that instead.
    """
    if not client.di_token:
        raise GarminConnectConnectionError(
            "Garmin accepted the login but did not issue tokens that can be saved. "
            f"Nothing was written to '{token_path}'. Wait a few minutes and try again."
        )
    client.dump(token_path)
    secure_token_dir(token_path)


def secure_token_dir(path: str) -> None:
    """Set owner-only permissions on a token directory and the files inside it.

    OAuth tokens are ~6-month bearer credentials to the full Garmin account, so
    they must not be left world-readable on multi-user hosts. Safe to call on a
    path that is a single file rather than a directory.
    """
    expanded = resolve_token_path(path)
    if not os.path.exists(expanded):
        return
    if os.path.isdir(expanded):
        os.chmod(expanded, 0o700)
        for entry in os.scandir(expanded):
            if entry.is_file():
                os.chmod(entry.path, 0o600)
    else:
        os.chmod(expanded, 0o600)


def get_token_path() -> str:
    """Get token path from environment or default.

    Returns:
        str: Path to token storage directory
    """
    return resolve_token_path(os.getenv("GARMINTOKENS") or "~/.garminconnect")


def get_token_base64_path() -> str:
    """Get base64 token file path from environment or default.

    Returns:
        str: Path to base64 token file
    """
    return resolve_token_path(
        os.getenv("GARMINTOKENS_BASE64") or "~/.garminconnect_base64"
    )


def token_exists(token_path: str = None) -> bool:
    """Check if token directory or file exists.

    Args:
        token_path: Optional custom token path. Uses default if not provided.

    Returns:
        bool: True if tokens exist, False otherwise
    """
    if token_path is None:
        token_path = get_token_path()

    expanded_path = Path(resolve_token_path(token_path))
    return expanded_path.exists()


def validate_tokens(token_path: str = None, is_cn: bool = False) -> Tuple[bool, str]:
    """Validate tokens by attempting to use them.

    Args:
        token_path: Optional custom token path. Uses default if not provided.
        is_cn: Use Garmin Connect China (garmin.cn) instead of international.

    Returns:
        Tuple of (is_valid, error_message). error_message is empty string if valid.
    """
    import sys
    import io

    if token_path is None:
        token_path = get_token_path()
    token_path = resolve_token_path(token_path)

    # Check if tokens exist
    if not token_exists(token_path):
        return False, f"Token directory not found: {token_path}"

    symlink_problem = describe_token_symlink(token_path)
    if symlink_problem:
        return False, symlink_problem

    # Suppress stderr during validation to avoid confusing library error messages
    old_stderr = sys.stderr
    sys.stderr = io.StringIO()

    try:
        garmin = Garmin(is_cn=is_cn)
        garmin.login(token_path)

        # Try a simple API call to verify tokens work
        try:
            # Use get_full_name() as it doesn't require parameters
            garmin.get_full_name()
            return True, ""
        except Exception as e:
            # Extract clean error message
            error_msg = str(e)
            if "401" in error_msg or "Unauthorized" in error_msg:
                return False, "Tokens expired or invalid"
            elif "403" in error_msg or "Forbidden" in error_msg:
                return False, "Access denied with current tokens"
            else:
                return False, f"Authentication failed: {error_msg.split(':')[0]}"

    except FileNotFoundError:
        return False, f"Token files not found in: {token_path}"
    except GarminConnectConnectionError as e:
        error_msg = str(e)
        if "401" in error_msg or "Unauthorized" in error_msg:
            return False, "Tokens expired or invalid"
        elif "403" in error_msg or "Forbidden" in error_msg:
            return False, "Access denied with current tokens"
        else:
            return False, f"Authentication error: {error_msg.split(':')[0]}"
    except Exception as e:
        error_msg = str(e)
        # Clean up error message
        if "401" in error_msg:
            return False, "Tokens expired or invalid"
        else:
            return False, f"Validation error: {error_msg.split(':')[0]}"
    finally:
        # Restore stderr
        sys.stderr = old_stderr


def remove_tokens(token_path: str = None, base64_path: str = None) -> None:
    """Safely remove stored tokens.

    Args:
        token_path: Optional custom token directory path. Uses default if not provided.
        base64_path: Optional custom base64 token file path. Uses default if not provided.
    """
    import shutil

    if token_path is None:
        token_path = get_token_path()
    if base64_path is None:
        base64_path = get_token_base64_path()
    token_path = resolve_token_path(token_path)
    base64_path = resolve_token_path(base64_path)

    # Remove token directory
    expanded_token_path = Path(token_path)
    if expanded_token_path.exists():
        if expanded_token_path.is_dir():
            shutil.rmtree(expanded_token_path)
        else:
            expanded_token_path.unlink()

    # Remove base64 token file
    expanded_base64_path = Path(base64_path)
    if expanded_base64_path.exists():
        expanded_base64_path.unlink()


def get_token_info(token_path: str = None, is_cn: bool = False) -> dict:
    """Get information about stored tokens.

    Args:
        token_path: Optional custom token path. Uses default if not provided.
        is_cn: Use Garmin Connect China (garmin.cn) instead of international.

    Returns:
        dict: Token information including existence, validity, and path
    """
    if token_path is None:
        token_path = get_token_path()
    token_path = resolve_token_path(token_path)

    exists = token_exists(token_path)
    is_valid = False
    error_msg = ""

    if exists:
        is_valid, error_msg = validate_tokens(token_path, is_cn=is_cn)

    return {
        "path": token_path,
        "expanded_path": token_path,
        "exists": exists,
        "valid": is_valid,
        "error": error_msg
    }


def inspect_token_store(token_path: str = None) -> dict:
    """Describe the token store on disk without contacting Garmin.

    Args:
        token_path: Explicit token directory (or garmin_tokens.json file).
            None resolves it the way the server does: $GARMINTOKENS, else
            ~/.garminconnect.

    Returns:
        dict with "path" (resolved), "source" (how the path was chosen, and
        whether $GARMINTOKENS points somewhere else), "exists", "is_dir",
        "token_file" (the garmin_tokens.json path), "has_token_file",
        "token_file_error" ("" when the file parses and holds tokens),
        "files" (names in the directory) and "mode" (permission bits, octal,
        or None when the path is missing).
    """
    raw_env = os.getenv("GARMINTOKENS")
    default_path = resolve_token_path("~/.garminconnect")
    env_path = resolve_token_path(raw_env) if raw_env else None
    if token_path:
        path = resolve_token_path(token_path)
    else:
        path = env_path or default_path

    if env_path and path == env_path:
        source = f"from GARMINTOKENS={raw_env}"
    elif path == default_path and not raw_env:
        source = "the default; GARMINTOKENS is not set"
    elif raw_env:
        source = f"given explicitly; GARMINTOKENS={raw_env} points elsewhere"
    else:
        source = "given explicitly"

    store = Path(path)
    token_file = store if store.is_file() else store / TOKEN_FILE_NAME
    info = {
        "path": path,
        "source": source,
        "exists": store.exists(),
        "is_dir": store.is_dir(),
        "token_file": str(token_file),
        "has_token_file": token_file.is_file(),
        "token_file_error": "",
        "files": [],
        "mode": None,
    }
    if store.is_dir():
        try:
            info["files"] = sorted(child.name for child in store.iterdir())
        except OSError:
            pass
    try:
        info["mode"] = oct(store.stat().st_mode & 0o777)
    except OSError:
        pass
    if info["has_token_file"]:
        try:
            data = json.loads(token_file.read_text())
        except (OSError, ValueError) as exc:
            info["token_file_error"] = f"unreadable or not JSON ({exc})"
        else:
            if (
                not isinstance(data, dict)
                or not data.get("di_token")
                or not data.get("di_refresh_token")
            ):
                info["token_file_error"] = "no di_token/di_refresh_token inside"
    return info


def _looks_like_rejection(message: str) -> bool:
    lowered = message.lower()
    return any(marker in lowered for marker in ("401", "403", "unauthorized", "forbidden"))


_NETWORK_ERRORS = (
    requests.exceptions.ConnectionError,
    requests.exceptions.Timeout,
    TimeoutError,
)


def _unreachable_cause(error: BaseException):
    """Return the link in ``error``'s cause chain showing Garmin was unreachable.

    garminconnect wraps a failed profile fetch in
    GarminConnectAuthenticationError("Failed to retrieve social profile") from
    the real error, so a DNS failure or a Garmin 5xx only shows up in
    ``__cause__``. Returns None if no link is a network/5xx failure, or if any
    link looks like a 401/403 rejection. Other 4xx statuses (e.g. a wrapped
    408) count as unreachable too: they are not a token rejection, so they
    must not send the user to re-authenticate. 429 is excluded; it has its
    own rate-limit message.
    """
    unreachable = None
    seen = set()
    link = error
    while link is not None and id(link) not in seen:
        seen.add(id(link))
        status, _ = _upstream(link)
        if status in (401, 403) or _looks_like_rejection(str(link)):
            return None
        network_error = isinstance(link, _NETWORK_ERRORS)
        server_error = isinstance(link, GarminConnectConnectionError) and (
            status is None or (status >= 400 and status != 429)
        )
        if unreachable is None and (network_error or server_error):
            unreachable = link
        link = link.__cause__ or link.__context__
    return unreachable


def describe_token_failure(token_path: str, error: BaseException) -> str:
    """Explain why a login from saved tokens failed, with the resolved path.

    garminconnect swallows the token load error and raises the same
    GarminConnectAuthenticationError ("Username and password are required")
    whether the directory is missing, the file is corrupt, or garmin-mcp-auth
    wrote to a different path. So the explanation comes from the directory
    state first and from the exception second.
    """
    info = inspect_token_store(token_path)
    where = f"'{info['path']}' ({info['source']})"
    text = str(error).strip()
    detail = text.splitlines()[0] if text else error.__class__.__name__

    if isinstance(error, GarminConnectTooManyRequestsError):
        return (
            f"Garmin rate-limited the login (429) while loading tokens from {where}. "
            "Wait a few minutes and retry."
        )
    symlink_problem = describe_token_symlink(info["path"])
    if symlink_problem:
        return symlink_problem
    if not info["exists"]:
        return (
            f"No token directory at {where}. Run garmin-mcp-auth; it saves tokens "
            "there unless GARMINTOKENS or --token-path points elsewhere."
        )
    if not info["has_token_file"]:
        found = ", ".join(info["files"]) or "nothing"
        return (
            f"Token directory {where} exists but has no {TOKEN_FILE_NAME} "
            f"(found: {found}). Run garmin-mcp-auth, or point GARMINTOKENS at the "
            "directory it wrote to."
        )
    if info["token_file_error"]:
        return (
            f"{info['token_file']} could not be loaded: {info['token_file_error']}. "
            "Run garmin-mcp-auth --force-reauth."
        )
    # No short-circuit on a top-level GarminConnectConnectionError here:
    # garminconnect 0.3.21 wrapped a failed profile fetch in one whose top
    # message dropped the HTTP status ("Login failed: Failed to retrieve
    # social profile: ..."), so a real 401 rejection was misreported as
    # "could not reach". On 0.3.22 a 401 profile fetch raises
    # GarminConnectAuthenticationError("... token rejected (HTTP 401)")
    # directly, but other statuses still arrive wrapped that way (e.g.
    # "Login failed: Failed to retrieve social profile: HTTP 408").
    # _unreachable_cause walks the cause chain and checks the innermost
    # status, which classifies all of these shapes correctly.
    cause = _unreachable_cause(error)
    if cause is not None:
        cause_text = str(cause).strip()
        cause_detail = cause_text.splitlines()[0][:200] if cause_text else cause.__class__.__name__
        return (
            f"Could not reach Garmin Connect to check the tokens in {where}: "
            f"{detail} ({cause_detail})"
        )
    return (
        f"Tokens in {where} loaded but Garmin rejected them (expired, revoked, or "
        f"for the other region): {detail}. Run garmin-mcp-auth --force-reauth."
    )
