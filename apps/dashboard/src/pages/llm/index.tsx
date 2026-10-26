import { useMutation } from "@tanstack/react-query";

import { api, errorMessage } from "../../api/client";
import { SettingsForm } from "../../components/SettingsForm";
import { PageHeader } from "../../components/ui";

interface LlmTestResult {
  model: string;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  cost_usd: number | null;
  fallback_used: boolean;
}

export default function LlmPage() {
  const test = useMutation({
    mutationFn: () => api<LlmTestResult>("/admin/llm/test", { method: "POST", body: {} }),
  });
  const r = test.data;
  return (
    <div className="stack">
      <PageHeader eyebrow="System" title="LLM & keys" lead="Provider keys and the models the gateway routes to." />
      <SettingsForm group="llm" title="Providers and models" />
      <section className="card stack" aria-label="Test the gateway">
        <h2>Test</h2>
        <p className="muted">Sends one tiny prompt through the gateway with the current models.</p>
        <div className="row">
          <button type="button" className="primary" onClick={() => test.mutate()} disabled={test.isPending}>
            {test.isPending ? "Testing…" : "Test gateway"}
          </button>
        </div>
        {test.error ? (
          <p className="error" role="alert">
            {errorMessage(test.error)}
          </p>
        ) : null}
        {r ? (
          <div role="status">
            <p>
              Model <strong>{r.model}</strong>
              {r.fallback_used ? <span className="badge warn">fallback used</span> : null}
            </p>
            <p className="muted">
              {r.prompt_tokens} prompt + {r.completion_tokens} completion = {r.total_tokens} tokens
              {r.cost_usd !== null ? `, $${r.cost_usd.toFixed(6)}` : ""}
            </p>
          </div>
        ) : null}
      </section>
    </div>
  );
}
