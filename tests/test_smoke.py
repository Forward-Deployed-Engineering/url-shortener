import unittest

import url_shortener


class SmokeTest(unittest.TestCase):
    def test_package_exposes_version(self) -> None:
        self.assertEqual(url_shortener.__version__, "0.1.0")


if __name__ == "__main__":
    unittest.main()
