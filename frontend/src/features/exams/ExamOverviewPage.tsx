import { formatApiErrorMessage } from "@/api/client";
import { getExamOptions, listSimulationsOptions } from "@/api/generated/@tanstack/react-query.gen";
import type { SimulationSummaryRead } from "@/api/generated/types.gen";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { DeleteExamDialog } from "@/features/exams/DeleteExamDialog";
import { ExamFormDialog } from "@/features/exams/ExamFormDialog";
import { useQuery } from "@tanstack/react-query";
import {
  AlertCircle,
  ArrowLeft,
  ArrowRight,
  BarChart3,
  BookMarked,
  FileText,
  ListTree,
  Pencil,
  PlayCircle,
  Trash2,
} from "lucide-react";
import { type JSX, useState } from "react";
import { Link, useNavigate, useParams } from "react-router";

type SimulationStatusValue = SimulationSummaryRead["status"];

const SIMULATION_STATUS_BADGE: Record<
  SimulationStatusValue,
  { label: string; variant: "secondary" | "warning" | "success" | "destructive" | "outline" }
> = {
  generating: { label: "Gerando", variant: "warning" },
  ready: { label: "Pronto", variant: "secondary" },
  in_progress: { label: "Em andamento", variant: "warning" },
  completed: { label: "Concluído", variant: "success" },
  failed: { label: "Falhou", variant: "destructive" },
};

/**
 * Exam overview route (``/exams/:examId``) summarizing the four MVP study pillars:
 * syllabus coverage, indexed documents/chunks, simulation accuracy, and quick action shortcuts.
 *
 * @returns {JSX.Element} Exam overview page.
 */
export function ExamOverviewPage(): JSX.Element {
  const { examId = "" } = useParams<{ examId: string }>();
  const navigate = useNavigate();
  const [editOpen, setEditOpen] = useState(false);
  const [deleteOpen, setDeleteOpen] = useState(false);

  const examQuery = useQuery({
    ...getExamOptions({ path: { exam_id: examId } }),
    enabled: Boolean(examId),
  });

  const simulationsQuery = useQuery({
    ...listSimulationsOptions({ path: { exam_id: examId }, query: { page: 1, page_size: 5 } }),
    enabled: Boolean(examId),
  });

  if (examQuery.isLoading) {
    return (
      <div className="space-y-4">
        <div className="h-24 animate-pulse rounded-xl border border-slate-200 bg-white" />
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-4">
          {[1, 2, 3, 4].map((idx) => (
            <div
              key={idx}
              className="h-44 animate-pulse rounded-xl border border-slate-200 bg-white"
            />
          ))}
        </div>
      </div>
    );
  }

  if (examQuery.isError || !examQuery.data) {
    return (
      <Card className="border-red-200 bg-red-50/60">
        <CardContent className="space-y-3 p-6">
          <p role="alert" className="font-semibold text-red-900">
            Não foi possível carregar os detalhes do exame
          </p>
          <p className="text-sm text-red-800">{formatApiErrorMessage(examQuery.error)}</p>
          <Link to="/">
            <Button type="button" variant="outline" size="sm">
              <ArrowLeft className="h-4 w-4" />
              Voltar para Meus Exames
            </Button>
          </Link>
        </CardContent>
      </Card>
    );
  }

  const exam = examQuery.data;
  const totalTopics = exam.coverage.total_topics ?? 0;
  const coveredTopics = exam.coverage.covered_topics ?? 0;
  const uncoveredTopics = exam.coverage.uncovered_topics ?? 0;
  const activeChunks = exam.coverage.active_chunk_count ?? 0;
  const activePastQuestions = exam.coverage.active_past_question_count ?? 0;
  const coveragePct = Number(exam.coverage.coverage_ratio_pct ?? "0");
  const documentCount = exam.stats.document_count ?? 0;
  const completedSims = exam.stats.completed_simulation_count ?? 0;
  const avgAccuracy = exam.stats.average_accuracy_pct;
  const recentSimulations = simulationsQuery.data?.items ?? [];

  return (
    <div className="space-y-8">
      <div className="flex flex-col justify-between gap-4 sm:flex-row sm:items-start">
        <div className="space-y-1.5">
          <Link
            to="/"
            className="inline-flex items-center gap-1 text-xs font-medium text-slate-500 hover:text-slate-800"
          >
            <ArrowLeft className="h-3.5 w-3.5" />
            Voltar para todos os exames
          </Link>
          <div className="flex flex-wrap items-center gap-2.5">
            <h1 className="text-2xl font-bold tracking-tight text-slate-900">{exam.name}</h1>
            <Badge variant="outline" className="font-mono text-xs">
              {exam.language}
            </Badge>
          </div>
          <p className="text-sm text-slate-600">
            {[exam.institution, exam.board, exam.target_year].filter(Boolean).join(" · ") ||
              "Metadados de banca/órgão não preenchidos"}
          </p>
          {exam.description && (
            <p className="max-w-2xl text-sm text-slate-600">{exam.description}</p>
          )}
        </div>

        <div className="flex items-center gap-2">
          <Button type="button" variant="outline" size="sm" onClick={() => setEditOpen(true)}>
            <Pencil className="h-3.5 w-3.5" />
            Editar
          </Button>
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="border-red-200 text-red-700 hover:bg-red-50"
            onClick={() => setDeleteOpen(true)}
          >
            <Trash2 className="h-3.5 w-3.5" />
            Excluir
          </Button>
        </div>
      </div>

      {/* 4 Study Pillars */}
      <div className="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-4">
        <Card className="flex flex-col justify-between">
          <CardHeader>
            <CardDescription className="flex items-center gap-1.5">
              <ListTree className="h-4 w-4 text-slate-500" />
              Cobertura da Ementa
            </CardDescription>
            <CardTitle className="text-2xl font-bold">
              {coveredTopics}/{totalTopics}
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-2">
            <div className="h-2 w-full overflow-hidden rounded-full bg-slate-100">
              <div
                className="h-full rounded-full bg-slate-900"
                style={{ width: `${Math.min(100, Math.max(0, coveragePct))}%` }}
              />
            </div>
            <p className="text-xs text-slate-600">
              {coveragePct.toFixed(1)}% com bibliografia ativa
              {uncoveredTopics > 0 ? ` · ${uncoveredTopics} descoberto(s)` : ""}
            </p>
          </CardContent>
          <CardFooter>
            <Link to={`/exams/${exam.id}/syllabus`} className="w-full">
              <Button type="button" variant="outline" size="sm" className="w-full justify-between">
                Editar ementa
                <ArrowRight className="h-3.5 w-3.5" />
              </Button>
            </Link>
          </CardFooter>
        </Card>

        <Card className="flex flex-col justify-between">
          <CardHeader>
            <CardDescription className="flex items-center gap-1.5">
              <FileText className="h-4 w-4 text-slate-500" />
              Acervo Documental
            </CardDescription>
            <CardTitle className="text-2xl font-bold">{documentCount} docs</CardTitle>
          </CardHeader>
          <CardContent className="space-y-1 text-xs text-slate-600">
            <p>
              <strong className="text-slate-900">{activeChunks}</strong> chunks bibliográficos
              ativos
            </p>
            <p>
              <strong className="text-slate-900">{activePastQuestions}</strong> questões de provas
              antigas
            </p>
          </CardContent>
          <CardFooter className="flex gap-2">
            <Link to={`/exams/${exam.id}/documents`} className="flex-1">
              <Button type="button" variant="outline" size="sm" className="w-full">
                Documentos
              </Button>
            </Link>
            <Link to={`/exams/${exam.id}/past-questions`} className="flex-1">
              <Button type="button" variant="ghost" size="sm" className="w-full">
                <BookMarked className="h-3.5 w-3.5" />
                Provas
              </Button>
            </Link>
          </CardFooter>
        </Card>

        <Card className="flex flex-col justify-between">
          <CardHeader>
            <CardDescription className="flex items-center gap-1.5">
              <BarChart3 className="h-4 w-4 text-slate-500" />
              Desempenho Acumulado
            </CardDescription>
            <CardTitle className="text-2xl font-bold">
              {avgAccuracy !== null && avgAccuracy !== undefined
                ? `${Number(avgAccuracy).toFixed(1)}%`
                : "—"}
            </CardTitle>
          </CardHeader>
          <CardContent className="text-xs text-slate-600">
            <p>
              <strong className="text-slate-900">{completedSims}</strong> simulado(s) concluído(s)
            </p>
            <p className="mt-1">Acompanhe o rollup por tópico da ementa e lacunas &lt; 60%.</p>
          </CardContent>
          <CardFooter>
            <Link to={`/exams/${exam.id}/analytics`} className="w-full">
              <Button type="button" variant="outline" size="sm" className="w-full justify-between">
                Ver desempenho
                <ArrowRight className="h-3.5 w-3.5" />
              </Button>
            </Link>
          </CardFooter>
        </Card>

        <Card className="flex flex-col justify-between border-slate-900/15 bg-slate-900 text-white">
          <CardHeader>
            <CardDescription className="flex items-center gap-1.5 text-slate-300">
              <PlayCircle className="h-4 w-4 text-slate-200" />
              Simulados Fundamentados
            </CardDescription>
            <CardTitle className="text-xl font-bold text-white">Gerar novo simulado</CardTitle>
          </CardHeader>
          <CardContent className="text-xs text-slate-300">
            {activeChunks > 0 ? (
              <p>
                Pronto para gerar questões inéditas 100% lastreadas nos {activeChunks} chunks ativos
                deste exame.
              </p>
            ) : (
              <p className="flex items-start gap-1.5 text-amber-200">
                <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                Envie bibliografia antes de gerar simulados para garantir escólios verificáveis.
              </p>
            )}
          </CardContent>
          <CardFooter>
            <Link
              to={
                activeChunks > 0
                  ? `/exams/${exam.id}/simulations/new`
                  : `/exams/${exam.id}/documents`
              }
              className="w-full"
            >
              <Button
                type="button"
                variant="secondary"
                size="sm"
                className="w-full justify-between bg-white text-slate-900 hover:bg-slate-100"
              >
                {activeChunks > 0 ? "Configurar simulado" : "Enviar bibliografia"}
                <ArrowRight className="h-3.5 w-3.5" />
              </Button>
            </Link>
          </CardFooter>
        </Card>
      </div>

      {/* Recent Simulations */}
      <Card>
        <CardHeader className="flex flex-row items-center justify-between gap-4">
          <div>
            <CardTitle>Simulados recentes</CardTitle>
            <CardDescription>
              Últimas execuções geradas ou finalizadas para este exame.
            </CardDescription>
          </div>
          <Link to={`/exams/${exam.id}/simulations/new`}>
            <Button type="button" size="sm">
              <PlayCircle className="h-4 w-4" />
              Novo simulado
            </Button>
          </Link>
        </CardHeader>
        <CardContent>
          {simulationsQuery.isLoading ? (
            <p className="text-sm text-slate-500">Carregando simulados...</p>
          ) : recentSimulations.length === 0 ? (
            <p className="rounded-lg border border-dashed border-slate-200 p-6 text-center text-sm text-slate-500">
              Nenhum simulado gerado para este exame até o momento.
            </p>
          ) : (
            <ul className="divide-y divide-slate-100">
              {recentSimulations.map((sim) => {
                const badge = SIMULATION_STATUS_BADGE[sim.status];
                const targetRoute =
                  sim.status === "completed"
                    ? `/simulations/${sim.id}/review`
                    : `/simulations/${sim.id}/take`;
                return (
                  <li
                    key={sim.id}
                    className="flex flex-wrap items-center justify-between gap-3 py-3 first:pt-0 last:pb-0"
                  >
                    <div>
                      <p className="text-sm font-medium text-slate-900">{sim.title}</p>
                      <p className="text-xs text-slate-500">
                        {sim.requested_question_count} questões ·{" "}
                        {sim.question_format === "true_false" ? "Certo/Errado" : "Múltipla escolha"}
                        {sim.percentage !== null &&
                          ` · Acurácia: ${Number(sim.percentage).toFixed(1)}%`}
                      </p>
                    </div>
                    <div className="flex items-center gap-2.5">
                      <Badge variant={badge.variant}>{badge.label}</Badge>
                      {(sim.status === "ready" ||
                        sim.status === "in_progress" ||
                        sim.status === "completed") && (
                        <Link to={targetRoute}>
                          <Button type="button" variant="outline" size="sm">
                            {sim.status === "completed" ? "Revisar escólios" : "Abrir player"}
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

      <ExamFormDialog open={editOpen} exam={exam} onClose={() => setEditOpen(false)} />

      <DeleteExamDialog
        open={deleteOpen}
        examId={exam.id}
        examName={exam.name}
        onClose={() => setDeleteOpen(false)}
        onDeleted={() => void navigate("/")}
      />
    </div>
  );
}
