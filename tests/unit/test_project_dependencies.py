"""Project metadata regression tests."""

from pathlib import Path

from packaging.requirements import Requirement
from packaging.specifiers import Specifier

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib


def _requirement(name: str) -> Requirement | None:
    repo_root = Path(__file__).resolve().parents[2]
    with (repo_root / "pyproject.toml").open("rb") as pyproject_file:
        project = tomllib.load(pyproject_file)["project"]

    requirements = [Requirement(dependency) for dependency in project["dependencies"]]
    return next((req for req in requirements if req.name.lower() == name), None)


def test_project_caps_mcp_to_v1_series() -> None:
    """The project should explicitly stay on the MCP v1 series for compatibility."""
    mcp_requirement = _requirement("mcp")

    assert mcp_requirement is not None
    assert Specifier("<2") in set(mcp_requirement.specifier)


def test_windows_installs_a_time_zone_database() -> None:
    """GARMIN_TZ needs zoneinfo data, which Windows does not provide."""
    tzdata_requirement = _requirement("tzdata")

    assert tzdata_requirement is not None
    assert tzdata_requirement.marker is None or tzdata_requirement.marker.evaluate(
        {"sys_platform": "win32"}
    )
