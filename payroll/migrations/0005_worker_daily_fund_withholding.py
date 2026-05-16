from decimal import Decimal

from django.core.validators import MinValueValidator
from django.db import migrations, models


class Migration(migrations.Migration):

	dependencies = [
		('payroll', '0004_worker_daily_wage'),
	]

	operations = [
		migrations.AddField(
			model_name='worker',
			name='daily_fund_withholding',
			field=models.DecimalField(decimal_places=2, default=Decimal('0.00'), max_digits=10, validators=[MinValueValidator(Decimal('0.00'))]),
		),
	]