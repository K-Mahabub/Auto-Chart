"""Jinja2 setup shared by all routers."""
from decimal import Decimal

from fastapi import Request
from fastapi.templating import Jinja2Templates

from app.config import BASE_DIR, get_settings
from app.security import csrf_token

templates = Jinja2Templates(directory=str(BASE_DIR / "app" / "templates"))


def money(v) -> str:
    if v is None:
        return ""
    return f"{Decimal(v):,.2f}".rstrip("0").rstrip(".")


templates.env.filters["money"] = money
templates.env.globals["app_name"] = get_settings().app_name


def render(request: Request, name: str, status_code: int = 200, **ctx):
    ctx.setdefault("flash", request.session.pop("flash", None))
    ctx["csrf"] = csrf_token(request)
    return templates.TemplateResponse(request, name, ctx, status_code=status_code)


def flash(request: Request, message: str, kind: str = "success") -> None:
    request.session["flash"] = {"message": message, "kind": kind}
