from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [("devtools", "0003_move_run_details")]

    operations = [migrations.RemoveField(model_name="benchmarkrun", name="details")]
