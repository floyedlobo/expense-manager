from django.contrib import admin

from .models import AppSetting, AttendanceEntry, LedgerEntry, LoanRepayment, WageRun, WageRunItem, Worker, WorkerLoan


@admin.register(Worker)
class WorkerAdmin(admin.ModelAdmin):
	list_display = ('name', 'user', 'daily_wage', 'weekly_wage', 'is_active', 'updated_at')
	list_filter = ('is_active',)
	search_fields = ('name', 'user__username')


@admin.register(AttendanceEntry)
class AttendanceEntryAdmin(admin.ModelAdmin):
	list_display = ('worker', 'work_date', 'present')
	list_filter = ('present', 'work_date')
	search_fields = ('worker__name', 'worker__user__username')


@admin.register(LedgerEntry)
class LedgerEntryAdmin(admin.ModelAdmin):
	list_display = ('user', 'worker', 'entry_date', 'entry_type', 'category', 'amount')
	list_filter = ('entry_type', 'entry_date')
	search_fields = ('worker__name', 'user__username', 'category', 'notes')


@admin.register(WorkerLoan)
class WorkerLoanAdmin(admin.ModelAdmin):
	list_display = ('worker', 'user', 'issued_on', 'principal_amount', 'daily_repayment_rate')
	list_filter = ('issued_on',)
	search_fields = ('worker__name', 'user__username', 'notes')


@admin.register(LoanRepayment)
class LoanRepaymentAdmin(admin.ModelAdmin):
	list_display = ('loan', 'repaid_on', 'amount', 'wage_run')
	list_filter = ('repaid_on',)
	search_fields = ('loan__worker__name', 'loan__user__username', 'notes')


class WageRunItemInline(admin.TabularInline):
	model = WageRunItem
	extra = 0


@admin.register(WageRun)
class WageRunAdmin(admin.ModelAdmin):
	list_display = ('paid_on', 'user', 'week_start', 'week_end')
	inlines = [WageRunItemInline]


@admin.register(AppSetting)
class AppSettingAdmin(admin.ModelAdmin):
	list_display = ('user', 'currency_label', 'week_start', 'updated_at')
