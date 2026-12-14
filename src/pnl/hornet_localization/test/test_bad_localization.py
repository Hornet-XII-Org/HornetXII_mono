"""Exercise real ROS messages, nodes and message-filter synchronization."""
import itertools
import math
from types import SimpleNamespace

import pytest
import rclpy
from sensor_msgs.msg import FluidPressure, MagneticField

from hornet_localization.bad_localization import DepthYawOdometry


@pytest.fixture
def make_node():
    nodes = []

    def make(dynamic=False):
        args = ['--ros-args']
        if dynamic:
            args += ['-p', 'surface_pressure_topic:=/sensors/depth/surface_pressure']
        rclpy.init(args=args)
        node = DepthYawOdometry()
        nodes.append(node)
        messages = []
        node.publisher = SimpleNamespace(publish=messages.append)
        return node, messages

    yield make
    for node in nodes:
        node.destroy_node()
    if rclpy.ok():
        rclpy.shutdown()


def samples(pressure_pa=120000.0, baseline_pa=110000.0):
    mag = MagneticField()
    pressure, baseline = FluidPressure(), FluidPressure()
    for msg in (mag, pressure, baseline):
        msg.header.stamp.sec = 12
        msg.header.stamp.nanosec = 345
    mag.magnetic_field.x = 20e-6
    mag.magnetic_field.y = 10e-6
    mag.magnetic_field.z = 5e-6
    pressure.fluid_pressure = pressure_pa
    baseline.fluid_pressure = baseline_pa
    return mag, pressure, baseline


def test_dynamic_baseline_uses_packet_surface_pressure(make_node):
    node, messages = make_node(dynamic=True)
    mag, pressure, baseline = samples()
    node.mag_sub.signalMessage(mag)
    node.pressure_sub.signalMessage(pressure)
    node.surface_pressure_sub.signalMessage(baseline)
    assert len(messages) == 1
    assert messages[0].pose.pose.position.z == pytest.approx(-10000 / (1000 * 9.80665))
    assert messages[0].header.stamp == pressure.header.stamp
    assert math.isfinite(messages[0].pose.pose.orientation.w)


def test_default_baseline_preserves_simulation_subscriptions(make_node):
    node, messages = make_node()
    assert node.cfg['surface_pressure_topic'] == ''
    assert node.mag_sub.sub.topic_name == '/model/hornet/magnetometer'
    assert node.pressure_sub.sub.topic_name == '/model/hornet/depth'
    mag, pressure, _ = samples()
    node.mag_sub.signalMessage(mag)
    node.pressure_sub.signalMessage(pressure)
    assert len(messages) == 1
    assert messages[0].pose.pose.position.z == pytest.approx(-(120000 - 101325) / (1000 * 9.80665))


def test_dynamic_baseline_rejects_near_but_not_equal_packet_stamp(make_node):
    node, messages = make_node(dynamic=True)
    mag, pressure, baseline = samples()
    baseline.header.stamp.nanosec += 1
    node.mag_sub.signalMessage(mag)
    node.pressure_sub.signalMessage(pressure)
    node.surface_pressure_sub.signalMessage(baseline)
    assert messages == []


@pytest.mark.parametrize('missing', ['pressure', 'reference'])
@pytest.mark.parametrize('order', list(itertools.permutations(
    ['pressure', 'reference', 'mag'])))
@pytest.mark.parametrize('delayed', [False, True])
def test_dynamic_pair_recovers_after_loss(make_node, missing, order, delayed):
    """A lost half-packet cannot poison later exact pairs or their baseline."""
    node, messages = make_node(dynamic=True)
    sources = {
        'mag': node.mag_sub,
        'pressure': node.pressure_sub,
        'reference': node.surface_pressure_sub,
    }
    expected_z = {}
    deferred = None
    for index in range(12):
        mag, pressure, reference = samples(
            pressure_pa=120000.0 + 100 * index,
            baseline_pa=100000.0 + 700 * index)
        for message in (mag, pressure, reference):
            message.header.stamp.nanosec = index * 20_000_000
        if index != 1 and not (delayed and index == 4):
            # Jazzy TimeSynchronizer discards an older incomplete set once a
            # newer exact pair is emitted. Require sustained fresh output, not
            # recovery of that stale pair after its delayed half arrives.
            expected_z[pressure.header.stamp.nanosec] = (
                -(pressure.fluid_pressure - reference.fluid_pressure)
                / (1000 * 9.80665))
        packet = {'mag': mag, 'pressure': pressure, 'reference': reference}
        for source in order:
            if index == 1 and source == missing:
                continue
            if delayed and index == 4 and source == missing:
                # Deliver this half after the next complete packet to
                # exercise out-of-order arrival of a stale pair.
                deferred = (sources[source], packet[source])
                continue
            sources[source].signalMessage(packet[source])
        if delayed and index == 5:
            assert deferred is not None
            deferred[0].signalMessage(deferred[1])

    actual_stamps = [message.header.stamp.nanosec for message in messages]
    assert sorted(actual_stamps) == sorted(expected_z), actual_stamps
    for message in messages:
        assert message.pose.pose.position.z == pytest.approx(
            expected_z[message.header.stamp.nanosec])


@pytest.mark.parametrize('missing', [False, True])
def test_dynamic_callback_requires_exact_reference(make_node, missing):
    node, messages = make_node(dynamic=True)
    mag, pressure, reference = samples()
    reference.header.stamp.nanosec += 1
    node.sensor_callback(mag, pressure, None if missing else reference)
    assert messages == []


@pytest.mark.parametrize('source', ['pressure', 'reference', 'mag', 'pair'])
def test_dynamic_synchronization_queues_are_bounded(make_node, source):
    node, messages = make_node(dynamic=True)
    limit = node.cfg['sync_queue_size']
    for index in range(limit + 10):
        mag, pressure, reference = samples()
        for message in (mag, pressure, reference):
            message.header.stamp.nanosec = index * 1_000_000
        if source in ('pressure', 'pair'):
            node.pressure_sub.signalMessage(pressure)
        if source in ('reference', 'pair'):
            node.surface_pressure_sub.signalMessage(reference)
        if source == 'mag':
            node.mag_sub.signalMessage(mag)
        for synchronizer in (node.pressure_synchronizer, node.synchronizer):
            assert all(len(queue) <= limit for queue in synchronizer.queues)
    assert messages == []
    assert any(len(queue) == limit for synchronizer in (
        node.pressure_synchronizer, node.synchronizer)
        for queue in synchronizer.queues)


@pytest.mark.parametrize('dynamic', [False, True])
@pytest.mark.parametrize('target,invalid', [
    (target, invalid)
    for target in ('pressure', 'baseline', 'mag_x', 'mag_y', 'mag_z')
    for invalid in (float('nan'), float('inf'), -float('inf'), 0.0, -1.0)
    if not target.startswith('mag_') or not math.isfinite(invalid)
])
def test_invalid_sensor_samples_do_not_publish(make_node, dynamic, target, invalid):
    node, messages = make_node(dynamic=dynamic)
    mag, pressure, baseline = samples()
    if target == 'pressure':
        pressure.fluid_pressure = invalid
    elif target == 'baseline':
        if dynamic:
            baseline.fluid_pressure = invalid
        else:
            node.cfg['surface_pressure_pa'] = invalid
    else:
        setattr(mag.magnetic_field, target[-1], invalid)
    if dynamic:
        node.sensor_callback(mag, pressure, baseline)
    else:
        node.sensor_callback(mag, pressure)
    assert messages == []