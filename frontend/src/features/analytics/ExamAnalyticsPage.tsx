import { formatApiErrorMessage } from "@/api/client";
import {
  getExamTopicAnalyticsOptions,
  listSimulationsOptions,
} from "@/api/generated/@tanstack/react-query.gen";
import type { SimulationSummaryRead, TopicPerformanceNode } from "@/api/generated/types.gen";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { cn } from "@/lib/utils";
import { useQuery } from "@tanstack/react-query";
import {
  AlertTriangle,
  BarChart3,
  ChevronDown,
  ChevronRight,
  PlayCircle,
  Target,
} from "lucide-react";
import { type JSX, useMemo, useState } from "react";
import { Link, useParams } from "react-router";

type SimulationStatusValue = SimulationSummaryRead["status"];

const SIM_STATUS_BADGE: Record<
  SimulationStatusValue,
  { label: string; variant: "secondary" | "warning" | "success" | "destructive" }
> = {
  generating: { label: "Gerando", variant: "warning" },
  ready: { label: "Pronto", variant: "secondary" },
  in_progress: { label: "Em andamento", variant: "warning" },
  completed: { label: "Concluído", variant: "success" },
  failed: { label: "Falhou", variant: "destructive" },
};

function collectCoveredCriticalTopicIds(nodes: readonly TopicPerformanceNode[]): string[] {
  const result: string[] = [];
  for (const node of nodes) {
    if (node.is_critical_gap && node.total_chunk_count > 0) {
      result.push(node.id);
    }
    if (node.children && node.children.length > 0) {
      result.push(...collectCoveredCriticalTopicIds(node.children));
    }
  }
  return result;
}

interface AnalyticsTreeRowProps {
  node: TopicPerformanceNode;
  collapsedIds: ReadonlySet<string>;
  onToggleCollapse: (id: string) => void;
}

function TopicPerformanceRow({
  node,
  collapsedIds,
  onToggleCollapse,
}: AnalyticsTreeRowProps): JSX.Element {
  const children = node.children ?? [];
  const hasChildren = children.length > 0;
  const isCollapsed = collapsedIds.has(node.id);
  const acc = node.accuracy_percentage !== null ? Number(node.accuracy_percentage) : null;
  const label = node.code ? `${node.code} ${node.title}` : node.title;

  const barColor =
    acc === null
      ? "bg-slate-200"
      : node.is_critical_gap
        ? "bg-red-500"
        : acc >= 75
          ? "bg-emerald-600"
          : "bg-slate-800";

  return (
    <li className="space-y-1.5">
      <div
        className={cn(
          "rounded-xl border px-4 py-3 transition-colors",
          node.is_critical_gap ? "border-red-200 bg-red-50/40" : "border-slate-200 bg-white",
        )}
        style={{ marginLeft: `${node.depth * 20}px` }}
      >
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex min-w-0 flex-1 items-start gap-2">
            {hasChildren ? (
              <button
                type="button"
                aria-label={isCollapsed ? `Expandir ${label}` : `Recolher ${label}`}
                onClick={() => onToggleCollapse(node.id)}
                className="mt-0.5 rounded p-0.5 text-slate-500 hover:bg-slate-100 hover:text-slate-900 cursor-pointer"
              >
                {isCollapsed ? (
                  <ChevronRight className="h-4 w-4" />
                ) : (
                  <ChevronDown className="h-4 w-4" />
                )}
              </button>
            ) : (
              <span className="mt-0.5 inline-block h-5 w-5 shrink-0" />
            )}

            <div className="min-w-0 flex-1 space-y-1">
              <div className="flex flex-wrap items-center gap-2">
                {node.code && (
                  <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-xs font-semibold text-slate-700">
                    {node.code}
                  </span>
                )}
                <span className="text-sm font-semibold text-slate-900">{node.title}</span>
                {node.is_critical_gap && (
                  <Badge variant="destructive">
                    <AlertTriangle className="h-3 w-3" />
                    Lacuna crítica (&lt; 60%)
                  </Badge>
                )}
                <Badge variant={node.total_chunk_count > 0 ? "outline" : "warning"}>
                  {node.total_chunk_count > 0
                    ? `${node.total_chunk_count} chunks`
                    : "Sem bibliografia"}
                </Badge>
              </div>

              <div className="flex flex-wrap items-center gap-3 text-xs text-slate-600">
                <span>
                  Avaliadas: <strong className="text-slate-900">{node.total_questions}</strong>
                </span>
                <span>
                  Acertos: <strong className="text-emerald-700">{node.correct_count}</strong>
                </span>
                <span>
                  Erros: <strong className="text-red-700">{node.wrong_count}</strong>
                </span>
                <span>
                  Brancos: <strong className="text-slate-700">{node.blank_count}</strong>
                </span>
                {hasChildren &&
                  node.direct_total_questions > 0 &&
                  node.direct_total_questions !== node.total_questions && (
                    <span className="text-slate-500">
                      (Direto: {node.direct_correct_count}/{node.direct_total_questions} ·{" "}
                      {node.direct_accuracy_percentage}%)
                    </span>
                  )}
              </div>
            </div>
          </div>

          <div className="w-full space-y-1 sm:w-44">
            <div className="flex items-center justify-between text-xs">
              <span className="text-slate-500">Acurácia</span>
              <span
                className={cn(
                  "font-mono font-bold",
                  acc === null
                    ? "text-slate-400"
                    : node.is_critical_gap
                      ? "text-red-700"
                      : "text-slate-900",
                )}
              >
                {acc !== null ? `${acc.toFixed(1)}%` : "Sem tentativas"}
              </span>
            </div>
            <div className="h-2 w-full overflow-hidden rounded-full bg-slate-200/80">
              <div
                className={cn("h-full rounded-full transition-all", barColor)}
                style={{ width: `${acc !== null ? Math.min(100, Math.max(0, acc)) : 0}%` }}
              />
            </div>
          </div>
        </div>
      </div>

      {hasChildren && !isCollapsed && (
        <ul className="space-y-1.5">
          {children.map((child) => (
            <TopicPerformanceRow
              key={child.id}
              node={child}
              collapsedIds={collapsedIds}
              onToggleCollapse={onToggleCollapse}
            />
          ))}
        </ul>
      )}
    </li>
  );
}

/**
 * Exam topic analytics and simulation history route (``/exams/:examId/analytics``, ``RF-13``).
 *
 * Displays hierarchical syllabus accuracy with parent rollups, critical gap highlighting
 * (``< 60%``), a targeted remediation CTA pre-filling ``/simulations/new?topics=...``, and
 * chronological simulation history.
 *
 * @returns {JSX.Element} Exam analytics dashboard page.
 */
export function ExamAnalyticsPage(): JSX.Element {
  const { examId = "" } = useParams<{ examId: string }>();
  const [collapsedIds, setCollapsedIds] = useState<Set<string>>(() => new Set());

  const analyticsQuery = useQuery({
    ...getExamTopicAnalyticsOptions({ path: { exam_id: examId } }),
    enabled: Boolean(examId),
  });

  const simulationsQuery = useQuery({
    ...listSimulationsOptions({ path: { exam_id: examId }, query: { page: 1, page_size: 20 } }),
    enabled: Boolean(examId),
  });

  const analytics = analyticsQuery.data;
  const topics = analytics?.topics ?? [];
  const simulations = simulationsQuery.data?.items ?? [];

  const gapTargetIds = useMemo(() => {
    const coveredCritical = collectCoveredCriticalTopicIds(topics);
    if (coveredCritical.length > 0) {
      return coveredCritical;
    }
    return analytics?.critical_topic_ids ?? [];
  }, [analytics?.critical_topic_ids, topics]);

  const handleToggleCollapse = (id: string) => {
    setCollapsedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) {
        next.delete(id);
      } else {
        next.add(id);
      }
      return next;
    });
  };

  if (analyticsQuery.isLoading) {
    return (
      <div className="space-y-4">
        <div className="h-28 animate-pulse rounded-xl border border-slate-200 bg-white" />
        <div className="h-64 animate-pulse rounded-xl border border-slate-200 bg-white" />
      </div>
    );
  }

  if (analyticsQuery.isError || !analytics) {
    return (
      <Card className="border-red-200 bg-red-50/60">
        <CardContent className="p-6 text-sm text-red-800" role="alert">
          {formatApiErrorMessage(analyticsQuery.error)}
        </CardContent>
      </Card>
    );
  }

  const gapHref =
    gapTargetIds.length > 0
      ? `/exams/${examId}/simulations/new?topics=${encodeURIComponent(gapTargetIds.join(","))}`
      : `/exams/${examId}/simulations/new`;

  return (
    <div className="space-y-6">
      <div className="flex flex-col justify-between gap-4 sm:flex-row sm:items-end">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-900">
            Desempenho por Tópico e Histórico
          </h1>
          <p className="mt-1 text-sm text-slate-600">
            Acompanhe sua acurácia consolidada na árvore da ementa (com rollup nos nós pai) e
            priorize lacunas críticas abaixo de{" "}
            {Number(analytics.critical_threshold_percentage ?? "60").toFixed(0)}%.
          </p>
        </div>

        {gapTargetIds.length > 0 ? (
          <Link to={gapHref}>
            <Button type="button">
              <Target className="h-4 w-4" />
              Gerar simulado focado nas lacunas ({gapTargetIds.length})
            </Button>
          </Link>
        ) : (
          <Link to={`/exams/${examId}/simulations/new`}>
            <Button type="button" variant="outline">
              <PlayCircle className="h-4 w-4" />
              Novo simulado
            </Button>
          </Link>
        )}
      </div>

      {/* Exam Overall KPIs */}
      <dl className="grid grid-cols-2 gap-4 sm:grid-cols-5">
        <Card>
          <CardContent className="p-4">
            <dt className="text-xs text-slate-500">Acurácia Geral</dt>
            <dd className="mt-1 text-2xl font-bold text-slate-900">
              {analytics.overall_accuracy_percentage !== null
                ? `${Number(analytics.overall_accuracy_percentage).toFixed(1)}%`
                : "—"}
            </dd>
          </CardContent>
        </Card>
        <Card>
          <CardContent className="p-4">
            <dt className="text-xs text-slate-500">Simulados Concluídos</dt>
            <dd className="mt-1 text-2xl font-bold text-slate-900">
              {analytics.completed_simulations_count}
            </dd>
          </CardContent>
        </Card>
        <Card>
          <CardContent className="p-4">
            <dt className="text-xs text-slate-500">Questões Avaliadas</dt>
            <dd className="mt-1 text-2xl font-bold text-slate-900">
              {analytics.total_questions_evaluated}
            </dd>
          </CardContent>
        </Card>
        <Card>
          <CardContent className="p-4">
            <dt className="text-xs text-slate-500">Acertos / Erros</dt>
            <dd className="mt-1 text-lg font-bold">
              <span className="text-emerald-700">{analytics.overall_correct_count}</span>
              <span className="mx-1 text-slate-400">/</span>
              <span className="text-red-700">{analytics.overall_wrong_count}</span>
            </dd>
          </CardContent>
        </Card>
        <Card>
          <CardContent className="p-4">
            <dt className="text-xs text-slate-500">Lacunas Críticas</dt>
            <dd className="mt-1 text-2xl font-bold text-red-700">
              {(analytics.critical_topic_ids ?? []).length}
            </dd>
          </CardContent>
        </Card>
      </dl>

      {/* Topic Performance Matrix */}
      <Card>
        <CardHeader>
          <CardTitle>Matriz de Desempenho por Tópico</CardTitle>
          <CardDescription>
            Nós pai exibem o somatório agregado (rollup) de toda a subárvore de subtópicos.
          </CardDescription>
        </CardHeader>
        <CardContent>
          {topics.length === 0 ? (
            <div className="rounded-xl border border-dashed border-slate-300 p-8 text-center text-sm text-slate-500">
              <BarChart3 className="mx-auto h-6 w-6 text-slate-400" />
              <p className="mt-2">Nenhum tópico cadastrado na ementa deste exame.</p>
            </div>
          ) : (
            <ul aria-label="Árvore de desempenho por tópico" className="space-y-2">
              {topics.map((rootNode) => (
                <TopicPerformanceRow
                  key={rootNode.id}
                  node={rootNode}
                  collapsedIds={collapsedIds}
                  onToggleCollapse={handleToggleCollapse}
                />
              ))}
            </ul>
          )}
        </CardContent>
      </Card>

      {/* Chronological Simulation History */}
      <Card>
        <CardHeader>
          <CardTitle>Histórico de Simulados</CardTitle>
          <CardDescription>
            Consulte revisões anteriores com escólios ou retome simulados em aberto.
          </CardDescription>
        </CardHeader>
        <CardContent>
          {simulationsQuery.isLoading ? (
            <p className="text-sm text-slate-500">Carregando histórico...</p>
          ) : simulations.length === 0 ? (
            <p className="rounded-xl border border-dashed border-slate-200 p-6 text-center text-sm text-slate-500">
              Nenhum simulado registrado ainda para este exame.
            </p>
          ) : (
            <ul className="divide-y divide-slate-100">
              {simulations.map((sim) => {
                const statusMeta = SIM_STATUS_BADGE[sim.status];
                return (
                  <li
                    key={sim.id}
                    className="flex flex-wrap items-center justify-between gap-3 py-3 first:pt-0 last:pb-0"
                  >
                    <div>
                      <p className="text-sm font-medium text-slate-900">{sim.title}</p>
                      <p className="text-xs text-slate-500">
                        {sim.requested_question_count} questões ·{" "}
                        {sim.net_score !== null ? `Nota líquida: ${sim.net_score}` : "Sem nota"}
                        {sim.percentage !== null ? ` · Acurácia: ${sim.percentage}%` : ""}
                      </p>
                    </div>

                    <div className="flex items-center gap-2.5">
                      <Badge variant={statusMeta.variant}>{statusMeta.label}</Badge>
                      {sim.status === "completed" && (
                        <Link to={`/simulations/${sim.id}/review`}>
                          <Button type="button" variant="outline" size="sm">
                            Revisar escólios
                          </Button>
                        </Link>
                      )}
                      {(sim.status === "ready" || sim.status === "in_progress") && (
                        <Link to={`/simulations/${sim.id}/take`}>
                          <Button type="button" variant="outline" size="sm">
                            Abrir player
                          </Button>
                        </Link>
                      )}
                    </div>
                  </li>
                );
              })}
            </ul>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
