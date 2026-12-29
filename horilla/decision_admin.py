"""
The admin site for records on which somebody else decides.

Requests are decided on their own pages, which check who decides and also carry the
decision out. On the admin site the state is therefore only read, and nobody but a
superuser changes, deletes or adds the own record there.
"""

from django.contrib import admin

from horilla.own_request import employee_of, may_decide


class DecisionAdmin(admin.ModelAdmin):
    # The fields that hold the decision.
    decision_fields = ()
    # The field that names the person the record is for.
    person_field = "employee_id"

    def get_readonly_fields(self, request, obj=None):
        return (*super().get_readonly_fields(request, obj), *self.decision_fields)

    def _stored(self, obj):
        # As it is stored: ``obj`` can be an earlier version of it.
        return self.model._base_manager.filter(pk=obj.pk).first() or obj

    def _own(self, request, obj):
        if obj is None:
            return False
        person = getattr(self._stored(obj), self.person_field, None)
        return person is not None and not may_decide(request.user, person)

    def has_change_permission(self, request, obj=None):
        return not self._own(request, obj) and super().has_change_permission(
            request, obj
        )

    def has_delete_permission(self, request, obj=None):
        return not self._own(request, obj) and super().has_delete_permission(
            request, obj
        )

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        field = super().formfield_for_foreignkey(db_field, request, **kwargs)
        employee = employee_of(request.user)
        if (
            field is not None
            and db_field.name == self.person_field
            and employee is not None
            and not request.user.is_superuser
        ):
            field.queryset = field.queryset.exclude(pk=employee.pk)
        return field

    def delete_queryset(self, request, queryset):
        # One by one, so that each goes through the delete() of the record.
        for record in queryset:
            if self.has_delete_permission(request, record):
                record.delete()
