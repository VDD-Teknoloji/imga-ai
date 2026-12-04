from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Protocol

from imga_api.services.connector_page_store import ConnectorPageStore
from imga_api.services.intelligence_schemas import CustomerProfile
from imga_api.services.source_record import SourceRecord


@dataclass(slots=True)
class ConnectorResult:
    records: list[SourceRecord] = field(default_factory=list)
    partial: bool = False
    truncated: bool = False
    errors: dict[str, str] = field(default_factory=dict)
    skipped_invalid: int = 0
    cursors: dict[str, object] = field(default_factory=dict)
    profiles: list[CustomerProfile] = field(default_factory=list)
    has_more: bool = False
    known_counts: dict[str, int] = field(default_factory=dict)


class ConnectorAdapter(Protocol):
    def __call__(
        self, store: ConnectorPageStore, ensure_current: Callable[[], Awaitable[None]]
    ) -> Awaitable[ConnectorResult]: ...
