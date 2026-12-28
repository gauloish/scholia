import { formatApiErrorMessage } from "@/api/client";
import {
  deletePastQuestionMutation,
  getSyllabusTreeOptions,
  listPastQuestionsOptions,
  updatePastQuestionMutation,
} from "@/api/generated/@tanstack/react-query.gen";
import type { PastQuestionRead } from "@/api/generated/types.gen";
import { MarkdownMathRenderer } from "@/components/shared/MarkdownMathRenderer";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input, Select } from "@/components/ui/form-controls";
import { PastQuestionEditDialog } from "@/features/past-questions/PastQuestionEditDialog";
import { flattenSyllabusTree } from "@/features/syllabus/syllabusTreeUtils";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BookMarked, Eye, EyeOff, Image as ImageIcon, Pencil, Search, Trash2 } from "lucide-react";
import { type JSX, useMemo, useState } from "react";
import { Link, useParams } from "react-router";

/**
 * Past questions light curation route (``/exams/:examId/past-questions``, ``RF-07``) with
 * filtering by search query, board, year, syllabus topic, active flag, and visual dependency,
 * one-click ``is_active`` toggle, and inline edit dialog syncing Qdrant immediately.
 *
 * @returns {JSX.Element} Past questions curation screen.
 */
export function PastQuestionsPage(): JSX.Element {
  const { examId = "" } = useParams<{ examId: string }>();
  const queryClient = useQueryClient();

  const [search, setSearch] = useState("");
  const [boardFilter, setBoardFilter] = useState("");
  const [yearFilter, setYearFilter] = useState("");
  const [topicFilter, setTopicFilter] = useState("");
  const [activeFilter, setActiveFilter] = useState<"" | "true" | "false">("");
  const [visualFilter, setVisualFilter] = useState<"" | "true" | "false">("");
  const [page, setPage] = useState(1);
  const [editingQuestion, setEditingQuestion] = useState<PastQuestionRead | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const syllabusQuery = useQuery({
    ...getSyllabusTreeOptions({ path: { exam_id: examId } }),
    enabled: Boolean(examId),
  });
  const flatTopics = useMemo(
    () => flattenSyllabusTree(syllabusQuery.data ?? []),
    [syllabusQuery.data],
  );
  const topicLabelsById = useMemo(() => {
    const map = new Map<string, string>();
    for (const item of flatTopics) {
      map.set(item.id, item.code ? `${item.code} ${item.title}` : item.title);
    }
    return map;
  }, [flatTopics]);

  const parsedYear = yearFilter.trim() ? Number(yearFilter.trim()) : undefined;
  const listQuery = useQuery({
    ...listPastQuestionsOptions({
      path: { exam_id: examId },
      query: {
        page,
        page_size: 15,
        ...(search.trim() ? { q: search.trim() } : {}),
        ...(boardFilter.trim() ? { board: boardFilter.trim() } : {}),
        ...(parsedYear !== undefined && !Number.isNaN(parsedYear) ? { exam_year: parsedYear } : {}),
        ...(topicFilter ? { topic_id: topicFilter } : {}),
        ...(activeFilter !== "" ? { is_active: activeFilter === "true" } : {}),
        ...(visualFilter !== "" ? { has_visual_dependency: visualFilter === "true" } : {}),
      },
    }),
    enabled: Boolean(examId),
  });

  const invalidatePastQuestions = async () => {
    await queryClient.invalidateQueries({
      predicate: (query) => {
        const first = query.queryKey[0];
        return (
          typeof first === "object" &&
          first !== null &&
          "_id" in first &&
          ((first as { _id?: unknown })._id === "listPastQuestions" ||
            (first as { _id?: unknown })._id === "getSyllabusTree" ||
            (first as { _id?: unknown })._id === "getExam")
        );
      },
    });
  };

  const toggleActiveMutation = useMutation({
    ...updatePastQuestionMutation(),
    onSuccess: async () => {
      setActionError(null);
      await invalidatePastQuestions();
    },
    onError: (err) => setActionError(formatApiErrorMessage(err)),
  });

  const deleteMutation = useMutation({
    ...deletePastQuestionMutation(),
    onSuccess: async () => {
      setActionError(null);
      await invalidatePastQuestions();
    },
    onError: (err) => setActionError(formatApiErrorMessage(err)),
  });

  const questions = listQuery.data?.items ?? [];
  const totalPages = listQuery.data?.total_pages ?? 0;

  return (
    <div className="space-y-6">
      <div className="flex flex-col justify-between gap-4 sm:flex-row sm:items-end">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-900">
            Curadoria de Provas Antigas
          </h1>
          <p className="mt-1 text-sm text-slate-600">
            Revise questões extraídas, corrija enunciados ou gabaritos e defina quais itens
            permanecem ativos como exemplos de estilo (few-shot).
          </p>
        </div>

        <Link to={`/exams/${examId}/documents`}>
          <Button type="button" variant="outline" size="sm">
            Enviar nova prova antiga
          </Button>
        </Link>
      </div>

      {/* Filters */}
      <Card>
        <CardContent className="grid grid-cols-1 gap-3 p-4 sm:grid-cols-2 lg:grid-cols-6">
          <div className="relative sm:col-span-2">
            <Search className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-slate-400" />
            <Input
              aria-label="Buscar no enunciado"
              placeholder="Buscar termo no enunciado..."
              className="pl-9"
              value={search}
              onChange={(event) => {
                setSearch(event.target.value);
                setPage(1);
              }}
            />
          </div>

          <Input
            aria-label="Filtrar por banca"
            placeholder="Banca (ex.: FGV)"
            value={boardFilter}
            onChange={(event) => {
              setBoardFilter(event.target.value);
              setPage(1);
            }}
          />

          <Input
            aria-label="Filtrar por ano"
            type="number"
            placeholder="Ano"
            value={yearFilter}
            onChange={(event) => {
              setYearFilter(event.target.value);
              setPage(1);
            }}
          />

          <Select
            aria-label="Filtrar por tópico"
            value={topicFilter}
            onChange={(event) => {
              setTopicFilter(event.target.value);
              setPage(1);
            }}
          >
            <option value="">Todos os tópicos</option>
            {flatTopics.map((t) => (
              <option key={t.id} value={t.id}>
                {t.code ? `${t.code} ${t.title}` : t.title}
              </option>
            ))}
          </Select>

          <div className="flex gap-2">
            <Select
              aria-label="Filtrar por status ativo"
              value={activeFilter}
              onChange={(event) => {
                setActiveFilter(event.target.value as "" | "true" | "false");
                setPage(1);
              }}
            >
              <option value="">Ativas e inativas</option>
              <option value="true">Somente ativas</option>
              <option value="false">Somente inativas</option>
            </Select>
            <Select
              aria-label="Filtrar por dependência visual"
              value={visualFilter}
              onChange={(event) => {
                setVisualFilter(event.target.value as "" | "true" | "false");
                setPage(1);
              }}
            >
              <option value="">Visual: todas</option>
              <option value="true">Com figura</option>
              <option value="false">Sem figura</option>
            </Select>
          </div>
        </CardContent>
      </Card>

      {actionError && (
        <div
          role="alert"
          className="rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800"
        >
          {actionError}
        </div>
      )}

      {listQuery.isLoading && (
        <div className="space-y-3">
          {[1, 2, 3].map((idx) => (
            <div
              key={idx}
              className="h-32 animate-pulse rounded-xl border border-slate-200 bg-white"
            />
          ))}
        </div>
      )}

      {listQuery.isError && (
        <Card className="border-red-200 bg-red-50/60">
          <CardContent className="p-5 text-sm text-red-800" role="alert">
            {formatApiErrorMessage(listQuery.error)}
          </CardContent>
        </Card>
      )}

      {!listQuery.isLoading && !listQuery.isError && questions.length === 0 && (
        <Card className="border-dashed border-slate-300">
          <CardContent className="flex flex-col items-center justify-center py-14 text-center">
            <div className="flex h-12 w-12 items-center justify-center rounded-2xl bg-slate-100 text-slate-700">
              <BookMarked className="h-6 w-6" />
            </div>
            <h2 className="mt-4 text-base font-semibold text-slate-900">
              Nenhuma questão encontrada
            </h2>
            <p className="mt-1 max-w-md text-sm text-slate-600">
              Ajuste os filtros ou envie um caderno de prova antiga na aba Documentos para iniciar a
              extração.
            </p>
          </CardContent>
        </Card>
      )}

      {questions.length > 0 && (
        <div className="space-y-3">
          {questions.map((question) => (
            <Card key={question.id} className={question.is_active ? "" : "opacity-75"}>
              <CardContent className="space-y-3 p-5">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="flex flex-wrap items-center gap-1.5">
                    {question.question_number && (
                      <Badge variant="outline" className="font-mono">
                        Q{question.question_number}
                      </Badge>
                    )}
                    {question.board && <Badge variant="secondary">{question.board}</Badge>}
                    {question.exam_year && <Badge variant="outline">{question.exam_year}</Badge>}
                    <Badge variant={question.is_active ? "success" : "secondary"}>
                      {question.is_active ? "Ativa" : "Inativa"}
                    </Badge>
                    {question.correct_answer ? (
                      <Badge variant="default" className="font-mono">
                        Gabarito: {question.correct_answer}
                      </Badge>
                    ) : (
                      <Badge variant="warning">Sem gabarito</Badge>
                    )}
                    {question.has_visual_dependency && (
                      <Badge variant="warning">
                        <ImageIcon className="h-3 w-3" />
                        Dependência visual
                      </Badge>
                    )}
                  </div>

                  <div className="flex items-center gap-1.5">
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      aria-label={
                        question.is_active
                          ? `Desativar questão ${question.question_number ?? question.id}`
                          : `Ativar questão ${question.question_number ?? question.id}`
                      }
                      disabled={toggleActiveMutation.isPending}
                      onClick={() =>
                        toggleActiveMutation.mutate({
                          path: { exam_id: examId, question_id: question.id },
                          body: { is_active: !question.is_active },
                        })
                      }
                    >
                      {question.is_active ? (
                        <>
                          <EyeOff className="h-3.5 w-3.5" />
                          Desativar
                        </>
                      ) : (
                        <>
                          <Eye className="h-3.5 w-3.5" />
                          Ativar
                        </>
                      )}
                    </Button>
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      aria-label={`Editar questão ${question.question_number ?? question.id}`}
                      onClick={() => setEditingQuestion(question)}
                    >
                      <Pencil className="h-3.5 w-3.5" />
                      Editar
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon"
                      aria-label={`Excluir questão ${question.question_number ?? question.id}`}
                      className="text-red-600 hover:bg-red-50 hover:text-red-700"
                      disabled={deleteMutation.isPending}
                      onClick={() =>
                        deleteMutation.mutate({
                          path: { exam_id: examId, question_id: question.id },
                        })
                      }
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </Button>
                  </div>
                </div>

                <MarkdownMathRenderer content={question.stem} />

                {question.options.length > 0 && (
                  <ul className="space-y-1.5 rounded-lg bg-slate-50 p-3 text-xs text-slate-700">
                    {question.options.map((opt) => (
                      <li key={opt.label} className="flex gap-2">
                        <span className="font-mono font-semibold text-slate-900">{opt.label})</span>
                        <span>{opt.text}</span>
                      </li>
                    ))}
                  </ul>
                )}

                {question.topic_ids.length > 0 && (
                  <div className="flex flex-wrap gap-1.5">
                    {question.topic_ids.map((tid) => (
                      <Badge key={tid} variant="outline" className="text-[11px]">
                        {topicLabelsById.get(tid) ?? tid.slice(0, 8)}
                      </Badge>
                    ))}
                  </div>
                )}
              </CardContent>
            </Card>
          ))}
        </div>
      )}

      {totalPages > 1 && (
        <div className="flex items-center justify-between text-xs text-slate-600">
          <span>
            Página {page} de {totalPages} ({listQuery.data?.total ?? 0} questões)
          </span>
          <div className="flex items-center gap-2">
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={page <= 1}
              onClick={() => setPage((prev) => Math.max(1, prev - 1))}
            >
              Anterior
            </Button>
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={page >= totalPages}
              onClick={() => setPage((prev) => Math.min(totalPages, prev + 1))}
            >
              Próxima
            </Button>
          </div>
        </div>
      )}

      <PastQuestionEditDialog
        open={Boolean(editingQuestion)}
        examId={examId}
        question={editingQuestion}
        flatTopics={flatTopics}
        onClose={() => setEditingQuestion(null)}
      />
    </div>
  );
}
