from __future__ import annotations

import csv
import json
import re
import zipfile
from pathlib import Path
from typing import Any

from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.models import Dish, Restaurant


def key(obj: dict[str, Any], *names: str, default: Any = None) -> Any:
    normalized = {re.sub(r"[^a-z0-9]", "", str(k).casefold()): v for k, v in obj.items()}
    for name in names:
        candidate = normalized.get(re.sub(r"[^a-z0-9]", "", name.casefold()))
        if candidate is not None and candidate != "":
            return candidate
    return default


def as_rows(path: Path) -> list[dict[str, Any]]:
    if path.suffix.casefold() == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as handle:
            return list(csv.DictReader(handle))
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if isinstance(value, list):
        return [r for r in value if isinstance(r, dict)]
    if isinstance(value, dict):
        for field in ("data", "restaurants", "dishes", "items", "records"):
            if isinstance(value.get(field), list):
                return [r for r in value[field] if isinstance(r, dict)]
    return []


def as_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().casefold() in {"true", "yes", "1", "open", "available"}


def find_file(paths: list[Path], words: tuple[str, ...]) -> Path | None:
    candidates = [p for p in paths if p.suffix.casefold() in {".json", ".csv"}
                  and all(w in p.name.casefold() for w in words)]
    return candidates[0] if candidates else None


def load_dataset(db: Session, source: str | Path) -> dict[str, int]:
    source = Path(source)
    extracted: Path | None = None
    if source.suffix.casefold() == ".zip":
        extracted = source.parent / f"{source.stem}_extracted"
        extracted.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(source) as archive:
            archive.extractall(extracted)
        root = extracted
    else:
        root = source if source.is_dir() else source.parent
    paths = list(root.rglob("*.json")) + list(root.rglob("*.csv"))
    restaurant_file = find_file(paths, ("restaurant",))
    dish_file = find_file(paths, ("dish",))
    if not restaurant_file or not dish_file:
        raise ValueError(f"Could not identify restaurant and dish JSON/CSV files beneath {root}")

    db.execute(delete(Dish))
    db.execute(delete(Restaurant))
    restaurants = as_rows(restaurant_file)
    dishes = as_rows(dish_file)
    known_restaurants: set[str] = set()
    for index, row in enumerate(restaurants):
        rid = str(key(row, "id", "restaurant_id", "restaurantId", default=f"restaurant-{index+1}"))
        known_restaurants.add(rid)
        db.add(Restaurant(
            id=rid,
            name=str(key(row, "name", "restaurant_name", default=rid)),
            description=str(key(row, "description", "about", default="")),
            cuisine=str(key(row, "cuisine", "cuisines", "category", default="")),
            city=str(key(row, "city", "location_city", default="")),
            rating=float(key(row, "rating", "restaurant_rating", default=0) or 0),
            is_open=as_bool(key(row, "is_open", "isOpen", "open", "available", default=True), True),
            open_hours=str(key(row, "open_hours", "hours", default="")),
            delivery_fee=int(float(key(row, "delivery_fee", "deliveryFee", default=0) or 0)),
            distance_km=float(key(row, "distance_km", "distance", default=2) or 2),
            lat=float(key(row, "lat", "latitude", default=0) or 0),
            lng=float(key(row, "lng", "lon", "longitude", default=0) or 0),
        ))
    db.flush()

    accepted = 0
    for index, row in enumerate(dishes):
        rid = str(key(row, "restaurant_id", "restaurantId", "restaurant", default=""))
        if rid not in known_restaurants:
            continue
        allergen_value = key(row, "allergens", "allergen", default=[])
        if isinstance(allergen_value, str):
            allergens = [a.strip() for a in re.split(r"[,;|]", allergen_value) if a.strip()]
        elif isinstance(allergen_value, list):
            allergens = [str(a).strip() for a in allergen_value if str(a).strip()]
        else:
            allergens = []
        veg_value = str(key(row, "veg_type", "is_veg", "veg", "vegetarian", "diet_type", default="veg")).casefold()
        veg_type = veg_value if veg_value in {"veg", "egg", "nonveg"} else ("veg" if as_bool(veg_value, True) else "nonveg")
        is_veg = veg_type != "nonveg"
        db.add(Dish(
            id=str(key(row, "id", "dish_id", "dishId", default=f"dish-{index+1}")),
            restaurant_id=rid,
            name=str(key(row, "name", "dish_name", default=f"Dish {index+1}")),
            description=str(key(row, "description", "details", default="")),
            cuisine=str(key(row, "cuisine", default="")),
            price=int(float(key(row, "price", "price_inr", "cost", default=0) or 0)),
            is_veg=is_veg,
            veg_type=veg_type,
            jain_friendly=as_bool(key(row, "jain_friendly", "jain", "is_jain", default=False)),
            spice_level=int(float(key(row, "spice_level", "spice", default=1) or 1)),
            allergens=allergens,
            prep_time=int(float(key(row, "prep_time", "prep_time_minutes", "prep_minutes", default=20) or 20)),
            rating=float(key(row, "rating", "dish_rating", default=0) or 0),
        ))
        accepted += 1
    db.commit()
    return {"restaurants": len(restaurants), "dishes": accepted}
