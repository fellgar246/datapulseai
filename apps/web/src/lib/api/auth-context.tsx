"use client";

import * as React from "react";

import { DataPulseApiClient } from "./client";
import type { UserProfile } from "./schema.generated";

const TOKEN_STORAGE_KEY = "datapulse.access_token";

export interface AuthContextValue {
  user: UserProfile | null;
  token: string | null;
  loading: boolean;
  client: DataPulseApiClient;
  login: (email: string, password: string) => Promise<UserProfile>;
  logout: () => void;
}

const AuthContext = React.createContext<AuthContextValue | null>(null);

export function AuthProvider({
  children,
  initialUser = null,
}: {
  children: React.ReactNode;
  initialUser?: UserProfile | null;
}) {
  const [token, setToken] = React.useState<string | null>(null);
  const [user, setUser] = React.useState<UserProfile | null>(initialUser);
  const [loading, setLoading] = React.useState(initialUser === null);

  const tokenRef = React.useRef<string | null>(token);
  tokenRef.current = token;

  const client = React.useMemo(
    () => new DataPulseApiClient({ getToken: () => tokenRef.current }),
    []
  );

  React.useEffect(() => {
    if (initialUser !== null) return;
    let stored: string | null = null;
    try {
      stored = window.sessionStorage.getItem(TOKEN_STORAGE_KEY);
    } catch {
      stored = null;
    }
    if (!stored) {
      setLoading(false);
      return;
    }
    tokenRef.current = stored;
    setToken(stored);
    client
      .me()
      .then((profile) => setUser(profile))
      .catch(() => {
        tokenRef.current = null;
        setToken(null);
        setUser(null);
        try {
          window.sessionStorage.removeItem(TOKEN_STORAGE_KEY);
        } catch {
          // ignore storage errors
        }
      })
      .finally(() => setLoading(false));
  }, [client, initialUser]);

  const login = React.useCallback(
    async (email: string, password: string) => {
      const res = await client.login(email, password);
      tokenRef.current = res.access_token;
      setToken(res.access_token);
      setUser(res.user);
      try {
        window.sessionStorage.setItem(TOKEN_STORAGE_KEY, res.access_token);
      } catch {
        // ignore storage errors
      }
      return res.user;
    },
    [client]
  );

  const logout = React.useCallback(() => {
    tokenRef.current = null;
    setToken(null);
    setUser(null);
    try {
      window.sessionStorage.removeItem(TOKEN_STORAGE_KEY);
    } catch {
      // ignore storage errors
    }
  }, []);

  const value = React.useMemo<AuthContextValue>(
    () => ({ user, token, loading, client, login, logout }),
    [user, token, loading, client, login, logout]
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = React.useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth must be used within an AuthProvider");
  }
  return ctx;
}
