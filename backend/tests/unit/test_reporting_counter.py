"""Counting parts from a counter tag's trend samples when the PLC resets the
counter (at shift or day change, say): every rise is added up, and a drop
counts the new value from 0."""

from app.services.reporting_service import counter_steps, counter_total


class TestCounterTotal:
    def test_no_reset(self):
        assert counter_total([100, 150, 150, 230]) == 130

    def test_one_reset(self):
        # 100 -> 300 adds 200; reset; 0 -> 50 -> 120 adds 120
        assert counter_total([100, 300, 50, 120]) == 320

    def test_several_resets(self):
        values = [4500, 4800, 30, 900, 10, 600, 0, 75]
        # 300 + 30 + 870 + 10 + 590 + 0 + 75
        assert counter_total(values) == 1875

    def test_range_starts_right_after_a_reset(self):
        # The first sample is only the starting point, even when it is low
        assert counter_total([5, 60, 200]) == 195

    def test_range_starts_right_before_a_reset(self):
        # Old last-minus-first gave max(0, 2000 - 4500) = 0
        assert counter_total([4500, 2000]) == 2000

    def test_reset_to_zero(self):
        assert counter_total([900, 0, 40]) == 40

    def test_none_values_are_skipped(self):
        assert counter_total([None, 100, None, 160, None, 20, 50]) == 110

    def test_only_none(self):
        assert counter_total([None, None]) == 0

    def test_fewer_than_two_samples(self):
        assert counter_total([]) == 0
        assert counter_total([42]) == 0
        assert counter_total([None, 42, None]) == 0

    def test_float_values_round(self):
        assert counter_total([1.0, 2.9999999, 4.0000001]) == 3

    def test_flat_counter(self):
        assert counter_total([7, 7, 7]) == 0


class TestCounterSteps:
    def test_one_step_per_sample(self):
        assert counter_steps([100, 150, 20, 60]) == [0.0, 50, 20, 40]

    def test_none_adds_nothing_and_keeps_the_last_value(self):
        assert counter_steps([10, None, 15]) == [0.0, 0.0, 5]

    def test_negative_value_after_drop_counts_nothing(self):
        assert counter_steps([10, -3, 2]) == [0.0, 0.0, 5]

    def test_steps_add_up_to_the_total(self):
        values = [4500, 4800, 30, 900, None, 10, 600]
        assert sum(counter_steps(values)) == counter_total(values)
