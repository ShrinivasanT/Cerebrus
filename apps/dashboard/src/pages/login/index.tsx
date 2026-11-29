import { useState, type FormEvent } from "react";
import { Link, Navigate, useNavigate, useSearchParams } from "react-router";

import { errorMessage } from "../../api/client";
import { useAuth } from "../../auth";
import { AuthLayout } from "../../components/AuthLayout";

export const LOGIN_ERRORS: Record<string, string> = {
  domain: "Your email domain is not allowed to sign in.",
  unverified: "Your Google email address is not verified.",
  conflict: "An account with this email already exists with a different sign-in method.",
  disabled: "Your account is disabled. Contact an administrator.",
  failed: "Google sign-in failed. Please try again.",
};

export default function LoginPage() {
  const { status, login, loginWithGoogle } = useAuth();
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const code = params.get("error");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  if (status === "authenticated") return <Navigate to="/" replace />;

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await login(email, password);
      void navigate("/", { replace: true });
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  const urlError = code ? (LOGIN_ERRORS[code] ?? LOGIN_ERRORS.failed) : null;
  return (
    <AuthLayout>
      <div>
        <h1>Welcome back</h1>
        <p className="lead">Sign in to Cerebrus, your company brain.</p>
      </div>
      {urlError && (
        <p className="error" role="alert">
          {urlError}
        </p>
      )}
      <form className="stack" onSubmit={(e) => void submit(e)}>
        <label>
          Email
          <input
            type="email"
            autoComplete="username"
            placeholder="you@company.com"
            required
            value={email}
            onChange={(e) => setEmail(e.target.value)}
          />
        </label>
        <label>
          Password
          <input
            type="password"
            autoComplete="current-password"
            required
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
        </label>
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        <button type="submit" className="primary" disabled={busy}>
          Sign in
        </button>
      </form>
      <div className="or">or</div>
      <button type="button" className="google-button" onClick={loginWithGoogle}>
        <svg width="16" height="16" viewBox="0 0 24 24" aria-hidden="true">
          <path fill="#4285F4" d="M23.5 12.3c0-.8-.1-1.6-.2-2.3H12v4.4h6.5a5.6 5.6 0 0 1-2.4 3.7v3h3.9c2.3-2.1 3.5-5.2 3.5-8.8Z" />
          <path fill="#34A853" d="M12 24c3.2 0 6-1.1 8-2.9l-3.9-3a7.2 7.2 0 0 1-10.8-3.8H1.3v3.1A12 12 0 0 0 12 24Z" />
          <path fill="#FBBC05" d="M5.3 14.3a7.2 7.2 0 0 1 0-4.6V6.6h-4a12 12 0 0 0 0 10.8l4-3.1Z" />
          <path fill="#EA4335" d="M12 4.8c1.8 0 3.3.6 4.6 1.8l3.4-3.4A12 12 0 0 0 1.3 6.6l4 3.1A7.2 7.2 0 0 1 12 4.8Z" />
        </svg>
        Sign in with Google
      </button>
      <p className="muted" style={{ textAlign: "center" }}>
        No account? <Link to="/signup">Request access</Link>
      </p>
    </AuthLayout>
  );
}
