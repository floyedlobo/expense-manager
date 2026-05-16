from decimal import Decimal, ROUND_HALF_UP

from django.core.validators import MinValueValidator
from django.db import migrations, models


SIX_DAY_WEEK = Decimal('6')


def backfill_daily_wages(apps, schema_editor):
	Worker = apps.get_model('payroll', 'Worker')
	for worker in Worker.objects.all():
		if worker.daily_wage and worker.daily_wage > Decimal('0.00'):
			continue
		if not worker.weekly_wage:
			continue
		worker.daily_wage = (worker.weekly_wage / SIX_DAY_WEEK).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
		worker.save(update_fields=['daily_wage'])


def reverse_backfill_daily_wages(apps, schema_editor):
	Worker = apps.get_model('payroll', 'Worker')
	Worker.objects.update(daily_wage=Decimal('0.00'))


class Migration(migrations.Migration):

	dependencies = [
		('payroll', '0003_expense_manager'),
	]

	operations = [
		migrations.AddField(
			model_name='worker',
			name='daily_wage',
			field=models.DecimalField(decimal_places=2, default=Decimal('0.00'), max_digits=10, validators=[MinValueValidator(Decimal('0.00'))]),
		),
		migrations.RunPython(backfill_daily_wages, reverse_backfill_daily_wages),
	]