"""Contract checks for the independent, offline-first mobile presentation layer."""
import re
import unittest
from pathlib import Path

MOBILE = Path(__file__).resolve().parents[1] / 'clocklink' / 'mobile'


class PremiumMobileAssetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = (MOBILE / 'index.html').read_text(encoding='utf-8')
        cls.javascript = (MOBILE / 'app.js').read_text(encoding='utf-8')
        cls.css = (MOBILE / 'style.css').read_text(encoding='utf-8')

    def test_offline_no_remote_assets(self):
        self.assertNotRegex(self.html, r'(?:src|href)=["\']https?://')
        self.assertNotRegex(self.css, r'@import\s+url\(https?://')
        self.assertNotRegex(self.javascript, r'fetch\(["\']https?://')

    def test_premium_features_are_present(self):
        features = ['enter-immersive','close-immersive','make-poster','poster-image',
                    'focus-start','focus-reset','focus-progress','focus-time',
                    'signal-freshness','insight-min','insight-max','insight-trend',
                    'motion-toggle']
        for element_id in features:
            with self.subTest(element_id=element_id):
                self.assertIn(f'id="{element_id}"', self.html)

    def test_ids_remain_unique(self):
        ids = re.findall(r'\bid="([a-z][a-z0-9-]+)"', self.html)
        self.assertEqual(len(ids), len(set(ids)))

    def test_stm32_controls_still_need_owner(self):
        for element_id in ['alarm-toggle','save-alarm','stop-alarm','led-toggle','sync-time']:
            self.assertRegex(self.html, rf'<(?:button|select)[^>]*\bclass="[^"]*needs-control[^"]*"[^>]*\bid="{element_id}"|<(?:button|select)[^>]*\bid="{element_id}"[^>]*\bclass="[^"]*needs-control')
        self.assertNotIn('"focus_start"', self.javascript)
        self.assertNotIn('"make_poster"', self.javascript)

if __name__ == '__main__':
    unittest.main()
