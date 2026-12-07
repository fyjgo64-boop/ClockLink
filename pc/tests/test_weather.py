import unittest
from unittest.mock import patch

from clocklink.weather import _parse, condition_kind, wmo_kind
from clocklink.simulator import DeviceModel


PAYLOAD = {
    "current_condition": [
        {"temp_C": "7", "humidity": "43", "weatherDesc": [{"value": "Partly Cloudy"}]}
    ],
    "nearest_area": [{"areaName": [{"value": "Qinhuangdao"}]}],
}


class WeatherParseTest(unittest.TestCase):
    def test_parse(self):
        w = _parse(PAYLOAD)
        self.assertEqual(w.area, "秦皇岛")
        self.assertEqual(w.temp_c, 7)
        self.assertEqual(w.humidity, 43)
        self.assertEqual(w.line, "秦皇岛 7°C 43%")

    def test_condition_mapping(self):
        for text, code in (("Sunny", 1), ("Partly cloudy", 2), ("Light rain", 3),
                           ("Sleet", 4), ("Mist", 5), ("Thunder", 6), ("Overcast", 7),
                           ("Mainly clear", 8), ("Cloudy", 9), ("", 0)):
            self.assertEqual(condition_kind(text), code)

    def test_provider_codes_keep_sky_conditions_distinct(self):
        codes = (0, 1, 2, 3, 45, 51, 71, 97, None)
        self.assertEqual([wmo_kind(code) for code in codes], [1, 8, 2, 7, 5, 3, 4, 6, 0])
        with patch("clocklink.weather.fetch_aqi", return_value=None):
            for raw, expected in (("113", 1), ("116", 2), ("119", 9), ("122", 7)):
                current = {**PAYLOAD["current_condition"][0], "weatherCode": raw}
                weather = _parse({**PAYLOAD, "current_condition": [current]})
                self.assertEqual(weather.kind, expected)

    def test_simulated_faces_and_old_weather_command(self):
        clock = DeviceModel()
        self.assertIn("FACE=1", clock.info_line())
        self.assertEqual(clock.handle("FACE SET 2"), ["OK,FACE_SET,2"])
        self.assertEqual(clock.handle("FACE AUTO 5"), ["OK,FACE_AUTO,5"])
        self.assertEqual(clock.handle("FACE GET"), ["OK,FACE_STATE,2,5,0"])
        clock._face_at -= 6
        self.assertEqual(clock.handle("FACE GET"), ["OK,FACE_STATE,0,5,0"])
        self.assertEqual(clock.handle("FACE SET 4"), ["ERR,BAD_FACE"])
        self.assertEqual(clock.handle("WEATHER 3 62"), ["OK,WEATHER,3,62"])
        self.assertEqual(clock.handle("WEATHER 3 62 1 1800"), ["OK,WEATHER,3,62"])
        self.assertFalse(clock.weather_valid)

    def test_bad_humidity(self):
        bad = {
            "current_condition": [{"temp_C": "7", "humidity": "120"}],
            "nearest_area": [{"areaName": [{"value": "Qinhuangdao"}]}],
        }
        with self.assertRaises(ValueError):
            _parse(bad)


if __name__ == "__main__":
    unittest.main()
