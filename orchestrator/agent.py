"""
Travel Itinerary Planner — Orchestrator
Pattern: A2A Remote Microservices

The orchestrator is an Azure AI Foundry agent with three FunctionTools.
Each tool makes an HTTP call to an A2A-compliant remote agent service,
passing a structured task and returning the agent's text response.

The orchestrator knows each sub-agent only by URL — not by implementation.
It discovers capabilities at startup via /.well-known/agent.json.
"""

import os
import sys
import uuid
import json
import asyncio
from pathlib import Path

import httpx
from azure.identity import DefaultAzureCredential
from azure.ai.projects import AIProjectClient
from azure.ai.projects.models import (
    FunctionTool,
    ToolSet,
)
from dotenv import load_dotenv

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

load_dotenv(Path(__file__).parent.parent / ".env")

PROJECT_ENDPOINT = os.environ["PROJECT_ENDPOINT"]
MODEL_DEPLOYMENT_NAME = os.environ["MODEL_DEPLOYMENT_NAME"]

FLIGHT_AGENT_URL = os.environ.get("FLIGHT_AGENT_URL", "http://localhost:8001")
HOTEL_AGENT_URL = os.environ.get("HOTEL_AGENT_URL", "http://localhost:8002")
ACTIVITIES_AGENT_URL = os.environ.get("ACTIVITIES_AGENT_URL", "http://localhost:8003")

SYSTEM_PROMPT = (Path(__file__).parent.parent / "prompts" / "orchestrator_prompt.txt").read_text()


# ── A2A HTTP helper ──────────────────────────────────────────────────────────

def call_a2a_agent(base_url: str, user_message: str) -> str:
    """Send a task to an A2A agent and return its text response."""
    task_id = str(uuid.uuid4())
    payload = {
        "id": task_id,
        "message": {
            "role": "user",
            "parts": [{"type": "text", "text": user_message}],
        },
    }
    with httpx.Client(timeout=60.0) as client:
        response = client.post(f"{base_url}/tasks/send", json=payload)
        response.raise_for_status()
        data = response.json()

    if data.get("status") == "completed" and data.get("result"):
        parts = data["result"].get("parts", [])
        return " ".join(p["text"] for p in parts if p.get("type") == "text")
    return f"Agent returned status: {data.get('status')}"


# ── Tool functions (called by the orchestrator agent) ───────────────────────

def search_flights(origin: str, destination: str, departure_date: str,
                   return_date: str, travellers: int) -> str:
    """
    Search for flight options between two cities.

    Args:
        origin: Departure city or airport code (e.g. 'New York' or 'JFK')
        destination: Arrival city or airport code (e.g. 'Tokyo' or 'NRT')
        departure_date: Outbound date in YYYY-MM-DD format
        return_date: Return date in YYYY-MM-DD format
        travellers: Number of travellers

    Returns:
        Flight options with airline, times, stops, price, and duration.
    """
    query = (
        f"Find flights from {origin} to {destination}. "
        f"Departure: {departure_date}. Return: {return_date}. "
        f"Travellers: {travellers}."
    )
    return call_a2a_agent(FLIGHT_AGENT_URL, query)


def search_hotels(city: str, check_in: str, check_out: str,
                  guests: int, preferences: str = "") -> str:
    """
    Search for hotel options in a destination city.

    Args:
        city: Destination city name
        check_in: Check-in date in YYYY-MM-DD format
        check_out: Check-out date in YYYY-MM-DD format
        guests: Number of guests
        preferences: Optional preferences (e.g. 'central location, pool, budget')

    Returns:
        Hotel options with name, location, price per night, and amenities.
    """
    query = (
        f"Find hotels in {city}. "
        f"Check-in: {check_in}. Check-out: {check_out}. "
        f"Guests: {guests}."
    )
    if preferences:
        query += f" Preferences: {preferences}."
    return call_a2a_agent(HOTEL_AGENT_URL, query)


def get_activities(city: str, start_date: str, num_days: int,
                   interests: str) -> str:
    """
    Get curated activity recommendations for a destination.

    Args:
        city: Destination city name
        start_date: First day of activities in YYYY-MM-DD format
        num_days: Number of days to plan activities for
        interests: Traveller interests (e.g. 'food, history, outdoor adventures')

    Returns:
        Day-by-day activity plan with descriptions, duration, cost, and booking tips.
    """
    query = (
        f"Recommend activities in {city} starting {start_date} for {num_days} days. "
        f"Traveller interests: {interests}."
    )
    return call_a2a_agent(ACTIVITIES_AGENT_URL, query)


FUNCTION_MAP = {
    "search_flights": search_flights,
    "search_hotels": search_hotels,
    "get_activities": get_activities,
}


# ── Agent capability discovery ───────────────────────────────────────────────

def discover_agents():
    """Fetch and display capability cards from all sub-agents."""
    urls = {
        "Flight Agent": FLIGHT_AGENT_URL,
        "Hotel Agent": HOTEL_AGENT_URL,
        "Activities Agent": ACTIVITIES_AGENT_URL,
    }
    print("\n── Discovering remote agents ──")
    for name, url in urls.items():
        try:
            with httpx.Client(timeout=5.0) as client:
                card = client.get(f"{url}/.well-known/agent.json").json()
            skills = [s["name"] for s in card.get("skills", [])]
            print(f"  {card['name']} @ {url}  skills={skills}")
        except Exception as e:
            print(f"  {name} @ {url}  UNREACHABLE ({e})")
    print()


# ── Tool dispatch ────────────────────────────────────────────────────────────

def dispatch_function_calls(run):
    tool_outputs = []
    for call in run.required_action.submit_tool_outputs.tool_calls:
        fn_name = call.function.name
        fn_args = json.loads(call.function.arguments)
        print(f"  [tool] {fn_name}({fn_args})")
        fn = FUNCTION_MAP[fn_name]
        result = fn(**fn_args)
        tool_outputs.append({"tool_call_id": call.id, "output": result})
    return tool_outputs


def has_tool_calls(run):
    return (
        run.status == "requires_action"
        and run.required_action is not None
        and run.required_action.submit_tool_outputs is not None
    )


# ── Main ─────────────────────────────────────────────────────────────────────

def main():
    discover_agents()

    credential = DefaultAzureCredential()
    project_client = AIProjectClient(
        endpoint=PROJECT_ENDPOINT,
        credential=credential,
    )

    toolset = ToolSet()
    toolset.add(FunctionTool({search_flights, search_hotels, get_activities}))

    print("Travel Itinerary Planner")
    print("Describe your trip and I will coordinate flights, hotels, and activities.\n")

    with project_client:
        agent = project_client.agents.create_agent(
            model=MODEL_DEPLOYMENT_NAME,
            name="travel-orchestrator",
            instructions=SYSTEM_PROMPT,
            tools=toolset.definitions,
        )

        thread = project_client.agents.threads.create()

        try:
            while True:
                user_input = input("You: ").strip()
                if user_input.lower() in {"exit", "quit", "bye"}:
                    print("Safe travels!")
                    break
                if not user_input:
                    continue

                project_client.agents.messages.create(
                    thread_id=thread.id,
                    role="user",
                    content=user_input,
                )

                run = project_client.agents.runs.create(
                    thread_id=thread.id,
                    agent_id=agent.id,
                )

                while run.status in ("queued", "in_progress", "requires_action"):
                    if has_tool_calls(run):
                        tool_outputs = dispatch_function_calls(run)
                        run = project_client.agents.runs.submit_tool_outputs(
                            thread_id=thread.id,
                            run_id=run.id,
                            tool_outputs=tool_outputs,
                        )
                    else:
                        run = project_client.agents.runs.get(
                            thread_id=thread.id,
                            run_id=run.id,
                        )

                if run.status == "failed":
                    print(f"Run failed: {run.last_error}")
                    continue

                messages = project_client.agents.messages.list(thread_id=thread.id)
                for msg in messages:
                    if msg.role == "assistant":
                        for content in msg.content:
                            if hasattr(content, "text"):
                                print(f"\nAssistant: {content.text.value}\n")
                        break

        finally:
            project_client.agents.delete_agent(agent.id)


if __name__ == "__main__":
    main()
