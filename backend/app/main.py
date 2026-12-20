"""应用入口。"""
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import feishu_service
from .api import router
from .ai_service import AiError
from .db import Base, SessionLocal, enable_wal, engine
from .migrate import ensure_defaults, ensure_schema
from .routers.ai import router as ai_router
from .routers.feishu import router as feishu_router
from .routers.inventory import router as inventory_router
from .routers.manufacturing import router as manufacturing_router
from .routers.modules import router as modules_router
from .routers.tax import router as tax_router
from .routers.trade import router as trade_router
from .seed import seed

DIST = Path(__file__).resolve().parent.parent.parent / "frontend" / "dist"


@asynccontextmanager
async def lifespan(app: FastAPI):
    enable_wal()
    Base.metadata.create_all(engine)
    ensure_schema()
    db = SessionLocal()
    try:
        seed(db)
        ensure_defaults(db)
    finally:
        db.close()
    feishu_service.manager.start()
    try:
        yield
    finally:
        feishu_service.manager.stop()


app = FastAPI(title="AccuCount 账务系统", version="0.8.1", lifespan=lifespan)
app.include_router(router)
app.include_router(modules_router)
app.include_router(inventory_router)
app.include_router(trade_router)
app.include_router(manufacturing_router)
app.include_router(tax_router)
app.include_router(ai_router)
app.include_router(feishu_router)


@app.exception_handler(AiError)
async def ai_error_handler(_request, exc: AiError):
    return JSONResponse({"detail": str(exc)}, status_code=getattr(exc, "status_code", 400))


@app.get("/api/health")
def health():
    return {"ok": True, "version": app.version, "frontend": DIST.exists()}


if DIST.exists():
    assets = DIST / "assets"
    if assets.exists():
        app.mount("/assets", StaticFiles(directory=assets), name="assets")

    @app.get("/{full_path:path}")
    def spa(full_path: str):
        if full_path.startswith("api/"):
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        # 仅允许返回 dist 目录内的真实文件，防止 ../ 路径穿越读取数据文件
        dist_root = DIST.resolve()
        target = (DIST / full_path).resolve()
        if full_path and target.is_relative_to(dist_root) and target.is_file():
            return FileResponse(target)
        return FileResponse(DIST / "index.html")
