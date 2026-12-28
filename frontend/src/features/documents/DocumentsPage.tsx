import { formatApiErrorMessage } from "@/api/client";
import {
  deleteDocumentMutation,
  getSyllabusTreeOptions,
  listDocumentsOptions,
  reprocessDocumentMutation,
} from "@/api/generated/@tanstack/react-query.gen";
import type { DocType, DocumentRead, DocumentStatus } from "@/api/generated/types.gen";
import { useJobProgress } from "@/components/shared/JobProgressContext";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Select } from "@/components/ui/form-controls";
import { DocumentChunksDialog } from "@/features/documents/DocumentChunksDialog";
import { DocumentUploadDialog } from "@/features/documents/DocumentUploadDialog";
import { flattenSyllabusTree } from "@/features/syllabus/syllabusTreeUtils";
import { cn } from "@/lib/utils";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BookOpenCheck, FileText, FileUp, Layers, RefreshCw, Trash2 } from "lucide-react";
import { type JSX, useMemo, useState } from "react";
import { useParams } from "react-router";

const DOC_TYPE_LABELS: Record<DocType, string> = {
  syllabus: "Edital",
  bibliography: "Bibliografia",
  past_exam: "Prova Antiga",
};

const DOC_STATUS_META: Record<
  DocumentStatus,
  { label: string; variant: "secondary" | "warning" | "success" | "destructive" }
> = {
  pending: { label: "Na fila", variant: "secondary" },
  processing: { label: "Processando", variant: "warning" },
  ready: { label: "Pronto", variant: "success" },
  failed: { label: "Falhou", variant: "destructive" },
};

function formatFileSize(bytes: number): string {
  if (bytes < 1024) {
    return `${bytes} B`;
  }
  if (bytes < 1024 * 1024) {
    return `${(bytes / 1024).toFixed(1)} KB`;
  }
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

/**
 * Documents hub route (``/exams/:examId/documents``) for managing syllabus PDFs, reference
 * bibliography, and past exams with multipart uploads, status filtering, chunk inspection,
 * reprocessing, and deletion.
 *
 * @returns {JSX.Element} Documents hub page.
 */
export function DocumentsPage(): JSX.Element {
  const { examId = "" } = useParams<{ examId: string }>();
  const { trackJob } = useJobProgress();
  const queryClient = useQueryClient();

  const [typeFilter, setTypeFilter] = useState<DocType | "">("");
  const [statusFilter, setStatusFilter] = useState<DocumentStatus | "">("");
  const [uploadOpen, setUploadOpen] = useState(false);
  const [inspectingDoc, setInspectingDoc] = useState<DocumentRead | null>(null);
  const [highlightedDocId, setHighlightedDocId] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const docsQuery = useQuery({
    ...listDocumentsOptions({
      path: { exam_id: examId },
      query: {
        page: 1,
        page_size: 50,
        ...(typeFilter ? { doc_type: typeFilter } : {}),
        ...(statusFilter ? { status: statusFilter } : {}),
      },
    }),
    enabled: Boolean(examId),
  });

  const syllabusQuery = useQuery({
    ...getSyllabusTreeOptions({ path: { exam_id: examId } }),
    enabled: Boolean(examId),
  });

  const topicLabelsById = useMemo(() => {
    const map = new Map<string, string>();
    for (const item of flattenSyllabusTree(syllabusQuery.data ?? [])) {
      map.set(item.id, item.code ? `${item.code} ${item.title}` : item.title);
    }
    return map;
  }, [syllabusQuery.data]);

  const invalidateDocs = async () => {
    await queryClient.invalidateQueries({
      predicate: (query) => {
        const first = query.queryKey[0];
        return (
          typeof first === "object" &&
          first !== null &&
          "_id" in first &&
          ((first as { _id?: unknown })._id === "listDocuments" ||
            (first as { _id?: unknown })._id === "getSyllabusTree" ||
            (first as { _id?: unknown })._id === "getExam")
        );
      },
    });
  };

  const reprocessMutation = useMutation({
    ...reprocessDocumentMutation(),
    onSuccess: async (res) => {
      setActionError(null);
      await invalidateDocs();
      trackJob(res.job.id);
    },
    onError: (err) => setActionError(formatApiErrorMessage(err)),
  });

  const deleteMutation = useMutation({
    ...deleteDocumentMutation(),
    onSuccess: async () => {
      setActionError(null);
      await invalidateDocs();
    },
    onError: (err) => setActionError(formatApiErrorMessage(err)),
  });

  const documents = docsQuery.data?.items ?? [];

  return (
    <div className="space-y-6">
      <div className="flex flex-col justify-between gap-4 sm:flex-row sm:items-end">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-900">Acervo de Documentos</h1>
          <p className="mt-1 text-sm text-slate-600">
            Gerencie bibliografia indexada, provas antigas com gabarito e editais do exame.
          </p>
        </div>

        <Button type="button" onClick={() => setUploadOpen(true)}>
          <FileUp className="h-4 w-4" />
          Enviar documento
        </Button>
      </div>

      <div className="flex flex-wrap items-center gap-3">
        <Select
          aria-label="Filtrar por tipo de documento"
          className="w-48"
          value={typeFilter}
          onChange={(event) => setTypeFilter(event.target.value as DocType | "")}
        >
          <option value="">Todos os tipos</option>
          <option value="bibliography">Bibliografia</option>
          <option value="past_exam">Provas Antigas</option>
          <option value="syllabus">Editais</option>
        </Select>

        <Select
          aria-label="Filtrar por status"
          className="w-44"
          value={statusFilter}
          onChange={(event) => setStatusFilter(event.target.value as DocumentStatus | "")}
        >
          <option value="">Todos os status</option>
          <option value="ready">Pronto</option>
          <option value="processing">Processando</option>
          <option value="pending">Na fila</option>
          <option value="failed">Falhou</option>
        </Select>
      </div>

      {actionError && (
        <div
          role="alert"
          className="rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800"
        >
          {actionError}
        </div>
      )}

      {docsQuery.isLoading && (
        <div className="space-y-3">
          {[1, 2, 3].map((idx) => (
            <div
              key={idx}
              className="h-20 animate-pulse rounded-xl border border-slate-200 bg-white"
            />
          ))}
        </div>
      )}

      {docsQuery.isError && (
        <Card className="border-red-200 bg-red-50/60">
          <CardContent className="p-5 text-sm text-red-800" role="alert">
            {formatApiErrorMessage(docsQuery.error)}
          </CardContent>
        </Card>
      )}

      {!docsQuery.isLoading && !docsQuery.isError && documents.length === 0 && (
        <Card className="border-dashed border-slate-300">
          <CardContent className="flex flex-col items-center justify-center py-14 text-center">
            <div className="flex h-12 w-12 items-center justify-center rounded-2xl bg-slate-100 text-slate-700">
              <FileText className="h-6 w-6" />
            </div>
            <h2 className="mt-4 text-base font-semibold text-slate-900">
              Nenhum documento encontrado
            </h2>
            <p className="mt-1 max-w-md text-sm text-slate-600">
              Envie livros, apostilas ou provas antigas em PDF/Markdown para habilitar a geração de
              simulados com escólios verificáveis.
            </p>
            <Button type="button" className="mt-5" onClick={() => setUploadOpen(true)}>
              <FileUp className="h-4 w-4" />
              Enviar primeiro documento
            </Button>
          </CardContent>
        </Card>
      )}

      {documents.length > 0 && (
        <div className="space-y-3">
          {documents.map((doc) => {
            const statusMeta = DOC_STATUS_META[doc.status];
            const isHighlighted = highlightedDocId === doc.id;
            return (
              <Card
                key={doc.id}
                className={cn(
                  "transition-colors",
                  isHighlighted && "border-amber-400 bg-amber-50/40 ring-2 ring-amber-200",
                )}
              >
                <CardContent className="flex flex-col justify-between gap-4 p-4 sm:flex-row sm:items-center">
                  <div className="min-w-0 space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="truncate text-sm font-semibold text-slate-900">
                        {doc.work_title ?? doc.original_filename}
                      </span>
                      <Badge variant="outline">{DOC_TYPE_LABELS[doc.doc_type]}</Badge>
                      <Badge variant={statusMeta.variant}>{statusMeta.label}</Badge>
                      {doc.doc_type === "past_exam" && doc.has_answer_key && (
                        <Badge variant="success">
                          <BookOpenCheck className="h-3 w-3" />
                          Com gabarito
                        </Badge>
                      )}
                    </div>

                    <p className="text-xs text-slate-500">
                      {[
                        doc.original_filename,
                        doc.author,
                        doc.board,
                        doc.exam_year,
                        formatFileSize(doc.size_bytes),
                        doc.total_pages ? `${doc.total_pages} págs.` : null,
                        doc.vlm_pages_used > 0 ? `${doc.vlm_pages_used} VLM` : null,
                      ]
                        .filter(Boolean)
                        .join(" · ")}
                    </p>

                    {doc.error_message && (
                      <p className="text-xs font-medium text-red-700">{doc.error_message}</p>
                    )}
                  </div>

                  <div className="flex shrink-0 flex-wrap items-center gap-2">
                    {doc.doc_type === "bibliography" && doc.status === "ready" && (
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        onClick={() => setInspectingDoc(doc)}
                      >
                        <Layers className="h-3.5 w-3.5" />
                        Ver chunks
                      </Button>
                    )}
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      disabled={reprocessMutation.isPending}
                      onClick={() =>
                        reprocessMutation.mutate({
                          path: { exam_id: examId, document_id: doc.id },
                        })
                      }
                    >
                      <RefreshCw className="h-3.5 w-3.5" />
                      Reprocessar
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      aria-label={`Excluir ${doc.work_title ?? doc.original_filename}`}
                      className="text-red-600 hover:bg-red-50 hover:text-red-700"
                      disabled={deleteMutation.isPending}
                      onClick={() =>
                        deleteMutation.mutate({
                          path: { exam_id: examId, document_id: doc.id },
                        })
                      }
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                      Excluir
                    </Button>
                  </div>
                </CardContent>
              </Card>
            );
          })}
        </div>
      )}

      <DocumentUploadDialog
        open={uploadOpen}
        examId={examId}
        onHighlightExisting={(existingId) => setHighlightedDocId(existingId)}
        onClose={() => setUploadOpen(false)}
      />

      <DocumentChunksDialog
        open={Boolean(inspectingDoc)}
        examId={examId}
        document={inspectingDoc}
        topicLabelsById={topicLabelsById}
        onClose={() => setInspectingDoc(null)}
      />
    </div>
  );
}
