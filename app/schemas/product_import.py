from pydantic import BaseModel, ConfigDict, Field

from app.schemas.product import ProductCreate


class ImportProduct(ProductCreate):
    model_config = ConfigDict(extra="forbid")


class ImportRequest(BaseModel):
    items: list[dict] = Field(min_length=1, max_length=100)
