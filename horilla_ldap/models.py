from django.db import models

from horilla.encrypted_fields import EncryptedTextField

# Create your models here.


class LDAPSettings(models.Model):
    ldap_server = models.CharField(max_length=255, default="ldap://127.0.0.1:389")
    bind_dn = models.CharField(max_length=255, default="cn=admin,dc=horilla,dc=com")
    bind_password = EncryptedTextField(max_length=255)
    base_dn = models.CharField(max_length=255, default="ou=users,dc=horilla,dc=com")

    class Meta:
        verbose_name = "LDAP Settings"

    def __str__(self):
        return f"LDAP Settings ({self.ldap_server})"
