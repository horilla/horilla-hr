"""The leave mail sender runs in its own thread and must close its connection."""

from unittest import mock

from django.test import RequestFactory, SimpleTestCase

from leave.threading import LeaveMailSendThread


class LeaveMailThreadConnectionTests(SimpleTestCase):
    def run_thread(self, **send):
        thread = LeaveMailSendThread(RequestFactory().get("/"), mock.Mock(), "approve")
        with mock.patch("leave.threading.connection") as connection, mock.patch.object(
            LeaveMailSendThread, "send_email", **send
        ) as send_email:
            try:
                # run() and not start(): the error must reach the test
                thread.run()
            finally:
                send_email.assert_called_once()
                connection.close.assert_called_once_with()

    def test_the_connection_is_closed_after_sending(self):
        self.run_thread()

    def test_the_connection_is_closed_when_sending_fails(self):
        with self.assertRaisesMessage(OSError, "mail server is down"):
            self.run_thread(side_effect=OSError("mail server is down"))
