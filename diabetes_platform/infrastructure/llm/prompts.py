"""Only reviewed task names can load prompt files; no user-controlled paths."""

from pathlib import Path

DIRECTORY = Path(__file__).resolve().parents[3] / "prompts/analytics"
TASKS = {"sql", "sql_correct", "query_plan", "retrieval_expand", "schema_filter"}


def load_prompt(task, fallback=""):
    return (
        (DIRECTORY / f"{task}.prompt").read_text(encoding="utf-8")
        if task in TASKS
        else fallback
    )
