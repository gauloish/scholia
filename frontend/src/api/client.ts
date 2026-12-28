import { client } from "@/api/generated/client.gen";

/**
 * Canonical RFC 9457 Problem Details structure emitted by the Scholia FastAPI backend.
 */
export interface ProblemDetailPayload {
  type: string;
  title: string;
  status: number;
  detail: string;
  error_code: string;
  instance: string;
  request_id?: string | null;
  meta?: Record<string, unknown>;
}

/**
 * Typed application error wrapping an RFC 9457 API failure payload.
 */
export class ApiProblemError extends Error {
  public readonly status: number;
  public readonly errorCode: string;
  public readonly title: string;
  public readonly requestId: string | null;
  public readonly meta: Record<string, unknown>;

  /**
   * Construct an ``ApiProblemError`` from a validated RFC 9457 payload.
   *
   * @param {ProblemDetailPayload} problem - Parsed RFC 9457 JSON body returned by the API.
   */
  constructor(problem: ProblemDetailPayload) {
    super(problem.detail);
    this.name = "ApiProblemError";
    this.status = problem.status;
    this.errorCode = problem.error_code;
    this.title = problem.title;
    this.requestId = problem.request_id ?? null;
    this.meta = problem.meta ?? {};
  }
}

/**
 * Resolve the configured API base URL without trailing slash.
 *
 * @param {string | undefined} [overrideUrl] - Optional explicit URL override for tests.
 * @returns {string} Normalized base URL pointing to the Scholia FastAPI backend.
 */
export function resolveApiBaseUrl(overrideUrl?: string): string {
  const raw = overrideUrl ?? import.meta.env.VITE_API_BASE_URL ?? "http://localhost:8000";
  return raw.replace(/\/+$/, "");
}

/**
 * Configure the generated OpenAPI fetch client with the resolved Scholia API base URL.
 *
 * @param {string | undefined} [overrideUrl] - Optional explicit base URL override.
 * @returns {string} Configured base URL applied to the singleton SDK client.
 */
export function configureApiClient(overrideUrl?: string): string {
  const baseUrl = resolveApiBaseUrl(overrideUrl);
  client.setConfig({ baseUrl });
  return baseUrl;
}

/**
 * Normalize an unknown error response into a structured ``ApiProblemError``.
 *
 * @param {unknown} payload - Raw parsed error payload returned by the generated SDK client.
 * @param {number} [fallbackStatus=500] - HTTP status code used when payload lacks one.
 * @returns {ApiProblemError} Structured error ready for actionable UI alerts.
 */
export function toApiProblemError(payload: unknown, fallbackStatus = 500): ApiProblemError {
  if (payload instanceof ApiProblemError) {
    return payload;
  }

  if (
    typeof payload === "object" &&
    payload !== null &&
    "error_code" in payload &&
    "detail" in payload &&
    typeof (payload as Record<string, unknown>).error_code === "string" &&
    typeof (payload as Record<string, unknown>).detail === "string"
  ) {
    const record = payload as Record<string, unknown>;
    return new ApiProblemError({
      type: typeof record.type === "string" ? record.type : "https://scholia.local/errors/unknown",
      title: typeof record.title === "string" ? record.title : "API Error",
      status: typeof record.status === "number" ? record.status : fallbackStatus,
      detail: record.detail as string,
      error_code: record.error_code as string,
      instance: typeof record.instance === "string" ? record.instance : "",
      request_id: typeof record.request_id === "string" ? record.request_id : null,
      meta:
        typeof record.meta === "object" && record.meta !== null
          ? (record.meta as Record<string, unknown>)
          : {},
    });
  }

  return new ApiProblemError({
    type: "https://scholia.local/errors/unexpected",
    title: "Unexpected API Error",
    status: fallbackStatus,
    detail: "Não foi possível comunicar-se com o servidor do Scholia.",
    error_code: "unexpected_client_error",
    instance: "",
    request_id: null,
    meta: {},
  });
}

const ERROR_CODE_MESSAGES_PT: Record<string, string> = {
  insufficient_bibliography:
    "Um ou mais tópicos selecionados ainda não possuem bibliografia indexada e ativa.",
  budget_exceeded:
    "O teto de gasto configurado (diário ou por job) foi atingido. Consulte o painel de custos.",
  duplicate_document_in_exam: "Este arquivo já foi enviado anteriormente para o mesmo exame.",
  embedding_config_mismatch:
    "O modelo de embeddings no .env diverge do banco vetorial. Execute a reindexação.",
  resource_not_found: "O recurso solicitado não foi encontrado.",
  invalid_state_transition: "Esta operação não é permitida no estado atual do recurso.",
  validation_error: "Os dados informados são inválidos. Revise os campos destacados.",
};

/**
 * Translate an unknown SDK or network error into an actionable PT-BR user-facing message.
 *
 * @param {unknown} error - Thrown error from TanStack Query/Mutation or fetch.
 * @returns {string} Concise Portuguese message suitable for inline error banners.
 */
export function formatApiErrorMessage(error: unknown): string {
  const problem = toApiProblemError(error);
  const mapped = ERROR_CODE_MESSAGES_PT[problem.errorCode];
  if (mapped) {
    return mapped;
  }
  return problem.message || "Ocorreu um erro inesperado ao processar a solicitação.";
}
