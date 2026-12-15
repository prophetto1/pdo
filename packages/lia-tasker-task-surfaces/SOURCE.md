# Tasker frontend source

Baseline Lia source is commit `dff6cc4e16f2882da45e7d6f7829860488a8e622`. At intake, the Tasker package and native host inputs matched Lia Tasker cutover commit `76b468eab25a91c9a459c3a97d96c452478139f8` on the inspected Tasker paths.

- `src` and `donor` were imported from Lia's `packages/lia-tasker-task-surfaces`. The approved Kaneo notices and source receipt are included in this directory.
- `src/host-ui` carries three small Vite-resolved components from Lia’s `apps/web/src/components/ui`.
- `src/native-api` carries Lia’s browser client, response validation, command recovery, collections, and native surface adapter from `apps/web/src/lib/api`. Its `schema.d.ts` contains the six Tasker operations and their transitive schemas from Lia’s generated API contract.
- PDO supplies cookies, project members, navigation, the host theme, and library asset access in the PDO web app. Transport stays direct to the PDO service. The pinned code tracks command receipts and uncertain writes across refresh.

Apply Tasker changes at the shared source boundary and verify them in each host before advancing this pin. The PDO pilot uses the same TipTap version as the PDO web app.
