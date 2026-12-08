import html
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Cm, Pt, RGBColor

from app import config, database
from app.audio_processor import format_duration_km

BASE_DIR = Path(__file__).resolve().parent.parent
EXPORTS_DIR = BASE_DIR / "data" / "exports"
FONTS_DIR = BASE_DIR / "static" / "fonts"

FONT_HEADING = "Khmer OS Muol Light"
FONT_BODY = "Khmer OS Siemreap"

KHMER_DIGITS = str.maketrans("0123456789", "០១២៣៤៥៦៧៨៩")
ROMAN_NUMERALS = ["I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X", "XI", "XII"]


def to_khmer_digits(value: Any) -> str:
    return str(value).translate(KHMER_DIGITS)


def to_roman(n: int) -> str:
    return ROMAN_NUMERALS[n - 1] if 1 <= n <= len(ROMAN_NUMERALS) else to_khmer_digits(n)


def _format_leadin_html(text: str) -> str:
    """Highlights the concise Khmer label before '៖' (e.g. 'សំណួរទី១៖ ...') for instant visual readability."""
    s = str(text or "").strip()
    idx = s.find("៖")
    if 1 <= idx <= 65:
        head = html.escape(s[: idx + 1])
        tail = html.escape(s[idx + 1 :])
        return f"<strong class='lead'>{head}</strong>{tail}"
    return html.escape(s)


def _add_leadin_docx_paragraph(
    doc_or_cell,
    prefix: str,
    text: str,
    size_pt: float = 10.8,
    space_after: float = 3.0,
    left_indent_cm: float = 0.6,
    navy: Optional[RGBColor] = None,
    dark: Optional[RGBColor] = None,
):
    p = doc_or_cell.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.LEFT
    p.paragraph_format.space_after = Pt(space_after)
    p.paragraph_format.line_spacing = 1.35
    if left_indent_cm:
        p.paragraph_format.left_indent = Cm(left_indent_cm)
    s = str(text or "").strip()
    idx = s.find("៖")
    if prefix:
        rp = p.add_run(prefix)
        _set_khmer_font(rp, FONT_BODY, size_pt, bold=True, color=navy)
    if 1 <= idx <= 65:
        rh = p.add_run(s[: idx + 1])
        _set_khmer_font(rh, FONT_BODY, size_pt, bold=True, color=navy)
        rt = p.add_run(s[idx + 1 :])
        _set_khmer_font(rt, FONT_BODY, size_pt, color=dark)
    else:
        rt = p.add_run(s)
        _set_khmer_font(rt, FONT_BODY, size_pt, color=dark)
    return p


def _safe_filename(text: str, max_len: int = 45) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n]+', "_", text).strip(" ._")
    if not cleaned:
        cleaned = "Meeting_Report"
    return cleaned[:max_len]


def _set_khmer_font(
    run,
    font_name: str = FONT_BODY,
    size_pt: float = 11.0,
    bold: bool = False,
    italic: bool = False,
    color: Optional[RGBColor] = None,
) -> None:
    run.font.name = font_name
    run.font.size = Pt(size_pt)
    run.bold = bold
    run.italic = italic
    if color is not None:
        run.font.color.rgb = color

    rPr = run._r.get_or_add_rPr()
    rFonts = rPr.find(qn("w:rFonts"))
    if rFonts is None:
        rFonts = OxmlElement("w:rFonts")
        rPr.insert(0, rFonts)
    rFonts.set(qn("w:ascii"), font_name)
    rFonts.set(qn("w:hAnsi"), font_name)
    rFonts.set(qn("w:cs"), font_name)
    rFonts.set(qn("w:eastAsia"), font_name)


def _add_khmer_paragraph(
    doc_or_cell,
    text: str,
    font_name: str = FONT_BODY,
    size_pt: float = 11.0,
    bold: bool = False,
    italic: bool = False,
    align=WD_ALIGN_PARAGRAPH.LEFT,
    space_before: float = 0.0,
    space_after: float = 4.0,
    line_spacing: float = 1.3,
    first_line_indent_cm: float = 0.0,
    color: Optional[RGBColor] = None,
):
    p = doc_or_cell.add_paragraph()
    p.alignment = align
    p.paragraph_format.space_before = Pt(space_before)
    p.paragraph_format.space_after = Pt(space_after)
    p.paragraph_format.line_spacing = line_spacing
    if first_line_indent_cm:
        p.paragraph_format.first_line_indent = Cm(first_line_indent_cm)
    run = p.add_run(text)
    _set_khmer_font(run, font_name, size_pt, bold=bold, italic=italic, color=color)
    return p


def _set_cell_shading(cell, fill_hex: str) -> None:
    shading = parse_xml(f'<w:shd {nsdecls("w")} w:fill="{fill_hex}"/>')
    cell._tc.get_or_add_tcPr().append(shading)


def _set_table_borders(table, color_hex: str = "B8C4D4") -> None:
    tblPr = table._tbl.tblPr
    borders = parse_xml(
        f'<w:tblBorders {nsdecls("w")}>'
        f'<w:top w:val="single" w:sz="4" w:space="0" w:color="{color_hex}"/>'
        f'<w:left w:val="single" w:sz="4" w:space="0" w:color="{color_hex}"/>'
        f'<w:bottom w:val="single" w:sz="4" w:space="0" w:color="{color_hex}"/>'
        f'<w:right w:val="single" w:sz="4" w:space="0" w:color="{color_hex}"/>'
        f'<w:insideH w:val="single" w:sz="4" w:space="0" w:color="{color_hex}"/>'
        f'<w:insideV w:val="single" w:sz="4" w:space="0" w:color="{color_hex}"/>'
        f"</w:tblBorders>"
    )
    tblPr.append(borders)


def _remove_table_borders(table) -> None:
    tblPr = table._tbl.tblPr
    borders = parse_xml(
        f'<w:tblBorders {nsdecls("w")}>'
        f'<w:top w:val="none" w:sz="0" w:space="0" w:color="auto"/>'
        f'<w:left w:val="none" w:sz="0" w:space="0" w:color="auto"/>'
        f'<w:bottom w:val="none" w:sz="0" w:space="0" w:color="auto"/>'
        f'<w:right w:val="none" w:sz="0" w:space="0" w:color="auto"/>'
        f'<w:insideH w:val="none" w:sz="0" w:space="0" w:color="auto"/>'
        f'<w:insideV w:val="none" w:sz="0" w:space="0" w:color="auto"/>'
        f"</w:tblBorders>"
    )
    tblPr.append(borders)


def export_docx(
    meeting: Dict[str, Any],
    mode: str = "full",
    include_transcript: bool = False,
) -> Path:
    """
    Exports an Official Cambodian Administrative Report (.docx) with exact
    Khmer OS Muol Light (headings/motto) and Khmer OS Siemreap (body/tables).
    mode: 'full' (របាយការណ៍ពេញលេញ) or 'summary' (របាយការណ៍សង្ខេប)
    """
    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    settings = config.get_effective_settings()
    type_info = config.MEETING_TYPES.get(meeting["meeting_type"], config.MEETING_TYPES["meeting"])
    rd = meeting.get("report_data") or {}

    doc = Document()

    # Configure A4 page & Cambodian administrative margins
    for section in doc.sections:
        section.page_width = Cm(21.0)
        section.page_height = Cm(29.7)
        section.top_margin = Cm(2.0)
        section.bottom_margin = Cm(2.0)
        section.left_margin = Cm(2.5)
        section.right_margin = Cm(2.0)

    # Configure Normal style default font (including w:cs for Khmer Unicode)
    normal_style = doc.styles["Normal"]
    normal_style.font.name = FONT_BODY
    normal_style.font.size = Pt(11)
    nrPr = normal_style.element.get_or_add_rPr()
    nrFonts = nrPr.find(qn("w:rFonts"))
    if nrFonts is None:
        nrFonts = OxmlElement("w:rFonts")
        nrPr.insert(0, nrFonts)
    for attr in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
        nrFonts.set(qn(attr), FONT_BODY)

    navy = RGBColor(0x16, 0x32, 0x5C)
    dark = RGBColor(0x1E, 0x24, 0x2B)
    muted = RGBColor(0x4B, 0x55, 0x63)

    # 1. Official Cambodian National Motto (Centered)
    _add_khmer_paragraph(
        doc,
        "ព្រះរាជាណាចក្រកម្ពុជា",
        font_name=FONT_HEADING,
        size_pt=12.5,
        align=WD_ALIGN_PARAGRAPH.CENTER,
        space_after=2,
        color=navy,
    )
    _add_khmer_paragraph(
        doc,
        "ជាតិ  សាសនា  ព្រះមហាក្សត្រ",
        font_name=FONT_HEADING,
        size_pt=11.5,
        align=WD_ALIGN_PARAGRAPH.CENTER,
        space_after=2,
        color=navy,
    )
    _add_khmer_paragraph(
        doc,
        "————— ❖ —————",
        font_name=FONT_BODY,
        size_pt=10,
        align=WD_ALIGN_PARAGRAPH.CENTER,
        space_after=8,
        color=navy,
    )

    # 2. Ministry / Department / Doc Number (Left Aligned)
    if meeting.get("ministry"):
        _add_khmer_paragraph(
            doc,
            meeting["ministry"],
            font_name=FONT_HEADING,
            size_pt=11,
            align=WD_ALIGN_PARAGRAPH.LEFT,
            space_after=2,
            color=dark,
        )
    if meeting.get("department"):
        _add_khmer_paragraph(
            doc,
            meeting["department"],
            font_name=FONT_HEADING,
            size_pt=10.5,
            align=WD_ALIGN_PARAGRAPH.LEFT,
            space_after=2,
            color=dark,
        )
    doc_num = meeting.get("doc_number") or "លេខ .............................."
    _add_khmer_paragraph(
        doc,
        doc_num,
        font_name=FONT_BODY,
        size_pt=10.5,
        align=WD_ALIGN_PARAGRAPH.LEFT,
        space_after=10,
        color=dark,
    )

    # 3. Report Main Title (Centered)
    mode_suffix = " (សង្ខេបខ្លី)" if mode == "brief" else (" (សង្ខេប)" if mode == "summary" else "")
    heading_title = f"{type_info['title_km']}{mode_suffix}"
    _add_khmer_paragraph(
        doc,
        heading_title,
        font_name=FONT_HEADING,
        size_pt=13,
        align=WD_ALIGN_PARAGRAPH.CENTER,
        space_before=4,
        space_after=4,
        color=navy,
    )
    _add_khmer_paragraph(
        doc,
        f"ស្តីពី {meeting['title']}",
        font_name=FONT_BODY,
        size_pt=11.5,
        bold=True,
        align=WD_ALIGN_PARAGRAPH.CENTER,
        space_after=10,
        color=dark,
    )

    # 4. Meeting Metadata Box Table
    meta_table = doc.add_table(rows=0, cols=2)
    meta_table.alignment = WD_TABLE_ALIGNMENT.CENTER
    _set_table_borders(meta_table, "CBD5E1")

    meta_rows = [
        ("ប្រភេទកម្មវិធី", type_info["km"]),
        ("កាលបរិច្ឆេទ និងម៉ោង", f"ថ្ងៃទី {to_khmer_digits(meeting.get('date_str', ''))}  វេលាម៉ោង {to_khmer_digits(meeting.get('time_str', ''))}"),
        ("ទីកន្លែង", meeting.get("location", "")),
        ("អធិបតី / អ្នកដឹកនាំ", meeting.get("chairperson") or rd.get("chairperson_detected") or "ប្រធានអង្គប្រជុំ"),
        ("សមាសភាពចូលរួម", meeting.get("participants_summary") or rd.get("participants_summary") or "ថ្នាក់ដឹកនាំ និងមន្ត្រីពាក់ព័ន្ធ"),
        ("រយៈពេលសរុប", to_khmer_digits(format_duration_km(meeting.get("duration_seconds", 0)))),
    ]
    for label, val in meta_rows:
        row = meta_table.add_row()
        c0, c1 = row.cells[0], row.cells[1]
        c0.width = Cm(5.0)
        c1.width = Cm(11.5)
        _set_cell_shading(c0, "F1F5F9")
        p0 = c0.paragraphs[0]
        p0.paragraph_format.space_before = Pt(3)
        p0.paragraph_format.space_after = Pt(3)
        r0 = p0.add_run(label)
        _set_khmer_font(r0, FONT_BODY, 10.5, bold=True, color=navy)

        p1 = c1.paragraphs[0]
        p1.paragraph_format.space_before = Pt(3)
        p1.paragraph_format.space_after = Pt(3)
        r1 = p1.add_run(str(val))
        _set_khmer_font(r1, FONT_BODY, 10.5, color=dark)

    doc.add_paragraph().paragraph_format.space_after = Pt(4)

    section_no = 1
    chair_display = meeting.get("chairperson") or rd.get("chairperson_detected") or "ប្រធានអង្គប្រជុំ"

    # Brief Bullets (for brief mode — executive 30-second briefing)
    if mode == "brief":
        bullets = rd.get("brief_bullets") or ([rd["executive_summary"]] if rd.get("executive_summary") else [])
        if bullets:
            _add_khmer_paragraph(
                doc,
                f"{to_roman(section_no)}. ខ្លឹមសារគន្លឹះសង្ខេបខ្លី",
                font_name=FONT_HEADING,
                size_pt=11,
                space_before=6,
                space_after=4,
                color=navy,
            )
            for idx, b in enumerate(bullets, 1):
                _add_leadin_docx_paragraph(
                    doc, f"{to_khmer_digits(idx)}. ", b, size_pt=10.8, space_after=4, left_indent_cm=0.5, navy=navy, dark=dark
                )
            section_no += 1

    # Summary Mode: Executive Overview + Structured Topic Highlights
    elif mode == "summary":
        if rd.get("executive_summary"):
            _add_khmer_paragraph(
                doc,
                f"{to_roman(section_no)}. សេចក្តីផ្តើម និងទិដ្ឋភាពទូទៅ",
                font_name=FONT_HEADING,
                size_pt=11,
                space_before=6,
                space_after=4,
                color=navy,
            )
            for para_line in str(rd["executive_summary"]).split("\n"):
                if para_line.strip():
                    _add_khmer_paragraph(
                        doc,
                        para_line.strip(),
                        font_name=FONT_BODY,
                        size_pt=11,
                        align=WD_ALIGN_PARAGRAPH.LEFT,
                        first_line_indent_cm=1.0,
                        space_after=5,
                        color=dark,
                    )
            section_no += 1

        if rd.get("summary_highlights"):
            _add_khmer_paragraph(
                doc,
                f"{to_roman(section_no)}. ខ្លឹមសារសង្ខេបតាមប្រធានបទសំខាន់ៗ",
                font_name=FONT_HEADING,
                size_pt=11,
                space_before=6,
                space_after=4,
                color=navy,
            )
            for idx, hl in enumerate(rd["summary_highlights"], 1):
                if isinstance(hl, dict):
                    _add_leadin_docx_paragraph(
                        doc,
                        f"{to_khmer_digits(idx)}. ",
                        f"{hl.get('heading', '')}៖ {hl.get('summary', '')}",
                        size_pt=10.8,
                        space_after=4,
                        left_indent_cm=0.5,
                        navy=navy,
                        dark=dark,
                    )
                else:
                    _add_leadin_docx_paragraph(
                        doc, f"{to_khmer_digits(idx)}. ", str(hl), size_pt=10.8, space_after=4, left_indent_cm=0.5, navy=navy, dark=dark
                    )
            section_no += 1

    # Full Mode: Official Cambodian Ministry Structure (NO duplicate intro!)
    if mode == "full":
        opening_text = rd.get("objectives_or_opening") or rd.get("executive_summary") or ""
        if opening_text:
            _add_khmer_paragraph(
                doc,
                f"{to_roman(section_no)}. សេចក្តីផ្តើម និងគោលបំណង",
                font_name=FONT_HEADING,
                size_pt=11,
                space_before=6,
                space_after=4,
                color=navy,
            )
            for para_line in str(opening_text).split("\n"):
                if para_line.strip():
                    _add_khmer_paragraph(
                        doc,
                        para_line.strip(),
                        font_name=FONT_BODY,
                        size_pt=11,
                        align=WD_ALIGN_PARAGRAPH.LEFT,
                        first_line_indent_cm=1.0,
                        space_after=5,
                        color=dark,
                    )
            section_no += 1

        # Speakers Roles Breakdown (compact, clean)
        speakers_list = meeting.get("speakers") or [
            {"display_name": s.get("name", ""), "role": s.get("role", "")}
            for s in (rd.get("speaker_roles_summary") or [])
        ]
        if speakers_list:
            _add_khmer_paragraph(
                doc,
                f"{to_roman(section_no)}. សមាសភាពដឹកនាំ វាគ្មិន សិក្ខាកាម និងអ្នកចូលរួម",
                font_name=FONT_HEADING,
                size_pt=11,
                space_before=6,
                space_after=4,
                color=navy,
            )
            for idx, sp in enumerate(speakers_list, 1):
                _add_leadin_docx_paragraph(
                    doc,
                    f"{to_khmer_digits(idx)}. ",
                    f"{sp.get('display_name', '')}៖ {sp.get('role', '')}",
                    size_pt=10.5,
                    space_after=2,
                    left_indent_cm=0.5,
                    navy=navy,
                    dark=dark,
                )
            section_no += 1

        # Agenda
        if rd.get("agenda"):
            _add_khmer_paragraph(
                doc,
                f"{to_roman(section_no)}. របៀបវារៈនៃកម្មវិធី",
                font_name=FONT_HEADING,
                size_pt=11,
                space_before=6,
                space_after=4,
                color=navy,
            )
            for idx, item in enumerate(rd["agenda"], 1):
                _add_khmer_paragraph(
                    doc,
                    f"   {to_khmer_digits(idx)}. {item}",
                    font_name=FONT_BODY,
                    size_pt=10.8,
                    space_after=3,
                    color=dark,
                )
            section_no += 1

        # Detailed Discussions
        if rd.get("discussions"):
            _add_khmer_paragraph(
                doc,
                f"{to_roman(section_no)}. ខ្លឹមសារពិភាក្សា និងការបកស្រាយលម្អិត",
                font_name=FONT_HEADING,
                size_pt=11,
                space_before=6,
                space_after=4,
                color=navy,
            )
            prev_spk = ""
            for idx, disc in enumerate(rd["discussions"], 1):
                _add_khmer_paragraph(
                    doc,
                    f"{to_khmer_digits(section_no)}.{to_khmer_digits(idx)}. {disc.get('topic', '')}",
                    font_name=FONT_BODY,
                    size_pt=11,
                    bold=True,
                    space_before=6,
                    space_after=3,
                    color=navy,
                )
                cur_spk = str(disc.get("speaker") or "").strip()
                if cur_spk and cur_spk != prev_spk and cur_spk != chair_display:
                    _add_khmer_paragraph(
                        doc,
                        f"អ្នកបង្ហាញ៖ {cur_spk}",
                        font_name=FONT_BODY,
                        size_pt=10.2,
                        italic=True,
                        space_after=2,
                        color=muted,
                    )
                    prev_spk = cur_spk
                if disc.get("details"):
                    for d_line in str(disc["details"]).split("\n"):
                        if d_line.strip():
                            _add_khmer_paragraph(
                                doc,
                                d_line.strip(),
                                font_name=FONT_BODY,
                                size_pt=10.8,
                                align=WD_ALIGN_PARAGRAPH.LEFT,
                                first_line_indent_cm=1.0,
                                space_after=4,
                                color=dark,
                            )
                for kp in disc.get("key_points") or []:
                    _add_leadin_docx_paragraph(
                        doc, "• ", kp, size_pt=10.5, space_after=3, left_indent_cm=1.0, navy=navy, dark=dark
                    )
            section_no += 1

        # Q&A / Feedback
        if rd.get("qa_and_feedback"):
            _add_khmer_paragraph(
                doc,
                f"{to_roman(section_no)}. សំណួរ-ចម្លើយ និងមតិយោបល់",
                font_name=FONT_HEADING,
                size_pt=11,
                space_before=6,
                space_after=4,
                color=navy,
            )
            for qa in rd["qa_and_feedback"]:
                _add_leadin_docx_paragraph(
                    doc,
                    "• ",
                    f"សំណួរ ({qa.get('questioner', 'អ្នកចូលរួម')})៖ {qa.get('question', '')}",
                    size_pt=10.5,
                    space_after=2,
                    left_indent_cm=0.5,
                    navy=navy,
                    dark=dark,
                )
                _add_leadin_docx_paragraph(
                    doc,
                    "",
                    f"ការបំភ្លឺ៖ {qa.get('answer', '')}",
                    size_pt=10.5,
                    space_after=5,
                    left_indent_cm=1.0,
                    navy=navy,
                    dark=dark,
                )
            section_no += 1

    # Decisions (in brief, summary & full)
    if rd.get("decisions"):
        _add_khmer_paragraph(
            doc,
            f"{to_roman(section_no)}. សេចក្តីសម្រេច និងលទ្ធផលសំខាន់ៗ",
            font_name=FONT_HEADING,
            size_pt=11,
            space_before=6,
            space_after=4,
            color=navy,
        )
        for idx, dec in enumerate(rd["decisions"], 1):
            _add_leadin_docx_paragraph(
                doc, f"{to_khmer_digits(idx)}. ", dec, size_pt=10.8, space_after=3, left_indent_cm=0.5, navy=navy, dark=dark
            )
        section_no += 1

    # Recommendations (in full)
    if mode == "full" and rd.get("recommendations"):
        _add_khmer_paragraph(
            doc,
            f"{to_roman(section_no)}. អនុសាសន៍ និងទិសដៅអនុវត្តបន្ត",
            font_name=FONT_HEADING,
            size_pt=11,
            space_before=6,
            space_after=4,
            color=navy,
        )
        for idx, rec in enumerate(rd["recommendations"], 1):
            _add_leadin_docx_paragraph(
                doc, f"{to_khmer_digits(idx)}. ", rec, size_pt=10.8, space_after=3, left_indent_cm=0.5, navy=navy, dark=dark
            )
        section_no += 1

    # Action Items Table (in summary & full)
    actions = meeting.get("action_items") or rd.get("action_items") or []
    if actions and mode != "brief":
        _add_khmer_paragraph(
            doc,
            f"{to_roman(section_no)}. តារាងភារកិច្ចត្រូវអនុវត្តបន្ត",
            font_name=FONT_HEADING,
            size_pt=11,
            space_before=6,
            space_after=4,
            color=navy,
        )
        tbl = doc.add_table(rows=1, cols=4)
        tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
        _set_table_borders(tbl, "CBD5E1")
        headers = ["ល.រ", "ភារកិច្ចត្រូវអនុវត្ត", "អ្នកទទួលខុសត្រូវ", "កាលកំណត់"]
        widths = [Cm(1.4), Cm(7.6), Cm(4.3), Cm(3.2)]
        for i, htext in enumerate(headers):
            cell = tbl.rows[0].cells[i]
            cell.width = widths[i]
            _set_cell_shading(cell, "16325C")
            p = cell.paragraphs[0]
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p.paragraph_format.space_before = Pt(4)
            p.paragraph_format.space_after = Pt(4)
            r = p.add_run(htext)
            _set_khmer_font(r, FONT_BODY, 10.5, bold=True, color=RGBColor(0xFF, 0xFF, 0xFF))

        for idx, act in enumerate(actions, 1):
            row = tbl.add_row()
            vals = [
                to_khmer_digits(idx),
                str(act.get("task", "")),
                str(act.get("owner", "—")),
                str(act.get("deadline", "—")),
            ]
            for i, val in enumerate(vals):
                cell = row.cells[i]
                cell.width = widths[i]
                if idx % 2 == 0:
                    _set_cell_shading(cell, "F8FAFC")
                p = cell.paragraphs[0]
                p.alignment = WD_ALIGN_PARAGRAPH.CENTER if i in (0, 3) else WD_ALIGN_PARAGRAPH.LEFT
                p.paragraph_format.space_before = Pt(3)
                p.paragraph_format.space_after = Pt(3)
                r = p.add_run(val)
                _set_khmer_font(r, FONT_BODY, 10.5, color=dark)
        section_no += 1

    # Closing Remarks (in full)
    if mode == "full" and rd.get("closing_remarks"):
        _add_khmer_paragraph(
            doc,
            f"{to_roman(section_no)}. សេចក្តីសន្និដ្ឋាន និងការបិទកម្មវិធី",
            font_name=FONT_HEADING,
            size_pt=11,
            space_before=8,
            space_after=4,
            color=navy,
        )
        for c_line in str(rd["closing_remarks"]).split("\n"):
            if c_line.strip():
                _add_khmer_paragraph(
                    doc,
                    c_line.strip(),
                    font_name=FONT_BODY,
                    size_pt=10.8,
                    align=WD_ALIGN_PARAGRAPH.LEFT,
                    first_line_indent_cm=1.0,
                    space_after=6,
                    color=dark,
                )
        section_no += 1

    # Official Two-Column Signature Block
    doc.add_paragraph().paragraph_format.space_after = Pt(8)
    sig_tbl = doc.add_table(rows=1, cols=2)
    sig_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    _remove_table_borders(sig_tbl)

    left_cell, right_cell = sig_tbl.rows[0].cells[0], sig_tbl.rows[0].cells[1]
    left_cell.width = Cm(8.2)
    right_cell.width = Cm(8.3)

    # Left: Approver
    lp = left_cell.paragraphs[0]
    lp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = lp.add_run("បានឃើញ និងឯកភាព")
    _set_khmer_font(r, FONT_BODY, 10.5, italic=True, color=dark)
    _add_khmer_paragraph(
        left_cell,
        settings.get("default_approver_title", "ប្រធានអង្គប្រជុំ / ប្រធានអង្គភាព"),
        font_name=FONT_HEADING,
        size_pt=10.5,
        align=WD_ALIGN_PARAGRAPH.CENTER,
        space_before=2,
        space_after=36,
        color=navy,
    )
    if settings.get("default_approver_name"):
        _add_khmer_paragraph(
            left_cell,
            settings["default_approver_name"],
            font_name=FONT_HEADING,
            size_pt=10.5,
            align=WD_ALIGN_PARAGRAPH.CENTER,
            color=dark,
        )

    # Right: Preparer
    rp = right_cell.paragraphs[0]
    rp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r2 = rp.add_run(f"ធ្វើនៅ ................................ ថ្ងៃទី .......... ខែ .......... ឆ្នាំ ..........")
    _set_khmer_font(r2, FONT_BODY, 10, italic=True, color=dark)
    _add_khmer_paragraph(
        right_cell,
        settings.get("default_preparer_title", "អ្នករៀបចំរបាយការណ៍"),
        font_name=FONT_HEADING,
        size_pt=10.5,
        align=WD_ALIGN_PARAGRAPH.CENTER,
        space_before=2,
        space_after=36,
        color=navy,
    )
    if settings.get("default_preparer_name"):
        _add_khmer_paragraph(
            right_cell,
            settings["default_preparer_name"],
            font_name=FONT_HEADING,
            size_pt=10.5,
            align=WD_ALIGN_PARAGRAPH.CENTER,
            color=dark,
        )

    # Optional Full Transcript Appendix
    if include_transcript and meeting.get("transcript"):
        doc.add_page_break()
        _add_khmer_paragraph(
            doc,
            "ឧបសម្ព័ន្ធ៖ កំណត់ត្រាសម្លេងពេញលេញ (Full Transcript)",
            font_name=FONT_HEADING,
            size_pt=12,
            align=WD_ALIGN_PARAGRAPH.CENTER,
            space_after=8,
            color=navy,
        )
        for seg in meeting["transcript"]:
            p = doc.add_paragraph()
            p.paragraph_format.space_after = Pt(3)
            p.paragraph_format.line_spacing = 1.25
            r_meta = p.add_run(f"[{seg['start']}] {seg['speaker_name']} ({seg['speaker_role']})៖ ")
            _set_khmer_font(r_meta, FONT_BODY, 10, bold=True, color=navy)
            r_txt = p.add_run(seg["text"])
            _set_khmer_font(r_txt, FONT_BODY, 10, color=dark)

    suffix = "Brief" if mode == "brief" else ("Summary" if mode == "summary" else "Full")
    filename = f"{_safe_filename(meeting['title'])}_{suffix}_{meeting['id'][:6]}.docx"
    out_path = EXPORTS_DIR / filename
    doc.save(str(out_path))
    return out_path


def build_official_html(
    meeting: Dict[str, Any],
    mode: str = "full",
    include_transcript: bool = False,
) -> str:
    """Builds pixel-perfect A4 Cambodian Administrative HTML with local Khmer OS fonts."""
    settings = config.get_effective_settings()
    type_info = config.MEETING_TYPES.get(meeting["meeting_type"], config.MEETING_TYPES["meeting"])
    rd = meeting.get("report_data") or {}
    esc = html.escape

    muol_uri = (FONTS_DIR / "KhmerOSmuollight.ttf").resolve().as_uri()
    siemreap_uri = (FONTS_DIR / "KhmerOSsiemreap.ttf").resolve().as_uri()

    mode_suffix = " (សង្ខេបខ្លី)" if mode == "brief" else (" (សង្ខេប)" if mode == "summary" else "")
    heading_title = f"{type_info['title_km']}{mode_suffix}"

    sections_html: List[str] = []
    sec_no = 1
    chair = meeting.get("chairperson") or rd.get("chairperson_detected") or "ប្រធានអង្គប្រជុំ"
    part = meeting.get("participants_summary") or rd.get("participants_summary") or "ថ្នាក់ដឹកនាំ និងមន្ត្រីពាក់ព័ន្ធ"

    speakers_list = meeting.get("speakers") or [
        {"display_name": s.get("name", ""), "role": s.get("role", "")}
        for s in (rd.get("speaker_roles_summary") or [])
    ]

    if mode == "brief":
        bullets = rd.get("brief_bullets") or ([rd["executive_summary"]] if rd.get("executive_summary") else [])
        if bullets:
            b_items = "".join(
                f"<li><span class='num'>{to_khmer_digits(i)}.</span> {_format_leadin_html(b)}</li>"
                for i, b in enumerate(bullets, 1)
            )
            sections_html.append(
                f"<h2>{to_roman(sec_no)}. ខ្លឹមសារគន្លឹះសង្ខេបខ្លី</h2><ul class='plain'>{b_items}</ul>"
            )
            sec_no += 1

    elif mode == "summary":
        if rd.get("executive_summary"):
            exec_ps = "".join(
                f"<p class='indent'>{esc(p.strip())}</p>"
                for p in str(rd["executive_summary"]).split("\n")
                if p.strip()
            )
            sections_html.append(
                f"<h2>{to_roman(sec_no)}. សេចក្តីផ្តើម និងទិដ្ឋភាពទូទៅ</h2>{exec_ps}"
            )
            sec_no += 1

        if rd.get("summary_highlights"):
            hl_items = []
            for i, hl in enumerate(rd["summary_highlights"], 1):
                if isinstance(hl, dict):
                    hl_items.append(
                        f"<li><span class='num'>{to_khmer_digits(i)}.</span> <strong class='lead'>{esc(hl.get('heading', ''))}៖</strong> {esc(hl.get('summary', ''))}</li>"
                    )
                else:
                    hl_items.append(f"<li><span class='num'>{to_khmer_digits(i)}.</span> {_format_leadin_html(str(hl))}</li>")
            sections_html.append(
                f"<h2>{to_roman(sec_no)}. ខ្លឹមសារសង្ខេបតាមប្រធានបទសំខាន់ៗ</h2><ul class='plain'>{''.join(hl_items)}</ul>"
            )
            sec_no += 1

    elif mode == "full":
        opening_txt = rd.get("objectives_or_opening") or rd.get("executive_summary") or ""
        if opening_txt:
            open_ps = "".join(
                f"<p class='indent'>{esc(p.strip())}</p>"
                for p in str(opening_txt).split("\n")
                if p.strip()
            )
            sections_html.append(
                f"<h2>{to_roman(sec_no)}. សេចក្តីផ្តើម និងគោលបំណង</h2>{open_ps}"
            )
            sec_no += 1

        if speakers_list:
            sp_items = "".join(
                f"<li><span class='num'>{to_khmer_digits(i)}.</span> <strong class='lead'>{esc(sp.get('display_name', ''))}៖</strong> {esc(sp.get('role', ''))}</li>"
                for i, sp in enumerate(speakers_list, 1)
            )
            sections_html.append(
                f"<h2>{to_roman(sec_no)}. សមាសភាពដឹកនាំ វាគ្មិន សិក្ខាកាម និងអ្នកចូលរួម</h2><ul class='plain'>{sp_items}</ul>"
            )
            sec_no += 1

        if rd.get("agenda"):
            items = "".join(
                f"<li><span class='num'>{to_khmer_digits(i)}.</span> {esc(a)}</li>"
                for i, a in enumerate(rd["agenda"], 1)
            )
            sections_html.append(
                f"<h2>{to_roman(sec_no)}. របៀបវារៈនៃកម្មវិធី</h2><ul class='plain'>{items}</ul>"
            )
            sec_no += 1

        if rd.get("discussions"):
            blocks = []
            prev_spk = ""
            for i, d in enumerate(rd["discussions"], 1):
                kps = "".join(
                    f"<li>• {_format_leadin_html(kp)}</li>"
                    for kp in (d.get("key_points") or [])
                )
                cur_spk = str(d.get("speaker") or "").strip()
                spk = ""
                if cur_spk and cur_spk != prev_spk and cur_spk != chair:
                    spk = f"<div class='speaker-note'>អ្នកបង្ហាញ៖ {esc(cur_spk)}</div>"
                    prev_spk = cur_spk
                detail_ps = "".join(
                    f"<p class='indent'>{esc(p.strip())}</p>"
                    for p in str(d.get("details", "")).split("\n")
                    if p.strip()
                )
                blocks.append(
                    f"<div class='disc-block'>"
                    f"<h3>{to_khmer_digits(sec_no)}.{to_khmer_digits(i)}. {esc(d.get('topic', ''))}</h3>"
                    f"{spk}"
                    f"{detail_ps}"
                    + (f"<ul class='plain sub'>{kps}</ul>" if kps else "")
                    + "</div>"
                )
            sections_html.append(
                f"<h2>{to_roman(sec_no)}. ខ្លឹមសារពិភាក្សា និងការបកស្រាយលម្អិត</h2>" + "".join(blocks)
            )
            sec_no += 1

        if rd.get("qa_and_feedback"):
            qas = "".join(
                f"<div class='qa-box'><div><strong class='lead'>សំណួរ ({esc(q.get('questioner', 'អ្នកចូលរួម'))})៖</strong> {esc(q.get('question', ''))}</div>"
                f"<div style='margin-top:3px;'><strong class='lead'>ការបំភ្លឺ៖</strong> {esc(q.get('answer', ''))}</div></div>"
                for q in rd["qa_and_feedback"]
            )
            sections_html.append(
                f"<h2>{to_roman(sec_no)}. សំណួរ-ចម្លើយ និងមតិយោបល់</h2>{qas}"
            )
            sec_no += 1

    if rd.get("decisions"):
        items = "".join(
            f"<li><span class='num'>{to_khmer_digits(i)}.</span> {_format_leadin_html(d)}</li>"
            for i, d in enumerate(rd["decisions"], 1)
        )
        sections_html.append(
            f"<h2>{to_roman(sec_no)}. សេចក្តីសម្រេច និងលទ្ធផលសំខាន់ៗ</h2><ul class='plain'>{items}</ul>"
        )
        sec_no += 1

    if mode == "full" and rd.get("recommendations"):
        items = "".join(
            f"<li><span class='num'>{to_khmer_digits(i)}.</span> {_format_leadin_html(r)}</li>"
            for i, r in enumerate(rd["recommendations"], 1)
        )
        sections_html.append(
            f"<h2>{to_roman(sec_no)}. អនុសាសន៍ និងទិសដៅអនុវត្តបន្ត</h2><ul class='plain'>{items}</ul>"
        )
        sec_no += 1

    actions = meeting.get("action_items") or rd.get("action_items") or []
    if actions and mode != "brief":
        rows = "".join(
            f"<tr><td class='center'>{to_khmer_digits(i)}</td>"
            f"<td>{esc(str(a.get('task', '')))}</td>"
            f"<td>{esc(str(a.get('owner', '—')))}</td>"
            f"<td class='center'>{esc(str(a.get('deadline', '—')))}</td></tr>"
            for i, a in enumerate(actions, 1)
        )
        sections_html.append(
            f"<h2>{to_roman(sec_no)}. តារាងភារកិច្ចត្រូវអនុវត្តបន្ត</h2>"
            f"<table class='data-table'><thead><tr>"
            f"<th style='width:8%'>ល.រ</th><th style='width:46%'>ភារកិច្ចត្រូវអនុវត្ត</th>"
            f"<th style='width:26%'>អ្នកទទួលខុសត្រូវ</th><th style='width:20%'>កាលកំណត់</th>"
            f"</tr></thead><tbody>{rows}</tbody></table>"
        )
        sec_no += 1

    if mode == "full" and rd.get("closing_remarks"):
        close_ps = "".join(
            f"<p class='indent'>{esc(p.strip())}</p>"
            for p in str(rd["closing_remarks"]).split("\n")
            if p.strip()
        )
        sections_html.append(
            f"<h2>{to_roman(sec_no)}. សេចក្តីសន្និដ្ឋាន និងការបិទកម្មវិធី</h2>{close_ps}"
        )

    transcript_html = ""
    if include_transcript and meeting.get("transcript"):
        segs = "".join(
            f"<p class='tr-line'><strong>[{esc(s['start'])}] {esc(s['speaker_name'])} ({esc(s['speaker_role'])})៖</strong> {esc(s['text'])}</p>"
            for s in meeting["transcript"]
        )
        transcript_html = f"<div class='page-break'></div><h2 class='center'>ឧបសម្ព័ន្ធ៖ កំណត់ត្រាសម្លេងពេញលេញ (Full Transcript)</h2>{segs}"

    return f"""<!DOCTYPE html>
<html lang="km">
<head>
<meta charset="UTF-8">
<title>{esc(heading_title)}</title>
<style>
  @font-face {{
    font-family: 'Khmer OS Muol Light';
    src: url('{muol_uri}') format('truetype');
    font-weight: normal;
    font-style: normal;
  }}
  @font-face {{
    font-family: 'Khmer OS Siemreap';
    src: url('{siemreap_uri}') format('truetype');
    font-weight: normal;
    font-style: normal;
  }}
  @page {{
    size: A4;
    margin: 20mm 20mm 20mm 25mm;
  }}
  body {{
    font-family: 'Khmer OS Siemreap', sans-serif;
    font-size: 10.8pt;
    line-height: 1.85;
    color: #1a202c;
    margin: 0;
    -webkit-font-smoothing: antialiased;
  }}
  .motto {{
    text-align: center;
    font-family: 'Khmer OS Muol Light', serif;
    font-weight: normal;
    color: #16325c;
    line-height: 1.85;
  }}
  .motto .l1 {{ font-size: 12.5pt; }}
  .motto .l2 {{ font-size: 11.5pt; }}
  .ornament {{ text-align: center; color: #16325c; font-size: 10pt; margin: 2px 0 10px; }}
  .org-block {{
    font-family: 'Khmer OS Muol Light', serif;
    font-weight: normal;
    font-size: 10.5pt;
    line-height: 1.85;
    margin-bottom: 10px;
    color: #16325c;
  }}
  .doc-num {{
    font-family: 'Khmer OS Siemreap', sans-serif;
    font-size: 10.5pt;
    color: #1a202c;
  }}
  .main-title {{
    text-align: center;
    font-family: 'Khmer OS Muol Light', serif;
    font-weight: normal;
    font-size: 13pt;
    color: #16325c;
    margin: 10px 0 4px;
  }}
  .sub-title {{
    text-align: center;
    font-weight: 600;
    font-size: 11.2pt;
    color: #1e293b;
    margin-bottom: 14px;
  }}
  table.meta-table, table.data-table {{
    width: 100%;
    border-collapse: collapse;
    margin: 8px 0 14px;
    font-size: 10.2pt;
  }}
  table.meta-table td, table.data-table td, table.data-table th {{
    border: 1px solid #cbd5e1;
    padding: 5px 9px;
    vertical-align: top;
    line-height: 1.7;
  }}
  table.meta-table td.lbl {{
    width: 28%;
    background: #f1f5f9;
    font-weight: 600;
    color: #16325c;
  }}
  table.data-table th {{
    background: #16325c;
    color: #ffffff;
    text-align: center;
    font-weight: 600;
  }}
  table.data-table tr {{ break-inside: avoid; page-break-inside: avoid; }}
  table.data-table tbody tr:nth-child(even) {{ background: #f8fafc; }}
  h2 {{
    font-family: 'Khmer OS Muol Light', serif;
    font-weight: normal !important;
    font-size: 10.8pt;
    color: #16325c;
    margin: 15px 0 6px;
    padding-bottom: 3px;
    border-bottom: 1px solid #e2e8f0;
    break-after: avoid;
    page-break-after: avoid;
  }}
  h3 {{
    font-family: 'Khmer OS Siemreap', sans-serif;
    font-size: 10.8pt;
    font-weight: 700;
    color: #16325c;
    margin: 11px 0 4px;
    break-after: avoid;
    page-break-after: avoid;
  }}
  p {{ margin: 4px 0 7px; text-align: left; }}
  p.indent {{ text-indent: 10mm; }}
  .lead {{ color: #16325c; font-weight: 600; }}
  .num {{ color: #16325c; font-weight: 600; margin-right: 2px; }}
  .speaker-note {{ font-style: italic; color: #4b5563; font-size: 9.8pt; margin-bottom: 3px; }}
  ul.plain {{ list-style: none; padding-left: 5mm; margin: 4px 0 9px; }}
  ul.plain.sub {{ padding-left: 10mm; }}
  ul.plain li {{ margin-bottom: 5px; text-align: left; }}
  .qa-box {{
    background: #f8fafc;
    border-left: 3px solid #16325c;
    padding: 7px 11px;
    margin-bottom: 9px;
    font-size: 10.3pt;
    break-inside: avoid;
    page-break-inside: avoid;
  }}
  .sig-grid {{
    display: flex;
    justify-content: space-between;
    margin-top: 26px;
    break-inside: avoid;
    page-break-inside: avoid;
  }}
  .sig-col {{
    width: 48%;
    text-align: center;
  }}
  .sig-role {{
    font-family: 'Khmer OS Muol Light', serif;
    font-weight: normal !important;
    font-size: 10.3pt;
    color: #16325c;
    margin-top: 4px;
    margin-bottom: 50px;
  }}
  .sig-name {{
    font-family: 'Khmer OS Muol Light', serif;
    font-weight: normal !important;
    font-size: 10.3pt;
  }}
  .center {{ text-align: center; }}
  .page-break {{ page-break-before: always; }}
  .tr-line {{ font-size: 9.8pt; line-height: 1.7; margin-bottom: 4px; text-align: left; }}
</style>
</head>
<body>
  <div class="motto">
    <div class="l1">ព្រះរាជាណាចក្រកម្ពុជា</div>
    <div class="l2">ជាតិ &nbsp; សាសនា &nbsp; ព្រះមហាក្សត្រ</div>
  </div>
  <div class="ornament">————— ❖ —————</div>

  <div class="org-block">
    <div>{esc(meeting.get('ministry', ''))}</div>
    <div>{esc(meeting.get('department', ''))}</div>
    <div class="doc-num">{esc(meeting.get('doc_number') or 'លេខ៖ ..............................')}</div>
  </div>

  <div class="main-title">{esc(heading_title)}</div>
  <div class="sub-title">ស្តីពី {esc(meeting['title'])}</div>

  <table class="meta-table">
    <tr><td class="lbl">ប្រភេទកម្មវិធី</td><td>{esc(type_info['km'])}</td></tr>
    <tr><td class="lbl">កាលបរិច្ឆេទ និងម៉ោង</td><td>ថ្ងៃទី {esc(to_khmer_digits(meeting.get('date_str', '')))} &nbsp; វេលាម៉ោង {esc(to_khmer_digits(meeting.get('time_str', '')))}</td></tr>
    <tr><td class="lbl">ទីកន្លែង</td><td>{esc(meeting.get('location', ''))}</td></tr>
    <tr><td class="lbl">អធិបតី / អ្នកដឹកនាំ</td><td>{esc(chair)}</td></tr>
    <tr><td class="lbl">សមាសភាពចូលរួម</td><td>{esc(part)}</td></tr>
    <tr><td class="lbl">រយៈពេលសរុប</td><td>{esc(to_khmer_digits(format_duration_km(meeting.get('duration_seconds', 0))))}</td></tr>
  </table>

  {''.join(sections_html)}

  <div class="sig-grid">
    <div class="sig-col">
      <div style="font-style:italic;font-size:10pt;">បានឃើញ និងឯកភាព</div>
      <div class="sig-role">{esc(settings.get('default_approver_title', 'ប្រធានអង្គប្រជុំ / ប្រធានអង្គភាព'))}</div>
      <div class="sig-name">{esc(settings.get('default_approver_name', ''))}</div>
    </div>
    <div class="sig-col">
      <div style="font-style:italic;font-size:10pt;">ធ្វើនៅ ........................ ថ្ងៃទី ....... ខែ ....... ឆ្នាំ .......</div>
      <div class="sig-role">{esc(settings.get('default_preparer_title', 'អ្នករៀបចំរបាយការណ៍'))}</div>
      <div class="sig-name">{esc(settings.get('default_preparer_name', ''))}</div>
    </div>
  </div>

  {transcript_html}
</body>
</html>"""


def _find_edge_or_chrome() -> Optional[str]:
    import shutil
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
        "/usr/bin/google-chrome",
        "/usr/bin/google-chrome-stable",
    ]
    for c in candidates:
        if os.path.exists(c):
            return c
    for cmd_name in ("chromium", "chromium-browser", "google-chrome", "msedge"):
        found = shutil.which(cmd_name)
        if found:
            return found
    return None


def export_pdf(
    meeting: Dict[str, Any],
    mode: str = "full",
    include_transcript: bool = False,
) -> Path:
    """
    Exports a flawless Khmer PDF using Microsoft Edge / Chrome headless
    with embedded local Khmer OS Muol Light and Khmer OS Siemreap fonts.
    """
    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    suffix = "Brief" if mode == "brief" else ("Summary" if mode == "summary" else "Full")
    base_name = f"{_safe_filename(meeting['title'])}_{suffix}_{meeting['id'][:6]}"
    html_path = EXPORTS_DIR / f"{base_name}.html"
    pdf_path = EXPORTS_DIR / f"{base_name}.pdf"

    html_content = build_official_html(meeting, mode=mode, include_transcript=include_transcript)
    html_path.write_text(html_content, encoding="utf-8")

    browser = _find_edge_or_chrome()
    if not browser:
        raise RuntimeError("រកមិនឃើញ Microsoft Edge ឬ Google Chrome សម្រាប់បំលែង PDF ទេ។")

    cmd = [
        browser,
        "--headless=new",
        "--disable-gpu",
        "--no-sandbox",
        "--disable-dev-shm-usage",
        "--no-pdf-header-footer",
        f"--print-to-pdf={str(pdf_path.resolve())}",
        html_path.resolve().as_uri(),
    ]
    _nw = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="ignore", timeout=60, creationflags=_nw)
    if not pdf_path.exists():
        # Retry with legacy --headless flag if --headless=new isn't supported
        cmd[1] = "--headless"
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="ignore", timeout=60, creationflags=_nw)

    try:
        html_path.unlink(missing_ok=True)
    except Exception:
        pass

    if not pdf_path.exists():
        raise RuntimeError(f"PDF export failed: {res.stderr}")
    return pdf_path


def _ts_to_srt(ts: str, fallback_sec: int = 0) -> str:
    parts = re.findall(r"\d+", str(ts or ""))
    if len(parts) == 3:
        h, m, s = int(parts[0]), int(parts[1]), int(parts[2])
    elif len(parts) == 2:
        h, m, s = 0, int(parts[0]), int(parts[1])
    else:
        h, m, s = fallback_sec // 3600, (fallback_sec % 3600) // 60, fallback_sec % 60
    return f"{h:02d}:{m:02d}:{s:02d},000"


def export_srt(meeting: Dict[str, Any]) -> Path:
    """Exports Smean Studio-style timestamped Khmer .srt subtitles."""
    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    out_path = EXPORTS_DIR / f"{_safe_filename(meeting['title'])}_{meeting['id'][:6]}.srt"
    lines: List[str] = []
    transcript = meeting.get("transcript") or []
    for idx, seg in enumerate(transcript, 1):
        start_srt = _ts_to_srt(seg.get("start", ""), (idx - 1) * 5)
        end_srt = _ts_to_srt(seg.get("end", ""), idx * 5)
        if end_srt <= start_srt:
            end_srt = _ts_to_srt("", idx * 5 + 3)
        speaker = seg.get("speaker_name") or ""
        prefix = f"[{speaker}] " if speaker else ""
        lines.append(f"{idx}\n{start_srt} --> {end_srt}\n{prefix}{seg.get('text', '').strip()}\n")
    if not lines:
        lines.append(f"1\n00:00:00,000 --> 00:00:05,000\n{meeting['title']}\n")
    out_path.write_text("\n".join(lines), encoding="utf-8-sig")
    return out_path


def export_txt(meeting: Dict[str, Any]) -> Path:
    """Exports clean UTF-8 plain text full report + transcript."""
    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    out_path = EXPORTS_DIR / f"{_safe_filename(meeting['title'])}_{meeting['id'][:6]}.txt"
    parts = [
        meeting.get("full_report") or meeting.get("summary_report") or meeting["title"],
        "\n\n========================================\nកំណត់ត្រាសម្លេងពេញលេញ (Full Transcript)\n========================================\n",
    ]
    for seg in meeting.get("transcript") or []:
        parts.append(f"[{seg.get('start', '')}] {seg.get('speaker_name', '')} ({seg.get('speaker_role', '')})៖ {seg.get('text', '')}")
    out_path.write_text("\n".join(parts), encoding="utf-8-sig")
    return out_path


def export_excel_csv(meeting: Dict[str, Any]) -> Path:
    """Exports Smean.ai-style UTF-8-BOM Excel CSV with Action Items + Full Timestamped Transcript (perfect Khmer in MS Excel)."""
    import csv
    import io

    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    out_path = EXPORTS_DIR / f"{_safe_filename(meeting['title'])}_{meeting['id'][:6]}.csv"
    buf = io.StringIO()
    w = csv.writer(buf)

    w.writerow(["ប្រភេទទិន្នន័យ", "ម៉ោង/ល.រ", "អ្នកនិយាយ / អ្នកទទួលខុសត្រូវ", "តួនាទី / កាលកំណត់", "ខ្លឹមសារខ្មែរផ្លូវការ", "អត្ថបទដើម (បើមានបកប្រែ)"])
    for idx, act in enumerate(meeting.get("action_items") or [], 1):
        w.writerow([
            "ភារកិច្ចត្រូវអនុវត្ត",
            str(idx),
            act.get("owner", ""),
            act.get("deadline", ""),
            act.get("task", ""),
            act.get("priority", ""),
        ])
    for seg in meeting.get("transcript") or []:
        w.writerow([
            "កំណត់ត្រាសម្លេង",
            seg.get("start", ""),
            seg.get("speaker_name", ""),
            seg.get("speaker_role", ""),
            seg.get("text", ""),
            seg.get("original_text", ""),
        ])

    out_path.write_text(buf.getvalue(), encoding="utf-8-sig")
    return out_path
