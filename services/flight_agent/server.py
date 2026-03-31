"""
Flight Agent — A2A-compliant FastAPI microservice.
Exposes:
  GET  /.well-known/agent.json   capability card
  POST /tasks/send               A2A task endpoint
"""

import os
from pathlib import Path

from fastapi import FastAPI
from pydantic import BaseModel
from openai import AzureOpenAI
from azure.identity import DefaultAzureCredential, get_bearer_token_provider
from dotenv import load_dotenv

from adapters import get_adapter

load_dotenv(Path(__file__).parent.parent.parent / ".env")

app = FastAPI(title="Flight Agent")

PROJECT_ENDPOINT = os.environ["PROJECT_ENDPOINT"]
MODEL_DEPLOYMENT_NAME = os.environ["MODEL_DEPLOYMENT_NAME"]
SYSTEM_PROMPT = (Path(__file__).parent.parent.parent / "prompts" / "flight_prompt.txt").read_text()

credential = DefaultAzureCredential()
token_provider = get_bearer_token_provider(
    credential, "https://cognitiveservices.azure.com/.default"
)


def _openai_client() -> AzureOpenAI:
    base_endpoint = PROJECT_ENDPOINT.split("/api/")[0]
    return AzureOpenAI(
        azure_endpoint=base_endpoint,
        azure_ad_token_provider=token_provider,
        api_version="2025-01-01-preview",
    )


# Adapter is resolved once at startup from the FLIGHT_ADAPTER env var.
adapter = get_adapter(_openai_client(), MODEL_DEPLOYMENT_NAME, SYSTEM_PROMPT)


# ── A2A message schema ──────────────────────────────────────────────────────

class TextPart(BaseModel):
    type: str = "text"
    text: str


class Message(BaseModel):
    role: str
    parts: list[TextPart]


class TaskRequest(BaseModel):
    id: str
    message: Message


class TaskResponse(BaseModel):
    id: str
    status: str
    result: Message | None = None


# ── Capability card ─────────────────────────────────────────────────────────

AGENT_CARD = {
    "name": "Flight Agent",
    "description": "Finds flight options between cities for given dates and traveller count.",
    "url": "http://localhost:8001",
    "version": "1.0.0",
    "capabilities": {
        "streaming": False,
        "statefulness": "stateless",
    },
    "skills": [
        {
            "id": "search_flights",
            "name": "Search Flights",
            "description": "Returns outbound and return flight options with pricing.",
            "inputModes": ["text"],
            "outputModes": ["application/json"],
        }
    ],
}


@app.get("/.well-known/agent.json")
async def agent_card():
    return AGENT_CARD


# ── Task handler ────────────────────────────────────────────────────────────

@app.post("/tasks/send", response_model=TaskResponse)
async def send_task(task: TaskRequest):
    user_text = " ".join(p.text for p in task.message.parts if p.type == "text")
    reply = adapter.search(user_text)
    return TaskResponse(
        id=task.id,
        status="completed",
        result=Message(role="agent", parts=[TextPart(text=reply)]),
    )


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8001)
