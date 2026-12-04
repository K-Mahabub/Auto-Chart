"""Product catalogue CRUD with image upload."""
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import or_, select
from sqlalchemy.orm import Session
from starlette.datastructures import UploadFile

from app.db import get_db
from app.models import Product, ProductImage, Shop
from app.security import current_shop, verify_csrf
from app.services import image_match
from app.services.media import delete_media_file, embed_product_images, save_product_image
from app.templating import flash, render

router = APIRouter(prefix="/products", tags=["products"])


def _split(v: str) -> list[str]:
    return [x.strip() for x in (v or "").replace("\n", ",").split(",") if x.strip()]


def _get(db: Session, shop: Shop, pid: int) -> Product:
    p = db.get(Product, pid)
    if p is None or p.shop_id != shop.id:
        raise HTTPException(404, "Product not found")
    return p


@router.get("")
def list_products(request: Request, q: str = "", shop: Shop = Depends(current_shop), db: Session = Depends(get_db)):
    stmt = select(Product).where(Product.shop_id == shop.id)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(Product.sku.ilike(like), Product.name.ilike(like)))
    products = db.scalars(stmt.order_by(Product.id.desc())).all()
    return render(request, "products/list.html", shop=shop, products=products, q=q, active="products")


@router.get("/new")
def new_product(request: Request, shop: Shop = Depends(current_shop)):
    return render(request, "products/form.html", shop=shop, product=None, active="products")


@router.get("/{pid}")
def edit_product(pid: int, request: Request, shop: Shop = Depends(current_shop), db: Session = Depends(get_db)):
    return render(request, "products/form.html", shop=shop, product=_get(db, shop, pid), active="products")


async def _save(request: Request, background: BackgroundTasks, shop: Shop, db: Session, product: Product | None):
    form = await request.form()
    errors = []
    sku = str(form.get("sku", "")).strip()
    name = str(form.get("name", "")).strip()
    try:
        price = Decimal(str(form.get("price", "")).strip())
        if price < 0:
            raise InvalidOperation
    except InvalidOperation:
        errors.append("Price must be a valid number")
        price = Decimal("0")
    try:
        stock = int(str(form.get("stock", "0")).strip() or 0)
    except ValueError:
        errors.append("Stock must be a whole number"); stock = 0
    if not sku:
        errors.append("Product code (SKU) is required")
    if not name:
        errors.append("Name is required")
    dup = db.scalar(select(Product.id).where(Product.shop_id == shop.id, Product.sku == sku))
    if sku and dup and (product is None or dup != product.id):
        errors.append(f"Another product already uses code {sku}")

    values = dict(sku=sku, name=name, price=price, stock=stock,
                  description=str(form.get("description", "")).strip(),
                  sizes=_split(str(form.get("sizes", ""))), colors=_split(str(form.get("colors", ""))),
                  variations=_split(str(form.get("variations", ""))),
                  discount_note=str(form.get("discount_note", "")).strip()[:500],
                  is_active=form.get("is_active") == "on")
    if errors:
        return render(request, "products/form.html", 400, shop=shop, product=product, form=values,
                      errors=errors, active="products")

    if product is None:
        product = Product(shop_id=shop.id, **values)
        db.add(product)
    else:
        for k, v in values.items():
            setattr(product, k, v)
    db.flush()

    new_ids, upload_errors = [], []
    for f in form.getlist("images"):
        if isinstance(f, UploadFile) and f.filename:
            try:
                rel = save_product_image(shop.id, await f.read())
            except ValueError as e:
                upload_errors.append(f"{f.filename}: {e}")
                continue
            img = ProductImage(product_id=product.id, path=rel)
            db.add(img); db.flush(); new_ids.append(img.id)
    db.commit()
    image_match.invalidate(shop.id)
    if new_ids:
        background.add_task(embed_product_images, new_ids)
    if upload_errors:
        flash(request, "Saved, but some images were skipped: " + "; ".join(upload_errors), "error")
    else:
        flash(request, f"Product {product.sku} saved")
    return RedirectResponse(f"/products/{product.id}", 303)


@router.post("/new", dependencies=[Depends(verify_csrf)])
async def create_product(request: Request, background: BackgroundTasks, shop: Shop = Depends(current_shop),
                         db: Session = Depends(get_db)):
    return await _save(request, background, shop, db, None)


@router.post("/{pid}", dependencies=[Depends(verify_csrf)])
async def update_product(pid: int, request: Request, background: BackgroundTasks,
                         shop: Shop = Depends(current_shop), db: Session = Depends(get_db)):
    return await _save(request, background, shop, db, _get(db, shop, pid))


@router.post("/{pid}/delete", dependencies=[Depends(verify_csrf)])
def delete_product(pid: int, request: Request, shop: Shop = Depends(current_shop), db: Session = Depends(get_db)):
    p = _get(db, shop, pid)
    paths = [i.path for i in p.images]
    db.delete(p)
    db.commit()
    for path in paths:
        delete_media_file(path)
    image_match.invalidate(shop.id)
    flash(request, f"Product {p.sku} deleted")
    return RedirectResponse("/products", 303)


@router.post("/{pid}/images/{iid}/delete", dependencies=[Depends(verify_csrf)])
def delete_image(pid: int, iid: int, request: Request, shop: Shop = Depends(current_shop),
                 db: Session = Depends(get_db)):
    p = _get(db, shop, pid)
    img = db.get(ProductImage, iid)
    if img is None or img.product_id != p.id:
        raise HTTPException(404)
    path = img.path
    db.delete(img)
    db.commit()
    delete_media_file(path)
    image_match.invalidate(shop.id)
    return RedirectResponse(f"/products/{pid}", 303)
