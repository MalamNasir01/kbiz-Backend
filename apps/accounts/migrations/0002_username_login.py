from django.db import migrations, models


def email_becomes_username(apps, schema_editor):
    """Everyone who signs in today keeps typing exactly what they type now."""
    apps.get_model("accounts", "User").objects.update(username=models.F("email"))


class Migration(migrations.Migration):
    dependencies = [("accounts", "0001_initial")]

    operations = [
        migrations.AddField("user", "username", models.CharField(default="", max_length=254), preserve_default=False),
        migrations.RunPython(email_becomes_username, migrations.RunPython.noop),
        migrations.AlterField("user", "username", models.CharField(max_length=254, unique=True)),
        migrations.AlterField("user", "email", models.EmailField(blank=True, default="", max_length=254)),
        migrations.AddConstraint(
            "user",
            models.UniqueConstraint(
                condition=models.Q(("email", ""), _negated=True),
                fields=("email",),
                name="unique_user_email_when_set",
            ),
        ),
        migrations.AlterModelOptions("user", {"ordering": ["full_name", "username"]}),
    ]
