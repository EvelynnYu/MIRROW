"""Public, model-free regression for the cognition day-end hand-off."""
import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cognition import daily


class PublicCognitionV3Tests(unittest.TestCase):
    def test_day_end_freezes_public_sources_and_keeps_interest(self):
        captured = {}

        async def digest(_rows, **kwargs):
            captured.update(kwargs)
            return {"status": "completed", "lanes": {"world": "completed", "self": "completed",
                    "other": "completed", "interest": "completed", "brief": "completed"}}

        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            (root / "daily_runs").mkdir()
            with (patch.object(daily, "sources", return_value=[{
                    "id": "m1", "speaker": "human", "text": "synthetic source",
                    "timestamp": "2030-01-02T09:00:00"}]),
                  patch.object(daily, "event_source_coverage", return_value={}),
                  patch.object(daily.interest_daily, "evidence_for_day", return_value=[{"id": "interest1"}]),
                  patch.object(daily.maintenance, "digest", return_value="public-fixture"),
                  patch.object(daily.maintenance, "folder", return_value=root),
                  patch("cognition.digestion_daily.run", new=digest)):
                result = asyncio.run(daily.run_daily([{"id": "m1"}], lambda _prompt: None,
                    source_date="2030-01-02", session_id="fixture"))

        self.assertEqual("completed", result["status"])
        self.assertEqual("m1", captured["evidence"][0]["id"])
        self.assertEqual("interest1", captured["interest_evidence"][0]["id"])
        self.assertNotIn("theater_evidence", captured)


if __name__ == "__main__":
    unittest.main()

def test_three_books_save_reusable_returns(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock
    from cognition import books, brief, daily_memory, digestion_daily, habit_book_materials
    import json
    monkeypatch.setattr(books, 'ROOT', tmp_path)
    monkeypatch.setattr(digestion_daily, 'identity', lambda: '合成测试人格')
    monkeypatch.setattr(daily_memory, 'recall', AsyncMock(return_value=[]))
    monkeypatch.setattr(brief, 'refresh', AsyncMock(return_value={'status': 'completed'}))
    monkeypatch.setattr(habit_book_materials, 'collect_leads', lambda *args: [])
    stages = []
    async def reply(prompt):
        stages.append(prompt.stage)
        return {'content': '{"changes":[]}', 'task_id': 'offline'}
    async def close_day():
        return await digestion_daily.run(
            [], path=tmp_path / 'day.json', rid='sample-day', source_date='2030-04-01',
            session_id='sample-session', evidence=[], other_evidence=[], interest_evidence=[],
            llm=reply)
    result = asyncio.run(close_day())
    assert result['status'] == 'completed'
    assert stages == ['world_digestion', 'self_digestion', 'other_digestion']
    assert all(result['lanes'][name] == 'completed' for name in ('world', 'self', 'interest', 'other', 'brief'))
    again = asyncio.run(close_day())
    assert again['status'] == 'completed' and len(stages) == 3
    runs = [json.loads(path.read_text('utf-8')) for path in (tmp_path/'data'/'cognition_maintenance'/'digestion_runs').glob('*.json')]
    assert len(runs) == 3 and all(run['output']['status'] == 'returned' for run in runs)

def test_factual_revision_keeps_the_saved_contract():
    import pytest
    from cognition import factual
    assert factual.extraction_contract() == factual.EXTRACTION
    assert 'topics:[]' in factual.extraction_contract(factual.TOPIC_REVISION_CONTRACT)
    with pytest.raises(ValueError, match='factual_topic_contract_unknown'):
        factual.extraction_contract('unrecognized-contract')


def test_optional_habit_budget_uses_configured_prices(monkeypatch):
    from decimal import Decimal
    from cognition.habit_cycle_cost import configured_rates, estimate
    from cognition.habit_cycle_io import NotDispatched
    import pytest
    monkeypatch.setenv('MIRROW_HABIT_MODEL_RATES_CNY', '{"local":{"input":2,"cached_input":1,"output":3}}')
    rates = configured_rates('local')
    usage = {'prompt_tokens': 200, 'prompt_cache_hit_tokens': 50, 'completion_tokens': 10}
    at = '2030-01-01T12:00:00+00:00'
    assert Decimal(estimate(usage, at, rates=rates)) == Decimal('0.00038')
    assert estimate(usage, at, rates=None) is None
    with pytest.raises(NotDispatched):
        configured_rates('missing')
