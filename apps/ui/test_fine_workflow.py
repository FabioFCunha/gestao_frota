from datetime import date, timedelta
from types import SimpleNamespace

from django.core.files.uploadedfile import SimpleUploadedFile
from django.template.loader import get_template
from django.test import SimpleTestCase
from django.urls import reverse
from django.utils import timezone

from apps.fleet.fine_workflow import A_RESOLVER, EM_ANDAMENTO, PAGAS, deadline_flag, workflow_bucket
from .fine_workflow import FineWorkflowForm


class FineWorkflowTests(SimpleTestCase):
    def setUp(self):
        self.fine = SimpleNamespace(workflow_state="", workflow_stage="", status=SimpleNamespace(name="Em análise"))

    def form(self, operation, *, proof=None, **kwargs):
        return FineWorkflowForm(
            {"operation": operation, "baseline": "snapshot", **kwargs},
            {"proof": proof} if proof else None, fine=self.fine,
        )

    def test_legacy_analysis_does_not_imply_protocol(self):
        self.assertEqual(workflow_bucket(self.fine), A_RESOLVER)
        self.fine.status.name = "Recurso"
        self.assertEqual(workflow_bucket(self.fine), EM_ANDAMENTO)

    def test_missing_deadline_does_not_become_payment_due_date(self):
        form = self.form("plan", stage="autuacao", next_action="indicar")
        self.assertFalse(form.is_valid())
        self.assertIn("deadline", form.errors)
        form = self.form("plan", stage="autuacao", next_action="indicar", deadline="2026-12-22")
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.updates()["action_deadline"], date(2026, 12, 22))

    def test_signed_protocol_waits_for_answer_without_overdue_action(self):
        form = self.form("protocol", stage="penalidade", protocol_kind="recurso")
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.updates()["workflow_state"], EM_ANDAMENTO)
        self.assertIsNone(form.updates()["action_deadline"])
        self.assertEqual(form.updates()["protocol_reference"], "")

    def test_paid_needs_proof_actual_value_and_date(self):
        kwargs = {"paid_amount": "90.00", "paid_on": timezone.localdate().isoformat()}
        self.assertIn("proof", self.form("pay", **kwargs).errors)
        wrong = SimpleUploadedFile("false.pdf", b"invalid", content_type="application/pdf")
        self.assertIn("proof", self.form("pay", proof=wrong, **kwargs).errors)
        pdf = SimpleUploadedFile("proof.pdf", b"%PDF-1.7 test sample", content_type="application/pdf")
        form = self.form("pay", proof=pdf, **kwargs)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.updates()["workflow_state"], PAGAS)
        self.assertEqual(form.updates()["workflow_stage"], "penalidade")

    def test_notice_cannot_start_payment_plan(self):
        form = self.form("plan", stage="autuacao", next_action="pagar", deadline="2026-12-22")
        self.assertIn("stage", form.errors)

    def test_closed_auto_cannot_be_overwritten(self):
        self.fine.workflow_state = PAGAS
        self.assertFalse(self.form("plan", next_action="triagem").is_valid())

    def test_deadline_alerts(self):
        today = date(2026, 12, 15)
        self.assertEqual(deadline_flag(None, today), "Sem prazo informado")
        self.assertEqual(deadline_flag(today, today), "Vence hoje")
        self.assertEqual(deadline_flag(today - timedelta(days=1), today), "Prazo vencido")
        self.assertEqual(deadline_flag(today + timedelta(days=7), today), "Vence em breve")
        self.assertEqual(deadline_flag(today + timedelta(days=8), today), "")

    def test_application_entrypoint_and_templates(self):
        self.assertEqual(reverse("fine_list"), "/multas/")
        for filename in ("fine_status_update", "fine_list", "dossier"):
            get_template(f"ui/{filename}.html")
