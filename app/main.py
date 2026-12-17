from fastapi import FastAPI

from app.api.routes import router
from app.db import init_db


app = FastAPI(title="SIRIUS CAPITAL Phase 0", version="0.1.0")
app.include_router(router)


@app.on_event("startup")
def startup():
    init_db()
