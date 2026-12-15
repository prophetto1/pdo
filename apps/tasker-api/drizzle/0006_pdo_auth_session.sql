ALTER TABLE "tasker"."service_sessions"
  ADD COLUMN "pdo_auth_session_id" uuid
    REFERENCES "public"."auth_sessions" ("id") ON DELETE CASCADE;
