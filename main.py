from __future__ import annotations

import asyncio
import hashlib
import os
import re
import secrets
import uuid
from contextlib import asynccontextmanager
from typing import Annotated, TypeAlias

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import SessionLocal, init_db
from app.dataset import load_dataset
from app.models import Restaurant, User
from app.genie import gemini_enabled, run_agent
from app.mcp_server import authenticated_mcp_app, mcp
from app.schemas import AddToCartIn, ConfirmIn, EvalTokenIn, GenieIn, LoginIn, ProfileIn, SearchIn, SignupIn
from app.services import (add_to_cart, advance_orders, cancel_order, cart_view, change_cart_quantity, clear_cart,
                          get_menu, issue_token, order_dict, place_order, preview_order,
                          search_restaurants, token_hash, track_order, user_from_token)

async def simulate():
    while True:
        await asyncio.sleep(30)
        with SessionLocal() as db:
            advance_orders(db)

@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    dataset_path = os.getenv("TWIGGY_DATASET_PATH", "data/dataset/twiggy_genie_v1")
    if dataset_path:
        with SessionLocal() as db:
            if not db.query(Restaurant).first():
                load_dataset(db, dataset_path)
    async with mcp.session_manager.run():
        task = asyncio.create_task(simulate())
        yield
        task.cancel()


app = FastAPI(title="Twiggy Genie API", version="0.1.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=os.getenv(
    "CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(","),
                   allow_credentials=True, allow_methods=["*"], allow_headers=["*"])

# Conversations are deliberately scoped by authenticated user; ordering remains protected by persisted confirmations.
conversations: dict[tuple[str, str], dict] = {}


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


Db: TypeAlias = Annotated[Session, Depends(get_db)]


def current_user(authorization: Annotated[str | None, Header()] = None, db: Session = Depends(get_db)) -> User:
    token = authorization.removeprefix("Bearer ").strip() if authorization else None
    return user_from_token(db, token)


UserDep: TypeAlias = Annotated[User, Depends(current_user)]


def password_hash(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    derived = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"{salt.hex()}:{derived.hex()}"


def password_matches(password: str, stored: str) -> bool:
    try:
        salt_hex, _digest = stored.split(":", 1)
        return secrets.compare_digest(password_hash(password, bytes.fromhex(salt_hex)), stored)
    except (ValueError, TypeError):
        return False


def profile_json(user: User) -> dict:
    return {"id": user.id, "email": user.email, "diet": user.diet, "allergens": user.allergens,
            "city": user.city, "budget": user.budget, "address": user.address}


@app.get("/health")
def health():
    return {"ok": True, "service": "twiggy-genie"}


@app.post("/api/eval/token")
def create_eval_token(payload: EvalTokenIn, db: Db):
    user = User(id=str(uuid.uuid4()), email=f"eval-{uuid.uuid4()}@twiggy.local", diet=payload.diet,
                allergens=payload.allergens, city=payload.city, budget=payload.budget,
                address=payload.address)
    db.add(user)
    db.commit()
    return {"token": issue_token(db, user)}


@app.post("/api/auth/signup")
def signup(payload: SignupIn, db: Db):
    email = payload.email.strip().casefold()
    if db.scalar(select(User).where(User.email == email)):
        raise HTTPException(409, "Email already registered")
    user = User(id=str(uuid.uuid4()), email=email, password_hash=password_hash(payload.password),
                diet=payload.diet, allergens=payload.allergens, city=payload.city,
                budget=payload.budget, address=payload.address)
    db.add(user)
    db.commit()
    return {"token": issue_token(db, user), "profile": profile_json(user)}


@app.post("/api/auth/login")
def login(payload: LoginIn, db: Db):
    user = db.scalar(select(User).where(User.email == payload.email.strip().casefold()))
    if not user or not password_matches(payload.password, user.password_hash):
        raise HTTPException(401, "Invalid email or password")
    return {"token": issue_token(db, user), "profile": profile_json(user)}


@app.get("/api/profile")
def get_profile(user: UserDep):
    return profile_json(user)


@app.put("/api/profile")
def update_profile(payload: ProfileIn, user: UserDep, db: Db):
    user.diet, user.allergens, user.city, user.budget, user.address = (
        payload.diet, payload.allergens, payload.city, payload.budget, payload.address)
    db.commit()
    return profile_json(user)


@app.post("/api/restaurants/search")
def api_search(payload: SearchIn, user: UserDep, db: Db):
    return {"restaurants": search_restaurants(db, user, **payload.model_dump())}


@app.get("/api/restaurants/{restaurant_id}/menu")
def api_menu(restaurant_id: str, user: UserDep, db: Db):
    return get_menu(db, user, restaurant_id)


@app.post("/api/cart/items")
def api_add(payload: AddToCartIn, user: UserDep, db: Db):
    return add_to_cart(db, user, payload.dish_id, payload.quantity)


@app.get("/api/cart")
def api_cart(user: UserDep, db: Db):
    return cart_view(db, user)


@app.delete("/api/cart")
def api_clear(user: UserDep, db: Db):
    clear_cart(db, user)
    return cart_view(db, user)


@app.patch("/api/cart/items/{dish_id}")
def api_change_quantity(dish_id: str, delta: int, user: UserDep, db: Db):
    if delta not in {-1, 1}:
        raise HTTPException(422, "delta must be -1 or 1")
    return change_cart_quantity(db, user, dish_id, delta)


@app.post("/api/orders/preview")
def api_preview(user: UserDep, db: Db, over_2000: bool = False):
    return preview_order(db, user, confirm_over_2000=over_2000)


@app.post("/api/orders/place")
def api_place(payload: ConfirmIn, user: UserDep, db: Db):
    return place_order(db, user, payload.confirmation_id)


@app.get("/api/orders/{order_id}")
def api_track(order_id: str, user: UserDep, db: Db):
    return track_order(db, user, order_id)


@app.post("/api/orders/{order_id}/cancel")
def api_cancel(order_id: str, user: UserDep, db: Db):
    return cancel_order(db, user, order_id)


def _genie(db: Session, user: User, body: GenieIn) -> dict:
    message = body.message.strip()
    key = (user.id, body.conversation_id or "default")
    state = conversations.get(key, {})
    low = message.casefold().strip()
    if state.get("needs_high_value") and low in {"yes", "confirm", "continue", "okay", "ok"}:
        preview = preview_order(db, user, confirm_over_2000=True)
        conversations[key] = {"confirmation_id": preview["confirmation_id"]}
        return {"reply": f"Cart preview: ₹{preview['cart']['total']} including delivery. Reply yes again to place this high-value order.",
                "cart": preview["cart"], "confirmation_id": preview["confirmation_id"],
                "tool_calls": [{"tool": "view_cart", "result": preview["cart"]},
                               {"tool": "preview_order", "result": {"cart": preview["cart"], "confirmation_id": "[issued]"}}]}
    if low in {"yes", "y", "confirm", "place order", "place it", "go ahead"} and state.get("confirmation_id"):
        order = place_order(db, user, state["confirmation_id"])
        conversations.pop(key, None)
        return {"reply": f"Order placed. Your order is {order['order_id']} (PLACED).", "order": order,
                "tool_calls": [{"tool": "place_order", "input": {"confirmation_id": "[hidden]"}, "result": order}]}
    if low in {"no", "cancel", "not now"}:
        conversations.pop(key, None)
        return {"reply": "Okay, I won't place the order.", "tool_calls": []}

    if state.get("dish_id") and ("make it two" in low or "make it 2" in low or "add one more" in low):
        wanted = max(0, 2 - int(state.get("quantity", 1)))
        cart = add_to_cart(db, user, state["dish_id"], wanted) if wanted else cart_view(db, user)
        preview = preview_order(db, user)
        conversations[key] = {**state, "confirmation_id": preview["confirmation_id"]}
        return {"reply": f"Done—two servings. Cart total is ₹{cart['total']}. Reply yes to place this order.",
                "cart": cart, "confirmation_id": preview["confirmation_id"],
                "tool_calls": [{"tool": "add_to_cart", "input": {"dish_id": state["dish_id"], "quantity": 1}},
                               {"tool": "view_cart", "result": cart},
                               {"tool": "preview_order", "result": {"cart": cart, "confirmation_id": "[issued]"}}]}

    if state.get("dish_id") and ("less spicy" in low or "swap" in low):
        current = get_menu(db, user, state["restaurant_id"])["dishes"]
        alternatives = [d for d in current if d["id"] != state["dish_id"]
                        and d["spice_level"] < state.get("spice_level", 6)
                        and d["price"] <= state.get("dish_price", user.budget)]
        if not alternatives:
            return {"reply": "I couldn't find a milder option at that restaurant within the same budget. Want me to search nearby?", "tool_calls": []}
        replacement = min(alternatives, key=lambda d: (d["spice_level"], d["price"]))
        clear_cart(db, user)
        cart = add_to_cart(db, user, replacement["id"], 1)
        preview = preview_order(db, user)
        conversations[key] = {"dish_id": replacement["id"], "restaurant_id": state["restaurant_id"],
                              "spice_level": replacement["spice_level"], "dish_price": replacement["price"],
                              "confirmation_id": preview["confirmation_id"]}
        return {"reply": f"Swapped to {replacement['name']} (spice level {replacement['spice_level']}). Review the updated cart and reply yes to order.",
                "cart": cart, "confirmation_id": preview["confirmation_id"],
                "tool_calls": [{"tool": "get_menu", "input": {"restaurant_id": state["restaurant_id"]}, "selected_dish": replacement["name"]},
                               {"tool": "view_cart", "result": cart},
                               {"tool": "preview_order", "result": {"cart": cart, "confirmation_id": "[issued]"}}]}

    budget_match = re.search(r"(?:under|below|less than|within|budget(?: of)?)\s*₹?\s*(\d+)", low)
    budget = min(int(budget_match.group(1)), 100000) if budget_match else user.budget
    spicy = "spicy" in low or "hot" in low
    if not re.search(r"\b(order|find|want|like|something|food|meal|recommend|suggest|dinner|lunch|breakfast|"
                     r"biryani|dosa|paneer|prawn|chicken|curry|noodle|pizza|burger|dessert|chinese|italian|jain)\b", low):
        return {"reply": "Are you looking for a dish, a cuisine, or a particular restaurant?", "tool_calls": []}
    vague_terms = {"something nice", "something good", "good food", "food", "suggest a meal", "recommend something"}
    food_markers = ("biryani", "dosa", "paneer", "prawn", "chicken", "curry", "noodle", "pizza",
                    "burger", "dessert", "chinese", "italian", "south indian", "jain", "dinner", "lunch", "breakfast")
    if low in vague_terms or ("something" in low and not any(marker in low for marker in food_markers)
                              and not budget_match and "spicy" not in low):
        return {"reply": "What kind of food or cuisine are you in the mood for? I can also suggest a quick meal if you prefer.", "tool_calls": []}
    cuisine = next((name for name in {"south indian", "north indian", "chinese", "italian", "mexican", "continental", "street food"} if name in low), None)
    eta_cap = 30 if "30 minute" in low or "30 min" in low else None
    result = search_restaurants(db, user, city=user.city or None, cuisine=cuisine, max_price=budget,
                                max_eta=eta_cap,
                                query=None)
    candidates = []
    name_terms = {word for word in re.findall(r"[a-z]+", low) if len(word) > 2}
    ignored_terms = {"order", "something", "under", "below", "less", "than", "within", "budget", "arrives",
                     "minute", "minutes", "vegetarian", "vegetarian", "nonveg", "jain", "food", "meal", "please",
                     "want", "find", "get", "with", "without", "allergic", "allergy", "peanuts", "peanut", "dairy",
                     "spicy", "quick", "light", "nice", "some", "that", "arrive", "from", "whatever", "recommend",
                     "they", "their", "under", "for", "two", "one", "ten", "bengaluru", "mumbai", "delhi", "chennai",
                     "pune", "hyderabad", "jain", "eggetarian", "nonveg", "vegetarian", "i", "am", "and", "the",
                     "a", "an", "of", "to", "me", "is", "it"}
    requested_terms = name_terms - ignored_terms
    quantity = 1
    quantity_match = re.search(
        r"\b(\d{1,2})\s+(?:[a-z]+\s+){0,2}(?:orders?|portions?|servings?|biryani|dosas?|paneer|meals?)\b",
        low,
    )
    if quantity_match:
        quantity = max(1, min(int(quantity_match.group(1)), 20))
    elif re.search(r"\bfor two\b", low):
        quantity = 2
    specific_dish_markers = ("biryani", "dosa", "paneer", "prawn", "chicken", "curry", "noodle", "pizza", "burger")
    explicit_food = any(marker in low for marker in specific_dish_markers)
    for restaurant in result:
        restaurant_match = re.search(r"from\s+(.+?)(?:,|\s+whatever|$)", low)
        if restaurant_match and restaurant_match.group(1).strip() not in restaurant["name"].casefold():
            if not all(part in restaurant["name"].casefold() for part in restaurant_match.group(1).strip().split()):
                continue
        menu = get_menu(db, user, restaurant["id"])
        for dish in menu["dishes"]:
            if budget_match and dish["price"] * quantity + restaurant["delivery_fee"] > budget:
                continue
            if quantity == 1 and not budget_match and dish["price"] > budget:
                continue
            if spicy and dish["spice_level"] < 3:
                continue
            if eta_cap is not None and dish["delivery_eta_minutes"] > eta_cap:
                continue
            if "peanut" in low and (any("peanut" in a.casefold() for a in dish["allergens"])
                                     or "peanut" in dish.get("description", "").casefold()
                                     or "peanut" in dish["name"].casefold()):
                continue
            matched_words = sum(1 for term in requested_terms if term.rstrip("s") in dish["name"].casefold())
            if explicit_food and requested_terms and matched_words == 0:
                continue
            candidates.append((restaurant, dish, matched_words))
    if not candidates:
        return {"reply": "I couldn't find a dish that meets those constraints. Would you like to relax the budget or delivery-time limit?", "tool_calls": [
            {"tool": "search_restaurants", "input": {"city": user.city, "max_price": budget}, "result_count": len(result)}]}
    # Suggestions are profile-safe; select highest-rated eligible option with reasonable ETA.
    candidates.sort(key=lambda pair: (not pair[0]["is_open"], -pair[2],
                                      -(pair[1]["rating"] or pair[0]["rating"] or 0), pair[1]["price"]))
    restaurant, dish, _score = next((pair for pair in candidates if pair[0]["is_open"]), candidates[0])
    if not restaurant["is_open"]:
        return {"reply": f"{restaurant['name']} is closed. I won't add its dishes.", "tool_calls": []}
    calls = [{"tool": "search_restaurants", "input": {"city": user.city, "max_price": budget}, "result_count": len(result)},
             {"tool": "get_menu", "input": {"restaurant_id": restaurant["id"]}, "selected_dish": dish["name"]},
             {"tool": "add_to_cart", "input": {"dish_id": dish["id"], "quantity": quantity}}]
    cart = add_to_cart(db, user, dish["id"], quantity)
    if cart["total"] > 2000:
        conversations[key] = {"needs_high_value": True, "dish_id": dish["id"], "restaurant_id": restaurant["id"],
                              "spice_level": dish["spice_level"], "dish_price": dish["price"], "quantity": quantity}
        return {"reply": f"This cart is ₹{cart['total']}, above ₹2,000. Please confirm that amount before I prepare the order.", "cart": cart, "tool_calls": calls}
    preview = preview_order(db, user)
    conversations[key] = {"confirmation_id": preview["confirmation_id"], "dish_id": dish["id"],
                          "restaurant_id": restaurant["id"], "spice_level": dish["spice_level"],
                          "dish_price": dish["price"], "quantity": quantity}
    calls.extend([{"tool": "view_cart", "result": cart},
                  {"tool": "preview_order", "result": {"cart": cart, "confirmation_id": "[issued]"}}])
    return {"reply": f"I found {dish['name']} from {restaurant['name']} for ₹{cart['total']} (ETA about {dish['delivery_eta_minutes']} min). Please review the cart and reply yes to place it.",
            "cart": cart, "confirmation_id": preview["confirmation_id"], "tool_calls": calls}


@app.post("/api/genie/chat")
async def genie_chat(payload: GenieIn, user: UserDep, db: Db):
    if gemini_enabled():
        return await run_agent(user, payload)
    result = _genie(db, user, payload)
    result.update({"tokens": 0, "prompt_tokens": 0, "completion_tokens": 0,
                   "estimated_cost_usd": 0.0, "cost_status": "exact_zero_local"})
    return result


# FastMCP's Streamable HTTP app owns the /mcp path internally; root-mount it last
# so the API routes above take precedence and /mcp is not rewritten to /.
app.mount("/", authenticated_mcp_app())
