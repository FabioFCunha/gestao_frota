"""Pilot: compare official results without changing infractions."""
import re
import unicodedata
from datetime import timedelta

from django import forms
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from apps.accounts.decorators import module_permission
from apps.fleet.fine_workflow import ENCERRADAS, PAGAS
from apps.fleet.models import AuditLog, VehicleFine, VehiclePlate
from apps.fleet.sector_scope import apply_sector_scope

ACTION = "CONFERENCIA PILOTO DETRAN"
SOURCE = "https://apps-portal.detran.rj.gov.br/multas/nadaConsta"
LIMIT = 5
STATUSES = {
    "encontrado": "Localizado, sem situação confirmada",
    "autuacao": "Notificação de autuação",
    "penalidade": "Penalidade",
    "recurso": "Em recurso",
    "paga": "Pago no órgão",
    "cancelada": "Cancelado no órgão",
}


def normalize_auto(value):
    token = value.strip().upper()
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9 ./-]{0,49}", token):
        raise ValueError("Número de auto inválido.")
    return re.sub(r"[^A-Z0-9]", "", token)


def parse_results(text):
    rows = {}
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) > 150:
        raise ValueError("Registre até 150 autos por consulta.")
    for index, line in enumerate(lines, 1):
        parts = line.split(";")
        if len(parts) > 2:
            raise ValueError(f"Linha {index}: use AUTO ou AUTO;SITUAÇÃO.")
        try:
            key = normalize_auto(parts[0])
        except ValueError:
            raise ValueError(f"Linha {index}: número de auto inválido.") from None
        status = parts[1].strip().casefold() if len(parts) == 2 else "encontrado"
        if status not in STATUSES:
            raise ValueError(f"Linha {index}: situação não reconhecida.")
        if key in rows and rows[key] != status:
            raise ValueError(f"Linha {index}: o mesmo auto veio com duas situações. Confirme na fonte.")
        rows[key] = status
    return rows


def differences(previous, current, local_ids):
    previous = previous or {}
    effects = []
    for auto, status in sorted(current.items()):
        old = previous.get(auto)
        if old and old != status:
            name = "Situação diferente da consulta anterior"
        elif not old and auto not in local_ids:
            name = "Localizado no órgão; não está cadastrado para este veículo"
        elif not old:
            name = "Localizado no órgão e no Transfrota"
        else:
            continue
        effects.append((auto, name, STATUSES.get(old, ""), STATUSES[status]))
    for auto in sorted(previous.keys() - current.keys()):
        effects.append((auto, "Não apareceu nesta consulta; conferir no órgão", STATUSES[previous[auto]], ""))
    return effects


def answer_pilot(question, queue, selected):
    normalized = "".join(c for c in unicodedata.normalize("NFKD", question.casefold())
                         if not unicodedata.combining(c))
    if any(term in normalized for term in ("prazo", "vence", "vencid", "prioridad", "urgente")):
        due = [f"{row['plate']}: {row['deadline']:%d/%m/%Y}" for row in queue if row["deadline"]]
        return ("Prazos vencidos ou nos próximos 7 dias: " + "; ".join(due)) if due else "Não há prazos vencidos ou nos próximos 7 dias registrados para os veículos do piloto."
    if any(term in normalized for term in ("mudou", "mudanca", "diferenca", "andamento")):
        mentioned = [item for item in queue if item["plate"].casefold() in normalized]
        target = mentioned[0] if len(mentioned) == 1 else selected
        if not target or len(mentioned) > 1:
            return "Escolha um veículo ou inclua uma única placa do piloto na pergunta."
        if not target["has_current"]:
            return f"{target['plate']}: ainda não há uma consulta concluída registrada."
        scope = "Desde a consulta anterior" if target["has_baseline"] else "Na primeira comparação com o Transfrota"
        changed = [f"{auto}: {reason}" + (f" ({before} → {after})" if before and after else f" ({after})" if after else "")
                   for auto, reason, before, after in target["changes"]]
        if not changed:
            return f"{scope}, não identifiquei diferenças para {target['plate']}."
        shown = "; ".join(changed[:8])
        extra = f"; mais {len(changed) - 8} no histórico da conferência" if len(changed) > 8 else ""
        return f"{scope}, para {target['plate']}: {shown}{extra}."
    if any(term in normalized for term in ("consult", "fila", "conferir")):
        due = [row["plate"] for row in queue if row["due"]]
        return ("A conferir: " + ", ".join(due) + ".") if due else "Nenhum veículo do piloto está com a conferência semanal pendente."
    return "No piloto, consigo responder sobre mudanças registradas, prazos próximos e veículos a conferir."


class PilotResultForm(forms.Form):
    vehicle = forms.ChoiceField(label="Veículo do piloto")
    autos = forms.CharField(label="Autos encontrados", max_length=14000, required=False,
                            widget=forms.Textarea(attrs={"rows": 5, "placeholder": "NÚMERO-DO-AUTO;penalidade"}))
    no_results = forms.BooleanField(label="O portal informou que não encontrou autos", required=False)

    def __init__(self, *args, vehicles, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["vehicle"].choices = [("", "Selecione")] + [(str(x.vehicle_id), x.plate) for x in vehicles]

    def clean(self):
        values = super().clean()
        has_text = bool(values.get("autos"))
        if has_text == bool(values.get("no_results")):
            raise forms.ValidationError("Informe os autos encontrados ou confirme que a consulta não encontrou autos. Não registre consulta incompleta.")
        try:
            values["observed"] = parse_results(values.get("autos") or "")
        except ValueError as error:
            self.add_error("autos", str(error))
        return values


@login_required
@module_permission("fleet.change_vehiclefine")
@require_http_methods(["GET", "POST"])
def fine_pilot(request):
    sector = request.GET.get("sector")
    scoped = apply_sector_scope(VehicleFine.objects.all(), request.user, sector, "vehicle__sector")
    vehicles = list(VehiclePlate.objects.filter(
        vehicle_id__in=scoped.values("vehicle_id").order_by(),
        vehicle__active=True, kind=VehiclePlate.CURRENT, ends_on__isnull=True,
    ).order_by("plate", "pk")[:LIMIT])
    by_id = {str(x.vehicle_id): x for x in vehicles}
    records = AuditLog.objects.filter(action=ACTION, entity_type="vehicle",
                                      entity_id__in=[x.vehicle_id for x in vehicles])
    form = PilotResultForm(request.POST if request.method == "POST" else None, vehicles=vehicles)
    if request.method == "POST" and form.is_valid():
        vehicle = by_id[form.cleaned_data["vehicle"]]
        entry = AuditLog.objects.create(user=request.user, module="veículos", action=ACTION,
                                        entity_type="vehicle", entity_id=vehicle.vehicle_id,
                                        new_values={"plate": vehicle.plate, "source": SOURCE,
                                                    "autos": form.cleaned_data["observed"]})
        from django.urls import reverse
        from urllib.parse import urlencode
        return redirect(reverse("fine_pilot") + "?" + urlencode(
            {"vehicle": str(vehicle.vehicle_id), "saved": str(entry.pk), **({"sector": sector} if sector else {})}))

    today = timezone.localdate()
    soon = today + timedelta(days=7)
    queue = []
    for item in vehicles:
        last_two = list(records.filter(entity_id=item.vehicle_id, new_values__plate=item.plate)
                        .order_by("-created_at", "-pk")[:2])
        local_fines = list(scoped.filter(vehicle_id=item.vehicle_id).select_related("status"))
        deadlines = [f.action_deadline for f in local_fines
                     if f.action_deadline and f.action_deadline <= soon and f.flow_key not in {PAGAS, ENCERRADAS}]
        last = last_two[0] if last_two else None
        due = not last or timezone.localdate(last.created_at) + timedelta(days=7) <= today
        local_ids = set()
        for fine in local_fines:
            try:
                local_ids.add(normalize_auto(fine.auto_number))
            except ValueError:
                continue
        current = (last.new_values or {}).get("autos", {}) if last else {}
        before = (last_two[1].new_values or {}).get("autos", {}) if len(last_two) > 1 else {}
        queue.append({"id": str(item.vehicle_id), "plate": item.plate,
                      "last": last, "due": due, "deadline": min(deadlines, default=None),
                      "changes": differences(before, current, local_ids),
                      "has_current": bool(last), "has_baseline": len(last_two) > 1})
    queue.sort(key=lambda item: (item["deadline"] is None, item["deadline"] or soon, not item["due"], item["plate"]))
    selected = next((x for x in queue if x["id"] == request.GET.get("vehicle")), None)
    if selected and request.method == "GET":
        form.initial["vehicle"] = selected["id"]
    question = request.GET.get("pergunta", "").strip()[:180]
    response = render(request, "ui/fine_pilot.html", {
        "form": form, "queue": queue, "selected": selected, "source": SOURCE,
        "status_labels": tuple(STATUSES.items()), "sector": sector,
        "question": question, "answer": answer_pilot(question, queue, selected) if question else "",
        "saved": bool(selected and selected["last"] and str(selected["last"].pk) == request.GET.get("saved")),
    })
    response["Cache-Control"] = "private, no-store"
    return response
