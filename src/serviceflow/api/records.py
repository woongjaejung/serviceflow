from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, StringConstraints
from sqlalchemy import select
from sqlalchemy.orm import Session

from serviceflow.db.models import DevRecord
from serviceflow.db.session import get_session

router = APIRouter(prefix="/api/dev/records", tags=["local synthetic records"])
DatabaseSession = Annotated[Session, Depends(get_session)]


class RecordInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class RecordOutput(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    note: str
    created_at: datetime


@router.post("", response_model=RecordOutput, status_code=201)
def create_record(payload: RecordInput, session: DatabaseSession) -> DevRecord:
    record = DevRecord(note=payload.note)
    session.add(record)
    session.commit()
    session.refresh(record)
    return record


@router.get("", response_model=list[RecordOutput])
def list_records(session: DatabaseSession) -> list[DevRecord]:
    query = select(DevRecord).order_by(DevRecord.created_at.desc(), DevRecord.id.desc()).limit(50)
    return list(session.scalars(query))


@router.get("/{record_id}", response_model=RecordOutput)
def get_record(record_id: UUID, session: DatabaseSession) -> DevRecord:
    record = session.get(DevRecord, record_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Record not found")
    return record
