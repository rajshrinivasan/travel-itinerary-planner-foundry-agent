"""Activities adapter interface and implementations."""

from __future__ import annotations
import json
from abc import ABC, abstractmethod


class ActivitiesAdapter(ABC):
    """Base interface for all activities data adapters."""

    @abstractmethod
    def search(self, query: str) -> str:
        """Run an activities search and return a JSON string matching the activities schema."""


class GptActivitiesAdapter(ActivitiesAdapter):
    """Generates activity recommendations via GPT-4o (default, no external API needed)."""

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


class GooglePlacesActivitiesAdapter(ActivitiesAdapter):
    """Fetches activity recommendations from the Google Places API (New).

    Requires env vars:
        GOOGLE_PLACES_API_KEY

    See: https://developers.google.com/maps/documentation/places/web-service
    """

    def __init__(self):
        import os
        self._api_key = os.environ["GOOGLE_PLACES_API_KEY"]

    def search(self, query: str) -> str:
        raise NotImplementedError(
            "GooglePlacesActivitiesAdapter.search() is a stub. "
            "Parse query fields and call the Places API (Text Search → Place Details)."
        )


def get_adapter(openai_client, model: str, system_prompt: str) -> ActivitiesAdapter:
    """Return the adapter specified by ACTIVITIES_ADAPTER env var (default: gpt)."""
    import os
    adapter = os.environ.get("ACTIVITIES_ADAPTER", "gpt").lower()
    if adapter == "google_places":
        return GooglePlacesActivitiesAdapter()
    return GptActivitiesAdapter(openai_client, model, system_prompt)
