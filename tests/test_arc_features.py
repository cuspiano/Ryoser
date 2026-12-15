import tempfile, unittest, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from ryoser.adblock import clean_html
from ryoser.css_reader import decorate_blocks_with_frame
from ryoser.feeds import FeedStore, feeds_page
from ryoser import config, web

class ArcFeatureTests(unittest.TestCase):
    def test_adblock_domain_and_keyword(self):
        html = '<div class="sponsored-box">ad</div><img src="https://ads.example/a">'
        cleaned, count = clean_html(html, "https://example.org", ["ads.example"], ["sponsored-box"])
        self.assertEqual(count, 2)
        self.assertNotIn("sponsored-box", cleaned)
        self.assertNotIn("ads.example", cleaned)

    def test_config_options_and_tables(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "config.lua"
            path.write_text('''
ryoser.opt.tabs_layout = "vertical"
ryoser.opt.sidebar_width = 30
ryoser.adblock.domains = { "ads.example" }
ryoser.adblock.keywords = { "sponsored" }
ryoser.feeds = { { name = "Example", url = "https://example.org/rss", space = "Tech" } }
''')
            cfg = config.Config.load(path)
            self.assertFalse(cfg.errors)
            self.assertEqual(cfg.get("tabs_layout"), "vertical")
            self.assertEqual(cfg.adblock_domains, ["ads.example"])
            self.assertEqual(cfg.feeds[0]["name"], "Example")

    def test_feed_storage_and_page(self):
        with tempfile.TemporaryDirectory() as td:
            store = FeedStore(Path(td))
            store.add_feed("Example", "https://example.org/rss", "Tech")
            self.assertEqual(len(store.feeds), 1)
            self.assertEqual(feeds_page(store).kind, "feeds")

    def test_css_frame(self):
        blocks = [web.Block("p", False, 0, "", [web.Run("Hello", web.N, None)], 0)]
        framed = decorate_blocks_with_frame("Title", "https://example.org", blocks,
                    '<main><h1>Overview</h1></main><style>h1{color:red}</style>', width=60)
        text = " ".join(run.text for block in framed for run in block.runs)
        self.assertIn("PAGE OUTLINE", text)
        self.assertIn("Overview", text)

if __name__ == "__main__":
    unittest.main()
