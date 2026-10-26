import { SettingsForm } from "../../components/SettingsForm";
import { PageHeader } from "../../components/ui";

export default function SignInSettingsPage() {
  const redirectUri = `${window.location.origin}/api/auth/google/callback`;
  return (
    <div className="stack">
      <PageHeader eyebrow="System" title="Sign-in & signup" lead="Google sign-in and who may request an account." />
      <p className="muted">
        Register this redirect URI on the Google OAuth client: <code>{redirectUri}</code>
      </p>
      <SettingsForm group="oidc" title="Google sign-in" />
      <SettingsForm group="signup" title="Email/password signup" />
    </div>
  );
}
