/** Route table. One app serves both roles: admin pages sit behind RequireAdmin (a non-admin is
 * sent home); user pages need an active, onboarded account (the wizard runs first). */
import { Navigate, Outlet, type RouteObject } from "react-router";

import { RequireAdmin, RequireAuth, RequireOnboarded, useAuth } from "./auth";
import { Shell } from "./layout/Shell";
import AuditPage from "./pages/audit";
import ChannelsPage from "./pages/channels";
import ConnectionsPage from "./pages/connections";
import ConnectorsPage from "./pages/connectors";
import DepartmentsPage from "./pages/departments";
import HomePage from "./pages/home";
import LevelsPage from "./pages/levels";
import LlmPage from "./pages/llm";
import LoginPage from "./pages/login";
import MyTracesPage, { MyTraceDetailPage } from "./pages/my-traces";
import PendingPage from "./pages/pending";
import PoliciesPage from "./pages/policies";
import ProfilePage from "./pages/profile";
import RolesPage from "./pages/roles";
import ServicesPage from "./pages/services";
import SignInSettingsPage from "./pages/sign-in";
import SignupPage from "./pages/signup";
import ToolPoliciesPage from "./pages/tool-policies";
import TracesPage from "./pages/traces";
import TraceDetailPage from "./pages/traces/TraceDetail";
import UsagePage from "./pages/usage";
import UsersPage from "./pages/users";
import UserDetailPage from "./pages/users/UserDetail";
import WelcomePage from "./pages/welcome";

/** "/" goes to the admin console for admins and to Home for everyone else. */
export function RoleIndex() {
  const { isAdmin } = useAuth();
  return <Navigate to={isAdmin ? "/users" : "/home"} replace />;
}

export const routes: RouteObject[] = [
  { path: "/login", element: <LoginPage /> },
  { path: "/signup", element: <SignupPage /> },
  {
    path: "/pending",
    element: (
      <RequireAuth>
        <PendingPage />
      </RequireAuth>
    ),
  },
  {
    path: "/welcome",
    element: (
      <RequireAuth>
        <WelcomePage />
      </RequireAuth>
    ),
  },
  {
    path: "/",
    element: (
      <RequireAuth>
        <RequireOnboarded>
          <Shell />
        </RequireOnboarded>
      </RequireAuth>
    ),
    children: [
      { index: true, element: <RoleIndex /> },
      // Every active user: their own data only (/me/* endpoints).
      { path: "home", element: <HomePage /> },
      { path: "connections", element: <ConnectionsPage /> },
      { path: "my-traces", element: <MyTracesPage /> },
      { path: "my-traces/:traceId", element: <MyTraceDetailPage /> },
      { path: "profile", element: <ProfilePage /> },
      // Admins only.
      {
        element: (
          <RequireAdmin fallback={<Navigate to="/home" replace />}>
            <Outlet />
          </RequireAdmin>
        ),
        children: [
          { path: "users", element: <UsersPage /> },
          { path: "users/:userId", element: <UserDetailPage /> },
          { path: "roles", element: <RolesPage /> },
          { path: "departments", element: <DepartmentsPage /> },
          { path: "levels", element: <LevelsPage /> },
          { path: "policies", element: <PoliciesPage /> },
          { path: "tool-policies", element: <ToolPoliciesPage /> },
          { path: "llm", element: <LlmPage /> },
          { path: "connectors", element: <ConnectorsPage /> },
          { path: "channels", element: <ChannelsPage /> },
          { path: "services", element: <ServicesPage /> },
          { path: "sign-in", element: <SignInSettingsPage /> },
          { path: "usage", element: <UsagePage /> },
          { path: "traces", element: <TracesPage /> },
          { path: "traces/:traceId", element: <TraceDetailPage /> },
          { path: "audit", element: <AuditPage /> },
        ],
      },
    ],
  },
  { path: "*", element: <Navigate to="/" replace /> },
];
