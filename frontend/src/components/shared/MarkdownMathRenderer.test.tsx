import { MarkdownMathRenderer } from "@/components/shared/MarkdownMathRenderer";
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

describe("MarkdownMathRenderer", () => {
  it("renders GFM tables, Markdown headings, and KaTeX inline/block formulas", () => {
    const content = [
      "## Teoria do Risco",
      "",
      "A energia segue $E = mc^2$ e a integral abaixo:",
      "",
      "$$",
      "\\int_0^1 x^2\\,dx = \\frac{1}{3}",
      "$$",
      "",
      "| Coluna A | Coluna B |",
      "| :--- | :--- |",
      "| Valor 1 | Valor 2 |",
    ].join("\n");

    const { container } = render(<MarkdownMathRenderer content={content} />);

    expect(screen.getByRole("heading", { name: "Teoria do Risco" })).toBeInTheDocument();
    expect(screen.getByRole("table")).toBeInTheDocument();
    expect(screen.getByText("Valor 1")).toBeInTheDocument();
    expect(screen.getByText("Valor 2")).toBeInTheDocument();

    // KaTeX injects spans with class "katex" for both inline and display equations
    const katexNodes = container.querySelectorAll(".katex");
    expect(katexNodes.length).toBeGreaterThanOrEqual(2);
  });

  it("neutralizes raw HTML tags and prevents XSS script or img injection", () => {
    const malicious =
      'Texto normal <script>window.__xss = true;</script> <img src="x" onerror="alert(1)" />';
    const { container } = render(<MarkdownMathRenderer content={malicious} />);

    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("img")).toBeNull();
    expect(screen.getByText(/Texto normal/)).toBeInTheDocument();
  });
});
