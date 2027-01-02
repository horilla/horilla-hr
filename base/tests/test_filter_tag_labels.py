"""
The tags above a filtered list read as the filter form does: the filter's
own label and the name of the chosen option ("OT Approved?: Yes"), not the
query key and raw value ("Attendance overtime approve: True").
"""

from django.test import SimpleTestCase

from attendance.filters import AttendanceFilters
from base.methods import humanize_filter_tags


def tags(query, filter_class=AttendanceFilters):
    data_dict = {key: list(values) for key, values in query.items()}
    data_dict, labels, _extras = humanize_filter_tags(data_dict, filter_class)
    return (
        {key: str(label) for key, label in labels.items()},
        {key: [str(v) for v in values] for key, values in data_dict.items()},
    )


class TestTagsUseTheFiltersWording(SimpleTestCase):
    def test_tags_already_worded_are_kept(self):
        labels, values = tags(
            {
                "attendance_date__gte": ["2026-11-02"],
                "attendance_date__lte": ["2026-11-02"],
            }
        )
        self.assertEqual(labels["attendance_date__gte"], "Attendance date")
        self.assertEqual(values["attendance_date__gte"], ["02 Nov 2026"])
