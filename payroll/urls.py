from django.urls import path

from . import views

urlpatterns = [
    path('manifest.webmanifest', views.web_manifest, name='web-manifest'),
    path('service-worker.js', views.service_worker, name='service-worker'),
    path('offline/', views.offline_page, name='offline-page'),
    path('', views.dashboard, name='dashboard'),
    path('workers/', views.worker_list, name='workers'),
    path('workers/<int:pk>/', views.worker_detail, name='worker-detail'),
    path('attendance/', views.attendance_entry, name='attendance-entry'),
    path('cash/', views.cash_entry, name='cash-entry'),
    path('wages/new/', views.wage_run_create, name='wage-run-create'),
]
