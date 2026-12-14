"use client";

import * as React from "react";

export type IncidentStreamEventType =
  | "incident.status_changed"
  | "agent.step"
  | "agent.hypothesis"
  | "plan.proposed"
  | "plan.executed";

export interface IncidentStreamMessage {
  id: string;
  event: IncidentStreamEventType | string;
  incident_id: string;
  ts: string;
  payload: Record<string, unknown>;
}

export interface ParsedSseResult {
  events: IncidentStreamMessage[];
  remainder: string;
}

/** Parse one or more complete SSE frames from a text buffer, preserving any trailing partial frame. */
export function parseSseFrames(buffer: string): ParsedSseResult {
  const normalized = buffer.replace(/\r\n/g, "\n");
  const blocks = normalized.split("\n\n");
  const remainder = blocks.pop() ?? "";
  const events: IncidentStreamMessage[] = [];

  for (const block of blocks) {
    if (!block.trim()) continue;
    let id = "";
    let eventName = "message";
    const dataLines: string[] = [];

    for (const line of block.split("\n")) {
      if (line.startsWith(":")) continue;
      if (line.startsWith("id:")) {
        id = line.slice(3).trim();
      } else if (line.startsWith("event:")) {
        eventName = line.slice(6).trim();
      } else if (line.startsWith("data:")) {
        dataLines.push(line.slice(5).trimStart());
      }
    }

    if (dataLines.length === 0) continue;
    try {
      const parsed = JSON.parse(dataLines.join("\n")) as {
        incident_id?: string;
        ts?: string;
        payload?: Record<string, unknown>;
      };
      events.push({
        id,
        event: eventName,
        incident_id: parsed.incident_id ?? "",
        ts: parsed.ts ?? "",
        payload: parsed.payload ?? {},
      });
    } catch {
      // Ignore malformed JSON frames.
    }
  }

  return { events, remainder };
}

export interface UseIncidentStreamOptions {
  incidentId: string;
  token: string | null;
  baseUrl?: string;
  enabled?: boolean;
}

export interface UseIncidentStreamState {
  events: IncidentStreamMessage[];
  connected: boolean;
  disconnectedError: string | null;
  lastEventId: string | null;
}

const DEFAULT_BASE_URL =
  process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export function useIncidentStream({
  incidentId,
  token,
  baseUrl = DEFAULT_BASE_URL,
  enabled = true,
}: UseIncidentStreamOptions): UseIncidentStreamState {
  const [events, setEvents] = React.useState<IncidentStreamMessage[]>([]);
  const [connected, setConnected] = React.useState(false);
  const [disconnectedError, setDisconnectedError] = React.useState<string | null>(null);
  const lastIdRef = React.useRef<string | null>(null);
  const [lastEventId, setLastEventId] = React.useState<string | null>(null);

  React.useEffect(() => {
    if (!enabled || !token || !incidentId) return;

    let cancelled = false;
    let controller = new AbortController();
    let reconnectTimer: number | null = null;

    const connect = async () => {
      controller = new AbortController();
      const headers: Record<string, string> = {
        Accept: "text/event-stream",
        Authorization: `Bearer ${token}`,
      };
      if (lastIdRef.current) {
        headers["Last-Event-ID"] = lastIdRef.current;
      }

      try {
        const url = `${baseUrl.replace(/\/+$/, "")}/api/v1/incidents/${encodeURIComponent(
          incidentId
        )}/stream`;
        const res = await fetch(url, { headers, signal: controller.signal });
        if (!res.ok || !res.body) {
          throw new Error(`Stream returned ${res.status}`);
        }
        if (cancelled) return;
        setConnected(true);
        setDisconnectedError(null);

        const reader = res.body.getReader();
        const decoder = new TextDecoder();
        let buffer = "";

        while (!cancelled) {
          const { done, value } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          const { events: parsed, remainder } = parseSseFrames(buffer);
          buffer = remainder;
          if (parsed.length > 0) {
            const latest = parsed[parsed.length - 1];
            if (latest.id) {
              lastIdRef.current = latest.id;
              setLastEventId(latest.id);
            }
            setEvents((prev) => {
              const seen = new Set(prev.map((e) => e.id).filter(Boolean));
              const fresh = parsed.filter((e) => !e.id || !seen.has(e.id));
              return fresh.length > 0 ? [...prev, ...fresh] : prev;
            });
          }
        }
      } catch {
        if (!cancelled) {
          setConnected(false);
          setDisconnectedError("Live stream disconnected. Reconnecting...");
          reconnectTimer = window.setTimeout(() => {
            if (!cancelled) void connect();
          }, 2500);
        }
      }
    };

    void connect();

    return () => {
      cancelled = true;
      controller.abort();
      if (reconnectTimer !== null) {
        window.clearTimeout(reconnectTimer);
      }
    };
  }, [baseUrl, enabled, incidentId, token]);

  return { events, connected, disconnectedError, lastEventId };
}

const INCIDENT_CHANGING_EVENTS: ReadonlySet<string> = new Set([
  "incident.status_changed",
  "agent.hypothesis",
  "plan.proposed",
  "plan.executed",
]);

/**
 * Whether a stream event means the incident itself changed (status, hypothesis or plans),
 * so its detail should be fetched again. Plain agent steps do not, except the final
 * hypothesis step that closes an agent run.
 */
export function changesIncident(message: IncidentStreamMessage): boolean {
  if (INCIDENT_CHANGING_EVENTS.has(message.event)) return true;
  return message.event === "agent.step" && message.payload.step_type === "hypothesis";
}

/**
 * Call `refetch` once for each burst of new stream events that change the incident.
 * Events already handled are skipped, and bursts within `debounceMs` share one refetch.
 */
export function useRefetchOnIncidentChange(
  events: IncidentStreamMessage[],
  refetch: () => void,
  debounceMs = 250
): void {
  const handled = React.useRef(0);
  const pending = React.useRef<number | null>(null);
  const refetchRef = React.useRef(refetch);
  refetchRef.current = refetch;

  React.useEffect(() => {
    // The stream only appends, so anything past `handled` is new.
    if (events.length < handled.current) handled.current = 0;
    const fresh = events.slice(handled.current);
    handled.current = events.length;
    if (pending.current !== null || !fresh.some(changesIncident)) return;
    pending.current = window.setTimeout(() => {
      pending.current = null;
      refetchRef.current();
    }, debounceMs);
  }, [events, debounceMs]);

  React.useEffect(
    () => () => {
      if (pending.current !== null) window.clearTimeout(pending.current);
    },
    []
  );
}
