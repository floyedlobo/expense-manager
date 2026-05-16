from decimal import Decimal

from django.conf import settings
from django.db import migrations, models
import django.core.validators


def populate_expense_manager_data(apps, schema_editor):
	LedgerEntry = apps.get_model('payroll', 'LedgerEntry')
	WorkerLoan = apps.get_model('payroll', 'WorkerLoan')
	LoanRepayment = apps.get_model('payroll', 'LoanRepayment')

	worker_loans = {}

	for entry in LedgerEntry.objects.select_related('worker', 'worker__user').order_by('entry_date', 'id'):
		if entry.worker_id is None:
			continue

		if entry.user_id is None:
			entry.user_id = entry.worker.user_id
			entry.save(update_fields=['user'])

		if entry.entry_type == 'ADVANCE':
			loan = WorkerLoan.objects.create(
				user_id=entry.user_id,
				worker_id=entry.worker_id,
				issued_on=entry.entry_date,
				principal_amount=entry.amount,
				daily_repayment_rate=Decimal('0.00'),
				notes=entry.notes,
			)
			worker_loans.setdefault(entry.worker_id, []).append(
				{
					'loan': loan,
					'outstanding': entry.amount,
				}
			)

	for entry in LedgerEntry.objects.select_related('worker').filter(entry_type='DEDUCTION').order_by('entry_date', 'id'):
		if entry.worker_id is None:
			continue

		remaining = entry.amount
		for loan_state in worker_loans.get(entry.worker_id, []):
			if remaining <= Decimal('0.00'):
				break
			if loan_state['outstanding'] <= Decimal('0.00'):
				continue

			allocated = min(loan_state['outstanding'], remaining)
			LoanRepayment.objects.create(
				loan=loan_state['loan'],
				repaid_on=entry.entry_date,
				amount=allocated,
				wage_run_id=entry.wage_run_id,
				notes=entry.notes,
			)
			loan_state['outstanding'] -= allocated
			remaining -= allocated


class Migration(migrations.Migration):

	dependencies = [
		migrations.swappable_dependency(settings.AUTH_USER_MODEL),
		('payroll', '0002_user_ownership'),
	]

	operations = [
		migrations.CreateModel(
			name='WorkerLoan',
			fields=[
				('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
				('issued_on', models.DateField()),
				('principal_amount', models.DecimalField(decimal_places=2, max_digits=10, validators=[django.core.validators.MinValueValidator(Decimal('0.01'))])),
				('daily_repayment_rate', models.DecimalField(decimal_places=2, default=Decimal('0.00'), max_digits=10, validators=[django.core.validators.MinValueValidator(Decimal('0.00'))])),
				('notes', models.CharField(blank=True, max_length=255)),
				('created_at', models.DateTimeField(auto_now_add=True)),
				('user', models.ForeignKey(on_delete=models.deletion.CASCADE, related_name='worker_loans', to=settings.AUTH_USER_MODEL)),
				('worker', models.ForeignKey(on_delete=models.deletion.CASCADE, related_name='loans', to='payroll.worker')),
			],
			options={'ordering': ['issued_on', 'id']},
		),
		migrations.CreateModel(
			name='LoanRepayment',
			fields=[
				('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
				('repaid_on', models.DateField()),
				('amount', models.DecimalField(decimal_places=2, max_digits=10, validators=[django.core.validators.MinValueValidator(Decimal('0.01'))])),
				('notes', models.CharField(blank=True, max_length=255)),
				('created_at', models.DateTimeField(auto_now_add=True)),
				('loan', models.ForeignKey(on_delete=models.deletion.CASCADE, related_name='repayments', to='payroll.workerloan')),
				('wage_run', models.ForeignKey(blank=True, null=True, on_delete=models.deletion.SET_NULL, related_name='loan_repayments', to='payroll.wagerun')),
			],
			options={'ordering': ['repaid_on', 'id']},
		),
		migrations.AddField(
			model_name='ledgerentry',
			name='user',
			field=models.ForeignKey(blank=True, null=True, on_delete=models.deletion.CASCADE, related_name='ledger_entries', to=settings.AUTH_USER_MODEL),
		),
		migrations.AlterField(
			model_name='ledgerentry',
			name='worker',
			field=models.ForeignKey(blank=True, null=True, on_delete=models.deletion.CASCADE, related_name='ledger_entries', to='payroll.worker'),
		),
		migrations.RunPython(populate_expense_manager_data, migrations.RunPython.noop),
		migrations.AlterField(
			model_name='ledgerentry',
			name='user',
			field=models.ForeignKey(on_delete=models.deletion.CASCADE, related_name='ledger_entries', to=settings.AUTH_USER_MODEL),
		),
	]