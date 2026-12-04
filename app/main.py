"""FastAPI application entry point: `uvicorn app.main:app`."""
import logging

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from app.config import BASE_DIR, get_settings
from app.routers import auth, conversations, dashboard, facebook, orders, products, settings, webhook
from app.security import LoginRequired

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
# httpx logs full request URLs at INFO, which include client_secret and access tokens.
logging.getLogger("httpx").setLevel(logging.WARNING)

s = get_settings()
s.media_dir.mkdir(parents=True, exist_ok=True)

app = FastAPI(title=s.app_name, docs_url=None, redoc_url=None)
app.add_middleware(SessionMiddleware, secret_key=s.secret_key, session_cookie="autochat_session",
                   same_site="lax", https_only=s.base_url.startswith("https"), max_age=14 * 24 * 3600)

app.mount("/static", StaticFiles(directory=BASE_DIR / "app" / "static"), name="static")
app.mount("/media", StaticFiles(directory=s.media_dir), name="media")

for r in (webhook, auth, dashboard, products, orders, conversations, settings, facebook):
    app.include_router(r.router)


@app.exception_handler(LoginRequired)
async def _login_required(request: Request, exc: LoginRequired):
    return RedirectResponse("/login", 303)


@app.get("/healthz", include_in_schema=False)
def healthz():
    return {"ok": True}
