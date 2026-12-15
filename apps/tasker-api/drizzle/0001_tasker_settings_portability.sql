CREATE TABLE "tasker"."import_batch" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"project_id" uuid NOT NULL,
	"idempotency_key" varchar(200) NOT NULL,
	"document_sha256" varchar(64) NOT NULL,
	"actor_user_id" uuid NOT NULL,
	"status" varchar(32) DEFAULT 'completed' NOT NULL,
	"receipt" jsonb NOT NULL,
	"created_at" timestamp with time zone DEFAULT now() NOT NULL,
	"updated_at" timestamp with time zone DEFAULT now() NOT NULL,
	CONSTRAINT "tasker_import_batch_project_key_unique" UNIQUE("project_id","idempotency_key")
);
--> statement-breakpoint
CREATE TABLE "tasker"."project_settings" (
	"project_id" uuid PRIMARY KEY NOT NULL,
	"task_key" varchar(8) NOT NULL,
	"created_at" timestamp with time zone DEFAULT now() NOT NULL,
	"updated_at" timestamp with time zone DEFAULT now() NOT NULL
);
--> statement-breakpoint
ALTER TABLE "tasker"."import_batch" ADD CONSTRAINT "import_batch_project_id_projects_id_fk" FOREIGN KEY ("project_id") REFERENCES "public"."projects"("id") ON DELETE cascade ON UPDATE cascade;--> statement-breakpoint
ALTER TABLE "tasker"."import_batch" ADD CONSTRAINT "import_batch_actor_user_id_users_id_fk" FOREIGN KEY ("actor_user_id") REFERENCES "public"."users"("id") ON DELETE restrict ON UPDATE cascade;--> statement-breakpoint
ALTER TABLE "tasker"."project_settings" ADD CONSTRAINT "project_settings_project_id_projects_id_fk" FOREIGN KEY ("project_id") REFERENCES "public"."projects"("id") ON DELETE cascade ON UPDATE cascade;--> statement-breakpoint
CREATE INDEX "tasker_import_batch_project_idx" ON "tasker"."import_batch" USING btree ("project_id");--> statement-breakpoint
CREATE INDEX "tasker_import_batch_actor_idx" ON "tasker"."import_batch" USING btree ("actor_user_id");
