from django.db import migrations


def hide_fallback_category(apps, schema_editor):
    # The old categorization put everything it could not recognize into this category.
    # It says nothing about a purchase, so it must be neither a hint nor an answer of Claude.
    apps.get_model('money', 'ExpenseCategory').objects.filter(
        pk=1, name='Indeterminately').update(for_categorized=False)


class Migration(migrations.Migration):

    dependencies = [
        ('money', '0032_claude_categorization'),
    ]

    operations = [
        migrations.RunPython(hide_fallback_category, migrations.RunPython.noop),
    ]
