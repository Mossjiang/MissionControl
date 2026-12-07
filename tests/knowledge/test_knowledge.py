from pathlib import Path

import pytest

from app.knowledge.store import KnowledgeStore


@pytest.fixture()
def store(tmp_path: Path) -> KnowledgeStore:
    return KnowledgeStore(tmp_path / "knowledge.sqlite")


def test_chinese_two_and_three_character_queries_hit(store: KnowledgeStore) -> None:
    entry = store.add(
        project_id="DEMO",
        content="编排器使用 LangGraph 状态机推进 plan dev test",
        run_id="run-1",
        ticket_key="DEMO-1",
        provenance={"run_id": "run-1", "artifacts": ["plan.md"]},
    )
    store.accept(entry.id)

    assert [item.id for item in store.search("DEMO", "状态机")] == [entry.id]
    assert [item.id for item in store.search("DEMO", "编排")] == [entry.id]


def test_proposed_and_rejected_entries_are_not_retrieved(store: KnowledgeStore) -> None:
    proposed = store.add(project_id="DEMO", content="支付模块重试策略")
    rejected = store.add(project_id="DEMO", content="支付模块旧策略")
    store.reject(rejected.id)
    accepted = store.add(project_id="DEMO", content="支付模块新策略")
    store.accept(accepted.id)

    results = store.search("DEMO", "支付")

    assert [item.id for item in results] == [accepted.id]
    assert proposed.id not in [item.id for item in results]


def test_search_is_project_isolated(store: KnowledgeStore) -> None:
    demo = store.add(project_id="DEMO", content="共享关键词 编排器")
    other = store.add(project_id="OTHER", content="共享关键词 编排器")
    store.accept(demo.id)
    store.accept(other.id)

    assert [item.id for item in store.search("DEMO", "编排器")] == [demo.id]


def test_provenance_and_confidence_round_trip(store: KnowledgeStore) -> None:
    entry = store.add(
        project_id="DEMO",
        content="pytest 测试命令",
        confidence=0.8,
        provenance={"run_id": "run-9", "ticket": "DEMO-9"},
    )

    loaded = store.get(entry.id)

    assert loaded.confidence == 0.8
    assert loaded.provenance["ticket"] == "DEMO-9"
    assert loaded.status == "proposed"


def test_update_content_reindexes_fts(store: KnowledgeStore) -> None:
    entry = store.add(project_id="DEMO", content="旧的支付策略")
    store.accept(entry.id)

    store.update_content(entry.id, "新的编排器策略")

    assert [item.id for item in store.search("DEMO", "编排器")] == [entry.id]
    assert store.search("DEMO", "支付") == []


def test_retrieve_for_plan_uses_ticket_context(store: KnowledgeStore) -> None:
    entry = store.add(
        project_id="DEMO",
        content="对账任务需要先检查供应商余额",
    )
    store.accept(entry.id)

    results = store.retrieve_for_plan("DEMO", "供应商对账任务")

    assert entry.id in [item.id for item in results]


def test_list_filters_by_status(store: KnowledgeStore) -> None:
    first = store.add(project_id="DEMO", content="one")
    second = store.add(project_id="DEMO", content="two")
    store.accept(second.id)

    proposed = store.list_entries("DEMO", status="proposed")
    accepted = store.list_entries("DEMO", status="accepted")

    assert [item.id for item in proposed] == [first.id]
    assert [item.id for item in accepted] == [second.id]
