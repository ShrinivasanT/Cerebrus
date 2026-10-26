import { Navigate } from "react-router";

import { useAuth } from "../../auth";
import { Icon } from "../../components/Icon";

export default function PendingPage() {
  const { user, logout } = useAuth();
  if (user && user.status === "active") return <Navigate to="/" replace />;
  return (
    <main className="center-page">
      <div className="card stack center-card">
        <div className="halo">
          <Icon name="clock" size={26} />
        </div>
        <h1>Waiting for approval</h1>
        <p className="muted">
          Your account{user ? ` (${user.email})` : ""} is waiting for an administrator to approve
          it. Sign in again once you have been approved; a short setup will help you link Telegram
          and connect your accounts.
        </p>
        <div>
          <button type="button" onClick={() => void logout()}>
            Sign out
          </button>
        </div>
      </div>
    </main>
  );
}
