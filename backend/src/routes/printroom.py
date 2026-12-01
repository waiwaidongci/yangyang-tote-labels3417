from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from src.cache import write_allowed
from src.enums import DispatchState, Role
from src.errors import Problem
from src.principal import current_user, require
from src.schemas.withdrawals import DispatchItem, DispatchResult, ReadbackItem, ReceiptInput
from src.services import printroom


router = APIRouter(prefix="/print-dispatches", tags=["Print-room handoff"])


@router.post("/from-run/{run_id}", response_model=DispatchResult, status_code=201)
def dispatch_run(
    run_id: UUID,
    user=Depends(require(Role.PRINTROOM)),
):
    if not write_allowed(f"dispatch:{user['id']}", 30):
        raise Problem(429, "dispatch_limited", "Dispatch quota reached.")
    return printroom.dispatch(run_id, user["id"])


@router.get("", response_model=list[DispatchItem])
def list_orders(
    state: DispatchState | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return printroom.list_orders(state, limit, offset)


@router.put("/{dispatch_id}/receipt", response_model=ReadbackItem)
def receive(
    dispatch_id: UUID,
    data: ReceiptInput,
    user=Depends(require(Role.PRINTROOM)),
):
    if not write_allowed(f"receipt:{user['id']}", 40):
        raise Problem(429, "receipt_limited", "Receipt quota reached.")
    return printroom.receive(dispatch_id, data.note, user["id"])


@router.get("/{dispatch_id}/readback", response_model=ReadbackItem)
def readback(
    dispatch_id: UUID,
    _user=Depends(current_user),
):
    return printroom.readback(dispatch_id)
