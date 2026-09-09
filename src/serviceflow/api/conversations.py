"""S2 HTTP boundary for durable conversations and constrained model decisions."""

from typing import Annotated, Any, cast
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, StringConstraints

from serviceflow.adapters.llm import AdapterError, ModelAdapter
from serviceflow.api.auth import CurrentActor, DatabaseSession
from serviceflow.domain import conversations
from serviceflow.telemetry import span

router = APIRouter(prefix="/api/conversations", tags=["synthetic customer conversations"])


class CreateConversationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MessageInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    idempotency_key: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)
    ]


class HandoffInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


@router.get("")
def list_conversations(session: DatabaseSession, actor: CurrentActor) -> list[dict[str, Any]]:
    return [
        {
            "id": str(conversation.id),
            "status": conversation.status,
            "version": conversation.version,
            "created_at": conversation.created_at,
        }
        for conversation in conversations.list_conversations(session, actor)
    ]


@router.post("", status_code=201)
def create_conversation(
    payload: CreateConversationInput,
    session: DatabaseSession,
    actor: CurrentActor,
    request: Request,
) -> dict[str, Any]:
    del payload
    conversation = conversations.create_conversation(session, actor, request.app.state.clock)
    result = conversations.conversation_view(session, actor, conversation.id)
    session.commit()
    return result


@router.get("/{conversation_id}")
def conversation_detail(
    conversation_id: UUID, session: DatabaseSession, actor: CurrentActor
) -> dict[str, Any]:
    return conversations.conversation_view(session, actor, conversation_id)


@router.post("/{conversation_id}/messages")
def send_message(
    conversation_id: UUID,
    payload: MessageInput,
    session: DatabaseSession,
    actor: CurrentActor,
    request: Request,
) -> dict[str, Any]:
    prepared = conversations.prepare_message(
        session,
        actor,
        conversation_id,
        payload.message,
        payload.idempotency_key,
        request.app.state.clock,
    )
    # The first transaction makes the idempotency row and lease durable before any adapter call.
    session.commit()
    if prepared is None:
        return conversations.conversation_view(session, actor, conversation_id)

    adapter = cast(ModelAdapter, request.app.state.llm)
    controls = request.app.state.controls
    if not controls.enter("model"):
        conversations.fail_turn(
            session,
            actor,
            prepared,
            "처리량이 많아 응답하지 못했습니다. 잠시 후 새 메시지로 시도해 주세요.",
            request.app.state.clock,
        )
        session.commit()
        raise HTTPException(
            429,
            {
                "code": "MODEL_CAPACITY_LIMIT",
                "message": "AI 처리량이 많습니다. 잠시 후 새 메시지로 시도해 주세요.",
            },
            headers={"Retry-After": "5"},
        )
    try:
        with span("model.decide"):
            decision = adapter.decide(prepared.turn_id, prepared.context, prepared.messages)
    except AdapterError:
        conversations.fail_turn(
            session,
            actor,
            prepared,
            "AI 응답을 처리하지 못했습니다. 새 메시지로 다시 시도해 주세요.",
            request.app.state.clock,
        )
    else:
        conversations.finalize_turn(
            session,
            actor,
            prepared,
            decision.name,
            decision.arguments,
            request.app.state.clock,
            confirmation_ttl_seconds=request.app.state.settings.confirmation_ttl_seconds,
        )
    finally:
        controls.leave("model")
    session.commit()
    return conversations.conversation_view(session, actor, conversation_id)


@router.post("/{conversation_id}/handoff")
def handoff(
    conversation_id: UUID,
    payload: HandoffInput,
    session: DatabaseSession,
    actor: CurrentActor,
    request: Request,
) -> dict[str, Any]:
    # Establish ownership before applying the customer-wide pause.
    conversations.conversation_view(session, actor, conversation_id)
    conversations.handoff_customer(
        session,
        actor,
        f"Customer requested: {payload.reason}",
        request.app.state.clock,
    )
    session.commit()
    return conversations.conversation_view(session, actor, conversation_id)
