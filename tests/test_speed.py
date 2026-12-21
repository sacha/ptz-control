import math

from ptz_controller.speed import AxisShape, SpeedMapper, normalize_axis, shape_axis


def _mapper(**kwargs) -> SpeedMapper:
    shape = AxisShape(deadzone=0.1, expo=0.0)
    return SpeedMapper(shape, shape, shape, repeat_hz=kwargs.get("repeat_hz", 10))


def test_deadzone_and_expo():
    assert shape_axis(0.05, deadzone=0.1, expo=0.0) == 0.0
    assert shape_axis(0.1, deadzone=0.1, expo=0.0) == 0.0
    assert math.isclose(shape_axis(0.6, deadzone=0.2, expo=0.0), 0.5)
    assert math.isclose(shape_axis(-0.6, deadzone=0.2, expo=0.0), -0.5)
    assert shape_axis(0.5, deadzone=0.0, expo=1.0) == 0.125
    assert shape_axis(0.5, deadzone=0.0, expo=0.0) == 0.5


def test_center_does_not_stop_until_the_stick_has_moved():
    mapper = _mapper()
    assert mapper.update(0.0, 0.0, 0.0, now=0.0) is None
    assert mapper.update(0.05, 0.0, 0.0, now=1.0) is None


def test_stop_on_center_is_sent_once_even_before_the_next_repeat():
    mapper = _mapper()
    first = mapper.update(0.5, 0.0, 0.0, now=0.0)
    assert first is not None and first.kind == "move" and first.pan > 0
    assert mapper.update(0.5, 0.0, 0.0, now=0.05) is None
    stopped = mapper.update(0.0, 0.0, 0.0, now=0.06)
    assert stopped is not None and stopped.kind == "stop"
    assert (stopped.pan, stopped.tilt, stopped.zoom) == (0.0, 0.0, 0.0)
    assert mapper.update(0.0, 0.0, 0.0, now=5.0) is None


def test_repeat_while_deflected_and_immediate_restart():
    mapper = _mapper()
    assert mapper.update(1.0, 0.0, 0.0, now=0.0).kind == "move"
    assert mapper.update(1.0, 0.0, 0.0, now=0.05) is None
    again = mapper.update(1.0, -1.0, 0.0, now=0.2)
    assert again is not None and again.kind == "move" and again.tilt < 0
    assert mapper.update(0.0, 0.0, 0.0, now=0.25).kind == "stop"
    restarted = mapper.update(0.0, 0.0, 1.0, now=0.3)
    assert restarted is not None and restarted.kind == "move" and restarted.zoom > 0


def test_center_calibration_makes_a_resting_offset_read_as_zero():
    assert normalize_axis(40, 0, 100, invert=False, center=40) == 0.0
    assert normalize_axis(90, 0, 100, invert=False, center=40) == 1.0
    assert normalize_axis(15, 0, 100, invert=False, center=40) == -0.5
    assert shape_axis(normalize_axis(42, 0, 100, invert=False, center=40), 0.08, 0.0) == 0.0


def test_normalize_uses_reported_range_and_invert():
    assert normalize_axis(0, 0, 100, invert=False) == -1.0
    assert normalize_axis(100, 0, 100, invert=False) == 1.0
    assert normalize_axis(50, 0, 100, invert=False) == 0.0
    assert normalize_axis(100, 0, 100, invert=True) == -1.0
    assert normalize_axis(10, 10, 10, invert=False) == 0.0
