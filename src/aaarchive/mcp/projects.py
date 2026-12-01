"""明示許可されたroot内だけで作品workspaceを選択・作成する。"""

from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from aaarchive.errors import InputValidationError, WorkspaceError
from aaarchive.workspace import Workspace

_MAX_PROJECTS = 500


@dataclass(frozen=True)
class ProjectEntry:
    root_id: str
    project_id: str
    name: str
    workspace: Workspace


class ProjectRegistry:
    def __init__(self, allowed_roots: tuple[Path, ...]) -> None:
        if not allowed_roots:
            raise InputValidationError("configure at least one AAARCHIVE_WORKSPACE_ROOTS entry")
        self.roots = tuple(path.expanduser().resolve() for path in allowed_roots)

    @classmethod
    def from_environment(cls, value: str | None) -> ProjectRegistry:
        if value is None or not value.strip():
            raise InputValidationError("AAARCHIVE_WORKSPACE_ROOTS must be configured")
        roots = tuple(Path(item.strip()) for item in value.split(";") if item.strip())
        return cls(roots)

    def list_projects(
        self, *, limit: int = 50, offset: int = 0
    ) -> tuple[int, tuple[ProjectEntry, ...]]:
        _validate_page(limit, offset)
        entries = sorted(
            self._discover(),
            key=lambda item: (item.name.casefold(), item.project_id),
        )[:_MAX_PROJECTS]
        return len(entries), tuple(entries[offset : offset + limit])

    def get(self, project_id: str) -> ProjectEntry:
        if not project_id.strip():
            raise InputValidationError("project_id must not be empty")
        for entry in self._discover():
            if entry.project_id == project_id:
                return entry
        raise InputValidationError(f"project {project_id} is not in an allowed workspace root")

    def create(self, root_id: str, name: str) -> ProjectEntry:
        index = _parse_root_id(root_id, len(self.roots))
        cleaned_name = name.strip()
        if not cleaned_name:
            raise InputValidationError("project name must not be empty")
        root = self.roots[index]
        root.mkdir(parents=True, exist_ok=True)
        target = (root / f"project-{uuid4().hex}").resolve()
        if not target.is_relative_to(root):
            raise InputValidationError("workspace creation target is outside its allowed root")
        workspace = Workspace.init(target, cleaned_name)
        return ProjectEntry(root_id, workspace.project.id, workspace.project.name, workspace)

    def roots_for_tools(self) -> tuple[dict[str, str], ...]:
        return tuple(
            {"root_id": f"root-{index + 1}", "label": path.name or "workspace root"}
            for index, path in enumerate(self.roots)
        )

    def _discover(self) -> tuple[ProjectEntry, ...]:
        found: dict[str, ProjectEntry] = {}
        for index, root in enumerate(self.roots):
            root_id = f"root-{index + 1}"
            if not root.is_dir():
                continue
            candidates = [root]
            try:
                candidates.extend(child for child in root.iterdir() if child.is_dir())
            except OSError:
                continue
            for candidate in candidates:
                resolved = candidate.resolve()
                if resolved != root and not resolved.is_relative_to(root):
                    continue
                if not (resolved / "archive.sqlite3").is_file():
                    continue
                try:
                    workspace = Workspace.open(resolved)
                except WorkspaceError:
                    continue
                found[workspace.project.id] = ProjectEntry(
                    root_id,
                    workspace.project.id,
                    workspace.project.name,
                    workspace,
                )
                if len(found) >= _MAX_PROJECTS:
                    return tuple(found.values())
        return tuple(found.values())


def _validate_page(limit: int, offset: int) -> None:
    if limit < 1 or limit > 200 or offset < 0:
        raise InputValidationError("page must use limit 1-200 and a non-negative offset")


def _parse_root_id(root_id: str, root_count: int) -> int:
    if not root_id.startswith("root-"):
        raise InputValidationError("root_id must come from project_list")
    try:
        index = int(root_id.removeprefix("root-")) - 1
    except ValueError as error:
        raise InputValidationError("root_id must come from project_list") from error
    if index < 0 or index >= root_count:
        raise InputValidationError("root_id must come from project_list")
    return index
