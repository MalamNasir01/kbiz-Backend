from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("inventory", "0001_initial"),
    ]

    operations = [
        migrations.RunSQL(
            sql="""
            CREATE OR REPLACE FUNCTION prevent_stock_movement_mutation()
            RETURNS trigger AS $$
            BEGIN
                RAISE EXCEPTION 'inventory_stockmovement rows are immutable and cannot be updated or deleted';
            END;
            $$ LANGUAGE plpgsql;

            DROP TRIGGER IF EXISTS trg_stock_movement_immutable ON inventory_stockmovement;
            CREATE TRIGGER trg_stock_movement_immutable
            BEFORE UPDATE OR DELETE ON inventory_stockmovement
            FOR EACH ROW
            EXECUTE FUNCTION prevent_stock_movement_mutation();
            """,
            reverse_sql="""
            DROP TRIGGER IF EXISTS trg_stock_movement_immutable ON inventory_stockmovement;
            DROP FUNCTION IF EXISTS prevent_stock_movement_mutation();
            """,
        ),
    ]
