from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("audit", "0001_initial"),
    ]

    operations = [
        migrations.RunSQL(
            sql="""
            CREATE OR REPLACE FUNCTION prevent_audit_log_mutation()
            RETURNS trigger AS $$
            BEGIN
                RAISE EXCEPTION 'audit_auditlog rows are immutable and cannot be updated or deleted';
            END;
            $$ LANGUAGE plpgsql;

            DROP TRIGGER IF EXISTS trg_audit_log_immutable ON audit_auditlog;
            CREATE TRIGGER trg_audit_log_immutable
            BEFORE UPDATE OR DELETE ON audit_auditlog
            FOR EACH ROW
            EXECUTE FUNCTION prevent_audit_log_mutation();
            """,
            reverse_sql="""
            DROP TRIGGER IF EXISTS trg_audit_log_immutable ON audit_auditlog;
            DROP FUNCTION IF EXISTS prevent_audit_log_mutation();
            """,
        ),
    ]
