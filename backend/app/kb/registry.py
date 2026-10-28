from __future__ import annotations

from pathlib import Path
from typing import Iterable

from app.kb.languages.base import LanguagePlugin
from app.kb.languages.java_lang import JavaLanguage
from app.kb.languages.python_lang import PythonLanguage

_PLUGINS: dict[str, LanguagePlugin] = {
    PythonLanguage.name: PythonLanguage(),
    JavaLanguage.name: JavaLanguage(),
}

_BY_EXTENSION: dict[str, LanguagePlugin] = {
    ext: plugin for plugin in _PLUGINS.values() for ext in plugin.extensions
}


def all_plugins() -> dict[str, LanguagePlugin]:
    return dict(_PLUGINS)


def get_plugin(language: str) -> LanguagePlugin | None:
    return _PLUGINS.get(language.lower())


def plugin_for_path(path: str | Path) -> LanguagePlugin | None:
    suffix = Path(str(path)).suffix.lower()
    return _BY_EXTENSION.get(suffix)


def detect_language(path: str | Path) -> str | None:
    plugin = plugin_for_path(path)
    return plugin.name if plugin else None


def detect_languages(paths: Iterable[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for path in paths:
        language = detect_language(path)
        if language:
            counts[language] = counts.get(language, 0) + 1
    return counts
