"""Offline upstream responses and local cache timestamps."""
import asyncio
from datetime import datetime, timezone

import httpx

from lolita_wardrobe import weather
from lolita_wardrobe.wardrobe_db import WardrobeDB


def test_afternoon_observation_and_timezone_aware_cache(tmp_path, monkeypatch):
    response = {"current_condition": [{"weatherCode": "113"}], "weather": [{
        "hourly": [{"time": "0", "tempC": "6"}, {"time": "1500", "tempC": "18"}],
    }]}
    client = httpx.AsyncClient
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json=response))
    monkeypatch.setattr(weather.httpx, "AsyncClient", lambda **kw: client(transport=transport, **kw))

    async def run():
        observation = await weather.fetch_weather("Example City")
        assert observation["temp_high_period"] == "15:00-17:00"
        db = WardrobeDB(str(tmp_path / "weather.db"))
        try:
            await db.set_weather("Example City", observation)
            cached = await db.get_weather("Example City")
            age = datetime.now(timezone.utc) - datetime.fromisoformat(cached["_cached_at"])
            assert 0 <= age.total_seconds() < 60
        finally:
            await db.close()

    asyncio.run(run())
