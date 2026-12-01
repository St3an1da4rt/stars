"""Действия бота поверх прототипа кофейни. user_id берётся только из JWT, никогда из текста."""
from app.shop.service import shop


async def get_order_status(user_id: str) -> str:
    user = shop.get_user(user_id)
    if user is None or user.guest:
        return "Чтобы узнать статус заказа, войдите в аккаунт."
    order = shop.active_order(user_id)
    if order is None:
        return "У вас нет активных заказов."
    if order.status() == "accepted":
        state = "принят"
    else:
        state = "готовится"
    return f"Ваш заказ #{order.id}: {state}. Примерное время готовности: {order.eta_minutes()} мин."


async def get_bonus_balance(user_id: str) -> str:
    user = shop.get_user(user_id)
    if user is None or user.guest:
        return "Баланс бонусов доступен после входа в аккаунт."
    return f"Ваш баланс бонусов: {shop.bonus_balance(user_id)} бонусных рублей."
