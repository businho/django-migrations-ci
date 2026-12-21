from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("richapp", "0002_load_data"),
    ]

    operations = [
        # An object that isn't a table: the dump must bring it too.
        migrations.RunSQL(
            "CREATE VIEW richapp_depot_names AS SELECT id, name FROM richapp_zz_depot",
            "DROP VIEW richapp_depot_names",
        ),
    ]
