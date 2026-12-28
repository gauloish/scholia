import { formatApiErrorMessage } from "@/api/client";
import {
  getSimulationOptions,
  saveSimulationAnswerMutation,
  startSimulationMutation,
  submitSimulationMutation,
} from "@/api/generated/@tanstack/react-query.gen";
import type { SimulationPlayerDetail } from "@/api/generated/types.gen";
import { useJobProgress } from "@/components/shared/JobProgressContext";
import { MarkdownMathRenderer } from "@/components/shared/MarkdownMathRenderer";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Dialog } from "@/components/ui/dialog";
import { cn } from "@/lib/utils";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Activity,
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  CheckCircle2,
  Clock,
  Eraser,
  Flag,
  Loader2,
  Play,
  Send,
} from "lucide-react";
import { type JSX, useEffect, useState } from "react";
import { Link, Navigate, useNavigate, useParams } from "react-router";

interface LocalAnswerDraft {
  selected_answer: string | null;
  flagged_for_review: boolean;
}

function formatTimerClock(totalSeconds: number): string {
  const safe = Math.max(0, Math.floor(totalSeconds));
  const mins = Math.floor(safe / 60);
  const secs = safe % 60;
  return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
}

/**
 * Interactive simulation player route (``/simulations/:simulationId/take``, ``RF-11``).
 *
 * Consumes the leak-free ``player`` projection (zero answer keys or scholia in transit),
 * supports ``ready -> in_progress`` start, idempotent autosave per selection/flag change,
 * optional countdown timer, side question navigation grid, and confirmed immutable submission.
 *
 * @returns {JSX.Element} Simulation player screen.
 */
export function SimulationPlayerPage(): JSX.Element {
  const { simulationId = "" } = useParams<{ simulationId: string }>();
  const navigate = useNavigate();
  const { trackJob } = useJobProgress();
  const queryClient = useQueryClient();

  const [currentIndex, setCurrentIndex] = useState(0);
  const [drafts, setDrafts] = useState<Record<string, LocalAnswerDraft>>({});
  const [submitModalOpen, setSubmitModalOpen] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [nowTick, setNowTick] = useState(() => Date.now());

  const simQuery = useQuery({
    ...getSimulationOptions({ path: { simulation_id: simulationId } }),
    enabled: Boolean(simulationId),
  });

  const sim = simQuery.data;

  // Hydrate local answer map whenever the simulation payload loads.
  useEffect(() => {
    if (!sim || sim.projection === "review") {
      return;
    }
    const playerSim = sim as SimulationPlayerDetail;
    const nextDrafts: Record<string, LocalAnswerDraft> = {};
    for (const q of playerSim.questions) {
      nextDrafts[q.id] = {
        selected_answer: q.selected_answer,
        flagged_for_review: q.flagged_for_review,
      };
    }
    setDrafts(nextDrafts);
  }, [sim]);

  // Tick timer once per second while in_progress with time_limit_minutes.
  useEffect(() => {
    if (!sim || sim.status !== "in_progress" || !sim.time_limit_minutes) {
      return;
    }
    const timer = window.setInterval(() => setNowTick(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [sim]);

  const invalidateSimulation = async () => {
    await queryClient.invalidateQueries({
      predicate: (query) => {
        const first = query.queryKey[0];
        return (
          typeof first === "object" &&
          first !== null &&
          "_id" in first &&
          ((first as { _id?: unknown })._id === "getSimulation" ||
            (first as { _id?: unknown })._id === "listSimulations" ||
            (first as { _id?: unknown })._id === "getExam" ||
            (first as { _id?: unknown })._id === "getExamTopicAnalytics")
        );
      },
    });
  };

  const startMutation = useMutation({
    ...startSimulationMutation(),
    onSuccess: async () => {
      await invalidateSimulation();
    },
  });

  const saveAnswerMutation = useMutation({
    ...saveSimulationAnswerMutation(),
    onSuccess: () => {
      setSaveError(null);
    },
    onError: (err) => {
      setSaveError(formatApiErrorMessage(err));
    },
  });

  const submitMutation = useMutation({
    ...submitSimulationMutation(),
    onSuccess: async () => {
      await invalidateSimulation();
      setSubmitModalOpen(false);
      void navigate(`/simulations/${simulationId}/review`, { replace: true });
    },
  });

  if (simQuery.isLoading) {
    return (
      <div className="space-y-4">
        <div className="h-16 animate-pulse rounded-xl border border-slate-200 bg-white" />
        <div className="h-96 animate-pulse rounded-xl border border-slate-200 bg-white" />
      </div>
    );
  }

  if (simQuery.isError || !sim) {
    return (
      <Card className="border-red-200 bg-red-50/60">
        <CardContent className="space-y-3 p-6">
          <p role="alert" className="font-semibold text-red-900">
            Não foi possível carregar o simulado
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

  if (sim.status === "completed" || sim.projection === "review") {
    return <Navigate to={`/simulations/${simulationId}/review`} replace />;
  }

  const playerSim = sim as SimulationPlayerDetail;

  if (playerSim.status === "generating" || playerSim.status === "failed") {
    return (
      <Card className="mx-auto max-w-xl">
        <CardHeader>
          <CardTitle>{playerSim.title}</CardTitle>
          <CardDescription>
            {playerSim.status === "generating"
              ? "As questões ainda estão sendo geradas e auditadas pelos agentes."
              : "A geração deste simulado falhou. Verifique o histórico de jobs."}
          </CardDescription>
        </CardHeader>
        <CardContent className="flex flex-wrap items-center gap-3">
          {playerSim.job_id && (
            <Button
              type="button"
              onClick={() => {
                if (playerSim.job_id) {
                  trackJob(playerSim.job_id);
                }
              }}
            >
              <Activity className="h-4 w-4" />
              Acompanhar progresso do job
            </Button>
          )}
          <Link to={`/exams/${playerSim.exam_id}`}>
            <Button type="button" variant="outline">
              Voltar ao exame
            </Button>
          </Link>
        </CardContent>
      </Card>
    );
  }

  if (playerSim.status === "ready") {
    return (
      <Card className="mx-auto max-w-2xl">
        <CardHeader>
          <Badge variant="success" className="w-fit">
            Pronto para execução
          </Badge>
          <CardTitle className="pt-1 text-xl">{playerSim.title}</CardTitle>
          <CardDescription>
            Revise as regras do simulado antes de iniciar o cronômetro e o salvamento automático.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-5">
          <dl className="grid grid-cols-2 gap-3 rounded-xl bg-slate-50 p-4 text-sm sm:grid-cols-4">
            <div>
              <dt className="text-xs text-slate-500">Questões</dt>
              <dd className="mt-0.5 font-semibold text-slate-900">{playerSim.questions.length}</dd>
            </div>
            <div>
              <dt className="text-xs text-slate-500">Formato</dt>
              <dd className="mt-0.5 font-semibold text-slate-900">
                {playerSim.question_format === "true_false" ? "Certo/Errado" : "Múltipla escolha"}
              </dd>
            </div>
            <div>
              <dt className="text-xs text-slate-500">Penalidade</dt>
              <dd className="mt-0.5 font-semibold text-slate-900">
                {playerSim.question_format === "true_false"
                  ? `-${Number(playerSim.wrong_answer_penalty).toFixed(2)}`
                  : "0.00"}
              </dd>
            </div>
            <div>
              <dt className="text-xs text-slate-500">Em branco</dt>
              <dd className="mt-0.5 font-semibold text-slate-900">
                {playerSim.allow_blank ? "Permitido" : "Obrigatório responder"}
              </dd>
            </div>
          </dl>

          {startMutation.isError && (
            <p role="alert" className="text-sm text-red-700">
              {formatApiErrorMessage(startMutation.error)}
            </p>
          )}

          <div className="flex flex-wrap items-center justify-between gap-3">
            <Link to={`/exams/${playerSim.exam_id}`}>
              <Button type="button" variant="outline">
                <ArrowLeft className="h-4 w-4" />
                Voltar ao exame
              </Button>
            </Link>
            <Button
              type="button"
              disabled={startMutation.isPending}
              onClick={() => startMutation.mutate({ path: { simulation_id: playerSim.id } })}
            >
              {startMutation.isPending ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Play className="h-4 w-4" />
              )}
              Iniciar simulado
            </Button>
          </div>
        </CardContent>
      </Card>
    );
  }

  // Active in_progress player
  const questions = playerSim.questions;
  const activeQuestion = questions[currentIndex] ?? questions[0];

  const answeredCount = questions.filter((q) => Boolean(drafts[q.id]?.selected_answer)).length;
  const blankCount = questions.length - answeredCount;
  const flaggedCount = questions.filter((q) => Boolean(drafts[q.id]?.flagged_for_review)).length;

  const remainingSeconds =
    playerSim.time_limit_minutes && playerSim.started_at
      ? Math.max(
          0,
          playerSim.time_limit_minutes * 60 -
            Math.floor((nowTick - new Date(playerSim.started_at).getTime()) / 1000),
        )
      : null;

  const persistAnswer = (questionId: string, nextDraft: LocalAnswerDraft) => {
    setDrafts((prev) => ({ ...prev, [questionId]: nextDraft }));
    saveAnswerMutation.mutate({
      path: { simulation_id: playerSim.id, question_id: questionId },
      body: {
        selected_answer: nextDraft.selected_answer,
        flagged_for_review: nextDraft.flagged_for_review,
      },
    });
  };

  if (!activeQuestion) {
    return (
      <Card>
        <CardContent className="p-6 text-sm text-slate-600">
          Este simulado não possui questões registradas.
        </CardContent>
      </Card>
    );
  }

  const currentDraft = drafts[activeQuestion.id] ?? {
    selected_answer: activeQuestion.selected_answer,
    flagged_for_review: activeQuestion.flagged_for_review,
  };

  const cannotSubmitDueToBlanks = !playerSim.allow_blank && blankCount > 0;

  return (
    <div className="space-y-6">
      {/* Top Status Strip */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-200 bg-white px-5 py-3.5 shadow-2xs">
        <div>
          <h1 className="text-lg font-bold text-slate-900">{playerSim.title}</h1>
          <p className="text-xs text-slate-500">
            {answeredCount} de {questions.length} respondida(s) · {flaggedCount} marcada(s) para
            revisão
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-3">
          {remainingSeconds !== null && (
            <Badge
              variant={remainingSeconds <= 120 ? "destructive" : "outline"}
              className="font-mono text-xs"
            >
              <Clock className="h-3.5 w-3.5" />
              {formatTimerClock(remainingSeconds)}
            </Badge>
          )}
          <output className="text-xs text-slate-500">
            {saveAnswerMutation.isPending ? "Salvando rascunho..." : "Rascunho salvo"}
          </output>
          <Button type="button" size="sm" onClick={() => setSubmitModalOpen(true)}>
            <Send className="h-3.5 w-3.5" />
            Finalizar e corrigir
          </Button>
        </div>
      </div>

      {saveError && (
        <div
          role="alert"
          className="rounded-lg border border-red-200 bg-red-50 px-4 py-2.5 text-sm text-red-800"
        >
          {saveError}
        </div>
      )}

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-4">
        {/* Main Question Card */}
        <Card className="lg:col-span-3">
          <CardHeader className="flex flex-row flex-wrap items-start justify-between gap-3 border-b border-slate-100 pb-4">
            <div className="space-y-1">
              <div className="flex flex-wrap items-center gap-2">
                <Badge variant="default" className="font-mono">
                  Questão {currentIndex + 1} de {questions.length}
                </Badge>
                <Badge variant="secondary">{activeQuestion.topic_title_snapshot}</Badge>
                <Badge variant="outline">{activeQuestion.difficulty}</Badge>
              </div>
            </div>

            <Button
              type="button"
              variant={currentDraft.flagged_for_review ? "secondary" : "outline"}
              size="sm"
              aria-pressed={currentDraft.flagged_for_review}
              onClick={() =>
                persistAnswer(activeQuestion.id, {
                  ...currentDraft,
                  flagged_for_review: !currentDraft.flagged_for_review,
                })
              }
            >
              <Flag
                className={cn(
                  "h-3.5 w-3.5",
                  currentDraft.flagged_for_review && "fill-amber-500 text-amber-600",
                )}
              />
              {currentDraft.flagged_for_review ? "Marcada para revisão" : "Marcar revisão"}
            </Button>
          </CardHeader>

          <CardContent className="space-y-6 pt-5">
            <MarkdownMathRenderer
              content={activeQuestion.stem}
              className="text-base text-slate-900"
            />

            <fieldset aria-label="Alternativas da questão" className="space-y-2.5 border-0 p-0">
              {activeQuestion.options.map((opt) => {
                const isSelected = currentDraft.selected_answer === opt.label;
                const displayLabel =
                  opt.label === "TRUE" ? "Certo" : opt.label === "FALSE" ? "Errado" : opt.label;
                return (
                  <label
                    key={opt.label}
                    className={cn(
                      "flex w-full items-start gap-3 rounded-xl border p-4 text-left transition-all cursor-pointer",
                      isSelected
                        ? "border-slate-900 bg-slate-900/5 ring-2 ring-slate-900/15"
                        : "border-slate-200 bg-white hover:border-slate-300 hover:bg-slate-50/70",
                    )}
                  >
                    <input
                      type="radio"
                      name={`question-${activeQuestion.id}`}
                      value={opt.label}
                      checked={isSelected}
                      onChange={() =>
                        persistAnswer(activeQuestion.id, {
                          ...currentDraft,
                          selected_answer: opt.label,
                        })
                      }
                      className="sr-only"
                    />
                    <span
                      className={cn(
                        "mt-0.5 flex h-7 min-w-7 shrink-0 items-center justify-center rounded-lg px-2 font-mono text-xs font-bold",
                        isSelected ? "bg-slate-900 text-white" : "bg-slate-100 text-slate-700",
                      )}
                    >
                      {displayLabel}
                    </span>
                    <div className="min-w-0 flex-1">
                      <MarkdownMathRenderer content={opt.text} className="text-sm text-slate-800" />
                    </div>
                  </label>
                );
              })}
            </fieldset>

            <div className="flex flex-wrap items-center justify-between gap-3 border-t border-slate-100 pt-4">
              <div>
                {playerSim.allow_blank && currentDraft.selected_answer !== null && (
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    onClick={() =>
                      persistAnswer(activeQuestion.id, {
                        ...currentDraft,
                        selected_answer: null,
                      })
                    }
                  >
                    <Eraser className="h-3.5 w-3.5" />
                    Deixar em branco
                  </Button>
                )}
              </div>

              <div className="flex items-center gap-2">
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={currentIndex === 0}
                  onClick={() => setCurrentIndex((prev) => Math.max(0, prev - 1))}
                >
                  <ArrowLeft className="h-3.5 w-3.5" />
                  Anterior
                </Button>
                {currentIndex < questions.length - 1 ? (
                  <Button
                    type="button"
                    size="sm"
                    onClick={() =>
                      setCurrentIndex((prev) => Math.min(questions.length - 1, prev + 1))
                    }
                  >
                    Próxima
                    <ArrowRight className="h-3.5 w-3.5" />
                  </Button>
                ) : (
                  <Button type="button" size="sm" onClick={() => setSubmitModalOpen(true)}>
                    <CheckCircle2 className="h-3.5 w-3.5" />
                    Revisar e enviar
                  </Button>
                )}
              </div>
            </div>
          </CardContent>
        </Card>

        {/* Side Navigation Grid */}
        <Card className="h-fit">
          <CardHeader>
            <CardTitle className="text-sm">Navegação</CardTitle>
            <CardDescription className="text-xs">
              Clique em uma questão para saltar diretamente.
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="grid grid-cols-5 gap-2">
              {questions.map((q, idx) => {
                const draft = drafts[q.id];
                const isCurrent = idx === currentIndex;
                const isAnswered = Boolean(draft?.selected_answer);
                const isFlagged = Boolean(draft?.flagged_for_review);
                return (
                  <button
                    key={q.id}
                    type="button"
                    aria-label={`Ir para questão ${idx + 1}`}
                    onClick={() => setCurrentIndex(idx)}
                    className={cn(
                      "relative flex h-9 items-center justify-center rounded-lg border font-mono text-xs font-semibold transition-colors cursor-pointer",
                      isCurrent
                        ? "border-slate-900 bg-slate-900 text-white"
                        : isAnswered
                          ? "border-emerald-300 bg-emerald-50 text-emerald-900"
                          : "border-slate-200 bg-white text-slate-700 hover:bg-slate-50",
                    )}
                  >
                    {idx + 1}
                    {isFlagged && (
                      <span
                        aria-hidden="true"
                        className="absolute -right-1 -top-1 h-2.5 w-2.5 rounded-full bg-amber-500 ring-2 ring-white"
                      />
                    )}
                  </button>
                );
              })}
            </div>

            <div className="space-y-1 border-t border-slate-100 pt-3 text-[11px] text-slate-500">
              <p>Verde: respondida · Branco: pendente · Ponto âmbar: marcada para revisão.</p>
            </div>
          </CardContent>
        </Card>
      </div>

      {/* Submit Confirmation Modal */}
      <Dialog
        open={submitModalOpen}
        onClose={() => setSubmitModalOpen(false)}
        title="Finalizar e corrigir simulado"
        description="Após o envio, suas respostas tornam-se imutáveis e o gabarito com escólios será liberado."
      >
        <div className="space-y-4">
          <dl className="grid grid-cols-3 gap-2 rounded-xl bg-slate-50 p-3.5 text-center text-sm">
            <div>
              <dt className="text-xs text-slate-500">Respondidas</dt>
              <dd className="mt-0.5 font-bold text-emerald-700">{answeredCount}</dd>
            </div>
            <div>
              <dt className="text-xs text-slate-500">Em branco</dt>
              <dd className="mt-0.5 font-bold text-slate-800">{blankCount}</dd>
            </div>
            <div>
              <dt className="text-xs text-slate-500">Revisão</dt>
              <dd className="mt-0.5 font-bold text-amber-700">{flaggedCount}</dd>
            </div>
          </dl>

          {cannotSubmitDueToBlanks && (
            <div
              role="alert"
              className="flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900"
            >
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
              <span>
                Este exame não permite questões em branco. Responda todas as {blankCount}{" "}
                questão(ões) restante(s) antes de enviar.
              </span>
            </div>
          )}

          {submitMutation.isError && (
            <p role="alert" className="text-sm text-red-700">
              {formatApiErrorMessage(submitMutation.error)}
            </p>
          )}

          <div className="flex items-center justify-end gap-2.5">
            <Button
              type="button"
              variant="outline"
              onClick={() => setSubmitModalOpen(false)}
              disabled={submitMutation.isPending}
            >
              Continuar respondendo
            </Button>
            <Button
              type="button"
              disabled={submitMutation.isPending || cannotSubmitDueToBlanks}
              onClick={() => submitMutation.mutate({ path: { simulation_id: playerSim.id } })}
            >
              {submitMutation.isPending ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Send className="h-4 w-4" />
              )}
              Confirmar envio
            </Button>
          </div>
        </div>
      </Dialog>
    </div>
  );
}
