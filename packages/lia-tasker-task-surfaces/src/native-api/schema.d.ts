// Tasker paths and transitive schemas extracted from Lia at the source version in SOURCE.md.
export interface paths {
    "/api/o/{organization_public_id}/projects/{project_id}/tasks/board": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Read Board */
        get: operations["lia_tasks_read_board_v1"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/o/{organization_public_id}/projects/{project_id}/tasks/commands/{command_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Read Command */
        get: operations["lia_tasks_read_command_v1"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/o/{organization_public_id}/projects/{project_id}/tasks": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Create Task */
        post: operations["lia_tasks_create_task_v1"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/o/{organization_public_id}/projects/{project_id}/tasks/{task_id}/activity": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Read Activity */
        get: operations["lia_tasks_read_activity_v1"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/o/{organization_public_id}/projects/{project_id}/tasks/{task_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Read Task */
        get: operations["lia_tasks_read_task_v1"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        /** Patch Task */
        patch: operations["lia_tasks_patch_task_v1"];
        trace?: never;
    };
}
export interface operations {
    lia_tasks_read_board_v1: {
        parameters: {
            query?: {
                /** @description One nonempty selector; repeated/unknown selectors are rejected. Booleans use true/false. */
                page?: number;
                /** @description One nonempty selector; repeated/unknown selectors are rejected. Booleans use true/false. */
                limit?: number;
                /** @description One nonempty selector; repeated/unknown selectors are rejected. Booleans use true/false. */
                status?: string;
                /** @description One nonempty selector; repeated/unknown selectors are rejected. Booleans use true/false. */
                priority?: "no-priority" | "low" | "medium" | "high" | "urgent";
                /** @description One nonempty selector; repeated/unknown selectors are rejected. Booleans use true/false. */
                assignee_id?: string;
                /** @description One nonempty selector; repeated/unknown selectors are rejected. Booleans use true/false. */
                due_after?: string;
                /** @description One nonempty selector; repeated/unknown selectors are rejected. Booleans use true/false. */
                due_before?: string;
                /** @description One nonempty selector; repeated/unknown selectors are rejected. Booleans use true/false. */
                include_description?: boolean;
                /** @description One nonempty selector; repeated/unknown selectors are rejected. Booleans use true/false. */
                sort_by?: "created_at" | "priority" | "due_date" | "position" | "title" | "number";
                /** @description One nonempty selector; repeated/unknown selectors are rejected. Booleans use true/false. */
                sort_order?: "asc" | "desc";
            };
            header?: never;
            path: {
                organization_public_id: string;
                project_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Task result. */
            200: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TaskBoard"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            400: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "invalid_json";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            401: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "credential_revoked";
                    "WWW-Authenticate"?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            403: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "write_forbidden" | "credential_kind_unsupported";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            404: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "resource_not_found";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            409: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "invalid_status" | "invalid_assignee" | "idempotency_conflict" | "command_result_expired";
                    /** @description Current task URL when the command result has expired. */
                    Location?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            413: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "request_too_large";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            415: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "unsupported_media_type";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            422: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "invalid_request" | "idempotency_key_required";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            500: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "task_internal_error";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            502: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "domain_contract_invalid";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            503: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "task_domain_unavailable" | "command_busy";
                    /** @description 1 for command_busy; the existing authority write freeze uses60. */
                    "Retry-After"?: number;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            504: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "command_outcome_unknown" | "task_domain_timeout";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
        };
    };
    lia_tasks_read_command_v1: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                command_id: string;
                organization_public_id: string;
                project_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Task result. */
            200: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TaskCommandNotObserved"] | components["schemas"]["TaskCommandCommitted"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            400: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "invalid_json";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            401: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "credential_revoked";
                    "WWW-Authenticate"?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            403: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "write_forbidden" | "credential_kind_unsupported";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            404: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "resource_not_found";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            409: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "invalid_status" | "invalid_assignee" | "idempotency_conflict" | "command_result_expired";
                    /** @description Current task URL when the command result has expired. */
                    Location?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            413: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "request_too_large";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            415: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "unsupported_media_type";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            422: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "invalid_request" | "idempotency_key_required";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            500: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "task_internal_error";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            502: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "domain_contract_invalid";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            503: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "task_domain_unavailable" | "command_busy";
                    /** @description 1 for command_busy; the existing authority write freeze uses60. */
                    "Retry-After"?: number;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            504: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "command_outcome_unknown" | "task_domain_timeout";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
        };
    };
    lia_tasks_create_task_v1: {
        parameters: {
            query?: never;
            header: {
                /** @description Canonical UUIDv4; retain the same key and payload when reconciling a write. */
                "Idempotency-Key": string;
            };
            path: {
                organization_public_id: string;
                project_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["TaskCreate"];
            };
        };
        responses: {
            /** @description Committed task snapshot. */
            201: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Command-Id"?: string;
                    "Idempotency-Replayed"?: "true" | "false";
                    Location?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TaskDetail"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            400: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "invalid_json";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            401: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "credential_revoked";
                    "WWW-Authenticate"?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            403: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "write_forbidden" | "credential_kind_unsupported";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            404: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "resource_not_found";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            409: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "invalid_status" | "invalid_assignee" | "idempotency_conflict" | "command_result_expired";
                    /** @description Current task URL when the command result has expired. */
                    Location?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            413: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "request_too_large";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            415: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "unsupported_media_type";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            422: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "invalid_request" | "idempotency_key_required";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            500: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "task_internal_error";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            502: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "domain_contract_invalid";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            503: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "task_domain_unavailable" | "command_busy";
                    /** @description 1 for command_busy; the existing authority write freeze uses60. */
                    "Retry-After"?: number;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            504: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "command_outcome_unknown" | "task_domain_timeout";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
        };
    };
    lia_tasks_read_activity_v1: {
        parameters: {
            query?: {
                /** @description One nonempty selector; repeated/unknown selectors are rejected. Booleans use true/false. */
                page?: number;
                /** @description One nonempty selector; repeated/unknown selectors are rejected. Booleans use true/false. */
                limit?: number;
            };
            header?: never;
            path: {
                task_id: string;
                organization_public_id: string;
                project_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Task result. */
            200: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TaskActivityPage"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            400: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "invalid_json";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            401: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "credential_revoked";
                    "WWW-Authenticate"?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            403: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "write_forbidden" | "credential_kind_unsupported";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            404: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "resource_not_found";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            409: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "invalid_status" | "invalid_assignee" | "idempotency_conflict" | "command_result_expired";
                    /** @description Current task URL when the command result has expired. */
                    Location?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            413: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "request_too_large";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            415: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "unsupported_media_type";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            422: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "invalid_request" | "idempotency_key_required";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            500: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "task_internal_error";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            502: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "domain_contract_invalid";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            503: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "task_domain_unavailable" | "command_busy";
                    /** @description 1 for command_busy; the existing authority write freeze uses60. */
                    "Retry-After"?: number;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            504: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "command_outcome_unknown" | "task_domain_timeout";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
        };
    };
    lia_tasks_read_task_v1: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                task_id: string;
                organization_public_id: string;
                project_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Task result. */
            200: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TaskDetail"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            400: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "invalid_json";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            401: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "credential_revoked";
                    "WWW-Authenticate"?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            403: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "write_forbidden" | "credential_kind_unsupported";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            404: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "resource_not_found";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            409: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "invalid_status" | "invalid_assignee" | "idempotency_conflict" | "command_result_expired";
                    /** @description Current task URL when the command result has expired. */
                    Location?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            413: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "request_too_large";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            415: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "unsupported_media_type";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            422: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "invalid_request" | "idempotency_key_required";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            500: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "task_internal_error";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            502: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "domain_contract_invalid";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            503: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "task_domain_unavailable" | "command_busy";
                    /** @description 1 for command_busy; the existing authority write freeze uses60. */
                    "Retry-After"?: number;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            504: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "command_outcome_unknown" | "task_domain_timeout";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
        };
    };
    lia_tasks_patch_task_v1: {
        parameters: {
            query?: never;
            header: {
                /** @description Canonical UUIDv4; retain the same key and payload when reconciling a write. */
                "Idempotency-Key": string;
            };
            path: {
                task_id: string;
                organization_public_id: string;
                project_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["TaskPatch"];
            };
        };
        responses: {
            /** @description Committed task snapshot. */
            200: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Command-Id"?: string;
                    "Idempotency-Replayed"?: "true" | "false";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TaskDetail"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            400: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "invalid_json";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            401: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "credential_revoked";
                    "WWW-Authenticate"?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            403: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "write_forbidden" | "credential_kind_unsupported";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            404: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "resource_not_found";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            409: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "invalid_status" | "invalid_assignee" | "idempotency_conflict" | "command_result_expired";
                    /** @description Current task URL when the command result has expired. */
                    Location?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            413: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "request_too_large";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            415: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "unsupported_media_type";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            422: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "invalid_request" | "idempotency_key_required";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            500: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "task_internal_error";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            502: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "domain_contract_invalid";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            503: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "task_domain_unavailable" | "command_busy";
                    /** @description 1 for command_busy; the existing authority write freeze uses60. */
                    "Retry-After"?: number;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
            /** @description Canonical Lia error. A dispatched write may have committed; reconcile using the same command ID. */
            504: {
                headers: {
                    "Cache-Control"?: "private, no-store";
                    "X-Lia-Reference-Id": components["headers"]["LiaReferenceId"];
                    "X-JWC-Reference-Id": components["headers"]["LegacyJwcReferenceId"];
                    /** @description Present for task errors; earlier middleware denials may omit this header. */
                    "X-Lia-Task-Error-Code"?: "command_outcome_unknown" | "task_domain_timeout";
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LiaError"];
                };
            };
        };
    };
}
export interface components {
    schemas: {
    JsonValue: unknown;
    TaskActivity: {
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /**
             * Task Id
             * Format: uuid
             */
            task_id: string;
            /** Type */
            type: string;
            /** Actor User Id */
            actor_user_id: string | null;
            /** Content */
            content: string | null;
            /** Event Data */
            event_data: {
                [key: string]: components["schemas"]["JsonValue"];
            } | null;
            /** External User Name */
            external_user_name: string | null;
            /** External User Avatar */
            external_user_avatar: string | null;
            /** External Source */
            external_source: string | null;
            /** External Url */
            external_url: string | null;
            /** Created At */
            created_at: string;
        };
    TaskActivityPage: {
            /** Items */
            items: components["schemas"]["TaskActivity"][];
            pagination: components["schemas"]["TaskPagination"];
        };
    TaskBoard: {
            data: components["schemas"]["TaskBoardData"];
            pagination: components["schemas"]["TaskPagination"];
        };
    TaskBoardData: {
            /** Id */
            id: string;
            /** Organization Public Id */
            organization_public_id: string;
            /** Name */
            name: string;
            /** Description */
            description: string | null;
            /** Task Key */
            task_key: string;
            /** Columns */
            columns: components["schemas"]["TaskColumn"][];
            /** Archived Tasks */
            archived_tasks: components["schemas"]["TaskSummary"][];
            /** Planned Tasks */
            planned_tasks: components["schemas"]["TaskSummary"][];
            /** Unmapped Tasks */
            unmapped_tasks: components["schemas"]["TaskSummary"][];
        };
    TaskColumn: {
            /** Id */
            id: string;
            /** Slug */
            slug: string;
            /** Name */
            name: string;
            /** Icon */
            icon: string | null;
            /** Is Final */
            is_final: boolean;
            /** Tasks */
            tasks: components["schemas"]["TaskSummary"][];
        };
    TaskCommandCommitted: {
            /**
             * Command Id
             * Format: uuid4
             */
            command_id: string;
            /**
             * @description discriminator enum property added by openapi-typescript
             * @enum {string}
             */
            state: "committed";
            /**
             * Operation Id
             * @enum {string}
             */
            operation_id: "lia_tasks_create_task_v1" | "lia_tasks_patch_task_v1";
            /**
             * Task Id
             * Format: uuid
             */
            task_id: string;
            /** Committed At */
            committed_at: string;
            /**
             * Http Status
             * @enum {integer}
             */
            http_status: 200 | 201;
            response: components["schemas"]["TaskDetail"] | null;
            /** Response Expired */
            response_expired: boolean;
        };
    TaskCommandNotObserved: {
            /**
             * Command Id
             * Format: uuid4
             */
            command_id: string;
            /**
             * @description discriminator enum property added by openapi-typescript
             * @enum {string}
             */
            state: "not_observed";
            /**
             * Retry After Ms
             * @constant
             */
            retry_after_ms: 1000;
        };
    TaskCreate: {
            /** Title */
            title: string;
            /**
             * Description
             * @default
             */
            description?: string;
            /**
             * Status
             * @default to-do
             */
            status?: string;
            /**
             * Priority
             * @default no-priority
             * @enum {string}
             */
            priority?: "no-priority" | "low" | "medium" | "high" | "urgent";
            /** Assignee Id */
            assignee_id?: string | null;
            /** Start Date */
            start_date?: string | null;
            /** Due Date */
            due_date?: string | null;
        };
    TaskDetail: {
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Project Id */
            project_id: string;
            /** Title */
            title: string;
            /** Number */
            number: number | null;
            /** Position */
            position: number | null;
            /** Status */
            status: string;
            /** Priority */
            priority: string | null;
            /** Description */
            description: string | null;
            /**
             * Description Included
             * @constant
             */
            description_included: true;
            /** Start Date */
            start_date: string | null;
            /** Due Date */
            due_date: string | null;
            /** Created At */
            created_at: string;
            /** Assignee Id */
            assignee_id: string | null;
            /** Assignee Name */
            assignee_name: string | null;
            /** Assignee Image */
            assignee_image: string | null;
            /** Parent Task Id */
            parent_task_id: string | null;
            /** Subtask Depth */
            subtask_depth: number;
            /** Labels */
            labels: components["schemas"]["TaskLabel"][];
            /** External Links */
            external_links: components["schemas"]["TaskExternalLink"][];
            /** Descendant Count */
            descendant_count: number;
        };
    TaskExternalLink: {
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /**
             * Task Id
             * Format: uuid
             */
            task_id: string;
            /** Integration Id */
            integration_id: string | null;
            /** Resource Type */
            resource_type: string;
            /** External Id */
            external_id: string;
            /** Url */
            url: string;
            /** Title */
            title: string | null;
            /** Metadata */
            metadata: {
                [key: string]: components["schemas"]["JsonValue"];
            } | null;
        };
    TaskLabel: {
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Name */
            name: string;
            /** Color */
            color: string;
        };
    TaskPagination: {
            /** Total */
            total: number;
            /** Page */
            page: number;
            /** Page Size */
            page_size: number;
            /** Total Pages */
            total_pages: number;
        };
    TaskPatch: {
            /** Title */
            title?: string;
            /** Description */
            description?: string;
            /** Status */
            status?: string;
            /**
             * Priority
             * @enum {string}
             */
            priority?: "no-priority" | "low" | "medium" | "high" | "urgent";
            /** Assignee Id */
            assignee_id?: string | null;
            /** Start Date */
            start_date?: string | null;
            /** Due Date */
            due_date?: string | null;
            /** Position */
            position?: number;
        };
    TaskSummary: {
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Project Id */
            project_id: string;
            /** Title */
            title: string;
            /** Number */
            number: number | null;
            /** Position */
            position: number | null;
            /** Status */
            status: string;
            /** Priority */
            priority: string | null;
            /** Description */
            description: string | null;
            /** Description Included */
            description_included: boolean;
            /** Start Date */
            start_date: string | null;
            /** Due Date */
            due_date: string | null;
            /** Created At */
            created_at: string;
            /** Assignee Id */
            assignee_id: string | null;
            /** Assignee Name */
            assignee_name: string | null;
            /** Assignee Image */
            assignee_image: string | null;
            /** Parent Task Id */
            parent_task_id: string | null;
            /** Subtask Depth */
            subtask_depth: number;
            /** Labels */
            labels: components["schemas"]["TaskLabel"][];
            /** External Links */
            external_links: components["schemas"]["TaskExternalLink"][];
        };
    LiaError: {
            /** @description Human-readable error detail supplied by the runtime source. */
            detail: string;
            /** @description Support reference identifier for this failed request. */
            reference_id: string;
        };
    };
}
