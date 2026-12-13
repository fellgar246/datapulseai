"use client";

import * as React from "react";
import { useRouter } from "next/navigation";

import { ConsoleShell } from "@/components/datapulse/shell";
import { AuthProvider, useAuth } from "@/lib/api";

function AuthenticatedShell({ children }: { children: React.ReactNode }) {
  const { user, logout } = useAuth();
  const router = useRouter();

  const handleLogout = React.useCallback(() => {
    logout();
    router.replace("/login");
  }, [logout, router]);

  return (
    <React.Suspense fallback={<div className="p-6 text-body text-muted-foreground">Loading...</div>}>
      <ConsoleShell user={user} onLogout={handleLogout}>
        {children}
      </ConsoleShell>
    </React.Suspense>
  );
}

export default function ConsoleLayout({ children }: { children: React.ReactNode }) {
  return (
    <AuthProvider>
      <AuthenticatedShell>{children}</AuthenticatedShell>
    </AuthProvider>
  );
}
