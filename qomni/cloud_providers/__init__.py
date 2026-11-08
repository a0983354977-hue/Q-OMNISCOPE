"""Cloud provider abstraction for Q-OMNISCOPE v0.6 distributed cluster."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any


@dataclass
class WorkerHandle:
    worker_id: str
    endpoint: str
    instance_type: str = "local"


class CloudProvider(ABC):
    @abstractmethod
    def launch_workers(self, count: int, instance_type: str = "local") -> list[WorkerHandle]: ...
    @abstractmethod
    def terminate_workers(self, ids: list[str]) -> None: ...
    @abstractmethod
    def get_coordinator_endpoint(self) -> str: ...


class LocalProvider(CloudProvider):
    def __init__(self, coordinator: str = "127.0.0.1:50051"):
        self._coord = coordinator
    def launch_workers(self, count, instance_type="local"):
        return [WorkerHandle(f"local-{i}", f"127.0.0.1:{50052+i}", instance_type) for i in range(count)]
    def terminate_workers(self, ids):
        pass
    def get_coordinator_endpoint(self):
        return self._coord


def get_provider(name: str = "local", **kw) -> CloudProvider:
    name = (name or "local").lower()
    if name in ("local", "docker"):
        return LocalProvider(**kw)
    raise ValueError(f"unknown cloud provider: {name}")


__all__ = ["CloudProvider", "LocalProvider", "WorkerHandle", "get_provider"]
