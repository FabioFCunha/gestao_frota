from django.test import SimpleTestCase
from django.urls import reverse
from django.template.loader import get_template
from .fine_pilot import answer_pilot, differences, parse_results


class FinePilotTests(SimpleTestCase):
    def test_parse_deduplicates_and_normalizes(self):
        self.assertEqual(parse_results("I-123;penalidade\ni123;penalidade\nABC5"),
                         {"I123": "penalidade", "ABC5": "encontrado"})

    def test_conflicting_or_unrecognized_statuses_are_rejected(self):
        for value in ("A1;paga\nA1;cancelada", "A1;talvez", "texto: livre", "A1;a;b"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_results(value)

    def test_disappearance_is_never_payment(self):
        rows = differences({"A1": "penalidade", "B1": "autuacao"}, {"B1": "paga", "C1": "encontrado"}, {"A1", "B1"})
        self.assertEqual(len(rows), 3)
        self.assertEqual(next(x for x in rows if x[0] == "B1")[3], "Pago no órgão")
        self.assertEqual(next(x for x in rows if x[0] == "A1")[3], "")
        self.assertIn("não está cadastrado", next(x for x in rows if x[0] == "C1")[1])

    def test_chat_does_not_invent_unchecked_results(self):
        self.assertIn("ainda não há", answer_pilot("O que mudou para ABC1D23?", [
            {"plate": "ABC1D23", "has_current": False},
        ], None))
        self.assertIn("consigo responder", answer_pilot("pague o auto", [], None))

    def test_pilot_route_and_template(self):
        self.assertEqual(reverse("fine_pilot"), "/multas/conferencia/")
        get_template("ui/fine_pilot.html")
