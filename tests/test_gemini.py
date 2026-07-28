import asyncio
import json
import re

from services import gemini


def test_semantic_search_accepts_slim_rows_and_filters_model_ids(monkeypatch):
    captured = {}

    async def fake_call(prompt, **kwargs):
        captured["prompt"] = prompt
        return "[2, 999, 2, 1, \"bad\"]", {}

    monkeypatch.setattr(gemini, "_call_gemini_with_logging", fake_call)
    rows = [
        {"id": 1, "title": "First", "overview": "A" * 500},
        {"id": 2, "title": "Second", "overview": "B"},
    ]

    result = asyncio.run(gemini.semantic_search("quiet drama", rows))

    assert result == [2, 1]
    match = re.search(r"Movies:\n(.+?)\n\nRespond", captured["prompt"], re.S)
    payload = json.loads(match.group(1))
    assert payload[0]["title"] == "First"
    assert len(payload[0]["overview"]) == 300
