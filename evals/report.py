"""Render eval results as a Markdown table, optionally into the README.

uv run python -m evals.report               # print
uv run python -m evals.report --readme      # replace the block between the markers
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from evals.tasks import RESULTS_DIR

README = Path(__file__).parents[1] / "README.md"
START, END = "<!-- eval:start -->", "<!-- eval:end -->"


def load_results(directory: Path = RESULTS_DIR) -> list[dict[str, Any]]:
    """Tool-selection results only; other files there (redteam and live prompt runs) are skipped."""
    results = [
        json.loads(p.read_text())
        for p in sorted(directory.glob("*.json"))
        if not p.name.startswith(("redteam-", "prompts-"))
    ]
    return sorted(results, key=lambda r: (r["date"], r["model"]))


TRIALS_PER_TASK = 3
"""Trials per task in published runs (``--trials`` default)."""


def table(results: list[dict[str, Any]]) -> str:
    lines = [
        "| Run | Model | Tasks | Tool choice (held-out) | Tool choice (all) | Arguments (all) "
        "| Tool definitions |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in results:
        s = r["summary"]
        tasks = s["all"]["trials"] // TRIALS_PER_TASK
        lines.append(
            f"| {r['label']} | {r['model']} | {tasks} | {_pct(s.get('test'), 'tool')} "
            f"| {_pct(s.get('all'), 'tool')} | {_pct(s.get('all'), 'args')} "
            f"| {r['description_tokens']:,} tokens |"
        )
    lines.append("")
    lines.append(
        f"Each task runs {TRIALS_PER_TASK} times; held-out = 10 tasks never used to tune "
        "descriptions. Arguments counts a trial only if the tool is also right."
    )
    return "\n".join(lines)


def _pct(split: dict[str, float] | None, key: str) -> str:
    return f"{split[key]:.0%}" if split else "-"


def write_readme(markdown: str, readme: Path = README) -> None:
    text = readme.read_text(encoding="utf-8")
    head, rest = text.split(START, 1)
    _, tail = rest.split(END, 1)
    readme.write_text(f"{head}{START}\n{markdown}\n{END}{tail}", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Render eval results.")
    parser.add_argument("--readme", action="store_true", help="Write the table into README.md.")
    args = parser.parse_args()
    markdown = table(load_results())
    if args.readme:
        write_readme(markdown)
    else:
        print(markdown)


if __name__ == "__main__":
    main()
