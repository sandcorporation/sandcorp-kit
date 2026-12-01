from django.urls import path

from booking import dashboard, views

urlpatterns = [
    path("dashboard", dashboard.dashboard, name="dashboard"),
    path("dashboard/summary", dashboard.dashboard_summary, name="dashboard-summary"),
    path("api/bookings", views.booking_list, name="booking-list"),
    path("api/bookings/export", views.booking_export, name="booking-export"),
    path("api/bookings/template.xlsx", views.booking_template, name="booking-template"),
    path("api/students/export", views.student_export, name="student-export"),
    path("api/students/template.xlsx", views.student_template, name="student-template"),
    path("api/inquiries/<int:inquiry_id>/draft", views.inquiry_draft, name="inquiry-draft"),
    path("api/bookings/<int:booking_id>", views.booking_detail, name="booking-detail"),
    path(
        "api/bookings/<int:booking_id>/course",
        views.booking_change_course,
        name="booking-change-course",
    ),
]
