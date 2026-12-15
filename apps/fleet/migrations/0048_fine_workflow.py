from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("fleet", "0047_driver_document_identity")]
    operations = [
        migrations.AddField(model_name="vehiclefine", name="workflow_state", field=models.CharField(max_length=20, blank=True, default="")),
        migrations.AddField(model_name="vehiclefine", name="workflow_stage", field=models.CharField(max_length=16, blank=True, default="", choices=[("", "Documento ainda não confirmado"), ("autuacao", "Notificação de autuação"), ("penalidade", "Notificação de penalidade / multa aplicada")])),
        migrations.AddField(model_name="vehiclefine", name="next_action", field=models.CharField(max_length=12, blank=True, default="")),
        migrations.AddField(model_name="vehiclefine", name="action_deadline", field=models.DateField(null=True, blank=True)),
        migrations.AddField(model_name="vehiclefine", name="protocol_kind", field=models.CharField(max_length=12, blank=True, default="")),
        migrations.AddField(model_name="vehiclefine", name="protocol_reference", field=models.CharField(max_length=150, blank=True, default="")),
        migrations.AddField(model_name="vehiclefine", name="payment_amount", field=models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)),
        migrations.AddField(model_name="vehiclefine", name="payment_on", field=models.DateField(null=True, blank=True)),
        migrations.AddField(model_name="vehiclefine", name="closure_reason", field=models.CharField(max_length=16, blank=True, default="")),
        migrations.CreateModel(
            name="VehicleFinePaymentEvidence",
            fields=[
                ("fine", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, primary_key=True, related_name="payment_evidence", serialize=False, to="fleet.vehiclefine")),
                ("pdf", models.BinaryField()),
            ],
        ),
    ]
