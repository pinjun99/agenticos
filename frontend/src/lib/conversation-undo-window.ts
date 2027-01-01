import { toast } from "sonner";

import { UNDO_MS } from "@/hooks/use-deferred-delete";

export interface ConversationUndoWindow {
  cancel: () => void;
}

/** Let the notice own the deadline, including any pauses and its initial mount. */
export function startConversationUndoWindow(
  message: string,
  undoLabel: string,
  onElapsed: () => void,
  onUndo: () => void,
): ConversationUndoWindow {
  let settled = false;
  const settle = (callback: () => void) => () => {
    if (settled) return;
    settled = true;
    callback();
  };
  const undo = settle(onUndo);
  const id = toast.success(message, {
    duration: UNDO_MS,
    action: { label: undoLabel, onClick: undo },
    onAutoClose: settle(onElapsed),
    onDismiss: undo,
  });
  return {
    cancel: () => {
      settled = true;
      toast.dismiss(id);
    },
  };
}
