from datetime import timedelta
from decimal import Decimal

from django.db.models import Sum

from payroll.models import AttendanceEntry, LedgerEntry, LoanRepayment


ZERO = Decimal('0.00')


def calculate_outstanding_advance(worker):
    outstanding = sum((loan.outstanding_amount for loan in worker.loans.all()), ZERO)
    return outstanding if outstanding > ZERO else ZERO


def calculate_yearly_fund_balance(worker, start_date=None, end_date=None):
    holdbacks = LedgerEntry.objects.filter(
        user=worker.user,
        worker=worker,
        entry_type=LedgerEntry.EntryType.YEARLY_FUND,
    )
    payouts = LedgerEntry.objects.filter(
        user=worker.user,
        worker=worker,
        entry_type=LedgerEntry.EntryType.YEARLY_FUND_PAYOUT,
    )
    if start_date is not None:
        holdbacks = holdbacks.filter(entry_date__gte=start_date)
        payouts = payouts.filter(entry_date__gte=start_date)
    if end_date is not None:
        holdbacks = holdbacks.filter(entry_date__lte=end_date)
        payouts = payouts.filter(entry_date__lte=end_date)
    holdback_total = holdbacks.aggregate(total=Sum('amount'))['total'] or ZERO
    payout_total = payouts.aggregate(total=Sum('amount'))['total'] or ZERO
    balance = holdback_total - payout_total
    return balance if balance > ZERO else ZERO


def calculate_recorded_loan_deductions(worker, start_date=None, end_date=None):
    entries = LedgerEntry.objects.filter(
        user=worker.user,
        worker=worker,
        entry_type=LedgerEntry.EntryType.DEDUCTION,
    )
    if start_date is not None:
        entries = entries.filter(entry_date__gte=start_date)
    if end_date is not None:
        entries = entries.filter(entry_date__lte=end_date)
    return entries.aggregate(total=Sum('amount'))['total'] or ZERO


def calculate_payable_days(worker, start_date, end_date):
    attendance_entries = AttendanceEntry.objects.filter(
        worker=worker,
        work_date__range=(start_date, end_date),
        present=True,
    )
    return sum(
        1
        for work_date in attendance_entries.values_list('work_date', flat=True)
        if work_date.weekday() != 0
    )


def plan_loan_recovery(worker, payable_days, available_amount=None):
    remaining = available_amount
    total = ZERO
    allocations = []

    for loan in worker.loans.all().order_by('issued_on', 'id'):
        outstanding_amount = loan.outstanding_amount
        if outstanding_amount <= ZERO or loan.daily_repayment_rate <= ZERO:
            continue

        desired_amount = (loan.daily_repayment_rate * Decimal(payable_days)).quantize(Decimal('0.01'))
        allocation = min(outstanding_amount, desired_amount)
        if remaining is not None:
            if remaining <= ZERO:
                break
            allocation = min(allocation, remaining)

        if allocation <= ZERO:
            continue

        total += allocation
        allocations.append({'loan': loan, 'amount': allocation})
        if remaining is not None:
            remaining -= allocation

    return total, allocations


def allocate_loan_repayments(worker, repaid_on, amount, wage_run=None, notes=''):
    remaining = amount or ZERO
    if remaining <= ZERO:
        return []

    repayments = []
    for loan in worker.loans.all().order_by('issued_on', 'id'):
        outstanding_amount = loan.outstanding_amount
        if outstanding_amount <= ZERO:
            continue

        allocation = min(outstanding_amount, remaining)
        repayments.append(
            LoanRepayment.objects.create(
                loan=loan,
                repaid_on=repaid_on,
                amount=allocation,
                wage_run=wage_run,
                notes=notes,
            )
        )
        remaining -= allocation
        if remaining <= ZERO:
            break

    return repayments


def summarize_weekly_wage(worker, week_start, deduction_amount=ZERO):
    week_end = week_start + timedelta(days=6)
    attendance_days = calculate_payable_days(worker, week_start, week_end)
    gross_wage = (worker.daily_wage * Decimal(attendance_days)).quantize(Decimal('0.01')) if attendance_days else ZERO
    yearly_fund_amount = min(
        (worker.daily_fund_withholding * Decimal(attendance_days)).quantize(Decimal('0.01')) if attendance_days else ZERO,
        gross_wage,
    )
    outstanding_advance = calculate_outstanding_advance(worker)
    available_for_loans = gross_wage - yearly_fund_amount
    loan_deduction_amount, loan_allocations = plan_loan_recovery(worker, attendance_days, available_amount=available_for_loans)
    total_deductions = yearly_fund_amount + loan_deduction_amount
    net_payable = gross_wage - total_deductions
    yearly_fund_balance = calculate_yearly_fund_balance(worker)

    return {
        'week_start': week_start,
        'week_end': week_end,
        'attendance_days': attendance_days,
        'payable_days': attendance_days,
        'gross_wage': gross_wage,
        'yearly_fund_amount': yearly_fund_amount,
        'loan_deduction_amount': loan_deduction_amount,
        'deduction_amount': total_deductions,
        'total_deductions': total_deductions,
        'net_payable': net_payable,
        'outstanding_advance': outstanding_advance,
        'loan_allocations': loan_allocations,
        'advance_balance_after': outstanding_advance - loan_deduction_amount,
        'loan_balance_after': outstanding_advance - loan_deduction_amount,
        'yearly_fund_balance': yearly_fund_balance,
        'yearly_fund_balance_after': yearly_fund_balance + yearly_fund_amount,
    }


def summarize_worker_due(worker, start_date=None, end_date=None):
    attendance_entries = AttendanceEntry.objects.filter(worker=worker, present=True)
    if start_date is not None:
        attendance_entries = attendance_entries.filter(work_date__gte=start_date)
    if end_date is not None:
        attendance_entries = attendance_entries.filter(work_date__lte=end_date)

    payable_days = sum(
        1
        for work_date in attendance_entries.values_list('work_date', flat=True)
        if work_date.weekday() != 0
    )
    earned_wages = (worker.daily_wage * Decimal(payable_days)).quantize(Decimal('0.01')) if payable_days else ZERO

    wage_payments = LedgerEntry.objects.filter(
        user=worker.user,
        worker=worker,
        entry_type=LedgerEntry.EntryType.WAGE_PAYMENT,
    )
    if start_date is not None:
        wage_payments = wage_payments.filter(entry_date__gte=start_date)
    if end_date is not None:
        wage_payments = wage_payments.filter(entry_date__lte=end_date)

    paid_wages = wage_payments.aggregate(total=Sum('amount'))['total'] or ZERO
    fund_holdbacks = LedgerEntry.objects.filter(
        user=worker.user,
        worker=worker,
        entry_type=LedgerEntry.EntryType.YEARLY_FUND,
    )
    if start_date is not None:
        fund_holdbacks = fund_holdbacks.filter(entry_date__gte=start_date)
    if end_date is not None:
        fund_holdbacks = fund_holdbacks.filter(entry_date__lte=end_date)

    fund_payouts = LedgerEntry.objects.filter(
        user=worker.user,
        worker=worker,
        entry_type=LedgerEntry.EntryType.YEARLY_FUND_PAYOUT,
    )
    if start_date is not None:
        fund_payouts = fund_payouts.filter(entry_date__gte=start_date)
    if end_date is not None:
        fund_payouts = fund_payouts.filter(entry_date__lte=end_date)

    fund_holdback_total = fund_holdbacks.aggregate(total=Sum('amount'))['total'] or ZERO
    fund_payout_total = fund_payouts.aggregate(total=Sum('amount'))['total'] or ZERO
    loan_deductions = calculate_recorded_loan_deductions(worker, start_date=start_date, end_date=end_date)
    wages_due = earned_wages - paid_wages - fund_holdback_total - loan_deductions
    return {
        'payable_days': payable_days,
        'earned_wages': earned_wages,
        'paid_wages': paid_wages,
        'fund_holdbacks': fund_holdback_total,
        'fund_payouts': fund_payout_total,
        'loan_deductions': loan_deductions,
        'wages_due': wages_due if wages_due > ZERO else ZERO,
        'cash_due': wages_due if wages_due > ZERO else ZERO,
        'overpaid_amount': -wages_due if wages_due < ZERO else ZERO,
    }
