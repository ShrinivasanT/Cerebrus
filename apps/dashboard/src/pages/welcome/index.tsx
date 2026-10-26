/** Onboarding wizard (Phase 7): link a chat channel, connect providers, done. Every step can be
 * skipped; finishing records onboarded_at and opens Home. */
import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Navigate, useNavigate, useSearchParams } from "react-router";

import { api, errorMessage } from "../../api/client";
import type { ChannelOut, ConnectionOut } from "../../api/types";
import { useAuth } from "../../auth";
import { Icon } from "../../components/Icon";
import { ProviderLogo } from "../../components/ui";
import { CHANNELS_KEY, CONNECTIONS_KEY, ChannelsCard, ProvidersCard } from "../connections/cards";

const STEPS = ["Link a chat app", "Connect your accounts", "All set"];

export default function WelcomePage() {
  const { user, isAdmin, reloadUser, logout } = useAuth();
  const navigate = useNavigate();
  const [params] = useSearchParams();
  // Coming back from a provider's consent screen lands on the accounts step.
  const [step, setStep] = useState(params.get("connected") || params.get("error") ? 1 : 0);
  const channels = useQuery({ queryKey: CHANNELS_KEY, queryFn: () => api<ChannelOut[]>("/me/channels") });
  const conns = useQuery({ queryKey: CONNECTIONS_KEY, queryFn: () => api<ConnectionOut[]>("/me/connections") });
  const finish = useMutation({
    mutationFn: () => api<{ onboarded_at: string }>("/me/onboarding/complete", { method: "POST" }),
    onSuccess: async () => {
      await reloadUser();
      void navigate("/home", { replace: true });
    },
  });

  if (isAdmin || (user && user.onboarded_at)) return <Navigate to="/" replace />;
  const name = user?.name?.split(" ")[0] || user?.email?.split("@")[0] || "there";
  const linked = channels.data?.filter((c) => c.linked) ?? [];
  const connected = conns.data?.filter((c) => c.status === "connected") ?? [];

  return (
    <div className="wizard">
      <div className="wizard-top">
        <div className="brand" style={{ padding: 0 }}>
          <span className="brand-mark">
            <Icon name="brain" size={18} />
          </span>
          Company Brain
        </div>
        <button type="button" className="ghost sm" onClick={() => void logout()}>
          Sign out
        </button>
      </div>
      <div className="steps" aria-label="Progress">
        {STEPS.map((label, i) => (
          <div key={label} className={`step${i === step ? " on" : i < step ? " done" : ""}`}>
            <div className="bar" />
            <span>
              {i + 1}. {label}
            </span>
          </div>
        ))}
      </div>

      <div className="card wizard-card stack loose">
        {step === 0 ? (
          <>
            <div className="stack tight">
              <h1>Welcome, {name}</h1>
              <p className="muted">
                Your account is approved. Link a chat app so you can ask the company brain questions and get answers
                with sources. You can skip this and do it later from Connections.
              </p>
            </div>
            <ChannelsCard />
          </>
        ) : null}
        {step === 1 ? (
          <>
            <div className="stack tight">
              <h1>Connect your accounts</h1>
              <p className="muted">
                Everything here is optional. With your Drive, mail and calendar connected, answers can use your own
                files and schedule. Only you can use your connections.
              </p>
            </div>
            <ProvidersCard returnTo="welcome" title="Accounts" />
          </>
        ) : null}
        {step === 2 ? (
          <div className="stack" style={{ alignItems: "center", textAlign: "center", padding: "12px 0" }}>
            <div className="hero-emoji">
              <Icon name="sparkles" size={30} />
            </div>
            <h1>You're all set</h1>
            <p className="muted" style={{ maxWidth: 480 }}>
              {linked.length || connected.length
                ? "Here is what is connected. You can change it any time on the Connections page."
                : "Nothing is connected yet, and that is fine: the bot still answers from company documents you can open."}
            </p>
            <div className="row" style={{ justifyContent: "center" }}>
              {[...linked.map((c) => c.id), ...connected.map((c) => c.provider)].map((id) => (
                <ProviderLogo key={id} id={id} />
              ))}
            </div>
            {finish.error ? <p className="error">{errorMessage(finish.error)}</p> : null}
          </div>
        ) : null}

        <div className="wizard-foot">
          {step > 0 ? (
            <button type="button" className="ghost" onClick={() => setStep(step - 1)}>
              <Icon name="arrowLeft" size={15} /> Back
            </button>
          ) : (
            <span />
          )}
          <div className="row">
            {step < 2 ? (
              <>
                <button type="button" className="ghost" onClick={() => setStep(step + 1)}>
                  Skip
                </button>
                <button type="button" className="primary" onClick={() => setStep(step + 1)}>
                  Continue <Icon name="arrowRight" size={15} />
                </button>
              </>
            ) : (
              <button type="button" className="gradient lg" disabled={finish.isPending} onClick={() => finish.mutate()}>
                Go to my home <Icon name="arrowRight" size={16} />
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
