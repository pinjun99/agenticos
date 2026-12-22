"""Feishu/Lark registration and authenticated webhook envelopes."""

import base64
import hashlib
import secrets
from typing import TYPE_CHECKING, Annotated, Literal

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.padding import PKCS7
from pydantic import BaseModel, ConfigDict, Field, JsonValue, SecretStr, TypeAdapter

if TYPE_CHECKING:
    from collections.abc import Mapping

    from app.db.models.channel_bot import ChannelBot

Edition = Literal["feishu", "lark"]
HOSTS: dict[Edition, str] = {"feishu": "open.feishu.cn", "lark": "open.larksuite.com"}
NativeId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,128}$")]
Secret = Annotated[SecretStr, Field(min_length=1, max_length=255)]
_JSON_OBJECT = TypeAdapter(dict[str, JsonValue])


class FeishuCredentials(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    app_secret: Secret
    verification_token: Secret
    encrypt_key: Secret

    @classmethod
    def decode(cls, token: str) -> FeishuCredentials:
        return cls.model_validate_json(token)

    def encode(self) -> str:
        return _JSON_OBJECT.dump_json(
            {
                "app_secret": self.app_secret.get_secret_value(),
                "verification_token": self.verification_token.get_secret_value(),
                "encrypt_key": self.encrypt_key.get_secret_value(),
            }
        ).decode()


class FeishuRegistration(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    edition: Edition
    app_id: NativeId
    tenant_key: NativeId
    cache_scope: str
    credentials: SecretStr

    @classmethod
    def for_bot(cls, bot: ChannelBot, token: str) -> FeishuRegistration:
        return cls.model_validate(
            {
                "edition": bot.feishu_edition,
                "app_id": bot.feishu_app_id,
                "tenant_key": bot.feishu_tenant_key,
                "cache_scope": f"{bot.id}:{bot.authorization_generation}",
                "credentials": token,
            }
        )

    def encode(self) -> str:
        payload = self.model_dump(mode="json")
        payload["credentials"] = self.credentials.get_secret_value()
        return _JSON_OBJECT.dump_json(payload).decode()

    @property
    def base_url(self) -> str:
        return f"https://{HOSTS[self.edition]}/open-apis"


class Header(BaseModel):
    event_id: NativeId
    event_type: str
    app_id: NativeId
    tenant_key: NativeId
    token: str | None = None


class Event(BaseModel):
    schema_: Literal["2.0"] = Field(alias="schema")
    header: Header
    event: dict[str, JsonValue]


class Challenge(BaseModel):
    type: Literal["url_verification"]
    challenge: str = Field(min_length=1, max_length=256)
    token: str
    app_id: NativeId | None = None
    tenant_key: NativeId | None = None


def verify_envelope(
    registration: FeishuRegistration, headers: Mapping[str, str], raw: bytes
) -> Event | Challenge:
    """Authenticate a v2 event or the provider's separate URL challenge."""
    credentials = FeishuCredentials.decode(registration.credentials.get_secret_value())
    key = credentials.encrypt_key.get_secret_value()
    timestamp = headers.get("x-lark-request-timestamp", "")
    nonce = headers.get("x-lark-request-nonce", "")
    signature = headers.get("x-lark-signature", "").encode()
    if signature:
        expected = hashlib.sha256((timestamp + nonce + key).encode() + raw).hexdigest().encode()
        if not (timestamp.isascii() and timestamp.isdecimal() and nonce) or not secrets.compare_digest(
            expected, signature
        ):
            raise ValueError("Invalid Feishu/Lark signature")

    wrapper = _JSON_OBJECT.validate_json(raw)
    encrypted = wrapper.get("encrypt")
    if encrypted is not None:
        if not isinstance(encrypted, str):
            raise ValueError("Invalid encrypted envelope")
        ciphertext = base64.b64decode(encrypted, validate=True)
        if len(ciphertext) < 32 or len(ciphertext) % 16:
            raise ValueError("Invalid encrypted envelope")
        decryptor = Cipher(
            algorithms.AES(hashlib.sha256(key.encode()).digest()), modes.CBC(ciphertext[:16])
        ).decryptor()
        unpadder = PKCS7(128).unpadder()
        clear = unpadder.update(decryptor.update(ciphertext[16:]) + decryptor.finalize())
        wrapper = _JSON_OBJECT.validate_json(clear + unpadder.finalize())

    verification_token = credentials.verification_token.get_secret_value().encode()
    if wrapper.get("type") == "url_verification":
        challenge = Challenge.model_validate(wrapper)
        if (
            not secrets.compare_digest(challenge.token.encode(), verification_token)
            or challenge.app_id not in (None, registration.app_id)
            or challenge.tenant_key not in (None, registration.tenant_key)
        ):
            raise ValueError("Invalid Feishu/Lark challenge")
        return challenge

    if not signature or encrypted is None:
        raise ValueError("Feishu/Lark events require signing and encryption")
    event = Event.model_validate(wrapper)
    if (
        event.header.app_id != registration.app_id
        or event.header.tenant_key != registration.tenant_key
        or (
            event.header.token is not None
            and not secrets.compare_digest(event.header.token.encode(), verification_token)
        )
    ):
        raise ValueError("Invalid Feishu/Lark event authority")
    return event
