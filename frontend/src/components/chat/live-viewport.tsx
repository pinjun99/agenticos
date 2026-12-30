"use client";

import type { KeyboardEvent, MouseEvent, PointerEvent, ReactNode, WheelEvent } from "react";
import { useEffect, useRef } from "react";
import { MousePointer2 } from "lucide-react";
import { useTranslations } from "next-intl";

import type { BrowserCommand } from "@/hooks/use-live-browse";
import type { Browse } from "@/lib/browse";
import { cn } from "@/lib/utils";

/** The keys with no character that reach the page by name - `BrowserKey` on the server. */
const NAMED_KEYS = new Set([
  "Enter",
  "Tab",
  "Backspace",
  "Delete",
  "Escape",
  "ArrowUp",
  "ArrowDown",
  "ArrowLeft",
  "ArrowRight",
  "Home",
  "End",
  "PageUp",
  "PageDown",
]);

/** How often a held desktop is told where the pointer is. Faster floods the device. */
const MOVE_EVERY_MS = 40;
const DRAG_THRESHOLD = 4;

type Point = { x: number; y: number };
type Press = {
  id: number;
  point: Point;
  clientX: number;
  clientY: number;
  endDrag?: (point?: Point) => void;
};

/** The picture pixel under the pointer, at the screenshot's own size. */
function pointOnPicture(image: HTMLImageElement, clientX: number, clientY: number): Point {
  const box = image.getBoundingClientRect();
  const scale = image.naturalWidth / box.width;
  return {
    x: Math.round((clientX - box.left) * scale),
    y: Math.round((clientY - box.top) * scale),
  };
}

function clearMoveTimer(timer: { current: ReturnType<typeof setTimeout> | null }) {
  if (timer.current !== null) clearTimeout(timer.current);
  timer.current = null;
}

/**
 * The page as it is now, and - while this person holds the browser - the page itself.
 *
 * Holding, it takes the pointer and the keyboard the way a remote desktop does:
 * a click lands at the same point of the agent's viewport, scrolling scrolls it,
 * printable keys are typed and the named ones pressed. The picture is the
 * agent's own screenshot, so a click is mapped from where it fell on the picture
 * to the page's own pixels.
 */
export function LiveViewport({
  browse,
  holding,
  onCommand,
  flush = false,
  overlay,
  surface = "browser",
}: {
  browse: Browse;
  surface?: "browser" | "desktop";
  holding: boolean;
  onCommand: (command: BrowserCommand) => void;
  /** Drawn inside a window that already frames it, so no frame of its own. */
  flush?: boolean;
  /** Drawn over the page, in its coordinates - the agent's cursor. */
  overlay?: ReactNode;
}) {
  const t = useTranslations("browse");
  const desktop = useTranslations("environmentConnection");
  const desktopHeld = holding && surface === "desktop";
  const hasImage = Boolean(browse.image);
  const cursor = useRef<SVGSVGElement>(null);
  const press = useRef<Press | null>(null);
  const moveTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const pendingMove = useRef<Point | null>(null);
  const lastMoveAt = useRef(0);
  const lastMove = useRef<Point | null>(null);

  useEffect(() => {
    return () => {
      clearMoveTimer(moveTimer);
      pendingMove.current = null;
      lastMove.current = null;
      lastMoveAt.current = 0;
      press.current?.endDrag?.();
      press.current = null;
    };
  }, [browse.callId, desktopHeld, hasImage]);

  const sendMove = (point: Point) => {
    pendingMove.current = null;
    if (lastMove.current?.x === point.x && lastMove.current.y === point.y) return;
    lastMove.current = point;
    lastMoveAt.current = Date.now();
    onCommand({ type: "move", x: point.x, y: point.y });
  };

  const onClick = (event: MouseEvent<HTMLImageElement>) => {
    if (!holding || desktopHeld) return;
    const point = pointOnPicture(event.currentTarget, event.clientX, event.clientY);
    onCommand({ type: "click", x: point.x, y: point.y });
  };

  const desktopPoint = (event: PointerEvent<HTMLImageElement>): Point => {
    const image = event.currentTarget;
    const box = image.getBoundingClientRect();
    // Pointer capture keeps a drag active beyond the image. Its endpoint is
    // the nearest edge of the picture in that case.
    const x = Math.max(0, Math.min(1, (event.clientX - box.left) / box.width));
    const y = Math.max(0, Math.min(1, (event.clientY - box.top) / box.height));
    if (cursor.current) {
      cursor.current.style.left = `${x * 100}%`;
      cursor.current.style.top = `${y * 100}%`;
      cursor.current.style.visibility = "visible";
    }
    return {
      x: Math.min(Math.round(x * image.naturalWidth), image.naturalWidth - 1),
      y: Math.min(Math.round(y * image.naturalHeight), image.naturalHeight - 1),
    };
  };

  const onPointerMove = (event: PointerEvent<HTMLImageElement>) => {
    if (!desktopHeld || !event.currentTarget.naturalWidth || !event.currentTarget.naturalHeight)
      return;
    if (press.current && press.current.id !== event.pointerId) return;
    const point = desktopPoint(event);
    const start = press.current;
    if (start) {
      if (browse.desktopInput === "live_drag") {
        if (!start.endDrag) {
          if (
            Math.hypot(event.clientX - start.clientX, event.clientY - start.clientY) <
            DRAG_THRESHOLD
          )
            return;
          onCommand({ type: "drag_start", ...start.point });
          start.endDrag = (end) =>
            onCommand(end ? { type: "drag_end", ...end } : { type: "drag_end" });
          lastMove.current = null;
          sendMove(point);
          return;
        }
      }
      // Local and daemon previews still follow the pointer while the button is
      // down; the click or the completed drag is sent on release.
    } else if (event.buttons) {
      return;
    }
    const wait = MOVE_EVERY_MS - (Date.now() - lastMoveAt.current);
    if (wait <= 0) {
      clearMoveTimer(moveTimer);
      sendMove(point);
      return;
    }
    pendingMove.current = point;
    if (moveTimer.current === null) {
      moveTimer.current = setTimeout(() => {
        moveTimer.current = null;
        if (pendingMove.current) sendMove(pendingMove.current);
      }, wait);
    }
  };

  const onPointerDown = (event: PointerEvent<HTMLImageElement>) => {
    if (
      !desktopHeld ||
      event.button !== 0 ||
      press.current ||
      !event.currentTarget.naturalWidth ||
      !event.currentTarget.naturalHeight
    )
      return;
    clearMoveTimer(moveTimer);
    pendingMove.current = null;
    press.current = {
      id: event.pointerId,
      point: desktopPoint(event),
      clientX: event.clientX,
      clientY: event.clientY,
    };
    event.currentTarget.setPointerCapture?.(event.pointerId);
  };

  const onPointerUp = (event: PointerEvent<HTMLImageElement>) => {
    const start = press.current;
    if (!desktopHeld || !start || start.id !== event.pointerId) return;
    press.current = null;
    clearMoveTimer(moveTimer);
    pendingMove.current = null;
    const point = desktopPoint(event);
    lastMove.current = point;
    const distance = Math.hypot(event.clientX - start.clientX, event.clientY - start.clientY);
    if (start.endDrag) {
      start.endDrag(point);
    } else if (distance >= DRAG_THRESHOLD) {
      onCommand({ type: "drag", ...start.point, to_x: point.x, to_y: point.y });
    } else {
      onCommand({ type: "click", ...point });
    }
  };

  const cancelPress = (event: PointerEvent<HTMLImageElement>) => {
    const start = press.current;
    if (start?.id !== event.pointerId) return;
    press.current = null;
    clearMoveTimer(moveTimer);
    pendingMove.current = null;
    start.endDrag?.();
  };

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (
      !holding ||
      event.metaKey ||
      event.ctrlKey ||
      event.altKey ||
      event.nativeEvent.isComposing ||
      event.nativeEvent.keyCode === 229
    )
      return;
    if (NAMED_KEYS.has(event.key)) {
      event.preventDefault();
      onCommand({ type: "key", key: event.key });
    } else if (event.key.length === 1) {
      event.preventDefault();
      onCommand({ type: "type", text: event.key });
    }
  };

  const onWheel = (event: WheelEvent<HTMLDivElement>) => {
    if (holding) onCommand({ type: "scroll", dy: Math.round(event.deltaY) });
  };

  if (!browse.image) {
    return (
      <div className="bg-foreground/[0.03] text-muted-foreground flex aspect-[4/3] w-full items-center justify-center rounded-xl text-sm">
        {t("waiting")}
      </div>
    );
  }

  return (
    // A focusable surface rather than a button: it takes clicks at a point and
    // keys as text, which is what a remote screen is.
    <div
      role="application"
      aria-label={
        surface === "desktop"
          ? desktop(holding ? "desktopHolding" : "desktopWatching")
          : holding
            ? t("holdingLabel")
            : t("watchingLabel")
      }
      // A remote screen takes the keyboard while it is held, and keys reach only
      // what has focus.
      // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
      tabIndex={holding ? 0 : -1}
      onKeyDown={onKeyDown}
      onPaste={(event) => {
        const text = event.clipboardData.getData("text");
        if (holding && text) onCommand({ type: "type", text });
      }}
      onWheel={onWheel}
      className={cn(
        "relative overflow-hidden outline-none",
        !flush && "rounded-xl",
        holding
          ? cn(
              "cursor-pointer ring-2 ring-sky-500 focus-visible:ring-sky-400",
              flush && "ring-inset",
            )
          : !flush && "ring-foreground/10 ring-1",
      )}
    >
      {/* eslint-disable-next-line @next/next/no-img-element -- a data: URL from
          the live view's socket, not a file the image pipeline can resolve. */}
      <img
        src={browse.image}
        alt={surface === "desktop" ? desktop("desktopPageAlt") : t("pageAlt")}
        className={cn("block w-full select-none", desktopHeld && "cursor-none touch-none")}
        draggable={false}
        onClick={onClick}
        onPointerMove={onPointerMove}
        onPointerDown={onPointerDown}
        onPointerUp={onPointerUp}
        onPointerCancel={cancelPress}
        onLostPointerCapture={cancelPress}
      />
      {desktopHeld && (
        <MousePointer2
          ref={cursor}
          aria-hidden
          data-testid="desktop-cursor"
          className="pointer-events-none absolute z-10 size-4 -translate-x-0.5 -translate-y-0.5 fill-white text-black"
          style={{ visibility: "hidden" }}
        />
      )}
      {overlay}
    </div>
  );
}
