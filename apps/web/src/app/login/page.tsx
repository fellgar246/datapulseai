"use client";

import { useRouter } from "next/navigation";

import { LoginForm } from "@/components/datapulse/shell";
import { AuthProvider, useAuth } from "@/lib/api";

function LoginView() {
  const { login } = useAuth();
  const router = useRouter();

  return (
    <main className="flex min-h-screen items-center justify-center bg-background p-6">
      <LoginForm
        onSubmit={async (email, password) => {
          await login(email, password);
          router.push("/");
        }}
      />
    </main>
  );
}

export default function LoginPage() {
  return (
    <AuthProvider>
      <LoginView />
    </AuthProvider>
  );
}
