"""Desktop input must remain ordered while the Redis consumer is stalled."""

from uuid import uuid4

import anyio
import pytest

from app.agents.browser_events import BrowserCommand
from app.clients.redis import RedisClient
from app.services import live_browse

pytestmark = pytest.mark.anyio


async def test_motion_keeps_its_latest_point_without_evicting_discrete_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = RedisClient()
    await client.connect()
    run_id, call_id = str(uuid4()), str(uuid4())
    try:
        reachable = False
        with anyio.move_on_after(2):
            reachable = await client.ping()
        if not reachable:
            pytest.skip("No Redis reachable")
        monkeypatch.setattr(live_browse, "_redis", client)
        monkeypatch.setattr(live_browse, "COMMAND_LIMIT", 4)
        click = BrowserCommand(type="click", x=5, y=5)
        give_back = BrowserCommand(type="give_back")
        await live_browse.send(run_id, call_id, click)
        for index in range(125):
            await live_browse.send(run_id, call_id, BrowserCommand(type="move", x=index, y=10))
        await live_browse.send(run_id, call_id, give_back)
        for index in range(125):
            await live_browse.send(run_id, call_id, BrowserCommand(type="move", x=index, y=20))
            # A different sender cannot replace the last move or evict the click.
            await live_browse.send(
                run_id, call_id, BrowserCommand(type="move", x=index, y=30, by_user_id="other")
            )
        control = live_browse.LiveControl(run_id, call_id)
        assert await control.poll() == click
        assert await control.poll() == BrowserCommand(type="move", x=124, y=10)
        assert await control.poll() == give_back
        assert await control.poll() == BrowserCommand(type="move", x=124, y=20)
        assert await control.poll() is None
    finally:
        await client.close()
