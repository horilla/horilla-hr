"""
horilla_api/api_serializers/helpdesk/serializers.py
"""

from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from base.models import Tags
from employee.models import Employee
from helpdesk.methods import clean_raised_on
from helpdesk.models import (
    FAQ,
    Attachment,
    ClaimRequest,
    Comment,
    DepartmentManager,
    FAQCategory,
    Ticket,
    TicketType,
)


class TicketTypeSerializer(serializers.ModelSerializer):
    """Serializer for ticket type data."""

    class Meta:
        """Meta options for TicketTypeSerializer."""

        model = TicketType
        fields = "__all__"


class FAQCategorySerializer(serializers.ModelSerializer):
    """Serializer for FAQ category data."""

    class Meta:
        """Meta options for FAQCategorySerializer."""

        model = FAQCategory
        fields = "__all__"


class FAQSerializer(serializers.ModelSerializer):
    """Serializer for FAQ data."""

    category = FAQCategorySerializer(read_only=True)
    category_id = serializers.PrimaryKeyRelatedField(
        queryset=FAQCategory.objects.all(), source="category", write_only=True
    )
    tags = serializers.PrimaryKeyRelatedField(
        queryset=Tags.objects.all(), many=True, required=False
    )

    class Meta:
        """Meta options for FAQSerializer."""

        model = FAQ
        fields = "__all__"


class DepartmentManagerSerializer(serializers.ModelSerializer):
    """Serializer for department manager data."""

    manager = serializers.SerializerMethodField()
    department = serializers.SerializerMethodField()

    class Meta:
        """Meta options for DepartmentManagerSerializer."""

        model = DepartmentManager
        fields = "__all__"

    def get_manager(self, obj):
        """Return the manager's id and name details."""
        if obj.manager:
            return {
                "id": obj.manager.id,
                "employee_first_name": obj.manager.employee_first_name,
                "employee_last_name": obj.manager.employee_last_name,
                "get_full_name": obj.manager.get_full_name(),
            }
        return None

    def get_department(self, obj):
        """Return the department's id and name."""
        if obj.department:
            return {
                "id": obj.department.id,
                "department": obj.department.department,
            }
        return None


class CommentSerializer(serializers.ModelSerializer):
    """Serializer for comment data."""

    employee_id = serializers.SerializerMethodField()
    employee_id_write = serializers.PrimaryKeyRelatedField(
        queryset=Employee.objects.all(),
        source="employee_id",
        write_only=True,
        required=False,
    )
    ticket_id = serializers.PrimaryKeyRelatedField(
        queryset=Ticket.objects.all(), source="ticket", write_only=True
    )

    attachments = serializers.SerializerMethodField()

    class Meta:
        """Meta options for CommentSerializer."""

        model = Comment
        fields = "__all__"
        # Written through ``ticket_id``; the model's own ``ticket`` field would otherwise be demanded as well.
        extra_kwargs = {"ticket": {"read_only": True}}

    def get_employee_id(self, obj):
        """Return the related employee's id and name details."""
        if obj.employee_id:
            return {
                "id": obj.employee_id.id,
                "employee_first_name": obj.employee_id.employee_first_name,
                "employee_last_name": obj.employee_id.employee_last_name,
                "get_full_name": obj.employee_id.get_full_name(),
            }
        return None

    def get_attachments(self, obj):
        """Return the files attached to the comment."""
        return AttachmentSerializer(obj.comment_attachment.all(), many=True).data


class AttachmentSerializer(serializers.ModelSerializer):
    """Serializer for attachment data."""

    ticket_id = serializers.PrimaryKeyRelatedField(
        queryset=Ticket.objects.all(), source="ticket", write_only=True, required=False
    )
    comment_id = serializers.PrimaryKeyRelatedField(
        queryset=Comment.objects.all(),
        source="comment",
        write_only=True,
        required=False,
    )

    class Meta:
        """Meta options for AttachmentSerializer."""

        model = Attachment
        fields = "__all__"


class ClaimRequestSerializer(serializers.ModelSerializer):
    """Serializer for claim request data."""

    ticket_id = serializers.SerializerMethodField()
    ticket_id_write = serializers.PrimaryKeyRelatedField(
        queryset=Ticket.objects.all(), source="ticket_id", write_only=True
    )
    employee_id = serializers.SerializerMethodField()
    employee_id_write = serializers.PrimaryKeyRelatedField(
        queryset=Employee.objects.all(), source="employee_id", write_only=True
    )

    class Meta:
        """Meta options for ClaimRequestSerializer."""

        model = ClaimRequest
        fields = "__all__"
        read_only_fields = ("is_approved", "is_rejected")

    def get_ticket_id(self, obj):
        """Return the related ticket's id and title."""
        if obj.ticket_id:
            return {
                "id": obj.ticket_id.id,
                "title": obj.ticket_id.title,
            }
        return None

    def get_employee_id(self, obj):
        """Return the related employee's id and name details."""
        if obj.employee_id:
            return {
                "id": obj.employee_id.id,
                "employee_first_name": obj.employee_id.employee_first_name,
                "employee_last_name": obj.employee_id.employee_last_name,
                "get_full_name": obj.employee_id.get_full_name(),
            }
        return None


class TicketSerializer(serializers.ModelSerializer):
    """Serializer for ticket data."""

    employee_id = serializers.SerializerMethodField()
    employee_id_write = serializers.PrimaryKeyRelatedField(
        queryset=Employee.objects.all(),
        source="employee_id",
        write_only=True,
        required=False,
    )
    ticket_type = TicketTypeSerializer(read_only=True)
    ticket_type_id = serializers.PrimaryKeyRelatedField(
        queryset=TicketType.objects.all(), source="ticket_type", write_only=True
    )
    assigned_to = serializers.SerializerMethodField()
    assigned_to_ids = serializers.PrimaryKeyRelatedField(
        queryset=Employee.objects.all(),
        many=True,
        source="assigned_to",
        write_only=True,
        required=False,
    )
    tags = serializers.SerializerMethodField()
    tags_ids = serializers.PrimaryKeyRelatedField(
        queryset=Tags.objects.all(),
        many=True,
        source="tags",
        write_only=True,
        required=False,
    )
    raised_on_display = serializers.SerializerMethodField()
    comments = CommentSerializer(many=True, read_only=True)
    attachments = AttachmentSerializer(
        many=True, read_only=True, source="ticket_attachment"
    )

    class Meta:
        """Meta options for TicketSerializer."""

        model = Ticket
        fields = "__all__"
        extra_kwargs = {
            "assigned_to": {"read_only": True},
            "tags": {"read_only": True},
            "status": {"read_only": True},
        }

    def validate(self, attrs):
        """The department, job position or employee the ticket is forwarded to must exist."""
        attrs = super().validate(attrs)
        if "assigning_type" in attrs or "raised_on" in attrs:
            raised_on = clean_raised_on(
                attrs.get(
                    "assigning_type", getattr(self.instance, "assigning_type", None)
                ),
                attrs.get("raised_on", getattr(self.instance, "raised_on", None)),
                ticket=self.instance,
            )
            if raised_on is None:
                raise serializers.ValidationError(
                    {
                        "raised_on": _(
                            "Select a valid choice. That choice is not one of the"
                            " available choices."
                        )
                    }
                )
            attrs["raised_on"] = raised_on
        return attrs

    def get_employee_id(self, obj):
        """Return the related employee's id and name details."""
        if obj.employee_id:
            return {
                "id": obj.employee_id.id,
                "employee_first_name": obj.employee_id.employee_first_name,
                "employee_last_name": obj.employee_id.employee_last_name,
                "get_full_name": obj.employee_id.get_full_name(),
            }
        return None

    def get_assigned_to(self, obj):
        """Return the id and name details of the assigned employees."""
        if obj.assigned_to.exists():
            return [
                {
                    "id": emp.id,
                    "employee_first_name": emp.employee_first_name,
                    "employee_last_name": emp.employee_last_name,
                    "get_full_name": emp.get_full_name(),
                }
                for emp in obj.assigned_to.all()
            ]
        return []

    def get_tags(self, obj):
        """Return the id and name of each tag on the ticket."""
        if obj.tags.exists():
            return [{"id": tag.id, "name": tag.title} for tag in obj.tags.all()]
        return []

    def get_raised_on_display(self, obj):
        """Return the display name of the object the ticket is raised on."""
        try:
            return obj.get_raised_on()
        except:
            return obj.raised_on
