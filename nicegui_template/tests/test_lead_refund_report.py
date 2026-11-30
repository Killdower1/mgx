import io
import sys
import unittest
from unittest.mock import patch
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import auth_service
from services.auth_service import DEFAULT_ROLES
from pages.lead_refund_report import (
    REFUND_UNAVAILABLE_MESSAGE,
    build_pdf_bytes,
    build_summary,
    default_date_range,
    fetch_claim_refunds,
    filter_report_rows,
    normalize_lead_rows,
    normalize_refund_rows,
)


class LeadRefundReportFilteringTests(unittest.TestCase):
    def test_admin_manager_and_staff_have_report_route_permission(self):
        route = "/laporan-lead-refund"
        for role in ("admin", "manager", "staff"):
            self.assertIn(route, DEFAULT_ROLES[role])

    def test_saved_roles_cannot_remove_report_access_from_manager_or_staff(self):
        saved = [
            {"name": "manager", "permissions": ["/"]},
            {"name": "staff", "permissions": ["/"]},
        ]
        with patch.object(auth_service, "load_roles", return_value=saved):
            self.assertIn("/laporan-lead-refund", auth_service.get_allowed_routes("manager"))
            self.assertIn("/laporan-lead-refund", auth_service.get_allowed_routes("staff"))

    def test_default_range_is_fourteen_calendar_days_inclusive(self):
        start, end = default_date_range(date(2026, 11, 30))
        self.assertEqual(date(2026, 11, 17), start)
        self.assertEqual(date(2026, 11, 30), end)

        rows = [
            {"tanggal": "2026-11-16", "source": "Instagram", "status": "New", "pic": "Ani"},
            {"tanggal": "2026-11-17 00:00:00", "source": "Instagram", "status": "New", "pic": "Ani"},
            {"tanggal": "2026-11-30 23:59:59", "source": "Instagram", "status": "New", "pic": "Ani"},
            {"tanggal": "2026-12-01", "source": "Instagram", "status": "New", "pic": "Ani"},
        ]

        filtered = filter_report_rows(rows, start=start, end=end)

        self.assertEqual(["2026-11-17 00:00:00", "2026-11-30 23:59:59"], [row["tanggal"] for row in filtered])

    def test_source_status_and_pic_filters_are_combined(self):
        rows = [
            {"id": "1", "tanggal": "2026-11-20", "source": "Instagram", "status": "New", "pic": "Ani"},
            {"id": "2", "tanggal": "2026-11-20", "source": "Website", "status": "New", "pic": "Ani"},
            {"id": "3", "tanggal": "2026-11-20", "source": "Instagram", "status": "Live", "pic": "Ani"},
            {"id": "4", "tanggal": "2026-11-20", "source": "Instagram", "status": "New", "pic": "Budi"},
        ]

        filtered = filter_report_rows(
            rows,
            start=date(2026, 11, 17),
            end=date(2026, 11, 30),
            source="Instagram",
            status="New",
            pic="Ani",
        )

        self.assertEqual(["1"], [row["id"] for row in filtered])

    def test_form_partner_internal_and_unknown_origins_are_not_conflated(self):
        records = [
            {"name": "K-1", "tanggal_masuk": "2026-11-20", "tipe_entry": "Form Partner", "source_lead": "Website"},
            {"name": "K-2", "creation": "2026-11-21 08:00:00", "tipe_entry": "Tim Internal", "source_lead": "WhatsApp"},
            {"name": "P-1", "tanggal_masuk": "2026-11-22", "tipe_entry": "", "source_lead": "Instagram"},
            {"name": "P-2", "tanggal_masuk": "2026-11-23", "tipe_entry": "Backfill", "source_lead": "Instagram"},
        ]

        rows = normalize_lead_rows(records, dataset="partnership")

        self.assertEqual(
            ["Form Partner / Organik", "Tim Internal / Backfill", "Belum terklasifikasi", "Tim Internal / Backfill"],
            [row["source_group"] for row in rows],
        )

    def test_refund_404_or_403_is_an_honest_unavailable_empty_state(self):
        class Response:
            def __init__(self, status_code):
                self.status_code = status_code

            def json(self):
                return {"data": [{"name": "must-not-be-used"}]}

        for status_code in (403, 404):
            calls = []

            def fake_get(url, **kwargs):
                calls.append((url, kwargs))
                return Response(status_code)

            result = fetch_claim_refunds(
                config={"url": "https://erp.example", "api_key": "key", "api_secret": "secret"},
                request_get=fake_get,
            )

            self.assertFalse(result.available)
            self.assertEqual([], result.rows)
            self.assertEqual(REFUND_UNAVAILABLE_MESSAGE, result.message)
            self.assertEqual(1, len(calls))
            self.assertIn("/api/resource/Claim%20Refund", calls[0][0])
            self.assertEqual("GET", result.method)

    def test_refund_records_are_normalized_without_phone_fields(self):
        rows = normalize_refund_rows([
            {
                "name": "CR-0001",
                "posting_date": "2026-11-28",
                "status": "Approved",
                "sales_invoice": "SINV-1",
                "reason": "Duplikat",
                "owner": "finance@example.com",
                "phone": "081234567890",
            }
        ])

        self.assertEqual("CR-0001 / SINV-1", rows[0]["nama"])
        self.assertEqual("Duplikat", rows[0]["lokasi"])
        self.assertEqual("finance@example.com", rows[0]["pic"])
        self.assertNotIn("phone", rows[0])

    def test_summary_counts_each_table_and_lead_origin_without_mixing_refunds(self):
        kemitraan = [
            {"source_group": "Form Partner / Organik"},
            {"source_group": "Tim Internal / Backfill"},
        ]
        partnership = [
            {"source_group": "Form Partner / Organik"},
            {"source_group": "Belum terklasifikasi"},
        ]
        refunds = [{"id": "R-1"}, {"id": "R-2"}]

        summary = build_summary(kemitraan, partnership, refunds)

        self.assertEqual(
            {
                "lead_kemitraan": 2,
                "lead_partnership": 2,
                "claim_refund": 2,
                "lead_total": 4,
                "form_partner_organic": 2,
                "internal_backfill": 1,
                "unclassified": 1,
            },
            summary,
        )

    def test_pdf_contains_filtered_summary_but_omits_phones_and_credentials(self):
        row = {
            "tanggal": "2026-11-20",
            "nama": "Mitra Aman",
            "lokasi": "Bandung",
            "source": "Website",
            "source_group": "Form Partner / Organik",
            "status": "New",
            "pic": "Ani",
            "nomor_whatsapp": "081234567890",
            "api_secret": "super-secret",
        }
        pdf = build_pdf_bytes(
            start=date(2026, 11, 17),
            end=date(2026, 11, 30),
            summary=build_summary([row], [], []),
            kemitraan_rows=[row],
            partnership_rows=[],
            refund_rows=[],
        )

        self.assertTrue(pdf.startswith(b"%PDF-1.4"))
        self.assertIn(b"Mitra Aman", pdf)
        self.assertNotIn(b"081234567890", pdf)
        self.assertNotIn(b"super-secret", pdf)

        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(pdf), strict=True)
        self.assertGreaterEqual(len(reader.pages), 1)
        self.assertIn("Laporan Lead & Refund", reader.pages[0].extract_text())


if __name__ == "__main__":
    unittest.main()
