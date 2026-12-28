from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import fitz
import pytest
from PIL import Image
from tests.fakes.llm import FakeLLMGateway
from tests.fakes.storage import InMemoryStorageService

from scholia.core.config import Settings
from scholia.core.errors import InvalidPageRangeError, UnsupportedMediaTypeError
from scholia.modules.ingestion.parsers.hybrid_pdf_parser import (
    HybridDocumentParser,
    format_table_as_markdown,
)
from scholia.modules.ingestion.parsers.protocol import ParseOptions
from scholia.modules.ingestion.parsers.text_parser import (
    decode_text_bytes,
    extract_markdown_toc,
    parse_text_file,
)
from scholia.modules.ingestion.parsers.triage import (
    TriageThresholds,
    evaluate_page_triage,
    should_abort_for_vlm_limit,
)
from scholia.modules.jobs.errors import JobExecutionError


def _make_png_bytes(width: int, height: int, color: tuple[int, int, int]) -> bytes:
    """Create a solid RGB PNG image in memory for synthetic PDF fixtures."""
    import io

    img = Image.new("RGB", (width, height), color=color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _create_clean_body_text(label: str) -> str:
    return (
        f"{label} — Direito Administrativo e Constitucional aplicado aos concursos públicos. "
        "O Art. 37, § 6º da Constituição Federal estabelece a responsabilidade civil objetiva "
        "das pessoas jurídicas de direito público e das de direito privado prestadoras de "
        "serviços públicos pelos danos que seus agentes causarem a terceiros."
    )


# ---------------------------------------------------------------------------
# Deterministic Triage Rules (T1, T2, T3) & VLM Limit Policy
# ---------------------------------------------------------------------------


def test_triage_rules_t1_t2_t3_and_clean_pages() -> None:
    clean = evaluate_page_triage(_create_clean_body_text("Página limpa"), image_area_ratio=0.10)
    assert clean.flagged is False
    assert clean.reasons == ()

    # Short text without big image (e.g. chapter cover) must NOT trigger T1
    cover = evaluate_page_triage("Capítulo 1 — Introdução", image_area_ratio=0.10)
    assert cover.flagged is False

    # T1: Low text density + >= 35% image area
    scanned = evaluate_page_triage("pág 1", image_area_ratio=0.60)
    assert scanned.flagged is True
    assert "T1_low_density_scanned" in scanned.reasons

    # T2: Corrupted CID markers, U+FFFD, or Unicode PUA math glyphs (> 5%)
    cid_page = evaluate_page_triage("(cid:12) (cid:13) (cid:14) texto normal aqui")
    assert cid_page.flagged is True
    assert "T2_corrupted_glyphs" in cid_page.reasons

    pua_page = evaluate_page_triage("\ue001\ue002\ue003\ufffd fórmula matemática básica")
    assert pua_page.flagged is True
    assert "T2_corrupted_glyphs" in pua_page.reasons

    # T3: > 20 non-empty lines with > 40% having <= 2 useful chars
    verticalized = "\n".join(["a"] * 12 + ["Linha normal de texto válido"] * 12)
    degen = evaluate_page_triage(verticalized)
    assert degen.flagged is True
    assert "T3_degenerate_layout" in degen.reasons

    # <= 20 lines does not trigger T3
    short_list = "\n".join(["1"] * 15)
    assert "T3_degenerate_layout" not in evaluate_page_triage(short_list).reasons

    thresholds = TriageThresholds.from_settings(
        Settings(app_env="test", pdf_min_chars_per_page=100, pdf_max_corrupted_char_ratio=0.02)
    )
    assert thresholds.min_chars_per_page == 100
    assert thresholds.max_corrupted_char_ratio == 0.02


def test_vlm_abort_policy_thresholds() -> None:
    # >= 70% flagged AND > max_vlm_pages -> abort
    assert should_abort_for_vlm_limit(flagged_count=16, target_page_count=20, max_vlm_pages=15)
    # Within max_vlm_pages even if 100% scanned -> allow VLM processing
    assert not should_abort_for_vlm_limit(flagged_count=10, target_page_count=10, max_vlm_pages=15)
    # Exceeds max_vlm_pages, but < 70% of target pages -> skip excess pages instead of aborting
    assert not should_abort_for_vlm_limit(flagged_count=16, target_page_count=40, max_vlm_pages=15)
    assert not should_abort_for_vlm_limit(flagged_count=0, target_page_count=0, max_vlm_pages=15)


# ---------------------------------------------------------------------------
# Text & Markdown Parser
# ---------------------------------------------------------------------------


def test_text_and_markdown_parser_encoding_toc_and_page_range(tmp_path: Path) -> None:
    md_content = (
        "\ufeff# Direito Administrativo\r\n\r\n"
        "## Atos Administrativos\r\n"
        "```python\r\n"
        "# Heading inside fenced code must be ignored\r\n"
        "```\r\n"
        "~~~\r\n"
        "## Another ignored heading\r\n"
        "~~~\r\n"
        "### Atributos\r\n"
        "Presunção de legitimidade.\r\n"
    )
    md_path = tmp_path / "manual.md"
    md_path.write_bytes(md_content.encode("utf-8"))

    parsed = parse_text_file(md_path, "text/markdown", ParseOptions())
    assert parsed.total_pages == 1
    assert parsed.toc == [
        (1, "Direito Administrativo", 1),
        (2, "Atos Administrativos", 1),
        (3, "Atributos", 1),
    ]
    assert len(parsed.pages) == 1
    assert "\r" not in parsed.pages[0].markdown
    assert not parsed.pages[0].markdown.startswith("\ufeff")

    # Latin-1 fallback decoding
    latin_bytes = "Constituição - § 6º".encode("latin-1")
    assert "Constituição" in decode_text_bytes(latin_bytes)

    # Plain text produces empty TOC
    txt_path = tmp_path / "notes.txt"
    txt_path.write_text("# Not a markdown TOC\nConteúdo simples.", encoding="utf-8")
    parsed_txt = parse_text_file(txt_path, "text/plain", ParseOptions())
    assert parsed_txt.toc == []
    assert extract_markdown_toc("Texto sem headings") == []

    # Invalid page range on 1-page text file
    with pytest.raises(InvalidPageRangeError):
        parse_text_file(txt_path, "text/plain", ParseOptions(page_start=2, page_end=2))


def test_format_table_as_markdown_edge_cases() -> None:
    assert format_table_as_markdown([]) is None
    assert format_table_as_markdown([["Only header", "Col 2"]]) is None
    assert format_table_as_markdown([["Single col"], ["Row 2"]]) is None
    md = format_table_as_markdown(
        [
            ["Disciplina", "Peso | Nota"],
            ["Direito", "2.0"],
            [None, None],
        ]
    )
    assert md is not None
    assert "| Disciplina | Peso \\| Nota |" in md
    assert "| --- | --- |" in md
    assert "| Direito | 2.0 |" in md


# ---------------------------------------------------------------------------
# HybridDocumentParser — Multi-Column, Tables, TOC, Page Range & Images
# ---------------------------------------------------------------------------


async def test_hybrid_parser_two_column_reading_order(tmp_path: Path) -> None:
    pdf_path = tmp_path / "two_col_exam.pdf"
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)  # A4 portrait

    # Full-width top header
    page.insert_textbox(
        fitz.Rect(40, 30, 555, 70),
        "PROVA OBJETIVA FGV 2025 - CADERNO AZUL DE CONHECIMENTOS",
        fontsize=12,
    )
    # Left column: Q1 above Q2
    page.insert_textbox(
        fitz.Rect(40, 100, 275, 250),
        "QUESTAO 1: Sobre os principios constitucionais da administracao publica "
        "previstos no artigo 37 caput da Constituicao Federal.",
        fontsize=10,
    )
    page.insert_textbox(
        fitz.Rect(40, 280, 275, 430),
        "QUESTAO 2: A respeito do controle de constitucionalidade concentrado "
        "exercido pelo Supremo Tribunal Federal.",
        fontsize=10,
    )
    # Right column: Q3 above Q4 (vertically overlapping left column!)
    page.insert_textbox(
        fitz.Rect(320, 100, 555, 250),
        "QUESTAO 3: Acerca da Lei de Responsabilidade Fiscal e dos limites "
        "de despesa com pessoal na Uniao e nos Estados.",
        fontsize=10,
    )
    page.insert_textbox(
        fitz.Rect(320, 280, 555, 430),
        "QUESTAO 4: No tocante aos contratos administrativos regidos pela "
        "Lei 14.133 de 2021 e suas clausulas exorbitantes.",
        fontsize=10,
    )
    # Full-width footer
    page.insert_textbox(
        fitz.Rect(40, 760, 555, 800),
        "RODAPE FINAL DO CADERNO DE PROVAS",
        fontsize=10,
    )
    doc.save(pdf_path)
    doc.close()

    parser = HybridDocumentParser(settings=Settings(app_env="test"))
    parsed = await parser.parse(pdf_path, "application/pdf", uuid4(), ParseOptions())

    assert parsed.total_pages == 1
    assert parsed.vlm_pages_used == 0
    md = parsed.pages[0].markdown
    positions = [
        md.index("PROVA OBJETIVA"),
        md.index("QUESTAO 1"),
        md.index("QUESTAO 2"),
        md.index("QUESTAO 3"),
        md.index("QUESTAO 4"),
        md.index("RODAPE FINAL"),
    ]
    assert positions == sorted(positions)


async def test_hybrid_parser_pdfplumber_dense_table_extraction(tmp_path: Path) -> None:
    pdf_path = tmp_path / "dense_table.pdf"
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)

    page.insert_text(
        (50, 60), "Quadro resumo das disciplinas cobradas no edital vigente:", fontsize=11
    )

    # Draw an explicit 3x3 ruled table grid for pdfplumber detection
    col_x = [50, 230, 380, 520]
    row_y = [100, 130, 160, 190]
    shape = page.new_shape()
    for y in row_y:
        shape.draw_line((col_x[0], y), (col_x[-1], y))
    for x in col_x:
        shape.draw_line((x, row_y[0]), (x, row_y[-1]))
    shape.finish(color=(0, 0, 0), width=1)
    shape.commit()

    grid_text = [
        ["Disciplina", "Questoes", "Peso"],
        ["Direito Publico", "20", "2"],
        ["Tecnologia", "15", "1"],
    ]
    for r_idx, row in enumerate(grid_text):
        for c_idx, cell in enumerate(row):
            page.insert_text((col_x[c_idx] + 8, row_y[r_idx] + 20), cell, fontsize=10)

    page.insert_text(
        (50, 240),
        "Observacao: todos os itens possuem carater eliminatorio e classificatorio no certame.",
        fontsize=10,
    )
    doc.save(pdf_path)
    doc.close()

    parser = HybridDocumentParser(settings=Settings(app_env="test"))
    parsed = await parser.parse(
        pdf_path,
        "application/pdf",
        uuid4(),
        ParseOptions(prefer_dense_tables=True),
    )
    md = parsed.pages[0].markdown
    assert "| Disciplina | Questoes | Peso |" in md
    assert "| --- | --- | --- |" in md
    assert "| Direito Publico | 20 | 2 |" in md
    assert "| Tecnologia | 15 | 1 |" in md
    # Verify table appears between introductory text and observation without duplicating cells
    assert md.index("Quadro resumo") < md.index("| Disciplina |") < md.index("Observacao:")
    assert md.count("Direito Publico") == 1


async def test_hybrid_parser_toc_page_range_and_selective_image_extraction(tmp_path: Path) -> None:
    pdf_path = tmp_path / "toc_and_images.pdf"
    doc = fitz.open()

    repeated_logo_png = _make_png_bytes(200, 200, (10, 20, 30))
    small_icon_png = _make_png_bytes(50, 50, (200, 10, 10))
    unique_figure_png = _make_png_bytes(240, 200, (20, 140, 40))

    # Insert repeated logo xref once via page 1, then reuse same xref on pages 2 and 3
    page1 = doc.new_page(width=595, height=842)
    page1.insert_textbox(fitz.Rect(40, 40, 550, 180), _create_clean_body_text("Pagina 1"))
    logo_xref = page1.insert_image(fitz.Rect(40, 200, 120, 280), stream=repeated_logo_png)
    page1.insert_image(fitz.Rect(150, 200, 190, 240), stream=small_icon_png)

    page2 = doc.new_page(width=595, height=842)
    page2.insert_textbox(fitz.Rect(40, 40, 550, 180), _create_clean_body_text("Pagina 2"))
    page2.insert_image(fitz.Rect(40, 200, 120, 280), xref=logo_xref)
    page2.insert_image(fitz.Rect(200, 200, 360, 340), stream=unique_figure_png)

    page3 = doc.new_page(width=595, height=842)
    page3.insert_textbox(fitz.Rect(40, 40, 550, 180), _create_clean_body_text("Pagina 3"))
    page3.insert_image(fitz.Rect(40, 200, 120, 280), xref=logo_xref)

    doc.set_toc(
        [
            [1, "Capitulo 1", 1],
            [2, "Secao 1.1", 2],
            [1, "Capitulo 2", 3],
        ]
    )
    doc.save(pdf_path)
    doc.close()

    storage = InMemoryStorageService()
    parser = HybridDocumentParser(settings=Settings(app_env="test"), storage=storage)
    doc_id = uuid4()

    # Full range: repeated logo (3/3 pages > 50%) and small 50x50 icon must be ignored;
    # only the unique 240x200 diagram on page 2 should be persisted as a derived PNG.
    full = await parser.parse(
        pdf_path, "application/pdf", doc_id, ParseOptions(extract_images=True)
    )
    assert full.total_pages == 3
    assert full.toc == [(1, "Capitulo 1", 1), (2, "Secao 1.1", 2), (1, "Capitulo 2", 3)]
    assert full.pages[0].extracted_image_keys == []
    assert len(full.pages[1].extracted_image_keys) == 1
    assert full.pages[1].extracted_image_keys[0].endswith("page_2_img_1.png")
    assert await storage.exists(full.pages[1].extracted_image_keys[0])
    assert full.pages[2].extracted_image_keys == []

    # Restricted page_range [2, 3]
    sliced = await parser.parse(
        pdf_path,
        "application/pdf",
        doc_id,
        ParseOptions(page_start=2, page_end=3, extract_images=False),
    )
    assert sliced.total_pages == 3
    assert [p.page_number for p in sliced.pages] == [2, 3]

    # Out-of-bounds page ranges raise InvalidPageRangeError
    with pytest.raises(InvalidPageRangeError):
        await parser.parse(pdf_path, "application/pdf", doc_id, ParseOptions(page_start=0))
    with pytest.raises(InvalidPageRangeError):
        await parser.parse(pdf_path, "application/pdf", doc_id, ParseOptions(page_end=5))
    with pytest.raises(InvalidPageRangeError):
        await parser.parse(
            pdf_path,
            "application/pdf",
            doc_id,
            ParseOptions(page_start=3, page_end=2),
        )


# ---------------------------------------------------------------------------
# HybridDocumentParser — T1/T2 VLM Fallback, PNG SHA-256 Cache & Limits
# ---------------------------------------------------------------------------


async def test_hybrid_parser_vlm_fallback_png_cache_hit_and_disabled_mode(tmp_path: Path) -> None:
    pdf_path = tmp_path / "mixed_scanned.pdf"
    doc = fitz.open()

    # Page 1: clean native text
    p1 = doc.new_page(width=595, height=842)
    p1.insert_textbox(fitz.Rect(40, 40, 550, 220), _create_clean_body_text("Pagina nativa 1"))

    # Page 2: full-page raster image with no text layer -> triggers T1
    p2 = doc.new_page(width=595, height=842)
    scan_png = _make_png_bytes(400, 600, (240, 240, 235))
    p2.insert_image(fitz.Rect(20, 20, 575, 822), stream=scan_png)
    doc.save(pdf_path)
    doc.close()

    gateway = FakeLLMGateway()
    gateway.enqueue_text("# Pagina Escaneada Recuperada\n\n$$E = mc^2$$")

    parser = HybridDocumentParser(
        settings=Settings(app_env="test", vlm_render_dpi=96),
        llm_gateway=gateway,
    )
    doc_id = uuid4()

    # First parse invokes VLM once on page 2 with deterministic sha256(png) cache_key_seed
    first = await parser.parse(
        pdf_path,
        "application/pdf",
        doc_id,
        ParseOptions(allow_vlm_fallback=True, extract_images=False),
    )
    assert first.vlm_pages_used == 1
    assert first.skipped_vlm_pages == []
    assert first.pages[0].used_vlm is False
    assert first.pages[1].used_vlm is True
    assert "$$E = mc^2$$" in first.pages[1].markdown
    assert len(gateway.recorded_calls) == 1
    seed = gateway.recorded_calls[0].cache_key_seed
    assert seed is not None and len(seed) == 64

    # Second parse with empty queue hits the FakeLLMGateway cache via identical sha256(png) seed!
    second = await parser.parse(
        pdf_path,
        "application/pdf",
        doc_id,
        ParseOptions(allow_vlm_fallback=True, extract_images=False),
    )
    assert second.vlm_pages_used == 1
    assert second.pages[1].markdown == first.pages[1].markdown
    assert gateway.recorded_calls[1].cache_key_seed == seed

    # Parsing with allow_vlm_fallback=False skips page 2 cleanly with warning
    disabled = await parser.parse(
        pdf_path,
        "application/pdf",
        doc_id,
        ParseOptions(allow_vlm_fallback=False, extract_images=False),
    )
    assert disabled.vlm_pages_used == 0
    assert disabled.skipped_vlm_pages == [2]
    assert any("disabled" in w for w in disabled.pages[1].warnings)


async def test_hybrid_parser_vlm_abort_vs_partial_skip_and_error_handling(tmp_path: Path) -> None:
    scan_png = _make_png_bytes(400, 600, (230, 230, 230))

    # 1. 100% scanned 4-page PDF with max_vlm_pages=2 -> must abort with vlm_limit_exceeded
    fully_scanned = tmp_path / "all_scanned.pdf"
    doc_a = fitz.open()
    for _ in range(4):
        page = doc_a.new_page(width=595, height=842)
        page.insert_image(fitz.Rect(10, 10, 585, 832), stream=scan_png)
    doc_a.save(fully_scanned)
    doc_a.close()

    gateway = FakeLLMGateway()
    parser_cap2 = HybridDocumentParser(
        settings=Settings(app_env="test", max_vlm_pages_per_doc=2, vlm_render_dpi=72),
        llm_gateway=gateway,
    )
    with pytest.raises(JobExecutionError) as exc_info:
        await parser_cap2.parse(
            fully_scanned,
            "application/pdf",
            uuid4(),
            ParseOptions(max_vlm_pages=2, extract_images=False),
        )
    assert exc_info.value.error_code == "vlm_limit_exceeded"
    assert exc_info.value.retryable is False
    assert gateway.recorded_calls == []

    # 2. 5-page PDF with 3 clean + 2 corrupted/scanned pages (40% < 70%) and cap=1 -> partial skip
    partial_pdf = tmp_path / "partial_flagged.pdf"
    doc_b = fitz.open()
    for i in range(3):
        p = doc_b.new_page(width=595, height=842)
        p.insert_textbox(fitz.Rect(40, 40, 550, 220), _create_clean_body_text(f"Limpa {i + 1}"))
    # Page 4: T2 corrupted CID glyphs
    p4 = doc_b.new_page(width=595, height=842)
    p4.insert_textbox(
        fitz.Rect(40, 40, 550, 220),
        "(cid:1) (cid:2) (cid:3) (cid:4) (cid:5) (cid:6) texto quebrado",
    )
    # Page 5: T1 scanned image
    p5 = doc_b.new_page(width=595, height=842)
    p5.insert_image(fitz.Rect(10, 10, 585, 832), stream=scan_png)
    doc_b.save(partial_pdf)
    doc_b.close()

    gateway.enqueue_text("Texto recuperado da pagina 4 corrompida.")
    parser_cap1 = HybridDocumentParser(
        settings=Settings(app_env="test", max_vlm_pages_per_doc=1, vlm_render_dpi=72),
        llm_gateway=gateway,
    )
    partial_result = await parser_cap1.parse(
        partial_pdf,
        "application/pdf",
        uuid4(),
        ParseOptions(max_vlm_pages=1, extract_images=False),
    )
    assert partial_result.vlm_pages_used == 1
    assert partial_result.skipped_vlm_pages == [5]
    assert partial_result.pages[3].used_vlm is True
    assert "recuperado" in partial_result.pages[3].markdown
    assert partial_result.pages[4].used_vlm is False
    assert any("MAX_VLM_PAGES_PER_DOC" in w for w in partial_result.pages[4].warnings)

    # 3. Text/Markdown dispatch through HybridDocumentParser + unsupported MIME + corrupted PDF
    md_path = tmp_path / "doc.md"
    md_path.write_text("# Titulo\nCorpo do texto.", encoding="utf-8")
    md_res = await parser_cap1.parse(
        md_path, "text/markdown; charset=utf-8", uuid4(), ParseOptions()
    )
    assert md_res.total_pages == 1
    assert md_res.toc == [(1, "Titulo", 1)]

    with pytest.raises(UnsupportedMediaTypeError):
        await parser_cap1.parse(md_path, "image/png", uuid4(), ParseOptions())

    bad_pdf = tmp_path / "broken.pdf"
    bad_pdf.write_bytes(b"not a valid pdf file at all")
    with pytest.raises(JobExecutionError) as bad_exc:
        await parser_cap1.parse(bad_pdf, "application/pdf", uuid4(), ParseOptions())
    assert bad_exc.value.error_code == "corrupted_pdf"
    assert bad_exc.value.retryable is False
