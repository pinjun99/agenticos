"""Feishu and Lark deliver signed events to the same bot-scoped endpoint."""

import base64
import hashlib
import json
import time
from collections.abc import AsyncIterator
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.padding import PKCS7
from httpx import ASGITransport, AsyncClient, MockTransport, Request, Response

from app.api.deps import get_channel_bot_service, get_db_session
from app.db.models.channel_bot import ChannelBot
from app.db.models.channel_prompt import APPROVAL
from app.main import app
from app.repositories import background_job, channel_bot_repo, channel_prompt_repo
from app.services.channel_bot import ChannelBotService, seal_bot_token, unseal_bot_token
from app.services.channels import feishu, ingress, prompts
from app.services.channels.base import (
    ChannelChoice,
    OutgoingAttachment,
    OutgoingMessage,
    PromptMessage,
    press_value,
)
from app.services.channels.router import ChannelMessageRouter
from app.worker.jobs import (
    PROCESS_CHANNEL_MESSAGE,
    PROCESS_CHANNEL_PRESS,
    ChannelMessage,
    ChannelPress,
    Task,
)

pytestmark = pytest.mark.anyio

APP_ID = "cli_test"
TENANT = "tenant_test"
VERIFY = "verification-test"
ENCRYPT = "encryption-test"


def signed(payload: dict[str, object]) -> tuple[bytes, dict[str, str]]:
    iv = b"fixture-only-iv!"
    padder = PKCS7(128).padder()
    plaintext = padder.update(json.dumps(payload).encode()) + padder.finalize()
    cipher = Cipher(algorithms.AES(hashlib.sha256(ENCRYPT.encode()).digest()), modes.CBC(iv))
    encryptor = cipher.encryptor()
    encrypted = iv + encryptor.update(plaintext) + encryptor.finalize()
    body = json.dumps({"encrypt": base64.b64encode(encrypted).decode()}).encode()
    timestamp = str(int(time.time()))
    nonce = "fixture-nonce"
    signature = hashlib.sha256((timestamp + nonce + ENCRYPT).encode() + body).hexdigest()
    return body, {
        "content-type": "application/json",
        "x-lark-request-timestamp": timestamp,
        "x-lark-request-nonce": nonce,
        "x-lark-signature": signature,
    }


def message_event() -> dict[str, object]:
    return {
        "schema": "2.0",
        "header": {
            "event_id": "event_test",
            "event_type": "im.message.receive_v1",
            "app_id": APP_ID,
            "tenant_key": TENANT,
            "token": VERIFY,
        },
        "event": {
            "sender": {
                "sender_id": {"open_id": "ou_sender"},
                "sender_type": "user",
                "tenant_key": TENANT,
            },
            "message": {
                "message_id": "om_message",
                "root_id": "om_root",
                "thread_id": "omt_thread",
                "chat_id": "oc_room",
                "chat_type": "group",
                "message_type": "text",
                "content": '{"text":"@_user_1 hello"}',
                "mentions": [{"key": "@_user_1", "id": {"open_id": "ou_bot"}}],
            },
        },
    }


@pytest.fixture
async def client(
    mock_db_session: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[AsyncClient]:
    async def session() -> AsyncMock:
        return mock_db_session

    async def service() -> ChannelBotService:
        return ChannelBotService(mock_db_session)

    monkeypatch.setitem(app.dependency_overrides, get_db_session, session)
    monkeypatch.setitem(app.dependency_overrides, get_channel_bot_service, service)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        yield http


@pytest.fixture(params=["feishu", "lark"])
def bot(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> ChannelBot:
    monkeypatch.setattr("app.core.maintenance._verdict", AsyncMock(return_value=(False, None)))
    organization_id = uuid4()
    bundle = json.dumps(
        {"app_secret": "fixture-secret", "verification_token": VERIFY, "encrypt_key": ENCRYPT}
    )
    sealed = seal_bot_token(bundle, organization_id=organization_id)
    bot = ChannelBot(
        id=uuid4(),
        organization_id=organization_id,
        platform="feishu",
        is_active=True,
        authorization_generation=uuid4(),
        access_policy={},
        feishu_edition=request.param,
        feishu_app_id=APP_ID,
        feishu_tenant_key=TENANT,
        token_encrypted=sealed.ciphertext,
        secret_key_version=sealed.key_version,
    )

    async def find(_db: object, bot_id: UUID) -> ChannelBot | None:
        return bot if bot_id == bot.id else None

    monkeypatch.setattr(channel_bot_repo, "get_for_inbound", find)
    return bot


@pytest.fixture
async def provider(bot: ChannelBot, monkeypatch: pytest.MonkeyPatch):
    requests: list[Request] = []

    def respond(request: Request) -> Response:
        requests.append(request)
        match request.url.path:
            case "/open-apis/auth/v3/tenant_access_token/internal":
                return Response(
                    200, json={"code": 0, "tenant_access_token": "fixture-token", "expire": 3600}
                )
            case "/open-apis/bot/v3/info":
                return Response(200, json={"code": 0, "bot": {"open_id": "ou_bot"}})
            case "/open-apis/im/v1/files":
                return Response(200, json={"code": 0, "data": {"file_key": "file_reply"}})
            case "/open-apis/im/v1/messages/om_message/resources/file_incoming":
                return Response(200, content=b"uploaded")
            case _:
                return Response(200, json={"code": 0, "data": {"message_id": "om_bot_reply"}})

    adapter = feishu.FeishuAdapter()
    await adapter.aclose()
    adapter._client = AsyncClient(transport=MockTransport(respond))
    monkeypatch.setattr("app.api.routes.v1.feishu_webhook.feishu_adapter", lambda: adapter)
    monkeypatch.setattr(prompts, "get_adapter", lambda _: adapter)
    try:
        yield adapter, requests
    finally:
        await adapter.aclose()


@pytest.fixture
def jobs(monkeypatch: pytest.MonkeyPatch, mock_db_session: AsyncMock):
    receipts: dict[str, ChannelMessage | ChannelPress] = {}

    async def enqueue(
        _db: object,
        task: Task,
        payload: ChannelMessage | ChannelPress,
        *,
        organization_id: UUID,
        idempotency_key: str,
        concurrency_key: str,
        **_kwargs: object,
    ) -> None:
        assert organization_id == payload.organization_id
        assert concurrency_key == ingress.conversation_queue(
            payload.bot_id, payload.platform_chat_id
        )
        assert task is (
            PROCESS_CHANNEL_MESSAGE
            if isinstance(payload, ChannelMessage)
            else PROCESS_CHANNEL_PRESS
        )
        assert idempotency_key not in receipts
        receipts[idempotency_key] = payload

    async def lookup(_db: object, *, organization_id: UUID, idempotency_key: str):
        receipt = receipts.get(idempotency_key)
        return receipt if receipt and receipt.organization_id == organization_id else None

    mock_db_session.begin_nested = MagicMock(return_value=AsyncMock())
    monkeypatch.setattr(background_job, "get_by_idempotency_key", lookup)
    monkeypatch.setattr(background_job, "channel_queue_has_room", AsyncMock(return_value=True))
    monkeypatch.setattr(ingress, "enqueue", enqueue)
    monkeypatch.setattr(prompts, "enqueue", enqueue)
    monkeypatch.setattr(ChannelMessageRouter, "_check_rate_limit", AsyncMock())
    monkeypatch.setattr(ChannelMessageRouter, "_resolve_identity", AsyncMock())
    monkeypatch.setattr(
        ChannelMessageRouter, "_sender_is_active_member", AsyncMock(return_value=True)
    )
    return receipts


async def post(client: AsyncClient, bot: ChannelBot, payload: dict[str, object]) -> Response:
    body, headers = signed(payload)
    return await client.post(f"/api/v1/feishu/{bot.id}/events", content=body, headers=headers)


async def test_signed_message_is_admitted_once_in_its_original_thread(client, bot, provider, jobs):
    event = message_event()
    for _ in range(2):
        assert (await post(client, bot, event)).status_code == 200
    [message] = jobs.values()
    assert isinstance(message, ChannelMessage)
    assert message.platform_chat_id == "oc_room:om_root"
    assert message.platform_user_id == "ou_sender"
    assert message.text == "hello"
    assert message.server_url == f"{bot.feishu_edition}:{APP_ID}:{TENANT}"
    _, requests = provider
    host = "open.feishu.cn" if bot.feishu_edition == "feishu" else "open.larksuite.com"
    assert [request.url.host for request in requests] == [host, host]


@pytest.mark.parametrize("field", ["app_id", "tenant_key", "sender_tenant", "other_mention"])
async def test_rejects_other_app_tenant_or_mention(client, bot, provider, jobs, field):
    event = message_event()
    if field == "sender_tenant":
        event["event"]["sender"]["tenant_key"] = "other_tenant"
    elif field == "other_mention":
        event["event"]["message"]["mentions"][0]["id"]["open_id"] = "ou_other"
    else:
        event["header"][field] = "different"
    response = await post(client, bot, event)
    assert response.status_code == (401 if field in ("app_id", "tenant_key") else 200)
    assert not jobs


async def test_challenge_and_signature(client, bot, provider, jobs):
    challenge = {"type": "url_verification", "challenge": "check", "token": VERIFY}
    assert (await post(client, bot, challenge)).json() == {"challenge": "check"}
    body, headers = signed(message_event())
    headers["x-lark-signature"] = "invalid"
    response = await client.post(f"/api/v1/feishu/{bot.id}/events", content=body, headers=headers)
    assert response.status_code == 401
    assert not jobs
    assert not provider[1]


async def test_dm_attachment_is_downloaded_and_reply_files_use_only_the_thread(
    client, bot, provider, jobs
):
    event = message_event()
    message = event["event"]["message"]
    message.update(
        chat_type="p2p",
        root_id=None,
        message_type="file",
        content='{"file_key":"file_incoming","file_name":"report.txt"}',
        mentions=[],
    )
    assert (await post(client, bot, event)).status_code == 200
    [record] = jobs.values()
    assert isinstance(record, ChannelMessage)
    incoming = ingress.restore(record)
    assert (incoming.chat_type, incoming.platform_chat_id) == ("private", "oc_room")
    adapter, requests = provider
    token = unseal_bot_token(bot)
    assert await adapter.download_attachment(token, incoming.attachments[0]) == b"uploaded"
    await adapter.send_message(
        token,
        OutgoingMessage(
            platform_chat_id="oc_room:om_root",
            text="Answer",
            attachments=[OutgoingAttachment("result.txt", b"answer")],
        ),
    )
    posted = [
        request
        for request in requests
        if "/messages/" in request.url.path and request.method == "POST"
    ]
    assert [request.url.path for request in posted] == [
        "/open-apis/im/v1/messages/om_root/reply"
    ] * 2
    assert [json.loads(request.content)["msg_type"] for request in posted] == ["text", "file"]
    assert all(json.loads(request.content)["reply_in_thread"] is True for request in posted)


async def test_signed_card_callback_is_queued_once_for_the_prompt_thread(
    client, bot, provider, jobs, monkeypatch: pytest.MonkeyPatch
):
    prompt_id = uuid4()
    destination = "oc_room:om_root"
    prompt = MagicMock(
        id=prompt_id,
        platform_chat_id=destination,
        kind=APPROVAL,
        answered_at=None,
        multi_select=False,
    )
    value = press_value(str(prompt_id), 0)
    adapter, requests = provider
    await adapter.send_prompt(
        unseal_bot_token(bot),
        PromptMessage(
            platform_chat_id=destination,
            text="Approve?",
            choices=[ChannelChoice(label="Approve", value=value)],
        ),
    )
    card = json.loads(json.loads(requests[-1].content)["content"])
    action_value = card["elements"][1]["actions"][0]["value"]
    assert requests[-1].url.path.endswith("/om_root/reply")
    claim = AsyncMock(return_value=prompt)
    monkeypatch.setattr(channel_prompt_repo, "claim", claim)
    monkeypatch.setattr(prompts, "linked_member", AsyncMock(return_value=MagicMock()))
    event = {
        "schema": "2.0",
        "header": {
            "event_id": "press_test",
            "event_type": "card.action.trigger",
            "app_id": APP_ID,
            "tenant_key": TENANT,
            "token": VERIFY,
        },
        "event": {
            "operator": {"open_id": "ou_sender", "tenant_key": "other_tenant"},
            "action": {"value": action_value},
            "context": {"open_message_id": "om_bot_reply", "open_chat_id": "oc_room"},
            "token": "provider-callback-token",
        },
    }
    assert (await post(client, bot, event)).status_code == 200
    claim.assert_not_awaited()
    assert not jobs
    event["event"]["operator"]["tenant_key"] = TENANT
    event["event"]["context"]["open_chat_id"] = "oc_other"
    assert (await post(client, bot, event)).status_code == 200
    claim.assert_not_awaited()
    event["event"]["context"]["open_chat_id"] = "oc_room"
    for _ in range(2):
        assert (await post(client, bot, event)).status_code == 200
    [job] = jobs.values()
    assert isinstance(job, ChannelPress)
    assert (job.prompt_id, job.platform_chat_id, job.delivery_id) == (
        prompt_id,
        destination,
        "press_test",
    )
    assert claim.await_args.kwargs["bot_id"] == bot.id
    assert "provider-callback-token" not in job.model_dump_json()
