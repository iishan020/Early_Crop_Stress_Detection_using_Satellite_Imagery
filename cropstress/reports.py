from __future__ import annotations

import csv
import io
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle


def analysis_csv(field: dict, result: dict) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["Fieldwatch Sentinel-2 crop stress screening report"])
    writer.writerow(["Field", field["name"]])
    writer.writerow(["Field area (ha)", field["area_ha"]])
    writer.writerow(["Window start", result["start_date"]])
    writer.writerow(["Window end", result["end_date"]])
    writer.writerow([])
    writer.writerow(["Observation date", "Scene ID", "Mean NDVI", "Mean NDRE", "Mean NDMI", "Scene cloud cover (%)", "Valid pixels (%)", "Platform", "Bands used"])
    for row in result.get("observations", []):
        writer.writerow([row["date"], row.get("scene_id"), row.get("mean_ndvi"), row.get("mean_ndre"), row.get("mean_ndmi"), row.get("cloud_percent"), row.get("valid_pixel_percent"), row.get("platform"), ", ".join(row.get("bands_used", []))])
    writer.writerow([])
    writer.writerow(["Indicator", "Value"])
    for key, value in result["summary"].items():
        if not key.endswith("_image"):
            writer.writerow([key.replace("_", " ").title(), json_value(value)])
    assessment = result.get("cause_assessment") or {}
    if assessment.get("items"):
        writer.writerow([])
        writer.writerow(["Possible contributing factor", "Evidence", "Strength"])
        for item in assessment["items"]:
            writer.writerow([item.get("factor"), item.get("evidence"), item.get("strength", "")])
        writer.writerow(["Limitations", assessment.get("limitations", "")])
    return output.getvalue().encode("utf-8-sig")


def analysis_pdf(field: dict, result: dict) -> bytes:
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=letter, title="Fieldwatch field screening report")
    styles = getSampleStyleSheet()
    story = [Paragraph("Fieldwatch crop stress screening report", styles["Title"]), Spacer(1, 10)]
    story.append(Paragraph("This report screens vegetation-index anomalies. It does not diagnose disease or prove a specific stress cause.", styles["BodyText"]))
    story.append(Spacer(1, 12))
    summary = result["summary"]
    rows = [
        ["Field", escape(field["name"])], ["Field area", f"{field['area_ha']:.2f} ha"],
        ["Observation window", f"{result['start_date']} to {result['end_date']}"],
        ["Sentinel-2 scenes", str(summary.get("image_count", "—"))],
        ["Baseline scenes", str(summary.get("baseline_count", "—"))],
        ["Mean NDVI", _fmt(summary.get("mean_ndvi"))],
        ["Mean NDRE", _fmt(summary.get("mean_ndre"))],
        ["Mean NDMI", _fmt(summary.get("mean_ndmi"))],
        ["Potential stress area", _fmt(summary.get("stress_hectares"), " ha")],
        ["Potential stress pixels", _fmt(summary.get("stress_percent"), "%")],
        ["Valid pixel coverage", _fmt(summary.get("valid_pixel_percent"), "%")],
        ["Anomaly threshold", _fmt(summary.get("threshold"), " NDVI")],
        ["Spatial resolution", f"{summary.get('spatial_resolution_m', '—')} m"],
        ["Bands used", ", ".join(summary.get("bands_used", [])) or "—"],
    ]
    table = Table(rows, colWidths=[160, 330], hAlign="LEFT")
    table.setStyle(TableStyle([("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#edf4ee")), ("GRID", (0, 0), (-1, -1), .35, colors.HexColor("#cbd8ce")), ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 8), ("TOPPADDING", (0, 0), (-1, -1), 7)]))
    story.append(table)
    if summary.get("quality_warning"):
        story.extend([Spacer(1, 12), Paragraph(f"Data quality: {escape(summary['quality_warning'])}", styles["BodyText"])])
    if result.get("observations"):
        story.extend([Spacer(1, 16), Paragraph("Observation history", styles["Heading2"]), Spacer(1, 6)])
        trend = [["Date", "NDVI", "NDRE", "NDMI", "Cloud %", "Valid %"]] + [[x["date"], _fmt(x.get("mean_ndvi")), _fmt(x.get("mean_ndre")), _fmt(x.get("mean_ndmi")), _fmt(x.get("cloud_percent")), _fmt(x.get("valid_pixel_percent"))] for x in result["observations"]]
        trend_table = Table(trend, colWidths=[78, 62, 62, 62, 62, 62], repeatRows=1)
        trend_table.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#dceade")), ("GRID", (0, 0), (-1, -1), .3, colors.grey), ("ALIGN", (1, 1), (1, -1), "RIGHT")]))
        story.append(trend_table)
    assessment = result.get("cause_assessment") or {}
    if assessment.get("items"):
        story.extend([Spacer(1, 14), Paragraph("Possible contributing factors", styles["Heading2"]), Spacer(1, 5)])
        for item in assessment["items"]:
            story.append(Paragraph(f"<b>{escape(item.get('factor', 'Screening clue'))}:</b> {escape(item.get('evidence', ''))}", styles["BodyText"]))
            story.append(Spacer(1, 4))
        if assessment.get("limitations"):
            story.append(Paragraph(escape(assessment["limitations"]), styles["Italic"]))
    doc.build(story)
    return buffer.getvalue()


def _fmt(value: object, suffix: str = "") -> str:
    return f"{float(value):.2f}{suffix}" if value is not None else "Unavailable"


def json_value(value: object) -> str:
    if isinstance(value, (dict, list)):
        import json
        return json.dumps(value, ensure_ascii=False)
    return str(value)

