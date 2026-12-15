from django.db.models import Q

A_RESOLVER, EM_ANDAMENTO, PAGAS, ENCERRADAS = "a-resolver", "em-andamento", "pagas", "encerradas"
LABELS = {
    "": "Todos",
    A_RESOLVER: "A resolver",
    EM_ANDAMENTO: "Em andamento",
    PAGAS: "Pagas",
    ENCERRADAS: "Encerradas sem pagamento",
}
STAGES = [
    ("", "Documento ainda não confirmado"),
    ("autuacao", "Notificação de autuação"),
    ("penalidade", "Notificação de penalidade / multa aplicada"),
]
ACTIONS = [
    ("triagem", "Conferir notificação"),
    ("indicar", "Indicar condutor"),
    ("defesa", "Apresentar defesa"),
    ("recurso", "Apresentar recurso"),
    ("pagar", "Providenciar pagamento"),
]
PROTOCOLS = [
    ("indicar", "Indicação de condutor"),
    ("defesa", "Defesa"),
    ("recurso", "Recurso"),
]
CLOSURES = [("cancelada", "Cancelada"), ("arquivada", "Arquivada"), ("advertencia", "Convertida em advertência")]
LEGACY = {
    EM_ANDAMENTO: ("recurso", "em recurso"),
    PAGAS: ("paga", "pago"),
    ENCERRADAS: ("encerrada", "cancelada"),
}


def workflow_bucket(fine):
    if fine.workflow_state in LABELS and fine.workflow_state:
        return fine.workflow_state
    name = (fine.status.name or "").strip().lower()
    return next((key for key, names in LEGACY.items() if name in names), A_RESOLVER)


def bucket_filter(bucket):
    if not bucket:
        return Q()
    legacy = {
        key: Q(*[Q(status__name__iexact=name) for name in names], _connector=Q.OR)
        for key, names in LEGACY.items()
    }
    old = legacy.get(bucket, ~(legacy[EM_ANDAMENTO] | legacy[PAGAS] | legacy[ENCERRADAS]))
    return Q(workflow_state=bucket) | (Q(workflow_state="") & old)


def deadline_flag(deadline, today):
    if not deadline:
        return "Sem prazo informado"
    days = (deadline - today).days
    if days < 0:
        return "Prazo vencido"
    if days == 0:
        return "Vence hoje"
    if days <= 7:
        return "Vence em breve"
    return ""
