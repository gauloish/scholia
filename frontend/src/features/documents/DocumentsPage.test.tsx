import { configureApiClient } from "@/api/client";
import type { DocumentRead } from "@/api/generated/types.gen";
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

function makeDoc(overrides: Partial<DocumentRead> = {}): DocumentRead {
  return {
    id: "doc-bib-1",
    exam_id: "exam-1",
    doc_type: "bibliography",
    sha256: "a".repeat(64),
    original_filename: "manual_dir_adm.pdf",
    mime_type: "application/pdf",
    size_bytes: 204800,
    work_title: "Manual de Direito Administrativo",
    author: "Di Pietro",
    board: null,
    exam_year: null,
    page_range_start: null,
    page_range_end: null,
    default_topic_ids: ["t-1"],
    status: "ready",
    total_pages: 120,
    vlm_pages_used: 2,
    error_message: null,
    has_answer_key: false,
    created_at: "2026-12-28T10:00:00Z",
    updated_at: "2026-12-28T10:01:00Z",
    ...overrides,
  };
}

function renderDocumentsRoute() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={["/exams/exam-1/documents"]}>
        <JobProgressProvider>
          <AppRoutes />
        </JobProgressProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("DocumentsPage, duplicate 409 handling, past exam answer key, and chunks modal", () => {
  beforeEach(() => {
    configureApiClient("http://localhost:8000");
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("handles 409 duplicate_document_in_exam, past exam upload with answer key, and chunks modal", async () => {
    let uploadAttempt = 0;
    let reprocessCalled = false;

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
              past_question_count: 0,
              children: [],
            },
          ]),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/api/v1/exams/exam-1/documents/doc-bib-1/chunks")) {
        return new Response(
          JSON.stringify({
            items: [
              {
                id: "chunk-1",
                exam_id: "exam-1",
                document_id: "doc-bib-1",
                chunk_index: 0,
                content: "O **Art. 37, § 6º** consagra a responsabilidade objetiva.",
                content_hash: "b".repeat(64),
                token_count: 14,
                work_title: "Manual de Direito Administrativo",
                author: "Di Pietro",
                chapter: "Capítulo 14",
                section: "14.2",
                page_start: 512,
                page_end: 513,
                is_active: true,
                topic_ids: ["t-1"],
                created_at: "2026-12-28T10:01:00Z",
              },
            ],
            total: 1,
            page: 1,
            page_size: 10,
            total_pages: 1,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/api/v1/exams/exam-1/documents/doc-bib-1/reprocess") && method === "POST") {
        reprocessCalled = true;
        return new Response(
          JSON.stringify({
            document: makeDoc({ status: "pending" }),
            job: { id: "job-reproc-1", job_type: "ingest_bibliography", status: "pending" },
          }),
          { status: 202, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.match(/\/api\/v1\/exams\/exam-1\/documents(\?|$)/) && method === "GET") {
        return new Response(
          JSON.stringify({
            items: [
              makeDoc(),
              makeDoc({
                id: "doc-pq-1",
                doc_type: "past_exam",
                work_title: null,
                original_filename: "prova_cebraspe_2024.pdf",
                board: "Cebraspe",
                exam_year: 2024,
                has_answer_key: true,
              }),
            ],
            total: 2,
            page: 1,
            page_size: 50,
            total_pages: 1,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.match(/\/api\/v1\/exams\/exam-1\/documents(\?|$)/) && method === "POST") {
        uploadAttempt += 1;
        if (uploadAttempt === 1) {
          return new Response(
            JSON.stringify({
              type: "https://scholia.local/errors/duplicate-document-in-exam",
              title: "Duplicate Document",
              status: 409,
              detail: "Duplicate SHA-256 in exam.",
              error_code: "duplicate_document_in_exam",
              instance: "/api/v1/exams/exam-1/documents",
              meta: { existing_document_id: "doc-bib-1" },
            }),
            { status: 409, headers: { "Content-Type": "application/problem+json" } },
          );
        }
        return new Response(
          JSON.stringify({
            document: makeDoc({ id: "doc-pq-2", doc_type: "past_exam", has_answer_key: true }),
            job: { id: "job-pq-2", job_type: "ingest_past_exam", status: "pending" },
          }),
          { status: 202, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(JSON.stringify({}), { status: 200 });
    });

    renderDocumentsRoute();

    expect(await screen.findByText("Manual de Direito Administrativo")).toBeInTheDocument();
    expect(screen.getByText("Com gabarito")).toBeInTheDocument();

    // 1. Inspect chunks modal
    fireEvent.click(screen.getByRole("button", { name: /Ver chunks/i }));
    expect(await screen.findByText("Capítulo 14")).toBeInTheDocument();
    expect(screen.getByText(/Art\. 37, § 6º/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Fechar janela" }));

    // 2. Upload duplicate bibliography -> 409 duplicate_document_in_exam banner + highlight button
    fireEvent.click(screen.getByRole("button", { name: /Enviar documento/i }));
    const mainFile = new File(["%PDF-1.4"], "manual_dir_adm.pdf", { type: "application/pdf" });
    fireEvent.change(screen.getByLabelText(/Arquivo principal/i), {
      target: { files: [mainFile] },
    });
    const submitButtons = screen.getAllByRole("button", { name: /Enviar documento/i });
    const modalSubmit = submitButtons[submitButtons.length - 1];
    if (modalSubmit) {
      fireEvent.click(modalSubmit);
    }

    expect(
      await screen.findByText(/Este arquivo já foi enviado anteriormente para o mesmo exame/i),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Destacar documento existente/i }));

    // 3. Upload past_exam with attached answer_key_file + answer_key_text -> 202 Accepted
    fireEvent.click(screen.getByRole("button", { name: /Enviar documento/i }));
    fireEvent.change(screen.getByLabelText("Tipo de documento *"), {
      target: { value: "past_exam" },
    });
    const examPdf = new File(["%PDF-1.4"], "prova_fgv_2025.pdf", { type: "application/pdf" });
    const gabaritoCsv = new File(["1,A\n2,C\n"], "gabarito.csv", { type: "text/csv" });
    fireEvent.change(screen.getByLabelText(/Arquivo principal/i), {
      target: { files: [examPdf] },
    });
    fireEvent.change(screen.getByLabelText(/Arquivo de gabarito separado/i), {
      target: { files: [gabaritoCsv] },
    });
    fireEvent.change(screen.getByLabelText(/Ou cole o gabarito em texto/i), {
      target: { value: "1-A, 2-C" },
    });
    const submitBtns2 = screen.getAllByRole("button", { name: /Enviar documento/i });
    const modalSubmit2 = submitBtns2[submitBtns2.length - 1];
    if (modalSubmit2) {
      fireEvent.click(modalSubmit2);
    }

    await waitFor(() => {
      expect(uploadAttempt).toBe(2);
    });

    // 4. Reprocess existing bibliography
    fireEvent.click(screen.getAllByRole("button", { name: /Reprocessar/i })[0] as HTMLElement);
    await waitFor(() => {
      expect(reprocessCalled).toBe(true);
    });
  });
});
