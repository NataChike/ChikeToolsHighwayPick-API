import unittest
from unittest.mock import patch
from app.services.route_geometry import encode_polyline6
from app.services.osrm_routes import Route
from app.models.segment_result import SegmentResult


def decode(encoded):
    values=[];value=shift=0
    for char in encoded:
        byte=ord(char)-63
        value|=(byte&31)<<shift
        if byte&32:
            shift+=5
        else:
            values.append(~(value>>1) if value&1 else value>>1)
            value=shift=0
    if shift or len(values)%2:raise ValueError('invalid polyline')
    lat=lng=0;points=[]
    for i in range(0,len(values),2):
        lat+=values[i];lng+=values[i+1];points.append((lat/1e6,lng/1e6))
    return points


class GeometryTests(unittest.TestCase):
    def test_standard_precision_six_fixture(self):
        points=[(38.5,-120.2),(40.7,-120.95),(43.252,-126.453)]
        encoded=encode_polyline6(points)
        self.assertEqual(encoded,'_izlhA~rlgdF_{geC~ywl@_kwzCn`{nI')
        self.assertEqual(decode(encoded),points)

    def test_japanese_coordinates_negative_deltas_and_duplicates(self):
        points=[(35.732337,139.8818),(35.714502,139.8504091),(35.714502,139.8504091),
                (35.9388965,139.967674)]
        for actual,expected in zip(decode(encode_polyline6(points)),points):
            for a,b in zip(actual,expected):self.assertAlmostEqual(a,b,delta=0.00000051)

    def test_earth_boundaries_and_invalid_coordinates(self):
        self.assertEqual(decode(encode_polyline6([(90,180),(-90,-180)])),[(90,180),(-90,-180)])
        for point in [(91,0),(0,181),(float('nan'),0),(True,1),('35',139)]:
            with self.assertRaises(ValueError):encode_polyline6([point])

    def test_segment_keeps_metrics_and_encodes_existing_geometry_once(self):
        points=((35.7,139.8),(35.8,139.9))
        route=Route(1000,60,points,(points[0],points[-1]),False)
        with patch('app.services.osrm_routes.encode_polyline6',wraps=encode_polyline6) as encoder:
            first=route.segment(1000);second=route.segment(None)
        self.assertEqual(encoder.call_count,1)
        self.assertEqual(first['distance_km'],1)
        self.assertEqual(first['duration_min'],1)
        self.assertEqual(first['toll_yen'],1000)
        self.assertEqual(first['geometry_polyline6'],second['geometry_polyline6'])
        self.assertEqual(decode(first['geometry_polyline6']),list(points))
        self.assertIsNone(second['toll_yen'])

    def test_segment_model_backward_compatibility(self):
        old=SegmentResult(distance_km=1,duration_min=1,toll_yen=None)
        self.assertIsNone(old.geometry_polyline6)
        route=Route(1000,60,((35.7,139.8),(35.8,139.9)),((35.7,139.8),(35.8,139.9)),False)
        self.assertEqual(SegmentResult(**route.segment()).geometry_polyline6,route.geometry_polyline6)
