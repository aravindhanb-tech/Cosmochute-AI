import { createRootRoute, createRoute, createRouter } from "@tanstack/react-router";
import { AppError, ApprovalsPage, Shell, WorkspacePage } from "./components/Shell";

const root = createRootRoute({ component: Shell, errorComponent: AppError });
const workspace = createRoute({ getParentRoute: () => root, path: "/", component: WorkspacePage });
const approvals = createRoute({ getParentRoute: () => root, path: "/approvals", component: ApprovalsPage });

export const router = createRouter({ routeTree: root.addChildren([workspace, approvals]), defaultPreload: "intent" });

declare module "@tanstack/react-router" {
  interface Register {
    router: typeof router;
  }
}
