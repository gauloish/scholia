import { configureApiClient } from "@/api/client";
import type {
  AgentExecutionTraceRead,
  JobRead,
  LlmUsageAnalyticsResponse,
} from "@/api/generated/types.gen";
import { AppRoutes } from "@/app/App";
import { JobProgressProvider } from "@/components/shared/JobProgressContext";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const HEALTH_OK = {
  status: "ok",
  version: "0.15.0",
  environment: "test",
  checks: { database: "ok", qdrant: "ok", embedding_config: "ok" },
};

const USAGE_PAYLOAD: LlmUsageAnalyticsResponse = {
  window_days: 30,
  exam_id: null,
  daily_spent_usd: "1.250000",
  daily_cap_usd: "5.000000",
  daily_remaining_usd: "3.750000",
  daily_utilization_percentage: "25.00",
  period_call_count: 8,
  period_cached_call_count: 2,
  cache_hit_rate_percentage: "25.00",
  total_prompt_tokens: 12000,
  total_completion_tokens: 3000,
  total_tokens: 15000,
  total_cost_usd: "2.450000",
  by_exam: [
    {
      key: "exam-1",
      label: "PF Cebraspe",
      call_count: 8,
      cached_call_count: 2,
      cache_hit_rate_percentage: "25.00",
      prompt_tokens: 12000,
      completion_tokens: 3000,
      total_tokens: 15000,
      estimated_cost_usd: "2.450000",
    },
  ],
  by_agent_role: [
    {
      key: "question_generator",
      label: "question_generator",
      call_count: 5,
      cached_call_count: 0,
      cache_hit_rate_percentage: "0.00",
      prompt_tokens: 9000,
      completion_tokens: 2500,
      total_tokens: 11500,
      estimated_cost_usd: "2.100000",
    },
  ],
  by_model: [
    {
      key: "gemini/gemini-2.5-pro",
      label: "gemini/gemini-2.5-pro",
      call_count: 5,
      cached_call_count: 0,
      cache_hit_rate_percentage: "0.00",
      prompt_tokens: 9000,
      completion_tokens: 2500,
      total_tokens: 11500,
      estimated_cost_usd: "2.100000",
    },
  ],
};

const SAMPLE_JOB: JobRead = {
  id: "job-gen-99",
  exam_id: "exam-1",
  job_type: "generate_simulation",
  status: "ready",
  priority: 0,
  progress_current: 5,
  progress_total: 5,
  stage_code: "completed",
  stage_message: "Simulado pronto com 5 questões.",
  payload_json: {},
  result_json: { simulation_id: "sim-1" },
  error_code: null,
  error_message: null,
  attempts: 1,
  max_attempts: 3,
  next_run_at: "2026-12-28T10:00:00Z",
  locked_by: null,
  locked_at: null,
  heartbeat_at: null,
  cancel_requested: false,
  completed_at: "2026-12-28T10:02:00Z",
  created_at: "2026-12-28T10:00:00Z",
  updated_at: "2026-12-28T10:02:00Z",
};

const SAMPLE_TRACES: AgentExecutionTraceRead[] = [
  {
    id: "trace-1",
    exam_id: "exam-1",
    job_id: "job-gen-99",
    trace_id: "t-corr-1",
    step_index: 0,
    agent_role: "question_generator",
    prompt_version: "question_generator:v1",
    model: "gemini/gemini-2.5-pro",
    retrieved_chunks_json: [{ chunk_id: "abcdef12-0000-0000-0000-000000000000", rrf_score: 0.042 }],
    few_shot_question_ids: [],
    tool_calls_json: [],
    raw_prompt_messages: null,
    structured_output_json: { correct_answer: "TRUE" },
    critic_verdict_json: { approved: true, issues: [] },
    latency_ms: 1420,
    status: "success",
    error_message: null,
    created_at: "2026-12-28T10:01:00Z",
  },
];

describe("CostsAndJobsPage and JobTracesDialog", () => {
  beforeEach(() => {
    configureApiClient("http://localhost:8000");
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders daily UTC budget bar, cost breakdowns, jobs list, and agent execution traces", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = typeof input === "string" ? input : input instanceof Request ? input.url : "";
      if (url.includes("/api/v1/health")) {
        return new Response(JSON.stringify(HEALTH_OK), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/v1/analytics/llm-usage")) {
        return new Response(JSON.stringify(USAGE_PAYLOAD), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/v1/jobs/job-gen-99/traces")) {
        return new Response(JSON.stringify(SAMPLE_TRACES), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/v1/jobs")) {
        return new Response(
          JSON.stringify({
            items: [SAMPLE_JOB],
            total: 1,
            page: 1,
            page_size: 20,
            total_pages: 1,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/api/v1/exams")) {
        return new Response(
          JSON.stringify({
            items: [{ id: "exam-1", name: "PF Cebraspe" }],
            total: 1,
            page: 1,
            page_size: 100,
            total_pages: 1,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(JSON.stringify({}), { status: 200 });
    });

    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={["/costs"]}>
          <JobProgressProvider>
            <AppRoutes />
          </JobProgressProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(await screen.findByText(/Teto Diário UTC/i)).toBeInTheDocument();
    expect(screen.getByText("$1.2500 / $5.0000 (25.0%)")).toBeInTheDocument();
    expect(screen.getByText("25.0%")).toBeInTheDocument();
    expect(screen.getByText("question_generator")).toBeInTheDocument();
    expect(screen.getByText("gemini/gemini-2.5-pro")).toBeInTheDocument();
    expect(screen.getByText("Simulado pronto com 5 questões.")).toBeInTheDocument();

    // Open JobTracesDialog and verify trace details
    fireEvent.click(screen.getByRole("button", { name: "Ver traces do job job-gen-99" }));
    expect(await screen.findByText("question_generator:v1")).toBeInTheDocument();
    expect(screen.getByText("1420 ms")).toBeInTheDocument();
    expect(screen.getByText("abcdef12 (0.042)")).toBeInTheDocument();
    expect(screen.getByText("Veredicto do Crítico")).toBeInTheDocument();
  });
});
