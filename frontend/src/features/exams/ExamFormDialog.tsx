import { formatApiErrorMessage } from "@/api/client";
import { createExamMutation, updateExamMutation } from "@/api/generated/@tanstack/react-query.gen";
import type { ExamListItem, ExamRead } from "@/api/generated/types.gen";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input, Label, Select, Textarea } from "@/components/ui/form-controls";
import {
  type ExamFormValues,
  buildExamFormDefaults,
  examFormSchema,
  toExamCreatePayload,
  toExamUpdatePayload,
} from "@/features/exams/examFormSchema";
import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Loader2 } from "lucide-react";
import { type JSX, useEffect } from "react";
import { useForm } from "react-hook-form";

/**
 * Props accepted by {@link ExamFormDialog}.
 */
export interface ExamFormDialogProps {
  /**
   * Controls modal visibility.
   */
  open: boolean;
  /**
   * Callback invoked to close the modal.
   */
  onClose: () => void;
  /**
   * Exam record to edit, or ``null`` when creating a new exam.
   */
  exam?: ExamRead | ExamListItem | null;
  /**
   * Optional callback invoked with the saved exam record after successful submission.
   */
  onSaved?: (saved: ExamRead) => void;
}

/**
 * Modal form dialog for creating or editing a study exam with React Hook Form + Zod validation.
 *
 * @param {ExamFormDialogProps} props - Modal visibility, optional exam to edit, and callbacks.
 * @returns {JSX.Element} Accessible dialog containing the validated exam configuration form.
 */
export function ExamFormDialog({
  open,
  onClose,
  exam = null,
  onSaved,
}: ExamFormDialogProps): JSX.Element {
  const isEditing = Boolean(exam);
  const queryClient = useQueryClient();

  const {
    register,
    handleSubmit,
    reset,
    watch,
    formState: { errors },
  } = useForm<ExamFormValues>({
    resolver: zodResolver(examFormSchema),
    defaultValues: buildExamFormDefaults(exam),
  });

  useEffect(() => {
    if (open) {
      reset(buildExamFormDefaults(exam));
    }
  }, [exam, open, reset]);

  const invalidateExams = async () => {
    await queryClient.invalidateQueries({
      predicate: (query) => {
        const first = query.queryKey[0];
        return (
          typeof first === "object" &&
          first !== null &&
          "_id" in first &&
          ((first as { _id?: unknown })._id === "listExams" ||
            (first as { _id?: unknown })._id === "getExam")
        );
      },
    });
  };

  const createMutation = useMutation({
    ...createExamMutation(),
    onSuccess: async (created) => {
      await invalidateExams();
      onSaved?.(created);
      onClose();
    },
  });

  const updateMutation = useMutation({
    ...updateExamMutation(),
    onSuccess: async (updated) => {
      await invalidateExams();
      onSaved?.(updated);
      onClose();
    },
  });

  const isPending = createMutation.isPending || updateMutation.isPending;
  const activeError = createMutation.error ?? updateMutation.error;
  const selectedFormat = watch("default_question_format");

  const onSubmit = (values: ExamFormValues) => {
    if (exam) {
      updateMutation.mutate({
        path: { exam_id: exam.id },
        body: toExamUpdatePayload(values),
      });
      return;
    }
    createMutation.mutate({
      body: toExamCreatePayload(values),
    });
  };

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title={isEditing ? "Editar exame" : "Novo exame"}
      description="Defina os metadados da prova, idioma de geração e regras padrão de pontuação."
    >
      <form onSubmit={handleSubmit(onSubmit)} className="space-y-4" noValidate>
        {activeError && (
          <div
            role="alert"
            className="rounded-lg border border-red-200 bg-red-50 px-3.5 py-2.5 text-sm text-red-800"
          >
            {formatApiErrorMessage(activeError)}
          </div>
        )}

        <div className="space-y-1.5">
          <Label htmlFor="exam-name">Nome do exame *</Label>
          <Input
            id="exam-name"
            placeholder="Ex.: Auditor Federal de Controle Externo — TCU"
            {...register("name")}
          />
          {errors.name && <p className="text-xs text-red-600">{errors.name.message}</p>}
        </div>

        <div className="space-y-1.5">
          <Label htmlFor="exam-description">Descrição</Label>
          <Textarea
            id="exam-description"
            placeholder="Objetivo, cargo, especialidade ou observações de estudo..."
            {...register("description")}
          />
          {errors.description && (
            <p className="text-xs text-red-600">{errors.description.message}</p>
          )}
        </div>

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <div className="space-y-1.5">
            <Label htmlFor="exam-institution">Instituição / Órgão</Label>
            <Input
              id="exam-institution"
              placeholder="Ex.: TCU, PF, AWS"
              {...register("institution")}
            />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="exam-board">Banca organizadora</Label>
            <Input id="exam-board" placeholder="Ex.: Cebraspe, FGV, FCC" {...register("board")} />
          </div>
        </div>

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <div className="space-y-1.5">
            <Label htmlFor="exam-year">Ano alvo</Label>
            <Input id="exam-year" type="number" placeholder="2026" {...register("target_year")} />
            {errors.target_year && (
              <p className="text-xs text-red-600">{errors.target_year.message}</p>
            )}
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="exam-language">Idioma das questões</Label>
            <Select id="exam-language" {...register("language")}>
              <option value="pt-BR">Português (pt-BR)</option>
              <option value="en-US">Inglês (en-US)</option>
              <option value="es-ES">Espanhol (es-ES)</option>
            </Select>
            {errors.language && <p className="text-xs text-red-600">{errors.language.message}</p>}
          </div>
        </div>

        <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-4 space-y-3">
          <p className="text-xs font-semibold uppercase tracking-wider text-slate-500">
            Regras padrão de pontuação
          </p>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div className="space-y-1.5">
              <Label htmlFor="exam-format">Formato padrão</Label>
              <Select id="exam-format" {...register("default_question_format")}>
                <option value="multiple_choice">Múltipla escolha</option>
                <option value="true_false">Certo / Errado</option>
              </Select>
            </div>

            {selectedFormat === "multiple_choice" ? (
              <div className="space-y-1.5">
                <Label htmlFor="exam-options-count">Número de alternativas</Label>
                <Select id="exam-options-count" {...register("options_count")}>
                  <option value="5">5 alternativas (A–E)</option>
                  <option value="4">4 alternativas (A–D)</option>
                </Select>
              </div>
            ) : (
              <div className="space-y-1.5">
                <Label htmlFor="exam-penalty">Penalidade por erro</Label>
                <Input
                  id="exam-penalty"
                  type="number"
                  step="0.25"
                  min="0"
                  max="2"
                  {...register("wrong_answer_penalty")}
                />
                {errors.wrong_answer_penalty && (
                  <p className="text-xs text-red-600">{errors.wrong_answer_penalty.message}</p>
                )}
              </div>
            )}
          </div>

          <label className="flex items-center gap-2 text-sm text-slate-700 cursor-pointer">
            <input
              type="checkbox"
              className="h-4 w-4 rounded border-slate-300 text-slate-900 focus:ring-slate-900"
              {...register("allow_blank")}
            />
            Permitir deixar questões em branco sem penalidade
          </label>
        </div>

        <div className="flex items-center justify-end gap-2.5 pt-2">
          <Button type="button" variant="outline" onClick={onClose} disabled={isPending}>
            Cancelar
          </Button>
          <Button type="submit" disabled={isPending}>
            {isPending && <Loader2 className="h-4 w-4 animate-spin" />}
            {isEditing ? "Salvar alterações" : "Criar exame"}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
