from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("tirocinio", "0005_activate_invited_users"),
    ]

    operations = [
        migrations.AlterField(
            model_name="user",
            name="status",
            field=models.CharField(
                choices=[("ACTIVE", "Active"), ("DISABLED", "Disabled")],
                default="ACTIVE",
                max_length=16,
            ),
        ),
        migrations.DeleteModel(
            name="OneTimeToken",
        ),
        migrations.DeleteModel(
            name="PendingRegistration",
        ),
    ]
