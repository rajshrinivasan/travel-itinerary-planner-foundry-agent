"""Hotel adapter interface and implementations."""

from __future__ import annotations
import json
from abc import ABC, abstractmethod


class HotelAdapter(ABC):
    """Base interface for all hotel data adapters."""

    @abstractmethod
    def search(self, query: str) -> str:
        """Run a hotel search and return a JSON string matching the hotel schema."""


class GptHotelAdapter(HotelAdapter):
    """Generates hotel options via GPT-4o (default, no external API needed)."""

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


class BookingComHotelAdapter(HotelAdapter):
    """Fetches live hotel data from the Booking.com Demand API.

    Requires env vars:
        BOOKING_COM_CLIENT_ID
        BOOKING_COM_CLIENT_SECRET

    See: https://developers.booking.com/demand-api
    """

    def __init__(self):
        import os
        self._client_id = os.environ["BOOKING_COM_CLIENT_ID"]
        self._client_secret = os.environ["BOOKING_COM_CLIENT_SECRET"]

    def search(self, query: str) -> str:
        raise NotImplementedError(
            "BookingComHotelAdapter.search() is a stub. "
            "Parse query fields and map to the Booking.com Demand API."
        )


def get_adapter(openai_client, model: str, system_prompt: str) -> HotelAdapter:
    """Return the adapter specified by HOTEL_ADAPTER env var (default: gpt)."""
    import os
    adapter = os.environ.get("HOTEL_ADAPTER", "gpt").lower()
    if adapter == "booking":
        return BookingComHotelAdapter()
    return GptHotelAdapter(openai_client, model, system_prompt)
