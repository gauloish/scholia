import { formatApiErrorMessage, toApiProblemError } from "@/api/client";
import {
  getSyllabusTreeOptions,
  uploadDocumentMutation,
} from "@/api/generated/@tanstack/react-query.gen";
import type { DocType } from "@/api/generated/types.gen";
import { useJobProgress } from "@/components/shared/JobProgressContext";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input, Label, Select, Textarea } from "@/components/ui/form-controls";
import { flattenSyllabusTree } from "@/features/syllabus/syllabusTreeUtils";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, FileUp, Loader2 } from "lucide-react";
import { type FormEvent, type JSX, useMemo, useState } from "react";

/**
 * Props accepted by {@link DocumentUploadDialog}.
 */
export interface DocumentUploadDialogProps {
  open: boolean;
  examId: string;
  /**
   * Default document class selected when opening the modal.
   */
  defaultDocType?: DocType;
  /**
   * Callback invoked when a ``409 duplicate_document_in_exam`` points to an existing document.
   */
  onHighlightExisting?: (documentId: string) => void;
  onClose: () => void;
}

/**
 * Multipart document upload modal supporting ``bibliography``, ``past_exam`` (with separate
 * answer key file or pasted text), and ``syllabus``, including actionable ``409`` deduplication UX.
 *
 * @param {DocumentUploadDialogProps} props - Modal state, exam UUID, and callbacks.
 * @returns {JSX.Element} Accessible multipart upload dialog.
 */
export function DocumentUploadDialog({
  open,
  examId,
  defaultDocType = "bibliography",
  onHighlightExisting,
  onClose,
}: DocumentUploadDialogProps): JSX.Element {
  const { trackJob } = useJobProgress();
  const queryClient = useQueryClient();

  const [docType, setDocType] = useState<DocType>(defaultDocType);
  const [file, setFile] = useState<File | null>(null);
  const [workTitle, setWorkTitle] = useState("");
  const [author, setAuthor] = useState("");
  const [board, setBoard] = useState("");
  const [examYear, setExamYear] = useState("");
  const [pageStart, setPageStart] = useState("");
  const [pageEnd, setPageEnd] = useState("");
  const [answerKeyFile, setAnswerKeyFile] = useState<File | null>(null);
  const [answerKeyText, setAnswerKeyText] = useState("");
  const [selectedTopicIds, setSelectedTopicIds] = useState<string[]>([]);
  const [allowVlm, setAllowVlm] = useState(true);
  const [validationError, setValidationError] = useState<string | null>(null);

  const syllabusQuery = useQuery({
    ...getSyllabusTreeOptions({ path: { exam_id: examId } }),
    enabled: open && Boolean(examId),
  });
  const flatTopics = useMemo(
    () => flattenSyllabusTree(syllabusQuery.data ?? []),
    [syllabusQuery.data],
  );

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
              (first as { _id?: unknown })._id === "listJobs" ||
              (first as { _id?: unknown })._id === "getExam")
          );
        },
      });
      setFile(null);
      setWorkTitle("");
      setAuthor("");
      setBoard("");
      setExamYear("");
      setPageStart("");
      setPageEnd("");
      setAnswerKeyFile(null);
      setAnswerKeyText("");
      setSelectedTopicIds([]);
      setValidationError(null);
      onClose();
      trackJob(response.job.id);
    },
  });

  const toggleTopic = (topicId: string) => {
    setSelectedTopicIds((prev) =>
      prev.includes(topicId) ? prev.filter((id) => id !== topicId) : [...prev, topicId],
    );
  };

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setValidationError(null);

    if (!file) {
      setValidationError("Selecione um arquivo principal (PDF, Markdown ou TXT).");
      return;
    }

    const startNum = pageStart.trim() ? Number(pageStart.trim()) : undefined;
    const endNum = pageEnd.trim() ? Number(pageEnd.trim()) : undefined;
    if (startNum !== undefined && endNum !== undefined && startNum > endNum) {
      setValidationError("A página inicial não pode ser maior que a página final.");
      return;
    }

    const yearNum = examYear.trim() ? Number(examYear.trim()) : undefined;
    if (yearNum !== undefined && (!Number.isInteger(yearNum) || yearNum < 1990 || yearNum > 2100)) {
      setValidationError("Informe um ano válido entre 1990 e 2100.");
      return;
    }

    mutation.mutate({
      path: { exam_id: examId },
      body: {
        file,
        doc_type: docType,
        allow_vlm_fallback: allowVlm,
        ...(workTitle.trim() ? { work_title: workTitle.trim() } : {}),
        ...(author.trim() ? { author: author.trim() } : {}),
        ...(board.trim() ? { board: board.trim() } : {}),
        ...(yearNum !== undefined ? { exam_year: yearNum } : {}),
        ...(startNum !== undefined ? { page_range_start: startNum } : {}),
        ...(endNum !== undefined ? { page_range_end: endNum } : {}),
        ...(selectedTopicIds.length > 0 ? { topic_ids: selectedTopicIds } : {}),
        ...(docType === "past_exam" && answerKeyFile ? { answer_key_file: answerKeyFile } : {}),
        ...(docType === "past_exam" && answerKeyText.trim()
          ? { answer_key_text: answerKeyText.trim() }
          : {}),
      },
    });
  };

  const problem = mutation.error ? toApiProblemError(mutation.error) : null;
  const duplicateDocId =
    problem?.errorCode === "duplicate_document_in_exam" &&
    typeof problem.meta.existing_document_id === "string"
      ? problem.meta.existing_document_id
      : null;

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title="Enviar documento"
      description="Faça upload de bibliografia de referência, prova antiga (com gabarito) ou edital."
      className="max-w-xl"
    >
      <form onSubmit={handleSubmit} className="space-y-4" noValidate>
        {(validationError || problem) && (
          <div
            role="alert"
            className="flex items-start gap-2.5 rounded-lg border border-red-200 bg-red-50 px-3.5 py-2.5 text-sm text-red-800"
          >
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
            <div className="space-y-1">
              <p>{validationError ?? formatApiErrorMessage(mutation.error)}</p>
              {duplicateDocId && (
                <button
                  type="button"
                  onClick={() => {
                    onHighlightExisting?.(duplicateDocId);
                    onClose();
                  }}
                  className="text-xs font-semibold text-red-900 underline underline-offset-2 cursor-pointer"
                >
                  Destacar documento existente ({duplicateDocId.slice(0, 8)}…)
                </button>
              )}
            </div>
          </div>
        )}

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <div className="space-y-1.5">
            <Label htmlFor="doc-type">Tipo de documento *</Label>
            <Select
              id="doc-type"
              value={docType}
              onChange={(event) => setDocType(event.target.value as DocType)}
            >
              <option value="bibliography">Bibliografia (Livros / Apostilas / Leis)</option>
              <option value="past_exam">Prova Antiga (Questões + Gabarito)</option>
              <option value="syllabus">Edital (Conteúdo Programático)</option>
            </Select>
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="doc-file">Arquivo principal *</Label>
            <Input
              id="doc-file"
              type="file"
              accept=".pdf,.md,.txt,application/pdf,text/markdown,text/plain"
              onChange={(event) => setFile(event.target.files?.[0] ?? null)}
            />
          </div>
        </div>

        {docType === "bibliography" && (
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div className="space-y-1.5">
              <Label htmlFor="doc-work-title">Título da obra (para escólios)</Label>
              <Input
                id="doc-work-title"
                placeholder="Ex.: Direito Administrativo"
                value={workTitle}
                onChange={(event) => setWorkTitle(event.target.value)}
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="doc-author">Autor(a)</Label>
              <Input
                id="doc-author"
                placeholder="Ex.: Maria Sylvia Di Pietro"
                value={author}
                onChange={(event) => setAuthor(event.target.value)}
              />
            </div>
          </div>
        )}

        {docType === "past_exam" && (
          <div className="space-y-3 rounded-xl border border-slate-200 bg-slate-50/70 p-4">
            <p className="text-xs font-semibold uppercase tracking-wider text-slate-500">
              Metadados da prova e gabarito oficial
            </p>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div className="space-y-1.5">
                <Label htmlFor="doc-board">Banca</Label>
                <Input
                  id="doc-board"
                  placeholder="Ex.: Cebraspe, FGV"
                  value={board}
                  onChange={(event) => setBoard(event.target.value)}
                />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="doc-year">Ano da prova</Label>
                <Input
                  id="doc-year"
                  type="number"
                  min={1990}
                  max={2100}
                  placeholder="2024"
                  value={examYear}
                  onChange={(event) => setExamYear(event.target.value)}
                />
              </div>
            </div>

            <div className="space-y-1.5">
              <Label htmlFor="doc-answer-key-file">Arquivo de gabarito separado (opcional)</Label>
              <Input
                id="doc-answer-key-file"
                type="file"
                accept=".pdf,.csv,.txt,.md"
                onChange={(event) => setAnswerKeyFile(event.target.files?.[0] ?? null)}
              />
            </div>

            <div className="space-y-1.5">
              <Label htmlFor="doc-answer-key-text">Ou cole o gabarito em texto (opcional)</Label>
              <Textarea
                id="doc-answer-key-text"
                placeholder="Ex.: 1-A, 2-C, 3-E ou 1: C, 2: E..."
                value={answerKeyText}
                onChange={(event) => setAnswerKeyText(event.target.value)}
              />
            </div>
          </div>
        )}

        <div className="grid grid-cols-2 gap-3">
          <div className="space-y-1.5">
            <Label htmlFor="doc-page-start">Página inicial (opcional)</Label>
            <Input
              id="doc-page-start"
              type="number"
              min={1}
              placeholder="1"
              value={pageStart}
              onChange={(event) => setPageStart(event.target.value)}
            />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="doc-page-end">Página final (opcional)</Label>
            <Input
              id="doc-page-end"
              type="number"
              min={1}
              placeholder="Opcional"
              value={pageEnd}
              onChange={(event) => setPageEnd(event.target.value)}
            />
          </div>
        </div>

        {docType !== "syllabus" && flatTopics.length > 0 && (
          <div className="space-y-1.5">
            <p className="text-sm font-medium text-slate-800">
              Vincular a tópicos da ementa (opcional — caso vazio, auto-mapeia via embeddings)
            </p>
            <div className="max-h-36 space-y-1 overflow-y-auto rounded-lg border border-slate-200 p-2.5">
              {flatTopics.map((topic) => (
                <label
                  key={topic.id}
                  className="flex items-center gap-2 text-xs text-slate-700 cursor-pointer"
                >
                  <input
                    type="checkbox"
                    checked={selectedTopicIds.includes(topic.id)}
                    onChange={() => toggleTopic(topic.id)}
                    className="h-3.5 w-3.5 rounded border-slate-300"
                  />
                  <span>{topic.pathLabel}</span>
                </label>
              ))}
            </div>
          </div>
        )}

        <label className="flex items-center gap-2 text-sm text-slate-700 cursor-pointer">
          <input
            type="checkbox"
            checked={allowVlm}
            onChange={(event) => setAllowVlm(event.target.checked)}
            className="h-4 w-4 rounded border-slate-300 text-slate-900"
          />
          Permitir fallback multimodal (VLM) em páginas escaneadas/tabelas complexas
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
            Enviar documento
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
