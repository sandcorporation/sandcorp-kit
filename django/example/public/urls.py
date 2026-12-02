from django.urls import path

from public import views

urlpatterns = [
    path("api/demo/status", views.status, name="demo-status"),
    path("robots.txt", views.robots, name="demo-robots"),
]
