"""Lazy, in-memory OOXML renderers. All text remains native and editable."""


def make_document(data):
    from docx import Document
    from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Mm, Pt, RGBColor

    doc = Document()
    page = doc.sections[0]
    page.page_width, page.page_height = Mm(210), Mm(297)
    page.left_margin = page.right_margin = Mm(24)
    page.top_margin = page.bottom_margin = Mm(22)
    for name, size, color in [("Normal", 11, "23354A"), ("Title", 25, "132D46"),
                              ("Heading 1", 15, "075B72"), ("List Bullet", 11, "23354A")]:
        style = doc.styles[name]
        style.font.name, style.font.size = "Calibri", Pt(size)
        style.font.color.rgb = RGBColor.from_string(color)
        style._element.rPr.rFonts.set(qn("w:eastAsia"), "微软雅黑")
        style.paragraph_format.line_spacing = 1.4
        style.paragraph_format.space_after = Pt(6)
        style.paragraph_format.widow_control = True
        if name in ("Title", "Heading 1"):
            style.font.bold = True
            style.paragraph_format.keep_with_next = True

    doc.add_heading(data["title"], level=0)
    for section in data["sections"]:
        doc.add_heading(section["heading"], level=1)
        for paragraph in section.get("paragraphs", []):
            doc.add_paragraph(paragraph)
        for bullet in section.get("bullets", []):
            doc.add_paragraph(bullet, style="List Bullet")
        if rows := section.get("table"):
            table = doc.add_table(rows=0, cols=len(rows[0]))
            table.style = "Table Grid"
            for index, values in enumerate(rows):
                row = table.add_row()
                if index == 0:
                    row._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
                for cell, value in zip(row.cells, values, strict=True):
                    cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
                    fill = OxmlElement("w:shd")
                    fill.set(qn("w:fill"), "134D61" if index == 0 else "F0F5F7" if index % 2 == 0 else "FFFFFF")
                    cell._tc.get_or_add_tcPr().append(fill)
                    p = cell.paragraphs[0]
                    p.paragraph_format.space_before = p.paragraph_format.space_after = Pt(4)
                    run = p.add_run(value)
                    run.font.size = Pt(10)
                    if index == 0:
                        run.bold = True
                        run.font.color.rgb = RGBColor.from_string("FFFFFF")

    footer = page.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    field = OxmlElement("w:fldSimple")
    field.set(qn("w:instr"), "PAGE")
    footer._p.append(field)
    return doc


def _add_columns(slide, spec):
    from pptx.chart.data import CategoryChartData
    from pptx.dml.color import RGBColor
    from pptx.enum.chart import XL_CHART_TYPE, XL_LABEL_POSITION
    from pptx.util import Pt

    data = CategoryChartData()
    data.categories = spec["categories"]
    data.add_series(spec["label"], spec["values"])
    shape = slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Pt(60), Pt(148), Pt(492), Pt(322), data)
    shape.name = "分类对比"
    chart = shape.chart
    chart.has_legend = False
    chart.has_title = True
    chart.chart_title.text_frame.text = spec["label"]
    chart.chart_title.text_frame.paragraphs[0].font.size = Pt(17)
    chart.font.name = "Arial"
    chart.font.size = Pt(13)
    chart.font.color.rgb = RGBColor.from_string("23354A")
    chart.value_axis.minimum_scale = 0
    chart.value_axis.maximum_scale = max(1.0, max(spec["values"]) * 1.25)
    chart.value_axis.visible = False
    chart.value_axis.has_major_gridlines = False
    plot = chart.plots[0]
    plot.gap_width = 70
    plot.has_data_labels = True
    plot.data_labels.position = XL_LABEL_POSITION.OUTSIDE_END
    plot.data_labels.font.size = Pt(16)
    plot.data_labels.font.bold = True
    fill = chart.series[0].format.fill
    fill.solid()
    fill.fore_color.rgb = RGBColor.from_string("007678")


def make_presentation(data):
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
    from pptx.oxml.xmlchemy import OxmlElement
    from pptx.util import Pt

    deck = Presentation()
    deck.slide_width, deck.slide_height = Pt(960), Pt(540)

    def page(color):
        # The title-only layout preserves the title in PowerPoint's native outline.
        slide = deck.slides.add_slide(deck.slide_layouts[5])
        fill = slide.background.fill
        fill.solid()
        fill.fore_color.rgb = RGBColor.from_string(color)
        return slide

    def text(slide, name, value, x, y, w, h, size, color, *, title=False, bold=False):
        box = slide.shapes.title if title else slide.shapes.add_textbox(Pt(x), Pt(y), Pt(w), Pt(h))
        box.left, box.top, box.width, box.height = Pt(x), Pt(y), Pt(w), Pt(h)
        box.name = name
        frame = box.text_frame
        frame.clear()
        frame.auto_size = MSO_AUTO_SIZE.NONE
        frame.word_wrap = True
        frame.vertical_anchor = MSO_ANCHOR.MIDDLE
        frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
        paragraph = frame.paragraphs[0]
        paragraph.alignment = PP_ALIGN.LEFT
        paragraph.space_before = paragraph.space_after = Pt(0)
        paragraph.line_spacing = 1.05
        run = paragraph.add_run()
        run.text = value
        run.font.name = "Arial"
        run.font.size = Pt(size)
        run.font.bold = bold
        run.font.color.rgb = RGBColor.from_string(color)
        props = run._r.get_or_add_rPr()
        props.set("lang", "zh-CN")
        east_asian = OxmlElement("a:ea")
        east_asian.set("typeface", "微软雅黑")
        props.append(east_asian)

    cover = page("102F46")
    subtitle = data["subtitle"]
    title_height = 78 if len(data["title"]) <= 17 else 144 if len(data["title"]) <= 34 else 240
    top = (540 - title_height - (105 if subtitle else 0)) // 2
    text(cover, "封面标题", data["title"], 70, top, 820, title_height, 44, "FFFFFF", title=True, bold=True)
    if subtitle:
        text(cover, "副标题", subtitle, 72, top + title_height + 5, 810, 108, 22, "B2DFDC")

    for number, item in enumerate(data["slides"], 2):
        slide = page("FBFCFC")
        text(slide, "标题", item["title"], 66, 30, 832, 108, 32, "102F46", title=True, bold=True)
        chart = item.get("chart")
        if chart:
            _add_columns(slide, chart)
        count = len(item["bullets"])
        line_height = min(116, 346 // count)
        top = 142 + (346 - count * line_height) // 2
        for index, point in enumerate(item["bullets"]):
            y = top + index * line_height
            text(slide, f"序号 {index + 1}", f"{index + 1:02}", 580 if chart else 67, y, 40, line_height, 18, "007678", bold=True)
            x = 624 if chart else 126
            text(slide, f"要点 {index + 1}", point, x, y, 896 - x, line_height,
                 19 if chart or count >= 4 else 23, "23354A")
        text(slide, "页码", str(number), 880, 494, 50, 24, 13, "4C6672")
        if item.get("notes"):
            slide.notes_slide.notes_text_frame.text = item["notes"]
    return deck
