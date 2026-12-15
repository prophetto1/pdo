SET LOCAL lock_timeout = '5s';
--> statement-breakpoint
ALTER TABLE "tasker"."task" ADD CONSTRAINT "tasker_task_id_project_unique" UNIQUE("id","project_id");
--> statement-breakpoint
CREATE TABLE "tasker"."notification" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"project_id" uuid NOT NULL,
	"user_id" uuid NOT NULL,
	"task_id" uuid,
	"type" text NOT NULL,
	"title" text,
	"content" text,
	"event_data" jsonb,
	"is_read" boolean DEFAULT false NOT NULL,
	"dedupe_key" text,
	"created_at" timestamp with time zone DEFAULT now() NOT NULL,
	"updated_at" timestamp with time zone DEFAULT now() NOT NULL,
	CONSTRAINT "tasker_notification_type_check" CHECK ("type" IN ('task_created','task_status_changed','task_assignee_changed','task_mention','task_moved','due_date_reminder','task_overdue'))
);
--> statement-breakpoint
ALTER TABLE "tasker"."notification" ADD CONSTRAINT "notification_project_id_projects_id_fk" FOREIGN KEY ("project_id") REFERENCES "public"."projects"("id") ON DELETE cascade ON UPDATE cascade;
--> statement-breakpoint
ALTER TABLE "tasker"."notification" ADD CONSTRAINT "notification_user_id_users_id_fk" FOREIGN KEY ("user_id") REFERENCES "public"."users"("id") ON DELETE cascade ON UPDATE cascade;
--> statement-breakpoint
ALTER TABLE "tasker"."notification" ADD CONSTRAINT "notification_task_id_task_id_fk" FOREIGN KEY ("task_id") REFERENCES "tasker"."task"("id") ON DELETE set null ON UPDATE cascade;
--> statement-breakpoint
ALTER TABLE "tasker"."notification" ADD CONSTRAINT "tasker_notification_task_project_fk" FOREIGN KEY ("task_id","project_id") REFERENCES "tasker"."task"("id","project_id") ON DELETE NO ACTION ON UPDATE NO ACTION DEFERRABLE INITIALLY DEFERRED;
--> statement-breakpoint
CREATE INDEX "tasker_notification_recipient_feed_idx" ON "tasker"."notification" USING btree ("user_id","project_id","created_at" DESC NULLS LAST);
--> statement-breakpoint
CREATE INDEX "tasker_notification_recipient_unread_idx" ON "tasker"."notification" USING btree ("user_id","project_id","created_at" DESC NULLS LAST) WHERE "is_read" = false;
--> statement-breakpoint
CREATE INDEX "tasker_notification_task_idx" ON "tasker"."notification" USING btree ("task_id");
--> statement-breakpoint
CREATE UNIQUE INDEX "tasker_notification_dedupe_unique" ON "tasker"."notification" USING btree ("user_id","project_id","dedupe_key") WHERE "dedupe_key" is not null;
--> statement-breakpoint
CREATE TABLE "tasker"."task_move_manifest" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"root_task_id" uuid NOT NULL,
	"source_project_id" uuid NOT NULL,
	"destination_project_id" uuid NOT NULL,
	"actor_user_id" uuid NOT NULL,
	"before_state" jsonb NOT NULL,
	"after_state" jsonb NOT NULL,
	"status" text DEFAULT 'committed' NOT NULL,
	"created_at" timestamp with time zone DEFAULT now() NOT NULL,
	"reversed_at" timestamp with time zone,
	CONSTRAINT "tasker_task_move_manifest_status_check" CHECK ("status" IN ('committed','reversed'))
);
--> statement-breakpoint
CREATE INDEX "tasker_task_move_manifest_status_created_idx" ON "tasker"."task_move_manifest" USING btree ("status","created_at" DESC NULLS LAST);
