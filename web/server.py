"""
Travel Itinerary Planner — Web Server
Uses the OpenAI Responses API (streaming) with function tools.

Routes:
  GET  /             → index.html
  POST /chat         → SSE stream of itinerary tokens
  POST /reset        → clear conversation history
  GET  /exports/{fn} → download an exported file

Usage:
    python web/server.py
Then open http://localhost:8000
"""

import json
import os
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

import httpx
from fastapi import FastAPI
from fastapi.responses import FileResponse, HTMLResponse, Response, StreamingResponse
from pydantic import BaseModel
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential
from azure.identity import DefaultAzureCredential, get_bearer_token_provider
from openai import AzureOpenAI
from dotenv import load_dotenv

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "orchestrator"))

load_dotenv(ROOT / ".env")

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from export import export_itinerary  # noqa: E402

PROJECT_ENDPOINT      = os.environ["PROJECT_ENDPOINT"]
MODEL_DEPLOYMENT_NAME = os.environ["MODEL_DEPLOYMENT_NAME"]
API_VERSION           = "2025-03-01-preview"

FLIGHT_AGENT_URL     = os.environ.get("FLIGHT_AGENT_URL",     "http://localhost:8001")
HOTEL_AGENT_URL      = os.environ.get("HOTEL_AGENT_URL",      "http://localhost:8002")
ACTIVITIES_AGENT_URL = os.environ.get("ACTIVITIES_AGENT_URL", "http://localhost:8003")

EXPORT_DIR    = ROOT / "exports"
SYSTEM_PROMPT = (ROOT / "prompts" / "orchestrator_prompt.txt").read_text()

app = FastAPI(title="Travel Itinerary Planner")

# ── OpenAI client (singleton) ─────────────────────────────────────────────────

def _make_client() -> AzureOpenAI:
    base = PROJECT_ENDPOINT.split("/api/")[0]
    tp   = get_bearer_token_provider(
        DefaultAzureCredential(), "https://cognitiveservices.azure.com/.default"
    )
    return AzureOpenAI(azure_endpoint=base, azure_ad_token_provider=tp, api_version=API_VERSION)

_client = _make_client()

# Per-session conversation history (keyed by session_id cookie / header).
# For simplicity the web server maintains one shared history.
_history: list[dict] = []

# ── A2A helpers ───────────────────────────────────────────────────────────────

@retry(
    retry=retry_if_exception_type((httpx.TransportError, httpx.HTTPStatusError)),
    wait=wait_exponential(multiplier=1, min=1, max=8),
    stop=stop_after_attempt(3),
    reraise=True,
)
def _call_a2a(base_url: str, message: str) -> str:
    payload = {
        "id": str(uuid.uuid4()),
        "message": {"role": "user", "parts": [{"type": "text", "text": message}]},
    }
    with httpx.Client(timeout=60.0) as client:
        r = client.post(f"{base_url}/tasks/send", json=payload)
        r.raise_for_status()
        data = r.json()
    if data.get("status") == "completed" and data.get("result"):
        return " ".join(p["text"] for p in data["result"].get("parts", []) if p.get("type") == "text")
    return f"Agent returned status: {data.get('status')}"


def search_flights(origin, destination, departure_date, return_date, travellers):
    return _call_a2a(FLIGHT_AGENT_URL,
        f"Find flights from {origin} to {destination}. "
        f"Departure: {departure_date}. Return: {return_date}. Travellers: {travellers}.")


def search_hotels(city, check_in, check_out, guests, preferences=""):
    q = f"Find hotels in {city}. Check-in: {check_in}. Check-out: {check_out}. Guests: {guests}."
    if preferences:
        q += f" Preferences: {preferences}."
    return _call_a2a(HOTEL_AGENT_URL, q)


def get_activities(city, start_date, num_days, interests):
    return _call_a2a(ACTIVITIES_AGENT_URL,
        f"Recommend activities in {city} starting {start_date} for {num_days} days. "
        f"Traveller interests: {interests}.")


FUNCTION_MAP = {
    "search_flights": search_flights,
    "search_hotels":  search_hotels,
    "get_activities": get_activities,
}

TOOLS = [
    {
        "type": "function",
        "name": "search_flights",
        "description": "Search for flight options between two cities for one leg of the trip.",
        "parameters": {
            "type": "object",
            "properties": {
                "origin":         {"type": "string"},
                "destination":    {"type": "string"},
                "departure_date": {"type": "string"},
                "return_date":    {"type": "string"},
                "travellers":     {"type": "integer"},
            },
            "required": ["origin", "destination", "departure_date", "return_date", "travellers"],
        },
    },
    {
        "type": "function",
        "name": "search_hotels",
        "description": "Search for hotel options in a destination city.",
        "parameters": {
            "type": "object",
            "properties": {
                "city":        {"type": "string"},
                "check_in":    {"type": "string"},
                "check_out":   {"type": "string"},
                "guests":      {"type": "integer"},
                "preferences": {"type": "string"},
            },
            "required": ["city", "check_in", "check_out", "guests"],
        },
    },
    {
        "type": "function",
        "name": "get_activities",
        "description": "Get curated activity recommendations for one destination city.",
        "parameters": {
            "type": "object",
            "properties": {
                "city":       {"type": "string"},
                "start_date": {"type": "string"},
                "num_days":   {"type": "integer"},
                "interests":  {"type": "string"},
            },
            "required": ["city", "start_date", "num_days", "interests"],
        },
    },
]


def _dispatch_parallel(tool_calls: list) -> list[dict]:
    def execute(tc):
        args = json.loads(tc.arguments)
        return {"call_id": tc.call_id, "output": FUNCTION_MAP[tc.name](**args)}

    with ThreadPoolExecutor(max_workers=len(tool_calls)) as pool:
        return [f.result() for f in as_completed(pool.submit(execute, tc) for tc in tool_calls)]


# ── SSE streaming generator ───────────────────────────────────────────────────

def _sse_generate(user_message: str):
    global _history
    _history.append({"role": "user", "content": user_message})
    input_messages = _history[:]

    itinerary_parts: list[str] = []
    previous_response_id = None

    while True:
        pending_tool_calls: list = []

        with _client.responses.stream(
            model=MODEL_DEPLOYMENT_NAME,
            instructions=SYSTEM_PROMPT,
            input=input_messages,
            tools=TOOLS,
            previous_response_id=previous_response_id,
        ) as stream:
            for event in stream:
                etype = type(event).__name__
                if etype == "ResponseTextDeltaEvent":
                    token = event.delta
                    itinerary_parts.append(token)
                    yield f"data: {json.dumps({'token': token})}\n\n"
                elif etype == "ResponseOutputItemDoneEvent":
                    if hasattr(event, "item") and event.item.type == "function_call":
                        pending_tool_calls.append(event.item)
                elif etype == "ResponseCompletedEvent":
                    previous_response_id = event.response.id

        if not pending_tool_calls:
            break

        outputs = _dispatch_parallel(pending_tool_calls)
        for out in outputs:
            input_messages.append({
                "type": "function_call_output",
                "call_id": out["call_id"],
                "output": out["output"],
            })

    itinerary = "".join(itinerary_parts)
    _history.append({"role": "assistant", "content": itinerary})

    if itinerary.strip():
        stem  = datetime.now().strftime("itinerary_%Y%m%d_%H%M%S")
        paths = export_itinerary(itinerary, EXPORT_DIR, stem)
        yield f"data: {json.dumps({'exports': [p.name for p in paths]})}\n\n"

    yield "data: [DONE]\n\n"


# ── API routes ────────────────────────────────────────────────────────────────

class ChatRequest(BaseModel):
    message: str


@app.post("/chat")
async def chat(req: ChatRequest):
    return StreamingResponse(_sse_generate(req.message), media_type="text/event-stream")


@app.post("/reset")
async def reset():
    global _history
    _history = []
    return {"status": "ok"}


@app.get("/exports/{filename}")
async def download_export(filename: str):
    from fastapi import HTTPException
    path = EXPORT_DIR / filename
    if not path.exists() or not path.is_file():
        raise HTTPException(status_code=404, detail="File not found")
    return FileResponse(path, filename=filename)


@app.get("/favicon.ico")
async def favicon():
    return Response(status_code=204)


@app.get("/.well-known/appspecific/com.chrome.devtools.json")
async def devtools():
    return Response(status_code=204)


@app.get("/", response_class=HTMLResponse)
async def index():
    return HTMLResponse((Path(__file__).parent / "index.html").read_text(encoding="utf-8"))


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
