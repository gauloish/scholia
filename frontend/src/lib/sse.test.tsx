import { configureApiClient } from "@/api/client";
import { JobProgressProvider } from "@/components/shared/JobProgressContext";
import {
  JobProgressDrawer,
  computeJobProgressPercent,
} from "@/components/shared/JobProgressDrawer";
import {
  getInvalidationQueryIdsForJobType,
  isTerminalJobStatus,
  parseJobSseEvent,
} from "@/lib/sse";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

class FakeEventSource {
  public static instances: FakeEventSource[] = [];
  public static readonly CONNECTING = 0;
  public static readonly OPEN = 1;
  public static readonly CLOSED = 2;

  public readonly url: string;
  public readyState = FakeEventSource.CONNECTING;
  public closed = false;
  private listeners = new Map<string, Set<EventListener>>();

  constructor(url: string) {
    this.url = url;
    FakeEventSource.instances.push(this);
  }

  public addEventListener(type: string, listener: EventListener): void {
    const bucket = this.listeners.get(type) ?? new Set<EventListener>();
    bucket.add(listener);
    this.listeners.set(type, bucket);
  }

  public removeEventListener(type: string, listener: EventListener): void {
    this.listeners.get(type)?.delete(listener);
  }

  public emit(type: string, payload?: unknown): void {
    const event =
      payload !== undefined
        ? new MessageEvent(type, { data: JSON.stringify(payload) })
        : new Event(type);
    if (type === "open") {
      this.readyState = FakeEventSource.OPEN;
    }
    for (const listener of this.listeners.get(type) ?? []) {
      listener(event);
    }
  }

  public close(): void {
    this.closed = true;
    this.readyState = FakeEventSource.CLOSED;
  }
}

function makeJobPayload(overrides: Record<string, unknown> = {}) {
  return {
    id: "job-1",
    exam_id: "exam-1",
    job_type: "generate_simulation",
    status: "processing",
    priority: 0,
    progress_current: 1,
    progress_total: 4,
    stage_code: "generating_questions",
    stage_message: "Gerada questão 1 de 4.",
    payload_json: {},
    result_json: { simulation_id: "sim-42" },
    error_code: null,
    error_message: null,
    attempts: 1,
    max_attempts: 3,
    next_run_at: "2026-12-28T15:00:00Z",
    locked_by: "worker-1",
    locked_at: "2026-12-28T15:00:00Z",
    heartbeat_at: "2026-12-28T15:00:05Z",
    cancel_requested: false,
    completed_at: null,
    created_at: "2026-12-28T15:00:00Z",
    updated_at: "2026-12-28T15:00:05Z",
    ...overrides,
  };
}

describe("SSE helpers and JobProgressDrawer", () => {
  const originalEventSource = globalThis.EventSource;

  beforeEach(() => {
    configureApiClient("http://localhost:8000");
    FakeEventSource.instances = [];
    vi.stubGlobal("EventSource", FakeEventSource);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    if (originalEventSource) {
      globalThis.EventSource = originalEventSource;
    }
    vi.restoreAllMocks();
  });

  it("evaluates terminal job statuses, invalidation targets, and SSE parsing", () => {
    expect(isTerminalJobStatus("ready")).toBe(true);
    expect(isTerminalJobStatus("failed")).toBe(true);
    expect(isTerminalJobStatus("cancelled")).toBe(true);
    expect(isTerminalJobStatus("processing")).toBe(false);
    expect(isTerminalJobStatus(null)).toBe(false);

    expect(getInvalidationQueryIdsForJobType("ingest_syllabus")).toContain("getSyllabusTree");
    expect(getInvalidationQueryIdsForJobType("ingest_bibliography")).toContain("listDocuments");
    expect(getInvalidationQueryIdsForJobType("ingest_past_exam")).toContain("listPastQuestions");
    expect(getInvalidationQueryIdsForJobType("generate_simulation")).toContain("listSimulations");
    expect(getInvalidationQueryIdsForJobType("reindex_embeddings")).toContain("getHealth");

    expect(parseJobSseEvent("{invalid")).toBeNull();
    expect(parseJobSseEvent(JSON.stringify({ foo: "bar" }))).toBeNull();
    expect(
      parseJobSseEvent(
        JSON.stringify({
          job_id: "j1",
          owner_id: "u1",
          exam_id: null,
          job_type: "reindex_embeddings",
          status: "ready",
          progress_current: 5,
          progress_total: 5,
          stage_code: "done",
          stage_message: "Concluído",
          error_code: null,
        }),
      )?.status,
    ).toBe("ready");

    expect(computeJobProgressPercent(0, 0, "ready")).toBe(100);
    expect(computeJobProgressPercent(0, 0, "processing")).toBe(10);
    expect(computeJobProgressPercent(3, 4, "processing")).toBe(75);
  });

  it("streams snapshot -> progress -> ready, invalidates dependent queries, and offers CTA", async () => {
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    const invalidateSpy = vi.spyOn(queryClient, "invalidateQueries");

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = typeof input === "string" ? input : input instanceof Request ? input.url : "";
      if (url.includes("/api/v1/jobs/job-1")) {
        return new Response(JSON.stringify(makeJobPayload()), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(
        JSON.stringify({
          items: [makeJobPayload()],
          total: 1,
          page: 1,
          page_size: 10,
          total_pages: 1,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    });

    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter>
          <JobProgressProvider initialJobId="job-1" initialOpen>
            <JobProgressDrawer />
          </JobProgressProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await waitFor(() => {
      expect(FakeEventSource.instances).toHaveLength(1);
    });

    const source = FakeEventSource.instances[0];
    expect(source?.url).toContain("/api/v1/jobs/job-1/events");

    act(() => {
      source?.emit("snapshot", {
        job_id: "job-1",
        owner_id: "u1",
        exam_id: "exam-1",
        job_type: "generate_simulation",
        status: "processing",
        progress_current: 2,
        progress_total: 4,
        stage_code: "generating_questions",
        stage_message: "Gerada questão 2 de 4.",
        error_code: null,
      });
    });

    expect(screen.getByText("Gerada questão 2 de 4.")).toBeInTheDocument();
    expect(screen.getByText("2/4 (50%)")).toBeInTheDocument();

    // Simulate transient disconnect -> reconnecting status shown
    act(() => {
      source?.emit("error");
    });
    expect(screen.getByText(/reconectando via fallback REST/i)).toBeInTheDocument();

    // Simulate final ready event
    act(() => {
      source?.emit("ready", {
        job_id: "job-1",
        owner_id: "u1",
        exam_id: "exam-1",
        job_type: "generate_simulation",
        status: "ready",
        progress_current: 4,
        progress_total: 4,
        stage_code: "completed",
        stage_message: "Simulado pronto.",
        error_code: null,
      });
    });

    await waitFor(() => {
      expect(screen.getByText("Processamento concluído com sucesso.")).toBeInTheDocument();
    });
    expect(source?.closed).toBe(true);
    expect(invalidateSpy).toHaveBeenCalled();
    expect(screen.getByRole("link", { name: /Iniciar Simulado/i })).toHaveAttribute(
      "href",
      "/simulations/sim-42/take",
    );
  });

  it("supports cooperative job cancellation and displays failure alerts", async () => {
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = typeof input === "string" ? input : input instanceof Request ? input.url : "";
      const method = init?.method ?? (input instanceof Request ? input.method : "GET");
      if (url.includes("/api/v1/jobs/job-1/cancel") && method === "POST") {
        return new Response(
          JSON.stringify(makeJobPayload({ status: "cancelled", cancel_requested: true })),
          { status: 202, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/api/v1/jobs/job-1")) {
        return new Response(JSON.stringify(makeJobPayload({ job_type: "ingest_bibliography" })), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(
        JSON.stringify({ items: [], total: 0, page: 1, page_size: 10, total_pages: 0 }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    });

    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter>
          <JobProgressProvider initialJobId="job-1" initialOpen>
            <JobProgressDrawer />
          </JobProgressProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    const cancelBtn = await screen.findByRole("button", { name: /Cancelar job/i });
    fireEvent.click(cancelBtn);

    await waitFor(() => {
      expect(
        fetchSpy.mock.calls.some(([req]) => {
          const u = typeof req === "string" ? req : req instanceof Request ? req.url : "";
          return u.includes("/api/v1/jobs/job-1/cancel");
        }),
      ).toBe(true);
    });

    const source = FakeEventSource.instances[0];
    act(() => {
      source?.emit("failed", {
        job_id: "job-1",
        owner_id: "u1",
        exam_id: "exam-1",
        job_type: "ingest_bibliography",
        status: "failed",
        progress_current: 1,
        progress_total: 4,
        stage_code: "failed",
        stage_message: "Erro ao ler PDF.",
        error_code: "corrupted_pdf",
      });
    });

    expect(screen.getByText(/Falha no processamento \(corrupted_pdf\)/i)).toBeInTheDocument();
  });
});
