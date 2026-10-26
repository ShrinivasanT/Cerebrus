import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router";

import { api, errorMessage } from "../../api/client";
import type { ChannelOut, ConnectionOut, MyDailyUsage, MyUsageSummary } from "../../api/types";
import { useAuth } from "../../auth";
import { MyUsageChart } from "../../components/charts/MyUsageChart";
import { Icon } from "../../components/Icon";
import { Empty, Loading, PageHeader, StatTile, count, money } from "../../components/ui";
import { CHANNELS_KEY, CONNECTIONS_KEY } from "../connections/cards";

function greeting(): string {
  const h = new Date().getHours();
  return h < 12 ? "Good morning" : h < 18 ? "Good afternoon" : "Good evening";
}

export default function HomePage() {
  const { user } = useAuth();
  const summary = useQuery({
    queryKey: ["me", "usage", "summary"],
    queryFn: () => api<MyUsageSummary>("/me/usage/summary", { query: { days: 30 } }),
  });
  const daily = useQuery({ queryKey: ["me", "usage", "daily"], queryFn: () => api<MyDailyUsage[]>("/me/usage/daily") });
  const channels = useQuery({ queryKey: CHANNELS_KEY, queryFn: () => api<ChannelOut[]>("/me/channels") });
  const conns = useQuery({ queryKey: CONNECTIONS_KEY, queryFn: () => api<ConnectionOut[]>("/me/connections") });

  const s = summary.data;
  const name = user?.name?.split(" ")[0] || user?.email?.split("@")[0] || "there";
  const linked = channels.data?.some((c) => c.linked) ?? false;
  const steps = [
    { done: linked, label: "Link a chat channel" },
    ...(conns.data ?? []).map((c) => ({ done: c.status === "connected", label: `Connect ${c.label}` })),
  ];
  const remaining = steps.filter((x) => !x.done).length;
  const error = summary.error ?? daily.error;

  return (
    <div className="stack loose">
      <PageHeader
        eyebrow="Home"
        title={`${greeting()}, ${name}`}
        lead="Your own activity with the company brain over the last 30 days."
        actions={
          <Link to="/connections" className="btn">
            <Icon name="link" size={15} /> Manage connections
          </Link>
        }
      />
      {error ? <p className="error" role="alert">{errorMessage(error)}</p> : null}

      <div className="grid-tiles">
        <StatTile label="Messages" value={s ? count(s.messages) : "–"} icon="chat" tone="c1" foot="Questions you asked" />
        <StatTile label="LLM calls" value={s ? count(s.llm_calls) : "–"} icon="sparkles" tone="c2" foot={s ? `${count(s.prompt_tokens + s.completion_tokens)} tokens` : " "} />
        <StatTile label="Tool calls" value={s ? count(s.tool_calls) : "–"} icon="tool" tone="c3" foot="Gmail, Calendar, GitHub" />
        <StatTile label="Cost" value={s ? money(s.cost) : "–"} icon="dollar" tone="c4" foot={s && !s.llm_available ? "LLM usage unavailable" : "Your chat traffic"} />
      </div>

      <div className="grid-2" style={{ gridTemplateColumns: "minmax(0, 2fr) minmax(0, 1fr)" }}>
        <section className="card stack" aria-label="Daily usage">
          <div className="card-head">
            <div>
              <h2>Daily activity</h2>
              <div className="sub">Messages, LLM calls and tool calls per day, with cost.</div>
            </div>
          </div>
          {daily.isPending ? <Loading /> : null}
          {daily.data && s && s.messages + s.llm_calls + s.tool_calls === 0 ? (
            <Empty
              icon="chat"
              title="No activity yet"
              action={
                <Link to="/connections" className="btn primary">
                  Link Telegram to get started <Icon name="arrowRight" size={15} />
                </Link>
              }
            >
              Link a chat channel on the Connections page, then ask the bot a question.
            </Empty>
          ) : daily.data ? (
            <MyUsageChart rows={daily.data} />
          ) : null}
        </section>

        <section className="card stack" aria-label="Setup">
          <div className="card-head">
            <div>
              <h2>{remaining === 0 && steps.length > 0 ? "All set" : "Get set up"}</h2>
              <div className="sub">
                {remaining === 0 ? "Everything is connected." : `${remaining} optional step${remaining === 1 ? "" : "s"} left`}
              </div>
            </div>
          </div>
          {channels.isPending || conns.isPending ? <Loading /> : null}
          <ul className="checklist">
            {steps.map((x) => (
              <li key={x.label}>
                <span className={`check${x.done ? " done" : ""}`}>
                  <Icon name="check" size={13} strokeWidth={2.6} />
                </span>
                <span style={{ color: x.done ? "var(--muted)" : "var(--text)" }}>{x.label}</span>
              </li>
            ))}
          </ul>
          <hr className="divider" />
          <div className="stack tight">
            <h3>Try asking</h3>
            <p className="muted">“What's on the Q3 roadmap?”</p>
            <p className="muted">“Summarise my unread email.”</p>
            <p className="muted">“What meetings do I have tomorrow?”</p>
          </div>
          <Link to="/my-traces" className="row" style={{ fontWeight: 550 }}>
            See your traces <Icon name="arrowRight" size={14} />
          </Link>
        </section>
      </div>
    </div>
  );
}
