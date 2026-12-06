"""AAArchiveの利用者向け例外。"""


class WorkspaceError(Exception):
    """ワークスペースを利用できない。"""


class WorkspaceConflictError(WorkspaceError):
    """既存ワークスペースが別作品を表す。"""


class UnsupportedSchemaError(WorkspaceError):
    """未知または不完全なSQLite schemaである。"""


class ArtifactIntegrityError(WorkspaceError):
    """保存済み原本が欠落または破損している。"""


class HTMLDecodeError(WorkspaceError):
    """保存済みHTMLをデータ損失なしに復号できない。"""


class InputValidationError(ValueError):
    """利用者入力が不正である。"""


class CurationOperationError(InputValidationError):
    """Atomic curation batch operation validation failed."""

    def __init__(self, operation_index: int, operation_type: str, reason: str) -> None:
        self.operation_index = operation_index
        self.operation_type = operation_type
        self.reason = reason
        super().__init__(
            f"operation index {operation_index} (0-based; operation {operation_index + 1} "
            f"1-based), type={operation_type}: {reason}"
        )
