import { formatApiErrorMessage } from "@/api/client";
import { deleteExamMutation } from "@/api/generated/@tanstack/react-query.gen";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Loader2 } from "lucide-react";
import type { JSX } from "react";

/**
 * Props accepted by {@link DeleteExamDialog}.
 */
export interface DeleteExamDialogProps {
  /**
   * Controls modal visibility.
   */
  open: boolean;
  /**
   * Target exam UUID to delete, or ``null`` when idle.
   */
  examId: string | null;
  /**
   * Display name of the exam shown inside the confirmation warning.
   */
  examName: string;
  /**
   * Callback invoked to close the modal.
   */
  onClose: () => void;
  /**
   * Optional callback invoked after the exam has been deleted.
   */
  onDeleted?: () => void;
}

/**
 * Confirmation modal warning about permanent cascade deletion of an exam and all dependent data.
 *
 * @param {DeleteExamDialogProps} props - Target exam metadata and lifecycle callbacks.
 * @returns {JSX.Element} Accessible confirmation dialog triggering ``DELETE /api/v1/exams/{id}``.
 */
export function DeleteExamDialog({
  open,
  examId,
  examName,
  onClose,
  onDeleted,
}: DeleteExamDialogProps): JSX.Element {
  const queryClient = useQueryClient();

  const mutation = useMutation({
    ...deleteExamMutation(),
    onSuccess: async () => {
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
      onDeleted?.();
      onClose();
    },
  });

  return (
    <Dialog
      open={open && Boolean(examId)}
      onClose={onClose}
      title="Excluir exame"
      description="Esta ação é irreversível e remove todos os dados vinculados a este exame."
    >
      <div className="space-y-4">
        <div className="flex items-start gap-3 rounded-xl border border-red-200 bg-red-50 p-3.5 text-sm text-red-900">
          <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-red-600" />
          <div>
            <p className="font-semibold">Deseja realmente excluir &ldquo;{examName}&rdquo;?</p>
            <p className="mt-1 text-xs text-red-800">
              Serão removidos a árvore da ementa, documentos, chunks, vetores no Qdrant, provas
              antigas e o histórico de simulados deste exame.
            </p>
          </div>
        </div>

        {mutation.isError && (
          <p role="alert" className="text-sm text-red-700">
            {formatApiErrorMessage(mutation.error)}
          </p>
        )}

        <div className="flex items-center justify-end gap-2.5">
          <Button type="button" variant="outline" onClick={onClose} disabled={mutation.isPending}>
            Cancelar
          </Button>
          <Button
            type="button"
            variant="destructive"
            disabled={mutation.isPending || !examId}
            onClick={() => {
              if (examId) {
                mutation.mutate({ path: { exam_id: examId } });
              }
            }}
          >
            {mutation.isPending && <Loader2 className="h-4 w-4 animate-spin" />}
            Confirmar exclusão
          </Button>
        </div>
      </div>
    </Dialog>
  );
}
