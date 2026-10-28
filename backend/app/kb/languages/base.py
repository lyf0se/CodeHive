from __future__ import annotations

from abc import ABC, abstractmethod

from app.kb.models import ParsedFile


class LanguagePlugin(ABC):
    name: str
    extensions: tuple[str, ...]
    comment_prefix: str = "#"
    test_command: tuple[str, ...] = ()
    sandbox_image: str = ""

    @abstractmethod
    def parse(self, path: str, source: str) -> ParsedFile:
        """Parse one file into symbols, relations and imports."""

    def is_test_file(self, path: str) -> bool:
        return False

    def detect(self, path: str) -> bool:
        return path.endswith(self.extensions)
