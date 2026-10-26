/** App frame: sidebar navigation (filtered by role) and the page outlet. Admins keep every admin
 * page plus a "My view" group; everyone else sees only their own pages. */
import { NavLink, Outlet } from "react-router";

import { useAuth } from "../auth";
import { Icon, type IconName } from "../components/Icon";
import { Avatar } from "../components/ui";

export interface NavItem {
  to: string;
  label: string;
  icon: IconName;
}

export const NAV: { section: string; items: NavItem[] }[] = [
  {
    section: "People & access",
    items: [
      { to: "/users", label: "Users", icon: "users" },
      { to: "/roles", label: "Roles", icon: "shield" },
      { to: "/departments", label: "Departments", icon: "building" },
      { to: "/levels", label: "Levels", icon: "layers" },
      { to: "/policies", label: "Document policies", icon: "lock" },
      { to: "/tool-policies", label: "Tool policies", icon: "wrench" },
    ],
  },
  {
    section: "System",
    items: [
      { to: "/llm", label: "LLM & keys", icon: "cpu" },
      { to: "/connectors", label: "Connectors", icon: "plug" },
      { to: "/channels", label: "Channels", icon: "chat" },
      { to: "/sign-in", label: "Sign-in & signup", icon: "key" },
      { to: "/services", label: "Services", icon: "server" },
    ],
  },
  {
    section: "Insights",
    items: [
      { to: "/usage", label: "Usage & cost", icon: "chart" },
      { to: "/traces", label: "Traces", icon: "activity" },
      { to: "/audit", label: "Audit log", icon: "scroll" },
    ],
  },
];

export const USER_NAV: NavItem[] = [
  { to: "/home", label: "Home", icon: "home" },
  { to: "/connections", label: "Connections", icon: "link" },
  { to: "/my-traces", label: "My traces", icon: "activity" },
  { to: "/profile", label: "Profile", icon: "user" },
];

/** The navigation a user sees: admins get the admin sections plus "My view". */
export function navFor(isAdmin: boolean): { section: string; items: NavItem[] }[] {
  return isAdmin ? [...NAV, { section: "My view", items: USER_NAV }] : [{ section: "Workspace", items: USER_NAV }];
}

export function Shell() {
  const { user, isAdmin, logout } = useAuth();
  return (
    <div className="shell">
      <aside className="sidebar">
        <div className="brand">
          <span className="brand-mark">
            <Icon name="brain" size={18} />
          </span>
          <span className="brand-text">
            Company Brain
            <span className="brand-sub">{isAdmin ? "Admin console" : "Your workspace"}</span>
          </span>
        </div>
        <nav aria-label="Main">
          {navFor(isAdmin).map((group) => (
            <div key={group.section} className="nav-group">
              <div className="nav-section">{group.section}</div>
              {group.items.map((item) => (
                <NavLink key={item.to} to={item.to} className="nav-link" title={item.label}>
                  <Icon name={item.icon} size={17} />
                  <span className="nav-label">{item.label}</span>
                </NavLink>
              ))}
            </div>
          ))}
        </nav>
        <div className="sidebar-foot">
          <div className="user-chip">
            <Avatar name={user?.name} email={user?.email} />
            <div className="who">
              <strong>{user?.name || user?.email?.split("@")[0]}</strong>
              <span className="muted">{user?.email}</span>
            </div>
            <button
              type="button"
              className="icon-button"
              aria-label="Sign out"
              title="Sign out"
              onClick={() => void logout()}
            >
              <Icon name="logout" size={16} />
            </button>
          </div>
        </div>
      </aside>
      <main className="content">
        <Outlet />
      </main>
    </div>
  );
}
