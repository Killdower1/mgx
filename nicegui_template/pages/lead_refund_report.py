"""Owner-facing combined Lead Kemitraan, Partnership, and Claim Refund report."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
import json
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping


REFUND_UNAVAILABLE_MESSAGE = "Claim Refund belum tersedia di ERP"
DEFAULT_CONFIG_PATH = Path("/var/www/difotoin-dashboard/streamlit_template/config/erpnext_config.json")


@dataclass(frozen=True)
class RefundLoadResult:
    available: bool
    rows: list[dict[str, Any]]
    message: str
    method: str = "GET"


def default_date_range(today: date | None = None) -> tuple[date, date]:
    """Return the last 14 calendar days, including both endpoints."""
    end = today or date.today()
    return end - timedelta(days=13), end


def _as_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError:
        try:
            return datetime.strptime(text[:10], "%Y-%m-%d").date()
        except (TypeError, ValueError):
            return None


def _first_value(record: Mapping[str, Any], *keys: str, default: str = "-") -> str:
    for key in keys:
        value = record.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return default


def normalize_lead_rows(
    records: Iterable[Mapping[str, Any]], *, dataset: str
) -> list[dict[str, Any]]:
    """Normalize both lead doctypes into the report's shared, PII-safe shape."""
    rows: list[dict[str, Any]] = []
    for record in records:
        entry_type = _first_value(record, "tipe_entry", default="").casefold()
        is_internal = "internal" in entry_type or "backfill" in entry_type
        is_organic = "form partner" in entry_type or "organik" in entry_type
        if dataset == "kemitraan":
            subject = _first_value(record, "nama_lengkap", "lead_name", "name")
            location = _first_value(record, "kota_penempatan_mesin", "kota_domisili")
            pic_value = _first_value(record, "nama_sales_pic", "sales_pic")
        else:
            subject = _first_value(
                record,
                "nama_tempat",
                "nama_perusahaan__lembaga__venue_jika_ada",
                "nama_pic",
                "name",
            )
            location = _first_value(record, "kota_lokasi", "area_penempatan")
            pic_value = _first_value(record, "sales_pic_full", "sales_pic")
        rows.append({
            "id": _first_value(record, "name"),
            "dataset": dataset,
            "tanggal": _first_value(record, "tanggal_masuk", "creation", default=""),
            "nama": subject,
            "lokasi": location,
            "source": _first_value(record, "source_lead", "source", default="Tidak diketahui"),
            "source_group": (
                "Tim Internal / Backfill" if is_internal
                else "Form Partner / Organik" if is_organic
                else "Belum terklasifikasi"
            ),
            "status": _first_value(record, "status_lead", "status", default="Tidak diketahui"),
            "pic": pic_value,
        })
    return rows


def normalize_refund_rows(records: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Normalize Claim Refund records without retaining phone or credential fields."""
    rows: list[dict[str, Any]] = []
    for record in records:
        claim_id = _first_value(record, "name")
        invoice = _first_value(record, "sales_invoice", "invoice", default="")
        rows.append({
            "id": claim_id,
            "dataset": "refund",
            "tanggal": _first_value(record, "posting_date", "claim_date", "tanggal_claim", "creation", default=""),
            "nama": f"{claim_id} / {invoice}" if invoice else claim_id,
            "lokasi": _first_value(record, "reason", "refund_reason", "alasan", default="-"),
            "source": "Claim Refund",
            "source_group": "Claim Refund",
            "status": _first_value(record, "status", "workflow_state", "docstatus", default="Tidak diketahui"),
            "pic": _first_value(record, "pic", "owner", "modified_by"),
        })
    return rows


def fetch_claim_refunds(
    *,
    config: Mapping[str, Any] | None = None,
    config_path: Path = DEFAULT_CONFIG_PATH,
    request_get: Callable[..., Any] | None = None,
) -> RefundLoadResult:
    """Read Claim Refund from ERPNext using paginated GET requests only."""
    if config is None:
        try:
            loaded = json.loads(config_path.read_text(encoding="utf-8"))
            config = loaded if isinstance(loaded, dict) else {}
        except (OSError, json.JSONDecodeError):
            return RefundLoadResult(False, [], "Konfigurasi ERP tidak tersedia")
    base_url = str(config.get("url", "")).rstrip("/")
    api_key = str(config.get("api_key", ""))
    api_secret = str(config.get("api_secret", ""))
    if not base_url or not api_key or not api_secret:
        return RefundLoadResult(False, [], "Konfigurasi ERP tidak lengkap")
    if request_get is None:
        import requests
        request_get = requests.get

    headers = {"Authorization": f"token {api_key}:{api_secret}"}
    endpoint = f"{base_url}/api/resource/Claim%20Refund"
    rows: list[dict[str, Any]] = []
    limit_start = 0
    try:
        while True:
            response = request_get(
                endpoint,
                headers=headers,
                params={
                    "fields": json.dumps(["*"]),
                    "limit_page_length": 200,
                    "limit_start": limit_start,
                    "order_by": "creation desc",
                },
                timeout=30,
            )
            if response.status_code in (403, 404):
                return RefundLoadResult(False, [], REFUND_UNAVAILABLE_MESSAGE)
            if response.status_code != 200:
                return RefundLoadResult(False, [], f"Claim Refund gagal dimuat (HTTP {response.status_code})")
            batch = response.json().get("data", [])
            if not isinstance(batch, list):
                return RefundLoadResult(False, [], "Respons Claim Refund tidak valid")
            rows.extend(item for item in batch if isinstance(item, dict))
            if len(batch) < 200:
                break
            limit_start += 200
    except Exception as exc:
        return RefundLoadResult(False, [], f"Claim Refund gagal dimuat: {type(exc).__name__}")
    return RefundLoadResult(True, rows, "")


def build_summary(
    kemitraan_rows: Iterable[Mapping[str, Any]],
    partnership_rows: Iterable[Mapping[str, Any]],
    refund_rows: Iterable[Mapping[str, Any]],
) -> dict[str, int]:
    """Count report datasets while keeping lead origins and refunds distinct."""
    kemitraan = list(kemitraan_rows)
    partnership = list(partnership_rows)
    refunds = list(refund_rows)
    leads = kemitraan + partnership
    return {
        "lead_kemitraan": len(kemitraan),
        "lead_partnership": len(partnership),
        "claim_refund": len(refunds),
        "lead_total": len(leads),
        "form_partner_organic": sum(row.get("source_group") == "Form Partner / Organik" for row in leads),
        "internal_backfill": sum(row.get("source_group") == "Tim Internal / Backfill" for row in leads),
        "unclassified": sum(row.get("source_group") == "Belum terklasifikasi" for row in leads),
    }


def _pdf_safe(value: Any) -> str:
    text = str(value if value is not None else "-")
    return text.encode("latin-1", "replace").decode("latin-1").replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def build_pdf_bytes(
    *,
    start: date,
    end: date,
    summary: Mapping[str, int],
    kemitraan_rows: Iterable[Mapping[str, Any]],
    partnership_rows: Iterable[Mapping[str, Any]],
    refund_rows: Iterable[Mapping[str, Any]],
) -> bytes:
    """Build a dependency-free PDF from safe report columns only."""
    lines = [
        "Laporan Lead & Refund",
        f"Periode: {start.isoformat()} s/d {end.isoformat()} (inklusif)",
        (
            f"Lead: {summary.get('lead_total', 0)} | Kemitraan: {summary.get('lead_kemitraan', 0)} | "
            f"Partnership: {summary.get('lead_partnership', 0)} | Claim Refund: {summary.get('claim_refund', 0)}"
        ),
        (
            f"Form Partner / Organik: {summary.get('form_partner_organic', 0)} | "
            f"Tim Internal / Backfill: {summary.get('internal_backfill', 0)} | "
            f"Belum terklasifikasi: {summary.get('unclassified', 0)}"
        ),
    ]

    def add_table(title: str, rows: Iterable[Mapping[str, Any]]) -> None:
        lines.extend(["", title, "Tanggal | Nama / Dokumen | Lokasi | Sumber | Status | PIC"])
        materialized = list(rows)
        if not materialized:
            lines.append("Tidak ada data pada filter ini.")
            return
        for row in materialized:
            values = [row.get(key, "-") for key in ("tanggal", "nama", "lokasi", "source", "status", "pic")]
            lines.append(" | ".join(str(value or "-")[:34] for value in values))

    add_table("Lead Kemitraan", kemitraan_rows)
    add_table("Lead Partnership", partnership_rows)
    add_table("Claim Refund", refund_rows)

    width, height = 842, 595
    chunks = [lines[i:i + 34] for i in range(0, len(lines), 34)] or [[]]
    page_streams: list[bytes] = []
    for page_no, chunk in enumerate(chunks, start=1):
        commands = [f"BT /F1 9 Tf 1 0 0 1 28 {height - 25} Tm (Halaman {page_no}/{len(chunks)}) Tj ET"]
        y = height - 43
        for line in chunk:
            commands.append(f"BT /F1 8 Tf 1 0 0 1 28 {y} Tm ({_pdf_safe(line)}) Tj ET")
            y -= 15
        page_streams.append("\n".join(commands).encode("latin-1"))

    objects: list[bytes] = []
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    kids = " ".join(f"{3 + i * 2} 0 R" for i in range(len(page_streams)))
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {len(page_streams)} >>".encode("ascii"))
    font_object = 3 + len(page_streams) * 2
    for index, stream in enumerate(page_streams):
        content_object = 4 + index * 2
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width} {height}] /Resources << /Font << /F1 {font_object} 0 R >> >> /Contents {content_object} 0 R >>".encode("ascii")
        )
        objects.append(b"<< /Length " + str(len(stream)).encode("ascii") + b" >>\nstream\n" + stream + b"\nendstream")
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")

    output = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for number, obj in enumerate(objects, start=1):
        offsets.append(len(output))
        output.extend(f"{number} 0 obj\n".encode("ascii") + obj + b"\nendobj\n")
    xref_offset = len(output)
    output.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for offset in offsets[1:]:
        output.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    output.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF\n".encode("ascii")
    )
    return bytes(output)


def filter_report_rows(
    rows: Iterable[Mapping[str, Any]],
    *,
    start: date,
    end: date,
    source: str | None = None,
    status: str | None = None,
    pic: str | None = None,
) -> list[dict[str, Any]]:
    """Apply inclusive date and optional exact-match report filters."""
    result: list[dict[str, Any]] = []
    for original in rows:
        row = dict(original)
        row_date = _as_date(row.get("tanggal"))
        if row_date is None or not start <= row_date <= end:
            continue
        if source and source != "Semua" and str(row.get("source", "")).strip() != source:
            continue
        if status and status != "Semua" and str(row.get("status", "")).strip() != status:
            continue
        if pic and pic != "Semua" and str(row.get("pic", "")).strip() != pic:
            continue
        result.append(row)
    return result


REPORT_CARD_STYLE = (
    "background: linear-gradient(145deg, #1e1e2e, #181825); "
    "border: 1px solid #313244; border-radius: 14px; padding: 16px;"
)


def create_page(container: Any) -> None:
    """Render the combined, read-only owner report in NiceGUI."""
    from nicegui import ui
    from pages.login import get_current_email, get_current_name, get_current_role

    project_root = Path(__file__).resolve().parents[2]
    production_data = Path("/var/www/difotoin-dashboard/streamlit_template/data")
    local_data = project_root / "streamlit_template" / "data"

    def load_cache(filename: str) -> list[dict[str, Any]]:
        path = production_data / filename
        if not path.exists():
            path = local_data / filename
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        records = payload.get("records", []) if isinstance(payload, dict) else payload
        return [item for item in records if isinstance(item, dict)] if isinstance(records, list) else []

    kemitraan_rows = normalize_lead_rows(load_cache("lead_kemitraan_cache.json"), dataset="kemitraan")
    partnership_rows = normalize_lead_rows(load_cache("lead_partnership_cache.json"), dataset="partnership")
    refund_result = fetch_claim_refunds()
    refund_rows = normalize_refund_rows(refund_result.rows) if refund_result.available else []

    role = get_current_role()
    if role not in ("admin", "manager"):
        identities = {
            str(get_current_email() or "").strip().casefold(),
            str(get_current_name() or "").strip().casefold(),
        } - {""}

        def assigned_to_user(row: Mapping[str, Any]) -> bool:
            assigned = str(row.get("pic", "")).strip().casefold()
            return any(identity == assigned or identity in assigned or assigned in identity for identity in identities)

        kemitraan_rows = [row for row in kemitraan_rows if assigned_to_user(row)]
        partnership_rows = [row for row in partnership_rows if assigned_to_user(row)]
        refund_rows = [row for row in refund_rows if assigned_to_user(row)]

    all_rows = kemitraan_rows + partnership_rows + refund_rows
    start_default, end_default = default_date_range()

    container.clear()
    with container:
        with ui.row().classes("w-full items-start justify-between gap-3 mb-1"):
            with ui.column().classes("gap-0"):
                ui.label("📑 Laporan Lead & Refund").classes("text-2xl sm:text-3xl font-bold text-white")
                ui.label(
                    "Ringkasan owner: lead organik vs backfill internal, serta Claim Refund ERP."
                ).classes("text-sm text-[#a6adc8]")
            export_button = ui.button("Export PDF", icon="picture_as_pdf").props("unelevated color=red-8")

        ui.label(
            "Periode default 14 hari kalender, termasuk tanggal awal dan akhir. Claim Refund tidak digabung ke metrik lead."
        ).classes("text-xs text-[#6c7086] mb-4")

        source_options = ["Semua"] + sorted({str(row["source"]) for row in all_rows if row.get("source")})
        status_options = ["Semua"] + sorted({str(row["status"]) for row in all_rows if row.get("status")})
        pic_options = ["Semua"] + sorted({str(row["pic"]) for row in all_rows if row.get("pic") and row.get("pic") != "-"})

        with ui.card().classes("w-full mb-5").style(REPORT_CARD_STYLE):
            ui.label("Filter laporan").classes("text-sm font-semibold text-white mb-2")
            with ui.element("div").classes("grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-3 w-full"):
                start_input = ui.input("Tanggal mulai", value=start_default.isoformat()).props("type=date outlined dense dark")
                end_input = ui.input("Tanggal akhir", value=end_default.isoformat()).props("type=date outlined dense dark")
                source_select = ui.select(source_options, value="Semua", label="Sumber").props("outlined dense dark")
                status_select = ui.select(status_options, value="Semua", label="Status").props("outlined dense dark")
                pic_select = ui.select(pic_options, value="Semua", label="PIC").props("outlined dense dark")

        results_container = ui.column().classes("w-full gap-5")

        def current_filtered() -> tuple[date, date, list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]] | None:
            try:
                start = date.fromisoformat(str(start_input.value))
                end = date.fromisoformat(str(end_input.value))
            except ValueError:
                ui.notify("Tanggal filter tidak valid.", type="warning")
                return None
            if start > end:
                ui.notify("Tanggal mulai tidak boleh setelah tanggal akhir.", type="warning")
                return None
            kwargs = {
                "start": start,
                "end": end,
                "source": source_select.value,
                "status": status_select.value,
                "pic": pic_select.value,
            }
            return (
                start,
                end,
                filter_report_rows(kemitraan_rows, **kwargs),
                filter_report_rows(partnership_rows, **kwargs),
                filter_report_rows(refund_rows, **kwargs),
            )

        def metric_card(label: str, value: int, note: str, color: str) -> None:
            with ui.card().classes("w-full min-w-0").style(REPORT_CARD_STYLE):
                ui.label(label).classes("text-[11px] uppercase tracking-wide text-[#a6adc8]")
                ui.label(f"{value:,}".replace(",", ".")).classes("text-2xl font-bold").style(f"color:{color}")
                ui.label(note).classes("text-[10px] text-[#6c7086]")

        def report_table(title: str, rows: list[dict[str, Any]], include_origin: bool) -> None:
            with ui.card().classes("w-full overflow-hidden").style(REPORT_CARD_STYLE):
                with ui.row().classes("w-full items-center justify-between"):
                    ui.label(title).classes("text-base font-semibold text-white")
                    ui.badge(str(len(rows))).props("color=blue-grey-8")
                if not rows:
                    ui.label("Tidak ada data pada filter ini.").classes("text-sm text-[#a6adc8] py-4")
                    return
                columns = [
                    {"name": "tanggal", "label": "Tanggal", "field": "tanggal", "align": "left"},
                    {"name": "nama", "label": "Nama / Dokumen", "field": "nama", "align": "left"},
                    {"name": "lokasi", "label": "Lokasi / Alasan", "field": "lokasi", "align": "left"},
                    {"name": "source", "label": "Sumber", "field": "source", "align": "left"},
                ]
                if include_origin:
                    columns.append({"name": "source_group", "label": "Asal Input", "field": "source_group", "align": "left"})
                columns.extend([
                    {"name": "status", "label": "Status", "field": "status", "align": "left"},
                    {"name": "pic", "label": "PIC", "field": "pic", "align": "left"},
                ])
                safe_rows = [{key: row.get(key, "-") for key in {column["field"] for column in columns}} | {"_key": f"{row.get('dataset')}-{row.get('id')}"} for row in rows]
                ui.table(columns=columns, rows=safe_rows, row_key="_key", pagination=10).props(
                    "dense dark flat bordered wrap-cells rows-per-page-options='[10,25,50]'"
                ).classes("w-full overflow-x-auto")

        def render_results() -> None:
            results_container.clear()
            filtered = current_filtered()
            if filtered is None:
                return
            start, end, current_k, current_p, current_r = filtered
            summary = build_summary(current_k, current_p, current_r)
            with results_container:
                ui.label(f"Periode {start.strftime('%d/%m/%Y')} – {end.strftime('%d/%m/%Y')}").classes(
                    "text-xs text-[#a6adc8]"
                )
                with ui.element("div").classes("grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-3 w-full"):
                    metric_card("Total Lead", summary["lead_total"], "Kemitraan + Partnership", "#89b4fa")
                    metric_card("Form Partner / Organik", summary["form_partner_organic"], "Bukan backfill internal", "#a6e3a1")
                    metric_card("Tim Internal / Backfill", summary["internal_backfill"], "Input operasional", "#f9e2af")
                    metric_card("Belum Terklasifikasi", summary["unclassified"], "Asal input belum tercatat", "#fab387")
                    metric_card("Lead Kemitraan", summary["lead_kemitraan"], "Calon mitra franchise", "#cba6f7")
                    metric_card("Lead Partnership", summary["lead_partnership"], "Calon lokasi mesin", "#94e2d5")
                    metric_card("Claim Refund", summary["claim_refund"], "Tidak dihitung sebagai lead/SLA", "#f38ba8")

                report_table("Lead Kemitraan", current_k, True)
                report_table("Lead Partnership", current_p, True)
                if not refund_result.available:
                    with ui.card().classes("w-full border border-dashed border-[#585b70]").style(REPORT_CARD_STYLE):
                        ui.label("Claim Refund").classes("text-base font-semibold text-white")
                        ui.label(refund_result.message).classes("text-sm text-[#f9e2af]")
                        ui.label("Tidak ada angka refund atau SLA yang dibuat dari data pengganti.").classes("text-xs text-[#a6adc8]")
                else:
                    report_table("Claim Refund", current_r, False)

        def export_pdf() -> None:
            filtered = current_filtered()
            if filtered is None:
                return
            start, end, current_k, current_p, current_r = filtered
            pdf = build_pdf_bytes(
                start=start,
                end=end,
                summary=build_summary(current_k, current_p, current_r),
                kemitraan_rows=current_k,
                partnership_rows=current_p,
                refund_rows=current_r,
            )
            import tempfile
            path = Path(tempfile.gettempdir()) / f"laporan_lead_refund_{start:%Y%m%d}_{end:%Y%m%d}.pdf"
            path.write_bytes(pdf)
            ui.download(str(path))
            ui.notify("PDF sesuai filter aktif siap diunduh.", type="positive")

        export_button.on("click", export_pdf)
        for control in (start_input, end_input, source_select, status_select, pic_select):
            control.on("change", lambda _: render_results())
        render_results()
