from django.db import migrations, models


class Migration(migrations.Migration):

	dependencies = [
		('payroll', '0005_worker_daily_fund_withholding'),
	]

	operations = [
		migrations.AlterField(
			model_name='ledgerentry',
			name='entry_type',
			field=models.CharField(
				choices=[
					('ADVANCE', 'Loan Given'),
					('WAGE_PAYMENT', 'Wage Payment'),
					('YEARLY_FUND', 'Yearly Fund Holdback'),
					('YEARLY_FUND_PAYOUT', 'Yearly Fund Payout'),
					('DEDUCTION', 'Loan Repayment'),
					('OTHER', 'Expense'),
				],
				max_length=20,
			),
		),
	]