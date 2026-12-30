from django.core.exceptions import ValidationError
from django.db import models
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from base.methods import eval_validate
from base.models import HorillaMailTemplate
from employee.models import Employee
from horilla.horilla_middlewares import _thread_locals
from horilla.models import HorillaModel
from horilla_automations.methods.field_rules import (
    author_may_compare,
    author_may_send,
    author_may_use,
    may_send_to,
)
from horilla_automations.methods.methods import (
    compared_fields,
    get_model_class,
    split_condition,
)
from horilla_views.cbv_methods import render_template

MODEL_CHOICES = []

CONDITIONS = [
    ("equal", _("Equal (==)")),
    ("notequal", _("Not Equal (!=)")),
    ("lt", _("Less Than (<)")),
    ("gt", _("Greater Than (>)")),
    ("le", _("Less Than or Equal To (<=)")),
    ("ge", _("Greater Than or Equal To (>=)")),
    ("icontains", _("Contains")),
]


def automations_in_reach():
    """The automations a page may show and change: an automation names no company, so
    it goes by its mail template. Sending uses all of them."""
    templates = HorillaMailTemplate.objects.all()
    return MailAutomation.objects.filter(
        models.Q(mail_template__isnull=True) | models.Q(mail_template__in=templates)
    )


class MailAutomation(HorillaModel):
    """
    MailAutoMation
    """

    choices = [
        ("on_create", _("On Create")),
        ("on_update", _("On Update")),
        ("on_delete", _("On Delete")),
    ]
    SEND_OPTIONS = [
        ("email", _("Send as Email")),
        ("notification", _("Send as Notification")),
        ("both", _("Send as Email and Notification")),
    ]

    title = models.CharField(max_length=256, unique=True)
    method_title = models.CharField(max_length=100, editable=False)
    model = models.CharField(
        max_length=100, choices=MODEL_CHOICES, null=False, verbose_name=_("Model")
    )
    mail_to = models.TextField(verbose_name=_("Mail to/Notify to"))
    mail_details = models.CharField(
        max_length=250,
        help_text=_(
            "Fill mail template details(reciever/instance, `self` will be the person who trigger the automation)"
        ),
        verbose_name=_("Mail Details"),
    )
    mail_detail_choice = models.TextField(default="", editable=False)
    trigger = models.CharField(
        max_length=10, choices=choices, verbose_name=_("Trigger Condition")
    )
    # udpate the on_update logic to if and only if when
    # changes in the previous and current value
    mail_template = models.ForeignKey(
        HorillaMailTemplate,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        verbose_name=_("Mail Template"),
    )
    also_sent_to = models.ManyToManyField(
        Employee,
        blank=True,
        verbose_name=_("Also Send to"),
    )
    delivery_channel = models.CharField(
        default="email",
        max_length=50,
        choices=SEND_OPTIONS,
        verbose_name=_("Choose Delivery Channel"),
    )
    template_attachments = models.ManyToManyField(
        HorillaMailTemplate,
        related_name="template_attachment",
        blank=True,
        verbose_name=_("Template Attachments"),
    )
    condition_html = models.TextField(null=True, editable=False)
    condition_querystring = models.TextField(null=True, editable=False)

    condition = models.TextField()

    xss_exempt_fields = [
        "condition_html",
        "condition",
        "condition_querystring",
    ]

    def clean(self):
        super().clean()
        self.check_fields()

    def check_fields(self):
        """
        The author reads what an automation sends and learns what it compares, so
        both take the rights of the person who saves it. Without a request (a
        command) nobody is asked; the rules of a running automation still count.
        """
        user = getattr(getattr(_thread_locals, "request", None), "user", None)
        if user is None or not user.is_authenticated:
            return
        try:
            model = get_model_class(self.model)
        except LookupError:
            return
        if not author_may_use(model, user):
            raise ValidationError(
                {"model": _("You may not view these records, so not mail them either.")}
            )
        refused = {
            "condition": [
                path
                for path in compared_fields(split_condition(self.condition_querystring))
                if not author_may_compare(model, path, user)
            ],
            "mail_details": [
                path
                for path in [self.mail_details]
                if path and not author_may_send(model, path, user)
            ],
            "mail_to": [
                path for path in self.recipient_paths() if not may_send_to(model, path)
            ],
        }
        errors = {
            name: _("This field is not available to you in automations: %(field)s")
            % {"field": ", ".join(paths)}
            for name, paths in refused.items()
            if paths
        }
        if errors:
            raise ValidationError(errors)

    def recipient_paths(self):
        """``mail_to`` as a list: a form sets a list, the column holds its text."""
        paths = self.mail_to
        if isinstance(paths, str):
            try:
                paths = eval_validate(paths or "[]")
            except (ValueError, SyntaxError):
                return []
        return [str(path) for path in paths] if isinstance(paths, (list, tuple)) else []

    def save(self, *args, **kwargs):
        self.check_fields()
        if not self.pk:
            self.method_title = self.title.replace(" ", "_").lower()
        return super().save(*args, **kwargs)

    def __str__(self) -> str:
        return self.title

    def get_avatar(self):
        """
        Method will retun the api to the avatar or path to the profile image
        """
        url = f"https://ui-avatars.com/api/?name={self.title}&background=random"

        return url

    def get_mail_to_display(self):
        """
        method that returns the display value for `mail_to`
        field
        """
        mail_to = eval_validate(self.mail_to)
        mappings = []
        for mapping in mail_to:
            mapping = mapping.split("__")
            display = ""
            for split in mapping:
                split = split.replace("_id", "").replace("_", " ")
                split = split.capitalize()
                display = display + f"{split} >"
            display = display[:-1]
            mappings.append(display)
        return render_template(
            "horilla_automations/mail_to.html", {"instance": self, "mappings": mappings}
        )

    def get_mail_cc_display(self):
        employees = self.also_sent_to.all()
        return render_template(
            "horilla_automations/mail_cc.html", {"employees": employees}
        )

    def detailed_url(self):
        return reverse("automation-detailed-view", kwargs={"pk": self.pk})

    def conditions(self):
        return render_template(
            "horilla_automations/conditions.html", {"instance": self}
        )

    def delete_url(self):
        return reverse("delete-automation", kwargs={"pk": self.pk})

    def edit_url(self):
        """
        Edit url
        """
        return reverse("update-automation", kwargs={"pk": self.pk})

    def trigger_display(self):
        """"""
        return self.get_trigger_display()

    def detail_view_actions(self):
        """
        This method for get detail view actions.
        """

        return render_template(
            path="horilla_automations/detail_actions.html",
            context={"instance": self},
        )
