# Travel Itinerary Planner

A multi-agent system that plans complete trips — flights, hotels, and activities — from a single natural-language prompt. Three independent AI microservices are coordinated by an orchestrator agent over HTTP using the [A2A protocol](https://google.github.io/A2A/).

## Pattern: A2A Remote Microservices

```
User prompt
    │
    ▼
Orchestrator (Azure AI Foundry — Assistants API + streaming)
    │  FunctionTool: search_flights   ──► Flight Agent     :8001  (FastAPI + GPT-4o)
    │  FunctionTool: search_hotels    ──► Hotel Agent      :8002  (FastAPI + GPT-4o)
    └  FunctionTool: get_activities   ──► Activities Agent :8003  (FastAPI + GPT-4o)
                                                │
                                         exports/ (md · ics · pdf)
```

Interfaces:
- **CLI** — `python start_services.py`
- **Web UI** — `python start_services.py --web` → http://localhost:8000

---

## Architecture

### Components

| Component | File | Role |
|---|---|---|
| **Launcher** | `start_services.py` | Spawns 3 service subprocesses; starts CLI or web UI in foreground |
| **Orchestrator CLI** | `orchestrator/agent.py` | Foundry Assistants agent; streaming run loop; export on completion |
| **Web server** | `web/server.py` | FastAPI wrapper; SSE streaming; `/exports/{fn}` download endpoint |
| **Web UI** | `web/index.html` | Single-page chat; token streaming; export download links |
| **Flight Agent** | `services/flight_agent/server.py` | FastAPI :8001 — adapter pattern, GPT-4o by default |
| **Hotel Agent** | `services/hotel_agent/server.py` | FastAPI :8002 — adapter pattern, GPT-4o by default |
| **Activities Agent** | `services/activities_agent/server.py` | FastAPI :8003 — adapter pattern, GPT-4o by default |
| **Export** | `orchestrator/export.py` | Writes `.md`, `.ics` (RFC-5545), `.pdf` (reportlab) |

### Adapter layer (per sub-agent)

Each service has an `adapters/` module with a base class and two implementations:

```
adapters/
  GptFlightAdapter        ← default: GPT-4o chat completion + json_object response format
  AmadeusFlightAdapter    ← stub: swap in Amadeus API without changing the server
```

The active adapter is selected at startup via env var (`FLIGHT_ADAPTER`, `HOTEL_ADAPTER`, `ACTIVITIES_ADAPTER`). Default is `gpt`.

---

## End-to-End Flow

### 1. Startup — service discovery

`start_services.py` launches all three FastAPI services as subprocesses (with `cwd` set per service so relative `adapters` imports resolve). After a 3-second wait it calls `discover_agents()`, which fetches `GET /.well-known/agent.json` from each service. If any service is unreachable the orchestrator exits immediately with a clear error — no silent partial runs.

```
── Discovering remote agents ──
  OK  Flight Agent     @ http://localhost:8001  skills=['Search Flights']
  OK  Hotel Agent      @ http://localhost:8002  skills=['Search Hotels']
  OK  Activities Agent @ http://localhost:8003  skills=['Recommend Activities']
```

### 2. User sends a trip request

**CLI:** user types at the `You:` prompt.  
**Web:** user submits via the chat input or clicks an example prompt.

### 3. Orchestrator creates a run

The user message is added to a persistent Assistants API **thread** (reused across turns for conversation history), and a **streaming run** is created. The orchestrator's GPT-4o begins reasoning with `orchestrator_prompt.txt`.

### 4. GPT-4o emits tool calls

For a single-destination trip:
```
requires_action →
  search_flights("New York", "Tokyo", "2026-10-01", "2026-10-08", 2)
  search_hotels("Tokyo", "2026-10-02", "2026-10-08", 2)
  get_activities("Tokyo", "2026-10-02", 6, "temples, local food, hiking")
```

For multi-destination (e.g. NYC → Tokyo → Kyoto), the model emits one set of tool calls per leg, calling each tool once per city/segment.

### 5. Parallel A2A dispatch

All tool calls in the `requires_action` batch are dispatched in parallel via `ThreadPoolExecutor`. Each call:

1. Wraps the arguments into an A2A task payload
2. `POST /tasks/send` with up to 3 retries (exponential backoff via `tenacity`) on network errors or 5xx responses
3. Each service runs its own independent GPT-4o call (`response_format: json_object`)
4. Returns a validated JSON string

**Measured timings (France Central, GPT-4o):**
- Flight Agent: ~6–8 s
- Hotel Agent: ~5–7 s
- Activities Agent: ~11–13 s
- **Wall-clock (parallel): ~12 s** (vs ~25 s serial)

### 6. A2A message format

**Request:**
```json
{
  "id": "<uuid>",
  "message": {
    "role": "user",
    "parts": [{ "type": "text", "text": "Find flights from New York to Tokyo..." }]
  }
}
```

**Response (JSON sub-agent output inside text part):**
```json
{
  "id": "<uuid>",
  "status": "completed",
  "result": {
    "role": "agent",
    "parts": [{ "type": "text", "text": "{\"origin\":\"New York\",\"options\":[...]}" }]
  }
}
```

### 7. Sub-agent JSON schemas

**Flight Agent** (`flight_prompt.txt`):
```json
{ "origin", "destination", "departure_date", "return_date", "travellers",
  "options": [{ "label", "airline", "flight_numbers", "outbound", "return",
                "price_per_person_usd", "total_price_usd" }] }
```

**Hotel Agent** (`hotel_prompt.txt`):
```json
{ "city", "check_in", "check_out", "guests", "nights",
  "options": [{ "label", "name", "neighbourhood", "stars",
                "amenities", "price_per_night_usd", "total_price_usd", "reason" }] }
```

**Activities Agent** (`activities_prompt.txt`):
```json
{ "city", "start_date", "num_days", "interests",
  "days": [{ "date", "activities": [{ "name", "description", "duration_minutes",
              "cost_per_person_usd", "best_time", "booking_tip", "is_food_experience" }] }] }
```

### 8. Tool outputs submitted — synthesis begins

The three JSON responses are submitted to the Assistants API run. GPT-4o now synthesises all three into a final itinerary following `orchestrator_prompt.txt`:
- Picks the `best_value` flight option
- Picks the `mid_range` hotel
- Builds a day-by-day plan from the activities JSON
- Adds a cost summary and practical tips

### 9. Streaming output

The final itinerary is streamed token-by-token via:
- **CLI** — `ItineraryEventHandler.on_message_delta` prints each token immediately
- **Web** — `_SseHandler` pushes `data: {"token": "..."}` SSE events; the browser appends tokens to the chat bubble in real time

### 10. Export on completion

`on_done()` calls `export_itinerary(text, exports/, itinerary_YYYYMMDD_HHMMSS)`:

| Format | Details |
|---|---|
| `.md` | Raw itinerary text as markdown |
| `.ics` | RFC-5545 calendar; one all-day VEVENT per day parsed from the itinerary |
| `.pdf` | Rendered with reportlab; headings and body text styled |

**Web mode:** download links appear below the chat bubble after the itinerary completes.

### Full sequence diagram

```
You: "Plan 6-day trip NYC→Tokyo Oct, 2 people, temples & food"
        │
        ▼
  messages.create(role=user)
  runs.stream() → ItineraryEventHandler / _SseHandler
        │
        ▼  GPT-4o: requires_action (3 tool calls)
        │
        ├── ThreadPoolExecutor ──────────────────────────────────────────────
        │   ├── search_flights(NYC,Tokyo,2026-10-01,2026-10-08,2)
        │   │     └─► POST :8001/tasks/send  →  GPT-4o json_object  →  flights JSON
        │   ├── search_hotels(Tokyo,2026-10-02,2026-10-08,2)
        │   │     └─► POST :8002/tasks/send  →  GPT-4o json_object  →  hotels JSON
        │   └── get_activities(Tokyo,2026-10-02,6,"temples,food,hiking")
        │         └─► POST :8003/tasks/send  →  GPT-4o json_object  →  activities JSON
        │   (all three run in parallel, ~12s wall-clock)
        │
        ▼
  submit_tool_outputs([flights, hotels, activities])
        │
        ▼  GPT-4o synthesises → streams itinerary tokens
  on_message_delta → print / SSE push (token by token)
        │
        ▼  on_done
  export_itinerary → exports/itinerary_YYYYMMDD_HHMMSS.{md,ics,pdf}
---

## File structure

```
travel-itinerary-planner/
├── orchestrator/
│   ├── agent.py               # Assistants API agent, streaming run loop, export
│   └── export.py              # md / ics / pdf exporters
├── services/
│   ├── flight_agent/
│   │   ├── server.py          # FastAPI :8001
│   │   └── adapters/__init__.py   # GptFlightAdapter | AmadeusFlightAdapter
│   ├── hotel_agent/
│   │   ├── server.py          # FastAPI :8002
│   │   └── adapters/__init__.py   # GptHotelAdapter | BookingComHotelAdapter
│   └── activities_agent/
│       ├── server.py          # FastAPI :8003
│       └── adapters/__init__.py   # GptActivitiesAdapter | GooglePlacesActivitiesAdapter
├── web/
│   ├── server.py              # FastAPI web wrapper with SSE + export download
│   └── index.html             # Single-page chat UI
├── prompts/
│   ├── orchestrator_prompt.txt
│   ├── flight_prompt.txt
│   ├── hotel_prompt.txt
│   └── activities_prompt.txt
├── start_services.py          # Launcher (--web flag for web mode)
├── requirements.txt
├── .env.example
└── README.md
```

---

## Setup

```bash
python -m venv .venv
.venv\Scripts\activate        # Windows
# source .venv/bin/activate   # macOS/Linux

pip install -r requirements.txt
cp .env.example .env          # fill in PROJECT_ENDPOINT and MODEL_DEPLOYMENT_NAME
az login
```

### .env values

| Variable | Description |
|---|---|
| `PROJECT_ENDPOINT` | Azure AI Foundry project URL (`https://<resource>.services.ai.azure.com/api/projects/<project>`) |
| `MODEL_DEPLOYMENT_NAME` | GPT-4o deployment name |
| `FLIGHT_AGENT_URL` | Default `http://localhost:8001` |
| `HOTEL_AGENT_URL` | Default `http://localhost:8002` |
| `ACTIVITIES_AGENT_URL` | Default `http://localhost:8003` |
| `FLIGHT_ADAPTER` | `gpt` (default) or `amadeus` |
| `HOTEL_ADAPTER` | `gpt` (default) or `booking` |
| `ACTIVITIES_ADAPTER` | `gpt` (default) or `google_places` |

---

## Running

**CLI:**
```bash
python start_services.py
```

**Web UI:**
```bash
python start_services.py --web
# open http://localhost:8000
```

**Individual services:**
```bash
python services/flight_agent/server.py      # :8001
python services/hotel_agent/server.py       # :8002
python services/activities_agent/server.py  # :8003
python orchestrator/agent.py               # CLI orchestrator
python web/server.py                       # web server (requires sub-agents running)
```

## Example prompts

```
Plan a 6-day trip from New York to Tokyo in October for 2 people.
We enjoy temples, local food, and hiking.

I want to visit Barcelona for a long weekend in June, flying from London.
Interests: architecture, nightlife, beach.

Plan a 10-day trip: New York to Tokyo (4 days) then bullet train to Kyoto (6 days)
in October for 2 people. Interests: temples, local food, gardens.
```

---

## Key design decisions

| Decision | Rationale |
|---|---|
| Hard health-check at startup | Fail fast with a clear error rather than a cryptic 500 mid-run |
| Parallel tool dispatch | ~2× faster wall-clock on multi-agent calls; each sub-agent is independent |
| `json_object` response format | Structured data enables cost summaries, calendar export, future UI rendering |
| Adapter pattern per service | Swap GPT-4o for a real API (Amadeus, Booking.com, Google Places) with zero orchestrator changes |
| `tenacity` retry on A2A calls | 3 attempts with exponential backoff; handles transient network errors gracefully |
| Streaming (`AgentEventHandler`) | Itinerary appears token-by-token; user sees progress during the ~12s generation |
| Auto-export on completion | Every itinerary saved as `.md`, `.ics`, `.pdf` with a timestamp stem |
| Persistent thread | Follow-up messages ("make the hotel cheaper") carry full itinerary context |
| URL-only coupling | Orchestrator knows sub-agents only by URL; any sub-agent can be replaced or deployed remotely |

---

## Swapping to real APIs

Set the adapter env var and provide credentials — no other code changes needed:

```bash
# Amadeus flights
FLIGHT_ADAPTER=amadeus
AMADEUS_CLIENT_ID=...
AMADEUS_CLIENT_SECRET=...

# Booking.com hotels
HOTEL_ADAPTER=booking
BOOKING_COM_CLIENT_ID=...
BOOKING_COM_CLIENT_SECRET=...

# Google Places activities
ACTIVITIES_ADAPTER=google_places
GOOGLE_PLACES_API_KEY=...
```

Implement `search()` in the respective `adapters/__init__.py` stub class.

---

## License

MIT — see [LICENSE](LICENSE).
