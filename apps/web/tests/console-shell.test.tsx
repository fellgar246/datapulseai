import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import axe from "axe-core";
import { describe, expect, it, vi } from "vitest";

import { ConsoleShell, LoginForm } from "@/components/datapulse/shell";
import { ApiProblemError, DataPulseApiClient } from "@/lib/api/client";

const replaceMock = vi.fn();
const pushMock = vi.fn();

vi.mock("next/navigation", () => ({
  usePathname: () => "/incidents/INC-12",
  useRouter: () => ({ replace: replaceMock, push: pushMock }),
  useSearchParams: () => new URLSearchParams("range=24h"),
}));

vi.mock("next-themes", () => ({
  ThemeProvider: ({ children }: { children: React.ReactNode }) => children,
  useTheme: () => ({ theme: "system", setTheme: vi.fn() }),
}));

const SAMPLE_USER = {
  id: "01944000-0000-7000-8000-000000000001",
  email: "approver1@datapulse.local",
  display_name: "Approver One",
  role: "approver" as const,
};

describe("ConsoleShell (§4.1)", () => {
  it("renders sidebar groups, counters, breadcrumbs, env badge, time range sync, and user role", async () => {
    replaceMock.mockClear();
    const { container } = render(
      <ConsoleShell
        user={SAMPLE_USER}
        counts={{ openIncidents: 3, pendingApprovals: 2 }}
        onLogout={vi.fn()}
      >
        <h1>Incident detail</h1>
      </ConsoleShell>
    );

    // Sidebar groups & counters
    expect(screen.getByText("Monitor")).toBeInTheDocument();
    expect(screen.getByText("Explore")).toBeInTheDocument();
    expect(screen.getByText("Configure")).toBeInTheDocument();
    expect(screen.getByText("3")).toBeInTheDocument();
    expect(screen.getByText("2")).toBeInTheDocument();

    // Top bar: breadcrumbs, env badge, visible role
    expect(screen.getByRole("navigation", { name: "Breadcrumb" })).toHaveTextContent(
      "Incidents/INC-12"
    );
    expect(screen.getByText("SIMULATION")).toBeInTheDocument();
    expect(screen.getAllByText("approver").length).toBeGreaterThanOrEqual(1);

    // Global time range selector syncs ?range=&from=&to= to URL
    const rangeSelect = screen.getByLabelText("Global time range");
    fireEvent.change(rangeSelect, { target: { value: "7d" } });
    expect(replaceMock).toHaveBeenCalledTimes(1);
    const updatedUrl = String(replaceMock.mock.calls[0][0]);
    expect(updatedUrl).toContain("range=7d");
    expect(updatedUrl).toContain("from=");
    expect(updatedUrl).toContain("to=");

    // Collapsible sidebar toggle
    const collapseBtn = screen.getByRole("button", { name: "Collapse sidebar" });
    fireEvent.click(collapseBtn);
    expect(screen.getByRole("button", { name: "Expand sidebar" })).toBeInTheDocument();

    // Accessibility check (axe-core)
    const results = await axe.run(container, {
      rules: { "color-contrast": { enabled: false } },
    });
    const blocking = results.violations.filter(
      (v) => v.impact === "serious" || v.impact === "critical"
    );
    expect(blocking).toEqual([]);
  });
});

describe("LoginForm and DataPulseApiClient", () => {
  it("submits credentials and shows RFC 9457 error inline on failure", async () => {
    const onSubmit = vi
      .fn()
      .mockRejectedValueOnce(new ApiProblemError(401, "invalid_credentials", "Invalid email or password"));

    render(<LoginForm onSubmit={onSubmit} />);
    fireEvent.change(screen.getByLabelText("Email"), {
      target: { value: "viewer@datapulse.local" },
    });
    fireEvent.change(screen.getByLabelText("Password"), {
      target: { value: "wrong-pass" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent("Invalid email or password");
    });
  });

  it("posts /api/v1/auth/token and attaches Bearer JWT on subsequent requests", async () => {
    const fetchMock = vi.fn().mockImplementation(async (url: string) => {
      if (url.endsWith("/api/v1/auth/token")) {
        return new Response(
          JSON.stringify({
            access_token: "jwt-token-123",
            token_type: "bearer",
            expires_in: 3600,
            user: SAMPLE_USER,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        );
      }
      return new Response(JSON.stringify(SAMPLE_USER), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });

    let token: string | null = null;
    const client = new DataPulseApiClient({
      baseUrl: "http://api.test",
      getToken: () => token,
      fetchImpl: fetchMock as unknown as typeof fetch,
    });

    const auth = await client.login("approver1@datapulse.local", "secret");
    expect(auth.access_token).toBe("jwt-token-123");
    token = auth.access_token;

    const me = await client.me();
    expect(me.role).toBe("approver");
    const secondCallInit = fetchMock.mock.calls[1][1] as RequestInit;
    const headers = new Headers(secondCallInit.headers);
    expect(headers.get("Authorization")).toBe("Bearer jwt-token-123");
  });
});
