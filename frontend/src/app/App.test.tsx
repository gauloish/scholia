import { App } from "@/app/App";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

describe("App shell, health status, and embedding mismatch banner", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    window.history.pushState({}, "", "/");
  });

  it("renders the app shell and operational API health badge", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = typeof input === "string" ? input : input instanceof Request ? input.url : "";
      if (url.includes("/api/v1/health")) {
        return new Response(
          JSON.stringify({
            status: "ok",
            version: "0.12.0",
            environment: "test",
            checks: {
              database: "ok",
              qdrant: "ok",
              embedding_config: "ok",
            },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(
        JSON.stringify({ items: [], total: 0, page: 1, page_size: 20, total_pages: 0 }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    });

    render(<App />);

    expect(screen.getByText("Scholia")).toBeInTheDocument();
    await waitFor(() => {
      expect(screen.getByText(/API operacional · v0\.12\.0/i)).toBeInTheDocument();
    });
    expect(screen.getByRole("heading", { name: "Meus Exames" })).toBeInTheDocument();
  });

  it("renders embedding mismatch alert banner and triggers reindex job", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = typeof input === "string" ? input : input instanceof Request ? input.url : "";
      const method = init?.method ?? (input instanceof Request ? input.method : "GET");

      if (url.includes("/api/v1/health")) {
        return new Response(
          JSON.stringify({
            status: "degraded",
            version: "0.12.0",
            environment: "test",
            checks: {
              database: "ok",
              qdrant: "ok",
              embedding_config: "embedding_config_mismatch",
            },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/api/v1/system/reindex-embeddings") && method === "POST") {
        return new Response(
          JSON.stringify({
            id: "reindex-job-1",
            exam_id: null,
            job_type: "reindex_embeddings",
            status: "pending",
            priority: 0,
            progress_current: 0,
            progress_total: 0,
            stage_code: "queued",
            stage_message: "Reindexação enfileirada.",
            payload_json: {},
            result_json: null,
            error_code: null,
            error_message: null,
            attempts: 0,
            max_attempts: 3,
            next_run_at: "2026-12-28T15:00:00Z",
            locked_by: null,
            locked_at: null,
            heartbeat_at: null,
            cancel_requested: false,
            completed_at: null,
            created_at: "2026-12-28T15:00:00Z",
            updated_at: "2026-12-28T15:00:00Z",
          }),
          { status: 202, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(
        JSON.stringify({ items: [], total: 0, page: 1, page_size: 20, total_pages: 0 }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    });

    render(<App />);

    expect(
      await screen.findByText(/Divergência de configuração de embeddings detectada/i),
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Reindexar embeddings/i }));

    await waitFor(() => {
      expect(
        fetchSpy.mock.calls.some(([req]) => {
          const u = typeof req === "string" ? req : req instanceof Request ? req.url : "";
          return u.includes("/api/v1/system/reindex-embeddings");
        }),
      ).toBe(true);
    });
    expect(await screen.findByText("Jobs em segundo plano")).toBeInTheDocument();
  });

  it("renders an unavailable badge when health endpoint fails", async () => {
    vi.spyOn(globalThis, "fetch").mockRejectedValue(new TypeError("Failed to fetch"));

    render(<App />);

    await waitFor(() => {
      expect(screen.getByText(/API indisponível/i)).toBeInTheDocument();
    });
  });
});
