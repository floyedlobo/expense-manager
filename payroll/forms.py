from datetime import timedelta
from decimal import Decimal

from django import forms
from django.core.exceptions import ValidationError
from django.utils import timezone

from .models import AttendanceEntry, LedgerEntry, Worker, WorkerLoan
from .services.wages import calculate_outstanding_advance


class DateInput(forms.DateInput):
    input_type = 'date'


class WorkerForm(forms.ModelForm):
    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.fields['daily_wage'].help_text = 'Monday is off, so the 6-day weekly amount is calculated from this rate.'
        self.fields['daily_fund_withholding'].help_text = 'Optional amount to hold back from each payable day for the worker’s yearly fund.'
        self.fields['daily_fund_withholding'].label = 'Yearly fund holdback / day'

    class Meta:
        model = Worker
        fields = ['name', 'daily_wage', 'daily_fund_withholding', 'is_active', 'notes']
        widgets = {
            'notes': forms.Textarea(attrs={'rows': 3}),
        }

    def save(self, commit=True):
        if self.user is None:
            raise ValueError('WorkerForm.save() requires a user.')

        instance = super().save(commit=False)
        instance.user = self.user
        instance.weekly_wage = instance.derive_weekly_wage()
        if commit:
            instance.save()
        return instance


class AttendanceEntryForm(forms.ModelForm):
    class Meta:
        model = AttendanceEntry
        fields = ['worker', 'work_date', 'present', 'notes']
        widgets = {
            'work_date': DateInput(),
            'notes': forms.TextInput(),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['work_date'].initial = timezone.localdate()
        self.fields['worker'].queryset = Worker.objects.filter(user=user, is_active=True) if user else Worker.objects.none()


class CashEntryForm(forms.ModelForm):
    ENTRY_KIND_CHOICES = [
        ('WAGE_PAYMENT', 'Worker wage payment'),
        ('YEARLY_FUND_PAYOUT', 'Yearly fund payout'),
        ('PURCHASE', 'Purchase or tools'),
        ('BILL', 'Bill payment'),
        ('TAX', 'Tax or fee'),
        ('OTHER_BUSINESS', 'Other business expense'),
    ]

    entry_kind = forms.ChoiceField(choices=ENTRY_KIND_CHOICES, initial='PURCHASE')

    WORKER_ENTRY_KINDS = {'WAGE_PAYMENT', 'YEARLY_FUND_PAYOUT'}
    BUSINESS_ENTRY_KINDS = {'PURCHASE', 'BILL', 'TAX', 'OTHER_BUSINESS'}

    class Meta:
        model = LedgerEntry
        fields = ['entry_kind', 'worker', 'entry_date', 'category', 'amount', 'notes']
        widgets = {
            'entry_date': DateInput(),
            'notes': forms.TextInput(),
        }

    def __init__(self, *args, user=None, selected_worker=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.selected_worker = selected_worker
        self.fields['worker'].queryset = Worker.objects.filter(user=user, is_active=True) if user else Worker.objects.none()
        self.fields['worker'].required = False
        self.fields['entry_date'].initial = timezone.localdate()
        self.fields['category'].label = 'Details'
        self.fields['category'].required = False
        self.fields['notes'].label = 'Notes'

        if selected_worker is not None:
            self.fields['worker'].initial = selected_worker
            self.fields['worker'].widget = forms.HiddenInput()
            self.fields['entry_kind'].choices = [
                choice for choice in self.ENTRY_KIND_CHOICES if choice[0] in self.WORKER_ENTRY_KINDS
            ]

    def clean(self):
        cleaned_data = super().clean()
        entry_kind = cleaned_data.get('entry_kind')
        worker = cleaned_data.get('worker')

        if entry_kind in self.WORKER_ENTRY_KINDS and worker is None:
            self.add_error('worker', 'Select a worker for this payment type.')
        elif entry_kind in self.BUSINESS_ENTRY_KINDS:
            cleaned_data['worker'] = None

        return cleaned_data

    def save(self, commit=True):
        instance = super().save(commit=False)
        instance.user = self.user
        entry_kind = self.cleaned_data['entry_kind']
        entry_kind_map = {
            'WAGE_PAYMENT': (LedgerEntry.EntryType.WAGE_PAYMENT, 'Wage Payment'),
            'YEARLY_FUND_PAYOUT': (LedgerEntry.EntryType.YEARLY_FUND_PAYOUT, 'Yearly Fund Payout'),
            'PURCHASE': (LedgerEntry.EntryType.OTHER, 'Purchase'),
            'BILL': (LedgerEntry.EntryType.OTHER, 'Bill'),
            'TAX': (LedgerEntry.EntryType.OTHER, 'Tax'),
            'OTHER_BUSINESS': (LedgerEntry.EntryType.OTHER, 'Business Expense'),
        }
        instance.entry_type, default_category = entry_kind_map[entry_kind]
        if not instance.category:
            instance.category = default_category
        if commit:
            instance.save()
        return instance


class LoanForm(forms.ModelForm):
    class Meta:
        model = WorkerLoan
        fields = ['worker', 'issued_on', 'principal_amount', 'daily_repayment_rate', 'notes']
        widgets = {
            'issued_on': DateInput(),
            'notes': forms.TextInput(),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.fields['worker'].queryset = Worker.objects.filter(user=user, is_active=True) if user else Worker.objects.none()
        self.fields['issued_on'].initial = timezone.localdate()
        self.fields['daily_repayment_rate'].initial = Decimal('0.00')

    def save(self, commit=True):
        instance = super().save(commit=False)
        instance.user = self.user
        if commit:
            instance.save()
        return instance


class WageRunForm(forms.Form):
    worker = forms.ModelChoiceField(queryset=Worker.objects.none())
    week_start = forms.DateField(widget=DateInput())
    paid_on = forms.DateField(widget=DateInput())
    notes = forms.CharField(required=False, widget=forms.TextInput())

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        today = timezone.localdate()
        self.fields['worker'].queryset = Worker.objects.filter(user=user, is_active=True) if user else Worker.objects.none()
        self.fields['week_start'].initial = today - timedelta(days=today.weekday())
        self.fields['paid_on'].initial = today
