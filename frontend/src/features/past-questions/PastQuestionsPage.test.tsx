import { configureApiClient } from "@/api/client";
import type { PastQuestionRead } from "@/api/generated/types.gen";
import { AppRoutes } from "@/app/App";
import { JobProgressProvider } from "@/components/shared/JobProgressContext";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const HEALTH_OK = {
  status: "ok",
  version: "0.13.0",
  environment: "test",
  checks: { database: "ok", qdrant: "ok", embedding_config: "ok" },
};

const EMPTY_JOBS = { items: [], total: 0, page: 1, page_size: 20, total_pages: 0 };

function makePastQuestion(overrides: Partial<PastQuestionRead> = {}): PastQuestionRead {
  return {
    id: "pq-1",
    exam_id: "exam-1",
    document_id: "doc-pq-1",
    question_number: "12",
    question_type: "multiple_choice",
    stem: "Sobre o Art. 37 da Constituição Federal, assinale a correta:",
    options: [
      { label: "A", text: "Legalidade e impessoalidade." },
      { label: "B", text: "Arbitrariedade administrativa." },
    ],
    correct_answer: "A",
    board: "FGV",
    exam_year: 2024,
    page_number: 5,
    has_visual_dependency: true,
    derived_image_keys: [],
    is_active: true,
    topic_ids: ["t-1"],
    created_at: "2026-12-28T10:00:00Z",
    updated_at: "2026-12-28T10:00:00Z",
    ...overrides,
  };
}

function renderPastQuestionsRoute() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={["/exams/exam-1/past-questions"]}>
        <JobProgressProvider>
          <AppRoutes />
        </JobProgressProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("PastQuestionsPage curation UI (filters, is_active toggle, edit, delete)", () => {
  beforeEach(() => {
    configureApiClient("http://localhost:8000");
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("toggles is_active, edits question stem/answer, and deletes a question", async () => {
    let items: PastQuestionRead[] = [makePastQuestion()];
    let lastPatchBody: Record<string, unknown> | null = null;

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
      if (url.includes("/api/v1/exams/exam-1/syllabus")) {
        return new Response(
          JSON.stringify([
            {
              id: "t-1",
              parent_id: null,
              code: "1",
              title: "Direito Administrativo",
              description: null,
              order_index: 0,
              depth: 0,
              direct_chunk_count: 1,
              total_chunk_count: 1,
              past_question_count: 1,
              children: [],
            },
          ]),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.match(/\/api\/v1\/exams\/exam-1\/past-questions(\?|$)/) && method === "GET") {
        return new Response(
          JSON.stringify({
            items,
            total: items.length,
            page: 1,
            page_size: 15,
            total_pages: items.length > 0 ? 1 : 0,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/api/v1/exams/exam-1/past-questions/pq-1") && method === "PATCH") {
        const raw =
          typeof init?.body === "string"
            ? init.body
            : input instanceof Request
              ? await input.clone().text()
              : "{}";
        lastPatchBody = JSON.parse(raw) as Record<string, unknown>;
        items = items.map((q) =>
          q.id === "pq-1"
            ? {
                ...q,
                ...(typeof lastPatchBody?.is_active === "boolean"
                  ? { is_active: lastPatchBody.is_active }
                  : {}),
                ...(typeof lastPatchBody?.stem === "string" ? { stem: lastPatchBody.stem } : {}),
                ...(typeof lastPatchBody?.correct_answer === "string"
                  ? { correct_answer: lastPatchBody.correct_answer }
                  : {}),
              }
            : q,
        );
        return new Response(JSON.stringify(items[0]), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/v1/exams/exam-1/past-questions/pq-1") && method === "DELETE") {
        items = [];
        return new Response(null, { status: 204 });
      }
      return new Response(JSON.stringify({}), { status: 200 });
    });

    renderPastQuestionsRoute();

    expect(
      await screen.findByText(/Sobre o Art\. 37 da Constituição Federal/i),
    ).toBeInTheDocument();
    expect(screen.getByText("Dependência visual")).toBeInTheDocument();
    expect(screen.getByText("Gabarito: A")).toBeInTheDocument();

    // 1. Toggle is_active -> false
    fireEvent.click(screen.getByRole("button", { name: /Desativar questão 12/i }));
    await waitFor(() => {
      expect(lastPatchBody).toEqual({ is_active: false });
      expect(screen.getByText("Inativa")).toBeInTheDocument();
    });

    // 2. Edit stem & official answer via curation dialog
    fireEvent.click(screen.getByRole("button", { name: /Editar questão 12/i }));
    fireEvent.change(screen.getByLabelText("Enunciado *"), {
      target: { value: "Enunciado revisado na curadoria leve do Art. 37." },
    });
    fireEvent.change(screen.getByLabelText(/Gabarito oficial/i), {
      target: { value: "B" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Salvar curadoria" }));

    await waitFor(() => {
      expect(
        screen.getByText("Enunciado revisado na curadoria leve do Art. 37."),
      ).toBeInTheDocument();
      expect(screen.getByText("Gabarito: B")).toBeInTheDocument();
    });

    // 3. Delete past question
    fireEvent.click(screen.getByRole("button", { name: /Excluir questão 12/i }));
    await waitFor(() => {
      expect(screen.getByText(/Nenhuma questão encontrada/i)).toBeInTheDocument();
    });
  });
});
