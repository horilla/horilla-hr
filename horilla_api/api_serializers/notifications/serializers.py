from horilla_api.api_serializers.scoped import ScopedModelSerializer
from notifications.models import Notification


class NotificationSerializer(ScopedModelSerializer):
    class Meta:
        model = Notification
        fields = ["id", "level", "unread", "verb", "timestamp", "deleted", "data"]

    def to_representation(self, instance):
        """The verb as the person reads it: translated, with its ``%(name)s`` placeholders filled in."""
        data = super().to_representation(instance)
        try:
            data["verb"] = instance.get_translated_verb()
        except (KeyError, TypeError, ValueError):
            pass  # a verb whose placeholders do not fit its params keeps its stored text
        return data
