import { formatApiErrorMessage } from "@/api/client";
import { getSimulationOptions } from "@/api/generated/@tanstack/react-query.gen";
import type { SimulationReviewDetail } from "@/api/generated/types.gen";
import { MarkdownMathRenderer } from "@/components/shared/MarkdownMathRenderer";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { ScholiaCitationCard } from "@/features/simulations/ScholiaCitationCard";
import { cn } from "@/lib/utils";
import { useQuery } from "@tanstack/react-query";
import { ArrowLeft, CheckCircle2, Clock, Flag, MinusCircle, XCircle } from "lucide-react";
import { type JSX, useMemo, useState } from "react";
import { Link, useParams } from "react-router";

type ReviewFilter = "all" | "wrong" | "blank" | "correct" | "flagged";

function formatElapsed(seconds: number | null): string {
  if (seconds === null) {
    return "—";
  }
  const mins = Math.floor(seconds / 60);
  const secs = seconds % 60;
  return `${mins}m ${String(secs).padStart(2, "0")}s`;
}

function formatOptionLabel(label: string | null): string {
  if (!label) {
    return "Em branco";
  }
  if (label === "TRUE") {
    return "Certo (TRUE)";
  }
  if (label === "FALSE") {
    return "Errado (FALSE)";
  }
  return label;
}

/**
 * Simulation review and interactive scholia route (``/simulations/:simulationId/review``, ``RF-12``).
 *
 * Displays detailed scoring metrics (including signed ``raw_score`` vs. non-negative ``net_score``
 * under Cebraspe rules), interactive filters, alternative-by-alternative explanations, synthesized
 * general scholia, and expandable verifiable {@link ScholiaCitationCard} items.
 *
 * @returns {JSX.Element} Simulation review page.
 */
export function SimulationReviewPage(): JSX.Element {
  const { simulationId = "" } = useParams<{ simulationId: string }>();
  const [filter, setFilter] = useState<ReviewFilter>("all");

  const simQuery = useQuery({
    ...getSimulationOptions({ path: { simulation_id: simulationId } }),
    enabled: Boolean(simulationId),
  });

  const sim = simQuery.data;

  const reviewSim =
    sim && (sim.status === "completed" || sim.projection === "review")
      ? (sim as SimulationReviewDetail)
      : null;

  const filteredQuestions = useMemo(() => {
    if (!reviewSim) {
      return [];
    }
    return reviewSim.questions.filter((q) => {
      if (filter === "wrong") {
        return q.is_correct === false;
      }
      if (filter === "blank") {
        return q.is_correct === null;
      }
      if (filter === "correct") {
        return q.is_correct === true;
      }
      if (filter === "flagged") {
        return q.flagged_for_review;
      }
      return true;
    });
  }, [filter, reviewSim]);

  if (simQuery.isLoading) {
    return (
      <div className="space-y-4">
        <div className="h-32 animate-pulse rounded-xl border border-slate-200 bg-white" />
        <div className="h-64 animate-pulse rounded-xl border border-slate-200 bg-white" />
      </div>
    );
  }

  if (simQuery.isError || !sim) {
    return (
      <Card className="border-red-200 bg-red-50/60">
        <CardContent className="space-y-3 p-6">
          <p role="alert" className="font-semibold text-red-900">
            Não foi possível carregar a revisão do simulado
          </p>
          <p className="text-sm text-red-800">{formatApiErrorMessage(simQuery.error)}</p>
          <Link to="/">
            <Button type="button" variant="outline" size="sm">
              Voltar para Exames
            </Button>
          </Link>
        </CardContent>
      </Card>
    );
  }

  if (!reviewSim) {
    return (
      <Card className="mx-auto max-w-xl">
        <CardHeader>
          <CardTitle>{sim.title}</CardTitle>
          <CardDescription>
            O gabarito e os escólios bibliográficos só são liberados após a submissão final.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <Link to={`/simulations/${sim.id}/take`}>
            <Button type="button">Ir para o player do simulado</Button>
          </Link>
        </CardContent>
      </Card>
    );
  }

  const rawScore = Number(reviewSim.raw_score ?? "0");
  const netScore = Number(reviewSim.net_score ?? "0");
  const showRawDiagnostic = reviewSim.raw_score !== null && rawScore !== netScore;

  return (
    <div className="space-y-6">
      {/* Header & Scoreboard */}
      <div className="space-y-3">
        <Link
          to={`/exams/${reviewSim.exam_id}`}
          className="inline-flex items-center gap-1 text-xs font-medium text-slate-500 hover:text-slate-800"
        >
          <ArrowLeft className="h-3.5 w-3.5" />
          Voltar para o exame
        </Link>

        <Card>
          <CardHeader className="flex flex-row flex-wrap items-start justify-between gap-4">
            <div>
              <div className="flex flex-wrap items-center gap-2">
                <Badge variant="success">Concluído</Badge>
                <Badge variant="outline">
                  {reviewSim.question_format === "true_false"
                    ? `Certo/Errado · Penalidade -${Number(reviewSim.wrong_answer_penalty).toFixed(2)}`
                    : `Múltipla escolha (${reviewSim.options_count} alt.)`}
                </Badge>
              </div>
              <CardTitle className="mt-2 text-2xl font-bold">{reviewSim.title}</CardTitle>
            </div>

            <div className="flex items-center gap-2 text-xs text-slate-500">
              <Clock className="h-4 w-4" />
              <span>Tempo: {formatElapsed(reviewSim.elapsed_seconds)}</span>
            </div>
          </CardHeader>

          <CardContent>
            <dl className="grid grid-cols-2 gap-3 rounded-xl bg-slate-50 p-4 sm:grid-cols-5">
              <div>
                <dt className="text-xs text-slate-500">Nota líquida</dt>
                <dd className="mt-0.5 text-xl font-bold text-slate-900">{netScore.toFixed(2)}</dd>
                {showRawDiagnostic && (
                  <p className="text-[11px] text-amber-700">Nota bruta: {rawScore.toFixed(2)}</p>
                )}
              </div>
              <div>
                <dt className="text-xs text-slate-500">Acurácia</dt>
                <dd className="mt-0.5 text-xl font-bold text-slate-900">
                  {Number(reviewSim.percentage ?? "0").toFixed(2)}%
                </dd>
              </div>
              <div>
                <dt className="text-xs text-slate-500">Acertos</dt>
                <dd className="mt-0.5 text-xl font-bold text-emerald-700">
                  {reviewSim.correct_count ?? 0}
                </dd>
              </div>
              <div>
                <dt className="text-xs text-slate-500">Erros</dt>
                <dd className="mt-0.5 text-xl font-bold text-red-700">
                  {reviewSim.wrong_count ?? 0}
                </dd>
              </div>
              <div>
                <dt className="text-xs text-slate-500">Em branco</dt>
                <dd className="mt-0.5 text-xl font-bold text-slate-600">
                  {reviewSim.blank_count ?? 0}
                </dd>
              </div>
            </dl>
          </CardContent>
        </Card>
      </div>

      {/* Filter Bar */}
      <fieldset
        className="flex flex-wrap items-center gap-2 border-0 p-0"
        aria-label="Filtrar questões"
      >
        {(
          [
            ["all", `Todas (${reviewSim.questions.length})`],
            ["wrong", `Erradas (${reviewSim.wrong_count ?? 0})`],
            ["blank", `Em branco (${reviewSim.blank_count ?? 0})`],
            ["correct", `Acertos (${reviewSim.correct_count ?? 0})`],
            [
              "flagged",
              `Marcadas (${reviewSim.questions.filter((q) => q.flagged_for_review).length})`,
            ],
          ] as const
        ).map(([key, label]) => (
          <Button
            key={key}
            type="button"
            size="sm"
            variant={filter === key ? "default" : "outline"}
            onClick={() => setFilter(key)}
          >
            {label}
          </Button>
        ))}
      </fieldset>

      {/* Question Review Cards */}
      {filteredQuestions.length === 0 ? (
        <Card className="border-dashed border-slate-300">
          <CardContent className="p-8 text-center text-sm text-slate-500">
            Nenhuma questão corresponde ao filtro selecionado.
          </CardContent>
        </Card>
      ) : (
        <div className="space-y-6">
          {filteredQuestions.map((q) => {
            const delta = q.score_delta !== null ? Number(q.score_delta) : 0;
            const deltaText = delta > 0 ? `+${delta.toFixed(2)}` : delta.toFixed(2);
            return (
              <Card key={q.id}>
                <CardHeader className="flex flex-row flex-wrap items-start justify-between gap-3 border-b border-slate-100 pb-4">
                  <div className="flex flex-wrap items-center gap-2">
                    <Badge variant="default" className="font-mono">
                      Questão {q.order_index + 1}
                    </Badge>
                    <Badge variant="secondary">{q.topic_title_snapshot}</Badge>
                    {q.is_correct === true && (
                      <Badge variant="success">
                        <CheckCircle2 className="h-3.5 w-3.5" />
                        Correta ({deltaText})
                      </Badge>
                    )}
                    {q.is_correct === false && (
                      <Badge variant="destructive">
                        <XCircle className="h-3.5 w-3.5" />
                        Incorreta ({deltaText})
                      </Badge>
                    )}
                    {q.is_correct === null && (
                      <Badge variant="outline">
                        <MinusCircle className="h-3.5 w-3.5" />
                        Em branco ({deltaText})
                      </Badge>
                    )}
                    {q.flagged_for_review && (
                      <Badge variant="warning">
                        <Flag className="h-3 w-3" />
                        Marcada
                      </Badge>
                    )}
                  </div>

                  <div className="flex flex-wrap items-center gap-3 text-xs text-slate-600">
                    <span>
                      Sua resposta:{" "}
                      <strong className="text-slate-900">
                        {formatOptionLabel(q.selected_answer)}
                      </strong>
                    </span>
                    <span>
                      Gabarito oficial:{" "}
                      <strong className="text-emerald-700">
                        {formatOptionLabel(q.correct_answer)}
                      </strong>
                    </span>
                  </div>
                </CardHeader>

                <CardContent className="space-y-5 pt-5">
                  <MarkdownMathRenderer content={q.stem} className="text-base text-slate-900" />

                  {/* Options with per-option explanations */}
                  <div className="space-y-2.5">
                    {q.options.map((opt) => {
                      const isOfficial = opt.label === q.correct_answer;
                      const isPicked = opt.label === q.selected_answer;
                      return (
                        <div
                          key={opt.label}
                          className={cn(
                            "rounded-xl border p-4 space-y-2",
                            isOfficial
                              ? "border-emerald-300 bg-emerald-50/50"
                              : isPicked
                                ? "border-red-300 bg-red-50/50"
                                : "border-slate-200 bg-white",
                          )}
                        >
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <div className="flex items-start gap-2.5">
                              <span className="rounded-md bg-slate-900/5 px-2 py-0.5 font-mono text-xs font-bold text-slate-900">
                                {opt.label === "TRUE"
                                  ? "Certo"
                                  : opt.label === "FALSE"
                                    ? "Errado"
                                    : opt.label}
                              </span>
                              <MarkdownMathRenderer
                                content={opt.text}
                                className="text-sm font-medium text-slate-900"
                              />
                            </div>
                            <div className="flex items-center gap-1.5">
                              {isOfficial && <Badge variant="success">Gabarito</Badge>}
                              {isPicked && !isOfficial && (
                                <Badge variant="destructive">Sua escolha</Badge>
                              )}
                              {isPicked && isOfficial && (
                                <Badge variant="outline">Sua escolha</Badge>
                              )}
                            </div>
                          </div>

                          {opt.explanation && (
                            <div className="border-t border-slate-200/70 pt-2">
                              <MarkdownMathRenderer
                                content={opt.explanation}
                                className="text-xs text-slate-700"
                              />
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </div>

                  {/* General Scholium */}
                  <section
                    aria-label="Escólio geral"
                    className="rounded-xl border border-slate-200 bg-slate-50/70 p-4 space-y-1.5"
                  >
                    <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-600">
                      Escólio Geral
                    </h4>
                    <MarkdownMathRenderer content={q.general_scholium} className="text-sm" />
                  </section>

                  {/* Verifiable Bibliographic Citations */}
                  <section aria-label="Citações bibliográficas verificáveis" className="space-y-2">
                    <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-600">
                      Fontes Bibliográficas Verificáveis ({q.citations.length})
                    </h4>
                    <div className="space-y-2">
                      {q.citations.map((citation) => (
                        <ScholiaCitationCard key={citation.id} citation={citation} />
                      ))}
                    </div>
                  </section>
                </CardContent>
              </Card>
            );
          })}
        </div>
      )}
    </div>
  );
}
