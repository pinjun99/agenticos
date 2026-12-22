"""Feishu and Lark custom-app bots over the messaging API."""

import json
import logging
import mimetypes
import re
from time import monotonic
from typing import Annotated, Literal, Unpack

import httpx
from pydantic import BaseModel, Field, JsonValue, TypeAdapter, ValidationError
from typing_extensions import TypedDict

from app.core.config import settings
from app.core.exceptions import ExternalServiceError
from app.services.channels import get_adapter, register_adapter
from app.services.channels.base import (
    ChannelAdapter,
    IncomingAttachment,
    IncomingMessage,
    IncomingPress,
    OutgoingMessage,
    PromptMessage,
    split_thread,
)
from app.services.channels.exceptions import PartlyDelivered
from app.services.channels.feishu_protocol import FeishuCredentials, FeishuRegistration, NativeId
from app.services.transcription import MAX_BYTES as TRANSCRIPTION_MAX_BYTES

logger = logging.getLogger(__name__)
_JSON = TypeAdapter(dict[str, JsonValue])
_ID = TypeAdapter(NativeId)
_MESSAGES = "/im/v1/messages"
_MEDIA = {
    "image": ("image_key", "image.png"),
    "file": ("file_key", "file"),
    "audio": ("file_key", "audio.opus"),
    "media": ("file_key", "video.mp4"),
}


class _OpenId(BaseModel):
    open_id: NativeId


class _Sender(BaseModel):
    sender_id: _OpenId
    sender_type: Literal["user"]
    tenant_key: NativeId


class _Mention(BaseModel):
    key: Annotated[str, Field(pattern=r"^@_user_[0-9]+$")]
    id: _OpenId


class _Message(BaseModel):
    message_id: NativeId
    chat_id: NativeId
    chat_type: Literal["p2p", "group"]
    root_id: NativeId | Literal[""] | None = None
    message_type: str
    content: str
    mentions: list[_Mention] | None = None


class _Received(BaseModel):
    sender: _Sender
    message: _Message


class _CardContext(BaseModel):
    open_chat_id: NativeId
    open_message_id: NativeId


class _CardOperator(_OpenId):
    tenant_key: NativeId


class _CardValue(BaseModel):
    aos: Annotated[str, Field(max_length=256)]
    destination: Annotated[str, Field(max_length=257)]


class _CardAction(BaseModel):
    value: _CardValue


class _CardCallback(BaseModel):
    operator: _CardOperator
    context: _CardContext
    action: _CardAction


class _RequestOptions(TypedDict, total=False):
    json: dict[str, JsonValue]
    params: dict[str, str]
    data: dict[str, str]
    files: dict[str, tuple[str, bytes, str]]


def _api_result(response: httpx.Response) -> dict[str, JsonValue]:
    response.raise_for_status()
    try:
        result = _JSON.validate_json(response.content)
    except ValidationError:
        raise ExternalServiceError(message="Invalid Feishu/Lark API response") from None
    if result.get("code") != 0:
        raise ExternalServiceError(message="Feishu/Lark refused the request")
    return result


def _field(payload: JsonValue, name: str) -> str:
    value = payload.get(name) if isinstance(payload, dict) else None
    if not isinstance(value, str) or not value:
        raise ExternalServiceError(message=f"Feishu/Lark response is missing {name}")
    return value


def _card(text: str, prompt: PromptMessage | None = None) -> dict[str, JsonValue]:
    elements: list[JsonValue] = [{"tag": "div", "text": {"tag": "plain_text", "content": text}}]
    if prompt is not None:
        actions: list[JsonValue] = [
            {
                "tag": "button",
                "text": {"tag": "plain_text", "content": choice.label[:80]},
                "type": choice.style if choice.style in ("primary", "danger") else "default",
                **(
                    {"url": choice.url}
                    if choice.url
                    else {"value": {"aos": choice.value, "destination": prompt.platform_chat_id}}
                ),
            }
            for choice in prompt.choices
        ]
        elements.append({"tag": "action", "actions": actions})
    return {"config": {"update_multi": True}, "elements": elements}


class FeishuAdapter(ChannelAdapter):
    platform = "feishu"

    def __init__(self) -> None:
        self._client = httpx.AsyncClient(timeout=10.0)
        self._tokens: dict[str, tuple[float, str]] = {}
        self._bot_ids: dict[str, str] = {}

    async def aclose(self) -> None:
        await self._client.aclose()
        self._tokens.clear()
        self._bot_ids.clear()

    async def _headers(self, registration: FeishuRegistration) -> dict[str, str]:
        now = monotonic()
        cached = self._tokens.get(registration.cache_scope)
        if cached is not None and cached[0] > now:
            return {"Authorization": f"Bearer {cached[1]}"}
        credentials = FeishuCredentials.decode(registration.credentials.get_secret_value())
        result = _api_result(
            await self._client.post(
                f"{registration.base_url}/auth/v3/tenant_access_token/internal",
                json={
                    "app_id": registration.app_id,
                    "app_secret": credentials.app_secret.get_secret_value(),
                },
            )
        )
        token = _field(result, "tenant_access_token")
        expires = result.get("expire")
        if isinstance(expires, int) and expires > 60:
            if len(self._tokens) >= 256:
                self._tokens.clear()
            self._tokens[registration.cache_scope] = (now + expires - 60, token)
        return {"Authorization": f"Bearer {token}"}

    async def _request(
        self,
        registration: FeishuRegistration,
        method: str,
        path: str,
        **options: Unpack[_RequestOptions],
    ) -> dict[str, JsonValue]:
        return _api_result(
            await self._client.request(
                method,
                f"{registration.base_url}{path}",
                headers=await self._headers(registration),
                **options,
            )
        )

    async def _bot_open_id(self, registration: FeishuRegistration) -> str:
        cached = self._bot_ids.get(registration.cache_scope)
        if cached is not None:
            return cached
        result = await self._request(registration, "GET", "/bot/v3/info")
        bot_id = _field(result.get("bot"), "open_id")
        if len(self._bot_ids) >= 256:
            self._bot_ids.clear()
        self._bot_ids[registration.cache_scope] = bot_id
        return bot_id

    async def receive_message(
        self, registration: FeishuRegistration, event: dict[str, JsonValue], bot_id: str
    ) -> IncomingMessage | None:
        try:
            received = _Received.model_validate(event)
            content = _JSON.validate_json(received.message.content)
        except ValidationError:
            return None
        if received.sender.tenant_key != registration.tenant_key:
            return None
        message = received.message
        private = message.chat_type == "p2p"
        text = content.get("text") if message.message_type == "text" else None
        text = text if isinstance(text, str) else ""
        addressed = private
        if message.mentions:
            own_id = await self._bot_open_id(registration)
            mentions = {mention.key for mention in message.mentions if mention.id.open_id == own_id}
            addressed = addressed or bool(mentions)
            text = re.sub(
                r"@_user_[0-9]+", lambda match: "" if match[0] in mentions else match[0], text
            )
        if not addressed:
            return None
        attachments: list[IncomingAttachment] = []
        if media := _MEDIA.get(message.message_type):
            key_name, default_name = media
            key, filename = content.get(key_name), content.get("file_name")
            if isinstance(key, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,200}", key):
                filename = filename if isinstance(filename, str) and filename else default_name
                attachments.append(
                    IncomingAttachment(
                        filename=filename,
                        mime_type=mimetypes.guess_type(filename)[0] or "application/octet-stream",
                        size=0,
                        handle=f"{message.message_id}:{message.message_type}:{key}",
                    )
                )
        if not text.strip() and not attachments:
            return None
        # The reply endpoint takes a message ID, not the provider's omt_ thread ID.
        root = message.root_id or (None if private else message.message_id)
        return IncomingMessage(
            platform=self.platform,
            bot_id=bot_id,
            platform_user_id=received.sender.sender_id.open_id,
            platform_chat_id=f"{message.chat_id}:{root}" if root else message.chat_id,
            chat_type="private" if private else "group",
            text=text.strip(),
            message_id=message.message_id,
            addressed=True,
            attachments=attachments,
        )

    def receive_press(
        self,
        registration: FeishuRegistration,
        event: dict[str, JsonValue],
        bot_id: str,
        event_id: str,
    ) -> IncomingPress | None:
        try:
            callback = _CardCallback.model_validate(event)
        except ValidationError:
            return None
        value = callback.action.value
        if (
            callback.operator.tenant_key != registration.tenant_key
            or split_thread(value.destination)[0] != callback.context.open_chat_id
        ):
            return None
        return IncomingPress(
            platform=self.platform,
            bot_id=bot_id,
            platform_user_id=callback.operator.open_id,
            platform_chat_id=value.destination,
            message_id=callback.context.open_message_id,
            value=value.aos,
            delivery_id=event_id,
        )

    async def _send(
        self,
        registration: FeishuRegistration,
        destination: str,
        kind: str,
        content: dict[str, JsonValue],
    ) -> str:
        chat, root = split_thread(destination)
        body: dict[str, JsonValue] = {
            "msg_type": kind,
            "content": json.dumps(content, ensure_ascii=False),
        }
        if root:
            result = await self._request(
                registration,
                "POST",
                f"{_MESSAGES}/{_ID.validate_python(root)}/reply",
                json={**body, "reply_in_thread": True},
            )
        else:
            result = await self._request(
                registration,
                "POST",
                _MESSAGES,
                params={"receive_id_type": "chat_id"},
                json={**body, "receive_id": _ID.validate_python(chat)},
            )
        return _field(result.get("data"), "message_id")

    async def send_message(self, bot_token: str, msg: OutgoingMessage) -> str | None:
        registration = FeishuRegistration.model_validate_json(bot_token)
        last: str | None = None
        try:
            # Leave room under the provider's 150 KB text limit even after JSON encoding.
            for start in range(0, len(msg.text), 8_000):
                last = await self._send(
                    registration,
                    msg.platform_chat_id,
                    "text",
                    {"text": msg.text[start : start + 8_000]},
                )
            if msg.image_png is not None:
                upload = await self._request(
                    registration,
                    "POST",
                    "/im/v1/images",
                    data={"image_type": "message"},
                    files={"image": (msg.image_filename, msg.image_png, "image/png")},
                )
                last = await self._send(
                    registration,
                    msg.platform_chat_id,
                    "image",
                    {"image_key": _field(upload.get("data"), "image_key")},
                )
            for attachment in msg.attachments:
                upload = await self._request(
                    registration,
                    "POST",
                    "/im/v1/files",
                    data={"file_type": "stream", "file_name": attachment.filename},
                    files={"file": (attachment.filename, attachment.content, attachment.mime_type)},
                )
                last = await self._send(
                    registration,
                    msg.platform_chat_id,
                    "file",
                    {"file_key": _field(upload.get("data"), "file_key")},
                )
        except (httpx.HTTPError, ExternalServiceError) as exc:
            if last is None:
                raise
            raise PartlyDelivered(details={"platform": self.platform}) from exc
        return last

    async def download_attachment(
        self, bot_token: str, attachment: IncomingAttachment, *, max_bytes: int | None = None
    ) -> bytes:
        message_id, _, resource = attachment.handle.partition(":")
        kind, _, key = resource.partition(":")
        if kind not in _MEDIA or not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", key):
            raise ValueError("Invalid Feishu/Lark resource")
        registration = FeishuRegistration.model_validate_json(bot_token)
        limit = max(settings.CHAT_MAX_UPLOAD_SIZE_MB * 1024 * 1024, TRANSCRIPTION_MAX_BYTES)
        if max_bytes is not None:
            limit = min(limit, max_bytes)
        body = bytearray()
        async with self._client.stream(
            "GET",
            f"{registration.base_url}{_MESSAGES}/{_ID.validate_python(message_id)}/resources/{key}",
            params={"type": "image" if kind == "image" else "file"},
            headers=await self._headers(registration),
        ) as response:
            response.raise_for_status()
            async for chunk in response.aiter_bytes():
                if len(body) + len(chunk) > limit:
                    raise ValueError("Feishu/Lark attachment exceeds the download limit")
                body.extend(chunk)
        return bytes(body)

    async def send_prompt(self, bot_token: str, prompt: PromptMessage) -> None:
        await self._send(
            FeishuRegistration.model_validate_json(bot_token),
            prompt.platform_chat_id,
            "interactive",
            _card(prompt.text, prompt),
        )

    def press_matches_chat(self, press: IncomingPress, platform_chat_id: str) -> bool:
        return press.platform_chat_id == platform_chat_id

    async def settle_prompt(self, bot_token: str, press: IncomingPress, text: str) -> None:
        if not press.message_id:
            return
        try:
            await self._request(
                FeishuRegistration.model_validate_json(bot_token),
                "PATCH",
                f"{_MESSAGES}/{_ID.validate_python(press.message_id)}",
                json={"content": json.dumps(_card(text), ensure_ascii=False)},
            )
        except httpx.HTTPError, ExternalServiceError:
            # The card may have expired while the run waited for a person.
            logger.warning("feishu_card_update_failed", extra={"bot_id": press.bot_id})

    async def start_polling(self, bot_id: str, bot_token: str) -> None:
        """Deliveries arrive by webhook."""

    async def stop_polling(self, bot_id: str) -> None:
        """There is no polling connection."""

    async def register_webhook(self, bot_token: str, url: str, secret: str | None) -> bool:
        logger.info("Set the Feishu/Lark event and callback URL to %s", url)
        return False

    async def delete_webhook(self, bot_token: str) -> bool:
        return False

    def verify_webhook_signature(
        self, headers: dict[str, str], secret: str, body: str | None = None
    ) -> bool:
        """The webhook route verifies the complete authenticated envelope."""
        return False

    def parse_incoming(
        self, raw_payload: dict[str, JsonValue], bot_id: str
    ) -> IncomingMessage | None:
        """The webhook passes the verified payload and registration to receive_message."""
        return None


def feishu_adapter() -> FeishuAdapter:
    """Use the same adapter in the API and worker processes."""
    try:
        adapter = get_adapter(FeishuAdapter.platform)
    except KeyError:
        adapter = FeishuAdapter()
        register_adapter(adapter)
    if not isinstance(adapter, FeishuAdapter):
        raise TypeError("Unexpected Feishu/Lark adapter")
    return adapter
