import type {
  ApiSchemas,
  BlastRadiusOut,
  CatalogOut,
  GraphOut,
  IncidentDetail,
  InvestigationQueued,
  PlanDecisionResponse,
  PlanDetail,
  RuleSuggestionDecisionResponse,
  ScenarioOut,
  SqlAssistantAnswer,
  TicksOut,
  TokenResponse,
  UserProfile,
} from "./schema.generated";

export class ApiProblemError extends Error {
  readonly status: number;
  readonly code: string;
  readonly detail: string;

  constructor(status: number, code: string, detail: string) {
    super(detail || code);
    this.name = "ApiProblemError";
    this.status = status;
    this.code = code;
    this.detail = detail;
  }
}

export interface ApiClientOptions {
  baseUrl?: string;
  getToken?: () => string | null;
  fetchImpl?: typeof fetch;
}

const DEFAULT_BASE_URL =
  process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export class DataPulseApiClient {
  private readonly baseUrl: string;
  private readonly getToken: () => string | null;
  private readonly fetchImpl: typeof fetch;

  constructor(options: ApiClientOptions = {}) {
    this.baseUrl = (options.baseUrl ?? DEFAULT_BASE_URL).replace(/\/+$/, "");
    this.getToken = options.getToken ?? (() => null);
    this.fetchImpl =
      options.fetchImpl ?? ((input, init) => globalThis.fetch(input, init));
  }

  async request<T>(path: string, init: RequestInit = {}): Promise<T> {
    const headers = new Headers(init.headers);
    if (!headers.has("Accept")) {
      headers.set("Accept", "application/json");
    }
    if (init.body && !headers.has("Content-Type")) {
      headers.set("Content-Type", "application/json");
    }
    const token = this.getToken();
    if (token && !headers.has("Authorization")) {
      headers.set("Authorization", `Bearer ${token}`);
    }

    const res = await this.fetchImpl(`${this.baseUrl}${path}`, {
      ...init,
      headers,
    });

    if (!res.ok) {
      let code = "api_error";
      let detail = `${res.status} ${res.statusText}`;
      try {
        const body = (await res.json()) as Record<string, unknown>;
        if (typeof body.code === "string") code = body.code;
        if (typeof body.detail === "string") detail = body.detail;
        else if (typeof body.title === "string") detail = body.title;
      } catch {
        // Non-JSON error body; keep status text.
      }
      throw new ApiProblemError(res.status, code, detail);
    }

    return (await res.json()) as T;
  }

  login(email: string, password: string): Promise<TokenResponse> {
    return this.request<TokenResponse>("/api/v1/auth/token", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    });
  }

  me(): Promise<UserProfile> {
    return this.request<UserProfile>("/api/v1/auth/me");
  }

  listDatasets(params?: URLSearchParams): Promise<ApiSchemas["Page_DatasetRead_"]> {
    const qs = params && params.toString() ? `?${params.toString()}` : "";
    return this.request<ApiSchemas["Page_DatasetRead_"]>(`/api/v1/datasets${qs}`);
  }

  listIncidents(params?: URLSearchParams): Promise<ApiSchemas["Page_IncidentRead_"]> {
    const qs = params && params.toString() ? `?${params.toString()}` : "";
    return this.request<ApiSchemas["Page_IncidentRead_"]>(`/api/v1/incidents${qs}`);
  }

  getIncident(id: string): Promise<IncidentDetail> {
    return this.request<IncidentDetail>(`/api/v1/incidents/${encodeURIComponent(id)}`);
  }

  listIncidentEvents(
    id: string,
    params?: URLSearchParams
  ): Promise<ApiSchemas["Page_IncidentEventRead_"]> {
    const qs = params && params.toString() ? `?${params.toString()}` : "";
    return this.request<ApiSchemas["Page_IncidentEventRead_"]>(
      `/api/v1/incidents/${encodeURIComponent(id)}/events${qs}`
    );
  }

  investigateIncident(id: string): Promise<InvestigationQueued> {
    return this.request<InvestigationQueued>(
      `/api/v1/incidents/${encodeURIComponent(id)}/investigate`,
      { method: "POST" }
    );
  }

  getLineageGraph(params?: URLSearchParams): Promise<GraphOut> {
    const qs = params && params.toString() ? `?${params.toString()}` : "";
    return this.request<GraphOut>(`/api/v1/lineage/graph${qs}`);
  }

  getBlastRadius(nodeId: string): Promise<BlastRadiusOut> {
    return this.request<BlastRadiusOut>(
      `/api/v1/lineage/${encodeURIComponent(nodeId)}/blast-radius`
    );
  }

  getPlan(id: string): Promise<PlanDetail> {
    return this.request<PlanDetail>(`/api/v1/plans/${encodeURIComponent(id)}`);
  }

  approvePlan(id: string, comment?: string): Promise<PlanDecisionResponse> {
    return this.request<PlanDecisionResponse>(`/api/v1/plans/${encodeURIComponent(id)}/approve`, {
      method: "POST",
      body: JSON.stringify({ comment: comment ?? null }),
    });
  }

  rejectPlan(id: string, comment: string): Promise<PlanDecisionResponse> {
    return this.request<PlanDecisionResponse>(`/api/v1/plans/${encodeURIComponent(id)}/reject`, {
      method: "POST",
      body: JSON.stringify({ comment }),
    });
  }

  listRuleSuggestions(params?: URLSearchParams): Promise<ApiSchemas["Page_RuleSuggestionRead_"]> {
    const qs = params && params.toString() ? `?${params.toString()}` : "";
    return this.request<ApiSchemas["Page_RuleSuggestionRead_"]>(`/api/v1/rules/suggestions${qs}`);
  }

  acceptRuleSuggestion(id: string): Promise<RuleSuggestionDecisionResponse> {
    return this.request<RuleSuggestionDecisionResponse>(
      `/api/v1/rules/suggestions/${encodeURIComponent(id)}/accept`,
      { method: "POST" }
    );
  }

  dismissRuleSuggestion(id: string): Promise<RuleSuggestionDecisionResponse> {
    return this.request<RuleSuggestionDecisionResponse>(
      `/api/v1/rules/suggestions/${encodeURIComponent(id)}/dismiss`,
      { method: "POST" }
    );
  }

  listChecks(params?: URLSearchParams): Promise<ApiSchemas["Page_CheckRead_"]> {
    const qs = params && params.toString() ? `?${params.toString()}` : "";
    return this.request<ApiSchemas["Page_CheckRead_"]>(`/api/v1/checks${qs}`);
  }

  askSql(question: string): Promise<SqlAssistantAnswer> {
    return this.request<SqlAssistantAnswer>("/api/v1/sql-assistant/ask", {
      method: "POST",
      body: JSON.stringify({ question }),
    });
  }

  listScenarios(): Promise<CatalogOut> {
    return this.request<CatalogOut>("/api/v1/simulator/scenarios");
  }

  activateScenario(scenarioId: string): Promise<ScenarioOut> {
    return this.request<ScenarioOut>(
      `/api/v1/simulator/scenarios/${encodeURIComponent(scenarioId)}/activate`,
      { method: "POST", body: JSON.stringify({}) }
    );
  }

  deactivateScenario(scenarioId: string): Promise<ScenarioOut> {
    return this.request<ScenarioOut>(
      `/api/v1/simulator/scenarios/${encodeURIComponent(scenarioId)}/deactivate`,
      { method: "POST", body: JSON.stringify({}) }
    );
  }

  advanceTicks(ticks: number): Promise<TicksOut> {
    return this.request<TicksOut>("/api/v1/simulator/tick", {
      method: "POST",
      body: JSON.stringify({ ticks }),
    });
  }
}
