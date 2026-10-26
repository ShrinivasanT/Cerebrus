/** Response shapes shared by several pages (frozen in wave 0). Page-specific types live with
 * the page. Mirrors control-plane schemas. */

export type UserStatus = "pending" | "active" | "disabled";

export interface UserOut {
  id: string;
  email: string;
  name: string | null;
  status: UserStatus;
  auth_provider: "password" | "google";
  roles: string[];
  departments: string[];
  created_at: string;
  approved_by: string | null;
  approved_at: string | null;
  /** Phase 7: when the user finished (or skipped) onboarding; null = show the wizard. */
  onboarded_at?: string | null;
}

export interface Page<T> {
  items: T[];
  total?: number;
  limit: number;
  offset: number;
}

export interface RoleOut {
  id: string;
  name: string;
  description: string | null;
}

export interface DepartmentOut {
  id: string;
  name: string;
}

export interface LevelOut {
  name: string;
  rank: number;
}

// --- Phase 7: user portal (/me/*) ----------------------------------------------------------

export interface MyDailyUsage {
  day: string;
  messages: number;
  llm_calls: number;
  tool_calls: number;
  prompt_tokens: number;
  completion_tokens: number;
  cost: number;
}

export interface MyUsageSummary {
  days: number;
  messages: number;
  llm_calls: number;
  tool_calls: number;
  prompt_tokens: number;
  completion_tokens: number;
  cost: number;
  llm_available: boolean;
}

export interface ChannelOut {
  id: string;
  label: string;
  available: boolean;
  linked: boolean;
  linked_at: string | null;
  bot_username: string | null;
}

export type ConnectionStatus = "connected" | "not_connected" | "error" | "unavailable";

export interface ConnectionOut {
  provider: string;
  label: string;
  description: string;
  level: "user" | "org";
  status: ConnectionStatus;
  account: string | null;
  error: string | null;
}

export interface ConnectStart {
  provider: string;
  redirect_url: string | null;
  status: "connected" | "redirect";
}

export interface LinkCodeOut {
  code: string;
  expires_at: string;
  instructions: string;
  deep_link: string | null;
}

export interface MyAccessOut {
  roles: string[];
  departments: string[];
  levels: Record<string, string>;
  toolkits: { toolkit: string; label: string; access: "none" | "read" | "write"; level: "user" | "org" }[];
}
