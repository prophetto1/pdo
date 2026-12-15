/** Closed private errors. Never retain a rejected value, SQL or upstream cause. */
export const LIA_TASK_ERROR_STATUS = {
  credential_revoked: 401,
  write_forbidden: 403,
  credential_kind_unsupported: 403,
  resource_not_found: 404,
  invalid_status: 409,
  invalid_assignee: 409,
  idempotency_conflict: 409,
  command_result_expired: 409,
  invalid_request: 422,
  task_domain_unavailable: 503,
  command_busy: 503,
  command_outcome_unknown: 504,
  task_domain_timeout: 504,
  task_internal_error: 500,
} as const;

export type LiaTaskErrorCode = keyof typeof LIA_TASK_ERROR_STATUS;
export type LiaTaskMutationOutcome =
  "not_started" | "rolled_back" | "committed" | "unknown";

export class LiaTaskFailure extends Error {
  readonly status: number;
  constructor(
    readonly code: LiaTaskErrorCode,
    readonly outcome: LiaTaskMutationOutcome = "not_started",
    readonly taskId?: string,
  ) {
    super(code);
    this.name = "LiaTaskFailure";
    this.status = LIA_TASK_ERROR_STATUS[code];
  }

  /** Transport adapters use this closed shape, never Error serialization. */
  toJSON() {
    return {
      code: this.code,
      mutation_outcome: this.outcome,
      ...(this.code === "command_result_expired"
        ? { task_id: this.taskId }
        : {}),
    };
  }
}
