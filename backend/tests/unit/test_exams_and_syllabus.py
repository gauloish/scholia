from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from scholia.core.config import Settings
from scholia.core.dependencies import get_exam_service, get_syllabus_service
from scholia.core.errors import InvalidStateTransitionError, ResourceNotFoundError
from scholia.db.base import QuestionFormat, utc_now
from scholia.db.models.exam import Exam, SyllabusTopic
from scholia.db.session import get_db_session
from scholia.main import create_app
from scholia.modules.exams.schemas import (
    ExamCoverageSummary,
    ExamCreate,
    ExamSummaryStats,
    ExamUpdate,
)
from scholia.modules.exams.service import ExamService
from scholia.modules.syllabus.schemas import (
    MAX_TOPIC_DEPTH,
    SyllabusReorderItem,
    SyllabusReorderRequest,
    SyllabusTopicCreate,
    SyllabusTopicUpdate,
)
from scholia.modules.syllabus.service import SyllabusService
from scholia.modules.syllabus.tree import build_syllabus_tree, compute_validated_depths


class _DummySession:
    async def commit(self) -> None:
        return None

    async def flush(self) -> None:
        return None


async def _dummy_db_session() -> AsyncIterator[AsyncSession]:
    yield _DummySession()  # type: ignore[misc]


def test_exam_schemas_validation_rules() -> None:
    created = ExamCreate(
        name="  Auditoria Fiscal SEFAZ  ",
        language=" en-US ",
        default_question_format=QuestionFormat.TRUE_FALSE,
        options_count=4,
        wrong_answer_penalty=Decimal("1.00"),
        allow_blank=True,
    )
    assert created.name == "Auditoria Fiscal SEFAZ"
    assert created.language == "en-US"

    with pytest.raises(ValidationError):
        ExamCreate(name="   ")

    with pytest.raises(ValidationError):
        ExamCreate(name="Valid Exam", language="invalid language tag!")

    # Nullable fields accept explicit None; non-nullable fields reject explicit None.
    cleared = ExamUpdate(description=None, institution=None, board=None, target_year=None)
    assert "description" in cleared.model_fields_set
    assert cleared.description is None

    with pytest.raises(ValidationError):
        ExamUpdate(name=None)

    with pytest.raises(ValidationError):
        ExamUpdate(language=None)

    with pytest.raises(ValidationError):
        ExamUpdate(wrong_answer_penalty=None)

    valid_patch = ExamUpdate(name="  Novo Nome  ", language="pt-BR")
    assert valid_patch.name == "Novo Nome"


def test_syllabus_schemas_validation_rules() -> None:
    topic = SyllabusTopicCreate(title="  Direito Constitucional  ", code="1.0")
    assert topic.title == "Direito Constitucional"

    with pytest.raises(ValidationError):
        SyllabusTopicCreate(title="   ")

    move_to_root = SyllabusTopicUpdate(parent_id=None, title="  Atualizado  ")
    assert "parent_id" in move_to_root.model_fields_set
    assert move_to_root.parent_id is None
    assert move_to_root.title == "Atualizado"

    with pytest.raises(ValidationError):
        SyllabusTopicUpdate(title=None)

    with pytest.raises(ValidationError):
        SyllabusTopicUpdate(order_index=None)

    tid = uuid4()
    with pytest.raises(ValidationError):
        SyllabusReorderRequest(
            items=[
                SyllabusReorderItem(topic_id=tid, parent_id=None, order_index=0),
                SyllabusReorderItem(topic_id=tid, parent_id=None, order_index=1),
            ]
        )


def test_compute_validated_depths_detects_cycles_missing_parents_and_depth_limit() -> None:
    # Build valid chain of depth 0..6 (7 nodes total)
    ids = [uuid4() for _ in range(MAX_TOPIC_DEPTH + 1)]
    valid_map: dict[UUID, UUID | None] = {ids[0]: None}
    for idx in range(1, len(ids)):
        valid_map[ids[idx]] = ids[idx - 1]

    depths = compute_validated_depths(valid_map)
    assert [depths[nid] for nid in ids] == list(range(MAX_TOPIC_DEPTH + 1))

    # Adding one more level (depth 7) exceeds MAX_TOPIC_DEPTH
    too_deep = uuid4()
    deep_map = dict(valid_map)
    deep_map[too_deep] = ids[-1]
    with pytest.raises(InvalidStateTransitionError):
        compute_validated_depths(deep_map)

    # Self-cycle
    a = uuid4()
    with pytest.raises(InvalidStateTransitionError):
        compute_validated_depths({a: a})

    # 3-node cycle A -> B -> C -> A
    x, y, z = uuid4(), uuid4(), uuid4()
    with pytest.raises(InvalidStateTransitionError):
        compute_validated_depths({x: z, y: x, z: y})

    # Missing parent
    orphan = uuid4()
    with pytest.raises(ResourceNotFoundError):
        compute_validated_depths({orphan: uuid4()})


def test_build_syllabus_tree_orders_siblings_and_deduplicates_subtree_rollups() -> None:
    exam_id = uuid4()
    now = utc_now()
    root_b = SyllabusTopic(
        id=uuid4(),
        exam_id=exam_id,
        parent_id=None,
        code="2",
        title="Disciplina B",
        description=None,
        order_index=1,
        depth=0,
        created_at=now,
        updated_at=now,
    )
    root_a = SyllabusTopic(
        id=uuid4(),
        exam_id=exam_id,
        parent_id=None,
        code="1",
        title="Disciplina A",
        description=None,
        order_index=0,
        depth=0,
        created_at=now + timedelta(seconds=1),
        updated_at=now,
    )
    child_1 = SyllabusTopic(
        id=uuid4(),
        exam_id=exam_id,
        parent_id=root_a.id,
        code="1.1",
        title="Subtopico 1",
        description=None,
        order_index=0,
        depth=1,
        created_at=now,
        updated_at=now,
    )
    child_2 = SyllabusTopic(
        id=uuid4(),
        exam_id=exam_id,
        parent_id=root_a.id,
        code="1.2",
        title="Subtopico 2",
        description=None,
        order_index=1,
        depth=1,
        created_at=now,
        updated_at=now,
    )

    shared_chunk = uuid4()
    unique_chunk = uuid4()
    shared_pq = uuid4()
    unique_pq = uuid4()

    assert (
        build_syllabus_tree(
            [],
            direct_chunk_ids_by_topic={},
            direct_past_question_ids_by_topic={},
        )
        == []
    )

    tree = build_syllabus_tree(
        [root_b, child_2, root_a, child_1],
        direct_chunk_ids_by_topic={
            child_1.id: {shared_chunk, unique_chunk},
            child_2.id: {shared_chunk},
        },
        direct_past_question_ids_by_topic={
            root_a.id: {shared_pq},
            child_1.id: {shared_pq, unique_pq},
        },
    )

    assert [node.id for node in tree] == [root_a.id, root_b.id]
    assert [c.id for c in tree[0].children] == [child_1.id, child_2.id]
    assert tree[0].direct_chunk_count == 0
    # Shared chunk linked to both children must be counted once on parent.
    assert tree[0].total_chunk_count == 2
    assert tree[0].past_question_count == 2
    assert tree[0].children[0].direct_chunk_count == 2
    assert tree[0].children[1].direct_chunk_count == 1
    assert tree[1].total_chunk_count == 0


class _FakeExamRepo:
    def __init__(self) -> None:
        self.exams: dict[UUID, Exam] = {}

    async def list_exams(
        self,
        _session: Any,
        *,
        owner_id: UUID,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[Exam], int]:
        rows = [e for e in self.exams.values() if e.owner_id == owner_id]
        return rows[(page - 1) * page_size : page * page_size], len(rows)

    async def get_by_id(self, _session: Any, *, owner_id: UUID, exam_id: UUID) -> Exam | None:
        exam = self.exams.get(exam_id)
        if exam is None or exam.owner_id != owner_id:
            return None
        return exam

    async def create_exam(self, _session: Any, *, owner_id: UUID, data: ExamCreate) -> Exam:
        now = utc_now()
        exam = Exam(
            id=uuid4(),
            owner_id=owner_id,
            name=data.name,
            description=data.description,
            institution=data.institution,
            board=data.board,
            target_year=data.target_year,
            language=data.language,
            default_question_format=data.default_question_format.value,
            options_count=data.options_count,
            wrong_answer_penalty=data.wrong_answer_penalty,
            allow_blank=data.allow_blank,
            created_at=now,
            updated_at=now,
        )
        self.exams[exam.id] = exam
        return exam

    async def update_exam(self, _session: Any, *, exam: Exam, data: ExamUpdate) -> Exam:
        for field_name in data.model_fields_set:
            val = getattr(data, field_name)
            if field_name == "default_question_format" and val is not None:
                val = val.value
            setattr(exam, field_name, val)
        exam.updated_at = utc_now()
        return exam

    async def delete_exam(self, _session: Any, *, exam: Exam) -> None:
        self.exams.pop(exam.id, None)

    async def get_summary_stats_by_exam_ids(
        self,
        _session: Any,
        *,
        owner_id: UUID,
        exam_ids: list[UUID],
    ) -> dict[UUID, ExamSummaryStats]:
        return {eid: ExamSummaryStats(topic_count=2) for eid in exam_ids}

    async def get_coverage_summary(self, _session: Any, *, exam_id: UUID) -> ExamCoverageSummary:
        return ExamCoverageSummary(
            total_topics=2,
            covered_topics=1,
            uncovered_topics=1,
            active_chunk_count=3,
            active_past_question_count=1,
            coverage_ratio_pct=Decimal("50.00"),
        )


class _FakeSyllabusRepo:
    def __init__(self) -> None:
        self.topics: dict[UUID, SyllabusTopic] = {}

    async def list_topics_for_exam(
        self,
        _session: Any,
        *,
        exam_id: UUID,
        for_update: bool = False,
    ) -> list[SyllabusTopic]:
        return [t for t in self.topics.values() if t.exam_id == exam_id]

    async def get_topic(
        self,
        _session: Any,
        *,
        exam_id: UUID,
        topic_id: UUID,
    ) -> SyllabusTopic | None:
        topic = self.topics.get(topic_id)
        if topic is None or topic.exam_id != exam_id:
            return None
        return topic

    async def next_sibling_order_index(
        self,
        _session: Any,
        *,
        exam_id: UUID,
        parent_id: UUID | None,
    ) -> int:
        siblings = [
            t.order_index
            for t in self.topics.values()
            if t.exam_id == exam_id and t.parent_id == parent_id
        ]
        return 0 if not siblings else max(siblings) + 1

    async def create_topic(
        self,
        _session: Any,
        *,
        exam_id: UUID,
        parent_id: UUID | None,
        code: str | None,
        title: str,
        description: str | None,
        order_index: int,
        depth: int,
    ) -> SyllabusTopic:
        now = utc_now()
        topic = SyllabusTopic(
            id=uuid4(),
            exam_id=exam_id,
            parent_id=parent_id,
            code=code,
            title=title,
            description=description,
            order_index=order_index,
            depth=depth,
            source_document_id=None,
            created_at=now,
            updated_at=now,
        )
        self.topics[topic.id] = topic
        return topic

    async def delete_topic(self, _session: Any, *, topic: SyllabusTopic) -> None:
        # Mimic PostgreSQL ON DELETE CASCADE for descendants
        to_remove = [topic.id]
        idx = 0
        while idx < len(to_remove):
            cur = to_remove[idx]
            idx += 1
            for node in list(self.topics.values()):
                if node.parent_id == cur:
                    to_remove.append(node.id)
        for tid in to_remove:
            self.topics.pop(tid, None)

    async def get_direct_coverage_maps(
        self,
        _session: Any,
        *,
        exam_id: UUID,
    ) -> tuple[dict[UUID, set[UUID]], dict[UUID, set[UUID]]]:
        return {}, {}


async def test_exams_and_syllabus_routers_end_to_end_unit() -> None:
    exam_repo = _FakeExamRepo()
    syllabus_repo = _FakeSyllabusRepo()
    exam_service = ExamService(repository=exam_repo)  # type: ignore[arg-type]
    syllabus_service = SyllabusService(
        syllabus_repository=syllabus_repo,  # type: ignore[arg-type]
        exam_repository=exam_repo,  # type: ignore[arg-type]
    )

    app = create_app(Settings(app_env="test"), enable_db=False)
    app.dependency_overrides[get_exam_service] = lambda: exam_service
    app.dependency_overrides[get_syllabus_service] = lambda: syllabus_service
    app.dependency_overrides[get_db_session] = _dummy_db_session

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        # Exam CRUD
        create_res = await client.post(
            "/api/v1/exams",
            json={
                "name": "Concurso TCU",
                "board": "Cebraspe",
                "default_question_format": "true_false",
                "wrong_answer_penalty": "1.00",
                "language": "pt-BR",
            },
        )
        assert create_res.status_code == 201
        exam_id = create_res.json()["id"]

        list_res = await client.get("/api/v1/exams")
        assert list_res.status_code == 200
        assert list_res.json()["total"] == 1
        assert list_res.json()["items"][0]["stats"]["topic_count"] == 2

        detail_res = await client.get(f"/api/v1/exams/{exam_id}")
        assert detail_res.status_code == 200
        assert detail_res.json()["coverage"]["coverage_ratio_pct"] == "50.00"

        patch_res = await client.patch(
            f"/api/v1/exams/{exam_id}",
            json={"name": "TCU Auditor", "board": None},
        )
        assert patch_res.status_code == 200
        assert patch_res.json()["name"] == "TCU Auditor"
        assert patch_res.json()["board"] is None

        assert (await client.get(f"/api/v1/exams/{uuid4()}")).status_code == 404
        assert (
            await client.patch(f"/api/v1/exams/{uuid4()}", json={"name": "XX"})
        ).status_code == 404
        assert (await client.delete(f"/api/v1/exams/{uuid4()}")).status_code == 404

        # Syllabus tree CRUD, anti-cycle, depth limit, and reorder
        t1_res = await client.post(
            f"/api/v1/exams/{exam_id}/syllabus/topics",
            json={"code": "1", "title": "Direito Administrativo"},
        )
        assert t1_res.status_code == 201
        t1_id = t1_res.json()["id"]
        assert t1_res.json()["depth"] == 0

        t2_res = await client.post(
            f"/api/v1/exams/{exam_id}/syllabus/topics",
            json={"parent_id": t1_id, "code": "1.1", "title": "Atos Administrativos"},
        )
        assert t2_res.status_code == 201
        t2_id = t2_res.json()["id"]
        assert t2_res.json()["depth"] == 1

        # Missing parent_id returns 404
        missing_parent_res = await client.post(
            f"/api/v1/exams/{exam_id}/syllabus/topics",
            json={"parent_id": str(uuid4()), "title": "Invalido"},
        )
        assert missing_parent_res.status_code == 404

        # Cycle attempt: moving parent t1 under child t2 returns 400 invalid_state_transition
        cycle_res = await client.patch(
            f"/api/v1/exams/{exam_id}/syllabus/topics/{t1_id}",
            json={"parent_id": t2_id},
        )
        assert cycle_res.status_code == 400
        assert cycle_res.json()["error_code"] == "invalid_state_transition"

        # Valid reorder promoting t2 to root before t1
        reorder_res = await client.post(
            f"/api/v1/exams/{exam_id}/syllabus/reorder",
            json={
                "items": [
                    {"topic_id": t2_id, "parent_id": None, "order_index": 0},
                    {"topic_id": t1_id, "parent_id": None, "order_index": 1},
                ]
            },
        )
        assert reorder_res.status_code == 200
        assert [node["id"] for node in reorder_res.json()] == [t2_id, t1_id]
        assert reorder_res.json()[0]["depth"] == 0

        # Unknown topic in update / reorder / delete returns 404
        assert (
            await client.patch(
                f"/api/v1/exams/{exam_id}/syllabus/topics/{uuid4()}",
                json={"title": "Missing"},
            )
        ).status_code == 404
        assert (
            await client.post(
                f"/api/v1/exams/{exam_id}/syllabus/reorder",
                json={"items": [{"topic_id": str(uuid4()), "parent_id": None, "order_index": 0}]},
            )
        ).status_code == 404
        assert (
            await client.delete(f"/api/v1/exams/{exam_id}/syllabus/topics/{uuid4()}")
        ).status_code == 404

        # Depth limit on create (build chain to depth 6, then reject depth 7)
        parent_cursor = t1_id
        for level in range(1, MAX_TOPIC_DEPTH + 1):
            node_res = await client.post(
                f"/api/v1/exams/{exam_id}/syllabus/topics",
                json={"parent_id": parent_cursor, "title": f"Level {level}"},
            )
            assert node_res.status_code == 201
            assert node_res.json()["depth"] == level
            parent_cursor = node_res.json()["id"]

        exceed_res = await client.post(
            f"/api/v1/exams/{exam_id}/syllabus/topics",
            json={"parent_id": parent_cursor, "title": "Too Deep"},
        )
        assert exceed_res.status_code == 400
        assert exceed_res.json()["error_code"] == "invalid_state_transition"

        # Tree GET & delete topic + delete exam
        tree_res = await client.get(f"/api/v1/exams/{exam_id}/syllabus")
        assert tree_res.status_code == 200
        assert len(tree_res.json()) == 2

        del_topic_res = await client.delete(f"/api/v1/exams/{exam_id}/syllabus/topics/{t1_id}")
        assert del_topic_res.status_code == 204

        del_exam_res = await client.delete(f"/api/v1/exams/{exam_id}")
        assert del_exam_res.status_code == 204
        assert (await client.get(f"/api/v1/exams/{exam_id}/syllabus")).status_code == 404
