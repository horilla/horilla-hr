"""
outlook_auth/forms.py
"""

from base.forms import ModelForm
from horilla.secret_fields import KeepSavedSecretsMixin
from outlook_auth import models


class OutlookServerForm(KeepSavedSecretsMixin, ModelForm):
    """
    OutlookServerForm
    """

    secret_fields = ("outlook_client_secret",)
    secret_destinations = ("outlook_token_url",)

    class Meta:
        """
        Meta
        """

        model = models.AzureApi
        fields = "__all__"
