"""Convert only logged fields to clearly namespaced ROS 2 messages for replay."""
import csv
from heapq import merge
from pathlib import Path
import sys

from geometry_msgs.msg import PoseStamped, Vector3Stamped, TwistStamped
from rclpy.serialization import serialize_message
import rosbag2_py as bag
from std_msgs.msg import Float64, String


def stamped(msg, ns, frame):
    msg.header.frame_id = frame
    msg.header.stamp.sec, msg.header.stamp.nanosec = divmod(ns, 10**9)
    return msg


def vector(msg, values):
    msg.x, msg.y, msg.z = values


def stream(folder, name):
    with (folder/(name+'.csv')).open() as f:
        reader = csv.reader(f)
        next(reader)
        for row in reader:
            ns = round(float(row[0])*1e9)
            prefix = '/survey_replay/'+name+'/'
            if name == 'bias':
                bias = stamped(TwistStamped(), ns, 'base_link')
                vector(bias.twist.angular, map(float, row[1:4]))
                vector(bias.twist.linear, map(float, row[4:7]))
                yield ns, prefix+'imu_bias', bias
                continue
            v = stamped(Vector3Stamped(), ns, 'base_link')
            vector(v.vector, map(float, row[4:7]))
            yield ns, prefix+'body_velocity', v
            if name == 'flow':
                yield ns, prefix+'height_at_receipt', Float64(data=float(row[11]))
                continue
            p = stamped(PoseStamped(), ns, 'world' if name == 'truth' else 'odom')
            vector(p.pose.position, map(float, row[1:4]))
            vector(p.pose.orientation, map(float, row[7:10]))
            p.pose.orientation.w = float(row[10])
            yield ns, prefix+'pose', p
            if name == 'truth':
                yield ns, prefix+'phase', String(data=row[12])
                yield ns, prefix+'course_progress', Float64(data=float(row[11]))


def export(folder):
    writer = bag.SequentialWriter()
    writer.open(bag.StorageOptions(uri=str(folder/'csv-replay'), storage_id='mcap',
                                  storage_preset_profile='zstd_fast'),
                bag.ConverterOptions('cdr', 'cdr'))
    topics = set()
    try:
        streams = [stream(folder, n) for n in ('truth', 'eskf', 'flow', 'bias')]
        for ns, name, msg in merge(*streams, key=lambda r: r[0]):
            if name not in topics:
                topics.add(name)
                typ = type(msg).__module__.split('.')[0]+'/msg/'+type(msg).__name__
                writer.create_topic(bag.TopicMetadata(id=len(topics), name=name, type=typ,
                                                      serialization_format='cdr'))
            writer.write(name, serialize_message(msg), ns)
    finally:
        writer.close()


def inventory(folder):
    reader = bag.SequentialReader()
    reader.open(bag.StorageOptions(uri=str(folder), storage_id='mcap'),
                bag.ConverterOptions('', ''))
    stats = {}
    types = {t.name: t.type for t in reader.get_all_topics_and_types()}
    while reader.has_next():
        name, data, ns = reader.read_next()
        count, start, prev, gap = stats.get(name, (0, ns, ns, 0))
        stats[name] = count+1, start, ns, max(gap, ns-prev)
    with (folder/'coverage.csv').open('w') as f:
        rows = csv.writer(f)
        rows.writerow(['topic', 'type', 'messages', 'first_bag_s', 'last_bag_s', 'max_bag_gap_s'])
        for name in sorted(types):
            n, a, z, gap = stats.get(name, (0, 0, 0, 0))
            rows.writerow([name, types[name], n, a*1e-9, z*1e-9, gap*1e-9])


if __name__ == '__main__':
    root = Path(sys.argv[1])
    if len(sys.argv) == 2:
        export(root)
        inventory(root/'csv-replay')
    else:
        inventory(root)
