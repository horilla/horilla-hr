"""The rotation rule engine: which shift, or week-off, a rotation gives on each date."""

from datetime import date, timedelta
from types import SimpleNamespace

from django.test import SimpleTestCase

from base.rotation import (
    OFF,
    RotationRule,
    cycle_ids,
    parse_rule,
    rotation_days,
    validate_rule,
)

DAY, NIGHT, EVENING = 1, 2, 3
MONDAY = date(2027, 3, 1)


def at(offset, start=MONDAY):
    return start + timedelta(days=offset)


def make(based_on="after", shifts=(DAY, NIGHT), rule=None, **extra):
    rotating = SimpleNamespace(
        shift1_id=shifts[0],
        shift2_id=shifts[1],
        additional_data={"additional_shifts": [str(i) for i in shifts[2:]]},
        rule=rule or {},
    )
    values = {
        "start_date": MONDAY,
        "based_on": based_on,
        "rotate_after_day": 7,
        "rotate_every_weekend": "monday",
        "rotate_every": "1",
        "start_position": 0,
        "weekoff_offset": 0,
        "from_start": True,
        "valid_from": None,
        "valid_to": None,
        "created_at": None,
        "rotating_shift_id": rotating,
    }
    values.update(extra)
    return SimpleNamespace(**values)


def run(assign, days=28, scheduled=None, start=MONDAY):
    return rotation_days(assign, start, at(days - 1, start), scheduled)


def weekdays_off(result):
    return sorted({day.weekday() for day, value in result.items() if value == OFF})


class CycleTests(SimpleTestCase):
    def test_gaps_are_dropped(self):
        rotating = SimpleNamespace(
            shift1_id=1,
            shift2_id=None,
            additional_data={"additional_shifts": ["", "4"]},
        )
        self.assertEqual(cycle_ids(rotating), [1, 4])

    def test_a_rotation_without_shifts_gives_nothing(self):
        assign = make(shifts=(None, None))
        self.assertEqual(run(assign), {})


class IntervalTests(SimpleTestCase):
    def test_the_legacy_rotation_waits_for_the_first_change(self):
        assign = make(from_start=False, rotate_after_day=3)
        result = run(assign)
        self.assertNotIn(at(2), result)
        self.assertEqual(result[at(3)], DAY)
        self.assertEqual(result[at(6)], NIGHT)
        self.assertEqual(result[at(9)], DAY)

    def test_a_rotation_can_start_on_its_start_date(self):
        assign = make(rotate_after_day=3)
        result = run(assign)
        self.assertEqual(result[at(0)], DAY)
        self.assertEqual(result[at(2)], DAY)
        self.assertEqual(result[at(3)], NIGHT)
        self.assertEqual(result[at(6)], DAY)

    def test_the_weekly_rotation_changes_on_the_chosen_weekday(self):
        assign = make(based_on="weekly", rotate_every_weekend="wednesday")
        result = run(assign)
        self.assertEqual(result[at(0)], DAY)
        self.assertEqual(result[at(1)], DAY)
        self.assertEqual(result[at(2)], NIGHT)
        self.assertEqual(result[at(8)], NIGHT)
        self.assertEqual(result[at(9)], DAY)

    def test_the_weekly_rotation_starting_on_that_weekday_has_no_short_block(self):
        assign = make(based_on="weekly", rotate_every_weekend="monday")
        result = run(assign)
        self.assertEqual(result[at(0)], DAY)
        self.assertEqual(result[at(6)], DAY)
        self.assertEqual(result[at(7)], NIGHT)

    def test_the_monthly_rotation_changes_on_the_chosen_day(self):
        assign = make(based_on="monthly", rotate_every="10", from_start=False)
        result = rotation_days(assign, MONDAY, date(2027, 4, 30))
        self.assertNotIn(date(2027, 3, 9), result)
        self.assertEqual(result[date(2027, 3, 10)], DAY)
        self.assertEqual(result[date(2027, 4, 9)], DAY)
        self.assertEqual(result[date(2027, 4, 10)], NIGHT)

    def test_each_member_can_start_on_another_shift_of_the_cycle(self):
        assign = make(rotate_after_day=7, start_position=1)
        result = run(assign)
        self.assertEqual(result[at(0)], NIGHT)
        self.assertEqual(result[at(7)], DAY)

    def test_a_cycle_can_have_three_shifts(self):
        assign = make(rotate_after_day=2, shifts=(DAY, NIGHT, EVENING))
        result = run(assign)
        self.assertEqual(
            [result[at(i)] for i in (0, 2, 4, 6)], [DAY, NIGHT, EVENING, DAY]
        )

    def test_each_shift_can_run_a_different_number_of_days(self):
        assign = make(rule={"block_days": [5, 2]})
        result = run(assign, days=14)
        self.assertEqual(
            [result[at(i)] for i in range(14)],
            [DAY] * 5 + [NIGHT] * 2 + [DAY] * 5 + [NIGHT] * 2,
        )

    def test_block_lengths_that_do_not_match_the_shifts_are_ignored(self):
        assign = make(rotate_after_day=3, rule={"block_days": [5]})
        result = run(assign, days=7)
        self.assertEqual(result[at(3)], NIGHT)


class WorkdayTests(SimpleTestCase):
    def test_a_shift_runs_for_its_working_days_not_calendar_days(self):
        assign = make(
            based_on="workdays",
            rotate_after_day=5,
            rule={"weekoff": "fixed", "weekoff_days": [5, 6]},
        )
        result = run(assign, days=21)
        self.assertEqual([result[at(i)] for i in range(5)], [DAY] * 5)
        self.assertEqual([result[at(i)] for i in (5, 6)], [OFF, OFF])
        self.assertEqual([result[at(i)] for i in range(7, 12)], [NIGHT] * 5)
        self.assertEqual([result[at(i)] for i in range(14, 19)], [DAY] * 5)

    def test_a_block_can_span_a_weekend(self):
        assign = make(
            based_on="workdays",
            rotate_after_day=3,
            rule={"weekoff": "fixed", "weekoff_days": [5, 6]},
        )
        result = run(assign, days=14)
        self.assertEqual([result[at(i)] for i in (0, 1, 2)], [DAY] * 3)
        self.assertEqual([result[at(i)] for i in (3, 4)], [NIGHT] * 2)
        self.assertEqual([result[at(i)] for i in (5, 6)], [OFF, OFF])
        self.assertEqual(result[at(7)], NIGHT)
        self.assertEqual(result[at(8)], DAY)

    def test_a_rotation_that_began_long_ago_continues_the_same_pattern(self):
        assign = make(
            based_on="workdays",
            rotate_after_day=5,
            rule={"weekoff": "fixed", "weekoff_days": [5, 6]},
        )
        later = run(assign, days=14, start=at(70))
        self.assertEqual(later[at(70)], DAY)
        self.assertEqual(later[at(77)], NIGHT)


class WeekOffTests(SimpleTestCase):
    def test_the_shift_schedule_gives_the_week_offs_by_default(self):
        assign = make(rotate_after_day=7)
        weekdays = {0, 1, 2, 3, 4}
        result = run(assign, scheduled={DAY: weekdays, NIGHT: weekdays})
        self.assertEqual(weekdays_off(result), [5, 6])
        self.assertEqual(result[at(0)], DAY)
        self.assertEqual(result[at(5)], OFF)

    def test_a_shift_with_no_schedule_works_every_day(self):
        result = run(make(), scheduled={})
        self.assertEqual(weekdays_off(result), [])

    def test_each_shift_follows_its_own_schedule(self):
        assign = make(rotate_after_day=7)
        result = run(
            assign, scheduled={DAY: {0, 1, 2, 3, 4}, NIGHT: {0, 1, 2, 3, 4, 5}}
        )
        self.assertEqual(result[at(5)], OFF)
        self.assertEqual(result[at(12)], NIGHT)
        self.assertEqual(result[at(13)], OFF)

    def test_fixed_weekdays(self):
        assign = make(rule={"weekoff": "fixed", "weekoff_days": [4, 5]})
        self.assertEqual(weekdays_off(run(assign)), [4, 5])

    def test_the_pattern_wins_over_the_shift_schedule(self):
        assign = make(rule={"weekoff": "fixed", "weekoff_days": [6]})
        result = run(assign, scheduled={DAY: {0, 1, 2, 3, 4}, NIGHT: {0, 1, 2, 3, 4}})
        self.assertEqual(weekdays_off(result), [6])

    def test_some_weeks_of_the_month_only(self):
        assign = make(
            rule={"weekoff": "weeks", "weekoff_days": [5], "weekoff_weeks": [0, 2]}
        )
        result = rotation_days(assign, date(2027, 3, 1), date(2027, 3, 31))
        off = sorted(day for day, value in result.items() if value == OFF)
        self.assertEqual(off, [date(2027, 3, 6), date(2027, 3, 20)])

    def test_every_week_when_no_weeks_are_chosen(self):
        assign = make(rule={"weekoff": "weeks", "weekoff_days": [5]})
        result = rotation_days(assign, date(2027, 3, 1), date(2027, 3, 31))
        self.assertEqual(len([v for v in result.values() if v == OFF]), 4)

    def test_work_and_rest_repeat(self):
        assign = make(rule={"weekoff": "work_rest", "work_days": 6, "rest_days": 1})
        result = run(assign, days=14)
        off = [i for i in range(14) if result[at(i)] == OFF]
        self.assertEqual(off, [6, 13])

    def test_the_work_and_rest_cycle_can_be_staggered(self):
        rule = {"weekoff": "work_rest", "work_days": 4, "rest_days": 2}
        first = run(make(rule=rule), days=12)
        second = run(make(rule=rule, weekoff_offset=2), days=12)
        self.assertEqual([i for i in range(12) if first[at(i)] == OFF], [4, 5, 10, 11])
        self.assertEqual([i for i in range(12) if second[at(i)] == OFF], [2, 3, 8, 9])

    def test_a_rest_day_when_the_shift_changes(self):
        assign = make(rotate_after_day=3, rule={"rest_on_change": True})
        result = run(assign, days=9)
        self.assertEqual(
            [result[at(i)] for i in range(9)],
            [DAY, DAY, DAY, OFF, NIGHT, NIGHT, OFF, DAY, DAY],
        )


class SwitchRestTests(SimpleTestCase):
    def test_no_week_offs_means_every_day_works(self):
        weekdays = {0, 1, 2, 3, 4}
        result = run(
            make(rule={"weekoff": "none"}), scheduled={DAY: weekdays, NIGHT: weekdays}
        )
        self.assertEqual(weekdays_off(result), [])

    def test_the_company_mode_adds_no_rest_days_of_its_own(self):
        weekdays = {0, 1, 2, 3, 4}
        result = run(
            make(rule={"weekoff": "company"}),
            scheduled={DAY: weekdays, NIGHT: weekdays},
        )
        self.assertEqual(weekdays_off(result), [])
        self.assertEqual(validate_rule({"weekoff": "company"}), [])

    def test_rest_days_before_each_switch(self):
        assign = make(
            rotate_after_day=5, rule={"weekoff": "before_switch", "rest_days": 2}
        )
        result = run(assign, days=10)
        self.assertEqual(
            [result[at(i)] for i in range(10)],
            [DAY, DAY, DAY, OFF, OFF, NIGHT, NIGHT, NIGHT, OFF, OFF],
        )

    def test_rest_days_after_each_switch_skip_the_first_shift(self):
        assign = make(
            rotate_after_day=5, rule={"weekoff": "after_switch", "rest_days": 2}
        )
        result = run(assign, days=10)
        self.assertEqual(
            [result[at(i)] for i in range(10)],
            [DAY, DAY, DAY, DAY, DAY, OFF, OFF, NIGHT, NIGHT, NIGHT],
        )

    def test_before_switch_in_working_days_rests_after_the_last_working_day(self):
        assign = make(
            based_on="workdays",
            rotate_after_day=3,
            rule={"weekoff": "before_switch", "rest_days": 2},
        )
        result = run(assign, days=10)
        self.assertEqual(
            [result[at(i)] for i in range(10)],
            [DAY, DAY, DAY, OFF, OFF, NIGHT, NIGHT, NIGHT, OFF, OFF],
        )

    def test_after_switch_in_working_days_opens_the_next_shift_with_rest(self):
        assign = make(
            based_on="workdays",
            rotate_after_day=3,
            rule={"weekoff": "after_switch", "rest_days": 1},
        )
        result = run(assign, days=9)
        self.assertEqual(
            [result[at(i)] for i in range(9)],
            [DAY, DAY, DAY, OFF, NIGHT, NIGHT, NIGHT, OFF, DAY],
        )

    def test_the_rest_modes_need_rest_days(self):
        self.assertTrue(validate_rule({"weekoff": "before_switch"}))
        self.assertTrue(validate_rule({"weekoff": "after_switch", "rest_days": 0}))
        self.assertEqual(validate_rule({"weekoff": "none"}), [])
        self.assertEqual(
            validate_rule({"weekoff": "before_switch", "rest_days": 1}), []
        )


class CycleOffTests(SimpleTestCase):
    def rotation(self, based_on="after", days=(3, 3, 2), **extra):
        rule = {
            "weekoff": "cycle",
            "cycle": [DAY, NIGHT, "off"],
            "block_days": list(days),
        }
        return make(based_on=based_on, rule=rule, **extra)

    def test_a_week_off_block_sits_inside_the_cycle(self):
        result = run(self.rotation(), days=16)
        self.assertEqual(
            [result[at(i)] for i in range(16)],
            [DAY] * 3 + [NIGHT] * 3 + [OFF] * 2 + [DAY] * 3 + [NIGHT] * 3 + [OFF] * 2,
        )

    def test_a_week_off_block_counts_calendar_days_in_a_working_day_rotation(self):
        result = run(self.rotation(based_on="workdays"), days=16)
        self.assertEqual(
            [result[at(i)] for i in range(16)],
            [DAY] * 3 + [NIGHT] * 3 + [OFF] * 2 + [DAY] * 3 + [NIGHT] * 3 + [OFF] * 2,
        )

    def test_members_can_start_on_the_week_off(self):
        result = run(self.rotation(start_position=2), days=5)
        self.assertEqual([result[at(i)] for i in range(5)], [OFF, OFF, DAY, DAY, DAY])

    def test_the_week_off_rows_stay_off_under_any_other_pattern(self):
        rule = {"weekoff": "fixed", "weekoff_days": [6], "cycle": [DAY, "off", NIGHT]}
        result = run(make(rule=rule, rotate_after_day=3), days=9)
        self.assertEqual(
            [result[at(i)] for i in range(9)],
            [DAY] * 3 + [OFF] * 3 + [OFF, NIGHT, NIGHT],
        )

    def test_a_stale_cycle_is_ignored_when_the_shifts_changed(self):
        rule = {"cycle": [DAY, EVENING, "off"]}
        result = run(make(rule=rule, rotate_after_day=3), days=6)
        self.assertEqual([result[at(i)] for i in range(6)], [DAY] * 3 + [NIGHT] * 3)

    def test_the_cycle_rules_are_checked(self):
        self.assertTrue(validate_rule({"weekoff": "cycle"}))
        self.assertTrue(validate_rule({"weekoff": "cycle", "cycle": [DAY, NIGHT]}))
        self.assertTrue(validate_rule({"cycle": [DAY, "off", "off", NIGHT]}))
        self.assertTrue(validate_rule({"cycle": ["off", "off"]}))
        self.assertEqual(validate_rule({"cycle": [DAY, "off"]}), [])
        self.assertEqual(
            validate_rule({"weekoff": "cycle", "cycle": [DAY, "off", NIGHT]}), []
        )
        self.assertTrue(
            validate_rule({"cycle": [DAY, "off", NIGHT], "block_days": [1, 2]})
        )


class BoundTests(SimpleTestCase):
    def test_the_rotation_ends_on_its_last_day(self):
        assign = make(rotate_after_day=3, valid_to=at(4))
        result = run(assign, days=10)
        self.assertEqual(max(result), at(4))

    def test_the_rotation_applies_from_its_date(self):
        assign = make(rotate_after_day=3, valid_from=at(5))
        result = run(assign, days=10)
        self.assertEqual(min(result), at(5))

    def test_a_range_wholly_outside_gives_nothing(self):
        assign = make(valid_to=at(-1))
        self.assertEqual(run(assign), {})

    def test_the_legacy_rotation_is_held_to_the_day_it_was_made(self):
        created = at(10)
        assign = make(from_start=False, rotate_after_day=3, created_at=created)
        result = run(assign, days=20)
        self.assertEqual(min(result), at(10))


class RuleTests(SimpleTestCase):
    def test_a_missing_rule_follows_the_shift_schedule(self):
        self.assertEqual(parse_rule(None), RotationRule())
        self.assertEqual(parse_rule({}).weekoff, "shift")

    def test_a_malformed_rule_falls_back(self):
        rule = parse_rule(
            {"weekoff": "nonsense", "weekoff_days": ["x", 9, "2"], "block_days": [0]}
        )
        self.assertEqual(
            (rule.weekoff, rule.weekoff_days, rule.block_days), ("shift", (2,), ())
        )

    def test_valid_rules_have_no_errors(self):
        self.assertEqual(validate_rule({}), [])
        self.assertEqual(
            validate_rule({"weekoff": "fixed", "weekoff_days": [5, 6]}), []
        )
        self.assertEqual(
            validate_rule({"weekoff": "work_rest", "work_days": 5, "rest_days": 2}), []
        )

    def test_a_fixed_rule_needs_a_day(self):
        self.assertTrue(validate_rule({"weekoff": "fixed"}))

    def test_a_work_and_rest_rule_needs_both_numbers(self):
        self.assertTrue(validate_rule({"weekoff": "work_rest", "work_days": 5}))

    def test_days_per_shift_must_match_the_shifts(self):
        self.assertTrue(validate_rule({"block_days": [5]}, shifts=2))
        self.assertEqual(validate_rule({"block_days": [5, 2]}, shifts=2), [])

    def test_an_unknown_pattern_is_refused(self):
        self.assertTrue(validate_rule({"weekoff": "sometimes"}))
