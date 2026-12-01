import os
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SOURCE_ROOT = PROJECT_ROOT / "src"


def run_cli(*arguments: str) -> subprocess.CompletedProcess[str]:
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        value for value in (str(SOURCE_ROOT), environment.get("PYTHONPATH", "")) if value
    )
    return subprocess.run(
        [sys.executable, "-m", "aaarchive", *arguments],
        cwd=PROJECT_ROOT,
        env=environment,
        capture_output=True,
        check=False,
        text=True,
    )


@pytest.mark.unit
def test_help_shows_cli_usage_and_version_option() -> None:
    result = run_cli("--help")

    assert result.returncode == 0, result.stderr
    assert "usage: aaarchive" in result.stdout
    assert "--version" in result.stdout


@pytest.mark.unit
def test_version_prints_package_version() -> None:
    result = run_cli("--version")

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "aaarchive 0.1.0"
