from django.conf import settings
from django.db import migrations, models


def assign_existing_ownership(apps, schema_editor):
	app_label, model_name = settings.AUTH_USER_MODEL.split('.')
	User = apps.get_model(app_label, model_name)
	Worker = apps.get_model('payroll', 'Worker')
	AppSetting = apps.get_model('payroll', 'AppSetting')
	WageRun = apps.get_model('payroll', 'WageRun')

	users = list(User.objects.order_by('pk'))
	primary_user = users[0] if users else None

	if primary_user is None:
		if Worker.objects.exists() or WageRun.objects.exists() or AppSetting.objects.exists():
			raise RuntimeError('Create at least one user before migrating payroll ownership data.')
		return

	Worker.objects.filter(user__isnull=True).update(user=primary_user)

	settings_rows = list(AppSetting.objects.order_by('pk'))
	if settings_rows:
		template = settings_rows[0]
		template_data = {
			'currency_label': template.currency_label,
			'week_start': template.week_start,
			'transaction_categories': template.transaction_categories,
		}
		for index, settings_row in enumerate(settings_rows):
			if index < len(users):
				settings_row.user = users[index]
				settings_row.save(update_fields=['user'])
			else:
				settings_row.delete()
		assigned_user_ids = set(AppSetting.objects.values_list('user_id', flat=True))
		for user in users:
			if user.pk not in assigned_user_ids:
				AppSetting.objects.create(user=user, **template_data)
		else:
				assigned_user_ids.add(user.pk)
	else:
		for user in users:
			AppSetting.objects.create(user=user)

	for wage_run in WageRun.objects.filter(user__isnull=True):
		first_item = wage_run.items.select_related('worker__user').first()
		wage_run.user = first_item.worker.user if first_item and first_item.worker_id else primary_user
		wage_run.save(update_fields=['user'])


class Migration(migrations.Migration):

	dependencies = [
		migrations.swappable_dependency(settings.AUTH_USER_MODEL),
		('payroll', '0001_initial'),
	]

	operations = [
		migrations.AddField(
			model_name='appsetting',
			name='user',
			field=models.OneToOneField(blank=True, null=True, on_delete=models.CASCADE, related_name='payroll_settings', to=settings.AUTH_USER_MODEL),
		),
		migrations.AddField(
			model_name='wagerun',
			name='user',
			field=models.ForeignKey(blank=True, null=True, on_delete=models.CASCADE, related_name='wage_runs', to=settings.AUTH_USER_MODEL),
		),
		migrations.AddField(
			model_name='worker',
			name='user',
			field=models.ForeignKey(blank=True, null=True, on_delete=models.CASCADE, related_name='workers', to=settings.AUTH_USER_MODEL),
		),
		migrations.RunPython(assign_existing_ownership, migrations.RunPython.noop),
		migrations.AlterField(
			model_name='appsetting',
			name='user',
			field=models.OneToOneField(on_delete=models.CASCADE, related_name='payroll_settings', to=settings.AUTH_USER_MODEL),
		),
		migrations.AlterField(
			model_name='wagerun',
			name='user',
			field=models.ForeignKey(on_delete=models.CASCADE, related_name='wage_runs', to=settings.AUTH_USER_MODEL),
		),
		migrations.AlterField(
			model_name='worker',
			name='user',
			field=models.ForeignKey(on_delete=models.CASCADE, related_name='workers', to=settings.AUTH_USER_MODEL),
		),
	]