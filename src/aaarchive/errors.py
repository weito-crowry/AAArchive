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
