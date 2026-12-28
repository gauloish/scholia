import { configureApiClient } from "@/api/client";
import type { SyllabusTopicNode } from "@/api/generated/types.gen";
import { AppRoutes } from "@/app/App";
import { JobProgressProvider } from "@/components/shared/JobProgressContext";
import {
  buildSiblingSwapPayload,
  collectSubtreeIds,
  flattenSyllabusTree,
} from "@/features/syllabus/syllabusTreeUtils";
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

function makeTree(): SyllabusTopicNode[] {
  return [
    {
      id: "t-root-1",
      parent_id: null,
      code: "1",
      title: "Direito Administrativo",
      description: "Princípios e atos",
      order_index: 0,
      depth: 0,
      direct_chunk_count: 1,
      total_chunk_count: 3,
      past_question_count: 2,
      children: [
        {
          id: "t-child-1",
          parent_id: "t-root-1",
          code: "1.1",
          title: "Responsabilidade Civil",
          description: null,
          order_index: 0,
          depth: 1,
          direct_chunk_count: 2,
          total_chunk_count: 2,
          past_question_count: 2,
          children: [],
        },
      ],
    },
    {
      id: "t-root-2",
      parent_id: null,
      code: "2",
      title: "Direito Constitucional",
      description: null,
      order_index: 1,
      depth: 0,
      direct_chunk_count: 0,
      total_chunk_count: 0,
      past_question_count: 0,
      children: [],
    },
  ];
}

function renderSyllabusRoute() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={["/exams/exam-1/syllabus"]}>
        <JobProgressProvider>
          <AppRoutes />
        </JobProgressProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("Syllabus tree utilities and SyllabusPage UI", () => {
  beforeEach(() => {
    configureApiClient("http://localhost:8000");
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("flattens nested trees, collects subtree IDs, and builds sibling swap payloads", () => {
    const tree = makeTree();
    const flat = flattenSyllabusTree(tree);
    expect(flat.map((n) => n.id)).toEqual(["t-root-1", "t-child-1", "t-root-2"]);
    expect(flat[1]?.pathLabel).toBe("1 Direito Administrativo › 1.1 Responsabilidade Civil");

    const subtree = collectSubtreeIds(tree[0] as SyllabusTopicNode);
    expect(subtree.has("t-root-1")).toBe(true);
    expect(subtree.has("t-child-1")).toBe(true);
    expect(subtree.has("t-root-2")).toBe(false);

    expect(buildSiblingSwapPayload(tree, 0, "up")).toBeNull();
    const swapped = buildSiblingSwapPayload(tree, 0, "down");
    expect(swapped).toEqual([
      { topic_id: "t-root-2", parent_id: null, order_index: 0 },
      { topic_id: "t-root-1", parent_id: null, order_index: 1 },
    ]);
  });

  it("supports creating, editing, reordering, deleting topics and importing syllabus PDF", async () => {
    let tree = makeTree();
    let reorderCalled = false;
    let deletedId: string | null = null;
    let uploadCalled = false;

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
      if (url.endsWith("/api/v1/exams/exam-1/syllabus") && method === "GET") {
        return new Response(JSON.stringify(tree), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/api/v1/exams/exam-1/syllabus/topics") && method === "POST") {
        const raw =
          typeof init?.body === "string"
            ? init.body
            : input instanceof Request
              ? await input.clone().text()
              : "{}";
        const body = JSON.parse(raw) as Record<string, unknown>;
        tree = [
          ...tree,
          {
            id: "t-new",
            parent_id: null,
            code: String(body.code ?? "3"),
            title: String(body.title),
            description: null,
            order_index: 2,
            depth: 0,
            direct_chunk_count: 0,
            total_chunk_count: 0,
            past_question_count: 0,
            children: [],
          },
        ];
        return new Response(JSON.stringify(tree[tree.length - 1]), {
          status: 201,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/v1/exams/exam-1/syllabus/reorder") && method === "POST") {
        reorderCalled = true;
        return new Response(JSON.stringify(tree), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/v1/exams/exam-1/syllabus/topics/t-root-2") && method === "DELETE") {
        deletedId = "t-root-2";
        tree = tree.filter((item) => item.id !== "t-root-2");
        return new Response(null, { status: 204 });
      }
      if (url.endsWith("/api/v1/exams/exam-1/documents") && method === "POST") {
        uploadCalled = true;
        return new Response(
          JSON.stringify({
            document: { id: "doc-syl-1", doc_type: "syllabus", status: "pending" },
            job: { id: "job-syl-1", job_type: "ingest_syllabus", status: "pending" },
          }),
          { status: 202, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(JSON.stringify({}), { status: 200 });
    });

    renderSyllabusRoute();

    expect(await screen.findByText("Direito Administrativo")).toBeInTheDocument();
    expect(screen.getByText("3 chunks")).toBeInTheDocument();
    expect(screen.getByText("Sem bibliografia")).toBeInTheDocument();

    // Create a new root topic
    fireEvent.click(screen.getByRole("button", { name: /Novo tópico raiz/i }));
    fireEvent.change(screen.getByLabelText("Código"), { target: { value: "3" } });
    fireEvent.change(screen.getByLabelText(/Título/i), { target: { value: "Auditoria" } });
    fireEvent.click(screen.getByRole("button", { name: "Criar tópico" }));

    await waitFor(() => {
      expect(screen.getByText("Auditoria")).toBeInTheDocument();
    });

    // Reorder root topic down
    fireEvent.click(
      screen.getByRole("button", { name: /Mover 1 Direito Administrativo para baixo/i }),
    );
    await waitFor(() => {
      expect(reorderCalled).toBe(true);
    });

    // Delete root topic 2
    fireEvent.click(screen.getByRole("button", { name: /Excluir 2 Direito Constitucional/i }));
    await waitFor(() => {
      expect(deletedId).toBe("t-root-2");
      expect(screen.queryByText("Direito Constitucional")).not.toBeInTheDocument();
    });

    // Import syllabus PDF with page range
    fireEvent.click(screen.getByRole("button", { name: /Importar edital/i }));
    const fileInput = screen.getByLabelText(/Arquivo do edital/i);
    const pdfFile = new File(["%PDF-1.4"], "edital.pdf", { type: "application/pdf" });
    fireEvent.change(fileInput, { target: { files: [pdfFile] } });
    fireEvent.change(screen.getByLabelText(/Página inicial/i), { target: { value: "10" } });
    fireEvent.change(screen.getByLabelText(/Página final/i), { target: { value: "15" } });
    fireEvent.click(screen.getByRole("button", { name: /Enviar e extrair ementa/i }));

    await waitFor(() => {
      expect(uploadCalled).toBe(true);
    });
  });
});
