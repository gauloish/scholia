import type { QuestionCitationRead } from "@/api/generated/types.gen";
import { MarkdownMathRenderer } from "@/components/shared/MarkdownMathRenderer";
import { Badge } from "@/components/ui/badge";
import { BookOpen, ChevronDown, ChevronRight, Info } from "lucide-react";
import { type JSX, useState } from "react";

/**
 * Props accepted by {@link ScholiaCitationCard}.
 */
export interface ScholiaCitationCardProps {
  /**
   * Verifiable bibliographic citation attached to a completed simulation question.
   */
  citation: QuestionCitationRead;
  /**
   * Whether the literal excerpt panel starts expanded.
   */
  defaultExpanded?: boolean;
}

/**
 * Format bibliographic location metadata (chapter, section, and page range) into a concise line.
 *
 * @param {QuestionCitationRead} citation - Citation snapshot fields.
 * @returns {string} Human-readable location string in PT-BR.
 */
export function formatCitationLocation(citation: QuestionCitationRead): string {
  const parts: string[] = [];
  if (citation.chapter) {
    parts.push(citation.chapter);
  }
  if (citation.section) {
    parts.push(citation.section);
  }
  if (citation.page_start !== null) {
    const pageRange =
      citation.page_end !== null && citation.page_end !== citation.page_start
        ? `pp. ${citation.page_start}–${citation.page_end}`
        : `p. ${citation.page_start}`;
    parts.push(pageRange);
  }
  return parts.join(" · ");
}

/**
 * Expandable verifiable scholium citation card displaying work title, author, chapter/section,
 * page numbers, source availability status, and the verified literal bibliographic excerpt.
 *
 * @param {ScholiaCitationCardProps} props - Citation metadata and optional initial expanded flag.
 * @returns {JSX.Element} Interactive collapsible citation card.
 */
export function ScholiaCitationCard({
  citation,
  defaultExpanded = false,
}: ScholiaCitationCardProps): JSX.Element {
  const [expanded, setExpanded] = useState(defaultExpanded);
  const location = formatCitationLocation(citation);
  const scopeLabel =
    !citation.option_label || citation.option_label === "GENERAL"
      ? "Fundamentação geral"
      : `Alternativa ${citation.option_label}`;

  return (
    <div className="rounded-xl border border-slate-200 bg-slate-50/70 transition-colors">
      <button
        type="button"
        aria-expanded={expanded}
        onClick={() => setExpanded((prev) => !prev)}
        className="flex w-full items-start justify-between gap-3 px-4 py-3 text-left cursor-pointer hover:bg-slate-100/70 rounded-xl"
      >
        <div className="flex min-w-0 items-start gap-2.5">
          <BookOpen className="mt-0.5 h-4 w-4 shrink-0 text-slate-600" />
          <div className="min-w-0 space-y-1">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-xs font-semibold text-slate-900">{citation.work_title}</span>
              {citation.author && (
                <span className="text-xs text-slate-600">— {citation.author}</span>
              )}
              <Badge variant="outline" className="text-[11px]">
                {scopeLabel}
              </Badge>
              {!citation.source_available && (
                <Badge variant="secondary" className="text-[11px]">
                  <Info className="h-3 w-3" />
                  Snapshot preservado
                </Badge>
              )}
            </div>
            {location && <p className="text-xs text-slate-500">{location}</p>}
          </div>
        </div>

        <span className="mt-0.5 flex shrink-0 items-center gap-1 text-xs font-medium text-slate-600">
          <span>{expanded ? "Ocultar trecho" : "Ver trecho literal"}</span>
          {expanded ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}
        </span>
      </button>

      {expanded && (
        <div className="border-t border-slate-200/80 px-4 py-3 space-y-2">
          <blockquote className="rounded-lg border-l-2 border-slate-400 bg-white px-3.5 py-2.5">
            <MarkdownMathRenderer
              content={citation.quoted_excerpt}
              className="text-xs text-slate-700"
            />
          </blockquote>
          {!citation.source_available && (
            <p className="text-[11px] text-slate-500">
              A obra original foi removida do acervo do exame; o trecho literal e os metadados desta
              citação permanecem preservados como snapshot imutável.
            </p>
          )}
        </div>
      )}
    </div>
  );
}
