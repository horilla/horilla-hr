"""The first passwords of imported employees are set in a thread, which must close its connection."""

from unittest import mock

from django.test import SimpleTestCase

from employee.methods.methods import set_initial_password


class InitialPasswordConnectionTests(SimpleTestCase):
    def run_for(self, *employees):
        with mock.patch("employee.methods.methods.connection") as connection:
            set_initial_password(employees)
        connection.close.assert_called_once_with()

    def test_the_connection_is_closed_and_one_failure_does_not_stop_the_rest(self):
        broken, fine = mock.Mock(), mock.Mock()
        broken.employee_user_id.save.side_effect = OSError("database went away")
        self.run_for(broken, fine)
        for employee in (broken, fine):
            employee.employee_user_id.set_password.assert_called_once()
        fine.employee_user_id.save.assert_called_once_with()
