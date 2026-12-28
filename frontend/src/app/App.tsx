import { configureApiClient } from "@/api/client";
import { AppShell } from "@/components/layout/AppShell";
import { JobProgressProvider } from "@/components/shared/JobProgressContext";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { ExamOverviewPage } from "@/features/exams/ExamOverviewPage";
import { ExamsDashboardPage } from "@/features/exams/ExamsDashboardPage";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ArrowLeft, Construction } from "lucide-react";
import { type JSX, useState } from "react";
import { BrowserRouter, Link, Route, Routes, useParams } from "react-router";

configureApiClient();

interface UpcomingRoutePlaceholderProps {
  title: string;
  description: string;
  plannedPr: string;
}

/**
 * Clean placeholder screen for M4 routes scheduled in PR-15 through PR-17.
 *
 * @param {UpcomingRoutePlaceholderProps} props - Screen title, purpose, and target PR label.
 * @returns {JSX.Element} Informative placeholder card preserving in-app navigation.
 */
function UpcomingRoutePlaceholder({
  title,
  description,
  plannedPr,
}: UpcomingRoutePlaceholderProps): JSX.Element {
  const { examId } = useParams<{ examId?: string }>();
  const backTarget = examId ? `/exams/${examId}` : "/";

  return (
    <Card className="mx-auto max-w-xl">
      <CardContent className="space-y-4 p-8 text-center">
        <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-2xl bg-slate-100 text-slate-700">
          <Construction className="h-6 w-6" />
        </div>
        <div>
          <h1 className="text-lg font-semibold text-slate-900">{title}</h1>
          <p className="mt-1 text-sm text-slate-600">{description}</p>
          <p className="mt-2 font-mono text-xs text-slate-500">Previsto na {plannedPr} do MVP</p>
        </div>
        <Link to={backTarget}>
          <Button type="button" variant="outline" size="sm">
            <ArrowLeft className="h-4 w-4" />
            Voltar
          </Button>
        </Link>
      </CardContent>
    </Card>
  );
}

/**
 * Canonical React Router v7 route map matching Section 5.1 of
 * ``docs/specs/04-api-and-frontend-contract.md``.
 *
 * Exported separately from {@link App} so Vitest/RTL suites can mount routes inside
 * ``MemoryRouter`` without touching ``window.history``.
 *
 * @returns {JSX.Element} Configured ``Routes`` hierarchy wrapped by {@link AppShell}.
 */
export function AppRoutes(): JSX.Element {
  return (
    <Routes>
      <Route element={<AppShell />}>
        <Route path="/" element={<ExamsDashboardPage />} />
        <Route path="/exams/:examId" element={<ExamOverviewPage />} />
        <Route
          path="/exams/:examId/syllabus"
          element={
            <UpcomingRoutePlaceholder
              title="Editor de Árvore da Ementa"
              description="Importação de edital com filtro de páginas e edição hierárquica da árvore da ementa."
              plannedPr="PR-15"
            />
          }
        />
        <Route
          path="/exams/:examId/documents"
          element={
            <UpcomingRoutePlaceholder
              title="Acervo de Bibliografia e Provas Antigas"
              description="Upload multipart com deduplicação, gabarito separado e inspeção de chunks."
              plannedPr="PR-15"
            />
          }
        />
        <Route
          path="/exams/:examId/past-questions"
          element={
            <UpcomingRoutePlaceholder
              title="Curadoria de Provas Antigas"
              description="Filtros por banca/ano/tópico, edição rápida e controle de questões ativas."
              plannedPr="PR-15"
            />
          }
        />
        <Route
          path="/exams/:examId/simulations/new"
          element={
            <UpcomingRoutePlaceholder
              title="Configurador de Simulado"
              description="Seletor em árvore com pré-validação bibliográfica e disparo de geração agêntica."
              plannedPr="PR-16"
            />
          }
        />
        <Route
          path="/simulations/:simulationId/take"
          element={
            <UpcomingRoutePlaceholder
              title="Player de Simulado"
              description="Execução interativa com Markdown/KaTeX, marcação de revisão e autosave."
              plannedPr="PR-16"
            />
          }
        />
        <Route
          path="/simulations/:simulationId/review"
          element={
            <UpcomingRoutePlaceholder
              title="Revisão e Escólios Verificáveis"
              description="Placar detalhado, explicação alternativa por alternativa e citações literais."
              plannedPr="PR-16"
            />
          }
        />
        <Route
          path="/exams/:examId/analytics"
          element={
            <UpcomingRoutePlaceholder
              title="Desempenho por Tópico da Ementa"
              description="Árvore de acurácia com rollup hierárquico e destaque de lacunas críticas."
              plannedPr="PR-17"
            />
          }
        />
        <Route
          path="/costs"
          element={
            <UpcomingRoutePlaceholder
              title="Painel de Consumo LLM e Jobs"
              description="Gasto diário UTC frente ao teto configurado, taxa de cache e inspeção de traces."
              plannedPr="PR-17"
            />
          }
        />
      </Route>
    </Routes>
  );
}

/**
 * Root React application component providing TanStack Query, React Router v7, and global job state.
 *
 * @returns {JSX.Element} Mounted Scholia SPA.
 */
export function App(): JSX.Element {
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
      <BrowserRouter>
        <JobProgressProvider>
          <AppRoutes />
        </JobProgressProvider>
      </BrowserRouter>
    </QueryClientProvider>
  );
}
