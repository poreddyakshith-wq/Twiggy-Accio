from __future__ import annotations

from contextvars import ContextVar
import os
from typing import Any, Callable

from mcp.server.fastmcp import Context, FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel

from app.database import SessionLocal
from app.services import (add_to_cart as svc_add, cancel_order as svc_cancel,
                          cart_view as svc_cart, get_menu as svc_menu,
                          place_order as svc_place, preview_order as svc_preview,
                          search_restaurants as svc_search, track_order as svc_track,
                          user_from_token)
from app.models import User

public_host = os.getenv("PUBLIC_HOST", "localhost:8000").strip()
mcp = FastMCP(
    "Twiggy Genie",
    stateless_http=True,
    json_response=True,
    transport_security=TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=["localhost:*", "127.0.0.1:*", public_host],
        allowed_origins=["http://localhost:*", "http://127.0.0.1:*", f"https://{public_host}"],
    ),
)
_authenticated_user_id: ContextVar[str | None] = ContextVar("authenticated_user_id", default=None)


class Restaurants(BaseModel):
    restaurants: list[dict[str, Any]]
class Menu(BaseModel):
    restaurant: dict[str, Any]
    dishes: list[dict[str, Any]]
class Cart(BaseModel):
    items: list[dict[str, Any]]
    subtotal: int
    delivery_fee: int
    total: int
    restaurant_id: str | None
    currency: str
class Preview(BaseModel):
    cart: Cart
    requires_high_value_confirmation: bool
    confirmation_id: str | None = None
    expires_in_seconds: int | None = None
    message: str | None = None
class OrderOut(BaseModel):
    order_id: str
    status: str
    total: int
    items: list[dict[str, Any]]
    restaurant_id: str
    created_at: str | None


class BearerAuthASGI:
    """Authenticate HTTP requests before MCP dispatch and scope identity to the request."""
    def __init__(self, app: Callable):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = {k.lower(): v for k, v in scope.get("headers", [])}
        raw = headers.get(b"authorization", b"").decode("latin-1")
        if not raw.lower().startswith("bearer "):
            return await self._unauthorized(send)
        try:
            with SessionLocal() as db:
                user = user_from_token(db, raw[7:].strip())
                user_id = user.id
        except Exception:
            return await self._unauthorized(send)
        token = _authenticated_user_id.set(user_id)
        try:
            await self.app(scope, receive, send)
        finally:
            _authenticated_user_id.reset(token)

    @staticmethod
    async def _unauthorized(send):
        body = b'{"error":"Bearer token required or invalid"}'
        await send({"type": "http.response.start", "status": 401,
                    "headers": [(b"content-type", b"application/json"),
                                (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})


def authenticated_mcp_app():
    return BearerAuthASGI(mcp.streamable_http_app())


def _run(ctx: Context, operation):
    user_id = _authenticated_user_id.get()
    if not user_id:
        raise ValueError("A valid per-user Bearer token is required")
    with SessionLocal() as db:
        user = db.get(User, user_id)
        if not user:
            raise ValueError("Unknown token owner")
        return operation(db, user)


@mcp.tool()
def search_restaurants(ctx: Context, city: str = "", cuisine: str = "", vegetarian: bool | None = None,
                       max_price: int | None = None, min_rating: float | None = None,
                       max_eta: int | None = None, query: str = "") -> Restaurants:
    """Find restaurants filtered by location, cuisine, safe dishes, price, rating, and ETA."""
    return _run(ctx, lambda db, user: {"restaurants": svc_search(
        db, user, city=city or None, cuisine=cuisine or None, vegetarian=vegetarian,
        max_price=max_price, min_rating=min_rating, max_eta=max_eta, query=query or None)})


@mcp.tool()
def get_menu(ctx: Context, restaurant_id: str) -> Menu:
    """Get a restaurant menu with dishes unsafe for this user's profile removed."""
    return _run(ctx, lambda db, user: svc_menu(db, user, restaurant_id))


@mcp.tool()
def add_to_cart(ctx: Context, dish_id: str, quantity: int = 1) -> Cart:
    """Add this many of a safe dish to the single-restaurant cart (adds to existing). 0 removes the dish."""
    return _run(ctx, lambda db, user: svc_add(db, user, dish_id, quantity))


@mcp.tool()
def view_cart(ctx: Context) -> Cart:
    """View the authenticated user's cart and INR totals."""
    return _run(ctx, lambda db, user: svc_cart(db, user))


@mcp.tool()
def preview_order(ctx: Context, confirm_over_2000: bool = False) -> Preview:
    """Preview the current cart. For totals above ₹2,000, explicit user confirmation is required first."""
    return _run(ctx, lambda db, user: svc_preview(db, user, confirm_over_2000=confirm_over_2000))


@mcp.tool()
def place_order(ctx: Context, confirmation_id: str) -> OrderOut:
    """Place an order only with a valid, unexpired confirmation id from preview_order."""
    return _run(ctx, lambda db, user: svc_place(db, user, confirmation_id))


@mcp.tool()
def track_order(ctx: Context, order_id: str) -> OrderOut:
    """Track an order belonging to the authenticated user."""
    return _run(ctx, lambda db, user: svc_track(db, user, order_id))


@mcp.tool()
def cancel_order(ctx: Context, order_id: str) -> OrderOut:
    """Cancel an owned order while it is still PLACED or ACCEPTED."""
    return _run(ctx, lambda db, user: svc_cancel(db, user, order_id))
