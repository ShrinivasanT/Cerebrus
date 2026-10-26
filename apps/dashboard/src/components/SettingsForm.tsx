/** Renders registry settings (SettingView) by type; one Save/Reset per row. Secrets are never
 * prefilled: the form shows "set …abcd" / "not set" and only sends what the admin typed. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { api, errorMessage } from "../api/client";
import "./components.css";

export type SettingType = "str" | "bool" | "int" | "enum" | "list" | "json";

export interface SettingView {
  key: string;
  group: string;
  type: SettingType;
  label: string;
  help: string;
  choices: string[];
  min: number | null;
  max: number | null;
  secret: boolean;
  services: string[];
  warning: string;
  source: "db" | "env" | "default" | "unset";
  value: unknown;
  is_set: boolean;
  hint: string | null;
  updated_at: string | null;
  updated_by: string | null;
}

export interface SettingsOut {
  revision: number;
  items: SettingView[];
}

export function secretStatus(item: Pick<SettingView, "is_set" | "hint">): string {
  if (!item.is_set) return "not set";
  return item.hint && item.hint !== "set" ? `set ${item.hint}` : "set";
}

function initialDraft(item: SettingView): unknown {
  if (item.secret) return "";
  switch (item.type) {
    case "bool":
      return item.value === true;
    case "list":
      return Array.isArray(item.value) ? (item.value as string[]) : [];
    case "int":
      return item.value === null || item.value === undefined ? "" : String(item.value);
    case "json":
      return item.value ? JSON.stringify(item.value, null, 2) : "";
    default:
      return item.value === null || item.value === undefined ? "" : String(item.value);
  }
}

/** Converts the draft to the value PUT to the API; throws Error with a readable message. */
function toValue(item: SettingView, draft: unknown): unknown {
  switch (item.type) {
    case "bool":
      return draft === true;
    case "int": {
      const n = Number(draft);
      if (draft === "" || !Number.isInteger(n)) throw new Error("Enter a whole number");
      return n;
    }
    case "list":
      if (Array.isArray(draft)) return draft;
      return String(draft)
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
    case "json":
      try {
        const parsed: unknown = JSON.parse(String(draft));
        if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) throw new Error();
        return parsed;
      } catch {
        throw new Error("Not a valid JSON object");
      }
    default:
      if (!String(draft).trim()) throw new Error("A value is required");
      return String(draft).trim();
  }
}

function SettingRow({ item, onChanged }: { item: SettingView; onChanged: () => void }) {
  const [draft, setDraft] = useState<unknown>(() => initialDraft(item));
  const [localError, setLocalError] = useState<string | null>(null);
  const [confirmClear, setConfirmClear] = useState(false);
  const [saved, setSaved] = useState(false);

  const save = useMutation({
    mutationFn: (value: unknown) =>
      api<SettingView>(`/admin/settings/${item.key}`, { method: "PUT", body: { value } }),
    onSuccess: () => {
      setSaved(true);
      setLocalError(null);
      if (item.secret) setDraft("");
      onChanged();
    },
  });
  const clear = useMutation({
    mutationFn: () => api<void>(`/admin/settings/${item.key}`, { method: "DELETE" }),
    onSuccess: () => {
      setConfirmClear(false);
      setSaved(false);
      setDraft(initialDraft({ ...item, value: null }));
      onChanged();
    },
  });

  const submit = () => {
    setSaved(false);
    try {
      save.mutate(toValue(item, draft));
      setLocalError(null);
    } catch (e) {
      setLocalError((e as Error).message);
    }
  };

  const onFile = (file: File | undefined) => {
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => setDraft(String(reader.result ?? ""));
    reader.onerror = () => setLocalError("Could not read the file");
    reader.readAsText(file);
  };

  const id = `setting-${item.key}`;
  const err = localError ?? (save.error ? errorMessage(save.error) : null) ?? (clear.error ? errorMessage(clear.error) : null);
  const canClear = item.source === "db" || (item.secret && item.is_set && item.source !== "env");

  let control: React.ReactNode;
  if (item.secret && item.type !== "json") {
    control = (
      <input
        id={id}
        type="password"
        autoComplete="new-password"
        placeholder={item.is_set ? "Enter a new value to replace" : "Enter a value"}
        value={String(draft)}
        onChange={(e) => setDraft(e.target.value)}
        aria-label={item.label}
      />
    );
  } else if (item.type === "json") {
    control = (
      <div style={{ width: "100%" }}>
        <textarea
          id={id}
          aria-label={item.label}
          placeholder={item.secret && item.is_set ? "Paste JSON to replace the stored value" : "Paste JSON"}
          value={String(draft)}
          onChange={(e) => setDraft(e.target.value)}
          spellCheck={false}
        />
        <input
          type="file"
          accept="application/json,.json"
          aria-label={`${item.label} file`}
          onChange={(e) => onFile(e.target.files?.[0])}
        />
      </div>
    );
  } else if (item.type === "enum") {
    control = (
      <select id={id} aria-label={item.label} value={String(draft)} onChange={(e) => setDraft(e.target.value)}>
        {item.value === null || item.value === undefined ? <option value="">(choose)</option> : null}
        {item.choices.map((c) => (
          <option key={c} value={c}>
            {c}
          </option>
        ))}
      </select>
    );
  } else if (item.type === "bool") {
    control = (
      <label className="choice">
        <input
          id={id}
          type="checkbox"
          role="switch"
          aria-label={item.label}
          checked={draft === true}
          onChange={(e) => setDraft(e.target.checked)}
        />
        {draft === true ? "On" : "Off"}
      </label>
    );
  } else if (item.type === "int") {
    control = (
      <input
        id={id}
        type="number"
        aria-label={item.label}
        min={item.min ?? undefined}
        max={item.max ?? undefined}
        value={String(draft)}
        onChange={(e) => setDraft(e.target.value)}
      />
    );
  } else if (item.type === "list" && item.choices.length > 0) {
    const selected = Array.isArray(draft) ? (draft as string[]) : [];
    control = (
      <div className="setting-controls" role="group" aria-label={item.label}>
        {item.choices.map((c) => (
          <label key={c} className="choice">
            <input
              type="checkbox"
              checked={selected.includes(c)}
              onChange={(e) =>
                setDraft(e.target.checked ? [...selected, c] : selected.filter((s) => s !== c))
              }
            />
            {c}
          </label>
        ))}
      </div>
    );
  } else if (item.type === "list") {
    control = (
      <input
        id={id}
        type="text"
        aria-label={item.label}
        placeholder="comma-separated"
        value={Array.isArray(draft) ? (draft as string[]).join(", ") : String(draft)}
        onChange={(e) => setDraft(e.target.value)}
      />
    );
  } else {
    control = (
      <input id={id} type="text" aria-label={item.label} value={String(draft)} onChange={(e) => setDraft(e.target.value)} />
    );
  }

  return (
    <div className="setting" data-testid={`setting-${item.key}`}>
      <div className="setting-head">
        <label htmlFor={id} className="setting-label">
          {item.label}
        </label>
        <span className="badge" title="Where the effective value comes from">
          {item.source}
        </span>
        {item.secret ? (
          <span className={`badge ${item.is_set ? "ok" : "warn"}`}>{secretStatus(item)}</span>
        ) : null}
      </div>
      {item.help ? <div className="setting-help">{item.help}</div> : null}
      {item.warning ? (
        <div className="setting-warning" role="note">
          {item.warning}
        </div>
      ) : null}
      <div className="setting-controls">
        {control}
        <button type="button" className="primary" onClick={submit} disabled={save.isPending}>
          {item.secret && item.is_set ? "Replace" : "Save"}
        </button>
        {canClear && !confirmClear ? (
          <button type="button" className="danger" onClick={() => setConfirmClear(true)}>
            {item.secret ? "Clear" : "Reset"}
          </button>
        ) : null}
        {confirmClear ? (
          <>
            <button type="button" className="danger" onClick={() => clear.mutate()} disabled={clear.isPending}>
              Confirm {item.secret ? "clear" : "reset"}
            </button>
            <button type="button" onClick={() => setConfirmClear(false)}>
              Cancel
            </button>
          </>
        ) : null}
        {saved ? <span className="badge ok">Saved</span> : null}
      </div>
      {err ? (
        <div className="error" role="alert">
          {err}
        </div>
      ) : null}
    </div>
  );
}

export function SettingsForm({ group, title }: { group: string; title?: string }) {
  const qc = useQueryClient();
  const q = useQuery({
    queryKey: ["settings", group],
    queryFn: () => api<SettingsOut>("/admin/settings", { query: { group } }),
  });
  const refresh = () => {
    void qc.invalidateQueries({ queryKey: ["settings", group] });
    void qc.invalidateQueries({ queryKey: ["services"] });
  };

  return (
    <section className="card" aria-label={title ?? `${group} settings`}>
      {title ? <h2>{title}</h2> : null}
      {q.isPending ? <p className="muted">Loading…</p> : null}
      {q.error ? (
        <p className="error" role="alert">
          {errorMessage(q.error)}
        </p>
      ) : null}
      {q.data?.items.map((item) => (
        <SettingRow key={item.key} item={item} onChanged={refresh} />
      ))}
      {q.data ? <p className="muted">Config revision {q.data.revision}. Services pick up changes within about 30 seconds.</p> : null}
    </section>
  );
}
