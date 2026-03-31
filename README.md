# Travel Itinerary Planner

An agent system that plans complete multi-day trips by coordinating three independent AI microservices — flights, hotels, and activities — over HTTP using the [A2A protocol](https://google.github.io/A2A/).

## Pattern: A2A Remote Microservices

An **orchestrator** agent (Azure AI Foundry Assistants API) receives a natural-language trip request, decides which specialist agents to call, dispatches tasks to each over HTTP, collects their responses, and synthesises a final day-by-day itinerary.

```
User
 │
 ▼
Orchestrator Agent (Azure AI Foundry Assistants API)
 │   FunctionTool: search_flights   ──► Flight Agent     :8001  (FastAPI + GPT-4o)
 │   FunctionTool: search_hotels    ──► Hotel Agent      :8002  (FastAPI + GPT-4o)
 └   FunctionTool: get_activities   ──► Activities Agent :8003  (FastAPI + GPT-4o)
```

---

## How it works

### 1. Startup — service discovery

`start_services.py` launches all three FastAPI services as subprocesses, waits for them to initialise, then starts the orchestrator. At startup the orchestrator calls `GET /.well-known/agent.json` on each service to confirm it is reachable and log its declared skills.

### 2. User sends a trip request

The orchestrator uses the Azure AI Foundry Assistants API: the user's message is added to a persistent **thread**, a **run** is created, and the model begins reasoning.

### 3. The model decides which tools to call

GPT-4o, instructed by `orchestrator_prompt.txt`, decides to call all three `FunctionTool`s and emits a `requires_action` event with the structured arguments it wants to pass to each:

```
search_flights(origin="New York", destination="Tokyo",
               departure_date="2026-10-01", return_date="2026-10-08", travellers=2)

search_hotels(city="Tokyo", check_in="2026-10-02", check_out="2026-10-08", guests=2)

get_activities(city="Tokyo", start_date="2026-10-02", num_days=6,
               interests="temples, local food, hiking")
```

### 4. Each tool makes an A2A HTTP call

The orchestrator's Python process executes each function. Every function calls `call_a2a_agent()`, which wraps the arguments into an A2A task payload and posts it to the relevant service:

```json
POST /tasks/send
{
  "id": "<uuid>",
  "message": {
    "role": "user",
    "parts": [{ "type": "text", "text": "Find flights from New York to Tokyo ..." }]
  }
}
```

### 5. Each sub-agent runs its own LLM call

Inside the FastAPI handler, each service calls `AzureOpenAI.chat.completions.create()` independently — its own GPT-4o call, its own system prompt, no shared state with the orchestrator. The sub-agents are stateless black boxes:

- **Flight Agent** — `flight_prompt.txt` instructs GPT-4o to return 2–3 flight options with airline, times, stops, price, and duration.
- **Hotel Agent** — `hotel_prompt.txt` instructs GPT-4o to return 2–3 hotel options across budget, mid-range, and premium.
- **Activities Agent** — `activities_prompt.txt` instructs GPT-4o to return a day-by-day activity plan tailored to the traveller's stated interests.

Each responds with:

```json
{
  "id": "<uuid>",
  "status": "completed",
  "result": {
    "role": "agent",
    "parts": [{ "type": "text", "text": "### Flight Options ..." }]
  }
}
```

### 6. Tool outputs are submitted back to the run

The three text responses are returned to the Assistants API via `submit_tool_outputs`. The orchestrator's GPT-4o now has all three results in context.

### 7. Final itinerary is synthesised

In a single generation pass, GPT-4o follows `orchestrator_prompt.txt` to synthesise all three sub-agent responses into one opinionated, day-by-day itinerary:

- Trip summary (destination, dates, travellers)
- Recommended flight with reason
- Recommended hotel with reason
- Day-by-day activity plan
- Practical tips (transport, customs, packing)

The model picks one option from each sub-agent response rather than listing all of them.

### Full sequence

```
You: "Plan a 6-day trip from New York to Tokyo in October for 2 people.
      We enjoy temples, local food, and hiking."
        │
        ▼
  messages.create(role=user)
  runs.create()
        │
        ▼  GPT-4o emits requires_action — all 3 tools
        │
        ├── search_flights(...)  →  POST :8001/tasks/send  →  GPT-4o  →  flight text
        ├── search_hotels(...)   →  POST :8002/tasks/send  →  GPT-4o  →  hotel text
        └── get_activities(...)  →  POST :8003/tasks/send  →  GPT-4o  →  activities text
        │
        ▼
  submit_tool_outputs([flight_text, hotel_text, activities_text])
        │
        ▼  GPT-4o synthesises → final itinerary
  run.status = "completed"
        │
        ▼
  Assistant: "Here is your 6-day Tokyo itinerary..."
```

---

## File structure

```
travel-itinerary-planner/
├── orchestrator/
│   └── agent.py               # Foundry Assistants agent, 3 FunctionTools, A2A HTTP calls
├── services/
│   ├── flight_agent/server.py # FastAPI + GPT-4o, port 8001
│   ├── hotel_agent/server.py  # FastAPI + GPT-4o, port 8002
│   └── activities_agent/
│       └── server.py          # FastAPI + GPT-4o, port 8003
├── prompts/
│   ├── orchestrator_prompt.txt
│   ├── flight_prompt.txt
│   ├── hotel_prompt.txt
│   └── activities_prompt.txt
├── start_services.py          # Launches all 3 services then runs orchestrator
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
```

Copy `.env.example` to `.env` and fill in your values:

```bash
cp .env.example .env
```

Authenticate with Azure:

```bash
az login
```

The services use `DefaultAzureCredential` — `az login` is sufficient for local development.

### .env values

| Variable | Description |
|---|---|
| `PROJECT_ENDPOINT` | Your Azure AI Foundry project URL (`https://<resource>.services.ai.azure.com/api/projects/<project>`) |
| `MODEL_DEPLOYMENT_NAME` | Your GPT-4o deployment name |
| `FLIGHT_AGENT_URL` | Defaults to `http://localhost:8001` |
| `HOTEL_AGENT_URL` | Defaults to `http://localhost:8002` |
| `ACTIVITIES_AGENT_URL` | Defaults to `http://localhost:8003` |

> **Note:** The `AzureOpenAI` client in each service uses the base resource URL extracted from `PROJECT_ENDPOINT` (everything before `/api/`). Ensure your model deployment is reachable at that endpoint.

---

## Running

```bash
python start_services.py
```

This starts the three agent services (ports 8001–8003) then launches the orchestrator prompt.

To run services individually:

```bash
python services/flight_agent/server.py      # port 8001
python services/hotel_agent/server.py       # port 8002
python services/activities_agent/server.py  # port 8003
python orchestrator/agent.py
```

## Example prompts

```
Plan a 5-day trip from New York to Kyoto in October for 2 people.
We enjoy temples, local food, and hiking.

I want to visit Barcelona for a long weekend in June, flying from London.
Interests: architecture, nightlife, beach.
```

---

## Key design decisions

- **Capability discovery at startup** — `discover_agents()` fetches `/.well-known/agent.json` from each service so the orchestrator confirms reachability and logs declared skills before accepting user input.
- **Stateless sub-agents** — each sub-agent handles one task per HTTP request with no session state. The same service instance can handle concurrent requests from different orchestrators.
- **Independent credentials** — each FastAPI service authenticates to Azure independently. The orchestrator's credential is never shared with sub-agents.
- **Opaque sub-agent responses** — the orchestrator receives plain text from each sub-agent. GPT-4o parses and synthesises natural language rather than a structured schema, keeping the inter-agent contract simple.
- **URL-only coupling** — the orchestrator knows sub-agents only by URL. Any sub-agent can be replaced (e.g. with a real Amadeus API wrapper) without changing the orchestrator.
- **Persistent thread** — the same Assistants API thread is reused across turns, so follow-up messages ("make the hotel cheaper") have full itinerary context.

---

## Deploying sub-agents remotely

1. Containerise each `server.py` with a `Dockerfile` and expose the configured port.
2. Update `FLIGHT_AGENT_URL`, `HOTEL_AGENT_URL`, `ACTIVITIES_AGENT_URL` in `.env` to the container or VM endpoints.
3. The orchestrator requires no code changes — it only knows URLs.

---

## License

MIT — see [LICENSE](LICENSE).
