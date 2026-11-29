/**
 * Auth module (track D1).
 *
 * AuthProvider keeps the access token in memory only, restores the session on load via
 * POST /auth/session/refresh (httpOnly cookie, header X-CB-Client: dashboard) and wires the
 * api client through configureAuth(). The refresh token rotates on every call, so concurrent
 * refreshes (StrictMode double effects, parallel 401s) share one in-flight request.
 */
import { useQueryClient } from "@tanstack/react-query";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { Navigate, useLocation } from "react-router";

import { api, configureAuth } from "../api/client";
import { Icon } from "../components/Icon";
import type { UserOut } from "../api/types";

export type AuthStatus = "loading" | "anonymous" | "authenticated";

export interface AuthState {
  user: UserOut | null;
  status: AuthStatus;
  isAdmin: boolean;
  login: (email: string, password: string) => Promise<void>;
  loginWithGoogle: () => void;
  logout: () => Promise<void>;
  /** Re-read GET /me (e.g. after onboarding) without a new session. */
  reloadUser: () => Promise<void>;
}

interface SessionOut {
  access_token: string;
  token_type: string;
  expires_in: number;
  user: UserOut;
}

const CLIENT_HEADER = { "X-CB-Client": "dashboard" };
export const GOOGLE_START_URL = "/api/auth/google/start";

let inflight: Promise<SessionOut | null> | null = null;

/** POST /auth/session/refresh, deduplicated. Resolves null when there is no valid session. */
function refreshSession(): Promise<SessionOut | null> {
  if (!inflight) {
    inflight = api<SessionOut>("/auth/session/refresh", {
      method: "POST",
      headers: CLIENT_HEADER,
      anonymous: true,
    })
      .catch(() => null)
      .finally(() => {
        inflight = null;
      });
  }
  return inflight;
}

const ANONYMOUS: AuthState = {
  user: null,
  status: "anonymous",
  isAdmin: false,
  login: async () => undefined,
  loginWithGoogle: () => undefined,
  logout: async () => undefined,
  reloadUser: async () => undefined,
};

const AuthContext = createContext<AuthState>(ANONYMOUS);

export function AuthProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const tokenRef = useRef<string | null>(null);
  const [user, setUser] = useState<UserOut | null>(null);
  const [status, setStatus] = useState<AuthStatus>("loading");

  const apply = useCallback((session: SessionOut | null) => {
    tokenRef.current = session ? session.access_token : null;
    setUser(session ? session.user : null);
    setStatus(session ? "authenticated" : "anonymous");
  }, []);

  useEffect(() => {
    let live = true;
    configureAuth({
      getToken: () => tokenRef.current,
      refresh: async () => {
        const session = await refreshSession();
        if (live) apply(session);
        return session ? session.access_token : null;
      },
      onUnauthorized: () => {
        if (live) apply(null);
      },
    });
    void refreshSession().then((session) => {
      if (live) apply(session);
    });
    return () => {
      live = false;
    };
  }, [apply]);

  const login = useCallback(
    async (email: string, password: string) => {
      const session = await api<SessionOut>("/auth/session/login", {
        method: "POST",
        body: { email, password },
        headers: CLIENT_HEADER,
        anonymous: true,
      });
      apply(session);
    },
    [apply],
  );

  const loginWithGoogle = useCallback(() => {
    window.location.assign(GOOGLE_START_URL);
  }, []);

  const logout = useCallback(async () => {
    try {
      await api<void>("/auth/session/logout", {
        method: "POST",
        headers: CLIENT_HEADER,
        anonymous: true,
      });
    } catch {
      // The cookie may already be gone; the local session is cleared either way.
    }
    apply(null);
    queryClient.clear();
  }, [apply, queryClient]);

  const reloadUser = useCallback(async () => {
    const me = await api<UserOut>("/me");
    setUser(me);
  }, []);

  const value = useMemo<AuthState>(
    () => ({
      user,
      status,
      isAdmin: user?.roles.includes("admin") ?? false,
      login,
      loginWithGoogle,
      logout,
      reloadUser,
    }),
    [user, status, login, loginWithGoogle, logout, reloadUser],
  );
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthState {
  return useContext(AuthContext);
}

function LoadingScreen() {
  return (
    <div className="loading-screen" role="status" aria-label="Loading">
      {/* Static mark when the viewer asks for reduced motion; the GIF can't be paused by CSS. */}
      <picture>
        <source srcSet="/mark.png" media="(prefers-reduced-motion: reduce)" />
        <img className="loading-mark" src="/loading.gif" alt="" width={96} height={96} />
      </picture>
      <span className="muted" style={{ position: "absolute", left: -9999 }}>
        Loading…
      </span>
    </div>
  );
}

export function RequireAuth({ children }: { children: ReactNode }) {
  const { user, status } = useAuth();
  const { pathname } = useLocation();
  if (status === "loading") return <LoadingScreen />;
  if (status === "anonymous" || !user || user.status === "disabled") {
    return <Navigate to="/login" replace />;
  }
  if (user.status === "pending" && pathname !== "/pending") {
    return <Navigate to="/pending" replace />;
  }
  return <>{children}</>;
}

/** Admin pages. ``fallback`` replaces the "No access" card (the app sends users home). */
export function RequireAdmin({ children, fallback }: { children: ReactNode; fallback?: ReactNode }) {
  const { isAdmin, logout } = useAuth();
  if (!isAdmin) {
    if (fallback !== undefined) return <>{fallback}</>;
    return (
      <div className="center-page">
        <div className="card stack center-card" role="alert">
          <div className="halo">
            <Icon name="lock" size={24} />
          </div>
          <h1>No access</h1>
          <p className="muted">
            This page is for administrators. Your account does not have the admin role.
          </p>
          <div>
            <button type="button" onClick={() => void logout()}>
              Sign out
            </button>
          </div>
        </div>
      </div>
    );
  }
  return <>{children}</>;
}

/** Sends an active user who has not finished onboarding to the wizard (admins skip it). */
export function RequireOnboarded({ children }: { children: ReactNode }) {
  const { user, isAdmin } = useAuth();
  if (user && !isAdmin && user.status === "active" && user.onboarded_at === null) {
    return <Navigate to="/welcome" replace />;
  }
  return <>{children}</>;
}
