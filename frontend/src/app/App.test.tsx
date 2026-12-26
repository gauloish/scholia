import { App } from "@/app/App";
import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

describe("App bootstrap shell", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders health status returned from the backend API", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          status: "ok",
          version: "0.1.0",
          environment: "test",
          checks: {
            database: "not_configured",
            qdrant: "not_configured",
            embedding_config: "not_configured",
          },
        }),
        {
          status: 200,
          headers: { "Content-Type": "application/json" },
        },
      ),
    );

    render(<App />);

    expect(screen.getByText("Scholia")).toBeInTheDocument();
    await waitFor(() => {
      expect(screen.getByText("0.1.0")).toBeInTheDocument();
    });
    expect(screen.getByText("ok")).toBeInTheDocument();
  });

  it("renders an actionable error banner when the API is unreachable", async () => {
    vi.spyOn(globalThis, "fetch").mockRejectedValueOnce(new TypeError("Failed to fetch"));

    render(<App />);

    await waitFor(() => {
      expect(screen.getByText(/API indisponível/i)).toBeInTheDocument();
    });
  });
});
