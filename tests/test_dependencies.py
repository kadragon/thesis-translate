import tomllib
from pathlib import Path


def test_hook_tools_are_dev_only() -> None:
    lock = tomllib.loads((Path(__file__).parents[1] / "uv.lock").read_text("utf-8"))
    project = next(p for p in lock["package"] if p["name"] == "analysis-thesis")
    runtime = {p["name"] for p in project["dependencies"]}
    dev = {p["name"] for p in project["optional-dependencies"]["dev"]}
    tools = {"ruff", "pre-commit"}
    assert tools.isdisjoint(runtime)
    assert tools <= dev
