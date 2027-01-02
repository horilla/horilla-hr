# Optional employee module restrictions

Use this when parts of self-service should be visible only to selected roles. Run migrations first. Under Roles and Permissions, find Company in Base and assign the relevant **Can access** permissions to employees or groups. Then set a comma-separated list and restart the application.

```ini
HORILLA_RESTRICTED_MODULES=directory,asset,pms
```

This example requires `base.access_directory`, `base.access_asset` and `base.access_pms` respectively. An empty list preserves existing access. Unknown entries stop startup. Superusers retain access. Company-scoped group permissions use the normal active company.

- Supported module names are `asset`, `helpdesk`, `offboarding`, `onboarding`, `pms`, `project`, `recruitment`, `report`, `surveys`. These cover the corresponding signed-in sidebar sections and URL prefixes, including their API and versioned API routes.
- `directory` covers employee list, search, export, organisation chart, employee dashboard and profile browsing. Employees can still open their own profile and use self-service pages such as policies.
- A grant removes only the extra restriction. Existing view permissions, record ownership and company scoping still apply. Give managers the corresponding module grants as well.
- Public pages and candidate invitations retain their own access rules. This setting does not hide every employee reference in other modules, such as a manager's name on a leave request, or change access to independent dashboard widgets or Django admin.
