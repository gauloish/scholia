import { formatApiErrorMessage } from "@/api/client";
import {
  getLlmUsageAnalyticsOptions,
  listExamsOptions,
  listJobsOptions,
} from "@/api/generated/@tanstack/react-query.gen";
import type { JobRead, JobStatus, JobType, LlmUsageBucket } from "@/api/generated/types.gen";
import { useJobProgress } from "@/components/shared/JobProgressContext";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Select } from "@/components/ui/form-controls";
import { JobTracesDialog } from "@/features/costs/JobTracesDialog";
import { cn } from "@/lib/utils";
import { useQuery } from "@tanstack/react-query";
import { Activity, DollarSign, FileSearch, Gauge, Zap } from "lucide-react";
import { type JSX, useState } from "react";

const JOB_TYPE_LABELS: Record<JobType, string> = {
  ingest_syllabus: "Ingestão de Edital",
  ingest_bibliography: "Indexação de Bibliografia",
  ingest_past_exam: "Extração de Prova Antiga",
  generate_simulation: "Geração de Simulado",
  reindex_embeddings: "Reindexação de Embeddings",
};

const JOB_STATUS_BADGE: Record<
  JobStatus,
  { label: string; variant: "secondary" | "warning" | "success" | "destructive" | "outline" }
> = {
  pending: { label: "Na fila", variant: "secondary" },
  processing: { label: "Processando", variant: "warning" },
  ready: { label: "Concluído", variant: "success" },
  failed: { label: "Falhou", variant: "destructive" },
  cancelled: { label: "Cancelado", variant: "outline" },
};

function formatUsd(value: string): string {
  const num = Number(value);
  if (Number.isNaN(num)) {
    return "$0.0000";
  }
  return `$${num.toFixed(4)}`;
}

interface UsageBucketTableProps {
  title: string;
  buckets: readonly LlmUsageBucket[];
}

function UsageBucketTable({ title, buckets }: UsageBucketTableProps): JSX.Element {
  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base">{title}</CardTitle>
      </CardHeader>
      <CardContent>
        {buckets.length === 0 ? (
          <p className="text-xs text-slate-500">Sem registros nesta janela.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead>
                <tr className="border-b border-slate-200 text-slate-500">
                  <th className="pb-2 pr-3 font-medium">Dimensão</th>
                  <th className="pb-2 px-2 font-medium text-right">Chamadas</th>
                  <th className="pb-2 px-2 font-medium text-right">Cache</th>
                  <th className="pb-2 px-2 font-medium text-right">Tokens</th>
                  <th className="pb-2 pl-2 font-medium text-right">Custo (USD)</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {buckets.map((bucket) => (
                  <tr key={bucket.key}>
                    <td className="py-2 pr-3 font-medium text-slate-900">
                      {bucket.label ?? bucket.key}
                    </td>
                    <td className="py-2 px-2 text-right font-mono text-slate-700">
                      {bucket.call_count}
                    </td>
                    <td className="py-2 px-2 text-right font-mono text-slate-700">
                      {Number(bucket.cache_hit_rate_percentage).toFixed(0)}%
                    </td>
                    <td className="py-2 px-2 text-right font-mono text-slate-700">
                      {bucket.total_tokens.toLocaleString("pt-BR")}
                    </td>
                    <td className="py-2 pl-2 text-right font-mono font-semibold text-slate-900">
                      {formatUsd(bucket.estimated_cost_usd)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </CardContent>
    </Card>
  );
}

/**
 * LLM cost transparency and background jobs/traces route (``/costs``, ``RF-08``, ``RF-14``, ``RF-15``).
 *
 * Displays owner-scoped UTC daily spend vs. ``MAX_DAILY_COST_USD``, period token/cache efficiency,
 * grouped breakdowns by exam, agent role, and model, plus a filterable jobs log with trace inspection.
 *
 * @returns {JSX.Element} LLM consumption and jobs dashboard page.
 */
export function CostsAndJobsPage(): JSX.Element {
  const { trackJob } = useJobProgress();

  const [days, setDays] = useState(30);
  const [examFilter, setExamFilter] = useState("");
  const [jobStatusFilter, setJobStatusFilter] = useState<JobStatus | "">("");
  const [jobTypeFilter, setJobTypeFilter] = useState<JobType | "">("");
  const [inspectingJob, setInspectingJob] = useState<JobRead | null>(null);

  const examsQuery = useQuery(listExamsOptions({ query: { page: 1, page_size: 100 } }));

  const usageQuery = useQuery(
    getLlmUsageAnalyticsOptions({
      query: {
        days,
        ...(examFilter ? { exam_id: examFilter } : {}),
      },
    }),
  );

  const jobsQuery = useQuery(
    listJobsOptions({
      query: {
        page: 1,
        page_size: 20,
        ...(examFilter ? { exam_id: examFilter } : {}),
        ...(jobStatusFilter ? { status: jobStatusFilter } : {}),
        ...(jobTypeFilter ? { job_type: jobTypeFilter } : {}),
      },
    }),
  );

  const usage = usageQuery.data;
  const jobs = jobsQuery.data?.items ?? [];
  const utilizationPct = usage ? Number(usage.daily_utilization_percentage) : 0;

  return (
    <div className="space-y-6">
      <div className="flex flex-col justify-between gap-4 sm:flex-row sm:items-end">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-900">
            Consumo LLM, Custos e Jobs
          </h1>
          <p className="mt-1 text-sm text-slate-600">
            Monitore o gasto diário UTC frente ao teto configurado, eficiência do cache de extração
            e traces detalhados de execução agêntica.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2.5">
          <Select
            aria-label="Filtrar custos por exame"
            className="w-52"
            value={examFilter}
            onChange={(event) => setExamFilter(event.target.value)}
          >
            <option value="">Todos os exames</option>
            {(examsQuery.data?.items ?? []).map((exam) => (
              <option key={exam.id} value={exam.id}>
                {exam.name}
              </option>
            ))}
          </Select>

          <Select
            aria-label="Janela de tempo"
            className="w-36"
            value={String(days)}
            onChange={(event) => setDays(Number(event.target.value))}
          >
            <option value="7">Últimos 7 dias</option>
            <option value="30">Últimos 30 dias</option>
            <option value="90">Últimos 90 dias</option>
            <option value="365">Último ano</option>
          </Select>
        </div>
      </div>

      {usageQuery.isError && (
        <Card className="border-red-200 bg-red-50/60">
          <CardContent className="p-5 text-sm text-red-800" role="alert">
            {formatApiErrorMessage(usageQuery.error)}
          </CardContent>
        </Card>
      )}

      {usage && (
        <>
          {/* Daily UTC Spend Progress Bar */}
          <Card>
            <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-3">
              <div>
                <CardTitle className="flex items-center gap-2">
                  <Gauge className="h-5 w-5 text-slate-700" />
                  Teto Diário UTC (MAX_DAILY_COST_USD)
                </CardTitle>
                <CardDescription>
                  Restante hoje: <strong>{formatUsd(usage.daily_remaining_usd)}</strong> de{" "}
                  <strong>{formatUsd(usage.daily_cap_usd)}</strong>
                </CardDescription>
              </div>
              <Badge
                variant={
                  utilizationPct >= 100
                    ? "destructive"
                    : utilizationPct >= 80
                      ? "warning"
                      : "success"
                }
                className="font-mono"
              >
                {formatUsd(usage.daily_spent_usd)} / {formatUsd(usage.daily_cap_usd)} (
                {utilizationPct.toFixed(1)}%)
              </Badge>
            </CardHeader>
            <CardContent>
              <progress
                aria-label="Utilização do teto diário UTC"
                value={Math.min(100, Math.max(0, utilizationPct))}
                max={100}
                className={cn(
                  "h-3 w-full overflow-hidden rounded-full [&::-webkit-progress-bar]:rounded-full [&::-webkit-progress-bar]:bg-slate-200 [&::-webkit-progress-value]:rounded-full",
                  utilizationPct >= 100
                    ? "[&::-moz-progress-bar]:bg-red-600 [&::-webkit-progress-value]:bg-red-600"
                    : utilizationPct >= 80
                      ? "[&::-moz-progress-bar]:bg-amber-500 [&::-webkit-progress-value]:bg-amber-500"
                      : "[&::-moz-progress-bar]:bg-slate-900 [&::-webkit-progress-value]:bg-slate-900",
                )}
              />
            </CardContent>
          </Card>

          {/* Period KPIs */}
          <dl className="grid grid-cols-1 gap-4 sm:grid-cols-3">
            <Card>
              <CardContent className="p-4">
                <dt className="flex items-center gap-1.5 text-xs text-slate-500">
                  <DollarSign className="h-3.5 w-3.5" />
                  Gasto no período ({usage.window_days}d)
                </dt>
                <dd className="mt-1 font-mono text-2xl font-bold text-slate-900">
                  {formatUsd(usage.total_cost_usd)}
                </dd>
              </CardContent>
            </Card>
            <Card>
              <CardContent className="p-4">
                <dt className="flex items-center gap-1.5 text-xs text-slate-500">
                  <Zap className="h-3.5 w-3.5" />
                  Taxa de acerto do cache
                </dt>
                <dd className="mt-1 text-2xl font-bold text-emerald-700">
                  {Number(usage.cache_hit_rate_percentage).toFixed(1)}%
                </dd>
                <p className="mt-0.5 text-xs text-slate-500">
                  {usage.period_cached_call_count} de {usage.period_call_count} chamadas em cache
                </p>
              </CardContent>
            </Card>
            <Card>
              <CardContent className="p-4">
                <dt className="text-xs text-slate-500">Tokens processados</dt>
                <dd className="mt-1 font-mono text-2xl font-bold text-slate-900">
                  {usage.total_tokens.toLocaleString("pt-BR")}
                </dd>
                <p className="mt-0.5 text-xs text-slate-500">
                  Entrada: {usage.total_prompt_tokens.toLocaleString("pt-BR")} · Saída:{" "}
                  {usage.total_completion_tokens.toLocaleString("pt-BR")}
                </p>
              </CardContent>
            </Card>
          </dl>

          {/* Breakdowns */}
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
            <UsageBucketTable title="Por Exame" buckets={usage.by_exam ?? []} />
            <UsageBucketTable title="Por Papel de Agente" buckets={usage.by_agent_role ?? []} />
            <UsageBucketTable title="Por Modelo" buckets={usage.by_model ?? []} />
          </div>
        </>
      )}

      {/* Jobs History & Trace Viewer */}
      <Card>
        <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-3">
          <div>
            <CardTitle>Histórico de Jobs e Traces Agênticos</CardTitle>
            <CardDescription>
              Acompanhe execuções em tempo real ou inspecione traces detalhados (RF-15).
            </CardDescription>
          </div>
          <div className="flex flex-wrap gap-2">
            <Select
              aria-label="Filtrar jobs por tipo"
              className="w-48"
              value={jobTypeFilter}
              onChange={(event) => setJobTypeFilter(event.target.value as JobType | "")}
            >
              <option value="">Todos os tipos</option>
              <option value="ingest_syllabus">Ingestão de Edital</option>
              <option value="ingest_bibliography">Indexação de Bibliografia</option>
              <option value="ingest_past_exam">Extração de Prova Antiga</option>
              <option value="generate_simulation">Geração de Simulado</option>
              <option value="reindex_embeddings">Reindexação</option>
            </Select>
            <Select
              aria-label="Filtrar jobs por status"
              className="w-40"
              value={jobStatusFilter}
              onChange={(event) => setJobStatusFilter(event.target.value as JobStatus | "")}
            >
              <option value="">Todos os status</option>
              <option value="processing">Processando</option>
              <option value="pending">Na fila</option>
              <option value="ready">Concluído</option>
              <option value="failed">Falhou</option>
              <option value="cancelled">Cancelado</option>
            </Select>
          </div>
        </CardHeader>

        <CardContent>
          {jobsQuery.isLoading ? (
            <p className="text-sm text-slate-500">Carregando histórico de jobs...</p>
          ) : jobs.length === 0 ? (
            <p className="rounded-xl border border-dashed border-slate-200 p-6 text-center text-sm text-slate-500">
              Nenhum job encontrado para os filtros selecionados.
            </p>
          ) : (
            <ul className="divide-y divide-slate-100">
              {jobs.map((job) => {
                const statusMeta = JOB_STATUS_BADGE[job.status];
                return (
                  <li
                    key={job.id}
                    className="flex flex-wrap items-center justify-between gap-3 py-3 first:pt-0 last:pb-0"
                  >
                    <div className="min-w-0 space-y-0.5">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-sm font-medium text-slate-900">
                          {JOB_TYPE_LABELS[job.job_type]}
                        </span>
                        <Badge variant={statusMeta.variant}>{statusMeta.label}</Badge>
                        <span className="font-mono text-[11px] text-slate-400">
                          {job.id.slice(0, 8)}
                        </span>
                      </div>
                      {job.stage_message && (
                        <p className="text-xs text-slate-600">{job.stage_message}</p>
                      )}
                      {job.error_message && (
                        <p className="text-xs font-medium text-red-700">
                          {job.error_code ? `[${job.error_code}] ` : ""}
                          {job.error_message}
                        </p>
                      )}
                    </div>

                    <div className="flex shrink-0 items-center gap-2">
                      <Button
                        type="button"
                        variant="ghost"
                        size="sm"
                        onClick={() => trackJob(job.id)}
                      >
                        <Activity className="h-3.5 w-3.5" />
                        SSE
                      </Button>
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        aria-label={`Ver traces do job ${job.id}`}
                        onClick={() => setInspectingJob(job)}
                      >
                        <FileSearch className="h-3.5 w-3.5" />
                        Ver traces
                      </Button>
                    </div>
                  </li>
                );
              })}
            </ul>
          )}
        </CardContent>
      </Card>

      <JobTracesDialog
        open={Boolean(inspectingJob)}
        job={inspectingJob}
        onClose={() => setInspectingJob(null)}
      />
    </div>
  );
}
