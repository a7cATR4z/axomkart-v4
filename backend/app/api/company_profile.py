"""Owner-managed shop identity stored in the existing settings table."""
import re

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.api.security import Principal, require_owner
from app.db.deps import get_db
from app.services.db import Db
from app.services.c6_support import audit
from app.services.ledger import atomic

router = APIRouter(prefix="/api/company-profile", tags=["company-profile"])

PROFILE_KEYS = (
    "shop_name", "shop_address", "shop_gstin", "shop_gst_state_code",
    "shop_phone", "shop_email", "shop_tagline", "shop_fssai",
)


class CompanyProfileIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    shop_name: str = Field(min_length=1, max_length=120)
    shop_address: str = Field(default="", max_length=500)
    shop_gstin: str = Field(default="", max_length=15)
    shop_gst_state_code: str = Field(default="18", min_length=2, max_length=2, pattern=r"^[0-9]{2}$")
    shop_phone: str = Field(default="", max_length=30)
    shop_email: str = Field(default="", max_length=254)
    shop_tagline: str = Field(default="", max_length=120)
    shop_fssai: str = Field(default="", max_length=30)

    @field_validator("shop_gstin")
    @classmethod
    def validate_gstin_shape(cls, value: str) -> str:
        value = value.upper()
        if value and not re.fullmatch(r"[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]", value):
            raise ValueError("Enter a GSTIN in the standard 15-character format.")
        return value

    @field_validator("shop_email")
    @classmethod
    def validate_email_shape(cls, value: str) -> str:
        if value and not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value):
            raise ValueError("Enter a valid email address or leave it blank.")
        return value

    @model_validator(mode="after")
    def state_matches_gstin(self):
        if self.shop_gstin and self.shop_gstin[:2] != self.shop_gst_state_code:
            raise ValueError("GSTIN state code must match the selected shop GST state code.")
        return self


def _read(db: Db) -> dict:
    values = {row["key"]: row["value"] for row in db.all(
        "SELECT key, value FROM settings WHERE key IN (" + ", ".join(f":k{i}" for i in range(len(PROFILE_KEYS))) + ")",
        {f"k{i}": key for i, key in enumerate(PROFILE_KEYS)},
    )}
    return {key: values.get(key, "") for key in PROFILE_KEYS}


@router.get("")
def get_company_profile(db=Depends(get_db)):
    return _read(db)


@router.put("")
def update_company_profile(body: CompanyProfileIn, user: Principal = Depends(require_owner), db=Depends(get_db)):
    values = body.model_dump()
    with atomic(db, immediate=True):
        for key, value in values.items():
            db.execute(
                "INSERT INTO settings(key, value) VALUES (:key, :value) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                {"key": key, "value": value},
            )
        audit(
            db,
            user_id=user.id,
            action="company_profile_updated",
            reference="company-profile",
            details={"updated_keys": sorted(values)},
        )
    return {**values, "updated_by": user.name}
