import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("tirocinio", "0003_delete_auditlogentry"),
    ]

    operations = [
        migrations.AddField(
            model_name="loginthrottle",
            name="account",
            field=models.CharField(blank=True, db_index=True, default="", max_length=64),
        ),
        migrations.AddField(
            model_name="user",
            name="temporary_password_expires_at",
            field=models.DateTimeField(blank=True, editable=False, null=True),
        ),
        migrations.AddField(
            model_name="notification",
            name="company",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                to="tirocinio.company",
            ),
        ),
        migrations.AddField(
            model_name="notification",
            name="professor",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AlterField(
            model_name="notification",
            name="type",
            field=models.CharField(
                choices=[
                    ("HOURS_REACHED", "Hours Reached"),
                    ("INTERNSHIP_REQUEST_REMOVED", "Internship Request Removed"),
                    ("INTERNSHIP_INTERRUPTED", "Internship Interrupted"),
                    ("PASSWORD_RESET_BY_ADMIN", "Password Reset By Admin"),
                    ("PROFESSOR_CHANGED", "Professor Changed"),
                    ("STUDENTS_ASSIGNED", "Students Assigned"),
                    ("PROFESSOR_DEACTIVATED", "Professor Deactivated"),
                    ("ACCOUNT_DEACTIVATED", "Account Deactivated"),
                    ("DELEGATE_REPLACED", "Delegate Replaced"),
                ],
                max_length=32,
            ),
        ),
    ]
