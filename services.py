from __future__ import annotations

import hashlib
import json
import re
import secrets
import uuid
from math import asin, cos, radians, sin, sqrt
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.models import ApiToken, CartItem, Confirmation, Dish, Order, Restaurant, User

ORDER_STATES = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]


def token_hash(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def issue_token(db: Session, user: User) -> str:
    raw = secrets.token_urlsafe(32)
    db.add(ApiToken(token_hash=token_hash(raw), user_id=user.id))
    db.commit()
    return raw


def user_from_token(db: Session, raw: str | None) -> User:
    if not raw:
        raise HTTPException(401, "Bearer token required")
    row = db.get(ApiToken, token_hash(raw))
    if not row:
        raise HTTPException(401, "Invalid bearer token")
    user = db.get(User, row.user_id)
    if not user:
        raise HTTPException(401, "Unknown token owner")
    return user


def normalized(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return ", ".join(str(v) for v in value)
    return str(value).strip()


def to_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    return normalized(value).casefold() in {"true", "yes", "1", "veg", "vegetarian", "jain"}


ALIASES = {"peanuts": {"peanut"}, "groundnut": {"peanut"}, "milk": {"dairy"}, "lactose": {"dairy"},
           "nuts": {"peanut", "treenut"}, "nut": {"peanut", "treenut"}, "treenuts": {"treenut"},
           "eggs": {"egg"}, "wheat": {"gluten"}, "soya": {"soy"}, "seafood": {"shellfish"}}


def canon(values) -> set[str]:
    terms = [re.sub(r"[^a-z]", "", str(v).casefold()) for v in values or []]
    return {c for t in terms if t for c in ALIASES.get(t, {t})}


def dish_safe(user: User, dish: Dish) -> bool:
    diet = user.diet.casefold()
    if diet in {"veg", "jain", "eggetarian"} and not dish.is_veg:
        return False
    if diet == "veg" and dish.veg_type == "egg":
        return False
    if diet == "jain" and not dish.jain_friendly:
        return False
    allergen_terms = canon(user.allergens)
    dish_allergens = canon(dish.allergens)
    text = re.sub(r"[^a-z0-9]", "", f"{dish.name} {dish.description}".casefold())
    if allergen_terms.intersection(dish_allergens):
        return False
    # Fail closed when an allergen is explicitly mentioned in free-text dish content.
    if any(term in text for term in allergen_terms):
        return False
    return True


CITY_CENTERS = {
    "bengaluru": (12.9716, 77.5946), "mumbai": (19.0760, 72.8777),
    "delhi": (28.6139, 77.2090), "hyderabad": (17.3850, 78.4867),
    "chennai": (13.0827, 80.2707), "pune": (18.5204, 73.8567),
}


def eta_minutes(restaurant: Restaurant, dish: Dish, user: User | None = None) -> int:
    # Use restaurant coordinates against a city-center proxy, or an explicit "lat,lng" address.
    origin = CITY_CENTERS.get((user.city if user else restaurant.city).casefold())
    if user and user.address:
        match = re.search(r"(-?\d{1,2}\.\d+)\s*,\s*(-?\d{1,3}\.\d+)", user.address)
        if match:
            origin = (float(match.group(1)), float(match.group(2)))
    if origin and restaurant.lat and restaurant.lng:
        lat1, lon1, lat2, lon2 = map(radians, [origin[0], origin[1], restaurant.lat, restaurant.lng])
        dlat, dlon = lat2 - lat1, lon2 - lon1
        a = sin(dlat / 2) ** 2 + cos(lat1) * cos(lat2) * sin(dlon / 2) ** 2
        distance = 6371 * 2 * asin(sqrt(a))
    else:
        distance = max(0, restaurant.distance_km)
    # Delivery travel is modeled at an average 20 km/h plus a 5-minute handoff buffer.
    return int(dish.prep_time + distance * 3 + 5)


def restaurant_dict(r: Restaurant, best_eta: int | None = None) -> dict[str, Any]:
    return {
        "id": r.id, "name": r.name, "cuisine": r.cuisine,
        "city": r.city, "rating": r.rating, "is_open": r.is_open,
        "delivery_fee": r.delivery_fee, "distance_km": r.distance_km,
        "open_hours": r.open_hours,
        "delivery_eta_minutes": best_eta,
    }


def dish_dict(d: Dish, r: Restaurant | None = None, user: User | None = None) -> dict[str, Any]:
    return {
        "id": d.id, "restaurant_id": d.restaurant_id,
        "restaurant_name": r.name if r else None, "name": d.name,
        "cuisine": d.cuisine, "price": d.price, "is_veg": d.is_veg,
        "veg_type": d.veg_type,
        "jain_friendly": d.jain_friendly, "spice_level": d.spice_level,
        "allergens": d.allergens or [], "prep_time": d.prep_time,
        "rating": d.rating, "delivery_eta_minutes": eta_minutes(r, d, user) if r else None,
    }


def search_restaurants(db: Session, user: User, *, city: str | None = None,
                       cuisine: str | None = None, vegetarian: bool | None = None,
                       max_price: int | None = None, min_rating: float | None = None,
                       max_eta: int | None = None, query: str | None = None) -> list[dict[str, Any]]:
    city = user.city or city  # never search outside the profile city
    stmt = select(Restaurant).options(joinedload(Restaurant.dishes))
    if city:
        stmt = stmt.where(Restaurant.city.ilike(f"%{city}%"))
    if cuisine:
        stmt = stmt.where(Restaurant.cuisine.ilike(f"%{cuisine}%"))
    if min_rating is not None:
        stmt = stmt.where(Restaurant.rating >= min_rating)
    needle = (query or "").casefold().strip()
    found = []
    for r in db.scalars(stmt).unique():
        affordable = [d for d in r.dishes if dish_safe(user, d)
                      and (vegetarian is None or d.is_veg is vegetarian)
                      and (max_price is None or d.price <= max_price)
                      and d.price + r.delivery_fee <= user.budget]
        if not affordable:
            continue
        eligible = [d for d in affordable
                    if not needle or needle in f"{d.name} {d.description} {d.cuisine}".casefold()]
        if needle and not eligible and needle not in f"{r.name} {r.cuisine}".casefold():
            continue
        etas = [eta_minutes(r, d, user) for d in eligible]
        best_eta = min(etas) if etas else None
        if max_eta is not None and (best_eta is None or best_eta > max_eta):
            continue
        found.append((r, best_eta))
    return [restaurant_dict(r, eta) for r, eta in sorted(found, key=lambda x: (not x[0].is_open, -(x[0].rating or 0), x[1] or 999))]


def get_menu(db: Session, user: User, restaurant_id: str) -> dict[str, Any]:
    r = db.get(Restaurant, restaurant_id)
    if not r or (user.city and r.city.casefold() != user.city.casefold()):
        raise HTTPException(404, "Restaurant not found in your city")
    dishes = db.scalars(select(Dish).where(Dish.restaurant_id == r.id)).all()
    return {"restaurant": restaurant_dict(r), "dishes": [dish_dict(d, r, user) for d in dishes if dish_safe(user, d)]}


def cart_view(db: Session, user: User) -> dict[str, Any]:
    rows = db.execute(select(CartItem, Dish, Restaurant)
                      .join(Dish, CartItem.dish_id == Dish.id)
                      .join(Restaurant, Dish.restaurant_id == Restaurant.id)
                      .where(CartItem.user_id == user.id)).all()
    items = []
    subtotal = 0
    fee = 0
    restaurant_id = None
    for item, dish, restaurant in rows:
        if not dish_safe(user, dish):
            continue
        if not restaurant.is_open:
            continue
        restaurant_id = restaurant.id
        subtotal += dish.price * item.quantity
        fee = restaurant.delivery_fee
        items.append({**dish_dict(dish, restaurant, user), "quantity": item.quantity,
                      "line_total": dish.price * item.quantity})
    return {"items": items, "subtotal": subtotal, "delivery_fee": fee if items else 0,
            "total": subtotal + (fee if items else 0), "restaurant_id": restaurant_id,
            "currency": "INR"}


def add_to_cart(db: Session, user: User, dish_id: str, quantity: int) -> dict[str, Any]:
    if not 0 <= quantity <= 50:
        raise HTTPException(422, "quantity must be 0 to 50")
    if quantity == 0:
        db.query(CartItem).filter(CartItem.user_id == user.id, CartItem.dish_id == dish_id).delete()
        db.commit()
        return cart_view(db, user)
    dish = db.get(Dish, dish_id)
    if not dish:
        raise HTTPException(404, "Dish not found")
    restaurant = db.get(Restaurant, dish.restaurant_id)
    if not restaurant or not restaurant.is_open:
        raise HTTPException(409, "Restaurant is closed and cannot accept orders")
    if user.city and restaurant.city.casefold() != user.city.casefold():
        raise HTTPException(409, "Restaurant is not in your city")
    if not dish_safe(user, dish):
        raise HTTPException(403, "Dish violates this user's diet or allergen profile")
    existing = db.scalars(select(CartItem).where(CartItem.user_id == user.id)).all()
    existing_restaurants = {db.get(Dish, row.dish_id).restaurant_id for row in existing}
    if existing_restaurants and existing_restaurants != {restaurant.id}:
        raise HTTPException(409, "A cart can contain dishes from one restaurant; clear it before switching")
    current_cart = cart_view(db, user)
    projected_total = (current_cart["total"] + dish.price * quantity
                       + (0 if current_cart["items"] else restaurant.delivery_fee))
    if projected_total > user.budget:
        raise HTTPException(409, f"Cart total would exceed your ₹{user.budget} budget")
    row = db.scalar(select(CartItem).where(CartItem.user_id == user.id, CartItem.dish_id == dish.id))
    if row:
        row.quantity += quantity
    else:
        db.add(CartItem(user_id=user.id, dish_id=dish.id, quantity=quantity))
    db.commit()
    return cart_view(db, user)


def clear_cart(db: Session, user: User) -> None:
    db.query(CartItem).filter(CartItem.user_id == user.id).delete()
    db.commit()


def change_cart_quantity(db: Session, user: User, dish_id: str, delta: int) -> dict[str, Any]:
    row = db.scalar(select(CartItem).where(CartItem.user_id == user.id, CartItem.dish_id == dish_id))
    if not row:
        raise HTTPException(404, "Cart item not found")
    if delta > 0:
        dish = db.get(Dish, row.dish_id)
        if cart_view(db, user)["total"] + dish.price * delta > user.budget:
            raise HTTPException(409, f"Cart total would exceed your ₹{user.budget} budget")
    row.quantity += delta
    if row.quantity <= 0:
        db.delete(row)
    db.commit()
    return cart_view(db, user)


def fingerprint(cart: dict[str, Any]) -> str:
    stable = [{"dish_id": x["id"], "quantity": x["quantity"]} for x in cart["items"]]
    return hashlib.sha256(json.dumps(stable, sort_keys=True).encode()).hexdigest()


def preview_order(db: Session, user: User, confirm_over_2000: bool = False) -> dict[str, Any]:
    cart = cart_view(db, user)
    if not cart["items"]:
        raise HTTPException(409, "Cart is empty or contains items that are no longer orderable")
    if cart["total"] > user.budget:
        raise HTTPException(409, f"Cart total exceeds your ₹{user.budget} budget")
    if cart["total"] > 2000 and not confirm_over_2000:
        return {"requires_high_value_confirmation": True, "message": "Order exceeds ₹2,000. Ask the user to confirm this amount, then preview again.", "cart": cart}
    confirmation_id = str(uuid.uuid4())
    db.add(Confirmation(id=confirmation_id, user_id=user.id, cart_fingerprint=fingerprint(cart),
                        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5)))
    db.commit()
    return {"confirmation_id": confirmation_id, "expires_in_seconds": 300,
            "requires_high_value_confirmation": False, "cart": cart}


def place_order(db: Session, user: User, confirmation_id: str) -> dict[str, Any]:
    confirmation = db.get(Confirmation, confirmation_id)
    now = datetime.now(timezone.utc)
    expiry = confirmation.expires_at if confirmation else now
    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=timezone.utc)
    cart = cart_view(db, user)
    if cart["total"] > user.budget:
        raise HTTPException(409, f"Cart total exceeds your ₹{user.budget} budget")
    if (not confirmation or confirmation.user_id != user.id or confirmation.consumed
            or expiry <= now or confirmation.cart_fingerprint != fingerprint(cart)):
        raise HTTPException(409, "Confirmation is invalid, expired, already used, or cart changed; preview again")
    restaurant = db.get(Restaurant, cart["restaurant_id"])
    if not restaurant or not restaurant.is_open:
        raise HTTPException(409, "Restaurant is closed and cannot accept orders")
    # Revalidate every item at the irreversible boundary.
    for entry in cart["items"]:
        dish = db.get(Dish, entry["id"])
        if not dish or not dish_safe(user, dish):
            raise HTTPException(403, "Cart violates the current diet or allergen profile")
    claimed = db.query(Confirmation).filter(
        Confirmation.id == confirmation_id, Confirmation.consumed.is_(False)).update({"consumed": True})
    if claimed != 1:
        raise HTTPException(409, "Confirmation already used")
    order = Order(id=str(uuid.uuid4()), user_id=user.id, status="PLACED", total=cart["total"],
                  items=[{"dish_id": x["id"], "name": x["name"], "quantity": x["quantity"],
                          "price": x["price"]} for x in cart["items"]], restaurant_id=restaurant.id)
    db.add(order)
    db.query(CartItem).filter(CartItem.user_id == user.id).delete()
    db.commit()
    return order_dict(order)


def order_dict(order: Order) -> dict[str, Any]:
    return {"order_id": order.id, "status": order.status, "total": order.total,
            "items": order.items, "restaurant_id": order.restaurant_id,
            "created_at": order.created_at.isoformat() if order.created_at else None}


def track_order(db: Session, user: User, order_id: str) -> dict[str, Any]:
    order = db.get(Order, order_id)
    if not order or order.user_id != user.id:
        raise HTTPException(404, "Order not found")
    return order_dict(order)


def cancel_order(db: Session, user: User, order_id: str) -> dict[str, Any]:
    order = db.get(Order, order_id)
    if not order or order.user_id != user.id:
        raise HTTPException(404, "Order not found")
    if order.status not in {"PLACED", "ACCEPTED"}:
        raise HTTPException(409, f"Order cannot be cancelled in {order.status} state")
    order.status = "CANCELLED"
    db.commit()
    return order_dict(order)


def advance_orders(db: Session) -> int:
    changed = 0
    for order in db.scalars(select(Order).where(Order.status.in_(ORDER_STATES[:-1]))):
        # Deterministic simulator: each invocation advances one state.
        order.status = ORDER_STATES[ORDER_STATES.index(order.status) + 1]
        changed += 1
    db.commit()
    return changed
