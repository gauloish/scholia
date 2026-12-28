import { cn } from "@/lib/utils";
import "katex/dist/katex.min.css";
import type { JSX } from "react";
import ReactMarkdown from "react-markdown";
import rehypeKatex from "rehype-katex";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";

/**
 * Props accepted by {@link MarkdownMathRenderer}.
 */
export interface MarkdownMathRendererProps {
  /**
   * Raw Markdown and LaTeX source text to render safely without raw HTML execution.
   */
  content: string;
  /**
   * Optional Tailwind utility classes applied to the outer container.
   */
  className?: string;
}

/**
 * Render academic Markdown (GFM tables, lists, code) and LaTeX/KaTeX equations safely.
 *
 * Intentionally omits ``rehype-raw`` so raw HTML tags extracted from external PDFs are never
 * injected as executable DOM elements (XSS protection per ``RNF-07``).
 *
 * @param {MarkdownMathRendererProps} props - Component properties containing Markdown content.
 * @returns {JSX.Element} Sanitized academic content container with KaTeX math rendering.
 */
export function MarkdownMathRenderer({
  content,
  className,
}: MarkdownMathRendererProps): JSX.Element {
  return (
    <div
      className={cn(
        "scholia-markdown max-w-none space-y-3 text-sm leading-relaxed text-slate-800",
        "[&_h1]:text-xl [&_h1]:font-semibold [&_h1]:text-slate-900",
        "[&_h2]:text-lg [&_h2]:font-semibold [&_h2]:text-slate-900",
        "[&_h3]:text-base [&_h3]:font-semibold [&_h3]:text-slate-900",
        "[&_ul]:list-disc [&_ul]:pl-5 [&_ol]:list-decimal [&_ol]:pl-5",
        "[&_blockquote]:border-l-2 [&_blockquote]:border-slate-300 [&_blockquote]:pl-3 [&_blockquote]:italic [&_blockquote]:text-slate-600",
        "[&_code]:rounded [&_code]:bg-slate-100 [&_code]:px-1.5 [&_code]:py-0.5 [&_code]:font-mono [&_code]:text-xs",
        "[&_pre]:overflow-x-auto [&_pre]:rounded-lg [&_pre]:bg-slate-900 [&_pre]:p-3 [&_pre]:text-slate-100 [&_pre_code]:bg-transparent [&_pre_code]:p-0",
        "[&_table]:w-full [&_table]:border-collapse [&_table]:text-left [&_table]:text-xs",
        "[&_th]:border [&_th]:border-slate-200 [&_th]:bg-slate-50 [&_th]:px-3 [&_th]:py-2 [&_th]:font-semibold",
        "[&_td]:border [&_td]:border-slate-200 [&_td]:px-3 [&_td]:py-2",
        className,
      )}
    >
      <ReactMarkdown
        remarkPlugins={[remarkGfm, remarkMath]}
        rehypePlugins={[rehypeKatex]}
        skipHtml={false}
      >
        {content}
      </ReactMarkdown>
    </div>
  );
}
