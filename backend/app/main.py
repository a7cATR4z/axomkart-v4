from fastapi import FastAPI

from app.api.system import router as system_router

app = FastAPI(title="AxomKart V4 API")
app.include_router(system_router)
