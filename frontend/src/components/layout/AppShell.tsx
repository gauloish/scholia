import { formatApiErrorMessage } from "@/api/client";
import {
  getHealthOptions,
  listJobsOptions,
  reindexEmbeddingsMutation,
} from "@/api/generated/@tanstack/react-query.gen";
import { useJobProgress } from "@/components/shared/JobProgressContext";
import { JobProgressDrawer } from "@/components/shared/JobProgressDrawer";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { useMutation, useQuery } from "@tanstack/react-query";
import {
  Activity,
  AlertTriangle,
  BarChart3,
  BookMarked,
  BookOpen,
  DollarSign,
  FileText,
  FolderKanban,
  GraduationCap,
  ListTree,
  PlayCircle,
  RefreshCw,
} from "lucide-react";
import type { JSX } from "react";
import { Link, NavLink, Outlet, useParams } from "react-router";

interface ExamNavItem {
  label: string;
  to: string;
  end?: boolean;
  icon: typeof BookOpen;
}

/**
 * Persistent application layout shell providing primary navigation, contextual exam tabs,
 * live system health / embedding mismatch banner, and the global {@link JobProgressDrawer}.
 *
 * @returns {JSX.Element} Mounted layout frame wrapping the active route outlet.
 */
export function AppShell(): JSX.Element {
  const { examId } = useParams<{ examId?: string }>();
  const { openDrawer, trackJob } = useJobProgress();

  const healthQuery = useQuery(getHealthOptions());
  const activeJobsQuery = useQuery(
    listJobsOptions({ query: { page: 1, page_size: 20, status: "processing" } }),
  );
  const pendingJobsQuery = useQuery(
    listJobsOptions({ query: { page: 1, page_size: 20, status: "pending" } }),
  );

  const reindexMutation = useMutation({
    ...reindexEmbeddingsMutation(),
    onSuccess: (job) => {
      trackJob(job.id);
    },
  });

  const activeJobsCount = (activeJobsQuery.data?.total ?? 0) + (pendingJobsQuery.data?.total ?? 0);
  const hasEmbeddingMismatch =
    healthQuery.data?.checks.embedding_config === "embedding_config_mismatch";

  const examNavItems: ExamNavItem[] = examId
    ? [
        { label: "Visão Geral", to: `/exams/${examId}`, end: true, icon: FolderKanban },
        { label: "Ementa", to: `/exams/${examId}/syllabus`, icon: ListTree },
        { label: "Documentos", to: `/exams/${examId}/documents`, icon: FileText },
        { label: "Provas Antigas", to: `/exams/${examId}/past-questions`, icon: BookMarked },
        { label: "Novo Simulado", to: `/exams/${examId}/simulations/new`, icon: PlayCircle },
        { label: "Desempenho", to: `/exams/${examId}/analytics`, icon: BarChart3 },
      ]
    : [];

  return (
    <div className="min-h-screen bg-[#f8fafc] text-slate-900">
      <header className="sticky top-0 z-30 border-b border-slate-200/90 bg-white/95 backdrop-blur-xs">
        <div className="mx-auto flex h-16 max-w-6xl items-center justify-between gap-4 px-4 sm:px-6">
          <div className="flex items-center gap-6">
            <Link to="/" className="flex items-center gap-2.5 text-slate-900">
              <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-slate-900 text-white shadow-xs">
                <GraduationCap className="h-5 w-5" />
              </span>
              <span className="flex flex-col">
                <span className="text-base font-bold leading-tight tracking-tight">Scholia</span>
                <span className="hidden text-[11px] leading-tight text-slate-500 sm:inline">
                  Estudo com escólios verificáveis
                </span>
              </span>
            </Link>

            <nav aria-label="Navegação principal" className="flex items-center gap-1">
              <NavLink
                to="/"
                end
                className={({ isActive }) =>
                  cn(
                    "inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-sm font-medium transition-colors",
                    isActive
                      ? "bg-slate-900 text-white"
                      : "text-slate-600 hover:bg-slate-100 hover:text-slate-900",
                  )
                }
              >
                <BookOpen className="h-4 w-4" />
                Exames
              </NavLink>
              <NavLink
                to="/costs"
                className={({ isActive }) =>
                  cn(
                    "inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-sm font-medium transition-colors",
                    isActive
                      ? "bg-slate-900 text-white"
                      : "text-slate-600 hover:bg-slate-100 hover:text-slate-900",
                  )
                }
              >
                <DollarSign className="h-4 w-4" />
                Custos &amp; Jobs
              </NavLink>
            </nav>
          </div>

          <div className="flex items-center gap-2.5">
            {healthQuery.data && (
              <Badge
                variant={healthQuery.data.status === "ok" ? "success" : "warning"}
                className="hidden sm:inline-flex"
              >
                API {healthQuery.data.status === "ok" ? "operacional" : "degradada"} · v
                {healthQuery.data.version}
              </Badge>
            )}
            {healthQuery.isError && (
              <Badge variant="destructive" className="hidden sm:inline-flex">
                API indisponível
              </Badge>
            )}
            <Button
              type="button"
              variant="outline"
              size="sm"
              aria-label="Abrir painel de jobs"
              onClick={openDrawer}
            >
              <Activity className="h-4 w-4" />
              <span>Jobs</span>
              {activeJobsCount > 0 && (
                <Badge variant="warning" className="ml-0.5 px-1.5 py-0 text-[11px]">
                  {activeJobsCount}
                </Badge>
              )}
            </Button>
          </div>
        </div>

        {examNavItems.length > 0 && (
          <div className="border-t border-slate-100 bg-slate-50/70">
            <nav
              aria-label="Navegação do exame"
              className="mx-auto flex max-w-6xl items-center gap-1 overflow-x-auto px-4 py-2 sm:px-6"
            >
              {examNavItems.map((item) => {
                const Icon = item.icon;
                return (
                  <NavLink
                    key={item.to}
                    to={item.to}
                    end={item.end}
                    className={({ isActive }) =>
                      cn(
                        "inline-flex shrink-0 items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition-colors",
                        isActive
                          ? "bg-white text-slate-900 shadow-xs ring-1 ring-slate-200"
                          : "text-slate-600 hover:bg-white/70 hover:text-slate-900",
                      )
                    }
                  >
                    <Icon className="h-3.5 w-3.5" />
                    {item.label}
                  </NavLink>
                );
              })}
            </nav>
          </div>
        )}
      </header>

      {hasEmbeddingMismatch && (
        <div
          role="alert"
          className="border-b border-amber-300 bg-amber-50 px-4 py-3 text-sm text-amber-950"
        >
          <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-3 sm:px-2">
            <div className="flex items-start gap-2.5">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-700" />
              <div>
                <p className="font-semibold">Divergência de configuração de embeddings detectada</p>
                <p className="text-xs text-amber-900">
                  O modelo configurado no <code>.env</code> diverge do índice vetorial atual.
                  Reindexe o acervo antes de enviar documentos ou gerar novos simulados.
                </p>
                {reindexMutation.isError && (
                  <p className="mt-1 text-xs font-medium text-red-700">
                    {formatApiErrorMessage(reindexMutation.error)}
                  </p>
                )}
              </div>
            </div>
            <Button
              type="button"
              size="sm"
              disabled={reindexMutation.isPending}
              onClick={() => reindexMutation.mutate({})}
            >
              <RefreshCw
                className={cn("h-3.5 w-3.5", reindexMutation.isPending && "animate-spin")}
              />
              Reindexar embeddings
            </Button>
          </div>
        </div>
      )}

      <main className="mx-auto max-w-6xl px-4 py-8 sm:px-6">
        <Outlet />
      </main>

      <JobProgressDrawer />
    </div>
  );
}
