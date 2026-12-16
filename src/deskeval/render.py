"""Text and JSON renderings of one evaluation."""

from __future__ import annotations

import json
from decimal import Decimal

from deskeval.models import BookReport, DeskOutcome


def render_text(outcomes: tuple[DeskOutcome, ...]) -> str:
    """One block per book. Skipped ledgers are a single line."""
    lines = ["deskeval report", "mode: read-only", "paper: only", ""]
    for outcome in outcomes:
        lines.extend(_desk_lines(outcome))
    text = "\n".join(lines).rstrip() + "\n"
    return text


def render_json(outcomes: tuple[DeskOutcome, ...]) -> str:
    """Machine-readable report. Money is a decimal string."""
    payload = {
        "mode": "read-only",
        "paper_only": True,
        "ledgers": [_ledger_json(outcome) for outcome in outcomes],
    }
    return json.dumps(payload, indent=2) + "\n"


def _desk_lines(outcome: DeskOutcome) -> list[str]:
    if outcome.status != "ok":
        return [f"{outcome.desk}: {outcome.status} ({outcome.reason})", ""]
    if not outcome.books:
        return [f"{outcome.desk}: no books", ""]
    lines: list[str] = []
    for book in outcome.books:
        lines.extend(_book_lines(book))
        lines.append("")
    return lines


def _book_lines(book: BookReport) -> list[str]:
    lines = [
        f"book: {book.desk}/{book.book}",
        f"closes: {book.closes}",
        f"expectancy: {_money(book.expectancy)}",
        f"expectancy_without_top3: {_money(book.expectancy_without_top3)}",
        f"max_drawdown: {_money(book.max_drawdown)}",
        f"sharpe_per_close: {_float(book.sharpe_per_close)}",
        f"trials: {book.trials}",
        f"dsr: {_float(book.dsr)}",
        f"survives_trials: {book.survives_trials}",
        f"expectancy_cost_2x: {_money(book.expectancy_cost_2x)}",
        f"expectancy_cost_3x: {_money(book.expectancy_cost_3x)}",
        f"cost_stress_2x: {book.cost_stress_2x}",
        f"cost_stress_3x: {book.cost_stress_3x}",
        f"drift: {book.drift}",
        f"drift_p: {_float(book.drift_p)}",
        f"benchmark: {_benchmark(book)}",
        f"reconciliation: {book.reconciliation}",
    ]
    lines.extend(f"mismatch: {item}" for item in book.mismatches)
    return lines


def _ledger_json(outcome: DeskOutcome) -> dict[str, object]:
    return {
        "desk": outcome.desk,
        "path": outcome.path,
        "status": outcome.status,
        "reason": outcome.reason,
        "books": [_book_json(book) for book in outcome.books],
    }


def _book_json(book: BookReport) -> dict[str, object]:
    return {
        "desk": book.desk,
        "book": book.book,
        "closes": book.closes,
        "expectancy": _money(book.expectancy),
        "expectancy_without_top3": _money(book.expectancy_without_top3),
        "max_drawdown": _money(book.max_drawdown),
        "sharpe_per_close": book.sharpe_per_close,
        "trials": book.trials,
        "dsr": book.dsr,
        "survives_trials": book.survives_trials,
        "expectancy_cost_2x": _money(book.expectancy_cost_2x),
        "expectancy_cost_3x": _money(book.expectancy_cost_3x),
        "cost_stress_2x": book.cost_stress_2x,
        "cost_stress_3x": book.cost_stress_3x,
        "drift": book.drift,
        "drift_p": book.drift_p,
        "benchmark": None if book.benchmark is None else _money(book.benchmark),
        "benchmark_note": book.benchmark_note,
        "reconciliation": book.reconciliation,
        "mismatches": list(book.mismatches),
    }


def _benchmark(book: BookReport) -> str:
    if book.benchmark is None:
        if book.benchmark_note == "n/a":
            return "n/a"
        return book.benchmark_note
    return f"{book.benchmark_note} {_money(book.benchmark)}"


def _money(value: Decimal | None) -> str:
    if value is None:
        return "n/a"
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _float(value: float | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:.6f}"
