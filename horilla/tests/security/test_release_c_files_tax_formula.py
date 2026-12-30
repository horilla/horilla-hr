"""A tax formula runs in a process of its own, with limits for its time and memory."""

import math
import os
import subprocess
import sys
import time
import unittest
from decimal import Decimal
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings

from horilla.limited_process import python_program
from payroll.methods import safe_tax_code
from payroll.methods.safe_tax_code import (
    TaxCodeValidationError,
    TaxFormulaTimeout,
    run_tax_formula,
    validate_tax_code,
)


def formula(body):
    return f"def calculate_federal_tax(y):\n    {body}\n"


class TaxFormulaProcessTests(SimpleTestCase):
    def test_one_long_calculation_is_stopped(self):
        # A single step for Python: a thread in this process could not be
        # interrupted in it, and it would hold up all others.
        started = time.monotonic()
        with self.assertRaises(TaxFormulaTimeout):
            run_tax_formula(formula("return 7 ** 3000000 % 10"), 1, timeout=0.3)
        self.assertLess(time.monotonic() - started, 1.5)

    @override_settings(HORILLA_TAX_FORMULA_SECONDS=0.3)
    def test_the_time_is_a_setting(self):
        with self.assertRaisesRegex(TaxFormulaTimeout, "0.3s"):
            run_tax_formula(formula("while True:\n        pass"), 1)

    @unittest.skipUnless(sys.platform.startswith("linux"), "needs RLIMIT_AS")
    def test_the_memory_is_limited(self):
        with self.assertRaisesRegex(safe_tax_code.TaxFormulaError, "memory"):
            run_tax_formula(formula("return len([0] * 100000000)"), 1)

    def test_the_formula_runs_outside_this_process(self):
        # Shared builtins would show the change; a process of its own does not.
        with patch.dict(safe_tax_code.pack.__globals__["SAFE_BUILTINS"], abs=max):
            self.assertEqual(run_tax_formula(formula("return abs(-3)"), 1), 3)

    def test_the_process_gets_no_settings_and_no_packages(self):
        with (
            patch.dict(os.environ, SYNTHETIC_SECRET="value"),
            patch.object(subprocess, "run", wraps=subprocess.run) as run,
        ):
            self.assertEqual(run_tax_formula(formula("return y"), 5), 5)
        command = run.call_args.args[0]
        self.assertEqual(command[1:3], ["-I", "-S"])
        self.assertLessEqual(set(run.call_args.kwargs["env"]), {"SYSTEMROOT"})

    def test_a_process_that_ends_early_is_an_error(self):
        broken = subprocess.CompletedProcess([], -9, stdout=b"")
        with (
            patch.object(subprocess, "run", return_value=broken),
            self.assertLogs("payroll.methods.safe_tax_code", "ERROR"),
            self.assertRaisesRegex(safe_tax_code.TaxFormulaError, "stopped"),
        ):
            run_tax_formula(formula("return y"), 1)

    def test_a_server_that_embeds_python_finds_one(self):
        with patch.object(sys, "executable", "/usr/sbin/some-server"):
            self.assertTrue(os.path.basename(python_program()).startswith("py"))
            self.assertEqual(run_tax_formula(formula("return y"), 2), 2)


class SameResultTests(SimpleTestCase):
    """What comes back is what the formula returned, to the last digit."""

    def test_numbers(self):
        for value in (0, -7, 12345678901234567890, 0.1 + 0.2, 1e300, -0.0, True):
            with self.subTest(value=value):
                result = run_tax_formula(formula("return y"), value)
                self.assertEqual(repr(result), repr(value))
        self.assertEqual(
            run_tax_formula(formula("return y * 2"), Decimal("10.10")), Decimal("20.20")
        )
        self.assertTrue(math.isinf(run_tax_formula(formula("return y"), math.inf)))

    def test_other_results(self):
        self.assertIsNone(run_tax_formula(formula("return None"), 1))
        self.assertEqual(run_tax_formula(formula("return 'text'"), 1), "text")
        self.assertEqual(repr(run_tax_formula(formula("return [y, 2]"), 1)), "[1, 2]")

    def test_the_error_of_a_formula(self):
        for body, error, text in (
            ("return y / 0", ZeroDivisionError, "division by zero"),
            ("return {}['rate']", KeyError, "'rate'"),
            ("return rate", NameError, "name 'rate' is not defined"),
            ("return [][1]", IndexError, "list index out of range"),
            ("return y + 'a'", TypeError, "unsupported operand"),
            ("return calculate_federal_tax(y)", RecursionError, "recursion"),
            ("return sum(range(10**9))", TaxCodeValidationError, "exceeds"),
        ):
            with self.subTest(body=body):
                with self.assertRaises(error) as caught:
                    run_tax_formula(formula(body), 1)
                self.assertIn(text, str(caught.exception))


class CheckTests(SimpleTestCase):
    def test_a_formula_that_cannot_be_read_is_refused(self):
        for code in (
            formula("return " + "(" * 5000 + "1" + ")" * 5000),
            formula("return " + "-" * 50_000 + "1"),
            formula("return 1") + "\0",
            formula("return 1") + "#" * 100_001,
        ):
            with (
                self.subTest(code=code[:60]),
                self.assertRaises(TaxCodeValidationError),
            ):
                validate_tax_code(code)
        validate_tax_code(formula("return 1") + "#" * 50_000)
