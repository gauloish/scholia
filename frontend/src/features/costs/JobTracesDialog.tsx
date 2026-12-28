import { formatApiErrorMessage } from "@/api/client";
import { listJobTracesOptions } from "@/api/generated/@tanstack/react-query.gen";
import type { JobRead, TraceStatus } from "@/api/generated/types.gen";
import { Badge } from "@/components/ui/badge";
import { Dialog } from "@/components/ui/dialog";
import { useQuery } from "@tanstack/react-query";
import { Clock, Cpu, Layers } from "lucide-react";
import type { JSX } from "react";

const TRACE_STATUS_BADGE: Record<
  TraceStatus,
  { label: string; variant: "success" | "warning" | "destructive" }
> = {
  success: { label: "Sucesso", variant: "success" },
  rejected: { label: "Reprovado pelo Crítico", variant: "warning" },
  error: { label: "Erro", variant: "destructive" },
};

/**
 * Props accepted by {@link JobTracesDialog}.
 */
export interface JobTracesDialogProps {
  open: boolean;
  job: JobRead | null;
  onClose: () => void;
}

/**
 * Technical modal inspecting chronological ``agent_execution_traces`` for a job (``RF-15``),
 * showing agent roles, ``prompt_version``, models, latencies, retrieved RAG chunks with scores,
 * critic verdicts, and optional raw prompts.
 *
 * @param {JobTracesDialogProps} props - Modal visibility, target job record, and close handler.
 * @returns {JSX.Element} Accessible job execution trace inspector dialog.
 */
export function JobTracesDialog({ open, job, onClose }: JobTracesDialogProps): JSX.Element {
  const tracesQuery = useQuery({
    ...listJobTracesOptions({ path: { job_id: job?.id ?? "" } }),
    enabled: open && Boolean(job?.id),
  });

  const traces = tracesQuery.data ?? [];

  return (
    <Dialog
      open={open && Boolean(job)}
      onClose={onClose}
      title={`Traces do Job (${job?.job_type ?? ""})`}
      description={job ? `ID: ${job.id}` : undefined}
      className="max-w-3xl"
    >
      <div className="space-y-4">
        {tracesQuery.isLoading && (
          <p className="text-sm text-slate-500">Carregando traces de execução agêntica...</p>
        )}

        {tracesQuery.isError && (
          <p role="alert" className="text-sm text-red-700">
            {formatApiErrorMessage(tracesQuery.error)}
          </p>
        )}

        {!tracesQuery.isLoading && !tracesQuery.isError && traces.length === 0 && (
          <p className="rounded-lg border border-dashed border-slate-200 p-6 text-center text-sm text-slate-500">
            Nenhum trace agêntico registrado para este job.
          </p>
        )}

        {traces.length > 0 && (
          <ol className="space-y-3">
            {traces.map((trace) => {
              const statusMeta = TRACE_STATUS_BADGE[trace.status];
              return (
                <li
                  key={trace.id}
                  className="rounded-xl border border-slate-200 bg-slate-50/60 p-4 space-y-2.5"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Badge variant="default" className="font-mono">
                        Etapa #{trace.step_index + 1}
                      </Badge>
                      <Badge variant="secondary">{trace.agent_role}</Badge>
                      <Badge variant="outline" className="font-mono text-[11px]">
                        {trace.prompt_version}
                      </Badge>
                      <Badge variant={statusMeta.variant}>{statusMeta.label}</Badge>
                    </div>
                    <div className="flex items-center gap-3 font-mono text-xs text-slate-500">
                      <span className="inline-flex items-center gap-1">
                        <Cpu className="h-3.5 w-3.5" />
                        {trace.model}
                      </span>
                      <span className="inline-flex items-center gap-1">
                        <Clock className="h-3.5 w-3.5" />
                        {trace.latency_ms} ms
                      </span>
                    </div>
                  </div>

                  {trace.error_message && (
                    <p className="rounded-lg bg-red-50 px-3 py-2 text-xs text-red-800">
                      {trace.error_message}
                    </p>
                  )}

                  {trace.retrieved_chunks_json.length > 0 && (
                    <div className="space-y-1 text-xs">
                      <p className="flex items-center gap-1 font-semibold text-slate-700">
                        <Layers className="h-3.5 w-3.5" />
                        Chunks RAG recuperados ({trace.retrieved_chunks_json.length})
                      </p>
                      <div className="flex flex-wrap gap-1.5">
                        {trace.retrieved_chunks_json.map((chunk, idx) => {
                          const cid =
                            typeof chunk.chunk_id === "string"
                              ? chunk.chunk_id.slice(0, 8)
                              : `chunk-${idx + 1}`;
                          const score =
                            typeof chunk.rrf_score === "number"
                              ? ` (${chunk.rrf_score.toFixed(3)})`
                              : typeof chunk.score === "number"
                                ? ` (${chunk.score.toFixed(3)})`
                                : "";
                          return (
                            <Badge
                              key={`${trace.id}-c-${idx}`}
                              variant="outline"
                              className="font-mono"
                            >
                              {cid}
                              {score}
                            </Badge>
                          );
                        })}
                      </div>
                    </div>
                  )}

                  {trace.critic_verdict_json && (
                    <details className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs">
                      <summary className="cursor-pointer font-semibold text-slate-800">
                        Veredicto do Crítico
                      </summary>
                      <pre className="mt-2 overflow-x-auto font-mono text-[11px] text-slate-700">
                        {JSON.stringify(trace.critic_verdict_json, null, 2)}
                      </pre>
                    </details>
                  )}

                  {trace.structured_output_json && (
                    <details className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs">
                      <summary className="cursor-pointer font-semibold text-slate-800">
                        Saída Estruturada (JSON)
                      </summary>
                      <pre className="mt-2 overflow-x-auto font-mono text-[11px] text-slate-700">
                        {JSON.stringify(trace.structured_output_json, null, 2)}
                      </pre>
                    </details>
                  )}
                </li>
              );
            })}
          </ol>
        )}
      </div>
    </Dialog>
  );
}
