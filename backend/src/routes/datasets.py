from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from starlette.concurrency import run_in_threadpool

from src.cache import write_allowed
from src.domain.contract import RESOURCE
from src.enums import Role
from src.errors import Problem
from src.principal import current_user, require
from src.schemas.datasets import DatasetDetail, DatasetInput, DatasetItem
from src.schemas.withdrawals import WithdrawalInput, WithdrawalResult, WithdrawnList
from src.services import csv_ingest, datasets, withdrawals


router = APIRouter(prefix=f"/{RESOURCE}", tags=["Observation batches"])


@router.get("", response_model=list[DatasetItem])
def list_batches(
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return datasets.list_batches(limit, offset)


@router.post("/withdrawals", response_model=WithdrawalResult, status_code=200)
def withdraw_label(
    data: WithdrawalInput,
    user=Depends(require(Role.ANALYST)),
):
    if not write_allowed(f"withdraw:{user['id']}", 20):
        raise Problem(429, "withdraw_limited", "Withdrawal quota reached.")
    return withdrawals.withdraw(data.label_sign, data.reason, user["id"])


@router.get("/withdrawals", response_model=WithdrawnList)
def list_withdrawals(
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    items = withdrawals.list_withdrawn(limit, offset)
    return {"total": len(items), "offset": offset, "items": items}


@router.post("", response_model=DatasetItem, status_code=201)
def ingest(data: DatasetInput, user=Depends(require(Role.ANALYST))):
    if not write_allowed(f"ingest:{user['id']}", 12):
        raise Problem(429, "ingest_limited", "Ingestion quota reached.")
    return datasets.ingest(data, user["id"])


@router.post("/csv", response_model=DatasetItem, status_code=201, openapi_extra={
    "requestBody": {"required": True, "content": {"text/csv": {"schema": {"type": "string", "format": "binary"}}}},
})
async def ingest_csv(
    request: Request,
    name: Annotated[str, Query(min_length=3, max_length=120)],
    user=Depends(require(Role.ANALYST)),
):
    if request.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "text/csv":
        raise Problem(415, "invalid_media_type", "CSV ingestion requires text/csv.")
    if not await run_in_threadpool(write_allowed, f"ingest:{user['id']}", 12):
        raise Problem(429, "ingest_limited", "Ingestion quota reached.")
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > 5_000_000:
            raise Problem(413, "body_limit", "Maximum request body is 5 MB.")
        content.extend(chunk)
    payload = await run_in_threadpool(csv_ingest.read_upload, name, bytes(content))
    return await run_in_threadpool(datasets.ingest, payload, user["id"])


@router.get("/{dataset_id}", response_model=DatasetDetail)
def inspect(dataset_id: UUID, _user=Depends(current_user)):
    return datasets.detail(dataset_id)
