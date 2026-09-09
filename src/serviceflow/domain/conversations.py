"""Durable S2 conversation state and the narrow model-tool boundary."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from serviceflow.db.models import Action, Asset, Booking, Conversation, ConversationTurn, Slot
from serviceflow.domain import actions, policies, replacements
from serviceflow.domain.contracts import ActionRequest, Actor, DomainError
from serviceflow.domain.slot_choices import reference_index

LEASE_SECONDS = 45
Clock = datetime | Callable[[], datetime]


class _NoArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _AskCustomerArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    field: Literal["intent", "asset", "slot", "clarify"]


class _BookingArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["BOOKING_CREATE", "BOOKING_CHANGE", "BOOKING_CANCEL"]
    asset_id: UUID
    slot_id: UUID | None = None
    booking_id: UUID | None = None

    def action_request(self) -> ActionRequest:
        if self.kind == "BOOKING_CREATE" and (self.slot_id is None or self.booking_id is not None):
            raise ValueError("create requires slot_id only")
        if self.kind == "BOOKING_CHANGE" and (self.slot_id is None or self.booking_id is None):
            raise ValueError("change requires booking_id and slot_id")
        if self.kind == "BOOKING_CANCEL" and (self.booking_id is None or self.slot_id is not None):
            raise ValueError("cancel requires booking_id only")
        return ActionRequest(self.kind, self.asset_id, self.slot_id, self.booking_id)


class _EligibilityArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    asset_id: UUID
    part: str = Field(min_length=1, max_length=200)


class _ReplacementArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    asset_id: UUID
    part: Literal["filter", "motor"]
    destination: Literal["demo-home", "demo-office"]


class _HandoffArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(min_length=1, max_length=500)


TOOL_MODELS: dict[str, type[BaseModel]] = {
    "ask_customer": _AskCustomerArguments,
    "list_slots": _NoArguments,
    "get_owned_assets": _NoArguments,
    "propose_booking": _BookingArguments,
    "check_eligibility": _EligibilityArguments,
    "request_handoff": _HandoffArguments,
    "propose_replacement": _ReplacementArguments,
}


@dataclass(frozen=True)
class PreparedTurn:
    turn_id: UUID
    token: UUID
    context: dict[str, Any]
    messages: list[dict[str, str]]


def _conversation(
    session: Session, actor: Actor, conversation_id: UUID, *, lock: bool = False
) -> Conversation:
    statement = select(Conversation).where(
        Conversation.id == conversation_id,
        Conversation.tenant_id == actor.tenant_id,
        Conversation.customer_id == actor.customer_id,
    )
    if lock:
        statement = statement.with_for_update()
    conversation = session.scalar(statement.execution_options(populate_existing=True))
    if conversation is None:
        raise DomainError("not_found", "Conversation not found", 404)
    return conversation


def _lock_and_now(session: Session, actor: Actor, now: Clock) -> datetime:
    """Use S1's tenant lock before every mutable conversation row."""
    actions._lock_tenant(session, actor.tenant_id)
    return now() if callable(now) else now


def _recover_expired_processing(
    conversation: Conversation, session: Session, now: datetime
) -> None:
    if conversation.processing_until is None or conversation.processing_until > now:
        return
    expired = session.scalars(
        select(ConversationTurn).where(
            ConversationTurn.conversation_id == conversation.id,
            ConversationTurn.status == "PROCESSING",
            ConversationTurn.conversation_version == conversation.version,
        )
    )
    for turn in expired:
        turn.status = "FAILED"
        turn.assistant_text = (
            "응답 처리 시간이 초과되었습니다. 같은 요청 키로 다시 시도하지 말고 "
            "새 메시지를 보내 주세요."
        )
    conversation.processing_token = None
    conversation.processing_until = None


def _ensure_customer_ai_active(session: Session, actor: Actor) -> None:
    from serviceflow.db.handoff_models import HandoffCase

    paused = session.scalar(
        select(Conversation.id)
        .where(
            Conversation.tenant_id == actor.tenant_id,
            Conversation.customer_id == actor.customer_id,
            Conversation.status == "NEEDS_HUMAN",
        )
        .limit(1)
    )
    if paused is not None:
        raise DomainError("needs_human", "A human support handoff is already active", 409)
    active_case = session.scalar(
        select(HandoffCase.id)
        .where(
            HandoffCase.tenant_id == actor.tenant_id,
            HandoffCase.customer_id == actor.customer_id,
            HandoffCase.status.in_(("OPEN", "ASSIGNED")),
        )
        .limit(1)
    )
    if active_case is not None:
        raise DomainError("needs_human", "A human support handoff is already active", 409)


def create_conversation(session: Session, actor: Actor, now: Clock) -> Conversation:
    current_now = _lock_and_now(session, actor, now)
    _ensure_customer_ai_active(session, actor)
    conversation = Conversation(
        tenant_id=actor.tenant_id,
        customer_id=actor.customer_id,
        status="ACTIVE",
        version=0,
        created_at=current_now,
    )
    session.add(conversation)
    session.flush()
    return conversation


def list_conversations(session: Session, actor: Actor) -> list[Conversation]:
    return list(
        session.scalars(
            select(Conversation)
            .where(
                Conversation.tenant_id == actor.tenant_id,
                Conversation.customer_id == actor.customer_id,
            )
            .order_by(Conversation.created_at.desc(), Conversation.id.desc())
            .limit(20)
        )
    )


def _context(session: Session, actor: Actor, now: datetime) -> dict[str, Any]:
    from serviceflow.db.handoff_models import HandoffCase

    # Structural server state only: staff notes are not model instructions or approval.
    statuses = set(
        session.scalars(
            select(HandoffCase.status)
            .where(
                HandoffCase.tenant_id == actor.tenant_id,
                HandoffCase.customer_id == actor.customer_id,
            )
            .distinct()
        )
    )
    handoff_status = next(
        (status for status in ("OPEN", "ASSIGNED", "RESOLVED") if status in statuses), "NONE"
    )
    assets = list(
        session.scalars(
            select(Asset)
            .where(Asset.tenant_id == actor.tenant_id, Asset.customer_id == actor.customer_id)
            .order_by(Asset.name, Asset.id)
        )
    )
    occupied = exists().where(
        Booking.tenant_id == Slot.tenant_id, Booking.slot_id == Slot.id, Booking.status == "ACTIVE"
    )
    slots = list(
        session.scalars(
            select(Slot)
            .where(Slot.tenant_id == actor.tenant_id, Slot.starts_at > now, ~occupied)
            .order_by(Slot.starts_at, Slot.id)
            .limit(20)
        )
    )
    rows = session.execute(
        select(Booking, Slot.starts_at)
        .join(Slot, (Slot.id == Booking.slot_id) & (Slot.tenant_id == Booking.tenant_id))
        .where(
            Booking.tenant_id == actor.tenant_id,
            Booking.customer_id == actor.customer_id,
            Booking.status == "ACTIVE",
        )
        .order_by(Slot.starts_at, Booking.id)
    )
    return {
        "assets": [{"id": str(asset.id), "name": asset.name} for asset in assets],
        "slots": [{"id": str(slot.id), "starts_at": slot.starts_at.isoformat()} for slot in slots],
        "bookings": [
            {
                "id": str(booking.id),
                "asset_id": str(booking.asset_id),
                "slot_id": str(booking.slot_id),
                "starts_at": starts_at.isoformat(),
                "version": booking.version,
            }
            for booking, starts_at in rows
        ],
        "now": now.isoformat(),
        "timezone": "Asia/Seoul",
        "policy_version": policies.POLICY_VERSION,
        "handoff": {
            "status": handoff_status,
            "ai_resumed": handoff_status == "RESOLVED",
            "customer_confirmation_required": True,
        },
    }


def _displayed_slots(
    session: Session, actor: Actor, conversation_id: UUID, before_version: int, now: datetime
) -> list[dict[str, Any]] | None:
    prior = session.scalars(
        select(ConversationTurn)
        .where(
            ConversationTurn.conversation_id == conversation_id,
            ConversationTurn.tenant_id == actor.tenant_id,
            ConversationTurn.customer_id == actor.customer_id,
            ConversationTurn.conversation_version < before_version,
        )
        .order_by(ConversationTurn.conversation_version.desc())
        .limit(6)
    )
    expected_version = before_version - 1
    for previous in prior:
        # Staff resume increments the conversation without a customer turn. That gap invalidates
        # old choices for both model-requested and direct API handoffs, without rewriting history.
        if previous.conversation_version != expected_version:
            return None
        expected_version -= 1
        if previous.status != "COMPLETED" or previous.action_id is not None:
            return None
        if previous.displayed_slots is None:
            continue
        choices = previous.displayed_slots
        occupied = exists().where(
            Booking.tenant_id == Slot.tenant_id,
            Booking.slot_id == Slot.id,
            Booking.status == "ACTIVE",
        )
        available = {
            str(slot.id): slot.starts_at
            for slot in session.scalars(
                select(Slot).where(
                    Slot.tenant_id == actor.tenant_id,
                    Slot.id.in_([UUID(choice["id"]) for choice in choices]),
                    Slot.starts_at > now,
                    ~occupied,
                )
            )
        }
        return [
            {
                **choice,
                "available": available.get(choice["id"])
                == datetime.fromisoformat(choice["starts_at"]),
            }
            for choice in choices
        ]
    return None


def _normalize_booking(
    session: Session,
    actor: Actor,
    turn: ConversationTurn,
    arguments: _BookingArguments,
    now: datetime,
) -> _BookingArguments | _AskCustomerArguments:
    if arguments.kind == "BOOKING_CANCEL":
        return arguments
    # Resolve identity before recovering missing input; foreign IDs must still fail.
    actions._owned_asset(session, actor, arguments.asset_id)
    if arguments.kind == "BOOKING_CHANGE":
        if arguments.booking_id is None:
            raise DomainError("invalid_action", "Change requires an owned booking", 422)
        actions._owned_booking(session, actor, arguments.booking_id, arguments.asset_id)
    elif arguments.booking_id is not None:
        raise DomainError("invalid_action", "Create cannot reference a booking", 422)
    if arguments.slot_id is not None:
        # Never hide a forged/foreign slot behind ordinal normalization.
        if (
            session.scalar(
                select(Slot.id).where(
                    Slot.id == arguments.slot_id, Slot.tenant_id == actor.tenant_id
                )
            )
            is None
        ):
            raise DomainError("not_found", "Slot not found", 404)
    reference = reference_index(turn.user_text)
    if reference is not None:
        choices = _displayed_slots(
            session, actor, turn.conversation_id, turn.conversation_version, now
        )
        if reference == "ambiguous":
            return _AskCustomerArguments(field="slot")
        if choices is None:
            # Standalone earliest/first requests remain valid; an unseen displayed list does not.
            if reference == -1 or re.search(
                r"shown|showed|offered|listed|displayed|보여|안내|목록", turn.user_text, re.I
            ):
                return _AskCustomerArguments(field="slot")
            return (
                arguments if arguments.slot_id is not None else _AskCustomerArguments(field="slot")
            )
        if not choices:
            return _AskCustomerArguments(field="slot")
        if reference >= len(choices) or not choices[reference]["available"]:
            return _AskCustomerArguments(field="slot")
        return arguments.model_copy(update={"slot_id": UUID(choices[reference]["id"])})
    if arguments.slot_id is None:
        return _AskCustomerArguments(field="slot")
    return arguments


def prepare_message(
    session: Session,
    actor: Actor,
    conversation_id: UUID,
    message: str,
    idempotency_key: str,
    now: Clock,
) -> PreparedTurn | None:
    current_now = _lock_and_now(session, actor, now)
    conversation = _conversation(session, actor, conversation_id, lock=True)
    _recover_expired_processing(conversation, session, current_now)
    existing = session.scalar(
        select(ConversationTurn).where(
            ConversationTurn.conversation_id == conversation.id,
            ConversationTurn.idempotency_key == idempotency_key,
        )
    )
    if existing is not None:
        if existing.user_text != message:
            raise DomainError(
                "idempotency_conflict", "Message key was used for different text", 409
            )
        return None
    _ensure_customer_ai_active(session, actor)
    if conversation.status != "ACTIVE":
        raise DomainError("needs_human", "A human support handoff is active", 409)
    if conversation.processing_token is not None:
        raise DomainError("conversation_processing", "Another message is still processing", 409)
    conversation.version += 1
    token = uuid4()
    turn = ConversationTurn(
        tenant_id=actor.tenant_id,
        customer_id=actor.customer_id,
        conversation_id=conversation.id,
        idempotency_key=idempotency_key,
        user_text=message,
        status="PROCESSING",
        conversation_version=conversation.version,
        created_at=current_now,
    )
    conversation.processing_token = token
    conversation.processing_until = current_now + timedelta(seconds=LEASE_SECONDS)
    session.add(turn)
    session.flush()
    prior = list(
        session.scalars(
            select(ConversationTurn)
            .where(
                ConversationTurn.conversation_id == conversation.id, ConversationTurn.id != turn.id
            )
            .order_by(ConversationTurn.conversation_version.desc())
            .limit(6)
        )
    )
    messages: list[dict[str, str]] = []
    for previous in reversed(prior):
        messages.append({"role": "user", "content": previous.user_text})
        if previous.assistant_text:
            messages.append({"role": "assistant", "content": previous.assistant_text})
    messages.append({"role": "user", "content": message})
    context = _context(session, actor, current_now)
    context["displayed_slots"] = _displayed_slots(
        session, actor, conversation.id, turn.conversation_version, current_now
    )
    return PreparedTurn(turn.id, token, context, messages)


def _action_for_turn(session: Session, turn: ConversationTurn) -> Action | None:
    if turn.action_id is None:
        return None
    return session.scalar(
        select(Action).where(
            Action.id == turn.action_id,
            Action.tenant_id == turn.tenant_id,
            Action.customer_id == turn.customer_id,
        )
    )


def conversation_view(session: Session, actor: Actor, conversation_id: UUID) -> dict[str, Any]:
    conversation = _conversation(session, actor, conversation_id)
    turns = list(
        session.scalars(
            select(ConversationTurn)
            .where(ConversationTurn.conversation_id == conversation.id)
            .order_by(ConversationTurn.conversation_version)
        )
    )
    rendered_turns: list[dict[str, Any]] = []
    pending: dict[str, Any] | None = None
    for turn in turns:
        action = _action_for_turn(session, turn)
        action_data = actions.action_view(session, action) if action is not None else None
        rendered_turns.append(
            {
                "id": str(turn.id),
                "user_text": turn.user_text,
                "assistant_text": turn.assistant_text,
                "status": turn.status,
                "action_id": str(turn.action_id) if turn.action_id else None,
                "action": action_data,
            }
        )
        if (
            action is not None
            and action.status == "NEEDS_CONFIRMATION"
            and action.conversation_version == conversation.version
            and conversation.status == "ACTIVE"
        ):
            pending = action_data
    return {
        "id": str(conversation.id),
        "status": conversation.status,
        "version": conversation.version,
        "handoff_reason": conversation.handoff_reason,
        "turns": rendered_turns,
        "pending_action": pending,
    }


def _complete(turn: ConversationTurn, text: str, action: Action | None = None) -> None:
    turn.status = "COMPLETED"
    turn.assistant_text = text[:2000]
    turn.action_id = action.id if action is not None else None


def handoff_customer(session: Session, actor: Actor, reason: str, now: Clock) -> None:
    current_now = _lock_and_now(session, actor, now)
    stored_reason = reason.strip()[:500]
    conversations = list(
        session.scalars(
            select(Conversation)
            .where(
                Conversation.tenant_id == actor.tenant_id,
                Conversation.customer_id == actor.customer_id,
            )
            .with_for_update()
        )
    )
    for conversation in conversations:
        conversation.status = "NEEDS_HUMAN"
        conversation.handoff_reason = stored_reason
        conversation.processing_token = None
        conversation.processing_until = None
        processing_turns = session.scalars(
            select(ConversationTurn).where(
                ConversationTurn.conversation_id == conversation.id,
                ConversationTurn.status == "PROCESSING",
            )
        )
        for turn in processing_turns:
            turn.status = "FAILED"
            turn.assistant_text = "상담원 인계 요청으로 AI 처리가 중지되었습니다."
    # Local import prevents the queue module from becoming part of the S2 model boundary.
    from serviceflow.domain.handoffs import ensure_handoff_case

    ensure_handoff_case(session, actor.tenant_id, actor.customer_id, stored_reason, current_now)


def fail_turn(
    session: Session, actor: Actor, prepared: PreparedTurn, message: str, now: Clock
) -> bool:
    """Persist a sanitized adapter failure only if its lease is still current."""
    _lock_and_now(session, actor, now)
    turn = session.scalar(
        select(ConversationTurn).where(ConversationTurn.id == prepared.turn_id).with_for_update()
    )
    if turn is None or turn.tenant_id != actor.tenant_id or turn.customer_id != actor.customer_id:
        return False
    conversation = _conversation(session, actor, turn.conversation_id, lock=True)
    if (
        conversation.status != "ACTIVE"
        or conversation.version != turn.conversation_version
        or conversation.processing_token != prepared.token
        or turn.status != "PROCESSING"
    ):
        return False
    conversation.processing_token = None
    conversation.processing_until = None
    turn.status = "FAILED"
    turn.assistant_text = message[:2000]
    return True


def finalize_turn(
    session: Session,
    actor: Actor,
    prepared: PreparedTurn,
    decision_name: str,
    decision_arguments: dict[str, Any],
    now: Clock,
    *,
    confirmation_ttl_seconds: int,
) -> bool:
    current_now = _lock_and_now(session, actor, now)
    # Resolve by turn rather than trusting any client-controlled conversation identifier.
    turn = session.scalar(
        select(ConversationTurn).where(ConversationTurn.id == prepared.turn_id).with_for_update()
    )
    if turn is None or turn.tenant_id != actor.tenant_id or turn.customer_id != actor.customer_id:
        return False
    conversation = _conversation(session, actor, turn.conversation_id, lock=True)
    if (
        conversation.status != "ACTIVE"
        or conversation.version != turn.conversation_version
        or conversation.processing_token != prepared.token
        or turn.status != "PROCESSING"
    ):
        return False
    if conversation.processing_until is not None and conversation.processing_until <= current_now:
        conversation.processing_token = None
        conversation.processing_until = None
        turn.status = "FAILED"
        turn.assistant_text = "응답 처리 시간이 초과되어 결과를 적용하지 않았습니다."
        return False
    conversation.processing_token = None
    conversation.processing_until = None
    model = TOOL_MODELS.get(decision_name)
    if model is None or not isinstance(decision_arguments, dict):
        turn.status = "FAILED"
        turn.assistant_text = "요청을 안전하게 처리할 수 없어 다시 질문해 주세요."
        return True
    try:
        arguments = model.model_validate(decision_arguments)
        if isinstance(arguments, _BookingArguments):
            arguments = _normalize_booking(session, actor, turn, arguments, current_now)
        if isinstance(arguments, _AskCustomerArguments):
            prompts = {
                "intent": "예약 생성, 변경, 취소 중 무엇을 원하시는지 알려 주세요.",
                "asset": "서비스를 받을 제품을 알려 주세요.",
                "slot": "원하시는 예약 시간을 선택해 주세요.",
                "clarify": (
                    "원하시는 작업과 대상을 알려 주세요. 부품 교체라면 필터 또는 모터와 "
                    "합성 배송지(집/사무실)가 필요합니다."
                ),
            }
            text = prompts[arguments.field]
            if arguments.field in {"slot", "asset"}:
                current_context = _context(session, actor, current_now)
                if arguments.field == "slot":
                    choices = current_context["slots"][:5]
                    turn.displayed_slots = choices
                    rendered = ", ".join(
                        datetime.fromisoformat(choice["starts_at"])
                        .astimezone(ZoneInfo("Asia/Seoul"))
                        .strftime("%m/%d %H:%M")
                        for choice in choices
                    )
                    text += (
                        f" 가능한 시간(한국 시간): {rendered}."
                        if choices
                        else " 현재 예약 가능한 시간이 없습니다."
                    )
                else:
                    names = [str(asset["name"]) for asset in current_context["assets"][:5]]
                    text += " 등록 제품: " + (", ".join(names) if names else "없음") + "."
            _complete(turn, text)
        elif isinstance(arguments, _NoArguments):
            current_context = _context(session, actor, current_now)
            if decision_name == "list_slots":
                choices = current_context["slots"][:5]
                turn.displayed_slots = choices
                if not choices:
                    _complete(turn, "현재 예약 가능한 시간이 없습니다. 다른 날짜를 알려 주세요.")
                else:
                    zone = ZoneInfo("Asia/Seoul")
                    rendered = ", ".join(
                        datetime.fromisoformat(choice["starts_at"])
                        .astimezone(zone)
                        .strftime("%m/%d %H:%M")
                        for choice in choices
                    )
                    _complete(
                        turn,
                        f"예약 가능한 시간: {rendered}. 원하시는 시간을 선택해 주세요.",
                    )
            else:
                names = [str(asset["name"]) for asset in current_context["assets"][:5]]
                if names:
                    _complete(
                        turn,
                        "등록된 제품: " + ", ".join(names) + ". 서비스받을 제품을 선택해 주세요.",
                    )
                else:
                    _complete(turn, "등록된 제품이 없습니다. 제품 정보를 확인해 주세요.")
        elif isinstance(arguments, _BookingArguments):
            request = arguments.action_request()
            action = actions.propose(
                session,
                actor,
                request,
                f"s2:{turn.id}",
                current_now,
                confirmation_ttl_seconds=confirmation_ttl_seconds,
            )
            action.conversation_id = conversation.id
            action.conversation_version = conversation.version
            _complete(turn, "예약 제안을 만들었습니다. 내용을 확인한 뒤 확정해 주세요.", action)
        elif isinstance(arguments, _ReplacementArguments):
            action = replacements.propose(
                session,
                actor,
                arguments.asset_id,
                arguments.part,
                arguments.destination,
                f"s2:{turn.id}",
                current_now,
                confirmation_ttl_seconds=confirmation_ttl_seconds,
            )
            action.conversation_id = conversation.id
            action.conversation_version = conversation.version
            _complete(
                turn,
                "부품 교체를 제안했습니다. 부품과 합성 배송지를 확인하고 확정해 주세요. "
                "아직 접수되지 않았습니다.",
                action,
            )
        elif isinstance(arguments, _EligibilityArguments):
            result = policies.replacement_eligibility(
                session, actor, arguments.asset_id, arguments.part, current_now
            )
            reasons = {
                "eligible": "보증 및 중복 교체 조건을 충족합니다.",
                "part_required": "교체할 부품 정보가 필요합니다.",
                "warranty_expired": "보증 기간이 지났습니다.",
                "replacement_in_progress": "같은 부품의 교체가 이미 진행 중입니다.",
                "duplicate_recent_part": "최근에 같은 부품을 교체했습니다.",
            }
            text = "교체 가능 여부: " + reasons.get(str(result["reason"]), "확인할 수 없습니다.")
            _complete(turn, text)
        elif isinstance(arguments, _HandoffArguments):
            turn.displayed_slots = []
            handoff_customer(
                session,
                actor,
                f"Model requested: {arguments.reason.strip()}",
                current_now,
            )
            _complete(turn, "상담원에게 인계 요청을 저장했습니다. 이후 AI 예약 처리는 중지됩니다.")
        else:
            raise AssertionError("Unhandled tool type")
    except (ValidationError, ValueError, DomainError):
        turn.status = "FAILED"
        turn.assistant_text = "요청을 처리할 수 없습니다. 제품과 예약 정보를 다시 확인해 주세요."
    return True
