"""Действия поверх mock-API заказов. user_id берётся только из JWT."""
import os

import httpx

_BASE = os.getenv("ORDERS_API_URL", "http://localhost:8001")


async def get_order_status(user_id: str) -> str:
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            r = await client.get(f"{_BASE}/orders/active", params={"user_id": user_id})
            if r.status_code == 404:
                return "У вас нет активных заказов."
            r.raise_for_status()
            d = r.json()
            eta = d.get("eta", "неизвестно")
            return f"Ваш заказ #{d['id']}: {d['status']}. Ожидаемое время готовности: {eta}."
    except httpx.HTTPError:
        return "Не удалось получить статус заказа. Попробуйте позже."


async def get_bonus_balance(user_id: str) -> str:
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            r = await client.get(f"{_BASE}/bonuses", params={"user_id": user_id})
            r.raise_for_status()
            d = r.json()
            return f"Ваш баланс бонусов: {d['balance']} бонусных рублей."
    except httpx.HTTPError:
        return "Не удалось получить баланс бонусов. Попробуйте позже."
