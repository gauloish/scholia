import { AppRoutes } from "@/app/App";
import { JobProgressProvider } from "@/components/shared/JobProgressContext";
import { examFormSchema, toExamCreatePayload } from "@/features/exams/examFormSchema";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";

const HEALTH_OK = {
  status: "ok",
  version: "0.12.0",
  environment: "test",
  checks: { database: "ok", qdrant: "ok", embedding_config: "ok" },
};

const EMPTY_JOBS = { items: [], total: 0, page: 1, page_size: 20, total_pages: 0 };

function makeExam(overrides: Record<string, unknown> = {}) {
  return {
    id: "exam-1",
    name: "Auditor TCU",
    description: "Preparação completa para Auditor Federal.",
    institution: "TCU",
    board: "Cebraspe",
    target_year: 2026,
    language: "pt-BR",
    default_question_format: "true_false",
    options_count: 5,
    wrong_answer_penalty: "1.00",
    allow_blank: true,
    created_at: "2026-12-28T10:00:00Z",
    updated_at: "2026-12-28T10:00:00Z",
    stats: {
      topic_count: 10,
      document_count: 4,
      completed_simulation_count: 2,
      average_accuracy_pct: "78.50",
    },
    coverage: {
      total_topics: 10,
      covered_topics: 6,
      uncovered_topics: 4,
      active_chunk_count: 120,
      active_past_question_count: 35,
      coverage_ratio_pct: "60.00",
    },
    ...overrides,
  };
}

function renderWithRoute(initialRoute: string) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[initialRoute]}>
        <JobProgressProvider>
          <AppRoutes />
        </JobProgressProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("Exams feature (Dashboard, Zod Form, Edit, Delete, Overview)", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("validates examFormSchema constraints and maps Cebraspe payloads accurately", () => {
    const invalid = examFormSchema.safeParse({
      name: "A",
      target_year: "1800",
      language: "pt-BR",
      default_question_format: "true_false",
      options_count: "5",
      wrong_answer_penalty: "3.00",
      allow_blank: true,
    });
    expect(invalid.success).toBe(false);

    const parsed = examFormSchema.parse({
      name: "  Polícia Federal  ",
      description: "",
      institution: "PF",
      board: "Cebraspe",
      target_year: "2026",
      language: "pt-BR",
      default_question_format: "true_false",
      options_count: "4",
      wrong_answer_penalty: "1",
      allow_blank: true,
    });
    const payload = toExamCreatePayload(parsed);
    expect(payload.name).toBe("Polícia Federal");
    expect(payload.description).toBeNull();
    expect(payload.target_year).toBe(2026);
    expect(payload.wrong_answer_penalty).toBe("1.00");
  });

  it("creates, edits, and deletes an exam from the dashboard via Zod-validated dialogs", async () => {
    let exams: Array<ReturnType<typeof makeExam>> = [];

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = typeof input === "string" ? input : input instanceof Request ? input.url : "";
      const method = init?.method ?? (input instanceof Request ? input.method : "GET");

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
      if (url.match(/\/api\/v1\/exams(\?|$)/) && method === "GET") {
        return new Response(
          JSON.stringify({
            items: exams,
            total: exams.length,
            page: 1,
            page_size: 50,
            total_pages: exams.length > 0 ? 1 : 0,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.match(/\/api\/v1\/exams(\?|$)/) && method === "POST") {
        const rawBody =
          typeof init?.body === "string"
            ? init.body
            : input instanceof Request
              ? await input.clone().text()
              : "{}";
        const body = JSON.parse(rawBody) as Record<string, unknown>;
        const created = makeExam({
          id: "exam-new",
          name: body.name,
          board: body.board ?? null,
          default_question_format: body.default_question_format ?? "multiple_choice",
        });
        exams = [created];
        return new Response(JSON.stringify(created), {
          status: 201,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/v1/exams/exam-new") && method === "PATCH") {
        const rawBody =
          typeof init?.body === "string"
            ? init.body
            : input instanceof Request
              ? await input.clone().text()
              : "{}";
        const body = JSON.parse(rawBody) as Record<string, unknown>;
        exams = exams.map((item) =>
          item.id === "exam-new" ? { ...item, name: String(body.name) } : item,
        );
        return new Response(JSON.stringify(exams[0]), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/v1/exams/exam-new") && method === "DELETE") {
        exams = [];
        return new Response(null, { status: 204 });
      }
      return new Response(JSON.stringify({}), { status: 200 });
    });

    renderWithRoute("/");

    // Empty state shown initially
    const createCta = await screen.findByRole("button", { name: /Criar primeiro exame/i });
    fireEvent.click(createCta);

    // Submitting with empty name triggers client-side Zod validation
    fireEvent.click(screen.getByRole("button", { name: "Criar exame" }));
    expect(await screen.findByText(/pelo menos 2 caracteres/i)).toBeInTheDocument();

    // Fill valid exam details and submit
    fireEvent.change(screen.getByLabelText(/Nome do exame/i), {
      target: { value: "TRF-1 Analista" },
    });
    fireEvent.change(screen.getByLabelText(/Banca organizadora/i), {
      target: { value: "FGV" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Criar exame" }));

    await waitFor(() => {
      expect(screen.getByText("TRF-1 Analista")).toBeInTheDocument();
    });

    // Edit the created exam
    fireEvent.click(screen.getByRole("button", { name: "Editar TRF-1 Analista" }));
    const nameInput = await screen.findByLabelText(/Nome do exame/i);
    fireEvent.change(nameInput, { target: { value: "TRF-1 Analista Atualizado" } });
    fireEvent.click(screen.getByRole("button", { name: "Salvar alterações" }));

    await waitFor(() => {
      expect(screen.getByText("TRF-1 Analista Atualizado")).toBeInTheDocument();
    });

    // Delete the exam via confirmation modal
    fireEvent.click(screen.getByRole("button", { name: "Excluir TRF-1 Analista Atualizado" }));
    expect(screen.getByText(/Deseja realmente excluir/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Confirmar exclusão" }));

    await waitFor(() => {
      expect(screen.getByText(/Nenhum exame cadastrado ainda/i)).toBeInTheDocument();
    });
  });

  it("renders the Exam Overview 4 pillars, contextual nav, and recent simulations", async () => {
    const exam = makeExam();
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
      if (url.includes("/api/v1/exams/exam-1/syllabus")) {
        return new Response(JSON.stringify([]), {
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
                job_id: "job-9",
                title: "Simulado Constitucional #1",
                status: "completed",
                question_format: "true_false",
                options_count: 5,
                wrong_answer_penalty: "1.00",
                allow_blank: true,
                requested_question_count: 10,
                difficulty: "mixed",
                use_past_exam_style: true,
                selected_topic_ids: ["t1"],
                time_limit_minutes: 30,
                started_at: "2026-12-28T11:00:00Z",
                submitted_at: "2026-12-28T11:20:00Z",
                elapsed_seconds: 1200,
                correct_count: 8,
                wrong_count: 2,
                blank_count: 0,
                raw_score: "6.00",
                net_score: "6.00",
                percentage: "80.00",
                created_at: "2026-12-28T11:00:00Z",
                updated_at: "2026-12-28T11:20:00Z",
              },
            ],
            total: 1,
            page: 1,
            page_size: 5,
            total_pages: 1,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/api/v1/exams/exam-1")) {
        return new Response(JSON.stringify(exam), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(JSON.stringify({}), { status: 200 });
    });

    renderWithRoute("/exams/exam-1");

    expect(await screen.findByRole("heading", { name: "Auditor TCU" })).toBeInTheDocument();
    expect(screen.getByText("6/10")).toBeInTheDocument();
    expect(screen.getByText("4 docs")).toBeInTheDocument();
    expect(screen.getByText("78.5%")).toBeInTheDocument();
    expect(screen.getByText("Simulado Constitucional #1")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Revisar escólios" })).toHaveAttribute(
      "href",
      "/simulations/sim-1/review",
    );

    // Navigate to contextual syllabus route
    fireEvent.click(screen.getByRole("link", { name: "Ementa" }));
    expect(await screen.findByRole("heading", { name: "Árvore da Ementa" })).toBeInTheDocument();
  });
});
