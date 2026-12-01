from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from src.enums import DispatchState


class WithdrawalInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    label_sign: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    reason: str = Field(min_length=8, max_length=600)


class WithdrawnItem(BaseModel):
    label_sign: str
    reason: str
    created_at: datetime


class WithdrawalResult(BaseModel):
    withdrawn: WithdrawnItem
    created: bool
    affected_runs: int
    stopped_dispatches: int


class DispatchItem(BaseModel):
    id: UUID
    run_id: UUID
    label_sign: str
    recommendation: str
    accepted_f1: float
    state: DispatchState
    created_at: datetime
    received_at: datetime | None
    receipt_note: str | None


class DispatchResult(BaseModel):
    run_id: UUID
    accepted_f1: float
    created: int
    dispatches: list[DispatchItem]


class ReceiptInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    note: str = Field(min_length=8, max_length=600)


class ReadbackItem(BaseModel):
    id: UUID
    run_id: UUID
    label_sign: str
    recommendation: str
    accepted_f1: float
    state: DispatchState
    created_at: datetime
    received_at: datetime
    receipt_note: str
    acceptance_metric: str
    acceptance_operator: str
    acceptance_threshold: float


class WithdrawnList(BaseModel):
    total: int
    offset: int
    items: list[WithdrawnItem]
