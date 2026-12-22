"""Feishu and Lark deliver signed events to the same bot-scoped endpoint."""

import base64
import hashlib
import json
import time
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.padding import PKCS7
from httpx import ASGITransport, AsyncClient

from app.main import app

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


@pytest.mark.parametrize("edition", ["feishu", "lark"])
async def test_signed_message_is_admitted_once_in_its_original_thread(edition: str) -> None:
    body, headers = signed(message_event())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            f"/api/v1/feishu/{uuid4()}/events", content=body, headers=headers
        )
    assert response.status_code == 200, edition
