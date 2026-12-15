/** Real SDK exporters with a bounded, asynchronous inherited-stdout destination. */
import type { Attributes } from "@opentelemetry/api";
import type { Resource } from "@opentelemetry/resources";
import {
  AggregationTemporality,
  DataPointType,
  type PushMetricExporter,
  type ResourceMetrics,
} from "@opentelemetry/sdk-metrics";
import type { ReadableSpan, SpanExporter } from "@opentelemetry/sdk-trace-base";
import { write as writeFd } from "node:fs";

import { LIA_TASK_ERROR_STATUS } from "./lia-task-failure.js";

export const TASK_TELEMETRY_SCOPE = "lia.tasks.native";
export const TASK_OPERATION_IDS = new Set([
  "lia_tasks_read_board_v1", "lia_tasks_read_task_v1", "lia_tasks_create_task_v1",
  "lia_tasks_patch_task_v1", "lia_tasks_read_activity_v1", "lia_tasks_read_command_v1",
]);
export const TASK_HISTOGRAM_BUCKETS = Object.freeze([
  1, 5, 10, 25, 50, 100, 250, 500, 1000, 2000, 6000, 10000,
]);
const SPANS = new Set(["lia.tasks.authority.check", "lia.tasks.command.transaction"]);
const INSTRUMENTS = new Set([
  "lia.tasks.authority.denied", "lia.tasks.commands", "lia.tasks.lock_wait.duration_ms",
]);
const RESULTS = new Set([
  "success", "failed", "committed", "replayed", "conflict", "expired", "unknown",
  "rolled_back", "not_started", "busy", "denied", "cancelled",
]);
export const ACTOR_DENIALS = new Set(["resource_not_found", "credential_revoked", "write_forbidden"]);
const PREFIX = "/api/o/{organization_public_id}/projects/{project_id}/tasks";
const ROUTES = new Set(["", "/board", "/{task_id}", "/{task_id}/activity", "/commands/{command_id}"]
  .map((suffix) => PREFIX + suffix));
const VALUES: Readonly<Record<string, ReadonlySet<string>>> = {
  "lia.operation_id": TASK_OPERATION_IDS, "lia.result": RESULTS, "lia.reason": ACTOR_DENIALS,
  "error.type": new Set(Object.keys(LIA_TASK_ERROR_STATUS)),
  "lia.access": new Set(["read", "write"]), "lia.principal_kind": new Set(["user"]),
  "lia.credential_kind": new Set(["user_session", "user_api_key"]),
  "http.request.method": new Set(["GET", "POST", "PATCH"]), "http.route": ROUTES,
};

export function safeTaskAttributes(attributes: Attributes, metrics = false): Attributes {
  const result: Attributes = {};
  for (const [key, value] of Object.entries(attributes)) {
    if (metrics && !["lia.operation_id", "lia.result", "lia.reason"].includes(key)) continue;
    if (typeof value === "string" && VALUES[key]?.has(value)) result[key] = value;
    else if (!metrics && key === "http.response.status_code" && typeof value === "number"
      && Number.isInteger(value) && value >= 100 && value <= 599) result[key] = value;
    else if (!metrics && key === "lia.replayed" && typeof value === "boolean") result[key] = value;
  }
  return result;
}

function safeResource(resource: Resource) {
  const host = resource.attributes["service.namespace"] === "pdo" ? "pdo" : "lia";
  const result: Attributes = { "service.namespace": host };
  const name = resource.attributes["service.name"];
  if (name === `${host}-native-task-engine`) result["service.name"] = name;
  const lane = resource.attributes["lia.deployment_lane"];
  if (typeof lane === "string" && /^[a-z0-9][a-z0-9-]{0,62}$/.test(lane))
    result["lia.deployment_lane"] = lane;
  return result;
}

export function projectTaskSpans(spans: ReadableSpan[]) {
  if (spans.length > 32) return undefined;
  const rows = spans.filter((span) => SPANS.has(span.name)
    && span.instrumentationScope.name === TASK_TELEMETRY_SCOPE).map((span) => ({
    name: span.name, resource: safeResource(span.resource),
    attributes: safeTaskAttributes(span.attributes),
    trace_id: span.spanContext().traceId, span_id: span.spanContext().spanId,
    parent_span_id: span.parentSpanContext?.spanId ?? null,
    duration_ms: span.duration[0] * 1000 + span.duration[1] / 1e6,
  }));
  return rows.length ? { type: "lia.tasks.spans", spans: rows } : undefined;
}

const positive = (value: unknown): value is number =>
  typeof value === "number" && Number.isFinite(value) && value >= 0;

export function projectTaskMetrics(data: ResourceMetrics) {
  const rows: Array<Record<string, unknown>> = [];
  for (const scope of data.scopeMetrics) {
    if (scope.scope.name !== TASK_TELEMETRY_SCOPE) continue;
    for (const metric of scope.metrics) {
      if (!INSTRUMENTS.has(metric.descriptor.name)
        || metric.aggregationTemporality !== AggregationTemporality.DELTA) continue;
      for (const point of metric.dataPoints) {
        if (rows.length >= 256) return undefined;
        const row: Record<string, unknown> = {
          name: metric.descriptor.name, resource: safeResource(data.resource),
          attributes: safeTaskAttributes(point.attributes, true), temporality: "delta",
        };
        if (metric.dataPointType === DataPointType.SUM && positive(point.value)) row.value = point.value;
        else if (metric.dataPointType === DataPointType.HISTOGRAM && typeof point.value === "object"
          && "buckets" in point.value) {
          const histogram = point.value;
          if (!positive(histogram.count) || !positive(histogram.sum)
            || histogram.buckets.counts.length !== TASK_HISTOGRAM_BUCKETS.length + 1
            || histogram.buckets.boundaries.length !== TASK_HISTOGRAM_BUCKETS.length
            || !histogram.buckets.boundaries.every((v, i) => v === TASK_HISTOGRAM_BUCKETS[i])
            || !histogram.buckets.counts.every(positive)) continue;
          Object.assign(row, { count: histogram.count, sum: histogram.sum,
            bounds: [...TASK_HISTOGRAM_BUCKETS], buckets: [...histogram.buckets.counts] });
        } else continue;
        // No exemplars, raw scope objects, descriptions, errors or exception events.
        rows.push(row);
      }
    }
  }
  return rows.length ? { type: "lia.tasks.metrics", points: rows } : undefined;
}

export type TaskDiagnosticWriter = (
  fd: number, data: Buffer, done: (error: Error | null, written: number) => void,
) => void;
type Job = {
  data: Buffer; resolve: (accepted: boolean) => void; done: boolean;
  deadline?: number; timer?: ReturnType<typeof setTimeout>;
};

export class TaskDiagnosticSink {
  readonly #write: TaskDiagnosticWriter;
  readonly #timeout: number;
  #queue: Job[] = [];
  #active?: Job;
  #bytes = 0;
  #retired = false;
  #history: Array<{ at: number; bytes: number }> = [];

  constructor(options: { write?: TaskDiagnosticWriter; writeTimeoutMs?: number } = {}) {
    this.#write = options.write ?? ((fd, data, done) => {
      writeFd(fd, data, 0, data.length, null, (error, written) => done(error, written));
    });
    this.#timeout = options.writeTimeoutMs ?? 1000;
  }
  get retired() { return this.#retired; }
  get writeInFlight() { return this.#active !== undefined; }
  get pendingJobs() { return this.#queue.length + Number(this.#active !== undefined); }
  get pendingBytes() { return this.#bytes; }

  submit(record: unknown): Promise<boolean> {
    let data: Buffer;
    try { data = Buffer.from(JSON.stringify(record) + "\n"); }
    catch { return Promise.resolve(false); }
    if (this.#retired || data.length > 65536 || this.pendingJobs >= 4
      || this.#bytes + data.length > 262144) return Promise.resolve(false);
    return new Promise((resolve) => {
      this.#bytes += data.length;
      this.#queue.push({ data, resolve, done: false });
      this.#pump();
    });
  }

  #settle(job: Job, accepted: boolean) {
    if (job.done) return;
    job.done = true;
    job.resolve(accepted);
  }

  #pump() {
    while (!this.#retired && !this.#active && this.#queue.length) {
      const job = this.#queue.shift()!;
      const now = performance.now();
      this.#history = this.#history.filter((entry) => entry.at > now - 1000);
      if (this.#history.length >= 4
        || this.#history.reduce((total, entry) => total + entry.bytes, 0) + job.data.length > 262144) {
        this.#bytes -= job.data.length;
        this.#settle(job, false);
        continue;
      }
      this.#history.push({ at: now, bytes: job.data.length });
      this.#active = job;
      job.deadline = now + this.#timeout;
      job.timer = setTimeout(() => this.retire(), this.#timeout);
      const completed = (error: Error | null, written: number) => {
        if (this.#active !== job) return; // duplicate/late callbacks cannot own a new job.
        clearTimeout(job.timer);
        if (error || written !== job.data.length || performance.now() >= job.deadline!) this.retire();
        this.#settle(job, !this.#retired);
        this.#active = undefined;
        this.#bytes -= job.data.length;
        this.#pump();
      };
      try {
        // An accidental returned rejection is consumed; only the OS callback releases the slot.
        void Promise.resolve(this.#write(1, job.data, completed)).catch(() => undefined);
      }
      catch { completed(new Error("Native diagnostic write failed"), 0); }
    }
  }

  retire() {
    this.#retired = true;
    for (const job of this.#queue) {
      this.#bytes -= job.data.length;
      this.#settle(job, false);
    }
    this.#queue = [];
    if (this.#active) {
      clearTimeout(this.#active.timer);
      this.#settle(this.#active, false);
      // Keep the active identity/Buffer until the actual OS callback; never write twice.
    }
  }
}

type ExportCallback = Parameters<SpanExporter["export"]>[1];
const result = (callback: ExportCallback, accepted: boolean) => {
  try { void Promise.resolve(callback({ code: accepted ? 0 : 1 })).catch(() => undefined); }
  catch { /* best effort observer */ }
};

export class TaskDiagnosticSpanExporter implements SpanExporter {
  constructor(readonly sink: TaskDiagnosticSink,
    readonly release: (spans: ReadableSpan[]) => void = () => {}) {}
  export(spans: ReadableSpan[], callback: ExportCallback): void {
    const complete = (accepted: boolean) => {
      try { void Promise.resolve(this.release(spans)).catch(() => undefined); }
      catch { /* no telemetry error graph */ }
      result(callback, accepted);
    };
    try {
      const record = projectTaskSpans(spans);
      if (!record) { complete(spans.length === 0); return; }
      void this.sink.submit(record).then(complete, () => complete(false));
    } catch { complete(false); }
  }
  async shutdown(): Promise<void> { /* joint owner retires shared sink */ }
}

export class TaskDiagnosticMetricExporter implements PushMetricExporter {
  constructor(readonly sink: TaskDiagnosticSink) {}
  selectAggregationTemporality() { return AggregationTemporality.DELTA; }
  export(data: ResourceMetrics, callback: ExportCallback): void {
    try {
      const record = projectTaskMetrics(data);
      if (!record) { result(callback, data.scopeMetrics.length === 0); return; }
      void this.sink.submit(record).then((accepted) => result(callback, accepted), () => result(callback, false));
    } catch { result(callback, false); }
  }
  async forceFlush(): Promise<void> { /* sink tickets are completed by export callbacks */ }
  async shutdown(): Promise<void> { /* joint owner retires shared sink */ }
}
