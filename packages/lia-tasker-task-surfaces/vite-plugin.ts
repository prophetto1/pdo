// @ts-nocheck — build-time Vite plugin; typed against host app's vite install, not this package graph.
import { existsSync, statSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import type { Plugin } from "vite";

const packageRoot = fileURLToPath(new URL(".", import.meta.url));
const donorRoot = path.join(packageRoot, "donor", "apps", "web", "src");
const liveRoot = path.join(packageRoot, "src", "live");
const adaptersRoot = path.join(packageRoot, "src", "adapters");
const appUiRoot = path.join(
  packageRoot,
  "src",
  "host-ui",
);

const normalize = (value: string) => value.replaceAll("\\", "/");
const normalizedLiveRoot = `${normalize(liveRoot)}/`;
const normalizedDonorRoot = `${normalize(donorRoot)}/`;
const normalizedLiveMarker = "/lia-tasker-task-surfaces/src/live/";
const normalizedDonorMarker =
  "/lia-tasker-task-surfaces/donor/apps/web/src/";
const projectRouteSuffix =
  "/routes/_layout/_authenticated/dashboard/workspace/$workspaceId/project/$projectId/";
const liveBoardRouteSuffix = "/src/live/routes/board.tsx";
const liveBacklogRouteSuffix = "/src/live/routes/backlog.tsx";

const relativeAdapterAliases = [
  ...["/components/list-view/task-row.tsx", "/components/backlog-list-view/backlog-task-row.tsx"].map(
    (importerSuffix) => ({
      source: "../kanban-board/task-card-context-menu/task-card-context-menu-content",
      importerSuffix,
      adapter: path.join(liveRoot, "components/kanban-board/task-card-context-menu/task-card-context-menu-content.tsx"),
    }),
  ),
  {
    source: "./task-row",
    importerSuffix: "/components/list-view/index.tsx",
    adapter: path.join(adaptersRoot, "tasker-list-task-row.tsx"),
  },
  {
    source: "./backlog-task-row",
    importerSuffix: "/components/backlog-list-view/index.tsx",
    adapter: path.join(adaptersRoot, "tasker-backlog-task-row.tsx"),
  },
];

function resolveImportFrom(root: string, source: string) {
  const base = path.join(root, source.slice(2));
  const candidates = [
    base,
    `${base}.ts`,
    `${base}.tsx`,
    `${base}.js`,
    `${base}.jsx`,
    path.join(base, "index.ts"),
    path.join(base, "index.tsx"),
    path.join(base, "index.js"),
    path.join(base, "index.jsx"),
  ];
  return (
    candidates.find(
      (candidate) => existsSync(candidate) && statSync(candidate).isFile(),
    ) ?? null
  );
}

function resolveLiveImport(source: string) {
  return resolveImportFrom(liveRoot, source);
}

function resolveDonorImport(source: string) {
  return resolveImportFrom(donorRoot, source);
}

const adapterAliases = new Map<string, string>([
  [
    "@/components/common/layout",
    path.join(adaptersRoot, "tasker-layout.tsx"),
  ],
  [
    "@/components/ui/sidebar",
    path.join(adaptersRoot, "tasker-sidebar.ts"),
  ],
  [
    "@/components/ui/button-group",
    path.join(appUiRoot, "button-group.tsx"),
  ],
  [
    "@/components/ui/toggle-group",
    path.join(appUiRoot, "toggle-group.tsx"),
  ],
  [
    "@lia/app-ui/alert-dialog",
    path.join(appUiRoot, "alert-dialog.tsx"),
  ],
  [
    "@/components/providers/auth-provider/hooks/use-auth",
    path.join(adaptersRoot, "use-auth.ts"),
  ],
  [
    "@/components/providers/auth-provider",
    path.join(adaptersRoot, "tasker-auth.tsx"),
  ],
  ["@/lib/auth-client", path.join(adaptersRoot, "tasker-auth.tsx")],
  [
    "@/lib/upload-task-image",
    path.join(adaptersRoot, "tasker-asset-upload.ts"),
  ],
  ["@/fetchers/get-api-url", path.join(adaptersRoot, "tasker-client.ts")],
  ["@tanstack/react-router", path.join(adaptersRoot, "tasker-router.tsx")],
  ["@kaneo/libs", path.join(adaptersRoot, "tasker-client.ts")],
  ["@kaneo/permissions", path.join(adaptersRoot, "tasker-auth.tsx")],
  [
    "@/store/user-preferences",
    path.join(adaptersRoot, "tasker-user-preferences.ts"),
  ],
  ["@/store/project", path.join(adaptersRoot, "tasker-project-store-context.tsx")],
  ["@tasker/icons", path.join(adaptersRoot, "remix-icons.tsx")],
  [
    "@i18n/resources",
    path.join(adaptersRoot, "tasker-i18n-resources.ts"),
  ],
]);

function replaceOnce(
  code: string,
  search: string,
  replacement: string,
  routeName: string,
) {
  const firstMatch = code.indexOf(search);
  if (firstMatch === -1) {
    throw new Error(
      `[lia-tasker-donor-port] ${routeName} toolbar seam drifted; expected source marker was not found.`,
    );
  }
  if (code.indexOf(search, firstMatch + search.length) !== -1) {
    throw new Error(
      `[lia-tasker-donor-port] ${routeName} toolbar seam is ambiguous; expected one source marker.`,
    );
  }
  return `${code.slice(0, firstMatch)}${replacement}${code.slice(firstMatch + search.length)}`;
}

function replaceExactCount(
  code: string,
  search: string,
  replacement: string,
  expectedCount: number,
  seamName: string,
) {
  let count = 0;
  let nextIndex = 0;
  while ((nextIndex = code.indexOf(search, nextIndex)) !== -1) {
    count += 1;
    nextIndex += search.length;
  }
  if (count !== expectedCount) {
    throw new Error(
      `[lia-tasker-donor-port] ${seamName} seam drifted; expected ${expectedCount} source markers, found ${count}.`,
    );
  }
  return code.replaceAll(search, replacement);
}

function transformBoardToolbar(code: string) {
  let transformed = replaceOnce(
    code,
    "      compact={compactDock}\n",
    "      compact={compactDock}\n      integrated={!compactDock}\n",
    "board",
  );
  transformed = replaceOnce(
    transformed,
    "  );\n\n  return (\n    <ProjectLayout",
    `  );

  const boardHeaderActions = (
    <>
      {boardToolbar}
      {compactDock ? null : boardHeaderSearch}
    </>
  );

  return (
    <ProjectLayout`,
    "board",
  );
  transformed = replaceOnce(
    transformed,
    "      headerActions={compactDock ? boardToolbar : boardHeaderSearch}\n",
    "      headerActions={boardHeaderActions}\n",
    "board",
  );
  return replaceOnce(
    transformed,
    "        {compactDock ? null : boardToolbar}\n\n",
    "",
    "board",
  );
}

function transformBacklogToolbar(code: string) {
  let transformed = replaceOnce(
    code,
    'import { Button } from "@/components/ui/button";\n',
    `import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@lia/app-ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { ButtonGroup } from "@/components/ui/button-group";
`,
    "backlog",
  );
  transformed = replaceOnce(
    transformed,
    "  const [isTaskModalOpen, setIsTaskModalOpen] = useState(false);\n",
    `  const [isTaskModalOpen, setIsTaskModalOpen] = useState(false);
  const [isMoveAllDialogOpen, setIsMoveAllDialogOpen] = useState(false);
`,
    "backlog",
  );
  transformed = replaceOnce(
    transformed,
    "  const handleMoveAllPlannedToTodo = () => {\n",
    `  const requestMoveAllPlannedToTodo = () => {
    const plannedTaskCount = project?.plannedTasks?.length ?? 0;
    if (plannedTaskCount === 0) {
      toast.info(t("tasks:backlog.noTasksToMove"));
      return;
    }
    setIsMoveAllDialogOpen(true);
  };

  const handleMoveAllPlannedToTodo = () => {
`,
    "backlog",
  );
  const nativeMoveAllConfirm = `    if (
      !confirm(
        t("tasks:backlog.moveAllConfirm", { count: plannedTasks.length }),
      )
    ) {
      return;
    }

`;
  transformed = replaceOnce(
    transformed,
    nativeMoveAllConfirm,
    "",
    "backlog",
  );
  transformed = replaceOnce(
    transformed,
    "                  onClick={handleMoveAllPlannedToTodo}\n",
    "                  onClick={requestMoveAllPlannedToTodo}\n",
    "backlog",
  );
  const routeOpening = `  return (
    <ProjectLayout
      projectId={projectId}
      workspaceId={workspaceId}
      activeView="backlog"
    >
      <PageTitle
        title={t("tasks:backlog.pageTitle", { name: project?.name })}
      />
      <div className="relative flex flex-col h-full min-h-0 overflow-hidden">
        <div className="border-border/80 border-b bg-card/80 backdrop-blur supports-[backdrop-filter]:bg-card/70">
          <div className="flex min-h-12 items-center px-3 py-2 md:px-4">
            <div className="flex w-full items-center gap-2">
              <div className="flex w-full flex-wrap items-center gap-1.5">
`;
  const toolbarClosing = `              </div>
            </div>
          </div>
        </div>

`;
  const routeStart = transformed.indexOf(routeOpening);
  if (routeStart === -1) {
    throw new Error(
      "[lia-tasker-donor-port] backlog toolbar seam drifted; route opening was not found.",
    );
  }
  const controlsStart = routeStart + routeOpening.length;
  const controlsEnd = transformed.indexOf(
    toolbarClosing,
    controlsStart,
  );
  if (controlsEnd === -1) {
    throw new Error(
      "[lia-tasker-donor-port] backlog toolbar seam drifted; toolbar closing was not found.",
    );
  }
  const controls = transformed.slice(controlsStart, controlsEnd);
  const activeFiltersMarker = "                {filters.priority && (";
  const sortMarker =
    '                <SortControl sort={sort} onSortChange={setSort} />';
  const activeFiltersStart = controls.indexOf(activeFiltersMarker);
  const sortStart = controls.indexOf(sortMarker);
  if (
    activeFiltersStart === -1 ||
    sortStart === -1 ||
    sortStart <= activeFiltersStart
  ) {
    throw new Error(
      "[lia-tasker-donor-port] backlog action grouping seam drifted.",
    );
  }
  let planAndMoveActions = controls.slice(0, activeFiltersStart);
  planAndMoveActions = replaceExactCount(
    planAndMoveActions,
    'variant="ghost"',
    'variant="outline"',
    2,
    "backlog plan and move variants",
  );
  planAndMoveActions = replaceExactCount(
    planAndMoveActions,
    'size="xs"',
    'size="sm"',
    2,
    "backlog plan and move sizes",
  );
  planAndMoveActions = replaceExactCount(
    planAndMoveActions,
    'className="h-6 px-2 text-xs text-sidebar-foreground hover:bg-sidebar-accent hover:text-sidebar-accent-foreground"',
    'className="box-border h-7 gap-1.5 rounded-md px-2.5 text-xs font-medium sm:text-xs active:scale-95"',
    2,
    "backlog plan and move control classes",
  );
  planAndMoveActions = replaceExactCount(
    planAndMoveActions,
    'className="h-3 w-3 mr-1"',
    'className="size-3"',
    2,
    "backlog plan and move icon classes",
  );
  const activeFilters = controls.slice(activeFiltersStart, sortStart);
  let sortAndFilterActions = controls.slice(sortStart);
  sortAndFilterActions = replaceOnce(
    sortAndFilterActions,
    sortMarker,
    '                <SortControl sort={sort} onSortChange={setSort} integrated />',
    "backlog sort integration",
  );
  sortAndFilterActions = replaceOnce(
    sortAndFilterActions,
    'className="h-7 gap-2 px-2.5 text-xs font-medium text-foreground"',
    'className="box-border h-7 gap-1.5 rounded-md px-2.5 text-xs font-medium text-foreground sm:text-xs active:scale-95"',
    "backlog filter control",
  );
  const groupedControls = `                <ButtonGroup appearance="segmented" aria-label="Backlog actions">
${planAndMoveActions}${sortAndFilterActions}                </ButtonGroup>
${activeFilters}`;
  const consolidatedOpening = `  const backlogToolbar = (
    <div className="flex min-w-0 items-center gap-1.5 overflow-x-auto">
${groupedControls}    </div>
  );

  return (
    <ProjectLayout
      projectId={projectId}
      workspaceId={workspaceId}
      activeView="backlog"
      headerActions={backlogToolbar}
    >
      <AlertDialog
        open={isMoveAllDialogOpen}
        onOpenChange={setIsMoveAllDialogOpen}
      >
        <AlertDialogContent size="sm">
          <AlertDialogHeader>
            <AlertDialogTitle>
              {t("tasks:backlog.moveAll")}
            </AlertDialogTitle>
            <AlertDialogDescription>
              {t("tasks:backlog.moveAllConfirm", {
                count: project?.plannedTasks?.length ?? 0,
              })}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>
              {t("common:actions.cancel")}
            </AlertDialogCancel>
            <AlertDialogAction onClick={handleMoveAllPlannedToTodo}>
              {t("tasks:backlog.moveAll")}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
      <PageTitle
        title={t("tasks:backlog.pageTitle", { name: project?.name })}
      />
      <div className="relative flex flex-col h-full min-h-0 overflow-hidden">
`;
  return `${transformed.slice(0, routeStart)}${consolidatedOpening}${transformed.slice(controlsEnd + toolbarClosing.length)}`;
}

export function transformTaskerProjectToolbar(code: string, id: string) {
  const normalizedId = normalize(id);
  const normalizedCode = code.replaceAll("\r\n", "\n");
  if (
    normalizedId.endsWith(`${projectRouteSuffix}board.tsx`) ||
    normalizedId.endsWith(liveBoardRouteSuffix)
  ) {
    return transformBoardToolbar(normalizedCode);
  }
  if (
    normalizedId.endsWith(`${projectRouteSuffix}backlog.tsx`) ||
    normalizedId.endsWith(liveBacklogRouteSuffix)
  ) {
    return transformBacklogToolbar(normalizedCode);
  }
  return null;
}

export function liaTaskerDonorPlugin(): Plugin {
  return {
    name: "lia-tasker-donor-port",
    enforce: "pre",
    config() {
      return {
        define: {
          __APP_VERSION__: JSON.stringify("0.0.0"),
        },
      };
    },
    async transform(code: string, id: string) {
      const transformed = transformTaskerProjectToolbar(code, id);
      return transformed ? { code: transformed, map: null } : null;
    },
    async resolveId(source: string, importer?: string) {
      // Always resolve bare adapter packages (e.g. `@tasker/icons`). Vite may
      // re-resolve them from optimized deps or junction paths that do not match
      // the absolute donor root string, so do not gate these on importer path.
      const globalAdapter = adapterAliases.get(source);
      if (globalAdapter && !source.startsWith("@/")) {
        return normalize(globalAdapter);
      }

      // Vite dev may preserve the workspace junction path while production
      // builds use the package's real path. Match both without rewriting the
      // copied donor imports.
      const normalizedImporter = importer ? normalize(importer) : "";
      const importerIsTaskerSource =
        normalizedImporter.includes(normalizedLiveRoot) ||
        normalizedImporter.includes(normalizedLiveMarker) ||
        normalizedImporter.includes(normalizedDonorRoot) ||
        normalizedImporter.includes(normalizedDonorMarker) ||
        // pnpm/workspace junction under apps/web/node_modules/@lia/...
        normalizedImporter.includes("/@lia/tasker-task-surfaces/donor/") ||
        normalizedImporter.includes("/@lia/tasker-task-surfaces/src/live/");
      if (!importerIsTaskerSource) {
        return null;
      }

      const relativeAdapter = relativeAdapterAliases.find(
        (candidate) =>
          candidate.source === source &&
          normalizedImporter.endsWith(candidate.importerSuffix),
      );
      if (relativeAdapter) {
        return normalize(relativeAdapter.adapter);
      }

      const adapter = adapterAliases.get(source);
      if (adapter) {
        return normalize(adapter);
      }

      if (source.startsWith("@/")) {
        const resolved =
          resolveLiveImport(source) ?? resolveDonorImport(source);
        return resolved ? normalize(resolved) : null;
      }

      return null;
    },
  };
}

export const liaTaskerDonorSourceRoot = donorRoot;
export const liaTaskerLiveSourceRoot = liveRoot;
