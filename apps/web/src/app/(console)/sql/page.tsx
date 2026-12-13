"use client";

import * as React from "react";

import {
  SqlAssistantView,
  type SqlResultData,
  type SqlTurn,
} from "@/components/datapulse/sql/sql-assistant-view";
import { ApiProblemError, useAuth } from "@/lib/api";

export default function SqlAssistantPage() {
  const { client } = useAuth();
  const [turns, setTurns] = React.useState<SqlTurn[]>([]);
  const [sql, setSql] = React.useState("");
  const [result, setResult] = React.useState<SqlResultData | null>(null);
  const [guardrailError, setGuardrailError] = React.useState<string | null>(null);
  const [running, setRunning] = React.useState(false);

  const ask = async (question: string) => {
    setRunning(true);
    setGuardrailError(null);
    try {
      const answer = await client.askSql(question);
      setTurns((prev) => [
        ...prev,
        {
          id: answer.run_id,
          question: answer.question,
          explanation: answer.explanation,
          status: answer.status,
        },
      ]);
      if (answer.sql) setSql(answer.sql);
      if (answer.rejection_reason) {
        setGuardrailError(answer.rejection_reason);
      }
      if (answer.result) {
        setResult({
          columns: answer.result.columns,
          rows: answer.result.rows,
          elapsedMs: answer.result.elapsed_ms,
          truncated: answer.result.truncated,
        });
      }
    } catch (err) {
      if (err instanceof ApiProblemError) {
        setGuardrailError(`${err.detail} (${err.code})`);
      } else {
        setGuardrailError("Could not execute SQL request.");
      }
    } finally {
      setRunning(false);
    }
  };

  return (
    <SqlAssistantView
      turns={turns}
      sql={sql}
      result={result}
      guardrailError={guardrailError}
      running={running}
      onAskQuestion={(q) => void ask(q)}
      onSqlChange={setSql}
      onRunSql={() => void ask(`Execute this SQL query verbatim:\n${sql}`)}
    />
  );
}
