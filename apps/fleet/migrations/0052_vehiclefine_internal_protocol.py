from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("fleet", "0048_fine_workflow")]
    operations = [
        migrations.AddField(
            model_name="vehiclefine", name="internal_protocol_number",
            field=models.CharField(max_length=32, blank=True, default=""),
        ),
        migrations.CreateModel(
            name="VehicleFineProtocol",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("fine", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="internal_protocols", to="fleet.vehiclefine")),
            ],
        ),
    ]
