import { formatApiErrorMessage, toApiProblemError } from "@/api/client";
import { uploadDocumentMutation } from "@/api/generated/@tanstack/react-query.gen";
import { useJobProgress } from "@/components/shared/JobProgressContext";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input, Label } from "@/components/ui/form-controls";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { FileUp, Loader2 } from "lucide-react";
import { type FormEvent, type JSX, useState } from "react";
import { Link } from "react-router";

/**
 * Props accepted by {@link SyllabusImportDialog}.
 */
export interface SyllabusImportDialogProps {
  open: boolean;
  examId: string;
  onClose: () => void;
}

/**
 * Modal dialog to upload a syllabus document (PDF/MD/TXT) with optional ``page_range`` bounds
 * and enqueue an asynchronous ``ingest_syllabus`` extraction job.
 *
 * @param {SyllabusImportDialogProps} props - Modal visibility, target exam UUID, and close handler.
 * @returns {JSX.Element} Accessible syllabus import dialog.
 */
export function SyllabusImportDialog({
  open,
  examId,
  onClose,
}: SyllabusImportDialogProps): JSX.Element {
  const { trackJob } = useJobProgress();
  const queryClient = useQueryClient();

  const [file, setFile] = useState<File | null>(null);
  const [pageStart, setPageStart] = useState("");
  const [pageEnd, setPageEnd] = useState("");
  const [allowVlm, setAllowVlm] = useState(true);
  const [validationError, setValidationError] = useState<string | null>(null);

  const mutation = useMutation({
    ...uploadDocumentMutation(),
    onSuccess: async (response) => {
      await queryClient.invalidateQueries({
        predicate: (query) => {
          const first = query.queryKey[0];
          return (
            typeof first === "object" &&
            first !== null &&
            "_id" in first &&
            ((first as { _id?: unknown })._id === "listDocuments" ||
              (first as { _id?: unknown })._id === "listJobs")
          );
        },
      });
      setFile(null);
      setPageStart("");
      setPageEnd("");
      setValidationError(null);
      onClose();
      trackJob(response.job.id);
    },
  });

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setValidationError(null);

    if (!file) {
      setValidationError("Selecione o arquivo do edital (PDF, Markdown ou TXT).");
      return;
    }

    const startNum = pageStart.trim() ? Number(pageStart.trim()) : undefined;
    const endNum = pageEnd.trim() ? Number(pageEnd.trim()) : undefined;
    if (startNum !== undefined && (!Number.isInteger(startNum) || startNum < 1)) {
      setValidationError("A página inicial deve ser um número inteiro maior ou igual a 1.");
      return;
    }
    if (endNum !== undefined && (!Number.isInteger(endNum) || endNum < 1)) {
      setValidationError("A página final deve ser um número inteiro maior ou igual a 1.");
      return;
    }
    if (startNum !== undefined && endNum !== undefined && startNum > endNum) {
      setValidationError("A página inicial não pode ser maior que a página final.");
      return;
    }

    mutation.mutate({
      path: { exam_id: examId },
      body: {
        file,
        doc_type: "syllabus",
        allow_vlm_fallback: allowVlm,
        ...(startNum !== undefined ? { page_range_start: startNum } : {}),
        ...(endNum !== undefined ? { page_range_end: endNum } : {}),
      },
    });
  };

  const problem = mutation.error ? toApiProblemError(mutation.error) : null;

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title="Importar edital (ementa)"
      description="Envie o PDF/MD/TXT do edital e delimite opcionalmente o intervalo de páginas do conteúdo programático."
    >
      <form onSubmit={handleSubmit} className="space-y-4" noValidate>
        {(validationError || problem) && (
          <div
            role="alert"
            className="rounded-lg border border-red-200 bg-red-50 px-3.5 py-2.5 text-sm text-red-800"
          >
            <p>{validationError ?? formatApiErrorMessage(mutation.error)}</p>
            {problem?.errorCode === "duplicate_document_in_exam" && (
              <Link
                to={`/exams/${examId}/documents`}
                onClick={onClose}
                className="mt-1 inline-block text-xs font-semibold underline"
              >
                Ver documento já cadastrado no acervo
              </Link>
            )}
          </div>
        )}

        <div className="space-y-1.5">
          <Label htmlFor="syllabus-file">Arquivo do edital *</Label>
          <Input
            id="syllabus-file"
            type="file"
            accept=".pdf,.md,.txt,application/pdf,text/markdown,text/plain"
            onChange={(event) => setFile(event.target.files?.[0] ?? null)}
          />
          <p className="text-xs text-slate-500">Formatos aceitos: PDF, Markdown (.md) ou TXT.</p>
        </div>

        <div className="grid grid-cols-2 gap-3">
          <div className="space-y-1.5">
            <Label htmlFor="syllabus-page-start">Página inicial (opcional)</Label>
            <Input
              id="syllabus-page-start"
              type="number"
              min={1}
              placeholder="Ex.: 14"
              value={pageStart}
              onChange={(event) => setPageStart(event.target.value)}
            />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="syllabus-page-end">Página final (opcional)</Label>
            <Input
              id="syllabus-page-end"
              type="number"
              min={1}
              placeholder="Ex.: 22"
              value={pageEnd}
              onChange={(event) => setPageEnd(event.target.value)}
            />
          </div>
        </div>

        <label className="flex items-center gap-2 text-sm text-slate-700 cursor-pointer">
          <input
            type="checkbox"
            checked={allowVlm}
            onChange={(event) => setAllowVlm(event.target.checked)}
            className="h-4 w-4 rounded border-slate-300 text-slate-900"
          />
          Permitir fallback multimodal (VLM) em páginas escaneadas
        </label>

        <div className="flex items-center justify-end gap-2.5 pt-2">
          <Button type="button" variant="outline" onClick={onClose} disabled={mutation.isPending}>
            Cancelar
          </Button>
          <Button type="submit" disabled={mutation.isPending}>
            {mutation.isPending ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : (
              <FileUp className="h-4 w-4" />
            )}
            Enviar e extrair ementa
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
