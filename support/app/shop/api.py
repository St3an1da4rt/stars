"""HTTP API прототипа кофейни (/api/shop/...). Данные — смоделированные, см. service.py."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.auth import create_token, require_user
from app.shop.service import ShopError, shop

router = APIRouter(prefix="/api/shop")


def _http(exc: ShopError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail=exc.message)


def _user_out(user) -> dict:
    return {"id": user.id, "name": user.name, "phone": user.phone, "email": user.email,
            "guest": user.guest}


def _order_out(order) -> dict:
    return {
        "id": order.id, "status": order.status(), "eta_minutes": order.eta_minutes(),
        "items": order.items, "total": order.total,
        "bonus_spent": order.bonus_spent, "bonus_earned": order.bonus_earned,
        "created_at": order.created_at,
    }


class SmsRequest(BaseModel):
    phone: str
    mode: str = Field(default="login", pattern="^(login|register)$")


class SmsVerify(BaseModel):
    phone: str
    code: str
    mode: str = Field(default="login", pattern="^(login|register)$")
    name: str | None = None


class PasswordLogin(BaseModel):
    email: str
    password: str


class OrderItem(BaseModel):
    id: str
    qty: int


class OrderIn(BaseModel):
    items: list[OrderItem]
    use_bonus: bool = False


@router.get("/menu")
async def menu():
    return {"items": shop.menu()}


@router.post("/auth/sms/request")
async def sms_request(body: SmsRequest):
    try:
        phone = shop.request_code(body.phone, body.mode)
    except ShopError as exc:
        raise _http(exc)
    # В прототипе код фиксированный; в ответе отдаём только маску номера
    return {"sent": True, "phone_masked": f"{phone[:4]} *** ** {phone[-2:]}"}


@router.post("/auth/sms/verify")
async def sms_verify(body: SmsVerify):
    try:
        user = shop.verify_code(body.phone, body.code, body.mode, body.name)
    except ShopError as exc:
        raise _http(exc)
    return {"token": create_token(user.id), "user": _user_out(user)}


@router.post("/auth/password")
async def password_login(body: PasswordLogin):
    try:
        user = shop.password_login(body.email, body.password)
    except ShopError as exc:
        raise _http(exc)
    return {"token": create_token(user.id), "user": _user_out(user)}


@router.post("/auth/guest")
async def guest_login():
    user = shop.guest()
    return {"token": create_token(user.id), "user": _user_out(user)}


@router.get("/me")
async def me(user_id: str = Depends(require_user)):
    user = shop.get_user(user_id)
    if not user:
        raise HTTPException(status_code=401, detail="Аккаунт не найден")
    return {"user": _user_out(user)}


@router.get("/loyalty")
async def loyalty(user_id: str = Depends(require_user)):
    if not shop.get_user(user_id):
        raise HTTPException(status_code=401, detail="Аккаунт не найден")
    return shop.loyalty(user_id)


@router.get("/orders")
async def orders(user_id: str = Depends(require_user)):
    return {"items": [_order_out(o) for o in shop.orders(user_id)]}


@router.post("/orders", status_code=201)
async def create_order(body: OrderIn, user_id: str = Depends(require_user)):
    try:
        order = shop.create_order(user_id, [i.model_dump() for i in body.items], body.use_bonus)
    except ShopError as exc:
        raise _http(exc)
    return _order_out(order)
