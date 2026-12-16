"""Replay trim and the refusals around rebuild and import. Synthetic files only."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pumpgrok.ledger.store import LedgerStore
from pumpgrok.replay.clock import format_ts_utc
from pumpgrok.replay.fixtures import EVENTS_NAME, CorruptFixture
from pumpgrok.replay.live_recorder import FEED_NAME, GAPS_NAME, seal_directory
from pumpgrok.replay.maintenance import MaintenanceRefused, import_dataset, rebuild_ticks, trim
from pumpgrok.replay.rng import make_rng

_START = 1_800_000_000.0


def _event(index: int, mint: str, *, source: str | None = "rest") -> dict[str, object]:
    row: dict[str, object] = {
        "ts_utc": format_ts_utc(_START + index),
        "kind": "tick",
        "mint": mint,
    }
    if source is not None:
        row["source"] = source
    return row


def _seal_events(
    root: Path, name: str, events: list[dict[str, object]], gaps: bytes | None = None
) -> Path:
    directory = root / "datasets" / name
    directory.mkdir(parents=True)
    payload = b"".join(
        json.dumps(event, separators=(",", ":")).encode() + b"\n" for event in events
    )
    (directory / EVENTS_NAME).write_bytes(payload)
    if gaps is not None:
        (directory / GAPS_NAME).write_bytes(gaps)
    seal_directory(
        directory,
        recorded_from_utc=str(events[0]["ts_utc"]),
        recorded_to_utc=str(events[-1]["ts_utc"]),
        sources={"rest": "rest"},
        notes="synthetic trim",
    )
    return directory


def _orders(_path: Path) -> frozenset[str]:
    return frozenset({"KeepMint"})


def test_trim_keeps_order_mints_copies_gaps_and_honours_the_tail(tmp_path: Path) -> None:
    root = tmp_path / "var"
    events = [_event(index, "KeepMint" if index % 2 == 0 else "Other") for index in range(6)]
    gaps = b'{"gap":1}\n'
    _seal_events(root, "tape", events, gaps)
    target = trim("tape", root=root, max_events=2, seed=1, mints_with_orders=_orders)
    kept = [
        json.loads(line) for line in (target / EVENTS_NAME).read_text(encoding="utf-8").splitlines()
    ]
    assert [row["mint"] for row in kept] == ["KeepMint", "KeepMint"]
    assert (target / GAPS_NAME).read_bytes() == gaps
    assert target.name == "tape-trimmed"


def test_trim_refuses_bad_requests_and_removes_a_partial_target(tmp_path: Path) -> None:
    root = tmp_path / "var"
    _seal_events(root, "tape", [_event(0, "Other", source=None)])
    seed = next(value for value in range(40) if make_rng(value).random() >= 0.05)
    with pytest.raises(MaintenanceRefused, match="trim keeps no events"):
        trim(
            "tape", root=root, max_events=5, seed=seed, mints_with_orders=lambda _path: frozenset()
        )
    assert not (root / "datasets" / "tape-trimmed").exists()

    with pytest.raises(MaintenanceRefused, match="positive integer"):
        trim("tape", root=root, max_events=0, seed=1, mints_with_orders=_orders)
    with pytest.raises(MaintenanceRefused, match="plain name"):
        trim("../tape", root=root, max_events=1, seed=1, mints_with_orders=_orders)
    with pytest.raises(MaintenanceRefused, match="dataset not found"):
        trim("missing", root=root, max_events=1, seed=1, mints_with_orders=_orders)

    _seal_events(root, "kept", [_event(0, "KeepMint"), _event(1, "KeepMint")])
    (root / "datasets" / "kept-trimmed").mkdir(parents=True)
    with pytest.raises(MaintenanceRefused, match="target exists"):
        trim("kept", root=root, max_events=2, seed=1, mints_with_orders=_orders)


def test_a_digest_mismatch_refuses_the_trim(tmp_path: Path) -> None:
    root = tmp_path / "var"
    directory = _seal_events(root, "tape", [_event(0, "KeepMint")])
    path = directory / EVENTS_NAME
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(CorruptFixture, match="sha256"):
        trim("tape", root=root, max_events=1, seed=1, mints_with_orders=_orders)


def _seal_feed(root: Path, name: str, feed: bytes) -> None:
    directory = root / "datasets" / name
    directory.mkdir(parents=True)
    (directory / EVENTS_NAME).write_bytes(
        json.dumps(_event(0, "KeepMint"), separators=(",", ":")).encode() + b"\n"
    )
    (directory / FEED_NAME).write_bytes(feed)
    seal_directory(
        directory,
        recorded_from_utc=format_ts_utc(_START),
        recorded_to_utc=format_ts_utc(_START),
        sources={"rest": "rest"},
        notes="synthetic feed",
    )


@pytest.mark.parametrize(
    "feed",
    [
        b"not-json\n",
        b'{"ts": true, "stream": "config", "payload": {}}\n',
        b'{"ts": 1, "stream": "nope", "payload": {}}\n',
        b'{"ts": 1, "stream": "config", "payload": {"watch_capacity": 0}}\n',
        b'{"ts": 1, "stream": "config", "payload": {"watch_capacity": 1}}\n'
        b'{"ts": 2, "stream": "config", "payload": {"watch_capacity": 1}}\n',
        b'{"ts": 1, "stream": "config", "payload": {"watch_capacity": 1}}\n'
        b'{"ts": 2, "stream": "transaction", "payload": {"signature": 1}}\n',
        b'{"ts": NaN, "stream": "config", "payload": {"watch_capacity": 1}}\n',
    ],
)
def test_rebuild_refuses_a_feed_that_is_not_one_valid_recording(
    tmp_path: Path, feed: bytes
) -> None:
    root = tmp_path / "var"
    _seal_feed(root, "live", feed)
    with pytest.raises(CorruptFixture):
        rebuild_ticks("live", root=root)


def test_trim_rolls_back_when_a_kept_event_has_no_source(tmp_path: Path) -> None:
    root = tmp_path / "var"
    _seal_events(root, "tape", [_event(0, "KeepMint", source=None)])
    with pytest.raises(KeyError):
        trim("tape", root=root, max_events=1, seed=1, mints_with_orders=_orders)
    assert not (root / "datasets" / "tape-trimmed").exists()


def test_rebuild_refuses_a_bad_manifest_an_unknown_stream_and_an_unused_read(
    tmp_path: Path,
) -> None:
    root = tmp_path / "var"
    broken = root / "datasets" / "broken"
    broken.mkdir(parents=True)
    (broken / "manifest.json").write_text("{", encoding="utf-8")
    with pytest.raises(CorruptFixture, match="not valid JSON"):
        rebuild_ticks("broken", root=root)

    invalid = root / "datasets" / "invalid"
    invalid.mkdir(parents=True)
    (invalid / "manifest.json").write_text("{}", encoding="utf-8")
    with pytest.raises(CorruptFixture, match="manifest is invalid"):
        rebuild_ticks("invalid", root=root)

    config = {"ts": _START, "stream": "config", "payload": {"watch_capacity": 1}}
    unknown = {"ts": _START + 1, "stream": "other", "payload": {}}
    _seal_feed(
        root,
        "unknown",
        b"\n".join(json.dumps(row, separators=(",", ":")).encode() for row in (config, unknown))
        + b"\n",
    )
    with pytest.raises(CorruptFixture, match="unknown stream"):
        rebuild_ticks("unknown", root=root)

    recorded = {
        "ts": _START + 1,
        "stream": "transaction",
        "payload": {"signature": "sig", "response": {"ok": True}},
    }
    _seal_feed(
        root,
        "unused",
        b"\n".join(json.dumps(row, separators=(",", ":")).encode() for row in (config, recorded))
        + b"\n",
    )
    with pytest.raises(CorruptFixture, match="never requested"):
        rebuild_ticks("unused", root=root)


def test_import_refuses_an_empty_ledger(tmp_path: Path) -> None:
    root = tmp_path / "var"
    source = tmp_path / "empty.sqlite"
    store = LedgerStore(str(source))
    store.close()
    with pytest.raises(MaintenanceRefused):
        import_dataset(source, name="empty", root=root)
    assert not (root / "replay" / "empty").exists()


def test_rebuild_of_a_config_only_feed_yields_no_ticks(tmp_path: Path) -> None:
    root = tmp_path / "var"
    frame = {"ts": _START, "stream": "config", "payload": {"watch_capacity": 4}}
    _seal_feed(root, "live", json.dumps(frame, separators=(",", ":")).encode() + b"\n")
    with pytest.raises(CorruptFixture, match="no curve"):
        rebuild_ticks("live", root=root)
    assert not (root / "datasets" / "live-rebuilt").exists()


def test_rebuild_and_import_refuse_missing_inputs(tmp_path: Path) -> None:
    root = tmp_path / "var"
    with pytest.raises(MaintenanceRefused, match="dataset not found"):
        rebuild_ticks("live", root=root)
    with pytest.raises(MaintenanceRefused, match="plain name"):
        rebuild_ticks("a/b", root=root)
    _seal_events(root, "events-only", [_event(0, "KeepMint")])
    with pytest.raises(CorruptFixture, match="raw feed"):
        rebuild_ticks("events-only", root=root)

    with pytest.raises(MaintenanceRefused, match="ledger file not found"):
        import_dataset(tmp_path / "missing.sqlite", name="imp", root=root)
    junk = tmp_path / "junk.sqlite"
    junk.write_bytes(b"not a database")
    with pytest.raises(MaintenanceRefused, match="readable sqlite"):
        import_dataset(junk, name="imp", root=root)


def test_import_refuses_a_non_paper_row_and_an_existing_target(tmp_path: Path) -> None:
    root = tmp_path / "var"
    source = tmp_path / "source.sqlite"
    store = LedgerStore(str(source))
    try:
        store.append(
            ts_utc=format_ts_utc(_START),
            source="replay",
            correlation_id="corr-1",
            idempotency_key="key-1",
            type="ConfigChanged",
            payload={"source": "paper", "by": "test-operator", "keys_changed": ["n"]},
        )
    finally:
        store.close()
    with pytest.raises(MaintenanceRefused, match="source is not paper"):
        import_dataset(source, name="imp", root=root)
    assert not (root / "replay" / "imp").exists()

    paper = tmp_path / "paper.sqlite"
    store = LedgerStore(str(paper))
    try:
        store.append(
            ts_utc=format_ts_utc(_START),
            source="paper",
            correlation_id="corr-1",
            idempotency_key="key-1",
            type="ConfigChanged",
            payload={"source": "paper", "by": "test-operator", "keys_changed": ["n"]},
        )
    finally:
        store.close()
    first = import_dataset(paper, name="imp", root=root)
    assert first.is_dir()
    with pytest.raises(MaintenanceRefused, match="target exists"):
        import_dataset(paper, name="imp", root=root)
