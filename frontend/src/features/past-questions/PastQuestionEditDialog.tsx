import { formatApiErrorMessage } from "@/api/client";
import { updatePastQuestionMutation } from "@/api/generated/@tanstack/react-query.gen";
import type { PastQuestionOption, PastQuestionRead } from "@/api/generated/types.gen";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input, Label, Select, Textarea } from "@/components/ui/form-controls";
import type { FlattenedSyllabusTopic } from "@/features/syllabus/syllabusTreeUtils";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Loader2 } from "lucide-react";
import { type FormEvent, type JSX, useEffect, useState } from "react";

/**
 * Props accepted by {@link PastQuestionEditDialog}.
 */
export interface PastQuestionEditDialogProps {
  open: boolean;
  examId: string;
  question: PastQuestionRead | null;
  flatTopics: readonly FlattenedSyllabusTopic[];
  onClose: () => void;
}

/**
 * Quick curation modal for editing an extracted past-exam question (stem, options,
 * official answer key, topic links, and visual/active flags) with immediate Qdrant sync.
 *
 * @param {PastQuestionEditDialogProps} props - Target past question, topic list, and callbacks.
 * @returns {JSX.Element} Accessible past-question editing modal.
 */
export function PastQuestionEditDialog({
  open,
  examId,
  question,
  flatTopics,
  onClose,
}: PastQuestionEditDialogProps): JSX.Element {
  const queryClient = useQueryClient();

  const [stem, setStem] = useState("");
  const [options, setOptions] = useState<PastQuestionOption[]>([]);
  const [correctAnswer, setCorrectAnswer] = useState("");
  const [board, setBoard] = useState("");
  const [examYear, setExamYear] = useState("");
  const [hasVisual, setHasVisual] = useState(false);
  const [isActive, setIsActive] = useState(true);
  const [topicIds, setTopicIds] = useState<string[]>([]);
  const [validationError, setValidationError] = useState<string | null>(null);

  useEffect(() => {
    if (open && question) {
      setStem(question.stem);
      setOptions(question.options.map((opt) => ({ ...opt })));
      setCorrectAnswer(question.correct_answer ?? "");
      setBoard(question.board ?? "");
      setExamYear(question.exam_year !== null ? String(question.exam_year) : "");
      setHasVisual(question.has_visual_dependency);
      setIsActive(question.is_active);
      setTopicIds([...question.topic_ids]);
      setValidationError(null);
    }
  }, [open, question]);

  const mutation = useMutation({
    ...updatePastQuestionMutation(),
    onSuccess: async () => {
      await queryClient.invalidateQueries({
        predicate: (query) => {
          const first = query.queryKey[0];
          return (
            typeof first === "object" &&
            first !== null &&
            "_id" in first &&
            ((first as { _id?: unknown })._id === "listPastQuestions" ||
              (first as { _id?: unknown })._id === "getSyllabusTree")
          );
        },
      });
      onClose();
    },
  });

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!question) {
      return;
    }
    setValidationError(null);

    if (stem.trim().length < 5) {
      setValidationError("O enunciado deve ter pelo menos 5 caracteres.");
      return;
    }

    const parsedYear = examYear.trim() ? Number(examYear.trim()) : null;
    if (
      parsedYear !== null &&
      (!Number.isInteger(parsedYear) || parsedYear < 1990 || parsedYear > 2100)
    ) {
      setValidationError("Informe um ano válido entre 1990 e 2100.");
      return;
    }

    mutation.mutate({
      path: { exam_id: examId, question_id: question.id },
      body: {
        stem: stem.trim(),
        options: question.question_type === "multiple_choice" ? options : null,
        correct_answer: correctAnswer.trim() ? correctAnswer.trim() : null,
        board: board.trim() ? board.trim() : null,
        exam_year: parsedYear,
        has_visual_dependency: hasVisual,
        is_active: isActive,
        topic_ids: topicIds,
      },
    });
  };

  const toggleTopic = (tid: string) => {
    setTopicIds((prev) =>
      prev.includes(tid) ? prev.filter((item) => item !== tid) : [...prev, tid],
    );
  };

  return (
    <Dialog
      open={open && Boolean(question)}
      onClose={onClose}
      title={`Editar questão ${question?.question_number ? `#${question.question_number}` : ""}`}
      description="As alterações sincronizam imediatamente o registro no PostgreSQL e no Qdrant."
      className="max-w-2xl"
    >
      <form onSubmit={handleSubmit} className="space-y-4" noValidate>
        {(validationError || mutation.isError) && (
          <div
            role="alert"
            className="rounded-lg border border-red-200 bg-red-50 px-3.5 py-2.5 text-sm text-red-800"
          >
            {validationError ?? formatApiErrorMessage(mutation.error)}
          </div>
        )}

        <div className="space-y-1.5">
          <Label htmlFor="pq-stem">Enunciado *</Label>
          <Textarea
            id="pq-stem"
            rows={4}
            value={stem}
            onChange={(event) => setStem(event.target.value)}
          />
        </div>

        {question?.question_type === "multiple_choice" && options.length > 0 && (
          <div className="space-y-2">
            <p className="text-sm font-medium text-slate-800">Alternativas</p>
            {options.map((opt, idx) => (
              <div key={opt.label} className="flex items-center gap-2">
                <span className="w-6 text-center font-mono text-xs font-semibold text-slate-700">
                  {opt.label}
                </span>
                <Input
                  aria-label={`Alternativa ${opt.label}`}
                  value={opt.text}
                  onChange={(event) =>
                    setOptions((prev) =>
                      prev.map((item, i) =>
                        i === idx ? { ...item, text: event.target.value } : item,
                      ),
                    )
                  }
                />
              </div>
            ))}
          </div>
        )}

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          <div className="space-y-1.5">
            <Label htmlFor="pq-answer">Gabarito oficial</Label>
            <Select
              id="pq-answer"
              value={correctAnswer}
              onChange={(event) => setCorrectAnswer(event.target.value)}
            >
              <option value="">Sem gabarito</option>
              {question?.question_type === "true_false" ? (
                <>
                  <option value="TRUE">Certo (TRUE)</option>
                  <option value="FALSE">Errado (FALSE)</option>
                </>
              ) : (
                <>
                  <option value="A">A</option>
                  <option value="B">B</option>
                  <option value="C">C</option>
                  <option value="D">D</option>
                  <option value="E">E</option>
                </>
              )}
            </Select>
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="pq-board">Banca</Label>
            <Input id="pq-board" value={board} onChange={(event) => setBoard(event.target.value)} />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="pq-year">Ano</Label>
            <Input
              id="pq-year"
              type="number"
              min={1990}
              max={2100}
              value={examYear}
              onChange={(event) => setExamYear(event.target.value)}
            />
          </div>
        </div>

        {flatTopics.length > 0 && (
          <div className="space-y-1.5">
            <p className="text-sm font-medium text-slate-800">Tópicos vinculados</p>
            <div className="max-h-32 space-y-1 overflow-y-auto rounded-lg border border-slate-200 p-2.5">
              {flatTopics.map((topic) => (
                <label
                  key={topic.id}
                  className="flex items-center gap-2 text-xs text-slate-700 cursor-pointer"
                >
                  <input
                    type="checkbox"
                    checked={topicIds.includes(topic.id)}
                    onChange={() => toggleTopic(topic.id)}
                    className="h-3.5 w-3.5 rounded border-slate-300"
                  />
                  <span>{topic.pathLabel}</span>
                </label>
              ))}
            </div>
          </div>
        )}

        <div className="flex flex-wrap gap-5 pt-1 text-sm text-slate-700">
          <label className="flex items-center gap-2 cursor-pointer">
            <input
              type="checkbox"
              checked={isActive}
              onChange={(event) => setIsActive(event.target.checked)}
              className="h-4 w-4 rounded border-slate-300"
            />
            Ativa para referência de estilo (few-shot)
          </label>
          <label className="flex items-center gap-2 cursor-pointer">
            <input
              type="checkbox"
              checked={hasVisual}
              onChange={(event) => setHasVisual(event.target.checked)}
              className="h-4 w-4 rounded border-slate-300"
            />
            Depende de figura/tabela visual
          </label>
        </div>

        <div className="flex items-center justify-end gap-2.5 pt-2">
          <Button type="button" variant="outline" onClick={onClose} disabled={mutation.isPending}>
            Cancelar
          </Button>
          <Button type="submit" disabled={mutation.isPending}>
            {mutation.isPending && <Loader2 className="h-4 w-4 animate-spin" />}
            Salvar curadoria
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
