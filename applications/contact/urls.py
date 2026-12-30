from django.urls import path
from . import views

urlpatterns = [
    path("", views.contact_view, name="contact"),
    path("api/submit/", views.submit_contact, name="contact_submit"),
]

