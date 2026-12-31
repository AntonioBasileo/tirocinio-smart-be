from django.db import migrations
from django.utils import timezone


def activate_invited(apps, schema_editor):
    """Who had not accepted the invitation keeps the account, with a temporary password that has
    already expired: they have no password, and an administrator gives them one."""
    users = apps.get_model("tirocinio", "User").objects.using(schema_editor.connection.alias)
    users.filter(status="INVITED").update(
        status="ACTIVE", temporary_password_expires_at=timezone.now()
    )


class Migration(migrations.Migration):
    dependencies = [
        ("tirocinio", "0004_temporary_passwords_and_notifications"),
    ]

    operations = [
        migrations.RunPython(activate_invited, migrations.RunPython.noop),
    ]
