"use client";

import * as React from "react";
import { BarChart3, Send, Table2 } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { SqlEditor } from "@/components/datapulse/sql-editor";
import { EmptyState } from "@/components/datapulse/states";

export interface SqlTurn {
  id: string;
  question: string;
  explanation: string;
  status: "succeeded" | "rejected";
}

export interface SqlResultData {
  columns: string[];
  rows: unknown[][];
  elapsedMs: number;
  truncated: boolean;
}

export interface SqlAssistantViewProps {
  turns: SqlTurn[];
  sql: string;
  result: SqlResultData | null;
  guardrailError: string | null;
  running: boolean;
  onAskQuestion: (question: string) => void;
  onSqlChange: (sql: string) => void;
  onRunSql: () => void;
}

export function SqlAssistantView({
  turns,
  sql,
  result,
  guardrailError,
  running,
  onAskQuestion,
  onSqlChange,
  onRunSql,
}: SqlAssistantViewProps) {
  const [question, setQuestion] = React.useState("");
  const [resultTab, setResultTab] = React.useState<"table" | "chart">("table");

  const handleAsk = (e: React.FormEvent) => {
    e.preventDefault();
    if (!question.trim()) return;
    onAskQuestion(question.trim());
    setQuestion("");
  };

  return (
    <div className="flex flex-col gap-4">
      <div>
        <h1 className="text-display text-foreground">SQL Assistant</h1>
        <p className="text-caption text-muted-foreground">
          Ask questions in natural language. Generated SQL is always shown and runs read-only.
        </p>
      </div>

      {/* UI-SQL-01: Split layout */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
        {/* Left: Conversation */}
        <Card className="flex flex-col justify-between">
          <CardHeader>
            <CardTitle>Conversation</CardTitle>
          </CardHeader>
          <CardContent className="flex flex-1 flex-col justify-between gap-4">
            <div className="flex flex-col gap-3">
              {turns.length === 0 ? (
                <p className="text-caption text-muted-foreground">
                  Example: &quot;Show daily revenue by country for the last 7 days.&quot;
                </p>
              ) : (
                turns.map((t) => (
                  <div
                    key={t.id}
                    className="flex flex-col gap-1 rounded-control border border-border bg-muted p-3"
                  >
                    <p className="text-body-strong text-foreground">{t.question}</p>
                    <p className="text-caption text-muted-foreground">{t.explanation}</p>
                  </div>
                ))
              )}
            </div>

            <form onSubmit={handleAsk} className="flex items-center gap-2">
              <Input
                value={question}
                onChange={(e) => setQuestion(e.target.value)}
                placeholder="Ask a question about ShopFlow data..."
                aria-label="Ask a SQL question"
                disabled={running}
              />
              <Button type="submit" size="sm" disabled={running || !question.trim()}>
                <Send className="h-3.5 w-3.5" strokeWidth={1.5} aria-hidden="true" />
                <span>Ask</span>
              </Button>
            </form>
          </CardContent>
        </Card>

        {/* Right: Editable SQL editor + results */}
        <div className="flex flex-col gap-4 lg:col-span-2">
          <SqlEditor
            value={sql}
            onChange={onSqlChange}
            onRun={onRunSql}
            guardrailError={guardrailError}
            running={running}
          />

          <Card>
            <CardHeader>
              <div className="flex items-center justify-between gap-2">
                <CardTitle>Results</CardTitle>
                <div role="group" aria-label="Result view" className="flex items-center gap-1">
                  <Button
                    type="button"
                    size="sm"
                    variant={resultTab === "table" ? "secondary" : "ghost"}
                    onClick={() => setResultTab("table")}
                  >
                    <Table2 className="h-3.5 w-3.5" strokeWidth={1.5} aria-hidden="true" />
                    <span>Table</span>
                  </Button>
                  <Button
                    type="button"
                    size="sm"
                    variant={resultTab === "chart" ? "secondary" : "ghost"}
                    onClick={() => setResultTab("chart")}
                  >
                    <BarChart3 className="h-3.5 w-3.5" strokeWidth={1.5} aria-hidden="true" />
                    <span>Chart</span>
                  </Button>
                </div>
              </div>
            </CardHeader>
            <CardContent className="flex flex-col gap-3">
              {!result ? (
                <EmptyState
                  title="No query results yet"
                  description="Ask a question or edit the SQL query and click Run query."
                />
              ) : resultTab === "table" ? (
                <div className="overflow-x-auto rounded-control border border-border">
                  <table className="w-full border-collapse text-left font-mono text-caption">
                    <caption className="sr-only">SQL query results</caption>
                    <thead className="border-b border-border bg-muted">
                      <tr>
                        {result.columns.map((col) => (
                          <th key={col} scope="col" className="px-3 py-2 font-medium text-muted-foreground">
                            {col}
                          </th>
                        ))}
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-border">
                      {result.rows.map((row, rIdx) => (
                        <tr key={rIdx} className="h-8 hover:bg-accent">
                          {row.map((val, cIdx) => (
                            <td key={cIdx} className="px-3 py-1 tabular-nums text-foreground">
                              {val === null || val === undefined ? "NULL" : String(val)}
                            </td>
                          ))}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <p className="text-body text-muted-foreground">
                  {result.rows.length} rows available for chart preview ({result.columns.join(", ")}).
                </p>
              )}

              {result && (
                <div className="flex flex-wrap items-center justify-between gap-2 text-caption text-muted-foreground">
                  <span className="font-mono tabular-nums">
                    {result.rows.length} rows · {Math.round(result.elapsedMs)} ms
                  </span>
                  {result.truncated && (
                    <span className="text-status-warning">
                      Result truncated by read-only LIMIT guardrail.
                    </span>
                  )}
                </div>
              )}
            </CardContent>
          </Card>
        </div>
      </div>
    </div>
  );
}
