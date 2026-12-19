from contextlib import asynccontextmanager
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pathlib import Path

from app.api.auth import router as auth_router
from app.api.batches import router as batches_router
from app.api.bills import router as bills_router
from app.api.customer_receipts import router as customer_receipts_router
from app.api.customers import router as customers_router
from app.api.barcodes import router as barcodes_router
from app.api.items import router as items_router
from app.api.migration import router as migration_router
from app.api.opening import router as opening_router
from app.api.payables import router as payables_router
from app.api.purchase_returns import router as purchase_returns_router
from app.api.purchases import router as purchases_router
from app.api.returns import router as returns_router
from app.api.receivables import router as receivables_router
from app.api.reconciliation import router as reconciliation_router
from app.api.reports import router as reports_router
from app.api.security import install_security, require_user
from app.api.stock import router as stock_router
from app.api.stock_adjustments import router as stock_adjustments_router
from app.api.day_close import router as day_close_router
from app.api.cash_movements import router as cash_movements_router
from app.api.company_profile import router as company_profile_router
from app.api.period_lock import router as period_lock_router
from app.api.gst import router as gst_router
from app.api.gst_uqc import router as gst_uqc_router
from app.api.fy_close import router as fy_close_router
from app.api.expenses import router as expenses_router
from app.api.profit_and_loss import router as profit_and_loss_router
from app.api.supplier_payments import router as supplier_payments_router
from app.api.suppliers import router as suppliers_router
from app.api.system import router as system_router
from app.api.users import router as users_router
from app.db.engine import configured_database_url
from app.services.errors import ServiceError
from app.services.schema_guard import require_current_revision


@asynccontextmanager
async def lifespan(_app: FastAPI):
    require_current_revision(configured_database_url())
    yield


app = FastAPI(title="AxomKart V4 API", lifespan=lifespan)
install_security(app)                 # loopback host check + CSRF header/origin check for unsafe /api requests


@app.exception_handler(ServiceError)
async def service_error_handler(_request: Request, exc: ServiceError):
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


# Public: health and the login routes. Everything else needs a logged-in user (checked before the request body is read).
PROTECTED = [Depends(require_user)]
app.include_router(system_router)
app.include_router(auth_router)
app.include_router(users_router, dependencies=PROTECTED)
app.include_router(items_router, dependencies=PROTECTED)
app.include_router(barcodes_router, dependencies=PROTECTED)
app.include_router(opening_router, dependencies=PROTECTED)
app.include_router(customers_router, dependencies=PROTECTED)
app.include_router(suppliers_router, dependencies=PROTECTED)
app.include_router(purchases_router, dependencies=PROTECTED)
app.include_router(purchase_returns_router, dependencies=PROTECTED)
app.include_router(stock_router, dependencies=PROTECTED)
app.include_router(stock_adjustments_router, dependencies=PROTECTED)
app.include_router(day_close_router, dependencies=PROTECTED)
app.include_router(cash_movements_router, dependencies=PROTECTED)
app.include_router(company_profile_router, dependencies=PROTECTED)
app.include_router(period_lock_router, dependencies=PROTECTED)
app.include_router(gst_router, dependencies=PROTECTED)
app.include_router(gst_uqc_router, dependencies=PROTECTED)
app.include_router(fy_close_router, dependencies=PROTECTED)
app.include_router(batches_router, dependencies=PROTECTED)
app.include_router(supplier_payments_router, dependencies=PROTECTED)
app.include_router(payables_router, dependencies=PROTECTED)
app.include_router(bills_router, dependencies=PROTECTED)
app.include_router(returns_router, dependencies=PROTECTED)
app.include_router(customer_receipts_router, dependencies=PROTECTED)
app.include_router(receivables_router, dependencies=PROTECTED)
app.include_router(migration_router, dependencies=PROTECTED)
app.include_router(reconciliation_router, dependencies=PROTECTED)
app.include_router(reports_router, dependencies=PROTECTED)
app.include_router(expenses_router, dependencies=PROTECTED)
app.include_router(profit_and_loss_router, dependencies=PROTECTED)

frontend_dir = Path(__file__).resolve().parents[2] / "frontend"
if frontend_dir.is_dir():
    app.mount("/", StaticFiles(directory=frontend_dir, html=True), name="frontend")
