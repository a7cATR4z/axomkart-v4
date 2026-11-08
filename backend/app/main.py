from fastapi import FastAPI

from app.api.customers import router as customers_router
from app.api.items import router as items_router
from app.api.suppliers import router as suppliers_router
from app.api.system import router as system_router
from app.api.users import router as users_router

app = FastAPI(title="AxomKart V4 API")
app.include_router(system_router)
app.include_router(users_router)
app.include_router(items_router)
app.include_router(customers_router)
app.include_router(suppliers_router)
