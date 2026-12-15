from django.urls import path

from ...api_views.mobile.views import MobileHomeAPIView, MobileRosterAPIView

urlpatterns = [
    path("home/", MobileHomeAPIView.as_view(), name="api-mobile-home"),
    path("roster/", MobileRosterAPIView.as_view(), name="api-mobile-roster"),
]
