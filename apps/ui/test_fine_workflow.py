from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.template.loader import get_template
from django.test import SimpleTestCase
from django.urls import reverse
from django.utils import timezone

from apps.fleet.fine_workflow import A_RESOLVER, EM_ANDAMENTO, PAGAS, deadline_flag, workflow_bucket
from .fine_workflow import FineWorkflowForm, compatibility_status, history_movement_details, history_movement_title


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

    def test_paid_requires_value_and_date_but_proof_is_optional(self):
        kwargs = {"paid_amount": "90.00", "paid_on": timezone.localdate().isoformat()}
        no_proof = self.form("pay", **kwargs)
        self.assertTrue(no_proof.is_valid(), no_proof.errors)
        self.assertEqual(no_proof.updates()["workflow_state"], PAGAS)
        self.assertIn("paid_amount", self.form("pay", paid_on=kwargs["paid_on"]).errors)
        self.assertIn("paid_on", self.form("pay", paid_amount="90.00").errors)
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
        self.assertFalse(self.form("pay", paid_amount="90.00", paid_on=timezone.localdate().isoformat()).is_valid())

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

    def guided(self, operation, tracking=None, **fields):
        return FineWorkflowForm(
            {"operation": operation, "baseline": "snapshot", **fields},
            fine=self.fine, tracking=tracking, guided=True,
        )

    def test_review_old_penalty_without_inventing_notice_or_payment(self):
        form = self.guided("review", reviewed_on="2026-12-01", review_result="open", nic_reference="NIC-DEMO")
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.updates(), {"workflow_state": A_RESOLVER, "workflow_stage": "penalidade",
                                          "next_action": "pagar", "action_deadline": None})
        self.assertEqual(form.tracking_updates()["nic_reference"], "NIC-DEMO")
        self.assertNotIn("contacted_on", form.tracking_updates())
        self.assertNotIn("payment_on", form.updates())

    def test_uncertain_old_review_does_not_confirm_a_debt(self):
        form = self.guided("review", reviewed_on="2026-12-01", review_result="unknown")
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.updates()["workflow_stage"], "")
        self.assertNotIn("next_action", form.updates())

    def test_contact_and_indication_are_separate(self):
        self.fine.workflow_stage = "autuacao"
        form = self.guided("contact", contacted_on="2026-12-02", tracking={"defense_due": "2026-12-28", "identified_driver_id": "driver-fixture",
                                     "identified_driver_name": "Motorista de teste"})
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.tracking_updates()["contact_driver_id"], "driver-fixture")
        form = self.guided("protocol", protocol_kind="indicar", filed_on="2026-12-04", protocol_ref="ORG-DEMO",
                           tracking=form.tracking_updates())
        driver = SimpleNamespace(pk="driver-fixture", name="Motorista de teste")
        form.data["indicated_driver"] = "driver-fixture"
        with patch.object(form.fields["indicated_driver"], "to_python", return_value=driver):
            self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.tracking_updates()["indicar_reference"], "ORG-DEMO")
        self.assertEqual(form.tracking_updates()["indicar_driver_id"], "driver-fixture")
        self.assertEqual(form.tracking_updates()["defense_due"], "2026-12-28")

    def test_dual_deadlines_are_stored_without_inference(self):
        form = self.guided("notice", stage="autuacao", received_on="2026-12-01",
                           indicated_due="2026-12-27", defense_due="2026-12-28")
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.tracking_updates()["defense_due"], "2026-12-28")
        self.assertEqual(form.updates()["action_deadline"], date(2026, 12, 27))
        self.assertNotIn("discount_due", form.tracking_updates())

    def test_close_preserves_document_and_needs_confirmed_outcome(self):
        self.fine.workflow_stage = "penalidade"
        self.assertIn("closure", self.guided("close").errors)
        form = self.guided("close", stage="autuacao", closure="cancelada", reason="Decisão recebida do órgão")
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.updates()["workflow_stage"], "penalidade")

    def test_legacy_paid_fine_cannot_be_reopened_by_review(self):
        self.fine.status.name = "Paga"
        form = self.guided("review", reviewed_on="2026-12-01", review_result="open")
        self.assertFalse(form.is_valid())

    def test_protocol_indication_requires_driver_but_defense_does_not(self):
        self.fine.workflow_stage = "autuacao"
        fields = {"filed_on": "2026-12-04", "protocol_ref": "ORG-DEMO"}
        self.assertIn("indicated_driver", self.guided("protocol", protocol_kind="indicar", **fields).errors)
        self.assertTrue(self.guided("protocol", protocol_kind="defesa", **fields).is_valid())

    def test_unavailable_driver_cannot_be_indicated(self):
        self.fine.workflow_stage = "autuacao"
        form = self.guided("protocol", protocol_kind="indicar", filed_on="2026-12-04",
                           protocol_ref="ORG-DEMO", indicated_driver="e8603ec3-488c-42a2-a4c2-914d30816d9e")
        self.assertIn("indicated_driver", form.errors)

    def test_contact_rejects_a_selected_driver_and_uses_saved_identity(self):
        self.fine.workflow_stage = "penalidade"
        saved = {"identified_driver_id": "saved-fixture", "identified_driver_name": "Motorista registrado"}
        alternate = SimpleNamespace(pk="alternative-fixture", name="Outro motorista")
        form = self.guided("contact", tracking=saved, contacted_on="2026-12-02", indicated_driver="alternative-fixture")
        with patch.object(form.fields["indicated_driver"], "to_python", return_value=alternate):
            self.assertFalse(form.is_valid())
        form = self.guided("contact", tracking=saved, contacted_on="2026-12-02")
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.tracking_updates()["contact_driver_id"], "saved-fixture")
        self.assertEqual(form.tracking_updates()["contacted_on"], "2026-12-02")
        self.assertNotIn("indicar_filed_on", form.tracking_updates())
        self.assertNotIn("protocol_kind", form.updates())

    def test_contact_without_registered_driver_must_wait(self):
        self.fine.workflow_stage = "autuacao"
        self.assertFalse(self.guided("contact", contacted_on="2026-12-02").is_valid())

    def test_contact_generates_internal_number_once_without_recording_official_filing(self):
        self.fine.workflow_stage = "autuacao"
        form = self.guided("contact", contacted_on="2026-12-02",
                           tracking={"identified_driver_id": "driver-fixture", "identified_driver_name": "Motorista de teste"})
        self.assertTrue(form.is_valid(), form.errors)
        allocate = Mock(return_value="MUL-2026-000123")
        data = form.tracking_updates(communication_number_factory=allocate)
        allocate.assert_called_once_with()
        self.assertEqual(data["contact_protocol_number"], "MUL-2026-000123")
        self.assertNotIn("indicar_filed_on", data)
        self.assertNotIn("protocol_kind", form.updates())
        updated = self.guided("contact", tracking=data, contacted_on="2026-12-03")
        self.assertTrue(updated.is_valid(), updated.errors)
        self.assertEqual(updated.tracking_updates(communication_number_factory=allocate)["contact_protocol_number"],
                         "MUL-2026-000123")
        allocate.assert_called_once_with()

    def test_notice_and_contact_do_not_require_protocol_keys_or_reset_status(self):
        self.fine.workflow_state = EM_ANDAMENTO
        form = self.guided("notice", stage="autuacao", received_on="2026-12-01")
        self.assertTrue(form.is_valid(), form.errors)
        update = form.updates()
        self.assertEqual(update["workflow_state"], EM_ANDAMENTO)
        self.assertNotIn("protocol_kind", update)
        self.assertIsNone(compatibility_status("notice", update))
        self.assertIsNone(compatibility_status("contact", update))
        self.assertIsNone(compatibility_status("review", update, "unknown"))
        self.assertEqual(compatibility_status("review", update, "open"), "Pendente")

    def test_legacy_protocol_payment_and_closure_statuses_are_preserved(self):
        self.assertEqual(compatibility_status("protocol", {"protocol_kind": "recurso"}), "Recurso")
        self.assertEqual(compatibility_status("protocol", {"protocol_kind": "indicar"}), "Em análise")
        self.assertEqual(compatibility_status("pay", {}), "Paga")
        self.assertEqual(compatibility_status("close", {"closure_reason": "cancelada"}), "Cancelada")

    def test_internal_driver_does_not_require_notice_or_generate_official_filing(self):
        driver = SimpleNamespace(pk="driver-fixture", name="Motorista de teste")
        for stage in ("", "autuacao", "penalidade"):
            with self.subTest(stage=stage):
                self.fine.workflow_stage = stage
                self.fine.workflow_state = EM_ANDAMENTO
                form = self.guided("identify", indicated_driver="driver-fixture")
                with patch.object(form.fields["indicated_driver"], "to_python", return_value=driver):
                    self.assertTrue(form.is_valid(), form.errors)
                allocate = Mock()
                data = form.tracking_updates(communication_number_factory=allocate)
                self.assertEqual(data["identified_driver_name"], "Motorista de teste")
                self.assertNotIn("indicar_filed_on", data)
                self.assertNotIn("contacted_on", data)
                allocate.assert_not_called()
                self.assertEqual(form.updates(), {"workflow_state": EM_ANDAMENTO, "workflow_stage": stage})

    def test_internal_driver_selection_required(self):
        self.fine.workflow_stage = "penalidade"
        self.assertIn("indicated_driver", self.guided("identify").errors)

    def test_intake_accepts_three_entry_stages_and_has_no_vehicle_assignment_field(self):
        from .forms import FineIntakeForm
        form = FineIntakeForm()
        self.assertEqual([k for k, _ in form.fields["workflow_stage"].choices],
                         ["", "autuacao", "penalidade"])
        self.assertEqual(form.fields["workflow_stage"].clean("penalidade"), "penalidade")
        self.assertNotIn("driver", form.fields)


class FineHistoryMovementTests(SimpleTestCase):
    def test_existing_events_show_the_recorded_action_even_when_status_did_not_change(self):
        for data, expected in (
            ({"evento": "notice", "workflow_stage": "autuacao"}, "Recebimento da notificação de autuação registrado"),
            ({"evento": "notice", "workflow_stage": "penalidade"}, "Recebimento da notificação de penalidade registrado"),
            ({"evento": "contact"}, "Comunicação ao motorista registrada"),
            ({"evento": "identify"}, "Condutor registrado no Transfrota"),
            ({"evento": "review"}, "Conferência da multa antiga registrada"),
            ({"evento": "plan"}, "Próxima ação e prazo definidos"),
            ({"evento": "protocol", "protocol_kind": "indicar"}, "Envio da indicação do condutor registrado"),
            ({"evento": "protocol", "protocol_kind": "defesa"}, "Envio da defesa prévia registrado"),
            ({"evento": "protocol", "protocol_kind": "recurso"}, "Envio do recurso registrado"),
            ({"evento": "pay"}, "Pagamento registrado"),
            ({"evento": "close"}, "Auto encerrado sem pagamento"),
        ):
            with self.subTest(data=data):
                self.assertEqual(history_movement_title(
                    {"status": "A resolver"}, {"status": "A resolver", **data},
                ), expected)

    def test_legacy_entry_preserves_only_distinct_status_changes(self):
        self.assertEqual(history_movement_title({"status": "A resolver"}, {"status": "A resolver"}),
                         "Movimentação sem tipo registrado")
        self.assertEqual(history_movement_title({"status": "A resolver"}, {"status": "Paga"}),
                         "Situação alterada: A resolver → Paga")

    def test_dates_removed_from_summary_remain_attached_to_their_events(self):
        tracking = {"autuacao_received_on": "2026-04-01", "indicated_due": "2026-04-23",
                    "contacted_on": "2026-04-25", "contact_driver_name": "Condutor de teste"}
        self.assertEqual(history_movement_details({
            "evento": "notice", "workflow_stage": "autuacao", "acompanhamento": tracking,
        }), [("Recebida em", "01/04/2026"), ("Prazo para indicar condutor", "23/04/2026")])
        self.assertEqual(history_movement_details({"evento": "contact", "acompanhamento": tracking}),
                         [("Motorista comunicado em", "25/04/2026"), ("Motorista", "Condutor de teste")])


class ImportedInfractionRankingTests(SimpleTestCase):
    def test_ranking_merges_label_variants_and_uses_all_autos_for_share(self):
        from .fine_workflow import rank_imported_infractions
        prefix = "Detran-RJ / SEGOV / Importação\nInfração: "
        chart = rank_imported_infractions([
            prefix + "Velocidade  acima do limite",
            prefix + "velocidade acima do limite",
            prefix + "Estacionamento irregular",
            "Infração: não extrair de observações manuais",
            prefix + "Tipo A\nInfração: Tipo B",
        ], 5)
        self.assertEqual(chart["unclassified"], 2)
        self.assertEqual([row["quantity"] for row in chart["rows"]], [2, 1])
        self.assertEqual([row["share"] for row in chart["rows"]], [40, 20])
        self.assertEqual([row["width"] for row in chart["rows"]], [100, 50])

    def test_status_description_is_not_an_infraction_type(self):
        from .fine_workflow import imported_infraction_type
        for value in ("INFRACAO COM RECURSO", "Infração com recurso"):
            self.assertEqual(imported_infraction_type("Detran-RJ / SEGOV / Lote\nInfração: " + value), "")

    def test_ranking_limits_rows_and_supports_an_empty_selection(self):
        from .fine_workflow import rank_imported_infractions
        notes = [f"Detran-RJ / SEGOV / Importação\nInfração: Tipo {i}" for i in range(8)]
        self.assertEqual(len(rank_imported_infractions(iter(notes), 8)["rows"]), 6)
        self.assertEqual(rank_imported_infractions([], 0), {"unclassified": 0, "rows": []})
