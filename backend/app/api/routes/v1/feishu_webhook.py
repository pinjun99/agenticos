"""Bot-scoped receiver for Feishu and Lark events and card callbacks."""

from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request

from app.api.deps import ChannelBotSvc, DBSession
from app.core.exceptions import BadRequestError
from app.services.channels.feishu import feishu_adapter
from app.services.channels.feishu_protocol import Challenge, FeishuRegistration, verify_envelope
from app.services.channels.next_steps import ChannelNextSteps, read_next
from app.services.channels.prompts import ChannelPrompts
from app.services.workflow_execution.exceptions import WorkflowRunInputTooLargeError
from app.services.workflow_execution.resume import read_workflow_body

router = APIRouter()
MAX_BODY_BYTES = 512 * 1024


@router.post("/{bot_id}/events", status_code=200, response_model=None)
async def feishu_events(
    bot_id: UUID, request: Request, bot_service: ChannelBotSvc, db: DBSession
) -> Any:
    """Verify the registered app and tenant before admitting messages or card presses."""
    bot = await bot_service.find_active(bot_id)
    if bot is None:
        return {}
    if bot.platform != "feishu":
        raise HTTPException(status_code=403, detail="Not a Feishu/Lark bot")
    try:
        raw = await read_workflow_body(request.stream(), limit=MAX_BODY_BYTES)
    except WorkflowRunInputTooLargeError:
        raise HTTPException(status_code=413, detail="Payload too large") from None
    try:
        registration = FeishuRegistration.model_validate_json(bot_service.get_decrypted_token(bot))
        envelope = verify_envelope(registration, request.headers, raw)
    except ValueError, BadRequestError:
        raise HTTPException(status_code=401, detail="Unauthorized") from None
    if isinstance(envelope, Challenge):
        return {"challenge": envelope.challenge}

    adapter = feishu_adapter()
    if envelope.header.event_type == "im.message.receive_v1":
        incoming = await adapter.receive_message(registration, envelope.event, str(bot_id))
        if incoming is not None:
            await bot_service.queue_message(bot, incoming)
    elif envelope.header.event_type == "card.action.trigger":
        press = adapter.receive_press(
            registration, envelope.event, str(bot_id), envelope.header.event_id
        )
        if press is not None:
            if read_next(press.value) is not None:
                incoming = await ChannelNextSteps(db).take(press)
                if incoming is not None:
                    await bot_service.queue_message(bot, incoming)
            else:
                await ChannelPrompts(db).press(press)
    return {}
