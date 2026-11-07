"""Compact WGS84 route shapes. Input pairs and decoded output are (lat, lng)."""
import math


def encode_polyline6(points):
    encoded = []
    previous = (0, 0)
    for lat, lng in points:
        if (not isinstance(lat, (int, float)) or not isinstance(lng, (int, float))
                or isinstance(lat, bool) or isinstance(lng, bool)
                or not math.isfinite(lat) or not math.isfinite(lng)
                or not -90 <= lat <= 90 or not -180 <= lng <= 180):
            raise ValueError('経路形状の座標が不正です。')
        current = (round(lat * 1_000_000), round(lng * 1_000_000))
        for value, old in zip(current, previous):
            delta = value - old
            remaining = (-delta * 2 - 1) if delta < 0 else delta * 2
            while remaining >= 0x20:
                encoded.append(chr(((remaining & 0x1f) | 0x20) + 63))
                remaining >>= 5
            encoded.append(chr(remaining + 63))
        previous = current
    return ''.join(encoded)
