from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass
from pathlib import Path

from .extract import extract_quote
from .model import Job, Quote

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


@dataclass
class Scenario:
    job: Job
    quotes: list[Quote]
    expected: dict | None


def load_job(path: Path) -> tuple[Job, list[dict]]:
    j = json.loads(path.read_text(encoding="utf-8"))
    job = Job(id=j["id"], title=j["title"], description=j.get("description", ""), product=j["product"],
              quantity=int(j["quantity"]), currency=j["currency"],
              order_date=dt.date.fromisoformat(j["order_date"]), deadline=dt.date.fromisoformat(j["deadline"]))
    return job, j["quotes"]


def load_scenario(sdir: Path, llm: bool = False) -> Scenario:
    job, qs = load_job(sdir / "job.json")
    quotes = [extract_quote(job, q["id"], q["name"], sdir / q["file"]) for q in qs]
    if llm:
        from . import llm as _llm
        quotes = [_llm.fill_gaps(job, q) for q in quotes]
    exp = sdir / "expected.json"
    return Scenario(job, quotes, json.loads(exp.read_text(encoding="utf-8")) if exp.exists() else None)


def scenario_dirs(root: Path = FIXTURES) -> list[Path]:
    return sorted(p for p in root.iterdir() if (p / "job.json").exists())


def load_all(root: Path = FIXTURES, llm: bool = False) -> dict[str, Scenario]:
    return {p.name: load_scenario(p, llm) for p in scenario_dirs(root)}
