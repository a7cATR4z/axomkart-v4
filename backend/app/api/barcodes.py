from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from app.db.deps import get_db
from app.services import catalog

router = APIRouter(tags=["barcodes"])


class BarcodeIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    barcode: str = Field(min_length=1)          # text, so leading zeros are kept


@router.get("/api/items/{item_id}/barcodes")
def list_barcodes(item_id: int, db=Depends(get_db)):
    return catalog.list_barcodes(db, item_id)


@router.post("/api/items/{item_id}/barcodes", status_code=201)
def add_barcode(item_id: int, body: BarcodeIn, db=Depends(get_db)):
    return catalog.add_barcode(db, item_id, body.barcode)


@router.get("/api/barcodes/{barcode}")
def find_barcode(barcode: str, db=Depends(get_db)):
    return catalog.find_by_barcode(db, barcode)
