from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.models import MemoryItem, ProposedMemory


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def create_proposed_memory(
    *,
    session: Session,
    user_id: str,
    robot_id: str,
    task_id: str,
    memory_type: str,
    proposed_content: str,
    source_text: str,
    importance: str,
    expire_existing: bool = True,
) -> ProposedMemory:
    if expire_existing:
        expire_pending_proposals(session=session, user_id=user_id, robot_id=robot_id)
    proposal = ProposedMemory(
        user_id=user_id,
        robot_id=robot_id,
        task_id=task_id,
        memory_type=memory_type,
        proposed_content=proposed_content,
        source_text=source_text,
        status="PENDING",
    )
    session.add(proposal)
    session.flush()
    proposal.importance = importance  # transient convenience for reply composition
    return proposal


def expire_pending_proposals(*, session: Session, user_id: str, robot_id: str) -> None:
    pending = session.scalars(
        select(ProposedMemory).where(
            ProposedMemory.user_id == user_id,
            ProposedMemory.robot_id == robot_id,
            ProposedMemory.status == "PENDING",
            # Project imports have an explicit, versioned review lifecycle;
            # later Telegram proposals must not silently expire that review.
            ProposedMemory.memory_type != "PROJECT_CONTEXT",
        )
    ).all()
    for proposal in pending:
        proposal.status = "EXPIRED"
        proposal.decided_at = now_utc()


def get_latest_pending_proposal(*, session: Session, user_id: str, robot_id: str) -> ProposedMemory | None:
    return session.scalar(
        select(ProposedMemory)
        .where(
            ProposedMemory.user_id == user_id,
            ProposedMemory.robot_id == robot_id,
            ProposedMemory.status == "PENDING",
            ProposedMemory.memory_type != "PROJECT_CONTEXT",
        )
        .order_by(desc(ProposedMemory.created_at))
        .limit(1)
    )


def list_pending_proposals(*, session: Session, user_id: str, robot_id: str) -> list[ProposedMemory]:
    return session.scalars(
        select(ProposedMemory)
        .where(
            ProposedMemory.user_id == user_id,
            ProposedMemory.robot_id == robot_id,
            ProposedMemory.status == "PENDING",
            ProposedMemory.memory_type != "PROJECT_CONTEXT",
        )
        .order_by(desc(ProposedMemory.created_at))
    ).all()


def get_proposal_by_id(*, session: Session, user_id: str, robot_id: str, proposal_id: str) -> ProposedMemory | None:
    return session.scalar(
        select(ProposedMemory)
        .where(
            ProposedMemory.id == proposal_id,
            ProposedMemory.user_id == user_id,
            ProposedMemory.robot_id == robot_id,
            ProposedMemory.memory_type != "PROJECT_CONTEXT",
        )
        .limit(1)
    )


def approve_proposal(*, session: Session, proposal: ProposedMemory, source: str = "telegram_text") -> MemoryItem:
    if source not in {"telegram_text", "chatgpt_project"}:
        raise ValueError("unsupported memory source")
    if (proposal.memory_type == "PROJECT_CONTEXT") != (source == "chatgpt_project"):
        raise ValueError("project context requires its explicit approval source")
    proposal.status = "APPROVED"
    proposal.decided_at = now_utc()
    memory = MemoryItem(
        user_id=proposal.user_id,
        robot_id=proposal.robot_id,
        memory_type=proposal.memory_type,
        content=proposal.proposed_content,
        display_label=display_label_for_memory_type(proposal.memory_type),
        source=source,
        status="ACTIVE",
        importance="high" if proposal.memory_type == "BOUNDARY_MEMORY" else "normal",
    )
    session.add(memory)
    session.flush()
    return memory


def reject_proposal(*, session: Session, proposal: ProposedMemory) -> None:
    proposal.status = "REJECTED"
    proposal.decided_at = now_utc()


def update_pending_proposal(*, session: Session, proposal: ProposedMemory, content: str) -> ProposedMemory:
    if proposal.status != "PENDING":
        raise ValueError("only pending memory proposals can be edited")
    normalized = " ".join(content.split())[:2500]
    if not normalized:
        raise ValueError("memory proposal content cannot be empty")
    proposal.proposed_content = normalized
    session.flush()
    return proposal


def display_label_for_memory_type(memory_type: str) -> str:
    return {
        "WORK_PREFERENCE": "Preference",
        "BOUNDARY_MEMORY": "Boundary",
        "USER_PROFILE": "Profile",
        "BUSINESS_CONTEXT": "Business context",
        "UPGRADE_INTEREST": "Interés local",
        "TASK_MEMORY": "Memory",
    }.get(memory_type, "Memory")


def pending_display_label_for_memory_type(memory_type: str) -> str:
    return {
        "WORK_PREFERENCE": "Preferencia de trabajo pendiente",
        "BOUNDARY_MEMORY": "Límite del robot pendiente",
        "USER_PROFILE": "Perfil pendiente",
        "BUSINESS_CONTEXT": "Contexto de negocio pendiente",
        "UPGRADE_INTEREST": "Interés local pendiente",
        "TASK_MEMORY": "Memoria pendiente",
    }.get(memory_type, "Memoria pendiente")
