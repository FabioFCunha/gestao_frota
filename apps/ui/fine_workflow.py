from decimal import Decimal

from django import forms
from django.utils import timezone

from apps.fleet.fine_workflow import (
    ACTIONS, A_RESOLVER, CLOSURES, EM_ANDAMENTO, ENCERRADAS, PAGAS, PROTOCOLS, STAGES,
    workflow_bucket,
)


class FineWorkflowForm(forms.Form):
    baseline = forms.CharField(widget=forms.HiddenInput)
    operation = forms.ChoiceField(label="O que deseja registrar?", choices=[
        ("plan", "Definir próxima ação e prazo"),
        ("protocol", "Registrar envio e gerar protocolo interno"),
        ("pay", "Registrar pagamento"),
        ("close", "Encerrar sem pagamento"),
    ])
    stage = forms.ChoiceField(label="Documento recebido", choices=STAGES, required=False)
    next_action = forms.ChoiceField(label="Próxima ação", choices=[("", "Selecione")] + ACTIONS, required=False)
    deadline = forms.DateField(label="Prazo da próxima ação", required=False, widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}))
    protocol_kind = forms.ChoiceField(label="Tipo de protocolo", choices=[("", "Selecione")] + PROTOCOLS, required=False)
    protocol_ref = forms.CharField(label="Protocolo do órgão (opcional)", max_length=150, required=False)
    paid_amount = forms.DecimalField(label="Valor efetivamente pago (R$)", max_digits=10, decimal_places=2, min_value=Decimal("0.01"), required=False)
    paid_on = forms.DateField(label="Data do pagamento", required=False, widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}))
    proof = forms.FileField(label="Comprovante em PDF (até 5 MB)", required=False, widget=forms.ClearableFileInput(attrs={"accept": ".pdf,application/pdf"}))
    closure = forms.ChoiceField(label="Motivo do encerramento", choices=[("", "Selecione")] + CLOSURES, required=False)
    reason = forms.CharField(label="Observação ou referência", max_length=500, required=False, widget=forms.Textarea(attrs={"rows": 3}))

    def __init__(self, *args, fine, **kwargs):
        self.fine = fine
        super().__init__(*args, **kwargs)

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
        if self.fine.workflow_stage == "penalidade" and stage != "penalidade" and op != "pay":
            self.add_error("stage", "A penalidade já foi registrada para este auto.")
        required = {
            "plan": ("next_action", "deadline") if values.get("next_action") != "triagem" else ("next_action",),
            "protocol": ("protocol_kind",),
            "pay": ("paid_amount", "paid_on", "proof"),
            "close": ("closure", "reason"),
        }
        for name in required.get(op, ()):
            if not values.get(name) and name not in self.errors:
                self.add_error(name, "Preencha este campo.")
        if op == "plan" and values.get("next_action") in {"indicar", "defesa"} and stage != "autuacao":
            self.add_error("stage", "Selecione a notificação de autuação para esta ação.")
        if op == "plan" and values.get("next_action") in {"pagar", "recurso"} and stage != "penalidade":
            self.add_error("stage", "Confirme a penalidade para esta ação.")
        if op == "protocol":
            kind = values.get("protocol_kind")
            if kind and stage != ("penalidade" if kind == "recurso" else "autuacao"):
                self.add_error("stage", "Selecione o documento correspondente ao protocolo.")
        if op == "pay":
            if values.get("paid_on") and values["paid_on"] > timezone.localdate():
                self.add_error("paid_on", "A data do pagamento ainda não ocorreu.")
            # Um comprovante confirma a obrigação financeira, mesmo sem documento antigo cadastrado.
            values["stage"] = "penalidade"
        if values.get("proof") and op != "pay":
            self.add_error("proof", "Use o comprovante apenas para registrar pagamento.")
        return values

    def updates(self):
        v = self.cleaned_data
        op = v["operation"]
        state = {"plan": A_RESOLVER, "protocol": EM_ANDAMENTO, "pay": PAGAS, "close": ENCERRADAS}[op]
        return {
            "workflow_state": state,
            "workflow_stage": v["stage"],
            "next_action": v["next_action"] if op == "plan" else "",
            "action_deadline": v["deadline"] if op == "plan" else None,
            "protocol_kind": v["protocol_kind"] if op == "protocol" else "",
            "protocol_reference": v["protocol_ref"] if op == "protocol" else "",
            "payment_amount": v["paid_amount"] if op == "pay" else None,
            "payment_on": v["paid_on"] if op == "pay" else None,
            "closure_reason": v["closure"] if op == "close" else "",
        }
