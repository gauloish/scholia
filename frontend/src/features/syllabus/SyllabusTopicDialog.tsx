import { formatApiErrorMessage } from "@/api/client";
import {
  createSyllabusTopicMutation,
  updateSyllabusTopicMutation,
} from "@/api/generated/@tanstack/react-query.gen";
import type { SyllabusTopicNode } from "@/api/generated/types.gen";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input, Label, Select, Textarea } from "@/components/ui/form-controls";
import {
  type FlattenedSyllabusTopic,
  collectSubtreeIds,
} from "@/features/syllabus/syllabusTreeUtils";
import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Loader2 } from "lucide-react";
import { type JSX, useEffect, useMemo } from "react";
import { useForm } from "react-hook-form";
import { z } from "zod";

const syllabusTopicSchema = z.object({
  code: z.string().trim().max(40, "Código deve ter no máximo 40 caracteres.").optional(),
  title: z
    .string()
    .trim()
    .min(1, "Informe o título do tópico.")
    .max(300, "O título deve ter no máximo 300 caracteres."),
  description: z.string().trim().max(2000, "Descrição muito longa.").optional(),
  parent_id: z.string(),
});

type SyllabusTopicFormValues = z.infer<typeof syllabusTopicSchema>;

/**
 * Props accepted by {@link SyllabusTopicDialog}.
 */
export interface SyllabusTopicDialogProps {
  open: boolean;
  examId: string;
  /**
   * Existing topic node when editing, or ``null`` when creating a new node.
   */
  topic: SyllabusTopicNode | null;
  /**
   * Pre-selected parent UUID when adding a child subtopic (``null`` for root).
   */
  defaultParentId: string | null;
  /**
   * Flattened list of all syllabus topics in the exam for the parent selector.
   */
  flatTopics: readonly FlattenedSyllabusTopic[];
  onClose: () => void;
}

/**
 * Modal form dialog for creating or editing a syllabus topic node, including safe parent movement.
 *
 * Excludes the edited node and its descendants (as well as depth-6 leaves) from the parent
 * dropdown so cyclic moves and depth-limit violations are prevented client-side.
 *
 * @param {SyllabusTopicDialogProps} props - Modal state, target topic, and flat topic options.
 * @returns {JSX.Element} Accessible syllabus topic CRUD dialog.
 */
export function SyllabusTopicDialog({
  open,
  examId,
  topic,
  defaultParentId,
  flatTopics,
  onClose,
}: SyllabusTopicDialogProps): JSX.Element {
  const isEditing = Boolean(topic);
  const queryClient = useQueryClient();

  const excludedParentIds = useMemo(() => {
    if (!topic) {
      return new Set<string>();
    }
    return collectSubtreeIds(topic);
  }, [topic]);

  const eligibleParents = useMemo(
    () => flatTopics.filter((item) => item.depth < 6 && !excludedParentIds.has(item.id)),
    [excludedParentIds, flatTopics],
  );

  const {
    register,
    handleSubmit,
    reset,
    formState: { errors },
  } = useForm<SyllabusTopicFormValues>({
    resolver: zodResolver(syllabusTopicSchema),
    defaultValues: {
      code: topic?.code ?? "",
      title: topic?.title ?? "",
      description: topic?.description ?? "",
      parent_id: topic ? (topic.parent_id ?? "") : (defaultParentId ?? ""),
    },
  });

  useEffect(() => {
    if (open) {
      reset({
        code: topic?.code ?? "",
        title: topic?.title ?? "",
        description: topic?.description ?? "",
        parent_id: topic ? (topic.parent_id ?? "") : (defaultParentId ?? ""),
      });
    }
  }, [defaultParentId, open, reset, topic]);

  const invalidateSyllabus = async () => {
    await queryClient.invalidateQueries({
      predicate: (query) => {
        const first = query.queryKey[0];
        return (
          typeof first === "object" &&
          first !== null &&
          "_id" in first &&
          ((first as { _id?: unknown })._id === "getSyllabusTree" ||
            (first as { _id?: unknown })._id === "getExam" ||
            (first as { _id?: unknown })._id === "listExams")
        );
      },
    });
  };

  const createMutation = useMutation({
    ...createSyllabusTopicMutation(),
    onSuccess: async () => {
      await invalidateSyllabus();
      onClose();
    },
  });

  const updateMutation = useMutation({
    ...updateSyllabusTopicMutation(),
    onSuccess: async () => {
      await invalidateSyllabus();
      onClose();
    },
  });

  const isPending = createMutation.isPending || updateMutation.isPending;
  const activeError = createMutation.error ?? updateMutation.error;

  const onSubmit = (values: SyllabusTopicFormValues) => {
    const parentId = values.parent_id.trim() ? values.parent_id.trim() : null;
    const code = values.code?.trim() ? values.code.trim() : null;
    const description = values.description?.trim() ? values.description.trim() : null;

    if (topic) {
      updateMutation.mutate({
        path: { exam_id: examId, topic_id: topic.id },
        body: {
          code,
          title: values.title.trim(),
          description,
          parent_id: parentId,
        },
      });
      return;
    }

    createMutation.mutate({
      path: { exam_id: examId },
      body: {
        code,
        title: values.title.trim(),
        description,
        parent_id: parentId,
      },
    });
  };

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title={isEditing ? "Editar tópico da ementa" : "Novo tópico da ementa"}
      description="Estruture disciplinas e subtópicos hierárquicos (até 6 níveis de profundidade)."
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

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          <div className="space-y-1.5">
            <Label htmlFor="topic-code">Código</Label>
            <Input id="topic-code" placeholder="Ex.: 1.2" {...register("code")} />
            {errors.code && <p className="text-xs text-red-600">{errors.code.message}</p>}
          </div>
          <div className="space-y-1.5 sm:col-span-2">
            <Label htmlFor="topic-title">Título *</Label>
            <Input
              id="topic-title"
              placeholder="Ex.: Responsabilidade Civil do Estado"
              {...register("title")}
            />
            {errors.title && <p className="text-xs text-red-600">{errors.title.message}</p>}
          </div>
        </div>

        <div className="space-y-1.5">
          <Label htmlFor="topic-parent">Tópico pai</Label>
          <Select id="topic-parent" {...register("parent_id")}>
            <option value="">Nenhum (disciplina raiz)</option>
            {eligibleParents.map((item) => (
              <option key={item.id} value={item.id}>
                {"— ".repeat(item.depth)}
                {item.code ? `${item.code} ${item.title}` : item.title}
              </option>
            ))}
          </Select>
        </div>

        <div className="space-y-1.5">
          <Label htmlFor="topic-description">Descrição / Detalhamento</Label>
          <Textarea
            id="topic-description"
            placeholder="Subitens, dispositivos legais ou observações do edital..."
            {...register("description")}
          />
          {errors.description && (
            <p className="text-xs text-red-600">{errors.description.message}</p>
          )}
        </div>

        <div className="flex items-center justify-end gap-2.5 pt-2">
          <Button type="button" variant="outline" onClick={onClose} disabled={isPending}>
            Cancelar
          </Button>
          <Button type="submit" disabled={isPending}>
            {isPending && <Loader2 className="h-4 w-4 animate-spin" />}
            {isEditing ? "Salvar tópico" : "Criar tópico"}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
