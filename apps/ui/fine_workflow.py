from collections import Counter
from datetime import date
import unicodedata
from decimal import Decimal

from django import forms
from django.utils import timezone

from apps.fleet.models import Driver
from apps.fleet.fine_workflow import (
    ACTIONS, A_RESOLVER, CLOSURES, EM_ANDAMENTO, ENCERRADAS, PAGAS, PROTOCOLS, STAGES,
    workflow_bucket,
)


def imported_infraction_type(notes):
    """Read only the classified field from the Detran import, never free-form notes."""
    lines = (notes or "").splitlines()
    if not lines or not lines[0].startswith("Detran-RJ / SEGOV / "):
        return ""
    labels = {}
    for line in lines[1:]:
        if line.startswith("Infração: "):
            label = unicodedata.normalize("NFC", " ".join(line.removeprefix("Infração: ").split()))
            normalized = "".join(
                ch for ch in unicodedata.normalize("NFKD", label.casefold())
                if not unicodedata.combining(ch)
            )
            if label and normalized not in {"-", "—", "nao informado", "nao informada", "sem informacao", "n/a", "infracao com recurso"}:
                labels[label.casefold()] = label
    return next(iter(labels.values())) if len(labels) == 1 else ""


def rank_imported_infractions(notes_rows, total_autos, limit=6):
    counts, captions = Counter(), {}
    for notes in notes_rows:
        label = imported_infraction_type(notes)
        if label:
            key = label.casefold()
            counts[key] += 1
            captions[key] = min(captions.get(key, label), label)
    identified = sum(counts.values())
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:limit]
    largest = ranked[0][1] if ranked else 1
    return {
        "unclassified": total_autos - identified,
        "rows": [{"label": captions[key], "quantity": quantity,
                  "share": 100 * quantity / total_autos if total_autos else 0,
                  "width": round(100 * quantity / largest)}
                 for key, quantity in ranked],
    }


def compatibility_status(operation, update, review_result=None):
    """Synchronize legacy status only for actions that actually change it."""
    if operation == "protocol":
        return "Recurso" if update.get("protocol_kind") == "recurso" else "Em análise"
    if operation == "close":
        return "Cancelada" if update.get("closure_reason") == "cancelada" else "Encerrada"
    if operation == "review" and review_result == "open":
        return "Pendente"
    return {"plan": "Pendente", "pay": "Paga"}.get(operation)


def history_movement_title(previous, current):
    """Label the recorded action, not the status snapshot it produced."""
    previous, current = previous or {}, current or {}
    event = current.get("evento")
    if event == "notice":
        return {
            "autuacao": "Recebimento da notificação de autuação registrado",
            "penalidade": "Recebimento da notificação de penalidade registrado",
        }.get(current.get("workflow_stage"), "Recebimento da notificação registrado")
    if event == "protocol":
        return {
            "indicar": "Envio da indicação do condutor registrado",
            "defesa": "Envio da defesa prévia registrado",
            "recurso": "Envio do recurso registrado",
        }.get(current.get("protocol_kind"), "Envio ao órgão registrado")
    title = {
        "identify": "Condutor registrado no Transfrota",
        "contact": "Comunicação ao motorista registrada",
        "review": "Conferência da multa antiga registrada",
        "plan": "Próxima ação e prazo definidos",
        "pay": "Pagamento registrado",
        "close": "Auto encerrado sem pagamento",
    }.get(event)
    if title:
        return title
    old_status, new_status = previous.get("status"), current.get("status")
    if old_status and new_status and old_status != new_status:
        return f"Situação alterada: {old_status} → {new_status}"
    return "Movimentação sem tipo registrado"


def history_movement_details(current):
    current = current or {}
    tracking = current.get("acompanhamento") or {}
    event = current.get("evento")
    details = []

    def add_date(label, value):
        if value:
            try:
                details.append((label, date.fromisoformat(value).strftime("%d/%m/%Y")))
            except (TypeError, ValueError):
                pass

    if event == "notice":
        stage = current.get("workflow_stage")
        if stage in {"autuacao", "penalidade"}:
            add_date("Recebida em", tracking.get(stage + "_received_on"))
            fields = (("Prazo para indicar condutor", "indicated_due"), ("Prazo da defesa prévia", "defense_due")) if stage == "autuacao" else (("Prazo do recurso", "appeal_due"), ("Prazo do desconto", "discount_due"))
            for label, key in fields:
                add_date(label, tracking.get(key))
    elif event == "contact":
        add_date("Motorista comunicado em", tracking.get("contacted_on"))
        if tracking.get("contact_driver_name"):
            details.append(("Motorista", tracking["contact_driver_name"]))
    elif event == "plan":
        action = dict(ACTIONS).get(current.get("next_action"))
        if action:
            details.append(("Próxima ação", action))
        add_date("Prazo", current.get("action_deadline"))
    elif event == "pay":
        add_date("Pago em", current.get("payment_on"))
    return details


class IndicatedDriverField(forms.ModelChoiceField):
    def label_from_instance(self, driver):
        return driver.name if driver.active else f"{driver.name} (inativo)"


def registered_driver(tracking):
    for prefix in ("identified_driver", "indicar_driver"):
        identifier = tracking.get(prefix + "_id")
        name = tracking.get(prefix + "_name")
        if identifier and name:
            return identifier, name
    return None, None


class FineWorkflowForm(forms.Form):
    baseline = forms.CharField(widget=forms.HiddenInput)
    operation = forms.ChoiceField(label="O que deseja registrar?", choices=[
        ("notice", "Registrar notificação recebida"),
        ("contact", "Registrar comunicação ao motorista"),
        ("identify", "Registrar condutor no Transfrota"),
        ("review", "Conferir multa antiga"),
        ("plan", "Definir próxima ação e prazo"),
        ("protocol", "Registrar envio e gerar protocolo interno"),
        ("pay", "Registrar pagamento"),
        ("close", "Encerrar sem pagamento"),
    ])
    stage = forms.ChoiceField(label="Documento recebido", choices=STAGES, required=False)
    next_action = forms.ChoiceField(label="Próxima ação", choices=[("", "Selecione")] + ACTIONS, required=False)
    deadline = forms.DateField(label="Prazo da próxima ação", required=False, widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}))
    protocol_kind = forms.ChoiceField(label="Tipo de protocolo", choices=[("", "Selecione")] + PROTOCOLS, required=False)
    indicated_driver = IndicatedDriverField(
        label="Motorista a indicar", queryset=Driver.objects.none(), required=False,
        empty_label="Selecione o motorista cadastrado",
    )
    protocol_ref = forms.CharField(label="Protocolo do órgão (opcional)", max_length=150, required=False)
    paid_amount = forms.DecimalField(label="Valor efetivamente pago (R$)", max_digits=10, decimal_places=2, min_value=Decimal("0.01"), required=False)
    paid_on = forms.DateField(label="Data do pagamento", required=False, widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}))
    proof = forms.FileField(label="Comprovante em PDF (opcional, até 5 MB)", required=False, widget=forms.ClearableFileInput(attrs={"accept": ".pdf,application/pdf"}))
    closure = forms.ChoiceField(label="Motivo do encerramento", choices=[("", "Selecione")] + CLOSURES, required=False)
    reason = forms.CharField(label="Observação ou referência", max_length=500, required=False, widget=forms.Textarea(attrs={"rows": 3}))

    received_on = forms.DateField(label="Data de recebimento", required=False, widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}))
    indicated_due = forms.DateField(label="Prazo para indicar o condutor", required=False, widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}))
    defense_due = forms.DateField(label="Prazo para defesa prévia", required=False, widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}))
    appeal_due = forms.DateField(label="Prazo para recorrer", required=False, widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}))
    discount_due = forms.DateField(label="Prazo para pagar com desconto", required=False, widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}))
    contacted_on = forms.DateField(label="Data em que o motorista foi comunicado", required=False, widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}))
    filed_on = forms.DateField(label="Data do protocolo no órgão", required=False, widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}))
    reviewed_on = forms.DateField(label="Data da consulta ao órgão", required=False, widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}))
    review_result = forms.ChoiceField(label="Resultado da conferência", required=False, choices=[
        ("", "Selecione"), ("open", "Penalidade confirmada e ainda em aberto"),
        ("unknown", "Não consegui confirmar a situação"),
    ])
    nic_reference = forms.CharField(label="Número do auto de não indicação (NIC), se já emitido", max_length=80, required=False)

    def __init__(self, *args, fine, tracking=None, guided=False, driver_queryset=None, **kwargs):
        self.fine = fine
        self.tracking = tracking or {}
        self.guided = guided
        super().__init__(*args, **kwargs)
        if driver_queryset is not None:
            self.fields["indicated_driver"].queryset = driver_queryset

    def clean_proof(self):
        proof = self.cleaned_data.get("proof")
        if proof:
            if proof.size > 5 * 1024 * 1024 or not proof.name.lower().endswith(".pdf") or not proof.read(5) == b"%PDF-":
                raise forms.ValidationError("Anexe um PDF válido de até 5 MB.")
            proof.seek(0)
        return proof

    def clean(self):
        values = super().clean()
        op, stage = values.get("operation"), values.get("stage")
        bucket = workflow_bucket(self.fine)
        if self.fine.workflow_state in {PAGAS, ENCERRADAS}:
            raise forms.ValidationError("Este auto já foi concluído.")
        if bucket == PAGAS and op != "pay":
            raise forms.ValidationError("Este auto consta como pago. Complete apenas o registro de pagamento.")
        if bucket == ENCERRADAS and op != "close":
            raise forms.ValidationError("Este auto consta como encerrado. Complete apenas o motivo do encerramento.")
        if op in {"contact", "close", "review", "identify"}:
            stage = values["stage"] = self.fine.workflow_stage
        if op == "review" and values.get("review_result") == "open":
            stage = values["stage"] = "penalidade"
        if op == "protocol" and self.guided:
            stage = values["stage"] = self.fine.workflow_stage
        if self.fine.workflow_stage == "penalidade" and stage != "penalidade" and op != "pay":
            self.add_error("stage", "A penalidade já foi registrada para este auto.")
        required = {
            "plan": ("next_action", "deadline") if values.get("next_action") != "triagem" else ("next_action",),
            "notice": ("stage", "received_on"),
            "contact": ("contacted_on",),
            "identify": ("indicated_driver",),
            "review": ("reviewed_on", "review_result"),
            "protocol": ("protocol_kind", "filed_on", "protocol_ref") if self.guided else ("protocol_kind",),
            "pay": ("paid_amount", "paid_on"),
            "close": ("closure", "reason"),
        }
        if self.guided and op == "protocol" and values.get("protocol_kind") == "indicar" and not values.get("indicated_driver"):
            if "indicated_driver" not in self.errors:
                self.add_error("indicated_driver", "Selecione o motorista indicado no protocolo.")
        for name in required.get(op, ()):
            if not values.get(name) and name not in self.errors:
                self.add_error(name, "Preencha este campo.")
        for key in ("received_on", "contacted_on", "filed_on", "reviewed_on"):
            if values.get(key) and values[key] > timezone.localdate():
                self.add_error(key, "A data ainda não ocorreu.")
        if op == "contact" and self.guided:
            driver_id, _ = registered_driver(self.tracking)
            if not driver_id:
                self.add_error(None, "Registre primeiro quem dirigia neste auto em Condutor.")
            elif values.get("indicated_driver"):
                self.add_error(None, "A comunicação usa o condutor já registrado. Nenhum motorista pode ser selecionado nesta etapa.")
        elif op == "contact" and stage != "autuacao":
            self.add_error(None, "Registre a notificação de autuação antes de comunicar o motorista.")
        if op == "plan" and values.get("next_action") in {"indicar", "defesa"} and stage != "autuacao":
            self.add_error("stage", "Selecione a notificação de autuação para esta ação.")
        if op == "plan" and values.get("next_action") in {"pagar", "recurso"} and stage != "penalidade":
            self.add_error("stage", "Confirme a penalidade para esta ação.")
        if op == "protocol":
            kind = values.get("protocol_kind")
            if kind and stage != ("penalidade" if kind == "recurso" else "autuacao"):
                self.add_error(None, "Registre a notificação correspondente antes de informar o protocolo.")
        if op == "pay":
            if values.get("paid_on") and values["paid_on"] > timezone.localdate():
                self.add_error("paid_on", "A data do pagamento ainda não ocorreu.")
            # O pagamento registrado conclui o auto mesmo sem documento antigo cadastrado.
            values["stage"] = "penalidade"
        if values.get("proof") and op != "pay":
            self.add_error("proof", "Use o comprovante apenas para registrar pagamento.")
        return values

    def tracking_updates(self, communication_number_factory=None):
        v = self.cleaned_data
        op = v["operation"]
        data = dict(self.tracking)
        def keep(keys):
            for key in keys:
                val = v.get(key)
                if val is not None:
                    data[key] = val.isoformat() if isinstance(val, date) else val
        if op == "notice":
            data[v["stage"] + "_received_on"] = v["received_on"].isoformat()
            keep(("indicated_due", "defense_due") if v["stage"] == "autuacao" else ("appeal_due", "discount_due"))
        elif op == "contact":
            keep(("contacted_on",))
            driver_id, name = registered_driver(self.tracking)
            if driver_id:
                data["contact_driver_id"] = driver_id
                data["contact_driver_name"] = name
            if communication_number_factory is not None and not data.get("contact_protocol_number"):
                data["contact_protocol_number"] = communication_number_factory()
        elif op == "protocol" and v.get("filed_on"):
            data[v["protocol_kind"] + "_filed_on"] = v["filed_on"].isoformat()
            data[v["protocol_kind"] + "_reference"] = v["protocol_ref"]
        elif op == "review":
            keep(("reviewed_on", "review_result", "nic_reference"))
        driver = v.get("indicated_driver")
        if driver and op == "identify":
            data["identified_driver_id"] = str(driver.pk)
            data["identified_driver_name"] = driver.name
        elif driver and op == "protocol" and v.get("protocol_kind") == "indicar":
            data["indicar_driver_id"] = str(driver.pk)
            data["indicar_driver_name"] = driver.name
        elif op == "plan" and v.get("next_action") == "indicar":
            if driver:
                data["planned_driver_id"] = str(driver.pk)
                data["planned_driver_name"] = driver.name
            else:
                data.pop("planned_driver_id", None)
                data.pop("planned_driver_name", None)
        return data

    def updates(self):
        v = self.cleaned_data
        op = v["operation"]
        if op in {"notice", "contact", "review", "identify"}:
            state = workflow_bucket(self.fine)
            changed = {"workflow_state": state, "workflow_stage": v["stage"]}
            if op == "review" and v["review_result"] == "open":
                changed.update(workflow_state=A_RESOLVER, next_action="pagar", action_deadline=None)
            if op == "notice" or (op == "contact" and state == A_RESOLVER):
                data = self.tracking_updates()
                keys = (("indicated_due", "indicar"), ("defense_due", "defesa")) if v["stage"] == "autuacao" else (("appeal_due", "recurso"), ("discount_due", "pagar"))
                choices = sorted((data[key], priority, name) for priority, (key, name) in enumerate(keys) if data.get(key) and not data.get(name + "_filed_on"))
                if choices and state == A_RESOLVER:
                    deadline, _, name = choices[0]
                    changed.update(next_action=name, action_deadline=date.fromisoformat(deadline))
            return changed
        state = {"plan": A_RESOLVER, "protocol": EM_ANDAMENTO, "pay": PAGAS, "close": ENCERRADAS}[op]
        return {
            "workflow_state": state,
            "workflow_stage": v["stage"],
            "next_action": v["next_action"] if op == "plan" else "",
            "action_deadline": v["deadline"] if op == "plan" else None,
            "protocol_kind": v["protocol_kind"] if op == "protocol" else getattr(self.fine, "protocol_kind", ""),
            "protocol_reference": v["protocol_ref"] if op == "protocol" else getattr(self.fine, "protocol_reference", ""),
            "payment_amount": v["paid_amount"] if op == "pay" else None,
            "payment_on": v["paid_on"] if op == "pay" else None,
            "closure_reason": v["closure"] if op == "close" else "",
        }
