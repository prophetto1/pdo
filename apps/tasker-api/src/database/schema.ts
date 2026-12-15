import { sql } from "drizzle-orm";
import {
  boolean,
  char,
  check,
  foreignKey,
  index,
  integer,
  jsonb,
  pgSchema,
  pgTable,
  primaryKey,
  smallint,
  text,
  timestamp,
  unique,
  uniqueIndex,
  uuid,
  varchar,
} from "drizzle-orm/pg-core";

export const taskerSchema = pgSchema("tasker");

// These are references to Lia-owned authority tables. Tasker never migrates them.
export const liaUserTable = pgTable("users", {
  id: uuid("id").primaryKey(),
  emailNormalized: varchar("email_normalized", { length: 320 }).notNull(),
  displayName: varchar("display_name", { length: 200 }).notNull(),
});

// Lia owns this table and its Alembic migration. Tasker reads only the
// assignee's calendar preference when deciding which reminder stage is due.
export const liaUserTimePreferenceTable = pgTable("user_time_preferences", {
  userId: uuid("user_id")
    .primaryKey()
    .references(() => liaUserTable.id, { onDelete: "cascade" }),
  preferredTimezone: varchar("preferred_timezone", { length: 64 }),
  createdAt: timestamp("created_at", {
    mode: "date",
    withTimezone: true,
  }).notNull(),
  updatedAt: timestamp("updated_at", {
    mode: "date",
    withTimezone: true,
  }).notNull(),
});

export const liaOrganizationTable = pgTable("organizations", {
  id: uuid("id").primaryKey(),
  publicId: varchar("public_id", { length: 80 }).notNull(),
  status: varchar("status", { length: 32 }).notNull(),
});

export const liaOrganizationMembershipTable = pgTable(
  "organization_memberships",
  {
    id: uuid("id").primaryKey(),
    organizationId: uuid("organization_id").notNull(),
    userId: uuid("user_id").notNull(),
    role: varchar("role", { length: 40 }).notNull(),
    status: varchar("status", { length: 32 }).notNull(),
  },
);

export const liaProjectTable = pgTable("projects", {
  id: uuid("id").primaryKey(),
  organizationId: uuid("organization_id").notNull(),
  projectPublicId: varchar("project_public_id", { length: 80 }).notNull(),
  name: varchar("name", { length: 200 }).notNull(),
  description: text("description"),
  status: varchar("status", { length: 32 }).notNull(),
  createdAt: timestamp("created_at", {
    mode: "date",
    withTimezone: true,
  }).notNull(),
  updatedAt: timestamp("updated_at", {
    mode: "date",
    withTimezone: true,
  }).notNull(),
  archivedAt: timestamp("archived_at", {
    mode: "date",
    withTimezone: true,
  }),
});

export const liaProjectMembershipTable = pgTable("project_memberships", {
  id: uuid("id").primaryKey(),
  organizationId: uuid("organization_id").notNull(),
  projectId: uuid("project_id").notNull(),
  userId: uuid("user_id").notNull(),
  role: varchar("role", { length: 32 }).notNull(),
  status: varchar("status", { length: 32 }).notNull(),
});

export const serviceSessionTable = taskerSchema.table(
  "service_sessions",
  {
    sessionTokenHash: text("session_token_hash").primaryKey(),
    userId: uuid("user_id")
      .notNull()
      .references(() => liaUserTable.id, { onDelete: "cascade" }),
    organizationId: uuid("organization_id")
      .notNull()
      .references(() => liaOrganizationTable.id, { onDelete: "cascade" }),
    organizationPublicId: varchar("organization_public_id", {
      length: 80,
    }).notNull(),
    projectId: uuid("project_id")
      .notNull()
      .references(() => liaProjectTable.id, { onDelete: "cascade" }),
    projectPublicId: varchar("project_public_id", { length: 80 }).notNull(),
    membershipRole: varchar("membership_role", { length: 32 }).notNull(),
    pdoAuthSessionId: uuid("pdo_auth_session_id"),
    expiresAt: timestamp("expires_at", {
      mode: "date",
      withTimezone: true,
    }).notNull(),
    createdAt: timestamp("created_at", {
      mode: "date",
      withTimezone: true,
    })
      .defaultNow()
      .notNull(),
  },
  (table) => [
    index("tasker_service_sessions_project_idx").on(table.projectId),
    index("tasker_service_sessions_user_idx").on(table.userId),
    index("tasker_service_sessions_expires_idx").on(table.expiresAt),
  ],
);

export const projectSettingsTable = taskerSchema.table("project_settings", {
  projectId: uuid("project_id")
    .primaryKey()
    .references(() => liaProjectTable.id, {
      onDelete: "cascade",
      onUpdate: "cascade",
    }),
  taskKey: varchar("task_key", { length: 8 }).notNull(),
  createdAt: timestamp("created_at", {
    mode: "date",
    withTimezone: true,
  })
    .defaultNow()
    .notNull(),
  updatedAt: timestamp("updated_at", {
    mode: "date",
    withTimezone: true,
  })
    .defaultNow()
    .$onUpdate(() => new Date())
    .notNull(),
});

export const importBatchTable = taskerSchema.table(
  "import_batch",
  {
    id: uuid("id").defaultRandom().primaryKey(),
    projectId: uuid("project_id")
      .notNull()
      .references(() => liaProjectTable.id, {
        onDelete: "cascade",
        onUpdate: "cascade",
      }),
    idempotencyKey: varchar("idempotency_key", { length: 200 }).notNull(),
    documentSha256: varchar("document_sha256", { length: 64 }).notNull(),
    actorUserId: uuid("actor_user_id")
      .notNull()
      .references(() => liaUserTable.id, {
        onDelete: "restrict",
        onUpdate: "cascade",
      }),
    status: varchar("status", { length: 32 }).notNull().default("completed"),
    receipt: jsonb("receipt").$type<Record<string, unknown>>().notNull(),
    createdAt: timestamp("created_at", {
      mode: "date",
      withTimezone: true,
    })
      .defaultNow()
      .notNull(),
    updatedAt: timestamp("updated_at", {
      mode: "date",
      withTimezone: true,
    })
      .defaultNow()
      .$onUpdate(() => new Date())
      .notNull(),
  },
  (table) => [
    index("tasker_import_batch_project_idx").on(table.projectId),
    index("tasker_import_batch_actor_idx").on(table.actorUserId),
    unique("tasker_import_batch_project_key_unique").on(
      table.projectId,
      table.idempotencyKey,
    ),
  ],
);

// The task-domain tables preserve Kaneo's data model while replacing its
// standalone workspace/project ownership with Lia's project authority.
export const columnTable = taskerSchema.table(
  "column",
  {
    id: uuid("id").defaultRandom().primaryKey(),
    projectId: uuid("project_id")
      .notNull()
      .references(() => liaProjectTable.id, {
        onDelete: "cascade",
        onUpdate: "cascade",
      }),
    name: text("name").notNull(),
    slug: text("slug").notNull(),
    position: integer("position").notNull().default(0),
    icon: text("icon"),
    color: text("color"),
    isFinal: boolean("is_final").default(false).notNull(),
    createdAt: timestamp("created_at", {
      mode: "date",
      withTimezone: true,
    })
      .defaultNow()
      .notNull(),
    updatedAt: timestamp("updated_at", {
      mode: "date",
      withTimezone: true,
    })
      .defaultNow()
      .$onUpdate(() => new Date())
      .notNull(),
  },
  (table) => [
    index("tasker_column_project_idx").on(table.projectId),
    unique("tasker_column_project_slug_unique").on(table.projectId, table.slug),
  ],
);

export const taskTable = taskerSchema.table(
  "task",
  {
    id: uuid("id").defaultRandom().primaryKey(),
    projectId: uuid("project_id")
      .notNull()
      .references(() => liaProjectTable.id, {
        onDelete: "cascade",
        onUpdate: "cascade",
      }),
    position: integer("position").default(0),
    number: integer("number").default(1),
    userId: uuid("assignee_id").references(() => liaUserTable.id, {
      onDelete: "set null",
      onUpdate: "cascade",
    }),
    title: text("title").notNull(),
    description: text("description"),
    status: text("status").notNull().default("to-do"),
    columnId: uuid("column_id").references(() => columnTable.id, {
      onDelete: "set null",
      onUpdate: "cascade",
    }),
    priority: text("priority").default("no-priority"),
    startDate: timestamp("start_date", {
      mode: "date",
      withTimezone: true,
    }),
    dueDate: timestamp("due_date", { mode: "date", withTimezone: true }),
    createdAt: timestamp("created_at", {
      mode: "date",
      withTimezone: true,
    })
      .defaultNow()
      .notNull(),
    updatedAt: timestamp("updated_at", {
      mode: "date",
      withTimezone: true,
    })
      .defaultNow()
      .$onUpdate(() => new Date())
      .notNull(),
  },
  (table) => [
    index("tasker_task_project_idx").on(table.projectId),
    index("tasker_task_due_date_idx").on(table.dueDate),
    index("tasker_task_assignee_idx").on(table.userId),
    index("tasker_task_column_idx").on(table.columnId),
    unique("tasker_task_project_number_unique").on(
      table.projectId,
      table.number,
    ),
    unique("tasker_task_id_project_unique").on(table.id, table.projectId),
  ],
);

export const notificationTable = taskerSchema.table(
  "notification",
  {
    id: uuid("id").defaultRandom().primaryKey(),
    projectId: uuid("project_id")
      .notNull()
      .references(() => liaProjectTable.id, {
        onDelete: "cascade",
        onUpdate: "cascade",
      }),
    userId: uuid("user_id")
      .notNull()
      .references(() => liaUserTable.id, {
        onDelete: "cascade",
        onUpdate: "cascade",
      }),
    taskId: uuid("task_id").references(() => taskTable.id, {
      onDelete: "set null",
      onUpdate: "cascade",
    }),
    type: text("type").notNull(),
    title: text("title"),
    content: text("content"),
    eventData: jsonb("event_data").$type<Record<string, unknown>>(),
    isRead: boolean("is_read").default(false).notNull(),
    dedupeKey: text("dedupe_key"),
    createdAt: timestamp("created_at", {
      mode: "date",
      withTimezone: true,
    })
      .defaultNow()
      .notNull(),
    updatedAt: timestamp("updated_at", {
      mode: "date",
      withTimezone: true,
    })
      .defaultNow()
      .$onUpdate(() => new Date())
      .notNull(),
  },
  (table) => [
    index("tasker_notification_recipient_feed_idx").on(
      table.userId,
      table.projectId,
      table.createdAt.desc(),
    ),
    index("tasker_notification_recipient_unread_idx")
      .on(table.userId, table.projectId, table.createdAt.desc())
      .where(sql`${table.isRead} = false`),
    index("tasker_notification_task_idx").on(table.taskId),
    uniqueIndex("tasker_notification_dedupe_unique")
      .on(table.userId, table.projectId, table.dedupeKey)
      .where(sql`${table.dedupeKey} is not null`),
    foreignKey({
      columns: [table.taskId, table.projectId],
      foreignColumns: [taskTable.id, taskTable.projectId],
      name: "tasker_notification_task_project_fk",
    }).onUpdate("no action").onDelete("no action"),
  ],
);

export const taskMoveManifestTable = taskerSchema.table(
  "task_move_manifest",
  {
    id: uuid("id").defaultRandom().primaryKey(),
    rootTaskId: uuid("root_task_id").notNull(),
    sourceProjectId: uuid("source_project_id").notNull(),
    destinationProjectId: uuid("destination_project_id").notNull(),
    actorUserId: uuid("actor_user_id").notNull(),
    beforeState: jsonb("before_state")
      .$type<Record<string, unknown>>()
      .notNull(),
    afterState: jsonb("after_state")
      .$type<Record<string, unknown>>()
      .notNull(),
    status: text("status").default("committed").notNull(),
    createdAt: timestamp("created_at", {
      mode: "date",
      withTimezone: true,
    })
      .defaultNow()
      .notNull(),
    reversedAt: timestamp("reversed_at", {
      mode: "date",
      withTimezone: true,
    }),
  },
  (table) => [
    index("tasker_task_move_manifest_status_created_idx").on(
      table.status,
      table.createdAt.desc(),
    ),
  ],
);

// A note mirrors the task shape (title + markdown description + project scope)
// without workflow: no column/status/priority/position/assignee/dates.
export const noteTable = taskerSchema.table(
  "note",
  {
    id: uuid("id").defaultRandom().primaryKey(),
    projectId: uuid("project_id")
      .notNull()
      .references(() => liaProjectTable.id, {
        onDelete: "cascade",
        onUpdate: "cascade",
      }),
    createdByUserId: uuid("created_by_user_id")
      .notNull()
      .references(() => liaUserTable.id, {
        onDelete: "restrict",
        onUpdate: "cascade",
      }),
    title: text("title").notNull().default(""),
    description: text("description").notNull().default(""),
    archivedAt: timestamp("archived_at", {
      mode: "date",
      withTimezone: true,
    }),
    createdAt: timestamp("created_at", {
      mode: "date",
      withTimezone: true,
    })
      .defaultNow()
      .notNull(),
    updatedAt: timestamp("updated_at", {
      mode: "date",
      withTimezone: true,
    })
      .defaultNow()
      .$onUpdate(() => new Date())
      .notNull(),
  },
  (table) => [
    index("tasker_note_project_created_idx").on(
      table.projectId,
      table.createdAt,
    ),
  ],
);

// One Excalidraw scene blob per project for the notes Draw mode. The scene is
// the Draw-mode content of the notes board; the version column provides
// optimistic concurrency (see drizzle/0004_note_scene.sql).
export const noteSceneTable = taskerSchema.table("note_scene", {
  projectId: uuid("project_id")
    .primaryKey()
    .references(() => liaProjectTable.id, {
      onDelete: "cascade",
      onUpdate: "cascade",
    }),
  scene: jsonb("scene").notNull(),
  version: integer("version").notNull().default(1),
  updatedByUserId: uuid("updated_by_user_id")
    .notNull()
    .references(() => liaUserTable.id, {
      onDelete: "restrict",
      onUpdate: "cascade",
    }),
  createdAt: timestamp("created_at", {
    mode: "date",
    withTimezone: true,
  })
    .defaultNow()
    .notNull(),
  updatedAt: timestamp("updated_at", {
    mode: "date",
    withTimezone: true,
  })
    .defaultNow()
    .$onUpdate(() => new Date())
    .notNull(),
});

export const activityTable = taskerSchema.table(
  "activity",
  {
    id: uuid("id").defaultRandom().primaryKey(),
    taskId: uuid("task_id")
      .notNull()
      .references(() => taskTable.id, {
        onDelete: "cascade",
        onUpdate: "cascade",
      }),
    type: text("type").notNull(),
    userId: uuid("user_id").references(() => liaUserTable.id, {
      onDelete: "set null",
      onUpdate: "cascade",
    }),
    content: text("content"),
    eventData: jsonb("event_data").$type<Record<string, unknown>>(),
    externalUserName: text("external_user_name"),
    externalUserAvatar: text("external_user_avatar"),
    externalSource: text("external_source"),
    externalUrl: text("external_url"),
    createdAt: timestamp("created_at", {
      mode: "date",
      withTimezone: true,
    })
      .defaultNow()
      .notNull(),
    updatedAt: timestamp("updated_at", {
      mode: "date",
      withTimezone: true,
    })
      .defaultNow()
      .$onUpdate(() => new Date())
      .notNull(),
  },
  (table) => [
    index("tasker_activity_task_idx").on(table.taskId),
    index("tasker_activity_user_idx").on(table.userId),
    unique("tasker_activity_external_unique").on(
      table.taskId,
      table.externalSource,
      table.externalUrl,
    ),
  ],
);

export const labelTable = taskerSchema.table(
  "label",
  {
    id: uuid("id").defaultRandom().primaryKey(),
    projectId: uuid("project_id")
      .notNull()
      .references(() => liaProjectTable.id, {
        onDelete: "cascade",
        onUpdate: "cascade",
      }),
    taskId: uuid("task_id").references(() => taskTable.id, {
      onDelete: "cascade",
      onUpdate: "cascade",
    }),
    name: text("name").notNull(),
    color: text("color").notNull(),
    createdAt: timestamp("created_at", {
      mode: "date",
      withTimezone: true,
    })
      .defaultNow()
      .notNull(),
    updatedAt: timestamp("updated_at", {
      mode: "date",
      withTimezone: true,
    })
      .defaultNow()
      .$onUpdate(() => new Date())
      .notNull(),
  },
  (table) => [
    index("tasker_label_project_idx").on(table.projectId),
    index("tasker_label_task_idx").on(table.taskId),
    unique("tasker_label_task_name_unique").on(table.taskId, table.name),
    uniqueIndex("tasker_label_project_name_unique")
      .on(table.projectId, table.name)
      .where(sql`${table.taskId} is null`),
  ],
);

export const commentTable = taskerSchema.table(
  "comment",
  {
    id: uuid("id").defaultRandom().primaryKey(),
    taskId: uuid("task_id")
      .notNull()
      .references(() => taskTable.id, {
        onDelete: "cascade",
        onUpdate: "cascade",
      }),
    userId: uuid("user_id")
      .notNull()
      .references(() => liaUserTable.id, {
        onDelete: "restrict",
        onUpdate: "cascade",
      }),
    content: text("content").notNull(),
    createdAt: timestamp("created_at", {
      mode: "date",
      withTimezone: true,
    })
      .defaultNow()
      .notNull(),
    updatedAt: timestamp("updated_at", {
      mode: "date",
      withTimezone: true,
    })
      .defaultNow()
      .$onUpdate(() => new Date())
      .notNull(),
  },
  (table) => [
    index("tasker_comment_task_idx").on(table.taskId),
    index("tasker_comment_user_idx").on(table.userId),
  ],
);

export const taskRelationTable = taskerSchema.table(
  "task_relation",
  {
    id: uuid("id").defaultRandom().primaryKey(),
    sourceTaskId: uuid("source_task_id")
      .notNull()
      .references(() => taskTable.id, {
        onDelete: "cascade",
        onUpdate: "cascade",
      }),
    targetTaskId: uuid("target_task_id")
      .notNull()
      .references(() => taskTable.id, {
        onDelete: "cascade",
        onUpdate: "cascade",
      }),
    relationType: text("relation_type").notNull(),
    createdAt: timestamp("created_at", {
      mode: "date",
      withTimezone: true,
    })
      .defaultNow()
      .notNull(),
  },
  (table) => [
    index("tasker_relation_source_idx").on(table.sourceTaskId),
    index("tasker_relation_target_idx").on(table.targetTaskId),
    unique("tasker_relation_pair_type_unique").on(
      table.sourceTaskId,
      table.targetTaskId,
      table.relationType,
    ),
  ],
);

export const externalLinkTable = taskerSchema.table(
  "external_link",
  {
    id: uuid("id").defaultRandom().primaryKey(),
    taskId: uuid("task_id")
      .notNull()
      .references(() => taskTable.id, {
        onDelete: "cascade",
        onUpdate: "cascade",
      }),
    integrationId: text("integration_id"),
    resourceType: text("resource_type").notNull(),
    externalId: text("external_id").notNull(),
    url: text("url").notNull(),
    title: text("title"),
    metadata: jsonb("metadata").$type<Record<string, unknown>>(),
    createdAt: timestamp("created_at", {
      mode: "date",
      withTimezone: true,
    })
      .defaultNow()
      .notNull(),
    updatedAt: timestamp("updated_at", {
      mode: "date",
      withTimezone: true,
    })
      .defaultNow()
      .$onUpdate(() => new Date())
      .notNull(),
  },
  (table) => [
    index("tasker_external_link_task_idx").on(table.taskId),
    index("tasker_external_link_external_id_idx").on(table.externalId),
  ],
);

// Durable command identity survives task, actor and credential deletion. Only
// deliberate project deletion cascades; cache cleanup clears responseJson only.
export const commandReceiptTable = taskerSchema.table(
  "command_receipt",
  {
    projectId: uuid("project_id").notNull(),
    actorUserId: uuid("actor_user_id").notNull(),
    commandId: uuid("command_id").notNull(),
    operationId: text("operation_id").notNull(),
    requestSha256: char("request_sha256", { length: 64 }).notNull(),
    targetTaskId: uuid("target_task_id").notNull(),
    credentialKind: text("credential_kind").notNull(),
    credentialId: uuid("credential_id").notNull(),
    initialRequestId: uuid("initial_request_id").notNull(),
    committedAt: timestamp("committed_at", {
      precision: 3,
      mode: "date",
      withTimezone: true,
    }).notNull(),
    httpStatus: smallint("http_status").notNull(),
    responseJson: jsonb("response_json"),
    responseExpiresAt: timestamp("response_expires_at", {
      precision: 3,
      mode: "date",
      withTimezone: true,
    }).notNull(),
    activityIds: uuid("activity_ids").array().notNull(),
    schemaVersion: integer("schema_version").notNull(),
  },
  (table) => [
    primaryKey({
      name: "command_receipt_pk",
      columns: [table.projectId, table.actorUserId, table.commandId],
    }),
    foreignKey({
      name: "command_receipt_project_fk",
      columns: [table.projectId],
      foreignColumns: [liaProjectTable.id],
    }).onDelete("cascade"),
    check(
      "command_receipt_operation_status_check",
      sql`(${table.operationId} = 'lia_tasks_create_task_v1' AND ${table.httpStatus} = 201) OR (${table.operationId} = 'lia_tasks_patch_task_v1' AND ${table.httpStatus} = 200)`,
    ),
    check(
      "command_receipt_digest_check",
      sql`${table.requestSha256} ~ '^[0-9a-f]{64}$'`,
    ),
    check(
      "command_receipt_credential_check",
      sql`${table.credentialKind} IN ('user_session','user_api_key')`,
    ),
    check("command_receipt_schema_check", sql`${table.schemaVersion} = 1`),
    check(
      "command_receipt_response_check",
      sql`${table.responseJson} IS NULL OR (jsonb_typeof(${table.responseJson}) = 'object' AND ${table.responseJson}->>'id' IS NOT NULL AND ${table.responseJson}->>'id' = ${table.targetTaskId}::text)`,
    ),
    check(
      "command_receipt_retention_check",
      sql`${table.responseExpiresAt} = ${table.committedAt} + interval '168 hours'`,
    ),
    index("command_receipt_response_expiry_idx")
      .on(table.responseExpiresAt)
      .where(sql`${table.responseJson} IS NOT NULL`),
  ],
);
