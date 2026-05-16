from datetime import timedelta
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Sum


class Worker(models.Model):
	user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='workers')
	name = models.CharField(max_length=120)
	daily_wage = models.DecimalField(
		max_digits=10,
		decimal_places=2,
		default=Decimal('0.00'),
		validators=[MinValueValidator(Decimal('0.00'))],
	)
	daily_fund_withholding = models.DecimalField(
		max_digits=10,
		decimal_places=2,
		default=Decimal('0.00'),
		validators=[MinValueValidator(Decimal('0.00'))],
	)
	weekly_wage = models.DecimalField(
		max_digits=10,
		decimal_places=2,
		validators=[MinValueValidator(Decimal('0.00'))],
	)
	is_active = models.BooleanField(default=True)
	notes = models.TextField(blank=True)
	created_at = models.DateTimeField(auto_now_add=True)
	updated_at = models.DateTimeField(auto_now=True)

	class Meta:
		ordering = ['name']

	SIX_DAY_WEEK = Decimal('6')

	def __str__(self):
		return f'{self.name} ({self.user})'

	def derive_daily_wage(self):
		if not self.weekly_wage:
			return Decimal('0.00')
		return (self.weekly_wage / self.SIX_DAY_WEEK).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

	def derive_weekly_wage(self):
		if not self.daily_wage:
			return Decimal('0.00')
		return (self.daily_wage * self.SIX_DAY_WEEK).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

	def save(self, *args, **kwargs):
		if self.daily_wage in {None, Decimal('0.00')} and self.weekly_wage:
			self.daily_wage = self.derive_daily_wage()
		elif self.weekly_wage in {None, Decimal('0.00')} and self.daily_wage:
			self.weekly_wage = self.derive_weekly_wage()
		super().save(*args, **kwargs)


class AppSetting(models.Model):
	user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='payroll_settings')

	class WeekStart(models.TextChoices):
		MONDAY = 'MONDAY', 'Monday'
		SUNDAY = 'SUNDAY', 'Sunday'

	currency_label = models.CharField(max_length=10, default='Rs')
	week_start = models.CharField(
		max_length=10,
		choices=WeekStart.choices,
		default=WeekStart.MONDAY,
	)
	transaction_categories = models.JSONField(
		default=list,
		blank=True,
		help_text='Optional custom categories for general cash entries.',
	)
	updated_at = models.DateTimeField(auto_now=True)

	def __str__(self):
		return f'App Settings for {self.user}'


class AttendanceEntry(models.Model):
	worker = models.ForeignKey(Worker, on_delete=models.CASCADE, related_name='attendance_entries')
	work_date = models.DateField()
	present = models.BooleanField(default=True)
	notes = models.CharField(max_length=255, blank=True)
	created_at = models.DateTimeField(auto_now_add=True)

	class Meta:
		ordering = ['-work_date', 'worker__name']
		constraints = [
			models.UniqueConstraint(
				fields=['worker', 'work_date'],
				name='unique_attendance_per_worker_per_day',
			)
		]

	def __str__(self):
		return f'{self.worker} on {self.work_date}'


class LedgerEntry(models.Model):
	class EntryType(models.TextChoices):
		ADVANCE = 'ADVANCE', 'Loan Given'
		WAGE_PAYMENT = 'WAGE_PAYMENT', 'Wage Payment'
		YEARLY_FUND = 'YEARLY_FUND', 'Yearly Fund Holdback'
		YEARLY_FUND_PAYOUT = 'YEARLY_FUND_PAYOUT', 'Yearly Fund Payout'
		DEDUCTION = 'DEDUCTION', 'Loan Repayment'
		OTHER = 'OTHER', 'Expense'

	user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='ledger_entries')
	worker = models.ForeignKey(Worker, null=True, blank=True, on_delete=models.CASCADE, related_name='ledger_entries')
	entry_date = models.DateField()
	entry_type = models.CharField(max_length=20, choices=EntryType.choices)
	category = models.CharField(max_length=100)
	amount = models.DecimalField(
		max_digits=10,
		decimal_places=2,
		validators=[MinValueValidator(Decimal('0.01'))],
	)
	notes = models.CharField(max_length=255, blank=True)
	wage_run = models.ForeignKey(
		'WageRun',
		null=True,
		blank=True,
		on_delete=models.SET_NULL,
		related_name='ledger_entries',
	)
	created_at = models.DateTimeField(auto_now_add=True)

	class Meta:
		ordering = ['-entry_date', '-created_at']

	def save(self, *args, **kwargs):
		if self.user_id is None and self.worker_id is not None:
			self.user = self.worker.user
		super().save(*args, **kwargs)

	def __str__(self):
		label = self.worker.name if self.worker_id else self.category
		return f'{label} {self.entry_type} {self.amount}'


class WorkerLoan(models.Model):
	user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='worker_loans')
	worker = models.ForeignKey(Worker, on_delete=models.CASCADE, related_name='loans')
	issued_on = models.DateField()
	principal_amount = models.DecimalField(
		max_digits=10,
		decimal_places=2,
		validators=[MinValueValidator(Decimal('0.01'))],
	)
	daily_repayment_rate = models.DecimalField(
		max_digits=10,
		decimal_places=2,
		default=Decimal('0.00'),
		validators=[MinValueValidator(Decimal('0.00'))],
	)
	notes = models.CharField(max_length=255, blank=True)
	created_at = models.DateTimeField(auto_now_add=True)

	class Meta:
		ordering = ['issued_on', 'id']

	@property
	def amount_repaid(self):
		return self.repayments.aggregate(total=Sum('amount'))['total'] or Decimal('0.00')

	@property
	def outstanding_amount(self):
		outstanding = self.principal_amount - self.amount_repaid
		return outstanding if outstanding > Decimal('0.00') else Decimal('0.00')

	@property
	def estimated_days_remaining(self):
		if self.daily_repayment_rate <= Decimal('0.00') or self.outstanding_amount <= Decimal('0.00'):
			return None
		return int((self.outstanding_amount / self.daily_repayment_rate).to_integral_value(rounding=ROUND_CEILING))

	@property
	def expected_completion_date(self):
		days_remaining = self.estimated_days_remaining
		if days_remaining is None:
			return None
		return self.issued_on + timedelta(days=days_remaining - 1)

	def __str__(self):
		return f'{self.worker} loan {self.principal_amount}'


class LoanRepayment(models.Model):
	loan = models.ForeignKey('WorkerLoan', on_delete=models.CASCADE, related_name='repayments')
	repaid_on = models.DateField()
	amount = models.DecimalField(
		max_digits=10,
		decimal_places=2,
		validators=[MinValueValidator(Decimal('0.01'))],
	)
	wage_run = models.ForeignKey(
		'WageRun',
		null=True,
		blank=True,
		on_delete=models.SET_NULL,
		related_name='loan_repayments',
	)
	notes = models.CharField(max_length=255, blank=True)
	created_at = models.DateTimeField(auto_now_add=True)

	class Meta:
		ordering = ['repaid_on', 'id']

	def __str__(self):
		return f'{self.loan.worker} repayment {self.amount}'


class WageRun(models.Model):
	user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='wage_runs')
	week_start = models.DateField()
	week_end = models.DateField()
	paid_on = models.DateField()
	notes = models.CharField(max_length=255, blank=True)
	created_at = models.DateTimeField(auto_now_add=True)

	class Meta:
		ordering = ['-paid_on', '-created_at']

	def __str__(self):
		return f'Wages paid {self.paid_on} for {self.user}'


class WageRunItem(models.Model):
	wage_run = models.ForeignKey(WageRun, on_delete=models.CASCADE, related_name='items')
	worker = models.ForeignKey(Worker, on_delete=models.CASCADE, related_name='wage_run_items')
	gross_wage = models.DecimalField(max_digits=10, decimal_places=2)
	deduction_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
	net_payable = models.DecimalField(max_digits=10, decimal_places=2)
	attendance_days = models.PositiveSmallIntegerField(default=0)
	advance_balance_after = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
	notes = models.CharField(max_length=255, blank=True)

	class Meta:
		ordering = ['worker__name']
		constraints = [
			models.UniqueConstraint(fields=['wage_run', 'worker'], name='unique_worker_per_wage_run')
		]

	def clean(self):
		if self.deduction_amount > self.gross_wage:
			raise ValidationError({'deduction_amount': 'Deduction cannot be greater than gross wage.'})
		if self.net_payable != self.gross_wage - self.deduction_amount:
			raise ValidationError({'net_payable': 'Net payable must equal gross wage minus deduction.'})

	def __str__(self):
		return f'{self.worker} net {self.net_payable}'
