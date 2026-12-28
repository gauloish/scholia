import { formatApiErrorMessage } from "@/api/client";
import { listExamsOptions } from "@/api/generated/@tanstack/react-query.gen";
import type { ExamListItem } from "@/api/generated/types.gen";
import { useJobProgress } from "@/components/shared/JobProgressContext";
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
  Activity,
  ArrowRight,
  BookOpen,
  DollarSign,
  FileText,
  ListTree,
  Pencil,
  Plus,
  RefreshCw,
  Trash2,
} from "lucide-react";
import { type JSX, useState } from "react";
import { Link } from "react-router";

function formatScoringSummary(exam: ExamListItem): string {
  if (exam.default_question_format === "true_false") {
    const pen = Number(exam.wrong_answer_penalty);
    return pen > 0 ? `Certo/Errado · -${pen.toFixed(2)} por erro` : "Certo/Errado · Sem penalidade";
  }
  return `Múltipla escolha (${exam.options_count} alt.)`;
}

/**
 * Primary dashboard route (``/``) listing owner-scoped exams with quick metrics,
 * creation/edit/delete workflows, and shortcuts to costs and background jobs.
 *
 * @returns {JSX.Element} Exams dashboard page.
 */
export function ExamsDashboardPage(): JSX.Element {
  const { openDrawer } = useJobProgress();
  const [formOpen, setFormOpen] = useState(false);
  const [editingExam, setEditingExam] = useState<ExamListItem | null>(null);
  const [deletingExam, setDeletingExam] = useState<ExamListItem | null>(null);

  const examsQuery = useQuery(listExamsOptions({ query: { page: 1, page_size: 50 } }));
  const exams = examsQuery.data?.items ?? [];

  const handleOpenCreate = () => {
    setEditingExam(null);
    setFormOpen(true);
  };

  const handleOpenEdit = (exam: ExamListItem) => {
    setEditingExam(exam);
    setFormOpen(true);
  };

  return (
    <div className="space-y-8">
      <div className="flex flex-col justify-between gap-4 sm:flex-row sm:items-end">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-900">Meus Exames</h1>
          <p className="mt-1 text-sm text-slate-600">
            Organize editais, bibliografia indexada, provas antigas e simulados fundamentados por
            concurso ou certificação.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2.5">
          <Link to="/costs">
            <Button type="button" variant="outline" size="sm">
              <DollarSign className="h-4 w-4" />
              Custos LLM
            </Button>
          </Link>
          <Button type="button" variant="outline" size="sm" onClick={openDrawer}>
            <Activity className="h-4 w-4" />
            Jobs ativos
          </Button>
          <Button type="button" onClick={handleOpenCreate}>
            <Plus className="h-4 w-4" />
            Novo exame
          </Button>
        </div>
      </div>

      {examsQuery.isLoading && (
        <div
          aria-label="Carregando exames"
          className="grid grid-cols-1 gap-5 md:grid-cols-2 lg:grid-cols-3"
        >
          {[1, 2, 3].map((idx) => (
            <div
              key={idx}
              className="h-56 animate-pulse rounded-xl border border-slate-200 bg-white p-5"
            />
          ))}
        </div>
      )}

      {examsQuery.isError && (
        <Card className="border-red-200 bg-red-50/60">
          <CardContent className="flex flex-col items-start justify-between gap-4 p-5 sm:flex-row sm:items-center">
            <div role="alert">
              <p className="font-semibold text-red-900">
                Não foi possível carregar a lista de exames
              </p>
              <p className="mt-0.5 text-sm text-red-800">
                {formatApiErrorMessage(examsQuery.error)}
              </p>
            </div>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => void examsQuery.refetch()}
            >
              <RefreshCw className="h-3.5 w-3.5" />
              Tentar novamente
            </Button>
          </CardContent>
        </Card>
      )}

      {!examsQuery.isLoading && !examsQuery.isError && exams.length === 0 && (
        <Card className="border-dashed border-slate-300 bg-white/80">
          <CardContent className="flex flex-col items-center justify-center py-14 text-center">
            <div className="flex h-12 w-12 items-center justify-center rounded-2xl bg-slate-100 text-slate-700">
              <BookOpen className="h-6 w-6" />
            </div>
            <h2 className="mt-4 text-lg font-semibold text-slate-900">
              Nenhum exame cadastrado ainda
            </h2>
            <p className="mt-1.5 max-w-md text-sm text-slate-600">
              Crie seu primeiro exame para importar a ementa do edital, indexar sua bibliografia e
              gerar simulados com escólios verificáveis.
            </p>
            <Button type="button" className="mt-6" onClick={handleOpenCreate}>
              <Plus className="h-4 w-4" />
              Criar primeiro exame
            </Button>
          </CardContent>
        </Card>
      )}

      {!examsQuery.isLoading && !examsQuery.isError && exams.length > 0 && (
        <div className="grid grid-cols-1 gap-5 md:grid-cols-2 lg:grid-cols-3">
          {exams.map((exam) => {
            const topicCount = exam.stats.topic_count ?? 0;
            const docCount = exam.stats.document_count ?? 0;
            const simCount = exam.stats.completed_simulation_count ?? 0;
            const avgAcc = exam.stats.average_accuracy_pct;

            return (
              <Card
                key={exam.id}
                className="flex flex-col justify-between transition-shadow hover:shadow-md"
              >
                <CardHeader>
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <CardTitle className="truncate text-slate-900">
                        <Link
                          to={`/exams/${exam.id}`}
                          className="hover:text-slate-700 hover:underline"
                        >
                          {exam.name}
                        </Link>
                      </CardTitle>
                      <CardDescription className="mt-1 truncate">
                        {[exam.institution, exam.board, exam.target_year]
                          .filter(Boolean)
                          .join(" · ") || "Sem banca/instituição informada"}
                      </CardDescription>
                    </div>
                    <Badge variant="outline" className="shrink-0 font-mono text-[11px]">
                      {exam.language}
                    </Badge>
                  </div>

                  {exam.description && (
                    <p className="line-clamp-2 pt-1 text-xs text-slate-600">{exam.description}</p>
                  )}
                </CardHeader>

                <CardContent className="space-y-3">
                  <Badge variant="secondary" className="w-fit">
                    {formatScoringSummary(exam)}
                  </Badge>

                  <dl className="grid grid-cols-3 gap-2 rounded-lg bg-slate-50 p-3 text-center">
                    <div>
                      <dt className="flex items-center justify-center gap-1 text-[11px] text-slate-500">
                        <ListTree className="h-3 w-3" />
                        Tópicos
                      </dt>
                      <dd className="mt-0.5 text-sm font-semibold text-slate-900">{topicCount}</dd>
                    </div>
                    <div>
                      <dt className="flex items-center justify-center gap-1 text-[11px] text-slate-500">
                        <FileText className="h-3 w-3" />
                        Docs
                      </dt>
                      <dd className="mt-0.5 text-sm font-semibold text-slate-900">{docCount}</dd>
                    </div>
                    <div>
                      <dt className="text-[11px] text-slate-500">Simulados</dt>
                      <dd className="mt-0.5 text-sm font-semibold text-slate-900">
                        {simCount}
                        {avgAcc !== null && avgAcc !== undefined && (
                          <span className="ml-1 text-[11px] font-normal text-slate-500">
                            ({Number(avgAcc).toFixed(0)}%)
                          </span>
                        )}
                      </dd>
                    </div>
                  </dl>
                </CardContent>

                <CardFooter className="justify-between gap-2 border-t border-slate-100 pt-3">
                  <div className="flex items-center gap-1">
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      aria-label={`Editar ${exam.name}`}
                      onClick={() => handleOpenEdit(exam)}
                    >
                      <Pencil className="h-3.5 w-3.5" />
                      Editar
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      aria-label={`Excluir ${exam.name}`}
                      className="text-red-600 hover:bg-red-50 hover:text-red-700"
                      onClick={() => setDeletingExam(exam)}
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                      Excluir
                    </Button>
                  </div>

                  <Link to={`/exams/${exam.id}`}>
                    <Button type="button" variant="secondary" size="sm">
                      Abrir
                      <ArrowRight className="h-3.5 w-3.5" />
                    </Button>
                  </Link>
                </CardFooter>
              </Card>
            );
          })}
        </div>
      )}

      <ExamFormDialog
        open={formOpen}
        exam={editingExam}
        onClose={() => {
          setFormOpen(false);
          setEditingExam(null);
        }}
      />

      <DeleteExamDialog
        open={Boolean(deletingExam)}
        examId={deletingExam?.id ?? null}
        examName={deletingExam?.name ?? ""}
        onClose={() => setDeletingExam(null)}
      />
    </div>
  );
}
