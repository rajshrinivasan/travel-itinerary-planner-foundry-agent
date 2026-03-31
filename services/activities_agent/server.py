"""
Activities Agent — A2A-compliant FastAPI microservice.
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

load_dotenv(Path(__file__).parent.parent.parent / ".env")

app = FastAPI(title="Activities Agent")

PROJECT_ENDPOINT = os.environ["PROJECT_ENDPOINT"]
MODEL_DEPLOYMENT_NAME = os.environ["MODEL_DEPLOYMENT_NAME"]
SYSTEM_PROMPT = (Path(__file__).parent.parent.parent / "prompts" / "activities_prompt.txt").read_text()

credential = DefaultAzureCredential()
token_provider = get_bearer_token_provider(
    credential, "https://cognitiveservices.azure.com/.default"
)


def get_openai_client() -> AzureOpenAI:
    endpoint = PROJECT_ENDPOINT.rstrip("/")
    return AzureOpenAI(
        azure_endpoint=endpoint,
        azure_ad_token_provider=token_provider,
        api_version="2025-01-01-preview",
    )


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
    "name": "Activities Agent",
    "description": "Recommends curated activities and experiences for a destination, tailored to traveller interests.",
    "url": "http://localhost:8003",
    "version": "1.0.0",
    "capabilities": {
        "streaming": False,
        "statefulness": "stateless",
    },
    "skills": [
        {
            "id": "recommend_activities",
            "name": "Recommend Activities",
            "description": "Returns a day-by-day activity plan with costs and booking tips.",
            "inputModes": ["text"],
            "outputModes": ["text"],
        }
    ],
}


@app.get("/.well-known/agent.json")
async def agent_card():
    return AGENT_CARD


@app.post("/tasks/send", response_model=TaskResponse)
async def send_task(task: TaskRequest):
    user_text = " ".join(p.text for p in task.message.parts if p.type == "text")

    client = get_openai_client()
    response = client.chat.completions.create(
        model=MODEL_DEPLOYMENT_NAME,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_text},
        ],
    )
    reply = response.choices[0].message.content

    return TaskResponse(
        id=task.id,
        status="completed",
        result=Message(role="agent", parts=[TextPart(text=reply)]),
    )


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8003)
