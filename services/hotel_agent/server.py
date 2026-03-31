"""
Hotel Agent — A2A-compliant FastAPI microservice.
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

app = FastAPI(title="Hotel Agent")

PROJECT_ENDPOINT = os.environ["PROJECT_ENDPOINT"]
MODEL_DEPLOYMENT_NAME = os.environ["MODEL_DEPLOYMENT_NAME"]
SYSTEM_PROMPT = (Path(__file__).parent.parent.parent / "prompts" / "hotel_prompt.txt").read_text()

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


adapter = get_adapter(_openai_client(), MODEL_DEPLOYMENT_NAME, SYSTEM_PROMPT)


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


AGENT_CARD = {
    "name": "Hotel Agent",
    "description": "Finds hotel options in a destination city for given dates and guest count.",
    "url": "http://localhost:8002",
    "version": "1.0.0",
    "capabilities": {
        "streaming": False,
        "statefulness": "stateless",
    },
    "skills": [
        {
            "id": "search_hotels",
            "name": "Search Hotels",
            "description": "Returns hotel options with pricing, location, and amenity details.",
            "inputModes": ["text"],
            "outputModes": ["application/json"],
        }
    ],
}


@app.get("/.well-known/agent.json")
async def agent_card():
    return AGENT_CARD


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
    uvicorn.run(app, host="0.0.0.0", port=8002)
