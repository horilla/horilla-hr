from django.utils.translation import gettext_lazy as _
from geopy.geocoders import Nominatim
from rest_framework import serializers

from horilla_api.api_serializers.scoped import ScopedModelSerializer

from .models import GeoFencing


class GeoFencingSetupSerializer(ScopedModelSerializer):
    class Meta:
        model = GeoFencing
        fields = "__all__"
        read_only_fields = ["company_id"]  # the view decides it

    def validate(self, data):
        geolocator = Nominatim(user_agent="geo_checker")  # Use a unique user-agent
        try:
            latitude = data.get("latitude")
            longitude = data.get("longitude")
            location = geolocator.reverse((latitude, longitude), exactly_one=True)
            if not location:
                raise serializers.ValidationError(_("Invalid Location"))
        except Exception as e:
            raise serializers.ValidationError(e)
        return data


class EmployeeLocationSerializer(ScopedModelSerializer):
    class Meta:
        model = GeoFencing
        fields = ["latitude", "longitude"]
