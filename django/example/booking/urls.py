from django.urls import path

from booking import chat, dashboard, inquiry_screens, ui_api, views

urlpatterns = [
    path("inquiry", inquiry_screens.inquiry_form, name="inquiry-form"),
    path("inquiries", inquiry_screens.inquiry_admin, name="inquiry-admin"),
    path(
        "api/kit-inquiries/<str:inquiry_id>/contact",
        inquiry_screens.kit_inquiry_contact,
        name="kit-inquiry-contact",
    ),
    path(
        "api/kit-inquiries/<str:inquiry_id>/draft",
        inquiry_screens.kit_inquiry_draft,
        name="kit-inquiry-draft",
    ),
    path("dashboard", dashboard.dashboard, name="dashboard"),
    path("dashboard/summary", dashboard.dashboard_summary, name="dashboard-summary"),
    path("api/chat", chat.chat, name="chat"),
    path("api/dashboard", ui_api.dashboard_json, name="dashboard-json"),
    path("api/dashboard/summary", ui_api.dashboard_summary_json, name="dashboard-summary-json"),
    path("api/bookings/search", ui_api.booking_search, name="booking-search"),
    path("api/bookings/<int:booking_id>/next", ui_api.booking_next, name="booking-next"),
    path(
        "api/bookings/<int:booking_id>/next/<slug:key>",
        ui_api.booking_next_propose,
        name="booking-next-propose",
    ),
    path("api/bookings", views.booking_list, name="booking-list"),
    path("api/bookings/export", views.booking_export, name="booking-export"),
    path("api/bookings/template.xlsx", views.booking_template, name="booking-template"),
    path("api/students", views.student_list, name="student-list"),
    path("api/students/export", views.student_export, name="student-export"),
    path("api/students/<int:student_id>", views.student_detail, name="student-detail"),
    path("api/students/template.xlsx", views.student_template, name="student-template"),
    path(
        "api/students/<int:student_id>/attachments",
        views.student_attachments,
        name="student-attachments",
    ),
    path(
        "api/students/<int:student_id>/attachments/<int:attachment_id>",
        views.student_attachment,
        name="student-attachment",
    ),
    path("api/inquiries/<int:inquiry_id>/draft", views.inquiry_draft, name="inquiry-draft"),
    path("api/bookings/<int:booking_id>/quote", views.booking_quote, name="booking-quote"),
    path("api/bookings/<int:booking_id>/contract", views.booking_contract, name="booking-contract"),
    path(
        "api/settlements/<str:period_id>/document",
        views.settlement_document,
        name="settlement-document",
    ),
    path("api/bookings/<int:booking_id>", views.booking_detail, name="booking-detail"),
    path(
        "api/bookings/<int:booking_id>/course",
        views.booking_change_course,
        name="booking-change-course",
    ),
]
