import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { UNDO_MS } from "@/hooks/use-deferred-delete";

import { isConversationUndoPaused, startConversationUndoWindow } from "./conversation-undo-window";

function toaster(): HTMLElement {
  const host = document.createElement("ol");
  host.className = "console-toasts";
  const item = document.createElement("li");
  host.append(item);
  document.body.append(host);
  return item;
}

beforeEach(() => {
  vi.useFakeTimers();
  document.body.replaceChildren();
});

afterEach(() => {
  vi.useRealTimers();
  document.body.replaceChildren();
});

describe("startConversationUndoWindow", () => {
  it("runs once the undo window has elapsed", async () => {
    const elapsed = vi.fn();
    startConversationUndoWindow(elapsed);
    document.dispatchEvent(new Event("visibilitychange"));
    await vi.advanceTimersByTimeAsync(UNDO_MS - 1);
    expect(elapsed).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    expect(elapsed).toHaveBeenCalledOnce();
  });

  it("does not run after cancel", async () => {
    const elapsed = vi.fn();
    const windowHandle = startConversationUndoWindow(elapsed);
    windowHandle.cancel();
    windowHandle.cancel();
    await vi.advanceTimersByTimeAsync(UNDO_MS);
    expect(elapsed).not.toHaveBeenCalled();
  });

  it("pauses while the tab is hidden and resumes with the remaining time", async () => {
    const elapsed = vi.fn();
    startConversationUndoWindow(elapsed);
    await vi.advanceTimersByTimeAsync(2000);
    const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true);
    document.dispatchEvent(new Event("visibilitychange"));
    document.dispatchEvent(new Event("visibilitychange"));
    expect(isConversationUndoPaused()).toBe(true);
    await vi.advanceTimersByTimeAsync(UNDO_MS);
    expect(elapsed).not.toHaveBeenCalled();
    document.dispatchEvent(new Event("visibilitychange"));
    hidden.mockReturnValue(false);
    document.dispatchEvent(new Event("visibilitychange"));
    await vi.advanceTimersByTimeAsync(UNDO_MS - 2000);
    expect(elapsed).toHaveBeenCalledOnce();
    hidden.mockRestore();
  });

  it("pauses while the toaster is hovered or touched", async () => {
    const elapsed = vi.fn();
    const item = toaster();
    startConversationUndoWindow(elapsed);
    item.dispatchEvent(new PointerEvent("pointerover", { bubbles: true }));
    item.dispatchEvent(new PointerEvent("pointerover", { bubbles: true }));
    document.body.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true }));
    document.dispatchEvent(new PointerEvent("pointerup", { bubbles: true }));
    expect(isConversationUndoPaused()).toBe(true);
    await vi.advanceTimersByTimeAsync(UNDO_MS);
    expect(elapsed).not.toHaveBeenCalled();
    item.dispatchEvent(new PointerEvent("pointerout", { bubbles: true, relatedTarget: item }));
    expect(isConversationUndoPaused()).toBe(true);
    item.dispatchEvent(
      new PointerEvent("pointerout", { bubbles: true, relatedTarget: document.body }),
    );
    item.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true }));
    item.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true }));
    expect(isConversationUndoPaused()).toBe(true);
    await vi.advanceTimersByTimeAsync(UNDO_MS);
    expect(elapsed).not.toHaveBeenCalled();
    document.dispatchEvent(new PointerEvent("pointerup", { bubbles: true }));
    await vi.advanceTimersByTimeAsync(UNDO_MS);
    expect(elapsed).toHaveBeenCalledOnce();
  });

  it("flushes immediately when the page is leaving", () => {
    const elapsed = vi.fn();
    const windowHandle = startConversationUndoWindow(elapsed);
    windowHandle.flush();
    windowHandle.flush();
    expect(elapsed).toHaveBeenCalledOnce();
  });

  it("finishes on resume when the paused remainder is already gone", async () => {
    const elapsed = vi.fn();
    const started = Date.now();
    startConversationUndoWindow(elapsed);
    vi.setSystemTime(started + UNDO_MS);
    const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true);
    document.dispatchEvent(new Event("visibilitychange"));
    hidden.mockReturnValue(false);
    document.dispatchEvent(new Event("visibilitychange"));
    expect(elapsed).toHaveBeenCalledOnce();
    hidden.mockRestore();
  });

  it("keeps one pause listener while another window is still open", async () => {
    const first = vi.fn();
    const second = vi.fn();
    const a = startConversationUndoWindow(first);
    startConversationUndoWindow(second);
    a.cancel();
    document.dispatchEvent(new PointerEvent("pointercancel", { bubbles: true }));
    document.body.dispatchEvent(
      new PointerEvent("pointerout", { bubbles: true, relatedTarget: document.body }),
    );
    await vi.advanceTimersByTimeAsync(UNDO_MS);
    expect(first).not.toHaveBeenCalled();
    expect(second).toHaveBeenCalledOnce();
  });
});
