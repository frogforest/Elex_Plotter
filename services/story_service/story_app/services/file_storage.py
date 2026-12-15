import logging
import os
import re
from pathlib import Path
from uuid import uuid4

import aiofiles

from story_app.core.config import settings

log = logging.getLogger(__name__)
FILE_PATTERN = re.compile(r"story_[0-9]+(?:_[a-f0-9]{32})?\.txt")


class FileStorageManager:
    """Immutable, uniquely named versions. DB points to the committed version only."""

    def __init__(self, base_dir: str | None = None) -> None:
        self.base_dir = Path(base_dir or settings.STORAGE_DIR)
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def resolve(self, file_path: str) -> Path | None:
        # Legacy DB may contain Windows separators or a path from another computer.
        name = file_path.replace("\\", "/").rsplit("/", 1)[-1]
        if not FILE_PATTERN.fullmatch(name):
            return None
        candidate = self.base_dir / name
        if candidate.is_symlink() or candidate.resolve().parent != self.base_dir.resolve():
            return None
        return candidate

    async def save_story_text(self, story_id: int, content: str) -> str:
        target = self.base_dir / f"story_{story_id}_{uuid4().hex}.txt"
        temporary = target.with_suffix(".tmp")
        try:
            async with aiofiles.open(temporary, "x", encoding="utf-8", newline="") as stream:
                await stream.write(content)
                await stream.flush()
            os.replace(temporary, target)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
        return target.as_posix()

    async def read_story_text(self, file_path: str) -> str | None:
        path = self.resolve(file_path)
        if path is None or not path.is_file():
            return None
        async with aiofiles.open(path, encoding="utf-8", newline="") as stream:
            return await stream.read()

    async def delete_story_text(self, file_path: str) -> None:
        path = self.resolve(file_path)
        if path is not None:
            path.unlink(missing_ok=True)

    async def cleanup(self, file_path: str | None) -> None:
        if file_path:
            try:
                await self.delete_story_text(file_path)
            except OSError:
                # Metadata is already committed; keep orphan for manual recovery.
                log.exception("Could not remove previous story file")
