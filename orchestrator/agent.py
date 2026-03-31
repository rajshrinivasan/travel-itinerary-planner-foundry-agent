"""
Travel Itinerary Planner — Orchestrator
Pattern: A2A Remote Microservices

Uses the OpenAI Responses API (stateless, streaming) with function tools.
Each tool makes an HTTP call to an A2A-compliant remote agent service.
The orchestrator knows each sub-agent only by URL.
"""

import os
import sys
import uuid
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

import httpx
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception_type
from azure.identity import DefaultAzureCredential, get_bearer_token_provider
from openai import AzureOpenAI
from dotenv import load_dotenv

from export import export_itinerary

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

load_dotenv(Path(__file__).parent.parent / ".env")

PROJECT_ENDPOINT      = os.environ["PROJECT_ENDPOINT"]
MODEL_DEPLOYMENT_NAME = os.environ["MODEL_DEPLOYMENT_NAME"]
API_VERSION           = "2025-03-01-preview"

FLIGHT_AGENT_URL    = os.environ.get("FLIGHT_AGENT_URL",    "http://localhost:8001")
HOTEL_AGENT_URL     = os.environ.get("HOTEL_AGENT_URL",     "http://localhost:8002")
ACTIVITIES_AGENT_URL = os.environ.get("ACTIVITIES_AGENT_URL", "http://localhost:8003")

SYSTEM_PROMPT = (Path(__file__).parent.parent / "prompts" / "orchestrator_prompt.txt").read_text()
EXPORT_DIR    = Path(__file__).parent.parent / "exports"

# ── OpenAI client ─────────────────────────────────────────────────────────────

def _make_client() -> AzureOpenAI:
    base = PROJECT_ENDPOINT.split("/api/")[0]
    tp   = get_bearer_token_provider(
        DefaultAzureCredential(), "https://cognitiveservices.azure.com/.default"
    )
    return AzureOpenAI(azure_endpoint=base, azure_ad_token_provider=tp, api_version=API_VERSION)


# ── A2A HTTP helper ──────────────────────────────────────────────────────────

@retry(
    retry=retry_if_exception_type((httpx.TransportError, httpx.HTTPStatusError)),
    wait=wait_exponential(multiplier=1, min=1, max=8),
    stop=stop_after_attempt(3),
    reraise=True,
)
def call_a2a_agent(base_url: str, user_message: str) -> str:
    """POST a task to an A2A agent; retries 3× on network/5xx errors."""
    payload = {
        "id": str(uuid.uuid4()),
        "message": {"role": "user", "parts": [{"type": "text", "text": user_message}]},
    }
    with httpx.Client(timeout=60.0) as client:
        r = client.post(f"{base_url}/tasks/send", json=payload)
        r.raise_for_status()
        data = r.json()
    if data.get("status") == "completed" and data.get("result"):
        return " ".join(p["text"] for p in data["result"].get("parts", []) if p.get("type") == "text")
    return f"Agent returned status: {data.get('status')}"


# ── Tool functions ────────────────────────────────────────────────────────────

def search_flights(origin: str, destination: str, departure_date: str,
                   return_date: str, travellers: int) -> str:
    """Search for flight options between two cities for one leg of the trip.
    Call once per leg for multi-destination itineraries.

    Args:
        origin: Departure city or airport code (e.g. 'New York' or 'JFK')
        destination: Arrival city or airport code (e.g. 'Tokyo' or 'NRT')
        departure_date: Outbound date in YYYY-MM-DD format
        return_date: Return date in YYYY-MM-DD format (same as departure_date for one-way legs)
        travellers: Number of travellers

    Returns:
        JSON with flight options (airline, times, stops, price, duration) for this leg.
    """
    return call_a2a_agent(FLIGHT_AGENT_URL,
        f"Find flights from {origin} to {destination}. "
        f"Departure: {departure_date}. Return: {return_date}. Travellers: {travellers}.")


def search_hotels(city: str, check_in: str, check_out: str,
                  guests: int, preferences: str = "") -> str:
    """Search for hotel options in a destination city.
    Call once per city for multi-destination itineraries.

    Args:
        city: Destination city name
        check_in: Check-in date in YYYY-MM-DD format
        check_out: Check-out date in YYYY-MM-DD format
        guests: Number of guests
        preferences: Optional preferences (e.g. 'central location, pool, budget')

    Returns:
        JSON with hotel options (name, neighbourhood, stars, price, amenities) for this city.
    """
    q = (f"Find hotels in {city}. Check-in: {check_in}. Check-out: {check_out}. Guests: {guests}.")
    if preferences:
        q += f" Preferences: {preferences}."
    return call_a2a_agent(HOTEL_AGENT_URL, q)


def get_activities(city: str, start_date: str, num_days: int, interests: str) -> str:
    """Get curated activity recommendations for one destination city.
    Call once per city for multi-destination itineraries.

    Args:
        city: Destination city name
        start_date: First day of activities in YYYY-MM-DD format
        num_days: Number of days to plan activities for in this city
        interests: Traveller interests (e.g. 'food, history, outdoor adventures')

    Returns:
        JSON with a day-by-day activity plan (descriptions, duration, cost, booking tips).
    """
    return call_a2a_agent(ACTIVITIES_AGENT_URL,
        f"Recommend activities in {city} starting {start_date} for {num_days} days. "
        f"Traveller interests: {interests}.")


FUNCTION_MAP = {
    "search_flights":  search_flights,
    "search_hotels":   search_hotels,
    "get_activities":  get_activities,
}

# Responses API tool definitions (auto-generated from docstrings via FunctionTool-style schema)
TOOLS = [
    {
        "type": "function",
        "name": "search_flights",
        "description": "Search for flight options between two cities for one leg of the trip. Call once per leg for multi-destination itineraries.",
        "parameters": {
            "type": "object",
            "properties": {
                "origin":         {"type": "string", "description": "Departure city or airport code"},
                "destination":    {"type": "string", "description": "Arrival city or airport code"},
                "departure_date": {"type": "string", "description": "Outbound date YYYY-MM-DD"},
                "return_date":    {"type": "string", "description": "Return date YYYY-MM-DD"},
                "travellers":     {"type": "integer", "description": "Number of travellers"},
            },
            "required": ["origin", "destination", "departure_date", "return_date", "travellers"],
        },
    },
    {
        "type": "function",
        "name": "search_hotels",
        "description": "Search for hotel options in a destination city. Call once per city for multi-destination itineraries.",
        "parameters": {
            "type": "object",
            "properties": {
                "city":        {"type": "string"},
                "check_in":    {"type": "string", "description": "Check-in date YYYY-MM-DD"},
                "check_out":   {"type": "string", "description": "Check-out date YYYY-MM-DD"},
                "guests":      {"type": "integer"},
                "preferences": {"type": "string", "description": "Optional preferences"},
            },
            "required": ["city", "check_in", "check_out", "guests"],
        },
    },
    {
        "type": "function",
        "name": "get_activities",
        "description": "Get curated activity recommendations for one destination city. Call once per city for multi-destination itineraries.",
        "parameters": {
            "type": "object",
            "properties": {
                "city":       {"type": "string"},
                "start_date": {"type": "string", "description": "First day YYYY-MM-DD"},
                "num_days":   {"type": "integer"},
                "interests":  {"type": "string"},
            },
            "required": ["city", "start_date", "num_days", "interests"],
        },
    },
]


# ── Agent capability discovery ───────────────────────────────────────────────

def discover_agents() -> bool:
    urls = {"Flight Agent": FLIGHT_AGENT_URL, "Hotel Agent": HOTEL_AGENT_URL,
            "Activities Agent": ACTIVITIES_AGENT_URL}
    print("\n── Discovering remote agents ──")
    all_ok = True
    for name, url in urls.items():
        try:
            card   = httpx.get(f"{url}/.well-known/agent.json", timeout=5.0).json()
            skills = [s["name"] for s in card.get("skills", [])]
            print(f"  OK  {card['name']} @ {url}  skills={skills}")
        except Exception as e:
            print(f"  FAIL  {name} @ {url}  ({e})")
            all_ok = False
    print()
    return all_ok


# ── Parallel tool dispatch ────────────────────────────────────────────────────

def _dispatch_tool_calls(tool_calls: list) -> list[dict]:
    """Execute all tool calls in parallel; return list of function outputs."""
    def execute(tc):
        args = json.loads(tc.arguments)
        print(f"\n  [tool] {tc.name}({args})")
        return {"call_id": tc.call_id, "output": FUNCTION_MAP[tc.name](**args)}

    with ThreadPoolExecutor(max_workers=len(tool_calls)) as pool:
        return [f.result() for f in as_completed(pool.submit(execute, tc) for tc in tool_calls)]


# ── Responses API run loop ────────────────────────────────────────────────────

def run_turn(client: AzureOpenAI, history: list[dict], user_input: str) -> tuple[str, list[dict]]:
    """Run one conversational turn using the Responses API.

    Returns (itinerary_text, updated_history).
    Streams tokens to stdout as they arrive.
    """
    history.append({"role": "user", "content": user_input})

    # The Responses API is stateless — pass full history each turn.
    previous_response_id = None
    input_messages = history[:]

    itinerary_parts: list[str] = []

    while True:
        pending_tool_calls: list = []

        with client.responses.stream(
            model=MODEL_DEPLOYMENT_NAME,
            instructions=SYSTEM_PROMPT,
            input=input_messages,
            tools=TOOLS,
            previous_response_id=previous_response_id,
        ) as stream:
            for event in stream:
                etype = type(event).__name__
                if etype == "ResponseTextDeltaEvent":
                    print(event.delta, end="", flush=True)
                    itinerary_parts.append(event.delta)
                elif etype == "ResponseOutputItemDoneEvent":
                    if hasattr(event, "item") and event.item.type == "function_call":
                        pending_tool_calls.append(event.item)
                elif etype == "ResponseCompletedEvent":
                    previous_response_id = event.response.id

        if not pending_tool_calls:
            break  # model finished without requesting more tools

        # Dispatch all tool calls in parallel, then feed outputs back
        outputs = _dispatch_tool_calls(pending_tool_calls)
        # Append tool results to input for next loop iteration
        for out in outputs:
            input_messages.append({
                "type": "function_call_output",
                "call_id": out["call_id"],
                "output": out["output"],
            })

    itinerary = "".join(itinerary_parts)
    history.append({"role": "assistant", "content": itinerary})
    return itinerary, history


# ── Main ─────────────────────────────────────────────────────────────────────

def main():
    if not discover_agents():
        print("ERROR: one or more agent services are unreachable. "
              "Start all services before running the orchestrator.")
        sys.exit(1)

    client  = _make_client()
    history: list[dict] = []

    print("Travel Itinerary Planner")
    print("Describe your trip and I will coordinate flights, hotels, and activities.\n")

    while True:
        user_input = input("You: ").strip()
        if user_input.lower() in {"exit", "quit", "bye"}:
            print("Safe travels!")
            break
        if not user_input:
            continue

        print("\nAssistant: ", end="", flush=True)
        itinerary, history = run_turn(client, history, user_input)
        print("\n")

        if itinerary.strip():
            stem = datetime.now().strftime("itinerary_%Y%m%d_%H%M%S")
            export_itinerary(itinerary, EXPORT_DIR, stem)


if __name__ == "__main__":
    main()
