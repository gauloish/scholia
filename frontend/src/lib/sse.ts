import { resolveApiBaseUrl } from "@/api/client";
import { getJobOptions } from "@/api/generated/@tanstack/react-query.gen";
import type { JobRead, JobStatus, JobType } from "@/api/generated/types.gen";
import { type QueryClient, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

/**
 * Typed SSE event payload emitted by ``GET /api/v1/jobs/{job_id}/events`` via PostgreSQL
 * ``LISTEN/NOTIFY`` (``docs/specs/03-data-storage-and-async.md`` Section 5.3).
 */
export interface JobSseEvent {
  job_id: string;
  owner_id: string;
  exam_id: string | null;
  job_type: JobType;
  status: JobStatus;
  progress_current: number;
  progress_total: number;
  stage_code: string | null;
  stage_message: string | null;
  error_code: string | null;
}

/**
 * Connection health state reported by {@link useJobEvents}.
 */
export type JobStreamConnectionState =
  | "idle"
  | "connecting"
  | "connected"
  | "reconnecting"
  | "closed";

/**
 * Consolidated reactive state returned by {@link useJobEvents}.
 */
export interface UseJobEventsResult {
  job: JobRead | null;
  latestEvent: JobSseEvent | null;
  status: JobStatus | null;
  progressCurrent: number;
  progressTotal: number;
  stageCode: string | null;
  stageMessage: string | null;
  errorCode: string | null;
  errorMessage: string | null;
  connectionState: JobStreamConnectionState;
  isTerminal: boolean;
  isLoading: boolean;
}

/**
 * Optional configuration hooks for {@link useJobEvents}.
 */
export interface UseJobEventsOptions {
  /**
   * Optional explicit API base URL override (primarily for tests).
   */
  baseUrl?: string;
  /**
   * Interval in milliseconds for REST fallback polling while SSE is reconnecting.
   */
  fallbackPollIntervalMs?: number;
  /**
   * Callback invoked once when the tracked job reaches a terminal state.
   */
  onTerminal?: (event: JobSseEvent) => void;
}

const SSE_EVENT_NAMES = ["snapshot", "progress", "ready", "failed", "cancelled"] as const;

const INVALIDATION_IDS_BY_JOB_TYPE: Record<JobType, readonly string[]> = {
  ingest_syllabus: ["getSyllabusTree", "listDocuments", "getExam", "listExams"],
  ingest_bibliography: [
    "listDocuments",
    "getSyllabusTree",
    "getExamTopicAnalytics",
    "getExam",
    "listExams",
  ],
  ingest_past_exam: [
    "listDocuments",
    "listPastQuestions",
    "getSyllabusTree",
    "getExam",
    "listExams",
  ],
  generate_simulation: ["listSimulations", "getLlmUsageAnalytics", "getExam", "listExams"],
  reindex_embeddings: ["getHealth", "listDocuments"],
};

/**
 * Determine whether a background job status is terminal and will emit no further progress.
 *
 * @param {JobStatus | null | undefined} status - Job lifecycle state to evaluate.
 * @returns {boolean} ``true`` for ``ready``, ``failed``, or ``cancelled``; ``false`` otherwise.
 */
export function isTerminalJobStatus(status: JobStatus | null | undefined): boolean {
  return status === "ready" || status === "failed" || status === "cancelled";
}

/**
 * Return the list of generated TanStack Query operation IDs to invalidate for a given ``JobType``.
 *
 * Implements the automatic invalidation matrix in ``docs/specs/04-api-and-frontend-contract.md``
 * Section 4.2.
 *
 * @param {JobType} jobType - Canonical worker job type.
 * @returns {readonly string[]} Generated query key ``_id`` values affected by this job.
 */
export function getInvalidationQueryIdsForJobType(jobType: JobType): readonly string[] {
  return [...INVALIDATION_IDS_BY_JOB_TYPE[jobType], "listJobs", "getJob"];
}

/**
 * Invalidate all TanStack Query cache entries impacted by the completion of ``jobType``.
 *
 * @param {QueryClient} queryClient - Active TanStack Query client instance.
 * @param {JobType} jobType - Completed or failed job type whose dependent views should refresh.
 * @returns {Promise<void>} Resolves once invalidation notifications have been dispatched.
 */
export async function invalidateQueriesForJob(
  queryClient: QueryClient,
  jobType: JobType,
): Promise<void> {
  const targetIds = new Set(getInvalidationQueryIdsForJobType(jobType));
  await queryClient.invalidateQueries({
    predicate: (query) => {
      const firstKey = query.queryKey[0];
      if (typeof firstKey === "object" && firstKey !== null && "_id" in firstKey) {
        const keyId = (firstKey as { _id?: unknown })._id;
        return typeof keyId === "string" && targetIds.has(keyId);
      }
      return false;
    },
  });
}

/**
 * Parse a raw SSE ``MessageEvent`` JSON payload into a typed {@link JobSseEvent}.
 *
 * @param {string} rawData - JSON string received from the server-sent event stream.
 * @returns {JobSseEvent | null} Parsed event object, or ``null`` if malformed.
 */
export function parseJobSseEvent(rawData: string): JobSseEvent | null {
  try {
    const parsed: unknown = JSON.parse(rawData);
    if (typeof parsed !== "object" || parsed === null) {
      return null;
    }
    const record = parsed as Record<string, unknown>;
    if (
      typeof record.job_id !== "string" ||
      typeof record.job_type !== "string" ||
      typeof record.status !== "string"
    ) {
      return null;
    }
    return {
      job_id: record.job_id,
      owner_id: typeof record.owner_id === "string" ? record.owner_id : "",
      exam_id: typeof record.exam_id === "string" ? record.exam_id : null,
      job_type: record.job_type as JobType,
      status: record.status as JobStatus,
      progress_current: typeof record.progress_current === "number" ? record.progress_current : 0,
      progress_total: typeof record.progress_total === "number" ? record.progress_total : 0,
      stage_code: typeof record.stage_code === "string" ? record.stage_code : null,
      stage_message: typeof record.stage_message === "string" ? record.stage_message : null,
      error_code: typeof record.error_code === "string" ? record.error_code : null,
    };
  } catch {
    return null;
  }
}

/**
 * Subscribe to real-time progress for an asynchronous Scholia job via SSE with REST hydration
 * and automatic TanStack Query cache invalidation upon terminal transition.
 *
 * @param {string | null} jobId - Active job UUID to observe, or ``null`` when idle.
 * @param {UseJobEventsOptions} [options] - Optional base URL override, poll interval, and callback.
 * @returns {UseJobEventsResult} Live progress snapshot, connection status, and terminal flags.
 */
export function useJobEvents(
  jobId: string | null,
  options?: UseJobEventsOptions,
): UseJobEventsResult {
  const queryClient = useQueryClient();
  const [latestEvent, setLatestEvent] = useState<JobSseEvent | null>(null);
  const [connectionState, setConnectionState] = useState<JobStreamConnectionState>("idle");
  const invalidatedJobRef = useRef<string | null>(null);
  const onTerminalRef = useRef(options?.onTerminal);
  onTerminalRef.current = options?.onTerminal;

  const fallbackPollIntervalMs = options?.fallbackPollIntervalMs ?? 3000;

  const jobQuery = useQuery({
    ...getJobOptions({ path: { job_id: jobId ?? "" } }),
    enabled: Boolean(jobId),
    refetchInterval: connectionState === "reconnecting" ? fallbackPollIntervalMs : false,
  });

  const hydratedJob = jobQuery.data ?? null;

  // Reset per-job stream state whenever the observed jobId changes.
  useEffect(() => {
    setLatestEvent(null);
    invalidatedJobRef.current = null;
    if (!jobId) {
      setConnectionState("idle");
    }
  }, [jobId]);

  const effectiveStatus: JobStatus | null = latestEvent?.status ?? hydratedJob?.status ?? null;
  const isTerminal = isTerminalJobStatus(effectiveStatus);

  // Trigger query invalidation when REST fallback hydration discovers a terminal state.
  useEffect(() => {
    if (!jobId || !hydratedJob || !isTerminalJobStatus(hydratedJob.status)) {
      return;
    }
    if (invalidatedJobRef.current === jobId) {
      return;
    }
    invalidatedJobRef.current = jobId;
    setConnectionState("closed");
    void invalidateQueriesForJob(queryClient, hydratedJob.job_type);
  }, [hydratedJob, jobId, queryClient]);

  useEffect(() => {
    if (!jobId || isTerminal) {
      return;
    }
    if (typeof EventSource === "undefined") {
      setConnectionState("reconnecting");
      return;
    }

    const baseUrl = resolveApiBaseUrl(options?.baseUrl);
    const streamUrl = `${baseUrl}/api/v1/jobs/${encodeURIComponent(jobId)}/events`;
    const eventSource = new EventSource(streamUrl);
    setConnectionState("connecting");

    const handleOpen = () => {
      setConnectionState("connected");
    };

    const handleSseMessage = (message: Event) => {
      const data = (message as MessageEvent<string>).data;
      const parsed = parseJobSseEvent(data);
      if (!parsed) {
        return;
      }
      setConnectionState("connected");
      setLatestEvent(parsed);

      if (isTerminalJobStatus(parsed.status)) {
        eventSource.close();
        setConnectionState("closed");
        if (invalidatedJobRef.current !== parsed.job_id) {
          invalidatedJobRef.current = parsed.job_id;
          void invalidateQueriesForJob(queryClient, parsed.job_type);
          onTerminalRef.current?.(parsed);
        }
      }
    };

    const handleError = () => {
      // Switch to reconnecting so TanStack Query temporarily polls GET /jobs/{id} until recovery.
      if (eventSource.readyState !== EventSource.CLOSED) {
        setConnectionState("reconnecting");
      }
    };

    eventSource.addEventListener("open", handleOpen);
    eventSource.addEventListener("error", handleError);
    for (const eventName of SSE_EVENT_NAMES) {
      eventSource.addEventListener(eventName, handleSseMessage);
    }

    return () => {
      eventSource.removeEventListener("open", handleOpen);
      eventSource.removeEventListener("error", handleError);
      for (const eventName of SSE_EVENT_NAMES) {
        eventSource.removeEventListener(eventName, handleSseMessage);
      }
      eventSource.close();
    };
  }, [isTerminal, jobId, options?.baseUrl, queryClient]);

  return {
    job: hydratedJob,
    latestEvent,
    status: effectiveStatus,
    progressCurrent: latestEvent?.progress_current ?? hydratedJob?.progress_current ?? 0,
    progressTotal: latestEvent?.progress_total ?? hydratedJob?.progress_total ?? 0,
    stageCode: latestEvent?.stage_code ?? hydratedJob?.stage_code ?? null,
    stageMessage: latestEvent?.stage_message ?? hydratedJob?.stage_message ?? null,
    errorCode: latestEvent?.error_code ?? hydratedJob?.error_code ?? null,
    errorMessage: hydratedJob?.error_message ?? null,
    connectionState,
    isTerminal,
    isLoading: jobQuery.isLoading,
  };
}
