import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CHECKER = PROJECT_ROOT / "scripts" / "check_code_size.py"


@pytest.fixture
def git_repository(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    return tmp_path


def write_blob(repository: Path, relative_path: str, content: bytes) -> None:
    destination = repository / relative_path
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(content)


def stage(repository: Path, *relative_paths: str) -> None:
    subprocess.run(
        ["git", "-C", str(repository), "add", "--", *relative_paths],
        check=True,
        capture_output=True,
        text=True,
    )


def run_check(repository: Path, *options: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CHECKER), "--repo-root", str(repository), *options],
        capture_output=True,
        check=False,
        encoding="utf-8",
        text=True,
    )


@pytest.mark.integration
def test_default_checks_stage_zero_while_worktree_mode_includes_unstaged_and_untracked(
    git_repository: Path,
) -> None:
    write_blob(git_repository, "src/aaarchive/staged.py", b"# staged version\n")
    stage(git_repository, "src/aaarchive/staged.py")

    write_blob(git_repository, "src/aaarchive/staged.py", b"# changed\n" * 1501)
    write_blob(git_repository, "scripts/untracked.py", b"# untracked\n" * 1501)

    staged_result = run_check(git_repository)
    worktree_result = run_check(git_repository, "--worktree")

    assert staged_result.returncode == 0, staged_result.stdout + staged_result.stderr
    assert "src/aaarchive/staged.py" in staged_result.stdout
    assert "scripts/untracked.py" not in staged_result.stdout
    assert worktree_result.returncode == 1
    assert "src/aaarchive/staged.py" in worktree_result.stdout
    assert "scripts/untracked.py" in worktree_result.stdout


@pytest.mark.integration
def test_source_byte_limit_allows_65536_and_rejects_65537(git_repository: Path) -> None:
    relative_path = "src/aaarchive/bytes.py"
    write_blob(git_repository, relative_path, b"#" * 65536)
    stage(git_repository, relative_path)

    at_limit = run_check(git_repository)
    assert at_limit.returncode == 0, at_limit.stdout + at_limit.stderr
    assert "bytes=65536" in at_limit.stdout

    write_blob(git_repository, relative_path, b"#" * 65537)
    stage(git_repository, relative_path)
    over_limit = run_check(git_repository)

    assert over_limit.returncode == 1
    assert "bytes=65537" in over_limit.stdout


@pytest.mark.integration
def test_crlf_physical_line_limit_allows_1500_and_rejects_1501(git_repository: Path) -> None:
    relative_path = "scripts/line_count.py"
    write_blob(git_repository, relative_path, b"# note\r\n" * 1500)
    stage(git_repository, relative_path)

    at_limit = run_check(git_repository)
    assert at_limit.returncode == 0, at_limit.stdout + at_limit.stderr
    assert "lines=1500" in at_limit.stdout

    write_blob(git_repository, relative_path, b"# note\r\n" * 1501)
    stage(git_repository, relative_path)
    over_limit = run_check(git_repository)

    assert over_limit.returncode == 1
    assert "lines=1501" in over_limit.stdout


@pytest.mark.integration
def test_utf8_bytes_and_non_ascii_git_path_are_counted(git_repository: Path) -> None:
    relative_path = "src/aaarchive/作品.py"
    content = b"#" * 65533 + "日".encode("utf-8")
    write_blob(git_repository, relative_path, content)
    stage(git_repository, relative_path)

    result = run_check(git_repository)

    assert result.returncode == 0, result.stdout + result.stderr
    assert relative_path in result.stdout
    assert "bytes=65536" in result.stdout


@pytest.mark.integration
def test_test_module_review_starts_at_50000_and_unapproved_100000_fails(
    git_repository: Path,
) -> None:
    relative_path = "tests/test_large.py"
    cases = ((49999, 0, False), (50000, 0, True), (99999, 0, True), (100000, 1, True))

    for size, expected_exit, needs_review in cases:
        write_blob(git_repository, relative_path, b"#" * size)
        stage(git_repository, relative_path)
        result = run_check(git_repository)

        assert result.returncode == expected_exit, result.stdout + result.stderr
        assert ("REVIEW" in result.stdout) is needs_review
        assert f"bytes={size}" in result.stdout


@pytest.mark.integration
def test_exception_allows_approved_size_and_rejects_approved_size_overrun(
    git_repository: Path,
) -> None:
    exception_config = (
        "[[tool.aaarchive.code-size.exceptions]]\n"
        'path = "src/large.py"\n'
        'reason = "temporary generated compatibility table"\n'
        "approved_bytes = 65537\n"
        "approved_lines = 1500\n"
    ).encode("utf-8")
    write_blob(git_repository, "pyproject.toml", exception_config)
    write_blob(git_repository, "src/large.py", b"#" * 65537)
    stage(git_repository, "pyproject.toml", "src/large.py")

    approved = run_check(git_repository)
    assert approved.returncode == 0, approved.stdout + approved.stderr
    assert "temporary generated compatibility table" in approved.stdout

    write_blob(git_repository, "src/large.py", b"#" * 65538)
    stage(git_repository, "src/large.py")
    over_approved_size = run_check(git_repository)

    assert over_approved_size.returncode == 1
    assert "approved" in over_approved_size.stdout.lower()

    write_blob(git_repository, "src/large.py", b"# line\n" * 1501)
    stage(git_repository, "src/large.py")
    over_approved_lines = run_check(git_repository)

    assert over_approved_lines.returncode == 1
    assert "approved" in over_approved_lines.stdout.lower()


@pytest.mark.integration
def test_test_module_exception_allows_approved_bytes_and_rejects_overrun(
    git_repository: Path,
) -> None:
    exception_config = (
        "[[tool.aaarchive.code-size.exceptions]]\n"
        'path = "tests/test_approved.py"\n'
        'reason = "approved test data table"\n'
        "approved_bytes = 100000\n"
    ).encode("utf-8")
    relative_path = "tests/test_approved.py"
    write_blob(git_repository, "pyproject.toml", exception_config)
    write_blob(git_repository, relative_path, b"#" * 100000)
    stage(git_repository, "pyproject.toml", relative_path)

    at_approved_size = run_check(git_repository)
    assert at_approved_size.returncode == 0, at_approved_size.stdout + at_approved_size.stderr
    assert "approved test data table" in at_approved_size.stdout

    write_blob(git_repository, relative_path, b"#" * 100001)
    stage(git_repository, relative_path)
    over_approved_size = run_check(git_repository)

    assert over_approved_size.returncode == 1
    assert "exceeds approved bytes=100000" in over_approved_size.stdout


@pytest.mark.integration
def test_exception_requires_reason_and_scoped_target(git_repository: Path) -> None:
    invalid_config = (
        "[[tool.aaarchive.code-size.exceptions]]\n"
        'path = "src/large.py"\n'
        "approved_bytes = 65537\n"
        "approved_lines = 1500\n"
    ).encode("utf-8")
    write_blob(git_repository, "pyproject.toml", invalid_config)
    write_blob(git_repository, "src/large.py", b"#" * 65537)
    stage(git_repository, "pyproject.toml", "src/large.py")

    missing_reason = run_check(git_repository)

    assert missing_reason.returncode == 1
    assert "reason" in missing_reason.stdout.lower()

    write_blob(
        git_repository, "pyproject.toml", invalid_config.replace(b"src/large.py", b"README.md")
    )
    stage(git_repository, "pyproject.toml")
    out_of_scope_target = run_check(git_repository)

    assert out_of_scope_target.returncode == 1
    assert "target" in out_of_scope_target.stdout.lower()


@pytest.mark.integration
def test_exception_configuration_comes_from_the_selected_tree(git_repository: Path) -> None:
    relative_path = "src/large.py"
    write_blob(git_repository, relative_path, b"#" * 65537)
    write_blob(git_repository, "pyproject.toml", b"[project]\nname = 'fixture'\n")
    stage(git_repository, "pyproject.toml", relative_path)

    write_blob(
        git_repository,
        "pyproject.toml",
        (
            "[[tool.aaarchive.code-size.exceptions]]\n"
            'path = "src/large.py"\n'
            'reason = "approved worktree edit"\n'
            "approved_bytes = 65537\n"
            "approved_lines = 1500\n"
        ).encode("utf-8"),
    )

    staged_result = run_check(git_repository)
    worktree_result = run_check(git_repository, "--worktree")

    assert staged_result.returncode == 1
    assert worktree_result.returncode == 0, worktree_result.stdout + worktree_result.stderr
    assert "approved worktree edit" in worktree_result.stdout


@pytest.mark.integration
def test_non_python_data_and_python_outside_scopes_are_not_counted(git_repository: Path) -> None:
    write_blob(git_repository, "src/aaarchive/core.py", b"# core\n")
    write_blob(
        git_repository, "tests/fixtures/article.html", b"<body>" + b"x" * 150000 + b"</body>"
    )
    write_blob(git_repository, "tests/fixtures/sample.db", b"database" * 20000)
    write_blob(git_repository, "data/archive.sqlite3", b"database" * 20000)
    write_blob(git_repository, "docs/example.py", b"# outside scope\n" * 2000)
    stage(
        git_repository,
        "src/aaarchive/core.py",
        "tests/fixtures/article.html",
        "tests/fixtures/sample.db",
        "data/archive.sqlite3",
        "docs/example.py",
    )

    result = run_check(git_repository)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 Python file" in result.stdout
    assert "article.html" not in result.stdout
    assert "sample.db" not in result.stdout
    assert "archive.sqlite3" not in result.stdout
    assert "docs/example.py" not in result.stdout
