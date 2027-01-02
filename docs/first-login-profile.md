# Require an employee profile before first use

After migrating, set `HORILLA_ONBOARDING_FIELDS` to the personal details employees must confirm. Leave it empty to keep the default sign-in behaviour.

```ini
HORILLA_ONBOARDING_FIELDS=phone,address,emergency_contact_name,emergency_contact
HORILLA_ONBOARDING_FROM=2030-01-01
```

Set the optional start date to the first account creation date to include, in the site's time zone. Without a start date, all active employee accounts except superusers must submit once. The form is independent of the recruitment portal, so a manually created employee can use it too. Password changes and two-factor verification take priority.

Available fields are `phone`, `address`, `city`, `state`, `country`, `zip`, `dob`, `emergency_contact_name`, `emergency_contact` and `emergency_contact_relation`. Select only what the organisation needs. Values are stored on the ordinary employee profile and follow its existing visibility rules. The form does not collect identity documents or payroll details.

The employee signs in on the web and confirms the selected fields, including any prefilled values. The dashboard becomes available after a valid submission. Changing the list later does not reopen completed submissions. Until then, ordinary browser navigation returns to the form and protected API requests return HTTP 403. Employees using the mobile app need to complete this one-time step in a browser.
