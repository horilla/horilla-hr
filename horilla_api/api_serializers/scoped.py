"""
Records named in a request body.

A related field looks the id up in its queryset. A queryset written in a class body is
built when the module is loaded, when there is no request and so no company, and finds
the records of every company. ``ScopedRelatedField`` asks the manager of the model again
in each request; for a company it finds the ones the caller may save records for.

Every serializer of the API that is made from a model extends ``ScopedModelSerializer``,
so the fields it builds itself follow the same rule.
"""

from django.core.files.uploadedfile import UploadedFile
from django.db.models import Manager
from rest_framework import serializers

from horilla.company_scope import companies_to_choose
from horilla.upload_limits import UploadRefused, check_size


class ScopedRelatedField(serializers.PrimaryKeyRelatedField):
    """
    A primary key of a record that is in reach in this request. A serializer that offers
    one exact record it already checked sets ``offers_checked_rows`` on the field.
    """

    offers_checked_rows = False

    def get_queryset(self):
        queryset = super().get_queryset()
        if queryset is None or self.offers_checked_rows:
            return queryset
        model = queryset.model
        if model._meta.label_lower == "base.company":
            return queryset.filter(pk__in=companies_to_choose().values("pk"))
        if isinstance(self.queryset, Manager):
            return queryset
        in_reach = model._default_manager.all().order_by()
        return queryset.filter(pk__in=in_reach.values("pk"))


class ScopedModelSerializer(serializers.ModelSerializer):
    """The base class of the model serializers of the API."""

    serializer_related_field = ScopedRelatedField

    def to_internal_value(self, data):
        """The size limits of uploaded files hold here as on the pages."""
        values = super().to_internal_value(data)
        errors = {}
        for name, value in values.items():
            if isinstance(value, UploadedFile):
                picture = isinstance(self.fields.get(name), serializers.ImageField)
                try:
                    check_size(
                        value, f"HORILLA_MAX_{'IMAGE' if picture else 'UPLOAD'}_MB"
                    )
                except UploadRefused as refused:
                    errors[name] = refused.messages
        if errors:
            raise serializers.ValidationError(errors)
        return values
