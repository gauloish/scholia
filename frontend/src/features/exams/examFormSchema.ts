import type { ExamCreate, ExamListItem, ExamRead, ExamUpdate } from "@/api/generated/types.gen";
import { z } from "zod";

/**
 * Client-side Zod validation schema aligned with backend ``ExamCreate`` and ``ExamUpdate``.
 */
export const examFormSchema = z.object({
  name: z
    .string()
    .trim()
    .min(2, "Informe um nome com pelo menos 2 caracteres.")
    .max(200, "O nome deve ter no máximo 200 caracteres."),
  description: z.string().trim().max(2000, "Descrição muito longa.").optional(),
  institution: z.string().trim().max(150, "Máximo de 150 caracteres.").optional(),
  board: z.string().trim().max(150, "Máximo de 150 caracteres.").optional(),
  target_year: z
    .string()
    .trim()
    .refine(
      (val) => {
        if (val === "") {
          return true;
        }
        const parsed = Number(val);
        return Number.isInteger(parsed) && parsed >= 1990 && parsed <= 2100;
      },
      { message: "Informe um ano válido entre 1990 e 2100." },
    ),
  language: z
    .string()
    .trim()
    .min(2, "Informe um código de idioma válido (ex.: pt-BR).")
    .max(16, "Máximo de 16 caracteres."),
  default_question_format: z.enum(["multiple_choice", "true_false"]),
  options_count: z.enum(["4", "5"]),
  wrong_answer_penalty: z
    .string()
    .trim()
    .refine(
      (val) => {
        if (val === "") {
          return false;
        }
        const parsed = Number(val);
        return !Number.isNaN(parsed) && parsed >= 0 && parsed <= 2;
      },
      { message: "A penalidade deve estar entre 0.00 e 2.00." },
    ),
  allow_blank: z.boolean(),
});

/**
 * Form value type inferred from {@link examFormSchema}.
 */
export type ExamFormValues = z.infer<typeof examFormSchema>;

/**
 * Build default form values for creating a new exam or editing an existing one.
 *
 * @param {ExamRead | ExamListItem | null} [exam=null] - Existing exam record when editing.
 * @returns {ExamFormValues} Normalized string/boolean values ready for React Hook Form.
 */
export function buildExamFormDefaults(exam: ExamRead | ExamListItem | null = null): ExamFormValues {
  if (!exam) {
    return {
      name: "",
      description: "",
      institution: "",
      board: "",
      target_year: "",
      language: "pt-BR",
      default_question_format: "multiple_choice",
      options_count: "5",
      wrong_answer_penalty: "0.00",
      allow_blank: true,
    };
  }
  return {
    name: exam.name,
    description: exam.description ?? "",
    institution: exam.institution ?? "",
    board: exam.board ?? "",
    target_year: exam.target_year !== null ? String(exam.target_year) : "",
    language: exam.language,
    default_question_format: exam.default_question_format,
    options_count: exam.options_count === 4 ? "4" : "5",
    wrong_answer_penalty: exam.wrong_answer_penalty,
    allow_blank: exam.allow_blank,
  };
}

/**
 * Convert validated {@link ExamFormValues} into an API {@link ExamCreate} payload.
 *
 * @param {ExamFormValues} values - Validated form values from React Hook Form.
 * @returns {ExamCreate} Canonical payload ready for ``POST /api/v1/exams``.
 */
export function toExamCreatePayload(values: ExamFormValues): ExamCreate {
  const penalty =
    values.default_question_format === "true_false"
      ? Number(values.wrong_answer_penalty).toFixed(2)
      : "0.00";
  return {
    name: values.name.trim(),
    description: values.description?.trim() ? values.description.trim() : null,
    institution: values.institution?.trim() ? values.institution.trim() : null,
    board: values.board?.trim() ? values.board.trim() : null,
    target_year: values.target_year.trim() ? Number(values.target_year.trim()) : null,
    language: values.language.trim(),
    default_question_format: values.default_question_format,
    options_count: values.options_count === "4" ? 4 : 5,
    wrong_answer_penalty: penalty,
    allow_blank: values.allow_blank,
  };
}

/**
 * Convert validated {@link ExamFormValues} into an API {@link ExamUpdate} payload.
 *
 * @param {ExamFormValues} values - Validated form values from React Hook Form.
 * @returns {ExamUpdate} Canonical payload ready for ``PATCH /api/v1/exams/{exam_id}``.
 */
export function toExamUpdatePayload(values: ExamFormValues): ExamUpdate {
  return toExamCreatePayload(values);
}
