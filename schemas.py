from pydantic import BaseModel, Field, ConfigDict
from typing import Literal

Diet = Literal["veg", "jain", "eggetarian", "nonveg"]


class ProfileIn(BaseModel):
    diet: Diet = "veg"
    allergens: list[str] = Field(default_factory=list)
    city: str = ""
    budget: int = Field(default=500, ge=0, le=100000)
    address: str = ""


class EvalTokenIn(ProfileIn):
    pass


class SignupIn(ProfileIn):
    email: str
    password: str = Field(min_length=8)


class LoginIn(BaseModel):
    email: str
    password: str


class SearchIn(BaseModel):
    city: str | None = None
    cuisine: str | None = None
    vegetarian: bool | None = None
    max_price: int | None = Field(default=None, ge=0)
    min_rating: float | None = Field(default=None, ge=0, le=5)
    max_eta: int | None = Field(default=None, ge=1)
    query: str | None = None


class AddToCartIn(BaseModel):
    dish_id: str
    quantity: int = Field(default=1, ge=1, le=20)


class GenieIn(BaseModel):
    message: str
    conversation_id: str | None = None


class ConfirmIn(BaseModel):
    confirmation_id: str


class ToolResult(BaseModel):
    model_config = ConfigDict(extra="allow")
