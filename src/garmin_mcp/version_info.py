"""Identify the code a running server was built from."""
import os
import platform
import subprocess
from importlib import metadata
from pathlib import Path


def _package_version(name: str) -> str | None:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


def _git_sha() -> tuple[str | None, str]:
    """Return (sha, source): the build argument first, then a source checkout."""
    sha = os.environ.get("GARMIN_MCP_GIT_SHA", "").strip()
    if sha and sha != "unknown":
        return sha, "GARMIN_MCP_GIT_SHA"
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=Path(__file__).resolve().parent,
            capture_output=True, text=True, timeout=5, check=True,
        )
        dirty = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=no"],
            cwd=Path(__file__).resolve().parent,
            capture_output=True, text=True, timeout=5,
        ).stdout.strip()
        return result.stdout.strip() + ("-dirty" if dirty else ""), "git checkout"
    except (OSError, subprocess.SubprocessError):
        return None, "unavailable"


def server_version() -> dict:
    sha, source = _git_sha()
    return {
        "garmin_mcp_version": _package_version("garmin-mcp"),
        "git_sha": sha,
        "git_sha_source": source,
        "garminconnect_version": _package_version("garminconnect"),
        "mcp_version": _package_version("mcp"),
        "python_version": platform.python_version(),
    }
