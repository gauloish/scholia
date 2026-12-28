import {
  ApiProblemError,
  configureApiClient,
  formatApiErrorMessage,
  resolveApiBaseUrl,
  toApiProblemError,
} from "@/api/client";
import { describe, expect, it } from "vitest";

describe("api client utilities", () => {
  it("normalizes trailing slashes from API base URL and configures client", () => {
    expect(resolveApiBaseUrl("http://localhost:8000///")).toBe("http://localhost:8000");
    expect(resolveApiBaseUrl()).toBe("http://localhost:8000");
    expect(configureApiClient("http://localhost:8000/")).toBe("http://localhost:8000");
  });

  it("parses canonical RFC 9457 payloads into ApiProblemError", () => {
    const error = toApiProblemError({
      type: "https://scholia.local/errors/insufficient-bibliography",
      title: "Insufficient Bibliography Coverage",
      status: 422,
      detail: "Selected topics have no indexed chunks.",
      error_code: "insufficient_bibliography",
      instance: "/api/v1/exams/1/simulations",
      request_id: "req-42",
      meta: { uncovered_topic_ids: ["topic-1"] },
    });

    expect(error).toBeInstanceOf(ApiProblemError);
    expect(error.status).toBe(422);
    expect(error.errorCode).toBe("insufficient_bibliography");
    expect(error.requestId).toBe("req-42");
    expect(error.meta).toEqual({ uncovered_topic_ids: ["topic-1"] });
    expect(toApiProblemError(error)).toBe(error);
    expect(formatApiErrorMessage(error)).toContain("bibliografia indexada");
  });

  it("falls back cleanly for unknown non-RFC9457 error objects", () => {
    const error = toApiProblemError("network down", 503);
    expect(error.status).toBe(503);
    expect(error.errorCode).toBe("unexpected_client_error");
    expect(error.requestId).toBeNull();
    expect(formatApiErrorMessage(error)).toContain("Não foi possível comunicar-se");
  });
});
