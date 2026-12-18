from rest_framework import serializers

from .models import *


class FaceDetectionSerializer(serializers.ModelSerializer):
    class Meta:
        model = FaceDetection
        fields = "__all__"


class EmployeeFaceDetectionSerializer(serializers.ModelSerializer):
    """The reference photo and when it was taken; the template itself is never exposed."""

    class Meta:
        model = EmployeeFaceDetection
        fields = ["id", "employee_id", "image", "registered_at", "needs_reregistration"]
        read_only_fields = fields
