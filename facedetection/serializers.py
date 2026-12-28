from horilla_api.api_serializers.scoped import ScopedModelSerializer

from .models import *


class FaceDetectionSerializer(ScopedModelSerializer):
    class Meta:
        model = FaceDetection
        fields = "__all__"
        read_only_fields = ["company_id"]  # the view decides it


class EmployeeFaceDetectionSerializer(ScopedModelSerializer):
    """The reference photo and when it was taken; the template itself is never exposed."""

    class Meta:
        model = EmployeeFaceDetection
        fields = ["id", "employee_id", "image", "registered_at", "needs_reregistration"]
        read_only_fields = fields
