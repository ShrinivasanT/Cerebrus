import { useMutation } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link } from "react-router";

import { ApiError, api } from "../../api/client";
import { AuthLayout } from "../../components/AuthLayout";
import { Icon } from "../../components/Icon";

export function signupMessage(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 403) return "Sign-up is disabled. Ask an administrator for an account.";
    if (err.status === 422) {
      if (typeof err.detail === "string") return err.detail;
      if (Array.isArray(err.detail)) {
        return err.detail
          .map((d) => (d && typeof d === "object" && "msg" in d ? String(d.msg) : String(d)))
          .join("; ");
      }
      return "Please check the details you entered.";
    }
    if (err.status === 429) return "Too many attempts. Try again later.";
  }
  return "Sign-up failed. Please try again.";
}

export default function SignupPage() {
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const signup = useMutation({
    mutationFn: () =>
      api<{ status: string }>("/auth/signup", {
        method: "POST",
        anonymous: true,
        body: { email, password, name: name.trim() || undefined },
      }),
  });

  function submit(event: FormEvent) {
    event.preventDefault();
    signup.mutate();
  }

  if (signup.isSuccess) {
    return (
      <AuthLayout>
        <div className="hero-emoji">
          <Icon name="check" size={28} strokeWidth={2.4} />
        </div>
        <div>
          <h1>Request received</h1>
          <p className="lead" role="status">
            Thanks. An admin will review your request. You can sign in once it is approved.
          </p>
        </div>
        <Link to="/login">Back to sign in</Link>
      </AuthLayout>
    );
  }
  return (
    <AuthLayout>
      <div>
        <h1>Request access</h1>
        <p className="lead">An admin approves new accounts. You will get a short setup after that.</p>
      </div>
      <form className="stack" onSubmit={submit}>
        <label>
          Email
          <input
            type="email"
            autoComplete="username"
            required
            value={email}
            onChange={(e) => setEmail(e.target.value)}
          />
        </label>
        <label>
          Name (optional)
          <input
            type="text"
            autoComplete="name"
            maxLength={200}
            value={name}
            onChange={(e) => setName(e.target.value)}
          />
        </label>
        <label>
          Password
          <input
            type="password"
            autoComplete="new-password"
            required
            minLength={12}
            maxLength={1024}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
          <span className="muted" style={{ fontWeight: 400, fontSize: 12.5 }}>At least 12 characters.</span>
        </label>
        {signup.isError && (
          <p className="error" role="alert">
            {signupMessage(signup.error)}
          </p>
        )}
        <button type="submit" className="primary" disabled={signup.isPending}>
          Request access
        </button>
      </form>
      <p className="muted" style={{ textAlign: "center" }}>
        Already have an account? <Link to="/login">Sign in</Link>
      </p>
    </AuthLayout>
  );
}
