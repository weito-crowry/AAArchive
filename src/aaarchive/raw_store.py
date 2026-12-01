"""SHA-256で識別する可搬な原本ファイルストア。"""

import hashlib
import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from aaarchive.errors import ArtifactIntegrityError
from aaarchive.models import RawArtifact

_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class RawStore:
    def __init__(self, workspace_root: Path) -> None:
        self.root = workspace_root
        self.raw_root = workspace_root / "raw"

    def store(self, content: bytes, *, now: datetime | None = None) -> RawArtifact:
        digest = hashlib.sha256(content).hexdigest()
        relative_path = PurePosixPath("raw") / f"{digest}.bin"
        final_path = self.root.joinpath(*relative_path.parts)
        self.raw_root.mkdir(parents=True, exist_ok=True)
        if final_path.exists():
            self._verify_path(final_path, digest, len(content))
        else:
            self._write_once(final_path, content, digest)
        created_at = (now or datetime.now(UTC)).astimezone(UTC).isoformat(timespec="seconds")
        return RawArtifact(digest, len(content), relative_path.as_posix(), created_at)

    def read(self, sha256: str) -> bytes:
        if not _SHA256.fullmatch(sha256):
            raise ArtifactIntegrityError("raw artifact identifier is invalid")
        target = self.raw_root / f"{sha256}.bin"
        if not target.is_file():
            raise ArtifactIntegrityError(f"raw artifact is missing: {sha256}")
        try:
            content = target.read_bytes()
        except OSError as error:
            raise ArtifactIntegrityError(f"raw artifact cannot be read: {sha256}") from error
        if hashlib.sha256(content).hexdigest() != sha256:
            raise ArtifactIntegrityError(f"raw artifact checksum mismatch: {sha256}")
        return content

    def _write_once(self, final_path: Path, content: bytes, digest: str) -> None:
        temporary_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb", prefix=".raw-", suffix=".tmp", dir=self.raw_root, delete=False
            ) as temporary:
                temporary_path = Path(temporary.name)
                temporary.write(content)
                temporary.flush()
                os.fsync(temporary.fileno())
            try:
                os.link(temporary_path, final_path)
            except FileExistsError:
                self._verify_path(final_path, digest, len(content))
        except ArtifactIntegrityError:
            raise
        except OSError as error:
            raise ArtifactIntegrityError("raw artifact could not be stored") from error
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

    @staticmethod
    def _verify_path(path: Path, digest: str, expected_size: int) -> None:
        try:
            if path.stat().st_size != expected_size:
                raise ArtifactIntegrityError(f"raw artifact size mismatch: {digest}")
            content = path.read_bytes()
        except FileNotFoundError as error:
            raise ArtifactIntegrityError(f"raw artifact is missing: {digest}") from error
        except OSError as error:
            raise ArtifactIntegrityError(f"raw artifact cannot be read: {digest}") from error
        if hashlib.sha256(content).hexdigest() != digest:
            raise ArtifactIntegrityError(f"raw artifact checksum mismatch: {digest}")
