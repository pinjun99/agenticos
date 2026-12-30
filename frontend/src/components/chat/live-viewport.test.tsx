import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { LiveViewport } from "./live-viewport";
import type { Browse } from "@/lib/browse";

function browse(overrides: Partial<Browse> = {}): Browse {
  return {
    callId: "c1",
    goal: "sign in",
    maxSteps: 25,
    url: "https://example.test/login",
    title: "Login",
    steps: [],
    image: "data:image/jpeg;base64,AAA",
    imageStep: 1,
    outcome: null,
    detail: null,
    ...overrides,
  };
}

/** The picture drawn at half its own size, at (100, 50) on the screen. */
function drawnAtHalfSize() {
  const img = screen.getByRole("img");
  Object.defineProperties(img, {
    naturalWidth: { value: 1024 },
    naturalHeight: { value: 768 },
  });
  img.getBoundingClientRect = () => new DOMRect(100, 50, 512, 384);
}

function setup(holding: boolean, overrides: Partial<Browse> = {}) {
  const onCommand = vi.fn();
  render(<LiveViewport browse={browse(overrides)} holding={holding} onCommand={onCommand} />);
  return { onCommand, surface: screen.getByRole("application") };
}

describe("LiveViewport - the agent's page, and the page itself while it is yours", () => {
  it("says it is waiting before the first picture", () => {
    render(<LiveViewport browse={browse({ image: null })} holding={false} onCommand={vi.fn()} />);
    expect(screen.getByText(/Waiting for the first view/)).toBeInTheDocument();
  });

  it("only shows the page to somebody watching", () => {
    const { onCommand, surface } = setup(false);

    fireEvent.click(screen.getByRole("img"));
    fireEvent.keyDown(surface, { key: "a" });
    fireEvent.wheel(surface, { deltaY: 100 });
    fireEvent.paste(surface, { clipboardData: { getData: () => "secret" } });

    expect(surface).toHaveAccessibleName("The agent's browser");
    expect(surface).toHaveAttribute("tabindex", "-1");
    expect(onCommand).not.toHaveBeenCalled();
  });

  it("lands a click on the same point of the agent's page, whatever size it is drawn at", () => {
    const { onCommand } = setup(true);
    drawnAtHalfSize();

    fireEvent.click(screen.getByRole("img"), { clientX: 110, clientY: 60 });

    expect(onCommand).toHaveBeenCalledWith({ type: "click", x: 20, y: 20 });
  });

  it("types printable keys and presses the named ones", () => {
    const { onCommand, surface } = setup(true);

    fireEvent.keyDown(surface, { key: "a" });
    fireEvent.keyDown(surface, { key: "Enter" });
    fireEvent.keyDown(surface, { key: "Shift" });
    // A shortcut is the viewer's own browser's, not the agent's page's.
    fireEvent.keyDown(surface, { key: "c", metaKey: true });

    expect(onCommand.mock.calls).toEqual([
      [{ type: "type", text: "a" }],
      [{ type: "key", key: "Enter" }],
    ]);
  });

  it("pastes as typing and scrolls the page it holds", () => {
    const { onCommand, surface } = setup(true);

    fireEvent.paste(surface, { clipboardData: { getData: () => "hunter2" } });
    fireEvent.paste(surface, { clipboardData: { getData: () => "" } });
    fireEvent.wheel(surface, { deltaY: 120.4 });

    expect(onCommand.mock.calls).toEqual([
      [{ type: "type", text: "hunter2" }],
      [{ type: "scroll", dy: 120 }],
    ]);
    expect(surface).toHaveAccessibleName(/you have control/);
  });

  it("draws no frame of its own inside a window, and marks the held page from inside", () => {
    const { rerender } = render(
      <LiveViewport browse={browse()} holding={false} onCommand={vi.fn()} flush />,
    );
    expect(screen.getByRole("application")).not.toHaveClass("rounded-xl");
    expect(screen.getByRole("application")).not.toHaveClass("ring-1");

    rerender(<LiveViewport browse={browse()} holding onCommand={vi.fn()} flush />);
    expect(screen.getByRole("application")).toHaveClass("ring-inset");
  });
  it("does not forward the Enter used to finish an IME composition", () => {
    const { onCommand, surface } = setup(true);
    fireEvent.keyDown(surface, { key: "Enter", isComposing: true });
    fireEvent.keyDown(surface, { key: "Enter", keyCode: 229 });
    expect(onCommand).not.toHaveBeenCalled();
  });
});

it("maps a tall proportional viewport to native screenshot pixels without cropping", () => {
  const { onCommand } = setup(true);
  const image = screen.getByRole("img");
  Object.defineProperty(image, "naturalWidth", { value: 640 });
  Object.defineProperty(image, "naturalHeight", { value: 1500 });
  image.getBoundingClientRect = () => new DOMRect(0, 0, 320, 750);
  fireEvent.click(image, { clientX: 160, clientY: 600 });
  expect(onCommand).toHaveBeenCalledWith({ type: "click", x: 320, y: 1200 });
});

it.each([false, true])(
  "labels a desktop frame and control surface as a desktop (holding: %s)",
  (holding) => {
    render(
      <LiveViewport browse={browse()} surface="desktop" holding={holding} onCommand={vi.fn()} />,
    );
    expect(screen.getByRole("img")).toHaveAttribute("alt", "The agent’s desktop, as it is now");
    expect(screen.getByRole("application")).toHaveAccessibleName(
      holding ? /desktop — you have control/ : "The agent’s desktop",
    );
  },
);

it("moves the desktop pointer with the mouse while it is held, without waiting for a click", () => {
  const onCommand = vi.fn();
  render(<LiveViewport browse={browse()} surface="desktop" holding onCommand={onCommand} />);
  drawnAtHalfSize();

  fireEvent.pointerMove(screen.getByRole("img"), { clientX: 110, clientY: 60 });

  expect(onCommand).toHaveBeenCalledWith({ type: "move", x: 20, y: 20 });
});

it("sends coalesced hover moves on a paired desktop so the captured pointer can follow", () => {
  const onCommand = vi.fn();
  render(
    <LiveViewport
      browse={browse({ desktopInput: "local" })}
      surface="desktop"
      holding
      onCommand={onCommand}
    />,
  );
  drawnAtHalfSize();
  const image = screen.getByRole("img");
  const point = { pointerId: 1, clientX: 110, clientY: 60, button: 0 };

  fireEvent.pointerMove(image, point);
  expect(screen.getByTestId("desktop-cursor")).toHaveStyle({ visibility: "visible" });
  expect(onCommand).toHaveBeenCalledWith({ type: "move", x: 20, y: 20 });
  fireEvent.pointerDown(image, point);
  fireEvent.pointerUp(image, point);
  expect(onCommand.mock.calls).toEqual([
    [{ type: "move", x: 20, y: 20 }],
    [{ type: "click", x: 20, y: 20 }],
  ]);
});

it("sends drag moves on a paired desktop preview before the release drag", () => {
  const onCommand = vi.fn();
  render(
    <LiveViewport
      browse={browse({ desktopInput: "local" })}
      surface="desktop"
      holding
      onCommand={onCommand}
    />,
  );
  drawnAtHalfSize();
  const image = screen.getByRole("img");
  fireEvent.pointerDown(image, { pointerId: 1, clientX: 110, clientY: 60, button: 0 });
  fireEvent.pointerMove(image, { pointerId: 1, clientX: 130, clientY: 80, buttons: 1 });
  expect(onCommand).toHaveBeenCalledWith({ type: "move", x: 60, y: 60 });
  fireEvent.pointerUp(image, { pointerId: 1, clientX: 150, clientY: 80, button: 0 });
  expect(onCommand).toHaveBeenLastCalledWith({ type: "drag", x: 20, y: 20, to_x: 100, to_y: 60 });
});

it("does not send pointer movement while watching a desktop, or while holding a browser", () => {
  const watching = vi.fn();
  const { unmount } = render(
    <LiveViewport browse={browse()} surface="desktop" holding={false} onCommand={watching} />,
  );
  drawnAtHalfSize();
  fireEvent.pointerMove(screen.getByRole("img"), { clientX: 110, clientY: 60 });
  expect(watching).not.toHaveBeenCalled();
  unmount();

  const browser = vi.fn();
  render(<LiveViewport browse={browse()} holding onCommand={browser} />);
  drawnAtHalfSize();
  fireEvent.pointerMove(screen.getByRole("img"), { clientX: 110, clientY: 60 });
  expect(browser).not.toHaveBeenCalled();
});

describe("held desktop pointer throttling", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("sends the latest point after a burst, and skips a point that did not change", () => {
    vi.useFakeTimers();
    vi.setSystemTime(1_000);
    const onCommand = vi.fn();
    const { unmount } = render(
      <LiveViewport browse={browse()} surface="desktop" holding onCommand={onCommand} />,
    );
    drawnAtHalfSize();
    const image = screen.getByRole("img");

    fireEvent.pointerMove(image, { clientX: 110, clientY: 60 });
    fireEvent.pointerMove(image, { clientX: 120, clientY: 70 });
    fireEvent.pointerMove(image, { clientX: 130, clientY: 80 });
    expect(onCommand.mock.calls).toEqual([[{ type: "move", x: 20, y: 20 }]]);

    vi.advanceTimersByTime(40);
    expect(onCommand.mock.calls).toEqual([
      [{ type: "move", x: 20, y: 20 }],
      [{ type: "move", x: 60, y: 60 }],
    ]);

    vi.setSystemTime(1_080);
    fireEvent.pointerMove(image, { clientX: 130, clientY: 80 });
    expect(onCommand).toHaveBeenCalledTimes(2);

    unmount();
  });

  it("drops a queued point when a later move is already due", () => {
    vi.useFakeTimers();
    vi.setSystemTime(1_000);
    const onCommand = vi.fn();
    render(<LiveViewport browse={browse()} surface="desktop" holding onCommand={onCommand} />);
    drawnAtHalfSize();
    const image = screen.getByRole("img");

    fireEvent.pointerMove(image, { clientX: 110, clientY: 60 });
    fireEvent.pointerMove(image, { clientX: 120, clientY: 70 });
    vi.setSystemTime(1_040);
    fireEvent.pointerMove(image, { clientX: 140, clientY: 90 });

    expect(onCommand.mock.calls).toEqual([
      [{ type: "move", x: 20, y: 20 }],
      [{ type: "move", x: 80, y: 80 }],
    ]);
  });

  it("cancels a queued move when the desktop view unmounts", () => {
    vi.useFakeTimers();
    vi.setSystemTime(1_000);
    const onCommand = vi.fn();
    const { unmount } = render(
      <LiveViewport browse={browse()} surface="desktop" holding onCommand={onCommand} />,
    );
    drawnAtHalfSize();
    const image = screen.getByRole("img");

    fireEvent.pointerMove(image, { clientX: 110, clientY: 60 });
    fireEvent.pointerMove(image, { clientX: 120, clientY: 70 });
    unmount();
    vi.advanceTimersByTime(40);

    expect(onCommand.mock.calls).toEqual([[{ type: "move", x: 20, y: 20 }]]);
  });

  it("drops pre-click motion and allows a move back to the last position sent", () => {
    vi.useFakeTimers();
    vi.setSystemTime(1_000);
    const onCommand = vi.fn();
    render(<LiveViewport browse={browse()} surface="desktop" holding onCommand={onCommand} />);
    drawnAtHalfSize();
    const image = screen.getByRole("img");

    fireEvent.pointerMove(image, { clientX: 110, clientY: 60 });
    fireEvent.pointerMove(image, { clientX: 120, clientY: 70 });
    const click = { pointerId: 1, clientX: 130, clientY: 80, button: 0 };
    fireEvent.pointerDown(image, click);
    fireEvent.pointerUp(image, click);
    fireEvent.click(image, click);
    vi.advanceTimersByTime(40);
    expect(onCommand.mock.calls).toEqual([
      [{ type: "move", x: 20, y: 20 }],
      [{ type: "click", x: 60, y: 60 }],
    ]);

    fireEvent.pointerMove(image, { clientX: 110, clientY: 60 });
    expect(onCommand).toHaveBeenLastCalledWith({ type: "move", x: 20, y: 20 });
  });

  it("starts a live drag and sends motion before pointer-up", () => {
    vi.useFakeTimers();
    vi.setSystemTime(1_000);
    const onCommand = vi.fn();
    render(
      <LiveViewport
        browse={browse({ desktopInput: "live_drag" })}
        surface="desktop"
        holding
        onCommand={onCommand}
      />,
    );
    drawnAtHalfSize();
    const image = screen.getByRole("img");
    fireEvent.pointerDown(image, { pointerId: 1, clientX: 110, clientY: 60, button: 0 });
    fireEvent.pointerMove(image, { pointerId: 1, clientX: 111, clientY: 61, buttons: 1 });
    expect(onCommand).not.toHaveBeenCalled();
    fireEvent.pointerMove(image, { pointerId: 1, clientX: 130, clientY: 80, buttons: 1 });
    expect(onCommand.mock.calls).toEqual([
      [{ type: "drag_start", x: 20, y: 20 }],
      [{ type: "move", x: 60, y: 60 }],
    ]);
    fireEvent.pointerMove(image, { pointerId: 1, clientX: 140, clientY: 80, buttons: 1 });
    fireEvent.pointerMove(image, { pointerId: 1, clientX: 150, clientY: 80, buttons: 1 });
    vi.advanceTimersByTime(40);
    expect(onCommand).toHaveBeenLastCalledWith({ type: "move", x: 100, y: 60 });

    fireEvent.pointerMove(image, { pointerId: 1, clientX: 640, clientY: 80, buttons: 1 });
    expect(screen.getByTestId("desktop-cursor")).toHaveStyle({ left: "100%" });
    fireEvent.pointerUp(image, { pointerId: 1, clientX: 640, clientY: 80, button: 0 });
    fireEvent.click(image, { clientX: 640, clientY: 80 });
    vi.advanceTimersByTime(40);
    expect(onCommand).toHaveBeenCalledTimes(4);
    expect(onCommand).toHaveBeenLastCalledWith({ type: "drag_end", x: 1023, y: 60 });
  });

  it("releases an active live drag on pointer cancellation", () => {
    const onCommand = vi.fn();
    render(
      <LiveViewport
        browse={browse({ desktopInput: "live_drag" })}
        surface="desktop"
        holding
        onCommand={onCommand}
      />,
    );
    drawnAtHalfSize();
    const image = screen.getByRole("img");
    fireEvent.pointerDown(image, { pointerId: 1, clientX: 110, clientY: 60, button: 0 });
    fireEvent.pointerMove(image, { pointerId: 1, clientX: 130, clientY: 80, buttons: 1 });
    fireEvent.pointerCancel(image, { pointerId: 1 });
    fireEvent.pointerUp(image, { pointerId: 1, clientX: 130, clientY: 80, button: 0 });
    expect(onCommand.mock.calls).toEqual([
      [{ type: "drag_start", x: 20, y: 20 }],
      [{ type: "move", x: 60, y: 60 }],
      [{ type: "drag_end" }],
    ]);
  });

  it("discards a cancelled drag and resumes ordinary hover", () => {
    const onCommand = vi.fn();
    const { rerender } = render(
      <LiveViewport browse={browse()} surface="desktop" holding onCommand={onCommand} />,
    );
    drawnAtHalfSize();
    const image = screen.getByRole("img");
    fireEvent.pointerDown(image, { pointerId: 1, clientX: 110, clientY: 60, button: 0 });
    fireEvent.pointerCancel(image, { pointerId: 1 });
    fireEvent.pointerUp(image, { pointerId: 1, clientX: 130, clientY: 80, button: 0 });
    expect(onCommand).not.toHaveBeenCalled();
    fireEvent.pointerMove(image, { pointerId: 1, clientX: 110, clientY: 60 });
    expect(onCommand.mock.calls).toEqual([[{ type: "move", x: 20, y: 20 }]]);

    rerender(
      <LiveViewport browse={browse()} surface="desktop" holding={false} onCommand={onCommand} />,
    );
    expect(screen.queryByTestId("desktop-cursor")).not.toBeInTheDocument();
  });
});
