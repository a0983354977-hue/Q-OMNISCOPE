"""Optional dependency guards with structured errors (no fake fallbacks)."""

from __future__ import annotations

from typing import Any


class DependencyUnavailable(RuntimeError):
    def __init__(self, module: str, detail: str = ""):
        self.module = module
        self.detail = detail
        super().__init__(f"dependency '{module}' is not available{': ' + detail if detail else ''}")


def require(module: str) -> Any:
    try:
        import importlib
        return importlib.import_module(module)
    except Exception as exc:  # noqa: BLE001
        raise DependencyUnavailable(module, f"{type(exc).__name__}: {exc}") from exc
