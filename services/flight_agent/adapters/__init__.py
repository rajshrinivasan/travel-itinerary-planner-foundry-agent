"""Flight adapter interface and implementations."""

from __future__ import annotations
import json
from abc import ABC, abstractmethod
from pathlib import Path


class FlightAdapter(ABC):
    """Base interface for all flight data adapters."""

    @abstractmethod
    def search(self, query: str) -> str:
        """Run a flight search and return a JSON string matching the flight schema."""


class GptFlightAdapter(FlightAdapter):
    """Generates flight options via GPT-4o (default, no external API needed)."""

    def __init__(self, openai_client, model: str, system_prompt: str):
        self._client = openai_client
        self._model = model
        self._prompt = system_prompt

    def search(self, query: str) -> str:
        response = self._client.chat.completions.create(
            model=self._model,
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": self._prompt},
                {"role": "user", "content": query},
            ],
        )
        result = response.choices[0].message.content
        json.loads(result)  # validate
        return result


class AmadeusFlightAdapter(FlightAdapter):
    """Fetches live flight data from the Amadeus API.

    Requires env vars:
        AMADEUS_CLIENT_ID
        AMADEUS_CLIENT_SECRET

    Install: pip install amadeus
    """

    def __init__(self):
        import os
        # Lazy import — amadeus is optional
        try:
            from amadeus import Client as AmadeusClient
        except ImportError as e:
            raise RuntimeError("Install the 'amadeus' package to use AmadeusFlightAdapter") from e

        self._amadeus = AmadeusClient(
            client_id=os.environ["AMADEUS_CLIENT_ID"],
            client_secret=os.environ["AMADEUS_CLIENT_SECRET"],
        )

    def search(self, query: str) -> str:
        # Minimal stub — parse key fields from the query string and call Amadeus.
        # A production implementation would accept structured args instead of a
        # free-text query string.
        raise NotImplementedError(
            "AmadeusFlightAdapter.search() is a stub. "
            "Parse query fields and map to amadeus.shopping.FlightOffersSearch.get()."
        )


def get_adapter(openai_client, model: str, system_prompt: str) -> FlightAdapter:
    """Return the adapter specified by FLIGHT_ADAPTER env var (default: gpt)."""
    import os
    adapter = os.environ.get("FLIGHT_ADAPTER", "gpt").lower()
    if adapter == "amadeus":
        return AmadeusFlightAdapter()
    return GptFlightAdapter(openai_client, model, system_prompt)
