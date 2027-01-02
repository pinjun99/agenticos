import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import * as Dialog from "@radix-ui/react-dialog";
import { createElement } from "react";
import { toast } from "sonner";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ConsoleToaster } from "@/components/ui/console-toaster";
import { UNDO_MS } from "@/hooks/use-deferred-delete";

import { startConversationUndoWindow } from "./conversation-undo-window";

function start() {
  const elapsed = vi.fn();
  const undo = vi.fn();
  const windowHandle = startConversationUndoWindow(
    "Conversation will be deleted",
    "Undo",
    elapsed,
    undo,
  );
  return { elapsed, undo, windowHandle };
}

beforeEach(() => {
  vi.useFakeTimers();
  render(createElement(ConsoleToaster, { closeLabel: "Close toast" }));
});

afterEach(() => {
  act(() => toast.dismiss());
  vi.useRealTimers();
});

describe("startConversationUndoWindow", () => {
  it("pauses while a modal blocks Undo and resumes with the remaining time", async () => {
    const { elapsed, undo } = start();
    await act(() => vi.advanceTimersByTimeAsync(0));
    await act(() => vi.advanceTimersByTimeAsync(1000));

    const modal = render(
      createElement(
        Dialog.Root,
        { open: true },
        createElement(
          Dialog.Portal,
          null,
          createElement(
            Dialog.Content,
            { "aria-describedby": undefined },
            createElement(Dialog.Title, null, "Search chats"),
          ),
        ),
      ),
    );
    expect(screen.getByRole("dialog", { name: "Search chats" })).toHaveFocus();
    expect(document.body.style.pointerEvents).toBe("none");
    await act(() => vi.advanceTimersByTimeAsync(UNDO_MS));
    expect(elapsed).not.toHaveBeenCalled();
    expect(undo).not.toHaveBeenCalled();

    modal.unmount();
    await act(() => vi.advanceTimersByTimeAsync(UNDO_MS - 1001));
    expect(elapsed).not.toHaveBeenCalled();
    await act(() => vi.advanceTimersByTimeAsync(1));
    expect(elapsed).toHaveBeenCalledOnce();
  });

  it.each(["Undo", "Escape"])("pauses on Alt+T in the real toaster until %s", async (action) => {
    const { elapsed, undo } = start();
    await act(() => vi.advanceTimersByTimeAsync(0));
    await act(() => vi.advanceTimersByTimeAsync(1000));
    fireEvent.keyDown(document, { code: "KeyT", altKey: true });
    expect(document.activeElement).toHaveClass("console-toasts");
    await act(() => vi.advanceTimersByTimeAsync(UNDO_MS));
    expect(elapsed).not.toHaveBeenCalled();
    if (action === "Undo") {
      fireEvent.click(screen.getByRole("button", { name: "Undo" }));
      await act(() => vi.advanceTimersByTimeAsync(UNDO_MS));
      expect(elapsed).not.toHaveBeenCalled();
      expect(undo).toHaveBeenCalledOnce();
    } else {
      fireEvent.keyDown(document, { code: "Escape" });
      await act(() => vi.advanceTimersByTimeAsync(UNDO_MS - 1001));
      expect(elapsed).not.toHaveBeenCalled();
      await act(() => vi.advanceTimersByTimeAsync(1));
      expect(elapsed).toHaveBeenCalledOnce();
      expect(undo).not.toHaveBeenCalled();
    }
  });

  it("pauses while the tab is hidden and resumes with the remaining time", async () => {
    const { elapsed } = start();
    await act(() => vi.advanceTimersByTimeAsync(0));
    await act(() => vi.advanceTimersByTimeAsync(2000));
    const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true);
    try {
      fireEvent(document, new Event("visibilitychange"));
      await act(() => vi.advanceTimersByTimeAsync(UNDO_MS));
      expect(elapsed).not.toHaveBeenCalled();
      hidden.mockReturnValue(false);
      fireEvent(document, new Event("visibilitychange"));
      await act(() => vi.advanceTimersByTimeAsync(UNDO_MS - 2000));
      expect(elapsed).toHaveBeenCalledOnce();
    } finally {
      hidden.mockRestore();
    }
  });

  it.each(["hover", "touch"])("pauses while the toaster is held open by %s", async (input) => {
    const { elapsed } = start();
    await act(() => vi.advanceTimersByTimeAsync(0));
    await act(() => vi.advanceTimersByTimeAsync(1000));
    const toaster = screen.getByRole("button", { name: "Undo" }).closest(".console-toasts")!;
    if (input === "hover") fireEvent.mouseEnter(toaster);
    else fireEvent.pointerDown(toaster);
    await act(() => vi.advanceTimersByTimeAsync(UNDO_MS));
    expect(elapsed).not.toHaveBeenCalled();
    if (input === "hover") fireEvent.mouseLeave(toaster);
    else fireEvent.pointerUp(toaster);
    await act(() => vi.advanceTimersByTimeAsync(UNDO_MS - 1000));
    expect(elapsed).toHaveBeenCalledOnce();
  });

  it("undoes the pending delete when the notice is dismissed", async () => {
    const { elapsed, undo } = start();
    await act(() => vi.advanceTimersByTimeAsync(0));
    fireEvent.click(screen.getByRole("button", { name: "Close toast" }));
    await act(() => vi.advanceTimersByTimeAsync(UNDO_MS));
    expect(undo).toHaveBeenCalledOnce();
    expect(elapsed).not.toHaveBeenCalled();
  });

  it("cancels without acting when the owner resets the pending delete", async () => {
    const { elapsed, undo, windowHandle } = start();
    await act(() => vi.advanceTimersByTimeAsync(0));
    act(() => windowHandle.cancel());
    await act(() => vi.advanceTimersByTimeAsync(UNDO_MS));
    expect(undo).not.toHaveBeenCalled();
    expect(elapsed).not.toHaveBeenCalled();
  });

  it("pauses while a newer notice covers Undo", async () => {
    const { elapsed } = start();
    await act(() => vi.advanceTimersByTimeAsync(0));
    await act(() => vi.advanceTimersByTimeAsync(1000));
    act(() => {
      toast.success("Saved one", { duration: Infinity });
    });
    await act(() => vi.advanceTimersByTimeAsync(0));
    expect(
      screen.getByRole("button", { name: "Undo" }).closest("[data-sonner-toast]"),
    ).toHaveAttribute("data-front", "false");
    await act(() => vi.advanceTimersByTimeAsync(UNDO_MS));
    expect(elapsed).not.toHaveBeenCalled();
    const coveringToast = screen.getByText("Saved one").closest("[data-sonner-toast]");
    fireEvent.click(coveringToast!.querySelector("[data-close-button]")!);
    await act(() => vi.advanceTimersByTimeAsync(1000));
    expect(
      screen.getByRole("button", { name: "Undo" }).closest("[data-sonner-toast]"),
    ).toHaveAttribute("data-front", "true");
    await act(() => vi.advanceTimersByTimeAsync(UNDO_MS));
    expect(elapsed).toHaveBeenCalledOnce();
  });

  it("cancels the pending delete when the toaster unmounts", async () => {
    const { elapsed, undo } = start();
    await act(() => vi.advanceTimersByTimeAsync(0));
    cleanup();
    await act(() => vi.advanceTimersByTimeAsync(UNDO_MS));
    expect(undo).toHaveBeenCalledOnce();
    expect(elapsed).not.toHaveBeenCalled();
  });
});
