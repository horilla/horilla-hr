"""What a dataset is: its fields, how a file is checked, and how it is written."""

from dataclasses import dataclass, field

from horilla.company_scope import rows_of_companies
from horilla.import_permissions import may_import, refused_record_message


@dataclass
class Field:
    key: str  # the name the row carries, and the template's column header
    label: str = ""
    required: bool = False
    aliases: tuple = ()
    sample: str = ""
    group: str = ""
    # How a value is edited on the review page: text, email, tel, date, number,
    # choice (a fixed list), or suggest (free text that offers what already exists).
    kind: str = "text"
    choices: tuple = ()
    suggest: str = ""

    def __post_init__(self):
        self.label = self.label or self.key


@dataclass
class Context:
    """Who is importing, and which company the session is on (None = all)."""

    user: object = None
    company: object = None

    def rows(self, model):
        """The records of ``model`` this import may show, name or change: those of its
        company and those of no company. Without a company (a superuser), every one."""
        everything = model.objects.entire()
        if self.company is None:
            return everything
        return rows_of_companies(everything, [self.company.pk])

    def own(self, record):
        """A record this import made for its company. One that exists keeps its own."""
        if self.company is not None:
            record.company_id.add(self.company)
        return record

    def taken(self, model, column):
        """The values of a unique column that records of other companies use."""
        if self.company is None:
            return set()
        everything = set(model.objects.entire().values_list(column, flat=True))
        return everything - set(self.rows(model).values_list(column, flat=True))


@dataclass
class Checked:
    valid: list = field(default_factory=list)
    errors: list = field(
        default_factory=list
    )  # [{"row": n, "data": {...}, "messages": [...]}]
    will_create: dict = field(
        default_factory=dict
    )  # {"companies": ["A"], "departments": [...]}
    unchanged: list = field(
        default_factory=list
    )  # update mode: matched, nothing differs


class Dataset:
    key = ""
    label = ""
    subtitle = ""
    icon = "people-outline"
    permission = ""
    # What changing existing records takes, on top of ``permission`` (which is about adding).
    update_permissions: list = []
    available = True
    # Whether existing records can be updated from a sheet, and the fields that find them.
    supports_update = False
    match_choices: list = []
    # The fields that find a record when the sheet has no say (no choice to offer).
    default_match_keys: list = ["Badge ID"]
    # Match fields that are always used and cannot be unticked.
    locked_match_keys: list = []
    match_help = (
        "Only what the sheet fills in is changed. Blank cells leave the current value alone. "
        "A key itself is never changed: to change Badge ID, find people by Email or Phone."
    )
    hint_create = "Adds people who are not in Horilla yet. Existing Badge IDs and emails are skipped."
    hint_update = "Finds people by Badge ID, Email or Phone and changes only what the sheet fills in."
    hint_both = "Updates people the sheet finds by Badge ID, Email or Phone, and creates everyone else in the same import."
    fields: list = []
    # {Field.group: "app.model"}: the model the columns of a group are written to. They
    # need its add or change permission; a group that is not listed is never imported.
    group_models: dict = {}
    # {will_create key: model}, so the review can name each kind by the model's own plural name.
    created_models: dict = {}
    # {will_create key: field}: the column whose value names the record that is made.
    created_from: dict = {}
    # A line under the fields on the upload page, in place of the company note.
    upload_note = ""
    # The columns shown for each record in the review tables.
    preview_columns: list = []

    def required_keys(self):
        return [f.key for f in self.fields if f.required]

    def may_write(self, user, spec, mode):
        """May ``user`` fill the column ``spec`` in this import mode?"""
        model = self.group_models.get(spec.group)
        return model is not None and may_import(user, model, mode)

    def allowed_fields(self, user, *modes):
        """The columns ``user`` may fill in at least one of ``modes``.

        Names that start with "__" are notes an import keeps on a row, never columns.
        """
        return [
            f
            for f in self.fields
            if not f.key.startswith("__")
            and any(self.may_write(user, f, m) for m in modes)
        ]

    def rows_creating(self, key, checked):
        """The valid rows for which a new record of the kind ``key`` would be made."""
        names = set(checked.will_create.get(key, []))
        return [r for r in checked.valid if r.get(self.created_from[key]) in names]

    def refuse_new_records(self, checked, user):
        """Rows that would create a record ``user`` may not add become errors."""
        for key, column in self.created_from.items():
            model = self.created_models[key]
            if may_import(user, model):
                continue
            refused = {id(r): r for r in self.rows_creating(key, checked)}
            checked.valid = [r for r in checked.valid if id(r) not in refused]
            checked.errors += [
                self._refused_entry(
                    r, column, refused_record_message(model, r.get(column))
                )
                for r in refused.values()
            ]
            checked.will_create.pop(key, None)
        checked.errors.sort(key=lambda e: e["row"])
        return checked

    def _refused_entry(self, row, column, message):
        def first(*keys):
            return next((str(row[k]) for k in keys if row.get(k)), "-")

        keys = {f.key for f in self.fields}
        return {
            "row": int(row.get("__row") or 0),
            "name": first("First Name", "Candidate Name", "Asset Name"),
            "badge": first("Badge ID", "Email", "Serial No."),
            "messages": [message],
            "by_field": {column: message},
            "data": {k: v for k, v in row.items() if k in keys},
        }

    def suggestions(self, ctx):
        """{suggest key: existing names}, for the fields that offer them."""
        return {}

    def prepare(self, rows, ctx):
        """Hook: fill defaults, derive fields. Returns the rows."""
        return rows

    def check(self, rows, ctx, progress=None, mode="create", match_keys=()) -> Checked:
        """``progress(percent)`` is called as the check goes, 0 to 100."""
        raise NotImplementedError

    def commit(self, rows, ctx, mode="create", progress=None) -> dict:
        raise NotImplementedError
