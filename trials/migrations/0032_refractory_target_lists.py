"""cb#5684: which drugs and drug classes a myeloma trial asks about (CB migration 0503)."""
from django.db import migrations, models

HELP_TEXTS = {
    'refractory_to_required_all': 'To which drugs or drug classes must the disease be refractory (all of them)?',
    'refractory_to_required_any': 'To which drugs or drug classes must the disease be refractory (at least one of them)?',
    'refractory_to_excluded': 'To which drugs or drug classes must the disease NOT be refractory (none of them)?',
    'not_refractory_to_any': 'For which drugs or drug classes is it enough that the disease is NOT refractory to one of them?',
    'demonstrated_non_refractory_required': 'Which drugs or drug classes must the patient have received without the disease being refractory to them (all of them)?',
}


class Migration(migrations.Migration):

    dependencies = [
        ('trials', '0031_calcium_attributes'),
    ]

    operations = [
        migrations.AddField(
            model_name='trial',
            name=name,
            field=models.JSONField(
                blank=True, db_default=[], default=list, null=True, help_text=help_text),
        )
        for name, help_text in HELP_TEXTS.items()
    ]
