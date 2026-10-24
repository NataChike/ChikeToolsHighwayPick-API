"""Geographically scoped, manually verified absent roles; never infer from emptiness.

Checked 2026-10-22 against the operator's entrance/exit tables. These do not
encode closures, ETC acceptance, bearings, or a complete national inventory.
"""
import math

RULES = (
    ('早稲田', 35.7102054, 139.7323089, 'entrances',
     'https://www.shutoko.jp/driving/route/entrance-exit/waseda/'),
    ('新板橋', 35.7492281, 139.7159049, 'entrances',
     'https://www.shutoko.jp/driving/route/entrance-exit/shinitabashi/'),
    ('東領家', 35.7907889, 139.7561356, 'entrances',
     'https://www.shutoko.jp/driving/route/entrance-exit/higashiryouke/'),
    ('滝野川', 35.7492188, 139.7158918, 'exits',
     'https://www.shutoko.jp/driving/route/entrance-exit/takinogawa/'),
)


def absent_role_source(name, anchor, role):
    from app.services.access_names import access_key
    if anchor is None:
        return None
    lat, lng = anchor
    for label, ref_lat, ref_lng, absent, source in RULES:
        if role != absent or access_key(name) != access_key(label):
            continue
        # This rule is deliberately local: do not suppress distant namesakes.
        dy = (lat-ref_lat)*111200
        dx = (lng-ref_lng)*111200*math.cos(math.radians(ref_lat))
        if math.hypot(dx,dy) <= 300:
            return source
    return None
