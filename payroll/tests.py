from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import IntegrityError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .forms import AttendanceEntryForm, CashEntryForm, LoanForm, WageRunForm
from .models import AttendanceEntry, LedgerEntry, LoanRepayment, Worker, WorkerLoan
from .services.wages import allocate_loan_repayments, calculate_outstanding_advance, calculate_yearly_fund_balance, summarize_weekly_wage, summarize_worker_due


class WageCalculationTests(TestCase):
	def setUp(self):
		user_model = get_user_model()
		self.user = user_model.objects.create_user(username='ravi-owner', password='pass12345')
		self.worker = Worker.objects.create(
			user=self.user,
			name='Ravi',
			daily_wage=Decimal('600.00'),
			daily_fund_withholding=Decimal('50.00'),
		)

	def test_outstanding_advance_uses_advances_and_deductions(self):
		loan = WorkerLoan.objects.create(
			user=self.user,
			worker=self.worker,
			issued_on=date(2026, 5, 1),
			principal_amount=Decimal('1200.00'),
			daily_repayment_rate=Decimal('150.00'),
		)
		LoanRepayment.objects.create(loan=loan, repaid_on=date(2026, 5, 3), amount=Decimal('300.00'))

		self.assertEqual(calculate_outstanding_advance(self.worker), Decimal('900.00'))

	def test_weekly_summary_tracks_attendance_and_automatic_deductions(self):
		AttendanceEntry.objects.create(worker=self.worker, work_date=date(2026, 5, 4), present=True)
		AttendanceEntry.objects.create(worker=self.worker, work_date=date(2026, 5, 5), present=False)
		AttendanceEntry.objects.create(worker=self.worker, work_date=date(2026, 5, 6), present=True)
		WorkerLoan.objects.create(
			user=self.user,
			worker=self.worker,
			issued_on=date(2026, 5, 2),
			principal_amount=Decimal('1000.00'),
			daily_repayment_rate=Decimal('100.00'),
		)

		summary = summarize_weekly_wage(
			worker=self.worker,
			week_start=date(2026, 5, 4),
		)

		self.assertEqual(summary['attendance_days'], 1)
		self.assertEqual(summary['gross_wage'], Decimal('600.00'))
		self.assertEqual(summary['yearly_fund_amount'], Decimal('50.00'))
		self.assertEqual(summary['loan_deduction_amount'], Decimal('100.00'))
		self.assertEqual(summary['net_payable'], Decimal('450.00'))
		self.assertEqual(summary['advance_balance_after'], Decimal('900.00'))

	def test_wage_form_keeps_only_core_fields(self):
		form = WageRunForm(
			user=self.user,
			data={
				'worker': self.worker.pk,
				'week_start': '2026-05-04',
				'paid_on': '2026-05-11',
				'notes': '',
			}
		)

		self.assertTrue(form.is_valid(), form.errors)
		self.assertNotIn('deduction_amount', form.fields)

	def test_allocate_loan_repayments_splits_amount_across_open_loans(self):
		first_loan = WorkerLoan.objects.create(
			user=self.user,
			worker=self.worker,
			issued_on=date(2026, 5, 1),
			principal_amount=Decimal('400.00'),
			daily_repayment_rate=Decimal('50.00'),
		)
		second_loan = WorkerLoan.objects.create(
			user=self.user,
			worker=self.worker,
			issued_on=date(2026, 5, 4),
			principal_amount=Decimal('500.00'),
			daily_repayment_rate=Decimal('75.00'),
		)

		repayments = allocate_loan_repayments(self.worker, date(2026, 5, 8), Decimal('550.00'))

		self.assertEqual(len(repayments), 2)
		self.assertEqual(repayments[0].loan, first_loan)
		self.assertEqual(repayments[0].amount, Decimal('400.00'))
		self.assertEqual(repayments[1].loan, second_loan)
		self.assertEqual(repayments[1].amount, Decimal('150.00'))


class WorkerDailyWageTests(TestCase):
	def setUp(self):
		user_model = get_user_model()
		self.user = user_model.objects.create_user(username='daily-owner', password='pass12345')

	def test_worker_backfills_daily_wage_from_legacy_weekly_wage(self):
		worker = Worker.objects.create(user=self.user, name='Hari', weekly_wage=Decimal('3600.00'))

		self.assertEqual(worker.daily_wage, Decimal('600.00'))

	def test_worker_form_uses_daily_wage_as_primary_input(self):
		from .forms import WorkerForm

		form = WorkerForm(
			user=self.user,
			data={
				'name': 'Leela',
				'daily_wage': '650.00',
				'daily_fund_withholding': '40.00',
				'is_active': 'on',
				'notes': '',
			},
		)

		self.assertTrue(form.is_valid(), form.errors)
		worker = form.save()
		self.assertEqual(worker.daily_wage, Decimal('650.00'))
		self.assertEqual(worker.daily_fund_withholding, Decimal('40.00'))
		self.assertEqual(worker.weekly_wage, Decimal('3900.00'))

	def test_worker_due_summary_uses_present_days_and_excludes_monday(self):
		worker = Worker.objects.create(user=self.user, name='Mohan', weekly_wage=Decimal('3600.00'))
		AttendanceEntry.objects.create(worker=worker, work_date=date(2026, 5, 4), present=True)
		AttendanceEntry.objects.create(worker=worker, work_date=date(2026, 5, 5), present=True)
		AttendanceEntry.objects.create(worker=worker, work_date=date(2026, 5, 6), present=True)
		LedgerEntry.objects.create(
			user=self.user,
			worker=worker,
			entry_date=date(2026, 5, 7),
			entry_type=LedgerEntry.EntryType.WAGE_PAYMENT,
			category='Weekly Wage',
			amount=Decimal('500.00'),
		)

		summary = summarize_worker_due(worker, start_date=date(2026, 5, 1), end_date=date(2026, 5, 31))

		self.assertEqual(summary['payable_days'], 2)
		self.assertEqual(summary['earned_wages'], Decimal('1200.00'))
		self.assertEqual(summary['paid_wages'], Decimal('500.00'))
		self.assertEqual(summary['wages_due'], Decimal('700.00'))


class WorkerDueViewTests(TestCase):
	def setUp(self):
		user_model = get_user_model()
		self.user = user_model.objects.create_user(username='due-owner', password='pass12345')
		self.worker = Worker.objects.create(user=self.user, name='Rekha', weekly_wage=Decimal('3600.00'))
		AttendanceEntry.objects.create(worker=self.worker, work_date=date(2026, 5, 5), present=True)
		AttendanceEntry.objects.create(worker=self.worker, work_date=date(2026, 5, 6), present=True)
		LedgerEntry.objects.create(
			user=self.user,
			worker=self.worker,
			entry_date=date(2026, 5, 7),
			entry_type=LedgerEntry.EntryType.WAGE_PAYMENT,
			category='Weekly Wage',
			amount=Decimal('600.00'),
		)

	def test_worker_detail_exposes_month_due_summary(self):
		self.client.force_login(self.user)
		response = self.client.get(reverse('worker-detail', args=[self.worker.pk]))

		self.assertEqual(response.status_code, 200)
		self.assertEqual(response.context['wage_due_summary']['wages_due'], Decimal('600.00'))
		self.assertContains(response, 'Cash due this month')
		self.assertContains(response, 'Account timeline')
		self.assertContains(response, 'Settle this week')
		self.assertGreaterEqual(len(response.context['account_timeline']), 3)


class AttendanceConstraintTests(TestCase):
	def test_attendance_is_unique_per_worker_and_day(self):
		user_model = get_user_model()
		user = user_model.objects.create_user(username='mina-owner', password='pass12345')
		worker = Worker.objects.create(user=user, name='Mina', weekly_wage=Decimal('3200.00'))
		AttendanceEntry.objects.create(worker=worker, work_date=date(2026, 5, 5), present=True)

		with self.assertRaises(IntegrityError):
			AttendanceEntry.objects.create(worker=worker, work_date=date(2026, 5, 5), present=False)


class PwaSupportTests(TestCase):
	def setUp(self):
		user_model = get_user_model()
		self.user = user_model.objects.create_user(username='owner', password='pass12345')

	def test_manifest_exposes_install_metadata(self):
		response = self.client.get(reverse('web-manifest'))

		self.assertEqual(response.status_code, 200)
		self.assertTrue(response['Content-Type'].startswith('application/manifest+json'))
		payload = response.json()
		self.assertEqual(payload['short_name'], 'Expenses')
		self.assertEqual(payload['display'], 'standalone')
		self.assertEqual(payload['start_url'], reverse('dashboard'))
		self.assertEqual(len(payload['shortcuts']), 3)

	def test_service_worker_is_served_from_root_scope(self):
		response = self.client.get(reverse('service-worker'))

		self.assertEqual(response.status_code, 200)
		self.assertEqual(response['Service-Worker-Allowed'], '/')
		self.assertIn('CACHE_NAME', response.content.decode())

	def test_authenticated_shell_registers_manifest_and_service_worker(self):
		self.client.force_login(self.user)
		response = self.client.get(reverse('dashboard'))

		self.assertContains(response, 'rel="manifest"')
		self.assertContains(response, reverse('service-worker'))


class UserIsolationTests(TestCase):
	def setUp(self):
		user_model = get_user_model()
		self.owner = user_model.objects.create_user(username='owner', password='pass12345')
		self.other_user = user_model.objects.create_user(username='other', password='pass12345')
		self.owner_worker = Worker.objects.create(user=self.owner, name='Asha', weekly_wage=Decimal('2100.00'))
		self.other_worker = Worker.objects.create(user=self.other_user, name='Bina', weekly_wage=Decimal('5100.00'))
		LedgerEntry.objects.create(
			worker=self.owner_worker,
			entry_date=date(2026, 5, 1),
			entry_type=LedgerEntry.EntryType.ADVANCE,
			category='Advance',
			amount=Decimal('400.00'),
		)
		LedgerEntry.objects.create(
			worker=self.other_worker,
			entry_date=date(2026, 5, 2),
			entry_type=LedgerEntry.EntryType.ADVANCE,
			category='Advance',
			amount=Decimal('1200.00'),
		)

	def test_dashboard_only_shows_current_users_workers(self):
		self.client.force_login(self.owner)
		response = self.client.get(reverse('dashboard'))

		self.assertEqual(response.context['dashboard_metrics']['active_workers'], 1)
		self.assertEqual(response.context['dashboard_metrics']['advances_this_month'], Decimal('400.00'))
		self.assertNotContains(response, 'Bina')

	def test_worker_detail_blocks_other_users_records(self):
		self.client.force_login(self.owner)
		response = self.client.get(reverse('worker-detail', args=[self.other_worker.pk]))

		self.assertEqual(response.status_code, 404)

	def test_forms_only_offer_current_users_workers(self):
		attendance_form = AttendanceEntryForm(user=self.owner)
		cash_form = CashEntryForm(user=self.owner)
		loan_form = LoanForm(user=self.owner)
		wage_form = WageRunForm(user=self.owner)

		self.assertQuerySetEqual(attendance_form.fields['worker'].queryset, [self.owner_worker], transform=lambda worker: worker)
		self.assertQuerySetEqual(cash_form.fields['worker'].queryset, [self.owner_worker], transform=lambda worker: worker)
		self.assertQuerySetEqual(loan_form.fields['worker'].queryset, [self.owner_worker], transform=lambda worker: worker)
		self.assertQuerySetEqual(wage_form.fields['worker'].queryset, [self.owner_worker], transform=lambda worker: worker)

	def test_cash_form_allows_business_expense_without_worker(self):
		form = CashEntryForm(
			user=self.owner,
			data={
				'entry_kind': 'OTHER_BUSINESS',
				'worker': '',
				'entry_date': '2026-05-11',
				'category': 'Electricity Bill',
				'amount': '1200.00',
				'notes': 'Workshop power',
			},
		)

		self.assertTrue(form.is_valid())


class WeeklyAttendanceBoardTests(TestCase):
	def setUp(self):
		user_model = get_user_model()
		self.user = user_model.objects.create_user(username='weekly-owner', password='pass12345')
		self.worker = Worker.objects.create(user=self.user, name='Kiran', weekly_wage=Decimal('3000.00'))
		self.week_start = timezone.localdate() - timedelta(days=timezone.localdate().weekday())
		AttendanceEntry.objects.create(worker=self.worker, work_date=self.week_start, present=True)
		AttendanceEntry.objects.create(worker=self.worker, work_date=self.week_start + timedelta(days=1), present=False)

	def test_dashboard_exposes_month_summary_metrics(self):
		self.client.force_login(self.user)
		response = self.client.get(reverse('dashboard'))

		self.assertEqual(response.status_code, 200)
		metrics = response.context['dashboard_metrics']
		self.assertIn('expenses_this_month', metrics)
		self.assertIn('wages_paid_this_month', metrics)
		self.assertIn('advances_this_month', metrics)

	def test_attendance_page_defaults_to_month_checkin(self):
		self.client.force_login(self.user)
		response = self.client.get(reverse('attendance-entry'))

		self.assertContains(response, 'Month check-in')
		self.assertFalse(response.context['show_day_editor'])

	def test_date_drilldown_exposes_worker_checklist(self):
		self.client.force_login(self.user)
		response = self.client.get(f"{reverse('attendance-entry')}?month={self.week_start:%Y-%m}&date={self.week_start.isoformat()}")

		self.assertEqual(response.status_code, 200)
		self.assertTrue(response.context['show_day_editor'])
		row = response.context['daily_attendance_rows'][0]
		self.assertEqual(row['worker'], self.worker)
		self.assertEqual(row['status'], 'Present')
		self.assertEqual(response.context['daily_summary']['present_count'], 1)

	def test_date_editor_bulk_save_updates_selected_workers(self):
		self.client.force_login(self.user)
		second_worker = Worker.objects.create(user=self.user, name='Lata', weekly_wage=Decimal('2800.00'))
		response = self.client.post(
			reverse('attendance-entry'),
			data={
				'month': f'{self.week_start:%Y-%m}',
				'date': self.week_start.isoformat(),
				'present_worker_ids': [str(second_worker.pk)],
			},
		)

		self.assertEqual(response.status_code, 302)
		self.assertFalse(AttendanceEntry.objects.get(worker=self.worker, work_date=self.week_start).present)
		self.assertTrue(AttendanceEntry.objects.get(worker=second_worker, work_date=self.week_start).present)

	def test_month_mode_shows_present_count_per_day(self):
		self.client.force_login(self.user)
		response = self.client.get(f"{reverse('attendance-entry')}?month={self.week_start:%Y-%m}")

		self.assertEqual(response.status_code, 200)
		self.assertEqual(response.context['attendance_mode'], 'month')
		month_cells = [
			cell
			for week in response.context['month_weeks']
			for cell in week
			if cell['date'] == self.week_start
		]
		self.assertEqual(month_cells[0]['present_count'], 1)


class DashboardOwnerViewTests(TestCase):
	def setUp(self):
		user_model = get_user_model()
		self.user = user_model.objects.create_user(username='owner-view', password='pass12345')
		self.worker_one = Worker.objects.create(user=self.user, name='Rita', weekly_wage=Decimal('4000.00'))
		self.worker_two = Worker.objects.create(user=self.user, name='Manoj', weekly_wage=Decimal('3600.00'))
		self.today = timezone.localdate()
		self.week_start = self.today - timedelta(days=self.today.weekday())

		AttendanceEntry.objects.create(worker=self.worker_one, work_date=self.today, present=True)
		if self.today != self.week_start:
			AttendanceEntry.objects.create(worker=self.worker_one, work_date=self.week_start, present=False)
		AttendanceEntry.objects.create(worker=self.worker_two, work_date=self.week_start + timedelta(days=1), present=True)

		LedgerEntry.objects.create(
			worker=self.worker_one,
			entry_date=self.week_start,
			entry_type=LedgerEntry.EntryType.ADVANCE,
			category='Advance',
			amount=Decimal('800.00'),
		)
		LedgerEntry.objects.create(
			worker=self.worker_two,
			entry_date=self.week_start + timedelta(days=1),
			entry_type=LedgerEntry.EntryType.OTHER,
			category='Travel',
			amount=Decimal('150.00'),
		)
		LedgerEntry.objects.create(
			worker=self.worker_one,
			entry_date=self.week_start + timedelta(days=2),
			entry_type=LedgerEntry.EntryType.WAGE_PAYMENT,
			category='Weekly Wage',
			amount=Decimal('2500.00'),
		)

	def test_dashboard_exposes_owner_metrics(self):
		self.client.force_login(self.user)
		response = self.client.get(reverse('dashboard'))

		self.assertEqual(response.status_code, 200)
		metrics = response.context['dashboard_metrics']
		self.assertEqual(metrics['active_workers'], 2)
		self.assertEqual(metrics['advances_this_month'], Decimal('800.00'))
		self.assertEqual(metrics['business_spend_this_month'], Decimal('150.00'))
		self.assertEqual(metrics['wages_paid_this_month'], Decimal('2500.00'))
		self.assertEqual(metrics['expenses_this_month'], Decimal('3450.00'))

	def test_dashboard_renders_money_first_sections(self):
		self.client.force_login(self.user)
		response = self.client.get(reverse('dashboard'))

		self.assertContains(response, 'Monthly Summary')
		self.assertContains(response, 'Expenses this month')
		self.assertContains(response, 'Workers due this month')
		self.assertContains(response, 'Open worker loans')


class ExpenseManagerViewTests(TestCase):
	def setUp(self):
		user_model = get_user_model()
		self.user = user_model.objects.create_user(username='expense-owner', password='pass12345')
		self.worker = Worker.objects.create(user=self.user, name='Suri', weekly_wage=Decimal('3800.00'))

	def test_expense_page_renders_loan_and_expense_sections(self):
		self.client.force_login(self.user)
		response = self.client.get(reverse('cash-entry'))

		self.assertContains(response, 'Money Entry')
		self.assertContains(response, 'New money entry')
		self.assertContains(response, 'New worker loan')
		self.assertNotContains(response, 'yearly advance')

	def test_expense_form_creates_business_expense_without_worker(self):
		self.client.force_login(self.user)
		response = self.client.post(
			reverse('cash-entry'),
			data={
				'form_name': 'expense',
				'expense-entry_kind': 'BILL',
				'expense-worker': '',
				'expense-entry_date': '2026-05-11',
				'expense-category': 'Electricity Bill',
				'expense-amount': '1200.00',
				'expense-notes': 'Office meter',
			},
		)

		self.assertEqual(response.status_code, 302)
		entry = LedgerEntry.objects.get(category='Electricity Bill')
		self.assertEqual(entry.user, self.user)
		self.assertIsNone(entry.worker)
		self.assertEqual(entry.entry_type, LedgerEntry.EntryType.OTHER)

	def test_expense_form_creates_worker_wage_payment(self):
		self.client.force_login(self.user)
		response = self.client.post(
			reverse('cash-entry'),
			data={
				'form_name': 'expense',
				'expense-entry_kind': 'WAGE_PAYMENT',
				'expense-worker': self.worker.pk,
				'expense-entry_date': '2026-05-11',
				'expense-category': '',
				'expense-amount': '1800.00',
				'expense-notes': 'Part payment',
			},
		)

		self.assertEqual(response.status_code, 302)
		entry = LedgerEntry.objects.get(entry_type=LedgerEntry.EntryType.WAGE_PAYMENT, worker=self.worker)
		self.assertEqual(entry.amount, Decimal('1800.00'))
		self.assertEqual(entry.category, 'Wage Payment')

	def test_worker_cash_page_switches_to_worker_transaction_mode(self):
		self.client.force_login(self.user)
		response = self.client.get(f"{reverse('cash-entry')}?worker={self.worker.pk}")

		self.assertContains(response, f"Record {self.worker.name}'s worker transactions")
		self.assertContains(response, 'Yearly fund payout')
		self.assertNotContains(response, 'Purchase or tools')

	def test_expense_form_creates_yearly_fund_payout(self):
		self.client.force_login(self.user)
		LedgerEntry.objects.create(
			user=self.user,
			worker=self.worker,
			entry_date=date(2026, 5, 1),
			entry_type=LedgerEntry.EntryType.YEARLY_FUND,
			category='Yearly Fund Holdback',
			amount=Decimal('300.00'),
		)
		response = self.client.post(
			reverse('cash-entry') + f'?worker={self.worker.pk}',
			data={
				'form_name': 'expense',
				'expense-entry_kind': 'YEARLY_FUND_PAYOUT',
				'expense-worker': self.worker.pk,
				'expense-entry_date': '2026-05-11',
				'expense-category': '',
				'expense-amount': '120.00',
				'expense-notes': 'Annual release',
			},
		)

		self.assertEqual(response.status_code, 302)
		entry = LedgerEntry.objects.get(entry_type=LedgerEntry.EntryType.YEARLY_FUND_PAYOUT, worker=self.worker)
		self.assertEqual(entry.amount, Decimal('120.00'))
		self.assertEqual(entry.category, 'Yearly Fund Payout')
		self.assertEqual(calculate_yearly_fund_balance(self.worker), Decimal('180.00'))

	def test_loan_form_creates_loan_and_matching_ledger_entry(self):
		self.client.force_login(self.user)
		response = self.client.post(
			reverse('cash-entry'),
			data={
				'form_name': 'loan',
				'loan-worker': self.worker.pk,
				'loan-issued_on': '2026-05-11',
				'loan-principal_amount': '1500.00',
				'loan-daily_repayment_rate': '150.00',
				'loan-notes': 'Equipment advance',
			},
		)

		self.assertEqual(response.status_code, 302)
		loan = WorkerLoan.objects.get(worker=self.worker)
		self.assertEqual(loan.principal_amount, Decimal('1500.00'))
		self.assertEqual(loan.daily_repayment_rate, Decimal('150.00'))
		ledger_entry = LedgerEntry.objects.get(entry_type=LedgerEntry.EntryType.ADVANCE, worker=self.worker)
		self.assertEqual(ledger_entry.amount, Decimal('1500.00'))

	def test_wage_run_creates_cash_payment_fund_holdback_and_loan_repayment(self):
		self.client.force_login(self.user)
		self.worker.daily_fund_withholding = Decimal('40.00')
		self.worker.save(update_fields=['daily_fund_withholding'])
		AttendanceEntry.objects.create(worker=self.worker, work_date=date(2026, 5, 5), present=True)
		WorkerLoan.objects.create(
			user=self.user,
			worker=self.worker,
			issued_on=date(2026, 5, 1),
			principal_amount=Decimal('500.00'),
			daily_repayment_rate=Decimal('100.00'),
		)

		response = self.client.post(
			reverse('wage-run-create'),
			data={
				'worker': self.worker.pk,
				'week_start': '2026-05-04',
				'paid_on': '2026-05-11',
				'notes': 'Weekly settlement',
				'confirm': '1',
			},
		)

		self.assertEqual(response.status_code, 302)
		self.assertTrue(LedgerEntry.objects.filter(worker=self.worker, entry_type=LedgerEntry.EntryType.WAGE_PAYMENT, amount=Decimal('493.33')).exists())
		self.assertTrue(LedgerEntry.objects.filter(worker=self.worker, entry_type=LedgerEntry.EntryType.YEARLY_FUND, amount=Decimal('40.00')).exists())
		self.assertTrue(LedgerEntry.objects.filter(worker=self.worker, entry_type=LedgerEntry.EntryType.DEDUCTION, amount=Decimal('100.00')).exists())
		self.assertEqual(calculate_yearly_fund_balance(self.worker), Decimal('40.00'))
