CREATE TABLE "tasker"."command_receipt" (
  "project_id" uuid NOT NULL,
  "actor_user_id" uuid NOT NULL,
  "command_id" uuid NOT NULL,
  "operation_id" text NOT NULL,
  "request_sha256" char(64) NOT NULL,
  "target_task_id" uuid NOT NULL,
  "credential_kind" text NOT NULL,
  "credential_id" uuid NOT NULL,
  "initial_request_id" uuid NOT NULL,
  "committed_at" timestamp(3) with time zone NOT NULL,
  "http_status" smallint NOT NULL,
  "response_json" jsonb,
  "response_expires_at" timestamp(3) with time zone NOT NULL,
  "activity_ids" uuid[] NOT NULL,
  "schema_version" integer NOT NULL,
  CONSTRAINT "command_receipt_pk" PRIMARY KEY ("project_id","actor_user_id","command_id"),
  CONSTRAINT "command_receipt_project_fk" FOREIGN KEY ("project_id") REFERENCES "public"."projects"("id") ON DELETE CASCADE,
  CONSTRAINT "command_receipt_operation_status_check" CHECK (
    ("operation_id" = 'lia_tasks_create_task_v1' AND "http_status" = 201) OR
    ("operation_id" = 'lia_tasks_patch_task_v1' AND "http_status" = 200)),
  CONSTRAINT "command_receipt_digest_check" CHECK ("request_sha256" ~ '^[0-9a-f]{64}$'),
  CONSTRAINT "command_receipt_credential_check" CHECK ("credential_kind" IN ('user_session','user_api_key')),
  CONSTRAINT "command_receipt_schema_check" CHECK ("schema_version" = 1),
  CONSTRAINT "command_receipt_response_check" CHECK ("response_json" IS NULL OR
    (jsonb_typeof("response_json") = 'object' AND
     "response_json"->>'id' IS NOT NULL AND "response_json"->>'id' = "target_task_id"::text)),
  CONSTRAINT "command_receipt_retention_check" CHECK ("response_expires_at" = "committed_at" + interval '168 hours')
);
--> statement-breakpoint
CREATE INDEX "command_receipt_response_expiry_idx" ON "tasker"."command_receipt" ("response_expires_at") WHERE "response_json" IS NOT NULL;
