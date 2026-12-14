import unittest
from unittest.mock import patch

import coverage_report as report


class Coverage(unittest.TestCase):
    def test_sitemap(self):
        start = '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        entry = '<url><loc>https://example.org/en/</loc></url>'
        xml = start + entry * 2 + '</urlset>'
        self.assertEqual(report.sitemap('https://example.org', xml), '1')
        self.assertEqual(report.sitemap('https://other.org', xml), 'cross-host')
        for bad in ['', '<html/>', start + '</urlset>']:
            self.assertEqual(report.sitemap('https://example.org', bad), 'check')

    def test_independent_signals(self):
        samples = {'/robots.txt': 'Sitemap: https://cn.cn.example.org/sitemap.xml',
                   '/llms.txt': '# Docs', '/': '<a href="mailto:help@example.org">Contact</a>'}
        with patch.object(report, 'fetch', side_effect=lambda origin, path: samples.get(path, '')):
            row = report.inspect(('test', 'https://cn.example.org', None))
        self.assertEqual(row[2:], ['check', 'check', 'yes', '—', 'Mail'])
