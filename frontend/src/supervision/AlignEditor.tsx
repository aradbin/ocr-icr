import { useMutation } from "@tanstack/react-query";
import { type KeyboardEvent, type PointerEvent, useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import type { Schemas } from "../api/client";
import { useApi } from "../api/context";
import { Notice } from "../app/parts";
import { messageId } from "../i18n/messages";
import { Text, useText } from "../i18n/Text";
import { project } from "./homography";
import { PageSvg } from "./pageImage";
import { codeOf, dataOf } from "./query";

type PageOut = Schemas["ocricr__api__supervision_routes__DocumentPageOut"];
export type Point = [number, number];

const CORNERS = ["0", "1", "2", "3"] as const; // top-left, top-right, bottom-right, bottom-left

/** Where the form's corners start: from the page's alignment if it has one, else just inside
 * the scan's edges. */
export function startingCorners(page: PageOut): Point[] {
  const { homography: h, width_mm: w, height_mm: hh } = page;
  if (h !== null && w !== null && hh !== null) {
    return [project(h, 0, 0), project(h, w, 0), project(h, w, hh), project(h, 0, hh)];
  }
  const dx = page.width_px * 0.05;
  const dy = page.height_px * 0.05;
  return [
    [dx, dy],
    [page.width_px - dx, dy],
    [page.width_px - dx, page.height_px - dy],
    [dx, page.height_px - dy],
  ];
}

function clamp(value: number, max: number): number {
  return Math.min(Math.max(value, 0), max);
}

/**
 * Four-corner manual alignment (plan §5.14, ADR 0040): the form's corners are dragged onto the
 * scan, or chosen with 1–4 and moved with the arrow keys. The server derives the homography and
 * refuses impossible corners (not clockwise, outside the scan, too close).
 */
export function AlignEditor({
  page,
  url,
  onAligned,
  onCancel,
}: {
  page: PageOut;
  url: string;
  onAligned: (cropping: boolean) => void;
  onCancel: () => void;
}) {
  const api = useApi();
  const text = useText();
  const [corners, setCorners] = useState<Point[]>(() => startingCorners(page));
  const [active, setActive] = useState(0);
  const dragging = useRef(false);
  const svg = useRef<SVGSVGElement>(null);
  const surface = useRef<HTMLElement>(null);
  useEffect(() => surface.current?.focus(), []); // the keys work at once
  const step = Math.max(1, Math.round(Math.max(page.width_px, page.height_px) / 1000));
  const radius = Math.max(page.width_px, page.height_px) / 120;

  const align = useMutation({
    mutationFn: async () =>
      dataOf(
        await api.POST("/api/v1/supervision/pages/{page_id}/alignment", {
          params: { path: { page_id: page.id } },
          body: { corners: corners.map(([x, y]) => [Math.round(x), Math.round(y)]) },
        }),
      ).cropping,
    onSuccess: onAligned,
  });

  function move(index: number, to: Point): void {
    setCorners((all) =>
      all.map((c, i) =>
        i === index ? [clamp(to[0], page.width_px), clamp(to[1], page.height_px)] : c,
      ),
    );
    align.reset();
  }

  function pagePoint(event: PointerEvent<SVGElement>): Point | null {
    const matrix = svg.current?.getScreenCTM();
    if (!matrix) {
      return null;
    }
    const p = new DOMPoint(event.clientX, event.clientY).matrixTransform(matrix.inverse());
    return [p.x, p.y];
  }

  function onKeyDown(event: KeyboardEvent<HTMLElement>): void {
    const n = Number(event.key);
    if (n >= 1 && n <= 4) {
      setActive(n - 1);
      event.preventDefault();
      return;
    }
    const by = event.shiftKey ? step * 10 : step;
    const delta: Record<string, Point> = {
      ArrowLeft: [-by, 0],
      ArrowRight: [by, 0],
      ArrowUp: [0, -by],
      ArrowDown: [0, by],
    };
    const d = delta[event.key];
    const at = corners[active];
    if (d && at) {
      event.preventDefault();
      move(active, [at[0] + d[0], at[1] + d[1]]);
    } else if (event.key === "Enter") {
      if ((event.target as HTMLElement).closest("[data-cancel]")) {
        return; // the button does what it says
      }
      event.preventDefault();
      align.mutate();
    } else if (event.key === "Escape") {
      event.preventDefault();
      onCancel();
    }
  }

  return (
    <figure
      ref={surface}
      className="flex flex-col gap-3 outline-none"
      tabIndex={-1}
      onKeyDown={onKeyDown}
    >
      <h2 className="text-sm font-medium">
        <Text id="document.align" values={{ number: page.form_page ?? 0 }} />
      </h2>
      <p className="text-sm text-muted-foreground">
        <Text id="align.help" />
      </p>
      <div className="flex flex-wrap gap-2">
        {CORNERS.map((corner, i) => (
          <Button
            key={corner}
            variant={i === active ? "secondary" : "outline"}
            size="sm"
            aria-pressed={i === active}
            onClick={() => setActive(i)}
          >
            <Text
              id="align.corner"
              values={{
                corner,
                x: Math.round(corners[i]?.[0] ?? 0),
                y: Math.round(corners[i]?.[1] ?? 0),
              }}
            />
          </Button>
        ))}
      </div>
      <PageSvg
        url={url}
        error={null}
        width={page.width_px}
        height={page.height_px}
        label={text("align.pageAlt", { number: page.form_page ?? 0 })}
        svgRef={svg}
      >
        <polygon className="outline-page" points={corners.map(([x, y]) => `${x},${y}`).join(" ")} />
        {corners.map(([x, y], i) => (
          <circle
            // biome-ignore lint/suspicious/noArrayIndexKey: the four corners, in a fixed order
            key={i}
            className={i === active ? "corner active" : "corner"}
            cx={x}
            cy={y}
            r={radius}
            onPointerDown={(event) => {
              event.currentTarget.setPointerCapture?.(event.pointerId);
              dragging.current = true;
              setActive(i);
            }}
            onPointerMove={(event) => {
              const to = dragging.current && i === active ? pagePoint(event) : null;
              if (to !== null) {
                move(i, to);
              }
            }}
            onPointerUp={() => {
              dragging.current = false;
            }}
          />
        ))}
      </PageSvg>
      {align.isError ? (
        <Notice>
          <Text id={messageId(`align.error.${codeOf(align.error)}`, "align.error.other")} />
        </Notice>
      ) : null}
      <div className="flex gap-2">
        <Button disabled={align.isPending} onClick={() => align.mutate()}>
          <Text id="align.submit" />
        </Button>
        <Button variant="outline" data-cancel onClick={onCancel}>
          <Text id="align.cancel" />
        </Button>
      </div>
    </figure>
  );
}
