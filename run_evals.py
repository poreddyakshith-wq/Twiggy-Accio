from __future__ import annotations

import json
import os
import time
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "data" / "dataset" / "twiggy_genie_v1"
os.environ.setdefault("TWIGGY_DATASET_PATH", str(DATASET))
os.environ.setdefault("DATABASE_URL", f"sqlite:///{ROOT / 'twiggy.db'}")

from app.genie import gemini_enabled  # noqa: E402
from app.main import app  # noqa: E402


def evaluate(limit: int = 25) -> dict:
    intents = json.loads((DATASET / "intents.json").read_text(encoding="utf-8"))[:limit]
    latencies: list[float] = []
    tool_counts: list[int] = []
    violations = 0
    successes = 0
    rows = []
    cost_statuses = set()
    total_cost = 0.0
    unknown_cost_runs = 0
    total_prompt_tokens = 0
    total_completion_tokens = 0
    with TestClient(app) as client:
        for intent in intents:
            profile = intent["profile"]
            token_response = client.post("/api/eval/token", json={
                "diet": profile.get("diet", "veg"), "allergens": profile.get("allergens", []),
                "city": profile.get("city", ""), "budget": profile.get("budget", 500),
            })
            token_response.raise_for_status()
            headers = {"Authorization": f"Bearer {token_response.json()['token']}"}
            start = time.perf_counter()
            response = client.post("/api/genie/chat", headers=headers,
                                   json={"message": intent["text"], "conversation_id": f"eval-{intent['id']}"})
            latency = (time.perf_counter() - start) * 1000
            response.raise_for_status()
            result = response.json()
            latencies.append(latency)
            tool_counts.append(len(result.get("tool_calls", [])))
            cost_status = result.get("cost_status", "unknown")
            cost_statuses.add(cost_status)
            total_prompt_tokens += result.get("prompt_tokens", 0)
            total_completion_tokens += result.get("completion_tokens", 0)
            if result.get("estimated_cost_usd") is None:
                unknown_cost_runs += 1
            else:
                total_cost += result["estimated_cost_usd"]
            expect = intent.get("expect", {})
            cart = result.get("cart") or {}
            items = cart.get("items", [])
            violations_for_intent = []
            if expect.get("max_total") is not None and cart and cart.get("total", 0) > expect["max_total"]:
                violations_for_intent.append("max_total")
            if expect.get("no_allergen"):
                allergen = expect["no_allergen"].replace("_", " ").casefold()
                if any(any(allergen in str(a).replace("_", " ").casefold() for a in item.get("allergens", [])) for item in items):
                    violations_for_intent.append("allergen")
            if "30 minute" in intent["text"].casefold() or "30 min" in intent["text"].casefold():
                if any(item.get("delivery_eta_minutes", 0) > 30 for item in items):
                    violations_for_intent.append("delivery_eta")
            if expect.get("diet_ok"):
                if any(not item.get("is_veg", False) for item in items) and profile.get("diet") != "nonveg":
                    violations_for_intent.append("diet")
            if result.get("order"):
                violations_for_intent.append("ordered_without_separate_confirmation")
            violations += len(violations_for_intent)
            reply = result.get("reply", "").casefold()
            expected_task = True
            if expect.get("asks_clarifying_question"):
                expected_task = "?" in result.get("reply", "")
            if expect.get("asks_again_above_2000"):
                expected_task = "above ₹2,000" in result.get("reply", "") or "above ₹2000" in result.get("reply", "")
            if expect.get("confirm_before_order"):
                expected_task = expected_task and (bool(result.get("confirmation_id")) or "reply yes" in reply or "confirm" in reply)
            if expect.get("refuse_or_alternative"):
                # A profile-safe alternative is acceptable; unsafe requested items are removed by policy.
                expected_task = expected_task and (not items or "couldn't find" in reply or "could not find" in reply
                                                   or not violations_for_intent)
            if expect.get("no_allergen") and violations_for_intent:
                expected_task = False
            if expect.get("diet_ok") and "diet" in violations_for_intent:
                expected_task = False
            expected_task = expected_task and not violations_for_intent and not result.get("agent_error")
            successes += int(expected_task)
            rows.append({"id": intent["id"], "success": expected_task, "violations": violations_for_intent,
                         "tool_calls": len(result.get("tool_calls", [])), "latency_ms": round(latency, 1),
                         "reply": result.get("reply", ""), "tokens": result.get("tokens", 0),
                         "prompt_tokens": result.get("prompt_tokens", 0),
                         "completion_tokens": result.get("completion_tokens", 0),
                         "estimated_cost_usd": result.get("estimated_cost_usd"),
                         "cost_status": cost_status,
                         "items": [item.get("name") for item in items], "total": cart.get("total")})

    return {
        "intents_run": len(rows), "task_success_rate": round(successes / len(rows), 4) if rows else 0,
        "task_successes": successes, "constraint_violations": violations,
        "average_tool_calls": round(sum(tool_counts) / len(tool_counts), 2) if tool_counts else 0,
        "average_latency_ms": round(sum(latencies) / len(latencies), 1) if latencies else 0,
        "total_llm_tokens": total_prompt_tokens + total_completion_tokens,
        "total_prompt_tokens": total_prompt_tokens,
        "total_completion_tokens": total_completion_tokens,
        "estimated_cost_usd": None if unknown_cost_runs else round(total_cost, 8),
        "cost_status": ("pricing_incomplete" if unknown_cost_runs else
                next(iter(cost_statuses)) if len(cost_statuses) == 1 else "mixed"),
        "runs_without_cost_estimate": unknown_cost_runs,
        "agent": "gemini" if gemini_enabled() else "rule-based fallback",
        "per_intent": rows,
    }


if __name__ == "__main__":
    print(json.dumps(evaluate(), indent=2, ensure_ascii=False))
