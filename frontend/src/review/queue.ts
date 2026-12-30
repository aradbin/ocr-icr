import { type ApiClient, ApiError, type Schemas } from "../api/client";

export type TaskKind = "key" | "adjudicate";
export type Task = Schemas["TaskOut"];
export type Detail = Schemas["TaskDetailOut"];

export interface Prepared {
  task: Task;
  detail: Detail;
  /** An object URL of the crop, loaded ahead (CSP: img-src blob:). */
  cropUrl: string;
  /** The same field on the identity card behind the form, if there is a picture of it. */
  cardUrl: string | null;
}

function revoke(item: Prepared): void {
  URL.revokeObjectURL(item.cropUrl);
  if (item.cardUrl !== null) {
    URL.revokeObjectURL(item.cardUrl);
  }
}

/** An operator may correct their own submitted key this long after (plan §5.11). */
export const UNDO_MS = 30_000;

const NEXT = {
  key: "/api/v1/review/tasks/next",
  adjudicate: "/api/v1/review/adjudications/next",
} as const;

/**
 * The tasks leased to this person, each with its detail and crop already loaded, so the next
 * field shows at once after a submit (pre-fetch, plan §5.14). The server keeps up to three leased.
 */
export class ReviewQueue {
  private items: Prepared[] = [];
  private listeners = new Set<() => void>();
  private refilling: Promise<void> | null = null;
  status: "idle" | "loading" | "ready" | "empty" | "error" = "idle";
  /** What this person did, per document and field, since the page opened. */
  private readonly outcomes = new Map<string, "done" | "skipped">();
  /** The last submitted key task, kept loaded for the 30-second undo (plan §5.11). */
  private recent: { item: Prepared; at: number } | null = null;
  error: unknown = null;

  constructor(
    private readonly api: ApiClient,
    readonly kind: TaskKind,
    private readonly now: () => number = () => Date.now(),
  ) {}

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  current = (): Prepared | null => this.items[0] ?? null;

  get length(): number {
    return this.items.length;
  }

  private changed(): void {
    for (const listener of this.listeners) {
      listener();
    }
  }

  /** Lease up to three, and load what isn't loaded yet; one refill at a time. */
  refill(): Promise<void> {
    this.refilling ??= this.load().finally(() => {
      this.refilling = null;
    });
    return this.refilling;
  }

  private async load(): Promise<void> {
    if (this.items.length === 0) {
      this.status = "loading";
      this.changed();
    }
    try {
      const { data, error, response } = await this.api.POST(NEXT[this.kind]);
      if (data === undefined) {
        throw ApiError.from(response, error);
      }
      const held = new Set(data.map((t) => t.id));
      for (const gone of this.items.filter((p) => !held.has(p.task.id))) {
        this.drop(gone.task.id); // lease lost
      }
      for (const task of data) {
        if (!this.items.some((p) => p.task.id === task.id)) {
          const prepared = await this.prepare(task);
          if (prepared !== null) {
            this.items.push(prepared);
          }
        }
      }
      this.status = this.items.length > 0 ? "ready" : "empty";
      this.error = null;
    } catch (caught) {
      this.status = this.items.length > 0 ? "ready" : "error";
      this.error = caught;
    }
    this.changed();
  }

  private async prepare(task: Task): Promise<Prepared | null> {
    const path = { params: { path: { task_id: task.id } } };
    const detail = await this.api.GET("/api/v1/review/tasks/{task_id}", path);
    if (detail.data === undefined) {
      return null; // lease lost meanwhile; the next refill sorts it out
    }
    const crop = await this.api.GET("/api/v1/review/tasks/{task_id}/crop", {
      ...path,
      parseAs: "blob",
    });
    if (!(crop.data instanceof Blob)) {
      return null;
    }
    let cardUrl: string | null = null;
    if (detail.data.card?.image) {
      const card = await this.api.GET("/api/v1/review/tasks/{task_id}/card", {
        ...path,
        parseAs: "blob",
      });
      if (!(card.data instanceof Blob)) {
        return null; // never the card's value without its picture
      }
      cardUrl = URL.createObjectURL(card.data);
    }
    return { task, detail: detail.data, cropUrl: URL.createObjectURL(crop.data), cardUrl };
  }

  /** The current task is finished (or lost): show the next, and top up behind it. A submitted
   * key task is kept for the undo window. */
  advance(taskId: string, outcome?: "done" | "skipped"): void {
    const done = this.items.find((p) => p.task.id === taskId);
    if (outcome !== undefined && done !== undefined) {
      this.outcomes.set(`${done.task.document_id}:${done.task.field_name}`, outcome);
    }
    if (outcome === "done" && done !== undefined && this.kind === "key") {
      this.forget();
      this.recent = { item: done, at: this.now() };
      this.items = this.items.filter((p) => p !== done);
    } else {
      this.drop(taskId);
    }
    this.status = this.items.length > 0 ? "ready" : "loading";
    this.changed();
    void this.refill();
  }

  private drop(taskId: string): void {
    const gone = this.items.find((p) => p.task.id === taskId);
    if (gone) {
      revoke(gone);
      this.items = this.items.filter((p) => p !== gone);
    }
  }

  outcomeOf(documentId: string, field: string): "done" | "skipped" | undefined {
    return this.outcomes.get(`${documentId}:${field}`);
  }

  /** The last submitted field, if it can still be corrected. */
  undoable(): Prepared | null {
    if (this.recent === null || this.now() - this.recent.at > UNDO_MS) {
      return null;
    }
    return this.recent.item;
  }

  private forget(): void {
    if (this.recent !== null) {
      revoke(this.recent.item);
      this.recent = null;
    }
  }

  dispose(): void {
    this.forget();
    for (const item of this.items) {
      revoke(item);
    }
    this.items = [];
    this.listeners.clear();
  }
}
