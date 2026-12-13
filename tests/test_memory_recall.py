from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import os
import socket
import sqlite3
import threading
from types import SimpleNamespace

import pytest
from sqlalchemy import select, text

from app.db import Database
from app.flows.attention_flow import _build_attention_findings
from app.flows.robot_folder_flow import collect_robot_folder_state
from app.flows.super_familiar_flow import collect_super_familiar_context
from app.memory_control import list_active_memories
from app.models import MemoryItem, ProjectContextAuditEvent, Robot, User
from app.project_context_service import ContextError, ContextService
from app.project_context_socket import _trusted_peer
from deploy import prepare_project_context as activation

ISSUER = "https://zaubern.example/identity/realm"
RECEIPTS = ("receipt_allowed", "receipt_denied")
QUESTION = "¿Qué quedó pendiente con Operaciones después de la demo del Proyecto Atlas?"
FIRST_NOTE = "Quedó pendiente capacitar a Operaciones para el registro de solicitudes del Proyecto Atlas."
FIRST_TITLE = "Capacitación de Operaciones para el registro de solicitudes del Proyecto Atlas"


def source(key, kind="fixture", reference=None):
    return {
        "source_id": key,
        "kind": kind,
        "reference": reference or key,
        "verification": "fixture" if kind == "fixture" else "owner_asserted",
        "sha256": sha256((reference or key).encode()).hexdigest(),
        "recorded_on": "2026-12-03",
    }


def packet(key="operaciones", kind="episodic", title=FIRST_TITLE, content=FIRST_NOTE,
           labels=None, sources=None):
    return {
        "schema_version": "1.0", "context_id": key, "memory_type": kind,
        "title": title, "content": content,
        "labels": ["demo del Proyecto Atlas", "pendiente"] if labels is None else labels,
        "sources": sources if sources is not None else [source(key)],
    }


def binding(owner="owner", robot="robot", principal="a"):
    return {"issuer": ISSUER, "subject_fingerprint": principal * 64, "client_id": "chatty",
            "user_id": owner, "robot_id": robot}


def request(service, question=QUESTION, expires=1099):
    return {k: service.binding[k] for k in ("issuer", "subject_fingerprint", "client_id")} | {
        "session_id": "e" * 64, "proof_expires_at": expires, "question": question,
    }


def publish(service, value, *, grant=True, version=0):
    key = f'{value["context_id"]}-{version}'
    proposal = service.propose(value, operation_id=f"propose-{key}", base_version=version)
    approved = service.approve(
        proposal["proposal_id"], expected_hash=proposal["content_sha256"], base_version=version,
        approval_ref="fixture-approval", operation_id=f"approve-{key}",
    )
    if not grant:
        return approved
    return service.grant(
        approved["revision_id"], expected_hash=approved["content_sha256"], expires_at=1090,
        approval_ref="fixture-grant", operation_id=f"grant-{key}",
    )


def receipt(allowed):
    return RECEIPTS[0 if allowed else 1]


@pytest.fixture
def store(tmp_path):
    database_path = tmp_path / "test.sqlite"
    url = f"sqlite:///{database_path}"
    database = Database(url)
    database.create_tables()
    with database.session() as session:
        session.add_all([
            User(id="owner", first_name="Owner", telegram_user_id=901),
            User(id="other", first_name="Other", telegram_user_id=902),
            Robot(id="robot", user_id="owner", name="Robot"),
            Robot(id="other-robot", user_id="other", name="Other robot"),
        ])
    before = activation.schema_state(database_path)
    migrated = activation.migrate(database_path, before["schema_sha256"], tmp_path / "backup", "fixtures")
    assert not before["new_tables_present"]
    assert "project_context_search" in migrated["after"]["new_tables_present"]
    now = [1000]
    service = ContextService(url, binding(), clock=lambda: now[0])
    yield service, now, migrated
    service.close()
    database.engine.dispose()


@pytest.mark.parametrize(("kind", "key", "terms"), [
    ("core", "preferencia", "preferencia reportes"),
    ("episodic", "operaciones", QUESTION),
    ("semantic", "hecho", "plazo inscripcion"),
    ("procedural", "procedimiento", "procedimiento captura"),
    ("resource", "documento", "manual afiliacion"),
    ("knowledge_vault", "conocimiento", "criterios competicion"),
])
def test_each_type_retrieves_provenance_receipt_and_revokes_in_same_session(store, kind, key, terms):
    service, _, _ = store
    sources = [source(key)]
    if kind == "resource":
        sources = [source(key, kind="document", reference="manuales/afiliacion.md")]
    if kind == "knowledge_vault":
        sources.append(source(key + "-secondary", kind="knowledge_reference"))
    prepared = packet() if kind == "episodic" else packet(
        key, kind, terms, f"Contenido aprobado de {key}.", [], sources,
    )
    proof = request(service, terms)
    grant = publish(service, prepared)
    answer = service.read(proof, receipt)
    assert answer["status"] == "OK"
    assert answer["matches"][0]["memory_type"] == kind
    assert answer["matches"][0]["content"] == prepared["content"]
    assert answer["matches"][0]["sources"] == prepared["sources"]
    assert answer["matches"][0]["content_sha256"] == grant["content_sha256"]
    assert answer["zaubern_attempt_receipt_id"] == RECEIPTS[0]
    service.revoke(grant["grant_id"], operation_id="revoke-record")
    assert service.read(proof, receipt) == {
        "status": "ACCESS_DENIED", "matches": [], "zaubern_attempt_receipt_id": RECEIPTS[1],
    }


def test_irrelevant_question_and_ungranted_record_do_not_return_content(store):
    service, _, _ = store
    publish(service, packet("hidden", title="Migración nómina", content="Privado", labels=[]), grant=False)
    publish(service, packet())
    for query in ("¿Cuál es el clima en Tokio?", "migracion nomina", "Operaciones odontología"):
        assert service.read(request(service, query), receipt)["matches"] == []
        assert service.read(request(service, query), receipt)["status"] == "NO_MATCH"


def test_corrected_and_forgotten_revisions_and_withdrawn_sources_are_unsearchable(store):
    service, _, _ = store
    publish(service, packet())
    replacement = publish(service, packet(content="La capacitación fue reprogramada."), version=1)
    assert service.read(request(service), receipt)["matches"][0]["revision"] == 2
    service.withdraw_source("operaciones", operation_id="withdraw")
    assert service.read(request(service), receipt)["status"] == "ACCESS_DENIED"
    with pytest.raises(ContextError, match="SOURCE_WITHDRAWN"):
        service.propose(
            packet("another", sources=[source("operaciones")]), operation_id="denied-proposal",
        )
    service.forget("operaciones", operation_id="forget")
    with service.db.session() as session:
        assert session.get(MemoryItem, session.scalar(select(MemoryItem.id).where(
            MemoryItem.content == "La capacitación fue reprogramada.",
        ))).status == "FORGOTTEN"
        assert session.execute(text("SELECT revision_id FROM project_context_search")).all() == []
    with pytest.raises(ContextError, match="REVISION_NOT_EFFECTIVE"):
        service.grant(replacement["revision_id"], expected_hash=replacement["content_sha256"],
                      expires_at=1080, approval_ref="fixture", operation_id="try-grant-after-forget")


def test_binding_and_revision_versions_are_isolated(store):
    service, _, _ = store
    first = publish(service, packet())
    other = ContextService(str(service.db.engine.url), binding("other", "other-robot", "b"), clock=lambda: 1000)
    try:
        assert other.read(request(other), receipt)["status"] == "ACCESS_DENIED"
        assert service.read(request(other), receipt)["status"] == "ACCESS_DENIED"
        private_note = "Resultado privado del segundo titular."
        publish(other, packet(content=private_note))
        assert [hit["content"] for hit in other.read(request(other), receipt)["matches"]] == [private_note]
        assert [hit["content"] for hit in service.read(request(service), receipt)["matches"]] == [FIRST_NOTE]
        with pytest.raises(ContextError, match="NOT_FOUND"):
            other.revoke(first["grant_id"], operation_id="other-revoke")
        with pytest.raises(ContextError, match="VERSION_CONFLICT"):
            service.propose(packet(content="Cambio obsoleto"), operation_id="version-conflict", base_version=0)
        with service.db.session() as session:
            assert list_active_memories(session=session, user_id="owner", robot_id="robot") == []
    finally:
        other.close()


def test_daily_mode_requires_a_daily_proof_and_only_returns_active_approved_notes(store):
    service, now, _ = store
    publish(service, packet(), grant=False)
    service.propose(packet("unapproved", content="Working draft"), operation_id="proposal-only")
    daily = ContextService(str(service.db.engine.url), binding(), clock=lambda: now[0], daily_access=True)
    try:
        legacy = request(daily)
        daily_proof = {**legacy, "window_expires_at": now[0] + 86400}
        assert daily.read(legacy, receipt)["status"] == "ACCESS_DENIED"
        assert service.read(daily_proof, receipt)["status"] == "ACCESS_DENIED"
        assert daily.read({**daily_proof, "window_expires_at": now[0] + 86401}, receipt)["status"] == "ACCESS_DENIED"
        assert daily.read({**daily_proof, "client_id": "other-client"}, receipt)["status"] == "ACCESS_DENIED"
        first = daily.read(daily_proof, receipt)
        assert [hit["content"] for hit in first["matches"]] == [FIRST_NOTE]
        assert daily.read(daily_proof, receipt)["status"] == "OK"
        service.withdraw_source("operaciones", operation_id="withdraw-after-read")
        assert daily.read(daily_proof, receipt)["status"] == "ACCESS_DENIED"
    finally:
        daily.close()


def test_daily_socket_rejects_a_peer_from_a_different_service_with_the_same_uid():
    cgroup = Path("/proc/self/cgroup").read_text().strip().removeprefix("0::")
    source, peer = socket.socketpair()
    with source, peer:
        assert _trusted_peer(source, os.geteuid(), None)
        assert not _trusted_peer(source, os.geteuid(), cgroup + "/different.service")


def test_source_contract_and_result_limit(store):
    service, _, _ = store
    with pytest.raises(ContextError, match="DOCUMENT_SOURCE_REQUIRED"):
        service.propose(packet(kind="resource", sources=[source("record", kind="user_statement")]),
                        operation_id="missing-document")
    with pytest.raises(ContextError, match="MULTIPLE_SOURCES_REQUIRED"):
        service.propose(packet(kind="knowledge_vault"), operation_id="missing-second-source")

    for index in range(5):
        key = f"manual-{index}"
        publish(service, packet(key, title=f"Manual de afiliación {index}", content=f"Versión de {key}."))
    results = service.read(request(service, "manual afiliacion"), receipt)["matches"]
    assert [item["title"] for item in results] == [f"Manual de afiliación {index}" for index in range(3)]


def test_unapproved_recall_proposal_is_hidden_from_existing_telegram_views(store):
    service, _, _ = store
    service.propose(packet(content="Familia y lista del supermercado"), operation_id="proposal-only")
    with service.db.session() as session:
        context = SimpleNamespace(session=session, user=session.get(User, "owner"),
                                  robot=session.get(Robot, "robot"))
        assert collect_robot_folder_state(context=context, current_task_id="fixture").pending_memories == []
        assert collect_super_familiar_context(context=context).pending_memory_count == 0
        assert not any("memorias pendientes" in finding.text for finding in
                       _build_attention_findings(context=context, current_task_id="fixture"))


def test_expiry_during_receipt_and_invalid_receipt_both_fail_closed(store):
    service, now, _ = store
    publish(service, packet())
    with pytest.raises(ContextError, match="INVALID_RECEIPT"):
        service.read(request(service), lambda allowed: "missing")

    def receipt_then_expire(allowed):
        now[0] = 1101
        return receipt(allowed)

    answer = service.read(request(service), receipt_then_expire)
    assert answer == {"status": "ACCESS_DENIED", "matches": [], "zaubern_attempt_receipt_id": RECEIPTS[1]}


def test_revoke_serializes_with_release(store):
    service, _, _ = store
    grant = publish(service, packet())
    writing_receipt = threading.Event()
    finish_receipt = threading.Event()

    def blocked_receipt(allowed):
        writing_receipt.set()
        assert finish_receipt.wait(3)
        return receipt(allowed)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(service.read, request(service), blocked_receipt)
        assert writing_receipt.wait(3)
        revoke = pool.submit(service.revoke, grant["grant_id"], operation_id="concurrent-revoke")
        assert not revoke.done()
        finish_receipt.set()
        assert first.result(timeout=3)["status"] == "OK"
        assert revoke.result(timeout=3)["status"] == "REVOKED"
    assert service.read(request(service), receipt)["status"] == "ACCESS_DENIED"


def test_audit_and_backup_have_no_imported_memory_content(store):
    service, _, migrated = store
    publish(service, packet())
    service.read(request(service), receipt)
    with service.db.session() as session:
        audit = session.scalars(select(ProjectContextAuditEvent)).all()
        assert all(FIRST_NOTE not in event.result_json and QUESTION not in event.result_json for event in audit)
    with closing(sqlite3.connect(migrated["backup_path"])) as connection:
        assert connection.execute("SELECT COUNT(*) FROM memory_items").fetchone()[0] == 0
    assert activation.schema_state(migrated["backup_path"])["new_tables_present"] == []


# CHATTY-MEMORY-E2E-001: reader-side daily-proof acceptance.
# These tests use an injected clock and synthetic receipt callbacks. They do
# not authenticate OAuth, revoke a gateway window or evaluate ChatGPT routing.
@pytest.mark.parametrize(("kind", "key", "terms"), [
    ("core", "daily-preference", "preferencia reportes"),
    ("episodic", "daily-episode", "acuerdo reunion"),
    ("semantic", "daily-fact", "plazo inscripcion"),
    ("procedural", "daily-process", "procedimiento captura"),
    ("resource", "daily-resource", "manual afiliacion"),
    ("knowledge_vault", "daily-vault", "criterios competicion"),
])
def test_daily_all_types_provenance_repeated_reads_and_absolute_expiry(store, kind, key, terms):
    service, now, _ = store
    sources = [source(key)]
    if kind == "resource":
        sources = [source(key, kind="document", reference="fixtures/manual-afiliacion.md")]
    if kind == "knowledge_vault":
        sources.append(source(key + "-secondary", kind="knowledge_reference"))
    prepared = packet(key, kind, terms, f"Dato sintetico de {key}.", [], sources)
    approved = publish(service, prepared, grant=False)
    start = now[0]
    end = start + 86400
    daily = ContextService(str(service.db.engine.url), binding(), clock=lambda: now[0], daily_access=True)
    issued = []

    def issue(allowed):
        receipt_id = f"receipt_daily_fixture_{len(issued) + 1}"
        issued.append((allowed, receipt_id))
        return receipt_id

    def fresh_proof():
        return {
            **request(daily, terms, expires=min(now[0] + 3600, end)),
            "window_expires_at": end,
        }

    def assert_denied(proof):
        result = daily.read(proof, issue)
        assert issued[-1][0] is False
        assert result == {
            "status": "ACCESS_DENIED",
            "matches": [],
            "zaubern_attempt_receipt_id": issued[-1][1],
        }

    try:
        initial_proof = fresh_proof()
        for offset in (0, 6 * 3600, 23 * 3600, 86400 - 1):
            now[0] = start + offset
            if offset == 6 * 3600:
                assert_denied(initial_proof)
            proof = fresh_proof()
            assert proof["window_expires_at"] == end
            assert proof["session_id"] == initial_proof["session_id"]
            result = daily.read(proof, issue)
            assert result["status"] == "OK"
            assert issued[-1][0] is True
            assert result["zaubern_attempt_receipt_id"] == issued[-1][1]
            assert result["matches"] == [{
                "memory_type": kind,
                "title": prepared["title"],
                "content": prepared["content"],
                "revision": 1,
                "content_sha256": approved["content_sha256"],
                "sources": sources,
            }]
        now[0] = end
        assert_denied(fresh_proof())
        assert [allowed for allowed, _ in issued] == [True, False, True, True, True, False]
        assert len({identifier for _, identifier in issued}) == len(issued)
    finally:
        daily.close()


def test_daily_reader_excludes_unapproved_superseded_and_forgotten_records(store):
    service, now, _ = store
    first = packet("daily-target", title="Validacion bosque", content="Revision antigua.",
                   labels=[], sources=[source("daily-target")])
    replacement = {**first, "content": "Revision vigente."}
    publish(service, first, grant=False)
    approved = publish(service, replacement, grant=False, version=1)
    service.propose(packet("daily-proposal", title="Validacion bosque", content="Borrador privado.",
                           labels=[]), operation_id="daily-proposal-only")
    other = packet("daily-other", title="Manual refugio", content="Registro independiente.",
                   labels=[], sources=[source("daily-other")])
    publish(service, other, grant=False)
    daily = ContextService(str(service.db.engine.url), binding(), clock=lambda: now[0], daily_access=True)

    def read(question):
        return daily.read({
            **request(daily, question),
            "window_expires_at": now[0] + 86400,
        }, receipt)

    try:
        result = read("validacion bosque")
        assert result["status"] == "OK"
        assert [hit["content"] for hit in result["matches"]] == [replacement["content"]]
        assert result["matches"][0]["revision"] == 2
        assert result["matches"][0]["content_sha256"] == approved["content_sha256"]
        service.forget("daily-target", operation_id="daily-forget")
        removed = read("validacion bosque")
        assert removed["status"] in {"NO_MATCH", "ACCESS_DENIED"}
        assert removed["matches"] == []
        unrelated = read("manual refugio")
        assert unrelated["status"] == "OK"
        assert [hit["content"] for hit in unrelated["matches"]] == [other["content"]]
        missing = read("meteorologia saturno")
        assert missing["status"] == "NO_MATCH"
        assert missing["matches"] == []
    finally:
        daily.close()


def test_daily_reader_expiry_while_receipt_is_issued_fails_closed(store):
    service, now, _ = store
    publish(service, packet(), grant=False)
    daily = ContextService(str(service.db.engine.url), binding(), clock=lambda: now[0], daily_access=True)
    end = now[0] + 86400
    now[0] = end - 1
    proof = {**request(daily, expires=end), "window_expires_at": end}
    decisions = []

    def issue(allowed):
        decisions.append(allowed)
        now[0] = end
        return receipt(allowed)

    try:
        with pytest.raises(ContextError, match="INVALID_RECEIPT"):
            daily.read(proof, lambda allowed: "missing")
        result = daily.read(proof, issue)
        assert decisions == [True, False]
        assert result == {
            "status": "ACCESS_DENIED",
            "matches": [],
            "zaubern_attempt_receipt_id": RECEIPTS[1],
        }
    finally:
        daily.close()
