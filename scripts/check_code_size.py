"""Git indexまたは作業ツリー上のPythonファイルサイズを検査する。"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

SOURCE_MAX_BYTES = 65_536
SOURCE_MAX_LINES = 1_500
TEST_REVIEW_BYTES = 50_000
TEST_MAX_BYTES = 100_000
LINE_ENDING = re.compile(rb"\r\n|\r|\n")


class CodeSizeError(Exception):
    """設定またはGitから検査を続行できない。"""


@dataclass(frozen=True)
class SizeException:
    path: str
    reason: str
    approved_bytes: int
    approved_lines: int | None


@dataclass(frozen=True)
class ScanInput:
    files: dict[str, bytes]
    project_config: bytes | None
    mode: str


def scope_for(path: str) -> str | None:
    """検査対象のPythonパスをsource/testに分類する。"""
    candidate = PurePosixPath(path)
    if candidate.suffix != ".py" or not candidate.parts:
        return None
    if candidate.parts[0] in {"src", "scripts"}:
        return "source"
    if candidate.parts[0] == "tests":
        return "test"
    return None


def physical_line_count(content: bytes) -> int:
    """LF、CRLF、CRを物理行区切りとして数える。"""
    if not content:
        return 0
    endings = len(LINE_ENDING.findall(content))
    if content.endswith((b"\n", b"\r")):
        return endings
    return endings + 1


def run_git(repository: Path, *arguments: str) -> bytes:
    result = subprocess.run(
        ["git", "-C", str(repository), *arguments],
        check=False,
        stderr=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    if result.returncode != 0:
        detail = (result.stderr or b"").decode("utf-8", errors="replace").strip()
        raise CodeSizeError(f"git {' '.join(arguments)} failed: {detail}")
    if result.stdout is None:
        return b""
    return result.stdout


def find_repository_root(candidate: Path) -> Path:
    raw_root = run_git(candidate, "rev-parse", "--show-toplevel")
    root_text = raw_root.decode("utf-8", errors="surrogateescape").strip()
    return Path(root_text).resolve()


def read_index(repository: Path) -> ScanInput:
    records = run_git(repository, "ls-files", "--stage", "-z").split(b"\0")
    entries: dict[str, tuple[str, str]] = {}
    for record in records:
        if not record:
            continue
        header, separator, raw_path = record.partition(b"\t")
        if not separator:
            raise CodeSizeError("git ls-files returned a malformed index entry")
        fields = header.split()
        if len(fields) != 3 or fields[2] != b"0":
            continue
        relative_path = os.fsdecode(raw_path)
        entries[relative_path] = (fields[0].decode("ascii"), fields[1].decode("ascii"))

    files: dict[str, bytes] = {}
    project_config: bytes | None = None
    for relative_path, (_, object_id) in entries.items():
        if relative_path == "pyproject.toml":
            project_config = run_git(repository, "cat-file", "blob", object_id)
        if scope_for(relative_path) is not None:
            files[relative_path] = run_git(repository, "cat-file", "blob", object_id)
    return ScanInput(files=files, project_config=project_config, mode="stage-0")


def read_worktree(repository: Path) -> ScanInput:
    raw_paths = run_git(
        repository,
        "ls-files",
        "--cached",
        "--others",
        "--exclude-standard",
        "-z",
    )
    paths = sorted({os.fsdecode(item) for item in raw_paths.split(b"\0") if item})
    files: dict[str, bytes] = {}
    for relative_path in paths:
        if scope_for(relative_path) is None:
            continue
        target = repository.joinpath(*PurePosixPath(relative_path).parts)
        try:
            files[relative_path] = target.read_bytes()
        except FileNotFoundError:
            continue
        except OSError as error:
            raise CodeSizeError(f"cannot read {relative_path}: {error}") from error

    config_path = repository / "pyproject.toml"
    try:
        project_config = config_path.read_bytes()
    except FileNotFoundError:
        project_config = None
    except OSError as error:
        raise CodeSizeError(f"cannot read pyproject.toml: {error}") from error
    return ScanInput(files=files, project_config=project_config, mode="worktree")


def positive_integer(value: object, field: str, target: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise CodeSizeError(f"exception for {target} requires a positive integer {field}")
    return value


def parse_exceptions(config: bytes | None) -> dict[str, SizeException]:
    if config is None:
        return {}
    try:
        document = tomllib.loads(config.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise CodeSizeError(f"invalid pyproject.toml: {error}") from error

    tool = document.get("tool", {})
    if not isinstance(tool, dict):
        raise CodeSizeError("pyproject.toml [tool] must be a table")
    aaarchive = tool.get("aaarchive", {})
    if not isinstance(aaarchive, dict):
        raise CodeSizeError("pyproject.toml [tool.aaarchive] must be a table")
    settings = aaarchive.get("code-size", {})
    if not isinstance(settings, dict):
        raise CodeSizeError("pyproject.toml [tool.aaarchive.code-size] must be a table")
    raw_exceptions = settings.get("exceptions", [])
    if not isinstance(raw_exceptions, list):
        raise CodeSizeError("code-size.exceptions must be an array of tables")

    exceptions: dict[str, SizeException] = {}
    for item in raw_exceptions:
        if not isinstance(item, dict):
            raise CodeSizeError("each code-size exception must be a table")
        path_value = item.get("path")
        if not isinstance(path_value, str) or not path_value.strip():
            raise CodeSizeError("each code-size exception requires a target path")
        target = PurePosixPath(path_value)
        if (
            "\\" in path_value
            or ":" in path_value
            or target.is_absolute()
            or target.as_posix() != path_value
            or any(part in {".", ".."} for part in target.parts)
            or scope_for(path_value) is None
        ):
            raise CodeSizeError(f"exception target is outside the code-size scope: {path_value}")
        reason_value = item.get("reason")
        if not isinstance(reason_value, str) or not reason_value.strip():
            raise CodeSizeError(f"exception for {path_value} requires a reason")
        if path_value in exceptions:
            raise CodeSizeError(f"duplicate code-size exception target: {path_value}")

        approved_bytes = positive_integer(item.get("approved_bytes"), "approved_bytes", path_value)
        kind = scope_for(path_value)
        approved_lines: int | None = None
        if kind == "source":
            approved_lines = positive_integer(
                item.get("approved_lines"), "approved_lines", path_value
            )
            if approved_bytes <= SOURCE_MAX_BYTES and approved_lines <= SOURCE_MAX_LINES:
                raise CodeSizeError(f"exception for {path_value} does not extend a source limit")
            if set(item) != {"path", "reason", "approved_bytes", "approved_lines"}:
                raise CodeSizeError(f"exception for {path_value} has unsupported fields")
        else:
            if approved_bytes < TEST_MAX_BYTES:
                raise CodeSizeError(
                    f"exception for {path_value} must approve at least {TEST_MAX_BYTES} bytes"
                )
            if set(item) != {"path", "reason", "approved_bytes"}:
                raise CodeSizeError(f"exception for {path_value} has unsupported fields")
        exceptions[path_value] = SizeException(
            path=path_value,
            reason=reason_value.strip(),
            approved_bytes=approved_bytes,
            approved_lines=approved_lines,
        )
    return exceptions


def evaluate_file(
    path: str, content: bytes, exception: SizeException | None
) -> tuple[list[str], bool]:
    kind = scope_for(path)
    if kind is None:
        return [], False
    size = len(content)
    lines = physical_line_count(content)
    reports: list[str] = []

    if kind == "source":
        if exception is None:
            violations: list[str] = []
            if size > SOURCE_MAX_BYTES:
                violations.append(f"bytes={size} exceeds {SOURCE_MAX_BYTES}")
            if lines > SOURCE_MAX_LINES:
                violations.append(f"lines={lines} exceeds {SOURCE_MAX_LINES}")
            if violations:
                return [f"FAIL {path}: {'; '.join(violations)}"], True
            return [f"PASS {path} bytes={size} lines={lines}"], False

        if exception.approved_lines is None:
            return [f"FAIL {path}: source exception is missing approved_lines"], True
        if size > exception.approved_bytes or lines > exception.approved_lines:
            return [
                f"FAIL {path}: exceeds approved size bytes={exception.approved_bytes} "
                f"and lines={exception.approved_lines}; reason={exception.reason}"
            ], True
        return [
            f"REVIEW {path}: approved bytes={exception.approved_bytes} "
            f"lines={exception.approved_lines}; reason={exception.reason}; "
            f"actual bytes={size} lines={lines}"
        ], False

    if exception is not None:
        if size > exception.approved_bytes:
            return [
                f"REVIEW {path}: test module bytes={size} lines={lines}; "
                "responsibility review required",
                f"FAIL {path}: exceeds approved bytes={exception.approved_bytes}; "
                f"reason={exception.reason}",
            ], True
        return [
            f"REVIEW {path}: approved bytes={exception.approved_bytes}; "
            f"reason={exception.reason}; actual bytes={size} lines={lines}"
        ], False
    if size >= TEST_REVIEW_BYTES:
        reports.append(
            f"REVIEW {path}: test module bytes={size} lines={lines}; responsibility review required"
        )
    if size >= TEST_MAX_BYTES:
        reports.append(f"FAIL {path}: unapproved test module bytes={size} (limit={TEST_MAX_BYTES})")
        return reports, True
    if not reports:
        reports.append(f"PASS {path} bytes={size} lines={lines}")
    return reports, False


def inspect(scan: ScanInput) -> tuple[list[str], int]:
    try:
        exceptions = parse_exceptions(scan.project_config)
    except CodeSizeError as error:
        return [f"FAIL configuration: {error}"], 1

    reports: list[str] = []
    failed = False
    for target in exceptions:
        if target not in scan.files:
            reports.append(f"FAIL exception target is not present in {scan.mode}: {target}")
            failed = True
    for path in sorted(scan.files):
        messages, file_failed = evaluate_file(path, scan.files[path], exceptions.get(path))
        reports.extend(messages)
        failed = failed or file_failed
    reports.append(
        f"{'FAIL' if failed else 'PASS'}: checked {len(scan.files)} Python file(s) ({scan.mode})"
    )
    return reports, 1 if failed else 0


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point for stage-0 and worktree checks."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = argparse.ArgumentParser(
        description="Check Python file sizes in the Git index or worktree"
    )
    parser.add_argument(
        "--worktree",
        action="store_true",
        help="inspect tracked and non-ignored untracked files from the current worktree",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        help="repository root to inspect (defaults to the current Git repository)",
    )
    arguments = parser.parse_args(argv)
    try:
        repository = find_repository_root(arguments.repo_root or Path.cwd())
        scan = read_worktree(repository) if arguments.worktree else read_index(repository)
        reports, exit_code = inspect(scan)
    except (CodeSizeError, OSError) as error:
        print(f"FAIL: {error}")
        return 1
    for report in reports:
        print(report)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
