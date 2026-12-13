import asyncio
import json
import sqlite3
from pathlib import Path

import pytest

from app.events.store import EventBus, EventStore, format_sse


@pytest.fixture()
def store(tmp_path: Path) -> EventStore:
    return EventStore(tmp_path / "events.sqlite")


def test_append_assigns_monotonic_sequence(store: EventStore) -> None:
    first = store.append("run-1", "run_started", {"ticket": "DEMO-1"})
    second = store.append("run-1", "stage_started", stage="plan")
    third = store.append("run-1", "stage_finished", stage="plan")

    assert [first.seq, second.seq, third.seq] == [1, 2, 3]
    assert first.id < second.id < third.id
    assert first.payload == {"ticket": "DEMO-1"}
    assert second.stage == "plan"


def test_sequences_are_per_run(store: EventStore) -> None:
    store.append("run-1", "a")
    store.append("run-2", "b")
    store.append("run-1", "c")

    run_1 = store.list_events("run-1")
    run_2 = store.list_events("run-2")

    assert [event.seq for event in run_1] == [1, 2]
    assert [event.seq for event in run_2] == [1]


def test_list_events_after_seq(store: EventStore) -> None:
    for index in range(3):
        store.append("run-1", "event", {"index": index})

    events = store.list_events("run-1", after_seq=1)

    assert [event.seq for event in events] == [2, 3]
    assert [event.payload["index"] for event in events] == [1, 2]


def test_wal_mode_is_enabled(store: EventStore, tmp_path: Path) -> None:
    store.append("run-1", "event")

    connection = sqlite3.connect(tmp_path / "events.sqlite")
    try:
        mode = connection.execute("PRAGMA journal_mode").fetchone()[0]
    finally:
        connection.close()

    assert mode.lower() == "wal"


def test_payload_supports_chinese(store: EventStore) -> None:
    event = store.append("run-1", "note", {"text": "采购订单终审"})

    loaded = store.list_events("run-1")[0]

    assert loaded.payload["text"] == "采购订单终审"
    assert event.payload["text"] == "采购订单终审"


def test_sse_format_uses_seq_as_event_id(store: EventStore) -> None:
    event = store.append("run-1", "stage_started", {"stage": "dev"})

    payload = format_sse(event)

    assert payload.startswith("id: 1\nevent: stage_started\ndata: ")
    assert payload.endswith("\n\n")
    data = json.loads(payload.split("data: ", 1)[1].strip())
    assert data["run_id"] == "run-1"
    assert data["payload"] == {"stage": "dev"}


@pytest.mark.asyncio
async def test_stream_yields_backlog_and_live_events(store: EventStore) -> None:
    bus = EventBus(store)
    await bus.append("run-1", "first")
    stream = bus.stream("run-1")

    first = await asyncio.wait_for(anext(stream), timeout=1)
    assert first.type == "first"

    await bus.append("run-1", "second")
    second = await asyncio.wait_for(anext(stream), timeout=1)
    assert second.type == "second"

    await stream.aclose()


@pytest.mark.asyncio
async def test_stream_picks_up_direct_store_append(store: EventStore) -> None:
    bus = EventBus(store)
    stream = bus.stream("run-1")
    reader = asyncio.create_task(anext(stream))
    await asyncio.sleep(0.05)

    store.append("run-1", "direct")

    event = await asyncio.wait_for(reader, timeout=2.5)
    assert event.type == "direct"
    await stream.aclose()


@pytest.mark.asyncio
async def test_stream_resumes_after_last_seq(store: EventStore) -> None:
    bus = EventBus(store)
    await bus.append("run-1", "one")
    await bus.append("run-1", "two")
    stream = bus.stream("run-1", after_seq=1)

    event = await asyncio.wait_for(anext(stream), timeout=1)

    assert event.seq == 2
    assert event.type == "two"
    await stream.aclose()
