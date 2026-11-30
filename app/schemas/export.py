from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format: Literal["json", "csv"]
    category: str | None = Field(
        default=None, min_length=2, max_length=40,
        pattern=r"^[a-z0-9-]+$",
    )


class ExportJob(ExportRequest):
    export_id: UUID


class ExportAccepted(BaseModel):
    export_id: UUID
    filename: str
    status: Literal["queued"] = "queued"
