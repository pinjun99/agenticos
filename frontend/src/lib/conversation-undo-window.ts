import { UNDO_MS } from "@/hooks/use-deferred-delete";

/**
 * Sonner pauses a notice while the toaster is hovered, a pointer is down on
 * it, or the tab is hidden. The delete wait uses the same clock so Undo stays
 * available for as long as the notice is.
 */
const TOASTER = ".console-toasts";

type PauseListener = () => void;

let hovering = false;
let interacting = false;
let listening = false;
const pauseListeners = new Set<PauseListener>();

function toasterFrom(target: EventTarget | null): boolean {
  return target instanceof Element && target.closest(TOASTER) !== null;
}

function emitPauseChange(): void {
  for (const listener of pauseListeners) listener();
}

function onVisibility(): void {
  emitPauseChange();
}

function onPointerOver(event: PointerEvent): void {
  const next = toasterFrom(event.target);
  if (next === hovering) return;
  hovering = next;
  emitPauseChange();
}

function onPointerOut(event: PointerEvent): void {
  if (!hovering) return;
  if (toasterFrom(event.relatedTarget)) return;
  hovering = false;
  emitPauseChange();
}

function onPointerDown(event: PointerEvent): void {
  if (!toasterFrom(event.target) || interacting) return;
  interacting = true;
  emitPauseChange();
}

function onPointerUp(): void {
  if (!interacting) return;
  interacting = false;
  emitPauseChange();
}

function startListening(): void {
  if (listening || typeof document === "undefined") return;
  listening = true;
  document.addEventListener("visibilitychange", onVisibility);
  document.addEventListener("pointerover", onPointerOver);
  document.addEventListener("pointerout", onPointerOut);
  document.addEventListener("pointerdown", onPointerDown);
  document.addEventListener("pointerup", onPointerUp);
  document.addEventListener("pointercancel", onPointerUp);
}

function stopListeningIfIdle(): void {
  if (!listening || pauseListeners.size > 0) return;
  listening = false;
  hovering = false;
  interacting = false;
  document.removeEventListener("visibilitychange", onVisibility);
  document.removeEventListener("pointerover", onPointerOver);
  document.removeEventListener("pointerout", onPointerOut);
  document.removeEventListener("pointerdown", onPointerDown);
  document.removeEventListener("pointerup", onPointerUp);
  document.removeEventListener("pointercancel", onPointerUp);
}

/** Whether Sonner would currently hold a notice's close timer. */
export function isConversationUndoPaused(): boolean {
  return document.hidden || hovering || interacting;
}

export interface ConversationUndoWindow {
  cancel: () => void;
  /** Send now, as when the page is leaving. */
  flush: () => void;
}

/**
 * Wait out the undo window, pausing with the notice. `onElapsed` runs once
 * unless `cancel` ran first.
 */
export function startConversationUndoWindow(onElapsed: () => void): ConversationUndoWindow {
  startListening();
  let remaining = UNDO_MS;
  let startedAt: number | null = null;
  let timer: ReturnType<typeof setTimeout> | null = null;
  let settled = false;

  const pause = () => {
    if (startedAt === null) return;
    remaining = Math.max(0, remaining - (Date.now() - startedAt));
    startedAt = null;
    clearTimeout(timer!);
    timer = null;
  };

  const finish = () => {
    if (settled) return;
    settled = true;
    pause();
    pauseListeners.delete(onPauseChange);
    stopListeningIfIdle();
    onElapsed();
  };

  const resume = () => {
    if (settled || startedAt !== null || isConversationUndoPaused()) return;
    if (remaining <= 0) {
      finish();
      return;
    }
    startedAt = Date.now();
    timer = setTimeout(finish, remaining);
  };

  const onPauseChange = () => {
    if (isConversationUndoPaused()) pause();
    else resume();
  };

  pauseListeners.add(onPauseChange);
  resume();

  return {
    cancel: () => {
      if (settled) return;
      settled = true;
      pause();
      pauseListeners.delete(onPauseChange);
      stopListeningIfIdle();
    },
    flush: finish,
  };
}
