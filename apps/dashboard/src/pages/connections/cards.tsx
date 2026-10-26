/** Chat channel and provider cards, shared by the Connections page and the onboarding wizard. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import { api, errorMessage } from "../../api/client";
import type { ChannelOut, ConnectionOut, ConnectStart, LinkCodeOut } from "../../api/types";
import { Icon } from "../../components/Icon";
import { Loading, ProviderLogo } from "../../components/ui";
import "../../components/components.css";

export const CHANNELS_KEY = ["me", "channels"];
export const CONNECTIONS_KEY = ["me", "connections"];

function useCountdown(until: string | null): string | null {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!until) return undefined;
    const t = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(t);
  }, [until]);
  if (!until) return null;
  const left = Math.max(0, Math.round((new Date(until).getTime() - now) / 1000));
  return `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`;
}

function CopyButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      className="sm"
      onClick={() => {
        void navigator.clipboard?.writeText(text).then(() => {
          setCopied(true);
          window.setTimeout(() => setCopied(false), 1500);
        });
      }}
    >
      <Icon name={copied ? "check" : "copy"} size={14} />
      {copied ? "Copied" : "Copy"}
    </button>
  );
}

export function ChannelsCard() {
  const qc = useQueryClient();
  const [code, setCode] = useState<LinkCodeOut | null>(null);
  const channels = useQuery({
    queryKey: CHANNELS_KEY,
    queryFn: () => api<ChannelOut[]>("/me/channels"),
    // While a code is on screen, notice the link as soon as the bot redeems it.
    refetchInterval: code ? 4000 : false,
  });
  const create = useMutation({
    mutationFn: (channel: string) => api<LinkCodeOut>("/me/link-codes", { method: "POST", body: { channel } }),
    onSuccess: (out) => setCode(out),
  });
  const unlink = useMutation({
    mutationFn: (channel: string) => api<void>(`/me/identities/${channel}`, { method: "DELETE" }),
    onSuccess: () => void qc.invalidateQueries({ queryKey: CHANNELS_KEY }),
  });
  const left = useCountdown(code?.expires_at ?? null);
  const telegram = channels.data?.find((c) => c.id === "telegram");
  useEffect(() => {
    if (telegram?.linked) setCode(null);
  }, [telegram?.linked]);

  return (
    <section className="card stack" aria-label="Chat channels">
      <div className="card-head">
        <div>
          <h2>Chat channels</h2>
          <div className="sub">Link a chat app to ask the company brain questions from your phone.</div>
        </div>
      </div>
      {channels.isPending ? <Loading /> : null}
      {channels.error ? <p className="error">{errorMessage(channels.error)}</p> : null}
      <div className="conn-list">
        {channels.data?.map((c) => (
          <div key={c.id} className="conn">
            <ProviderLogo id={c.id} />
            <div className="conn-body">
              <div className="title">
                {c.label}
                {!c.available ? (
                  <span className="badge plain">Coming soon</span>
                ) : c.linked ? (
                  <span className="badge ok">Linked</span>
                ) : (
                  <span className="badge">Not linked</span>
                )}
              </div>
              <div className="desc">
                {!c.available
                  ? "Support for this channel is on the way."
                  : c.linked
                    ? `Linked${c.linked_at ? ` on ${new Date(c.linked_at).toLocaleDateString()}` : ""}. Message the bot any time.`
                    : "Get a one-time code and send it to the bot to link this account."}
              </div>
              {c.id === "telegram" && code && !c.linked ? (
                <div className="link-code" aria-label="Link code">
                  <div className="row between">
                    <span className="code-value">{code.code}</span>
                    <span className="badge info plain">
                      <Icon name="clock" size={12} /> expires in {left}
                    </span>
                  </div>
                  <div className="muted">
                    {code.deep_link ? (
                      <>Open the bot and press Start, or send </>
                    ) : (
                      <>Send this message to the Telegram bot: </>
                    )}
                    <span className="kbd">/link {code.code}</span>
                  </div>
                  <div className="row">
                    {code.deep_link ? (
                      <a className="btn primary" href={code.deep_link} target="_blank" rel="noreferrer">
                        <Icon name="send" size={15} /> Open in Telegram
                      </a>
                    ) : null}
                    <CopyButton text={`/link ${code.code}`} />
                    <span className="row muted" style={{ fontSize: 12.5 }}>
                      <span className="spinner" style={{ width: 14, height: 14, borderWidth: 2 }} /> Waiting for
                      the bot…
                    </span>
                  </div>
                </div>
              ) : null}
            </div>
            <div className="conn-actions">
              {c.available && c.linked ? (
                <button
                  type="button"
                  className="danger sm"
                  disabled={unlink.isPending}
                  onClick={() => unlink.mutate(c.id)}
                >
                  Unlink
                </button>
              ) : null}
              {c.available && !c.linked ? (
                <button
                  type="button"
                  className="primary"
                  disabled={create.isPending}
                  onClick={() => create.mutate(c.id)}
                >
                  <Icon name="link" size={15} />
                  {code ? "New code" : `Link ${c.label}`}
                </button>
              ) : null}
            </div>
          </div>
        ))}
      </div>
      {create.error ? <p className="error">{errorMessage(create.error)}</p> : null}
      {unlink.error ? <p className="error">{errorMessage(unlink.error)}</p> : null}
    </section>
  );
}

const STATUS: Record<ConnectionOut["status"], { label: string; tone: string }> = {
  connected: { label: "Connected", tone: "ok" },
  not_connected: { label: "Not connected", tone: "" },
  error: { label: "Needs attention", tone: "warn" },
  unavailable: { label: "Unavailable", tone: "plain" },
};

export function ProvidersCard({
  returnTo = "connections",
  title = "Your accounts",
}: {
  returnTo?: "connections" | "welcome";
  title?: string;
}) {
  const qc = useQueryClient();
  const conns = useQuery({ queryKey: CONNECTIONS_KEY, queryFn: () => api<ConnectionOut[]>("/me/connections") });
  const connect = useMutation({
    mutationFn: (provider: string) =>
      api<ConnectStart>(`/me/connections/${provider}/connect`, { method: "POST", query: { return_to: returnTo } }),
    onSuccess: (out) => {
      if (out.redirect_url) window.location.assign(out.redirect_url);
      else void qc.invalidateQueries({ queryKey: CONNECTIONS_KEY });
    },
  });
  const disconnect = useMutation({
    mutationFn: (provider: string) => api<void>(`/me/connections/${provider}`, { method: "DELETE" }),
    onSuccess: () => void qc.invalidateQueries({ queryKey: CONNECTIONS_KEY }),
  });
  const busy = connect.isPending || disconnect.isPending;

  return (
    <section className="card stack" aria-label="Accounts">
      <div className="card-head">
        <div>
          <h2>{title}</h2>
          <div className="sub">
            Optional. Each connection gives the assistant more of your own context; you can disconnect at any time.
          </div>
        </div>
      </div>
      {conns.isPending ? <Loading /> : null}
      {conns.error ? <p className="error">{errorMessage(conns.error)}</p> : null}
      {conns.data && conns.data.length === 0 ? (
        <p className="muted">Your admin has not enabled any providers yet.</p>
      ) : null}
      <div className="conn-list">
        {conns.data?.map((c) => {
          const s = STATUS[c.status];
          return (
            <div key={c.provider} className="conn">
              <ProviderLogo id={c.provider} />
              <div className="conn-body">
                <div className="title">
                  {c.label}
                  <span className={`badge ${s.tone}`}>{s.label}</span>
                </div>
                <div className="desc">
                  {c.account ? <span style={{ color: "var(--text-2)" }}>{c.account} · </span> : null}
                  {c.status === "error"
                    ? "We could not read your account with the saved access. Reconnect to fix it."
                    : c.description}
                </div>
              </div>
              <div className="conn-actions">
                {c.status === "connected" ? (
                  <button
                    type="button"
                    className="danger sm"
                    disabled={busy}
                    onClick={() => disconnect.mutate(c.provider)}
                  >
                    Disconnect
                  </button>
                ) : (
                  <button
                    type="button"
                    className={c.status === "error" ? "" : "primary"}
                    disabled={busy || c.status === "unavailable"}
                    onClick={() => connect.mutate(c.provider)}
                  >
                    {c.status === "error" ? "Reconnect" : `Connect`}
                  </button>
                )}
              </div>
            </div>
          );
        })}
      </div>
      {connect.error ? <p className="error">{errorMessage(connect.error)}</p> : null}
      {disconnect.error ? <p className="error">{errorMessage(disconnect.error)}</p> : null}
    </section>
  );
}
