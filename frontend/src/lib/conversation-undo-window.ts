import { toast } from "sonner";

import { UNDO_MS } from "@/hooks/use-deferred-delete";

export interface ConversationUndoWindow {
  cancel: () => void;
}

const TOASTER = ".console-toasts";

let nextToast = 0;

function toasterFrom(target: EventTarget | null): boolean {
  return target instanceof Element && target.closest(TOASTER) !== null;
}

function toasterPresent(): boolean {
  return (
    document.querySelector(
      `${TOASTER}, [data-sonner-toaster], section[aria-label^="Notifications"]`,
    ) !== null
  );
}

function toastNode(testId: string): HTMLElement | null {
  return document.querySelector(`[data-sonner-toast][data-testid="${testId}"]`);
}

/**
 * Wait out the undo window only while Undo can be used. The clock pauses with
 * Sonner's own holds, while a newer notice covers the action, and until the
 * notice has mounted. If the notice host goes away, the pending delete is
 * cancelled rather than left registered with no way back.
 */
export function startConversationUndoWindow(
  message: string,
  undoLabel: string,
  onElapsed: () => void,
  onUndo: () => void,
): ConversationUndoWindow {
  let settled = false;
  let remaining = UNDO_MS;
  let startedAt: number | null = null;
  let timer: ReturnType<typeof setTimeout> | null = null;
  let hostCheck: ReturnType<typeof setTimeout> | null = null;
  let seenMounted = false;
  let hovering = false;
  let interacting = false;
  let headless = false;
  const testId = `conversation-undo-${++nextToast}`;

  const pauseClock = () => {
    if (startedAt === null) return;
    remaining = Math.max(0, remaining - (Date.now() - startedAt));
    startedAt = null;
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
  };

  const stop = () => {
    pauseClock();
    if (hostCheck !== null) {
      clearTimeout(hostCheck);
      hostCheck = null;
    }
    observer.disconnect();
    document.removeEventListener("visibilitychange", onChange);
    document.removeEventListener("pointerover", onPointerOver);
    document.removeEventListener("pointerout", onPointerOut);
    document.removeEventListener("pointerdown", onPointerDown);
    document.removeEventListener("pointerup", onPointerUp);
    document.removeEventListener("pointercancel", onPointerUp);
    document.removeEventListener("mouseenter", onMouseEnter, true);
    document.removeEventListener("mouseleave", onMouseLeave, true);
  };

  const settle = (callback: () => void) => () => {
    if (settled) return;
    settled = true;
    stop();
    callback();
  };
  const undo = settle(onUndo);
  const elapsed = settle(onElapsed);

  const markMounted = (node: HTMLElement | null) => {
    if (node?.dataset.mounted === "true") seenMounted = true;
  };

  const interactable = (): boolean => {
    if (headless) return true;
    const node = toastNode(testId);
    markMounted(node);
    if (node === null || !seenMounted || node.dataset.removed === "true") return false;
    if (node.dataset.visible === "false") return false;
    return node.dataset.expanded === "true" || node.dataset.front === "true";
  };

  const paused = (): boolean => {
    if (document.hidden || hovering || interacting) return true;
    // Radix disables outside pointer input on the body while a modal is open.
    if (document.body.style.pointerEvents === "none") return true;
    if (headless) return false;
    const node = toastNode(testId);
    markMounted(node);
    if (node?.dataset.expanded === "true") return true;
    return !interactable();
  };

  const abandonIfGone = (): boolean => {
    if (!seenMounted) return false;
    if (toasterPresent() && toastNode(testId) !== null) return false;
    undo();
    return true;
  };

  const resume = () => {
    if (settled || abandonIfGone() || paused() || startedAt !== null) return;
    if (remaining <= 0) {
      elapsed();
      toast.dismiss(id);
      return;
    }
    startedAt = Date.now();
    timer = setTimeout(() => {
      timer = null;
      startedAt = null;
      remaining = 0;
      if (settled || abandonIfGone()) return;
      if (paused()) {
        resume();
        return;
      }
      elapsed();
      toast.dismiss(id);
    }, remaining);
  };

  const onChange = () => {
    if (settled || abandonIfGone()) return;
    if (paused()) pauseClock();
    else resume();
  };

  const onPointerOver = (event: PointerEvent) => {
    const next = toasterFrom(event.target);
    if (next === hovering) return;
    hovering = next;
    onChange();
  };

  const onPointerOut = (event: PointerEvent) => {
    if (!hovering || toasterFrom(event.relatedTarget)) return;
    hovering = false;
    onChange();
  };

  const onPointerDown = (event: PointerEvent) => {
    if (!toasterFrom(event.target) || interacting) return;
    interacting = true;
    onChange();
  };

  const onPointerUp = () => {
    if (!interacting) return;
    interacting = false;
    onChange();
  };

  const onMouseEnter = (event: MouseEvent) => {
    if (!toasterFrom(event.target) || hovering) return;
    hovering = true;
    onChange();
  };

  const onMouseLeave = (event: MouseEvent) => {
    if (!hovering || toasterFrom(event.relatedTarget)) return;
    hovering = false;
    onChange();
  };

  const observer = new MutationObserver(onChange);
  observer.observe(document.body, {
    subtree: true,
    childList: true,
    attributes: true,
    attributeFilter: [
      "data-expanded",
      "data-visible",
      "data-front",
      "data-mounted",
      "data-removed",
      "style",
    ],
  });
  document.addEventListener("visibilitychange", onChange);
  document.addEventListener("pointerover", onPointerOver);
  document.addEventListener("pointerout", onPointerOut);
  document.addEventListener("pointerdown", onPointerDown);
  document.addEventListener("pointerup", onPointerUp);
  document.addEventListener("pointercancel", onPointerUp);
  document.addEventListener("mouseenter", onMouseEnter, true);
  document.addEventListener("mouseleave", onMouseLeave, true);

  const id = toast.success(message, {
    duration: Infinity,
    testId,
    action: { label: undoLabel, onClick: undo },
    onDismiss: undo,
  });
  // ConsoleToaster may not have committed yet, and mocked toasts never mount.
  // Wait a turn: a real host then owns the clock; a missing host keeps the
  // headless timer used by hook tests.
  hostCheck = setTimeout(() => {
    hostCheck = null;
    if (settled) return;
    if (!toasterPresent() && toastNode(testId) === null) headless = true;
    onChange();
  }, 0);
  onChange();

  return {
    cancel: () => {
      if (settled) return;
      settled = true;
      stop();
      toast.dismiss(id);
    },
  };
}
