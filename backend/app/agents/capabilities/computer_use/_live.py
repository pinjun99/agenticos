"""The desktop's live view, and a person taking it over (#2305).

Every desktop a run works is also published where a browse is (#2128), under
the run and the window's call id, so the console's live view and the chat's
browse window draw it and offer Take over - for a sandbox, a daemon, an E2B
desktop and the person's own computer alike.

A take-over lands between the agent's calls: the call that finds it hands the
desktop to the person, relays what they do at the coordinates of the picture
they see, and gives it back when they do - or after `HOLD_LIMIT`. The model is
then told a person had the desktop and to look again; what the person typed is
never recorded, only that somebody took over.
"""

import base64
import logging
import time
from collections.abc import Awaitable, Callable

import anyio

from app.agents.browser_events import BrowserCommand, BrowserControl, BrowserEvent, DesktopInputMode
from app.agents.capabilities.computer_use._actions import (
    Click,
    Drag,
    Key,
    Move,
    Screen,
    Scroll,
    TypeText,
    to_native,
)
from app.agents.capabilities.computer_use._backends import (
    Computer,
    ComputerError,
    E2BComputer,
    LocalComputer,
    NativeAction,
    SandboxComputer,
)

logger = logging.getLogger(__name__)

HOLD_LIMIT = 900.0
"""How long a person may hold the desktop before it is handed back to the agent."""

FRAME_EVERY = 1.0
"""Seconds between pictures while a person holds the desktop and is not acting."""

HOVER_FRAME_EVERY = 0.25
"""Seconds between pictures while the holder is only moving the pointer."""

SCROLL_STEP = 100.0
"""Wheel pixels a viewer's scroll counts as one notch of the desktop's wheel."""

_KEYS = {
    "Enter": "enter",
    "Tab": "tab",
    "Backspace": "backspace",
    "Delete": "delete",
    "Escape": "escape",
    "ArrowUp": "up",
    "ArrowDown": "down",
    "ArrowLeft": "left",
    "ArrowRight": "right",
    "Home": "home",
    "End": "end",
    "PageUp": "pageup",
    "PageDown": "pagedown",
}

TOLD = (
    "A person took the desktop over and handed it back. Nothing you sent was done; "
    "look at this screenshot before acting again."
)


def _picture_point(x: float | None, y: float | None, screen: Screen) -> tuple[int, int] | None:
    """The picture pixel a viewer named, clamped to the screenshot they see."""
    if x is None or y is None:
        return None
    return max(0, min(int(x), screen.width - 1)), max(0, min(int(y), screen.height - 1))


def person_action(command: BrowserCommand, screen: Screen) -> NativeAction | None:
    """What a viewer did, as an action on the desktop; `None` for one that says nothing."""
    if command.type == "click":
        point = _picture_point(command.x, command.y, screen)
        if point is None:
            return None
        return to_native(Click(x=point[0], y=point[1]), screen)
    if command.type == "move":
        point = _picture_point(command.x, command.y, screen)
        if point is None:
            return None
        return to_native(Move(x=point[0], y=point[1]), screen)
    if command.type == "drag":
        start = _picture_point(command.x, command.y, screen)
        end = _picture_point(command.to_x, command.to_y, screen)
        if start is None or end is None:
            return None
        return to_native(Drag(x=start[0], y=start[1], to_x=end[0], to_y=end[1]), screen)
    if command.type == "type" and command.text:
        return TypeText(text=command.text)
    if command.type == "key" and command.key is not None:
        return Key(keys=_KEYS[command.key])
    if command.type == "scroll" and command.dy:
        notches = max(1, min(20, round(abs(command.dy) / SCROLL_STEP)))
        middle = Scroll(
            x=screen.width // 2,
            y=screen.height // 2,
            direction="down" if command.dy > 0 else "up",
            amount=notches,
        )
        return to_native(middle, screen)
    return None


class DesktopInput:
    """Translate viewer commands and own any button held across commands."""

    def __init__(self, computer: Computer) -> None:
        self.computer = computer
        self.dragging = False

    @property
    def mode(self) -> DesktopInputMode | None:
        if isinstance(self.computer, LocalComputer):
            return "local"
        if isinstance(self.computer, (SandboxComputer, E2BComputer)):
            return "live_drag"
        return None

    async def perform(self, command: BrowserCommand, screen: Screen) -> bool:
        computer = self.computer
        if command.type in ("drag_start", "drag_end"):
            if not isinstance(computer, (SandboxComputer, E2BComputer)):
                return False
            point = _picture_point(command.x, command.y, screen)
            if command.type == "drag_start":
                if point is None or self.dragging:
                    return False
                await computer.perform(to_native(Move(x=point[0], y=point[1]), screen))
                # A cancelled or failed RPC may still have pressed the button.
                self.dragging = True
                try:
                    await computer.drag_button(True)
                except ComputerError:
                    await self.release()
                    raise
            elif self.dragging:
                try:
                    if point is not None:
                        await computer.perform(to_native(Move(x=point[0], y=point[1]), screen))
                finally:
                    await self.release()
            return True
        action = person_action(command, screen)
        if action is None:
            return False
        await computer.perform(action)
        return True

    async def release(self) -> None:
        computer = self.computer
        if self.dragging and isinstance(computer, (SandboxComputer, E2BComputer)):
            with anyio.move_on_after(5, shield=True):
                try:
                    await computer.drag_button(False)
                except ComputerError as exc:
                    logger.warning("computer_use_drag_release_failed: %s", exc)
                else:
                    self.dragging = False


async def take_over_waiting(control: BrowserControl | None) -> BrowserCommand | None:
    """The take-over that arrived since the last call, if one did; other input is dropped."""
    if control is None:
        return None
    while (command := await control.poll()) is not None:
        if command.type == "take_over":
            return command
    return None


async def held(
    computer: Computer,
    control: BrowserControl,
    command: BrowserCommand,
    *,
    look: Callable[[], Awaitable[tuple[bytes, Screen]]],
    emit: Callable[[BrowserEvent], Awaitable[None]],
    call_id: str,
    step: int,
) -> None:
    """Hand the desktop to the person who asked, until they give it back.

    Only their own input and give-back are acted on; a second viewer's click must
    not land on a screen somebody else is holding.
    """
    by_user_id = command.by_user_id
    desktop_input = DesktopInput(computer)
    await emit(
        BrowserEvent(
            kind="browser_held",
            call_id=call_id,
            step=step,
            by=command.by,
            by_user_id=by_user_id,
            desktop_input=desktop_input.mode,
        )
    )
    _, screen = await look()
    last_frame_at = time.monotonic()
    try:
        with anyio.move_on_after(HOLD_LIMIT):
            while True:
                received = await control.wait(FRAME_EVERY)
                pending: list[BrowserCommand | None] = [received]
                # Pointer motion arrives faster than a screenshot. Keep the latest
                # point, then any click or key that followed it, so the cursor does
                # not trail a queue of stale moves.
                if received is not None and received.type == "move":
                    while True:
                        queued = await control.poll()
                        if queued is None:
                            break
                        if by_user_id is not None and queued.by_user_id != by_user_id:
                            continue
                        if queued.type == "move":
                            pending[0] = queued
                        else:
                            pending.append(queued)
                            break
                released = False
                moved = False
                discrete = False
                for item in pending:
                    if item is None:
                        continue
                    if by_user_id is not None and item.by_user_id != by_user_id:
                        continue
                    if item.type == "give_back":
                        released = True
                        break
                    if item.type == "move":
                        moved = True
                    else:
                        discrete = True
                    try:
                        await desktop_input.perform(item, screen)
                    except ComputerError as exc:
                        logger.warning("computer_use_person_input_failed: %s", exc)
                if released:
                    break
                # A screenshot after every hover would stall the next click or
                # drag release behind a capture. Refresh hover at a slower cadence.
                if (
                    moved
                    and not discrete
                    and received is not None
                    and time.monotonic() - last_frame_at < HOVER_FRAME_EVERY
                ):
                    continue
                try:
                    image, screen = await look()
                except ComputerError as exc:
                    logger.warning("computer_use_held_frame_failed: %s", exc)
                    continue
                last_frame_at = time.monotonic()
                await emit(
                    BrowserEvent(
                        kind="browser_frame",
                        call_id=call_id,
                        step=step,
                        title=computer.label,
                        image=f"data:image/jpeg;base64,{base64.b64encode(image).decode()}",
                    )
                )
    finally:
        await desktop_input.release()
    await emit(BrowserEvent(kind="browser_released", call_id=call_id, step=step))
