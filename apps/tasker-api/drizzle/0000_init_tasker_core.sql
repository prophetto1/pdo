CREATE TABLE "tasker"."activity" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"task_id" uuid NOT NULL,
	"type" text NOT NULL,
	"user_id" uuid,
	"content" text,
	"event_data" jsonb,
	"external_user_name" text,
	"external_user_avatar" text,
	"external_source" text,
	"external_url" text,
	"created_at" timestamp with time zone DEFAULT now() NOT NULL,
	"updated_at" timestamp with time zone DEFAULT now() NOT NULL,
	CONSTRAINT "tasker_activity_external_unique" UNIQUE("task_id","external_source","external_url")
);
--> statement-breakpoint
CREATE TABLE "tasker"."column" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"project_id" uuid NOT NULL,
	"name" text NOT NULL,
	"slug" text NOT NULL,
	"position" integer DEFAULT 0 NOT NULL,
	"icon" text,
	"color" text,
	"is_final" boolean DEFAULT false NOT NULL,
	"created_at" timestamp with time zone DEFAULT now() NOT NULL,
	"updated_at" timestamp with time zone DEFAULT now() NOT NULL,
	CONSTRAINT "tasker_column_project_slug_unique" UNIQUE("project_id","slug")
);
--> statement-breakpoint
CREATE TABLE "tasker"."comment" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"task_id" uuid NOT NULL,
	"user_id" uuid NOT NULL,
	"content" text NOT NULL,
	"created_at" timestamp with time zone DEFAULT now() NOT NULL,
	"updated_at" timestamp with time zone DEFAULT now() NOT NULL
);
--> statement-breakpoint
CREATE TABLE "tasker"."external_link" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"task_id" uuid NOT NULL,
	"integration_id" text,
	"resource_type" text NOT NULL,
	"external_id" text NOT NULL,
	"url" text NOT NULL,
	"title" text,
	"metadata" jsonb,
	"created_at" timestamp with time zone DEFAULT now() NOT NULL,
	"updated_at" timestamp with time zone DEFAULT now() NOT NULL
);
--> statement-breakpoint
CREATE TABLE "tasker"."label" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"project_id" uuid NOT NULL,
	"task_id" uuid,
	"name" text NOT NULL,
	"color" text NOT NULL,
	"created_at" timestamp with time zone DEFAULT now() NOT NULL,
	"updated_at" timestamp with time zone DEFAULT now() NOT NULL,
	CONSTRAINT "tasker_label_task_name_unique" UNIQUE("task_id","name")
);
--> statement-breakpoint
CREATE TABLE "tasker"."service_sessions" (
	"session_token_hash" text PRIMARY KEY NOT NULL,
	"user_id" uuid NOT NULL,
	"organization_id" uuid NOT NULL,
	"organization_public_id" varchar(80) NOT NULL,
	"project_id" uuid NOT NULL,
	"project_public_id" varchar(80) NOT NULL,
	"membership_role" varchar(32) NOT NULL,
	"expires_at" timestamp with time zone NOT NULL,
	"created_at" timestamp with time zone DEFAULT now() NOT NULL
);
--> statement-breakpoint
CREATE TABLE "tasker"."task_relation" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"source_task_id" uuid NOT NULL,
	"target_task_id" uuid NOT NULL,
	"relation_type" text NOT NULL,
	"created_at" timestamp with time zone DEFAULT now() NOT NULL,
	CONSTRAINT "tasker_relation_pair_type_unique" UNIQUE("source_task_id","target_task_id","relation_type")
);
--> statement-breakpoint
CREATE TABLE "tasker"."task" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"project_id" uuid NOT NULL,
	"position" integer DEFAULT 0,
	"number" integer DEFAULT 1,
	"assignee_id" uuid,
	"title" text NOT NULL,
	"description" text,
	"status" text DEFAULT 'to-do' NOT NULL,
	"column_id" uuid,
	"priority" text DEFAULT 'no-priority',
	"start_date" timestamp with time zone,
	"due_date" timestamp with time zone,
	"created_at" timestamp with time zone DEFAULT now() NOT NULL,
	"updated_at" timestamp with time zone DEFAULT now() NOT NULL,
	CONSTRAINT "tasker_task_project_number_unique" UNIQUE("project_id","number")
);
--> statement-breakpoint
ALTER TABLE "tasker"."activity" ADD CONSTRAINT "activity_task_id_task_id_fk" FOREIGN KEY ("task_id") REFERENCES "tasker"."task"("id") ON DELETE cascade ON UPDATE cascade;--> statement-breakpoint
ALTER TABLE "tasker"."activity" ADD CONSTRAINT "activity_user_id_users_id_fk" FOREIGN KEY ("user_id") REFERENCES "public"."users"("id") ON DELETE set null ON UPDATE cascade;--> statement-breakpoint
ALTER TABLE "tasker"."column" ADD CONSTRAINT "column_project_id_projects_id_fk" FOREIGN KEY ("project_id") REFERENCES "public"."projects"("id") ON DELETE cascade ON UPDATE cascade;--> statement-breakpoint
ALTER TABLE "tasker"."comment" ADD CONSTRAINT "comment_task_id_task_id_fk" FOREIGN KEY ("task_id") REFERENCES "tasker"."task"("id") ON DELETE cascade ON UPDATE cascade;--> statement-breakpoint
ALTER TABLE "tasker"."comment" ADD CONSTRAINT "comment_user_id_users_id_fk" FOREIGN KEY ("user_id") REFERENCES "public"."users"("id") ON DELETE restrict ON UPDATE cascade;--> statement-breakpoint
ALTER TABLE "tasker"."external_link" ADD CONSTRAINT "external_link_task_id_task_id_fk" FOREIGN KEY ("task_id") REFERENCES "tasker"."task"("id") ON DELETE cascade ON UPDATE cascade;--> statement-breakpoint
ALTER TABLE "tasker"."label" ADD CONSTRAINT "label_project_id_projects_id_fk" FOREIGN KEY ("project_id") REFERENCES "public"."projects"("id") ON DELETE cascade ON UPDATE cascade;--> statement-breakpoint
ALTER TABLE "tasker"."label" ADD CONSTRAINT "label_task_id_task_id_fk" FOREIGN KEY ("task_id") REFERENCES "tasker"."task"("id") ON DELETE cascade ON UPDATE cascade;--> statement-breakpoint
ALTER TABLE "tasker"."service_sessions" ADD CONSTRAINT "service_sessions_user_id_users_id_fk" FOREIGN KEY ("user_id") REFERENCES "public"."users"("id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "tasker"."service_sessions" ADD CONSTRAINT "service_sessions_organization_id_organizations_id_fk" FOREIGN KEY ("organization_id") REFERENCES "public"."organizations"("id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "tasker"."service_sessions" ADD CONSTRAINT "service_sessions_project_id_projects_id_fk" FOREIGN KEY ("project_id") REFERENCES "public"."projects"("id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "tasker"."task_relation" ADD CONSTRAINT "task_relation_source_task_id_task_id_fk" FOREIGN KEY ("source_task_id") REFERENCES "tasker"."task"("id") ON DELETE cascade ON UPDATE cascade;--> statement-breakpoint
ALTER TABLE "tasker"."task_relation" ADD CONSTRAINT "task_relation_target_task_id_task_id_fk" FOREIGN KEY ("target_task_id") REFERENCES "tasker"."task"("id") ON DELETE cascade ON UPDATE cascade;--> statement-breakpoint
ALTER TABLE "tasker"."task" ADD CONSTRAINT "task_project_id_projects_id_fk" FOREIGN KEY ("project_id") REFERENCES "public"."projects"("id") ON DELETE cascade ON UPDATE cascade;--> statement-breakpoint
ALTER TABLE "tasker"."task" ADD CONSTRAINT "task_assignee_id_users_id_fk" FOREIGN KEY ("assignee_id") REFERENCES "public"."users"("id") ON DELETE set null ON UPDATE cascade;--> statement-breakpoint
ALTER TABLE "tasker"."task" ADD CONSTRAINT "task_column_id_column_id_fk" FOREIGN KEY ("column_id") REFERENCES "tasker"."column"("id") ON DELETE set null ON UPDATE cascade;--> statement-breakpoint
CREATE INDEX "tasker_activity_task_idx" ON "tasker"."activity" USING btree ("task_id");--> statement-breakpoint
CREATE INDEX "tasker_activity_user_idx" ON "tasker"."activity" USING btree ("user_id");--> statement-breakpoint
CREATE INDEX "tasker_column_project_idx" ON "tasker"."column" USING btree ("project_id");--> statement-breakpoint
CREATE INDEX "tasker_comment_task_idx" ON "tasker"."comment" USING btree ("task_id");--> statement-breakpoint
CREATE INDEX "tasker_comment_user_idx" ON "tasker"."comment" USING btree ("user_id");--> statement-breakpoint
CREATE INDEX "tasker_external_link_task_idx" ON "tasker"."external_link" USING btree ("task_id");--> statement-breakpoint
CREATE INDEX "tasker_external_link_external_id_idx" ON "tasker"."external_link" USING btree ("external_id");--> statement-breakpoint
CREATE INDEX "tasker_label_project_idx" ON "tasker"."label" USING btree ("project_id");--> statement-breakpoint
CREATE INDEX "tasker_label_task_idx" ON "tasker"."label" USING btree ("task_id");--> statement-breakpoint
CREATE UNIQUE INDEX "tasker_label_project_name_unique" ON "tasker"."label" USING btree ("project_id","name") WHERE "tasker"."label"."task_id" is null;--> statement-breakpoint
CREATE INDEX "tasker_service_sessions_project_idx" ON "tasker"."service_sessions" USING btree ("project_id");--> statement-breakpoint
CREATE INDEX "tasker_service_sessions_user_idx" ON "tasker"."service_sessions" USING btree ("user_id");--> statement-breakpoint
CREATE INDEX "tasker_service_sessions_expires_idx" ON "tasker"."service_sessions" USING btree ("expires_at");--> statement-breakpoint
CREATE INDEX "tasker_relation_source_idx" ON "tasker"."task_relation" USING btree ("source_task_id");--> statement-breakpoint
CREATE INDEX "tasker_relation_target_idx" ON "tasker"."task_relation" USING btree ("target_task_id");--> statement-breakpoint
CREATE INDEX "tasker_task_project_idx" ON "tasker"."task" USING btree ("project_id");--> statement-breakpoint
CREATE INDEX "tasker_task_due_date_idx" ON "tasker"."task" USING btree ("due_date");--> statement-breakpoint
CREATE INDEX "tasker_task_assignee_idx" ON "tasker"."task" USING btree ("assignee_id");--> statement-breakpoint
CREATE INDEX "tasker_task_column_idx" ON "tasker"."task" USING btree ("column_id");
