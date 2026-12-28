import { formatApiErrorMessage } from "@/api/client";
import { cancelJobMutation, listJobsOptions } from "@/api/generated/@tanstack/react-query.gen";
import type { JobRead, JobStatus, JobType } from "@/api/generated/types.gen";
import { useJobProgress } from "@/components/shared/JobProgressContext";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { isTerminalJobStatus, useJobEvents } from "@/lib/sse";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Activity,
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  Loader2,
  OctagonX,
  WifiOff,
  X,
} from "lucide-react";
import type { JSX } from "react";
import { Link } from "react-router";

const JOB_TYPE_LABELS: Record<JobType, string> = {
  ingest_syllabus: "Ingestão de Edital",
  ingest_bibliography: "Indexação de Bibliografia",
  ingest_past_exam: "Extração de Prova Antiga",
  generate_simulation: "Geração de Simulado",
  reindex_embeddings: "Reindexação de Embeddings",
};

const JOB_STATUS_META: Record<
  JobStatus,
  { label: string; variant: "secondary" | "warning" | "success" | "destructive" | "outline" }
> = {
  pending: { label: "Na fila", variant: "secondary" },
  processing: { label: "Em andamento", variant: "warning" },
  ready: { label: "Concluído", variant: "success" },
  failed: { label: "Falhou", variant: "destructive" },
  cancelled: { label: "Cancelado", variant: "outline" },
};

/**
 * Compute a bounded completion percentage ``0..100`` from current/total progress counters.
 *
 * @param {number} current - Completed units reported by the worker.
 * @param {number} total - Total expected units reported by the worker.
 * @param {JobStatus | null} status - Effective lifecycle status.
 * @returns {number} Integer percentage bounded between ``0`` and ``100``.
 */
export function computeJobProgressPercent(
  current: number,
  total: number,
  status: JobStatus | null,
): number {
  if (status === "ready") {
    return 100;
  }
  if (total <= 0) {
    return status === "processing" ? 10 : 0;
  }
  return Math.max(0, Math.min(100, Math.round((current / total) * 100)));
}

/**
 * Persistent slide-over drawer displaying live SSE progress, recent background jobs,
 * cooperative cancellation controls, and post-completion navigation CTAs.
 *
 * @returns {JSX.Element | null} Rendered drawer when open, or ``null`` when closed.
 */
export function JobProgressDrawer(): JSX.Element | null {
  const { activeJobId, isDrawerOpen, trackJob, closeDrawer } = useJobProgress();
  const queryClient = useQueryClient();

  const jobsListQuery = useQuery({
    ...listJobsOptions({ query: { page: 1, page_size: 10 } }),
    enabled: isDrawerOpen,
  });

  const recentJobs: JobRead[] = jobsListQuery.data?.items ?? [];
  const selectedJobId = activeJobId ?? recentJobs[0]?.id ?? null;

  const stream = useJobEvents(isDrawerOpen ? selectedJobId : null);

  const cancelMutation = useMutation({
    ...cancelJobMutation(),
    onSuccess: () => {
      void queryClient.invalidateQueries({
        predicate: (query) => {
          const first = query.queryKey[0];
          return (
            typeof first === "object" &&
            first !== null &&
            "_id" in first &&
            ((first as { _id?: unknown })._id === "listJobs" ||
              (first as { _id?: unknown })._id === "getJob")
          );
        },
      });
    },
  });

  if (!isDrawerOpen) {
    return null;
  }

  const activeJobType = stream.latestEvent?.job_type ?? stream.job?.job_type ?? null;
  const activeStatus = stream.status;
  const progressPct = computeJobProgressPercent(
    stream.progressCurrent,
    stream.progressTotal,
    activeStatus,
  );
  const simulationId =
    activeJobType === "generate_simulation" &&
    stream.job?.result_json &&
    typeof stream.job.result_json.simulation_id === "string"
      ? stream.job.result_json.simulation_id
      : null;

  return (
    <div className="fixed inset-0 z-50 flex justify-end">
      <button
        type="button"
        aria-label="Fechar fundo do painel de jobs"
        tabIndex={-1}
        className="fixed inset-0 bg-slate-950/40 backdrop-blur-[1px]"
        onClick={closeDrawer}
      />
      <aside
        aria-label="Processamento em segundo plano"
        className="relative z-10 flex h-full w-full max-w-md flex-col border-l border-slate-200 bg-white shadow-2xl"
      >
        <div className="flex items-center justify-between border-b border-slate-200 px-5 py-4">
          <div className="flex items-center gap-2.5">
            <Activity className="h-5 w-5 text-slate-900" />
            <div>
              <h2 className="text-base font-semibold text-slate-900">Jobs em segundo plano</h2>
              <p className="text-xs text-slate-500">Atualização em tempo real via SSE</p>
            </div>
          </div>
          <Button
            type="button"
            variant="ghost"
            size="icon"
            aria-label="Fechar painel de jobs"
            onClick={closeDrawer}
          >
            <X className="h-4 w-4" />
          </Button>
        </div>

        <div className="flex-1 space-y-5 overflow-y-auto p-5">
          {selectedJobId ? (
            <section
              aria-label="Detalhes do job selecionado"
              className="rounded-xl border border-slate-200 bg-slate-50/70 p-4"
            >
              <div className="flex items-start justify-between gap-3">
                <div>
                  <p className="text-sm font-semibold text-slate-900">
                    {activeJobType ? JOB_TYPE_LABELS[activeJobType] : "Carregando job..."}
                  </p>
                  <p className="mt-0.5 font-mono text-[11px] text-slate-500">{selectedJobId}</p>
                </div>
                {activeStatus && (
                  <Badge variant={JOB_STATUS_META[activeStatus].variant}>
                    {JOB_STATUS_META[activeStatus].label}
                  </Badge>
                )}
              </div>

              {stream.connectionState === "reconnecting" && !stream.isTerminal && (
                <output className="mt-3 flex items-center gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">
                  <WifiOff className="h-3.5 w-3.5 shrink-0" />
                  <span>Conexão em tempo real instável — reconectando via fallback REST...</span>
                </output>
              )}

              <div className="mt-4 space-y-1.5">
                <div className="flex items-center justify-between text-xs text-slate-600">
                  <span>{stream.stageMessage ?? "Aguardando worker..."}</span>
                  <span className="font-mono font-medium text-slate-800">
                    {stream.progressTotal > 0
                      ? `${stream.progressCurrent}/${stream.progressTotal} (${progressPct}%)`
                      : `${progressPct}%`}
                  </span>
                </div>
                <progress
                  aria-label="Progresso do job"
                  value={progressPct}
                  max={100}
                  className="h-2 w-full overflow-hidden rounded-full [&::-moz-progress-bar]:bg-slate-900 [&::-webkit-progress-bar]:rounded-full [&::-webkit-progress-bar]:bg-slate-200 [&::-webkit-progress-value]:rounded-full [&::-webkit-progress-value]:bg-slate-900"
                />
              </div>

              {activeStatus === "failed" && (
                <div
                  role="alert"
                  className="mt-3 flex items-start gap-2 rounded-lg border border-red-200 bg-red-50 p-3 text-xs text-red-800"
                >
                  <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
                  <div>
                    <p className="font-semibold">
                      Falha no processamento{stream.errorCode ? ` (${stream.errorCode})` : ""}
                    </p>
                    <p className="mt-0.5">
                      {stream.errorMessage ??
                        "Verifique os detalhes técnicos no painel de Custos & Jobs."}
                    </p>
                  </div>
                </div>
              )}

              {activeStatus === "cancelled" && (
                <output className="mt-3 flex items-center gap-2 rounded-lg border border-slate-200 bg-white p-3 text-xs text-slate-700">
                  <OctagonX className="h-4 w-4 shrink-0 text-slate-500" />
                  <span>Execução cancelada cooperativamente pelo usuário.</span>
                </output>
              )}

              {activeStatus === "ready" && (
                <output className="mt-3 flex items-center justify-between gap-2 rounded-lg border border-emerald-200 bg-emerald-50 p-3 text-xs text-emerald-900">
                  <span className="flex items-center gap-1.5 font-medium">
                    <CheckCircle2 className="h-4 w-4 shrink-0" />
                    Processamento concluído com sucesso.
                  </span>
                  {simulationId && (
                    <Link
                      to={`/simulations/${simulationId}/take`}
                      onClick={closeDrawer}
                      className="inline-flex items-center gap-1 font-semibold text-emerald-900 underline underline-offset-2"
                    >
                      Iniciar Simulado
                      <ArrowRight className="h-3.5 w-3.5" />
                    </Link>
                  )}
                </output>
              )}

              {cancelMutation.isError && (
                <p role="alert" className="mt-2 text-xs text-red-700">
                  {formatApiErrorMessage(cancelMutation.error)}
                </p>
              )}

              {activeStatus && !isTerminalJobStatus(activeStatus) && (
                <div className="mt-4 flex justify-end">
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    disabled={cancelMutation.isPending}
                    onClick={() => cancelMutation.mutate({ path: { job_id: selectedJobId } })}
                  >
                    {cancelMutation.isPending ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <OctagonX className="h-3.5 w-3.5" />
                    )}
                    Cancelar job
                  </Button>
                </div>
              )}
            </section>
          ) : (
            <div className="rounded-xl border border-dashed border-slate-300 p-6 text-center text-sm text-slate-500">
              Nenhum job em execução no momento.
            </div>
          )}

          <section aria-label="Jobs recentes">
            <div className="mb-2.5 flex items-center justify-between">
              <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-500">
                Histórico recente
              </h3>
              <Link
                to="/costs"
                onClick={closeDrawer}
                className="text-xs font-medium text-slate-700 hover:text-slate-900 hover:underline"
              >
                Ver painel completo
              </Link>
            </div>

            {jobsListQuery.isLoading ? (
              <p className="text-xs text-slate-500">Carregando jobs recentes...</p>
            ) : recentJobs.length === 0 ? (
              <p className="text-xs text-slate-500">Ainda não há jobs registrados.</p>
            ) : (
              <ul className="space-y-2">
                {recentJobs.map((job) => {
                  const isSelected = job.id === selectedJobId;
                  const meta = JOB_STATUS_META[job.status];
                  return (
                    <li key={job.id}>
                      <button
                        type="button"
                        onClick={() => trackJob(job.id)}
                        className={`w-full rounded-lg border px-3 py-2.5 text-left transition-colors cursor-pointer ${
                          isSelected
                            ? "border-slate-900 bg-slate-50"
                            : "border-slate-200 bg-white hover:bg-slate-50"
                        }`}
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="truncate text-xs font-medium text-slate-900">
                            {JOB_TYPE_LABELS[job.job_type]}
                          </span>
                          <Badge variant={meta.variant}>{meta.label}</Badge>
                        </div>
                        {job.stage_message && (
                          <p className="mt-1 truncate text-[11px] text-slate-500">
                            {job.stage_message}
                          </p>
                        )}
                      </button>
                    </li>
                  );
                })}
              </ul>
            )}
          </section>
        </div>
      </aside>
    </div>
  );
}
