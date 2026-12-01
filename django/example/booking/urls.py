from django.urls import path

from booking import views

urlpatterns = [
    path("api/bookings", views.booking_list, name="booking-list"),
    path("api/bookings/<int:booking_id>", views.booking_detail, name="booking-detail"),
    path(
        "api/bookings/<int:booking_id>/course",
        views.booking_change_course,
        name="booking-change-course",
    ),
]
