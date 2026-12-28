import { configureApiClient } from "@/api/client";
import type {
  SimulationPlayerDetail,
  SimulationReviewDetail,
  SyllabusTopicNode,
} from "@/api/generated/types.gen";
import { AppRoutes } from "@/app/App";
import { JobProgressProvider } from "@/components/shared/JobProgressContext";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const HEALTH_OK = {
  status: "ok",
  version: "0.14.0",
  environment: "test",
  checks: { database: "ok", qdrant: "ok", embedding_config: "ok" },
};

const EMPTY_JOBS = { items: [], total: 0, page: 1, page_size: 20, total_pages: 0 };

const EXAM_DETAIL = {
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
  stats: {
    topic_count: 2,
    document_count: 1,
    completed_simulation_count: 0,
    average_accuracy_pct: null,
  },
  coverage: {
    total_topics: 2,
    covered_topics: 1,
    uncovered_topics: 1,
    active_chunk_count: 15,
    active_past_question_count: 4,
    coverage_ratio_pct: "50.00",
  },
};

const SYLLABUS_TREE: SyllabusTopicNode[] = [
  {
    id: "t-covered",
    parent_id: null,
    code: "1",
    title: "Direito Administrativo",
    description: null,
    order_index: 0,
    depth: 0,
    direct_chunk_count: 15,
    total_chunk_count: 15,
    past_question_count: 4,
    children: [],
  },
  {
    id: "t-uncovered",
    parent_id: null,
    code: "2",
    title: "Contabilidade Sem Livro",
    description: null,
    order_index: 1,
    depth: 0,
    direct_chunk_count: 0,
    total_chunk_count: 0,
    past_question_count: 0,
    children: [],
  },
];

function makePlayerSim(overrides: Partial<SimulationPlayerDetail> = {}): SimulationPlayerDetail {
  return {
    id: "sim-1",
    exam_id: "exam-1",
    job_id: "job-sim-1",
    title: "Simulado Cebraspe #1",
    status: "ready",
    projection: "player",
    question_format: "true_false",
    options_count: 5,
    wrong_answer_penalty: "1.00",
    allow_blank: true,
    requested_question_count: 2,
    difficulty: "medium",
    use_past_exam_style: true,
    selected_topic_ids: ["t-covered"],
    time_limit_minutes: 20,
    started_at: null,
    submitted_at: null,
    elapsed_seconds: null,
    correct_count: null,
    wrong_count: null,
    blank_count: null,
    raw_score: null,
    net_score: null,
    percentage: null,
    created_at: "2026-12-28T10:00:00Z",
    updated_at: "2026-12-28T10:00:00Z",
    questions: [
      {
        id: "q-1",
        topic_id: "t-covered",
        topic_title_snapshot: "Direito Administrativo",
        order_index: 0,
        question_type: "true_false",
        difficulty: "medium",
        stem: "A responsabilidade civil do Estado é **objetiva** conforme o Art. 37, § 6º.",
        options: [
          { label: "TRUE", text: "Certo" },
          { label: "FALSE", text: "Errado" },
        ],
        selected_answer: null,
        flagged_for_review: false,
      },
      {
        id: "q-2",
        topic_id: "t-covered",
        topic_title_snapshot: "Direito Administrativo",
        order_index: 1,
        question_type: "true_false",
        difficulty: "hard",
        stem: "O direito de regresso exige dolo ou culpa do agente público.",
        options: [
          { label: "TRUE", text: "Certo" },
          { label: "FALSE", text: "Errado" },
        ],
        selected_answer: null,
        flagged_for_review: false,
      },
    ],
    ...overrides,
  };
}

function makeReviewSim(): SimulationReviewDetail {
  return {
    id: "sim-1",
    exam_id: "exam-1",
    job_id: "job-sim-1",
    title: "Simulado Cebraspe #1",
    status: "completed",
    projection: "review",
    question_format: "true_false",
    options_count: 5,
    wrong_answer_penalty: "1.00",
    allow_blank: true,
    requested_question_count: 2,
    difficulty: "medium",
    use_past_exam_style: true,
    selected_topic_ids: ["t-covered"],
    time_limit_minutes: 20,
    started_at: "2026-12-28T10:05:00Z",
    submitted_at: "2026-12-28T10:10:00Z",
    elapsed_seconds: 300,
    correct_count: 0,
    wrong_count: 1,
    blank_count: 1,
    raw_score: "-1.00",
    net_score: "0.00",
    percentage: "0.00",
    created_at: "2026-12-28T10:00:00Z",
    updated_at: "2026-12-28T10:10:00Z",
    questions: [
      {
        id: "q-1",
        topic_id: "t-covered",
        topic_title_snapshot: "Direito Administrativo",
        order_index: 0,
        question_type: "true_false",
        difficulty: "medium",
        stem: "A responsabilidade civil do Estado é **objetiva** conforme o Art. 37, § 6º.",
        options: [
          { label: "TRUE", text: "Certo", explanation: "Correto segundo o risco administrativo." },
          { label: "FALSE", text: "Errado", explanation: "Incorreto; não exige culpa estatal." },
        ],
        correct_answer: "TRUE",
        general_scholium: "O Art. 37, § 6º consagra a teoria do risco administrativo.",
        refinement_rounds: 1,
        selected_answer: "FALSE",
        flagged_for_review: true,
        is_correct: false,
        score_delta: "-1.00",
        citations: [
          {
            id: "cit-1",
            chunk_id: "chunk-1",
            source_available: true,
            option_label: "GENERAL",
            quoted_excerpt: "As pessoas jurídicas de direito público respondem objetivamente.",
            work_title: "Curso de Direito Administrativo",
            author: "Di Pietro",
            chapter: "Capítulo 14",
            section: "14.2",
            page_start: 512,
            page_end: 513,
          },
        ],
      },
      {
        id: "q-2",
        topic_id: "t-covered",
        topic_title_snapshot: "Direito Administrativo",
        order_index: 1,
        question_type: "true_false",
        difficulty: "hard",
        stem: "O direito de regresso exige dolo ou culpa do agente público.",
        options: [
          { label: "TRUE", text: "Certo", explanation: "A ação regressiva é subjetiva." },
          { label: "FALSE", text: "Errado", explanation: "Errado; dolo ou culpa são exigidos." },
        ],
        correct_answer: "TRUE",
        general_scholium: "A responsabilidade regressiva do agente é subjetiva.",
        refinement_rounds: 0,
        selected_answer: null,
        flagged_for_review: false,
        is_correct: null,
        score_delta: "0.00",
        citations: [
          {
            id: "cit-2",
            chunk_id: null,
            source_available: false,
            option_label: "TRUE",
            quoted_excerpt: "Assegurado o direito de regresso nos casos de dolo ou culpa.",
            work_title: "Manual Removido",
            author: null,
            chapter: "Cap. 2",
            section: null,
            page_start: 44,
            page_end: 44,
          },
        ],
      },
    ],
  };
}

function renderRoute(initialEntry: string) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[initialEntry]}>
        <JobProgressProvider>
          <AppRoutes />
        </JobProgressProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("Simulations UI (Configurator, Player, and Scholia Review)", () => {
  beforeEach(() => {
    configureApiClient("http://localhost:8000");
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("blocks uncovered topics visually, handles 429 budget_exceeded, and creates simulation", async () => {
    let postCount = 0;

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
        return new Response(JSON.stringify(SYLLABUS_TREE), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/v1/exams/exam-1/simulations") && method === "POST") {
        postCount += 1;
        if (postCount === 1) {
          return new Response(
            JSON.stringify({
              type: "https://scholia.local/errors/budget-exceeded",
              title: "Budget Exceeded",
              status: 429,
              detail: "Daily cap reached.",
              error_code: "budget_exceeded",
              instance: "/api/v1/exams/exam-1/simulations",
            }),
            { status: 429, headers: { "Content-Type": "application/problem+json" } },
          );
        }
        return new Response(
          JSON.stringify({
            simulation: makePlayerSim({ status: "generating" }),
            job: { id: "job-sim-1", job_type: "generate_simulation", status: "pending" },
          }),
          { status: 202, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/api/v1/exams/exam-1/simulations") && method === "GET") {
        return new Response(
          JSON.stringify({ items: [], total: 0, page: 1, page_size: 5, total_pages: 0 }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/api/v1/exams/exam-1")) {
        return new Response(JSON.stringify(EXAM_DETAIL), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(JSON.stringify({}), { status: 200 });
    });

    renderRoute("/exams/exam-1/simulations/new?topics=t-covered,t-uncovered");

    expect(await screen.findByText("Direito Administrativo")).toBeInTheDocument();
    expect(screen.getByText("Sem bibliografia")).toBeInTheDocument();

    const checkboxes = screen.getAllByRole("checkbox");
    // Topic 1 (covered) preselected & enabled; Topic 2 (uncovered) disabled & unchecked
    expect(checkboxes[0]).toBeEnabled();
    expect(checkboxes[0]).toBeChecked();
    expect(checkboxes[1]).toBeDisabled();
    expect(checkboxes[1]).not.toBeChecked();

    // Direct link to /documents on uncovered topic
    expect(screen.getByRole("link", { name: "Enviar livro" })).toHaveAttribute(
      "href",
      "/exams/exam-1/documents",
    );

    // 1st submit -> 429 budget_exceeded alert + link to /costs
    fireEvent.click(screen.getByRole("button", { name: /Gerar simulado fundamentado/i }));
    expect(
      await screen.findByRole("link", { name: /Abrir Painel de Custos LLM/i }),
    ).toHaveAttribute("href", "/costs");

    // 2nd submit -> 202 Accepted
    fireEvent.click(screen.getByRole("button", { name: /Gerar simulado fundamentado/i }));
    await waitFor(() => {
      expect(postCount).toBe(2);
    });
  });

  it("executes ready -> start -> autosave -> blank clear -> submit -> review transition", async () => {
    let simState: SimulationPlayerDetail | SimulationReviewDetail = makePlayerSim({
      status: "ready",
    });
    const savedBodies: Array<Record<string, unknown>> = [];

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
      if (url.includes("/api/v1/simulations/sim-1/start") && method === "POST") {
        simState = makePlayerSim({
          status: "in_progress",
          started_at: new Date().toISOString(),
        });
        return new Response(JSON.stringify(simState), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/v1/simulations/sim-1/answers/") && method === "PUT") {
        const raw =
          typeof init?.body === "string"
            ? init.body
            : input instanceof Request
              ? await input.clone().text()
              : "{}";
        const body = JSON.parse(raw) as Record<string, unknown>;
        savedBodies.push(body);
        return new Response(
          JSON.stringify({
            question_id: "q-1",
            selected_answer: body.selected_answer ?? null,
            flagged_for_review: Boolean(body.flagged_for_review),
            answered_at: new Date().toISOString(),
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/api/v1/simulations/sim-1/submit") && method === "POST") {
        simState = makeReviewSim();
        return new Response(JSON.stringify(simState), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/v1/simulations/sim-1") && method === "GET") {
        return new Response(JSON.stringify(simState), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(JSON.stringify({}), { status: 200 });
    });

    renderRoute("/simulations/sim-1/take");

    // Pre-start briefing card
    expect(await screen.findByText("Pronto para execução")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Iniciar simulado/i }));

    // Active player renders Q1
    expect(await screen.findByText(/Questão 1 de 2/i)).toBeInTheDocument();

    // Select FALSE -> autosaves via PUT
    const radios = screen.getAllByRole("radio");
    fireEvent.click(radios[1] as HTMLElement);
    await waitFor(() => {
      expect(savedBodies[0]).toEqual({ selected_answer: "FALSE", flagged_for_review: false });
    });

    // Flag for review -> autosaves
    fireEvent.click(screen.getByRole("button", { name: /Marcar revisão/i }));
    await waitFor(() => {
      expect(savedBodies[1]).toEqual({ selected_answer: "FALSE", flagged_for_review: true });
    });

    // Clear to blank on Q2 after selecting TRUE
    fireEvent.click(screen.getByRole("button", { name: "Próxima" }));
    expect(screen.getByText(/Questão 2 de 2/i)).toBeInTheDocument();
    const q2Radios = screen.getAllByRole("radio");
    fireEvent.click(q2Radios[0] as HTMLElement);
    fireEvent.click(await screen.findByRole("button", { name: /Deixar em branco/i }));
    await waitFor(() => {
      expect(savedBodies[savedBodies.length - 1]).toEqual({
        selected_answer: null,
        flagged_for_review: false,
      });
    });

    // Submit via confirmation modal -> navigates to /review
    fireEvent.click(screen.getByRole("button", { name: /Revisar e enviar/i }));
    fireEvent.click(screen.getByRole("button", { name: /Confirmar envio/i }));

    // Review screen displays Cebraspe negative raw_score diagnostic, filters, and expandable scholia!
    expect(await screen.findByText("Nota líquida")).toBeInTheDocument();
    expect(screen.getByText("Nota bruta: -1.00")).toBeInTheDocument();
    expect(screen.getByText("Snapshot preservado")).toBeInTheDocument();

    // Expand verifiable citation card
    const expandButtons = screen.getAllByRole("button", { name: /Ver trecho literal/i });
    fireEvent.click(expandButtons[0] as HTMLElement);
    expect(
      await screen.findByText(/As pessoas jurídicas de direito público respondem objetivamente/i),
    ).toBeInTheDocument();
    expect(screen.getByText("Capítulo 14 · 14.2 · pp. 512–513")).toBeInTheDocument();

    // Filter to only wrong questions (hides Q2)
    fireEvent.click(screen.getByRole("button", { name: /Erradas \(1\)/i }));
    expect(screen.queryByText(/direito de regresso exige dolo ou culpa/i)).not.toBeInTheDocument();
  });
});
