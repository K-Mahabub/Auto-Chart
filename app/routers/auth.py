"""Owner registration / login."""
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Shop, User
from app.security import hash_password, verify_csrf, verify_password
from app.templating import render

router = APIRouter(tags=["auth"])


@router.get("/login")
def login_page(request: Request):
    if request.session.get("uid"):
        return RedirectResponse("/", 303)
    return render(request, "auth/login.html")


@router.post("/login", dependencies=[Depends(verify_csrf)])
def login(request: Request, email: str = Form(...), password: str = Form(...), db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.email == email.strip().lower()))
    if not user or not verify_password(password, user.password_hash):
        return render(request, "auth/login.html", 400, error="Wrong email or password", email=email)
    request.session.clear()
    request.session["uid"] = user.id
    return RedirectResponse("/", 303)


@router.get("/register")
def register_page(request: Request):
    return render(request, "auth/register.html")


@router.post("/register", dependencies=[Depends(verify_csrf)])
def register(request: Request, name: str = Form(...), shop_name: str = Form(...), email: str = Form(...),
             password: str = Form(...), db: Session = Depends(get_db)):
    email = email.strip().lower()
    ctx = {"name": name, "shop_name": shop_name, "email": email}
    if len(password) < 8:
        return render(request, "auth/register.html", 400, error="Password must be at least 8 characters", **ctx)
    if "@" not in email:
        return render(request, "auth/register.html", 400, error="Enter a valid email", **ctx)
    if db.scalar(select(User.id).where(User.email == email)):
        return render(request, "auth/register.html", 400, error="An account with this email already exists", **ctx)
    user = User(email=email, name=name.strip(), password_hash=hash_password(password))
    user.shop = Shop(name=shop_name.strip() or "My Shop")
    db.add(user)
    db.commit()
    request.session.clear()
    request.session["uid"] = user.id
    return RedirectResponse("/", 303)


@router.post("/logout", dependencies=[Depends(verify_csrf)])
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", 303)
