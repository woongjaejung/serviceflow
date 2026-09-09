from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True)
class Actor:
    tenant_id: UUID
    customer_id: UUID


@dataclass(frozen=True)
class ActionRequest:
    kind: str
    asset_id: UUID
    slot_id: UUID | None = None
    booking_id: UUID | None = None


@dataclass
class DomainError(Exception):
    code: str
    message: str
    status_code: int
