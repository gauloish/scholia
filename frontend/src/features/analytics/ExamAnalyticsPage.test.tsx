import { configureApiClient } from "@/api/client";
import type { ExamTopicAnalyticsResponse } from "@/api/generated/types.gen";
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

const EMPTY_JOBS = { items: [], total: 0, page: 1, page_size: 20, total_pages: 0 };

const TOPIC_ANALYTICS: ExamTopicAnalyticsResponse = {
  exam_id: "exam-1",
  completed_simulations_count: 2,
  total_questions_evaluated: 6,
  overall_answered_count: 5,
  overall_correct_count: 3,
  overall_wrong_count: 2,
  overall_blank_count: 1,
  overall_accuracy_percentage: "50.00",
  critical_threshold_percentage: "60.00",
  critical_topic_ids: ["t-root", "t-leaf-b"],
  topics: [
    {
      id: "t-root",
      parent_id: null,
      code: "1",
      title: "Direito Administrativo",
      description: null,
      order_index: 0,
      depth: 0,
      direct_chunk_count: 0,
      total_chunk_count: 10,
      past_question_count: 2,
      direct_total_questions: 1,
      direct_answered_count: 1,
      direct_correct_count: 1,
      direct_wrong_count: 0,
      direct_blank_count: 0,
      direct_accuracy_percentage: "100.00",
      total_questions: 6,
      answered_count: 5,
      correct_count: 3,
      wrong_count: 2,
      blank_count: 1,
      accuracy_percentage: "50.00",
      is_critical_gap: true,
      children: [
        {
          id: "t-leaf-a",
          parent_id: "t-root",
          code: "1.1",
          title: "Responsabilidade Objetiva",
          description: null,
          order_index: 0,
          depth: 1,
          direct_chunk_count: 6,
          total_chunk_count: 6,
          past_question_count: 2,
          direct_total_questions: 3,
          direct_answered_count: 3,
          direct_correct_count: 2,
          direct_wrong_count: 1,
          direct_blank_count: 0,
          direct_accuracy_percentage: "66.67",
          total_questions: 3,
          answered_count: 3,
          correct_count: 2,
          wrong_count: 1,
          blank_count: 0,
          accuracy_percentage: "66.67",
          is_critical_gap: false,
          children: [],
        },
        {
          id: "t-leaf-b",
          parent_id: "t-root",
          code: "1.2",
          title: "Direito de Regresso",
          description: null,
          order_index: 1,
          depth: 1,
          direct_chunk_count: 4,
          total_chunk_count: 4,
          past_question_count: 0,
          direct_total_questions: 2,
          direct_answered_count: 1,
          direct_correct_count: 0,
          direct_wrong_count: 1,
          direct_blank_count: 1,
          direct_accuracy_percentage: "0.00",
          total_questions: 2,
          answered_count: 1,
          correct_count: 0,
          wrong_count: 1,
          blank_count: 1,
          accuracy_percentage: "0.00",
          is_critical_gap: true,
          children: [],
        },
      ],
    },
  ],
};

describe("ExamAnalyticsPage hierarchical accuracy and gap remediation CTA", () => {
  beforeEach(() => {
    configureApiClient("http://localhost:8000");
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders parent rollup accuracy, highlights <60% gaps, and navigates CTA to /simulations/new", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = typeof input === "string" ? input : input instanceof Request ? input.url : "";
      if (url.includes("/api/v1/health")) {
        return new Response(JSON.stringify(HEALTH_OK), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/v1/jobs")) {
        return new Response(JSON.stringify(EMPTY_JOBS), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/v1/exams/exam-1/analytics/topics")) {
        return new Response(JSON.stringify(TOPIC_ANALYTICS), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/v1/exams/exam-1/simulations")) {
        return new Response(
          JSON.stringify({
            items: [
              {
                id: "sim-1",
                exam_id: "exam-1",
                job_id: "j-1",
                title: "Simulado Diagnóstico #1",
                status: "completed",
                question_format: "true_false",
                options_count: 5,
                wrong_answer_penalty: "1.00",
                allow_blank: true,
                requested_question_count: 6,
                difficulty: "mixed",
                use_past_exam_style: true,
                selected_topic_ids: ["t-root"],
                time_limit_minutes: null,
                started_at: "2026-12-28T10:00:00Z",
                submitted_at: "2026-12-28T10:15:00Z",
                elapsed_seconds: 900,
                correct_count: 3,
                wrong_count: 2,
                blank_count: 1,
                raw_score: "1.00",
                net_score: "1.00",
                percentage: "50.00",
                created_at: "2026-12-28T10:00:00Z",
                updated_at: "2026-12-28T10:15:00Z",
              },
            ],
            total: 1,
            page: 1,
            page_size: 20,
            total_pages: 1,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/api/v1/exams/exam-1/syllabus")) {
        return new Response(JSON.stringify([]), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/v1/exams/exam-1")) {
        return new Response(
          JSON.stringify({
            id: "exam-1",
            name: "PF Cebraspe",
            description: null,
            institution: "PF",
            board: "Cebraspe",
            target_year: 2026,
            language: "pt-BR",
            default_question_format: "true_false",
            options_count: 5,
            wrong_answer_penalty: "1.00",
            allow_blank: true,
            created_at: "2026-12-28T10:00:00Z",
            updated_at: "2026-12-28T10:00:00Z",
            stats: {},
            coverage: {},
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(JSON.stringify({}), { status: 200 });
    });

    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={["/exams/exam-1/analytics"]}>
          <JobProgressProvider>
            <AppRoutes />
          </JobProgressProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(await screen.findByText("Direito Administrativo")).toBeInTheDocument();
    expect(screen.getByText("Responsabilidade Objetiva")).toBeInTheDocument();
    expect(screen.getByText("Direito de Regresso")).toBeInTheDocument();
    expect(screen.getAllByText(/Lacuna crítica \(< 60%\)/i)).toHaveLength(2);
    expect(screen.getByText("Simulado Diagnóstico #1")).toBeInTheDocument();

    // Gap CTA links to /simulations/new with pre-selected critical topic IDs
    const gapLink = screen.getByRole("link", {
      name: /Gerar simulado focado nas lacunas \(2\)/i,
    });
    expect(gapLink).toHaveAttribute(
      "href",
      "/exams/exam-1/simulations/new?topics=t-root%2Ct-leaf-b",
    );

    // Clicking CTA navigates straight to the Simulation Configurator
    fireEvent.click(gapLink);
    expect(await screen.findByRole("heading", { name: "Configurar Simulado" })).toBeInTheDocument();
  });
});
