import { resolveApiBaseUrl } from "@/api/client";
import { getHealthOptions } from "@/api/generated/@tanstack/react-query.gen";
import { client } from "@/api/generated/client.gen";
import { Button } from "@/components/ui/button";
import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import { BookOpen, RefreshCw } from "lucide-react";
import { useState } from "react";

client.setConfig({
  baseUrl: resolveApiBaseUrl(),
});

/**
 * Render the bootstrap status card querying ``GET /api/v1/health`` via generated TanStack Query options.
 *
 * @returns {JSX.Element} Interactive health overview verifying the Backend-to-Frontend OpenAPI contract.
 */
export function SystemStatusCard() {
  const { data, isLoading, isError, refetch } = useQuery(getHealthOptions());

  return (
    <section
      aria-label="Status do sistema"
      className="mx-auto max-w-xl rounded-xl border border-slate-200 bg-white p-6 shadow-sm"
    >
      <div className="flex items-center justify-between gap-4">
        <div className="flex items-center gap-3">
          <div className="flex h-10 w-10 items-center justify-center rounded-lg bg-slate-900 text-white">
            <BookOpen className="h-5 w-5" />
          </div>
          <div>
            <h1 className="text-lg font-semibold text-slate-900">Scholia</h1>
            <p className="text-sm text-slate-500">
              Preparação agêntica com escólios bibliográficos verificáveis
            </p>
          </div>
        </div>
        <Button type="button" variant="outline" size="sm" onClick={() => void refetch()}>
          <RefreshCw className="mr-1.5 h-3.5 w-3.5" />
          Atualizar
        </Button>
      </div>

      <div className="mt-5 rounded-lg bg-slate-50 p-4 text-sm">
        {isLoading && <p className="text-slate-600">Verificando conectividade com a API...</p>}
        {isError && (
          <p className="font-medium text-red-700">
            API indisponível em {resolveApiBaseUrl()}. Verifique o Docker Compose local.
          </p>
        )}
        {data && (
          <dl className="grid grid-cols-2 gap-3">
            <div>
              <dt className="text-xs text-slate-500">Status da API</dt>
              <dd className="font-medium text-emerald-700">{data.status}</dd>
            </div>
            <div>
              <dt className="text-xs text-slate-500">Versão</dt>
              <dd className="font-mono text-slate-900">{data.version}</dd>
            </div>
            <div>
              <dt className="text-xs text-slate-500">Ambiente</dt>
              <dd className="text-slate-900">{data.environment}</dd>
            </div>
            <div>
              <dt className="text-xs text-slate-500">Dependências</dt>
              <dd className="text-slate-700">
                DB: {data.checks.database} · Qdrant: {data.checks.qdrant}
              </dd>
            </div>
          </dl>
        )}
      </div>
    </section>
  );
}

/**
 * Root React application component providing the TanStack Query context.
 *
 * @returns {JSX.Element} Mounted Scholia SPA shell.
 */
export function App() {
  const [queryClient] = useState(
    () =>
      new QueryClient({
        defaultOptions: {
          queries: {
            retry: false,
            refetchOnWindowFocus: false,
          },
        },
      }),
  );

  return (
    <QueryClientProvider client={queryClient}>
      <main className="flex min-h-screen items-center justify-center px-4 py-12">
        <SystemStatusCard />
      </main>
    </QueryClientProvider>
  );
}
