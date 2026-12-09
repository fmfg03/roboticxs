"""Transactional, owner-scoped project context on the existing memory tables.

Construction never creates tables or users. Operator writes require the explicit
database and binding; reads additionally require verified gateway identity and a
persisted attempt receipt. Content is never copied into the audit table.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import time
from urllib.parse import urlsplit
from uuid import uuid4

from sqlalchemy import select, text

from app.db import Database
from app.memory_service import approve_proposal, create_proposed_memory
from app.models import (
    MemoryItem, ProposedMemory, ProjectContext, ProjectContextAuditEvent,
    ProjectContextReadGrant, ProjectContextRevision, ProjectContextWithdrawnSource, Robot, User,
)

from app.memory_recall_contract import (
    CONTEXT_KEY, ContextError, HEX, MAX_RESULTS, MAX_RESULT_BYTES,
    bounded_text as _string, canonical_json, canonical_packet, packet_sha256,
    search_terms, valid_question,
)

BINDING_KEYS = frozenset({"issuer", "subject_fingerprint", "client_id", "user_id", "robot_id"})
READ_KEYS = frozenset({"question", "issuer", "subject_fingerprint", "client_id", "session_id", "proof_expires_at"})
DAILY_READ_KEYS = READ_KEYS | {"window_expires_at"}
DAY = 86400
IDENTIFIER = re.compile(r"[A-Za-z0-9._:-]{1,160}\Z")
RECEIPT_ID = re.compile(r"receipt_[A-Za-z0-9_-]{1,128}\Z")


def validate_binding(binding: dict) -> dict:
    if not isinstance(binding, dict) or set(binding) != BINDING_KEYS:
        raise ContextError("INVALID_BINDING")
    if not all(_string(value, 500) for value in binding.values()):
        raise ContextError("INVALID_BINDING")
    issuer = urlsplit(binding["issuer"])
    if (issuer.scheme != "https" or not issuer.hostname or issuer.username or issuer.password or issuer.query or issuer.fragment
            or not HEX.fullmatch(binding["subject_fingerprint"])
            or not all(IDENTIFIER.fullmatch(binding[key]) for key in ("client_id", "user_id", "robot_id"))
            or binding["user_id"] == "server-owner" or binding["robot_id"] == "server-owner"):
        raise ContextError("INVALID_BINDING")
    return dict(binding)


class ContextService:
    def __init__(self, database_url: str, binding: dict, *, clock=time.time, daily_access=False):
        if not isinstance(database_url, str) or not database_url.startswith("sqlite:////"):
            raise ContextError("EXPLICIT_SQLITE_DATABASE_REQUIRED")
        database_path = database_url[len("sqlite:///"):]
        if not Path(database_path).is_file() or "?" in database_path or "#" in database_path:
            raise ContextError("DATABASE_NOT_FOUND")
        self.binding = validate_binding(binding)
        self.scope_fingerprint = hashlib.sha256(canonical_json(self.binding).encode()).hexdigest()
        self.db = Database(database_url)
        self.clock = clock
        self.daily_access = daily_access
        try:
            with self.db.session() as session:
                self._owner(session)
                session.execute(text("SELECT 1 FROM project_context_search LIMIT 1"))
        except Exception:
            self.db.engine.dispose()
            raise

    def close(self):
        self.db.engine.dispose()

    def _owner(self, session):
        owner = session.get(User, self.binding["user_id"])
        robot = session.get(Robot, self.binding["robot_id"])
        if owner is None or robot is None or robot.user_id != owner.id or not robot.active:
            raise ContextError("OWNER_BINDING_NOT_FOUND")

    @contextmanager
    def _transaction(self):
        with self.db.session() as session:
            session.execute(text("BEGIN IMMEDIATE"))
            self._owner(session)
            yield session

    def _context(self, session, context_key):
        return session.scalar(select(ProjectContext).where(
            ProjectContext.user_id == self.binding["user_id"],
            ProjectContext.robot_id == self.binding["robot_id"],
            ProjectContext.context_key == context_key,
        ))

    def _scoped_contexts(self):
        return (
            ProjectContext.user_id == self.binding["user_id"],
            ProjectContext.robot_id == self.binding["robot_id"],
        )

    def _revision(self, session, *, proposal_id=None, revision_id=None):
        criterion = (
            ProjectContextRevision.proposal_id == proposal_id if proposal_id
            else ProjectContextRevision.id == revision_id
        )
        result = session.execute(
            select(ProjectContext, ProjectContextRevision)
            .join(ProjectContextRevision, ProjectContextRevision.context_id == ProjectContext.id)
            .where(*self._scoped_contexts(), criterion)
        ).one_or_none()
        if result is None:
            raise ContextError("NOT_FOUND")
        return result

    @staticmethod
    def _memory(session, context, memory_id):
        return session.scalar(select(MemoryItem).where(
            MemoryItem.id == memory_id, MemoryItem.user_id == context.user_id,
            MemoryItem.robot_id == context.robot_id,
        ))

    @staticmethod
    def _proposal(session, context, proposal_id):
        return session.scalar(select(ProposedMemory).where(
            ProposedMemory.id == proposal_id, ProposedMemory.user_id == context.user_id,
            ProposedMemory.robot_id == context.robot_id,
        ))

    def _replay(self, session, operation_id, kind, payload):
        if not isinstance(operation_id, str) or not IDENTIFIER.fullmatch(operation_id):
            raise ContextError("INVALID_OPERATION_ID")
        digest = hashlib.sha256(canonical_json({"binding": self.binding, "operation": kind, "payload": payload}).encode()).hexdigest()
        event = session.scalar(select(ProjectContextAuditEvent).where(
            ProjectContextAuditEvent.scope_fingerprint == self.scope_fingerprint,
            ProjectContextAuditEvent.operation_id == operation_id,
        ))
        if event is not None:
            if event.request_sha256 != digest or event.operation != kind:
                raise ContextError("OPERATION_CONFLICT")
            return digest, json.loads(event.result_json)
        return digest, None

    def _record(self, session, operation_id, kind, digest, result, context=None, revision=None, session_id=None):
        session.add(ProjectContextAuditEvent(
            scope_fingerprint=self.scope_fingerprint,
            operation_id=operation_id, operation=kind, request_sha256=digest,
            context_id=context.id if context else None, revision_id=revision.id if revision else None,
            actor_fingerprint=self.binding["subject_fingerprint"], session_fingerprint=session_id,
            result_json=canonical_json(result),
        ))
        session.flush()
        return result

    @staticmethod
    def _summary(context, revision):
        return {"context_id": context.context_key, "proposal_id": revision.proposal_id, "revision_id": revision.id,
                "revision": revision.revision_number, "base_version": revision.base_version,
                "active_version": context.version, "version": context.version,
                "content_sha256": revision.packet_sha256, "status": revision.status}

    def propose(self, packet, *, operation_id, base_version=0):
        clean = canonical_packet(packet)
        if type(base_version) is not int or base_version < 0:
            raise ContextError("INVALID_ARGUMENT")
        digest = packet_sha256(clean)
        with self._transaction() as session:
            request_hash, replay = self._replay(session, operation_id, "propose", {"hash": digest, "base_version": base_version})
            if replay is not None:
                return replay
            context = self._context(session, clean["context_id"])
            if context is None:
                context = ProjectContext(user_id=self.binding["user_id"], robot_id=self.binding["robot_id"], context_key=clean["context_id"])
                session.add(context)
                session.flush()
            existing = session.scalar(select(ProjectContextRevision).where(ProjectContextRevision.context_id == context.id, ProjectContextRevision.packet_sha256 == digest))
            if existing is not None:
                return self._record(session, operation_id, "propose", request_hash, self._summary(context, existing), context, existing)
            if context.version != base_version:
                raise ContextError("VERSION_CONFLICT")
            if self._withdrawn(session, clean):
                raise ContextError("SOURCE_WITHDRAWN")
            proposal = create_proposed_memory(session=session, user_id=context.user_id, robot_id=context.robot_id,
                task_id="project-context:" + operation_id, memory_type="PROJECT_CONTEXT", proposed_content=clean["content"],
                source_text=canonical_json(clean), importance="normal", expire_existing=False)
            revision = ProjectContextRevision(context_id=context.id, proposal_id=proposal.id, revision_number=context.next_revision,
                base_version=base_version, packet_json=canonical_json(clean), packet_sha256=digest)
            context.next_revision += 1
            session.add(revision)
            session.flush()
            return self._record(session, operation_id, "propose", request_hash, self._summary(context, revision), context, revision)

    def review(self, proposal_id):
        with self.db.session() as session:
            self._owner(session)
            context, revision = self._revision(session, proposal_id=proposal_id)
            active = session.scalar(select(ProjectContextRevision).where(ProjectContextRevision.id == context.active_revision_id,
                ProjectContextRevision.context_id == context.id)) if context.active_revision_id else None
            return {**self._summary(context, revision), "packet": json.loads(revision.packet_json),
                    "active_packet": json.loads(active.packet_json) if active else None}

    def _verified_packet(self, session, context, revision):
        try:
            packet = canonical_packet(json.loads(revision.packet_json))
        except (ContextError, ValueError, TypeError):
            return None
        proposal = self._proposal(session, context, revision.proposal_id)
        if (packet_sha256(packet) != revision.packet_sha256 or packet["context_id"] != context.context_key
                or proposal is None
                or proposal.user_id != context.user_id or proposal.robot_id != context.robot_id
                or proposal.proposed_content != packet["content"] or proposal.source_text != canonical_json(packet)
                or proposal.memory_type != "PROJECT_CONTEXT"
                or self._withdrawn(session, packet)):
            return None
        return packet

    @staticmethod
    def _approval_ref(approval_ref):
        if not _string(approval_ref, 500):
            raise ContextError("APPROVAL_REFERENCE_REQUIRED")

    def approve(self, proposal_id, *, expected_hash, base_version, approval_ref, operation_id):
        self._approval_ref(approval_ref)
        if type(base_version) is not int or not isinstance(expected_hash, str) or not HEX.fullmatch(expected_hash):
            raise ContextError("INVALID_ARGUMENT")
        with self._transaction() as session:
            request_hash, replay = self._replay(session, operation_id, "approve", {"proposal_id": proposal_id, "hash": expected_hash, "base_version": base_version, "approval_ref": approval_ref})
            if replay is not None:
                return replay
            context, revision = self._revision(session, proposal_id=proposal_id)
            proposal = self._proposal(session, context, proposal_id)
            packet = self._verified_packet(session, context, revision)
            if revision.packet_sha256 != expected_hash or packet is None:
                raise ContextError("HASH_MISMATCH")
            if revision.status != "PENDING" or proposal.status != "PENDING":
                raise ContextError("PROPOSAL_NOT_PENDING")
            if revision.base_version != base_version or context.version != base_version:
                raise ContextError("VERSION_CONFLICT")
            if context.active_revision_id:
                previous = session.scalar(select(ProjectContextRevision).where(ProjectContextRevision.id == context.active_revision_id,
                    ProjectContextRevision.context_id == context.id))
                if previous is None:
                    raise ContextError("INTEGRITY_ERROR")
                previous_memory = self._memory(session, context, previous.memory_id)
                if previous_memory is None or previous_memory.user_id != context.user_id or previous_memory.robot_id != context.robot_id:
                    raise ContextError("INTEGRITY_ERROR")
                self._unindex(session, previous.id)
                previous.status = "SUPERSEDED"
                previous_memory.status = "SUPERSEDED"
                previous_memory.updated_at = datetime.now(timezone.utc)
            self._revoke_context(session, context)
            memory = approve_proposal(session=session, proposal=proposal, source="chatgpt_project")
            revision.memory_id = memory.id
            revision.status = "APPROVED"
            revision.approved_by = self.binding["subject_fingerprint"]
            revision.approval_ref = approval_ref
            revision.approved_at = datetime.now(timezone.utc)
            context.active_revision_id = revision.id
            context.version += 1
            self._index(session, revision.id, packet)
            return self._record(session, operation_id, "approve", request_hash, self._summary(context, revision), context, revision)

    def _revoke_context(self, session, context):
        grants = session.scalars(select(ProjectContextReadGrant).where(ProjectContextReadGrant.context_id == context.id, ProjectContextReadGrant.revoked_at.is_(None))).all()
        for grant in grants:
            grant.revoked_at = int(self.clock())

    def _effective(self, session, context):
        if context is None or context.active_revision_id is None:
            return None
        revision = session.scalar(select(ProjectContextRevision).where(ProjectContextRevision.id == context.active_revision_id,
            ProjectContextRevision.context_id == context.id))
        if revision is None or revision.context_id != context.id or revision.status != "APPROVED" or revision.approved_by != self.binding["subject_fingerprint"] or not revision.approval_ref:
            return None
        packet = self._verified_packet(session, context, revision)
        memory = self._memory(session, context, revision.memory_id) if revision.memory_id else None
        proposal = self._proposal(session, context, revision.proposal_id)
        if (packet is None or memory is None or proposal.status != "APPROVED" or memory.status != "ACTIVE"
                or memory.content != packet["content"] or memory.source != "chatgpt_project" or memory.memory_type != "PROJECT_CONTEXT"
                or memory.user_id != context.user_id or memory.robot_id != context.robot_id):
            return None
        return revision, packet

    def grant(self, revision_id, *, expected_hash, expires_at, approval_ref, operation_id):
        self._approval_ref(approval_ref)
        if not isinstance(expected_hash, str) or not HEX.fullmatch(expected_hash) or type(expires_at) is not int:
            raise ContextError("INVALID_ARGUMENT")
        with self._transaction() as session:
            request_hash, replay = self._replay(session, operation_id, "grant", {"revision_id": revision_id, "hash": expected_hash, "expires_at": expires_at, "approval_ref": approval_ref})
            if replay is not None:
                return replay
            if not self.clock() < expires_at <= self.clock() + 1800:
                raise ContextError("INVALID_EXPIRY")
            context, revision = self._revision(session, revision_id=revision_id)
            effective = self._effective(session, context)
            if effective is None or effective[0].id != revision.id or revision.packet_sha256 != expected_hash:
                raise ContextError("REVISION_NOT_EFFECTIVE")
            grant = ProjectContextReadGrant(context_id=context.id, revision_id=revision.id, packet_sha256=expected_hash,
                user_id=context.user_id, robot_id=context.robot_id, issuer=self.binding["issuer"],
                subject_fingerprint=self.binding["subject_fingerprint"], client_id=self.binding["client_id"],
                expires_at=expires_at, approval_ref=approval_ref)
            session.add(grant)
            session.flush()
            result = {"grant_id": grant.id, "revision_id": revision.id, "content_sha256": expected_hash, "expires_at": expires_at, "status": "GRANTED"}
            return self._record(session, operation_id, "grant", request_hash, result, context, revision)

    def revoke(self, grant_id, *, operation_id):
        with self._transaction() as session:
            digest, replay = self._replay(session, operation_id, "revoke", {"grant_id": grant_id})
            if replay is not None:
                return replay
            grant = session.scalar(select(ProjectContextReadGrant).where(
                ProjectContextReadGrant.id == grant_id,
                ProjectContextReadGrant.user_id == self.binding["user_id"],
                ProjectContextReadGrant.robot_id == self.binding["robot_id"],
                ProjectContextReadGrant.issuer == self.binding["issuer"],
                ProjectContextReadGrant.subject_fingerprint == self.binding["subject_fingerprint"],
                ProjectContextReadGrant.client_id == self.binding["client_id"],
            ))
            if grant is None:
                raise ContextError("NOT_FOUND")
            context, revision = self._revision(session, revision_id=grant.revision_id)
            if grant.context_id != context.id:
                raise ContextError("NOT_FOUND")
            if grant.revoked_at is None:
                grant.revoked_at = int(self.clock())
            return self._record(session, operation_id, "revoke", digest,
                                {"grant_id": grant.id, "status": "REVOKED"}, context, revision)

    def forget(self, context_key, *, operation_id):
        with self._transaction() as session:
            digest, replay = self._replay(session, operation_id, "forget", {"context_id": context_key})
            if replay is not None:
                return replay
            context = self._context(session, context_key)
            if context is None or context.active_revision_id is None:
                raise ContextError("NOT_FOUND")
            _, revision = self._revision(session, revision_id=context.active_revision_id)
            if revision.context_id != context.id:
                raise ContextError("INTEGRITY_ERROR")
            memory = self._memory(session, context, revision.memory_id)
            if memory is None:
                raise ContextError("INTEGRITY_ERROR")
            memory.status = "FORGOTTEN"
            memory.updated_at = datetime.now(timezone.utc)
            revision.status = "FORGOTTEN"
            context.active_revision_id = None
            context.version += 1
            self._unindex(session, revision.id)
            self._revoke_context(session, context)
            return self._record(session, operation_id, "forget", digest,
                                {"context_id": context.context_key, "status": "FORGOTTEN"}, context, revision)

    def _withdrawn(self, session, packet):
        return session.scalar(select(ProjectContextWithdrawnSource.source_id).where(
            ProjectContextWithdrawnSource.user_id == self.binding["user_id"],
            ProjectContextWithdrawnSource.robot_id == self.binding["robot_id"],
            ProjectContextWithdrawnSource.source_id.in_([source["source_id"] for source in packet["sources"]]),
        ).limit(1)) is not None

    def withdraw_source(self, source_id, *, operation_id):
        if not isinstance(source_id, str) or not CONTEXT_KEY.fullmatch(source_id):
            raise ContextError("INVALID_SOURCE")
        with self._transaction() as session:
            digest, replay = self._replay(session, operation_id, "withdraw-source", {"source_id": source_id})
            if replay is not None:
                return replay
            key = (self.binding["user_id"], self.binding["robot_id"], source_id)
            if session.get(ProjectContextWithdrawnSource, key) is None:
                session.add(ProjectContextWithdrawnSource(
                    user_id=key[0], robot_id=key[1], source_id=key[2], withdrawn_at=int(self.clock()),
                ))
            revisions = session.execute(
                select(ProjectContext, ProjectContextRevision)
                .join(ProjectContextRevision, ProjectContext.active_revision_id == ProjectContextRevision.id)
                .where(*self._scoped_contexts(), ProjectContextRevision.context_id == ProjectContext.id)
            )
            for context, revision in revisions:
                packet = canonical_packet(json.loads(revision.packet_json))
                if any(source["source_id"] == source_id for source in packet["sources"]):
                    self._unindex(session, revision.id)
                    self._revoke_context(session, context)
            return self._record(session, operation_id, "withdraw-source", digest,
                                {"source_id": source_id, "status": "WITHDRAWN"})

    @staticmethod
    def _unindex(session, revision_id):
        session.execute(text("DELETE FROM project_context_search WHERE revision_id=:revision_id"),
                        {"revision_id": revision_id})

    @staticmethod
    def _index(session, revision_id, packet):
        session.execute(text("""
            INSERT INTO project_context_search(revision_id, title, labels, body)
            VALUES (:revision_id, :title, :labels, :body)
        """), {
            "revision_id": revision_id,
            "title": " ".join(search_terms(packet["title"])),
            "labels": " ".join(search_terms(" ".join(packet["labels"]))),
            "body": " ".join(search_terms(packet["content"])),
        })

    def _proof_valid(self, request):
        keys = DAILY_READ_KEYS if self.daily_access else READ_KEYS
        now = self.clock()
        if not (
            isinstance(request, dict) and set(request) == keys
            and valid_question(request["question"])
            and all(request[name] == self.binding[name] for name in ("issuer", "subject_fingerprint", "client_id"))
            and isinstance(request["session_id"], str) and HEX.fullmatch(request["session_id"])
            and type(request["proof_expires_at"]) is int and request["proof_expires_at"] > now
        ):
            return False
        return not self.daily_access or (
            type(request["window_expires_at"]) is int
            and request["proof_expires_at"] <= request["window_expires_at"] <= now + DAY
        )

    def _eligible(self):
        approved = (
            select(ProjectContext, ProjectContextRevision)
            .join(ProjectContextRevision, ProjectContext.active_revision_id == ProjectContextRevision.id)
            .where(
                *self._scoped_contexts(), ProjectContextRevision.status == "APPROVED",
                ProjectContextRevision.context_id == ProjectContext.id,
                ProjectContextRevision.approved_by == self.binding["subject_fingerprint"],
            )
        )
        if self.daily_access:
            return approved
        grant = ProjectContextReadGrant
        active_grant = select(grant.id).where(
            grant.context_id == ProjectContext.id,
            grant.revision_id == ProjectContextRevision.id,
            grant.packet_sha256 == ProjectContextRevision.packet_sha256,
            grant.user_id == self.binding["user_id"], grant.robot_id == self.binding["robot_id"],
            grant.issuer == self.binding["issuer"], grant.subject_fingerprint == self.binding["subject_fingerprint"],
            grant.client_id == self.binding["client_id"], grant.revoked_at.is_(None), grant.expires_at > self.clock(),
        ).exists()
        return approved.where(active_grant)

    def _matches(self, session, terms):
        if not terms:
            return []
        expression = " OR ".join('"'+term+'"' for term in terms)
        hits = text("""
            EXISTS (SELECT 1 FROM project_context_search
                    WHERE project_context_search MATCH :expression
                      AND revision_id = project_context_revisions.id)
        """)
        candidates = session.execute(
            self._eligible().where(hits).order_by(ProjectContext.context_key).limit(64),
            {"expression": expression},
        )
        matches = []
        wanted = set(terms)
        for context, _ in candidates:
            effective = self._effective(session, context)
            if effective is None:
                continue
            revision, packet = effective
            headline = set(search_terms(packet["title"] + " " + " ".join(packet["labels"])))
            tokens = headline | set(search_terms(packet["content"]))
            overlap = wanted & tokens
            if len(overlap) >= min(2, len(wanted)):
                score = (len(overlap), len(wanted & headline))
                matches.append((score, context, revision, packet))
        matches.sort(key=lambda hit: hit[0], reverse=True)
        return matches[:MAX_RESULTS]

    def _previously_released(self, session, digest, family):
        return session.scalar(select(ProjectContextAuditEvent.id).where(
            ProjectContextAuditEvent.operation == "recall-allowed",
            ProjectContextAuditEvent.scope_fingerprint == self.scope_fingerprint,
            ProjectContextAuditEvent.session_fingerprint == family,
            ProjectContextAuditEvent.request_sha256 == digest,
        ).limit(1)) is not None

    @staticmethod
    def _result_note(packet, revision):
        return {
            "memory_type": packet["memory_type"], "title": packet["title"], "content": packet["content"],
            "revision": revision.revision_number, "content_sha256": revision.packet_sha256,
            "sources": packet["sources"],
        }

    def _selection(self, session, request, terms, digest):
        if not self._proof_valid(request):
            return "ACCESS_DENIED", []
        selected = self._matches(session, terms)
        if selected:
            return "OK", selected
        if self._previously_released(session, digest, request["session_id"]):
            return "ACCESS_DENIED", []
        if not self.daily_access and session.execute(self._eligible().limit(1)).first() is None:
            return "ACCESS_DENIED", []
        return "NO_MATCH", []

    @staticmethod
    def _receipt(callback, allowed):
        receipt_id = callback(allowed)
        if not isinstance(receipt_id, str) or not RECEIPT_ID.fullmatch(receipt_id):
            raise ContextError("INVALID_RECEIPT")
        return receipt_id

    def read(self, request, issue_receipt):
        """Authorize under the same SQLite write lock used by revoke and forget."""
        with self._transaction() as session:
            valid = self._proof_valid(request)
            family = request["session_id"] if valid else None
            terms = search_terms(request["question"], maximum=12) if valid else ()
            digest = hashlib.sha256(canonical_json([self.binding, family, terms]).encode()).hexdigest()
            status, selected = self._selection(session, request, terms, digest)
            receipt_id = self._receipt(issue_receipt, status != "ACCESS_DENIED")
            session.expire_all()
            final_status, final = self._selection(session, request, terms, digest)
            if status != "ACCESS_DENIED" and (
                final_status != status or [hit[2].id for hit in final] != [hit[2].id for hit in selected]
            ):
                status, final = "ACCESS_DENIED", []
                receipt_id = self._receipt(issue_receipt, False)
            notes = []
            released = []
            if status == "OK":
                for _, context, revision, packet in final:
                    note = self._result_note(packet, revision)
                    if len(canonical_json(notes + [note]).encode()) > MAX_RESULT_BYTES - 256:
                        break
                    notes.append(note)
                    released.append(revision.id)
                if not notes:
                    raise ContextError("RESPONSE_LIMIT")
            first = final[0] if notes else None
            result = {"status": status, "matches": notes, "zaubern_attempt_receipt_id": receipt_id}
            self._record(
                session, "recall:" + str(uuid4()), "recall-allowed" if notes else "recall-empty", digest,
                {"status": status, "receipt_id": receipt_id, "revision_ids": released},
                first[1] if first else None, first[2] if first else None, family,
            )
            return result
