import { formatApiErrorMessage } from "@/api/client";
import { listDocumentChunksOptions } from "@/api/generated/@tanstack/react-query.gen";
import type { DocumentRead } from "@/api/generated/types.gen";
import { MarkdownMathRenderer } from "@/components/shared/MarkdownMathRenderer";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { useQuery } from "@tanstack/react-query";
import { type JSX, useEffect, useState } from "react";

/**
 * Props accepted by {@link DocumentChunksDialog}.
 */
export interface DocumentChunksDialogProps {
  open: boolean;
  examId: string;
  document: DocumentRead | null;
  topicLabelsById: ReadonlyMap<string, string>;
  onClose: () => void;
}

/**
 * Modal inspecting paginated bibliographic chunks persisted for a source document,
 * including chapter/section/page scholia metadata and linked syllabus topics.
 *
 * @param {DocumentChunksDialogProps} props - Modal state, source document, and topic lookup map.
 * @returns {JSX.Element} Accessible chunk inspection modal.
 */
export function DocumentChunksDialog({
  open,
  examId,
  document,
  topicLabelsById,
  onClose,
}: DocumentChunksDialogProps): JSX.Element {
  const [page, setPage] = useState(1);

  useEffect(() => {
    if (open) {
      setPage(1);
    }
  }, [open]);

  const chunksQuery = useQuery({
    ...listDocumentChunksOptions({
      path: { exam_id: examId, document_id: document?.id ?? "" },
      query: { page, page_size: 10 },
    }),
    enabled: open && Boolean(examId) && Boolean(document?.id),
  });

  const chunks = chunksQuery.data?.items ?? [];
  const totalPages = chunksQuery.data?.total_pages ?? 0;

  return (
    <Dialog
      open={open && Boolean(document)}
      onClose={onClose}
      title={`Chunks: ${document?.work_title ?? document?.original_filename ?? ""}`}
      description="Trechos indexados utilizados na geração agêntica e nos escólios verificáveis."
      className="max-w-3xl"
    >
      <div className="space-y-4">
        {chunksQuery.isLoading && (
          <p className="text-sm text-slate-500">Carregando chunks bibliográficos...</p>
        )}

        {chunksQuery.isError && (
          <p role="alert" className="text-sm text-red-700">
            {formatApiErrorMessage(chunksQuery.error)}
          </p>
        )}

        {!chunksQuery.isLoading && !chunksQuery.isError && chunks.length === 0 && (
          <p className="rounded-lg border border-dashed border-slate-200 p-6 text-center text-sm text-slate-500">
            Nenhum chunk bibliográfico indexado para este documento ainda.
          </p>
        )}

        {chunks.length > 0 && (
          <ul className="space-y-3">
            {chunks.map((chunk) => (
              <li
                key={chunk.id}
                className="rounded-xl border border-slate-200 bg-slate-50/50 p-4 space-y-2.5"
              >
                <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <Badge variant="outline" className="font-mono">
                      #{chunk.chunk_index + 1}
                    </Badge>
                    {chunk.chapter && <Badge variant="secondary">{chunk.chapter}</Badge>}
                    {chunk.section && <Badge variant="outline">{chunk.section}</Badge>}
                    {chunk.page_start !== null && (
                      <Badge variant="outline">
                        p. {chunk.page_start}
                        {chunk.page_end && chunk.page_end !== chunk.page_start
                          ? `–${chunk.page_end}`
                          : ""}
                      </Badge>
                    )}
                  </div>
                  <div className="flex items-center gap-1.5">
                    <span className="font-mono text-slate-500">{chunk.token_count} tokens</span>
                    <Badge variant={chunk.is_active ? "success" : "secondary"}>
                      {chunk.is_active ? "Ativo" : "Inativo"}
                    </Badge>
                  </div>
                </div>

                <MarkdownMathRenderer content={chunk.content} className="text-xs text-slate-700" />

                {chunk.topic_ids.length > 0 && (
                  <div className="flex flex-wrap gap-1.5 pt-1">
                    {chunk.topic_ids.map((tid) => (
                      <Badge key={tid} variant="outline" className="text-[11px]">
                        {topicLabelsById.get(tid) ?? tid.slice(0, 8)}
                      </Badge>
                    ))}
                  </div>
                )}
              </li>
            ))}
          </ul>
        )}

        {totalPages > 1 && (
          <div className="flex items-center justify-between border-t border-slate-100 pt-3 text-xs text-slate-600">
            <span>
              Página {page} de {totalPages} ({chunksQuery.data?.total ?? 0} chunks)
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
      </div>
    </Dialog>
  );
}
