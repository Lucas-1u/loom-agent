export type EventType =
  | "task.start"
  | "task.end"
  | "plan"
  | "thinking"
  | "llm.usage"
  | "act"
  | "observe"
  | "tool.call"
  | "tool.result"
  | "approval.request"
  | "approval.decision"
  | "approval.expired"
  | "user_input.request"
  | "user_input.response"
  | "user_input.expired"
  | "user.steer"
  | "permission.mode"
  | "reflect"
  | "final_answer"
  | "error"
  | "budget.exceeded"
  | "context.compacted"
  | "rag.retrieve"
  | "rag.result"
  | "workflow.state"
  | "state.snapshot";

export type PermissionMode = "read-only" | "workspace-write" | "full-access" | "desktop";

export interface AgentEvent {
  seq: number;
  ts: number;
  task_id: string;
  turn?: number;
  type: EventType | (string & {});
  data: Record<string, unknown>;
}

export interface EventEnvelope {
  id: number;
  task_id: string;
  session_id: string;
  size?: number;
  event: AgentEvent;
}

export interface Session {
  session_id: string;
  title: string;
  workspace: string;
  created_at: number;
  updated_at: number;
}

export interface TaskSnapshot {
  task_id: string;
  session_id: string;
  goal: string;
  status: string;
  model?: string;
  workspace?: string;
  created_at?: number;
  started_at?: number | null;
  ended_at?: number | null;
  end_reason?: string | null;
  result?: string | null;
  turn?: number;
  queued?: boolean;
  events_available?: boolean;
  parent_task_id?: string | null;
}

export interface ChatMessage {
  message_id: number | string;
  session_id: string;
  task_id: string | null;
  role: "user" | "assistant" | string;
  kind?: "steer" | string;
  content: string;
  created_at: number;
}

export interface BranchNode {
  node_id: string;
  session_id: string;
  task_id: string;
  parent_node_id: string | null;
  parent_task_id: string | null;
  from_seq: number | null;
  label: string | null;
  summary: string | null;
  created_at: number;
}

export interface McpServerState {
  id: string;
  state: "connected" | "failed" | "starting" | string;
  tools: string[];
  error?: string | null;
}

export interface McpStatus {
  enabled: boolean;
  servers: McpServerState[];
  tools: string[];
}

export interface HealthResponse {
  ok: boolean;
  version?: string;
  phase?: string;
  provider?: string;
  model?: string;
  main_vision?: boolean;
  scheduler?: {
    max_global: number;
    running: number;
    queued: number;
    known_runtimes?: number;
  };
  mcp?: McpStatus;
  web_search?: { enabled: boolean; available: boolean };
  skills?: { enabled: boolean };
}

export interface LlmPreset {
  id: string;
  label: string;
  base_url: string;
  default_model: string;
  models: string[];
  key_optional?: boolean;
  default_main_vision?: boolean;
}

export interface LlmSettings {
  provider: string;
  base_url: string;
  api_key_set: boolean;
  model: string;
  preset_models?: string[];
  main_vision: boolean;
  context_window?: number;
  is_default?: boolean;
  presets: LlmPreset[];
}

export interface SkillItem {
  name: string;
  description: string;
  source?: string;
  root?: string;
  chars?: number;
  files_count?: number;
}

export interface StatsTotals {
  tasks: number;
  done: number;
  failed: number;
  aborted: number;
  success_rate: number;
  prompt_tokens: number;
  completion_tokens: number;
  reasoning_tokens: number;
  cached_tokens: number;
  cache_hit_rate: number;
  llm_calls: number;
  tool_calls: number;
  events: number;
  avg_turns: number;
  avg_duration_s: number;
  llm_ms: number;
  tool_ms: number;
  busy_ms: number;
  wall_ms: number;
  avg_llm_ms: number;
  avg_tool_ms: number;
  avg_first_token_ms: number;
  llm_ratio: number;
  tool_ratio: number;
}

export interface StatsDayRow {
  date: string;
  tasks: number;
  done: number;
  failed: number;
  aborted: number;
  prompt_tokens: number;
  completion_tokens: number;
}

export interface StatsResponse {
  ok: boolean;
  range: { days: number; since: number };
  totals: StatsTotals;
  by_day: StatsDayRow[];
}

export interface AskUserQuestion {
  id: string;
  prompt: string;
  options: Array<string | { label: string; description?: string }>;
  multi?: boolean;
  allow_custom?: boolean;
}

export interface DeletePreview {
  ok: boolean;
  confirm_text: string;
  tasks_count?: number;
  events_count?: number;
  artifacts_count?: number;
  [k: string]: unknown;
}

export interface ApprovalRequestItem {
  approval_id: string;
  task_id: string;
  tool: string;
  args: Record<string, unknown>;
  risk: "read" | "write" | "delete" | "exec" | (string & {});
  action: string;
  target: string;
  impact: string;
  preview: string;
  turn: number;
  created_at: number;
}

export interface ResumeCheckReport {
  resumable: boolean;
  safe_to_resume?: boolean;
  reason?: string;
  note?: string;
  blockers?: string[];
  [k: string]: unknown;
}

export interface HistoryItem {
  task_id: string;
  goal: string;
  status: string;
  end_reason?: string | null;
  workspace: string;
  session_id: string;
  created_at: number;
  last_event_ts: number;
  turn: number;
  tool_calls: number;
  event_count: number;
  has_error: boolean;
  error_count?: number;
  budget_exceeded?: boolean;
  prompt_tokens: number;
  completion_tokens: number;
  reasoning_tokens?: number;
  llm_calls?: number;
  answer_preview: string;
}

export interface HistorySearchResponse {
  ok: boolean;
  total: number;
  returned: number;
  truncated: boolean;
  items: HistoryItem[];
}

export type ArtifactKind =
  | "mesh3d"
  | "image"
  | "svg"
  | "pdf"
  | "spec_table"
  | "cad_binary"
  | "document";

export interface ArtifactItem {
  id: string;
  path: string;
  name: string;
  ext: string;
  kind: ArtifactKind;
  mime: string;
  previewable: boolean;
  source: "session" | "workspace";
  action?: string | null;
  task_id?: string | null;
  bytes: number;
  mtime: number;
}

export interface ArtifactsResponse {
  ok: boolean;
  session_id: string;
  workspace: string;
  artifacts: ArtifactItem[];
  counts: Record<string, number>;
}

export type CapabilityTier = "verified" | "pilot" | "reference_only" | "not_implemented";

export interface CapabilityRuleItem {
  id: string;
  tier: CapabilityTier;
  matchers: string[];
  path_glob: string;
  arg_pattern: string;
  description: string;
  reason: string;
  fallback: string;
  action: "allow" | "require_approval" | "block";
  source: string;
}

export interface CapabilitySummary {
  enabled: boolean;
  default_tier: CapabilityTier;
  sources: string[];
  counts: Record<CapabilityTier, number>;
  rules: CapabilityRuleItem[];
}

export interface VerifierSpecItem {
  id: string;
  kind: "tolerance_spec" | "stl_mesh_integrity" | "artifact_exists" | "cad_model_health" | "command";
  mode: "enforce" | "advisory";
  trigger: "post_tool" | "stop" | "both";
  description: string;
  matcher: string;
  path_glob: string;
  paths: string[];
  command: string;
  timeout_s: number;
  strict: boolean;
  require_match: boolean;
  min_triangles: number;
  max_mm: number;
  source: string;
}

export interface VerifierSummary {
  enabled: boolean;
  sources: string[];
  count: number;
  verifiers: VerifierSpecItem[];
}

export interface GovernanceResponse {
  session_id: string;
  workspace: string;
  capabilities: CapabilitySummary;
  verifiers: VerifierSummary;
}

export interface VerifierOutcomeItem {
  verifier_id: string;
  kind: string;
  ok: boolean;
  blocked: boolean;
  skipped: boolean;
  mode: "enforce" | "advisory";
  summary: string;
  details: string[];
  metrics: Record<string, unknown>;
  duration_ms: number;
}

export interface VerifyRunResponse {
  ok: boolean;
  session_id: string;
  workspace: string;
  total: number;
  passed: number;
  failed: number;
  skipped: number;
  outcomes: VerifierOutcomeItem[];
}
