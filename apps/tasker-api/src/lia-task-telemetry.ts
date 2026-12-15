/** Private SDK providers. No global registration and no authority/transaction decisions. */
import {
  ROOT_CONTEXT, createNoopMeter, trace, SpanStatusCode,
  type Attributes, type Counter, type Histogram, type Span, type Tracer,
} from "@opentelemetry/api";
import { resourceFromAttributes } from "@opentelemetry/resources";
import {
  AggregationTemporality, AggregationType, MetricReader, MeterProvider,
  createAllowListAttributesProcessor, type PushMetricExporter, type ViewOptions,
} from "@opentelemetry/sdk-metrics";
import {
  AlwaysOnSampler, BasicTracerProvider, type ReadableSpan, type SpanExporter, type SpanProcessor,
} from "@opentelemetry/sdk-trace-base";

import { bindTaskAuthorityObservation, type TaskAuthorityHelper } from "./database/authority.js";
import { LiaTaskFailure, LIA_TASK_ERROR_STATUS, type LiaTaskErrorCode } from "./lia-task-failure.js";
import {
  ACTOR_DENIALS, TASK_HISTOGRAM_BUCKETS, TASK_OPERATION_IDS, TASK_TELEMETRY_SCOPE,
  TaskDiagnosticSink, TaskDiagnosticSpanExporter, TaskDiagnosticMetricExporter, safeTaskAttributes,
} from "./lia-task-telemetry-export.js";
import type { NativeTaskDiagnosticEvent } from "./observability.js";

const unavailable = () => new Error("Native task telemetry unavailable");
const quiet = (work: () => unknown) => {
  try { void Promise.resolve(work()).catch(() => undefined); } catch { /* observation only */ }
};

/** Real SDK SpanProcessor with bounded batching; failures never reach global diag. */
export class QuietTaskSpanProcessor implements SpanProcessor {
  #seen = new WeakSet<ReadableSpan>();
  #pending = new Map<string, ReadableSpan>();
  #queue: ReadableSpan[] = [];
  #active?: { spans: ReadableSpan[]; done: boolean; timer: ReturnType<typeof setTimeout> };
  #timer?: ReturnType<typeof setTimeout>;
  #scheduled = false;
  #admitting = true;
  #retired = false;
  #failed = false;
  #flush?: Promise<void>;
  #flushResolve?: () => void;
  #flushReject?: () => void;
  #close?: Promise<void>;
  constructor(readonly exporter: SpanExporter, readonly timeoutMs = 1000) {}
  get pending() { return this.#pending.size; }
  onStart(): void {}
  #key(span: ReadableSpan) { const c = span.spanContext(); return c.traceId + c.spanId; }
  onEnd(span: ReadableSpan): void {
    if (!this.#admitting || this.#retired || this.#seen.has(span)) return;
    try {
      this.#seen.add(span);
      if (this.#pending.size >= 256) return;
      const key = this.#key(span);
      if (this.#pending.has(key) || !(span.spanContext().traceFlags & 1)) return;
      this.#pending.set(key, span);
      this.#queue.push(span);
      this.#schedule();
    } catch { /* No SDK/request error logging or outcome replacement. */ }
  }
  #schedule() {
    if (this.#retired || this.#active) return;
    if (!this.#queue.length) { this.#finishFlush(); return; }
    if (this.#flush || this.#queue.length >= 32) {
      clearTimeout(this.#timer);
      this.#timer = undefined;
      if (this.#scheduled) return;
      this.#scheduled = true;
      queueMicrotask(() => { this.#scheduled = false; this.#pump(); });
    } else if (!this.#timer) {
      this.#timer = setTimeout(() => { this.#timer = undefined; this.#pump(); }, 1000);
      this.#timer.unref();
    }
  }
  #pump() {
    if (this.#retired || this.#active || !this.#queue.length) return;
    const spans = this.#queue.splice(0, 32);
    const deadline = performance.now() + this.timeoutMs;
    const active = { spans, done: false, timer: setTimeout(() => {
      if (active.done) return;
      this.#failed = true;
      this.retire(); // A late callback cannot create another physical exporter flight.
    }, this.timeoutMs) };
    this.#active = active;
    const complete = (accepted: boolean) => {
      if (active.done) return;
      if (performance.now() >= deadline) {
        this.#failed = true;
        this.retire();
        return;
      }
      active.done = true;
      clearTimeout(active.timer);
      for (const span of spans) this.#pending.delete(this.#key(span));
      if (!accepted) this.#failed = true;
      if (this.#active === active) this.#active = undefined;
      this.#schedule();
    };
    try {
      // Callback ownership is unchanged even for an accidentally async implementation.
      void Promise.resolve(this.exporter.export(spans, (result) => complete(result.code === 0)))
        .catch(() => undefined);
    }
    catch { complete(false); }
  }
  #finishFlush() {
    if (this.#pending.size || !this.#flush) return;
    const failed = this.#failed;
    this.#failed = false;
    const resolve = this.#flushResolve, reject = this.#flushReject;
    this.#flush = this.#flushResolve = this.#flushReject = undefined;
    if (failed) reject?.(); else resolve?.();
  }
  forceFlush(): Promise<void> {
    if (this.#flush) return this.#flush;
    if (!this.#pending.size) {
      const failed = this.#failed;
      this.#failed = false;
      return failed ? Promise.reject(unavailable()) : Promise.resolve();
    }
    const flush = new Promise<void>((resolve, reject) => {
      this.#flushResolve = resolve; this.#flushReject = () => reject(unavailable());
    });
    this.#flush = flush;
    // Lifecycle owners may attach later; always consume this rejection internally too.
    void flush.catch(() => undefined);
    this.#schedule();
    return flush;
  }
  closeAdmission() { this.#admitting = false; }
  retire() {
    this.#admitting = false;
    this.#retired = true;
    clearTimeout(this.#timer);
    if (this.#active) { clearTimeout(this.#active.timer); this.#active.done = true; }
    if (this.#pending.size) this.#failed = true;
    this.#active = undefined;
    this.#queue = [];
    this.#pending.clear();
    this.#finishFlush();
  }
  shutdown(): Promise<void> {
    if (this.#close) return this.#close;
    this.closeAdmission();
    this.#close = (async () => {
      try { await this.forceFlush(); } catch { /* real failed delivery, quietly consumed */ }
      finally {
        this.retire();
        try { await this.exporter.shutdown(); } catch { /* no global MultiSpanProcessor error */ }
      }
    })();
    return this.#close;
  }
}

/** Real SDK aggregation/collect, with one quiet bounded collection/export flight. */
export class QuietTaskMetricReader extends MetricReader {
  #interval?: ReturnType<typeof setInterval>;
  #closing = false;
  #retired = false;
  #close?: Promise<void>;
  #flight?: Promise<void>;
  #bounded?: Promise<void>;
  constructor(readonly exporter: PushMetricExporter, readonly timeoutMs = 1000) {
    super({ aggregationTemporalitySelector: () => AggregationTemporality.DELTA,
      cardinalitySelector: () => 64, aggregationSelector: () => ({ type: AggregationType.DROP }) });
  }
  protected onInitialized(): void {
    this.#interval = setInterval(() => { void this.#run().catch(() => undefined); }, 10000);
    this.#interval.unref();
  }
  override collect(options?: Parameters<MetricReader["collect"]>[0]) {
    if (this.#closing || this.#retired) return Promise.reject(unavailable());
    return super.collect(options);
  }
  #run(): Promise<void> {
    if (this.#retired) return Promise.reject(unavailable());
    if (this.#bounded) return this.#bounded;
    let timer: ReturnType<typeof setTimeout>;
    const end = performance.now() + this.timeoutMs;
    const work = (async () => {
      const result = await super.collect({ timeoutMillis: this.timeoutMs });
      if (this.#retired || performance.now() >= end || result.errors.length) throw unavailable();
      if (!result.resourceMetrics.scopeMetrics.length) return;
      await new Promise<void>((resolve, reject) => {
        try {
          void Promise.resolve(this.exporter.export(result.resourceMetrics, (value) => {
            if (this.#retired || performance.now() >= end) {
              this.retire();
              reject(unavailable());
            } else if (value.code === 0) resolve(); else reject(unavailable());
          })).catch(() => undefined);
        } catch { reject(unavailable()); }
      });
    })();
    this.#flight = work;
    const bounded = new Promise<void>((resolve, reject) => {
      timer = setTimeout(() => { this.retire(); reject(unavailable()); }, this.timeoutMs);
      void work.then(() => {
        if (this.#retired || performance.now() >= end) {
          this.retire();
          reject(unavailable());
        } else resolve();
      }, () => reject(unavailable()));
    }).finally(() => {
      clearTimeout(timer);
      if (!this.#retired) { this.#flight = undefined; this.#bounded = undefined; }
    });
    this.#bounded = bounded;
    void bounded.catch(() => undefined);
    return bounded;
  }
  protected onForceFlush(): Promise<void> { return this.#run(); }
  override forceFlush(): Promise<void> {
    if (this.#closing || this.#retired) return Promise.reject(unavailable());
    return this.#run(); // do not call a logging base lifecycle path after retirement.
  }
  retire() { this.#retired = true; clearInterval(this.#interval); }
  protected async onShutdown(): Promise<void> {
    clearInterval(this.#interval);
    try { if (!this.#retired) await this.#run(); } catch { /* actual FAILED/timeout */ }
    finally {
      this.retire();
      try { await this.exporter.shutdown(); } catch { /* sanitized close */ }
    }
  }
  override shutdown(): Promise<void> {
    if (this.#close) return this.#close;
    this.#closing = true;
    // Publish ownership before the base method can synchronously reach the exporter.
    this.#close = Promise.resolve().then(() => super.shutdown()).catch(() => undefined);
    return this.#close;
  }
}

export type NativeTaskObservationInput = Readonly<{
  operationId: string; access: "read" | "write";
  credentialKind: "user_session" | "user_api_key";
  traceparent: string | null; requestId?: string;
}>;
type Completion = Readonly<{ finish(result: "success" | "failed"): void }>;
const noCompletion: Completion = Object.freeze({ finish() {} });
const noRelease = () => {};

function parentContext(value: string | null) {
  const parts = typeof value === "string" && /^00-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})$/.exec(value);
  if (!parts || /^0+$/.test(parts[1]!) || /^0+$/.test(parts[2]!)) return ROOT_CONTEXT;
  return trace.setSpanContext(ROOT_CONTEXT, {
    traceId: parts[1]!, spanId: parts[2]!, traceFlags: Number.parseInt(parts[3]!, 16), isRemote: true,
  });
}

export class NativeTaskOperation {
  #active = true;
  #finished = false;
  #denied = false;
  #helpers = new Set<(cancelled: boolean, result?: "success" | "failed") => void>();
  #bindings = new Set<() => void>();
  constructor(readonly owner?: NativeTaskTelemetry, readonly input?: NativeTaskObservationInput,
    readonly span?: Span) {}
  get current() { return this.#active && !!this.owner?.current; }
  bind(transaction: object) {
    if (!this.current) return noRelease;
    try {
      const release = bindTaskAuthorityObservation(transaction, {
        isCurrent: () => this.current, begin: (kind) => this.helper(kind),
      });
      this.#bindings.add(release);
      return () => { quiet(release); this.#bindings.delete(release); };
    } catch { return noRelease; }
  }
  #observation(authority: boolean): Completion {
    if (!this.current || !this.owner || !this.input) return noCompletion;
    const owner = this.owner, input = this.input;
    const start = owner.now();
    let span: Span | undefined;
    try {
      if (authority) span = owner.tracer.startSpan("lia.tasks.authority.check", {
        attributes: safeTaskAttributes({ "lia.operation_id": input.operationId, "lia.access": input.access }),
      }, this.span ? trace.setSpan(ROOT_CONTEXT, this.span) : parentContext(input.traceparent));
    } catch { /* actual query still runs */ }
    let ended = false;
    const finish = (cancelled: boolean, result: "success" | "failed" = "failed") => {
      if (ended) return;
      ended = true;
      this.#helpers.delete(finish);
      quiet(() => {
        span?.setAttribute("lia.result", cancelled ? "cancelled" : result);
        span?.end();
      });
      if (!cancelled && this.current && start !== undefined) {
        const end = owner.now();
        if (end !== undefined) owner.lockDuration(input.operationId, result, Math.max(0, end - start));
      }
    };
    this.#helpers.add(finish);
    return { finish: (result) => { if (this.current) finish(false, result); } };
  }
  helper(_kind: TaskAuthorityHelper): Completion { return this.#observation(true); }
  wait(): Completion { return this.#observation(false); }
  actorDenied(code: string) {
    if (!this.current || this.#denied || !ACTOR_DENIALS.has(code) || !this.input) return;
    this.#denied = true;
    this.owner?.denied(this.input, code);
  }
  complete(status: number, replayed: boolean) {
    this.#finish(replayed ? "replayed" : "committed", undefined, status, replayed);
  }
  failure(error: unknown) {
    if (!(error instanceof LiaTaskFailure)) { this.#finish("failed"); return; }
    const expired = error.code === "command_result_expired" && error.outcome === "committed";
    const result = expired ? "replayed" : error.code === "idempotency_conflict" ? "conflict"
      : error.outcome;
    this.#finish(result, error.code, error.status, expired);
  }
  #finish(result: string, error?: LiaTaskErrorCode, status?: number, replayed = false) {
    if (!this.current || this.#finished || !this.input) return;
    this.#finished = true;
    quiet(() => {
      this.span?.setAttributes(safeTaskAttributes({ "lia.result": result, "error.type": error,
        "http.response.status_code": status, "lia.replayed": replayed }));
      if (error && !replayed) this.span?.setStatus({ code: SpanStatusCode.ERROR });
      this.span?.end();
    });
    if (this.input.access === "write" && ["committed", "replayed", "conflict", "unknown", "rolled_back"].includes(result))
      this.owner?.command(this.input, result);
    if (replayed) this.owner?.event({ event: "lia.tasks.command.replayed",
      operationId: this.input.operationId, ...this.owner.correlation(this.input), ...(error ? { code: error } : {}) });
  }
  retire() {
    if (!this.#active) return;
    this.#active = false;
    for (const finish of this.#helpers) quiet(() => finish(true));
    this.#helpers.clear();
    for (const release of this.#bindings) quiet(release);
    this.#bindings.clear();
    if (!this.#finished) quiet(() => { this.span?.setAttribute("lia.result", "cancelled"); this.span?.end(); });
    this.#finished = true;
    this.owner?.forget(this);
  }
}

export class NativeTaskTelemetryStartupError extends Error {
  constructor(readonly cleanup: Promise<void>) { super("Invalid native task telemetry configuration"); }
}

export class NativeTaskTelemetry {
  readonly sink: TaskDiagnosticSink;
  #processor?: QuietTaskSpanProcessor;
  #reader?: QuietTaskMetricReader;
  #tracerProvider?: BasicTracerProvider;
  #meterProvider?: MeterProvider;
  #tracer?: Tracer;
  #commands?: Counter;
  #denied?: Counter;
  #locks?: Histogram;
  #operations = new Set<NativeTaskOperation>();
  #closed = false;
  #close?: Promise<void>;
  readonly #clock: () => number;
  constructor(lane: string, options: { sink?: TaskDiagnosticSink; now?: () => number; host?: "lia" | "pdo" } = {}) {
    this.sink = options.sink ?? new TaskDiagnosticSink();
    this.#clock = options.now ?? (() => performance.now());
    try {
      if (!/^[a-z0-9][a-z0-9-]{0,62}$/.test(lane)) throw unavailable();
      const host = options.host ?? "lia";
      const resource = resourceFromAttributes({ "service.name": `${host}-native-task-engine`,
        "service.namespace": host, "lia.deployment_lane": lane });
      this.#processor = new QuietTaskSpanProcessor(new TaskDiagnosticSpanExporter(this.sink));
      this.#tracerProvider = new BasicTracerProvider({ resource, sampler: new AlwaysOnSampler(),
        spanProcessors: [this.#processor], meterProvider: { getMeter: () => createNoopMeter() },
        spanLimits: { attributeCountLimit: 24, attributeValueLengthLimit: 128, eventCountLimit: 0, linkCountLimit: 0 } });
      this.#tracer = this.#tracerProvider.getTracer(TASK_TELEMETRY_SCOPE);
      this.#reader = new QuietTaskMetricReader(new TaskDiagnosticMetricExporter(this.sink));
      const views: ViewOptions[] = ["lia.tasks.authority.denied", "lia.tasks.commands", "lia.tasks.lock_wait.duration_ms"]
        .map((name) => ({ meterName: TASK_TELEMETRY_SCOPE, instrumentName: name,
          attributesProcessors: [createAllowListAttributesProcessor(["lia.operation_id", "lia.result", "lia.reason"])],
          aggregationCardinalityLimit: 64,
          aggregation: name.endsWith("duration_ms")
            ? { type: AggregationType.EXPLICIT_BUCKET_HISTOGRAM, options: { boundaries: [...TASK_HISTOGRAM_BUCKETS], recordMinMax: false } }
            : { type: AggregationType.SUM } }));
      this.#meterProvider = new MeterProvider({ resource, readers: [this.#reader], views });
      const meter = this.#meterProvider.getMeter(TASK_TELEMETRY_SCOPE);
      this.#commands = meter.createCounter("lia.tasks.commands");
      this.#denied = meter.createCounter("lia.tasks.authority.denied");
      this.#locks = meter.createHistogram("lia.tasks.lock_wait.duration_ms", { unit: "ms" });
    } catch { throw new NativeTaskTelemetryStartupError(this.close()); }
  }
  get current() { return !this.#closed; }
  get pendingSpans() { return this.#processor?.pending ?? 0; }
  get tracer(): Tracer { if (!this.#tracer) throw unavailable(); return this.#tracer; }
  now() { try { const value = this.#clock(); return Number.isFinite(value) ? value : undefined; } catch { return undefined; } }
  transaction(input: NativeTaskObservationInput): NativeTaskOperation {
    if (!this.current || !TASK_OPERATION_IDS.has(input.operationId)) return new NativeTaskOperation();
    try {
      const captured = Object.freeze({ ...input });
      const span = this.tracer.startSpan("lia.tasks.command.transaction", { attributes: safeTaskAttributes({
        "lia.operation_id": captured.operationId, "lia.access": captured.access,
        "lia.principal_kind": "user", "lia.credential_kind": captured.credentialKind,
      }) }, parentContext(captured.traceparent));
      const operation = new NativeTaskOperation(this, captured, span);
      this.#operations.add(operation);
      return operation;
    } catch { return new NativeTaskOperation(); }
  }
  forget(operation: NativeTaskOperation) { this.#operations.delete(operation); }
  lockDuration(operationId: string, result: "success" | "failed", value: number) {
    if (this.current && TASK_OPERATION_IDS.has(operationId) && Number.isFinite(value) && value >= 0)
      quiet(() => this.#locks?.record(value, { "lia.operation_id": operationId, "lia.result": result }, ROOT_CONTEXT));
  }
  command(input: NativeTaskObservationInput, result: string) {
    if (this.current) quiet(() => this.#commands?.add(1, safeTaskAttributes({ "lia.operation_id": input.operationId, "lia.result": result }, true), ROOT_CONTEXT));
  }
  denied(input: NativeTaskObservationInput, reason: string) {
    if (!this.current || !ACTOR_DENIALS.has(reason)) return;
    quiet(() => this.#denied?.add(1, { "lia.operation_id": input.operationId, "lia.reason": reason }, ROOT_CONTEXT));
    this.event({ event: "lia.tasks.authority.denied", operationId: input.operationId,
      code: reason as LiaTaskErrorCode, ...this.correlation(input) });
  }
  correlation(input: Pick<NativeTaskObservationInput, "traceparent" | "requestId">) {
    const parent = trace.getSpanContext(parentContext(input.traceparent));
    return { ...(parent ? { traceId: parent.traceId, spanId: parent.spanId } : {}),
      ...(typeof input.requestId === "string" && /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(input.requestId)
        ? { requestId: input.requestId } : {}) };
  }
  event(event: NativeTaskDiagnosticEvent) {
    if (!this.current || !["lia.tasks.authority.denied", "lia.tasks.domain.failure", "lia.tasks.command.replayed"].includes(event.event)) return;
    quiet(() => {
      const record = { type: "lia.tasks.event", event: event.event,
        ...(event.operationId && TASK_OPERATION_IDS.has(event.operationId) ? { operation_id: event.operationId } : {}),
        ...(event.code && Object.hasOwn(LIA_TASK_ERROR_STATUS, event.code) ? { code: event.code } : {}),
        ...(event.traceId && /^[0-9a-f]{32}$/.test(event.traceId) ? { trace_id: event.traceId } : {}),
        ...(event.spanId && /^[0-9a-f]{16}$/.test(event.spanId) ? { span_id: event.spanId } : {}),
        ...(event.requestId && /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(event.requestId) ? { request_id: event.requestId } : {}) };
      return this.sink.submit(record);
    });
  }
  close(timeoutMs = 3000): Promise<void> {
    if (this.#close) return this.#close;
    this.#closed = true;
    this.#processor?.closeAdmission();
    for (const operation of this.#operations) operation.retire();
    let timer: ReturnType<typeof setTimeout>;
    const closes = Promise.allSettled([
      Promise.resolve().then(() => this.#tracerProvider ? this.#tracerProvider.shutdown() : this.#processor?.shutdown()),
      Promise.resolve().then(() => this.#meterProvider ? this.#meterProvider.shutdown() : this.#reader?.shutdown()),
    ]);
    this.#close = Promise.race([closes, new Promise<void>((resolve) => {
      timer = setTimeout(resolve, Math.min(3000, timeoutMs));
    })]).then(() => undefined).finally(() => {
      clearTimeout(timer);
      this.#processor?.retire();
      this.#reader?.retire();
      this.sink.retire();
    });
    return this.#close;
  }
}
