from calendar import Calendar
from datetime import date, timedelta
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.templatetags.static import static
from django.urls import reverse
from django.utils import timezone

from .forms import AttendanceEntryForm, CashEntryForm, LoanForm, WageRunForm, WorkerForm
from .models import AppSetting, AttendanceEntry, LedgerEntry, WageRun, WageRunItem, Worker, WorkerLoan
from .services.wages import allocate_loan_repayments, calculate_outstanding_advance, calculate_yearly_fund_balance, summarize_weekly_wage, summarize_worker_due


def get_app_settings(user=None):
	if user is None or not user.is_authenticated:
		return AppSetting()

	settings_obj, _ = AppSetting.objects.get_or_create(user=user)
	return settings_obj


def get_week_start_date(today, app_settings):
	if app_settings.week_start == AppSetting.WeekStart.SUNDAY:
		days_since_week_start = (today.weekday() + 1) % 7
	else:
		days_since_week_start = today.weekday()
	return today - timedelta(days=days_since_week_start)


def build_weekly_attendance_rows(workers, attendance_entries, week_days):
	attendance_map = {
		(entry.worker_id, entry.work_date): entry
		for entry in attendance_entries
	}
	rows = []
	for worker in workers:
		day_cells = []
		present_days = 0
		absent_days = 0
		unmarked_days = 0
		for day in week_days:
			entry = attendance_map.get((worker.pk, day))
			if entry is None:
				status = 'Unmarked'
				badge_class = 'status-badge is-unmarked'
				short_label = '-'
				unmarked_days += 1
			elif entry.present:
				status = 'Present'
				badge_class = 'status-badge'
				short_label = 'P'
				present_days += 1
			else:
				status = 'Absent'
				badge_class = 'status-badge is-off'
				short_label = 'A'
				absent_days += 1

			day_cells.append(
				{
					'date': day,
					'status': status,
					'badge_class': badge_class,
					'short_label': short_label,
					'entry': entry,
				}
			)

		rows.append(
			{
				'worker': worker,
				'days': day_cells,
				'present_days': present_days,
				'absent_days': absent_days,
				'unmarked_days': unmarked_days,
			}
		)
	return rows


def build_attention_workers(worker_summaries, weekly_attendance_rows, today_worker_ids):
	weekly_row_map = {row['worker'].pk: row for row in weekly_attendance_rows}
	attention_workers = []
	for item in worker_summaries:
		worker = item['worker']
		row = weekly_row_map.get(worker.pk)
		if row is None:
			continue

		issues = []
		missing_today = worker.pk not in today_worker_ids
		if missing_today:
			issues.append('Missing today')
		if row['absent_days']:
			issues.append(f"{row['absent_days']} absent")
		if row['unmarked_days']:
			issues.append(f"{row['unmarked_days']} unmarked")
		if item['outstanding_advance'] > Decimal('0.00'):
			issues.append(f"Loan {item['outstanding_advance']}")

		if not issues:
			continue

		attention_workers.append(
			{
				'worker': worker,
				'issues': issues,
				'missing_today': missing_today,
				'absent_days': row['absent_days'],
				'unmarked_days': row['unmarked_days'],
				'outstanding_advance': item['outstanding_advance'],
			}
		)

	attention_workers.sort(
		key=lambda item: (
			item['missing_today'],
			item['unmarked_days'],
			item['absent_days'],
			item['outstanding_advance'],
		),
		reverse=True,
	)
	return attention_workers


def build_worker_loan_summaries(loans):
	items = []
	for loan in loans:
		items.append(
			{
				'loan': loan,
				'worker': loan.worker,
				'principal_amount': loan.principal_amount,
				'amount_repaid': loan.amount_repaid,
				'outstanding_amount': loan.outstanding_amount,
				'daily_repayment_rate': loan.daily_repayment_rate,
				'expected_completion_date': loan.expected_completion_date,
			}
		)

	items.sort(key=lambda item: (item['outstanding_amount'], item['loan'].issued_on), reverse=True)
	return items


def build_worker_account_timeline(worker):
	timeline = []

	for entry in worker.attendance_entries.all().order_by('work_date', 'created_at'):
		payable_amount = worker.daily_wage if entry.present and entry.work_date.weekday() != 0 else Decimal('0.00')
		if entry.present and entry.work_date.weekday() == 0:
			summary = 'Present on Monday off. No wage added.'
		elif entry.present:
			summary = f'Daily wage added to the worker account.'
		else:
			summary = 'Absent day. No wage added.'

		timeline.append(
			{
				'date': entry.work_date,
				'sort_order': 10,
				'title': 'Present attendance' if entry.present else 'Absent attendance',
				'badge': 'Present' if entry.present else 'Absent',
				'badge_class': 'status-badge' if entry.present else 'status-badge is-off',
				'summary': summary,
				'notes': entry.notes,
				'cash_due_delta': payable_amount,
				'fund_delta': Decimal('0.00'),
				'loan_delta': Decimal('0.00'),
			}
		)

	entry_titles = {
		LedgerEntry.EntryType.WAGE_PAYMENT: ('Cash paid', -1, 'Cash payout recorded for the worker.'),
		LedgerEntry.EntryType.YEARLY_FUND: ('Yearly fund held', -1, 'Money moved from wages into the yearly fund.'),
		LedgerEntry.EntryType.YEARLY_FUND_PAYOUT: ('Yearly fund payout', 1, 'Yearly fund released back to the worker.'),
		LedgerEntry.EntryType.DEDUCTION: ('Loan recovery', -1, 'Loan recovery taken from the worker account.'),
		LedgerEntry.EntryType.ADVANCE: ('Loan given', 0, 'New loan added to the worker account.'),
		LedgerEntry.EntryType.OTHER: ('Other transaction', 0, 'Other worker-linked transaction.'),
	}

	for entry in worker.ledger_entries.all().order_by('entry_date', 'created_at'):
		title, cash_direction, summary = entry_titles.get(entry.entry_type, ('Transaction', 0, entry.category))
		cash_due_delta = Decimal('0.00')
		fund_delta = Decimal('0.00')
		loan_delta = Decimal('0.00')

		if entry.entry_type == LedgerEntry.EntryType.WAGE_PAYMENT:
			cash_due_delta = -entry.amount
		elif entry.entry_type == LedgerEntry.EntryType.YEARLY_FUND:
			cash_due_delta = -entry.amount
			fund_delta = entry.amount
		elif entry.entry_type == LedgerEntry.EntryType.YEARLY_FUND_PAYOUT:
			fund_delta = -entry.amount
		elif entry.entry_type == LedgerEntry.EntryType.DEDUCTION:
			cash_due_delta = -entry.amount
			loan_delta = -entry.amount
		elif entry.entry_type == LedgerEntry.EntryType.ADVANCE:
			loan_delta = entry.amount

		timeline.append(
			{
				'date': entry.entry_date,
				'sort_order': 20,
				'title': title,
				'badge': entry.get_entry_type_display(),
				'badge_class': 'pill',
				'summary': summary,
				'notes': entry.notes,
				'cash_due_delta': cash_due_delta,
				'fund_delta': fund_delta,
				'loan_delta': loan_delta,
				'category': entry.category,
			}
		)

	timeline.sort(key=lambda item: (item['date'], item['sort_order']))

	cash_due_balance = Decimal('0.00')
	fund_balance = Decimal('0.00')
	loan_balance = Decimal('0.00')
	computed = []
	for item in timeline:
		cash_due_balance += item['cash_due_delta']
		fund_balance += item['fund_delta']
		loan_balance += item['loan_delta']
		impact_points = []
		if item['cash_due_delta'] != Decimal('0.00'):
			impact_points.append({'label': 'Cash due', 'amount': item['cash_due_delta']})
		if item['fund_delta'] != Decimal('0.00'):
			impact_points.append({'label': 'Fund held', 'amount': item['fund_delta']})
		if item['loan_delta'] != Decimal('0.00'):
			impact_points.append({'label': 'Loan balance', 'amount': item['loan_delta']})

		computed.append(
			{
				**item,
				'impact_points': impact_points,
				'balance_points': [
					{'label': 'Cash due', 'amount': cash_due_balance},
					{'label': 'Fund held', 'amount': fund_balance},
					{'label': 'Loan balance', 'amount': loan_balance},
				],
			}
		)

	return list(reversed(computed[-40:]))


def parse_requested_date(raw_value, fallback):
	if not raw_value:
		return fallback

	try:
		return date.fromisoformat(raw_value)
	except ValueError:
		return fallback


def parse_requested_month(raw_value, fallback):
	if not raw_value:
		return fallback.replace(day=1)

	try:
		year_text, month_text = raw_value.split('-', 1)
		return date(int(year_text), int(month_text), 1)
	except (TypeError, ValueError):
		return fallback.replace(day=1)


def get_attendance_mode(request):
	mode = (request.POST.get('mode') or request.GET.get('mode') or 'day').lower()
	if mode not in {'day', 'week', 'month'}:
		return 'day'
	return mode


def get_month_bounds(target_date):
	month_start = target_date.replace(day=1)
	next_month_anchor = month_start.replace(day=28) + timedelta(days=4)
	month_end = next_month_anchor.replace(day=1) - timedelta(days=1)
	return month_start, month_end


def get_weekday_labels(app_settings):
	labels = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']
	if app_settings.week_start == AppSetting.WeekStart.SUNDAY:
		return ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat']
	return labels


def build_daily_attendance_rows(workers, attendance_entries):
	attendance_map = {entry.worker_id: entry for entry in attendance_entries}
	rows = []
	present_count = 0
	absent_count = 0
	unmarked_count = 0

	for worker in workers:
		entry = attendance_map.get(worker.pk)
		if entry is None:
			status = 'Unmarked'
			status_key = 'unmarked'
			badge_class = 'status-badge is-unmarked'
			unmarked_count += 1
		elif entry.present:
			status = 'Present'
			status_key = 'present'
			badge_class = 'status-badge'
			present_count += 1
		else:
			status = 'Absent'
			status_key = 'absent'
			badge_class = 'status-badge is-off'
			absent_count += 1

		rows.append(
			{
				'worker': worker,
				'entry': entry,
				'status': status,
				'status_key': status_key,
				'badge_class': badge_class,
			}
		)

	return rows, {
		'present_count': present_count,
		'absent_count': absent_count,
		'unmarked_count': unmarked_count,
	}


def build_month_weeks(selected_date, app_settings, attendance_entries, worker_count):
	month_start, month_end = get_month_bounds(selected_date)
	calendar = Calendar(firstweekday=6 if app_settings.week_start == AppSetting.WeekStart.SUNDAY else 0)
	day_summary_map = {}

	for entry in attendance_entries:
		day_summary = day_summary_map.setdefault(
			entry.work_date,
			{
				'present_count': 0,
				'absent_count': 0,
				'marked_count': 0,
			},
		)
		day_summary['marked_count'] += 1
		if entry.present:
			day_summary['present_count'] += 1
		else:
			day_summary['absent_count'] += 1

	weeks = []
	for week in calendar.monthdatescalendar(month_start.year, month_start.month):
		week_cells = []
		for day in week:
			day_summary = day_summary_map.get(
				day,
				{
					'present_count': 0,
					'absent_count': 0,
					'marked_count': 0,
				},
			)
			week_cells.append(
				{
					'date': day,
					'is_current_month': day.month == month_start.month,
					'present_count': day_summary['present_count'],
					'absent_count': day_summary['absent_count'],
					'marked_count': day_summary['marked_count'],
					'unmarked_count': max(worker_count - day_summary['marked_count'], 0),
				}
			)
		weeks.append(week_cells)

	return month_start, month_end, weeks


def get_selected_worker(request):
	worker_id = request.GET.get('worker')
	if not worker_id:
		return None
	return Worker.objects.filter(pk=worker_id, user=request.user, is_active=True).first()


def web_manifest(request):
	manifest = {
		'name': 'Expense Manager',
		'short_name': 'Expenses',
		'description': 'Track labour spending, worker loans, and business expenses in a phone-first shell.',
		'start_url': reverse('dashboard'),
		'scope': '/',
		'display': 'standalone',
		'orientation': 'portrait',
		'background_color': '#edf4fd',
		'theme_color': '#2f6fb6',
		'icons': [
			{
				'src': request.build_absolute_uri(static('icons/icon-192.svg')),
				'sizes': '192x192',
				'type': 'image/svg+xml',
				'purpose': 'any',
			},
			{
				'src': request.build_absolute_uri(static('icons/icon-512.svg')),
				'sizes': '512x512',
				'type': 'image/svg+xml',
				'purpose': 'any maskable',
			},
		],
		'shortcuts': [
			{
				'name': 'Open Check-In',
				'short_name': 'Check-In',
				'url': reverse('attendance-entry'),
				'icons': [{'src': request.build_absolute_uri(static('icons/icon-192.svg')), 'sizes': '192x192'}],
			},
			{
				'name': 'Record Cash Entry',
				'short_name': 'Cash',
				'url': reverse('cash-entry'),
				'icons': [{'src': request.build_absolute_uri(static('icons/icon-192.svg')), 'sizes': '192x192'}],
			},
			{
				'name': 'Weekly Pay Run',
				'short_name': 'Weekly Pay',
				'url': reverse('wage-run-create'),
				'icons': [{'src': request.build_absolute_uri(static('icons/icon-192.svg')), 'sizes': '192x192'}],
			},
		],
	}
	return JsonResponse(manifest, content_type='application/manifest+json')


def service_worker(request):
	script = render_to_string('service-worker.js')
	response = HttpResponse(script, content_type='application/javascript; charset=utf-8')
	response['Service-Worker-Allowed'] = '/'
	response['Cache-Control'] = 'no-cache'
	return response


def offline_page(request):
	return render(request, 'offline.html', {'settings': get_app_settings(request.user)})


@login_required
def dashboard(request):
	today = timezone.localdate()
	app_settings = get_app_settings(request.user)
	month_start, month_end = get_month_bounds(today)
	workers = list(Worker.objects.filter(user=request.user, is_active=True))
	ledger_entries = LedgerEntry.objects.filter(user=request.user)
	month_entries = ledger_entries.filter(entry_date__range=(month_start, month_end))
	active_loan_summaries = [
		item
		for item in build_worker_loan_summaries(WorkerLoan.objects.filter(user=request.user).select_related('worker'))
		if item['outstanding_amount'] > Decimal('0.00')
	]
	worker_summaries = [
		{
			'worker': worker,
			'outstanding_advance': calculate_outstanding_advance(worker),
			'due_summary': summarize_worker_due(worker, start_date=month_start, end_date=today),
		}
		for worker in workers
	]
	advance_total = sum((item['outstanding_advance'] for item in worker_summaries), Decimal('0.00'))
	total_wages_due = sum((item['due_summary']['wages_due'] for item in worker_summaries), Decimal('0.00'))
	top_due_workers = [
		item for item in sorted(worker_summaries, key=lambda item: item['due_summary']['wages_due'], reverse=True)
		if item['due_summary']['wages_due'] > Decimal('0.00')
	][:4]
	dashboard_metrics = {
		'active_workers': len(workers),
		'expenses_this_month': month_entries.filter(
			entry_type__in=[
				LedgerEntry.EntryType.ADVANCE,
				LedgerEntry.EntryType.WAGE_PAYMENT,
				LedgerEntry.EntryType.OTHER,
			]
		).aggregate(total=Sum('amount'))['total'] or Decimal('0.00'),
		'wages_paid_this_month': month_entries.filter(
			entry_type=LedgerEntry.EntryType.WAGE_PAYMENT,
		).aggregate(total=Sum('amount'))['total'] or Decimal('0.00'),
		'advances_this_month': month_entries.filter(
			entry_type=LedgerEntry.EntryType.ADVANCE,
		).aggregate(total=Sum('amount'))['total'] or Decimal('0.00'),
		'business_spend_this_month': month_entries.filter(
			entry_type=LedgerEntry.EntryType.OTHER,
		).aggregate(total=Sum('amount'))['total'] or Decimal('0.00'),
		'outstanding_advances': advance_total,
		'active_loans': len(active_loan_summaries),
		'total_wages_due': total_wages_due,
		'workers_with_due': len(top_due_workers),
	}

	context = {
		'settings': app_settings,
		'dashboard_metrics': dashboard_metrics,
		'top_due_workers': top_due_workers,
		'worker_summaries': worker_summaries,
		'today': today,
		'month_start': month_start,
		'month_end': month_end,
		'advance_total': advance_total,
		'active_loan_summaries': active_loan_summaries[:4],
		'recent_wage_items': WageRunItem.objects.filter(worker__user=request.user).select_related('worker', 'wage_run')[:5],
	}
	return render(request, 'payroll/dashboard.html', context)


@login_required
def worker_list(request):
	workers = list(Worker.objects.filter(user=request.user))
	form = WorkerForm(request.POST or None, user=request.user)
	if request.method == 'POST' and form.is_valid():
		form.save()
		messages.success(request, 'Worker added.')
		return redirect('workers')
	today = timezone.localdate()
	month_start, _ = get_month_bounds(today)
	worker_cards = [
		{
			'worker': worker,
			'outstanding_advance': calculate_outstanding_advance(worker),
			'yearly_fund_balance': calculate_yearly_fund_balance(worker),
			'due_summary': summarize_worker_due(worker, start_date=month_start, end_date=today),
		}
		for worker in workers
	]
	return render(request, 'payroll/worker_list.html', {'workers': workers, 'worker_cards': worker_cards, 'form': form, 'settings': get_app_settings(request.user), 'today': today})


@login_required
def worker_detail(request, pk):
	worker = get_object_or_404(Worker, pk=pk, user=request.user)
	loan_summaries = build_worker_loan_summaries(worker.loans.all())
	today = timezone.localdate()
	month_start, _ = get_month_bounds(today)
	current_week_start = today - timedelta(days=today.weekday())
	context = {
		'worker': worker,
		'account_timeline': build_worker_account_timeline(worker),
		'loan_summaries': loan_summaries,
		'outstanding_advance': calculate_outstanding_advance(worker),
		'yearly_fund_balance': calculate_yearly_fund_balance(worker),
		'wage_due_summary': summarize_worker_due(worker, start_date=month_start, end_date=today),
		'today': today,
		'current_week_start': current_week_start,
		'settings': get_app_settings(request.user),
	}
	return render(request, 'payroll/worker_detail.html', context)


@login_required
def attendance_entry(request):
	app_settings = get_app_settings(request.user)
	today = timezone.localdate()
	month_anchor = parse_requested_month(request.POST.get('month') or request.GET.get('month'), today)
	selected_date = parse_requested_date(request.POST.get('date') or request.GET.get('date'), month_anchor)
	if selected_date.month != month_anchor.month or selected_date.year != month_anchor.year:
		month_anchor = selected_date.replace(day=1)
	show_day_editor = bool(request.POST.get('date') or request.GET.get('date'))
	workers = list(Worker.objects.filter(user=request.user, is_active=True))

	if request.method == 'POST':
		present_worker_ids = {
			int(worker_id)
			for worker_id in request.POST.getlist('present_worker_ids')
			if worker_id.isdigit()
		}
		existing_entries = {
			entry.worker_id: entry
			for entry in AttendanceEntry.objects.filter(
				worker__user=request.user,
				worker__is_active=True,
				work_date=selected_date,
			)
		}

		with transaction.atomic():
			for worker in workers:
				is_present = worker.pk in present_worker_ids
				entry = existing_entries.get(worker.pk)

				if entry is None:
					AttendanceEntry.objects.create(worker=worker, work_date=selected_date, present=is_present)
				elif entry.present != is_present:
					entry.present = is_present
					entry.save(update_fields=['present'])

		messages.success(request, f'Check-in saved for {selected_date:%d %b %Y}.')
		redirect_url = f"{reverse('attendance-entry')}?month={month_anchor:%Y-%m}&date={selected_date.isoformat()}"
		return redirect(redirect_url)

	attendance_for_day = AttendanceEntry.objects.filter(
		worker__user=request.user,
		work_date=selected_date,
	).select_related('worker').order_by('worker__name')
	month_start, month_end = get_month_bounds(month_anchor)
	attendance_this_month = AttendanceEntry.objects.filter(
		worker__user=request.user,
		work_date__range=(month_start, month_end),
	).select_related('worker')
	daily_attendance_rows, daily_summary = build_daily_attendance_rows(workers, attendance_for_day)
	month_start, month_end, month_weeks = build_month_weeks(
		month_anchor,
		app_settings,
		attendance_this_month,
		len(workers),
	)
	recent_entries = AttendanceEntry.objects.filter(worker__user=request.user).select_related('worker')[:20]
	return render(
		request,
		'payroll/attendance_form.html',
		{
			'recent_entries': recent_entries,
			'attendance_mode': 'month',
			'selected_date': selected_date,
			'show_day_editor': show_day_editor,
			'display_month_value': month_start.strftime('%Y-%m'),
			'today': today,
			'daily_attendance_rows': daily_attendance_rows,
			'daily_summary': daily_summary,
			'month_start': month_start,
			'month_end': month_end,
			'month_weeks': month_weeks,
			'weekday_labels': get_weekday_labels(app_settings),
			'previous_month': month_start - timedelta(days=1),
			'next_month': month_end + timedelta(days=1),
			'settings': app_settings,
		},
	)


@login_required
def cash_entry(request):
	selected_worker = get_selected_worker(request)
	expense_initial = {'worker': selected_worker, 'entry_kind': 'WAGE_PAYMENT'} if selected_worker else {'entry_kind': 'PURCHASE'}
	loan_initial = {'worker': selected_worker} if selected_worker else None
	form_name = request.POST.get('form_name') if request.method == 'POST' else None

	expense_form = CashEntryForm(
		request.POST if form_name == 'expense' else None,
		prefix='expense',
		initial=expense_initial,
		user=request.user,
		selected_worker=selected_worker,
	)
	loan_form = LoanForm(
		request.POST if form_name == 'loan' else None,
		prefix='loan',
		initial=loan_initial,
		user=request.user,
	)

	if request.method == 'POST' and form_name == 'expense' and expense_form.is_valid():
		expense = expense_form.save()
		messages.success(request, f'{expense.get_entry_type_display()} saved.')
		redirect_url = reverse('cash-entry')
		if selected_worker is not None:
			redirect_url = f'{redirect_url}?worker={selected_worker.pk}'
		return redirect(redirect_url)

	if request.method == 'POST' and form_name == 'loan' and loan_form.is_valid():
		loan = loan_form.save()
		LedgerEntry.objects.create(
			user=request.user,
			worker=loan.worker,
			entry_date=loan.issued_on,
			entry_type=LedgerEntry.EntryType.ADVANCE,
			category='Loan Given',
			amount=loan.principal_amount,
			notes=loan.notes,
		)
		messages.success(request, f'Loan added for {loan.worker.name}.')
		redirect_url = reverse('cash-entry')
		if selected_worker is not None:
			redirect_url = f'{redirect_url}?worker={selected_worker.pk}'
		return redirect(redirect_url)

	recent_entries_qs = LedgerEntry.objects.filter(user=request.user).select_related('worker')
	active_loans_qs = WorkerLoan.objects.filter(user=request.user).select_related('worker')
	if selected_worker is not None:
		recent_entries_qs = recent_entries_qs.filter(worker=selected_worker)
		active_loans_qs = active_loans_qs.filter(worker=selected_worker)
	recent_entries = recent_entries_qs[:20]
	active_loan_summaries = [
		item
		for item in build_worker_loan_summaries(active_loans_qs)
		if item['outstanding_amount'] > Decimal('0.00')
	]
	today = timezone.localdate()
	week_start = get_week_start_date(today, get_app_settings(request.user))
	weekly_entries = LedgerEntry.objects.filter(
		user=request.user,
		entry_date__range=(week_start, week_start + timedelta(days=6)),
	)
	if selected_worker is not None:
		weekly_entries = weekly_entries.filter(worker=selected_worker)
	weekly_fund_balance = calculate_yearly_fund_balance(selected_worker) if selected_worker is not None else Decimal('0.00')
	expense_totals = {
		'wages_this_week': weekly_entries.filter(
			entry_type=LedgerEntry.EntryType.WAGE_PAYMENT,
		).aggregate(total=Sum('amount'))['total'] or Decimal('0.00'),
		'advances_this_week': weekly_entries.filter(
			entry_type=LedgerEntry.EntryType.ADVANCE,
		).aggregate(total=Sum('amount'))['total'] or Decimal('0.00'),
		'fund_payouts_this_week': weekly_entries.filter(
			entry_type=LedgerEntry.EntryType.YEARLY_FUND_PAYOUT,
		).aggregate(total=Sum('amount'))['total'] or Decimal('0.00'),
		'business_this_week': weekly_entries.filter(
			entry_type=LedgerEntry.EntryType.OTHER,
			worker__isnull=True,
		).aggregate(total=Sum('amount'))['total'] or Decimal('0.00'),
		'loans_outstanding': sum((item['outstanding_amount'] for item in active_loan_summaries), Decimal('0.00')),
		'fund_balance': weekly_fund_balance,
	}
	return render(
		request,
		'payroll/cash_entry_form.html',
		{
			'expense_form': expense_form,
			'loan_form': loan_form,
			'recent_entries': recent_entries,
			'active_loan_summaries': active_loan_summaries[:8],
			'expense_totals': expense_totals,
			'selected_worker': selected_worker,
			'is_worker_mode': selected_worker is not None,
			'settings': get_app_settings(request.user),
		},
	)


@login_required
def wage_run_create(request):
	selected_worker = get_selected_worker(request)
	initial = {'worker': selected_worker} if selected_worker and request.method == 'GET' else None
	form = WageRunForm(request.POST or None, initial=initial, user=request.user)
	summary = None

	if form.is_bound and form.is_valid():
		summary = summarize_weekly_wage(
			worker=form.cleaned_data['worker'],
			week_start=form.cleaned_data['week_start'],
		)

	if request.method == 'POST' and form.is_valid() and 'confirm' in request.POST:
		summary = summarize_weekly_wage(
			worker=form.cleaned_data['worker'],
			week_start=form.cleaned_data['week_start'],
		)
		with transaction.atomic():
			wage_run = WageRun.objects.create(
				user=request.user,
				week_start=summary['week_start'],
				week_end=summary['week_end'],
				paid_on=form.cleaned_data['paid_on'],
				notes=form.cleaned_data['notes'],
			)
			WageRunItem.objects.create(
				wage_run=wage_run,
				worker=form.cleaned_data['worker'],
				gross_wage=summary['gross_wage'],
				deduction_amount=summary['total_deductions'],
				net_payable=summary['net_payable'],
				attendance_days=summary['payable_days'],
				advance_balance_after=summary['loan_balance_after'],
				notes=form.cleaned_data['notes'],
			)
			if summary['loan_deduction_amount'] > 0:
				LedgerEntry.objects.create(
					user=request.user,
					worker=form.cleaned_data['worker'],
					entry_date=form.cleaned_data['paid_on'],
					entry_type=LedgerEntry.EntryType.DEDUCTION,
					category='Loan Repayment',
					amount=summary['loan_deduction_amount'],
					notes=form.cleaned_data['notes'],
					wage_run=wage_run,
				)
				allocate_loan_repayments(
					worker=form.cleaned_data['worker'],
					repaid_on=form.cleaned_data['paid_on'],
					amount=summary['loan_deduction_amount'],
					wage_run=wage_run,
					notes=form.cleaned_data['notes'],
				)
			if summary['yearly_fund_amount'] > 0:
				LedgerEntry.objects.create(
					user=request.user,
					worker=form.cleaned_data['worker'],
					entry_date=form.cleaned_data['paid_on'],
					entry_type=LedgerEntry.EntryType.YEARLY_FUND,
					category='Yearly Fund Holdback',
					amount=summary['yearly_fund_amount'],
					notes=form.cleaned_data['notes'],
					wage_run=wage_run,
				)
			LedgerEntry.objects.create(
				user=request.user,
				worker=form.cleaned_data['worker'],
				entry_date=form.cleaned_data['paid_on'],
				entry_type=LedgerEntry.EntryType.WAGE_PAYMENT,
				category='Worker Wage Payment',
				amount=summary['net_payable'],
				notes=form.cleaned_data['notes'],
				wage_run=wage_run,
			)

		messages.success(request, 'Worker settlement recorded.')
		return redirect('worker-detail', pk=form.cleaned_data['worker'].pk)

	return render(
		request,
		'payroll/wage_run_form.html',
		{
			'form': form,
			'summary': summary,
			'selected_worker': selected_worker,
			'settings': get_app_settings(request.user),
		},
	)
