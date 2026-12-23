"""Check that the project can load its local specialists without a network call."""

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_local_reviewers_are_available_to_the_orchestrator():
    config = tomllib.loads((ROOT / ".codex/config.toml").read_text())["agents"]
    assert config["enabled"] is True
    assert config["max_concurrent_threads_per_session"] == 3

    instructions = (ROOT / "AGENTS.md").read_text()
    for role in ("code_reviewer", "security_reviewer", "scraper_reviewer"):
        path = ROOT / ".codex/agents" / (role.replace("_", "-") + ".toml")
        agent = tomllib.loads(path.read_text())
        assert agent["name"] == role
        assert agent["description"].strip()
        assert "read-only" in agent["developer_instructions"]
        assert agent["model_reasoning_effort"] == "high"
        assert f"`{role}`" in instructions
