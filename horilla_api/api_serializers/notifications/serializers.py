from horilla_api.api_serializers.scoped import ScopedModelSerializer
from notifications.models import Notification


class NotificationSerializer(ScopedModelSerializer):
    class Meta:
        model = Notification
        fields = ["id", "level", "unread", "verb", "timestamp", "deleted", "data"]
